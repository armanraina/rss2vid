"""Explicit production inheritance; legacy episode choices stay pinned until reset."""
import json

from .audio import show_key
from .models import Brand, Visual
from .store import Conflict
from .camera_branding import DEFAULTS as CAMERA_DEFAULTS


DEFAULTS = {"preset":"studio_ring","background":"#101d27","accent":"#83e6c2",
            "caption_size":"standard","effect":"soft_rim","waveform":True,
            "audio_mode":"original","icon_mode":"auto", **CAMERA_DEFAULTS}
VISUAL_FIELDS = set(DEFAULTS)-{"audio_mode","icon_mode"}-set(CAMERA_DEFAULTS)


def _record(db, scope, key):
    row = db.execute("SELECT revision,data FROM production_settings WHERE scope=? AND key=?",
                     (scope,key)).fetchone()
    return (row["revision"],json.loads(row["data"])) if row else (0,{"values":{},"inherit":[]})


def layers(db, feed):
    from .profiles import _read
    app_revision,app = _record(db,"app","")
    values = {**DEFAULTS,**app["values"]}
    sources = dict.fromkeys(values,"app")
    show_revision,show = _record(db,"show",show_key(feed))
    profile = _read(db,feed)
    legacy = {key:value for key,value in (profile.get("visual") or {}).items() if key in VISUAL_FIELDS}
    if profile.get("brand") and (not profile.get("visual") or profile["visual"]["preset"]=="classic"):
        legacy["accent"] = profile["brand"]["accent"]
    if "icon_mode" in profile:
        legacy["icon_mode"] = profile["icon_mode"]
    audio = db.execute("SELECT mode FROM show_audio WHERE feed=?",(show_key(feed),)).fetchone()
    if audio:
        legacy["audio_mode"] = audio["mode"]
    overrides = {**{key:value for key,value in legacy.items() if key not in show["inherit"]},**show["values"]}
    values.update(overrides)
    sources.update(dict.fromkeys(overrides,"show"))
    return {"values":values,"sources":sources,"app_revision":app_revision,"show_revision":show_revision}


def episode_values(job):
    values = {key:job["visual"][key] for key in VISUAL_FIELDS if key in job.get("visual",{})}
    if not job.get("visual"):
        values["preset"] = "classic"
    values["accent"] = job.get("visual",{}).get("accent",job["brand"]["accent"])
    values["icon_mode"] = job.get("icon_mode","custom" if job["brand"]["logo"] else "auto")
    if job.get("audio_mode","inherit") != "inherit":
        values["audio_mode"] = job["audio_mode"]
    return values


def resolve_job(db, job):
    state = layers(db,job["episode"]["feed"])
    overrides = job.get("settings_overrides",{}) if job.get("settings_version")==1 else episode_values(job)
    state["values"].update(overrides)
    state["sources"].update(dict.fromkeys(overrides,"episode" if job.get("settings_version")==1 else "saved_episode"))
    if job.get("settings_version")==1:
        values = state["values"]
        previous_icon = job.get("icon_mode","custom" if job["brand"]["logo"] else "auto")
        visual = {**job.get("visual",{}),**{key:values[key] for key in VISUAL_FIELDS}}
        job = {**job,"visual":Visual(**visual).model_dump(),
               "brand":{**job["brand"],"accent":values["accent"]},"icon_mode":values["icon_mode"]}
        if values["icon_mode"]=="none" or values["icon_mode"]=="auto" and previous_icon=="custom":
            job["brand"] = {**job["brand"],"logo":""}
        job["audio_mode"] = overrides.get("audio_mode","inherit")
    return {**job,"settings_info":state,
            "camera_style":{key:state["values"][key] for key in CAMERA_DEFAULTS}}


def capture_changes(db, job, changes):
    if job.get("settings_version")!=1 or "settings_overrides" in changes:
        return changes
    if "brand" in changes and changes["brand"]["accent"]!=job["brand"]["accent"] and "visual" not in changes:
        changes = {**changes,"visual":{**resolve_job(db,job)["visual"],"accent":changes["brand"]["accent"]}}
    before = episode_values(resolve_job(db,job))
    after = episode_values({**resolve_job(db,job),**changes})
    overrides = dict(job.get("settings_overrides",{}))
    for key,value in after.items():
        if before.get(key)!=value:
            overrides[key] = value
    if changes.get("audio_mode")=="inherit":
        overrides.pop("audio_mode",None)
    return {**changes,"settings_overrides":overrides}


