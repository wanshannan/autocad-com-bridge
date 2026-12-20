# Two-period surface volume (`scripts/two_period_volume.py`)

Validated 2026-12-20 on DJI Terra folders
`矿山采场2607` → `矿山采场2608` (EPSG:4548, ~5 cm DSM, DOM).
This part is headless: no AutoCAD/COM and no CASS are required.
Other sources (LAS/PLY/OSGB/3D Tiles/CASS DAT) are converted to derived DSM
GeoTIFFs first by `source_to_dsm.py`; see `references/source-to-dsm.md`.

## Two boundary modes

1. **Supplied boundary** — any run with `--boundary FILE`.
   The supplied polygon is always the boundary used for volume.  It is never
   silently replaced by an automatic boundary.  Before volume is computed the
   module validates:
   - geometry can be read as Polygon/MultiPolygon; invalid input is flagged
     and repaired with `make_valid` (warning), never silently accepted;
   - source CRS is read from GeoJSON `crs`, SHP `.prj`, KML (WGS84), or
     `--boundary-crs`; transformed to the DSM CRS when necessary;
   - area inside the two-period common valid DSM / requested area
     (`coverage_ratio`) is measured; below `--min-coverage` (default 0.98)
     produces a warning and volume is **covered part only**;
   - if both DOMs are available (default), the auto DOM footprint is also
     derived **for QA only** and IoU / cross-coverage is reported.  Low IoU
     (< `--min-auto-iou`, default 0.5) produces a warning but does not change
     the selected boundary.  `--skip-auto-check` skips this optional check;
   - `--strict` makes warnings a non-zero exit (3).  Ordinary mode still
     writes the report with `verification.status = "pass"|"warn"` and exit 0.

2. **Automatic boundary** — no `--boundary`.
   Needs both DOMs (`<project>/map/result.tif`), default found automatically.
   Algorithm `dom-exg-v1`:
   - resample valid mask/DOM to `--auto-res` (default 1 m); requirement is at
     least 50% valid for the pixel;
   - ExG = `(2G-R-B)/(R+G+B+1)`; `ExG < --exg-threshold` (default 0.08) is
     bare ground/quarry; vegetation has high ExG;
   - elliptic opening radius `--opening-radius` m (default 8 m) removes roads
     and speckle; keep largest connected component; `binary_fill_holes`;
   - polygonize each period, union them, Douglas–Peucker simplify
     `--simplify` m (default 0.4 m);
   - boundary is stored with `status: trial_only`.  This is an image-derived
     trial boundary, **not** a permitted, design, legally surveyed boundary.
   - warnings if two-period IoU < `--min-stability-iou` (default 0.8) or
     coverage < 0.98.

Supported boundary files: `.geojson`, `.json` (GeoJSON), `.shp`,
`.kml`, `.dxf` (closed LWPOLYLINE/POLYLINE; needs ezdxf), and the **3DMine
text String File** with extension `.3ds` (records `1,X,Y,Z`; by 3DMine survey
convention X=Northing, Y=Easting, so the module uses (E,N)=(record Y,record X)
and ignores Z for the plan boundary; this is not a 3D Studio binary mesh).
The .3ds text file has no CRS: pass `--boundary-crs EPSG:4548` explicitly or the
module assumes the dataset CRS and records a warning.  A plain DWG must
first be saved as DXF or exported to SHP/GeoJSON/KML.  A GeoJSON without `crs`
is interpreted as RFC 7946 WGS84; if its coordinates look projected the
module refuses and asks for `--boundary-crs`.  DXF and SHP without a `.prj`
are assumed to use the dataset CRS, recorded as a warning.

## Input discovery

`--a` and `--b` accept a Terra project directory (auto finds `map/dsm.tif`
and `map/result.tif`) or a DSM `.tif` (optional `--dom-a/--dom-b` overrides).
Label order matters: `delta = z(B) - z(A)`.

