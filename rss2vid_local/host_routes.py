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

    return router
