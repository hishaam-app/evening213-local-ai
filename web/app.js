/* evening213 local: frontend */
"use strict";
const TOKEN = window.E213_TOKEN;
const $ = s => document.querySelector(s);
const $$ = s => [...document.querySelectorAll(s)];
const S = {
  settings: {}, accounts: {}, models: {}, busy: false, view: "main", page: "chat",
  agents: {}, attachments: [], lastId: 0, sessions: [], current: null, es: null,
  architectures: [], swarmSummary: {},
  modelLoad: { model: "", state: "ready", local: false, ready: true, error: "", started_at: 0, loaded_at: 0, num_ctx: 0 },
  loadTimer: null, readyFlashTimer: null, loadClientStart: 0, prevLoadState: "",
  queue: [], queueSeq: 0, flushing: false,
  rate: { samples: [], total: 0, est: {} },
};

async function api(path, body) {
  const opt = body === undefined ? { headers: { "X-Token": TOKEN } }
    : { method: "POST", headers: { "X-Token": TOKEN, "Content-Type": "application/json" }, body: JSON.stringify(body) };
  const r = await fetch(path, opt);
  return r.json().catch(() => ({}));
}

// ---------------------------------------------------------------- helpers
const esc = s => String(s ?? "").replace(/[&<>"]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
function el(tag, cls, html) { const e = document.createElement(tag); if (cls) e.className = cls; if (html != null) e.innerHTML = html; return e; }
function md(src) {
  const parts = String(src).split(/```/);
  return parts.map((p, i) => {
    if (i % 2) {
      const nl = p.indexOf("\n");
      return `<pre><button class="copy">Copy</button><code>${esc(nl >= 0 ? p.slice(nl + 1) : p)}</code></pre>`;
    }
    let h = esc(p)
      .replace(/`([^`\n]+)`/g, "<code>$1</code>")
      .replace(/\*\*([^*\n]+)\*\*/g, "<b>$1</b>")
      .replace(/(^|[\s(])_([^_\n]+)_(?=[\s).,!?]|$)/g, "$1<i>$2</i>")
      .replace(/\[([^\]]+)\]\((https?:\/\/[^)\s]+)\)/g, '<a href="$2" target="_blank" rel="noopener">$1</a>')
      .replace(/^#{1,6} (.*)$/gm, "<h3>$1</h3>")
      .replace(/^\s*[-*] (.*)$/gm, "<li>$1</li>")
      .replace(/^\s*\d+\. (.*)$/gm, "<li>$1</li>");
    h = h.replace(/(<li>.*<\/li>\n?)+/g, m => `<ul>${m.replace(/\n/g, "")}</ul>`);
    return h.split(/\n{2,}/).map(x => /^<(h3|ul)/.test(x.trim()) ? x : `<p>${x.replace(/\n/g, "<br>")}</p>`).join("");
  }).join("");
}
document.addEventListener("click", e => {
  const b = e.target.closest(".copy"); if (!b) return;
  navigator.clipboard.writeText(b.nextElementSibling.textContent); b.textContent = "Copied"; setTimeout(() => b.textContent = "Copy", 1200);
});
const scroller = $("#scroller");
const nearBottom = () => scroller.scrollHeight - scroller.scrollTop - scroller.clientHeight < 140;
function stick(fn) { const s = nearBottom(); fn(); if (s) scroller.scrollTop = scroller.scrollHeight; }
function shortModel(ref) {
  if (!ref) return "";
  const [p, ...rest] = ref.includes(":") && ["ollama", "anthropic", "gemini", "openai", "e213"].includes(ref.split(":")[0]) ? ref.split(/:(.*)/s) : ["ollama", ref];
  const name = (rest[0] ?? ref).replace(/^[\w-]+\//, "");
  return ({ ollama: "Local", anthropic: "Claude", gemini: "Gemini", openai: "ChatGPT", e213: "evening213" }[p] || p) + " · " + name;
}
const provOf = ref => (ref && ref.includes(":") && ["ollama", "anthropic", "gemini", "openai", "e213"].includes(ref.split(":")[0])) ? ref.split(":")[0] : "ollama";
const normOllama = id => { const s = String(id || "").trim(); return s && !s.includes(":") ? s + ":latest" : s; };

// ---------------------------------------------------------------- agents & logs
function agent(id, info) {
  if (!S.agents[id]) {
    const log = el("div", "agent-log"); log.dataset.agent = id; log.hidden = id !== S.view;
    $("#log").appendChild(log);
    S.agents[id] = { id, info: info || { id, name: id === "main" ? "Main" : id, role: id === "main" ? "main" : "worker", status: "idle" }, log, cur: null, pending: new Set() };
  } else if (info) Object.assign(S.agents[id].info, info);
  return S.agents[id];
}
function setPage(page) {
  S.page = page;
  $("#chatView").hidden = page !== "chat";
  $("#archView").hidden = page !== "arch";
  $("#swarmView").hidden = page !== "swarm";
  $$(".nav-btn").forEach(b => b.classList.toggle("active", b.dataset.view === page));
  updateEmpty();
  if (page === "arch" && window.E213Arch) {
    window.E213Arch.sync({ architectures: S.architectures, models: S.models, accounts: S.accounts, activeId: S.settings.architecture || "" });
  }
  if (page === "swarm" && window.E213Swarm) {
    window.E213Swarm.refresh();
  }
}
$$(".nav-btn").forEach(b => b.addEventListener("click", () => setPage(b.dataset.view)));

function setView(id) {
  S.view = id;
  if (S.page !== "chat") setPage("chat");
  for (const a of Object.values(S.agents)) a.log.hidden = a.id !== id;
  renderAgents(); updateEmpty(); scroller.scrollTop = scroller.scrollHeight;
}
function orderedAgents() {
  const list = Object.values(S.agents);
  const byId = new Map(list.map(a => [a.id, a]));
  const children = new Map();
  const roots = [];
  for (const a of list) {
    const pid = a.info.parent;
    if (pid && byId.has(pid) && pid !== a.id) {
      if (!children.has(pid)) children.set(pid, []);
      children.get(pid).push(a);
    } else roots.push(a);
  }
  const out = [];
  const walk = (node, depth) => {
    out.push({ a: node, depth });
    for (const ch of children.get(node.id) || []) walk(ch, Math.min(3, depth + 1));
  };
  roots.forEach(r => walk(r, 0));
  return out;
}
function renderAgents() {
  const ordered = orderedAgents();
  const team = ordered.length > 1;
  $("#agentsSection").hidden = !team;
  const dot = st => `<i class="sdot ${st || ""}"></i>`;
  $("#agentList").innerHTML = "";
  $("#agentTabs").innerHTML = "";
  for (const { a, depth } of ordered) {
    const isCustom = S.settings.mode === "custom";
    const name = a.id === "main"
      ? (isCustom && a.info.name && a.info.name !== "Main" ? a.info.name : (S.settings.mode === "orchestrate" ? "Lead" : "Main"))
      : a.info.name;
    if (team) {
      const branch = depth > 0 ? `<span class="a-branch">└</span>` : "";
      const it = el("button", `a-item depth-${depth}` + (a.id === S.view ? " active" : ""), `${branch}${dot(a.info.status)}<span>${esc(name)}</span><small>${esc(shortModel(a.info.model).split(" · ")[1] || "")}</small>`);
      it.onclick = () => setView(a.id); $("#agentList").appendChild(it);
      const tab = el("button", "agent-tab" + (a.id === S.view ? " active" : ""), `${dot(a.info.status)}${esc(name)}${a.pending.size ? `<span class="badge">${a.pending.size}</span>` : ""}`);
      tab.onclick = () => setView(a.id); $("#agentTabs").appendChild(tab);
    }
  }
  updateToast();
}
function updateToast() {
  const waiting = Object.values(S.agents).filter(a => a.pending.size && a.id !== S.view);
  const t = $("#pendingToast");
  if (!waiting.length) { t.hidden = true; return; }
  const a = waiting[0];
  t.textContent = `${a.id === "main" ? "Lead" : a.info.name} is waiting for your OK →`;
  t.onclick = () => setView(a.id); t.hidden = false;
}
function updateEmpty() {
  const empty = S.page === "chat" && !agent("main").log.children.length && S.view === "main";
  $("#empty").hidden = !empty; $("#suggestions").hidden = !empty;
  document.querySelector(".main").classList.toggle("is-empty", empty);
}
function updateSwarmBadge(sum) {
  if (!sum) return;
  S.swarmSummary = sum;
  const pill = $("#swarmBadgePill");
  if (!pill) return;
  const open = sum.open_incidents || 0;
  pill.textContent = open > 0 ? `${open}!` : String(sum.head || 0);
  pill.classList.toggle("alert", open > 0);
}
function updateArchIndicators() {
  const count = $("#archCountPill");
  if (count) count.textContent = String(S.architectures.length);
  const chip = $("#activeArchChip");
  const txt = $("#activeArchName");
  if (!chip || !txt) return;
  const isCustom = S.settings.mode === "custom";
  chip.hidden = !isCustom;
  if (isCustom) {
    const cur = S.architectures.find(a => a.id === S.settings.architecture);
    txt.textContent = cur ? cur.name : "Pick architecture";
    chip.classList.toggle("missing", !cur);
  }
}
function add(a, node) { stick(() => a.log.appendChild(node)); if (a.id === "main") updateEmpty(); return node; }

// ---------------------------------------------------------------- events
let renderTimer = {};
function handle(ev) {
  S.lastId = ev.id + 1;
  const a = ev.agent ? agent(ev.agent) : null;
  switch (ev.type) {
    case "reset":
      $("#log").innerHTML = ""; S.agents = {}; S.view = "main"; agent("main");
      setPage("chat");
      $("#title").textContent = ev.session?.title || "New task"; S.current = ev.session?.id;
      window.E213Arch?.clearStatuses();
      renderAgents(); renderSessions(); updateEmpty(); break;
    case "title": $("#title").textContent = ev.title; break;
    case "busy":
      if (ev.busy && !S.busy) { S.rate.samples = []; S.rate.total = 0; S.rate.est = {}; }
      setBusy(ev.busy);
      if (!ev.busy) { Object.values(S.agents).forEach(x => x.cur = null); setTimeout(flushQueue, 120); }
      break;
    case "nudge_fx": window.E213FX?.play(ev); break;
    case "models_changed": loadModels(); break;
    case "update": S.update = ev.update; renderUpdate(); break;
    case "settings": S.settings = ev.settings; applySettings(); break;
    case "accounts": S.accounts = ev.accounts; renderAccounts(); loadModels(); break;
    case "model_load": applyModelLoad(ev, true); break;
    case "sessions": S.sessions = ev.sessions; S.current = ev.current; renderSessions(); break;
    case "architectures":
      S.architectures = ev.architectures || [];
      updateArchIndicators();
      window.E213Arch?.sync({ architectures: S.architectures, activeId: S.settings.architecture || "" });
      break;
    case "swarm_update":
      updateSwarmBadge(ev.summary);
      window.E213Swarm?.onSummary(ev.summary);
      break;
    case "agents":
      ev.agents.forEach(i => {
        agent(i.id, i);
        if (i.node_id) window.E213Arch?.setNodeStatus(i.node_id, i.status, i.id);
      });
      renderAgents(); break;
    case "agent_spawned": {
      agent(ev.agent, ev.info);
      if (ev.node_id || ev.info?.node_id) window.E213Arch?.setNodeStatus(ev.node_id || ev.info.node_id, "working", ev.agent);
      const t = toolCards[ev.tid];
      if (t) { t.team.appendChild(teamCard(ev.info)); t.card.classList.remove("collapsed"); }
      renderAgents(); break;
    }
    case "agent_status": {
      a.info.status = ev.status; renderAgents();
      if (ev.node_id || a.info.node_id) window.E213Arch?.setNodeStatus(ev.node_id || a.info.node_id, ev.status, ev.agent);
      $$(`.team-card[data-agent="${ev.agent}"] .sdot`).forEach(d => d.className = "sdot " + ev.status);
      break;
    }
    case "user": {
      a.cur = null;
      const u = el("div", "msg-user");
      if (ev.from_agent) u.appendChild(el("span", "from", `Task from ${esc(ev.from_agent)}`));
      u.appendChild(document.createTextNode(ev.text));
      if (ev.images?.length) {
        const g = el("div", "imgs");
        ev.images.slice(0, 12).forEach(b => { const i = new Image(); i.src = "data:image/jpeg;base64," + b; g.appendChild(i); });
        u.appendChild(g);
      }
      add(a, u); if (a.id === S.view) scroller.scrollTop = scroller.scrollHeight; break;
    }
    case "vision_start": { const c = block(a); c.vision = el("details", "vision thinking-live", `<summary>Looking at your pictures with ${esc(ev.model)}…</summary><div class="body"></div>`); stick(() => c.box.appendChild(c.vision)); break; }
    case "vision_token": stick(() => a.cur?.vision && (a.cur.vision.querySelector(".body").textContent += ev.text)); break;
    case "vision_done": if (a.cur?.vision) { a.cur.vision.classList.remove("thinking-live"); a.cur.vision.querySelector("summary").textContent = "Picture description"; } break;
    case "assistant_start": { const c = block(a, ev.model); c.text = null; c.raw = ""; c.think = null; S.rate.est[a.id] = 0; break; }
    case "thinking": {
      countTokens(a.id, ev.text);
      const c = block(a);
      if (!c.think) { c.think = el("details", "think thinking-live", `<summary>Thinking</summary><div class="body"></div>`); stick(() => c.box.appendChild(c.think)); }
      stick(() => c.think.querySelector(".body").textContent += ev.text); break;
    }
    case "token": {
      countTokens(a.id, ev.text);
      const c = block(a); doneThinking(c);
      if (!c.text) { c.text = el("div", "text"); stick(() => c.box.appendChild(c.text)); c.raw = ""; }
      c.raw += ev.text;
      const key = a.id;
      if (!renderTimer[key]) renderTimer[key] = setTimeout(() => { renderTimer[key] = null; const cc = a.cur; if (cc?.text) stick(() => cc.text.innerHTML = md(cc.raw)); }, 50);
      break;
    }
    case "stats": {
      const c = block(a); doneThinking(c);
      correctTokens(a.id, ev.tokens);
      const perMin = ev.tps ? Math.round(ev.tps * 60) : 0;
      c.box.appendChild(el("div", "stats", `${ev.tps} tok/s · ${fmtNum(perMin)} tok/min · ${ev.tokens} tokens`));
      break;
    }
    case "tool_request": toolRequest(a, ev); break;
    case "tool_running": {
      const t = toolCards[ev.tid]; if (!t) break;
      if (t.name === "ask_user") break; // the question stays open until the answer arrives (tool_result)
      setToolStatus(t, "running…", "wait"); clearPending(a, ev.tid, t); break;
    }
    case "tool_output": { const t = toolCards[ev.tid]; if (t) stick(() => { t.pre.textContent += ev.text; t.out.hidden = false; t.pre.scrollTop = t.pre.scrollHeight; }); break; }
    case "tool_result": {
      const t = toolCards[ev.tid]; if (!t) break;
      clearPending(a, ev.tid, t);
      setToolStatus(t, ev.denied ? "denied" : ev.ok ? "done" : "failed", ev.ok ? "ok" : "bad");
      if (t.name !== "delegate") { t.pre.textContent = ev.output; t.out.hidden = false; }
      if (["read_file", "list_dir"].includes(t.name) && ev.ok) t.card.classList.add("collapsed");
      break;
    }
    case "error": add(a || agent("main"), el("div", "err", esc(ev.text))); if (a) a.cur = null; break;
    case "note": add(a, el("div", "banner", "↻ " + esc(ev.text))); a.cur = null; break;
    case "stopped":
      Object.values(toolCards).forEach(t => { if (/running|waiting/.test(t.status.textContent)) { setToolStatus(t, "stopped", "bad"); t.approve?.remove(); t.card.classList.remove("pending"); } });
      Object.values(S.agents).forEach(x => { x.pending.clear(); x.cur = null; });
      add(agent(S.view), el("div", "banner" + (ev.hard ? " kill" : ""), ev.hard ? "Emergency kill. Everything stopped and the model was unloaded." : "■ Stopped"));
      renderAgents(); break;
  }
}
function block(a, model) {
  if (!a.cur) {
    const box = el("div", "assistant");
    const m = model || a.info.model || S.settings.model;
    box.appendChild(el("div", "who", `<img src="assets/logo-512.png" alt="">${esc(shortModel(m))}`));
    a.cur = { box, text: null, raw: "", think: null };
    add(a, box);
  }
  return a.cur;
}
function doneThinking(c) { if (c?.think) { c.think.classList.remove("thinking-live"); c.think.querySelector("summary").textContent = "Thought process"; } }

// ---------------------------------------------------------------- tool cards
const toolCards = {};
const TOOL_META = {
  run_command: ["Run", "M4 17l6-6-6-6M12 19h8", a => a.command],
  read_file: ["Read", "M14 3H6a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V9zM14 3v6h6", a => a.path],
  write_file: ["Write", "M12 20h9M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4z", a => a.path],
  edit_file: ["Edit", "M12 20h9M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4z", a => a.path],
  list_dir: ["List", "M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z", a => a.path || "workspace"],
  delegate: ["Delegate", "M17 21v-2a4 4 0 0 0-4-4H5a4 4 0 0 0-4 4v2M9 11a4 4 0 1 0 0-8 4 4 0 0 0 0 8M23 21v-2a4 4 0 0 0-3-3.9M16 3.1a4 4 0 0 1 0 7.8", a => `${(a.tasks || []).length} agent(s)`],
  board_post: ["Swarm Post", "M4 5h16v11H7l-3 3z", a => a.text || ""],
  board_read: ["Swarm Read", "M4 6h16M4 12h16M4 18h10", a => a.channel ? `#${a.channel}` : "board"],
  ask_user: ["Question", "M9.1 9a3 3 0 0 1 5.8 1c0 2-3 3-3 3M12 17h.01", a => a.question || ""],
  system_info: ["System", "M4 5h16v10H4zM8 19h8M12 15v4", () => "hardware & models"],
  model_info: ["Model info", "M12 3l8 4.5v9L12 21l-8-4.5v-9z", a => a.name || ""],
  model_pull: ["Download", "M12 4v12M6 10l6 6 6-6M5 20h14", a => a.name || ""],
  model_optimize: ["Optimize", "M4 6h10M18 6h2M4 12h4M12 12h8M4 18h12M20 18h0M14 4v4M8 10v4M16 16v4", a => `${a.base || ""} → ${a.name || ""}`],
  configure_app: ["Configure", "M12 15a3 3 0 1 0 0-6 3 3 0 0 0 0 6zM19 12h2M3 12h2M12 3v2M12 19v2", a => a.mode || a.model || (a.architecture ? "architecture" : "settings")],
};
function teamCard(info) {
  const b = el("button", "team-card", `<div class="n"><i class="sdot ${info.status || "working"}"></i>${esc(info.name)}</div><div class="t">${esc(info.task || "")}</div>`);
  b.dataset.agent = info.id; b.onclick = () => setView(info.id); return b;
}
function setToolStatus(t, text, cls) { t.status.textContent = text; t.status.className = "status " + (cls || ""); }
function clearPending(a, tid, t) { t.card.classList.remove("pending"); t.approve?.remove(); t.approve = null; if (a.pending.delete(tid)) renderAgents(); }
function toolRequest(a, ev) {
  const c = block(a); doneThinking(c);
  if (c.text && c.raw) c.text.innerHTML = md(c.raw); // flush text streamed right before the tool call
  c.text = null; c.raw = "";
  const [label, icon, sumFn] = TOOL_META[ev.name] || [ev.name, "M12 3v18", () => ""];
  const card = el("div", "tool");
  const head = el("div", "head", `<span class="ico"><svg viewBox="0 0 24 24"><path d="${icon}"/></svg></span><span class="label">${esc(label)}</span><span class="sum">${esc(String(sumFn(ev.args || {}) || "").split("\n")[0])}</span>`);
  const status = el("span", "status " + (ev.needs_approval ? "wait" : ""), ev.needs_approval ? "waiting for you" : "approved");
  head.appendChild(status); head.onclick = () => card.classList.toggle("collapsed");
  card.appendChild(head);
  const body = el("div", "body");
  let team = null;
  if (ev.name === "delegate") { team = el("div", "team"); body.appendChild(team); }
  else if (ev.name === "ask_user") { /* rendered below as a question */ }
  else for (const [k, v] of Object.entries(ev.args || {})) {
    const val = typeof v === "string" ? v : JSON.stringify(v, null, 2);
    body.appendChild(el("div", "k", esc(k.replace("_", " "))));
    const p = el("pre"); p.textContent = val.length > 5000 ? val.slice(0, 5000) + `\n… (${val.length} characters)` : val; body.appendChild(p);
  }
  const out = el("div", "out"); out.hidden = true; out.appendChild(el("div", "k", "output"));
  const pre = el("pre"); out.appendChild(pre); body.appendChild(out); card.appendChild(body);
  const t = { card, status, out, pre, team, name: ev.name, approve: null };
  if (ev.needs_approval) {
    card.classList.add("pending"); a.pending.add(ev.tid);
    const ap = el("div", "approve");
    const fb = el("input"); fb.placeholder = "or tell it what to do instead…";
    const send = d => api("/api/approve", { tid: ev.tid, decision: d, feedback: fb.value });
    const b = (txt, cls, d) => { const x = el("button", cls, txt); x.onclick = () => send(d); return x; };
    ap.append(el("span", "q", "Allow this?"), b("Allow", "btn-primary", "allow"), b(`Always allow ${label.toLowerCase()}`, "btn-ghost", "always"), b("Deny", "btn-ghost btn-deny", "deny"), fb);
    fb.addEventListener("keydown", e => { if (e.key === "Enter") send("deny"); });
    card.appendChild(ap); t.approve = ap;
  }
  if (ev.name === "ask_user") {
    card.classList.add("pending", "question"); a.pending.add(ev.tid);
    setToolStatus(t, "waiting for you", "wait");
    const ap = el("div", "approve ask");
    ap.appendChild(el("span", "q", esc(ev.args?.question || "")));
    const answer = txt => {
      if (!txt.trim()) return;
      api("/api/approve", { tid: ev.tid, decision: "answer", feedback: txt.trim() });
      t.pre.textContent = txt.trim(); t.out.hidden = false;
    };
    for (const opt of (ev.args?.options || []).slice(0, 6)) {
      const b = el("button", "btn-ghost", esc(opt)); b.onclick = () => answer(String(opt)); ap.appendChild(b);
    }
    const fb = el("input"); fb.placeholder = "or type your own answer…";
    fb.addEventListener("keydown", e => { if (e.key === "Enter") answer(fb.value); });
    ap.appendChild(fb);
    card.appendChild(ap); t.approve = ap;
  }
  toolCards[ev.tid] = t;
  stick(() => c.box.appendChild(card));
  if ((ev.needs_approval || ev.name === "ask_user") && a.id === S.view) setTimeout(() => card.scrollIntoView({ block: "nearest", behavior: "smooth" }), 50);
  renderAgents();
}

// ---------------------------------------------------------------- local model loading lock
const DEFAULT_PLACEHOLDER = "Ask anything, give a task, or drop pictures and videos…";

function activeSendIsLocal() {
  if (S.settings.mode === "custom" && S.settings.architecture) {
    const arch = S.architectures.find(a => a.id === S.settings.architecture);
    if (arch && arch.nodes?.length) {
      const targets = new Set((arch.edges || []).map(e => e.to));
      const root = arch.nodes.find(n => !targets.has(n.id));
      if (root?.model) return provOf(root.model) === "ollama";
    }
  }
  return provOf(S.settings.model) === "ollama";
}

function isLocalLocked() {
  if (!activeSendIsLocal()) return false;
  return S.modelLoad.state !== "ready";
}

function syncComposerLock() {
  const locked = isLocalLocked();
  const comp = $("#composer");
  const inp = $("#input");
  const st = S.modelLoad.state;
  comp.classList.toggle("is-locked", locked);
  inp.disabled = locked;
  if (locked) {
    if (st === "loading") inp.placeholder = "Loading local model into memory…";
    else if (st === "error") inp.placeholder = "Local model failed to load — click Retry or pick another model";
    else inp.placeholder = "Local model unloaded — click Load model to continue";
  } else {
    inp.placeholder = DEFAULT_PLACEHOLDER;
  }
  $("#send").disabled = locked;
  renderTelemetry();
}

function syncModelIndicator() {
  const prov = provOf(S.settings.model);
  const dot = $("#modelDot");
  const orb = $("#modelOrbital");
  const btn = $("#modelBtn");
  const isLoading = prov === "ollama" && S.modelLoad.state === "loading";
  dot.hidden = isLoading;
  orb.hidden = !isLoading;
  btn.classList.toggle("is-loading", isLoading);
  if (prov === "ollama") {
    const stCls = S.modelLoad.state === "ready" ? "ready" : (S.modelLoad.state === "error" ? "error" : "unloaded");
    dot.className = `prov-dot ollama ${stCls}`;
  } else {
    dot.className = `prov-dot ${prov}`;
  }
}

function formatElapsed(sec) {
  return `${Math.max(0, sec).toFixed(1)}s`;
}

function stopLoadTimers() {
  if (S.loadTimer) { clearInterval(S.loadTimer); S.loadTimer = null; }
  if (S.readyFlashTimer) { clearTimeout(S.readyFlashTimer); S.readyFlashTimer = null; }
}

function applyModelLoad(ml, fromEvent) {
  if (!ml) return;
  const prevState = S.prevLoadState;
  const ref = ml.model ?? S.settings.model ?? "";
  const local = ml.local !== undefined ? !!ml.local : provOf(ref) === "ollama";
  const state = local ? (ml.state || "unloaded") : "ready";
  S.modelLoad = {
    model: ref,
    state,
    local,
    ready: !local || state === "ready",
    error: ml.error || "",
    started_at: Number(ml.started_at || 0),
    loaded_at: Number(ml.loaded_at || 0),
    num_ctx: Number(ml.num_ctx || S.settings.num_ctx || 16384),
  };
  S.prevLoadState = state;

  stopLoadTimers();
  const comp = $("#composer");
  const strip = $("#loadStrip");
  const orb = $("#loadOrbital");
  const ldot = $("#loadDot");
  const lbl = $("#loadLabel");
  const meta = $("#loadMeta");
  const timer = $("#loadTimer");
  const act = $("#loadAction");

  comp.classList.remove("is-loading", "is-ready-flash", "is-load-error");
  strip.classList.remove("ready", "error");
  const mName = shortModel(ref).split(" · ")[1] || ref;
  const ctxK = S.modelLoad.num_ctx ? `${Math.round(S.modelLoad.num_ctx / 1024)}k ctx` : "";

  if (!local) {
    strip.hidden = true;
  } else if (state === "loading") {
    comp.classList.add("is-loading");
    strip.hidden = false;
    orb.hidden = false;
    ldot.hidden = true;
    lbl.textContent = `Loading ${mName}`;
    meta.textContent = ctxK;
    act.hidden = true;
    const serverAge = S.modelLoad.started_at ? Math.max(0, Date.now() / 1000 - S.modelLoad.started_at) : 0;
    S.loadClientStart = performance.now() - Math.min(serverAge, 600) * 1000;
    const tick = () => { timer.textContent = formatElapsed((performance.now() - S.loadClientStart) / 1000); };
    tick();
    S.loadTimer = setInterval(tick, 100);
  } else if (state === "ready") {
    if (fromEvent && prevState === "loading") {
      const dur = S.loadClientStart ? (performance.now() - S.loadClientStart) / 1000 : 0;
      comp.classList.add("is-ready-flash");
      strip.hidden = false;
      strip.classList.add("ready");
      orb.hidden = true;
      ldot.hidden = false;
      ldot.className = "load-dot ok";
      lbl.textContent = `${mName} ready`;
      meta.textContent = ctxK;
      timer.textContent = dur > 0.05 ? formatElapsed(dur) : "";
      act.hidden = true;
      S.readyFlashTimer = setTimeout(() => {
        comp.classList.remove("is-ready-flash");
        if (S.modelLoad.state === "ready") strip.hidden = true;
      }, 1800);
      loadModels();
    } else {
      strip.hidden = true;
    }
  } else if (state === "unloaded") {
    strip.hidden = false;
    orb.hidden = true;
    ldot.hidden = false;
    ldot.className = "load-dot unloaded";
    lbl.textContent = `${mName} unloaded`;
    meta.textContent = "";
    timer.textContent = "";
    act.hidden = false;
    act.textContent = "Load model";
  } else if (state === "error") {
    comp.classList.add("is-load-error");
    strip.hidden = false;
    strip.classList.add("error");
    orb.hidden = true;
    ldot.hidden = false;
    ldot.className = "load-dot bad";
    lbl.textContent = S.modelLoad.error || `Could not load ${mName}`;
    meta.textContent = "";
    timer.textContent = "";
    act.hidden = false;
    act.textContent = "Retry";
  }
  syncModelIndicator();
  syncComposerLock();
  if (state === "ready" && S.queue.length) setTimeout(flushQueue, 60);
}

$("#loadAction").onclick = async () => {
  const r = await api("/api/model/load", { force: true });
  if (r.model_load) applyModelLoad(r.model_load, true);
};

// ---------------------------------------------------------------- busy, settings, accounts
function setBusy(b) { S.busy = b; $("#stop").disabled = !b; $("#telemetry").classList.toggle("live", b); syncComposerLock(); }
function applySettings() {
  const s = S.settings;
  $$("#modeSeg button").forEach(b => b.classList.toggle("on", b.dataset.mode === s.mode));
  $("#thinkBtn").classList.toggle("on", !!s.think);
  $("#permText").textContent = { ask: "Ask first", auto_read: "Auto-read", auto_all: "Full auto" }[s.permissions];
  $("#permBtn").classList.toggle("danger", s.permissions === "auto_all");
  $("#modelName").textContent = shortModel(s.model).split(" · ")[1] || "Pick a model";
  $("#sMaxWorkers").value = s.max_workers; $("#sCtx").value = s.num_ctx; $("#sWs").value = s.workspace; $("#sSnow").checked = !!s.snow;
  $("#sWorker").value = s.worker_model; $("#sVision").value = s.vision_model ? s.vision_model : "";
  $("#sShareThinking").checked = s.share_thinking !== false; $("#sAutoNudge").checked = s.auto_nudge !== false; $("#sAutoFix").checked = s.auto_fix !== false; $("#sAutoUpdate").checked = s.auto_update !== false;
  $("#wsText").textContent = s.workspace;
  snow.enabled = !!s.snow;
  updateArchIndicators();
  syncModelIndicator();
  syncComposerLock();
  window.E213Arch?.sync({ activeId: s.architecture || "" });
  renderAgents();
}
const save = async upd => {
  const r = await api("/api/settings", upd);
  if (r.model_load) applyModelLoad(r.model_load, true);
  return r;
};

const KEY_PLACEHOLDERS = { anthropic: "sk-ant-…", gemini: "AIza…", openai: "sk-…" };

function renderAccounts() {
  for (const prov of ["anthropic", "gemini", "openai"]) {
    const acc = S.accounts[prov] || {};
    const sub = acc.subscription || {};
    const apiKey = acc.api_key || {};
    const card = $(`.acc-card[data-prov="${prov}"]`);
    if (!card) continue;
    const viewMode = acc.mode === "api_key" ? "api_key" : "subscription";
    card.classList.toggle("connected", !!acc.connected);
    card.classList.toggle("has-key", !!apiKey.connected);

    const st = card.querySelector(".acc-state");
    if (acc.connected) {
      if (acc.active_source === "subscription") {
        const plan = sub.via === "antigravity" ? "Antigravity" : (sub.plan ? sub.plan.charAt(0).toUpperCase() + sub.plan.slice(1) : "Sub");
        st.textContent = `Connected · ${plan}`;
      } else {
        st.textContent = "Connected · API";
      }
    } else {
      st.textContent = "Not connected";
    }
    st.classList.toggle("on", !!acc.connected);

    card.querySelectorAll("[data-auth-mode]").forEach(b => b.classList.toggle("on", b.dataset.authMode === viewMode));
    card.querySelector(".acc-panel-sub").hidden = viewMode !== "subscription";
    card.querySelector(".acc-panel-key").hidden = viewMode !== "api_key";

    const cliMeta = card.querySelector(".acc-cli-meta");
    const subDetail = card.querySelector(".acc-sub-detail");
    const installBtn = card.querySelector(".acc-install");
    const loginBtn = card.querySelector(".acc-login");
    const msg = card.querySelector(".acc-msg");

    if (sub.installing) {
      cliMeta.textContent = sub.log || `Installing ${sub.package || "CLI"}…`;
      cliMeta.classList.remove("ok");
      subDetail.textContent = "Downloading into local tools folder…";
      installBtn.hidden = false;
      installBtn.disabled = true;
      installBtn.textContent = "Installing…";
      loginBtn.hidden = true;
    } else if (sub.via === "antigravity") {
      cliMeta.textContent = sub.installed ? "Google Antigravity · your Google AI plan" : "Google Antigravity not installed";
      cliMeta.classList.toggle("ok", !!sub.installed);
      subDetail.textContent = sub.detail || "";
      installBtn.hidden = !!sub.installed;
      installBtn.disabled = false;
      installBtn.textContent = "Get Antigravity";
      loginBtn.hidden = !sub.installed;
      loginBtn.disabled = !!sub.login_active || !!sub.logged_in;
      loginBtn.textContent = sub.logged_in ? "Connected" : (sub.login_active ? "Waiting for Antigravity…" : "Connect");
    } else if (sub.installed) {
      const base = (sub.cli_path || "").split(/[\\/]/).pop() || "CLI";
      cliMeta.textContent = `CLI ready · ${base}`;
      cliMeta.classList.add("ok");
      subDetail.textContent = sub.detail || (sub.logged_in ? "Signed in" : "Sign in to connect your subscription");
      installBtn.hidden = true;
      loginBtn.hidden = false;
      loginBtn.disabled = !!sub.login_active;
      loginBtn.textContent = sub.login_active ? "Waiting for browser…" : ((sub.logged_in || sub.signed_in) ? "Re-sign in" : "Sign in");
      if (sub.login_active) {
        subDetail.textContent = "Finish sign-in in the browser tab that just opened.";
      }
    } else {
      cliMeta.textContent = `CLI not installed · ${sub.package || ""}`;
      cliMeta.classList.remove("ok");
      subDetail.textContent = "Install the official CLI locally to use your subscription.";
      installBtn.hidden = false;
      installBtn.disabled = false;
      installBtn.textContent = "Install CLI";
      loginBtn.hidden = true;
    }
    if (sub.login_error && !sub.login_active && msg.dataset.login === "1") {
      msg.className = "acc-msg bad";
      msg.textContent = sub.login_error;
      msg.dataset.login = "";
    } else if (sub.logged_in && !sub.login_active && msg.dataset.login === "1") {
      msg.className = "acc-msg ok";
      msg.textContent = "Signed in.";
      msg.dataset.login = "";
    }
    if (sub.install_error && !msg.textContent) {
      msg.className = "acc-msg bad";
      msg.textContent = sub.install_error;
    }

    const inp = card.querySelector("input");
    inp.placeholder = apiKey.connected ? `${apiKey.hint} (${apiKey.source})` : (KEY_PLACEHOLDERS[prov] || "API key…");
  }
  const cloud = S.accounts.e213, cloudCard = $('.acc-card[data-prov="e213"]');
  if (cloudCard) {
    cloudCard.hidden = !cloud;
    if (cloud) {
      cloudCard.classList.toggle("connected", !!cloud.connected);
      const st = cloudCard.querySelector(".acc-state");
      st.textContent = cloud.connected ? "Connected" : "Not connected"; st.classList.toggle("on", !!cloud.connected);
      const link = cloudCard.querySelector(".acc-signup");
      link.hidden = !cloud.signup; if (cloud.signup) link.href = cloud.signup;
      cloudCard.querySelector("input").placeholder = cloud.api_key?.connected ? `${cloud.api_key.hint} (${cloud.api_key.source})` : "Your evening213 key…";
    }
  }
  $("#dotClaude").classList.toggle("on", !!S.accounts.anthropic?.connected);
  $("#dotGemini").classList.toggle("on", !!S.accounts.gemini?.connected);
  $("#dotGpt").classList.toggle("on", !!S.accounts.openai?.connected);
}

// ---------------------------------------------------------------- auto-update
function renderUpdate() {
  const u = S.update || {}, note = $("#updateNote");
  $("#sVersion").textContent = u.version ? `· v${u.version}` : "";
  const show = { ready: `v${u.latest} ready · restart to update`, available: `v${u.latest} available`,
                 downloading: `Downloading v${u.latest}…`, applying: "Updating…" }[u.state];
  note.hidden = !show;
  note.dataset.state = u.state || "";
  $("#updateText").textContent = show || "";
}
$("#updateNote").onclick = async () => {
  const u = S.update || {};
  if (u.state === "ready" && u.can_apply) { $("#updateText").textContent = "Updating…"; await api("/api/update/apply", {}); }
  else if (u.url) window.open(u.url, "_blank", "noopener");
};

async function refreshAllAccounts(msgTarget) {
  if (msgTarget) { msgTarget.className = "acc-msg"; msgTarget.textContent = "Checking account status…"; }
  const r = await api("/api/accounts/refresh", {});
  if (r.accounts) { S.accounts = r.accounts; renderAccounts(); loadModels(); }
  if (msgTarget) { msgTarget.className = "acc-msg ok"; msgTarget.textContent = "Status updated."; setTimeout(() => { if (msgTarget.textContent === "Status updated.") msgTarget.textContent = ""; }, 2000); }
}

$("#refreshAccounts").onclick = async () => {
  const btn = $("#refreshAccounts");
  btn.disabled = true; btn.textContent = "Refreshing…";
  await refreshAllAccounts(null);
  btn.disabled = false; btn.textContent = "Refresh";
};

$$(".acc-card").forEach(card => {
  const prov = card.dataset.prov;
  const input = card.querySelector("input");
  const msg = card.querySelector(".acc-msg");
  const keyBtn = card.querySelector(".acc-key-connect");
  const installBtn = card.querySelector(".acc-install");
  const loginBtn = card.querySelector(".acc-login");
  const refreshBtn = card.querySelector(".acc-refresh");
  if (prov === "e213") { // key-only card: no subscription panel
    const go = async () => {
      if (!input.value.trim()) { input.focus(); return; }
      keyBtn.disabled = true; msg.className = "acc-msg"; msg.textContent = "Checking the key…";
      const r = await api("/api/accounts/key", { provider: prov, key: input.value });
      keyBtn.disabled = false;
      if (r.ok) { msg.className = "acc-msg ok"; msg.textContent = `Connected. ${r.models} models available.`; input.value = ""; S.accounts = r.accounts; renderAccounts(); loadModels(); }
      else { msg.className = "acc-msg bad"; msg.textContent = r.error || "That didn't work."; }
    };
    keyBtn.onclick = go;
    input.addEventListener("keydown", e => { if (e.key === "Enter") go(); });
    card.querySelector(".acc-remove").onclick = async () => {
      const r = await api("/api/accounts/remove", { provider: prov });
      S.accounts = r.accounts; renderAccounts(); loadModels(); msg.textContent = "";
    };
    return;
  }

  card.querySelectorAll("[data-auth-mode]").forEach(b => {
    b.onclick = async () => {
      msg.textContent = "";
      const r = await api("/api/accounts/mode", { provider: prov, mode: b.dataset.authMode });
      if (r.accounts) { S.accounts = r.accounts; renderAccounts(); loadModels(); }
    };
  });

  installBtn.onclick = async () => {
    installBtn.disabled = true;
    msg.className = "acc-msg";
    msg.textContent = "Installing CLI locally…";
    const r = await api("/api/accounts/install", { provider: prov });
    if (r.ok) {
      if (r.accounts) { S.accounts = r.accounts; renderAccounts(); }
    } else {
      installBtn.disabled = false;
      msg.className = "acc-msg bad";
      msg.textContent = r.error || "Install failed.";
    }
  };

  loginBtn.onclick = async () => {
    loginBtn.disabled = true;
    msg.className = "acc-msg";
    const agy = S.accounts[prov]?.subscription?.via === "antigravity";
    msg.textContent = agy ? "Opening Antigravity…" : "Opening sign-in page in your browser…";
    msg.dataset.login = "1";
    const r = await api("/api/accounts/login", { provider: prov });
    if (r.ok) {
      msg.className = "acc-msg ok";
      msg.textContent = agy ? "Linking evening213 to Antigravity. This updates by itself in a few seconds."
                            : "Sign-in page opened in your browser. This updates automatically when you finish.";
      if (r.accounts) { S.accounts = r.accounts; renderAccounts(); }
    } else {
      loginBtn.disabled = false;
      msg.dataset.login = "";
      msg.className = "acc-msg bad";
      msg.textContent = r.error || "Could not start sign-in.";
    }
  };

  refreshBtn.onclick = async () => {
    refreshBtn.disabled = true;
    await refreshAllAccounts(msg);
    refreshBtn.disabled = false;
  };

  const connectKey = async () => {
    if (!input.value.trim()) { input.focus(); return; }
    keyBtn.disabled = true; msg.className = "acc-msg"; msg.textContent = "Checking the key…";
    const r = await api("/api/accounts/key", { provider: prov, key: input.value });
    keyBtn.disabled = false;
    if (r.ok) { msg.className = "acc-msg ok"; msg.textContent = `Connected. ${r.models} models available.`; input.value = ""; S.accounts = r.accounts; renderAccounts(); loadModels(); }
    else { msg.className = "acc-msg bad"; msg.textContent = r.error || "That didn't work."; }
  };
  keyBtn.onclick = connectKey;
  input.addEventListener("keydown", e => { if (e.key === "Enter") connectKey(); });
  card.querySelector(".acc-remove").onclick = async () => {
    const r = await api("/api/accounts/remove", { provider: prov });
    S.accounts = r.accounts; renderAccounts(); loadModels(); msg.textContent = "";
  };
});

async function loadModels() {
  S.models = await api("/api/models");
  const local = S.models.ollama?.models || [];
  const localOpts = local.filter(m => m.caps.includes("tools")).map(m => `<option value="ollama:${esc(m.id)}">${esc(m.id)}</option>`).join("");
  // Claude / ChatGPT / Gemini can be team agents too, but only under a cloud lead (checked when the task starts)
  const cloudOpts = [["anthropic", "Claude"], ["openai", "ChatGPT"], ["gemini", "Gemini"], ["e213", "evening213 cloud"]]
    .filter(([p]) => S.models[p]?.connected && (S.models[p].models || []).length)
    .map(([p, t]) => `<optgroup label="${t} · needs a cloud lead">${S.models[p].models.slice(0, 20).map(m => `<option value="${p}:${esc(m.id)}">${esc(m.label || m.id)}</option>`).join("")}</optgroup>`).join("");
  $("#sWorker").innerHTML = (localOpts ? `<optgroup label="On this PC">${localOpts}</optgroup>` : `<option value="">No local models with tool support</option>`) + cloudOpts;
  const vis = local.filter(m => m.caps.includes("vision"));
  $("#sVision").innerHTML = `<option value="">${vis.length ? "Off" : "None installed (e.g. ollama pull qwen3-vl:8b)"}</option>` + vis.map(m => `<option value="ollama:${esc(m.id)}">${esc(m.id)}</option>`).join("");
  window.E213Arch?.sync({ models: S.models, accounts: S.accounts });
  applySettings();
}

// ---------------------------------------------------------------- popovers
function openPop(pop, anchor) {
  closePops(); pop.hidden = false;
  const r = anchor.getBoundingClientRect(), h = pop.offsetHeight;
  pop.style.left = Math.min(r.left, innerWidth - pop.offsetWidth - 12) + "px";
  pop.style.top = (r.top - h - 8 > 10 ? r.top - h - 8 : r.bottom + 8) + "px";
}
function closePops() { $$(".popover").forEach(p => p.hidden = true); }
document.addEventListener("mousedown", e => { if (!e.target.closest(".popover, #modelBtn, #permBtn")) closePops(); });

$("#modelBtn").onclick = () => {
  const pop = $("#modelPop"); pop.innerHTML = "";
  const loadedSet = new Set((S.models.ollama?.loaded || []).map(normOllama));
  if (S.modelLoad.local && S.modelLoad.state === "ready" && S.modelLoad.model) {
    loadedSet.add(normOllama(S.modelLoad.model.replace(/^ollama:/, "")));
  }
  const groups = [
    ["ollama", "On this PC · free"],
    ["anthropic", "Claude"],
    ["gemini", "Gemini"],
    ["openai", "ChatGPT"],
    ...(S.accounts.e213 ? [["e213", "evening213 cloud"]] : []),
  ];
  for (const [prov, title] of groups) {
    const g = S.models[prov] || {};
    const srcTag = prov !== "ollama" && g.connected && g.source
      ? `<span class="grp-tag">${g.source === "subscription" ? "Subscription" : "API key"}</span>` : "";
    pop.appendChild(el("div", "group", `<span class="prov-dot ${prov}"></span>${title}${srcTag}`));
    if (prov !== "ollama" && !g.connected) {
      const b = el("button", "connect", `<svg viewBox="0 0 24 24"><path d="M12 5v14M5 12h14"/></svg>Connect ${title}…`);
      b.onclick = () => { closePops(); openModal("#accountsModal"); }; pop.appendChild(b); continue;
    }
    if (g.error) pop.appendChild(el("div", "group", esc(g.error)));
    for (const m of (g.models || []).slice(0, 40)) {
      const ref = `${prov}:${m.id}`;
      const isLoaded = prov === "ollama" && loadedSet.has(normOllama(m.id));
      const badge = isLoaded ? `<i class="m-badge loaded">loaded</i>` : "";
      const extra = prov === "ollama"
        ? `${(m.size / 1e9).toFixed(1)} GB${m.caps.includes("vision") ? " · sees images" : ""}${m.caps.includes("tools") ? "" : " · no tools"}`
        : (m.id === "claude-opus-5-5" || m.id === "gemini-2.5-pro" ? "recommended" : "");
      const b = el("button", ref === S.settings.model ? "sel" : "", `<div class="m-row"><b>${esc(m.label || m.id)}</b>${badge}</div>${extra ? `<span>${esc(extra)}</span>` : ""}`);
      b.onclick = () => { closePops(); save({ model: ref }); }; pop.appendChild(b);
    }
  }
  openPop(pop, $("#modelBtn"));
};
$("#permBtn").onclick = () => openPop($("#permPop"), $("#permBtn"));
$$("#permPop button").forEach(b => b.onclick = () => {
  closePops();
  if (b.dataset.perm === "auto_all" && !confirm("Full auto lets agents run ANY command and change ANY file without asking. Continue?")) return;
  save({ permissions: b.dataset.perm });
});
$$("#modeSeg button").forEach(b => b.onclick = () => {
  const mode = b.dataset.mode;
  save({ mode });
  if (mode === "custom" && !S.settings.architecture) setPage("arch");
});
$("#activeArchChip").onclick = () => setPage("arch");
$("#thinkBtn").onclick = () => save({ think: !S.settings.think });

// ---------------------------------------------------------------- modals
function openModal(sel) { $(sel).hidden = false; }
$$(".modal-back").forEach(m => m.addEventListener("mousedown", e => { if (e.target === m || e.target.closest("[data-close]")) m.hidden = true; }));
$("#openAccounts").onclick = () => openModal("#accountsModal");
$("#openSettings").onclick = () => openModal("#settingsModal");
$("#sWorker").onchange = e => save({ worker_model: e.target.value });
$("#sVision").onchange = e => save({ vision_model: e.target.value });
$("#sMaxWorkers").onchange = e => save({ max_workers: Math.max(1, Math.min(8, +e.target.value || 3)) });
$("#sCtx").onchange = e => save({ num_ctx: +e.target.value || 16384 });
$("#sWs").onchange = e => save({ workspace: e.target.value.trim() });
$("#sSnow").onchange = e => save({ snow: e.target.checked });
$("#sShareThinking").onchange = e => save({ share_thinking: e.target.checked });
$("#sAutoNudge").onchange = e => save({ auto_nudge: e.target.checked });
$("#sAutoFix").onchange = e => save({ auto_fix: e.target.checked });
$("#sAutoUpdate").onchange = e => save({ auto_update: e.target.checked });
$("#replayIntro").onclick = () => { $("#settingsModal").hidden = true; playIntro(false); };

// ---------------------------------------------------------------- sessions
function renderSessions() {
  const list = $("#sessionList"); list.innerHTML = "";
  if (!S.sessions.length) { list.appendChild(el("div", "side-title", "No tasks yet")); return; }
  for (const s of S.sessions) {
    const run = s.waiting ? `<i class="s-run wait" title="Waiting for your answer"></i>` : s.running ? `<i class="s-run" title="Still running"></i>` : "";
    const it = el("button", "s-item" + (s.id === S.current ? " active" : "") + (s.running ? " running" : ""), `${run}<span>${esc(s.title)}</span><b class="del" title="Delete">×</b>`);
    it.onclick = e => {
      if (e.target.classList.contains("del")) {
        if (confirm(s.running ? `"${s.title}" is still running. Stop and delete it?` : `Delete "${s.title}"?`)) api("/api/session/delete", { id: s.id });
        return;
      }
      setPage("chat");
      if (s.id !== S.current) api("/api/session/open", { id: s.id });
    };
    list.appendChild(it);
  }
}
// A running task keeps going in the background (marked in Recent); the new chat opens right away.
$("#newTask").onclick = () => { setPage("chat"); api("/api/session/new", {}); };

// ---------------------------------------------------------------- attachments
const toB64 = c => c.toDataURL("image/jpeg", .85).split(",")[1];
function scaled(src, w, h, max) { const s = Math.min(1, max / Math.max(w, h)), c = document.createElement("canvas"); c.width = Math.round(w * s); c.height = Math.round(h * s); c.getContext("2d").drawImage(src, 0, 0, c.width, c.height); return c; }
const loadImage = f => new Promise((res, rej) => { const i = new Image(); i.onload = () => res(toB64(scaled(i, i.naturalWidth, i.naturalHeight, 1280))); i.onerror = rej; i.src = URL.createObjectURL(f); });
async function loadVideo(f) {
  const v = document.createElement("video"); v.muted = true; v.preload = "auto"; v.src = URL.createObjectURL(f);
  await new Promise((res, rej) => { v.onloadeddata = res; v.onerror = () => rej(new Error("this video format can't be read by the browser")); });
  if (!isFinite(v.duration)) await new Promise(res => { const t = setTimeout(res, 4000); v.ondurationchange = () => { if (isFinite(v.duration)) { clearTimeout(t); res(); } }; v.currentTime = 1e9; });
  const dur = isFinite(v.duration) && v.duration > 0 ? v.duration : 1, n = Math.max(4, Math.min(12, Math.round(dur / 5)));
  const frames = [], times = [];
  for (let k = 0; k < n; k++) {
    const t = Math.min(dur - .05, dur * (k + .5) / n);
    await new Promise(res => { v.onseeked = res; v.currentTime = t; });
    frames.push(toB64(scaled(v, v.videoWidth, v.videoHeight, 768))); times.push(t.toFixed(1));
  }
  return { kind: "video", name: f.name, frames, note: `[Video "${f.name}", ${dur.toFixed(1)} s: ${n} frames attached in order, at ${times.join(", ")} s]` };
}
function addChip(att) {
  S.attachments.push(att);
  const c = el("div", "chip");
  att.frames.slice(0, att.kind === "video" ? 4 : 1).forEach(b => { const i = new Image(); i.src = "data:image/jpeg;base64," + b; c.appendChild(i); });
  if (att.kind === "video") c.appendChild(el("span", "", `${att.frames.length} frames`));
  const x = el("button", "x", "×"); x.onclick = () => { S.attachments = S.attachments.filter(a => a !== att); c.remove(); };
  c.appendChild(x); $("#attachments").appendChild(c);
}
async function addFiles(files) {
  for (const f of files) {
    try {
      if (f.type.startsWith("image/")) addChip({ kind: "image", name: f.name, frames: [await loadImage(f)] });
      else if (f.type.startsWith("video/")) addChip(await loadVideo(f));
    } catch (e) { add(agent(S.view), el("div", "err", esc(`${f.name}: ${e.message}`))); }
  }
}
$("#attachBtn").onclick = () => $("#fileInput").click();
$("#fileInput").onchange = e => { addFiles([...e.target.files]); e.target.value = ""; };
document.addEventListener("paste", e => { const fs = [...(e.clipboardData?.files || [])]; if (fs.length) { e.preventDefault(); addFiles(fs); } });
document.addEventListener("dragover", e => { if (S.page !== "chat" || e.dataTransfer?.types?.includes("text/e213-model")) return; e.preventDefault(); $("#composer").classList.add("drop"); });
document.addEventListener("dragleave", e => { if (!e.relatedTarget) $("#composer").classList.remove("drop"); });
document.addEventListener("drop", e => { if (S.page !== "chat" || e.dataTransfer?.types?.includes("text/e213-model")) return; e.preventDefault(); $("#composer").classList.remove("drop"); addFiles([...e.dataTransfer.files]); });

// ---------------------------------------------------------------- send / stop
const input = $("#input");
input.addEventListener("input", () => { input.style.height = "auto"; input.style.height = Math.min(input.scrollHeight, 240) + "px"; });
input.addEventListener("keydown", e => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); send(); } });
function takeComposer() {
  const text = input.value.trim();
  if (!text && !S.attachments.length) return null;
  const notes = S.attachments.filter(a => a.kind === "video").map(a => a.note);
  const item = { id: ++S.queueSeq, text: [text || "Look at the attached media.", ...notes].join("\n"), images: S.attachments.flatMap(a => a.frames) };
  input.value = ""; input.style.height = "auto"; S.attachments = []; $("#attachments").innerHTML = "";
  return item;
}
async function postSend(item) {
  const r = await api("/api/send", { text: item.text, images: item.images });
  if (r.ok) { if (S.view !== "main") setView("main"); return true; }
  if (r.model_load) applyModelLoad(r.model_load, false);
  return false;
}
async function send() {
  if (isLocalLocked()) return;
  const item = takeComposer();
  if (!item) return;
  if (S.busy || S.queue.length) { S.queue.push(item); renderQueue(); return; }
  if (!(await postSend(item))) { S.queue.unshift(item); renderQueue(); }
}
// Messages typed while an agent works wait here and go out, in order, when the run ends.
async function flushQueue() {
  if (S.flushing || S.busy || !S.queue.length || isLocalLocked()) return;
  S.flushing = true;
  try {
    const item = S.queue[0];
    if (await postSend(item)) S.queue = S.queue.filter(q => q !== item);
  } finally { S.flushing = false; renderQueue(); }
}
// The arrow on a waiting message interrupts the current run and sends that message right away.
async function sendNow(id) {
  const item = S.queue.find(q => q.id === id); if (!item) return;
  S.queue = [item, ...S.queue.filter(q => q !== item)];
  item.sending = true; renderQueue();
  if (S.busy) await api("/api/stop", { hard: false });
  else flushQueue();
}
function renderQueue() {
  const box = $("#waitlist");
  box.hidden = !S.queue.length;
  box.innerHTML = "";
  S.queue.forEach((q, i) => {
    const row = el("div", "wl-item" + (q.sending ? " sending" : ""),
      `<span class="wl-n">${String(i + 1).padStart(2, "0")}</span><span class="wl-text"></span><span class="wl-tag">${q.sending ? "sending now…" : (S.busy ? "waiting" : "next")}</span>`);
    row.querySelector(".wl-text").textContent = q.text + (q.images.length ? `  · ${q.images.length} image(s)` : "");
    const now = el("button", "wl-now", `<svg viewBox="0 0 24 24"><path d="M12 19V5M5 12l7-7 7 7"/></svg>`);
    now.title = "Send now (interrupts the running task)"; now.onclick = () => sendNow(q.id);
    const x = el("button", "", `<svg viewBox="0 0 24 24"><path d="M6 6l12 12M18 6 6 18"/></svg>`);
    x.title = "Remove"; x.onclick = () => { S.queue = S.queue.filter(z => z !== q); renderQueue(); };
    row.append(now, x); box.appendChild(row);
  });
}

