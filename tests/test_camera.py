import json
import os

import pytest
from fastapi.testclient import TestClient

from rss2vid_local import camera
from rss2vid_local.api import create_app
from rss2vid_local.catalog import remember
from rss2vid_local.intake import parse_feed
from rss2vid_local.models import Clip, digest, file_hash
from rss2vid_local.pipeline import snapshot
from rss2vid_local.store import Store
from rss2vid_local.youtube import _approved


FEED = "https://example.org/camera-feed"
EPISODE = {"feed": FEED, "guid": "synthetic", "title": "Synthetic studio conversation",
           "url": "https://example.org/audio.wav", "date": "Sun, 21 May 2023 00:10:00 GMT"}
ORIGIN = "http://127.0.0.1:9886"


def test_suggestions_use_offset_aware_capture_not_file_times_or_sync():
    xml = b"""<rss xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd"><channel><title>Test</title>
        <item><title>Studio guest</title><guid>new</guid><pubDate>Sun, 21 May 2023 00:10:00 GMT</pubDate>
        <itunes:duration>49:28</itunes:duration></item></channel></rss>"""
    ep, = parse_feed(xml, FEED)["episodes"]
    assert ep["rss_duration_us"] == 2_968_000_000
    info = {"capture_time": camera.capture_time({"com.apple.quicktime.creationdate": "2023-05-20T17:07:17-0700"}),
            "title": "", "duration_us": 3_187_000_000}
    old = {**ep, "date": "Sat, 20 May 2023 00:10:00 GMT", "published_at": ep["published_at"] - 86400}
    result = camera.suggestions(info, {"old": old, "new": ep})
    assert result == [{"identity": "new", "title": "Studio guest",
                       "reason": "Published 3 min from capture; Similar duration"}]
    assert len(camera.suggestions(info, {"one": ep, "two": ep})) == 2
    assert not camera.suggestions(info, {"naive": {**ep, "date": "2023-05-21T00:10:00"}})
    assert camera.capture_time({"creation_time": "2023-05-20T17:07:17"}) is None
    assert camera.suggestions({**info, "capture_time": None}, {"only": ep}) == []
    assert camera.suggestions({**info, "capture_time": None, "title": "Studio guest"}, {"only": ep})


def approve(store, job, output):
    snap = snapshot(store.get(job["id"]), output, False)
    directory = store.job_dir(job["id"]) / "outputs" / digest(snap)
    directory.mkdir(parents=True)
    movie = directory / "video.mp4"
    movie.write_bytes(b"synthetic " + digest(snap).encode())
    artifact = store.add_artifact(job["id"], snap, directory, {"video.mp4": file_hash(movie)})
    store.decide(artifact["id"], "approved", "Synthetic review")
    return artifact["id"]


def test_native_picker_is_show_scoped_and_camera_reviews_are_independent(tmp_path, monkeypatch):
    app = create_app(tmp_path / "studio", port=9886, start_worker=False)
    store = app.state.store
    remember(store, FEED, {"episodes": [EPISODE]})
    job = store.create(EPISODE)
    clip = Clip(start_us=0, end_us=20_000_000, title="Synthetic clip").model_dump()
    job.update(source="audio.wav", source_hash="c" * 64, duration_us=20_000_000, clips=[clip])
    store.save_pipeline(job)
    regular, reel = [approve(store, job, output) for output in ("episode", clip["id"])]
    with store.connection() as db:
        identity = db.execute("SELECT identity FROM episode_catalog").fetchone()[0]
    source = tmp_path / "CAM001.MOV"
    source.write_bytes(b"synthetic local file")
    info = {"name": source.name, "capture_time": None, "title": "", "duration_us": 19_000_000}
    monkeypatch.setattr(camera, "pick_file", lambda: source)
    monkeypatch.setattr(camera, "probe_recording", lambda _: info)
    client = TestClient(app, base_url=ORIGIN, headers={"origin": ORIGIN}, client=("127.0.0.1", 50000))
    pick = "/api/library/camera/pick"
    route = f"/api/library/jobs/{job['id']}/camera"
    assert client.post(pick, json={"feed": FEED, "path": str(source)}).status_code == 422
    assert client.post(pick, headers={"Origin": "https://example.org"}, json={"feed": FEED}).status_code == 403
    reference = client.post(pick, json={"feed": FEED}).json()
    assert str(tmp_path) not in json.dumps(reference) and reference["suggestions"] == []
    payload = {"feed": FEED, "identity": identity, "recording_id": reference["id"]}
    assert client.post("/api/library/camera/attach", json={**payload, "feed": FEED + "2"}).status_code >= 400
    assert client.post("/api/library/camera/attach", json=payload).json() == {"job_id": job["id"]}
    status = client.get(route).json()
    assert status["state"] == "ready" and status["alignment"] is None
    with pytest.raises(ValueError, match="verify audio alignment"):
        snapshot(store.get(job["id"]), "camera", False)
    # Isolate review/versioning from the actual DSP + encoded timeline tests.
    sync = {"source_hash": job["source_hash"], "start_us": 1_000_000, "end_us": 19_000_000, "offset_us": -1_000_000}
    with store.connection() as db:
        db.execute("UPDATE camera_links SET alignment=?", (json.dumps(sync),))
    assert client.get(f"/api/jobs/{job['id']}/sample-window?output_id=camera").json() == {
        "start_us": 1_000_000, "end_us": 11_000_000}
    edition = approve(store, job, "camera")
    assert _approved(store, edition, False)["id"] == edition
    with pytest.raises(ValueError, match="Daily enrollment"):
        _approved(store, edition, True)
    assert client.post(f"/api/library/jobs/{job['id']}/export", json={"artifact_id": edition}).status_code == 200
    stamp = source.stat()
    original = source.read_bytes()
    source.write_bytes(b"X" * stamp.st_size)
    os.utime(source, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    assert client.post(f"/api/library/jobs/{job['id']}/export", json={"artifact_id": edition}).status_code == 400
    source.write_bytes(original)
    os.utime(source, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    moved = source.rename(tmp_path / "moved.mov")
    assert client.get(route).json()["state"] == "missing" and store.artifact(edition)["stale"]
    source.write_bytes(b"X" * stamp.st_size)
    os.utime(source, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    assert client.get(route).json()["state"] == "changed"
    assert client.post(f"/api/library/jobs/{job['id']}/export", json={"artifact_id": edition}).status_code == 400
    # Selecting the actual moved file by its file identity restores the same approval.
    monkeypatch.setattr(camera, "pick_file", lambda: moved)
    assert client.post(pick, json={"feed": FEED}).json()["id"] == reference["id"]
    assert not store.artifact(edition)["stale"]
    assert client.post(route + "/remove", json={"recording_id": reference["id"]}).json()["removed"]
    assert store.artifact(edition)["stale"]
    for key in (regular, reel):
        assert store.artifact(key)["decision"] == "approved" and not store.artifact(key)["stale"]
