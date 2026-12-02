"""Reversible episode-local audio imports; all processing reads the pinned job source."""
import hashlib
import json
import shutil
import stat
from pathlib import Path
from urllib.parse import unquote, urlsplit

from .intake import MEDIA_LIMIT, RESERVE
from .media import capabilities, probe
from .models import file_hash, identifier
from .store import Conflict


TIMED = ("cues", "clips", "speakers", "speaker_turns", "history", "stage", "asr", "diarization",
         "reels", "host_reuse", "workflow", "unclustered_decisions", "voice_passages",
         "transcript_corrections", "transcript_refresh")
SOURCE = ("source", "source_hash", "duration_us", "download", "tool_signature")
REPAIR = "The managed episode audio is missing or changed. Select the same file again in Episode adjustments > Audio source to repair it, or restore feed audio."


def _stamp(path):
    s = path.stat()
    if not stat.S_ISREG(s.st_mode):
        raise ValueError("Choose a regular audio file on a local disk.")
    return [s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns]


def source_issue(job, directory):
    if job.get("local_audio"):
        path = directory / job["source"]
        try:
            if path.resolve().parent != directory or _stamp(path) != job["local_audio"]["stamp"]:
                return REPAIR
        except (OSError, ValueError):
            return REPAIR
    return None


def require_idle_revision(db, job_id, revision):
    row = db.execute("SELECT data FROM jobs WHERE id=?", (job_id,)).fetchone()
    if not row:
        raise KeyError("Episode no longer exists.")
    job = json.loads(row[0])
    if job["revision"] != revision:
        raise Conflict("Episode changed. Reload before choosing an audio source.")
    if db.execute("SELECT 1 FROM tasks WHERE job_id=? AND status IN ('queued','running')", (job_id,)).fetchone():
        raise Conflict("Wait for this episode's queued or running work before changing audio.")
    tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE name IN ('batch_items','youtube_transfers')")}
    if "batch_items" in tables and db.execute("SELECT 1 FROM batch_items WHERE (id=? OR job_id=?) AND "
            "(status IN ('queued','working') OR (origin='daily' AND status IN ('held','failed')))",
            (job_id, job_id)).fetchone():
        raise Conflict("This episode has pending batch work. Finish or stop its policy before changing audio.")
    if "youtube_transfers" in tables and db.execute("SELECT 1 FROM youtube_transfers t JOIN artifacts a "
            "ON a.id=t.artifact_id WHERE a.job_id=? AND t.status NOT IN ('uploaded','manual_only')",
            (job_id,)).fetchone():
        raise Conflict("Resolve this episode's pending transfer in YouTube before changing its audio.")
    return job


def status(store, job_id):
    job = store.get(job_id)
    feed = job.get("feed_audio_backup", job)
    name = Path(unquote(urlsplit(job["episode"]["url"]).path)).name or "Podcast enclosure"
    original = {"name": name, "duration_us": feed.get("duration_us") or job["episode"].get("rss_duration_us")}
    local = job.get("local_audio")
    with store.connection() as db:
        saved = [dict(r) for r in db.execute("SELECT source_hash,name,duration_us FROM episode_audio_imports "
            "WHERE job_id=? AND source_hash<>? ORDER BY rowid DESC", (job_id,job["source_hash"]))]
    return {"revision": job["revision"], "mode": "local" if local else "feed", "feed": original,
            "current": {"name": local["name"], "duration_us": job["duration_us"]} if local else original,
            "issue": job.get("source_issue"), "saved": saved}


