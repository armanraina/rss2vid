"""Local, independently reviewed vertical clips; no publishing/account integration."""
from __future__ import annotations

import json
import re
import shutil
import time

from .models import Clip, Cue, digest, file_hash, identifier, validate_edit
from .pipeline import snapshot, suggestions
from .store import Conflict
from .job_history import save_job


def _job(store, db, job_id, revision=None, audio_revision=None):
    row = db.execute("SELECT data FROM jobs WHERE id=?", (job_id,)).fetchone()
    if not row:
        raise KeyError("Job not found")
    job = store._audio_job(db, json.loads(row["data"]))
    if revision is not None and revision != job["revision"]:
        raise Conflict("Episode changed. Reload before changing this reel.")
    if audio_revision is not None and audio_revision != job["audio_settings"]["show_revision"]:
        raise Conflict("The show's audio settings changed. Reload before reviewing this reel.")
    return job


def _idle(db, job_id, *, preparation=False):
    active = db.execute("SELECT kind,status FROM tasks WHERE job_id=? "
                        "AND status IN ('queued','running')", (job_id,)).fetchall()
    if any(not (preparation and task["kind"] in ("workflow", "batch_render", "batch_private")
                and task["status"] == "running")
           for task in active):
        raise Conflict("Wait for this episode's active work before changing or exporting reels.")


def _clip(job, clip_id):
    clip = next((clip for clip in job["clips"] if clip["id"] == clip_id), None)
    if clip is None:
        raise KeyError("Reel not found")
    return clip


def _save(db, job):
    job["revision"] += 1
    save_job(db, {key:value for key,value in job.items()
                  if key not in ("audio_settings","settings_info","source_issue")})


def _validate(job):
    # Keep any existing clip-specific settings intact, rather than rebuilding clips.
    validate_edit([Cue(**cue) for cue in job["cues"]],
                  [Clip(**{key: value for key, value in clip.items() if key in Clip.model_fields})
                   for clip in job["clips"]], job["duration_us"])


def ensure_candidates(store, job_id: str) -> dict:
    """Append <=3 heuristic candidates once per prepared transcript; never render.

    Call after preparation has persisted the transcript, before its episode preview.
    A running preparation workflow/batch task is allowed, but other active tasks are not. Existing
    clips (including rejected/manual clips), settings and decisions are untouched.
    Opening a panel must use describe(), not this preparation-only function.
    """
    with store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        job = _job(store, db, job_id)
        if not job["source_hash"] or not job["cues"] or not job["duration_us"]:
            return job
        generation = digest([job["source_hash"], job["transcript_revision"],
                             [(cue["start_us"], cue["end_us"], cue["text"]) for cue in job["cues"]]])
        metadata = job.setdefault("reels", {})
        generations = metadata.setdefault("generations", [])
        if generation in generations:
            return job
        _idle(db, job_id, preparation=True)
        candidates = []
        occupied = list(job["clips"])
        # Spread suggestions across the episode rather than taking only its opening.
        for index in range(3):
            lower = job["duration_us"] * index // 3
            upper = job["duration_us"] * (index + 1) // 3
            cues = [cue for cue in job["cues"]
                    if lower <= cue["start_us"] and cue["end_us"] <= upper]
            if cues:
                first = job["cues"].index(cues[0])
                while cues and first and not re.search(r"[.!?]\s*$", job["cues"][first - 1]["text"]):
                    cues.pop(0)
                    first += 1
            region = {**job, "clips": occupied, "cues": cues}
            choices = suggestions(region)
            if choices:
                chosen = choices[0]
                candidates.append(chosen)
                occupied.append(chosen)
        for candidate in suggestions({**job, "clips": occupied}):
            if len(candidates) >= 3:
                break
            candidates.append(candidate)
        capacity = max(0, 100 - len(job["clips"]))
        job["clips"].extend(candidates[:capacity])
        _validate(job)
        generations.append(generation)
        _save(db, job)
    return store.get(job_id)


def edit_clip(store, job_id, revision, clip_id=None, *, start_us=None, end_us=None,
              title=None, decision=None):
    """Keep/Trim/Skip or add a manual contiguous selection from script."""
    with store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        job = _job(store, db, job_id, revision)
        _idle(db, job_id)
        if clip_id is None:
            if len(job["clips"]) >= 100:
                raise ValueError("This episode already has 100 clips")
            clip = Clip(start_us=start_us, end_us=end_us, title=title,
                        selected=True).model_dump()
            job["clips"].append(clip)
        else:
            clip = _clip(job, clip_id)
            for key, value in (("start_us", start_us), ("end_us", end_us), ("title", title)):
                if value is not None:
                    clip[key] = value
            if decision == "keep":
                clip.update(selected=True, rejected=False)
            elif decision == "skip":
                clip.update(selected=False, rejected=True)
            elif decision is not None:
                raise ValueError("Choose keep or skip")
        _validate(job)
        _save(db, job)
    return store.get(job_id)


