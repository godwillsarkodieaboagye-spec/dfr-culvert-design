"""DFR Culvert Design: Streamlit interface.

Run:  streamlit run app/streamlit_app.py
"""
from __future__ import annotations

import dataclasses
import hashlib
import mimetypes
import io
import math
import sys
import tempfile
from pathlib import Path

import folium
import pandas as pd
import streamlit as st
from shapely.geometry import LineString
from streamlit_folium import st_folium

# Windows takes file types from the registry, which some programs change (e.g. ".js" as
# text/plain). Streamlit serves the map component with those types and browsers then
# refuse to run it, so register the correct types explicitly.
for _ext, _type in ((".js", "text/javascript"), (".mjs", "text/javascript"), (".css", "text/css"),
                    (".html", "text/html"), (".svg", "image/svg+xml"), (".json", "application/json"),
                    (".png", "image/png"), (".woff2", "font/woff2")):
    mimetypes.add_type(_type, _ext)

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

_ICON = Path(__file__).resolve().parent / "assets" / "dfr_culvert.png"
st.set_page_config(page_title="DFR Culvert Design", page_icon=str(_ICON) if _ICON.exists() else "🌧️",
                   layout="wide")
_loading = st.empty()
_loading.caption("Loading DFR Culvert Design…")
from components.map import (build_map, build_overlay, crossing_id_from_tooltip,  # noqa: E402
                            crossing_status)

from culvert import catchment as cm  # noqa: E402
from culvert import csvgeo, idf, landcover, places, project as proj, relief, report  # noqa: E402
from culvert.config import load_design_data  # noqa: E402
from culvert.design import (CrossingInput, design_crossing, inlet_from_data, message_kind,  # noqa: E402
                            sizes_from_data)
from culvert.runoff import LandUsePart  # noqa: E402
_loading.empty()


ss = st.session_state
DEFAULTS = {"road": None, "auto": None, "manual": [], "results": [], "idf_extra": None,
            "landuse": None, "landuse_by_id": {}, "landuse_source": {}, "params": None,
            "selected": None, "last_click": None, "relief": None, "msg": None,
            "lu_edit": {}, "lu_ver": {}, "landuse_edit": None, "params_ver": 0,
            "project": "Feeder road rehabilitation", "road_name": ""}
for k, v in DEFAULTS.items():
    ss.setdefault(k, v)

PARAM_DEFAULTS = {"barrel_length_m": 10.0, "barrel_slope": 0.01, "fill_height_m": 2.5, "tailwater_m": None,
                  "culvert_types": "pipe + box", "existing": "none", "existing_span_m": None,
                  "existing_rise_m": None, "existing_barrels": 1}


# --------------------------------------------------------------------------- data
def design_data():
    d = load_design_data()
    if ss.idf_extra is not None and len(ss.idf_extra):
        d = dataclasses.replace(d, idf_stations=pd.concat([ss.idf_extra, d.idf_stations], ignore_index=True))
    return d


DATA = design_data()
CRIT = DATA.criteria
LAND_COVERS = sorted(DATA.runoff_coefficients.land_cover.unique())
SOILS = ["permeable", "moderate", "impermeable"]
if ss.landuse is None:
    ss.landuse = pd.DataFrame([{"land_cover": "Forest / woodland", "soil": "moderate", "fraction": 0.5},
                               {"land_cover": "Cultivated / farmland", "soil": "moderate", "fraction": 0.5}])
ss.setdefault("blockage_pct", float(CRIT.get("blockage_percent", 0.0)))
ss.setdefault("lu_mode", "Automatic (satellite land cover + soil map)")
ss.setdefault("default_soil", "moderate")


def save_upload(upl) -> str:
    suffix = Path(upl.name).suffix.lower()
    tmp = tempfile.NamedTemporaryFile(delete=False, suffix=suffix)
    tmp.write(upl.getbuffer())
    tmp.close()
    return ("zip://" + tmp.name) if suffix == ".zip" else tmp.name


def auto_landuse() -> bool:
    return ss.lu_mode.startswith("Automatic")


def default_mix() -> pd.DataFrame:
    return ss.landuse_edit if ss.landuse_edit is not None else ss.landuse


def landuse_for(cid: str) -> pd.DataFrame | None:
    """User edits win over the automatic (or loaded) table."""
    if cid in ss.lu_edit:
        return ss.lu_edit[cid]
    return ss.landuse_by_id.get(cid)


@st.cache_resource(max_entries=2, show_spinner="Loading land cover and soil maps…")
def get_sampler(bounds: tuple, default_soil: str):
    pad = 0.03
    w, s, e, n = bounds
    return landcover.LandUseSampler((w - pad, s - pad, e + pad, n + pad), DATA.worldcover_map,
                                    CRIT["soil_groups"], default_soil=default_soil)


@st.cache_resource(max_entries=2, show_spinner="Preparing flow directions…")
def get_delineator(key: tuple, _rd):
    return cm.delineator_for(_rd)


def delineator_key(rd) -> tuple:
    streams = hashlib.sha1(rd.streams_wgs84.wkb).hexdigest() if rd.streams_wgs84 is not None else None
    return (rd.dem_path, rd.stream_threshold_ha, rd.burn_depth_m, streams)


def assign_landuse(cid: str, poly) -> None:
    """Land use for one catchment from the satellite maps (when automatic mode is on)."""
    if not auto_landuse() or poly is None:
        return
    try:
        b = ss.road.bounds if ss.road is not None else poly.bounds
        b = (min(b[0], poly.bounds[0]), min(b[1], poly.bounds[1]), max(b[2], poly.bounds[2]),
             max(b[3], poly.bounds[3]))
        lu = get_sampler(tuple(round(x, 3) for x in b), ss.default_soil).sample(poly)
        ss.landuse_by_id[cid] = lu.table()
        ss.landuse_source[cid] = lu.source
        ss.lu_edit.pop(cid, None)
        ss.lu_ver[cid] = ss.lu_ver.get(cid, 0) + 1
    except Exception as exc:  # noqa: BLE001
        ss.landuse_source[cid] = f"automatic land cover failed ({exc}); default land use used"


