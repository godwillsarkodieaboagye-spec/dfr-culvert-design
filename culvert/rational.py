"""Rational method: Q = C i A / 3.6  (A in km², i in mm/h, Q in m³/s)."""
from __future__ import annotations


def rational_peak_flow(c: float, intensity_mm_h: float, area_km2: float) -> float:
    if not 0 < c <= 1:
        raise ValueError(f"runoff coefficient must be in (0, 1], got {c}")
    if intensity_mm_h <= 0 or area_km2 <= 0:
        raise ValueError("intensity and area must be positive")
    return c * intensity_mm_h * area_km2 / 3.6


def method_for_area(area_km2: float, criteria: dict) -> str:
    """Return 'rational', 'both' or 'trrl' for a catchment area."""
    if area_km2 > criteria["rational_max_area_km2"]:
        return "trrl"
    if area_km2 > criteria["both_methods_from_km2"]:
        return "both"
    return "rational"
