"""Transfer only verified render bytes, under manual or explicitly enrolled feed consent."""
import base64
from contextlib import contextmanager, nullcontext
import hashlib
import json
import os
import re
import time
from typing import Literal
from urllib.parse import urlsplit

import httpx
from pydantic import Field, StrictBool, field_validator

from .models import Contract, digest, identifier
from .store import Conflict
from .youtube_account import Accounts, GoogleError, UPLOAD, request, session_url

CHUNK = 8 * 1024 * 1024


class UploadDetails(Contract):
    channel_id: str = Field(min_length=1, max_length=128)
    title: str = Field(min_length=1, max_length=100)
    description: str = Field(default="", max_length=5000)
    visibility: Literal["private", "unlisted", "public"] = "private"
    made_for_kids: StrictBool

    @field_validator("title", "description")
    @classmethod
    def metadata(cls, value):
        if "<" in value or ">" in value or len(value.encode()) > 5000 or "\0" in value:
            raise ValueError("YouTube text cannot contain angle brackets/NUL or exceed 5000 UTF-8 bytes")
        return value


@contextmanager
def account_client(store):
    with httpx.Client(timeout=httpx.Timeout(90, connect=10), trust_env=False) as client:
        yield Accounts(store, client)


def check_show_destination(store, feed, channel_id):
    with store.connection() as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='show_destinations'").fetchone():
            return  # Pre-settings stores have no saved show destination.
    from .production import show_destination
    saved = show_destination(store, feed)
    if saved and saved["channel_id"] != channel_id:
        raise Conflict("The selected channel does not match this show's saved destination. Review Show settings.")


def _check_destination(store, artifact, channel_id):
    if artifact["snapshot"]["output_id"] in ("episode", "camera"):
        check_show_destination(store, store.get(artifact["job_id"])["episode"]["feed"], channel_id)


def _current_final(store, artifact_id):
    a = store.artifact(artifact_id)
    if a["sample"] or a["stale"]:
        raise ValueError("Only a current final render can be uploaded")
    if not re.fullmatch(r"[a-f0-9]{64}", a["hashes"].get("video.mp4", "")):
        raise ValueError("No recorded MP4 checksum; render again")
    return a


def _approved(store, artifact_id, daily):
    a = _current_final(store,artifact_id)
    if daily:
        if a["decision"] not in ("approved", "needs review") or a["snapshot"]["output_id"] != "episode":
            raise ValueError("Daily enrollment permits only a non-rejected full episode")
    elif a["decision"] != "approved":
        raise ValueError("Only an explicitly approved version can be uploaded")
    return a


def _row(store, transfer_id):
    with store.connection() as db:
        row = db.execute("SELECT * FROM youtube_transfers WHERE id=?", (transfer_id,)).fetchone()
    if row is None:
        raise ValueError("Unknown upload")
    return row


def receipt(row):
    return {key: row[key] for key in ("id", "status", "sent", "total", "video_id", "message")}


def verified_size(store, a):
    size = (store.verified_dir(a) / "video.mp4").stat().st_size
    duration = a["snapshot"]["end_us"] - a["snapshot"]["start_us"]
    if not 0 < size <= 256 * 1024**3 or duration > 12 * 3600_000_000:
        raise ValueError("YouTube requires a nonempty video at most 256 GB and 12 hours")
    return size


def _check_photo_credits(a, meta):
    from .photo_credits import credit_text
    credits = credit_text(a["snapshot"])
    if credits and credits not in meta.description:
        raise ValueError("Include this video's photo credits in its description before confirming the upload")


