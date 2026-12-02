"""Re-transcribe drafts without replacing human timing, voice choices or saved outputs."""
import json
from .job_history import save_job

from .models import Cue, file_hash, identifier, validate_edit
from .store import Conflict
from .transcript_context import POLICY, correct_local, eligible_cues
from .transcript_proofreading import proofread


def refresh(store, job, progress):
    from .pipeline import recognize
    directory = store.job_dir(job["id"])
    source = directory / job["source"]
    if not source.is_file() or file_hash(source) != job["source_hash"]:
        raise ValueError("Source missing/corrupt; repair the original audio before refreshing captions")
    original = directory / job.get("asr", {}).get("raw", "")
    if original.resolve().parent != directory.resolve() or not original.is_file():
        raise ValueError("Original transcription baseline missing; keeping the human-edited script unchanged")
    raw = json.loads(original.read_text(encoding="utf-8"))
    eligible = eligible_cues(job, raw)
    result = recognize(store, job, progress, raw_name=f"context-asr-{identifier()}.json", cpu_threads=2)
    hints = result["asr"]["vocabulary"]
    value, rejected = correct_local(job, result["segments"], eligible=eligible,
                                    known=set(hints.replace(",", " ").split()))
    progress(.99, "Checking optional contextual spellings")
    value, proofreading = proofread(store, value, hints, eligible)
    metadata = {"policy": POLICY, "source_hash": job["source_hash"], "status": "complete",
                "vocabulary_revision": result["asr"].get("vocabulary_revision", 0),
                "candidate": result["asr"], "proofreading": proofreading,
                "name_review": [item for item in rejected if item.get("suggestions")],
                "protected_paragraphs": len(job["cues"]) - len(eligible), "rejected": len(rejected)}
    with store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT data FROM jobs WHERE id=?", (job["id"],)).fetchone()
        if not row:
            raise Conflict("Episode removed during transcript refresh")
        current = json.loads(row[0])
        if (current["revision"], current["source_hash"], current.get("source_epoch", 0)) != (
                job["revision"], job["source_hash"], job.get("source_epoch", 0)):
            raise Conflict("Episode changed during transcript refresh; human choices were not overwritten")
        validate_edit([Cue(**c) for c in value["cues"]], [], job["duration_us"])
        changed = current["cues"] != value["cues"]
        current.update(cues=value["cues"], transcript_corrections=value.get("transcript_corrections", []),
                       transcript_refresh=metadata, revision=current["revision"] + 1,
                       transcript_revision=current["transcript_revision"] + int(changed))
        if changed:
            current["stage"] = "Editable"
        save_job(db, current)
    progress(1, f"Refreshed draft spellings; {len(value.get('transcript_corrections', []))} reversible changes")
    return metadata


def reconcile(store):
    settings = store.root / "transcription.json"
    if not settings.is_file() or not json.loads(settings.read_text(encoding="utf-8")).get("refresh_existing"):
        return None
    with store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT 1 FROM tasks WHERE kind='transcript-refresh' AND status IN ('queued','running')").fetchone():
            return None
        candidates = db.execute(
            "SELECT j.id,json_extract(j.data,'$.source_hash') AS source_hash,r.task_id,r.attempts,"
            "t.status,coalesce(json_extract(p.data,'$.transcription_words_revision'),0) AS words_revision "
            "FROM jobs j JOIN episode_status e ON e.job_id=j.id "
            "LEFT JOIN show_profiles p ON p.feed=e.feed_key "
            "LEFT JOIN transcript_refreshes r ON r.job_id=j.id AND "
            "r.source_hash=json_extract(j.data,'$.source_hash') AND "
            "r.policy=(?||':'||coalesce(json_extract(p.data,'$.transcription_words_revision'),0)) "
            "LEFT JOIN tasks t ON t.id=r.task_id "
            "WHERE json_extract(j.data,'$.cues[0].id') IS NOT NULL AND "
            "coalesce(json_extract(j.data,'$.source'),'')!='' AND "
            "(coalesce(json_extract(j.data,'$.transcript_refresh.policy'),'')!=? OR "
            "coalesce(json_extract(j.data,'$.transcript_refresh.vocabulary_revision'),0)!="
            "coalesce(json_extract(p.data,'$.transcription_words_revision'),0) OR "
            "coalesce(json_extract(j.data,'$.transcript_refresh.source_hash'),'')!=json_extract(j.data,'$.source_hash')) "
            "AND NOT EXISTS(SELECT 1 FROM tasks busy WHERE busy.job_id=j.id AND busy.status IN ('queued','running')) "
            "AND (r.task_id IS NULL OR (t.status='interrupted' AND r.attempts<2)) "
            "ORDER BY j.rowid DESC", (POLICY, POLICY)).fetchone()
        if not candidates:
            return None
        task_id = store.enqueue_in(db, candidates["id"], "transcript-refresh", {})
        db.execute("INSERT INTO transcript_refreshes VALUES(?,?,?,?,?) "
                   "ON CONFLICT(job_id,source_hash,policy) DO UPDATE SET task_id=excluded.task_id,attempts=excluded.attempts",
                   (candidates["id"], candidates["source_hash"], f"{POLICY}:{candidates['words_revision']}", task_id,
                    (candidates["attempts"] or 0) + 1))
        return task_id
