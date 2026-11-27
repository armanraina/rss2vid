import pytest

from rss2vid_local.models import Cue, Clip, validate_edit
from rss2vid_local.store import Store, Conflict


def test_rejects_stale_edits(tmp_path):
    store = Store(tmp_path)
    job = store.create({"title": "Episode", "feed": "https://example.org/feed",
                        "guid": "opaque", "url": "https://example.org/a.mp3"})
    store.edit(job["id"], 0, {"title": "first"})
    with pytest.raises(Conflict):
        store.edit(job["id"], 0, {"title": "lost"})
    assert store.get(job["id"])["title"] == "first"


def test_rejects_overlapping_cues():
    with pytest.raises(ValueError, match="overlap"):
        validate_edit([Cue(start_us=0, end_us=2, text="A"),
                       Cue(start_us=1, end_us=3, text="B")], [], 10)


def test_rejects_short_clip():
    with pytest.raises(ValueError, match="15"):
        validate_edit([], [Clip(start_us=0, end_us=1, title="A")], 100)


def test_rejects_unconfirmed_identity():
    with pytest.raises(ValueError, match="confirm"):
        Cue(start_us=0, end_us=1, text="A", speaker="Someone")


def test_empty_caption_is_not_silently_removed():
    with pytest.raises(ValueError, match="text"):
        Cue(start_us=0, end_us=1, text="  ")


def test_only_numeric_speaker_labels_are_neutral():
    with pytest.raises(ValueError, match="confirm"):
        Cue(start_us=0, end_us=1, text="A", speaker="Speaker Someone")
    assert Cue(start_us=0, end_us=1, text="A", speaker="Speaker 1").speaker == "Speaker 1"


def test_stale_artifact_cannot_be_approved(tmp_path):
    from rss2vid_local.pipeline import snapshot, render_key
    store = Store(tmp_path)
    job = store.create({"title": "Episode", "feed": "f", "guid": "g", "url": "u"})
    job.update(duration_us=20_000_000, source_hash="source", tool_signature="tools",
               source="source.audio", stage="Editable")
    store.save_pipeline(job)
    snap = snapshot(store.get(job["id"]), "episode", False)
    root = store.job_dir(job["id"]) / "outputs" / render_key(snap)
    root.mkdir(parents=True)
    (root / "video.mp4").write_bytes(b"fixture")
    artifact = store.add_artifact(job["id"], snap, root, {"video.mp4": "invalid"})
    store.edit(job["id"], 0, {"title": "changed"})
    with pytest.raises(ValueError, match="stale"):
        store.decide(artifact["id"], "approved", "")
