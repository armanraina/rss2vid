import re
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont, ImageFilter, ImageColor

from .models import Crop, Speaker, Visual, contrast, file_hash

FONT_DIR = Path(__file__).parent / "fonts"
SANS = FONT_DIR / "NotoSans-Regular.ttf"
SERIF = FONT_DIR / "NotoSerif-Regular.ttf"


def validate_assets(job: dict, directory: Path):
    visual = Visual(**job.get("visual", {}))
    groups = {group["id"]: group for group in job.get("speakers", [])}
    if any(identity and identity not in groups for identity in visual.featured):
        raise ValueError("Featured portrait slot refers to a missing speaker; choose an existing group")
    for group in groups.values():
        portrait = group.get("portrait", "")
        if portrait:
            path = directory / "assets" / portrait
            if not path.is_file() or file_hash(path) + ".png" != portrait:
                raise ValueError("Speaker portrait is missing or changed; replace it explicitly")
    if job.get("visual"):
        job["visual"] = visual.model_dump()


def scene(job: dict, start: int, end: int) -> dict:
    visual = Visual(**job.get("visual", {}))
    groups = {group["id"]: Speaker(**group).model_dump() for group in job.get("speakers", [])}
    featured = visual.featured or [""]
    slots = []
    for identity in featured:
        group = groups.get(identity)
        named = bool(group and group["name"] and group["confirmed"])
        portrait = group["portrait"] if named and group["portrait_confirmed"] else ""
        label = group["name"] if named else group["label"] if group else "Unassigned"
        initials = "".join(word[0] for word in label.split()[:2]).upper() if named else "?"
        slots.append({"name": label, "initials": initials, "portrait": portrait,
                      **({"crop": Crop(**group["crop"]).model_dump()} if portrait else {})})
    turns = [turn for turn in job.get("speaker_turns", [])
             if turn["start_us"] < end and turn["end_us"] > start]
    overrides = [cue for cue in job["cues"] if cue["start_us"] < end and cue["end_us"] > start
                 and (cue.get("speaker_override") or (cue.get("speaker_warning") and not cue.get("speaker_id")))]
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
            if len(identities) > 1 and not all(turn.get("confirmed") for turn in current):
                identities = {""}
            if corrections and not (current and all(turn.get("confirmed") for turn in current)):
                identities = {""}
        if "" in identities or any(not groups.get(identity, {}).get("confirmed") or
                                   not groups.get(identity, {}).get("name") for identity in identities):
            identities = set()
        active = [index for index, identity in enumerate(featured) if identity and identity in identities]
        guests = sorted({groups[identity]["name"] for identity in identities if identity not in featured})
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
    if notes:
        diameter = round((248 if vertical else 162) * scale)
        positions = [(width * .28 - diameter / 2, height * .23),
                     (width * .66 - diameter / 2, height * .23)] if vertical else [
                         (width * .12, height * .25), (width * .12, height * .57)]
        cap = (width * (.15 if vertical else .34), height * (.515 if vertical else .37),
               width * (.68 if vertical else .59))
        title = (width * (.15 if vertical else .34), height * .45 if vertical else height * .23,
                 width * (.68 if vertical else .59))
        caption_size = (72 if vertical else 58) if settings["caption_size"] == "standard" else (86 if vertical else 72)
    else:
        diameter = round((292 if vertical else 248) * scale)
        positions = [(width * .33 - diameter / 2, height * (.38 if vertical else .37) - diameter / 2),
                     (width * .67 - diameter / 2, height * (.38 if vertical else .37) - diameter / 2)]
        cap = (width * .13, height * (.65 if vertical else .69), width * .74)
        title = (width * .10, height * (.20 if vertical else .14), width * .80)
        caption_size = (54 if vertical else 48) if settings["caption_size"] == "standard" else (68 if vertical else 60)
    name_size = round((34 if notes else 38) * scale)
    count = len(scene["slots"])
    if count == 1:
        diameter = round((292 if notes else 340) * scale)
        positions = ([(width*.5-diameter/2, height*.23)] if notes and vertical else
                     [(width*.13, height*.38)] if notes else
                     [(width*.5-diameter/2, height*.38-diameter/2)])
    elif count == 3:
        diameter = round((198 if vertical else 126 if notes else 248) * scale)
        positions = ([(width*f-diameter/2, height*.23 if notes else height*.38-diameter/2)
                      for f in (.2,.5,.8)] if vertical else
                     [(width*.13,height*f) for f in (.22,.43,.64)] if notes else
                     [(width*f-diameter/2,height*.37-diameter/2) for f in (.25,.5,.75)])
        name_size = round((28 if notes else 30 if vertical else 38) * scale)
    boxes = [(round(x), round(y), diameter) for x, y in positions]
    label_fraction = .2 if vertical and count == 3 else .36 if vertical else .22 if notes else .22 if count == 3 else .28
    labels = [{"left": round(x + diameter / 2 - width * label_fraction / 2),
               "y": round(y + diameter + height * (.016 if vertical else .025)),
               "width": round(width * label_fraction),
               "height": round(name_size * 2.6), "size": name_size}
              for x, y in positions]
    foreground = "#ffffff" if contrast("#ffffff", settings["background"]) >= contrast("#000000", settings["background"]) else "#000000"
    return {"width": width, "height": height, "vertical": vertical, "notes": notes, "boxes": boxes,
            "labels": labels, "foreground": foreground, "scale": scale,
            "caption_x": round(cap[0]), "caption_y": round(cap[1]), "caption_width": round(cap[2]),
            "caption_size": round(caption_size * scale), "title": tuple(round(v) for v in title),
            "guest": (round(width * (.15 if notes else .13)), round(height * (.68 if notes else .55 if vertical else .61)),
                      round(width * (.68 if notes else .74)), round(30 * scale)),
            "wave": (round(width * .13), round(height * (.76 if notes and vertical else .855 if notes else .775 if vertical else .90)),
                     round(width * .74), round(height * (.025 if vertical else .035)))}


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
    initial = round((26 if notes else 44) * scale)
    if not geometry["vertical"]:
        font = ImageFont.truetype(str(SANS if notes else SERIF), initial)
        return font, lines(text, font, width)
    bottom = geometry["caption_y"] if notes else min(y for _,y,_ in geometry["boxes"])
    available = bottom - top - round(24 * scale)
    for size in range(initial, max(1, round((20 if notes else 28)*scale))-1, -1):
        font = ImageFont.truetype(str(SANS if notes else SERIF), size)
        text_lines = wrapped(text,font,width)
        if len(text_lines)*size*1.22 <= available:
            return font,text_lines
    raise ValueError("Vertical clip/episode title exceeds its header region; shorten the title, not caption text.")


