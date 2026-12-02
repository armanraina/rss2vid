"""Metadata-only hints and an indexed, read-only cross-episode guest queue."""
import json
import re

from .audio import show_key
from .transcript_context import metadata_text

_WORD = r"[A-Z\u00c0-\u00d6\u00d8-\u00de][^\W\d_]*(?:['\u2019-][^\W\d_]+)*"
_NAME = rf"{_WORD}(?:\s+{_WORD}){{1,4}}"
_ROLES = frozenset(("special guest musician councillor councilor mayor mp mla dr professor "
                    "chief senator premier minister journalist author activist").split())
_INTRO = re.compile(r"(?i:\b(?:with|featuring|guests?|speak to|chat to|talk to|we have|"
                    r"joined by|interviewing))\s+(" + _NAME + r")")
_LEADING = re.compile(r"(?i:^(?:special\s+guest|councillor|councilor|mayor|mp|mla|dr|"
                      r"professor|chief|senator|premier|minister|musician))\s+(" + _NAME + r")")
_ADDITIONAL = re.compile(r"(?i:\s*(?:,?\s*and|&|,)\s+)(" + _NAME + r")")


def suggested_name(job):
    text = metadata_text(job)
    confirmed = {g.get("name", "").casefold() for g in job.get("speakers", []) if g.get("confirmed")}
    candidates = {}

    def add(value):
        words = value.split()
        while words and words[0].casefold() in _ROLES:
            words.pop(0)
        name = " ".join(words)
        if 2 <= len(words) <= 3 and name.casefold() not in confirmed:
            candidates[name.casefold()] = name

    for pattern in (_INTRO, _LEADING):
        for match in pattern.finditer(text):
            add(match[1])
            following = _ADDITIONAL.match(text, match.end())
            while following:
                add(following[1])
                following = _ADDITIONAL.match(text, following.end())
    return next(iter(candidates.values())) if len(candidates) == 1 else ""


def project(job, readiness):
    from .readiness import likely_guest
    identity = likely_guest(job, readiness=readiness)
    item = next((item for item in readiness["unresolved"] if item["speaker_id"] == identity), None)
    return {**item,"name":suggested_name(job),"remaining":len(readiness["unresolved"])} if identity and item else None


def queue(store, feed, *, limit=50, offset=0):
    from .library import library
    episodes = library(store,feed)["episodes"]
    with store.connection() as db:
        where = "feed_key=? AND json_type(data,'$.guest')='object'"
        rows = db.execute(f"SELECT job_id,title,json_extract(data,'$.guest') AS guest "
                          f"FROM episode_status WHERE {where}", (show_key(feed),)).fetchall()
    by_id = {row["job_id"]:row for row in rows}
    selected = [by_id[episode["job_id"]] for episode in episodes if episode["job_id"] in by_id]
    return {"items":[{"job_id":row["job_id"],"title":row["title"],**json.loads(row["guest"])}
                     for row in selected[offset:offset+limit]],
            "total":len(selected),"offset":offset,"has_more":offset+limit<len(selected)}
