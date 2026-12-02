import json
from contextlib import contextmanager

import pytest
from fastapi.testclient import TestClient

from rss2vid_local import youtube_routes
from rss2vid_local.api import create_app
from rss2vid_local.store import Conflict, Store
from test_youtube_transfer import fixture

ORIGIN = "http://127.0.0.1:8765"


@pytest.fixture
def review_client(fixture, monkeypatch):
    store,accounts,artifact,movie = fixture
    @contextmanager
    def account_context(_):
        yield accounts
    monkeypatch.setattr(youtube_routes,"account_client",account_context)
    app = create_app(store.root,start_worker=False)
    with TestClient(app,base_url=ORIGIN,headers={"Origin":ORIGIN}) as client:
        yield client,store,accounts,artifact,movie


def details(artifact):
    return {"channel_id":"a","title":"Reviewed episode","description":"Reviewed details",
            "visibility":"private","made_for_kids":False,"watched":True,"expected_key":artifact["key"]}


def assert_unapproved(store, artifact):
    assert store.artifact(artifact["id"])["decision"] == "needs review"
    assert store.tasks(artifact["job_id"]) == []
    with store.connection() as db:
        assert db.execute("SELECT COUNT(*) FROM youtube_transfers").fetchone()[0] == 0


@pytest.mark.parametrize("change,status", [
    ({"watched":False},400),({"watched":1},422),
    ({"visibility":"public"},422),({"visibility":"unlisted"},422),
    ({"expected_key":"f"*64},409),({"channel_id":"wrong"},409),
])
def test_combined_action_requires_exact_watch_key_and_private_channel(review_client, change, status):
    client,store,accounts,artifact,_ = review_client
    confirms = []
    accounts.confirm = confirms.append
    response = client.post(f"/api/youtube/artifacts/{artifact['id']}/approve-private",
                           json={**details(artifact),**change})
    assert response.status_code == status,response.text
    assert confirms == []
    assert_unapproved(store,artifact)


def test_native_cancellation_leaves_neither_approval_nor_transfer(review_client):
    client,store,accounts,artifact,_ = review_client
    def cancel(_):
        raise ValueError("Windows confirmation declined; no action taken")
    accounts.confirm = cancel
    response = client.post(f"/api/youtube/artifacts/{artifact['id']}/approve-private",json=details(artifact))
    assert response.status_code == 400 and "declined" in response.text
    assert_unapproved(store,artifact)


@pytest.mark.parametrize("change", ["edit","reject"])
def test_concurrent_human_change_during_confirmation_is_never_overwritten(review_client, change):
    client,store,accounts,artifact,_ = review_client
    def concurrent(_):
        if change == "reject":
            store.decide(artifact["id"],"rejected","Human rejected in another tab")
        else:
            job = store.get(artifact["job_id"])
            store.edit(job["id"],job["revision"],{"title":"Another human edit"})
    accounts.confirm = concurrent
    response = client.post(f"/api/youtube/artifacts/{artifact['id']}/approve-private",json=details(artifact))
    assert response.status_code in (400,409),response.text
    assert store.artifact(artifact["id"])["decision"] == ("rejected" if change=="reject" else "needs review")
    assert not store.tasks(artifact["job_id"])
    with store.connection() as db:
        assert db.execute("SELECT COUNT(*) FROM youtube_transfers").fetchone()[0] == 0


def test_failed_task_enqueue_rolls_back_approval_and_transfer(review_client, monkeypatch):
    client,store,_,artifact,_ = review_client
    def fail(*args, **kwargs):
        raise Conflict("Episode work changed; review again")
    monkeypatch.setattr(Store,"enqueue_in",fail)
    response = client.post(f"/api/youtube/artifacts/{artifact['id']}/approve-private",json=details(artifact))
    assert response.status_code == 409,response.text
    assert_unapproved(store,artifact)


@pytest.mark.parametrize("change", ["grant","destination","bytes"])
def test_confirmation_rechecks_connection_destination_and_exact_bytes(review_client, change):
    client,store,accounts,artifact,movie = review_client
    def concurrent(_):
        if change == "grant":
            with store.connection() as db:
                db.execute("UPDATE youtube_account SET generation='g2'")
        elif change == "destination":
            from rss2vid_local.production import save_destination
            save_destination(store,store.get(artifact["job_id"])["episode"]["feed"],0,"another","Another channel")
        else:
            movie.write_bytes(b"Changed after the human confirmation")
    accounts.confirm = concurrent
    response = client.post(f"/api/youtube/artifacts/{artifact['id']}/approve-private",json=details(artifact))
    assert response.status_code in (400,409),response.text
    assert_unapproved(store,artifact)


def test_one_manual_action_approves_and_queues_exact_private_bytes_once(review_client):
    client,store,accounts,artifact,movie = review_client
    confirms = []
    accounts.confirm = confirms.append
    endpoint = f"/api/youtube/artifacts/{artifact['id']}/approve-private"
    first = client.post(endpoint,json=details(artifact))
    assert first.status_code == 200,first.text
    approved = store.artifact(artifact["id"])
    assert approved["decision"] == "approved" and len(approved["history"]) == 1
    tasks = store.tasks(artifact["job_id"])
    assert len(tasks) == 1 and tasks[0]["status"] == "queued" and tasks[0]["kind"] == "youtube-upload"
    assert "PRIVATE" in confirms[0] and artifact["hashes"]["video.mp4"] in confirms[0]
    with store.connection() as db:
        row = db.execute("SELECT * FROM youtube_transfers").fetchone()
        spec = json.loads(accounts.unprotect(row["spec"]))
    assert spec["artifact"] == artifact["id"] and spec["key"] == artifact["key"]
    assert spec["meta"]["visibility"] == "private" and spec["mode"] == "manual"
    assert movie.read_bytes() == b"fixture video"
    again = client.post(endpoint,json=details(artifact))
    assert again.status_code == 200,again.text
    assert first.json()["id"] == again.json()["id"] and first.json()["task_id"] == again.json()["task_id"]
    assert len(store.artifact(artifact["id"])["history"]) == 1 and len(store.tasks(artifact["job_id"])) == 1


@pytest.mark.parametrize("visibility", ["unlisted","public"])
def test_existing_manual_http_upload_entry_is_also_private_only(review_client, visibility):
    client,store,_,artifact,_ = review_client
    store.decide(artifact["id"],"approved","Explicit local review")
    body = {key:value for key,value in details(artifact).items() if key not in ("watched","expected_key")}
    response = client.post(f"/api/youtube/artifacts/{artifact['id']}/upload",json={**body,"visibility":visibility})
    assert response.status_code == 422,response.text
    assert store.tasks(artifact["job_id"]) == []
