import json
import os
import wave

import numpy as np
import pytest
from fastapi.testclient import TestClient

from rss2vid_local import episode_audio as audio, episode_audio_routes
from rss2vid_local.api import create_app
from rss2vid_local.catalog import remember
from rss2vid_local.library import library
from rss2vid_local.models import Clip, Cue, digest, file_hash
from rss2vid_local.pipeline import snapshot
from rss2vid_local.store import Conflict, Store


FEED = "https://example.org/override/feed"
ORIGIN = "http://127.0.0.1:19868"


def wav(path, seconds, hz):
    with wave.open(str(path), "wb") as w:
        w.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        t = np.arange(16000 * seconds) / 16000
        w.writeframes((np.sin(t * hz * 2 * np.pi) * 12000).astype("<i2").tobytes())
    return path


def episodes(store):
    eps = [{"feed": FEED, "guid": f"guid-{i}", "title": "The same episode title",
            "url": f"https://example.org/fixture-{i}.mp3", "rss_duration_us": n * 1_000_000}
           for i, n in enumerate((16, 25))]
    remember(store, FEED, {"episodes": eps})
    return eps


def prepared(store, ep):
    job = store.create(ep)
    original = wav(store.job_dir(job["id"]) / "original.wav", 25, 300)
    cue = Cue(start_us=1_000_000, end_us=2_000_000, text="Manually edited feed transcript.").model_dump()
    clip = Clip(start_us=1_000_000, end_us=17_000_000, title="Manual feed clip").model_dump()
    job.update(source=original.name, source_hash=file_hash(original), duration_us=25_000_000, stage="Editable",
               transcript_revision=3, cues=[cue], clips=[clip], asr={"raw": "feed-raw.json"},
               history=[{"transcript_revision": 2, "cues": []}], download={"bytes": original.stat().st_size},
               tool_signature=json.dumps({"tool": "test"}, sort_keys=True))
    store.save_pipeline(job)
    return store.get(job["id"])


def approved(store, job, output):
    snap = snapshot(job, output, False)
    directory = store.job_dir(job["id"]) / "outputs" / digest(snap)
    directory.mkdir(parents=True)
    movie = directory / "video.mp4"
    movie.write_bytes(b"synthetic stand-in " + digest(snap).encode())
    artifact = store.add_artifact(job["id"], snap, directory, {"video.mp4": file_hash(movie)})
    store.decide(artifact["id"], "approved", "Synthetic review")
    return artifact["id"]


@pytest.fixture
def light_tools(monkeypatch):
    def info(path):
        with wave.open(str(path), "rb") as w:
            return {"duration_us": round(w.getnframes() / w.getframerate() * 1e6), "streams":[{"codec_type":"audio"}]}
    monkeypatch.setattr(audio, "probe", info)
    monkeypatch.setattr(audio, "capabilities", lambda: {"tool": "test"})


