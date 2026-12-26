/* RouteSense dashboard shell */
(function () {
  const $ = (id) => document.getElementById(id);
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const fmt = (v, u, d = 1) => (v === null || v === undefined) ? "n/a" : `${Math.round(v * 10 ** d) / 10 ** d}${u ? " " + u : ""}`;
  const ZC = () => window.RS_ZONE_COLORS;
  const ZLABEL = { "green-good": "Good", "green-congested": "Congested", yellow: "Weak signal", red: "No internet" };
  const ZCLASS = { "green-good": "good", "green-congested": "congested", yellow: "weak", red: "dead" };

  const state = {
    surveyId: null, surveys: [], period: "all", metric: "connectivity",
    thresholds: { weak_rssi_dbm: -70, poor_dl_mbps: 10, grid_n: 56 },
    zones: [], placement: null, design: null, report: null, tab: "survey",
    dirty: true, topoDirty: true, timer: null, cfg: {},
  };
  let resMap = null, topoMap = null;

  // ---------- helpers
  function toast(msg, bad) {
    const t = $("toast");
    t.textContent = msg; t.className = "toast" + (bad ? " bad" : ""); t.hidden = false;
    clearTimeout(toast._t); toast._t = setTimeout(() => { t.hidden = true; }, 3800);
  }
  function setProgress(wrap, fill, label, show, pct, text) {
    $(wrap).classList.toggle("show", !!show);
    $(fill).style.width = `${Math.max(0, Math.min(100, pct || 0))}%`;
    $(label).textContent = text || "";
  }
  function params() {
    return { survey_id: state.surveyId || undefined, period: state.period, weak_rssi_dbm: state.thresholds.weak_rssi_dbm, poor_dl_mbps: state.thresholds.poor_dl_mbps };
  }
  function bump(id, value) {
    const el = $(id);
    if (el.textContent !== String(value)) {
      el.textContent = value;
      el.classList.remove("bump"); void el.offsetWidth; el.classList.add("bump");
    }
  }
  function download(blob, name) {
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob); a.download = name; a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 2000);
  }

  // ---------- theme & tabs
  function initTheme() {
    let saved = "dark";
    try { saved = localStorage.getItem("rs-theme") || "dark"; } catch (_) {}
    document.documentElement.dataset.theme = saved;
    $("btnTheme").addEventListener("click", () => {
      const next = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
      document.documentElement.dataset.theme = next;
      try { localStorage.setItem("rs-theme", next); } catch (_) {}
    });
  }

  function showTab(name) {
    state.tab = name;
    document.querySelectorAll(".tab").forEach((b) => b.classList.toggle("active", b.dataset.tab === name));
    document.querySelectorAll(".panel").forEach((p) => p.classList.toggle("active", p.id === "panel-" + name));
    if (name === "survey") RSSurvey.map.invalidate();
    if (name === "map") { ensureResMap(); resMap.invalidate(); if (state.dirty) refreshResults(); }
    if (name === "topology") { ensureTopoMap(); topoMap.invalidate(); if (state.surveyId && (state.topoDirty || !state.design || !state.design.topology)) design(); }
  }

  // ---------- summary
  async function refreshSummary() {
    if (!state.surveyId) { renderSummary({}); return; }
    try { renderSummary(await RSApi.get("/api/summary", params())); } catch (_) {}
  }
  function renderSummary(s) {
    bump("statReadings", s.readings ?? 0);
    bump("statGood", s.pct_good == null ? "—" : `${s.pct_good}%`);
    bump("statDead", s.dead_zones ?? 0);
    bump("statPerUser", s.avg_per_user_speed == null ? "—" : `${s.avg_per_user_speed} Mbps`);
  }

  // ---------- results map
  function ensureResMap() {
    if (resMap) return;
    resMap = new RSMap("map", { basemap: $("baseSel").value, center: state.center, zoom: state.zoom });
    resMap.setOpacity(Number($("heatOpacity").value) / 100);
    resMap.onPointHover = (z) => hoverCard(z);
    resMap.onPointClick = (z) => showDetail(z);
  }

  function hoverCard(z) {
    const el = $("hoverCard");
    if (!z) { el.hidden = true; return; }
    el.hidden = false;
    el.innerHTML = `<b>${esc(z.point)}</b> <span class="zone-chip"><span class="swatch ${ZCLASS[z.zone]}"></span>${ZLABEL[z.zone]}</span>
      <div class="kv">
        <span>Signal</span><span>${fmt(z.rssi_dbm, "dBm", 0)}</span>
        <span>Download</span><span>${fmt(z.dl_mbps, "Mbps")}</span>
        <span>Upload</span><span>${fmt(z.ul_mbps, "Mbps")}</span>
        <span>Latency</span><span>${fmt(z.ext_latency_ms, "ms", 0)}</span>
        <span>Jitter</span><span>${fmt(z.jitter_ms, "ms")}</span>
        <span>Users (est.)</span><span>${z.estimated_users ?? "n/a"}</span>
        <span>Channel</span><span>${esc(z.band || "")} ${esc(z.channel || "")}</span>
      </div>${z.zone !== "green-good" ? `<div class="muted small" style="margin-top:6px">${esc(z.cause)}</div>` : ""}`;
  }

  function showMapState(kind, title, msg) {
    const box = $("mapState");
    box.hidden = kind === "ok";
    $("mapSpinner").style.display = kind === "loading" ? "block" : "none";
    $("mapStateTitle").textContent = title || "";
    $("mapStateMsg").textContent = msg || "";
    $("btnStartEmpty").hidden = kind !== "empty";
  }

  async function refreshResults() {
    ensureResMap();
    state.dirty = false;
    if (!state.surveyId) { showMapState("empty", "No survey yet", "Start an automatic survey on the Live survey tab."); renderSide([], null); return; }
    showMapState("loading", "Loading survey…", "");
    try {
      const p = params();
      const [zones, causes, track] = await Promise.all([
        RSApi.get("/api/zones", p), RSApi.get("/api/causes", p),
        RSApi.get(`/api/surveys/${state.surveyId}/track`).catch(() => []),
      ]);
      state.zones = zones || [];
      renderSide(state.zones, causes);
      if (!state.zones.length) { showMapState("empty", "Nothing measured yet", "Walk with the survey running and samples will appear here."); return; }
      showMapState("ok");
      resMap.fitted = false;
      resMap.setTrack(track);
      resMap.setPoints(state.zones);
      if (!track.length) resMap.fitTo(state.zones.filter((z) => z.lat != null).map((z) => [z.lat, z.lon]));
      resMap.invalidate();
      await loadHeat();
      await loadAPs();
    } catch (err) {
      showMapState("error", "Could not load the survey", err.message);
    }
  }

  async function loadHeat() {
    setProgress("jobProgress", "jobProgressFill", "jobProgressLabel", true, 5, "Interpolating heatmap…");
    try {
      const job = await RSApi.post("/api/jobs/heatmap", { survey_id: state.surveyId, period: state.period, metric: state.metric, thresholds: state.thresholds });
      const done = await RSApi.pollJob(job.job_id, {
        onProgress: (j) => setProgress("jobProgress", "jobProgressFill", "jobProgressLabel", true, j.progress, j.message),
      });
      const scale = resMap.setHeat(done.result, state.metric);
      $("heatLegend").innerHTML = scale ? resMap.legendHtml(state.metric) : "";
    } catch (err) {
      $("heatLegend").innerHTML = `<div class="heat-scale">No ${esc(state.metric)} data to interpolate.</div>`;
      resMap.setHeat(null);
    }
    setProgress("jobProgress", "jobProgressFill", "jobProgressLabel", false);
  }

  async function loadAPs() {
    try {
      if (!state.placement) {
        state.placement = await RSApi.post("/api/placement", { survey_id: state.surveyId, period: state.period, thresholds: state.thresholds });
      }
      const nodes = state.design ? state.design.topology.nodes
        : (state.placement.existing || []).map((e) => ({ ...e, type: "ap", status: "existing" }));
      resMap.setAPs(nodes, { radius: state.placement.radius_m || 15 });
    } catch (_) { /* optional layer */ }
  }

  function renderSide(zones, causes) {
    const counts = { "green-good": 0, "green-congested": 0, yellow: 0, red: 0 };
    zones.forEach((z) => { counts[z.zone] = (counts[z.zone] || 0) + 1; });
    const total = zones.length || 1;
    let off = 0;
    const C = 2 * Math.PI * 44;
    $("zoneDonut").innerHTML = `<circle cx="60" cy="60" r="44" stroke="var(--bg-muted)"></circle>` +
      Object.entries(counts).map(([k, n]) => {
        const len = (n / total) * C;
        const s = `<circle cx="60" cy="60" r="44" stroke="${ZC()[k]}" stroke-dasharray="${len} ${C - len}" stroke-dashoffset="${-off}" transform="rotate(-90 60 60)"></circle>`;
        off += len; return s;
      }).join("") + `<text x="60" y="62" text-anchor="middle">${zones.length}</text><text x="60" y="76" text-anchor="middle" class="sub">points</text>`;
    $("donutLegend").innerHTML = Object.entries(counts).map(([k, n]) =>
      `<li><span class="swatch ${ZCLASS[k]}"></span>${ZLABEL[k]}<b>${n}</b></li>`).join("");

    const layers = (causes && causes.layers) || {};
    const labels = { wireless: "Wireless link", campus: "Campus network", external: "Internet / ISP" };
    const probTotal = Object.keys(labels).reduce((a, k) => a + (layers[k] || 0), 0) || 1;
    $("causeBars").innerHTML = Object.entries(labels).map(([k, l]) => {
      const n = layers[k] || 0, pct = Math.round(n / probTotal * 100);
      return `<div class="cause-bar-row"><div style="display:flex;justify-content:space-between"><span>${l}</span><span class="muted">${n} · ${pct}%</span></div>
        <div class="cause-bar-track"><div class="cause-bar-fill" style="width:${pct}%"></div></div></div>`;
    }).join("");

    const probs = zones.filter((z) => z.zone !== "green-good")
      .sort((a, b) => (a.priority - b.priority) || (["red", "yellow", "green-congested"].indexOf(a.zone) - ["red", "yellow", "green-congested"].indexOf(b.zone)));
    $("zoneList").innerHTML = probs.length ? probs.slice(0, 120).map((z) => `
      <li data-point="${esc(z.point)}"><div class="title"><span>${esc(z.point)}</span>
        <span class="zone-chip"><span class="swatch ${ZCLASS[z.zone]}"></span>${ZLABEL[z.zone]}</span></div>
        <div class="meta">${esc(z.cause)}${z.zone === "red" ? ` · traffic ${esc(z.traffic || "n/a")}` : ""}</div></li>`).join("")
      : `<li class="muted">No problem points. Everything measured is green-good.</li>`;
    $("zoneList").querySelectorAll("li[data-point]").forEach((li) => li.addEventListener("click", () => {
      const z = zones.find((x) => x.point === li.dataset.point);
      if (z) { showDetail(z); if (resMap && z.lat != null) resMap.map.flyTo([z.lat, z.lon], 19, { duration: 0.8 }); }
    }));
  }

  function showDetail(z) {
    const el = $("zoneDetail");
    el.hidden = false;
    el.innerHTML = `<h2 class="section-title">${esc(z.point)} <span class="zone-chip"><span class="swatch ${ZCLASS[z.zone]}"></span>${ZLABEL[z.zone]}</span></h2>
      <div class="detail-kv">
        <div><small>Signal</small><b>${fmt(z.rssi_dbm, "dBm", 0)}</b></div><div><small>Download / upload</small><b>${fmt(z.dl_mbps)} / ${fmt(z.ul_mbps)} Mbps</b></div>
        <div><small>Latency / jitter</small><b>${fmt(z.ext_latency_ms, "", 0)} / ${fmt(z.jitter_ms)} ms</b></div><div><small>Gateway latency</small><b>${fmt(z.gw_latency_ms, "ms")}</b></div>
        <div><small>DNS</small><b>${fmt(z.dns_ms, "ms", 0)}</b></div><div><small>Users on AP (est.)</small><b>${z.estimated_users ?? "n/a"}</b></div>
        <div><small>Congestion</small><b>${fmt(z.congestion, "", 2)}</b></div><div><small>Radio</small><b>${esc(z.band || "")} ch ${esc(z.channel || "?")}</b></div>
      </div>
      <p style="margin:6px 0"><b>Cause:</b> ${esc(z.cause)}</p><p style="margin:0" class="muted"><b>Action:</b> ${esc(z.action || "No action needed.")}</p>`;
    document.querySelectorAll("#zoneList li").forEach((li) => li.classList.toggle("active", li.dataset.point === z.point));
  }

  // ---------- topology
  function ensureTopoMap() {
    if (topoMap) return;
    topoMap = new RSMap("topoMap", { basemap: "dark", center: state.center, zoom: state.zoom });
    topoMap.onApDrag = (aps) => {
      clearTimeout(state.timer);
      state.timer = setTimeout(() => design(aps.map((a) => ({
        id: a.id, lat: a.status === "moved" && a.moved_from ? a.moved_from.lat : a.lat,
        lon: a.status === "moved" && a.moved_from ? a.moved_from.lon : a.lon,
        kind: a.status === "existing" || a.status === "moved" ? "existing" : "suggested",
      }))), 250);
    };
  }

  function designProgress(on) {
    clearInterval(state.designTick);
    if (!on) { setProgress("topoProgress", "topoProgressFill", "topoProgressLabel", false, 0, ""); return; }
    const model = state.models && !["rules", "optimal"].includes(state.models.topology_designer);
    const who = model ? `Your trained model (${state.models.topology_model}) is designing the network` : "Designing the network";
    const expect = model ? 150 : 5;   // seconds: CPU model vs rules
    const t0 = Date.now();
    const tick = () => {
      const s = Math.round((Date.now() - t0) / 1000);
      const clock = `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
      setProgress("topoProgress", "topoProgressFill", "topoProgressLabel", true, Math.min(95, 100 * s / expect),
        `${who}… ${clock}` + (model ? " · usually 2 to 3 min on this laptop, then every design is checked by code" : ""));
    };
    tick();
    state.designTick = setInterval(tick, 1000);
  }

  async function design(routers) {
    if (!state.surveyId) return;
    if (state.designing) { toast("A design is already running. It will appear here when it is ready."); return; }
    ensureTopoMap();
    state.designing = true;
    const forSurvey = state.surveyId;
    $("btnDesign").disabled = true;
    designProgress(true);
    try {
      const body = { survey_id: state.surveyId, period: state.period, thresholds: state.thresholds };
      if (routers) body.routers = routers;
      const res = await RSApi.post("/api/topology", body);
      if (state.surveyId !== forSurvey) return;   // user switched survey while the model was working
      state.design = res; state.placement = res.placement; state.topoDirty = false;
      $("topoEmpty").hidden = true; $("topoBody").hidden = false;
      RSTopo.render($("topoSvg"), res.topology);
      RSTopo.renderPanels(res, res.placement);
      topoMap.invalidate();
      if (!routers) { topoMap.fitted = false; topoMap.setTrack([]); }
      if (!state.zones.length) state.zones = await RSApi.get("/api/zones", params());
      topoMap.setPoints(state.zones, { fit: !routers });
      topoMap.setAPs(res.topology.nodes, { radius: res.placement.radius_m || 15, draggable: true });
      if (!routers) {
        const ll = res.topology.nodes.filter((n) => n.lat != null).map((n) => [n.lat, n.lon])
          .concat(state.zones.filter((z) => z.lat != null).map((z) => [z.lat, z.lon]));
        setTimeout(() => { topoMap.map.invalidateSize(); topoMap.fitTo(ll); }, 120);
      }
      if (resMap) resMap.setAPs(res.topology.nodes, { radius: res.placement.radius_m || 15 });
    } catch (err) {
      toast(err.message, true);
    } finally {
      state.designing = false;
      designProgress(false);
      $("btnDesign").disabled = false;
      if (state.surveyId !== forSurvey && state.tab === "topology") setTimeout(() => design(), 0);
    }
  }

  // ---------- report
  async function generateReport() {
    if (!state.surveyId) { toast("Select or run a survey first.", true); return; }
    $("reportEmpty").hidden = true;
    setProgress("reportProgress", "reportProgressFill", "reportProgressLabel", true, 5, "Designing topology and writing the report…");
    const payload = { survey_id: state.surveyId, period: state.period, thresholds: state.thresholds, mock: $("chkMock").checked };
    try {
      const job = await RSApi.post("/api/jobs/report", payload);
      const done = await RSApi.pollJob(job.job_id, {
        timeout: 240000,
        onProgress: (j) => setProgress("reportProgress", "reportProgressFill", "reportProgressLabel", true, j.progress, j.message),
      });
      state.report = done.result;
      renderReport(done.result);
    } catch (err) {
      $("reportEmpty").hidden = false;
      $("reportEmpty").querySelector("h3").textContent = "Report failed";
      $("reportEmpty").querySelector("p").textContent = err.message;
    } finally {
      setProgress("reportProgress", "reportProgressFill", "reportProgressLabel", false);
    }
  }

  function renderReport(res) {
    const r = res.report || {};
    $("reportBody").hidden = false;
    $("reportText").textContent = r.summary || "";
    $("reportMeta").textContent = `Written by ${res.source}${res.retries ? ` (revised ${res.retries}×)` : ""} · topology by ${res.topology ? res.topology.source : "?"}` +
      (res.llm_error ? ` · LLM error: ${res.llm_error}` : "");
    const ins = r.zone_insights || {};
    const cards = [["red", "Dead zones", ins.red], ["yellow", "Weak signal", ins.yellow], ["green-congested", "Congested", ins.green_congested], ["green-good", "Healthy", ins.green_good]];
    $("insightGrid").innerHTML = cards.map(([z, t, text]) =>
      `<div class="insight" style="--c:${ZC()[z]}"><h4><span class="swatch ${ZCLASS[z]}"></span>${t}</h4>${esc(text || "—")}</div>`).join("");
    $("reportProblems").innerHTML = (r.problems || []).map((p) => {
      const pts = p.points || [p.point];
      return `<li><span class="badge-fail" style="background:${ZC()[p.zone] || "#ef4444"}33;color:${ZC()[p.zone] || "#ef4444"}">${esc(ZLABEL[p.zone] || p.zone || "issue")}</span>
        <div><b>${esc(p.issue)}</b><br><span class="muted small">${esc(p.cause)} · ${pts.length} point(s): ${esc(pts.slice(0, 6).join(", "))}${pts.length > 6 ? "…" : ""}</span></div></li>`;
    }).join("") || "<li class='muted'>No problems.</li>";
    $("reportSolutions").innerHTML = (r.solutions || []).map((s) =>
      `<li><span class="badge-pass">${esc(s.router || "fix")}</span><div>${esc(s.action)}<br><span class="muted small">${(s.points || []).length} point(s)</span></div></li>`).join("") || "<li class='muted'>No changes needed.</li>";
    const v = res.verification || { checks: [] };
    $("verifyMeta").textContent = v.passed ? `All ${v.checks.length} checks passed.` : `${v.checks.filter((c) => !c.ok).length} of ${v.checks.length} checks failed.`;
    $("verifyList").innerHTML = v.checks.map((c) =>
      `<li><span class="${c.ok ? "badge-pass" : "badge-fail"}">${c.ok ? "pass" : "fail"}</span><div><b>${esc(c.name)}</b>${c.detail && c.detail !== "[]" ? `<br><span class="muted small">${esc(c.detail)}</span>` : ""}</div></li>`).join("");
    if (res.topology && !state.design) {
      state.design = res.topology;
    }
  }

  // ---------- exports
  async function exportFile(url, name) {
    try {
      $("exportMsg").textContent = "Preparing…";
      const res = await fetch(url);
      if (!res.ok) throw new Error("Nothing to download yet.");
      download(await res.blob(), name);
      $("exportMsg").textContent = `Downloaded ${name}.`;
    } catch (err) { $("exportMsg").textContent = err.message; toast(err.message, true); }
  }
  const sid = () => encodeURIComponent(state.surveyId || "");

  // ---------- surveys
  async function loadSurveys(preferId) {
    state.surveys = await RSApi.get("/api/surveys");
    const sel = $("surveySelect");
    if (!state.surveys.length) {
      sel.innerHTML = `<option value="">No surveys yet</option>`;
      state.surveyId = null;
      return;
    }
    const tag = { demo: " · sample", sim: " · simulated", upload: " · imported" };
    sel.innerHTML = state.surveys.map((s) => `<option value="${s.id}">${esc(s.name)}${tag[s.source] || ""} (${s.reading_count})</option>`).join("");
    const id = preferId || state.surveyId || state.surveys[0].id;
    sel.value = String(id);
    state.surveyId = Number(sel.value);
  }

  async function selectSurvey(id, { view = true } = {}) {
    state.surveyId = id;
    state.placement = null; state.design = null; state.report = null;
    state.dirty = true; state.topoDirty = true;
    $("topoBody").hidden = true; $("topoEmpty").hidden = false;
    $("reportBody").hidden = true; $("reportEmpty").hidden = false;
    $("zoneDetail").hidden = true;
    const survey = state.surveys.find((s) => s.id === id);
    if (view) await RSSurvey.view(survey);
    await refreshSummary();
    if (state.tab === "map") refreshResults();
    if (state.tab === "topology") design();
  }

  function onLiveData() {
    state.dirty = true; state.topoDirty = true; state.placement = null;
    clearTimeout(onLiveData._t);
    onLiveData._t = setTimeout(async () => {
      await refreshSummary();
      if (state.tab === "map") refreshResults();
    }, 900);
  }

  // ---------- settings
  function bindSlider(id, valId, key, unit) {
    $(id).addEventListener("input", (e) => {
      const v = Number(e.target.value);
      state.thresholds[key] = v;
      $(valId).textContent = unit ? `${v} ${unit}` : String(v);
      state.dirty = true; state.topoDirty = true; state.placement = null;
      clearTimeout(state.timer);
      state.timer = setTimeout(refreshSummary, 250);
    });
  }

  async function loadModels() {
    try {
      const m = await RSApi.get("/api/models");
      state.models = m;
      const designer = { rules: "Rule-based expert (until training)", optimal: "Optimal designer (set cover + k-means + path-loss)", ollama: `Fine-tuned model via Ollama (${m.topology_model})`, openai: `Fine-tuned model (${m.topology_model})` }[m.topology_designer] || m.topology_designer;
      const writer = { gemini: "Gemini", anthropic: "Claude", template: "Offline template (no API key)" }[m.report_provider] || m.report_provider;
      $("modelList").innerHTML = `<li><span>Topology designer</span><b>${esc(designer)}</b></li><li><span>Report writer</span><b>${esc(writer)}</b></li>`;
      $("chkMock").checked = m.report_provider === "template";
      $("reportProviderLine").textContent = m.report_provider === "template"
        ? "No Gemini key found: the offline template writes the report. Set GEMINI_API_KEY and restart to use Gemini."
        : `Written by ${writer}. Every claim is checked against the measured data before it is shown.`;
    } catch (_) {}
  }

  function initControls() {
    document.querySelectorAll(".tab").forEach((b) => b.addEventListener("click", () => showTab(b.dataset.tab)));
    document.querySelectorAll("[data-goto]").forEach((b) => b.addEventListener("click", () => showTab(b.dataset.goto)));
    $("btnStartEmpty").addEventListener("click", () => showTab("survey"));
    $("surveySelect").addEventListener("change", (e) => selectSurvey(Number(e.target.value) || null));
    $("heatLayer").addEventListener("change", (e) => { state.metric = e.target.value; if (resMap && state.zones.length) loadHeat(); });
    $("baseSel").addEventListener("change", (e) => { ensureResMap(); resMap.setBasemap(e.target.value); });
    $("heatOpacity").addEventListener("input", (e) => { ensureResMap(); resMap.setOpacity(Number(e.target.value) / 100); });
    $("periodSelect").addEventListener("change", (e) => { state.period = e.target.value; state.placement = null; refreshResults(); refreshSummary(); });
    document.querySelectorAll("#layerChips .chip").forEach((c) => c.addEventListener("click", () => {
      c.classList.toggle("on"); ensureResMap(); resMap.show(c.dataset.layer, c.classList.contains("on"));
    }));
    $("btnDesign").addEventListener("click", () => design());
    $("btnResetRouters").addEventListener("click", () => design());
    $("btnGenerateReport").addEventListener("click", generateReport);
    $("btnReportPdf").addEventListener("click", () => exportFile(`/api/export/pdf?survey_id=${sid()}&mock=${$("chkMock").checked}`, `routesense_report_${state.surveyId}.pdf`));
    $("btnExportCsv").addEventListener("click", () => exportFile(`/api/export/csv?survey_id=${sid()}&what=readings`, `readings_${state.surveyId}.csv`));
    $("btnExportZones").addEventListener("click", () => exportFile(`/api/export/csv?survey_id=${sid()}&what=zones`, `zones_${state.surveyId}.csv`));
    $("btnExportPoints").addEventListener("click", () => exportFile(`/api/export/points?survey_id=${sid()}`, `points_${state.surveyId}.csv`));
    $("btnExportPdf").addEventListener("click", () => exportFile(`/api/export/pdf?survey_id=${sid()}`, `routesense_report_${state.surveyId}.pdf`));
    $("btnExportZip").addEventListener("click", () => exportFile(`/api/export/bundle?survey_id=${sid()}`, `routesense_survey_${state.surveyId}.zip`));
    $("btnLoadSample").addEventListener("click", async () => {
      try {
        const res = await RSApi.post("/api/demo/seed", {});
        await loadSurveys(res.survey_id);
        await selectSurvey(res.survey_id);
        showTab("map");
      } catch (err) { toast(err.message, true); }
    });
    $("btnDeleteSurvey").addEventListener("click", async () => {
      if (!state.surveyId) return;
      const s = state.surveys.find((x) => x.id === state.surveyId);
      if (!confirm(`Delete "${s ? s.name : state.surveyId}" and all its readings? This cannot be undone.`)) return;
      try {
        await RSApi.request(`/api/surveys/${state.surveyId}`, { method: "DELETE" });
        state.surveyId = null;
        await loadSurveys();
        if (state.surveyId) await selectSurvey(state.surveyId); else { RSSurvey.reset(); renderSummary({}); }
        toast("Survey deleted.");
      } catch (err) { toast(err.message, true); }
    });
    $("uploadForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      const fd = new FormData();
      const rf = $("uploadReadings").files[0];
      if (!rf) { $("uploadMsg").textContent = "Readings CSV is required."; return; }
      const pretty = rf.name.replace(/\.csv$/i, "").replace(/[_-]+/g, " ").replace(/\b\w/g, (c) => c.toUpperCase());
      fd.append("name", $("uploadName").value.trim() || pretty || "Uploaded survey");
      $("uploadMsg").textContent = "Importing…";
      fd.append("readings_file", rf);
      const pf = $("uploadPoints").files[0];
      if (pf) fd.append("points_file", pf);
      try {
        const res = await RSApi.request("/api/surveys/upload", { method: "POST", body: fd });
        $("uploadMsg").textContent = `Imported survey #${res.survey_id} (${res.readings} readings).`;
        await loadSurveys(res.survey_id);
        showTab("survey");                       // watch the imported walk replay on the live map
        RSSurvey.map.map.invalidateSize();
        await selectSurvey(res.survey_id);
      } catch (err) { $("uploadMsg").textContent = err.message; }
    });
    bindSlider("thWeak", "thWeakVal", "weak_rssi_dbm", "dBm");
    bindSlider("thCongest", "thCongestVal", "poor_dl_mbps", "Mbps");
    bindSlider("thGrid", "thGridVal", "grid_n", "");
  }

  async function boot() {
    initTheme();
    try {
      state.cfg = await RSApi.get("/api/config");
      const z = state.cfg.zones || {}, h = state.cfg.heatmap || {}, a = state.cfg.app || {};
      state.center = [a.default_lat || 33.6428, a.default_lon || 72.9935];
      state.zoom = a.default_zoom || 17;
      if (z.weak_rssi_dbm != null) { state.thresholds.weak_rssi_dbm = z.weak_rssi_dbm; $("thWeak").value = z.weak_rssi_dbm; $("thWeakVal").textContent = `${z.weak_rssi_dbm} dBm`; }
      if (z.poor_dl_mbps != null) { state.thresholds.poor_dl_mbps = z.poor_dl_mbps; $("thCongest").value = z.poor_dl_mbps; $("thCongestVal").textContent = `${z.poor_dl_mbps} Mbps`; }
      if (h.grid_n != null) { state.thresholds.grid_n = h.grid_n; $("thGrid").value = h.grid_n; $("thGridVal").textContent = h.grid_n; }
    } catch (_) {}
    RSSurvey.init({
      center: state.center, zoom: state.zoom, toast,
      getThresholds: () => state.thresholds,
      onData: onLiveData,
      onSurveyCreated: async (survey) => { await loadSurveys(survey.id); state.surveyId = survey.id; state.placement = null; state.design = null; refreshSummary(); },
      onFinished: async (id) => { await loadSurveys(id); onLiveData(); },
      onNew: () => {},
    });
    initControls();
    loadModels();
    try {
      await loadSurveys();
      if (state.surveyId) await selectSurvey(state.surveyId);
    } catch (err) { toast(err.message, true); }
    const hash = location.hash.replace("#", "");
    if (["survey", "map", "topology", "report", "data"].includes(hash)) showTab(hash);
    if (hash === "report" && state.surveyId) generateReport();
  }

  document.addEventListener("DOMContentLoaded", boot);
})();
