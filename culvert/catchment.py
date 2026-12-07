"""Catchment delineation along a feeder-road alignment.

Workflow:
    DEM (UTM) → stream burning (known streams lowered) → fill pits/depressions,
    resolve flats → D8 flow direction and accumulation → stream network
    (cells draining ≥ threshold) → road ∩ streams = culvert crossings →
    catchment, longest flow path and 85-10 slope for each crossing.
"""
from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

if not hasattr(np, "in1d"):  # pysheds 0.5 still calls np.in1d, removed in numpy 2.4
    def _in1d(ar1, ar2, assume_unique=False, invert=False, **kw):
        return np.isin(np.ravel(ar1), ar2, assume_unique=assume_unique, invert=invert, **kw)
    np.in1d = _in1d

import rasterio
from pyproj import Transformer
from rasterio import features
from shapely.geometry import LineString, MultiLineString, Point, mapping, shape
from shapely.ops import transform as shp_transform
from shapely.ops import unary_union

DIRMAP = (64, 128, 1, 2, 4, 8, 16, 32)  # N, NE, E, SE, S, SW, W, NW
OFFSETS = {64: (-1, 0), 128: (-1, 1), 1: (0, 1), 2: (1, 1),
           4: (1, 0), 8: (1, -1), 16: (0, -1), 32: (-1, -1)}


@dataclass
class Crossing:
    crossing_id: str
    chainage_m: float
    x: float           # UTM of snapped outlet cell centre
    y: float
    row: int
    col: int
    upstream_cells: int
    lon: float = 0.0
    lat: float = 0.0
    notes: list[str] = field(default_factory=list)


@dataclass
class CatchmentResult:
    outlet_lon: float
    outlet_lat: float
    area_km2: float
    flow_length_m: float
    slope_85_10: float
    mean_slope: float
    z_outlet: float
    z_max: float
    polygon_wgs84: object
    flow_path_wgs84: object
    dem_source: str
    flags: list[str] = field(default_factory=list)

    def geojson(self) -> dict:
        return {"type": "Feature", "geometry": mapping(self.polygon_wgs84),
                "properties": {"area_km2": round(self.area_km2, 4),
                               "flow_length_m": round(self.flow_length_m, 1),
                               "slope_85_10": round(self.slope_85_10, 5)}}


