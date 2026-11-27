import hashlib
import json
import re
import uuid
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator, field_validator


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

    @field_validator("text", "title", "show", "speaker", "name", check_fields=False)
    @classmethod
    def printable(cls, value):
        if value is None:
            return value
        if any(ord(c) < 32 and c not in "\n\t" for c in value):
            raise ValueError("Text contains unsupported control characters")
        return value.strip()


class Cue(Contract):
    id: str = Field(default_factory=identifier, pattern=r"^[a-f0-9]{32}$")
    start_us: int = Field(ge=0, strict=True)
    end_us: int = Field(gt=0, strict=True)
    text: str = Field(min_length=1, max_length=2000)
    speaker: str = Field(default="", max_length=80)
    confirmed: bool = False
    warning: str = Field(default="", max_length=200)
    speaker_id: str = Field(default="", pattern=r"^(|[a-f0-9]{32})$")
    speaker_override: bool = False
    speaker_warning: str = Field(default="", max_length=200)

    @model_validator(mode="after")
    def check(self):
        if not self.text.strip():
            raise ValueError("Caption must contain text")
        if self.end_us <= self.start_us:
            raise ValueError("Cue end must follow start")
        if self.speaker.casefold() == "unknown":
            self.speaker = ""
        if self.speaker and not self.confirmed and not re.fullmatch(r"Speaker [0-9]+", self.speaker):
            raise ValueError("Listen and confirm a speaker name before assigning it")
        return self


class Speaker(Contract):
    id: str = Field(pattern=r"^[a-f0-9]{32}$")
    label: str = Field(pattern=r"^Speaker [0-9]+$")
    name: str = Field(default="", max_length=80)
    confirmed: bool = False

    @model_validator(mode="after")
    def check(self):
        if self.name.casefold() == "unknown":
            self.name = ""
        if self.name and not self.confirmed:
            raise ValueError("Listen and confirm a speaker name once for this group")
        if not self.name:
            self.confirmed = False
        return self


class SpeakerTurn(Contract):
    id: str = Field(default_factory=identifier, pattern=r"^[a-f0-9]{32}$")
    start_us: int = Field(ge=0, strict=True)
    end_us: int = Field(gt=0, strict=True)
    speaker_id: str = Field(default="", pattern=r"^(|[a-f0-9]{32})$")

    @model_validator(mode="after")
    def check(self):
        if self.end_us <= self.start_us:
            raise ValueError("Speaker turn end must follow start")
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

    @field_validator("title")
    @classmethod
    def nonempty(cls, value):
        if not value:
            raise ValueError("Clip title must contain text")
        return value


class Brand(Contract):
    show: str = Field(default="Podcast", min_length=1, max_length=100)
    accent: str = Field(default="#b11f4b", pattern=r"^#[a-fA-F0-9]{6}$")
    logo: str = Field(default="", pattern=r"^(|[a-f0-9]{64}\.png)$")

    @field_validator("show")
    @classmethod
    def nonempty(cls, value):
        if not value:
            raise ValueError("Show name must contain text")
        return value


class Edit(Contract):
    revision: int = Field(ge=0)
    title: str | None = Field(default=None, min_length=1, max_length=200)
    language: str | None = Field(default=None, pattern=r"^[a-z]{2,3}$")
    cues: list[Cue] | None = Field(default=None, max_length=20000)
    clips: list[Clip] | None = Field(default=None, max_length=100)
    brand: Brand | None = None
    speakers: list[Speaker] | None = Field(default=None, max_length=100)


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
