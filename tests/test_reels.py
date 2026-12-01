"""Reels use only isolated jobs and synthesized media, never user recordings."""
import json

import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from rss2vid_local import media, reels
from rss2vid_local.models import Clip, Cue, digest, file_hash
from rss2vid_local.pipeline import snapshot
from rss2vid_local.reels_routes import reels_router
from rss2vid_local.store import Conflict, Store


@pytest.fixture
def prepared(tmp_path):
    store = Store(tmp_path)
    job = store.create({"feed": "https://example.org/reels", "guid": "synthetic",
                        "url": "https://example.org/synthetic.wav", "title": "Synthetic episode"})
    job.update(source="synthetic.wav", source_hash="synthetic", duration_us=360_000_000,
               transcript_revision=1, stage="Editable",
               cues=[Cue(start_us=index * 5_000_000, end_us=(index + 1) * 5_000_000,
                         text=f"Synthetic sentence {index}.").model_dump() for index in range(72)])
    store.save_pipeline(job)
    return store, store.get(job["id"])


def keep(store, job, start=0, end=30_000_000):
    return reels.edit_clip(store, job["id"], job["revision"], start_us=start, end_us=end,
                           title="Synthetic hook.")


def artifact(store, job, output_id, sample=False):
    snap = snapshot(job, output_id, sample)
    directory = store.job_dir(job["id"]) / "outputs" / digest(snap)
    directory.mkdir(parents=True)
    movie = directory / "video.mp4"
    movie.write_bytes(b"synthetic mocked artifact for guard tests only")
    return store.add_artifact(job["id"], snap, directory, {"video.mp4": file_hash(movie)})


def probe_for(duration=30):
    return {"duration_us": duration * 1_000_000, "streams": [
        {"codec_type": "video", "codec_name": "h264", "pix_fmt": "yuv420p",
         "width": 1080, "height": 1920, "r_frame_rate": "30/1",
         "start_time": "0", "duration": str(duration)},
        {"codec_type": "audio", "codec_name": "aac", "sample_rate": "48000",
         "start_time": "0", "duration": str(duration)}]}


