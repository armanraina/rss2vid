"""Local acoustic suggestions and separately permissioned preparation-only host reuse."""
import json
import math
import tempfile
import wave
from pathlib import Path

from .audio import show_key
from .models import digest, file_hash
from .speakers import MODEL_HASHES

MODEL = MODEL_HASHES["embedding.onnx"]
MIN_SCORE, MIN_MARGIN, MIN_WINDOW_SCORE = .68, .15, .60
AUTO_SCORE, AUTO_MARGIN, AUTO_WINDOW_SCORE = .88, .22, .82


class InsufficientVoice(ValueError):
    pass


def _normal(vector):
    if not vector or any(not math.isfinite(float(x)) for x in vector):
        raise ValueError("Invalid local voice vector")
    norm = math.sqrt(sum(float(x)**2 for x in vector))
    if not norm:
        raise ValueError("Empty local voice vector")
    return [float(x)/norm for x in vector]


def best_match(query, references, *, automatic=False):
    vectors = [_normal(v) for v in query.get("vectors", [])]
    if query.get("model") != MODEL or query.get("seconds", 0) < 6 or len(vectors) < 2:
        return None
    by_person = {}
    for ref in references:
        if ref.get("model", MODEL) != MODEL:
            continue
        examples = [v for v in ref["vectors"] + ([ref["prototype"]] if ref.get("prototype") else [])
                    if len(v) == len(vectors[0])]
        if not examples:
            continue
        by_person.setdefault(ref["person_id"], []).extend(_normal(v) for v in examples)
    scores = {}
    for person_id, examples in by_person.items():
        scores[person_id] = [max(sum(a*b for a,b in zip(vector, example)) for example in examples
                                if len(example) == len(vector)) for vector in vectors]
    ranking = sorted(scores, key=lambda person: -sum(scores[person])/len(vectors))
    if not ranking:
        return None
    best = ranking[0]
    score = sum(scores[best])/len(vectors)
    runner_up = sum(scores[ranking[1]])/len(vectors) if len(ranking) > 1 else 0
    floor, margin, window = ((AUTO_SCORE, AUTO_MARGIN, AUTO_WINDOW_SCORE) if automatic else
                             (MIN_SCORE, MIN_MARGIN, MIN_WINDOW_SCORE))
    if (score < floor or score-runner_up < margin or min(scores[best]) < window
            or any(scores[person][i] > scores[best][i] for person in ranking[1:] for i in range(len(vectors)))):
        return None
    return {"person_id":best, "similarity":round(score, 3), "margin":round(score-runner_up, 3)}


def fingerprint(job, speaker_id):
    return digest([job["source_hash"], MODEL, speaker_id, job.get("speaker_turns", [])])


def voice_windows(job, speaker_id):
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
            if end-begin >= 3_000_000:
                intervals.append((begin,end))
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


def cache_evidence(store, job, speaker_id, evidence):
    data = {**evidence, "vectors":[_normal(v) for v in evidence["vectors"]]}
    if data.get("prototype"):
        data["prototype"] = _normal(data["prototype"])
    if (data["model"] != MODEL or not 6 <= data["seconds"] <= 18.1 or
            not 2 <= len(data["vectors"]) <= 3 or len({len(v) for v in data["vectors"]}) != 1):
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


def remember_reference(store, job, speaker_id, evidence, *, consent=False):
    if not consent:
        raise ValueError("Explicit permission/consent is required to save a local voice reference")
    from .profiles import get_show_profile
    from .store import Conflict
    latest = store.get(job["id"])
    if latest["revision"] != job["revision"]:
        raise Conflict("Episode changed during voice analysis; confirm this reference again")
    profile = get_show_profile(store,job["episode"]["feed"])
    group = next((g for g in latest.get("speakers", []) if g["id"] == speaker_id), {})
    person = next((p for p in profile["people"] if p["id"] == group.get("person_id")), None)
    if not profile.get("voice_matching_enabled") or not person or not person["rights_confirmed"] or not (
            group.get("confirmed") and group.get("portrait_confirmed")):
        raise ValueError("Enable local matching and explicitly map this voice to a confirmed podcast person first")
    cache_evidence(store,job,speaker_id,evidence)
    identity = digest([profile["feed"], person["id"], job["id"], speaker_id])
    data = {**evidence, "fingerprint":fingerprint(job,speaker_id),
            "title":job["title"], "speaker_label":group["label"]}
    with store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        from .profiles import _read
        current = db.execute("SELECT data FROM jobs WHERE id=?", (job["id"],)).fetchone()
        latest_profile = _read(db,profile["feed"])
        if (json.loads(current["data"])["revision"] != job["revision"] or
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


def forget_reference(store, feed, reference_id):
    from .store import Conflict
    with store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT job_id FROM voice_references WHERE feed=? AND id=?",
                         (show_key(feed),reference_id)).fetchone()
        if row and db.execute("SELECT 1 FROM tasks WHERE job_id=? AND kind='voice-reference' "
                              "AND status IN ('queued','running')", (row["job_id"],)).fetchone():
            raise Conflict("Wait for this voice capture to finish before removing its reference")
        if not db.execute("DELETE FROM voice_references WHERE feed=? AND id=?",
                          (show_key(feed),reference_id)).rowcount:
            raise ValueError("Choose a saved voice reference in this podcast")


