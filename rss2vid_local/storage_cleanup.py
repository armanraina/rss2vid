"""Explicit, expiring cleanup reviews; original media and reviewed outputs are never disposable."""
import json
import os
import re
import sqlite3
import stat
import time
from collections import Counter
from pathlib import Path

from .models import digest, identifier
from .storage_usage import _linked
from .store import Conflict

AGE = 7 * 86400
EXPIRY = 15 * 60
RESERVED = {"jobs", "models", "shows", "backups"}


class Unsafe(ValueError):
    pass


def _root(store):
    root = Path(os.path.abspath(store.root))
    if (root in (Path(root.anchor), Path.home(), Path.home().parent)
            or root.drive.startswith("\\\\") and not root.drive.startswith("\\\\?\\")
            or root.drive.upper().startswith("\\\\?\\UNC\\")
            or (root / ".git").exists() or _linked(root.lstat())
            or not (root / "review.sqlite3").is_file()):
        raise ValueError("Cleanup requires an isolated, local Studio data folder.")
    return root.resolve(strict=True)


def _ancestors(path, boundary):
    if not path.is_relative_to(boundary) or not path.resolve(strict=True).is_relative_to(boundary.resolve(strict=True)):
        raise Unsafe("Path is outside the managed folder.")
    for parent in (path, *path.parents):
        if _linked(parent.lstat()):
            raise Unsafe("Linked entries are protected.")
        if parent == boundary:
            break


def _tree(path, boundary, deadline):
    _ancestors(path, boundary)
    result, pending = [], [path]
    while pending:
        if len(result) >= 20_000 or time.monotonic() > deadline:
            raise Unsafe("A folder exceeds the bounded cleanup scan.")
        current = pending.pop()
        info = current.lstat()
        if _linked(info) or not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode)):
            raise Unsafe("Linked or special entries are protected.")
        directory = stat.S_ISDIR(info.st_mode)
        if not directory and info.st_nlink != 1:
            raise Unsafe("Hard-linked files are protected.")
        result.append({"name": str(current.relative_to(path)), "directory": directory,
                       "identity": [info.st_dev, info.st_ino], "bytes": 0 if directory else info.st_size,
                       "modified": info.st_mtime_ns})
        if directory:
            pending.extend(current.iterdir())
    return sorted(result, key=lambda row: row["name"])


def _install(store):
    with store.connection() as db:
        db.execute("CREATE TABLE IF NOT EXISTS cleanup_reviews("
                   "id TEXT PRIMARY KEY,created REAL NOT NULL,data TEXT NOT NULL,result TEXT)")


def register_experiments(store, names):
    """Operator-only registration after checking provenance; registration never moves files."""
    root = _root(store)
    entries = []
    for name in names:
        if name in RESERVED or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{1,79}", name):
            raise ValueError("Register only a specifically verified experiment folder.")
        path = root / name
        if not path.is_dir():
            raise ValueError("Registered experiment folder is missing.")
        tree = _tree(path, root, time.monotonic()+3)
        entries.append({"name": name, "identity": next(row["identity"] for row in tree if row["name"] == ".")})
    payload = {"root": [root.stat().st_dev, root.stat().st_ino], "entries": entries}
    temporary = root / "cleanup-experiments.partial"
    with temporary.open("x", encoding="utf-8") as file:
        json.dump(payload, file)
        file.flush()
        os.fsync(file.fileno())
    temporary.replace(root / "cleanup-experiments.json")


