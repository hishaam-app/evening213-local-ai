"""
evening213 local AI setup: one file that installs the app.

Built by the release workflow into evening213-local-setup.exe with the release zip bundled inside.
It extracts the app to %LOCALAPPDATA%\\Programs\\evening213 local AI (no admin rights needed),
creates Start menu and desktop shortcuts and starts the app. Running it again updates in place.
"""
import ctypes
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

APP = "evening213 local AI"
EXE = "evening213 local.exe"
ZIP_NAME = "evening213-local-windows.zip"


def message(text, error=False):
    flags = 0x10 if error else 0x40
    ctypes.windll.user32.MessageBoxW(None, text, f"{APP} setup", flags)


def bundled_zip():
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
    return base / ZIP_NAME


def install_dir():
    return Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local")) / "Programs" / APP


def app_running(dest):
    """True if the installed copy is running (Windows locks a running exe against writing)."""
    exe = dest / EXE
    if not exe.is_file():
        return False
    try:
        with open(exe, "r+b"):
            return False
    except OSError:
        return True


def shortcut(lnk, target):
    ps = (
        "$ws = New-Object -ComObject WScript.Shell; "
        f"$s = $ws.CreateShortcut('{lnk}'); "
        f"$s.TargetPath = '{target}'; "
        f"$s.WorkingDirectory = '{target.parent}'; "
        f"$s.Description = '{APP}'; "
        "$s.Save()"
    )
    subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def main():
    src = bundled_zip()
    if not src.is_file():
        message("This setup file is incomplete. Download it again from the GitHub release.", error=True)
        return 1
    dest = install_dir()
    while app_running(dest):
        if ctypes.windll.user32.MessageBoxW(
                None, f"{APP} is running. Close it, then click Retry.", f"{APP} setup", 0x35) != 4:
            return 1
    with tempfile.TemporaryDirectory() as tmp:
        with zipfile.ZipFile(src) as z:
            z.extractall(tmp)
        found = next((p.parent for p in Path(tmp).rglob(EXE) if (p.parent / "_internal").is_dir()), None)
        if not found:
            message("The bundled app is damaged. Download the setup again.", error=True)
            return 1
        if dest.exists():
            shutil.rmtree(dest / "_internal", ignore_errors=True)
        shutil.copytree(found, dest, dirs_exist_ok=True)
    exe = dest / EXE
    programs = Path(os.environ["APPDATA"]) / "Microsoft" / "Windows" / "Start Menu" / "Programs"
    shortcut(programs / f"{APP}.lnk", exe)
    desktop = Path(subprocess.run(
        ["powershell", "-NoProfile", "-Command", "[Environment]::GetFolderPath('Desktop')"],
        capture_output=True, text=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout.strip() or Path.home() / "Desktop")
    if desktop.is_dir():
        shortcut(desktop / f"{APP}.lnk", exe)
    subprocess.Popen([str(exe)], cwd=str(dest))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:  # show the reason instead of failing silently
        message(f"Setup failed: {exc}", error=True)
        sys.exit(1)
