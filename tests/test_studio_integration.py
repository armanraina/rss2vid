"""Exercise the real queue/pipeline/upload adapters with isolated local and HTTP fixtures."""
import json
import time
from contextlib import nullcontext
from types import SimpleNamespace

import httpx

from rss2vid_local import batch, workflow, youtube
from rss2vid_local.batch import Batch
from rss2vid_local.models import Brand, Cue, Speaker, SpeakerTurn, Visual, digest, file_hash
from rss2vid_local.profiles import confirm_rights, remember_branding
from rss2vid_local.store import Store
from rss2vid_local.worker import run_task
from rss2vid_local.youtube_account import Accounts


def test_real_adapters_keep_manual_batch_and_scheduled_private_consent_separate(tmp_path, monkeypatch):
    store = Store(tmp_path)
    queue = Batch(store)
    feed = "https://example.org/integration/feed"
    now = [time.time()]
    def episode(guid, published):
        url = f"https://example.org/{guid}.mp3"
        return {"feed": feed, "guid": guid, "url": url, "title": guid, "published_at": published,
                "enclosures": [{"url": url, "type": "audio/mpeg"}]}
    entries = [episode("baseline", now[0]-100)]
    saved = store.create(episode("profile-only", now[0]-100))
    saved.update(brand=Brand(show="Remembered podcast").model_dump(),
                 visual=Visual(preset="studio_ring").model_dump())
    remember_branding(store, saved)
    confirm_rights(store, feed)
    (tmp_path / "model.json").write_text("{}")
    (tmp_path / "speaker-model.json").write_text("{}")
    confirmations, calls = [], []
    accounts = Accounts(store, None, confirm=confirmations.append, protect=lambda b: b[::-1], unprotect=lambda b: b[::-1])
    grant = {"generation": "fixture-generation", "channel": {"id": "fixture-channel", "title": "Fixture channel"},
             "refresh_token": "fixture-only", "client_id": "fixture-only"}
    with store.connection() as db:
        db.execute("INSERT INTO youtube_account(slot,generation,secret) VALUES(1,?,?)",
                   (grant["generation"], accounts.protect(json.dumps(grant).encode())))
    accounts.access = lambda generation: "fixture-token"
    monkeypatch.setattr(youtube, "account_client", lambda store: nullcontext(accounts))
    monkeypatch.setattr(batch, "load_feed", lambda feed, root: {"episodes": list(entries)})
    monkeypatch.setattr(batch, "time", SimpleNamespace(time=lambda: now[0]))

    def download(store, job, progress):
        source = store.job_dir(job["id"]) / "synthetic.audio"
        source.write_bytes(b"fixture original")
        job.update(source=source.name, source_hash=file_hash(source), duration_us=8_000_000)
        store.save_pipeline(job)
    def transcribe(store, job, progress):
        end = 7_000_000 if job["title"] == "new-daily" else 3_000_000
        job.update(cues=[Cue(start_us=1_000_000, end_us=end, text="Synthetic fixture.").model_dump()],
                   asr={"raw": "fixture"})
        store.save_pipeline(job)
    def diarize(store, job, progress):
        job["speakers"] = [Speaker(id="b"*32, label="Speaker 1").model_dump()]
        job["speaker_turns"] = [SpeakerTurn(id="c"*32,speaker_id="b"*32,start_us=1_000_000,
                                             end_us=job["cues"][0]["end_us"]).model_dump()]
        store.save_pipeline(job)
    def render(store, job, snap, progress):
        assert job["brand"]["show"] == "Remembered podcast" and not job["speakers"][0]["portrait"]
        directory = store.job_dir(job["id"]) / "outputs" / digest(snap)
        directory.mkdir(parents=True, exist_ok=True)
        movie = directory / "video.mp4"
        movie.write_bytes(b"mock encoded bytes " + digest(snap).encode())
        return store.add_artifact(job["id"], snap, directory, {"video.mp4": file_hash(movie)})
    for name, function in (("download_source", download), ("transcribe", transcribe), ("diarize", diarize), ("render", render)):
        monkeypatch.setattr(workflow, name, function)
    def google(request):
        calls.append(request.method)
        if request.method == "POST":
            assert json.loads(request.content)["status"]["privacyStatus"] == "private"
            return httpx.Response(200, headers={"Location": youtube.UPLOAD+"?upload_id=fixture"})
        return httpx.Response(201, json={"id": f"fixture-{len(calls)}", "snippet": {"channelId": "fixture-channel"},
                                         "status": {"privacyStatus": "private"}})
    def drain():
        for _ in range(30):
            task = store.claim()
            if task:
                run_task(store.root, task["id"])
            elif not queue.advance():
                return
        raise AssertionError("Fixture queue did not drain")
    with httpx.Client(transport=httpx.MockTransport(google)) as accounts.client:
        queue.enable(feed, "fixture-channel", False, True, True, "en")
        now[0] += 10
        entries = [episode("new-daily", now[0]-1)]
        assert queue.scan()[0]["queued"] == 1
        drain()
        held, = queue.state()["items"]
        assert held["status"] == "held" and calls == [], held["message"]
        job = store.get(held["job_id"])
        store.edit(job["id"],job["revision"],{"speakers":[{**job["speakers"][0], "not_main":True}]})
        queue.release(held["id"])
        drain()
        completed = next(item for item in queue.state()["items"] if item["origin"] == "daily")
        assert completed["status"] == "complete" and completed["transfer_status"] == "uploaded"
        daily = store.artifact(completed["artifact_id"])
        assert daily["decision"] == "needs review" and daily["history"] == []
        assert calls == ["POST", "PUT"]
        queued = queue.queue_manual([episode("manual-one", now[0]), episode("manual-two", now[0])], True, "en")
        drain()
        assert calls == ["POST", "PUT"]
        manual = store.artifacts(queued["items"][0]["job_id"])[0]
        assert manual["decision"] == "needs review"
        store.decide(manual["id"], "approved", "Isolated fixture human-review event")
        intent = youtube.prepare(accounts, manual["id"], youtube.UploadDetails(
            channel_id="fixture-channel", title="Reviewed fixture", made_for_kids=False))
        store.enqueue(manual["job_id"], "youtube-upload", {"transfer_id": intent["id"]})
        drain()
        assert calls == ["POST", "PUT", "POST", "PUT"] and len(confirmations) == 2
