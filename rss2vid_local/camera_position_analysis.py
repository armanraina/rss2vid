"""Short, local geometry/speaking samples; never decode an episode for identity analysis."""
import json
import math
import tempfile
from pathlib import Path

import numpy as np
from PIL import Image

from .camera_branding import content, speech_intervals
from .camera_positions import context_key, people, publish
from .models import digest


def voice_key(job):
    sync=job["camera"]["alignment"]
    return digest(speech_intervals(job,sync["start_us"],sync["end_us"]))


def sample_windows(job):
    sync=job["camera"]["alignment"]
    spans=sync.get("spans") or [sync]
    intervals=speech_intervals(job,sync["start_us"],sync["end_us"])

    def window(at,length):
        span=next((s for s in spans if s["start_us"]<=at<s["end_us"]),None)
        if not span:
            return None
        start=max(span["start_us"],min(at-1_000_000,span["end_us"]-length))
        end=min(span["end_us"],start+length)
        return (start,end) if end-start>=1_000_000 else None

    selected=[]
    for person in people(job):
        turns=[turn for turn in intervals if turn["person_id"]==person]
        ranked=turns[:1]+sorted(turns,key=lambda turn:turn["start_us"]-turn["end_us"])[:3]
        for turn in ranked:
            item=window(turn["start_us"],5_000_000)
            if item and item not in selected and len(selected)<12:
                selected.append(item)
    if not selected:
        item=window(sync["start_us"],5_000_000)
        if item:
            selected.append(item)
    labels=[]
    initial=[]
    seen=set()
    for name in content(job,sync["start_us"],sync["end_us"],sync)["names"]:
        item=window(name["start_us"]+sync["start_us"],6_000_000)
        if item and item not in labels and len(labels)<24:
            labels.append(item)
            if name["person_id"] not in seen:
                initial.append(item)
                seen.add(name["person_id"])
    combined=[]
    frames=0
    for item in [*initial,*selected,*labels]:
        if any(a<=item[0] and item[1]<=b for a,b in combined):
            continue
        count=math.ceil((item[1]-item[0])/100_000)
        if frames+count<=600 and len(combined)<12:
            combined.append(item)
            frames+=count
    # Geometry and mouth-motion share the same one-minute total budget.
    return {"identity":sorted(combined),"labels":sorted(combined)}


