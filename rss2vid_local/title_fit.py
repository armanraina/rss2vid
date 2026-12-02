"""Fit title headers before enqueueing, without shortening the title's metadata."""
import unicodedata

from PIL import ImageFont

from .media import FONT, wrapped


def wrap_title(text, font, width):
    lines, line = [],""
    for word in text.split():
        candidate = f"{line} {word}".strip()
        if line and font.getlength(candidate)>width:
            lines.append(line)
            line = ""
        if font.getlength(word)<=width:
            line = f"{line} {word}".strip()
            continue
        clusters = []
        for character in word:
            if clusters and (unicodedata.combining(character) or character in ("\ufe0e","\ufe0f","\u200d")
                             or clusters[-1].endswith("\u200d")):
                clusters[-1] += character
            else:
                clusters.append(character)
        for cluster in clusters:
            if line and font.getlength(line+cluster)>width:
                lines.append(line)
                line = ""
            line += cluster
    if line:
        lines.append(line)
    return lines


def fit(text, font_path, initial, minimum, width, height, *, maximum=None, break_words=False):
    if not text.strip():
        raise ValueError("Enter an episode or Reel title before rendering")
    for size in range(initial,minimum-1,-1):
        font = ImageFont.truetype(str(font_path),size)
        if not break_words and any(font.getlength(word)>width for word in text.split()):
            continue
        lines = wrap_title(text,font,width) if break_words else wrapped(text,font,width)
        bottom = max(font.getbbox(line)[3]+round(i*size*1.22) for i,line in enumerate(lines))
        if bottom<=height and (maximum is None or len(lines)<=maximum) and all(
                font.getlength(line)<=width for line in lines):
            return font,lines
    return None


def scene_options(snap, geometry):
    from .visuals import SANS, SERIF
    notes,scale = geometry["notes"],geometry["scale"]
    return {"text":snap["title"].upper() if notes else snap["title"],
            "font_path":SANS if notes else SERIF,
            "initial":round((34 if geometry["vertical"] and notes else 26 if notes else 44)*scale),
            "minimum":max(1,round((20 if notes else 26)*scale)),
            "width":geometry["title"][2],"height":geometry["title_bottom"]-geometry["title"][1]}


def prepared(snap, kind, font_path, width):
    value = snap.get("title_fit",{}).get(kind)
    if value is None:
        return None
    font = ImageFont.truetype(str(font_path),max(1,int(value["size"]*width/value["width"])))
    return font,value["lines"]


def prepare(snap):
    from .visuals import SANS, layout
    vertical = snap["output_id"] not in ("episode","camera")
    width,height = (1080,1920) if vertical else (1920,1080)
    if "scene" in snap:
        options = scene_options(snap,layout(snap["scene"],width,height))
    else:
        size = round(width*(.042 if vertical else .033))
        options = {"text":snap["title"],"font_path":FONT,"initial":size,"minimum":size,
                   "width":round(width*.8),"height":round(height*.28),"maximum":3}
    regions = {"plate":options}
    if snap.get("camera_style",{}).get("camera_titles"):
        size = max(12,round(width/1920*38))
        regions["camera"] = {"text":snap["title"],"font_path":SANS,"initial":size,"minimum":size,
                             "width":round(width*.76),"height":round(size*3*1.22),"maximum":3}
    result = {}
    for kind,region in regions.items():
        if fit(**region):
            continue
        fallback = {**region,"minimum":18,"break_words":True,
                    "width":int(region["width"]*.98),"height":region["height"]-3}
        fitted = fit(**fallback)
        if fitted is None:
            raise ValueError("Title cannot fit its safe area. Use a shorter display title before rendering.")
        font,lines = fitted
        result[kind] = {"size":font.size,"width":width,"lines":lines}
    return result