def test_preparation_candidates_are_diverse_nonoverlapping_and_idempotent(prepared):
    store, original = prepared
    job = reels.ensure_candidates(store, original["id"])
    assert len(job["clips"]) == 3
    assert len({clip["start_us"] // 120_000_000 for clip in job["clips"]}) == 3
    ordered = sorted(job["clips"], key=lambda clip: clip["start_us"])
    assert all(30_000_000 <= clip["end_us"] - clip["start_us"] <= 60_000_000 for clip in ordered)
    assert all(first["end_us"] <= second["start_us"] for first, second in zip(ordered, ordered[1:]))
    assert all(clip["provenance"] == "Heuristic suggestion" and not clip["selected"] for clip in ordered)
    assert reels.ensure_candidates(store, job["id"]) == job
    assert reels.describe(store, job["id"])["revision"] == job["revision"]
    assert not store.tasks(job["id"]) and not store.artifacts(job["id"])


def test_existing_manual_edited_rejected_settings_and_decisions_survive(prepared):
    store, job = prepared
    manual = Clip(start_us=0, end_us=40_000_000, title="Manual", selected=True).model_dump()
    skipped = Clip(start_us=120_000_000, end_us=155_000_000, title="Skipped", rejected=True).model_dump()
    skipped["settings"] = {"visual": {"waveform": False}}
    job["clips"] = [manual, skipped]
    store.save_pipeline(job)
    old_artifact = artifact(store, job, manual["id"])
    result = reels.ensure_candidates(store, job["id"])
    assert result["clips"][:2] == [manual, skipped]
    assert store.artifact(old_artifact["id"])["history"] == []
    assert all(not (clip["start_us"] < existing["end_us"] and clip["end_us"] > existing["start_us"])
               for clip in result["clips"][2:] for existing in (manual, skipped))
    result = reels.edit_clip(store, job["id"], result["revision"], clip_id=skipped["id"],
                             title="Edited without losing settings", decision="keep")
    assert result["clips"][1]["settings"] == skipped["settings"]
    assert result["clips"][1]["selected"] and not result["clips"][1]["rejected"]
    before = len(result["clips"])
    assert len(reels.ensure_candidates(store, job["id"])["clips"]) == before
    result["transcript_revision"] += 1
    store.save_pipeline(result)
    regenerated = reels.ensure_candidates(store, job["id"])
    assert regenerated["clips"][:before] == result["clips"]
    assert 0 <= len(regenerated["clips"]) - before <= 3


def test_zero_candidates_and_removed_candidates_are_not_regenerated(prepared):
    store, job = prepared
    result = reels.ensure_candidates(store, job["id"])
    result["clips"] = []
    store.save_pipeline(result)
    assert reels.ensure_candidates(store, job["id"])["clips"] == []
    result.update(duration_us=10_000_000, cues=result["cues"][:2], transcript_revision=2)
    store.save_pipeline(result)
    result = reels.ensure_candidates(store, job["id"])
    assert result["clips"] == []
    assert reels.ensure_candidates(store, job["id"])["revision"] == result["revision"]


@pytest.mark.parametrize("kind", ["workflow", "batch_render", "batch_private"])
def test_candidate_hook_during_preparation_and_active_task_guards(prepared, kind):
    store, job = prepared
    task = store.enqueue(job["id"], kind, {})
    assert store.claim()["id"] == task
    result = reels.ensure_candidates(store, job["id"])
    with pytest.raises(Conflict, match="active work"):
        keep(store, result)
    store.finish(task, "succeeded")
    result = keep(store, result)
    clip = result["clips"][-1]
    task = store.enqueue(job["id"], "render", {})
    with pytest.raises(Conflict, match="active work"):
        reels.request_render(store, job["id"], clip["id"], result["revision"], 0, True)
    result["transcript_revision"] += 1
    store.save_pipeline(result)
    with pytest.raises(Conflict):
        reels.ensure_candidates(store, job["id"])
    store.finish(task, "succeeded")


def test_trim_selection_bounds_revisions_and_lazy_render_keys(prepared):
    store, job = prepared
    with pytest.raises(ValueError, match="15-90"):
        keep(store, job, 0, 10_000_000)
    assert store.get(job["id"])["clips"] == []
    job = keep(store, job)
    clip = job["clips"][0]
    with pytest.raises(Conflict, match="changed"):
        reels.edit_clip(store, job["id"], 0, clip_id=clip["id"], decision="skip")
    with pytest.raises(Conflict, match="audio"):
        reels.request_render(store, job["id"], clip["id"], job["revision"], 99, True)
    reels.request_render(store, job["id"], clip["id"], job["revision"], 0, True)
    with store.connection() as db:
        task = db.execute("SELECT id,input,kind FROM tasks").fetchone()
        snap = json.loads(task["input"])["snapshot"]
        assert task["kind"] == "render"
        assert snap == snapshot(job, clip["id"], True)
    store.finish(task["id"], "succeeded")
    job = reels.edit_clip(store, job["id"], job["revision"], clip_id=clip["id"], decision="skip")
    with pytest.raises(ValueError, match="Keep"):
        reels.request_render(store, job["id"], clip["id"], job["revision"], 0, False)


def test_exact_file_approval_and_clip_only_export_guards(prepared, monkeypatch):
    store, job = prepared
    job = keep(store, job)
    clip_id = job["clips"][0]["id"]
    final = artifact(store, job, clip_id)
    episode = artifact(store, job, "episode")
    sample = artifact(store, job, clip_id, True)
    monkeypatch.setattr(media, "probe", lambda path: probe_for())
    with pytest.raises(ValueError, match="exact final"):
        reels.decide(store, job["id"], clip_id, job["revision"], 0, episode["id"], "approved")
    with pytest.raises(ValueError, match="sample"):
        reels.decide(store, job["id"], clip_id, job["revision"], 0, sample["id"], "approved")
    with pytest.raises(ValueError, match="explicitly approve"):
        reels.export_clip(store, job["id"], clip_id, job["revision"], 0, final["id"])
    task = store.enqueue(job["id"], "render", {})
    with pytest.raises(Conflict, match="active work"):
        reels.decide(store, job["id"], clip_id, job["revision"], 0, final["id"], "approved")
    store.finish(task, "succeeded")
    reels.decide(store, job["id"], clip_id, job["revision"], 0, final["id"], "approved", "Watched")
    assert reels.inbox(store)["items"][0]["status"] == "approved · ready for local export"
    assert store.artifact(episode["id"])["decision"] == "needs review"
    assert store.artifact(sample["id"])["decision"] == "needs review"
    result = reels.export_clip(store, job["id"], clip_id, job["revision"], 0, final["id"])
    movie = reels.exported_file(store, job["id"], clip_id, result["export_id"])
    assert movie.is_file() and len(list(movie.parent.glob("*.mp4"))) == 1
    receipt = json.loads((movie.parent / "review.json").read_text())
    assert receipt["artifact"]["id"] == final["id"]
    assert receipt["clip_id"] == clip_id
    job = reels.edit_clip(store, job["id"], job["revision"], clip_id=clip_id, end_us=35_000_000)
    assert reels.inbox(store)["items"][0]["status"] == "stale final · render again"
    with pytest.raises(Conflict, match="stale"):
        reels.export_clip(store, job["id"], clip_id, job["revision"], 0, final["id"])
    assert store.artifact(final["id"])["history"][0]["note"] == "Watched"


def test_fake_landscape_and_corrupt_files_cannot_be_approved(prepared, monkeypatch):
    store, job = prepared
    job = keep(store, job)
    clip_id = job["clips"][0]["id"]
    final = artifact(store, job, clip_id)
    with pytest.raises(ValueError, match="signature"):
        reels.decide(store, job["id"], clip_id, job["revision"], 0, final["id"], "approved")
    landscape = probe_for()
    landscape["streams"][0].update(width=1920, height=1080)
    monkeypatch.setattr(media, "probe", lambda path: landscape)
    with pytest.raises(ValueError, match="profile"):
        reels.decide(store, job["id"], clip_id, job["revision"], 0, final["id"], "approved")
    movie = store.verified_dir(final) / "video.mp4"
    movie.write_bytes(b"changed")
    with pytest.raises(ValueError, match="corrupt"):
        reels.decide(store, job["id"], clip_id, job["revision"], 0, final["id"], "approved")


def client_for(store):
    app = FastAPI()
    app.include_router(reels_router(store))

    @app.exception_handler(ValueError)
    async def invalid(request: Request, error):
        return JSONResponse({"detail": str(error)}, status_code=409 if isinstance(error, Conflict) else 400)

    @app.exception_handler(KeyError)
    async def missing(request: Request, error):
        return JSONResponse({"detail": str(error)}, status_code=404)
    return TestClient(app)


def test_routes_editor_shape_validation_and_lightweight_paginated_inbox(prepared, monkeypatch):
    store, job = prepared
    client = client_for(store)
    assert client.get(f"/api/jobs/{job['id']}/reels").json()["clips"] == []
    assert store.get(job["id"])["revision"] == job["revision"]
    response = client.post(f"/api/jobs/{job['id']}/reels/pick",
                           json={"revision": 0, "start_us": 0, "end_us": 30_000_000, "title": "Hook"})
    assert response.status_code == 200
    result = response.json()
    assert "history" not in result and "tasks" in result and "artifacts" in result
    assert len(result["clips"]) == 1
    assert client.post(f"/api/jobs/{job['id']}/reels/pick",
                       json={"revision": 0, "start_us": 0, "end_us": 30_000_000, "title": "Old"}).status_code == 409
    assert client.post(f"/api/jobs/{job['id']}/reels/{result['clips'][0]['id']}/render",
                       json={"revision": 1, "sample": True}).status_code == 422
    assert client.get("/api/reels?limit=101").status_code == 422
    monkeypatch.setattr(store, "list", lambda: pytest.fail("Inbox must not load job histories"))
    monkeypatch.setattr(store, "get", lambda job_id: pytest.fail("Inbox must not load full jobs"))
    inbox = client.get("/api/reels?limit=1").json()
    assert inbox["items"][0]["job_id"] == job["id"]
    assert inbox["items"][0]["hook"] == "Hook" and inbox["items"][0]["status"] == "kept"
    assert inbox["next_offset"] is None


@pytest.mark.integration
def test_actual_encoded_vertical_sample_final_and_independent_local_export(prepared):
    """Run existing worker/render adapters, then independently approve/export the clip."""
    from rss2vid_local.worker import run_task
    try:
        tools = media.capabilities()
    except ValueError as error:
        pytest.skip(str(error))
    store, job = prepared
    source = store.job_dir(job["id"]) / "synthetic.wav"
    media.command(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i",
                   "sine=frequency=330:sample_rate=48000:duration=16", "-c:a", "pcm_s16le", str(source)])
    job.update(duration_us=16_000_000, source_hash=file_hash(source),
               tool_signature=json.dumps(tools, sort_keys=True),
               cues=[Cue(start_us=0, end_us=15_000_000, text="This is entirely synthetic audio.").model_dump()])
    store.save_pipeline(job)
    job = keep(store, store.get(job["id"]), end=15_000_000)
    clip_id = job["clips"][0]["id"]
    for sample in (True, False):
        reels.request_render(store, job["id"], clip_id, job["revision"], 0, sample)
        task = store.claim()
        assert task["kind"] == "render"
        run_task(store.root, task["id"])
        assert store.tasks(job["id"])[0]["status"] == "succeeded"
    artifacts = store.artifacts(job["id"])
    assert len(artifacts) == 2 and all(value["snapshot"]["output_id"] == clip_id for value in artifacts)
    sample = next(value for value in artifacts if value["sample"])
    final = next(value for value in artifacts if not value["sample"])
    for value, width, height in ((sample, 540, 960), (final, 1080, 1920)):
        movie = store.verified_dir(value) / "video.mp4"
        media.validate_rendered_streams(media.probe(movie), width, height,
                                       (value["snapshot"]["end_us"] - value["snapshot"]["start_us"]) / 1e6)
    with pytest.raises(ValueError, match="explicitly approve"):
        reels.export_clip(store, job["id"], clip_id, job["revision"], 0, final["id"])
    reels.decide(store, job["id"], clip_id, job["revision"], 0, final["id"], "approved")
    exported = reels.export_clip(store, job["id"], clip_id, job["revision"], 0, final["id"])
    downloaded = client_for(store).get(exported["download_url"])
    assert downloaded.status_code == 200 and downloaded.content == (store.verified_dir(final) / "video.mp4").read_bytes()
    assert not any(value["snapshot"]["output_id"] == "episode" for value in store.artifacts(job["id"]))
