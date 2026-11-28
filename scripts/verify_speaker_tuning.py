"""Offline threshold benchmark: allowlisted public fixtures only, never jobs.

Run from the repository root with .venv/Scripts/python scripts/verify_speaker_tuning.py.
No downloads, Store, worker, app requests, or arbitrary source inputs are used.
Results are written only beneath the ignored .rss2vid/speaker-tuning-check directory.
"""
import argparse
import hashlib
import json
import sys
import time
import wave
from pathlib import Path

import numpy as np
import sherpa_onnx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from rss2vid_local.speakers import MODEL_HASHES, PROFILE, local_models

SAMPLE_RATE = 16000
PUBLIC_SOURCE = "https://raw.githubusercontent.com/csukuangfj/sr-data/master/test/3d-speaker/"
FIXTURES = {
    "speaker1-a.wav": ("speaker1_a_en_16k.wav",
                       "cb35bff3dac9aec36e259461fecae1e1bc2ec029615f30713111cd598993676c"),
    "speaker1-b.wav": ("speaker1_b_en_16k.wav",
                       "d7daff767e13d9a2187b676d958065121cd5e26da046d65cd9604e91a87525a2"),
    "speaker2-a.wav": ("speaker2_a_en_16k.wav",
                       "a723c134978a17fe12ca2374d0281a8003a56fa44ff9d2249a08791714983362"),
}
THRESHOLDS = (.65, .75, .8, .85, .9, .91, .92, .925, .93, .94, .95, .96, 1.0, 1.05, 2.0)
AUTHORITY = {
    "config": "https://raw.githubusercontent.com/k2-fsa/sherpa-onnx/v2.0.2/"
              "sherpa-onnx/csrc/fast-clustering-config.h",
    "implementation": "https://raw.githubusercontent.com/k2-fsa/sherpa-onnx/v2.0.2/"
                      "sherpa-onnx/csrc/fast-clustering.cc",
    "rule": "L2-normalized embeddings, cosine distance 1-similarity, complete linkage; "
            "num_clusters=-1 cuts by distance. Larger threshold means fewer clusters.",
}


def read_fixtures(directory):
    result = {}
    for name, (_, expected_hash) in FIXTURES.items():
        path = directory / name
        # Hash BEFORE decoding: even an explicitly supplied directory cannot
        # silently substitute a user recording for a public verification sample.
        if hashlib.sha256(path.read_bytes()).hexdigest() != expected_hash:
            raise ValueError(f"Not the allowlisted public fixture: {name}")
        with wave.open(str(path)) as audio:
            if (audio.getnchannels(), audio.getsampwidth(), audio.getframerate()) != (1, 2, SAMPLE_RATE):
                raise ValueError(f"Invalid fixture format: {name}")
            result[name] = np.frombuffer(audio.readframes(audio.getnframes()),
                                        dtype="<i2").astype(np.float32) / 32768
    return result


def condition(samples, name, seed):
    x = samples.copy()
    if name == "clean":
        return x
    if name in ("telephone", "quiet-telephone"):
        spectrum = np.fft.rfft(x)
        frequencies = np.fft.rfftfreq(len(x), 1 / SAMPLE_RATE)
        spectrum[(frequencies < 300) | (frequencies > 3400)] = 0
        x = np.fft.irfft(spectrum, n=len(x)).astype(np.float32)
        if name == "quiet-telephone":
            x *= .25
    elif name == "noise-15db":
        rng = np.random.default_rng(seed)
        rms = np.sqrt(np.mean(x ** 2))
        x += rng.normal(0, rms / 10 ** (15 / 20), len(x)).astype(np.float32)
    elif name == "room":
        # Deterministic delayed copies, not an external/private room recording.
        for seconds, gain in [(.035, .35), (.075, .2), (.12, .1)]:
            delay = round(seconds * SAMPLE_RATE)
            x[delay:] += gain * samples[:-delay]
        x /= 1.65
    else:
        raise ValueError(name)
    return np.clip(x, -1, 1).astype(np.float32)


def make_cases(fixtures):
    plans = {
        "clean": [("speaker1-a.wav", "clean"), ("speaker2-a.wav", "clean"),
                  ("speaker1-b.wav", "clean"), ("speaker2-a.wav", "clean")],
        "telephone-noise": [
            ("speaker1-a.wav", "clean"), ("speaker2-a.wav", "clean"),
            ("speaker1-b.wav", "telephone"), ("speaker2-a.wav", "telephone"),
            ("speaker1-a.wav", "noise-15db"), ("speaker2-a.wav", "noise-15db")],
        "room-level": [
            ("speaker2-a.wav", "clean"), ("speaker1-b.wav", "clean"),
            ("speaker2-a.wav", "room"), ("speaker1-a.wav", "room"),
            ("speaker2-a.wav", "quiet-telephone"), ("speaker1-b.wav", "quiet-telephone")],
    }
    for case_index, (name, plan) in enumerate(plans.items()):
        blocks, spans, offset = [], [], 0
        for index, (filename, effect) in enumerate(plan):
            seed = 20261127 + case_index * 100 + index
            block = condition(fixtures[filename], effect, seed)
            spans.append({"start": offset / SAMPLE_RATE, "end": (offset + len(block)) / SAMPLE_RATE,
                          "identity": filename.split("-")[0], "file": filename,
                          "condition": effect, "seed": seed})
            blocks.extend([block, np.zeros(9600, dtype=np.float32)])
            offset += len(block) + 9600
        yield name, np.concatenate(blocks), spans