def _record(accounts, a, meta, grant, mode, consent, *, transaction=None, size=None):
    _check_photo_credits(a,meta)
    checksum = a["hashes"]["video.mp4"]
    if size is None:
        size = verified_size(accounts.store, a)
    spec = {"meta": meta.model_dump(), "artifact": a["id"], "key": a["key"], "hash": checksum,
            "review": digest(a["history"]), "mode": mode, "consent": consent}
    dedup = digest([meta.channel_id, checksum])
    daily_item = digest([meta.channel_id, a["job_id"]]) if mode in ("daily", "reviewed_batch") else None
    with nullcontext(transaction) if transaction is not None else accounts.store.connection() as db:
        if transaction is None:
            db.execute("BEGIN IMMEDIATE")
        # A local source switch and a new transfer reservation must serialize.
        if not db.execute("SELECT 1 FROM jobs WHERE id=? AND json_extract(data,'$.source_hash')=?",
                          (a["job_id"], a["snapshot"]["source_hash"])).fetchone():
            raise Conflict("Episode audio changed during confirmation. Review the current render before uploading.")
        if not db.execute("SELECT 1 FROM youtube_account WHERE generation=?", (grant["generation"],)).fetchone():
            raise Conflict("Connection changed; confirm this upload again")
        if daily_item and db.execute("SELECT 1 FROM youtube_transfers WHERE daily_item=? AND dedup<>?",
                                     (daily_item, dedup)).fetchone():
            raise Conflict("This episode already has a scheduled transfer for another version; check YouTube Studio")
        row = db.execute("SELECT * FROM youtube_transfers WHERE dedup=?", (dedup,)).fetchone()
        if row and row["status"] == "manual_only" and mode in ("manual", "reviewed_batch"):
            db.execute("DELETE FROM youtube_transfers WHERE id=?", (row["id"],))
            row = None
        if row:
            if not row["spec"] or row["status"] in ("check_studio", "starting"):
                raise Conflict("An earlier attempt has an unknown outcome. Check YouTube Studio; do not re-upload.")
            previous = json.loads(accounts.unprotect(row["spec"]))
            if row["status"] == "uploaded" and previous["meta"]["visibility"] == meta.visibility:
                return receipt(row)
            if previous == spec and grant["generation"] == row["generation"]:
                return receipt(row)
            editable = (previous["mode"] in ("manual", "reviewed_batch") and mode == "manual"
                        and grant["generation"] == row["generation"]
                        and not db.execute("SELECT 1 FROM tasks WHERE kind='youtube-upload' AND "
                                           "json_extract(input,'$.transfer_id')=? AND status IN ('queued','running')",
                                           (row["id"],)).fetchone())
            if editable and row["status"] == "ready" and not row["session"]:
                db.execute("DELETE FROM youtube_transfers WHERE id=?", (row["id"],))
            elif editable and row["status"] in ("paused", "transferring") and {
                    **previous, "review":spec["review"], "mode":mode, "consent":consent} == spec:
                # The human re-approved the identical version. Never replace metadata in a remote session.
                db.execute("UPDATE youtube_transfers SET spec=? WHERE id=?",
                           (accounts.protect(json.dumps(spec).encode()), row["id"]))
                return receipt(row)
            else:
                raise Conflict("These bytes already have an upload with different settings. Check YouTube Studio.")
        key = identifier()
        db.execute("INSERT INTO youtube_transfers(id,dedup,artifact_id,generation,spec,status,total,daily_item) "
                   "VALUES(?,?,?,?,?,'ready',?,?)", (key, dedup, a["id"], grant["generation"],
                                                     accounts.protect(json.dumps(spec).encode()), size, daily_item))
        return receipt(db.execute("SELECT * FROM youtube_transfers WHERE id=?", (key,)).fetchone())


def prepare(accounts, artifact_id, meta):
    grant = accounts.grant()
    if grant["channel"]["id"] != meta.channel_id:
        raise Conflict("Selected channel changed; review the destination again")
    a = _approved(accounts.store, artifact_id, False)
    _check_photo_credits(a,meta)
    _check_full_voices(accounts.store, a)
    _check_destination(accounts.store, a, meta.channel_id)
    _confirm_manual(accounts,a,meta,grant,verified_size(accounts.store,a))
    if _approved(accounts.store, artifact_id, False)["history"] != a["history"]:
        raise Conflict("Review changed during confirmation. Review this version again.")
    _check_destination(accounts.store, a, meta.channel_id)
    return _record(accounts, a, meta, grant, "manual", None)


