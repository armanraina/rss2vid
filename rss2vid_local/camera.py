"""Local recording references and episode suggestions. Never put source paths in snapshots."""
import hashlib
import json
import os
import re
import subprocess
import sys
from datetime import datetime
from email.utils import parsedate_to_datetime
from pathlib import Path

from .audio import show_key
from .catalog import episode_identity
from .media import command
from .models import digest, file_hash
from .store import Conflict


def pick_file() -> Path | None:
    if os.name == "nt":
        # The portable Python distribution has no Tcl/Tk. WinForms supplies a native picker.
        args = ["powershell.exe", "-NoProfile", "-STA", "-Command",
                "[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false);"
                "Add-Type -AssemblyName System.Windows.Forms;"
                "$p=New-Object Windows.Forms.OpenFileDialog;"
                "$p.Title='Add camera recording';$p.Filter='Camera recordings|*.mov;*.mp4';"
                "if($p.ShowDialog() -eq 'OK'){[Console]::Write($p.FileName)}"]
    else:
        args = [sys.executable, "-c", "import tkinter as t;from tkinter import filedialog;"
                "t.Tk().withdraw();print(filedialog.askopenfilename(title='Add camera recording',"
                "filetypes=[('Camera recordings','*.mov *.mp4 *.MOV *.MP4')]))"]
    try:
        value = subprocess.run(args, capture_output=True, timeout=300, check=True,
                               encoding="utf-8").stdout.strip()
    except (OSError, subprocess.SubprocessError) as error:
        raise ValueError("The local file picker could not open or timed out. Use Studio on the desktop and try again.") from error
    return Path(value) if value else None


def stamp(path):
    stat = path.stat()
    return [stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns]


