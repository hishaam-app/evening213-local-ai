"""
Antigravity bridge for evening213 local.

Gemini CLI no longer works with personal Google accounts, so the Gemini *subscription* route runs
through Google Antigravity instead: every request becomes an Antigravity agent conversation
(`language_server.exe agentapi new-conversation`) that writes its final answer into a report file.

agentapi only works inside Antigravity: Antigravity hands its terminals the variables
ANTIGRAVITY_LS_ADDRESS and ANTIGRAVITY_CSRF_TOKEN. evening213 never reads them from another
process. There are two legitimate ways in:

  direct  evening213 itself was started from an Antigravity terminal (it inherited the variables).
  relay   "Connect" registers `evening213 --antigravity-relay` as an Antigravity sidecar
          (~/.gemini/config/sidecars/evening213-bridge) and enables it. Antigravity starts and restarts
          it itself and puts agentapi on its PATH. The relay polls evening213 on 127.0.0.1 for agentapi
          jobs, runs them and posts the output. Antigravity's credentials never leave Antigravity.
"""
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
import uuid
from pathlib import Path

IS_WIN = os.name == "nt"
ENV_VARS = ("ANTIGRAVITY_LS_ADDRESS", "ANTIGRAVITY_CSRF_TOKEN")
ALLOWED_SUBCOMMANDS = {"new-conversation"}
RELAY_FRESH_S = 25.0
CONNECT_TIMEOUT_S = 300
DOWNLOAD_URL = "https://antigravity.google/download"
# The models Antigravity's own picker offers (agentapi new-conversation --model=<id>); the suffix is the
# thinking level. Unknown ids silently fall back to Antigravity's default, so only verified ids are listed.
MODELS = [
    {"id": "gemini-4-neon-medium", "label": "Gemini 4 Neon (Medium)", "caps": ["tools", "thinking"]},
    {"id": "gemini-4-neon-high", "label": "Gemini 4 Neon (High)", "caps": ["tools", "thinking"]},
    {"id": "gemini-4-neon-xhigh", "label": "Gemini 4 Neon (XHigh)", "caps": ["tools", "thinking"]},
    {"id": "gemini-4-carbon-low", "label": "Gemini 4 Carbon (Low)", "caps": ["tools", "thinking"]},
    {"id": "gemini-4-carbon-high", "label": "Gemini 4 Carbon (High)", "caps": ["tools", "thinking"]},
    {"id": "gemini-4-hydrogen-high", "label": "Gemini 4 Hydrogen (High)", "caps": ["tools", "thinking"]},
    {"id": "gemini-4-hydrogen-xhigh", "label": "Gemini 4 Hydrogen (XHigh)", "caps": ["tools", "thinking"]},
]
# Names used by earlier versions; still accepted so saved chats and architectures keep working.
LEGACY_MODELS = {"antigravity-pro": "pro", "antigravity-flash": "flash", "antigravity-flash-lite": "flash_lite"}
SIDECAR_ID = "evening213-bridge"
SIDECARS_DIR = Path.home() / ".gemini" / "config" / "sidecars"
_ID_KEYS = ("conversation_id", "conversationId", "cascade_id", "cascadeId", "id")


def _no_window():
    return {"creationflags": subprocess.CREATE_NO_WINDOW} if IS_WIN else {}


def _antigravity_running():
    if not IS_WIN:
        return False
    try:
        out = subprocess.run(["tasklist", "/FI", "IMAGENAME eq Antigravity.exe", "/NH"], capture_output=True,
                             text=True, timeout=8, **_no_window()).stdout
        return "antigravity.exe" in out.lower()
    except Exception:
        return False


def agentapi_cmd():
    """agentapi as Antigravity provides it: on PATH inside sidecars, else the language server binary."""
    w = shutil.which("agentapi")
    if w:
        return [w]
    ls = language_server()
    return [str(ls), "agentapi"] if ls else None


def install_dir():
    cands = []
    if IS_WIN:
        cands.append(Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "antigravity")
    else:
        cands += [Path("/Applications/Antigravity.app/Contents"), Path.home() / ".local" / "share" / "antigravity",
                  Path("/usr/share/antigravity"), Path("/opt/antigravity")]
    for c in cands:
        if c.is_dir():
            return c
    return None


def app_exe():
    d = install_dir()
    if not d:
        return None
    for rel in ("Antigravity.exe", "antigravity", "MacOS/Electron", "MacOS/Antigravity"):
        p = d / rel
        if p.is_file():
            return p
    w = shutil.which("antigravity")
    return Path(w) if w else None


