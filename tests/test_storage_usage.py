import os
from contextlib import contextmanager

import pytest

from rss2vid_local import storage_usage


def test_managed_scope_and_hardlinks_without_opening_contents(tmp_path, monkeypatch):
    root = tmp_path / "Studio-data"
    expected = 0
    for relative, size in (("downloads/a.mp3", 3), ("models/model.bin", 5),
                           ("jobs/import.wav", 7), ("outputs/video.mp4", 11),
                           ("cache/preview.mp4", 13), ("review.sqlite3", 17), ("exports/video.mp4", 19)):
        file = root / relative
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(b"x" * size)
        expected += size
    os.link(root / "outputs" / "video.mp4", root / "outputs" / "same-file.mp4")
    (tmp_path / "external-recording.mp4").write_bytes(b"x" * 10_000)
    (tmp_path / "runtime.exe").write_bytes(b"x" * 20_000)
    monkeypatch.setattr("pathlib.Path.open", lambda *a, **k: pytest.fail("Metadata only; never open files"))
    result = storage_usage.measure_usage(root)
    assert result["state"] == "complete"
    assert result["bytes"] == expected
    assert result["files"] == 7
    assert result["errors"] == 0


def test_external_links_are_not_traversed(tmp_path, monkeypatch):
    import subprocess
    root, external = tmp_path / "Studio-data", tmp_path / "external"
    root.mkdir()
    external.mkdir()
    (root / "owned").write_bytes(b"abc")
    (external / "recording").write_bytes(b"x" * 1000)
    link = root / "outside"
    if os.name == "nt":
        def quote(value):
            return "'" + str(value).replace("'", "''") + "'"
        subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command",
                        f"New-Item -ItemType Junction -Path {quote(link)} -Target {quote(external)} | Out-Null"],
                       check=True, capture_output=True)
    else:
        link.symlink_to(external, target_is_directory=True)
    original = os.scandir
    visited = []
    def scan(path):
        visited.append(path)
        assert path != link and path != external
        return original(path)
    monkeypatch.setattr(storage_usage.os, "scandir", scan)
    result = storage_usage.measure_usage(root)
    assert result["state"] == "complete"
    assert result["bytes"] == 3
    assert result["excluded_links"] == 1
    assert visited == [root]
    assert storage_usage.measure_usage(link)["state"] == "unavailable"


def test_empty_missing_and_broad_roots_are_not_false_zero(tmp_path, monkeypatch):
    root = tmp_path / "Studio-data"
    root.mkdir()
    assert storage_usage.measure_usage(root)["bytes"] == 0
    missing = storage_usage.measure_usage(tmp_path / "missing")
    assert missing["state"] == "unavailable" and missing["bytes"] is None
    monkeypatch.setattr(storage_usage.os, "scandir", lambda *a: pytest.fail("Do not scan broad roots"))
    assert storage_usage.measure_usage(os.path.expanduser("~"))["bytes"] is None
    (root / ".git").write_text("gitdir: fixture")
    assert storage_usage.measure_usage(root)["state"] == "unavailable"


def test_bounded_and_changing_files_report_partial_estimate(tmp_path, monkeypatch):
    root = tmp_path / "Studio-data"
    root.mkdir()
    (root / "owned").write_bytes(b"abc")
    (root / "changing").write_bytes(b"lost")
    result = storage_usage.measure_usage(root, max_entries=1)
    assert result["state"] == "partial" and result["limited"] and result["bytes"] > 0
    exhausted = storage_usage.measure_usage(root, max_seconds=0)
    assert exhausted["state"] == "unavailable" and exhausted["bytes"] is None and exhausted["limited"]
    original = os.scandir
    class Changing:
        def stat(self, **kwargs):
            raise FileNotFoundError("Synthetic concurrent removal")
    @contextmanager
    def scan(path):
        with original(path) as entries:
            yield (Changing() if entry.name == "changing" else entry for entry in entries)
    monkeypatch.setattr(storage_usage.os, "scandir", scan)
    partial = storage_usage.measure_usage(root)
    assert partial["state"] == "partial" and partial["bytes"] == 3 and partial["errors"] == 1
    assert partial["reason"]


def test_unreadable_data_is_unavailable_not_empty(tmp_path, monkeypatch):
    def denied(path):
        raise PermissionError("Synthetic unavailable directory")
    monkeypatch.setattr(storage_usage.os, "scandir", denied)
    result = storage_usage.measure_usage(tmp_path)
    assert result["state"] == "unavailable" and result["bytes"] is None and result["errors"] == 1


def test_usage_cache_does_not_scan_at_creation_or_repeat_within_window(tmp_path, monkeypatch):
    clock, calls = [100], []
    monkeypatch.setattr(storage_usage.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(storage_usage, "measure_usage", lambda root: calls.append(root) or {"bytes": len(calls)})
    cache = storage_usage.UsageCache(tmp_path)
    assert calls == []
    assert cache.read() == {"bytes": 1, "cached": False}
    assert cache.read() == {"bytes": 1, "cached": True}
    assert calls == [tmp_path]
    clock[0] += storage_usage.CACHE_SECONDS
    assert cache.read() == {"bytes": 2, "cached": False}
