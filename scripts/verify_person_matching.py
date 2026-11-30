"""Synthetic layout encodes and hash-allowlisted public acoustic fixtures only.

Never opens production jobs or writes a source recording. Outputs are isolated
under .rss2vid/person-matching-check. No network, account or schedule is used.
"""
import copy
import json
from pathlib import Path
import subprocess
import sys
import types
import wave
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime

import numpy as np
from PIL import Image, ImageDraw
from PIL import ImageChops, ImageStat

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from rss2vid_local.media import capabilities, command, render, probe
from rss2vid_local.models import Clip, Cue, Speaker, Visual, file_hash
from rss2vid_local.pipeline import snapshot
from rss2vid_local.store import Store
from rss2vid_local import visuals, voice_matching as voices
from rss2vid_local.speakers import local_models
from scripts.verify_speaker_tuning import read_fixtures, condition


def main():
    root = ROOT/".rss2vid"/"person-matching-check"
    root.mkdir(exist_ok=True)
    store = Store(root/"fixture-studio")
    value = store.create({"feed":"https://example.org/synthetic/feed","guid":"person-fixture-v1",
                          "url":"https://example.org/synthetic.wav","title":"Synthetic layout fixture"})
    from rss2vid_local.catalog import remember,settings,set_offset
    catalog = []
    for index in range(45):
        catalog.append({"feed":value["episode"]["feed"],
                        "guid":"person-fixture-v1" if index == 44 else f"synthetic-history-{index}",
                        "url":"https://example.org/synthetic.wav" if index == 44 else f"https://example.org/{index}.wav",
                        "date":format_datetime(datetime(2026,10,15,tzinfo=timezone.utc)+timedelta(days=index)),
                        "episode_number":None})
    remember(store,value["episode"]["feed"],{"episodes":catalog})
    numbering = settings(store,value["episode"]["feed"])
    set_offset(store,value["episode"]["feed"],numbering["revision"],2)
    value = store.get(value["id"])
    directory = store.job_dir(value["id"])
    source = directory/"synthetic.wav"
    with wave.open(str(source),"wb") as audio:
        audio.setparams((1,2,48000,0,"NONE","not compressed"))
        audio.writeframes((np.sin(np.arange(16*48000)*2*np.pi*220/48000)*1600).astype("<i2").tobytes())
    source_hash = file_hash(source)
    ids = [c*32 for c in "abcd"]
    people = [c*32 for c in "123"]
    assets = directory/"assets"
    assets.mkdir(exist_ok=True)
    photos = []
    for index,color in enumerate(("#c7566d","#27679c","#d1a947","#8b5caf")):
        image = Image.new("RGB",(300,300),color)
        ImageDraw.Draw(image).text((40,140),f"SYNTHETIC PERSON {index+1}",fill="white")
        path = assets/f"fixture-{index}.png"
        image.save(path)
        name = file_hash(path)+".png"
        path.replace(assets/name)
        photos.append(name)
    groups = []
    for index,(person,name) in enumerate(((0,"Dr. Thomas Davidoff"),(0,"Dr. Thomas Davidoff"),
                                        (1,"Arman"),(2,"Akhil"))):
        groups.append(Speaker(id=ids[index],label=f"Speaker {index+1}",name=name,confirmed=True,
                              person_id=people[person],portrait=photos[person],portrait_confirmed=True).model_dump())
    value.update(source=source.name,source_hash=source_hash,duration_us=16_000_000,
                 title="Housing affordability and the future of Canadian cities with Dr. Thomas Davidoff",
                 tool_signature=json.dumps(capabilities(),sort_keys=True),speakers=groups,
                 speaker_turns=[{"id":str(i+1)*32,"speaker_id":identity,"start_us":a,"end_us":b}
                                for i,(identity,a,b) in enumerate(((ids[0],0,600_000),
                                    (ids[1],300_000,900_000),(ids[2],900_000,1_300_000),
                                    (ids[3],1_300_000,2_000_000)))],
                 cues=[Cue(start_us=0,end_us=2_000_000,text="Synthetic fixture. No podcast recording.").model_dump()],
                 visual=Visual(preset="studio_ring",featured=[ids[0],ids[2],""]).model_dump(),
                 clips=[Clip(id="e"*32,start_us=0,end_us=15_000_000,title="Synthetic vertical fixture").model_dump()])
    store.save_pipeline(value)
    from unittest.mock import patch
    from rss2vid_local.profiles import confirm_rights
    from rss2vid_local.workflow import prepare_episode
    confirm_rights(store,value["episode"]["feed"])
    value["episode"]["artwork"] = "https://example.org/channel-icon.png"
    value["brand"]["logo"] = ""
    value["icon_mode"] = "auto"
    store.save_pipeline(value)
    def icon_download(url,target,*args,**kwargs):
        assert url == "https://example.org/channel-icon.png"
        image = Image.new("RGB",(80,80),"#47a874")
        ImageDraw.Draw(image).text((12,30),"RSS",fill="white")
        image.save(target,format="PNG")
    with patch("rss2vid_local.intake.stream_download",side_effect=icon_download):
        prepare_episode(store,value["id"],lambda *_:None)
    value = store.get(value["id"])
    assert value["brand"]["logo"] and value["icon_mode"] == "auto"
    logo = assets/value["brand"]["logo"]
    old = types.ModuleType("rss2vid_local._before_visuals")
    old.__file__ = str(ROOT/"rss2vid_local"/"visuals.py")
    exec(compile(subprocess.check_output(["git","show","2af5ae6:rss2vid_local/visuals.py"]),
                 old.__file__,"exec"),old.__dict__)
    before = snapshot(value,"episode",True)
    before["scene"] = old.scene(value,0,2_000_000)
    old.plate_image(before,old.layout(before["scene"],1920,1080),assets,logo,400_000).save(root/"before.png")
    after = snapshot(value,"episode",True)
    assert [slot["name"] for slot in after["scene"]["slots"]] == ["Dr. Thomas Davidoff","Arman","Akhil"]
    visuals.plate_image(after,visuals.layout(after["scene"],1920,1080),assets,logo,400_000).save(root/"after.png")
    matrix = []
    for preset in ("studio_ring","margin_notes"):
        for vertical in (False,True):
            output_id = value["clips"][0]["id"] if vertical else "episode"
            for sample in (True,False):
                for count in range(5):
                    fixture = copy.deepcopy(value)
                    if not count:
                        fixture["episode"].pop("episode_number",None)
                        fixture["episode"].pop("publication_date",None)
                    background,accent = (("#f4edd8","#b14022") if preset == "margin_notes" else
                                         ("#101d27","#83e6c2"))
                    fixture["visual"] = Visual(preset=preset,background=background,accent=accent,
                                               featured=[ids[0],ids[2],""]).model_dump()
                    for group in fixture["speakers"]:
                        if group["person_id"] not in people[:count]:
                            group.update(portrait="",portrait_confirmed=False)
                    if count == 4:
                        fixture["speakers"].append(Speaker(id="f"*32,label="Speaker 5",name="Fourth person",
                            confirmed=True,person_id="4"*32,portrait=photos[3],portrait_confirmed=True).model_dump())
                    fixture["title"] = ("Housing affordability and the future of Canadian cities: a conversation with "
                                        "Dr. Thomas Davidoff about supply, demand and the policies that shape where we live")
                    fixture["clips"][0]["title"] = fixture["title"][:120].rsplit(" ",1)[0]
                    snap = snapshot(fixture,output_id,True,0,2_000_000)
                    if count == 3 and not sample:
                        snap = snapshot(fixture,output_id,False)
                    # Encode a short verification window at either delivery or preview scale.
                    snap["sample"] = sample
                    artifact = render(store,fixture,snap,lambda *_:None)
                    output = directory/artifact["directory"]
                    info = probe(output/"video.mp4")
                    frame = root/f"{preset}-{'vertical' if vertical else 'landscape'}-{'preview' if sample else 'delivery'}-{count}.png"
                    command(["ffmpeg","-v","error","-y","-ss","0.4","-i",str(output/"video.mp4"),
                             "-frames:v","1",str(frame)])
                    width,height = ((540,960) if sample else (1080,1920)) if vertical else (
                        (960,540) if sample else (1920,1080))
                    assert Image.open(frame).size == (width,height)
                    geometry = visuals.layout(snap["scene"],width,height)
                    assert len(geometry["boxes"]) == count
                    if not vertical:
                        expected = visuals.plate_image(snap,geometry,assets,logo,400_000)
                        region = (round(width*.44),0,round(width*.94),round(height*.13))
                        difference = ImageChops.difference(Image.open(frame).convert("RGB").crop(region),
                                                          expected.crop(region))
                        assert max(ImageStat.Stat(difference).mean) < 4
                        assert snap["episode_number"] == (47 if count else None)
                        assert snap["episode_header"] == ("Episode 47 \u00b7 Nov 28, 2026" if count else
                                                         "Episode number unavailable \u00b7 Date unavailable")
                    if count >= 3:
                        lit = frame.with_stem(frame.stem+"-third-active")
                        command(["ffmpeg","-v","error","-y","-ss","1.5","-i",str(output/"video.mp4"),
                                 "-frames:v","1",str(lit)])
                        silent_image,lit_image = Image.open(frame).convert("RGB"),Image.open(lit).convert("RGB")
                        x,y,size = geometry["boxes"][2]
                        for image in (silent_image,lit_image):
                            pixel = image.getpixel((x+size//2,y+size//2))
                            assert sum(abs(a-b) for a,b in zip(pixel,(209,169,71))) < 35
                            if count == 4:
                                fx,fy,fs = geometry["boxes"][3]
                                fourth = image.getpixel((fx+fs//2,fy+fs//2))
                                assert sum(abs(a-b) for a,b in zip(fourth,(139,92,175))) < 35
                        assert next(part["active"] for part in snap["scene"]["activity"]
                                    if part["start_us"] <= 1_500_000 < part["end_us"]) == [2]
                        # The encoded border changes while the same third portrait remains visible.
                        region = (x-8,y-8,x+size+8,y+size+8)
                        assert sum(ImageStat.Stat(ImageChops.difference(
                            silent_image.crop(region),lit_image.crop(region))).mean) > 2
                    matrix.append({"preset":preset,"vertical":vertical,"preview":sample,"people":count,
                                   "width":width,"height":height,"duration_us":info["duration_us"],
                                   "episode_number":snap.get("episode_number"),
                                   "episode_header":snap.get("episode_header"),
                                   "video":str(output/"video.mp4"),"frame":str(frame),"key":artifact["key"]})
    for sample in (True,False):
        fixture = copy.deepcopy(value)
        fixture["visual"] = Visual(preset="classic").model_dump()
        snap = snapshot(fixture,"episode",sample,0)
        artifact = render(store,fixture,snap,lambda *_:None)
        output = directory/artifact["directory"]
        frame = root/f"classic-landscape-{'preview' if sample else 'delivery'}.png"
        command(["ffmpeg","-v","error","-y","-ss","0.4","-i",str(output/"video.mp4"),
                 "-frames:v","1",str(frame)])
        image = Image.open(frame).convert("RGB")
        width,height = image.size
        region = (round(width*.44),0,round(width*.94),round(height*.13))
        from rss2vid_local.media import plate as classic_plate
        reference = root/"classic-header-reference"
        reference.mkdir(exist_ok=True)
        classic_plate(reference,snap,width,height,logo)
        expected = Image.open(reference/"plate.png").convert("RGB").crop(region)
        assert max(ImageStat.Stat(ImageChops.difference(image.crop(region),expected)).mean) < 4
        assert max(ImageStat.Stat(expected).stddev) > 10
        assert snap["episode_header"] == "Episode 47 \u00b7 Nov 28, 2026"
        matrix.append({"preset":"classic","preview":sample,"vertical":False,"people":0,
                       "episode_header":snap["episode_header"],"video":str(output/"video.mp4"),
                       "frame":str(frame),"key":artifact["key"]})
    assert file_hash(source) == source_hash
    if "--visuals-only" in sys.argv:
        report = {"encoded_windows":matrix,"source_unchanged":True,
                  "short_windows":"Three-person finals cover the full 16s synthetic episode/15s clip; other encodes are 2s windows."}
        (root/"photo-inclusion-report.json").write_text(json.dumps(report,indent=2),encoding="utf-8")
        print(json.dumps({"encoded_windows":len(matrix),"output":str(root)},indent=2))
        return
    import sherpa_onnx
    recordings = read_fixtures(ROOT/".rss2vid"/"diarization-research")
    model,_ = local_models(ROOT/".rss2vid")
    extractor = sherpa_onnx.SpeakerEmbeddingExtractor(sherpa_onnx.SpeakerEmbeddingExtractorConfig(
        model=str(model/"embedding.onnx"),num_threads=2))
    def evidence(samples,tag):
        test = store.create({"feed":"https://example.org/public-voice-fixtures/feed","guid":tag,
                             "url":"https://example.org/allowlisted.wav","title":"Authorized public voice fixture"})
        path = store.job_dir(test["id"])/"allowlisted.wav"
        with wave.open(str(path),"wb") as audio:
            audio.setparams((1,2,16000,0,"NONE","not compressed"))
            audio.writeframes((np.clip(samples,-1,.999969)*32768).astype("<i2").tobytes())
        group_id = ("a" if tag.startswith("reference") else "f")*32
        test.update(source=path.name,source_hash=file_hash(path),duration_us=round(len(samples)/16000*1e6),
                    speaker_turns=[{"speaker_id":group_id,"start_us":0,"end_us":round(len(samples)/16000*1e6)}])
        try:
            return voices.extract_evidence(store,test,group_id,extractor)
        finally:
            path.unlink()
    references = [{**evidence(recordings[name],"reference-"+person),"person_id":person}
                  for name,person in (("speaker1-a.wav","fixture-host"),("speaker2-a.wav","fixture-guest"))]
    acoustic = []
    for effect in ("clean","telephone","quiet-telephone","noise-15db","room"):
        query = evidence(condition(recordings["speaker1-b.wav"],effect,20261130),"query-"+effect)
        match = voices.best_match(query,references)
        assert not match or match["person_id"] == "fixture-host"
        acoustic.append({"condition":effect,"match":match})
    assert acoustic[0]["match"],acoustic
    assert voices.best_match(evidence(recordings["speaker2-a.wav"],"absent-host"),references[:1]) is None
    report = {"encoded_windows":matrix,"acoustic_conditions":acoustic,"absent_host":"abstained",
              "boundaries":"Two public voices only; no real show calibration or automatic identity.",
              "source_unchanged":True,"rss_icon_selected_without_manual_action":True,
              "short_windows":"Delivery-scale encodes are 2s fixture windows, not full episodes."}
    (root/"report.json").write_text(json.dumps(report,indent=2),encoding="utf-8")
    print(json.dumps({"encoded_windows":len(matrix),"acoustic_conditions":acoustic,
                      "absent_host":"abstained","output":str(root)},indent=2))


if __name__ == "__main__":
    main()
