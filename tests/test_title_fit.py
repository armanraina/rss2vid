import unicodedata

import pytest
from PIL import Image, ImageFont

from rss2vid_local.models import Clip, file_hash
from rss2vid_local.pipeline import snapshot
from rss2vid_local.visuals import SANS, layout, plate_image, title_layout
from test_visuals import photo_job


FAILED_REEL = ("And on the other hand, like a lot in municipal elections, your electorate "
               "is not necessarily dominated by South Asian an")


@pytest.mark.parametrize("preset",["studio_ring","margin_notes","classic"])
@pytest.mark.parametrize("vertical",[False,True])
def test_long_titles_are_prepared_before_render_without_losing_metadata(tmp_path, preset, vertical):
    value = photo_job()
    value["visual"]["preset"] = preset
    title = "W"*(120 if vertical else 200)
    if vertical:
        clip = Clip(start_us=0,end_us=15_000_000,title=title).model_dump()
        value["clips"] = [clip]
        output = clip["id"]
    else:
        value["title"] = title
        output = "episode"
    snap = snapshot(value,output,False)
    assert snap["title"]==title
    assert snap.get("title_fit",{}).get("plate"),"Title must be fitted in the draft snapshot, not during encoding"
    fit = snap["title_fit"]["plate"]
    assert "".join(fit["lines"])==title and fit["size"]>=18
    assets = tmp_path/"assets"
    assets.mkdir()
    for index,slot in enumerate(snap.get("scene",{}).get("slots",[])):
        photo = assets/slot["portrait"]
        Image.new("RGB",(32,32),(20+index*20,50,80)).save(photo)
        slot["portrait"] = file_hash(photo)+".png"
        photo.rename(assets/slot["portrait"])
    for scale in (1,.5):
        width,height = ((1080,1920) if vertical else (1920,1080))
        width,height = round(width*scale),round(height*scale)
        if "scene" in snap:
            geometry = layout(snap["scene"],width,height)
            font,text = title_layout(snap,geometry)
            assert max(font.getlength(line) for line in text)<=geometry["title"][2]
            assert max(font.getbbox(line)[3]+round(i*font.size*1.22) for i,line in enumerate(text)) <= (
                geometry["title_bottom"]-geometry["title"][1])
            assert plate_image(snap,geometry,assets,None).size==(width,height)
        else:
            from rss2vid_local.media import plate
            directory = tmp_path/str(scale)
            directory.mkdir()
            plate(directory,snap,width,height,None)
            assert (directory/"plate.png").is_file()


def test_actual_historical_failed_reel_title_fits_preview_and_final():
    value = photo_job()
    clip = Clip(start_us=0,end_us=15_000_000,title=FAILED_REEL).model_dump()
    value["clips"] = [clip]
    snap = snapshot(value,clip["id"],False)
    assert snap["title"]==FAILED_REEL
    for width,height in ((1080,1920),(540,960)):
        geometry = layout(snap["scene"],width,height)
        font,text = title_layout(snap,geometry)
        assert " ".join(text)==FAILED_REEL
        assert max(font.getlength(line) for line in text)<=geometry["title"][2]
        assert max(font.getbbox(line)[3]+round(i*font.size*1.22) for i,line in enumerate(text)) <= (
            geometry["title_bottom"]-geometry["title"][1])


def test_camera_title_is_fitted_before_ass_overlay_is_written(tmp_path):
    from rss2vid_local.camera_branding import write_overlay
    value = photo_job()
    value["title"] = "W"*200
    value["camera"] = {"state":"ready","recording":{"id":"a"*32},"alignment":{
        "source_hash":"fixture","offset_us":0,"start_us":0,"end_us":16_000_000}}
    snap = snapshot(value,"camera",False)
    fit = snap.get("title_fit",{}).get("camera")
    assert fit and len(fit["lines"])<=3 and "".join(fit["lines"])==snap["title"]
    font = ImageFont.truetype(str(SANS),fit["size"])
    assert all(font.getlength(line)<=1920*.76 for line in fit["lines"])
    overlay = tmp_path/"camera.ass"
    write_overlay(overlay,snap,1920,1080)
    assert f"\\fs{fit['size']}" in overlay.read_text(encoding="utf-8")


def test_combining_marks_are_never_detached_from_their_base_letter():
    from rss2vid_local.title_fit import wrap_title
    font = ImageFont.truetype(str(SANS),38)
    title = "n\u0313"*100
    lines = wrap_title(title,font,300)
    assert "".join(lines)==title
    assert all(not unicodedata.combining(line[0]) for line in lines)


@pytest.mark.parametrize("preset",["studio_ring","margin_notes","classic"])
def test_titles_that_already_fit_do_not_change_render_snapshot_keys(preset):
    value = photo_job()
    value["visual"]["preset"] = preset
    assert "title_fit" not in snapshot(value,"episode",False)


@pytest.mark.integration
def test_fitted_camera_title_is_visible_in_a_native_libass_frame(tmp_path):
    import shutil
    from rss2vid_local.camera_branding import write_overlay
    from rss2vid_local.media import command
    value = photo_job()
    value["title"] = "W"*200
    value["camera"] = {"state":"ready","recording":{"id":"a"*32},"alignment":{
        "source_hash":"fixture","offset_us":0,"start_us":0,"end_us":16_000_000}}
    snap = snapshot(value,"camera",False)
    write_overlay(tmp_path/"title.ass",snap,960,540)
    fonts = tmp_path/"fonts"
    fonts.mkdir()
    shutil.copyfile(SANS,fonts/SANS.name)
    command(["ffmpeg","-v","error","-f","lavfi","-i","color=c=navy:s=960x540:r=1",
             "-vf","setpts=PTS+1/TB,ass=title.ass:fontsdir=fonts","-frames:v","1",
             "-threads","2","-update","1","title.png"],cwd=tmp_path,guard_path=tmp_path)
    with Image.open(tmp_path/"title.png") as image:
        header = image.convert("RGB").crop((60,118,800,230))
        assert sum(min(pixel)>200 for pixel in header.getdata())>50
