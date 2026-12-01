"""Bounded host reference learning from already human-identified speech.

Only explicit recognition actions or preparation call this module. Browsing
never starts capture. The revision-preserving profile ledger is operational
state, not another permission: it prevents rereading rejected speech on every
preparation and survives reloads without changing the user's settings revision.
"""
import json
import time

from .models import digest
from .store import Conflict

MAX_CANDIDATES = 3
MAX_HOSTS = 10


def enabled(profile):
    return all(profile.get(key) for key in
               ("voice_matching_enabled", "auto_reuse_hosts_enabled", "host_fingerprint_consent"))


def available(profile, person, options):
    previous = profile.get("host_reference_initialization", {}).get(person, {})
    return bool(enabled(profile) and person not in profile.get("host_capture_suppressed", []) and options and
                (previous.get("context") != digest(options) or
                 previous.get("status") not in ("waiting", "error", "running") and
                 previous.get("tried", 0) < len(options)))


def candidates(store, profile, db):
    from .voice_matching import _sample_reason, fingerprint
    result = {p["id"]:[] for p in profile["people"] if p.get("recurring_host") and p["rights_confirmed"]
              and p["id"] not in profile.get("host_capture_suppressed", [])}
    rows = db.execute("SELECT data FROM jobs WHERE json_extract(data,'$.episode.feed')=? "
                      "ORDER BY rowid DESC LIMIT 100", (profile["feed"],)).fetchall()
    for row in rows:
        job = json.loads(row["data"])
        for group in job.get("speakers", []):
            person = group.get("person_id")
            if person not in result or len(result[person]) >= MAX_CANDIDATES:
                continue
            if _sample_reason(store, job, group, person) == "ready":
                result[person].append({"job_id":job["id"], "speaker_id":group["id"],
                                       "fingerprint":fingerprint(job, group["id"]),
                                       "source_epoch":job.get("source_epoch", 0)})
    return result


def active_captures(db, feed, excluding=None):
    return db.execute("SELECT t.id FROM tasks t JOIN jobs j ON j.id=t.job_id "
                      "WHERE t.kind='voice-reference' AND t.status IN ('queued','running') "
                      "AND json_extract(j.data,'$.episode.feed')=? AND t.id<>? ORDER BY t.created",
                      (feed, excluding or "")).fetchall()


def _record(store, profile, person, value, *, expected=None):
    from .profiles import _read
    with store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        current = _read(db, profile["feed"])
        if current["revision"] != profile["revision"] or not enabled(current):
            raise Conflict("Host recognition permission changed; capture stopped")
        ledger = current.get("host_reference_initialization", {})
        if expected is not None and ledger.get(person, {}) != expected:
            return False
        ledger[person] = value
        db.execute("UPDATE show_profiles SET data=json_set(data,'$.host_reference_initialization',json(?)) "
                   "WHERE feed=?", (json.dumps(ledger), profile["feed"]))
    return True


