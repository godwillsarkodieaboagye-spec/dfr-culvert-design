"""Rainfall intensity–duration–frequency (IDF).

Curve form used throughout:  i = a / (t + b)^n   (i in mm/h, t in minutes).

Three sources are supported:
1. Station parameter file (``data/idf_stations.csv``: a, b, n per station and return period).
2. A GMet IDF table (intensity for several durations and return periods) → fitted a, b, n.
3. GMet annual-maximum daily rainfall series → Gumbel frequency analysis → 24-h depth →
   short-duration depths by a ratio rule → fitted a, b, n.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
import pandas as pd
from scipy.optimize import curve_fit

STANDARD_DURATIONS_MIN = (10, 15, 20, 30, 45, 60, 90, 120, 180, 360, 720, 1440)
EULER_GAMMA = 0.5772


@dataclass(frozen=True)
class IDFCurve:
    a: float
    b: float
    n: float
    return_period: int
    station: str = ""
    source: str = ""

    def intensity(self, duration_min: float) -> float:
        if duration_min <= 0:
            raise ValueError("duration must be positive")
        return self.a / (duration_min + self.b) ** self.n


def _idf(t, a, b, n):
    return a / (t + b) ** n


def fit_idf(durations_min, intensities_mm_h) -> tuple[float, float, float, float]:
    """Least-squares fit of i = a/(t+b)^n in log space. Returns (a, b, n, max relative error)."""
    t = np.asarray(durations_min, dtype=float)
    i = np.asarray(intensities_mm_h, dtype=float)
    if len(t) < 3:
        raise ValueError("need at least 3 durations to fit a, b, n")

    def log_model(t, log_a, b, n):
        return log_a - n * np.log(t + b)

    p0 = (math.log(i[0] * (t[0] + 10) ** 0.8), 10.0, 0.8)
    (log_a, b, n), _ = curve_fit(
        log_model, t, np.log(i), p0=p0,
        bounds=([-np.inf, 0.0, 0.1], [np.inf, 120.0, 1.5]), maxfev=20000,
    )
    a = math.exp(log_a)
    err = float(np.max(np.abs(_idf(t, a, b, n) / i - 1.0)))
    return a, float(b), float(n), err


# --------------------------------------------------------------------------- station data
def haversine_km(lat1, lon1, lat2, lon2) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(h))


def station_distances(stations: pd.DataFrame, lat: float, lon: float) -> pd.DataFrame:
    s = stations.drop_duplicates("station")[["station", "lat", "lon", "source"]].copy()
    s["distance_km"] = [haversine_km(lat, lon, r.lat, r.lon) for r in s.itertuples()]
    return s.sort_values("distance_km").reset_index(drop=True)


def gumbel_variate(return_period: float) -> float:
    return -math.log(-math.log(1.0 - 1.0 / return_period))


def station_curve(stations: pd.DataFrame, station: str, return_period: int) -> IDFCurve:
    rows = stations[stations.station == station].sort_values("return_period")
    if rows.empty:
        raise KeyError(f"station {station!r} not in IDF data")
    exact = rows[rows.return_period == return_period]
    if not exact.empty:
        r = exact.iloc[0]
        return IDFCurve(r.a, r.b, r.n, return_period, station, str(r.source))
    # Interpolate a (with b, n from the nearest row) linearly in the Gumbel reduced variate.
    y = gumbel_variate(return_period)
    ys = np.array([gumbel_variate(t) for t in rows.return_period])
    a = float(np.interp(y, ys, rows.a, left=np.nan, right=np.nan))
    if math.isnan(a):  # extrapolate from the last two points
        k = (rows.a.iloc[-1] - rows.a.iloc[-2]) / (ys[-1] - ys[-2])
        a = float(rows.a.iloc[-1] + k * (y - ys[-1]))
    near = rows.iloc[int(np.argmin(np.abs(ys - y)))]
    return IDFCurve(a, near.b, near.n, return_period, station,
                    f"{near.source} (interpolated to {return_period}-yr)")


def design_intensity(
    stations: pd.DataFrame, lat: float, lon: float, return_period: int,
    duration_min: float, method: str = "nearest", max_stations: int = 3,
) -> tuple[float, str, list[dict]]:
    """Intensity at a site. method 'nearest' or 'idw' (inverse-distance² over nearest stations).

    Returns (intensity mm/h, description, per-station contributions).
    """
    near = station_distances(stations, lat, lon)
    use = near.head(1 if method == "nearest" else max_stations)
    contrib = []
    for r in use.itertuples():
        curve = station_curve(stations, r.station, return_period)
        contrib.append({"station": r.station, "distance_km": round(r.distance_km, 1),
                        "a": curve.a, "b": curve.b, "n": curve.n,
                        "intensity_mm_h": curve.intensity(duration_min), "source": curve.source})
    if method == "nearest" or contrib[0]["distance_km"] < 0.5:
        c = contrib[0]
        return c["intensity_mm_h"], f"{c['station']} station ({c['distance_km']} km)", contrib[:1]
    w = np.array([1.0 / c["distance_km"] ** 2 for c in contrib])
    w = w / w.sum()
    for c, wi in zip(contrib, w):
        c["weight"] = round(float(wi), 3)
    i = float(sum(c["intensity_mm_h"] * wi for c, wi in zip(contrib, w)))
    names = ", ".join(c["station"] for c in contrib)
    return i, f"inverse-distance blend of {names}", contrib


# --------------------------------------------------------------------------- imports
def stations_from_idf_table(table: pd.DataFrame, source: str = "GMet IDF table") -> pd.DataFrame:
    """Fit a, b, n per station and return period from a long table with columns
    station, lat, lon, return_period, duration_min, intensity_mm_h."""
    required = {"station", "lat", "lon", "return_period", "duration_min", "intensity_mm_h"}
    missing = required - set(table.columns)
    if missing:
        raise ValueError(f"IDF table missing columns: {sorted(missing)}")
    out = []
    for (st, T), g in table.groupby(["station", "return_period"]):
        g = g.sort_values("duration_min")
        a, b, n, err = fit_idf(g.duration_min, g.intensity_mm_h)
        out.append({"station": st, "lat": g.lat.iloc[0], "lon": g.lon.iloc[0],
                    "return_period": int(T), "a": round(a, 2), "b": round(b, 3),
                    "n": round(n, 4), "source": f"{source} (fit max error {err:.1%})"})
    return pd.DataFrame(out)


def gumbel_quantile(annual_maxima, return_period: float) -> float:
    """Gumbel (EV1) quantile by method of moments with Chow frequency factor."""
    x = np.asarray(annual_maxima, dtype=float)
    if len(x) < 10:
        raise ValueError("need at least 10 years of annual maxima for a frequency analysis")
    k = -(math.sqrt(6) / math.pi) * (EULER_GAMMA + math.log(math.log(return_period / (return_period - 1))))
    return float(x.mean() + k * x.std(ddof=1))


def stations_from_daily_maxima(
    series: pd.DataFrame, return_periods=(2, 5, 10, 25, 50, 100),
    daily_to_24h: float = 1.13, exponent: float = 1 / 3,
    source: str = "GMet daily maxima",
) -> pd.DataFrame:
    """Build IDF parameters from annual-maximum daily rainfall.

    ``series`` columns: station, lat, lon, year, max_daily_mm.
    P24 = daily_to_24h · Gumbel quantile;  P_t = P24 · (t/24h)^exponent;  i = P_t / t.
    """
    required = {"station", "lat", "lon", "year", "max_daily_mm"}
    missing = required - set(series.columns)
    if missing:
        raise ValueError(f"daily series missing columns: {sorted(missing)}")
    out = []
    for st, g in series.groupby("station"):
        for T in return_periods:
            p24 = daily_to_24h * gumbel_quantile(g.max_daily_mm, T)
            t = np.array(STANDARD_DURATIONS_MIN, dtype=float)
            depth = p24 * (t / 1440.0) ** exponent
            a, b, n, err = fit_idf(t, depth / (t / 60.0))
            out.append({"station": st, "lat": g.lat.iloc[0], "lon": g.lon.iloc[0],
                        "return_period": int(T), "a": round(a, 2), "b": round(b, 3),
                        "n": round(n, 4),
                        "source": f"{source}: {len(g)} yrs, Gumbel, P24={p24:.0f} mm, "
                                  f"t^{exponent:.3f} ratio (fit err {err:.1%})"})
    return pd.DataFrame(out)
