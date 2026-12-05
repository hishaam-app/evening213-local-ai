"""
evening213 local — Native Desktop App launcher.

Starts the local Python backend on 127.0.0.1 and opens a real standalone
desktop window (no browser tabs or URL bar):
  1. Primary: pywebview (Windows WebView2 / macOS WebKit / Linux GTK)
  2. Fallback: PySide6 QtWebEngineWidgets
  3. Fallback: Edge / Chrome standalone --app window

Closing the window stops running agents, saves the current session, and exits.
"""
import ctypes
import json
import os
import shutil
import subprocess
import sys
import urllib.request
import webbrowser
from pathlib import Path

_APP_DIR = Path(__file__).resolve().parent
if str(_APP_DIR) not in sys.path:
    sys.path.insert(0, str(_APP_DIR))

if "--antigravity-relay" in sys.argv:  # bridge mode, started by Antigravity's folder task
    import antigravity
    antigravity.relay_main()
    sys.exit(0)

from core import APP_NAME, DATA_DIR, IS_WIN  # noqa: E402
import server  # noqa: E402


def _set_windows_app_id():
    if not IS_WIN:
        return
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("evening213.local.desktop.1")
    except Exception:
        pass


def _ensure_ollama():
    """Start Ollama silently in the background if installed and not already running."""
    try:
        urllib.request.urlopen("http://127.0.0.1:11434/api/tags", timeout=0.6).close()
        return
    except Exception:
        pass
    if IS_WIN:
        exe = Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Ollama" / "ollama app.exe"
        if exe.is_file():
            try:
                subprocess.Popen([str(exe)], creationflags=subprocess.CREATE_NO_WINDOW)
            except Exception:
                pass
    else:
        if shutil.which("ollama"):
            try:
                subprocess.Popen(["ollama", "serve"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except Exception:
                pass


def _icon_path():
    for name in ("icon.ico", "logo-512.png"):
        p = server.WEB / "assets" / name
        if p.is_file():
            return str(p)
    return ""


def _run_pywebview(url):
    import webview

    storage = str(DATA_DIR / "webview-profile")
    Path(storage).mkdir(parents=True, exist_ok=True)
    icon = _icon_path()

    win = webview.create_window(
        APP_NAME,
        url,
        width=1360,
        height=860,
        min_size=(960, 620),
        background_color="#fafbfc",
        text_select=True,
    )

    kwargs = {"private_mode": False, "storage_path": storage}
    if IS_WIN:
        kwargs["gui"] = "edgechromium"
    if icon and Path(icon).is_file():
        kwargs["icon"] = icon
    try:
        webview.start(**kwargs)
    except TypeError:
        kwargs.pop("icon", None)
        webview.start(**kwargs)
    return True


def _run_pyside6(url):
    from PySide6.QtCore import QUrl
    from PySide6.QtGui import QIcon
    from PySide6.QtWebEngineWidgets import QWebEngineView
    from PySide6.QtWidgets import QApplication

    qt_app = QApplication(sys.argv)
    qt_app.setApplicationName(APP_NAME)
    icon = _icon_path()
    if icon:
        qt_app.setWindowIcon(QIcon(icon))
    view = QWebEngineView()
    view.setWindowTitle(APP_NAME)
    view.resize(1360, 860)
    view.setMinimumSize(960, 620)
    view.load(QUrl(url))
    view.show()
    qt_app.exec()
    return True


def _run_chromium_app(url):
    candidates = []
    if IS_WIN:
        candidates = [
            r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        ]
    else:
        for b in ("google-chrome", "chromium", "microsoft-edge"):
            found = shutil.which(b)
            if found:
                candidates.append(found)
    exe = next((c for c in candidates if Path(c).is_file()), None)
    if not exe:
        return False
    profile = DATA_DIR / "app-profile"
    profile.mkdir(parents=True, exist_ok=True)
    proc = subprocess.Popen([
        exe,
        f"--app={url}",
        f"--user-data-dir={profile}",
        "--window-size=1360,860",
        "--no-first-run",
        "--no-default-browser-check",
    ])
    proc.wait()
    return True


def _smoke_check(url):
    req = urllib.request.Request(f"{url}/api/state", headers={"X-Token": server.TOKEN})
    with urllib.request.urlopen(req, timeout=5) as r:
        data = json.loads(r.read().decode("utf-8"))
        if data.get("app") != APP_NAME:
            raise RuntimeError(f"Unexpected app name: {data.get('app')}")
    print(f"SMOKE_OK {url} ({APP_NAME})")


def main():
    _set_windows_app_id()
    _ensure_ollama()
    srv, url = server.start_background_server(server.PORT)
    try:
        if "--smoke-test" in sys.argv:
            _smoke_check(url)
            return
        if "--browser" in sys.argv:
            webbrowser.open(url)
            print(f"{APP_NAME} running at {url} (Ctrl+C to quit)")
            while True:
                import time
                time.sleep(1.0)
        for runner in (_run_pywebview, _run_pyside6, _run_chromium_app):
            try:
                if runner(url):
                    return
            except ImportError:
                continue
            except Exception as e:
                print(f"Desktop backend {runner.__name__} failed ({e}); trying fallback...")
        webbrowser.open(url)
        while True:
            import time
            time.sleep(1.0)
    except KeyboardInterrupt:
        pass
    finally:
        server.APP.stop()
        server.APP.subscriptions.shutdown()
        server.APP.save_session()
        try:  # a downloaded update installs itself after the window closes
            if server.APP.settings.get("auto_update", True):
                server.APP.updater.apply(restart=False)
        except Exception:
            pass
        srv.shutdown()
        srv.server_close()


if __name__ == "__main__":
    main()
