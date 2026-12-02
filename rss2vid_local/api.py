import json
import os
import subprocess
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException, Request, UploadFile, Form, Query
from fastapi.responses import Response
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import Field

from .intake import load_feed, stream_download, validate_url
from .media import capabilities
from .models import Brand, Contract, Edit, Visual, digest, file_hash, identifier
from .pipeline import copilot_prompt, import_suggestions, snapshot, suggestions
from .store import Conflict, Store
from .speakers import local_models, merge_groups, reassign_turn, summaries
from .pipeline import sample_window
from .worker import stop_owned
from .auditions import audition
from .audio import AudioMode


class Selection(Contract):
    episode: dict
    rights_confirmed: bool
    language: str = Field(default="en", pattern=r"^[a-z]{2,3}$")
    prepare: bool = False
    model_consent: bool = False


class RenderRequest(Contract):
    output_id: str = Field(default="episode", pattern=r"^(episode|camera|[a-f0-9]{32})$")
    sample: bool = False
    revision: int = Field(ge=0)
    sample_start_us: int | None = Field(default=None, ge=0, strict=True)
    sample_duration_us: int = Field(default=10_000_000, ge=1_000_000, le=30_000_000, strict=True)
    audio_revision: int | None = Field(default=None, ge=0, strict=True)


class Decision(Contract):
    decision: Literal["approved", "rejected"]
    note: str = Field(default="", max_length=500)


class Revision(Contract):
    revision: int = Field(ge=0)


class PrepareRequest(Revision):
    model_consent: bool = False
    rights_confirmed: bool = False


class ShowAudioRequest(Revision):
    mode: AudioMode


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
    confirmed: bool = True


class VisualPreview(Revision):
    visual: Visual
    at_us: int = Field(default=0, ge=0, strict=True)
    format: Literal["landscape", "vertical"] = "landscape"
    brand: Brand | None = None


