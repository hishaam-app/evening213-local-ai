"""
Agents, tools, permissions, tree orchestration, integrated OpenSwarm board/watchdog,
and persistence for evening213 local.
"""
import json
import os
import re
import subprocess
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path

from architecture import ArchitectureStore, is_cloud_model, migrate_model_ref, validate_architecture
from providers import (
    Cancelled,
    ChatGPT,
    Claude,
    E213Cloud,
    Gemini,
    HybridProvider,
    Ollama,
    ProviderError,
    SubscriptionClient,
    split_model,
)
from subscription_server import SubscriptionBridge
from swarm import SwarmRuntime
import model_tools
import version
from updater import Updater

APP_NAME = "evening213 local"


def cloud_url():
    """evening213 cloud endpoint (empty until the service launches; shipped via auto-update)."""
    return (os.environ.get("E213_CLOUD_URL") or version.CLOUD_URL or "").strip()

IS_WIN = os.name == "nt"
# Keep legacy folder name so existing saved API keys and sessions remain intact
DATA_DIR = Path(os.environ.get("APPDATA") or Path.home()) / ("evenining213-local" if IS_WIN else ".evenining213-local")
SESSIONS_DIR = DATA_DIR / "sessions"
ARCH_DIR = DATA_DIR / "architectures"
SWARM_DIR = DATA_DIR / "swarm"
MAX_TOOL_OUTPUT = 12000
MAX_STEPS = 40
MAX_HANG_RETRIES = 2
STOP_RELEASE_S = 4.0
THOUGHT_KEEP = 6000

DEFAULT_SETTINGS = {
    "model": "ollama:huihui_ai/qwen3-abliterated:30b-a3b",
    "worker_model": "ollama:huihui_ai/qwen3-abliterated:30b-a3b",
    "vision_model": "",
    "mode": "solo",  # solo | orchestrate | custom
    "architecture": "",
    "permissions": "ask",  # ask | auto_read | auto_all
    "think": True,
    "workspace": str(Path.home() / "evening213-workspace"),
    "num_ctx": 16384,
    "max_workers": 3,
    "snow": False,
    "share_thinking": True,   # orchestrators receive workers' chain of thought with each report
    "auto_nudge": True,       # watchdog nudges stuck agents on its own
    "auto_fix": True,         # hung model streams are aborted and the step is restarted
    "hang_timeout_s": 90,     # silence between tokens before a stream counts as hung
    "auto_update": True,      # download new GitHub releases in the background, install on close
    "auth_modes": {"anthropic": "auto", "gemini": "auto", "openai": "auto"},
}

READ_ONLY_TOOLS = {"read_file", "list_dir", "board_read", "board_post", "system_info", "model_info"}
NO_APPROVAL_TOOLS = {"delegate", "board_post", "board_read", "ask_user"}

TOOLS = [
    {"name": "run_command",
     "description": "Run a shell command (Windows PowerShell on Windows) in the workspace folder. Returns exit code and output.",
     "parameters": {"type": "object", "properties": {
         "command": {"type": "string", "description": "The command to run."},
         "timeout": {"type": "integer", "description": "Seconds before it is killed (default 120, max 1800)."}},
         "required": ["command"]}},
    {"name": "read_file", "description": "Read a text file. Paths are relative to the workspace unless absolute.",
     "parameters": {"type": "object", "properties": {
         "path": {"type": "string"},
         "offset": {"type": "integer", "description": "First line, 1-based (optional)."},
         "limit": {"type": "integer", "description": "Number of lines (optional)."}}, "required": ["path"]}},
    {"name": "write_file", "description": "Create or overwrite a text file. Creates missing folders.",
     "parameters": {"type": "object", "properties": {"path": {"type": "string"}, "content": {"type": "string"}},
                    "required": ["path", "content"]}},
    {"name": "edit_file", "description": "Replace one exact, unique occurrence of old_text with new_text in a file.",
     "parameters": {"type": "object", "properties": {"path": {"type": "string"}, "old_text": {"type": "string"},
                                                     "new_text": {"type": "string"}},
                    "required": ["path", "old_text", "new_text"]}},
    {"name": "list_dir", "description": "List files and folders in a directory (default: the workspace).",
     "parameters": {"type": "object", "properties": {"path": {"type": "string"}}}},
]

# Lead-only tools: install, tune and wire up local models when the user asks for it in chat.
MODEL_TOOLS = [
    {"name": "ask_user",
     "description": "Ask the user a question and wait for the answer. Offer 2-5 short options; the user can also type "
                    "their own answer. Use it before installing or reconfiguring models (quality vs speed, context size, "
                    "GPU offloading, whether to split work across worker agents).",
     "parameters": {"type": "object", "properties": {
         "question": {"type": "string"},
         "options": {"type": "array", "items": {"type": "string"}, "description": "Short answer choices."}},
         "required": ["question"]}},
    {"name": "system_info",
     "description": "Hardware and Ollama inventory of this PC: CPU threads, RAM, GPUs and VRAM, free disk, Ollama "
                    "version, installed and currently loaded models. Call this before recommending a model.",
     "parameters": {"type": "object", "properties": {}}},
    {"name": "model_info",
     "description": "Details of an installed Ollama model: parameter count, quantization, max context, layer count "
                    "(needed to plan num_gpu offloading), capabilities.",
     "parameters": {"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"]}},
    {"name": "model_pull",
     "description": "Download a model with Ollama, e.g. 'qwen3:8b' or a specific quantization tag like "
                    "'qwen3:30b-a3b-q4_K_M'. Shows progress. Pick a size that fits the user's VRAM/RAM.",
     "parameters": {"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"]}},
    {"name": "model_optimize",
     "description": "Create an optimized variant of an installed model with fixed runtime settings. num_gpu = layers "
                    "offloaded to the GPU (0 = CPU only, 999 = all; pick from model_info layers and free VRAM), "
                    "num_ctx = context tokens, num_thread = CPU threads, num_batch = prompt batch size.",
     "parameters": {"type": "object", "properties": {
         "base": {"type": "string", "description": "Installed model to start from."},
         "name": {"type": "string", "description": "Name for the new variant, e.g. 'qwen3-8b-e213-fast'."},
         "num_ctx": {"type": "integer"}, "num_gpu": {"type": "integer"}, "num_thread": {"type": "integer"},
         "num_batch": {"type": "integer"}, "temperature": {"type": "number"}, "top_p": {"type": "number"},
         "repeat_penalty": {"type": "number"},
         "system": {"type": "string", "description": "Optional default system prompt for the variant."}},
         "required": ["base", "name"]}},
    {"name": "configure_app",
     "description": "Apply a model setup in evening213 local. Set the main model, the worker model and team mode "
                    "('solo' or 'orchestrate' with max_workers), the local context size, or create and activate a custom "
                    "agent tree (architecture) to split work across worker models. Model refs look like "
                    "'ollama:qwen3:8b' or 'anthropic:claude-opus-5-5'. Claude/ChatGPT/Gemini may lead each other and "
                    "local models; a local model may only lead local models.",
     "parameters": {"type": "object", "properties": {
         "model": {"type": "string"}, "worker_model": {"type": "string"},
         "mode": {"type": "string", "enum": ["solo", "orchestrate", "custom"]},
         "max_workers": {"type": "integer"}, "num_ctx": {"type": "integer"},
         "architecture": {"type": "object", "description": "Optional agent tree to create and activate.", "properties": {
             "name": {"type": "string"},
             "nodes": {"type": "array", "items": {"type": "object", "properties": {
                 "id": {"type": "string"}, "label": {"type": "string"}, "model": {"type": "string"}}}},
             "edges": {"type": "array", "items": {"type": "object", "properties": {
                 "from": {"type": "string"}, "to": {"type": "string"}}}}}}}}},
]

DELEGATE_TOOL = {
    "name": "delegate",
    "description": "Hand subtasks to local AI agents running on the user's PC. They work at the same time; each sees "
                   "ONLY the instructions you write, so make each task complete and self-contained. Returns every "
                   "agent's final report. Reuse an agent's name to give it a follow-up task with its memory intact.",
    "parameters": {"type": "object", "properties": {"tasks": {"type": "array", "items": {
        "type": "object", "properties": {
            "name": {"type": "string", "description": "Short agent name, e.g. 'builder' or 'tester'."},
            "task": {"type": "string", "description": "Complete instructions, including file paths and what to report."}},
        "required": ["name", "task"]}}}, "required": ["tasks"]},
}

SWARM_TOOLS = [
    {"name": "board_post",
     "description": "Post a short coordination update, finding, or [blocked]/[done] note to the shared Swarm Board. Use @name to tag a peer or lead.",
     "parameters": {"type": "object", "properties": {
         "text": {"type": "string", "description": "Short update or @mention message."},
         "channel": {"type": "string", "description": "Optional channel name (default 'main')."}},
         "required": ["text"]}},
    {"name": "board_read",
     "description": "Read recent messages from the shared Swarm Board to see peer progress and coordinator notes.",
     "parameters": {"type": "object", "properties": {
         "since": {"type": "integer", "description": "Only return messages after this sequence number (default 0)."},
         "channel": {"type": "string", "description": "Optional channel filter."}}}},
]

# Cloud orchestrators in Team/Custom mode can delegate, coordinate on the board, and read/write files,
# while shell execution (run_command) stays strictly on local Ollama models. Cloud models can also be
# workers, but only under another cloud lead; a local model never orchestrates a cloud model.
CLOUD_ORCH_TOOLS = [t for t in TOOLS if t["name"] != "run_command"]


def build_delegate_tool(child_nodes=None):
    if not child_nodes:
        return DELEGATE_TOOL
    lines = []
    allowed = []
    for n in child_nodes:
        kind = "sub-lead" if n.get("_has_children") else "local worker"
        lines.append(f"- {n['label']} ({kind}, model: {n['model']})")
        allowed.append(n["label"])
    desc = (
        "Delegate subtasks to your direct child agents in the active architecture. They run in parallel; "
        "each sees ONLY the instructions you write, so make every task self-contained. "
        "Reuse an agent's exact name to follow up with its memory intact.\n"
        "Your direct agents (tasks[].name MUST match one of these):\n" + "\n".join(lines)
    )
    return {
        "name": "delegate",
        "description": desc,
        "parameters": {"type": "object", "properties": {"tasks": {"type": "array", "items": {
            "type": "object", "properties": {
                "name": {"type": "string", "enum": allowed, "description": "Exact label of one of your direct agents."},
                "task": {"type": "string", "description": "Complete self-contained instructions and what to report."}},
            "required": ["name", "task"]}}}, "required": ["tasks"]},
    }


