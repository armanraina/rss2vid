import json
import sys
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from rss2vid_local import batch as module
from rss2vid_local.api import create_app
from rss2vid_local.batch import Batch
from rss2vid_local.intake import parse_feed
from rss2vid_local.models import file_hash
from rss2vid_local.pipeline import snapshot
from rss2vid_local.store import Conflict, Store
from rss2vid_local.worker import run_task

FEED = "https://example.org/podcast"
CHANNEL = "fixture-channel"
PROOF = "opaque-fixture-consent"
DAY = 86400


def episode(guid, day=1, url=None, dated=True, ambiguous=False):
    enclosure = url or f"https://example.org/{guid}.mp3"
    extra = '<enclosure url="https://example.org/other.mp3" type="audio/mpeg"/>' if ambiguous else ""
    date = f"<pubDate>{day:02d} Jan 2026 10:00:00 GMT</pubDate>" if dated else ""
    return (f'<item><guid isPermaLink="false">{guid}</guid><title>{guid} episode</title>{date}'
            f'<enclosure url="{enclosure}" type="audio/mpeg"/>{extra}</item>')


@pytest.fixture
def env(tmp_path, monkeypatch):
    store = Store(tmp_path)
    batch = Batch(store)
    fixture = SimpleNamespace(items=[episode("baseline")], now=1767265200, revision=3, rights=True,
                              transfers=[], renders=[], fetched=[], authorize=[], revoked=False)

    def load(feed, root):
        assert root == tmp_path
        fixture.fetched.append(feed)
        return parse_feed(("<rss version=\"2.0\"><channel><title>Fixture</title>" +
                           "".join(fixture.items) + "</channel></rss>").encode(), feed)

    def authorize(st, feed, channel, kids):
        assert st.root == tmp_path
        fixture.authorize.append((feed, channel, kids))
        if channel != CHANNEL:
            raise ValueError("Selected channel is not connected")
        return PROOF

    def prepare(st, job_id, progress):
        fixture.renders.append(job_id)
        job = st.get(job_id)
        job.update(source="fixture.wav", source_hash="fixture", duration_us=3_000_000)
        st.save_pipeline(job)
        snap = snapshot(st.get(job_id), "episode", False)
        directory = st.job_dir(job_id) / "outputs" / "fixture"
        directory.mkdir(parents=True, exist_ok=True)
        video = directory / "video.mp4"
        video.write_bytes(b"fixture video")
        progress(.8, "Fixture render")
        return st.add_artifact(job_id, snap, directory, {"video.mp4": file_hash(video)})

    def upload(st, artifact_id, proof, still_enabled, progress):
        assert proof == PROOF and still_enabled()
        artifact = st.artifact(artifact_id)
        assert not artifact["stale"] and not artifact["sample"] and artifact["decision"] == "needs review"
        st.verified_dir(artifact)
        if fixture.revoked:
            raise ValueError("Channel disconnected; reconnect before retrying")
        fixture.transfers.append(artifact_id)
        return {"id": "local-" + artifact_id, "status": "uploaded", "video_id": "remote-video-id",
                "uri": "https://example.test/secret-session", "confirmation_token": "fixture-confirmation"}

    monkeypatch.setattr(module, "time", SimpleNamespace(time=lambda: fixture.now))
    monkeypatch.setattr(module, "load_feed", load)
    def revision(st, feed):
        if not fixture.rights:
            raise ValueError("Confirm show profile rights")
        return fixture.revision
    monkeypatch.setattr(module, "profile_revision", revision)
    monkeypatch.setattr(module, "prepare", prepare)
    monkeypatch.setattr(module, "authorize", authorize)
    monkeypatch.setattr(module, "transfer", upload)
    fixture.store, fixture.batch, fixture.load = store, batch, load
    return fixture


def enroll(env):
    return env.batch.enable(FEED, CHANNEL, False, True, True, "en")


def restart_drain(env):
    # Reopen SQLite each iteration. Only the media pipeline and remote account are fixtures.
    for _ in range(50):
        store = Store(env.store.root)
        work = store.claim(batch_only=True)
        if work:
            run_task(store.root, work["id"])
        elif not Batch(store).advance():
            return
    pytest.fail("Queue failed to drain")


