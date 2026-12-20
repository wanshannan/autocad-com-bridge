# Additional two-period sources → DSM (`scripts/source_to_dsm.py`)

Validated 2026-12-20.  This is the adapter layer for sources other than a
DJI Terra `map/dsm.tif`: convert one period to a derived DSM GeoTIFF, then feed
the two derived rasters to `two_period_volume.py` exactly like normal DSMs.
No AutoCAD/COM is involved.

```powershell
python <skill>\scripts\source_to_dsm.py `
  --source E:\...\矿山采场2603\models\pc\0\terra_las `
  --out D:\derived\2603_las.tif --crs EPSG:4548 --resolution 0.5 --agg median

python <skill>\scripts\two_period_volume.py `
  --a D:\derived\2603_las.tif --b D:\derived\2609_las.tif `
  --outdir D:\out\las_volume --boundary的范围.3ds --boundary-crs EPSG:4548 `
  --skip-auto-check --export-shp
```

`--source` may also be a Terra project directory when it exposes one unique
product kind.  Every converter writes `<out>.tif`, `<out>.prj`, and
`<out>.source.json` (source files, points, transform/origin, grid, aggregation,
runtime, method note).  `--crs` defaults to EPSG:4548 in this module; pass the
true projected CRS for other datasets.  Default sampling resolution 0.5m,
default aggregation median.

## Supported adapters

| Source | Reader / coordinate handling | Surface construction |
|---|---|---|
| **LAS** `.las` file / `terra_las` folder | `laspy`: scaled XYZ from header; use given CRS | per-cell median height. 0.5m tested |
| **PLY** `.ply` / `terra_ply` / `terra_point_ply` | `plyfile`; Terra PLY is local metres. Adds `SRSOrigin` from nearby `terra_osgbs/metadata.xml`. Vertex-only mesh / colored point clouds accepted. | per-cell median. Use 2m for sparse `terra_ply` mesh vertices. |
| **OSGB** `terra_osgbs` / `Block.osgb` | optional `alosg` reader; walks actual OSGB leaf tiles via `find_leaves`, skips external PagedLOD parents to avoid double counting; adds `SRSOrigin` | each geometry's vertices **plus one centroid per triangle**; median per cell. Slow (20–75s per period). 2m recommended for full coverage |
| **3D Tiles `.pnts`** (`terra_pnts`) | walks nested `tileset.json` and transforms; `POINTS_LENGTH` feature table, raw float POSITION; ECEF→EPSG:4548 via pyproj | all ADD-refinement point levels; 0.5m median |
| **3D Tiles `.b3dm`** (`terra_b3dms`) | walks hierarchy and keeps leaf b3dm only (REPLACE tree), decodes KHR_draco_mesh_compression via DracoPy; ECEF→EPSG:4548 | Draco mesh vertices + triangle centroids; 2m recommended（0.5m can leave gaps） |
| **CASS DAT/TXT** `.dat` / `.txt` / `.csv` | text rows `点号,编码,Y(东),X(北),高程`; 3DMine zone prefix is auto-removed when easting > 10,000,000 (e.g. 39607651.126→607651.126); `--east-prefix` override | Delaunay TIN + linear interpolation **inside hull only**, no extrapolation. 0.5m tested. One file per run. |

Other choices: `--agg mean|median|max|min` for point binning; `--origin x,y,z`
override for PLY position; `--overwrite`.
No file is overwritten unless `--overwrite` is passed.

## What was tested (real data)

All volumes below use the supplied `11土石方计算范围.3ds` boundary
(area 0.026026613 km², `--boundary-crs EPSG:4548`) unless noted.  The reference
from the Terra `map/dsm.tif` workflow (2603→2609) is **−47,047.76 m³**,
lowering 50,353.09 / raising 3,305.33.

| Source used for A/B | A→B | n points / samples | Input grid | volume area km² | net m³ | vs DSM | verification |
|---|---:|---:|---:|---:|---:|---:|---|
| DSM (reference) | 2603→2609 | 0.05m raster | 0.05m | 0.026014 | −47,047.76 | — | warn (given vs auto IoU 0.443) |
| **LAS** `terra_las` ×2/×4 files | 2603→2609 | 15,436,703 / 15,053,450 | 0.5m | 0.026026 | **−46,944.33** | 0.22% | pass |
| **3D Tiles pnts** `terra_pnts` | 2603→2609 | same points | 0.5m | 0.026026 | **−46,944.46** | 0.22% | pass |
| **3D Tiles b3dm** leaf Draco meshes | 2603→2609 | ~12.66M / 15.43M vertices+centroids | 2m | 0.026036 | **−46,812.38** | 0.50% | pass |
| **OSGB** vertex+triangle-centroid mesh | 2603→2609 | 12,659,718 / 15,427,672 | 2m | 0.026036 | **−46,875.97** | 0.37% | pass (0.5m coverage was only66.2%) |
| **PLY** 2607 `terra_ply` → 2609 `terra_point_ply` | 2607→2609 | 3,701,325 / 15,053,450 | 2m | 0.025656 | **−19,439.34** | 1.91% vs DSM 2607→2609 −19,818.21 | pass |
| **CASS DAT** `29期坐标1`→`29期坐标2` | 29期1→2 | 1,230→488 points (duplicate XY averaged) | 0.5m TIN | 0.024198 | **−36,751.02** (lower 43,646.77 / raise 6,895.76) | n/a (different historical dataset) | pass |

- CASS common boundary for the test was the intersection of the two valid TIN
  masks (`cass29_1_2_common_area.geojson`, **not** a permitted boundary): area
  0.024198 km², coverage 99.87%.
- Third CASS file `20150206(测量坐标).txt` parsed as 443 points and its TIN was
  built. Comparisons with it over the 29期1/2 boundary showed only ~79%
  coverage (warning) because that boundary was not made for the third file;
  its period semantics must be confirmed rather than assumed.
- LAS/PLY/OSGB/3D Tiles point data are **raw surface samples**.  They include
  vegetation/equipment/noise and have not been ground classified.  Median or
  centroid point sampling is not equivalent to a Terra DSM or a survey DTM.
  Use the source point cloud as the authority and inspect the derived map.
- OSGB and b3dm meshes: at 0.5m spacing vertex sampling left holes; centroid
  sampling plus 2m grid filled enough to pass boundary coverage.  If another
  mesh is sparser, increase `--resolution` or prefer `terra_pnts`/LAS.
- OSGB uses optional `alosg` (the package's optional geopandas import may be
  incompatible with the local numpy; the adapter ignores that optional path
  and uses the compiled core). Its native reader logs are noisy; run in
  background. Typical OSGB run 20–75s per period.
- Dependencies (added to `requirements-volume.txt`): laspy, plyfile, DracoPy,
  alosg (optional), scipy (TIN), plus existing rasterio/numpy/pyproj.

This extends source coverage; it does not change the supplied-boundary rule:
use the user-provided boundary for volume, validate it, and keep automatic DOM
boundary as trial-only unless no boundary was supplied.
