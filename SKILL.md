---
name: autocad-com-bridge
description: Drive AutoCAD 2022 on Windows through COM (optionally with CASS11 loaded) to batch-edit, draw, annotate, import survey coordinates, build TIN/contours, make A2 map sheets and lean mine-right boundary sheets from mine.json, plot PDF and audit DWG files. Also run headless two-period DSM/DOM earthwork volume - validate and use a supplied boundary, or derive an automatic excavation footprint when none is supplied - convert LAS/PLY/OSGB/3D Tiles/CASS DAT point clouds to derived elevation rasters, and build a Chinese calculation report DOCX. Use for DWG generation, 坐标导入/展点/等高线, 矿权范围图, 两期算量/开挖边界/算量报告, batch print or drawing audit. Do not use for survey-grade/statutory deliverables.
metadata:
  version: "2.5.0"
---

# AutoCAD COM Bridge

Automate the running AutoCAD instance through COM. Compute geometry in Python; AutoCAD is the renderer and the file format. Start by checking the connection, then check the live-progress contract below **before** a long drawing run.

## Prerequisites

1. Windows + AutoCAD 2022 (verified with `24.1s (LMS Tech)`); other versions are often compatible.
2. A non-elevated DSH process **attached successfully** to the running AutoCAD on this machine. If you get `ELEVATION_REQUIRED`, run the client at the same elevation as AutoCAD (or start AutoCAD non-elevated). Do not state that administrator mode is always required.
3. `connect()` attaches to a running AutoCAD; with no running instance it calls Dispatch and starts one (first start can take 60 s or more). Pass `connect(autostart=False)` if you do not want an implicit start.
4. Machine-wide ProgID `HKLM\SOFTWARE\Classes\AutoCAD.Application` -> `{8B4929F8-076F-4AEC-AFEE-8928747B7AE3}` stayed registered in this environment. The CLSID differs by AutoCAD version; verify per machine.

## Quick start

```powershell
python <skill>\scripts\acad.py --check      # connect: version/document/entity summary
python <skill>\scripts\acad.py --layers     # layers with color, linetype, lineweight
python <skill>\scripts\acad.py --counts     # entity type distribution
python <skill>\scripts\acad.py --pdf out.pdf --media "ISO_A1_(841.00_x_594.00_MM)"
```

Import the helpers rather than re-implementing COM boilerplate:

```python
import sys
sys.path.insert(0, r"<skill>\scripts")
import acad
from progress import CadProgress

app = acad.connect()
doc = acad.get_document(app)
doc.SetVariable("INSUNITS", 4)             # 6 = metres; 4 = millimetres
acad.ensure_layer(doc, "OUTLINE", color=7, lineweight=50)
acad.ensure_text_style(doc, "GB")
# ... create geometry, dimensions ...
acad.save_as(doc, r"D:\work\out.dwg")      # refuses an existing path by default
acad.plot_pdf(doc, r"D:\work\out.pdf", media="ISO_A2_(594.00_x_420.00_MM)",
              overwrite=False, standard_scale=16)   # 16 = 1:1 in AutoCAD 2022
```

## Toolkit (`scripts/`)

| File | Purpose |
|---|---|
| `acad.py` | connect/documents, `com_retry`, `save_as` / `plot_pdf` (safe defaults), layer/text helpers, `style_dimension`, counts |
| `progress.py` | `CadProgress`: live green HUD in the drawing + `MODEMACRO` status bar + flushed `PROGRESS ...` stdout lines |
| `gear.py` | validated standard involute external/internal spur-gear point generators (pure Python) |
| `validate_drawing.py` | text-bbox overflow check, point-coordinate comparison, PDF→PNG preview |
| `contour.py` | shifted-Delaunay + tricontour extraction, spur cleanup, Chaikin smoothing, index-contour label clearance |
| `mine_boundary_sheet.py` | lean mine-right boundary sheet: `mine.json` → strict v1.1.0 validation → A2 DWG+PDF (2 files) |
| `mine_cadastre/` | vendored mine-cadastre-shp-export v1.1.0 `build_mine_shp.py` + `_core.py`, MIT (LICENSE kept) |
| `two_period_volume.py` | headless two-period DSM/DOM volume and boundary validation; supplied boundary OR automatic DOM bare-ground boundary |
| `two_period_report.py` | reads the volume JSON + map PNG and builds the Chinese DOCX calculation report (cover, summary, formulas, tables, QA limits, signature block) |
| `source_to_dsm.py` | converts LAS / PLY / OSGB / 3D Tiles pnts+b3dm / CASS DAT-TXT into a derived DSM GeoTIFF + `.prj` + `.source.json` |

