/* Router planner UI helpers */
(function (global) {
  const Planner = {
    renderCoverage(el, placement) {
      if (!el) return;
      if (!placement || placement.coverage_before == null) {
        el.innerHTML = `<div class="empty-inline">Run placement to see before/after coverage.</div>`;
        return;
      }
      const before = Math.round((placement.coverage_before || 0) * 100);
      const after = Math.round((placement.coverage_after || 0) * 100);
      const delta = placement.improvement_pct != null
        ? placement.improvement_pct
        : (after - before);
      const sign = delta >= 0 ? "+" : "";
      el.innerHTML = `
        <div class="coverage-compare">
          <div>
            <div class="muted">Before</div>
            <div class="num">${before}%</div>
          </div>
          <div class="delta">${sign}${delta}%</div>
          <div>
            <div class="muted">After</div>
            <div class="num">${after}%</div>
          </div>
        </div>
        <p class="muted" style="margin:0">
          Radius ${placement.radius_m ?? "—"} m ·
          ${placement.needing ?? 0} points needing help ·
          ${placement.capacity_relieved ?? 0} congested relieved ·
          ${(placement.routers || []).length} suggested AP(s)
        </p>`;
    },

    routersPayload(placement) {
      if (!placement) return [];
      if (placement.all_routers && placement.all_routers.length) {
        return placement.all_routers.map((r) => ({
          id: r.id, lat: r.lat, lon: r.lon, kind: r.kind || "suggested",
          draggable: r.draggable !== false, serves: r.serves || [],
        }));
      }
      return [
        ...(placement.existing || []).map((r) => ({ ...r, kind: "existing" })),
        ...(placement.routers || []).map((r) => ({ ...r, kind: r.kind || "suggested" })),
      ];
    },
  };

  global.RSPlanner = Planner;
})(window);
