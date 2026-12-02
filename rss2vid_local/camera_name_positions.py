"""Freeze only reliable sampled geometry needed by a name introduction."""
from bisect import bisect_left


def positioned(job,item,start,end):
    state=job.get("camera_positions",{})
    if state.get("state")!="ready" or state.get("tracking_pending"):
        return None
    track=next((t for t in state.get("tracks",[]) if
                state.get("assignments",{}).get(t["id"])==item["person_id"]),None)
    if not track:
        return None
    a,b=item["start_us"],item["end_us"]
    frame=state["frame"]
    # Later windows need speech evidence or a short, unbroken track from the manual anchor.
    verified=any(w["start_us"]<=a and b<=w["end_us"] and
                 (w["start_us"]<=frame.get("time_us",-1)<w["end_us"] or
                  w.get("people",{}).get(track["id"])==item["person_id"] or
                  state.get("origin")=="manual" and track["id"] in w.get("anchored_tracks",[]) and
                  abs(w["start_us"]-frame.get("time_us",-1))<=30_000_000)
                 for w in state.get("verified_windows",[]))
    if not verified:
        return None
    unique={}
    for point in track.get("points",[]):
        at=point["time_us"]
        if at in unique and not point["trusted"]:
            unique[at]={**point,"trusted":False}
        else:
            unique.setdefault(at,point)
    clocks=sorted(unique)
    if not clocks:
        return None
    first=max(0,bisect_left(clocks,a)-1)
    last=min(len(clocks)-1,bisect_left(clocks,b))
    points=[unique[at] for at in clocks[first:last+1]]
    if not points[0]["trusted"] or points[0]["time_us"]>a+150_000:
        return None
    for index,point in enumerate(points[1:],1):
        if not point["trusted"] or point["time_us"]-points[index-1]["time_us"]>250_000:
            b=min(b,points[index-1]["time_us"])
            points=points[:index]
            break
    b=min(b,points[-1]["time_us"])
    if b-a<1_000_000:
        return None
    visible_a,visible_b=max(start,a),min(end,b)
    if visible_b<=visible_a:
        return {"width":frame["width"],"height":frame["height"],"points":[],"end_us":b-start}
    def at(clock):
        index=bisect_left([point["time_us"] for point in points],clock)
        if not index:
            rect=points[0]["rect"]
        elif index==len(points):
            rect=points[-1]["rect"]
        else:
            left,right=points[index-1],points[index]
            ratio=(clock-left["time_us"])/(right["time_us"]-left["time_us"])
            rect=[x+(y-x)*ratio for x,y in zip(left["rect"],right["rect"],strict=True)]
        return {"time_us":clock,"rect":rect}
    points=[at(a),*[p for p in points[::5] if a<p["time_us"]<b],at(b)]
    sampled=[at(visible_a),*[p for p in points if visible_a<p["time_us"]<visible_b],at(visible_b)]
    return {"width":frame["width"],"height":frame["height"],
            "points":[{**p,"time_us":p["time_us"]-start} for p in sampled],"end_us":b-start}