def initialize(store, feed, progress, *, task_id=None, owner_job=None, retry=False, persons=None):
    from .profiles import get_show_profile
    from .voice_matching import (InsufficientVoice, _reference_state, _sample_reason, analyze, fingerprint)
    profile = get_show_profile(store, feed)
    if not enabled(profile):
        return
    with store.connection() as db:
        if active_captures(db, profile["feed"], task_id):
            return  # Includes older, explicitly queued capture work; never duplicate it.
        choices = candidates(store, profile, db)
        if persons is not None:
            choices = {p:options for p, options in choices.items() if p in persons}
        if owner_job and not task_id:
            owner = db.execute("SELECT id FROM tasks WHERE job_id=? AND status='running' LIMIT 1",
                               (owner_job,)).fetchone()
            task_id = owner["id"] if owner else None
    refs, _, _, _ = _reference_state(store, {"id":""}, profile)
    ready = {r["person_id"] for r in refs if r["usable"]}
    missing = [(person, options) for person, options in choices.items() if person not in ready]
    for person, options in missing[:MAX_HOSTS]:
        context = digest(options)
        previous = profile.get("host_reference_initialization", {}).get(person, {})
        same = previous.get("context") == context
        if same and previous.get("status") in ("waiting", "error") and not retry:
            continue
        if previous.get("status") == "running":
            with store.connection() as db:
                owner = db.execute("SELECT status FROM tasks WHERE id=?", (previous.get("task_id"),)).fetchone()
            if owner and owner["status"] in ("queued", "running"):
                continue
            if not previous.get("task_id") and time.time()-previous.get("started", 0) < 300:
                continue
        tried = previous.get("tried", 0) if same and not retry else 0
        state = {"context":context, "tried":tried, "status":"waiting",
                 "reason":"Waiting for confirmed speech", "task_id":task_id, "started":time.time()}
        if not _record(store, profile, person, state, expected=previous):
            continue
        for option in options[tried:]:
            state = {**state, "tried":state["tried"]+1, "status":"running",
                     "reason":"Preparing a local host voice"}
            _record(store, profile, person, state)  # Consume before reading even on interruption.
            source = store.get(option["job_id"])
            group = next((g for g in source.get("speakers", []) if g["id"] == option["speaker_id"]), {})
            try:
                if (source.get("source_epoch", 0) != option["source_epoch"] or
                        fingerprint(source, group.get("id", option["speaker_id"])) != option["fingerprint"] or
                        _sample_reason(store, source, group, person) != "ready"):
                    raise InsufficientVoice("Confirmed speech changed before capture")
                analyze(store, source, progress, speaker_id=option["speaker_id"], consent=True,
                        profile_revision=profile["revision"], automatic_host_capture=True)
                current = get_show_profile(store, feed)
                if current["revision"] != profile["revision"] or not enabled(current):
                    raise Conflict("Host recognition permission changed; capture stopped")
                refs, _, _, _ = _reference_state(store, {"id":""}, current)
                if not any(r["person_id"] == person and r["usable"] for r in refs):
                    raise InsufficientVoice("No stable reference was produced")
                state.update(status="ready", reason="Voice ready")
                break
            except (InsufficientVoice, Conflict) as error:
                current = get_show_profile(store, feed)
                if current["revision"] != profile["revision"] or not enabled(current):
                    raise Conflict("Host recognition permission changed; capture stopped") from error
                state.update(status="waiting", reason="Waiting for confirmed speech")
            except ValueError as error:
                if str(error).startswith("Original source missing or changed"):
                    state.update(status="waiting", reason="Waiting for confirmed speech")
                    continue
                state.update(status="error", reason="Local voice model or capture needs attention")
                _record(store, profile, person, state)
                raise
        _record(store, profile, person, state)


def queue(store, feed, *, retry=False):
    from .profiles import _read
    from .voice_matching import _reference_state
    with store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        profile = _read(db, feed)
        if not enabled(profile):
            raise ValueError("Allow this podcast's local host recognition first")
        active = active_captures(db, profile["feed"])
        if active:
            return {"task_ids":[r["id"] for r in active], "status":"queued"}
        refs, _, _, _ = _reference_state(store, {"id":""}, profile, db=db)
        ready = {r["person_id"] for r in refs if r["usable"]}
        choices = {p:options for p, options in candidates(store, profile, db).items() if p not in ready}
        anchor = None
        for options in choices.values():
            for option in options:
                if not db.execute("SELECT 1 FROM tasks WHERE job_id=? AND status IN ('queued','running')",
                                  (option["job_id"],)).fetchone():
                    anchor = json.loads(db.execute("SELECT data FROM jobs WHERE id=?",
                                                   (option["job_id"],)).fetchone()["data"])
                    break
            if anchor:
                break
        if not anchor:
            return {"task_ids":[], "status":"complete" if not choices else "waiting"}
        task = store.enqueue_in(db, anchor["id"], "voice-reference",
                                {"host_setup":True, "automatic_reference_setup":True, "feed":profile["feed"],
                                 "revision":anchor["revision"], "profile_revision":profile["revision"],
                                 "retry":retry, "samples":[{"person_id":p} for p in choices]})
    return {"task_ids":[task], "status":"queued"}


def set_recognition(store, feed, revision, value, *, restore_hosts=()):
    from .profiles import _read, _write
    from .voice_matching import host_setup
    with store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        profile = _read(db, feed)
        if profile["revision"] != revision:
            raise Conflict("Podcast people changed; reload host recognition")
        hosts = {p["id"] for p in profile["people"] if p.get("recurring_host") and p["rights_confirmed"]}
        if not set(restore_hosts).issubset(hosts) or restore_hosts and not value:
            raise ValueError("Choose a confirmed recurring host to recognize again")
        changed = False
        for key in ("voice_matching_enabled", "auto_reuse_hosts_enabled", "host_fingerprint_consent"):
            if bool(profile.get(key)) != value:
                profile[key] = value
                changed = True
        suppressed = set(profile.get("host_capture_suppressed", []))
        if suppressed.intersection(restore_hosts):
            profile["host_capture_suppressed"] = sorted(suppressed-set(restore_hosts))
            changed = True
        if changed:
            _write(db, profile)
        if not value:
            db.execute("DELETE FROM voice_queries WHERE job_id IN "
                       "(SELECT id FROM jobs WHERE json_extract(data,'$.episode.feed')=?)", (profile["feed"],))
    result = queue(store, feed, retry=True) if value else {"task_ids":[], "status":"disabled"}
    return {**host_setup(store, feed), **result, "queue_status":result["status"]}
