"""Calculation sheets (PDF) and culvert schedules (Excel / CSV / GeoJSON)."""
from __future__ import annotations

import io
import re
import json
from datetime import date

import pandas as pd
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from .design import DesignResult, message_kind

_SS = getSampleStyleSheet()
H1 = ParagraphStyle("h1", parent=_SS["Heading1"], fontSize=14, spaceAfter=4)
H2 = ParagraphStyle("h2", parent=_SS["Heading2"], fontSize=11, spaceBefore=8, spaceAfter=3)
BODY = ParagraphStyle("b", parent=_SS["BodyText"], fontSize=8.5, leading=11)
WARN = ParagraphStyle("w", parent=BODY, textColor=colors.HexColor("#9a3412"))


def schedule_row(r: DesignResult) -> dict:
    rec = r.recommended
    q_gov = r.flows["pipe" if (rec and rec.size.shape == "circular") else "box"]
    return {
        "Crossing": r.inp.crossing_id,
        "Lat": round(r.inp.lat, 6), "Lon": round(r.inp.lon, 6),
        "Area (km²)": round(r.inp.area_km2, 3),
        "Flow length (m)": round(r.inp.flow_length_m),
        "Slope 85-10 (m/m)": round(r.inp.slope_85_10, 4),
        "Method": r.method,
        "Tc (min)": round(r.tc_min, 1),
        "C": round(r.c_base, 2),
        "Return period (yr)": q_gov.return_period,
        "Design Q (m³/s)": round(q_gov.q, 3),
        "Recommended": rec.label() if rec else "NONE: no standard culvert fits",
        "HW (m)": round(rec.result.hw, 2) if rec else None,
        "HW/D": round(rec.result.hw / rec.size.rise, 2) if rec else None,
        "Control": rec.result.control if rec else None,
        "Outlet V (m/s)": round(rec.result.outlet_velocity, 2) if rec else None,
        "Outlet protection": ((r.outlet_protection.riprap_class or "energy dissipator")
                              if r.outlet_protection else ("yes" if rec and not rec.passes_velocity else "no"))
                             if rec else None,
        "Check flood overtops": r.overtops,
        "Existing culvert": (f"{r.existing_check.label}: "
                             f"{'adequate' if r.existing_check.adequate else 'INADEQUATE'} "
                             f"({r.existing_check.capacity_ratio:.0%})") if r.existing_check else "",
        "Low-water option": (f"drift {r.drift.length_m:.0f} m / vented ford "
                             f"{r.vented_ford.vents if r.vented_ford else '-'}") if r.drift else "",
        "Blockage (%)": round(r.blockage * 100),
        "Warnings": sum(1 for w in r.warnings if message_kind(w) == "design"),
    }


def schedule_dataframe(results: list[DesignResult]) -> pd.DataFrame:
    return pd.DataFrame([schedule_row(r) for r in results])


def relief_dataframe(relief) -> pd.DataFrame:
    return pd.DataFrame([{"Relief culvert": c.relief_id, "Chainage (m)": round(c.chainage_m),
                          "Lat": round(c.lat, 6), "Lon": round(c.lon, 6), "Reason": c.reason,
                          "Road gradient (%)": round(c.gradient * 100, 1),
                          "Drain length (m)": round(c.drained_length_m),
                          "Q (m³/s)": round(c.q_m3_s, 3), "Drain V (m/s)": round(c.drain_velocity_m_s, 2),
                          "Size": c.size, "Notes": "; ".join(c.notes)} for c in relief.culverts])


def schedule_excel(results: list[DesignResult], project: str = "", relief=None) -> bytes:
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as xw:
        schedule_dataframe(results).to_excel(xw, sheet_name="Culvert schedule", index=False)
        if relief is not None and relief.culverts:
            relief_dataframe(relief).to_excel(xw, sheet_name="Relief culverts", index=False)
        rows = [{"Crossing": r.inp.crossing_id, "Warning": w} for r in results for w in r.warnings]
        pd.DataFrame(rows or [{"Crossing": "", "Warning": ""}]).to_excel(xw, sheet_name="Warnings", index=False)
        pd.DataFrame([{"Project": project, "Generated": date.today().isoformat()}]).to_excel(
            xw, sheet_name="Info", index=False)
    return buf.getvalue()