def _collect(store, db):
    root, remaining = _root(store), 5.
    tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    busy = {row[0] for row in db.execute("SELECT job_id FROM tasks WHERE status IN ('queued','running')")}
    if "batch_items" in tables:
        busy.update(row[0] for row in db.execute("SELECT job_id FROM batch_items WHERE status IN ('queued','working')"))
    transfers = ({row[0] for row in db.execute("SELECT artifact_id FROM youtube_transfers")}
                 if "youtube_transfers" in tables else set())
    jobs = {row[0]: json.loads(row[1]) for row in db.execute("SELECT id,data FROM jobs")}
    if any(not re.fullmatch(r"[a-f0-9]{32}", key) for key in jobs):
        raise ValueError("An episode identity is invalid; cleanup did not run.")
    protected = set()

    def protect(job_id, name):
        if name:
            path = Path(name)
            protected.add((path if path.is_absolute() else root/"jobs"/job_id/path).resolve())

    for job_id, job in jobs.items():
        protect(job_id, job.get("source"))
        protect(job_id, job.get("feed_audio_backup", {}).get("source"))
    for job_id, name in db.execute("SELECT job_id,name FROM episode_audio_imports"):
        protect(job_id, name)
    for job_id, raw in db.execute("SELECT job_id,data FROM episode_audio_timelines"):
        protect(job_id, json.loads(raw).get("source"))
    protected.update(Path(row[0]).resolve() for row in db.execute("SELECT path FROM camera_recordings"))
    for row in db.execute("SELECT id,job_id,json_extract(data,'$.directory'),"
                          "json_extract(data,'$.decision'),json_extract(data,'$.history') FROM artifacts"):
        if row[3] != "needs review" or row[4] not in (None, "[]") or row[0] in transfers:
            protect(row[1], row[2])
    items, skipped = [], {}

    def offer(path, kind, episode="", artifact_id=""):
        nonlocal remaining
        if len(items) >= 200:
            skipped["Additional items need another review."] = 1
            return
        try:
            if any(path == p or path in p.parents or p in path.parents for p in protected):
                raise Unsafe("Original media and reviewed or transferred outputs are protected.")
            started = time.monotonic()
            try:
                tree = _tree(path, root, started+remaining)
            finally:
                remaining -= time.monotonic()-started
            if len(tree)+sum(len(item["tree"]) for item in items)>20_000:
                raise Unsafe("Additional entries need a separate bounded cleanup review.")
            if kind != "experiment" and any(row["modified"]/1e9 > time.time()-AGE for row in tree):
                return
            if kind == "experiment":
                for entry in tree:
                    if not entry["directory"] and Path(entry["name"]).name == "launcher.lock":
                        _inactive_lock(path/entry["name"])
            relative = str(path.relative_to(root))
            items.append({"id": digest([kind, relative, artifact_id]), "kind": kind, "path": relative,
                          "episode": episode, "artifact_id": artifact_id,
                          "bytes": sum(row["bytes"] for row in tree), "tree": tree})
        except FileNotFoundError:
            skipped["Missing entries were left unchanged."] = skipped.get("Missing entries were left unchanged.", 0)+1
        except (Unsafe, PermissionError) as error:
            skipped[str(error)] = skipped.get(str(error), 0)+1

    for job_id, job in jobs.items():
        if job_id in busy:
            continue
        directory = root/"jobs"/job_id
        title = job.get("title") or job.get("episode", {}).get("title", "Episode")
        candidates = [json.loads(row[0]) for row in
                      db.execute("SELECT data FROM artifacts WHERE job_id=? ORDER BY rowid DESC", (job_id,))]
        counts, artifacts = {}, []
        for candidate in candidates:
            snap = candidate["snapshot"]
            group = (snap["output_id"], snap["sample"])
            counts[group] = counts.get(group, 0)+1
            if (counts[group] > 2 and not candidate.get("history")
                    and candidate.get("decision") == "needs review" and candidate["id"] not in transfers):
                artifacts = store.artifacts(job_id)
                break
        retained = {}
        directories = Counter(Path(item["directory"]) for item in artifacts)
        for artifact in artifacts:
            snap = artifact["snapshot"]
            group = (snap["output_id"], snap["sample"])
            retained[group] = retained.get(group, 0)+1
            if (directories[Path(artifact["directory"])] != 1
                    or retained[group] <= 2 or not artifact["stale"] or artifact.get("history")
                    or artifact.get("decision") != "needs review" or artifact["id"] in transfers):
                continue
            expected = Path("outputs")/artifact["key"]
            if (not re.fullmatch(r"[a-f0-9]{64}", artifact["key"])
                    or Path(artifact["directory"]) != expected):
                continue
            offer(directory/expected, "draft", title, artifact["id"])
        if (directory/"asr.wav").exists():
            offer(directory/"asr.wav", "intermediate", title)
        output = directory/"outputs"
        if output.is_dir() and not _linked(output.lstat()):
            for path in output.iterdir():
                if re.fullmatch(r"[a-f0-9]{64}\.partial", path.name):
                    offer(path, "intermediate", title)
    registry = root/"cleanup-experiments.json"
    if registry.exists():
        if _linked(registry.lstat()) or registry.stat().st_size > 32768:
            raise ValueError("Experiment registration is invalid; no experiment was moved.")
        registered = json.loads(registry.read_text(encoding="utf-8"))
        if registered["root"] != [root.stat().st_dev, root.stat().st_ino]:
            raise ValueError("Experiment registration belongs to another data folder.")
        for entry in registered["entries"]:
            name = entry["name"]
            if name in RESERVED or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{1,79}", name):
                raise ValueError("Experiment registration contains an unsafe folder.")
            path = root/name
            if path.exists() and [path.lstat().st_dev, path.lstat().st_ino] == entry["identity"]:
                offer(path, "experiment")
    return items, skipped


