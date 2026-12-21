/* RouteSense dashboard orchestrator */
(function () {
  const $ = (id) => document.getElementById(id);
  const state = {
    surveyId: null,
    period: "all",
    zones: [],
    placement: null,
    report: null,
    metric: "speed",
    thresholds: { weak_rssi_dbm: -70, poor_dl_mbps: 10, grid_n: 42 },
    ws: null,
    debounceTimer: null,
    here: null,
    hereMap: null,
    hereMarker: null,
    measuring: false,
  };

  const map = new RSMap("map");

  // ---------- theme ----------
  function initTheme() {
    const saved = localStorage.getItem("rs-theme") || "light";
    document.documentElement.setAttribute("data-theme", saved);
    $("btnTheme").addEventListener("click", () => {
      const next = document.documentElement.getAttribute("data-theme") === "dark" ? "light" : "dark";
      document.documentElement.setAttribute("data-theme", next);
      localStorage.setItem("rs-theme", next);
    });
  }

  // ---------- tabs ----------
  function showTab(name) {
    document.querySelectorAll(".tab").forEach((b) => b.classList.toggle("active", b.dataset.tab === name));
    document.querySelectorAll(".panel").forEach((p) => p.classList.remove("active"));
    const panel = $("panel-" + name);
    if (panel) panel.classList.add("active");
    setTimeout(() => {
      if (name === "map" || name === "planner") map.map.invalidateSize();
      if (name === "survey" && state.hereMap) state.hereMap.invalidateSize();
    }, 50);
  }

  function initTabs() {
    document.querySelectorAll(".tab").forEach((btn) => {
      btn.addEventListener("click", () => showTab(btn.dataset.tab));
    });
  }

  // ---------- UI helpers ----------
  function showMapState(kind, title, msg) {
    const box = $("mapState");
    box.hidden = false;
    box.className = "state-box" + (kind === "error" ? " error" : "");
    $("mapSpinner").style.display = kind === "loading" ? "block" : "none";
    $("mapStateTitle").textContent = title;
    $("mapStateMsg").textContent = msg || "";
    $("map").style.display = kind === "ok" ? "block" : "none";
    const startBtn = $("btnStartEmpty");
    if (startBtn) startBtn.hidden = kind !== "empty";
    if (kind === "ok") box.hidden = true;
  }

  function setProgress(elWrap, elFill, elLabel, show, pct, label) {
    if (!elWrap) return;
    elWrap.classList.toggle("show", !!show);
    if (elFill) elFill.style.width = Math.max(0, Math.min(100, pct || 0)) + "%";
    if (elLabel) elLabel.textContent = label || "";
  }

  function thParams() {
    return {
      weak_rssi_dbm: state.thresholds.weak_rssi_dbm,
      poor_dl_mbps: state.thresholds.poor_dl_mbps,
      grid_n: state.thresholds.grid_n,
    };
  }

  function queryBase() {
    return {
      survey_id: state.surveyId || undefined,
      period: state.period,
      ...thParams(),
    };
  }

  // ---------- summary ----------
  function renderSummary(s) {
    $("statReadings").textContent = s.readings ?? 0;
    $("statGood").textContent = s.pct_good == null ? "—" : s.pct_good + "%";
    $("statDead").textContent = s.dead_zones ?? 0;
    $("statPerUser").textContent = s.avg_per_user_speed == null ? "—" : s.avg_per_user_speed + " Mbps";
  }

  // ---------- zones list ----------
  function zoneSort(a, b) {
    if (a.zone === "red" && b.zone !== "red") return -1;
    if (b.zone === "red" && a.zone !== "red") return 1;
    return (a.priority || 99) - (b.priority || 99) || String(a.point).localeCompare(String(b.point));
  }

  function renderZoneList(zones) {
    const ul = $("zoneList");
    if (!zones.length) {
      ul.innerHTML = `<li class="muted">No zones yet. Start a survey and measure a few stops.</li>`;
      return;
    }
    const sorted = [...zones].sort(zoneSort);
    ul.innerHTML = sorted.map((z) => `
      <li data-point="${z.point}">
        <div class="title">
          <span>${z.point}</span>
          <span class="zone-chip"><span class="swatch ${
            z.zone === "green-good" ? "good" :
            z.zone === "green-congested" ? "congested" :
            z.zone === "yellow" ? "weak" : "dead"
          }"></span>${z.zone}</span>
        </div>
        <div class="meta">${z.cause || "—"} · traffic ${z.traffic || "n/a"} · priority ${z.priority ?? "—"}</div>
      </li>`).join("");
    ul.querySelectorAll("li[data-point]").forEach((li) => {
      li.addEventListener("click", () => {
        ul.querySelectorAll("li").forEach((x) => x.classList.remove("active"));
        li.classList.add("active");
        const z = zones.find((x) => x.point === li.dataset.point);
        if (z) showZoneDetail(z);
      });
    });
  }

  function showZoneDetail(z) {
    $("zoneDetail").innerHTML = `
      <div class="title" style="font-weight:600;margin-bottom:6px">${z.point}
        <span class="zone-chip" style="margin-left:8px">${z.zone}</span>
      </div>
      <div class="muted">Signal ${fmt(z.rssi_dbm, "dBm")} · Speed ${fmt(z.dl_mbps, "Mbps")} · Per-user ${fmt(z.per_user_speed, "Mbps")}</div>
      <div class="muted">GW ${fmt(z.gw_latency_ms, "ms")} · Ext ${fmt(z.ext_latency_ms, "ms")} · Readings ${z.n_readings ?? "—"}</div>
      <p style="margin:10px 0 4px"><b>Cause:</b> ${z.cause || "n/a"}</p>
      <p style="margin:0"><b>Action:</b> ${z.action || "No action needed."}</p>
      <p class="muted" style="margin:8px 0 0">Priority ${z.priority ?? "—"} · traffic ${z.traffic || "n/a"}</p>`;
  }

  function fmt(v, u) {
    if (v === null || v === undefined) return "n/a";
    return (Math.round(v * 10) / 10) + (u ? " " + u : "");
  }

  // ---------- causes ----------
  function renderCauses(data) {
    const layers = (data && data.layers) || {};
    const total = Object.values(layers).reduce((a, b) => a + b, 0) || 1;
    const labels = { wireless: "Wireless link", campus: "Campus network", external: "External internet", none: "None / OK" };
    $("causeBars").innerHTML = Object.keys(labels).map((k) => {
      const n = layers[k] || 0;
      const pct = Math.round((n / total) * 100);
      return `<div class="cause-bar-row">
        <div style="display:flex;justify-content:space-between"><span>${labels[k]}</span><span class="muted">${n} (${pct}%)</span></div>
        <div class="cause-bar-track"><div class="cause-bar-fill" style="width:${pct}%"></div></div>
      </div>`;
    }).join("");
  }

  // ---------- scheme ----------
  async function loadScheme() {
    try {
      const s = await RSApi.get("/api/routing-scheme", { survey_id: state.surveyId || undefined, period: state.period });
      $("schemeName").textContent = s.label || s.scheme || "—";
      $("schemeRule").textContent = s.rule || s.detail || "";
      $("schemeMeta").textContent = `Span ${s.span_m ?? "—"} m · ${s.points ?? 0} points`;
    } catch (_) {
      $("schemeName").textContent = "—";
      $("schemeRule").textContent = "Could not load routing scheme.";
    }
  }

  // ---------- core refresh ----------
  async function refreshAll({ placement = true, heat = true } = {}) {
    showMapState("loading", "Loading survey…", "Fetching readings and zones.");
    try {
      const params = queryBase();
      const [summary, zones, causes] = await Promise.all([
        RSApi.get("/api/summary", params),
        RSApi.get("/api/zones", params),
        RSApi.get("/api/causes", params),
      ]);
      state.zones = zones || [];
      renderSummary(summary);
      renderZoneList(state.zones);
      renderCauses(causes);

      if (!state.zones.length) {
        showMapState("empty", "No survey yet", "Start a new survey, walk the building, and measure each stop.");
        RSPlanner.renderCoverage($("coveragePanel"), null);
        return;
      }

      showMapState("ok");
      setTimeout(() => map.map.invalidateSize(), 30);
      map.renderZones(state.zones);

      if (heat) await loadHeatmap();
      if (placement) await loadPlacement();
      await loadScheme();
      connectWs();
    } catch (err) {
      showMapState("error", "Could not load data", err.message || String(err));
    }
  }

  async function loadHeatmap() {
    try {
      setProgress($("jobProgress"), $("jobProgressFill"), $("jobProgressLabel"), true, 10, "Interpolating heatmap…");
      const job = await RSApi.post("/api/jobs/heatmap", {
        survey_id: state.surveyId,
        period: state.period,
        metric: state.metric,
        thresholds: thParams(),
      });
      const done = await RSApi.pollJob(job.job_id, {
        onProgress: (j) => setProgress($("jobProgress"), $("jobProgressFill"), $("jobProgressLabel"), true, j.progress || 0, j.message || "Working…"),
      });
      const cells = (done.result && done.result.cells) || [];
      const scale = await map.setHeatmap(cells, state.metric);
      $("heatLegend").innerHTML = scale ? map.scaleLegendHtml(state.metric) : "";
      setProgress($("jobProgress"), $("jobProgressFill"), $("jobProgressLabel"), false);
    } catch (err) {
      // Fallback to sync endpoint
      try {
        const g = await RSApi.get("/api/heatmap", { ...queryBase(), metric: state.metric });
        await map.setHeatmap(g.cells || [], state.metric);
        $("heatLegend").innerHTML = map.scaleLegendHtml(state.metric);
      } catch (e2) {
        $("heatLegend").innerHTML = `<div class="empty-inline">Heatmap unavailable: ${e2.message}</div>`;
      }
      setProgress($("jobProgress"), $("jobProgressFill"), $("jobProgressLabel"), false);
    }
  }

  async function loadPlacement(routers) {
    try {
      const body = {
        survey_id: state.surveyId,
        period: state.period,
        thresholds: thParams(),
        include_existing: true,
      };
      if (routers) body.routers = routers;
      const placement = await RSApi.post("/api/placement", body);
      state.placement = placement;
      map.renderRouters(placement, { draggable: true });
      RSPlanner.renderCoverage($("coveragePanel"), placement);
    } catch (err) {
      RSPlanner.renderCoverage($("coveragePanel"), null);
      console.warn(err);
    }
  }

  // ---------- live WS ----------
  function connectWs() {
    if (state.ws) {
      try { state.ws.close(); } catch (_) {}
      state.ws = null;
    }
    if (!state.surveyId) return;
    state.ws = RSApi.connectSurveyWS(state.surveyId, {
      onReading: (msg) => {
        const r = msg.reading || {};
        map.addLiveReading(r);
        // Soft refresh summary after a short delay
        clearTimeout(state.debounceTimer);
        state.debounceTimer = setTimeout(() => refreshAll({ placement: false, heat: false }), 800);
      },
    });
  }

  // ---------- surveys ----------
  async function loadSurveys(preferId) {
    const surveys = await RSApi.get("/api/surveys");
    const sel = $("surveySelect");
    if (!surveys.length) {
      sel.innerHTML = `<option value="">No surveys</option>`;
      state.surveyId = null;
      showSurveyStart();
      return;
    }
    sel.innerHTML = surveys.map((s) =>
      `<option value="${s.id}">${escapeHtml(s.name || "Survey")}${s.source === "demo" ? " (SIMULATED)" : ""}</option>`
    ).join("");
    const id = preferId || state.surveyId || surveys[0].id;
    sel.value = String(id);
    state.surveyId = Number(sel.value);
    state.surveys = surveys;
    openSelectedSurvey();
  }

  function openSelectedSurvey() {
    const current = (state.surveys || []).find((s) => String(s.id) === String(state.surveyId));
    if (current) showSurveyLive(current);
    else showSurveyStart();
  }

  function escapeHtml(s) {
    return String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  }

  function friendly(err) {
    const msg = (err && err.message) ? String(err.message) : "Something went wrong. Try again.";
    if (/traceback|file "|line \d+/i.test(msg)) return "That step failed. Check that Wi-Fi is connected and try again.";
    return msg;
  }

  function showSurveyStart() {
    $("surveyStart").hidden = false;
    $("surveyLive").hidden = true;
  }

  function showSurveyLive(survey) {
    $("surveyStart").hidden = true;
    $("surveyLive").hidden = false;
    $("liveTitle").textContent = survey && survey.name ? survey.name : "Survey";
    $("afterFinish").hidden = !(survey && survey.status === "complete");
    ensureHereMap();
    refreshReady();
    refreshStops();
  }

  function ensureHereMap() {
    if (!state.hereMap) {
      state.hereMap = L.map("hereMap").setView([33.6428, 72.9935], 17);
      L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
        maxZoom: 20,
        attribution: "&copy; OpenStreetMap",
      }).addTo(state.hereMap);
      state.stopLayer = L.layerGroup().addTo(state.hereMap);
      state.hereMap.on("click", (e) => setHere(e.latlng.lat, e.latlng.lng));
    }
    setTimeout(() => state.hereMap.invalidateSize(), 60);
  }

  function setHere(lat, lon) {
    state.here = { lat, lon };
    if (!state.hereMarker) {
      state.hereMarker = L.marker([lat, lon], { draggable: true }).addTo(state.hereMap);
      state.hereMarker.on("dragend", () => {
        const ll = state.hereMarker.getLatLng();
        state.here = { lat: ll.lat, lon: ll.lng };
        $("hereLabel").textContent = `You are here: ${ll.lat.toFixed(5)}, ${ll.lng.toFixed(5)}`;
      });
    } else {
      state.hereMarker.setLatLng([lat, lon]);
    }
    state.hereMap.setView([lat, lon], Math.max(state.hereMap.getZoom(), 17));
    $("hereLabel").textContent = `You are here: ${lat.toFixed(5)}, ${lon.toFixed(5)}`;
  }

  function initHereMap() { /* created when a survey starts, so the map has a size */ }

  function nextStopName(n) {
    return "P-" + String(n + 1).padStart(2, "0");
  }

  async function refreshReady() {
    const box = $("readyChecks");
    try {
      const s = await RSApi.get("/api/agent/status");
      const row = (ok, text) => `<div class="check-row"><span class="${ok ? "dot-ok" : "dot-bad"}"></span><span>${text}</span></div>`;
      box.innerHTML = [
        row(s.supported !== false, s.supported === false ? (s.message || "This computer cannot measure Wi-Fi.") : `Computer: ${s.os || "unknown"}`),
        row(!!s.wifi_connected, s.wifi_connected ? `Wi-Fi connected${s.ssid ? " (" + escapeHtml(s.ssid) + ")" : ""}` : (s.message || "Wi-Fi is not connected.")),
        row(!!s.internet_reachable, s.internet_reachable ? "Internet looks reachable" : "Internet did not answer a short ping"),
      ].join("");
      $("readyHint").textContent = s.wifi_connected
        ? "Ready to measure. Drop a pin, then press Measure here."
        : (s.message || "Join the Wi-Fi network you want to survey.");
    } catch (err) {
      box.innerHTML = `<div class="check-row"><span class="dot-bad"></span><span>${escapeHtml(friendly(err))}</span></div>`;
    }
  }

  async function refreshStops() {
    if (!state.surveyId) return;
    let zones = [];
    try {
      zones = await RSApi.get("/api/zones", { survey_id: state.surveyId, period: "all" }) || [];
    } catch (_) {
      zones = [];
    }
    const colors = window.RS_ZONE_COLORS || {
      "green-good": "#22c55e", "green-congested": "#14b8a6", yellow: "#eab308", red: "#ef4444",
    };
    $("stopCount").textContent = String(zones.length);
    const ul = $("stopList");
    if (!zones.length) {
      ul.innerHTML = `<li class="muted">No stops yet. Mark where you are and press Measure here.</li>`;
    } else {
      ul.innerHTML = zones.map((z) => `
        <li>
          <div class="title">
            <span><span class="swatch ${z.zone === "green-good" ? "good" : z.zone === "green-congested" ? "congested" : z.zone === "yellow" ? "weak" : "dead"}"></span> ${escapeHtml(z.point)}</span>
            <span class="muted">${escapeHtml(z.zone || "")}</span>
          </div>
          <div class="meta">${escapeHtml(z.cause || "")}</div>
          <div style="margin-top:6px;display:flex;gap:6px">
            <button type="button" class="btn" data-remeasure="${escapeHtml(z.point)}">Re-measure</button>
            <button type="button" class="btn" data-delete="${escapeHtml(z.point)}">Delete</button>
          </div>
        </li>`).join("");
      ul.querySelectorAll("[data-delete]").forEach((btn) => {
        btn.addEventListener("click", () => deleteStop(btn.getAttribute("data-delete")));
      });
      ul.querySelectorAll("[data-remeasure]").forEach((btn) => {
        btn.addEventListener("click", () => {
          $("stopName").value = btn.getAttribute("data-remeasure");
          $("measureError").textContent = "Name set. Press Measure here to take a new sample at this stop.";
        });
      });
    }
    if (!$("stopName").value || /^P-\d+$/.test($("stopName").value)) {
      const taken = new Set(zones.map((z) => z.point));
      let n = zones.length;
      let name = nextStopName(n);
      while (taken.has(name)) { n += 1; name = nextStopName(n); }
      if (document.activeElement !== $("stopName")) $("stopName").value = name;
    }
    if (state.stopLayer) {
      state.stopLayer.clearLayers();
      zones.forEach((z) => {
        if (z.lat == null || z.lon == null) return;
        L.circleMarker([z.lat, z.lon], {
          radius: 8,
          color: "#0f172a",
          weight: 1,
          fillColor: colors[z.zone] || "#94a3b8",
          fillOpacity: 0.95,
        }).addTo(state.stopLayer).bindTooltip(`${z.point}: ${z.zone}`, { className: "rs-tip" });
      });
    }
  }

  async function startSurvey(ev) {
    ev.preventDefault();
    $("startError").textContent = "";
    const name = $("surveyName").value.trim();
    if (!name) {
      $("startError").textContent = "Give the survey a name before starting.";
      return;
    }
    try {
      const survey = await RSApi.post("/api/surveys/start", {
        name,
        notes: $("surveyNotes").value.trim() || null,
      });
      await loadSurveys(survey.id);
      showSurveyLive(survey);
      connectWs();
    } catch (err) {
      $("startError").textContent = friendly(err);
    }
  }

  function useGps() {
    if (!navigator.geolocation) {
      $("hereLabel").textContent = "This browser cannot read GPS. Click the map instead.";
      return;
    }
    $("hereLabel").textContent = "Finding your location…";
    navigator.geolocation.getCurrentPosition(
      (pos) => setHere(pos.coords.latitude, pos.coords.longitude),
      () => { $("hereLabel").textContent = "GPS was blocked. Click the map to mark where you are."; },
      { enableHighAccuracy: true, timeout: 12000 }
    );
  }

  async function measureHere() {
    $("measureError").textContent = "";
    if (!state.surveyId) {
      $("measureError").textContent = "Start a survey first.";
      return;
    }
    if (!state.here) {
      $("measureError").textContent = "Click the map or use GPS so RouteSense knows where you are.";
      return;
    }
    const point = $("stopName").value.trim();
    if (!point) {
      $("measureError").textContent = "Name this stop before measuring.";
      return;
    }
    state.measuring = true;
    $("btnMeasure").disabled = true;
    setProgress($("measureProgress"), $("measureFill"), $("measureLabel"), true, 4, "Starting measurement…");
    try {
      const job = await RSApi.post(`/api/surveys/${state.surveyId}/measure`, {
        point,
        lat: state.here.lat,
        lon: state.here.lon,
        traffic: $("stopTraffic").value,
        samples: 2,
      });
      await RSApi.pollJob(job.job_id, {
        interval: 400,
        timeout: 180000,
        onProgress: (j) => setProgress(
          $("measureProgress"), $("measureFill"), $("measureLabel"),
          true, j.progress || 0, j.message || "Measuring…"
        ),
      });
      setProgress($("measureProgress"), $("measureFill"), $("measureLabel"), true, 100, "Stop saved");
      await refreshStops();
      await refreshAll({ placement: false, heat: false });
    } catch (err) {
      $("measureError").textContent = friendly(err);
      setProgress($("measureProgress"), $("measureFill"), $("measureLabel"), false);
    } finally {
      state.measuring = false;
      $("btnMeasure").disabled = false;
    }
  }

  async function deleteStop(point) {
    if (!state.surveyId || !point) return;
    try {
      await RSApi.request(`/api/surveys/${state.surveyId}/points/${encodeURIComponent(point)}`, { method: "DELETE" });
      await refreshStops();
      await refreshAll({ placement: false, heat: false });
    } catch (err) {
      $("measureError").textContent = friendly(err);
    }
  }

  async function finishSurvey() {
    if (!state.surveyId) return;
    $("measureError").textContent = "";
    try {
      const done = await RSApi.post(`/api/surveys/${state.surveyId}/finish`, {});
      if (done.summary) renderSummary(done.summary);
      $("afterFinish").hidden = false;
      await loadSurveys(state.surveyId);
      showTab("map");
      await refreshAll();
    } catch (err) {
      $("measureError").textContent = friendly(err);
    }
  }

  async function loadSample() {
    $("uploadMsg").textContent = "Loading the sample survey…";
    try {
      const res = await RSApi.post("/api/demo/seed", {});
      $("uploadMsg").textContent = res.message || "Sample survey loaded. This data is simulated.";
      await loadSurveys(res.survey_id);
      showTab("map");
      await refreshAll();
    } catch (err) {
      $("uploadMsg").textContent = friendly(err);
    }
  }

  async function exportPoints() {
    try {
      const res = await fetch("/api/export/points?survey_id=" + encodeURIComponent(state.surveyId || ""));
      if (!res.ok) throw new Error("No points to download yet.");
      downloadBlob(await res.blob(), `points_${state.surveyId || "x"}.csv`);
      if ($("exportMsg")) $("exportMsg").textContent = "Downloaded points.csv.";
    } catch (err) {
      const msg = friendly(err);
      if ($("exportMsg")) $("exportMsg").textContent = msg;
      $("measureError").textContent = msg;
    }
  }

  async function exportZip() {
    try {
      if ($("exportMsg")) $("exportMsg").textContent = "Packing the zip…";
      const res = await fetch("/api/export/bundle?survey_id=" + encodeURIComponent(state.surveyId || ""));
      if (!res.ok) throw new Error("Nothing to download yet. Measure at least one stop.");
      downloadBlob(await res.blob(), `routesense_survey_${state.surveyId || "x"}.zip`);
      if ($("exportMsg")) $("exportMsg").textContent = "Downloaded the zip.";
    } catch (err) {
      const msg = friendly(err);
      if ($("exportMsg")) $("exportMsg").textContent = msg;
    }
  }

  // ---------- report ----------
  async function generateReport() {
    $("reportEmpty").hidden = true;
    $("reportBody").hidden = true;
    setProgress($("reportProgress"), $("reportProgressFill"), $("reportProgressLabel"), true, 5, "Starting…");
    const mock = $("chkMock").checked;
    const payload = {
      survey_id: state.surveyId,
      period: state.period,
      thresholds: thParams(),
      routers: RSPlanner.routersPayload(state.placement),
      mock,
    };
    try {
      const job = await RSApi.post("/api/jobs/report", payload);
      const done = await RSApi.pollJob(job.job_id, {
        onProgress: (j) => setProgress($("reportProgress"), $("reportProgressFill"), $("reportProgressLabel"), true, j.progress || 0, j.message || "Generating…"),
        timeout: 120000,
      });
      const result = done.result || await RSApi.post("/api/report", payload);
      state.report = result;
      renderReport(result);
    } catch (err) {
      try {
        const result = await RSApi.post("/api/report", payload);
        state.report = result;
        renderReport(result);
      } catch (e2) {
        $("reportEmpty").hidden = false;
        $("reportEmpty").innerHTML = `<h3>Report failed</h3><p>${escapeHtml(e2.message || String(e2))}</p>`;
      }
    } finally {
      setProgress($("reportProgress"), $("reportProgressFill"), $("reportProgressLabel"), false);
    }
  }

  function renderReport(result) {
    if (!result || !result.report) {
      $("reportEmpty").hidden = false;
      return;
    }
    $("reportEmpty").hidden = true;
    $("reportBody").hidden = false;
    const r = result.report;
    $("reportText").textContent = r.explanation || r.summary || r.text || "(no explanation)";
    $("reportMeta").textContent = `Source: ${result.source || "?"} · retries: ${result.retries ?? 0}` +
      (result.mock ? " · mock mode" : "");

    const problems = r.problems || [];
    const solutions = r.solutions || [];
    $("reportProblems").innerHTML = `
      <ul class="check-list">
        ${problems.map((p) => `<li><span class="badge-fail">issue</span><div><b>${escapeHtml(p.point)}</b> — ${escapeHtml(p.issue || p.zone || "")}<br><span class="muted">${escapeHtml(p.cause || "")}${p.action ? " · " + escapeHtml(p.action) : ""}</span></div></li>`).join("") || "<li class='muted'>No problems listed.</li>"}
      </ul>
      <h2 class="section-title" style="margin-top:14px">Solutions</h2>
      <ul class="check-list">
        ${solutions.map((s) => `<li><span class="badge-pass">fix</span><div>${escapeHtml(s.action || "")}<br><span class="muted">Points: ${(s.points || []).join(", ") || "—"} · Router: ${s.router || "—"}</span></div></li>`).join("") || "<li class='muted'>No solutions.</li>"}
      </ul>`;

    const diagram = r.diagram_mermaid || r.network_diagram || r.mermaid || "";
    const mermaidEl = $("reportMermaid");
    mermaidEl.removeAttribute("data-processed");
    mermaidEl.textContent = diagram || "graph TD\n  A[No diagram]";
    if (window.mermaid) {
      try {
        mermaid.run({ nodes: [mermaidEl] });
      } catch (_) { /* ignore render errors */ }
    }

    const v = result.verification || {};
    $("verifyMeta").textContent = (v.passed ? "All checks passed" : "Some checks failed") +
      ` · retries used: ${result.retries ?? 0}`;
    $("verifyList").innerHTML = (v.checks || []).map((c) =>
      `<li><span class="${c.ok ? "badge-pass" : "badge-fail"}">${c.ok ? "pass" : "fail"}</span>
        <div><b>${escapeHtml(c.name)}</b><br><span class="muted">${escapeHtml(c.detail || "")}</span></div></li>`
    ).join("") || "<li class='muted'>No checks.</li>";

    if (result.routing_scheme) {
      $("schemeName").textContent = result.routing_scheme.label || result.routing_scheme.scheme;
      $("schemeRule").textContent = result.routing_scheme.rule || result.routing_scheme.detail || "";
    }
  }

  // ---------- export ----------
  function downloadBlob(blob, filename) {
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = filename;
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 2000);
  }

  async function exportCsv(what) {
    try {
      const q = new URLSearchParams({
        survey_id: state.surveyId || "",
        period: state.period,
        what,
      });
      const res = await fetch("/api/export/csv?" + q.toString());
      if (!res.ok) throw new Error(await res.text());
      downloadBlob(await res.blob(), `routesense_${what}_${state.surveyId || "x"}.csv`);
      $("exportMsg").textContent = `Downloaded ${what} CSV.`;
    } catch (err) {
      $("exportMsg").textContent = err.message || String(err);
    }
  }

  async function exportPng() {
    try {
      const canvas = await map.exportPng();
      canvas.toBlob((blob) => {
        if (!blob) { $("exportMsg").textContent = "PNG export failed."; return; }
        downloadBlob(blob, `routesense_map_${state.surveyId || "x"}.png`);
        $("exportMsg").textContent = "Downloaded map PNG.";
      }, "image/png");
    } catch (err) {
      $("exportMsg").textContent = err.message || String(err);
    }
  }

  async function exportPdf() {
    try {
      $("exportMsg").textContent = "Building PDF…";
      // Ensure we have a report
      if (!state.report) {
        const result = await RSApi.post("/api/report", {
          survey_id: state.surveyId,
          period: state.period,
          mock: true,
          thresholds: thParams(),
        });
        state.report = result;
      }
      const q = new URLSearchParams({
        survey_id: state.surveyId || "",
        period: state.period,
      });
      const res = await fetch("/api/export/pdf?" + q.toString(), {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          survey_id: state.surveyId,
          period: state.period,
          mock: true,
          thresholds: thParams(),
        }),
      });
      if (!res.ok) {
        // Client-side printable fallback
        openPrintableReport(state.report);
        $("exportMsg").textContent = "Opened printable report (Save as PDF).";
        return;
      }
      downloadBlob(await res.blob(), `routesense_report_${state.surveyId || "x"}.pdf`);
      $("exportMsg").textContent = "Downloaded PDF report.";
    } catch (err) {
      if (state.report) {
        openPrintableReport(state.report);
        $("exportMsg").textContent = "Opened printable report (Save as PDF).";
      } else {
        $("exportMsg").textContent = err.message || String(err);
      }
    }
  }

  function openPrintableReport(result) {
    const r = result.report || {};
    const v = result.verification || {};
    const w = window.open("", "_blank");
    if (!w) return;
    w.document.write(`<!DOCTYPE html><html><head><title>RouteSense Report</title>
      <style>body{font-family:system-ui,sans-serif;max-width:720px;margin:40px auto;padding:0 16px;color:#0f172a;line-height:1.5}
      h1{font-size:1.4rem} h2{font-size:1.1rem;margin-top:1.4em} .muted{color:#64748b;font-size:0.9rem}
      .pass{color:#16a34a} .fail{color:#dc2626} pre{background:#f1f5f9;padding:12px;border-radius:8px;overflow:auto}</style></head><body>
      <h1>RouteSense network plan</h1>
      <p class="muted">Source: ${result.source || "?"} · retries: ${result.retries ?? 0}${result.mock ? " · mock" : ""}</p>
      <h2>Explanation</h2><p>${escapeHtml(r.explanation || r.summary || r.text || "")}</p>
      <h2>Problems</h2><ul>${(r.problems || []).map((p) => `<li><b>${escapeHtml(p.point)}</b> — ${escapeHtml(p.issue || "")}: ${escapeHtml(p.cause || "")}</li>`).join("")}</ul>
      <h2>Solutions</h2><ul>${(r.solutions || []).map((s) => `<li>${escapeHtml(s.action || "")}</li>`).join("")}</ul>
      <h2>Routing</h2><p>${escapeHtml((result.routing_scheme && (result.routing_scheme.label + " — " + (result.routing_scheme.rule || ""))) || "")}</p>
      <h2>Diagram</h2><pre>${escapeHtml(r.diagram_mermaid || r.network_diagram || r.mermaid || "")}</pre>
      <h2>Verification</h2><ul>${(v.checks || []).map((c) => `<li class="${c.ok ? "pass" : "fail"}">${c.ok ? "PASS" : "FAIL"} — ${escapeHtml(c.name)}: ${escapeHtml(c.detail || "")}</li>`).join("")}</ul>
      <script>window.onload=()=>setTimeout(()=>window.print(),400)<\\/script>
      </body></html>`);
    w.document.close();
  }

  // ---------- events ----------
  function initControls() {
    $("heatLayer").addEventListener("change", async (e) => {
      state.metric = e.target.value;
      await loadHeatmap();
    });
    $("heatOpacity").addEventListener("input", (e) => {
      const v = Number(e.target.value);
      $("heatOpacityVal").textContent = v + "%";
      map.setOpacity(v / 100);
    });
    $("periodSelect").addEventListener("change", async (e) => {
      state.period = e.target.value;
      await refreshAll();
    });
    $("surveySelect").addEventListener("change", async (e) => {
      state.surveyId = Number(e.target.value) || null;
      openSelectedSurvey();
      await refreshAll();
    });
    $("btnRefresh").addEventListener("click", () => refreshAll());

    const bindSlider = (id, valId, key, cast) => {
      $(id).addEventListener("input", (e) => {
        const v = cast(e.target.value);
        $(valId).textContent = String(v);
        state.thresholds[key] = v;
        clearTimeout(state.debounceTimer);
        state.debounceTimer = setTimeout(() => refreshAll({ heat: key === "grid_n" }), 250);
      });
    };
    bindSlider("thWeak", "thWeakVal", "weak_rssi_dbm", Number);
    bindSlider("thCongest", "thCongestVal", "poor_dl_mbps", Number);
    bindSlider("thGrid", "thGridVal", "grid_n", Number);

    map.onZoneClick = (z) => {
      showZoneDetail(z);
      const li = document.querySelector(`#zoneList li[data-point="${CSS.escape(z.point)}"]`);
      if (li) {
        document.querySelectorAll("#zoneList li").forEach((x) => x.classList.remove("active"));
        li.classList.add("active");
        li.scrollIntoView({ block: "nearest" });
      }
    };
    map.onRouterDrag = (routers) => {
      clearTimeout(state.debounceTimer);
      state.debounceTimer = setTimeout(() => loadPlacement(routers), 200);
    };

    $("btnRunPlacement").addEventListener("click", () => loadPlacement());
    $("btnResetRouters").addEventListener("click", () => loadPlacement());
    $("btnGenerateReport").addEventListener("click", generateReport);
    $("btnStartEmpty").addEventListener("click", () => showTab("survey"));
    $("startForm").addEventListener("submit", startSurvey);
    $("btnMeasure").addEventListener("click", measureHere);
    $("btnFinish").addEventListener("click", finishSurvey);
    $("btnNewSurvey").addEventListener("click", () => showSurveyStart());
    $("btnGps").addEventListener("click", useGps);
    ["btnDlReadings", "btnExportCsv"].forEach((id) => $(id).addEventListener("click", () => exportCsv("readings")));
    $("btnDlPoints").addEventListener("click", exportPoints);
    $("btnExportPoints").addEventListener("click", exportPoints);
    ["btnDlZones", "btnExportZones"].forEach((id) => $(id).addEventListener("click", () => exportCsv("zones")));
    ["btnDlPdf", "btnExportPdf"].forEach((id) => $(id).addEventListener("click", exportPdf));
    ["btnDlZip", "btnExportZip"].forEach((id) => $(id).addEventListener("click", exportZip));
    $("btnLoadSample").addEventListener("click", loadSample);

    $("uploadForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      const fd = new FormData();
      fd.append("name", $("uploadName").value || "Uploaded survey");
      const readings = $("uploadReadings").files[0];
      if (!readings) { $("uploadMsg").textContent = "Readings CSV is required."; return; }
      fd.append("readings_file", readings);
      const points = $("uploadPoints").files[0];
      if (points) fd.append("points_file", points);
      try {
        $("uploadMsg").textContent = "Uploading…";
        const res = await RSApi.request("/api/surveys/upload", { method: "POST", body: fd });
        $("uploadMsg").textContent = `Uploaded survey #${res.survey_id} (${res.readings} readings).`;
        await loadSurveys(res.survey_id);
        await refreshAll();
      } catch (err) {
        $("uploadMsg").textContent = err.message || String(err);
      }
    });

    $("btnExportPng").addEventListener("click", exportPng);
    initHereMap();
  }

  async function boot() {
    initTheme();
    initTabs();
    initControls();
    if (window.mermaid) {
      mermaid.initialize({ startOnLoad: false, theme: "neutral", securityLevel: "loose" });
    }
    try {
      const cfg = await RSApi.get("/api/config");
      const z = cfg.zones || {};
      const h = cfg.heatmap || {};
      if (z.weak_rssi_dbm != null) {
        state.thresholds.weak_rssi_dbm = z.weak_rssi_dbm;
        $("thWeak").value = z.weak_rssi_dbm;
        $("thWeakVal").textContent = z.weak_rssi_dbm;
      }
      if (z.poor_dl_mbps != null) {
        state.thresholds.poor_dl_mbps = z.poor_dl_mbps;
        $("thCongest").value = z.poor_dl_mbps;
        $("thCongestVal").textContent = z.poor_dl_mbps;
      }
      if (h.grid_n != null) {
        state.thresholds.grid_n = h.grid_n;
        $("thGrid").value = h.grid_n;
        $("thGridVal").textContent = h.grid_n;
      }
      if ((cfg.llm || {}).mode === "mock") $("chkMock").checked = true;
    } catch (_) { /* defaults fine */ }

    try {
      await loadSurveys();
      await refreshAll();
    } catch (err) {
      showMapState("error", "Startup failed", err.message || String(err));
    }
  }

  document.addEventListener("DOMContentLoaded", boot);
})();
