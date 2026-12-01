import numpy as np
import pytest

from rss2vid_local import camera, episode_audio
from rss2vid_local.audio import render_input
from rss2vid_local.media import probe, render
from rss2vid_local.models import Clip, Cue, file_hash
from rss2vid_local.pipeline import snapshot
from test_camera_render import decode, fixture
from test_episode_audio import wav


@pytest.mark.integration
def test_override_drives_camera_sync_audition_and_all_three_encoded_soundtracks(tmp_path):
    store, job, video, _ = fixture(tmp_path)
    directory = store.job_dir(job["id"])
    local = (directory / job["source"]).rename(tmp_path / "chosen.mp3")
    feed = wav(directory / "original.wav", 31, 1600)
    job.update(source=feed.name, source_hash=file_hash(feed), duration_us=31_000_000, audio_mode="light")
    store.save_pipeline(job)
    picked = camera.register(store, job["episode"]["feed"], video)
    camera.bind(store, job["episode"]["feed"], picked["suggestions"][0]["identity"], picked["id"])
    choice = episode_audio.inspect_file(store, job["id"], job["revision"], local)
    episode_audio.apply(store, job["id"], job["revision"], choice)
    changed = store.get(job["id"])
    assert 24.9e6 < changed["duration_us"] < 25.1e6
    expected_hash = file_hash(local)
    local.unlink()
    assert changed["source_hash"] == expected_hash
    from rss2vid_local.auditions import audition
    excerpt = audition(changed, directory, 7_000_000, 10_000_000)
    assert np.std(np.frombuffer(excerpt[44:], "<i2")) > 100
    clip = Clip(start_us=5_000_000, end_us=21_000_000, title="Local clip").model_dump()
    saved = store.edit(job["id"], changed["revision"], {"clips":[clip], "cues":[
        Cue(start_us=8_000_000, end_us=10_000_000, text="Local replacement.").model_dump()]})
    camera.measure(store, saved, {"recording_id":picked["id"]}, lambda *_:None)
    saved = store.get(job["id"])
    assert abs(saved["camera"]["alignment"]["offset_us"] + 2_000_000) < 70_000
    assert saved["camera"]["alignment"]["source_hash"] == expected_hash
    selected = directory / saved["source"]
    def samples(p):
        return np.frombuffer(decode(p, ["-map","0:a:0","-ac","1","-ar","16000","-f","f32le"]), dtype="<f4")
    for output in ("episode", "camera", clip["id"]):
        snap = snapshot(saved, output, True, 7_000_000, 3_000_000)
        assert snap["source_hash"] == expected_hash and snap["audio"]["mode"] == "light"
        result = render(store, saved, snap, lambda *_:None)
        path = store.verified_dir(result) / "video.mp4"
        info = probe(path)
        assert [(s["codec_type"], s["codec_name"]) for s in info["streams"]] == [("video","h264"),("audio","aac")]
        assert abs(info["duration_us"] - 3_000_000) <= 35_000
        ref_dir = tmp_path / output
        ref_dir.mkdir()
        reference, _, _ = render_input(selected, ref_dir, snap, saved["duration_us"], lambda *_:None)
        expected = samples(reference)[100:47000]
        actual = samples(path)[100:47000]
        assert np.corrcoef(expected, actual)[0,1] > .99
        assert .95 < np.linalg.norm(actual) / np.linalg.norm(expected) < 1.05
        assert result["provenance"]["audio_source"]["sha256"] == expected_hash
    episode_audio.restore(store, job["id"], saved["revision"])
    assert not store.get(job["id"])["camera"]["alignment"]
    retained, = episode_audio.status(store, job["id"])["saved"]
    rev = store.get(job["id"])["revision"]
    episode_audio.apply(store, job["id"], rev, episode_audio.inspect_saved(store, job["id"], rev, retained["source_hash"]))
    recovered = store.get(job["id"])
    assert recovered["camera"]["alignment"] == saved["camera"]["alignment"]
    assert all(not a["stale"] for a in store.artifacts(job["id"]))
