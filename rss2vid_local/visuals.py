import math
import re
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont, ImageFilter, ImageColor

from .models import Crop, Speaker, Visual, contrast, file_hash

FONT_DIR = Path(__file__).parent / "fonts"
SANS = FONT_DIR / "NotoSans-Regular.ttf"
SERIF = FONT_DIR / "NotoSerif-Regular.ttf"


def has_confirmed_visual(group: dict) -> bool:
    return bool(group.get("name") and group.get("confirmed") and group.get("portrait") and
                group.get("portrait_confirmed"))


def person_key(group: dict) -> str:
    return ("person:" + group["person_id"] if group.get("person_id") and has_confirmed_visual(group)
            else "group:" + group.get("id", ""))


def featured_people(job: dict, extra=()) -> list[str]:
    groups = {group["id"]: group for group in job.get("speakers", [])}
    # Legacy slots retain ordering only; a confirmed episode photo is the inclusion decision.
    requested = [*job.get("visual", {}).get("featured", []), *extra, *groups]
    selected, seen = [], set()
    for identity in requested:
        group = groups.get(identity, {})
        if not has_confirmed_visual(group):
            continue
        key = person_key(group)
        if key not in seen:
            selected.append(identity)
            seen.add(key)
    return selected


def validate_photo(path: Path, portrait: str):
    try:
        if not path.is_file() or file_hash(path) + ".png" != portrait:
            raise ValueError("Selected speaker photo is missing or changed; replace or remove its portrait.")
        with Image.open(path) as image:
            image.verify()
    except (OSError, Image.DecompressionBombError) as error:
        raise ValueError("Selected speaker photo is unreadable; replace or remove its portrait.") from error


def validate_scene_assets(content: dict, assets: Path):
    for slot in content["slots"]:
        validate_photo(assets / slot["portrait"], slot["portrait"])


def validate_assets(job: dict, directory: Path):
    visual = Visual(**job.get("visual", {}))
    groups = {group["id"]: group for group in job.get("speakers", [])}
    for identity in featured_people(job):
        group = groups.get(identity, {})
        portrait = group.get("portrait", "")
        if has_confirmed_visual(group):
            validate_photo(directory / "assets" / portrait, portrait)
    if job.get("visual"):
        job["visual"] = visual.model_dump()


def scene(job: dict, start: int, end: int) -> dict:
    from .voice_passages import effective_turns, active_items
    visual = Visual(**job.get("visual", {}))
    groups = {group["id"]: Speaker(**group).model_dump() for group in job.get("speakers", [])}
    featured = featured_people(job)
    featured_keys = [person_key(groups[identity]) for identity in featured]
    slots = []
    for identity in featured:
        group = groups[identity]
        slots.append({"name": group["name"], "portrait": group["portrait"],
                      "crop": Crop(**group["crop"]).model_dump(), "person_id": group["person_id"]})
    turns = [turn for turn in effective_turns(job)
             if turn["start_us"] < end and turn["end_us"] > start]
    decisions = active_items(job)
    overrides = [cue for cue in job["cues"] if cue["start_us"] < end and cue["end_us"] > start
                 and (cue.get("speaker_override") or (cue.get("speaker_warning") and not cue.get("speaker_id")
                     and not any(item["start_us"] < cue["end_us"] and item["end_us"] > cue["start_us"]
                                 for item in decisions)))]
    boundaries = sorted({start, end, *[max(start, min(end, time)) for item in turns + overrides
                                      for time in (item["start_us"], item["end_us"])]})
    activity = []
    for a, b in zip(boundaries, boundaries[1:]):
        current = [turn for turn in turns if turn["start_us"] < b and turn["end_us"] > a]
        corrections = [cue for cue in overrides if cue["start_us"] < b and cue["end_us"] > a]
        correction = next((cue for cue in corrections if cue.get("speaker_override")), None)
        if correction is not None:
            identities = {correction.get("speaker_id", "")}
        else:
            identities = {turn["speaker_id"] for turn in current}
            person_keys = {person_key(groups.get(identity, {"id": identity})) for identity in identities}
            grouped_overlap = len(identities) > 1 and len(person_keys) == 1 and all(
                groups.get(identity, {}).get("person_id") and has_confirmed_visual(groups[identity])
                for identity in identities)
            if len(person_keys) > 1 and not all(
                    turn.get("confirmed") for turn in current):
                identities = {""}
            if corrections and not grouped_overlap and not (current and all(turn.get("confirmed") for turn in current)):
                identities = {""}
        if "" in identities or any(not groups.get(identity, {}).get("confirmed") or
                                   not groups.get(identity, {}).get("name") for identity in identities):
            identities = set()
        active_keys = {person_key(groups[identity]) for identity in identities if identity in groups}
        active = [index for index, key in enumerate(featured_keys) if key in active_keys]
        guests = []
        if activity and activity[-1]["active"] == active and activity[-1]["guests"] == guests:
            activity[-1]["end_us"] = b - start
        else:
            activity.append({"start_us": a - start, "end_us": b - start, "active": active, "guests": guests})
    settings = visual.model_dump(exclude={"featured"})
    if not any(part["active"] for part in activity):
        settings["effect"] = "outline"
    font = SERIF if visual.preset == "margin_notes" else SANS
    return {"settings": settings, "slots": slots, "activity": activity,
            "font": file_hash(font), "title_font": file_hash(SANS if visual.preset == "margin_notes" else SERIF)}


