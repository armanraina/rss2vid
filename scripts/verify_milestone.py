"""Exercise the local pipeline using clearly labeled, self-created test speech.

FFmpeg's local flite voice is solely a test fixture, never an application feature
or a podcast host. No third-party recording or episode is downloaded.
"""
import argparse
import json
from pathlib import Path

from rss2vid_local.media import command, capabilities, probe, render
from rss2vid_local.models import Clip, file_hash
from rss2vid_local.pipeline import snapshot, transcribe
from rss2vid_local.store import Store


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--data", type=Path, default=Path(".rss2vid"))
    args = parser.parse_args()
    store = Store(args.data)
    job = store.create({"feed": "local-test-fixture", "guid": "review-studio-fixture-v1",
                        "url": "local-test-fixture", "title": "Local review workflow demonstration",
                        "show": "rss2vid test fixture", "description": "Self-created synthetic test speech; not a podcast episode"})
    directory = store.job_dir(job["id"])
    source = directory / "fixture.wav"
    speech = directory / "fixture-speech.txt"
    speech.write_text(
        "Welcome to this local video review demonstration. This is a test recording, not a podcast episode. "
        "First we listen to the recording and correct the transcript. We keep the original audio intact. "
        "Next we select a short clip with a clear beginning and ending. "
        "The landscape video shows the title, a waveform, and timed captions. "
        "A separate vertical composition keeps the important text inside a safe area. "
        "Finally we watch the actual video and make a human review decision. "
        "Nothing is uploaded by this application. All processing runs locally on this computer.",
        encoding="utf-8")
    if not source.is_file():
        command(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                 "flite=textfile=fixture-speech.txt:voice=slt", "-ar", "48000", "-y", "fixture.wav"],
                cwd=directory)
    info = probe(source)
    job.update(source=source.name, source_hash=file_hash(source), duration_us=info["duration_us"],
               stage="Editable" if job["cues"] else "Downloaded",
               tool_signature=json.dumps(capabilities(), sort_keys=True))
    store.save_pipeline(job)
    if not job["cues"]:
        transcribe(store, job, lambda p, m: print(f"{p:.0%}: {m}", flush=True))
        job = store.get(job["id"])
    assert job["cues"], "Actual local ASR did not produce an editable transcript"
    cues = job["cues"]
    cues[0].update(text="Welcome to this local video review demonstration.",
                   speaker="Test narrator", confirmed=True)
    clip_options = {"id": job["clips"][0]["id"]} if job["clips"] else {}
    clip = Clip(start_us=0, end_us=20_000_000, title="Human review before export",
                selected=True, **clip_options).model_dump()
    job = store.edit(job["id"], job["revision"], {"cues": cues, "clips": [clip]})
    artifacts = []
    for output in ("episode", clip["id"]):
        snap = snapshot(job, output, False)
        artifact = render(store, job, snap, lambda p, m: print(f"{p:.0%}: {m}", flush=True))
        directory = store.verified_dir(artifact)
        assert (directory / "captions.srt").read_text(encoding="utf-8").startswith("1\n00:")
        assert "Test narrator" in (directory / "captions.srt").read_text(encoding="utf-8")
        artifacts.append(artifact)
    # Acceptance automation verifies review binding; these are not editorial approvals.
    for artifact in artifacts:
        store.decide(artifact["id"], "approved", "Automated acceptance fixture, not a real episode approval")
    exported = store.export(job["id"])
    before = store.artifacts(job["id"])
    assert any(a["decision"] == "approved" and not a["stale"] for a in before)
    changed = [*job["clips"]]
    changed[0] = {**changed[0], "title": "Updated test clip title"}
    job = store.edit(job["id"], job["revision"], {"clips": changed})
    states = store.artifacts(job["id"])
    assert next(a for a in states if a["snapshot"]["output_id"] == clip["id"])["stale"]
    assert not next(a for a in states if a["snapshot"]["output_id"] == "episode")["stale"]
    # Leave the fixture on the exact rendered inputs, unapproved for actual human review.
    job = store.edit(job["id"], job["revision"], {"clips": [clip]})
    for artifact in artifacts:
        store.decide(artifact["id"], "rejected", "Acceptance fixture; review manually before any export use")
    result = {"job_id": job["id"], "duration_us": job["duration_us"], "asr_cues": len(job["cues"]),
              "artifacts": [{"id": a["id"], "directory": str(store.verified_dir(a))} for a in artifacts],
              "test_export": str(exported)}
    (store.root / "verification.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
