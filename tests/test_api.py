from fastapi.testclient import TestClient
import pytest
from rss2vid_local.api import create_app
from rss2vid_local.models import file_hash
from rss2vid_local.pipeline import snapshot


@pytest.fixture
def client(tmp_path):
    app = create_app(tmp_path, start_worker=False)
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        client.headers.update({"Origin": "http://127.0.0.1:8765"})
        yield client


def test_origin_and_host_boundaries(client):
    assert client.get("/api/jobs", headers={"Host": "evil.example"}).status_code == 403
    assert client.get("/api/jobs", headers={"Origin": "http://evil.example"}).status_code == 403


def test_local_reads_need_no_launch_token_or_cookie(client):
    client.headers.pop("Origin")
    assert client.get("/api/jobs").status_code == 200
    client.cookies.set("review_session", "old-session")
    assert client.get("/api/jobs").status_code == 200
    assert "set-cookie" not in client.get("/api/jobs").headers


@pytest.mark.parametrize("headers", [
    {},
    {"Origin": "null"},
    {"Origin": "https://evil.example"},
    {"Sec-Fetch-Site": "cross-site"},
    {"Origin": "http://127.0.0.1:8765", "Sec-Fetch-Site": "same-site"},
])
def test_untrusted_mutations_are_blocked_without_auth(client, headers):
    client.headers.pop("Origin")
    episode = {"feed": "https://example.org/feed", "url": "https://example.org/a.mp3", "title": "Ep"}
    response = client.post("/api/jobs", headers=headers, json={"episode": episode, "rights_confirmed": True})
    assert response.status_code == 403
    assert client.app.state.store.list() == []


def test_browser_same_origin_mutation_without_origin_header(client):
    client.headers.pop("Origin")
    episode = {"feed": "https://example.org/feed", "url": "https://example.org/a.mp3", "title": "Ep"}
    response = client.post("/api/jobs", headers={"Sec-Fetch-Site": "same-origin"},
                           json={"episode": episode, "rights_confirmed": True})
    assert response.status_code == 200


@pytest.mark.parametrize("site", ["cross-site", "same-site"])
def test_cross_site_media_reads_without_origin_are_blocked(client, site):
    client.headers.pop("Origin")
    assert client.get("/api/jobs", headers={"Sec-Fetch-Site": site}).status_code == 403


def test_rights_and_revision_checks(client):
    episode = {"feed": "https://example.org/feed", "url": "https://example.org/a.mp3", "title": "Ep"}
    assert client.post("/api/jobs", json={"episode": episode, "rights_confirmed": False}).status_code == 400
    job = client.post("/api/jobs", json={"episode": episode, "rights_confirmed": True}).json()
    url = f"/api/jobs/{job['id']}"
    assert client.patch(url, json={"revision": 0, "title": "one"}).status_code == 200
    assert client.patch(url, json={"revision": 0, "title": "two"}).status_code == 409
    assert client.post(url + "/export", json={}).status_code == 400


def test_source_artifact_paths_are_managed(client):
    assert client.get("/api/jobs/not-an-id/source").status_code == 404
    assert client.get("/api/artifacts/missing/video.mp4").status_code == 404


def test_approved_export_checks_actual_checksum(client):
    store = client.app.state.store
    job = store.create({"feed": "f", "url": "u", "guid": "g", "title": "Fixture"})
    job.update(source_hash="source", source="source.audio", duration_us=20_000_000)
    store.save_pipeline(job)
    snap = snapshot(job, "episode", False)
    directory = store.job_dir(job["id"]) / "outputs" / "fixture"
    directory.mkdir(parents=True)
    file = directory / "video.mp4"
    file.write_bytes(b"video fixture")
    a = store.add_artifact(job["id"], snap, directory, {"video.mp4": file_hash(file)})
    assert client.post(f"/api/artifacts/{a['id']}/decision", json={"decision":"approved"}).status_code == 200
    assert client.post(f"/api/jobs/{job['id']}/export", json={}).status_code == 200
    file.write_bytes(b"corrupt")
    assert client.post(f"/api/jobs/{job['id']}/export", json={}).status_code == 400


def test_request_limit(client):
    response = client.post("/api/jobs", content=b"x" * (12 * 1024 * 1024 + 1))
    assert response.status_code == 413


def test_recovery_and_cancel_preserve_completed_state(client):
    store = client.app.state.store
    job = store.create({"feed":"f","url":"u","title":"Fixture"})
    queued = store.enqueue(job["id"], "download", {})
    store.claim()
    store.recover()
    assert store.tasks(job["id"])[0]["status"] == "interrupted"
    store.enqueue(job["id"], "download", {})
    store.cancel(job["id"])
    assert store.tasks(job["id"])[0]["status"] == "cancelled"
    assert store.get(job["id"])["stage"] == "Selected"
