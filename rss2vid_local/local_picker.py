"""A trusted desktop selection, never an HTTP-supplied path."""
import ipaddress
import os
import subprocess
import sys
from pathlib import Path
from threading import Lock

from fastapi import HTTPException

from .store import Conflict


_dialog = Lock()


def choose_on_desktop(request, select):
    try:
        local = request.client and ipaddress.ip_address(request.client.host).is_loopback
    except ValueError:
        local = False
    if not local:
        raise HTTPException(403, "Use Studio on the computer that holds the recording.")
    if not _dialog.acquire(blocking=False):
        raise Conflict("The desktop recording picker is already open.")
    try:
        return select()
    finally:
        _dialog.release()


def pick_file(*, audio=False) -> Path | None:
    title = "Choose local episode audio" if audio else "Add camera recording"
    label = "Audio recordings" if audio else "Camera recordings"
    extensions = ("mp3", "wav", "flac", "m4a", "aac", "ogg") if audio else ("mov", "mp4")
    if os.name == "nt":
        # The portable Python distribution has no Tcl/Tk.
        patterns = ";".join(f"*.{ext}" for ext in extensions)
        args = ["powershell.exe", "-NoProfile", "-STA", "-Command",
                "[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false);"
                "Add-Type -AssemblyName System.Windows.Forms;"
                "$p=New-Object Windows.Forms.OpenFileDialog;"
                f"$p.Title='{title}';$p.Filter='{label}|{patterns}';"
                "if($p.ShowDialog() -eq 'OK'){[Console]::Write($p.FileName)}"]
    else:
        patterns = " ".join(f"*.{suffix}" for ext in extensions for suffix in (ext, ext.upper()))
        args = [sys.executable, "-c", "import tkinter as t;from tkinter import filedialog;"
                f"t.Tk().withdraw();print(filedialog.askopenfilename(title={title!r},"
                f"filetypes=[({label!r},{patterns!r})]))"]
    try:
        value = subprocess.run(args, capture_output=True, timeout=300, check=True,
                               encoding="utf-8").stdout.strip()
    except (OSError, subprocess.SubprocessError) as error:
        raise ValueError("The local file picker could not open or timed out. Use Studio on the desktop and try again.") from error
    return Path(value) if value else None
