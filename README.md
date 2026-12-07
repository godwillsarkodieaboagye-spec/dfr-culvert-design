# DFR Culvert Design

Culvert design tool for Ghana Department of Feeder Roads (DFR) feeder roads.

1. **Catchments from GIS, automatically.** Import a road alignment and the app finds every
   stream crossing. It then delineates each catchment from elevation data and returns
   the area, the longest flow path and the 85-10 slope.
2. **Design flows.** Small catchments use the rational method (Q = CiA/3.6) with GMet IDF
   rainfall at the time of concentration. Large catchments use the TRRL East African
   flood model (LR706). Catchments in between are run with both methods.
3. **Runoff coefficient.** An area-weighted C for rural land cover × soil × slope, increased
   for longer return periods.
4. **Culvert sizing.** FHWA HDS-5 inlet- and outlet-control headwater for every standard
   DFR pipe and box size and barrel count. Each option is checked for allowable headwater,
   freeboard, cover, outlet velocity and a check flood.
5. **Outputs.** PDF calculation sheets, an Excel/CSV culvert schedule and GeoJSON
   catchments for QGIS.
6. **Automatic land cover and soil.** Each catchment gets its own runoff coefficient from
   ESA WorldCover (10 m satellite land cover) and SoilGrids (soil texture → soil group).
   You can check and edit every mix.
7. **Existing culverts (rehabilitation).** Enter the existing size per crossing. The app
   reports ADEQUATE or INADEQUATE and the flow the culvert actually carries at the
   allowable headwater.
8. **Relief (cross-drain) culverts.** Placed along the road from its gradient (elevation
   data) and the side-drain capacity and erosion velocity, plus every low point. Steep
   stretches are flagged for lined or scour-protected drains.
9. **Blockage allowance.** A share of each opening is assumed lost to sediment and debris
   (default 20 %, set in the sidebar).
10. **Outlet protection.** The riprap apron (class, length, width, thickness) is sized
    whenever the outlet velocity is too high.
11. **Drifts and vented fords.** Offered when no standard culvert works or flows are large.
12. **Map editing.** Click a crossing to select it. Click elsewhere to mark a point, then
    add a crossing there, move the selected crossing there (its catchment is re-traced),
    or remove it. The map keeps its zoom while you edit, can be resized, and has a
    full-screen button.
13. **Town search.** Type a town in the search box above the map. About 40 Ghana towns
    work offline (`data/ghana_towns.csv`); other places are looked up on OpenStreetMap
    (needs internet).
14. **CSV uploads (automatic mode).**
    - *Road alignment as CSV:* GPS points in order, with latitude/longitude or
      easting/northing columns (UTM 30N/31N, Ghana Metre Grid or Ghana National Grid).
      Optional `order`/`chainage` and `road`/`segment` columns. See
      `examples/sample_road.csv` and `examples/sample_road_utm30n.csv`.
    - *Known culvert locations as CSV:* id, coordinates, and optionally the existing
      culvert (type, span/diameter in m or mm, rise, barrels, condition). Each point is
      snapped to the stream and its catchment traced, and the existing sizes are filled in
      for the adequacy check. See `examples/culvert_locations_TEMPLATE.csv`. Use these with
      or instead of the crossings found on the road.
15. **Project files.** Use *Save project* and *Open project* in the sidebar to keep the
    road, crossings, catchments, land use and site inputs in one `.culvert.json` file.

## Install as a desktop app (Windows 10/11)

**Option 1: installer (no Python needed).** Run `DFR-Culvert-Design-Setup-x.y.z.exe`. It installs for
the current user without administrator rights and adds a *DFR Culvert Design* icon to the
Desktop and Start menu. The installer is built and tested automatically on Windows by
GitHub Actions (`.github/workflows/windows-installer.yml`): push a tag such as `v1.0.0` and
the `.exe` appears under the repository's Releases.

**Option 2: launcher (PC with Python 3.12).** Double-click `Install.bat` once. It installs
the tested package versions into `.venv` and creates the Desktop/Start-menu icon.

Either way, the icon opens the app in its own window (Microsoft Edge app mode) and stops
it when the window is closed. Problems starting are logged in
`%LOCALAPPDATA%\DFR Culvert Design\app.log`.

## Install and run (developers)

```bash
pip install -e ".[test]"
```

```bash
streamlit run app/streamlit_app.py
```

To try it out, upload `examples/sample_road.geojson` in step 1. It is a test alignment,
not a real DFR road.

Run the tests:

```bash
pytest
```

## Elevation data (important)

