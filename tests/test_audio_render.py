import json
import subprocess
import wave

import numpy as np
import pytest

from rss2vid_local import audio
from rss2vid_local.media import executable, probe
from rss2vid_local.models import file_hash


def test_original_render_reads_source_without_preparing_or_changing_audio(tmp_path):
    source = tmp_path / "source.wav"
    source.write_bytes(b"untouched source")
    before = file_hash(source)
    snap = {"start_us": 12_000_000, "end_us": 22_000_000}
    path, start, end = audio.render_input(source, tmp_path, snap, 30_000_000, lambda *_: None)
    assert (path, start, end) == (source, snap["start_us"], snap["end_us"])
    assert file_hash(source) == before
    assert sorted(p.name for p in tmp_path.iterdir()) == ["source.wav"]


def test_unknown_cleanup_profile_fails_instead_of_silently_rendering_original(tmp_path):
    snap = {"start_us": 0, "end_us": 10_000_000,
            "audio": {"mode": "light", "profile": "unavailable-future-profile"}}
    with pytest.raises(ValueError, match="audio profile"):
        audio.render_input(tmp_path / "source.wav", tmp_path, snap, 30_000_000, lambda *_: None)


def test_large_render_allows_rf64_and_excerpts_decode_only_neighboring_context(tmp_path, monkeypatch):
    from rss2vid_local import media
    calls = []
    monkeypatch.setattr(media, "command", lambda args, **kwargs: calls.append((args, kwargs)))
    profile = {"mode": "light", "profile": audio.LIGHT_PROFILE}
    for start, end in ((0, 14_400_000_000), (7_200_125_000, 7_220_125_000)):
        audio.render_input(tmp_path / "source.wav", tmp_path,
            {"start_us": start, "end_us": end, "audio": profile}, 14_400_000_000, lambda *_: None)
    full, clip = (args for args, _ in calls)
    assert "-rf64" in full, "Four hours of stereo float audio exceeds RIFF's 4 GiB limit"
    assert full[full.index("-rf64") + 1] == "auto"
    assert float(clip[clip.index("-ss") + 1]) == 7195
    assert 30 <= float(clip[clip.index("-t") + 1]) < 30.25
    assert all(kwargs["guard_path"] == tmp_path for _, kwargs in calls)


def fixture_audio(path, rate=48000, duration=24):
    rng = np.random.default_rng(2160)
    t = np.arange(rate * duration) / rate
    envelope = np.where((t % 4) < 2, .08, .21) * (np.sin(2 * np.pi * 2.7 * t) ** 2)
    signal = envelope * (np.sin(2 * np.pi * 223 * t) + .25 * np.sin(2 * np.pi * 569 * t))
    signal += .006 * np.sin(2 * np.pi * 60 * t) + rng.normal(0, .002, t.size)
    # Distinct start/end markers also catch accidental removal of terminal audio.
    signal[:2400] += .15 * np.sin(2 * np.pi * 1700 * t[:2400])
    signal[-2400:] += .15 * np.sin(2 * np.pi * 1700 * t[-2400:])
    with wave.open(str(path), "wb") as stream:
        stream.setnchannels(2)
        stream.setsampwidth(2)
        stream.setframerate(rate)
        stream.writeframes((np.column_stack((signal, signal * .85)) * 32767).astype("<i2").tobytes())


def samples(path):
    result = subprocess.run([executable("ffmpeg"), "-v", "error", "-i", str(path),
        "-map", "0:a:0", "-ar", "48000", "-f", "f32le", "pipe:1"], capture_output=True, check=True)
    return np.frombuffer(result.stdout, dtype="<f4").reshape(-1, 2)


@pytest.mark.integration
def test_light_cleanup_keeps_start_tail_timing_context_and_source(tmp_path):
    source = tmp_path / "source.wav"
    fixture_audio(source)
    before = file_hash(source)
    profile = {"mode": "light", "profile": audio.LIGHT_PROFILE}
    full_dir, clip_dir = tmp_path / "full", tmp_path / "clip"
    full_dir.mkdir()
    clip_dir.mkdir()
    full, start, end = audio.render_input(source, full_dir,
        {"start_us": 0, "end_us": 24_000_000, "audio": profile}, 24_000_000, lambda *_: None)
    clip, clip_start, clip_end = audio.render_input(source, clip_dir,
        {"start_us": 10_125_000, "end_us": 19_125_000, "audio": profile}, 24_000_000, lambda *_: None)
    assert (start, end, clip_start, clip_end) == (0, 24_000_000, 0, 9_000_000)
    rate = 48000
    original, cleaned, excerpt = samples(source), samples(full), samples(clip)
    assert cleaned.shape == original.shape
    assert excerpt.shape == (9 * rate, 2)
    assert np.isfinite(cleaned).all() and np.max(np.abs(cleaned)) < .751
    # Start/tail impulses remain, aligned to the original rather than delayed by the denoiser.
    for window in (slice(0, 2400), slice(-2400, None)):
        assert np.corrcoef(original[window, 0], cleaned[window, 0])[0, 1] > .85
    center = cleaned[round(10.125 * rate):round(19.125 * rate)]
    assert np.corrcoef(center[:, 0], excerpt[:, 0])[0, 1] > .995
    assert np.sqrt(np.mean((center - excerpt) ** 2)) < .002
    assert file_hash(source) == before
    assert probe(clip)["duration_us"] == 9_000_000
    # Compare against the actual audition chain, not a normalization-only substitute.
    reference = tmp_path / "reference.wav"
    from rss2vid_local.media import command
    command(["ffmpeg", "-v", "error", "-y", "-i", str(source), "-af",
        "aresample=48000,apad=pad_dur=6," + audio.LIGHT_DENOISE + "," + audio.GENTLE_LEVEL +
        ",atrim=start_sample=1200:end_sample=1153200,asetpts=PTS-STARTPTS",
        "-c:a", "pcm_f32le", str(reference)])
    expected = samples(reference)
    assert np.array_equal(cleaned, expected)


