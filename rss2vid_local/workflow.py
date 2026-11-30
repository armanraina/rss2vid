import json
import time

from .intake import MEDIA_LIMIT, stream_download
from .media import capabilities, probe, render
from .models import Visual, digest, file_hash, identifier
from .pipeline import download_model, snapshot, transcribe
from .speakers import diarize, download_speaker_models


def _state(store, job_id, **changes):
    with store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT data FROM jobs WHERE id=?", (job_id,)).fetchone()
        if not row:
            raise KeyError("Job not found")
        job = json.loads(row["data"])
        job["workflow"] = {**job.get("workflow", {}), **changes}
        db.execute("UPDATE jobs SET data=? WHERE id=?", (json.dumps(job), job_id))
    return store.get(job_id)


def download_source(store, job, progress):
    target = store.job_dir(job["id"]) / "source.partial"
    progress(0, "Downloading selected episode")
    details = stream_download(job["episode"]["url"], target, MEDIA_LIMIT, 3600, progress)
    info = probe(target)
    checksum = file_hash(target)
    name = f"source-{checksum}.audio"
    target.replace(store.job_dir(job["id"]) / name)
    job.update(source=name, source_hash=checksum, duration_us=info["duration_us"],
               stage="Downloaded", download=details, tool_signature=json.dumps(capabilities(), sort_keys=True))
    store.save_pipeline(job)


def prepare_episode(store, job_id: str, progress, *, final: bool = False,
                    model_consent: bool = False) -> dict:
    job = store.get(job_id)
    need_transcript = not job["cues"] and not job.get("asr")
    need_speakers = not job.get("speakers") and not job.get("diarization")
    required = [(need_transcript, "model.json", download_model),
                (need_speakers, "speaker-model.json", download_speaker_models)]
    missing = [(name, download) for needed, name, download in required
               if needed and not (store.root / name).is_file()]
    if missing and not model_consent:
        raise ValueError("First-time local model download needs explicit consent. Enable model download and retry preparation.")
    _state(store, job_id, phase="models", auto_preview=not final, preview_error="", preview_pending=False)
    for name, download in missing:
        progress(0, "Downloading the consented local " + ("speech" if name == "model.json" else "voice") + " model")
        download(store.root)
    job = store.get(job_id)
    from .profiles import prepare_feed_icon
    prepared = prepare_feed_icon(store,job)
    if prepared != job:
        store.save_pipeline(prepared)
        if prepared.get("show_branding") == "show":
            from .profiles import remember_branding
            remember_branding(store,prepared)
        job = prepared
    if not job["source"]:
        if not job.get("visual"):
            job["visual"] = Visual(preset="studio_ring").model_dump()
            store.save_pipeline(job)
        if job.get("show_branding") == "show":
            from .profiles import remember_branding
            remember_branding(store, job)
        job = _state(store, job_id, phase="download")
        download_source(store, job, progress)
    job = store.get(job_id)
    source = store.job_dir(job_id) / job["source"]
    if (source.resolve().parent != store.job_dir(job_id) or not source.is_file()
            or file_hash(source) != job["source_hash"]):
        raise ValueError("Source missing/corrupt; retry download explicitly")
    if need_transcript:
        job = _state(store, job_id, phase="transcribe")
        transcribe(store, job, progress)
    if not store.get(job_id)["cues"]:
        raise ValueError("No transcript speech is available; inspect the original recording before retrying")
    if need_speakers:
        job = _state(store, job_id, phase="diarize")
        diarize(store, job, progress)
    job = store.get(job_id)
    snap = snapshot(job, "episode", not final)
    job = _state(store, job_id, phase="final" if final else "preview", preview_key=digest(snap))
    artifact = render(store, job, snap, progress)
    if final:
        _state(store, job_id, phase="ready", preview_error="")
    else:
        complete_preview(store, job_id, snap)
    return artifact


def complete_preview(store, job_id, snap):
    job = store.get(job_id)
    if not job.get("workflow", {}).get("auto_preview"):
        return
    try:
        current = snapshot(job, "episode", True)
    except ValueError:
        request_preview(store, job_id)
        return
    if digest(current) == digest(snap):
        _state(store, job_id, phase="ready", preview_error="")


def request_preview(store, job_id: str):
    with store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT data FROM jobs WHERE id=?", (job_id,)).fetchone()
        job = store._audio_job(db, json.loads(row["data"]))
        state = job.get("workflow", {})
        if not state.get("auto_preview") or state.get("phase") not in ("preview", "ready"):
            return
        try:
            snap = snapshot(job, "episode", True)
        except ValueError as error:
            stored = json.loads(row["data"])
            stored["workflow"]["preview_error"] = str(error)
            stored["workflow"]["preview_pending"] = False
            db.execute("UPDATE jobs SET data=? WHERE id=?", (json.dumps(stored), job_id))
            db.execute("DELETE FROM preview_requests WHERE job_id=?", (job_id,))
            return
        key = digest(snap)
        current = any(json.loads(row["data"])["key"] == key for row in
                      db.execute("SELECT data FROM artifacts WHERE job_id=?", (job_id,)))
        active_match = False
        for task in db.execute("SELECT * FROM tasks WHERE job_id=? AND status IN ('queued','running')", (job_id,)):
            inputs = json.loads(task["input"])
            automatic = task["kind"] == "workflow" or inputs.get("auto_preview", False)
            previous = (state.get("preview_key") if task["kind"] == "workflow"
                        else digest(inputs.get("snapshot", {})))
            if automatic and previous != key:
                db.execute("UPDATE tasks SET cancel=1,status=CASE WHEN status='queued' THEN 'cancelled' "
                           "ELSE status END WHERE id=?", (task["id"],))
            elif automatic and not task["cancel"]:
                active_match = True
        stored = json.loads(row["data"])
        stored["workflow"]["preview_error"] = ""
        stored["workflow"]["preview_pending"] = not (current or active_match)
        db.execute("UPDATE jobs SET data=? WHERE id=?", (json.dumps(stored), job_id))
        if current or active_match:
            db.execute("DELETE FROM preview_requests WHERE job_id=?", (job_id,))
        else:
            db.execute("INSERT INTO preview_requests VALUES(?,?,?) ON CONFLICT(job_id) DO UPDATE "
                       "SET snapshot=excluded.snapshot,updated=excluded.updated",
                       (job_id, json.dumps(snap), time.time()))


def reconcile_previews(store, *, now=None):
    with store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        requests = list(db.execute("SELECT * FROM preview_requests WHERE updated<=?",
                                   ((time.time() if now is None else now) - 1,)))
        for request in requests:
            busy = db.execute("SELECT 1 FROM tasks WHERE job_id=? AND status IN ('queued','running')",
                              (request["job_id"],)).fetchone()
            if busy:
                continue
            row = db.execute("SELECT data FROM jobs WHERE id=?", (request["job_id"],)).fetchone()
            job = json.loads(row["data"]) if row else {}
            if job.get("workflow", {}).get("auto_preview"):
                snap = json.loads(request["snapshot"])
                job["workflow"].update(phase="preview", preview_key=digest(snap), preview_pending=False)
                db.execute("UPDATE jobs SET data=? WHERE id=?", (json.dumps(job), request["job_id"]))
                db.execute("INSERT INTO tasks(id,job_id,kind,input,status,created) VALUES(?,?,?,?,?,?)",
                           (identifier(), request["job_id"], "render",
                            json.dumps({"snapshot": snap, "auto_preview": True}), "queued", time.time()))
            db.execute("DELETE FROM preview_requests WHERE job_id=?", (request["job_id"],))
