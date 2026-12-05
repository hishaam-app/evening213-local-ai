"""
Local OpenAI-compatible subscription bridge server for evening213 local.

Discovers and drives locally installed subscription CLIs:
  - Claude Code CLI (`claude` / `@anthropic-ai/claude-code`) -> Claude Pro/Max
  - Gemini CLI (`gemini` / `@google/gemini-cli`)            -> Google / Gemini subscription
    (when Google Antigravity is installed, Gemini runs through Antigravity instead: see antigravity.py)
  - Codex CLI (`codex` / `@openai/codex`)                   -> ChatGPT Plus/Pro

Exposes an authenticated OpenAI-compatible HTTP API on 127.0.0.1:
  - GET  /v1/models
  - POST /v1/chat/completions  (streaming SSE and non-streaming JSON)

Every active CLI subprocess is tracked so Stop / KILL terminates it immediately.
"""
import base64
import json
import os
import re
import secrets
import shutil
import subprocess
import tempfile
import threading
import time
import uuid
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from antigravity import Antigravity, DOWNLOAD_URL as AGY_DOWNLOAD_URL, MODELS as AGY_MODELS

IS_WIN = os.name == "nt"
DEFAULT_DATA_DIR = Path(os.environ.get("APPDATA") or Path.home()) / (
    "evenining213-local" if IS_WIN else ".evenining213-local"
)

SUBSCRIPTION_PROVIDERS = ("anthropic", "gemini", "openai")

CLI_PACKAGES = {
    "anthropic": "@anthropic-ai/claude-code",
    "gemini": "@google/gemini-cli",
    "openai": "@openai/codex",
}

DEFAULT_CLAUDE_MODELS = [
    {"id": "claude-opus-5-5", "caps": ["tools", "thinking"]},
    {"id": "claude-sonnet-5-5", "caps": ["tools", "thinking"]},
    {"id": "claude-haiku-5-5", "caps": ["tools", "thinking"]},
]

DEFAULT_GEMINI_MODELS = [
    {"id": "gemini-2.5-pro", "caps": ["tools", "thinking"]},
    {"id": "gemini-3.5-flash", "caps": ["tools", "thinking"]},
    {"id": "gemini-3.1-flash-lite", "caps": ["tools"]},
]

DEFAULT_OPENAI_SUB_MODELS = [
    {"id": "gpt-6.2-sol", "caps": ["tools", "thinking"]},
    {"id": "gpt-6.2-astra", "caps": ["tools", "thinking"]},
    {"id": "gpt-6.1-sol", "caps": ["tools", "thinking"]},
    {"id": "gpt-5.4", "caps": ["tools", "thinking"]},
]

# Gemini CLI: pick "Login with Google" (Code Assist OAuth) without the interactive auth dialog.
GEMINI_OAUTH_ENV = {"GOOGLE_GENAI_USE_GCA": "true"}

LOGIN_TIMEOUT_S = 300

# Google stopped serving Gemini CLI to personal "Code Assist for individuals" accounts.
_GEMINI_BLOCK_RE = re.compile(r"no longer supported for Gemini Code Assist|migrate to the Antigravity", re.I)
GEMINI_BLOCKED_MSG = (
    "Google no longer lets Gemini CLI use personal Google accounts (it points to Antigravity instead). "
    "Your sign-in is fine, but the subscription route is closed: add a Gemini API key from aistudio.google.com "
    "in Accounts, or use Claude / ChatGPT."
)
_AUTH_URL_RE = re.compile(r"https://[^\s<>\"']+")
_BROWSER_FAIL_RE = re.compile(r"(fail|unable|could ?n[o']t).{0,20}open.{0,20}browser", re.I)

DENY_ALL_GEMINI_POLICY = (
    "# Deny all built-in Gemini CLI tools so evening213 local controls execution and approvals.\n"
    "[[rule]]\n"
    'toolName = "*"\n'
    'decision = "deny"\n'
    "priority = 999\n"
    'denyMessage = "Built-in CLI tools are disabled; emit evening213 tool calls instead."\n'
)


def _kill_tree(pid):
    if IS_WIN:
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True)
    else:
        try:
            os.killpg(pid, 9)
        except Exception:
            pass


def _no_window_kwargs():
    if IS_WIN:
        return {"creationflags": subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP}
    return {"start_new_session": True}


