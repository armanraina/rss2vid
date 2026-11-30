from fastapi import FastAPI
from pydantic import Field, StrictBool

from .batch import Batch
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


def register_batch(app: FastAPI, store: Store):
    batch = Batch(store)

    @app.get("/api/batch")
    def state():
        return batch.state()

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

    return batch
