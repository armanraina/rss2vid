"""Reversible source intervals; captions, chapters, picture and sound share this clock."""


def kept_spans(start, end, cuts):
    cursor, kept = start, []
    for cut in sorted(cuts, key=lambda c: c["start_us"]):
        a, b = max(start, cut["start_us"]), min(end, cut["end_us"])
        if a >= b or b <= cursor:
            continue
        if a > cursor:
            kept.append((cursor, a))
        cursor = max(cursor, b)
    if cursor < end:
        kept.append((cursor, end))
    return kept


def source_cues(cues, cuts):
    if not cuts:
        return cues
    result = []
    boundaries = {b["cue_id"]: b for cut in cuts for b in cut.get("boundary_words", [])}
    for cue in cues:
        kept = kept_spans(cue["start_us"], cue["end_us"], cuts)
        if kept == [(cue["start_us"], cue["end_us"])]:
            result.append(cue)
        elif kept:
            boundary = boundaries.get(cue["id"])
            if not boundary or boundary["text"] != cue["text"]:
                raise ValueError("Review the ad cut again: this boundary paragraph has changed.")
            for a, b in kept:
                words = [w for w in boundary["words"] if a <= (w["start_us"] + w["end_us"]) / 2 < b]
                if words:
                    result.append({**cue, "start_us": max(a, words[0]["start_us"]),
                                   "end_us": min(b, words[-1]["end_us"]),
                                   "text": " ".join(w["text"] for w in words)})
    return result


def output_cues(cues, kept):
    result, elapsed = [], 0
    for start, end in kept:
        for cue in cues:
            a, b = max(start, cue["start_us"]), min(end, cue["end_us"])
            if a < b:
                result.append({**cue, "start_us": elapsed + a - start, "end_us": elapsed + b - start})
        elapsed += end - start
    return result


def selected(job):
    return job.get("ad_review", {}).get("cuts", [])


def chapter_metadata(chapters, kept):
    text = ";FFMETADATA1\n"
    for chapter in chapters:
        mapped = output_cues([{"start_us": round(float(chapter["start_time"]) * 1e6),
                               "end_us": round(float(chapter["end_time"]) * 1e6)}], kept)
        if not mapped:
            continue
        title = chapter.get("tags", {}).get("title", "Chapter").replace("\r", " ").replace("\n", " ")
        for character in ("\\", "=", ";", "#"):
            title = title.replace(character, "\\" + character)
        text += (f"[CHAPTER]\nTIMEBASE=1/1000000\nSTART={mapped[0]['start_us']}\n"
                 f"END={mapped[-1]['end_us']}\ntitle={title}\n")
    return text
