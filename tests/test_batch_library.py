import json
import sys
from contextlib import contextmanager
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

from rss2vid_local import bulk_upload, catalog, youtube
from rss2vid_local.api import create_app
from rss2vid_local.audio import SHOW_FEED
from rss2vid_local.batch import Batch, library_state
from rss2vid_local.models import Speaker, SpeakerTurn, file_hash
from rss2vid_local.pipeline import snapshot
from rss2vid_local.store import Conflict, Store
from rss2vid_local.worker import run_task
from rss2vid_local.youtube_account import Accounts

FEED = "https://example.test/episodes"


@pytest.fixture
def library(tmp_path):
    store = Store(tmp_path)
    batch = Batch(store)
    accounts = Accounts(store, None, confirm=lambda _: None, protect=lambda b: b[::-1], unprotect=lambda b: b[::-1])
    grant = {"generation":"fixture-grant", "channel":{"id":"fixture-channel","title":"Fixture Channel"}}
    with store.connection() as db:
        db.execute("INSERT INTO youtube_account(slot,generation,secret) VALUES(1,?,?)",
                   (grant["generation"], accounts.protect(json.dumps(grant).encode())))
    accounts.access = lambda _: "fixture-access"
    return store, batch, accounts


def episode(guid, feed=FEED):
    return {"feed":feed, "guid":guid, "title":guid, "url":f"https://example.test/{guid}.mp3"}


def artifact(store, job, approved=True, *, output="episode"):
    snap = snapshot(store.get(job["id"]), output, False)
    directory = store.job_dir(job["id"]) / "outputs" / (output + str(job["revision"]))
    directory.mkdir(parents=True)
    movie = directory / "video.mp4"
    movie.write_bytes((job["id"]+job["title"]+output).encode("ascii"))
    value = store.add_artifact(job["id"], snap, directory, {"video.mp4":file_hash(movie)})
    if approved:
        store.decide(value["id"], "approved", "Reviewed this fixture")
    return value


def ready(store, name, *, approved=True):
    job = store.create(episode(name))
    job.update(source_hash="fixture", source="fixture.audio", duration_us=90_000_000,
               diarization={"profile":"fixture"})
    store.save_pipeline(job)
    return job, artifact(store, job, approved=approved)


def guest(store, job, *, excluded=False):
    voice = Speaker(id="a"*32, label="Speaker 1", not_main=excluded).model_dump()
    job.update(speakers=[voice], speaker_turns=[SpeakerTurn(id="b"*32, start_us=0, end_us=80_000_000,
                                                            speaker_id=voice["id"]).model_dump()])
    store.save_pipeline(job)


def test_library_hold_uses_current_voice_count_not_stale_per_speaker_explanations(library):
    store,batch,_ = library
    item, = batch.queue_manual([episode("short-hold")],True,"en")["items"]
    job = store.get(item["job_id"])
    job.update(duration_us=90_000_000)
    store.save_pipeline(job)
    guest(store,job)
    with store.connection() as db:
        db.execute("UPDATE batch_items SET status='held',message=? WHERE id=?",
                   ("Speaker 1: Confirm this voice's person and photo; Speaker 2: old blocker",item["id"]))
    assert library_state(store,FEED)["items"][0]["message"] == "1 voice to confirm"
    from rss2vid_local.batch_library import project
    with store.connection() as db:
        compact, = project(store,db,FEED,summary=True).values()
    assert compact["message"] == "1 voice to confirm"


def test_durable_hold_releases_only_resolved_episode_and_never_approves(library, monkeypatch):
    from rss2vid_local import batch as engine
    from rss2vid_local.readiness import SpeakerHold, speaker_readiness
    store, batch, _ = library
    selected = batch.queue_manual([episode("guest"),episode("other")], True, "en")["items"]
    jobs = [store.get(i["job_id"]) for i in selected]
    for j in jobs:
        j.update(source_hash="fixture", duration_us=90_000_000, diarization={"profile":"fixture"})
        store.save_pipeline(j)
    guest(store, jobs[0])

    def prepare(st, job_id, progress):
        j = st.get(job_id)
        state = speaker_readiness(j)
        if not state["ready"]:
            raise SpeakerHold(state)
        return artifact(st, j, approved=False)
    monkeypatch.setattr(engine, "prepare", prepare)
    for _ in jobs:
        assert batch.advance()
        run_task(store.root, store.claim()["id"])
    restored = Batch(Store(store.root))
    assert not restored.advance()
    projected = library_state(store, FEED)
    assert projected["counts"]["held"] == projected["counts"]["review"] == 1
    held, = library_state(store, FEED, "held")["items"]
    assert held["job_id"] == jobs[0]["id"] and held["item_id"] == selected[0]["id"]
    with pytest.raises(Conflict):
        restored.release(held["item_id"])
    guest(store, jobs[0], excluded=True)
    assert library_state(store, FEED)["counts"]["held"] == 0
    with store.connection() as db:
        assert db.execute("SELECT status FROM batch_items WHERE id=?", (held["item_id"],)).fetchone()[0]=="held"
    assert not restored.advance()
    assert restored.release(held["item_id"]) == {"status":"queued"}
    assert restored.advance()
    run_task(store.root, store.claim()["id"])
    assert not restored.advance()
    assert library_state(store, FEED)["counts"]["review"] == 2
    assert all(store.artifacts(j["id"])[0]["decision"] == "needs review" for j in jobs)
    with store.connection() as db:
        assert db.execute("SELECT COUNT(*) FROM youtube_transfers").fetchone()[0] == 0


