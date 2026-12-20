# Hard-won quirks — AutoCAD 2022 `24.1s (LMS Tech)`, Windows, win32com

These were observed during two real COM drawing runs (a planetary gear assembly
and a 582-point CASS `.dat` import). Read this before writing a new builder.

## COM busy: retry the right unit

`被呼叫方拒绝接收呼叫` is `RPC_E_CALL_REJECTED` (`-2147418111`). It appeared:

- right after `Documents.Add()` while the new document was initialising
  (on `doc.SetVariable`, `doc.Layers.Add` / `Layers.Item`);
- after ~375 entities and `ZoomExtents` (on `doc.GetVariable("EXTMIN")` and
  `doc.SaveAs`);
- during the 582-point import (on `app.Update`, a few times).

Fix: `acad.com_retry(fn, what, tries=30, delay=1.5)` around **an idempotent
whole operation**. Do not blindly retry a `Documents.Add()` or entity creation
if it may have already succeeded — check object/document counts first.

```python
acad.com_retry(lambda: doc.SaveAs(path), "SaveAs")
acad.com_retry(lambda: app.ZoomExtents(), "ZoomExtents")
acad.com_retry(lambda: doc.GetVariable("EXTMIN"), "EXTMIN")
```

After `Documents.Add`, call `new_document()` (which re-reads `ActiveDocument`)
and then use `com_retry` around setup calls; one real run was still busy for
one setup call a second after the new doc became active.

A stale `EXTMIN` can show a temporary nonsense value (e.g. y=-1.72) while
AutoCAD is busy. Wait/retry, or read it again after idle; check per-entity
`GetBoundingBox()` to find real outliers.

## Dimensions ignore the current DIMTXT/DIMLFAC variables

In this build `AddDimRotated` snapshotted the *stored* ISO-25 style values:

- `doc.SetVariable("DIMLFAC", 2.0)` read back 2.0, but the newly created
  dimension had `LinearScaleFactor == 1.0` and the PDF showed 122 / 31.5 / 30
  instead of 244 / 63 / 60.
- `doc.SetVariable("DIMTXT", 3.5)` read back 3.5, but a new dim had
  `TextHeight == 2.5`; `TextGap` was 0.625 (desired 1.2), etc.

Apply overrides **per dimension**:

```python
d = ms.AddDimRotated(p1, p2, dimlinepoint, rotation)   # AddDimLinear absent
d.Layer = "DIM"
d.TextPrefix = "%%c"          # diameter symbol for an overall linear dimension
acad.style_dimension(d, linear_scale=2.0, text_height=3.5)
# sets LinearScaleFactor, TextHeight, TextGap, ExtensionLineOffset,
# ExtensionLineExtend, ArrowheadSize, TextStyle, Update
print(d.Measurement, d.LinearScaleFactor)  # 244.0, 2.0 after style_dimension
```

`SetVariable("DIMDSEP", 46)` failed with `设置系统变量时出错` in this build.
`DIMCLRD` etc. also did not propagate to new dims; set per-dim if needed.
The 1:2 drawing used model space in paper millimetres:
geometry multiplied by 0.5, `LinearScaleFactor=2`, then plot at
`StandardScale=16` (1:1) on A2 so paper text stays at printed size.
Alternative: draw full-size in model space, set dimension linear factor 1 and
plot at 1:2 (`standard_scale=17`) — not tested for the whole sheet here.

## Document and plot APIs

- `Documents.Add()` can return a method proxy; after `Add`, read
  `app.ActiveDocument` and require `app.Documents.Count > before` and
  `ModelSpace.Count == 0`. Do not call Add again in a retry loop.
- Document switching changed the window bounds reported by CUA in this
  environment (screenshots then failed with 0x80070057) — use COM reads for
  validation; do not depend solely on a screenshot.
- `acad.ZoomExtents` does not exist. Use `app.ZoomExtents()`.
- `win32com` sometimes exposes different attribute casing after generated
  wrappers exist: `layer.color` (lowercase) instead of `layer.Color`,
  `TextStyle.Width` (not WidthFactor), layer `Plottable` (not Plot).
  `acad._set_prop` / `_get_prop` try both spellings.
- To read `TextString` / `Coordinates` from `ModelSpace.Item(i)` use
  `win32com.client.dynamic.Dispatch(o._oleobj_)`; the item may be a generic
  `IAcadEntity` with no such attribute. `ObjectName`, `Handle`, `Layer`,
  `GetBoundingBox()` did work on the generic wrapper.
