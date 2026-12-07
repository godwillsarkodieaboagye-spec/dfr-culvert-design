"""Automatic land cover and soil for each catchment.

Land cover: ESA WorldCover 10 m (2021, v200), free, read on demand from the public AWS
bucket. Classes are mapped to the runoff-coefficient land covers through
``data/worldcover_mapping.csv``.

Soil: ISRIC SoilGrids 250 m clay and sand content (5–15 cm). The mean texture of the
catchment gives a soil group (permeable / moderate / impermeable) using thresholds in
``design_criteria.yaml``. If SoilGrids cannot be reached the user's default soil is used.

Both rasters are cached next to the DEM cache so a road can be re-run offline.
"""
from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass, field

import numpy as np
import pandas as pd
import rasterio
from rasterio import features
from rasterio.merge import merge
from rasterio.transform import from_bounds as transform_from_bounds
from rasterio.vrt import WarpedVRT
from rasterio.warp import Resampling

from .dem import cache_dir
from .runoff import LandUsePart

WORLDCOVER_URL = ("https://esa-worldcover.s3.eu-central-1.amazonaws.com/v200/2021/map/"
                  "ESA_WorldCover_10m_2021_v200_{tile}_Map.tif")
SOILGRIDS_URL = "https://files.isric.org/soilgrids/latest/data/{prop}/{prop}_5-15cm_mean.vrt"


def _wc_tile(lat: int, lon: int) -> str:
    return f"{'N' if lat >= 0 else 'S'}{abs(lat):02d}{'E' if lon >= 0 else 'W'}{abs(lon):03d}"


def _key(*parts) -> str:
    return hashlib.sha1("|".join(str(p) for p in parts).encode()).hexdigest()[:16]


@dataclass
class Raster:
    """An in-memory raster in EPSG:4326."""
    array: np.ndarray
    transform: rasterio.Affine
    nodata: float | None = None

    def window_values(self, poly) -> np.ndarray:
        """Values of cells whose centres fall inside ``poly`` (WGS84)."""
        mask = features.geometry_mask([poly], out_shape=self.array.shape, transform=self.transform,
                                      invert=True, all_touched=False)
        if not mask.any():  # polygon smaller than a cell: take the cell under its centroid
            c = poly.centroid
            col, row = ~self.transform * (c.x, c.y)
            r, k = int(row), int(col)
            if 0 <= r < self.array.shape[0] and 0 <= k < self.array.shape[1]:
                mask[r, k] = True
        vals = self.array[mask]
        if self.nodata is not None:
            vals = vals[vals != self.nodata]
        return vals


def load_worldcover(bounds, cache: bool = True) -> Raster:
    w, s, e, n = bounds
    out = cache_dir() / f"wc_{_key('wc', [round(x, 4) for x in bounds])}.tif"
    if cache and out.exists():
        with rasterio.open(out) as f:
            return Raster(f.read(1), f.transform, f.nodata)
    srcs = []
    for lat in range(3 * math.floor(s / 3), math.floor(n) + 1, 3):
        for lon in range(3 * math.floor(w / 3), math.floor(e) + 1, 3):
            srcs.append(rasterio.open("/vsicurl/" + WORLDCOVER_URL.format(tile=_wc_tile(lat, lon))))
    try:
        arr, tr = merge(srcs, bounds=bounds, nodata=0)
    finally:
        for f in srcs:
            f.close()
    if cache:
        with rasterio.open(out, "w", driver="GTiff", height=arr.shape[1], width=arr.shape[2], count=1,
                           dtype=arr.dtype, crs="EPSG:4326", transform=tr, nodata=0, compress="deflate") as f:
            f.write(arr[0], 1)
    return Raster(arr[0], tr, 0)


