# Survey DAT → contours: CASS11 native vs CAD-direct (validated 2026-12-19)

Input: `复件2 从施工招标图中获取.dat`, CASS `点号,编码,东坐标,北坐标,高程`,
582 rows, **581 unique XYZ**, Z 142–342 m, SHA-256
`c8f8d6e239f30aab6c7391e2988cefbba76ae07e38d315de6bec02400782a669`.
The file did not state its coordinate system/datum; keep source X/Y unchanged.
All numbers below are from the two complete test runs, not estimates.

## A. CASS11 native route (zones/commands observed)

Environment: CASS11 For AutoCAD 2022 11.0.0.8, profile `/p Cass11`; wait until the
main window is `南方CASS11 - [Drawing1.dwg]` before attaching. See the CASS
section of `hard-won-quirks.md` for the hypervisor/Safengine fix and profile
restore. `doc.SendCommand` blocks while a CASS command waits for prompts;
run it in a background job and answer prompts through CUA window-level keys.
The CASS dialogs often ignore `FILEDIA=0`.

### 1. `ZHKZD` — elevation points

`doc.SendCommand("ZHKZD\n1\n")` → command line prints
`(1)高程点(2)水深点(3)海图注记`, accepts 1. Then:

1. `是否展开高程值为0的点[(0)否/(1)是]:<0>` → Enter (we used default no-zero).
2. `输入坐标数据文件名` dialog → choose the `.dat` path (ASCII copy is easier).
3. `ZHKZD 绘图比例尺 1:<500>` → Enter accepts 1:500.
4. `ZHKZD 注记高程点的距离(米)<直接回车全部注记>:` → Enter annotates all.
5. Output: `已展点582个。` / `结束 !`. Result **582 AcDbBlockReference on GCD**
   (these are CASS's elevation-point blocks, not AcDbPoint entities).

### 2. `LINKSJX` — build the triangle network

`doc.SendCommand("LINKSJX\n")` opens a **建立DTM** dialog (radio: 由数据文件生成 /
由图面高程点生成; 结果显示: 显示建三角网结果 etc.).

- Pick `由图面高程点生成`, leave `显示建三角网结果`, OK.
- Prompt: `请选择:[(1)选取高程点的范围/(2)直接选取高程点或控制点]<1>` → `2`.
- `选择对象:` → type `all` → **找到 582 个** → Enter to confirm.
- Output: `连三角网完成! 共 1146 个三角形`.
- Result: **1146 AcDb3dPolyline on SJW**.

### 3. `DZX` — draw contours

`doc.SendCommand("DZX\n")` opens `绘制等值线` dialog.

- min/max fields 142 / 342 m are read-only.
- **等高距** field default `1.0`; set `2.0` through ValuePattern (was writable).
- default fitting radio is **三次B样条拟合** (other choices included 不拟合（折线）,
  张力样条拟合, SPLINE拟合); default "显示..." etc was left alone.
- OK → command prints `绘制完成!`.
- Result: **161 AcDb2dPolyline on DGX**, 99 levels: 144,146,...,340 m
  (342 m is data max, not an emitted contour), 55 closed, 8537 vertices,
  CASS `Length` property total **108,546.371 m**.
- The CASS vertex chord polygon totals **114,570.078 m** (not the `Length`
  property). Use vertex geometry for apples-to-apples comparison. The default
  fit is visibly smooth. CASS's `GetBulge` calls returned "输入无效", so we
  could not inspect its bulge; do not assert the exact meaning of Length.
- A LISP `entget`/`vlax-curve-*` probe on these CASS polylines crashed
  `adapter_autocad.arx` (Application Error 1000, 0xc0000409). Save the DWG
  and extracted numbers **before** any exploratory probes. Reopening the saved
  DWG in plain AutoCAD worked.
- To make a contour-only plot: set `GCD` and `SJW` layers `LayerOn=False`, save
  a copy, then plot; leave original raw DWG untouched.

### CASS layers/commands reference

Read menu macros from `...\system\MenuGroup.cui` (`MenuMacro > Macro > Name /
Command`). Confirmed macros: `zhkzd;1;` 展高程点, `zhdm;2;` 展点号,
`zhdm;3;` 展点代码, `zhdm;4;` 展点位, `LINKSJX` 建立三角网, `dzx` 绘制等高线.
Other useful names were found but not tested: `dgxguolv` 等值线过滤,
`pltrdgx` 批量修剪等高线, `dgxtf` 等高线法土方计算, etc.

## B. CAD-direct route that matches CASS's geometry

For scripts use `scripts/contour.py` (validated functions). The complete
project-specific sheet example is `output/tools/build_cad_contours_sheet.py`.

1. Read the 582 rows; de-duplicate exact XYZ → 581 points (keep count 582 in
   reports; point 371/392 are identical).
2. **Subtract the XY mean before `scipy.spatial.Delaunay`**. Without shifting,
   Qhull returned 1124 triangles (numeric precision at 39.6 million) — wrong.
   With the shift: **1146 triangles, exactly equal to CASS LINKSJX** (set
   comparison at 3 decimals). No need to mimic CASS's TIN; it is the same set.
3. `matplotlib.tri.Triangulation(...).tricontour(levels=range(144,341,2))`:
   after dropping 1-point pieces, **162 valid paths** (CASS 161), and
   **raw clean length 114,549.844 m** (CASS vertex geometry 114,570.078 m;
   difference 20.235 m concentrated only in the 160 m level).
4. **Clean the tricontour spur**: at 340 m, matplotlib produced a trailing
   `... F→G→F` duplicate after the level hit a data vertex. While the final
   point equals any earlier point (tolerance 1e-7), drop only final points.
   This makes 340 m 143.430 m and matches CASS; after that only 160 m differs
   (CASS open 1088.947 m vs CAD closed 1068.713 m).
   Do not use "cut back to the first duplicate" (it over-trims); drop only the
   trailing duplicate/reversal.
5. **Smooth**: Chaikin corner cutting 3 rounds (quadratic B-spline limit) on
   each path — round corners with no interpolation overshoot. Before smoothing
   114,549.844 m → after **110,129.062 m**, 66,200 vertices, 162 paths; this is
   +1.46% vs CASS `Length` 108,546.371 m (raw comparison was +5.61%).
   It is not CASS's cubic B-spline implementation; geometry only needs to be
   close, not identical.
6. **Contour labels**: use `contour.pick_index_labels` — exactly multiples of
   10 m (150…340), one per index path with length ≥70 m, 30 labels. Candidate
   positions = 7 arc-length fractions × both sides; pick the one with maximum
   minimum distance to all other contour lines. We used text height 5.2 m
   (=2.6 mm at 1:2000), rotation along tangent made upright (angle in
   [−90,90]), offset 5.2 m. Worst clearance on this set 1.12 m.
7. **A2 sheet (model coords in metres)**: sheet = 594×420 mm; border
   (10,10)–(584,410), top legend strip from y=360, title block (10,10)–(584,62)
   with divider at x=288 and 4 rows. Data centred at sheet centre with
   `paper_mm -> model = BASE + mm*2.0`. Draw legend, 100 mm graphic scale bar
   (0–200 m; 25 mm=50 m), north arrow and title fields. Widen lines: basic
   0.25 mm, index 0.50 mm. Tested text heights: main title 5.2 mm, body 2.8–3.1
   mm. ASCII hyphen `-` is safe; en dash `–` showed as `?` with
   txt.shx+gbcbig.shx. `DWG` UI / lineweights: set layer Lineweight; plotting
   with monochrome.ctb and PlotWithLineweights.
8. **Plot-scale gotcha**: AutoCAD 2022's generated `AcPlotScale` enum has
   **no 1:2000 value** (`32` is `ac100_1`). With model in metres a field
   `1:2000` is `1 paper mm = 2 model units = 2 m`, so set custom:
   `layout.UseStandardScale = False; layout.SetCustomScale(1, 2)` and call
   `acad.plot_pdf(doc, pdf, media="ISO_full_bleed_A2_(594.00_x_420.00_MM)")`
   **without** a `standard_scale=` argument. We verified: PDF page
   1684×1191 pt = 594.08×420.16 mm; drawing union 573.96×399.92 mm = border.
   `standard_scale=32` gave a 100×-at-100:1 crop; `SetCustomScale(1,2000)`
   produced a dot. Save DWG after plotting so the layout keeps the custom scale.
9. `doc.SetVariable("TEXTSTYLE","GB")` raised a COM error in this build; assigning
   `entity.StyleName="GB"` per text (after `acad.ensure_text_style`) worked.
   If `StandardScale` starts 0 = fit; use the custom scale branch above.

## C. Comparison verdict (same 582-point dataset, interval 2 m)

- TIN triangle sets: equal (1146).
- Elevation levels: same 99 (144…340 m).
- Vertex/polyline lengths: after the 340 m spur cleanup, 98 of 99 levels match
  to <0.01 m; only 160 m differs by 20.235 m (open/closed and start point).
- Path counts: CASS 161 vs CAD 162; closed CASS 55 vs CAD 57; the 144 m level
  has two CAD closed loops vs one CASS polyline (perimeter equal, 299.937 m).
- CASS path attributes vs vertex geometry differ; do not compare `Length`
  to an unfitted CAD line total without noting it.
- Both output to A2, 1:2000, with contours on DGX-like layers. The CASS native
  result remains the survey-authoritative deliverable; CAD direct is a
  cross-check/automation alternative and still needs a coordinate-system note.

## D. Files from the validated run (project workspace)

- `output/contour_compare/CASS11_native_contours_2m.dwg` — raw CASS: 582 GCD
  blocks + 1146 SJW 3d polyline + 161 DGX 2D polyline.
- `..._contour_only.dwg` / CASS pdf/png — contour-only A2 map.
- `output/contour_compare/CAD_direct_contours_2m.dwg` — unfitted CAD TIN result.
- `output/contour_compare/CAD_aligned_contours_2m_A2.dwg/.pdf/.png` — aligned
  CAD sheet with Chaikin, A2 frame, scale, labels.
- `output/contour_compare/README_CAD_ALIGNED.md`, `contour_comparison.json`,
  `CAD_aligned_contours_2m_A2_metrics.json` — numbers and layout details.