def _reference_state(store, job, profile):
    with store.connection() as db:
        rows = db.execute("SELECT v.*,j.data AS source_job FROM voice_references v JOIN jobs j ON j.id=v.job_id "
                          "WHERE v.feed=?", (profile["feed"],)).fetchall()
        queries = db.execute("SELECT * FROM voice_queries WHERE job_id=?", (job["id"],)).fetchall()
    references, usable = [], []
    people = {p["id"]:p for p in profile["people"] if p["rights_confirmed"]}
    for row in rows:
        data, source = json.loads(row["data"]), json.loads(row["source_job"])
        group = next((g for g in source.get("speakers", []) if g["id"] == row["speaker_id"]), {})
        valid = (row["person_id"] in people and group.get("person_id") == row["person_id"]
                 and group.get("confirmed") and group.get("portrait_confirmed") and data["model"] == MODEL
                 and data["fingerprint"] == fingerprint(source,row["speaker_id"]))
        references.append({"id":row["id"], "person_id":row["person_id"], "title":data["title"],
                           "speaker_label":data["speaker_label"], "seconds":data["seconds"], "usable":bool(valid)})
        if valid and row["job_id"] != job["id"]:
            usable.append({**data,"person_id":row["person_id"],"reference_id":row["id"],
                           "reference_digest":digest(data)})
    return references, usable, queries, people


def describe(store, job):
    from .profiles import get_show_profile
    profile = get_show_profile(store,job["episode"]["feed"])
    references, usable, queries, people = _reference_state(store, job, profile)
    suggestions = []
    if profile.get("voice_matching_enabled"):
        groups = {g["id"]:g for g in job.get("speakers", [])}
        for row in queries:
            group = groups.get(row["speaker_id"])
            if not group or group.get("person_id") or row["fingerprint"] != fingerprint(job,row["speaker_id"]):
                continue
            match = best_match(json.loads(row["data"]),usable)
            if match:
                person = people[match["person_id"]]
                suggestions.append({**match,"speaker_id":row["speaker_id"],"name":person["name"],
                                    "recurring_host":person.get("recurring_host",False)})
    assignments = job.get("host_reuse", {}).get("assignments", {})
    mapped = [{**assignments[g["id"]], "speaker_id":g["id"]} for g in job.get("speakers", [])
              if g["id"] in assignments and g.get("person_id") == assignments[g["id"]]["person_id"]
              and g.get("portrait_confirmed") and g.get("confirmed")]
    return {"enabled":bool(profile.get("voice_matching_enabled")),
            "auto_reuse_hosts_enabled":bool(profile.get("auto_reuse_hosts_enabled", False)),
            "mapped_groups":mapped, "references":references,
            "suggestions":suggestions, "cached_groups":len(queries),
            "model":"Local TitaNet-S; cosine similarity, not identity confidence"}


