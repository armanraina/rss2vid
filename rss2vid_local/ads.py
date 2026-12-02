"""Conservative, local suggestions for explicitly announced commercial/promotional breaks."""
import json
import re

from .models import digest
from .store import Conflict

ANNOUNCE = re.compile(r"\b(?:take|need|taking|going|quick|brief|short).{0,55}\b(?:ad|commercial|advertisement)s?\s+break\b", re.I)
RETURN = re.compile(r"\b(?:and\s+)?(?:we['’]re|we are)\s+back\b", re.I)
CTA = re.compile(r"\b(?:learn more at|follow us on|subscribe to|for more information.{0,30}visit|join me every|visit www)\b", re.I)


class BoundaryTimingError(ValueError):
    pass


def read_words(store, job):
    name = job.get("asr", {}).get("raw")
    if not name:
        return []
    from pathlib import Path
    if Path(name).name != name:
        raise ValueError("Invalid local word-timing file.")
    path = store.job_dir(job["id"]) / name
    if not path.is_file() or path.stat().st_size > 64 * 1024**2:
        raise BoundaryTimingError("Prepare local word timings before reviewing new ad cuts. Existing cuts can still be kept or undone.")
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as error:
        raise BoundaryTimingError("Local word timings are damaged. Existing cuts can still be undone; prepare timings before adding cuts.") from error
    result = []
    for segment in raw["segments"]:
        first = True
        for word in segment.get("words") or []:
            text = word["word"]
            start, end = round(word["start"] * 1e6), round(word["end"] * 1e6)
            if not first and text and not text[0].isspace() and result:
                result[-1]["text"] += text
                result[-1]["end_us"] = end
            elif text.strip():
                result.append({"text": text.strip(), "start_us": start, "end_us": end})
            first = False
    return result


def aligned_words(cue, words):
    selected = [w for w in words if cue["start_us"] <= (w["start_us"] + w["end_us"]) / 2 < cue["end_us"]]
    tokens = cue["text"].split()
    normalize = lambda text: re.sub(r"\W", "", text.casefold())
    from difflib import SequenceMatcher
    matcher = SequenceMatcher(a=[normalize(w["text"]) for w in selected], b=list(map(normalize, tokens)),
                              autojunk=False)
    result = []
    for kind, a, b, x, y in matcher.get_opcodes():
        if b - a != y - x or kind != "equal" and b - a != 1:
            raise BoundaryTimingError("Review the ad cut again: edited words cannot be aligned safely at this boundary.")
        result.extend({**w, "text": text} for w, text in zip(selected[a:b], tokens[x:y]))
    return result


def detect(job, words):
    from .voice_passages import effective_turns
    cues, result = job.get("cues", []), []
    groups = {g["id"]: g for g in job.get("speakers", [])}
    turns = effective_turns(job)
    main = {key for key, g in groups.items() if g.get("confirmed") and g.get("name") and not g.get("not_main")}
    announcements = {}
    for i, cue in enumerate(cues):
        prefix = cues[i-1]["text"] + " " if i else ""
        matches = list(ANNOUNCE.finditer(prefix + cue["text"]))
        if matches:
            announced = cues[i-1] if i and matches[-1].end() <= len(prefix) else cue
            if not RETURN.search(announced["text"]):
                announcements[announced["id"]] = announced
    announcements = list(announcements.values())
    previous_end = 0
    for returning in cues:
        match = RETURN.search(returning["text"])
        if not match:
            continue
        before = [c for c in announcements if previous_end <= c["start_us"] < returning["start_us"]
                  and returning["start_us"] - c["end_us"] <= 12 * 60_000_000]
        if not before:
            continue
        announcement = before[-1]
        text = " ".join(c["text"] for c in cues
                        if announcement["end_us"] <= c["start_us"] < returning["start_us"])
        text += " " + returning["text"][:match.start()]
        if len(CTA.findall(text)) < 2:
            continue
        if re.search(r"\b(?:play(?:ing)? (?:a |this |the )?clip|listen to (?:this |the )?clip|"
                     r"here(?:'s| is) (?:a |the )?clip)\b", text, re.I):
            continue
        other = [t for t in turns if t.get("speaker_id") not in main and
                 announcement["start_us"] < t["start_us"] < announcement["end_us"] + 45_000_000
                 and t["end_us"] - t["start_us"] >= 2_000_000
                 and any(h.get("speaker_id") in main and h["start_us"] < t["start_us"]
                         and h["end_us"] > t["start_us"] - 5_000_000 for h in turns)]
        if not other:
            continue
        onset = min(t["start_us"] for t in other)
        gaps = [b["start_us"] for a, b in zip(words, words[1:])
                if b["start_us"] - a["end_us"] >= 400_000 and abs(b["start_us"] - onset) <= 1_200_000]
        clauses = [b["start_us"] for a, b in zip(words, words[1:])
                   if re.search(r"[.!?…]$", a["text"]) and abs(b["start_us"] - onset) <= 1_200_000]
        edges = gaps or clauses or [w["start_us"] for w in words if abs(w["start_us"] - onset) <= 800_000]
        if not edges:
            continue
        start = min(edges, key=lambda t: abs(t - onset))
        aligned = aligned_words(returning, words)
        prefix = len(returning["text"][:match.start()].split())
        if prefix >= len(aligned):
            continue
        end = aligned[prefix]["start_us"]
        if not 10_000_000 <= end - start <= 12 * 60_000_000:
            continue
        if any(t.get("speaker_id") in main and
               min(end - 300_000, t["end_us"]) - max(start + 300_000, t["start_us"]) >= 250_000
               for t in turns):
            continue
        result.append({"id": digest([job["source_hash"], start, end])[:32],
                       "start_us": int(start), "end_us": int(end),
                       "reason": "Announced ad break, promotional calls to action and a voice change."})
        previous_end = end
    return result


