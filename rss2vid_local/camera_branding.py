"""Source-clock camera branding, separate from spoken caption sidecars."""
from collections import Counter

from PIL import Image, ImageDraw, ImageFont

from .visuals import SANS

DEFAULTS = dict.fromkeys(("camera_logo", "camera_names", "camera_titles", "camera_frame"), True)


def content(job, start, end, sync):
    from .voice_passages import effective_turns, effective_cues
    settings = {**DEFAULTS, **job.get("camera_style", {})}
    palette = job.get("settings_info", {}).get("values", job.get("visual", {}))
    settings.update(accent=palette.get("accent", job["brand"]["accent"]),
                    background=palette.get("background", "#101d27"),
                    opening_us=sync["start_us"], ending_us=sync["end_us"])
    groups = {g["id"]: g for g in job.get("speakers", [])}
    turns = [t for t in effective_turns(job) if t["start_us"] < end and t["end_us"] > start]
    overrides = [c for c in effective_cues(job) if c.get("speaker_override") and
                 c["start_us"] < end and c["end_us"] > start]
    changes = {start: [], end: []}
    for kind, intervals in (("turn", turns), ("override", overrides)):
        for index, item in enumerate(intervals):
            for at, entering in ((max(start, item["start_us"]), True), (min(end, item["end_us"]), False)):
                changes.setdefault(at, []).append((kind, index, item.get("speaker_id", ""), entering))
    boundaries = sorted(changes)
    active, explicit = Counter(), {}
    names = []
    for a, b in zip(boundaries, boundaries[1:]):
        for kind, index, identity, entering in changes[a]:
            if kind == "override":
                if entering:
                    explicit[index] = identity
                else:
                    explicit.pop(index)
            else:
                active[identity] += 1 if entering else -1
                if not active[identity]:
                    del active[identity]
        identities = {explicit[max(explicit)]} if explicit else set(active)
        selected = [groups.get(key, {}) for key in sorted(identities)]
        if not selected or any(not g.get("confirmed") or not g.get("name") or g.get("not_main")
                               for g in selected):
            continue
        people = {g.get("person_id") or g["id"] for g in selected}
        if len(people) != 1:
            continue
        name = selected[0]["name"]
        if names and names[-1]["name"] == name and names[-1]["end_us"] == a - start:
            names[-1]["end_us"] = b - start
        else:
            names.append({"start_us": a - start, "end_us": b - start, "name": name})
    settings["names"] = [dict(n, end_us=min(n["end_us"], n["start_us"] + 3_000_000))
                         for n in names if n["end_us"] - n["start_us"] >= 800_000]
    return settings


def plate(snap, width, height, logo):
    style = snap["camera_style"]
    image = Image.new("RGBA", (width, height))
    draw = ImageDraw.Draw(image)
    if style["camera_frame"]:
        margin = max(2, round(width * .018))
        draw.rounded_rectangle((margin, margin, width - margin, height - margin),
                               radius=round(height * .025), outline=style["accent"],
                               width=max(1, round(width / 640)))
    if style["camera_logo"] and logo:
        with Image.open(logo) as source:
            icon = source.convert("RGBA")
            icon.thumbnail((round(height * .10), round(height * .10)))
            x, y = round(width * .045), round(height * .055)
            draw.rounded_rectangle((x - 6, y - 6, x + icon.width + 6, y + icon.height + 6),
                                   radius=8, fill=style["background"])
            image.alpha_composite(icon, (x, y))
    if style["camera_titles"]:
        font = ImageFont.truetype(str(SANS), max(10, round(28 * width / 1920)))
        draw.text((round(width * .94), round(height * .055)), snap["episode_header"],
                  font=font, anchor="ra", fill="white", stroke_width=max(1, round(width / 960)),
                  stroke_fill="black")
    return image


def write_overlay(path, snap, width, height):
    from .media import ass_time, wrapped
    from .visuals import ass_color
    style = snap["camera_style"]
    size = max(12, round(width / 1920 * 38))
    header = (f"[Script Info]\nScriptType: v4.00+\nPlayResX: {width}\nPlayResY: {height}\nWrapStyle: 2\n"
              "\n[V4+ Styles]\nFormat: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, "
              "OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, "
              "Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
              f"Style: Brand,Noto Sans,{size},&H00FFFFFF,&H00FFFFFF,&H30{ass_color(style['background'])},"
              "&H80000000,0,0,0,0,100,100,0,0,3,7,0,7,0,0,0,1\n"
              "\n[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n")
    events = []

    def event(a, b, text, y, color="FFFFFF", *, font_size=None):
        a, b = max(0, a), min(snap["end_us"] - snap["start_us"], b)
        if b <= a:
            return
        text = text.replace("\\", "\\\\").replace("{", "\\{").replace("}", "\\}").replace("\n", "\\N")
        sizing = f"\\fs{font_size}" if font_size is not None else ""
        position = f"{{\\pos({round(width * .065)},{round(height * y)})\\1c&H{color}&{sizing}\\fad(180,180)}}"
        events.append(f"Dialogue: 2,{ass_time(a)},{ass_time(b)},Brand,,0,0,0,,{position}{text}")

    if style["camera_titles"]:
        from .title_fit import prepared
        fitted = prepared(snap,"camera",SANS,width)
        font,title_lines = fitted or (ImageFont.truetype(str(SANS),size),None)
        title = "\n".join(title_lines if title_lines is not None else wrapped(snap["title"],font,round(width*.76)))
        if len(title.splitlines()) > 3:
            raise ValueError("Camera title exceeds three safe-area lines; shorten the episode title")
        opening = style["opening_us"] - snap["start_us"]
        ending = style["ending_us"] - snap["start_us"]
        event(opening, opening + 3_500_000, title, .22,font_size=font.size if fitted else None)
        event(max(opening + 3_500_000, ending - 2_500_000), ending, snap["brand"]["show"], .22)
    if style["camera_names"]:
        for item in style["names"]:
            event(item["start_us"], item["end_us"], item["name"], .73, ass_color(style["accent"]))
    path.write_text(header + "\n".join(events), encoding="utf-8")
