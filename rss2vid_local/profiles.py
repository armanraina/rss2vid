"""Persisted podcast branding and explicitly mapped portrait identities."""
import json
import re
import shutil
from http.client import HTTPException

from pydantic import Field

from .audio import SHOW_FEED, show_key
from .images import save_image
from .models import Brand, Contract, Crop, Speaker, Visual, digest, file_hash, identifier
from .photo_credits import PhotoCredit, person_credits


class Person(Contract):
    id: str = Field(default_factory=identifier, pattern=r"^[a-f0-9]{32}$")
    name: str = Field(min_length=1, max_length=80)
    portrait: str = Field(pattern=r"^[a-f0-9]{64}\.png$")
    rights_confirmed: bool
    crop: Crop = Field(default_factory=Crop)
    recurring_host: bool = False
    photo_credit: PhotoCredit | None = None


def profile_dir(store, feed: str):
    return store.root / "shows" / digest(show_key(feed))


def _read(db, feed: str):
    key = show_key(feed)
    row = db.execute("SELECT revision,data FROM show_profiles WHERE feed=?", (key,)).fetchone()
    value = json.loads(row["data"]) if row else {
        "rights_confirmed": False, "brand": None, "visual": None, "people": []}
    value.setdefault("voice_matching_enabled",False)
    value.setdefault("host_fingerprint_consent",False)
    value.setdefault("transcription_words",[])
    value.setdefault("transcription_words_revision",0)
    for person in value["people"]:
        person.setdefault("recurring_host",False)
    return {**value, "feed": key, "revision": row["revision"] if row else 0}


def _write(db, profile):
    data = {key: value for key, value in profile.items() if key not in ("feed", "revision")}
    db.execute("INSERT INTO show_profiles VALUES(?,?,?) ON CONFLICT(feed) DO UPDATE "
               "SET revision=excluded.revision,data=excluded.data",
               (profile["feed"], profile["revision"] + 1, json.dumps(data)))


def get_show_profile(store, feed: str) -> dict:
    with store.connection() as db:
        return _read(db, feed)


def set_transcription_words(store, feed, revision, terms):
    import unicodedata
    from .transcript_context import clean_term
    if any(not term.strip() or any(unicodedata.category(char)[0] not in "LMN"
           and char not in " '’ʼʻ-:" for char in term) for term in terms):
        raise ValueError("Use words or names only, one term per line; URLs and control characters are not vocabulary.")
    normalized = list(dict.fromkeys(clean_term(term) for term in terms))
    with store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        value = _read(db, feed)
        if value["revision"] != revision:
            from .store import Conflict
            raise Conflict("Podcast settings changed. Reload the word list before saving.")
        if value["transcription_words"] != normalized:
            value.update(transcription_words=normalized,
                         transcription_words_revision=value["transcription_words_revision"]+1)
            _write(db,value)
        return _read(db,feed)


def confirm_rights(store, feed: str):
    with store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        value = _read(db, feed)
        if not value["rights_confirmed"]:
            value["rights_confirmed"] = True
            _write(db, value)


def _copy_asset(source, target, name):
    if not re.fullmatch(r"[a-f0-9]{64}\.png", name):
        raise ValueError("Invalid managed podcast image")
    path = source / name
    if not path.is_file() or file_hash(path) + ".png" != name:
        raise ValueError("Saved podcast image is missing or changed; replace or remove it in the podcast library")
    target.mkdir(parents=True, exist_ok=True)
    if path.resolve() != (target / name).resolve():
        shutil.copyfile(path, target / name)


def remember_branding(store, job: dict):
    brand = Brand(**job["brand"]).model_dump()
    visual = Visual(**{**job.get("visual", {}), "featured": []}).model_dump()
    icon_mode = job.get("icon_mode", "custom" if brand["logo"] else "auto")
    if brand["logo"]:
        _copy_asset(store.job_dir(job["id"]) / "assets",
                    profile_dir(store, job["episode"]["feed"]) / "assets", brand["logo"])
    with store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        value = _read(db, job["episode"]["feed"])
        previous_mode = value.get("icon_mode", "custom" if value["brand"] and value["brand"]["logo"] else "auto")
        if (value["brand"], value["visual"], previous_mode) != (brand, visual, icon_mode):
            cache_only = (previous_mode == icon_mode == "auto" and value["brand"] is not None
                          and {**value["brand"],"logo":brand["logo"]} == brand and value["visual"] == visual)
            value.update(brand=brand, visual=visual, icon_mode=icon_mode)
            if cache_only:
                # Resolving an already-chosen automatic icon is not a new daily-upload settings choice.
                data = {key:item for key,item in value.items() if key not in ("feed","revision")}
                db.execute("UPDATE show_profiles SET data=? WHERE feed=?", (json.dumps(data),value["feed"]))
            else:
                _write(db, value)


