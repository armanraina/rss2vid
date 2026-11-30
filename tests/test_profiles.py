import io

import pytest
from PIL import Image
from fastapi.testclient import TestClient

from rss2vid_local import profiles
from rss2vid_local.models import Brand, Cue, Speaker, Visual, file_hash
from rss2vid_local.store import Conflict, Store

FEED = "https://example.org/podcast/feed"


def job(store, guid="one", feed=FEED):
    return store.create({"feed": feed, "guid": guid, "url": "https://example.org/audio.mp3",
                         "title": "Podcast episode", "show": "A podcast"})


def picture():
    buffer = io.BytesIO()
    Image.new("RGB", (40, 50), "#334455").save(buffer, format="PNG")
    return buffer.getvalue()


def test_saved_look_and_icon_copy_to_new_episode_without_changing_old_or_other_feed(tmp_path):
    store = Store(tmp_path)
    original = job(store)
    assets = store.job_dir(original["id"]) / "assets"
    assets.mkdir()
    image = assets / "temporary.png"
    image.write_bytes(picture())
    filename = file_hash(image) + ".png"
    image.rename(assets / filename)
    updated = store.edit(original["id"], original["revision"], {
        "brand": Brand(show="Saved podcast", accent="#83e6c2", logo=filename).model_dump(),
        "visual": Visual(preset="margin_notes").model_dump()})
    profiles.remember_branding(store, updated)
    latest = job(Store(tmp_path), "two")
    other = job(store, "three", "https://example.org/another")
    assert latest["brand"] == updated["brand"]
    assert latest["visual"]["preset"] == "margin_notes"
    assert latest["visual"]["featured"] == []
    assert file_hash(store.job_dir(latest["id"]) / "assets" / filename) + ".png" == filename
    assert other["brand"]["show"] == "A podcast" and not other["brand"]["logo"]
    assert store.get(original["id"])["revision"] == updated["revision"]


def test_library_people_are_not_automatically_reused_for_anonymous_group_numbers(tmp_path):
    store = Store(tmp_path)
    first = job(store)
    person = profiles.add_person(store, FEED, "Ari", picture(), True)
    next_job = job(store, "two")
    group = Speaker(id="a"*32, label="Speaker 1").model_dump()
    next_job["speakers"] = [group]
    store.save_pipeline(next_job)
    assert not store.get(next_job["id"])["speakers"][0]["portrait"]
    mapped = profiles.assign_person(store, next_job["id"], next_job["revision"], group["id"], person["id"])
    assigned = mapped["speakers"][0]
    assert assigned["name"] == "Ari" and assigned["portrait_confirmed"]
    assert assigned["person_id"] == person["id"]
    assert assigned["id"] in mapped["visual"]["featured"]
    assert file_hash(store.job_dir(next_job["id"]) / "assets" / assigned["portrait"]) + ".png" == assigned["portrait"]
    assert store.get(first["id"])["speakers"] == []
    assert profiles.get_show_profile(Store(tmp_path), FEED)["people"][0]["id"] == person["id"]


def test_grouping_remapping_and_undo_preserve_fragments_and_timing(tmp_path):
    store = Store(tmp_path)
    value = job(store)
    value["speakers"] = [Speaker(id=c*32, label=f"Speaker {i+1}").model_dump()
                         for i,c in enumerate("abcd")]
    value["duration_us"] = 10_000_000
    value["speaker_turns"] = [{"id":str(i+1)*32,"start_us":i*2_000_000,"end_us":(i+1)*2_000_000,
                               "speaker_id":group["id"],"confirmed":True}
                              for i,group in enumerate(value["speakers"])]
    value["cues"] = [Cue(id="f"*32,start_us=0,end_us=2_000_000,text="Keep these exact manual words.",
                        speaker_override=True).model_dump()]
    store.save_pipeline(value)
    people = [profiles.add_person(store, FEED, name, picture(), True) for name in ("Guest","Host one","Host two")]
    for group, person in zip(value["speakers"], [people[0],people[0],people[1],people[2]]):
        value = profiles.assign_person(store, value["id"], value["revision"], group["id"], person["id"])
    assert value["visual"]["featured"] == ["a"*32,"c"*32,"d"*32]
    moved = profiles.assign_person(store,value["id"],value["revision"],"a"*32,people[1]["id"])
    assert moved["visual"]["featured"] == ["b"*32,"c"*32,"d"*32]
    value = profiles.assign_person(store,moved["id"],moved["revision"],"a"*32,people[0]["id"])
    original_ids = [group["id"] for group in value["speakers"]]
    with TestClient(create_profile_app(tmp_path), base_url="http://127.0.0.1:8765",
                    headers={"Origin":"http://127.0.0.1:8765"}) as client:
        url = f"/api/jobs/{value['id']}/people"
        cleared = client.post(url+"/assign", json={"revision":value["revision"],"speaker_id":"a"*32}).json()
        assert cleared["visual"]["featured"] == ["b"*32,"c"*32,"d"*32]
        assert "a"*32 in cleared["voice_undo"]
        cleared["speakers"][0]["not_main"] = True
        excluded = store.edit(value["id"],cleared["revision"],{"speakers":cleared["speakers"]})
        response = client.post(url+"/undo", json={"revision":excluded["revision"],"speaker_id":"a"*32})
        assert response.status_code == 200, response.text
        restored = response.json()
        assert restored["speakers"][0]["person_id"] == people[0]["id"]
        assert restored["speakers"][0]["not_main"]
        assert [group["id"] for group in restored["speakers"]] == original_ids
        assert restored["cues"] == value["cues"] and restored["speaker_turns"] == value["speaker_turns"]
        assert client.post(url+"/undo", json={"revision":cleared["revision"],"speaker_id":"a"*32}).status_code == 409


