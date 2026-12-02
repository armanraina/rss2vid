"""Worker-only, bounded catch-up when current host references become available."""
import json

from .host_initialization import enabled
from .models import digest

EPISODE_LIMIT = 32
SCAN_LIMIT = 100
QUEUE_LIMIT = 4
INTERVAL_SECONDS = 5


def eligible(job):
    return bool(job.get("workflow", {}).get("phase") in ("held", "ready", "preview") and
                job.get("cues") and job.get("speakers") and job.get("source") and
                job.get("source_hash") and not job.get("source_issue"))


def context(job, usable):
    from .voice_matching import AUTO_POLICY, _reference_key, fingerprint
    from .voice_passages import POLICY, context as passage_context
    return digest([job.get("source_epoch", 0), fingerprint(job, ""), _reference_key(usable), AUTO_POLICY,
                   POLICY, passage_context(job)])


def _improved_gap_context(job, plan):
    from .voice_passages import basis
    state = job.get("voice_passages") or {}
    return bool(state and plan and not any(identity for identity,_,_ in plan)
                and state.get("basis") != basis(job))


def source_ready(store, job):
    from .episode_audio import source_issue
    directory = store.root / "jobs" / job["id"]
    source = directory / job.get("source", "")
    return source.resolve().parent == directory and source.is_file() and not source_issue(job, directory)


def status(store, db, job, profile, usable, pending, current_task=None):
    if not enabled(profile) or not eligible(job) or not any(r["recurring_host"] for r in usable):
        return None
    if not source_ready(store, job):
        return {"state":"blocked", "episode_limit":EPISODE_LIMIT, "task_id":None}
    if current_task:
        return {"state":current_task["status"], "episode_limit":EPISODE_LIMIT, "task_id":current_task["id"]}
    if not pending:
        return {"state":"complete", "episode_limit":EPISODE_LIMIT, "task_id":None}
    entries = profile.get("host_comparison_followup", {}).get("jobs", {})
    entry = entries.get(job["id"], {})
    if entry.get("context") == context(job, usable):
        task = db.execute("SELECT status FROM tasks WHERE id=?", (entry["task_id"],)).fetchone()
        state = task["status"] if task else "interrupted"
        if state == "succeeded":
            state = "pending" if _improved_gap_context(job,pending) else "limit_reached"
    else:
        state = "pending" if job["id"] in entries or len(entries) < EPISODE_LIMIT else "limit_reached"
    return {"state":state, "episode_limit":EPISODE_LIMIT, "task_id":entry.get("task_id")}


def reconcile(store, *, feed=None):
    """Queue once per acoustic/reference generation; failures require deliberate retry.

    The ledger and tasks are committed together without changing settings revisions.
    Busy jobs are deferred, not consumed. Only metadata is read here; each queued
    task uses the existing capped comparison and its source/People/reference CAS.
    """
    from .profiles import _read
    from .voice_matching import _comparison_plan, _reference_key, _reference_state
    queued = []
    with store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        profiles = db.execute(
            "SELECT feed FROM show_profiles WHERE json_extract(data,'$.voice_matching_enabled')=1 "
            "AND json_extract(data,'$.auto_reuse_hosts_enabled')=1 "
            "AND json_extract(data,'$.host_fingerprint_consent')=1" +
            (" AND feed=?" if feed else ""), (feed,) if feed else ()).fetchall()
        for row in profiles:
            profile = _read(db, row["feed"])
            if not enabled(profile):
                continue
            references, all_usable, _, people = _reference_state(store, {"id":""}, profile, db=db)
            if not any(r["recurring_host"] for r in all_usable):
                continue
            generation = _reference_key(all_usable)
            previous = profile.get("host_comparison_followup", {})
            ledger = {"generation":generation, "jobs":dict(previous.get("jobs", {}))
                      if previous.get("generation") == generation else {}}
            entries = ledger["jobs"]
            rows = db.execute(
                "SELECT data FROM jobs WHERE json_extract(data,'$.episode.feed')=? "
                "AND json_extract(data,'$.workflow.phase') IN ('held','ready','preview') "
                "ORDER BY rowid DESC LIMIT ?", (profile["feed"], SCAN_LIMIT)).fetchall()
            for row in rows:
                job = json.loads(row["data"])
                if (not eligible(job) or len(queued) >= QUEUE_LIMIT or
                        job["id"] not in entries and len(entries) >= EPISODE_LIMIT):
                    continue
                if not source_ready(store, job):
                    continue
                if db.execute("SELECT 1 FROM tasks WHERE job_id=? AND status IN ('queued','running')",
                              (job["id"],)).fetchone():
                    continue
                own = {r["id"] for r in references if r["job_id"] == job["id"]}
                usable = [r for r in all_usable if r["reference_id"] not in own]
                if not any(people[r["person_id"]].get("recurring_host") for r in usable):
                    continue
                queries = db.execute("SELECT * FROM voice_queries WHERE job_id=?", (job["id"],)).fetchall()
                plan = _comparison_plan(job, usable, queries)
                if not plan:
                    continue
                signature = context(job, usable)
                if entries.get(job["id"], {}).get("context") == signature:
                    if not _improved_gap_context(job,plan):
                        continue
                    previous_task = db.execute("SELECT status FROM tasks WHERE id=?",
                                               (entries[job["id"]]["task_id"],)).fetchone()
                    if not previous_task or previous_task["status"] != "succeeded":
                        continue
                task = store.enqueue_in(db, job["id"], "voice-match", {
                    "host_reuse":True, "automatic_followup":True, "revision":job["revision"],
                    "profile_revision":profile["revision"], "references":_reference_key(usable)})
                entries[job["id"]] = {"context":signature, "task_id":task}
                queued.append(task)
            if ledger != previous:
                db.execute("UPDATE show_profiles SET data=json_set(data,'$.host_comparison_followup',json(?)) "
                           "WHERE feed=?", (json.dumps(ledger), profile["feed"]))
    return queued
