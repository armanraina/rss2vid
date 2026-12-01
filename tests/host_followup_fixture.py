"""Owned loopback fixture: synthetic Store and embeddings, never user data/audio."""
import os
import sys
import time
from pathlib import Path
from threading import Thread

sys.path.insert(0, str(Path.cwd()))

import uvicorn
import psutil
from rss2vid_local import host_followup, host_initialization, voice_matching
from rss2vid_local.api import create_app
from rss2vid_local.profiles import get_show_profile
from rss2vid_local.worker import _run_task
from test_host_followup import FEED, TITLE, analysis, scenario

root = Path(sys.argv[1]).resolve()
if root.parent != (Path.cwd()/".pytest_cache"/"host-followup-e2e").resolve():
    raise ValueError("Fixture data must stay in the project's dedicated evidence directory")
store, hosts, current = scenario(root, references=False)
calls = []
voice_matching.analyze = analysis(hosts, calls)
profile = get_show_profile(store, FEED)
host_initialization.set_recognition(store, FEED, profile["revision"], True)
app = create_app(root, port=8779, start_worker=False)


@app.get("/api/fixture")
def metadata():
    return {"nonce":sys.argv[2], "feed":FEED, "id":current["id"], "title":TITLE,
            "hosts":[{"id":p["id"],"name":p["name"]} for p in hosts]}


@app.post("/api/fixture/advance")
def advance(payload: dict):
    if payload["phase"] == "idle":
        return {"queued":[host_followup.reconcile(store) for _ in range(4)],
                "tasks":store.tasks(current["id"]), "calls":len(calls)}
    task = store.claim()
    expected = "voice-reference" if payload["phase"] == "capture" else "voice-match"
    assert task and task["kind"] == expected
    _run_task(root, task["id"])
    return {"kind":task["kind"], "tasks":store.tasks(current["id"]), "calls":len(calls)}


@app.post("/api/fixture/stop")
def stop(payload: dict):
    assert payload["nonce"] == sys.argv[2]
    server.should_exit = True
    return {"stopping":True}


routes = app.router.routes
fixtures = [route for route in routes if getattr(route,"path","").startswith("/api/fixture")]
routes[:] = fixtures + [route for route in routes if route not in fixtures]
server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=8779, log_level="warning"))
owner = os.getppid()
def watch_owner():
    while psutil.pid_exists(owner):
        time.sleep(.2)
    server.should_exit = True
Thread(target=watch_owner, daemon=True).start()
server.run()
