"""Short, offline MOV/RSS fixture with independent picture and audio timing markers."""
import json
import shutil
import subprocess
import wave

import numpy as np
import pytest

from rss2vid_local import camera
from rss2vid_local.catalog import remember
from rss2vid_local.library import remember_feed
from rss2vid_local.media import FONT, capabilities, command, executable, probe, render
from rss2vid_local.models import Cue, file_hash
from rss2vid_local.pipeline import snapshot
from rss2vid_local.store import Store


def fixture(root):
    root.mkdir(exist_ok=True, parents=True)
    store = Store(root / "studio")
    feed = "https://example.org/camera-verification/feed"
    episode = {"title": "Synthetic studio conversation", "feed": feed, "show": "Camera verification",
               "guid": "synthetic", "date": "Sun, 21 May 2023 00:10:00 GMT",
               "url": "https://example.org/camera-verification/audio.mp3"}
    value = {"episodes": [episode], "show": episode["show"]}
    remember(store, feed, value)
    remember_feed(store, feed, value)
    job = store.create(episode)
    rate, duration = 16000, 25
    t = np.arange(rate * duration) / rate
    rng = np.random.default_rng(53523)
    bins = np.arange(0, duration + .25, .25)
    hz = np.interp(t, bins, rng.uniform(135, 480, len(bins)))
    envelope = np.interp(t, bins, rng.uniform(.03, .4, len(bins))) * (.25 + .75 * np.sin(t * (6 + t / 9)) ** 2)
    phase = np.cumsum(hz) * (2 * np.pi / rate)
    sound = envelope * (np.sin(phase) + .4 * np.sin(2 * phase) + .25 * np.sin(4 * phase))
    # A louder "live sponsor read" is in both recordings; no edit or replacement.
    sound[(t >= 8) & (t < 16)] *= 1.4
    rss_wav = root / "synthetic.wav"
    with wave.open(str(rss_wav), "wb") as stream:
        stream.setparams((1, 2, rate, 0, "NONE", "not compressed"))
        stream.writeframes((sound * 32767).astype("<i2").tobytes())
    source = store.job_dir(job["id"]) / "synthetic.mp3"
    command(["ffmpeg", "-v", "error", "-i", str(rss_wav), "-ar", "44100", "-b:a", "128k", str(source)])
    target = root / "synthetic-camera.mov"
    shutil.copy(FONT, root / "fixture.ttf")
    video = ("drawbox=color=0x304e9a:t=fill:enable='gte(t,6)',"
             "drawbox=color=0x178455:t=fill:enable='gte(t,14)',"
             "drawtext=fontfile=fixture.ttf:text='SYNTHETIC CAMERA':fontsize=28:fontcolor=white:x=36:y=34,"
             "drawtext=fontfile=fixture.ttf:text='Opening':fontsize=20:fontcolor=white:x=36:y=188:enable='lt(t,6)',"
             "drawtext=fontfile=fixture.ttf:text='Live sponsor read':fontsize=20:fontcolor=white:x=36:y=188:"
             "enable='between(t,6,14)',drawtext=fontfile=fixture.ttf:text='Back to the conversation':"
             "fontsize=20:fontcolor=white:x=36:y=188:enable='gte(t,14)',"
             "select='not(mod(n,2))+not(mod(n,7))'")
    command(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i", "color=c=0x9a322c:s=432x244:r=48:d=21",
             "-ss", "2", "-t", "21", "-i", str(rss_wav), "-f", "lavfi", "-i", "sine=f=3800:r=16000:d=21",
             "-filter_complex", "[1:a][2:a]amix=inputs=2:weights='1 2'[scratch]",
             "-map", "0:v", "-vf", video, "-fps_mode", "vfr", "-map", "[scratch]", "-c:a", "aac",
             "-c:v", "libx264", "-threads", "2", "-metadata", "creation_time=2023-05-21T00:07:17Z",
             "-metadata", "title=Synthetic studio conversation", "-pix_fmt", "yuv420p", str(target)], cwd=root)
    job.update(source=source.name, source_hash=file_hash(source), duration_us=duration * 1_000_000,
               tool_signature=json.dumps(capabilities(), sort_keys=True),
               cues=[Cue(start_us=8_000_000, end_us=11_000_000, text="Synthetic live sponsor read.").model_dump()],
               stage="Editable")
    store.save_pipeline(job)
    return store, store.get(job["id"]), target, sound


def decode(path, args):
    return subprocess.run([executable("ffmpeg"), "-nostdin", "-v", "error", "-i", str(path),
                           *args, "pipe:1"], capture_output=True, check=True).stdout


