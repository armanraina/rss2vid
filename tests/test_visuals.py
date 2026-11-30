import copy

import pytest

from rss2vid_local.models import Clip, Cue, Visual
from rss2vid_local.pipeline import snapshot, render_key
from rss2vid_local.visuals import scene

A, B, G = "a" * 32, "b" * 32, "c" * 32


def job():
    groups = [{"id": identity, "label": f"Speaker {i}", "name": name, "confirmed": True}
              for i, (identity, name) in enumerate([(A, "Ari"), (B, "Bo"), (G, "Guest")], 1)]
    return {"id": "d" * 32, "title": "Room tone", "duration_us": 16_000_000,
            "source_hash": "fixture", "tool_signature": "tools", "brand":
            {"show": "Field recordings", "accent": "#b11f4b", "logo": ""},
            "clips": [], "speakers": groups, "history": [], "revision": 0,
            "transcript_revision": 0, "visual": Visual(preset="studio_ring", featured=[A, B]).model_dump(),
            "cues": [], "speaker_turns": [
                {"id": "1" * 32, "start_us": 1_000_000, "end_us": 3_000_000, "speaker_id": A},
                {"id": "2" * 32, "start_us": 3_000_000, "end_us": 5_000_000, "speaker_id": ""},
                {"id": "3" * 32, "start_us": 5_000_000, "end_us": 7_000_000, "speaker_id": B},
                {"id": "4" * 32, "start_us": 7_000_000, "end_us": 9_000_000, "speaker_id": A},
                {"id": "5" * 32, "start_us": 7_000_000, "end_us": 9_000_000, "speaker_id": B},
                {"id": "6" * 32, "start_us": 9_000_000, "end_us": 11_000_000, "speaker_id": A, "confirmed": True},
                {"id": "7" * 32, "start_us": 9_000_000, "end_us": 11_000_000, "speaker_id": B, "confirmed": True},
                {"id": "8" * 32, "start_us": 11_000_000, "end_us": 13_000_000, "speaker_id": G},
                {"id": "9" * 32, "start_us": 13_000_000, "end_us": 15_000_000, "speaker_id": A}]}


def at(value, time):
    return next(part for part in value["activity"] if part["start_us"] <= time < part["end_us"])


def photo_job():
    value = job()
    for index in (0,1):
        value["speakers"][index].update(portrait=str(index+1)*64+".png",portrait_confirmed=True)
    return value


def test_turn_lighting_is_honest_and_does_not_hold_through_gaps():
    value = scene(photo_job(), 0, 16_000_000)
    assert at(value, 500_000)["active"] == []
    assert at(value, 2_000_000)["active"] == [0]
    assert at(value, 4_000_000)["active"] == []
    assert at(value, 6_000_000)["active"] == [1]
    assert at(value, 8_000_000)["active"] == []
    assert at(value, 10_000_000)["active"] == [0, 1]
    assert at(value, 12_000_000)["active"] == []
    assert at(value, 12_000_000)["guests"] == []
    assert at(value, 15_500_000)["active"] == []


def test_unknown_cue_override_wins_over_a_detected_known_voice():
    value = photo_job()
    value["cues"] = [Cue(start_us=13_000_000, end_us=15_000_000, text="Unknown.",
                        speaker_override=True).model_dump()]
    assert at(scene(value, 0, 16_000_000), 14_000_000)["active"] == []
    value["cues"][0].update(speaker_id=B, speaker="Bo", confirmed=True)
    assert at(scene(value, 0, 16_000_000), 14_000_000)["active"] == [1]


def test_explicit_overlap_can_light_both_while_its_caption_remains_unnamed():
    value = photo_job()
    value["cues"] = [Cue(start_us=7_000_000, end_us=11_000_000, text="Both voices.",
                        speaker_warning="Mixed speech").model_dump()]
    result = scene(value, 0, 16_000_000)
    assert at(result, 8_000_000)["active"] == []
    assert at(result, 10_000_000)["active"] == [0, 1]
    value["cues"][0]["speaker_override"] = True
    assert at(scene(value, 0, 16_000_000), 10_000_000)["active"] == []


def test_unconfirmed_identity_never_lights_or_borrows_a_photo():
    value = job()
    value["speakers"][0].update(name="", confirmed=False, portrait="e" * 64 + ".png",
                                portrait_confirmed=False)
    result = scene(value, 0, 16_000_000)
    assert at(result, 2_000_000)["active"] == []
    assert result["slots"] == []


def test_classic_snapshots_keep_their_exact_shape():
    value = job()
    value.pop("visual")
    before = snapshot(value, "episode", False)
    assert "scene" not in before
    value["visual"] = Visual(preset="classic").model_dump()
    value["speakers"][0]["portrait"] = "e" * 64 + ".png"
    assert snapshot(value, "episode", False) == before


def test_turn_edits_invalidate_only_intersecting_outputs():
    value = photo_job()
    clip = Clip(start_us=0, end_us=15_000_000, title="Clip").model_dump()
    value["clips"] = [clip]
    before = render_key(snapshot(value, clip["id"], False))
    value["speaker_turns"].append({"id": "f" * 32, "start_us": 15_000_000,
                                   "end_us": 16_000_000, "speaker_id": B})
    assert render_key(snapshot(value, clip["id"], False)) == before
    value["speaker_turns"][0]["end_us"] = 2_000_000
    assert render_key(snapshot(value, clip["id"], False)) != before


