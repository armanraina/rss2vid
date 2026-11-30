"""Inspect previously encoded synthetic full-resolution fixtures, without user media."""
import io
import json
from pathlib import Path

import numpy as np
from PIL import Image

from rss2vid_local.media import probe, validate_rendered_streams
from rss2vid_local.models import contrast
from rss2vid_local.store import Store
from rss2vid_local.visuals import layout
from scripts.verify_speaker_followup import png

ROOT=Path(".rss2vid")/"speaker-followup-check"


def main():
    evidence=json.loads((ROOT/"verification.json").read_text(encoding="utf-8"))
    assert evidence["synthetic_fixture"],"This verifier is for synthetic fixtures only."
    store=Store(ROOT/"media")
    artifacts={artifact["key"]:store.artifact(artifact["id"])
               for job in store.list() for artifact in store.artifacts(job["id"])}
    rows=[]
    for item in evidence["encoded"]:
        if not item.get("final") or item["photos"]!=3:
            continue
        artifact=artifacts[item["key"]];snap=artifact["snapshot"]
        directory=store.job_dir(snap["job_id"])/artifact["directory"];video=directory/"video.mp4"
        width,height=(1080,1920) if item["vertical"] else (1920,1080)
        duration=(snap["end_us"]-snap["start_us"])/1e6
        info=probe(video);validate_rendered_streams(info,width,height,duration)
        geometry=layout(snap["scene"],width,height)
        assert geometry["caption_size"]>=40
        assert contrast(geometry["foreground"],snap["scene"]["settings"]["background"])>=4.5
        caption=" ".join((directory/"captions.srt").read_text(encoding="utf-8").split())
        for cue in snap["cues"]:
            assert " ".join(cue["text"].split()) in caption
        image=Image.open(io.BytesIO(png(video,11.5)))
        assert image.size==(width,height)
        x,y,w,h=geometry["wave"]
        first=np.array(Image.open(io.BytesIO(png(video,1.3))).convert("RGB"))[y:y+h,x:x+w]
        second=np.array(Image.open(io.BytesIO(png(video,1.7))).convert("RGB"))[y:y+h,x:x+w]
        motion=int(np.any(first!=second,axis=2).sum())
        assert motion>10,"Enabled waveform did not animate during speech"
        source=store.get(snap["job_id"]);source_path=store.job_dir(source["id"])/source["source"]
        def samples(path):
            args=["ffmpeg","-v","error","-i",str(path),"-map","0:a:0","-ac","1","-ar","48000",
                  "-t","3","-f","f32le","pipe:1"]
            import subprocess
            from rss2vid_local.media import executable
            args[0]=executable(args[0])
            return np.frombuffer(subprocess.run(args,capture_output=True,check=True).stdout,dtype="<f4")
        original,encoded=samples(source_path),samples(video)
        length=min(len(original),len(encoded))
        correlation=float(np.corrcoef(original[:length],encoded[:length])[0,1])
        assert correlation>.97,"Encoded audio lost zero-offset agreement with original timing"
        still=ROOT/f"quality-{item['preset']}-{'vertical' if item['vertical'] else 'landscape'}.png"
        still.write_bytes(png(video,11.5))
        streams={stream["codec_type"]:stream for stream in info["streams"]}
        drift=abs(float(streams["video"]["duration"])-float(streams["audio"]["duration"]))
        rows.append({"preset":item["preset"],"width":width,"height":height,"fps":"30/1",
                     "audio_hz":48000,"av_duration_drift_ms":drift*1000,
                     "zero_offset_audio_correlation":correlation,"caption_font_px":geometry["caption_size"],
                     "waveform_changed_pixels":motion,"caption_words_preserved":True,
                     "video":str(video.relative_to(Path.cwd()))})
    assert len(rows)==4
    destination=ROOT/"media-quality.json"
    destination.write_text(json.dumps({"synthetic_fixture":True,"renders":rows},indent=2),encoding="utf-8")
    print(destination);print(json.dumps(rows))


if __name__=="__main__":main()