def load_soil(bounds, cache: bool = True, res_deg: float = 0.0025) -> tuple[Raster, Raster]:
    """Clay and sand (% by weight) from SoilGrids, resampled to ``res_deg`` in EPSG:4326."""
    w, s, e, n = bounds
    width, height = max(1, math.ceil((e - w) / res_deg)), max(1, math.ceil((n - s) / res_deg))
    tr = transform_from_bounds(w, s, e, n, width, height)
    out = {}
    for prop in ("clay", "sand"):
        path = cache_dir() / f"sg_{prop}_{_key(prop, [round(x, 4) for x in bounds], res_deg)}.tif"
        if cache and path.exists():
            with rasterio.open(path) as f:
                out[prop] = Raster(f.read(1).astype("float32"), f.transform, -1.0)
            continue
        with rasterio.open("/vsicurl/" + SOILGRIDS_URL.format(prop=prop)) as src:
            with WarpedVRT(src, crs="EPSG:4326", transform=tr, width=width, height=height,
                           resampling=Resampling.bilinear) as vrt:
                a = vrt.read(1).astype("float32")
                nod = src.nodata
        a = np.where((a == nod) | (a < 0) if nod is not None else a < 0, -1.0, a / 10.0)  # g/kg → %
        if cache:
            with rasterio.open(path, "w", driver="GTiff", height=height, width=width, count=1,
                               dtype="float32", crs="EPSG:4326", transform=tr, nodata=-1.0) as f:
                f.write(a, 1)
        out[prop] = Raster(a, tr, -1.0)
    return out["clay"], out["sand"]


def soil_group(clay_pct: float, sand_pct: float, thresholds: dict) -> str:
    if clay_pct >= thresholds["impermeable_min_clay_percent"]:
        return "impermeable"
    if sand_pct >= thresholds["permeable_min_sand_percent"] and clay_pct <= thresholds["permeable_max_clay_percent"]:
        return "permeable"
    return "moderate"


@dataclass
class CatchmentLandUse:
    parts: list[LandUsePart]
    class_fractions: dict[str, float]
    clay_pct: float | None
    sand_pct: float | None
    soil: str
    source: str
    notes: list[str] = field(default_factory=list)

    def table(self) -> pd.DataFrame:
        return pd.DataFrame([{"land_cover": p.land_cover, "soil": p.soil, "fraction": round(p.fraction, 3)}
                             for p in self.parts])


class LandUseSampler:
    """Loads land cover (and soil if reachable) once for a road corridor, then samples catchments."""

    def __init__(self, bounds, mapping: pd.DataFrame, thresholds: dict, default_soil: str = "moderate",
                 use_soilgrids: bool = True, landcover: Raster | None = None,
                 soil: tuple[Raster, Raster] | None = None):
        self.mapping = dict(zip(mapping.code.astype(int), mapping.land_cover))
        self.thresholds = thresholds
        self.default_soil = default_soil
        self.notes: list[str] = []
        self.lc = landcover if landcover is not None else load_worldcover(bounds)
        self.soil = soil
        if self.soil is None and use_soilgrids:
            try:
                self.soil = load_soil(bounds)
            except Exception as exc:  # noqa: BLE001
                self.notes.append(f"SoilGrids not available ({type(exc).__name__}): using default soil "
                                  f"'{default_soil}' for every catchment.")

    def sample(self, poly_wgs84, min_fraction: float = 0.02) -> CatchmentLandUse:
        vals = self.lc.window_values(poly_wgs84)
        notes = []
        if vals.size == 0:
            raise ValueError("catchment lies outside the land-cover data")
        codes, counts = np.unique(vals, return_counts=True)
        frac: dict[str, float] = {}
        for c, k in zip(codes, counts):
            name = self.mapping.get(int(c))
            if name is None:
                notes.append(f"WorldCover class {int(c)} not mapped; ignored")
                continue
            frac[name] = frac.get(name, 0.0) + float(k) / float(counts.sum())
        total = sum(frac.values())
        frac = {k: v / total for k, v in frac.items()}
        kept = {k: v for k, v in frac.items() if v >= min_fraction} or frac
        s = sum(kept.values())
        kept = {k: v / s for k, v in sorted(kept.items(), key=lambda kv: -kv[1])}

        clay = sand = None
        soil = self.default_soil
        src = "ESA WorldCover 2021 (10 m)"
        if self.soil is not None:
            cv, sv = self.soil[0].window_values(poly_wgs84), self.soil[1].window_values(poly_wgs84)
            if cv.size and sv.size:
                clay, sand = float(np.mean(cv)), float(np.mean(sv))
                soil = soil_group(clay, sand, self.thresholds)
                src += f"; SoilGrids 250 m (clay {clay:.0f} %, sand {sand:.0f} % → {soil})"
        else:
            src += f"; soil '{soil}' (default)"
        parts = [LandUsePart(k, soil, v) for k, v in kept.items()]
        return CatchmentLandUse(parts, frac, clay, sand, soil, src, notes)