def language_server():
    d = install_dir()
    if d:
        for rel in ("resources/bin/language_server.exe", "resources/bin/language_server",
                    "Resources/app/bin/language_server", "Resources/bin/language_server"):
            p = d / rel
            if p.is_file():
                return p
    return None


def env_ok(env=None):
    env = os.environ if env is None else env
    return all(env.get(k) for k in ENV_VARS)


def tier_for(model):
    """Map a model id from the picker to agentapi's --model value."""
    m = str(model or "").strip().lower()
    if not m or m in ("auto", "default"):
        return "pro"
    if m in LEGACY_MODELS:
        return LEGACY_MODELS[m]
    m = m.replace("antigravity-", "")
    if m in ("pro", "flash", "flash_lite", "flash-lite"):
        return m.replace("-", "_")
    if m.startswith(("gemini-", "claude-", "gpt-")):
        return m  # a concrete Antigravity model id
    return "flash" if "flash" in m else "pro"


def find_conversation_id(text):
    """agentapi prints JSON or plain text; pull a conversation id out of either."""
    text = (text or "").strip()
    for start in (i for i, ch in enumerate(text) if ch == "{"):
        try:
            obj = json.loads(text[start:])
        except ValueError:
            continue
        stack = [obj]
        while stack:
            cur = stack.pop()
            if isinstance(cur, dict):
                for k in _ID_KEYS:
                    if isinstance(cur.get(k), str) and cur[k].strip():
                        return cur[k].strip()
                stack.extend(cur.values())
            elif isinstance(cur, list):
                stack.extend(cur)
        break
    m = re.search(r"\b([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\b", text, re.I)
    return m.group(1) if m else ""


def build_prompt(system, prompt, report_path):
    parts = []
    if system:
        parts.append("## Instructions from evening213 local\n" + system.strip())
    parts.append("## Task\n" + (prompt or "").strip())
    parts.append(
        "## How to answer\n"
        "You are running as a sub-agent of evening213 local, a desktop app on this PC. Nobody watches this "
        "conversation, so do not ask questions: decide yourself and finish.\n"
        f"When you are completely done, write your final answer, exactly as evening213 should receive it "
        f"(Markdown, including any <e213_tool_call> blocks the instructions ask for), into this file:\n"
        f"{report_path}\n"
        "Write the file once, at the very end. Do not write anything else into it."
    )
    return "\n\n".join(parts)


