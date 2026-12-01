"""Verify a camera/RSS offset and, only with independent evidence, a modest clock-rate error."""

import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from statistics import median

import numpy as np

from .media import executable


_SEC = 1_000_000
_RATE = 8000
_FRAME = 256
_HOP = 80
_STEP = _HOP * _SEC // _RATE
_WIDTH = _FRAME * _SEC // _RATE
_MIN = 1_200_000
_SEARCH = 120 * _SEC
_CHUNK = 60 * _SEC
_DRIFT = 50_000
_MAX_PPM = 1500


@dataclass(frozen=True)
class _Track:
    path: Path
    start: int
    end: int


@dataclass(frozen=True)
class _Clock:
    offset: int
    rate_ppm: int = 0

    def at(self, rss_us: int) -> int:
        return rss_us + self.offset + (rss_us * self.rate_ppm + _SEC // 2) // _SEC

    def bounds(self, ref: _Track, cam: _Track) -> tuple[int, int]:
        scale = _SEC + self.rate_ppm
        lo = -((self.offset - cam.start) * _SEC // scale)
        hi = (cam.end - self.offset) * _SEC // scale
        return max(ref.start, lo), min(ref.end, hi)


def _local_file(path: Path) -> Path:
    def network(p):
        drive = p.drive.casefold().removeprefix("\\\\?\\")
        return drive.startswith(("\\\\", "unc\\"))

    path = Path(path)
    if network(path):
        raise ValueError("Camera and RSS must be local files, not network shares.")
    path = path.resolve()
    if network(path) or not path.is_file():
        raise ValueError("Camera and RSS must be existing local media files.")
    return path


def _features(path: Path, start: int, end: int) -> np.ndarray:
    # Input seeking is relative to container start. first_pts=0 preserves a
    # delayed first packet / holes on that seek's clock rather than concatenating PCM.
    args = [executable("ffmpeg"), "-nostdin", "-v", "error", "-protocol_whitelist", "file",
            "-format_whitelist", "mov,matroska,mp3,wav,aac,flac,ogg,aiff",
            "-ss", f"{start / _SEC:.6f}", "-i", str(path), "-map", "0:a:0",
            "-t", f"{(end - start) / _SEC:.6f}", "-ac", "1",
            "-af", f"aresample={_RATE}:async=1:first_pts=0", "-ar", str(_RATE),
            "-f", "s16le", "pipe:1"]
    try:
        raw = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True,
                             timeout=60, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.CalledProcessError as e:
        raise ValueError(f"Cannot decode first scratch/RSS audio stream: "
                         f"{e.stderr[-500:].decode(errors='replace')}") from e
    except (OSError, subprocess.TimeoutExpired) as e:
        raise ValueError("Cannot read scratch audio; check the local file and FFmpeg installation") from e
    samples = np.frombuffer(raw.stdout, dtype="<i2")
    if samples.size < _FRAME:
        return np.empty((0, 18))
    frames = np.lib.stride_tricks.sliding_window_view(samples, _FRAME)[::_HOP]
    window = np.hanning(_FRAME) / 32768
    bands = []
    for i in range(0, len(frames), 1024):
        spectrum = np.fft.rfft(frames[i:i + 1024] * window, axis=1)
        power = spectrum.real ** 2 + spectrum.imag ** 2
        energy = np.log1p(1e4 * np.add.reduceat(power, [3, 6, 9, 14, 20, 30, 45, 68, 95], axis=1))
        # Relative spectral shape retains phonetic detail even when studio
        # compression and room noise change the common loudness envelope.
        bands.append(np.column_stack((energy, energy - energy.mean(axis=1, keepdims=True))))
    return np.concatenate(bands)


def _scores(query: np.ndarray, target: np.ndarray) -> np.ndarray:
    """Sliding Pearson correlation per changing band: invariant to gain and static EQ."""
    m, n = len(query), len(target)
    if m * _STEP < _MIN - _WIDTH or n < m:
        return np.empty(0)
    q = query - query.mean(axis=0)
    var = np.sum(q * q, axis=0)
    floor = m * .15 ** 2
    active = var > floor
    if active.sum() < 3:  # silence or stationary tones are not anchors
        return np.empty(0)
    q = q[:, active]
    t = target[:, active]
    if n - m > 500:
        length = 1 << (n + m - 2).bit_length()
        product = np.fft.rfft(t, length, axis=0) * np.fft.rfft(q[::-1], length, axis=0)
        xy = np.fft.irfft(product, length, axis=0)[m - 1:n]
    else:
        xy = np.column_stack([np.correlate(col, template, "valid") for col, template in zip(t.T, q.T)])

    def sums(values):
        cumulative = np.vstack((np.zeros(values.shape[1]), values.cumsum(axis=0)))
        return cumulative[m:] - cumulative[:-m]

    norm = np.sqrt(var[active] * np.maximum(floor, sums(t * t) - sums(t) ** 2 / m))
    return (xy / norm).mean(axis=1)


def _peak(profiles: list[tuple[int, np.ndarray]]) -> tuple[int, float] | None:
    """Reject a competing peak, including ones in different sampled windows."""
    peaks = [(float(s.max()), start + int(s.argmax()) * _STEP)
             for start, s in profiles if len(s)]
    if not peaks:
        return None
    best, when = max(peaks)
    if best < .70:
        return None
    for start, scores in profiles:
        apart = np.abs(start + np.arange(len(scores)) * _STEP - when) > 140_000
        if np.any(scores[apart] > best - .08):
            return None
    return when, best


def _starts(start: int, end: int, width: int, limit: int) -> list[int]:
    count = min(limit, max(1, (end - start + width - 1) // width))
    return np.linspace(start, end - width, count, dtype=np.int64).tolist()


def _consistent(offsets):
    spread = max(offsets) - min(offsets)
    if spread > _DRIFT:
        raise ValueError(f"Scratch audio matches at different offsets ({spread / 1000:.0f} ms apart; "
                         f"limit {_DRIFT // 1000} ms). Possible clock drift, edit or repeated passage. "
                         "Use a shorter, continuous camera recording.")
    return round(median(offsets))


def _fit_clock(points: list[tuple[int, int]]) -> _Clock:
    """Fit local offsets vs RSS time; never discard contrary high-confidence anchors."""
    x, y = np.asarray(sorted(points), dtype=float).T
    if np.ptp(y) <= _DRIFT:
        return _Clock(round(median(y)))
    separation = max(20 * _SEC, np.ptp(x) / 8)
    if len(x) < 3 or np.ptp(x) < 60 * _SEC or not np.any(
            (x - x[0] >= separation) & (x[-1] - x >= separation)):
        raise ValueError("Possible clock drift without three widely separated anchors. "
                         "Use a shorter, continuous camera recording.")

    def line(times, offsets):
        centered = times - times.mean()
        slope = (centered @ (offsets - offsets.mean())) / (centered @ centered)
        return offsets.mean() - times.mean() * slope, slope

    _, slope = line(x, y)
    ppm = round(slope * _SEC)
    if abs(ppm) > _MAX_PPM:
        raise ValueError(f"Camera clock drift ({ppm} ppm) exceeds ±{_MAX_PPM} ppm. "
                         "Check for an edit or use a shorter recording.")
    for i in range(len(x)):
        keep = np.arange(len(x)) != i
        intercept, slope = line(x[keep], y[keep])
        if abs(intercept + slope * x[i] - y[i]) > _DRIFT:
            raise ValueError("Offsets do not support linear drift within 50 ms; "
                             "check for edits or use a shorter continuous recording.")
    clock = _Clock(round(np.mean(y - x * ppm / _SEC)), ppm)
    residuals = [offset - (clock.at(t) - t) for t, offset in points]
    _consistent([0, *residuals])
    return clock


def _search_windows(ranges, width):
    # A true template straddling a decode boundary must be compared in full.
    merged = []
    for a, b in sorted(ranges):
        if b - a < width:
            continue
        if merged and a <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], b))
        else:
            merged.append((a, b))
    for a, b in merged:
        while b - a > _SEARCH:
            yield a, a + _SEARCH
            a += _SEARCH - width
        yield a, b


def _seed(rss: _Track, cam: _Track, hint: int | None) -> _Clock:
    # Query the shorter track so a short camera excerpt can be located in the RSS.
    src, dst = sorted((rss, cam), key=lambda t: t.end - t.start)
    sign = 1 if src == rss else -1
    lo, hi = src.start, src.end
    pad = 15 * _SEC + max(src.end, dst.end) * _MAX_PPM // _SEC
    if hint is not None:
        lo = max(lo, dst.start - sign * hint - pad)
        hi = min(hi, dst.end - sign * hint + pad)
    if hi - lo < _MIN:
        raise ValueError("No searchable audio overlap; check camera offset and stream start times.")
    width = min(4 * _SEC, max(_MIN, (hi - lo) // 3))
    probes = _starts(lo, hi, width, 7)
    if hint is None:
        span = min(_SEARCH, dst.end - dst.start)
        ranges = [(t, t + span) for t in _starts(dst.start, dst.end, span, 7)]
        # A camera can roll several minutes early or late, independent of
        # relative container lengths. Include both signs at separated interior
        # anchors even if opening/closing music (or an RSS ad) doesn't match.
        pad = 6 * 60 * _SEC
        ranges += [(max(dst.start, p - pad), min(dst.end, p + width + pad))
                   for p in probes[1:-1]]
    else:
        ranges = [(max(dst.start, p + sign * hint - pad), min(dst.end, p + width + sign * hint + pad))
                  for p in probes]
    templates = [_features(src.path, p, p + width) for p in probes]
    profiles = [[] for _ in probes]
    for a, b in _search_windows(ranges, width):
        data = _features(dst.path, a, b)
        for q, profile in zip(templates, profiles):
            profile.append((a, _scores(q, data)))
    points = []
    for p, profile in zip(probes, profiles):
        peak = _peak(profile)
        if peak is not None:
            # Offset is measured at the middle of this short pair of samples.
            rss_center = (p if sign == 1 else peak[0]) + width // 2
            points.append((rss_center, sign * (peak[0] - p)))
    if not points:
        raise ValueError("No unique scratch-audio match. Check the episode and audible camera mic; "
                         "for a long recording supply an approximate camera-minus-RSS offset.")
    return _fit_clock(points)


def _verify_chunk(rss: _Track, cam: _Track, clock: _Clock, start: int, end: int):
    ref = _features(rss.path, start, end)
    pad = 650_000
    a = max(cam.start, clock.at(start) - pad)
    b = min(cam.end, clock.at(end) + pad)
    target = _features(cam.path, a, b)
    # Tile the entire chunk, not just its loudest or most convenient anchors.
    count = max(1, min(3, len(ref) // 120), round(len(ref) / 200))
    cuts = np.linspace(0, len(ref), count + 1, dtype=int)
    for i, j in zip(cuts[:-1], cuts[1:]):
        t = start + int(i) * _STEP
        predicted = clock.at(t) - a
        left = max(0, (predicted - pad) // _STEP)
        right = max(0, (predicted + pad) // _STEP + int(j - i))
        scores = _scores(ref[i:j], target[left:right])
        peak = _peak([(a + left * _STEP, scores)])
        if peak is not None:
            stop = min(end, start + (int(j) - 1) * _STEP + _WIDTH)
            yield {"start_us": t, "end_us": stop, "rss_us": (t + stop) // 2,
                   "offset_us": peak[0] - t, "score": round(peak[1], 3)}


def align(camera: Path, rss: Path, rss_duration_us: int, camera_info: dict,
          hint_us: int | None = None, *, progress: Callable[[int, int], None] | None = None) -> dict:
    """Map camera_us = rss_us * (1 + rate_ppm/1e6) + offset_us at t=0.

    Return integer offset_us and rate_ppm (zero for a constant offset). Only
    ``spans`` (sorted half-open RSS intervals) authorize footage. ``start_us``
    and ``end_us`` are the outer bounds, not permission to bridge gaps. Anchors
    carry local offset_us measured at rss_us. Keep at most the 64 longest spans.
    Nonzero rates require ≥3 widely separated anchors, ≤1500 ppm and ≤50 ms
    leave-one-out prediction errors. Discovery uses seven short templates and
    bounded two-minute reads (±6 minutes at interior anchors in a blind search).
    Verify adjacent tiles across the full overlap, never bridging a failed tile.
    If supplied, progress(processed_us, overlap_us) runs before verification and
    after each bounded chunk (processed does not imply matched). No media is written.
    """
    camera, rss = _local_file(camera), _local_file(rss)
    try:
        cam = _Track(camera, max(0, camera_info["audio_start_us"], camera_info["video_start_us"]),
                     min(camera_info["duration_us"], camera_info["video_end_us"]))
        ref = _Track(rss, 0, rss_duration_us)
        if not all(type(v) is int for v in (cam.start, cam.end, ref.end)) or (
                hint_us is not None and type(hint_us) is not int):
            raise TypeError
    except (TypeError, KeyError) as e:
        raise ValueError("Camera stream timing, RSS duration and offset must be integer microseconds.") from e
    if min(cam.end - cam.start, ref.end) < _MIN:
        raise ValueError("Too little overlapping camera audio/video or RSS audio to match.")

    clock = _seed(ref, cam, hint_us)
    lo, hi = clock.bounds(ref, cam)
    if hi - lo < _MIN:
        raise ValueError("Audio match has no usable camera video overlap.")
    length = hi - lo
    count = (length + _CHUNK - 1) // _CHUNK
    if progress is not None:
        progress(0, length)
    runs = []
    residuals = [0]
    for i in range(count):
        start, end = lo + length * i // count, lo + length * (i + 1) // count
        for anchor in _verify_chunk(ref, cam, clock, start, end):
            t = anchor["rss_us"]
            residuals.append(anchor["offset_us"] - (clock.at(t) - t))
            if not runs or anchor["start_us"] > runs[-1][-1]["end_us"] + _STEP:
                runs.append([])
            runs[-1].append(anchor)
        if progress is not None:
            progress(end - lo, length)
    correction = _consistent(residuals)
    if not clock.rate_ppm:
        clock = _Clock(clock.offset + correction)
    # Adjacent fingerprint tiles share a few milliseconds of analysis context.
    # Require disjoint first/last evidence from within *each* returned run.
    lo, hi = clock.bounds(ref, cam)
    verified = []
    for r in runs:
        start, end = max(r[0]["start_us"], lo), min(r[-1]["end_us"], hi)
        if r[-1]["start_us"] >= r[0]["end_us"] and end - start >= _MIN:
            verified.append((start, end, r))
    if not verified:
        raise ValueError("Cannot verify separated anchors in a continuous scratch-audio match. "
                         "Check mic audio and offset or use a longer continuous excerpt.")
    selected = sorted(verified, key=lambda v: v[1] - v[0], reverse=True)[:64]
    spans, anchors = [], []
    for start, end, group in sorted(selected, key=lambda v: v[0]):
        spans.append({"start_us": start, "end_us": end})
        indices = np.linspace(0, len(group) - 1, min(5, len(group)), dtype=int)
        anchors.extend(group[i] for i in indices)
    return {"offset_us": clock.offset, "rate_ppm": clock.rate_ppm, "start_us": spans[0]["start_us"],
            "end_us": spans[-1]["end_us"], "spans": spans, "anchors": anchors}