def score(spans, turns):
    """Duration-weighted fragmentation and cross-voice contamination.

    Fragmentation = speech outside each true voice's dominant detected group.
    Merge error = speech outside each detected group's dominant true voice.
    Both are necessary: a single cluster has zero fragmentation but fails merge
    error and distinct-voice majority checks. No cluster-label matching needed.
    """
    by_voice, by_group, majority, coverage = {}, {}, [], []
    for span in spans:
        overlaps = {}
        for turn in turns:
            overlap = max(0, min(span["end"], turn["end"]) - max(span["start"], turn["start"]))
            if overlap:
                group = turn["speaker"]
                overlaps[group] = overlaps.get(group, 0) + overlap
                voice = by_voice.setdefault(span["identity"], {})
                voice[group] = voice.get(group, 0) + overlap
                cluster = by_group.setdefault(group, {})
                cluster[span["identity"]] = cluster.get(span["identity"], 0) + overlap
        majority.append(max(overlaps, key=overlaps.get) if overlaps else None)
        coverage.append(sum(overlaps.values()) / (span["end"] - span["start"]))
    total = sum(sum(groups.values()) for groups in by_voice.values())
    fragmented = sum(sum(groups.values()) - max(groups.values()) for groups in by_voice.values())
    merged = sum(sum(voices.values()) - max(voices.values()) for voices in by_group.values())
    split_pairs = merge_pairs = same_pairs = different_pairs = 0
    for i, a in enumerate(spans):
        for j in range(i):
            same = a["identity"] == spans[j]["identity"]
            if same:
                same_pairs += 1
                split_pairs += int(majority[i] is None or majority[j] is None or majority[i] != majority[j])
            else:
                different_pairs += 1
                merge_pairs += int(majority[i] is not None and majority[i] == majority[j])
    return {
        "groups": len({t["speaker"] for t in turns}),
        "majority": majority, "coverage_by_span": coverage,
        "detected_labeled_seconds": total,
        "fragmented_seconds": fragmented, "merged_seconds": merged,
        "fragmentation_fraction": fragmented / total if total else 1,
        "merge_fraction": merged / total if total else 1,
        "recurring_split_pairs": split_pairs, "same_voice_pairs": same_pairs,
        "distinct_merge_pairs": merge_pairs, "different_voice_pairs": different_pairs,
        "groups_by_voice_seconds": by_voice,
        "fragmented_seconds_by_voice": {
            voice: sum(groups.values()) - max(groups.values()) for voice, groups in by_voice.items()},
        "labeled_span_seconds": sum(s["end"] - s["start"] for s in spans),
    }