class Antigravity:
    def __init__(self, data_dir, on_change=None):
        self.root = Path(data_dir) / "antigravity"
        self.bridge_dir = self.root / "bridge"
        self.reports_dir = self.bridge_dir / "reports"
        self._on_change = on_change
        self._lock = threading.RLock()
        self._jobs = {}          # id -> {"argv", "done": Event, "result"}
        self._queue = []
        self._queue_cv = threading.Condition(self._lock)
        self._relay_seen = 0.0
        self._relay_env = None   # relay said whether it got the Antigravity variables
        self._connecting = 0.0
        self._connect_error = ""
        self.server_url = ""
        self.relay_token = self._load_token()

    # ------------------------------------------------------------------ state
    def _load_token(self):
        f = self.root / "bridge.json"
        try:
            tok = json.loads(f.read_text(encoding="utf-8")).get("token", "")
            if len(tok) >= 24:
                return tok
        except Exception:
            pass
        return secrets.token_urlsafe(32)

    def publish(self, server_url):
        """Tell the relay where evening213 listens right now (the port can change between starts)."""
        self.server_url = server_url
        self.root.mkdir(parents=True, exist_ok=True)
        f = self.root / "bridge.json"
        f.write_text(json.dumps({"url": server_url, "token": self.relay_token}), encoding="utf-8")
        if not IS_WIN:
            try:
                os.chmod(f, 0o600)
            except OSError:
                pass
        if (SIDECARS_DIR / SIDECAR_ID / "sidecar.json").is_file() and not os.environ.get("E213_NO_UPDATE"):
            try:  # already connected once: keep the sidecar pointing at this copy of evening213
                self.write_bridge()
                self.install_sidecar()
            except Exception:
                pass

    def installed(self):
        return bool(app_exe() or language_server())

    def mode(self):
        if env_ok() and language_server():
            return "direct"
        with self._lock:
            if time.time() - self._relay_seen < RELAY_FRESH_S and self._relay_env:
                return "relay"
        return ""

    def connected(self):
        return bool(self.mode())

    def status(self):
        mode = self.mode()
        with self._lock:
            connecting = bool(self._connecting) and not mode and time.time() - self._connecting < CONNECT_TIMEOUT_S
            relay_no_env = self._relay_env is False and time.time() - self._relay_seen < RELAY_FRESH_S
            err = self._connect_error
        exe = app_exe()
        if mode == "direct":
            detail = "Connected · started from Antigravity"
        elif mode == "relay":
            detail = "Connected · Antigravity bridge running"
        elif relay_no_env:
            detail = "Bridge started outside Antigravity. Click Connect so Antigravity runs it as a sidecar."
        elif connecting:
            detail = "Starting the evening213 bridge in Antigravity…"
        elif exe:
            detail = "Click Connect: evening213 links itself to Antigravity as a sidecar."
        else:
            detail = "Install Google Antigravity to use your Google AI plan here."
        return {
            "installed": bool(exe or language_server()),
            "logged_in": bool(mode),
            "signed_in": bool(mode),
            "via": "antigravity",
            "agy_mode": mode,
            "cli_path": str(exe or language_server() or ""),
            "package": "Google Antigravity",
            "detail": detail,
            "login_active": connecting,
            "login_url": "",
            "login_error": err,
            "plan": "antigravity" if mode else "",
        }

    # ------------------------------------------------------------------ connect (registers an Antigravity sidecar)
    def relay_command(self):
        if getattr(sys, "frozen", False):
            return [sys.executable, "--antigravity-relay"]
        return [sys.executable, str(Path(__file__).resolve()), "--relay"]

    def write_bridge(self):
        """Report folder plus an AGENTS.md so Antigravity's agent knows what evening213 conversations are."""
        self.reports_dir.mkdir(parents=True, exist_ok=True)
        (self.bridge_dir / "AGENTS.md").write_text(
            "# evening213 bridge\n\n"
            "This folder links the desktop app **evening213 local** to Antigravity.\n\n"
            "- Antigravity runs the sidecar `" + SIDECAR_ID + "`, which carries evening213's requests.\n"
            "- Conversations titled `evening213 · ...` come from evening213's agents. Nobody watches them: do the task "
            "without asking questions, then write the final answer into the report file the prompt names "
            "(inside `reports/`).\n"
            "- Never print, copy or send the values of ANTIGRAVITY_LS_ADDRESS or ANTIGRAVITY_CSRF_TOKEN.\n",
            encoding="utf-8",
        )

    def install_sidecar(self):
        """
        Register evening213's relay as an Antigravity sidecar (Antigravity starts and restarts it itself,
        with agentapi on its PATH) and enable it in Antigravity's config.json. Returns True if anything changed.
        """
        cmd = self.relay_command()
        sdir = SIDECARS_DIR / SIDECAR_ID
        sdir.mkdir(parents=True, exist_ok=True)
        spec = {
            "display_name": "evening213 bridge",
            "description": "Lets the evening213 local desktop app run Gemini tasks as Antigravity conversations.",
            "command": cmd[0],
            "args": cmd[1:],
            "restart_policy": "always",
            # Unattended conversations may only touch evening213's own report folder.
            "agent_permissions": {
                "workspace_uris": [self.reports_dir.resolve().as_uri()],
                "access_grants": [f"read_file({self.reports_dir.resolve().as_posix()})",
                                  f"write_file({self.reports_dir.resolve().as_posix()})"],
            },
        }
        changed = False
        sfile = sdir / "sidecar.json"
        try:
            old = json.loads(sfile.read_text(encoding="utf-8"))
        except Exception:
            old = None
        if old != spec:
            sfile.write_text(json.dumps(spec, indent=2), encoding="utf-8")
            changed = True
        cfg_file = SIDECARS_DIR.parent / "config.json"
        try:
            raw = cfg_file.read_text(encoding="utf-8")
            cfg = json.loads(raw)
        except FileNotFoundError:
            raw, cfg = "", {}
        if not isinstance(cfg, dict):
            raise RuntimeError("Antigravity's config.json has an unexpected format; not touching it.")
        entry = (cfg.setdefault("sidecars", {}) or {}).get(SIDECAR_ID) or {}
        if entry.get("enabled") is not True:
            if raw:
                bak = cfg_file.with_name("config.e213-backup.json")
                if not bak.exists():
                    bak.write_text(raw, encoding="utf-8")
            cfg["sidecars"][SIDECAR_ID] = {**entry, "enabled": True}
            tmp = cfg_file.with_suffix(".e213-tmp")
            tmp.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
            os.replace(tmp, cfg_file)
            changed = True
        return changed

    def connect(self):
        if self.connected():
            return {"ok": True, "already": True}
        exe = app_exe()
        if not exe:
            raise RuntimeError("Google Antigravity is not installed. Get it at " + DOWNLOAD_URL)
        self.write_bridge()
        changed = self.install_sidecar()
        with self._lock:
            self._connecting = time.time()
            self._connect_error = ""
        running = _antigravity_running()
        if not running:
            subprocess.Popen([str(exe)], **_no_window())
        self._changed()

        def watchdog():
            deadline = time.time() + CONNECT_TIMEOUT_S
            while time.time() < deadline:
                if self.connected():
                    break
                time.sleep(1.0)
            with self._lock:
                if not self.connected():
                    self._connect_error = (
                        "Antigravity has not started the evening213 bridge yet. Restart Antigravity once, "
                        "or enable the sidecar 'evening213 bridge' in Antigravity's settings."
                        if running and changed else
                        "Antigravity did not start the evening213 bridge. Enable the sidecar 'evening213 bridge' "
                        "in Antigravity's settings, then click Connect again.")
                self._connecting = 0.0
            self._changed()

        threading.Thread(target=watchdog, daemon=True).start()
        return {"ok": True, "restart_needed": bool(running and changed)}

    def wait_connected(self, timeout, cancel=None):
        end = time.time() + timeout
        while time.time() < end:
            if self.connected():
                return True
            if cancel is not None and cancel.is_set():
                return False
            time.sleep(0.5)
        return self.connected()

    def _changed(self):
        if self._on_change:
            try:
                self._on_change()
            except Exception:
                pass

    # ------------------------------------------------------------------ relay endpoints (called by server.py)
    def check_token(self, tok):
        return bool(tok) and secrets.compare_digest(str(tok), self.relay_token)

    def relay_poll(self, has_env, wait=20.0):
        was = self.connected()
        with self._queue_cv:
            self._relay_seen = time.time()
            self._relay_env = bool(has_env)
            if bool(has_env) and self._connecting:
                self._connecting = 0.0
        if self.connected() != was:
            self._changed()
        if not has_env:
            return None
        end = time.time() + wait
        with self._queue_cv:
            while not self._queue:
                left = end - time.time()
                if left <= 0:
                    return None
                self._queue_cv.wait(min(left, 5.0))
                self._relay_seen = time.time()
            jid = self._queue.pop(0)
            return {"id": jid, "argv": self._jobs[jid]["argv"]}

    def relay_result(self, jid, result):
        with self._lock:
            self._relay_seen = time.time()
            job = self._jobs.get(jid)
        if not job:
            return False
        job["result"] = result if isinstance(result, dict) else {"code": 1, "stdout": "", "stderr": "bad result"}
        job["done"].set()
        return True

    # ------------------------------------------------------------------ running agentapi
    def run(self, argv, timeout=60.0, cancel=None):
        """Run `agentapi <argv>` directly or through the relay. Returns {code, stdout, stderr}."""
        if not argv or argv[0] not in ALLOWED_SUBCOMMANDS:
            raise ValueError("agentapi command not allowed")
        if self.mode() == "direct":
            ls = language_server()
            res = subprocess.run([str(ls), "agentapi", *argv], capture_output=True, text=True, encoding="utf-8",
                                 errors="replace", timeout=timeout, **_no_window())
            return {"code": res.returncode, "stdout": res.stdout, "stderr": res.stderr}
        if not self.connected():
            raise RuntimeError("Antigravity is not connected.")
        jid = uuid.uuid4().hex
        job = {"argv": list(argv), "done": threading.Event(), "result": None}
        with self._queue_cv:
            self._jobs[jid] = job
            self._queue.append(jid)
            self._queue_cv.notify_all()
        try:
            end = time.time() + timeout
            while not job["done"].wait(0.5):
                if cancel is not None and cancel.is_set():
                    raise InterruptedError()
                if time.time() > end:
                    raise RuntimeError("Antigravity did not answer in time.")
            return job["result"]
        finally:
            with self._lock:
                self._jobs.pop(jid, None)
                if jid in self._queue:
                    self._queue.remove(jid)

    def ask(self, system, prompt, model="", cancel=None, on_status=None, timeout=1800.0):
        """Start an Antigravity agent conversation and return its final report text."""
        if not self.connected():
            if not app_exe():
                raise RuntimeError("Google Antigravity is not installed. Get it at " + DOWNLOAD_URL)
            if on_status:
                on_status("Opening Antigravity…")
            self.connect()
            if not self.wait_connected(90, cancel):
                raise RuntimeError("Antigravity is not connected yet. Open Accounts > Gemini and click Connect.")
        self.reports_dir.mkdir(parents=True, exist_ok=True)
        rid = uuid.uuid4().hex[:12]
        report = self.reports_dir / f"{rid}.md"
        task = self.reports_dir / f"{rid}.task.md"
        # agentapi's Windows wrapper (a .bat) cuts arguments at the first line break, so the full task goes
        # into a file and the prompt itself stays on one line.
        task.write_text(build_prompt(system, prompt, report), encoding="utf-8")
        line = (f"evening213 task: read the file {task} and do exactly what it says. When you are done, write "
                f"your final answer into the file {report}. Do not ask questions.")
        title = "evening213 · " + re.sub(r"\s+", " ", (prompt or "task").strip())[:60]
        res = self.run(["new-conversation", f"--model={tier_for(model)}", f"--title={title}",
                        line], timeout=60, cancel=cancel)
        out = (res.get("stdout") or "") + "\n" + (res.get("stderr") or "")
        err = ""
        try:
            parsed = json.loads(out[out.index("{"):out.rindex("}") + 1])
            err = parsed.get("error") if isinstance(parsed, dict) else ""
        except ValueError:
            pass
        if res.get("code") not in (0, None) or err:
            raise RuntimeError(f"Antigravity refused the task: {str(err or out.strip())[:300]}")
        conv = find_conversation_id(out)
        if on_status:  # the conversation is visible in Antigravity under the "evening213-bridge" project
            on_status("Antigravity agent is working" + (f" (conversation {conv[:8]})" if conv else "") + "…")
        start, last_size, stable = time.time(), -1, 0
        try:
            while True:
                if cancel is not None and cancel.is_set():
                    raise InterruptedError()
                if report.is_file():
                    size = report.stat().st_size
                    stable = stable + 1 if size == last_size and size > 0 else 0
                    last_size = size
                    if stable >= 3:  # unchanged for ~1.5 s
                        return report.read_text(encoding="utf-8", errors="replace")
                if time.time() - start > timeout:
                    raise RuntimeError(f"The Antigravity agent did not finish within {int(timeout // 60)} minutes.")
                time.sleep(0.5)
        finally:
            try:
                report.unlink()
            except OSError:
                pass
            try:
                task.unlink()
            except OSError:
                pass