def test_baseline_age_enclosure_aliases_reorder_restarts_and_dedup(env):
    assert enroll(env) == {"baselined": 1}
    assert env.authorize == [(FEED, CHANNEL, False)]
    assert env.batch.scan()[0]["queued"] == 0
    env.now += DAY * 3
    env.items = [episode("new", 3), episode("old-unlisted"), episode("undated", dated=False),
                 episode("ambiguous", 3, ambiguous=True),
                 episode("different-guid", 3, url="https://example.org/baseline.mp3"), episode("future", 7)]
    assert env.batch.scan() == [{"feed": FEED, "queued": 1}]
    env.items.reverse()
    assert Batch(Store(env.store.root)).scan()[0]["queued"] == 0
    restart_drain(env)
    restart_drain(env)
    state = env.batch.state()
    assert len(env.transfers) == len(env.renders) == 1
    completed, = [i for i in state["items"] if i["status"] == "complete"]
    assert completed["transfer_id"] == "local-" + env.transfers[0] and completed["title"] == "new episode"
    assert completed["transfer_status"] == "uploaded"
    with env.store.connection() as db:
        rows = [dict(row) for row in db.execute("SELECT * FROM batch_items")]
    for private_data in ("video_id", "remote-video-id", "secret-session", "fixture-confirmation"):
        assert private_data not in json.dumps(rows) and private_data not in json.dumps(state)
    assert {i["title"] for i in state["items"] if i["status"] == "skipped"} == {
        "old-unlisted episode", "undated episode", "ambiguous episode"}
    assert PROOF not in json.dumps(state)
    with pytest.raises(ValueError, match="No approved"):
        env.store.export(completed["job_id"])
    env.now += 4 * DAY
    assert env.batch.scan()[0]["queued"] == 1  # Future-dated items reconsidered only on release.


def test_manual_multiselect_never_uploads_or_becomes_scheduled(env):
    enroll(env)
    env.items = [episode("one", 2), episode("two", 2)]
    eps = env.load(FEED, env.store.root)["episodes"]
    with pytest.raises(ValueError, match="rights"):
        env.batch.queue_manual(eps, False, "en")
    assert env.store.list() == []
    with pytest.raises(ValueError, match="feed"):
        env.batch.queue_manual([eps[0], {**eps[1], "feed": FEED + "2"}], True, "en")
    assert env.store.list() == []
    queued = env.batch.queue_manual(eps, True, "fr")
    assert queued == env.batch.queue_manual(eps, True, "fr")
    assert len({i["job_id"] for i in queued["items"]}) == 2
    env.now += DAY * 2
    assert env.batch.scan()[0]["queued"] == 0
    restart_drain(env)
    assert not env.transfers and len(env.renders) == 2
    assert {j["language"] for j in env.store.list()} == {"fr"}
    assert all(i["artifact_id"] and not i["transfer_id"] for i in env.batch.state()["items"] if i["origin"] == "manual")


def test_disable_between_render_and_transfer_invalidates_old_generation(env):
    enroll(env)
    env.items.append(episode("later", 2))
    env.now += 2 * DAY
    env.batch.scan()
    assert env.batch.advance()
    task = env.store.claim()
    run_task(env.store.root, task["id"])
    assert env.batch.advance()
    private = env.store.claim()
    assert private["kind"] == "batch_private"
    env.batch.disable(FEED)
    assert env.batch.scan() == []
    enroll(env)
    with pytest.raises(ValueError, match="no longer authorized"):
        run_task(env.store.root, private["id"])
    assert env.batch.state()["items"][0]["status"] == "cancelled" and not env.transfers
    with pytest.raises(Conflict):
        env.batch.retry(env.batch.state()["items"][0]["id"])
    assert env.batch.scan()[0]["queued"] == 0


def test_revoked_credentials_and_interrupted_render_require_explicit_retry(env):
    enroll(env)
    env.now += 2 * DAY
    env.items.append(episode("new", 2))
    env.batch.scan()
    env.batch.advance()
    first = env.store.claim()
    env.store.recover(batch_only=True)
    restart_drain(env)
    item, = env.batch.state()["items"]
    assert item["status"] == "failed" and not env.renders and not env.transfers
    with pytest.raises(ValueError, match="no longer belongs"):
        run_task(env.store.root, first["id"])
    env.batch.retry(item["id"])
    env.revoked = True
    with pytest.raises(ValueError, match="disconnected"):
        restart_drain(env)
    restart_drain(env)
    assert env.batch.scan()[0]["queued"] == 0
    failed, = env.batch.state()["items"]
    assert failed["status"] == "failed" and "reconnect" in failed["message"]
    env.revoked = False
    restart_drain(env)
    assert not env.transfers
    env.batch.retry(item["id"])
    restart_drain(env)
    assert len(env.renders) == len(env.transfers) == 1