More detail lives in `references/hard-won-quirks.md` and `references/drawing-workflow.md`; read them before doing a new kind of drawing.

## Live progress — required for multi-second work

Give the user **both** channels when a job runs longer than a couple of seconds.

1. Console channel (for DSH): run the script with the shell's `run_in_background: true`, then poll its `job_output` every 2–5 seconds and relay the `PROGRESS` lines. Scripts must `print(..., flush=True)` at each stage, not only at the end.
2. CAD channel: create `CadProgress` early, with its anchor above the drawing extents; call `app.ZoomExtents()` after creating the HUD so the view includes it, then update it as work proceeds. AutoCAD must be visible (not minimized).

```python
prog = CadProgress(app, doc, anchor=(40.0, 405.0), title="PGS-001", hud_height=10.0)
try:
    prog.update("图框与表格", 15)
    # ... draw chunks; call prog.update("主视图", 40, "齿廓 2/4") after each ...
    prog.update("校验与出图", 96)
    prog.finish()                     # 100%, then deletes HUD + clears MODEMACRO
except Exception as exc:
    prog.fail("主视图", exc)         # leaves the failing stage visible
    raise
finally:
    if prog.hud is not None:
        prog.close()
```

- `update(stage, percent, note="")` sets the green TEXT HUD (layer `PROGRESS`), `MODEMACRO` (short status-bar text) and prints a `PROGRESS ...` line. `finish()` pauses, then removes both CAD channels. Call it **before** the final save so neither HUD nor status text can enter the deliverable.
- Update every 10–20 entities (or one substantial stage) and call `app.Update()` via `CadProgress`. This is what makes entities appear in AutoCAD's canvas while the script is still running.
- After `finish()` call `app.ZoomExtents()` again to frame the finished drawing, then save/plot.
- If AutoCAD is minimized or the window is behind other windows the HUD exists but is not visible; ask the user to bring AutoCAD forward, or say so.

## Workflows

### Draw from data (and title-block drawings)

1. Compute/validate every coordinate and parameter in Python first — one source of truth. Decide units (`INSUNITS`) and sheet scale.
2. `new_document(app)` (or use the active empty document), set units, layers, text style. The new document can still reject COM calls for a moment: `new_document` already waits; wrap later setup calls in `com_retry` if needed.
3. Create the `CadProgress` HUD, call `app.ZoomExtents()`, then draw in bottom-up printable order: frame → title block/BOM/tables → views → dimensions → notes. Update the HUD between chunks.
4. `prog.finish()` → `app.ZoomExtents()` → `acad.save_as(doc, new_path)` → `acad.plot_pdf(...)`.
5. Validate: `text_box_overflows` against the frame, object counts, reopen the DWG, render and look at the PDF/PNG. See `references/drawing-workflow.md`.

- Use `AddDimRotated(p1, p2, linePoint, rotation)` (no `AddDimLinear`). **Set `dim.LinearScaleFactor` per dimension** for scaled drawings — use `acad.style_dimension()`. `SetVariable("DIMLFAC", 2)` did not propagate to new dims in this build.
- Plot settings: device `DWG To PDF.pc3`, STYLE `monochrome.ctb`; set paper via `media` (canonical name e.g. `ISO_full_bleed_A2_(594.00_x_420.00_MM)`). In AutoCAD 2022: `standard_scale=0` fit, `16`=1:1, `17`=1:2, `18`=1:4, `19`=1:5, `21`=1:10. A2 sheet frame used: inner (25,10)-(584,410), title block 180×56 at bottom right.
- `plot_pdf` refuses an existing target unless `overwrite=True`; it plots to a temp file and only replaces after the new PDF exists.
- `gear.py` generated the involute tooth outlines for an 18/24/66, m=3 planetary set with no measurable interference between all meshing pairs (shapely area ≤0.0004 mm²); verify per geometry.
- `acad.save_as` also refuses overwrite by default; `overwrite=True` moves the old file to a timestamped `.bak-*` first.

### Import survey coordinates (CASS `.dat`, points)

