from PIL import Image

from rss2vid_local.pipeline import snapshot
from rss2vid_local.production import read_settings, save_settings
from rss2vid_local.store import Store


def test_camera_style_inherits_without_changing_saved_waveform_choices(tmp_path):
    store = Store(tmp_path)
    job = store.create({"feed": "brand-feed", "url": "audio", "title": "Conversation"})
    assert read_settings(store, "show", "brand-feed")["values"]["camera_logo"] is True
    save_settings(store, "show", "brand-feed", 0, {"camera_logo": False, "camera_titles": False})
    assert store.get(job["id"])["camera_style"]["camera_logo"] is False
    save_settings(store, "episode", "brand-feed", job["revision"], {"camera_logo": True}, job["id"])
    current = store.get(job["id"])
    assert current["camera_style"]["camera_logo"] is True
    assert current["camera_style"]["camera_titles"] is False
    save_settings(store, "episode", "brand-feed", current["revision"], {"camera_logo": None}, job["id"])
    assert store.get(job["id"])["camera_style"]["camera_logo"] is False


def test_camera_brand_snapshot_has_confirmed_main_names_and_original_clock(tmp_path):
    store = Store(tmp_path)
    job = store.create({"feed": "brand-feed", "url": "audio", "title": "Conversation"})
    job.update(source_hash="a" * 64, duration_us=20_000_000,
               speakers=[{"id": "1" * 32, "name": "Confirmed person", "confirmed": True},
                         {"id": "2" * 32, "name": "Uncertain person", "confirmed": False},
                         {"id": "3" * 32, "name": "Played clip", "confirmed": True, "not_main": True}],
               speaker_turns=[{"speaker_id": str(i) * 32, "start_us": i * 1_000_000,
                               "end_us": (i + 1) * 1_000_000} for i in (1, 2, 3)],
               camera={"state": "ready", "recording": {"id": "4" * 32}, "alignment": {
                   "source_hash": "a" * 64, "start_us": 0, "end_us": 20_000_000,
                   "offset_us": 0, "spans": [{"start_us": 0, "end_us": 20_000_000}]}})
    waveform = snapshot(job, "episode", True, 0)
    value = snapshot(job, "camera", True, 0)
    assert "camera_style" not in waveform
    assert value["end_us"] - value["start_us"] == 10_000_000
    assert value["camera_style"]["names"] == [
        {"start_us": 1_000_000, "end_us": 2_000_000, "name": "Confirmed person"}]
    assert value["camera_style"]["opening_us"] == 0


def test_camera_brand_plate_and_titles_are_safe_and_independently_configurable(tmp_path):
    from rss2vid_local.camera_branding import plate, write_overlay
    logo = tmp_path / "logo.png"
    Image.new("RGB", (100, 100), "red").save(logo)
    snap = {"start_us": 0, "end_us": 10_000_000, "title": "A real conversation",
            "brand": {"show": "A podcast"}, "episode_header": "Episode 6",
            "camera_style": {"camera_logo": True, "camera_names": True, "camera_titles": True,
                             "camera_frame": True, "accent": "#83e6c2", "background": "#101d27",
                             "opening_us": 0, "ending_us": 60_000_000,
                             "names": [{"start_us": 4_000_000, "end_us": 7_000_000, "name": r"A {name}"}]}}
    image = plate(snap, 960, 540, logo)
    assert image.getpixel((55, 45))[:3] == (255, 0, 0)
    target = tmp_path / "camera-overlay.ass"
    write_overlay(target, snap, 960, 540)
    text = target.read_text()
    assert "A real conversation" in text and r"A \{name\}" in text
    snap["camera_style"].update(camera_logo=False, camera_names=False, camera_titles=False, camera_frame=False)
    assert plate(snap, 960, 540, logo).getbbox() is None
    write_overlay(target, snap, 960, 540)
    assert "Dialogue:" not in target.read_text()