def read_settings(store, scope, feed="", job_id=None):
    if scope not in ("app","show","episode"):
        raise ValueError("Choose app, show or episode settings")
    if scope!="app" and not feed.strip():
        raise ValueError("Choose a saved podcast")
    with store.connection() as db:
        state = layers(db,feed)
        if scope=="app":
            revision,data = _record(db,"app","")
            return {"revision":revision,"values":{**DEFAULTS,**data["values"]},
                    "sources":dict.fromkeys(DEFAULTS,"app"),"overrides":data["values"]}
        if scope=="show":
            from .catalog import settings
            revision,data = _record(db,"show",show_key(feed))
            return {**state,"revision":revision,"overrides":data["values"],
                    "numbering":settings(store,feed),"destination":show_destination(store,feed)}
        row = db.execute("SELECT data FROM jobs WHERE id=?",(job_id,)).fetchone()
        if not row:
            raise KeyError("Episode not found")
        job = json.loads(row["data"])
        if show_key(job["episode"]["feed"])!=show_key(feed):
            raise ValueError("Episode belongs to another podcast")
        state = resolve_job(db,job)["settings_info"]
        return {**state,"revision":job["revision"],
                "overrides":job.get("settings_overrides",{}) if job.get("settings_version")==1 else episode_values(job)}


def save_settings(store, scope, feed, revision, values, job_id=None):
    if scope not in ("app","show","episode") or not values or set(values)-set(DEFAULTS):
        raise ValueError("Choose supported production settings")
    if scope!="app" and not feed.strip():
        raise ValueError("Choose a saved podcast")
    for key,value in values.items():
        if value is None:
            continue
        if key in {"waveform", *CAMERA_DEFAULTS} and type(value) is not bool:
            raise ValueError(f"Choose whether the {key.replace('_', ' ')} is enabled")
        if key=="audio_mode" and value not in ("original","light"):
            raise ValueError("Choose original or light audio")
        if key=="icon_mode" and value not in ("auto","none"):
            raise ValueError("Choose the RSS icon or no icon")
    if scope=="episode":
        job = store.get(job_id)
        if show_key(job["episode"]["feed"])!=show_key(feed):
            raise ValueError("Episode belongs to another podcast")
        overrides = dict(job.get("settings_overrides",{})) if job.get("settings_version")==1 else episode_values(job)
        for key,value in values.items():
            if value is None:
                overrides.pop(key,None)
            else:
                overrides[key] = value
        with store.connection() as db:
            effective = layers(db,feed)["values"]
        effective.update(overrides)
        visual = Visual(**{**job.get("visual",{}),**{key:effective[key] for key in VISUAL_FIELDS}}).model_dump()
        brand = Brand(**{**job["brand"],"accent":effective["accent"]}).model_dump()
        if "icon_mode" in values and effective["icon_mode"]!=job.get("icon_mode"):
            brand["logo"] = ""
        store.edit(job_id,revision,{"settings_version":1,"settings_overrides":overrides,
            "visual":visual,"brand":brand,"icon_mode":effective["icon_mode"],
            "audio_mode":overrides.get("audio_mode","inherit"),"show_branding":"episode"})
        from .workflow import request_preview
        request_preview(store,job_id)
    else:
        key = "" if scope=="app" else show_key(feed)
        with store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            current,data = _record(db,scope,key)
            if current!=revision:
                raise Conflict("Production settings changed; reload before saving")
            for name,value in values.items():
                if value is None:
                    data["values"].pop(name,None)
                    if name not in data["inherit"]:
                        data["inherit"].append(name)
                else:
                    data["values"][name] = value
                    data["inherit"] = [field for field in data["inherit"] if field!=name]
            db.execute("INSERT INTO production_settings VALUES(?,?,?,?) ON CONFLICT(scope,key) "
                       "DO UPDATE SET revision=excluded.revision,data=excluded.data",
                       (scope,key,current+1,json.dumps(data)))
            effective = layers(db,feed)["values"]
            Visual(**{key:effective[key] for key in VISUAL_FIELDS})
    return read_settings(store,scope,feed,job_id)


def show_destination(store, feed):
    with store.connection() as db:
        row = db.execute("SELECT revision,channel_id,channel_title FROM show_destinations WHERE feed=?",
                         (show_key(feed),)).fetchone()
        return dict(row) if row else None


def save_destination(store, feed, revision, channel_id, channel_title):
    with store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT revision FROM show_destinations WHERE feed=?",(show_key(feed),)).fetchone()
        if (row["revision"] if row else 0)!=revision:
            raise Conflict("Podcast destination changed; reload before saving")
        db.execute("INSERT INTO show_destinations VALUES(?,?,?,?) ON CONFLICT(feed) DO UPDATE SET "
                   "revision=excluded.revision,channel_id=excluded.channel_id,channel_title=excluded.channel_title",
                   (show_key(feed),revision+1,channel_id,channel_title))
    return show_destination(store,feed)
