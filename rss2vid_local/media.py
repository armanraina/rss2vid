import json
import math
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from .models import file_hash

FONT = Path(__file__).parent / "fonts" / "NotoSans-Regular.ttf"


def executable(name: str) -> str:
    # Ignore the legacy executable in the checkout's current directory.
    for folder in os.environ.get("PATH", "").split(os.pathsep):
        path = Path(folder) / (name + ".exe" if os.name == "nt" else name)
        if path.is_file():
            return str(path.resolve())
    raise ValueError(f"{name} not found on PATH; install a current FFmpeg build")


def command(args: list[str], timeout: int = 60, cwd: Path | None = None,
            guard_path: Path | None = None) -> str:
    args = [executable(args[0]), *args[1:]]
    process = subprocess.Popen(args, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               text=True, encoding="utf-8", errors="replace",
                               creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
    began = time.monotonic()
    try:
        while True:
            if time.monotonic() - began > timeout:
                raise ValueError(f"{Path(args[0]).stem} timed out after {timeout}s")
            if guard_path and shutil.disk_usage(guard_path).free < 1024**3:
                raise ValueError("Media preparation stopped to preserve 1 GiB disk reserve")
            try:
                stdout, stderr = process.communicate(timeout=.5)
                break
            except subprocess.TimeoutExpired:
                continue
    finally:
        if process.poll() is None:
            process.kill()
            process.communicate()
    if process.returncode:
        raise ValueError(f"{Path(args[0]).stem} failed: {stderr[-1800:]}")
    return stdout


def capabilities() -> dict:
    version = command(["ffmpeg", "-version"])
    filters = command(["ffmpeg", "-hide_banner", "-filters"])
    encoders = command(["ffmpeg", "-hide_banner", "-encoders"])
    missing = [name for name in ("showwaves", "subtitles", "overlay", "atrim", "asetpts", "asoftclip")
               if name not in filters]
    missing += [name for name in ("libx264", "aac") if name not in encoders]
    if not FONT.is_file():
        missing.append("bundled Noto Sans font")
    if missing:
        raise ValueError("Missing media capabilities: " + ", ".join(missing))
    return {"ffmpeg": version.splitlines()[0],
            "ffprobe": command(["ffprobe", "-version"]).splitlines()[0],
            "font": file_hash(FONT)}


def probe(path: Path, *, chapters: bool = False) -> dict:
    with path.open("rb") as stream:
        magic = stream.read(16)
    if not (magic.startswith((b"ID3", b"RIFF", b"fLaC", b"OggS", b"\x1a\x45\xdf\xa3"))
            or magic[4:8] == b"ftyp" or (len(magic) > 1 and magic[0] == 255 and magic[1] & 0xE0 == 0xE0)):
        raise ValueError("Unsupported audio/container signature; playlists and text inputs are refused")
    result = json.loads(command(["ffprobe", "-v", "error", "-protocol_whitelist", "file,pipe",
                                 "-format_whitelist", "mp3,wav,flac,ogg,mov,matroska,aac",
                                 "-show_streams", "-show_format",
                                 *(["-show_chapters"] if chapters else []), "-of", "json", str(path)]))
    audio = [s for s in result["streams"] if s["codec_type"] == "audio"]
    if not audio:
        raise ValueError("Input has no audio stream")
    if audio[0].get("channels", 0) not in (1, 2):
        raise ValueError("Only mono/stereo audio is supported")
    duration = float(result["format"].get("duration", 0))
    if not 0 < duration <= 14400:
        raise ValueError("Decoded duration must be positive and at most four hours")
    result["duration_us"] = round(duration * 1e6)
    return result


def validate_rendered_streams(info: dict, width: int, height: int, duration: float):
    video = next((stream for stream in info["streams"] if stream["codec_type"] == "video"), None)
    audio = next((stream for stream in info["streams"] if stream["codec_type"] == "audio"), None)
    if not video or not audio:
        raise ValueError("Rendered file must contain audio and video streams")
    if (video.get("width"), video.get("height"), video.get("codec_name"), video.get("pix_fmt"),
            video.get("r_frame_rate"), audio.get("codec_name"), audio.get("sample_rate")) != (
            width, height, "h264", "yuv420p", "30/1", "aac", "48000"):
        raise ValueError("Rendered streams do not meet output profile")
    try:
        times = [float(stream[key]) for key in ("duration", "start_time") for stream in (video, audio)]
        total = float(info["duration_us"]) / 1e6
    except (KeyError, TypeError, ValueError) as error:
        raise ValueError("Rendered stream timing is missing or invalid") from error
    if not all(math.isfinite(value) for value in [*times, total]):
        raise ValueError("Rendered stream timing is invalid")
    if abs(total - duration) > 1/30 + 1024/48000:
        raise ValueError("Rendered duration is outside frame/AAC tolerance")
    if abs(times[0] - times[1]) > .1:
        raise ValueError("Audio/video duration drift exceeds 100 ms")
    if abs(times[2] - times[3]) > .1:
        raise ValueError("Audio/video start-time drift exceeds 100 ms")


def camera_fit(width: int, height: int) -> str:
    # FFmpeg autorotates at decode; use display aspect ratio for non-square pixels.
    return (f"scale=w='max(2,trunc(min({width},{height}*dar)/2)*2)':"
            f"h='max(2,trunc(min({height},{width}/dar)/2)*2)',setsar=1,"
            f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2")


def wrapped(text: str, font, max_width: int) -> list[str]:
    lines, line = [], ""
    draw = ImageDraw.Draw(Image.new("RGB", (1, 1)))
    for word in text.replace("\n", " ").split():
        if draw.textlength(word, font=font) > max_width:
            raise ValueError("Text contains a word wider than the safe area; edit it")
        candidate = f"{line} {word}".strip()
        if line and draw.textlength(candidate, font=font) > max_width:
            lines.append(line)
            line = word
        else:
            line = candidate
    if line:
        lines.append(line)
    return lines


def display_cues(cues: list[dict], width: int, size: int, max_width: int | None = None,
                 font_path: Path = FONT, show_names: bool = True) -> list[dict]:
    font = ImageFont.truetype(str(font_path), size)
    result = []
    for cue in cues:
        speaker = cue.get("speaker", "")
        name = speaker if show_names and (cue.get("confirmed") or re.fullmatch(r"Speaker [0-9]+", speaker)) else ""
        text = f"{name}: {cue['text']}" if name else cue["text"]
        lines = wrapped(text, font, max_width if max_width is not None else round(width * .78))
        pairs = ["\n".join(lines[i:i + 2]) for i in range(0, len(lines), 2)]
        total = sum(len(pair) for pair in pairs)
        elapsed = 0
        for pair in pairs:
            start = cue["start_us"] + round((cue["end_us"] - cue["start_us"]) * elapsed / total)
            elapsed += len(pair)
            end = cue["start_us"] + round((cue["end_us"] - cue["start_us"]) * elapsed / total)
            if end - start < 20000:
                raise ValueError("Caption is too dense for its interval; split/edit it")
            result.append({"start_us": start, "end_us": end, "text": pair})
    return result


def timestamp(value: int, separator: str = ",") -> str:
    ms = round(value / 1000)
    return f"{ms // 3600000:02}:{ms // 60000 % 60:02}:{ms // 1000 % 60:02}{separator}{ms % 1000:03}"


def ass_time(value: int) -> str:
    cs = round(value / 10000)
    return f"{cs // 360000}:{cs // 6000 % 60:02}:{cs // 100 % 60:02}.{cs % 100:02}"


def write_captions(directory: Path, cues: list[dict], width: int, height: int, size: int,
                   style: dict | None = None, extra_events: list[str] | None = None):
    header = (f"[Script Info]\nScriptType: v4.00+\nPlayResX: {width}\nPlayResY: {height}\n"
              "WrapStyle: 2\n\n[V4+ Styles]\n"
              "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, "
              "BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, "
              "BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
              f"Style: Default,Noto Sans,{size},&H00FFFFFF,&H00FFFFFF,&H00141414,&H80000000,"
              f"0,0,0,0,100,100,0,0,1,2,1,2,{round(width*.1)},{round(width*.1)},"
              f"{round(height * (.20 if height > width else .10))},1\n\n[Events]\n"
              "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n")
    if style:
        from .visuals import ass_color
        color = ass_color(style["foreground"])
        default = next(line for line in header.splitlines() if line.startswith("Style: Default"))
        replacement = (f"Style: Default,{style['font']},{size},&H00{color},&H00{color},&HFF000000,&HFF000000,"
                       f"0,0,0,0,100,100,0,0,1,0,0,{style['alignment']},{style['left']},"
                       f"{style['right']},{style['top']},1")
        header = header.replace(default, replacement)
    events, srt, vtt = [], [], ["WEBVTT\n"]
    for i, cue in enumerate(cues, 1):
        text = cue["text"]
        escaped = text.replace("\\", "\\\\").replace("{", "\\{").replace("}", "\\}").replace("\n", "\\N")
        events.append(f"Dialogue: 0,{ass_time(cue['start_us'])},{ass_time(cue['end_us'])},"
                      f"Default,,0,0,0,,{escaped}")
        srt.append(f"{i}\n{timestamp(cue['start_us'])} --> {timestamp(cue['end_us'])}\n{text}\n")
        vtt.append(f"{timestamp(cue['start_us'], '.')} --> {timestamp(cue['end_us'], '.')}\n{text}\n")
    (directory / "captions.ass").write_text(header + "\n".join(events + (extra_events or [])), encoding="utf-8")
    (directory / "captions.srt").write_text("\n".join(srt), encoding="utf-8")
    (directory / "captions.vtt").write_text("\n".join(vtt), encoding="utf-8")
    (directory / "transcript.json").write_text(json.dumps(cues, indent=2, ensure_ascii=False), encoding="utf-8")


def plate(directory: Path, snap: dict, width: int, height: int, logo_path: Path | None):
    image = Image.new("RGB", (width, height), "#11141c")
    draw = ImageDraw.Draw(image)
    font_size = round(width * (.042 if height > width else .033))
    font = ImageFont.truetype(str(FONT), font_size)
    small = ImageFont.truetype(str(FONT), round(font_size * .68))
    x = round(width * .1)
    if logo_path:
        with Image.open(logo_path) as logo:
            logo = logo.convert("RGBA")
            logo.thumbnail((round(width * .13), round(height * .09)))
            image.paste(logo, (x, round(height * .06)), logo)
        show_y = round(height * .16)
    else:
        show_y = round(height * .10)
    show_lines = wrapped(snap["brand"]["show"], small, round(width * .8))
    if len(show_lines) > 2:
        raise ValueError("Show name exceeds two safe-area lines")
    draw.multiline_text((x, show_y), "\n".join(show_lines), font=small,
                        fill=snap["brand"]["accent"], spacing=8)
    from .title_fit import prepared
    fitted = prepared(snap,"plate",FONT,width)
    if fitted:
        font,titles = fitted
    else:
        titles = wrapped(snap["title"], font, round(width * .8))
    if len(titles) > 3:
        raise ValueError("Title exceeds three safe-area lines; shorten it")
    draw.multiline_text((x, round(height * .23)), "\n".join(titles), font=font,
                        fill="#ffffff", spacing=10)
    if snap["output_id"] in ("episode", "camera"):
        from .visuals import draw_episode_header
        draw_episode_header(draw,snap,width,height,width/1920,"#ffffff")
    image.save(directory / "plate.png")
    Image.new("RGBA", (round(width * .15), 6), snap["brand"]["accent"]).save(directory / "accent.png")
    Image.new("RGBA", (width, 8), snap["brand"]["accent"]).save(directory / "progress.png")


def render(store, job: dict, snap: dict, progress) -> dict:
    from .pipeline import render_key
    source = store.job_dir(job["id"]) / job["source"]
    if job.get("source_issue"):
        raise ValueError(job["source_issue"])
    if file_hash(source) != snap["source_hash"]:
        raise ValueError("Source checksum changed; download again explicitly")
    if "scene" in snap:
        from .visuals import validate_scene_assets
        validate_scene_assets(snap["scene"], store.job_dir(job["id"]) / "assets")
    tools = capabilities()
    if json.dumps(tools, sort_keys=True) != snap["tools"]:
        raise ValueError("Media tool/font versions changed; prepare source again before rendering")
    camera = snap.get("camera")
    if camera:
        from .camera import resolve_file
        recording, _ = resolve_file(store, job["id"], camera["recording_id"])
    vertical = snap["output_id"] not in ("episode", "camera")
    width, height = (1080, 1920) if vertical else (1920, 1080)
    if snap["sample"]:
        width, height = width // 2, height // 2
    duration = (snap["end_us"] - snap["start_us"]) / 1e6
    from .edit_timeline import kept_spans, output_cues, chapter_metadata
    cuts = snap.get("cuts", [])
    kept = kept_spans(snap["start_us"], snap["end_us"], cuts)
    output_duration = sum(b - a for a, b in kept) / 1e6
    coverage = ([(max(snap["start_us"], s["start_us"]), min(snap["end_us"], s["end_us"]))
                 for s in camera["spans"]] if camera else [])
    footage_only = coverage == [(snap["start_us"], snap["end_us"])]
    root = store.job_dir(job["id"]) / "outputs"
    root.mkdir(exist_ok=True)
    final = root / render_key(snap)
    if final.is_dir():
        manifest = json.loads((final / "manifest.json").read_text(encoding="utf-8"))
        for name, expected in manifest["hashes"].items():
            if file_hash(final / name) != expected:
                raise ValueError("Cached render is corrupt; remove this damaged version explicitly")
        return store.add_artifact(job["id"], snap, final, manifest["hashes"])
    temp = root / (render_key(snap) + ".partial")
    if temp.exists():
        shutil.rmtree(temp)
    temp.mkdir()
    from .audio import render_input
    audio_source, audio_start, audio_end = render_input(source, temp, snap, job["duration_us"], progress)
    font_dir = temp / "fonts"
    font_dir.mkdir()
    shutil.copyfile(FONT, font_dir / FONT.name)
    size = round((54 if vertical else 48) * (.5 if snap["sample"] else 1))
    geometry, caption_style = None, None
    if "scene" in snap:
        from .visuals import SERIF, SANS, layout, plate_image, speaking_events
        geometry = layout(snap["scene"], width, height)
        selected_font = SERIF if geometry["notes"] else SANS
        if file_hash(selected_font) != snap["scene"]["font"]:
            raise ValueError("Selected preset font changed; render from current settings")
        if file_hash(SANS if geometry["notes"] else SERIF) != snap["scene"]["title_font"]:
            raise ValueError("Selected title font changed; render from current settings")
        if selected_font != FONT:
            shutil.copyfile(selected_font, font_dir / selected_font.name)
        size = geometry["caption_size"]
        cues = display_cues(snap["cues"], width, size, geometry["caption_width"], selected_font, False)
    else:
        cues = display_cues(snap["cues"], width, size)
    logo = store.job_dir(job["id"]) / "assets" / snap["brand"]["logo"] if snap["brand"]["logo"] else None
    if logo and (not logo.is_file() or file_hash(logo) + ".png" != snap["brand"]["logo"]):
        raise ValueError("Brand artwork is missing or changed")
    if geometry:
        plate_image(snap, geometry, store.job_dir(job["id"]) / "assets", logo).save(temp / "plate.png")
        caption_style = {"foreground": geometry["foreground"], "font": "Noto Serif" if geometry["notes"] else "Noto Sans",
                         "alignment": 7 if geometry["notes"] else 8, "left": geometry["caption_x"],
                         "right": width-geometry["caption_x"]-geometry["caption_width"], "top": geometry["caption_y"]}
        write_captions(temp, cues, width, height, size, caption_style, speaking_events(snap, geometry))
        wave_x, wave_y, wave_w, wave_h = geometry["wave"]
        accent = snap["scene"]["settings"]["accent"].replace("#", "0x")
    else:
        plate(temp, snap, width, height, logo)
        write_captions(temp, cues, width, height, size)
        wave_x, wave_w, wave_h, wave_y = round(width*.1), round(width*.8), round(height*.18), round(height*.46)
        accent = snap["brand"]["accent"].replace("#", "0x")
    wave_enabled = not geometry or snap["scene"]["settings"]["waveform"]
    progress(0, "Preparing audio-driven waveform")
    wave_filter = (f"atrim=start={audio_start/1e6}:end={audio_end/1e6},"
                   f"asetpts=PTS-STARTPTS,aresample=48000,"
                   f"{'volume=3,asoftclip=type=tanh:threshold=0.9:output=0.9,' if geometry else ''}"
                   f"showwaves=s={max(1,wave_w//12) if geometry and geometry['notes'] else wave_w}x{wave_h}:"
                   f"mode={'cline' if geometry and geometry['notes'] else 'p2p' if geometry else 'cline'}:"
                   f"colors={accent}:r=30{':draw=full' if geometry else ''},fps=30")
    if geometry and geometry["notes"]:
        wave_filter += (f",scale={wave_w}:{wave_h}:flags=neighbor,format=rgba,"
                        "geq=r='r(X,Y)':g='g(X,Y)':b='b(X,Y)':a='if(lt(mod(X,12),2),alpha(X,Y),0)'")
    # Separate waveform decoding avoids shared audio/video framesync stalls at EOF.
    if wave_enabled and not footage_only:
        command(["ffmpeg", "-nostdin", "-v", "error", "-y", "-protocol_whitelist", "file,pipe",
                 "-i", str(audio_source), "-filter_complex", f"[0:a:0]{wave_filter}[wave]",
                 "-map", "[wave]", "-an", "-c:v", "ffv1", "-t", str(duration), "wave.mkv"],
                timeout=3600, cwd=temp, guard_path=temp)
    audio_filter = (f"[0:a:0]atrim=start={audio_start/1e6}:end={audio_end/1e6},"
                    "asetpts=PTS-STARTPTS,aresample=48000[aout];")
    filters = (audio_filter +
        f"[1:v][4:v]overlay=x={round(width*.1)}:y={wave_y}:eof_action=repeat[base];"
        f"[base][2:v]overlay=x='mod(t*80,{width+round(width*.15)})-{round(width*.15)}'"
        f":y={round(height*.40)}:eof_action=repeat[motion];"
        f"[motion][3:v]overlay=x='-{width}+{width}*t/{duration}':y={height-8}"
        ":eof_action=repeat[bar];[bar]subtitles=captions.ass:fontsdir=fonts[vout]")
    args = [executable("ffmpeg"), "-nostdin", "-hide_banner", "-v", "error", "-y",
            "-protocol_whitelist", "file,pipe", "-i", str(audio_source)]
    if geometry:
        filters = audio_filter
        filters += (f"[1:v][2:v]overlay=x={wave_x}:y={wave_y}:eof_action=repeat[base];"
                    if wave_enabled else "[1:v]null[base];")
        filters += "[base]subtitles=captions.ass:fontsdir=fonts[vout]"
    if footage_only:
        filters = audio_filter + f"color=s={width}x{height}:r=30:d={duration}[vout]"
    else:
        for name in (("plate.png",) if geometry else ("plate.png", "accent.png", "progress.png")):
            args += ["-loop", "1", "-framerate", "30", "-t", str(duration), "-i", name]
        if wave_enabled:
            args += ["-i", "wave.mkv"]
    if camera:
        begin, end = coverage[0][0], coverage[-1][1]
        delay = (begin - snap["start_us"]) / 1e6
        rate = 1 + camera.get("rate_ppm", 0) / 1e6
        index = args.count("-i")
        args += ["-ss", f"{max(0, begin * rate + camera['offset_us']) / 1e6:.6f}",
                 "-t", f"{(end - begin) * rate / 1e6:.6f}",
                 "-protocol_whitelist", "file", "-format_whitelist", "mov", "-threads", "2", "-i", str(recording)]
        if "camera_style" in snap:
            from .camera_branding import plate as camera_plate, write_overlay
            header = camera_plate(snap, width, height, logo)
            write_overlay(temp / "camera-overlay.ass", snap, width, height)
        else:
            header = Image.new("RGBA", (width, height), (0, 0, 0, 0))
            draw = ImageDraw.Draw(header)
            font = ImageFont.truetype(str(FONT), round(28 * width / 1920))
            at = (round(width * .90), round(height * .055))
            draw.text(at, snap["episode_header"], font=font, anchor="ra", fill="white",
                      stroke_width=max(1, round(width / 960)), stroke_fill="black")
        header.save(temp / "camera-header.png")
        args += ["-i", "camera-header.png"]
        filters += (f";[{index}:v:0]setpts=PTS/{rate:.9f},fps=30:start_time=0,{camera_fit(width, height)},"
                    "tpad=stop_mode=clone:stop_duration=0.04[fit];"
                    f"[fit][{index+1}:v]overlay=eof_action=repeat,setpts=PTS+{delay}/TB")
        if cues:
            filters += ",subtitles=captions.srt:fontsdir=fonts:force_style='Fontname=Noto Sans,Fontsize=16'"
        if "camera_style" in snap:
            filters += ",subtitles=camera-overlay.ass:fontsdir=fonts"
        visible = "+".join(f"gte(t,{(a-snap['start_us'])/1e6})*lt(t,{(b-snap['start_us'])/1e6})" for a,b in coverage)
        filters += f"[footage];[vout][footage]overlay=eof_action=pass:repeatlast=0:enable='{visible}'[cameraout]"
        if not cuts:
            args += ["-map_metadata", "-1", "-map_chapters", "-1"]
    video = "cameraout" if camera else "vout"
    if cuts:
        # Burn source-clock captions/voices first, then use the same cuts for picture and sound.
        edges = [(snap["start_us"], snap["start_us"]), *kept, (snap["end_us"], snap["end_us"])]
        relative = [(a[1] - snap["start_us"], b[0] - snap["start_us"])
                    for a, b in zip(edges, edges[1:]) if a[1] < b[0]]
        if relative:
            muted = "+".join(f"gte(t,{a/1e6})*lt(t,{b/1e6})" for a, b in relative)
            removed = "+".join(f"gte(PTS*TB,{b/1e6})*{(b-a)/1e6}" for a, b in relative)
            filters += f";[{video}]select='not({muted})',setpts='PTS-({removed})/TB'[edited]"
            video = "edited"
        filters = filters.removeprefix(audio_filter)
        parts = []
        for number, (a, b) in enumerate(kept):
            index = args.count("-i")
            args += ["-ss", f"{(audio_start+a-snap['start_us'])/1e6:.6f}",
                     "-t", f"{(b-a)/1e6:.6f}", "-i", str(audio_source)]
            filters += f";[{index}:a:0]atrim=duration={(b-a)/1e6},asetpts=PTS-STARTPTS[kept{number}]"
            parts.append(f"[kept{number}]")
        filters += ";" + "".join(parts) + f"concat=n={len(parts)}:v=0:a=1[aout]"
        metadata = chapter_metadata(snap.get("chapters", []), kept)
        if "[CHAPTER]" in metadata:
            (temp / "chapters.ffmeta").write_text(metadata, encoding="utf-8")
            index = args.count("-i")
            args += ["-f", "ffmetadata", "-i", "chapters.ffmeta",
                     "-map_metadata:g", f"{index}:g", "-map_chapters", str(index)]
        else:
            args += ["-map_metadata", "-1", "-map_chapters", "-1"]
    args += ["-filter_complex", filters, "-map", f"[{video}]", "-map", "[aout]",
             "-t", str(output_duration), "-r", "30", "-c:v", "libx264", "-crf", "20",
             "-preset", "medium", "-threads", "4", "-pix_fmt", "yuv420p",
             "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-movflags", "+faststart",
             "-progress", "render-progress", "video.mp4"]
    log = temp / "ffmpeg.log"
    with log.open("w", encoding="utf-8") as stderr:
        process = subprocess.Popen(args, cwd=temp, stdout=subprocess.DEVNULL, stderr=stderr,
                                   creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
        began = time.monotonic()
        last_progress, last_time = began, -1
        stall_limit = 90 + (2 * max((b-a for a, b in relative), default=0) / 1e6 if cuts else 0)
        try:
            while process.poll() is None:
                if shutil.disk_usage(temp).free < 1024**3:
                    raise ValueError("Render stopped to preserve 1 GiB disk reserve")
                if time.monotonic() - began > 8 * 3600:
                    raise ValueError("Render exceeded eight-hour limit")
                p = temp / "render-progress"
                if p.is_file():
                    lines = p.read_text(errors="replace").splitlines()
                    times = [int(line.split("=")[1]) for line in lines if line.startswith("out_time_us=")
                             and line.split("=")[1].isdigit()]
                    if times:
                        if times[-1] > last_time:
                            last_time = times[-1]
                            last_progress = time.monotonic()
                            progress(min(.99, last_time / (output_duration * 1e6)), "Encoding local video")
                if time.monotonic() - last_progress > stall_limit:
                    raise ValueError("Encoder stopped making progress; retry or inspect the local log")
                time.sleep(.3)
        finally:
            if process.poll() is None:
                process.kill()
            process.wait()
    if process.returncode:
        raise ValueError("FFmpeg render failed: " + log.read_text(encoding="utf-8")[-1800:])
    if camera:
        resolve_file(store, job["id"], camera["recording_id"])
    info = probe(temp / "video.mp4")
    validate_rendered_streams(info, width, height, output_duration)
    command(["ffmpeg", "-v", "error", "-i", str(temp / "video.mp4"), "-frames:v", "1",
             "-y", str(temp / "preview.png")])
    if cuts:
        relative_kept = [(a - snap["start_us"], b - snap["start_us"]) for a, b in kept]
        events = []
        if geometry:
            edited_scene = {**snap["scene"], "activity": output_cues(snap["scene"]["activity"], relative_kept)}
            events = speaking_events({**snap, "scene": edited_scene}, geometry)
        write_captions(temp, output_cues(cues, relative_kept), width, height, size, caption_style, events)
    for name in ("plate.png", "accent.png", "progress.png", "render-progress", "ffmpeg.log", "wave.mkv",
                 "render-audio.wav", "camera-header.png", "camera-overlay.ass", "chapters.ffmeta"):
        (temp / name).unlink(missing_ok=True)
    shutil.rmtree(font_dir)
    hashes = {p.name: file_hash(p) for p in temp.iterdir() if p.is_file()}
    from urllib.parse import urlsplit, urlunsplit
    url = urlsplit(job["episode"]["url"])
    source_url = urlunsplit((url.scheme, url.netloc, url.path, "", ""))
    clip = next((c for c in job["clips"] if c["id"] == snap["output_id"]), None)
    provenance = {"source_url_without_query": source_url, "feed": job["episode"]["feed"],
                  "guid": job["episode"].get("guid", ""), "asr": job.get("asr", {}),
                  "selection": clip["provenance"] if clip else "Full episode",
                  "rationale": clip["rationale"] if clip else ""}
    if job.get("local_audio"):
        provenance["audio_source"] = {"kind": "local override", "sha256": snap["source_hash"]}
    (temp / "manifest.json").write_text(json.dumps({"snapshot": snap, "hashes": hashes,
                                                   "probe": info, "provenance": provenance},
                                                  indent=2), encoding="utf-8")
    hashes["manifest.json"] = file_hash(temp / "manifest.json")
    temp.rename(final)
    return store.add_artifact(job["id"], snap, final, hashes)
