import os
import subprocess
import sys
from pathlib import Path
from xml.etree import ElementTree as ET

import pytest

from rss2vid_local import daily
from rss2vid_local.batch import Batch
from rss2vid_local.store import Store
from rss2vid_local.worker import _try_lock, worker


def test_no_studio_one_shot_scanner_leaves_unrelated_manual_work_queued(tmp_path):
    store = Store(tmp_path)
    job = store.create({"feed":"https://example.org/feed","url":"https://example.org/media","title":"Fixture"})
    task = store.enqueue(job["id"], "download", {})
    assert daily.scan_once(tmp_path) == 0
    assert store.tasks(job["id"])[0]["id"] == task and store.tasks(job["id"])[0]["status"] == "queued"
    assert daily.main(["--data",str(tmp_path),"status"]) == 0


def test_two_processes_cannot_own_store_or_recover_each_others_tasks(tmp_path):
    store = Store(tmp_path)
    Batch(store)
    job = store.create({"feed":"f","url":"u","title":"Queued fixture"})
    task = store.enqueue(job["id"], "batch_render", {})
    store.claim()
    with (tmp_path / "worker.lock").open("a+b") as owner:
        assert _try_lock(owner)
        output = subprocess.run([sys.executable, "-m", "rss2vid_local.daily", "--data", str(tmp_path), "scan"],
                                check=True, capture_output=True, timeout=30, text=True)
        assert "already active" in output.stdout
        assert store.tasks(job["id"])[0]["status"] == "running"
    assert worker(tmp_path, drain=True)
    assert store.tasks(job["id"])[0]["id"] == task and store.tasks(job["id"])[0]["status"] == "interrupted"


def test_windows_task_xml_is_user_scoped_catches_up_and_quotes_paths():
    cmd = [r"C:\Apps & stuff\Studio\runtime\python.exe", r"C:\Apps & stuff\Studio\studio.py",
           "scan", "--data", r"C:\User data\My Studio"]
    root = ET.fromstring(daily.task_xml("S-1-5-21-99", "17:32", cmd, r"C:\Apps & stuff\Studio"))
    ns = {"s":"http://schemas.microsoft.com/windows/2004/02/mit/task"}
    field = lambda name: root.findtext(".//s:"+name, namespaces=ns)
    assert field("Command") == cmd[0] and field("Arguments") == subprocess.list2cmdline(cmd[1:])
    assert field("WorkingDirectory") == r"C:\Apps & stuff\Studio" and field("StartBoundary").endswith("T17:32:00")
    assert (field("DaysInterval"), field("StartWhenAvailable"), field("WakeToRun")) == ("1","true","false")
    assert (field("RunLevel"), field("LogonType"), field("MultipleInstancesPolicy")) == (
        "LeastPrivilege","InteractiveToken","IgnoreNew")
    with pytest.raises(ValueError, match="24-hour"):
        daily.task_xml("S-1-5-21-99", "26:01", cmd, ".")


@pytest.mark.skipif(os.name != "nt", reason="Windows Task Scheduler command builder")
def test_install_and_remove_mocked_same_task_no_real_schedule(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(subprocess, "check_output", lambda *a, **k: '"FIXTURE\\owner","S-1-5-21-99"\n')
    def schtasks(args, *, check):
        assert check and Path(args[0]).name == "schtasks.exe"
        calls.append(args)
        if "/XML" in args:
            xml = Path(args[args.index("/XML")+1]).read_bytes().decode("utf-16")
            assert "studio.py" in xml and "scan --data" in xml and "serve" not in xml
    monkeypatch.setattr(subprocess, "run", schtasks)
    with pytest.raises(ValueError, match="Enroll"):
        daily.manage_schedule(tmp_path, "install")
    monkeypatch.setattr(Batch, "state", lambda self: {"feeds":[{"enabled":1}]})
    launcher = tmp_path / "studio.py"
    launcher.touch()
    daily.manage_schedule(tmp_path, "install", launcher=launcher)
    daily.manage_schedule(tmp_path, "remove")
    assert calls[0][1] == "/Create" and calls[1][1] == "/Delete" and calls[0][3] == calls[1][3]
