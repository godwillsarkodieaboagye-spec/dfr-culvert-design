"""Read road alignments and point lists from CSV files.

Coordinates can be latitude/longitude (WGS84) or easting/northing in a projected grid:
    EPSG:32630  UTM zone 30N (WGS84)         – most GPS / survey exports in Ghana
    EPSG:32631  UTM zone 31N                 – far east of Ghana
    EPSG:25000  Ghana Metre Grid (Leigon)
    EPSG:2136   Ghana National Grid (feet, Accra datum)
Column names are matched case-insensitively (see the ALIASES below).
"""
from __future__ import annotations

import pandas as pd
from pyproj import Transformer
from shapely.geometry import LineString, MultiLineString

GRIDS = {
    "EPSG:32630": "UTM zone 30N (WGS84)",
    "EPSG:32631": "UTM zone 31N (WGS84)",
    "EPSG:25000": "Ghana Metre Grid (Leigon)",
    "EPSG:2136": "Ghana National Grid (feet)",
}
ALIASES = {
    "lat": ["lat", "latitude", "lat_dd", "y_lat", "gps_lat"],
    "lon": ["lon", "long", "lng", "longitude", "lon_dd", "x_lon", "gps_lon"],
    "easting": ["easting", "east", "e", "x", "utm_e", "utm_easting"],
    "northing": ["northing", "north", "n", "y", "utm_n", "utm_northing"],
    "line": ["road", "road_id", "road_name", "line", "line_id", "segment", "section", "track"],
    "order": ["order", "seq", "sequence", "point", "point_no", "vertex", "chainage", "ch", "km"],
    "id": ["id", "crossing", "crossing_id", "culvert", "culvert_id", "name", "label", "ref"],
}


def _find(cols: dict[str, str], key: str) -> str | None:
    for a in ALIASES[key]:
        if a in cols:
            return cols[a]
    return None


def read_points(path_or_buffer, grid: str | None = None) -> tuple[pd.DataFrame, str]:
    """Read a CSV of points → DataFrame with ``lat``, ``lon`` (WGS84) plus the original columns.

    Returns (frame, description of the coordinate columns used).
    """
    df = pd.read_csv(path_or_buffer)
    cols = {c.strip().lower(): c for c in df.columns}
    lat_c, lon_c = _find(cols, "lat"), _find(cols, "lon")
    e_c, n_c = _find(cols, "easting"), _find(cols, "northing")
    if lat_c and lon_c:
        lat = pd.to_numeric(df[lat_c], errors="coerce")
        lon = pd.to_numeric(df[lon_c], errors="coerce")
        how = f"latitude/longitude from columns '{lat_c}', '{lon_c}'"
    elif e_c and n_c:
        grid = grid or "EPSG:32630"
        t = Transformer.from_crs(grid, "EPSG:4326", always_xy=True)
        e = pd.to_numeric(df[e_c], errors="coerce")
        n = pd.to_numeric(df[n_c], errors="coerce")
        lon, lat = t.transform(e.values, n.values)
        lat, lon = pd.Series(lat, index=df.index), pd.Series(lon, index=df.index)
        how = f"easting/northing from columns '{e_c}', '{n_c}' in {GRIDS.get(grid, grid)}"
    else:
        raise ValueError("CSV needs latitude/longitude columns (e.g. 'lat','lon') or "
                         "easting/northing columns (e.g. 'easting','northing'). Found: "
                         + ", ".join(df.columns))
    out = df.copy()
    out["lat"], out["lon"] = lat, lon
    bad = out["lat"].isna() | out["lon"].isna()
    if bad.all():
        raise ValueError("no valid coordinates in the CSV")
    out = out[~bad]
    if not out["lat"].between(4.0, 11.5).all() or not out["lon"].between(-3.6, 1.5).all():
        raise ValueError("some points fall outside Ghana: check the coordinate columns"
                         + (" and the grid (UTM 30N / Ghana grid)" if not (lat_c and lon_c) else "")
                         + " or whether latitude and longitude are swapped")
    return out, how