- Common CASS line: `点号,编码,东坐标,北坐标,高程`. Map easting → CAD **X**, northing → CAD **Y**, elevation → **Z**; preserve source values (no shift/scale/projection unless asked and given parameters).
- Set `INSUNITS=6` (metres) for metre data. Keep point number/elevation labels on separate layers (`PT_NO`, `PT_Z`) — dense clusters overlap at overview scale; the user can switch layers off.
- Import all valid rows; report duplicates (do not silently drop). Do not claim a coordinate system/datum the file does not state.
- Create an exact `AcDbPoint` per row with `AddPoint(3-D point)` and optionally a visible symbol circle + labels. Verify after reopening the DWG: point count, bounds, set comparison of rounded `(x,y,z)`.
- Same live-progress contract as above; update every 10–20 points (`CadProgress` + background job). A 582-point import with HUD took about 12 seconds.

### Survey TIN / contours / A2 map sheet (validated 2026-12-19)

- **CASS11 native**: `/p Cass11` → `ZHKZD` elevation points → `LINKSJX`
  (建立DTM) → `DZX` (绘制等值线). On the 582-point test this produced 582 GCD
  block refs → 1146 SJW 3D polylines → **161 DGX 2D polylines** at
  levels 144..340 m (2 m), 55 closed, 8537 vertices. CASS menus and dialogs are
  interactive; `doc.SendCommand` blocks until the end. Full prompt/dialog
  sequence is in `references/cass-contours.md`.
- **CAD-direct** (no CASS command): `import contour`;
  `xyz, n = contour.load_unique_xyz(path)`;
  `tri = contour.delaunay(xyz)`;
  `recs, raw_len, simplices = contour.tin_contours(xyz, list(range(144, 341, 2)), tri.simplices)`;
  `smooth = contour.smooth_records(recs, 3)`;
  `labels = contour.pick_index_labels(smooth)`.
- **Shift XY to the mean before Delaunay** (3900万-scale source). Shifted:
  1146 triangles exactly equal to CASS; unshifted Qhull gave 1124 (wrong).
  Clean matplotlib's trailing duplicate spur (340 m test) before smoothing.
  Chaikin 3 rounds: 66,200 vertices, 110,129.062 m (CASS reported Length
  108,546.371 m). After spur cleanup only the 160 m path differs (20.235 m).
- **A2 sheet in metres**: sheet 594×420 mm, mapping
  `model_m = base + 2.0*paper_mm`; frame, title block, legend, 100 mm scale
  bar (0–200 m), north arrow, 30 index-contour labels (every 10 m; 5.2 m text
  =2.6 mm at 1:2000); lineweights 0.25 / 0.50 mm. Example:
  `output/tools/build_cad_contours_sheet.py` in the project.
- **Plot scale trap**: AutoCAD 2022's `AcPlotScale` enum has no 1:2000 (32 is
  100:1). For a metre model set `layout.UseStandardScale = False;
  layout.SetCustomScale(1, 2)` (=1 mm paper per 2 model units =2 m), then
  call `acad.plot_pdf(...)` with no `standard_scale` argument. Verified page
  1684×1191 pt and drawing union 573.96×399.92 mm. Save the DWG after plot.

### Mine-right boundary sheet — lean integration with mine-cadastre v1.1.0

When a certificate/licence boundary is needed as a CAD drawing, use the
integrated lean entry (keep the standalone mine-cadastre skill untouched):

```powershell
python <skill>\scripts\mine_boundary_sheet.py --config mine.json --outdir D:\out --autostart
```

Dependencies (pyproj, pyshp, matplotlib) are listed in `requirements-mine.txt`.

- Input is the same `mine.json` as `mine-cadastre-shp-export` v1.1.0. First
  run the vendored **unmodified** builder (`scripts/mine_cadastre/`) in a temp
  dir with its strict gate (CRS/zone, N/E magnitude, topology, block crossing,
  area ≤1%); its 27-file package is discarded. Then read back the validated
  engineering SHP and draw.
- **Default output = exactly 2 files**:
  `<prefix>_矿权范围图.dwg` + `.pdf`. Optional `--report`, `--preview`,
  `--dry-run`; no SHP/KML/CSV/ZIP by default. Need those full奥维/工程 data
  packages → use the separate mine-cadastre-shp-export skill.
- CAD mapping is **X = E(east, engineering E′), Y = N(north)** from the
  **CGCS2000 engineering** package; never use WGS84/Ovital geometry for CAD.