def _read_json(path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        return default


def _npm_search_roots(data_dir=None):
    """Return npm tool directories in discovery priority order."""
    dd = Path(data_dir) if data_dir else DEFAULT_DATA_DIR
    roots = [dd / "tools" / "npm"]
    if IS_WIN and os.environ.get("APPDATA"):
        roots.append(Path(os.environ["APPDATA"]) / "npm")
    roots.append(Path.home() / ".openmausbot" / "tools" / "npm")
    seen, out = set(), []
    for r in roots:
        key = str(r).lower()
        if key not in seen:
            seen.add(key)
            out.append(r)
    return out


def _find_node():
    node = shutil.which("node")
    if node:
        return node
    if IS_WIN:
        for cand in (
            Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "nodejs" / "node.exe",
            Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "nodejs" / "node.exe",
        ):
            if cand.is_file():
                return str(cand)
    return None


def _find_npm():
    for name in ("npm.cmd", "npm") if IS_WIN else ("npm",):
        p = shutil.which(name)
        if p:
            return p
    if IS_WIN:
        cand = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "nodejs" / "npm.cmd"
        if cand.is_file():
            return str(cand)
    return None


def _resolve_claude_in_npm(root):
    """Resolve Claude Code native binary or JS entry inside an npm prefix."""
    pkg = root / "node_modules" / "@anthropic-ai" / "claude-code"
    for cand in (pkg / "bin" / "claude.exe", pkg / "bin" / "claude"):
        if cand.is_file():
            return {"argv": [str(cand)], "display": str(cand)}
    cli_js = pkg / "cli.js"
    if cli_js.is_file():
        node = _find_node()
        if node:
            return {"argv": [node, str(cli_js)], "display": str(cli_js)}
    for sh in (("claude.cmd", "claude.exe", "claude") if IS_WIN else ("claude",)):
        for base in (root, root / "node_modules" / ".bin"):
            c = base / sh
            if c.is_file():
                return {"argv": [str(c)], "display": str(c)}
    return None


def _resolve_gemini_in_npm(root):
    """Resolve Gemini CLI JS bundle (preferred over .cmd) inside an npm prefix."""
    pkg = root / "node_modules" / "@google" / "gemini-cli"
    node = _find_node()
    for rel in (Path("bundle") / "gemini.js", Path("dist") / "index.js"):
        js = pkg / rel
        if js.is_file() and node:
            return {"argv": [node, str(js)], "display": str(js)}
    for sh in (("gemini.cmd", "gemini") if IS_WIN else ("gemini",)):
        for base in (root, root / "node_modules" / ".bin"):
            c = base / sh
            if c.is_file():
                return {"argv": [str(c)], "display": str(c)}
    return None


def _resolve_codex_in_npm(root):
    """Resolve OpenAI Codex CLI binary inside an npm prefix."""
    pkg = root / "node_modules" / "@openai" / "codex"
    for rel in (
        Path("bin") / "codex.exe",
        Path("bin") / "codex",
        Path("vendor") / "x86_64-pc-windows-msvc" / "codex" / "codex.exe",
    ):
        c = pkg / rel
        if c.is_file():
            return {"argv": [str(c)], "display": str(c)}
    js = pkg / "bin" / "codex.js"
    node = _find_node()
    if js.is_file() and node:
        return {"argv": [node, str(js)], "display": str(js)}
    for sh in (("codex.exe", "codex.cmd", "codex") if IS_WIN else ("codex",)):
        for base in (root, root / "node_modules" / ".bin"):
            c = base / sh
            if c.is_file():
                return {"argv": [str(c)], "display": str(c)}
    return None


def discover_cli(provider, data_dir=None):
    """
    Locate the CLI command for 'anthropic', 'gemini', or 'openai'.
    Returns {"argv": [...], "display": str} or None.
    """
    roots = _npm_search_roots(data_dir)
    resolvers = {
        "anthropic": _resolve_claude_in_npm,
        "gemini": _resolve_gemini_in_npm,
        "openai": _resolve_codex_in_npm,
    }
    fn = resolvers.get(provider)
    if not fn:
        return None

    for root in roots:
        found = fn(root)
        if found:
            return found

    # Codex Desktop on Windows bundles codex.exe under %LOCALAPPDATA%\OpenAI\Codex\bin\<hash>\codex.exe
    if provider == "openai" and IS_WIN and os.environ.get("LOCALAPPDATA"):
        codex_bin_dir = Path(os.environ["LOCALAPPDATA"]) / "OpenAI" / "Codex" / "bin"
        if codex_bin_dir.is_dir():
            cands = sorted(
                codex_bin_dir.glob("*/codex.exe"),
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )
            if cands:
                return {"argv": [str(cands[0])], "display": str(cands[0])}

    # PATH fallback
    bin_names = {
        "anthropic": ("claude.exe", "claude.cmd", "claude") if IS_WIN else ("claude",),
        "gemini": ("gemini.cmd", "gemini") if IS_WIN else ("gemini",),
        "openai": ("codex.exe", "codex.cmd", "codex") if IS_WIN else ("codex",),
    }[provider]
    for name in bin_names:
        hit = shutil.which(name)
        if hit:
            # If PATH hit is a wrapper inside an npm dir, prefer the underlying exe/js
            hit_path = Path(hit)
            resolved = fn(hit_path.parent)
            if resolved:
                return resolved
            return {"argv": [hit], "display": hit}
    return None


def _clean_env(strip_vars, extra=None):
    env = dict(os.environ)
    for k in strip_vars:
        env.pop(k, None)
    if extra:
        env.update(extra)
    return env


def check_cli_auth(provider, cli_info=None, data_dir=None):
    """Inspect CLI installation and subscription login status."""
    cli = cli_info if cli_info is not None else discover_cli(provider, data_dir=data_dir)
    base = {
        "installed": bool(cli),
        "logged_in": False,
        "cli_path": cli["display"] if cli else "",
        "email": "",
        "plan": "",
        "detail": "",
        "package": CLI_PACKAGES.get(provider, ""),
    }
    if not cli:
        base["detail"] = "CLI not installed"
        return base

    if provider == "anthropic":
        try:
            env = _clean_env(("ANTHROPIC_API_KEY",))
            res = subprocess.run(
                cli["argv"] + ["auth", "status"],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=8, env=env, **_no_window_kwargs(),
            )
            raw = (res.stdout or "").strip()
            data = json.loads(raw) if raw.startswith("{") else {}
            logged = bool(data.get("loggedIn"))
            base["logged_in"] = logged
            base["email"] = str(data.get("email") or "")
            base["plan"] = str(data.get("subscriptionType") or data.get("planTier") or "")
            if logged:
                parts = [p for p in (base["plan"].title() if base["plan"] else "Claude", base["email"]) if p]
                base["detail"] = " · ".join(parts)
            else:
                base["detail"] = "Installed — sign in to Claude"
        except Exception as e:
            base["detail"] = f"Status check failed: {e}"
        return base

    if provider == "gemini":
        gem_dir = Path.home() / ".gemini"
        oauth = _read_json(gem_dir / "oauth_creds.json", {})
        accts = _read_json(gem_dir / "google_accounts.json", {})
        has_token = isinstance(oauth, dict) and bool(oauth.get("refresh_token") or oauth.get("access_token"))
        active_email = str(accts.get("active") or "") if isinstance(accts, dict) else ""
        logged = has_token or bool(active_email)
        base["logged_in"] = logged
        base["email"] = active_email
        base["plan"] = "Google" if logged else ""
        base["detail"] = (f"Google · {active_email}" if active_email else "Google account connected") if logged else "Installed — sign in with Google"
        return base

    if provider == "openai":
        try:
            env = _clean_env(("OPENAI_API_KEY",))
            res = subprocess.run(
                cli["argv"] + ["login", "status"],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=8, env=env, **_no_window_kwargs(),
            )
            out = ((res.stdout or "") + " " + (res.stderr or "")).strip()
            low = out.lower()
            logged = res.returncode == 0 and ("logged in" in low) and ("not logged in" not in low)
            base["logged_in"] = logged
            if logged:
                base["plan"] = "ChatGPT"
                base["detail"] = out.splitlines()[0][:80]
            else:
                base["detail"] = "Installed — sign in to ChatGPT"
        except Exception as e:
            # Fallback to ~/.codex/auth.json check
            auth = _read_json(Path.home() / ".codex" / "auth.json", {})
            if isinstance(auth, dict) and auth.get("tokens"):
                base["logged_in"] = True
                base["plan"] = "ChatGPT"
                base["detail"] = "ChatGPT session detected"
            else:
                base["detail"] = f"Status check failed: {e}"
        return base

    return base


def _extract_prompt_and_system(messages):
    """
    Separate system messages from conversation messages for OpenAI-compatible
    /v1/chat/completions requests. Returns (system_text, user_prompt_text, images_b64).
    """
    sys_parts = []
    turns = []
    images = []
    for m in messages or []:
        role = str(m.get("role") or "user")
        content = m.get("content")
        text_parts = []
        if isinstance(content, str):
            text_parts.append(content)
        elif isinstance(content, list):
            for part in content:
                if not isinstance(part, dict):
                    continue
                if part.get("type") == "text":
                    text_parts.append(str(part.get("text") or ""))
                elif part.get("type") == "image_url":
                    url = str((part.get("image_url") or {}).get("url") or "")
                    if url.startswith("data:") and ";base64," in url:
                        images.append(url.split(";base64,", 1)[1])
        text = "\n".join(p for p in text_parts if p)
        if role == "system":
            if text:
                sys_parts.append(text)
        elif role == "assistant":
            turns.append(f"[Assistant]\n{text}" if text else "[Assistant]")
        elif role == "tool":
            tname = m.get("name") or "tool"
            turns.append(f'<e213_tool_result name="{tname}">\n{text}\n</e213_tool_result>')
        else:
            turns.append(f"[User]\n{text}" if len(messages or []) > 2 else text)
    system = "\n\n".join(sys_parts).strip()
    if len(turns) == 1 and turns[0].startswith("[User]\n"):
        prompt = turns[0][len("[User]\n"):]
    else:
        prompt = "\n\n".join(turns).strip()
    return system, prompt or "(empty prompt)", images


def parse_claude_stream_line(line, state):
    """
    Parse one JSONL line from `claude -p --output-format stream-json --verbose --include-partial-messages`.
    Yields ("thinking", str) | ("text", str) | ("usage", dict) | ("error", str).
    """
    line = (line or "").strip()
    if not line or not line.startswith("{"):
        return []
    try:
        ev = json.loads(line)
    except ValueError:
        return []
    out = []
    etype = ev.get("type")
    if etype == "stream_event":
        inner = ev.get("event") or {}
        if inner.get("type") == "content_block_delta":
            delta = inner.get("delta") or {}
            dtype = delta.get("type")
            if dtype == "thinking_delta" and delta.get("thinking"):
                state["saw_stream"] = True
                out.append(("thinking", delta["thinking"]))
            elif dtype == "text_delta" and delta.get("text"):
                state["saw_stream"] = True
                out.append(("text", delta["text"]))
        elif inner.get("type") == "message_delta":
            usage = inner.get("usage") or {}
            if usage.get("output_tokens"):
                state["output_tokens"] = usage["output_tokens"]
        elif inner.get("type") == "message_start":
            usage = (inner.get("message") or {}).get("usage") or {}
            if usage.get("input_tokens"):
                state["input_tokens"] = usage["input_tokens"]
    elif etype == "assistant":
        if ev.get("is_api_error_message") or ev.get("error"):
            blocks = (ev.get("message") or {}).get("content") or []
            msg = " ".join(b.get("text", "") for b in blocks if isinstance(b, dict) and b.get("type") == "text").strip()
            out.append(("error", msg or str(ev.get("error") or "Claude CLI error")))
        elif not state.get("saw_stream"):
            for b in (ev.get("message") or {}).get("content") or []:
                if not isinstance(b, dict):
                    continue
                if b.get("type") == "thinking" and b.get("thinking"):
                    out.append(("thinking", b["thinking"]))
                elif b.get("type") == "text" and b.get("text"):
                    out.append(("text", b["text"]))
    elif etype == "result":
        usage = ev.get("usage") or {}
        in_tok = usage.get("input_tokens") or state.get("input_tokens", 0)
        out_tok = usage.get("output_tokens") or state.get("output_tokens", 0)
        if ev.get("is_error"):
            out.append(("error", str(ev.get("result") or "Claude CLI returned an error.")))
        else:
            if not state.get("saw_stream") and ev.get("result") and not state.get("emitted_any"):
                out.append(("text", str(ev["result"])))
            out.append(("usage", {"prompt_tokens": int(in_tok or 0), "completion_tokens": int(out_tok or 0)}))
    if any(k in ("text", "thinking") for k, _ in out):
        state["emitted_any"] = True
    return out


def parse_gemini_stream_line(line, state):
    """
    Parse one JSONL line from `gemini -o stream-json`.
    Yields ("thinking", str) | ("text", str) | ("usage", dict) | ("error", str).
    """
    line = (line or "").strip()
    if not line or not line.startswith("{"):
        return []
    try:
        ev = json.loads(line)
    except ValueError:
        return []
    out = []
    etype = ev.get("type")
    if etype == "message" and ev.get("role") in ("assistant", "model", None):
        content = ev.get("content")
        if isinstance(content, str) and content:
            if ev.get("delta"):
                state["saw_delta"] = True
                out.append(("text", content))
            elif not state.get("saw_delta"):
                out.append(("text", content))
    elif etype in ("thought", "thinking"):
        txt = ev.get("content") or ev.get("text") or ev.get("thought") or ""
        if txt:
            out.append(("thinking", str(txt)))
    elif etype == "error":
        err = ev.get("message") or ev.get("error") or "Gemini CLI error"
        if isinstance(err, dict):
            err = err.get("message") or json.dumps(err)
        out.append(("error", str(err)))
    elif etype == "result":
        if ev.get("status") == "error":
            err = ev.get("error") or ev.get("message") or "Gemini CLI returned an error."
            if isinstance(err, dict):
                err = err.get("message") or json.dumps(err)
            out.append(("error", str(err)))
        else:
            stats = ev.get("stats") or ev.get("usage") or {}
            out.append(("usage", {
                "prompt_tokens": int(stats.get("input_tokens") or stats.get("prompt_tokens") or 0),
                "completion_tokens": int(stats.get("output_tokens") or stats.get("completion_tokens") or 0),
            }))
    return out


def parse_codex_stream_line(line, state):
    """
    Parse one JSONL line from `codex exec --json`.
    Yields ("thinking", str) | ("text", str) | ("usage", dict) | ("error", str).
    """
    line = (line or "").strip()
    if not line or not line.startswith("{"):
        return []
    try:
        ev = json.loads(line)
    except ValueError:
        return []
    out = []
    etype = ev.get("type")
    if etype in ("item.updated", "item.completed"):
        item = ev.get("item") or {}
        iid = str(item.get("id") or item.get("type") or "item")
        itype = item.get("type")
        txt = str(item.get("text") or "")
        if itype in ("agent_message", "message", "reasoning") and txt:
            sent_map = state.setdefault("item_len", {})
            prev_n = sent_map.get(iid, 0)
            if len(txt) > prev_n:
                chunk = txt[prev_n:]
                sent_map[iid] = len(txt)
                out.append(("thinking" if itype == "reasoning" else "text", chunk))
    elif etype == "item.agent_message.delta" and ev.get("delta"):
        out.append(("text", str(ev["delta"])))
    elif etype == "item.reasoning.delta" and ev.get("delta"):
        out.append(("thinking", str(ev["delta"])))
    elif etype in ("error", "turn.failed"):
        err = ev.get("message") or (ev.get("error") or {}).get("message") or "Codex CLI error"
        out.append(("error", str(err)))
    elif etype == "turn.completed":
        usage = ev.get("usage") or {}
        out.append(("usage", {
            "prompt_tokens": int(usage.get("input_tokens") or 0),
            "completion_tokens": int(usage.get("output_tokens") or 0),
        }))
    return out


def _resolve_provider_and_model(raw_model):
    ref = str(raw_model or "").strip()
    for sep in (":", "/"):
        if sep in ref:
            head, tail = ref.split(sep, 1)
            if head in SUBSCRIPTION_PROVIDERS and tail:
                return head, tail
    low = ref.lower()
    if low.startswith("claude") or low in ("opus", "sonnet", "haiku"):
        return "anthropic", ref
    if low.startswith("gemini") or low == "auto":
        return "gemini", ref
    if low.startswith(("gpt", "o1", "o3", "o4", "chatgpt", "codex")):
        return "openai", ref
    return "", ref


class SubscriptionBridge:
    """
    Manages subscription CLI discovery, auth checks, browser OAuth logins, local npm installs,
    subprocess tracking (Stop/KILL), and an authenticated 127.0.0.1 OpenAI-compatible HTTP server.
    """

    def __init__(self, data_dir=None, token=None, on_change=None):
        self.data_dir = Path(data_dir) if data_dir else DEFAULT_DATA_DIR
        self.tools_npm_dir = self.data_dir / "tools" / "npm"
        self.token = token or secrets.token_urlsafe(24)
        self._on_change = on_change
        self._lock = threading.RLock()
        self._procs = set()
        self._status_cache = {}
        self._models_cache = {}
        self._install_state = {p: {"installing": False, "install_error": "", "log": ""} for p in SUBSCRIPTION_PROVIDERS}
        self._blocked_path = self.data_dir / "tools" / "blocked.json"
        self._blocked = _read_json(self._blocked_path, {}) if self._blocked_path.is_file() else {}
        self._login_procs = {}
        self._login_state = {p: {"login_active": False, "login_url": "", "login_error": ""} for p in SUBSCRIPTION_PROVIDERS}
        self._server = None
        self._thread = None
        self.port = 0
        self.antigravity = Antigravity(self.data_dir, on_change=self._agy_changed)

    def _agy_changed(self):
        self.invalidate_cache("gemini")
        if self._on_change:
            self._on_change()

    def uses_antigravity(self, provider):
        """Gemini subscription goes through Antigravity whenever Antigravity is installed."""
        return provider == "gemini" and self.antigravity.installed()

    # ------------------------------------------------------------------ lifecycle & subprocess tracking
    @property
    def base_url(self):
        return f"http://127.0.0.1:{self.port}" if self.port else ""

    def start(self, preferred_port=0):
        with self._lock:
            if self._server is not None:
                return self.base_url
            bridge = self

            class SubHandler(BaseHTTPRequestHandler):
                protocol_version = "HTTP/1.1"

                def log_message(self, *a):
                    pass

                def _host_ok(self):
                    return (self.headers.get("Host") or "").split(":")[0] in ("127.0.0.1", "localhost")

                def _auth_ok(self):
                    if not self._host_ok():
                        return False
                    x_tok = self.headers.get("X-Token") or ""
                    auth = self.headers.get("Authorization") or ""
                    bearer = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
                    tok = x_tok or bearer
                    return bool(tok) and secrets.compare_digest(tok, bridge.token)

                def _json(self, code, payload):
                    data = json.dumps(payload).encode("utf-8")
                    self.send_response(code)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(data)))
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    self.wfile.write(data)

                def do_GET(self):
                    u = urlparse(self.path)
                    if not self._auth_ok():
                        return self._json(401, {"error": {"message": "Unauthorized", "type": "auth_error"}})
                    if u.path == "/v1/models":
                        qs = parse_qs(u.query)
                        prov_filter = (qs.get("provider") or [""])[0].strip()
                        return self._json(200, bridge.openai_models_payload(prov_filter or None))
                    if u.path == "/v1/status":
                        return self._json(200, bridge.all_statuses(force=False))
                    return self._json(404, {"error": {"message": "Not found"}})

                def do_POST(self):
                    u = urlparse(self.path)
                    if not self._auth_ok():
                        return self._json(401, {"error": {"message": "Unauthorized", "type": "auth_error"}})
                    if u.path != "/v1/chat/completions":
                        return self._json(404, {"error": {"message": "Not found"}})
                    n = int(self.headers.get("Content-Length") or 0)
                    try:
                        body = json.loads(self.rfile.read(n) or b"{}")
                    except ValueError:
                        return self._json(400, {"error": {"message": "Invalid JSON body"}})
                    return bridge._handle_chat_completion(self, body)

            try:
                srv = ThreadingHTTPServer(("127.0.0.1", preferred_port), SubHandler)
            except OSError:
                srv = ThreadingHTTPServer(("127.0.0.1", 0), SubHandler)
            srv.daemon_threads = True
            self._server = srv
            self.port = srv.server_address[1]
            self._thread = threading.Thread(target=srv.serve_forever, daemon=True)
            self._thread.start()
            return self.base_url

    def shutdown(self):
        self.kill_all()
        with self._lock:
            srv, self._server, self.port = self._server, None, 0
        if srv is not None:
            try:
                srv.shutdown()
                srv.server_close()
            except Exception:
                pass

    def _track_proc(self, proc):
        with self._lock:
            self._procs.add(proc)

    def _untrack_proc(self, proc):
        with self._lock:
            self._procs.discard(proc)

    def kill_all(self):
        with self._lock:
            procs = list(self._procs)
        for p in procs:
            try:
                if p.poll() is None:
                    _kill_tree(p.pid)
            except Exception:
                pass

    # ------------------------------------------------------------------ discovery & auth status
    def discover(self, provider):
        return discover_cli(provider, data_dir=self.data_dir)

    def status(self, provider, force=False):
        if provider not in SUBSCRIPTION_PROVIDERS:
            return {"installed": False, "logged_in": False, "detail": "Unsupported provider"}
        if self.uses_antigravity(provider):
            return self.antigravity.status()
        now = time.time()
        with self._lock:
            cached = self._status_cache.get(provider)
            inst = dict(self._install_state.get(provider, {}))
            inst.update(self._login_state.get(provider, {}))
        if cached and not force and (now - cached["ts"] < 15.0):
            return {**cached["data"], **inst}
        info = self._apply_block(provider, check_cli_auth(provider, data_dir=self.data_dir))
        with self._lock:
            self._status_cache[provider] = {"ts": now, "data": info}
            inst = dict(self._install_state.get(provider, {}))
            inst.update(self._login_state.get(provider, {}))
        return {**info, **inst}

    # ------------------------------------------------------------------ provider-side blocks (e.g. Gemini CLI for personal accounts)
    def _apply_block(self, provider, info):
        blk = self._blocked.get(provider) if isinstance(self._blocked, dict) else None
        if blk and info.get("logged_in"):
            info = {**info, "logged_in": False, "signed_in": True, "blocked": True,
                    "detail": blk.get("reason") or "Subscription route blocked by the provider"}
        return info

    def set_blocked(self, provider, reason):
        with self._lock:
            if reason:
                self._blocked[provider] = {"reason": reason, "at": time.time()}
            else:
                self._blocked.pop(provider, None)
            try:
                self._blocked_path.parent.mkdir(parents=True, exist_ok=True)
                self._blocked_path.write_text(json.dumps(self._blocked), encoding="utf-8")
            except OSError:
                pass
        self.invalidate_cache(provider)
        if self._on_change:
            self._on_change()

    def all_statuses(self, force=False):
        return {p: self.status(p, force=force) for p in SUBSCRIPTION_PROVIDERS}

    def invalidate_cache(self, provider=None):
        with self._lock:
            if provider:
                self._status_cache.pop(provider, None)
                self._models_cache.pop(provider, None)
            else:
                self._status_cache.clear()
                self._models_cache.clear()

    # ------------------------------------------------------------------ 1-click login & local npm install
    def _login_command(self, provider, cli):
        """Headless login command per CLI. Every CLI opens the OAuth page in the default browser itself."""
        if provider == "anthropic":
            return cli["argv"] + ["auth", "login", "--claudeai"], _clean_env(("ANTHROPIC_API_KEY",)), ""
        if provider == "gemini":
            # Headless Gemini CLI with Login-with-Google selected: asks "[Y/n]" on stdin,
            # then opens accounts.google.com and waits on a 127.0.0.1 callback.
            argv = cli["argv"] + [
                "-p", "Reply with exactly: OK",
                "-o", "text",
                "--skip-trust",
                "--policy", str(self._ensure_gemini_policy()),
                "-e", "none",
            ]
            env = _clean_env(("GEMINI_API_KEY", "GOOGLE_API_KEY", "NO_BROWSER"), GEMINI_OAUTH_ENV)
            return argv, env, "y\n"
        return cli["argv"] + ["login"], _clean_env(("OPENAI_API_KEY",)), ""

    def login_state(self, provider):
        with self._lock:
            return dict(self._login_state.get(provider) or {})

    def launch_login(self, provider, wait_for_url=10.0):
        """
        Start the CLI's OAuth sign-in without a terminal window. The CLI opens the provider's
        login page in the default browser; we capture the auth URL as a fallback and refresh
        the account status automatically when the CLI exits.
        """
        if provider not in SUBSCRIPTION_PROVIDERS:
            raise ValueError(f"Unknown subscription provider: {provider}")
        if self.uses_antigravity(provider):
            return self.antigravity.connect()
        cli = self.discover(provider)
        if not cli:
            raise RuntimeError(f"{provider} CLI is not installed yet. Click Install CLI first.")

        # Only one sign-in per provider at a time.
        with self._lock:
            old = self._login_procs.pop(provider, None)
        if old is not None and old.poll() is None:
            _kill_tree(old.pid)

        restore_gemini = None
        if provider == "gemini":
            creds = Path.home() / ".gemini" / "oauth_creds.json"
            if creds.is_file():
                # Re-sign in: park the old token so Gemini CLI starts a fresh Google login.
                bak = creds.with_name("oauth_creds.e213-backup.json")
                try:
                    shutil.move(str(creds), str(bak))
                    restore_gemini = (bak, creds)
                except OSError:
                    pass

        argv, env, stdin_text = self._login_command(provider, cli)
        proc = subprocess.Popen(
            argv, env=env,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace", bufsize=1,
            **_no_window_kwargs(),
        )
        self._track_proc(proc)
        url_ready = threading.Event()
        with self._lock:
            self._login_procs[provider] = proc
            self._login_state[provider] = {"login_active": True, "login_url": "", "login_error": ""}
        self.invalidate_cache(provider)

        if stdin_text:
            try:
                proc.stdin.write(stdin_text)
                proc.stdin.flush()
            except OSError:
                pass

        def reader():
            tail, url, opened_fallback = [], "", False
            try:
                for line in proc.stdout:
                    s = line.strip()
                    if not s:
                        continue
                    tail = (tail + [s])[-8:]
                    if not url:
                        m = _AUTH_URL_RE.search(s)
                        if m:
                            url = m.group(0).rstrip(".,;)'\"")
                            with self._lock:
                                self._login_state[provider]["login_url"] = url
                            url_ready.set()
                    if url and not opened_fallback and _BROWSER_FAIL_RE.search(s):
                        opened_fallback = True
                        webbrowser.open(url)
                rc = proc.wait()
            except Exception as e:
                rc, tail = -1, tail + [str(e)]
            finally:
                self._untrack_proc(proc)
                try:
                    proc.stdin.close()
                except Exception:
                    pass
            url_ready.set()
            joined = "\n".join(tail)
            if provider == "gemini":
                self.set_blocked("gemini", GEMINI_BLOCKED_MSG if _GEMINI_BLOCK_RE.search(joined) else "")
            info = self._apply_block(provider, check_cli_auth(provider, data_dir=self.data_dir))
            if restore_gemini:
                bak, creds = restore_gemini
                try:
                    if info.get("logged_in") or creds.is_file():
                        bak.unlink(missing_ok=True)
                    else:
                        shutil.move(str(bak), str(creds))  # login failed: keep the previous account
                except OSError:
                    pass
            err = ""
            if info.get("blocked"):
                err = info.get("detail", "")
            elif not info.get("logged_in"):
                err = (tail[-1] if tail else f"CLI exited with code {rc}")[:240]
            with self._lock:
                if self._login_procs.get(provider) is proc:
                    self._login_procs.pop(provider, None)
                    self._login_state[provider] = {"login_active": False, "login_url": "", "login_error": err}
            self.invalidate_cache(provider)
            if self._on_change:
                self._on_change()

        def watchdog():
            if proc.poll() is None:
                _kill_tree(proc.pid)

        threading.Thread(target=reader, daemon=True).start()
        timer = threading.Timer(LOGIN_TIMEOUT_S, watchdog)
        timer.daemon = True
        timer.start()

        url_ready.wait(wait_for_url)
        st = self.login_state(provider)
        if st.get("login_error"):
            raise RuntimeError(st["login_error"])
        if self._on_change:
            self._on_change()
        return {
            "ok": True,
            "provider": provider,
            "auth_url": st.get("login_url", ""),
            "message": "Sign-in page opened in your browser. Status updates automatically when you finish.",
        }

    def cancel_login(self, provider):
        with self._lock:
            proc = self._login_procs.get(provider)
        if proc is not None and proc.poll() is None:
            _kill_tree(proc.pid)
        return {"ok": True}

    def install_cli(self, provider):
        if provider not in SUBSCRIPTION_PROVIDERS:
            raise ValueError(f"Unknown subscription provider: {provider}")
        if provider == "gemini" and not self.antigravity.installed():
            # Gemini CLI no longer serves personal Google accounts: point to Antigravity instead.
            webbrowser.open(AGY_DOWNLOAD_URL)
            return {"ok": True, "opened": AGY_DOWNLOAD_URL, "package": "Google Antigravity"}
        pkg = CLI_PACKAGES[provider]
        npm = _find_npm()
        if not npm:
            raise RuntimeError("Node.js / npm is not installed on this PC. Install Node.js (nodejs.org) first.")
        with self._lock:
            st = self._install_state[provider]
            if st["installing"]:
                return {"ok": True, "installing": True, "package": pkg}
            st["installing"] = True
            st["install_error"] = ""
            st["log"] = f"Installing {pkg}…"

        if self._on_change:
            self._on_change()

        def worker():
            try:
                self.tools_npm_dir.mkdir(parents=True, exist_ok=True)
                p = subprocess.Popen(
                    [npm, "install", "--prefix", str(self.tools_npm_dir), "--no-audit", "--no-fund", pkg],
                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                    text=True, encoding="utf-8", errors="replace", **_no_window_kwargs(),
                )
                self._track_proc(p)
                tail = []
                try:
                    for line in p.stdout:
                        s = line.strip()
                        if s:
                            tail.append(s)
                            tail = tail[-8:]
                    rc = p.wait()
                finally:
                    self._untrack_proc(p)
                if rc != 0:
                    raise RuntimeError(tail[-1] if tail else f"npm exited with code {rc}")
                self.invalidate_cache(provider)
                with self._lock:
                    self._install_state[provider] = {"installing": False, "install_error": "", "log": f"Installed {pkg}"}
            except Exception as e:
                with self._lock:
                    self._install_state[provider] = {"installing": False, "install_error": str(e), "log": ""}
            finally:
                if self._on_change:
                    self._on_change()

        threading.Thread(target=worker, daemon=True).start()
        return {"ok": True, "installing": True, "package": pkg}

    # ------------------------------------------------------------------ models listing
    def list_models(self, provider, force=False):
        now = time.time()
        with self._lock:
            cached = self._models_cache.get(provider)
        if cached and not force and (now - cached["ts"] < 60.0):
            return list(cached["models"])

        models = []
        if provider == "anthropic":
            models = list(DEFAULT_CLAUDE_MODELS)
        elif provider == "gemini" and self.uses_antigravity(provider):
            models = list(AGY_MODELS)
        elif provider == "gemini":
            cli = self.discover("gemini")
            if cli:
                try:
                    env = _clean_env(("GEMINI_API_KEY", "GOOGLE_API_KEY"), GEMINI_OAUTH_ENV)
                    res = subprocess.run(
                        cli["argv"] + ["--list-models", "-o", "json"],
                        capture_output=True, text=True, encoding="utf-8", errors="replace",
                        timeout=12, env=env, **_no_window_kwargs(),
                    )
                    raw = (res.stdout or "").strip()
                    idx = raw.find("[")
                    if idx >= 0:
                        items = json.loads(raw[idx:])
                        seen = set()
                        for it in items:
                            mid = str(it.get("modelId") or it.get("id") or "").strip()
                            if mid and mid not in seen:
                                seen.add(mid)
                                models.append({"id": mid, "caps": ["tools", "thinking"]})
                        # Prefer concrete models above "auto"
                        models.sort(key=lambda m: (m["id"] == "auto", m["id"]))
                except Exception:
                    pass
            if not models:
                models = list(DEFAULT_GEMINI_MODELS)
        elif provider == "openai":
            cache_file = Path.home() / ".codex" / "models_cache.json"
            data = _read_json(cache_file, {})
            seen = set()
            for it in (data.get("models") or []) if isinstance(data, dict) else []:
                slug = str(it.get("slug") or "").strip()
                if slug and slug not in seen and "review" not in slug.lower():
                    seen.add(slug)
                    models.append({"id": slug, "caps": ["tools", "thinking"]})
            if not models:
                models = list(DEFAULT_OPENAI_SUB_MODELS)

        with self._lock:
            self._models_cache[provider] = {"ts": now, "models": models}
        return list(models)

    def openai_models_payload(self, provider_filter=None):
        data = []
        provs = [provider_filter] if provider_filter in SUBSCRIPTION_PROVIDERS else list(SUBSCRIPTION_PROVIDERS)
        for p in provs:
            st = self.status(p)
            if not st.get("logged_in"):
                continue
            for m in self.list_models(p):
                data.append({
                    "id": f"{p}:{m['id']}",
                    "object": "model",
                    "owned_by": p,
                    "provider": p,
                    "model": m["id"],
                    "caps": m.get("caps", ["tools"]),
                    **({"label": m["label"]} if m.get("label") else {}),
                })
        return {"object": "list", "data": data}

    # ------------------------------------------------------------------ CLI streaming execution
    def _ensure_gemini_policy(self):
        p = self.data_dir / "tools" / "gemini-deny-all.toml"
        p.parent.mkdir(parents=True, exist_ok=True)
        if not p.is_file() or p.read_text(encoding="utf-8", errors="replace") != DENY_ALL_GEMINI_POLICY:
            p.write_text(DENY_ALL_GEMINI_POLICY, encoding="utf-8")
        return p

    def stream_cli(self, provider, model, system, prompt, think=True, images=None, cancel=None, on_proc=None):
        """
        Execute the provider's subscription CLI and yield:
            ("thinking", text) | ("text", text) | ("usage", dict)
        Raises RuntimeError on CLI failure or auth issues.
        """
        if self.uses_antigravity(provider):
            yield from self._stream_antigravity(model, system, prompt, images, cancel)
            return
        cli = self.discover(provider)
        if not cli:
            raise RuntimeError(f"{provider} CLI is not installed. Open Accounts and click Install CLI.")

        temp_files = []
        try:
            image_paths = []
            for idx, b64 in enumerate(images or []):
                try:
                    tf = tempfile.NamedTemporaryFile(prefix=f"e213_img_{idx}_", suffix=".jpg", delete=False)
                    tf.write(base64.b64decode(b64))
                    tf.close()
                    image_paths.append(tf.name)
                    temp_files.append(tf.name)
                except Exception:
                    pass

            if provider == "anthropic":
                argv = cli["argv"] + [
                    "-p",
                    "--output-format", "stream-json",
                    "--verbose",
                    "--include-partial-messages",
                    "--tools", "",
                    "--safe-mode",
                    "--no-session-persistence",
                    "--model", model,
                    "--effort", "high" if think else "low",
                    "--system-prompt", system or "You are a helpful assistant.",
                ]
                env = _clean_env(("ANTHROPIC_API_KEY",))
                stdin_text = prompt
                if image_paths:
                    stdin_text += "\n\n[Note: User attached image file(s): " + ", ".join(image_paths) + "]"
                parser = parse_claude_stream_line

            elif provider == "gemini":
                policy_path = self._ensure_gemini_policy()
                sys_file = tempfile.NamedTemporaryFile(
                    mode="w", encoding="utf-8", prefix="e213_gem_sys_", suffix=".md", delete=False
                )
                sys_file.write(system or "You are a helpful assistant.")
                sys_file.close()
                temp_files.append(sys_file.name)
                argv = cli["argv"] + [
                    "-o", "stream-json",
                    "-m", model,
                    "-p", "",
                    "--skip-trust",
                    "--policy", str(policy_path),
                    "-e", "none",
                ]
                env = _clean_env(("GEMINI_API_KEY", "GOOGLE_API_KEY"), {**GEMINI_OAUTH_ENV, "GEMINI_SYSTEM_MD": sys_file.name})
                stdin_text = prompt
                if image_paths:
                    stdin_text += "\n\n[Attached image file(s): " + ", ".join(image_paths) + "]"
                parser = parse_gemini_stream_line

            elif provider == "openai":
                argv = cli["argv"] + [
                    "exec",
                    "--json",
                    "--ephemeral",
                    "--skip-git-repo-check",
                    "--ignore-user-config",
                    "--ignore-rules",
                    "--color", "never",
                    "-s", "read-only",
                    "-c", f'model_reasoning_effort="{"high" if think else "low"}"',
                    "-m", model,
                ]
                for ip in image_paths:
                    argv.extend(["-i", ip])
                argv.append("-")
                env = _clean_env(("OPENAI_API_KEY",))
                stdin_text = (f"[System Instructions]\n{system}\n\n[Conversation]\n{prompt}") if system else prompt
                parser = parse_codex_stream_line
            else:
                raise RuntimeError(f"Unsupported subscription provider: {provider}")

            proc = subprocess.Popen(
                argv,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=env,
                **_no_window_kwargs(),
            )
            self._track_proc(proc)
            if on_proc:
                on_proc(proc)

            stderr_chunks = []

            def _drain_stderr():
                try:
                    for raw in iter(proc.stderr.readline, b""):
                        stderr_chunks.append(raw.decode("utf-8", "replace"))
                except Exception:
                    pass

            err_th = threading.Thread(target=_drain_stderr, daemon=True)
            err_th.start()

            try:
                if proc.stdin:
                    proc.stdin.write(stdin_text.encode("utf-8"))
                    proc.stdin.close()
            except OSError:
                pass

            state = {}
            usage = {"prompt_tokens": 0, "completion_tokens": 0}
            cli_error = ""
            emitted = False
            try:
                for raw in iter(proc.stdout.readline, b""):
                    if cancel is not None and cancel.is_set():
                        _kill_tree(proc.pid)
                        break
                    line = raw.decode("utf-8", "replace")
                    for kind, val in parser(line, state):
                        if kind == "error":
                            cli_error = val
                        elif kind == "usage":
                            usage = val
                        else:
                            emitted = True
                            yield kind, val
                rc = proc.wait()
            finally:
                if proc.poll() is None:
                    _kill_tree(proc.pid)
                self._untrack_proc(proc)
                err_th.join(1.0)

            if cancel is not None and cancel.is_set():
                return
            err_txt = "".join(stderr_chunks).strip()
            if provider == "gemini" and _GEMINI_BLOCK_RE.search(cli_error + "\n" + err_txt):
                self.set_blocked("gemini", GEMINI_BLOCKED_MSG)
                raise RuntimeError(GEMINI_BLOCKED_MSG)
            if cli_error:
                raise RuntimeError(cli_error)
            if rc != 0 and not emitted:
                lines = [l for l in err_txt.splitlines() if l.strip() and not l.startswith(("Warning: True color", "Ripgrep is not available"))]
                raise RuntimeError("\n".join(lines[-6:]) or f"{provider} CLI exited with code {rc}")
            yield "usage", usage
        finally:
            for tf in temp_files:
                try:
                    os.unlink(tf)
                except OSError:
                    pass

    # ------------------------------------------------------------------ OpenAI /v1/chat/completions HTTP handler
    def _stream_antigravity(self, model, system, prompt, images, cancel):
        """Run one turn as an Antigravity agent conversation; status lines arrive as thinking."""
        import queue
        cancel = cancel or threading.Event()
        q, box = queue.Queue(), {}
        if images:
            prompt += "\n\n[The user attached images; they cannot be forwarded to Antigravity.]"

        def work():
            try:
                box["text"] = self.antigravity.ask(system, prompt, model, cancel=cancel,
                                                   on_status=lambda t: q.put(t))
            except InterruptedError:
                box["cancelled"] = True
            except Exception as e:
                box["error"] = str(e)
            finally:
                q.put(None)

        th = threading.Thread(target=work, daemon=True)
        th.start()
        start, last = time.time(), time.time()
        while True:
            try:
                item = q.get(timeout=1.0)
            except queue.Empty:
                if time.time() - last >= 20:  # heartbeat, keeps hang detection calm while the agent works
                    last = time.time()
                    secs = int(last - start)
                    yield "thinking", f"Antigravity agent still working ({secs // 60}:{secs % 60:02d})\n"
                continue
            if item is None:
                break
            last = time.time()
            yield "thinking", item + "\n"
        if box.get("error"):
            raise RuntimeError(box["error"])
        if box.get("cancelled") or cancel.is_set():
            return
        text = box.get("text", "")
        yield "text", text
        yield "usage", {"prompt_tokens": len((system or "") + prompt) // 4, "completion_tokens": len(text) // 4}

    def _handle_chat_completion(self, handler, body):
        raw_model = body.get("model") or ""
        provider, model = _resolve_provider_and_model(raw_model)
        if not provider:
            return handler._json(400, {"error": {"message": f"Unknown model/provider: {raw_model}"}})

        messages = body.get("messages") or []
        system, prompt, images = _extract_prompt_and_system(messages)
        stream = bool(body.get("stream", False))
        effort = str(body.get("reasoning_effort") or "").lower()
        think = body.get("think", effort != "low")

        cid = "chatcmpl-" + uuid.uuid4().hex[:16]
        created = int(time.time())
        cancel = threading.Event()
        active_proc = {"p": None}

        def on_proc(p):
            active_proc["p"] = p

        if not stream:
            text_parts, think_parts, usage = [], [], {"prompt_tokens": 0, "completion_tokens": 0}
            try:
                for kind, val in self.stream_cli(provider, model, system, prompt, think=think, images=images, cancel=cancel, on_proc=on_proc):
                    if kind == "text":
                        text_parts.append(val)
                    elif kind == "thinking":
                        think_parts.append(val)
                    elif kind == "usage":
                        usage = val
            except Exception as e:
                return handler._json(502, {"error": {"message": str(e), "type": "subscription_cli_error"}})
            msg = {"role": "assistant", "content": "".join(text_parts)}
            if think_parts:
                msg["reasoning_content"] = "".join(think_parts)
            return handler._json(200, {
                "id": cid,
                "object": "chat.completion",
                "created": created,
                "model": f"{provider}:{model}",
                "choices": [{"index": 0, "message": msg, "finish_reason": "stop"}],
                "usage": {
                    "prompt_tokens": usage.get("prompt_tokens", 0),
                    "completion_tokens": usage.get("completion_tokens", 0),
                    "total_tokens": usage.get("prompt_tokens", 0) + usage.get("completion_tokens", 0),
                },
            })

        # Streaming SSE response
        handler.send_response(200)
        handler.send_header("Content-Type", "text/event-stream; charset=utf-8")
        handler.send_header("Cache-Control", "no-store")
        handler.send_header("Connection", "close")
        handler.end_headers()
        handler.close_connection = True

        def send_sse(obj):
            payload = f"data: {json.dumps(obj)}\n\n".encode("utf-8")
            handler.wfile.write(payload)
            handler.wfile.flush()

        usage = {"prompt_tokens": 0, "completion_tokens": 0}
        try:
            for kind, val in self.stream_cli(provider, model, system, prompt, think=think, images=images, cancel=cancel, on_proc=on_proc):
                if kind == "thinking":
                    send_sse({
                        "id": cid, "object": "chat.completion.chunk", "created": created, "model": f"{provider}:{model}",
                        "choices": [{"index": 0, "delta": {"reasoning_content": val}, "finish_reason": None}],
                    })
                elif kind == "text":
                    send_sse({
                        "id": cid, "object": "chat.completion.chunk", "created": created, "model": f"{provider}:{model}",
                        "choices": [{"index": 0, "delta": {"content": val}, "finish_reason": None}],
                    })
                elif kind == "usage":
                    usage = val
            send_sse({
                "id": cid, "object": "chat.completion.chunk", "created": created, "model": f"{provider}:{model}",
                "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
                "usage": {
                    "prompt_tokens": usage.get("prompt_tokens", 0),
                    "completion_tokens": usage.get("completion_tokens", 0),
                    "total_tokens": usage.get("prompt_tokens", 0) + usage.get("completion_tokens", 0),
                },
            })
            handler.wfile.write(b"data: [DONE]\n\n")
            handler.wfile.flush()
        except (OSError, ConnectionError):
            cancel.set()
            if active_proc["p"] is not None and active_proc["p"].poll() is None:
                _kill_tree(active_proc["p"].pid)
        except Exception as e:
            try:
                send_sse({"error": {"message": str(e), "type": "subscription_cli_error"}})
                handler.wfile.write(b"data: [DONE]\n\n")
                handler.wfile.flush()
            except Exception:
                pass
