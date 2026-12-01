import copy

import pytest

from rss2vid_local.readiness import SpeakerHold, speaker_readiness


def recording(duration=600_000_000):
    return {"duration_us": duration, "speakers": [], "speaker_turns": [], "cues": []}


def group(value, identity="host", **changes):
    item = {"id": identity, "label": "Speaker " + str(len(value["speakers"]) + 1),
            "name": "", "confirmed": False, "portrait": "", "portrait_confirmed": False}
    item.update(changes)
    value["speakers"].append(item)
    return item


def turn(value, identity, start, end):
    value["speaker_turns"].append({"speaker_id": identity, "start_us": start * 1_000_000,
                                   "end_us": end * 1_000_000})


def test_substantial_unresolved_and_fragmented_unknown_speech_are_held_without_mutation():
    value = recording()
    group(value, name="Often seen host")
    turn(value, "host", 0, 30)
    turn(value, "", 40, 55)
    turn(value, "missing-group", 60, 75)
    before = copy.deepcopy(value)
    state = speaker_readiness(value)
    assert not state["ready"]
    assert {g["speaker_id"]: g["total_us"] for g in state["unresolved"]} == {
        "host": 30_000_000, "": 30_000_000}
    assert value == before
    with pytest.raises(SpeakerHold) as caught:
        raise SpeakerHold(state)
    assert caught.value.readiness is state
    assert "Speaker review required" in str(caught.value)


def test_confirmed_photos_and_explicit_photoless_exclusions_resolve_but_names_do_not():
    value = recording(60_000_000)
    group(value, name="Host", confirmed=True, portrait="host.png", portrait_confirmed=True, not_main=True)
    group(value, "excluded", not_main=True)
    turn(value, "host", 0, 20)
    turn(value, "excluded", 20, 40)
    assert speaker_readiness(value)["ready"]
    value["speakers"][0]["portrait_confirmed"] = False
    value["speakers"][0]["not_main"] = False
    assert not speaker_readiness(value)["ready"]


@pytest.mark.parametrize("duration,threshold", [(20, 6), (300, 15), (7200, 30)])
def test_duration_scaled_threshold_includes_boundary(duration, threshold):
    value = recording(duration * 1_000_000)
    turn(value, "", 0, threshold)
    assert speaker_readiness(value)["substantial_us"] == threshold * 1_000_000
    assert not speaker_readiness(value)["ready"]
    value["speaker_turns"][0]["end_us"] -= 1
    assert speaker_readiness(value)["ready"]


def test_uncovered_transcript_speech_counts_once_and_music_does_not():
    value = recording(60_000_000)
    group(value, name="Host", confirmed=True, portrait="host.png", portrait_confirmed=True)
    turn(value, "host", 0, 10)
    value["cues"] = [{"start_us": 0, "end_us": 16_000_000, "text": "Host then unknown"},
                     {"start_us": 20_000_000, "end_us": 60_000_000, "text": "[Music]"}]
    state = speaker_readiness(value)
    assert state["unresolved"][0]["total_us"] == 6_000_000
    value["cues"] *= 2
    assert speaker_readiness(value)["unresolved"][0]["total_us"] == 6_000_000


def test_photo_never_hides_unconfirmed_name_with_stale_not_main():
    value = recording(20_000_000)
    group(value, portrait="photo.png", portrait_confirmed=True, not_main=True)
    turn(value, "host", 0, 10)
    assert not speaker_readiness(value)["ready"]


def test_same_voice_guest_fragments_are_one_review_item_without_becoming_an_identity():
    value = recording()
    group(value, "guest")
    group(value, "fragment", same_voice_as="guest")
    turn(value, "guest", 0, 100)
    turn(value, "fragment", 100, 140)
    state = speaker_readiness(value)
    assert [(item["speaker_id"],item["total_us"]) for item in state["unresolved"]] == [
        ("guest",140_000_000)]
    assert not value["speakers"][0]["confirmed"]


def test_malformed_legacy_guest_links_never_hide_substantial_voices():
    value = recording()
    group(value,"a",same_voice_as="b")
    group(value,"b",same_voice_as="a")
    turn(value,"a",0,100)
    turn(value,"b",100,200)
    assert len(speaker_readiness(value)["unresolved"]) == 2


