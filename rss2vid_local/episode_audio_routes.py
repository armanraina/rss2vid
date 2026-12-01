import time
from threading import Lock

from fastapi import APIRouter, Request
from pydantic import Field

from . import episode_audio
from .local_picker import choose_on_desktop, pick_file
from .models import Contract, identifier
from .store import Conflict


class Revision(Contract):
    revision: int = Field(ge=0, strict=True)


class Selection(Revision):
    token: str = Field(pattern=r"^[a-f0-9]{32}$")


class Saved(Revision):
    source_hash: str = Field(pattern=r"^[a-f0-9]{64}$")


def audio_source_router(store):
    router = APIRouter(prefix="/api/jobs/{job_id}/audio-source")
    pending = {}
    lock = Lock()

    def remember(candidate):
        token, now = identifier(), time.monotonic()
        with lock:
            for key, (expires, previous) in list(pending.items()):
                if expires < now or previous["job_id"] == candidate["job_id"]:
                    del pending[key]
            if len(pending) >= 32:
                del pending[next(iter(pending))]
            pending[token] = (now + 1800, candidate)
        return {"token": token, **{k: candidate[k] for k in ("name", "duration_us", "same_audio", "recovers_edits")}}

    @router.get("")
    def read(job_id: str):
        return episode_audio.status(store, job_id)

    @router.post("/pick")
    def pick(job_id: str, payload: Revision, request: Request):
        with store.connection() as db:
            episode_audio.require_idle_revision(db, job_id, payload.revision)
        path = choose_on_desktop(request, lambda: pick_file(audio=True))
        return remember(episode_audio.inspect_file(store, job_id, payload.revision, path)) if path else None

    @router.post("/saved")
    def saved(job_id: str, payload: Saved):
        return remember(episode_audio.inspect_saved(store, job_id, payload.revision, payload.source_hash))

    @router.post("/apply")
    def apply(job_id: str, payload: Selection):
        with lock:
            entry = pending.get(payload.token)
            if not entry or entry[0] < time.monotonic() or entry[1]["job_id"] != job_id:
                raise Conflict("This audio choice expired or belongs to another episode. Choose the file again.")
            del pending[payload.token]
        return episode_audio.apply(store, job_id, payload.revision, entry[1])

    @router.post("/restore")
    def restore(job_id: str, payload: Revision):
        return episode_audio.restore(store, job_id, payload.revision)

    return router
