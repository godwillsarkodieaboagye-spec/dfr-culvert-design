import io

import pytest
from pyproj import Transformer

from culvert import csvgeo


def test_road_latlon_with_order_and_segments():
    csv = "Road,Seq,Latitude,Longitude\nA,2,6.63,-0.75\nA,1,6.62,-0.78\nA,3,6.64,-0.72\nB,1,6.70,-0.70\nB,2,6.71,-0.69\n"
    g, how = csvgeo.read_road_csv(io.StringIO(csv))
    assert g.geom_type == "MultiLineString" and len(g.geoms) == 2
    assert list(g.geoms[0].coords)[0] == (-0.78, 6.62)  # sorted by Seq
    assert "Latitude" in how


def test_road_utm_easting_northing():
    t = Transformer.from_crs("EPSG:4326", "EPSG:32630", always_xy=True)
    pts = [t.transform(-0.78, 6.62), t.transform(-0.72, 6.64)]
    csv = "easting,northing\n" + "\n".join(f"{e:.2f},{n:.2f}" for e, n in pts)
    assert csvgeo.has_projected_columns(io.StringIO(csv))
    g, _ = csvgeo.read_road_csv(io.StringIO(csv), "EPSG:32630")
    (lon0, lat0), (lon1, lat1) = g.coords
    assert (lat0, lon0) == pytest.approx((6.62, -0.78), abs=1e-6)
    assert (lat1, lon1) == pytest.approx((6.64, -0.72), abs=1e-6)


def test_points_outside_ghana_rejected():
    with pytest.raises(ValueError, match="outside Ghana"):
        csvgeo.read_road_csv(io.StringIO("lat,lon\n-0.78,6.62\n-0.72,6.64\n"))  # swapped


def test_missing_columns_message():
    with pytest.raises(ValueError, match="latitude/longitude"):
        csvgeo.read_road_csv(io.StringIO("a,b\n1,2\n"))


def test_crossings_with_existing_culverts():
    csv = ("Culvert_ID,lat,lon,type,diameter,height,barrels\n"
           "CV1,6.62,-0.77,Pipe,900,,2\nCV2,6.63,-0.76,box culvert,2.0,1.5,1\nCV3,6.64,-0.75,,,,\n")
    pts, how = csvgeo.read_crossings_csv(io.StringIO(csv))
    assert [p["id"] for p in pts] == ["CV1", "CV2", "CV3"]
    assert pts[0]["existing"] == {"existing": "pipe", "existing_span_m": 0.9, "existing_barrels": 2}
    assert pts[1]["existing"]["existing"] == "box" and pts[1]["existing"]["existing_rise_m"] == 1.5
    assert "existing" not in pts[2]


def test_template_file_reads_spans_and_remarks():
    from pathlib import Path
    tpl = Path(__file__).resolve().parent.parent / "examples" / "culvert_locations_TEMPLATE.csv"
    pts, _ = csvgeo.read_crossings_csv(tpl)
    assert pts[0]["existing"]["existing_span_m"] == 0.6 and pts[0]["remarks"] == "partly silted"
    assert pts[2]["existing"] == {"existing": "box", "existing_span_m": 2.0, "existing_rise_m": 1.5,
                                  "existing_barrels": 1}
