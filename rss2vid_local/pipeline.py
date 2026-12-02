import json
import re
from dataclasses import asdict
from pathlib import Path

from .models import Clip, Cue, Contract, digest, file_hash, validate_edit
from pydantic import Field

MODEL_REPO = "Systran/faster-whisper-small"
MODEL_REVISION = "536b0662742c02347bc0e980a01041f333bce120"


def relative_cues(cues: list[Cue], start: int, end: int) -> list[Cue]:
    return [cue.model_copy(update={"start_us": max(cue.start_us, start) - start,
                                  "end_us": min(cue.end_us, end) - start})
            for cue in cues if cue.start_us < end and cue.end_us > start]


def output_range(job: dict, output_id: str) -> tuple[int, int, str]:
    if output_id in ("episode", "camera"):
        return 0, job["duration_us"], job["title"]
    clip = next((c for c in job["clips"] if c["id"] == output_id), None)
    if not clip:
        raise ValueError("Clip no longer exists")
    return clip["start_us"], clip["end_us"], clip["title"]


def sample_window(job: dict, output_id: str, start_us: int | None = None,
                  duration_us: int = 10_000_000) -> tuple[int, int]:
    lower, upper, _ = output_range(job, output_id)
    if output_id == "camera" and start_us is None:
        alignment = job.get("camera", {}).get("alignment")
        if not alignment:
            raise ValueError("Verify camera sync before choosing a camera preview.")
        start_us = alignment["start_us"]
    if start_us is None:
        cues = [c for c in job["cues"] if c["text"].strip() and not re.fullmatch(
            r"\[(music|silence|noise|applause)\]", c["text"].strip(), re.I)]
        turns = job.get("speaker_turns", [])
        starts = []
        for cue in sorted(cues if job["cues"] else turns, key=lambda c: c["start_us"]):
            if cue["start_us"] >= upper or cue["end_us"] <= lower:
                continue
            candidates = ([max(lower, cue["start_us"], t["start_us"]) for t in turns
                if t["start_us"] < min(upper, cue["end_us"]) and t["end_us"] > max(lower, cue["start_us"])]
                if turns and cues else [max(lower, cue["start_us"])])
            if candidates:
                starts = candidates
                break
        if not starts:
            raise ValueError("No speech timing in this output. Listen and choose a sample start explicitly.")
        start_us = min(starts)
    if not lower <= start_us < upper or not 0 < duration_us <= 30_000_000:
        raise ValueError("Choose a sample start inside this output and a positive window of at most 30 seconds")
    return start_us, min(upper, start_us + duration_us)


