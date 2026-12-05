"""
Integrated OpenSwarm runtime for evening213 local.
Provides a per-session append-only Swarm Board (`board.jsonl`), Task Lease
ledger, per-agent liveness/action tracking, live nudge queue, and deterministic
zero-token Watchdog scans.
"""
import hashlib
import json
import os
import re
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path

from swarm_watchdog import (
    DEFAULT_WATCHDOG_CONFIG,
    DETECTOR_CATALOG,
    classify_failure,
    compute_health,
    run_detectors,
)

_MENTION_RE = re.compile(r"(?<![\w.-])@([a-zA-Z0-9_-]{1,32})\b")


def _atomic_write(path, data):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    tmp = Path(str(path) + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def _read_json(path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        return default


def _args_hash(args):
    try:
        raw = json.dumps(args or {}, sort_keys=True, ensure_ascii=False)
    except Exception:
        raw = str(args)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12]


class SwarmRuntime:
    def __init__(self, base_dir, session_id, bus=None, config=None):
        self.dir = Path(base_dir) / session_id
        self.dir.mkdir(parents=True, exist_ok=True)
        self.board_path = self.dir / "board.jsonl"
        self.leases_path = self.dir / "leases.json"
        self.incidents_path = self.dir / "incidents.json"
        self.bus = bus
        self.config = {**DEFAULT_WATCHDOG_CONFIG, **(config or {})}
        self.lock = threading.RLock()

        self.messages = self._load_board()
        self.leases = _read_json(self.leases_path, [])
        self.incidents = _read_json(self.incidents_path, [])
        self.agents = {}
        self.nudges = {}  # agent_id -> [str]
        self.wait_graph = []
        self.cycles = []
        self.scan_count = 0
        self.last_scan_at = 0.0
        self.trigger_totals = {d["id"]: 0 for d in DETECTOR_CATALOG}

    def _load_board(self):
        if not self.board_path.exists():
            return []
        out = []
        for line in self.board_path.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
                if isinstance(rec, dict) and "seq" in rec:
                    out.append(rec)
            except ValueError:
                pass
        return out

    def _emit_summary(self, kind="update"):
        if self.bus is not None:
            self.bus.emit("swarm_update", kind=kind, summary=self.summary())

    def register_agent(self, agent_id, name, role, model, parent="", node_id="", status="idle"):
        now = time.time()
        with self.lock:
            rec = self.agents.get(agent_id)
            if rec is None:
                rec = {
                    "id": agent_id, "name": name, "role": role, "model": model,
                    "parent": parent, "node_id": node_id or agent_id,
                    "status": status, "activity": "", "steps": 0,
                    "tool_calls": 0, "tokens": 0, "tps": 0.0,
                    "started_at": now, "last_heartbeat": now, "last_activity": now,
                    "failure": None, "recent_actions": [], "waiting_on": [],
                }
                self.agents[agent_id] = rec
            else:
                rec["name"] = name
                rec["role"] = role
                rec["model"] = model
                if parent:
                    rec["parent"] = parent
                if node_id:
                    rec["node_id"] = node_id
                rec["status"] = status
                rec["last_activity"] = now
            return dict(rec)

    def set_status(self, agent_id, status, activity=None, now=None):
        t = time.time() if now is None else now
        with self.lock:
            rec = self.agents.get(agent_id)
            if not rec:
                return
            rec["status"] = status
            rec["last_heartbeat"] = t
            rec["last_activity"] = t
            if activity is not None:
                rec["activity"] = activity
            if status == "working":
                rec["failure"] = None

    def heartbeat(self, agent_id, activity="", step_delta=0, tool=None, target="", args=None, outcome="ok", now=None):
        t = time.time() if now is None else now
        with self.lock:
            rec = self.agents.get(agent_id)
            if not rec:
                return
            rec["last_heartbeat"] = t
            rec["last_activity"] = t
            if activity:
                rec["activity"] = activity[:140]
            if step_delta:
                rec["steps"] = int(rec.get("steps", 0)) + int(step_delta)
            if tool:
                rec["tool_calls"] = int(rec.get("tool_calls", 0)) + 1
                rec["recent_actions"].append({
                    "tool": tool, "target": str(target or "")[:120],
                    "args_hash": _args_hash(args), "outcome": outcome, "at": t,
                })
                if len(rec["recent_actions"]) > 30:
                    rec["recent_actions"] = rec["recent_actions"][-30:]
            # Renew open leases owned by this agent
            changed = False
            for l in self.leases:
                if l["owner"] == agent_id and l["state"] in ("assigned", "working", "verifying"):
                    l["state"] = "working"
                    l["last_heartbeat_at"] = t
                    l["lease_expires_at"] = t + float(l.get("lease_ttl_s", self.config["default_lease_ttl_s"]))
                    if tool:
                        l["tool_count"] = int(l.get("tool_count", 0)) + 1
                    changed = True
            if changed:
                _atomic_write(self.leases_path, self.leases)

    def record_stats(self, agent_id, tokens=0, tps=0.0):
        with self.lock:
            rec = self.agents.get(agent_id)
            if not rec:
                return
            rec["tokens"] = int(rec.get("tokens", 0)) + int(tokens or 0)
            if tps:
                rec["tps"] = float(tps)

    def record_failure(self, agent_id, text, now=None):
        t = time.time() if now is None else now
        with self.lock:
            rec = self.agents.get(agent_id)
            if rec:
                kind = classify_failure(text)
                rec["failure"] = {"kind": kind, "text": str(text)[:400], "at": t}
                rec["status"] = "error"
                rec["activity"] = f"{kind}: {str(text)[:80]}"
        self.scan(now=t)

    def set_waiting_on(self, agent_id, peers):
        with self.lock:
            rec = self.agents.get(agent_id)
            if rec:
                rec["waiting_on"] = list(peers or [])

    def _extract_mentions(self, text):
        found = []
        raw_tokens = _MENTION_RE.findall(str(text or ""))
        name_to_id = {}
        for aid, a in self.agents.items():
            name_to_id[aid.lower()] = aid
            name_to_id[a["name"].lower().replace(" ", "-")] = aid
            name_to_id[a["name"].lower()] = aid
        is_all = False
        for tok in raw_tokens:
            low = tok.lower()
            if low == "all":
                is_all = True
            elif low in name_to_id and name_to_id[low] not in found:
                found.append(name_to_id[low])
        return found, is_all

    def post(self, agent_id, text, channel="main", agent_name=None, meta=None, now=None):
        t = time.time() if now is None else now
        with self.lock:
            seq = (self.messages[-1]["seq"] + 1) if self.messages else 1
            mentions, is_all = self._extract_mentions(text)
            a = self.agents.get(agent_id)
            rec = {
                "seq": seq,
                "agent": agent_id,
                "agent_name": agent_name or (a["name"] if a else agent_id),
                "channel": (channel or "main").strip().lower() or "main",
                "text": str(text or "").strip(),
                "mentions": mentions,
                "all": is_all,
                "ts": t,
                "time": datetime.fromtimestamp(t).strftime("%H:%M:%S"),
                "meta": meta or {},
            }
            self.messages.append(rec)
            with self.board_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
            if a:
                a["last_activity"] = t
            # Deliver real @mentions (and @all) into live peer agent inboxes
            kind = (meta or {}).get("kind", "")
            if kind not in ("task", "nudge", "watchdog", "brief"):
                targets = list(self.agents.keys()) if is_all else list(mentions)
                for tid in targets:
                    if tid == agent_id:
                        continue
                    peer = self.agents.get(tid)
                    if peer and peer.get("status") in ("working", "waiting"):
                        self.nudges.setdefault(tid, []).append(
                            f"[Swarm Board #{seq} from {rec['agent_name']} in #{rec['channel']}]: {rec['text']}"
                        )
        self._emit_summary("message")
        return rec

    def read_board(self, since=0, channel=None, limit=40):
        with self.lock:
            items = [m for m in self.messages if m["seq"] > int(since or 0)]
            if channel and channel != "*":
                items = [m for m in items if m.get("channel") == channel]
            return items[-int(limit or 40):]

    def open_lease(self, owner, owner_name, parent, title, model, channel="main", node_id="", now=None):
        t = time.time() if now is None else now
        ttl = float(self.config["default_lease_ttl_s"])
        lid = "lease_" + uuid.uuid4().hex[:8]
        with self.lock:
            msg = self.post(
                parent,
                f"@{owner_name} [task:{lid}] {title}",
                channel=channel,
                meta={"kind": "task", "lease_id": lid},
                now=t,
            )
            lease = {
                "id": lid, "title": str(title)[:120], "owner": owner, "owner_name": owner_name,
                "parent": parent, "node_id": node_id or owner, "model": model, "channel": channel,
                "state": "working", "seq": msg["seq"], "created_at": t, "updated_at": t,
                "last_heartbeat_at": t, "lease_ttl_s": ttl, "lease_expires_at": t + ttl,
                "tool_count": 0, "blocked_on": [], "summary": "",
            }
            self.leases.append(lease)
            _atomic_write(self.leases_path, self.leases)
        self._emit_summary("lease")
        return lease

    def close_lease(self, lease_id, state="done", summary="", blocked_on=None, now=None):
        t = time.time() if now is None else now
        with self.lock:
            lease = next((l for l in self.leases if l["id"] == lease_id), None)
            if not lease:
                return None
            lease["state"] = state
            lease["updated_at"] = t
            lease["summary"] = str(summary or "")[:300]
            if blocked_on is not None:
                lease["blocked_on"] = list(blocked_on)
            _atomic_write(self.leases_path, self.leases)
            parent_rec = self.agents.get(lease["parent"])
            parent_tag = f"@{parent_rec['name']}" if parent_rec else "@main"
            tag = "[done]" if state == "done" else ("[blocked]" if state == "blocked" else "[failed]")
            self.post(
                lease["owner"],
                f"{parent_tag} {tag} [{lease['title']}] {lease['summary'] or state}",
                channel=lease.get("channel", "main"),
                meta={"kind": state, "lease_id": lease_id},
                now=t,
            )
        self._emit_summary("lease")
        return lease

    def queue_nudge(self, agent_id, text, actor="operator"):
        with self.lock:
            a = self.agents.get(agent_id)
            target_name = a["name"] if a else agent_id
            msg_text = str(text or f"@{target_name} status check: report progress or change approach if stuck.").strip()
            self.nudges.setdefault(agent_id, []).append(msg_text)
        return self.post(actor, msg_text, meta={"kind": "nudge", "target": agent_id})

    def pop_nudges(self, agent_id):
        with self.lock:
            items = self.nudges.pop(agent_id, [])
            return items

    def resolve_incident(self, inc_id, reason="manual_resolve", now=None):
        t = time.time() if now is None else now
        with self.lock:
            inc = next((i for i in self.incidents if i["id"] == inc_id and i["status"] != "resolved"), None)
            if not inc:
                return None
            inc["status"] = "resolved"
            inc["resolved_at"] = t
            inc["resolved_reason"] = reason
            inc["updated_at"] = t
            _atomic_write(self.incidents_path, self.incidents)
        self._emit_summary("watchdog")
        return dict(inc)

    def scan(self, now=None):
        t = time.time() if now is None else now
        with self.lock:
            self.scan_count += 1
            self.last_scan_at = t
            agents = list(self.agents.values())
            findings, wait_edges, cycles = run_detectors(agents, self.leases, self.messages, self.config, t)
            self.wait_graph = wait_edges
            self.cycles = cycles

            active_fps = set()
            opened, resolved, nudged = [], [], []
            dirty = False

            for f in findings:
                fp = f["fingerprint"]
                if fp in active_fps:
                    continue
                active_fps.add(fp)
                inc = next((i for i in self.incidents if i["fingerprint"] == fp and i["status"] != "resolved"), None)
                if inc is None:
                    inc = {
                        "id": "inc_" + uuid.uuid4().hex[:8], "fingerprint": fp,
                        "kind": f["kind"], "severity": f["severity"], "status": "open",
                        "agent": f["agent"], "agent_name": f["agent_name"],
                        "title": f["title"], "detail": f["detail"], "suggested": f["suggested"],
                        "seq_refs": list(f["seq_refs"]), "detected_at": t, "updated_at": t,
                        "last_notified_at": 0.0, "nudge_count": 0,
                    }
                    self.incidents.append(inc)
                    opened.append(inc)
                    self.trigger_totals[f["detector"]] = self.trigger_totals.get(f["detector"], 0) + 1
                    dirty = True
                else:
                    inc["detail"] = f["detail"]
                    inc["updated_at"] = t

                # Auto-nudge recoverable stuck agents with cooldown
                cd_ok = inc["last_notified_at"] == 0 or (t - inc["last_notified_at"]) >= self.config["nudge_cooldown_s"]
                if (self.config["auto_nudge"] and inc["kind"] in ("zombie", "thrashing", "lease_expired", "unanswered_mention")
                        and inc["nudge_count"] < self.config["max_auto_nudges"] and cd_ok):
                    nudge_msg = f"@{inc['agent_name']} [watchdog:{inc['kind']}] {inc['title']}. {inc['suggested']}."
                    self.nudges.setdefault(inc["agent"], []).append(nudge_msg)
                    self.post("watchdog", nudge_msg, meta={"kind": "watchdog", "incident_id": inc["id"]}, now=t)
                    inc["nudge_count"] += 1
                    inc["status"] = "nudged"
                    inc["last_notified_at"] = t
                    nudged.append(inc)
                    dirty = True

            for inc in self.incidents:
                if inc["status"] != "resolved" and inc["fingerprint"] not in active_fps:
                    inc["status"] = "resolved"
                    inc["resolved_at"] = t
                    inc["resolved_reason"] = "condition_cleared"
                    inc["updated_at"] = t
                    resolved.append(inc)
                    dirty = True

            if len(self.incidents) > 150:
                self.incidents = self.incidents[-150:]
                dirty = True
            if dirty:
                _atomic_write(self.incidents_path, self.incidents)

        if opened or resolved or nudged:
            self._emit_summary("watchdog")
        return {"opened": opened, "resolved": resolved, "nudged": nudged, "cycles": cycles}

    def summary(self):
        with self.lock:
            open_inc = [i for i in self.incidents if i["status"] != "resolved"]
            open_leases = [l for l in self.leases if l["state"] in ("assigned", "working", "verifying", "blocked")]
            return {
                "head": self.messages[-1]["seq"] if self.messages else 0,
                "open_incidents": len(open_inc),
                "open_leases": len(open_leases),
                "scan_count": self.scan_count,
                "cycles": len(self.cycles),
            }

    def snapshot(self):
        now = time.time()
        with self.lock:
            open_inc = [i for i in self.incidents if i["status"] != "resolved"]
            members = []
            for a in self.agents.values():
                health, reason = compute_health(a, open_inc, self.config, now)
                members.append({
                    "id": a["id"], "name": a["name"], "role": a["role"], "model": a["model"],
                    "parent": a["parent"], "node_id": a["node_id"], "status": a["status"],
                    "activity": a["activity"], "steps": a["steps"],
                    "tool_calls": a.get("tool_calls", 0), "tokens": a.get("tokens", 0), "tps": a.get("tps", 0.0),
                    "health": health, "health_reason": reason,
                    "last_heartbeat": a["last_heartbeat"],
                })
            detectors = [{
                "id": d["id"], "name": d["name"], "blind_spot": d["blind_spot"],
                "open": sum(1 for i in open_inc if i["kind"] in d["kinds"]),
                "triggered": self.trigger_totals.get(d["id"], 0),
            } for d in DETECTOR_CATALOG]
            return {
                "now": now,
                "summary": self.summary(),
                "members": members,
                "messages": self.messages[-200:],
                "leases": self.leases[-100:],
                "incidents": self.incidents[-100:],
                "detectors": detectors,
                "wait_graph": list(self.wait_graph),
                "cycles": list(self.cycles),
                "scan_count": self.scan_count,
                "last_scan_at": self.last_scan_at,
            }
