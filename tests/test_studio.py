import copy

import pytest
from PIL import Image

from rss2vid_local.models import Cue, Speaker, Visual
from rss2vid_local.pipeline import snapshot, sample_window
from rss2vid_local.speakers import summaries
from rss2vid_local.visuals import layout, plate_image, title_layout, scene
from test_visuals import job, A, B, G


def test_main_visibility_uses_union_of_corrected_speech_and_strict_boundary():
    value = job()
    value["duration_us"] = 200_000_000
    value["speaker_turns"] = [
        {"id": "1"*32, "start_us": 0, "end_us": 40_000_000, "speaker_id": A},
        {"id": "2"*32, "start_us": 20_000_000, "end_us": 60_000_000, "speaker_id": A},
        {"id": "3"*32, "start_us": 80_000_000, "end_us": 140_000_001, "speaker_id": B},
    ]
    groups = {s["id"]: s for s in summaries(value)}
    assert groups[A]["total_us"] == 60_000_000
    assert not groups[A]["main_eligible"]
    assert groups[B]["main_eligible"]
    value["speakers"][1]["not_main"] = True
    assert not next(s for s in summaries(value) if s["id"] == B)["main_eligible"]
    value["speakers"][1]["not_main"] = False
    assert next(s for s in summaries(value) if s["id"] == B)["main_eligible"]
    value["speakers"][2].update(portrait="f"*64+".png",portrait_confirmed=True,not_main=True)
    assert next(s for s in summaries(value) if s["id"] == G)["main_eligible"]
    assert len(value["speakers"]) == 3


def test_speech_first_samples_and_custom_windows_leave_final_snapshot_unchanged():
    value = job()
    value["duration_us"] = 90_000_000
    value["speaker_turns"] = []
    value["cues"] = [Cue(start_us=20_000_000, end_us=30_000_000, text="A voice begins.").model_dump()]
    final = snapshot(value, "episode", False)
    assert sample_window(value, "episode") == (20_000_000, 30_000_000)
    first = snapshot(value, "episode", True)
    later = snapshot(value, "episode", True, 50_000_000, 6_000_000)
    assert (first["start_us"], later["start_us"], later["end_us"]) == (20_000_000, 50_000_000, 56_000_000)
    assert snapshot(value, "episode", False) == final
    value["cues"] = []
    with pytest.raises(ValueError, match="speech"):
        sample_window(value, "episode")
    assert sample_window(value, "episode", 40_000_000, 5_000_000) == (40_000_000, 45_000_000)


@pytest.mark.parametrize("count", [1, 2, 3])
@pytest.mark.parametrize("preset", ["studio_ring", "margin_notes"])
def test_one_two_three_portraits_fit_both_formats_and_third_voice_lights(count, preset, tmp_path):
    from test_photo_scenes import photo
    value = job()
    for index in range(count):
        photo(value,index,tmp_path)
    value["visual"] = Visual(preset=preset, featured=[A,B,G][:count]).model_dump()
    content = scene(value, 0, 16_000_000)
    assert len(content["slots"]) == count
    if count == 3:
        assert next(p for p in content["activity"] if p["start_us"] <= 12_000_000 < p["end_us"])["active"] == [2]
    for width,height in [(1920,1080),(1080,1920)]:
        geo = layout(content,width,height)
        for x,y,size in geo["boxes"]:
            assert width*.05 <= x and x+size <= width*.95
            assert 0 <= y and y+size < height*.8
        snap = snapshot(value,"episode",False)
        plate = plate_image(snap,geo,tmp_path,None,12_000_000)
        assert isinstance(plate, Image.Image)


def test_ordinary_long_vertical_clip_title_fits_without_losing_words_or_shrinking_captions(tmp_path):
    value = job()
    value["title"] = ("Community conversations examine practical municipal choices and the everyday tradeoffs behind decisions affecting us all")[:120]
    snap = snapshot(value,"episode",False)
    geo = layout(snap["scene"],1080,1920)
    original_size = geo["caption_size"]
    font, words = title_layout(snap,geo)
    assert " ".join(words).split() == value["title"].split()
    assert font.size >= 28
    assert geo["caption_size"] == original_size
    plate_image(snap,geo,tmp_path,None)


def test_legacy_order_can_include_more_than_three_and_minor_metadata_preserves_identity():
    assert Visual(featured=[A,B,G,"e"*32]).featured == [A,B,G,"e"*32]
    value = job()
    before = snapshot(value,"episode",False)
    value["speakers"][2] = Speaker(**{**value["speakers"][2],"not_main":True}).model_dump()
    assert snapshot(value,"episode",False) == before
