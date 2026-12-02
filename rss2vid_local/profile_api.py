import re

from fastapi import Form, Query, UploadFile
from fastapi.responses import FileResponse, Response
from pydantic import Field

from .models import Contract, file_hash
from .profiles import add_person, assign_person, get_show_profile, profile_dir, remove_person, replace_assignment
from .store import Conflict


class PersonAssignment(Contract):
    revision: int = Field(ge=0)
    speaker_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    person_id: str = Field(default="", pattern=r"^(|[a-f0-9]{32})$")


class LibraryRevision(Contract):
    revision: int = Field(ge=0)


class VoiceSettings(LibraryRevision):
    enabled: bool
    recurring_hosts: list[str] = Field(default_factory=list, max_length=100)


class TranscriptionWords(LibraryRevision):
    feed: str = Field(min_length=1,max_length=8192)
    terms: list[str] = Field(max_length=64)


class VoiceAnalysis(LibraryRevision):
    speaker_id: str = Field(default="", pattern=r"^(|[a-f0-9]{32})$")
    consent: bool = False


class PhotoSelection(LibraryRevision):
    speaker_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    name: str = Field(min_length=1,max_length=80)
    candidate_id: str = Field(pattern=r"^[a-f0-9]{64}$")
    rights_confirmed: bool


def register_profile_routes(app, store, get_job):
    @app.get("/api/jobs/{job_id}/photos")
    def photo_suggestions(job_id: str, name: str = Query(min_length=1,max_length=80),
                          speaker_id: str = Query(pattern=r"^[a-f0-9]{32}$"), refresh: bool = False):
        from .guest_photos import suggest
        return suggest(store,job_id,name,speaker_id,refresh=refresh)

    @app.get("/api/jobs/{job_id}/photos/{candidate_id}/preview")
    def photo_preview(job_id: str, candidate_id: str, name: str = Query(min_length=1,max_length=80),
                      speaker_id: str = Query(pattern=r"^[a-f0-9]{32}$")):
        from .guest_photos import preview
        return Response(preview(store,job_id,name,speaker_id,candidate_id),media_type="image/png")

    @app.post("/api/jobs/{job_id}/photos/select")
    def select_photo(job_id: str, payload: PhotoSelection):
        from .guest_photos import select
        select(store,job_id,payload)
        return get_job(job_id)

    @app.get("/api/show-profile")
    def profile(feed: str):
        return get_show_profile(store, feed)

    @app.post("/api/show-profile/words")
    def transcription_words(payload: TranscriptionWords):
        from .profiles import set_transcription_words
        if any(len(term)>80 for term in payload.terms):
            raise ValueError("Keep each vocabulary term to 80 characters or fewer.")
        return set_transcription_words(store,payload.feed,payload.revision,payload.terms)

    @app.post("/api/jobs/{job_id}/feed-icon")
    def select_feed_icon(job_id: str, payload: LibraryRevision):
        from .profiles import prepare_feed_icon, remember_branding
        job = store.get(job_id)
        if job["revision"] != payload.revision:
            raise Conflict("Episode changed; save/reload before choosing the RSS icon")
        if not get_show_profile(store,job["episode"]["feed"])["rights_confirmed"]:
            raise ValueError("Confirm podcast artwork rights before using the RSS icon")
        prepared = prepare_feed_icon(store,{**job,"icon_mode":"auto","brand":{**job["brand"],"logo":""}},
                                     explicit=True)
        saved = store.edit(job_id,payload.revision,{key:prepared[key] for key in ("brand","icon_mode","icon_notice")
                                                   if key in prepared})
        if saved.get("show_branding") == "show":
            remember_branding(store,saved)
        return get_job(job_id)

    @app.post("/api/jobs/{job_id}/voice-settings")
    def voice_settings(job_id: str, payload: VoiceSettings):
        from .voice_matching import set_settings
        set_settings(store,store.get(job_id)["episode"]["feed"],payload.revision,payload.enabled,payload.recurring_hosts)
        return get_job(job_id)

    @app.post("/api/jobs/{job_id}/voices/analyze")
    def voice_analysis(job_id: str, payload: VoiceAnalysis):
        job = store.get(job_id)
        if job["revision"] != payload.revision:
            raise Conflict("Episode changed; save/reload before local voice analysis")
        if not get_show_profile(store,job["episode"]["feed"]).get("voice_matching_enabled"):
            raise ValueError("Enable optional local voice matching first")
        if payload.speaker_id:
            group = next((g for g in job.get("speakers", []) if g["id"] == payload.speaker_id), {})
            if not payload.consent or not (group.get("person_id") and group.get("portrait_confirmed")):
                raise ValueError("Confirm the person and permission to save this local voice reference")
        kind = "voice-reference" if payload.speaker_id else "voice-match"
        store.enqueue(job_id,kind,payload.model_dump())
        return get_job(job_id)

    @app.delete("/api/jobs/{job_id}/voice-references/{reference_id}")
    def delete_voice_reference(job_id: str, reference_id: str):
        from .voice_matching import forget_reference
        forget_reference(store,store.get(job_id)["episode"]["feed"],reference_id)
        return get_job(job_id)

    @app.delete("/api/jobs/{job_id}/voice-cache")
    def clear_voice_cache(job_id: str):
        store.get(job_id)
        with store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM tasks WHERE job_id=? AND kind IN "
                          "('voice-match','voice-reference','diarize','workflow') "
                          "AND status IN ('queued','running')", (job_id,)).fetchone():
                raise Conflict("Wait for local voice analysis to finish before clearing its fingerprints")
            db.execute("DELETE FROM voice_queries WHERE job_id=?", (job_id,))
        return get_job(job_id)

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
            replace_assignment(store, job_id, payload.revision, payload.speaker_id)
        return get_job(job_id)

    @app.post("/api/jobs/{job_id}/people/undo")
    def undo_person(job_id: str, payload: PersonAssignment):
        replace_assignment(store, job_id, payload.revision, payload.speaker_id, undo=True)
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
                            crop=group.get("crop"),photo_credit=job.get("asset_credits",{}).get(group["portrait"]))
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
