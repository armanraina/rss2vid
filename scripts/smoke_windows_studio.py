"""Verify a release ZIP in an empty non-checkout, without host Python/Node/Git on PATH.

Requires Windows x64, FFmpeg/ffprobe on PATH and network for explicit provisioning.
--full also downloads the ASR/speaker models and exercises the real queued media workflow.
"""
import argparse
from contextlib import closing, contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import socket
import sqlite3
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
import zipfile


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--full", action="store_true")
    parser.add_argument("--mirror", action="store_true", help="Explicitly choose Setup's alternative PyPI mirror")
    parser.add_argument("--wheelhouse", type=Path, help="Provision from a local directory of pinned wheels instead")
    parser.add_argument("--browser", type=Path, help="Also open the relaunched UI in headless Edge/Chrome")
    args = parser.parse_args()
    # Windows executable search may otherwise prefer the legacy ffmpeg.exe in the checkout.
    media = next(((Path(folder) / "ffmpeg.exe").resolve().parent for folder in os.get_exec_path()
                  if Path(folder).is_absolute() and (Path(folder) / "ffmpeg.exe").is_file()
                  and (Path(folder) / "ffprobe.exe").is_file()), None)
    assert media and (media / "ffprobe.exe").is_file(), "Put a modern FFmpeg/ffprobe pair on PATH"
    with tempfile.TemporaryDirectory(prefix="RSS2Vid extracted ") as tmp:
        root = Path(tmp)
        with zipfile.ZipFile(args.archive) as z:
            names = [name.removeprefix("RSS2Vid Studio/") for name in z.namelist()]
            assert all(name.startswith("RSS2Vid Studio/") for name in z.namelist())
            assert set(name.split("/")[0] for name in names) == {
                "runtime", "rss2vid_local", "web", "licenses", "windows-requirements.lock",
                "Setup Studio.cmd", "Start Studio.cmd", "studio.py", "READ ME.txt"}
            assert not any(name.lower().endswith((".sqlite3", ".onnx", ".bin", "ffmpeg.exe", "ffprobe.exe"))
                           or "/site-packages/" in name.lower() or "/node_modules/" in name for name in names)
            for name in ("web/dist/index.html", "runtime/LICENSE.txt", "licenses/react.txt",
                         "rss2vid_local/fonts/OFL.txt", "rss2vid_local/fonts/OFL-NotoSerif.txt"):
                assert name in names
            z.extractall(root)
        app = root / "RSS2Vid Studio"
        if args.wheelhouse:
            shutil.copytree(args.wheelhouse, app / "wheels")
        python = app / "runtime" / "python.exe"
        profile = root / "user"
        data = profile / "local" / "rss2vid" / "Studio"
        system = Path(os.environ["SystemRoot"]) / "System32"
        env = {k: os.environ[k] for k in ("SystemRoot", "SystemDrive", "COMSPEC", "WINDIR", "PATHEXT")}
        env.update(PATH=f"{media};{system}", USERPROFILE=str(profile), LOCALAPPDATA=str(profile / "local"),
                   APPDATA=str(profile / "roaming"), TEMP=str(root / "temp"), TMP=str(root / "temp"))
        Path(env["TEMP"]).mkdir()
        assert not data.exists()
        # Use the same entry points as double-clicking; neither cmd nor the app inherits developer PATH/PYTHONPATH.
        def batch(name, *flags):
            return [env["COMSPEC"], "/d", "/c", "call", name, *flags]

        first = subprocess.run([python, app / "studio.py", "start"], cwd=app, env=env,
                               capture_output=True, timeout=15)
        assert first.returncode and b"Setup Studio.cmd" in first.stderr and not data.exists()
        choices = ["5" if args.mirror else "1", "4", *(["2", "3"] if args.full else []), "0"]
        subprocess.run(batch("Setup Studio.cmd"), input="\n".join(choices) + "\n", text=True,
                       env=env, cwd=app, check=True, timeout=1800)
        assert (app / "runtime" / "Lib" / "site-packages").is_dir()
        assert (data / "model.json").exists() == args.full
        assert (data / "speaker-model.json").exists() == args.full
        env.update(HF_HUB_OFFLINE="1", HTTP_PROXY="http://127.0.0.1:9", HTTPS_PROXY="http://127.0.0.1:9",
                   ALL_PROXY="http://127.0.0.1:9", NO_PROXY="127.0.0.1")
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        url = f"http://127.0.0.1:{port}"
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

        def raw(path, method="GET", body=None, headers=None):
            request = urllib.request.Request(url + path, json.dumps(body).encode() if body is not None else None,
                                             {"Content-Type": "application/json", "Origin": url, **(headers or {})},
                                             method=method)
            with opener.open(request, timeout=15) as result:
                return result.read()

        def api(*args, **kwargs):
            return json.loads(raw(*args, **kwargs))

        def verify_publishing_idle():
            account = api("/api/youtube/status")
            assert account["configured"] is False and account["channel"] is None, account
            batch_state = api("/api/batch")
            assert not batch_state["feeds"] and not batch_state["items"], batch_state
            database = (data / "review.sqlite3").as_uri() + "?mode=ro"
            with closing(sqlite3.connect(database, uri=True)) as db:
                assert not db.execute("SELECT 1 FROM youtube_transfers LIMIT 1").fetchone(), "Unexpected transfer"
                assert not db.execute("SELECT 1 FROM tasks WHERE kind IN ('youtube-upload', 'batch_private') "
                                      "LIMIT 1").fetchone(), "Unexpected upload task"

        @contextmanager
        def running():
            proc = subprocess.Popen(batch("Start Studio.cmd", "--no-browser", "--port", str(port)),
                                    cwd=app, env=env, stdin=subprocess.PIPE, text=True)
            try:
                for _ in range(120):
                    try:
                        html = raw("/").decode()
                    except urllib.error.URLError:
                        if proc.poll() is not None:
                            raise AssertionError(f"Launcher exited with code {proc.returncode}")
                        time.sleep(.25)
                    else:
                        break
                else:
                    raise AssertionError("Extracted Studio did not become ready")
                script = re.search(r'<script[^>]+src="([^"]+\.js)"', html)
                assert script and raw(script[1])
                yield
            finally:
                if proc.poll() is None:
                    try:
                        proc.communicate("\n", timeout=30)
                    except subprocess.TimeoutExpired:
                        subprocess.run([python, "-c",
                                        "import psutil,sys; p=psutil.Process(int(sys.argv[1])); "
                                        "owned=[*reversed(p.children(recursive=True)),p]; "
                                        "[c.kill() for c in owned if c.is_running()]; psutil.wait_procs(owned,10)",
                                        str(proc.pid)], cwd=app, env=env, check=True)
                        raise
                assert proc.returncode == 0, f"Launcher exit code: {proc.returncode}"
            with socket.socket() as probe:
                assert probe.connect_ex(("127.0.0.1", port)) != 0, "Enter did not stop the server"

        with running():
            assert api("/api/jobs") == []
            for _ in range(60):
                if (data / "worker.lock").exists():
                    break
                time.sleep(.25)
            else:
                raise AssertionError("Worker never started; inspect worker.log and launcher stdin inheritance")
            status = api("/api/status")
            assert not status["error"] and status["tools"]["ffmpeg"] and status["uploads"] is True, status
            assert status["model_ready"] == args.full and status["speaker_model_ready"] == args.full, status
            verify_publishing_idle()
            for headers in ({"Origin": "https://example.org"}, {"Host": "example.org"},
                            {"Sec-Fetch-Site": "cross-site"}):
                try:
                    raw("/api/jobs", headers=headers)
                except urllib.error.HTTPError as error:
                    assert error.code == 403
                else:
                    raise AssertionError(f"Expected forbidden: {headers}")
            job = api("/api/jobs", "POST", {"rights_confirmed": True, "episode": {
                "feed": "https://example.org/fixture.xml", "url": "https://example.org/fixture.wav",
                "title": "Original local test narration", "show": "Packaging test"}})
            job_url = f"/api/jobs/{job['id']}"
            if args.full:
                # Intake supports public HTTPS enclosures only. Seed just the downloaded source;
                # never download a third-party recording or weaken intake to accept a local URL.
                wav = data / "jobs" / job["id"] / "fixture.wav"
                speech = ("This is an original recording for the local review studio. "
                          "First we listen to the recording. Next we correct the caption and select a clip. "
                          "Then we render a video and approve the result before we export a local copy. "
                          "The application never uploads the recording.")
                subprocess.run([system / "WindowsPowerShell" / "v1.0" / "powershell.exe", "-NoProfile", "-Command",
                                "Add-Type -AssemblyName System.Speech; "
                                "$s=[System.Speech.Synthesis.SpeechSynthesizer]::new(); "
                                "$s.SetOutputToWaveFile($env:FIXTURE); $s.Speak($env:NARRATION); $s.Dispose()"],
                               env={**env, "FIXTURE": str(wav), "NARRATION": speech}, cwd=app, check=True)
                subprocess.run([python, "-c", """
import json, sys
from pathlib import Path
from rss2vid_local.catalog import remember
from rss2vid_local.store import Store
from rss2vid_local.media import capabilities, probe
from rss2vid_local.models import file_hash
s = Store(Path(sys.argv[1])); j = s.get(sys.argv[2]); p = s.job_dir(j['id']) / 'fixture.wav'
remember(s, j['episode']['feed'], {'episodes': [j['episode']]})
j.update(source=p.name, source_hash=file_hash(p), duration_us=probe(p)['duration_us'],
         tool_signature=json.dumps(capabilities(), sort_keys=True), stage='Downloaded')
s.save_pipeline(j)
""", data, job["id"]], env=env, cwd=app, check=True)

                def complete(path, body=None):
                    task_id = api(job_url + path, "POST", body)["task_id"]
                    for _ in range(1200):
                        saved = api(job_url)
                        task = next(t for t in saved["tasks"] if t["id"] == task_id)
                        if task["status"] not in ("queued", "running"):
                            assert task["status"] == "succeeded", task
                            return saved
                        time.sleep(.5)
                    raise AssertionError(f"Timed out: {path}")

                job = complete("/prepare/transcribe")
                assert job["cues"] and job["asr"]["compute_type"] == "int8"
                job = complete("/speakers/detect", {"revision": job["revision"]})
                # A detected voice is not an identified person. Explicitly exclude our
                # synthetic narration from portraits before asking for a full render.
                assert not job["speaker_readiness"]["ready"], "Expected the test narration to require review"
                try:
                    api(job_url + "/render", "POST", {"revision": job["revision"]})
                except urllib.error.HTTPError as error:
                    assert error.code == 400 and "Speaker review required" in json.load(error)["detail"]
                else:
                    raise AssertionError("Final render accepted unresolved narration")
                job["cues"][0]["text"] = "Original packaging verification caption."
                job = api(job_url, "PATCH", {"revision": job["revision"], "cues": job["cues"],
                                              "speakers": [{**s, "not_main": True} for s in job["speakers"]]})
                if any(not g["speaker_id"] for g in job["speaker_readiness"]["unresolved"]):
                    api(f"/api/library/jobs/{job['id']}/unclustered", "POST",
                        {"revision": job["revision"], "not_main": True})
                    job = api(job_url)
                assert job["speaker_readiness"]["ready"]
                job = complete("/render", {"revision": job["revision"], "output_id": "episode"})
                artifact, = job["artifacts"]
                output = f"/api/artifacts/{artifact['id']}"
                assert b"Original packaging" in raw(output + "/captions.srt")
                video = raw(output + "/video.mp4")
                assert video[4:8] == b"ftyp"
                api(output + "/decision", "POST", {"decision": "approved", "note": "Fixture only"})
                exported = Path(api(f"/api/library/jobs/{job['id']}/export", "POST",
                                    {"artifact_id": artifact["id"]})["directory"])
                copy, = exported.rglob("video.mp4")
                assert hashlib.sha256(video).digest() == hashlib.sha256(copy.read_bytes()).digest()
                print(f"Offline CPU ASR: {len(job['cues'])} cues; speaker analysis, edit, final render,"
                      f" approval and export: {len(video):,} MP4 bytes.", flush=True)
        with running():
            saved = api(job_url)
            assert saved["id"] == job["id"]
            if args.full:
                assert saved["artifacts"][0]["decision"] == "approved" and copy.is_file()
            if args.browser:
                # Only this external verifier uses the maintainer's Node/Playwright.
                node = shutil.which("node.exe")
                assert node, "--browser requires Node and npm ci in web for the test driver"
                verifier = Path(__file__).resolve().parents[1] / "web" / "standalone-smoke.mjs"
                # Windows Edge requires the real OS shell-folder paths to start; Playwright
                # supplies its own disposable browser profile. The Studio keeps the empty test user.
                browser_env = {**env, **{k: os.environ[k] for k in (
                    "USERPROFILE", "APPDATA", "LOCALAPPDATA", "ProgramFiles", "ProgramFiles(x86)",
                    "ProgramW6432", "ProgramData", "PUBLIC", "ALLUSERSPROFILE") if k in os.environ}}
                subprocess.run([node, verifier, args.browser.resolve(), url, job["title"],
                                "video" if args.full else "library"], check=True, timeout=90, env=browser_env, cwd=app)
            verify_publishing_idle()
        # Query only Studio daily tasks; other installations on the test PC are out of scope.
        subprocess.run([system / "WindowsPowerShell" / "v1.0" / "powershell.exe", "-NoProfile", "-NonInteractive",
                        "-Command", """
$ErrorActionPreference = 'Stop'
$tasks = Get-CimInstance -Namespace root\\Microsoft\\Windows\\TaskScheduler -ClassName MSFT_ScheduledTask `
    -Filter "TaskName LIKE 'RSS2Vid-Daily-%'"
foreach ($action in $tasks.Actions) {
    if ($action.Execute -eq $env:SMOKE_PYTHON -or
        ($action.Arguments -and $action.Arguments.IndexOf($env:SMOKE_DATA, 'OrdinalIgnoreCase') -ge 0)) {
        throw 'Unexpected daily task for this isolated Studio installation'
    }
}
"""], check=True, timeout=30, cwd=app, env={**env, "SMOKE_PYTHON": str(python.resolve()),
                                            "SMOKE_DATA": str(data.resolve())})
        print("PASS: clean ZIP, compiled UI, real worker, Host/Origin checks, foreground stop, persistent relaunch;"
              " publishing available but disconnected, no transfers or daily schedule.")


if __name__ == "__main__":
    main()
