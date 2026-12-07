import numpy as np
import pytest
import rasterio
from pyproj import Transformer
from rasterio.transform import from_origin
from shapely.geometry import LineString
from shapely.ops import transform as shp_transform

from culvert import relief
from culvert.config import load_design_data
from culvert.design import inlet_from_data, sizes_from_data

RES, X0, Y0 = 10.0, 600_000.0, 700_000.0
COLS, ROWS = 220, 20
ROAD_Y = Y0 - 10.5 * RES


@pytest.fixture(scope="module")
def data():
    return load_design_data()


def make_dem(tmp_path, zfun, name):
    cols = np.arange(COLS)
    x = (cols + 0.5) * RES  # distance east of X0
    z = np.tile(zfun(x), (ROWS, 1))
    p = tmp_path / f"{name}.tif"
    with rasterio.open(p, "w", driver="GTiff", height=ROWS, width=COLS, count=1, dtype="float32",
                       crs="EPSG:32630", transform=from_origin(X0, Y0, RES, RES), nodata=-9999) as f:
        f.write(z.astype("float32"), 1)
    return p


def road_wgs(x_start=50.0, x_end=2150.0):
    line = LineString([(X0 + x_start, ROAD_Y), (X0 + x_end, ROAD_Y)])
    return shp_transform(Transformer.from_crs("EPSG:32630", "EPSG:4326", always_xy=True).transform, line)


def expected_spacing(q_per_m, grad, p):
    for L in np.arange(p["profile_step_m"], 1000, p["profile_step_m"]):
        st = relief.drain_state(q_per_m * L, grad, p)
        if relief._exceeds(st, p) or L > p["max_spacing_m"]:
            return L
    return None


def test_uniform_grade_spacing(tmp_path, data):
    p = data.criteria["relief"]
    dem = make_dem(tmp_path, lambda x: 100 + 0.04 * x, "grade")
    res = relief.plan_relief_culverts(road_wgs(), dem, "EPSG:32630", [], 150.0, data.criteria)
    q_per_m = p["strip_c"] * 150.0 * p["contributing_width_m"] / 3.6e6
    L = expected_spacing(q_per_m, 0.04, p)
    gaps = np.diff([c.chainage_m for c in res.culverts])
    assert len(res.culverts) >= 3
    # interior gaps match the hydraulic spacing within one profile step
    assert np.all(np.abs(gaps - L) <= p["profile_step_m"] + 1e-6)
    assert all(abs(c.gradient - 0.04) < 0.005 for c in res.culverts)


def test_steeper_grade_needs_closer_spacing(tmp_path, data):
    gentle = relief.plan_relief_culverts(road_wgs(), make_dem(tmp_path, lambda x: 100 + 0.02 * x, "g2"),
                                         "EPSG:32630", [], 150.0, data.criteria)
    steep = relief.plan_relief_culverts(road_wgs(), make_dem(tmp_path, lambda x: 100 + 0.08 * x, "g8"),
                                        "EPSG:32630", [], 150.0, data.criteria)
    assert len(steep.culverts) > len(gentle.culverts)


def test_sag_gets_a_culvert(tmp_path, data):
    dem = make_dem(tmp_path, lambda x: 100 + 0.01 * np.abs(x - 1100), "sag")
    res = relief.plan_relief_culverts(road_wgs(800, 1400), dem, "EPSG:32630", [], 100.0, data.criteria)
    sag = [c for c in res.culverts if "sag" in c.reason]
    assert len(sag) == 1
    assert sag[0].chainage_m == pytest.approx(300, abs=20)   # road starts at x = 800


def test_stream_crossing_replaces_sag_culvert(tmp_path, data):
    dem = make_dem(tmp_path, lambda x: 100 + 0.01 * np.abs(x - 1100), "sag2")
    res = relief.plan_relief_culverts(road_wgs(800, 1400), dem, "EPSG:32630", [300.0], 100.0, data.criteria)
    assert not any("sag" in c.reason for c in res.culverts)
    assert all(abs(c.chainage_m - 300) >= data.criteria["relief"]["skip_near_stream_m"] for c in res.culverts)


def test_relief_culverts_sized(tmp_path, data):
    dem = make_dem(tmp_path, lambda x: 100 + 0.04 * x, "grade2")
    res = relief.plan_relief_culverts(road_wgs(), dem, "EPSG:32630", [], 150.0, data.criteria)
    relief.size_relief_culverts(res, sizes_from_data(data), inlet_from_data(data, "pipe_sq_headwall"),
                                data.criteria)
    assert all(c.size.startswith("1 × Pipe 600") for c in res.culverts)


def test_steep_grade_becomes_lined_stretch(tmp_path, data):
    p = data.criteria["relief"]
    dem = make_dem(tmp_path, lambda x: 100 + 0.40 * x, "g40")
    res = relief.plan_relief_culverts(road_wgs(), dem, "EPSG:32630", [], 150.0, data.criteria)
    gaps = np.diff([c.chainage_m for c in res.culverts])
    assert np.all(gaps >= p["min_practical_spacing_m"] - p["profile_step_m"])
    assert res.lined_stretches and any("steep" in n for n in res.notes)