def nearest_crossing(lat: float, lon: float, zoom: float | None) -> str | None:
    """Crossing within about 12 screen pixels of a click (markers live on the overlay layer,
    whose clicks are reported as plain map clicks)."""
    xing = all_crossings()
    if xing.empty:
        return None
    m_per_px = 156543.03 * math.cos(math.radians(lat)) / 2 ** (zoom if zoom is not None else 14)
    tol = max(12 * m_per_px, 15.0)
    dy = (xing["lat"] - lat) * 111_320
    dx = (xing["lon"] - lon) * 111_320 * math.cos(math.radians(lat))
    d = (dx**2 + dy**2) ** 0.5
    i = d.idxmin()
    return xing.loc[i, "id"] if d[i] <= tol else None


def on_map_change():
    """Runs before the rerun, so widgets drawn above the map already see the new click.

    A click near a crossing selects it; any other click marks a point (yellow)."""
    v = ss.get("map") or {}
    prev = ss.get("_map_prev", {})
    click, tip = v.get("last_clicked"), v.get("last_object_clicked_tooltip")
    if tip and tip != prev.get("tip"):
        cid = crossing_id_from_tooltip(tip)
        if cid and cid in set(all_crossings().get("id", [])):
            ss.selected = cid
    elif click and click != prev.get("click"):
        cid = nearest_crossing(click["lat"], click["lng"], v.get("zoom"))
        if cid:
            ss.selected = cid
        else:
            ss.last_click = (round(click["lat"], 6), round(click["lng"], 6))
    ss._map_prev = {"click": click, "tip": tip}


def all_crossings() -> pd.DataFrame:
    rows = []
    if ss.auto:
        for c in ss.auto.crossings:
            r = ss.auto.catchments[c.crossing_id]
            rows.append({"id": c.crossing_id, "chainage_m": round(c.chainage_m), "lat": r.outlet_lat,
                         "lon": r.outlet_lon, "area_km2": r.area_km2, "flow_length_m": r.flow_length_m,
                         "slope_85_10": r.slope_85_10, "mean_slope": r.mean_slope,
                         "flags": r.flags + c.notes, "source": f"Auto-delineated, {r.dem_source}",
                         "kind": "auto"})
    for m in ss.manual:
        rows.append({k: v for k, v in m.items() if k != "polygon"} | {"kind": "manual"})
    return pd.DataFrame(rows)


def sync_params(ids: list[str]) -> None:
    """Keep each crossing's site inputs when crossings are added, moved or removed."""
    cur = ss.get("params_out")
    cur = cur if cur is not None else ss.params
    old = cur.set_index("id") if cur is not None and len(cur) else None
    rows = []
    for i in ids:
        if old is not None and i in old.index:
            rows.append({"id": i, **{k: old.loc[i].get(k, v) for k, v in PARAM_DEFAULTS.items()}})
        else:
            rows.append({"id": i, **PARAM_DEFAULTS, **ss.get("csv_existing", {}).get(i, {})})
    ss.params = pd.DataFrame(rows)
    ss.params_out = ss.params
    ss.params_ver += 1


def invalidate():
    ss.results = []


# ---- project file callbacks (run before the rerun so widgets pick up loaded values)
def open_project():
    f = ss.get("project_upload")
    if f is None:
        return
    try:
        d = proj.load_project(f.getvalue())
    except Exception as exc:  # noqa: BLE001
        ss.msg = ("error", f"Could not open project: {exc}")
        return
    ss.project, ss.road_name, ss.road, ss.auto = d["project"], d["road_name"], d["road"], d["auto"]
    ss.manual = d["manual"]
    if d["landuse_default"] is not None:
        ss.landuse = d["landuse_default"]
    ss.landuse_by_id, ss.landuse_source = d["landuse_by_id"], d["landuse_source"]
    ss.lu_edit, ss.landuse_edit = {}, None
    ss.lu_ver = {k: v + 1 for k, v in ss.lu_ver.items()}
    ss.params, ss.params_out = d["params"], d["params"]
    ss.params_ver += 1
    st_ = d["settings"]
    ss.blockage_pct = float(st_.get("blockage_percent", ss.blockage_pct))
    ss.lu_mode = st_.get("lu_mode", ss.lu_mode)
    ss.default_soil = st_.get("default_soil", ss.default_soil)
    ss.results, ss.relief, ss.selected, ss.last_click = [], None, None, None
    note = ""
    if ss.auto and ss.auto.dem_path and not Path(ss.auto.dem_path).exists():
        note = " Elevation data for this road is not on this computer: re-run delineation to add or move crossings."
    ss.msg = ("success", f"Opened project '{d['project']}' (saved {d['saved']}).{note}")


def project_json() -> str:
    return proj.save_project(
        project=ss.project, road_name=ss.road_name, road=ss.road, auto=ss.auto, manual=ss.manual,
        landuse_default=default_mix(), landuse_by_id={**ss.landuse_by_id, **ss.lu_edit},
        landuse_source=ss.landuse_source, params=ss.get("params_out", ss.params), settings={"blockage_percent": ss.blockage_pct, "lu_mode": ss.lu_mode,
                                    "default_soil": ss.default_soil})