| Source | Use |
|---|---|
| **FABDEM** (bare earth, 30 m) | Recommended. It removes trees and buildings, which matters in Ghana's forest and cocoa belts and in towns. Download the Ghana tiles once from the University of Bristol data repository (search "FABDEM V1-2"). Unzip the 1° GeoTIFFs (e.g. `N06W002_FABDEM_V1-2.tif`) into `data/dem/fabdem/`, or set `FABDEM_DIR`. Licence CC BY-NC-SA 4.0 (non-commercial): confirm it covers your use. |
| Copernicus GLO-30 | Automatic fallback, read from the public AWS bucket. It is a *surface* model (includes tree canopy and buildings), so flow paths are less reliable. |
| Your survey DEM | A drone, LiDAR or contour-derived GeoTIFF can be uploaded in step 1. Best for small catchments. |

Downloaded elevation, land-cover and soil data are cached in `data/dem/cache/`, so a road can
be re-run offline. Adding or moving crossings and planning relief culverts use this cache.
A project opened on another computer needs the road delineated again first.
Stream lines from OpenStreetMap, or your own stream file, are "burned" into the elevation
data so channels follow known streams in flat terrain.

### Delineation warnings: do not ignore

- **EDGE**: the catchment reaches the edge of the elevation data. The app automatically
  enlarges the area (up to 30 km).
- **UNCERTAIN**: much of the catchment lies in depressions that had to be filled (flat or
  built-up land, or forest canopy acting as a dam in a surface model). The routing is
  unreliable.
- **UNSTABLE**: the area changed when the elevation area was enlarged. Typical for rivers
  across flat or urban land. Do not design from it without FABDEM, stream burning or a
  survey.
- **Small catchment** (< 5 ha): 30 m elevation data cannot resolve it; confirm on site.

## Replacing provisional data (required before design use)

All design values are in editable files in `data/`. The app shows ⚠️ in the sidebar until
each one is updated:

| File | Replace with |
|---|---|
| `design_criteria.yaml` | DFR/GHA manual return periods, HW/D, freeboard, cover and velocity limits. Then set `provisional: false`. |
| `idf_stations.csv` | GMet station IDF parameters. The shipped values are **ILLUSTRATIVE**. You can also upload a GMet IDF table or annual-maximum daily rainfall in the app's "Data & assumptions" tab (see `examples/*_TEMPLATE.csv` for the format). |
| `runoff_coefficients.csv` | The DFR/GHA manual C table. The current values are a published rural table (Schwab et al.) plus estimates. |
| `culvert_sizes.csv` | DFR standard pipe and box sizes and wall thicknesses. |
| `trrl_parameters.yaml` | Every TRRL coefficient, checked against TRRL LR706 or the DFR manual. Then set `verified: true`. |
| `hds5_inlet_coeffs.csv` | Rows marked `verified=false` need checking against HDS-5. The two concrete-pipe headwall rows match the published table. |
| `outlet_and_fords.yaml` | Riprap apron coefficients and classes (FHWA HEC-14) and drift / vented-ford settings. Then set `verified: true`. |
| `design_criteria.yaml` → `relief`, `blockage_percent`, `soil_groups` | Side-drain section, erosion velocity, spacing limits, blockage allowance and soil texture thresholds from the DFR manual. |
| `worldcover_mapping.csv` | Which satellite land-cover class maps to which runoff-coefficient land cover. |

## Method notes

- Time of concentration: Kirpich (default) or Bransby-Williams, minimum 10 min.
- IDF form: i = a / (t + b)^n. GMet tables are fitted by least squares. Daily maxima go
  through a Gumbel analysis, a ×1.13 fixed-time-to-24-h factor and a (t/24)^⅓
  short-duration ratio (replace this ratio with GMet/DFR ratios).
- A climate-change uplift (default 10 %) is applied to rainfall.
- Pipes are sized for the pipe return period and boxes for the box return period. The
  recommendation is the smallest opening that meets the headwater and cover limits. If
  the outlet velocity is too high, it calls for outlet protection rather than a bigger
  culvert.
- HDS-5 inlet control uses the regression equations (Ku = 1.811 SI), with linear
  interpolation in the transition zone. Outlet control uses the full-barrel energy
  equation with ho = max(TW, (dc + D)/2). For culverts running partly full with headwater
  below 0.75D this is conservative.

## Layout

```
culvert/   calculation package (no UI): idf, tc, runoff, rational, trrl, hydraulics,
           dem, catchment, design, report
app/       Streamlit interface
data/      editable design data
examples/  sample road and GMet upload templates (synthetic values)
tests/     pytest suite
```
