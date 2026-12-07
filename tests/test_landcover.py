import numpy as np
import pytest
from rasterio.transform import from_origin
from shapely.geometry import box

from culvert import landcover as lcm
from culvert.config import load_design_data
from culvert.runoff import composite_c

RES = 0.001  # degrees


@pytest.fixture(scope="module")
def data():
    return load_design_data()


def sampler(data, lc, clay=None, sand=None):
    tr = from_origin(-1.0, 7.0, RES, RES)
    soil = None
    if clay is not None:
        soil = (lcm.Raster(np.full(lc.shape, clay, "float32"), tr, -1.0),
                lcm.Raster(np.full(lc.shape, sand, "float32"), tr, -1.0))
    return lcm.LandUseSampler(None, data.worldcover_map, data.criteria["soil_groups"],
                              landcover=lcm.Raster(lc, tr, 0), soil=soil, use_soilgrids=False)


def test_fractions_from_classes(data):
    lc = np.full((100, 100), 10, dtype="uint8")   # tree cover
    lc[:, 60:] = 40                                # cropland on the right 40 %
    s = sampler(data, lc)
    r = s.sample(box(-1.0, 6.9, -0.9, 7.0))        # whole raster
    assert r.class_fractions["Forest / woodland"] == pytest.approx(0.6)
    assert r.class_fractions["Cultivated / farmland"] == pytest.approx(0.4)
    assert r.soil == "moderate" and "default" in r.source
    c, _ = composite_c(data.runoff_coefficients, r.parts, slope=0.02)  # flat
    assert c == pytest.approx(0.6 * 0.30 + 0.4 * 0.50)


def test_small_classes_dropped_and_renormalised(data):
    lc = np.full((100, 100), 10, dtype="uint8")
    lc[0, :50] = 50                                # 0.5 % built-up
    r = sampler(data, lc).sample(box(-1.0, 6.9, -0.9, 7.0))
    assert [p.land_cover for p in r.parts] == ["Forest / woodland"]
    assert sum(p.fraction for p in r.parts) == pytest.approx(1.0)


def test_polygon_subset(data):
    lc = np.full((100, 100), 30, dtype="uint8")
    lc[:50, :] = 10                                # north half forest
    r = sampler(data, lc).sample(box(-1.0, 6.95, -0.9, 7.0))   # north half only
    assert r.class_fractions == {"Forest / woodland": pytest.approx(1.0)}


@pytest.mark.parametrize("clay,sand,group", [(10, 80, "permeable"), (40, 20, "impermeable"),
                                             (25, 45, "moderate"), (20, 75, "moderate")])
def test_soil_group_from_texture(data, clay, sand, group):
    assert lcm.soil_group(clay, sand, data.criteria["soil_groups"]) == group
    lc = np.full((20, 20), 10, dtype="uint8")
    r = sampler(data, lc, clay, sand).sample(box(-1.0, 6.98, -0.98, 7.0))
    assert r.soil == group and r.parts[0].soil == group