def test_library_and_queue_dedup_catalog_guid_enclosure_and_show_alias(library):
    store, batch, _ = library
    old_feed = SHOW_FEED.replace("www.", "")+"/"
    ep = episode("release", old_feed)
    ep["guid"] = ""
    catalog.remember(store, old_feed, {"episodes":[ep]})
    one = batch.queue_manual([ep], True, "en")["items"][0]
    enriched = {**ep, "feed":SHOW_FEED, "guid":"publisher-guid"}
    catalog.remember(store, SHOW_FEED, {"episodes":[enriched]})
    two = batch.queue_manual([enriched], True, "en")["items"][0]
    assert one["id"] == two["id"] and one["job_id"] == two["job_id"]
    with store.connection() as db:
        key = db.execute("SELECT identity FROM episode_catalog").fetchone()[0]
    result = library_state(store, SHOW_FEED)
    assert result["counts"]["preparing"] == 1 and len(result["items"]) == 1
    assert result["items"][0]["identity"] == key
    changed = {**enriched, "guid":"different", "title":"different episode reusing an enclosure"}
    catalog.remember(store, SHOW_FEED, {"episodes":[enriched,changed]})
    assert store.create(changed)["id"] != one["job_id"]


def test_private_batch_pins_versions_excludes_other_states_and_never_includes_releases(library):
    store, batch, accounts = library
    good, a = ready(store,"good")
    unreviewed, _ = ready(store,"unreviewed", approved=False)
    stale, _ = ready(store,"stale")
    store.edit(stale["id"],0,{"title":"Changed title"})
    held, _ = ready(store,"held")
    guest(store,held)
    uploading, _ = ready(store,"busy")
    store.enqueue(uploading["id"],"download",{})
    broken, b = ready(store,"corrupt")
    (store.verified_dir(b) / "video.mp4").write_bytes(b"bad")
    clip = store.create(episode("clip only"))
    clip.update(duration_us=90_000_000, source_hash="fixture", clips=[
        {"id":"a"*32,"title":"Reel","start_us":0,"end_us":16_000_000,"selected":True,"rejected":False}])
    store.save_pipeline(clip)
    artifact(store,clip,output="a"*32)
    jobs = [j["id"] for j in (good, held, unreviewed, stale, uploading, broken, clip)]
    plan = bulk_upload.preview(accounts,jobs, "fixture-channel",False)
    assert plan["count"] == 1 and [r["artifact_id"] for r in plan["eligible"]] == [a["id"]]
    assert len(plan["excluded"]) == 6 and plan["channel"]["title"] == "Fixture Channel"
    notices = []
    accounts.confirm = notices.append
    result = bulk_upload.confirm(accounts, jobs,"fixture-channel",False,plan["selection_key"])
    assert result["count"] == 1 and "exactly 1" in notices[0] and "fixture-channel" in notices[0]
    # Resolving an excluded episode after confirmation must never enlarge the saved task set.
    guest(store,held,excluded=True)
    store.recover()
    task = store.claim(batch_only=True)
    assert task["id"] == result["task_ids"][0] and task["job_id"] == good["id"]
    assert store.claim(batch_only=True) is None
    assert store.artifacts(unreviewed["id"])[0]["decision"] == "needs review"
    transfer_id = json.loads(task["input"])["transfer_id"]
    sent = []
    def transport(req):
        sent.append(req.method)
        if req.method == "POST":
            assert json.loads(req.content)["status"] == {"privacyStatus":"private","selfDeclaredMadeForKids":False}
            return httpx.Response(200,headers={"Location":youtube.UPLOAD+"?upload_id=test"})
        return httpx.Response(201,json={"id":"mockremote","snippet":{"channelId":"fixture-channel"},
                                         "status":{"privacyStatus":"private"}})
    with httpx.Client(transport=httpx.MockTransport(transport)) as accounts.client:
        assert youtube.transfer(accounts,transfer_id,lambda *_:None)["status"] == "uploaded"
    store.finish(task["id"],"succeeded")
    assert sent == ["POST","PUT"]
    after = bulk_upload.preview(accounts,[good["id"]],"fixture-channel",False)
    assert after["count"] == 0 and "accepted" in after["excluded"][0]["reason"]
    assert library_state(store,FEED,"uploaded")["items"][0]["transfer_id"] == transfer_id


