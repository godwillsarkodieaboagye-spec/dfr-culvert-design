import math

import numpy as np
import pandas as pd
import pytest

from culvert import idf, rational, runoff, tc
from culvert.config import load_design_data


@pytest.fixture(scope="module")
def data():
    return load_design_data()


# ------------------------------------------------------------------ rational
def test_rational_hand_calc():
    # C 0.4, i 120 mm/h, A 0.5 km2 -> 0.4*120*0.5/3.6 = 6.667 m3/s
    assert rational.rational_peak_flow(0.4, 120, 0.5) == pytest.approx(6.6667, rel=1e-4)


def test_rational_rejects_bad_c():
    with pytest.raises(ValueError):
        rational.rational_peak_flow(1.2, 100, 1)


@pytest.mark.parametrize("area,expected", [(0.3, "rational"), (1.0, "rational"),
                                           (1.8, "both"), (2.5, "both"), (4.0, "trrl")])
def test_method_selection(data, area, expected):
    assert rational.method_for_area(area, data.criteria) == expected


# ------------------------------------------------------------------ Tc
def test_kirpich_hand_calc():
    # L 1000 m, S 0.02: 0.0195*1000^0.77*0.02^-0.385 = 0.0195*204.17*4.506 = 17.94 min
    assert tc.kirpich(1000, 0.02) == pytest.approx(17.94, abs=0.05)


def test_bransby_williams_hand_calc():
    # L 1 km, A 0.5 km2, S 0.02: 14.6*1*0.5^-0.1*0.02^-0.2 = 14.6*1.0718*2.1867 = 34.22
    assert tc.bransby_williams(1000, 0.02, 0.5) == pytest.approx(34.22, abs=0.05)


def test_tc_minimum_applied():
    t, note = tc.time_of_concentration(100, 0.1, 0.01, minimum_min=10)
    assert t == 10 and "minimum" in note


# ------------------------------------------------------------------ runoff C
def test_slope_class():
    assert runoff.slope_class(0.02) == "flat"
    assert runoff.slope_class(0.07) == "rolling"
    assert runoff.slope_class(0.2) == "hilly"


def test_composite_c(data):
    parts = [runoff.LandUsePart("Forest / woodland", "moderate", 0.6),
             runoff.LandUsePart("Cultivated / farmland", "moderate", 0.4)]
    c, rows = runoff.composite_c(data.runoff_coefficients, parts, slope=0.07)  # rolling
    assert c == pytest.approx(0.6 * 0.35 + 0.4 * 0.60)
    assert len(rows) == 2


def test_composite_c_fractions_must_sum(data):
    with pytest.raises(ValueError):
        runoff.composite_c(data.runoff_coefficients,
                           [runoff.LandUsePart("Forest / woodland", "moderate", 0.5)], 0.02)


def test_return_period_factor_capped(data):
    f = data.criteria["c_return_period_factor"]
    assert runoff.adjust_for_return_period(0.5, 10, f) == (0.5, 1.0)
    assert runoff.adjust_for_return_period(0.5, 50, f)[0] == pytest.approx(0.6)
    assert runoff.adjust_for_return_period(0.9, 100, f)[0] == 1.0


# ------------------------------------------------------------------ IDF
def test_fit_recovers_parameters():
    t = np.array(idf.STANDARD_DURATIONS_MIN, dtype=float)
    i = 1800 / (t + 12) ** 0.78
    a, b, n, err = idf.fit_idf(t, i)
    assert (a, b, n) == pytest.approx((1800, 12, 0.78), rel=1e-3)
    assert err < 1e-6


def test_station_curve_exact_and_interpolated(data):
    st = data.idf_stations
    c10 = idf.station_curve(st, "Kumasi", 10)
    assert c10.a == pytest.approx(2104.0)
    c20 = idf.station_curve(st, "Kumasi", 20)
    c25 = idf.station_curve(st, "Kumasi", 25)
    assert c10.a < c20.a < c25.a


def test_nearest_station(data):
    # A point just outside Kumasi
    i, desc, contrib = idf.design_intensity(data.idf_stations, 6.70, -1.62, 10, 30)
    assert "Kumasi" in desc
    assert i == pytest.approx(2104 / 40**0.8, rel=1e-6)


def test_idw_between_stations(data):
    i, desc, contrib = idf.design_intensity(data.idf_stations, 6.0, -1.0, 10, 30, method="idw")
    vals = [c["intensity_mm_h"] for c in contrib]
    assert min(vals) <= i <= max(vals)
    assert sum(c["weight"] for c in contrib) == pytest.approx(1.0, abs=0.01)


def test_idf_table_import():
    t = np.array([10, 20, 30, 60, 120, 360, 1440])
    rows = [{"station": "X", "lat": 6.0, "lon": -1.0, "return_period": T,
             "duration_min": d, "intensity_mm_h": k * 2000 / (d + 10) ** 0.8}
            for T, k in [(10, 1.0), (25, 1.15)] for d in t]
    out = idf.stations_from_idf_table(pd.DataFrame(rows))
    assert len(out) == 2
    assert out.loc[out.return_period == 10, "a"].iloc[0] == pytest.approx(2000, rel=1e-3)


def test_gumbel_quantile_hand_calc():
    x = np.array([80, 95, 110, 70, 130, 100, 90, 85, 120, 105, 75, 140])
    m, s = x.mean(), x.std(ddof=1)
    k10 = -(math.sqrt(6) / math.pi) * (0.5772 + math.log(math.log(10 / 9)))
    assert k10 == pytest.approx(1.3046, abs=1e-3)
    assert idf.gumbel_quantile(x, 10) == pytest.approx(m + k10 * s)


def test_daily_maxima_import():
    years = range(1990, 2015)
    rng = np.random.default_rng(1)
    df = pd.DataFrame({"station": "Y", "lat": 6.0, "lon": -1.0, "year": list(years),
                       "max_daily_mm": rng.gumbel(90, 20, len(years))})
    out = idf.stations_from_daily_maxima(df)
    assert set(out.return_period) == {2, 5, 10, 25, 50, 100}
    curves = out.sort_values("return_period")
    # intensity increases with return period
    i30 = [idf.IDFCurve(r.a, r.b, r.n, r.return_period).intensity(30) for r in curves.itertuples()]
    assert all(np.diff(i30) > 0)
    # 24-h intensity reproduces P24 / 24 within fit tolerance
    r10 = curves[curves.return_period == 10].iloc[0]
    p24 = 1.13 * idf.gumbel_quantile(df.max_daily_mm, 10)
    assert idf.IDFCurve(r10.a, r10.b, r10.n, 10).intensity(1440) == pytest.approx(p24 / 24, rel=0.05)
