import pytest

from culvert import report, trrl
from culvert.config import load_design_data
from culvert.design import CrossingInput, design_crossing
from culvert.runoff import LandUsePart


@pytest.fixture(scope="module")
def data():
    return load_design_data()


def _inp(**kw):
    base = dict(crossing_id="C01", lat=6.70, lon=-1.62, area_km2=0.4, flow_length_m=900,
                slope_85_10=0.02, mean_slope=0.06,
                land_use=[LandUsePart("Forest / woodland", "moderate", 0.5),
                          LandUsePart("Cultivated / farmland", "moderate", 0.5)],
                barrel_length_m=12, barrel_slope=0.01, fill_height_m=3.0)
    base.update(kw)
    return CrossingInput(**base)


# ------------------------------------------------------------------ TRRL
def test_trrl_volume_balance(data):
    """Q·TB/F over the base time must equal the runoff volume CA(P−Y)A."""
    r = trrl.trrl_peak_flow(10.0, 120.0, 5000, 0.01, "Gently rolling, moderate soils",
                            "Wet (forest zone)", "Mixed farmland / bush", data.trrl)
    volume_m3 = r.ca * (r.p_mm - r.y_mm) / 1000 * 10.0 * 1e6
    assert r.q * r.tb_h * 3600 / r.f == pytest.approx(volume_m3, rel=1e-6)
    assert r.tb_h == pytest.approx(r.tp_h + 2.3 * r.k_h + r.ta_h)
    assert any("UNVERIFIED" in w for w in r.warnings)


def test_trrl_converges_ta(data):
    r = trrl.trrl_peak_flow(10.0, 120.0, 5000, 0.01, "Gently rolling, moderate soils",
                            "Wet (forest zone)", "Mixed farmland / bush", data.trrl)
    ta = data.trrl["ta_coefficient"] * 5.0 / (r.q**0.25 * 0.01**0.5)
    assert r.ta_h == pytest.approx(ta, rel=1e-4)


# ------------------------------------------------------------------ full chain
def test_design_small_catchment_rational(data):
    r = design_crossing(_inp(), data)
    assert r.method == "rational"
    pipe = r.flows["pipe"]
    d = pipe.detail["rational"]
    assert pipe.q == pytest.approx(d["c"] * d["intensity_mm_h"] * 0.4 / 3.6)
    assert d["intensity_mm_h"] == pytest.approx(d["intensity_raw_mm_h"] * 1.10)
    assert r.flows["box"].q > pipe.q and r.flows["check"].q > r.flows["box"].q
    assert r.recommended is not None
    assert any("ILLUSTRATIVE" in w for w in r.warnings)


def test_design_both_methods_takes_larger(data):
    r = design_crossing(_inp(area_km2=1.8, flow_length_m=2500), data)
    assert r.method == "both"
    d = r.flows["pipe"].detail
    assert r.flows["pipe"].q == pytest.approx(max(d["rational"]["q"], d["trrl"]["q"]))


def test_design_large_catchment_trrl(data):
    r = design_crossing(_inp(area_km2=12, flow_length_m=6000, slope_85_10=0.008, fill_height_m=5), data)
    assert r.method == "trrl"
    assert "rational" not in r.flows["pipe"].detail


def test_pipes_only(data):
    r = design_crossing(_inp(shapes=("circular",)), data)
    assert all(o.size.shape == "circular" for o in r.options)


def test_reports_generate(data):
    rs = [design_crossing(_inp(crossing_id=f"C0{i}", area_km2=a), data)
          for i, a in enumerate((0.2, 1.5, 6.0), 1)]
    pdf = report.calc_sheets_pdf(rs, "Test project", "Test road")
    assert pdf[:4] == b"%PDF" and len(pdf) > 5000
    xlsx = report.schedule_excel(rs, "Test project")
    assert xlsx[:2] == b"PK"
    df = report.schedule_dataframe(rs)
    assert list(df.Crossing) == ["C01", "C02", "C03"]


def test_pdf_without_warnings(data):
    import io
    import re
    PdfReader = pytest.importorskip("pypdf").PdfReader

    rs = [design_crossing(_inp(crossing_id="C01", area_km2=0.2,
                               existing={"shape": "circular", "span": 0.6, "rise": 0.6, "barrels": 1}), data)]
    def text(pdf):
        return " ".join(pg.extract_text() for pg in PdfReader(io.BytesIO(pdf)).pages)
    full = text(report.calc_sheets_pdf(rs, "P", "R", include_warnings=True))
    clean = text(report.calc_sheets_pdf(rs, "P", "R", include_warnings=False))
    assert "Warnings" in full and re.search(r"PROVISIONAL|ILLUSTRATIVE", full)
    assert "Warnings" not in clean
    assert not re.search(r"PROVISIONAL|ILLUSTRATIVE|UNVERIFIED|unverified", clean)
    assert "INADEQUATE" in clean          # design results are never hidden


@pytest.mark.parametrize("msg,kind", [
    ("Streams burned into DEM (11 cells, 5.0 m).", "info"),
    ("merged with upstream crossing at chainage 895 m (same channel)", "info"),
    ("Design criteria are PROVISIONAL defaults: confirm against the DFR manual.", "data"),
    ("TRRL coefficients UNVERIFIED: check data/trrl_parameters.yaml", "data"),
    ("UNCERTAIN: 21% of the catchment lies in filled depressions", "design"),
    ("Existing culvert 1 × Pipe 600 is INADEQUATE (20% of design flow): replace or supplement.", "design"),
])
def test_message_kind(msg, kind):
    from culvert.design import message_kind
    assert message_kind(msg) == kind
