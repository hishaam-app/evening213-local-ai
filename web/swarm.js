/* evening213 local — Integrated OpenSwarm View (Part 1: Board & Leases) */
(function (global) {
  "use strict";

  const esc = s => String(s ?? "").replace(/[&<>"]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));

  const W = {
    host: null,
    tab: "board",
    snap: null,
    channel: "*",
    query: "",
    rafId: 0,
    tick: 0,
    inited: false,
  };

  function formatMsgText(text) {
    let h = esc(text);
    h = h.replace(/(^|[\s(])(@[a-zA-Z0-9_-]+)/g, '$1<span class="sb-mention">$2</span>');
    h = h.replace(/(\[done\])/gi, '<span class="sw-tag ok">$1</span>');
    h = h.replace(/(\[blocked\]|\[failed\]|\[watchdog:[a-z_]+\])/gi, '<span class="sw-tag bad">$1</span>');
    return h;
  }

  function tagClass(state) {
    if (["healthy", "done", "ok", "resolved"].includes(state)) return "ok";
    if (["waiting", "warn_stale", "warn", "nudged", "assigned", "blocked"].includes(state)) return "warn";
    if (["quota", "error", "zombie", "thrashing", "deadlock", "lease_expired", "premature_park", "failed", "critical"].includes(state)) return "bad";
    return "";
  }

  function renderMetrics() {
    const el = document.getElementById("swarmMetrics");
    if (!el || !W.snap) return;
    const sum = W.snap.summary || {};
    const openInc = sum.open_incidents || 0;
    el.innerHTML = `
      <span>BOARD <b>#${sum.head || 0}</b></span>
      <span>LEASES <b>${sum.open_leases || 0}</b></span>
      <span>WATCHDOG <b class="${openInc ? "bad" : ""}">${openInc} OPEN</b></span>
      <span>SCANS <b>${sum.scan_count || 0}</b></span>`;
  }

  function renderBoard(body) {
    const msgs = W.snap.messages || [];
    const channels = ["main", ...new Set(msgs.map(m => m.channel || "main").filter(c => c !== "main"))];
    const filtered = msgs.filter(m => {
      if (W.channel !== "*" && (m.channel || "main") !== W.channel) return false;
      if (W.query) {
        const hay = `${m.agent_name || m.agent} #${m.channel} #${m.seq} ${m.text}`.toLowerCase();
        if (!hay.includes(W.query.toLowerCase())) return false;
      }
      return true;
    });

    const rows = filtered.length
      ? filtered.map(m => `
          <div class="sb-row ${m.agent === "watchdog" ? "is-wd" : ""}">
            <span class="sb-seq">#${m.seq}</span>
            <div>
              <div class="sb-who">${esc(m.agent_name || m.agent)}</div>
              <div class="sb-chan">#${esc(m.channel || "main")}</div>
            </div>
            <div class="sb-text">${formatMsgText(m.text)}</div>
            <span class="sb-time">${esc(m.time || "")}</span>
          </div>`).join("")
      : `<div class="muted" style="padding:20px 4px;font-size:13px">No Swarm Board messages yet. Start a Team or Custom architecture task, or post a note below.</div>`;

    body.innerHTML = `<div class="swarm-inner">
      <div class="sb-controls">
        <select id="sbChanSel">
          <option value="*" ${W.channel === "*" ? "selected" : ""}>All channels</option>
          ${channels.map(c => `<option value="${esc(c)}" ${W.channel === c ? "selected" : ""}>#${esc(c)}</option>`).join("")}
        </select>
        <input id="sbQuery" type="search" placeholder="Filter messages, @mentions, #seq…" value="${esc(W.query)}" style="flex:1;min-width:180px" />
      </div>
      <div class="sb-stream">${rows}</div>
      <form class="sb-compose" id="sbCompose">
        <input id="sbInput" type="text" placeholder="Post to Swarm Board (e.g. @Builder check the output path)…" autocomplete="off" />
        <button class="btn-primary" type="submit">Post</button>
      </form>
    </div>`;

    body.querySelector("#sbChanSel").addEventListener("change", e => { W.channel = e.target.value; render(); });
    body.querySelector("#sbQuery").addEventListener("input", e => {
      W.query = e.target.value;
      render();
      const q = document.getElementById("sbQuery");
      if (q) { q.focus(); q.setSelectionRange(W.query.length, W.query.length); }
    });
    body.querySelector("#sbCompose").addEventListener("submit", async e => {
      e.preventDefault();
      const inp = body.querySelector("#sbInput");
      const text = inp.value.trim();
      if (!text || !W.host?.api) return;
      inp.value = "";
      const r = await W.host.api("/api/swarm/post", { text, channel: W.channel === "*" ? "main" : W.channel });
      if (r.swarm) { W.snap = r.swarm; render(); }
    });
  }

  function renderLeases(body) {
    const members = W.snap.members || [];
    const leases = (W.snap.leases || []).slice().reverse();
    const now = W.snap.now || (Date.now() / 1000);

    const mRows = members.length
      ? members.map(m => {
          const hbAge = m.status === "working" && m.last_heartbeat ? `${Math.max(0, Math.round(now - m.last_heartbeat))}s ago` : "—";
          const statsLine = [
            `${m.steps || 0} steps`,
            `${m.tool_calls || 0} tools`,
            m.tokens ? `${m.tokens} tok` : "",
            m.tps ? `${m.tps} tok/s` : "",
          ].filter(Boolean).join(" · ");
          return `
          <tr>
            <td><b>${esc(m.name)}</b><div class="sb-chan">${esc(m.role)}</div></td>
            <td style="font:12px var(--mono);color:var(--muted)">${esc(m.model)}</td>
            <td><span class="sw-tag ${tagClass(m.status)}">${esc(m.status)}</span>
                <div class="sb-chan" style="margin-top:2px">hb: ${hbAge}</div></td>
            <td><span class="sw-tag ${tagClass(m.health)}">${esc(m.health)}</span>
                <div style="font-size:12px;color:var(--muted);margin-top:2px">${esc(m.health_reason || m.activity || "")}</div></td>
            <td style="font:12px var(--mono)">${esc(statsLine)}</td>
            <td>
              <button class="btn-ghost" data-nudge-agent="${esc(m.id)}" style="padding:3px 9px;font-size:12px">Nudge / Wake</button>
            </td>
          </tr>`;
        }).join("")
      : `<tr><td colspan="6" class="muted">No agents registered in this session yet.</td></tr>`;

    const lRows = leases.length
      ? leases.map(l => {
          const rem = l.lease_expires_at ? Math.max(0, Math.round(l.lease_expires_at - now)) : 0;
          const ttlLabel = l.state === "done" || l.state === "failed" ? l.state : `${rem}s left`;
          return `<tr>
            <td style="font:11.5px var(--mono);color:var(--muted)">${esc(l.id)}</td>
            <td><b>${esc(l.owner_name || l.owner)}</b><div class="sb-chan">#${esc(l.channel || "main")}</div></td>
            <td>${esc(l.title)}${l.summary ? `<div style="font-size:12px;color:var(--muted);margin-top:2px">${esc(l.summary)}</div>` : ""}</td>
            <td><span class="sw-tag ${tagClass(l.state)}">${esc(l.state)}</span></td>
            <td style="font:12px var(--mono)">${l.tool_count || 0} tools · ${ttlLabel}</td>
          </tr>`;
        }).join("")
      : `<tr><td colspan="5" class="muted">No delegated Task Leases yet.</td></tr>`;

    body.innerHTML = `<div class="swarm-inner">
      <div class="sw-section-title" style="margin-top:0">Agent Health &amp; Liveness</div>
      <table class="sw-table">
        <thead><tr><th>Agent</th><th>Model</th><th>Status</th><th>Watchdog</th><th>Telemetry</th><th>Control</th></tr></thead>
        <tbody>${mRows}</tbody>
      </table>
      <div class="sw-section-title">Task Leases (${leases.length})</div>
      <table class="sw-table">
        <thead><tr><th>Lease</th><th>Owner</th><th>Task</th><th>State</th><th>Telemetry</th></tr></thead>
        <tbody>${lRows}</tbody>
      </table>
    </div>`;

    body.querySelectorAll("[data-nudge-agent]").forEach(btn => {
      btn.addEventListener("click", async () => {
        const aid = btn.dataset.nudgeAgent;
        const msg = prompt("Guidance or nudge for this agent (leave blank for standard status check):", "");
        if (msg === null || !W.host?.api) return;
        const r = await W.host.api("/api/swarm/nudge", { agent: aid, text: msg });
        if (r.swarm) { W.snap = r.swarm; render(); }
      });
    });
  }

  function renderWatchdog(body) {
    const dets = W.snap.detectors || [];
    const incs = W.snap.incidents || [];
    const open = incs.filter(i => i.status !== "resolved");
    const resolved = incs.filter(i => i.status === "resolved").slice(-8).reverse();
    const cycles = W.snap.cycles || [];
    const waitGraph = W.snap.wait_graph || [];

    const detHtml = dets.map(d => `
      <div class="sw-det ${d.open > 0 ? "tripped" : ""}">
        <div class="sw-det-top">
          <b>${esc(d.name)}</b>
          <span class="sw-tag ${d.open > 0 ? "bad" : "ok"}">${d.open > 0 ? d.open + " open" : "clear"}</span>
        </div>
        <div class="sw-det-desc">${esc(d.blind_spot)}</div>
        <div class="sw-det-meta">triggered ${d.triggered}x · zero LLM tokens</div>
      </div>`).join("");

    const incRow = i => `
      <tr>
        <td><span class="sw-tag ${tagClass(i.kind)}">${esc(i.kind)}</span></td>
        <td><span class="sw-tag ${tagClass(i.status)}">${esc(i.status)}</span></td>
        <td><b>${esc(i.agent_name || i.agent)}</b></td>
        <td>
          <div><b>${esc(i.title)}</b></div>
          <div style="font-size:12px;color:var(--muted)">${esc(i.detail)}</div>
          <div style="font:11.5px var(--mono);color:var(--ink-2);margin-top:2px">Next: ${esc(i.suggested)}</div>
        </td>
        <td>
          ${i.status !== "resolved" ? `
            <div style="display:flex;gap:6px">
              <button class="btn-ghost" data-wd-nudge="${esc(i.agent)}" style="padding:3px 8px;font-size:12px">Nudge</button>
              <button class="btn-primary" data-wd-resolve="${esc(i.id)}" style="padding:3px 9px;font-size:12px">Resolve</button>
            </div>` : `<span class="sb-chan">${esc(i.resolved_reason || "resolved")}</span>`}
        </td>
      </tr>`;

    body.innerHTML = `<div class="swarm-inner">
      ${cycles.length ? `<div class="sw-cycle-alert"><b>Deadlock cycles detected:</b> ${cycles.map(c => esc(c.join(" -> ") + " -> " + c[0])).join(" | ")}</div>` : ""}
      <div class="sw-detectors">${detHtml}</div>
      <div class="sw-section-title" style="margin-top:0">Active Incidents (${open.length})</div>
      ${open.length
        ? `<table class="sw-table"><thead><tr><th>Kind</th><th>Status</th><th>Agent</th><th>Diagnosis</th><th>Action</th></tr></thead><tbody>${open.map(incRow).join("")}</tbody></table>`
        : `<div class="muted" style="font-size:13px;padding:6px 0">All deterministic Watchdog checks are clear.</div>`}
      <div class="sw-section-title">Wait-Graph Dependencies (${waitGraph.length})</div>
      ${waitGraph.length
        ? `<div style="display:flex;gap:6px;flex-wrap:wrap">${waitGraph.map(e => `<span class="sw-tag ${e.broken ? "bad" : "warn"}">${esc(e.from)} -&gt; ${esc(e.to)} (${esc(e.reason)}${e.broken ? " · broken" : ""})</span>`).join("")}</div>`
        : `<div class="muted" style="font-size:13px">No active wait-graph dependencies.</div>`}
      ${resolved.length ? `<div class="sw-section-title">Recently Resolved</div><table class="sw-table"><tbody>${resolved.map(incRow).join("")}</tbody></table>` : ""}
    </div>`;

    body.querySelectorAll("[data-wd-resolve]").forEach(b => b.addEventListener("click", async () => {
      const r = await W.host.api("/api/swarm/resolve", { id: b.dataset.wdResolve });
      if (r.swarm) { W.snap = r.swarm; render(); }
    }));
    body.querySelectorAll("[data-wd-nudge]").forEach(b => b.addEventListener("click", async () => {
      const r = await W.host.api("/api/swarm/nudge", { agent: b.dataset.wdNudge, text: "" });
      if (r.swarm) { W.snap = r.swarm; render(); }
    }));
  }

  function drawTopology() {
    const canvas = document.getElementById("swarmTopoCanvas");
    if (!canvas || !W.snap) return;
    const ctx = canvas.getContext("2d");
    const w = canvas.width, h = canvas.height;
    ctx.fillStyle = "#fafbfc";
    ctx.fillRect(0, 0, w, h);

    const members = W.snap.members || [];
    if (!members.length) {
      ctx.fillStyle = "#7a7f8a";
      ctx.font = '13px "IBM Plex Mono", monospace';
      ctx.textAlign = "center";
      ctx.fillText("Start a Team or Custom architecture run to see live agent topology.", w / 2, h / 2);
      return;
    }

    // Compute tree depth for clean top-down architectural layout
    const byId = new Map(members.map(m => [m.id, m]));
    const depthOf = (m, seen = new Set()) => {
      if (!m.parent || !byId.has(m.parent) || seen.has(m.id)) return 0;
      seen.add(m.id);
      return 1 + depthOf(byId.get(m.parent), seen);
    };
    const rows = new Map();
    for (const m of members) {
      const d = depthOf(m);
      if (!rows.has(d)) rows.set(d, []);
      rows.get(d).push(m);
    }

    const pos = new Map();
    const maxD = Math.max(0, ...rows.keys());
    const rowGap = maxD === 0 ? 0 : Math.min(140, (h - 140) / maxD);
    for (const [d, list] of rows) {
      const y = maxD === 0 ? h / 2 : 76 + d * rowGap;
      list.forEach((m, idx) => {
        const x = ((idx + 1) / (list.length + 1)) * w;
        pos.set(m.id, { x, y, m });
      });
    }

    // Draw parent->child tree connectors
    ctx.strokeStyle = "#cfd3dc";
    ctx.lineWidth = 1.4;
    for (const [id, p] of pos) {
      if (p.m.parent && pos.has(p.m.parent)) {
        const par = pos.get(p.m.parent);
        ctx.beginPath();
        ctx.moveTo(par.x, par.y + 20);
        ctx.bezierCurveTo(par.x, (par.y + p.y) / 2, p.x, (par.y + p.y) / 2, p.x, p.y - 20);
        ctx.stroke();
      }
    }

    // Animate pulses ONLY for real messages sent in the last 12 seconds
    const nowSec = Date.now() / 1000;
    const recent = (W.snap.messages || []).filter(m => m.ts && (nowSec - m.ts) <= 12);
    recent.forEach((msg, idx) => {
      const src = pos.get(msg.agent);
      if (!src) return;
      (msg.mentions || []).forEach((tid, j) => {
        const dst = pos.get(tid);
        if (!dst || tid === msg.agent) return;
        const t = ((nowSec - msg.ts) * 0.45 + idx * 0.1 + j * 0.2) % 1;
        const px = src.x + (dst.x - src.x) * t;
        const py = src.y + (dst.y - src.y) * t;
        ctx.fillStyle = "#1f2228";
        ctx.beginPath();
        ctx.arc(px, py, 3, 0, Math.PI * 2);
        ctx.fill();
      });
    });

    // Draw wait-graph edges in red dashed ink
    for (const we of W.snap.wait_graph || []) {
      const a = pos.get(we.from), b = pos.get(we.to);
      if (!a || !b) continue;
      ctx.save();
      ctx.strokeStyle = we.broken ? "#c93b2b" : "#b87d14";
      ctx.setLineDash([4, 4]);
      ctx.lineWidth = 1.6;
      ctx.beginPath();
      ctx.moveTo(a.x, a.y);
      ctx.lineTo(b.x, b.y);
      ctx.stroke();
      ctx.restore();
    }

    // Draw crisp ink node boxes
    for (const [, p] of pos) {
      const m = p.m;
      const bw = 156, bh = 46;
      const bx = p.x - bw / 2, by = p.y - bh / 2;
      ctx.fillStyle = "#ffffff";
      ctx.strokeStyle = m.health === "error" || m.health === "quota" || m.health === "deadlock" ? "#c93b2b"
        : (m.status === "waiting" ? "#b87d14" : (m.status === "working" ? "#1f2228" : "#d4d7df"));
      ctx.lineWidth = m.status === "working" ? 2 : 1.2;
      ctx.beginPath();
      ctx.roundRect(bx, by, bw, bh, 7);
      ctx.fill();
      ctx.stroke();

      ctx.fillStyle = "#1f2228";
      ctx.font = '600 12.5px "Satoshi", sans-serif';
      ctx.textAlign = "center";
      ctx.fillText(m.name.slice(0, 20), p.x, by + 19);

      ctx.fillStyle = "#6c727f";
      ctx.font = '10.5px "IBM Plex Mono", monospace';
      const sub = `${m.status} · ${m.steps || 0} steps${m.tool_calls ? ` · ${m.tool_calls} tools` : ""}`;
      ctx.fillText(sub, p.x, by + 35);
    }
  }

  function renderTopology(body) {
    body.innerHTML = `<div class="swarm-inner">
      <div class="sw-topo-wrap">
        <div class="sw-topo-head">
          <span>LIVE AGENT TOPOLOGY &amp; BOARD SIGNAL FLOW</span>
          <span>Solid: hierarchy · Dashed: wait-graph · Dots: @mentions</span>
        </div>
        <canvas id="swarmTopoCanvas" width="960" height="440"></canvas>
      </div>
    </div>`;
    drawTopology();
  }

  function render() {
    if (!W.snap) return;
    renderMetrics();
    const body = document.getElementById("swarmBody");
    if (!body) return;
    if (W.tab === "board") renderBoard(body);
    else if (W.tab === "leases") renderLeases(body);
    else if (W.tab === "watchdog") renderWatchdog(body);
    else if (W.tab === "topology") renderTopology(body);
  }

  function tickLoop() {
    W.tick++;
    const view = document.getElementById("swarmView");
    if (view && !view.hidden && W.tab === "topology") drawTopology();
    W.rafId = requestAnimationFrame(tickLoop);
  }

  async function refresh() {
    if (!W.host?.api) return;
    const snap = await W.host.api("/api/swarm");
    if (snap && snap.summary) {
      W.snap = snap;
      W.host?.onSwarmSummary?.(snap.summary);
      render();
    }
  }

  function bindEvents() {
    if (W.inited) return;
    W.inited = true;
    document.querySelectorAll("#swarmTabs button").forEach(b => {
      b.addEventListener("click", () => {
        W.tab = b.dataset.stab;
        document.querySelectorAll("#swarmTabs button").forEach(x => x.classList.toggle("on", x.dataset.stab === W.tab));
        render();
      });
    });
    document.getElementById("swarmForceScan").addEventListener("click", async () => {
      const r = await W.host.api("/api/swarm/scan", {});
      if (r.swarm) { W.snap = r.swarm; W.host?.onSwarmSummary?.(r.swarm.summary); render(); }
    });
    tickLoop();
  }

  global.E213Swarm = {
    init(host) { W.host = host; bindEvents(); },
    refresh,
    onSummary(sum) {
      const view = document.getElementById("swarmView");
      if (view && !view.hidden) void refresh();
      else if (sum) W.host?.onSwarmSummary?.(sum);
    },
  };
})(window);
