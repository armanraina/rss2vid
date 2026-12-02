"""Lossless source-bound edit history, kept out of frequently read documents."""
import copy
import json
import shutil
import sqlite3
import time
import zlib
from collections import Counter

from .models import digest


def _changes(before, after, path=()):
    if isinstance(before, dict) and isinstance(after, dict):
        changes = [[[*path, key]] for key in before.keys() - after.keys()]
        for key, value in after.items():
            changes.extend(_changes(before[key], value, (*path, key)) if key in before
                           else [[[*path, key], value]])
        return changes
    if isinstance(before, list) and isinstance(after, list) and len(before) == len(after):
        return [change for index, value in enumerate(after)
                for change in _changes(before[index], value, (*path, index))]
    if type(before) is type(after) and not isinstance(before, (dict, list)):
        if json.dumps(before) == json.dumps(after):
            return []
    return [[list(path), after]]


def _apply(value, patch, *, preserve=True):
    if preserve:
        value = copy.deepcopy(value)
    for change in patch:
        path = change[0]
        if not path:
            value = copy.deepcopy(change[1])
            continue
        parent = value
        for key in path[:-1]:
            parent = parent[key]
        if len(change) == 1:
            del parent[path[-1]]
        else:
            parent[path[-1]] = copy.deepcopy(change[1])
    return value


def read_history(db, job_id, source_hash):
    result, current = [], {}
    for row in db.execute("SELECT patch FROM job_history WHERE job_id=? AND source_hash=? ORDER BY seq",
                          (job_id, source_hash)):
        current = _apply(current, json.loads(zlib.decompress(row[0])))
        result.append(current)
    return result


def assignment_history(db, job_id, source_hash):
    return [{"speakers":json.loads(row[0])} for row in db.execute(
        "SELECT speakers FROM job_history WHERE job_id=? AND source_hash=? AND speakers<>'[]' ORDER BY seq",
        (job_id, source_hash))]


def archive(db, job_id, source_hash, entries):
    if not entries:
        return
    counts = Counter(row[0] for row in db.execute(
        "SELECT entry_key FROM job_history WHERE job_id=? AND source_hash=?", (job_id, source_hash)))
    seen, pending = Counter(), []
    for entry in entries:
        key = digest(entry)
        seen[key] += 1
        if seen[key] > counts[key]:
            pending.append((key, entry))
    if not pending:
        return
    previous = {}
    for row in db.execute("SELECT patch FROM job_history WHERE job_id=? AND source_hash=? ORDER BY seq",
                          (job_id, source_hash)):
        previous = _apply(previous, json.loads(zlib.decompress(row[0])), preserve=False)
    for key, entry in pending:
        patch = zlib.compress(json.dumps(_changes(previous, entry), ensure_ascii=False,
                                          separators=(",", ":")).encode("utf-8"))
        db.execute("INSERT INTO job_history(job_id,source_hash,entry_key,patch,speakers) VALUES(?,?,?,?,?)",
                   (job_id, source_hash, key, patch, json.dumps(entry.get("speakers", []))))
        previous = entry


def save_job(db, job, *, expected_epoch=None):
    stored = {key:value for key,value in job.items() if key != "_assignment_history"}
    entries = stored.get("history", [])
    stored["history"] = []
    query, parameters = "UPDATE jobs SET data=? WHERE id=?", [json.dumps(stored), job["id"]]
    if expected_epoch is not None:
        query += " AND coalesce(json_extract(data,'$.source_epoch'),0)=?"
        parameters.append(expected_epoch)
    if not db.execute(query, parameters).rowcount:
        from .store import Conflict
        raise Conflict("Episode audio changed while saving preparation. Reopen this episode.")
    archive(db, job["id"], job.get("source_hash", ""), entries)


def migrate(store):
    with store.connection() as db:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS studio_migrations(name TEXT PRIMARY KEY);
            CREATE TABLE IF NOT EXISTS job_history(
                seq INTEGER PRIMARY KEY,job_id TEXT NOT NULL,source_hash TEXT NOT NULL,
                entry_key TEXT NOT NULL,patch BLOB NOT NULL,speakers TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS job_history_source ON job_history(job_id,source_hash,seq);
        """)
        if db.execute("SELECT 1 FROM studio_migrations WHERE name='cold-history-v1'").fetchone():
            return
        if db.execute("SELECT 1 FROM jobs LIMIT 1").fetchone():
            source = store.root / "review.sqlite3"
            if shutil.disk_usage(store.root).free < source.stat().st_size + 16 * 1024**2:
                raise ValueError("Free space for a database backup before upgrading edit history.")
            backups = store.root / "backups"
            backups.mkdir(exist_ok=True)
            with sqlite3.connect(backups / f"before-history-{time.time_ns()}.sqlite3") as backup:
                db.backup(backup)
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT 1 FROM studio_migrations WHERE name='cold-history-v1'").fetchone():
            return
        for (job_id,) in db.execute("SELECT id FROM jobs").fetchall():
            job = json.loads(db.execute("SELECT data FROM jobs WHERE id=?", (job_id,)).fetchone()[0])
            save_job(db, job)
        for row in db.execute("SELECT job_id,source_hash FROM episode_audio_timelines").fetchall():
            raw = db.execute("SELECT data FROM episode_audio_timelines WHERE job_id=? AND source_hash=?",
                             tuple(row)).fetchone()[0]
            timeline = json.loads(raw)
            fields = timeline.get("fields", {})
            archive(db, row["job_id"], row["source_hash"], fields.get("history", []))
            if "history" in fields:
                fields["history"] = []
                db.execute("UPDATE episode_audio_timelines SET data=? WHERE job_id=? AND source_hash=?",
                           (json.dumps(timeline), row["job_id"], row["source_hash"]))
        db.execute("INSERT INTO studio_migrations VALUES('cold-history-v1')")
