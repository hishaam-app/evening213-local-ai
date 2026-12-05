"""
Build script for evening213 local standalone Windows Desktop App.

1. Generates multi-resolution web/assets/icon.ico from web/assets/logo-512.png.
2. Packages app/desktop.py + web/ into dist/evening213 local/evening213 local.exe
   with PyInstaller (--windowed, custom icon, zero terminal box).
3. Creates a ready-to-launch Windows shortcut (evening213 local.lnk).
"""
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
WEB_DIR = ROOT / "web"
LOGO_PNG = WEB_DIR / "assets" / "logo-512.png"
ICON_ICO = WEB_DIR / "assets" / "icon.ico"
APP_TITLE = "evening213 local"


def generate_ico():
    from PIL import Image

    if not LOGO_PNG.is_file():
        raise FileNotFoundError(f"Logo missing: {LOGO_PNG}")
    img = Image.open(LOGO_PNG).convert("RGBA")
    sizes = [(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]
    img.save(ICON_ICO, format="ICO", sizes=sizes)
    print(f"Generated {ICON_ICO}")


def stage_clean_web(stage_dir):
    if stage_dir.exists():
        shutil.rmtree(stage_dir)
    shutil.copytree(
        WEB_DIR,
        stage_dir,
        ignore=shutil.ignore_patterns("intro.mp4", "*.map", "__pycache__"),
    )


def create_windows_shortcut(exe_path):
    if os.name != "nt":
        return
    lnk = ROOT / f"{APP_TITLE}.lnk"
    ps = (
        "$ws = New-Object -ComObject WScript.Shell; "
        f"$s = $ws.CreateShortcut('{lnk}'); "
        f"$s.TargetPath = '{exe_path}'; "
        f"$s.WorkingDirectory = '{exe_path.parent}'; "
        f"$s.IconLocation = '{ICON_ICO},0'; "
        f"$s.Description = '{APP_TITLE}'; "
        "$s.Save()"
    )
    subprocess.run(["powershell", "-NoProfile", "-Command", ps], check=True)
    print(f"Created shortcut: {lnk}")


def build():
    generate_ico()
    stage_web = ROOT / "build" / "_web_stage"
    stage_clean_web(stage_web)

    sep = ";" if os.name == "nt" else ":"
    cmd = [
        sys.executable, "-m", "PyInstaller",
        "--noconfirm",
        "--clean",
        "--onedir",
        "--windowed",
        f"--name={APP_TITLE}",
        f"--icon={ICON_ICO}",
        f"--paths={ROOT / 'app'}",
        f"--add-data={stage_web}{sep}web",
        "--hidden-import=architecture",
        "--hidden-import=core",
        "--hidden-import=model_tools",
        "--hidden-import=antigravity",
        "--hidden-import=updater",
        "--hidden-import=version",
        "--hidden-import=providers",
        "--hidden-import=server",
        "--hidden-import=subscription_server",
        "--hidden-import=swarm",
        "--hidden-import=swarm_watchdog",
        "--collect-all=webview",
        "--collect-submodules=anthropic",
        "--collect-submodules=openai",
        "--exclude-module=PySide6",
        "--exclude-module=torch",
        "--exclude-module=transformers",
        "--exclude-module=scipy",
        "--exclude-module=numpy",
        "--exclude-module=pandas",
        "--exclude-module=matplotlib",
        str(ROOT / "app" / "desktop.py"),
    ]
    print("Running PyInstaller...")
    subprocess.run(cmd, cwd=str(ROOT), check=True)

    exe = ROOT / "dist" / APP_TITLE / f"{APP_TITLE}.exe"
    if exe.is_file():
        create_windows_shortcut(exe)
        print(f"\nBuilt standalone app: {exe}")
    else:
        print(f"Build finished in {ROOT / 'dist' / APP_TITLE}")


if __name__ == "__main__":
    build()