// ---------------------------------------------------------------- telemetry: model state + token rate
function fmtNum(n) { return n >= 10000 ? (n / 1000).toFixed(1) + "k" : String(Math.round(n)); }
function countTokens(aid, text) {
  if (!S.busy || !text) return;
  const est = text.length / 4;
  S.rate.est[aid] = (S.rate.est[aid] || 0) + est;
  S.rate.samples.push([performance.now(), est]);
  S.rate.total += est;
}
function correctTokens(aid, real) {
  const est = S.rate.est[aid] || 0;
  if (real > 0 && S.busy) { const d = real - est; S.rate.samples.push([performance.now(), d]); S.rate.total += d; }
  S.rate.est[aid] = 0;
}
function activeModelRef() {
  if (S.settings.mode === "custom" && S.settings.architecture) {
    const arch = S.architectures.find(a => a.id === S.settings.architecture);
    if (arch && arch.nodes?.length) {
      const targets = new Set((arch.edges || []).map(e => e.to));
      const root = arch.nodes.find(n => !targets.has(n.id));
      if (root?.model) return root.model;
    }
  }
  return S.settings.model || "";
}
function renderTelemetry() {
  const tm = $("#telemetry"); if (!tm) return;
  const ref = activeModelRef(), prov = provOf(ref);
  $("#tmModel").textContent = shortModel(ref) || "no model";
  const dot = $("#tmDot"), st = $("#tmState");
  let cls = "", text = "";
  if (prov === "ollama") {
    const ml = S.modelLoad, same = !ml.model || normOllama(ml.model.replace(/^ollama:/, "")) === normOllama(ref.replace(/^ollama:/, ""));
    const state = same ? ml.state : "unloaded";
    if (state === "ready") { cls = "ok"; text = "loaded"; }
    else if (state === "loading") { cls = "wait"; text = `loading ${S.loadClientStart ? formatElapsed((performance.now() - S.loadClientStart) / 1000) : ""}`; }
    else if (state === "error") { cls = "bad"; text = "load failed"; }
    else { cls = ""; text = "not loaded"; }
  } else {
    const acc = S.accounts[prov] || {};
    if (acc.connected) { cls = "cloud"; text = acc.active_source === "api_key" ? "ready · API key" : "ready · subscription"; }
    else { cls = "bad"; text = "not connected"; }
  }
  if (S.busy && cls !== "bad") text += " · working";
  dot.className = "tm-dot " + cls; st.className = "tm-state " + (cls === "cloud" ? "ok" : cls); st.textContent = text;

  const now = performance.now();
  S.rate.samples = S.rate.samples.filter(x => now - x[0] <= 60000);
  const sum = ms => S.rate.samples.reduce((acc, x) => acc + (now - x[0] <= ms ? x[1] : 0), 0);
  const tps = S.busy ? Math.max(0, sum(3000) / 3) : 0;
  $("#tmTps").textContent = tps.toFixed(1);
  $("#tmTpm").textContent = fmtNum(Math.max(0, sum(60000)));
  $("#tmTotal").textContent = fmtNum(Math.max(0, S.rate.total));
  $("#nudgeBtn").disabled = !(S.busy || (S.agents[S.view] && S.agents[S.view].log.children.length));
}
setInterval(renderTelemetry, 250);
$("#nudgeBtn").onclick = async () => {
  const r = await api("/api/swarm/nudge", { agent: S.view || "main", text: "" });
  if (r.error) add(agent(S.view), el("div", "err", esc(r.error)));
  else if (r.mode === "restarted") add(agent(S.view), el("div", "banner", "↻ Nudged: the silent stream was restarted."));
};
$("#send").onclick = send;
$$("#suggestions button").forEach(b => b.onclick = () => { if (isLocalLocked()) return; input.value = b.textContent; input.focus(); input.dispatchEvent(new Event("input")); });
const stop = () => api("/api/stop", { hard: false }), kill = () => api("/api/stop", { hard: true });
$("#stop").onclick = stop; $("#kill").onclick = kill;
document.addEventListener("keydown", e => {
  if (e.key === "Escape") {
    if (!$("#tour").hidden) { endTour(); return; }
    const m = $$(".modal-back").find(x => !x.hidden); if (m) { m.hidden = true; return; }
    if (!$("#intro").hidden) { finishIntro(); return; }
    if (S.busy) { e.preventDefault(); stop(); }
  }
  if (e.ctrlKey && e.shiftKey && e.key.toLowerCase() === "k") { e.preventDefault(); kill(); }
  if (e.ctrlKey && !e.shiftKey && e.key.toLowerCase() === "n") { e.preventDefault(); $("#newTask").click(); }
});