def plate_image(snap: dict, geometry: dict, assets: Path, logo: Path | None, at_us: int | None = None) -> Image.Image:
    content = snap["scene"]
    settings = content["settings"]
    bg, accent = settings["background"], settings["accent"]
    fg = geometry["foreground"]
    image = Image.new("RGB", (geometry["width"], geometry["height"]), bg)
    draw = ImageDraw.Draw(image)
    width, height, scale = geometry["width"], geometry["height"], geometry["scale"]
    small = ImageFont.truetype(str(SANS), round(28 * scale))
    show_y = round(height * (.17 if geometry["vertical"] else .075))
    show_x = round(width * .10)
    if logo:
        with Image.open(logo) as artwork:
            artwork = artwork.convert("RGBA")
            artwork.thumbnail((round(width * .08), round(height * .045)))
            image.paste(artwork, (show_x, show_y), artwork)
        show_x += round(width * .10)
    draw_lines(draw, lines(snap["brand"]["show"].upper(), small, round(width * .65)),
               show_x, show_y, small, accent)
    if not geometry["vertical"]:
        draw.text((round(width * .77), show_y), "EPISODE" if snap["output_id"] == "episode" else "CLIP",
                  font=small, fill=fg)
    tx, ty, tw = geometry["title"]
    title_font, title_lines = title_layout(snap, geometry)
    draw_lines(draw, title_lines, tx + (0 if geometry["notes"] else tw // 2),
               ty, title_font, fg, not geometry["notes"])
    if geometry["notes"]:
        if not geometry["vertical"]:
            draw.line((round(width * .30), round(height * .21), round(width * .30), round(height * .82)),
                      fill=accent, width=max(1, round(scale)))
            draw.line((round(width * .08), round(height * .17), round(width * .92), round(height * .17)),
                      fill=accent, width=max(1, round(scale)))
        draw.line((round(width * .15 if geometry["vertical"] else width * .34),
                   round(height * .72 if geometry["vertical"] else height * .64),
                   round(width * .21 if geometry["vertical"] else width * .39),
                   round(height * .72 if geometry["vertical"] else height * .64)),
                  fill=accent, width=max(2, round(5 * scale)))
    else:
        x, y, cw = geometry["caption_x"], geometry["caption_y"], geometry["caption_width"]
        draw.rectangle((x - round(width * .025), y - round(height * .02), x + cw + round(width * .025),
                        y + round(geometry["caption_size"] * 2.6)), fill="#000000" if fg == "#ffffff" else "#ffffff")
    state = next((part for part in content["activity"] if at_us is not None and
                  part["start_us"] <= at_us < part["end_us"]), {"active": [], "guests": []})
    for index, (slot, box, label) in enumerate(zip(content["slots"], geometry["boxes"], geometry["labels"])):
        x, y, size = box
        if slot["portrait"]:
            path = assets / slot["portrait"]
            if not path.is_file() or file_hash(path) + ".png" != slot["portrait"]:
                raise ValueError("Speaker portrait is missing or changed")
            portrait = crop_portrait(path, slot["crop"], size)
        else:
            portrait = Image.new("RGB", (size, size), bg)
            ink = ImageDraw.Draw(portrait)
            initials = ImageFont.truetype(str(SANS), round(size * .36))
            ink.text((size / 2, size / 2), slot["initials"], font=initials, fill=fg, anchor="mm")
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
    if state["guests"]:
        x, y, gw, gs = geometry["guest"]
        font = ImageFont.truetype(str(SANS), gs)
        draw_lines(draw, lines(" / ".join(state["guests"]) + " / speaking", font, gw),
                   x, y, font, accent)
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
        if part["guests"]:
            x, y, width, size = geometry["guest"]
            text = "\n".join(lines(" / ".join(part["guests"]) + " / speaking",
                                  ImageFont.truetype(str(SANS), size), width))
            event(part, f"{{\\an7\\pos({x},{y})\\fnNoto Sans\\fs{size}\\bord0\\shad0\\1c&H{accent}&}}" + escaped(text))
    return result
