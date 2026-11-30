import copy

import pytest
from PIL import Image

from rss2vid_local.models import Visual, file_hash
from rss2vid_local.pipeline import snapshot
from rss2vid_local.visuals import scene, layout, plate_image, speaking_events, validate_assets, title_layout
from test_visuals import job, A, B, G, at


def photo(value, index, assets):
    path = assets / f"photo-{index}.png"
    Image.new("RGB", (100,100), ("red","blue","green")[index]).save(path)
    name = file_hash(path)+".png"
    path.rename(assets/name)
    value["speakers"][index].update(portrait=name,portrait_confirmed=True)


@pytest.mark.parametrize("preset",["studio_ring","margin_notes"])
@pytest.mark.parametrize("count",[0,1,2,3])
def test_only_actual_confirmed_selected_photos_form_compact_layout(count,preset,tmp_path):
    value=job()
    value["visual"]=Visual(preset=preset,featured=["",A,B,G][:3] if count<3 else [A,B,G]).model_dump()
    if count<3:
        # Leave the selected first voice without a photo; later voices must fill the real slots.
        for index in range(1,count+1):
            photo(value,index,tmp_path)
    else:
        for index in range(3):
            photo(value,index,tmp_path)
    if count==2:
        value["visual"]["featured"]=[A,B,G]
    content=scene(value,0,16_000_000)
    assert len(content["slots"])==count
    assert all(slot["portrait"] and slot["name"] not in ("Unassigned","?") for slot in content["slots"])
    assert all(not part["guests"] for part in content["activity"])
    for dimensions in ((1920,1080),(1080,1920)):
        geometry=layout(content,*dimensions)
        assert len(geometry["boxes"])==count
        assert len(geometry["labels"])==count
        snap=snapshot(value,"episode",False)
        image=plate_image(snap,geometry,tmp_path,None,12_000_000)
        assert image.size==dimensions
        if not count:
            assert speaking_events(snap,geometry)==[]
            assert geometry["caption_width"]>=dimensions[0]*.68


def test_no_photo_unknown_or_unconfirmed_voice_never_generates_an_identity_graphic(tmp_path):
    value=job()
    value["visual"]["featured"]=[A,B,G]
    photo(value,1,tmp_path)
    photo(value,2,tmp_path)
    value["speakers"][2]["portrait_confirmed"]=False
    content=scene(value,0,16_000_000)
    assert [slot["name"] for slot in content["slots"]]==["Bo"]
    assert at(content,2_000_000)["active"]==[]
    assert at(content,4_000_000)["active"]==[]
    assert at(content,6_000_000)["active"]==[0]
    assert at(content,12_000_000)["guests"]==[]
    # Speaker annotations remain untouched in editing data.
    assert value["speaker_turns"][0]["speaker_id"]==A
    assert len(value["speakers"])==3


def test_unconfirmed_photo_does_not_block_but_every_confirmed_photo_requires_repair(tmp_path):
    value=job()
    value["speakers"][2].update(portrait="e"*64+".png",portrait_confirmed=False)
    validate_assets(value,tmp_path)
    value["speakers"][2]["portrait_confirmed"]=True
    with pytest.raises(ValueError,match="replace|remove|repair"):
        validate_assets(value,tmp_path)
    value["speakers"][2].update(portrait="",portrait_confirmed=False)
    validate_assets(value,tmp_path)
    assert scene(value,0,16_000_000)["slots"]==[]


def test_only_visible_photo_changes_invalidate_photo_only_snapshot(tmp_path):
    value=job()
    before=snapshot(value,"episode",False)
    value["speakers"][0]["name"]="Different name but no image"
    assert snapshot(value,"episode",False)==before
    photo(value,0,tmp_path)
    assert snapshot(value,"episode",False)!=before
    value["speakers"][0]["portrait_confirmed"]=False
    assert snapshot(value,"episode",False)==before