def catchments_geojson(items: list[tuple[str, object]]) -> str:
    feats = []
    for cid, cat in items:
        f = cat.geojson()
        f["properties"]["crossing"] = cid
        feats.append(f)
    return json.dumps({"type": "FeatureCollection", "features": feats})


def _table(rows, widths=None, header=True):
    t = Table(rows, colWidths=widths, hAlign="LEFT")
    style = [("FONTSIZE", (0, 0), (-1, -1), 8), ("VALIGN", (0, 0), (-1, -1), "TOP"),
             ("GRID", (0, 0), (-1, -1), 0.25, colors.HexColor("#c8c8c8")),
             ("BOTTOMPADDING", (0, 0), (-1, -1), 2), ("TOPPADDING", (0, 0), (-1, -1), 2)]
    if header:
        style += [("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e8eef4")),
                  ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold")]
    t.setStyle(TableStyle(style))
    return t


def _p(text):
    return Paragraph(str(text), BODY)


_STATUS = re.compile(r"unverified|provisional|illustrative|verify", re.I)


def _status_free(text: str) -> str:
    """Remove data-status tags such as ' - PROVISIONAL' from a source description."""
    t = re.sub(r"\s*[-–(]?\s*(PROVISIONAL|UNVERIFIED|ILLUSTRATIVE)[^,;)]*\)?", "", str(text), flags=re.I)
    t = re.sub(r"\s*-\s*VERIFY\b", "", t)
    return t.strip(" -")