- `doc.SaveAs()` may overwrite without a temp guard. `acad.save_as()` refuses
  existing targets by default; `overwrite=True` backs up the old file first.
- `plot_pdf` writes to a unique `.tmp-*.pdf`, waits for a nonempty file, then
  `os.replace`s the target. Default `overwrite=False`. PDF pages rendered from
  `DWG To PDF.pc3` on full-bleed A2 measured 1684×1191 pt (594.08×420.16 mm).

## Plot values observed

From the AutoCAD 2022 type library (`EnsureDispatch(app)` constants):

| Constant | Value |
|---|---:|
| `acDisplay` / `acExtents` / `acLimits` / `acView` / `acWindow` / `acLayout` | 0/1/2/3/4/5 |
| `acScaleToFit` | 0 |
| `ac1_1` / `ac1_2` / `ac1_4` / `ac1_5` / `ac1_10` | 16 / 17 / 18 / 19 / 21 |

`layout.StandardScale` is where to put that value. `layout.PlotType=1` means
extents. Canonical A2 names include
`ISO_full_bleed_A2_(594.00_x_420.00_MM)` and `ISO_A2_(594.00_x_420.00_MM)`.
Calling `layout.GetCanonicalMediaNames()` before setting a valid `ConfigName`
returned 0 names; set `ConfigName="DWG To PDF.pc3"` then
`RefreshPlotDeviceInfo()` first. Style tables include `monochrome.ctb`.

## Text, fonts, geometry

- `txt.shx` + `gbcbig.shx` rendered Chinese fine in TEXT and in monochrome plot.
  Set `style.fontFile`, `BigFontFile`, `Height=0`. `WidthFactor` does not exist
  on `IAcadTextStyle`; the property is `Width`.
- My own text-width estimator is approximate: `h * 1.0` for non-ASCII and
  `h * 0.56` for ASCII. It was adequate for column layout/wrap; final check
  is `validate_drawing.text_box_overflows()`, which caught a date string
  ending at x=486.1 past the title-block boundary x=484.
- Use AutoCAD control codes `%%c` (Ø), `%%d` (°), `%%p` (±) inside TEXT.
  `°` also rendered directly; control codes are safer in SHX fonts.
- Filled arrowheads: `ms.AddSolid(P(tip), P(s1), P(s2), P(s2))` worked.
- `AddLightWeightPolyline(VARIANT(VT_ARRAY|VT_R8, flat))` + `.Closed=True`
  handled a ~1,400-vertex ring tooth boundary without trouble. Polyline is 2-D
  (x,y pairs); `AddCircle` centre is 3-D; `AddPoint` takes the 3-D x,y,z.
- For the tested NGW set m=3, z_s=18, z_p=24, z_r=66, alpha=20°, ha*=1,
  c*=0.25, x=0: d=54/72/198, da=60/78/192, df=46.5/64.5/205.5, a=63,
  i=1+66/18=4.667, z_r=z_s+2z_p, (z_s+z_r)/3=28 integer, adjacent condition
  2a·sin60°=109.1 >78. `gear.py` returns the point loops. In this geometry
  with 3 planets at 90/210/330°, sun/ring tooth centres at beta and planet
  phase = beta+180°+180/z_planet, shapely intersection area was ≤0.0004 mm²
  (rounds to 0.0 at 3 decimals) for every pair. In a section view the teeth were simplified to the pitch circle
  (noted on the sheet); don't claim a manufacturing-accurate section.
- `zone prefix 39` easting 39607765.065 + northing 3384047.608 read as
  39,607,765.065 and 3,384,047.608 in metres; 582 points, 1 duplicate triple
  (371/392), 581 unique. Raw value preserved; no datum stated in the file.

## Python / environment

- PowerShell 5.1 here; `ProcessStartInfo.ArgumentList` does not exist. Use
  `Start-Process -RedirectStandardOutput/-RedirectStandardError` or direct
  `python script.py` (printed via PowerShell after exit).
- Paths contain Chinese, spaces and commas; always pass via `pathlib.Path` /
  `-LiteralPath`, never split on commas/whitespace.
- The skill was installed at `%USERPROFILE%\.dsh\skills\autocad-com-bridge`;
  changing SKILL.md refreshed the DSH catalog without a restart (watcher).
- `.pyc` caches from importing the helper modules are not source; remove
  `scripts/__pycache__` before repackaging.

## CASS11 native profile — Safengine hypervisor block and working COM import (2026-12-19)

