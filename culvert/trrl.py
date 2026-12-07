"""TRRL East African flood model (Fiddes 1977, TRRL Laboratory Report 706).

    Q  = F · CA · (P − Y) · A / (3.6 · TB)       [m³/s]
    CA = CS · CW · CL                             contributing-area coefficient (≤ 1)
    P  = P24 · ARF                                design storm depth (mm)
    TB = TP + 2.3·K + TA                          base time (h)
    TA = ta_coefficient · L / (Q^0.25 · S^0.5)    attenuation time (h), iterated with Q

All coefficients come from ``data/trrl_parameters.yaml``. Until that file is marked
``verified: true`` every result carries a warning.
"""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class TRRLResult:
    q: float
    p24_mm: float
    arf: float
    p_mm: float
    cs: float
    cw: float
    cl: float
    ca: float
    y_mm: float
    runoff_mm: float
    tp_h: float
    k_h: float
    ta_h: float
    tb_h: float
    f: float
    iterations: int
    warnings: list[str] = field(default_factory=list)


def trrl_peak_flow(area_km2: float, p24_mm: float, flow_length_m: float, slope: float,
                   catchment_type: str, zone: str, land_use: str, params: dict) -> TRRLResult:
    if area_km2 <= 0 or p24_mm <= 0:
        raise ValueError("area and rainfall must be positive")
    warnings = []
    if not params.get("verified", False):
        warnings.append("TRRL coefficients UNVERIFIED: check data/trrl_parameters.yaml against "
                        "LR706 / DFR manual before using this flow.")
    if area_km2 > 200:
        warnings.append("Area exceeds 200 km², the range the TRRL method was developed for.")

    cs = float(params["cs_by_catchment_type"][catchment_type])
    cw = float(params["cw_by_zone"][zone])
    cl = float(params["cl_by_land_use"][land_use])
    ca = min(cs * cw * cl, 1.0)
    arf = max(1.0 - params["arf_coefficient"] * area_km2 ** params["arf_exponent"], 0.5)
    p = p24_mm * arf
    y = float(params["initial_retention_Y_mm"])
    runoff = ca * max(p - y, 0.0)
    tp = float(params["rainfall_time_TP_h"])
    k = float(params["k_by_catchment_type"][catchment_type])
    f = float(params["peak_flow_factor_F"])
    s = max(slope, 1e-4)
    l_km = flow_length_m / 1000.0

    ta, q, it = 0.0, 0.0, 0
    for it in range(1, 101):
        tb = tp + 2.3 * k + ta
        q_new = f * runoff * area_km2 / (3.6 * tb)
        ta_new = params["ta_coefficient"] * l_km / (max(q_new, 1e-6) ** 0.25 * s**0.5)
        if abs(q_new - q) < 1e-6 * max(q_new, 1e-9) and abs(ta_new - ta) < 1e-6:
            q, ta = q_new, ta_new
            break
        q, ta = q_new, ta_new
    tb = tp + 2.3 * k + ta
    q = f * runoff * area_km2 / (3.6 * tb)
    return TRRLResult(q, p24_mm, arf, p, cs, cw, cl, ca, y, runoff, tp, k, ta, tb, f, it, warnings)
