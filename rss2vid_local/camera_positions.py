"""Source-bound, explicitly confirmed seating; independent of render and speaker history."""
import json
import math
import re

from .audio import show_key
from .models import digest
from .store import Conflict


def context_key(job):
    camera=job.get("camera",{})
    if camera.get("state")!="ready" or not camera.get("alignment") or not job.get("source_hash"):
        return None
    return digest(["camera-positions-v1",camera["recording"]["id"],job["source_hash"],
                   job.get("source_epoch",0),camera["alignment"]])


def people(job):
    return {group.get("person_id") or group["id"]:group["name"] for group in job.get("speakers",[])
            if group.get("confirmed") and group.get("name") and not group.get("not_main")}


def public(state):
    return {**{k:v for k,v in state.items() if k not in ("tracks","verified_windows","voice_key")},
            "tracks":[{"id":track["id"],"rect":track["rect"]}for track in state.get("tracks",[])]}


def _read(db,job_id,key):
    row=db.execute("SELECT revision,data FROM camera_position_runs WHERE job_id=? AND source_key=?",
                   (job_id,key)).fetchone()
    return (row["revision"],json.loads(row["data"])) if row else (0,{})


def describe(db,job):
    key=context_key(job)
    if not key:
        return {"state":"unavailable","revision":0,"reason":"Verify camera sync before placing names."}
    revision,data=_read(db,job["id"],key)
    feed=show_key(job["episode"]["feed"])
    samples=db.execute("SELECT count(*) FROM camera_seating_confirmations WHERE feed=?",(feed,)).fetchone()[0]
    template=db.execute("SELECT revision,data FROM camera_seating_templates WHERE feed=?",(feed,)).fetchone()
    valid=people(job)
    if data:
        data={**data,"assignments":{t:p for t,p in data.get("assignments",{}).items() if p in valid}}
        if data.get("origin")=="automatic":
            from .camera_position_analysis import voice_key
            if data.get("voice_key")!=voice_key(job):
                data.update(assignments={},state="review")
    return {**data,"state":data.get("state","unmeasured"),"revision":revision,"source_key":key,
            "people":valid,"confirmed_samples":samples,
            "template_revision":template["revision"] if template else 0,
            "template":json.loads(template["data"]) if template else {"positions":[]}}


def validate_tracks(tracks):
    if not isinstance(tracks,list) or len(tracks)>8:
        raise ValueError("Choose at most eight camera positions.")
    seen=set()
    for track in tracks:
        key=track.get("id","")
        if not isinstance(key,str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}",key) or key in seen:
            raise ValueError("Camera position identifiers must be unique.")
        seen.add(key)
        rect=track.get("rect")
        if (not isinstance(rect,list) or len(rect)!=4 or
                any(type(v) not in (int,float) or not math.isfinite(v) or not 0<=v<=1 for v in rect) or
                rect[2]<=0 or rect[3]<=0 or rect[0]+rect[2]>1.000001 or rect[1]+rect[3]>1.000001):
            raise ValueError("Choose a finite position rectangle inside the camera frame.")


