"""Persisted podcast branding and explicitly mapped portrait identities."""
import json
import re
import shutil

from pydantic import Field

from .audio import show_key
from .images import save_image
from .models import Brand, Contract, Crop, Visual, digest, file_hash, identifier


class Person(Contract):
    id: str = Field(default_factory=identifier, pattern=r"^[a-f0-9]{32}$")
    name: str = Field(min_length=1, max_length=80)
    portrait: str = Field(pattern=r"^[a-f0-9]{64}\.png$")
    rights_confirmed: bool
    crop: Crop = Field(default_factory=Crop)


def profile_dir(store, feed: str):
    return store.root / "shows" / digest(show_key(feed))


def _read(db, feed: str):
    key = show_key(feed)
    row = db.execute("SELECT revision,data FROM show_profiles WHERE feed=?", (key,)).fetchone()
    value = json.loads(row["data"]) if row else {
        "rights_confirmed": False, "brand": None, "visual": None, "people": []}
    return {**value, "feed": key, "revision": row["revision"] if row else 0}


def _write(db, profile):
    data = {key: value for key, value in profile.items() if key not in ("feed", "revision")}
    db.execute("INSERT INTO show_profiles VALUES(?,?,?) ON CONFLICT(feed) DO UPDATE "
               "SET revision=excluded.revision,data=excluded.data",
               (profile["feed"], profile["revision"] + 1, json.dumps(data)))


def get_show_profile(store, feed: str) -> dict:
    with store.connection() as db:
        return _read(db, feed)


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
    if brand["logo"]:
        _copy_asset(store.job_dir(job["id"]) / "assets",
                    profile_dir(store, job["episode"]["feed"]) / "assets", brand["logo"])
    with store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        value = _read(db, job["episode"]["feed"])
        if (value["brand"], value["visual"]) != (brand, visual):
            value.update(brand=brand, visual=visual)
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
    return job


def add_person(store, feed: str, name: str, data: bytes, rights_confirmed: bool, *, crop=None) -> dict:
    if not rights_confirmed:
        raise ValueError("Confirm portrait image rights before saving a podcast person")
    if not name.strip() or name.strip().casefold() == "unknown":
        raise ValueError("Enter this person's name after listening, or leave the voice without a photo")
    portrait = save_image(profile_dir(store, feed) / "assets", data, portrait=True)
    person = Person(name=name, portrait=portrait, rights_confirmed=True, crop=Crop(**(crop or {}))).model_dump()
    with store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        value = _read(db, feed)
        existing = next((p for p in value["people"] if
            (p["name"].casefold(), p["portrait"]) == (person["name"].casefold(), portrait)), None)
        if existing:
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
        _write(db, value)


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
    groups = [{**group, "person_id": person_id, "name": person["name"], "confirmed": True,
               "portrait": person["portrait"], "portrait_confirmed": True, "crop": person["crop"],
               "not_main": False} if group["id"] == speaker_id else group for group in job["speakers"]]
    visual = Visual(**job.get("visual", {"preset": "studio_ring"})).model_dump()
    if speaker_id not in visual["featured"] and len(visual["featured"]) < 3:
        visual["featured"].append(speaker_id)
    return store.edit(job_id, revision, {"speakers": groups, "visual": visual},
                      confirmed_portraits={speaker_id})
