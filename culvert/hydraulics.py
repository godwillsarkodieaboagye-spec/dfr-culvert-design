"""Culvert hydraulics after FHWA HDS-5 (Hydraulic Design of Highway Culverts).

Inlet control (SI, Ku = 1.811, X = Ku·Q / (A·D^0.5)):
    unsubmerged, form 1 (X ≤ 3.5):  HW/D = Hc/D + K·X^M + ks·S
    submerged          (X ≥ 4.0):  HW/D = c·X² + Y + ks·S
    3.5 < X < 4.0: linear interpolation between the two.
Outlet control (full-barrel energy balance):
    H  = [1 + ke + 19.63·n²·L / R^1.33] · V²/2g
    HW = H + ho − L·S,   ho = max(TW, (dc + D)/2)
The governing headwater is the larger of the two. All units SI (m, m³/s).
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

G = 9.81
KU_INLET_SI = 1.811
KU_OUTLET_SI = 19.63
UNSUBMERGED_LIMIT = 3.5
SUBMERGED_LIMIT = 4.0


# --------------------------------------------------------------------------- geometry
@dataclass(frozen=True)
class Barrel:
    shape: str        # "circular" | "box"
    span: float       # diameter for circular
    rise: float
    n: float = 0.013  # Manning roughness

    def full_area(self) -> float:
        return math.pi * self.span**2 / 4 if self.shape == "circular" else self.span * self.rise

    def full_perimeter(self) -> float:
        return math.pi * self.span if self.shape == "circular" else 2 * (self.span + self.rise)

    def section(self, y: float) -> tuple[float, float, float]:
        """(flow area, top width, wetted perimeter) at depth y."""
        y = min(max(y, 1e-9), self.rise)
        if self.shape == "box":
            return self.span * y, self.span, self.span + 2 * y
        d = self.span
        theta = 2 * math.acos(max(-1.0, min(1.0, 1 - 2 * y / d)))
        area = d * d / 8 * (theta - math.sin(theta))
        top = d * math.sin(theta / 2)
        return area, max(top, 1e-9), d * theta / 2


def _bisect(f, lo: float, hi: float, iters: int = 100) -> float:
    flo = f(lo)
    for _ in range(iters):
        mid = 0.5 * (lo + hi)
        fm = f(mid)
        if (fm > 0) == (flo > 0):
            lo, flo = mid, fm
        else:
            hi = mid
    return 0.5 * (lo + hi)


def critical_depth(b: Barrel, q: float) -> float:
    """Critical depth (capped at the rise)."""
    def f(y):
        a, t, _ = b.section(y)
        return q * q * t / (G * a**3) - 1.0

    top = 0.999 * b.rise
    if f(top) > 0:  # still supercritical at the crown
        return b.rise
    return _bisect(f, 1e-6, top)


def normal_depth(b: Barrel, q: float, slope: float) -> float:
    """Normal depth by Manning; returns the rise if the barrel cannot carry Q in open-channel flow."""
    if slope <= 0:
        return b.rise

    def cap(y):
        a, _, p = b.section(y)
        return a * (a / p) ** (2 / 3) * math.sqrt(slope) / b.n

    hi = 0.938 * b.rise if b.shape == "circular" else 0.999 * b.rise
    if cap(hi) < q:
        return b.rise
    return _bisect(lambda y: cap(y) - q, 1e-6, hi)


def trapezoid_normal_depth(q: float, bottom: float, side_slope: float, n: float, slope: float) -> float:
    """Normal depth in a trapezoidal channel (for tailwater)."""
    if q <= 0:
        return 0.0
    def cap(y):
        a = (bottom + side_slope * y) * y
        p = bottom + 2 * y * math.sqrt(1 + side_slope**2)
        return a * (a / p) ** (2 / 3) * math.sqrt(slope) / n
    hi = 1.0
    while cap(hi) < q:
        hi *= 2
    return _bisect(lambda y: cap(y) - q, 1e-6, hi)


# --------------------------------------------------------------------------- inlet / outlet control
@dataclass(frozen=True)
class InletCoeffs:
    inlet_id: str
    description: str
    form: int
    K: float
    M: float
    c: float
    Y: float
    ke: float
    slope_coeff: float = -0.5
    verified: bool = False


def inlet_control_hw(b: Barrel, q: float, slope: float, k: InletCoeffs) -> tuple[float, str]:
    """Inlet-control headwater (m above inlet invert) and regime."""
    d = b.rise
    x = KU_INLET_SI * q / (b.full_area() * math.sqrt(d))

    def unsub():
        if k.form == 1:
            dc = critical_depth(b, q)
            a, t, _ = b.section(dc)
            hc = dc + a / (2 * t)  # specific head at critical depth
            return hc / d + k.K * x**k.M + k.slope_coeff * slope
        return k.K * x**k.M

    def sub():
        return k.c * x * x + k.Y + k.slope_coeff * slope

    if x <= UNSUBMERGED_LIMIT:
        return unsub() * d, "unsubmerged"
    if x >= SUBMERGED_LIMIT:
        return sub() * d, "submerged"
    w = (x - UNSUBMERGED_LIMIT) / (SUBMERGED_LIMIT - UNSUBMERGED_LIMIT)
    return ((1 - w) * unsub() + w * sub()) * d, "transition"


def outlet_control_hw(b: Barrel, q: float, length: float, slope: float, ke: float,
                      tailwater: float) -> tuple[float, float]:
    """Outlet-control headwater (m above inlet invert) and total loss H."""
    a = b.full_area()
    r = a / b.full_perimeter()
    v = q / a
    h = (1 + ke + KU_OUTLET_SI * b.n**2 * length / r**1.33) * v * v / (2 * G)
    dc = critical_depth(b, q)
    ho = max(tailwater, (dc + b.rise) / 2)
    return h + ho - length * slope, h


@dataclass
class HydraulicResult:
    q_barrel: float
    hw_inlet: float
    inlet_regime: str
    hw_outlet: float
    outlet_loss: float
    hw: float
    control: str
    critical_depth: float
    normal_depth: float
    outlet_depth: float
    outlet_velocity: float


def analyse_barrel(b: Barrel, q: float, length: float, slope: float, k: InletCoeffs,
                   tailwater: float, blockage: float = 0.0) -> HydraulicResult:
    """Headwater and outlet conditions for one barrel carrying ``q``.

    ``blockage`` (0–0.9) is the share of the opening assumed lost to sediment and debris.
    Headwater is computed for q / (1 − blockage), i.e. the flow the clear opening would
    need to pass if the barrel area were reduced by that fraction; outlet velocity uses
    the actual flow.
    """
    if not 0 <= blockage < 0.9:
        raise ValueError("blockage must be between 0 and 0.9")
    q_hw = q / (1.0 - blockage)
    hwi, regime = inlet_control_hw(b, q_hw, slope, k)
    hwo, h = outlet_control_hw(b, q_hw, length, slope, k.ke, tailwater)
    dc = critical_depth(b, q)
    yn = normal_depth(b, q, slope)
    if hwi >= hwo:
        control = "inlet"
        y_out = min(yn, b.rise)          # barrel flows at normal depth
    else:
        control = "outlet"
        y_out = min(max(dc, tailwater), b.rise)
    a_out, _, _ = b.section(y_out)
    return HydraulicResult(q, hwi, regime, hwo, h, max(hwi, hwo), control, dc, yn, y_out, q / a_out)


# --------------------------------------------------------------------------- sizing
@dataclass(frozen=True)
class CulvertSize:
    name: str
    shape: str
    material: str
    span: float
    rise: float
    wall: float


@dataclass
class SizingOption:
    size: CulvertSize
    barrels: int
    inlet: InletCoeffs
    result: HydraulicResult
    allowable_hw: float
    cover: float
    passes_hw: bool
    passes_cover: bool
    passes_velocity: bool
    notes: list[str] = field(default_factory=list)

    @property
    def opening_area(self) -> float:
        return self.barrels * Barrel(self.size.shape, self.size.span, self.size.rise).full_area()

    @property
    def acceptable(self) -> bool:
        return self.passes_hw and self.passes_cover

    def label(self) -> str:
        return f"{self.barrels} × {self.size.name}"


@dataclass
class SiteHydraulics:
    design_q: float          # m³/s
    length: float            # barrel length, m
    slope: float             # barrel slope, m/m
    fill_height: float       # road edge level above inlet invert, m
    tailwater: float = 0.0   # m above outlet invert
    blockage: float = 0.0    # share of opening assumed blocked (0–0.9)


def size_culvert(site: SiteHydraulics, sizes: list[CulvertSize], inlets: dict[str, InletCoeffs],
                 criteria: dict) -> tuple[SizingOption | None, list[SizingOption]]:
    """Evaluate every standard size × barrel count. ``inlets`` maps shape -> inlet coefficients.

    Returns (recommended option or None, all options ranked).
    """
    options: list[SizingOption] = []
    for s in sizes:
        if s.shape not in inlets:
            continue
        if s.shape == "circular" and s.rise < criteria["min_pipe_diameter_m"] - 1e-9:
            continue
        n = criteria["manning_n"].get(s.material, 0.013)
        b = Barrel(s.shape, s.span, s.rise, n)
        k = inlets[s.shape]
        cover = site.fill_height - s.rise - s.wall
        allowable = min(criteria["max_hw_over_d"] * s.rise, site.fill_height - criteria["freeboard_m"])
        for nb in range(1, criteria["max_barrels"] + 1):
            r = analyse_barrel(b, site.design_q / nb, site.length, site.slope, k, site.tailwater,
                               site.blockage)
            opt = SizingOption(
                size=s, barrels=nb, inlet=k, result=r, allowable_hw=allowable, cover=cover,
                passes_hw=r.hw <= allowable + 1e-9,
                passes_cover=cover >= criteria["min_cover_m"] - 1e-9,
                passes_velocity=r.outlet_velocity <= criteria["max_outlet_velocity_m_s"] + 1e-9,
            )
            if not opt.passes_hw:
                opt.notes.append(f"headwater {r.hw:.2f} m > allowable {allowable:.2f} m")
            if not opt.passes_cover:
                opt.notes.append(f"cover {cover:.2f} m < minimum {criteria['min_cover_m']:.2f} m")
            if not opt.passes_velocity:
                opt.notes.append(f"outlet velocity {r.outlet_velocity:.2f} m/s: outlet protection needed")
            if not k.verified:
                opt.notes.append("inlet coefficients unverified against HDS-5")
            options.append(opt)

    # Smallest opening that meets headwater and cover. Outlet velocity barely changes with
    # size (it is set mainly by barrel slope), so a high velocity calls for outlet
    # protection rather than a bigger culvert; it only breaks ties.
    options.sort(key=lambda o: (not o.acceptable, round(o.opening_area, 6), o.barrels,
                                not o.passes_velocity))
    recommended = next((o for o in options if o.acceptable), None)
    return recommended, options


# --------------------------------------------------------------------------- existing culverts
@dataclass
class ExistingCheck:
    label: str
    result: HydraulicResult          # at the design flow
    allowable_hw: float
    capacity_q: float                # total flow at the allowable headwater
    design_q: float
    blockage: float
    adequate: bool
    overtops: bool
    notes: list[str] = field(default_factory=list)

    @property
    def capacity_ratio(self) -> float:
        return self.capacity_q / self.design_q if self.design_q > 0 else float("inf")


def capacity_at_headwater(b: Barrel, hw_limit: float, length: float, slope: float, k: InletCoeffs,
                          tailwater: float, blockage: float = 0.0) -> float:
    """Largest flow per barrel whose governing headwater does not exceed ``hw_limit``."""
    def hw(q):
        return analyse_barrel(b, q, length, slope, k, tailwater, blockage).hw

    if hw(1e-4) > hw_limit:
        return 0.0
    hi = 1.0
    while hw(hi) <= hw_limit and hi < 1e4:
        hi *= 2
    return _bisect(lambda q: hw(q) - hw_limit, 1e-4, hi, iters=60)


def check_existing(size: CulvertSize, barrels: int, k: InletCoeffs, site: SiteHydraulics,
                   criteria: dict) -> ExistingCheck:
    """Is an existing culvert adequate for the design flow?"""
    n = criteria["manning_n"].get(size.material, 0.013)
    b = Barrel(size.shape, size.span, size.rise, n)
    allowable = min(criteria["max_hw_over_d"] * size.rise, site.fill_height - criteria["freeboard_m"])
    r = analyse_barrel(b, site.design_q / barrels, site.length, site.slope, k, site.tailwater, site.blockage)
    cap = barrels * capacity_at_headwater(b, allowable, site.length, site.slope, k, site.tailwater,
                                          site.blockage)
    adequate = r.hw <= allowable + 1e-9
    chk = ExistingCheck(f"{barrels} × {size.name}", r, allowable, cap, site.design_q, site.blockage,
                        adequate, r.hw > site.fill_height)
    if adequate:
        chk.notes.append(f"adequate: carries {cap:.2f} m³/s at allowable headwater "
                         f"({chk.capacity_ratio:.0%} of design flow)")
    else:
        chk.notes.append(f"INADEQUATE: carries only {cap:.2f} m³/s at allowable headwater "
                         f"({chk.capacity_ratio:.0%} of the {site.design_q:.2f} m³/s design flow)")
    if chk.overtops:
        chk.notes.append(f"design flow overtops the road (headwater {r.hw:.2f} m > fill {site.fill_height:.2f} m)")
    if r.outlet_velocity > criteria["max_outlet_velocity_m_s"]:
        chk.notes.append(f"outlet velocity {r.outlet_velocity:.2f} m/s: check for scour at outlet")
    return chk
