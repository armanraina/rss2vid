from typing import Literal

from fastapi import APIRouter, Form, Query, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import Field

from .intake import load_feed, validate_url
from .library import catalog_episode, library, remember_feed
from .models import Contract, file_hash
from .production import read_settings, save_destination, save_settings
from .profiles import add_person, get_show_profile, profile_dir, remove_person
from .audio import show_key


class FeedRequest(Contract):
    url: str = Field(max_length=8192)


class AutomaticVoiceReview(Contract):
    revision: int = Field(ge=0)
    decision_id: str = Field(pattern=r"^[a-f0-9]{32}$")


class SettingsRequest(Contract):
    scope: Literal["app","show","episode"]
    feed: str = ""
    job_id: str | None = None
    revision: int = Field(ge=0)
    values: dict


class PrepareSelection(Contract):
    feed: str
    identities: list[str] = Field(min_length=1,max_length=100)
    rights_confirmed: bool
    language: str = Field(default="en",pattern="^[a-z]{2,3}$")
    model_consent: bool = False
    enclosures: dict[str,str] = Field(default_factory=dict)


class PersonRemoval(Contract):
    feed: str
    revision: int = Field(ge=0)


class DestinationRequest(Contract):
    feed: str
    revision: int = Field(ge=0)
    channel_id: str = Field(max_length=128)


class FullExport(Contract):
    artifact_id: str = Field(pattern=r"^[a-f0-9]{32}$")


class OpenEpisode(Contract):
    feed: str = Field(max_length=8192)
    identity: str = Field(pattern=r"^[a-f0-9]{64}$")


class UnclusteredReview(Contract):
    revision: int = Field(ge=0)
    person_id: str = Field(default="",pattern=r"^(|[a-f0-9]{32})$")
    not_main: bool = False
    start_us: int | None = Field(default=None,ge=0,strict=True)
    end_us: int | None = Field(default=None,gt=0,strict=True)

class PassageUndo(Contract):
    revision: int = Field(ge=0)
    speaker_id: str = Field(pattern=r"^[a-f0-9]{32}$")