def _confirm_manual(accounts, a, meta, grant, size, *, approving=False):
    action = "Approve this exact full video and upload" if approving else "Upload"
    accounts.confirm(f"{action} to YouTube as {meta.visibility.upper()}?\n\nChannel: {grant['channel']['title']} "
                     f"({meta.channel_id})\nVersion: {a['key'][:12]} | {size:,} bytes\n"
                     f"MP4 SHA-256: {a['hashes']['video.mp4']}\n"
                     f"Made for kids: {'Yes' if meta.made_for_kids else 'No'}\nTitle: {meta.title}\n"
                     f"Description: {meta.description or '(none)'}\n\nConfirm you have the rights and want "
                     "to send this video and these details to Google.")


def approve_private(accounts, artifact_id, meta, *, watched, expected_key):
    if not watched or meta.visibility != "private":
        raise ValueError("Watch this exact full video and explicitly confirm a private upload")
    store = accounts.store
    grant = accounts.grant()
    if grant["channel"]["id"] != meta.channel_id:
        raise Conflict("Selected channel changed; review the destination again")
    before = _current_final(store,artifact_id)
    if before["snapshot"]["output_id"] not in ("episode","camera"):
        raise ValueError("This action approves only an exact full episode or full camera edition")
    if before["key"] != expected_key:
        raise Conflict("The selected video version changed; review it again")
    _check_full_voices(store,before)
    _check_destination(store,before,meta.channel_id)
    _check_photo_credits(before,meta)
    _confirm_manual(accounts,before,meta,grant,verified_size(store,before),
                    approving=before["decision"]!="approved")
    size = verified_size(store,before)
    with store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        current = _current_final(store,artifact_id)
        if current["key"] != expected_key or current["history"] != before["history"]:
            raise Conflict("This version or its review changed; review it again")
        _check_full_voices(store,current)
        _check_destination(store,current,meta.channel_id)
        if current["decision"] != "approved":
            current = store.record_decision_in(db,current,"approved",
                "Reviewed and explicitly authorized for private upload")
        intent = _record(accounts,current,meta,grant,"manual",None,transaction=db,size=size)
        if intent["status"] != "uploaded":
            task = db.execute("SELECT id FROM tasks WHERE kind='youtube-upload' AND status IN ('queued','running') "
                              "AND json_extract(input,'$.transfer_id')=?",(intent["id"],)).fetchone()
            intent["task_id"] = task["id"] if task else store.enqueue_in(
                db,current["job_id"],"youtube-upload",{"transfer_id":intent["id"]})
        return intent


def existing(accounts, artifact):
    channel = accounts.grant()["channel"]["id"]
    with accounts.store.connection() as db:
        return db.execute("SELECT * FROM youtube_transfers WHERE dedup=?",
                          (digest([channel, artifact["hashes"].get("video.mp4")]),)).fetchone()


def reconcile(accounts, artifact_id):
    a = _approved(accounts.store, artifact_id, False)
    row = existing(accounts, a)
    if not row:
        raise ValueError("No previous transfer to reconcile")
    grant = accounts.grant()
    with _exclusive(accounts.store, row["id"]):
        if _row(accounts.store, row["id"])["status"] not in ("starting", "check_studio"):
            raise ValueError("Only an uncertain transfer can be reconciled")
        accounts.confirm(f"Did you check YouTube Studio and verify that no copy of this video exists?\n\n"
                         f"{grant['channel']['title']} ({grant['channel']['id']})\n"
                         f"{a['snapshot']['title']} | SHA-256: {a['hashes']['video.mp4']}\n\n"
                         "Yes permits a NEW manually confirmed transfer; it does not upload now. "
                         "Choose No if uncertain to avoid a duplicate.")
        with accounts.store.connection() as db:
            db.execute("UPDATE youtube_transfers SET status='manual_only', session=NULL, spec=NULL,"
                       "video_id=NULL,sent=0,message='No copy found; confirm a new manual upload.' WHERE id=?",
                       (row["id"],))