def reuse_hosts(store, job, progress):
    """Run only inside an explicitly requested preparation, never GET or analyze.

    An attempt is consumed before analysis, even on abstention. Undo/correction
    therefore survives subsequent preparation, opening, and suggestion actions.
    Provenance lives outside Speaker's strict editable schema and is exposed by
    describe(). Existing assignment/undo history remains the correction path.
    """
    from .profiles import _copy_asset, _read, get_show_profile, profile_dir
    from .speakers import resolve_speakers
    from .visuals import featured_people
    from .store import Conflict
    profile = get_show_profile(store, job["episode"]["feed"])
    if not (profile.get("voice_matching_enabled") and profile.get("auto_reuse_hosts_enabled", False)):
        return job
    _, usable, _, people = _reference_state(store, job, profile)
    if not any(people[r["person_id"]].get("recurring_host", False) for r in usable):
        return job
    pending = []
    with store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        current = json.loads(db.execute("SELECT data FROM jobs WHERE id=?", (job["id"],)).fetchone()["data"])
        if current["revision"] != job["revision"]:
            raise Conflict("Episode changed before recurring-host comparison")
        state = current.setdefault("host_reuse", {})
        attempted = state.setdefault("attempted", {})
        for group in current.get("speakers", []):
            identity = group["id"]
            if group.get("person_id") or group.get("confirmed") or group.get("not_main") or identity in attempted:
                continue
            attempted[identity] = fingerprint(current, identity)
            pending.append(identity)
            db.execute("DELETE FROM voice_queries WHERE job_id=? AND speaker_id=?", (job["id"], identity))
        if not pending:
            return store.get(job["id"])
        state.setdefault("assignments", {})
        db.execute("UPDATE jobs SET data=? WHERE id=?", (json.dumps(current), job["id"]))
    # Explicit analyze remains suggestion-only, including on old episodes.
    analyze(store, store.get(job["id"]), progress, group_ids=pending)
    current = store.get(job["id"])
    _, usable, queries, people = _reference_state(store, current, profile)
    candidates = {}
    for row in queries:
        identity = row["speaker_id"]
        if identity not in pending or row["fingerprint"] != fingerprint(current, identity):
            continue
        match = best_match(json.loads(row["data"]), usable, automatic=True)
        if match and people[match["person_id"]].get("recurring_host", False):
            candidates[identity] = match
    if not candidates:
        return current
    for match in candidates.values():
        person = people[match["person_id"]]
        _copy_asset(profile_dir(store, profile["feed"]) / "assets",
                    store.job_dir(job["id"]) / "assets", person["portrait"])
    with store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        latest_profile = _read(db, profile["feed"])
        latest = json.loads(db.execute("SELECT data FROM jobs WHERE id=?", (job["id"],)).fetchone()["data"])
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
                    data.get("fingerprint") != fingerprint(source, source_group["id"])):
                raise Conflict("Voice references changed during recurring-host comparison")
        import copy
        previous_cues = copy.deepcopy(latest["cues"])
        latest["history"].append({"speaker_revision":latest["revision"], "cues":previous_cues,
                                  "speakers":copy.deepcopy(latest["speakers"]),
                                  "speaker_turns":copy.deepcopy(latest.get("speaker_turns", []))})
        for group in latest["speakers"]:
            match = candidates.get(group["id"])
            if not match:
                continue
            person = people[match["person_id"]]
            group.update(person_id=person["id"], name=person["name"], confirmed=True,
                         portrait=person["portrait"], portrait_confirmed=True, crop=person["crop"], not_main=False)
            latest["host_reuse"]["assignments"][group["id"]] = {
                **match, "method":"authorized_local_recurring_host", "model":MODEL,
                "reference_ids":[r["reference_id"] for r in usable if r["person_id"] == person["id"]],
                "fingerprint":fingerprint(latest, group["id"]), "profile_revision":profile["revision"],
                "reason":"Strong agreement across clean current local audio windows and explicitly authorized "
                         "same-show references; separate recurring-host reuse permission enabled."}
        resolve_speakers(latest)
        if latest["cues"] != previous_cues:
            latest["transcript_revision"] += 1
        latest["visual"] = {**latest.get("visual", {}), "featured":featured_people(latest, list(candidates))}
        latest["revision"] += 1
        db.execute("UPDATE jobs SET data=? WHERE id=?", (json.dumps(latest), job["id"]))
    return store.get(job["id"])


def extract_evidence(store, job, speaker_id, extractor):
    import numpy as np
    from .media import command
    windows = voice_windows(job,speaker_id)
    if not windows:
        raise InsufficientVoice("Need at least six seconds in two clean, non-overlapping voice windows")
    vectors, blocks = [], []
    directory = store.job_dir(job["id"])
    source = directory / job["source"]
    if source.resolve().parent != directory or not source.is_file() or file_hash(source) != job["source_hash"]:
        raise ValueError("Original source missing or changed; voice reference refused")
    with tempfile.TemporaryDirectory(prefix="voice-",dir=directory) as temporary:
        for start,end in windows:
            path = Path(temporary)/"window.wav"
            command(["ffmpeg","-nostdin","-v","error","-y","-ss",str(start/1e6),"-i",str(source),
                     "-t",str((end-start)/1e6),"-vn","-ac","1","-ar","16000","-c:a","pcm_s16le",str(path)],
                    timeout=90,guard_path=directory)
            with wave.open(str(path)) as audio:
                samples = np.frombuffer(audio.readframes(audio.getnframes()),dtype="<i2").astype(np.float32)/32768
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
    return {"model":MODEL, "seconds":sum((b-a)/1e6 for a,b in windows), "vectors":vectors,
            "prototype":list(extractor.compute(pooled))}


def analyze(store, job, progress, *, speaker_id=None, consent=False, group_ids=None):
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
            data = extract_evidence(store,job,group["id"],extractor)
        except InsufficientVoice:
            if speaker_id:
                raise
            continue
        if speaker_id:
            remember_reference(store,job,speaker_id,data,consent=consent)
        else:
            cache_evidence(store,job,group["id"],data)
    progress(1,"Local acoustic comparison complete; confirm or correct suggestions yourself")
