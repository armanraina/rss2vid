import json
import pytest

from rss2vid_local.models import Cue, Clip
from rss2vid_local.pipeline import relative_cues, snapshot, render_key, suggestions, import_suggestions
from rss2vid_local.media import display_cues


def job():
    return {"id": "a" * 32, "duration_us": 80_000_000, "source_hash": "audio",
            "title": "Episode", "brand": {"show": "Show", "accent": "#b11f4b", "logo": ""},
            "tool_signature": "tools", "transcript_revision": 3, "clips": [],
            "cues": [Cue(start_us=i * 10_000_000, end_us=(i + 1) * 10_000_000,
                         text=f"Sentence {i}.").model_dump() for i in range(8)]}


def test_caption_intersection():
    result = relative_cues([Cue(start_us=0, end_us=2_000_000, text="Hi")],
                           1_000_000, 3_000_000)
    assert result[0].start_us == 0
    assert result[0].end_us == 1_000_000


def test_clip_change_does_not_invalidate_episode():
    value = job()
    before = render_key(snapshot(value, "episode", False))
    value["clips"] = [Clip(start_us=0, end_us=20_000_000, title="Clip").model_dump()]
    assert render_key(snapshot(value, "episode", False)) == before


def test_cue_outside_clip_does_not_invalidate_clip():
    value = job()
    value["clips"] = [Clip(start_us=0, end_us=20_000_000, title="Clip").model_dump()]
    clip_id = value["clips"][0]["id"]
    before = render_key(snapshot(value, clip_id, False))
    value["cues"][-1]["text"] = "Edited outside clip."
    assert render_key(snapshot(value, clip_id, False)) == before


def test_heuristics_are_labeled_and_preserve_existing():
    value = job()
    clips = suggestions(value)
    assert clips and all(c["provenance"] == "Heuristic suggestion" for c in clips)
    assert all(a["end_us"] <= b["start_us"] or b["end_us"] <= a["start_us"]
               for i, a in enumerate(clips) for b in clips[i + 1:])
    value["clips"] = clips
    assert suggestions(value) == []


def test_import_rejects_wrong_revision_and_extra_fields():
    value = job()
    with pytest.raises(ValueError, match="revision"):
        import_suggestions(value, json.dumps({"job_id": value["id"],
                                             "transcript_revision": 1, "clips": []}))
    with pytest.raises(ValueError):
        import_suggestions(value, json.dumps({"job_id": value["id"],
                                             "transcript_revision": 3, "clips": [], "command": "run"}))


def test_display_cues_have_two_lines_and_preserve_interval():
    cue = Cue(start_us=0, end_us=10_000_000, text="A longer sentence with words. " * 10).model_dump()
    result = display_cues([cue], 1080, 54)
    assert len(result) > 1
    assert all(c["text"].count("\n") <= 1 for c in result)
    assert result[0]["start_us"] == 0 and result[-1]["end_us"] == 10_000_000


def test_playlist_refused_before_probe(tmp_path):
    from rss2vid_local.media import probe
    file = tmp_path / "input.audio"
    file.write_text("#EXTM3U\nfile:///private/audio.wav")
    with pytest.raises(ValueError, match="playlists"):
        probe(file)
