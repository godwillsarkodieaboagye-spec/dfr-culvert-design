import math

import pytest

from culvert import hydraulics as h
from culvert.config import load_design_data

BOX_WING = h.InletCoeffs("box_wing_30_75", "box", 1, 0.026, 1.0, 0.0347, 0.81, 0.4, -0.5)
PIPE_SQ = h.InletCoeffs("pipe_sq_headwall", "pipe", 1, 0.0098, 2.0, 0.0398, 0.67, 0.5, -0.5, True)


def test_rect_critical_depth():
    b = h.Barrel("box", 2.0, 2.0)
    q = 5.0
    assert h.critical_depth(b, q) == pytest.approx((2.5**2 / 9.81) ** (1 / 3), rel=1e-6)


def test_circular_critical_depth_satisfies_froude_1():
    b = h.Barrel("circular", 0.9, 0.9)
    q = 0.8
    dc = h.critical_depth(b, q)
    a, t, _ = b.section(dc)
    assert q * q * t / (9.81 * a**3) == pytest.approx(1.0, rel=1e-6)


def test_circular_section_half_full():
    b = h.Barrel("circular", 1.0, 1.0)
    a, t, p = b.section(0.5)
    assert a == pytest.approx(math.pi / 8)
    assert t == pytest.approx(1.0)
    assert p == pytest.approx(math.pi / 2)


def test_normal_depth_manning_box():
    b = h.Barrel("box", 2.0, 2.0, 0.013)
    yn = h.normal_depth(b, 4.0, 0.005)
    a, _, p = b.section(yn)
    assert a * (a / p) ** (2 / 3) * math.sqrt(0.005) / 0.013 == pytest.approx(4.0, rel=1e-6)


def test_inlet_control_unsubmerged_box_hand_calc():
    # 2 m x 2 m box, Q = 10 m3/s, S = 0.01
    # X = 1.811*10/(4*sqrt(2)) = 3.2014  (unsubmerged)
    # dc = (5^2/9.81)^(1/3) = 1.3659, Hc = 1.5 dc = 2.0489
    # HW/D = 2.0489/2 + 0.026*3.2014 - 0.005 = 1.10268  -> HW = 2.2054 m
    b = h.Barrel("box", 2.0, 2.0)
    hw, regime = h.inlet_control_hw(b, 10.0, 0.01, BOX_WING)
    assert regime == "unsubmerged"
    assert hw == pytest.approx(2.2054, abs=0.002)


def test_inlet_control_submerged_pipe_hand_calc():
    # 900 mm pipe, Q = 3 m3/s, S = 0.01: X = 1.811*3/(0.63617*0.94868) = 9.0021
    # HW/D = 0.0398*9.0021^2 + 0.67 - 0.005 = 3.8903 -> HW = 3.501 m
    b = h.Barrel("circular", 0.9, 0.9)
    hw, regime = h.inlet_control_hw(b, 3.0, 0.01, PIPE_SQ)
    assert regime == "submerged"
    assert hw == pytest.approx(3.501, abs=0.003)


def test_ku_reproduces_us_customary_units():
    # Same culvert in US units: 3 ft pipe, 60 cfs; X_us = Q/(A D^0.5) must equal Ku * X_si
    d_ft, q_cfs = 3.0, 60.0
    x_us = q_cfs / (math.pi * d_ft**2 / 4 * math.sqrt(d_ft))
    d_m, q_m3 = d_ft * 0.3048, q_cfs * 0.0283168
    x_si = q_m3 / (math.pi * d_m**2 / 4 * math.sqrt(d_m))
    assert h.KU_INLET_SI * x_si == pytest.approx(x_us, rel=1e-3)


def test_transition_is_between_regimes():
    b = h.Barrel("circular", 1.2, 1.2)
    a = b.full_area()
    q = 3.75 * a * math.sqrt(1.2) / h.KU_INLET_SI  # X = 3.75
    hw, regime = h.inlet_control_hw(b, q, 0.0, PIPE_SQ)
    assert regime == "transition"
    assert 0.5 < hw / 1.2 < 2.0


