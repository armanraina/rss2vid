"""Durable feed discovery and orchestration. Only the locked worker executes tasks."""
import json
import re
import time
from datetime import timezone
from email.utils import parsedate_to_datetime

from .intake import load_feed, validate_url
from .audio import show_key
from .batch_library import library_state, voice_status
from .catalog import existing_job
from .models import digest, identifier
from .store import Conflict, Store


def profile_revision(store, feed):
    from .profiles import get_show_profile
    profile = get_show_profile(store, feed)
    if not profile["rights_confirmed"] or not profile["revision"]:
        raise ValueError("Save a rights-confirmed show profile before enrolling this feed")
    return profile["revision"]


def authorize(store, feed, channel, kids):
    from .youtube import authorize_daily
    return authorize_daily(store, feed, channel, kids)


def prepare(store, job_id, progress):
    from .workflow import prepare_episode
    return prepare_episode(store, job_id, progress, final=True, model_consent=False)


def transfer(store, artifact_id, proof, still_enabled, progress):
    from .youtube import upload_daily
    return upload_daily(store, artifact_id, proof, still_enabled, progress)


def episode_key(episode):
    return digest([episode["feed"], episode.get("guid") or episode["url"]])


def discovery_keys(ep):
    keys = [digest([ep["feed"], value]) for value in (ep.get("guid"), ep.get("url")) if value]
    return list(dict.fromkeys(keys)) or [digest([ep["feed"], ep["title"], ep.get("date"), ep.get("enclosures")])]


def checked_episode(episode, feed):
    if not isinstance(feed, str) or episode.get("feed") != feed or not isinstance(
            episode.get("title"), str) or not episode["title"].strip():
        raise ValueError("Episode requires its feed and title")
    if not isinstance(episode.get("guid", ""), str):
        raise ValueError("Episode GUID must be text")
    validate_url(feed)
    url = episode.get("url")
    if not isinstance(url, str) or not url:
        raise ValueError("Select exactly one audio enclosure; use the manual picker for ambiguous entries")
    validate_url(url)
    if "enclosures" in episode and (not isinstance(episode["enclosures"], list) or not any(
            e.get("url") == url and isinstance(e.get("type"), str) and e["type"].startswith("audio/")
            for e in episode["enclosures"] if isinstance(e, dict))):
        raise ValueError("Selected URL is not an audio enclosure for this episode")


def published(episode):
    if episode.get("published_at") is not None:
        return episode["published_at"]
    try:
        value = parsedate_to_datetime(episode.get("date", ""))
        return value.replace(tzinfo=value.tzinfo or timezone.utc).timestamp()
    except (ValueError, TypeError, OverflowError):
        return None


