import io
import os
import subprocess
import wave
from functools import lru_cache
from pathlib import Path
from threading import BoundedSemaphore

from .media import executable
from .models import file_hash

DECODERS = BoundedSemaphore(2)


@lru_cache(maxsize=32)
def encoded_sample(source: Path, source_hash: str, start_us: int, end_us: int) -> bytes:
    with DECODERS:
        try:
            result = subprocess.run(
                [executable("ffmpeg"), "-v", "error", "-nostdin", "-threads", "1",
                 "-protocol_whitelist", "file,pipe", "-ss", f"{start_us/1e6:.6f}",
                 "-i", str(source), "-t", f"{(end_us-start_us)/1e6:.6f}",
                 "-map", "0:a:0", "-vn", "-ac", "1", "-ar", "16000", "-f", "s16le", "pipe:1"],
                capture_output=True, timeout=30,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
        except subprocess.TimeoutExpired as error:
            raise ValueError("Speaker sample preparation exceeded 30 seconds; retry or choose an earlier sample.") from error
        if result.returncode:
            detail = result.stderr.decode("utf-8", errors="replace")[-1200:]
            raise ValueError(f"Cannot prepare speaker audio; check the source file and retry. {detail}")
        if not result.stdout:
            raise ValueError("No audio was decoded for this excerpt; choose another speaker sample.")
        if file_hash(source) != source_hash:
            raise ValueError("Source audio changed during sample preparation; restore the original before retrying.")
    output = io.BytesIO()
    with wave.open(output, "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(16000)
        audio.writeframes(result.stdout)
    return output.getvalue()


def audition(job: dict, directory: Path, start_us: int, end_us: int) -> bytes:
    if not 0 <= start_us < end_us <= job.get("duration_us", 0) or end_us-start_us > 30_000_000:
        raise ValueError("Choose an audio excerpt inside this episode, no longer than 30 seconds.")
    source = directory / job.get("source", "")
    try:
        if not source.is_file() or file_hash(source) != job.get("source_hash"):
            raise ValueError("Source audio is missing or changed; restore the original before playing a sample.")
        return encoded_sample(source, job["source_hash"], start_us, end_us)
    except OSError as error:
        raise ValueError("Cannot read the local source audio; check file permissions and retry.") from error