def crossing_story(r: DesignResult, project: str, road: str, include_warnings: bool = True) -> list:
    """One crossing's calculation sheet. With include_warnings=False the Warnings block and
    data-status notes (provisional / unverified data) are left out; the design results,
    including inadequate existing culverts and 'no culvert fits', are always shown."""
    keep = (lambda n: True) if include_warnings else (lambda n: not _STATUS.search(n))
    clean = (lambda t: t) if include_warnings else _status_free
    inp = r.inp
    s = [Paragraph(f"Culvert design calculation: {inp.crossing_id}", H1),
         _p(f"Project: <b>{project or '-'}</b> &nbsp; Road: <b>{road or '-'}</b> &nbsp; "
            f"Date: {date.today().isoformat()} &nbsp; Location: {inp.lat:.6f}, {inp.lon:.6f}")]

    warn = [w for w in r.warnings if message_kind(w) != "info"]
    if warn and include_warnings:
        s.append(Paragraph("Warnings", H2))
        s += [Paragraph("• " + w, WARN) for w in warn]

    s.append(Paragraph("1. Catchment", H2))
    s.append(_table([["Area", "Flow length L", "Slope (85-10)", "Mean slope", "Source"],
                     [f"{inp.area_km2:.3f} km²", f"{inp.flow_length_m:.0f} m", f"{inp.slope_85_10:.4f} m/m",
                      f"{inp.mean_slope:.3f} m/m", _p(clean(inp.catchment_source or "user input"))]],
                    [25 * mm, 25 * mm, 25 * mm, 22 * mm, 80 * mm]))

    s.append(Paragraph("2. Time of concentration and runoff coefficient", H2))
    s.append(_p(f"Tc = {r.tc_note}. Method selected for {inp.area_km2:.2f} km²: <b>{r.method}</b>."))
    rows = [["Land cover", "Soil", "Slope class", "Fraction", "C", "Source"]]
    rows += [[x["land_cover"], x["soil"], x["slope_class"], f"{x['fraction']:.2f}", f"{x['C']:.2f}",
              _p(clean(x["source"]))] for x in r.c_rows]
    rows.append(["Composite C", "", "", "1.00", f"{r.c_base:.3f}", ""])
    s.append(_table(rows, [38 * mm, 20 * mm, 18 * mm, 15 * mm, 12 * mm, 74 * mm]))

    s.append(Paragraph("3. Design flows", H2))
    rows = [["Use", "T (yr)", "Method", "Details", "Q (m³/s)"]]
    for key, label in (("pipe", "Pipe sizing"), ("box", "Box sizing"), ("check", "Check flood")):
        f = r.flows[key]
        parts = []
        if "rational" in f.detail:
            d = f.detail["rational"]
            parts.append(f"Rational: i = {d['intensity_raw_mm_h']:.1f} × {d['climate_uplift']:.2f} = "
                         f"{d['intensity_mm_h']:.1f} mm/h ({d['idf_source']}); C = {r.c_base:.3f} × "
                         f"{d['c_factor']:.2f} = {d['c']:.3f}; Q = C·i·A/3.6 = {d['q']:.3f}")
        if "trrl" in f.detail:
            t = f.detail["trrl"]["result"]
            parts.append(f"TRRL: P24 = {t.p24_mm:.0f} mm, ARF {t.arf:.3f}, CA = {t.cs}×{t.cw}×{t.cl} = "
                         f"{t.ca:.3f}, runoff {t.runoff_mm:.1f} mm, TB = {t.tp_h}+2.3×{t.k_h}+{t.ta_h:.2f} = "
                         f"{t.tb_h:.2f} h, F {t.f}: Q = {t.q:.3f}")
        if len(parts) > 1:
            parts.append(f"Governing: {f.detail['governing']}")
        rows.append([label, str(f.return_period), f.method, _p("<br/>".join(parts)), f"{f.q:.3f}"])
    s.append(_table(rows, [22 * mm, 13 * mm, 16 * mm, 110 * mm, 16 * mm]))

    s.append(Paragraph("4. Culvert hydraulics (FHWA HDS-5)", H2))
    s.append(_p(f"Barrel length {inp.barrel_length_m:.1f} m, slope {inp.barrel_slope:.4f}, road edge "
                f"{inp.fill_height_m:.2f} m above inlet invert, tailwater {r.tailwater_m:.2f} m."))
    rows = [["Option", "Q/barrel", "HW inlet", "HW outlet", "HW", "Allow.", "Control", "V out", "Cover", "OK"]]
    shown = [o for o in r.options if o.acceptable][:6] + [o for o in r.options if not o.acceptable][:3]
    rec_row = None
    for i, o in enumerate(shown, 1):
        x = o.result
        if o is r.recommended:
            rec_row = i
        rows.append([o.label() + (" (rec.)" if o is r.recommended else ""), f"{x.q_barrel:.2f}",
                     f"{x.hw_inlet:.2f} ({x.inlet_regime[:5]})", f"{x.hw_outlet:.2f}", f"{x.hw:.2f}",
                     f"{o.allowable_hw:.2f}", x.control, f"{x.outlet_velocity:.2f}", f"{o.cover:.2f}",
                     "yes" if o.acceptable else "no"])
    t = _table(rows, [34 * mm, 15 * mm, 26 * mm, 16 * mm, 13 * mm, 13 * mm, 15 * mm, 13 * mm, 13 * mm, 9 * mm])
    if rec_row:
        t.setStyle(TableStyle([("BACKGROUND", (0, rec_row), (-1, rec_row), colors.HexColor("#dcfce7")),
                               ("FONTNAME", (0, rec_row), (-1, rec_row), "Helvetica-Bold")]))
    s.append(t)

    s.append(Paragraph("5. Recommendation", H2))
    rec = r.recommended
    if rec:
        txt = (f"<b>{rec.label()}</b> ({rec.inlet.description}). Headwater {rec.result.hw:.2f} m "
               f"(HW/D {rec.result.hw / rec.size.rise:.2f}) under {rec.result.control} control; "
               f"outlet velocity {rec.result.outlet_velocity:.2f} m/s.")
        if not rec.passes_velocity:
            txt += " <b>Provide outlet protection (riprap apron / energy dissipation).</b>"
        if r.check_flood_hw is not None:
            txt += (f" Check flood headwater {r.check_flood_hw:.2f} m: "
                    f"{'OVERTOPS road' if r.overtops else 'road not overtopped'}.")
        s.append(_p(txt))
        s += [_p("• " + n) for n in rec.notes if keep(n)]
    else:
        s.append(Paragraph("No standard culvert satisfies the criteria at this fill height: consider raising "
                           "the road, a larger box or multi-cell structure, a vented ford or drift "
                           "(section 7), or a bridge.", WARN))
    if r.outlet_protection:
        s.append(_p("<b>Outlet protection:</b> " + r.outlet_protection.summary() + "."))
        s += [_p("• " + n) for n in r.outlet_protection.notes if keep(n)]

    if r.existing_check:
        e = r.existing_check
        s.append(Paragraph("6. Existing culvert check", H2))
        s.append(_table([["Existing", "Design Q", "Headwater", "Allowable", "Capacity at allowable HW", "Verdict"],
                         [e.label, f"{e.design_q:.2f} m³/s", f"{e.result.hw:.2f} m", f"{e.allowable_hw:.2f} m",
                          f"{e.capacity_q:.2f} m³/s ({e.capacity_ratio:.0%})",
                          "ADEQUATE" if e.adequate else "INADEQUATE"]],
                        [28 * mm, 22 * mm, 22 * mm, 22 * mm, 45 * mm, 30 * mm]))
        s += [_p("• " + n) for n in e.notes if keep(n)]

    if r.drift or r.vented_ford:
        s.append(Paragraph("7. Low-water crossing alternatives", H2))
        for o in (r.drift, r.vented_ford):
            if o:
                s.append(_p("<b>" + o.summary() + ".</b>"))
                s += [_p("• " + n) for n in o.notes if keep(n)]

    s.append(Paragraph("Data provenance", H2))
    s += [_p("• " + clean(p)) for p in r.provenance if keep(p)]
    s.append(Spacer(1, 6 * mm))
    s.append(_table([["Designed by", "Checked by", "Approved (DFR)"], ["\n\n", "\n\n", "\n\n"]],
                    [58 * mm, 58 * mm, 58 * mm]))
    return s