def test_confirm_specific_episode_restore_timed_edits_and_reopen_saved_import(tmp_path, monkeypatch, light_tools):
    app = create_app(tmp_path / "studio", port=19868, start_worker=False)
    s = app.state.store
    eps = episodes(s)
    other = prepared(s, eps[0])
    client = TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN}, client=("127.0.0.1", 48000))
    entry = next(r for r in library(s,FEED)["episodes"] if r["job_id"] is None)
    opened = client.post("/api/library/open-episode", json={"feed":FEED, "identity":entry["identity"]}).json()["job_id"]
    assert not s.tasks(opened)
    job = prepared(s, eps[1])
    job["unclustered_decisions"] = [{"speaker_id":"a"*32,"start_us":1_000_000,"end_us":2_000_000}]
    s.save_pipeline(job)
    assert opened == job["id"] and opened != other["id"]
    path = f"/api/jobs/{opened}/audio-source"
    regular, reel = (approved(s, job, output) for output in ("episode",job["clips"][0]["id"]))
    export = s.export(opened, artifact_id=regular)
    receipt = (export / "review.json").read_bytes()
    replacement = wav(tmp_path / "Synthetic alternative.wav", 9, 900)
    monkeypatch.setattr(episode_audio_routes, "pick_file", lambda **_: replacement)
    rev = {"revision": job["revision"]}
    assert client.post(path + "/pick", headers={"Origin":"https://bad.example"}, json=rev).status_code == 403
    assert client.post(path + "/pick", json={**rev, "path": str(replacement)}).status_code == 422
    choice = client.post(path + "/pick", json=rev).json()
    assert not choice["same_audio"] and choice["duration_us"] == 9_000_000 and str(tmp_path) not in str(choice)
    assert s.get(opened)["source_hash"] == job["source_hash"] and not s.artifact(regular)["stale"]
    assert client.post(f"/api/jobs/{other['id']}/audio-source/apply", json={**rev, "token":choice["token"]}).status_code == 409
    changed = client.post(path + "/apply", json={**rev, "token":choice["token"]}).json()
    assert changed["mode"] == "local" and changed["feed"]["duration_us"] == 25_000_000
    assert changed["current"] == {"name":replacement.name, "duration_us":9_000_000}
    assert client.get(f"/api/jobs/{opened}/source?version={job['source_hash']}").status_code == 409
    body = replacement.read_bytes()
    replacement.unlink()
    assert client.get(f"/api/jobs/{opened}/source").content == body
    current = s.get(opened)
    assert not current["cues"] and not current["clips"] and not current.get("asr") and not current["history"]
    assert not current.get("unclustered_decisions")
    assert not s.tasks(opened) and s.get(other["id"])["source_hash"] == other["source_hash"]
    assert all(s.artifact(key)["stale"] for key in (regular,reel))
    assert client.post(f"/api/library/jobs/{opened}/export", json={"artifact_id":regular}).status_code == 400
    assert (export / "review.json").read_bytes() == receipt
    edited = s.edit(opened, current["revision"], {"cues":[Cue(start_us=0,end_us=600_000,text="Local manual edit.").model_dump()]})
    restored = client.post(path + "/restore", json={"revision":edited["revision"]}).json()
    assert restored["mode"] == "feed" and restored["saved"][0]["name"] == "Synthetic alternative.wav"
    recovered = Store(s.root).get(opened)
    for field in ("source","source_hash","duration_us","cues","clips","asr","history","download","episode","unclustered_decisions"):
        assert recovered[field] == job[field]
    assert recovered["transcript_revision"] > edited["transcript_revision"]
    for key in (regular,reel):
        assert not s.artifact(key)["stale"] and s.artifact(key)["decision"] == "approved"
    pick = client.post(path + "/saved", json={"revision":recovered["revision"],"source_hash":edited["source_hash"]}).json()
    assert pick["recovers_edits"] and not pick["same_audio"]
    assert client.post(path + "/apply", json={"revision":recovered["revision"],"token":pick["token"]}).status_code == 200
    assert s.get(opened)["cues"] == edited["cues"]
    assert client.get(f"/api/jobs/{opened}/source").content == body


def test_identical_source_preserves_approval_and_repair_never_falls_back(tmp_path, light_tools):
    s = Store(tmp_path / "studio")
    job = prepared(s, episodes(s)[0])
    key = approved(s, job, "episode")
    original = s.job_dir(job["id"]) / job["source"]
    same = tmp_path / "same recording.wav"
    same.write_bytes(original.read_bytes())
    choose = lambda: audio.inspect_file(s, job["id"], s.get(job["id"])["revision"], same)
    def use():
        pick = choose()
        assert pick["same_audio"]
        return audio.apply(s, job["id"], pick["revision"], pick)
    use()
    current = s.get(job["id"])
    managed = s.job_dir(job["id"]) / current["source"]
    assert current["transcript_revision"] == job["transcript_revision"] and current["history"] == job["history"]
    assert not s.artifact(key)["stale"]
    managed.unlink()
    assert audio.status(Store(s.root), job["id"])["issue"] and s.artifact(key)["stale"]
    from rss2vid_local.workflow import download_source
    with pytest.raises(ValueError, match="no download"):
        download_source(s, s.get(job["id"]), lambda *_:None)
    use()
    assert not s.artifact(key)["stale"]
    managed.write_bytes(b"corrupt")
    assert s.artifact(key)["stale"]
    use()
    audio.restore(s, job["id"], s.get(job["id"])["revision"])
    assert not s.artifact(key)["stale"] and s.get(job["id"])["cues"] == job["cues"]


def test_rejects_changed_selection_duplicate_work_and_pending_transfers(tmp_path, light_tools):
    from rss2vid_local.batch import Batch
    from rss2vid_local.youtube_account import Accounts
    s = Store(tmp_path / "studio")
    ep = episodes(s)[1]
    job = prepared(s, ep)
    alternative = wav(tmp_path / "alternative.wav", 16, 550)
    pick = audio.inspect_file(s, job["id"], job["revision"], alternative)
    rev = job["revision"]
    def apply():
        return audio.apply(s, job["id"], rev, pick)
    old_mtime = alternative.stat().st_mtime_ns
    wav(alternative, 16, 880)
    os.utime(alternative, ns=(old_mtime, old_mtime))
    with pytest.raises(ValueError, match="changed"):
        apply()
    pick = audio.inspect_file(s, job["id"], rev, alternative)
    task = s.enqueue(job["id"], "transcribe", {})
    with pytest.raises(Conflict, match="queued"):
        apply()
    s.finish(task, "failed")
    queue = Batch(s)
    item = queue.queue_manual([ep], True, "en")["items"][0]
    with pytest.raises(Conflict, match="batch"):
        apply()
    queue.cancel_job(job["id"])
    Accounts(s, None)
    key = approved(s, job, "episode")
    with s.connection() as db:
        db.execute("INSERT INTO youtube_transfers(id,dedup,artifact_id,generation,status,total) VALUES('t','d',?,'g','paused',12)", (key,))
    with pytest.raises(Conflict, match="pending transfer"):
        apply()
    with s.connection() as db:
        assert db.execute("SELECT status FROM youtube_transfers WHERE id='t'").fetchone()[0] == "paused"
        db.execute("UPDATE youtube_transfers SET status='manual_only' WHERE id='t'")
    assert apply()["mode"] == "local"
    assert s.tasks(job["id"])[0]["id"] == task and s.tasks(job["id"])[0]["status"] == "failed"
    with pytest.raises(Conflict, match="timeline"):
        s.enqueue(job["id"], "transcribe", {"source_epoch":0})
    with pytest.raises(Conflict, match="Reload"):
        apply()


