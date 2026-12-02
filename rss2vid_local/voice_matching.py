"""Local acoustic suggestions and separately permissioned recurring-host reuse."""
import json
from .job_history import save_job
import math
import tempfile
import time
import wave
from pathlib import Path

from .audio import show_key
from .models import digest, file_hash
from .speakers import MODEL_HASHES

MODEL = MODEL_HASHES["embedding.onnx"]
MIN_SCORE, MIN_MARGIN, MIN_WINDOW_SCORE = .68, .15, .60
AUTO_SCORE, AUTO_MARGIN, AUTO_WINDOW_SCORE = .48, .20, .35
AUTO_SINGLE_THRESHOLDS = (.88, .22, .82)
AUTO_POLICY = "relative-episode-v3"
MAX_COMPARISON_GROUPS = 32


class InsufficientVoice(ValueError):
    pass


def _normal(vector):
    if not vector or any(not math.isfinite(float(x)) for x in vector):
        raise ValueError("Invalid local voice vector")
    norm = math.sqrt(sum(float(x)**2 for x in vector))
    if not norm:
        raise ValueError("Empty local voice vector")
    return [float(x)/norm for x in vector]


def _valid_evidence(data):
    try:
        vectors = [_normal(v) for v in data["vectors"]]
        return (data["model"] == MODEL and 6 <= data["seconds"] <= 18.1
                and 2 <= len(vectors) <= 3 and len({len(v) for v in vectors}) == 1
                and (not data.get("prototype") or
                     len(_normal(data["prototype"])) == len(vectors[0])))
    except (KeyError, TypeError, ValueError, OverflowError):
        return False


def _stable_reference(data):
    if not _valid_evidence(data):
        return False
    vectors = [_normal(v) for v in data["vectors"]]
    if data.get("prototype"):
        vectors.append(_normal(data["prototype"]))
    return all(sum(a*b for a, b in zip(left, right)) >= MIN_WINDOW_SCORE
               for left in vectors for right in vectors)


def voice_scores(query, references):
    if not _valid_evidence(query):
        return {}
    vectors = [_normal(v) for v in query.get("vectors", [])]
    if query.get("model") != MODEL or query.get("seconds", 0) < 6 or len(vectors) < 2:
        return {}
    by_person = {}
    for ref in references:
        if ref.get("model", MODEL) != MODEL:
            continue
        examples = [v for v in ref["vectors"] + ([ref["prototype"]] if ref.get("prototype") else [])
                    if len(v) == len(vectors[0])]
        if not examples:
            continue
        try:
            normalized = [_normal(v) for v in examples]
        except (TypeError, ValueError, OverflowError):
            continue
        by_person.setdefault(ref["person_id"], []).extend(normalized)
    scores = {}
    for person_id, examples in by_person.items():
        scores[person_id] = [max(sum(a*b for a,b in zip(vector, example)) for example in examples
                                if len(example) == len(vector)) for vector in vectors]
    return scores


def best_match(query, references, *, automatic=False):
    scores = voice_scores(query, references)
    vectors = query.get("vectors", []) if scores else []
    ranking = sorted(scores, key=lambda person: -sum(scores[person])/len(vectors))
    if not ranking:
        return None
    best = ranking[0]
    score = sum(scores[best])/len(vectors)
    runner_up = sum(scores[ranking[1]])/len(vectors) if len(ranking) > 1 else 0
    floor, margin, window = ((AUTO_SCORE, AUTO_MARGIN, AUTO_WINDOW_SCORE) if automatic else
                             (MIN_SCORE, MIN_MARGIN, MIN_WINDOW_SCORE))
    if automatic and len(ranking) < 2:
        # A missing competing reference is not evidence of a uniquely better host.
        floor, margin, window = AUTO_SINGLE_THRESHOLDS
    if (score < floor or score-runner_up < margin or min(scores[best]) < window
            or any(scores[person][i] > scores[best][i] for person in ranking[1:] for i in range(len(vectors)))):
        return None
    return {"person_id":best, "similarity":round(score, 3), "margin":round(score-runner_up, 3)}