def publish(store,job_id,analysis,*,expected_revision):
    validate_tracks(analysis["tracks"])
    job=store.get(job_id)
    key=context_key(job)
    if not key or key!=analysis.get("source_key"):
        raise Conflict("Camera source or sync changed during position analysis.")
    name=analysis["frame"]["name"]
    if name!=f"camera-position-{key}.png" or not (store.job_dir(job_id)/name).is_file():
        raise ValueError("The sampled camera frame is missing; retry finding positions.")
    with store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        revision,old=_read(db,job_id,key)
        row=db.execute("SELECT data FROM jobs WHERE id=?",(job_id,)).fetchone()
        if not row:
            raise Conflict("Episode was removed during camera analysis.")
        current=store._audio_job(db,json.loads(row[0]))
        from .camera import linked,describe as camera_state
        current["camera"]=camera_state(linked(db,job_id),current["source_hash"])
        if context_key(current)!=key or revision!=expected_revision:
            raise Conflict("Camera positions changed during analysis; reload before replacing them.")
        data={**analysis,"state":"review","assignments":{},"origin":"unconfirmed"}
        if analysis.get("voice_key"):
            from .camera_position_analysis import voice_key
            if analysis["voice_key"]!=voice_key(current):
                raise Conflict("Speaker decisions changed during camera analysis; find positions again.")
        association=analysis.get("association",{})
        suggestions={track:person for person,track in association.get("people",{}).items()}
        valid=people(current)
        if set(suggestions.values())-valid.keys() or set(suggestions)-{t["id"] for t in analysis["tracks"]}:
            raise ValueError("Camera speaking suggestions do not match the confirmed people and positions.")
        data["suggestions"]=suggestions
        if not suggestions:
            row=db.execute("SELECT data FROM camera_seating_templates WHERE feed=?",
                           (show_key(current["episode"]["feed"]),)).fetchone()
            if row:
                from .camera_position_detection import associate
                template=json.loads(row[0])["positions"]
                mapped=associate([{"id":p["person_id"],"rect":p["rect"]} for p in template
                                  if p["person_id"] in valid],[t["rect"] for t in analysis["tracks"]])
                data["suggestions"]={analysis["tracks"][index]["id"]:person for person,index in mapped.items()}
        samples=db.execute("SELECT count(*) FROM camera_seating_confirmations WHERE feed=?",
                           (show_key(current["episode"]["feed"]),)).fetchone()[0]
        if (analysis.get("voice_key") and association.get("mode")=="automatic" and samples>=3
                and association.get("score",0)>=.65 and association.get("margin",0)>=.3):
            data.update(assignments=suggestions,origin="automatic",state="ready")
        if old.get("origin")=="manual":
            if set(old["assignments"])-{track["id"] for track in analysis["tracks"]}:
                raise Conflict("The new analysis does not contain the manually mapped positions.")
            data.update(assignments=old["assignments"],origin="manual",state="ready")
        db.execute("INSERT INTO camera_position_runs VALUES(?,?,?,?) ON CONFLICT(job_id,source_key) "
                   "DO UPDATE SET revision=excluded.revision,data=excluded.data",
                   (job_id,key,revision+1,json.dumps(data)))
    return store.get(job_id)["camera_positions"]


def save(store,job_id,*,revision,source_key,assignments,tracks=None):
    job=store.get(job_id)
    if context_key(job)!=source_key:
        raise Conflict("Camera source or sync changed. Reopen who-is-who before saving.")
    with store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        current=db.execute("SELECT data FROM jobs WHERE id=?",(job_id,)).fetchone()
        if not current:
            raise Conflict("Episode was removed before saving who-is-who.")
        current=store._audio_job(db,json.loads(current["data"]))
        from .camera import linked,describe as camera_state
        current["camera"]=camera_state(linked(db,job_id),current["source_hash"])
        actual,data=_read(db,job_id,source_key)
        if actual!=revision or context_key(current)!=source_key or not data:
            raise Conflict("Camera positions changed. Reload before saving who-is-who.")
        chosen=tracks if tracks is not None else data["tracks"]
        validate_tracks(chosen)
        valid=people(current)
        if (not isinstance(assignments,dict) or set(assignments)-{t["id"] for t in chosen}
                or set(assignments.values())-valid.keys() or len(set(assignments.values()))!=len(assignments)):
            raise ValueError("Choose each confirmed person at most once from the current camera positions.")
        previous={t["id"]:t for t in data["tracks"]}
        changed=set(previous)!={t["id"] for t in chosen} or any(
            t["id"] not in previous or previous[t["id"]]["rect"]!=t["rect"] for t in chosen)
        chosen=[{**t,"points":previous[t["id"]].get("points",[]) if t["id"] in previous
                 and t["rect"]==previous[t["id"]]["rect"] else []}for t in chosen]
        data.update(assignments=assignments,tracks=chosen,origin="manual",state="ready" if assignments else "review",
                    tracking_pending=changed)
        db.execute("UPDATE camera_position_runs SET revision=?,data=? WHERE job_id=? AND source_key=?",
                   (revision+1,json.dumps(data),job_id,source_key))
        feed=show_key(current["episode"]["feed"])
        recording=current["camera"]["recording"]["id"]
        if assignments:
            stable={g["person_id"] for g in current.get("speakers",[]) if g.get("person_id")}
            template={"positions":[{"person_id":assignments[t["id"]],"rect":t["rect"]}
                                   for t in chosen if assignments.get(t["id"]) in stable]}
            confirmation={"source_key":source_key,"assignments":assignments,"positions":template["positions"]}
            db.execute("INSERT INTO camera_seating_confirmations VALUES(?,?,?) ON CONFLICT(feed,recording_id) "
                       "DO UPDATE SET data=excluded.data",(feed,recording,json.dumps(confirmation)))
            db.execute("INSERT INTO camera_seating_templates VALUES(?,1,?) ON CONFLICT(feed) DO UPDATE "
                       "SET revision=camera_seating_templates.revision+1,data=excluded.data",
                       (feed,json.dumps(template)))
        else:
            db.execute("DELETE FROM camera_seating_confirmations WHERE feed=? AND recording_id=?",(feed,recording))
    return store.get(job_id)["camera_positions"]
