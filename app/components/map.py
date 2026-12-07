"""Folium map of the road, crossings, catchments and flow paths.

The map is split in two so it does not reload when the user interacts with it:

* ``build_map``: the base map (tiles, road, relief culverts). Its content only changes
  when a new road is loaded or relief culverts are planned, so streamlit-folium keeps
  the same map and the user's pan/zoom is preserved across reruns.
* ``build_overlay``: everything that changes while editing (catchments, crossings,
  manual points, the selection and the clicked point). It is passed as
  ``feature_group_to_add``, which streamlit-folium swaps in without re-creating the map.
"""
from __future__ import annotations

import re

import folium
from folium.plugins import Fullscreen
from shapely.geometry import mapping

FLAG_COLOURS = {"ok": "#2563eb", "warn": "#d97706", "bad": "#dc2626"}
GHANA_CENTER, GHANA_ZOOM = (7.95, -1.03), 7
VENDOR = "/app/static/vendor"  # needs server.enableStaticServing (set by the launcher and .streamlit/config.toml)


def crossing_status(flags: list[str]) -> str:
    if any(f.startswith(("UNSTABLE", "EDGE")) for f in flags):
        return "bad"
    if any(f.startswith(("UNCERTAIN", "Small")) for f in flags):
        return "warn"
    return "ok"


def crossing_id_from_tooltip(tooltip: str | None) -> str | None:
    """Tooltips start with the crossing id ('C03 @ ch 718 m', 'C03: 0.058 km²')."""
    if not tooltip:
        return None
    return re.split(r"[\s:]", tooltip.strip(), maxsplit=1)[0] or None



def build_map(road=None, relief=None) -> folium.Map:
    """Base map: tiles, road and relief culverts. Only changes when a new road is loaded
    or relief culverts are planned, so the user's view is kept while editing crossings."""
    m = folium.Map(location=GHANA_CENTER, zoom_start=GHANA_ZOOM, tiles=None, control_scale=True, max_zoom=20)
    # Map scripts come from the app itself (app/static/vendor, served at /app/static), not
    # from internet CDNs, so the map loads offline and where CDNs are blocked. jQuery,
    # Bootstrap and the awesome-markers/font-awesome assets folium adds by default are
    # not used by this app and are left out.
    m.default_js = [("leaflet", f"{VENDOR}/leaflet/leaflet.js")]
    m.default_css = [("leaflet_css", f"{VENDOR}/leaflet/leaflet.css")]
    fs = Fullscreen(position="topleft", title="Full screen", title_cancel="Exit full screen")
    fs.default_js = [("Control.FullScreen.js", f"{VENDOR}/leaflet.fullscreen/Control.FullScreen.js")]
    fs.default_css = [("Control.FullScreen.css", f"{VENDOR}/leaflet.fullscreen/Control.FullScreen.css")]
    fs.add_to(m)
    # max_native_zoom: beyond the zoom a tile server actually has, Leaflet enlarges the last
    # available tiles instead of showing the server's "map data not yet available" tiles
    # (Esri imagery over rural Ghana stops at zoom 17).
    folium.TileLayer("OpenStreetMap", name="Street map", max_native_zoom=19, max_zoom=20).add_to(m)
    folium.TileLayer(
        tiles="https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}",
        attr="Esri World Imagery", name="Satellite", max_native_zoom=17, max_zoom=20).add_to(m)
    folium.TileLayer(
        tiles="https://{s}.tile.opentopomap.org/{z}/{x}/{y}.png",
        attr="OpenTopoMap (CC-BY-SA)", name="Topographic", max_native_zoom=17, max_zoom=20).add_to(m)
    if road is not None:
        folium.GeoJson(mapping(road), name="Road alignment",
                       style_function=lambda _: {"color": "#111827", "weight": 4}).add_to(m)
        w, s_, e, n = road.bounds
        pad = max(e - w, n - s_) * 0.15 + 0.005
        m.fit_bounds([[s_ - pad, w - pad], [n + pad, e + pad]])
    if relief:
        fg = folium.FeatureGroup(name="Relief culverts")
        for r in relief:
            lined = any("lined" in n for n in r.notes)
            colour = "#f97316" if lined else "#10b981"
            folium.Marker((r.lat, r.lon), tooltip=f"{r.relief_id} relief @ ch {r.chainage_m:.0f} m: {r.reason}, "
                                                  f"{r.size}",
                          icon=folium.DivIcon(icon_size=(10, 10), icon_anchor=(5, 5), html=(
                              f'<div style="width:9px;height:9px;background:{colour};border:1px solid #065f46;'
                              f'transform:rotate(45deg)"></div>'))).add_to(fg)
        fg.add_to(m)
    return m  # the layer control is passed to st_folium separately (needed with an overlay)


