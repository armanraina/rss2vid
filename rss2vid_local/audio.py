from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

AudioMode = Literal["original", "light"]
EpisodeAudioMode = Literal["inherit", "original", "light"]
SHOW_FEED = "https://www.spreaker.com/show/5817649/episodes/feed"
LIGHT_PROFILE = "light-fft6-level250x21-rms07-compress16-limit75-v1"
LIGHT_DENOISE = "afftdn=nr=6:nf=-45:tn=0:gs=5"
GENTLE_LEVEL = (
    "dynaudnorm=f=250:g=21:p=0.82:m=1.8:r=0.07:t=0.01:n=1,"
    "acompressor=threshold=0.125:ratio=1.6:attack=25:release=300:"
    "knee=2.828:makeup=1:link=maximum:detection=rms,"
    "alimiter=limit=0.749894:attack=5:release=80:level=0:latency=1"
)


def show_key(feed: str) -> str:
    parsed = urlsplit(feed)
    if (parsed.scheme == "https" and parsed.netloc.lower() in ("www.spreaker.com", "spreaker.com")
            and parsed.path.rstrip("/") == "/show/5817649/episodes/feed"):
        return SHOW_FEED
    return feed


def effective_mode(job: dict) -> AudioMode:
    choice = job.get("audio_mode", "inherit")
    if choice not in ("inherit", "original", "light"):
        raise ValueError("Choose inherited, original or light episode audio")
    default = job.get("audio_settings", {}).get("show_mode",
        "light" if show_key(job.get("episode", {}).get("feed", "")) == SHOW_FEED else "original")
    mode = default if choice == "inherit" else choice
    if mode not in ("original", "light"):
        raise ValueError("Invalid show audio default")
    return mode


def render_input(source: Path, directory: Path, snap: dict, duration_us: int, progress):
    start, end = snap["start_us"], snap["end_us"]
    cuts = snap.get("cuts", [])
    if "audio" not in snap and not cuts:
        return source, start, end
    light = "audio" in snap
    if light and snap["audio"] != {"mode": "light", "profile": LIGHT_PROFILE}:
        raise ValueError("Unsupported render audio profile; render again using current settings")
    if not 0 <= start < end <= duration_us:
        raise ValueError("Render audio range is outside the source")
    # Real neighboring audio warms the filters. Align normalizer frames with the source.
    context_start = max(0, ((start - 5_000_000) // 250_000) * 250_000)
    context_end = min(duration_us, end + 5_000_000)
    # afftdn has 1200 samples of latency at 48 kHz; retain and compensate the tail.
    first = round((start - context_start) * 48000 / 1e6) + (1200 if light else 0)
    length = round((end - start) * 48000 / 1e6)
    filters = "aresample=48000,"
    if cuts:
        muted = "+".join(f"gte(t,{(c['start_us']-context_start)/1e6})*"
                         f"lt(t,{(c['end_us']-context_start)/1e6})" for c in cuts)
        filters += f"aeval=exprs='if({muted},0,val(ch))':c=same,"
    if light:
        filters += f"apad=pad_dur=6,{LIGHT_DENOISE},{GENTLE_LEVEL},"
    filters += f"atrim=start_sample={first}:end_sample={first+length},asetpts=PTS-STARTPTS"
    target = directory / "render-audio.wav"
    progress(0, "Preparing reviewed soundtrack; source unchanged" if cuts else
             "Applying light noise reduction and leveling locally; source unchanged")
    from .media import command
    command(["ffmpeg", "-nostdin", "-v", "error", "-y", "-protocol_whitelist", "file,pipe",
             "-ss", str(context_start / 1e6), "-t", str((context_end - context_start) / 1e6),
             "-i", str(source), "-map", "0:a:0", "-af", filters, "-c:a", "pcm_f32le", "-rf64", "auto",
             str(target)], timeout=8 * 3600, guard_path=directory)
    return target, 0, end - start
