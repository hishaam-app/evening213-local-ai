"""
Deterministic Zero-Token Watchdog detectors for evening213 local's integrated
OpenSwarm runtime. Pure Python standard library, zero LLM tokens.
"""
import re

DEFAULT_WATCHDOG_CONFIG = {
    "enabled": True,
    "poll_interval_s": 4.0,
    "stale_warn_s": 45.0,
    "zombie_timeout_s": 120.0,
    "default_lease_ttl_s": 240.0,
    "mention_timeout_s": 75.0,
    "thrash_repeat": 3,
    "thrash_window_s": 120.0,
    "nudge_cooldown_s": 45.0,
    "max_auto_nudges": 2,
    "auto_nudge": True,
}

DETECTOR_CATALOG = [
    {"id": "quota_crash", "name": "Quota & Provider Crash", "kinds": ("quota", "error"),
     "blind_spot": "Silent 429 rate-limits, quota exhaustion, or provider errors leaving agents stalled"},
    {"id": "zombie_liveness", "name": "Independent Liveness", "kinds": ("zombie",),
     "blind_spot": "One active sibling masking a working agent that stopped emitting heartbeats"},
    {"id": "loop_thrash", "name": "Loop & Thrash Guard", "kinds": ("thrashing",),
     "blind_spot": "Repeated identical tool calls, A-B-A-B oscillation, or consecutive error loops"},
    {"id": "task_leases", "name": "Task Lease Enforcer", "kinds": ("lease_expired", "premature_park"),
     "blind_spot": "Expired task leases or agents exiting without completing or blocking their lease"},
    {"id": "mention_orphan", "name": "Mention & Orphan Guard", "kinds": ("unanswered_mention", "orphan_result"),
     "blind_spot": "Unanswered @mentions and subchannel [done] posts missing parent notification"},
    {"id": "deadlock_graph", "name": "Wait-Graph Deadlocks", "kinds": ("deadlock",),
     "blind_spot": "Cyclic A <-> B waits and agents blocked on errored or stopped peers"},
]

_QUOTA_RE = re.compile(
    r"\b(429|resource_exhausted|quota\s*(exceeded|exhausted|limit|reached)|rate\s*limit|"
    r"too many requests|overloaded|insufficient_quota|billing)\b",
    re.I,
)
_DONE_RE = re.compile(r"(?:^|\s)\[done\](?:\s|$|[:,.])", re.I)
_RESULT_RE = re.compile(r"\b(finished|completed|all tests pass|ready for review|final report)\b", re.I)


def classify_failure(text):
    return "quota" if _QUOTA_RE.search(str(text or "")) else "error"


def has_done_tag(text):
    return bool(_DONE_RE.search(str(text or "")))


def looks_like_result(text):
    return has_done_tag(text) or bool(_RESULT_RE.search(str(text or "")))


def _sig(action):
    return f"{action.get('tool','')}::{action.get('target','')}::{action.get('args_hash','')}"


def build_wait_graph(agents, leases, now):
    by_id = {a["id"]: a for a in agents}
    by_name = {a["name"].lower(): a["id"] for a in agents}
    edges = []
    seen = set()

    def resolve_peer(ref):
        if ref in by_id:
            return ref
        return by_name.get(str(ref or "").lower(), str(ref or ""))

    def is_broken(tid):
        t = by_id.get(tid)
        if not t:
            return True
        return t.get("status") in ("error", "stopped") or bool(t.get("failure"))

    def add(src, dst, reason, lease_id=""):
        if not src or not dst or src == dst:
            return
        k = (src, dst, reason, lease_id)
        if k in seen:
            return
        seen.add(k)
        edges.append({"from": src, "to": dst, "reason": reason, "lease_id": lease_id, "broken": is_broken(dst)})

    for a in agents:
        if a.get("status") in ("error", "stopped"):
            continue
        for peer in a.get("waiting_on") or []:
            add(a["id"], resolve_peer(peer), "waiting_on")

    for l in leases:
        if l.get("state") in ("done", "failed", "cancelled"):
            continue
        owner = l.get("owner")
        if l.get("state") == "blocked":
            for peer in l.get("blocked_on") or []:
                add(owner, resolve_peer(peer), "blocked_lease", l["id"])
    return edges


def find_cycles(edges):
    adj = {}
    nodes = set()
    for e in edges:
        nodes.add(e["from"])
        nodes.add(e["to"])
        adj.setdefault(e["from"], [])
        if e["to"] not in adj[e["from"]]:
            adj[e["from"]].append(e["to"])

    cycles, seen = [], set()
    for start in sorted(nodes):
        path = [start]
        on_path = {start}

        def dfs(curr):
            for nxt in adj.get(curr, ()):
                if nxt == start and len(path) >= 2:
                    mi = min(range(len(path)), key=lambda i: path[i])
                    rot = path[mi:] + path[:mi]
                    key = "->".join(rot)
                    if key not in seen:
                        seen.add(key)
                        cycles.append(rot)
                elif nxt not in on_path and nxt > start:
                    on_path.add(nxt)
                    path.append(nxt)
                    dfs(nxt)
                    path.pop()
                    on_path.remove(nxt)

        dfs(start)
    return cycles


