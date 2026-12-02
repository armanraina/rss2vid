from PIL import Image

from rss2vid_local.pipeline import snapshot
from rss2vid_local.production import read_settings, save_settings
from rss2vid_local.store import Store


def test_camera_style_inherits_without_changing_saved_waveform_choices(tmp_path):
    store = Store(tmp_path)
    job = store.create({"feed": "brand-feed", "url": "audio", "title": "Conversation"})
    assert read_settings(store, "show", "brand-feed")["values"]["camera_logo"] is True
    save_settings(store, "show", "brand-feed", 0, {"camera_logo": False, "camera_titles": False})
    assert store.get(job["id"])["camera_style"]["camera_logo"] is False
    save_settings(store, "episode", "brand-feed", job["revision"], {"camera_logo": True}, job["id"])
    current = store.get(job["id"])
    assert current["camera_style"]["camera_logo"] is True
    assert current["camera_style"]["camera_titles"] is False
    save_settings(store, "episode", "brand-feed", current["revision"], {"camera_logo": None}, job["id"])
    assert store.get(job["id"])["camera_style"]["camera_logo"] is False


def test_camera_brand_snapshot_has_confirmed_main_names_and_original_clock(tmp_path):
    store = Store(tmp_path)
    job = store.create({"feed": "brand-feed", "url": "audio", "title": "Conversation"})
    job.update(source_hash="a" * 64, duration_us=20_000_000,
               speakers=[{"id": "1" * 32, "name": "Confirmed person", "confirmed": True},
                         {"id": "2" * 32, "name": "Uncertain person", "confirmed": False},
                         {"id": "3" * 32, "name": "Played clip", "confirmed": True, "not_main": True}],
               speaker_turns=[{"speaker_id": str(i) * 32, "start_us": i * 1_000_000,
                               "end_us": (i + 1) * 1_000_000} for i in (1, 2, 3)],
               camera={"state": "ready", "recording": {"id": "4" * 32}, "alignment": {
                   "source_hash": "a" * 64, "start_us": 0, "end_us": 20_000_000,
                   "offset_us": 0, "spans": [{"start_us": 0, "end_us": 20_000_000}]}})
    waveform = snapshot(job, "episode", True, 0)
    value = snapshot(job, "camera", True, 0)
    assert "camera_style" not in waveform
    assert value["end_us"] - value["start_us"] == 10_000_000
    assert value["camera_style"]["names"] == [
        {"start_us": 1_000_000, "end_us": 4_500_000, "name": "Confirmed person","person_id":"1"*32}]
    assert value["camera_style"]["opening_us"] == 0


def test_camera_brand_plate_and_titles_are_safe_and_independently_configurable(tmp_path):
    from rss2vid_local.camera_branding import plate, write_overlay
    logo = tmp_path / "logo.png"
    Image.new("RGB", (100, 100), "red").save(logo)
    snap = {"start_us": 0, "end_us": 10_000_000, "title": "A real conversation",
            "brand": {"show": "A podcast"}, "episode_header": "Episode 6",
            "camera_style": {"camera_logo": True, "camera_names": True, "camera_titles": True,
                             "camera_frame": True, "accent": "#83e6c2", "background": "#101d27",
                             "opening_us": 0, "ending_us": 60_000_000,
                             "names": [{"start_us": 4_000_000, "end_us": 7_000_000, "name": r"A {name}"}]}}
    image = plate(snap, 960, 540, logo)
    assert image.getpixel((55, 45))[:3] == (255, 0, 0)
    target = tmp_path / "camera-overlay.ass"
    write_overlay(target, snap, 960, 540)
    text = target.read_text()
    assert "A real conversation" in text and r"A \{name\}" in text
    snap["camera_style"].update(camera_logo=False, camera_names=False, camera_titles=False, camera_frame=False)
    assert plate(snap, 960, 540, logo).getbbox() is None
    write_overlay(target, snap, 960, 540)
    assert "Dialogue:" not in target.read_text()


def test_names_introduce_people_once_and_return_only_after_a_real_quiet_gap():
    from rss2vid_local.camera_branding import content
    job={"brand":{"accent":"#83e6c2"},"duration_us":500_000_000,"cues":[],
         "speakers":[{"id":"voice","person_id":"person","name":"Confirmed person","confirmed":True}],
         "speaker_turns":[{"speaker_id":"voice","start_us":a*1_000_000,"end_us":b*1_000_000}
                          for a,b in [(0,2),(10,12),(180,182),(362,364)]]}
    sync={"start_us":0,"end_us":500_000_000}
    names=content(job,0,500_000_000,sync)["names"]
    assert [(n["start_us"],n["end_us"]) for n in names]==[(0,3_500_000),(362_000_000,365_500_000)]
    assert all(n["person_id"]=="person" for n in names)
    sample=content(job,179_000_000,190_000_000,sync)["names"]
    assert sample==[]  # Seeking must not turn a recent speaker into a new introduction.
    boundary=content(job,363_000_000,370_000_000,sync)["names"]
    assert [(n["start_us"],n["end_us"])for n in boundary]==[(0,2_500_000)]