@pytest.mark.integration
def test_full_and_sample_camera_encodes_keep_rss_audio_and_source_clock(tmp_path):
    store, job, path, original = fixture(tmp_path)
    selected = camera.register(store, job["episode"]["feed"], path)
    assert len(selected["suggestions"]) == 1
    camera.bind(store, job["episode"]["feed"], selected["suggestions"][0]["identity"], selected["id"])
    camera.measure(store, job, {"recording_id": selected["id"]}, lambda *_: None)
    job = store.get(job["id"])
    alignment = job["camera"]["alignment"]
    assert abs(alignment["offset_us"] + 2_000_000) < 70_000
    assert 1.9e6 <= alignment["start_us"] <= 2.3e6 and 22.7e6 <= alignment["end_us"] <= 23.1e6
    sample = render(store, job, snapshot(job, "camera", True, 7_000_000, 3_000_000), lambda *_: None)
    with pytest.raises(ValueError, match="non-final sample"):
        store.decide(sample["id"], "approved", "")
    with pytest.raises(ValueError, match="coverage"):
        snapshot(job, "camera", True, 0, 1_000_000)
    final = render(store, job, snapshot(job, "camera", False), lambda *_: None)
    movie = store.verified_dir(final) / "video.mp4"
    info = probe(movie)
    assert len(info["streams"]) == 2 and abs(info["duration_us"] - 25_000_000) < 50_000
    audio = np.frombuffer(decode(movie, ["-map", "0:a", "-ac", "1", "-ar", "16000", "-f", "f32le"]), dtype="<f4")
    for start in (0, 8, 16, 24):
        x, y = original[start*16000:(start+1)*16000], audio[start*16000:(start+1)*16000]
        assert np.corrcoef(x, y)[0, 1] > .98
        assert abs(np.linalg.norm(y) / np.linalg.norm(x) - 1) < .15
    # The scratch-only 3.8 kHz pilot must not leak into the final mix.
    assert abs(np.fft.rfft(audio[9*16000:10*16000])[3800]) < 2
    def center_color(seconds):
        raw = decode(movie, ["-ss", str(seconds), "-frames:v", "1", "-vf", "crop=32:32,scale=1:1",
                             "-pix_fmt", "rgb24", "-f", "rawvideo"])
        return list(raw)
    for seconds in (.5, 24.5):
        assert max(center_color(seconds)) < 65, "Expected the existing waveform plate outside camera coverage"
    for seconds, channel in ((7.90, 0), (8.10, 2), (15.90, 2), (16.10, 1)):
        rgb = center_color(seconds)
        assert rgb.index(max(rgb)) == channel and max(rgb) > 95, (seconds, rgb)


@pytest.mark.integration
def test_measured_clock_rate_and_unmatched_interior_survive_preview_seeking(tmp_path):
    store = Store(tmp_path / "studio")
    feed = "https://example.org/clock/feed"
    job = store.create({"feed": feed, "guid": "clock", "title": "Clock fixture", "url": feed + ".wav"})
    audio = store.job_dir(job["id"]) / "source.wav"
    command(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=f=110:r=8000:d=96", str(audio)])
    movie = tmp_path / "clock.mov"
    command(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=c=blue:s=96x64:r=50:d=96.2",
             "-i", str(audio), "-vf", "drawbox=color=lime:t=fill:enable='gte(t,90.12)'",
             "-c:v", "libx264", "-threads", "2", "-c:a", "aac", str(movie)])
    job.update(source=audio.name, source_hash=file_hash(audio), duration_us=96_000_000,
               tool_signature=json.dumps(capabilities(), sort_keys=True))
    store.save_pipeline(job)
    selected = camera.register(store, feed, movie)
    from rss2vid_local.catalog import episode_identity
    with store.connection() as db:
        identity = episode_identity(db, job["episode"])
    camera.bind(store, feed, identity, selected["id"])
    # Pin a measured transform to isolate the renderer from the DSP tests.
    sync = {"source_hash": job["source_hash"], "start_us": 0, "end_us": 96_000_000,
            "offset_us": 0, "rate_ppm": 1333, "spans": [
                {"start_us": 0, "end_us": 89_200_000}, {"start_us": 89_700_000, "end_us": 96_000_000}]}
    with store.connection() as db:
        db.execute("UPDATE camera_links SET alignment=?", (json.dumps(sync),))
    job = store.get(job["id"])
    with pytest.raises(ValueError, match="coverage"):
        snapshot(job, "camera", True, 89_450_000, 1_000_000)
    snap = snapshot(job, "camera", True, 88_500_000, 3_000_000)
    artifact = render(store, job, snap, lambda *_: None)
    out = store.verified_dir(artifact) / "video.mp4"
    for when, channel in ((.5, 2), (.95, None), (1.4, 2), (1.56, 1)):
        pixel = list(decode(out, ["-ss", str(when), "-frames:v", "1", "-vf", "crop=32:32,scale=1:1",
                                  "-pix_fmt", "rgb24", "-f", "rawvideo"]))
        if channel is None:
            assert max(pixel) < 70
        else:
            assert pixel[channel] > 170
