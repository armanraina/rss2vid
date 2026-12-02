from fastapi import APIRouter
from pydantic import Field

from . import ads
from .models import Contract
from .reels_routes import ID


class Choice(Contract):
    revision: int = Field(ge=0, strict=True)
    remove: bool = Field(strict=True)


def ad_router(store):
    router = APIRouter(prefix="/api/jobs")

    @router.get("/{job_id}/ads")
    def describe(job_id: ID):
        return ads.describe(store, job_id)

    @router.post("/{job_id}/ads/{candidate_id}")
    def choose(job_id: ID, candidate_id: ID, payload: Choice):
        return ads.choose(store, job_id, payload.revision, candidate_id, payload.remove)

    return router
