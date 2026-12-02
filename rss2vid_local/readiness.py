"""Pure speaker readiness shared by manual preparation and batch publishing.

Substantial means 5% of the recording, clamped to 6–30 seconds: short clips
remain reviewable without allowing a half-minute guest to disappear in a long
episode. This reads timing and explicit confirmations only; it performs no
analysis, changes no jobs, and never invalidates existing exports.
"""
import re
from bisect import bisect_right


class SpeakerHold(ValueError):
    def __init__(self, readiness):
        self.readiness = readiness
        super().__init__("Speaker review required: " + "; ".join(readiness["reasons"]))


def _union(spans):
    merged = []
    for start, end in sorted(spans):
        if end <= start:
            continue
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
        else:
            merged.append((start, end))
    return merged


def _uncovered(spans, covered, covered_ends):
    for start, end in _union(spans):
        cursor = start
        index = bisect_right(covered_ends, start)
        while index < len(covered) and covered[index][0] < end:
            left, right = covered[index]
            if cursor < left:
                yield cursor, min(left, end)
            cursor = max(cursor, right)
            if cursor >= end:
                break
            index += 1
        if cursor < end:
            yield cursor, end


def _speech_spans(job):
    from .voice_passages import effective_turns, effective_cues
    duration = max(0, int(job.get("duration_us", 0)))
    groups = {g["id"]: g for g in job.get("speakers", [])}
    by_id, covered = {}, []
    for turn in effective_turns(job):
        span = (max(0, turn["start_us"]), min(duration, turn["end_us"]))
        identity = turn.get("speaker_id", "")
        identity = identity if identity in groups else ""
        by_id.setdefault(identity, []).append(span)
        covered.append(span)
    covered = _union(covered)
    covered_ends = [end for _, end in covered]
    cue_spans = {}
    for cue in effective_cues(job):
        if re.fullmatch(r"\s*\[(music|silence|noise|applause)\]\s*", cue.get("text", ""), re.I):
            continue
        # Without turn coverage, only an explicit group link can resolve speech.
        identity = cue.get("speaker_id", "")
        identity = identity if identity in groups else ""
        cue_spans.setdefault(identity, []).append((max(0, cue["start_us"]), min(duration, cue["end_us"])))
    # Union duplicate/overlapping captions before subtraction; bisect directly to
    # intersecting coverage instead of rescanning every turn for every caption.
    for identity, spans in cue_spans.items():
        by_id.setdefault(identity, []).extend(_uncovered(spans, covered, covered_ends))
    return by_id


def editorial_non_main(job):
    cues = sorted(job.get("cues", []), key=lambda cue:cue["start_us"])
    start, segments = None, []
    for cue in cues:
        text = cue.get("text", "").strip()
        if re.search(r"\bwe (?:do )?need to take an? (?:ad|commercial) break\b", text, re.I):
            start = cue["end_us"]
        elif start is not None and cue["start_us"]-start < 45_000_000 and re.search(
                r"\btake a (?:quick|short) break\b", text, re.I):
            start = cue["end_us"]
        elif start is not None and re.match(r"^(?:and )?(?:we['’]re|we are|welcome) back\b", text, re.I):
            if 0 < cue["start_us"]-start <= 360_000_000:
                segments.append((start, cue["start_us"]))
            start = None
    if not segments:
        return set()
    covered = _union(segments)
    ends = [end for _,end in covered]
    return {identity for identity,spans in _speech_spans(job).items()
            if identity and spans and not list(_uncovered(spans, covered, ends))}


def unclustered_spans(job):
    return _union(_speech_spans(job).get("", []))


def review_passages(spans):
    passages = []
    for start, end in spans:
        while start < end:
            stop = min(end, start + 12_000_000)
            passages.append({"start_us":start, "end_us":stop})
            start = stop
    return passages


def guest_root(groups, identity):
    group = groups.get(identity, {})
    target = group.get("same_voice_as", "")
    root = groups.get(target, {})
    protected = ("name", "confirmed", "person_id", "not_main", "portrait")
    if (target and target != identity and root and not root.get("same_voice_as") and
            not any(group.get(key) or root.get(key) for key in protected)):
        return target
    return ""


def speaker_readiness(job):
    """Resolve only confirmed photos or explicit photo-less editorial exclusions."""
    duration = max(0, int(job.get("duration_us", 0)))
    threshold = max(6_000_000, min(30_000_000, duration // 20))
    groups = {g["id"]: g for g in job.get("speakers", [])}
    by_id = _speech_spans(job)
    for identity in list(by_id):
        target = guest_root(groups, identity)
        if target:
            by_id.setdefault(target, []).extend(by_id.pop(identity))
    unresolved = []
    for identity, spans in by_id.items():
        total = sum(end - start for start, end in _union(spans))
        group = groups.get(identity, {})
        if total < threshold and not group.get("review_required"):
            continue
        photo = bool(group.get("portrait") and group.get("portrait_confirmed"))
        confirmed = bool(group.get("name") and group.get("confirmed") and photo)
        if confirmed or (group.get("not_main") and not photo):
            continue
        reason = ("Unclustered speech needs review" if not identity else
                  "Confirm this voice's person and photo, or explicitly exclude it without a photo")
        unresolved.append({"speaker_id": identity, "label": group.get("label", "Unknown / unclustered"),
                           "total_us": total, "reason": reason})
    unresolved.sort(key=lambda item: (-item["total_us"], item["speaker_id"]))
    reasons = [f"{item['label']}: {item['reason']}" for item in unresolved]
    return {"ready": not unresolved, "unresolved": unresolved, "reasons": reasons,
            "unclustered_passages":review_passages(_union(by_id.get("", []))),
            "substantial_us": threshold,
            "threshold_reason": "5% of duration, with a 6-second floor and 30-second ceiling"}


def likely_guest(job, *, readiness=None):
    groups = {g["id"]:g for g in job.get("speakers", [])}
    state = readiness if readiness is not None else speaker_readiness(job)
    return next((item["speaker_id"] for item in state["unresolved"]
                 if item["speaker_id"] in groups and item["total_us"] >= state["substantial_us"]
                 and not any(groups[item["speaker_id"]].get(key)
                             for key in ("confirmed","person_id","name","not_main","same_voice_as"))), "")
