# Changelog

## 2.5.0 — 2026-12-20

- Added `scripts/source_to_dsm.py` — adapters that make **LAS, PLY, OSGB,
  3D Tiles (pnts and Draco b3dm), CASS DAT/TXT** usable as two-period volume
  sources by producing a derived DSM GeoTIFF + `.prj` + `.source.json`.
  - LAS: laspy, world XYZ as stored; median per cell.
  - PLY: plyfile; local Terra coords + `terra_osgbs/metadata.xml` SRSOrigin;
    median per cell.
  - OSGB: optional alosg; leaves only; vertices + triangle centroids; SRSOrigin.
    0.5m sample coverage was 66% of supplied boundary → warning; 1m 95.47%;
    **2m passes** and gives net −46,875.97 m³ (0.37% vs DSM −47,047.76).
  - 3D Tiles pnts: walk nested tilesets, raw POSITION + transforms, ECEF→EPSG:4548;
    15.44M/15.05M points, **−46,944.46 m³** (0.22% vs DSM); pass at0.5m.
  - 3D Tiles b3dm: leaf-only hierarchy + KHR_draco_mesh_compression via DracoPy;
    vertices+centroids; 2m pass, **−46,812.38 m³** (0.50% vs DSM).
  - CASS DAT/TXT: `点号,编码,Y(东),X(北),高程`, auto easting zone-prefix strip,
    duplicate XY averaging, Delaunay TIN linear interpolation (no extrapolation).
    29期坐标1→2: area 0.024198 km², **−36,751.02 m³**; pass. Third file
    20150206(测量坐标) also parsed/converted (443 points); its period meaning
    must be confirmed. 0.5m TIN.
  - PLY test 2607 terra_ply →2609 terra_point_ply at2m: **−19,439.34 m³**
    vs 2607→2609 DSM −19,818.21 (1.91%), pass.
- New requirements: laspy, plyfile, DracoPy, alosg (plus existing scipy etc).
  New doc: `references/source-to-dsm.md`. All adapters explicitly do not
  classify ground points; source point clouds remain the authority.
- `two_period_volume.py`: boundary validation notes (3DMine column convention)
  separated from warnings; source-quality metadata now read from Terra
  `map/report` (GSD, RMSE, RTK counts, image counts) and per-period valid
  areas included in JSON and reports. Default DOCX report wording handles both
  auto and supplied modes; 8-page Word→PDF checked.

## 2.4.0 — 2026-12-20

- Added headless **two-period DSM/DOM volume** (`scripts/two_period_volume.py`,
  dependencies `requirements-volume.txt`, no AutoCAD/COM). Two boundary modes:
  - `--boundary FILE` (GeoJSON/SHP/KML/DXF): **always use the supplied
    boundary**, after CRS/geometry/coverage validation. Invalid geometry is
    repaired with `make_valid` and flagged; partial coverage or low IoU against
    the auto footprint produces warnings, not a boundary replacement. With both
    DOMs present the auto footprint is also run as QA only (`--skip-auto-check`
    to skip). Warnings include `verification.status="warn"`; `--strict` exits 3.
  - No boundary: automatically extract `trial_only` excavation footprint from
    the two DOMs (ExG<0.08, 8m ellipse opening, largest component, fill holes,
    union, simplify 0.4m). Returns a clear error if DOM is missing.
- Common metric grid from valid-mask bbox intersection; preferred smaller
  source resolution 0.05m; bilinear z/nearest validity; valid both periods;
  net/lowering/raising/gross, area, percentiles. Outputs report JSON,
  summary.md, map PNG with boundary, boundary_used.geojson; optional
  `--export-shp` and `--delta-out` GeoTIFF. Uses `dsm.prj` sidecar because
  rasterio exposes Terra's CRS as a stripped LOCAL_CS.
- **Automatic formal calculation report**: every run now writes
  `两期算量报告.docx` by default via `scripts/two_period_report.py`
  (`--docx-out`, `--no-docx` available; python-docx added to
  requirements-volume). It contains cover/report ID, Chinese abstract and
  key-results table, source data quality (Terra GSD/RMSE/RTK/images, valid
  areas), automatic boundary method and QA checks, volume formulas, result and
  percentile tables, embedded DOM/Δz map, boundary comparison, uncertainty/
  legal-use limits, conclusions, parameter appendix and reproduction commands.
  Word-exported 8-page PDF checked; supplied mode also produced its DOCX/PDF.
