import json

import pytest
from fastapi.testclient import TestClient

from rss2vid_local.api import create_app
from rss2vid_local.models import Clip, Cue, file_hash
from rss2vid_local.pipeline import render_key, snapshot
from rss2vid_local.store import Store

FEED = "https://www.spreaker.com/show/5817649/episodes/feed"


def episode(feed=FEED, guid="one"):
    return {"feed": feed, "url": "https://example.org/source.mp3", "guid": guid,
            "show": "The Arman and Akhil Show", "title": "Audio fixture"}


def prepared(store, feed=FEED, guid="one"):
    job = store.create(episode(feed, guid))
    job.update(source="source.audio", source_hash="unchanged", duration_us=30_000_000,
               cues=[Cue(start_us=0, end_us=30_000_000, text="Original speech.").model_dump()],
               clips=[Clip(start_us=10_000_000, end_us=30_000_000, title="Clip").model_dump()])
    store.save_pipeline(job)
    return store.get(job["id"])


def test_seeded_show_only_inherits_light_in_new_and_reopened_stores(tmp_path):
    store = Store(tmp_path)
    same = prepared(store, FEED + "/?tracking=1")
    other = prepared(store, "https://www.spreaker.com/show/58176490/episodes/feed")
    assert same.get("audio_settings", {}).get("effective_mode") == "light"
    assert other.get("audio_settings", {}).get("effective_mode") == "original"
    reopened = Store(tmp_path).get(same["id"])
    assert reopened["audio_settings"] == same["audio_settings"]
    # Choosing the same episode again must not reset preferences.
    assert store.create(episode(FEED + "/?tracking=1"))["id"] == same["id"]


def test_effective_chain_versions_all_outputs_without_touching_transcript(tmp_path):
    store = Store(tmp_path)
    job = prepared(store)
    outputs = [("episode", False), ("episode", True),
               (job["clips"][0]["id"], False), (job["clips"][0]["id"], True)]
    inherited = [snapshot(job, output, sample) for output, sample in outputs]
    assert all(value.get("audio", {}).get("mode") == "light" for value in inherited)
    original = store.edit(job["id"], job["revision"], {"audio_mode": "original"})
    assert original["cues"] == job["cues"]
    assert original["transcript_revision"] == job["transcript_revision"]
    assert original["source_hash"] == job["source_hash"]
    for (output, sample), before in zip(outputs, inherited):
        after = snapshot(original, output, sample)
        assert "audio" not in after
        assert render_key(before) != render_key(after)
        assert before["cues"] == after["cues"]
        assert (before["start_us"], before["end_us"]) == (after["start_us"], after["end_us"])


def test_show_change_stales_inherited_artifacts_not_explicit_episode_or_exports(tmp_path):
    app = create_app(tmp_path, start_worker=False)
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        client.headers["Origin"] = "http://127.0.0.1:8765"
        store = app.state.store
        job = prepared(store)
        explicit = prepared(store, guid="explicit")
        explicit = store.edit(explicit["id"], explicit["revision"], {"audio_mode": "light"})
        other = prepared(store, "https://example.org/other-feed")
        other_key = render_key(snapshot(other, "episode", False))
        snap = snapshot(job, "episode", False)
        folder = store.job_dir(job["id"]) / "outputs" / render_key(snap)
        folder.mkdir(parents=True)
        (folder / "video.mp4").write_bytes(b"synthetic exported fixture")
        artifact = store.add_artifact(job["id"], snap, folder, {"video.mp4": file_hash(folder / "video.mp4")})
        store.decide(artifact["id"], "approved", "")
        exported = store.export(job["id"])
        copied = next(exported.rglob("video.mp4"))
        checksum = file_hash(copied)
        settings = store.get(job["id"]).get("audio_settings", {})
        response = client.patch(f"/api/jobs/{job['id']}/show-audio",
                                json={"revision": settings.get("show_revision", 0), "mode": "original"})
        assert response.status_code == 200
        assert response.json()["audio_settings"]["effective_mode"] == "original"
        assert store.artifact(artifact["id"])["stale"]
        with pytest.raises(ValueError, match="approved current"):
            store.export(job["id"])
        assert file_hash(copied) == checksum
        assert store.get(explicit["id"])["audio_settings"]["effective_mode"] == "light"
        assert render_key(snapshot(store.get(other["id"]), "episode", False)) == other_key
        assert store.tasks(job["id"]) == []
        assert Store(tmp_path).get(job["id"])["audio_settings"]["show_mode"] == "original"
        # A stale show-setting editor cannot overwrite the user's newer choice.
        conflict = client.patch(f"/api/jobs/{job['id']}/show-audio",
                                json={"revision": settings["show_revision"], "mode": "light"})
        assert conflict.status_code == 409
        invalid = client.patch(f"/api/jobs/{job['id']}",
                               json={"revision": job["revision"], "audio_mode": "arbitrary-filter"})
        assert invalid.status_code == 422
        with store.connection() as db:
            saved = json.loads(db.execute("SELECT data FROM jobs WHERE id=?", (job["id"],)).fetchone()[0])
        assert "audio_settings" not in saved  # Effective values are resolved, not stale cached preferences.


def test_render_rejects_changed_show_revision_and_episode_override_can_restore_original(tmp_path):
    app = create_app(tmp_path, start_worker=False)
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        client.headers["Origin"] = "http://127.0.0.1:8765"
        job = prepared(app.state.store)
        url = f"/api/jobs/{job['id']}"
        old_revision = job.get("audio_settings", {}).get("show_revision", 0)
        changed = client.patch(url + "/show-audio", json={"revision": old_revision, "mode": "original"})
        assert changed.status_code == 200
        response = client.post(url + "/render",
            json={"revision": job["revision"], "sample": True, "audio_revision": old_revision})
        assert response.status_code == 409
        override = client.patch(url, json={"revision": job["revision"], "audio_mode": "original"})
        assert override.status_code == 200
        assert override.json()["audio_settings"]["episode_mode"] == "original"


def test_queued_render_keeps_its_snapshot_when_show_default_changes(tmp_path):
    app = create_app(tmp_path, start_worker=False)
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        client.headers["Origin"] = "http://127.0.0.1:8765"
        store = app.state.store
        job = prepared(store)
        url = f"/api/jobs/{job['id']}"
        revision = job["audio_settings"]["show_revision"]
        response = client.post(url + "/render",
            json={"revision": job["revision"], "sample": True, "audio_revision": revision})
        assert response.status_code == 200
        task_id = response.json()["task_id"]
        changed = client.patch(url + "/show-audio", json={"revision": revision, "mode": "original"})
        assert changed.status_code == 200
        with store.connection() as db:
            frozen = json.loads(db.execute("SELECT input FROM tasks WHERE id=?", (task_id,)).fetchone()[0])
        assert frozen["snapshot"]["audio"]["mode"] == "light"
        assert "audio" not in snapshot(store.get(job["id"]), "episode", True)
        assert len(store.tasks(job["id"])) == 1