def request_render(store, job_id, clip_id, revision, audio_revision, sample):
    with store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        job = _job(store, db, job_id, revision, audio_revision)
        clip = _clip(job, clip_id)
        if not clip["selected"] or clip["rejected"]:
            raise ValueError("Keep this reel before requesting a video")
        _idle(db, job_id)
        snap = snapshot(job, clip_id, sample)
        current = db.execute("SELECT 1 FROM artifacts WHERE job_id=? AND "
                             "json_extract(data,'$.key')=?", (job_id, digest(snap))).fetchone()
        if not current:
            store.enqueue_in(db, job_id, "render", {"snapshot": snap})


def _verified_final(store, db, job, clip_id, artifact_id, *, approved=False):
    from .media import probe, validate_rendered_streams
    clip = _clip(job, clip_id)
    if not clip["selected"] or clip["rejected"]:
        raise ValueError("Keep this reel before reviewing or exporting its video")
    row = db.execute("SELECT data FROM artifacts WHERE id=? AND job_id=?",
                     (artifact_id, job["id"])).fetchone()
    if not row:
        raise KeyError("Reel artifact not found")
    artifact = json.loads(row["data"])
    snap = artifact["snapshot"]
    if snap["output_id"] != clip_id or snap["sample"]:
        raise ValueError("Choose this reel's exact final MP4, not a sample or episode")
    if artifact["key"] != digest(snapshot(job, clip_id, False)):
        raise Conflict("This reel's video is stale. Render its current final before review/export.")
    if approved and artifact["decision"] != "approved":
        raise ValueError("Watch and explicitly approve this exact reel MP4 before local export")
    if "video.mp4" not in artifact["hashes"]:
        raise ValueError("Reel artifact has no verified MP4")
    directory = store.verified_dir(artifact)
    validate_rendered_streams(probe(directory / "video.mp4"), 1080, 1920,
                              (snap["end_us"] - snap["start_us"]) / 1e6)
    return artifact, directory


def decide(store, job_id, clip_id, revision, audio_revision, artifact_id, decision, note=""):
    if decision not in ("approved", "rejected"):
        raise ValueError("Choose approved or rejected")
    with store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        job = _job(store, db, job_id, revision, audio_revision)
        _idle(db, job_id)
        artifact, _ = _verified_final(store, db, job, clip_id, artifact_id)
        artifact["history"].append({"decision": decision, "note": note, "at": time.time()})
        artifact.update(decision=decision, note=note)
        db.execute("UPDATE artifacts SET data=? WHERE id=?", (json.dumps(artifact), artifact_id))


def export_clip(store, job_id, clip_id, revision, audio_revision, artifact_id):
    """Checksum/probe and copy ONLY one exact, independently approved vertical final."""
    with store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        job = _job(store, db, job_id, revision, audio_revision)
        _idle(db, job_id)
        artifact, source = _verified_final(store, db, job, clip_id, artifact_id, approved=True)
        export_id = identifier()
        directory = store.job_dir(job_id) / "exports" / "instagram" / export_id
        staging = directory.with_name(export_id + ".partial")
        try:
            shutil.copytree(source, staging)
            for name, expected in artifact["hashes"].items():
                if file_hash(staging / name) != expected:
                    raise ValueError("Export checksum changed during copy; no completed export")
            receipt = {"job_id": job_id, "clip_id": clip_id, "destination": "Instagram local export only",
                       "artifact": artifact, "exported_at": time.time()}
            (staging / "review.json").write_text(json.dumps(receipt, indent=2), encoding="utf-8")
            staging.rename(directory)
        except Exception:
            if staging.exists():
                shutil.rmtree(staging)
            raise
    return {"directory": str(directory), "export_id": export_id,
            "download_url": f"/api/jobs/{job_id}/reels/{clip_id}/exports/{export_id}/video.mp4"}


def exported_file(store, job_id, clip_id, export_id):
    directory = store.job_dir(job_id) / "exports" / "instagram" / export_id
    receipt_file = directory / "review.json"
    if not receipt_file.is_file():
        raise KeyError("Local reel export not found")
    receipt = json.loads(receipt_file.read_text(encoding="utf-8"))
    if receipt["job_id"] != job_id or receipt["clip_id"] != clip_id:
        raise ValueError("Export belongs to another reel")
    movie = directory / "video.mp4"
    if not movie.is_file() or file_hash(movie) != receipt["artifact"]["hashes"]["video.mp4"]:
        raise ValueError("Local reel export is missing or corrupt")
    return movie


