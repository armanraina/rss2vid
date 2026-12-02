"""Local, per-episode projection shared by the library and reviewed-backlog preflight."""
import json

from .audio import show_key
from .catalog import episode_identity
from .models import digest
from .pipeline import snapshot

STATES = ("new", "preparing", "held", "review", "ready", "uploading", "uploaded", "failed")


def voice_status(job):
    from .readiness import speaker_readiness
    return speaker_readiness(job)


def library_state(store, feed, status=None):
    if status is not None and status not in STATES:
        raise ValueError("Unknown library status filter")
    with store.connection() as db:
        db.execute("BEGIN")
        items = list(project(store, db, feed).values())
    counts = dict.fromkeys(STATES, 0)
    for item in items:
        counts[item["status"]] += 1
    return {"items": [i for i in items if status is None or i["status"] == status], "counts": counts}


def project(store, db, feed, *, identities=None, summary=False):
    """Read one SQLite snapshot. No network, file hashes or full edit histories while polling."""
    feed = show_key(feed)
    groups = {}
    def group(ep):
        key = episode_identity(db, ep)
        if identities is not None and key not in identities:
            return None
        return groups.setdefault(key, {"identity": key, "feed": feed, "jobs": [], "items": []})
    for row in db.execute("SELECT job_id AS id,episode AS ep FROM episode_status "
                          "WHERE feed_key=? ORDER BY rowid", (feed,)):
        g = group(json.loads(row["ep"]))
        if g is not None:
            g["jobs"].append(row["id"])
    for row in db.execute("SELECT b.* FROM batch_feed_index f JOIN batch_items b ON b.id=f.item_id "
                          "WHERE f.feed_key=? ORDER BY b.created DESC,b.rowid DESC", (feed,)):
        g = group(json.loads(row["episode"]))
        if g is not None:
            g["items"].append(row)
    transfers = bool(db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='youtube_transfers'").fetchone())
    return {key: _project_episode(store, db, g, transfers, summary) for key, g in groups.items()}


def _read_job(store, db, job_id, summary):
    if not summary:
        data = db.execute("SELECT json_remove(data,'$.history') FROM jobs WHERE id=?", (job_id,)).fetchone()
        return store._audio_job(db, json.loads(data[0]))
    data = db.execute("SELECT data FROM episode_status WHERE job_id=?", (job_id,)).fetchone()
    job = json.loads(data[0])
    if job.get("local_audio"):
        from .episode_audio import source_issue
        issue = source_issue(job, store.root / "jobs" / job_id)
        if issue:
            job["source_issue"] = issue
    return job


def _project_episode(store, db, group, transfers, summary=False):
    ids, items = group["jobs"], group["items"]
    row = next((i for i in items if i["status"] not in ("skipped", "cancelled")), items[0] if items else None)
    job_id = (row["job_id"] if row else None) or next(iter(ids), None)
    item = {"identity": group["identity"], "feed": group["feed"], "job_id": job_id,
            "item_id": row["id"] if row else None, "status": "new", "message": "",
            "artifact_id": None, "transfer_id": None, "retryable": False, "releasable": False}
    def set_state(status, message="", **changes):
        return {**item, "status": status, "message": message, **changes}
    def voice_hold(job):
        readiness = job["readiness"] if summary else voice_status(job)
        count = len(readiness["unresolved"])
        return set_state("held", f"{count} voice{'s' if count != 1 else ''} to confirm",
                         releasable=bool(row and row["status"] == "held"))

    delivered = next((i for i in items if i["transfer_status"] == "uploaded"), None)
    if delivered:
        return set_state("uploaded", "Private upload accepted", transfer_id=delivered["transfer_id"])
    params = ",".join("?" for _ in ids)
    if ids and transfers:
        previous = db.execute(f"SELECT t.id,t.status,a.job_id,t.artifact_id FROM youtube_transfers t "
                              f"JOIN artifacts a ON a.id=t.artifact_id WHERE a.job_id IN ({params}) AND "
                              "json_extract(a.data,'$.snapshot.output_id')='episode' AND "
                              "json_extract(a.data,'$.snapshot.sample')=0 AND t.status<>'manual_only' "
                              "ORDER BY (t.status='uploaded') DESC,t.created DESC,t.rowid DESC LIMIT 1", ids).fetchone()
        if previous:
            item.update(transfer_id=previous["id"], artifact_id=previous["artifact_id"], job_id=previous["job_id"])
            if previous["status"] == "uploaded":
                return set_state("uploaded", "YouTube accepted this episode")
            pending = db.execute("SELECT 1 FROM tasks WHERE job_id=? AND kind IN ('batch_private','youtube-upload') "
                                 "AND status IN ('queued','running')", (previous["job_id"],)).fetchone()
            if pending:
                return set_state("uploading", "Transfer already queued")
            if row and row["status"] == "held":
                return set_state("held", row["message"], releasable=True)
            return set_state("failed", "Check the existing transfer in YouTube before retrying",
                             retryable=bool(row and row["status"] == "failed"), failure_kind="transfer")
    held_job = None
    if row and row["status"] == "held":
        if not job_id:
            return set_state("held", row["message"], releasable=True)
        held_job = _read_job(store, db, job_id, summary)
        if not (held_job["readiness"] if summary else voice_status(held_job))["ready"]:
            return voice_hold(held_job)
        # Clear the displayed blocker, not the queue's consent gate. GET never queues media.
    if row and row["status"] in ("queued", "working"):
        return set_state("uploading" if row["artifact_id"] else "preparing", row["message"])
    if ids:
        active = db.execute(f"SELECT kind,job_id FROM tasks WHERE job_id IN ({params}) AND status IN ('queued','running') "
                            "ORDER BY created LIMIT 1", ids).fetchone()
        if active:
            return set_state("uploading" if active["kind"] in ("youtube-upload", "batch_private") else "preparing",
                             "Episode already has queued or running work", job_id=active["job_id"])
    if row and row["status"] == "failed":
        failed = db.execute("SELECT id,kind,status,created,rowid AS sequence FROM tasks WHERE id=?",
                            (row["task_id"],)).fetchone()
        latest = _latest_preparation(db, job_id) if job_id else None
        superseded = bool(failed and failed["kind"] in ("workflow", "render", "batch_render") and
                          (failed["status"] in ("interrupted", "cancelled") or
                           latest and latest["status"] == "succeeded" and
                           (latest["created"], latest["sequence"]) > (failed["created"], failed["sequence"])))
        if not superseded:
            return set_state("failed", row["message"] or "Episode preparation could not finish",
                             retryable=True, failure_kind="transfer" if row["transfer_status"] else "preparation")
    if not job_id:
        return set_state("new", row["message"] if row else "")
    # Older stores may already contain multiple jobs for what the catalog now resolves as one episode.
    # Never hide a substantial guest behind another saved version that happens to be approved.
    priority = {"held": 5, "ready": 4, "review": 3, "failed": 2, "new": 1}
    states = (_job_state(store, db, j, set_state, summary, held_job if j == job_id else None)
              for j in dict.fromkeys([job_id, *ids]))
    return max(states, key=lambda s: priority[s["status"]])


def _latest_preparation(db, job_id):
    return db.execute("SELECT id,status,message,created,rowid AS sequence FROM tasks WHERE job_id=? AND "
                      "(kind IN ('workflow','batch_render') OR kind='render' AND "
                      "coalesce(json_extract(input,'$.output_id'),'episode')='episode') "
                      "ORDER BY created DESC,rowid DESC LIMIT 1", (job_id,)).fetchone()


def _job_state(store, db, job_id, make, summary=False, job=None):
    def set_state(status, message="", **changes):
        return make(status, message, job_id=job_id, **changes)
    if job is None:
        job = _read_job(store, db, job_id, summary)
    if job.get("source_issue"):
        return set_state("failed", job["source_issue"], failure_kind="source")
    readiness = job["readiness"] if summary else voice_status(job)
    if readiness["unresolved"]:
        count = len(readiness["unresolved"])
        return set_state("held", f"{count} voice{'s' if count != 1 else ''} to confirm")
    artifacts = db.execute("SELECT id,json_extract(data,'$.key') AS key,json_extract(data,'$.decision') decision "
                           "FROM artifacts WHERE job_id=? AND json_extract(data,'$.snapshot.output_id')='episode' "
                           "AND json_extract(data,'$.snapshot.sample')=0 ORDER BY rowid DESC", (job_id,)).fetchall()
    if artifacts:
        if summary:
            # A saved file is not proof of a current approved render. The opened
            # episode and transfer preflight still perform the exact version check.
            return set_state("review", "A full video is saved. Opening review checks it against your latest edits.",
                             artifact_id=artifacts[0]["id"], version_check_required=True)
        try:
            key = digest(snapshot(job, "episode", False))
        except ValueError:
            key = None
        current = next((a for a in artifacts if a["key"] == key), None)
        if current:
            approved = current["decision"] == "approved" and readiness["ready"]
            return set_state("ready" if approved else "review", "Reviewed final" if approved else "Review current final",
                             artifact_id=current["id"])
        return set_state("review", "Render a current full episode")
    last = _latest_preparation(db, job_id)
    if last and last["status"] == "failed":
        return set_state("failed", last["message"] or "Episode preparation could not finish",
                         failure_kind="preparation")
    if last and last["status"] in ("interrupted", "cancelled"):
        return set_state("review" if job.get("source") else "new",
                         "Preparation stopped; continue from saved progress when ready",
                         continue_preparation=True)
    return set_state("review" if job.get("source") else "new")
