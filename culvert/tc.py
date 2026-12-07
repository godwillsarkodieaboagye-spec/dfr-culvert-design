"""Time of concentration.

Kirpich (metric):          Tc[min] = 0.0195 · L^0.77 · S^-0.385   (L in m, S in m/m)
Bransby-Williams (metric): Tc[min] = 14.6 · L · A^-0.1 · S^-0.2   (L in km, A in km², S in m/m)
"""
from __future__ import annotations


def kirpich(length_m: float, slope: float) -> float:
    _check(length_m, slope)
    return 0.0195 * length_m**0.77 * slope**-0.385


def bransby_williams(length_m: float, slope: float, area_km2: float) -> float:
    _check(length_m, slope)
    if area_km2 <= 0:
        raise ValueError("area must be positive")
    return 14.6 * (length_m / 1000.0) * area_km2**-0.1 * slope**-0.2


def time_of_concentration(
    length_m: float,
    slope: float,
    area_km2: float,
    method: str = "kirpich",
    minimum_min: float = 10.0,
    override_min: float | None = None,
) -> tuple[float, str]:
    """Return (Tc in minutes, description of how it was obtained)."""
    if override_min is not None:
        return max(override_min, minimum_min), f"user override ({override_min:.1f} min)"
    if method == "kirpich":
        tc = kirpich(length_m, slope)
    elif method == "bransby_williams":
        tc = bransby_williams(length_m, slope, area_km2)
    else:
        raise ValueError(f"unknown Tc method {method!r}")
    note = f"{method.replace('_', '-')} = {tc:.1f} min"
    if tc < minimum_min:
        note += f", raised to minimum {minimum_min:.0f} min"
        tc = minimum_min
    return tc, note


def _check(length_m: float, slope: float) -> None:
    if length_m <= 0:
        raise ValueError("flow length must be positive")
    if slope <= 0:
        raise ValueError("slope must be positive (m/m)")
