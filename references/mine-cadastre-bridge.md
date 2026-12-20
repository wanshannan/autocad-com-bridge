# Mine-right boundary sheet — lean CAD bridge (mine-cadastre v1.1.0)

This is the integrated **autocad-com-bridge** entry point for the existing
`mine-cadastre-shp-export` v1.1.0 skill. The original skill stays standalone
and unchanged; its build/core scripts (MIT, Copyright (c) 2026 皖山｜Bryan) are
vendored unmodified under `scripts/mine_cadastre/` (`build_mine_shp.py`,
`_core.py`, `LICENSE`, `README.txt`). Dependencies are in
`requirements-mine.txt` (pyproj, pyshp, matplotlib).

## What gets optimized

Original standalone SKILL v1.1.0 full run writes ~27 files for one certificate:
4 shapefile sets (WGS84 + CGCS2000; face + points, each .shp/.shx/.dbf/.prj/.cpg),
CSV, KML, PNG, 使用说明.md, 2 ZIP, report. That remains the right choice when
you need a real奥维/SHP data package.

The integrated CAD workflow **defaults to exactly 2 files**:

```
<outdir>/<prefix>_矿权范围图.dwg
<outdir>/<prefix>_矿权范围图.pdf
```

Optional, only when requested:
`--report FILE` (lean JSON validation report), `--preview PNG`, `--dry-run`
(validate only, no CAD). Optional inputs from the same `mine.json` format.

## Command

```powershell
python <skill>\scripts\mine_boundary_sheet.py --config mine.json --outdir D:\out --autostart
```

- `--outdir` overrides `output.dir` from config; relative paths resolve against cwd.
- `--autostart` allows COM to start AutoCAD if it is not already running.
- Default overwrites a previous DWG/PDF after moving it to a timestamped `.bak-*` file.
  `--no-overwrite` refuses.
- `--dry-run` runs the strict conversion/area gate only; no AutoCAD needed.

## Data flow and guardrails

1. Load `mine.json`, run the **unmodified** vendored
   `build_mine_shp.main(cfg, outdir=<tempdir>, dry_run=False, strict=True)`.
   This is the same strict gate as `mine-cadastre-shp-export` v1.1.0:
   CRS/zone/central-meridian consistency, N/E magnitude, duplicate/self-intersection,
   block crossing, area ≤1% for total and per-block, bbox sanity; failure exits
   non-zero and no DWG is made. The 27-file full package is created only in a
   temporary folder and discarded after reading back the validated engineering
   SHP.
2. Read **CGCS2000 engineering SHP**:
   `<prefix>_矿区范围_CGCS2000_GK<zone>.shp` and
   `<prefix>_拐点_CGCS2000_GK<zone>.shp`.
   Coordinates: **X = easting E (工程、已剥带号), Y = northing N**; units metres.
   Never use the WGS84/Ovital package for CAD geometry. Never swap N/E (the
   mine config uses N,E; CAD uses X=east, Y=north).
3. Lay out an A2 (594×420 mm) sheet:
   - outer frame (10,10)–(584,410), header at y=379, right info panel x=400..584;
   - auto ground scale chosen from `[500,1000,1500,2000,2500,3000,4000,5000,7500,
     10000,15000,20000,25000,30000,40000,50000,75000,100000]` — first one whose
     data box fits 330×300 mm in the map window (18,48)-(396,378);
   - one closed polyline per block on `MINE-BOUNDARY` (no cross-block joining);
   - a circle + number per corner on `MINE-POINT` / `MINE-POINT-TXT`; number
     offset radially so it sits outside the polygon; per-block label
     `区块 n  area km2` at `Polygon.representative_point()`;
   - right panel: property info from `meta`, block area rows, full corner
     coordinate table (X=E, Y=N, 0.001 m), legend, 100 mm graphic scale bar
     (labels computed from actual scale), north arrow (coordinate Y direction);
   - header: title `minename 矿权范围图`, CRS/zone/CM/EPSG/scale, `zone_auto` note
     when applicable; four footer notes incl. data source, coordinate convention,
     not-a-mineral-body disclaimer and CAD test disclaimer; date.
4. Output the DWG with `acad.save_as`, set the plot scale using
   **`layout.UseStandardScale=False; layout.SetCustomScale(1, S)`** where
   `S = nominal_scale/1000` (metres per paper mm) e.g. 1:7500 → S=7.5. This is
   essential because AutoCAD 2022's `AcPlotScale` enum has no 1:7500 either;
   `standard_scale=32` etc. are invalid for this metre model. Then plot
   `ISO_full_bleed_A2_(594.00_x_420.00_MM)` via `acad.plot_pdf` with **no**
   `standard_scale` arg, save the DWG again, and optionally render preview.
   The layout access immediately after SaveAs may return RPC_E_CALL_REJECTED —
   the script wraps it in `acad.com_retry`.
   `ISAVEBAK=0` is set before drawing so the second save does **not** create
   an extra `.bak` file (verified: example output dirs after the final run
   have only DWG+PDF plus the explicitly requested report/preview).

## What is intentionally NOT written by the lean workflow

- No `.shp/.shx/.dbf/.prj/.cpg`, KML, CSV, 使用说明.md or ZIP.
- No separate WGS84 / Ovital deliverables, no loose PNG by default.
- If those are needed, keep using the standalone **mine-cadastre-shp-export**
  v1.1.0 skill; it remains installed and untouched. Its 25-case selftest still
  passes (we re-ran it: 25 passed / 0 failed on 2026-12-19).
- The full `mine.json` data and validated numbers are still printed to stdout;
  pass `--report` for the JSON audit trail.

## Tested examples (2026-12-19)

All five bundled example configs ran through the lean workflow in AutoCAD 2022
(plain profile, not CASS), strict gate passed; render previews were reviewed:

| example | blocks / corners | chosen scale | note |
|---|---:|---:|---|
| example-4-corners | 1 / 4 | 1:7500 | mining, projected N/E |
| example-6-corners | 1 / 6 | 1:7500 | mining, projected N/E |
| example-3-blocks-gk | 3 / 14 | 1:30000 | multi-block, long table |
| example-exploration-lonlat | 2 / 8 | 1:15000 | exploration, lonlat, auto zone 37 (warning kept) |
| example-multi-block-gk | 2 / 8 | 1:10000 | independent blocks |

Output directories in this run: `output/mine_boundary_test/example4`,
`/example6`, `/example3`, `/exploration`, `/multiblock`; each has the requested
DWG+PDF and (for the test run) validation.json + preview.png.

## Edge notes

- SHX `txt.shx+gbcbig.shx` does not reliably render `km²`/en dash; write `km2`
  and ASCII `-`. (The drawing uses km2; formal surveying text still should be
  reviewed.)
- Chinese `AddText` style should be set per entity (`StyleName='GB'`).
- This is a CAD presentation of the certificate/validated data, not a legal
  boundary determination or survey-grade deliverable. Check the certificate
  and official data. For exploration/wgs84 inputs, follow the original skill's
  caveats on auto-zone and datum.
- If the mine config has more than many dozen corners the right-panel table
  shrinks row height; inspect the rendered sheet before delivery (the
  standalone skill + its CSV remain the complete-data deliverable).