def layout(scene: dict, width: int, height: int) -> dict:
    settings = scene["settings"]
    vertical = height > width
    notes = settings["preset"] == "margin_notes"
    scale = width / (1080 if vertical else 1920)
    count = len(scene["slots"])
    centers = {0: (), 1: (.5,), 2: (.3,.7), 3: (.2,.5,.8) if vertical else (.25,.5,.75)}.get(count, ())
    title = (width*.10, height*(.14 if vertical else .15), width*.80)
    title_bottom = height*.31
    cap = (width*.13, height*(.70 if vertical else .77), width*.74)
    caption_size = (54 if vertical else 48) if settings["caption_size"] == "standard" else (68 if vertical else 60)
    diameter = round((340 if count == 1 else 292 if count == 2 else 198)*scale) if vertical else round(
        (280 if count == 1 else 248)*scale)
    positions = [(width*f-diameter/2, height*(.38 if vertical else .37)) for f in centers]
    name_size = round((30 if vertical and count == 3 else 34)*scale)
    label_fraction = .24 if vertical and count == 3 else .36 if vertical else .22 if count == 3 else .30
    if notes:
        caption_size = (72 if vertical else 58) if settings["caption_size"] == "standard" else (86 if vertical else 72)
        if not vertical and 0 < count <= 3:
            diameter = round((292 if count == 1 else 162 if count == 2 else 126)*scale)
            positions = [(width*.12, height*f) for f in
                         {1:(.38,), 2:(.25,.57), 3:(.24,.46,.68)}[count]]
            title = (width*.34, height*.23, width*.57)
            title_bottom = height*.40
            cap = (width*.34, height*.46, width*.57)
            name_size = round((28 if count == 3 else 34)*scale)
            label_fraction = .24
        elif not vertical:
            title = (width*.10,height*.21,width*.80)
    if count > 3:
        name_size = round((24 if vertical else 28)*scale)
        top, bottom = height*.36, height*(.68 if vertical else .72)
        reserve = (18+64)*scale + name_size*2.6
        candidates = [(min(width*.80/columns-64*scale,
                           (bottom-top)/math.ceil(count/columns)-reserve),columns)
                      for columns in range(1,count+1)]
        diameter, columns = max(candidates,key=lambda item:item[0])
        diameter = round(diameter)
        if diameter < round(60*scale):
            raise ValueError("These confirmed photos cannot all fit legibly in the portrait safe area; "
                             "remove a photo explicitly rather than silently dropping a person.")
        rows = math.ceil(count/columns)
        cell_width, cell_height = width*.80/columns, (bottom-top)/rows
        positions = []
        for index in range(count):
            row, column = divmod(index,columns)
            row_count = min(columns,count-row*columns)
            positions.append((width/2+(column-(row_count-1)/2)*cell_width-diameter/2,
                              top+row*cell_height+32*scale))
        label_fraction = cell_width/width
    if not count:
        positions = []
        cap = (width*.13, height*.50, width*.74)
        title_bottom = height*.44
    boxes = [(round(x), round(y), diameter) for x, y in positions]
    labels = [{"left": round(x + diameter / 2 - width * label_fraction / 2),
               "y": round(y + diameter + 18*scale),
               "width": round(width * label_fraction),
               "height": round(name_size * 2.6), "size": name_size}
              for x, y in positions]
    from .media import wrapped
    for slot, label in zip(scene["slots"], labels):
        for size in range(label["size"], max(1, round(18*scale))-1, -1):
            font = ImageFont.truetype(str(SANS), size)
            text = wrapped(slot["name"] + " / speaking", font, round(label["width"]*.90))
            if len(text) <= 2 and max(font.getlength(line) for line in text) <= label["width"]*.90:
                label["size"] = size
                break
        else:
            raise ValueError("Speaker name exceeds its separate portrait-label safe area; shorten the display name.")
    foreground = "#ffffff" if contrast("#ffffff", settings["background"]) >= contrast("#000000", settings["background"]) else "#000000"
    return {"width": width, "height": height, "vertical": vertical, "notes": notes, "boxes": boxes,
            "labels": labels, "foreground": foreground, "scale": scale,
            "caption_x": round(cap[0]), "caption_y": round(cap[1]), "caption_width": round(cap[2]),
            "caption_size": round(caption_size * scale), "title": tuple(round(v) for v in title),
            "title_bottom": round(title_bottom),
            "guest": (round(width * (.15 if notes else .13)), round(height * (.68 if notes else .55 if vertical else .61)),
                      round(width * (.68 if notes else .74)), round(30 * scale)),
            "wave": (round(width * .13), round(height * (.88 if vertical else .93)),
                     round(width * .74), round(height * (.045 if vertical else .05)))}


