"""Validate grouping using a separate public two-speaker fixture, never a user's episode."""
import argparse
import json
import time
import wave
from pathlib import Path

import numpy as np

from rss2vid_local.intake import stream_download
from rss2vid_local.media import capabilities, probe
from rss2vid_local.models import file_hash, identifier
from rss2vid_local.speakers import local_models
from rss2vid_local.store import Store

SAMPLES = "https://raw.githubusercontent.com/csukuangfj/sr-data/master/test/3d-speaker/"


def wait(store, job_id, task_id):
    deadline = time.monotonic() + 180
    while time.monotonic() < deadline:
        task = next(t for t in store.tasks(job_id) if t["id"] == task_id)
        if task["status"] == "succeeded":
            return
        if task["status"] in ("failed", "cancelled", "interrupted"):
            raise RuntimeError(task["message"])
        time.sleep(.5)
    raise RuntimeError("Fixture task did not finish; inspect the running local worker")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, default=Path(".rss2vid"))
    parser.add_argument("--consent-fixture-download", action="store_true")
    parser.add_argument("--prepare-only", action="store_true",
                        help="Prepare actual ASR so the browser test can click Detect speakers")
    args = parser.parse_args()
    if not args.consent_fixture_download:
        parser.error("Use --consent-fixture-download to fetch the short public verification recordings")
    store = Store(args.data)
    local_models(store.root)
    with store.connection() as db:
        if db.execute("SELECT 1 FROM tasks WHERE status IN ('queued','running')").fetchone():
            raise RuntimeError("Finish active jobs before running fixture verification")
    job = store.create({"feed": "public-speaker-verification", "guid": identifier(),
                        "url": "public-speaker-verification", "title": "Speaker grouping verification",
                        "show": "Speaker test fixture", "description":
                        "Public model verification samples, not a podcast or editorial identity claim"})
    directory = store.job_dir(job["id"])
    for filename in ["speaker1_a_en_16k.wav", "speaker1_b_en_16k.wav", "speaker2_a_en_16k.wav"]:
        stream_download(SAMPLES + filename, directory / filename, 2 * 1024**2, 60)
    blocks, spans, offset = [], [], 0
    for filename, identity in [("speaker1_a_en_16k.wav", 1), ("speaker2_a_en_16k.wav", 2),
                               ("speaker1_b_en_16k.wav", 1), ("speaker2_a_en_16k.wav", 2)]:
        with wave.open(str(directory / filename)) as audio:
            if (audio.getnchannels(), audio.getsampwidth(), audio.getframerate()) != (1, 2, 16000):
                raise ValueError("Verification sample format changed")
            block = np.frombuffer(audio.readframes(audio.getnframes()), dtype="<i2").astype(np.float32) / 32768
        spans.append({"start_us": round(offset / 16000 * 1e6),
                      "end_us": round((offset + len(block)) / 16000 * 1e6), "speaker": identity})
        blocks.extend([block, np.zeros(9600, dtype=np.float32)])
        offset += len(block) + 9600
    samples = np.concatenate(blocks)
    source = directory / "speaker-fixture.wav"
    with wave.open(str(source), "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(16000)
        audio.writeframes((samples * 32767).astype("<i2").tobytes())
    job.update(source=source.name, source_hash=file_hash(source), duration_us=probe(source)["duration_us"],
               stage="Downloaded", tool_signature=json.dumps(capabilities(), sort_keys=True))
    store.save_pipeline(job)
    wait(store, job["id"], store.enqueue(job["id"], "transcribe", {}))
    before = store.get(job["id"])
    timings = [(cue["start_us"], cue["end_us"], cue["text"]) for cue in before["cues"]]
    if not args.prepare_only:
        wait(store, job["id"], store.enqueue(job["id"], "diarize", {}))
    result = store.get(job["id"])
    assert timings == [(cue["start_us"], cue["end_us"], cue["text"]) for cue in result["cues"]]
    assert file_hash(source) == job["source_hash"]
    if not args.prepare_only:
        majority = []
        for span in spans:
            scores = {}
            for turn in result["speaker_turns"]:
                overlap = max(0, min(span["end_us"], turn["end_us"]) - max(span["start_us"], turn["start_us"]))
                scores[turn["speaker_id"]] = scores.get(turn["speaker_id"], 0) + overlap
            majority.append(max(scores, key=scores.get))
        assert majority[0] == majority[2] and majority[1] == majority[3] and majority[0] != majority[1]
    evidence = {"job_id": job["id"], "title": job["title"], "duration_us": job["duration_us"],
                "source_hash": job["source_hash"],
                "groups": len(result["speakers"]), "turns": len(result["speaker_turns"]),
                "cues": len(result["cues"]), "recurring_voices_consistent": not args.prepare_only,
                "prepared_for_browser_detection": args.prepare_only, "expected_spans": spans,
                "source_and_caption_times_unchanged": True,
                "sources": [SAMPLES + filename for filename in
                            ["speaker1_a_en_16k.wav", "speaker1_b_en_16k.wav", "speaker2_a_en_16k.wav"]],
                "source_provenance": "sr-data model verification samples; see its LICENSE/README"}
    (store.root / "speaker-verification.json").write_text(json.dumps(evidence, indent=2), encoding="utf-8")
    print(json.dumps(evidence, indent=2))


if __name__ == "__main__":
    main()
