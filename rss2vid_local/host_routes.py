"""Explicit per-show recurring-host permission; mount with hosts_router(store)."""
from fastapi import APIRouter
from pydantic import Field

from .models import Contract


class HostSettings(Contract):
    feed: str = Field(min_length=1, max_length=4000)
    revision: int = Field(ge=0)
    auto_reuse_hosts_enabled: bool
    voice_matching_enabled: bool | None = None
    recurring_hosts: list[str] | None = Field(default=None, max_length=100)


class HostSample(Contract):
    person_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    job_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    speaker_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    revision: int = Field(ge=0)


class HostSetup(Contract):
    feed: str = Field(min_length=1, max_length=4000)
    revision: int = Field(ge=0)
    consent: bool = False
    persist_consent: bool = False
    samples: list[HostSample] = Field(default_factory=list, max_length=10)


class HostComparison(Contract):
    revision: int = Field(ge=0)


class HostReferenceDeletion(Contract):
    feed: str = Field(min_length=1, max_length=4000)
    revision: int = Field(ge=0)


class FingerprintConsent(HostReferenceDeletion):
    enabled: bool


class HostRecognition(FingerprintConsent):
    restore_hosts: list[str] = Field(default_factory=list, max_length=100)


def hosts_router(store):
    from .profiles import get_show_profile
    from .voice_matching import set_host_settings
    router = APIRouter()

    @router.get("/api/shows/hosts")
    def settings(feed: str):
        profile = get_show_profile(store, feed)
        return {**profile, "auto_reuse_hosts_enabled":bool(profile.get("auto_reuse_hosts_enabled", False))}

    @router.post("/api/shows/hosts")
    def update(payload: HostSettings):
        return set_host_settings(store, payload.feed, payload.revision, payload.auto_reuse_hosts_enabled,
                                 recurring_hosts=payload.recurring_hosts,
                                 voice_matching_enabled=payload.voice_matching_enabled)

    @router.get("/api/shows/hosts/setup")
    def setup_status(feed: str):
        """Read reference validity and up to three human-confirmed choices per host; no audio work."""
        from .voice_matching import host_setup
        return host_setup(store, feed)

    @router.post("/api/shows/hosts/setup")
    def setup(payload: HostSetup):
        """Capture only selected consented examples once; show permissions already persist across episodes."""
        from .voice_matching import queue_host_setup
        return queue_host_setup(store, payload.feed, payload.revision,
                                [sample.model_dump() for sample in payload.samples], consent=payload.consent,
                                persist_consent=payload.persist_consent)

    @router.delete("/api/shows/hosts/references/{reference_id}")
    def delete_reference(reference_id: str, payload: HostReferenceDeletion):
        from .voice_matching import forget_reference, host_setup
        forget_reference(store, payload.feed, reference_id, revision=payload.revision)
        return host_setup(store, payload.feed)

    @router.post("/api/shows/hosts/fingerprint-consent")
    def fingerprint_consent(payload: FingerprintConsent):
        """Explicitly allow/revoke future human-assignment capture without changing the other opt-ins."""
        from .voice_matching import set_capture_consent
        return set_capture_consent(store, payload.feed, payload.revision, payload.enabled)

    @router.post("/api/shows/hosts/recognition")
    def recognition(payload: HostRecognition):
        """One explicit storage/use permission; automatically choose bounded confirmed host speech."""
        from .host_initialization import set_recognition
        return set_recognition(store, payload.feed, payload.revision, payload.enabled,
                               restore_hosts=payload.restore_hosts)

    @router.post("/api/jobs/{job_id}/hosts/compare")
    def compare(job_id: str, payload: HostComparison):
        """Queue at most 32 unresolved groups locally; never render, approve, or upload."""
        from .voice_matching import queue_host_comparison
        return queue_host_comparison(store, job_id, payload.revision)

    return router
