"""One-shot RSS discovery and batch worker; no browser, daemon, or implicit schedule."""
import argparse
import csv
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path
from xml.etree import ElementTree as ET

from .batch import Batch
from .store import Store
from .worker import worker


def scan_once(data):
    batch = Batch(Store(data))
    scans = batch.scan()
    drained = worker(data, drain=True)
    state = batch.state()
    failed = sum(i["status"] == "failed" for i in state["items"])
    pending = sum(i["status"] in ("queued", "working") for i in state["items"])
    print(json.dumps({"scans": scans, "worker": "finished" if drained else "already active",
                      "pending": pending, "failed": failed}, indent=2))
    return int(any("error" in s for s in scans) or bool(failed))


def task_xml(sid, at, command, cwd):
    if not re.fullmatch(r"S-\d+(?:-\d+)+", sid):
        raise ValueError("Could not identify the signed-in Windows account")
    if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", at):
        raise ValueError("Use a local 24-hour time such as 09:00")
    root = ET.Element("Task", version="1.2", xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task")
    trigger = ET.SubElement(ET.SubElement(root, "Triggers"), "CalendarTrigger")
    ET.SubElement(trigger, "StartBoundary").text = datetime.now().date().isoformat() + "T" + at + ":00"
    ET.SubElement(ET.SubElement(trigger, "ScheduleByDay"), "DaysInterval").text = "1"
    principal = ET.SubElement(ET.SubElement(root, "Principals"), "Principal", id="User")
    ET.SubElement(principal, "UserId").text = sid
    ET.SubElement(principal, "LogonType").text = "InteractiveToken"
    ET.SubElement(principal, "RunLevel").text = "LeastPrivilege"
    settings = ET.SubElement(root, "Settings")
    for key, value in (("MultipleInstancesPolicy", "IgnoreNew"), ("DisallowStartIfOnBatteries", "false"),
                       ("StopIfGoingOnBatteries", "false"), ("StartWhenAvailable", "true"),
                       ("WakeToRun", "false"), ("ExecutionTimeLimit", "PT0S")):
        ET.SubElement(settings, key).text = value
    action = ET.SubElement(ET.SubElement(root, "Actions", Context="User"), "Exec")
    ET.SubElement(action, "Command").text = str(command[0])
    ET.SubElement(action, "Arguments").text = subprocess.list2cmdline(command[1:])
    ET.SubElement(action, "WorkingDirectory").text = str(cwd)
    return ET.tostring(root, encoding="utf-16", xml_declaration=True)


def manage_schedule(data, action, at="09:00", *, launcher=None):
    if os.name != "nt":
        raise ValueError("Automatic setup uses Windows Task Scheduler. On other systems use cron with 'scan'.")
    system32 = Path(os.environ["SystemRoot"]) / "System32"
    owner = subprocess.check_output([system32 / "whoami.exe", "/user", "/fo", "csv", "/nh"],
                                    text=True, encoding="oem")
    sid = next(csv.reader(owner.splitlines()))[1]
    key = hashlib.sha256(f"{sid}|{os.path.normcase(str(data.resolve()))}".encode()).hexdigest()[:16]
    name = f"RSS2Vid-Daily-{key}"
    schtasks = system32 / "schtasks.exe"
    if action == "remove":
        subprocess.run([schtasks, "/Delete", "/TN", name, "/F"], check=True)
        print(f"Removed {name}. Feed enrollments are unchanged.")
        return
    if action != "install":
        raise ValueError("Choose install or remove")
    if not any(f["enabled"] for f in Batch(Store(data)).state()["feeds"]):
        raise ValueError("Enroll at least one feed in Studio before installing a daily task")
    if launcher:
        launcher = Path(launcher).resolve(strict=True)
        cmd = [sys.executable, str(launcher), "scan", "--data", str(data.resolve())]
        cwd = launcher.parent
    else:
        cmd = [sys.executable, "-m", "rss2vid_local.daily", "--data", str(data.resolve()), "scan"]
        cwd = Path(__file__).resolve().parents[1]
    with tempfile.TemporaryDirectory() as tmp:
        xml = Path(tmp) / "rss2vid.xml"
        xml.write_bytes(task_xml(sid, at, cmd, cwd))
        # A reinstall replaces only this user's task for this particular data directory.
        subprocess.run([schtasks, "/Create", "/TN", name, "/XML", str(xml), "/F"], check=True)
    print(f"Installed {name} at {at} local time while you are signed in; the PC will not be woken.")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, default=Path(".rss2vid"))
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("scan", help="Scan enabled feeds and drain queued batch work")
    sub.add_parser("status", help="Show local enrollments and item outcomes; does not scan")
    retry = sub.add_parser("retry", help="Requeue one failed item after resolving its error")
    retry.add_argument("item_id")
    install = sub.add_parser("install", help="Opt in to a daily Windows scheduled task")
    install.add_argument("--at", default="09:00", metavar="HH:MM")
    sub.add_parser("remove", help="Remove this data directory's daily Windows task")
    args = parser.parse_args(argv)
    data = args.data.resolve()
    try:
        if args.action == "scan":
            return scan_once(data)
        if args.action in ("install", "remove"):
            manage_schedule(data, args.action, getattr(args, "at", "09:00"))
        elif args.action == "status":
            print(json.dumps(Batch(Store(data)).state(), indent=2))
        else:
            print(json.dumps(Batch(Store(data)).retry(args.item_id)))
    except (ValueError, KeyError, OSError, subprocess.CalledProcessError) as exc:
        parser.exit(1, f"RSS2Vid: {exc}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
