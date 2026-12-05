/* evening213 local: nudge effects.
   Line-drawn cowboy stick figures (one per active orchestrator, head = provider mark)
   ride in when an agent is nudged and crack the whip; when an agent is terminated
   the lead draws and fires. Pure SVG, ink on paper, colour only for the crack/shot. */
"use strict";
(() => {
  const NS = "http://www.w3.org/2000/svg";
  const queue = [];
  let running = false;
  const PROVIDER_NAMES = { anthropic: "Claude", gemini: "Gemini", openai: "ChatGPT", ollama: "Local" };

  const clamp = (v, a, b) => Math.max(a, Math.min(b, v));
  const ease = t => 1 - Math.pow(1 - clamp(t, 0, 1), 3);
  const escx = s => String(s ?? "").replace(/[&<>"]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));

  // Provider marks drawn as line glyphs inside the head circle (r = 11, centred at 0,0).
  function headMark(provider) {
    switch (provider) {
      case "anthropic": { // radial burst
        let d = "";
        for (let i = 0; i < 8; i++) {
          const a = (Math.PI * 2 * i) / 8 + Math.PI / 8;
          d += `M${(Math.cos(a) * 2.2).toFixed(2)},${(Math.sin(a) * 2.2).toFixed(2)}L${(Math.cos(a) * 7.4).toFixed(2)},${(Math.sin(a) * 7.4).toFixed(2)}`;
        }
        return `<path class="ink" style="stroke-width:1.9" d="${d}"/>`;
      }
      case "gemini": // four-point star
        return `<path class="ink-fill" d="M0,-8 C0.9,-2.2 2.2,-0.9 8,0 C2.2,0.9 0.9,2.2 0,8 C-0.9,2.2 -2.2,0.9 -8,0 C-2.2,-0.9 -0.9,-2.2 0,-8Z"/>`;
      case "openai": { // six-petal knot
        let p = "";
        for (let i = 0; i < 6; i++) p += `<ellipse class="ink" style="stroke-width:1.2" cx="0" cy="-3.6" rx="2.4" ry="4.1" transform="rotate(${i * 60})"/>`;
        return p;
      }
      case "ollama": // llama face
        return `<path class="ink" style="stroke-width:1.3" d="M-4.5,-3 L-5.5,-8.5 L-2.8,-5 M4.5,-3 L5.5,-8.5 L2.8,-5 M-5,-2 C-5,5 -3,7.5 0,7.5 C3,7.5 5,5 5,-2 C5,-5 -5,-5 -5,-2Z"/><circle class="ink-fill" cx="-2" cy="0" r="0.9"/><circle class="ink-fill" cx="2" cy="0" r="0.9"/><path class="ink" style="stroke-width:1.1" d="M-1.4,3.6 Q0,4.8 1.4,3.6"/>`;
      default: // the app itself (watchdog)
        return `<clipPath id="fxAppClip"><circle r="9.5"/></clipPath><image href="assets/logo-512.png" x="-10" y="-10" width="20" height="20" clip-path="url(#fxAppClip)"/>`;
    }
  }

  // A stick figure standing at (x, 0), facing right. pose: legs swing, right arm angle (radians from down), gun drawn.
  function cowboy(c, x, o) {
    const swing = o.swing || 0;
    const hip = [x, -30], sh = [x, -52], head = [x, -67];
    const legL = [x - 8 + swing, 0], legR = [x + 8 - swing, 0];
    const armBackHand = [x - 13, -34 + Math.abs(swing) * 0.3];
    const aa = o.armAngle ?? 0.35; // right (whip / gun) arm
    const hand = [sh[0] + Math.sin(aa) * 21, sh[1] + Math.cos(aa) * 21];
    let g = `<g opacity="${o.alpha.toFixed(3)}">`;
    // legs, body, arms
    g += `<path class="ink" d="M${legL}L${hip}L${legR}M${hip}L${sh}M${sh}L${armBackHand}M${sh}L${hand}"/>`;
    // belt + holster with revolver grip (empty holster once the gun is drawn)
    g += `<path class="ink" style="stroke-width:1.4" d="M${x - 7},${-31}L${x + 7},${-31}"/>`;
    g += `<path class="ink" style="stroke-width:1.4" d="M${x + 4},${-31}L${x + 10},${-31}L${x + 9},${-19}L${x + 5},${-19}Z"/>`;
    if (!o.gunDrawn) g += `<path class="ink" style="stroke-width:1.6" d="M${x + 6},${-31}L${x + 4},${-37}L${x + 8},${-38}"/>`;
    // head = provider mark in a ring, cowboy hat on top
    g += `<g transform="translate(${head[0]},${head[1]})"><circle class="paper-fill ink" r="11"/>${headMark(c.provider)}</g>`;
    g += `<path class="ink-fill" d="M${x - 8},${-76} Q${x - 9},${-89} ${x - 3},${-87} Q${x},${-85} ${x + 3},${-87} Q${x + 9},${-89} ${x + 8},${-76}Z"/>`;
    g += `<path class="ink" style="stroke-width:2.2" d="M${x - 16},${-74} Q${x},${-79} ${x + 16},${-74}"/>`;
    // whip handle or drawn revolver in the right hand
    if (o.gunDrawn) {
      g += `<path class="ink" style="stroke-width:2.4" d="M${hand[0] - 1},${hand[1]}L${hand[0] + 9},${hand[1] - 1}"/>`;
      g += `<path class="ink" style="stroke-width:1.6" d="M${hand[0]},${hand[1]}L${hand[0] - 1},${hand[1] + 5}"/>`;
    } else {
      const hx = hand[0] + Math.sin(aa) * 7, hy = hand[1] + Math.cos(aa) * 7;
      g += `<path class="ink" style="stroke-width:2.4" d="M${hand}L${hx},${hy}"/>`;
      o.whipTip && (g += `<path class="whip" d="M${hx},${hy} Q${o.whipCtrl} ${o.whipTip}"/>`);
      if (!o.whipTip) g += `<path class="whip" d="M${hx},${hy} q6,10 -2,16 q-8,5 -3,10"/>`; // coiled
    }
    // label
    g += `<text class="lbl" x="${x}" y="14" text-anchor="middle">${escx(c.label)}</text>`;
    return g + `</g>`;
  }

  function target(name, x, o) {
    const fall = o.fall || 0; // 0..1 rotate backwards around the feet
    const shake = o.shake || 0;
    const ax = x + shake;
    const arms = o.armsUp ? `M${ax},-52L${ax - 12},-68M${ax},-52L${ax + 12},-68` : `M${ax},-52L${ax - 11},-36M${ax},-52L${ax + 11},-36`;
    let g = `<g opacity="${o.alpha.toFixed(3)}"><g transform="rotate(${(fall * 88).toFixed(1)} ${x} 0)">`;
    g += `<path class="ink" d="M${ax - 8},0L${ax},-30L${ax + 8},0M${ax},-30L${ax},-52${arms}"/>`;
    g += `<circle class="paper-fill ink" cx="${ax}" cy="-64" r="10"/>`;
    if (o.xEyes) g += `<path class="ink" style="stroke-width:1.3" d="M${ax - 5},-67l3,3m0,-3l-3,3M${ax + 2},-67l3,3m0,-3l-3,3"/>`;
    else g += `<circle class="ink-fill" cx="${ax - 3.5}" cy="-65" r="1.1"/><circle class="ink-fill" cx="${ax + 3.5}" cy="-65" r="1.1"/>`;
    g += `</g><text class="lbl-ink" x="${x}" y="14" text-anchor="middle">${escx(name)}</text></g>`;
    return g;
  }

  function crack(x, y, k) {
    let d = "";
    for (let i = 0; i < 7; i++) {
      const a = (Math.PI * 2 * i) / 7;
      const r1 = 3 + k * 2, r2 = 7 + k * 6;
      d += `M${(x + Math.cos(a) * r1).toFixed(1)},${(y + Math.sin(a) * r1).toFixed(1)}L${(x + Math.cos(a) * r2).toFixed(1)},${(y + Math.sin(a) * r2).toFixed(1)}`;
    }
    return `<path class="crack" d="${d}"/>`;
  }

  function play(ev) {
    const stage = document.getElementById("fxStage");
    if (!stage || matchMedia("(prefers-reduced-motion: reduce)").matches) return Promise.resolve();
    const W = Math.max(360, stage.clientWidth), H = stage.clientHeight || 190, ground = H - 34;
    const svg = document.createElementNS(NS, "svg");
    svg.setAttribute("viewBox", `0 0 ${W} ${H}`);
    stage.appendChild(svg);

    const shoot = ev.kind === "shoot";
    const cows = (ev.cowboys && ev.cowboys.length ? ev.cowboys : [{ provider: "", name: "Watchdog", model: "" }]).slice(0, 5)
      .map(c => ({ ...c, label: PROVIDER_NAMES[c.provider] || "Watchdog" }));
    const tx = Math.min(W - 70, W * 0.64);
    const gap = 64;
    const ends = cows.map((_, i) => tx - 130 - i * gap);
    const starts = ends.map((e, i) => -60 - i * 40);
    const T_IN = 950;
    const LASH = 420, LASHES = [1100, 1560, 2020];
    const T_FADE = shoot ? 2500 : 2650, T_END = T_FADE + 600;
    const reason = ev.reason || (shoot ? "terminated" : "nudge");
    const t0 = performance.now();

    return new Promise(resolve => {
      function frame(now) {
        const t = now - t0;
        const alpha = t < T_FADE ? 1 : clamp(1 - (t - T_FADE) / 600, 0, 1);
        let out = `<line class="rule" x1="0" y1="${ground}" x2="${W}" y2="${ground}" opacity="${(alpha * 0.9).toFixed(2)}"/>`;
        out += `<text class="lbl" x="${W / 2}" y="16" text-anchor="middle" opacity="${alpha.toFixed(2)}">${escx((shoot ? "terminate · " : (ev.manual ? "manual nudge · " : "auto-nudge · ")) + reason)}</text>`;

        // target state
        let tShake = 0, armsUp = false, fall = 0, xEyes = false;
        const tipX = tx - 14, tipY = -50; // coordinates below are relative to the ground line
        let cowsSvg = "", fxSvg = "";

        cows.forEach((c, i) => {
          const walk = ease(t / (T_IN + i * 120));
          const x = starts[i] + (ends[i] - starts[i]) * walk;
          const walking = walk < 0.999;
          const o = { alpha, swing: walking ? Math.sin(t / 85 + i) * 8 : 0, armAngle: 0.35 };
          const sh = [x, -52];
          if (!shoot) {
            for (const L of LASHES) {
              const p = (t - L - i * 110) / LASH;
              if (p < 0 || p > 1) continue;
              const hand = (a) => [sh[0] + Math.sin(a) * 28, sh[1] + Math.cos(a) * 28];
              if (p < 0.35) { // wind up behind the head
                o.armAngle = 0.35 + (Math.PI - 0.6) * (p / 0.35);
                const hp = hand(o.armAngle);
                o.whipTip = `${hp[0] - 50},${hp[1] - 6}`;
                o.whipCtrl = `${hp[0] - 22},${hp[1] - 40}`;
              } else { // snap forward to the target
                const q = clamp((p - 0.35) / 0.3, 0, 1);
                o.armAngle = (Math.PI - 0.25) - (Math.PI - 0.25 - 1.45) * ease(q);
                const hp = hand(o.armAngle);
                const tip = [hp[0] - 50 + (tipX - hp[0] + 50) * ease(q), hp[1] - 6 + (tipY - hp[1] + 6) * ease(q)];
                o.whipTip = `${tip[0].toFixed(1)},${tip[1].toFixed(1)}`;
                o.whipCtrl = `${((hp[0] + tip[0]) / 2).toFixed(1)},${(Math.min(hp[1], tip[1]) - 34 * (1 - q) - 6).toFixed(1)}`;
                if (q >= 1 && p < 0.82) {
                  const k = (p - 0.65) / 0.17;
                  fxSvg += crack(tipX, tipY, k);
                  if (i === 0) fxSvg += `<text class="say" x="${tipX + 8}" y="${tipY - 16}" opacity="${(1 - k).toFixed(2)}">CRACK!</text>`;
                  tShake = Math.sin(t / 18) * 4; armsUp = true;
                }
              }
            }
          } else if (i === 0) {
            // the lead draws and fires
            const draw = clamp((t - 1000) / 300, 0, 1);
            if (draw > 0) { o.gunDrawn = true; o.armAngle = 0.35 + (Math.PI / 2 - 0.35) * ease(draw); }
            const fire = t - 1380;
            if (fire >= 0 && fire < 140) {
              const gx = sh[0] + 21 + 10, gy = sh[1];
              fxSvg += `<circle class="flash" cx="${gx + 4}" cy="${gy - 1}" r="${(5 + fire / 30).toFixed(1)}" opacity="${(1 - fire / 140).toFixed(2)}"/>`;
              fxSvg += `<line class="shot" x1="${gx + 6}" y1="${gy - 1}" x2="${tx - 10}" y2="-48"/>`;
            }
            if (fire >= 0 && fire < 900) fxSvg += `<text class="say bad" x="${sh[0] + 30}" y="${sh[1] - 22}" opacity="${clamp(1 - fire / 900, 0, 1).toFixed(2)}">BANG!</text>`;
            if (fire >= 80) { fall = ease((fire - 80) / 420); xEyes = true; armsUp = fire < 260; tShake = fire < 200 ? Math.sin(t / 15) * 3 : 0; }
          }
          cowsSvg += cowboy(c, x, o);
        });

        out += `<g transform="translate(0,${ground})">${target(ev.target_name || "agent", tx, { alpha, shake: tShake, armsUp, fall, xEyes })}${cowsSvg}${fxSvg}</g>`;
        svg.innerHTML = out;
        if (t < T_END) requestAnimationFrame(frame);
        else { svg.remove(); resolve(); }
      }
      requestAnimationFrame(frame);
    });
  }

  async function pump() {
    if (running) return;
    running = true;
    while (queue.length) {
      try { await play(queue.shift()); } catch (e) { /* never break the chat over an effect */ }
    }
    running = false;
  }

  window.E213FX = {
    play(ev) {
      if (queue.length >= 3) queue.shift();
      queue.push(ev);
      pump();
    },
  };
})();
