/* evening213 local — Architecture Canvas (Part 1: State, Validator, Palette & Presets) */
(function (global) {
  "use strict";

  const CLOUD_PROVS = new Set(["anthropic", "gemini", "openai", "e213"]);
  const PROV_LABELS = { ollama: "Local", anthropic: "Claude", gemini: "Gemini", openai: "ChatGPT", e213: "evening213 cloud" };
  const NODE_W = 218;
  const NODE_H = 74;

  const esc = s => String(s ?? "").replace(/[&<>"]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
  const provOf = ref => (ref && ref.includes(":") && ["ollama", "anthropic", "gemini", "openai", "e213"].includes(ref.split(":")[0])) ? ref.split(":")[0] : "ollama";
  const isCloud = ref => CLOUD_PROVS.has(provOf(ref));
  const shortName = ref => {
    const p = provOf(ref);
    const id = ref && ref.includes(":") ? ref.slice(p.length + 1) : (ref || "");
    return id.replace(/^[\w-]+\//, "");
  };

  const A = {
    host: null,
    architectures: [],
    models: {},
    accounts: {},
    activeId: "",
    draft: { id: "", name: "New architecture", nodes: [], edges: [] },
    selectedNode: null,
    selectedEdge: null,
    nodeStatus: {}, // node_id -> { status, agentId }
    dragging: null,
    connecting: null,
    validation: { valid: false, errors: [], nodeErrors: {} },
    inited: false,
  };

  function uid(prefix) {
    return prefix + Math.random().toString(36).slice(2, 8);
  }

  function validateDraft() {
    const nodes = A.draft.nodes || [];
    const edges = A.draft.edges || [];
    const errors = [];
    const nodeErrors = {};
    const mark = (nid, msg) => {
      if (!nodeErrors[nid]) nodeErrors[nid] = msg;
      if (!errors.includes(msg)) errors.push(msg);
    };

    if (!nodes.length) {
      return { valid: false, errors: ["Drop at least one model onto the canvas."], nodeErrors };
    }

    const byId = new Map(nodes.map(n => [n.id, n]));
    const kids = new Map(nodes.map(n => [n.id, []]));
    const parents = new Map(nodes.map(n => [n.id, []]));

    for (const e of edges) {
      if (!byId.has(e.from) || !byId.has(e.to)) continue;
      if (e.from === e.to) { mark(e.from, "A node cannot connect to itself."); continue; }
      kids.get(e.from).push(e.to);
      parents.get(e.to).push(e.from);
    }

    for (const [nid, ps] of parents) {
      if (ps.length > 1) mark(nid, `Has ${ps.length} parents; tree nodes can only have one.`);
    }

    for (const [pid, cs] of kids) {
      const seen = new Set();
      for (const cid of cs) {
        const lbl = (byId.get(cid).label || "").trim().toLowerCase();
        if (seen.has(lbl)) mark(cid, `Duplicate sibling name "${byId.get(cid).label}".`);
        seen.add(lbl);
      }
    }

    const roots = [...parents.entries()].filter(([, ps]) => ps.length === 0).map(([id]) => id);
    if (roots.length === 0) {
      errors.push("Cycle detected: there is no top node.");
      nodes.forEach(n => mark(n.id, "Part of a cycle with no top node."));
    } else if (roots.length > 1) {
      errors.push(`Must have exactly one top node (found ${roots.length}).`);
      roots.forEach(r => mark(r, "Multiple top nodes; connect under one chief."));
    } else {
      const visited = new Set();
      const stack = [roots[0]];
      while (stack.length) {
        const cur = stack.pop();
        if (visited.has(cur)) { mark(cur, "Cycle detected in tree."); continue; }
        visited.add(cur);
        for (const ch of kids.get(cur) || []) stack.push(ch);
      }
      for (const n of nodes) {
        if (!visited.has(n.id)) mark(n.id, "Disconnected or part of a cycle.");
      }
    }

    // HARD RULE: Claude / Gemini / ChatGPT may be led only by each other; a local model never leads a cloud model
    for (const n of nodes) {
      const prov = provOf(n.model);
      if (CLOUD_PROVS.has(prov)) {
        const who = PROV_LABELS[prov] || prov;
        const pid = (parents.get(n.id) || [])[0];
        const parent = pid ? byId.get(pid) : null;
        if (parent && parent.model && !isCloud(parent.model)) {
          mark(n.id, `${who} can't be led by a local model. Put it under Claude, ChatGPT or Gemini.`);
        }
        if (A.accounts[prov] && !A.accounts[prov].connected) {
          mark(n.id, `${who} is not connected in Accounts.`);
        }
      }
    }

    return { valid: errors.length === 0 && Object.keys(nodeErrors).length === 0, errors, nodeErrors };
  }

  function defaultLocalModel() {
    const local = (A.models.ollama && A.models.ollama.models) || [];
    const withTools = local.find(m => (m.caps || []).includes("tools")) || local[0];
    return withTools ? `ollama:${withTools.id}` : "";
  }

  function firstCloudModel(prov) {
    const g = A.models[prov];
    if (!g || !g.connected || !(g.models || []).length) return "";
    return `${prov}:${g.models[0].id}`;
  }

  function applyPreset(kind) {
    const local = defaultLocalModel();
    const claude = firstCloudModel("anthropic");
    const gemini = firstCloudModel("gemini");
    const gpt = firstCloudModel("openai");
    if (!local) return;
    if (kind === "local_team") {
      A.draft = {
        id: uid("arch_"), name: "Local Lead + 2 Workers",
        nodes: [
          { id: "n1", label: "Lead", model: local, x: 340, y: 60 },
          { id: "n2", label: "Builder", model: local, x: 180, y: 230 },
          { id: "n3", label: "Reviewer", model: local, x: 500, y: 230 },
        ],
        edges: [{ from: "n1", to: "n2" }, { from: "n1", to: "n3" }],
      };
    } else if (kind === "claude_team") {
      if (!claude) return;
      A.draft = {
        id: uid("arch_"), name: "Claude Chief + 2 Local",
        nodes: [
          { id: "n1", label: "Chief", model: claude, x: 340, y: 60 },
          { id: "n2", label: "Coder", model: local, x: 180, y: 230 },
          { id: "n3", label: "Tester", model: local, x: 500, y: 230 },
        ],
        edges: [{ from: "n1", to: "n2" }, { from: "n1", to: "n3" }],
      };
    } else if (kind === "gemini_team") {
      if (!gemini) return;
      A.draft = {
        id: uid("arch_"), name: "Gemini Chief + 2 Local",
        nodes: [
          { id: "n1", label: "Chief", model: gemini, x: 340, y: 60 },
          { id: "n2", label: "Coder", model: local, x: 180, y: 230 },
          { id: "n3", label: "Tester", model: local, x: 500, y: 230 },
        ],
        edges: [{ from: "n1", to: "n2" }, { from: "n1", to: "n3" }],
      };
    } else if (kind === "nested") {
      const sub = gemini || gpt;
      if (!claude || !sub) return;
      const subTitle = gemini ? "Gemini" : "ChatGPT";
      A.draft = {
        id: uid("arch_"), name: `Claude Chief + ${subTitle} Sub-lead`,
        nodes: [
          { id: "n1", label: "Chief", model: claude, x: 290, y: 40 },
          { id: "n2", label: "Backend", model: local, x: 36, y: 196 },
          { id: "n3", label: "QA", model: local, x: 280, y: 196 },
          { id: "n4", label: "Sub-lead", model: sub, x: 524, y: 196 },
          { id: "n5", label: "Frontend A", model: local, x: 396, y: 360 },
          { id: "n6", label: "Frontend B", model: local, x: 636, y: 360 },
        ],
        edges: [
          { from: "n1", to: "n2" }, { from: "n1", to: "n3" }, { from: "n1", to: "n4" },
          { from: "n4", to: "n5" }, { from: "n4", to: "n6" },
        ],
      };
    }
    A.selectedNode = null;
    A.selectedEdge = null;
    renderAll();
  }

  function renderPalette() {
    const pal = document.getElementById("archPalette");
    if (!pal) return;
    const groups = [
      ["ollama", "On this PC", "local"],
      ["anthropic", "Claude", "cloud"],
      ["gemini", "Gemini", "cloud"],
      ["openai", "ChatGPT", "cloud"],
      ...(A.accounts.e213 ? [["e213", "evening213 cloud", "cloud"]] : []),
    ];
    let html = "";
    for (const [prov, title, tag] of groups) {
      const g = A.models[prov] || {};
      const acc = A.accounts[prov] || {};
      const badge = acc.connected && acc.mode === "subscription" ? " · sub" : "";
      html += `<div><div class="pal-group-title"><span class="prov-dot ${prov}"></span>${title}${badge}</div><div class="pal-list">`;
      if (prov !== "ollama" && !g.connected) {
        html += `<div class="pal-empty">Not connected. Sign in or add key in Accounts.</div>`;
      } else if (!(g.models || []).length) {
        html += `<div class="pal-empty">${esc(g.error || "No models found.")}</div>`;
      } else {
        for (const m of g.models.slice(0, 24)) {
          const ref = `${prov}:${m.id}`;
          html += `<div class="pal-item" draggable="true" data-ref="${esc(ref)}" title="Drag onto canvas or click to add">
            <span class="pal-model">${esc(m.label || m.id)}</span>
            <span class="pal-tag">${tag}</span>
          </div>`;
        }
      }
      html += `</div></div>`;
    }

    const hasLocal = Boolean(defaultLocalModel());
    const hasClaude = Boolean(firstCloudModel("anthropic"));
    const hasGemini = Boolean(firstCloudModel("gemini"));
    const hasGpt = Boolean(firstCloudModel("openai"));
    const hasSub = hasGemini || hasGpt;
    const subName = hasGemini ? "Gemini" : "ChatGPT";
    html += `<div class="pal-presets">
      <div class="pal-group-title">Starter templates</div>
      <button class="preset-btn" data-preset="local_team" ${hasLocal ? "" : "disabled"}>Local Lead + 2 Workers<small>${hasLocal ? "Uses your installed Ollama model" : "Start Ollama to use"}</small></button>
      <button class="preset-btn" data-preset="claude_team" ${hasLocal && hasClaude ? "" : "disabled"}>Claude Chief + 2 Local<small>${hasClaude ? "Uses your connected Claude model" : "Connect Claude in Accounts first"}</small></button>
      <button class="preset-btn" data-preset="gemini_team" ${hasLocal && hasGemini ? "" : "disabled"}>Gemini Chief + 2 Local<small>${hasGemini ? "Uses your connected Gemini model" : "Connect Gemini in Accounts first"}</small></button>
      <button class="preset-btn" data-preset="nested" ${hasLocal && hasClaude && hasSub ? "" : "disabled"}>Claude + ${subName} Sub-lead<small>${hasClaude && hasSub ? "2-tier tree using connected models" : "Connect Claude & Gemini/ChatGPT first"}</small></button>
    </div>`;

    pal.innerHTML = html;
    pal.querySelectorAll(".pal-item").forEach(item => {
      item.addEventListener("dragstart", e => {
        e.dataTransfer.setData("text/e213-model", item.dataset.ref);
        e.dataTransfer.effectAllowed = "copy";
      });
      item.addEventListener("click", () => {
        addNodeAt(item.dataset.ref, 160 + (A.draft.nodes.length % 4) * 240, 80 + Math.floor(A.draft.nodes.length / 4) * 165);
      });
    });
    pal.querySelectorAll("[data-preset]").forEach(b => b.addEventListener("click", () => applyPreset(b.dataset.preset)));
  }

  function addNodeAt(modelRef, x, y) {
    const id = uid("n");
    const count = A.draft.nodes.length + 1;
    const cloud = isCloud(modelRef);
    const label = cloud ? (count === 1 ? "Chief" : `Sub-lead ${count}`) : `Worker ${count}`;
    A.draft.nodes.push({
      id, label, model: modelRef,
      x: Math.max(20, Math.round(x)),
      y: Math.max(20, Math.round(y)),
    });
    A.selectedNode = id;
    A.selectedEdge = null;
    renderAll();
  }

  function renderSelect() {
    const sel = document.getElementById("archSelect");
    const nameIn = document.getElementById("archName");
    if (!sel || !nameIn) return;
    const opts = A.architectures.map(a =>
      `<option value="${esc(a.id)}" ${a.id === A.draft.id ? "selected" : ""}>${esc(a.name)}${a.id === A.activeId ? " (active)" : ""}</option>`
    );
    if (!A.architectures.some(a => a.id === A.draft.id)) {
      opts.unshift(`<option value="${esc(A.draft.id)}" selected>${esc(A.draft.name)} (unsaved)</option>`);
    }
    sel.innerHTML = opts.join("");
    if (document.activeElement !== nameIn) nameIn.value = A.draft.name || "";
  }

  function renderValidation() {
    A.validation = validateDraft();
    const bar = document.getElementById("archValidation");
    const txt = document.getElementById("archValText");
    const bSave = document.getElementById("archSave");
    const bUse = document.getElementById("archUse");
    if (!bar || !txt) return;
    bar.classList.toggle("ok", A.validation.valid);
    bar.classList.toggle("bad", !A.validation.valid && A.draft.nodes.length > 0);
    txt.textContent = A.validation.valid
      ? `Valid tree (${A.draft.nodes.length} nodes, ${A.draft.edges.length} links). Ready to save.`
      : (A.validation.errors[0] || "Drag models from the left onto the canvas.");
    if (bSave) bSave.disabled = !A.validation.valid;
    if (bUse) bUse.disabled = !A.validation.valid;
  }

  function bezierPath(x1, y1, x2, y2) {
    const dy = Math.max(40, Math.abs(y2 - y1) * 0.55);
    return `M ${x1} ${y1} C ${x1} ${y1 + dy}, ${x2} ${y2 - dy}, ${x2} ${y2}`;
  }

  function renderEdges(previewPt) {
    const svg = document.getElementById("archEdges");
    if (!svg) return;
    const byId = new Map(A.draft.nodes.map(n => [n.id, n]));
    let out = `<defs><marker id="e213-arrow" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse"><path d="M 1 1 L 9 5 L 1 9 z" fill="currentColor"/></marker></defs>`;

    A.draft.edges.forEach((e, idx) => {
      const a = byId.get(e.from), b = byId.get(e.to);
      if (!a || !b) return;
      const d = bezierPath(a.x + NODE_W / 2, a.y + NODE_H, b.x + NODE_W / 2, b.y);
      const sel = A.selectedEdge === idx ? " selected" : "";
      out += `<g class="edge-grp${sel}" data-edge="${idx}"><path class="edge-hit" d="${d}"/><path class="edge-line" d="${d}" marker-end="url(#e213-arrow)"/></g>`;
    });

    if (A.connecting && previewPt) {
      const src = byId.get(A.connecting.from);
      if (src) {
        out += `<path class="edge-preview" d="${bezierPath(src.x + NODE_W / 2, src.y + NODE_H, previewPt.x, previewPt.y)}"/>`;
      }
    }
    svg.innerHTML = out;
    svg.querySelectorAll(".edge-grp").forEach(g => {
      g.addEventListener("mousedown", ev => {
        ev.stopPropagation();
        A.selectedEdge = Number(g.dataset.edge);
        A.selectedNode = null;
        renderEdges();
        updateNodeSelection();
      });
    });
  }

  function clearSnapLines() {
    document.querySelectorAll("#archStage .snap-line").forEach(n => n.remove());
  }

  function showSnapLine(axis, pos) {
    const stage = document.getElementById("archStage");
    if (!stage) return;
    const el = document.createElement("div");
    el.className = "snap-line " + axis;
    el.style[axis === "v" ? "left" : "top"] = pos + "px";
    stage.appendChild(el);
  }

  function updateNodeSelection() {
    document.querySelectorAll("#archStage .arch-node").forEach(el => {
      el.classList.toggle("selected", el.dataset.nid === A.selectedNode);
    });
  }

  function renderNodes() {
    const stage = document.getElementById("archStage");
    const empty = document.getElementById("archEmpty");
    if (!stage) return;
    stage.querySelectorAll(".arch-node").forEach(n => n.remove());
    if (empty) empty.hidden = A.draft.nodes.length > 0;

    for (const n of A.draft.nodes) {
      const err = A.validation.nodeErrors[n.id];
      const rt = A.nodeStatus[n.id];
      const cloud = isCloud(n.model);
      const box = document.createElement("div");
      box.className = "arch-node"
        + (A.selectedNode === n.id ? " selected" : "")
        + (err ? " invalid" : "")
        + (rt && rt.status ? " rt-" + rt.status : "");
      box.dataset.nid = n.id;
      box.style.left = n.x + "px";
      box.style.top = n.y + "px";
      box.innerHTML = `
        <div class="port-in"></div>
        <div class="node-top">
          <i class="sdot ${rt ? rt.status : ""}"></i>
          <span class="node-label" title="Double-click to rename">${esc(n.label)}</span>
          <span class="node-role-badge ${cloud ? "cloud" : ""}">${cloud ? "cloud" : "local"}</span>
        </div>
        <div class="node-model" title="${esc(n.model)}">${esc(shortName(n.model))}</div>
        ${err ? `<div class="node-err">${esc(err)}</div>` : ""}
        <div class="port-out" title="Drag to another node to connect"></div>`;

      // Drag node to move (with faint snap guides)
      box.addEventListener("mousedown", ev => {
        if (ev.target.closest(".port-out") || ev.target.closest("input")) return;
        ev.stopPropagation();
        A.selectedNode = n.id;
        A.selectedEdge = null;
        updateNodeSelection();
        renderEdges();
        const rect = stage.getBoundingClientRect();
        A.dragging = { node: n, dx: ev.clientX - rect.left - n.x, dy: ev.clientY - rect.top - n.y, moved: false };
      });

      // Click on running node jumps to its agent tab when not dragged
      box.addEventListener("click", () => {
        if (A.dragging && A.dragging.moved) return;
        const st = A.nodeStatus[n.id];
        if (st && st.agentId && A.host?.openAgentLog) A.host.openAgentLog(st.agentId);
      });

      // Double-click label to rename inline
      box.querySelector(".node-label").addEventListener("dblclick", ev => {
        ev.stopPropagation();
        const span = ev.currentTarget;
        const inp = document.createElement("input");
        inp.className = "node-label-input";
        inp.value = n.label;
        span.replaceWith(inp);
        inp.focus();
        inp.select();
        const commit = () => {
          n.label = inp.value.trim().slice(0, 40) || n.label;
          renderAll();
        };
        inp.addEventListener("blur", commit);
        inp.addEventListener("keydown", ke => {
          if (ke.key === "Enter") inp.blur();
          if (ke.key === "Escape") { inp.value = n.label; inp.blur(); }
        });
      });

      // Drag from bottom port handle to wire to another node
      box.querySelector(".port-out").addEventListener("mousedown", ev => {
        ev.stopPropagation();
        ev.preventDefault();
        A.connecting = { from: n.id };
      });

      stage.appendChild(box);
    }
  }

  function renderAll() {
    renderValidation();
    renderSelect();
    renderNodes();
    renderEdges();
  }

  function bindEvents() {
    if (A.inited) return;
    A.inited = true;
    const stage = document.getElementById("archStage");
    if (!stage) return;

    stage.addEventListener("dragover", e => {
      if (e.dataTransfer.types.includes("text/e213-model")) {
        e.preventDefault();
        stage.classList.add("drag-over");
      }
    });
    stage.addEventListener("dragleave", () => stage.classList.remove("drag-over"));
    stage.addEventListener("drop", e => {
      const ref = e.dataTransfer.getData("text/e213-model");
      if (!ref) return;
      e.preventDefault();
      e.stopPropagation();
      stage.classList.remove("drag-over");
      const r = stage.getBoundingClientRect();
      addNodeAt(ref, e.clientX - r.left - NODE_W / 2, e.clientY - r.top - NODE_H / 2);
    });
    stage.addEventListener("mousedown", () => {
      A.selectedNode = null;
      A.selectedEdge = null;
      updateNodeSelection();
      renderEdges();
    });

    window.addEventListener("mousemove", e => {
      if (A.dragging) {
        const r = stage.getBoundingClientRect();
        let nx = Math.max(12, Math.round(e.clientX - r.left - A.dragging.dx));
        let ny = Math.max(12, Math.round(e.clientY - r.top - A.dragging.dy));
        clearSnapLines();
        for (const other of A.draft.nodes) {
          if (other.id === A.dragging.node.id) continue;
          if (Math.abs(nx - other.x) <= 9) { nx = other.x; showSnapLine("v", nx + NODE_W / 2); }
          if (Math.abs(ny - other.y) <= 9) { ny = other.y; showSnapLine("h", ny + NODE_H / 2); }
        }
        A.dragging.node.x = nx;
        A.dragging.node.y = ny;
        A.dragging.moved = true;
        const el = stage.querySelector(`.arch-node[data-nid="${A.dragging.node.id}"]`);
        if (el) { el.style.left = nx + "px"; el.style.top = ny + "px"; }
        renderEdges();
      } else if (A.connecting) {
        const r = stage.getBoundingClientRect();
        renderEdges({ x: e.clientX - r.left, y: e.clientY - r.top });
        stage.querySelectorAll(".arch-node").forEach(el => {
          const hit = el.dataset.nid !== A.connecting.from && el.matches(":hover");
          el.classList.toggle("connect-target", hit);
        });
      }
    });

    window.addEventListener("mouseup", e => {
      if (A.dragging) { clearSnapLines(); A.dragging = null; }
      if (A.connecting) {
        const target = e.target.closest?.(".arch-node");
        if (target && target.dataset.nid && target.dataset.nid !== A.connecting.from) {
          const exists = A.draft.edges.some(ed => ed.from === A.connecting.from && ed.to === target.dataset.nid);
          if (!exists) A.draft.edges.push({ from: A.connecting.from, to: target.dataset.nid });
        }
        stage.querySelectorAll(".arch-node").forEach(el => el.classList.remove("connect-target"));
        A.connecting = null;
        renderAll();
      }
    });

    document.addEventListener("keydown", e => {
      const archView = document.getElementById("archView");
      if (!archView || archView.hidden) return;
      if (["INPUT", "TEXTAREA", "SELECT"].includes(document.activeElement?.tagName)) return;
      if (e.key === "Backspace" || e.key === "Delete") {
        if (A.selectedNode) {
          e.preventDefault();
          const id = A.selectedNode;
          A.draft.nodes = A.draft.nodes.filter(n => n.id !== id);
          A.draft.edges = A.draft.edges.filter(ed => ed.from !== id && ed.to !== id);
          A.selectedNode = null;
          renderAll();
        } else if (A.selectedEdge !== null) {
          e.preventDefault();
          A.draft.edges.splice(A.selectedEdge, 1);
          A.selectedEdge = null;
          renderAll();
        }
      }
    });

    document.getElementById("archName").addEventListener("input", e => { A.draft.name = e.target.value; });
    document.getElementById("archSelect").addEventListener("change", e => {
      const hit = A.architectures.find(a => a.id === e.target.value);
      if (hit) { A.draft = JSON.parse(JSON.stringify(hit)); A.selectedNode = null; A.selectedEdge = null; renderAll(); }
    });
    document.getElementById("archNew").addEventListener("click", () => {
      A.draft = { id: uid("arch_"), name: "New architecture", nodes: [], edges: [] };
      A.selectedNode = null; A.selectedEdge = null; renderAll();
    });
    document.getElementById("archDelete").addEventListener("click", async () => {
      if (!A.draft.id) return;
      const saved = A.architectures.some(a => a.id === A.draft.id);
      if (saved && !confirm(`Delete architecture "${A.draft.name}"?`)) return;
      if (saved && A.host?.api) {
        const r = await A.host.api("/api/architectures/delete", { id: A.draft.id });
        if (r.architectures) A.architectures = r.architectures;
      }
      A.draft = A.architectures[0] ? JSON.parse(JSON.stringify(A.architectures[0])) : { id: uid("arch_"), name: "New architecture", nodes: [], edges: [] };
      A.host?.onArchitecturesChanged?.(A.architectures);
      renderAll();
    });

    const saveFlow = async activate => {
      renderValidation();
      if (!A.validation.valid || !A.host?.api) return;
      const r = await A.host.api("/api/architectures/save", { architecture: A.draft, activate });
      if (!r.ok) {
        document.getElementById("archValText").textContent = r.error || "Could not save architecture.";
        document.getElementById("archValidation").className = "arch-validation bad";
        return;
      }
      A.architectures = r.architectures || A.architectures;
      A.draft = JSON.parse(JSON.stringify(r.architecture));
      if (activate) A.activeId = r.architecture.id;
      A.host?.onArchitecturesChanged?.(A.architectures, activate ? r.architecture.id : null);
      renderAll();
      if (activate) A.host?.openChatView?.();
    };
    document.getElementById("archSave").addEventListener("click", () => saveFlow(false));
    document.getElementById("archUse").addEventListener("click", () => saveFlow(true));
  }

  global.E213Arch = {
    init(host) { A.host = host; bindEvents(); },
    sync({ architectures, models, accounts, activeId }) {
      if (architectures) A.architectures = architectures;
      if (models) A.models = models;
      if (accounts) A.accounts = accounts;
      if (activeId !== undefined) A.activeId = activeId;
      if (!A.draft.id) {
        const initial = A.architectures.find(a => a.id === A.activeId) || A.architectures[0];
        A.draft = initial ? JSON.parse(JSON.stringify(initial)) : { id: uid("arch_"), name: "New architecture", nodes: [], edges: [] };
      }
      renderPalette();
      renderAll();
    },
    setNodeStatus(nodeId, status, agentId) {
      if (!nodeId) return;
      A.nodeStatus[nodeId] = { status, agentId };
      const el = document.querySelector(`#archStage .arch-node[data-nid="${nodeId}"]`);
      if (el) {
        el.classList.remove("rt-working", "rt-waiting", "rt-done", "rt-error", "rt-stopped", "rt-idle");
        if (status) el.classList.add("rt-" + status);
        const dot = el.querySelector(".sdot");
        if (dot) dot.className = "sdot " + (status || "");
      }
    },
    clearStatuses() {
      A.nodeStatus = {};
      renderNodes();
    },
    getArchitectures() { return A.architectures; },
  };
})(window);