def create_app(root: Path, port: int = 8765, start_worker: bool = True) -> FastAPI:
    store = Store(root)
    from .storage_usage import UsageCache
    storage_usage = UsageCache(store.root)
    origin = f"http://127.0.0.1:{port}"
    processes = []

    @asynccontextmanager
    async def lifespan(app):
        from threading import Event, Thread
        from .youtube_account import maintain_account
        stop_maintenance = Event()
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
                                                    stdin=subprocess.DEVNULL, stdout=log, stderr=log))
                log.close()
                Thread(target=maintain_account, args=(store, stop_maintenance),
                       name="youtube-grant-check", daemon=True).start()
            yield
        finally:
            stop_maintenance.set()
            for process in processes:
                stop_owned(process)
            lock.close()

    app = FastAPI(lifespan=lifespan)
    app.state.store = store
    from .youtube_routes import youtube_router
    app.include_router(youtube_router(store))
    from .library_routes import library_router
    app.include_router(library_router(store))
    from .camera_routes import camera_router
    app.include_router(camera_router(store))
    from .episode_audio_routes import audio_source_router
    app.include_router(audio_source_router(store))
    from .reels_routes import reels_router
    app.include_router(reels_router(store))
    from .ad_routes import ad_router
    app.include_router(ad_router(store))
    from .host_routes import hosts_router
    app.include_router(hosts_router(store))
    from .cleanup_routes import cleanup_router
    app.include_router(cleanup_router(store))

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
    def status(storage: bool = False):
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
        try:
            free = shutil.disk_usage(store.root).free
        except OSError:
            free = None
            error = (error + " Drive free space could not be read.").strip()
        result = {"model_ready": (store.root / "model.json").is_file(),
                "speaker_model_ready": speaker_ready, "speaker_model_error": speaker_error,
                "tools": tools, "error": error, "free_gib": round(free / 1024**3, 1) if free is not None else None,
                "free_bytes": free,
                "uploads": True}
        if storage:
            result["storage"] = storage_usage.read()
        return result

    @app.post("/api/feed")
    def feed(payload: UrlRequest):
        return load_feed(payload.url, store.root)

    class NumberingRequest(Contract):
        feed: str
        revision: int = Field(ge=0)
        offset: int = Field(ge=-999999999,le=999999999)

    @app.post("/api/show-numbering")
    def show_numbering(payload: NumberingRequest):
        from .catalog import set_offset
        validate_url(payload.feed)
        return set_offset(store,payload.feed,payload.revision,payload.offset)

    @app.get("/api/jobs")
    def jobs(summary: bool = False):
        """Poll with summary=true or /api/library; full legacy drafts stream as one JSON array."""
        if summary:
            return JSONResponse(store.project_summaries())
        rows = store.list()
        def encoded():
            yield "["
            for index, row in enumerate(rows):
                # The C encoder holds the GIL: one 100-MB array starves even other
                # worker threads. Yield between drafts, not only after the array.
                value = json.dumps(row, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
                yield ("," if index else "") + value
            yield "]"
        return StreamingResponse(encoded(), media_type="application/json")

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
        from .profiles import confirm_rights
        confirm_rights(store, episode["feed"])
        if job["language"] != payload.language:
            job = store.edit(job["id"], job["revision"], {"language": payload.language})
        if payload.prepare and not any(task["status"] in ("queued", "running") for task in store.tasks(job["id"])):
            store.enqueue(job["id"], "workflow", {"model_consent": payload.model_consent, "source_epoch":job.get("source_epoch", 0)})
        return job

    @app.post("/api/jobs/{job_id}/workflow")
    def prepare(job_id: str, payload: PrepareRequest):
        from .profiles import confirm_rights, get_show_profile
        job = store.get(job_id, history=False)
        if job["revision"] != payload.revision:
            raise Conflict("Episode changed; reload before resuming preparation")
        if not get_show_profile(store, job["episode"]["feed"])["rights_confirmed"]:
            if not payload.rights_confirmed:
                raise ValueError("Confirm permission to adapt this podcast's recordings and artwork")
            confirm_rights(store, job["episode"]["feed"])
        store.enqueue(job_id, "workflow", {"model_consent": payload.model_consent, "source_epoch":job.get("source_epoch", 0)})
        return get_job(job_id)

    @app.get("/api/jobs/{job_id}")
    def get_job(job_id: str, editor: bool = False, request: Request = None):
        from .guest_review import suggested_name
        from .catalog import settings
        from .profiles import get_show_profile, previous_assignment
        from .voice_matching import describe
        from .readiness import speaker_readiness
        from .episode_status import version
        from .library import episode_state
        etag = '"' + digest([job_id, version(store, job_id=job_id), editor]) + '"'
        if request is not None and request.headers.get("if-none-match") == etag:
            return Response(status_code=304, headers={"ETag":etag})
        job = store.get(job_id, history=not editor)
        try:
            preview_key = digest(snapshot(job,"episode",True))
        except ValueError:
            preview_key = None
        if job.get("camera_positions"):
            from .camera_positions import public
            job["camera_positions"]=public(job["camera_positions"])
        return JSONResponse({**{key:value for key,value in job.items()
                              if key!="_assignment_history" and (not editor or key!="history")},
                "state":episode_state(store,job),
                "preview_key":preview_key, "numbering":settings(store,job["episode"]["feed"]),
                "speaker_summaries": summaries(job),
                "speaker_readiness":speaker_readiness(job),
                "guest_name_suggestion":suggested_name(job),
                "library_item":store.library_item(job_id),
                 "voice_undo": [g["id"] for g in job.get("speakers", []) if previous_assignment(job, g["id"])],
                 "voice_matching": describe(store,job),
                "show_profile": get_show_profile(store, job["episode"]["feed"]),
                "tasks": store.tasks(job_id), "artifacts": store.artifacts(job_id)}, headers={"ETag":etag})

    @app.post("/api/jobs/{job_id}/preview")
    def refresh_preview(job_id: str, payload: Revision):
        if store.get(job_id)["revision"] != payload.revision:
            raise Conflict("Episode changed; reload before refreshing its preview")
        from .workflow import request_preview
        from .catalog import refresh_missing
        refresh_missing(store,job_id)
        if store.get(job_id)["revision"] != payload.revision:
            raise Conflict("Episode changed while RSS metadata loaded; reload before refreshing its preview")
        request_preview(store,job_id)
        return get_job(job_id)

    @app.get("/api/jobs/{job_id}/sample-window")
    def default_sample(job_id: str, output_id: str = Query("episode", pattern=r"^(episode|camera|[a-f0-9]{32})$")):
        start, end = sample_window(store.get(job_id), output_id)
        return {"start_us": start, "end_us": end}

    @app.patch("/api/jobs/{job_id}/show-audio")
    def show_audio(job_id: str, payload: ShowAudioRequest):
        store.set_show_audio(job_id, payload.revision, payload.mode)
        from .workflow import request_preview
        request_preview(store, job_id)
        return get_job(job_id)

    @app.get("/api/jobs/{job_id}/cover-colors")
    def cover_colors(job_id: str):
        from .cover import cached_cover
        store.get(job_id)
        return cached_cover(store.job_dir(job_id))

    @app.post("/api/jobs/{job_id}/cover-colors")
    def suggest_cover_colors(job_id: str):
        from .cover import save_cover
        try:
            job=store.get(job_id)
            artwork=job["episode"].get("artwork","")
            if not artwork:
                artwork=load_feed(job["episode"]["feed"],store.root).get("artwork","")
            if not artwork:
                return {"colors":[],"image":"","message":"No podcast cover in this feed; the manual accent remains available."}
            if not isinstance(artwork,str):
                raise ValueError("Cover artwork URL must be text; the manual accent remains available.")
            validate_url(artwork)
            directory=store.job_dir(job_id)
            temporary=directory/f"cover-download-{identifier()}.partial"
            try:
                stream_download(artwork,temporary,10*1024*1024,60)
                return save_cover(directory,temporary.read_bytes())
            finally:
                temporary.unlink(missing_ok=True)
        except OSError as error:
            raise ValueError("Cannot download or cache the cover; check your connection, free space and file permissions. "
                             "The manual accent remains available.") from error

    @app.patch("/api/jobs/{job_id}")
    def edit(job_id: str, payload: Edit):
        before = store.get(job_id)
        changes = payload.model_dump(exclude_none=True)
        changes.pop("revision")
        if payload.brand and payload.brand.logo != before["brand"]["logo"] and payload.icon_mode is None:
            changes["icon_mode"] = "custom" if payload.brand.logo else "none"
        if "icon_mode" in changes:
            changes["icon_notice"] = ""
        if payload.brand and payload.brand.logo:
            if not (store.job_dir(job_id) / "assets" / payload.brand.logo).is_file():
                raise ValueError("Brand logo is not a managed asset")
        updated = store.edit(job_id, payload.revision, changes)
        if updated.get("settings_version") != 1 and updated.get("show_branding") == "show" and any(
                before.get(field) != updated.get(field) for field in ("brand", "visual", "show_branding", "icon_mode")):
            from .profiles import remember_branding
            remember_branding(store, updated)
        return get_job(job_id)

    @app.post("/api/jobs/{job_id}/prepare/{kind}")
    def prepare(job_id: str, kind: Literal["download", "transcribe"]):
        job = store.get(job_id)
        if kind == "download" and job["source"]:
            raise ValueError("Source already downloaded; reuse it rather than replacing reviewed audio")
        if kind == "transcribe" and not job["source"]:
            raise ValueError("Download the source first")
        return {"task_id": store.enqueue(job_id, kind, {"source_epoch":job.get("source_epoch", 0)})}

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
        return {"task_id": store.enqueue(job_id, "diarize", {"source_epoch":job.get("source_epoch", 0)})}

    @app.post("/api/jobs/{job_id}/speakers/merge")
    def merge_speakers(job_id: str, payload: MergeSpeakers):
        return store.edit(job_id, payload.revision,
                          merge_groups(store.get(job_id), payload.source_id, payload.target_id))

    @app.post("/api/jobs/{job_id}/speakers/assign")
    def assign_speaker(job_id: str, payload: AssignSpeaker):
        return store.edit(job_id, payload.revision,
                          reassign_turn(store.get(job_id), payload.turn_id, payload.speaker_id, payload.confirmed))

    @app.post("/api/jobs/{job_id}/visual-preview")
    def visual_preview(job_id: str, payload: VisualPreview):
        import base64
        import io
        import copy
        from .media import display_cues
        from .visuals import SERIF, SANS, layout, plate_image, draw_lines
        job = copy.deepcopy(store.get(job_id))
        if job["revision"] != payload.revision:
            raise Conflict("Reload current edits before previewing")
        if payload.visual.preset == "classic":
            raise ValueError("Classic preview uses its encoded landscape/vertical sample")
        if payload.at_us >= job["duration_us"]:
            raise ValueError("Choose a playhead inside the recording")
        job["visual"] = payload.visual.model_dump()
        if payload.brand:
            job["brand"] = payload.brand.model_dump()
        from .visuals import validate_assets
        validate_assets(job, store.job_dir(job_id))
        snap = snapshot(job, "episode", False)
        width, height = (540, 960) if payload.format == "vertical" else (960, 540)
        geometry = layout(snap["scene"], width, height)
        logo = store.job_dir(job_id) / "assets" / job["brand"]["logo"] if job["brand"]["logo"] else None
        if logo and (not logo.is_file() or file_hash(logo) + ".png" != job["brand"]["logo"]):
            raise ValueError("Logo is missing or changed")
        image = plate_image(snap, geometry, store.job_dir(job_id) / "assets", logo, payload.at_us)
        captions = display_cues(snap["cues"], width, geometry["caption_size"], geometry["caption_width"],
                                SERIF if geometry["notes"] else SANS, False)
        current = next((cue for cue in captions if cue["start_us"] <= payload.at_us < cue["end_us"]), None)
        if current:
            from PIL import ImageDraw, ImageFont
            font = ImageFont.truetype(str(SERIF if geometry["notes"] else SANS), geometry["caption_size"])
            draw_lines(ImageDraw.Draw(image), current["text"].split("\n"),
                       geometry["caption_x"] if geometry["notes"] else width // 2,
                       geometry["caption_y"], font, geometry["foreground"], not geometry["notes"])
        buffer = io.BytesIO()
        image.save(buffer, format="PNG")
        return {"image": "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode(),
                "message": "Layout/turn preview only; the actual mixed-track waveform appears in encoded samples."}

    @app.post("/api/jobs/{job_id}/speakers/{speaker_id}/portrait")
    async def upload_portrait(job_id: str, speaker_id: str, file: UploadFile,
                              revision: int = Form(ge=0), rights_confirmed: bool = Form(),
                              portrait_confirmed: bool = Form()):
        job = store.get(job_id)
        if job["revision"] != revision:
            raise Conflict("Reload before attaching a portrait")
        group = next((group for group in job.get("speakers", []) if group["id"] == speaker_id), None)
        if not group or not group["name"] or not group["confirmed"]:
            raise ValueError("Listen and confirm this speaker's name before attaching a portrait")
        if not rights_confirmed or not portrait_confirmed:
            raise ValueError("Confirm image rights and that this photo belongs to this speaker")
        filename = save_image(job_id, await file.read(10 * 1024 * 1024 + 1), portrait=True)
        groups = [{**speaker, "portrait": filename, "portrait_confirmed": True,
                   "crop": {"x": .5, "y": .5, "zoom": 1}} if speaker["id"] == speaker_id else speaker
                  for speaker in job["speakers"]]
        return store.edit(job_id, revision, {"speakers": groups})

    @app.get("/api/jobs/{job_id}/speakers/{speaker_id}/portrait")
    def portrait_thumbnail(job_id: str, speaker_id: str, x: float = Query(.5, ge=0, le=1),
                           y: float = Query(.5, ge=0, le=1), zoom: float = Query(1, ge=1, le=3)):
        import io
        from .visuals import crop_portrait
        job = store.get(job_id)
        group = next((group for group in job.get("speakers", []) if group["id"] == speaker_id), None)
        if not group or not group.get("portrait"):
            raise ValueError("No local portrait attached")
        path = store.job_dir(job_id) / "assets" / group["portrait"]
        if not path.is_file() or file_hash(path) + ".png" != group["portrait"]:
            raise ValueError("Portrait is missing or changed; replace it explicitly")
        buffer = io.BytesIO()
        crop_portrait(path, {"x": x, "y": y, "zoom": zoom}, 320).save(buffer, format="PNG")
        return Response(buffer.getvalue(), media_type="image/png")

    @app.post("/api/jobs/{job_id}/cancel")
    def cancel(job_id: str):
        store.get(job_id)
        batch.cancel_job(job_id)
        return {"cancelled": True}

    @app.post("/api/jobs/{job_id}/retry/{task_id}")
    def retry(job_id: str, task_id: str):
        with store.connection() as db:
            task = db.execute("SELECT * FROM tasks WHERE id=? AND job_id=?", (task_id, job_id)).fetchone()
        if not task or task["status"] not in ("failed", "cancelled", "interrupted"):
            raise ValueError("Only failed, cancelled or interrupted tasks may be retried")
        if task["kind"] in ("batch_render", "batch_private"):
            raise ValueError("Retry this item from the batch queue so its enrollment is rechecked")
        if task["kind"] == "youtube-upload":
            raise ValueError("Open the artifact's YouTube panel to confirm and resume this upload")
        inputs = json.loads(task["input"])
        source_epoch = inputs.get("source_epoch", 0)
        if source_epoch != store.get(job_id).get("source_epoch", 0):
            raise Conflict("This task belongs to another audio timeline. Start a new action for the current source.")
        if task["kind"] == "render":
            old = inputs["snapshot"]
            inputs = {"snapshot": snapshot(store.get(job_id), old["output_id"], old["sample"],
                old["start_us"] if old["sample"] else None,
                old["end_us"] - old["start_us"] if old["sample"] else 10_000_000)}
        return {"task_id": store.enqueue(job_id, task["kind"], {**inputs, "source_epoch":source_epoch})}

    @app.post("/api/jobs/{job_id}/render")
    def compose(job_id: str, payload: RenderRequest):
        job = store.get(job_id)
        if (payload.audio_revision is not None
                and payload.audio_revision != job["audio_settings"]["show_revision"]):
            raise Conflict("The show's audio default changed. Reload before rendering.")
        if not payload.sample:
            from .readiness import SpeakerHold, speaker_readiness
            readiness = speaker_readiness(job)
            if not readiness["ready"]:
                raise SpeakerHold(readiness)
        if job["revision"] != payload.revision:
            raise Conflict("Save/reload edits before rendering")
        if not payload.sample and (payload.sample_start_us is not None or payload.sample_duration_us != 10_000_000):
            raise ValueError("Sample controls cannot change a final output range")
        if payload.output_id not in ("episode", "camera"):
            clip = next((c for c in job["clips"] if c["id"] == payload.output_id), None)
            if not clip or not clip["selected"] or clip["rejected"]:
                raise ValueError("Select a non-rejected clip before rendering")
        else:
            from .catalog import refresh_missing
            refresh_missing(store,job_id)
            job = store.get(job_id)
            if job["revision"] != payload.revision:
                raise Conflict("Episode changed while RSS metadata loaded; reload before rendering")
            if (payload.audio_revision is not None
                    and payload.audio_revision != job["audio_settings"]["show_revision"]):
                raise Conflict("The show's audio default changed. Reload before rendering.")
        return {"task_id": store.enqueue(job_id, "render",
                {"source_epoch":job.get("source_epoch", 0), "snapshot": snapshot(job, payload.output_id, payload.sample,
                                      payload.sample_start_us, payload.sample_duration_us)})}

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

    def save_image(job_id: str, data: bytes, portrait: bool = False) -> str:
        from .images import save_image as save
        return save(store.job_dir(job_id) / "assets", data, portrait)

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

    @app.get("/api/jobs/{job_id}/audition")
    def speaker_audition(job_id: str, request: Request, start_us: int, end_us: int, version: str | None = None):
        if request.headers.get("origin") != origin and request.headers.get("sec-fetch-site") != "same-origin":
            raise HTTPException(403, "Same-origin request required to prepare speaker audio")
        value = store.get(job_id)
        if version and version != value["source_hash"]:
            raise Conflict("Episode audio changed. Reopen this audition on the current source.")
        return Response(audition(value, store.job_dir(value["id"]), start_us, end_us), media_type="audio/wav")

    @app.get("/api/jobs/{job_id}/source")
    def source(job_id: str, version: str | None = None):
        job = store.get(job_id)
        if version and version != job["source_hash"]:
            raise Conflict("Episode audio changed. Reload the player.")
        if job.get("source_issue"):
            raise ValueError(job["source_issue"])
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

    from .profile_api import register_profile_routes
    register_profile_routes(app, store, get_job)

    from .batch_api import register_batch
    batch = register_batch(app, store)
    static = Path(__file__).parent.parent / "web" / "dist"
    if static.is_dir():
        app.mount("/", StaticFiles(directory=static, html=True), name="review")
    else:
        @app.get("/")
        def missing_build():
            raise HTTPException(503, "Build the UI: npm --prefix web ci; npm --prefix web run build")
    return app
