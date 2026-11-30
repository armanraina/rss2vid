"""Optional, local-only acoustic suggestions; never automatic speaker identity."""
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


class InsufficientVoice(ValueError):
    pass


def _normal(vector):
    if not vector or any(not math.isfinite(float(x)) for x in vector):
        raise ValueError("Invalid local voice vector")
    norm = math.sqrt(sum(float(x)**2 for x in vector))
    if not norm:
        raise ValueError("Empty local voice vector")
    return [float(x)/norm for x in vector]


def best_match(query, references):
    vectors = [_normal(v) for v in query.get("vectors", [])]
    if query.get("model") != MODEL or query.get("seconds", 0) < 6 or len(vectors) < 2:
        return None
    by_person = {}
    for ref in references:
        examples = ref["vectors"] + ([ref["prototype"]] if ref.get("prototype") else [])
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
    if (score < MIN_SCORE or score-runner_up < MIN_MARGIN or min(scores[best]) < MIN_WINDOW_SCORE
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
        for person in profile["people"]:
            person["recurring_host"] = person["id"] in recurring_hosts
        _write(db, profile)
        if not enabled:
            for row in db.execute("SELECT id,data FROM jobs").fetchall():
                if show_key(json.loads(row["data"])["episode"]["feed"]) == profile["feed"]:
                    db.execute("DELETE FROM voice_queries WHERE job_id=?", (row["id"],))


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


def describe(store, job):
    from .profiles import get_show_profile
    profile = get_show_profile(store,job["episode"]["feed"])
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
            usable.append({**data,"person_id":row["person_id"]})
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
    return {"enabled":bool(profile.get("voice_matching_enabled")), "references":references,
            "suggestions":suggestions, "cached_groups":len(queries),
            "model":"Local TitaNet-S; cosine similarity, not identity confidence"}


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


def analyze(store, job, progress, *, speaker_id=None, consent=False):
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
