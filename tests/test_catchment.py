"""Delineation tests on a synthetic V-shaped valley with known geometry.

Grid 120 rows x 80 cols, 30 m cells, EPSG:32630. Valley axis at column 40 falls 1 %
to the south; side slopes 5 % toward the axis. A road runs east-west along row 80.
"""
import json
import math

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin
from shapely.geometry import LineString

from culvert.catchment import Delineator, read_road

RES, ROWS, COLS, AXIS, ROAD_ROW = 30.0, 120, 80, 40, 80
X0, Y0 = 600_000.0, 700_000.0


@pytest.fixture(scope="module")
def valley(tmp_path_factory):
    rows, cols = np.mgrid[0:ROWS, 0:COLS]
    z = 200 - 0.01 * rows * RES + 0.05 * np.abs(cols - AXIS) * RES
    p = tmp_path_factory.mktemp("dem") / "valley.tif"
    with rasterio.open(p, "w", driver="GTiff", height=ROWS, width=COLS, count=1, dtype="float32",
                       crs="EPSG:32630", transform=from_origin(X0, Y0, RES, RES), nodata=-9999) as f:
        f.write(z.astype("float32"), 1)
    return Delineator(p, stream_threshold_ha=5.0, dem_source="synthetic")


def road_line():
    y = Y0 - (ROAD_ROW + 0.5) * RES
    return LineString([(X0 + 5, y), (X0 + COLS * RES - 5, y)])


def test_single_crossing_on_valley_axis(valley):
    cr = valley.find_crossings(road_line())
    assert len(cr) == 1
    c = cr[0]
    assert (c.row, c.col) == (ROAD_ROW, AXIS)
    assert c.upstream_cells == (ROAD_ROW + 1) * COLS
    assert c.chainage_m == pytest.approx(AXIS * RES + 15 - 5, abs=RES)


def test_catchment_area_length_slope(valley):
    c = valley.find_crossings(road_line())[0]
    res = valley.delineate(c.x, c.y, outlet_rc=(c.row, c.col))
    # pysheds excludes the DEM's outer ring of cells: rows 1..80 x cols 1..78
    assert res.area_km2 == pytest.approx(ROAD_ROW * (COLS - 2) * RES**2 / 1e6)
    # longest path from cell (1, 1): 39 cells east + 79 cells down the axis = 3540 m
    assert res.flow_length_m == pytest.approx(3540, abs=RES)
    # 85-10 slope: (23.7 + 31.95 - 3.54) / 2655 = 0.0196 m/m
    assert res.slope_85_10 == pytest.approx(0.0196, rel=0.05)
    # the synthetic catchment is cut by the north edge of the DEM
    assert any(f.startswith("EDGE") for f in res.flags)
    assert res.polygon_wgs84.area > 0


def test_snap_moves_outlet_onto_stream(valley):
    y = Y0 - (ROAD_ROW + 0.5) * RES
    x_off = X0 + (AXIS + 2 + 0.5) * RES  # 60 m east of the axis
    assert valley.snap(x_off, y, radius_m=90) == (ROAD_ROW, AXIS)


def test_no_crossing_when_road_misses_streams(valley):
    # a short road on the hillside far from the axis
    y = Y0 - (ROAD_ROW + 0.5) * RES
    assert valley.find_crossings(LineString([(X0 + 5, y), (X0 + 600, y)])) == []


def test_read_road_geojson(tmp_path):
    p = tmp_path / "road.geojson"
    p.write_text(json.dumps({"type": "FeatureCollection", "features": [
        {"type": "Feature", "properties": {},
         "geometry": {"type": "LineString", "coordinates": [[-1.6, 6.7, 250], [-1.55, 6.72, 240]]}}]}))
    line = read_road(p)
    assert line.geom_type == "LineString" and not line.has_z


def test_large_filled_depression_is_flagged(tmp_path):
    rows, cols = np.mgrid[0:ROWS, 0:COLS]
    z = 200 - 0.01 * rows * RES + 0.05 * np.abs(cols - AXIS) * RES
    z[20:70, 10:70] = z.min() - 5  # closed basin upstream of the road
    p = tmp_path / "basin.tif"
    with rasterio.open(p, "w", driver="GTiff", height=ROWS, width=COLS, count=1, dtype="float32",
                       crs="EPSG:32630", transform=from_origin(X0, Y0, RES, RES), nodata=-9999) as f:
        f.write(z.astype("float32"), 1)
    d = Delineator(p)
    c = d.find_crossings(road_line())[0]
    res = d.delineate(c.x, c.y, outlet_rc=(c.row, c.col))
    assert any(f.startswith("UNCERTAIN") for f in res.flags)


def test_add_move_remove_crossing(tmp_path):
    from pyproj import Transformer
    from shapely.ops import transform as shp_transform

    from culvert.catchment import (RoadDelineation, add_or_move_crossing, delineator_for,
                                   remove_crossing)

    rows, cols = np.mgrid[0:ROWS, 0:COLS]
    z = 200 - 0.01 * rows * RES + 0.05 * np.abs(cols - AXIS) * RES
    p = tmp_path / "v.tif"
    with rasterio.open(p, "w", driver="GTiff", height=ROWS, width=COLS, count=1, dtype="float32",
                       crs="EPSG:32630", transform=from_origin(X0, Y0, RES, RES), nodata=-9999) as f:
        f.write(z.astype("float32"), 1)
    rd = RoadDelineation([], {}, "synthetic", 0.0, [], None, str(p), "EPSG:32630")
    dl = delineator_for(rd)
    to_wgs = Transformer.from_crs("EPSG:32630", "EPSG:4326", always_xy=True)
    road = shp_transform(to_wgs.transform, road_line())

    # click 60 m east of the valley axis on the road: snaps onto the stream
    lon, lat = to_wgs.transform(X0 + (AXIS + 2.5) * RES, Y0 - (ROAD_ROW + 0.5) * RES)
    c = add_or_move_crossing(rd, dl, lon, lat, road)
    assert c.crossing_id == "A01" and (c.row, c.col) == (ROAD_ROW, AXIS)
    a1 = rd.catchments["A01"].area_km2

    # move it 30 rows upstream along the axis: smaller catchment
    lon2, lat2 = to_wgs.transform(X0 + (AXIS + 0.5) * RES, Y0 - (50 + 0.5) * RES)
    add_or_move_crossing(rd, dl, lon2, lat2, road, crossing_id="A01")
    assert rd.catchments["A01"].area_km2 < a1
    assert any("from the road" in f for f in rd.catchments["A01"].flags)

    remove_crossing(rd, "A01")
    assert rd.crossings == [] and rd.catchments == {}