# --------------------------------------------------------------------------- sidebar
with st.sidebar:
    st.title("DFR Culvert Design")
    st.caption("Department of Feeder Roads · rational / TRRL hydrology · FHWA HDS-5 hydraulics")
    st.text_input("Project", key="project")
    st.text_input("Road name / number", key="road_name")

    st.subheader("Project file")
    fname = (ss.road_name or ss.project or "project").strip().replace(" ", "_") + ".culvert.json"
    st.download_button("💾 Save project", project_json(), file_name=fname, mime="application/json",
                       width="stretch")
    st.file_uploader("Open a saved project", type=["json"], key="project_upload")
    st.button("📂 Open project", on_click=open_project, disabled=ss.get("project_upload") is None,
              width="stretch")

    st.subheader("Settings")
    st.number_input("Blockage allowance (% of opening)", 0.0, 80.0, step=5.0, key="blockage_pct",
                    help="Share of each culvert opening assumed lost to sediment and debris when computing "
                         "headwater. Applies to new culverts, relief culverts and existing-culvert checks.",
                    on_change=invalidate)
    st.radio("Land use", ["Automatic (satellite land cover + soil map)", "Manual (same mix for every crossing)"],
             key="lu_mode", on_change=invalidate)
    st.selectbox("Default soil (used when the soil map is unavailable)", SOILS, key="default_soil")

    st.subheader("Data status")
    status = [("Design criteria", not CRIT.get("provisional", True)),
              ("IDF stations", not DATA.idf_stations.source.str.contains("ILLUSTRATIVE").all()),
              ("Runoff coefficients", not DATA.runoff_coefficients.source.str.contains("PROVISIONAL").any()),
              ("TRRL coefficients", bool(DATA.trrl.get("verified"))),
              ("HDS-5 inlet coefficients", bool(DATA.inlet_coeffs.verified.all())),
              ("Outlet / ford coefficients", bool(DATA.outlet_fords and DATA.outlet_fords.get("verified")))]
    for name, ok in status:
        st.markdown(f"{'✅' if ok else '⚠️'} {name}{'' if ok else ' (provisional)'}")
    st.caption(f"Data folder: `{DATA.folder}`")

if ss.msg:
    kind, text = ss.msg
    getattr(st, kind)(text)
    ss.msg = None

tab_road, tab_inputs, tab_results, tab_reports, tab_data = st.tabs(
    ["1 · Road & catchments", "2 · Design inputs", "3 · Results", "4 · Reports", "Data & assumptions"])