def relief_story(relief, road: str) -> list:
    s = [Paragraph(f"Relief culverts: {road or ''}", H1)]
    s += [_p(n) for n in relief.notes]
    df = relief_dataframe(relief)
    cols = ["Relief culvert", "Chainage (m)", "Reason", "Road gradient (%)", "Drain length (m)", "Q (m³/s)",
            "Drain V (m/s)", "Size"]
    rows = [cols] + [[_p(v) if isinstance(v, str) else str(v) for v in row] for row in df[cols].itertuples(index=False)]
    s.append(Spacer(1, 3 * mm))
    s.append(_table(rows))
    if relief.lined_stretches:
        s.append(Paragraph("Stretches needing a lined / scour-protected side drain", H2))
        s.append(_p(", ".join(f"ch {a:.0f}–{b:.0f} m" for a, b in relief.lined_stretches)))
    return s


def calc_sheets_pdf(results: list[DesignResult], project: str = "", road: str = "", relief=None,
                    include_warnings: bool = True) -> bytes:
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=14 * mm, rightMargin=14 * mm,
                            topMargin=14 * mm, bottomMargin=14 * mm,
                            title=f"Culvert design - {road or project}")
    story = []
    if len(results) > 1:
        story.append(Paragraph(f"Culvert schedule: {road or project}", H1))
        df = schedule_dataframe(results)
        cols = ["Crossing", "Area (km²)", "Method", "Return period (yr)", "Design Q (m³/s)",
                "Recommended", "HW/D", "Outlet V (m/s)", "Outlet protection"] + (["Warnings"] if include_warnings else [])
        rows = [cols] + [[_p(v) if isinstance(v, str) else ("" if v is None else str(v)) for v in row]
                         for row in df[cols].itertuples(index=False)]
        story.append(_table(rows))
        story.append(PageBreak())
    if relief is not None and relief.culverts:
        story += relief_story(relief, road)
        story.append(PageBreak())
    for i, r in enumerate(results):
        story += crossing_story(r, project, road, include_warnings)
        if i < len(results) - 1:
            story.append(PageBreak())

    def footer(canvas, d):
        canvas.saveState()
        canvas.setFont("Helvetica", 7)
        canvas.drawString(14 * mm, 8 * mm, "Department of Feeder Roads - culvert design (rational / TRRL, FHWA HDS-5)")
        canvas.drawRightString(A4[0] - 14 * mm, 8 * mm, f"Page {d.page}")
        canvas.restoreState()

    doc.build(story, onFirstPage=footer, onLaterPages=footer)
    return buf.getvalue()