def apply_show_profile(store, job: dict) -> dict:
    profile = get_show_profile(store, job["episode"]["feed"])
    if profile["brand"]:
        job["brand"] = Brand(**profile["brand"]).model_dump()
        if job["brand"]["logo"]:
            _copy_asset(profile_dir(store, profile["feed"]) / "assets",
                        store.job_dir(job["id"]) / "assets", job["brand"]["logo"])
    if profile["visual"]:
        job["visual"] = Visual(**{**profile["visual"], "featured": []}).model_dump()
    job["show_branding"] = "show"
    job["icon_mode"] = profile.get("icon_mode", "custom" if profile["brand"] and profile["brand"]["logo"] else "auto")
    return job


def prepare_feed_icon(store, job: dict, *, explicit=False) -> dict:
    import base64
    import logging
    from .cover import cached_cover, save_cover
    from .intake import load_feed, stream_download
    mode = job.get("icon_mode", "custom" if job["brand"]["logo"] else "auto")
    profile = get_show_profile(store,job["episode"]["feed"])
    if mode != "auto" or job["brand"]["logo"] or not profile["rights_confirmed"]:
        return job
    if job.get("show_branding", "episode") == "episode" and not explicit:
        return job
    directory = profile_dir(store,job["episode"]["feed"])
    directory.mkdir(parents=True,exist_ok=True)
    temporary = directory/f"feed-icon-{identifier()}.partial"
    try:
        cached = None
        for candidate in (directory,store.job_dir(job["id"])):
            if (candidate/"cover-colors.json").is_file():
                try:
                    cached = cached_cover(candidate)
                    break
                except ValueError as error:
                    logging.getLogger(__name__).warning("Rebuilding unusable local RSS icon cache: %s",error)
        if cached is None:
            artwork = job["episode"].get("artwork","")
            if not artwork and explicit:
                artwork = load_feed(job["episode"]["feed"],store.root).get("artwork","")
            if not artwork:
                return {**job,"icon_notice":"No RSS channel icon is saved for this episode; continuing with the typographic layout."}
            stream_download(artwork,temporary,10*1024*1024,60)
            cached = save_cover(directory,temporary.read_bytes())
        data = base64.b64decode(cached["image"].partition(",")[2])
        filename = save_image(store.job_dir(job["id"])/"assets",data)
        return {**job,"brand":{**job["brand"],"logo":filename},"icon_mode":"auto","icon_notice":""}
    except (ValueError,OSError,HTTPException) as error:
        logging.getLogger(__name__).warning("Optional RSS icon unavailable for job %s: %s",job["id"],error)
        return {**job,"icon_notice":f"RSS icon unavailable: {error}. Continuing without an icon."}
    finally:
        temporary.unlink(missing_ok=True)


def add_person(store, feed: str, name: str, data: bytes, rights_confirmed: bool, *, crop=None,
               photo_credit=None) -> dict:
    if not rights_confirmed:
        raise ValueError("Confirm portrait image rights before saving a podcast person")
    if not name.strip() or name.strip().casefold() == "unknown":
        raise ValueError("Enter this person's name after listening, or leave the voice without a photo")
    portrait = save_image(profile_dir(store, feed) / "assets", data, portrait=True)
    person = Person(name=name, portrait=portrait, rights_confirmed=True, crop=Crop(**(crop or {})),
                    photo_credit=photo_credit).model_dump()
    with store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        value = _read(db, feed)
        existing = next((p for p in value["people"] if
            (p["name"].casefold(), p["portrait"]) == (person["name"].casefold(), portrait)), None)
        if existing:
            previous_credit = existing.get("photo_credit") or {}
            if person["photo_credit"] and (not previous_credit or
                    person["photo_credit"]["license_url"] and not previous_credit.get("license_url")):
                existing["photo_credit"] = person["photo_credit"]
                _write(db,value)
            return existing
        if len(value["people"]) >= 100:
            raise ValueError("Podcast library supports at most 100 people; remove an unused entry")
        value["people"].append(person)
        _write(db, value)
    return person


def remove_person(store, feed: str, revision: int, person_id: str):
    from .store import Conflict
    with store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        value = _read(db, feed)
        if value["revision"] != revision:
            raise Conflict("Podcast library changed; reload before removing a person")
        if not any(person["id"] == person_id for person in value["people"]):
            raise ValueError("Choose a saved person in this podcast")
        value["people"] = [person for person in value["people"] if person["id"] != person_id]
        db.execute("DELETE FROM voice_references WHERE feed=? AND person_id=?", (value["feed"],person_id))
        _write(db, value)