def test_live_callback_rechecks_consent_between_transfer_chunks(env, monkeypatch):
    enroll(env)
    env.items.append(episode("item", 2))
    env.now += 3 * DAY
    env.batch.scan()

    def revoked_mid_upload(store, artifact, proof, still_enabled, progress):
        assert still_enabled()
        env.batch.disable(FEED)
        assert not still_enabled()
        raise ValueError("Cancelled between chunks")

    monkeypatch.setattr(module, "transfer", revoked_mid_upload)
    with pytest.raises(ValueError, match="between chunks"):
        restart_drain(env)
    assert env.batch.state()["items"][0]["status"] == "cancelled"
    assert not env.transfers


@pytest.mark.parametrize("response", [{"id": "local", "status": "in_progress", "video_id": "remote"},
                                      {"id": "https://example.test/secret-session", "status": "uploaded"}])
def test_unconfirmed_or_invalid_receipt_never_marks_uploaded(env, monkeypatch, response):
    enroll(env)
    env.now += DAY * 2
    env.items.append(episode("receipt", 2))
    env.batch.scan()
    monkeypatch.setattr(module, "transfer", lambda *args: response)
    with pytest.raises(ValueError, match="confirmed local receipt"):
        restart_drain(env)
    restart_drain(env)
    item, = env.batch.state()["items"]
    assert item["status"] == "failed" and item["transfer_id"] is None and item["transfer_status"] is None


def test_unexpected_transfer_exception_and_progress_do_not_echo_response_data(env, monkeypatch, capsys):
    enroll(env)
    env.now += DAY * 2
    env.items.append(episode("error", 2))
    env.batch.scan()
    def broken_transfer(st, artifact, proof, enabled, progress):
        progress(.4, "fixture-secret-session")
        with st.connection() as db:
            assert "fixture-secret-session" not in db.execute(
                "SELECT message FROM tasks WHERE kind='batch_private'").fetchone()["message"]
        raise RuntimeError("fixture-secret-session")
    monkeypatch.setattr(module, "transfer", broken_transfer)
    with pytest.raises(RuntimeError, match="check transfer history"):
        restart_drain(env)
    restart_drain(env)
    assert "fixture-secret-session" not in capsys.readouterr().err
    assert "fixture-secret-session" not in json.dumps(env.batch.state())


def test_existing_queue_drops_remote_reference_without_reuploading(env):
    ep, = env.load(FEED, env.store.root)["episodes"]
    env.batch.queue_manual([ep], True, "en")
    with env.store.connection() as db:
        db.execute("ALTER TABLE batch_items DROP COLUMN transfer_id")
        db.execute("ALTER TABLE batch_items DROP COLUMN transfer_status")
        db.execute("ALTER TABLE batch_items ADD COLUMN video_id TEXT")
        db.execute("UPDATE batch_items SET status='complete',video_id='old-remote-id'")
    restored = Batch(Store(env.store.root))
    item, = restored.state()["items"]
    assert item["status"] == "complete" and item["transfer_id"] is None and not restored.advance()
    with env.store.connection() as db:
        assert "video_id" not in [r["name"] for r in db.execute("PRAGMA table_info(batch_items)")]


def test_scan_failure_and_concurrent_disable_do_not_commit_stale_discoveries(env, monkeypatch):
    enroll(env)
    env.now += 2 * DAY
    env.items.append(episode("missed", 2))
    env.revision += 1
    assert "profile changed" in env.batch.scan()[0]["error"]
    assert "profile changed" in env.batch.state()["feeds"][0]["scan_error"]
    env.revision -= 1
    def disable_during_fetch(feed, root):
        env.batch.disable(feed)
        return env.load(feed, root)
    monkeypatch.setattr(module, "load_feed", disable_during_fetch)
    assert env.batch.scan()[0]["queued"] == 0
    assert env.batch.state()["items"] == []