def test_alias_groups_share_the_introduction_and_short_speech_does_not_consume_it():
    from rss2vid_local.camera_branding import content
    job={"brand":{"accent":"#83e6c2"},"duration_us":20_000_000,"cues":[],
         "speakers":[{"id":key,"person_id":"person","name":"One person","confirmed":True}
                     for key in ("first","alias")],
         "speaker_turns":[{"speaker_id":key,"start_us":a,"end_us":b} for key,a,b in
                          [("first",0,200_000),("alias",1_000_000,2_000_000),("first",4_000_000,6_000_000)]]}
    names=content(job,0,20_000_000,{"start_us":0,"end_us":20_000_000})["names"]
    assert [(n["start_us"],n["end_us"])for n in names]==[(1_000_000,4_500_000)]


def test_positioned_names_follow_safe_geometry_and_uncertain_samples_fall_back(tmp_path):
    import re
    from rss2vid_local.camera_branding import content,write_overlay
    job={"brand":{"accent":"#83e6c2"},"duration_us":20_000_000,"cues":[],
         "speakers":[{"id":"voice","person_id":"person","name":"One person","confirmed":True}],
         "speaker_turns":[{"speaker_id":"voice","start_us":0,"end_us":5_000_000}],
         "camera_style":{"camera_titles":False},
         "camera_positions":{"state":"ready","assignments":{"left":"person"},
            "frame":{"width":480,"height":360,"time_us":2_000_000},
            "verified_windows":[{"start_us":0,"end_us":6_000_000,"people":{}}],
            "tracks":[{"id":"left","rect":[.75,.2,.2,.3],"points":[
                {"time_us":i*100_000,"rect":[.75+i*.0001,.2,.2,.3],"trusted":True}for i in range(61)]}]}}
    sync={"start_us":0,"end_us":20_000_000}
    style=content(job,0,10_000_000,sync)
    assert style["names"][0]["position"]["points"][0]["time_us"]==0
    snap={"start_us":0,"end_us":10_000_000,"camera_style":style}
    output=tmp_path/"overlay.ass"
    write_overlay(output,snap,960,540)
    text=output.read_text(encoding="utf-8")
    moves=re.findall(r"\\move\((\d+),(\d+),(\d+),(\d+)\)",text)
    assert moves and all(480<int(x)<900 and 60<int(y)<400 for x,y,_,_ in moves)
    assert text.count(r"\fad(180,0)")==1 and text.count(r"\fad(0,180)")==1
    job["camera_positions"]["tracks"][0]["points"][20]["trusted"]=False
    shortened=content(job,0,10_000_000,sync)["names"][0]
    assert shortened["position"] and shortened["end_us"]==1_900_000
    assert content(job,2_000_000,4_000_000,sync)["names"]==[]
    job["camera_positions"]["tracks"][0]["points"][20]["trusted"]=True
    job["camera_positions"]["verified_windows"]=[]
    assert "position" not in content(job,0,10_000_000,sync)["names"][0]


def test_second_manual_introduction_needs_short_unbroken_geometric_lineage():
    from rss2vid_local.camera_name_positions import positioned
    item={"person_id":"person","start_us":20_000_000,"end_us":23_500_000}
    state={"state":"ready","origin":"manual","assignments":{"right":"person"},
           "frame":{"width":640,"height":360,"time_us":2_000_000},
           "verified_windows":[{"start_us":19_000_000,"end_us":25_000_000,
                                "anchored_tracks":["right"]}],
           "tracks":[{"id":"right","points":[{"time_us":i*100_000,
                       "rect":[.7,.3,.1,.2],"trusted":True} for i in range(190,251)]}]}
    job={"camera_positions":state}
    assert positioned(job,item,19_000_000,25_000_000)
    state["origin"]="automatic"
    assert positioned(job,item,19_000_000,25_000_000) is None
    state["origin"]="manual"
    state["frame"]["time_us"]=-20_000_000
    assert positioned(job,item,19_000_000,25_000_000) is None
    state["frame"]["time_us"]=2_000_000
    state["tracks"][0]["points"][20]["trusted"]=False
    assert positioned(job,item,19_000_000,25_000_000) is None