@pytest.mark.integration
def test_mono_mp3_excerpt_matches_full_processing_at_44100_source_rate(tmp_path):
    from rss2vid_local.media import command
    wav, mp3 = tmp_path / "source.wav", tmp_path / "source.mp3"
    fixture_audio(wav)
    command(["ffmpeg", "-v", "error", "-y", "-i", str(wav), "-ac", "1", "-ar", "44100",
             "-c:a", "libmp3lame", "-b:a", "128k", str(mp3)])
    before = file_hash(mp3)
    profile = {"mode": "light", "profile": audio.LIGHT_PROFILE}
    for name in ("full", "clip"):
        (tmp_path / name).mkdir()
    full, _, _ = audio.render_input(mp3, tmp_path / "full",
        {"start_us": 0, "end_us": 24_000_000, "audio": profile}, 24_000_000, lambda *_: None)
    clip, _, _ = audio.render_input(mp3, tmp_path / "clip",
        {"start_us": 10_125_000, "end_us": 19_125_000, "audio": profile}, 24_000_000, lambda *_: None)
    def mono(path):
        decoded = subprocess.run([executable("ffmpeg"), "-v", "error", "-i", str(path),
            "-f", "f32le", "pipe:1"], capture_output=True, check=True)
        return np.frombuffer(decoded.stdout, dtype="<f4")
    expected = mono(full)[486_000:918_000]
    excerpt = mono(clip)
    assert excerpt.shape == expected.shape == (432_000,)
    assert np.corrcoef(expected, excerpt)[0, 1] > .995
    assert np.sqrt(np.mean((expected - excerpt) ** 2)) < .002
    info = probe(clip)
    stream = next(s for s in info["streams"] if s["codec_type"] == "audio")
    assert (stream["channels"], stream["sample_rate"], info["duration_us"]) == (1, "48000", 9_000_000)
    assert file_hash(mp3) == before


@pytest.mark.integration
def test_episode_reel_and_samples_encode_the_effective_chain_once(tmp_path):
    from rss2vid_local.media import capabilities, render, validate_rendered_streams
    from rss2vid_local.models import Clip, Cue
    from rss2vid_local.pipeline import snapshot
    from rss2vid_local.store import Store
    store = Store(tmp_path / "studio")
    job = store.create({"feed": audio.SHOW_FEED, "guid": "synthetic-only",
                       "url": "https://example.org/synthetic.wav", "title": "Cleanup timing fixture"})
    source = store.job_dir(job["id"]) / "source.wav"
    fixture_audio(source, duration=20)
    original_hash = file_hash(source)
    job.update(source=source.name, source_hash=original_hash, duration_us=20_000_000,
        tool_signature=json.dumps(capabilities(), sort_keys=True),
        cues=[Cue(start_us=0, end_us=20_000_000, text="Synthetic audio timing fixture.").model_dump()],
        clips=[Clip(start_us=3_000_000, end_us=18_000_000, title="Synthetic clip").model_dump()])
    store.save_pipeline(job)
    job = store.get(job["id"])
    cues = json.dumps(job["cues"], sort_keys=True)
    rows = []
    for output, sample in (("episode", False), ("episode", True),
                           (job["clips"][0]["id"], False), (job["clips"][0]["id"], True)):
        snap = snapshot(job, output, sample, 9_000_000 if sample else None, 5_000_000)
        artifact = render(store, job, snap, lambda *_: None)
        folder = store.job_dir(job["id"]) / artifact["directory"]
        video = folder / "video.mp4"
        vertical = output != "episode"
        width, height = (1080, 1920) if vertical else (1920, 1080)
        if sample:
            width, height = width // 2, height // 2
        duration = (snap["end_us"] - snap["start_us"]) / 1e6
        validate_rendered_streams(probe(video), width, height, duration)
        assert not (folder / "render-audio.wav").exists()
        reference_dir = tmp_path / f"reference-{len(rows)}"
        reference_dir.mkdir()
        reference, _, _ = audio.render_input(source, reference_dir, snap, 20_000_000, lambda *_: None)
        expected = samples(reference)
        encoded = samples(video)[:len(expected)]
        assert len(encoded) == len(expected)
        assert np.corrcoef(expected[:, 0], encoded[:, 0])[0, 1] > .995
        assert np.sqrt(np.mean((expected - encoded) ** 2)) < .003
        assert "Synthetic audio timing fixture." in (folder / "captions.srt").read_text(encoding="utf-8")
        rows.append(artifact)
    assert len(rows) == 4
    assert file_hash(source) == original_hash
    assert json.dumps(store.get(job["id"])["cues"], sort_keys=True) == cues
