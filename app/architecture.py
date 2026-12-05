"""
Custom agent tree architectures for evening213 local.

Stored as one JSON file per architecture in:
    %APPDATA%/evenining213-local/architectures/<id>.json

Hard Rule enforced server-side:
- Cloud models (Claude, ChatGPT, Gemini) may orchestrate local models AND each other,
  and may sit at the leaves when their parent is also a cloud model.
- Open-weight / local models may orchestrate local models only: a local node can
  never be the parent of a cloud node.
- The graph must be a valid single-root tree (one top node, every other node
  has exactly one parent, no cycles, no disconnected subgraphs).
"""
import json
import os
import re
import time
import uuid
from pathlib import Path

from providers import split_model

CLOUD_PROVIDERS = {"anthropic", "openai", "gemini", "e213"}

PROVIDER_LABELS = {
    "anthropic": "Claude",
    "openai": "ChatGPT",
    "gemini": "Gemini",
    "e213": "evening213 cloud",
    "ollama": "Local",
}


def provider_label(prov):
    return PROVIDER_LABELS.get(prov, prov)


def is_cloud_model(model_ref):
    prov, _ = split_model(str(model_ref or ""))
    return prov in CLOUD_PROVIDERS


def sanitize_arch_id(raw_id):
    clean = re.sub(r"[^a-zA-Z0-9_-]", "", str(raw_id or "")).strip()[:48]
    return clean or ("arch_" + uuid.uuid4().hex[:8])


