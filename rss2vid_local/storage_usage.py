"""Bounded metadata-only accounting of the managed Studio data directory."""
import os
import stat
import time
from pathlib import Path
from threading import Lock


CACHE_SECONDS = 5


def _linked(info):
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def measure_usage(root, *, max_entries=100_000, max_seconds=1.0):
    result = {"state": "complete", "bytes": 0, "files": 0, "excluded_links": 0,
              "errors": 0, "limited": False, "measured_at": time.time()}
    root = Path(os.path.abspath(root))
    try:
        # A misconfigured --data must not turn diagnostics into a home/repository scan.
        if root in (Path(root.anchor), Path.home(), Path.home().parent) or (
                root.drive.startswith("\\\\") and not root.drive.startswith("\\\\?\\") or
                root.drive.upper().startswith("\\\\?\\UNC\\")):
            return {**result, "state": "unavailable", "bytes": None, "reason": "Data folder is not isolated; usage was not scanned."}
        try:
            (root / ".git").lstat()
        except FileNotFoundError:
            pass
        else:
            return {**result, "state": "unavailable", "bytes": None, "reason": "Data folder is not isolated; usage was not scanned."}
        info = root.lstat()
        if _linked(info) or not stat.S_ISDIR(info.st_mode):
            return {**result, "state": "unavailable", "bytes": None, "reason": "Managed data folder is unavailable."}
        root = root.resolve(strict=True)
    except OSError:
        return {**result, "state": "unavailable", "bytes": None, "reason": "Managed data folder could not be measured."}
    pending, seen, entries = [root], set(), 0
    deadline = time.monotonic() + max_seconds
    while pending:
        if time.monotonic() >= deadline or entries >= max_entries:
            result["limited"] = True
            break
        directory = pending.pop()
        try:
            if _linked(directory.lstat()) or not directory.resolve(strict=True).is_relative_to(root):
                result["excluded_links"] += 1
                continue
            with os.scandir(directory) as children:
                for child in children:
                    if time.monotonic() >= deadline or entries >= max_entries:
                        result["limited"] = True
                        break
                    entries += 1
                    try:
                        info = child.stat(follow_symlinks=False)
                        if _linked(info):
                            result["excluded_links"] += 1
                        elif stat.S_ISDIR(info.st_mode):
                            pending.append(Path(child.path))
                        elif stat.S_ISREG(info.st_mode):
                            # Windows DirEntry.stat omits file IDs; regular stat
                            # is needed to recognize hard links without reading bytes.
                            if not info.st_ino:
                                info = os.stat(child.path, follow_symlinks=False)
                                if _linked(info):
                                    result["excluded_links"] += 1
                                    continue
                                if not stat.S_ISREG(info.st_mode):
                                    result["errors"] += 1
                                    continue
                            identity = (info.st_dev, info.st_ino) if info.st_ino else os.path.normcase(child.path)
                            if identity not in seen:
                                seen.add(identity)
                                result["bytes"] += info.st_size
                                result["files"] += 1
                    except OSError:
                        result["errors"] += 1
        except OSError:
            result["errors"] += 1
        if result["limited"]:
            break
    if result["limited"] or result["errors"]:
        result["state"] = "partial" if result["files"] else "unavailable"
        result["reason"] = "Some entries changed, could not be read, or exceeded the bounded scan."
        if not result["files"]:
            result["bytes"] = None
    return result


class UsageCache:
    def __init__(self, root):
        self.root, self.value, self.expires = root, None, 0
        self.lock = Lock()

    def read(self):
        with self.lock:
            cached = self.value is not None and time.monotonic() < self.expires
            if not cached:
                self.value = measure_usage(self.root)
                self.expires = time.monotonic() + CACHE_SECONDS
            return {**self.value, "cached": cached}
