"""Bounded vocabulary hints from already-approved identities and RSS metadata."""
import re
import unicodedata
from copy import deepcopy
from difflib import SequenceMatcher
from html.parser import HTMLParser

from .models import identifier


POLICY = "context-spelling-v1"
STOP = frozenset("""a an and are as at be been but by for from had has have he her him his
    how i if in into is it its me more my not of on or our she so than that the their
    them there these they this to up us was we were what when where which who why
    will with you your episode podcast listen listening subscribe show""".split())


class _Text(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []
        self.blocked = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.blocked += 1

    def handle_endtag(self, tag):
        if tag in ("script", "style") and self.blocked:
            self.blocked -= 1

    def handle_data(self, data):
        if not self.blocked:
            self.parts.append(data)


def metadata_text(job):
    episode = job.get("episode", {})
    reader = _Text()
    reader.feed((job.get("title", "") + ". " + episode.get("title", "") + ". "
                 + episode.get("description", ""))[:12000])
    return re.sub(r"https?://\S+|\S+@\S+", " ", " ".join(reader.parts))


def vocabulary(job, profile):
    names = [p["name"] for p in profile.get("people", []) if p.get("rights_confirmed")]
    names += [p["name"] for p in job.get("speakers", []) if p.get("confirmed") and p.get("name")]
    text = metadata_text(job)
    words = re.findall(r"(?<!\w)[^\W\d_][\w'-]{1,39}(?!\w)", unicodedata.normalize("NFKC", text))
    terms, seen = [], set()
    for candidate in names + [w for w in words if w.casefold() not in STOP]:
        value = " ".join(re.sub(r"[^\w '-]", " ", candidate).split())[:80]
        if not value or value.casefold() in seen:
            continue
        if len(", ".join(terms + [value]).encode("utf-8")) > 512:
            continue
        terms.append(value)
        seen.add(value.casefold())
        if len(terms) >= 48:
            break
    return ", ".join(terms)


WORD = re.compile(r"[^\W\d_]+(?:['-][^\W\d_]+)*")


def _sound(value):
    value = unicodedata.normalize("NFKD", value.casefold()).encode("ascii", "ignore").decode()
    value = re.sub(r"^wr", "r", value).replace("gh", "").replace("h", "")
    code = []
    previous = ""
    for letter in value[1:]:
        group = next((str(i) for i, letters in enumerate(
            ("", "bfpv", "cgjkqsxz", "dt", "l", "mn", "r")) if letter in letters), "")
        if group and group != previous:
            code.append(group)
        previous = group
    vowels = re.findall(r"[aeiouy]+", value.rstrip("e"))
    return value[:1] + "".join(code), vowels


def spelling_change(before, after, known=()):
    if not WORD.fullmatch(before) or not WORD.fullmatch(after):
        return False
    if before.casefold() in STOP or after.casefold() in STOP or min(len(before), len(after)) < 3:
        return False
    if before == after or SequenceMatcher(None, before.casefold(), after.casefold()).ratio() < .66:
        return False
    a_word, b_word = before.casefold(), after.casefold()
    if any(a_word == b_word + suffix or b_word == a_word + suffix for suffix in ("s", "es")):
        return False
    a, b = _sound(before), _sound(after)
    return a[0] == b[0] and (a[1] == b[1] or after in known)


def local_candidates(job, segments):
    words = sorted((word for segment in segments for word in segment.get("words", [])),
                   key=lambda word: word["start"])
    result, offset = [], 0
    for cue in job["cues"]:
        while offset < len(words) and (words[offset]["start"] + words[offset]["end"]) * 500_000 < cue["start_us"]:
            offset += 1
        inside, index = [], offset
        while index < len(words) and (words[index]["start"] + words[index]["end"]) * 500_000 < cue["end_us"]:
            word = words[index]
            tokens = WORD.findall(word["word"])
            if len(tokens) == 1:
                inside.append((tokens[0], word.get("probability", 0)))
            index += 1
        old = WORD.findall(cue["text"])
        matcher = SequenceMatcher(None, [w.casefold() for w in old],
                                  [w.casefold() for w, _ in inside], autojunk=False)
        for kind, a, b, c, d in matcher.get_opcodes():
            if kind == "replace" and b - a == d - c == 1 and inside[c][1] >= .9:
                result.append({"cue_id": cue["id"], "before": old[a], "after": inside[c][0],
                               "confidence": inside[c][1]})
    return result


def correct(job, proposals, *, eligible, source, known=()):
    value, rejected = deepcopy(job), []
    cues = {cue["id"]: cue for cue in value["cues"]}
    current = {}
    for proposal in proposals:
        cue = cues.get(proposal.get("cue_id"))
        before, after = proposal.get("before", ""), proposal.get("after", "")
        confidence = proposal.get("confidence")
        threshold = .98 if source == "GitHub Copilot" else .9
        valid = (cue and cue["id"] in eligible and isinstance(before, str) and isinstance(after, str)
                 and type(confidence) in (int, float) and threshold <= confidence <= 1
                 and spelling_change(before, after, known))
        matches = list(re.finditer(r"(?<!\w)" + re.escape(before) + r"(?!\w)", cue["text"])) if valid else []
        if len(matches) != 1:
            rejected.append({"cue_id": proposal.get("cue_id"), "reason": "Not a safe, unique spelling correction"})
            continue
        record = current.setdefault(cue["id"], {"id": identifier(), "cue_id": cue["id"],
                                    "before": cue["text"], "after": "", "edits": [], "status": "applied"})
        match = matches[0]
        cue["text"] = cue["text"][:match.start()] + after + cue["text"][match.end():]
        record["after"] = cue["text"]
        record["edits"].append({"before": before, "after": after, "source": source})
    if current:
        value.setdefault("transcript_corrections", []).extend(current.values())
    return value, rejected


def eligible_cues(job, raw):
    baseline, previous = {}, 0
    for segment in raw["segments"]:
        start = max(previous, round(segment["start"] * 1e6))
        end = min(job.get("duration_us", 2**63 - 1), round(segment["end"] * 1e6))
        if segment["text"].strip() and end > start:
            baseline[start, end] = segment["text"].strip()
            previous = end
    protected = {record["cue_id"] for record in job.get("transcript_corrections", [])
                 if record["status"] in ("reverted", "edited")}
    automatic = {record["cue_id"]: record["after"] for record in job.get("transcript_corrections", [])
                 if record["status"] == "applied"}
    return {cue["id"] for cue in job["cues"] if cue["id"] not in protected and
            cue["text"] == automatic.get(cue["id"], baseline.get((cue["start_us"], cue["end_us"])))}