def daily_authorization(accounts, feed_url, channel_id, made_for_kids):
    grant = accounts.grant()
    if grant["channel"]["id"] != channel_id or type(made_for_kids) is not bool:
        raise ValueError("Confirm the connected channel and audience")
    if urlsplit(feed_url).scheme != "https" or not urlsplit(feed_url).hostname:
        raise ValueError("Choose a saved HTTPS feed")
    check_show_destination(accounts.store, feed_url, channel_id)
    accounts.confirm(f"Enable automatic PRIVATE uploads of NEW full episodes?\n\nFeed: {feed_url}\n"
                     f"Channel: {grant['channel']['title']} ({channel_id})\nMade for kids: "
                     f"{'Yes' if made_for_kids else 'No'}\nUse the episode title and no description. "
                     "You confirm you have the rights. No public posting; review in YouTube Studio. "
                     "Disable this feed to stop future transfers.")
    value = {"type": "rss2vid-daily-v1", "feed": feed_url, "channel": channel_id,
             "generation": grant["generation"], "kids": made_for_kids, "nonce": identifier()}
    check_show_destination(accounts.store, feed_url, channel_id)
    return base64.urlsafe_b64encode(accounts.protect(json.dumps(value).encode())).decode()


def authorize_daily(store, feed_url: str, channel_id: str, made_for_kids: bool) -> str:
    with account_client(store) as accounts:
        return daily_authorization(accounts, feed_url, channel_id, made_for_kids)


def daily(accounts, artifact_id, authorization, still_enabled, progress):
    if not still_enabled():
        raise ValueError("Daily enrollment no longer active for this episode")
    try:
        proof = json.loads(accounts.unprotect(base64.b64decode(authorization, altchars=b"-_", validate=True)))
    except (ValueError, UnicodeError, TypeError):
        raise ValueError("Invalid daily enrollment; enable this feed again") from None
    grant = accounts.grant()
    a = _approved(accounts.store, artifact_id, True)
    _check_full_voices(accounts.store, a)
    feed = accounts.store.get(a["job_id"])["episode"]["feed"]
    if (proof.get("type") != "rss2vid-daily-v1" or proof.get("feed") != feed
            or proof.get("channel") != grant["channel"]["id"] or proof.get("generation") != grant["generation"]):
        raise ValueError("Daily authorization is for a different feed or channel; re-enroll explicitly")
    check_show_destination(accounts.store, feed, grant["channel"]["id"])
    title = a["snapshot"]["title"].replace("<", "").replace(">", "").strip()[:100]
    from .photo_credits import credit_text
    meta = UploadDetails(channel_id=proof["channel"], made_for_kids=proof["kids"], title=title,
                         description=credit_text(a["snapshot"]))
    intent = _record(accounts, a, meta, grant, "daily", proof["nonce"])
    return transfer(accounts, intent["id"], progress, daily_enabled=still_enabled)


def upload_daily(store, artifact_id: str, authorization: str, still_enabled, progress) -> dict:
    with account_client(store) as accounts:
        return daily(accounts, artifact_id, authorization, still_enabled, progress)


def _check_full_voices(store, a, *, require_ready=False):
    if a["snapshot"]["output_id"] in ("episode", "camera"):
        from .readiness import speaker_readiness
        state = speaker_readiness(store.get(a["job_id"]))
        if state["unresolved"] or require_ready and not state["ready"]:
            raise Conflict("; ".join(state["reasons"]) or "Resolve this episode's speakers before upload")


