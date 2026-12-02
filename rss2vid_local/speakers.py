import copy
import json
import tarfile
from pathlib import Path

from .models import Cue, Speaker, SpeakerTurn, digest, file_hash
from .readiness import guest_root

RELEASE = "https://github.com/k2-fsa/sherpa-onnx/releases/download/"
ARCHIVE_HASH = "24615ee884c897d9d2ba09bb4d30da6bb1b15e685065962db5b02e76e4996488"
MODEL_HASHES = {
    "model.onnx": "220ad67ca923bef2fa91f2390c786097bf305bceb5e261d4af67b38e938e1079",
    "embedding.onnx": "ad4a1802485d8b34c722d2a9d04249662f2ece5d28a7a039063ca22f515a789e",
}
# Sherpa uses complete-link cosine distance: larger thresholds merge more voices.
# .93 reduces recurring-voice fragmentation in the allowlisted channel-variation
# benchmark without increasing measured cross-voice merges. See verify_speaker_tuning.py.
PROFILE = {"runtime": "sherpa-onnx-2.0.2", "threshold": .93, "window_shift_ratio": .1,
           "threads": 4, "min_duration_on": .3, "min_duration_off": .5}


def download_speaker_models(root: Path):
    from .intake import stream_download
    root = Path(root).resolve()
    path = root / "models" / "speakers-v1"
    path.mkdir(parents=True, exist_ok=True)
    archive = path / "segmentation.tar.bz2"
    stream_download(RELEASE + "speaker-segmentation-models/"
                    "sherpa-onnx-pyannote-segmentation-3-0.tar.bz2", archive, 10 * 1024**2, 300)
    if file_hash(archive) != ARCHIVE_HASH:
        raise ValueError("Speaker model archive hash changed; refusing unverified weights")
    with tarfile.open(archive) as files:
        for name, target in [("model.onnx", "model.onnx"), ("LICENSE", "LICENSE.segmentation")]:
            member = files.getmember("sherpa-onnx-pyannote-segmentation-3-0/" + name)
            if not member.isfile() or member.size > 8 * 1024**2:
                raise ValueError("Invalid speaker model archive member")
            with files.extractfile(member) as stream:
                (path / target).write_bytes(stream.read())
    stream_download(RELEASE + "speaker-recongition-models/nemo_en_titanet_small.onnx",
                    path / "embedding.onnx", 50 * 1024**2, 300)
    stream_download("https://raw.githubusercontent.com/NVIDIA-NeMo/NeMo/main/LICENSE",
                    path / "LICENSE.embedding", 32 * 1024, 60)
    for name, expected in MODEL_HASHES.items():
        if file_hash(path / name) != expected:
            raise ValueError("Speaker model hash changed; refusing unverified weights")
    info = {"path": str(path), "hashes": {name: file_hash(path / name) for name in
            [*MODEL_HASHES, "LICENSE.segmentation", "LICENSE.embedding"]}, "profile": PROFILE,
            "segmentation_license": "MIT (CNRS)", "embedding_license": "Apache-2.0 (NVIDIA NeMo)",
            "segmentation_url": RELEASE + "speaker-segmentation-models/",
            "embedding_url": "https://api.ngc.nvidia.com/v2/models/nvidia/nemo/titanet_small"}
    temporary = root / "speaker-model.json.partial"
    temporary.write_text(json.dumps(info, indent=2), encoding="utf-8")
    temporary.replace(root / "speaker-model.json")
    archive.unlink()
    return path


def local_models(root: Path):
    root = Path(root).resolve()
    manifest = root / "speaker-model.json"
    if not manifest.is_file():
        raise ValueError("Speaker models missing. Run speaker-model-download --consent first.")
    info = json.loads(manifest.read_text(encoding="utf-8"))
    if (not isinstance(info, dict) or not isinstance(info.get("path"), str) or
            not isinstance(info.get("hashes"), dict) or
            not all(info["hashes"].get(name) == value for name, value in MODEL_HASHES.items())):
        raise ValueError("Speaker model manifest is invalid; download the models again explicitly")
    path = Path(info["path"]).resolve()
    if not path.is_relative_to(root / "models"):
        raise ValueError("Speaker models must be in the local model directory")
    for name, expected in info["hashes"].items():
        if Path(name).name != name or not (path / name).is_file() or file_hash(path / name) != expected:
            raise ValueError("Speaker model is missing/corrupt; download again explicitly")
    return path, info


