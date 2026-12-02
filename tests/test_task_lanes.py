import json
import subprocess
import sys
import time
from pathlib import Path
from uuid import uuid4

import pytest

from rss2vid_local.store import Conflict, Store


def job(store, name):
    return store.create({"feed":"https://example.org/feed","url":name,"title":name})


def test_camera_alignment_claims_while_background_refresh_is_running(tmp_path):
    store = Store(tmp_path)
    episode = job(store,"episode")
    refresh = store.enqueue(episode["id"],"transcript-refresh",{})
    assert store.claim(lane="background")["id"] == refresh
    camera = store.enqueue(episode["id"],"camera-align",{"recording_id":"camera"})
    assert store.claim(lane="interactive")["id"] == camera
    assert store.claim(lane="background") is None
    assert store.claim(lane="interactive") is None
    with pytest.raises(Conflict):
        store.enqueue(episode["id"],"render",{})
    with pytest.raises(Conflict):
        store.enqueue(episode["id"],"camera-align",{})


@pytest.mark.parametrize("kind,inputs,expected",[
    ("camera-align",{},"interactive"),
    ("voice-match",{},"interactive"),
    ("voice-match",{"automatic_followup":True},"background"),
    ("voice-reference",{"speaker_id":"guest"},"interactive"),
    ("voice-reference",{"host_setup":True},"background"),
    ("voice-reference",{"automatic_reference_setup":True},"background"),
    ("transcript-refresh",{},"background"),
    ("render",{},"background"),
    ("youtube-upload",{},"background"),
])
def test_claim_lane_matches_execution_lock_classifier(tmp_path, kind, inputs, expected):
    from rss2vid_local.task_lanes import lane
    store = Store(tmp_path)
    item = store.enqueue(job(store,"episode")["id"],kind,inputs)
    assert lane(kind,json.dumps(inputs)) == expected
    other = "background" if expected=="interactive" else "interactive"
    assert store.claim(lane=other) is None
    assert store.claim(lane=expected)["id"] == item


def test_each_lane_has_one_slot_and_an_independent_queue_position(tmp_path):
    from rss2vid_local.episode_progress import context
    store = Store(tmp_path)
    tasks = [store.enqueue(job(store,str(index))["id"],kind,{})
             for index,kind in enumerate(("render","render","camera-align","voice-match"))]
    with store.connection() as db:
        positions = context(db)[3]
    assert [positions[task] for task in tasks] == [1,2,1,2]
    assert store.claim(lane="background")["id"] == tasks[0]
    assert store.claim(lane="background") is None
    assert store.claim(lane="interactive")["id"] == tasks[2]
    assert store.claim(lane="interactive") is None
    store.finish(tasks[0],"succeeded")
    assert store.claim(lane="background")["id"] == tasks[1]


def test_restart_continues_computation_but_never_manually_authorized_transfer(tmp_path):
    store = Store(tmp_path)
    refresh = store.enqueue(job(store,"refresh")["id"],"transcript-refresh",{})
    assert store.claim()["id"] == refresh
    upload = store.enqueue(job(store,"upload")["id"],"youtube-upload",{})
    assert store.claim()["id"] == upload
    store.recover()
    with store.connection() as db:
        states = dict(db.execute("SELECT id,status FROM tasks"))
    assert states[refresh] == "queued"
    assert states[upload] == "interrupted"
    assert store.claim(lane="background")["id"] == refresh


def test_camera_refresh_exception_does_not_allow_source_or_render_races(tmp_path):
    store = Store(tmp_path)
    episode = job(store,"episode")
    store.enqueue(episode["id"],"render",{})
    with pytest.raises(Conflict):
        store.enqueue(episode["id"],"camera-align",{})


def wait_for(path):
    deadline = time.monotonic()+15
    while not path.exists():
        if time.monotonic()>deadline:
            pytest.fail(f"Worker did not create {path.name}")
        time.sleep(.05)


def start_worker(root, nonce, *args):
    output = (root/f"supervisor-{uuid4().hex}.log").open("w",encoding="utf-8")
    process = subprocess.Popen([sys.executable,str(Path(__file__).with_name("worker_lanes_fixture.py")),
                                str(root),nonce,*args],stdout=output,stderr=output)
    return process,output


def stop_worker(root, process, output):
    from rss2vid_local.worker import stop_owned
    (root/"stop").touch()
    try:
        process.wait(timeout=15)
    finally:
        stop_owned(process)
        output.close()
    assert process.returncode==0,Path(output.name).read_text(encoding="utf-8")


