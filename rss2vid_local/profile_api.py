import re

from fastapi import Form, UploadFile
from fastapi.responses import FileResponse
from pydantic import Field

from .models import Contract, file_hash
from .profiles import add_person, assign_person, get_show_profile, profile_dir, remove_person
from .store import Conflict


class PersonAssignment(Contract):
    revision: int = Field(ge=0)
    speaker_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    person_id: str = Field(default="", pattern=r"^(|[a-f0-9]{32})$")


class LibraryRevision(Contract):
    revision: int = Field(ge=0)


def register_profile_routes(app, store, get_job):
    @app.get("/api/show-profile")
    def profile(feed: str):
        return get_show_profile(store, feed)

    @app.post("/api/jobs/{job_id}/people")
    async def create_person(job_id: str, file: UploadFile, name: str = Form(max_length=80),
                            revision: int = Form(ge=0), rights_confirmed: bool = Form(),
                            speaker_id: str = Form(pattern=r"^[a-f0-9]{32}$")):
        job = store.get(job_id)
        if job["revision"] != revision:
            raise Conflict("Episode changed; reload before adding this person")
        person = add_person(store, job["episode"]["feed"], name,
                            await file.read(10 * 1024 * 1024 + 1), rights_confirmed)
        assign_person(store, job_id, revision, speaker_id, person["id"])
        return get_job(job_id)

    @app.post("/api/jobs/{job_id}/people/assign")
    def map_person(job_id: str, payload: PersonAssignment):
        if payload.person_id:
            assign_person(store, job_id, payload.revision, payload.speaker_id, payload.person_id)
        else:
            job = store.get(job_id)
            groups = [{**group, "person_id": "", "portrait": "", "portrait_confirmed": False}
                      if group["id"] == payload.speaker_id else group for group in job.get("speakers", [])]
            if not any(group["id"] == payload.speaker_id for group in groups):
                raise ValueError("Detected voice no longer exists; reload before mapping")
            visual = {**job.get("visual", {}), "featured":
                [identity for identity in job.get("visual", {}).get("featured", []) if identity != payload.speaker_id]}
            store.edit(job_id, payload.revision, {"speakers": groups, "visual": visual})
        return get_job(job_id)

    @app.post("/api/jobs/{job_id}/people/remember")
    def remember_person(job_id: str, payload: PersonAssignment):
        job = store.get(job_id)
        if job["revision"] != payload.revision:
            raise Conflict("Episode changed; reload before saving this photo")
        group = next((group for group in job.get("speakers", []) if group["id"] == payload.speaker_id), None)
        if not group or not (group.get("name") and group.get("confirmed") and group.get("portrait_confirmed")):
            raise ValueError("Confirm this person's name and portrait before saving it for the podcast")
        path = store.job_dir(job_id) / "assets" / group["portrait"]
        if not re.fullmatch(r"[a-f0-9]{64}\.png", group["portrait"]) or not path.is_file() or (
                file_hash(path) + ".png" != group["portrait"]):
            raise ValueError("Episode portrait is missing or changed; replace or remove it first")
        person = add_person(store, job["episode"]["feed"], group["name"], path.read_bytes(), True,
                            crop=group.get("crop"))
        assign_person(store, job_id, payload.revision, payload.speaker_id, person["id"])
        return get_job(job_id)

    @app.get("/api/jobs/{job_id}/people/{person_id}/portrait")
    def person_image(job_id: str, person_id: str):
        job = store.get(job_id)
        profile = get_show_profile(store, job["episode"]["feed"])
        person = next((person for person in profile["people"] if person["id"] == person_id), None)
        if not person or not re.fullmatch(r"[a-f0-9]{64}\.png", person["portrait"]):
            raise ValueError("Choose a saved person in this podcast")
        path = profile_dir(store, profile["feed"]) / "assets" / person["portrait"]
        if not path.is_file() or file_hash(path) + ".png" != person["portrait"]:
            raise ValueError("Podcast portrait is unreadable; replace or remove it in the podcast library")
        return FileResponse(path, media_type="image/png")

    @app.delete("/api/jobs/{job_id}/people/{person_id}")
    def delete_person(job_id: str, person_id: str, payload: LibraryRevision):
        remove_person(store, store.get(job_id)["episode"]["feed"], payload.revision, person_id)
        return get_job(job_id)