def snapshot(job: dict, output_id: str, sample: bool, sample_start_us: int | None = None,
             sample_duration_us: int = 10_000_000) -> dict:
    if job.get("source_issue"):
        raise ValueError(job["source_issue"])
    if not job["source_hash"] or not job["duration_us"]:
        raise ValueError("Download/probe the source before rendering")
    start, end, title = output_range(job, output_id)
    if output_id == "camera":
        camera = job.get("camera", {})
        sync = camera.get("alignment")
        if not sync or camera.get("state") != "ready" or sync["source_hash"] != job["source_hash"]:
            raise ValueError("Select the camera recording and verify audio alignment before rendering a camera edition.")
    if sample:
        start, end = sample_window(job, output_id, sample_start_us, sample_duration_us)
    from .voice_passages import effective_cues
    from .edit_timeline import selected, source_cues, kept_spans
    cuts = selected(job) if output_id in ("episode", "camera") else []
    cues = relative_cues([Cue(**c) for c in source_cues(effective_cues(job), cuts)], start, end)
    result = {"job_id": job["id"], "output_id": output_id, "sample": sample,
            "source_hash": job["source_hash"], "start_us": start, "end_us": end,
            "title": title, "brand": job["brand"], "tools": job.get("tool_signature", ""),
            "cues": [{k: c.model_dump()[k] for k in
                      ("start_us", "end_us", "text", "speaker", "confirmed")} for c in cues],
            "profile": "h264-crf20-medium-aac192k-48k-30fps-v2"}
    if job.get("visual", {}).get("preset", "classic") != "classic":
        from .visuals import scene
        result["scene"] = scene(job, start, end)
        result["cues"] = [{key: cue[key] for key in ("start_us", "end_us", "text")}
                          for cue in result["cues"]]
        result["brand"] = {key: job["brand"][key] for key in ("show", "logo")}
        from .models import podcast_episode_number
        result["episode_number"] = (podcast_episode_number(job.get("episode",{}).get("episode_number"))
                                    if output_id in ("episode", "camera") else None)
        result["profile"] = "h264-crf20-medium-aac192k-48k-30fps-photos-v5-photo-main-grid-rss-episode"
        if result["scene"]["settings"]["waveform"]:
            result["profile"] += "-speech-peaks-v1"
    if output_id in ("episode", "camera"):
        from .catalog import header
        from .models import podcast_episode_number
        episode = job.get("episode",{})
        result.update(episode_number=podcast_episode_number(episode.get("episode_number")),
                      publication_date=episode.get("publication_date"),
                      episode_number_source=episode.get("episode_number_source"),
                      episode_header=header(episode))
        result["profile"] += "-catalog-date-v1"
    if output_id == "camera":
        spans = sync.get("spans", [{"start_us": sync["start_us"], "end_us": sync["end_us"]}])
        covered = [s for s in spans if max(start, s["start_us"]) < min(end, s["end_us"])]
        if not covered or (sample and not any(s["start_us"] <= start < s["end_us"] for s in covered)):
            raise ValueError("Choose a preview inside the verified camera coverage.")
        result["camera"] = {"recording_id": camera["recording"]["id"],
                            "offset_us": sync["offset_us"], "spans": covered,
                            "rate_ppm": sync.get("rate_ppm", 0)}
        result["profile"] += "-verified-camera-v1"
        from .camera_branding import content
        result["camera_style"] = content(job, start, end, sync)
        result["profile"] += "-camera-brand-v2"
    from .audio import LIGHT_PROFILE, effective_mode
    if effective_mode(job) == "light":
        result["audio"] = {"mode": "light", "profile": LIGHT_PROFILE}
    if cuts:
        if not kept_spans(start, end, cuts):
            raise ValueError("This sample is inside a removed ad. Choose a sample outside that break.")
        result["cuts"] = [{key: cut[key] for key in ("start_us", "end_us")} for cut in cuts]
        result["chapters"] = job["ad_review"].get("chapters", [])
        result["profile"] += "-reviewed-ad-timeline-v1"
    from .photo_credits import rendered_credits
    credits = rendered_credits(job,result)
    if credits:
        result["image_credits"] = credits
    from .title_fit import prepare
    fitted = prepare(result)
    if fitted:
        result["title_fit"] = fitted
    return result


def render_key(snap: dict) -> str:
    return digest(snap)


def suggestions(job: dict) -> list[dict]:
    cues = [Cue(**c) for c in job["cues"]]
    ranked = []
    for i, first in enumerate(cues):
        if i and not re.search(r"[.!?]\s*$", cues[i - 1].text):
            continue
        speech = 0
        gap = 0
        previous = first.start_us
        for last in cues[i:]:
            length = last.end_us - first.start_us
            if length > 60_000_000:
                break
            speech += last.end_us - last.start_us
            gap = max(gap, last.start_us - previous)
            previous = last.end_us
            if length >= 30_000_000 and re.search(r"[.!?]\s*$", last.text):
                ranked.append((-speech / length, gap, first.start_us, last.end_us, first.text))
    result = []
    occupied = [(c["start_us"], c["end_us"]) for c in job["clips"]]
    for _, gap, start, end, text in sorted(ranked):
        if any(start < b and end > a for a, b in occupied):
            continue
        clip = Clip(id=digest([job["source_hash"], start, end])[:32],
                    start_us=start, end_us=end, title=text[:120],
                    provenance="Heuristic suggestion",
                    rationale=f"Sentence boundaries; longest silence gap {gap / 1e6:.1f}s")
        result.append(clip.model_dump())
        occupied.append((start, end))
        if len(result) == 5:
            break
    return result


class ImportedClip(Contract):
    start_ms: int = Field(ge=0, strict=True)
    end_ms: int = Field(gt=0, strict=True)
    title: str = Field(min_length=1, max_length=120)
    rationale: str = Field(default="", max_length=500)