def _update(store, key, generation, **changes):
    with store.connection() as db:
        params = (*changes.values(), key, generation)
        if not db.execute(f"UPDATE youtube_transfers SET {','.join(k+'=?' for k in changes)} WHERE id=? "
                          "AND EXISTS(SELECT 1 FROM youtube_account WHERE generation=?)", params).rowcount:
            raise ValueError("Channel disconnected; check YouTube Studio before retrying")


@contextmanager
def _exclusive(store, key):
    path = store.root / "youtube-locks"
    path.mkdir(exist_ok=True)
    with (path / (key + ".lock")).open("a+b") as lock:
        if os.name == "nt":
            import msvcrt
            lock.seek(0)
            try:
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError:
                raise Conflict("Upload already running") from None
        else:
            import fcntl
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise Conflict("Upload already running") from None
        yield


def transfer(accounts, key, progress, *, daily_enabled=None):
    store = accounts.store
    if not re.fullmatch(r"[a-f0-9]{32}", key):
        raise ValueError("Invalid upload ID")
    with _exclusive(store, key):
        row = _row(store, key)
        if row["status"] == "uploaded":
            return receipt(row)
        if row["status"] in ("starting", "check_studio"):
            raise Conflict("Previous upload outcome is unknown. Check YouTube Studio; not starting another insert.")
        if row["status"] == "manual_only":
            raise Conflict("This transfer no longer has consent. Review and confirm a new upload.")
        generation = row["generation"]
        spec = json.loads(accounts.unprotect(row["spec"]))
        meta = UploadDetails(**spec["meta"])
        scheduled = spec["mode"] == "daily"
        reviewed_batch = spec["mode"] == "reviewed_batch"
        if scheduled != (daily_enabled is not None) or ((scheduled or reviewed_batch) and meta.visibility != "private"):
            raise ValueError("Transfer consent does not match this operation")

        def guard():
            if daily_enabled is not None and not daily_enabled():
                raise ValueError("Daily enrollment was disabled")
            grant = accounts.grant()
            if grant["generation"] != generation or grant["channel"]["id"] != meta.channel_id:
                raise ValueError("YouTube channel changed")
            a = _approved(store, spec["artifact"], scheduled)
            _check_destination(store, a, meta.channel_id)
            if reviewed_batch and a["snapshot"]["output_id"] != "episode":
                raise ValueError("Reviewed batch consent permits only full episodes")
            _check_full_voices(store, a, require_ready=reviewed_batch)
            if (a["key"] != spec["key"] or a["hashes"]["video.mp4"] != spec["hash"]
                    or digest(a["history"]) != spec["review"]):
                raise ValueError("Review or render changed; upload stopped")
            return a

        try:
            artifact = guard()
        except ValueError:
            if reviewed_batch and row["status"] == "ready" and not row["session"]:
                # No remote session exists. Release the local reservation, never reuse the old approval.
                with store.connection() as db:
                    db.execute("UPDATE youtube_transfers SET status='manual_only',spec=NULL,daily_item=NULL,"
                               "message='Selection changed before upload; confirm a new private batch' "
                               "WHERE id=? AND status='ready' AND session IS NULL", (key,))
            raise
        source = store.verified_dir(artifact) / "video.mp4"
        total = row["total"]
        set_values = lambda **kwargs: _update(store, key, generation, **kwargs)
        # Pin the bytes of each chunk cheaply, without assuming that reopening a path gives immutable bytes.
        with source.open("rb") as stream:
            whole, blocks = hashlib.sha256(), []
            while block := stream.read(CHUNK):
                whole.update(block)
                blocks.append(hashlib.sha256(block).digest())
            if whole.hexdigest() != spec["hash"] or stream.tell() != total:
                raise ValueError("Movie changed before upload")
            token = accounts.access(generation)
            issued = time.monotonic()
            headers = {"Authorization": "Bearer " + token}
            uri = accounts.unprotect(row["session"]).decode() if row["session"] else None
            probe = uri is not None
            try:
                if not uri:
                    guard()
                    set_values(status="starting", message="Opening Google upload session")
                    body = {"snippet": {"title": meta.title, "description": meta.description, "categoryId": "22"},
                            "status": {"privacyStatus": meta.visibility, "selfDeclaredMadeForKids": meta.made_for_kids}}
                    try:
                        res = request(accounts.client, "POST", UPLOAD,
                                      params={"uploadType": "resumable", "part": "snippet,status", "notifySubscribers": "false"},
                                      headers={**headers, "X-Upload-Content-Length": str(total),
                                               "X-Upload-Content-Type": "video/mp4"}, json=body)
                    except GoogleError as err:
                        if 400 <= err.status < 500:
                            set_values(status="ready", message=str(err))
                        raise
                    uri = session_url(res.headers.get("location"))
                    set_values(session=accounts.protect(uri.encode()), status="transferring")
                uri = session_url(uri)
                offset = 0
                while True:
                    guard()
                    if time.monotonic() - issued > 45 * 60:
                        headers["Authorization"] = "Bearer " + accounts.access(generation)
                        issued = time.monotonic()
                    if probe:
                        payload, span = b"", f"bytes */{total}"
                    else:
                        index, skip = divmod(offset, CHUNK)
                        stream.seek(index * CHUNK)
                        block = stream.read(CHUNK)
                        if hashlib.sha256(block).digest() != blocks[index]:
                            raise ValueError("Movie bytes changed during transfer; stopped")
                        payload = block[skip:]
                        span = f"bytes {offset}-{offset + len(payload) - 1}/{total}"
                    res = request(accounts.client, "PUT", uri, headers={**headers, "Content-Range": span,
                                  "Content-Type": "video/mp4", "Content-Length": str(len(payload))},
                                  content=payload, allowed=(200, 201, 308))
                    if res.status_code != 308:
                        try:
                            data = res.json()
                            video_id = data["id"]
                            valid = (isinstance(video_id, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,128}", video_id)
                                     and data["snippet"]["channelId"] == meta.channel_id
                                     and data["status"]["privacyStatus"] == meta.visibility)
                        except (KeyError, ValueError, TypeError):
                            valid = False
                        if not valid:
                            set_values(status="check_studio", message="Unexpected Google receipt. Check YouTube Studio.")
                            raise ValueError("Google receipt did not confirm the requested channel and visibility")
                        if data["status"].get("uploadStatus") in ("rejected", "failed", "deleted"):
                            message = "YouTube reported this video as rejected, failed or deleted. Check YouTube Studio."
                            set_values(status="check_studio", video_id=video_id, session=None, message=message)
                            raise ValueError(message)
                        set_values(status="uploaded", sent=total, video_id=video_id, session=None,
                                   message="YouTube accepted the video; check processing in YouTube Studio.")
                        return receipt(_row(store, key))
                    acknowledged = res.headers.get("Range", "")
                    match = re.fullmatch(r"bytes=0-(\d+)", acknowledged)
                    end = int(match[1]) + 1 if match else 0
                    if (acknowledged and not match or end >= total or not probe and not offset < end <= offset + len(payload)):
                        raise ValueError("Invalid or stalled Google upload range; resume this transfer later")
                    offset, probe = end, False
                    set_values(status="transferring", sent=offset, message="Uploading")
                    progress(offset / total, "Uploading to YouTube")
                    delay = res.headers.get("Retry-After")
                    if delay:
                        if not delay.isdecimal() or len(delay) > 2 or int(delay) > 30:
                            raise GoogleError("Google requested a longer pause; resume this upload later")
                        time.sleep(int(delay))
            except GoogleError as err:
                if uri and err.status in (404, 410):
                    set_values(status="check_studio", message="Upload session expired. Check YouTube Studio.")
                    raise ValueError("Upload session expired. Check YouTube Studio; not starting another insert.") from err
                if uri:
                    set_values(status="paused", message=str(err))
                raise


def run_manual(store, transfer_id, progress):
    with account_client(store) as accounts:
        return transfer(accounts, transfer_id, progress)