def _retarget_selection(job, groups, speaker_id):
    visual = Visual(**job.get("visual", {"preset":"studio_ring"})).model_dump()
    current = next(g for g in job["speakers"] if g["id"] == speaker_id)
    replacement = next(g for g in groups if g["id"] == speaker_id)
    if current.get("person_id") != replacement.get("person_id"):
        substitute = next((g["id"] for g in groups if g["id"] != speaker_id and current.get("person_id")
                           and g.get("person_id") == current["person_id"]
                           and g.get("portrait_confirmed")), "")
        visual["featured"] = [substitute if identity == speaker_id else identity for identity in visual["featured"]]
    return visual


def assign_person(store, job_id: str, revision: int, speaker_id: str, person_id: str) -> dict:
    from .store import Conflict
    job = store.get(job_id)
    if job["revision"] != revision:
        raise Conflict("Another edit changed this episode; reload before mapping a person")
    profile = get_show_profile(store, job["episode"]["feed"])
    person = next((p for p in profile["people"] if p["id"] == person_id), None)
    if not person or not person["rights_confirmed"]:
        raise ValueError("Choose a rights-confirmed person from this podcast's library")
    if not any(group["id"] == speaker_id for group in job.get("speakers", [])):
        raise ValueError("Detected voice no longer exists; reload before mapping")
    _copy_asset(profile_dir(store, profile["feed"]) / "assets",
                store.job_dir(job_id) / "assets", person["portrait"])
    root = next(group for group in job["speakers"] if group["id"] == speaker_id)
    members = {speaker_id} | {group["id"] for group in job["speakers"]
                              if not root.get("person_id") and group.get("same_voice_as") == speaker_id
                              and not group.get("person_id") and not group.get("confirmed")}
    groups = [{**group, "person_id": person_id, "name": person["name"], "confirmed": True,
               "portrait": person["portrait"], "portrait_confirmed": True, "crop": person["crop"],
               "not_main": False, "same_voice_as": ""}
              if group["id"] in members else group for group in job["speakers"]]
    visual = _retarget_selection(job,groups,speaker_id)
    from .visuals import featured_people
    visual["featured"] = featured_people({**job, "speakers": groups, "visual": visual}, [speaker_id])
    import copy
    from .voice_matching import fingerprint, request_host_capture
    reuse = copy.deepcopy(job.get("host_reuse", {}))
    for identity in members:
        reuse.setdefault("human_confirmations", {})[identity] = {
            "person_id":person_id, "fingerprint":fingerprint(job, identity)}
    saved = store.edit(job_id, revision, {"speakers": groups, "visual": visual, "host_reuse":reuse,
                                        "asset_credits":person_credits(job,person)},
                       confirmed_portraits=members)
    request_host_capture(store, saved, speaker_id, person_id)
    return store.get(job_id)


def previous_assignment(job, speaker_id):
    current = next((g for g in job.get("speakers", []) if g["id"] == speaker_id), None)
    if current:
        for entry in reversed(job.get("_assignment_history", job.get("history", []))):
            previous = next((g for g in entry.get("speakers", []) if g["id"] == speaker_id), None)
            if previous is not None and previous.get("person_id", "") != current.get("person_id", ""):
                return previous
    return None


def replace_assignment(store, job_id, revision, speaker_id, *, undo=False):
    job = store.get(job_id)
    current = next((g for g in job.get("speakers", []) if g["id"] == speaker_id), None)
    if not current:
        raise ValueError("Detected voice no longer exists; reload before mapping")
    replacement = {**current, "person_id": "", "portrait": "", "portrait_confirmed": False, "same_voice_as": ""}
    if undo:
        previous = previous_assignment(job, speaker_id)
        if previous is None:
            raise ValueError("No previous assignment exists for this voice fragment")
        previous = Speaker(**previous).model_dump()
        replacement = {**current, **{key:previous[key] for key in
                       ("person_id","name","confirmed","portrait","portrait_confirmed","crop")}}
    groups = [replacement if g["id"] == speaker_id else g for g in job["speakers"]]
    visual = _retarget_selection(job,groups,speaker_id)
    from .visuals import featured_people
    visual["featured"] = featured_people({**job, "speakers": groups, "visual": visual},
                                         [speaker_id] if undo else [])
    return store.edit(job_id, revision, {"speakers": groups, "visual": visual},
                      confirmed_portraits={speaker_id} if undo else frozenset())