def describe(store, job_id):
    job = store.get(job_id)
    selected = job.get("ad_review", {}).get("cuts", [])
    message = ""
    try:
        detected = detect(job, read_words(store, job)) if job["cues"] else []
    except BoundaryTimingError as error:
        detected, message = [], str(error)
    combined = {cut["id"]: cut for cut in [*detected, *selected]}
    return {"revision": job["revision"], "message": message, "candidates": [
        {key: cut[key] for key in ("id", "start_us", "end_us", "reason")} |
        {"remove": any(c["id"] == cut["id"] for c in selected)}
        for cut in sorted(combined.values(), key=lambda c: c["start_us"])]}


def choose(store, job_id, revision, candidate_id, remove):
    job = store.get(job_id)
    old = job.get("ad_review", {})
    if not remove and not any(c["id"] == candidate_id for c in old.get("cuts", [])):
        raise Conflict("This ad is already kept. Reload its current choice.")
    cuts = [c for c in old.get("cuts", []) if c["id"] != candidate_id]
    chapters = old.get("chapters", [])
    if remove:
        if len(cuts) >= 32:
            raise ValueError("Review at most 32 ad breaks in one episode.")
        words = read_words(store, job)
        candidate = next((c for c in detect(job, words) if c["id"] == candidate_id), None)
        if not candidate:
            raise Conflict("The suggested ad changed. Reload before reviewing this cut.")
        boundaries = []
        from .edit_timeline import kept_spans
        for cue in job["cues"]:
            kept = kept_spans(cue["start_us"], cue["end_us"], [candidate])
            if kept and kept != [(cue["start_us"], cue["end_us"])]:
                boundaries.append({"cue_id": cue["id"], "text": cue["text"], "words": aligned_words(cue, words)})
        cuts.append({**candidate, "boundary_words": boundaries})
        from .media import probe
        chapters = probe(store.job_dir(job_id) / job["source"], chapters=True).get("chapters", [])
    with store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        current = json.loads(db.execute("SELECT data FROM jobs WHERE id=?", (job_id,)).fetchone()["data"])
        if current["revision"] != revision or current["source_hash"] != job["source_hash"]:
            raise Conflict("The episode changed. Reload before reviewing this ad.")
        blocked = db.execute(
            "SELECT 1 FROM tasks WHERE job_id=? AND status IN ('queued','running') AND "
            "(kind IN ('download','transcribe','diarize','batch_render','batch_private') OR "
            "(kind='workflow' AND (status='queued' OR ? NOT IN ('preview','ready','held'))))",
            (job_id, current.get("workflow", {}).get("phase", ""))).fetchone()
        if blocked:
            raise Conflict("Wait for episode preparation before changing ad cuts.")
        current["revision"] += 1
        db.execute("UPDATE jobs SET data=? WHERE id=?", (json.dumps(current), job_id))
        db.execute("INSERT INTO ad_edits VALUES(?,?,?) ON CONFLICT(job_id,source_hash) DO UPDATE SET data=excluded.data",
                   (job_id, job["source_hash"], json.dumps({"cuts": cuts, "chapters": chapters})))
    return describe(store, job_id)
