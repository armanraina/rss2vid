from fastapi import FastAPI
from pydantic import Field, StrictBool

from .batch import Batch, library_state
from .models import Contract
from .store import Store


class BatchRequest(Contract):
    episodes: list[dict] = Field(min_length=1, max_length=100)
    language: str = Field(default="en", pattern=r"^[a-z]{2,3}$")
    rights_confirmed: StrictBool


class FeedRef(Contract):
    feed: str = Field(min_length=1, max_length=8192)


class Enroll(FeedRef):
    channel: str = Field(min_length=1, max_length=128)
    made_for_kids: StrictBool
    rights_confirmed: StrictBool
    private_uploads: StrictBool
    language: str = Field(default="en", pattern=r"^[a-z]{2,3}$")


class PrivateSelection(Contract):
    job_ids: list[str] = Field(min_length=1, max_length=100)
    channel_id: str = Field(min_length=1, max_length=128)
    made_for_kids: StrictBool


class ConfirmSelection(PrivateSelection):
    selection_key: str = Field(pattern=r"^[a-f0-9]{64}$")


def register_batch(app: FastAPI, store: Store):
    batch = Batch(store)

    @app.get("/api/batch")
    def state():
        return batch.state()

    @app.get("/api/batch/library")
    def library(feed: str, status: str | None = None):
        return library_state(store, feed, status)

    @app.post("/api/batch")
    def queue(payload: BatchRequest):
        return batch.queue_manual(payload.episodes, payload.rights_confirmed, payload.language)

    @app.post("/api/batch/enable")
    def enable(payload: Enroll):
        return batch.enable(payload.feed, payload.channel, payload.made_for_kids,
                            payload.rights_confirmed, payload.private_uploads, payload.language)

    @app.post("/api/batch/disable")
    def disable(payload: FeedRef):
        return batch.disable(payload.feed)

    @app.post("/api/batch/{item_id}/retry")
    def retry(item_id: str):
        return batch.retry(item_id)

    @app.post("/api/batch/{item_id}/release")
    def release(item_id: str):
        return batch.release(item_id)

    @app.post("/api/batch/private/preview")
    def private_preview(payload: PrivateSelection):
        from . import bulk_upload, youtube
        with youtube.account_client(store) as accounts:
            return bulk_upload.preview(accounts, **payload.model_dump())

    @app.post("/api/batch/private/confirm")
    def private_confirm(payload: ConfirmSelection):
        from . import bulk_upload, youtube
        with youtube.account_client(store) as accounts:
            return bulk_upload.confirm(accounts, **payload.model_dump())

    return batch
