"""Outlet protection: riprap apron sizing (after FHWA HEC-14, Chapter 10).

    D50 = c · D · (Q / (√g · D^2.5))^(4/3) · (D / TW)      circular, per barrel
    D50 = c · D · (Q / (√g · B · D^1.5))^(4/3) · (D / TW)  box, per barrel

The smallest riprap class with at least the required D50 sets the apron length
(× D) and thickness (× D50). Above the largest class an energy dissipator is needed.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

G = 9.81


@dataclass
class RiprapApron:
    d50_required_m: float
    riprap_class: str | None
    d50_m: float | None
    length_m: float | None
    width_m: float | None
    thickness_m: float | None
    tailwater_used_m: float
    notes: list[str] = field(default_factory=list)

    def summary(self) -> str:
        if self.riprap_class is None:
            return (f"required D50 {self.d50_required_m:.2f} m exceeds the largest riprap class: "
                    "design an energy dissipator / riprap basin")
        return (f"{self.riprap_class} riprap (D50 {self.d50_m:.3f} m), apron {self.length_m:.1f} m long × "
                f"{self.width_m:.1f} m wide × {self.thickness_m:.2f} m thick")


def riprap_apron(q_barrel: float, shape: str, span: float, rise: float, barrels: int,
                 tailwater: float, params: dict, verified: bool = False) -> RiprapApron:
    p = params["riprap_apron"]
    d = rise
    tw = max(tailwater, p["min_tailwater_over_d"] * d)
    if shape == "box":
        q_star = q_barrel / (math.sqrt(G) * span * d**1.5)
    else:
        q_star = q_barrel / (math.sqrt(G) * d**2.5)
    d50 = p["d50_coeff"] * d * q_star ** (4 / 3) * (d / tw)
    notes = []
    if tw > tailwater:
        notes.append(f"tailwater taken as {tw:.2f} m ({p['min_tailwater_over_d']} × D)")
    if not verified:
        notes.append("outlet protection coefficients UNVERIFIED (data/outlet_and_fords.yaml)")
    total_width = barrels * span + (barrels - 1) * 0.3  # 0.3 m nominal wall between barrels
    width = total_width + 2 * p["width_extra_each_side_d"] * d
    for c in sorted(p["classes"], key=lambda c: c["d50"]):
        if c["d50"] >= d50:
            return RiprapApron(d50, c["name"], c["d50"], c["length_d"] * d, width,
                               c["thickness_d50"] * c["d50"], tw, notes)
    return RiprapApron(d50, None, None, None, None, None, tw, notes)