def library_router(store):
    router = APIRouter(prefix="/api/library")

    @router.get("")
    def get_library(request: Request, feed: str | None = None):
        from .episode_status import version
        from .models import digest
        etag = '"' + digest([version(store), show_key(feed) if feed else None]) + '"'
        if request.headers.get("if-none-match") == etag:
            return Response(status_code=304, headers={"ETag":etag})
        return JSONResponse(library(store,feed), headers={"ETag":etag})

    @router.post("/feeds")
    def save_feed(payload: FeedRequest):
        validate_url(payload.url)
        value = load_feed(payload.url,store.root)
        remember_feed(store,payload.url,value)
        from .show_artwork import resolve_artwork
        artwork = resolve_artwork(store,payload.url,refresh=True)
        return {**library(store,payload.url),"selected_feed":show_key(payload.url),"artwork":artwork}

    @router.get("/guests")
    def guest_queue(request: Request, feed: str, limit: int = Query(default=50,ge=1,le=100),
                    offset: int = Query(default=0,ge=0)):
        from .episode_status import version
        from .guest_review import queue
        from .models import digest
        etag = '"' + digest(["guests",version(store),show_key(feed),limit,offset]) + '"'
        if request.headers.get("if-none-match") == etag:
            return Response(status_code=304,headers={"ETag":etag})
        return JSONResponse(queue(store,feed,limit=limit,offset=offset),headers={"ETag":etag})

    @router.post("/prepare")
    def prepare(payload: PrepareSelection):
        episodes = []
        for identity in dict.fromkeys(payload.identities):
            episode = catalog_episode(store,payload.feed,identity)
            if identity in payload.enclosures:
                url = payload.enclosures[identity]
                if not any(item["url"]==url for item in episode.get("enclosures",[])):
                    raise ValueError("Choose a saved audio enclosure for this episode")
                episode["url"] = url
            episodes.append(episode)
        from .batch import Batch
        if len(episodes)==1 and payload.model_consent and any(
                not (store.root/name).is_file() for name in ("model.json","speaker-model.json")):
            if not payload.rights_confirmed:
                raise ValueError("Confirm permission to adapt this podcast")
            from .profiles import confirm_rights
            from .batch import checked_episode
            checked_episode(episodes[0],episodes[0]["feed"])
            confirm_rights(store,payload.feed)
            job = store.create(episodes[0],language=payload.language,inherit_defaults=True)
            task = store.enqueue(job["id"],"workflow",{"model_consent":True})
            return {"items":[{"job_id":job["id"],"task_id":task}]}
        return Batch(store).queue_manual(episodes,payload.rights_confirmed,payload.language)

    @router.post("/open-episode")
    def open_episode(payload: OpenEpisode):
        episode = catalog_episode(store, payload.feed, payload.identity)
        from .batch import checked_episode
        checked_episode(episode, episode["feed"])
        return {"job_id": store.create(episode, inherit_defaults=True)["id"]}

    @router.get("/settings")
    def settings(scope: Literal["app","show","episode"],feed: str = "",job_id: str | None = None):
        return read_settings(store,scope,feed,job_id)

    @router.post("/settings")
    def update_settings(payload: SettingsRequest):
        return save_settings(store,payload.scope,payload.feed,payload.revision,payload.values,payload.job_id)

    @router.post("/destination")
    def destination(payload: DestinationRequest):
        channel = None
        if payload.channel_id:
            from .youtube import account_client
            with account_client(store) as accounts:
                channel = accounts.status().get("channel")
            if not channel or channel["id"]!=payload.channel_id:
                raise ValueError("Connect and verify this YouTube channel before selecting it for this podcast")
        return save_destination(store,payload.feed,payload.revision,payload.channel_id,
                                channel["title"] if channel else "")

    @router.post("/jobs/{job_id}/export")
    def export_full(job_id: str,payload: FullExport):
        artifact = store.artifact(payload.artifact_id)
        if artifact["job_id"]!=job_id or artifact["snapshot"]["output_id"] not in ("episode","camera"):
            raise ValueError("Choose this episode's exact reviewed full video")
        directory = store.export(job_id,artifact_id=artifact["id"])
        return {"directory":str(directory),"download_url":f"/api/artifacts/{artifact['id']}/video.mp4"}

    @router.post("/jobs/{job_id}/speakers/exclude")
    def exclude_speaker(job_id: str,payload: PassageUndo):
        from .speakers import exclude_group
        from .store import Conflict
        from .reels import describe
        job = store.get(job_id)
        if job["revision"] != payload.revision:
            raise Conflict("Episode changed; reload before excluding this voice")
        store.edit(job_id,payload.revision,exclude_group(job,payload.speaker_id))
        return describe(store,job_id)

    @router.post("/jobs/{job_id}/voice-decisions/review")
    def review_voice_decision(job_id: str,payload: AutomaticVoiceReview):
        from .voice_passages import review
        from .store import Conflict
        from .reels import describe
        job = store.get(job_id)
        if job["revision"] != payload.revision:
            raise Conflict("Episode changed; reload before correcting this voice decision")
        store.edit(job_id,payload.revision,review(job,payload.decision_id))
        return describe(store,job_id)

    @router.post("/jobs/{job_id}/unclustered")
    def review_unclustered(job_id: str,payload: UnclusteredReview):
        from .models import Speaker, SpeakerTurn, identifier
        from .readiness import _uncovered, review_passages, unclustered_spans
        from .profiles import assign_person
        from .reels import describe
        from .store import Conflict
        job = store.get(job_id)
        if job["revision"]!=payload.revision:
            raise Conflict("Episode changed; reload before reviewing unclustered speech")
        if bool(payload.person_id)==payload.not_main:
            raise ValueError("Choose one confirmed person or an explicit not-main decision")
        if payload.person_id and not any(person["id"]==payload.person_id and person["rights_confirmed"]
                for person in get_show_profile(store,job["episode"]["feed"])["people"]):
            raise ValueError("Choose a rights-confirmed person saved to this podcast")
        uncovered = unclustered_spans(job)
        if not uncovered:
            raise ValueError("No unclustered speech remains to review")
        if payload.start_us is None or payload.end_us is None:
            raise ValueError("Choose one current bounded passage before making a voice decision")
        selected = {"start_us":payload.start_us,"end_us":payload.end_us}
        if selected not in review_passages(uncovered):
            raise Conflict("Speech coverage changed; reload and listen to a current passage")
        spans = [(payload.start_us,payload.end_us)]
        groups = job.get("speakers",[])
        group = Speaker(id=identifier(),label=f"Speaker {max((int(g['label'].split()[-1]) for g in groups),default=0)+1}",
                        not_main=payload.not_main).model_dump()
        known = {g["id"] for g in groups}
        turns = [turn for turn in job.get("speaker_turns",[]) if turn.get("speaker_id") in known]
        # Keep remaining caption-only speech explicitly unknown: a partial match
        # must not relabel the rest of a caption through majority cue assignment.
        turns.extend(SpeakerTurn(start_us=start,end_us=end).model_dump()
                     for start,end in _uncovered(uncovered,spans,[payload.end_us]))
        turns.extend(SpeakerTurn(start_us=start,end_us=end,speaker_id=group["id"],confirmed=True).model_dump()
                     for start,end in spans)
        turns.sort(key=lambda turn:(turn["start_us"],turn["end_us"],turn["id"]))
        decision = {**selected,"speaker_id":group["id"]}
        saved = store.edit(job_id,payload.revision,{"speakers":[*groups,group],"speaker_turns":turns,
            "unclustered_decisions":[*job.get("unclustered_decisions",[]),decision]})
        if payload.person_id:
            assign_person(store,job_id,saved["revision"],group["id"],payload.person_id)
        return describe(store,job_id)

    @router.post("/jobs/{job_id}/unclustered/undo")
    def undo_passage(job_id: str,payload: PassageUndo):
        from .models import SpeakerTurn
        from .reels import describe
        from .store import Conflict
        job = store.get(job_id)
        if job["revision"]!=payload.revision:
            raise Conflict("Episode changed; reload before undoing this passage")
        decisions = job.get("unclustered_decisions",[])
        decision = next((item for item in decisions if item["speaker_id"]==payload.speaker_id),None)
        turns = [turn for turn in job.get("speaker_turns",[]) if turn["speaker_id"]==payload.speaker_id]
        if not decision or len(turns)!=1 or any(turns[0][key]!=decision[key] for key in ("start_us","end_us")):
            raise Conflict("This passage was changed in speaker corrections; review its current timing")
        remaining = [turn for turn in job["speaker_turns"] if turn["speaker_id"]!=payload.speaker_id]
        remaining.append(SpeakerTurn(start_us=decision["start_us"],end_us=decision["end_us"]).model_dump())
        remaining.sort(key=lambda turn:(turn["start_us"],turn["end_us"],turn["id"]))
        store.edit(job_id,payload.revision,{"speakers":[g for g in job["speakers"] if g["id"]!=payload.speaker_id],
            "speaker_turns":remaining,"unclustered_decisions":[item for item in decisions if item!=decision]})
        return describe(store,job_id)

    @router.get("/people")
    def people(feed: str):
        return get_show_profile(store,feed)

    @router.post("/people")
    async def create_person(file: UploadFile,feed: str = Form(),name: str = Form(),
                            rights_confirmed: bool = Form()):
        data = await file.read(10*1024*1024+1)
        if len(data)>10*1024*1024:
            raise ValueError("Choose a portrait no larger than 10 MiB")
        add_person(store,feed,name,data,rights_confirmed)
        return get_show_profile(store,feed)

    @router.delete("/people/{person_id}")
    def delete_person(person_id: str,payload: PersonRemoval):
        remove_person(store,payload.feed,payload.revision,person_id)
        return get_show_profile(store,payload.feed)

    @router.get("/people/{person_id}/portrait")
    def portrait(person_id: str,feed: str):
        profile = get_show_profile(store,feed)
        person = next((person for person in profile["people"] if person["id"]==person_id),None)
        if not person:
            raise KeyError("Saved person not found")
        path = profile_dir(store,feed)/"assets"/person["portrait"]
        if not path.is_file() or file_hash(path)+".png"!=person["portrait"]:
            raise ValueError("Saved portrait is missing or changed; replace it in People")
        return FileResponse(path,media_type="image/png")

    @router.get("/artwork")
    def artwork(feed: str):
        from .show_artwork import artwork_bytes
        return Response(artwork_bytes(store,feed),media_type="image/png",
                        headers={"Cache-Control":"no-cache"})

    @router.post("/artwork/resolve")
    def resolve_icon(payload: FeedRequest):
        from .show_artwork import resolve_artwork
        return resolve_artwork(store,payload.url)

    return router
