"""Source-clock camera branding, separate from spoken caption sidecars."""
from collections import Counter

from PIL import Image, ImageDraw, ImageFont

from .visuals import SANS

DEFAULTS = dict.fromkeys(("camera_logo", "camera_names", "camera_titles", "camera_frame"), True)


def speech_intervals(job, source_start, source_end):
    from .voice_passages import effective_turns, effective_cues
    groups = {g["id"]: g for g in job.get("speakers", [])}
    turns = [t for t in effective_turns(job) if t["start_us"] < source_end and t["end_us"] > source_start]
    overrides = [c for c in effective_cues(job) if c.get("speaker_override") and
                 c["start_us"] < source_end and c["end_us"] > source_start]
    changes = {source_start: [], source_end: []}
    for kind, intervals in (("turn", turns), ("override", overrides)):
        for index, item in enumerate(intervals):
            for at, entering in ((max(source_start, item["start_us"]), True), (min(source_end, item["end_us"]), False)):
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
        person_id = next(iter(people))
        if names and names[-1]["person_id"] == person_id and names[-1]["end_us"] == a:
            names[-1]["end_us"] = b
        else:
            names.append({"start_us": a, "end_us": b, "name": name, "person_id":person_id})
    return names


def content(job, start, end, sync):
    settings = {**DEFAULTS, **job.get("camera_style", {})}
    palette = job.get("settings_info", {}).get("values", job.get("visual", {}))
    settings.update(accent=palette.get("accent", job["brand"]["accent"]),
                    background=palette.get("background", "#101d27"),
                    opening_us=sync["start_us"], ending_us=sync["end_us"])
    source_start, source_end = sync["start_us"], sync["end_us"]
    names = speech_intervals(job,source_start,source_end)
    spans = sync.get("spans") or [{"start_us":source_start,"end_us":source_end}]
    names = sorted(({**item,"start_us":max(item["start_us"],span["start_us"]),
                     "end_us":min(item["end_us"],span["end_us"])}
                    for item in names for span in spans
                    if item["start_us"]<span["end_us"] and item["end_us"]>span["start_us"]),
                   key=lambda item:item["start_us"])
    last_spoke, introduced, pending, scheduled = {}, set(), set(), []
    for item in names:
        person = item["person_id"]
        if person not in introduced or item["start_us"]-last_spoke[person]>=180_000_000:
            pending.add(person)
        if person in pending and item["end_us"]-item["start_us"]>=800_000:
            scheduled.append({**item,"end_us":min(source_end,item["start_us"]+3_500_000)})
            introduced.add(person)
            pending.discard(person)
        last_spoke[person] = item["end_us"]
    settings["names_policy"] = "person-introductions-v1"
    settings["names"] = [{**item,"start_us":max(start,item["start_us"])-start,
                          "end_us":min(end,item["end_us"])-start} for item in scheduled
                         if item["start_us"]<end and item["end_us"]>start]
    from .camera_name_positions import positioned
    for original,item in zip((item for item in scheduled if item["start_us"]<end and item["end_us"]>start),
                             settings["names"],strict=True):
        position=positioned(job,original,start,end)
        if position:
            item["position"]=position
            item["end_us"]=min(item["end_us"],position["end_us"])
    settings["names"]=[item for item in settings["names"] if item["start_us"]<item["end_us"]]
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

    def event(a, b, text, y, color="FFFFFF", *, font_size=None,x=None,moving=None,fade=(180,180)):
        a, b = max(0, a), min(snap["end_us"] - snap["start_us"], b)
        if b <= a:
            return
        text = text.replace("\\", "\\\\").replace("{", "\\{").replace("}", "\\}").replace("\n", "\\N")
        sizing = f"\\fs{font_size}" if font_size is not None else ""
        placement=(f"\\move({','.join(str(round(v)) for v in moving)})" if moving else
                   f"\\pos({round(width*.065) if x is None else round(x)},{round(height*y)})")
        position = f"{{{placement}\\1c&H{color}&{sizing}\\fad({fade[0]},{fade[1]})}}"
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
        for index,item in enumerate(style["names"]):
            position=item.get("position")
            if position:
                ratio=min(width/position["width"],height/position["height"])
                fit_w,fit_h=position["width"]*ratio,position["height"]*ratio
                left,top=(width-fit_w)/2,(height-fit_h)/2
                font=ImageFont.truetype(str(SANS),size)
                while font.size>1 and any(font.getlength(word)>width*.27 for word in item["name"].split()):
                    font=ImageFont.truetype(str(SANS),font.size-1)
                lines=wrapped(item["name"],font,round(width*.27))
                text="\n".join(lines)
                text_w=max(font.getlength(line) for line in lines)+18
                text_h=len(lines)*(font.size+5)+18
                def coordinates(point):
                    x,y,w,h=point["rect"]
                    cx=left+(x+w/2)*fit_w
                    cy=top+(y+h)*fit_h+height*.018
                    return (max(width*.04,min(width*.96-text_w,cx-text_w/2)),
                            max(height*.12,min(height*.77-text_h,cy)))
                points=position["points"]
                for number,(a,b) in enumerate(zip(points,points[1:])):
                    if b["time_us"]<=a["time_us"]:
                        continue
                    x1,y1=coordinates(a)
                    x2,y2=coordinates(b)
                    event(a["time_us"],b["time_us"],text,0,ass_color(style["accent"]),
                          moving=(x1,y1,x2,y2),font_size=font.size,fade=(180 if number==0 else 0,
                                                                   180 if number==len(points)-2 else 0))
                continue
            ending = item["end_us"]
            if style.get("names_policy")=="person-introductions-v1":
                following = next((value for value in style["names"][index+1:]
                                  if not value.get("position")),None)
                if not item.get("position") and following:
                    ending = min(ending,following["start_us"])
            event(item["start_us"], ending, item["name"], .73, ass_color(style["accent"]))
    path.write_text(header + "\n".join(events), encoding="utf-8")
