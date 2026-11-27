"""Verify real worker cancellation/restart on a disposable fixture job."""
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

from rss2vid_local.models import digest
from rss2vid_local.pipeline import snapshot
from rss2vid_local.store import Store
from rss2vid_local.worker import stop_owned


def wait_status(store, job_id, task_id, statuses, timeout=30):
    began = time.monotonic()
    while time.monotonic() - began < timeout:
        task = next(t for t in store.tasks(job_id) if t["id"] == task_id)
        if task["status"] in statuses:
            return task
        time.sleep(.1)
    raise AssertionError(f"Task did not reach {statuses}")


def main():
    existing = Store(Path(".rss2vid"))
    evidence = json.loads((existing.root / "verification.json").read_text())
    source_job = existing.get(evidence["job_id"])
    test = Store(existing.root / "worker-verification")
    job = test.create(source_job["episode"])
    job.update({k: source_job[k] for k in ("source", "source_hash", "duration_us", "cues",
                "clips", "brand", "tool_signature", "transcript_revision")})
    job["stage"] = "Editable"
    test.save_pipeline(job)
    shutil.copyfile(existing.job_dir(source_job["id"]) / source_job["source"],
                    test.job_dir(job["id"]) / job["source"])
    process = subprocess.Popen([sys.executable, "-m", "rss2vid_local.worker", str(test.root)])
    try:
        snap = snapshot(job, "episode", True)
        task_id = test.enqueue(job["id"], "render", {"snapshot": snap})
        wait_status(test, job["id"], task_id, {"running"})
        test.cancel(job["id"])
        wait_status(test, job["id"], task_id, {"cancelled"})
        assert test.get(job["id"])["source_hash"] == source_job["source_hash"]
        next_id = test.enqueue(job["id"], "render", {"snapshot": snap})
        wait_status(test, job["id"], next_id, {"running"})
        stop_owned(process)
        process = subprocess.Popen([sys.executable, "-m", "rss2vid_local.worker", str(test.root)])
        wait_status(test, job["id"], next_id, {"interrupted"})
        retry = test.enqueue(job["id"], "render", {"snapshot": snap})
        wait_status(test, job["id"], retry, {"succeeded"}, timeout=60)
        artifacts = [a for a in test.artifacts(job["id"]) if not a["stale"]]
        assert len(artifacts) == 1 and artifacts[0]["key"] == digest(snap)
        assert artifacts[0]["sample"] and artifacts[0]["decision"] == "needs review"
        test.verified_dir(artifacts[0])
        print("Real worker verified: cancellation, interruption, stage retry and validated sample.")
    finally:
        stop_owned(process)


if __name__ == "__main__":
    main()
