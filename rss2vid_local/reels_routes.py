"""Mount once with app.include_router(reels_router(store)).

GET /reels returns paginated lightweight cross-episode summaries.
GET /jobs/{job_id}/reels returns an enriched editor Job, without history.
POST /jobs/{job_id}/reels/pick takes revision, start_us, end_us, title.
POST /jobs/{job_id}/reels/{clip_id}/edit takes revision plus optional
start_us/end_us/title and decision ("keep" or "skip").
The same clip prefix has POST /render (revision, audio_revision, sample),
/decision (+artifact_id, decision, optional note), and /export (+artifact_id).
Every mutation returns the same enriched Job; export adds reels_export with
directory, export_id and download_url. Existing render worker tasks are reused.
Generation belongs exclusively to the preparation hook ensure_candidates().
"""
from typing import Annotated, Literal

from fastapi import APIRouter, Path, Query
from fastapi.responses import FileResponse
from pydantic import Field

from . import reels
from .models import Contract

ID = Annotated[str, Path(pattern=r"^[a-f0-9]{32}$")]


class Revision(Contract):
    revision: int = Field(ge=0, strict=True)


class Pick(Revision):
    start_us: int = Field(ge=0, strict=True)
    end_us: int = Field(gt=0, strict=True)
    title: str = Field(min_length=1, max_length=120)


class Trim(Revision):
    start_us: int | None = Field(default=None, ge=0, strict=True)
    end_us: int | None = Field(default=None, gt=0, strict=True)
    title: str | None = Field(default=None, min_length=1, max_length=120)
    decision: Literal["keep", "skip"] | None = None


class MediaRevision(Revision):
    audio_revision: int = Field(ge=0, strict=True)


class Render(MediaRevision):
    sample: bool = True


class ExactFile(MediaRevision):
    artifact_id: str = Field(pattern=r"^[a-f0-9]{32}$")


class Decision(ExactFile):
    decision: Literal["approved", "rejected"]
    note: str = Field(default="", max_length=500)


def reels_router(store) -> APIRouter:
    router = APIRouter(prefix="/api")

    @router.get("/reels")
    def reel_inbox(limit: int = Query(50, ge=1, le=100), offset: int = Query(0, ge=0)):
        return reels.inbox(store, limit=limit, offset=offset)

    @router.get("/jobs/{job_id}/reels")
    def get(job_id: ID):
        return reels.describe(store, job_id)

    @router.post("/jobs/{job_id}/reels/pick")
    def pick(job_id: ID, payload: Pick):
        reels.edit_clip(store, job_id, **payload.model_dump())
        return get(job_id)

    @router.post("/jobs/{job_id}/reels/{clip_id}/edit")
    def edit(job_id: ID, clip_id: ID, payload: Trim):
        reels.edit_clip(store, job_id, clip_id=clip_id, **payload.model_dump())
        return get(job_id)

    @router.post("/jobs/{job_id}/reels/{clip_id}/render")
    def render(job_id: ID, clip_id: ID, payload: Render):
        reels.request_render(store, job_id, clip_id, **payload.model_dump())
        return get(job_id)

    @router.post("/jobs/{job_id}/reels/{clip_id}/decision")
    def decision(job_id: ID, clip_id: ID, payload: Decision):
        reels.decide(store, job_id, clip_id, **payload.model_dump())
        return get(job_id)

    @router.post("/jobs/{job_id}/reels/{clip_id}/export")
    def export(job_id: ID, clip_id: ID, payload: ExactFile):
        result = reels.export_clip(store, job_id, clip_id, **payload.model_dump())
        return {**get(job_id), "reels_export": result}

    @router.get("/jobs/{job_id}/reels/{clip_id}/exports/{export_id}/video.mp4")
    def download(job_id: ID, clip_id: ID, export_id: ID):
        return FileResponse(reels.exported_file(store, job_id, clip_id, export_id),
                            media_type="video/mp4", filename=f"reel-{clip_id}.mp4")

    return router
