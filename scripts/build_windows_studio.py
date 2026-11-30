"""Build the portable Windows x64 review studio from tracked sources only."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import ensurepip
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import urllib.request
import zipfile

from pip._vendor.packaging.tags import sys_tags
from pip._vendor.packaging.utils import parse_wheel_filename


ROOT = Path(__file__).resolve().parents[1]
PACKAGING = ROOT / "packaging" / "windows"
PYTHON = "3.13.17"
EMBED_HASH = "9e35319bffedab8b36ad44d8f377cb4f1733bcec257a0b6d04d94f01486ddb38"
PIP_HASH = "fd7f4dfa8190e014013b9f08f3e973f4e4c26ffd179a204895533a7254813a70"
TEST_ONLY = {"iniconfig", "pluggy", "pygments", "pytest"}


def checked_zip(data, expected):
    if hashlib.sha256(data).hexdigest() != expected:
        raise ValueError("Unexpected archive hash; not building from unverified bytes")
    return zipfile.ZipFile(io.BytesIO(data))


def windows_lock():
    priorities = {tag: index for index, tag in enumerate(sys_tags())}

    def wheel(line):
        name, version = line.split("==")
        # Pin the official binary hash even when end users must use a mirror.
        with urllib.request.urlopen(f"https://pypi.org/pypi/{name}/{version}/json", timeout=30) as reply:
            release = json.load(reply)
        candidates = []
        for file in release["urls"]:
            if file["filename"].endswith(".whl"):
                tags = parse_wheel_filename(file["filename"])[3]
                rank = min((priorities[t] for t in tags if t in priorities), default=None)
                if rank is not None:
                    candidates.append((rank, file["filename"], file))
        if not candidates:
            raise ValueError(f"No Windows x64 wheel for {line}")
        file = min(candidates)[2]
        if file["yanked"]:
            raise ValueError(f"Refusing withdrawn {file['filename']}: {file.get('yanked_reason')}")
        return f"{line} --hash=sha256:{file['digests']['sha256']}", file["size"]

    pins = (ROOT / "requirements-local.lock").read_text().splitlines()
    with ThreadPoolExecutor(max_workers=6) as pool:
        rows = list(pool.map(wheel, (p for p in pins if p and p.split("==")[0].lower() not in TEST_ONLY)))
    size = sum(size for _, size in rows) / 1024**2
    return f"# Windows processing libraries: {size:.1f} MiB of binary wheels.\n" + "".join(
        line + "\n" for line, _ in rows)


def build(output):
    if sys.version_info[:3] != tuple(map(int, PYTHON.split("."))) or sys.platform != "win32" or not any(
            tag.platform == "win_amd64" and tag.abi == "cp313" for tag in sys_tags()):
        raise SystemExit(f"Build with official 64-bit CPython {PYTHON} for Windows.")
    npm = shutil.which("npm.cmd")
    if not npm:
        raise SystemExit("Install Node.js 22 with npm to build the Studio UI.")
    with tempfile.TemporaryDirectory() as work:
        work = Path(work)
        app = work / "RSS2Vid Studio"
        runtime = app / "runtime"
        runtime.mkdir(parents=True)
        with urllib.request.urlopen(f"https://www.python.org/ftp/python/{PYTHON}/python-{PYTHON}-embed-amd64.zip",
                                    timeout=60) as reply, checked_zip(reply.read(), EMBED_HASH) as archive:
            archive.extractall(runtime)
        wheel = Path(ensurepip.__file__).parent / "_bundled" / "pip-26.2.2-py3-none-any.whl"
        with checked_zip(wheel.read_bytes(), PIP_HASH) as archive:
            archive.extractall(runtime / "bootstrap")
        (runtime / "python313._pth").write_text(
            "python313.zip\n.\nbootstrap\n..\nLib/site-packages\n", encoding="ascii")

        tracked = subprocess.check_output(["git", "ls-files", "-z", "--", "rss2vid_local", "web"], cwd=ROOT)
        for relative in tracked.decode("utf-8").split("\0"):
            if not relative:
                continue
            if relative.startswith("web/"):
                dest = work / "source" / relative
            elif relative.endswith(".py") or relative.startswith("rss2vid_local/fonts/"):
                dest = app / relative
            else:
                continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / relative, dest)
        web = work / "source" / "web"
        subprocess.run([npm, "ci", "--no-audit", "--no-fund"], cwd=web, check=True)
        subprocess.run([npm, "run", "build"], cwd=web, check=True)
        shutil.copytree(web / "dist", app / "web" / "dist")
        notices = app / "licenses"
        notices.mkdir()
        for project in ("react", "react-dom", "scheduler", "vite"):
            license_file = "LICENSE.md" if project == "vite" else "LICENSE"
            shutil.copyfile(web / "node_modules" / project / license_file, notices / (project + ".txt"))
        shutil.copyfile(ROOT / "LICENSE", notices / "rss2vid.txt")
        for name in ("studio.py", "Start Studio.cmd", "Setup Studio.cmd"):
            shutil.copyfile(PACKAGING / name, app / name)
        shutil.copyfile(ROOT / "docs" / "windows-studio.md", app / "READ ME.txt")
        (app / "windows-requirements.lock").write_text(windows_lock(), encoding="utf-8")
        with zipfile.ZipFile(work / "studio.zip", "w", zipfile.ZIP_DEFLATED) as archive:
            for file in sorted(app.rglob("*")):
                if file.is_file():
                    archive.write(file, file.relative_to(work))
        output.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(work / "studio.zip", output)
    print(f"{output}: {output.stat().st_size:,} bytes, SHA-256 {hashlib.sha256(output.read_bytes()).hexdigest()}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "dist" / "RSS2Vid-Studio-Windows-x64.zip")
    build(parser.parse_args().output.resolve())