def test_break_classification_requires_a_bounded_return_and_excludes_straddling_groups():
    from rss2vid_local.readiness import editorial_non_main
    value = recording()
    group(value,"inside")
    group(value,"straddles")
    turn(value,"inside",20,40)
    turn(value,"straddles",0,60)
    value["cues"] = [{"start_us":0,"end_us":10_000_000,"text":"We need to take an ad break."}]
    assert editorial_non_main(value) == set()
    value["cues"].append({"start_us":50_000_000,"end_us":51_000_000,"text":"And we're back."})
    assert editorial_non_main(value) == {"inside"}
    value["cues"][-1]["start_us"] = 400_000_000
    assert editorial_non_main(value) == set()


def test_already_mapped_overlapping_speech_duplicate_captions_and_silence_leave_no_false_blocker():
    value=recording(600_000_000)
    for index in range(8):
        identity=f"part-{index}"
        group(value,identity,name="Confirmed person",confirmed=True,portrait="portrait.png",portrait_confirmed=True)
        turn(value,identity,index*30,index*30+40)
        value["cues"].extend([{"start_us":index*30_000_000,"end_us":(index*30+40)*1_000_000,"text":"Speech."}]*2)
    value["cues"].append({"start_us":300_000_000,"end_us":500_000_000,"text":"[Silence]"})
    assert speaker_readiness(value)["ready"]
    assert speaker_readiness(value)["unclustered_passages"]==[]


def test_interval_accounting_preserves_overlaps_gaps_clipping_and_duplicate_cues():
    import random
    randomizer = random.Random(731)
    for _ in range(40):
        value = recording(120_000_000)
        group(value, "a")
        group(value, "b")
        group(value, "excluded", not_main=True)
        group(value, "confirmed", name="Host", confirmed=True, portrait="host.png", portrait_confirmed=True)
        expected = {identity: set() for identity in ("", "a", "b", "excluded", "confirmed")}
        covered = set()
        for _ in range(35):
            start = randomizer.randrange(-10, 125)
            end = start + randomizer.randrange(1, 24)
            identity = randomizer.choice(["", "a", "b", "missing", "excluded", "confirmed"])
            turn(value, identity, start, end)
            points = set(range(max(0, start), min(120, end)))
            expected[identity if identity in expected else ""].update(points)
            covered.update(points)
        for _ in range(45):
            start = randomizer.randrange(-10, 125)
            end = start + randomizer.randrange(1, 35)
            identity = randomizer.choice(["", "a", "b", "missing", "excluded", "confirmed"])
            music = randomizer.choice([False, False, True])
            value["cues"].append({"start_us":start * 1_000_000, "end_us":end * 1_000_000,
                                  "speaker_id":identity, "text":"[Music]" if music else "Speech"})
            if not music:
                points = set(range(max(0, start), min(120, end))) - covered
                expected[identity if identity in expected else ""].update(points)
        value["cues"] += value["cues"][:10]
        randomizer.shuffle(value["speaker_turns"])
        randomizer.shuffle(value["cues"])
        actual = speaker_readiness(value)
        assert {item["speaker_id"]:item["total_us"] for item in actual["unresolved"]} == {
            identity:len(points) * 1_000_000 for identity, points in expected.items()
            if identity not in ("excluded", "confirmed") and len(points) >= 6}


def test_long_episode_fragmented_coverage_counts_only_uncovered_caption_gaps():
    value = recording(3_600_000_000)
    group(value, name="Host", confirmed=True, portrait="host.png", portrait_confirmed=True)
    for index in range(1800):
        start = index * 2_000_000
        value["speaker_turns"].append({"speaker_id":"host", "start_us":start, "end_us":start + 1_000_000})
        value["cues"].append({"start_us":start, "end_us":start + 2_000_000, "text":"Speech"})
    assert speaker_readiness(value)["unresolved"] == [{
        "speaker_id":"", "label":"Unknown / unclustered", "total_us":1_800_000_000,
        "reason":"Unclustered speech needs review"}]