def _inspect(store, job_id, revision, path, *, saved=None):
    if str(path).startswith("\\\\"):
        raise ValueError("Choose a file on a local disk, not a network or device path.")
    try:
        path = path.resolve(strict=True)
        if str(path).startswith("\\\\"):
            raise ValueError("Choose a file on a local disk.")
        initial = _stamp(path)
        if not saved and path.suffix.lower() not in (".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg"):
            raise ValueError("Choose an MP3, WAV, FLAC, M4A, AAC or Ogg audio file.")
        if not 0 < initial[2] <= MEDIA_LIMIT:
            raise ValueError("Choose a nonempty audio file no larger than 1 GiB.")
        try:
            info = probe(path)
        except ValueError as error:
            raise ValueError("This file is not a readable, supported mono/stereo audio recording of up to four hours.") from error
        if any(s["codec_type"] == "video" and not s.get("disposition", {}).get("attached_pic") for s in info["streams"]):
            raise ValueError("Choose an audio recording, not a camera video.")
        sha = _read_hash(path, initial[2])
        if _stamp(path) != initial or (saved and saved["source_hash"] != sha):
            raise ValueError("Audio changed. Select an intact original file.")
    except OSError as error:
        raise ValueError("Cannot read the selected audio. Locate the file and try again.") from error
    with store.connection() as db:
        job = require_idle_revision(db, job_id, revision)
        archived = db.execute("SELECT 1 FROM episode_audio_timelines WHERE job_id=? AND source_hash=?",
                              (job_id, sha)).fetchone()
    return {"job_id": job_id, "revision": revision, "path": path, "stamp": initial, "sha": sha,
            "base_hash": job["source_hash"], "name": saved["name"] if saved else path.name, "duration_us": info["duration_us"],
            "same_audio": sha == job["source_hash"], "recovers_edits": bool(archived)}


def inspect_file(store, job_id, revision, path):
    return _inspect(store, job_id, revision, path)


def inspect_saved(store, job_id, revision, sha):
    with store.connection() as db:
        row = db.execute("SELECT * FROM episode_audio_imports WHERE job_id=? AND source_hash=?",
                         (job_id, sha)).fetchone()
    if not row:
        raise KeyError("No such saved audio for this episode.")
    return _inspect(store, job_id, revision, store.job_dir(job_id) / f"source-{sha}.audio", saved=row)


def _switch_clock(db, job, sha, stage):
    old = job["source_hash"]
    if sha == old:
        return
    featured = job.get("visual", {}).get("featured", [])
    camera = db.execute("SELECT recording_id,alignment FROM camera_links WHERE job_id=?", (job["id"],)).fetchone()
    backup = {"fields": {k: job[k] for k in TIMED if k in job}, "featured": featured,
              "camera": dict(camera) if camera and camera["alignment"] else None}
    db.execute("INSERT OR REPLACE INTO episode_audio_timelines VALUES(?,?,?)",
               (job["id"], old, json.dumps(backup)))
    row = db.execute("SELECT data FROM episode_audio_timelines WHERE job_id=? AND source_hash=?",
                     (job["id"], sha)).fetchone()
    restored = json.loads(row[0]) if row else {}
    for k in TIMED:
        job.pop(k, None)
    job.update(stage=stage, cues=[], clips=[], speakers=[], speaker_turns=[], history=[])
    job.update(restored.get("fields", {}))
    if "workflow" in job:
        job["workflow"].update(phase="paused", auto_preview=False, preview_pending=False)
    if "visual" in job:
        job["visual"]["featured"] = restored.get("featured", [])
    if camera:
        other = restored.get("camera") or {}
        alignment = other.get("alignment") if other.get("recording_id") == camera["recording_id"] else None
        db.execute("UPDATE camera_links SET alignment=? WHERE job_id=?", (alignment, job["id"]))
    db.execute("DELETE FROM preview_requests WHERE job_id=?", (job["id"],))
    job["transcript_revision"] += 1
    job["source_epoch"] = job.get("source_epoch", 0) + 1


def _store_job(db, job):
    job["revision"] += 1
    db.execute("UPDATE jobs SET data=? WHERE id=?", (json.dumps(job), job["id"]))


def recover_fetched_timeline(store, job, source):
    """The first actual feed download may prove identical to a previous local import."""
    with store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        known = db.execute("SELECT 1 FROM episode_audio_timelines WHERE job_id=? AND source_hash=?",
                           (job["id"], source["source_hash"])).fetchone()
        if not known:
            return False
        current = json.loads(db.execute("SELECT data FROM jobs WHERE id=?", (job["id"],)).fetchone()[0])
        if current["source"] or current.get("local_audio") or current["revision"] != job["revision"]:
            raise Conflict("Episode audio changed during download. Reopen this episode.")
        _switch_clock(db, current, source["source_hash"], "Downloaded")
        current.update(source)
        _store_job(db, current)
    return True


def _read_hash(path, size, destination=None):
    checksum = hashlib.sha256()
    count = 0
    with path.open("rb") as src:
        while chunk := src.read(1024 * 1024):
            count += len(chunk)
            if count > size:
                raise ValueError("Selected audio grew during import. Pick it again.")
            if destination:
                if shutil.disk_usage(Path(destination.name).parent).free < RESERVE + len(chunk):
                    raise ValueError("Free space before importing audio; Studio keeps a 1 GiB reserve.")
                destination.write(chunk)
            checksum.update(chunk)
    if count != size:
        raise ValueError("Selected audio changed during import. Pick it again.")
    return checksum.hexdigest()


