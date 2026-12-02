from contextlib import contextmanager
import json

import httpx

from fastapi.testclient import TestClient

from rss2vid_local.api import create_app


def test_studio_stays_open_but_connect_requires_local_consent(tmp_path, monkeypatch):
    monkeypatch.delenv("RSS2VID_YOUTUBE_CLIENT", raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    app = create_app(tmp_path, start_worker=False)
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        assert client.get("/api/jobs").status_code == 200
        assert client.post("/api/youtube/connect", json={"terms_accepted": True}).status_code == 403
        client.headers.update({"Origin": "http://127.0.0.1:8765"})
        status = client.get("/api/youtube/status").json()
        assert status["channel"] is None and not status["configured"]
        assert client.post("/api/youtube/connect", json={}).status_code == 422
        assert client.post("/api/youtube/connect", json={"terms_accepted": False}).status_code == 400
        response = client.post("/api/youtube/connect", json={"terms_accepted": True})
        assert response.status_code == 400 and "youtube-client.json" in response.json()["detail"]


def test_generic_retry_cannot_authorize_upload(tmp_path):
    app = create_app(tmp_path, start_worker=False)
    store = app.state.store
    j = store.create({"feed":"f", "url":"u", "title":"fixture"})
    task = store.enqueue(j["id"], "youtube-upload", {"transfer_id": "unused"})
    store.recover()
    assert store.tasks(j["id"])[0]["status"] == "interrupted"
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        resp = client.post(f"/api/jobs/{j['id']}/retry/{task}", headers={"Origin": "http://127.0.0.1:8765"})
        assert resp.status_code == 400 and "YouTube" in resp.json()["detail"]


def test_studio_routes_and_real_worker_against_fake_google(tmp_path, monkeypatch):
    from rss2vid_local import youtube, youtube_account, youtube_routes, worker
    from rss2vid_local.models import file_hash
    from rss2vid_local.pipeline import snapshot
    app = create_app(tmp_path, start_worker=False)
    store = app.state.store
    j = store.create({"feed":"https://example.test/rss","url":"fixture","title":"Episode"})
    j.update(source_hash="fixture",duration_us=16_000_000)
    store.save_pipeline(j)
    directory = store.job_dir(j["id"]) / "outputs" / "test"
    directory.mkdir(parents=True)
    movie = directory / "video.mp4"
    movie.write_bytes(b"fixture video")
    a = store.add_artifact(j["id"],snapshot(store.get(j["id"]),"episode",False),directory,{"video.mp4":file_hash(movie)})
    store.decide(a["id"],"approved","reviewed")
    (tmp_path/"youtube-client.json").write_text(json.dumps({"installed":{"client_id":"test","client_secret":"example"}}))
    monkeypatch.setattr(youtube_account,"browser_code",lambda *_: {"code":"offline","grant_type":"authorization_code"})
    seen = []
    def google(req):
        seen.append((req.method,req.url.path))
        if req.url.path == "/token":
            return httpx.Response(200,json={"access_token":"fake-access","refresh_token":"fake-refresh",
                                           "scope":" ".join(youtube_account.SCOPES)})
        if req.url.path == "/youtube/v3/channels":
            return httpx.Response(200,json={"items":[{"id":"channel","snippet":{"title":"Show"}}]})
        if req.url.path == "/revoke":
            return httpx.Response(200)
        if req.method == "POST":
            return httpx.Response(200,headers={"Location":youtube.UPLOAD+"?upload_id=test"})
        assert req.content == movie.read_bytes()
        return httpx.Response(201,json={"id":"vid","snippet":{"channelId":"channel"},"status":{"privacyStatus":"private"}})

    @contextmanager
    def account_context(s):
        with httpx.Client(transport=httpx.MockTransport(google)) as trans:
            yield youtube_account.Accounts(s, trans, confirm=lambda _:None, protect=lambda b:b[::-1], unprotect=lambda b:b[::-1])
    monkeypatch.setattr(youtube_routes,"account_client",account_context)
    monkeypatch.setattr(youtube,"account_client",account_context)
    with TestClient(app,base_url="http://127.0.0.1:8765",headers={"Origin":"http://127.0.0.1:8765"}) as c:
        assert c.post("/api/youtube/connect",json={"terms_accepted":True}).json()["channel"]["id"] == "channel"
        detail = f"/api/youtube/artifacts/{a['id']}"
        fields = {"title":"Reviewed episode","channel_id":"channel","visibility":"private","made_for_kids":False}
        assert c.post(detail+"/upload",json={**fields,"channel_id":"other"}).status_code == 409
        queued = c.post(detail+"/upload",json=fields).json()
        assert ("POST","/upload/youtube/v3/videos") not in seen
        task = store.claim()
        assert json.loads(task["input"]) == {"transfer_id":queued["id"]}
        worker.run_task(tmp_path, task["id"])
        receipt = c.get(detail).json()["transfer"]
        assert receipt["video_id"] == "vid" and receipt["task"]["status"] == "succeeded"
        assert "upload_id" not in str(receipt) and "fake-refresh" not in str(receipt)
        assert c.post(detail+"/upload",json=fields).json()["id"] == queued["id"]
        assert store.claim() is None
        assert c.post("/api/youtube/disconnect").status_code == 200 and ("POST","/revoke") in seen
        assert c.get("/api/youtube/status").json()["channel"] is None
