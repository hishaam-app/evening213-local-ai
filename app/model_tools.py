"""
Local model management for evening213 local: hardware inventory, Ollama pulls with
progress, optimized model variants (context, GPU offloading, threads), and helpers the
agent tools in core.py call. Standard library only.
"""
import ctypes
import json
import os
import re
import shutil
import subprocess
import urllib.request
from pathlib import Path

from providers import OLLAMA_URL, Cancelled, _abort_http_response

IS_WIN = os.name == "nt"
NAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._/-]*(:[a-zA-Z0-9._-]+)?$")

# Model parameters an optimized variant may set (Ollama Modelfile PARAMETER names).
OPT_PARAMS = {
    "num_ctx": int, "num_gpu": int, "num_thread": int, "num_batch": int, "num_predict": int,
    "temperature": float, "top_p": float, "top_k": int, "repeat_penalty": float, "min_p": float,
}


def _no_window():
    return {"creationflags": subprocess.CREATE_NO_WINDOW} if IS_WIN else {}


def _ollama_json(path, body=None, timeout=30):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(OLLAMA_URL + path, data=data, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def _ram():
    if IS_WIN:
        class MEMSTAT(ctypes.Structure):
            _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                        ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                        ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                        ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                        ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
        st = MEMSTAT()
        st.dwLength = ctypes.sizeof(MEMSTAT)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st)):
            return st.ullTotalPhys, st.ullAvailPhys
        return 0, 0
    try:
        info = {l.split(":")[0]: int(l.split()[1]) * 1024 for l in Path("/proc/meminfo").read_text().splitlines()}
        return info.get("MemTotal", 0), info.get("MemAvailable", 0)
    except Exception:
        return 0, 0


def _gpus():
    out = []
    smi = shutil.which("nvidia-smi")
    if smi:
        try:
            res = subprocess.run([smi, "--query-gpu=name,memory.total,memory.used", "--format=csv,noheader,nounits"],
                                 capture_output=True, text=True, timeout=8, **_no_window())
            for line in res.stdout.splitlines():
                parts = [p.strip() for p in line.split(",")]
                if len(parts) >= 3:
                    total, used = int(float(parts[1])), int(float(parts[2]))
                    out.append({"name": parts[0], "vram_total_mb": total, "vram_free_mb": max(0, total - used),
                                "vendor": "nvidia", "exact": True})
        except Exception:
            pass
    if not out and IS_WIN:
        try:
            res = subprocess.run(["powershell", "-NoProfile", "-Command",
                                  "Get-CimInstance Win32_VideoController | ForEach-Object { $_.Name + '|' + $_.AdapterRAM }"],
                                 capture_output=True, text=True, timeout=12, **_no_window())
            for line in res.stdout.splitlines():
                if "|" in line:
                    name, ram = line.rsplit("|", 1)
                    mb = int(ram) // (1024 * 1024) if ram.strip().isdigit() else 0
                    out.append({"name": name.strip(), "vram_total_mb": mb, "vram_free_mb": None, "vendor": "other",
                                "exact": False})  # AdapterRAM is capped at 4 GB by Windows: treat as a lower bound
        except Exception:
            pass
    return out


def models_dir():
    env = os.environ.get("OLLAMA_MODELS")
    return Path(env) if env else Path.home() / ".ollama" / "models"


def system_info():
    total, avail = _ram()
    mdir = models_dir()
    probe = mdir if mdir.exists() else Path.home()
    try:
        disk_free = shutil.disk_usage(probe).free
    except Exception:
        disk_free = 0
    info = {
        "os": "Windows" if IS_WIN else os.uname().sysname,
        "cpu_threads": os.cpu_count() or 0,
        "ram_total_gb": round(total / 1e9, 1),
        "ram_free_gb": round(avail / 1e9, 1),
        "gpus": _gpus(),
        "ollama_models_dir": str(mdir),
        "disk_free_gb": round(disk_free / 1e9, 1),
        "ollama_version": "",
        "installed": [],
        "loaded": [],
    }
    try:
        info["ollama_version"] = _ollama_json("/api/version", timeout=4).get("version", "")
    except Exception:
        info["ollama_version"] = "not reachable (is Ollama running?)"
    try:
        for m in _ollama_json("/api/tags", timeout=6).get("models", []):
            d = m.get("details") or {}
            info["installed"].append({"name": m["name"], "size_gb": round(m.get("size", 0) / 1e9, 1),
                                      "params": d.get("parameter_size", ""), "quant": d.get("quantization_level", "")})
    except Exception:
        pass
    try:
        for m in _ollama_json("/api/ps", timeout=4).get("models", []):
            info["loaded"].append({"name": m.get("name"), "size_gb": round(m.get("size", 0) / 1e9, 1),
                                   "in_vram_gb": round(m.get("size_vram", 0) / 1e9, 1)})
    except Exception:
        pass
    return info