def apply(store, job_id, revision, pick):
    if pick["job_id"] != job_id or pick["revision"] != revision:
        raise Conflict("This choice belongs to a different episode or revision. Pick the audio again.")
    with store.connection() as db:
        require_idle_revision(db, job_id, revision)
    directory = store.job_dir(job_id)
    sha = pick["sha"]
    final = directory / f"source-{sha}.audio"
    partial = directory / f"import-{identifier()}.partial"
    try:
        if _stamp(pick["path"]) != pick["stamp"]:
            raise ValueError("Selected file changed before confirmation. Pick the audio again.")
        existing = None
        if final.is_file() and not final.is_symlink():
            observed = _stamp(final)
            if observed[2] == pick["stamp"][2] and file_hash(final) == sha and _stamp(final) == observed:
                existing = observed
        if existing is None:
            with partial.open("xb") as dst:
                if _read_hash(pick["path"], pick["stamp"][2], dst) != sha:
                    raise ValueError("Selected audio changed before confirmation. Pick it again.")
        elif pick["path"] != final and _read_hash(pick["path"], pick["stamp"][2]) != sha:
            raise ValueError("Selected file changed before confirmation. Pick the audio again.")
        signature = json.dumps(capabilities(), sort_keys=True)
        with store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            job = require_idle_revision(db, job_id, revision)
            if job["source_hash"] != pick["base_hash"]:
                raise Conflict("Episode audio changed after the file was selected. Compare the sources again.")
            if (existing is not None and _stamp(final) != existing) or _stamp(pick["path"]) != pick["stamp"]:
                raise Conflict("Audio changed during confirmation. Select it again.")
            if not job.get("local_audio"):
                job["feed_audio_backup"] = {k: job[k] for k in SOURCE if k in job}
            if job["source_hash"] == sha:
                signature = job.get("tool_signature") or signature
            _switch_clock(db, job, sha, "Downloaded")
            if existing is None:
                partial.replace(final)
            job.update(source=final.name, source_hash=sha, duration_us=pick["duration_us"],
                       local_audio={"name":pick["name"], "stamp":_stamp(final)}, tool_signature=signature)
            job.pop("download", None)
            db.execute("INSERT OR REPLACE INTO episode_audio_imports VALUES(?,?,?,?)",
                       (job_id, sha, pick["name"], pick["duration_us"]))
            _store_job(db, job)
    except OSError as error:
        raise ValueError("Audio import failed. Check the original file, permissions and free space, then select it again.") from error
    finally:
        partial.unlink(missing_ok=True)
    return status(store, job_id)


def restore(store, job_id, revision):
    with store.connection() as db:
        job = require_idle_revision(db, job_id, revision)
    if not job.get("local_audio"):
        raise Conflict("This episode already uses podcast feed audio.")
    feed = job["feed_audio_backup"]
    sha, observed = feed["source_hash"], None
    if sha:
        directory = store.job_dir(job_id)
        path = directory / feed["source"]
        try:
            if path.resolve().parent != directory:
                raise ValueError("Invalid cached feed file reference. Restore the Studio backup before switching.")
            observed = _stamp(path)
            if file_hash(path) != sha:
                observed = None
        except FileNotFoundError:
            observed = None
        except OSError as error:
            raise ValueError("Cannot read the cached feed audio. Restore the Studio backup before switching.") from error
        if observed is None:
            # Select the feed, not the damaged bytes. A later explicit prepare
            # will recover any saved timeline matching the actual download.
            sha = ""
            feed = {"source":"", "source_hash":"", "duration_us":0}
    with store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        job = require_idle_revision(db, job_id, revision)
        if observed:
            try:
                if _stamp(path) != observed:
                    raise Conflict("Cached feed audio changed. Restore the intact file before switching.")
            except OSError as error:
                raise Conflict("Cached feed audio disappeared. Restore the intact file before switching.") from error
        _switch_clock(db, job, sha, "Downloaded" if sha else "Selected")
        for key in (*SOURCE, "local_audio", "feed_audio_backup"):
            job.pop(key, None)
        job.update(feed)
        _store_job(db, job)
    return status(store, job_id)