def test_real_supervisor_runs_camera_before_a_blocked_refresh_finishes_and_preserves_cancel(tmp_path):
    store = Store(tmp_path)
    nonce = uuid4().hex
    (tmp_path/".worker-lanes-fixture").write_text(nonce)
    refresh_job = job(store,"refresh")
    refresh = store.enqueue(refresh_job["id"],"transcript-refresh",{})
    process,output = start_worker(tmp_path,nonce)
    try:
        wait_for(tmp_path/f"{refresh}.started")
        (tmp_path/"hold-interactive").touch()
        camera_job = job(store,"camera")
        camera = store.enqueue(camera_job["id"],"camera-align",{})
        wait_for(tmp_path/f"{camera}.started")
        assert store.tasks(refresh_job["id"])[0]["status"]=="running"
        store.cancel(camera_job["id"])
        deadline = time.monotonic()+10
        while store.tasks(camera_job["id"])[0]["status"]!="cancelled" and time.monotonic()<deadline:
            time.sleep(.05)
        assert store.tasks(camera_job["id"])[0]["status"]=="cancelled"
        assert store.tasks(refresh_job["id"])[0]["status"]=="running"
    finally:
        stop_worker(tmp_path,process,output)
    assert store.tasks(refresh_job["id"])[0]["status"]=="queued"
    assert store.tasks(camera_job["id"])[0]["status"]=="cancelled"


def test_replacement_supervisor_waits_for_interactive_orphan_lock_before_recovery(tmp_path):
    store = Store(tmp_path)
    nonce = uuid4().hex
    (tmp_path/".worker-lanes-fixture").write_text(nonce)
    (tmp_path/"hold-interactive").touch()
    camera_job = job(store,"camera")
    camera = store.enqueue(camera_job["id"],"camera-align",{})
    assert store.claim(lane="interactive")["id"]==camera
    orphan,orphan_log = start_worker(tmp_path,nonce,camera)
    supervisor = output = None
    try:
        wait_for(tmp_path/f"{camera}.started")
        refresh_job = job(store,"refresh")
        refresh = store.enqueue(refresh_job["id"],"transcript-refresh",{})
        supervisor,output = start_worker(tmp_path,nonce)
        wait_for(tmp_path/"supervisor.ready")
        time.sleep(.5)
        assert store.tasks(camera_job["id"])[0]["status"]=="running"
        assert not (tmp_path/f"{refresh}.started").exists()
        (tmp_path/"release-interactive").touch()
        orphan.wait(timeout=10)
        assert orphan.returncode==0
        wait_for(tmp_path/f"{refresh}.started")
    finally:
        (tmp_path/"release-interactive").touch()
        if supervisor:
            stop_worker(tmp_path,supervisor,output)
        from rss2vid_local.worker import stop_owned
        stop_owned(orphan)
        orphan_log.close()


def test_worker_startup_does_not_rehash_already_recorded_video_files(tmp_path, monkeypatch):
    from rss2vid_local import worker
    from rss2vid_local.models import file_hash
    from rss2vid_local.pipeline import snapshot
    store = Store(tmp_path)
    episode = job(store,"recorded")
    episode.update(source_hash="fixture",duration_us=1_000_000)
    store.save_pipeline(episode)
    directory = store.job_dir(episode["id"])/"outputs"/"recorded"
    directory.mkdir(parents=True)
    (directory/"video.mp4").write_bytes(b"recorded video")
    snap = snapshot(store.get(episode["id"]),"episode",False)
    hashes = {"video.mp4":file_hash(directory/"video.mp4")}
    (directory/"manifest.json").write_text(json.dumps({"snapshot":snap,"hashes":hashes}))
    store.add_artifact(episode["id"],snap,directory,{**hashes,"manifest.json":file_hash(directory/"manifest.json")})
    class StopLoop(Exception):
        pass
    def claim(*args, **kwargs):
        raise StopLoop
    def unnecessary_hash(*args):
        pytest.fail("A known video must be verified on review/transfer, not rehashed at worker startup")
    monkeypatch.setattr(Store,"claim",claim)
    monkeypatch.setattr("rss2vid_local.models.file_hash",unnecessary_hash)
    with pytest.raises(StopLoop):
        worker._work_loop(tmp_path,None)
