/* Live automatic survey: start/stop, GPS, live map, gauges, timeline */
(function (global) {
  const $ = (id) => document.getElementById(id);
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const fmt = (v, d = 1) => (v === null || v === undefined || v === "") ? "—" : (Math.round(Number(v) * 10 ** d) / 10 ** d).toString();
  const RING = 113.1;

  const S = {
    mode: "live", surveyId: null, survey: null, ws: null, geoWatch: null, map: null,
    opts: {}, running: false, interval: 30, lastPosPost: 0, gpsOk: false, feedCount: 0,
    replayToken: 0, replayData: null,
  };

  const GAUGES = [
    { k: "rssi_dbm", label: "Signal", unit: "dBm", d: 0, pct: (v) => (v + 90) / 50 },
    { k: "dl_mbps", label: "Download", unit: "Mbps", pct: (v) => v / 80 },
    { k: "ul_mbps", label: "Upload", unit: "Mbps", pct: (v) => v / 40 },
    { k: "ext_latency_ms", label: "Latency", unit: "ms", d: 0, pct: (v) => 1 - v / 200, bad: true },
    { k: "jitter_ms", label: "Jitter", unit: "ms", pct: (v) => 1 - v / 40, bad: true },
    { k: "ext_loss_pct", label: "Loss", unit: "%", d: 0, pct: (v) => 1 - v / 20, bad: true },
    { k: "dns_ms", label: "DNS", unit: "ms", d: 0, pct: (v) => 1 - v / 300, bad: true },
    { k: "est_users", label: "Est. users", unit: "", d: 0, pct: (v) => 1 - v / 30, bad: true },
    { k: "aps_visible", label: "APs nearby", unit: "", d: 0, pct: (v) => v / 20 },
  ];

  function gaugeColor(p) { return p > 0.66 ? "#22c55e" : p > 0.33 ? "#f59e0b" : "#ef4444"; }

  function renderGauges(r) {
    $("gauges").innerHTML = GAUGES.map((g) => {
      const v = r ? r[g.k] : null;
      const has = v !== null && v !== undefined && v !== "";
      const p = has ? Math.max(0.03, Math.min(1, g.pct(Number(v)))) : 0;
      return `<div class="gauge${r ? " flash" : ""}" style="--gc:${gaugeColor(p)}"><small>${g.label}</small>
        <b>${has ? fmt(v, g.d ?? 1) : "—"}</b><em>${has ? g.unit : ""}</em><span class="meter" style="width:${p * 100}%"></span></div>`;
    }).join("");
    if (r && Number(r.online)) {
      $("linkLine").innerHTML = `${esc(r.ssid || "")} · ${esc(r.band || "")} ch ${esc(r.channel || "?")} · ${esc(r.radio_type || "")}` +
        ` · link ${esc(r.rate_mbps || "?")} Mbps · <b>${esc(r.point)}</b>`;
    } else if (r) {
      $("linkLine").innerHTML = `<span style="color:var(--danger)">No internet at ${esc(r.point)}:</span> ${esc(r.offline_reason || "")}`;
    }
  }

  function setConn(state, title, sub) {
    $("connBadge").dataset.state = state;
    $("connTitle").textContent = title;
    $("connSub").textContent = sub || "";
    const pill = $("livePill");
    pill.dataset.state = state === "waiting" ? "idle" : state;
    $("livePillText").textContent = { online: "Live · online", measuring: "Live · measuring", offline: "Offline · mapping dead zone", waiting: "Waiting for location", idle: "Idle", stopped: "Idle" }[state] || "Idle";
  }

  function feed(kind, msg, time) {
    const ul = $("eventFeed");
    if (S.feedCount === 0) ul.innerHTML = "";
    S.feedCount++;
    const t = (time ? new Date(time) : new Date()).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
    const li = document.createElement("li");
    li.className = kind;
    li.innerHTML = `<time>${t}</time>${esc(msg)}`;
    ul.prepend(li);
    while (ul.children.length > 60) ul.removeChild(ul.lastChild);
  }

  function showControls(which) {
    $("idleControls").hidden = which !== "idle";
    $("runControls").hidden = which !== "run";
    $("doneControls").hidden = which !== "done";
  }

  function applyStatus(st) {
    if (!st) return;
    $("cSamples").textContent = st.samples ?? 0;
    $("cOffline").textContent = st.offline_stretches ?? 0;
    const off = (st.offline_seconds || 0) + (st.offline_now_s || 0);
    const o = Math.round(off);
    $("cOffTime").textContent = o >= 3600 ? `${Math.floor(o / 3600)}h ${Math.floor((o % 3600) / 60)}m`
      : o >= 60 ? `${Math.floor(o / 60)}m ${o % 60}s` : `${o} s`;
    const dm = st.distance_m || 0;
    $("cDist").textContent = dm >= 1000 ? `${(dm / 1000).toFixed(2)} km` : `${Math.round(dm)} m`;
    if (st.position) S.map.setYou(st.position.lat, st.position.lon, st.online !== false);

    const cd = $("countdown");
    if (st.running && st.phase === "walking" && st.next_sample_in != null) {
      cd.hidden = false;
      const frac = Math.max(0, Math.min(1, st.next_sample_in / (st.interval_s || S.interval)));
      $("countRing").style.strokeDashoffset = String(RING * (1 - frac));
      $("countText").textContent = `${st.next_sample_in}s`;
      $("phaseText").textContent = "next full sample";
    } else if (st.running && st.phase === "measuring") {
      cd.hidden = false;
      $("countRing").style.strokeDashoffset = "0";
      $("countText").textContent = "…";
      $("phaseText").textContent = "measuring now";
    } else {
      cd.hidden = true;
    }

    if (!st.running) {
      if (S.running) finished();
      return;
    }
    S.running = true;
    if (st.phase === "offline") setConn("offline", "No internet here", "Tracing the dead zone in red until the signal comes back.");
    else if (st.phase === "measuring") setConn("measuring", "Measuring", st.message || "");
    else if (st.phase === "waiting") setConn("waiting", "Waiting for location", st.message || "");
    else setConn("online", "Online", "Keep walking. Samples are automatic.");
    $("sampleLabel").textContent = st.message || "";
    if (st.phase !== "measuring") $("sampleFill").style.width = "0%";
  }

  function onMessage(msg) {
    if (msg.type === "status") applyStatus(msg.status);
    else if (msg.type === "track") {
      S.map.appendTrack(msg);
      S.map.setYou(msg.lat, msg.lon, !!msg.online);
    } else if (msg.type === "reading") {
      const r = msg.reading || {};
      S.map.addLivePoint(r, S.opts.getThresholds && S.opts.getThresholds());
      renderGauges(r);
      if (Number(r.online)) feed("sample", `${r.point}: ↓ ${fmt(r.dl_mbps)} Mbps · ${fmt(r.rssi_dbm, 0)} dBm · ${fmt(r.ext_latency_ms, 0)} ms`, r.time);
      if (S.opts.onData) S.opts.onData();
    } else if (msg.type === "event") {
      const e = msg.event || {};
      feed(e.kind === "offline" ? "offline" : e.kind === "online" ? "online" : e.kind === "error" ? "error" : "", e.message, e.time);
      if (e.kind === "offline" && S.opts.toast) S.opts.toast("Connectivity lost: mapping the dead zone", true);
      if (e.kind === "online" && S.opts.toast) S.opts.toast(e.message);
    } else if (msg.type === "progress") {
      $("sampleFill").style.width = `${msg.pct || 0}%`;
      $("sampleLabel").textContent = `${msg.point}: ${msg.message}`;
    }
  }

  function connect(sid) {
    if (S.ws) { try { S.ws.close(); } catch (_) {} }
    S.ws = RSApi.connectSurveyWS(sid, { onMessage });
  }

  // ---------- location
  function startGeo() {
    stopGeo();
    if (S.mode !== "live") { $("gpsHint").textContent = "Simulated surveyor: the server walks a campus loop by itself."; return; }
    if (!navigator.geolocation) { $("gpsHint").textContent = "This browser has no location. Tap the map to show where you are."; return; }
    $("gpsHint").textContent = "Using your device location. Allow location access when the browser asks.";
    S.geoWatch = navigator.geolocation.watchPosition(
      (p) => {
        S.gpsOk = true;
        const now = Date.now();
        if (now - S.lastPosPost < 1500) return;
        S.lastPosPost = now;
        RSApi.post(`/api/surveys/${S.surveyId}/position`, { lat: p.coords.latitude, lon: p.coords.longitude, accuracy: p.coords.accuracy }).catch(() => {});
        $("gpsHint").textContent = `Location from your device (±${Math.round(p.coords.accuracy)} m). Indoors? Tap the map to correct it.`;
      },
      () => { $("gpsHint").textContent = "Location is blocked or unavailable. Tap the map to show where you are; it keeps measuring meanwhile."; },
      { enableHighAccuracy: true, maximumAge: 2000, timeout: 15000 },
    );
  }
  function stopGeo() { if (S.geoWatch != null && navigator.geolocation) navigator.geolocation.clearWatch(S.geoWatch); S.geoWatch = null; }

  // ---------- lifecycle
  async function checkReady() {
    const box = $("readyChecks");
    if (S.mode === "sim") {
      box.innerHTML = `<div class="check-row"><span class="dot-ok"></span><span>Simulated campus: 4 access points, one overloaded, one dead corner, one broken uplink.</span></div>
        <div class="check-row"><span class="dot-ok"></span><span>The walk starts at the map centre. Pan the map first to choose where.</span></div>`;
      return;
    }
    box.innerHTML = `<div class="check-row"><span class="dot-warn"></span><span>Checking Wi-Fi…</span></div>`;
    try {
      const s = await RSApi.get("/api/agent/status");
      const row = (ok, t) => `<div class="check-row"><span class="${ok ? "dot-ok" : "dot-bad"}"></span><span>${esc(t)}</span></div>`;
      box.innerHTML = [
        row(s.supported !== false, s.supported === false ? s.message : `Computer: ${s.os}`),
        row(!!s.wifi_connected, s.wifi_connected ? `Wi-Fi: ${s.ssid}${s.band ? " · " + s.band : ""}${s.radio_type ? " · " + s.radio_type : ""}` : (s.message || "Wi-Fi is not connected")),
        row(!!s.internet_reachable, s.internet_reachable ? "Internet reachable" : "Internet not reachable right now (it will be mapped red)"),
      ].join("");
    } catch (err) {
      box.innerHTML = `<div class="check-row"><span class="dot-bad"></span><span>${esc(err.message)}</span></div>`;
    }
  }

  async function start() {
    $("startError").textContent = "";
    $("btnStart").disabled = true;
    try {
      const c = S.map.map.getCenter();
      S.interval = Number($("intervalSel").value) || 30;
      const res = await RSApi.post("/api/auto/start", {
        name: $("surveyName").value.trim() || null,
        mode: S.mode,
        interval_s: S.mode === "sim" ? null : S.interval,
        lat: S.mode === "sim" ? c.lat : null,
        lon: S.mode === "sim" ? c.lng : null,
      });
      if (S.mode === "sim") S.interval = res.status.interval_s;
      await attach(res.survey, true);
      if (S.opts.onSurveyCreated) S.opts.onSurveyCreated(res.survey);
    } catch (err) {
      $("startError").textContent = err.message;
    } finally {
      $("btnStart").disabled = false;
    }
  }

  async function attach(survey, fresh) {
    stopReplay();
    $("btnReplay").hidden = true;
    S.survey = survey;
    S.surveyId = survey.id;
    S.mode = survey.source === "sim" ? "sim" : "live";
    S.running = true;
    S.feedCount = 0;
    $("eventFeed").innerHTML = `<li class="muted">Events appear here as you walk.</li>`;
    if (fresh) { S.map.clearPoints(); S.map.setTrack([]); S.map.fitted = false; renderGauges(null); }
    $("runTitle").textContent = survey.name;
    $("runMeta").textContent = S.mode === "sim" ? "Simulated walk · samples every few seconds" : `This laptop · full sample every ${S.interval} s or 10 m`;
    showControls("run");
    setConn("waiting", "Starting", "");
    connect(survey.id);
    startGeo();
  }

  async function stop() {
    if (!S.surveyId) return;
    $("btnStop").disabled = true;
    try { await RSApi.post(`/api/surveys/${S.surveyId}/auto/stop`, {}); } catch (_) {}
    $("btnStop").disabled = false;
    finished();
  }

  /** A simulated walk covers the whole campus in one loop, so resuming it would only walk the
   *  same loop again and double every point. Only real (live) surveys can be continued. */
  function setResumeVisible(survey) {
    $("btnResume").hidden = !survey || survey.source !== "live";
    $("btnResume").textContent = "Continue walking";
  }

  function finished() {
    if (!S.running && !$("doneControls").hidden) return;
    S.running = false;
    stopGeo();
    setConn("idle", "Survey finished", "Open the results map or design the topology.");
    $("countdown").hidden = true;
    $("doneMeta").textContent = `${$("cSamples").textContent} samples · ${$("cOffline").textContent} dead stretch(es) · ${$("cDist").textContent} walked.`;
    showControls("done");
    setResumeVisible(S.survey);
    if (S.opts.onFinished) S.opts.onFinished(S.surveyId);
  }

  async function resume() {
    if (!S.surveyId) return;
    try {
      const c = S.map.map.getCenter();
      const res = await RSApi.post(`/api/surveys/${S.surveyId}/auto/resume`, { lat: c.lat, lon: c.lng });
      await attach(res.survey, false);
    } catch (err) { if (S.opts.toast) S.opts.toast(err.message, true); }
  }

  function reset() {
    stopReplay();
    $("btnReplay").hidden = true;
    S.surveyId = null; S.survey = null; S.running = false;
    if (S.ws) { try { S.ws.close(); } catch (_) {} S.ws = null; }
    stopGeo();
    S.map.clearPoints(); S.map.setTrack([]); S.map.fitted = false;
    if (S.map.you) { S.map.gYou.clearLayers(); S.map.you = null; }
    renderGauges(null);
    $("linkLine").textContent = "No sample yet.";
    setConn("idle", "Ready", "Press Start and walk. Everything else is automatic.");
    showControls("idle");
    checkReady();
  }

  // ---------- replay of a stored walk
  /** One ordered list of places the surveyor passed: track fixes plus the samples taken.
   *  Imported surveys have no track, so their samples alone trace the path. */
  function timeline(track, readings) {
    const rs = readings.filter((r) => r.lat != null && r.lon != null && r.lat !== "")
      .map((r) => ({ lat: Number(r.lat), lon: Number(r.lon), online: Number(r.online) ? 1 : 0, time: r.time || "", r }));
    if (!track.length) return rs;
    const ts = track.map((t) => ({ lat: Number(t.lat), lon: Number(t.lon), online: Number(t.online) ? 1 : 0, time: t.time || "" }));
    return ts.concat(rs).sort((a, b) => (a.time < b.time ? -1 : a.time > b.time ? 1 : (a.r ? 1 : 0) - (b.r ? 1 : 0)));
  }

  function replayBadge(online, sub) {
    $("connBadge").dataset.state = online ? "online" : "offline";
    $("connTitle").textContent = online ? "Replay · online" : "Replay · no internet";
    $("connSub").textContent = sub || "";
  }

  function hhmm(t) { return t && t.length >= 16 ? t.slice(11, 16) : ""; }

  function stopReplay() {
    S.replayToken++;
    $("replayBar").hidden = true;
  }

  /** Draw the whole walk at once (used by Skip, at the end of a replay, and for live surveys). */
  function drawWalk(d) {
    const th = S.opts.getThresholds && S.opts.getThresholds();
    S.map.clearPoints();
    S.map.setTrack(d.track.length ? d.track : d.tl);
    d.readings.forEach((r) => S.map.addLivePoint(r, th));
    if (S.map.you) { S.map.gYou.clearLayers(); S.map.you = null; }
    renderGauges(d.readings.filter((r) => Number(r.online)).slice(-1)[0] || null);
  }

  function finishReplay(d) {
    stopReplay();
    drawWalk(d);
    setConn("idle", d.survey.name, `Finished survey · ${d.readings.length} samples`);
    $("btnReplay").hidden = d.tl.length < 2;
  }

  /** Walk a marker along the route; the path and each sample appear as it reaches them. */
  function startReplay(d) {
    const token = ++S.replayToken;
    const th = S.opts.getThresholds && S.opts.getThresholds();
    const tl = d.tl;
    const cum = [0];
    for (let i = 1; i < tl.length; i++) cum.push(cum[i - 1] + S.map.map.distance([tl[i - 1].lat, tl[i - 1].lon], [tl[i].lat, tl[i].lon]));
    const total = cum[cum.length - 1] || 1;
    const nSamples = d.readings.length;
    const baseSec = Math.max(25, Math.min(120, nSamples * 0.35));   // length of the replay at 1x
    S.map.clearPoints();
    S.map.setTrack([]);
    if (S.map.you) { S.map.gYou.clearLayers(); S.map.you = null; }
    $("btnReplay").hidden = true;
    $("replayBar").hidden = false;
    let idx = 0, pos = 0, shown = 0, last = performance.now();

    const reach = (n) => {
      S.map.appendTrack(n);
      if (n.r) {
        S.map.addLivePoint(n.r, th);
        shown++;
        if (n.online) renderGauges(n.r);
        replayBadge(n.online, `${n.r.point}${hhmm(n.time) ? " · " + hhmm(n.time) : ""}`);
      }
    };
    reach(tl[0]); idx = 1;
    S.map.setYou(tl[0].lat, tl[0].lon, !!tl[0].online, true);

    const frame = (now) => {
      if (token !== S.replayToken) return;
      const speed = Number($("replaySpeed").value) || 2;
      pos += Math.min(0.1, (now - last) / 1000) * (total / baseSec) * speed;
      last = now;
      while (idx < tl.length && cum[idx] <= pos) reach(tl[idx++]);
      if (idx >= tl.length) { finishReplay(d); return; }
      const a = tl[idx - 1], b = tl[idx];
      const f = (pos - cum[idx - 1]) / ((cum[idx] - cum[idx - 1]) || 1);
      S.map.setYou(a.lat + (b.lat - a.lat) * f, a.lon + (b.lon - a.lon) * f, !!a.online, true);
      $("replayText").textContent = `sample ${shown} of ${nSamples}${hhmm(a.time) ? " · " + hhmm(a.time) : ""}`;
      $("replayFill").style.width = `${(100 * pos / total).toFixed(1)}%`;
      requestAnimationFrame(frame);
    };
    requestAnimationFrame(frame);
  }

  /** Show a stored survey (running or finished) on the live map. */
  async function view(survey) {
    if (!survey) { reset(); return; }
    if (S.surveyId === survey.id && S.running) return;
    const [status, track, readings, events] = await Promise.all([
      RSApi.get(`/api/surveys/${survey.id}/auto/status`).catch(() => ({})),
      RSApi.get(`/api/surveys/${survey.id}/track`).catch(() => []),
      RSApi.get(`/api/surveys/${survey.id}/readings`).catch(() => []),
      RSApi.get(`/api/surveys/${survey.id}/events`).catch(() => []),
    ]);
    stopReplay();
    $("btnReplay").hidden = true;
    const tl = timeline(track, readings);
    S.replayData = { survey, track, readings, tl };
    S.map.fitted = false;
    if (tl.length) S.map.fitTo(tl.map((n) => [n.lat, n.lon]));
    drawWalk(S.replayData);
    S.feedCount = 0;
    $("eventFeed").innerHTML = `<li class="muted">No events recorded.</li>`;
    events.forEach((e) => feed(e.kind === "offline" ? "offline" : e.kind === "online" ? "online" : "", e.message, e.time));
    S.surveyId = survey.id; S.survey = survey;
    S.mode = survey.source === "sim" ? "sim" : "live";
    $("cSamples").textContent = readings.length;
    let stretches = events.filter((e) => e.kind === "offline").length;
    let offFromSamples = 0;
    if (!events.length) {            // imported files have no event log: read the stretches off the samples
      const rs = tl.filter((n) => n.r);
      let since = null;
      rs.forEach((n, i) => {
        if (!n.online && since === null) { since = n.time; stretches++; }
        const end = n.online || i === rs.length - 1;
        if (end && since !== null) { offFromSamples += Math.max(0, (new Date(n.time) - new Date(since)) / 1000); since = null; }
      });
    }
    $("cOffline").textContent = stretches;
    let dm = 0;
    for (let i = 1; i < tl.length; i++) dm += S.map.map.distance([tl[i - 1].lat, tl[i - 1].lon], [tl[i].lat, tl[i].lon]);
    let off = 0, since = null;
    events.forEach((e) => {
      if (e.kind === "offline") since = new Date(e.time);
      if (e.kind === "online" && since) { off += (new Date(e.time) - since) / 1000; since = null; }
    });
    S.running = false;
    applyStatus({ running: false, samples: Number($("cSamples").textContent), offline_stretches: Number($("cOffline").textContent),
                  offline_seconds: Math.round(off || offFromSamples), distance_m: dm });
    if (status && status.running) {
      S.interval = status.interval_s || S.interval;
      await attach(survey, false);
      applyStatus(status);
    } else {
      S.running = false;
      $("runTitle").textContent = survey.name;
      setConn("idle", survey.name, readings.length ? "Finished survey" : "No samples yet");
      $("doneMeta").textContent = `${readings.length} samples stored.`;
      showControls("done");
      setResumeVisible(survey);
      if (tl.length > 1 && readings.length) startReplay(S.replayData);
    }
  }

  function init(opts) {
    S.opts = opts || {};
    S.map = new RSMap("liveMap", { basemap: "dark", center: opts.center, zoom: opts.zoom });
    S.map.onMapClick = (ll) => {
      if (S.running && S.mode === "live" && S.surveyId) {
        RSApi.post(`/api/surveys/${S.surveyId}/position`, { lat: ll.lat, lon: ll.lng }).catch(() => {});
        S.map.setYou(ll.lat, ll.lng, true, false);
      }
    };
    document.querySelectorAll("#modeSeg button").forEach((b) => b.addEventListener("click", () => {
      document.querySelectorAll("#modeSeg button").forEach((x) => x.classList.toggle("active", x === b));
      S.mode = b.dataset.mode;
      $("intervalSel").disabled = S.mode === "sim";
      checkReady();
    }));
    $("btnStart").addEventListener("click", start);
    $("btnStop").addEventListener("click", stop);
    $("btnResume").addEventListener("click", resume);
    $("btnReplaySkip").addEventListener("click", () => { if (S.replayData) finishReplay(S.replayData); });
    $("btnReplay").addEventListener("click", () => { if (S.replayData && !S.running) startReplay(S.replayData); });
    $("btnNew").addEventListener("click", () => { reset(); if (S.opts.onNew) S.opts.onNew(); });
    renderGauges(null);
    checkReady();
  }

  global.RSSurvey = {
    init, view, reset,
    get map() { return S.map; },
    get running() { return S.running; },
    get surveyId() { return S.surveyId; },
  };
})(window);