def test_first_real_feed_download_recovers_identical_import_without_reanalysis(tmp_path, light_tools, monkeypatch):
    import shutil
    from rss2vid_local import workflow
    s = Store(tmp_path / "studio")
    job = s.create(episodes(s)[0])
    local = wav(tmp_path / "before-first-feed-download.wav", 9, 510)
    picked = audio.inspect_file(s, job["id"], job["revision"], local)
    audio.apply(s, job["id"], job["revision"], picked)
    current = s.get(job["id"])
    edited = s.edit(job["id"], current["revision"], {"cues":[Cue(start_us=0,end_us=600_000,text="Preserve me.").model_dump()]})
    edited["diarization"] = {"raw":"synthetic"}
    s.save_pipeline(edited)
    assert audio.restore(s, job["id"], edited["revision"])["mode"] == "feed"
    assert not s.get(job["id"])["source"] and not s.tasks(job["id"])
    def download(url, path, *args):
        assert url == job["episode"]["url"]
        shutil.copyfile(local, path)
        return {"bytes": path.stat().st_size}
    monkeypatch.setattr(workflow, "stream_download", download)
    monkeypatch.setattr(workflow, "probe", audio.probe)
    monkeypatch.setattr(workflow, "capabilities", audio.capabilities)
    monkeypatch.setattr(workflow, "render", lambda store,job,snap,progress: {"cues":snap["cues"]})
    result = workflow.prepare_episode(s, job["id"], lambda *_:None, model_consent=False)
    assert result["cues"][0]["text"] == "Preserve me."
    assert audio.status(s, job["id"])["mode"] == "feed" and s.get(job["id"])["cues"] == edited["cues"]


def test_refuses_playlist_oversize_and_cross_job_saved_hash(tmp_path, monkeypatch):
    s = Store(tmp_path / "studio")
    j1, j2 = [s.create(ep) for ep in episodes(s)]
    path = tmp_path / "invalid.mp3"
    path.write_text("#EXTM3U\nhttps://example.org/other\n", encoding="ascii")
    with pytest.raises(ValueError, match="not a readable"):
        audio.inspect_file(s, j1["id"], 0, path)
    monkeypatch.setattr(audio, "MEDIA_LIMIT", 512)
    path.write_bytes(bytes(513))
    with pytest.raises(ValueError, match="1 GiB"):
        audio.inspect_file(s, j1["id"], 0, path)
    with pytest.raises(KeyError, match="this episode"):
        audio.inspect_saved(s, j2["id"], 0, "0" * 64)


def test_missing_feed_cache_restores_choice_not_unverified_timestamps(tmp_path, light_tools, monkeypatch):
    from rss2vid_local import workflow
    s = Store(tmp_path / "studio")
    job = prepared(s, episodes(s)[0])
    feed = s.job_dir(job["id"]) / job["source"]
    original = feed.read_bytes()
    local = wav(tmp_path / "short.wav", 9, 510)
    picked = audio.inspect_file(s, job["id"], job["revision"], local)
    switched = audio.apply(s, job["id"], job["revision"], picked)
    feed.unlink()
    assert audio.restore(s, job["id"], switched["revision"])["mode"] == "feed"
    waiting = s.get(job["id"])
    assert not waiting["source"] and not waiting["cues"] and not s.tasks(job["id"])
    def fetch(url, path, *args):
        path.write_bytes(original)
        return {"bytes":len(original)}
    monkeypatch.setattr(workflow, "stream_download", fetch)
    monkeypatch.setattr(workflow, "probe", audio.probe)
    monkeypatch.setattr(workflow, "capabilities", audio.capabilities)
    workflow.download_source(s, waiting, lambda *_:None)
    assert s.get(job["id"])["cues"] == job["cues"]