# --------------------------------------------------------------------------- 1 road & catchments
with tab_road:
    mode = st.radio("Catchment source", ["Automatic: delineate along the road alignment",
                                         "Manual: add a crossing by hand"], horizontal=True, key="mode")
    if mode.startswith("Automatic"):
        c1, c2 = st.columns([2, 1])
        with c1:
            road_file = st.file_uploader(
                "Road alignment (GPX, KML, GeoJSON, GeoPackage, zipped shapefile or CSV of GPS points)",
                type=["gpx", "kml", "geojson", "json", "gpkg", "zip", "csv"],
                help="CSV: one row per GPS point along the road, with latitude/longitude columns (e.g. "
                     "'lat','lon') or easting/northing. Optional columns: 'order' or 'chainage' to sort the "
                     "points, 'road' or 'segment' to split several roads.")
        with c2:
            dem_file = st.file_uploader("Optional survey DEM (GeoTIFF)", type=["tif", "tiff"])
        xcsv = st.file_uploader(
            "Optional: known culvert / crossing locations (CSV)", type=["csv"], key="crossings_csv",
            help="One row per location: an id column (e.g. 'id', 'culvert_id'), latitude/longitude or "
                 "easting/northing, and optionally the existing culvert: 'type' (pipe/box), 'span' or "
                 "'diameter' (m or mm), 'rise'/'height', 'barrels'. Each point is snapped to the nearest "
                 "stream and its catchment traced.")
        needs_grid = any(f is not None and f.name.lower().endswith(".csv") and
                         csvgeo.has_projected_columns(io.BytesIO(f.getvalue())) for f in (road_file, xcsv))
        grid = None
        if needs_grid:
            grid = st.selectbox("Coordinate grid of the easting/northing columns", list(csvgeo.GRIDS),
                                format_func=lambda k: f"{csvgeo.GRIDS[k]} ({k})")
        xmode = "add"
        if xcsv is not None:
            xmode = st.radio("Crossings to design", ["add", "only"], horizontal=True,
                             format_func=lambda k: {"add": "Crossings found on the road + CSV locations",
                                                    "only": "Only the CSV locations"}[k])
        with st.expander("Delineation settings"):
            a, b, c = st.columns(3)
            thr = a.number_input("Stream threshold (ha)", 1.0, 100.0, 5.0, 1.0,
                                 help="Smallest drainage area treated as a channel needing a culvert.")
            prefer = b.selectbox("Elevation data", ["auto", "fabdem", "copernicus"],
                                 help="auto: FABDEM if tiles are in data/dem/fabdem, else Copernicus.")
            use_osm = c.checkbox("Burn OpenStreetMap streams", True)
            streams_file = st.file_uploader("Or burn your own stream lines (GeoJSON/KML/zip)",
                                            type=["geojson", "json", "kml", "zip", "gpkg"])
        if st.button("Find crossings and delineate catchments", type="primary",
                     disabled=road_file is None and xcsv is None):
            try:
                points, notes_in = [], []
                if xcsv is not None:
                    points, how = csvgeo.read_crossings_csv(io.BytesIO(xcsv.getvalue()), grid)
                    notes_in.append(f"Crossing CSV: {how}.")
                if road_file is not None and road_file.name.lower().endswith(".csv"):
                    road, how = csvgeo.read_road_csv(io.BytesIO(road_file.getvalue()), grid)
                    notes_in.append(f"Road CSV: {how}.")
                elif road_file is not None:
                    road = cm.read_road(save_upload(road_file))
                else:
                    # no alignment: run a line through the culvert locations in file order
                    pts = [(p["lon"], p["lat"]) for p in points]
                    if len(pts) == 1:
                        pts = [(pts[0][0] - 0.002, pts[0][1]), (pts[0][0] + 0.002, pts[0][1])]
                    road = LineString(pts)
                    notes_in.append("No road alignment uploaded: an approximate road was drawn through the "
                                    "culvert locations in file order (chainages and relief culverts approximate).")
                streams = cm.read_road(save_upload(streams_file)) if streams_file else None
                with st.status("Delineating…", expanded=True) as box:
                    rd = cm.delineate_road(
                        road, user_dem=save_upload(dem_file) if dem_file else None, prefer=prefer,
                        use_osm_streams=use_osm and streams is None, streams_wgs84=streams,
                        stream_threshold_ha=thr, small_flag_ha=CRIT["small_catchment_flag_ha"],
                        rational_limit_km2=CRIT["rational_max_area_km2"], progress=box.write)
                    rd.notes = notes_in + rd.notes
                    ss.csv_existing = {}
                    if points:
                        if xmode == "only":
                            for c in list(rd.crossings):
                                cm.remove_crossing(rd, c.crossing_id)
                        dl = get_delineator(delineator_key(rd), rd)
                        for k, p in enumerate(points, 1):
                            box.write(f"Delineating CSV location {p['id']} ({k}/{len(points)})…")
                            try:
                                cm.add_or_move_crossing(rd, dl, p["lon"], p["lat"], road, new_id=p["id"],
                                                        note="from crossing CSV" + (f" ({p['remarks']})"
                                                                                    if p.get("remarks") else ""))
                                if p.get("existing"):
                                    ss.csv_existing[p["id"]] = p["existing"]
                            except Exception as exc:  # noqa: BLE001
                                rd.notes.append(f"CSV location {p['id']} skipped: {exc}")
                    rd.delineator = None  # large arrays: rebuilt from the cached DEM when needed
                    ss.road, ss.auto, ss.results, ss.relief, ss.selected = road, rd, [], None, None
                    ss.landuse_by_id, ss.landuse_source, ss.lu_edit = {}, {}, {}
                    ss.params = ss.params_out = None
                    ss.map_center = ss.map_zoom = ss.search_marker = None
                    if auto_landuse():
                        box.write("Reading land cover and soil maps…")
                        for c in rd.crossings:
                            assign_landuse(c.crossing_id, rd.catchments[c.crossing_id].polygon_wgs84)
                    box.update(label=f"{len(rd.crossings)} crossings", state="complete")
            except Exception as exc:  # noqa: BLE001
                st.error(f"Delineation failed: {exc}")
        if ss.auto and ss.auto.notes:
            with st.expander(f"ℹ️ Data notes ({len(ss.auto.notes)}): which elevation and stream data were used",
                             expanded=False):
                for n in ss.auto.notes:
                    st.markdown("• " + n)
                st.caption("These are information, not errors. Better data (FABDEM tiles in data/dem/fabdem, "
                           "stream burning) makes catchments more reliable; see the README.")
    else:
        st.markdown("Click the map to place the crossing, or type coordinates. Area comes from an imported "
                    "polygon (QGIS/ArcGIS/Google Earth) or is typed in.")
        poly_file = st.file_uploader("Catchment polygon (optional)", type=["geojson", "json", "kml", "zip", "gpkg"])
        poly = poly_area = None
        if poly_file:
            try:
                poly = cm.read_polygon(save_upload(poly_file))
                poly_area = cm.polygon_area_km2(poly)
                st.success(f"Polygon area {poly_area:.4f} km²")
            except Exception as exc:  # noqa: BLE001
                st.error(f"Could not read polygon: {exc}")
        # Coordinates fill in automatically: last map click, else the imported polygon's
        # lowest-lying edge point is unknown, so its centroid is used as a starting point.
        if ss.last_click:
            click, where = ss.last_click, "from your map click"
        elif poly is not None:
            c0 = poly.centroid
            click, where = (round(c0.y, 6), round(c0.x, 6)), "polygon centre: click the outlet on the map to refine"
        else:
            click, where = (6.70, -1.62), "click the map at the crossing to fill these in"
        st.caption(f"Latitude / longitude: {where}.")
        with st.form("manual_form"):
            a, b, c = st.columns(3)
            used = {m["id"] for m in ss.manual}
            k = 1
            while f"M{k:02d}" in used:
                k += 1
            mid = a.text_input("Crossing ID", f"M{k:02d}")
            lat = b.number_input("Latitude", value=float(click[0]), format="%.6f",
                                 key=f"lat_{click[0]}_{click[1]}")
            lon = c.number_input("Longitude", value=float(click[1]), format="%.6f",
                                 key=f"lon_{click[0]}_{click[1]}")
            a, b, c, d = st.columns(4)
            area = a.number_input("Area (km²)", 0.0001, 500.0, float(poly_area or 0.25), format="%.4f")
            length = b.number_input("Flow length L (m)", 10.0, 100000.0, 800.0)
            s8510 = c.number_input("Main-stream slope (m/m)", 0.0005, 0.5, 0.02, format="%.4f")
            mslope = d.number_input("Mean catchment slope (m/m)", 0.001, 1.0, 0.06, format="%.3f")
            if st.form_submit_button("Add crossing"):
                if mid in set(all_crossings().get("id", [])):
                    st.error(f"Crossing ID {mid} is already used.")
                else:
                    ss.manual.append({"id": mid, "chainage_m": None, "lat": lat, "lon": lon, "area_km2": area,
                                      "flow_length_m": length, "slope_85_10": s8510, "mean_slope": mslope,
                                      "flags": [], "polygon": poly,
                                      "source": "Manual input" + (" (imported polygon)" if poly_area else "")})
                    assign_landuse(mid, poly)
                    ss.selected, ss.last_click = mid, None
                    invalidate()

    # ---- map
    xing = all_crossings()
    ids = list(xing["id"]) if len(xing) else []
    selected = None
    if ss.selected in ids:
        row = xing[xing["id"] == ss.selected].iloc[0]
        cat = ss.auto.catchments.get(ss.selected) if ss.auto else None
        if cat is None:
            m = next((m for m in ss.manual if m["id"] == ss.selected), None)
            if m and m.get("polygon") is not None:
                cat = type("P", (), {"polygon_wgs84": m["polygon"], "area_km2": m["area_km2"]})()
        selected = (ss.selected, row["lat"], row["lon"], cat)
    # ---- place search: pans the map without reloading it
    def goto(place):
        jitter = 1e-7 if ss.get("map_center") and abs(ss.map_center[0] - place["lat"]) < 1e-6 else 0.0
        ss.map_center = (place["lat"] + jitter, place["lon"])
        ss.map_zoom = 14
        ss.search_marker = place

    def pick_place():
        res = ss.get("search_results") or []
        i = ss.get("search_pick")
        if i is not None and 0 <= i < len(res):
            goto(res[i])

    with st.form("place_search_form", border=False):
        a, b = st.columns([5, 1])
        q = a.text_input("Search for a town or place", placeholder="Search a town or place, e.g. Nkawkaw, Abetifi, Kintampo",
                         label_visibility="collapsed")
        go = b.form_submit_button("🔍 Search", width="stretch")
    if go and q.strip():
        res, note = places.search_places(q)
        ss.search_results, ss.search_note = res, note
        if res:
            goto(res[0])
            ss.search_pick = 0
        else:
            ss.search_note = (note + " " if note else "") + f"No place found for '{q.strip()}'."
    if ss.get("search_note"):
        st.caption(ss.search_note)
    if len(ss.get("search_results") or []) > 1:
        st.selectbox("Search results", range(len(ss.search_results)), key="search_pick", on_change=pick_place,
                     format_func=lambda i: f"{ss.search_results[i]['name']} · {ss.search_results[i]['source']}")

    with st.expander("Map size", expanded=False):
        map_h = st.slider("Map height (pixels)", 300, 1100, 560, 20, key="map_h")
    base = build_map(ss.road, ss.relief.culverts if ss.relief else None)
    overlay = build_overlay(ss.auto.crossings if ss.auto else None, ss.auto.catchments if ss.auto else None,
                            selected, ss.manual, ss.last_click, ss.get("search_marker"))
    st_folium(base, height=map_h, use_container_width=True, key="map", feature_group_to_add=overlay,
              center=ss.get("map_center"), zoom=ss.get("map_zoom"),
              layer_control=folium.LayerControl(collapsed=True),
              returned_objects=["last_clicked", "last_object_clicked_tooltip", "zoom"], on_change=on_map_change)
    st.caption("Click a crossing to select it. Click anywhere to mark a point (yellow), then use the buttons "
               "below. The ⛶ button top-left shows the map full screen.")

    # ---- edit points
    sel_kind = xing.set_index("id").loc[ss.selected, "kind"] if ss.selected in ids else None
    a, b, c, d = st.columns(4)
    if ss.selected in ids:
        srow = xing.set_index("id").loc[ss.selected]
        a.markdown(f"**Selected: {ss.selected}**  \n{srow['lat']:.6f}, {srow['lon']:.6f}")
        if b.button(f"🗑 Remove {ss.selected}", width="stretch"):
            if sel_kind == "auto":
                cm.remove_crossing(ss.auto, ss.selected)
            else:
                ss.manual = [m for m in ss.manual if m["id"] != ss.selected]
            ss.landuse_by_id.pop(ss.selected, None)
            ss.lu_edit.pop(ss.selected, None)
            ss.selected = None
            invalidate()
            st.rerun()
    else:
        a.markdown("*No crossing selected*")
    if ss.last_click:
        can_dl = bool(ss.auto and ss.auto.dem_path and Path(ss.auto.dem_path).exists())
        if ss.selected in ids and c.button(f"📍 Move {ss.selected} to marked point", width="stretch",
                                           disabled=sel_kind == "auto" and not can_dl):
            try:
                if sel_kind == "auto":
                    dl = get_delineator(delineator_key(ss.auto), ss.auto)
                    cm.add_or_move_crossing(ss.auto, dl, ss.last_click[1], ss.last_click[0], ss.road,
                                            crossing_id=ss.selected)
                    assign_landuse(ss.selected, ss.auto.catchments[ss.selected].polygon_wgs84)
                else:
                    for m in ss.manual:
                        if m["id"] == ss.selected:
                            m["lat"], m["lon"] = ss.last_click
                ss.last_click = None
                invalidate()
                st.rerun()
            except Exception as exc:  # noqa: BLE001
                st.error(f"Could not move: {exc}")
        if ss.auto and d.button("➕ Add crossing at marked point", width="stretch", disabled=not can_dl,
                                help=None if can_dl else "Re-run the delineation on this computer first."):
            try:
                dl = get_delineator(delineator_key(ss.auto), ss.auto)
                cr = cm.add_or_move_crossing(ss.auto, dl, ss.last_click[1], ss.last_click[0], ss.road)
                assign_landuse(cr.crossing_id, ss.auto.catchments[cr.crossing_id].polygon_wgs84)
                ss.selected, ss.last_click = cr.crossing_id, None
                invalidate()
                st.rerun()
            except Exception as exc:  # noqa: BLE001
                st.error(f"Could not add crossing: {exc}")
        if not ss.auto and not mode.startswith("Manual"):
            d.caption("Delineate a road first to add crossings by clicking.")

    if len(xing):
        st.subheader(f"Crossings ({len(xing)})")
        view = xing.assign(status=[{"ok": "✅", "warn": "⚠️", "bad": "⛔"}[crossing_status(f)] for f in xing["flags"]],
                           flags=[" | ".join(f) for f in xing["flags"]])
        st.dataframe(view[["status", "id", "lat", "lon", "chainage_m", "area_km2", "flow_length_m",
                           "slope_85_10", "mean_slope", "flags", "source"]],
                     column_config={"lat": st.column_config.NumberColumn("Latitude", format="%.6f"),
                                    "lon": st.column_config.NumberColumn("Longitude", format="%.6f"),"area_km2": st.column_config.NumberColumn("Area km²", format="%.3f"),
                                    "flow_length_m": st.column_config.NumberColumn("L (m)", format="%.0f"),
                                    "slope_85_10": st.column_config.NumberColumn("S 85-10", format="%.4f"),
                                    "mean_slope": st.column_config.NumberColumn("Mean S", format="%.3f"),
                                    "flags": st.column_config.TextColumn("Flags", width="large")},
                     hide_index=True, width="stretch")
        if ss.auto:
            st.download_button("Download catchments (GeoJSON for QGIS)",
                               report.catchments_geojson(list(ss.auto.catchments.items())),
                               file_name="catchments.geojson", mime="application/geo+json")

    # ---- relief culverts
    if ss.auto and ss.road is not None:
        st.subheader("Relief (cross-drain) culverts")
        st.caption("Places culverts that take side-drain water across the road, from the road gradient "
                   "(elevation data), drain capacity and erosion velocity. Settings: `relief` in "
                   "data/design_criteria.yaml.")
        can_dl = bool(ss.auto.dem_path and Path(ss.auto.dem_path).exists())
        if st.button("Plan relief culverts", disabled=not can_dl):
            try:
                T = CRIT["return_period"]["pipe_culvert"]
                mid = ss.road.interpolate(0.5, normalized=True)
                i, _, _ = idf.design_intensity(DATA.idf_stations, mid.y, mid.x, T, CRIT["tc_min_minutes"])
                i *= 1 + CRIT["climate_uplift_percent"] / 100
                rr = relief.plan_relief_culverts(ss.road, ss.auto.dem_path, ss.auto.dem_crs,
                                                 [c.chainage_m for c in ss.auto.crossings], i, CRIT)
                relief.size_relief_culverts(rr, sizes_from_data(DATA), inlet_from_data(DATA, "pipe_sq_headwall"),
                                            CRIT, ss.blockage_pct / 100)
                ss.relief = rr
                st.rerun()
            except Exception as exc:  # noqa: BLE001
                st.error(f"Relief planning failed: {exc}")
        if ss.relief:
            rr = ss.relief
            for n in rr.notes:
                st.info(n)
            prof = pd.DataFrame({"Chainage (m)": rr.chainage, "Ground (DEM)": rr.z, "Smoothed profile": rr.z_smooth})
            st.line_chart(prof, x="Chainage (m)", y=["Ground (DEM)", "Smoothed profile"], height=220)
            st.dataframe(report.relief_dataframe(rr), hide_index=True, width="stretch")

