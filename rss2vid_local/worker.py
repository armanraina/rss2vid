import errno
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
    # Survive an abruptly killed supervisor: a replacement worker must not recover/claim
    # while an orphan child is still using the source files or transferring bytes.
    with (root / "worker-task.lock").open("a+b") as lock:
        while not _try_lock(lock):
            time.sleep(.2)
        _run_task(root, task_id)


def _run_task(root: Path, task_id: str):
    from .media import render
    from .models import file_hash
    from .pipeline import transcribe
    from .speakers import diarize
    store = Store(root)
    with store.connection() as db:
        task = dict(db.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone())
    if task["status"] != "running":
        raise ValueError("This task no longer belongs to the running worker")
    job = store.get(task["job_id"])
    progress = lambda value, message: store.progress(task_id, value, message)
    try:
        inputs = json.loads(task["input"])
        automatic_setup = bool(inputs.get("automatic_reference_setup"))
        if task["kind"] == "voice-reference" and inputs.get("host_setup") and not automatic_setup:
            from .host_initialization import enabled
            from .profiles import get_show_profile
            automatic_setup = enabled(get_show_profile(store, job["episode"]["feed"]))
        if (job.get("source_issue") and task["kind"] not in ("batch_render","batch_private","youtube-upload")
                and not (task["kind"]=="voice-reference" and automatic_setup)):
            raise ValueError(job["source_issue"])
        if task["kind"] == "download":
            from .workflow import download_source
            download_source(store, job, progress)
        elif task["kind"] == "workflow":
            from .workflow import prepare_episode
            prepare_episode(store, job["id"], progress, model_consent=inputs.get("model_consent", False))
        elif task["kind"] == "transcribe":
            source = store.job_dir(job["id"]) / job["source"]
            if not source.is_file() or file_hash(source) != job["source_hash"]:
                raise ValueError("Source missing/corrupt; retry download explicitly")
            transcribe(store, job, progress)
        elif task["kind"] == "transcript-refresh":
            from .transcript_refresh import refresh
            if os.name == "nt":
                psutil.Process().nice(psutil.BELOW_NORMAL_PRIORITY_CLASS)
            refresh(store, job, progress)
        elif task["kind"] == "diarize":
            diarize(store, job, progress)
        elif task["kind"] in ("voice-reference","voice-match"):
            from .voice_matching import analyze, run_host_task
            if (inputs["revision"] != job["revision"] and not inputs.get("automatic_host_capture") and
                    not automatic_setup):
                raise ValueError("Episode changed; request the local voice analysis again")
            if inputs.get("host_setup") or inputs.get("host_reuse"):
                run_host_task(store, job, inputs, progress, task_id=task["id"])
            else:
                analyze(store,job,progress,speaker_id=inputs.get("speaker_id") or None,
                        consent=inputs.get("consent",False))
        elif task["kind"] == "camera-align":
            from .camera import measure
            measure(store, job, inputs, progress)
        elif task["kind"] == "render":
            render(store, job, inputs["snapshot"], progress)
            if inputs.get("auto_preview"):
                from .workflow import complete_preview
                complete_preview(store, job["id"], inputs["snapshot"])
        elif task["kind"] in ("batch_render", "batch_private"):
            from .batch import Batch
            Batch(store).execute(task, progress)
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
    if task["kind"] == "voice-reference":
        from .host_followup import reconcile
        reconcile(store, feed=job["episode"]["feed"])


def _work_loop(root: Path, parent_pid: int | None, drain: bool = False):
    from .batch import Batch
    store = Store(root)
    batch = Batch(store)
    with (root / "worker-task.lock").open("a+b") as lock:
        while not _try_lock(lock):
            if parent_pid is not None and not psutil.pid_exists(parent_pid):
                return
            time.sleep(.2)
        store.recover(batch_only=drain)
    with store.connection() as db:
        query = ("SELECT DISTINCT job_id FROM batch_items WHERE status IN ('working','queued') "
                 "AND job_id IS NOT NULL" if drain else "SELECT id FROM jobs")
        job_ids = [r[0] for r in db.execute(query)]
    for job_id in job_ids:
        for manifest in store.job_dir(job_id).glob("outputs/*/manifest.json"):
            if manifest.parent.name.endswith(".partial"):
                continue
            data = json.loads(manifest.read_text(encoding="utf-8"))
            from .models import file_hash
            hashes = {**data["hashes"], "manifest.json": file_hash(manifest)}
            if all((manifest.parent / n).is_file() and file_hash(manifest.parent / n) == h
                   for n, h in hashes.items()):
                store.add_artifact(job_id, data["snapshot"], manifest.parent, hashes)
    last_host_followup = 0
    last_transcript_refresh = 0
    last_was_transcript_refresh = True
    while True:
        if parent_pid is not None and not psutil.pid_exists(parent_pid):
            return
        if not drain:
            from .workflow import reconcile_previews
            from .voice_matching import reconcile_host_captures
            reconcile_host_captures(store)
            from .host_followup import INTERVAL_SECONDS, reconcile
            now = time.monotonic()
            if now-last_host_followup >= INTERVAL_SECONDS:
                reconcile(store)
                last_host_followup = now
            reconcile_previews(store)
        task = store.claim(batch_only=drain)
        if not task:
            now = time.monotonic()
            from .transcript_refresh import reconcile as refresh_transcripts
            if not drain and not last_was_transcript_refresh and now - last_transcript_refresh >= 30:
                last_transcript_refresh = now
                if refresh_transcripts(store):
                    continue
            if batch.advance():
                last_was_transcript_refresh = False
                continue
            if drain:
                return
            if now - last_transcript_refresh >= 30:
                last_transcript_refresh = now
                if refresh_transcripts(store):
                    continue
            time.sleep(.4)
            continue
        log = store.job_dir(task["job_id"]) / f"task-{task['id']}.log"
        with log.open("w", encoding="utf-8") as output:
            process = subprocess.Popen([sys.executable, "-m", "rss2vid_local.worker",
                                        str(root), task["id"]], stdin=subprocess.DEVNULL, stdout=output, stderr=output,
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
                    # The constrained uploader checks cancellation between chunks and records the
                    # remote outcome. Do not kill it between an accepted final chunk and its receipt.
                    if row["cancel"] and task["kind"] not in ("batch_private", "youtube-upload"):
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
            last_was_transcript_refresh = task["kind"] == "transcript-refresh"
            if last_was_transcript_refresh:
                last_transcript_refresh = time.monotonic()


def _try_lock(lock):
    try:
        if os.name == "nt":
            import msvcrt
            lock.seek(0)
            # Windows permits locking beyond EOF. Reading an already locked byte is not permitted.
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError as exc:
        if exc.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
            raise
        return False


def worker(root: Path, parent_pid: int | None = None, *, drain: bool = False):
    root.mkdir(parents=True, exist_ok=True)
    with (root / "worker.lock").open("a+b") as lock:
        while not _try_lock(lock):
            if drain:
                return False  # Studio/another drain already consumes the same durable queue.
            if parent_pid is None:
                raise ValueError("Another worker owns this data directory")
            if not psutil.pid_exists(parent_pid):
                return False
            time.sleep(.2)
        _work_loop(root, parent_pid, drain)
        return True


if __name__ == "__main__":
    if len(sys.argv) == 3:
        run_task(Path(sys.argv[1]), sys.argv[2])
    elif len(sys.argv) == 4 and sys.argv[2] == "--parent":
        worker(Path(sys.argv[1]), int(sys.argv[3]))
    else:
        worker(Path(sys.argv[1]))
