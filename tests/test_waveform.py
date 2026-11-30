import copy
import io
import json
import math
import struct
import subprocess
import wave

import pytest
from PIL import Image

from rss2vid_local.media import capabilities, render
from rss2vid_local.models import Visual, file_hash
from rss2vid_local.pipeline import snapshot
from rss2vid_local.store import Store
from rss2vid_local.visuals import layout

pytestmark=pytest.mark.integration


def frame(video,at):
    import numpy as np
    result=subprocess.run(["ffmpeg","-v","error","-ss",str(at),"-i",str(video),
                           "-frames:v","1","-f","image2pipe","-vcodec","png","pipe:1"],
                          capture_output=True,check=True)
    return np.array(Image.open(io.BytesIO(result.stdout)).convert("RGB"))


def test_enabled_speech_waveform_has_distinct_peaks_quiet_silence_and_unchanged_audio(tmp_path):
    import numpy as np
    store=Store(tmp_path)
    job=store.create({"feed":"fixture","url":"fixture","title":"Waveform fixture"})
    directory=store.job_dir(job["id"]);source=directory/"wave.wav"
    with wave.open(str(source),"wb") as audio:
        audio.setnchannels(1);audio.setsampwidth(2);audio.setframerate(16000)
        audio.writeframes(b"".join(struct.pack("<h",round(32767*(0 if i<8000 else .12 if i<24000 else .95)*
                                      math.sin(2*math.pi*240*i/16000))) for i in range(32000)))
    job.update(source=source.name,source_hash=file_hash(source),duration_us=2_000_000,
               tool_signature=json.dumps(capabilities(),sort_keys=True),visual=Visual(preset="studio_ring").model_dump())
    store.save_pipeline(job)
    snap=snapshot(job,"episode",True,0,2_000_000)
    enabled=render(store,job,snap,lambda *_:None)
    video=directory/enabled["directory"]/"video.mp4"
    geometry=layout(snap["scene"],960,540)
    x,y,width,height=geometry["wave"]
    def excursion(at):
        pixels=frame(video,at)[y:y+height,x:x+width]
        rows=np.where(((pixels[:,:,1]>155)&(pixels[:,:,0]>60)&(pixels[:,:,0]<165)).any(axis=1))[0]
        return 0 if not len(rows) else int(rows[-1]-rows[0]+1)
    assert excursion(.2)<=2
    assert excursion(1)>=height*.25, "Ordinary speech should have visible peaks, not a subdued flat trace"
    assert excursion(1.8)<=height
    disabled=copy.deepcopy(job);disabled["visual"]["waveform"]=False
    off=render(store,disabled,snapshot(disabled,"episode",True,0,2_000_000),lambda *_:None)
    def audio_bytes(path):
        return subprocess.run(["ffmpeg","-v","error","-i",str(path),"-map","0:a:0",
                               "-c","copy","-f","adts","pipe:1"],capture_output=True,check=True).stdout
    assert audio_bytes(video)==audio_bytes(directory/off["directory"]/"video.mp4")
