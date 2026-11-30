"""Synthetic cover fixture and encoded shared-accent verification."""
import io
import json
import copy
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageColor

from scripts.verify_visuals import prepare
from scripts.verify_speaker_followup import png
from rss2vid_local.cover import save_cover
from rss2vid_local.media import render
from rss2vid_local.pipeline import snapshot
from rss2vid_local.store import Store
from rss2vid_local.visuals import layout

ROOT=Path(".rss2vid")/"cover-check"


def prepare_fixture():
    store=Store(ROOT);job=prepare(store)
    job["title"]="Cover color fixture"
    job["episode"]["artwork"]="https://example.org/cover.png"
    store.save_pipeline(job)
    image=Image.new("RGB",(120,120),"#162d59")
    draw=ImageDraw.Draw(image)
    draw.rectangle((60,0,119,79),fill="#f4b942")
    draw.rectangle((60,80,119,119),fill="#fff8e9")
    buffer=io.BytesIO();image.save(buffer,format="PNG")
    save_cover(store.job_dir(job["id"]),buffer.getvalue())
    evidence={"synthetic_fixture":True,"job_id":job["id"],"title":job["title"],
              "original_accent":job["visual"]["accent"],"expected_accent":"#f4b942"}
    (ROOT/"cover-verification.json").write_text(json.dumps(evidence,indent=2),encoding="utf-8")
    return evidence


def verify_encoded():
    evidence=json.loads((ROOT/"cover-verification.json").read_text(encoding="utf-8"))
    assert evidence["synthetic_fixture"]
    store=Store(ROOT);job=store.get(evidence["job_id"])
    assert job["visual"]["accent"]==evidence["expected_accent"]
    assert job["visual"]["background"]=="#101d27"
    snap=snapshot(job,"episode",True,1_000_000,2_000_000)
    artifact=render(store,job,snap,lambda *_:None)
    video=store.job_dir(job["id"])/artifact["directory"]/"video.mp4"
    data=png(video,.3);image=np.array(Image.open(io.BytesIO(data)).convert("RGB"))
    geometry=layout(snap["scene"],960,540);x,y,width,height=geometry["wave"]
    region=image[y:y+height,x:x+width].astype(float)
    expected=np.array(ImageColor.getrgb(evidence["expected_accent"]))
    # Thin waveform pixels are chroma-averaged by the required YUV420 encoding.
    count=int((np.max(np.abs(region-expected),axis=2)<55).sum())
    assert count>10,"Selected cover accent did not reach encoded waveform pixels"
    original_job=copy.deepcopy(job);original_job["visual"]["accent"]=evidence["original_accent"]
    baseline=render(store,original_job,snapshot(original_job,"episode",True,1_000_000,2_000_000),lambda *_:None)
    baseline_video=store.job_dir(job["id"])/baseline["directory"]/"video.mp4"
    previous=np.array(Image.open(io.BytesIO(png(baseline_video,.3))).convert("RGB"))[y:y+height,x:x+width].astype(float)
    previous_count=int((np.max(np.abs(previous-expected),axis=2)<55).sum())
    assert count>previous_count,"Cover selection did not change the encoded accent"
    (ROOT/"cover-accent-encoded.png").write_bytes(data)
    evidence.update(encoded_accent_pixels=count,previous_accent_pixels=previous_count,
                    encoded_video=str(video.relative_to(ROOT.resolve())))
    (ROOT/"cover-verification.json").write_text(json.dumps(evidence,indent=2),encoding="utf-8")
    print(json.dumps(evidence))


if __name__=="__main__":
    import sys
    print(json.dumps(prepare_fixture())) if "--prepare" in sys.argv else verify_encoded()