- CASS11 For AutoCAD 2022 (11.0.0.8) is installed at
  `C:\Program Files\CASS11 For AutoCAD 2022`. Its desktop shortcut starts
  `acad.exe /p Cass11 /nologo acadiso.dwt` with working directory
  `...\CASS11 For AutoCAD 2022\system`.
- **If Safengine says `请不要在虚拟机中运行此程序。`**: this machine's MSI
  board + Windows VBS made it look virtualised. `HypervisorPresent=True`,
  `VirtualizationBasedSecurityStatus=2`, and the optional features
  `Microsoft-Hyper-V-All`/`HypervisorPlatform` were enabled. Turning
  Memory Integrity off + reboot alone did NOT clear it (VBS stayed 2).
  As administrator: `bcdedit /set hypervisorlaunchtype off`, then reboot →
  `HypervisorPresent=False`, VBS 0 → CASS11 starts normally. This disables
  Hyper-V/WSL2/Sandbox until re-enabled with
  `bcdedit /set hypervisorlaunchtype auto` + reboot. Ask the user before
  changing these system settings.
- `/p Cass11` persists as the active AutoCAD profile (registry
  `HKCU\Software\Autodesk\AutoCAD\R24.1\ACAD-5101:804\Profiles` default becomes
  `Cass11`). Restore that default to `<<未命名配置>>` when done; otherwise a
  plain `Dispatch` will try the CASS profile.
- After the launch wait until the main window title is `南方CASS11 - [...]`
  (about 8–15 s). Early `GetActiveObject` may return MK_E_UNAVAILABLE; after
  load, `acad.connect(autostart=False)` attaches. MENUNAME is
  `C:\Program Files\CASS11 For AutoCAD 2022\system\acad`. `app.MenuGroups`
  can still list only ACAD/APPMANAGER/FEATUREDAPPS — CASS menus are merged
  into ACAD, so do not conclude CASS is absent from MenuGroups alone.
- Wait for the CASS title before sending commands. An early general LISP probe
  was followed by an `adapter_autocad.arx` crash; after the title appeared,
  harmless LISP via `doc.SendCommand` succeeded.
- **Verified ZHDM flow**:
  1. `doc.SendCommand("ZHDM\n")` — this blocks inside COM until the whole
     interactive command ends. Run it in a background job.
  2. After transient zoom lines, prompt `ZHDM 绘图比例尺 1:<500>`;
     Enter accepts the default 1:500.
  3. A modal `输入坐标数据文件名` file dialog opens. Use CUA window keys:
     Alt+N focuses the filename field, Ctrl+A, Backspace, paste the path,
     Enter (sometimes an extra Enter accepts an autocomplete suggestion).
     An invalid name opens a message box with the SAME title, showing e.g.
     `2000\r\n找不到文件。` or the selected desktop item; dismiss via its
     `确定` button. CUA screenshots of these dialogs can fail — UIAutomation
     (`System.Windows.Automation` via PowerShell) can read them.
  4. On success command line prints `已展点582个。` and `结束 !`;
     `doc.GetVariable("LASTPROMPT")` was `'结束 !'`, CMDACTIVE 0.
- Result on the 582-row source: **582 AcDbPoint + 582 AcDbText**, both on
  layer `ZDH`. Point coordinates (x,y,z) match source at 0.001 m (581 unique
  triples); label strings are exactly `1`..`582`. `zhdm` option 2 = 展点号;
  point Z is still stored, but only point-number TEXT is created. Other menu
  macros in MenuGroup.cui: `zhkzd;1;`=展高程点, `zhdm;3;`=展测点代码,
  `zhdm;4;`=展测点位.
- Use CASS's standard layers (e.g. ZDH) if the deliverable should follow CASS.
  The saved result of this verified run:
  `output/cass_test/CASS11_zhdm_2011_招标图坐标点.dwg` (+ pdf/png/report).

## Survey TIN / contours / A2 sheet (validated 2026-12-19)

The full prompt sequence and comparison numbers are in
`references/cass-contours.md`. Key traps distilled here:

- **CASS native contour route** (`ZHKZD` → `LINKSJX` → `DZX`):
  `ZHKZD` asks zero-elevation filter (default 0), file dialog, scale 1:500,
  annotation spacing (Enter = all) → 582 GCD **block references**.
  `LINKSJX` opens 建立DTM; select 由图面高程点生成 → option 2 → `all` 582 →
  `连三角网完成! 共 1146 个三角形` (SJW 3D polylines). `DZX` dialog: set
  等高距 to 2.0 (default 1.0), default 三次B样条拟合; → 161 DGX 2D polylines
  at levels 144..340, 55 closed, 8537 vertices. `FILEDIA=0` does NOT suppress
  CASS's file dialog. Save before exploratory probes — a LISP entget/vlax
  probe crashed `adapter_autocad.arx` (c0000409).