def test_only_visible_photos_crops_and_effects_invalidate():
    value = job()
    before = render_key(snapshot(value, "episode", False))
    value["speakers"][2].update(portrait="e" * 64 + ".png", portrait_confirmed=True)
    assert render_key(snapshot(value, "episode", False)) != before
    value["speakers"][2]["portrait_confirmed"] = False
    assert render_key(snapshot(value, "episode", False)) == before
    value["speakers"][0].update(portrait="f" * 64 + ".png", portrait_confirmed=True)
    photo = render_key(snapshot(value, "episode", False))
    assert photo != before
    value["speakers"][0]["crop"] = {"x": .1, "y": .2, "zoom": 2}
    assert render_key(snapshot(value, "episode", False)) != photo
    value["speaker_turns"] = []
    plain = render_key(snapshot(value, "episode", False))
    value["visual"]["effect"] = "outline"
    assert render_key(snapshot(value, "episode", False)) == plain


def test_illegible_palettes_and_duplicate_slots_are_rejected():
    with pytest.raises(ValueError, match="contrast"):
        Visual(preset="studio_ring", background="#222222", accent="#333333")
    with pytest.raises(ValueError, match="different"):
        Visual(preset="studio_ring", featured=[A, A])


def stored_job(tmp_path):
    from rss2vid_local.store import Store
    store = Store(tmp_path)
    created = store.create({"feed": "fixture", "url": "fixture", "title": "Room tone"})
    identity = created["id"]
    created.update(job())
    created["id"] = identity
    store.save_pipeline(created)
    return store, created


def test_merge_and_name_edits_require_photo_reconfirmation(tmp_path):
    from PIL import Image
    from rss2vid_local.models import file_hash
    from rss2vid_local.speakers import merge_groups
    store, value = stored_job(tmp_path)
    assets = store.job_dir(value["id"]) / "assets"
    assets.mkdir()
    for index, color in enumerate(["red", "blue"]):
        path = assets / "photo.png"
        Image.new("RGB", (32, 32), color).save(path)
        filename = file_hash(path) + ".png"
        path.rename(assets / filename)
        value["speakers"][index].update(portrait=filename, portrait_confirmed=True)
    store.save_pipeline(value)
    target_photo = value["speakers"][1]["portrait"]
    merged = store.edit(value["id"], 0, merge_groups(value, A, B))
    target = next(group for group in merged["speakers"] if group["id"] == B)
    assert target["portrait"] == target_photo and not target["portrait_confirmed"]
    assert merged["visual"]["featured"] == ["", B]
    groups = copy.deepcopy(merged["speakers"])
    groups[0].update(name="Renamed", portrait_confirmed=True)
    renamed = store.edit(value["id"], merged["revision"], {"speakers": groups})
    assert not renamed["speakers"][0]["portrait_confirmed"]


def test_local_portrait_upload_preview_and_origin_guards(tmp_path):
    import io
    from PIL import Image
    from fastapi.testclient import TestClient
    from rss2vid_local.api import create_app
    store, value = stored_job(tmp_path)
    buffer = io.BytesIO()
    Image.new("RGB", (180, 100), "red").save(buffer, "PNG")
    with TestClient(create_app(tmp_path, start_worker=False), base_url="http://127.0.0.1:8765",
                    headers={"Origin": "http://127.0.0.1:8765"}) as client:
        url = f"/api/jobs/{value['id']}/speakers/{A}/portrait"
        files = {"file": ("not-trusted.png", buffer.getvalue(), "image/png")}
        data = {"revision": 0, "rights_confirmed": "false", "portrait_confirmed": "true"}
        assert client.post(url, files=files, data=data).status_code == 400
        data["rights_confirmed"] = "true"
        response = client.post(url, files=files, data=data)
        assert response.status_code == 200
        saved = response.json()
        assert saved["speakers"][0]["portrait_confirmed"]
        assert client.post(url, files=files, data=data).status_code == 409
        portrait = store.job_dir(value["id"]) / "assets" / saved["speakers"][0]["portrait"]
        data["revision"] = saved["revision"]
        with portrait.open("rb"):
            repeated = client.post(url, files=files, data=data)
        assert repeated.status_code == 200
        assert repeated.json()["speakers"][0]["portrait"] == saved["speakers"][0]["portrait"]
        saved = repeated.json()
        image = client.get(url + "?x=0&y=1&zoom=2")
        assert image.status_code == 200 and Image.open(io.BytesIO(image.content)).size == (320, 320)
        preview = client.post(f"/api/jobs/{value['id']}/visual-preview", json={
            "revision": saved["revision"], "visual": saved["visual"], "at_us": 2_000_000,
            "format": "vertical"})
        assert preview.status_code == 200
        assert preview.json()["image"].startswith("data:image/png;base64,")
        assert store.get(value["id"])["revision"] == saved["revision"]
        assert client.post(url, files=files, data=data,
                           headers={"Origin": "https://example.org"}).status_code == 403
