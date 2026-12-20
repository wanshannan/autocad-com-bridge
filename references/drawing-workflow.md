# Drawing workflow and composition checklist

Validated example: a single-stage NGW planetary gear set on A2, `1:2`, and a
582-point CASS `.dat` coordinate import. Both are useful reference layouts.

## 1. Before drawing: one source of truth

- Read the actual input file and validate counts/fields/ranges. Report obvious
  anomalies instead of silently filtering them (duplicate coords, empties,
  non-numeric fields, outlier values).
- Decide units and state the mapping. Examples: `INSUNITS=4` = millimetres for
  a machine drawing; `INSUNITS=6` = metres for survey points. Never assume a
  datum a file does not state.
- Decide sheet and scale before placing text. A2 paper = 594×420 mm. In these
  runs the model space used **paper millimetres** for the mechanical sheet:
  real geometry was multiplied by 0.5 (1:2), dimensions used
  `LinearScaleFactor=2.0`, text heights were printed millimetres, and
  `plot_pdf(..., standard_scale=16)` plotted 1:1 on the A2 full-bleed medium.
  With a `1:1` model geometry instead use `standard_scale=17` for 1:2 plotting.
- Use correct field order for survey data: CASS `.dat` = `点号,编码,东坐标,北坐标,高程`.
  CAD X = easting, Y = northing, Z = elevation. Keep zone prefix if it is in
  the source (e.g. 39607765.065 → 39 zone prefix not stripped) and say so.

## 2. Sheet building order

1. `app = acad.connect(); doc = acad.get_document(app)`; inspect name/entity count.
2. Ensure you are working on a fresh document or our own target path; never
   clear an unknown user drawing. `new_document(app)` for a new sheet.
3. Set variables (`CMDECHO 0`, `OSMODE 0`, units, `FILEDIA 0`, `UCSICON 0`).
   Create layers/text style. For Chinese use `txt.shx`+`gbcbig.shx`.
4. Create `CadProgress` anchor above the extents. `app.ZoomExtents()`; then build:
   frame → title block/BOM/tables → views → dimensions → notes.
5. `prog.finish()` → `app.ZoomExtents()` → final update → save.
6. `acad.save_as(doc, new_path)` refuses to overwrite by default.
   Set the layout's media/scale (`acad.plot_pdf(..., overwrite=False,
   standard_scale=...)`); confirm PDF/PNG.
7. Validate and only then tell the user it is finished.

The actual A2 planetary sheet coordinates (in paper mm, model space):

| Item | Coords / value |
|---|---|
| Inner frame | `(25,10)`–`(584,410)` (left binding 25, other margins 10) |
| Title block | `(404,10)`–`(584,66)`, 180×56; left fields column x=445, right block from x=484 |
| BOM / 明细栏 | x 434–584, y 66–114.5; header 8.5, five item rows ×8.0; columns 12/36/14/30/58 |
| Gear parameter table | x 434–584, top 409, bottom 304.5; 11 data rows ×7.3 + title/head/foot |
| Front view centre | `(140,240)`, geometry ×0.5; ring outer Ø244 → radius 61 |
| A–A half-section | centreline `(326,240)`; only upper half above y=240; teeth simplified to pitch circles and noted |
| Example views | main view label around y=150; tech requirements start baseline y≈129; title block dates |
| Main object count | 375 ms objects: 142 TEXT, 182 LINE, 22 CIRCLE, 17 LWPOLYLINE, 9 SOLID, 3 DIMENSION |

The layout is not sacred — it is a known-good starting point. Check text bboxes
after you place labels.

## 3. Dimensions and annotations

- Use `AddDimRotated`; there is no `AddDimLinear` in this build.
- Call `acad.style_dimension(dim, linear_scale=2.0, text_height=3.5)` after
  creation. Do not trust current `DIMTXT`/`DIMLFAC` variables (they did not
  apply to newly created dims here).
- Set `dim.TextPrefix = "%%c"` on a linear overall-diameter dimension if a
  diametric line would cross the view. For radial callouts draw leaders with
  arrow solids or use actual dimension entities where possible.
- Leaders: arrow tip at the anchor, elbow → horizontal shelf, text above/right.
  Keep text off the geometry; group using a separate DIM layer.
- Part balloons: circle + centered number + leader to the part → match 明细栏
  rows 1..n. Add a neat parameter table and technical requirements; important
  constraints (centre distance, ratio, assembly conditions) belong on the sheet.
- Check `text_box_overflows(doc, (25,10,584,410))` and text-text overlap before
  saving. In the first pass a title-block date ran 2.1 mm past x=484; fixed by
  `"日期 2026-12-18"` at height 2.9 starting x=447.5 (bbox ended 480.2).

## 4. Validation after the build

1. `doc.Regen`/`app.Update` → save DWG → plot PDF.
2. Print `object_counts`, `EXTMIN/EXTMAX`, dimension `Measurement` and
   `LinearScaleFactor`.
3. Render page 1 PDF to PNG (fitz/PyMuPDF) and actually look at full sheet +
   crops: front view, section, tables, title block, notes. Check for missing
   glyphs (□), overlaps, clipped sheet.
4. For geometry sets (gear polygons) optional shapely check:
   overlapping area ≤0.0004 mm² for each meshing pair (rounds to 0.0 at 3 decimals).
5. Reopen the saved DWG (`doc.Close(False)`; `app.Documents.Open(path)`) and
   verify the expected entities are really on disk; entity counts match.
6. For point imports, `validate_drawing.point_coordinates(nd)` then
   `compare_point_sets(actual, expected, digits=3)`: 582 actual and 581 unique
   triples matched source. Also confirm HUD text is gone and `MODEMACRO == ""`.

## 5. Progress / UX contract

- `CadProgress` anchor: above the drawing extents (e.g. y_max + ~194 model
  units for the survey import) so zoom-extents includes the HUD.
- Update `CadProgress` every 10–20 entities or per stage. `app.Update()` must
  be called after updating; a 0.02–0.05 s sleep between updates lets the canvas
  repaint. Without these the user sees nothing until script exit.
- Run the script as a DSH background job; read its output periodically and
  relay progress lines. Do not busy-poll with no sleep.
- Call `finish()` before `SaveAs`; then `app.ZoomExtents()` to frame the final
  sheet. On exception `fail(stage, exc)` leaves a readable HUD, then `close()`.
- The test's 582-point import showed green HUD text in the drawing at progress
  values from 9% to 100% and status bar via `MODEMACRO`. MODEMACRO is plain text
  (tested with Chinese and pipes `|`). HUD was a TEXT entity on layer `HUD`
  (later `PROGRESS`), removed before save; 0 HUD texts remained.