_ANNOUNCE = re.compile(r"\b(I will|I'll|let me(?! know)|next,? I|now I|I am going to|I'm going to|ich werde|als nächstes|jetzt werde)\b", re.I)


def announces_action(text):
    """True when a reply ends by announcing a step instead of reporting a result (local models do this)."""
    sentences = [s for s in re.split(r"(?<=[.!?:])\s+", text.strip()) if s]
    return bool(sentences) and bool(_ANNOUNCE.search(sentences[-1]))


def kill_tree(pid):
    if IS_WIN:
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True)
    else:
        try:
            os.killpg(pid, 9)
        except Exception:
            pass


def read_json(path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        return default


def write_json(path, data):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    tmp = Path(str(path) + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


NOT_RECORDED = {"busy", "settings", "accounts", "sessions", "architectures", "swarm_update", "model_load",
                "nudge_fx", "live", "models_changed", "update"}
APP_WIDE_EVENTS = {"settings", "accounts", "sessions", "architectures", "model_load", "models_changed", "update"}
_tls = threading.local()


class Bus:
    """Append-only event log the browser follows over Server-Sent Events."""

    def __init__(self):
        self.events, self.cond, self.reset_index = [], threading.Condition(), 0
        self.recorder = None

    def emit(self, type_, **data):
        with self.cond:
            ev = {"id": len(self.events), "type": type_, **data}
            self.events.append(ev)
            if type_ == "reset":
                self.reset_index = ev["id"]
            elif self.recorder is not None and type_ not in NOT_RECORDED:
                self.recorder.append({k: v for k, v in ev.items() if k != "id"})
            self.cond.notify_all()

    def since(self, idx, timeout=15.0):
        with self.cond:
            if len(self.events) <= idx:
                self.cond.wait(timeout)
            return self.events[idx:]


class CtxBus:
    """The bus of one chat. While the chat is on screen it writes to the live bus; while it runs in the
    background its events are only recorded into the session (and replayed when the user opens it)."""

    def __init__(self, main):
        self.main = main
        self.lock = threading.RLock()
        self.attached = False
        self.events_ref = None

    def emit(self, type_, **data):
        with self.lock:
            if self.attached or type_ in APP_WIDE_EVENTS:
                return self.main.emit(type_, **data)
            if self.events_ref is not None and type_ not in NOT_RECORDED:
                self.events_ref.append({"type": type_, **data})

    def attach(self, session):
        with self.lock:
            m = self.main
            m.recorder = None
            m.emit("reset", session={"id": session.id, "title": session.title})
            i = 0
            while i < len(session.events):
                ev = session.events[i]
                m.emit(ev["type"], **{k: v for k, v in ev.items() if k != "type"})
                i += 1
            m.recorder = session.events
            self.events_ref = session.events
            self.attached = True

    def detach(self):
        with self.lock:
            self.attached = False

    def __getattr__(self, name):
        return getattr(self.main, name)


class RunCtx:
    """Everything that belongs to one chat's run, so several chats can run at the same time."""

    def __init__(self, main_bus):
        self.bus = CtxBus(main_bus)
        self.session = None
        self.swarm = None
        self.cancel = threading.Event()
        self.thread = None
        self.run_gen = 0
        self.pending = {}
        self.aborts = {}
        self.procs = set()
        self.allow_session = set()
        self._live = {}
        self._thoughts = {}
        self._active_arch = None
        self.deleted = False

    def running(self):
        return self.thread is not None and self.thread.is_alive()


CTX_FIELDS = ("bus", "session", "swarm", "cancel", "thread", "run_gen", "pending", "aborts", "procs",
              "allow_session", "_live", "_thoughts", "_active_arch")


class Agent:
    def __init__(self, id, name, role, model, messages=None, status="idle", task="", parent="", node_id=""):
        self.id, self.name, self.role, self.model = id, name, role, model
        self.messages = messages or []
        self.status, self.task = status, task
        self.parent = parent or ""
        self.node_id = node_id or ""

    def to_dict(self):
        return {"id": self.id, "name": self.name, "role": self.role, "model": self.model,
                "messages": self.messages, "status": self.status, "task": self.task,
                "parent": self.parent, "node_id": self.node_id}

    def public(self):
        return {"id": self.id, "name": self.name, "role": self.role, "model": self.model,
                "status": self.status, "task": self.task, "parent": self.parent, "node_id": self.node_id}


class Session:
    def __init__(self, id=None, title="New task", created=None, agents=None, events=None):
        self.id = id or datetime.now().strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:4]
        self.title, self.created = title, created or time.time()
        self.agents = agents or {}
        self.events = events or []

    def compact_events(self):
        """Merge token streams so saved sessions stay small."""
        out = []
        for ev in self.events:
            if out and ev["type"] in ("token", "thinking", "tool_output") and out[-1]["type"] == ev["type"] \
                    and out[-1].get("agent") == ev.get("agent") and out[-1].get("tid") == ev.get("tid"):
                out[-1] = {**out[-1], "text": out[-1]["text"] + ev["text"]}
            else:
                out.append(dict(ev))
        return out

    def to_dict(self):
        return {"id": self.id, "title": self.title, "created": self.created, "updated": time.time(),
                "agents": [a.to_dict() for a in self.agents.values()], "events": self.compact_events()}

    @classmethod
    def from_dict(cls, d):
        agents = {a["id"]: Agent(**{**a, "status": "idle" if a.get("status") in ("working", "waiting") else a.get("status", "idle")})
                  for a in d.get("agents", [])}
        return cls(d["id"], d.get("title", "Task"), d.get("created"), agents, d.get("events", []))


class App:
    def __init__(self, autoload=True):
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        saved_settings = read_json(DATA_DIR / "settings.json", {})
        self.settings = {**DEFAULT_SETTINGS, **saved_settings}
        self.settings["auth_modes"] = {
            **DEFAULT_SETTINGS["auth_modes"],
            **(saved_settings.get("auth_modes") if isinstance(saved_settings.get("auth_modes"), dict) else {}),
        }
        for k in ("model", "worker_model", "vision_model"):
            if isinstance(self.settings.get(k), str):
                self.settings[k] = migrate_model_ref(self.settings[k])
        self.keys = read_json(DATA_DIR / "keys.json", {})
        self._main_bus = Bus()
        self._fg = RunCtx(self._main_bus)   # the chat on screen
        self._bg = {}                        # session id -> RunCtx of chats still running in the background
        self.ollama = Ollama()
        self.subscriptions = SubscriptionBridge(
            data_dir=DATA_DIR,
            on_change=lambda: self.bus.emit("accounts", accounts=self.accounts()),
        )
        self.providers = {
            "ollama": self.ollama,
            "anthropic": HybridProvider(
                "anthropic",
                Claude(lambda: self._api_key("anthropic")),
                SubscriptionClient("anthropic", self.subscriptions),
                lambda: self._auth_mode("anthropic"),
                self.subscriptions,
                lambda: bool(self._api_key("anthropic")),
            ),
            "gemini": HybridProvider(
                "gemini",
                Gemini(lambda: self._api_key("gemini")),
                SubscriptionClient("gemini", self.subscriptions),
                lambda: self._auth_mode("gemini"),
                self.subscriptions,
                lambda: bool(self._api_key("gemini")),
            ),
            "openai": HybridProvider(
                "openai",
                ChatGPT(lambda: self._api_key("openai")),
                SubscriptionClient("openai", self.subscriptions),
                lambda: self._auth_mode("openai"),
                self.subscriptions,
                lambda: bool(self._api_key("openai")),
            ),
            "e213": E213Cloud(lambda: self._api_key("e213"), cloud_url),
        }
        self.arch_store = ArchitectureStore(ARCH_DIR)
        self.updater = Updater(DATA_DIR, on_change=lambda st: self.bus.emit("update", update=st),
                               enabled_getter=lambda: bool(self.settings.get("auto_update", True)))
        self.lock = threading.RLock()
        self.cancel = threading.Event()
        self.aborts, self.procs, self.pending = {}, set(), {}
        self.allow_session = set()
        self.thread = None
        self.run_gen = 0
        self._live = {}       # agent_id -> live stream record (hang detection, manual nudge)
        self._thoughts = {}   # agent_id -> recent chain of thought (for orchestrators)
        self.session = None
        self.swarm = None
        self._active_arch = None
        self._load_lock = threading.RLock()
        self._load_gen = 0
        self._load_cancel = None
        self._load_abort = None
        self._load_thread = None
        init_ref = self.settings.get("model", "")
        init_local = split_model(init_ref)[0] == "ollama"
        self.model_load = {
            "model": init_ref,
            "state": "unloaded" if init_local else "ready",
            "local": init_local,
            "error": "",
            "started_at": 0.0,
            "loaded_at": 0.0 if init_local else time.time(),
            "num_ctx": int(self.settings.get("num_ctx", 16384)) if init_local else 0,
        }
        self.new_session()
        if autoload and not os.environ.get("E213_NO_AUTOLOAD"):
            self.ensure_local_model_loaded()

    # ------------------------------------------------------------------ updates
    def start_updater(self):
        self.updater.start()

    def update_status(self):
        return {**self.updater.snapshot(), "version": version.VERSION}

    def check_update(self):
        try:
            self.updater.check_and_download()
        except Exception as e:
            self.updater._set(state="error", error=str(e)[:200])
        return self.update_status()

    def apply_update(self, restart=True):
        if not self.updater.apply(restart=restart):
            raise RuntimeError("No downloaded update is ready to install.")
        self.stop()
        self.save_session()
        return True

    # ------------------------------------------------------------------ settings & accounts
    def save_settings(self, upd):
        old_model = self.settings.get("model", "")
        old_ctx = int(self.settings.get("num_ctx", 16384))
        for k, v in upd.items():
            if k == "auth_modes" and isinstance(v, dict):
                modes = dict(self.settings.get("auth_modes") or DEFAULT_SETTINGS["auth_modes"])
                for p, m in v.items():
                    if p in ("anthropic", "gemini", "openai") and m in ("auto", "subscription", "api_key"):
                        modes[p] = m
                self.settings["auth_modes"] = modes
            elif k in DEFAULT_SETTINGS:
                self.settings[k] = v
        if self.settings["permissions"] not in ("ask", "auto_read", "auto_all"):
            self.settings["permissions"] = "ask"
        if self.settings["mode"] not in ("solo", "orchestrate", "custom"):
            self.settings["mode"] = "solo"
        write_json(DATA_DIR / "settings.json", self.settings)
        self.bus.emit("settings", settings=self.settings)

        new_model = self.settings.get("model", "")
        new_ctx = int(self.settings.get("num_ctx", 16384))
        if new_model != old_model:
            self.ensure_local_model_loaded(new_model, force=False)
        elif new_ctx != old_ctx and split_model(new_model)[0] == "ollama":
            self.ensure_local_model_loaded(new_model, force=True)

    # ------------------------------------------------------------------ local model loading lock
    def _cancel_preload(self):
        with self._load_lock:
            self._load_gen += 1
            ev = self._load_cancel
            abort_fn = self._load_abort
            self._load_cancel = None
            self._load_abort = None
        if ev is not None:
            ev.set()
        if abort_fn is not None:
            try:
                abort_fn()
            except Exception:
                pass

    def _emit_model_load(self, **fields):
        with self._load_lock:
            self.model_load.update(fields)
            snap = dict(self.model_load)
        self.bus.emit("model_load", **snap)
        return snap

    def model_load_status(self, check_ps=False):
        ref = str(self.settings.get("model") or "")
        prov, name = split_model(ref)
        is_local = prov == "ollama" and bool(name)
        if not is_local:
            return {
                "model": ref,
                "state": "ready",
                "local": False,
                "ready": True,
                "error": "",
                "started_at": 0.0,
                "loaded_at": self.model_load.get("loaded_at", 0.0),
                "num_ctx": 0,
            }
        if check_ps:
            with self._load_lock:
                cur_state = self.model_load.get("state")
                cur_model = self.model_load.get("model")
            if cur_state != "loading" and cur_model == ref:
                loaded = self.ollama.is_loaded(name)
                if loaded and cur_state != "ready":
                    self._emit_model_load(state="ready", error="", loaded_at=time.time())
                elif not loaded and cur_state == "ready":
                    self._emit_model_load(state="unloaded", error="", loaded_at=0.0)
        with self._load_lock:
            snap = dict(self.model_load)
        snap["ready"] = (not snap.get("local")) or (snap.get("state") == "ready" and snap.get("model") == ref)
        return snap

    def ensure_local_model_loaded(self, model_ref=None, force=False):
        ref = str(model_ref if model_ref is not None else self.settings.get("model", "")).strip()
        prov, name = split_model(ref)
        num_ctx = int(self.settings.get("num_ctx", 16384))
        if prov != "ollama" or not name:
            self._cancel_preload()
            self._emit_model_load(
                model=ref, state="ready", local=False, error="",
                started_at=0.0, loaded_at=time.time(), num_ctx=0,
            )
            return self.model_load_status()

        with self._load_lock:
            if (
                not force
                and self.model_load.get("model") == ref
                and self.model_load.get("num_ctx") == num_ctx
                and self.model_load.get("state") == "loading"
            ):
                return self.model_load_status()
            self._cancel_preload()
            gen = self._load_gen
            cancel_ev = threading.Event()
            self._load_cancel = cancel_ev
            now = time.time()
            self.model_load = {
                "model": ref,
                "state": "loading",
                "local": True,
                "error": "",
                "started_at": now,
                "loaded_at": 0.0,
                "num_ctx": num_ctx,
            }
            snap = dict(self.model_load)
        self.bus.emit("model_load", **snap)

        def set_abort(fn):
            with self._load_lock:
                if gen == self._load_gen:
                    self._load_abort = fn

        def worker():
            try:
                if cancel_ev.is_set():
                    return
                if not force and self.ollama.is_loaded(name):
                    with self._load_lock:
                        if gen != self._load_gen or cancel_ev.is_set():
                            return
                        self.model_load.update(state="ready", error="", loaded_at=time.time())
                        ready_snap = dict(self.model_load)
                    self.bus.emit("model_load", **ready_snap)
                    return

                self.ollama.preload(name, num_ctx=num_ctx, cancel=cancel_ev, on_abort=set_abort)
                with self._load_lock:
                    if gen != self._load_gen or cancel_ev.is_set():
                        return
                    self.model_load.update(state="ready", error="", loaded_at=time.time())
                    ready_snap = dict(self.model_load)
                self.bus.emit("model_load", **ready_snap)
            except Cancelled:
                return
            except Exception as e:
                with self._load_lock:
                    if gen != self._load_gen or cancel_ev.is_set():
                        return
                    self.model_load.update(state="error", error=str(e), loaded_at=0.0)
                    err_snap = dict(self.model_load)
                self.bus.emit("model_load", **err_snap)
            finally:
                with self._load_lock:
                    if gen == self._load_gen:
                        self._load_abort = None

        th = threading.Thread(target=worker, daemon=True)
        with self._load_lock:
            self._load_thread = th
        th.start()
        return self.model_load_status()

    # ------------------------------------------------------------------ architectures & swarm
    def list_architectures(self):
        return self.arch_store.list()

    def validate_architecture(self, arch, check_models=True):
        mods = self.models() if check_models else None
        return validate_architecture(arch, available_models=mods, accounts=self.accounts())

    def save_architecture(self, arch):
        val = self.validate_architecture(arch, check_models=True)
        if not val["valid"]:
            raise ValueError(val["errors"][0] if val["errors"] else "Architecture is invalid.")
        saved = self.arch_store.save(arch)
        self.bus.emit("architectures", architectures=self.list_architectures())
        return saved

    def delete_architecture(self, aid):
        ok = self.arch_store.delete(aid)
        if self.settings.get("architecture") == aid:
            self.save_settings({"architecture": ""})
        self.bus.emit("architectures", architectures=self.list_architectures())
        return ok

    def swarm_snapshot(self):
        return self.swarm.snapshot() if self.swarm else {"now": time.time(), "summary": {}, "members": [], "messages": [], "leases": [], "incidents": [], "detectors": [], "wait_graph": [], "cycles": []}

    def nudge_agent(self, agent_id, text=""):
        if not self.swarm:
            raise ValueError("No active session.")
        agent = self.session.agents.get(agent_id)
        if not agent:
            raise ValueError(f"Unknown agent '{agent_id}'.")
        prompt = str(text or "").strip() or f"@{agent.name} status check: report your progress or next concrete step."
        self._emit_fx("whip", agent, "Manual nudge", manual=True)
        if self.busy:
            rec = self.swarm.queue_nudge(agent.id, prompt, actor="user")
            live = self._live.get(agent.id)
            if live and time.time() - live["last"] >= 8.0:
                self._mark_hung(live, "manual nudge while the stream was silent")
                return {"mode": "restarted", "message": rec}
            return {"mode": "queued_live", "message": rec}
        # App is idle: genuinely wake and execute this real agent with its existing memory & tools
        rec = self.swarm.post("user", prompt, agent_name="You", meta={"kind": "nudge", "target": agent.id})
        self._start_agent_followup(agent, prompt)
        return {"mode": "woken", "message": rec}

    def post_board(self, text, channel="main"):
        if not self.swarm:
            raise ValueError("No active session.")
        body = str(text or "").strip()
        if not body:
            raise ValueError("Message text is required.")
        rec = self.swarm.post("user", body, channel=channel, agent_name="You")
        woken = None
        if not self.busy and rec.get("mentions"):
            target = self.session.agents.get(rec["mentions"][0])
            if target:
                self._start_agent_followup(target, f"[Swarm Board #{rec['seq']} in #{rec['channel']}]: {body}")
                woken = target.id
        return {"message": rec, "woken": woken}

    def _start_agent_followup(self, agent, prompt):
        with self.lock:
            if self.busy:
                self.swarm.queue_nudge(agent.id, prompt, actor="user")
                return False
            self._new_run()
            self.thread = self._spawn(self._run_followup, agent, prompt)
            self.thread.start()
            return True

    def _run_followup(self, agent, prompt):
        self.bus.emit("busy", busy=True)
        wd_stop = threading.Event()
        wd_thread = None
        child_nodes = []
        self._active_arch = None
        try:
            mode = self.settings["mode"]
            if mode == "custom":
                arch = self.arch_store.get(self.settings.get("architecture"))
                if arch:
                    val = self.validate_architecture(arch, check_models=True)
                    if val["valid"] and agent.node_id in val["nodes_by_id"]:
                        self._active_arch = {"arch": arch, "val": val}
                        child_nodes = self._child_nodes_for(agent.node_id)
            if child_nodes:
                tools = self._tools_for_node(agent.model, child_nodes)
                orchestrate = True
            elif agent.id == "main" and mode == "orchestrate":
                base = CLOUD_ORCH_TOOLS if is_cloud_model(agent.model) else TOOLS
                tools = base + SWARM_TOOLS + [DELEGATE_TOOL]
                orchestrate = True
            else:
                base = CLOUD_ORCH_TOOLS if (agent.id != "main" and is_cloud_model(agent.model)) else TOOLS
                tools = base + (SWARM_TOOLS if mode in ("orchestrate", "custom") else [])
                orchestrate = False

            if agent.id == "main":
                tools = tools + MODEL_TOOLS
            if self.swarm:
                self.swarm.register_agent(agent.id, agent.name, agent.role, agent.model, agent.parent, agent.node_id, "working")
                wd_thread = self._spawn(self._watchdog_loop, wd_stop)
                wd_thread.start()

            self.bus.emit("user", agent=agent.id, text=prompt, images=[], from_agent="Swarm Board")
            agent.messages.append({"role": "user", "content": prompt})
            out = self._agent_loop(agent, tools, orchestrate, child_nodes=child_nodes)
            if self.swarm and out:
                self.swarm.post(agent.id, out[:300], agent_name=agent.name, meta={"kind": "done"})
        except Cancelled:
            self._set_status(agent, "stopped")
        except Exception as e:
            self._set_status(agent, "error")
            if self.swarm:
                self.swarm.record_failure(agent.id, str(e))
            self.bus.emit("error", agent=agent.id, text=str(e))
        finally:
            wd_stop.set()
            if wd_thread is not None:
                wd_thread.join(0.5)
            if self._owns_run():
                self._active_arch = None
                for a in self.session.agents.values():
                    if a.status in ("working", "waiting"):
                        self._set_status(a, "stopped")
                if self.swarm:
                    self.swarm.scan()
                self.save_session()
                self.bus.emit("busy", busy=False)
                self._run_done()

    def _api_key(self, provider):
        if self.keys.get(provider):
            return self.keys[provider]
        env_map = {
            "anthropic": ("ANTHROPIC_API_KEY",),
            "gemini": ("GEMINI_API_KEY", "GOOGLE_API_KEY"),
            "openai": ("OPENAI_API_KEY",),
            "e213": ("E213_CLOUD_KEY",),
        }
        for env in env_map.get(provider, ()):
            val = os.environ.get(env)
            if val:
                return val
        return ""

    def _auth_mode(self, provider):
        modes = self.settings.get("auth_modes") or {}
        mode = modes.get(provider, "auto")
        return mode if mode in ("auto", "subscription", "api_key") else "auto"

    def set_auth_mode(self, provider, mode):
        if provider not in ("anthropic", "gemini", "openai"):
            raise ValueError("unknown provider")
        if mode not in ("auto", "subscription", "api_key"):
            raise ValueError("invalid auth mode")
        modes = dict(self.settings.get("auth_modes") or DEFAULT_SETTINGS["auth_modes"])
        modes[provider] = mode
        self.save_settings({"auth_modes": modes})
        self.bus.emit("accounts", accounts=self.accounts())
        return self.accounts()

    def refresh_accounts(self):
        self.subscriptions.invalidate_cache()
        accs = self.accounts(force_sub=True)
        self.bus.emit("accounts", accounts=accs)
        return accs

    def launch_subscription_login(self, provider):
        return self.subscriptions.launch_login(provider)

    def install_subscription_cli(self, provider):
        return self.subscriptions.install_cli(provider)

    def accounts(self, force_sub=False):
        out = {}
        for prov in ("anthropic", "gemini", "openai"):
            key = self._api_key(prov)
            hint = (key[:7] + "…" + key[-4:]) if len(key) > 12 else ""
            key_src = "saved" if self.keys.get(prov) else ("environment" if key else "")
            sub = self.subscriptions.status(prov, force=force_sub)
            mode = self._auth_mode(prov)
            sub_ok = bool(sub.get("logged_in"))
            key_ok = bool(key)
            if mode == "subscription":
                active_source = "subscription" if sub_ok else ""
            elif mode == "api_key":
                active_source = "api_key" if key_ok else ""
            else:
                active_source = "subscription" if sub_ok else ("api_key" if key_ok else "")
            effective_mode = mode if mode in ("subscription", "api_key") else ("subscription" if sub_ok or not key_ok else "api_key")
            out[prov] = {
                "connected": bool(active_source),
                "mode": effective_mode,
                "pref_mode": mode,
                "active_source": active_source,
                "hint": hint,
                "source": active_source or key_src,
                "api_key": {"connected": key_ok, "hint": hint, "source": key_src},
                "subscription": sub,
            }
        if cloud_url():
            key = self._api_key("e213")
            out["e213"] = {
                "connected": bool(key), "mode": "api_key", "pref_mode": "api_key",
                "active_source": "api_key" if key else "", "cloud": True,
                "name": version.CLOUD_NAME, "signup": version.CLOUD_SIGNUP_URL,
                "hint": (key[:7] + "…" + key[-4:]) if len(key) > 12 else "",
                "source": "saved" if self.keys.get("e213") else ("environment" if key else ""),
                "api_key": {"connected": bool(key), "hint": (key[:7] + "…" + key[-4:]) if len(key) > 12 else "",
                            "source": "saved" if self.keys.get("e213") else ("environment" if key else "")},
                "subscription": {},
            }
        return out

    def set_key(self, provider, key):
        if provider not in ("anthropic", "gemini", "openai") and not (provider == "e213" and cloud_url()):
            raise ValueError("unknown provider")
        key = key.strip()
        old = self.keys.get(provider)
        self.keys[provider] = key
        try:
            prov_obj = self.providers[provider]
            api_prov = getattr(prov_obj, "api", prov_obj)
            models = api_prov.models()  # validates the key directly
        except Exception as e:
            if old:
                self.keys[provider] = old
            else:
                self.keys.pop(provider, None)
            text = str(e)
            if "401" in text or "403" in text or "authentication" in text.lower() or "invalid" in text.lower():
                who = {"anthropic": "Anthropic", "gemini": "Google AI Studio", "openai": "OpenAI"}.get(provider, version.CLOUD_NAME)
                prefix = {"anthropic": "sk-ant-", "gemini": "AIza", "openai": "sk-"}.get(provider)
                text = (f"{who} rejected this key. Copy it again from the website (it starts with {prefix}) and paste it here."
                        if prefix else f"{who} rejected this key. Copy it again from your account page and paste it here.")
            raise ProviderError(text)
        write_json(DATA_DIR / "keys.json", self.keys)
        modes = dict(self.settings.get("auth_modes") or DEFAULT_SETTINGS["auth_modes"])
        modes[provider] = "api_key"
        self.settings["auth_modes"] = modes
        write_json(DATA_DIR / "settings.json", self.settings)
        self.bus.emit("settings", settings=self.settings)
        self.bus.emit("accounts", accounts=self.accounts())
        return len(models)

    def remove_key(self, provider):
        self.keys.pop(provider, None)
        write_json(DATA_DIR / "keys.json", self.keys)
        modes = dict(self.settings.get("auth_modes") or DEFAULT_SETTINGS["auth_modes"])
        if modes.get(provider) == "api_key":
            modes[provider] = "auto"
            self.settings["auth_modes"] = modes
            write_json(DATA_DIR / "settings.json", self.settings)
            self.bus.emit("settings", settings=self.settings)
        self.bus.emit("accounts", accounts=self.accounts())

    def models(self):
        out = {}
        accs = self.accounts()
        for prov in ("ollama", "anthropic", "gemini", "openai") + (("e213",) if cloud_url() else ()):
            if prov != "ollama" and not accs.get(prov, {}).get("connected"):
                out[prov] = {"models": [], "connected": False, "source": ""}
                continue
            try:
                entry = {"models": self.providers[prov].models(), "connected": True}
                if prov == "ollama":
                    entry["loaded"] = self.ollama.running_models()
                else:
                    entry["source"] = accs.get(prov, {}).get("active_source", "")
                out[prov] = entry
            except Exception as e:
                out[prov] = {"models": [], "connected": False, "error": str(e)}
        return out

    # ------------------------------------------------------------------ sessions
    def list_sessions(self):
        items = []
        for p in sorted(SESSIONS_DIR.glob("*.json"), key=lambda x: x.stat().st_mtime, reverse=True)[:60]:
            d = read_json(p, None)
            if d:
                items.append({"id": d["id"], "title": d.get("title", "Task"), "updated": d.get("updated", 0)})
        running = set(self.running_sessions())
        waiting = {sid for sid, c in list(self._bg.items()) if c.pending}
        for it in items:
            it["running"] = it["id"] in running
            it["waiting"] = it["id"] in waiting
        return items

    def save_session(self):
        if self._ctx().deleted:
            return
        s = self.session
        if s and any(a.messages for a in s.agents.values()):
            write_json(SESSIONS_DIR / f"{s.id}.json", s.to_dict())
            self._emit_sessions()

    def _activate(self, session, ctx=None):
        """Put a chat on screen. A chat that is still running moves to the background and keeps going."""
        with self.lock:
            ctx = ctx or RunCtx(self._main_bus)
            old = self._fg
            if old is not ctx:
                old.bus.detach()
                if old.session and old.running():
                    self._bg[old.session.id] = old
                self._fg = ctx
            if ctx.session is not session or ctx.swarm is None:
                ctx.session = session
                ctx.swarm = SwarmRuntime(SWARM_DIR, session.id, bus=ctx.bus)
                for a in session.agents.values():
                    ctx.swarm.register_agent(a.id, a.name, a.role, a.model, a.parent, a.node_id, a.status)
            ctx.bus.attach(session)
        self.bus.emit("agents", agents=[a.public() for a in session.agents.values()])
        self.bus.emit("swarm_update", kind="reset", summary=self.swarm.summary())
        self.bus.emit("busy", busy=self.busy)
        self._emit_sessions()

    def new_session(self):
        if self.session:
            self.save_session()
        s = Session()
        s.agents["main"] = Agent("main", "Main", "main", self.settings["model"])
        s.events = []
        self._activate(s)

    def open_session(self, sid):
        if self.session and self.session.id == sid:
            return
        bg = self._bg.pop(sid, None)
        self.save_session()
        if bg is not None:
            self._activate(bg.session, bg)
            return
        d = read_json(SESSIONS_DIR / f"{sid}.json", None)
        if not d:
            raise ValueError("session not found")
        self._activate(Session.from_dict(d))

    def delete_session(self, sid):
        bg = self._bg.pop(sid, None)
        if bg is not None:
            bg.deleted = True
            self._cancel_ctx(bg)
        p = SESSIONS_DIR / f"{sid}.json"
        if p.exists():
            p.unlink()
        if self.session and self.session.id == sid:
            self._fg.deleted = True
            if self.busy:
                self._cancel_ctx(self._fg)
            self.session.agents = {}
            self.new_session()
        self._emit_sessions()

    # ------------------------------------------------------------------ run control
    @property
    def busy(self):
        return self.thread is not None and self.thread.is_alive()

    def _active_send_model(self):
        if self.settings.get("mode") == "custom":
            arch = self.arch_store.get(self.settings.get("architecture"))
            if arch:
                val = validate_architecture(arch)
                root_id = val.get("root_id")
                if root_id and root_id in val.get("nodes_by_id", {}):
                    return val["nodes_by_id"][root_id].get("model") or self.settings.get("model", "")
        return self.settings.get("model", "")

    def send_check(self):
        if self.busy:
            return False, "busy", "A task is already running."
        active_ref = self._active_send_model()
        prov, _ = split_model(active_ref)
        if prov == "ollama":
            with self._load_lock:
                st = self.model_load.get("state")
                loaded_ref = self.model_load.get("model")
                err = self.model_load.get("error", "")
            if active_ref == self.settings.get("model", "") or active_ref == loaded_ref:
                if st == "loading":
                    return False, "model_loading", "Local model is still loading into memory."
                if st == "unloaded":
                    return False, "model_unloaded", "Local model is unloaded. Click Load model first."
                if st == "error":
                    return False, "model_error", err or "Local model failed to load."
                if st != "ready":
                    return False, "model_not_loaded", "Local model is not loaded yet."
        return True, "", ""

    def send_checked(self, text, images):
        with self.lock:
            ok, reason, detail = self.send_check()
            if not ok:
                return False, reason, detail
            self._new_run()
            self.thread = self._spawn(self._run_main, text, images)
            self.thread.start()
            return True, "", ""

    def send(self, text, images):
        ok, _, _ = self.send_checked(text, images)
        return ok

    def _new_run(self):
        """Every run gets its own cancel event, so a thread left over from a stopped run never resumes."""
        self.run_gen += 1
        self.cancel = threading.Event()
        with self.lock:
            self._live.clear()

    def _owns_run(self):
        return self.thread is threading.current_thread()

    def _force_release(self, th, gen):
        """After Stop, never leave the app 'busy' because a provider call is stuck in a blocking read."""
        th.join(STOP_RELEASE_S)
        with self.lock:
            if not th.is_alive() or self.thread is not th or self.run_gen != gen:
                return
            self.thread = None
            self._live.clear()
        self._active_arch = None
        if self.session:
            for a in self.session.agents.values():
                if a.status in ("working", "waiting"):
                    self._set_status(a, "stopped")
            try:
                self.save_session()
            except Exception:
                pass
        self.bus.emit("note", agent="main", text="A provider call did not stop in time; it was detached so you can keep working.")
        self.bus.emit("busy", busy=False)
        self._run_done()

    def stop(self, hard=False):
        th, gen = self.thread, self.run_gen
        if hard and th is not None and th.is_alive() and self.session:
            for a in self.session.agents.values():
                if a.status in ("working", "waiting"):
                    self._emit_fx("shoot", a, "Emergency kill")
        self._cancel_ctx(self._fg)
        if hard:
            for c in list(self._bg.values()):
                self._cancel_ctx(c)
        if hard or not self._bg:
            self.subscriptions.kill_all()
        if hard:
            self._cancel_preload()
            if IS_WIN:
                for exe in ("llama-server.exe", "ollama_llama_server.exe"):
                    subprocess.run(["taskkill", "/IM", exe, "/F"], capture_output=True)
            threading.Thread(target=self.ollama.unload_all, daemon=True).start()
            cur_ref = str(self.settings.get("model") or "")
            if split_model(cur_ref)[0] == "ollama":
                self._emit_model_load(
                    model=cur_ref, state="unloaded", local=True, error="",
                    started_at=0.0, loaded_at=0.0,
                    num_ctx=int(self.settings.get("num_ctx", 16384)),
                )
        self.bus.emit("stopped", hard=hard)
        if th is not None and th.is_alive():
            self._spawn(self._force_release, th, gen).start()

    def _cancel_ctx(self, ctx):
        ctx.cancel.set()
        for p in list(ctx.pending.values()):
            p["decision"] = {"d": "deny", "feedback": "stopped"}
            p["event"].set()
        for proc in list(ctx.procs):
            if proc.poll() is None:
                kill_tree(proc.pid)
        for fn in list(ctx.aborts.values()):
            try:
                fn()
            except Exception:
                pass

    def approve(self, tid, decision, feedback=""):
        p = None
        for c in [self._fg, *list(self._bg.values())]:
            p = c.pending.get(tid)
            if p:
                break
        if not p:
            return False
        p["decision"] = {"d": decision, "feedback": feedback}
        p["event"].set()
        return True

    def _abort_slot(self):
        key = object()
        ctx = self._ctx()

        def register(fn):
            with self.lock:
                if fn:
                    ctx.aborts[key] = fn
                else:
                    ctx.aborts.pop(key, None)
        return register

    # ------------------------------------------------------------------ chats running side by side
    def _ctx(self):
        c = getattr(_tls, "ctx", None)
        return c if c is not None else self._fg

    def _spawn(self, target, *args):
        """A thread that keeps working for the chat that started it, even after the user switches chats."""
        ctx = self._ctx()

        def run():
            _tls.ctx = ctx
            target(*args)
        return threading.Thread(target=run, daemon=True)

    def running_sessions(self):
        ids = [sid for sid, c in list(self._bg.items()) if c.running()]
        if self._fg.session and self._fg.running():
            ids.append(self._fg.session.id)
        return ids

    def _run_done(self):
        """Called by a run's own thread when it ends; a background chat leaves the running list."""
        ctx = self._ctx()
        if ctx is not self._fg and ctx.session:
            self._bg.pop(ctx.session.id, None)
            self._emit_sessions()

    def _emit_sessions(self):
        cur = self._fg.session.id if self._fg.session else None
        self._main_bus.emit("sessions", sessions=self.list_sessions(), current=cur)

    def _set_status(self, agent, status, **extra):
        agent.status = status
        if self.swarm:
            self.swarm.set_status(agent.id, status)
        self.bus.emit("agent_status", agent=agent.id, status=status, node_id=agent.node_id, **extra)
        if self._ctx() is not self._fg and status in ("waiting", "working"):
            self._emit_sessions()  # Recent chats shows when a background chat waits for the user

    # ------------------------------------------------------------------ prompts
    def workspace(self):
        ws = Path(os.path.expandvars(os.path.expanduser(self.settings["workspace"])))
        ws.mkdir(parents=True, exist_ok=True)
        return ws

    def _base_prompt(self):
        shell = "Windows PowerShell 5.1 (use PowerShell syntax)" if IS_WIN else "bash"
        return (f"Current date and time: {datetime.now():%Y-%m-%d %H:%M}.\n"
                f"Workspace folder (default working directory): {self.workspace()}\n"
                f"Shell for run_command: {shell}.\n"
                "Use the tools to actually do the work: inspect, act, then verify the result.\n"
                "Every tool call may need the user's approval. If one is denied, read the feedback and adapt; "
                "never retry the same call unchanged.\n"
                "Never announce a next step without doing it: if work is left, call the tool in the same reply. "
                "Reply without a tool call only when you are finished or need an answer from the user.\n"
                "Never run interactive commands that wait for keyboard input.\n")

    def _system_prompt(self, agent, orchestrate, child_nodes=None):
        if agent.role == "worker":
            return (f"You are '{agent.name}', a local AI worker in {APP_NAME}, running on the user's PC. "
                    "An orchestrator gave you the task below. Complete it, optionally post short coordination notes on "
                    "the Swarm Board with board_post, then end with a concise report: what you did, files changed, and result.\n"
                    + self._base_prompt())
        if orchestrate and child_nodes:
            cloud = is_cloud_model(agent.model)
            sub_note = "You are a sub-lead orchestrator reporting to your parent lead. " if agent.parent else "You are the chief orchestrator. "
            rule_note = (
                "Because you are a cloud model, delegate real terminal commands and heavy local execution to your child agents; "
                "you may inspect or write files directly when coordinating, then verify your children's reports. "
                if cloud else
                "Split work cleanly across your child agents and verify their results. "
            )
            roster_lines = "\n".join(
                f"- {n['label']} ({'sub-lead' if n.get('_has_children') else 'local worker'}, {n['model']})"
                for n in child_nodes
            )
            return (f"You are '{agent.name}' in {APP_NAME}. {sub_note}{rule_note}"
                    "Call delegate using ONLY the exact child names below, and use board_post / board_read to track swarm state.\n"
                    f"Direct child agents:\n{roster_lines}\n"
                    + self._cot_note() + self._model_ops_note(agent) + self._base_prompt() + "Answer in the user's language.")
        if orchestrate:
            workers = [a.name for a in self.session.agents.values() if a.role == "worker"]
            return (f"You are the orchestrator in {APP_NAME}. You lead a team of local AI agents running on the user's "
                    "PC, and you call them with the delegate tool. Split the user's task into clear, independent subtasks "
                    "with exact file paths. Review their reports, verify results, and summarize for the user.\n"
                    f"Existing agents you can reuse by name: {', '.join(workers) if workers else 'none yet'}.\n"
                    + self._cot_note() + self._model_ops_note(agent) + self._base_prompt() + "Answer in the user's language.")
        return (f"You are {APP_NAME}, an AI agent running on the user's PC. Complete the user's task by calling tools.\n"
                + self._model_ops_note(agent) + self._base_prompt() + "When done, summarize what you did and the result. Answer in the user's language.")

    def _model_ops_note(self, agent):
        if agent.id != "main":
            return ""
        return ("You can install and tune local models when the user asks (e.g. 'install a good coding model', "
                "'optimize this model', 'split it into workers'): call system_info, ask the user with ask_user how they "
                "want it (quality vs speed, context size, GPU offloading, splitting into worker agents), then use "
                "model_pull, model_info, model_optimize and configure_app. Explain your choice in plain words.\n")

    def _cot_note(self):
        if not self.settings.get("share_thinking", True):
            return ""
        return ("Agent reports include an excerpt of that agent's chain of thought. Analyze it: look for wrong assumptions, "
                "confusion, skipped verification, or reasoning loops, and correct the agent or re-delegate when needed. "
                "Agents marked hung or terminated were stuck; give them a smaller, clearer task.\n")

    def _tools_for_node(self, model_ref, child_nodes):
        if child_nodes:
            base = CLOUD_ORCH_TOOLS if is_cloud_model(model_ref) else TOOLS
            return base + SWARM_TOOLS + [build_delegate_tool(child_nodes)]
        # cloud workers (led by another cloud model) edit files; shell commands stay on local models
        return (CLOUD_ORCH_TOOLS if is_cloud_model(model_ref) else TOOLS) + SWARM_TOOLS

    def _child_nodes_for(self, node_id):
        if not self._active_arch:
            return []
        val = self._active_arch["val"]
        out = []
        for cid in val["children_map"].get(node_id, []):
            node = dict(val["nodes_by_id"][cid])
            node["_has_children"] = bool(val["children_map"].get(cid))
            out.append(node)
        return out

    def _watchdog_loop(self, stop_ev):
        cancel = self.cancel
        interval = min(3.0, max(1.0, float(self.swarm.config.get("poll_interval_s", 4.0))))
        while not stop_ev.wait(interval):
            if cancel.is_set() or not self.swarm:
                break
            try:
                self._check_hangs()
            except Exception:
                pass
            try:
                self.swarm.config["auto_nudge"] = bool(self.settings.get("auto_nudge", True))
                res = self.swarm.scan()
                for inc in res.get("nudged") or []:
                    a = self.session.agents.get(inc.get("agent"))
                    if a:
                        self._emit_fx("whip", a, inc.get("title") or "Watchdog nudge", auto=True)
                        self.bus.emit("note", agent=a.id, text=f"Auto-nudge: {inc.get('title')}")
            except Exception:
                pass

    # ------------------------------------------------------------------ hang detection & nudge effects
    def _orchestrators_for(self, agent):
        """Cowboys for the nudge animation: every orchestrator above the agent (or the lead itself)."""
        if not self.session:
            return []
        agents = self.session.agents
        chain, seen, cur = [], set(), agents.get(agent.parent) if agent.parent else None
        while cur is not None and cur.id not in seen:
            seen.add(cur.id)
            chain.append(cur)
            cur = agents.get(cur.parent) if cur.parent else None
        if not chain:
            chain = [a for a in agents.values() if a.role == "orchestrator" and a.id != agent.id]
        if not chain:
            lead = agents.get("main")
            chain = [lead] if lead is not None else []
        out = []
        for a in chain:  # direct parent first: it stands closest and fires on termination
            prov, model = split_model(a.model or self.settings.get("model", ""))
            out.append({"id": a.id, "name": a.name, "provider": prov, "model": model})
        return out

    def _whippable(self, agent):
        """Only agents below an orchestrator get whipped or shot; an orchestrator never does."""
        if not agent.parent or agent.role == "orchestrator":
            return False
        if self.session and any(a.parent == agent.id for a in self.session.agents.values()):
            return False
        return True

    def _emit_fx(self, kind, agent, reason="", **extra):
        if not self._whippable(agent):
            return
        try:
            self.bus.emit("nudge_fx", kind=kind, target=agent.id, target_name=agent.name, reason=str(reason)[:160],
                          cowboys=self._orchestrators_for(agent), **extra)
        except Exception:
            pass

    def _mark_hung(self, live, reason):
        if live.get("hung"):
            return
        live["hung"] = True
        live["reason"] = reason
        fn = live.get("abort")
        if fn:
            try:
                fn()
            except Exception:
                pass

    def _check_hangs(self, now=None):
        if not self.settings.get("auto_fix", True):
            return []
        t = time.time() if now is None else now
        idle_limit = max(20.0, float(self.settings.get("hang_timeout_s", 90)))
        hung = []
        for live in list(self._live.values()):
            if live.get("hung"):
                continue
            silent = t - live["last"]
            if live["first"]:
                limit = idle_limit * (2.7 if live["local"] else 1.7)  # prompt processing before the first token
                why = f"no first token for {int(silent)}s"
            else:
                limit = idle_limit
                why = f"stream silent for {int(silent)}s"
            if silent >= limit:
                self._mark_hung(live, why)
                hung.append(live["agent"])
        return hung

    def _thought_excerpt(self, agent_id, limit=2500):
        txt = (self._thoughts.get(agent_id) or "").strip()
        if not txt:
            return ""
        return ("…" + txt[-limit:]) if len(txt) > limit else txt

    # ------------------------------------------------------------------ main run
    def _run_main(self, text, images):
        self.bus.emit("busy", busy=True)
        s = self.session
        main = s.agents["main"]
        mode = self.settings["mode"]
        self._active_arch = None
        child_nodes = []
        wd_stop = threading.Event()
        wd_thread = None

        if s.title == "New task" and text.strip():
            s.title = text.strip().splitlines()[0][:60]
            self.bus.emit("title", title=s.title)
        try:
            if mode == "custom":
                arch = self.arch_store.get(self.settings.get("architecture"))
                if not arch:
                    raise ProviderError("No active architecture selected. Open Architecture in the sidebar, save one, and set it active.")
                val = self.validate_architecture(arch, check_models=True)
                if not val["valid"]:
                    raise ProviderError("Cannot run custom architecture: " + " ".join(val["errors"]))
                self._active_arch = {"arch": arch, "val": val}
                root = val["nodes_by_id"][val["root_id"]]
                main.name = root["label"]
                main.model = root["model"]
                main.node_id = root["id"]
                main.role = "orchestrator" if val["children_map"].get(root["id"]) else "main"
                child_nodes = self._child_nodes_for(root["id"])
                orchestrate = bool(child_nodes)
                tools = self._tools_for_node(main.model, child_nodes) if orchestrate else TOOLS
                tools = tools + MODEL_TOOLS
                self.bus.emit("agents", agents=[a.public() for a in s.agents.values()])
            else:
                main.model = self.settings["model"]
                main.node_id = ""
                main.name = "Lead" if mode == "orchestrate" else "Main"
                main.role = "main"
                orchestrate = mode == "orchestrate"
                if orchestrate:
                    if is_cloud_model(self.settings.get("worker_model", "")) and not is_cloud_model(main.model):
                        raise ProviderError("A local lead cannot orchestrate Claude, ChatGPT or Gemini workers. "
                                            "Pick a cloud lead or a local worker model.")
                    base = CLOUD_ORCH_TOOLS if is_cloud_model(main.model) else TOOLS
                    tools = base + SWARM_TOOLS + [DELEGATE_TOOL]
                else:
                    tools = TOOLS
                tools = tools + MODEL_TOOLS

            if self.swarm:
                self.swarm.register_agent(main.id, main.name, main.role, main.model, "", main.node_id, "working")
                self.swarm.post("user", text, agent_name="User", meta={"kind": "brief"})
                wd_thread = self._spawn(self._watchdog_loop, wd_stop)
                wd_thread.start()

            self.bus.emit("user", agent="main", text=text, images=images)
            msg = {"role": "user", "content": text}
            if images:
                msg = self._attach_images(main, msg, images, text)
                if msg is None:
                    return
            main.messages.append(msg)
            self._agent_loop(main, tools, orchestrate, child_nodes=child_nodes)
        except Cancelled:
            self._set_status(main, "stopped")
        except Exception as e:
            self._set_status(main, "error")
            if self.swarm:
                self.swarm.record_failure(main.id, str(e))
            self.bus.emit("error", agent="main", text=str(e))
        finally:
            wd_stop.set()
            if wd_thread is not None:
                wd_thread.join(0.5)
            if self._owns_run():
                self._active_arch = None
                for a in s.agents.values():
                    if a.status in ("working", "waiting"):
                        self._set_status(a, "stopped")
                if self.swarm:
                    self.swarm.scan()
                self.save_session()
                self.bus.emit("busy", busy=False)
                self._run_done()

    def _attach_images(self, agent, msg, images, text):
        prov, model = split_model(agent.model)
        if prov != "ollama" or "vision" in self.ollama.capabilities(model):
            return {**msg, "images": images}
        vm = self.settings.get("vision_model")
        if not vm:
            self.bus.emit("error", agent=agent.id, text=f"{model} can't see images. Pick a vision helper in Settings, "
                          "or switch to Claude, Gemini, or ChatGPT, which can see pictures themselves.")
            return None
        self.bus.emit("vision_start", agent=agent.id, model=vm)
        desc = ""
        prompt = ("Describe these images in full detail: objects, people, actions, visible text (transcribe it), layout, "
                  f"colors. If they are video frames, describe what happens over time.\nThe user's request: {text}")
        for kind, val in self.ollama.stream(split_model(vm)[1], "You describe images precisely.",
                                            [{"role": "user", "content": prompt, "images": images}],
                                            [], {"think": False, "keep_alive": 0}, self.cancel, self._abort_slot()):
            if kind == "text":
                desc += val
                self.bus.emit("vision_token", agent=agent.id, text=val)
        self.bus.emit("vision_done", agent=agent.id)
        return {**msg, "content": f"{text}\n\n[The user attached images. Description by {vm}:]\n{desc.strip()}"}

    def _agent_loop(self, agent, tools, orchestrate=False, child_nodes=None):
        prov_name, model = split_model(agent.model)
        provider = self.providers[prov_name]
        cancel = self.cancel
        nudged = 0
        hangs = 0
        self._thoughts[agent.id] = ""
        self._set_status(agent, "working")
        for _ in range(MAX_STEPS):
            if cancel.is_set():
                raise Cancelled()
            if self.swarm:
                for note in self.swarm.pop_nudges(agent.id):
                    self.bus.emit("note", agent=agent.id, text=note)
                    agent.messages.append({"role": "user", "content": note})
                self.swarm.heartbeat(agent.id, activity="Thinking", step_delta=1)
            content, calls, stats = "", [], {}
            self.bus.emit("assistant_start", agent=agent.id, model=agent.model)
            last_hb = time.time()
            now = time.time()
            live = {"agent": agent.id, "name": agent.name, "model": agent.model, "local": prov_name == "ollama",
                    "started": now, "last": now, "first": True, "abort": None, "hung": False, "reason": ""}
            slot = self._abort_slot()

            def on_abort(fn, _live=live, _slot=slot):
                _live["abort"] = fn
                _slot(fn)

            with self.lock:
                self._live[agent.id] = live
            failure = None
            try:
                for kind, val in provider.stream(model, self._system_prompt(agent, orchestrate, child_nodes=child_nodes),
                                                 agent.messages, tools,
                                                 {"think": self.settings["think"], "num_ctx": self.settings["num_ctx"]},
                                                 cancel, on_abort):
                    if live["hung"]:
                        break
                    live["last"] = time.time()
                    if kind == "thinking":
                        live["first"] = False
                        buf = self._thoughts.get(agent.id, "") + val
                        self._thoughts[agent.id] = buf[-THOUGHT_KEEP:]
                        self.bus.emit("thinking", agent=agent.id, text=val)
                    elif kind == "text":
                        live["first"] = False
                        content += val
                        self.bus.emit("token", agent=agent.id, text=val)
                    elif kind == "tool_call":
                        live["first"] = False
                        calls.append(val)
                    elif kind == "done":
                        stats = val
                    if self.swarm and time.time() - last_hb >= 3.0:
                        last_hb = time.time()
                        self.swarm.heartbeat(agent.id, activity="Streaming response")
            except Cancelled:
                if content:
                    agent.messages.append({"role": "assistant", "content": content + "\n[stopped by user]"})
                raise
            except Exception as e:
                if cancel.is_set():
                    raise Cancelled()
                if not live["hung"]:
                    failure = e
            finally:
                slot(None)
                with self.lock:
                    if self._live.get(agent.id) is live:
                        self._live.pop(agent.id, None)

            if cancel.is_set():
                raise Cancelled()

            if live["hung"]:
                hangs += 1
                reason = live.get("reason") or "stream stalled"
                if self.swarm:
                    self.swarm.heartbeat(agent.id, activity=f"Restarted after hang ({reason})")
                if hangs <= MAX_HANG_RETRIES:
                    self._emit_fx("whip", agent, f"Hung: {reason}", auto=True)
                    self.bus.emit("note", agent=agent.id,
                                  text=f"{agent.name} hung ({reason}). Step restarted automatically ({hangs}/{MAX_HANG_RETRIES}).")
                    if hangs == 1:
                        agent.messages.append({"role": "user", "content": "Your last reply stalled and was restarted. "
                                               "Continue the task from where you were; keep the next step small."})
                    continue
                self._emit_fx("shoot", agent, f"Terminated: hung {hangs} times")
                msg = f"{agent.name} hung {hangs} times ({reason}) and was terminated."
                if self.swarm:
                    self.swarm.record_failure(agent.id, msg)
                self.bus.emit("error", agent=agent.id, text=msg)
                self._set_status(agent, "error", terminated=True)
                return (content + "\n" if content else "") + f"(terminated: model hung {hangs} times)"

            if failure is not None:
                text = str(failure)
                if self.swarm:
                    self.swarm.record_failure(agent.id, text)
                self.bus.emit("error", agent=agent.id, text=text)
                self._set_status(agent, "error")
                return content

            msg = {"role": "assistant", "content": content}
            if calls:
                msg["tool_calls"] = calls
            if stats.get("raw"):
                msg["raw"] = stats.pop("raw")
            agent.messages.append(msg)
            if stats:
                if self.swarm:
                    self.swarm.record_stats(agent.id, tokens=stats.get("tokens", 0), tps=stats.get("tps", 0.0))
                self.bus.emit("stats", agent=agent.id, **stats)
            if not calls:
                if prov_name == "ollama" and nudged < 2 and announces_action(content[-300:]):
                    nudged += 1
                    self.bus.emit("note", agent=agent.id, text="The model announced a step without doing it, so it was told to continue.")
                    agent.messages.append({"role": "user", "content": "Do it now: call the tool for the next step. "
                                                                      "If everything is already done, say so in one sentence."})
                    continue
                self._set_status(agent, "done")
                return content
            for i, c in enumerate(calls):
                if cancel.is_set():
                    for rest in calls[i:]:
                        agent.messages.append({"role": "tool", "tool_call_id": rest["id"], "name": rest["name"],
                                               "content": "Cancelled: the user pressed stop.", "is_error": True})
                    raise Cancelled()
                result, is_err = self._tool(agent, c)
                if self.swarm:
                    target = str((c.get("args") or {}).get("path") or (c.get("args") or {}).get("command") or "")[:80]
                    self.swarm.heartbeat(agent.id, activity=f"{c['name']} {target}".strip(),
                                         tool=c["name"], target=target, args=c.get("args"),
                                         outcome="error" if is_err else "ok")
                agent.messages.append({"role": "tool", "tool_call_id": c["id"], "name": c["name"],
                                       "content": result, "is_error": is_err})
        self.bus.emit("error", agent=agent.id, text=f"Stopped after {MAX_STEPS} steps. Send a message to continue.")
        self._set_status(agent, "done")
        return ""

    # ------------------------------------------------------------------ tools
    def _needs_approval(self, name):
        mode = self.settings["permissions"]
        if name in NO_APPROVAL_TOOLS or mode == "auto_all" or name in self.allow_session:
            return False
        return not (mode == "auto_read" and name in READ_ONLY_TOOLS)

    def _tool(self, agent, call):
        tid = uuid.uuid4().hex[:10]
        name, args = call["name"], call["args"]
        func = TOOL_FUNCS.get(name)
        needs = func is not None and self._needs_approval(name)
        self.bus.emit("tool_request", agent=agent.id, tid=tid, name=name, args=args, needs_approval=needs)
        if func is None:
            out = f"Error: unknown tool '{name}'."
            self.bus.emit("tool_result", agent=agent.id, tid=tid, ok=False, output=out)
            return out, True
        if "_invalid_json" in args:
            out = "Error: your tool input was not valid JSON. Send the call again with valid arguments."
            self.bus.emit("tool_result", agent=agent.id, tid=tid, ok=False, output=out)
            return out, True
        if needs:
            ev = threading.Event()
            self.pending[tid] = {"event": ev, "decision": None, "agent": agent.id}
            self._set_status(agent, "waiting")
            try:
                while not ev.wait(0.2):
                    if self.cancel.is_set():
                        raise Cancelled()
            finally:
                p = self.pending.pop(tid, None)
            if self.cancel.is_set():
                raise Cancelled()
            self._set_status(agent, "working")
            dec = (p or {}).get("decision") or {"d": "deny", "feedback": ""}
            if dec["d"] == "deny":
                fb = dec.get("feedback", "").strip()
                self.bus.emit("tool_result", agent=agent.id, tid=tid, ok=False, denied=True,
                              output="Denied by user." + (f" {fb}" if fb else ""))
                return "The user denied this action." + (f" Their feedback: {fb}" if fb else ""), True
            if dec["d"] == "always":
                self.allow_session.add(name)
        self.bus.emit("tool_running", agent=agent.id, tid=tid)
        try:
            out, ok = func(self, agent, args, tid), True
        except Cancelled:
            raise
        except Exception as e:
            out, ok = f"Error: {e}", False
        if len(out) > MAX_TOOL_OUTPUT:
            half = MAX_TOOL_OUTPUT // 2
            out = out[:half] + f"\n... [{len(out) - MAX_TOOL_OUTPUT} characters cut] ...\n" + out[-half:]
        self.bus.emit("tool_result", agent=agent.id, tid=tid, ok=ok, output=out)
        return out, not ok

    def resolve(self, p):
        p = Path(os.path.expandvars(os.path.expanduser(p or ".")))
        return p if p.is_absolute() else self.workspace() / p

    def delegate(self, parent, args, tid):
        cancel = self.cancel
        tasks = [t for t in (args.get("tasks") or []) if isinstance(t, dict) and t.get("task")]
        if not tasks:
            return "Error: give at least one task with a name and instructions."
        cap = max(1, int(self.settings.get("max_workers", 3)))
        dropped = tasks[cap:]
        tasks = tasks[:cap]
        jobs = []  # tuples of (agent, tools, orchestrate, grand_children, lease)

        is_tree = bool(self._active_arch and parent.node_id)
        allowed_children = self._child_nodes_for(parent.node_id) if is_tree else []
        by_label = {c["label"].strip().lower(): c for c in allowed_children}
        by_nid = {c["id"].strip().lower(): c for c in allowed_children}

        if not is_tree and is_cloud_model(self.settings.get("worker_model", "")) and not is_cloud_model(parent.model):
            return "Error: a local model cannot orchestrate Claude, ChatGPT or Gemini workers."

        for t in tasks:
            req_name = str(t.get("name") or "").strip()
            if is_tree:
                if not allowed_children:
                    return f"Error: '{parent.name}' has no child agents in this architecture."
                node = by_label.get(req_name.lower()) or by_nid.get(req_name.lower())
                if not node:
                    valid = ", ".join(c["label"] for c in allowed_children)
                    return f"Error: '{req_name}' is not one of your direct agents. Valid names: {valid}."
                grand_children = self._child_nodes_for(node["id"])
                is_sublead = bool(grand_children)
                if is_cloud_model(node["model"]) and not is_cloud_model(parent.model):
                    return f"Error: the local model '{parent.name}' cannot orchestrate the cloud node '{node['label']}'."
                wid = node["id"]
                with self.lock:
                    worker = self.session.agents.get(wid)
                    if worker is None:
                        worker = Agent(wid, node["label"], "orchestrator" if is_sublead else "worker",
                                       node["model"], parent=parent.id, node_id=node["id"])
                        self.session.agents[wid] = worker
                    else:
                        worker.name = node["label"]
                        worker.model = node["model"]
                        worker.parent = parent.id
                        worker.node_id = node["id"]
                        worker.role = "orchestrator" if is_sublead else "worker"
                child_tools = self._tools_for_node(worker.model, grand_children)
                child_orch = is_sublead
            else:
                name = re.sub(r"[^\w\- ]", "", req_name or "agent").strip()[:24] or "agent"
                wid = "w-" + re.sub(r"\W+", "-", name.lower())
                with self.lock:
                    worker = self.session.agents.get(wid)
                    if worker is None:
                        worker = Agent(wid, name, "worker", self.settings["worker_model"], parent=parent.id)
                        self.session.agents[wid] = worker
                grand_children = []
                child_tools = self._tools_for_node(self.settings["worker_model"], [])
                child_orch = False

            worker.task = t["task"]
            worker.messages.append({"role": "user", "content": t["task"]})
            lease = None
            if self.swarm:
                self.swarm.register_agent(worker.id, worker.name, worker.role, worker.model, parent.id, worker.node_id, "working")
                ch = "main" if parent.id == "main" else re.sub(r"[^a-z0-9-]", "", parent.name.lower())[:20] or "subteam"
                lease = self.swarm.open_lease(worker.id, worker.name, parent.id, t["task"].splitlines()[0][:80],
                                              worker.model, channel=ch, node_id=worker.node_id)
            self.bus.emit("agent_spawned", agent=worker.id, parent=parent.id, node_id=worker.node_id, tid=tid, info=worker.public())
            self.bus.emit("user", agent=worker.id, text=t["task"], images=[], from_agent="Lead" if parent.id == "main" and not is_tree else parent.name)
            jobs.append((worker, child_tools, child_orch, grand_children, lease))

        if self.swarm:
            self.swarm.set_waiting_on(parent.id, [j[0].id for j in jobs])
        results = {}

        def run(w, ctools, corch, gkids, lease):
            try:
                out = self._agent_loop(w, ctools, corch, child_nodes=gkids) or "(no report)"
                results[w.id] = out
                if self.swarm and lease:
                    self.swarm.close_lease(lease["id"], "done" if w.status != "error" else "failed", out[:240])
            except Cancelled:
                results[w.id] = "(stopped by the user)"
                self._set_status(w, "stopped")
                if self.swarm and lease:
                    self.swarm.close_lease(lease["id"], "failed", "Stopped by user")
            except Exception as e:
                results[w.id] = f"(failed: {e})"
                self._set_status(w, "error")
                if self.swarm and lease:
                    self.swarm.close_lease(lease["id"], "failed", str(e))

        threads = [self._spawn(run, *job) for job in jobs]
        for th in threads:
            th.start()
        for th in threads:
            while th.is_alive():
                th.join(0.3)
        if self.swarm:
            self.swarm.set_waiting_on(parent.id, [])
        if cancel.is_set():
            raise Cancelled()
        share = bool(self.settings.get("share_thinking", True))
        parts = []
        for j in jobs:
            w = j[0]
            part = f"## Report from '{w.name}' (status: {w.status})\n{results.get(w.id, '')}"
            cot = self._thought_excerpt(w.id) if share else ""
            if cot:
                part += f"\n\n### Chain of thought of '{w.name}' (excerpt, analyze it)\n<thinking>\n{cot}\n</thinking>"
            parts.append(part)
        report = "\n\n".join(parts)
        if dropped:
            report += f"\n\nNote: only {cap} agents can run at once; these tasks were not started: " \
                      + ", ".join(str(t.get("name")) for t in dropped)
        return report


# ---------------------------------------------------------------------- tool implementations
def tool_run_command(app, agent, args, tid):
    cmd = str(args.get("command", "")).strip()
    if not cmd:
        return "Error: empty command."
    timeout = max(1, min(int(args.get("timeout") or 120), 1800))
    kwargs = {}
    if IS_WIN:
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
        prefix = "[Console]::OutputEncoding=[Text.Encoding]::UTF8; $ProgressPreference='SilentlyContinue'; "
        argv = ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", prefix + cmd]
    else:
        kwargs["start_new_session"] = True
        argv = ["bash", "-lc", cmd]
    p = subprocess.Popen(argv, cwd=app.workspace(), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                         stdin=subprocess.DEVNULL, **kwargs)
    app.procs.add(p)
    chunks = []

    def reader():
        for raw in iter(p.stdout.readline, b""):
            line = raw.decode("utf-8", "replace")
            chunks.append(line)
            app.bus.emit("tool_output", agent=agent.id, tid=tid, text=line)

    t = app._spawn(reader)
    t.start()
    start, note = time.time(), ""
    try:
        while p.poll() is None:
            if app.cancel.is_set():
                kill_tree(p.pid)
                note = "\n[killed: user pressed stop]"
                break
            if time.time() - start > timeout:
                kill_tree(p.pid)
                note = f"\n[killed: timeout after {timeout}s]"
                break
            time.sleep(0.1)
        t.join(3)
    finally:
        app.procs.discard(p)
    if app.cancel.is_set():
        raise Cancelled()
    return f"exit code: {p.wait()}{note}\n" + ("".join(chunks) or "(no output)")


def tool_read_file(app, agent, args, tid):
    path = app.resolve(args.get("path"))
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    off = max(1, int(args.get("offset") or 1))
    lim = int(args.get("limit") or 2000)
    sel = lines[off - 1: off - 1 + lim]
    body = "\n".join(f"{i:>5}  {line}" for i, line in enumerate(sel, off))
    rest = len(lines) - (off - 1 + len(sel))
    return f"{path} ({len(lines)} lines)\n{body}" + (f"\n[{rest} more lines]" if rest > 0 else "")


def tool_write_file(app, agent, args, tid):
    path = app.resolve(args.get("path"))
    path.parent.mkdir(parents=True, exist_ok=True)
    content = str(args.get("content", ""))
    path.write_text(content, encoding="utf-8")
    return f"Wrote {len(content)} characters to {path}"


def tool_edit_file(app, agent, args, tid):
    path = app.resolve(args.get("path"))
    text = path.read_text(encoding="utf-8")
    old, new = str(args.get("old_text", "")), str(args.get("new_text", ""))
    n = text.count(old) if old else 0
    if n != 1:
        return f"Error: old_text found {n} times in {path}; it must occur exactly once. Read the file and add context."
    path.write_text(text.replace(old, new, 1), encoding="utf-8")
    return f"Edited {path}"


def tool_list_dir(app, agent, args, tid):
    path = app.resolve(args.get("path"))
    rows = []
    for e in sorted(path.iterdir(), key=lambda x: (not x.is_dir(), x.name.lower()))[:500]:
        try:
            rows.append(f"{e.name}/" if e.is_dir() else f"{e.name}  ({e.stat().st_size} bytes)")
        except OSError:
            rows.append(e.name)
    return f"{path}\n" + ("\n".join(rows) or "(empty)")


def tool_delegate(app, agent, args, tid):
    return app.delegate(agent, args, tid)


def tool_board_post(app, agent, args, tid):
    text = str(args.get("text") or "").strip()
    if not text:
        return "Error: text is required."
    ch = str(args.get("channel") or "main").strip() or "main"
    rec = app.swarm.post(agent.id, text, channel=ch, agent_name=agent.name)
    return f"Posted #{rec['seq']} to #{rec['channel']}."


def tool_board_read(app, agent, args, tid):
    since = int(args.get("since") or 0)
    ch = args.get("channel") or None
    msgs = app.swarm.read_board(since=since, channel=ch, limit=30)
    if not msgs:
        return "(no new board messages)"
    return "\n".join(f"#{m['seq']} [{m['channel']}] {m['agent_name']}: {m['text']}" for m in msgs)


def tool_ask_user(app, agent, args, tid):
    question = str(args.get("question") or "").strip()
    if not question:
        return "Error: give a question."
    ev = threading.Event()
    app.pending[tid] = {"event": ev, "decision": None, "agent": agent.id, "kind": "question"}
    app._set_status(agent, "waiting")
    cancel = app.cancel
    try:
        while not ev.wait(0.2):
            if cancel.is_set():
                raise Cancelled()
    finally:
        p = app.pending.pop(tid, None)
    if cancel.is_set():
        raise Cancelled()
    app._set_status(agent, "working")
    answer = str(((p or {}).get("decision") or {}).get("feedback") or "").strip()
    return f"The user answered: {answer}" if answer else "The user gave no answer; choose a sensible default and say which."


def tool_system_info(app, agent, args, tid):
    return json.dumps(model_tools.system_info(), indent=1)


def tool_model_info(app, agent, args, tid):
    return json.dumps(model_tools.model_info(model_tools.validate_name(args.get("name"))), indent=1)


def tool_model_pull(app, agent, args, tid):
    cancel = app.cancel
    res = model_tools.pull(args.get("name"), cancel, app._abort_slot(),
                           lambda line: app.bus.emit("tool_output", agent=agent.id, tid=tid, text=line))
    app.bus.emit("models_changed")
    return f"Downloaded {res['model']} ({res['size_gb']} GB). It is now installed."


def tool_model_optimize(app, agent, args, tid):
    params = {k: args.get(k) for k in model_tools.OPT_PARAMS if k in args}
    res = model_tools.create_variant(args.get("base"), args.get("name"), params, args.get("system") or "")
    app.bus.emit("models_changed")
    return (f"Created optimized model {res['model']} from {res['from']} with {json.dumps(res['parameters'])}. "
            f"Use it as 'ollama:{res['model']}'.")


def tool_configure_app(app, agent, args, tid):
    upd, done = {}, []
    for key in ("model", "worker_model"):
        ref = str(args.get(key) or "").strip()
        if ref:
            upd[key] = ref if split_model(ref)[0] != "ollama" or ref.startswith("ollama:") else "ollama:" + ref
    if args.get("mode") in ("solo", "orchestrate", "custom"):
        upd["mode"] = args["mode"]
    if args.get("max_workers"):
        upd["max_workers"] = max(1, min(8, int(args["max_workers"])))
    if args.get("num_ctx"):
        upd["num_ctx"] = max(2048, min(1048576, int(args["num_ctx"])))
    lead = upd.get("model", app.settings.get("model", ""))
    worker = upd.get("worker_model", app.settings.get("worker_model", ""))
    if is_cloud_model(worker) and not is_cloud_model(lead):
        return "Error: a local lead cannot orchestrate Claude, ChatGPT or Gemini workers."
    arch = args.get("architecture")
    if isinstance(arch, dict) and arch.get("nodes"):
        nodes = [{"id": str(n.get("id") or f"n{i}"), "label": str(n.get("label") or f"Agent {i}"), "model": str(n.get("model") or "")}
                 for i, n in enumerate(arch["nodes"], 1) if isinstance(n, dict)]
        edges = [{"from": str(e.get("from")), "to": str(e.get("to"))} for e in arch.get("edges") or [] if isinstance(e, dict)]
        for n in nodes:
            if n["model"] and split_model(n["model"])[0] == "ollama" and not n["model"].startswith("ollama:"):
                n["model"] = "ollama:" + n["model"]
        model_tools.tree_layout(nodes, edges)
        saved = app.save_architecture({"id": "", "name": str(arch.get("name") or "Model setup")[:80], "nodes": nodes, "edges": edges})
        upd["architecture"], upd["mode"] = saved["id"], "custom"
        done.append(f"created and activated architecture '{saved['name']}' with {len(nodes)} agents")
    if not upd:
        return "Nothing to change: pass model, worker_model, mode, max_workers, num_ctx or architecture."
    app.save_settings(upd)
    done.extend(f"{k} = {v}" for k, v in upd.items() if k != "architecture")
    return "Applied: " + "; ".join(done) + ". New settings take effect from the next message."


TOOL_FUNCS = {
    "ask_user": tool_ask_user,
    "system_info": tool_system_info,
    "model_info": tool_model_info,
    "model_pull": tool_model_pull,
    "model_optimize": tool_model_optimize,
    "configure_app": tool_configure_app,
    "run_command": tool_run_command,
    "read_file": tool_read_file,
    "write_file": tool_write_file,
    "edit_file": tool_edit_file,
    "list_dir": tool_list_dir,
    "delegate": tool_delegate,
    "board_post": tool_board_post,
    "board_read": tool_board_read,
}


def _ctx_property(name):
    return property(lambda self: getattr(self._ctx(), name),
                    lambda self, value: setattr(self._ctx(), name, value))


for _name in CTX_FIELDS:
    setattr(App, _name, _ctx_property(_name))