def assign_cues(cues: list[dict], turns: list[dict]) -> list[dict]:
    result = []
    ordered = sorted(turns, key=lambda t: t["start_us"])
    first = 0
    for original in cues:
        cue = Cue(**original).model_dump()
        if cue["speaker_override"] or (cue["speaker"] and not cue["speaker_id"]):
            cue["speaker_override"] = True
            result.append(cue)
            continue
        while first < len(ordered) and ordered[first]["end_us"] <= cue["start_us"]:
            first += 1
        scores = {}
        for index in range(first, len(ordered)):
            turn = ordered[index]
            if turn["start_us"] >= cue["end_us"]:
                break
            overlap = max(0, min(cue["end_us"], turn["end_us"]) -
                          max(cue["start_us"], turn["start_us"]))
            identity = turn["speaker_id"]
            scores[identity] = scores.get(identity, 0) + overlap
        total = sum(scores.values())
        best = max(scores, key=scores.get) if scores else ""
        coverage = scores.get(best, 0) / (cue["end_us"] - cue["start_us"])
        certain = bool(best and total and scores[best] / total >= .8 and coverage >= .5)
        cue.update(speaker_id=best if certain else "", speaker="", confirmed=False,
                   speaker_warning="" if certain else "Mixed or insufficient speech; speaker remains Unknown")
        result.append(cue)
    return result


def resolve_speakers(job: dict):
    groups = [Speaker(**value).model_dump() for value in job.get("speakers", [])]
    by_id = {group["id"]: group for group in groups}
    if len(by_id) != len(groups) or len({group["label"] for group in groups}) != len(groups):
        raise ValueError("Duplicate speaker group ID or label")
    if any(group.get("same_voice_as") and not guest_root(by_id,group["id"]) for group in groups):
        raise ValueError("A same-voice link must join two unidentified groups directly to one existing root")
    turns = [SpeakerTurn(**value).model_dump() for value in job.get("speaker_turns", [])]
    ids = set()
    previous = 0
    for turn in turns:
        if turn["id"] in ids or turn["start_us"] < previous or turn["end_us"] > job["duration_us"]:
            raise ValueError("Duplicate, unordered or out-of-bounds speaker turn")
        ids.add(turn["id"])
        previous = turn["start_us"]
        if turn["speaker_id"] and turn["speaker_id"] not in by_id:
            raise ValueError("Speaker turn refers to a missing group")
    cues = []
    for original in job["cues"]:
        cue = Cue(**original).model_dump()
        if cue["speaker_id"]:
            group = by_id.get(cue["speaker_id"])
            if not group:
                raise ValueError("Caption refers to a missing speaker group")
            cue.update(speaker=group["name"] or group["label"], confirmed=group["confirmed"])
        cues.append(cue)
    job.update(speakers=groups, speaker_turns=turns, cues=cues)


