import pytest

from rss2vid_local import ads
from rss2vid_local.edit_timeline import kept_spans, source_cues, output_cues


def test_break_detection_requires_promotional_content_and_changed_voice():
    job = {"source_hash": "source", "speakers": [
        {"id": "host", "confirmed": True, "name": "Host"},
        {"id": "promo", "not_main": True}],
        "speaker_turns": [{"speaker_id": "host", "start_us": 0, "end_us": 12_000_000},
                          {"speaker_id": "promo", "start_us": 13_000_000, "end_us": 27_000_000}],
        "cues": [{"id": "a", "start_us": 10_000_000, "end_us": 12_000_000,
                  "text": "We need to take an ad break."},
                 {"id": "b", "start_us": 13_000_000, "end_us": 27_000_000,
                  "text": "Learn more at example.org. Follow us on Instagram."},
                 {"id": "c", "start_us": 30_000_000, "end_us": 32_000_000,
                  "text": "And we're back."}]}
    words = [{"text": "break.", "start_us": 11_000_000, "end_us": 12_000_000},
             {"text": "Learn", "start_us": 13_000_000, "end_us": 14_000_000},
             *[{"text": text, "start_us": (30 + i * .3) * 1_000_000,
                "end_us": (30.3 + i * .3) * 1_000_000}
               for i, text in enumerate(["And", "we're", "back."])]]
    candidates = ads.detect(job, words)
    assert len(candidates) == 1
    assert candidates[0]["start_us"] == 13_000_000
    assert candidates[0]["end_us"] == 30_000_000
    job["cues"][0]["text"] = "Here's a clip about an advertisement. We're open to sponsorship!"
    assert ads.detect(job, words) == []
    job["cues"][0]["text"] = "We need to take an ad break."
    job["cues"][1]["text"] += " Let's play this clip."
    assert ads.detect(job, words) == []
    job["cues"][1]["text"] = "Learn more at example.org. Follow us on Instagram."
    job["speaker_turns"].append({"speaker_id": "host", "start_us": 20_000_000, "end_us": 22_000_000})
    assert ads.detect(job, words) == []
    job["speaker_turns"].pop()
    job["speaker_turns"][1]["speaker_id"] = "host"
    assert ads.detect(job, words) == []


def test_mixed_ad_return_caption_splits_at_words_not_whole_cue():
    cue = {"id": "mixed", "start_us": 197_970_000, "end_us": 234_290_000,
           "text": "Admission is free. And we're back."}
    words = [{"text": text, "start_us": start, "end_us": end} for text, start, end in [
        ("Admission", 197_970_000, 198_770_000), ("is", 198_770_000, 198_970_000),
        ("free.", 198_970_000, 199_210_000), ("And", 229_370_000, 229_850_000),
        ("we're", 229_850_000, 230_110_000), ("back.", 230_110_000, 234_290_000)]]
    cut = {"start_us": 134_660_000, "end_us": 229_370_000,
           "boundary_words": [{"cue_id": cue["id"], "text": cue["text"], "words": words}]}
    parts = source_cues([cue], [cut])
    assert parts[0]["text"] == "And we're back."
    assert parts[0]["start_us"] == 229_370_000
    assert output_cues(parts, kept_spans(0, 300_000_000, [cut]))[0]["start_us"] == 134_660_000
    cue["text"] = "Human edits must never disappear."
    with pytest.raises(ValueError, match="Review the ad cut"):
        source_cues([cue], [cut])
    assert source_cues([cue], []) == [cue]


def test_removed_intervals_have_one_reversible_shared_clock():
    cuts = [{"start_us": 10, "end_us": 20}, {"start_us": 18, "end_us": 25}]
    kept = kept_spans(0, 40, cuts)
    assert kept == [(0, 10), (25, 40)]
    assert output_cues([{"start_us": 27, "end_us": 32, "text": "Return"}], kept) == [
        {"start_us": 12, "end_us": 17, "text": "Return"}]


