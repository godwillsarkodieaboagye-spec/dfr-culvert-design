"""Full design chain for one culvert crossing.

catchment → rainfall (IDF at Tc, climate uplift) → runoff C → peak flow
(rational / TRRL / both by area) → HDS-5 sizing (pipes at the pipe return
period, boxes at the box return period) → check-flood overtopping test.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from . import hydraulics as hy
from . import fords, idf, outlet, rational, runoff, tc, trrl
from .config import DesignData


@dataclass
class CrossingInput:
    crossing_id: str
    lat: float
    lon: float
    area_km2: float
    flow_length_m: float
    slope_85_10: float            # main-stream slope for Tc and TRRL (m/m)
    mean_slope: float             # mean catchment slope for the C slope class (m/m)
    land_use: list[runoff.LandUsePart]
    # hydraulics
    barrel_length_m: float = 10.0
    barrel_slope: float = 0.01
    fill_height_m: float = 2.5     # road edge above inlet invert
    tailwater_m: float | None = None  # None → normal depth in the downstream channel
    channel_bottom_m: float = 1.0
    channel_side_slope: float = 1.5
    channel_n: float = 0.035
    shapes: tuple[str, ...] = ("circular", "box")
    pipe_inlet: str = "pipe_sq_headwall"
    box_inlet: str = "box_wing_30_75"
    # hydrology options
    idf_method: str = "nearest"
    tc_method: str | None = None
    tc_override_min: float | None = None
    return_period_override: int | None = None
    method_override: str | None = None  # rational | trrl | both
    trrl_catchment_type: str = "Gently rolling, moderate soils"
    trrl_zone: str = "Wet (forest zone)"
    trrl_land_use: str = "Mixed farmland / bush"
    catchment_flags: list[str] = field(default_factory=list)
    catchment_source: str = ""
    blockage_percent: float | None = None   # None → design criteria value
    # Existing culvert to check (rehabilitation): shape 'circular'|'box', span, rise (m),
    # barrels, material, optional inlet id. None → new crossing.
    existing: dict | None = None


@dataclass
class FlowEstimate:
    return_period: int
    method: str
    q: float
    detail: dict


@dataclass
class DesignResult:
    inp: CrossingInput
    method: str
    tc_min: float
    tc_note: str
    c_base: float
    c_rows: list[dict]
    flows: dict[str, FlowEstimate]          # key: "pipe", "box", "check"
    recommended: hy.SizingOption | None
    options: list[hy.SizingOption]
    check_flood_hw: float | None
    overtops: bool | None
    tailwater_m: float
    warnings: list[str]
    provenance: list[str]
    blockage: float = 0.0
    existing_check: hy.ExistingCheck | None = None
    outlet_protection: outlet.RiprapApron | None = None
    drift: fords.Drift | None = None
    vented_ford: fords.VentedFord | None = None


INFO_PREFIXES = ("Streams burned", "merged with upstream", "from crossing CSV", "added by clicking",
                 "moved by the user")
DATA_WORDS = ("PROVISIONAL", "ILLUSTRATIVE", "UNVERIFIED")


def message_kind(msg: str) -> str:
    """'info' (what the app did), 'data' (data still provisional/unverified, the same for
    every crossing) or 'design' (needs an engineer's attention for this crossing)."""
    if msg.startswith(INFO_PREFIXES) or "merged with upstream" in msg:
        return "info"
    if any(w in msg for w in DATA_WORDS) and not msg.startswith(("UNCERTAIN", "UNSTABLE", "EDGE")):
        return "data"
    return "design"


def inlet_from_data(data: DesignData, inlet_id: str) -> hy.InletCoeffs:
    r = data.inlet_coeffs.set_index("inlet_id").loc[inlet_id]
    return hy.InletCoeffs(inlet_id, r.description, int(r.form), float(r.K), float(r.M),
                          float(r.c), float(r.Y), float(r.ke), float(r.slope_coeff), bool(r.verified))


def sizes_from_data(data: DesignData) -> list[hy.CulvertSize]:
    return [hy.CulvertSize(r.name, r.shape, r.material, float(r.span_m), float(r.rise_m), float(r.wall_m))
            for r in data.culvert_sizes.itertuples()]


def _flow(inp: CrossingInput, data: DesignData, T: int, method: str, tc_min: float,
          c_base: float, uplift: float) -> FlowEstimate:
    crit = data.criteria
    detail: dict = {}
    qs = {}
    if method in ("rational", "both"):
        i_raw, src, contrib = idf.design_intensity(data.idf_stations, inp.lat, inp.lon, T, tc_min,
                                                   method=inp.idf_method)
        i = i_raw * uplift
        c_adj, factor = runoff.adjust_for_return_period(c_base, T, crit["c_return_period_factor"])
        q = rational.rational_peak_flow(c_adj, i, inp.area_km2)
        qs["rational"] = q
        detail["rational"] = {"intensity_raw_mm_h": i_raw, "climate_uplift": uplift,
                              "intensity_mm_h": i, "idf_source": src, "stations": contrib,
                              "c_factor": factor, "c": c_adj, "q": q}
    if method in ("trrl", "both"):
        i24, src, contrib = idf.design_intensity(data.idf_stations, inp.lat, inp.lon, T, 1440,
                                                 method=inp.idf_method)
        p24 = i24 * 24 * uplift
        r = trrl.trrl_peak_flow(inp.area_km2, p24, inp.flow_length_m, inp.slope_85_10,
                                inp.trrl_catchment_type, inp.trrl_zone, inp.trrl_land_use, data.trrl)
        qs["trrl"] = r.q
        detail["trrl"] = {"result": r, "idf_source": src, "q": r.q}
    used = max(qs, key=qs.get)
    detail["governing"] = used
    return FlowEstimate(T, method, qs[used], detail)


def design_crossing(inp: CrossingInput, data: DesignData) -> DesignResult:
    crit = data.criteria
    warnings: list[str] = list(inp.catchment_flags)
    provenance: list[str] = []

    if crit.get("provisional", True):
        warnings.append("Design criteria are PROVISIONAL defaults: confirm against the DFR manual.")
    if data.idf_stations.source.str.contains("ILLUSTRATIVE").any():
        warnings.append("IDF data includes ILLUSTRATIVE stations: load GMet station data before design use.")
    if data.runoff_coefficients.source.str.contains("PROVISIONAL").any():
        warnings.append("Runoff coefficients are PROVISIONAL: replace with the DFR/GHA manual table.")

    nearest = idf.station_distances(data.idf_stations, inp.lat, inp.lon).iloc[0]
    if nearest.distance_km > 50:
        warnings.append(f"Nearest rainfall station ({nearest.station}) is {nearest.distance_km:.0f} km away: "
                        "intensity may not represent the site; add a closer GMet station.")

    method = inp.method_override or rational.method_for_area(inp.area_km2, crit)
    if method == "rational" and inp.area_km2 > crit["rational_max_area_km2"]:
        warnings.append(f"Rational method forced on {inp.area_km2:.2f} km² (above "
                        f"{crit['rational_max_area_km2']} km² limit).")
    tc_min, tc_note = tc.time_of_concentration(
        inp.flow_length_m, max(inp.slope_85_10, 1e-4), inp.area_km2,
        method=inp.tc_method or crit["tc_method"], minimum_min=crit["tc_min_minutes"],
        override_min=inp.tc_override_min)
    c_base, c_rows = runoff.composite_c(data.runoff_coefficients, inp.land_use, inp.mean_slope)
    uplift = 1.0 + crit["climate_uplift_percent"] / 100.0

    rp = crit["return_period"]
    flows: dict[str, FlowEstimate] = {}
    for key, T in (("pipe", rp["pipe_culvert"]), ("box", rp["box_culvert"]), ("check", rp["check_flood"])):
        T = inp.return_period_override if (inp.return_period_override and key != "check") else T
        flows[key] = _flow(inp, data, int(T), method, tc_min, c_base, uplift)
        if method in ("trrl", "both"):
            for w in flows[key].detail["trrl"]["result"].warnings:
                if w not in warnings:
                    warnings.append(w)

    # Tailwater from the downstream channel at the pipe design flow unless given
    if inp.tailwater_m is not None:
        tw = inp.tailwater_m
        provenance.append(f"Tailwater {tw:.2f} m (user input)")
    else:
        tw = hy.trapezoid_normal_depth(flows["pipe"].q, inp.channel_bottom_m, inp.channel_side_slope,
                                       inp.channel_n, max(inp.barrel_slope, 1e-4))
        provenance.append(f"Tailwater {tw:.2f} m = normal depth in downstream channel "
                          f"(b {inp.channel_bottom_m} m, z {inp.channel_side_slope}, n {inp.channel_n})")

    blockage = (inp.blockage_percent if inp.blockage_percent is not None
                else crit.get("blockage_percent", 0.0)) / 100.0
    if blockage > 0:
        provenance.append(f"Blockage allowance {blockage:.0%} of the opening (headwater computed for "
                          f"Q / {1 - blockage:.2f})")
    sizes = sizes_from_data(data)
    options: list[hy.SizingOption] = []
    for shape, key, inlet_id in (("circular", "pipe", inp.pipe_inlet), ("box", "box", inp.box_inlet)):
        if shape not in inp.shapes:
            continue
        site = hy.SiteHydraulics(flows[key].q, inp.barrel_length_m, inp.barrel_slope,
                                 inp.fill_height_m, tw, blockage)
        _, opts = hy.size_culvert(site, [s for s in sizes if s.shape == shape],
                                  {shape: inlet_from_data(data, inlet_id)}, crit)
        for o in opts:
            o.notes.insert(0, f"sized for {flows[key].return_period}-yr flow {flows[key].q:.2f} m³/s")
        options.extend(opts)
    options.sort(key=lambda o: (not o.acceptable, round(o.opening_area, 6), o.barrels, not o.passes_velocity))
    recommended = next((o for o in options if o.acceptable), None)
    if recommended is None:
        warnings.append("No standard culvert meets the criteria: consider raising the road, a larger "
                        "box / multi-cell structure, or a bridge.")

    check_hw = overtops = None
    if recommended:
        b = hy.Barrel(recommended.size.shape, recommended.size.span, recommended.size.rise,
                      crit["manning_n"].get(recommended.size.material, 0.013))
        r = hy.analyse_barrel(b, flows["check"].q / recommended.barrels, inp.barrel_length_m,
                              inp.barrel_slope, recommended.inlet, tw, blockage)
        check_hw, overtops = r.hw, r.hw > inp.fill_height_m
        if overtops:
            warnings.append(f"Check flood ({flows['check'].return_period}-yr, {flows['check'].q:.2f} m³/s) "
                            f"headwater {r.hw:.2f} m overtops the road (fill {inp.fill_height_m:.2f} m): "
                            "provide a protected overflow section or upsize.")

    of = data.outlet_fords
    of_verified = bool(of and of.get("verified"))

    # Outlet protection for the recommended culvert when outlet velocity is too high
    apron = None
    if recommended and not recommended.passes_velocity and of:
        apron = outlet.riprap_apron(recommended.result.q_barrel, recommended.size.shape,
                                    recommended.size.span, recommended.size.rise, recommended.barrels,
                                    tw, of, of_verified)

    # Existing culvert check (rehabilitation)
    existing_check = None
    if inp.existing:
        e = inp.existing
        shape = e.get("shape", "circular")
        size = hy.CulvertSize(e.get("name") or (f"Pipe {e['rise'] * 1000:.0f}" if shape == "circular"
                                                else f"Box {e['span']:g}x{e['rise']:g}"),
                              shape, e.get("material", "concrete"), float(e["span"]), float(e["rise"]),
                              float(e.get("wall", 0.1)))
        inlet_id = e.get("inlet") or (inp.pipe_inlet if shape == "circular" else inp.box_inlet)
        key = "pipe" if shape == "circular" else "box"
        site = hy.SiteHydraulics(flows[key].q, inp.barrel_length_m, inp.barrel_slope,
                                 inp.fill_height_m, tw, blockage)
        existing_check = hy.check_existing(size, int(e.get("barrels", 1)), inlet_from_data(data, inlet_id),
                                           site, crit)
        if not existing_check.adequate:
            warnings.append(f"Existing culvert {existing_check.label} is INADEQUATE "
                            f"({existing_check.capacity_ratio:.0%} of design flow): replace or supplement.")

    # Low-water crossings when no culvert works or flows are large
    drift_opt = vent_opt = None
    if of:
        lw = of["low_water_crossings"]
        q_box = flows["box"].q
        if recommended is None or q_box > lw["offer_when_q_above_m3_s"]:
            drift_opt = fords.drift(q_box, of)
            q_vent = _flow(inp, data, int(lw["vent_return_period"]), method, tc_min, c_base, uplift).q
            vent_opt = fords.vented_ford(q_box, q_vent, sizes, inlet_from_data(data, inp.pipe_inlet),
                                         inp.barrel_slope, crit, of)
            if not of_verified:
                for o in (drift_opt, vent_opt):
                    if o:
                        o.notes.append("low-water crossing coefficients UNVERIFIED (data/outlet_and_fords.yaml)")

    provenance.append(f"Catchment: {inp.catchment_source or 'user input'}")
    provenance.append(f"Tc: {tc_note}")
    return DesignResult(inp, method, tc_min, tc_note, c_base, c_rows, flows, recommended, options,
                        check_hw, overtops, tw, warnings, provenance, blockage, existing_check, apron,
                        drift_opt, vent_opt)