def model_info(name):
    data = _ollama_json("/api/show", {"model": name}, timeout=20)
    d = data.get("details") or {}
    mi = data.get("model_info") or {}
    ctx = next((v for k, v in mi.items() if k.endswith(".context_length")), None)
    layers = next((v for k, v in mi.items() if k.endswith(".block_count")), None)
    return {
        "name": name,
        "family": d.get("family", ""), "params": d.get("parameter_size", ""), "quant": d.get("quantization_level", ""),
        "format": d.get("format", ""), "max_context": ctx, "layers": layers,
        "capabilities": data.get("capabilities", []),
        "parameters": data.get("parameters", ""),
    }


def validate_name(name):
    name = str(name or "").strip()
    if not name or len(name) > 120 or not NAME_RE.match(name):
        raise ValueError(f"'{name}' is not a valid Ollama model name (e.g. 'qwen3:8b' or 'qwen3:30b-a3b-q4_K_M').")
    return name


def pull(name, cancel, on_abort, on_progress):
    """Stream an Ollama pull. on_progress(text) gets throttled human-readable lines."""
    name = validate_name(name)
    req = urllib.request.Request(OLLAMA_URL + "/api/pull", data=json.dumps({"model": name, "stream": True}).encode(),
                                 headers={"Content-Type": "application/json"})
    resp = urllib.request.urlopen(req, timeout=3600)
    on_abort(lambda: _abort_http_response(resp))
    last_status, last_pct, total_bytes = "", {}, 0
    try:
        for raw in resp:
            if cancel.is_set():
                raise Cancelled()
            line = raw.decode("utf-8", "replace").strip()
            if not line:
                continue
            ev = json.loads(line)
            if ev.get("error"):
                raise RuntimeError(ev["error"])
            status = ev.get("status", "")
            total, done = ev.get("total"), ev.get("completed")
            if total and done is not None:
                dg = ev.get("digest", status)[-12:]
                pct = int(done * 100 / max(1, total))
                if pct - last_pct.get(dg, -10) >= 10 or pct == 100:
                    last_pct[dg] = pct
                    total_bytes = max(total_bytes, total)
                    on_progress(f"{status[:40]}: {pct}% ({done / 1e9:.2f} / {total / 1e9:.2f} GB)\n")
            elif status and status != last_status:
                last_status = status
                on_progress(status + "\n")
    except (OSError, ValueError):
        if cancel.is_set():
            raise Cancelled()
        raise
    finally:
        on_abort(None)
        try:
            resp.close()
        except Exception:
            pass
    return {"model": name, "size_gb": round(total_bytes / 1e9, 2)}


def create_variant(base, name, params=None, system=""):
    """Create an optimized copy of an installed model with fixed runtime parameters."""
    base, name = validate_name(base), validate_name(name)
    clean = {}
    for k, v in (params or {}).items():
        if k in OPT_PARAMS and v is not None and v != "":
            try:
                clean[k] = OPT_PARAMS[k](v)
            except (TypeError, ValueError):
                raise ValueError(f"Parameter {k} must be a number.")
    if "num_ctx" in clean and not (512 <= clean["num_ctx"] <= 1048576):
        raise ValueError("num_ctx must be between 512 and 1048576.")
    if "num_gpu" in clean and not (0 <= clean["num_gpu"] <= 999):
        raise ValueError("num_gpu (layers on the GPU) must be between 0 and 999.")
    body = {"model": name, "from": base, "parameters": clean, "stream": False}
    if system:
        body["system"] = str(system)[:4000]
    res = _ollama_json("/api/create", body, timeout=600)
    if isinstance(res, dict) and res.get("error"):
        raise RuntimeError(res["error"])
    return {"model": name, "from": base, "parameters": clean}


def tree_layout(nodes, edges):
    """Give architecture nodes canvas positions: one row per depth, centred."""
    kids, has_parent = {}, set()
    for e in edges:
        kids.setdefault(e["from"], []).append(e["to"])
        has_parent.add(e["to"])
    roots = [n["id"] for n in nodes if n["id"] not in has_parent] or [nodes[0]["id"]]
    depth, order = {}, [(roots[0], 0)]
    while order:
        nid, d = order.pop(0)
        if nid in depth:
            continue
        depth[nid] = d
        order.extend((c, d + 1) for c in kids.get(nid, []))
    rows = {}
    for n in nodes:
        rows.setdefault(depth.get(n["id"], 0), []).append(n)
    for d, row in rows.items():
        width = 220
        start = 420 - (len(row) - 1) * width / 2
        for i, n in enumerate(row):
            n["x"], n["y"] = int(max(20, start + i * width)), 40 + d * 170
    return nodes
