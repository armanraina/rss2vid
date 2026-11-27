import json
import os
import subprocess
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from PIL import Image, UnidentifiedImageError
from pydantic import Field

from .intake import load_feed, stream_download, validate_url
from .media import capabilities
from .models import Brand, Contract, Edit, digest, file_hash, identifier
from .pipeline import copilot_prompt, import_suggestions, snapshot, suggestions
from .store import Conflict, Store
from .speakers import local_models, merge_groups, reassign_turn, summaries
from .worker import stop_owned


class Selection(Contract):
    episode: dict
    rights_confirmed: bool
    language: str = Field(default="en", pattern=r"^[a-z]{2,3}$")


class RenderRequest(Contract):
    output_id: str = Field(default="episode", pattern=r"^(episode|[a-f0-9]{32})$")
    sample: bool = False
    revision: int = Field(ge=0)


class Decision(Contract):
    decision: Literal["approved", "rejected"]
    note: str = Field(default="", max_length=500)


class Revision(Contract):
    revision: int = Field(ge=0)


class ImportRequest(Revision):
    text: str = Field(max_length=65536)


class UrlRequest(Contract):
    url: str = Field(max_length=8192)


class MergeSpeakers(Revision):
    source_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    target_id: str = Field(pattern=r"^[a-f0-9]{32}$")


class AssignSpeaker(Revision):
    turn_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    speaker_id: str = Field(pattern=r"^(|[a-f0-9]{32})$")


