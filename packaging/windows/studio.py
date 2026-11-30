"""First-run provisioning and launch for the extracted Windows distribution."""
import argparse
import os
from pathlib import Path
import subprocess
import sys
import tempfile


ROOT = Path(__file__).resolve().parent
PACKAGES = ROOT / "runtime" / "Lib" / "site-packages"
TOOLS = ROOT / "tools"
PYPI = "https://pypi.org/simple"
MIRROR = "https://pypi.tuna.tsinghua.edu.cn/simple"


def install(index):
    if PACKAGES.exists():
        print("Libraries already installed. To reinstall, extract a fresh copy; jobs live separately.")
        return
    lock = ROOT / "windows-requirements.lock"
    print(lock.read_text(encoding="utf-8").splitlines()[0].removeprefix("# "), flush=True)
    PACKAGES.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=PACKAGES.parent) as tmp:
        target = Path(tmp) / "packages"
        wheels = ROOT / "wheels"
        source = ["--no-index", "--find-links", str(wheels)] if wheels.is_dir() else ["--index-url", index]
        # Do not let a user/global pip config supply extra indexes or install outside this copy.
        env = {**os.environ, "PIP_CONFIG_FILE": os.devnull}
        subprocess.run([sys.executable, "-m", "pip", "--isolated", "--disable-pip-version-check",
                        "install", "--no-cache-dir", "--no-compile", "--only-binary=:all:",
                        "--require-hashes", "--target", str(target), *source, "-r", str(lock)],
                       env=env, check=True)
        target.rename(PACKAGES)
    print("Libraries installed. No speech or speaker models have been downloaded.")


def studio_command(data, *args):
    # A new interpreter also picks up the packages just installed in the Setup menu.
    return subprocess.call([sys.executable, "-m", "rss2vid_local", "--data", str(data), *args])


def setup(data):
    size = (ROOT / "windows-requirements.lock").read_text(encoding="utf-8").splitlines()[0].removeprefix("# ")
    while True:
        print(f"\nData: {data}\n{size} Includes faster-whisper's voice-activity detector.\n"
              "1  Install these processing libraries (public PyPI; no user media sent)\n"
              "2  Download speech model (~486 MB, MIT, Hugging Face)\n"
              "3  Download optional speaker models (~47 MB, MIT/Apache-2.0, GitHub)\n"
              "4  Check FFmpeg and fonts (doctor)\n"
              "5  Install libraries via Tsinghua University PyPI mirror (same pinned hashes)\n"
              "6  Install/update daily Windows task for feeds you enrolled in Studio\n"
              "7  Remove the daily Windows task for this data folder\n"
              "0  Exit")
        option = input("Choose: ").strip()
        if option == "0":
            return
        if option in ("1", "5"):
            try:
                install(PYPI if option == "1" else MIRROR)
            except subprocess.CalledProcessError:
                print("Installation failed; nothing was activated. Check the error and retry.")
        elif option in ("2", "3", "4"):
            if not PACKAGES.is_dir():
                print("Install the processing libraries first.")
                continue
            command = {"2": ("model-download", "--consent"), "3": ("speaker-model-download", "--consent"),
                       "4": ("doctor",)}[option]
            if studio_command(data, *command):
                print("Action failed. Check the error above before retrying.")
        elif option in ("6", "7"):
            if not PACKAGES.is_dir():
                print("Install the processing libraries first.")
                continue
            action = "install" if option == "6" else "remove"
            args = ["--at", input("Daily local time (HH:MM): ").strip()] if option == "6" else []
            if subprocess.call([sys.executable, str(ROOT / "studio.py"), action, "--data", str(data), *args]):
                print("Schedule change failed. Inspect the error above.")
        else:
            print("Choose a number from the menu.")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["start", "setup", "scan", "install", "remove"])
    parser.add_argument("--data", type=Path, default=Path(os.environ["LOCALAPPDATA"]) / "rss2vid" / "Studio")
    parser.add_argument("--port", type=int, default=8766)
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--at", default="09:00", help="Daily local time when installing a Windows task")
    args = parser.parse_args()
    if TOOLS.is_dir():
        os.environ["PATH"] = str(TOOLS) + os.pathsep + os.environ.get("PATH", "")
    os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
    os.environ["HF_HUB_DISABLE_IMPLICIT_TOKEN"] = "1"
    if args.action == "setup":
        setup(args.data.resolve())
        return
    if not PACKAGES.is_dir():
        raise SystemExit("First run: double-click Setup Studio.cmd and choose 1 to install the libraries.")
    if args.action in ("scan", "install", "remove"):
        from rss2vid_local.daily import manage_schedule, scan_once
        try:
            if args.action == "scan":
                raise SystemExit(scan_once(args.data.resolve()))
            manage_schedule(args.data.resolve(), args.action, args.at, launcher=__file__)
        except (ValueError, OSError, subprocess.CalledProcessError) as exc:
            raise SystemExit(f"RSS2Vid: {exc}") from exc
        return
    if not (ROOT / "web" / "dist" / "index.html").is_file():
        raise SystemExit("Built Studio UI missing. Extract the entire ZIP into a fresh folder.")
    print(f"Studio data: {args.data.resolve()}", flush=True)
    from rss2vid_local.__main__ import main as launch
    launch(["--data", str(args.data.resolve()), "serve", "--port", str(args.port), "--stop-on-enter",
            *([] if args.no_browser else ["--open-browser"])])


if __name__ == "__main__":
    main()