// ---------------------------------------------------------------- snow
const snow = (() => {
  const c = $("#snow"), ctx = c.getContext("2d"); let flakes = [], w, h, dpr;
  const api = { enabled: true };
  function resize() { dpr = devicePixelRatio || 1; w = innerWidth; h = innerHeight; c.width = w * dpr; c.height = h * dpr; ctx.setTransform(dpr, 0, 0, dpr, 0, 0); }
  function make(top) { return { x: Math.random() * w, y: top ? -10 : Math.random() * h, r: .8 + Math.random() * 2.4, s: .25 + Math.random() * .6, d: Math.random() * Math.PI * 2, o: .25 + Math.random() * .45 }; }
  resize(); addEventListener("resize", resize);
  flakes = Array.from({ length: Math.round(Math.min(70, w / 22)) }, () => make(false));
  const reduce = matchMedia("(prefers-reduced-motion: reduce)").matches;
  (function tick(t) {
    ctx.clearRect(0, 0, w, h);
    if (api.enabled && !reduce) {
      for (const f of flakes) {
        f.y += f.s; f.x += Math.sin(t / 2200 + f.d) * .3;
        if (f.y > h + 10) Object.assign(f, make(true));
        ctx.beginPath(); ctx.arc(f.x, f.y, f.r, 0, 6.283);
        ctx.fillStyle = `rgba(120,124,134,${f.o * .45})`; ctx.fill();
      }
    }
    requestAnimationFrame(tick);
  })(0);
  return api;
})();

