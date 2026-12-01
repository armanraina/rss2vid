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
        from rss2vid_local.profiles import get_show_profile
        profile = get_show_profile(store, job["episode"]["feed"])
        if job.get("settings_version") == 1:
            assert profile["visual"] is None
        else:
            assert profile["visual"]["preset"] == "studio_ring"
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
    job["speakers"][0]["not_main"] = True
    job["cues"][0]["speaker_id"] = job["speakers"][0]["id"]
    store.save_pipeline(job)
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


def test_final_holds_unresolved_voices_and_requests_one_current_ten_second_preview(tmp_path, monkeypatch):
    from rss2vid_local.readiness import SpeakerHold, speaker_readiness
    store = Store(tmp_path)
    job = prepared(store)
    renders = []
    monkeypatch.setattr(workflow, "render", lambda *args: renders.append(args))
    for _ in range(2):
        with pytest.raises(SpeakerHold) as caught:
            workflow.prepare_episode(store, job["id"], lambda *args: None, final=True)
        assert caught.value.readiness == speaker_readiness(store.get(job["id"]))
    held = store.get(job["id"])
    assert held["workflow"]["phase"] == "held" and held["workflow"]["hold_reason"]
    assert held["workflow"]["speaker_readiness"] == caught.value.readiness
    assert not renders
    workflow.reconcile_previews(store, now=time.time()+2)
    tasks = store.tasks(job["id"])
    assert len(tasks) == 1 and tasks[0]["kind"] == "render"
    with store.connection() as db:
        snap = json.loads(db.execute("SELECT input FROM tasks WHERE id=?", (tasks[0]["id"],)).fetchone()["input"])["snapshot"]
    assert snap["sample"] and snap["end_us"] - snap["start_us"] == 10_000_000
    workflow.complete_preview(store, job["id"], snap)
    assert store.get(job["id"])["workflow"]["phase"] == "held"


def test_final_checks_readiness_after_current_preparation_reuse_and_preview_still_allowed(tmp_path, monkeypatch):
    from rss2vid_local import voice_matching
    store = Store(tmp_path)
    job = prepared(store)
    calls = []

    def reuse(store, job, progress):
        calls.append("reuse")
        job["speakers"][0]["not_main"] = True
        job["cues"][0]["speaker_id"] = job["speakers"][0]["id"]
        store.save_pipeline(job)
        return store.get(job["id"])

    monkeypatch.setattr(voice_matching, "reuse_hosts", reuse)
    monkeypatch.setattr(workflow, "render", lambda store, job, snap, progress:
                        calls.append("sample" if snap["sample"] else "final") or {})
    workflow.prepare_episode(store, job["id"], lambda *args: None, final=True)
    assert calls == ["reuse", "final"]
    job = prepared(Store(tmp_path / "other"))
    other_store = Store(tmp_path / "other")
    monkeypatch.setattr(voice_matching, "reuse_hosts", lambda store, job, progress: job)
    workflow.prepare_episode(other_store, job["id"], lambda *args: None)
    assert calls[-1] == "sample"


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


def test_public_cancel_also_clears_pending_automatic_preview(tmp_path):
    from fastapi.testclient import TestClient
    from rss2vid_local.api import create_app
    app = create_app(tmp_path, start_worker=False)
    job = prepared(app.state.store)
    app.state.store.edit(job["id"], job["revision"], {"title": "Pending preview"})
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        client.headers["Origin"] = "http://127.0.0.1:8765"
        assert client.post(f"/api/jobs/{job['id']}/cancel").status_code == 200
        workflow.reconcile_previews(app.state.store, now=time.time()+2)
        assert not app.state.store.tasks(job["id"])
        assert not app.state.store.get(job["id"])["workflow"]["auto_preview"]


