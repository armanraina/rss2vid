import base64
import io
import json
import re
from pathlib import Path

from PIL import Image, ImageOps, UnidentifiedImageError

from .models import file_hash, identifier


def cover_image(data: bytes) -> Image.Image:
    if len(data)>10*1024*1024:
        raise ValueError("Cover artwork exceeds 10 MiB; the manual accent remains available.")
    try:
        with Image.open(io.BytesIO(data)) as source:
            if source.format not in ("PNG","JPEG") or source.width*source.height>16_000_000:
                raise ValueError("Cover must be PNG/JPEG at most 16 megapixels.")
            source.load()
            image=ImageOps.exif_transpose(source).convert("RGBA")
            image.thumbnail((256,256),Image.Resampling.LANCZOS)
            image.info.clear()
            return image
    except (UnidentifiedImageError,Image.DecompressionBombError,OSError) as error:
        raise ValueError("Cover artwork is unreadable; the manual accent remains available.") from error


def palette(image: Image.Image) -> list[str]:
    pixels=image.convert("RGBA").tobytes()
    visible=[tuple(pixels[index:index+3]) for index in range(0,len(pixels),4) if pixels[index+3]>=128]
    if not visible:
        return []
    colors=Image.new("RGB",(len(visible),1))
    colors.putdata(visible)
    quantized=colors.quantize(colors=12,method=Image.Quantize.MEDIANCUT,dither=Image.Dither.NONE)
    lookup=quantized.getpalette()
    candidates=sorted(((count,tuple(lookup[index*3:index*3+3]))
                       for count,index in quantized.getcolors()),key=lambda value:(-value[0],value[1]))
    selected=[]
    for count,color in candidates:
        if count<max(1,len(visible)*.02):
            continue
        if all(sum((a-b)**2 for a,b in zip(color,other))>=48**2 for other in selected):
            selected.append(color)
        if len(selected)==6:
            break
    return ["#"+"".join(f"{channel:02x}" for channel in color) for color in selected]


def cached_cover(directory: Path) -> dict:
    manifest=directory/"cover-colors.json"
    if not manifest.is_file():
        return {"colors":[],"image":"","message":"Suggest colors from the podcast cover, or keep your manual accent."}
    try:
        metadata=json.loads(manifest.read_text(encoding="utf-8"))
        filename=metadata.get("file","") if isinstance(metadata,dict) else ""
        if not isinstance(filename,str) or not re.fullmatch(r"cover-[a-f0-9]{64}\.png",filename):
            raise ValueError("Cached cover metadata is invalid; suggest cover colors again.")
        path=directory/filename
        if not path.is_file() or path.stat().st_size>10*1024*1024 or "cover-"+file_hash(path)+".png"!=filename:
            raise ValueError("Cached cover is missing or changed; suggest cover colors again.")
        data=path.read_bytes()
        colors=palette(cover_image(data))
    except (OSError,json.JSONDecodeError) as error:
        raise ValueError("Cached cover cannot be read; suggest cover colors again.") from error
    return {"colors":colors,"image":"data:image/png;base64,"+base64.b64encode(data).decode(),
            "message":f"{len(colors)} cover color{'s' if len(colors)!=1 else ''} available. Keep the manual accent if you prefer."
            if colors else "Cover has no visible colors; the manual accent remains available."}


def save_cover(directory: Path, data: bytes) -> dict:
    image=cover_image(data)
    temporary=directory/f"cover-{identifier()}.partial"
    pointer=directory/f"cover-info-{identifier()}.partial"
    try:
        image.save(temporary,format="PNG")
        filename="cover-"+file_hash(temporary)+".png"
        destination=directory/filename
        if not destination.is_file() or "cover-"+file_hash(destination)+".png"!=filename:
            temporary.replace(destination)
        pointer.write_text(json.dumps({"file":filename}),encoding="utf-8")
        pointer.replace(directory/"cover-colors.json")
    finally:
        temporary.unlink(missing_ok=True)
        pointer.unlink(missing_ok=True)
    return cached_cover(directory)