def run_detectors(agents, leases, messages, config, now):
    cfg = {**DEFAULT_WATCHDOG_CONFIG, **(config or {})}
    by_id = {a["id"]: a for a in agents}
    findings = []

    # 1) Quota & provider errors
    for a in agents:
        fail = a.get("failure")
        if fail:
            kind = fail.get("kind") or classify_failure(fail.get("text", ""))
            findings.append({
                "detector": "quota_crash",
                "fingerprint": f"{kind}:{a['id']}:{int(fail.get('at', 0))}",
                "kind": kind,
                "severity": "critical",
                "agent": a["id"],
                "agent_name": a["name"],
                "title": f"{a['name']} hit provider quota limit" if kind == "quota" else f"{a['name']} stopped on provider error",
                "detail": str(fail.get("text") or "Provider failure"),
                "suggested": "Switch to a local Ollama model or wait for rate limit reset" if kind == "quota" else "Review error log and nudge or restart task",
                "seq_refs": [],
            })

    # 2) Independent liveness (zombie timeout)
    for a in agents:
        if a.get("status") != "working":
            continue
        last_sig = max(a.get("last_heartbeat", 0), a.get("last_activity", 0), a.get("started_at", 0))
        silent = now - last_sig
        if silent >= cfg["zombie_timeout_s"]:
            findings.append({
                "detector": "zombie_liveness",
                "fingerprint": f"zombie:{a['id']}",
                "kind": "zombie",
                "severity": "high",
                "agent": a["id"],
                "agent_name": a["name"],
                "title": f"{a['name']} silent while working ({int(silent)}s)",
                "detail": f"No tokens, tool activity, or heartbeat for {int(silent)}s.",
                "suggested": f"Nudge {a['name']} or stop and inspect stuck command",
                "seq_refs": [],
            })

    # 3) Loop / thrash detector
    rep_thresh = max(2, int(cfg["thrash_repeat"]))
    win = float(cfg["thrash_window_s"])
    for a in agents:
        recent = [x for x in (a.get("recent_actions") or []) if now - x.get("at", 0) <= win]
        if len(recent) < rep_thresh:
            continue
        counts = {}
        max_sig, max_cnt = "", 0
        for act in recent:
            s = _sig(act)
            counts[s] = counts.get(s, 0) + 1
            if counts[s] > max_cnt:
                max_cnt, max_sig = counts[s], s
        osc_len = max(4, rep_thresh + 1)
        oscillating = False
        if len(recent) >= osc_len:
            tail = [_sig(x) for x in recent[-osc_len:]]
            if tail[0] != tail[1] and all(s == tail[i % 2] for i, s in enumerate(tail)):
                oscillating = True
        consec_err = 0
        for act in reversed(recent):
            if act.get("outcome") == "error":
                consec_err += 1
            else:
                break
        if max_cnt >= rep_thresh or oscillating or consec_err >= rep_thresh:
            reason = (f"Repeated identical call '{max_sig}' {max_cnt}x in {int(win)}s" if max_cnt >= rep_thresh
                      else (f"A-B-A-B oscillation over last {osc_len} tool calls" if oscillating
                            else f"{consec_err} consecutive failing tool calls"))
            findings.append({
                "detector": "loop_thrash",
                "fingerprint": f"thrashing:{a['id']}",
                "kind": "thrashing",
                "severity": "high",
                "agent": a["id"],
                "agent_name": a["name"],
                "title": f"{a['name']} is looping / thrashing",
                "detail": reason,
                "suggested": f"Nudge {a['name']} to change approach instead of repeating the same call",
                "seq_refs": [],
            })

    # 4) Task Lease enforcement
    for l in leases:
        st = l.get("state")
        if st not in ("assigned", "working", "verifying"):
            continue
        owner = by_id.get(l.get("owner"))
        if owner and owner.get("status") in ("idle", "done", "stopped") and st in ("assigned", "working"):
            findings.append({
                "detector": "task_leases",
                "fingerprint": f"premature_park:{l['id']}",
                "kind": "premature_park",
                "severity": "high",
                "agent": owner["id"],
                "agent_name": owner["name"],
                "title": f"{owner['name']} stopped while lease '{l['title']}' stayed open",
                "detail": f"Lease {l['id']} is still '{st}' though agent status is '{owner.get('status')}'.",
                "suggested": "Verify output or re-delegate subtask",
                "seq_refs": [l.get("seq", 0)] if l.get("seq") else [],
            })
        exp = l.get("lease_expires_at", 0)
        if exp and now > exp and (not owner or owner.get("status") != "waiting"):
            findings.append({
                "detector": "task_leases",
                "fingerprint": f"lease_expired:{l['id']}",
                "kind": "lease_expired",
                "severity": "high",
                "agent": l.get("owner", ""),
                "agent_name": owner["name"] if owner else l.get("owner", ""),
                "title": f"Task lease expired for '{l['title']}'",
                "detail": f"Exceeded lease TTL by {int(now - exp)}s without completing.",
                "suggested": "Nudge agent for a progress update or stop and split the task",
                "seq_refs": [l.get("seq", 0)] if l.get("seq") else [],
            })

    # 5) Unanswered @mentions & orphan [done] in subchannels
    last_post = {}
    for m in messages:
        last_post[m.get("agent")] = m.get("seq", 0)
    m_to = float(cfg["mention_timeout_s"])
    for m in messages:
        if m.get("agent") == "watchdog" or now - m.get("ts", 0) < m_to:
            continue
        for target in m.get("mentions") or []:
            t = by_id.get(target)
            if not t or target == m.get("agent"):
                continue
            if last_post.get(target, 0) > m.get("seq", 0):
                continue
            if max(t.get("last_heartbeat", 0), t.get("last_activity", 0)) > m.get("ts", 0):
                continue  # it has worked since the mention: that is its answer
            if t.get("status") == "waiting":
                continue  # waiting for the user; nudging it only adds noise
            findings.append({
                "detector": "mention_orphan",
                "fingerprint": f"unanswered_mention:{target}:{m['seq']}",
                "kind": "unanswered_mention",
                "severity": "warn",
                "agent": target,
                "agent_name": t["name"],
                "title": f"{t['name']} left @mention unanswered (#{m['seq']})",
                "detail": f"Mentioned by {m.get('agent_name', m.get('agent'))} at #{m['seq']}.",
                "suggested": f"Nudge {t['name']} to respond",
                "seq_refs": [m["seq"]],
            })
        ch = m.get("channel", "main")
        if ch != "main" and m.get("agent") != "main" and looks_like_result(m.get("text", "")):
            if "main" not in (m.get("mentions") or []) and last_post.get("main", 0) <= m.get("seq", 0):
                findings.append({
                    "detector": "mention_orphan",
                    "fingerprint": f"orphan_result:{m['agent']}:{m['seq']}",
                    "kind": "orphan_result",
                    "severity": "warn",
                    "agent": m["agent"],
                    "agent_name": m.get("agent_name", m["agent"]),
                    "title": f"Orphan result in #{ch} (#{m['seq']})",
                    "detail": f"{m.get('agent_name', m['agent'])} posted completion text without notifying lead.",
                    "suggested": "Review subchannel output on Board",
                    "seq_refs": [m["seq"]],
                })

    # 6) Wait-graph DFS deadlocks & broken handoffs
    wait_edges = build_wait_graph(agents, leases, now)
    cycles = find_cycles(wait_edges)
    for cyc in cycles:
        labels = [by_id[c]["name"] if c in by_id else c for c in cyc]
        findings.append({
            "detector": "deadlock_graph",
            "fingerprint": "deadlock:cycle:" + ",".join(cyc),
            "kind": "deadlock",
            "severity": "critical",
            "agent": cyc[0],
            "agent_name": labels[0],
            "title": "Deadlock cycle: " + " -> ".join(labels + [labels[0]]),
            "detail": "Agents are waiting on each other in a cycle.",
            "suggested": "Stop and re-scope conflicting tasks",
            "seq_refs": [],
        })
    for e in wait_edges:
        if e.get("broken"):
            src_name = by_id[e["from"]]["name"] if e["from"] in by_id else e["from"]
            dst_name = by_id[e["to"]]["name"] if e["to"] in by_id else e["to"]
            findings.append({
                "detector": "deadlock_graph",
                "fingerprint": f"deadlock:broken:{e['from']}:{e['to']}",
                "kind": "deadlock",
                "severity": "critical",
                "agent": e["from"],
                "agent_name": src_name,
                "title": f"Broken wait: {src_name} waiting on unavailable {dst_name}",
                "detail": f"{src_name} is blocked on {dst_name} ({e['reason']}).",
                "suggested": f"Unblock {src_name} or restart {dst_name}",
                "seq_refs": [],
            })

    return findings, wait_edges, cycles


def compute_health(agent_rec, open_incidents, config, now):
    aid = agent_rec["id"]
    mine = [i for i in open_incidents if i.get("agent") == aid]
    for kind in ("quota", "error", "deadlock", "zombie", "thrashing", "lease_expired", "premature_park"):
        hit = next((i for i in mine if i.get("kind") == kind), None)
        if hit:
            return kind, hit["title"]
    st = agent_rec.get("status", "idle")
    if st == "working":
        last_sig = max(agent_rec.get("last_heartbeat", 0), agent_rec.get("last_activity", 0), agent_rec.get("started_at", 0))
        if last_sig and now - last_sig >= float((config or DEFAULT_WATCHDOG_CONFIG).get("stale_warn_s", 45.0)):
            return "warn_stale", f"Silent for {int(now - last_sig)}s"
        return "healthy", agent_rec.get("activity") or "Working"
    if st == "waiting":
        return "waiting", "Waiting for your approval"
    if st == "done":
        return "done", "Completed"
    if st == "error":
        return "error", "Stopped on error"
    return "idle", "Idle"
