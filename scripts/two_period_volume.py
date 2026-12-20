#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Two-period earth-surface volume change on DJI Terra / georeferenced DSM rasters.

Two boundary modes:
  * --boundary FILE  : use the supplied polygon; validate it and report a
                       verification status.  It is never replaced by an
                       automatically derived boundary.  If the polygon only
                       partly overlaps the common valid DSM area, volume is
                       reported on the covered part and the shortfall is flagged.
  * no --boundary    : derive the excavation footprint automatically from the
                       two orthophotos (DOM): ExG bare-ground segmentation,
                       opening, largest component, fill holes, union of both
                       periods, vector polygon.  This is a trial boundary, not
                       a permitted/design boundary.

The change is defined as delta = z_B - z_A on a common metric grid.  Positive
net change means the later surface is higher; negative means it is lower.
DSM includes vegetation, stockpiles and equipment: this is not an in-situ
ore reserve or a legally certified quantity.

Example:
  python two_period_volume.py --a "E:\\...\\矿山采场2607" ^
      --b "E:\\...\\矿山采场2608" --outdir D:\\out\\auto_test

  python two_period_volume.py --a ... --b ... --outdir D:\\out\\given_test ^
      --boundary boundary.geojson

Run this file directly; it has no AutoCAD/COM dependency and can run headless.
"""
from __future__ import annotations

import argparse
import json
import math
import re
import sys
import time
import traceback
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np

sys.stdout.reconfigure(encoding="utf-8")
sys.stderr.reconfigure(encoding="utf-8")


SCHEMA = "autocad-com-bridge.two_period_volume/1.0"
ALGORITHM = "dom-exg-v1"

DEFAULT_AUTO_RES_M = 1.0
DEFAULT_EXG_THRESHOLD = 0.08
DEFAULT_OPENING_RADIUS_M = 8.0
DEFAULT_SIMPLIFY_M = 0.4
DEFAULT_MIN_COVERAGE = 0.98
DEFAULT_MIN_AUTO_IOU = 0.50
DEFAULT_MIN_STABILITY_IOU = 0.80
DEFAULT_SIGNIFICANT_DZ = 0.50

try:
    import rasterio
    from rasterio.features import geometry_mask, shapes
    from rasterio.transform import from_origin
    from rasterio.warp import Resampling, reproject
    from rasterio.windows import Window
    from rasterio.windows import bounds as window_bounds
except Exception as exc:  # pragma: no cover - import error is shown to user
    rasterio = None
    RASTER_IMPORT_ERROR = exc
else:
    RASTER_IMPORT_ERROR = None

try:
    import cv2
    from scipy.ndimage import binary_fill_holes
    from shapely.geometry import Polygon, mapping, shape
    from shapely.ops import transform as shapely_transform
    from shapely.ops import unary_union
    from pyproj import CRS, Transformer
except Exception as exc:  # pragma: no cover
    cv2 = None
    shapely = None
    CRS = None
    Transformer = None
    GEO_IMPORT_ERROR = exc
else:
    GEO_IMPORT_ERROR = None


class VolumeError(RuntimeError):
    """User-facing input or validation error."""


def emit(msg: str) -> None:
    print(msg, flush=True)


def progress(stage: str, pct: int) -> None:
    print("PROGRESS %3d%% | %s" % (pct, stage), flush=True)


def _require_geo() -> None:
    if rasterio is None:
        raise VolumeError(
            "缺少 rasterio/numpy 依赖：%s。先 pip install -r requirements-volume.txt"
            % RASTER_IMPORT_ERROR
        )
    if cv2 is None:
        raise VolumeError(
            "缺少 opencv-python/scipy/shapely/pyproj 依赖：%s。先 pip install -r requirements-volume.txt"
            % GEO_IMPORT_ERROR
        )


def _json_float(v: Any) -> Any:
    if isinstance(v, (np.floating,)):
        return float(v)
    if isinstance(v, (np.integer,)):
        return int(v)
    if isinstance(v, np.ndarray):
        return v.tolist()
    if isinstance(v, dict):
        return {k: _json_float(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_json_float(x) for x in v]
    return v


# ---------------------------------------------------------------------------
# Input paths and CRS
# ---------------------------------------------------------------------------

def _first_existing(paths: list[Path]) -> Path | None:
    for p in paths:
        if p.is_file():
            return p
    return None


def resolve_survey(arg: str, dom_override: str | None = None,
                   label: str | None = None) -> dict[str, Any]:
    """Resolve a Terra project folder (or a DSM .tif) to dsm/dom paths."""
    p = Path(arg).expanduser()
    if not p.exists():
        raise VolumeError("输入路径不存在: %s" % p)
    root: Path | None = None
    if p.is_dir():
        root = p
        dsm = _first_existing([p / "map" / "dsm.tif", p / "dsm.tif"])
        if dsm is None:
            found = list(p.rglob("dsm.tif"))
            if len(found) == 1:
                dsm = found[0]
            elif len(found) > 1:
                raise VolumeError("目录下找到多个 dsm.tif，请把 --a/--b 指到具体项目目录: %s" % p)
            else:
                raise VolumeError("未找到 dsm.tif（期望 <目录>/map/dsm.tif）: %s" % p)
        dom = _first_existing([p / "map" / "result.tif", p / "result.tif"])
    else:
        dsm = p
        root = p.parent.parent if p.parent.name.lower() == "map" else p.parent
        dom = _first_existing([p.parent / "result.tif", root / "map" / "result.tif"])

    if dom_override:
        dom = Path(dom_override).expanduser()
        if not dom.is_file():
            raise VolumeError("--dom-a/--dom-b 文件不存在: %s" % dom)
    if label is None:
        label = p.name if p.is_dir() else p.stem
    return {"root": str(root), "dsm": str(dsm), "dom": str(dom) if dom else None,
            "label": str(label)}


def _crs_from_input(value: Any, where: str = "") -> "CRS":
    if isinstance(value, CRS):
        return value
    s = str(value).strip()
    # EPSG:4548, urn:ogc:def:crs:EPSG::4548, "EPSG::4548"
    m = re.search(r"EPSG\s*:+\s*(\d+)\s*$", s, re.IGNORECASE)
    if m:
        return CRS.from_epsg(int(m.group(1)))
    if re.fullmatch(r"\d+", s):
        return CRS.from_epsg(int(s))
    try:
        return CRS.from_user_input(s)
    except Exception as exc:
        raise VolumeError("无法解析坐标系统 %s%s: %s" % (where, s[:160], exc))


def get_dataset_crs(dsm_path: str, override: str | None = None) -> tuple[Any, str]:
    """Return a pyproj CRS and provenance for a Terra DSM.

    DJI's dsm.tif often carries a stripped LOCAL_CS in rasterio, while the
    sibling dsm.prj contains the full CGCS2000 / GK WKT.  Read the .prj
    sidecar first; only then fall back to rasterio metadata.
    """
    if override:
        return _crs_from_input(override), "command-line --crs"
    p = Path(dsm_path)
    cands = [p.with_suffix(".prj"), p.parent / "dsm.prj"]
    seen = set()
    for c in cands:
        if c in seen:
            continue
        seen.add(c)
        if c.is_file():
            try:
                txt = c.read_text(encoding="utf-8", errors="replace").strip()
                if txt:
                    crs = CRS.from_wkt(txt)
                    # A bare LOCAL_CS is not useful for coordinate transforms.
                    if crs.to_epsg() is not None or crs.is_projected or crs.is_geographic:
                        return crs, str(c)
            except Exception as exc:
                emit("WARN: sidecar CRS %s not usable: %s" % (c, exc))
    try:
        with rasterio.open(dsm_path) as ds:
            if ds.crs is not None:
                try:
                    crs = CRS.from_wkt(ds.crs.to_wkt())
                    if crs.to_epsg() is not None or crs.is_projected:
                        return crs, "rasterio metadata"
                except Exception:
                    pass
    except Exception:
        pass
    return None, "unknown"


def _crs_name(crs: Any) -> str:
    if crs is None:
        return "unknown"
    try:
        epsg = crs.to_epsg()
        if epsg is not None:
            return "EPSG:%d - %s" % (int(epsg), crs.name)
    except Exception:
        pass
    try:
        return str(crs.name)
    except Exception:
        return "unknown"


def collect_terra_quality(info: dict[str, Any]) -> dict[str, Any]:
    """Optional quality metadata from a DJI Terra map/report folder.

    Values are only recorded when the report files exist next to the DSM.
    They are source-camera/AT quality indicators, not an independent
    volumetric accuracy certificate.
    """
    root = Path(info.get("root") or Path(info["dsm"]).parent.parent)
    q: dict[str, Any] = {}
    json_path = root / "map" / "report" / "map_report.json"
    md_path = root / "map" / "report" / "report.md"
    cfg_path = root / "config.json"
    if cfg_path.is_file():
        try:
            cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
            center = cfg.get("center")
            if isinstance(center, dict) and "lat" in center and "lon" in center:
                q["terra_center_wgs84"] = [float(center["lat"]), float(center["lon"])]
        except Exception:
            pass
    if json_path.is_file():
        try:
            d = json.loads(json_path.read_text(encoding="utf-8"))
            for src_key, dst_key in (("TDOM GSD", "tdom_gsd_m"), ("covered area", "terra_covered_area_km2"),
                                     ("quality level", "quality_level")):
                if src_key in d and isinstance(d[src_key], (int, float, str)):
                    q[dst_key] = d[src_key]
        except Exception as exc:
            q["map_report_parse_warning"] = str(exc)
    if md_path.is_file():
        try:
            md = md_path.read_text(encoding="utf-8", errors="replace")
            for pat, key, cast in (
                (r"Georeferencing\s+RMSE\s*\|\s*([0-9.]+)\s*m", "georeferencing_rmse_m", float),
                (r"#\s*Input Images\s*\|\s*(\d+)", "input_images", int),
                (r"#\s*Calibrated Images\s*\|\s*(\d+)", "calibrated_images", int),
                (r"#\s*Connected Components\s*\|\s*(\d+)", "connected_components", int),
            ):
                m = re.search(pat, md)
                if m:
                    try:
                        q[key] = cast(m.group(1))
                    except Exception:
                        pass
            if "## RTK Status" in md:
                section = md.split("## RTK Status", 1)[1]
                section = section.split("##", 1)[0]
                rtk = {}
                for line in section.splitlines():
                    cells = [c.strip() for c in line.split("|") if c.strip()]
                    if len(cells) >= 2 and cells[0].upper() in ("FIX", "FLOAT", "SINGLE", "NONE"):
                        try:
                            rtk[cells[0].upper()] = int(cells[1])
                        except Exception:
                            pass
                if rtk:
                    q["rtk"] = rtk
        except Exception as exc:
            q["report_md_parse_warning"] = str(exc)
    return q


# ---------------------------------------------------------------------------
# Boundary readers
# ---------------------------------------------------------------------------

def _polygon_only(g: Any) -> Any | None:
    if g is None or g.is_empty:
        return None
    if g.geom_type == "Polygon":
        return g
    if g.geom_type == "MultiPolygon":
        return g
    if g.geom_type == "GeometryCollection":
        parts = [p for p in g.geoms if p.geom_type in ("Polygon", "MultiPolygon")]
        return unary_union(parts) if parts else None
    return None


def _union_polygons(gs: list[Any], source: str) -> Any:
    ps = [_polygon_only(g) for g in gs]
    ps = [p for p in ps if p is not None and not p.is_empty]
    if not ps:
        raise VolumeError("边界文件里没有可用的面几何（需要 Polygon/MultiPolygon）: %s" % source)
    return unary_union(ps)


def _geojson_polygons(data: dict[str, Any]) -> list[Any]:
    t = data.get("type")
    if t == "FeatureCollection":
        out: list[Any] = []
        for f in data.get("features") or []:
            out.extend(_geojson_polygons(f))
        return out
    if t == "Feature":
        g = data.get("geometry")
        return _geojson_polygons(g) if isinstance(g, dict) else []
    if t == "GeometryCollection":
        out = []
        for g in data.get("geometries") or []:
            out.extend(_geojson_polygons(g) if isinstance(g, dict) else [])
        return out
    if t in ("Polygon", "MultiPolygon"):
        try:
            return [shape(data)]
        except Exception as exc:
            raise VolumeError("GeoJSON 几何无法识别: %s" % exc)
    return []


def _parse_kml_ring(coords_el: Any) -> list[tuple[float, float]]:
    if coords_el is None or not coords_el.text:
        return []
    pts: list[tuple[float, float]] = []
    for tok in coords_el.text.split():
        bits = tok.split(",")
        if len(bits) >= 2:
            pts.append((float(bits[0]), float(bits[1])))
    return pts


def _load_kml(path: Path) -> list[Any]:
    try:
        root = ET.parse(str(path)).getroot()
    except Exception as exc:
        raise VolumeError("KML 解析失败: %s: %s" % (path, exc))

    def local(tag: str) -> str:
        return tag.rsplit("}", 1)[-1]

    def child_by_local(el: Any, name: str) -> Any | None:
        for c in el:
            if local(c.tag) == name:
                return c
        return None

    out: list[Any] = []
    for poly in root.iter():
        if local(poly.tag) != "Polygon":
            continue
        shell = None
        holes: list[list[tuple[float, float]]] = []
        for ch in poly:
            ln = local(ch.tag)
            ring = None
            for sub in ch.iter():
                if local(sub.tag) == "coordinates":
                    ring = _parse_kml_ring(sub)
                    break
            if not ring:
                continue
            if ln == "outerBoundaryIs":
                shell = ring
            elif ln == "innerBoundaryIs":
                holes.append(ring)
        if shell and len(shell) >= 3:
            try:
                out.append(Polygon(shell, holes if holes else None))
            except Exception as exc:
                raise VolumeError("KML Polygon 无法转换: %s" % exc)
    return out


def _load_dxf(path: Path) -> list[Any]:
    try:
        import ezdxf
    except Exception as exc:
        raise VolumeError("读取 DXF 需要 ezdxf；请 pip install ezdxf 或改用 GeoJSON/SHP/KML。%s" % exc)
    try:
        doc = ezdxf.readfile(str(path))
    except Exception as exc:
        raise VolumeError("DXF 读取失败: %s: %s" % (path, exc))
    out: list[Any] = []
    for e in doc.modelspace():
        typ = e.dxftype()
        pts: list[tuple[float, float]] = []
        closed = False
        if typ == "LWPOLYLINE":
            pts = [(float(p[0]), float(p[1])) for p in e.get_points("xy")]
            closed = bool(e.closed)
        elif typ == "POLYLINE":
            pts = [(float(v.dxf.location.x), float(v.dxf.location.y)) for v in e.vertices]
            closed = bool(e.is_closed)
        else:
            continue
        if len(pts) >= 3 and (closed or pts[0] == pts[-1]):
            if pts[0] != pts[-1]:
                pts.append(pts[0])
            try:
                out.append(Polygon(pts))
            except Exception:
                pass
    return out


def _load_3dmine_3ds(path: Path) -> list[Any]:
    """Read a 3DMine **text** String File with a .3ds extension.

    Not a 3D Studio binary mesh.  Example records:
        file_version=3DMine_2009
        1,3384045.185791,607546.892090,247.273682,

    3DMine uses the Chinese surveying convention X=Northing, Y=Easting,
    Z=elevation.  Shapely needs (Easting, Northing) = (record Y, record X).
    The z column is read but not used for this plan boundary.
    """
    raw = path.read_bytes()
    text = None
    for enc in ("utf-8-sig", "gb18030", "gbk", "latin1"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        raise VolumeError("3DMine .3ds 文本解码失败")
    if ("3DMine String File" not in text and "file_version=3DMine" not in text
            and "file_version = 3DMine" not in text):
        raise VolumeError("仅支持 3DMine 文本型 String File（.3ds），不是 3D Studio 二进制网格。")
    recs: list[tuple[float, float, float]] = []
    for line in text.splitlines():
        fields = [v.strip() for v in line.strip().split(",") if v.strip() != ""]
        if len(fields) != 4 or fields[0] != "1":
            continue
        try:
            xx, yy, zz = float(fields[1]), float(fields[2]), float(fields[3])
        except ValueError:
            continue
        if not (math.isfinite(xx) and math.isfinite(yy) and math.isfinite(zz)):
            continue
        # Skip unlikely header-like numeric rows; real projected coordinates
        # in these files are six-digit+ metres.
        if abs(xx) < 100000 or abs(yy) < 100000:
            continue
        recs.append((xx, yy, zz))
    if len(recs) < 3:
        raise VolumeError("3DMine .3ds 中未找到足够的边界点记录（期望 1,X,Y,Z 行）")
    # Drop a stored closing point, then consecutive duplicates.
    if recs[0][:2] == recs[-1][:2]:
        recs = recs[:-1]
    pts: list[tuple[float, float]] = []
    for xx, yy, zz in recs:
        # 3DMine X=Northing, Y=Easting → shapely (E,N)
        pts.append((yy, xx))
    if len(pts) < 3:
        raise VolumeError("3DMine .3ds 的边界点少于 3 个")
    try:
        return [Polygon(pts)]
    except Exception as exc:
        raise VolumeError("3DMine .3ds 边界多边形无效: %s" % exc)


def load_boundary(path: str, boundary_crs: str | None, default_crs: Any) -> dict[str, Any]:
    """Read one polygon boundary from GeoJSON/SHP/KML/DXF.

    Returns a dict with geometry in its *source* CRS, the source CRS and notes.
    The caller transforms it to the DSM grid CRS and validates it.
    """
    p = Path(path).expanduser()
    if not p.is_file():
        raise VolumeError("边界文件不存在: %s" % p)
    suffix = p.suffix.lower()
    notes: list[str] = []
    warnings: list[str] = []
    src_crs = None
    crs_source = ""
    n_records = 0
    try:
        if suffix == ".geojson" or suffix == ".json":
            data = json.loads(p.read_text(encoding="utf-8-sig"))
            if not isinstance(data, dict):
                raise VolumeError("GeoJSON 顶层不是对象")
            gs = _geojson_polygons(data)
            n_records = len(gs)
            if not gs:
                raise VolumeError("GeoJSON 中未找到 Polygon/MultiPolygon: %s" % p)
            geom = _union_polygons(gs, str(p))
            crs_obj = data.get("crs") if isinstance(data, dict) else None
            if boundary_crs:
                src_crs = _crs_from_input(boundary_crs, " --boundary-crs ")
                crs_source = "--boundary-crs"
            elif crs_obj and isinstance(crs_obj, dict):
                token = (crs_obj.get("properties") or {}).get("name")
                if token:
                    src_crs = _crs_from_input(token, " GeoJSON crs ")
                    crs_source = "GeoJSON crs: %s" % token
            if src_crs is None:
                src_crs = CRS.from_epsg(4326)
                crs_source = "GeoJSON default (RFC 7946 WGS84)"
                # catch the common mistake of a projected polygon saved without crs
                minx, miny, maxx, maxy = geom.bounds
                if minx < -180.0001 or maxx > 180.0001 or miny < -90.0001 or maxy > 90.0001:
                    raise VolumeError(
                        "GeoJSON 没写 crs，坐标值又不像经纬度。请用 --boundary-crs EPSG:xxxx 指定。"
                    )

        elif suffix == ".shp":
            import shapefile
            try:
                r = shapefile.Reader(str(p))
            except Exception as exc:
                raise VolumeError("SHP 读取失败: %s: %s" % (p, exc))
            gs: list[Any] = []
            try:
                for shp in r.shapes():
                    if shp.shapeType in (5, 15, 25):  # Polygon/PolygonZ/PolygonM
                        try:
                            g = shape(shp.__geo_interface__)
                            gs.append(g)
                        except Exception:
                            pass
            finally:
                try:
                    r.close()
                except Exception:
                    pass
            n_records = len(gs)
            geom = _union_polygons(gs, str(p))
            prj = p.with_suffix(".prj")
            if boundary_crs:
                src_crs = _crs_from_input(boundary_crs, " --boundary-crs ")
                crs_source = "--boundary-crs"
            elif prj.is_file():
                txt = prj.read_text(encoding="utf-8", errors="replace").strip()
                try:
                    src_crs = CRS.from_wkt(txt) if txt.upper().lstrip().startswith(("PROJCS", "GEOGCS", "PROJCRS")) else _crs_from_input(txt, " .prj ")
                    crs_source = str(prj)
                except Exception as exc:
                    raise VolumeError("SHP .prj 无法解析: %s" % exc)
            else:
                warnings.append("SHP 缺少 .prj，按数据源 CRS 处理；建议给 --boundary-crs")
                if default_crs is not None:
                    src_crs = default_crs
                    crs_source = "assumed dataset CRS (SHP has no .prj)"

        elif suffix == ".kml":
            if boundary_crs:
                src_crs = _crs_from_input(boundary_crs, " --boundary-crs ")
                crs_source = "--boundary-crs"
            else:
                src_crs = CRS.from_epsg(4326)
                crs_source = "KML default WGS84 (EPSG:4326)"
            gs = _load_kml(p)
            n_records = len(gs)
            geom = _union_polygons(gs, str(p))

        elif suffix == ".3ds":
            if boundary_crs:
                src_crs = _crs_from_input(boundary_crs, " --boundary-crs ")
                crs_source = "--boundary-crs"
            elif default_crs is not None:
                src_crs = default_crs
                crs_source = "assumed dataset CRS (3DMine .3ds has no CRS)"
                warnings.append("3DMine .3ds 没有 CRS，已按数据源工程坐标处理；建议用 --boundary-crs 显式指定")
            gs = _load_3dmine_3ds(p)
            n_records = len(gs)
            geom = _union_polygons(gs, str(p))
            notes.append("3DMine String File 文本型 .3ds：记录列 1,X(N),Y(E),Z；取 (Y,X) 为 (E,N)，Z 不参与平面边界")

        elif suffix == ".dxf":
            if boundary_crs:
                src_crs = _crs_from_input(boundary_crs, " --boundary-crs ")
                crs_source = "--boundary-crs"
            elif default_crs is not None:
                src_crs = default_crs
                crs_source = "assumed dataset CRS (DXF has no CRS)"
                warnings.append("DXF 无 CRS，已按数据源工程坐标处理；请用 --boundary-crs 显式指定")
            gs = _load_dxf(p)
            n_records = len(gs)
            geom = _union_polygons(gs, str(p))
        else:
            if suffix == ".dwg":
                raise VolumeError("不能直接读 DWG，请在 AutoCAD 里另存为 DXF，或导出 SHP/GeoJSON/KML。")
            raise VolumeError("不支持的边界文件格式 %s（支持 .geojson/.json/.shp/.kml/.dxf/.3ds-3DMine文本）" % suffix)
    except VolumeError:
        raise
    except Exception as exc:
        raise VolumeError("读取边界 %s 失败: %s" % (p, exc))

    if src_crs is None:
        raise VolumeError("边界没有 CRS（%s）。请用 --boundary-crs EPSG:xxxx 指定。" % p)
    return {"path": str(p), "geometry": geom, "crs": src_crs,
            "crs_source": crs_source, "format": suffix, "notes": notes,
            "warnings": warnings,
            "n_polygon_records": n_records}


def transform_geometry(geom: Any, src_crs: Any, dst_crs: Any) -> Any:
    if src_crs is None or dst_crs is None:
        raise VolumeError("缺少源/目标 CRS，无法转换边界坐标")
    try:
        if src_crs.equals(dst_crs):
            return geom
    except Exception:
        pass
    tr = Transformer.from_crs(src_crs, dst_crs, always_xy=True)

    def f(x, y):
        x2, y2 = tr.transform(x, y)
        return x2, y2

    return shapely_transform(f, geom)


# ---------------------------------------------------------------------------
# Common grid and volume
# ---------------------------------------------------------------------------

def _valid_bbox(ds: Any) -> tuple[tuple[float, float, float, float], int]:
    m = ds.dataset_mask()
    rows = np.flatnonzero(m.any(axis=1))
    cols = np.flatnonzero(m.any(axis=0))
    valid_pixels = int(np.count_nonzero(m))
    del m
    if rows.size == 0 or cols.size == 0:
        raise VolumeError("DSM 没有有效像元: %s" % ds.name)
    win = Window(int(cols[0]), int(rows[0]), int(cols[-1] - cols[0] + 1),
                 int(rows[-1] - rows[0] + 1))
    xmin, ymin, xmax, ymax = window_bounds(win, ds.transform)
    return (float(xmin), float(ymin), float(xmax), float(ymax)), valid_pixels


def _warp_one(path: str, shape: tuple[int, int], transform: Any,
              dst_raster_crs: Any) -> tuple[np.ndarray, np.ndarray]:
    """Bilinear DSM to target grid + nearest source validity mask."""
    H, W = shape
    z = np.full((H, W), np.nan, dtype=np.float32)
    mout = np.zeros((H, W), dtype=np.uint8)
    with rasterio.open(path) as ds:
        if ds.count < 1:
            raise VolumeError("DSM 没有波段: %s" % path)
        reproject(source=rasterio.band(ds, 1), destination=z,
                  src_transform=ds.transform, src_crs=ds.crs,
                  dst_transform=transform, dst_crs=dst_raster_crs,
                  src_nodata=ds.nodata, dst_nodata=np.nan,
                  resampling=Resampling.bilinear)
        msrc = ds.dataset_mask()
        reproject(source=msrc, destination=mout,
                  src_transform=ds.transform, src_crs=ds.crs,
                  dst_transform=transform, dst_crs=dst_raster_crs,
                  src_nodata=None, dst_nodata=0, resampling=Resampling.nearest)
        del msrc
    return z, mout > 0


def prepare_common_grid(info_a: dict[str, Any], info_b: dict[str, Any],
                        pixel_size: float | None = None) -> dict[str, Any]:
    """Build the intersection grid and read both DSMs onto it."""
    with rasterio.open(info_a["dsm"]) as da, rasterio.open(info_b["dsm"]) as db:
        ba, npa = _valid_bbox(da)
        bb, npb = _valid_bbox(db)
        rsa = abs(float(da.transform.a))
        rsb = abs(float(db.transform.a))
        area_a = abs(float(da.transform.a * da.transform.e))
        area_b = abs(float(db.transform.a * db.transform.e))
        da_transform = da.transform
        base_crs_obj = da.crs
        ta = da.transform
        tb = db.transform
        shape_a = (da.height, da.width)
        shape_b = (db.height, db.width)
        crs_b_obj = db.crs
    if pixel_size is None:
        pixel_size = round(min(rsa, rsb), 3)
        if pixel_size <= 0:
            raise VolumeError("无法确定 DSM 分辨率")
    pixel_size = float(pixel_size)
    # Need same grid units/projection for the direct overlap test.
    ca = CRS.from_wkt(base_crs_obj.to_wkt()) if base_crs_obj is not None else None
    cb = CRS.from_wkt(crs_b_obj.to_wkt()) if crs_b_obj is not None else None
    same = (ca is not None and cb is not None and ca.equals(cb)) or (
        base_crs_obj is not None and crs_b_obj is not None and base_crs_obj == crs_b_obj
    )
    if ca is not None and cb is not None and not same:
        raise VolumeError("两期 DSM 的栅格 CRS 不一致，当前模块不自动重投影坐标系统；请先统一 CRS。")

    west = max(ba[0], bb[0])
    south = max(ba[1], bb[1])
    east = min(ba[2], bb[2])
    north = min(ba[3], bb[3])
    if east <= west or north <= south:
        raise VolumeError("两期 DSM 的有效范围没有重叠。")
    W = int(math.floor((east - west) / pixel_size + 1e-9))
    H = int(math.floor((north - south) / pixel_size + 1e-9))
    if W < 2 or H < 2:
        raise VolumeError("公共有效格网太小: %d x %d" % (W, H))
    tr = from_origin(west, north, pixel_size, pixel_size)
    emit("common grid %d x %d @ %.4g m, area %.6f km2" %
         (W, H, pixel_size, W * H * pixel_size * pixel_size / 1e6))
    progress("公共格网：重采样 A 期 DSM", 12)
    za, ma = _warp_one(info_a["dsm"], (H, W), tr, base_crs_obj)
    progress("公共格网：重采样 B 期 DSM", 22)
    zb, mb = _warp_one(info_b["dsm"], (H, W), tr, base_crs_obj)
    valid = ma & mb & np.isfinite(za) & np.isfinite(zb)
    del ma, mb
    if int(valid.sum()) == 0:
        raise VolumeError("公共格网没有两期同时有效的像元")
    delta = zb - za
    delta[~valid] = np.nan
    del za, zb
    return {
        "shape": (H, W), "pixel_size": pixel_size, "transform": tr,
        "valid": valid, "delta": delta, "pixel_area_m2": pixel_size * pixel_size,
        "valid_pixels": int(valid.sum()),
        "valid_area_km2": float(valid.sum() * pixel_size * pixel_size / 1e6),
        "source_valid_pixels": [npa, npb],
        "source_valid_area_km2": [npa * area_a / 1e6, npb * area_b / 1e6],
        "raster_crs": base_crs_obj,
        "bounds": (west, south, east, north),
        "source_resolutions": [rsa, rsb],
        "source_shapes": [shape_a, shape_b],
    }


def volume_stats(values: np.ndarray, pixel_area_m2: float) -> dict[str, Any]:
    arr = np.asarray(values, dtype=np.float64).ravel()
    usearr = arr[np.isfinite(arr)]
    n = int(usearr.size)
    if n == 0:
        raise VolumeError("边界内没有有效高程像元")
    neg = usearr[usearr < 0]
    pos = usearr[usearr > 0]
    qs = [1.0, 5.0, 25.0, 50.0, 75.0, 95.0, 99.0]
    pcts = np.percentile(usearr, qs)
    sig = np.abs(usearr) > DEFAULT_SIGNIFICANT_DZ
    out: dict[str, Any] = {
        "n_pixels": n,
        "area_km2": float(n * pixel_area_m2 / 1e6),
        "mean_delta_m": float(usearr.mean()),
        "std_delta_m": float(usearr.std()),
        "median_delta_m": float(np.median(usearr)),
        "p1_m": float(pcts[0]), "p5_m": float(pcts[1]),
        "p25_m": float(pcts[2]), "p50_m": float(pcts[3]),
        "p75_m": float(pcts[4]), "p95_m": float(pcts[5]),
        "p99_m": float(pcts[6]),
        "min_delta_m": float(usearr.min()),
        "max_delta_m": float(usearr.max()),
        "net_m3": float(usearr.sum() * pixel_area_m2),
        "lowering_m3": float(-neg.sum() * pixel_area_m2),
        "raising_m3": float(pos.sum() * pixel_area_m2),
        "gross_m3": float(np.abs(usearr).sum() * pixel_area_m2),
        "lowering_pixels": int(neg.size),
        "raising_pixels": int(pos.size),
        "significant_abs_gt_0_5m": {
            "n_pixels": int(sig.sum()),
            "area_km2": float(sig.sum() * pixel_area_m2 / 1e6),
            "net_m3": float(usearr[sig].sum() * pixel_area_m2),
            "gross_m3": float(np.abs(usearr[sig]).sum() * pixel_area_m2),
        },
    }
    return _json_float(out)


def _geom_mask(geom: Any, shape: tuple[int, int], transform: Any) -> np.ndarray:
    if geom.is_empty:
        return np.zeros(shape, dtype=bool)
    return geometry_mask([mapping(geom)], out_shape=shape, transform=transform,
                         invert=True, all_touched=False)


# ---------------------------------------------------------------------------
# Automatic excavation boundary from the two DOMs
# ---------------------------------------------------------------------------

def _read_dom_to_auto(dom_path: str, shape: tuple[int, int], transform: Any,
                      dst_raster_crs: Any) -> np.ndarray:
    H, W = shape
    rgb = np.empty((3, H, W), dtype=np.float32)
    with rasterio.open(dom_path) as ds:
        if ds.count < 3:
            raise VolumeError("DOM 不是 RGB 三波段影像: %s" % dom_path)
        for b in (1, 2, 3):
            dst = np.zeros((H, W), dtype=np.float32)
            reproject(source=rasterio.band(ds, b), destination=dst,
                      src_transform=ds.transform, src_crs=ds.crs,
                      dst_transform=transform, dst_crs=dst_raster_crs,
                      src_nodata=None, dst_nodata=0,
                      resampling=Resampling.average)
            rgb[b - 1] = dst
    return rgb


def derive_auto_boundary(info_a: dict[str, Any], info_b: dict[str, Any],
                         grid: dict[str, Any], auto_res_m: float = DEFAULT_AUTO_RES_M,
                         exg_threshold: float = DEFAULT_EXG_THRESHOLD,
                         opening_radius_m: float = DEFAULT_OPENING_RADIUS_M,
                         simplify_m: float = DEFAULT_SIMPLIFY_M
                         ) -> dict[str, Any]:
    """Extract a candidate excavation footprint from both DOMs.

    ExG = (2G-R-B)/(R+G+B+1).  Low ExG = bare soil/quarry; vegetation is high.
    At the specified auto resolution:
      1. reproject the two RGB DOMs to the auto grid (area average);
      2. threshold ExG < exg_threshold;
      3. elliptic opening (radius in metres) removes roads and speckle;
      4. keep largest connected component, fill internal holes;
      5. polygonize each period, union them, simplify.
    """
    for key in ("dom",):
        if not info_a.get(key) or not info_b.get(key):
            raise VolumeError("自动边界需要两期 DOM 正射影像（<项目>/map/result.tif）；"
                              "缺少时请给 --boundary 或 --dom-a/--dom-b。")
    if not Path(info_a["dom"]).is_file() or not Path(info_b["dom"]).is_file():
        raise VolumeError("自动边界需要两期 DOM 正射影像文件存在")

    H0, W0 = grid["shape"]
    pix = float(grid["pixel_size"])
    auto_res_m = float(auto_res_m)
    WA = max(2, int(round(W0 * pix / auto_res_m)))
    HA = max(2, int(round(H0 * pix / auto_res_m)))
    tr = grid["transform"]
    auto_transform = from_origin(tr.c, tr.f, auto_res_m, auto_res_m)
    # Match the previously validated preprocessing: area resample the 0.05 mask
    # to the 1m classifier grid and keep pixels at least 50% valid.
    valid_auto = cv2.resize(grid["valid"].astype(np.float32), (WA, HA),
                            interpolation=cv2.INTER_AREA) > 0.5
    if not valid_auto.any():
        raise VolumeError("自动边界栅格上没有共同有效像元")

    kernel = None
    kr = int(round(opening_radius_m / auto_res_m))
    if kr > 0:
        kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * kr + 1, 2 * kr + 1))

    periods: dict[str, Any] = {}
    rgb_by_period: dict[str, np.ndarray] = {}
    masks: dict[str, np.ndarray] = {}
    geoms: dict[str, Any] = {}
    for i, key in enumerate(("a", "b")):
        progress("自动边界：%s DOM ExG 分割" % info_a["label"] if key == "a"
                 else "自动边界：%s DOM ExG 分割" % info_b["label"], 42 + i * 10)
        info = info_a if key == "a" else info_b
        rgb = _read_dom_to_auto(info["dom"], (HA, WA), auto_transform, grid["raster_crs"])
        rgb_by_period[key] = rgb
        r, g, b = rgb[0], rgb[1], rgb[2]
        exg = (2.0 * g - r - b) / (r + g + b + 1.0)
        bare = valid_auto & (exg < float(exg_threshold))
        if kernel is not None:
            opened = (cv2.morphologyEx(bare.astype(np.uint8) * 255,
                                       cv2.MORPH_OPEN, kernel) > 127)
        else:
            opened = bare
        n, labels, stats, _ = cv2.connectedComponentsWithStats(opened.astype(np.uint8), 8)
        if n <= 1:
            raise VolumeError("自动边界：%s DOM 没有得到裸地连通域；可调低 ExG 阈值或检查 DOM" % info["label"])
        ar = stats[1:, cv2.CC_STAT_AREA]
        imax = int(np.argmax(ar)) + 1
        main = labels == imax
        filled = binary_fill_holes(main)
        gs = [shape(shp) for shp, val in shapes(filled.astype(np.uint8), mask=filled,
                                              transform=auto_transform)]
        geom = unary_union(gs)
        geoms[key] = geom
        masks[key] = filled
        periods[key] = {
            "label": info["label"],
            "dom": info["dom"],
            "exg_threshold": float(exg_threshold),
            "main_component_after_opening_m2": float(stats[imax, cv2.CC_STAT_AREA] * auto_res_m * auto_res_m),
            "after_fill_holes_m2": float(filled.sum() * auto_res_m * auto_res_m),
            "geometry_area_km2": float(geom.area / 1e6),
            "polygon_count": 1 if geom.geom_type == "Polygon" else len(getattr(geom, "geoms", [])),
        }
        if not geom.is_valid:
            geom = geom.buffer(0)
            geoms[key] = geom

    inter = geoms["a"].intersection(geoms["b"])
    uni = geoms["a"].union(geoms["b"])
    iou = float(inter.area / uni.area) if uni.area > 0 else 0.0
    union = uni.simplify(float(simplify_m), preserve_topology=True)
    if not union.is_valid:
        union = union.buffer(0)
    if union.is_empty:
        raise VolumeError("自动边界并集为空")
    out = {
        "geometry": union,
        "period_geometries": geoms,
        "periods": periods,
        "iou_a_b": iou,
        "union_area_km2": float(union.area / 1e6),
        "union_raw_area_km2": float(uni.area / 1e6),
        "vertices": (len(union.exterior.coords) if union.geom_type == "Polygon" else None),
        "holes": (len(union.interiors) if union.geom_type == "Polygon" else None),
        "parameters": {
            "algorithm": ALGORITHM,
            "auto_resolution_m": auto_res_m,
            "exg_threshold": float(exg_threshold),
            "opening_radius_m": float(opening_radius_m),
            "simplify_m": float(simplify_m),
            "largest_component": True,
            "fill_holes": True,
            "aggregate": "union of period a and b DOM footprints",
        },
        "display": {
            "rgb_a": rgb_by_period["a"], "rgb_b": rgb_by_period["b"],
            "shape": (HA, WA), "transform": auto_transform,
            "valid_mask": valid_auto,
        },
    }
    return out


def auto_summary(auto: dict[str, Any]) -> dict[str, Any]:
    """JSON-safe auto-boundary summary (no shapely geometry or big arrays)."""
    return _json_float({
        "method": "DOM bare-ground segmentation: ExG = (2G-R-B)/(R+G+B+1); "
                  "threshold, elliptic opening, largest component, fill holes, "
                  "vectorize; union of both periods; simplify",
        "parameters": auto["parameters"],
        "periods": auto["periods"],
        "iou_a_b": auto["iou_a_b"],
        "union_area_km2": auto["union_area_km2"],
        "union_raw_area_km2": auto["union_raw_area_km2"],
        "vertices": auto["vertices"],
        "holes": auto["holes"],
        "trial_notice": "Automatic boundary is derived from image colour/geometry and is NOT "
                        "a permitted, design, or surveyed legal boundary. Use for trial/review only.",
    })


def geometry_overlap(given: Any, other: Any) -> dict[str, Any]:
    """IoU and cross-coverage between two polygonal geometries."""
    try:
        inter = given.intersection(other)
        union = given.union(other)
        iarea = float(inter.area)
        uarea = float(union.area)
        return _json_float({
            "intersection_km2": iarea / 1e6,
            "union_km2": uarea / 1e6,
            "iou": (iarea / uarea) if uarea > 0 else 0.0,
            "other_coverage": iarea / float(other.area) if other.area > 0 else 0.0,
            "given_coverage": iarea / float(given.area) if given.area > 0 else 0.0,
        })
    except Exception as exc:
        return {"error": str(exc)}


# ---------------------------------------------------------------------------
# Vector export (used boundary)
# ---------------------------------------------------------------------------

def _orient_polygon(geom: Any) -> Any:
    """ESRI shapefile wants clockwise outer / counter-clockwise holes."""
    try:
        from shapely.geometry.polygon import orient
        if geom.geom_type == "Polygon":
            return orient(geom, sign=-1.0)
        # MultiPolygon: orient each part
        return type(geom)([orient(g, sign=-1.0) for g in geom.geoms])
    except Exception:
        return geom


def _atomic_write_text(path: Path, text: str) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def write_boundary_geojson(path: Path, geom: Any, props: dict[str, Any],
                           crs_obj: Any = None) -> None:
    gj: dict[str, Any] = {
        "type": "FeatureCollection",
        "name": props.get("name", path.stem),
        "features": [{
            "type": "Feature",
            "properties": _json_float(props),
            "geometry": mapping(geom),
        }],
    }
    if crs_obj is not None:
        try:
            epsg = crs_obj.to_epsg()
            if epsg is not None:
                gj["crs"] = {"type": "name", "properties": {"name": "urn:ogc:def:crs:EPSG::%d" % int(epsg)}}
            else:
                gj["crs"] = {"type": "name", "properties": {"name": crs_obj.to_wkt()}}
        except Exception:
            pass
    _atomic_write_text(path, json.dumps(gj, ensure_ascii=False))


def write_boundary_shapefile(stem: Path, geom: Any, props: dict[str, Any],
                             crs_wkt: str | None = None) -> None:
    """Write a .shp/.shx/.dbf/.prj/.cpg set from a polygon."""
    import shapefile

    p = _orient_polygon(geom)
    parts: list[list[tuple[float, float]]] = []
    if p.geom_type == "Polygon":
        parts.append(list(p.exterior.coords))
        parts.extend(list(r.coords) for r in p.interiors)
    elif p.geom_type == "MultiPolygon":
        # pyshp: group parts into records is not exposed; write one record
        # containing all rings.  Good enough for one candidate boundary.
        for poly in p.geoms:
            parts.append(list(poly.exterior.coords))
            parts.extend(list(r.coords) for r in poly.interiors)
    else:
        raise VolumeError("只能写出 Polygon/MultiPolygon 边界")
    w = shapefile.Writer(str(stem), shapeType=shapefile.POLYGON, encoding="utf-8")
    w.field("name", "C", 80)
    w.field("area_km2", "N", 14, 8)
    w.field("mode", "C", 40)
    w.field("note", "C", 200)
    for part in parts:
        pass  # all rings are added to the single record below
    w.poly(parts)
    w.record(str(props.get("name", stem.name))[:80], float(props.get("area_km2", geom.area / 1e6)),
             str(props.get("mode", ""))[:40], str(props.get("note", ""))[:200])
    w.close()
    if crs_wkt:
        Path(str(stem) + ".prj").write_text(crs_wkt, encoding="utf-8")
    Path(str(stem) + ".cpg").write_text("UTF-8", encoding="ascii")


# ---------------------------------------------------------------------------
# Report, summary and map
# ---------------------------------------------------------------------------

def _write_summary(path: Path, report: dict[str, Any]) -> None:
    a, b = report["periods"]["a"], report["periods"]["b"]
    bd = report["boundary"]
    v = report["volume"]
    vf = report["verification"]
    lines = [
        "# 两期地表变化算量报告",
        "",
        "- 期间 A：%s" % a["label"],
        "- 期间 B：%s" % b["label"],
        "- 差高方向：Δz = z(B) − z(A)，即后一期减前一期",
        "- 边界模式：**%s**" % ("给定边界（经核验）" if report["boundary_mode"] == "supplied" else "自动寻找边界（试算）"),
        "- 坐标系统：%s" % report["crs"]["name"],
        "- 公共格网：%d×%d，%.3f m，有效面积 %.6f km²" % (
            report["common_grid"]["width"], report["common_grid"]["height"],
            report["common_grid"]["pixel_size_m"], report["common_grid"]["valid_area_km2"]),
        "",
        "## 结果（边界内）",
        "",
        "| 指标 | 数值 |",
        "|---|---:|",
        "| 计算面积 | %.6f km² |" % v["area_km2"],
        "| 平均 Δz | %.4f m |" % v["mean_delta_m"],
        "| 中位 Δz | %.4f m |" % v["median_delta_m"],
        "| 净变化 | %.2f m³ |" % v["net_m3"],
        "| 高程下降 | %.2f m³ |" % v["lowering_m3"],
        "| 高程上升 | %.2f m³ |" % v["raising_m3"],
        "| 绝对变化 | %.2f m³ |" % v["gross_m3"],
        "",
        "净变化为负=后一期地表更低；为正是更高。以上是 DSM 几何差，不是矿石储量或松散方。",
        "",
        "## 边界核验",
        "",
        "- 模式：%s" % bd["mode"],
        "- 边界来源：%s" % bd["source"],
        "- 采用边界面积：%.6f km²（几何面积 %.6f km²）" % (bd["covered_area_km2"], bd["area_km2"]),
        "- 有效数据覆盖率：%.4f%%" % (bd["coverage_ratio"] * 100),
        "- 验证状态：**%s**" % vf["status"],
    ]
    if vf.get("warnings"):
        lines.append("- 警告：")
        for w in vf["warnings"]:
            lines.append("  - %s" % w)
    else:
        lines.append("- 无警告")
    for note in vf.get("notices", []):
        lines.append("- 提示：%s" % note)
    if vf.get("auto_cross_check"):
        ax = vf["auto_cross_check"]
        lines.append("- 自动影像边界仅作交叉核验：IoU %.4f；给定范围覆盖自动边界 %.2f%%；自动边界覆盖给定范围 %.2f%%" % (
            ax.get("iou", 0.0), ax.get("other_coverage", 0.0) * 100, ax.get("given_coverage", 0.0) * 100))
    lines += [
        "",
        "## 文件",
        "",
        "- `two_period_volume_report.json` — 全部数值、方法、校验",
        "- `two_period_volume_map.png` — Δz 叠加边界图",
        "- `boundary_used.geojson` — 本次实际采用的边界（工程 CRS）",
        "- `two_period_volume_summary.md` — 本摘要",
        "",
        "> 说明：DSM 包含植被、设备、堆料等表面物，未经地面滤波；结果用于复核与试算。",
    ]
    if report.get("docx_report"):
        lines.insert(-2, "- `两期算量报告.docx` — 完整算量报告（字体、公式、表格、附图与签署栏）")
    _atomic_write_text(path, "\n".join(lines) + "\n")


def _plot_polygon(ax: Any, geom: Any, **kwargs: Any) -> None:
    if geom.geom_type == "Polygon":
        polygons = [geom]
    elif geom.geom_type == "MultiPolygon":
        polygons = list(geom.geoms)
    else:
        return
    first = True
    for poly in polygons:
        xs, ys = poly.exterior.xy
        ax.plot(xs, ys, label=kwargs.pop("label", None) if first else None, **kwargs)
        first = False
        for ring in poly.interiors:
            xs, ys = ring.xy
            ax.plot(xs, ys, **kwargs)


def render_map(path: Path, grid: dict[str, Any], report: dict[str, Any],
               used_geom: Any, auto: dict[str, Any] | None,
               display_auto: dict[str, Any] | None = None) -> None:
    """Render delta map (and optional B DOM) with the used boundary outline."""
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except Exception as exc:
        emit("WARN: matplotlib unavailable, map not written: %s" % exc)
        return
    H, W = grid["shape"]
    pix = float(grid["pixel_size"])
    f = max(1, int(round(0.5 / pix)))
    H2 = (H // f) * f
    W2 = (W // f) * f
    d = grid["delta"][:H2, :W2]
    v = grid["valid"][:H2, :W2]
    block = d.reshape(H2 // f, f, W2 // f, f)
    cnt = v.reshape(H2 // f, f, W2 // f, f).sum(axis=(1, 3))
    # Manual mean instead of np.nanmean: all-NaN border blocks otherwise emit a
    # RuntimeWarning (and make the PowerShell job look failed).
    finite = np.isfinite(block)
    nfinite = finite.sum(axis=(1, 3))
    sums = np.nansum(block, axis=(1, 3), dtype=np.float64)
    ds = np.full(sums.shape, np.nan, dtype=np.float64)
    good = (nfinite > 0) & (cnt >= f * f * 0.5)
    ds[good] = sums[good] / nfinite[good]
    west, south, east, north = grid["bounds"]
    extent = [west, west + W2 * pix, north - H2 * pix, north]

    panels = []
    if display_auto is not None and display_auto.get("rgb_b") is not None:
        panels.append("dom")
    panels.append("delta")
    fig, axs = plt.subplots(1, len(panels), figsize=(9 * len(panels) + 1, 9), dpi=145)
    if len(panels) == 1:
        axs = [axs]
    for ax, p in zip(axs, panels):
        if p == "dom":
            rgb = np.transpose(display_auto["rgb_b"], (1, 2, 0))
            ax.imshow(np.clip(rgb / 255.0, 0, 1),
                      extent=[extent[0], west + display_auto["shape"][1] * (display_auto["transform"].a),
                              north - display_auto["shape"][0] * abs(display_auto["transform"].e), north],
                      origin="upper")
            ax.set_title("B-period DOM + used boundary")
        else:
            im = ax.imshow(ds, cmap="RdBu_r", vmin=-3, vmax=3, extent=extent, origin="upper")
            ax.set_title("Delta z = z(B) - z(A) (m) + used boundary")
            cb = fig.colorbar(im, ax=ax, fraction=0.035, pad=0.02)
            cb.set_label("Delta z (m)")
        _plot_polygon(ax, used_geom, color="magenta", lw=2.0)
        if report["boundary_mode"] == "supplied" and auto is not None:
            _plot_polygon(ax, auto["geometry"], color="cyan", lw=1.2, ls="--")
        ax.set_xlabel("Easting (m)")
        ax.set_ylabel("Northing (m)")
        ax.set_aspect("equal")
    vv = report["volume"]
    fig.suptitle("Two-period DSM volume (trial/review) | mode=%s | area=%.6f km2 | net=%.1f m3 | lowering=%.1f m3 | raising=%.1f m3" % (
        report["boundary_mode"], vv["area_km2"], vv["net_m3"], vv["lowering_m3"], vv["raising_m3"]), fontsize=12)
    fig.tight_layout(rect=(0, 0.02, 1, 0.96))
    fig.savefig(path)
    plt.close(fig)


# ---------------------------------------------------------------------------
# Main orchestration
# ---------------------------------------------------------------------------

def _check_list_to_status(checks: list[dict[str, Any]], warnings: list[str]) -> str:
    if any(c.get("status") == "fail" for c in checks):
        return "fail"
    if warnings or any(c.get("status") == "warn" for c in checks):
        return "warn"
    return "pass"


def run_two_period(args: argparse.Namespace) -> dict[str, Any]:
    _require_geo()
    t0 = time.time()
    outdir = Path(args.outdir).expanduser()
    outdir.mkdir(parents=True, exist_ok=True)
    report_path = outdir / "two_period_volume_report.json"
    map_path = outdir / "two_period_volume_map.png"
    summary_path = outdir / "two_period_volume_summary.md"
    boundary_gj = outdir / "boundary_used.geojson"
    boundary_stem = outdir / "boundary_used"
    docx_path = Path(args.docx_out).expanduser() if args.docx_out else outdir / "两期算量报告.docx"
    if not args.overwrite:
        check_paths = [report_path, map_path, summary_path, boundary_gj]
        if not args.no_docx:
            check_paths.append(docx_path)
        for pth in check_paths:
            if pth.exists():
                raise VolumeError("输出已存在：%s。加 --overwrite 才覆盖本脚本产物。" % pth)

    info_a = resolve_survey(args.a, args.dom_a, args.label_a)
    info_b = resolve_survey(args.b, args.dom_b, args.label_b)
    quality_a = collect_terra_quality(info_a)
    quality_b = collect_terra_quality(info_b)
    emit("A: %s  [%s]" % (info_a["dsm"], info_a["label"]))
    emit("B: %s  [%s]" % (info_b["dsm"], info_b["label"]))
    if args.boundary:
        emit("boundary: supplied file -> %s" % args.boundary)
    else:
        emit("boundary: none supplied -> automatic DOM excavation-footprint mode")

    crs_a, crs_source_a = get_dataset_crs(info_a["dsm"], args.crs)
    crs_b, crs_source_b = get_dataset_crs(info_b["dsm"], args.crs)
    if crs_a is None or crs_b is None:
        raise VolumeError("无法取得 DSM 的投影 CRS；请用 --crs EPSG:xxxx 指定。"
                          "（A: %s, B: %s）" % (crs_source_a, crs_source_b))
    if crs_a is not None and crs_b is not None and not crs_a.equals(crs_b):
        raise VolumeError("A/B 坐标系统不一致：%s vs %s" % (_crs_name(crs_a), _crs_name(crs_b)))
    if not crs_a.is_projected:
        raise VolumeError("当前 DSM 的 CRS 不是投影坐标系（%s）；面积/体积需要投影坐标，请先统一到米制投影。" %
                          _crs_name(crs_a))
    crs_info = {"name": _crs_name(crs_a), "epsg": crs_a.to_epsg(),
                "source_a": crs_source_a, "source_b": crs_source_b}
    emit("CRS: %s" % crs_info["name"])

    progress("建立公共格网并读取两期 DSM", 5)
    grid = prepare_common_grid(info_a, info_b, args.pixel_size)
    all_stats = volume_stats(grid["delta"][grid["valid"]], grid["pixel_area_m2"])
    progress("公共有效区统计完成", 34)

    # Auto boundary is mandatory without a supplied boundary and is an optional
    # QA cross-check when a boundary is supplied.
    auto = None
    auto_error = None
    dom_ready = bool(info_a.get("dom") and info_b.get("dom")
                     and Path(info_a["dom"]).is_file() and Path(info_b["dom"]).is_file())
    if (not args.boundary) or (not args.skip_auto_check and dom_ready):
        try:
            if dom_ready:
                auto = derive_auto_boundary(
                    info_a, info_b, grid, args.auto_res,
                    args.exg_threshold, args.opening_radius, args.simplify)
                progress("自动 DOM 边界提取完成", 57)
            elif not args.boundary:
                raise VolumeError("自动模式需要两期 DOM 正射影像（<项目>/map/result.tif）。"
                                  "请提供 --dom-a/--dom-b，或用 --boundary 给定边界。")
        except Exception as exc:
            if not args.boundary:
                raise
            auto_error = str(exc)
            emit("WARN: auto cross-check skipped: %s" % exc)

    boundary_mode = "supplied" if args.boundary else "auto"
    checks: list[dict[str, Any]] = []
    warnings: list[str] = []
    notices: list[str] = []
    errors: list[str] = []
    if boundary_mode == "supplied" and auto_error:
        warnings.append("自动影像边界交叉核验未能执行：%s" % auto_error)
    boundary_info: dict[str, Any] = {}
    used_geom: Any
    auto_cross: dict[str, Any] | None = None
    source_info: dict[str, Any] | None = None
    geometry_repaired = False
    input_geometry_valid = True

    if boundary_mode == "supplied":
        progress("读取并核验给定边界", 58)
        source_info = load_boundary(args.boundary, args.boundary_crs, crs_a)
        input_geometry_valid = bool(source_info["geometry"].is_valid)
        geom = source_info["geometry"]
        if not input_geometry_valid:
            try:
                from shapely.validation import make_valid
                nv = _polygon_only(make_valid(geom))
                if nv is None:
                    raise VolumeError("给定边界自相交/无效且 make_valid 后不是面")
                geom = nv
                geometry_repaired = True
                warnings.append("给定边界几何无效，已 make_valid 修复；请核对原文件。")
            except Exception as exc:
                raise VolumeError("给定边界几何无效且修复失败: %s" % exc)
        try:
            geom = transform_geometry(geom, source_info["crs"], crs_a)
        except Exception as exc:
            raise VolumeError("给定边界 CRS 转换失败: %s" % exc)
        if not geom.is_valid:
            try:
                from shapely.validation import make_valid
                nv = _polygon_only(make_valid(geom))
                if nv is None:
                    raise VolumeError("边界转换到 DSM 坐标系后无效")
                geom = nv
                geometry_repaired = True
                warnings.append("边界转换到 DSM 坐标系后修复了几何。")
            except Exception as exc:
                raise VolumeError("边界转换后无效: %s" % exc)
        used_geom = geom

        bm = _geom_mask(used_geom, grid["shape"], grid["transform"])
        covered = bm & grid["valid"]
        ncov = int(covered.sum())
        if ncov == 0:
            raise VolumeError("给定边界与两期共同有效 DSM 完全没有重叠。")
        covered_km2 = float(ncov * grid["pixel_area_m2"] / 1e6)
        boundary_area_km2 = float(used_geom.area / 1e6)
        coverage_ratio = min(1.0, covered_km2 / boundary_area_km2) if boundary_area_km2 > 0 else 0.0
        volume = volume_stats(grid["delta"][covered], grid["pixel_area_m2"])

        checks.append({"id": "boundary_geometry", "status": "pass" if used_geom.is_valid and not geometry_repaired else "warn",
                       "value": used_geom.geom_type + (" (repaired)" if geometry_repaired else ""),
                       "note": "面几何有效" if used_geom.is_valid else "无效"})
        chk = "pass" if coverage_ratio >= args.min_coverage - 1e-9 else "warn"
        checks.append({"id": "data_coverage", "status": chk, "value": round(coverage_ratio, 6),
                       "threshold": args.min_coverage,
                       "note": "给定边界中有 %.4f%% 的面积落在两期共同有效 DSM 内" % (coverage_ratio * 100)})
        if chk == "warn":
            warnings.append("给定边界覆盖不全：%.4f%% 面积在共同有效 DSM 外（覆盖阈值 %.2f%%）；边界外部分未计算。" % (
                (1 - coverage_ratio) * 100, args.min_coverage * 100))
        warnings.extend(source_info.get("warnings", []))
        notices.extend(source_info.get("notes", []))

        if auto is not None:
            auto_cross = geometry_overlap(used_geom, auto["geometry"])
            iou = auto_cross.get("iou", 0.0)
            st = "pass" if iou >= args.min_auto_iou else "warn"
            checks.append({"id": "auto_footprint_agreement", "status": st, "value": round(iou, 6),
                           "threshold": args.min_auto_iou,
                           "note": "仅作核验：给定范围 vs 自动影像提取范围 IoU=%.4f" % iou})
            if st == "warn":
                warnings.append("给定边界与自动 DOM 裸地边界差异较大（IoU %.3f，阈值 %.2f）；未替换给定边界，请人工核对。" % (
                    iou, args.min_auto_iou))

        boundary_info = {
            "mode": "supplied",
            "source": source_info["path"],
            "format": source_info["format"],
            "input_crs": _crs_name(source_info["crs"]),
            "crs_source": source_info["crs_source"],
            "area_km2": boundary_area_km2,
            "covered_area_km2": covered_km2,
            "coverage_ratio": coverage_ratio,
            "uncovered_area_km2": max(0.0, boundary_area_km2 - covered_km2),
            "input_geometry_valid": input_geometry_valid,
            "geometry_repaired": geometry_repaired,
            "vertices": (len(used_geom.exterior.coords) if used_geom.geom_type == "Polygon" else None),
            "holes": (len(used_geom.interiors) if used_geom.geom_type == "Polygon" else None),
            "source_notes": source_info["notes"],
            "source_warnings": source_info.get("warnings", []),
        }

    else:
        assert auto is not None
        used_geom = auto["geometry"]
        bm = _geom_mask(used_geom, grid["shape"], grid["transform"])
        covered = bm & grid["valid"]
        ncov = int(covered.sum())
        covered_km2 = float(ncov * grid["pixel_area_m2"] / 1e6)
        boundary_area_km2 = float(used_geom.area / 1e6)
        coverage_ratio = min(1.0, covered_km2 / boundary_area_km2) if boundary_area_km2 > 0 else 0.0
        volume = volume_stats(grid["delta"][covered], grid["pixel_area_m2"])
        checks.append({"id": "boundary_geometry", "status": "pass" if used_geom.is_valid else "warn",
                       "value": used_geom.geom_type, "note": "自动提取面有效"})
        chk = "pass" if coverage_ratio >= args.min_coverage - 1e-9 else "warn"
        checks.append({"id": "data_coverage", "status": chk, "value": round(coverage_ratio, 6),
                       "threshold": args.min_coverage,
                       "note": "自动边界在共同有效 DSM 内的覆盖率 %.4f%%" % (coverage_ratio * 100)})
        if chk == "warn":
            warnings.append("自动边界有 %.4f%% 面积不在有效数据内。" % ((1 - coverage_ratio) * 100))
        stab = "pass" if auto["iou_a_b"] >= args.min_stability_iou else "warn"
        checks.append({"id": "auto_stability", "status": stab, "value": round(auto["iou_a_b"], 6),
                       "threshold": args.min_stability_iou,
                       "note": "两期自动边界 IoU=%.4f" % auto["iou_a_b"]})
        if stab == "warn":
            warnings.append("两期自动边界一致性偏低（IoU %.3f，阈值 %.2f），请复核。" % (
                auto["iou_a_b"], args.min_stability_iou))
        notices.append("自动边界 = 两期 DOM 裸地分割并集，是试算候选，不是法定/设计边界。")
        boundary_info = {
            "mode": "auto",
            "source": "auto:DOM ExG bare-ground segmentation",
            "format": "auto",
            "area_km2": boundary_area_km2,
            "covered_area_km2": covered_km2,
            "coverage_ratio": coverage_ratio,
            "uncovered_area_km2": max(0.0, boundary_area_km2 - covered_km2),
            "vertices": auto["vertices"],
            "holes": auto["holes"],
        }

    if auto is not None and boundary_mode == "supplied" and auto_cross is not None:
        auto_info_for_report = auto_summary(auto)
        auto_info_for_report["cross_check"] = auto_cross
    elif auto is not None:
        auto_info_for_report = auto_summary(auto)
    else:
        auto_info_for_report = None

    # optional extra outputs from final state
    status = _check_list_to_status(checks, warnings)
    report: dict[str, Any] = {
        "schema": SCHEMA,
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "status": "trial_only" if boundary_mode == "auto" else "supplied_boundary_validated",
        "boundary_mode": boundary_mode,
        "periods": {
            "a": {"label": info_a["label"], "dsm": info_a["dsm"], "dom": info_a.get("dom"),
                  "source_quality": quality_a},
            "b": {"label": info_b["label"], "dsm": info_b["dsm"], "dom": info_b.get("dom"),
                  "source_quality": quality_b},
        },
        "crs": crs_info,
        "common_grid": {
            "width": grid["shape"][1], "height": grid["shape"][0],
            "pixel_size_m": grid["pixel_size"], "pixel_area_m2": grid["pixel_area_m2"],
            "origin_top_left": [grid["transform"].c, grid["transform"].f],
            "bounds_west_south_east_north": list(grid["bounds"]),
            "valid_pixels": grid["valid_pixels"], "valid_area_km2": grid["valid_area_km2"],
            "source_resolutions_m": grid["source_resolutions"],
            "source_shapes": grid.get("source_shapes"),
            "source_valid_pixels": grid.get("source_valid_pixels"),
            "source_valid_area_km2": grid.get("source_valid_area_km2"),
        },
        "boundary": boundary_info,
        "volume": volume,
        "common_valid_statistics": all_stats,
        "verification": {
            "status": status,
            "checks": checks,
            "warnings": warnings,
            "notices": notices,
            "errors": errors,
        },
        "automatic_boundary": auto_info_for_report,
        "auto_cross_check_error": auto_error,
        "meaning": "delta = z(B)-z(A); net_m3 = sum(delta)*pixel_area; positive net means later surface higher. "
                   "DSM includes vegetation/equipment/stockpile. Not an in-situ ore reserve or certified quantity.",
        "runtime_seconds": round(time.time() - t0, 2),
    }
    if auto is not None and boundary_mode == "supplied":
        report["verification"]["auto_cross_check"] = auto_cross

    # write outputs
    progress("写出报告、边界、地图", 78)
    props = {
        "name": ("boundary_used_supplied" if boundary_mode == "supplied" else "auto_excavation_boundary_union"),
        "mode": boundary_mode,
        "area_km2": boundary_area_km2,
        "covered_area_km2": covered_km2,
        "note": ("User supplied boundary, volume uses this polygon; see report verification."
                 if boundary_mode == "supplied" else
                 "Automatic DOM ExG boundary, trial only; not a permitted/design boundary."),
    }
    if boundary_mode == "auto":
        props["method"] = auto["parameters"]["algorithm"]
        props["parameters"] = auto["parameters"]
        props["iou_a_b"] = auto["iou_a_b"]
    write_boundary_geojson(boundary_gj, used_geom, props, crs_a)
    if args.export_shp:
        wkt = None
        try:
            wkt = crs_a.to_wkt()
        except Exception:
            pass
        write_boundary_shapefile(boundary_stem, used_geom, props, wkt)

    if args.delta_out:
        dpath = Path(args.delta_out).expanduser()
        with rasterio.open(
            dpath, "w", driver="GTiff", height=grid["shape"][0], width=grid["shape"][1],
            count=1, dtype="float32", crs=grid["raster_crs"], transform=grid["transform"],
            nodata=-9999.0, compress="deflate", predictor=3, tiled=True
        ) as dst:
            dst.write(np.where(grid["valid"], grid["delta"], -9999.0).astype(np.float32), 1)
        report["delta_raster"] = str(dpath)

    # map
    try:
        display_auto = auto["display"] if auto is not None else None
        render_map(map_path, grid, report, used_geom, auto, display_auto)
    except Exception as exc:
        warnings.append("地图输出失败: %s" % exc)
        report["verification"]["warnings"] = warnings
        report["verification"]["status"] = _check_list_to_status(checks, warnings)

    _atomic_write_text(report_path, json.dumps(_json_float(report), ensure_ascii=False, indent=2))
    _write_summary(summary_path, report)
    if not args.no_docx:
        try:
            from two_period_report import build_report as build_docx_report
            build_docx_report(report, map_path, docx_path)
            report["docx_report"] = str(docx_path)
            _atomic_write_text(report_path, json.dumps(_json_float(report), ensure_ascii=False, indent=2))
            _write_summary(summary_path, report)
        except Exception as exc:
            warnings.append("算量报告 DOCX 生成失败: %s" % exc)
            report["verification"]["warnings"] = warnings
            report["verification"]["status"] = _check_list_to_status(checks, warnings)
            _atomic_write_text(report_path, json.dumps(_json_float(report), ensure_ascii=False, indent=2))
            _write_summary(summary_path, report)
            emit("WARN: DOCX report not written: %s" % exc)

    emit("")
    emit("BOUNDARY MODE: %s" % boundary_mode)
    emit("VERIFICATION: %s" % report["verification"]["status"])
    for w in warnings:
        emit("WARN: " + w)
    emit("AREA km2: %.8f" % volume["area_km2"])
    emit("NET m3: %.2f" % volume["net_m3"])
    emit("LOWERING m3: %.2f" % volume["lowering_m3"])
    emit("RAISING m3: %.2f" % volume["raising_m3"])
    emit("GROSS m3: %.2f" % volume["gross_m3"])
    emit("REPORT: %s" % report_path)
    emit("MAP: %s" % map_path)
    if not args.no_docx and report.get("docx_report"):
        emit("DOCX: %s" % report["docx_report"])
    if args.export_shp:
        emit("SHP: %s" % str(boundary_stem) + ".shp")
    emit("runtime %.1f s" % (time.time() - t0))
    return report


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="两期 DSM/DTM 算量：给了边界就按给定边界并核验；没给边界就从两期 DOM 自动找边界。",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    p.add_argument("--a", required=True, help="A 期（前一期）项目目录或 dsm.tif")
    p.add_argument("--b", required=True, help="B 期（后一期）项目目录或 dsm.tif")
    p.add_argument("--outdir", required=True, help="输出目录")
    p.add_argument("--boundary", help="给定范围：.geojson/.json/.shp/.kml/.dxf/.3ds(3DMine文本)；不给则自动找边界")
    p.add_argument("--boundary-crs", help="给定边界的 CRS，例如 EPSG:4548 或 EPSG:4326；默认从文件读")
    p.add_argument("--crs", help="覆盖两个 DSM 的数据集投影 CRS（默认读 .prj）")
    p.add_argument("--dom-a", help="A 期 DOM 的 result.tif；默认从项目目录找")
    p.add_argument("--dom-b", help="B 期 DOM 的 result.tif；默认从项目目录找")
    p.add_argument("--label-a", help="A 期显示标签")
    p.add_argument("--label-b", help="B 期显示标签")
    p.add_argument("--pixel-size", type=float, default=None,
                   help="公共格网像元大小（米），默认两期较小分辨率的3位小数")
    p.add_argument("--auto-res", type=float, default=DEFAULT_AUTO_RES_M,
                   help="自动 DOM 边界分类分辨率（米）")
    p.add_argument("--exg-threshold", type=float, default=DEFAULT_EXG_THRESHOLD,
                   help="自动边界的 ExG 裸土阈值")
    p.add_argument("--opening-radius", type=float, default=DEFAULT_OPENING_RADIUS_M,
                   help="自动边界的开运算半径（米）")
    p.add_argument("--simplify", type=float, default=DEFAULT_SIMPLIFY_M,
                   help="自动边界多边形简化容差（米）")
    p.add_argument("--min-coverage", type=float, default=DEFAULT_MIN_COVERAGE,
                   help="给定/自动边界在有效数据内的覆盖率低于此值时标警告")
    p.add_argument("--min-auto-iou", type=float, default=DEFAULT_MIN_AUTO_IOU,
                   help="给定边界与自动影像边界的 IoU 低于此值时标警告")
    p.add_argument("--min-stability-iou", type=float, default=DEFAULT_MIN_STABILITY_IOU,
                   help="自动模式下两期边界 IoU 低于此值时标警告")
    p.add_argument("--skip-auto-check", action="store_true",
                   help="给定边界时跳过自动影像边界交叉核验")
    p.add_argument("--export-shp", action="store_true",
                   help="额外交付 boundary_used.shp/.dbf/.shx/.prj/.cpg")
    p.add_argument("--delta-out", help="额外写出差高 GeoTIFF（PATH）")
    p.add_argument("--docx-out", help="算量报告 DOCX 路径（默认 <outdir>/两期算量报告.docx）")
    p.add_argument("--no-docx", action="store_true", help="不自动生成算量报告 DOCX")
    p.add_argument("--overwrite", action="store_true", help="覆盖本脚本已有的输出文件")
    p.add_argument("--strict", action="store_true",
                   help="有警告时也以非零退出码退出")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        report = run_two_period(args)
    except VolumeError as exc:
        print("ERROR: %s" % exc, flush=True)
        return 2
    except Exception:
        traceback.print_exc()
        return 1
    if args.strict and report["verification"]["status"] != "pass":
        return 3
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
