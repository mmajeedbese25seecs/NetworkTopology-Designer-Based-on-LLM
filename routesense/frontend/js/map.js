/* RouteSense map layer: basemaps, animated points, live path, heatmaps, APs */
(function (global) {
  const css = (n) => getComputedStyle(document.documentElement).getPropertyValue(n).trim();
  const ZONE_COLORS = {
    "green-good": "#22c55e",
    "green-congested": "#14b8a6",
    yellow: "#f59e0b",
    red: "#ef4444",
  };
  const ZONE_CLASS = { "green-good": "good", "green-congested": "congested", yellow: "weak", red: "dead" };
  const AP_COLORS = { existing: "#94a3b8", new: "#38bdf8", added: "#a78bfa", moved: "#fb923c", suggested: "#38bdf8" };

  const BASEMAPS = {
    dark: { url: "https://tile.openstreetmap.org/{z}/{x}/{y}.png", sub: "", attr: "&copy; OpenStreetMap", max: 19, cls: "rs-tiles-dark" },
    light: { url: "https://tile.openstreetmap.org/{z}/{x}/{y}.png", sub: "", attr: "&copy; OpenStreetMap", max: 19, cls: "rs-tiles-light" },
    streets: { url: "https://tile.openstreetmap.org/{z}/{x}/{y}.png", sub: "", attr: "&copy; OpenStreetMap", max: 19 },
    satellite: { url: "https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}", sub: "", attr: "Imagery &copy; Esri", max: 19 },
  };

  const GOOD_HIGH = ["#7f1d1d", "#dc2626", "#f97316", "#facc15", "#a3e635", "#22c55e", "#059669"];
  const ramp = (lo, hi, colors) => colors.map((c, i) => [lo + (hi - lo) * i / (colors.length - 1), c]);
  const SCALES = {
    connectivity: { title: "Connectivity", stops: [[0, "#ef4444"], [0.8, "#f97316"], [1.2, "#facc15"], [2, "#2dd4bf"], [3, "#22c55e"]],
      ticks: ["No internet", "Weak", "Congested", "Good"], bands: [0.5, 1.5, 2.5] },
    speed: { title: "Download (Mbps)", stops: ramp(0, 60, GOOD_HIGH), ticks: ["0", "30", "60+"] },
    upload: { title: "Upload (Mbps)", stops: ramp(0, 30, GOOD_HIGH), ticks: ["0", "15", "30+"] },
    signal: { title: "Signal (dBm)", stops: ramp(-90, -45, GOOD_HIGH), ticks: ["-90", "-67", "-45"] },
    latency: { title: "Latency (ms)", stops: ramp(0, 200, [...GOOD_HIGH].reverse()), ticks: ["0", "100", "200+"] },
    jitter: { title: "Jitter (ms)", stops: ramp(0, 40, [...GOOD_HIGH].reverse()), ticks: ["0", "20", "40+"] },
    congestion: { title: "Congestion", stops: ramp(0, 1, [...GOOD_HIGH].reverse()), ticks: ["free", "busy", "saturated"] },
    users: { title: "Estimated users per AP", stops: ramp(0, 30, [...GOOD_HIGH].reverse()), ticks: ["0", "15", "30+"] },
    per_user_speed: { title: "Per-user speed (Mbps)", stops: ramp(0, 30, GOOD_HIGH), ticks: ["0", "15", "30+"] },
  };

  function hexRgb(hex) { const n = parseInt(hex.slice(1), 16); return [(n >> 16) & 255, (n >> 8) & 255, n & 255]; }
  function lut(stops) {
    const lo = stops[0][0], hi = stops[stops.length - 1][0];
    const out = new Uint8ClampedArray(256 * 3);
    for (let k = 0; k < 256; k++) {
      const v = lo + (hi - lo) * k / 255;
      let i = 1;
      while (i < stops.length - 1 && v > stops[i][0]) i++;
      const a = stops[i - 1], b = stops[i];
      const t = Math.max(0, Math.min(1, (v - a[0]) / ((b[0] - a[0]) || 1)));
      const ca = hexRgb(a[1]), cb = hexRgb(b[1]);
      for (let c = 0; c < 3; c++) out[k * 3 + c] = ca[c] + (cb[c] - ca[c]) * t;
    }
    return { table: out, lo, hi };
  }
  function barCss(stops) {
    const lo = stops[0][0], hi = stops[stops.length - 1][0];
    return "linear-gradient(90deg," + stops.map((s) => `${s[1]} ${Math.round((s[0] - lo) / (hi - lo) * 100)}%`).join(",") + ")";
  }
  const smooth = (e0, e1, x) => { const t = Math.max(0, Math.min(1, (x - e0) / (e1 - e0))); return t * t * (3 - 2 * t); };

  /** Grid -> smooth contoured image. Bilinear on values (not colours), feathered edges, iso lines. */
  function renderGrid(grid, scale) {
    const { nx, ny, values } = grid;
    const S = 10, W = nx * S, H = ny * S;
    const cv = document.createElement("canvas");
    cv.width = W; cv.height = H;
    const ctx = cv.getContext("2d");
    const img = ctx.createImageData(W, H);
    const { table, lo, hi } = lut(scale.stops);
    const band = new Int16Array(W * H).fill(-1);
    const bands = scale.bands || Array.from({ length: 7 }, (_, i) => lo + (hi - lo) * (i + 1) / 8);
    const at = (i, j) => (i < 0 || j < 0 || i >= nx || j >= ny) ? null : values[j][i];
    for (let py = 0; py < H; py++) {
      const gy = (ny - 1) - ((py + 0.5) / S - 0.5);
      const j0 = Math.floor(gy), ty = gy - j0;
      for (let px = 0; px < W; px++) {
        const gx = (px + 0.5) / S - 0.5;
        const i0 = Math.floor(gx), tx = gx - i0;
        const c = [[i0, j0, (1 - tx) * (1 - ty)], [i0 + 1, j0, tx * (1 - ty)], [i0, j0 + 1, (1 - tx) * ty], [i0 + 1, j0 + 1, tx * ty]];
        let sw = 0, sv = 0;
        for (const [i, j, w] of c) { const v = at(i, j); if (v !== null && v !== undefined) { sw += w; sv += v * w; } }
        const p = (py * W + px) * 4;
        if (sw < 0.05) { img.data[p + 3] = 0; continue; }
        const v = sv / sw;
        const k = Math.max(0, Math.min(255, Math.round((v - lo) / ((hi - lo) || 1) * 255)));
        img.data[p] = table[k * 3]; img.data[p + 1] = table[k * 3 + 1]; img.data[p + 2] = table[k * 3 + 2];
        img.data[p + 3] = Math.round(235 * smooth(0.12, 0.9, sw));
        let b = 0; while (b < bands.length && v > bands[b]) b++;
        band[py * W + px] = b;
      }
    }
    // iso lines: darken where the band changes
    for (let py = 0; py < H - 1; py++) {
      for (let px = 0; px < W - 1; px++) {
        const q = py * W + px, b = band[q];
        if (b < 0) continue;
        const r = band[q + 1], d = band[q + W];
        if ((r >= 0 && r !== b) || (d >= 0 && d !== b)) {
          const p = q * 4;
          img.data[p] *= 0.55; img.data[p + 1] *= 0.55; img.data[p + 2] *= 0.55;
          img.data[p + 3] = Math.max(img.data[p + 3], 200);
        }
      }
    }
    ctx.putImageData(img, 0, 0);
    return cv;
  }

  function guessZone(r, th) {
    th = th || {};
    if (!Number(r.online) || (r.dl_mbps != null && r.dl_mbps < 0.5)) return "red";
    if (r.rssi_dbm != null && r.rssi_dbm < (th.weak_rssi_dbm ?? -70)) return "yellow";
    if ((r.dl_mbps != null && r.dl_mbps < (th.poor_dl_mbps ?? 10)) || (r.ext_latency_ms != null && r.ext_latency_ms > 100)) return "green-congested";
    return "green-good";
  }

  function pointIcon(zone, dl, delay, live) {
    const cls = ZONE_CLASS[zone] || "good";
    const size = zone === "red" ? 16 : Math.round(12 + Math.min(10, (dl || 0) / 6));
    const html = `<div class="rs-pt ${cls}${live ? " live" : ""}" style="--c:${ZONE_COLORS[zone] || "#94a3b8"};--s:${size}px;--d:${delay}s">
      <span class="ring"></span><span class="ring r2"></span><span class="core"></span></div>`;
    return L.divIcon({ className: "", html, iconSize: [size, size], iconAnchor: [size / 2, size / 2] });
  }

  class RSMap {
    constructor(elId, opts = {}) {
      this.map = L.map(elId, { zoomControl: true, preferCanvas: false, zoomSnap: 0.25 })
        .setView(opts.center || [33.6428, 72.9935], opts.zoom || 17);
      this.base = null;
      this.setBasemap(opts.basemap || "dark");
      this.gHeat = L.layerGroup().addTo(this.map);
      this.gTrack = L.layerGroup().addTo(this.map);
      this.gCover = L.layerGroup().addTo(this.map);
      this.gPoints = L.layerGroup().addTo(this.map);
      this.gAps = L.layerGroup().addTo(this.map);
      this.gYou = L.layerGroup().addTo(this.map);
      this.heatOverlay = null;
      this.opacity = 0.78;
      this.fitted = false;
      this.seg = null;
      this.lastTrack = null;
      this.onPointClick = null;
      this.onPointHover = null;
      this.onApDrag = null;
      this.onMapClick = null;
      this.map.on("click", (e) => this.onMapClick && this.onMapClick(e.latlng));
    }

    setBasemap(name) {
      const b = BASEMAPS[name] || BASEMAPS.dark;
      if (this.base) this.map.removeLayer(this.base);
      this.base = L.tileLayer(b.url, { subdomains: b.sub || "abc", attribution: b.attr, maxNativeZoom: b.max, maxZoom: 21, className: b.cls || "" }).addTo(this.map);
      this.base.bringToBack();
    }

    invalidate() { setTimeout(() => this.map.invalidateSize(), 40); }

    show(layer, on) {
      const g = { heat: this.gHeat, points: this.gPoints, track: this.gTrack, aps: [this.gAps, this.gCover] }[layer];
      [].concat(g || []).forEach((x) => on ? x.addTo(this.map) : this.map.removeLayer(x));
    }

    fitTo(latlngs, maxZoom = 19) {
      if (!latlngs.length) return;
      this.map.fitBounds(L.latLngBounds(latlngs).pad(0.15), { maxZoom });
      this.fitted = true;
    }

    // ---------- points
    setPoints(zones, { fit = true } = {}) {
      this.gPoints.clearLayers();
      const pts = [];
      zones.forEach((z, idx) => {
        if (z.lat == null || z.lon == null) return;
        pts.push([z.lat, z.lon]);
        const m = L.marker([z.lat, z.lon], {
          icon: pointIcon(z.zone, z.dl_mbps, Math.min(1.4, idx * 0.015).toFixed(3)),
          riseOnHover: true, keyboard: false,
        }).addTo(this.gPoints);
        m.on("click", () => this.onPointClick && this.onPointClick(z));
        m.on("mouseover", () => this.onPointHover && this.onPointHover(z));
        m.on("mouseout", () => this.onPointHover && this.onPointHover(null));
      });
      if (fit && pts.length && !this.fitted) this.fitTo(pts);
      return pts.length;
    }

    addLivePoint(reading, th) {
      if (reading.lat == null || reading.lon == null) return;
      const zone = guessZone(reading, th);
      const m = L.marker([reading.lat, reading.lon], { icon: pointIcon(zone, reading.dl_mbps, 0, true) }).addTo(this.gPoints);
      const fmt = (v, u) => v == null ? "n/a" : `${Math.round(v * 10) / 10} ${u}`;
      m.bindTooltip(Number(reading.online)
        ? `<b>${reading.point}</b><br>${fmt(reading.rssi_dbm, "dBm")} · ↓ ${fmt(reading.dl_mbps, "Mbps")} · ↑ ${fmt(reading.ul_mbps, "Mbps")}<br>latency ${fmt(reading.ext_latency_ms, "ms")} · ~${reading.est_users ?? "?"} users`
        : `<b>${reading.point}</b><br>No internet<br><small>${reading.offline_reason || ""}</small>`, { className: "rs-tip" });
      return zone;
    }

    clearPoints() { this.gPoints.clearLayers(); }

    // ---------- track
    _segStyle(online) {
      return online
        ? [{ color: "#2dd4bf", weight: 9, opacity: 0.25, className: "rs-track-glow" }, { color: "#5eead4", weight: 3.5, opacity: 0.95 }]
        : [{ color: "#ef4444", weight: 30, opacity: 0.2, lineCap: "round", className: "rs-dead-area" },
           { color: "#ef4444", weight: 4, opacity: 1, className: "rs-track-off" }];
    }

    setTrack(track) {
      this.gTrack.clearLayers();
      this.seg = null; this.lastTrack = null;
      (track || []).forEach((t) => this.appendTrack(t));
      if (track && track.length && !this.fitted) this.fitTo(track.map((t) => [t.lat, t.lon]));
    }

    appendTrack(t) {
      const online = !!Number(t.online);
      const ll = [t.lat, t.lon];
      if (!this.seg || this.seg.online !== online) {
        const start = this.lastTrack ? [this.lastTrack, ll] : [ll];
        const lines = this._segStyle(online).map((st) => L.polyline(start, { ...st, interactive: false }).addTo(this.gTrack));
        this.seg = { online, lines };
      } else {
        this.seg.lines.forEach((l) => l.addLatLng(ll));
      }
      this.lastTrack = ll;
    }

    setYou(lat, lon, online = true, follow = true) {
      const html = `<div class="rs-you${online ? "" : " off"}"><span class="halo"></span><span class="core"></span></div>`;
      const icon = L.divIcon({ className: "", html, iconSize: [22, 22], iconAnchor: [11, 11] });
      if (!this.you) this.you = L.marker([lat, lon], { icon, zIndexOffset: 1000, interactive: false }).addTo(this.gYou);
      else { this.you.setLatLng([lat, lon]); this.you.setIcon(icon); }
      if (follow) {
        if (!this.fitted) { this.map.setView([lat, lon], 18); this.fitted = true; }
        else if (!this.map.getBounds().pad(-0.2).contains([lat, lon])) this.map.panTo([lat, lon], { animate: true });
      }
    }

    // ---------- heat
    setOpacity(v) { this.opacity = Number(v); if (this.heatOverlay) this.heatOverlay.setOpacity(this.opacity); }

    setHeat(heat, metric) {
      this.gHeat.clearLayers();
      this.heatOverlay = null;
      if (!heat || !heat.grid || !heat.cells || !heat.cells.length) return null;
      const scale = SCALES[metric] || SCALES.speed;
      const cv = renderGrid(heat.grid, scale);
      const [s, w, n, e] = heat.grid.bounds;
      this.heatOverlay = L.imageOverlay(cv.toDataURL(), [[s, w], [n, e]], {
        opacity: this.opacity, interactive: false, className: "rs-heat",
      }).addTo(this.gHeat);
      return scale;
    }

    legendHtml(metric) {
      const s = SCALES[metric] || SCALES.speed;
      return `<div class="heat-scale"><b>${s.title}</b><div class="bar" style="background:${barCss(s.stops)}"></div>
        <div class="ticks">${s.ticks.map((t) => `<span>${t}</span>`).join("")}</div></div>`;
    }

    // ---------- access points
    setAPs(nodes, { radius = 15, draggable = false } = {}) {
      this.gAps.clearLayers();
      this.gCover.clearLayers();
      const aps = (nodes || []).filter((n) => n.type === "ap" && n.lat != null);
      aps.forEach((ap, idx) => {
        const st = ap.status || "existing";
        const color = AP_COLORS[st] || AP_COLORS.new;
        L.circle([ap.lat, ap.lon], {
          radius, color, weight: st === "existing" ? 1 : 1.5, dashArray: st === "existing" ? "3 5" : null,
          fillColor: color, fillOpacity: 0.1, className: "rs-cover", interactive: false,
        }).addTo(this.gCover);
        if (ap.moved_from && ap.moved_from.lat != null) {
          L.polyline([[ap.moved_from.lat, ap.moved_from.lon], [ap.lat, ap.lon]], { color, weight: 2.5, className: "rs-move", interactive: false }).addTo(this.gCover);
          L.circleMarker([ap.moved_from.lat, ap.moved_from.lon], { radius: 5, color, weight: 2, fillOpacity: 0, dashArray: "2 3", interactive: false }).addTo(this.gCover);
        }
        const label = `${ap.id}${ap.channel ? " · ch " + ap.channel : ""}`;
        const html = `<div class="rs-ap ${st}" style="--c:${color}"><span class="wave"></span><span class="wave w2"></span><span class="wave w3"></span>
          <span class="chip-ap">${label}</span></div>`;
        const m = L.marker([ap.lat, ap.lon], {
          icon: L.divIcon({ className: "", html, iconSize: [34, 34], iconAnchor: [17, 17] }),
          draggable: draggable && st !== "existing", zIndexOffset: 500 + idx,
        }).addTo(this.gAps);
        m.bindTooltip(`<b>${ap.id}</b> · ${st} AP<br>${ap.band || ""} ch ${ap.channel || "?"} · ${ap.backhaul || "wired"} backhaul` +
          (ap.purpose ? `<br>${ap.purpose}` : "") + (ap.serves && ap.serves.length ? `<br>serves ${ap.serves.join(", ")}` : ""), { className: "rs-tip" });
        m.on("dragend", () => {
          const ll = m.getLatLng();
          ap.lat = ll.lat; ap.lon = ll.lng;
          if (this.onApDrag) this.onApDrag(aps);
        });
      });
      return aps;
    }
  }

  global.RSMap = RSMap;
  global.RS_ZONE_COLORS = ZONE_COLORS;
  global.RS_AP_COLORS = AP_COLORS;
  global.RS_guessZone = guessZone;
})(window);