- Boundary reader extended to **3DMine text `.3ds` String File**: parse
  `1,X(N),Y(E),Z` records, convert to (E,N), ignore Z for the plan boundary;
  pass `--boundary-crs EPSG:4548` because the file has no CRS. Boundary
  reader notes (e.g. axis convention) are now `notices`; only real CRS
  assumptions/geometry issues are `warnings`.
- New real test 2603→2609: supplied `11土石方计算范围.3ds` (area 0.026026613
  km², coverage 99.9517%) gives net **−47,047.76 m³**, lowering 50,353.09 m³,
  raising 3,305.33 m³; auto DOM boundary 0.057972 km² gives net
  **−73,665.18 m³**, lowering 80,168.58, raising 6,503.40, IoU with supplied
  0.443 → supplied still used, auto QA warning; auto per-period IoU 0.8478.
- Validated on `矿山采场2607`→`2608` (EPSG:4548): auto areas 0.052942/0.052559
  km², boundary IoU 0.980161, union 0.053279 km², net −12,601.70 m³,
  lowering 15,998.56 m³, raising 3,396.86 m³, gross 19,395.42 m³.
  Supplied auto boundary gives identical values (verification pass). Common-valid
  boundary is still used but warns auto IoU 0.32; oversized boundary warns
  coverage; invalid bow-tie is repaired and flagged. Geographic/SHP/KML/DXF
  boundary readers tested. Evidence: `references/two-period-volume.md`.

## 2.3.0 — 2026-12-19

- Integrated a lean CAD bridge for `mine-cadastre-shp-export` v1.1.0 while
  leaving the standalone skill unchanged. New entry:
  `scripts/mine_boundary_sheet.py --config mine.json --outdir ...`.
- Default output reduced **27 files → 2 files**: one A2
  `<prefix>_矿权范围图.dwg` + one `.pdf` (optional --report / --preview).
  No SHP/KML/CSV/说明/ZIP unless you use the standalone skill.
  `ISAVEBAK=0` is set so AutoCAD's second save does not leak a `.bak` file.
- Vendored the original v1.1.0 builder and `_core.py` unmodified under
  `scripts/mine_cadastre/` (MIT LICENSE kept); its strict gate and normalized
  CGCS2000 engineering SHP are reused, the 27-file temp package is discarded.
- New A2 sheet: auto conventional scale, per-block closed boundary polyline
  with point numbers and area label, property sidebar, full E/N coordinate
  table, legend, graphic scale bar, north arrow, header/footer; X=E east,
  Y=N north; auto zone warning carried.
- Uses custom plot scale (`UseStandardScale=False; SetCustomScale(1,S)`)
  for metre-based 1:7500–1:30000 etc; `acad.com_retry` around the layout
  access after SaveAs.
- Tested all five bundled example configs (1–3 blocks, 4–14 corners, projected
  and lonlat inputs, scales 1:7500–1:30000); original v1.1.0 selftest still
  25 passed / 0 failed. New docs: `references/mine-cadastre-bridge.md`,
  `requirements-mine.txt`.

## 2.2.0 — 2026-12-19

- Added `scripts/contour.py`: `load_unique_xyz`, `delaunay`,
  `tin_contours`, `chaikin`, `smooth_records`, `pick_index_labels`.
  Validated reproduction on the 582-row CASS DAT: 581 unique XYZ, 1146
  triangles, 162 contour paths, raw clean length 114,549.844 m, Chaikin 3×
  110,129.062 m, 30 index-contour labels. **Subtract XY mean before
  scipy Delaunay** — unshifted 39.6-million coordinates gave only 1124 wrong
  triangles; shifted matched CASS's 1146-triangle set exactly.
- Added `references/cass-contours.md`: tested CASS11 full contour route
  (`ZHKZD` → 建立DTM/LINKSJX → DZX; 99 levels 144–340 m @2 m; 161 DGX
  polylines; 1146 SJW triangles), CAD-direct comparison, spur cleanup,
  Chaikin smoothing, label-clearance selection, and A2 sheet rules.
- Recorded the **AutoCAD 2022 plot-scale trap**: AcPlotScale has no 1:2000
  (32 = 100:1). For a metre model use `UseStandardScale=False;
  SetCustomScale(1,2)` then plot without `standard_scale`; verified A2 page
  1684×1191 pt and drawing union 573.96×399.92 mm. Also recorded the
  `standard_scale=32` 100× crop, the `SetCustomScale(1,2000)` dot, SHX en-dash
  `?`, and `TEXTSTYLE` setvar failure.