def episode_decisions(job, samples, references):
    from .voice_passages import fragment_host
    from .readiness import _speech_spans, _union, editorial_non_main
    spans = _speech_spans(job)
    totals = {identity:sum(b-a for a,b in _union(items)) for identity,items in spans.items()}
    groups = {g["id"]:g for g in job.get("speakers", [])}
    corrected = {g["id"] for entry in job.get("_assignment_history", job.get("history", [])) for g in entry.get("speakers", [])
                 if g.get("person_id")}
    eligible = {identity:g for identity,g in groups.items()
                if not any(g.get(key) for key in ("person_id", "confirmed", "not_main", "same_voice_as", "review_required"))
                and identity not in job.get("host_reuse", {}).get("assignments", {})
                and identity not in corrected}
    refs = list(references)
    assignable = {r["person_id"] for r in refs if r.get("recurring_host", True)}
    for identity, group in groups.items():
        if group.get("person_id") and group.get("confirmed") and _valid_evidence(samples.get(identity)):
            refs.append({**samples[identity], "person_id":group["person_id"]})
            assignable.add(group["person_id"])
    excluded = editorial_non_main(job)
    initial = {identity:best_match(samples.get(identity), refs, automatic=True) for identity in eligible}
    threshold = max(6_000_000, min(30_000_000, job.get("duration_us", 0)//20))
    possible = [identity for identity in eligible if identity not in excluded and not initial[identity]
                and totals.get(identity, 0) >= threshold and _valid_evidence(samples.get(identity))
                and max((sum(values)/len(values) for values in
                         voice_scores(samples[identity], refs).values()), default=0) < AUTO_SCORE]
    guest = max(possible, key=lambda identity:totals[identity], default="")
    if guest:
        refs.append({**samples[guest], "person_id":"guest:"+guest})
    decisions = {}
    for identity in eligible:
        if identity == guest:
            continue
        match = best_match(samples.get(identity), refs, automatic=True)
        if match:
            if match["person_id"].startswith("guest:"):
                decisions[identity] = {**match, "kind":"guest", "person_id":"",
                    "target_speaker_id":guest, "reason":"Clear acoustic match to the same episode's likely guest voice; identity is still unconfirmed."}
            elif match["person_id"] in assignable:
                decisions[identity] = {**match, "kind":"person",
                    "reason":"Clear acoustic advantage over the other known episode voices."}
            else:
                decisions[identity] = {"kind":"review", "person_id":"",
                    "reason":"A saved guest voice may match; confirm their presence in this episode."}
        else:
            scores = voice_scores(samples.get(identity), refs)
            strongest = max((sum(values)/len(values) for values in scores.values()), default=None)
            if identity in excluded and (strongest is None or strongest < .35):
                decisions[identity] = {"kind":"other", "person_id":"",
                    "reason":"Inside an announced break; no clear or competing known voice match."}
                continue
            other = strongest is not None and strongest < .35 and totals.get(identity, 0) <= 90_000_000
            decisions[identity] = {"kind":"other" if other else "review", "person_id":"",
                "similarity":round(strongest, 3) if strongest is not None else None,
                "reason":"No close acoustic match to a known voice; short audio defaults to not a main speaker."
                         if other else "Competing voices or insufficient clean evidence; keep for review."}
    host_people = {r["person_id"] for r in references if r.get("recurring_host",True)}
    acoustic_hosts = {identity:value["person_id"] for identity,value in decisions.items()
                      if value["kind"] == "person" and value["person_id"] in host_people}
    for identity, decision in decisions.items():
        if (decision["kind"] != "review" or groups[identity].get("name") or
                voice_scores(samples.get(identity),refs)):
            continue
        host = fragment_host(job,identity,host_people,assignments=acoustic_hosts)
        if host:
            decisions[identity] = {"kind":"person","person_id":host,"evidence":"timeline_continuity",
                "reason":"Brief fragments attach to one neighboring confirmed host; timing only, not a voice reference."}
    return {"guest_id":guest, "decisions":decisions}


def fingerprint(job, speaker_id):
    # Labels, confirmation flags, and turn IDs do not change the sampled audio.
    spans = [[t["speaker_id"], t["start_us"], t["end_us"]] for t in job.get("speaker_turns", [])]
    return digest([job["source_hash"], MODEL, speaker_id, job.get("duration_us", 0), spans])


def _fingerprint_matches(value, job, speaker_id):
    legacy = digest([job["source_hash"], MODEL, speaker_id, job.get("speaker_turns", [])])
    return value in (fingerprint(job, speaker_id), legacy)


def _clean_voice_spans(job, speaker_id, minimum=3_000_000):
    turns = job.get("speaker_turns", [])
    intervals = []
    for turn in turns:
        if turn["speaker_id"] != speaker_id:
            continue
        clean = [(turn["start_us"], turn["end_us"])]
        for other in turns:
            if other["speaker_id"] == speaker_id:
                continue
            clean = [(x,y) for a,b in clean for x,y in
                     ((a,min(b,other["start_us"])), (max(a,other["end_us"]),b)) if y > x]
        for a,b in clean:
            begin = a + (150_000 if a > 0 else 0)
            end = b - (150_000 if b != job.get("duration_us",0) else 0)
            if end-begin >= minimum:
                intervals.append((begin,end))
    return intervals


def voice_windows(job, speaker_id):
    intervals = _clean_voice_spans(job, speaker_id)
    selected = []
    for a,b in sorted(intervals, key=lambda span: -(span[1]-span[0])):
        count = min(3-len(selected), (b-a)//3_000_000)
        if not count:
            continue
        length = min(6_000_000, (b-a)//count)
        start = a + ((b-a)-length*count)//2
        for index in range(count):
            window = (start+index*length, start+(index+1)*length)
            if not any(window[0] < end and window[1] > begin for begin,end in selected):
                selected.append(window)
        if len(selected) == 3:
            break
    return sorted(selected) if len(selected) >= 2 else []


def pooled_voice_windows(job, speaker_id):
    from .readiness import _union
    spans = sorted(_union(_clean_voice_spans(job, speaker_id, 350_000)),
                   key=lambda span:-(span[1]-span[0]))[:24]
    total = min(18_000_000, sum(b-a for a,b in spans))
    count = min(3, total//3_000_000)
    if count < 2:
        return []
    length = total//count
    windows, current, remaining = [], [], length
    for start, end in spans:
        while start < end and len(windows) < count:
            stop = min(end, start+remaining)
            current.append((start, stop))
            remaining -= stop-start
            start = stop
            if not remaining:
                windows.append(current)
                current, remaining = [], length
        if len(windows) == count:
            break
    return windows


def cache_evidence(store, job, speaker_id, evidence):
    data = {**evidence, "vectors":[_normal(v) for v in evidence["vectors"]]}
    if data.get("prototype"):
        data["prototype"] = _normal(data["prototype"])
    if not _valid_evidence(data):
        raise ValueError("Insufficient or incompatible local voice evidence")
    with store.connection() as db:
        from .profiles import _read
        db.execute("BEGIN IMMEDIATE")
        if not _read(db,job["episode"]["feed"]).get("voice_matching_enabled"):
            raise ValueError("Local voice matching was turned off; comparison fingerprints were not saved")
        db.execute("INSERT INTO voice_queries VALUES(?,?,?,?) ON CONFLICT(job_id,speaker_id) DO UPDATE SET "
                   "fingerprint=excluded.fingerprint,data=excluded.data",
                   (job["id"],speaker_id,fingerprint(job,speaker_id),json.dumps(data)))


def set_settings(store, feed, revision, enabled, recurring_hosts):
    from .profiles import _read, _write
    from .store import Conflict
    with store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        profile = _read(db,feed)
        if profile["revision"] != revision:
            raise Conflict("Podcast settings changed; reload before changing voice matching")
        if not set(recurring_hosts).issubset({p["id"] for p in profile["people"]}):
            raise ValueError("Choose recurring hosts from this podcast's confirmed people")
        profile["voice_matching_enabled"] = enabled
        if not enabled:
            profile["auto_reuse_hosts_enabled"] = False
        for person in profile["people"]:
            person["recurring_host"] = person["id"] in recurring_hosts
        _write(db, profile)
        if not enabled:
            for row in db.execute("SELECT id,data FROM jobs").fetchall():
                if show_key(json.loads(row["data"])["episode"]["feed"]) == profile["feed"]:
                    db.execute("DELETE FROM voice_queries WHERE job_id=?", (row["id"],))


def set_host_settings(store, feed, revision, auto_reuse_hosts_enabled, *,
                      recurring_hosts=None, voice_matching_enabled=None):
    """Explicit, revision-checked per-show permission; references/rights are preserved."""
    from .profiles import _read, _write, get_show_profile
    from .store import Conflict
    with store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        profile = _read(db, feed)
        if profile["revision"] != revision:
            raise Conflict("Podcast settings changed; reload before changing recurring-host reuse")
        if voice_matching_enabled is not None:
            profile["voice_matching_enabled"] = voice_matching_enabled
        if auto_reuse_hosts_enabled and not profile.get("voice_matching_enabled"):
            raise ValueError("Enable local voice matching before permitting recurring-host reuse")
        if recurring_hosts is not None:
            if not set(recurring_hosts).issubset({p["id"] for p in profile["people"]}):
                raise ValueError("Choose recurring hosts from this podcast's confirmed people")
            for person in profile["people"]:
                person["recurring_host"] = person["id"] in recurring_hosts
        profile["auto_reuse_hosts_enabled"] = bool(auto_reuse_hosts_enabled)
        _write(db, profile)
        if not profile.get("voice_matching_enabled"):
            db.execute("DELETE FROM voice_queries WHERE job_id IN "
                       "(SELECT id FROM jobs WHERE json_extract(data,'$.episode.feed')=?)", (profile["feed"],))
    return get_show_profile(store, feed)


def remember_reference(store, job, speaker_id, evidence, *, consent=False, profile_revision=None):
    if not consent:
        raise ValueError("Explicit permission/consent is required to save a local voice reference")
    if not _stable_reference(evidence):
        raise InsufficientVoice("Need consistent clean voice windows to save a reusable host reference")
    from .profiles import get_show_profile
    from .store import Conflict
    latest = store.get(job["id"])
    if latest["revision"] != job["revision"]:
        raise Conflict("Episode changed during voice analysis; confirm this reference again")
    profile = get_show_profile(store,job["episode"]["feed"])
    group = next((g for g in latest.get("speakers", []) if g["id"] == speaker_id), {})
    if _inferred_sample(latest, speaker_id):
        raise ValueError("Choose a human-confirmed sample, not an inferred host assignment")
    person = next((p for p in profile["people"] if p["id"] == group.get("person_id")), None)
    if not profile.get("voice_matching_enabled") or not person or not person["rights_confirmed"] or not (
            group.get("confirmed") and group.get("portrait_confirmed")):
        raise ValueError("Enable local matching and explicitly map this voice to a confirmed podcast person first")
    cache_evidence(store,job,speaker_id,evidence)
    identity = digest([profile["feed"], person["id"], job["id"], speaker_id])
    data = {**evidence, "consent":True, "fingerprint":fingerprint(job,speaker_id),
            "title":job["title"], "speaker_label":group["label"]}
    with store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        from .profiles import _read
        current = db.execute("SELECT data FROM jobs WHERE id=?", (job["id"],)).fetchone()
        latest_profile = _read(db,profile["feed"])
        if (json.loads(current["data"])["revision"] != job["revision"] or
                profile_revision is not None and latest_profile["revision"] != profile_revision or
                not latest_profile.get("voice_matching_enabled") or
                not any(p["id"] == person["id"] and p["rights_confirmed"] for p in latest_profile["people"])):
            raise Conflict("Episode or voice permissions changed; confirm this reference again")
        existing = db.execute("SELECT id FROM voice_references WHERE feed=? AND person_id=?",
                              (profile["feed"],person["id"])).fetchall()
        if len(existing) >= 3 and identity not in {row["id"] for row in existing}:
            raise ValueError("Keep at most three voice references per person; remove an older one first")
        db.execute("INSERT INTO voice_references VALUES(?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET data=excluded.data",
                   (identity,profile["feed"],person["id"],job["id"],speaker_id,json.dumps(data)))
        db.execute("DELETE FROM voice_queries WHERE job_id=? AND speaker_id=?", (job["id"],speaker_id))


def forget_reference(store, feed, reference_id, *, revision=None):
    from .profiles import _read, _write
    from .store import Conflict
    with store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        profile = _read(db, feed)
        if revision is not None and profile["revision"] != revision:
            raise Conflict("Podcast people changed; reload before removing a host reference")
        row = db.execute("SELECT job_id,person_id FROM voice_references WHERE feed=? AND id=?",
                         (show_key(feed),reference_id)).fetchone()
        if row and db.execute("SELECT 1 FROM tasks WHERE job_id=? AND kind='voice-reference' "
                              "AND status IN ('queued','running')", (row["job_id"],)).fetchone():
            raise Conflict("Wait for this voice capture to finish before removing its reference")
        if not db.execute("DELETE FROM voice_references WHERE feed=? AND id=?",
                          (show_key(feed),reference_id)).rowcount:
            raise ValueError("Choose a saved voice reference in this podcast")
        if revision is not None or profile.get("host_fingerprint_consent"):
            suppressed = set(profile.get("host_capture_suppressed", []))
            suppressed.add(row["person_id"])
            profile["host_capture_suppressed"] = sorted(suppressed)
            _write(db, profile)


def _inferred_sample(job, speaker_id):
    state = job.get("host_reuse", {})
    if speaker_id not in state.get("assignments", {}):
        return False
    group = next((g for g in job.get("speakers", []) if g["id"] == speaker_id), {})
    human = state.get("human_confirmations", {}).get(speaker_id, {})
    return not (human.get("person_id") == group.get("person_id") and
                human.get("fingerprint") == fingerprint(job, speaker_id))


def _reference_reason(data, source, speaker_id, person_id, people):
    group = next((g for g in source.get("speakers", []) if g["id"] == speaker_id), {})
    if person_id not in people:
        return "person_or_rights_missing"
    if not source:
        return "source_missing"
    if group.get("person_id") != person_id:
        return "person_changed"
    if group.get("not_main") or not (group.get("confirmed") and group.get("portrait_confirmed")):
        return "sample_not_confirmed"
    if _inferred_sample(source, speaker_id):
        return "inferred_sample"
    if data.get("consent") is not True:
        return "consent_missing"
    if data.get("model") != MODEL:
        return "model_changed"
    if not _fingerprint_matches(data.get("fingerprint"), source, speaker_id):
        return "source_changed"
    if not _valid_evidence(data):
        return "insufficient_evidence"
    if not _stable_reference(data):
        return "inconsistent_windows"
    return "ready"


def _reference_state(store, job, profile, *, db=None):
    def read(db):
        rows = db.execute("SELECT v.*,j.data AS source_job FROM voice_references v LEFT JOIN jobs j ON j.id=v.job_id "
                          "WHERE v.feed=?", (profile["feed"],)).fetchall()
        queries = db.execute("SELECT * FROM voice_queries WHERE job_id=?", (job["id"],)).fetchall()
        return rows, queries
    if db is None:
        with store.connection() as connection:
            rows, queries = read(connection)
    else:
        rows, queries = read(db)
    references, usable = [], []
    people = {p["id"]:p for p in profile["people"] if p["rights_confirmed"]}
    for row in rows:
        data, source = json.loads(row["data"]), json.loads(row["source_job"] or "{}")
        reason = _reference_reason(data, source, row["speaker_id"], row["person_id"], people)
        valid = reason == "ready"
        references.append({"id":row["id"], "person_id":row["person_id"], "title":data.get("title", ""),
                           "job_id":row["job_id"], "speaker_id":row["speaker_id"],
                           "speaker_label":data.get("speaker_label", ""), "seconds":data.get("seconds", 0),
                           "usable":valid, "reason":reason})
        if valid and row["job_id"] != job["id"]:
            usable.append({**data,"person_id":row["person_id"],"reference_id":row["id"],
                           "reference_digest":digest(data),
                           "recurring_host":bool(people[row["person_id"]].get("recurring_host"))})
    return references, usable, queries, people


def _reference_key(usable):
    return digest(sorted((r["reference_id"], r["reference_digest"], r["recurring_host"]) for r in usable))


def _comparison_plan(job, usable, queries):
    from .voice_passages import SHORT_US
    context = _reference_key(usable)
    totals = {}
    for turn in job.get("speaker_turns", []):
        identity = turn.get("speaker_id")
        totals[identity] = totals.get(identity,0)+turn["end_us"]-turn["start_us"]
    neighbors = digest([(g["id"],g.get("person_id"),g.get("confirmed"),
                         g.get("portrait_confirmed"),g.get("not_main")) for g in job.get("speakers", [])])
    cached = {r["speaker_id"]:r for r in queries}
    state = job.get("host_reuse", {})
    pending = []
    for group in job.get("speakers", []):
        identity = group["id"]
        # A previous mapping (including a deliberate undo) must never be refilled.
        if (group.get("person_id") or group.get("confirmed") or group.get("not_main") or group.get("same_voice_as")
                or group.get("review_required")
                or identity in state.get("assignments", {})
                or any(g.get("person_id") for h in job.get("_assignment_history", job.get("history", [])) for g in h.get("speakers", [])
                       if g["id"] == identity)):
            continue
        key = digest([fingerprint(job, identity), context])
        if 0 < totals.get(identity,0) < SHORT_US:
            key = digest([key,neighbors,AUTO_POLICY])
        row = cached.get(identity)
        fresh = bool(row and _fingerprint_matches(row["fingerprint"], job, identity)
                     and _valid_evidence(json.loads(row["data"])))
        if state.get("attempted", {}).get(identity) == key:
            policy = state.get("policies", {}).get(identity)
            if policy == AUTO_POLICY or not fresh and (
                    policy != "relative-host-v1" or not pooled_voice_windows(job, identity)):
                continue
        pending.append((identity, key, fresh))
    from .voice_passages import pending as passages_pending, context as passage_context, POLICY
    if passages_pending(job):
        pending.append(("", digest([passage_context(job), POLICY, context]), False))
    return pending[:MAX_COMPARISON_GROUPS]


def describe(store, job):
    from .readiness import likely_guest
    from .profiles import get_show_profile
    profile = get_show_profile(store,job["episode"]["feed"])
    references, usable, queries, people = _reference_state(store, job, profile)
    suggestions = []
    if profile.get("voice_matching_enabled"):
        groups = {g["id"]:g for g in job.get("speakers", [])}
        for row in queries:
            group = groups.get(row["speaker_id"])
            if (not group or group.get("person_id") or group.get("not_main") or group.get("confirmed") or
                    not _fingerprint_matches(row["fingerprint"], job, row["speaker_id"])):
                continue
            match = best_match(json.loads(row["data"]),usable)
            if match and people[match["person_id"]].get("recurring_host", False):
                person = people[match["person_id"]]
                suggestions.append({**match,"speaker_id":row["speaker_id"],"name":person["name"],
                                    "recurring_host":person.get("recurring_host",False)})
    assignments = job.get("host_reuse", {}).get("assignments", {})
    mapped = [{**assignments[g["id"]], "speaker_id":g["id"]} for g in job.get("speakers", [])
              if g["id"] in assignments and g.get("person_id") == assignments[g["id"]].get("person_id")
              and g.get("portrait_confirmed") and g.get("confirmed")]
    hosts_available = any(people[r["person_id"]].get("recurring_host") for r in usable)
    pending = _comparison_plan(job, usable, queries) if hosts_available else []
    with store.connection() as db:
        task = db.execute("SELECT id,status FROM tasks WHERE job_id=? AND kind='voice-match' "
                          "AND json_extract(input,'$.host_reuse')=1 AND status IN ('queued','running') "
                          "ORDER BY created DESC LIMIT 1", (job["id"],)).fetchone()
        from .host_followup import status
        followup = status(store, db, job, profile, usable, pending, task)
    defaults = [{**assignments[g["id"]], "speaker_id":g["id"]} for g in job.get("speakers", [])
                if g["id"] in assignments and (g.get("not_main") or g.get("same_voice_as"))]
    return {"enabled":bool(profile.get("voice_matching_enabled")),
            "auto_reuse_hosts_enabled":bool(profile.get("auto_reuse_hosts_enabled", False)),
            "mapped_groups":mapped, "references":references, "defaults":defaults,
            "likely_guest_id":likely_guest(job),
            "suggestions":suggestions, "cached_groups":len(queries),
            "comparison":{"eligible_groups":len(pending), "references_ready":hosts_available,
                          "automatic_followup":followup,
                          "group_limit":MAX_COMPARISON_GROUPS,
                          "task_id":task["id"] if task else None,
                          "status":("disabled" if not (profile.get("voice_matching_enabled") and
                                     profile.get("auto_reuse_hosts_enabled")) else
                                    task["status"] if task else
                                    "setup_required" if not hosts_available else
                                    "eligible" if pending else "complete")},
            "model":"Local TitaNet-S; cosine similarity, not identity confidence"}


def _sample_reason(store, job, group, person_id):
    if (group.get("person_id") != person_id or not group.get("confirmed") or
            not group.get("portrait_confirmed") or group.get("not_main")):
        return "sample_not_confirmed"
    if _inferred_sample(job, group["id"]):
        return "inferred_sample"
    if not voice_windows(job, group["id"]):
        return "insufficient_clean_windows"
    directory = store.root / "jobs" / job["id"]
    source = directory / job.get("source", "")
    if not job.get("source_hash") or source.resolve().parent != directory or not source.is_file():
        return "source_missing"
    return "ready"


def host_setup(store, feed):
    """Bounded metadata-only People setup; never open/decode a recording."""
    from .profiles import get_show_profile
    from .host_initialization import available
    profile = get_show_profile(store, feed)
    references, _, _, _ = _reference_state(store, {"id":""}, profile)
    with store.connection() as db:
        rows = db.execute("SELECT data FROM jobs WHERE json_extract(data,'$.episode.feed')=? "
                          "ORDER BY rowid DESC LIMIT 100", (profile["feed"],)).fetchall()
        active = db.execute("SELECT input FROM tasks WHERE kind='voice-reference' "
                            "AND status IN ('queued','running')").fetchall()
        captures = db.execute("SELECT id,status,input FROM tasks WHERE kind='voice-reference' "
                              "AND json_extract(input,'$.host_setup')=1 AND json_extract(input,'$.feed')=? "
                              "ORDER BY created DESC LIMIT 100", (profile["feed"],)).fetchall()
        running = {r["id"] for r in db.execute("SELECT id FROM tasks WHERE status IN ('queued','running')")}
    initializing = {sample["person_id"] for row in active
                    for sample in json.loads(row["input"]).get("samples", [])
                    if json.loads(row["input"]).get("feed") == profile["feed"]}
    if (profile.get("host_fingerprint_consent") and profile.get("voice_matching_enabled") and
            profile.get("auto_reuse_hosts_enabled")):
        initializing.update(person_id for row in rows
                            for person_id, request in json.loads(row["data"]).get(
                                "host_reuse", {}).get("reference_requests", {}).items()
                            if request.get("profile_revision") == profile["revision"] and
                            person_id not in profile.get("host_capture_suppressed", []))
    last_capture = {}
    for row in captures:
        for sample in json.loads(row["input"])["samples"]:
            last_capture.setdefault(sample["person_id"], {"task_id":row["id"], "status":row["status"]})
    hosts = []
    for person in profile["people"]:
        if not person.get("recurring_host"):
            continue
        refs = [r for r in references if r["person_id"] == person["id"]]
        candidates, options, reasons, candidate_count = [], [], {}, 0
        ready = any(r["usable"] for r in refs)
        if not ready:
            for row in rows:
                source = json.loads(row["data"])
                for group in source.get("speakers", []):
                    if group.get("person_id") != person["id"]:
                        continue
                    reason = _sample_reason(store, source, group, person["id"])
                    if reason == "ready" and person.get("rights_confirmed"):
                        candidate_count += 1
                        if len(candidates) < 3:
                            candidates.append({"person_id":person["id"], "job_id":source["id"],
                                               "speaker_id":group["id"], "revision":source["revision"],
                                               "title":source["title"], "speaker_label":group["label"]})
                            options.append({"job_id":source["id"], "speaker_id":group["id"],
                                            "fingerprint":fingerprint(source, group["id"]),
                                            "source_epoch":source.get("source_epoch", 0)})
                    else:
                        reasons[reason] = reasons.get(reason, 0) + 1
        last = last_capture.get(person["id"])
        failed = bool(last and last["status"] in ("failed", "cancelled", "interrupted")
                      and person["id"] not in initializing)
        learned = profile.get("host_reference_initialization", {}).get(person["id"], {})
        learning_available = not ready and available(profile, person["id"], options)
        if ready:
            learned = {**learned, "status":"ready", "reason":"Voice ready"}
        elif learning_available and learned.get("status") in ("waiting", "error"):
            learned = {**learned, "status":"available", "reason":"New confirmed speech is available"}
        elif (learned.get("status") == "running" and person["id"] not in initializing and
              (learned.get("task_id") and learned["task_id"] not in running or
               not learned.get("task_id") and time.time()-learned.get("started", 0) >= 300)):
            learned = {**learned, "status":"error", "reason":"Local capture was interrupted; retry in People"}
        status = ("ready" if ready else "initializing" if person["id"] in initializing else
                  "missing_clean_evidence" if failed or learned.get("status") in ("waiting", "error") else
                  "setup_required" if candidates else "missing_clean_evidence")
        hosts.append({"person_id":person["id"], "name":person["name"], "status":status,
                      "reference_count":len(refs), "usable_reference_count":sum(r["usable"] for r in refs),
                      "references":refs,
                      "auto_capture_suppressed":person["id"] in profile.get("host_capture_suppressed", []),
                      "invalid_reasons":[r["reason"] for r in refs if not r["usable"]],
                      "sample_rejections":reasons, "candidates":candidates,
                      "candidate_count":candidate_count,
                      "learning_available":learning_available,
                      "initialization":{k:learned[k] for k in ("status", "reason", "tried") if k in learned},
                      "last_capture":last,
                      "consent_required":not ready and status != "initializing" and
                                         not profile.get("host_fingerprint_consent"),
                      "reason":("Reusable local reference is current." if ready else
                                "Local capture is queued or waiting for existing local work." if
                                status == "initializing" else
                                learned["reason"] if learned.get("status") in ("waiting", "error") else
                                "Local capture did not produce a usable reference; check the local task "
                                "or wait for more confirmed speech." if failed else
                                "Known host speech will be learned automatically during preparation."
                                if candidates else
                                "No suitable human-confirmed source with two clean windows was found "
                                "in the latest 100 prepared episodes. Waiting for confirmed speech.")})
    return {"feed":profile["feed"], "revision":profile["revision"],
            "enabled":bool(profile.get("voice_matching_enabled")),
            "auto_reuse_hosts_enabled":bool(profile.get("auto_reuse_hosts_enabled")),
            "host_fingerprint_consent":bool(profile.get("host_fingerprint_consent")),
            "recognition_enabled":all(profile.get(k) for k in ("voice_matching_enabled",
                                      "auto_reuse_hosts_enabled", "host_fingerprint_consent")),
            "consent_required":any(h["consent_required"] for h in hosts),
            "setup_complete":bool(hosts) and all(h["status"] == "ready" for h in hosts),
            "candidate_episode_limit":100, "hosts":hosts}


def queue_host_setup(store, feed, revision, samples, *, consent=False, persist_consent=False):
    """Capture selected examples; separately permit future human actions, never a history scan."""
    from .profiles import _read
    from .store import Conflict
    if not consent or (not samples and not persist_consent) or len(samples) > 10:
        raise ValueError("Select up to ten human-confirmed host examples and allow their local fingerprints")
    if len({s["person_id"] for s in samples}) != len(samples):
        raise ValueError("Select only one example per recurring host")
    with store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        profile = _read(db, feed)
        if profile["revision"] != revision:
            raise Conflict("Podcast people changed; reload host setup")
        if not (profile.get("voice_matching_enabled") and profile.get("auto_reuse_hosts_enabled")):
            raise ValueError("Enable this podcast's matching and recurring-host reuse permissions first")
        from .profiles import _write
        profile_changed = False
        if persist_consent and not profile.get("host_fingerprint_consent"):
            profile["host_fingerprint_consent"] = True
            profile_changed = True
        people = {p["id"]:p for p in profile["people"] if p.get("recurring_host") and p["rights_confirmed"]}
        grouped = {}
        for sample in samples:
            source = store.get(sample["job_id"])
            if source["revision"] != sample["revision"]:
                raise Conflict("Selected host sample changed; reload host setup")
            group = next((g for g in source.get("speakers", []) if g["id"] == sample["speaker_id"]), {})
            if (show_key(source["episode"]["feed"]) != profile["feed"] or sample["person_id"] not in people
                    or _sample_reason(store, source, group, sample["person_id"]) != "ready"):
                raise ValueError("Choose a clean human-confirmed recurring-host example from this podcast")
            refs, _, _, _ = _reference_state(store, {"id":""}, profile, db=db)
            if any(r["person_id"] == sample["person_id"] and r["usable"] for r in refs):
                continue
            grouped.setdefault(source["id"], []).append(sample)
        suppressed = set(profile.get("host_capture_suppressed", []))
        restored = suppressed - {s["person_id"] for s in samples}
        if restored != suppressed:
            profile["host_capture_suppressed"] = sorted(restored)
            profile_changed = True
        active = [json.loads(row["input"]) for row in db.execute(
            "SELECT input FROM tasks WHERE kind='voice-reference' AND status IN ('queued','running')")]
        selected = {s["person_id"] for group in grouped.values() for s in group}
        if any(s["person_id"] in selected for task in active if task.get("feed") == profile["feed"]
               for s in task.get("samples", [])):
            raise Conflict("This host already has local reference setup queued or running")
        if profile_changed:
            _write(db, profile)
            profile["revision"] += 1
        tasks = [store.enqueue_in(db, job_id, "voice-reference",
                 {"host_setup":True, "feed":profile["feed"], "profile_revision":profile["revision"],
                  "revision":group[0]["revision"], "samples":group, "consent":True})
                 for job_id, group in grouped.items()]
    return {"task_ids":tasks, "status":"queued" if tasks else "complete",
            "revision":profile["revision"], "host_fingerprint_consent":bool(profile.get("host_fingerprint_consent"))}


def set_capture_consent(store, feed, revision, enabled):
    from .profiles import _read, _write
    from .store import Conflict
    with store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        profile = _read(db, feed)
        if profile["revision"] != revision:
            raise Conflict("Podcast people changed; reload fingerprint permission")
        if enabled and not (profile.get("voice_matching_enabled") and profile.get("auto_reuse_hosts_enabled")):
            raise ValueError("Enable this podcast's matching and recurring-host reuse permissions first")
        if bool(profile.get("host_fingerprint_consent")) != enabled:
            profile["host_fingerprint_consent"] = enabled
            _write(db, profile)
    return host_setup(store, feed)


def request_host_capture(store, job, speaker_id, person_id):
    """Record only this human action, never discover/enroll historical episodes."""
    from .profiles import _read
    with store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        current = json.loads(db.execute("SELECT data FROM jobs WHERE id=?", (job["id"],)).fetchone()["data"])
        profile = _read(db, current["episode"]["feed"])
        if (current["revision"] != job["revision"] or not profile.get("host_fingerprint_consent") or
                not profile.get("voice_matching_enabled") or not profile.get("auto_reuse_hosts_enabled") or
                person_id in profile.get("host_capture_suppressed", [])):
            return
        person = next((p for p in profile["people"] if p["id"] == person_id and p.get("recurring_host")
                       and p["rights_confirmed"]), None)
        group = next((g for g in current["speakers"] if g["id"] == speaker_id), {})
        if not person or _sample_reason(store, current, group, person_id) != "ready":
            return
        refs, _, _, _ = _reference_state(store, {"id":""}, profile, db=db)
        if any(r["person_id"] == person_id and r["usable"] for r in refs):
            return
        requests = current.setdefault("host_reuse", {}).setdefault("reference_requests", {})
        requests[person_id] = {"speaker_id":speaker_id, "fingerprint":fingerprint(current, speaker_id),
                               "profile_revision":profile["revision"]}
        save_job(db, current)
    reconcile_host_captures(store, job_id=job["id"])


def reconcile_host_captures(store, *, job_id=None):
    """Bounded worker-only reconciliation of previously requested human captures."""
    from .profiles import _read
    from .host_initialization import active_captures, available, candidates
    with store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        sql = ("SELECT id,data FROM jobs WHERE json_extract(data,'$.host_reuse.reference_requests') "
               "IS NOT NULL AND json_extract(data,'$.host_reuse.reference_requests')<>'{}' "
               "AND NOT EXISTS (SELECT 1 FROM tasks WHERE tasks.job_id=jobs.id "
               "AND status IN ('queued','running'))")
        rows = db.execute(sql + (" AND id=?" if job_id else "") + " LIMIT 32",
                          (job_id,) if job_id else ()).fetchall()
        for row in rows:
            current = json.loads(row["data"])
            profile = _read(db, current["episode"]["feed"])
            requests = current["host_reuse"]["reference_requests"]
            permitted = (profile.get("host_fingerprint_consent") and profile.get("voice_matching_enabled")
                         and profile.get("auto_reuse_hosts_enabled"))
            refs, _, _, _ = _reference_state(store, {"id":""}, profile, db=db)
            ready = {r["person_id"] for r in refs if r["usable"]}
            active = bool(active_captures(db, profile["feed"]))
            choices = None
            people = {p["id"] for p in profile["people"] if p.get("recurring_host") and p["rights_confirmed"]}
            selected = []
            for person_id, request in list(requests.items()):
                identity = request["speaker_id"]
                group = next((g for g in current.get("speakers", []) if g["id"] == identity), {})
                if (not permitted or person_id not in people or person_id in ready or
                        person_id in profile.get("host_capture_suppressed", []) or
                        request.get("profile_revision") != profile["revision"] or
                        request["fingerprint"] != fingerprint(current, identity) or
                        _sample_reason(store, current, group, person_id) != "ready"):
                    requests.pop(person_id)
                    continue
                if active:
                    continue
                if choices is None:
                    choices = candidates(store, profile, db)
                if not available(profile, person_id, choices.get(person_id, [])):
                    requests.pop(person_id)
                    continue
                if len(selected) < 10:
                    selected.append({"person_id":person_id, "job_id":current["id"], "speaker_id":identity,
                                     "revision":current["revision"], "fingerprint":request["fingerprint"]})
                    requests.pop(person_id)
            if selected:
                store.enqueue_in(db, current["id"], "voice-reference",
                                 {"host_setup":True, "automatic_host_capture":True, "feed":profile["feed"],
                                  "automatic_reference_setup":True,
                                  "revision":current["revision"], "profile_revision":profile["revision"],
                                  "consent":True, "samples":selected})
            save_job(db, current)


def queue_host_comparison(store, job_id, revision):
    from .profiles import _read
    from .store import Conflict
    with store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        job = store.get(job_id)
        profile = _read(db, job["episode"]["feed"])
        if job["revision"] != revision:
            raise Conflict("Episode changed; reload before host comparison")
        if not (profile.get("voice_matching_enabled") and profile.get("auto_reuse_hosts_enabled")):
            raise ValueError("Enable this podcast's matching and recurring-host reuse permissions first")
        _, usable, queries, people = _reference_state(store, job, profile, db=db)
        if not any(people[r["person_id"]].get("recurring_host") for r in usable):
            from .host_initialization import active_captures, available, candidates, enabled
            if not enabled(profile):
                raise ValueError("Allow automatic host recognition once in People first")
            if active_captures(db, profile["feed"]):
                raise Conflict("Known host voices are already being prepared; wait for that capture")
            if not any(available(profile, person, options)
                       for person, options in candidates(store, profile, db).items()):
                raise ValueError("Waiting for confirmed host speech; no suitable known sample is available")
        existing = db.execute("SELECT id,input FROM tasks WHERE job_id=? AND kind='voice-match' "
                              "AND status IN ('queued','running')", (job_id,)).fetchone()
        if existing and json.loads(existing["input"]).get("host_reuse"):
            return {"task_id":existing["id"], "status":"queued"}
        if not _comparison_plan(job, usable, queries):
            return {"task_id":None, "status":"complete"}
        task_id = store.enqueue_in(db, job_id, "voice-match",
                                  {"host_reuse":True, "revision":revision,
                                   "profile_revision":profile["revision"],
                                   "references":_reference_key(usable)})
    return {"task_id":task_id, "status":"queued"}


def run_host_task(store, job, inputs, progress, *, task_id=None):
    from .profiles import get_show_profile
    from .store import Conflict
    from .host_initialization import enabled, initialize
    profile = get_show_profile(store, job["episode"]["feed"])
    if inputs.get("automatic_followup"):
        from .host_followup import eligible
        if not enabled(profile) or not eligible(job):
            raise Conflict("Episode or host recognition permission changed; retry matching deliberately")
    if inputs.get("automatic_reference_setup") or inputs.get("host_setup") and enabled(profile):
        if (profile["revision"] != inputs["profile_revision"] or not enabled(profile) or
                inputs.get("automatic_host_capture") and
                inputs.get("source_epoch", 0) != job.get("source_epoch", 0)):
            raise Conflict("Episode or People permissions changed; request host recognition again")
        initialize(store, profile["feed"], progress, task_id=task_id, owner_job=job["id"],
                   retry=inputs.get("retry", False), persons={s["person_id"] for s in inputs["samples"]})
        return store.get(job["id"])
    automatic = inputs.get("automatic_host_capture", False)
    if ((job["revision"] != inputs["revision"] and not automatic) or
            inputs.get("source_epoch", 0) != job.get("source_epoch", 0) or
            profile["revision"] != inputs["profile_revision"] or
            automatic and not profile.get("host_fingerprint_consent") or
            not profile.get("voice_matching_enabled") or not profile.get("auto_reuse_hosts_enabled")):
        raise Conflict("Episode or People permissions changed; request host setup/comparison again")
    if inputs.get("host_setup"):
        for sample in inputs["samples"]:
            refs, _, _, _ = _reference_state(store, {"id":""}, profile)
            if any(r["person_id"] == sample["person_id"] and r["usable"] for r in refs):
                continue
            group = next((g for g in job.get("speakers", []) if g["id"] == sample["speaker_id"]), {})
            person = next((p for p in profile["people"] if p["id"] == sample["person_id"]
                           and p.get("recurring_host") and p["rights_confirmed"]), None)
            if not person or _sample_reason(store, job, group, person["id"]) != "ready":
                raise Conflict("Human-confirmed host example changed; select it again in People")
            if automatic and (sample["fingerprint"] != fingerprint(job, sample["speaker_id"]) or
                              person["id"] in profile.get("host_capture_suppressed", [])):
                raise Conflict("Host sample or its capture permission changed; select it again in People")
            analyze(store, job, progress, speaker_id=sample["speaker_id"], consent=inputs["consent"],
                    profile_revision=inputs["profile_revision"], automatic_host_capture=automatic)
        return store.get(job["id"])
    _, usable, _, _ = _reference_state(store, job, profile)
    if inputs["references"] != _reference_key(usable):
        raise Conflict("Voice references changed; request host comparison again")
    return reuse_hosts(store, job, progress)


def reuse_hosts(store, job, progress):
    """Run only inside preparation or an explicit local task, never GET or analyze.

    Each evidence/reference context is attempted once, including abstentions.
    Manual mapping/undo history always wins, even after references change.
    Provenance lives outside Speaker's strict editable schema and is exposed by
    describe(). Existing assignment/undo history remains the correction path.
    """
    from .profiles import get_show_profile
    from .store import Conflict
    profile = get_show_profile(store, job["episode"]["feed"])
    if not (profile.get("voice_matching_enabled") and profile.get("auto_reuse_hosts_enabled", False)):
        return job
    if profile.get("host_fingerprint_consent"):
        from .host_initialization import initialize
        initialize(store, profile["feed"], progress, owner_job=job["id"])
        profile = get_show_profile(store, job["episode"]["feed"])
    _, usable, queries, people = _reference_state(store, job, profile)
    if not any(people[r["person_id"]].get("recurring_host", False) for r in usable):
        return job
    plan = _comparison_plan(job, usable, queries)
    pending = [identity for identity, _, _ in plan]
    with store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        current = json.loads(db.execute("SELECT data FROM jobs WHERE id=?", (job["id"],)).fetchone()["data"])
        if current["revision"] != job["revision"]:
            raise Conflict("Episode changed before recurring-host comparison")
        state = current.setdefault("host_reuse", {})
        attempted = state.setdefault("attempted", {})
        policies = state.setdefault("policies", {})
        for identity, key, _ in plan:
            attempted[identity] = key
            policies[identity] = AUTO_POLICY
        if not pending:
            return store.get(job["id"])
        state.setdefault("assignments", {})
        save_job(db, current)
    try:
        return _complete_host_comparison(store, job, profile, plan, progress)
    except BaseException:
        # Worker shutdown must not leave unfinished comparisons marked complete.
        with store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            latest = json.loads(db.execute("SELECT data FROM jobs WHERE id=?", (job["id"],)).fetchone()["data"])
            attempted = latest.get("host_reuse", {}).get("attempted", {})
            policies = latest.get("host_reuse", {}).get("policies", {})
            for identity, key, _ in plan:
                if attempted.get(identity) == key:
                    attempted.pop(identity)
                    policies.pop(identity, None)
            save_job(db, latest)
        raise


def _complete_host_comparison(store, job, profile, plan, progress):
    import copy
    from . import voice_passages
    from .profiles import _copy_asset, _read, profile_dir
    from .speakers import resolve_speakers
    from .visuals import featured_people
    from .store import Conflict
    pending = {identity for identity, _, _ in plan}
    missing = [identity for identity, _, fresh in plan if identity and not fresh]
    if missing:
        analyze(store, store.get(job["id"]), progress, group_ids=missing, pool_short=True)
    current = store.get(job["id"])
    if current["revision"] != job["revision"]:
        raise Conflict("Episode changed during recurring-host comparison; manual edits were preserved")
    _, usable, queries, people = _reference_state(store, current, profile)
    samples = {row["speaker_id"]:json.loads(row["data"]) for row in queries
               if _fingerprint_matches(row["fingerprint"], current, row["speaker_id"])}
    outcome = episode_decisions(current, samples, usable)
    candidates = {identity:decision for identity,decision in outcome["decisions"].items()
                  if identity in pending and decision["kind"] != "review"
                  and (decision["kind"] != "person" or decision["person_id"] in people)}
    proposed = copy.deepcopy(current)
    proposed.setdefault("host_reuse", {})["guest_id"] = outcome["guest_id"]
    for group in proposed["speakers"]:
        match = candidates.get(group["id"], {})
        if match.get("kind") == "person":
            person = people[match["person_id"]]
            group.update(person_id=person["id"],name=person["name"],confirmed=True,
                         portrait=person["portrait"],portrait_confirmed=True,not_main=False)
        elif match.get("kind") == "guest":
            group["same_voice_as"] = match["target_speaker_id"]
        elif match.get("kind") == "other":
            group["not_main"] = True
    passage_plan = voice_passages.analyze(store,proposed,usable,samples) if voice_passages.pending(proposed) else None
    for match in candidates.values():
        if match["kind"] != "person":
            continue
        person = people[match["person_id"]]
        _copy_asset(profile_dir(store, profile["feed"]) / "assets",
                    store.job_dir(job["id"]) / "assets", person["portrait"])
    with store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        latest_profile = _read(db, profile["feed"])
        latest = json.loads(db.execute("SELECT data FROM jobs WHERE id=?", (job["id"],)).fetchone()["data"])
        _, latest_usable, _, _ = _reference_state(store, latest, latest_profile, db=db)
        if ({(r["reference_id"], r["reference_digest"]) for r in latest_usable} !=
                {(r["reference_id"], r["reference_digest"]) for r in usable}):
            raise Conflict("Voice references changed during recurring-host comparison")
        if (latest_profile["revision"] != profile["revision"] or
                not latest_profile.get("auto_reuse_hosts_enabled", False) or
                not latest_profile.get("voice_matching_enabled") or latest["revision"] != current["revision"]):
            raise Conflict("Episode or host permissions changed during recurring-host comparison")
        for reference in usable:
            row = db.execute("SELECT v.data,v.speaker_id,j.data AS source FROM voice_references v JOIN jobs j ON j.id=v.job_id "
                             "WHERE v.id=? AND v.feed=?", (reference["reference_id"], profile["feed"])).fetchone()
            source = json.loads(row["source"]) if row else {}
            data = json.loads(row["data"]) if row else {}
            source_group = next((g for g in source.get("speakers", []) if row and
                                 g["id"] == row["speaker_id"]), {})
            if (not row or digest(data) != reference["reference_digest"] or not source_group.get("confirmed") or
                    not source_group.get("portrait_confirmed") or
                    source_group.get("person_id") != reference["person_id"] or
                    not _fingerprint_matches(data.get("fingerprint"), source, source_group["id"])):
                raise Conflict("Voice references changed during recurring-host comparison")
        previous_cues = copy.deepcopy(latest["cues"])
        if candidates or passage_plan:
            latest["history"].append({"speaker_revision":latest["revision"], "cues":previous_cues,
                                  "speakers":copy.deepcopy(latest["speakers"]),
                                  "speaker_turns":copy.deepcopy(latest.get("speaker_turns", [])),
                                  "voice_passages":copy.deepcopy(latest.get("voice_passages", {}))})
        latest["host_reuse"]["guest_id"] = outcome["guest_id"]
        for group in latest["speakers"]:
            match = candidates.get(group["id"])
            if not match:
                continue
            if match["kind"] == "person":
                person = people[match["person_id"]]
                from .photo_credits import person_credits
                latest["asset_credits"] = person_credits(latest,person)
                group.update(person_id=person["id"], name=person["name"], confirmed=True,
                         portrait=person["portrait"], portrait_confirmed=True, crop=person["crop"], not_main=False)
            elif match["kind"] == "guest":
                group["same_voice_as"] = match["target_speaker_id"]
            else:
                group["not_main"] = True
            latest["host_reuse"]["assignments"][group["id"]] = {
                **match, "method":("authorized_local_recurring_host" if match["kind"]=="person" and
                                  people[match["person_id"]].get("recurring_host") else "authorized_local_episode_voice"),
                "model":MODEL, "policy":AUTO_POLICY,
                "reference_ids":[r["reference_id"] for r in usable if r["person_id"] == match["person_id"]],
                "fingerprint":fingerprint(latest, group["id"]), "profile_revision":profile["revision"],
                "reason":match["reason"]}
        if passage_plan:
            from .speakers import assign_cues
            voice_passages.apply(latest,passage_plan)
            latest["cues"] = assign_cues(latest["cues"],voice_passages.effective_turns(latest))
        resolve_speakers(latest)
        if latest["cues"] != previous_cues:
            latest["transcript_revision"] += 1
        latest["visual"] = {**latest.get("visual", {}), "featured":featured_people(latest, list(candidates))}
        if candidates or passage_plan:
            latest["revision"] += 1
        save_job(db, latest)
    return store.get(job["id"])


def extract_evidence(store, job, speaker_id, extractor, *, pool_short=False, scratch=None):
    import numpy as np
    from .media import command
    windows = [[span] for span in voice_windows(job,speaker_id)]
    if not windows and pool_short:
        windows = pooled_voice_windows(job, speaker_id)
    if not windows:
        raise InsufficientVoice("Need at least six seconds in two clean, non-overlapping voice windows")
    vectors, blocks = [], []
    directory = store.job_dir(job["id"])
    source = directory / job["source"]
    if source.resolve().parent != directory or not source.is_file() or file_hash(source) != job["source_hash"]:
        raise ValueError("Original source missing or changed; voice reference refused")
    with tempfile.TemporaryDirectory(prefix="voice-",dir=scratch or directory) as temporary:
        for window in windows:
            parts = []
            for start,end in window:
                path = Path(temporary)/"window.wav"
                command(["ffmpeg","-nostdin","-v","error","-y","-ss",str(start/1e6),"-i",str(source),
                     "-t",str((end-start)/1e6),"-vn","-ac","1","-ar","16000","-c:a","pcm_s16le",str(path)],
                    timeout=90,guard_path=directory)
                with wave.open(str(path)) as audio:
                    parts.append(np.frombuffer(audio.readframes(audio.getnframes()),dtype="<i2").astype(np.float32)/32768)
            samples = np.concatenate(parts)
            if float(np.sqrt(np.mean(samples**2))) < .0001:
                raise InsufficientVoice("Voice window is near-silent; no usable reference was saved")
            stream = extractor.create_stream()
            stream.accept_waveform(16000,samples)
            stream.input_finished()
            if not extractor.is_ready(stream):
                raise InsufficientVoice("Local model found insufficient usable speech in the selected voice")
            vectors.append(list(extractor.compute(stream)))
            blocks.append(samples)
    pooled = extractor.create_stream()
    pooled.accept_waveform(16000,np.concatenate(blocks))
    pooled.input_finished()
    if not extractor.is_ready(pooled):
        raise InsufficientVoice("Local model could not build a stable pooled reference")
    return {"model":MODEL, "seconds":sum((b-a)/1e6 for window in windows for a,b in window), "vectors":vectors,
            "prototype":list(extractor.compute(pooled))}


def analyze(store, job, progress, *, speaker_id=None, consent=False, group_ids=None, profile_revision=None,
            automatic_host_capture=False, pool_short=False):
    import sherpa_onnx
    from .speakers import local_models
    from .profiles import get_show_profile
    if not get_show_profile(store,job["episode"]["feed"]).get("voice_matching_enabled"):
        raise ValueError("Enable optional local voice matching for this podcast first")
    path,_ = local_models(store.root)
    config = sherpa_onnx.SpeakerEmbeddingExtractorConfig(model=str(path/"embedding.onnx"),num_threads=2)
    if not config.validate():
        raise ValueError("Local voice embedding model configuration is invalid")
    extractor = sherpa_onnx.SpeakerEmbeddingExtractor(config)
    groups = [g for g in job.get("speakers", []) if g["id"] == speaker_id or
              speaker_id is None and not g.get("person_id") and not g.get("not_main")]
    if group_ids is not None:
        groups = [g for g in groups if g["id"] in group_ids]
    if speaker_id and not groups:
        raise ValueError("Choose an existing, explicitly mapped voice fragment")
    for index,group in enumerate(groups):
        progress(index/max(1,len(groups)),f"Comparing {group['label']} locally; no identity is being assigned")
        try:
            data = extract_evidence(store,job,group["id"],extractor,pool_short=pool_short and speaker_id is None)
        except InsufficientVoice:
            if speaker_id:
                raise
            continue
        if speaker_id:
            if automatic_host_capture:
                from .store import Conflict
                latest = store.get(job["id"])
                latest_group = next((g for g in latest.get("speakers", []) if g["id"] == speaker_id), {})
                if (latest.get("source_epoch", 0) != job.get("source_epoch", 0) or
                        fingerprint(latest, speaker_id) != fingerprint(job, speaker_id) or
                        _sample_reason(store, latest, latest_group, group["person_id"]) != "ready"):
                    raise Conflict("Human-confirmed sample changed during local capture; no reference saved")
                job = latest
            remember_reference(store,job,speaker_id,data,consent=consent,profile_revision=profile_revision)
        else:
            cache_evidence(store,job,group["id"],data)
    progress(1,"Local acoustic comparison complete; confirm or correct suggestions yourself")
