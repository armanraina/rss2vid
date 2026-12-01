import subprocess
import wave

import numpy as np
import pytest

from rss2vid_local import camera_sync
from rss2vid_local.camera_sync import align
from rss2vid_local.media import executable


RATE = 8000
SEC = 1_000_000


def voice(seconds, seed):
    """Different syllable rhythms and formants for each synthetic 'episode'."""
    rng = np.random.default_rng(seed)
    t = np.arange(seconds * RATE) / RATE
    beats = np.arange(0, seconds + 1, .14)
    pitch = np.interp(t, beats, rng.uniform(85, 235, len(beats)))
    phase = (2 * np.pi / RATE) * np.cumsum(pitch)
    signal = np.zeros_like(t)
    for harmonic in (1, 2, 4, 7, 11):
        gain = np.interp(t, beats, rng.uniform(.03, 1, len(beats)))
        signal += gain * np.sin(harmonic * phase)
    return signal * np.interp(t, beats, rng.uniform(.01, .17, len(beats)))


def write_wave(path, samples):
    with wave.open(str(path), "wb") as stream:
        stream.setparams((1, 2, RATE, 0, "NONE", "not compressed"))
        stream.writeframes((np.clip(samples, -1, 1) * 32767).astype("<i2").tobytes())
    return path


def info(seconds, *, audio_start=0, video_start=0):
    return {"duration_us": round(seconds * SEC), "video_end_us": round(seconds * SEC),
            "audio_start_us": round(audio_start * SEC), "video_start_us": round(video_start * SEC)}


@pytest.mark.integration
def test_aligns_filtered_noisy_room_audio_with_delayed_stream(tmp_path):
    source = voice(30, 11)
    rss = write_wave(tmp_path / "studio.wav", source)
    dry = source[3 * RATE:23 * RATE]
    mic = .45 * np.tanh(5 * np.convolve(dry, [.15, .55, .30], mode="same"))
    mic[217:] += .36 * mic[:-217]
    mic += np.random.default_rng(42).normal(0, .02, len(mic))
    wav = write_wave(tmp_path / "room.wav", mic)
    camera = tmp_path / "camera.mkv"
    subprocess.run([executable("ffmpeg"), "-v", "error", "-f", "lavfi", "-i",
                    "color=size=16x16:rate=5:duration=21.4", "-itsoffset", "1.37", "-i", str(wav),
                    "-map", "0:v:0", "-map", "1:a:0", "-c:v", "ffv1", "-c:a", "pcm_s16le",
                    str(camera)], check=True)
    result = align(camera, rss, 30 * SEC, info(21.4, audio_start=1.37))
    assert abs(result["offset_us"] + 1_630_000) <= 20_000
    assert result["start_us"] + result["offset_us"] >= 1_370_000
    assert result["end_us"] <= 23 * SEC + 20_000
    assert result["end_us"] - result["start_us"] >= 17 * SEC
    assert len(result["anchors"]) >= 2


@pytest.mark.integration
def test_positive_offset_and_late_video_start(tmp_path):
    source = voice(22, 33)
    rss = write_wave(tmp_path / "rss.wav", source)
    cam = write_wave(tmp_path / "cam.wav", np.r_[voice(5, 28), source])
    result = align(cam, rss, 22 * SEC, info(27, video_start=8), hint_us=4_700_000)
    assert abs(result["offset_us"] - 5 * SEC) <= 20_000
    assert result["start_us"] + result["offset_us"] >= 8 * SEC
    assert result["end_us"] - result["start_us"] >= 16 * SEC


@pytest.mark.integration
@pytest.mark.parametrize("kind", ["unrelated-with-hint", "repeated", "drifting"])
def test_refuses_unverified_or_nonunique_offsets(tmp_path, kind):
    source = voice(36, 5)
    rss = write_wave(tmp_path / "rss.wav", source)
    if kind == "repeated":
        scratch = np.tile(source, 2)
    elif kind == "drifting":
        t = np.arange(len(source))
        scratch = np.interp(t * 1.006, t, source)
    else:
        scratch = voice(36, 99)
    cam = write_wave(tmp_path / "cam.wav", scratch)
    with pytest.raises(ValueError, match=r"(?i)(match|drift|ambiguous|offset)"):
        align(cam, rss, 36 * SEC, info(len(scratch) / RATE),
              hint_us=0 if kind == "unrelated-with-hint" else None)


@pytest.mark.integration
def test_never_bridges_an_unrelated_middle_between_matching_ends(tmp_path):
    source = voice(95, 92)
    rss = write_wave(tmp_path / "rss.wav", source)
    scratch = source.copy()
    scratch[36 * RATE:59 * RATE] = voice(23, 106)
    cam = write_wave(tmp_path / "cam.wav", scratch)
    result = align(cam, rss, 95 * SEC, info(95))
    left, right = result["spans"]
    assert left["start_us"] == result["start_us"]
    assert right["end_us"] == result["end_us"]
    assert left["end_us"] <= 36 * SEC and right["start_us"] >= 59 * SEC
    assert all(s["end_us"] - s["start_us"] >= 20 * SEC for s in (left, right))


