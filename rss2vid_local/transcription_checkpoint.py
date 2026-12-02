"""Atomic ASR progress, separate from the editable episode and immutable render outputs."""
import json
import os

from .models import digest


def load(path, key, progress):
    if not path.is_file():
        return None
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(value,dict):
            raise ValueError("Invalid checkpoint")
        checksum = value.pop("checksum")
        if digest(value)!=checksum or not isinstance(value["segments"],list) or not isinstance(value["cues"],list):
            raise ValueError("Invalid checkpoint")
        if not isinstance(value["complete"],bool) or not isinstance(value["until_us"],int) or value["until_us"]<0:
            raise ValueError("Invalid checkpoint")
    except (ValueError,TypeError,KeyError) as error:
        raise ValueError("Saved transcription checkpoint is corrupt. Clear asr-checkpoint.json "
                         "in this episode's folder and retry.") from error
    if value["key"]!=key:
        progress(0,"Transcription context changed; starting a new checkpoint")
        return None
    return value


def save(path, key, language, segments, cues, *, complete=False):
    until = round(segments[-1]["end"]*1e6) if segments else 0
    value = {"key":key,"language":language,"segments":segments,"cues":cues,
             "until_us":until,"complete":complete}
    partial = path.with_suffix(".partial")
    with partial.open("w",encoding="utf-8") as output:
        json.dump({**value,"checksum":digest(value)},output,ensure_ascii=False)
        output.flush()
        os.fsync(output.fileno())
    partial.replace(path)
    return until
