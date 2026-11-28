import copy

import pytest
from PIL import Image

from rss2vid_local.models import Visual, file_hash
from rss2vid_local.pipeline import snapshot
from rss2vid_local.visuals import scene, layout, plate_image, speaking_events, validate_assets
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


def test_missing_unselected_photo_does_not_block_but_confirmed_selected_photo_requires_repair(tmp_path):
    value=job()
    value["speakers"][2].update(portrait="e"*64+".png",portrait_confirmed=True)
    validate_assets(value,tmp_path)
    value["visual"]["featured"]=[G]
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