def merge_groups(job: dict, source_id: str, target_id: str) -> dict:
    groups = job.get("speakers", [])
    if source_id == target_id or not all(any(g["id"] == identity for g in groups)
                                         for identity in [source_id, target_id]):
        raise ValueError("Choose two different existing speaker groups")
    turns, cues = copy.deepcopy(job["speaker_turns"]), copy.deepcopy(job["cues"])
    for item in turns + cues:
        if item.get("speaker_id") == source_id:
            item["speaker_id"] = target_id
    surviving = copy.deepcopy([group for group in groups if group["id"] != source_id])
    source = next(group for group in groups if group["id"] == source_id)
    target = next(group for group in surviving if group["id"] == target_id)
    if target.get("same_voice_as") == source_id:
        target["same_voice_as"] = ""
    root = target.get("same_voice_as") or target_id
    linked_root = next(group for group in surviving if group["id"] == root)
    for group in surviving:
        if group.get("same_voice_as") == source_id:
            group["same_voice_as"] = ("" if any(linked_root.get(key) for key in
                ("name","confirmed","person_id","not_main","portrait")) else root)
    if source.get("portrait") and target.get("portrait") and (
            source["portrait"] != target["portrait"] or source["name"] != target["name"]):
        target["portrait_confirmed"] = False
    result = {"speakers": surviving, "speaker_turns": turns, "cues": cues}
    from .voice_passages import active_items, context
    decisions = copy.deepcopy(active_items(job))
    if decisions:
        for item in decisions:
            for part in item["parts"]:
                if part["speaker_id"] == source_id:
                    part["speaker_id"] = target_id
        result["voice_passages"] = {**job["voice_passages"],"items":decisions,
                                   "context":context({**job,**result})}
    if job.get("visual"):
        featured = job["visual"].get("featured", [])
        result["visual"] = {**job["visual"], "featured": [
            ("" if target_id in featured else target_id) if identity == source_id else identity
            for identity in featured]}
    return result


def exclude_group(job: dict, identity: str) -> dict:
    from .readiness import likely_guest
    groups = copy.deepcopy(job.get("speakers", []))
    if not any(group["id"] == identity for group in groups):
        raise ValueError("This voice group no longer exists; reload the episode")
    for group in groups:
        if group["id"] == identity or group.get("same_voice_as") == identity:
            group.update(portrait="",portrait_confirmed=False,person_id="",not_main=True,same_voice_as="")
    result = {"speakers":groups}
    result["host_reuse"] = {**copy.deepcopy(job.get("host_reuse", {})),
                           "guest_id":likely_guest({**job,**result})}
    return result


def reassign_turn(job: dict, turn_id: str, target_id: str, confirmed: bool = True) -> dict:
    if target_id and not any(g["id"] == target_id for g in job.get("speakers", [])):
        raise ValueError("Speaker group does not exist")
    turns = copy.deepcopy(job.get("speaker_turns", []))
    turn = next((item for item in turns if item["id"] == turn_id), None)
    if not turn:
        raise ValueError("Speaker turn does not exist")
    turn["speaker_id"] = target_id
    turn["confirmed"] = bool(target_id and confirmed)
    return {"speaker_turns": turns}


def summaries(job: dict) -> list[dict]:
    from .visuals import has_confirmed_visual
    from .voice_passages import effective_turns
    turns = sorted(effective_turns(job), key=lambda t: t["start_us"])
    contested = set()
    for index, turn in enumerate(turns):
        other = index + 1
        while other < len(turns) and turns[other]["start_us"] < turn["end_us"]:
            if turns[other]["speaker_id"] != turn["speaker_id"]:
                contested.update([turn["id"], turns[other]["id"]])
            other += 1
    result = []
    for group in job.get("speakers", []):
        owned = [turn for turn in turns if turn["speaker_id"] == group["id"]]
        clean = [turn for turn in owned if turn["id"] not in contested]
        candidates = sorted(clean or owned, key=lambda t: t["end_us"] - t["start_us"], reverse=True)
        samples = []
        for turn in candidates[:3]:
            duration = turn["end_us"] - turn["start_us"]
            length = min(6_000_000, duration - 200_000) if duration > 1_000_000 else duration
            start = turn["start_us"] + (duration - length) // 2
            samples.append({"turn_id": turn["id"], "start_us": start, "end_us": start + length,
                            "overlap": turn["id"] in contested})
        total, end = 0, -1
        for turn in owned:
            total += max(0, turn["end_us"] - max(end, turn["start_us"]))
            end = max(end, turn["end_us"])
        result.append({**group, "total_us": total,
                       "main_eligible": has_confirmed_visual(group) or
                                        total > 60_000_000 and not group.get("not_main", False),
                       "turn_count": len(owned), "samples": samples})
    return sorted(result, key=lambda group: -group["total_us"])


