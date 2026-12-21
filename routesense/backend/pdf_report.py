"""Survey PDF built with reportlab and a matplotlib zone map."""
from __future__ import annotations

import io
from typing import Any

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import (
    Image, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle,
)


ZONE_COLORS = {
    "green-good": "#22c55e",
    "green-congested": "#14b8a6",
    "yellow": "#eab308",
    "red": "#ef4444",
}


def _zone_map_png(zones: list[dict]) -> bytes | None:
    pts = [z for z in zones if z.get("lat") is not None and z.get("lon") is not None]
    if not pts:
        return None
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    fig, ax = plt.subplots(figsize=(6.2, 4.2), dpi=120)
    for z in pts:
        ax.scatter(
            z["lon"], z["lat"],
            c=ZONE_COLORS.get(z.get("zone"), "#94a3b8"),
            s=48, edgecolors="#0f172a", linewidths=0.4, zorder=3,
        )
        ax.annotate(str(z.get("point") or ""), (z["lon"], z["lat"]), fontsize=7, xytext=(4, 4), textcoords="offset points")
    ax.set_title("Survey zones")
    ax.set_xlabel("Longitude")
    ax.set_ylabel("Latitude")
    ax.grid(True, alpha=0.3)
    fig.tight_layout()
    buf = io.BytesIO()
    fig.savefig(buf, format="png")
    plt.close(fig)
    return buf.getvalue()


def build_pdf(
    survey: dict | None,
    zones: list[dict],
    placement: dict,
    result: dict,
) -> bytes:
    survey = survey or {}
    report = result.get("report") or {}
    verification = result.get("verification") or {}
    scheme = result.get("routing_scheme") or report.get("routing_scheme") or {}
    source = result.get("source") or "rule-based template"
    if source not in ("LLM", "rule-based template"):
        source = "LLM" if source == "LLM" else "rule-based template"

    styles = getSampleStyleSheet()
    story: list[Any] = []
    story.append(Paragraph("RouteSense survey report", styles["Title"]))
    story.append(Paragraph(
        f"<b>{survey.get('name') or 'Survey'}</b> &nbsp;·&nbsp; {survey.get('created_at') or 'date unknown'}",
        styles["Normal"],
    ))
    story.append(Paragraph(f"Report written by: <b>{source}</b>", styles["Normal"]))
    story.append(Spacer(1, 4 * mm))

    counts: dict[str, int] = {}
    for z in zones:
        counts[z.get("zone") or "?"] = counts.get(z.get("zone") or "?", 0) + 1
    count_line = ", ".join(f"{k}: {v}" for k, v in sorted(counts.items())) or "none"
    story.append(Paragraph(f"Zone counts — {count_line}", styles["Heading2"]))
    story.append(Spacer(1, 2 * mm))

    png = _zone_map_png(zones)
    if png:
        story.append(Image(io.BytesIO(png), width=160 * mm, height=105 * mm))
        story.append(Spacer(1, 4 * mm))

    before = placement.get("coverage_before")
    after = placement.get("coverage_after")
    story.append(Paragraph("Proposed routers", styles["Heading2"]))
    story.append(Paragraph(
        f"Coverage before { _pct(before) } → after { _pct(after) } "
        f"(improvement {placement.get('improvement_pct', '—')}%).",
        styles["Normal"],
    ))
    router_rows = [["ID", "Kind", "Latitude", "Longitude", "Serves"]]
    routers = list(placement.get("routers") or []) + list(placement.get("existing") or [])
    for r in routers:
        router_rows.append([
            str(r.get("id") or ""),
            str(r.get("kind") or "suggested"),
            str(r.get("lat") or ""),
            str(r.get("lon") or ""),
            ", ".join(r.get("serves") or []),
        ])
    if len(router_rows) == 1:
        router_rows.append(["—", "—", "—", "—", "none proposed"])
    story.append(_table(router_rows))
    story.append(Spacer(1, 4 * mm))

    story.append(Paragraph("Problem points", styles["Heading2"]))
    prob_rows = [["Point", "Zone", "Cause", "Action"]]
    problems = [z for z in zones if z.get("zone") != "green-good"]
    for z in problems:
        prob_rows.append([
            str(z.get("point") or ""),
            str(z.get("zone") or ""),
            str(z.get("cause") or ""),
            str(z.get("action") or ""),
        ])
    if len(prob_rows) == 1:
        prob_rows.append(["—", "—", "No problem points", "—"])
    story.append(_table(prob_rows))
    story.append(Spacer(1, 4 * mm))

    story.append(Paragraph("Network plan", styles["Heading2"]))
    text = report.get("summary") or report.get("explanation") or ""
    story.append(Paragraph(_esc(str(text)) or "—", styles["Normal"]))
    story.append(Spacer(1, 3 * mm))
    story.append(Paragraph("Routing design", styles["Heading2"]))
    design = report.get("routing_design") or scheme.get("detail") or scheme.get("rule") or ""
    story.append(Paragraph(_esc(str(design)) or "—", styles["Normal"]))
    if scheme.get("rule"):
        story.append(Paragraph(f"Rule: {_esc(str(scheme.get('rule')))}", styles["Normal"]))
    story.append(Spacer(1, 3 * mm))

    story.append(Paragraph("Verification", styles["Heading2"]))
    passed = "passed" if verification.get("passed") else "failed"
    story.append(Paragraph(
        f"Overall: {passed}. Retries: {result.get('retries', 0)}.",
        styles["Normal"],
    ))
    for c in verification.get("checks") or []:
        mark = "PASS" if c.get("ok") else "FAIL"
        story.append(Paragraph(
            f"{mark} — {_esc(str(c.get('name') or ''))}: {_esc(str(c.get('detail') or ''))}",
            styles["Normal"],
        ))

    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, title="RouteSense report")
    doc.build(story)
    return buf.getvalue()


def _pct(v) -> str:
    if v is None:
        return "—"
    try:
        return f"{round(float(v) * 100)}%"
    except (TypeError, ValueError):
        return str(v)


def _esc(text: str) -> str:
    return (
        text.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace("\n", "<br/>")
    )


def _table(rows: list[list[str]]) -> Table:
    style = getSampleStyleSheet()["Normal"]
    style.fontSize = 8
    wrapped = []
    for i, row in enumerate(rows):
        if i == 0:
            wrapped.append(row)
        else:
            wrapped.append([Paragraph(_esc(c), style) for c in row])
    table = Table(wrapped, repeatRows=1)
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#0f766e")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("FONTSIZE", (0, 0), (-1, 0), 8),
        ("GRID", (0, 0), (-1, -1), 0.3, colors.HexColor("#cbd5e1")),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 4),
        ("RIGHTPADDING", (0, 0), (-1, -1), 4),
        ("TOPPADDING", (0, 0), (-1, -1), 3),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
    ]))
    return table