# ====================================================================== relay process (runs inside Antigravity)
def _bridge_file():
    base = Path(os.environ.get("APPDATA") or Path.home()) / ("evenining213-local" if IS_WIN else ".evenining213-local")
    return base / "antigravity" / "bridge.json"


def relay_main():
    """Loop: fetch agentapi jobs from evening213, run them with Antigravity's inherited variables, post results."""
    api = agentapi_cmd()
    # Inside an Antigravity sidecar agentapi is on PATH; in an Antigravity terminal the variables are set.
    has_env = api is not None and (shutil.which("agentapi") is not None or env_ok())
    try:  # a windowed (frozen) build has no stdout
        print("evening213 bridge running." if has_env else
              "evening213 bridge: Antigravity variables missing. Start this from an Antigravity terminal.", flush=True)
    except Exception:
        pass
    while True:
        try:
            cfg = json.loads(_bridge_file().read_text(encoding="utf-8"))
            url, tok = cfg["url"], cfg["token"]
        except Exception:
            time.sleep(3)
            continue
        hdr = {"Content-Type": "application/json", "X-Relay-Token": tok}
        try:
            req = urllib.request.Request(f"{url}/agy/poll", data=json.dumps({"env": has_env}).encode(), headers=hdr)
            with urllib.request.urlopen(req, timeout=40) as r:
                job = json.loads(r.read().decode("utf-8") or "{}").get("job")
        except Exception:
            time.sleep(3)  # evening213 closed or restarting
            continue
        if not job or not has_env:
            if not has_env:
                time.sleep(5)
            continue
        argv = job.get("argv") or []
        if not argv or argv[0] not in ALLOWED_SUBCOMMANDS or not all(isinstance(a, str) for a in argv):
            result = {"code": 2, "stdout": "", "stderr": "command not allowed"}
        else:
            try:
                res = subprocess.run([*api, *argv], capture_output=True, text=True,
                                     encoding="utf-8", errors="replace", timeout=90, **_no_window())
                result = {"code": res.returncode, "stdout": res.stdout[-20000:], "stderr": res.stderr[-4000:]}
            except Exception as e:
                result = {"code": 1, "stdout": "", "stderr": str(e)}
        try:
            body = json.dumps({"id": job.get("id"), "result": result}).encode()
            urllib.request.urlopen(urllib.request.Request(f"{url}/agy/result", data=body, headers=hdr), timeout=20).close()
        except Exception:
            pass


if __name__ == "__main__" and "--relay" in sys.argv:
    relay_main()