def test_reconfirmation_after_review_change_is_atomic_and_scope_is_fixed(library):
    store, _, accounts = library
    first, a = ready(store,"first")
    second, b = ready(store,"second")
    ids = [first["id"],second["id"]]
    plan = bulk_upload.preview(accounts,ids,"fixture-channel",True)
    assert plan["count"] == 2
    with pytest.raises(Conflict):
        bulk_upload.confirm(accounts,ids,"other",True,plan["selection_key"])
    with pytest.raises(Conflict):
        bulk_upload.confirm(accounts,ids,"fixture-channel",False,plan["selection_key"])
    accounts.confirm = lambda _: store.decide(b["id"],"rejected","new decision while dialog open")
    with pytest.raises(Conflict,match="Nothing was queued"):
        bulk_upload.confirm(accounts,ids,"fixture-channel",True,plan["selection_key"])
    with store.connection() as db:
        assert db.execute("SELECT COUNT(*) FROM youtube_transfers").fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM tasks").fetchone()[0] == 0
    assert store.artifact(a["id"])["decision"] == "approved"


def test_returning_guest_holds_queued_private_transfer_without_contacting_google(library):
    store, _, accounts = library
    j, _ = ready(store,"episode")
    ids = [j["id"]]
    plan = bulk_upload.preview(accounts,ids,"fixture-channel",False)
    bulk_upload.confirm(accounts,ids,"fixture-channel",False,plan["selection_key"])
    guest(store,j)
    accounts.access = lambda *_: pytest.fail("unresolved guest must block transfer before requesting a token")
    intent = json.loads(store.claim()["input"])["transfer_id"]
    with pytest.raises(Conflict):
        youtube.transfer(accounts,intent,lambda *_:None)
    with store.connection() as db:
        assert db.execute("SELECT status,spec FROM youtube_transfers WHERE id=?",(intent,)).fetchone()["status"] == "manual_only"


def test_saved_show_destination_enforced_at_confirmation_and_before_dispatch(library, monkeypatch):
    store, _, accounts = library
    j, a = ready(store,"episode")
    saved = {"channel_id":"other","revision":1}
    with store.connection() as db:
        db.execute("CREATE TABLE IF NOT EXISTS show_destinations(feed TEXT PRIMARY KEY)")
    monkeypatch.setattr("rss2vid_local.production.show_destination",lambda st,feed:saved if feed==FEED else None)
    ids = [j["id"]]
    with pytest.raises(Conflict,match="saved destination"):
        youtube.daily_authorization(accounts,FEED,"fixture-channel",False)
    meta = youtube.UploadDetails(channel_id="fixture-channel",title="Fixture",made_for_kids=False)
    with pytest.raises(Conflict,match="saved destination"):
        youtube.prepare(accounts,a["id"],meta)
    assert bulk_upload.preview(accounts,ids,"fixture-channel",False)["count"] == 0
    saved["channel_id"] = "fixture-channel"
    plan = bulk_upload.preview(accounts,ids,"fixture-channel",False)
    accounts.confirm = lambda _: saved.update(channel_id="other")
    with pytest.raises(Conflict,match="Nothing was queued"):
        bulk_upload.confirm(accounts,ids,"fixture-channel",False,plan["selection_key"])
    saved["channel_id"] = "fixture-channel"
    accounts.confirm = lambda _: None
    bulk_upload.confirm(accounts,ids,"fixture-channel",False,plan["selection_key"])
    saved["channel_id"] = "other"
    transfer_id = json.loads(store.claim()["input"])["transfer_id"]
    accounts.access = lambda *_: pytest.fail("No token may be requested after a destination switch")
    with pytest.raises(Conflict,match="saved destination"):
        youtube.transfer(accounts,transfer_id,lambda *_:None)


def test_bulk_routes_reject_unsolicited_writes_and_visibility(library,monkeypatch):
    store, _, accounts = library
    j, _ = ready(store,"episode")
    app = create_app(store.root,start_worker=False)
    @contextmanager
    def local(st):
        yield accounts
    monkeypatch.setattr(youtube,"account_client",local)
    origin = "http://127.0.0.1:8765"
    with TestClient(app,base_url=origin) as client:
        payload = {"job_ids":[j["id"]],"channel_id":"fixture-channel","made_for_kids":False}
        assert client.post("/api/batch/private/confirm",json=payload).status_code == 403
        client.headers.update({"Origin":origin})
        path = "/api/batch/private/preview"
        assert client.post(path,json={**payload,"visibility":"public"}).status_code == 422
        plan = client.post(path,json=payload).json()
        assert plan["count"] == 1
        assert client.post("/api/batch/private/confirm",json={**payload,"selection_key":plan["selection_key"]}).json()["count"] == 1
        assert client.get("/api/batch/library",params={"feed":FEED,"status":"uploading"}).json()["counts"]["uploading"] == 1
