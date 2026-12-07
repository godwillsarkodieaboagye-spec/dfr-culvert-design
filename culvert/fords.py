"""Low-water crossings offered when a standard culvert is impractical.

Drift (paved dip): the road surface acts as a broad-crested weir, Q = C · L · H^1.5.
    The crossing length L is chosen so the depth H over it stays passable.
Vented ford: pipes under a low deck carry the frequent flow (e.g. 2-yr) without
    overtopping; larger floods pass over the deck. The deck length is chosen so the
    depth over the deck at the design flow stays within a limit.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

from . import hydraulics as hy


@dataclass
class Drift:
    length_m: float
    depth_m: float
    velocity_m_s: float
    notes: list[str] = field(default_factory=list)

    def summary(self) -> str:
        return (f"Drift {self.length_m:.0f} m long: {self.depth_m:.2f} m deep over the crossing at the "
                f"design flow, velocity about {self.velocity_m_s:.1f} m/s")


@dataclass
class VentedFord:
    vents: str
    vent_q_m3_s: float
    vent_capacity_m3_s: float
    deck_height_m: float
    deck_length_m: float
    overtop_depth_m: float
    overflow_m3_s: float
    notes: list[str] = field(default_factory=list)

    def summary(self) -> str:
        return (f"Vented ford: {self.vents} under a {self.deck_length_m:.0f} m deck "
                f"({self.deck_height_m:.2f} m high); vents pass {self.vent_capacity_m3_s:.2f} m³/s before "
                f"overtopping, {self.overtop_depth_m:.2f} m over the deck at the design flow")


def drift(q: float, params: dict) -> Drift:
    p = params["low_water_crossings"]
    h = p["drift_max_depth_m"]
    c = p["weir_coefficient"]
    length = q / (c * h**1.5)
    yc = 2 / 3 * h  # depth on a broad crest is about critical depth
    v = q / (length * yc)
    notes = [f"closed to traffic while water is deeper than {h:.2f} m",
             "needs cut-off walls and downstream apron against scour"]
    if v > 3.0:
        notes.append(f"velocity {v:.1f} m/s: dangerous for pedestrians and vehicles")
    return Drift(length, h, v, notes)


def vented_ford(q_design: float, q_vent: float, sizes: list[hy.CulvertSize], k: hy.InletCoeffs,
                slope: float, criteria: dict, params: dict) -> VentedFord | None:
    """Fewest/smallest pipes that pass ``q_vent`` below the deck, then deck length for the design flow."""
    p = params["low_water_crossings"]
    pipes = sorted((s for s in sizes if s.shape == "circular"), key=lambda s: s.rise)
    best = None
    for s in pipes:
        n = criteria["manning_n"].get(s.material, 0.013)
        b = hy.Barrel(s.shape, s.span, s.rise, n)
        deck = s.rise + p["vent_deck_thickness_m"]
        cap1 = hy.capacity_at_headwater(b, deck, p["vent_barrel_length_m"], slope, k, 0.0)
        if cap1 <= 0:
            continue
        nb = max(1, math.ceil(q_vent / cap1))
        if nb > p["vent_max_pipes"]:
            continue
        cand = (nb * s.span, nb, s, cap1, deck)
        if best is None or cand[0] < best[0]:
            best = cand
    short = False
    if best is None:
        # Even the maximum number of the largest pipes cannot pass the vent flow: use that
        # arrangement and accept more frequent overtopping.
        s = pipes[-1] if pipes else None
        if s is None:
            return None
        b = hy.Barrel(s.shape, s.span, s.rise, criteria["manning_n"].get(s.material, 0.013))
        deck = s.rise + p["vent_deck_thickness_m"]
        cap1 = hy.capacity_at_headwater(b, deck, p["vent_barrel_length_m"], slope, k, 0.0)
        best, short = (0, p["vent_max_pipes"], s, cap1, deck), True
    _, nb, s, cap1, deck = best
    cap = nb * cap1
    overflow = max(q_design - cap, 0.0)
    h = p["vent_max_overtop_depth_m"]
    length = max(overflow / (p["weir_coefficient"] * h**1.5), nb * (s.span + 0.3) + 1.0)
    depth = (overflow / (p["weir_coefficient"] * length)) ** (2 / 3) if overflow > 0 else 0.0
    notes = [f"overtops above about {cap:.2f} m³/s (vents sized for the {p['vent_return_period']}-yr flow "
             f"{q_vent:.2f} m³/s)",
             "deck must be designed to be overtopped: cut-off walls, scour apron, depth markers"]
    if short:
        notes.insert(0, f"even {nb} × {s.name} carry only {cap:.2f} m³/s, less than the "
                        f"{p['vent_return_period']}-yr flow: the ford will overtop more often than that")
    return VentedFord(f"{nb} × {s.name}", q_vent, cap, deck, length, depth, overflow, notes)