- **Delaunay** must be on shifted XY. Raw easting/northing (~39.6 million)
  made Qhull return 1124 wrong triangles; subtract mean → 1146, exactly equal
  to CASS LINKSJX. `scripts/contour.py` wraps this.
- **matplotlib spur**: at the 340 m level tricontour made a trailing
  F→G→F duplicate. Drop trailing points while last equals an earlier vertex
  (do NOT truncate to the first duplicate). After cleanup only the 160 m
  level differs from CASS (20.235 m, open vs closed); all other levels
  vertex-length-match within 0.01 m.
- **Chaikin 3×** rounds corners without overshoot; 66,200 vertices,
  110,129.062 m vs CASS `Length` 108,546.371 m (+1.46%). Use vertex geometry
  for comparison; CASS's `Length` is 5.26% below its own vertex chord total.
- **Plot-scale trap**: AutoCAD 2022 `AcPlotScale` has no 1:2000
  (`32 = ac100_1`). In a metre-unit model, set
  `layout.UseStandardScale=False; layout.SetCustomScale(1,2)`, then call
  `acad.plot_pdf(...)` with no `standard_scale` argument. This produced an
  A2 1684×1191 pt PDF and a 573.96×399.92 mm border union. `standard_scale=32`
  gave a 100× crop, `SetCustomScale(1,2000)` a dot. Save after plot.
- Use ASCII hyphen not en dash in SHX Chinese text (en dash → `?`),
  set `entity.StyleName='GB'` per text (the `TEXTSTYLE` setvar failed), and
  keep contour lineweights 0.25 mm (basic) / 0.50 mm (index, every 10 m).
- Check index-contour labels with `contour.pick_index_labels`: 30 labels
  (all≥70 m index paths), worst clearance 1.12 m, text height 5.2 m=2.6 mm.

## Terra DSM / two-period volume, verified 2026-12-20

- **Do not trust `ds.crs.to_epsg()` on DJI Terra `dsm.tif`.** GDAL read the
  tested TFW/TIFF CRS as a stripped `LOCAL_CS["CGCS2000 / 3-degree ..."]`
  (no datum, not projected).  The sibling `map/dsm.prj` contains the full
  `PROJCS[... AUTHORITY["EPSG","4548"]]` WKT; `pyproj.CRS.from_wkt(prj)` gives
  EPSG:4548 and correct axis/projection.  `two_period_volume.py` reads the
  `.prj` sidecar first and keeps `ds.crs` object only for same-CRS raster
  reprojection.  Passing `ds.crs.to_wkt()` to pyproj yields a false/unusable
  projected CRS.
- The machine environment here had `GDAL_DATA` and `PROJ_LIB` pointing at
  `C:\Program Files\GEOVIA\Surpac\...\gdal_data`; rasterio `CRS.from_epsg(4548)`
  emitted `PROJ: proj_identify ... DATABASE.LAYOUT.VERSION.MINOR = 2` and
  `to_epsg()` returned None.  Using CRS objects already read from the source
  raster, and pyproj for the `dsm.prj` WKT, worked.  Avoid forcing EPSG strings
  through rasterio's `src_crs="EPSG:..."` path without checking this.
- Terra `map/dsm.tif` valid footprints: 2607 73,698,547 valid pixels =
  0.185723 km²; 2608 66,139,664 = 0.169341 km²; intersection at 0.05 m grid
  = 66,643,943 px = **0.1666098575 km²**.  The report's `covered_area` uses
  this data-valid mask, not the source raster rectangular bounds.
- Two-period elevation difference is a **surface** difference.  Raw common-
  valid area mean Δz −0.1963 m, median +0.0084 m, net −32,711.39 m³ but it
  includes vegetation/road noise.  A DOM-only bare-ground boundary (ExG<0.08,
  8m elliptical opening, largest component + holes filled, union both periods,
  0.4m simplify) produced 0.053279 km² and −12,601.70 m³; per-period boundary
  IoU 0.98016.  This is a trial/review boundary, not statutory.
- Rasterio `np.nanmean` over all-NaN edge blocks emits a RuntimeWarning that
  PowerShell surfaces as stderr; compute sums/counts explicitly to keep the
  background job clean.  Boundary GeoJSON `crs` `urn:ogc:def:crs:EPSG::4548`
  is handled; KML is WGS84 and SHP `.prj` from Terra is full WKT.