def create_profile_app(path):
    from rss2vid_local.api import create_app
    return create_app(path, start_worker=False)


def test_portrait_permission_scope_conflicts_and_missing_assets_are_explicit(tmp_path):
    store = Store(tmp_path)
    with pytest.raises(ValueError, match="rights"):
        profiles.add_person(store, FEED, "Ari", picture(), False)
    person = profiles.add_person(store, FEED, "Ari", picture(), True)
    other = job(store, feed="https://example.org/different")
    group = Speaker(id="b"*32, label="Speaker 1").model_dump()
    other["speakers"] = [group]
    store.save_pipeline(other)
    with pytest.raises(ValueError, match="podcast"):
        profiles.assign_person(store, other["id"], 0, group["id"], person["id"])
    same = job(store, "same")
    same["speakers"] = [group]
    store.save_pipeline(same)
    with pytest.raises(Conflict):
        profiles.assign_person(store, same["id"], 4, group["id"], person["id"])
    profiles.profile_dir(store, FEED).joinpath("assets", person["portrait"]).unlink()
    with pytest.raises(ValueError, match="replace|remove"):
        profiles.assign_person(store, same["id"], 0, group["id"], person["id"])
    assert not store.get(same["id"])["speakers"][0]["portrait"]


def test_confirmed_mapping_replaces_legacy_minor_gate_and_photo_removal_is_explicit(tmp_path):
    from rss2vid_local.visuals import featured_people
    store = Store(tmp_path)
    value = job(store)
    value["speakers"] = [Speaker(id=c*32,label=f"Speaker {i+1}").model_dump() for i,c in enumerate("ab")]
    store.save_pipeline(value)
    person = profiles.add_person(store,FEED,"Guest",picture(),True)
    for group in value["speakers"]:
        value = profiles.assign_person(store,value["id"],value["revision"],group["id"],person["id"])
    value["speakers"][0]["not_main"] = True
    value = store.edit(value["id"],value["revision"],{"speakers":value["speakers"]})
    assert featured_people(value) == ["a"*32]
    mapped = profiles.assign_person(store,value["id"],value["revision"],"a"*32,person["id"])
    assert not mapped["speakers"][0]["not_main"] and mapped["visual"]["featured"] == ["a"*32]
    removed = profiles.replace_assignment(store,mapped["id"],mapped["revision"],"a"*32)
    assert featured_people(removed) == ["b"*32]


def test_profile_rights_and_show_audio_defaults_are_independent(tmp_path):
    store = Store(tmp_path)
    before = profiles.get_show_profile(store, FEED)
    assert not before["rights_confirmed"]
    profiles.confirm_rights(store, FEED)
    assert profiles.get_show_profile(Store(tmp_path), FEED)["rights_confirmed"]
    assert not profiles.get_show_profile(store, "https://example.org/other")["rights_confirmed"]
    assert job(store)["audio_settings"]["effective_mode"] == "original"


def test_profile_api_add_maps_once_and_can_continue_without_photo(tmp_path):
    from rss2vid_local.api import create_app
    app = create_app(tmp_path, start_worker=False)
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        client.headers["Origin"] = "http://127.0.0.1:8765"
        value = job(app.state.store)
        value["speakers"] = [Speaker(id="c"*32, label="Speaker 1").model_dump()]
        app.state.store.save_pipeline(value)
        url = f"/api/jobs/{value['id']}"
        result = client.post(url + "/people", data={
            "revision": 0, "name": "Ari", "speaker_id": "c"*32, "rights_confirmed": "true"},
            files={"file": ("person.png", picture(), "image/png")})
        assert result.status_code == 200
        mapped = result.json()
        assert mapped["speakers"][0]["portrait_confirmed"]
        assert len(mapped["show_profile"]["people"]) == 1
        person_id = mapped["show_profile"]["people"][0]["id"]
        assert client.get(url + f"/people/{person_id}/portrait").status_code == 200
        remembered = client.post(url + "/people/remember", json={
            "revision": mapped["revision"], "speaker_id": "c"*32})
        assert remembered.status_code == 200
        mapped = remembered.json()
        assert len(mapped["show_profile"]["people"]) == 1
        skipped = client.post(url + "/people/assign", json={
            "revision": mapped["revision"], "speaker_id": "c"*32, "person_id": ""})
        assert skipped.status_code == 200
        assert not skipped.json()["speakers"][0]["portrait"]
        assert not skipped.json()["visual"]["featured"]
        assert len(skipped.json()["show_profile"]["people"]) == 1
        removed = client.request("DELETE", url + f"/people/{person_id}",
                                 json={"revision": skipped.json()["show_profile"]["revision"]})
        assert removed.status_code == 200
        assert removed.json()["show_profile"]["people"] == []
        assert (app.state.store.job_dir(value["id"]) / "assets" / mapped["speakers"][0]["portrait"]).is_file()