Dataset CRS: read sibling `.prj` first.  On the tested Terra output rasterio
shows only a stripped `LOCAL_CS` in `ds.crs`; the sibling `map/dsm.prj` holds
the full CGCS2000 / 3-degree GK CM 117E **EPSG:4548** WKT.  Use
`--crs EPSG:xxxx` if there is no usable sidecar.  The CRS must be projected
(metres).

## Common grid and volume

- valid mask from `dataset_mask()`; valid bounding box per DSM; intersect them;
  pixel size defaults to smaller of the two source resolutions rounded to
  3 decimals (0.0502/0.0506 → **0.05 m**);
- destination grid: origin = intersection north-west, meters; bilinear
  resampling of z, nearest resampling of source masks; keep only pixels valid
  in both periods; `delta = zB - zA`;
- `net_m3 = sum(delta) * pixel_area`
  - negative net = later surface lower;
  - `lowering_m3 = -sum(delta[delta<0]) * pixel_area`
  - `raising_m3 = sum(delta[delta>0]) * pixel_area`
  - `gross_m3 = sum(abs(delta)) * pixel_area`
- also report percentiles, min/max, mean, median, counts and a
  `|delta| > 0.5 m` subset.  These are DSM surface volumes, **not** in-situ
  ore reserve/loose cubic metres; DSM contains vegetation/equipment/stockpile.

## CLI

```powershell
# Automatic boundary + volume
python <skill>\scripts\two_period_volume.py `
  --a "E:\...\矿山采场2607" --b "E:\...\矿山采场2608" `
  --outdir D:\out\auto_test --export-shp

# Supplied boundary: use it, validate it, and QA against the auto footprint
python <skill>\scripts\two_period_volume.py `
  --a ... --b ... --outdir D:\out\given_test `
  --boundary D:\boundary\excavation.geojson --export-shp
```

Useful options: `--boundary-crs`, `--crs`, `--pixel-size` (e.g. 0.25 for a
fast sensitivity pass), `--exg-threshold`, `--opening-radius`, `--auto-res`,
`--simplify`, `--min-coverage`, `--min-auto-iou`, `--min-stability-iou`,
`--skip-auto-check`, `--delta-out FILE.tif`, `--docx-out FILE.docx`,
`--no-docx`, `--overwrite`, `--strict`.
Exit codes: 0 completed (warnings allowed), 2 input/validation error,
3 strict mode with warnings, 1 unexpected exception.

## Outputs (in `--outdir`)

- `two_period_volume_report.json` — schema
  `autocad-com-bridge.two_period_volume/1.0`; modes, paths, CRS, common grid,
  boundary info, verification checks/warnings/notices, full volume statistics,
  common-valid statistics and auto parameters/cross-check.
- `two_period_volume_summary.md` — human summary (Chinese).
- `two_period_volume_map.png` — B DOM (if present) + Δz map (−3..+3 m clip)
  with the used boundary; supplied mode also shows auto QA boundary dashed
  cyan.  Δz map is 0.5 m block mean.
- `boundary_used.geojson` — polygon actually used, in DSM EPSG:4548, with
  area/mode/algorithm properties.
- `两期算量报告.docx` — **automatic formal report** (default; `--docx-out`
  changes path, `--no-docx` skips). Built by `scripts/two_period_report.py`
  from the JSON + map. Sections: cover/report id, abstract/key results, source
  data & Terra QA (GSD/RMSE/RTK/images/valid area), automatic boundary method
  and checks, formulas, result/percentile tables, embedded DOM+Δz map,
  full-common-valid comparison, uncertainty/legal limits, conclusions,
  parameter appendix, file/reproduction appendix, signature block. It marks
  auto-boundary reports as trial/unsigned and does not invent a project owner.
- `--export-shp` also writes `boundary_used.shp/.shx/.dbf/.prj/.cpg`.
- `--delta-out` optionally writes a compressed float32 delta GeoTIFF with
  −9999 nodata.

Standalone report rebuild (after a previously completed JSON):

```powershell
python <skill>\scripts\two_period_report.py `
  --report D:\out\two_period_volume_report.json `
  --map D:\out\two_period_volume_map.png `
  --out D:\out\两期算量报告.docx