@pytest.mark.parametrize("featured", [[A,B,""], [], [A,B]])
def test_every_confirmed_episode_photo_is_main_without_a_second_gate(featured,tmp_path):
    value = job()
    for index in range(3):
        photo(value,index,tmp_path)
        value["speakers"][index]["person_id"] = str(index+1)*32
    value["visual"]["featured"] = featured
    value["speakers"][2]["not_main"] = True  # Legacy flag cannot hide a still-confirmed photo.
    before = copy.deepcopy(value)
    for sample in (False,True):
        content = snapshot(value,"episode",sample)["scene"]
        assert [slot["name"] for slot in content["slots"]] == ["Ari","Bo","Guest"]
    content = scene(value,0,value["duration_us"])
    assert at(content,2_000_000)["active"] == [0]  # Third photo remains present while silent.
    assert at(content,12_000_000)["active"] == [2]
    assert value == before
    value["speakers"][2].update(portrait="",portrait_confirmed=False)
    assert [slot["name"] for slot in scene(value,0,value["duration_us"])["slots"]] == ["Ari","Bo"]


@pytest.mark.parametrize("preset",["studio_ring","margin_notes"])
@pytest.mark.parametrize("dimensions",[(1920,1080),(960,540),(1080,1920),(540,960)])
def test_more_than_three_confirmed_people_are_not_silently_dropped(preset,dimensions,tmp_path):
    value = job()
    for index in range(3):
        photo(value,index,tmp_path)
    value["speakers"].append({**value["speakers"][0],"id":"f"*32,"label":"Speaker 4",
                               "name":"Fourth confirmed person","person_id":"4"*32})
    value["visual"] = Visual(preset=preset,featured=[A,B,""]).model_dump()
    content = scene(value,0,value["duration_us"])
    assert len(content["slots"]) == 4
    geometry = layout(content,*dimensions)
    assert len(geometry["boxes"]) == 4
    if preset == "margin_notes" and dimensions[0] > dimensions[1]:
        assert geometry["title"][1] > dimensions[1]*.17+8*geometry["scale"]
    bounds = []
    for (x,y,size),label in zip(geometry["boxes"],geometry["labels"]):
        rim = round(32*geometry["scale"])
        box = (x-rim,y-rim,x+size+rim,label["y"]+label["height"])
        assert box[0] >= 0 and box[2] <= dimensions[0]
        assert box[1] > geometry["title_bottom"]
        assert box[3] < geometry["caption_y"]-dimensions[1]*.02
        assert all(box[2] <= other[0] or other[2] <= box[0] or
                   box[3] <= other[1] or other[3] <= box[1] for other in bounds)
        bounds.append(box)
    snap = snapshot(value,"episode",False)
    assert plate_image(snap,geometry,tmp_path,None,2_000_000).size == dimensions


@pytest.mark.parametrize("preset",["studio_ring","margin_notes"])
def test_optional_episode_number_is_persisted_keyed_and_agrees_in_sample_and_final(preset,tmp_path):
    from rss2vid_local.intake import parse_feed
    from rss2vid_local.store import Store
    from PIL import ImageChops
    store = Store(tmp_path/"data")
    feed = b'<rss xmlns:p="http://www.itunes.com/dtds/podcast-1.0.dtd"><channel><item><title>Number fixture</title><p:episode>42</p:episode><enclosure url="https://example.org/a.mp3" type="audio/mpeg"/></item></channel></rss>'
    episode = parse_feed(feed,"https://example.org/feed")["episodes"][0]
    saved = store.create(episode)
    value = {**job(),"id":saved["id"],"episode":saved["episode"]}
    value["visual"]["preset"] = preset
    store.save_pipeline(value)
    value = Store(store.root).get(saved["id"])
    sample,final = (snapshot(value,"episode",flag) for flag in (True,False))
    assert sample["episode_number"] == final["episode_number"] == 42
    frames = []
    for snap in (sample,final):
        geometry = layout(snap["scene"],960,540)
        frames.append(plate_image(snap,geometry,tmp_path,None))
    region = (round(960*.72),0,960,round(540*.13))
    assert ImageChops.difference(frames[0].crop(region),frames[1].crop(region)).getbbox() is None
    value["episode"].pop("episode_number")
    missing = snapshot(value,"episode",False)
    assert missing.get("episode_number") is None and missing != final
    blank = plate_image(missing,layout(missing["scene"],960,540),tmp_path,None)
    assert ImageChops.difference(blank.crop(region),frames[1].crop(region)).getbbox()
    from rss2vid_local.models import Clip
    value["clips"] = [Clip(start_us=0,end_us=15_000_000,title="Clip unchanged").model_dump()]
    clip = snapshot(value,value["clips"][0]["id"],False)
    value["episode"]["episode_number"] = 43
    assert snapshot(value,value["clips"][0]["id"],False) == clip