class CopilotImport(Contract):
    job_id: str
    transcript_revision: int = Field(ge=0, strict=True)
    clips: list[ImportedClip] = Field(max_length=5)


def import_suggestions(job: dict, text: str) -> list[dict]:
    if len(text.encode()) > 65536:
        raise ValueError("Import exceeds 64 KiB")
    payload = CopilotImport.model_validate_json(text)
    if payload.job_id != job["id"] or payload.transcript_revision != job["transcript_revision"]:
        raise ValueError("Suggestions refer to a different job/transcript revision")
    clips = [Clip(start_us=c.start_ms * 1000, end_us=c.end_ms * 1000,
                  title=c.title, rationale=c.rationale,
                  provenance="Manual Copilot-assisted suggestion (unverified)")
             for c in payload.clips]
    validate_edit([], clips, job["duration_us"])
    return [c.model_dump() for c in clips]


def copilot_prompt(job: dict, start: int, end: int) -> str:
    if not 0 <= start < end <= job["duration_us"]:
        raise ValueError("Choose an excerpt inside the recording")
    excerpt = [c for c in job["cues"] if c["start_us"] < end and c["end_us"] > start]
    return ("Submitting this text to Copilot sends it to a cloud service. No audio is attached.\n"
            "Suggest up to five contiguous 15-90 second clips using only the transcript below. "
            "Do not infer speaker identity. Return JSON only with job_id, transcript_revision, "
            "clips:[{start_ms,end_ms,title,rationale}]. Do not invent quotations or timestamps.\n"
            + json.dumps({"job_id": job["id"], "transcript_revision": job["transcript_revision"],
                          "excerpt": excerpt}, ensure_ascii=False, indent=2))


def download_model(root: Path):
    from huggingface_hub import snapshot_download
    path = root / "models" / MODEL_REVISION
    snapshot_download(MODEL_REPO, revision=MODEL_REVISION, local_dir=path,
                      allow_patterns=["model.bin", "config.json", "tokenizer.json", "vocabulary.txt"])
    hashes = {p.name: file_hash(p) for p in path.iterdir() if p.is_file()}
    if "model.bin" not in hashes:
        raise ValueError("Model download incomplete")
    (root / "model.json").write_text(json.dumps({"repo": MODEL_REPO, "revision": MODEL_REVISION,
                                                "path": str(path), "hashes": hashes}), encoding="utf-8")
    return path


