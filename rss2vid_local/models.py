import hashlib
import json
import uuid
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


def identifier() -> str:
    return uuid.uuid4().hex


def digest(value: object) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                     separators=(",", ":")).encode()).hexdigest()


def file_hash(path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Cue(Contract):
    id: str = Field(default_factory=identifier, pattern=r"^[a-f0-9]{32}$")
    start_us: int = Field(ge=0, strict=True)
    end_us: int = Field(gt=0, strict=True)
    text: str = Field(min_length=1, max_length=2000)
    speaker: str = Field(default="", max_length=80)
    confirmed: bool = False
    warning: str = Field(default="", max_length=200)

    @model_validator(mode="after")
    def check(self):
        if self.end_us <= self.start_us:
            raise ValueError("Cue end must follow start")
        if self.speaker and not self.confirmed and not self.speaker.startswith("Speaker "):
            raise ValueError("Listen and confirm a speaker name before assigning it")
        return self


class Clip(Contract):
    id: str = Field(default_factory=identifier, pattern=r"^[a-f0-9]{32}$")
    start_us: int = Field(ge=0, strict=True)
    end_us: int = Field(gt=0, strict=True)
    title: str = Field(min_length=1, max_length=120)
    provenance: Literal["Manual", "Heuristic suggestion",
                        "Manual Copilot-assisted suggestion (unverified)"] = "Manual"
    rationale: str = Field(default="", max_length=500)
    selected: bool = False
    rejected: bool = False


class Brand(Contract):
    show: str = Field(default="Podcast", min_length=1, max_length=100)
    accent: str = Field(default="#b11f4b", pattern=r"^#[a-fA-F0-9]{6}$")
    logo: str = Field(default="", pattern=r"^(|[a-f0-9]{64}\.png)$")


class Edit(Contract):
    revision: int = Field(ge=0)
    title: str | None = Field(default=None, min_length=1, max_length=200)
    language: str | None = Field(default=None, pattern=r"^[a-z]{2,3}$")
    cues: list[Cue] | None = Field(default=None, max_length=20000)
    clips: list[Clip] | None = Field(default=None, max_length=100)
    brand: Brand | None = None


def validate_edit(cues: list[Cue], clips: list[Clip], duration: int):
    previous = 0
    ids = set()
    for cue in cues:
        if cue.id in ids:
            raise ValueError("Duplicate cue ID")
        ids.add(cue.id)
        if cue.start_us < previous:
            raise ValueError("Caption cues must be ordered without overlap")
        if cue.end_us > duration:
            raise ValueError("Caption exceeds source duration")
        previous = cue.end_us
    ids.clear()
    for clip in clips:
        if clip.id in ids:
            raise ValueError("Duplicate clip ID")
        ids.add(clip.id)
        if not 15_000_000 <= clip.end_us - clip.start_us <= 90_000_000:
            raise ValueError("Clips must be 15-90 seconds")
        if clip.end_us > duration:
            raise ValueError("Clip exceeds source duration")
        if clip.selected and clip.rejected:
            raise ValueError("A rejected clip cannot be selected")