def test_saved_person_fragments_share_one_tile_and_restore_crowded_person(tmp_path):
    value = job()
    for index in range(3):
        photo(value, index, tmp_path)
    fragment = {**value["speakers"][0], "id": "f"*32, "label": "Speaker 4"}
    value["speakers"].insert(1, fragment)
    value["speakers"][0]["person_id"] = fragment["person_id"] = "1"*32
    value["speakers"][2]["person_id"] = "2"*32
    value["speakers"][3]["person_id"] = "3"*32
    value["visual"]["featured"] = [A, B, fragment["id"]]
    value["speaker_turns"] = [
        {"id": "1"*32, "start_us": 0, "end_us": 4_000_000, "speaker_id": A},
        {"id": "2"*32, "start_us": 2_000_000, "end_us": 6_000_000, "speaker_id": fragment["id"]},
        {"id": "3"*32, "start_us": 6_000_000, "end_us": 9_000_000, "speaker_id": G},
    ]
    value["cues"] = [{"start_us": 2_000_000, "end_us": 4_000_000, "text": "Both fragments.",
                     "speaker_id": "", "speaker_warning": "Mixed speech"}]
    before = copy.deepcopy(value)
    content = scene(value, 0, value["duration_us"])
    assert [slot["name"] for slot in content["slots"]] == ["Ari", "Bo", "Guest"]
    assert at(content, 1_000_000)["active"] == [0]
    assert at(content, 3_000_000)["active"] == [0]
    assert at(content, 5_000_000)["active"] == [0]
    assert at(content, 7_000_000)["active"] == [2]
    assert value == before
    value["speakers"][3]["not_main"] = True
    assert len(scene(value, 0, value["duration_us"])["slots"]) == 3
    value["speakers"][1]["not_main"] = True
    assert at(scene(value, 0, value["duration_us"]), 5_000_000)["active"] == [0]
    value["speakers"][1].update(portrait="",portrait_confirmed=False)
    assert at(scene(value, 0, value["duration_us"]), 5_000_000)["active"] == []
    value["speakers"][0].update(portrait="",portrait_confirmed=False)
    assert [slot["name"] for slot in scene(value,0,value["duration_us"])["slots"]] == ["Bo","Guest"]


def test_shared_name_or_photo_without_confirmed_person_id_is_not_identity(tmp_path):
    value = job()
    photo(value, 0, tmp_path)
    value["speakers"][1].update(name="Ari", portrait=value["speakers"][0]["portrait"],
                                portrait_confirmed=True)
    assert len(scene(value, 0, value["duration_us"])["slots"]) == 2


@pytest.mark.parametrize("preset", ["studio_ring", "margin_notes"])
@pytest.mark.parametrize("dimensions", [(1920,1080), (960,540), (1080,1920), (540,960)])
@pytest.mark.parametrize("count", [0,1,2,3])
def test_measured_title_rim_and_name_regions_are_separate(preset, dimensions, count, tmp_path):
    value = job()
    value["title"] = "Housing affordability and the future of Canadian cities: a conversation with Dr. Thomas Davidoff about supply, demand and the policies that shape where we live"
    value["visual"] = Visual(preset=preset, featured=[A,B,G][:count]).model_dump()
    for index in range(count):
        photo(value, index, tmp_path)
    if count:
        value["speakers"][0]["name"] = "Dr. Thomas Davidoff"
    snap = snapshot(value, "episode", False)
    geometry = layout(snap["scene"], *dimensions)
    font, text = title_layout(snap, geometry)
    tx, ty, tw = geometry["title"]
    ink_bottom = ty + max(font.getbbox(line)[3] + round(i*font.size*1.22) for i,line in enumerate(text))
    assert ink_bottom <= geometry["title_bottom"]
    title_box = (tx, ty, tx+tw, ink_bottom)
    for (x,y,size), label in zip(geometry["boxes"], geometry["labels"]):
        rim = round(32*geometry["scale"])
        box = (x-rim, y-rim, x+size+rim, label["y"]+label["height"])
        assert box[0] >= 0 and box[2] <= dimensions[0]
        assert box[1] >= 0 and box[3] < geometry["wave"][1]
        assert (title_box[2] + 8*geometry["scale"] <= box[0] or
                title_box[0] >= box[2] + 8*geometry["scale"] or
                title_box[3] + 8*geometry["scale"] <= box[1])
    assert plate_image(snap, geometry, tmp_path, None, 2_000_000).size == dimensions