# --------------------------------------------------------------------------- 2 design inputs
with tab_inputs:
    xing = all_crossings()
    if xing.empty:
        st.info("Add crossings in step 1 first.")
    else:
        st.subheader("Land use")
        if auto_landuse():
            st.caption("Each catchment's land use comes from ESA WorldCover (10 m) and its soil group from "
                       "SoilGrids. Pick a crossing to check or edit its mix. Crossings without automatic "
                       "data use the default mix below.")
            summ = [{"id": i, "land use": ", ".join(f"{r.land_cover} {r.fraction:.0%}" for r in
                                                  landuse_for(i).itertuples()) if landuse_for(i) is not None
                     else "default mix",
                     "source": "edited by user" if i in ss.lu_edit else ss.landuse_source.get(i, "default mix")}
                    for i in xing["id"]]
            st.dataframe(pd.DataFrame(summ), hide_index=True, width="stretch")
            ids = list(xing["id"])
            edit_id = st.selectbox("Edit land use of crossing", ids,
                                   index=ids.index(ss.selected) if ss.selected in ids else 0)
            table = ss.landuse_by_id.get(edit_id, default_mix())
            edited = st.data_editor(
                table, num_rows="dynamic", width="stretch", key=f"lu_{edit_id}_{ss.lu_ver.get(edit_id, 0)}",
                column_config={"land_cover": st.column_config.SelectboxColumn("Land cover", options=LAND_COVERS, required=True),
                               "soil": st.column_config.SelectboxColumn("Soil", options=SOILS, required=True),
                               "fraction": st.column_config.NumberColumn("Fraction", min_value=0.0, max_value=1.0, step=0.05)})
            if not edited.equals(table):
                if not edited.equals(ss.lu_edit.get(edit_id)):
                    invalidate()
                ss.lu_edit[edit_id] = edited
            if abs(edited.fraction.sum() - 1) > 0.01:
                st.warning(f"Fractions for {edit_id} sum to {edited.fraction.sum():.2f}; they must sum to 1.0.")
            with st.expander("Default mix (crossings without automatic land use)"):
                ss.landuse_edit = st.data_editor(ss.landuse, num_rows="dynamic", width="stretch", key="lu_default",
                                            column_config={"land_cover": st.column_config.SelectboxColumn(
                                                "Land cover", options=LAND_COVERS, required=True),
                                                "soil": st.column_config.SelectboxColumn("Soil", options=SOILS, required=True)})
        else:
            st.caption("Fractions of catchment area; must sum to 1.0. Slope class comes from each catchment's mean slope.")
            ss.landuse_edit = st.data_editor(
                ss.landuse, num_rows="dynamic", width="stretch", key="lu",
                column_config={"land_cover": st.column_config.SelectboxColumn("Land cover", options=LAND_COVERS, required=True),
                               "soil": st.column_config.SelectboxColumn("Soil", options=SOILS, required=True),
                               "fraction": st.column_config.NumberColumn("Fraction", min_value=0.0, max_value=1.0, step=0.05)})
            if abs(default_mix().fraction.sum() - 1) > 0.01:
                st.warning(f"Fractions sum to {default_mix().fraction.sum():.2f}; they must sum to 1.0.")

        st.subheader("Site hydraulics and existing culverts")
        st.caption("Fill height = road edge level above the culvert inlet invert. Leave tailwater blank to use "
                   "the normal depth in the downstream channel. For rehabilitation, describe the existing "
                   "culvert (span = diameter for pipes) to check whether it is adequate.")
        if ss.params is None or list(ss.params["id"]) != list(xing["id"]):
            sync_params(list(xing["id"]))
        ss.params_out = st.data_editor(
            ss.params, width="stretch", hide_index=True, key=f"params_ed_{ss.params_ver}", disabled=["id"],
            column_config={"barrel_length_m": st.column_config.NumberColumn("Barrel length (m)", min_value=2.0),
                           "barrel_slope": st.column_config.NumberColumn("Barrel slope (m/m)", min_value=0.0, format="%.4f"),
                           "fill_height_m": st.column_config.NumberColumn("Fill height (m)", min_value=0.5),
                           "tailwater_m": st.column_config.NumberColumn("Tailwater (m)", min_value=0.0),
                           "culvert_types": st.column_config.SelectboxColumn(
                               "Culvert types", options=["pipe + box", "pipe only", "box only"]),
                           "existing": st.column_config.SelectboxColumn("Existing culvert", options=["none", "pipe", "box"]),
                           "existing_span_m": st.column_config.NumberColumn("Existing span / dia (m)", min_value=0.2),
                           "existing_rise_m": st.column_config.NumberColumn("Existing rise (m)", min_value=0.2),
                           "existing_barrels": st.column_config.NumberColumn("Existing barrels", min_value=1, max_value=6, step=1)})

        with st.expander("Hydrology and inlet options"):
            a, b, c = st.columns(3)
            idf_method = a.selectbox("Rainfall station", ["nearest", "idw"],
                                     format_func=lambda x: {"nearest": "Nearest station",
                                                            "idw": "Blend of 3 nearest (inverse distance)"}[x])
            tc_method = b.selectbox("Time of concentration", ["kirpich", "bransby_williams"],
                                    index=0 if CRIT["tc_method"] == "kirpich" else 1)
            method_ov = c.selectbox("Flow method", ["by area (recommended)", "rational", "trrl", "both"])
            a, b = st.columns(2)
            pipe_inlets = DATA.inlet_coeffs[DATA.inlet_coeffs["shape"] == "circular"]
            box_inlets = DATA.inlet_coeffs[DATA.inlet_coeffs["shape"] == "box"]
            pipe_inlet = a.selectbox("Pipe inlet", pipe_inlets.inlet_id,
                                     format_func=lambda i: pipe_inlets.set_index("inlet_id").description[i])
            box_inlet = b.selectbox("Box inlet", box_inlets.inlet_id,
                                    format_func=lambda i: box_inlets.set_index("inlet_id").description[i])
            st.markdown("**TRRL catchment description** (used where the TRRL method applies)")
            a, b, c = st.columns(3)
            t_type = a.selectbox("Catchment type", list(DATA.trrl["cs_by_catchment_type"]), index=1)
            t_zone = b.selectbox("Climate zone", list(DATA.trrl["cw_by_zone"]))
            t_lu = c.selectbox("TRRL land use", list(DATA.trrl["cl_by_land_use"]), index=1)

        if st.button("Run design for all crossings", type="primary"):
            def parts_for(cid):
                t = landuse_for(cid) if auto_landuse() else None
                t = default_mix() if t is None else t
                return [LandUsePart(r.land_cover, r.soil, float(r.fraction)) for r in t.itertuples()
                        if r.land_cover and r.fraction]

            pm = ss.params_out.set_index("id")
            results, errors = [], []
            for r in xing.itertuples():
                p = pm.loc[r.id]
                shapes = {"pipe + box": ("circular", "box"), "pipe only": ("circular",),
                          "box only": ("box",)}[p.culvert_types or "pipe + box"]
                existing = None
                if p.existing in ("pipe", "box"):
                    span = p.existing_span_m
                    rise = p.existing_rise_m if p.existing == "box" else span
                    if pd.isna(span) or pd.isna(rise):
                        errors.append(f"{r.id}: existing {p.existing} needs its span/diameter"
                                      + (" and rise" if p.existing == "box" else ""))
                        continue
                    existing = {"shape": "circular" if p.existing == "pipe" else "box", "span": float(span),
                                "rise": float(rise),
                                "barrels": int(p.existing_barrels) if not pd.isna(p.existing_barrels) else 1}
                lu_src = (("edited by user" if r.id in ss.lu_edit else ss.landuse_source.get(r.id, "default mix"))
                          if auto_landuse() else "manual mix")
                inp = CrossingInput(
                    crossing_id=r.id, lat=r.lat, lon=r.lon, area_km2=r.area_km2,
                    flow_length_m=r.flow_length_m, slope_85_10=r.slope_85_10, mean_slope=r.mean_slope,
                    land_use=parts_for(r.id), barrel_length_m=float(p.barrel_length_m),
                    barrel_slope=float(p.barrel_slope), fill_height_m=float(p.fill_height_m),
                    tailwater_m=None if pd.isna(p.tailwater_m) else float(p.tailwater_m),
                    shapes=shapes, pipe_inlet=pipe_inlet, box_inlet=box_inlet, idf_method=idf_method,
                    tc_method=tc_method,
                    method_override=None if method_ov.startswith("by area") else method_ov,
                    trrl_catchment_type=t_type, trrl_zone=t_zone, trrl_land_use=t_lu,
                    catchment_flags=list(r.flags), catchment_source=f"{r.source}; land use: {lu_src}",
                    blockage_percent=ss.blockage_pct, existing=existing)
                try:
                    results.append(design_crossing(inp, DATA))
                except Exception as exc:  # noqa: BLE001
                    errors.append(f"{r.id}: {exc}")
            ss.results = results
            for e in errors:
                st.error(e)
            if results:
                st.success(f"Designed {len(results)} crossings. See 3 · Results.")