def crop_portrait(path: Path, crop: dict, size: int) -> Image.Image:
    focal = Crop(**crop)
    with Image.open(path) as source:
        source = source.convert("RGB")
        edge = min(source.size) / focal.zoom
        left = (source.width - edge) * focal.x
        top = (source.height - edge) * focal.y
        return source.crop((left, top, left + edge, top + edge)).resize((size, size), Image.Resampling.LANCZOS)


def lines(text: str, font, width: int, maximum: int = 2) -> list[str]:
    from .media import wrapped
    result = wrapped(text, font, width)
    if len(result) > maximum:
        raise ValueError("Visual text exceeds its safe-area lines; shorten the title/name or edit the caption")
    return result


def label_lines(slot: dict, geometry: dict, speaking: bool) -> list[str]:
    text = slot["name"] + (" / speaking" if speaking else "")
    return lines(text, ImageFont.truetype(str(SANS), geometry["size"]), round(geometry["width"] * .90))


def draw_lines(draw, text: list[str], x: int, y: int, font, fill: str, centered=False):
    for index, line in enumerate(text):
        left = x - draw.textlength(line, font=font) / 2 if centered else x
        draw.text((round(left), round(y + index * font.size * 1.22)), line, font=font, fill=fill)


def title_layout(snap: dict, geometry: dict):
    from .media import wrapped
    notes, scale = geometry["notes"], geometry["scale"]
    text = snap["title"].upper() if notes else snap["title"]
    _, top, width = geometry["title"]
    initial = round((34 if geometry["vertical"] and notes else 26 if notes else 44) * scale)
    available = geometry["title_bottom"] - top
    for size in range(initial, max(1, round((20 if notes else 26)*scale))-1, -1):
        font = ImageFont.truetype(str(SANS if notes else SERIF), size)
        text_lines = wrapped(text,font,width)
        bottom = max(font.getbbox(line)[3] + round(i*size*1.22) for i,line in enumerate(text_lines))
        if bottom <= available and all(font.getlength(line) <= width for line in text_lines):
            return font,text_lines
    raise ValueError("Clip/episode title exceeds its separate header safe area; shorten the title, not caption text.")


