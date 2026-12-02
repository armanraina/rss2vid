from __future__ import annotations

import json
import shutil
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

from .models import Brand, Clip, Cue, digest, file_hash, identifier, validate_edit
from .audio import SHOW_FEED, effective_mode, show_key
from .job_history import assignment_history, read_history, save_job


class Conflict(ValueError):
    pass


BATCH_TASKS = ("(kind IN ('batch_render','batch_private') OR "
               "(kind='youtube-upload' AND json_extract(input,'$.reviewed_batch')=1))")


class Store:
    def __init__(self, root: Path):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        with self.connection() as db:
            db.executescript("""
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS jobs(
                    id TEXT PRIMARY KEY, identity TEXT UNIQUE, data TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS tasks(
                    id TEXT PRIMARY KEY, job_id TEXT NOT NULL, kind TEXT NOT NULL,
                    input TEXT NOT NULL, status TEXT NOT NULL, progress REAL DEFAULT 0,
                    message TEXT DEFAULT '', created REAL NOT NULL,
                    heartbeat REAL DEFAULT 0, cancel INTEGER DEFAULT 0);
                CREATE TABLE IF NOT EXISTS artifacts(
                    id TEXT PRIMARY KEY, job_id TEXT NOT NULL, data TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS show_audio(
                    feed TEXT PRIMARY KEY, revision INTEGER NOT NULL, mode TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS show_profiles(
                    feed TEXT PRIMARY KEY, revision INTEGER NOT NULL, data TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS preview_requests(
                    job_id TEXT PRIMARY KEY, snapshot TEXT NOT NULL, updated REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS voice_queries(
                    job_id TEXT NOT NULL, speaker_id TEXT NOT NULL, fingerprint TEXT NOT NULL,
                    data TEXT NOT NULL, PRIMARY KEY(job_id,speaker_id));
                CREATE TABLE IF NOT EXISTS voice_references(
                    id TEXT PRIMARY KEY, feed TEXT NOT NULL, person_id TEXT NOT NULL,
                    job_id TEXT NOT NULL, speaker_id TEXT NOT NULL, data TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS feed_catalog(
                    feed TEXT PRIMARY KEY, updated REAL NOT NULL, error TEXT NOT NULL,
                    revision INTEGER NOT NULL, offset INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS episode_catalog(
                    feed TEXT NOT NULL, identity TEXT NOT NULL, ordinal INTEGER NOT NULL,
                    data TEXT NOT NULL, PRIMARY KEY(feed,identity), UNIQUE(feed,ordinal));
                CREATE TABLE IF NOT EXISTS episode_aliases(
                    feed TEXT NOT NULL, kind TEXT NOT NULL, value TEXT NOT NULL, identity TEXT NOT NULL,
                    PRIMARY KEY(feed,kind,value,identity));
                CREATE TABLE IF NOT EXISTS library_feeds(
                    feed TEXT PRIMARY KEY, url TEXT NOT NULL, title TEXT NOT NULL,
                    artwork TEXT NOT NULL, language TEXT NOT NULL, updated REAL NOT NULL, error TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS production_settings(
                    scope TEXT NOT NULL, key TEXT NOT NULL, revision INTEGER NOT NULL, data TEXT NOT NULL,
                    PRIMARY KEY(scope,key));
                CREATE TABLE IF NOT EXISTS show_destinations(
                    feed TEXT PRIMARY KEY, revision INTEGER NOT NULL,
                    channel_id TEXT NOT NULL, channel_title TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS camera_recordings(
                    id TEXT PRIMARY KEY, feed TEXT NOT NULL, path TEXT NOT NULL,
                    identity TEXT NOT NULL, info TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS camera_links(
                    job_id TEXT PRIMARY KEY, recording_id TEXT NOT NULL, alignment TEXT);
                CREATE TABLE IF NOT EXISTS camera_position_runs(
                    job_id TEXT NOT NULL,source_key TEXT NOT NULL,revision INTEGER NOT NULL,data TEXT NOT NULL,
                    PRIMARY KEY(job_id,source_key));
                CREATE TABLE IF NOT EXISTS camera_seating_templates(
                    feed TEXT PRIMARY KEY,revision INTEGER NOT NULL,data TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS camera_seating_confirmations(
                    feed TEXT NOT NULL,recording_id TEXT NOT NULL,data TEXT NOT NULL,
                    PRIMARY KEY(feed,recording_id));
                CREATE TABLE IF NOT EXISTS episode_audio_timelines(
                    job_id TEXT NOT NULL, source_hash TEXT NOT NULL, data TEXT NOT NULL,
                    PRIMARY KEY(job_id,source_hash));
                CREATE TABLE IF NOT EXISTS episode_audio_imports(
                    job_id TEXT NOT NULL, source_hash TEXT NOT NULL, name TEXT NOT NULL,
                    duration_us INTEGER NOT NULL, PRIMARY KEY(job_id,source_hash));
                CREATE TABLE IF NOT EXISTS transcript_refreshes(
                    job_id TEXT NOT NULL,source_hash TEXT NOT NULL,policy TEXT NOT NULL,
                    task_id TEXT NOT NULL,attempts INTEGER NOT NULL,
                    PRIMARY KEY(job_id,source_hash,policy));
                CREATE TABLE IF NOT EXISTS ad_edits(
                    job_id TEXT NOT NULL,source_hash TEXT NOT NULL,data TEXT NOT NULL,
                    PRIMARY KEY(job_id,source_hash));
                CREATE TABLE IF NOT EXISTS photo_queries(
                    key TEXT PRIMARY KEY,job_id TEXT NOT NULL,created REAL NOT NULL,data TEXT NOT NULL);
                CREATE INDEX IF NOT EXISTS photo_queries_age ON photo_queries(created);
            """)
            db.execute("INSERT OR IGNORE INTO show_audio VALUES(?,0,'light')", (SHOW_FEED,))
        from .job_history import migrate
        migrate(self)
        from .episode_status import install
        install(self)

    def _audio_job(self, db, job: dict) -> dict:
        from .catalog import resolve
        job = {**job,"episode":resolve(db,job["episode"])}
        from .production import layers, resolve_job
        job = resolve_job(db,job)
        ad = db.execute("SELECT data FROM ad_edits WHERE job_id=? AND source_hash=?",
                        (job["id"], job["source_hash"])).fetchone()
        job = {**job, "ad_review": json.loads(ad["data"]) if ad else {}}
        key = show_key(job["episode"]["feed"])
        row = db.execute("SELECT revision,mode FROM show_audio WHERE feed=?", (key,)).fetchone()
        settings = {"show_key": key, "show_revision": row["revision"] if row else 0,
                    "show_mode": layers(db,job["episode"]["feed"])["values"]["audio_mode"],
                    "episode_mode": job.get("audio_mode", "inherit")}
        value = {**job, "audio_settings": settings}
        if job.get("local_audio"):
            from .episode_audio import source_issue
            issue = source_issue(job, self.job_dir(job["id"]))
            if issue:
                value["source_issue"] = issue
        settings["effective_mode"] = effective_mode(value)
        return value

    def set_show_audio(self, job_id: str, revision: int, mode: str) -> dict:
        if mode not in ("original", "light"):
            raise ValueError("Choose original audio or light noise reduction and leveling")
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT data FROM jobs WHERE id=?", (job_id,)).fetchone()
            if not row:
                raise KeyError("Job not found")
            job = self._audio_job(db, json.loads(row["data"]))
            current = job["audio_settings"]
            if current["show_revision"] != revision:
                raise Conflict("Another edit changed this show's audio default. Reload before saving.")
            if current["show_mode"] != mode:
                db.execute("INSERT INTO show_audio VALUES(?,?,?) ON CONFLICT(feed) DO UPDATE "
                           "SET revision=excluded.revision,mode=excluded.mode",
                           (current["show_key"], revision + 1, mode))
            return self._audio_job(db, job)

    @contextmanager
    def connection(self):
        db = sqlite3.connect(self.root / "review.sqlite3", timeout=15)
        db.row_factory = sqlite3.Row
        from .episode_status import register
        register(db)
        from .task_lanes import lane
        db.create_function("task_lane",2,lane,deterministic=True)
        try:
            with db:
                yield db
        finally:
            db.close()

    def job_dir(self, job_id: str) -> Path:
        if len(job_id) != 32 or any(c not in "0123456789abcdef" for c in job_id):
            raise ValueError("Invalid job ID")
        path = self.root / "jobs" / job_id
        path.mkdir(parents=True, exist_ok=True)
        return path

    def create(self, episode: dict, *, job_id: str | None = None, language: str = "en",
               inherit_defaults: bool = False) -> dict:
        identity = digest([episode["feed"], episode.get("guid") or episode["url"]])
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            from .catalog import existing_job
            known_id = existing_job(db, episode)
            if known_id:
                existing = db.execute("SELECT data FROM jobs WHERE id=?", (known_id,)).fetchone()
                return self._audio_job(db, json.loads(existing["data"]))
            job = {"id": job_id or identifier(), "revision": 0, "transcript_revision": 0,
                   "title": episode["title"][:200], "episode": episode, "language": language,
                   "stage": "Selected", "source": "", "source_hash": "", "duration_us": 0,
                   "cues": [], "clips": [], "brand": Brand(show=episode.get("show", "Podcast")[:100]
                                                         or "Podcast").model_dump(),
                   "created": time.time(), "history": [], "speakers": [], "speaker_turns": []}
            from .profiles import apply_show_profile
            job = apply_show_profile(self, job)
            if inherit_defaults:
                job.update(settings_version=1,settings_overrides={})
            db.execute("INSERT INTO jobs VALUES(?,?,?)",
                       (job["id"], identity, json.dumps(job)))
        self.job_dir(job["id"])
        return self.get(job["id"])

    def get(self, job_id: str, *, history=True) -> dict:
        with self.connection() as db:
            row = db.execute("SELECT data FROM jobs WHERE id=?", (job_id,)).fetchone()
            if not row:
                raise KeyError("Job not found")
            raw = json.loads(row["data"])
            if history:
                raw["history"] = [*read_history(db, job_id, raw["source_hash"]), *raw.get("history", [])]
            else:
                raw["_assignment_history"] = assignment_history(db, job_id, raw["source_hash"])
                raw["history"] = []
            value = self._audio_job(db, raw)
            from .camera import describe, linked
            recording = linked(db, job_id)
            if recording:
                value["camera"] = describe(recording, value["source_hash"])
                from .camera_positions import describe as positions
                value["camera_positions"] = positions(db,value)
            return value

    def list(self) -> list[dict]:
        with self.connection() as db:
            ids = [row[0] for row in db.execute("SELECT id FROM jobs ORDER BY rowid DESC")]
        return [self.get(job_id) for job_id in ids]

    def project_summaries(self) -> list[dict]:
        with self.connection() as db:
            return [dict(row) for row in db.execute(
                "SELECT job_id AS id,title,stage,duration_us FROM episode_status ORDER BY rowid DESC")]

    def library_item(self, job_id):
        with self.connection() as db:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='batch_items'").fetchone():
                return None
            row = db.execute("SELECT id,status,message,origin FROM batch_items WHERE job_id=? "
                             "ORDER BY created DESC,rowid DESC LIMIT 1",(job_id,)).fetchone()
            return dict(row) if row else None

    def save_pipeline(self, job: dict):
        if job.get("settings_version")==1 and job.get("settings_info"):
            from .production import episode_values
            overrides = dict(job.get("settings_overrides",{}))
            for key,value in episode_values(job).items():
                if job["settings_info"]["values"].get(key)!=value:
                    overrides[key] = value
            if job.get("audio_mode","inherit")!="inherit":
                overrides["audio_mode"] = job["audio_mode"]
            job = {**job,"settings_overrides":overrides}
        stored = {key: value for key, value in job.items()
                  if key not in ("audio_settings","settings_info","camera","camera_positions","camera_style","ad_review","source_issue")}
        with self.connection() as db:
            save_job(db, stored, expected_epoch=job.get("source_epoch", 0))

    def edit(self, job_id: str, revision: int, changes: dict, *, confirmed_portraits=frozenset()) -> dict:
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT data FROM jobs WHERE id=?", (job_id,)).fetchone()
            if not row:
                raise KeyError("Job not found")
            job = json.loads(row["data"])
            if job["revision"] != revision:
                raise Conflict("Another edit changed this job. Reload before saving.")
            from .production import capture_changes
            changes = capture_changes(db,job,changes)
            active = db.execute("SELECT 1 FROM tasks WHERE job_id=? AND kind IN "
                                "('download','transcribe','diarize','batch_render','batch_private') "
                                "AND status IN ('queued','running')",
                                (job_id,)).fetchone()
            if active:
                raise Conflict("Wait for source/transcription/speaker preparation before editing")
            workflow = db.execute("SELECT status FROM tasks WHERE job_id=? AND kind='workflow' "
                                  "AND status IN ('queued','running')", (job_id,)).fetchone()
            if workflow and (workflow["status"] == "queued" or
                             job.get("workflow", {}).get("phase") not in ("preview", "ready", "held")):
                raise Conflict("Wait for source/transcription/speaker preparation before editing")
            if "audio_mode" in changes and changes["audio_mode"] not in ("inherit", "original", "light"):
                raise ValueError("Choose inherited, original or light episode audio")
            old_cues = job["cues"]
            previous_groups = {group["id"]: group for group in job.get("speakers", [])}
            if any(key in changes and changes[key] != job.get(key, []) for key in ("speakers", "speaker_turns")):
                job["history"].append({"speaker_revision": job["revision"], "cues": old_cues,
                                       "speakers": job.get("speakers", []),
                                       "speaker_turns": job.get("speaker_turns", [])})
            job.update(changes)
            if "cues" in changes:
                texts = {cue["id"]: cue["text"] for cue in job["cues"]}
                for correction in job.get("transcript_corrections", []):
                    if correction["status"] == "applied" and texts.get(correction["cue_id"]) != correction["after"]:
                        correction["status"] = ("reverted" if texts.get(correction["cue_id"]) == correction["before"]
                                                else "edited")
            for identity in previous_groups.keys() - {group["id"] for group in job.get("speakers", [])}:
                db.execute("DELETE FROM voice_references WHERE job_id=? AND speaker_id=?", (job_id,identity))
                db.execute("DELETE FROM voice_queries WHERE job_id=? AND speaker_id=?", (job_id,identity))
            for group in job.get("speakers", []):
                previous = previous_groups.get(group["id"])
                if (previous and (group["name"] != previous["name"] or not group["confirmed"])
                        and group["id"] not in confirmed_portraits):
                    group["portrait_confirmed"] = False
                if previous and (group.get("person_id") != previous.get("person_id") or
                                 not group.get("portrait_confirmed")):
                    db.execute("DELETE FROM voice_references WHERE job_id=? AND speaker_id=?", (job_id,group["id"]))
            if job.get("speakers") or job.get("speaker_turns") or any(c.get("speaker_id") for c in job["cues"]):
                from .speakers import assign_cues, resolve_speakers
                if "speaker_turns" in changes or "cues" in changes or "voice_passages" in changes:
                    from .voice_passages import effective_turns
                    job["cues"] = assign_cues(job["cues"], effective_turns(job))
                resolve_speakers(job)
            from .visuals import validate_assets
            validate_assets(job, self.job_dir(job_id))
            if job["cues"] != old_cues:
                job["transcript_revision"] += 1
            validate_edit([Cue(**c) for c in job["cues"]],
                          [Clip(**c) for c in job["clips"]], job["duration_us"])
            job["revision"] += 1
            save_job(db, job)
        if job.get("workflow", {}).get("auto_preview"):
            from .workflow import request_preview
            request_preview(self, job_id)
        return self.get(job_id)

    def enqueue(self, job_id: str, kind: str, inputs: dict) -> str:
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            return self.enqueue_in(db, job_id, kind, inputs)

    def enqueue_in(self, db, job_id: str, kind: str, inputs: dict) -> str:
        busy = db.execute("SELECT kind FROM tasks WHERE job_id=? "
                          "AND status IN ('queued','running')", (job_id,)).fetchall()
        if any(not (kind!=row["kind"] and {kind,row["kind"]}<=
                    {"camera-align","camera-positions","transcript-refresh"} and
                    "transcript-refresh" in {kind,row["kind"]}) for row in busy):
            raise Conflict("This job already has queued or running work")
        source = db.execute("SELECT coalesce(json_extract(data,'$.source_epoch'),0) FROM jobs WHERE id=?", (job_id,)).fetchone()
        if source:
            if inputs.get("source_epoch", source[0]) != source[0]:
                raise Conflict("Episode audio changed. Reload before starting work on the new timeline.")
            if source[0]:
                inputs = {**inputs, "source_epoch": source[0]}
        task_id = identifier()
        db.execute("INSERT INTO tasks(id,job_id,kind,input,status,created) VALUES(?,?,?,?,?,?)",
                   (task_id, job_id, kind, json.dumps(inputs), "queued", time.time()))
        return task_id

    def tasks(self, job_id: str) -> list[dict]:
        with self.connection() as db:
            return [dict(row) for row in db.execute(
                "SELECT id,kind,status,progress,message,cancel FROM tasks WHERE job_id=? "
                "ORDER BY created DESC LIMIT 30", (job_id,))]

    def claim(self, *, batch_only: bool = False, lane: str | None = None) -> dict | None:
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            scope = " AND " + BATCH_TASKS if batch_only else ""
            params = ()
            if lane is not None:
                from .task_lanes import LANES
                if lane not in LANES:
                    raise ValueError("Unknown worker lane")
                if db.execute("SELECT 1 FROM tasks WHERE status='running' AND task_lane(kind,input)=?",
                              (lane,)).fetchone():
                    return None
                scope += " AND task_lane(kind,input)=?"
                params = (lane,)
            row = db.execute("SELECT * FROM tasks WHERE status='queued'" + scope +
                             " ORDER BY created,rowid LIMIT 1",params).fetchone()
            if not row:
                return None
            db.execute("UPDATE tasks SET status='running',heartbeat=? WHERE id=?",
                       (time.time(), row["id"]))
            from .episode_progress import record
            record(db, row, 0, claimed=True)
            return dict(row)

    def progress(self, task_id: str, progress: float, message: str):
        with self.connection() as db:
            db.execute("UPDATE tasks SET progress=?,message=?,heartbeat=? WHERE id=?",
                       (progress, message[:500], time.time(), task_id))
            task = db.execute("SELECT id,job_id,kind FROM tasks WHERE id=?", (task_id,)).fetchone()
            if task:
                from .episode_progress import record
                record(db, task, progress)

    def finish(self, task_id: str, status: str, message: str = ""):
        with self.connection() as db:
            db.execute("UPDATE tasks SET status=?,message=?,progress=? WHERE id=?",
                       (status, message[:500], 1 if status == "succeeded" else 0, task_id))

    def cancel(self, job_id: str):
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            self.cancel_in(db, job_id)

    def cancel_in(self, db, job_id: str):
        row = db.execute("SELECT data FROM jobs WHERE id=?", (job_id,)).fetchone()
        if row:
            job = json.loads(row["data"])
            if job.get("workflow"):
                job["workflow"].update(auto_preview=False, phase="paused", preview_pending=False)
                save_job(db, job)
        db.execute("DELETE FROM preview_requests WHERE job_id=?", (job_id,))
        db.execute("UPDATE tasks SET status='cancelled' WHERE job_id=? AND status='queued'", (job_id,))
        db.execute("UPDATE tasks SET cancel=1 WHERE job_id=? AND status='running'", (job_id,))

    def recover(self, *, batch_only: bool = False):
        with self.connection() as db:
            scope = " AND " + BATCH_TASKS if batch_only else ""
            if not batch_only:
                db.execute("UPDATE tasks SET status='interrupted',message='Open YouTube to confirm and resume' "
                           "WHERE kind='youtube-upload' AND status='queued' AND "
                           "coalesce(json_extract(input,'$.reviewed_batch'),0)<>1")
            from .task_lanes import RESUMABLE
            db.execute("UPDATE tasks SET status='queued',message='Resuming saved stage after restart' "
                       "WHERE status='running' AND cancel=0 AND kind IN (" +
                       ",".join("?" for _ in RESUMABLE) + ")" + scope,RESUMABLE)
            db.execute("UPDATE tasks SET status='interrupted',message='Worker stopped; retry stage' "
                       "WHERE status='running'" + scope)

    def add_artifact(self, job_id: str, snap: dict, directory: Path, hashes: dict) -> dict:
        manifest = directory / "manifest.json"
        provenance = json.loads(manifest.read_text(encoding="utf-8")).get("provenance", {}) if manifest.is_file() else {}
        artifact = {"id": identifier(), "job_id": job_id, "snapshot": snap,
                    "key": digest(snap), "directory": str(directory.relative_to(self.job_dir(job_id))),
                    "hashes": hashes, "provenance": provenance,
                    "decision": "needs review", "note": "", "history": []}
        with self.connection() as db:
            for row in db.execute("SELECT data FROM artifacts WHERE job_id=?", (job_id,)):
                previous = json.loads(row["data"])
                if previous["key"] == artifact["key"]:
                    return previous
            db.execute("INSERT INTO artifacts VALUES(?,?,?)",
                       (artifact["id"], job_id, json.dumps(artifact)))
        return artifact

    def artifacts(self, job_id: str) -> list[dict]:
        from .pipeline import snapshot
        job = self.get(job_id, history=False)
        with self.connection() as db:
            values = [json.loads(r["data"]) for r in
                      db.execute("SELECT data FROM artifacts WHERE job_id=? ORDER BY rowid DESC", (job_id,))]
        current_keys = {}
        for artifact in values:
            snap = artifact["snapshot"]
            inputs = (snap["output_id"], snap["sample"], snap["start_us"] if snap["sample"] else None,
                      snap["end_us"] - snap["start_us"] if snap["sample"] else 10_000_000)
            if inputs not in current_keys:
                try:
                    current_keys[inputs] = digest(snapshot(job, *inputs))
                except ValueError:
                    current_keys[inputs] = None
            artifact["stale"] = current_keys[inputs] != artifact["key"]
            artifact["sample"] = snap["sample"]
            from .photo_credits import credit_text
            artifact["photo_credit_text"] = credit_text(snap)
        return values

    def artifact(self, artifact_id: str) -> dict:
        with self.connection() as db:
            row = db.execute("SELECT job_id FROM artifacts WHERE id=?", (artifact_id,)).fetchone()
        if not row:
            raise KeyError("Artifact not found")
        return next(a for a in self.artifacts(row["job_id"]) if a["id"] == artifact_id)

    def verified_dir(self, artifact: dict) -> Path:
        with self.connection() as db:
            local = db.execute("SELECT json_extract(data,'$.source') AS name,json_extract(data,'$.source_hash') AS sha "
                               "FROM jobs WHERE id=? AND json_extract(data,'$.local_audio') IS NOT NULL",
                               (artifact["job_id"],)).fetchone()
        if local:
            from .episode_audio import REPAIR
            source = self.job_dir(artifact["job_id"]) / local["name"]
            if not source.is_file() or source.resolve().parent != source.parent or file_hash(source) != local["sha"]:
                raise ValueError(REPAIR)
        camera = artifact.get("snapshot", {}).get("camera")
        if camera:
            from .camera import resolve_file
            resolve_file(self, artifact["job_id"], camera["recording_id"])
        path = self.job_dir(artifact["job_id"]) / artifact["directory"]
        for name, expected in artifact["hashes"].items():
            file = path / name
            if not file.is_file() or file_hash(file) != expected:
                raise ValueError("Artifact is missing or corrupt; render again before review/export")
        return path

    def decide(self, artifact_id: str, decision: str, note: str) -> dict:
        if decision not in ("approved", "rejected"):
            raise ValueError("Review decision must be approved or rejected")
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            artifact = self.artifact(artifact_id)
            if artifact["stale"] or artifact["sample"]:
                raise ValueError("A stale artifact or non-final sample cannot be approved/rejected")
            self.verified_dir(artifact)
            return self.record_decision_in(db,artifact,decision,note)

    def record_decision_in(self, db, artifact: dict, decision: str, note: str) -> dict:
        """Record a decision after the caller has verified the current artifact bytes."""
        if decision not in ("approved","rejected") or artifact["stale"] or artifact["sample"]:
            raise ValueError("Only a current final artifact can receive an approved/rejected decision")
        artifact["history"].append({"decision":decision,"note":note,"at":time.time()})
        artifact.update(decision=decision,note=note)
        for key in ("stale","sample","photo_credit_text"):
            artifact.pop(key,None)
        db.execute("UPDATE artifacts SET data=? WHERE id=?",(json.dumps(artifact),artifact["id"]))
        return artifact

    def export(self, job_id: str, *, artifact_id: str | None = None) -> Path:
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            eligible = [a for a in self.artifacts(job_id) if a["decision"] == "approved"
                        and not a["stale"] and not a["sample"]
                        and (artifact_id is None or a["id"]==artifact_id)]
            if not eligible:
                raise ValueError("No approved current artifacts to export")
            sources = [(a, self.verified_dir(a)) for a in eligible]
            parent = self.job_dir(job_id) / "exports"
            directory = parent / identifier()
            staging = parent / (directory.name + ".partial")
            staging.mkdir(parents=True)
            for artifact, source in sources:
                dest = staging / artifact["snapshot"]["output_id"] / artifact["key"]
                shutil.copytree(source, dest)
                for name, expected in artifact["hashes"].items():
                    if file_hash(dest / name) != expected:
                        raise ValueError("Export checksum changed during copy; no completed export")
                from .photo_credits import credit_text
                credits = credit_text(artifact["snapshot"])
                if credits:
                    (dest / "photo-credits.txt").write_text(credits+"\n",encoding="utf-8")
            (staging / "review.json").write_text(
                json.dumps({"job": job_id, "artifacts": eligible}, indent=2), encoding="utf-8")
            staging.rename(directory)
        return directory