def analyze(store,job,inputs,progress):
    import cv2
    from .camera import resolve_file, stamp
    from .camera_position_detection import associate,detect,follow,mouth_motion
    from .camera_speaking_motion import association
    from .media import camera_fit,command
    from .models import identifier
    from .store import Conflict
    key=context_key(job)
    if not key or key!=inputs["source_key"]:
        raise Conflict("Camera source or sync changed before finding positions.")
    path,_=resolve_file(store,job["id"],job["camera"]["recording"]["id"])
    initial_stat=stamp(path)
    sync=job["camera"]["alignment"]
    rate=1+sync.get("rate_ppm",0)/1e6
    windows=sample_windows(job)
    all_windows=sorted(set(windows["identity"]+windows["labels"]))
    if not all_windows:
        raise ValueError("There is no verified camera range long enough to find positions.")
    directory=store.job_dir(job["id"])
    filename=f"camera-position-{key}.png"
    spans=sync.get("spans") or [sync]
    first=spans[0]["start_us"]+min(2_000_000,(spans[0]["end_us"]-spans[0]["start_us"])//2)
    seek=lambda at:f"{max(0,at*rate+sync['offset_us'])/1e6:.6f}"
    temporary=directory/f"camera-position-{identifier()}.png"
    try:
        command(["ffmpeg","-nostdin","-v","error","-y","-protocol_whitelist","file",
                 "-format_whitelist","mov","-ss",seek(first),"-threads","2","-i",str(path),
                 "-an","-sn","-dn","-frames:v","1","-vf",camera_fit(640,360),"-threads","1",
                 str(temporary)],timeout=30,guard_path=directory)
        temporary.replace(directory/filename)
    finally:
        temporary.unlink(missing_ok=True)
    with Image.open(directory/filename) as image:
        rgb=np.asarray(image.convert("RGB"))
    height,width=rgb.shape[:2]
    reference=cv2.cvtColor(rgb,cv2.COLOR_RGB2GRAY)
    initial=detect(rgb)
    tracks=[{"id":f"position-{i+1}","rect":rect,"points":[]}for i,rect in enumerate(initial)]
    previous=job.get("camera_positions",{})
    if previous.get("source_key")==key and previous.get("origin")=="manual" and previous.get("tracks"):
        tracks=[{**track,"points":[]} for track in previous["tracks"]]
    intervals=speech_intervals(job,sync["start_us"],sync["end_us"])
    spoken={person:[] for person in people(job)}
    movements={track["id"]:[] for track in tracks}
    uncertain=[]
    verified=[]
    with tempfile.TemporaryDirectory(prefix="camera-positions-",dir=directory) as temp:
        for number,(start,end) in enumerate(all_windows):
            progress(number/len(all_windows),f"Checking camera positions in short sample {number+1} of {len(all_windows)}")
            raw=Path(temp)/"frames.gray"
            command(["ffmpeg","-nostdin","-v","error","-y","-protocol_whitelist","file",
                     "-format_whitelist","mov","-ss",seek(start),"-threads","2","-i",str(path),
                     "-an","-sn","-dn","-frames:v",str(math.ceil((end-start)/100_000)),
                     "-vf",f"setpts=(PTS-STARTPTS)/{rate:.9f},fps=10,{camera_fit(width,height)},format=gray",
                     "-threads","1","-f","rawvideo",str(raw)],timeout=30,guard_path=Path(temp))
            pixels=np.fromfile(raw,dtype=np.uint8)
            if not pixels.size or pixels.size%(width*height):
                raise ValueError("A camera position sample was incomplete; retry with the finished recording.")
            frames=pixels.reshape((-1,height,width))
            current=[{"id":t["id"],"rect":list(t["rect"])}for t in tracks]
            stable={t["id"] for t in tracks}
            old=frames[0]
            if np.abs(old.astype(float)-reference.astype(float)).mean()>40:
                stable.clear()
            anchored=set()
            if previous.get("origin")=="manual" and abs(start-first)<=30_000_000:
                for track in current:
                    rect=follow(reference,old,track["rect"])
                    if rect is not None and track["id"] in stable:
                        track["rect"]=rect
                        anchored.add(track["id"])
            identity=(start,end) in windows["identity"]
            local_spoken={person:[] for person in spoken}
            local_motion={track["id"]:[] for track in tracks}
            for index,frame in enumerate(frames):
                at=start+index*100_000
                flowed=set(anchored) if index==0 else set()
                if index:
                    for track in current:
                        rect=follow(old,frame,track["rect"])
                        if rect is not None:
                            track["rect"]=rect
                            flowed.add(track["id"])
                        else:
                            stable.discard(track["id"])
                if index%5==0:
                    rectangles=detect(cv2.cvtColor(frame,cv2.COLOR_GRAY2RGB))
                    found=associate(current,rectangles)
                    for track in current:
                        if index==0 and track["id"] not in found and start<=first<end:
                            rect=follow(reference,frame,track["rect"])
                            if rect is not None:
                                track["rect"]=rect
                                flowed.add(track["id"])
                        if track["id"] not in found and track["id"] not in flowed:
                            stable.discard(track["id"])
                        elif track["id"] in found:
                            track["rect"]=rectangles[found[track["id"]]]
                    for i,one in enumerate(current):
                        x,y,w,h=one["rect"]
                        for two in current[i+1:]:
                            a,b,c,d=two["rect"]
                            overlap=max(0,min(x+w,a+c)-max(x,a))*max(0,min(y+h,b+d)-max(y,b))
                            if overlap>.15*min(w*h,c*d):
                                stable.difference_update((one["id"],two["id"]))
                if index and np.abs(frame.astype(float)-old.astype(float)).mean()>40:
                    stable.clear()
                for track,saved in zip(current,tracks,strict=True):
                    trusted=track["id"] in stable
                    saved["points"].append({"time_us":at,"rect":track["rect"],"trusted":trusted})
                    motion=mouth_motion(old,frame,track["rect"]) if trusted else 0.
                    local_motion[track["id"]].append(motion)
                    if identity:
                        movements[track["id"]].append(motion)
                for person in spoken:
                    active=int(any(t["person_id"]==person and t["start_us"]<=at<t["end_us"] for t in intervals))
                    local_spoken[person].append(active)
                    if identity:
                        spoken[person].append(active)
                old=frame
            if len(stable)<len(tracks):
                uncertain.append({"start_us":start,"end_us":end})
            candidate={p:values for p,values in local_spoken.items() if sum(values)>=30 and len(values)-sum(values)>=10}
            clear=association(candidate,local_motion,confirmed_samples=0)
            verified.append({"start_us":start,"end_us":end,
                             "anchored_tracks":sorted(anchored),
                             "people":{t:p for p,t in clear.get("people",{}).items()}})
    if stamp(path)!=initial_stat:
        raise Conflict("The recording changed while positions were sampled.")
    counts=previous.get("confirmed_samples",0)
    result=association(spoken,movements,confirmed_samples=counts)
    analysis={"source_key":key,"voice_key":voice_key(job),
              "frame":{"name":filename,"width":width,"height":height,"time_us":first},
              "tracks":tracks,"association":result,"uncertain":uncertain,
              "verified_windows":verified,
              "identity_sample_us":sum(b-a for a,b in windows["identity"])}
    publish(store,job["id"],analysis,expected_revision=inputs["revision"])
    progress(1,"Camera positions ready; confirm who is where" if result["mode"]!="automatic"
             else "Camera names associated from speaking timing")


def reconcile(store):
    """Worker-only reconciliation; reads/polling never decode media."""
    with store.connection() as db:
        ids=[r[0] for r in db.execute("SELECT job_id FROM camera_links WHERE alignment IS NOT NULL "
                                      "ORDER BY rowid DESC LIMIT 100")]
    for job_id in ids:
        job=store.get(job_id)
        state=job.get("camera_positions",{})
        if not context_key(job) or not people(job) or not job.get("camera_style",{}).get("camera_names",True):
            continue
        if any(t["status"] in ("running","queued") and t["kind"]!="transcript-refresh" for t in store.tasks(job_id)):
            continue
        fingerprint=voice_key(job)
        if state.get("voice_key")==fingerprint and not state.get("tracking_pending"):
            continue
        # A failed source/evidence combination waits for an explicit retry.
        with store.connection() as db:
            row=db.execute("SELECT input FROM tasks WHERE job_id=? AND kind='camera-positions' "
                           "ORDER BY created DESC LIMIT 1",(job_id,)).fetchone()
        inputs={"source_key":state["source_key"],"revision":state["revision"],"voice_key":fingerprint}
        if row and json.loads(row[0])==inputs:
            continue
        from .store import Conflict
        try:
            store.enqueue(job_id,"camera-positions",inputs)
        except Conflict:
            continue
        return True
    return False
