import json
import time

import pytest

from rss2vid_local import workflow
from rss2vid_local.models import Cue, Speaker, file_hash
from rss2vid_local.pipeline import snapshot
from rss2vid_local.store import Conflict, Store


def episode(store):
    return store.create({"feed": "https://example.org/feed", "guid": "one",
                         "url": "https://example.org/media.mp3", "title": "Interview", "show": "Podcast"})


def prepared(store):
    job = episode(store)
    source = store.job_dir(job["id"]) / "original.audio"
    source.write_bytes(b"untouched original")
    group = Speaker(id="a"*32, label="Speaker 1").model_dump()
    job.update(source=source.name, source_hash=file_hash(source), duration_us=20_000_000,
               cues=[Cue(start_us=3_000_000, end_us=18_000_000, text="A real speech passage.").model_dump()],
               speakers=[group], workflow={"phase": "ready", "auto_preview": True})
    store.save_pipeline(job)
    return store.get(job["id"])


def test_missing_models_need_explicit_consent_before_any_source_download(tmp_path, monkeypatch):
    store = Store(tmp_path)
    job = episode(store)
    with pytest.raises(ValueError, match="consent"):
        workflow.prepare_episode(store, job["id"], lambda *args: None)
    assert store.get(job["id"])["source"] == ""


def test_preparation_runs_missing_stages_and_exposes_voices_before_real_sample(tmp_path, monkeypatch):
    store = Store(tmp_path)
    job = episode(store)
    (tmp_path / "model.json").write_text("{}")
    (tmp_path / "speaker-model.json").write_text("{}")
    calls = []

    def download(store, job, progress):
        calls.append("download")
        source = store.job_dir(job["id"]) / "original.audio"
        source.write_bytes(b"original")
        job.update(source=source.name, source_hash=file_hash(source), duration_us=20_000_000)
        store.save_pipeline(job)

    def transcribe(store, job, progress):
        calls.append("transcribe")
        job.update(cues=[Cue(start_us=3_000_000, end_us=18_000_000, text="Real speech.").model_dump()],
                   asr={"raw": "original-transcript.json"})
        store.save_pipeline(job)

    def diarize(store, job, progress):
        calls.append("diarize")
        job["speakers"] = [Speaker(id="b"*32, label="Speaker 1").model_dump()]
        store.save_pipeline(job)

    def render(store, job, snap, progress):
        calls.append("render")
        assert store.get(job["id"])["workflow"]["phase"] == "preview"
        assert store.get(job["id"])["speakers"]
        assert snap["sample"] and snap["start_us"] == 3_000_000
        store.edit(job["id"], job["revision"], {"title": "Newest title during encoding"})
        return {"key": "original sample"}

    monkeypatch.setattr(workflow, "download_source", download)
    monkeypatch.setattr(workflow, "transcribe", transcribe)
    monkeypatch.setattr(workflow, "diarize", diarize)
    monkeypatch.setattr(workflow, "render", render)
    store.enqueue(job["id"], "workflow", {})
    store.claim()
    workflow.prepare_episode(store, job["id"], lambda *args: None)
    assert calls == ["download", "transcribe", "diarize", "render"]
    assert store.get(job["id"])["title"] == "Newest title during encoding"
    assert store.get(job["id"])["workflow"]["phase"] == "preview"


def test_prepared_episode_reuses_original_transcript_and_identity_for_final(tmp_path, monkeypatch):
    store = Store(tmp_path)
    job = prepared(store)
    before = store.get(job["id"])
    captures = []
    monkeypatch.setattr(workflow, "render", lambda store, job, snap, progress: captures.append(snap) or {"key": "final"})
    workflow.prepare_episode(store, job["id"], lambda *args: None, final=True)
    assert not captures[0]["sample"]
    assert captures[0]["start_us"] == 0 and captures[0]["end_us"] == 20_000_000
    after = store.get(job["id"])
    assert (after["cues"], after["speakers"], after["source_hash"]) == (
        before["cues"], before["speakers"], before["source_hash"])
    assert not after["workflow"]["auto_preview"]
    assert not store.artifacts(job["id"])
    source = store.job_dir(job["id"]) / job["source"]
    source.write_bytes(b"corrupted")
    with pytest.raises(ValueError, match="Source"):
        workflow.prepare_episode(store, job["id"], lambda *args: None, final=True)


def test_preview_edits_coalesce_persistently_without_cancelling_manual_render(tmp_path):
    store = Store(tmp_path)
    job = prepared(store)
    old = snapshot(job, "episode", True)
    task = store.enqueue(job["id"], "render", {"snapshot": old, "auto_preview": True})
    edited = store.edit(job["id"], job["revision"], {"title": "First edit"})
    edited = store.edit(job["id"], edited["revision"], {"title": "Latest edit"})
    assert store.tasks(job["id"])[0]["cancel"] == 1
    store.finish(task, "cancelled")
    workflow.reconcile_previews(Store(tmp_path), now=time.time() + 2)
    with store.connection() as db:
        rows = list(db.execute("SELECT input FROM tasks WHERE status='queued'"))
        assert len(rows) == 1
        assert json.loads(rows[0]["input"])["snapshot"]["title"] == "Latest edit"
    active = store.tasks(job["id"])[0]
    store.finish(active["id"], "succeeded")
    manual = store.enqueue(job["id"], "render", {"snapshot": snapshot(edited, "episode", False)})
    store.edit(job["id"], edited["revision"], {"title": "Wait behind manual final"})
    workflow.reconcile_previews(store, now=time.time() + 2)
    assert next(task for task in store.tasks(job["id"]) if task["id"] == manual)["cancel"] == 0
    assert len([task for task in store.tasks(job["id"]) if task["status"] == "queued"]) == 1
    store.cancel(job["id"])
    workflow.reconcile_previews(store, now=time.time() + 2)
    assert not any(task["status"] == "queued" for task in store.tasks(job["id"]))


def test_workflow_preparation_blocks_edits_until_voices_are_available(tmp_path):
    store = Store(tmp_path)
    job = prepared(store)
    job["workflow"]["phase"] = "transcribe"
    store.save_pipeline(job)
    store.enqueue(job["id"], "workflow", {})
    with pytest.raises(Conflict, match="preparation"):
        store.edit(job["id"], job["revision"], {"title": "Too early"})


def test_single_selection_starts_preparation_with_separate_model_consent(tmp_path):
    from fastapi.testclient import TestClient
    from rss2vid_local.api import create_app
    app = create_app(tmp_path, start_worker=False)
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        client.headers["Origin"] = "http://127.0.0.1:8765"
        result = client.post("/api/jobs", json={"episode": {
            "feed": "https://example.org/feed", "url": "https://example.org/audio.mp3", "title": "Interview"},
            "rights_confirmed": True, "prepare": True, "model_consent": True})
        assert result.status_code == 200
        job_id = result.json()["id"]
        details = client.get("/api/jobs/" + job_id).json()
        assert details["show_profile"]["rights_confirmed"]
        assert len(details["tasks"]) == 1
        assert details["tasks"][0]["kind"] == "workflow"
        with app.state.store.connection() as db:
            assert json.loads(db.execute("SELECT input FROM tasks").fetchone()["input"])["model_consent"]