def build_overlay(crossings=None, catchments=None, selected=None, manual: list[dict] | None = None,
                  click: tuple[float, float] | None = None, place: dict | None = None) -> folium.FeatureGroup:
    """Everything that changes while editing: catchments, crossings, manual points, the
    selection highlight and the clicked point. Swapped in without reloading the map.

    selected: (crossing_id, lat, lon, catchment or None) to highlight.
    """
    fg = folium.FeatureGroup(name="Crossings")
    for cid, cat in (catchments or {}).items():
        col = FLAG_COLOURS[crossing_status(cat.flags)]
        folium.GeoJson(mapping(cat.polygon_wgs84),
                       style_function=lambda _, c=col: {"color": c, "weight": 1.5, "fillOpacity": 0.12},
                       tooltip=f"{cid}: {cat.area_km2:.3f} km²").add_to(fg)
        folium.GeoJson(mapping(cat.flow_path_wgs84),
                       style_function=lambda _: {"color": "#0891b2", "weight": 2, "dashArray": "4 4"},
                       tooltip=f"{cid} longest flow path {cat.flow_length_m:.0f} m").add_to(fg)
    for c in crossings or []:
        flags = catchments[c.crossing_id].flags if catchments and c.crossing_id in catchments else []
        col = FLAG_COLOURS[crossing_status(flags)]
        folium.CircleMarker((c.lat, c.lon), radius=6, color="white", weight=2, fill=True,
                            fill_color=col, fill_opacity=1,
                            tooltip=f"{c.crossing_id} @ ch {c.chainage_m:.0f} m").add_to(fg)
        folium.map.Marker((c.lat, c.lon), icon=folium.DivIcon(
            html=f'<div style="font:600 11px sans-serif;color:#111;transform:translate(9px,-18px);'
                 f'text-shadow:0 0 3px #fff">{c.crossing_id}</div>')).add_to(fg)
    for r in manual or []:
        if r.get("polygon") is not None:
            folium.GeoJson(mapping(r["polygon"]),
                           style_function=lambda _: {"color": "#16a34a", "weight": 1.5, "fillOpacity": 0.1},
                           tooltip=f"{r['id']}: {r['area_km2']:.3f} km²").add_to(fg)
        folium.CircleMarker((r["lat"], r["lon"]), radius=7, color="white", weight=2, fill=True,
                            fill_color="#16a34a", fill_opacity=1,
                            tooltip=f"{r['id']} (manual): {r['area_km2']:.3f} km²").add_to(fg)
    if selected:
        cid, lat, lon, cat = selected
        if cat is not None:
            folium.GeoJson(mapping(cat.polygon_wgs84),
                           style_function=lambda _: {"color": "#7c3aed", "weight": 3, "fillOpacity": 0.05},
                           tooltip=f"{cid}: {cat.area_km2:.3f} km²").add_to(fg)
        folium.CircleMarker((lat, lon), radius=11, color="#7c3aed", weight=3, fill=False,
                            tooltip=f"{cid} (selected)").add_to(fg)
    if place:
        folium.Marker((place["lat"], place["lon"]), tooltip=f"Search: {place['name']}",
                      icon=folium.DivIcon(icon_size=(160, 24), icon_anchor=(8, 8), html=(
                          '<div style="display:flex;align-items:center;gap:4px;font:600 12px sans-serif;'
                          'color:#9a3412;text-shadow:0 0 3px #fff,0 0 3px #fff">'
                          '<span style="width:14px;height:14px;border-radius:50%;background:#f97316;'
                          'border:2px solid #fff;box-shadow:0 0 0 1px #9a3412;flex:none"></span>'
                          f'{place["name"].split(",")[0]}</div>'))).add_to(fg)
    if click:
        folium.CircleMarker(click, radius=6, color="#111827", weight=2, fill=True, fill_color="#facc15",
                            fill_opacity=1, tooltip="Clicked point").add_to(fg)
    return fg
