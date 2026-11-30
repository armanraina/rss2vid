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

import numpy as np
from PIL import Image, ImageDraw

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
    for index,color in enumerate(("#c7566d","#27679c","#d1a947")):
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
                 visual=Visual(preset="studio_ring",featured=[ids[0],ids[2],ids[1]]).model_dump(),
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
    exec(compile(subprocess.check_output(["git","show","8eeca97:rss2vid_local/visuals.py"]),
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
                for count in range(4):
                    fixture = copy.deepcopy(value)
                    fixture["visual"] = Visual(preset=preset,featured=[ids[0],ids[2],ids[3]][:count]).model_dump()
                    fixture["title"] = ("Housing affordability and the future of Canadian cities: a conversation with "
                                        "Dr. Thomas Davidoff about supply, demand and the policies that shape where we live")
                    fixture["clips"][0]["title"] = fixture["title"][:120].rsplit(" ",1)[0]
                    snap = snapshot(fixture,output_id,True,0,1_000_000)
                    # Encode a one-second verification window at either delivery or preview scale.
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
                    matrix.append({"preset":preset,"vertical":vertical,"preview":sample,"people":count,
                                   "width":width,"height":height,"duration_us":info["duration_us"]})
    assert file_hash(source) == source_hash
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
              "short_windows":"Delivery-scale encodes are 1s fixture windows, not full episodes."}
    (root/"report.json").write_text(json.dumps(report,indent=2),encoding="utf-8")
    print(json.dumps({"encoded_windows":len(matrix),"acoustic_conditions":acoustic,
                      "absent_host":"abstained","output":str(root)},indent=2))


if __name__ == "__main__":
    main()
