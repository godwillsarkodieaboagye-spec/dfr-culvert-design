"""Runoff coefficient: table lookup, area weighting, return-period factor."""
from __future__ import annotations

from dataclasses import dataclass

import pandas as pd

SLOPE_CLASSES = (("flat", 0.05), ("rolling", 0.10), ("hilly", float("inf")))


def slope_class(slope: float) -> str:
    """flat < 5 %, rolling 5–10 %, hilly > 10 % (classes of the rural C table)."""
    for name, upper in SLOPE_CLASSES:
        if slope < upper:
            return name
    return "hilly"


def lookup_c(table: pd.DataFrame, land_cover: str, soil: str, slope_cls: str) -> tuple[float, str]:
    row = table[
        (table.land_cover == land_cover) & (table.soil == soil) & (table.slope_class == slope_cls)
    ]
    if row.empty:
        raise KeyError(f"no C value for {land_cover} / {soil} / {slope_cls}")
    return float(row.C.iloc[0]), str(row.source.iloc[0])


@dataclass
class LandUsePart:
    land_cover: str
    soil: str
    fraction: float  # share of catchment area, 0–1


def composite_c(
    table: pd.DataFrame, parts: list[LandUsePart], slope: float
) -> tuple[float, list[dict]]:
    """Area-weighted C. Returns (C, breakdown rows for the report)."""
    total = sum(p.fraction for p in parts)
    if not parts or abs(total - 1.0) > 0.01:
        raise ValueError(f"land-use fractions must sum to 1.0 (got {total:.2f})")
    cls = slope_class(slope)
    rows, c_sum = [], 0.0
    for p in parts:
        c, src = lookup_c(table, p.land_cover, p.soil, cls)
        c_sum += c * p.fraction
        rows.append(
            {"land_cover": p.land_cover, "soil": p.soil, "slope_class": cls,
             "fraction": p.fraction, "C": c, "source": src}
        )
    return c_sum / total, rows


def adjust_for_return_period(c: float, return_period: int, factors: dict) -> tuple[float, float]:
    """Apply the return-period factor (capped at C = 1.0). Returns (C adjusted, factor)."""
    keys = sorted(int(k) for k in factors)
    applicable = [k for k in keys if k <= return_period]
    factor = float(factors[applicable[-1]]) if applicable else 1.0
    return min(c * factor, 1.0), factor