def signature(path, size):
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for i in range(9):
            stream.seek(max(0, size - 65536) * i // 8)
            h.update(stream.read(65536))
    return h.hexdigest()


def capture_time(tags):
    for key in ("com.apple.quicktime.creationdate", "creation_time"):
        try:
            dt = datetime.fromisoformat(tags.get(key, "").replace("Z", "+00:00"))
            if dt.tzinfo is not None:
                return dt.isoformat()
        except ValueError:
            continue
    return None


def probe_recording(path):
    if str(path).startswith("\\\\"):
        raise ValueError("Choose a recording on a local disk, not a network or device path.")
    if path.suffix.lower() not in (".mp4", ".mov") or not path.is_file():
        raise ValueError("Choose a local MOV or MP4 recording.")
    try:
        raw = json.loads(command(["ffprobe", "-v", "error", "-protocol_whitelist", "file",
            "-format_whitelist", "mov", "-probesize", "8388608", "-analyzeduration", "5000000",
            "-show_entries", "format=start_time,duration:format_tags=creation_time,"
            "com.apple.quicktime.creationdate,title:stream=codec_type,start_time,duration:"
            "stream_disposition=attached_pic", "-of", "json", str(path)], timeout=40))
    except ValueError as error:
        raise ValueError("Cannot read this MOV/MP4 recording. Check that the local file is complete and accessible.") from error
    streams = raw["streams"]
    video = next((s for s in streams if s["codec_type"] == "video"), None)
    if not video or video["disposition"]["attached_pic"]:
        raise ValueError("Choose a recording with a camera video stream, not cover artwork.")
    audio = next((s for s in streams if s["codec_type"] == "audio"), None)
    if audio is None:
        raise ValueError("Scratch audio is required to verify camera sync. The waveform edition is still available.")
    fmt = raw["format"]
    base = float(fmt.get("start_time", 0))
    length = float(fmt.get("duration", 0))
    if not 0 < length <= 4 * 3600:
        raise ValueError("Choose a recording up to four hours long with readable timing.")
    video_start = round((float(video.get("start_time", base)) - base) * 1e6)
    audio_start = round((float(audio.get("start_time", base)) - base) * 1e6)
    tags = fmt.get("tags", {})
    return {"name": path.name, "title": tags.get("title", "")[:240],
            "capture_time": capture_time(tags), "duration_us": round(length * 1e6),
            "video_start_us": video_start, "audio_start_us": audio_start,
            "video_end_us": min(round(length * 1e6), video_start + round(float(video.get("duration", length)) * 1e6))}


def suggestions(info, episodes):
    captured = datetime.fromisoformat(info["capture_time"]).timestamp() if info["capture_time"] else None
    title = set(re.findall(r"\w+", info["title"].casefold()))
    ranked = []
    for identity, ep in episodes.items():
        score, reasons = 0, []
        instant = ep.get("published_at")
        if ep.get("date"):
            # The catalog also accepts date-only values. Don't rank an assumed
            # midnight/UTC as a precise match to a local capture timestamp.
            try:
                dt = parsedate_to_datetime(ep["date"])
            except (TypeError, ValueError):
                try:
                    dt = datetime.fromisoformat(ep["date"].replace("Z", "+00:00"))
                except ValueError:
                    dt = None
            instant = dt.timestamp() if dt and dt.tzinfo else None
        if instant is not None and captured is not None:
            hours = abs(captured - instant) / 3600
            if hours <= 72:
                score += 5 / (1 + hours / 4)
                reasons.append(f"Published {round(hours * 60)} min from capture")
        words = set(re.findall(r"\w+", ep["title"].casefold()))
        if title and len(title & words) / len(title | words) >= .5:
            score += 4
            reasons.append("Recording title matches")
        duration = ep.get("rss_duration_us")
        if duration and abs(duration - info["duration_us"]) <= .1 * max(duration, info["duration_us"]):
            score += .5
            reasons.append("Similar duration")
        if score > .5:
            ranked.append((score, identity, {"identity": identity, "title": ep["title"], "reason": "; ".join(reasons)}))
    ranked.sort(reverse=True)
    if not ranked:
        return []
    # Don't bury a same-hour capture among distant releases, but surface genuine ties.
    return [r[2] for r in ranked[:5] if r[0] >= max(1, ranked[0][0] - 1.5)]


def register(store, feed, path):
    feed = show_key(feed)
    if str(path).startswith("\\\\"):
        raise ValueError("Choose a recording on a local disk, not a network or device path.")
    try:
        path = path.resolve()
        if str(path).startswith("\\\\"):
            raise ValueError("The selected recording resolves to a network or device path.")
        initial = stamp(path)
        info = probe_recording(path)
        identity = {"stat": initial, "sample_hash": signature(path, initial[2])}
        if initial != stamp(path):
            raise ValueError("Recording changed while it was being inspected. Select the finished file.")
    except OSError as error:
        raise ValueError("Recording is not accessible. Reconnect its disk and select it again.") from error
    key = digest([feed, identity])[:32]
    with store.connection() as db:
        episodes = {r["identity"]: json.loads(r["data"]) for r in db.execute(
            "SELECT identity,data FROM episode_catalog WHERE feed=?", (feed,))}
        for row in db.execute("SELECT json_extract(data,'$.episode') FROM jobs"):
            episode = json.loads(row[0])
            if show_key(episode["feed"]) == feed:
                episodes.setdefault(episode_identity(db, episode), episode)
        if not episodes:
            raise ValueError("Select a saved podcast with episodes before adding a recording.")
        db.execute("INSERT INTO camera_recordings VALUES(?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET "
                   "path=excluded.path,info=excluded.info", (key, feed, str(path), json.dumps(identity), json.dumps(info)))
    return {"id": key, **info, "suggestions": suggestions(info, episodes)}


def bind(store, feed, episode_id, recording_id):
    from .library import catalog_episode
    episode = catalog_episode(store, feed, episode_id)
    with store.connection() as db:
        if not db.execute("SELECT 1 FROM camera_recordings WHERE id=? AND feed=?",
                          (recording_id, show_key(feed))).fetchone():
            raise ValueError("Select a recording for this podcast.")
    from .catalog import existing_job
    with store.connection() as db:
        job_id = existing_job(db, episode)
    if not job_id:
        from .batch import checked_episode
        checked_episode(episode, episode["feed"])
        job_id = store.create(episode, inherit_defaults=True)["id"]
    with store.connection() as db:
        db.execute("INSERT INTO camera_links VALUES(?,?,NULL) ON CONFLICT(job_id) DO UPDATE SET "
                   "recording_id=excluded.recording_id,alignment=NULL WHERE recording_id<>excluded.recording_id",
                   (job_id, recording_id))
    return job_id


def linked(db, job_id):
    return db.execute("SELECT r.*,l.alignment FROM camera_links l JOIN camera_recordings r "
                      "ON r.id=l.recording_id WHERE l.job_id=?", (job_id,)).fetchone()


def state(row):
    try:
        return "ready" if stamp(Path(row["path"])) == json.loads(row["identity"])["stat"] else "changed"
    except OSError:
        return "missing"


def describe(row, source_hash):
    if not row:
        return {"recording": None, "state": "none", "alignment": None}
    info = json.loads(row["info"])
    status = state(row)
    alignment = json.loads(row["alignment"]) if row["alignment"] else None
    return {"recording": {"id": row["id"], **info}, "state": status,
            "alignment": alignment if status == "ready" and alignment and alignment["source_hash"] == source_hash else None}


def resolve_file(store, job_id, recording_id):
    with store.connection() as db:
        row = linked(db, job_id)
    if not row or row["id"] != recording_id:
        raise Conflict("The selected recording changed. Reopen the camera edition.")
    if state(row) != "ready":
        raise ValueError("Recording moved, missing or replaced. Select it again in the podcast library.")
    path = Path(row["path"])
    identity = json.loads(row["identity"])
    try:
        if signature(path, identity["stat"][2]) != identity["sample_hash"]:
            raise ValueError("Recording contents changed. Select the replacement and verify sync again.")
    except OSError as error:
        raise ValueError("Cannot read this recording. Reconnect its disk and select it again.") from error
    return path, json.loads(row["info"])


def measure(store, job, inputs, progress):
    from .camera_sync import align
    key = inputs["recording_id"]
    path, info = resolve_file(store, job["id"], key)
    source = store.job_dir(job["id"]) / job["source"]
    if not source.is_file() or file_hash(source) != job["source_hash"]:
        raise ValueError("Prepare the original RSS audio again before aligning.")
    progress(.05, "Comparing camera scratch sound with original RSS audio at separated points")
    def verifying(done, total):
        progress(.15 + .80 * done / total, f"Verifying camera coverage: {done / 1e6:.0f} of {total / 1e6:.0f} seconds")

    result = align(path, source, job["duration_us"], info, inputs.get("hint_us"), progress=verifying)
    resolve_file(store, job["id"], key)
    result["source_hash"] = job["source_hash"]
    with store.connection() as db:
        if not db.execute("UPDATE camera_links SET alignment=? WHERE job_id=? AND recording_id=?",
                          (json.dumps(result), job["id"], key)).rowcount:
            raise Conflict("Recording changed during analysis. Measure the selected recording again.")