def has_projected_columns(path_or_buffer) -> bool:
    df = pd.read_csv(path_or_buffer, nrows=2)
    cols = {c.strip().lower(): c for c in df.columns}
    return not (_find(cols, "lat") and _find(cols, "lon")) and bool(_find(cols, "easting") and _find(cols, "northing"))


def read_road_csv(path_or_buffer, grid: str | None = None):
    """Road alignment from GPS points in order. Optional 'road'/'segment' column splits
    the points into separate lines; optional 'order'/'chainage' column sets the order."""
    df, how = read_points(path_or_buffer, grid)
    cols = {c.strip().lower(): c for c in df.columns}
    line_c, order_c = _find(cols, "line"), _find(cols, "order")
    groups = df.groupby(line_c, sort=False) if line_c else [(None, df)]
    lines = []
    for _, g in groups:
        if order_c:
            g = g.assign(_o=pd.to_numeric(g[order_c], errors="coerce")).sort_values("_o", kind="stable")
        pts = list(zip(g["lon"], g["lat"]))
        pts = [p for i, p in enumerate(pts) if i == 0 or p != pts[i - 1]]
        if len(pts) >= 2:
            lines.append(LineString(pts))
    if not lines:
        raise ValueError("the CSV needs at least 2 points per road line")
    geom = lines[0] if len(lines) == 1 else MultiLineString(lines)
    return geom, f"{len(df)} points, {len(lines)} line(s); {how}"


EXISTING_ALIASES = {
    "existing": ["existing", "existing_type", "type", "culvert_type"],
    "existing_span_m": ["existing_span_m", "span_m", "span", "diameter_m", "diameter", "dia", "width_m",
                        "diameter_or_span", "span_or_diameter", "size", "size_m", "size_mm", "width"],
    "existing_rise_m": ["existing_rise_m", "rise_m", "rise", "height_m", "height"],
    "existing_barrels": ["existing_barrels", "barrels", "cells", "lines", "no_of_barrels"],
}


def read_crossings_csv(path_or_buffer, grid: str | None = None) -> tuple[list[dict], str]:
    """Known crossing / culvert locations: id + coordinates, optional existing culvert columns
    (type pipe/box, span or diameter in m (or mm if > 20), rise, barrels)."""
    df, how = read_points(path_or_buffer, grid)
    cols = {c.strip().lower(): c for c in df.columns}
    id_c = _find(cols, "id")
    out = []
    for k, r in enumerate(df.itertuples(index=False), 1):
        row = r._asdict()
        name = str(row[id_c]).strip() if id_c and pd.notna(row[id_c]) else f"K{k:02d}"
        item = {"id": name, "lat": float(row["lat"]), "lon": float(row["lon"])}
        for c in ("condition", "remarks", "remark", "notes", "comment", "comments"):
            if c in cols and pd.notna(row[cols[c]]) and str(row[cols[c]]).strip():
                item["remarks"] = str(row[cols[c]]).strip()
                break
        ex = {}
        for key, names in EXISTING_ALIASES.items():
            c = next((cols[a] for a in names if a in cols), None)
            if c is not None and pd.notna(row[c]) and str(row[c]).strip() != "":
                ex[key] = row[c]
        if ex.get("existing"):
            t = str(ex["existing"]).strip().lower()
            ex["existing"] = "box" if "box" in t else ("pipe" if t in ("pipe", "circular", "ring", "round") or "pipe" in t else "none")
            for key in ("existing_span_m", "existing_rise_m"):
                if key in ex:
                    v = float(ex[key])
                    ex[key] = v / 1000.0 if v > 20 else v  # given in mm
            if "existing_barrels" in ex:
                ex["existing_barrels"] = int(float(ex["existing_barrels"]))
            item["existing"] = ex
        out.append(item)
    names = [o["id"] for o in out]
    if len(set(names)) != len(names):
        raise ValueError("crossing ids in the CSV must be unique")
    return out, f"{len(out)} locations; {how}"