def recognize(store, job: dict, progress, *, raw_name=None, cpu_threads=4):
    from faster_whisper import WhisperModel
    from .media import command
    from .profiles import get_show_profile
    from .transcript_context import model_vocabulary, vocabulary
    from .transcript_context import POLICY
    from . import transcription_checkpoint as checkpoint
    manifest = store.root / "model.json"
    if not manifest.is_file():
        raise ValueError("Local model missing. Run model-download --consent first.")
    info = json.loads(manifest.read_text(encoding="utf-8"))
    path = Path(info["path"])
    for name, expected in info["hashes"].items():
        if not (path / name).is_file() or file_hash(path / name) != expected:
            raise ValueError("Local model is corrupt; download it again explicitly")
    profile = get_show_profile(store, job["episode"]["feed"])
    hints = model_vocabulary(path, vocabulary(job, profile))
    key = digest({"version":1,"source":job["source_hash"],"duration":job["duration_us"],
                  "language":job["language"],"model":info["revision"],"hashes":info["hashes"],
                  "vocabulary":hints,"policy":POLICY})
    saved_path = store.job_dir(job["id"])/"asr-checkpoint.json"
    saved = checkpoint.load(saved_path,key,progress)
    raw,cues = (saved["segments"],saved["cues"]) if saved else ([],[])
    offset_us = saved["until_us"] if saved else 0
    language = saved["language"] if saved else job["language"]
    if (not saved or not saved["complete"]) and offset_us<job["duration_us"]:
        audio = store.job_dir(job["id"]) / "asr.wav"
        seek = ["-ss",str(offset_us/1e6)] if offset_us else []
        command(["ffmpeg", "-nostdin", "-v", "error", "-y", "-protocol_whitelist", "file,pipe",
                 *seek,"-i", str(store.job_dir(job["id"]) / job["source"]), "-vn", "-ar", "16000",
                 "-ac", "1", "-c:a", "pcm_s16le", str(audio)], timeout=600, guard_path=audio.parent)
        progress(max(.05,offset_us/job["duration_us"]),
                 f"Resuming transcription at {offset_us/1e6:.0f}s" if offset_us else "Loading local small model on CPU")
        model = WhisperModel(str(path), device="cpu", compute_type="int8",
                             cpu_threads=cpu_threads, local_files_only=True)
        segments, detected = model.transcribe(str(audio), language=job["language"],
                                             beam_size=5, word_timestamps=True, vad_filter=True,
                                             hotwords=hints or None,
                                             vad_parameters={"min_silence_duration_ms": 2000})
        language = detected.language
        previous = cues[-1]["end_us"] if cues else 0
        last_saved = offset_us
        for segment in segments:
            value = asdict(segment)
            value.update(id=len(raw),start=value["start"]+offset_us/1e6,end=value["end"]+offset_us/1e6)
            if "seek" in value:
                value["seek"] += round(offset_us/10000)
            for word in value.get("words") or []:
                word.update(start=word["start"]+offset_us/1e6,end=word["end"]+offset_us/1e6)
            raw.append(value)
            start = max(previous, round(value["start"]*1e6))
            end = min(job["duration_us"], round(value["end"]*1e6))
            text = value["text"].strip()
            if text and end > start:
                warning = "Listen: possible repetition" if re.search(r"(.{8,})\1", text) else ""
                cues.append(Cue(start_us=start,end_us=end,text=text,warning=warning).model_dump())
                previous = end
            if end-last_saved>=30_000_000:
                last_saved = checkpoint.save(saved_path,key,language,raw,cues)
            progress(min(.99,end/job["duration_us"]),f"Transcribed {end/1e6:.0f}s")
    if not saved or not saved["complete"]:
        checkpoint.save(saved_path,key,language,raw,cues,complete=True)
    raw_file = store.job_dir(job["id"]) / (raw_name or f"raw-asr-{job['transcript_revision'] + 1}.json")
    raw_file.write_text(json.dumps({"model": info, "language": language,
                                   "segments": raw}, default=lambda o: o._asdict()), encoding="utf-8")
    return {"segments": json.loads(raw_file.read_text(encoding="utf-8"))["segments"], "cues": cues,
            "asr": {"model": info["revision"], "raw": raw_file.name, "vocabulary": hints,
                    "vocabulary_revision": profile.get("transcription_words_revision", 0),
                    "context_policy": POLICY, "beam_size": 5, "compute_type": "int8", "vad_silence_ms": 2000}}


def transcribe(store, job: dict, progress):
    if job.get("cues"):
        from .transcript_refresh import refresh
        refresh(store, job, progress)
        return
    result = recognize(store, job, progress)
    job["history"].append({"transcript_revision": job["transcript_revision"], "cues": job["cues"],
                           "speakers": job.get("speakers", []), "speaker_turns": job.get("speaker_turns", [])})
    if job.get("visual"):
        job["visual"] = {**job["visual"], "featured": []}
    job.update(cues=result["cues"], stage="Editable", transcript_revision=job["transcript_revision"] + 1,
               speakers=[], speaker_turns=[], diarization={},
               revision=job["revision"] + 1, asr=result["asr"])
    from .transcript_proofreading import proofread
    from .transcript_context import correct_local
    eligible = {c["id"] for c in job["cues"]}
    hints = result["asr"]["vocabulary"]
    value, rejected = correct_local(job, result["segments"], eligible=eligible,
                                    known=set(hints.replace(",", " ").split()))
    value, status = proofread(store, value, hints, eligible)
    job.update(value)
    job["transcript_refresh"] = {"policy": result["asr"]["context_policy"], "proofreading": status,
                                 "name_review": [item for item in rejected if item.get("suggestions")],
                                 "vocabulary_revision": result["asr"].get("vocabulary_revision", 0),
                                 "status": "complete", "source_hash": job["source_hash"]}
    store.save_pipeline(job)