class Batch:
    def __init__(self, store: Store):
        self.store = store
        with store.connection() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS daily_feeds(
                    feed TEXT PRIMARY KEY, generation TEXT NOT NULL, enabled INTEGER NOT NULL,
                    since REAL NOT NULL, channel TEXT NOT NULL, kids INTEGER NOT NULL,
                    revision INTEGER NOT NULL, language TEXT NOT NULL, proof TEXT NOT NULL,
                    last_scan REAL, scan_error TEXT NOT NULL DEFAULT '');
                CREATE TABLE IF NOT EXISTS daily_seen(
                    feed TEXT NOT NULL, identity TEXT NOT NULL, PRIMARY KEY(feed,identity));
                CREATE TABLE IF NOT EXISTS batch_items(
                    id TEXT PRIMARY KEY, origin TEXT NOT NULL, feed TEXT NOT NULL,
                    identity TEXT NOT NULL, episode TEXT NOT NULL, title TEXT NOT NULL,
                    language TEXT NOT NULL, generation TEXT NOT NULL, job_id TEXT,
                    status TEXT NOT NULL, task_id TEXT, artifact_id TEXT, transfer_id TEXT, transfer_status TEXT,
                    message TEXT NOT NULL DEFAULT '', created REAL NOT NULL,
                    UNIQUE(origin,identity));
                CREATE INDEX IF NOT EXISTS batch_pending ON batch_items(status,created);
                CREATE INDEX IF NOT EXISTS batch_job ON batch_items(job_id);
                CREATE INDEX IF NOT EXISTS library_job_feed ON jobs(json_extract(data,'$.episode.feed'));
                CREATE INDEX IF NOT EXISTS library_job_tasks ON tasks(job_id,created DESC);
                CREATE INDEX IF NOT EXISTS library_job_artifacts ON artifacts(job_id);
            """)
            db.execute("BEGIN IMMEDIATE")
            if any(row["name"] == "video_id" for row in db.execute("PRAGMA table_info(batch_items)")):
                # Discard earlier remote references without resubmitting completed items.
                db.execute("ALTER TABLE batch_items DROP COLUMN video_id")
                db.execute("ALTER TABLE batch_items ADD COLUMN transfer_id TEXT")
                db.execute("ALTER TABLE batch_items ADD COLUMN transfer_status TEXT")
        from .episode_status import track_tables
        with store.connection() as db:
            track_tables(db)

    def state(self):
        with self.store.connection() as db:
            feeds = db.execute("SELECT feed,enabled,since,channel,kids,revision,language,last_scan,scan_error "
                               "FROM daily_feeds ORDER BY feed").fetchall()
            items = db.execute("SELECT id,origin,feed,title,job_id,status,artifact_id,transfer_id,transfer_status,message "
                               "FROM batch_items ORDER BY created DESC,rowid DESC").fetchall()
        return {"feeds": list(map(dict, feeds)), "items": list(map(dict, items))}

    @staticmethod
    def _insert(db, origin, ep, language, generation="", job_id=None, message=""):
        key = discovery_keys(ep)[0]
        db.execute("INSERT INTO batch_items(id,origin,feed,identity,episode,title,language,generation,"
                   "job_id,status,message,created) VALUES(?,?,?,?,?,?,?,?,?,?,?,?) "
                   "ON CONFLICT(origin,identity) DO NOTHING",
                   (identifier(), origin, ep["feed"], key, json.dumps(ep), ep["title"], language,
                    generation, job_id, "skipped" if message else "queued", message, time.time()))
        return dict(db.execute("SELECT id,job_id,status,title FROM batch_items WHERE origin=? AND identity=?",
                               (origin, key)).fetchone())

    def queue_manual(self, episodes, rights, language):
        if rights is not True:
            raise ValueError("Confirm rights to adapt the selected recordings and artwork")
        if not episodes or len(episodes) > 100 or not re.fullmatch("[a-z]{2,3}", language):
            raise ValueError("Choose 1-100 episodes and a language")
        selected = {}
        for ep in episodes:
            checked_episode(ep, episodes[0].get("feed"))
            if selected.setdefault(episode_key(ep), ep["url"]) != ep["url"]:
                raise ValueError("Choose only one enclosure per episode")
        from .profiles import confirm_rights
        confirm_rights(self.store, episodes[0]["feed"])
        jobs = [self.store.create(ep, language=language, inherit_defaults=True) for ep in episodes]
        if any(job["episode"]["url"] != ep["url"] for job, ep in zip(jobs, episodes)):
            raise Conflict("An existing Studio job has a different enclosure for this episode")
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            items = {}
            for ep, job in zip(episodes, jobs):
                prior = db.execute("SELECT id,job_id,status,title FROM batch_items WHERE job_id=? AND origin='manual'",
                                   (job["id"],)).fetchone()
                if db.execute("SELECT 1 FROM batch_items WHERE (id=? OR job_id=?) AND origin='daily' "
                              "AND status IN ('queued','working','held','failed')", (job["id"],job["id"])).fetchone():
                    raise Conflict("Episode belongs to an active daily queue; resolve it there before manual processing")
                items[job["id"]] = dict(prior) if prior else self._insert(db, "manual", ep, language, job_id=job["id"])
            return {"items": list(items.values())}

    def enable(self, feed, channel, kids, rights, private, language):
        if rights is not True or private is not True or type(kids) is not bool:
            raise ValueError("Confirm feed rights, audience and private uploads to the selected channel")
        if not channel.strip() or not re.fullmatch("[a-z]{2,3}", language):
            raise ValueError("Choose the connected channel and a language")
        validate_url(feed)
        feed = show_key(feed)
        with self.store.connection() as db:
            old = db.execute("SELECT enabled,generation FROM daily_feeds WHERE feed=?", (feed,)).fetchone()
        if old and old["enabled"]:
            raise Conflict("Disable the existing enrollment before changing it")
        revision = profile_revision(self.store, feed)
        proof = authorize(self.store, feed, channel, kids)
        if not proof:
            raise ValueError("Private upload authorization was not granted")
        since = time.time()
        baseline = load_feed(feed, self.store.root)
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            current = db.execute("SELECT enabled,generation FROM daily_feeds WHERE feed=?", (feed,)).fetchone()
            if any(show_key(r["feed"]) == feed for r in db.execute(
                    "SELECT feed FROM daily_feeds WHERE enabled=1 AND feed<>?", (feed,))):
                raise Conflict("This show is already enrolled under its other feed address")
            if old != current:
                raise Conflict("Enrollment changed while obtaining consent; reload before enabling")
            db.execute("INSERT OR REPLACE INTO daily_feeds(feed,generation,enabled,since,channel,kids,"
                       "revision,language,proof,last_scan) VALUES(?,?,1,?,?,?,?,?,?,?)",
                       (feed, identifier(), since, channel, kids, revision, language, proof, time.time()))
            db.executemany("INSERT OR IGNORE INTO daily_seen VALUES(?,?)",
                           [(feed, key) for ep in baseline["episodes"] for key in discovery_keys(ep)])
        return {"baselined": len(baseline["episodes"])}

    def disable(self, feed):
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            if not db.execute("UPDATE daily_feeds SET enabled=0,proof='',generation=? WHERE feed=?",
                              (identifier(), feed)).rowcount:
                raise KeyError("Enrollment not found")
            tasks = "SELECT task_id FROM batch_items WHERE origin='daily' AND feed=?"
            db.execute(f"UPDATE tasks SET status='cancelled' WHERE status='queued' AND id IN ({tasks})", (feed,))
            db.execute(f"UPDATE tasks SET cancel=1 WHERE status='running' AND id IN ({tasks})", (feed,))
            db.execute("UPDATE batch_items SET status='cancelled',message=CASE WHEN task_id IN "
                       "(SELECT id FROM tasks WHERE kind='batch_private' AND status='running') THEN "
                       "'Disabled during transfer; check YouTube Studio for a private video' ELSE "
                       "'Enrollment disabled' END "
                       "WHERE origin='daily' AND feed=? AND status IN ('queued','working','held','failed')", (feed,))
        return {"enabled": False}

    def scan(self):
        with self.store.connection() as db:
            rules = db.execute("SELECT * FROM daily_feeds WHERE enabled=1").fetchall()
        results = []
        for rule in rules:
            feed = rule["feed"]
            try:
                self._check_revision(rule)
                episodes = load_feed(feed, self.store.root)["episodes"]
                queued = self._discover(rule, episodes)
                results.append({"feed": feed, "queued": queued})
            except (ValueError, OSError) as exc:
                with self.store.connection() as db:
                    db.execute("UPDATE daily_feeds SET last_scan=?,scan_error=? WHERE feed=? AND generation=?",
                               (time.time(), str(exc)[:500], feed, rule["generation"]))
                results.append({"feed": feed, "error": str(exc)})
        return results

    def _check_revision(self, rule):
        if profile_revision(self.store, rule["feed"]) != rule["revision"]:
            raise ValueError("Saved show profile changed; disable and re-enroll after reviewing the settings")

    def _discover(self, rule, episodes):
        queued = 0
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            if not db.execute("SELECT 1 FROM daily_feeds WHERE feed=? AND generation=? AND enabled=1",
                              (rule["feed"], rule["generation"])).fetchone():
                return 0
            now = time.time()
            for ep in episodes:
                keys = discovery_keys(ep)
                date = published(ep)
                if date is not None and date > now:
                    continue
                added = db.executemany("INSERT OR IGNORE INTO daily_seen VALUES(?,?)",
                                       [(rule["feed"], key) for key in keys]).rowcount
                if added != len(keys):
                    continue
                try:
                    checked_episode(ep, rule["feed"])
                    if date is None or date < rule["since"]:
                        raise ValueError("Missing or pre-enrollment publication date; select manually if desired")
                    if existing_job(db, ep):
                        raise ValueError("Episode already in Studio; use manual review")
                    message = ""
                except ValueError as exc:
                    message = str(exc)
                self._insert(db, "daily", ep, rule["language"], rule["generation"], message=message)
                queued += not message
            db.execute("UPDATE daily_feeds SET last_scan=?,scan_error='' WHERE feed=?", (now, rule["feed"]))
        return queued

    def _live(self, item, *, task_id=None):
        with self.store.connection() as db:
            row = db.execute("SELECT f.* FROM daily_feeds f JOIN batch_items i ON i.feed=f.feed "
                             "AND i.generation=f.generation WHERE i.id=? AND i.origin='daily' AND f.enabled=1 "
                             "AND i.status IN ('queued','working') AND f.proof!=''", (item["id"],)).fetchone()
            if task_id and not db.execute("SELECT 1 FROM tasks t JOIN batch_items i ON i.task_id=t.id "
                                          "WHERE i.id=? AND t.id=? AND t.status='running' AND t.cancel=0",
                                          (item["id"], task_id)).fetchone():
                row = None
        if not row:
            raise ValueError("Daily enrollment or episode is no longer active")
        self._check_revision(row)
        return row

    def advance(self):
        """One reconciliation under worker.lock. SQLite also serializes disable/retry/API writers."""
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("UPDATE batch_items SET status='failed',message=(SELECT coalesce(nullif(message,''),status) "
                       "FROM tasks WHERE id=batch_items.task_id) WHERE status='working' AND task_id IN "
                       "(SELECT id FROM tasks WHERE status IN ('failed','cancelled','interrupted'))")
            item = db.execute("SELECT * FROM batch_items WHERE status='queued' AND NOT EXISTS "
                              "(SELECT 1 FROM tasks WHERE job_id=batch_items.job_id AND status IN "
                              "('queued','running')) ORDER BY created,rowid LIMIT 1").fetchone()
        if not item:
            return False
        try:
            if item["origin"] == "daily":
                self._live(item)
            job_id = item["job_id"]
            if not job_id:
                job = self.store.create(json.loads(item["episode"]), job_id=item["id"], language=item["language"],
                                        inherit_defaults=True)
                if job["id"] != item["id"]:
                    raise ValueError("Earlier Studio job exists; no scheduled upload allowed")
                job_id = job["id"]
            kind = "batch_private" if item["artifact_id"] else "batch_render"
            with self.store.connection() as db:
                db.execute("BEGIN IMMEDIATE")
                if not db.execute("SELECT 1 FROM batch_items WHERE id=? AND status='queued'",
                                  (item["id"],)).fetchone():
                    return True
                task_id = self.store.enqueue_in(db, job_id, kind, {"item_id": item["id"]})
                db.execute("UPDATE batch_items SET job_id=?,task_id=?,status='working',message=? WHERE id=?",
                           (job_id, task_id, kind, item["id"]))
        except ValueError as exc:
            with self.store.connection() as db:
                db.execute("UPDATE batch_items SET status='failed',message=? WHERE id=? AND status='queued'",
                           (str(exc)[:500], item["id"]))
        return True

    def execute(self, task, progress):
        from .readiness import SpeakerHold
        with self.store.connection() as db:
            item = db.execute("SELECT * FROM batch_items WHERE id=? AND job_id=? AND task_id=? AND status='working'",
                              (json.loads(task["input"])["item_id"], task["job_id"], task["id"])).fetchone()
        if not item:
            raise ValueError("Batch task is no longer authorized")
        rule = self._live(item, task_id=task["id"]) if item["origin"] == "daily" else None
        def hold(readiness):
            message = "; ".join(readiness["reasons"]) or "Resolve the substantial speaker in this episode"
            with self.store.connection() as db:
                db.execute("UPDATE batch_items SET status='held',artifact_id=NULL,message=? "
                           "WHERE id=? AND task_id=? AND status='working'", (message[:500],item["id"],task["id"]))
        if task["kind"] == "batch_render":
            try:
                artifact = prepare(self.store, item["job_id"], progress)
            except SpeakerHold as exc:
                hold(exc.readiness)
                return
            if artifact["job_id"] != item["job_id"] or artifact["snapshot"]["sample"] or (
                    artifact["snapshot"]["output_id"] != "episode"):
                raise ValueError("Expected this job's final full-episode artifact")
            with self.store.connection() as db:
                db.execute("UPDATE batch_items SET status=?,artifact_id=?,message='' WHERE id=? AND task_id=? "
                           "AND status='working'", ("queued" if rule else "complete", artifact["id"],
                                                    item["id"], task["id"]))
        elif task["kind"] == "batch_private" and rule and item["id"] == item["job_id"]:
            readiness = voice_status(self.store.get(item["job_id"]))
            if not readiness["ready"]:
                hold(readiness)
                return
            def still_enabled():
                try:
                    return (self._live(item, task_id=task["id"])["proof"] == rule["proof"]
                            and voice_status(self.store.get(item["job_id"]))["ready"])
                except ValueError:
                    return False
            artifact = self.store.artifact(item["artifact_id"])
            episode = self.store.get(item["job_id"])["episode"]
            if artifact["job_id"] != item["job_id"] or episode_key(episode) != item["identity"]:
                raise ValueError("Artifact does not belong to this scheduled episode")
            def transfer_progress(value, _message):
                progress(value, "Uploading privately to the enrolled channel")
            try:
                receipt = transfer(self.store, artifact["id"], rule["proof"], still_enabled, transfer_progress)
            except ValueError:
                latest = voice_status(self.store.get(item["job_id"]))
                if not latest["ready"]:
                    hold(latest)
                    return
                raise  # The uploader supplies user-safe, actionable errors.
            except Exception:
                raise RuntimeError("Unexpected private transfer error; check transfer history before retrying") from None
            if not isinstance(receipt, dict) or receipt.get("status") != "uploaded" or not isinstance(
                    receipt.get("id"), str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", receipt["id"]):
                raise ValueError("Private upload has no confirmed local receipt; reconcile before retry")
            # A completed transfer cannot be undone. Retain its local receipt even if disable raced the response.
            with self.store.connection() as db:
                db.execute("UPDATE batch_items SET status='complete',transfer_id=?,transfer_status=?,message='' "
                           "WHERE id=? AND task_id=? AND status IN ('working','cancelled')",
                           (receipt["id"], receipt["status"], item["id"], task["id"]))
        else:
            raise ValueError("Only newly discovered daily items may request a private upload")

    def release(self, item_id):
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            item = db.execute("SELECT * FROM batch_items WHERE id=?", (item_id,)).fetchone()
            if not item:
                raise KeyError("Batch item not found")
            if item["status"] != "held":
                raise Conflict("Only a held episode can be released")
            readiness = voice_status(self.store.get(item["job_id"]))
            if not readiness["ready"]:
                raise Conflict("; ".join(readiness["reasons"]) or "Resolve this episode's substantial speakers first")
            if item["origin"] == "daily":
                rule = db.execute("SELECT * FROM daily_feeds WHERE feed=? AND generation=? AND enabled=1 AND proof!=''",
                                  (item["feed"], item["generation"])).fetchone()
                if not rule:
                    raise Conflict("No live enrollment for this episode. Prepare locally for explicit review instead.")
                self._check_revision(rule)
            db.execute("UPDATE batch_items SET status='queued',task_id=NULL,artifact_id=NULL,message='' WHERE id=?",
                       (item_id,))
        return {"status":"queued"}

    def retry(self, item_id):
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            item = db.execute("SELECT * FROM batch_items WHERE id=?", (item_id,)).fetchone()
            if not item:
                raise KeyError("Batch item not found")
            if item["status"] != "failed":
                raise Conflict("Only failed batch items can be retried")
            if item["origin"] == "daily" and not db.execute(
                    "SELECT 1 FROM daily_feeds WHERE feed=? AND generation=? AND enabled=1",
                    (item["feed"], item["generation"])).fetchone():
                raise Conflict("Cannot retry an item from a disabled enrollment")
            db.execute("UPDATE batch_items SET status='queued',task_id=NULL,message='' WHERE id=?", (item_id,))
        return {"status": "queued"}

    def cancel_job(self, job_id):
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            self.store.cancel_in(db, job_id)
            db.execute("UPDATE batch_items SET status='cancelled',message='Job cancelled; completed stages preserved' "
                       "WHERE (job_id=? OR id=?) AND status IN ('queued','working','held')", (job_id, job_id))
