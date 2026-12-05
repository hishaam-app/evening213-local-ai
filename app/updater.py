"""
Auto-update for evening213 local from GitHub Releases.

Every push to main publishes a release (see .github/workflows/release.yml) with a zipped Windows
build. A running app checks the latest release shortly after start and then every few hours,
downloads a newer build in the background, and installs it when the app closes (or right away
with "Restart to update"). Source checkouts are told about the update but never modified.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
import zipfile
from pathlib import Path

import version

CHECK_EVERY_S = 6 * 3600
FIRST_CHECK_S = 20
EXE_NAME = "evening213 local.exe"
UA = "evening213-local-updater"


def parse_version(v):
    nums = re.findall(r"\d+", str(v or ""))
    return tuple(int(n) for n in nums[:4]) or (0,)


def is_newer(remote, local):
    return parse_version(remote) > parse_version(local)


def repo():
    r = (os.environ.get("E213_UPDATE_REPO") or version.GITHUB_REPO or "").strip().strip("/")
    return r if re.fullmatch(r"[\w.-]+/[\w.-]+", r) else ""


def frozen():
    return bool(getattr(sys, "frozen", False))


def install_dir():
    return Path(sys.executable).resolve().parent if frozen() else None


class Updater:
    def __init__(self, data_dir, on_change=None, enabled_getter=lambda: True):
        self.dir = Path(data_dir) / "updates"
        self._on_change = on_change
        self._enabled = enabled_getter
        self._lock = threading.Lock()
        self._thread = None
        self._stop = threading.Event()
        self.state = {"current": version.VERSION, "latest": "", "state": "idle", "error": "",
                      "notes": "", "url": "", "repo": repo(), "can_apply": frozen()}
        self._ready_dir = self._ready_root = None

    def snapshot(self):
        with self._lock:
            return dict(self.state)

    def _set(self, **kw):
        with self._lock:
            self.state.update(kw)
            snap = dict(self.state)
        if self._on_change:
            try:
                self._on_change(snap)
            except Exception:
                pass

    # ------------------------------------------------------------------ background loop
    def start(self):
        if self._thread or not repo() or os.environ.get("E213_NO_UPDATE"):
            return
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()

    def _loop(self):
        if self._stop.wait(FIRST_CHECK_S):
            return
        while not self._stop.is_set():
            if self._enabled():
                try:
                    self.check_and_download()
                except Exception as e:
                    self._set(state="error", error=str(e)[:200])
            if self._stop.wait(CHECK_EVERY_S):
                return

    # ------------------------------------------------------------------ check / download
    def latest_release(self):
        r = repo()
        if not r:
            raise RuntimeError("No GitHub repository configured for updates.")
        req = urllib.request.Request(f"https://api.github.com/repos/{r}/releases/latest",
                                     headers={"User-Agent": UA, "Accept": "application/vnd.github+json"})
        with urllib.request.urlopen(req, timeout=20) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def check_and_download(self):
        self._set(state="checking", error="")
        rel = self.latest_release()
        tag = str(rel.get("tag_name") or "")
        notes = str(rel.get("body") or "")[:2000]
        if not is_newer(tag, version.VERSION):
            self._set(state="current", latest=tag.lstrip("v"))
            return False
        asset = next((a for a in rel.get("assets") or [] if a.get("name") == version.ASSET_NAME), None)
        self._set(latest=tag.lstrip("v"), notes=notes, url=str(rel.get("html_url") or ""))
        if not frozen() or not asset:
            self._set(state="available")  # source checkout: just tell the user
            return True
        self._set(state="downloading")
        target = self.dir / tag
        if not (target / EXE_NAME).is_file() and not self._find_build(target):
            self.dir.mkdir(parents=True, exist_ok=True)
            zpath = self.dir / f"{tag}.zip"
            req = urllib.request.Request(asset["browser_download_url"], headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=600) as resp, open(zpath, "wb") as f:
                shutil.copyfileobj(resp, f)
            if target.exists():
                shutil.rmtree(target, ignore_errors=True)
            with zipfile.ZipFile(zpath) as z:
                root = target.resolve()
                for m in z.namelist():  # refuse paths that escape the target folder
                    if not (root / m).resolve().is_relative_to(root):
                        raise RuntimeError("Update archive contains an unsafe path.")
                z.extractall(target)
            zpath.unlink(missing_ok=True)
        build = self._find_build(target)
        if not build:
            raise RuntimeError("Downloaded update has no app inside.")
        self._ready_dir, self._ready_root = build, target
        self._set(state="ready")
        return True

    @staticmethod
    def _find_build(folder):
        if not folder.is_dir():
            return None
        for exe in folder.rglob(EXE_NAME):
            if (exe.parent / "_internal").is_dir():
                return exe.parent
        return None

    # ------------------------------------------------------------------ apply
    def apply(self, restart=True):
        """Start the helper that copies the new build over this one once the app has exited."""
        if self.snapshot().get("state") != "ready" or not self._ready_dir or not frozen():
            return False
        dest = install_dir()
        if not dest or not (dest / EXE_NAME).is_file() or not (dest / "_internal").is_dir():
            return False
        script = self.dir / "apply_update.cmd"
        lines = [
            "@echo off",
            f"set PID={os.getpid()}",
            ":wait",
            'tasklist /FI "PID eq %PID%" 2>nul | find "%PID%" >nul && (timeout /t 1 /nobreak >nul & goto wait)',
            f'robocopy "{self._ready_dir}" "{dest}" /E /R:5 /W:1 /NFL /NDL /NJH /NJS /NP >nul',
            f'rmdir /s /q "{self._ready_root}" 2>nul',
        ]
        if restart:
            lines.append(f'start "" "{dest / EXE_NAME}"')
        script.write_text("\r\n".join(lines) + "\r\n", encoding="utf-8")
        subprocess.Popen(["cmd.exe", "/c", str(script)], cwd=str(self.dir),
                         creationflags=subprocess.CREATE_NO_WINDOW | subprocess.DETACHED_PROCESS
                         if os.name == "nt" else 0, close_fds=True)
        self._set(state="applying")
        return True