def _inactive_lock(path):
    with path.open("r+b") as lock:
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
        except OSError as error:
            raise Unsafe("An experiment is still running; stop it before archiving.") from error


def preview(store):
    _root(store)
    _install(store)
    with store.connection() as db:
        root = _root(store)
        archive = root.parent/(root.name+"-archive")
        for key, in db.execute("SELECT id FROM cleanup_reviews WHERE result IS NULL AND created<?",
                               (time.time()-EXPIRY,)).fetchall():
            if not (archive/key).exists():
                db.execute("DELETE FROM cleanup_reviews WHERE id=?", (key,))
        items, skipped = _collect(store, db)
        key, created = identifier(), time.time()
        db.execute("INSERT INTO cleanup_reviews VALUES(?,?,?,NULL)", (key, created, json.dumps(items)))
        pending = []
        for row in db.execute("SELECT id,data,result FROM cleanup_reviews"):
            if row["result"]:
                result = json.loads(row["result"])
                if result["state"] == "pending_purge":
                    pending.append({"id": row["id"], **{key:value for key,value in result.items() if key != "removed"}})
            elif (archive/row["id"]/"recovery.json").exists():
                pending.append({"id":row["id"], "state":"interrupted",
                                "selected":_journal_selection(archive/row["id"]),
                                "message":"An interrupted cleanup needs recovery before another cleanup."})
    return {"id": key, "expires": created+EXPIRY,
            "items": [{k:v for k,v in item.items() if k != "tree"} for item in items],
            "skipped": skipped, "pending": pending}


def _save_result(store, key, result):
    with store.connection() as db:
        db.execute("UPDATE cleanup_reviews SET result=?,data=CASE WHEN ?='complete' THEN '[]' ELSE data END "
                   "WHERE id=?", (json.dumps(result), result["state"], key))


def _purge(store, key, result):
    root = _root(store)
    archive = root.parent/(root.name+"-archive")
    try:
        for item in result["removed"]:
            target = Path(item["destination"])
            if target.parent != archive/key or not re.fullmatch(r"[a-f0-9]{64}", target.name):
                raise Unsafe("Quarantine identity changed; no further deletion was attempted.")
            expected = {row["name"]:row for row in item["tree"]}
            if not target.exists():
                continue
            actual = _tree(target, archive, time.monotonic()+5)
            for row in actual:
                prior = expected.get(row["name"])
                if (prior is None or row["identity"] != prior["identity"]
                        or row["directory"] != prior["directory"]
                        or not row["directory"] and row != prior):
                    raise Unsafe("Quarantined files changed; no further deletion was attempted.")
            for row in actual:
                if not row["directory"]:
                    path = target/row["name"]
                    if _tree(path, archive, time.monotonic()+1)[0] != {**row, "name":"."}:
                        raise Unsafe("Quarantined file identity changed.")
                    path.unlink()
                    result["freed_bytes"] += row["bytes"]
            for row in sorted(actual, key=lambda x:len(Path(x["name"]).parts), reverse=True):
                if row["directory"]:
                    (target/row["name"]).rmdir()
        result.update(state="complete", message="Selected cleanup completed.")
        result["removed"] = []
    except (OSError, Unsafe) as error:
        result.update(state="pending_purge", message=f"Cleanup is not finished: {error}. Confirm again to retry.")
    _save_result(store, key, result)
    return result


def _journal_selection(operation):
    _ancestors(operation, operation.parent)
    journal = operation/"recovery.json"
    if _linked(journal.lstat()) or journal.stat().st_size > 32768:
        raise ValueError("Cleanup recovery journal is invalid; files were preserved.")
    selected = json.loads(journal.read_text(encoding="utf-8"))["selected"]
    if not isinstance(selected, list) or not selected or len(selected)>200 or any(
            not isinstance(key, str) or not re.fullmatch(r"[a-f0-9]{64}", key) for key in selected):
        raise ValueError("Cleanup recovery selection is invalid; files were preserved.")
    return selected