- It draws one closed polyline per block, corner circles+point numbers,
  block area labels, property sidebar, full E/N table, legend, 100 mm scale
  bar, north arrow, header/footer; A2 594×420. Auto scale: first from
  [500,1000,1500,2000,2500,3000,4000,5000,7500,10000,15000,20000,25000,30000,
  40000,50000,75000,100000] whose data fits 330×300 mm.
- For plot scale, set `layout.UseStandardScale=False;
  layout.SetCustomScale(1, S)` (S = scale/1000, metres per paper mm), then
  `acad.plot_pdf(..., media=A2_full_bleed)` with no `standard_scale` arg.
  Layout access just after SaveAs may need `acad.com_retry`.
- Tested all five bundled mine-cadastre examples: 1–3 blocks, 4–14 corners,
  N/E and lonlat+auto-zone, scales 1:7500–1:30000. Original 25-case selftest
  still passes. Full details: `references/mine-cadastre-bridge.md`.

### Two-period volume — supplied boundary vs automatic boundary (v2.4.0, multi-source v2.5.0)

Pure Python (no AutoCAD/COM); reads two DJI Terra folders or two DSM tifs.
`delta = z(B) - z(A)`. See `references/two-period-volume.md` for all fields,
limits and real-data results. Dependencies: `requirements-volume.txt`.

```powershell
# supplied boundary: ALWAYS use it, but validate (never silently replace it)
python <skill>\scripts\two_period_volume.py `
  --a "E:\...\矿山采场2607" --b "E:\...\矿山采场2608" `
  --outdir D:\out\given_test --boundary D:\boundary\excavation.geojson

# no boundary: automatic excavation-footprint mode (trial_only)
python <skill>\scripts\two_period_volume.py `
  --a "E:\...\矿山采场2607" --b "E:\...\矿山采场2608" `
  --outdir D:\out\auto_test --export-shp
```

- **Given boundary**: accepts GeoJSON, SHP, KML, DXF or 3DMine text `.3ds`
  String File (`1,X(N),Y(E),Z` records, use (Y,X) as (E,N); DWG must first be
  exported to DXF/SHP). Read CRS from file or `--boundary-crs`, transform to
  DSM CRS; invalid polygon repaired with `make_valid` and flagged; report
  `coverage_ratio` in common valid DSM. Below `--min-coverage` (0.98), or if
  auto-boundary IoU below `--min-auto-iou` (0.5), still uses the given
  boundary but sets verification `warn`. `--strict` exits 3 on warnings.
- **No boundary**: requires both DOM `map/result.tif`; ExG `<0.08` bare-ground
  mask → elliptic opening radius 8 m → largest component → fill holes →
  union both periods → simplify 0.4 m. Auto boundary is **trial_only**, not a
  permitted/design/survey boundary. If DOM is absent it stops and asks for
  boundary/`--dom-a --dom-b`.
- Common grid: EPSG from `.prj` (Terra `dsm.prj` sidecar is important;
  rasterio `ds.crs` is stripped LOCAL_CS), valid-mask bounding-box intersection,
  pixel size default smaller source resolution (0.05 m here), bilinear z +
  nearest validity. Report net/lowering/raising/gross, area, mean/median/percentiles.
- Outputs: `two_period_volume_report.json`, `two_period_volume_summary.md`,
  `two_period_volume_map.png`, `boundary_used.geojson`, and **by default the
  formatted `两期算量报告.docx`** (cover/summary/input QA/boundary method/
  formulas/results/chart/limits/sign-off). `--docx-out PATH` changes it and
  `--no-docx` skips it; requires python-docx. Optional `--export-shp` or
  `--delta-out` GeoTIFF. In Word → Export to PDF for a PDF deliverable.
  Supplied mode also runs auto boundary only as QA
  (`--skip-auto-check` to skip). Given boundary still used; map shows it magenta
  and auto QA boundary dashed cyan.
- Validated on 2607→2608: automatic area 0.053279 km², net −12,601.70 m³,
  lowering 15,998.56 m³, raising 3,396.86 m³, gross 19,395.42 m³,
  two-period auto IoU 0.980161. Same boundary supplied → identical volume,
  verification pass. A full common-valid boundary is still used but warns
  (auto IoU 0.32). Oversized boundary warns coverage; self-intersecting given
  boundary is repaired and flagged.

### Other source formats (v2.5.0) — `source_to_dsm.py`

