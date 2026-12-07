"""Relief (cross-drain / mitre) culverts along a road.

The road profile is sampled from the DEM and smoothed. Water in the side drain runs
downhill from each crest. Walking downhill, the drain collects runoff from a strip of
width w:  Q(L) = C · i · w · L / 3.6e6   (m³/s; i mm/h, w and L in m).
A relief culvert is placed where, at the local gradient, the drain would
    * run deeper than its depth less freeboard (capacity), or
    * flow faster than the erosion limit (velocity), or
    * exceed the maximum spacing,
and at every sag (low point) that is not served by a stream crossing. A stream crossing
also empties the drain. Each relief culvert is then sized like any other culvert.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np
import rasterio
from pyproj import Transformer
from shapely.geometry import LineString, MultiLineString
from shapely.ops import transform as shp_transform

from . import hydraulics as hy


@dataclass
class DrainState:
    q: float
    depth: float
    velocity: float


@dataclass
class ReliefCulvert:
    relief_id: str
    chainage_m: float
    lon: float
    lat: float
    reason: str
    gradient: float
    drained_length_m: float
    q_m3_s: float
    drain_velocity_m_s: float
    size: str = ""
    hw_m: float | None = None
    notes: list[str] = field(default_factory=list)


@dataclass
class ReliefResult:
    culverts: list[ReliefCulvert]
    chainage: np.ndarray
    z: np.ndarray
    z_smooth: np.ndarray
    gradient: np.ndarray
    intensity_mm_h: float
    notes: list[str]
    lined_stretches: list[tuple[float, float]] = field(default_factory=list)


def drain_state(q: float, gradient: float, p: dict) -> DrainState:
    s = max(abs(gradient), 1e-4)
    if q <= 0:
        return DrainState(0.0, 0.0, 0.0)
    y = hy.trapezoid_normal_depth(q, p["drain_bottom_width_m"], p["drain_side_slope"], p["drain_manning_n"], s)
    a = (p["drain_bottom_width_m"] + p["drain_side_slope"] * y) * y
    return DrainState(q, y, q / a)


def _exceeds(st: DrainState, p: dict) -> str | None:
    if st.depth > p["drain_depth_m"] - p["drain_freeboard_m"]:
        return "drain capacity"
    if st.velocity > p["drain_max_velocity_m_s"]:
        return "drain velocity"
    return None


def road_profile(road_utm, dem_path, step: float):
    lines = list(road_utm.geoms) if isinstance(road_utm, MultiLineString) else [road_utm]
    pts, ch, off = [], [], 0.0
    for ln in lines:
        n = max(2, int(ln.length // step) + 1)
        for i in range(n):
            d = ln.length * i / (n - 1)
            p = ln.interpolate(d)
            pts.append((p.x, p.y))
            ch.append(off + d)
        off += ln.length
    with rasterio.open(dem_path) as src:
        z = np.array([v[0] for v in src.sample(pts)], dtype=float)
        nod = src.nodata
    if nod is not None:
        z[z == nod] = np.nan
    if np.isnan(z).all():
        raise ValueError("road lies outside the DEM")
    idx = np.arange(len(z))
    good = ~np.isnan(z)
    z = np.interp(idx, idx[good], z[good])
    return np.array(ch), np.array(pts), z


def plan_relief_culverts(road_wgs84, dem_path, dem_crs, stream_chainages: list[float],
                         intensity_mm_h: float, criteria: dict) -> ReliefResult:
    p = criteria["relief"]
    to_utm = Transformer.from_crs("EPSG:4326", dem_crs, always_xy=True)
    to_wgs = Transformer.from_crs(dem_crs, "EPSG:4326", always_xy=True)
    road_utm = shp_transform(to_utm.transform, road_wgs84)
    ch, xy, z = road_profile(road_utm, dem_path, p["profile_step_m"])
    win = max(1, int(round(p["profile_smoothing_m"] / p["profile_step_m"])) | 1)
    pad = win // 2
    zs = np.convolve(np.pad(z, pad, mode="edge"), np.ones(win) / win, mode="valid")
    g = np.gradient(zs, ch)

    # flow direction along the road at each sample: +1 = towards higher chainage
    flat = p["flat_gradient"]
    direction = np.where(g < -flat, 1, np.where(g > flat, -1, 0))
    for i in range(1, len(direction)):          # flat stretches continue the previous direction
        if direction[i] == 0:
            direction[i] = direction[i - 1]
    for i in range(len(direction) - 2, -1, -1):
        if direction[i] == 0:
            direction[i] = direction[i + 1] or 1

    q_per_m = p["strip_c"] * intensity_mm_h * p["contributing_width_m"] / 3.6e6
    streams = np.array(sorted(stream_chainages)) if stream_chainages else np.array([])

    def near_stream(c):
        return streams.size and np.min(np.abs(streams - c)) < p["skip_near_stream_m"]

    placed: list[tuple[int, str, float, DrainState]] = []
    steep: list[float] = []   # chainages where the drain is too fast even at practical spacing
    min_prac = p.get("min_practical_spacing_m", p["min_spacing_m"])

    # Split into runs of constant flow direction; walk each run downhill.
    runs, start = [], 0
    for i in range(1, len(direction) + 1):
        if i == len(direction) or direction[i] != direction[start]:
            runs.append((start, i - 1, direction[start]))
            start = i
    for a, b, d in runs:
        order = list(range(a, b + 1)) if d == 1 else list(range(b, a - 1, -1))
        length, last = 0.0, order[0]
        for j in order[1:]:
            step = abs(ch[j] - ch[last])
            crossed = streams.size and np.any((streams - min(ch[j], ch[last])) * (streams - max(ch[j], ch[last])) <= 0)
            if crossed:                       # drain empties into the stream crossing
                length, last = 0.0, j
                continue
            length += step
            st = drain_state(q_per_m * length, g[j], p)
            reason = _exceeds(st, p)
            if reason == "drain velocity" and length < min_prac:
                # Culverts closer than this are impractical: protect the drain instead and
                # space culverts by capacity / maximum spacing.
                steep.append(float(ch[j]))
                reason = None
                if st.depth > p["drain_depth_m"] - p["drain_freeboard_m"]:
                    reason = "drain capacity"
            if reason is None and length > p["max_spacing_m"]:
                reason = "max spacing"
            if reason == "drain velocity" and steep and abs(steep[-1] - ch[j]) <= 2 * p["profile_step_m"]:
                reason = None  # inside a protected stretch: velocity no longer governs
            if reason and length >= p["min_spacing_m"] and not near_stream(ch[j]):
                placed.append((j, reason, length, st))
                length = 0.0
            last = j
        # sag at the downhill end of the run (unless the road ends here)
        end = order[-1]
        is_sag = 0 < end < len(ch) - 1
        if is_sag and length >= p["min_spacing_m"] and not near_stream(ch[end]):
            placed.append((end, "sag point", length, drain_state(q_per_m * length, g[end], p)))

    # Runs meeting at a sag both place a culvert there: merge culverts within min spacing.
    placed.sort(key=lambda t: ch[t[0]])
    merged: list[tuple[int, str, float, DrainState]] = []
    for item in placed:
        if merged and ch[item[0]] - ch[merged[-1][0]] < p["min_spacing_m"]:
            prev = merged[-1]
            reason = prev[1] if "sag" in prev[1] else item[1]
            merged[-1] = (prev[0], reason, prev[2] + item[2],
                          drain_state(prev[3].q + item[3].q, g[prev[0]], p))
        else:
            merged.append(item)

    culverts = []
    for k, (j, reason, length, st) in enumerate(merged, 1):
        lon, lat = to_wgs.transform(*xy[j])
        culverts.append(ReliefCulvert(f"R{k:02d}", float(ch[j]), lon, lat, reason, float(g[j]),
                                      float(length), st.q, st.velocity))
    notes = [f"Drain inflow {q_per_m * 1000:.3f} l/s per metre of road (C {p['strip_c']}, "
             f"i {intensity_mm_h:.0f} mm/h, width {p['contributing_width_m']} m)."]
    # group steep chainages into stretches
    stretches: list[tuple[float, float]] = []
    for c in sorted(set(steep)):
        if stretches and c - stretches[-1][1] <= 3 * p["profile_step_m"]:
            stretches[-1] = (stretches[-1][0], c)
        else:
            stretches.append((c, c))
    stretches = [(a - p["profile_step_m"], b) for a, b in stretches]
    if stretches:
        total = sum(b - a for a, b in stretches)
        notes.append(f"{len(stretches)} steep stretches ({total:.0f} m) where the side drain exceeds "
                     f"{p['drain_max_velocity_m_s']} m/s even at {min_prac:.0f} m spacing: line the drain "
                     "or add scour checks there.")
    for c in culverts:
        if any(a <= c.chainage_m <= b + p["profile_step_m"] for a, b in stretches):
            c.notes.append("in a steep stretch: lined / scour-protected drain")
    return ReliefResult(culverts, ch, z, zs, g, intensity_mm_h, notes, stretches)


def size_relief_culverts(res: ReliefResult, sizes: list[hy.CulvertSize], inlet: hy.InletCoeffs,
                         criteria: dict, blockage: float = 0.0) -> None:
    """Size each relief culvert (pipes only) in place."""
    p = criteria["relief"]
    pipes = [s for s in sizes if s.shape == "circular"]
    for c in res.culverts:
        site = hy.SiteHydraulics(c.q_m3_s, p["barrel_length_m"], max(0.01, abs(c.gradient)),
                                 p["fill_height_m"], 0.0, blockage)
        rec, _ = hy.size_culvert(site, pipes, {"circular": inlet}, criteria)
        if rec:
            c.size, c.hw_m = rec.label(), rec.result.hw
        else:
            c.size = "none fits: raise fill or use a drift"
            c.notes.append(f"no pipe fits under {p['fill_height_m']} m fill")
