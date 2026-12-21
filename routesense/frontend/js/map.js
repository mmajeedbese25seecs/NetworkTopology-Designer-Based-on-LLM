/* Leaflet map: points, heatmaps, zones, tooltips */
(function (global) {
  const ZONE_COLORS = {
    "green-good": getCss("--zone-good") || "#22c55e",
    "green-congested": getCss("--zone-congested") || "#14b8a6",
    "yellow": getCss("--zone-weak") || "#eab308",
    "red": getCss("--zone-dead") || "#ef4444",
  };

  function getCss(name) {
    return getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  }

  const SCALES = {
    signal: {
      title: "Signal (dBm)",
      ticks: ["-85", "-70", "-55"],
      stops: [[-85, "#9f1239"], [-78, "#e11d48"], [-72, "#f97316"], [-67, "#facc15"],
              [-62, "#a3e635"], [-55, "#16a34a"], [-45, "#047857"]],
    },
    speed: {
      title: "Speed (Mbps)",
      ticks: ["0", "20", "45"],
      stops: [[0, "#9f1239"], [5, "#e11d48"], [12, "#f97316"], [20, "#facc15"],
              [30, "#a3e635"], [40, "#16a34a"], [55, "#047857"]],
    },
    latency: {
      title: "Latency (ms)",
      ticks: ["200", "80", "20"],
      // lower is better → reverse feel
      stops: [[0, "#047857"], [30, "#16a34a"], [60, "#a3e635"], [100, "#facc15"],
              [150, "#f97316"], [200, "#e11d48"], [300, "#9f1239"]],
    },
    congestion: {
      title: "Congestion",
      ticks: ["0", "0.5", "1"],
      stops: [[0, "#047857"], [0.25, "#a3e635"], [0.5, "#facc15"],
              [0.75, "#f97316"], [1, "#e11d48"]],
    },
    per_user_speed: {
      title: "Per-user (Mbps)",
      ticks: ["0", "10", "30"],
      stops: [[0, "#9f1239"], [3, "#e11d48"], [8, "#f97316"], [12, "#facc15"],
              [20, "#a3e635"], [30, "#16a34a"]],
    },
  };

  function hexRgb(hex) {
    const n = parseInt(hex.slice(1), 16);
    return [(n >> 16) & 255, (n >> 8) & 255, n & 255];
  }
  function colorRgb(stops, v) {
    if (v <= stops[0][0]) return hexRgb(stops[0][1]);
    for (let i = 1; i < stops.length; i++) {
      if (v <= stops[i][0]) {
        const t = (v - stops[i - 1][0]) / (stops[i][0] - stops[i - 1][0]);
        const a = hexRgb(stops[i - 1][1]), b = hexRgb(stops[i][1]);
        return a.map((c, k) => Math.round(c + (b[k] - c) * t));
      }
    }
    return hexRgb(stops[stops.length - 1][1]);
  }
  function barCss(stops) {
    const lo = stops[0][0], hi = stops[stops.length - 1][0];
    return "linear-gradient(to right," + stops.map(
      (s) => s[1] + " " + Math.round((s[0] - lo) / (hi - lo) * 100) + "%"
    ).join(",") + ")";
  }

  function renderHeat(cells, stops) {
    const key = (v) => Math.round(v * 1e7);
    const south = (c) => key(Math.min(c.lat0, c.lat1));
    const west = (c) => key(Math.min(c.lon0, c.lon1));
    const lats = [...new Set(cells.map(south))].sort((a, b) => a - b);
    const lons = [...new Set(cells.map(west))].sort((a, b) => a - b);
    const ny = lats.length, nx = lons.length;
    const yi = new Map(lats.map((v, i) => [v, i]));
    const xi = new Map(lons.map((v, i) => [v, i]));
    const src = document.createElement("canvas");
    src.width = nx; src.height = ny;
    const ctx = src.getContext("2d");
    const img = ctx.createImageData(nx, ny);
    cells.forEach((c) => {
      const x = xi.get(west(c));
      const y = ny - 1 - yi.get(south(c));
      const rgb = colorRgb(stops, c.value);
      const p = (y * nx + x) * 4;
      img.data[p] = rgb[0]; img.data[p + 1] = rgb[1];
      img.data[p + 2] = rgb[2]; img.data[p + 3] = 255;
    });
    ctx.putImageData(img, 0, 0);
    const scale = 8;
    const out = document.createElement("canvas");
    out.width = nx * scale; out.height = ny * scale;
    const octx = out.getContext("2d");
    octx.imageSmoothingEnabled = true;
    octx.imageSmoothingQuality = "high";
    octx.drawImage(src, 0, 0, out.width, out.height);
    const lat0 = Math.min(...cells.map((c) => Math.min(c.lat0, c.lat1)));
    const lat1 = Math.max(...cells.map((c) => Math.max(c.lat0, c.lat1)));
    const lon0 = Math.min(...cells.map((c) => Math.min(c.lon0, c.lon1)));
    const lon1 = Math.max(...cells.map((c) => Math.max(c.lon0, c.lon1)));
    return { url: out.toDataURL(), bounds: [[lat0, lon0], [lat1, lon1]], canvas: out };
  }

  function fmt(v, u) {
    if (v === null || v === undefined) return "n/a";
    return (Math.round(v * 10) / 10) + (u ? " " + u : "");
  }

  function tipHtml(z) {
    return `<b>${z.point}</b><br>
      Zone: ${z.zone}<br>
      Signal: ${fmt(z.rssi_dbm, "dBm")}<br>
      Speed: ${fmt(z.dl_mbps, "Mbps")}<br>
      Per-user: ${fmt(z.per_user_speed, "Mbps")}<br>
      GW latency: ${fmt(z.gw_latency_ms, "ms")}<br>
      Ext latency: ${fmt(z.ext_latency_ms, "ms")}<br>
      Congestion: ${fmt(z.congestion)}<br>
      Cause: ${z.cause || "n/a"}<br>
      Traffic: ${z.traffic || "n/a"}<br>
      Readings: ${z.n_readings}`;
  }

  class RSMap {
    constructor(elId) {
      this.map = L.map(elId, { zoomControl: true }).setView([33.6428, 72.9935], 17);
      this.tiles = L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
        maxZoom: 20,
        attribution: "&copy; OpenStreetMap",
      }).addTo(this.map);
      this.gPoints = L.layerGroup().addTo(this.map);
      this.gZones = L.layerGroup().addTo(this.map);
      this.gHeat = L.layerGroup().addTo(this.map);
      this.gRouters = L.layerGroup().addTo(this.map);
      this.heatOverlay = null;
      this.opacity = 0.72;
      this.metric = "speed";
      this.zones = [];
      this.fitted = false;
      this.onZoneClick = null;
      this.onRouterDrag = null;
      this._lastHeatCanvas = null;
    }

    setOpacity(v) {
      this.opacity = Number(v);
      if (this.heatOverlay) this.heatOverlay.setOpacity(this.opacity);
    }

    clear() {
      this.gPoints.clearLayers();
      this.gZones.clearLayers();
      this.gHeat.clearLayers();
      this.gRouters.clearLayers();
      this.heatOverlay = null;
    }

    renderZones(zones) {
      this.zones = zones || [];
      this.gPoints.clearLayers();
      this.gZones.clearLayers();
      const pts = [];
      this.zones.forEach((z) => {
        if (z.lat == null || z.lon == null) return;
        pts.push([z.lat, z.lon]);
        const isCongested = z.zone === "green-congested";
        const marker = L.circleMarker([z.lat, z.lon], {
          radius: 11,
          color: isCongested ? "#0f766e" : "#1e293b",
          weight: isCongested ? 2 : 1,
          dashArray: isCongested ? "4 3" : null,
          fillColor: ZONE_COLORS[z.zone] || "#94a3b8",
          fillOpacity: 0.92,
        });
        marker.bindTooltip(tipHtml(z), { className: "rs-tip", sticky: true });
        marker.on("click", () => this.onZoneClick && this.onZoneClick(z));
        marker.addTo(this.gPoints);

        // Soft zone halo
        L.circle([z.lat, z.lon], {
          radius: 8,
          color: ZONE_COLORS[z.zone],
          weight: isCongested ? 2 : 1,
          dashArray: isCongested ? "6 4" : null,
          fillColor: ZONE_COLORS[z.zone],
          fillOpacity: 0.12,
          interactive: false,
        }).addTo(this.gZones);
      });
      if (pts.length && !this.fitted) {
        this.map.fitBounds(pts, { padding: [40, 40], maxZoom: 19 });
        this.fitted = true;
      }
      return pts.length;
    }

    addLiveReading(reading, zoneHint) {
      if (reading.lat == null || reading.lon == null) return;
      const color = zoneHint ? (ZONE_COLORS[zoneHint] || "#38bdf8") : "#38bdf8";
      const m = L.circleMarker([reading.lat, reading.lon], {
        radius: 7,
        color: "#0ea5e9",
        weight: 2,
        fillColor: color,
        fillOpacity: 0.9,
      }).addTo(this.gPoints);
      m.bindTooltip(`Live: ${reading.point}<br>${reading.dl_mbps ?? "?"} Mbps`, {
        className: "rs-tip",
      });
      // pulse then settle
      setTimeout(() => { try { m.setStyle({ weight: 1 }); } catch (_) {} }, 1500);
    }

    async setHeatmap(cells, metric) {
      this.metric = metric || this.metric;
      this.gHeat.clearLayers();
      this.heatOverlay = null;
      this._lastHeatCanvas = null;
      if (!cells || !cells.length) return null;
      const scale = SCALES[this.metric] || SCALES.speed;
      const img = renderHeat(cells, scale.stops);
      this._lastHeatCanvas = img.canvas;
      this.heatOverlay = L.imageOverlay(img.url, img.bounds, {
        opacity: this.opacity,
        interactive: false,
      }).addTo(this.gHeat);
      return scale;
    }

    renderRouters(placement, { draggable = true } = {}) {
      this.gRouters.clearLayers();
      if (!placement) return;
      const radius = placement.radius_m || 30;
      const all = [
        ...(placement.existing || []).map((r) => ({ ...r, kind: r.kind || "existing" })),
        ...(placement.routers || []).map((r) => ({ ...r, kind: r.kind || "suggested" })),
        ...(placement.all_routers || []).filter((r) =>
          !(placement.existing || []).some((e) => e.id === r.id) &&
          !(placement.routers || []).some((e) => e.id === r.id)
        ),
      ];
      // de-dupe by id
      const seen = new Set();
      const list = all.filter((r) => {
        if (!r || r.lat == null || seen.has(r.id)) return false;
        seen.add(r.id);
        return true;
      });

      list.forEach((r) => {
        L.circle([r.lat, r.lon], {
          radius,
          color: r.kind === "existing" ? "#64748b" : "#1d4ed8",
          weight: 1,
          dashArray: "4 4",
          fillOpacity: 0.06,
          interactive: false,
        }).addTo(this.gRouters);

        const icon = L.divIcon({
          className: "",
          html: `<div class="router-pill ${r.kind}">${r.id}</div>`,
          iconSize: [36, 22],
          iconAnchor: [18, 11],
        });
        const marker = L.marker([r.lat, r.lon], {
          icon,
          draggable: draggable && r.draggable !== false,
        }).addTo(this.gRouters);
        marker.bindTooltip(
          `<b>${r.kind === "existing" ? "Existing" : "Suggested"} ${r.id}</b><br>` +
          `Serves: ${(r.serves || []).join(", ") || "—"}`,
          { className: "rs-tip" }
        );
        marker.on("dragend", () => {
          const ll = marker.getLatLng();
          r.lat = ll.lat;
          r.lon = ll.lng;
          if (this.onRouterDrag) this.onRouterDrag(list.map((x) => ({ ...x })));
        });
      });
      return list;
    }

    scaleLegendHtml(metric) {
      const s = SCALES[metric] || SCALES.speed;
      return `<div class="heat-scale"><b>${s.title}</b>
        <div class="bar" style="background:${barCss(s.stops)}"></div>
        <div class="ticks"><span>${s.ticks.join("</span><span>")}</span></div></div>`;
    }

    exportPng() {
      // Compose map pane via leaflet's size; fallback: heat canvas only + note
      return new Promise((resolve, reject) => {
        if (typeof leafletImage === "function") {
          leafletImage(this.map, (err, canvas) => {
            if (err) reject(err);
            else resolve(canvas);
          });
        } else if (this._lastHeatCanvas) {
          resolve(this._lastHeatCanvas);
        } else {
          // Draw a simple snapshot from known markers bounds
          const canvas = document.createElement("canvas");
          canvas.width = 800; canvas.height = 500;
          const ctx = canvas.getContext("2d");
          ctx.fillStyle = "#0b1220";
          ctx.fillRect(0, 0, 800, 500);
          ctx.fillStyle = "#e2e8f0";
          ctx.font = "16px sans-serif";
          ctx.fillText("RouteSense map export", 24, 40);
          this.zones.forEach((z, i) => {
            if (z.lat == null) return;
            ctx.fillStyle = ZONE_COLORS[z.zone] || "#fff";
            ctx.beginPath();
            ctx.arc(60 + (i % 12) * 55, 100 + Math.floor(i / 12) * 40, 10, 0, Math.PI * 2);
            ctx.fill();
            ctx.fillStyle = "#94a3b8";
            ctx.font = "10px sans-serif";
            ctx.fillText(z.point, 60 + (i % 12) * 55 - 14, 100 + Math.floor(i / 12) * 40 + 22);
          });
          resolve(canvas);
        }
      });
    }
  }

  global.RSMap = RSMap;
  global.RS_ZONE_COLORS = ZONE_COLORS;
})(window);