```

For the delivered 2607→2608 test this produced an 8-page A4 DOCX; it was
exported to PDF through Word (not required by the Python module) and all pages
were rendered and checked for layout. DOCX generation needs `python-docx`
(listed in requirements-volume.txt). Word report footers use PAGE/NUMPAGES
fields; they render correctly in the exported PDF.

## Real-data test results (2026-12-20)

Both modes on the same data:

- 2607 DOM auto boundary area **0.052942 km²**, 2608 **0.052559 km²**,
  IoU **0.980161**, union **0.053279 km²**, 853 vertices, no holes.
- Auto mode result: area **0.053279 km²**, net **−12,601.70 m³**,
  lowering **15,998.56 m³**, raising **3,396.86 m³**,
  gross 19,395.42 m³, mean Δz −0.23652 m,
  median +0.02478 m.
- Supplying the auto exported boundary gave the exact same result
  (`verification.status = pass`, IoU 1.0, coverage 100%).
- Supplying the full common-valid footprint (area 0.16661 km²) is still
  used, as required; it receives a **warning** because auto-footprint
  IoU = 0.320 < 0.5, and its net is −32,708.87 m³ on a 0.05 m grid.
- Supplying a polygon buffered 200 m outside the DSM: volume computed on
  covered part, warning coverage ~45%, `verification=warn`.
- Self-intersecting bow-tie boundary: repaired with `make_valid`, warning
  emitted, coverage computed on repaired polygon; not silently accepted.
- Boundary readers checked: GeoJSON (EPSG:4548), SHP (EPSG:4548),
  KML (WGS84 → EPSG:4548 area 0.053279 km²), DXF (assumed dataset CRS).
- 3DMine `.3ds` tested on a supplied `11土石方计算范围.3ds` boundary (20 vertices,
  closed, Z≈247.27m, area 0.026026613 km²) with `--boundary-crs EPSG:4548`.

### Second real test: 2603 → 2609 with a supplied 3DMine boundary

- Input: `矿山采场2603`→`2609`, EPSG:4548; common grid 7939×8241 @0.053m;
  common valid area 0.146690640 km²; 2603 382 images/FIX382/RMSE0.024m,
  2609 380 images/FIX380/RMSE0.024m.
- Supplied `11土石方计算范围.3ds`: 20-vertex closed polygon, geometric area
  0.026026613 km², coverage 99.9517% → **net −47,047.76 m³**,
  lowering 50,353.09 m³, raising 3,305.33 m³, gross 53,658.41 m³.
  Geometry/coverage pass; auto-footprint IoU 0.443 < 0.5 → warning only,
  supplied boundary still used.
- Automatic boundary: union 0.057972 km² (2603 0.056592, 2609 0.050531),
  per-period IoU 0.84784, coverage 99.9513%, checks pass (trial_only) →
  **net −73,665.18 m³**, lowering 80,168.58 m³, raising 6,503.40 m³,
  gross 86,671.97 m³.
- Auto boundary covers only 44.9% of its area by the supplied range; the
  supplied range is 99.08% inside the auto footprint.  The two represent
  different concepts: bare-site envelope vs. the client's calculation area.
  For this job the supplied boundary result is the adopted one; the auto
  result is QA/trial only.  Full comparison: output `two_period_volume_2603_2609/`.
- Typical full-resolution run: 35–49 s on this machine (~10043×9376 grid).

## Practical notes

- More than one polygon feature in a boundary is unioned.  Holes are kept.
- If the supplied boundary extends outside common valid coverage, the report
  says exactly how much was covered and warns; do not present that as full
  settlement.  Provide full-coverage boundary or fill missing data.
- Auto boundary is sensitive to colour/season/lighting and `ExG` thresholds.
  Its masks use only the common valid DSM footprint; it is not a boundary for
  statutory reporting without human review.
- Validate on a coarse `--pixel-size 0.25` first for parameter sweeps,
  then run the default 0.05 m grid for the report.