# --------------------------------------------------------------------------- 3 results
with tab_results:
    if not ss.results:
        st.info("Run the design in step 2.")
    else:
        df = report.schedule_dataframe(ss.results)
        st.subheader("Culvert schedule")
        st.dataframe(df, hide_index=True, width="stretch")
        ids = [r.inp.crossing_id for r in ss.results]
        cid = st.selectbox("Crossing detail", ids, index=ids.index(ss.selected) if ss.selected in ids else 0)
        ss.selected = cid
        r = next(x for x in ss.results if x.inp.crossing_id == cid)
        kinds = {k: [w for w in r.warnings if message_kind(w) == k] for k in ("design", "info", "data")}
        for w in kinds["design"]:
            st.warning(w)
        for w in kinds["info"]:
            st.caption("ℹ️ " + w)
        if kinds["data"]:
            with st.expander(f"Data status: {len(kinds['data'])} item(s) still provisional / unverified "
                             "(same for every crossing)"):
                for w in kinds["data"]:
                    st.markdown("• " + w)
        rec = r.recommended
        a, b, c, d = st.columns(4)
        a.markdown(f"<div style='font-size:0.9rem;opacity:.75'>Recommended</div>"
                   f"<div style='font-size:1.6rem;line-height:1.3'>{rec.label() if rec else 'None'}</div>",
                   unsafe_allow_html=True)
        b.metric("Headwater", f"{rec.result.hw:.2f} m" if rec else "-",
                 f"HW/D {rec.result.hw / rec.size.rise:.2f}" if rec else None, delta_color="off")
        c.metric("Outlet velocity", f"{rec.result.outlet_velocity:.2f} m/s" if rec else "-",
                 "protection needed" if rec and not rec.passes_velocity else None, delta_color="inverse")
        d.metric("Flow method", r.method, f"Tc {r.tc_min:.0f} min", delta_color="off")

        if r.existing_check:
            e = r.existing_check
            st.markdown("**Existing culvert**")
            (st.success if e.adequate else st.error)(
                f"{e.label}: {'ADEQUATE' if e.adequate else 'INADEQUATE'}. Carries {e.capacity_q:.2f} m³/s at "
                f"the allowable headwater of {e.allowable_hw:.2f} m ({e.capacity_ratio:.0%} of the "
                f"{e.design_q:.2f} m³/s design flow); headwater at design flow {e.result.hw:.2f} m.")
        if r.outlet_protection:
            st.markdown("**Outlet protection**")
            st.write(r.outlet_protection.summary())
            for n in r.outlet_protection.notes:
                st.caption("• " + n)
        if r.drift or r.vented_ford:
            st.markdown("**Low-water crossing alternatives**")
            for o in (r.drift, r.vented_ford):
                if o:
                    st.write(o.summary())
                    for n in o.notes:
                        st.caption("• " + n)

        st.markdown("**Design flows**")
        st.dataframe(pd.DataFrame([{"Use": k, "Return period (yr)": f.return_period, "Method": f.method,
                                    "Governing": f.detail["governing"], "Q (m³/s)": round(f.q, 3)}
                                   for k, f in r.flows.items()]), hide_index=True)
        st.markdown(f"**Runoff coefficient:** composite C = {r.c_base:.3f}")
        st.dataframe(pd.DataFrame(r.c_rows), hide_index=True, width="stretch")
        st.markdown(f"**Culvert options (HDS-5, {r.blockage:.0%} blockage)**")
        st.dataframe(pd.DataFrame([{
            "Option": o.label(), "Q/barrel": round(o.result.q_barrel, 3),
            "HW inlet": round(o.result.hw_inlet, 2), "Inlet regime": o.result.inlet_regime,
            "HW outlet": round(o.result.hw_outlet, 2), "HW": round(o.result.hw, 2),
            "Allowable": round(o.allowable_hw, 2), "Control": o.result.control,
            "V out": round(o.result.outlet_velocity, 2), "Cover": round(o.cover, 2),
            "OK": "✅" if o.acceptable else "❌", "Notes": "; ".join(o.notes)} for o in r.options]),
            hide_index=True, width="stretch")
        with st.expander("Data provenance"):
            for p in r.provenance:
                st.write("• " + p)
    if ss.relief:
        st.subheader(f"Relief culverts ({len(ss.relief.culverts)})")
        st.dataframe(report.relief_dataframe(ss.relief), hide_index=True, width="stretch")

