import pandas as pd
import pytest
from shapely.geometry import LineString, Polygon

from culvert import project
from culvert.catchment import CatchmentResult, Crossing, RoadDelineation


def sample_auto():
    poly = Polygon([(-0.78, 6.62), (-0.77, 6.62), (-0.77, 6.63), (-0.78, 6.62)])
    cat = CatchmentResult(-0.775, 6.621, 0.123, 456.0, 0.0345, 0.08, 120.0, 160.0, poly,
                          LineString([(-0.775, 6.629), (-0.775, 6.621)]), "Copernicus", ["Small catchment"])
    cr = Crossing("C01", 718.2, 600000.0, 700000.0, 10, 20, 137, -0.775, 6.621, ["note"])
    return RoadDelineation([cr], {"C01": cat}, "Copernicus", 3000.0, ["n1"], None, "/tmp/dem.tif",
                           "EPSG:32630", None, 5.0, 5.0, 5.0, 2.5)


def test_round_trip():
    road = LineString([(-0.78, 6.62), (-0.72, 6.64)])
    lu = pd.DataFrame([{"land_cover": "Forest / woodland", "soil": "moderate", "fraction": 1.0}])
    params = pd.DataFrame([{"id": "C01", "barrel_length_m": 10.0, "fill_height_m": 2.5, "tailwater_m": None}])
    manual = [{"id": "M01", "lat": 6.7, "lon": -1.6, "area_km2": 0.2, "flags": [],
               "polygon": Polygon([(0, 0), (1, 0), (1, 1)])}]
    text = project.save_project(project="P", road_name="R", road=road, auto=sample_auto(), manual=manual,
                                landuse_default=lu, landuse_by_id={"C01": lu}, landuse_source={"C01": "WC"},
                                params=params, settings={"blockage_percent": 25})
    out = project.load_project(text)
    assert out["project"] == "P" and out["road"].equals(road)
    a = out["auto"]
    assert a.crossings[0].crossing_id == "C01" and a.crossings[0].notes == ["note"]
    c = a.catchments["C01"]
    assert c.area_km2 == pytest.approx(0.123) and c.flags == ["Small catchment"]
    assert c.polygon_wgs84.equals(sample_auto().catchments["C01"].polygon_wgs84)
    assert a.dem_crs == "EPSG:32630"
    assert out["manual"][0]["polygon"].area == pytest.approx(0.5)
    assert out["landuse_by_id"]["C01"].fraction.iloc[0] == 1.0
    assert out["params"].fill_height_m.iloc[0] == 2.5
    assert out["settings"]["blockage_percent"] == 25


def test_rejects_other_files():
    with pytest.raises(ValueError):
        project.load_project('{"hello": 1}')
