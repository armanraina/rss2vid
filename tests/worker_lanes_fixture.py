"""Real supervisor/child locks with synthetic, deliberately blocked compute work."""
import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0,str(Path.cwd()))

from rss2vid_local import worker
from rss2vid_local.store import Store
from rss2vid_local.task_lanes import lane

root = Path(sys.argv[1]).resolve()
if (root/".worker-lanes-fixture").read_text()!=sys.argv[2]:
    raise ValueError("This fixture must use its own nonce-bound temporary data")


def compute(root, task_id):
    store = Store(root)
    with store.connection() as db:
        task = dict(db.execute("SELECT * FROM tasks WHERE id=?",(task_id,)).fetchone())
    if task["kind"] not in ("camera-align","transcript-refresh") or task["status"]!="running":
        raise ValueError("Unexpected synthetic task")
    name = lane(task["kind"],task["input"])
    store.progress(task_id,.3,"Synthetic work")
    (root/f"{task_id}.started").write_text(json.dumps({"pid":os.getpid(),"at":time.monotonic()}))
    deadline = time.monotonic()+45
    while (name=="background" or (root/"hold-interactive").exists()) and not (root/f"release-{name}").exists():
        if time.monotonic()>deadline:
            raise TimeoutError("Synthetic task was not released")
        time.sleep(.05)
    store.finish(task_id,"succeeded")


worker._run_task = compute
if len(sys.argv)==4:
    worker.run_task(root,sys.argv[3])
else:
    original_spawn = worker.subprocess.Popen
    def spawn_task(args,**kwargs):
        assert args[1:3]==["-m","rss2vid_local.worker"]
        return original_spawn([sys.executable,__file__,str(root),sys.argv[2],args[-1]],**kwargs)
    worker.subprocess.Popen = spawn_task
    original_alive = worker.psutil.pid_exists
    parent = os.getppid()
    worker.psutil.pid_exists = lambda pid:False if pid==parent and (root/"stop").exists() else original_alive(pid)
    (root/"supervisor.ready").touch()
    worker.worker(root,parent)
