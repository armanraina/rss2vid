import errno
import json
import os
import sqlite3
import subprocess
import sys
import time
import traceback
from pathlib import Path
from contextlib import ExitStack

import psutil

from .store import Store
from .task_lanes import LANES, RESUMABLE, lane, task_lock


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
    with sqlite3.connect(root / "review.sqlite3") as db:
        task = db.execute("SELECT kind,input FROM tasks WHERE id=?",(task_id,)).fetchone()
    if task is None:
        raise ValueError("Unknown worker task")
    with task_lock(root,lane(*task)).open("a+b") as lock:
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
        if os.name=="nt" and lane(task["kind"],task["input"])=="background":
            psutil.Process().nice(psutil.BELOW_NORMAL_PRIORITY_CLASS)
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
        elif task["kind"] == "camera-positions":
            from .camera_position_analysis import analyze
            analyze(store,job,inputs,progress)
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
    with ExitStack() as locks:
        for name in LANES:
            lock = locks.enter_context(task_lock(root,name).open("a+b"))
            while not _try_lock(lock):
                if parent_pid is not None and not psutil.pid_exists(parent_pid):
                    return
                time.sleep(.2)
        store.recover(batch_only=drain)
    with store.connection() as db:
        query = ("SELECT DISTINCT job_id FROM batch_items WHERE status IN ('working','queued') "
                 "AND job_id IS NOT NULL" if drain else "SELECT id FROM jobs")
        job_ids = [r[0] for r in db.execute(query)]
        recorded = {(r[0],r[1]) for r in db.execute(
            "SELECT job_id,json_extract(data,'$.directory') FROM artifacts")}
    for job_id in job_ids:
        for manifest in store.job_dir(job_id).glob("outputs/*/manifest.json"):
            directory = str(manifest.parent.relative_to(store.job_dir(job_id)))
            if manifest.parent.name.endswith(".partial") or (job_id,directory) in recorded:
                continue
            data = json.loads(manifest.read_text(encoding="utf-8"))
            from .models import file_hash
            hashes = {**data["hashes"], "manifest.json": file_hash(manifest)}
            if all((manifest.parent / n).is_file() and file_hash(manifest.parent / n) == h
                   for n, h in hashes.items()):
                store.add_artifact(job_id, data["snapshot"], manifest.parent, hashes)
    last_host_followup = 0
    last_transcript_refresh = 0
    last_camera_positions = 0
    last_was_transcript_refresh = True
    running = {}
    try:
        while True:
            if parent_pid is not None and not psutil.pid_exists(parent_pid):
                return
            for name,(task,process,output) in list(running.items()):
                with store.connection() as db:
                    row = db.execute("SELECT cancel,status FROM tasks WHERE id=?",(task["id"],)).fetchone()
                    db.execute("UPDATE tasks SET heartbeat=? WHERE id=?",(time.time(),task["id"]))
                # Uploaders persist the remote outcome themselves between chunks.
                cancelled = row["cancel"] and task["kind"] not in ("batch_private","youtube-upload")
                if cancelled:
                    stop_owned(process)
                    store.finish(task["id"],"cancelled","Cancelled; completed stages preserved")
                if cancelled or process.poll() is not None:
                    if not cancelled:
                        with store.connection() as db:
                            status = db.execute("SELECT status FROM tasks WHERE id=?",(task["id"],)).fetchone()
                        if status["status"]=="running":
                            store.finish(task["id"],"failed","Task process exited unexpectedly; see local task log")
                    stop_owned(process)
                    output.close()
                    del running[name]
                    if name=="background":
                        last_was_transcript_refresh = task["kind"]=="transcript-refresh"
                        if last_was_transcript_refresh:
                            last_transcript_refresh = time.monotonic()
            for name in (("background",) if drain else LANES):
                if name in running:
                    continue
                if name=="interactive" and time.monotonic()-last_camera_positions>=30:
                    from .camera_position_analysis import reconcile as reconcile_positions
                    reconcile_positions(store)
                    last_camera_positions=time.monotonic()
                if name=="background" and not drain:
                    from .workflow import reconcile_previews
                    from .voice_matching import reconcile_host_captures
                    from .host_followup import INTERVAL_SECONDS, reconcile
                    reconcile_host_captures(store)
                    now = time.monotonic()
                    if now-last_host_followup >= INTERVAL_SECONDS:
                        reconcile(store)
                        last_host_followup = now
                    reconcile_previews(store)
                task = store.claim(batch_only=drain,lane=name)
                if task:
                    log = store.job_dir(task["job_id"]) / f"task-{task['id']}.log"
                    output = log.open("a",encoding="utf-8")
                    try:
                        process = subprocess.Popen([sys.executable,"-m","rss2vid_local.worker",
                            str(root),task["id"]],stdin=subprocess.DEVNULL,stdout=output,stderr=output,
                            creationflags=subprocess.CREATE_NO_WINDOW if os.name=="nt" else 0)
                    except OSError:
                        output.close()
                        store.finish(task["id"],"failed","Cannot start task process; inspect worker.log")
                        raise
                    running[name] = (task,process,output)
                elif name=="background":
                    now = time.monotonic()
                    from .transcript_refresh import reconcile as refresh_transcripts
                    if not drain and not last_was_transcript_refresh and now-last_transcript_refresh>=30:
                        last_transcript_refresh = now
                        if refresh_transcripts(store):
                            continue
                    if batch.advance():
                        last_was_transcript_refresh = False
                        continue
                    if not drain and now-last_transcript_refresh>=30:
                        last_transcript_refresh = now
                        refresh_transcripts(store)
            if drain and not running:
                # advance() may just have queued the next durable batch stage.
                with store.connection() as db:
                    from .store import BATCH_TASKS
                    queued = db.execute("SELECT 1 FROM tasks WHERE status='queued' AND "+BATCH_TASKS).fetchone()
                if not queued:
                    return
            time.sleep(.3)
    finally:
        for task,process,output in running.values():
            stop_owned(process)
            output.close()
            with store.connection() as db:
                row = db.execute("SELECT status,cancel FROM tasks WHERE id=?",(task["id"],)).fetchone()
            if row["status"]=="running":
                resume = task["kind"] in RESUMABLE and not row["cancel"]
                store.finish(task["id"],"queued" if resume else "interrupted",
                             "Paused; saved stage will resume" if resume else "Launcher stopped; retry stage")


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