def create_app(root: Path, port: int = 8765, start_worker: bool = True) -> FastAPI:
    store = Store(root)
    origin = f"http://127.0.0.1:{port}"
    processes = []

    @asynccontextmanager
    async def lifespan(app):
        lock = (store.root / "launcher.lock").open("a+b")
        try:
            lock.seek(0)
            if os.name == "nt":
                import msvcrt
                if lock.read(1) == b"":
                    lock.write(b"0")
                    lock.flush()
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            if start_worker:
                log = (store.root / "worker.log").open("a", encoding="utf-8")
                processes.append(subprocess.Popen([sys.executable, "-m", "rss2vid_local.worker",
                                                     str(store.root), "--parent", str(os.getpid())],
                                                    stdout=log, stderr=log))
                log.close()
            yield
        finally:
            for process in processes:
                stop_owned(process)
            lock.close()

    app = FastAPI(lifespan=lifespan)
    app.state.store = store

    @app.middleware("http")
    async def boundary(request: Request, call_next):
        if request.headers.get("host") != f"127.0.0.1:{port}":
            return JSONResponse({"detail": "Invalid local Host"}, status_code=403)
        supplied_origin = request.headers.get("origin")
        if supplied_origin and supplied_origin != origin:
            return JSONResponse({"detail": "Unexpected Origin"}, status_code=403)
        if request.url.path.startswith("/api"):
            fetch_site = request.headers.get("sec-fetch-site")
            if fetch_site is not None and fetch_site not in ("same-origin", "none"):
                return JSONResponse({"detail": "Same-origin browser request required"}, status_code=403)
            if request.method not in ("GET", "HEAD") and supplied_origin != origin and fetch_site != "same-origin":
                return JSONResponse({"detail": "Local Origin or same-origin browser request required for changes"},
                                    status_code=403)
            size = 0
            body = []
            async for block in request.stream():
                size += len(block)
                if size > 12 * 1024 * 1024:
                    return JSONResponse({"detail": "Request exceeds 12 MiB"}, status_code=413)
                body.append(block)
            request._body = b"".join(body)
        response = await call_next(request)
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(ValueError)
    async def bad_value(request, error):
        return JSONResponse({"detail": str(error)}, status_code=409 if isinstance(error, Conflict) else 400)

    @app.exception_handler(KeyError)
    async def missing(request, error):
        return JSONResponse({"detail": str(error)}, status_code=404)

    @app.get("/api/status")
    def status():
        import shutil
        try:
            tools = capabilities()
            error = ""
        except ValueError as e:
            tools, error = {}, str(e)
        if processes and processes[0].poll() is not None:
            error = (error + " Local worker stopped; restart launcher and inspect worker.log").strip()
        speaker_ready, speaker_error = False, ""
        if (store.root / "speaker-model.json").is_file():
            try:
                local_models(store.root)
                speaker_ready = True
            except ValueError as e:
                speaker_error = str(e)
        return {"model_ready": (store.root / "model.json").is_file(),
                "speaker_model_ready": speaker_ready, "speaker_model_error": speaker_error,
                "tools": tools, "error": error, "free_gib": round(shutil.disk_usage(store.root).free / 1024**3, 1),
                "uploads": False}

    @app.post("/api/feed")
    def feed(payload: UrlRequest):
        return load_feed(payload.url, store.root)

    @app.get("/api/jobs")
    def jobs():
        return store.list()

    @app.post("/api/jobs")
    def select(payload: Selection):
        if not payload.rights_confirmed:
            raise ValueError("Confirm permission to adapt this recording/artwork")
        episode = payload.episode
        if not all(isinstance(episode.get(k), str) for k in ("feed", "url", "title")):
            raise ValueError("Episode requires feed, selected enclosure URL and title")
        validate_url(episode["feed"])
        validate_url(episode["url"])
        job = store.create(episode)
        if job["language"] != payload.language:
            job = store.edit(job["id"], job["revision"], {"language": payload.language})
        return job

    @app.get("/api/jobs/{job_id}")
    def get_job(job_id: str):
        job = store.get(job_id)
        return {**job, "speaker_summaries": summaries(job),
                "tasks": store.tasks(job_id), "artifacts": store.artifacts(job_id)}

    @app.patch("/api/jobs/{job_id}")
    def edit(job_id: str, payload: Edit):
        changes = payload.model_dump(exclude_none=True)
        changes.pop("revision")
        if payload.brand and payload.brand.logo:
            if not (store.job_dir(job_id) / "assets" / payload.brand.logo).is_file():
                raise ValueError("Brand logo is not a managed asset")
        return store.edit(job_id, payload.revision, changes)

    @app.post("/api/jobs/{job_id}/prepare/{kind}")
    def prepare(job_id: str, kind: Literal["download", "transcribe"]):
        job = store.get(job_id)
        if kind == "download" and job["source"]:
            raise ValueError("Source already downloaded; reuse it rather than replacing reviewed audio")
        if kind == "transcribe" and not job["source"]:
            raise ValueError("Download the source first")
        return {"task_id": store.enqueue(job_id, kind, {})}

    @app.post("/api/jobs/{job_id}/speakers/detect")
    def detect_speakers(job_id: str, payload: Revision):
        job = store.get(job_id)
        if job["revision"] != payload.revision:
            raise Conflict("Save/reload edits before detecting speakers")
        if not job["source"] or not job["cues"]:
            raise ValueError("Download and transcribe before detecting speakers")
        if job.get("speakers"):
            raise ValueError("Speakers already detected; merge or reassign groups instead")
        local_models(store.root)
        return {"task_id": store.enqueue(job_id, "diarize", {})}

    @app.post("/api/jobs/{job_id}/speakers/merge")
    def merge_speakers(job_id: str, payload: MergeSpeakers):
        return store.edit(job_id, payload.revision,
                          merge_groups(store.get(job_id), payload.source_id, payload.target_id))

    @app.post("/api/jobs/{job_id}/speakers/assign")
    def assign_speaker(job_id: str, payload: AssignSpeaker):
        return store.edit(job_id, payload.revision,
                          reassign_turn(store.get(job_id), payload.turn_id, payload.speaker_id))

    @app.post("/api/jobs/{job_id}/cancel")
    def cancel(job_id: str):
        store.get(job_id)
        store.cancel(job_id)
        return {"cancelled": True}

    @app.post("/api/jobs/{job_id}/retry/{task_id}")
    def retry(job_id: str, task_id: str):
        with store.connection() as db:
            task = db.execute("SELECT * FROM tasks WHERE id=? AND job_id=?", (task_id, job_id)).fetchone()
        if not task or task["status"] not in ("failed", "cancelled", "interrupted"):
            raise ValueError("Only failed, cancelled or interrupted tasks may be retried")
        inputs = json.loads(task["input"])
        if task["kind"] == "render":
            old = inputs["snapshot"]
            inputs = {"snapshot": snapshot(store.get(job_id), old["output_id"], old["sample"])}
        return {"task_id": store.enqueue(job_id, task["kind"], inputs)}

    @app.post("/api/jobs/{job_id}/render")
    def compose(job_id: str, payload: RenderRequest):
        job = store.get(job_id)
        if job["revision"] != payload.revision:
            raise Conflict("Save/reload edits before rendering")
        if payload.output_id != "episode":
            clip = next((c for c in job["clips"] if c["id"] == payload.output_id), None)
            if not clip or not clip["selected"] or clip["rejected"]:
                raise ValueError("Select a non-rejected clip before rendering")
        return {"task_id": store.enqueue(job_id, "render",
                {"snapshot": snapshot(job, payload.output_id, payload.sample)})}

    @app.post("/api/jobs/{job_id}/suggest")
    def suggest(job_id: str, payload: Revision):
        job = store.get(job_id)
        return store.edit(job_id, payload.revision, {"clips": job["clips"] + suggestions(job)})

    @app.post("/api/jobs/{job_id}/import")
    def import_clips(job_id: str, payload: ImportRequest):
        job = store.get(job_id)
        return store.edit(job_id, payload.revision,
                          {"clips": job["clips"] + import_suggestions(job, payload.text)})

    @app.get("/api/jobs/{job_id}/copilot")
    def prompt(job_id: str, start_us: int, end_us: int):
        return {"prompt": copilot_prompt(store.get(job_id), start_us, end_us)}

    def save_image(job_id: str, data: bytes) -> str:
        import io
        if len(data) > 10 * 1024 * 1024:
            raise ValueError("Artwork exceeds 10 MiB")
        try:
            with Image.open(io.BytesIO(data)) as image:
                if image.format not in ("PNG", "JPEG") or image.width * image.height > 16_000_000:
                    raise ValueError("Artwork must be PNG/JPEG at most 16 megapixels")
                image.load()
                directory = store.job_dir(job_id) / "assets"
                directory.mkdir(exist_ok=True)
                temp = directory / f"{identifier()}.png"
                image.convert("RGB").save(temp)
                name = file_hash(temp) + ".png"
                temp.replace(directory / name)
                return name
        except (UnidentifiedImageError, Image.DecompressionBombError, OSError) as error:
            raise ValueError("Artwork is not a valid bounded PNG/JPEG") from error

    @app.post("/api/jobs/{job_id}/logo")
    async def logo(job_id: str, file: UploadFile):
        store.get(job_id)
        return {"logo": save_image(job_id, await file.read(10 * 1024 * 1024 + 1))}

    @app.post("/api/jobs/{job_id}/artwork")
    def artwork(job_id: str, payload: UrlRequest):
        store.get(job_id)
        temp = store.job_dir(job_id) / f"art-{identifier()}.partial"
        try:
            stream_download(payload.url, temp, 10 * 1024 * 1024, 300)
            return {"logo": save_image(job_id, temp.read_bytes())}
        finally:
            temp.unlink(missing_ok=True)

    @app.get("/api/jobs/{job_id}/source")
    def source(job_id: str):
        job = store.get(job_id)
        if not job["source"]:
            raise ValueError("Source has not been downloaded")
        path = store.job_dir(job_id) / job["source"]
        if not path.is_file():
            raise ValueError("Source missing; retry download")
        with path.open("rb") as stream:
            magic = stream.read(12)
        media_type = ("audio/wav" if magic.startswith(b"RIFF") else
                      "audio/flac" if magic.startswith(b"fLaC") else
                      "audio/ogg" if magic.startswith(b"OggS") else
                      "audio/mp4" if magic[4:8] == b"ftyp" else "audio/mpeg")
        return FileResponse(path, media_type=media_type)

    @app.get("/api/artifacts/{artifact_id}/{name}")
    def artifact_file(artifact_id: str, name: Literal["video.mp4", "preview.png", "captions.srt",
                                                   "captions.vtt", "transcript.json", "manifest.json"]):
        artifact = store.artifact(artifact_id)
        directory = store.job_dir(artifact["job_id"]) / artifact["directory"]
        return FileResponse(directory / name)

    @app.post("/api/artifacts/{artifact_id}/decision")
    def decision(artifact_id: str, payload: Decision):
        return store.decide(artifact_id, payload.decision, payload.note)

    @app.post("/api/jobs/{job_id}/export")
    def export(job_id: str):
        directory = store.export(job_id)
        return {"directory": str(directory), "message": "Approved files copied locally; nothing uploaded"}

    static = Path(__file__).parent.parent / "web" / "dist"
    if static.is_dir():
        app.mount("/", StaticFiles(directory=static, html=True), name="review")
    else:
        @app.get("/")
        def missing_build():
            raise HTTPException(503, "Build the UI: npm --prefix web ci; npm --prefix web run build")
    return app
