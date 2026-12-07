import math

import pytest

from culvert import fords, hydraulics as hy, outlet
from culvert.config import load_design_data
from culvert.design import CrossingInput, design_crossing, inlet_from_data, sizes_from_data
from culvert.runoff import LandUsePart

PIPE_SQ = hy.InletCoeffs("pipe_sq_headwall", "pipe", 1, 0.0098, 2.0, 0.0398, 0.67, 0.5, -0.5, True)


@pytest.fixture(scope="module")
def data():
    return load_design_data()


def _inp(**kw):
    base = dict(crossing_id="C01", lat=6.70, lon=-1.62, area_km2=0.4, flow_length_m=900,
                slope_85_10=0.02, mean_slope=0.06,
                land_use=[LandUsePart("Forest / woodland", "moderate", 1.0)],
                barrel_length_m=12, barrel_slope=0.01, fill_height_m=3.0)
    base.update(kw)
    return CrossingInput(**base)


# ------------------------------------------------------------------ blockage
def test_blockage_equals_scaled_flow():
    b = hy.Barrel("circular", 0.9, 0.9)
    blocked = hy.analyse_barrel(b, 1.0, 12, 0.01, PIPE_SQ, 0.0, blockage=0.2)
    clear = hy.analyse_barrel(b, 1.0 / 0.8, 12, 0.01, PIPE_SQ, 0.0)
    assert blocked.hw == pytest.approx(clear.hw)
    assert blocked.q_barrel == 1.0  # reported flow is the real flow


def test_blockage_never_gives_smaller_culvert(data):
    clear = design_crossing(_inp(blockage_percent=0), data)
    blocked = design_crossing(_inp(blockage_percent=30), data)
    assert blocked.recommended.opening_area >= clear.recommended.opening_area


# ------------------------------------------------------------------ existing culverts
def test_capacity_at_headwater_inverts_headwater():
    b = hy.Barrel("circular", 0.9, 0.9)
    q = hy.capacity_at_headwater(b, 1.08, 12, 0.01, PIPE_SQ, 0.0)
    assert hy.analyse_barrel(b, q, 12, 0.01, PIPE_SQ, 0.0).hw == pytest.approx(1.08, abs=1e-3)


def test_existing_small_pipe_inadequate(data):
    r = design_crossing(_inp(existing={"shape": "circular", "span": 0.6, "rise": 0.6, "barrels": 1}), data)
    e = r.existing_check
    assert e is not None and not e.adequate
    assert e.capacity_q < e.design_q
    assert any("INADEQUATE" in w for w in r.warnings)


def test_existing_big_box_adequate(data):
    r = design_crossing(_inp(existing={"shape": "box", "span": 3.0, "rise": 2.0, "barrels": 1},
                             fill_height_m=4.0), data)
    assert r.existing_check.adequate and r.existing_check.capacity_ratio > 1


# ------------------------------------------------------------------ outlet protection
def test_riprap_d50_hand_calc(data):
    # 900 mm pipe, Q 2.0 m3/s, TW 0.5 m: Q* = 2/(3.1321*0.9^2.5) = 0.8306
    # D50 = 0.2*0.9*0.8306^(4/3)*(0.9/0.5) = 0.2524 m -> Class 4 (0.35), L = 6D = 5.4 m
    a = outlet.riprap_apron(2.0, "circular", 0.9, 0.9, 1, 0.5, data.outlet_fords)
    assert a.d50_required_m == pytest.approx(0.2524, abs=0.002)
    assert a.riprap_class == "Class 4" and a.length_m == pytest.approx(5.4)
    assert a.thickness_m == pytest.approx(2.2 * 0.35)


def test_riprap_uses_minimum_tailwater(data):
    a = outlet.riprap_apron(1.0, "circular", 0.9, 0.9, 1, 0.0, data.outlet_fords)
    assert a.tailwater_used_m == pytest.approx(0.36)


def test_riprap_too_large_needs_dissipator(data):
    a = outlet.riprap_apron(15.0, "circular", 0.9, 0.9, 1, 0.1, data.outlet_fords)
    assert a.riprap_class is None and "energy dissipator" in a.summary()


def test_design_adds_apron_when_velocity_high(data):
    r = design_crossing(_inp(area_km2=1.0, barrel_slope=0.03), data)
    assert r.recommended and not r.recommended.passes_velocity
    assert r.outlet_protection is not None


# ------------------------------------------------------------------ low-water crossings
def test_drift_weir_length(data):
    d = fords.drift(20.0, data.outlet_fords)
    # L = Q/(1.7*0.3^1.5) = 20/0.27934 = 71.6 m
    assert d.length_m == pytest.approx(71.6, abs=0.2)
    assert 1.7 * d.length_m * d.depth_m**1.5 == pytest.approx(20.0)


def test_vented_ford_passes_vent_flow(data):
    sizes = sizes_from_data(data)
    k = inlet_from_data(data, "pipe_sq_headwall")
    v = fords.vented_ford(30.0, 4.0, sizes, k, 0.01, data.criteria, data.outlet_fords)
    assert v is not None
    assert v.vent_capacity_m3_s >= 4.0
    assert v.overtop_depth_m <= data.outlet_fords["low_water_crossings"]["vent_max_overtop_depth_m"] + 1e-9
    assert v.vent_capacity_m3_s + v.overflow_m3_s == pytest.approx(30.0)


def test_low_water_options_offered_for_large_flow(data):
    r = design_crossing(_inp(area_km2=2.0, flow_length_m=2000, fill_height_m=2.0), data)
    assert r.drift is not None and r.vented_ford is not None