- Cross-check result after CAD alignment: same 99 levels and same TIN;
  after removing matplotlib's trailing duplicate spur, 98/99 level lengths
  agree to 0.01 m; only 160 m keeps a 20.235 m open/closed difference.

## 2.1.0 — 2026-12-19

- Verified native CASS11 COM route on this machine. After
  `bcdedit /set hypervisorlaunchtype off` + reboot (VBS/hypervisor was blocking
  CASS's Safengine check), `/p Cass11` starts, `acad.connect(autostart=False)`
  attaches, `MENUNAME` points at the CASS11 system menu, and
  `doc.SendCommand("ZHDM\n")` reached the real CASS command.
- Successful `ZHDM` import: scale 1:500, file dialog supplied
  `points.dat`, command ended with `已展点582个。` → 582 AcDbPoint + 582
  AcDbText on CASS layer ZDH; point coordinate set and label set match the
  source DAT (581 unique triples). Files:
  `output/cass_test/CASS11_zhdm_2011_招标图坐标点.*`.
- Documented CASS launching, Safengine/Hyper-V resolution, profile default
  restore, prompt sequence (`绘图比例尺 1:<500>` → file dialog),
  SendCommand blocking behavior, and dialog handling in
  `references/hard-won-quirks.md`.

## 2.0.0 — 2026-12-18

Fixes and assets distilled from a planetary gear assembly drawing (A2, 1:2,
375 objects) and a 582-point CASS `.dat` coordinate import.

### Added

- `scripts/progress.py` — `CadProgress`: temporary green TEXT HUD in the
  drawing area, `MODEMACRO` status-bar text, flushed `PROGRESS ...` stdout.
  `update()`, `finish()` (removes both), `fail(stage, exc)`, `close()`.
- `scripts/gear.py` — standard involute external/internal spur gear point
  loops (`external_gear_points`, `internal_gear_points`, `involute`), validated
  for the m=3, z=18/24/66, 3-planet set: no measurable interference at every
  mesh (shapely area ≤0.0004 mm²).
- `scripts/validate_drawing.py` — `text_box_overflows`, `text_strings`,
  `point_coordinates`, `compare_point_sets`, `render_pdf_preview`.
- `references/hard-won-quirks.md`, `references/drawing-workflow.md`.
- `acad.com_retry()` — general retry for RPC_E_CALL_REJECTED busy replies.
- `acad.style_dimension()` — per-dimension scale/text overrides.
- `acad.wait_until_ready()`, `acad._set_prop` / `_get_prop` for property
  spelling and gencache wrapper differences.
- `plot_pdf(..., standard_scale=None, overwrite=False, wait_seconds=60)`:
  writes a temp PDF, waits for it, then atomic-replaces the target.
- `save_as(..., overwrite=False, backup=True)`: refuses existing targets by
  default; with overwrite=True moves previous copy to `.bak-YYYYmmdd-...`.

### Changed

- `new_document()` no longer calls `Documents.Add()` repeatedly in a loop; it
  adds once (re-checking document count after a busy error) then waits for
  `ActiveDocument`.
- `open_document()` reuses an already-open document for the same path instead
  of opening duplicates.
- `connect(visible=True, autostart=True)`: explicit `autostart=False` is
  available; printed notice when it starts AutoCAD.
- `layer_report` / `ensure_layer` work with both `Color` and `color` property
  casing.
- `SKILL.md` rewritten around live progress, coordinates import, plotting
  scale and safe overwrite; references moved to separate files.
- `INSTALL.md` now covers DSH install path and the new modules/quirks.

### Verified facts recorded

- `SetVariable("DIMLFAC", 2)` did not apply to `AddDimRotated`; dimensions had
  LinearScaleFactor=1.0 and 122/31.5/30 values until set per dimension.
- COM busy appeared on GetVariable, SaveAs, Update and layout setup, not just
  Add/Open.
- A title-block date overflowed its cell by 2.1 mm; bbox validation caught it.
- A2 PDF page 1684×1191 pt (~594.08×420.16 mm); 582 points imported in ~12.4 s
  with HUD; 582 AcDbPoint matched source at 0.001 m; 581 unique triples;
  points 371/392 identical and kept both.
- Initial CASS11 test was blocked by Safengine (`请不要在虚拟机中运行此程序。`)
  and acad.exe crashed (BEX64, ucrtbase.dll, 0xc0000409) until the hypervisor
  launch type was turned off; resolved and verified in 2.1.0.