def test_opening_revalidates_legacy_sample_once_and_preserves_old_exports(tmp_path,monkeypatch):
    monkeypatch.setattr("rss2vid_local.catalog.refresh_missing",lambda *args:None)
    from fastapi.testclient import TestClient
    from rss2vid_local.api import create_app
    from rss2vid_local.models import Visual, digest
    app = create_app(tmp_path,start_worker=False)
    store = app.state.store
    job = prepared(store)
    job["visual"] = Visual(preset="studio_ring").model_dump()
    store.save_pipeline(job)
    current = snapshot(job,"episode",True)
    old = {**current,"profile":"h264-crf20-medium-aac192k-48k-30fps-photos-v4-person-safeareas"}
    directory = store.job_dir(job["id"])/"old-output"
    directory.mkdir()
    final = store.add_artifact(job["id"],{**old,"sample":False,"start_us":0,
                                        "end_us":job["duration_us"]},directory,{})
    final.update(decision="approved",history=[{"decision":"approved","note":"Earlier explicit fixture review"}])
    with store.connection() as db:
        db.execute("UPDATE artifacts SET data=? WHERE id=?",(json.dumps(final),final["id"]))
    artifact = store.add_artifact(job["id"],old,directory,{})
    with store.connection() as db:
        preserved = db.execute("SELECT id,data FROM artifacts ORDER BY id").fetchall()
        preserved = [tuple(row) for row in preserved]
    with TestClient(app,base_url="http://127.0.0.1:8765",
                    headers={"Origin":"http://127.0.0.1:8765"}) as client:
        url = f"/api/jobs/{job['id']}"
        initial = client.get(url).json()
        assert initial["artifacts"][0]["stale"]
        for _ in range(2):
            response = client.post(url+"/preview",json={"revision":job["revision"]})
            assert response.status_code == 200,response.text
            assert response.json()["preview_key"] == digest(current)
            assert response.json()["workflow"]["preview_pending"]
        with store.connection() as db:
            assert db.execute("SELECT count(*) FROM preview_requests").fetchone()[0] == 1
        workflow.reconcile_previews(store,now=time.time()+2)
        task = store.claim()
        assert task["kind"] == "render"
        assert json.loads(task["input"])["snapshot"] == current
        again = client.post(url+"/preview",json={"revision":job["revision"]}).json()
        assert not again["workflow"]["preview_pending"]
        assert len(again["tasks"]) == 1 and not again["tasks"][0]["cancel"]
        assert again["artifacts"][0]["id"] == artifact["id"] and again["artifacts"][0]["stale"]
        assert next(item for item in again["artifacts"] if item["id"]==final["id"])["decision"] == "approved"
        assert client.post(url+"/preview",json={"revision":999}).status_code == 409
    with store.connection() as db:
        assert [tuple(row) for row in db.execute("SELECT id,data FROM artifacts ORDER BY id")] == preserved
    assert store.get(job["id"])["revision"] == job["revision"]


@pytest.mark.integration
def test_native_preview_and_final_are_real_immutable_outputs_without_models_or_uploads(tmp_path):
    import array
    import math
    import wave
    from rss2vid_local.media import capabilities, probe, validate_rendered_streams
    store = Store(tmp_path)
    job = prepared(store)
    source = store.job_dir(job["id"]) / "synthetic.wav"
    samples = array.array("h", (round(2500*math.sin(2*math.pi*220*i/48000)) for i in range(4*48000)))
    with wave.open(str(source), "wb") as stream:
        stream.setnchannels(1)
        stream.setsampwidth(2)
        stream.setframerate(48000)
        stream.writeframes(samples.tobytes())
    job.update(source=source.name, source_hash=file_hash(source), duration_us=4_000_000,
               tool_signature=json.dumps(capabilities(), sort_keys=True),
               cues=[Cue(start_us=1_000_000, end_us=3_000_000, text="Standalone timing fixture.").model_dump()])
    store.save_pipeline(job)
    before = (file_hash(source), job["cues"], job["speakers"])
    sample = workflow.prepare_episode(store, job["id"], lambda *args: None)
    duplicate = workflow.prepare_episode(store, job["id"], lambda *args: None)
    final = workflow.prepare_episode(store, job["id"], lambda *args: None, final=True)
    assert sample["id"] == duplicate["id"] and final["id"] != sample["id"]
    for artifact, width, height, duration in ((sample, 960, 540, 3), (final, 1920, 1080, 4)):
        path = store.job_dir(job["id"]) / artifact["directory"]
        validate_rendered_streams(probe(path / "video.mp4"), width, height, duration)
        assert artifact["decision"] == "needs review" and not artifact["history"]
        assert "Standalone timing fixture." in (path / "captions.srt").read_text(encoding="utf-8")
    current = store.get(job["id"])
    assert (file_hash(source), current["cues"], current["speakers"]) == before