def draw_episode_header(draw,snap,width,height,scale,foreground):
    if snap["output_id"] not in ("episode", "camera"):
        return width*.90
    from .catalog import header
    text = snap.get("episode_header") or header(snap)
    font = ImageFont.truetype(str(SANS),max(1,round(28*scale)))
    while font.getlength(text) > width*.46 and font.size > max(1,round(18*scale)):
        font = ImageFont.truetype(str(SANS),font.size-1)
    if font.getlength(text) > width*.46:
        raise ValueError("Episode date/number exceeds the measured header safe area.")
    draw.text((round(width*.90),round(height*.055)),text,font=font,fill=foreground,anchor="ra")
    return width*.90-font.getlength(text)


def plate_image(snap: dict, geometry: dict, assets: Path, logo: Path | None, at_us: int | None = None) -> Image.Image:
    content = snap["scene"]
    settings = content["settings"]
    bg, accent = settings["background"], settings["accent"]
    fg = geometry["foreground"]
    image = Image.new("RGB", (geometry["width"], geometry["height"]), bg)
    draw = ImageDraw.Draw(image)
    width, height, scale = geometry["width"], geometry["height"], geometry["scale"]
    small = ImageFont.truetype(str(SANS), round(28 * scale))
    show_y = round(height * (.06 if geometry["vertical"] else .055))
    show_x = round(width * .10)
    if logo:
        with Image.open(logo) as artwork:
            artwork = artwork.convert("RGBA")
            artwork.thumbnail((round(width * .08), round(height * .045)))
            image.paste(artwork, (show_x, show_y), artwork)
        show_x += round(width * .10)
    header_left = (draw_episode_header(draw,snap,width,height,scale,fg)
                   if not geometry["vertical"] and snap["output_id"] in ("episode", "camera") else None)
    show_width = header_left-show_x-width*.035 if header_left is not None else width*.65
    draw_lines(draw, lines(snap["brand"]["show"].upper(), small, round(show_width)),
               show_x, show_y, small, accent)
    if not geometry["vertical"] and snap["output_id"] not in ("episode", "camera"):
        draw.text((round(width*.77),show_y),"CLIP",font=small,fill=fg)
    tx, ty, tw = geometry["title"]
    title_font, title_lines = title_layout(snap, geometry)
    draw_lines(draw, title_lines, tx + (0 if geometry["notes"] else tw // 2),
               ty, title_font, fg, not geometry["notes"])
    if geometry["notes"]:
        if not geometry["vertical"]:
            if 0 < len(content["slots"]) <= 3:
                draw.line((round(width * .30), round(height * .21), round(width * .30), round(height * .82)),
                          fill=accent, width=max(1, round(scale)))
            draw.line((round(width * .08), round(height * .17), round(width * .92), round(height * .17)),
                      fill=accent, width=max(1, round(scale)))
        if len(content["slots"]) <= 3:
            draw.line((round(width * .15 if geometry["vertical"] else width * .34),
                       round(height * .83 if geometry["vertical"] else height * .70),
                       round(width * .21 if geometry["vertical"] else width * .39),
                       round(height * .83 if geometry["vertical"] else height * .70)),
                      fill=accent, width=max(2, round(5 * scale)))
    else:
        x, y, cw = geometry["caption_x"], geometry["caption_y"], geometry["caption_width"]
        draw.rectangle((x - round(width * .025), y - round(height * .02), x + cw + round(width * .025),
                        y + round(geometry["caption_size"] * 2.6)), fill="#000000" if fg == "#ffffff" else "#ffffff")
    state = next((part for part in content["activity"] if at_us is not None and
                  part["start_us"] <= at_us < part["end_us"]), {"active": [], "guests": []})
    for index, (slot, box, label) in enumerate(zip(content["slots"], geometry["boxes"], geometry["labels"])):
        x, y, size = box
        path = assets / slot["portrait"]
        if not path.is_file() or file_hash(path) + ".png" != slot["portrait"]:
            raise ValueError("Selected speaker photo is missing or changed; replace or remove its portrait.")
        portrait = crop_portrait(path, slot["crop"], size)
        mask = Image.new("L", (size, size), 255 if geometry["notes"] else 0)
        if not geometry["notes"]:
            ImageDraw.Draw(mask).ellipse((0, 0, size - 1, size - 1), fill=255)
        image.paste(portrait, (x, y), mask)
        if index in state["active"] and settings["effect"] == "soft_rim":
            glow = Image.new("RGBA", image.size)
            ink = ImageDraw.Draw(glow)
            glow_shape = ink.rectangle if geometry["notes"] else ink.ellipse
            opacity = round(110 * min(1, max(0, at_us - state["start_us"]) / 100000))
            glow_shape((x, y, x + size - 1, y + size - 1),
                       outline=(*ImageColor.getrgb(accent), opacity), width=max(1, round(8 * scale)))
            image = Image.alpha_composite(image.convert("RGBA"), glow.filter(
                ImageFilter.GaussianBlur(max(1, 7 * scale)))).convert("RGB")
        draw = ImageDraw.Draw(image)
        color = accent if index in state["active"] else fg
        border = max(1, round((6 if index in state["active"] else 1) * scale))
        shape = draw.rectangle if geometry["notes"] else draw.ellipse
        shape((x, y, x + size - 1, y + size - 1), outline=color, width=border)
        font = ImageFont.truetype(str(SANS), label["size"])
        draw_lines(draw, label_lines(slot, label, index in state["active"]),
                   label["left"] + label["width"] // 2, label["y"], font,
                   accent if index in state["active"] else fg, True)
    return image


def ass_color(value: str) -> str:
    return value[5:7] + value[3:5] + value[1:3]


def escaped(value: str) -> str:
    return value.replace("\\", "\\\\").replace("{", "\\{").replace("}", "\\}").replace("\n", "\\N")


def speaking_events(snap: dict, geometry: dict) -> list[str]:
    from .media import ass_time
    result = []
    accent = ass_color(snap["scene"]["settings"]["accent"])
    bg = ass_color(snap["scene"]["settings"]["background"])
    def event(part, text, layer=2):
        result.append(f"Dialogue: {layer},{ass_time(part['start_us'])},{ass_time(part['end_us'])},Default,,0,0,0,,{text}")
    for part in snap["scene"]["activity"]:
        for index in part["active"]:
            x, y, size = geometry["boxes"][index]
            half, k = size / 2, size * .2761424
            path = (f"m 0 0 l {size} 0 {size} {size} 0 {size} 0 0" if geometry["notes"] else
                    f"m {half} 0 b {half+k} 0 {size} {half-k} {size} {half} "
                    f"{size} {half+k} {half+k} {size} {half} {size} "
                    f"{half-k} {size} 0 {half+k} 0 {half} 0 {half-k} {half-k} 0 {half} 0")
            base = f"\\an7\\pos({x},{y})\\p1\\shad0\\1a&HFF&\\3c&H{accent}&"
            if snap["scene"]["settings"]["effect"] == "soft_rim":
                onset = min(100, max(1, round((part["end_us"] - part["start_us"]) / 1000)))
                event(part, "{" + base + f"\\bord{8*geometry['scale']}\\blur{7*geometry['scale']}\\3a&H88&\\fad({onset},0)" + "}" + path, 1)
            event(part, "{" + base + f"\\bord{5*geometry['scale']}\\blur0\\3a&H00&" + "}" + path)
            label = geometry["labels"][index]
            event(part, f"{{\\an7\\pos({label['left']},{label['y']})\\p1\\bord0\\shad0\\1c&H{bg}&}}"
                  f"m 0 0 l {label['width']} 0 {label['width']} {label['height']} 0 {label['height']} 0 0")
            text = "\n".join(label_lines(snap["scene"]["slots"][index], label, True))
            event(part, f"{{\\an8\\pos({label['left']+label['width']/2},{label['y']})\\fnNoto Sans"
                  f"\\fs{label['size']}\\bord0\\shad0\\1c&H{accent}&\\p0}}" + escaped(text), 3)
    return result
