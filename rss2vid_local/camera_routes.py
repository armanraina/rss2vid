import ipaddress
import tempfile
from pathlib import Path
from threading import Lock

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response
from pydantic import Field

from . import camera
from .media import camera_fit, command
from .models import Contract
from .store import Conflict


class Pick(Contract):
    feed: str = Field(max_length=8192)


class Recording(Contract):
    recording_id: str = Field(pattern=r"^[a-f0-9]{32}$")


class Attach(Pick, Recording):
    identity: str = Field(max_length=128)


class Align(Recording):
    hint_us: int | None = Field(default=None, ge=-14_400_000_000, le=14_400_000_000, strict=True)


class Check(Recording):
    rss_us: int = Field(ge=0, strict=True)
    camera_us: int = Field(ge=0, strict=True)


def camera_router(store):
    router = APIRouter(prefix="/api/library")
    picker = Lock()

    @router.post("/camera/pick")
    def pick(payload: Pick, request: Request):
        try:
            local = request.client and ipaddress.ip_address(request.client.host).is_loopback
        except ValueError:
            local = False
        if not local:
            raise HTTPException(403, "Use Studio on the computer that holds the recording.")
        if not picker.acquire(blocking=False):
            raise Conflict("The desktop recording picker is already open.")
        try:
            path = camera.pick_file()
            return camera.register(store, payload.feed, path) if path else None
        finally:
            picker.release()

    @router.post("/camera/attach")
    def attach(payload: Attach):
        return {"job_id": camera.bind(store, payload.feed, payload.identity, payload.recording_id)}

    @router.get("/jobs/{job_id}/camera")
    def status(job_id: str):
        job = store.get(job_id)
        return {**job.get("camera", camera.describe(None, None)), "source_ready": bool(job["source_hash"])}

    @router.post("/jobs/{job_id}/camera/remove")
    def remove(job_id: str, payload: Recording):
        with store.connection() as db:
            if not db.execute("DELETE FROM camera_links WHERE job_id=? AND recording_id=?",
                              (job_id, payload.recording_id)).rowcount:
                raise Conflict("Recording changed. Reopen this episode before removing it.")
        return {"removed": True}

    @router.post("/jobs/{job_id}/camera/align")
    def align(job_id: str, payload: Align):
        job = store.get(job_id)
        if not job["source_hash"]:
            raise ValueError("Prepare the RSS source before measuring camera sync.")
        camera.resolve_file(store, job_id, payload.recording_id)
        with store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            if not db.execute("UPDATE camera_links SET alignment=NULL WHERE job_id=? AND recording_id=?",
                              (job_id, payload.recording_id)).rowcount:
                raise Conflict("Recording changed. Reopen this episode before measuring sync.")
            return {"task_id": store.enqueue_in(db, job_id, "camera-align", payload.model_dump())}

    @router.post("/jobs/{job_id}/camera/check")
    def check(job_id: str, payload: Check):
        job = store.get(job_id)
        path, info = camera.resolve_file(store, job_id, payload.recording_id)
        length = min(5_000_000, job["duration_us"] - payload.rss_us, info["video_end_us"] - payload.camera_us)
        if payload.camera_us < info["video_start_us"] or length < 500_000 or not job["source"]:
            raise ValueError("Choose times inside both recordings with at least half a second remaining.")
        source = store.job_dir(job_id) / job["source"]
        with tempfile.TemporaryDirectory(dir=store.root) as temp:
            movie = Path(temp) / "check.mp4"
            command(["ffmpeg", "-nostdin", "-v", "error", "-protocol_whitelist", "file",
                     "-format_whitelist", "mov", "-ss", str(payload.camera_us / 1e6), "-threads", "2",
                     "-i", str(path), "-protocol_whitelist", "file", "-ss", str(payload.rss_us / 1e6),
                     "-i", str(source), "-t", str(length / 1e6), "-map", "0:v:0", "-map", "1:a:0",
                     "-map_metadata", "-1", "-map_chapters", "-1", "-vf",
                     f"fps=25,{camera_fit(640, 360)}", "-c:v", "libx264", "-threads", "2",
                     "-preset", "veryfast", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "96k",
                     "-movflags", "+faststart", str(movie)], timeout=45, guard_path=Path(temp))
            return Response(movie.read_bytes(), media_type="video/mp4")

    return router
