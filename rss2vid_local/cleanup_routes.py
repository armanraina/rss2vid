from typing import Annotated

from fastapi import APIRouter
from pydantic import Field, StrictBool

from . import storage_cleanup
from .models import Contract
from .reels_routes import ID


class CleanupChoice(Contract):
    selected: list[Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]] = Field(min_length=1, max_length=200)
    confirmed: StrictBool


def cleanup_router(store):
    router = APIRouter(prefix="/api/cleanup")

    @router.get("")
    def preview():
        return storage_cleanup.preview(store)

    @router.post("/{review_id}")
    def confirm(review_id: ID, payload: CleanupChoice):
        return storage_cleanup.apply(store, review_id, payload.selected, payload.confirmed)

    return router