// ---------------------------------------------------------------- intro
let introDone = null;
function playIntro(thenTour) {
  const box = $("#intro");
  // restart the CSS animations of the lockup
  box.hidden = false; box.classList.remove("out");
  box.querySelectorAll(".lockup *").forEach(n => { n.style.animation = "none"; void n.offsetWidth; n.style.animation = ""; });
  introDone = () => { localStorage.setItem("e213_intro", "1"); if (thenTour && !localStorage.getItem("e213_tour")) setTimeout(startTour, 500); };
  setTimeout(finishIntro, 2900);
}
function finishIntro() {
  const box = $("#intro"); if (box.hidden || box.classList.contains("out")) return;
  box.classList.add("out"); setTimeout(() => box.hidden = true, 800);
  const d = introDone; introDone = null; d && d();
}
$("#introSkip").onclick = finishIntro;

// ---------------------------------------------------------------- guided tour
const STEPS = [
  { sel: "#composer", title: "Tell it what to do", text: "Type a task in plain words, like “make me a website about my cat”. The agent plans it and does it on this PC." },
  { sel: "#attachBtn", title: "Show it things", text: "Add pictures or videos, paste a screenshot, or just drop files anywhere. It looks at them before it starts." },
  { sel: "#modelBtn", title: "Pick a brain", text: "Use a free model that runs on your PC, or Claude, Gemini, and ChatGPT for harder jobs. You can switch any time." },
  { sel: "#composer", title: "New models, just ask", text: "Want another open-weight model? Tell the agent, e.g. “install a fast coding model and optimize it for my PC”. It checks your GPU and RAM, asks how you want it (speed or quality, context size, split into workers), downloads it, tunes offloading, and sets it up for you." },
  { sel: "#modeSeg", title: "Solo, Team, or Custom", text: "Run one model, a quick local team, or switch to Custom to run your own multi-level agent tree." },
  { sel: "#navArch", title: "Architecture Canvas", text: "Drop models on the canvas and wire them into a tree. Claude, Gemini and ChatGPT can lead each other and local Ollama workers; local models only lead local ones." },
  { sel: "#navSwarm", title: "Swarm & Watchdog", text: "Watch the shared Swarm Board, active Task Leases, live topology, and the zero-token Watchdog that catches stuck or looping agents." },
  { sel: "#permBtn", title: "You stay in charge", text: "Every command and file change waits for your OK. Allow once, always, or deny and tell it what to do instead." },
  { sel: "[data-tour=brakes]", title: "Emergency brake", text: "Stop ends the task (Esc). KILL stops all running commands and the model itself at once (Ctrl+Shift+K)." },
  { sel: "#openAccounts", title: "Connect accounts", text: "Sign into Claude or ChatGPT in the browser, connect Gemini through Google Antigravity, or add an API key. Credentials stay on this PC." },
  { sel: "[data-tour=recent]", title: "Your tasks", text: "Every task is saved here, so you can come back to it later. That's the whole tour." },
];
let tourI = 0;
function startTour() { tourI = 0; $("#tour").hidden = false; $("#tourDots").innerHTML = STEPS.map(() => "<i></i>").join(""); showStep(); }
function endTour() { $("#tour").hidden = true; localStorage.setItem("e213_tour", "1"); }
function showStep() {
  const st = STEPS[tourI], target = $(st.sel);
  if (!target || !target.offsetParent) { tourI < STEPS.length - 1 ? (tourI++, showStep()) : endTour(); return; }
  const r = target.getBoundingClientRect(), pad = 8, hole = $("#tourHole"), card = $("#tourCard");
  Object.assign(hole.style, { left: r.left - pad + "px", top: r.top - pad + "px", width: r.width + pad * 2 + "px", height: r.height + pad * 2 + "px" });
  $("#tourStep").textContent = `Step ${tourI + 1} of ${STEPS.length}`;
  $("#tourTitle").textContent = st.title; $("#tourText").textContent = st.text;
  card.classList.remove("swap"); void card.offsetWidth; card.classList.add("swap");
  $$("#tourDots i").forEach((d, i) => d.classList.toggle("on", i === tourI));
  $("#tourBack").style.visibility = tourI ? "visible" : "hidden";
  $("#tourNext").textContent = tourI === STEPS.length - 1 ? "Let's go" : "Next";
  const cw = 320, ch = card.offsetHeight || 190;
  let top = r.bottom + 18 + ch < innerHeight ? r.bottom + 18 : r.top - ch - 18;
  if (top < 10) top = Math.min(innerHeight - ch - 10, r.top);
  let left = Math.max(12, Math.min(innerWidth - cw - 12, r.left + r.width / 2 - cw / 2));
  if (r.width < 300 && r.left < 300 && top === r.top) left = r.right + 18;
  card.style.top = top + "px"; card.style.left = left + "px";
}
$("#tourNext").onclick = () => { if (tourI === STEPS.length - 1) endTour(); else { tourI++; showStep(); } };
$("#tourBack").onclick = () => { if (tourI) { tourI--; showStep(); } };
$("#tourSkip").onclick = endTour;
$("#replayTour").onclick = startTour;
addEventListener("resize", () => { if (!$("#tour").hidden) showStep(); });