def test_outlet_control_hand_calc():
    # 900 mm concrete pipe, Q 1.5, L 12 m, S 0.01, ke 0.5, TW 0
    b = h.Barrel("circular", 0.9, 0.9, 0.013)
    a = math.pi * 0.81 / 4
    r = 0.9 / 4
    v = 1.5 / a
    loss = (1 + 0.5 + 19.63 * 0.013**2 * 12 / r**1.33) * v * v / 19.62
    dc = h.critical_depth(b, 1.5)
    expected = loss + (dc + 0.9) / 2 - 12 * 0.01
    hw, hl = h.outlet_control_hw(b, 1.5, 12, 0.01, 0.5, 0.0)
    assert hl == pytest.approx(loss, rel=1e-3)
    assert hw == pytest.approx(expected, rel=1e-3)


def test_tailwater_controls_ho():
    b = h.Barrel("circular", 0.9, 0.9)
    hw_low, _ = h.outlet_control_hw(b, 1.0, 12, 0.01, 0.5, 0.0)
    hw_high, _ = h.outlet_control_hw(b, 1.0, 12, 0.01, 0.5, 1.5)
    assert hw_high > hw_low


def test_trapezoid_normal_depth():
    y = h.trapezoid_normal_depth(2.0, 1.0, 1.5, 0.035, 0.01)
    a = (1 + 1.5 * y) * y
    p = 1 + 2 * y * math.sqrt(1 + 1.5**2)
    assert a * (a / p) ** (2 / 3) * 0.1 / 0.035 == pytest.approx(2.0, rel=1e-6)


# ------------------------------------------------------------------ sizing loop
def _setup():
    d = load_design_data()
    sizes = [h.CulvertSize(r.name, r.shape, r.material, r.span_m, r.rise_m, r.wall_m)
             for r in d.culvert_sizes.itertuples()]
    rows = d.inlet_coeffs.set_index("inlet_id")
    def mk(i):
        r = rows.loc[i]
        return h.InletCoeffs(i, r.description, int(r.form), r.K, r.M, r.c, r.Y, r.ke,
                             r.slope_coeff, bool(r.verified))
    return d, sizes, {"circular": mk("pipe_sq_headwall"), "box": mk("box_wing_30_75")}


def test_sizing_small_flow_picks_single_600_pipe():
    d, sizes, inlets = _setup()
    site = h.SiteHydraulics(design_q=0.3, length=10, slope=0.01, fill_height=2.0)
    rec, opts = h.size_culvert(site, sizes, inlets, d.criteria)
    assert rec is not None and rec.label() == "1 × Pipe 600"
    assert rec.result.hw <= rec.allowable_hw


def test_sizing_grows_with_flow():
    d, sizes, inlets = _setup()
    areas = []
    for q in (0.5, 2.0, 6.0, 15.0):
        site = h.SiteHydraulics(design_q=q, length=12, slope=0.01, fill_height=4.5)
        rec, _ = h.size_culvert(site, sizes, inlets, d.criteria)
        assert rec is not None, q
        areas.append(rec.opening_area)
    assert areas == sorted(areas)


def test_sizing_insufficient_fill_rejects_all():
    d, sizes, inlets = _setup()
    site = h.SiteHydraulics(design_q=40.0, length=12, slope=0.01, fill_height=1.0)
    rec, opts = h.size_culvert(site, sizes, inlets, d.criteria)
    assert rec is None
    assert all(not o.acceptable for o in opts)


def test_recommended_meets_every_criterion():
    d, sizes, inlets = _setup()
    site = h.SiteHydraulics(design_q=5.0, length=12, slope=0.005, fill_height=3.5, tailwater=0.4)
    rec, _ = h.size_culvert(site, sizes, inlets, d.criteria)
    c = d.criteria
    assert rec.result.hw <= c["max_hw_over_d"] * rec.size.rise + 1e-9
    assert rec.result.hw <= site.fill_height - c["freeboard_m"] + 1e-9
    assert rec.cover >= c["min_cover_m"] - 1e-9