def _restore_uncommitted(root, operation, reviewed, selected):
    if set(_journal_selection(operation)) != set(selected):
        raise Conflict("An interrupted cleanup has a different selection. Recover its original selection.")
    restores = []
    for key in selected:
        if key not in reviewed:
            raise Conflict("Cleanup recovery no longer matches its review; files were preserved.")
        item = reviewed[key]
        source, destination = root/item["path"], operation/key
        _ancestors(source.parent, root)
        if destination.exists():
            if source.exists() or _tree(destination, operation.parent, time.monotonic()+5) != item["tree"]:
                raise Conflict("Cleanup recovery paths changed; files were preserved for manual recovery.")
            restores.append((destination, source))
        elif not source.exists():
            raise Conflict("Cleanup recovery source is missing; the archive was preserved.")
    for destination, source in restores:
        destination.rename(source)
    (operation/"recovery.json").unlink()
    operation.rmdir()


def apply(store, key, selected, confirmed):
    if confirmed is not True:
        raise ValueError("Review and confirm this cleanup first.")
    if not selected or len(selected) != len(set(selected)) or len(selected) > 200:
        raise ValueError("Explicitly select the items to clean up.")
    if not re.fullmatch(r"[a-f0-9]{32}", key):
        raise ValueError("Invalid cleanup review.")
    root = _root(store)
    lock_path = root/f"cleanup-{key}.lock"
    if lock_path.exists() and _linked(lock_path.lstat()):
        raise ValueError("Cleanup lock is linked; no action was taken.")
    from .worker import _try_lock
    with lock_path.open("a+b") as lock:
        if not _try_lock(lock):
            raise Conflict("This cleanup is already running. Wait for its result.")
        return _apply(store, key, selected)


def _apply(store, key, selected):
    _install(store)
    root = _root(store)
    moved = []
    with store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT created,data,result FROM cleanup_reviews WHERE id=?", (key,)).fetchone()
        if row is None:
            raise Conflict("Cleanup review no longer exists. Review cleanup again.")
        if row["result"]:
            result = json.loads(row["result"])
            if sorted(selected) != result["selected"]:
                raise Conflict("This cleanup already has a different confirmed selection.")
        else:
            reviewed = {item["id"]:item for item in json.loads(row["data"])}
            archive = root.parent/(root.name+"-archive")
            operation = archive/key
            if operation.exists():
                _restore_uncommitted(root, operation, reviewed, selected)
            if time.time()-row["created"] > EXPIRY:
                raise Conflict("Cleanup review expired. Review cleanup again.")
            current = {item["id"]:item for item in _collect(store, db)[0]}
            if any(key not in reviewed or current.get(key) != reviewed[key] for key in selected):
                raise Conflict("Files or episode choices changed. Review cleanup again; nothing was removed.")
            if archive.exists() and (_linked(archive.lstat()) or not archive.is_dir()):
                raise ValueError("The sibling archive folder is linked or unavailable.")
            archive.mkdir(exist_ok=True)
            operation.mkdir(mode=0o700)
            _ancestors(operation, archive)
            with (operation/"recovery.json").open("x", encoding="utf-8") as journal:
                json.dump({"selected":selected}, journal)
                journal.flush()
                os.fsync(journal.fileno())
            result = {"state":"pending_purge", "selected":sorted(selected), "freed_bytes":0,
                      "archived":[], "removed":[],
                      "items":[{k:v for k,v in reviewed[item].items() if k != "tree"} for item in selected],
                      "message":"Confirmed cleanup awaiting final deletion."}
            try:
                for item_id in selected:
                    item = reviewed[item_id]
                    source, destination = root/item["path"], operation/item_id
                    source.rename(destination)
                    moved.append((source, destination))
                    if item["kind"] == "experiment":
                        result["archived"].append(str(destination))
                    else:
                        result["removed"].append({"destination":str(destination), "tree":item["tree"]})
                    if item["artifact_id"]:
                        db.execute("DELETE FROM artifacts WHERE id=?", (item["artifact_id"],))
                db.execute("UPDATE cleanup_reviews SET result=? WHERE id=?", (json.dumps(result), key))
                db.commit()
            except (OSError, ValueError, sqlite3.Error):
                for source, destination in reversed(moved):
                    destination.rename(source)
                raise
    if result["state"] == "complete":
        return result
    return _purge(store, key, result)