The core volume script consumes DSM rasters.  For the following point/mesh
sources, first run `source_to_dsm.py --source <path> --out A.tif --crs EPSG:4548
--resolution 0.5 --agg median`, do the same for B, then pass the two derived
GeoTIFFs to `two_period_volume.py --a A.tif --b B.tif ...`:

- **LAS** (laspy), **PLY** (plyfile; Terra local coordinates + metadata SRSOrigin),
  **OSGB** (optional alosg; leaf geometry vertices+triangle centroids + SRSOrigin),
  **3D Tiles** (`terra_pnts` raw POSITION with nested tileset transforms; and
  `terra_b3dms` Draco leaf mesh via DracoPy), **CASS DAT/TXT** (`点号,编码,Y(东),X(北),Z`;
  auto strips zone prefix like 39,000,000; Delaunay TIN linear interpolation).
- `--resolution` defaults 0.5m. For sparse mesh sources (OSGB / b3dm) 0.5m
  leaves holes; use **2m** after triangle-centroid sampling.  CASS is a TIN
  inside convex hull, no extrapolation.  The converter writes `.tif`, `.prj`,
  `.source.json`.
- Validated 2603↔2609 with `11土石方计算范围.3ds`: LAS −46,944.33 m³ (0.22%
  from DSM −47,047.76), pnts −46,944.46 (0.22%), OSGB 2m −46,875.97 (0.37%),
  b3dm 2m −46,812.38 (0.50%). PLY 2607→2609 2m −19,439.34 vs DSM−19,818.21
  (1.91%). CASS 29期坐标1→2 (TIN, common valid turf only) area 0.024198 km²,
  net −36,751.02 m³. The third CASS file (20150206) was parsed and converted too;
  its period meaning must be confirmed.  Details: `references/source-to-dsm.md`.
- No ground classification is performed by these adapters; they are alternate
  surface-sampling inputs, not survey DTM or statutory volume evidence.

### Batch edit existing drawings

1. `acad.open_document(app, path)` — it opens once, returns the already-open doc if same path, never retry the Open after it may have succeeded. Never edit the source in place.
2. Apply layer/style/text changes through the document object.
3. `acad.save_as(doc, new_path)` then `doc.Close(False)`.
4. Log entity counts before and after; report any file where the count changed unexpectedly.

### Audit a drawing

Call `acad.entity_counts(doc)`, read `doc.GetVariable("EXTMIN"/"EXTMAX"/"INSUNITS")`, verify dimensions with `dim.Measurement` (remember its `LinearScaleFactor`), check text bboxes, reopen saved DWG. Report numbers, not impressions.

## Hard-won quirks (verified on AutoCAD 2022 `24.1s LMS Tech`)

| Symptom | Cause | Fix |
|---|---|---|
| `ELEVATION_REQUIRED` | AutoCAD/client elevation differs | run client at same elevation; this machine's DSH attached non-elevated. Trae admin is not universally required |
| `被呼叫方拒绝接收呼叫` (`RPC_E_CALL_REJECTED`) | AutoCAD busy, especially after many edits or a fresh `Documents.Add` | wrap the idempotent operation in `acad.com_retry`; includes `GetVariable`, `app.Update`, `ZoomExtents`, `SaveAs`, layout set, `PlotToFile` |
| `AddDimRotated` sizes wrong at 1:2 (122/31.5/30 instead of 244/63/60) | `SetVariable("DIMLFAC",2)` did not apply to newly created dims; `LinearScaleFactor` reads 1.0, TextHeight 2.5 | `acad.style_dimension(dim, linear_scale=2.0, text_height=3.5)`; per-dim `LinearScaleFactor` + TextHeight/TextGap/etc. |
| `Documents.Add()` returned proxy; later `AttributeError: Add.Layers` | build returns method proxy | call once; re-read `ActiveDocument`; do not put Add in a blind retry loop (duplicate docs) |
| COM busy just after `Documents.Add` | new doc still initialising | wait; use `com_retry` around layer/style setup; our setup needed a retry after one rejected call |
| `acad.ZoomExtents` missing | not defined in this module | `app.ZoomExtents()` (the Application object has it) |
| `layer.Color` missing after win32com gencache | generated wrapper exposes lowercase `color` | helper `_set_prop(layer,("color","Color"),...)`; `TextStyle.Width` is `Width` (not WidthFactor); `Plottable` not `Plot` |
| TrueType font assignment fails (`文件处理器错误`) | font handler broken | use `txt.shx` + `gbcbig.shx` for Chinese |
| PDF blank/missing | no plot device/CTB or no wait | set `ConfigName`, `StyleSheet=monochrome.ctb`, `BACKGROUNDPLOT=0`, wait for temp PDF, use `acad.plot_pdf` |
| Plot clipped / scale wrong | paper smaller than sheet; StandardScale defaults to fit | choose paper big enough; set `standard_scale` (16=1:1 etc); a 1:1000→A1, 1:2→A2/A3 per test |
| Text overflows a title-block cell | default font widths longer than assumed | check all TEXT bboxes with `validate_drawing.text_box_overflows`; reduce height/change start; caught a date 2.1 mm past a 484 line |
| after zoom extents `EXTMIN` transient wrong | stale extents while AutoCAD busy | wait/retry `GetVariable`; safe to ignore until next idle |
| Delaunay returns 1124 instead of CASS's 1146 triangles | coordinates at 39 million passed unshifted to Qhull | subtract XY mean → 1146, exactly same triangle set as CASS LINKSJX |
| `standard_scale=32` gives 100× crop; `SetCustomScale(1,2000)` gives a dot | 2022 enum lacks 1:2000; model units are metres | `UseStandardScale=False; SetCustomScale(1,2)` then plot without standard scale; verify page vs border |
| "?" in text: `142–342` | en dash unsupported by txt.shx+gbcbig.shx | use ASCII hyphen `-`; assign StyleName per text (setvar TEXTSTYLE failed) |

