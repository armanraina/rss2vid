import json

from fastapi.testclient import TestClient

from rss2vid_local.api import create_app
from rss2vid_local.store import Store


FEED = "https://example.org/progress.xml"


def episode(n):
    return {"feed":FEED,"url":f"https://example.org/{n}.mp3","title":f"Progress {n}","guid":str(n)}


def test_running_render_has_explicit_percent_stage_message_and_measured_eta():
    from rss2vid_local.episode_progress import present
    state = present({"status":"preparing","message":""},
                    {"status":"running","kind":"render","progress":.45,"message":""},
                    timing={"phase":"render","started":1000,"initial_progress":.05},now=1100)
    assert state == {"category":"working","stage":"Rendering video","progress_percent":45,
                     "eta_seconds":138,"queue_position":None,"next_action":"Open progress",
                     "message":"Rendering video"}


def test_queued_work_never_uses_waiting_time_or_old_progress_as_an_eta():
    from rss2vid_local.episode_progress import present
    state = present({"status":"preparing"},
                    {"status":"queued","kind":"render","progress":.45,"message":""},
                    timing={"phase":"render","started":1000,"initial_progress":0},queue_position=3,now=5000)
    assert state["category"] == "working" and state["stage"] == "Queued"
    assert state["queue_position"] == 3 and state["eta_seconds"] is None
    assert state["progress_percent"] is None and state["message"]


def test_new_phase_or_insufficient_progress_has_no_fabricated_eta():
    from rss2vid_local.episode_progress import present
    task = {"status":"running","kind":"workflow","progress":.45,"message":""}
    for timing, now in [
        ({"phase":"transcribe","started":1000,"initial_progress":0},1100),
        ({"phase":"diarize","started":1000,"initial_progress":.45},1100),
        ({"phase":"diarize","started":1000,"initial_progress":0},1001),
    ]:
        state = present({"status":"preparing"},task,phase="diarize",timing=timing,now=now)
        assert state["stage"] == "Grouping voices" and state["eta_seconds"] is None


def test_every_inactive_state_has_a_single_action_and_nonempty_explanation():
    from rss2vid_local.episode_progress import present
    expected = {"new":"needs_you","held":"needs_you","failed":"needs_you",
                "review":"review","ready":"needs_you","uploaded":"done"}
    for status, category in expected.items():
        state = present({"status":status,"message":"","artifact_id":"saved" if status=="review" else None})
        assert state["category"] == category
        assert state["stage"] and state["next_action"] and state["message"]
        assert state["queue_position"] is None and state["eta_seconds"] is None
    downloaded = present({"status":"review","has_transcript":False})
    assert downloaded["category"] == "needs_you"
    assert downloaded["next_action"] == "Continue preparation"


def test_phase_timing_survives_restart_and_resets_on_phase_or_progress_reset(tmp_path):
    store = Store(tmp_path)
    job = store.create(episode(1))
    task = store.enqueue(job["id"],"workflow",{})
    store.claim()
    job["workflow"] = {"phase":"transcribe"}
    store.save_pipeline(job)
    store.progress(task,.2,"Transcribing")
    with store.connection() as db:
        original = dict(db.execute("SELECT * FROM task_progress WHERE task_id=?", (task,)).fetchone())
    assert original["phase"] == "transcribe" and original["initial_progress"] == .2
    store = Store(tmp_path)
    with store.connection() as db:
        assert dict(db.execute("SELECT * FROM task_progress WHERE task_id=?", (task,)).fetchone()) == original
    job["workflow"]["phase"] = "diarize"
    store.save_pipeline(job)
    store.progress(task,.05,"Grouping voices")
    with store.connection() as db:
        changed = dict(db.execute("SELECT * FROM task_progress WHERE task_id=?", (task,)).fetchone())
    assert changed["phase"] == "diarize" and changed["initial_progress"] == .05
    assert changed["started"] >= original["started"]
    store.progress(task,.01,"Restarted voice grouping")
    with store.connection() as db:
        reset = dict(db.execute("SELECT * FROM task_progress WHERE task_id=?", (task,)).fetchone())
    assert reset["initial_progress"] == .01 and reset["started"] >= changed["started"]


def test_projection_metadata_upgrade_preserves_job_documents(tmp_path):
    store = Store(tmp_path)
    job = store.create(episode(1))
    job.update(workflow={"phase":"diarize"},cues=[{"id":"caption","start_us":0,"end_us":1000000,"text":"Hello"}])
    store.save_pipeline(job)
    with store.connection() as db:
        raw = db.execute("SELECT data FROM jobs").fetchone()[0]
        db.execute("UPDATE episode_status SET data=json_remove(data,'$.workflow_phase','$.has_transcript')")
        db.execute("DELETE FROM studio_migrations WHERE name='episode-presentation-v1'")
    store = Store(tmp_path)
    with store.connection() as db:
        assert db.execute("SELECT data FROM jobs").fetchone()[0] == raw
        compact = json.loads(db.execute("SELECT data FROM episode_status").fetchone()[0])
    assert compact["workflow_phase"] == "diarize" and compact["has_transcript"]


def test_library_and_editor_share_progress_and_persisted_queue_order(tmp_path):
    app = create_app(tmp_path,start_worker=False)
    store = app.state.store
    jobs = [store.create(episode(n)) for n in range(3)]
    tasks = [store.enqueue(job["id"],"render",{}) for job in jobs]
    store.claim()
    store.progress(tasks[0],.45,"")
    with TestClient(app,base_url="http://127.0.0.1:8765") as client:
        rows = {row["job_id"]:row for row in client.get("/api/library").json()["episodes"]}
        editor = client.get(f"/api/jobs/{jobs[0]['id']}?editor=true").json()
        assert rows[jobs[0]["id"]]["state"] == editor["state"]
        assert editor["state"]["progress_percent"] == 45 and editor["state"]["message"]
        assert rows[jobs[1]["id"]]["state"]["queue_position"] == 1
        assert rows[jobs[2]["id"]]["state"]["queue_position"] == 2
        assert all(row["state"]["next_action"] and row["state"]["message"] for row in rows.values())
        queued_url = f"/api/jobs/{jobs[2]['id']}?editor=true"
        previous = client.get(queued_url)
        store.cancel(jobs[1]["id"])
        advanced = client.get(queued_url,headers={"If-None-Match":previous.headers["etag"]})
        assert advanced.status_code == 200
        assert advanced.json()["state"]["queue_position"] == 1
