"""Encoded photo-only layouts and identical-passage waveform evidence, synthetic media only."""
import copy
import io
import json
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

import numpy as np
from PIL import Image, ImageColor

from scripts.verify_visuals import prepare, A, B, G, PALETTES
from rss2vid_local.media import executable, render
from rss2vid_local.pipeline import snapshot
from rss2vid_local.store import Store
from rss2vid_local.visuals import layout, plate_image

ROOT=Path(".rss2vid")/"speaker-followup-check"


def png(video,at):
    return subprocess.run([executable("ffmpeg"),"-v","error","-ss",str(at),"-i",str(video),
        "-frames:v","1","-f","image2pipe","-vcodec","png","pipe:1"],capture_output=True,check=True).stdout


def audio(video):
    return subprocess.run([executable("ffmpeg"),"-v","error","-i",str(video),"-map","0:a:0",
        "-c","copy","-f","adts","pipe:1"],capture_output=True,check=True).stdout


def peaks(video,geometry,accent):
    x,y,width,height=geometry["wave"]
    result=[]
    for at in (.1,.3,.5,.7,.9,1.1,1.3,1.5,1.7,1.9):
        pixels=np.array(Image.open(io.BytesIO(png(video,at))).convert("RGB"))[y:y+height,x:x+width]
        # Both prescribed accents are saturated relative to their preset's flat background.
        mask=np.max(np.abs(pixels.astype(float)-np.array(accent[:3])),axis=2)<40
        rows=np.where(mask.any(axis=1))[0]
        result.append(0 if not len(rows) else int(rows[-1]-rows[0]+1))
    return result


def previous_render(store,value):
    with tempfile.TemporaryDirectory(prefix="speaker-wave-baseline-",dir=ROOT) as temporary:
        baseline=Path(temporary).resolve();archive=baseline/"code.zip"
        subprocess.run(["git","archive","--format=zip","--output",str(archive),"661f71a",
                        "rss2vid_local"],check=True)
        with zipfile.ZipFile(archive) as zipped:
            zipped.extractall(baseline)
        script=("import json,sys;from pathlib import Path;from rss2vid_local.store import Store;"
                "from rss2vid_local.pipeline import snapshot;from rss2vid_local.media import render;"
                "s=Store(Path(sys.argv[1]));j=s.get(sys.argv[2]);"
                "a=render(s,j,snapshot(j,j['clips'][0]['id'],True,1000000,2000000),lambda *_:None);"
                "print(json.dumps(a))")
        result=subprocess.run([sys.executable,"-c",script,str(store.root.resolve()),value["id"]],
            cwd=baseline,check=True,capture_output=True,text=True)
        return json.loads(result.stdout)


def main():
    store=Store(ROOT/"media");value=prepare(store)
    directory=store.job_dir(value["id"])
    destination=ROOT/"deliverables";destination.mkdir(parents=True,exist_ok=True)
    originals=copy.deepcopy(value["speakers"])
    evidence={"synthetic_fixture":True,"encoded":[],"waveform":[]}
    for preset,(background,accent) in PALETTES.items():
        for count in (0,1,2,3):
            groups=copy.deepcopy(originals)
            for index,group in enumerate(groups):
                group["portrait_confirmed"]=index>=3-count
            value=store.edit(value["id"],value["revision"],{"speakers":groups,
                "visual":{**value["visual"],"preset":preset,"background":background,
                          "accent":accent,"featured":[A,B,G]}})
            for output in ("episode",value["clips"][0]["id"]):
                snap=snapshot(value,output,True,11_000_000,3_000_000)
                assert len(snap["scene"]["slots"])==count
                assert all(not event["guests"] for event in snap["scene"]["activity"])
                artifact=render(store,value,snap,lambda *_:None)
                video=directory/artifact["directory"]/"video.mp4"
                vertical=output!="episode";width,height=(540,960) if vertical else (960,540)
                geometry=layout(snap["scene"],width,height)
                preview=plate_image(snap,geometry,directory/"assets",None,at_us=500_000)
                encoded=Image.open(io.BytesIO(png(video,.5))).convert("RGB")
                assert encoded.size==(width,height)
                for x,y,size in geometry["boxes"]:
                    region=(x+size//4,y+size//4,x+size*3//4,y+size*3//4)
                    delta=np.abs(np.array(encoded.crop(region)).astype(float)-
                                 np.array(preview.convert("RGB").crop(region)).astype(float)).mean()
                    assert delta<12, f"Photo/lighting preview and encoded frame differ: {delta}"
                stem=f"{preset}-{count}-photos-{'vertical' if vertical else 'landscape'}"
                shutil.copyfile(video,destination/(stem+".mp4"))
                (destination/(stem+".png")).write_bytes(png(video,.5))
                evidence["encoded"].append({"preset":preset,"photos":count,"vertical":vertical,
                    "snapshot":snap,"preview_photo_regions_match":True})
                final_snap=snapshot(value,output,False)
                final=render(store,value,final_snap,lambda *_:None)
                final_video=directory/final["directory"]/"video.mp4"
                fw,fh=(1080,1920) if vertical else (1920,1080)
                full_geometry=layout(final_snap["scene"],fw,fh)
                full_preview=plate_image(final_snap,full_geometry,directory/"assets",None,at_us=11_500_000)
                full_frame=Image.open(io.BytesIO(png(final_video,11.5))).convert("RGB")
                assert full_frame.size==(fw,fh)
                for x,y,size in full_geometry["boxes"]:
                    region=(x+size//4,y+size//4,x+size*3//4,y+size*3//4)
                    assert np.abs(np.array(full_frame.crop(region)).astype(float)-
                                  np.array(full_preview.convert("RGB").crop(region)).astype(float)).mean()<12
                evidence["encoded"].append({"preset":preset,"photos":count,"final":True,
                    "vertical":vertical,"key":final["key"],"preview_photo_regions_match":True})
        # Compare the same two seconds of synthetic speech against the frozen previous renderer.
        output=value["clips"][0]["id"];snap=snapshot(value,output,True,1_000_000,2_000_000)
        after=render(store,value,snap,lambda *_:None)
        after_video=directory/after["directory"]/"video.mp4"
        before=previous_render(store,value);before_video=directory/before["directory"]/"video.mp4"
        geometry=layout(snap["scene"],540,960)
        accent=ImageColor.getrgb(snap["scene"]["settings"]["accent"])
        old_peaks,new_peaks=peaks(before_video,geometry,accent),peaks(after_video,geometry,accent)
        assert sum(new_peaks)>sum(old_peaks)*1.25
        assert audio(before_video)==audio(after_video), "Visualization must not change encoded audio"
        for label,video in (("before",before_video),("after",after_video)):
            stem=f"{preset}-waveform-{label}"
            shutil.copyfile(video,destination/(stem+".mp4"))
            (destination/(stem+".png")).write_bytes(png(video,.5))
        evidence["waveform"].append({"preset":preset,"before_excursions_px":old_peaks,
            "after_excursions_px":new_peaks,"aac_bitstream_identical":True})
    (ROOT/"verification.json").write_text(json.dumps(evidence,indent=2),encoding="utf-8")
    print(json.dumps({"encoded_cases":len(evidence["encoded"]),"waveform":evidence["waveform"]}))


if __name__=="__main__":
    main()
