/* Topology diagram (animated SVG) and the panels around it */
(function (global) {
  const NS = "http://www.w3.org/2000/svg";
  const AP = () => global.RS_AP_COLORS || {};
  const TYPE_STYLE = {
    internet: { fill: "#4f46e5", stroke: "#818cf8", label: "Internet" },
    gateway: { fill: "#0369a1", stroke: "#38bdf8", label: "Gateway" },
    core_switch: { fill: "#0f766e", stroke: "#2dd4bf", label: "Core switch" },
    access_switch: { fill: "#334155", stroke: "#94a3b8", label: "Switch" },
  };
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

  function el(name, attrs = {}, parent) {
    const e = document.createElementNS(NS, name);
    for (const [k, v] of Object.entries(attrs)) e.setAttribute(k, v);
    if (parent) parent.appendChild(e);
    return e;
  }

  function layout(topo) {
    const nodes = topo.nodes || [];
    const byId = Object.fromEntries(nodes.map((n) => [n.id, n]));
    const children = {};
    (topo.links || []).forEach((l) => { (children[l.from] = children[l.from] || []).push(l.to); });
    const switches = nodes.filter((n) => n.type === "access_switch");
    const aps = nodes.filter((n) => n.type === "ap");
    const order = [];
    const placed = new Set();
    const addAp = (id) => {
      if (placed.has(id) || !byId[id] || byId[id].type !== "ap") return;
      placed.add(id); order.push(byId[id]);
      (children[id] || []).forEach(addAp); // mesh children right after their parent
    };
    switches.forEach((s) => (children[s.id] || []).forEach(addAp));
    aps.forEach((a) => addAp(a.id));
    const slot = 112;
    const W = Math.max(760, order.length * slot + 60);
    const pos = {};
    order.forEach((a, i) => { pos[a.id] = { x: 30 + slot / 2 + i * slot + (W - 60 - order.length * slot) / 2, y: 395 }; });
    switches.forEach((s) => {
      const kids = (children[s.id] || []).filter((k) => pos[k]);
      const xs = kids.map((k) => pos[k].x);
      pos[s.id] = { x: xs.length ? xs.reduce((a, b) => a + b, 0) / xs.length : W / 2, y: 290 };
    });
    // spread switches that collide
    const sw = switches.map((s) => pos[s.id]).sort((a, b) => a.x - b.x);
    for (let i = 1; i < sw.length; i++) if (sw[i].x - sw[i - 1].x < 120) sw[i].x = sw[i - 1].x + 120;
    nodes.forEach((n) => {
      if (n.type === "internet") pos[n.id] = { x: W / 2, y: 42 };
      if (n.type === "gateway") pos[n.id] = { x: W / 2, y: 122 };
      if (n.type === "core_switch") pos[n.id] = { x: W / 2, y: 202 };
    });
    return { W, H: 460, pos, byId };
  }

  function render(svg, topo) {
    while (svg.firstChild) svg.removeChild(svg.firstChild);
    if (!topo || !topo.nodes) return;
    const { W, H, pos, byId } = layout(topo);
    svg.setAttribute("viewBox", `0 0 ${W} ${H}`);
    const defs = el("defs", {}, svg);
    const grad = el("linearGradient", { id: "inetGrad", x1: "0", y1: "0", x2: "1", y2: "1" }, defs);
    el("stop", { offset: "0", "stop-color": "#10b981" }, grad);
    el("stop", { offset: "1", "stop-color": "#4f46e5" }, grad);

    const gLinks = el("g", {}, svg);
    const gPackets = el("g", {}, svg);
    const gNodes = el("g", {}, svg);
    (topo.links || []).forEach((l, i) => {
      const a = pos[l.from], b = pos[l.to];
      if (!a || !b) return;
      const mesh = l.medium === "mesh";
      let d;
      if (mesh) {
        const my = Math.max(a.y, b.y) + 48;
        d = `M${a.x},${a.y + 22} C${a.x},${my} ${b.x},${my} ${b.x},${b.y + 22}`;
      } else {
        const y1 = a.y + 20, y2 = b.y - 22, ym = (y1 + y2) / 2;
        d = `M${a.x},${y1} C${a.x},${ym} ${b.x},${ym} ${b.x},${y2}`;
      }
      const id = `lnk${i}`;
      el("path", { id, d, class: `link ${l.medium || ""}` }, gLinks);
      const color = mesh ? "#38bdf8" : l.medium === "fiber" ? "#a5b4fc" : "#5eead4";
      const n = l.medium === "fiber" ? 2 : 1;
      for (let k = 0; k < n; k++) {
        const c = el("circle", { r: l.medium === "fiber" ? 3.4 : 2.8, fill: color, class: "packet", style: `color:${color}` }, gPackets);
        const am = el("animateMotion", {
          dur: `${(mesh ? 2.6 : 1.8 + (i % 5) * 0.25).toFixed(2)}s`, repeatCount: "indefinite",
          begin: `${((i * 0.37 + k * 0.9) % 2).toFixed(2)}s`, rotate: "auto",
        }, c);
        el("mpath", { href: `#${id}` }, am);
      }
    });

    let idx = 0;
    Object.values(byId).forEach((n) => {
      const p = pos[n.id];
      if (!p) return;
      const isAp = n.type === "ap";
      const st = n.status || "existing";
      const style = isAp ? { fill: AP()[st] || "#38bdf8", stroke: AP()[st] || "#38bdf8" } : TYPE_STYLE[n.type] || TYPE_STYLE.access_switch;
      const w = isAp ? 98 : n.type === "internet" ? 130 : n.type === "access_switch" ? 112 : 150, h = isAp ? 48 : 40;
      const g = el("g", { class: `node ${isAp && st !== "existing" ? "hl" : ""}`, style: `animation-delay:${(idx++ * 0.06).toFixed(2)}s;--glow:${style.stroke}` }, gNodes);
      el("rect", {
        x: p.x - w / 2, y: p.y - h / 2, width: w, height: h, rx: 10,
        fill: n.type === "internet" ? "url(#inetGrad)" : isAp ? hexA(style.fill, 0.2) : style.fill,
        stroke: style.stroke, "stroke-dasharray": isAp && st === "moved" ? "5 3" : "",
      }, g);
      const title = isAp ? `${n.id} · ${st}` : (n.label || style.label);
      const t = el("text", { x: p.x, y: p.y - (isAp ? 5 : 0) + 4, "text-anchor": "middle" }, g);
      t.textContent = title;
      if (!isAp) t.setAttribute("fill", "#fff");
      if (isAp) {
        const s = el("text", { x: p.x, y: p.y + 13, "text-anchor": "middle", class: "sub" }, g);
        s.textContent = `${n.band || ""} · ch ${n.channel ?? "?"}${n.backhaul === "mesh" ? " · mesh" : ""}`;
      }
      const tip = el("title", {}, g);
      tip.textContent = isAp ? `${n.id} (${st})\n${n.purpose || ""}\nserves: ${(n.serves || []).join(", ") || "existing coverage"}` : title;
    });
  }

  function hexA(hex, a) {
    const n = parseInt(hex.slice(1), 16);
    return `rgba(${(n >> 16) & 255},${(n >> 8) & 255},${n & 255},${a})`;
  }

  const SCHEME_LABEL = { flat_static: "Flat network · static routes", vlan: "VLANs + inter-VLAN routing", ospf: "OSPF between buildings" };

  function renderPanels(design, placement) {
    const topo = design.topology;
    const $ = (id) => document.getElementById(id);
    const routing = topo.routing || {};
    $("schemeName").textContent = SCHEME_LABEL[routing.scheme] || routing.scheme || "—";
    $("schemeRule").textContent = routing.reason || "";
    $("vlanList").innerHTML = (topo.vlans || []).map((v) => `<span class="vlan">VLAN ${v.id} · ${esc(v.name)}</span>`).join("");

    const aps = (topo.nodes || []).filter((n) => n.type === "ap");
    $("channelTable").innerHTML = `<tr><th>AP</th><th>Status</th><th>Band</th><th>Ch</th><th>Backhaul</th></tr>` +
      aps.map((a) => `<tr><td><b>${esc(a.id)}</b></td>
        <td><span class="tag" style="background:${AP()[a.status] || "#38bdf8"}">${esc(a.status)}</span></td>
        <td>${esc(a.band || "")}</td><td>${esc(a.channel ?? "")}</td><td>${esc(a.backhaul || "wired")}</td></tr>`).join("");
    $("actionList").innerHTML = (topo.actions || []).map((a) =>
      `<li><b>${esc(a.target)}</b> · ${esc(a.action)}</li>`).join("") || "<li class='muted'>Nothing to change.</li>";
    $("noteList").innerHTML = (topo.notes || []).map((n) => `<li>${esc(n)}</li>`).join("");

    const v = design.verification || { checks: [] };
    $("topoChecks").innerHTML = v.checks.map((c) =>
      `<li><span class="${c.ok ? "badge-pass" : "badge-fail"}">${c.ok ? "pass" : "fail"}</span><div><b>${esc(c.name)}</b>${c.detail && c.detail !== "[]" ? `<br><span class="muted small">${esc(c.detail)}</span>` : ""}</div></li>`).join("");
    const verdict = $("topoVerdict");
    verdict.hidden = false;
    verdict.className = "badge " + (v.passed ? "pass" : "fail");
    verdict.textContent = v.passed ? `✓ ${v.checks.length} checks passed` : `✗ ${v.checks.filter((c) => !c.ok).length} check(s) failed`;
    const tidy = design.tidy && design.tidy.length ? ` Code then set ${design.tidy.join(", ")}.` : "";
    const gaps = design.gaps && design.gaps.length ? ` (${design.gaps.join("; ")})` : "";
    const tries = design.retries ? ` on attempt ${design.retries + 1}` : "";
    const why = design.errors && design.errors.length ? ` Why: ${design.errors.join(" · ")}.` : "";
    const dfr = design.deferred && design.deferred.count
      ? ` Covers the ${(design.features && design.features.problem_areas || []).length} most important problem areas; ${design.deferred.count} smaller ones (${design.deferred.points} points) are deferred to a later phase.` : "";
    $("topoSource").textContent = `Designed by ${design.source}${tries}.${tidy}${gaps}${dfr} Every design is verified by code.` +
      (design.source.startsWith("rule-based designer (") || design.source.includes("(fallback:") ? why : "");
    renderCoverage($("coveragePanel"), placement);
  }

  function renderCoverage(el, p) {
    if (!el) return;
    if (!p || p.coverage_before == null) { el.innerHTML = ""; return; }
    const b = Math.round(p.coverage_before * 100), a = Math.round(p.coverage_after * 100);
    const m = p.model || {};
    el.innerHTML = `<div class="coverage-compare">
        <div><div class="muted small">Usable coverage now</div><div class="num">${b}%</div><div class="cov-bar"><i style="width:${b}%;background:#f59e0b"></i></div></div>
        <div class="delta">+${Math.max(0, a - b)}%</div>
        <div><div class="muted small">After the design</div><div class="num">${a}%</div><div class="cov-bar"><i style="width:${a}%;background:#22c55e"></i></div></div>
      </div>
      <p class="muted small" style="margin:10px 0 0">AP reach ${p.radius_m} m from a path-loss model
        ${m.fitted ? `fitted to ${m.fit_samples} of your readings (P0 ${m.P0_dbm} dBm, n ${m.path_loss_n})` : `with default constants (P0 ${m.P0_dbm} dBm, n ${m.path_loss_n})`}
        · ${p.needing} points needed help · ${p.capacity_relieved || 0} congested points relieved.</p>`;
  }

  global.RSTopo = { render, renderPanels, renderCoverage };
})(window);