class Delineator:
    def __init__(self, dem_path: str | Path, streams_utm=None, burn_depth_m: float = 5.0,
                 stream_threshold_ha: float = 5.0, dem_source: str = ""):
        with rasterio.open(dem_path) as src:
            raw = src.read(1).astype("float64")
            nodata = src.nodata
            self.transform = src.transform
            self.crs = src.crs
        invalid = ~np.isfinite(raw) | ((raw == nodata) if nodata is not None else False)
        self.valid = ~invalid
        if invalid.all():
            raise ValueError("DEM contains no valid cells")
        raw[invalid] = np.nanmax(np.where(invalid, np.nan, raw)) + 100.0  # walls at no-data
        self.raw = raw
        self.res = abs(self.transform.a)
        self.cell_area = abs(self.transform.a * self.transform.e)
        self.dem_source = dem_source
        self.threshold_cells = max(1, int(round(stream_threshold_ha * 1e4 / self.cell_area)))
        self.notes: list[str] = []

        dem = raw.copy()
        if streams_utm is not None and not streams_utm.is_empty:
            burn = features.rasterize([(streams_utm, 1)], out_shape=dem.shape,
                                      transform=self.transform, fill=0, all_touched=True)
            dem[burn == 1] -= burn_depth_m
            self.notes.append(f"Streams burned into DEM ({int(burn.sum())} cells, {burn_depth_m} m).")

        # pysheds compiles its routines when first imported (seconds, or minutes on a slow
        # PC with antivirus scanning), so it is imported only when a catchment is traced.
        from pysheds.grid import Grid
        from pysheds.sview import Raster, ViewFinder

        vf = ViewFinder(affine=self.transform, shape=dem.shape, nodata=np.nan, crs=self.crs.to_wkt())
        r = Raster(dem, viewfinder=vf)
        self.grid = Grid.from_raster(r)
        filled = self.grid.fill_depressions(self.grid.fill_pits(r))
        self.fill_depth = np.asarray(filled) - dem  # > 0 where depressions were filled
        inflated = self.grid.resolve_flats(filled)
        self.fdir = self.grid.flowdir(inflated, dirmap=DIRMAP)
        self.acc = np.asarray(self.grid.accumulation(self.fdir, dirmap=DIRMAP))
        self.fdir_arr = np.asarray(self.fdir).astype(np.int64)
        self.to_wgs = Transformer.from_crs(self.crs, "EPSG:4326", always_xy=True)
        self.from_wgs = Transformer.from_crs("EPSG:4326", self.crs, always_xy=True)

    # ------------------------------------------------------------------ helpers
    def rc(self, x: float, y: float) -> tuple[int, int]:
        col, row = ~self.transform * (x, y)
        return int(math.floor(row)), int(math.floor(col))

    def xy(self, row: int, col: int) -> tuple[float, float]:
        return self.transform * (col + 0.5, row + 0.5)

    def inside(self, row: int, col: int) -> bool:
        return 0 <= row < self.raw.shape[0] and 0 <= col < self.raw.shape[1]

    def to_utm(self, geom):
        return shp_transform(self.from_wgs.transform, geom)

    def to_wgs84(self, geom):
        return shp_transform(self.to_wgs.transform, geom)

    def streams_mask(self) -> np.ndarray:
        return (self.acc >= self.threshold_cells) & self.valid

    def snap(self, x: float, y: float, radius_m: float = 90.0) -> tuple[int, int]:
        """Move an outlet to the nearest stream cell within ``radius_m`` (ties: larger flow).

        Picking the nearest rather than the largest-flow cell stops the outlet jumping
        downstream of the road. With no stream cell in range the point is kept.
        """
        r0, c0 = self.rc(x, y)
        k = max(1, int(radius_m // self.res))
        streams = self.streams_mask()
        best_key, best_rc = None, (r0, c0)
        for r in range(r0 - k, r0 + k + 1):
            for c in range(c0 - k, c0 + k + 1):
                d2 = (r - r0) ** 2 + (c - c0) ** 2
                if self.inside(r, c) and d2 <= k * k and streams[r, c]:
                    key = (d2, -self.acc[r, c])
                    if best_key is None or key < best_key:
                        best_key, best_rc = key, (r, c)
        return best_rc

    # ------------------------------------------------------------------ crossings
    def find_crossings(self, road_utm, prefix: str = "C") -> list[Crossing]:
        """Every point where the road alignment crosses the derived stream network."""
        lines = list(road_utm.geoms) if isinstance(road_utm, MultiLineString) else [road_utm]
        streams = self.streams_mask()
        step = self.res / 3.0
        crossings: list[Crossing] = []
        seen: set[tuple[int, int]] = set()
        offset = 0.0

        def stream_cells(r, c):
            """The cell itself if it is a stream, else its 4-neighbours that are (a D8 stream
            running diagonally can slip between two road cells that only touch at a corner)."""
            if self.inside(r, c) and streams[r, c]:
                return [(r, c)]
            return [(r + dr, c + dc) for dr, dc in ((-1, 0), (1, 0), (0, -1), (0, 1))
                    if self.inside(r + dr, c + dc) and streams[r + dr, c + dc]]

        for line in lines:
            n = max(2, int(line.length / step) + 1)
            run: list[tuple[float, int, int]] = []

            def close_run():
                if not run:
                    return
                _, r, c = max(run, key=lambda t: self.acc[t[1], t[2]])
                length = (run[-1][0] - run[0][0])
                if (r, c) not in seen:
                    seen.add((r, c))
                    x, y = self.xy(r, c)
                    ch = offset + line.project(Point(x, y))
                    cr = Crossing("", ch, x, y, r, c, int(self.acc[r, c]))
                    if length > 150:
                        cr.notes.append(f"road follows the stream for {length:.0f} m: check location")
                    crossings.append(cr)
                run.clear()

            for i in range(n):
                d = line.length * i / (n - 1)
                p = line.interpolate(d)
                cells = stream_cells(*self.rc(p.x, p.y))
                if cells:
                    run.extend((offset + d, r, c) for r, c in cells)
                else:
                    close_run()
            close_run()
            offset += line.length
        crossings = self._merge_same_channel(crossings)
        crossings.sort(key=lambda c: c.chainage_m)
        for i, c in enumerate(crossings, 1):
            c.crossing_id = f"{prefix}{i:02d}"
            c.lon, c.lat = self.to_wgs.transform(c.x, c.y)
        return crossings

    def _merge_same_channel(self, crossings: list[Crossing], max_steps: int = 6) -> list[Crossing]:
        """Drop a crossing when its channel reaches another crossing within ``max_steps``
        D8 cells downstream: the road meets the same stream twice (zig-zag), and one
        culvert at the downstream point serves both."""
        cells = {(c.row, c.col): c for c in crossings}
        drop = set()
        for c in crossings:
            r, k = c.row, c.col
            for _ in range(max_steps):
                off = OFFSETS.get(int(self.fdir_arr[r, k]))
                if off is None:
                    break
                r, k = r + off[0], k + off[1]
                if not self.inside(r, k):
                    break
                if (r, k) in cells and (r, k) not in drop:
                    drop.add((c.row, c.col))
                    cells[(r, k)].notes.append(
                        f"merged with upstream crossing at chainage {c.chainage_m:.0f} m (same channel)")
                    break
        return [c for c in crossings if (c.row, c.col) not in drop]

    # ------------------------------------------------------------------ catchment
    def _catchment_mask(self, row: int, col: int) -> np.ndarray:
        catch = self.grid.catchment(x=col, y=row, fdir=self.fdir, dirmap=DIRMAP, xytype="index")
        return np.asarray(catch).astype(bool)

    def _upstream_distances(self, mask: np.ndarray, row: int, col: int) -> np.ndarray:
        """Flow distance (m) from every catchment cell to the outlet along D8 paths."""
        dist = np.full(mask.shape, np.nan)
        dist[row, col] = 0.0
        q = deque([(row, col)])
        diag = self.res * math.sqrt(2)
        while q:
            r, c = q.popleft()
            for code, (dr, dc) in OFFSETS.items():
                rr, cc = r - dr, c - dc  # neighbour that would flow into (r, c) with this code
                if self.inside(rr, cc) and mask[rr, cc] and np.isnan(dist[rr, cc]) \
                        and self.fdir_arr[rr, cc] == code:
                    dist[rr, cc] = dist[r, c] + (diag if dr and dc else self.res)
                    q.append((rr, cc))
        return dist

    def _trace(self, row: int, col: int, stop: tuple[int, int]) -> list[tuple[int, int]]:
        path = [(row, col)]
        for _ in range(self.raw.size):
            if (row, col) == stop:
                break
            off = OFFSETS.get(int(self.fdir_arr[row, col]))
            if off is None:
                break
            row, col = row + off[0], col + off[1]
            if not self.inside(row, col):
                break
            path.append((row, col))
        return path

    def delineate(self, x: float, y: float, snap_radius_m: float = 90.0,
                  small_flag_ha: float = 5.0, rational_limit_km2: float = 2.5,
                  outlet_rc: tuple[int, int] | None = None) -> CatchmentResult:
        row, col = outlet_rc if outlet_rc else self.snap(x, y, snap_radius_m)
        mask = self._catchment_mask(row, col) & self.valid
        mask[row, col] = True
        flags: list[str] = []  # DEM-wide notes (stream burning) go in the road notes, not here
        cells = int(mask.sum())
        area_km2 = cells * self.cell_area / 1e6

        # pysheds leaves the outermost ring out of catchments, so "touching the edge" means
        # reaching within 2 cells of the DEM border or of no-data cells.
        inv = np.pad(~self.valid, 2, constant_values=True)
        h, w = mask.shape
        near_invalid = np.zeros_like(mask)
        for dr in range(-2, 3):
            for dc in range(-2, 3):
                near_invalid |= inv[2 + dr:2 + dr + h, 2 + dc:2 + dc + w]
        edge = bool((mask & near_invalid).any())
        if edge:
            flags.append("EDGE: catchment reaches the DEM boundary; area is truncated, enlarge the buffer.")
        if area_km2 * 100 < small_flag_ha:
            flags.append(f"Small catchment ({area_km2 * 100:.1f} ha, {cells} cells): 30 m DEM unreliable, "
                         "confirm area on site.")
        if area_km2 > rational_limit_km2:
            flags.append(f"Area {area_km2:.2f} km² exceeds rational limit {rational_limit_km2} km²: TRRL method.")

        filled_frac = float((self.fill_depth[mask] > 0.5).mean())
        if filled_frac > 0.15 and cells > 50:
            flags.append(f"UNCERTAIN: {filled_frac:.0%} of the catchment lies in filled depressions "
                         "(flat or built-up terrain); flow routing is unreliable. Use FABDEM, "
                         "stream burning or a field survey.")

        dist = self._upstream_distances(mask, row, col)
        far = np.nanargmax(dist)
        fr, fc = np.unravel_index(far, dist.shape)
        path = self._trace(int(fr), int(fc), (row, col))
        length = float(dist[fr, fc])

        # 85-10 slope along the longest flow path (raw, unburned DEM elevations)
        pd_ = np.array([dist[r, c] for r, c in path])
        pz = np.array([self.raw[r, c] for r, c in path])
        if length > 0 and len(path) > 2:
            order = np.argsort(pd_)
            z10 = np.interp(0.10 * length, pd_[order], pz[order])
            z85 = np.interp(0.85 * length, pd_[order], pz[order])
            s8510 = (z85 - z10) / (0.75 * length)
        else:
            s8510 = 0.0
        if s8510 < 0.001:
            flags.append(f"85-10 slope {s8510:.4f} below 0.001 m/m: set to 0.001 (flat terrain).")
            s8510 = 0.001

        gy, gx = np.gradient(self.raw, self.res)
        mean_slope = float(np.sqrt(gx**2 + gy**2)[mask].mean())

        affine = self.transform
        polys = [shape(g) for g, v in features.shapes(mask.astype("uint8"), mask=mask, transform=affine) if v == 1]
        poly_utm = unary_union(polys) if polys else Point(self.xy(row, col)).buffer(self.res / 2)
        line_utm = LineString([self.xy(r, c) for r, c in path]) if len(path) > 1 else Point(self.xy(row, col))

        ox, oy = self.xy(row, col)
        lon, lat = self.to_wgs.transform(ox, oy)
        return CatchmentResult(
            outlet_lon=lon, outlet_lat=lat, area_km2=area_km2, flow_length_m=length,
            slope_85_10=float(s8510), mean_slope=mean_slope,
            z_outlet=float(self.raw[row, col]), z_max=float(self.raw[mask].max()),
            polygon_wgs84=self.to_wgs84(poly_utm), flow_path_wgs84=self.to_wgs84(line_utm),
            dem_source=self.dem_source, flags=flags,
        )


# ---------------------------------------------------------------------- road pipeline
@dataclass
class RoadDelineation:
    crossings: list[Crossing]
    catchments: dict[str, CatchmentResult]
    dem_source: str
    buffer_m: float
    notes: list[str]
    delineator: Delineator | None
    dem_path: str = ""
    dem_crs: str = ""
    streams_wgs84: object = None
    stream_threshold_ha: float = 5.0
    burn_depth_m: float = 5.0
    small_flag_ha: float = 5.0
    rational_limit_km2: float = 2.5


def delineate_road(road_wgs84, *, user_dem=None, prefer: str = "auto", use_osm_streams: bool = True,
                   streams_wgs84=None, stream_threshold_ha: float = 5.0, burn_depth_m: float = 5.0,
                   small_flag_ha: float = 5.0, rational_limit_km2: float = 2.5,
                   buffer_m: float = 3000.0, max_buffer_m: float = 30000.0,
                   progress=None) -> RoadDelineation:
    """Find every crossing on a road and delineate its catchment.

    If a catchment is cut by the DEM boundary, the DEM is re-fetched with a larger
    buffer (×2.5) until it fits or ``max_buffer_m`` is reached.
    """
    from .dem import get_dem

    def say(msg):
        if progress:
            progress(msg)

    truncated_history: list[tuple[float, float, float]] = []  # (x, y, area lower bound) in WGS84

    while True:
        say(f"Loading elevation data ({buffer_m / 1000:.1f} km buffer)…")
        dem = get_dem(road_wgs84.bounds, buffer_m=buffer_m, user_dem=user_dem, prefer=prefer)
        notes = list(dem.notes)
        streams = streams_wgs84
        pad = buffer_m / 111_000.0
        w, s, e, n = road_wgs84.bounds
        if streams is None and use_osm_streams:
            say("Fetching OpenStreetMap streams…")
            streams, note = fetch_osm_waterways((w - pad, s - pad, e + pad, n + pad))
            notes.append(note)
        say("Computing flow directions…")
        dl = Delineator(dem.path, streams_utm=None if streams is None else
                        shp_transform(Transformer.from_crs("EPSG:4326", dem.crs, always_xy=True).transform,
                                      streams),
                        burn_depth_m=burn_depth_m, stream_threshold_ha=stream_threshold_ha,
                        dem_source=dem.source)
        notes.extend(dl.notes)
        crossings = dl.find_crossings(dl.to_utm(road_wgs84))
        results = {}
        for i, c in enumerate(crossings, 1):
            say(f"Delineating {c.crossing_id} ({i}/{len(crossings)})…")
            results[c.crossing_id] = dl.delineate(c.x, c.y, small_flag_ha=small_flag_ha,
                                                  rational_limit_km2=rational_limit_km2,
                                                  outlet_rc=(c.row, c.col))
        truncated = [k for k, r in results.items() if any(f.startswith("EDGE") for f in r.flags)]
        if not truncated or buffer_m >= max_buffer_m:
            # A truncated area is a lower bound; a smaller final area at the same place means
            # routing flipped with DEM extent (flat / built-up terrain).
            for c in crossings:
                r = results[c.crossing_id]
                # same outlet cell (±1.5 cells): a wider radius matches neighbouring channels
                tol = 1.5 * dl.res
                prior = [a for (lon, lat, a) in truncated_history
                         if abs(lon - c.lon) * 110_000 < tol and abs(lat - c.lat) * 110_000 < tol]
                if prior and r.area_km2 < 0.9 * max(prior):
                    r.flags.append(
                        f"UNSTABLE: area {r.area_km2:.2f} km² is smaller than an earlier truncated "
                        f"estimate of at least {max(prior):.2f} km²; flow routing changes with DEM "
                        "extent. Do not design from this area without FABDEM, stream burning or a survey.")
            if truncated:
                notes.append(f"{', '.join(truncated)} still truncated at {buffer_m / 1000:.0f} km buffer: "
                             "river-size catchment, treat as a bridge / specialist hydrology site.")
            for r in results.values():
                if r.area_km2 > 200:
                    r.flags.append("Area > 200 km²: beyond the TRRL method's range; bridge-size crossing.")
            return RoadDelineation(crossings, results, dem.source, buffer_m, notes, dl, str(dem.path),
                                   dem.crs, streams, stream_threshold_ha, burn_depth_m, small_flag_ha,
                                   rational_limit_km2)
        for c in crossings:
            if c.crossing_id in truncated:
                truncated_history.append((c.lon, c.lat, results[c.crossing_id].area_km2))
        buffer_m = min(buffer_m * 2.5, max_buffer_m)
        say(f"{', '.join(truncated)} truncated: enlarging DEM buffer to {buffer_m / 1000:.1f} km")


def delineator_for(rd: RoadDelineation) -> Delineator:
    """Rebuild the flow-routing grid of a road delineation (for adding or moving crossings)."""
    streams = None
    if rd.streams_wgs84 is not None:
        streams = shp_transform(Transformer.from_crs("EPSG:4326", rd.dem_crs, always_xy=True).transform,
                                rd.streams_wgs84)
    return Delineator(rd.dem_path, streams_utm=streams, burn_depth_m=rd.burn_depth_m,
                      stream_threshold_ha=rd.stream_threshold_ha, dem_source=rd.dem_source)


def add_or_move_crossing(rd: RoadDelineation, dl: Delineator, lon: float, lat: float, road_wgs84,
                         crossing_id: str | None = None, snap_radius_m: float = 90.0,
                         new_id: str | None = None, note: str = "added by clicking the map") -> Crossing:
    """Delineate a crossing at a clicked point (snapped to the nearest stream cell).

    With ``crossing_id`` of an existing crossing, that crossing is moved; otherwise a new
    crossing is added with the next free id.
    """
    x, y = dl.from_wgs.transform(lon, lat)
    row, col = dl.snap(x, y, snap_radius_m)
    if not dl.inside(row, col) or not dl.valid[row, col]:
        raise ValueError("point is outside the elevation data for this road; re-run the road delineation")
    ox, oy = dl.xy(row, col)
    olon, olat = dl.to_wgs.transform(ox, oy)
    road_utm = dl.to_utm(road_wgs84)
    lines = list(road_utm.geoms) if isinstance(road_utm, MultiLineString) else [road_utm]
    chain, off, best = 0.0, 0.0, None
    for ln in lines:
        dist = ln.distance(Point(ox, oy))
        if best is None or dist < best:
            best, chain = dist, off + ln.project(Point(ox, oy))
        off += ln.length
    res = dl.delineate(ox, oy, outlet_rc=(row, col), small_flag_ha=rd.small_flag_ha,
                       rational_limit_km2=rd.rational_limit_km2)
    if best is not None and best > 100:
        res.flags.append(f"Outlet is {best:.0f} m from the road alignment: check location.")
    if crossing_id is None:
        used = {c.crossing_id for c in rd.crossings}
        if new_id is not None:
            if new_id in used:
                raise ValueError(f"crossing id {new_id} already exists")
            crossing_id = new_id
        else:
            k = 1
            while f"A{k:02d}" in used:
                k += 1
            crossing_id = f"A{k:02d}"
        cr = Crossing(crossing_id, chain, ox, oy, row, col, int(dl.acc[row, col]), olon, olat, [note])
        rd.crossings.append(cr)
    else:
        cr = next(c for c in rd.crossings if c.crossing_id == crossing_id)
        cr.chainage_m, cr.x, cr.y, cr.row, cr.col = chain, ox, oy, row, col
        cr.upstream_cells, cr.lon, cr.lat = int(dl.acc[row, col]), olon, olat
        cr.notes = [n for n in cr.notes if "moved" not in n] + ["moved by the user"]
    rd.crossings.sort(key=lambda c: c.chainage_m)
    rd.catchments[crossing_id] = res
    return cr


def remove_crossing(rd: RoadDelineation, crossing_id: str) -> None:
    rd.crossings = [c for c in rd.crossings if c.crossing_id != crossing_id]
    rd.catchments.pop(crossing_id, None)


# ---------------------------------------------------------------------- road / streams input
def read_polygon(path: str | Path):
    """Read a catchment polygon drawn in QGIS/ArcGIS (GeoJSON, KML, zipped shapefile, GPKG)."""
    import geopandas as gpd

    gdf = gpd.read_file(str(path))
    if gdf.crs is None:
        gdf = gdf.set_crs(4326)
    polys = [g for g in gdf.to_crs(4326).geometry if g is not None and g.geom_type in ("Polygon", "MultiPolygon")]
    if not polys:
        raise ValueError("no polygon features found")
    return unary_union(polys)


def polygon_area_km2(poly_wgs84) -> float:
    c = poly_wgs84.centroid
    from .dem import utm_epsg
    t = Transformer.from_crs("EPSG:4326", f"EPSG:{utm_epsg(c.x, c.y)}", always_xy=True)
    return shp_transform(t.transform, poly_wgs84).area / 1e6


def read_road(path: str | Path):
    """Read a road alignment (GPX, KML, GeoJSON, zipped shapefile, GeoPackage) → WGS84 lines."""
    import geopandas as gpd

    p = str(path)
    if p.lower().endswith(".gpx"):
        gdf = None
        for layer in ("tracks", "routes"):
            try:
                g = gpd.read_file(p, layer=layer)
                if len(g):
                    gdf = g
                    break
            except Exception:  # noqa: BLE001
                continue
        if gdf is None:
            raise ValueError("GPX file has no tracks or routes")
    else:
        gdf = gpd.read_file(p)
    if gdf.crs is None:
        gdf = gdf.set_crs(4326)
    gdf = gdf.to_crs(4326)
    lines = []
    for geom in gdf.geometry:
        if geom is None:
            continue
        if geom.geom_type == "LineString":
            lines.append(geom)
        elif geom.geom_type == "MultiLineString":
            lines.extend(geom.geoms)
    if not lines:
        raise ValueError("no line features found in the road file")
    lines = [LineString([(c[0], c[1]) for c in ln.coords]) for ln in lines]  # drop Z
    return lines[0] if len(lines) == 1 else MultiLineString(lines)


OVERPASS_ENDPOINTS = (
    "https://overpass-api.de/api/interpreter",
    "https://overpass.private.coffee/api/interpreter",
    "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
)
OVERPASS_HEADERS = {"User-Agent": "DFR-Culvert-Design/0.1 (culvert design tool)",
                    "Accept": "application/json"}


def fetch_osm_waterways(bounds_wgs84, timeout: int = 90, endpoints=OVERPASS_ENDPOINTS, session=None,
                        use_cache: bool = True):
    """Streams and rivers from OpenStreetMap (Overpass API). Returns (geometry or None, note).

    Overpass servers refuse anonymous clients and are often busy, so the request names the
    app, retries once when busy, falls back to other public Overpass servers, and the
    result is cached on disk so re-runs do not ask again.
    """
    import hashlib
    import json
    import time

    import requests

    from .dem import cache_dir

    w, s, e, n = bounds_wgs84
    query = (f"[out:json][timeout:{timeout}];"
             f"way[waterway~\"^(river|stream|canal|drain|ditch)$\"]({s:.5f},{w:.5f},{n:.5f},{e:.5f});out geom;")
    key = hashlib.sha1(query.encode()).hexdigest()[:16]
    cache = cache_dir() / f"osm_{key}.json"
    data, errors = None, []
    if use_cache and cache.exists():
        try:
            data = json.loads(cache.read_text())
        except Exception:  # noqa: BLE001
            data = None
    http = session or requests
    if data is None:
        for url in endpoints:
            for attempt in range(2):
                try:
                    r = http.post(url, data={"data": query}, headers=OVERPASS_HEADERS, timeout=timeout + 15)
                    if r.status_code in (429, 503, 504) and attempt == 0:
                        time.sleep(3)
                        continue
                    r.raise_for_status()
                    data = r.json()
                    break
                except Exception as exc:  # noqa: BLE001
                    code = getattr(getattr(exc, "response", None), "status_code", None)
                    errors.append(f"{url.split('/')[2]}: {type(exc).__name__}{f' {code}' if code else ''}")
                    break
            if data is not None:
                break
        if data is not None and use_cache:
            try:
                cache.write_text(json.dumps(data))
            except Exception:  # noqa: BLE001
                pass
    if data is None:
        return None, ("OpenStreetMap streams could not be downloaded (" + "; ".join(errors) + "). "
                      "Delineation continues without stream burning; this matters mainly in flat "
                      "terrain. Try again later, or upload your own stream lines.")
    lines = [LineString([(p["lon"], p["lat"]) for p in el["geometry"]])
             for el in data.get("elements", []) if len(el.get("geometry", [])) > 1]
    if not lines:
        return None, "No OpenStreetMap streams mapped in this area; no stream burning."
    return MultiLineString(lines), f"{len(lines)} OpenStreetMap waterways used for stream burning."