def describe(store, job_id):
    from .guest_review import suggested_name
    from .voice_passages import active_items
    from .catalog import settings
    from .profiles import get_show_profile, previous_assignment
    from .speakers import summaries
    from .voice_matching import describe as voice_status
    from .readiness import speaker_readiness
    job = store.get(job_id, history=False)
    try:
        preview_key = digest(snapshot(job, "episode", True))
    except ValueError:
        preview_key = None
    return {**{key: value for key, value in job.items() if key not in ("history","_assignment_history")},
            **({"voice_passages":{**job["voice_passages"],"items":active_items(job)}}
               if job.get("voice_passages") else {}),
            "preview_key": preview_key, "numbering": settings(store, job["episode"]["feed"]),
            "speaker_summaries": summaries(job),
            "speaker_readiness":speaker_readiness(job),
            "guest_name_suggestion":suggested_name(job),
            "library_item":store.library_item(job_id),
            "voice_undo": [group["id"] for group in job.get("speakers", [])
                           if previous_assignment(job, group["id"])],
            "voice_matching": voice_status(store, job),
            "show_profile": get_show_profile(store, job["episode"]["feed"]),
            "tasks": store.tasks(job_id), "artifacts": store.artifacts(job_id)}


def inbox(store, *, limit=50, offset=0):
    """Read only clip summaries and matching artifacts, never deserialize job histories."""
    with store.connection() as db:
        rows = db.execute("""
            SELECT j.id AS job_id, json_extract(j.data,'$.title') AS job_title,
                   json_extract(j.data,'$.revision') AS revision,
                   c.value AS clip,
                   EXISTS(SELECT 1 FROM tasks t WHERE t.job_id=j.id
                          AND t.status IN ('queued','running')) AS busy
            FROM jobs j, json_each(j.data,'$.clips') c
            WHERE NOT COALESCE(json_extract(c.value,'$.rejected'),0)
            ORDER BY j.rowid DESC, c.key LIMIT ? OFFSET ?
        """, (limit + 1, offset)).fetchall()
        result, current_jobs = [], {}
        for row in rows[:limit]:
            clip = json.loads(row["clip"])
            artifacts = db.execute("""
                SELECT json_extract(data,'$.decision') AS decision,
                       json_extract(data,'$.key') AS key
                FROM artifacts WHERE job_id=? AND json_extract(data,'$.snapshot.output_id')=?
                AND NOT json_extract(data,'$.snapshot.sample') ORDER BY rowid DESC
            """, (row["job_id"], clip["id"])).fetchall()
            status = "kept" if clip["selected"] else "needs selection"
            if artifacts and clip["selected"]:
                if row["job_id"] not in current_jobs:
                    # Project only render inputs, and only for jobs with a rendered reel.
                    # In particular, do not transfer historical transcripts/ASR/task history.
                    fields = ("id", "title", "source", "local_audio", "source_hash", "duration_us", "cues", "clips",
                              "brand", "tool_signature", "visual", "speakers", "speaker_turns", "voice_passages",
                              "episode", "audio_mode")
                    projection = ",".join(f"'{field}',json_extract(data,'$.{field}')" for field in fields)
                    value = db.execute(f"SELECT json_patch('{{}}',json_object({projection})) "
                                       "FROM jobs WHERE id=?", (row["job_id"],)).fetchone()[0]
                    current_jobs[row["job_id"]] = store._audio_job(db, json.loads(value))
                try:
                    current_key = digest(snapshot(current_jobs[row["job_id"]], clip["id"], False))
                except ValueError:
                    current_key = None
                current = next((artifact for artifact in artifacts if artifact["key"] == current_key), None)
                status = ({"approved": "approved · ready for local export", "rejected": "final rejected"}
                          .get(current["decision"], "final needs review")
                          if current else "stale final · render again")
            result.append({"job_id": row["job_id"], "job_title": row["job_title"],
                           "clip_id": clip["id"], "hook": clip["title"],
                           "duration_us": clip["end_us"] - clip["start_us"],
                           "status": status, "busy": bool(row["busy"])})
        return {"items": result, "offset": offset,
                "next_offset": offset + limit if len(rows) > limit else None,
                "method": "Local sentence/speech heuristic, not semantic highlight AI"}
