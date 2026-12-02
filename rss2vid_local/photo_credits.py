"""Image provenance retained with shared people and immutable render snapshots."""
from pydantic import Field, field_validator

from .models import Contract


class PhotoCredit(Contract):
    title: str = Field(max_length=300)
    author: str = Field(default="", max_length=300)
    license: str = Field(max_length=80)
    source_url: str = Field(default="", max_length=4096)
    license_url: str = Field(default="", max_length=200)

    @field_validator("source_url", "license_url")
    @classmethod
    def public_link(cls, value):
        if value:
            from .intake import validate_url
            validate_url(value)
        return value

    @field_validator("title", "author", "license")
    @classmethod
    def plain_text(cls, value):
        if any(c in value for c in "<>\x00\r\n"):
            raise ValueError("Photo credits must be single-line plain text")
        return value


def person_credits(job, person):
    credits = dict(job.get("asset_credits", {}))
    if person.get("photo_credit"):
        credits[person["portrait"]] = PhotoCredit(**person["photo_credit"]).model_dump()
    return credits


def rendered_credits(job, snapshot):
    used = set()
    scene = snapshot.get("scene", {}) if snapshot.get("output_id") != "camera" else {}
    for group in scene.get("slots", []):
        if group.get("portrait"):
            used.add(group["portrait"])
    logo = snapshot.get("brand", {}).get("logo")
    if logo and snapshot.get("camera_style", {}).get("camera_logo",True):
        used.add(logo)
    return [{"asset":asset, **PhotoCredit(**credit).model_dump()}
            for asset,credit in sorted(job.get("asset_credits", {}).items()) if asset in used]


def credit_text(snapshot):
    lines = []
    for credit in snapshot.get("image_credits", []):
        if not credit.get("license_url"):
            continue
        parts = [credit["title"],credit["author"],credit["license"],
                 credit["source_url"],credit["license_url"]]
        lines.append(" | ".join(part for part in parts if part) + ". Image resized/cropped.")
    return "Photo credits:\n" + "\n".join(lines) if lines else ""
