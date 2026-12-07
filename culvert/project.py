"""Save and open projects as a single JSON file (``.culvert.json``).

Everything needed to continue work is stored: the road, every crossing and catchment
(geometry included), manual crossings, land use, site inputs and settings. Design
results are not stored; they are recomputed in seconds from the inputs.
"""
from __future__ import annotations

import dataclasses
import json
from datetime import datetime

import numpy as np
import pandas as pd
from shapely.geometry import mapping, shape

from .catchment import CatchmentResult, Crossing, RoadDelineation

FORMAT = "dfr-culvert-project"
VERSION = 1


def _geom(g):
    return None if g is None else mapping(g)


def _shape(d):
    return None if d is None else shape(d)


def _default(o):
    if isinstance(o, (np.floating,)):
        return float(o)
    if isinstance(o, (np.integer,)):
        return int(o)
    if isinstance(o, np.bool_):
        return bool(o)
    if isinstance(o, np.ndarray):
        return o.tolist()
    if isinstance(o, tuple):
        return list(o)
    raise TypeError(f"cannot save {type(o).__name__}")


def _df(df: pd.DataFrame | None):
    if df is None:
        return None
    return json.loads(df.to_json(orient="records"))


def save_project(*, project: str, road_name: str, road=None, auto: RoadDelineation | None = None,
                 manual: list[dict] | None = None, landuse_default: pd.DataFrame | None = None,
                 landuse_by_id: dict[str, pd.DataFrame] | None = None,
                 landuse_source: dict[str, str] | None = None, params: pd.DataFrame | None = None,
                 settings: dict | None = None) -> str:
    doc = {
        "format": FORMAT, "version": VERSION, "saved": datetime.now().isoformat(timespec="seconds"),
        "project": project, "road_name": road_name, "road": _geom(road),
        "auto": None, "manual": [], "landuse_default": _df(landuse_default),
        "landuse_by_id": {k: _df(v) for k, v in (landuse_by_id or {}).items()},
        "landuse_source": landuse_source or {}, "params": _df(params), "settings": settings or {},
    }
    for m in manual or []:
        m = dict(m)
        if m.get("polygon") is not None:
            m["polygon"] = _geom(m["polygon"])
        doc["manual"].append(m)
    if auto is not None:
        cats = {}
        for cid, c in auto.catchments.items():
            d = {f.name: getattr(c, f.name) for f in dataclasses.fields(c)
                 if f.name not in ("polygon_wgs84", "flow_path_wgs84")}
            d["polygon_wgs84"] = _geom(c.polygon_wgs84)
            d["flow_path_wgs84"] = _geom(c.flow_path_wgs84)
            cats[cid] = d
        doc["auto"] = {
            "crossings": [dataclasses.asdict(c) for c in auto.crossings],
            "catchments": cats,
            "dem_source": auto.dem_source, "buffer_m": auto.buffer_m, "notes": auto.notes,
            "dem_path": auto.dem_path, "dem_crs": auto.dem_crs,
            "streams_wgs84": _geom(auto.streams_wgs84),
            "stream_threshold_ha": auto.stream_threshold_ha, "burn_depth_m": auto.burn_depth_m,
            "small_flag_ha": auto.small_flag_ha, "rational_limit_km2": auto.rational_limit_km2,
        }
    return json.dumps(doc, default=_default, indent=1)


def load_project(text: str | bytes) -> dict:
    doc = json.loads(text)
    if doc.get("format") != FORMAT:
        raise ValueError("not a DFR culvert project file")
    if doc.get("version", 0) > VERSION:
        raise ValueError(f"project saved by a newer version of the app (format {doc['version']})")
    out = {
        "project": doc.get("project", ""), "road_name": doc.get("road_name", ""),
        "road": _shape(doc.get("road")), "auto": None, "manual": [],
        "landuse_default": pd.DataFrame(doc["landuse_default"]) if doc.get("landuse_default") else None,
        "landuse_by_id": {k: pd.DataFrame(v) for k, v in (doc.get("landuse_by_id") or {}).items()},
        "landuse_source": doc.get("landuse_source", {}),
        "params": pd.DataFrame(doc["params"]) if doc.get("params") else None,
        "settings": doc.get("settings", {}), "saved": doc.get("saved"),
    }
    for m in doc.get("manual", []):
        if m.get("polygon") is not None:
            m["polygon"] = _shape(m["polygon"])
        out["manual"].append(m)
    a = doc.get("auto")
    if a:
        crossings = [Crossing(**c) for c in a["crossings"]]
        cats = {}
        for cid, c in a["catchments"].items():
            c = dict(c)
            c["polygon_wgs84"] = _shape(c["polygon_wgs84"])
            c["flow_path_wgs84"] = _shape(c["flow_path_wgs84"])
            cats[cid] = CatchmentResult(**c)
        out["auto"] = RoadDelineation(
            crossings, cats, a["dem_source"], a["buffer_m"], a["notes"], None, a.get("dem_path", ""),
            a.get("dem_crs", ""), _shape(a.get("streams_wgs84")), a.get("stream_threshold_ha", 5.0),
            a.get("burn_depth_m", 5.0), a.get("small_flag_ha", 5.0), a.get("rational_limit_km2", 2.5))
    return out