def config_for(path, threshold):
    return sherpa_onnx.OfflineSpeakerDiarizationConfig(
        segmentation=sherpa_onnx.OfflineSpeakerSegmentationModelConfig(
            pyannote=sherpa_onnx.OfflineSpeakerSegmentationPyannoteModelConfig(
                model=str(path / "model.onnx"), window_shift_ratio=PROFILE["window_shift_ratio"]),
            num_threads=PROFILE["threads"]),
        embedding=sherpa_onnx.SpeakerEmbeddingExtractorConfig(
            model=str(path / "embedding.onnx"), num_threads=PROFILE["threads"]),
        clustering=sherpa_onnx.FastClusteringConfig(num_clusters=-1, threshold=threshold),
        min_duration_on=PROFILE["min_duration_on"], min_duration_off=PROFILE["min_duration_off"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fixture-dir", type=Path, default=ROOT / ".rss2vid/diarization-research",
                        help="Only the three hash-allowlisted public WAVs are accepted")
    args = parser.parse_args()
    if sherpa_onnx.__version__ != "2.0.2":
        raise ValueError("Benchmark authority and runtime must both be sherpa-onnx 2.0.2")
    fixtures = read_fixtures(args.fixture_dir)
    model_path, _ = local_models(ROOT / ".rss2vid")  # Read and verify; never download.
    output = ROOT / ".rss2vid/speaker-tuning-check"
    output.mkdir(parents=True, exist_ok=True)
    report = {"runtime": sherpa_onnx.__version__, "authority": AUTHORITY,
              "baseline_commit": "661f71a",
              "command": ".venv/Scripts/python scripts/verify_speaker_tuning.py",
              "baseline_threshold": .75, "current_default": PROFILE["threshold"],
              "profile": PROFILE.copy(), "model_hashes": MODEL_HASHES,
              "provenance": "Existing public sr-data labeled model-verification WAVs; "
                            "no user source or job read/created/processed",
              "fixtures": {name: {"url": PUBLIC_SOURCE + source, "sha256": sha}
                           for name, (source, sha) in FIXTURES.items()},
              "transformations": "600ms silent gaps; telephone FFT 300-3400Hz; seeded "
                                 "15dB white noise; room delays 35/75/120ms at .35/.2/.1 "
                                 "divided by 1.65; quiet telephone gain .25; float32",
              "limitations": "Two voices, three short public recordings, synthetic channel "
                             "variation; not a representative podcast accuracy estimate.",
              "selection_reason": ".93 is the first hundredth-step candidate improving the "
                                  "clean/reverberant recurring voice with no added merge error; "
                                  ".92 fails, .925 has the same benefit. .94 mainly removes a "
                                  "short telephone detection rather than improving recurrence. "
                                  "1.05 introduces additional cross-voice merges.",
              "cases": []}
    # Optional process-wide high-water mark; not a per-run memory delta.
    try:
        import psutil
        process = psutil.Process()
    except ImportError:
        process = None
    native = None
    for name, samples, spans in make_cases(fixtures):
        case = {"name": name, "duration_seconds": len(samples) / SAMPLE_RATE,
                "samples_sha256": hashlib.sha256(samples.tobytes()).hexdigest(),
                "spans": spans, "runs": []}
        for threshold in THRESHOLDS:
            config = config_for(model_path, threshold)
            if not config.validate():
                raise ValueError("Verified model configuration failed validation")
            if native is None:
                native = sherpa_onnx.OfflineSpeakerDiarization(config)
            else:
                native.set_config(config)
            started = time.perf_counter()
            turns = [{"start": t.start, "end": t.end, "speaker": t.speaker}
                     for t in native.process(samples).sort_by_start_time()]
            run = {"threshold": threshold, "seconds": time.perf_counter() - started,
                   "metrics": score(spans, turns), "turns": turns}
            if process:
                memory = process.memory_info()
                run["process_rss_mib"] = memory.rss / 1024**2
                run["process_lifetime_peak_wset_mib"] = getattr(memory, "peak_wset", memory.rss) / 1024**2
            case["runs"].append(run)
            m = run["metrics"]
            print(f"{name} threshold={threshold} groups={m['groups']} "
                  f"fragmented={m['fragmented_seconds']:.3f}s merged={m['merged_seconds']:.3f}s "
                  f"split_pairs={m['recurring_split_pairs']} merge_pairs={m['distinct_merge_pairs']}",
                  flush=True)
        report["cases"].append(case)
        (output / "benchmark.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    comparisons = []
    for case in report["cases"]:
        old = next(r for r in case["runs"] if r["threshold"] == .75)
        new = next(r for r in case["runs"] if r["threshold"] == PROFILE["threshold"])
        before, after = old["metrics"], new["metrics"]
        comparisons.append({
            "case": case["name"], "old": before, "new": after,
            "fragmented_seconds_delta": after["fragmented_seconds"] - before["fragmented_seconds"],
            "merged_seconds_delta": after["merged_seconds"] - before["merged_seconds"],
            "detected_labeled_seconds_delta":
                after["detected_labeled_seconds"] - before["detected_labeled_seconds"],
            "runtime_seconds_delta": new["seconds"] - old["seconds"]})
    report["comparisons"] = comparisons
    report["validation"] = {
        "less_fragmentation": sum(c["fragmented_seconds_delta"] for c in comparisons) < -1,
        "no_measured_merge_increase": all(c["merged_seconds_delta"] <= 1e-5 for c in comparisons),
        "no_majority_merge_increase": all(c["new"]["distinct_merge_pairs"] <=
                                         c["old"]["distinct_merge_pairs"] for c in comparisons),
        "coverage_loss_under_one_percent": all(
            c["detected_labeled_seconds_delta"] >= -.01 * c["old"]["labeled_span_seconds"]
            for c in comparisons),
        # A one-cluster result fails even though its fragmentation is zero.
        "merge_everything_control_rejected": all(
            case["runs"][-1]["metrics"]["distinct_merge_pairs"] > 0 for case in report["cases"]),
    }
    report["application"] = (
        "PROFILE is used for future explicit detections only; existing groups are rejected "
        "by diarize's already-detected guard. Existing IDs/jobs/model manifests are not migrated. "
        "Raw output now records actual profile separately from the download-time model manifest. "
        "Unknown/correction rules, model validation, CPU threads, and segmentation settings unchanged.")
    (output / "benchmark.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    assert all(report["validation"].values()), report["validation"]
    print(f"Report: {output / 'benchmark.json'}", flush=True)


if __name__ == "__main__":
    main()