@pytest.mark.integration
def test_one_confirmed_tile_cannot_authorize_an_interval(monkeypatch, tmp_path):
    source = voice(24, 21)
    rss = write_wave(tmp_path / "rss.wav", source)
    scratch = voice(24, 80)
    scratch[10 * RATE:12 * RATE] = source[10 * RATE:12 * RATE]
    cam = write_wave(tmp_path / "cam.wav", scratch)
    # Even a correct discovery candidate must pass independent verification.
    monkeypatch.setattr(camera_sync, "_seed", lambda *_: camera_sync._Clock(0))
    with pytest.raises(ValueError, match="separated|continuous|independent"):
        align(cam, rss, 24 * SEC, info(24))


@pytest.mark.integration
@pytest.mark.parametrize(("ppm", "offset"), [(870, 1.76), (-920, -.81)])
def test_recovers_modest_linear_clock_error_and_verifies_the_mapped_span(tmp_path, ppm, offset):
    source = voice(150, 78)
    rss = write_wave(tmp_path / "rss.wav", source)
    clock = 1 + ppm / SEC
    ticks = np.arange(round((150 * clock + offset) * RATE))
    scratch = np.interp((ticks - offset * RATE) / clock, np.arange(len(source)), source, left=0)
    cam = write_wave(tmp_path / "cam.wav", scratch)
    result = align(cam, rss, 150 * SEC, info(len(ticks) / RATE))
    measured = result.get("rate_ppm", 0)
    assert abs(measured - ppm) <= 75
    assert abs(result["offset_us"] - offset * SEC) <= 12_000
    assert result["end_us"] - result["start_us"] >= 140 * SEC
    for t in (result["start_us"], result["end_us"]):
        mapped = t * (1 + measured / SEC) + result["offset_us"]
        assert 0 <= mapped <= len(ticks) * SEC / RATE + 1
        assert abs(mapped - (t * clock + offset * SEC)) < 12_000


@pytest.mark.parametrize(("points", "reason"), [
    ([(0, 0), (400, 350_000)], "three widely separated"),
    ([(0, 0), (1, 900), (400, 350_000)], "three widely separated"),
    ([(0, 0), (150, 300_000), (300, 600_000)], "exceeds"),
    ([(0, 0), (300, 150_000), (600, 600_000), (900, 900_000)], "linear drift"),
])
def test_refuses_underconstrained_excessive_or_nonlinear_rate(points, reason):
    with pytest.raises(ValueError, match=reason):
        camera_sync._fit_clock([(t * SEC, local_offset) for t, local_offset in points])


def test_long_overlap_is_verified_to_the_end_in_bounded_chunks(monkeypatch, tmp_path):
    media = tmp_path / "synthetic"
    media.touch()
    duration = 7403 * SEC
    reads, progress = [], []
    monkeypatch.setattr(camera_sync, "_seed", lambda *_: camera_sync._Clock(0))

    def verified(rss, cam, clock, start, end):
        reads.append((start, end))
        mid = (start + end) // 2
        for a, b in ((start, mid), (mid, end)):
            yield {"start_us": a, "end_us": b, "rss_us": (a + b) // 2, "offset_us": 0, "score": 1.0}

    monkeypatch.setattr(camera_sync, "_verify_chunk", verified)
    result = align(media, media, duration, info(7403), progress=lambda n, total: progress.append((n, total)))
    assert result["spans"] == [{"start_us": 0, "end_us": duration}]
    assert all(0 < b - a <= 60 * SEC for a, b in reads)
    assert progress[-1] == (duration, duration) and progress == sorted(progress)


@pytest.mark.parametrize("offset_s", [-203, 202])
def test_blind_hourlong_search_finds_multiple_minutes_and_rejects_drift(monkeypatch, tmp_path, offset_s):
    # Synthesise features on demand: no hour-long media file or full-episode PCM allocation.
    rss = tmp_path / "rss"
    cam = tmp_path / "cam"
    rss.touch()
    cam.touch()
    rng = np.random.default_rng(42)
    random_frames = rng.normal(size=(360_010, 3))

    def features(path, a, b):
        assert b - a <= 120 * SEC
        frames = np.arange(a // 10_000, (b - 32_000) // 10_000 + 1)
        if path == cam:
            frames -= 100 * offset_s + (frames > 1800 * 100) * 100
        active = (frames > 300 * 100) & (frames < 3300 * 100)
        return random_frames[frames.clip(0, len(random_frames) - 1)] * active[:, None]

    monkeypatch.setattr(camera_sync, "_features", features)
    with pytest.raises(ValueError, match="different offsets|drift"):
        align(cam, rss, 3600 * SEC, info(3600))