def test_headless_worker_runs_real_child_processes_and_no_duplicate_transfer(env, tmp_path, monkeypatch):
    from rss2vid_local.daily import scan_once
    enroll(env)
    env.now += DAY * 2
    env.items.append(episode("headless", 2))
    assert env.batch.scan()[0]["queued"] == 1
    item, = env.batch.state()["items"]
    ep = env.load(FEED, tmp_path)["episodes"][-1]
    job = env.store.create(ep, job_id=item["id"])
    module.prepare(env.store, job["id"], lambda *args: None)
    # Child processes start fresh interpreters. Supply only the external pipeline/channel
    # seams; the actual one-shot worker, locking, claim and SQLite reconciliation run unchanged.
    stub = tmp_path / "test-adapters"
    stub.mkdir()
    (stub / "sitecustomize.py").write_text("""
from rss2vid_local import batch
batch.profile_revision = lambda store, feed: 3
batch.prepare = lambda store, job_id, progress: store.artifacts(job_id)[0]
def private(store, artifact_id, proof, still_enabled, progress):
    assert still_enabled() and proof == 'opaque-fixture-consent'
    with (store.root / 'fake-transfer').open('x') as out:
        out.write(artifact_id)
    return {'id': 'fixture-local-receipt', 'status': 'uploaded'}
batch.transfer = private
""", encoding="utf-8")
    import os
    from pathlib import Path
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join((str(stub), str(Path(module.__file__).resolve().parents[1]))))
    assert scan_once(tmp_path) == 0
    assert scan_once(tmp_path) == 0
    final, = Batch(Store(tmp_path)).state()["items"]
    assert final["status"] == "complete" and final["transfer_id"] == "fixture-local-receipt"
    assert (tmp_path / "fake-transfer").read_text() == final["artifact_id"]


def test_only_constrained_companion_hooks_receive_enrollment_and_final_artifact(monkeypatch, tmp_path):
    from unittest.mock import Mock
    store = Store(tmp_path)
    profile, authorize, prepare, transfer = Mock(), Mock(), Mock(), Mock()
    monkeypatch.setitem(sys.modules, "rss2vid_local.profiles", SimpleNamespace(get_show_profile=profile))
    monkeypatch.setitem(sys.modules, "rss2vid_local.youtube", SimpleNamespace(authorize_daily=authorize,
                                                                             upload_daily=transfer))
    monkeypatch.setitem(sys.modules, "rss2vid_local.workflow", SimpleNamespace(prepare_episode=prepare))
    profile.return_value = {"rights_confirmed":False,"revision":3}
    with pytest.raises(ValueError, match="rights"):
        module.profile_revision(store, FEED)
    profile.return_value = {"rights_confirmed":True,"revision":3}
    assert module.profile_revision(store, FEED) == 3
    enabled, progress = Mock(), Mock()
    module.authorize(store, FEED, CHANNEL, False)
    authorize.assert_called_once_with(store, FEED, CHANNEL, False)
    module.prepare(store, "job", progress)
    prepare.assert_called_once_with(store, "job", progress, final=True, model_consent=False)
    module.transfer(store, "artifact", PROOF, enabled, progress)
    transfer.assert_called_once_with(store, "artifact", PROOF, enabled, progress)


def test_enrollment_fail_closed_with_no_partial_baseline(env):
    env.rights = False
    with pytest.raises(ValueError, match="show profile"):
        enroll(env)
    assert not env.authorize
    env.rights = True
    with pytest.raises(ValueError, match="connected"):
        env.batch.enable(FEED, "other-channel", True, True, True, "en")
    with pytest.raises(ValueError, match="Confirm"):
        env.batch.enable(FEED, CHANNEL, True, True, False, "en")
    env.items = []
    with pytest.raises(ValueError, match="No episodes"):
        enroll(env)
    assert env.batch.state() == {"feeds": [], "items": []}


def test_routes_same_origin_strict_consent_no_browser_supplied_proof_or_visibility(env):
    origin = "http://127.0.0.1:8765"
    with TestClient(create_app(env.store.root, start_worker=False), base_url=origin) as client:
        body = {"feed": FEED, "channel": CHANNEL, "made_for_kids": False, "rights_confirmed": True,
                "private_uploads": True}
        assert client.post("/api/batch/enable", json=body).status_code == 403
        client.headers.update({"Origin": origin})
        for invalid in ({"private_uploads": "yes"}, {"proof": PROOF}, {"visibility": "public"}):
            assert client.post("/api/batch/enable", json={**body, **invalid}).status_code == 422
        assert client.post("/api/batch/enable", json=body).json() == {"baselined": 1}
        state = client.get("/api/batch")
        assert state.status_code == 200 and PROOF not in state.text
        eps = env.load(FEED, env.store.root)["episodes"]
        response = client.post("/api/batch", json={"episodes": eps, "rights_confirmed": True})
        assert response.status_code == 200 and response.json()["items"][0]["status"] == "queued"
        assert client.post("/api/batch/disable", json={"feed": FEED}).json() == {"enabled": False}
