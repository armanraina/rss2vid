import json
import os
import subprocess
import sys
import time
import traceback
from pathlib import Path

import psutil

from .store import Store


def stop_owned(process: subprocess.Popen):
    if process.poll() is not None:
        return
    try:
        parent = psutil.Process(process.pid)
        children = parent.children(recursive=True)
        for child in children:
            try:
                child.terminate()
            except psutil.NoSuchProcess:
                pass
        parent.terminate()
        _, alive = psutil.wait_procs([*children, parent], timeout=3)
        for child in alive:
            try:
                child.kill()
            except psutil.NoSuchProcess:
                pass
    except psutil.NoSuchProcess:
        pass
    process.wait(timeout=10)


def run_task(root: Path, task_id: str):
    from .intake import MEDIA_LIMIT, stream_download
    from .media import capabilities, probe, render
    from .models import file_hash
    from .pipeline import transcribe
    from .speakers import diarize
    store = Store(root)
    with store.connection() as db:
        task = dict(db.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone())
    job = store.get(task["job_id"])
    progress = lambda value, message: store.progress(task_id, value, message)
    try:
        inputs = json.loads(task["input"])
        if task["kind"] == "download":
            target = store.job_dir(job["id"]) / "source.partial"
            progress(0, "Downloading selected episode")
            details = stream_download(job["episode"]["url"], target, MEDIA_LIMIT, 3600, progress)
            info = probe(target)
            signature = json.dumps(capabilities(), sort_keys=True)
            checksum = file_hash(target)
            name = f"source-{checksum}.audio"
            target.replace(store.job_dir(job["id"]) / name)
            job.update(source=name, source_hash=checksum, duration_us=info["duration_us"],
                       stage="Downloaded", download=details, tool_signature=signature)
            store.save_pipeline(job)
        elif task["kind"] == "transcribe":
            source = store.job_dir(job["id"]) / job["source"]
            if not source.is_file() or file_hash(source) != job["source_hash"]:
                raise ValueError("Source missing/corrupt; retry download explicitly")
            transcribe(store, job, progress)
        elif task["kind"] == "diarize":
            diarize(store, job, progress)
        elif task["kind"] == "render":
            render(store, job, inputs["snapshot"], progress)
        elif task["kind"] == "youtube-upload":
            from .youtube import run_manual
            run_manual(store, inputs["transfer_id"], progress)
        else:
            raise ValueError("Unsupported task")
        store.finish(task_id, "succeeded", "Complete")
    except Exception as error:
        # Unexpected failures are persisted and logged, never converted to success.
        traceback.print_exc()
        store.finish(task_id, "failed", str(error))
        raise


def _work_loop(root: Path, parent_pid: int | None):
    store = Store(root)
    store.recover()
    for job in store.list():
        for manifest in store.job_dir(job["id"]).glob("outputs/*/manifest.json"):
            if manifest.parent.name.endswith(".partial"):
                continue
            data = json.loads(manifest.read_text(encoding="utf-8"))
            from .models import file_hash
            hashes = {**data["hashes"], "manifest.json": file_hash(manifest)}
            if all((manifest.parent / n).is_file() and file_hash(manifest.parent / n) == h
                   for n, h in hashes.items()):
                store.add_artifact(job["id"], data["snapshot"], manifest.parent, hashes)
    while True:
        if parent_pid is not None and not psutil.pid_exists(parent_pid):
            return
        task = store.claim()
        if not task:
            time.sleep(.4)
            continue
        log = store.job_dir(task["job_id"]) / f"task-{task['id']}.log"
        with log.open("w", encoding="utf-8") as output:
            process = subprocess.Popen([sys.executable, "-m", "rss2vid_local.worker",
                                        str(root), task["id"]], stdout=output, stderr=output,
                                       creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
            cancelled = False
            try:
                while process.poll() is None:
                    if parent_pid is not None and not psutil.pid_exists(parent_pid):
                        stop_owned(process)
                        store.finish(task["id"], "interrupted", "Launcher stopped; retry stage")
                        return
                    with store.connection() as db:
                        row = db.execute("SELECT cancel FROM tasks WHERE id=?", (task["id"],)).fetchone()
                        db.execute("UPDATE tasks SET heartbeat=? WHERE id=?", (time.time(), task["id"]))
                    if row["cancel"]:
                        cancelled = True
                        stop_owned(process)
                        store.finish(task["id"], "cancelled", "Cancelled; completed stages preserved")
                        break
                    time.sleep(.3)
                if process.returncode and not cancelled:
                    with store.connection() as db:
                        status = db.execute("SELECT status FROM tasks WHERE id=?", (task["id"],)).fetchone()
                    if status["status"] == "running":
                        store.finish(task["id"], "failed", "Task process exited unexpectedly; see local task log")
            finally:
                stop_owned(process)


def worker(root: Path, parent_pid: int | None = None):
    root.mkdir(parents=True, exist_ok=True)
    lock = (root / "worker.lock").open("a+b")
    began = time.monotonic()
    try:
        if os.name == "nt":
            import msvcrt
            lock.seek(0)
            if lock.read(1) == b"":
                lock.write(b"0")
                lock.flush()
            while True:
                try:
                    lock.seek(0)
                    msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    if time.monotonic() - began > 5:
                        raise ValueError("Another worker owns this data directory")
                    time.sleep(.2)
        else:
            import fcntl
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        _work_loop(root, parent_pid)
    finally:
        lock.close()


if __name__ == "__main__":
    if len(sys.argv) == 3:
        run_task(Path(sys.argv[1]), sys.argv[2])
    elif len(sys.argv) == 4 and sys.argv[2] == "--parent":
        worker(Path(sys.argv[1]), int(sys.argv[3]))
    else:
        worker(Path(sys.argv[1]))
