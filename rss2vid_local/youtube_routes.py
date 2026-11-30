import json
from threading import Lock

from fastapi import APIRouter
from pydantic import StrictBool

from .models import Contract
from .store import Conflict
from .youtube import UploadDetails, account_client, existing, prepare, receipt, reconcile


class Connect(Contract):
    terms_accepted: StrictBool


def youtube_router(store):
    router = APIRouter(prefix="/api/youtube")
    interactive = Lock()

    def exclusive(action):
        if not interactive.acquire(blocking=False):
            raise Conflict("Complete the current YouTube confirmation first")
        try:
            with account_client(store) as accounts:
                return action(accounts)
        finally:
            interactive.release()

    @router.get("/status")
    def status():
        with account_client(store) as accounts:
            return accounts.status()

    @router.post("/connect")
    def connect(payload: Connect):
        if not payload.terms_accepted:
            raise ValueError("Accept the privacy notice and YouTube terms to connect")
        return {"channel": exclusive(lambda accounts: accounts.connect())}

    @router.post("/disconnect")
    def disconnect():
        exclusive(lambda accounts: accounts.disconnect())
        return {"channel": None}

    @router.post("/artifacts/{artifact_id}/upload")
    def upload(artifact_id: str, payload: UploadDetails):
        def enqueue(accounts):
            intent = prepare(accounts, artifact_id, payload)
            if intent["status"] != "uploaded":
                a = store.artifact(artifact_id)
                intent["task_id"] = store.enqueue(a["job_id"], "youtube-upload", {"transfer_id": intent["id"]})
            return intent
        return exclusive(enqueue)

    @router.get("/artifacts/{artifact_id}")
    def transfer_status(artifact_id: str):
        artifact = store.artifact(artifact_id)
        with account_client(store) as accounts, store.connection() as db:
            row = existing(accounts, artifact)
            if not row:
                return {"transfer": None}
            result = receipt(row)
            spec = json.loads(accounts.unprotect(row["spec"])) if row["spec"] else {}
            task = db.execute("SELECT status,progress,message FROM tasks WHERE kind='youtube-upload' "
                              "AND json_extract(input,'$.transfer_id')=? ORDER BY created DESC LIMIT 1",
                              (row["id"],)).fetchone()
            return {"transfer": {**result, "metadata": spec.get("meta"), "mode": spec.get("mode"),
                                 "task": dict(task) if task else None}}

    @router.post("/artifacts/{artifact_id}/reconcile")
    def reset_after_check(artifact_id: str):
        exclusive(lambda accounts: reconcile(accounts, artifact_id))
        return {"message": "A new manual upload may now be confirmed"}

    return router
