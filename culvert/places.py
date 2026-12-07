"""Find towns and places for the map search.

Searches the built-in list of Ghana towns (``data/ghana_towns.csv``, approximate
coordinates, works offline) first, then OpenStreetMap's Nominatim service limited to
Ghana for anything else (needs internet).
"""
from __future__ import annotations

import pandas as pd

from .config import data_dir

NOMINATIM = "https://nominatim.openstreetmap.org/search"
USER_AGENT = "DFR-Culvert-Design/0.1 (culvert design tool)"


def local_towns() -> pd.DataFrame:
    p = data_dir() / "ghana_towns.csv"
    return pd.read_csv(p) if p.exists() else pd.DataFrame(columns=["town", "region", "lat", "lon"])


def search_places(query: str, online: bool = True, limit: int = 8) -> tuple[list[dict], str | None]:
    """Return (places, note). Each place: {name, lat, lon, source}."""
    q = query.strip()
    if not q:
        return [], None
    towns = local_towns()
    hit = towns[towns.town.str.contains(q, case=False, regex=False)]
    out = [{"name": f"{r.town} ({r.region} Region)", "lat": float(r.lat), "lon": float(r.lon),
            "source": "built-in list"} for r in hit.itertuples()]
    note = None
    if online and len(out) < limit:
        try:
            import requests
            r = requests.get(NOMINATIM, params={"q": q, "format": "jsonv2", "countrycodes": "gh",
                                                "limit": limit}, headers={"User-Agent": USER_AGENT},
                             timeout=10)
            r.raise_for_status()
            seen = {(round(p["lat"], 3), round(p["lon"], 3)) for p in out}
            for p in r.json():
                lat, lon = float(p["lat"]), float(p["lon"])
                if (round(lat, 3), round(lon, 3)) in seen:
                    continue
                out.append({"name": p.get("display_name", q), "lat": lat, "lon": lon,
                            "source": "OpenStreetMap"})
        except Exception as exc:  # noqa: BLE001
            note = f"Online search unavailable ({type(exc).__name__}); showing built-in towns only."
    return out[:limit], note