def _read_json(path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        return default


def _write_json(path, data):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    tmp = Path(str(path) + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def normalize_architecture(arch):
    raw = arch if isinstance(arch, dict) else {}
    aid = sanitize_arch_id(raw.get("id"))
    name = str(raw.get("name") or "Untitled architecture").strip()[:80] or "Untitled architecture"
    nodes = []
    seen_ids = set()
    for n in raw.get("nodes") or []:
        if not isinstance(n, dict):
            continue
        nid = re.sub(r"[^a-zA-Z0-9_-]", "", str(n.get("id") or "")).strip()[:40]
        if not nid or nid in seen_ids:
            nid = "n" + uuid.uuid4().hex[:6]
        seen_ids.add(nid)
        label = str(n.get("label") or nid).strip()[:40] or nid
        model = migrate_model_ref(str(n.get("model") or "").strip())
        try:
            x = int(round(float(n.get("x", 120))))
            y = int(round(float(n.get("y", 80))))
        except (TypeError, ValueError):
            x, y = 120, 80
        nodes.append({"id": nid, "label": label, "model": model, "x": x, "y": y})

    edges = []
    seen_edges = set()
    for e in raw.get("edges") or []:
        if not isinstance(e, dict):
            continue
        src = str(e.get("from") or "").strip()
        dst = str(e.get("to") or "").strip()
        if not src or not dst:
            continue
        key = (src, dst)
        if key in seen_edges:
            continue
        seen_edges.add(key)
        edges.append({"from": src, "to": dst})

    return {
        "id": aid,
        "name": name,
        "nodes": nodes,
        "edges": edges,
        "updated": raw.get("updated") or time.time(),
    }


def validate_architecture(arch, available_models=None, accounts=None):
    """
    Validate an architecture tree and enforce the Hard Rule.

    Returns dict:
        valid: bool
        errors: list[str]
        node_errors: dict[node_id, str]
        root_id: str | None
        children_map: dict[node_id, list[str]]
        parent_map: dict[node_id, str]
        nodes_by_id: dict[node_id, dict]
    """
    norm = normalize_architecture(arch)
    nodes = norm["nodes"]
    edges = norm["edges"]
    errors = []
    node_errors = {}

    def mark(nid, reason):
        if nid not in node_errors:
            node_errors[nid] = reason
        if reason not in errors:
            errors.append(reason)

    if not nodes:
        return {
            "valid": False,
            "errors": ["Add at least one model node to the canvas."],
            "node_errors": {},
            "root_id": None,
            "children_map": {},
            "parent_map": {},
            "nodes_by_id": {},
        }

    nodes_by_id = {n["id"]: n for n in nodes}
    children_map = {n["id"]: [] for n in nodes}
    in_edges = {n["id"]: [] for n in nodes}
    parent_map = {}

    for e in edges:
        src, dst = e["from"], e["to"]
        if src not in nodes_by_id or dst not in nodes_by_id:
            errors.append(f"Connection references a missing node ({src} -> {dst}).")
            continue
        if src == dst:
            mark(src, f"'{nodes_by_id[src]['label']}' cannot connect to itself.")
            continue
        children_map[src].append(dst)
        in_edges[dst].append(src)

    # Check single parent per non-root node
    for nid, parents in in_edges.items():
        if len(parents) > 1:
            mark(nid, f"'{nodes_by_id[nid]['label']}' has {len(parents)} parents; a tree node can have only one.")
        elif len(parents) == 1:
            parent_map[nid] = parents[0]

    # Check unique sibling labels under the same parent
    for pid, kids in children_map.items():
        seen_labels = {}
        for cid in kids:
            lbl = nodes_by_id[cid]["label"].strip().lower()
            if lbl in seen_labels:
                mark(cid, f"Duplicate child name '{nodes_by_id[cid]['label']}' under '{nodes_by_id[pid]['label']}'.")
            seen_labels[lbl] = cid

    # Check single root
    roots = [nid for nid, ps in in_edges.items() if len(ps) == 0]
    root_id = None
    if len(roots) == 0:
        errors.append("The graph has a cycle and no top node.")
        for n in nodes:
            mark(n["id"], "Part of a cycle with no top node.")
    elif len(roots) > 1:
        names = ", ".join(nodes_by_id[r]["label"] for r in roots)
        errors.append(f"There must be exactly one top node (found {len(roots)}: {names}).")
        for r in roots:
            mark(r, "Multiple top nodes; connect under one chief.")
        root_id = roots[0]
    else:
        root_id = roots[0]

    # Check full reachability & absence of disconnected cycles via DFS
    if root_id is not None:
        visited = set()
        stack = [root_id]
        while stack:
            cur = stack.pop()
            if cur in visited:
                mark(cur, f"Cycle detected involving '{nodes_by_id[cur]['label']}'.")
                continue
            visited.add(cur)
            for ch in children_map.get(cur, []):
                stack.append(ch)
        for nid in nodes_by_id:
            if nid not in visited:
                mark(nid, f"'{nodes_by_id[nid]['label']}' is disconnected or in a cycle.")

    # Build known-model lookup if available_models was supplied
    known_refs = None
    if available_models is not None:
        known_refs = set()
        for prov, info in (available_models or {}).items():
            for m in (info or {}).get("models") or []:
                mid = m.get("id") if isinstance(m, dict) else str(m)
                if mid:
                    known_refs.add(f"{prov}:{mid}")

    # Validate each node's model, provider connection, and THE HARD RULE
    for n in nodes:
        nid = n["id"]
        ref = n["model"]
        lbl = n["label"]
        if not ref:
            mark(nid, f"'{lbl}' has no model selected.")
            continue
        prov, _ = split_model(ref)
        cloud = prov in CLOUD_PROVIDERS

        # HARD RULE: only Claude / ChatGPT / Gemini may orchestrate a cloud model; local models never sit above one.
        pid = parent_map.get(nid)
        if cloud and pid and not is_cloud_model(nodes_by_id[pid]["model"]) and nodes_by_id[pid]["model"]:
            who = provider_label(prov)
            plbl = nodes_by_id[pid]["label"]
            mark(nid, f"{who} node '{lbl}' cannot be orchestrated by the local model '{plbl}'. "
                      "Only Claude, ChatGPT or Gemini can lead a cloud model.")

        # Cloud account connection check
        if cloud and accounts is not None:
            if not (accounts.get(prov) or {}).get("connected"):
                who = provider_label(prov)
                mark(nid, f"{who} is not connected. Connect your subscription or API key in Accounts to use '{lbl}'.")

        # Model existence check (only fail if that provider returned a list without error)
        if known_refs is not None and available_models is not None:
            pinfo = available_models.get(prov) or {}
            if pinfo.get("connected") and not pinfo.get("error"):
                norm_ref = f"{prov}:{split_model(ref)[1]}"
                if norm_ref not in known_refs:
                    mark(nid, f"Model '{norm_ref}' on '{lbl}' is not available.")

    return {
        "valid": len(errors) == 0 and len(node_errors) == 0,
        "errors": errors,
        "node_errors": node_errors,
        "root_id": root_id,
        "children_map": children_map,
        "parent_map": parent_map,
        "nodes_by_id": nodes_by_id,
    }


# Antigravity model names of earlier versions -> the real Antigravity models they stood for.
LEGACY_MODEL_REFS = {
    "gemini:antigravity-pro": "gemini:gemini-4-neon-high",
    "gemini:antigravity-flash": "gemini:gemini-4-neon-medium",
    "gemini:antigravity-flash-lite": "gemini:gemini-4-carbon-low",
}


def migrate_model_ref(ref):
    return LEGACY_MODEL_REFS.get(ref, ref)


class ArchitectureStore:
    def __init__(self, arch_dir):
        self.dir = Path(arch_dir)
        self.dir.mkdir(parents=True, exist_ok=True)

    def _path(self, aid):
        return self.dir / f"{sanitize_arch_id(aid)}.json"

    def list(self):
        items = []
        for p in sorted(self.dir.glob("*.json"), key=lambda x: x.stat().st_mtime, reverse=True):
            d = _read_json(p, None)
            if isinstance(d, dict) and d.get("id"):
                items.append(normalize_architecture(d))
        return items

    def get(self, aid):
        if not aid:
            return None
        p = self._path(aid)
        if not p.exists():
            return None
        d = _read_json(p, None)
        return normalize_architecture(d) if isinstance(d, dict) else None

    def save(self, arch):
        norm = normalize_architecture(arch)
        norm["updated"] = time.time()
        _write_json(self._path(norm["id"]), norm)
        return norm

    def delete(self, aid):
        p = self._path(aid)
        if p.exists():
            p.unlink()
            return True
        return False