# --------------------------------------------------------------------------- 4 reports
with tab_reports:
    if not ss.results:
        st.info("Run the design in step 2.")
    else:
        incl = st.checkbox("Include warnings and data-status notes in the PDF", value=False,
                           help="Off: the PDF leaves out the Warnings block and notes about provisional / "
                                "unverified data. Design results (sizes, inadequate culverts, overtopping, "
                                "'no culvert fits') are always shown. Review the warnings in 3 · Results "
                                "before issuing drawings.")
        st.download_button("PDF calculation sheets (all crossings)",
                           report.calc_sheets_pdf(ss.results, ss.project, ss.road_name, ss.relief,
                                                  include_warnings=incl),
                           file_name="culvert_calculations.pdf", mime="application/pdf", type="primary")
        st.download_button("Excel culvert schedule", report.schedule_excel(ss.results, ss.project, ss.relief),
                           file_name="culvert_schedule.xlsx")
        st.download_button("CSV culvert schedule", report.schedule_dataframe(ss.results).to_csv(index=False),
                           file_name="culvert_schedule.csv", mime="text/csv")

# --------------------------------------------------------------------------- data
with tab_data:
    st.markdown("Design values come from editable files in the data folder. Replace provisional values with "
                "DFR/GHA manual figures and GMet records; the app picks them up on restart.")
    st.subheader("Load GMet rainfall data for this session")
    a, b = st.columns(2)
    with a:
        f = st.file_uploader("GMet IDF table CSV: station, lat, lon, return_period, duration_min, intensity_mm_h",
                             type="csv", key="idf_upl")
        if f is not None and st.button("Fit and use IDF table"):
            try:
                new = idf.stations_from_idf_table(pd.read_csv(f))
                ss.idf_extra = pd.concat([new, ss.idf_extra]) if ss.idf_extra is not None else new
                st.success(f"Added {new.station.nunique()} stations")
                st.dataframe(new, hide_index=True)
            except Exception as exc:  # noqa: BLE001
                st.error(str(exc))
    with b:
        f = st.file_uploader("GMet daily maxima CSV: station, lat, lon, year, max_daily_mm", type="csv", key="daily_upl")
        if f is not None and st.button("Analyse daily maxima"):
            try:
                new = idf.stations_from_daily_maxima(pd.read_csv(f), daily_to_24h=CRIT["daily_to_24h_factor"],
                                                     exponent=CRIT["short_duration_exponent"])
                ss.idf_extra = pd.concat([new, ss.idf_extra]) if ss.idf_extra is not None else new
                st.success(f"Added {new.station.nunique()} stations")
                st.dataframe(new, hide_index=True)
            except Exception as exc:  # noqa: BLE001
                st.error(str(exc))
    with st.expander("IDF stations in use"):
        st.dataframe(design_data().idf_stations, hide_index=True, width="stretch")
    with st.expander("Runoff coefficients"):
        st.dataframe(DATA.runoff_coefficients, hide_index=True, width="stretch")
    with st.expander("WorldCover → land cover mapping"):
        st.dataframe(DATA.worldcover_map, hide_index=True, width="stretch")
    with st.expander("Standard culvert sizes"):
        st.dataframe(DATA.culvert_sizes, hide_index=True, width="stretch")
    with st.expander("HDS-5 inlet coefficients"):
        st.dataframe(DATA.inlet_coeffs, hide_index=True, width="stretch")
    with st.expander("Design criteria"):
        st.json(CRIT)
    with st.expander("TRRL parameters"):
        st.json(DATA.trrl)
    with st.expander("Outlet protection and low-water crossings"):
        st.json(DATA.outlet_fords or {})