## Safety rules

- Never overwrite the source DWG/PDF; write to a new path and keep the original untouched. `save_as` and `plot_pdf` default to refusing existing files; use `overwrite=True` only for files you created in this run.
- Before batch work, save a copy or record the file list so changes can be rolled back.
- Do not fight AutoCAD for control while the user is drawing; wait or ask. Do not close a document the user has open unless they asked.
- Do not start a second AutoCAD implicitly when you only meant to inspect: use `autostart=False`.
- Delete temporary HUD text and clear `MODEMACRO` before final save. Temporary HUD/pycache/backup should not be delivered.

## Scope limits

- No 3D tiles (`osgb`, `b3dm`, `mbtiles`) and no surface modelling.
- Native CASS11 was verified on this machine (2026-12-19) after disabling the
  hypervisor launch type (`bcdedit /set hypervisorlaunchtype off` + reboot;
  requires administrator and user consent, disables Hyper-V/WSL2 until
  restored). Then `/p Cass11` starts, `acad.connect(autostart=False)` attaches,
  and `doc.SendCommand("ZHDM\n")` reached the real CASS prompt: entering
  scale 1:500 and `points.dat` produced 582 AcDbPoint + 582 AcDbText on layer
  ZDH matching the source coordinates exactly. `SendCommand` blocks until the
  interactive command ends — run it in background and feed prompts with CUA
  window keys. See the CASS11 section in `references/hard-won-quirks.md` for
  the full sequence, Safengine fix, and profile restore caveat. The same
  loaded profile was also validated for `ZHKZD → LINKSJX → DZX` contour
  generation (2 m interval, 11.0.0.8) — details and comparison with the
  CAD-direct path are in `references/cass-contours.md`.
- Not a substitute for CASS/EPS for survey-grade deliverables; contours and terrain produced here are base data for manual finishing. A coordinate-point import is not a checked topographic map: state unknown datums and that no transform was applied.
- Very large drawings (10k+ entities per script call) are faster through DXF (`ezdxf`) + SaveAs than through per-entity COM calls.

## References

- `references/hard-won-quirks.md` — reproducible details, enum values, API pitfalls.
- `references/drawing-workflow.md` — composition/checklist and the validated planetary drawing layout.
- `references/cass-contours.md` — validated CASS11 elevation/TIN/contour prompts, CAD direct Delaunay/Chaikin pipeline, A2 sheet/scale rules, and comparison numbers.
- `references/mine-cadastre-bridge.md` — lean mine-boundary CAD workflow, output reduction (27→2 files), coordinates and tested examples.
- `references/two-period-volume.md` — two-period DSM/DOM volume, supplied-boundary
  validation, automatic DOM excavation footprint, common-grid math and real tests.
- `references/source-to-dsm.md` — LAS/PLY/OSGB/3D Tiles/CASS DAT adapters,
  transforms, sampling resolution, accuracy comparison and limitations.
