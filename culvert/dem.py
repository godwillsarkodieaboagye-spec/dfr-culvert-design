"""Elevation data for catchment delineation.

Source order:
1. A user-supplied GeoTIFF (drone / LiDAR survey or contour-derived DEM).
2. FABDEM (bare-earth Copernicus, trees and buildings removed). FABDEM is
   distributed as large zip archives, so download the Ghana tiles once and unzip
   the 1° GeoTIFFs (e.g. ``N06W002_FABDEM_V1-2.tif``) into ``data/dem/fabdem/``
   (or set ``FABDEM_DIR``). Licence: CC BY-NC-SA 4.0 (non-commercial).
3. Copernicus GLO-30 (surface model) read on demand from the public AWS bucket.

The clipped, reprojected corridor DEM is cached in ``data/dem/cache/`` so a road
can be re-run without internet.
"""
from __future__ import annotations

import hashlib
import math
import os
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import rasterio
from rasterio.merge import merge
from rasterio.warp import Resampling, calculate_default_transform, reproject

from .config import data_dir

COPERNICUS_URL = ("https://copernicus-dem-30m.s3.amazonaws.com/"
                  "Copernicus_DSM_COG_10_{ns}{lat:02d}_00_{ew}{lon:03d}_00_DEM/"
                  "Copernicus_DSM_COG_10_{ns}{lat:02d}_00_{ew}{lon:03d}_00_DEM.tif")


@dataclass
class DemResult:
    path: Path          # projected GeoTIFF (UTM) ready for delineation
    source: str
    crs: str
    notes: list[str]


def utm_epsg(lon: float, lat: float) -> int:
    zone = int(math.floor((lon + 180) / 6) + 1)
    return (32600 if lat >= 0 else 32700) + zone


def fabdem_dir() -> Path:
    return Path(os.environ.get("FABDEM_DIR", data_dir() / "dem" / "fabdem"))


def cache_dir() -> Path:
    p = Path(os.environ.get("DEM_CACHE_DIR", data_dir() / "dem" / "cache"))
    p.mkdir(parents=True, exist_ok=True)
    return p


def _tiles(bounds):
    w, s, e, n = bounds
    for lat in range(math.floor(s), math.floor(n) + 1):
        for lon in range(math.floor(w), math.floor(e) + 1):
            yield lat, lon


def _tile_name(lat: int, lon: int) -> str:
    return f"{'N' if lat >= 0 else 'S'}{abs(lat):02d}{'E' if lon >= 0 else 'W'}{abs(lon):03d}"


def _fabdem_paths(bounds) -> list[Path] | None:
    folder = fabdem_dir()
    if not folder.is_dir():
        return None
    paths = []
    for lat, lon in _tiles(bounds):
        found = sorted(folder.glob(f"{_tile_name(lat, lon)}_FABDEM*.tif"))
        if not found:
            return None
        paths.append(found[0])
    return paths


def _copernicus_urls(bounds) -> list[str]:
    urls = []
    for lat, lon in _tiles(bounds):
        urls.append("/vsicurl/" + COPERNICUS_URL.format(
            ns="N" if lat >= 0 else "S", lat=abs(lat), ew="E" if lon >= 0 else "W", lon=abs(lon)))
    return urls


def get_dem(bounds_wgs84: tuple[float, float, float, float], buffer_m: float = 3000.0,
            user_dem: str | Path | None = None, prefer: str = "auto") -> DemResult:
    """Return a UTM DEM covering ``bounds`` (w, s, e, n in degrees) plus a buffer.

    prefer: 'auto' (FABDEM if available, else Copernicus), 'fabdem', or 'copernicus'.
    """
    w, s, e, n = bounds_wgs84
    pad = buffer_m / 111_000.0
    b = (w - pad, s - pad, e + pad, n + pad)
    notes: list[str] = []

    if user_dem:
        sources, label = [str(user_dem)], f"User DEM ({Path(user_dem).name})"
    else:
        fab = _fabdem_paths(b) if prefer in ("auto", "fabdem") else None
        if fab:
            sources, label = [str(p) for p in fab], "FABDEM V1-2 (bare earth, 30 m)"
        else:
            if prefer == "fabdem":
                raise FileNotFoundError(f"FABDEM tiles for {b} not found in {fabdem_dir()}")
            sources, label = _copernicus_urls(b), "Copernicus GLO-30 (surface model, 30 m)"
            notes.append("FABDEM tiles not found locally: using Copernicus GLO-30, which includes "
                         "tree canopy and may misplace flow paths in forest areas.")

    epsg = utm_epsg((w + e) / 2, (s + n) / 2)
    key = hashlib.sha1(f"{label}|{[round(x, 5) for x in b]}|{epsg}".encode()).hexdigest()[:16]
    out = cache_dir() / f"dem_{key}.tif"
    if out.exists():
        return DemResult(out, label + " [cached]", f"EPSG:{epsg}", notes)

    datasets = [rasterio.open(p) for p in sources]
    try:
        if datasets[0].crs and datasets[0].crs.to_epsg() == 4326:
            arr, transform = merge(datasets, bounds=b)
        else:  # user DEM in a projected CRS: take it whole
            arr, transform = merge(datasets)
        src_crs = datasets[0].crs
        nodata = datasets[0].nodata
    finally:
        for d in datasets:
            d.close()

    src = arr[0].astype("float32")
    if nodata is not None:
        src[src == nodata] = np.nan
    h, wdt = src.shape
    dst_t, dw, dh = calculate_default_transform(src_crs, f"EPSG:{epsg}", wdt, h,
                                                *rasterio.transform.array_bounds(h, wdt, transform),
                                                resolution=30.0 if not user_dem else None)
    dst = np.full((dh, dw), np.nan, dtype="float32")
    reproject(src, dst, src_transform=transform, src_crs=src_crs, dst_transform=dst_t,
              dst_crs=f"EPSG:{epsg}", resampling=Resampling.bilinear,
              src_nodata=np.nan, dst_nodata=np.nan)
    profile = dict(driver="GTiff", height=dh, width=dw, count=1, dtype="float32",
                   crs=f"EPSG:{epsg}", transform=dst_t, nodata=-9999.0, compress="deflate")
    with rasterio.open(out, "w", **profile) as f:
        f.write(np.where(np.isnan(dst), -9999.0, dst), 1)
    return DemResult(out, label, f"EPSG:{epsg}", notes)