def test_ad_choices_are_source_bound_reversible_and_reject_concurrent_edits(tmp_path, monkeypatch):
    from rss2vid_local import media
    from rss2vid_local.models import Cue
    from rss2vid_local.pipeline import snapshot
    from rss2vid_local.store import Conflict, Store
    store = Store(tmp_path)
    job = store.create({"feed": "feed", "url": "audio", "title": "Conversation"})
    job.update(source_hash="a" * 64, source="audio.wav", duration_us=60_000_000,
               cues=[Cue(start_us=0, end_us=5_000_000, text="Human-approved words.").model_dump()])
    store.save_pipeline(job)
    original = snapshot(store.get(job["id"]), "episode", False)
    candidate = {"id": "b" * 32, "start_us": 20_000_000, "end_us": 30_000_000, "reason": "Fixture evidence"}
    monkeypatch.setattr(ads, "detect", lambda *_: [candidate])
    monkeypatch.setattr(media, "probe", lambda *_, **__: {"chapters": []})
    assert store.get(job["id"])["ad_review"] == {}
    ads.choose(store, job["id"], job["revision"], candidate["id"], True)
    with pytest.raises(Conflict):
        ads.choose(store, job["id"], job["revision"], candidate["id"], False)
    selected = store.get(job["id"])
    assert snapshot(selected, "episode", False)["cuts"] == [
        {"start_us": 20_000_000, "end_us": 30_000_000}]
    selected["source_hash"] = "c" * 64
    store.save_pipeline(selected)
    assert store.get(job["id"])["ad_review"] == {}
    selected["source_hash"] = "a" * 64
    store.save_pipeline(selected)
    assert store.get(job["id"])["ad_review"]["cuts"]
    def missing_words(*_):
        raise ads.BoundaryTimingError("Word timings unavailable.")
    with monkeypatch.context() as missing:
        missing.setattr(ads, "read_words", missing_words)
        assert ads.describe(store, job["id"])["candidates"][0]["remove"] is True
        undone = ads.choose(store, job["id"], selected["revision"], candidate["id"], False)
        assert undone["message"] == "Word timings unavailable."
    restored = store.get(job["id"])
    assert restored["speakers"] == job["speakers"] and restored["cues"] == job["cues"]
    assert snapshot(restored, "episode", False) == original


@pytest.mark.integration
def test_one_cut_keeps_encoded_camera_sound_captions_and_chapters_on_same_clock(tmp_path):
    import json
    import numpy as np
    from test_camera_render import fixture, decode
    from rss2vid_local import camera
    from rss2vid_local.media import render, probe
    from rss2vid_local.pipeline import snapshot
    store, job, path, original = fixture(tmp_path)
    selected = camera.register(store, job["episode"]["feed"], path)
    camera.bind(store, job["episode"]["feed"], selected["suggestions"][0]["identity"], selected["id"])
    sync = {"source_hash": job["source_hash"], "start_us": 2_000_000, "end_us": 23_000_000,
            "offset_us": -2_000_000, "rate_ppm": 0,
            "spans": [{"start_us": 2_000_000, "end_us": 23_000_000}]}
    with store.connection() as db:
        db.execute("UPDATE camera_links SET alignment=?", (json.dumps(sync),))
    job = store.get(job["id"])
    job["cues"].append({**job["cues"][0], "id": "f" * 32, "start_us": 16_000_000,
                        "end_us": 18_000_000, "text": "Host conversation returns."})
    job["ad_review"] = {"cuts": [{"start_us": 8_000_000, "end_us": 16_000_000}],
                        "chapters": [{"start_time": str(a), "end_time": str(b), "tags": {"title": title}}
                                     for a, b, title in [(0, 8, "Intro"), (8, 16, "Ad"), (16, 25, "Return")]]}
    for output in ("episode", "camera"):
        artifact = render(store, job, snapshot(job, output, True, 7_000_000), lambda *_: None)
        folder = store.verified_dir(artifact)
        info = probe(folder / "video.mp4", chapters=True)
        assert abs(info["duration_us"] - 2_000_000) < 50_000
        assert [c["tags"]["title"] for c in info["chapters"]] == ["Intro", "Return"]
        assert abs(float(info["chapters"][1]["start_time"]) - 1) < .002
        text = (folder / "captions.srt").read_text()
        assert "00:00:01,000 --> 00:00:02,000" in text
        assert "Host conversation returns." in text and "sponsor" not in text
        audio = np.frombuffer(decode(folder / "video.mp4", [
            "-map", "0:a", "-ac", "1", "-ar", "16000", "-f", "f32le"]), dtype="<f4")
        for out_start, source_start in ((.15, 7.15), (1.15, 16.15)):
            expected = original[round(source_start*16000):round((source_start+.6)*16000)]
            actual = audio[round(out_start*16000):round((out_start+.6)*16000)]
            assert np.corrcoef(expected, actual)[0, 1] > .98
        if output == "camera":
            for when, channel in ((.5, 0), (1.5, 1)):
                pixel = list(decode(folder / "video.mp4", ["-ss", str(when), "-frames:v", "1",
                             "-vf", "crop=32:32,scale=1:1", "-pix_fmt", "rgb24", "-f", "rawvideo"]))
                assert pixel.index(max(pixel)) == channel