def diarize(store, job: dict, progress):
    if job.get("speakers"):
        raise ValueError("Speakers already detected; merge or reassign groups instead")
    path, info = local_models(store.root)
    import wave
    import numpy as np
    import sherpa_onnx
    from .media import command
    directory = store.job_dir(job["id"])
    source = directory / job["source"]
    if not job["source"] or not job["cues"] or not source.is_file() or file_hash(source) != job["source_hash"]:
        raise ValueError("A valid downloaded source and transcript are required for speaker detection")
    audio_path = directory / "diarization.wav"
    progress(.02, "Preparing local speaker-analysis audio; original recording is unchanged")
    command(["ffmpeg", "-nostdin", "-v", "error", "-y", "-protocol_whitelist", "file,pipe",
             "-i", str(source), "-vn", "-ar", "16000", "-ac", "1", "-c:a", "pcm_s16le",
             str(audio_path)], timeout=600, guard_path=directory)
    with wave.open(str(audio_path)) as audio:
        if (audio.getnchannels(), audio.getsampwidth(), audio.getframerate()) != (1, 2, 16000):
            raise ValueError("Invalid speaker-analysis audio format")
        samples = np.frombuffer(audio.readframes(audio.getnframes()), dtype="<i2").astype(np.float32) / 32768
    progress(.1, "Loading verified local segmentation and speaker-embedding models on CPU")
    config = sherpa_onnx.OfflineSpeakerDiarizationConfig(
        segmentation=sherpa_onnx.OfflineSpeakerSegmentationModelConfig(
            pyannote=sherpa_onnx.OfflineSpeakerSegmentationPyannoteModelConfig(
                model=str(path / "model.onnx"), window_shift_ratio=PROFILE["window_shift_ratio"]),
            num_threads=PROFILE["threads"]),
        embedding=sherpa_onnx.SpeakerEmbeddingExtractorConfig(model=str(path / "embedding.onnx"),
                                                             num_threads=PROFILE["threads"]),
        clustering=sherpa_onnx.FastClusteringConfig(num_clusters=-1, threshold=PROFILE["threshold"]),
        min_duration_on=PROFILE["min_duration_on"], min_duration_off=PROFILE["min_duration_off"])
    if not config.validate():
        raise ValueError("Local speaker model configuration failed validation")
    def callback(done, total):
        progress(.12 + .8 * done / max(total, 1), f"Grouping recurring voices: {done}/{total} chunks")
        return 0
    native = sherpa_onnx.OfflineSpeakerDiarization(config)
    output = native.process(samples, callback=callback).sort_by_start_time()
    progress(.95, "Preparing anonymous groups and playable speaker samples")
    labels = {}
    turns = []
    for item in output:
        start = max(0, round(item.start * 1e6))
        end = min(job["duration_us"], round(item.end * 1e6))
        if end <= start:
            continue
        if item.speaker not in labels:
            labels[item.speaker] = {"id": digest([job["source_hash"], MODEL_HASHES, PROFILE,
                                                item.speaker])[:32],
                                    "label": f"Speaker {len(labels) + 1}", "name": "", "confirmed": False}
        turns.append(SpeakerTurn(start_us=start, end_us=end,
                                 speaker_id=labels[item.speaker]["id"]).model_dump())
    if not turns or len(labels) > 100:
        raise ValueError("No usable speaker grouping, or too many groups; inspect audio before retrying")
    raw = directory / f"diarization-{job['transcript_revision'] + 1}.json"
    raw.write_text(json.dumps({"source_hash": job["source_hash"], "model": info, "profile": PROFILE,
                               "turns": turns}, indent=2), encoding="utf-8")
    previous = {"speaker_revision": job["revision"], "speakers": job.get("speakers", []),
                "speaker_turns": job.get("speaker_turns", []), "cues": job["cues"]}
    job["history"].append(previous)
    job.update(speakers=list(labels.values()), speaker_turns=turns,
               cues=assign_cues(job["cues"], turns), diarization={"raw": raw.name, "profile": PROFILE})
    resolve_speakers(job)
    job.update(revision=job["revision"] + 1, transcript_revision=job["transcript_revision"] + 1)
    store.save_pipeline(job)
    from .voice_matching import analyze, describe
    state = describe(store,job)
    if state["enabled"] and any(reference["usable"] for reference in state["references"]):
        analyze(store,job,progress)