// ---------------------------------------------------------------- boot
function connect(since) {
  if (S.es) S.es.close();
  S.es = new EventSource(`/api/events?since=${since}&token=${encodeURIComponent(TOKEN)}`);
  S.es.onmessage = m => handle(JSON.parse(m.data));
  S.es.onerror = () => { S.es.close(); setTimeout(() => connect(S.lastId), 1500); };
}
(async () => {
  window.E213Arch?.init({
    api,
    getDefaultWorkerModel: () => S.settings.worker_model,
    openChatView: () => setPage("chat"),
    openAgentLog: aid => setView(aid),
    onArchitecturesChanged: (list, activatedId) => {
      S.architectures = list || [];
      if (activatedId) { S.settings.architecture = activatedId; S.settings.mode = "custom"; }
      updateArchIndicators();
      applySettings();
    },
  });
  window.E213Swarm?.init({
    api,
    onSwarmSummary: sum => updateSwarmBadge(sum),
  });

  const st = await api("/api/state");
  S.update = st.update || {}; renderUpdate();
  S.settings = st.settings; S.accounts = st.accounts; S.sessions = st.sessions; S.current = st.current;
  S.architectures = st.architectures || [];
  updateSwarmBadge(st.swarm_summary);
  agent("main"); applySettings(); renderAccounts(); renderSessions(); setBusy(st.busy); updateEmpty();
  if (st.model_load) applyModelLoad(st.model_load, false);
  window.E213Arch?.sync({ architectures: S.architectures, accounts: S.accounts, activeId: S.settings.architecture || "" });
  connect(st.since);
  loadModels();
  if (location.search.includes("demo")) return; // ?demo: skip intro and tour (screenshots)
  if (!localStorage.getItem("e213_intro")) playIntro(true);
  else if (!localStorage.getItem("e213_tour")) setTimeout(startTour, 600);
})();
