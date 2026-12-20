# -*- coding: utf-8 -*-
"""采矿权 / 探矿权范围 → 奥维 SHP / 工程 SHP / CSV / KML / 示意图 通用生成脚本（参数化）

用法：
    python3 build_mine_shp.py --config mine.json [--outdir DIR] [--report report.json]

config JSON 结构见 references/license-fields.md。
输入支持两种形态（coord.input_kind，缺省按拐点键名自动判断）：
    gk      米制高斯-克吕格投影 N/E（可含带号前缀，zone 必填）
    lonlat  经纬度 lon/lat（十进制度或度分秒字符串，CGCS2000 或 WGS84）
支持任意 CGCS2000 3°带、6°带；一个证多个独立区块（blocks）逐块出要素。
产物（前缀 prefix）：
    {prefix}_矿区范围_WGS84.{shp,shx,dbf,prj,cpg}      奥维面要素（每区块一条记录）
    {prefix}_拐点_WGS84.{shp,shx,dbf,prj,cpg}          奥维拐点
    {prefix}_矿区范围_CGCS2000_GK{zone}.{...}          工程面要素
    {prefix}_拐点_CGCS2000_GK{zone}.{...}
    {prefix}_拐点坐标对照.csv
    {prefix}_矿区范围.kml
    矿区范围示意图.png
    使用说明.md
    {prefix}_奥维导入_WGS84.zip
    {prefix}_工程用_CGCS2000_GK{zone}.zip
"""
import argparse, csv, html, json, math, os, re, shutil, sys, zipfile
from xml.sax.saxutils import escape as xml_escape

__version__ = "1.1.0"


def _force_utf8_stdio() -> None:
    """Windows 下 stdout 被重定向/捕获时默认 cp936，遇 ²/↔ 会崩；统一改 UTF-8。"""
    for _stream in (sys.stdout, sys.stderr):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass


_force_utf8_stdio()

if sys.version_info < (3, 10):
    raise SystemExit("本技能需要 Python 3.10+（代码使用了 X | Y 类型注解）。")

try:
    from pyproj import CRS, Transformer, Geod
    import shapefile
except ImportError as exc:  # 首次使用未装依赖时给可读提示，而不是 traceback
    raise SystemExit(f"缺少依赖：{exc}\n请先执行：pip install -r requirements.txt")

try:
    from _core import (SUPPORTED_CRS, ACCEPTED_HINT, KIND_GK, KIND_LONLAT,
                       blocks_crossed, is_wgs84_semantic, normalize_blocks,
                       resolve_source_crs, resolve_zone, self_intersections_xy,
                       signed_area_xy)
except ImportError:
    # 非脚本方式（被其他程序 import）时补上同目录搜索路径
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from _core import (SUPPORTED_CRS, ACCEPTED_HINT, KIND_GK, KIND_LONLAT,
                       blocks_crossed, is_wgs84_semantic, normalize_blocks,
                       resolve_source_crs, resolve_zone, self_intersections_xy,
                       signed_area_xy)

# meta 必填字段（与 references/license-fields.md 第 1 节一致）；探矿权无开采方式/规模/深度
REQUIRED_META = ("holder", "licno", "minename", "mineral", "area_km2",
                 "valid", "issuer", "location")
MINE_META = ("method", "scale", "depth")
RIGHT_TYPES = ("采矿权", "探矿权")
_AREA_TOL = 0.01          # 面积复核相对误差上限
_GEOD = Geod(ellps="GRS80")


def check_meta(meta: dict, right_type: str) -> None:
    """meta 缺失/空值时给可读提示，避免 KeyError traceback。"""
    required = list(REQUIRED_META) + (list(MINE_META) if right_type == "采矿权" else [])
    missing = [k for k in required
               if k not in meta or meta[k] is None or str(meta[k]).strip() == ""]
    if missing:
        raise SystemExit("配置 meta 缺少必填字段：" + "、".join(missing)
                         + f"（right_type={right_type}，见 references/license-fields.md 第 1 节）")
    try:
        float(meta["area_km2"])
    except (TypeError, ValueError):
        raise SystemExit(f"meta.area_km2 必须是数值（km²），收到 {meta['area_km2']!r}")


def output_meta(meta: dict, right_type: str) -> dict:
    """补齐 dbf 用的输出字段；探矿权没有的开采方式/规模/深度用「—」。"""
    out = dict(meta)
    out["right_type"] = right_type
    for key in MINE_META:
        out[key] = str(out.get(key) or "").strip() or "—"
    return out


# ---------------------------------------------------------------------------
# 坐标系统
# ---------------------------------------------------------------------------

def _central_meridian(coord: dict) -> float:
    if coord.get("central_meridian") is not None:
        return float(coord["central_meridian"])
    zone = int(coord["zone"])
    ztype = str(coord.get("zone_type", "3"))
    if ztype == "3":
        return zone * 3          # 3°带：中央经线 = 带号 × 3（111°E = 37 带）
    elif ztype == "6":
        return zone * 6 - 3      # 6°带：中央经线 = 带号 × 6 − 3
    raise ValueError(f"zone_type 仅支持 3 / 6，收到 {ztype}")


# 中央经线 CM 系列 EPSG 映射（false easting 500000，对应剥离带号后的东坐标）：
#   6°带 CM 75E–135E → 4502–4512；3°带 CM 75E–135E → 4534–4554
_EPSG_CM_TABLE = {"3": {}, "6": {}}
for _ztype, _rng in (("6", range(4502, 4513)), ("3", range(4534, 4555))):
    for _code in _rng:
        try:
            _c = CRS.from_epsg(_code)
            _m = re.search(r"CM (\d+)E", _c.name)
            if _m:
                _EPSG_CM_TABLE[_ztype][float(_m.group(1))] = _code
        except Exception:
            pass

# CGCS2000 地理坐标系（EPSG:4490）WKT1，用于构造无标准 EPSG 时的可读投影定义
_GEOCRS_WKT1 = CRS.from_epsg(4490).to_wkt(version="WKT1_GDAL")


def _fallback_projected_crs(cm: float, ztype: str) -> CRS:
    """无标准 EPSG 时，用 CGCS2000 地理坐标系 + 横轴墨卡托构造名称可读的投影 CRS。"""
    prefix = "3-degree Gauss-Kruger" if ztype == "3" else "Gauss-Kruger"
    wkt = (f'PROJCS["CGCS2000 / {prefix} CM {cm:g}E",' + _GEOCRS_WKT1 +
           ',PROJECTION["Transverse_Mercator"],'
           'PARAMETER["False_Easting",500000.0],PARAMETER["False_Northing",0.0],'
           f'PARAMETER["Central_Meridian",{cm:g}],PARAMETER["Scale_Factor",1.0],'
           'PARAMETER["Latitude_Of_Origin",0.0],UNIT["Meter",1.0]]')
    return CRS.from_user_input(wkt)


def build_source_crs(coord: dict):
    cm = _central_meridian(coord)
    ztype = str(coord.get("zone_type", "3"))
    epsg = _EPSG_CM_TABLE.get(ztype, {}).get(round(cm, 3))
    crs = CRS.from_epsg(epsg) if epsg else _fallback_projected_crs(cm, ztype)
    return crs, cm, epsg


def write_prj(path: str, crs: CRS) -> None:
    """按 Shapefile 惯例写 .prj：WKT1_ESRI → WKT1_GDAL → WKT2_2019 依次尝试。"""
    for ver in ("WKT1_ESRI", "WKT1_GDAL", "WKT2_2019"):
        try:
            wkt = crs.to_wkt(version=ver)
        except Exception:
            continue
        if not wkt or "unknown" in wkt.lower():
            continue
        with open(path, "w", encoding="utf-8") as f:
            f.write(wkt)
        return
    raise ValueError(f"无法为 {crs.name} 生成可读的 WKT 定义")


def write_cpg(path: str) -> None:
    """声明 dbf 属性编码。pyshp 不写 .cpg、语言驱动字节为 0，
    中文 Windows 下 ArcGIS/CASS 会按本地代码页(cp936)误读 UTF-8 属性而乱码。"""
    with open(path, "w", encoding="ascii") as f:
        f.write("UTF-8")


# ---------------------------------------------------------------------------
# 几何工具
# ---------------------------------------------------------------------------

def planar_area_km2(pts) -> float:
    """投影平面 shoelace 面积（km²），pts 为 (no, x, y)。"""
    return abs(signed_area_xy([(p[1], p[2]) for p in pts])) / 1e6


def geodesic_area_km2(pts) -> float:
    """椭球面多边形面积（km²），pts 为 (no, lon, lat)；经纬度输入用它复核证载面积。"""
    lons = [p[1] for p in pts]
    lats = [p[2] for p in pts]
    area, _ = _GEOD.polygon_area_perimeter(lons, lats)
    return abs(area) / 1e6


def _dp(text) -> int:
    """字符串小数位数。"""
    s = str(text).strip()
    return len(s.split(".", 1)[1]) if "." in s else 0


def _decimals(value, raw=None) -> int:
    """CSV 输出小数位：优先按证上原始写法，最少 2 位（证上 3 位不截断）。"""
    if raw is not None:
        s = str(raw).strip()
        if s and "e" not in s.lower():
            return max(_dp(s), 2)
    s = repr(float(value))
    if "e" in s.lower():
        return 2
    return max(_dp(s), 2)


def utf8_size(text: str, pad: int = 8) -> int:
    """DBF 字符字段 size = UTF-8 字节长度 + 余量（中文 3 字节/字）。"""
    return max(len(str(text).encode("utf-8")) + pad, 16)


def sanity_check_proj(pts):
    """投影坐标量级检查，返回错误信息列表。"""
    errs = []
    for no, E, N in pts:
        if not (1.5e6 <= N <= 6.0e6):
            errs.append(f"拐点{no} N={N:.2f} 不在中国高斯北坐标量级（疑似 X/Y 颠倒或单位错误）")
        if not (1e5 <= E <= 9e5):
            errs.append(f"拐点{no} 剥离后 E'={E:.2f} 超出 500km±400km（疑似带号/前缀错误）")
    return errs


def sanity_check_geo(pts):
    """经纬度落点检查（中国范围）与非有限值检查。"""
    errs = []
    for no, lon, lat in pts:
        if not (math.isfinite(lon) and math.isfinite(lat)):
            errs.append(f"拐点{no} 经纬度为非有限值（坐标非法）")
        elif not (70 <= lon <= 140 and 0 <= lat <= 60):
            errs.append(f"拐点{no} 落点 {lon:.4f},{lat:.4f} 不在中国范围")
    return errs


# --- 基准（source_crs）与输入语义门禁 -------------------------------------

_SUPPORTED_CRS = SUPPORTED_CRS


def assert_supported_source_crs(coord: dict, kind: str) -> tuple[str, str]:
    """校验基准与输入形态，返回 (基准规范名, 展示名)。

    gk 只接受 CGCS2000（米制投影）；lonlat 接受 CGCS2000 或 WGS84。
    """
    src = coord.get("source_crs", _SUPPORTED_CRS)
    if kind == KIND_GK:
        if is_wgs84_semantic(src):
            raise SystemExit(
                f"拒绝生成：source_crs={src} 为 WGS84 语义，但拐点给的是米制投影 N/E。\n"
                "- 投影坐标请用 CGCS2000；经纬度输入请改用 lon/lat 键。")
        if resolve_source_crs(src) is None:
            raise SystemExit(
                f"拒绝生成：coord.source_crs={src} 暂不支持。\n"
                f"- 本脚本仅实现 {_SUPPORTED_CRS}(GRS80)，未做 Xi'an80 / Beijing54 等基准的七参数转换。\n"
                f"- 可接受的写法：{ACCEPTED_HINT}。\n"
                "- 其他坐标系请先在专业软件中转换到 CGCS2000 后再生成。")
        return SUPPORTED_CRS, str(src)

    # 经纬度输入
    if is_wgs84_semantic(src):
        return "WGS84", str(src)
    if resolve_source_crs(src) is None:
        raise SystemExit(
            f"拒绝生成：coord.source_crs={src} 暂不支持经纬度输入。\n"
            "- 经纬度请用 CGCS2000(4490) 或 WGS84；Xi'an80 / Beijing54 需先做基准转换。")
    return SUPPORTED_CRS, str(src)


def assert_gk_magnitude(blocks):
    """米制投影输入若量级像经纬度（度），直接拒绝。"""
    for b in blocks:
        for c in b["corners"]:
            if abs(c["e"]) < 1000 and abs(c["n"]) < 1000:
                raise SystemExit(
                    f"拒绝生成：区块 {b['no']} 拐点 {c['no']} 的 N={c['n']}、E={c['e']} "
                    "量级像经纬度（度）。\n- 米制投影用 N/E 键；经纬度请用 lon/lat 键。")


# --- 环方向与自相交 -------------------------------------------------------

def ensure_clockwise(coords):
    """面环统一为顺时针（Shapefile 外环惯例）；coords 为 [(x, y)]，整体反转。"""
    if signed_area_xy(coords) > 0:
        return list(reversed(coords))
    return list(coords)


def self_intersections(pts):
    """(x, y) 顶点序自相交/共线重叠检测（实现在 _core，与 validate 共用）。"""
    return self_intersections_xy(pts)


# ---------------------------------------------------------------------------
# SHP 写出
# ---------------------------------------------------------------------------

POLY_FIELDS = [
    ("BLOCK", "C", "block"),
    ("RTYPE", "C", "right_type"),
    ("HOLDER", "C", "holder"),
    ("LICNO", "C", "licno"),
    ("MINENAME", "C", "minename"),
    ("MINERAL", "C", "mineral"),
    ("METHOD", "C", "method"),
    ("SCALE", "C", "scale"),
    ("AREA", "N", None),        # 证载总面积（km²）
    ("AREA_CALC", "N", None),   # 本区块计算面积（km²）
    ("DEPTH", "C", "depth"),
    ("VALID", "C", "valid"),
    ("ISSUER", "C", "issuer"),
]


def write_polygon(path: str, crs: CRS, blocks, coord_key: str, meta: dict,
                  total_area: float):
    """每个区块写一条面记录（不在区块之间连线）。"""
    w = shapefile.Writer(path, shapeType=shapefile.POLYGON, encoding="utf-8")
    for fname, ftype, mkey in POLY_FIELDS:
        if ftype == "N":
            w.field(fname, "N", decimal=4)
        elif mkey == "block":
            w.field(fname, ftype, size=8)
        else:
            w.field(fname, ftype, size=utf8_size(meta[mkey]))
    for b in blocks:
        ring = ensure_clockwise([(p[1], p[2]) for p in b[coord_key]])
        ring.append(ring[0])
        w.poly([ring])
        w.record(b["no"], meta["right_type"], meta["holder"], meta["licno"],
                 meta["minename"], meta["mineral"], meta["method"], meta["scale"],
                 total_area, round(b["area_km2"], 4),
                 meta["depth"], meta["valid"], meta["issuer"])
    w.close()
    write_prj(path + ".prj", crs)
    write_cpg(path + ".cpg")


def write_points(path: str, crs: CRS, blocks, coord_key: str, meta: dict):
    w = shapefile.Writer(path, shapeType=shapefile.POINT, encoding="utf-8")
    w.field("BLOCK", "C", size=8)
    w.field("PTNO", "C", size=6)
    w.field("HOLDER", "C", size=utf8_size(meta["holder"]))
    w.field("LICNO", "C", size=utf8_size(meta["licno"], 4))
    for b in blocks:
        for p in b[coord_key]:
            w.point(p[1], p[2])
            w.record(b["no"], p[0], meta["holder"], meta["licno"])
    w.close()
    write_prj(path + ".prj", crs)
    write_cpg(path + ".cpg")


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------

def _gate_message(errs, total_fail: bool, rel: float, bbox) -> str:
    """把门禁失败原因拼成一段可读文本（dry-run 与实际生成共用）。"""
    lines = [f"- {e}" for e in errs]
    if total_fail:
        lines.append(f"- 面积复核偏差 {rel*100:.3f}% 超 {_AREA_TOL*100:.0f}%（或退化面）")
    if bbox:
        lines.append(f"- 落点 bbox: lon {bbox['lon_min']:.4f}~{bbox['lon_max']:.4f}, "
                     f"lat {bbox['lat_min']:.4f}~{bbox['lat_max']:.4f}")
    return "\n".join(lines) + "\n"


def _resolve_zone(coord: dict, kind: str, blocks):
    """调用 _core.resolve_zone，把 ValueError 转成可读退出信息。"""
    try:
        return resolve_zone(coord, kind, blocks)
    except ValueError as exc:
        raise SystemExit(str(exc))


def main(cfg: dict, outdir: str | None = None, dry_run: bool = False,
         strict: bool = True) -> dict:
    meta = cfg.get("meta") or {}
    coord = cfg.get("coord") or {}
    output = cfg.get("output") or {}
    prefix = output.get("prefix")
    if not prefix:
        raise SystemExit("配置缺少 output.prefix（所有产物的文件名前缀）")
    outdir = outdir or output.get("dir")
    if not outdir:
        raise SystemExit("output.dir 或 --outdir 必填（建议用绝对路径）")

    right_type = str(meta.get("right_type") or "采矿权").strip()
    if right_type not in RIGHT_TYPES:
        raise SystemExit(f"meta.right_type 仅支持 采矿权 / 探矿权，收到 {right_type!r}")
    check_meta(meta, right_type)
    try:
        kind, blocks = normalize_blocks(cfg)
    except ValueError as exc:
        raise SystemExit(f"配置有误：{exc}")
    src_label, src_display = assert_supported_source_crs(coord, kind)
    if kind == KIND_GK:
        assert_gk_magnitude(blocks)

    warnings = []
    ztype, zone, cm, zone_auto = _resolve_zone(coord, kind, blocks)
    epsg = _EPSG_CM_TABLE.get(ztype, {}).get(round(cm, 3))
    crs_geo = CRS.from_epsg(4326)
    if zone_auto:
        warnings.append(f"未指定工程带号，已按平均经度自动取 {ztype}°带第 {zone} 带"
                        f"（中央经线 {cm:g}°E），可用 coord.zone 固定")

    # ---- 转换器与坐标 ----
    if kind == KIND_GK:
        crs_src = build_source_crs({**coord, "zone": zone})[0]
        t_geo = Transformer.from_crs(crs_src, crs_geo, always_xy=True)
        t_proj = None
        crs_proj = crs_src
    else:
        crs_src_geo = CRS.from_epsg(4326) if src_label == "WGS84" else CRS.from_epsg(4490)
        crs_proj = build_source_crs({"zone_type": ztype, "zone": zone})[0]
        t_geo = Transformer.from_crs(crs_src_geo, crs_geo, always_xy=True)
        t_proj = Transformer.from_crs(crs_src_geo, crs_proj, always_xy=True)
        if src_label == "WGS84":
            warnings.append("输入为 WGS84 经纬度：按 WGS84 输出，未做基准改正")

    strip = coord.get("east_with_zone", True)
    prepared, errs = [], []
    for b in blocks:
        src_pts, geo_pts, proj_pts, raws = [], [], [], []
        if kind == KIND_GK:
            for c in b["corners"]:
                E_full, N = float(c["e"]), float(c["n"])
                E = E_full - zone * 1_000_000 if strip else E_full
                lon, lat = t_geo.transform(E, N)
                src_pts.append((c["no"], E_full, N))     # 证载原值（含带号）
                geo_pts.append((c["no"], lon, lat))
                proj_pts.append((c["no"], E, N))         # E′ 剥离带号
                raws.append((c.get("n_raw"), c.get("e_raw")))
        else:
            for c in b["corners"]:
                lon_src, lat_src = float(c["lon"]), float(c["lat"])
                lon, lat = t_geo.transform(lon_src, lat_src)
                E, N = t_proj.transform(lon_src, lat_src)
                src_pts.append((c["no"], lon_src, lat_src))
                geo_pts.append((c["no"], lon, lat))
                proj_pts.append((c["no"], E, N))
                raws.append((c.get("lat_raw"), c.get("lon_raw")))
        prepared.append({"no": b["no"], "name": b["name"],
                         "area_reported_km2": b["area_km2"],
                         "src": src_pts, "geo": geo_pts, "proj": proj_pts, "raws": raws,
                         "plane": proj_pts if kind == KIND_GK else src_pts,
                         "area_km2": (planar_area_km2(proj_pts) if kind == KIND_GK
                                      else geodesic_area_km2(geo_pts))})

    # ---- 写前门禁 ----
    if zone is not None:
        expect_cm = zone * 3 if ztype == "3" else zone * 6 - 3
        if abs(cm - expect_cm) > 1e-6:
            errs.append(f"central_meridian={cm} 与 {ztype}°带 {zone} 带理论中央经线 {expect_cm}°E 不一致")

    if kind == KIND_GK and isinstance(strip, bool):
        for b in prepared:
            for no, E_full, N in b["src"]:
                if strip:
                    prefix_zone = int(E_full // 1_000_000)
                    if prefix_zone != zone:
                        errs.append(f"区块 {b['no']} 拐点 {no} E={E_full} 带号前缀 {prefix_zone} 与 zone={zone} 不一致")
                elif E_full >= 1_000_000:
                    errs.append(f"区块 {b['no']} 拐点 {no} E={E_full} 但 east_with_zone=false，疑似仍含带号前缀")

    for b in prepared:
        xy = [(p[1], p[2]) for p in b["plane"]]
        seen = set()
        for (no, x, y) in b["plane"]:
            key = (round(x, 6), round(y, 6))
            if key in seen:
                errs.append(f"区块 {b['no']} 拐点 {no} 与同区块内其他拐点坐标完全重复")
            seen.add(key)
        hits = self_intersections(xy)
        if hits:
            pairs = "、".join(f"边{i}↔边{j}（{kind_name}）" for i, j, kind_name in hits)
            errs.append(f"区块 {b['no']} 多边形顶点序异常：{pairs}"
                        f"（边号按拐点顺序，边 k 连接点 k→k+1，首尾边为第 {len(b['plane'])} 条）")

    crossed = blocks_crossed([(b["no"], [(p[1], p[2]) for p in b["plane"]]) for b in prepared])
    for a_no, b_no in crossed:
        errs.append(f"区块 {a_no} 与区块 {b_no} 的边界相交：区块间不应交叉重叠"
                    "（请检查是否把不同区块的拐点混在一起）")

    # 面积复核：总面积对 meta.area_km2，逐块对 block.area_km2（若给）
    total_area = sum(b["area_km2"] for b in prepared)
    reported = float(meta["area_km2"])
    rel = abs(total_area - reported) / reported if reported else 1.0
    if total_area <= 0:
        errs.append("平面面积为 0，拐点构成退化面")
    for b in prepared:
        if b["area_reported_km2"]:
            rel_b = abs(b["area_km2"] - b["area_reported_km2"]) / b["area_reported_km2"]
            if rel_b > _AREA_TOL:
                errs.append(f"区块 {b['no']} 面积复核偏差 {rel_b*100:.3f}% 超 "
                            f"{_AREA_TOL*100:.0f}%（计算 {b['area_km2']:.4f} / 证载 "
                            f"{b['area_reported_km2']:.4f} km²）")

    all_geo = [p for b in prepared for p in b["geo"]]
    all_proj = [p for b in prepared for p in b["proj"]]
    lons = [p[1] for p in all_geo]
    lats = [p[2] for p in all_geo]
    finite_geo = all(math.isfinite(x) for x in lons + lats)
    if finite_geo:
        bbox = {"lon_min": min(lons), "lon_max": max(lons),
                "lat_min": min(lats), "lat_max": max(lats)}
        bbox_out = {k: round(v, 6) for k, v in bbox.items()}
    else:
        bbox = None
        bbox_out = None
        errs.append("存在非有限经纬度（带号误剥或坐标非法）")

    errs += sanity_check_geo(all_geo)
    errs += sanity_check_proj(all_proj)
    if kind == KIND_LONLAT:
        limit = 1.5 if ztype == "3" else 3.0
        off = max(abs(p[1] - cm) for p in all_geo)
        if off > limit:
            warnings.append(f"有拐点距中央经线 {off:.2f}°，超过 {ztype}°带 ±{limit:g}° 推荐范围，"
                            "投影变形偏大，建议核对带号")
    total_fail = rel > _AREA_TOL or total_area <= 0
    area_pass = not total_fail and not any("面积复核" in e for e in errs)

    # 证号前缀与权利类型不一致：只提示，不阻断
    licno = str(meta["licno"]).strip()
    if right_type == "采矿权" and licno[:1].upper() == "T":
        warnings.append(f"right_type=采矿权，但证号 {licno} 以 T 开头（探矿权证号惯例），请核对")
    if right_type == "探矿权" and licno[:1].upper() == "C":
        warnings.append(f"right_type=探矿权，但证号 {licno} 以 C 开头（采矿权证号惯例），请核对")

    meta_out = output_meta(meta, right_type)
    tag = f"CGCS2000_GK{zone}"
    ovital_zip = f"{outdir}/{prefix}_奥维导入_WGS84.zip"
    gongcheng_zip = f"{outdir}/{prefix}_工程用_{tag}.zip"
    csv_path = f"{outdir}/{prefix}_拐点坐标对照.csv"
    kml_path = f"{outdir}/{prefix}_矿区范围.kml"

    report = {
        "version": __version__,
        "prefix": prefix,
        "kind": kind,
        "right_type": right_type,
        "crs": {"source": src_display, "zone_type": ztype, "zone": zone,
                "central_meridian": cm, "epsg": epsg, "zone_auto": zone_auto},
        "blocks": [{"no": b["no"], "name": b["name"], "corners": len(b["src"]),
                    "area_computed_km2": round(b["area_km2"], 4),
                    "area_reported_km2": b["area_reported_km2"]} for b in prepared],
        "corners": sum(len(b["src"]) for b in prepared),
        "area_reported_km2": reported,
        "area_computed_km2": round(total_area, 4),
        "area_rel_error": round(rel, 5),
        "area_pass": area_pass,
        "strict_pass": not errs and area_pass,
        "errors": list(errs),
        "warnings": warnings,
        "bbox": bbox_out,
        "outputs": {"ovital_zip": ovital_zip, "engineering_zip": gongcheng_zip,
                    "csv": csv_path, "kml": kml_path},
    }

    gate_msg = _gate_message(errs, total_fail, rel, bbox)
    if dry_run:
        # dry-run 同样是门禁：量级/落点/面积不过就非 0 退出，避免"报告看着没事"直接打包
        if strict and not report["strict_pass"]:
            raise SystemExit("dry-run 门禁未通过：\n" + gate_msg)
        return report

    if strict and not report["strict_pass"]:
        raise SystemExit("门禁 / 面积复核未通过，已停止生成：\n" + gate_msg)

    os.makedirs(outdir, exist_ok=True)

    # 1) 两套 SHP（每套 .shp/.shx/.dbf/.prj + .cpg；每区块一条面记录）
    write_polygon(f"{outdir}/{prefix}_矿区范围_WGS84", crs_geo, prepared, "geo",
                  meta_out, reported)
    write_points(f"{outdir}/{prefix}_拐点_WGS84", crs_geo, prepared, "geo", meta_out)
    write_polygon(f"{outdir}/{prefix}_矿区范围_{tag}", crs_proj, prepared, "proj",
                  meta_out, reported)
    write_points(f"{outdir}/{prefix}_拐点_{tag}", crs_proj, prepared, "proj", meta_out)

    # 2) CSV
    with open(csv_path, "w", newline="", encoding="utf-8-sig") as f:
        wr = csv.writer(f)
        if kind == KIND_GK:
            wr.writerow(["区块号", "拐点号",
                         f"N北坐标_m(CGCS2000_{ztype}度带_第{zone}带)",
                         f"E′东坐标_m(剥离{zone}带号)",
                         f"E东坐标_m(含带号{zone})",
                         "经度_WGS84", "纬度_WGS84"])
            for b in prepared:
                for (no, E_full, N), (_, E, _n), (_, lon, lat), (n_raw, e_raw) in zip(
                        b["src"], b["proj"], b["geo"], b["raws"]):
                    dn = _decimals(N, n_raw)
                    de = _decimals(E_full, e_raw)
                    wr.writerow([b["no"], no, f"{N:.{dn}f}", f"{E:.{de}f}",
                                 f"{E_full:.{de}f}", f"{lon:.8f}", f"{lat:.8f}"])
        else:
            wr.writerow(["区块号", "拐点号", "经度_源坐标系", "纬度_源坐标系",
                         "经度_WGS84", "纬度_WGS84",
                         f"N北坐标_m(CGCS2000_{ztype}度带_第{zone}带)",
                         f"E′东坐标_m(剥离{zone}带号)",
                         f"E东坐标_m(含带号{zone})"])
            for b in prepared:
                for (no, lon_src, lat_src), (_, lon, lat), (_, E, N) in zip(
                        b["src"], b["geo"], b["proj"]):
                    wr.writerow([b["no"], no, f"{lon_src:.8f}", f"{lat_src:.8f}",
                                 f"{lon:.8f}", f"{lat:.8f}",
                                 f"{N:.2f}", f"{E:.2f}", f"{E + zone * 1_000_000:.2f}"])

    # 3) KML（每个区块一个 Polygon；<name> 做 XML 转义）
    kml_name = xml_escape(str(meta["minename"]))
    kml_desc = "<br>".join([
        "采矿权人：" + html.escape(str(meta["holder"])),
        "许可证号：" + html.escape(str(meta["licno"])),
        ("矿种：" + html.escape(str(meta["mineral"]))
         + "  开采方式：" + html.escape(str(meta_out["method"]))
         + "  规模：" + html.escape(str(meta_out["scale"]))),
        "有效期：" + html.escape(str(meta["valid"])),
    ])
    kml = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<kml xmlns="http://www.opengis.net/kml/2.2">',
        f'<Document><name>{kml_name}</name>',
        '<Style><LineStyle><color>ff0000ff</color><width>2</width></LineStyle>',
        '<PolyStyle><color>40ff0000</color><outline>1</outline></PolyStyle></Style>',
    ]
    for b in prepared:
        ring = [f"{p[1]:.8f},{p[2]:.8f},0" for p in b["geo"]]
        ring.append(ring[0])
        block_label = f"区块{b['no']}" + (f" {b['name']}" if b["name"] else "")
        kml += [
            '<Placemark>',
            f'<name>{xml_escape(block_label)}</name>',
            f'<description><![CDATA[{kml_desc}<br>区块面积：{b["area_km2"]:.4f} km²]]></description>',
            f'<Polygon><outerBoundaryIs><LinearRing><coordinates>{" ".join(ring)}'
            '</coordinates></LinearRing></outerBoundaryIs></Polygon>',
            '</Placemark>',
        ]
    for b in prepared:
        for no, lon, lat in b["geo"]:
            kml += [f'<Placemark><name>区块{b["no"]}-拐点{xml_escape(str(no))}</name>',
                    f'<Point><coordinates>{lon:.8f},{lat:.8f},0</coordinates></Point></Placemark>']
    kml += ['</Document></kml>']
    with open(kml_path, "w", encoding="utf-8") as f:
        f.write("\n".join(kml))

    # 4) 示意图
    make_map(outdir, prefix, prepared, total_area, cfg)

    # 5) 使用说明
    write_readme(outdir, prefix, meta, meta_out, coord, prepared, kind, src_display,
                 zone, ztype, cm, epsg, zone_auto, total_area, strip)

    # 6) 打包（先清掉上次中断留下的 _pkg_*，否则旧文件会被打进来）
    ovital_dir, gongcheng_dir = "_pkg_ovital", "_pkg_gongcheng"
    for d in (ovital_dir, gongcheng_dir):
        shutil.rmtree(f"{outdir}/{d}", ignore_errors=True)
        os.makedirs(f"{outdir}/{d}", exist_ok=True)
    for f in os.listdir(outdir):
        if f.startswith(f"{prefix}_矿区范围_WGS84.") or f.startswith(f"{prefix}_拐点_WGS84."):
            shutil.copy(f"{outdir}/{f}", f"{outdir}/{ovital_dir}/")
        if f.startswith(f"{prefix}_矿区范围_{tag}.") or f.startswith(f"{prefix}_拐点_{tag}."):
            shutil.copy(f"{outdir}/{f}", f"{outdir}/{gongcheng_dir}/")
    shutil.copy(kml_path, f"{outdir}/{ovital_dir}/")
    shutil.copy(f"{outdir}/使用说明.md", f"{outdir}/{ovital_dir}/")
    shutil.copy(f"{outdir}/使用说明.md", f"{outdir}/{gongcheng_dir}/")

    make_zip(f"{outdir}/{ovital_dir}", ovital_zip)
    make_zip(f"{outdir}/{gongcheng_dir}", gongcheng_zip)
    shutil.rmtree(f"{outdir}/{ovital_dir}")
    shutil.rmtree(f"{outdir}/{gongcheng_dir}")

    return report


def make_zip(src_dir: str, zip_path: str):
    if os.path.exists(zip_path):
        os.remove(zip_path)
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for fn in sorted(os.listdir(src_dir)):
            zf.write(os.path.join(src_dir, fn), fn)


def make_map(outdir: str, prefix: str, blocks, area_km2: float, cfg: dict):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib import font_manager
    from matplotlib.ticker import FormatStrFormatter

    available = {f.name for f in font_manager.fontManager.ttflist}
    picked = [c for c in ("Noto Sans CJK SC", "Noto Sans CJK TC", "Source Han Sans SC",
                          "Source Han Sans CN", "WenQuanYi Zen Hei", "WenQuanYi Micro Hei",
                          "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", "SimHei")
              if c in available]
    # 回退 DejaVu Sans 补 ² 等 SimHei 缺失的字形（matplotlib>=3.6 支持字体回退）
    plt.rcParams["font.family"] = picked + ["DejaVu Sans"] if picked else ["DejaVu Sans"]
    plt.rcParams["axes.unicode_minus"] = False

    all_pts = [p for b in blocks for p in b["geo"]]
    lons = [p[1] for p in all_pts]
    lats = [p[2] for p in all_pts]
    mean_lat = sum(lats) / len(lats)
    aspect = 1 / max(math.cos(math.radians(mean_lat)), 0.3)
    # 图幅高度跟随矿区形状，避免狭长矿区在方形画布上留下大片空白
    lon_span = max(max(lons) - min(lons), 1e-6)
    lat_span = max(max(lats) - min(lats), 1e-6)
    fig_h = min(max(8.0 * aspect * lat_span / lon_span, 2.6), 9.5)
    fig, ax = plt.subplots(figsize=(8, fig_h))
    multi = len(blocks) > 1
    show_corner_labels = len(all_pts) <= 16
    for b in blocks:
        lon = [p[1] for p in b["geo"]] + [b["geo"][0][1]]
        lat = [p[2] for p in b["geo"]] + [b["geo"][0][2]]
        ax.fill(lon, lat, color="#C9D0D9", edgecolor="#1A2B4A", linewidth=2, alpha=0.7)
        for no, x, y in b["geo"]:
            ax.plot(x, y, "o", color="#B84C3A", markersize=6)
            if show_corner_labels:
                label = f"{b['no']}-{no}" if multi else no
                ax.annotate(label, (x, y), textcoords="offset points", xytext=(7, 5),
                            fontsize=10, color="#1A2B4A", fontweight="bold", zorder=6)
        cx = sum(p[1] for p in b["geo"]) / len(b["geo"])
        cy = sum(p[2] for p in b["geo"]) / len(b["geo"])
        if multi or b["name"]:
            label = f"区块{b['no']}"
            if b["name"] and b["name"] != label:
                label += f" {b['name']}"
            ax.annotate(label, (cx, cy), ha="center", va="center",
                        fontsize=9, color="#8C2F1F", zorder=7,
                        bbox=dict(boxstyle="round,pad=0.25", fc="white", ec="#8C2F1F",
                                  lw=0.8, alpha=0.9))
    title = cfg["output"].get("draw_title") or f"{prefix} 矿权范围（WGS84）"
    ax.set_title(f"{title}  面积 {area_km2:.4f} km²", fontsize=13, pad=12)
    ax.set_xlabel("经度（°E）"); ax.set_ylabel("纬度（°N）")
    # 直接写全经/纬度，禁用 0.0125 + “+1.114e2” 偏移量写法
    ax.xaxis.set_major_formatter(FormatStrFormatter("%.3f"))
    ax.yaxis.set_major_formatter(FormatStrFormatter("%.3f"))
    ax.tick_params(axis="x", labelrotation=30)
    ax.set_aspect(aspect)
    ax.margins(x=0.05, y=0.12)   # 给拐点号标注留出空间，避免压到标题
    ax.grid(alpha=0.3)
    fig.tight_layout()
    fig.savefig(f"{outdir}/矿区范围示意图.png", dpi=160)
    plt.close(fig)


def write_readme(outdir: str, prefix: str, meta: dict, meta_out: dict, coord: dict,
                 blocks, kind: str, src_display: str, zone, ztype, cm, epsg,
                 zone_auto: bool, total_area: float, strip: bool):
    is_mine = meta_out["right_type"] == "采矿权"
    epsg_line = f"EPSG:{epsg}" if epsg else "（由中央经线构造，无标准 EPSG 编号）"
    if kind == KIND_GK:
        east_note = (f"东坐标含带号 {zone} 与 500 km 假东偏移。" if strip
                     else "东坐标已按证载值使用（配置 east_with_zone=false，不含带号前缀）。")
        src_line = (f"{src_display}，高斯-克吕格 {ztype}° 带，第 {zone} 带"
                    f"（中央经线 {cm:.0f}°E，{epsg_line}），{east_note}")
        input_line = "证书拐点为米制高斯投影坐标（N 北 / E 东，含带号）。"
        e_prime_note = ("工程 SHP 存储**剥离带号后的 E′**（false easting 500000）；"
                        "CSV 同时给出 E′ 与含带号 E。")
    else:
        src_line = (f"{src_display} 经纬度；工程包按 CGCS2000 {ztype}° 带第 {zone} 带投影"
                    f"（中央经线 {cm:.0f}°E，{epsg_line}{'，带号按平均经度自动判定' if zone_auto else ''}）。")
        input_line = "证书拐点为经纬度坐标（度分秒或十进制度）。"
        e_prime_note = ("工程 SHP 存储**投影后的 E′**（false easting 500000）；"
                        "CSV 同时给出经纬度与含带号 E。")

    block_lines = []
    if len(blocks) > 1 or blocks[0]["name"]:
        block_lines = ["", "## 三、区块清单",
                       "| 区块号 | 名称 | 拐点数 | 计算面积 km² | 证载面积 km² |",
                       "|---|---|---|---|---|"]
        for b in blocks:
            rep = f"{b['area_reported_km2']:.4f}" if b["area_reported_km2"] else "—"
            block_lines.append(f"| {b['no']} | {b['name'] or '—'} | {len(b['src'])} | "
                               f"{b['area_km2']:.4f} | {rep} |")
        block_lines.append(f"| 合计 | — | {sum(len(b['src']) for b in blocks)} | "
                           f"{total_area:.4f} | {meta['area_km2']:.4f} |")

    text = f"""# {meta['minename']} {meta_out['right_type']}范围 数据说明

## 一、基本信息
- {'采矿权人' if is_mine else '探矿权人'}：{meta['holder']}
- 许可证号：{meta['licno']}
- {'矿山名称' if is_mine else '勘查项目名称'}：{meta['minename']}
- 矿种 / 开采方式 / 规模：{meta['mineral']} / {meta_out['method']} / {meta_out['scale']}
- {'矿区面积' if is_mine else '勘查面积'}：{meta['area_km2']:.4f} km²（计算面积复核 {total_area:,.4f} km²）
- 开采深度：{meta_out['depth']}
- 有效期：{meta['valid']}
- 发证机关：{meta['issuer']}
- 位置：{meta['location']}

## 二、坐标系
- 源坐标：{src_line}
- 输入形态：{input_line}
- 对外地图包：WGS84 经纬度（EPSG:4326），与奥维互动地图、Google Earth 等底图坐标系一致。
- 基准转换说明：CGCS2000 与 WGS84 椭球参数接近（GRS80 与 WGS84 椭球差异极小），但二者是不同基准。
  本脚本按恒等七参数（ballpark）直接转换，**未做历元与板块运动改正**；实地点位差异随地区与历元而异，
  通常为分米级以内，不能按厘米级精度使用。工程放样、报件请以本包内 CGCS2000 工程坐标为准。
{chr(10).join(block_lines)}

## 三、文件清单
### 1. 奥维导入包（WGS84 经纬度）
- {prefix}_矿区范围_WGS84.shp / .shx / .dbf / .prj / .cpg —— 矿权范围面（每区块一个面要素）
- {prefix}_拐点_WGS84.shp / .shx / .dbf / .prj / .cpg —— 各拐点（点要素，含 BLOCK 区块号）
- {prefix}_矿区范围.kml —— KML 备用（奥维可直接导入）

### 2. 工程用包（CGCS2000 / GK{zone} 投影坐标）
- {prefix}_矿区范围_CGCS2000_GK{zone}.shp / .shx / .dbf / .prj / .cpg
- {prefix}_拐点_CGCS2000_GK{zone}.shp / .shx / .dbf / .prj / .cpg
- 供 CASS、MapGIS、3DMine、ArcGIS 等工程软件使用。
- **坐标口径**：{e_prime_note}
- **属性编码**：dbf 为 UTF-8，`.cpg` 明确声明 `UTF-8`；若软件仍显示乱码，请在导入时手动指定 UTF-8 编码。
- 面要素外环统一按 Shapefile 惯例写入顺时针方向；点要素保持证载点序，不做反转。
- 区块之间**不会相连**：每个区块是独立面要素，BLOCK 字段区分。

### 3. 坐标对照
- {prefix}_拐点坐标对照.csv —— 逐区块、逐拐点的坐标对照（UTF-8，Excel 可直接打开）
- 列序：区块号 → 拐点号 → N / E′ / E（或经纬度）→ WGS84 经纬度。

## 四、奥维互动地图导入步骤（PC 版）
1. 将对应 ZIP 解压到同一文件夹（面、点 SHP 的四件套 + .cpg 必须成套，不可只取 .shp）。
2. 奥维 PC 版：菜单「系统」→「导入对象」→ 选择 SHP（或直接拖入 KML）。
3. 坐标系选择「WGS84」；导入后可在收藏夹查看各区块范围面与拐点。
4. 手机版建议先在 PC 端导入后同步收藏夹。

## 五、属性字段对照（dbf）
| 字段 | 含义 |
|---|---|
| BLOCK | 区块号 |
| RTYPE | 权利类型（采矿权 / 探矿权） |
| HOLDER | 权利人 |
| LICNO | 许可证号 |
| MINENAME | {'矿山名称' if is_mine else '勘查项目名称'} |
| MINERAL | 矿种 |
| METHOD | 开采方式（探矿权为「—」） |
| SCALE | 生产规模（探矿权为「—」） |
| AREA | 证载总面积（km²） |
| AREA_CALC | 本区块计算面积（km²） |
| DEPTH | 开采深度（探矿权为「—」） |
| VALID | 有效期 |
| ISSUER | 发证机关 |

## 六、复核提示
- 范围几何、面积均按许可证拐点坐标生成；如自然资源部门最新备案坐标有调整，以备案为准。
- 本数据仅为矿权平面范围，不代表矿体边界与可采储量。
- 多区块证请核对区块数与各区块拐点数是否与证书一致；区块之间不应交叉重叠。
"""
    with open(f"{outdir}/使用说明.md", "w", encoding="utf-8") as f:
        f.write(text)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(
        description="采矿权/探矿权范围拐点坐标 → 奥维 SHP / 工程 SHP / CSV / KML / 示意图")
    ap.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    ap.add_argument("--config", required=True, help="配置 JSON 路径（见 references/license-fields.md）")
    ap.add_argument("--outdir", help="输出目录（覆盖配置 output.dir）")
    ap.add_argument("--report", help="把复核报告另存为 JSON")
    ap.add_argument("--dry-run", action="store_true",
                    help="只转换+复核+报告，不写 SHP/KML/PNG/ZIP；门禁不过同样非 0 退出")
    ap.add_argument("--strict", action="store_true", default=True,
                    help="门禁或面积超差即退出（默认开启）")
    ap.add_argument("--no-strict", dest="strict", action="store_false",
                    help="关闭门禁，仅生成报告（dry-run 也不再拦）")
    args = ap.parse_args()
    with open(args.config, encoding="utf-8-sig") as f:
        cfg = json.loads(f.read())
    rep = main(cfg, args.outdir, dry_run=args.dry_run, strict=args.strict)
    print(json.dumps(rep, ensure_ascii=False, indent=2, allow_nan=False))
    if args.report:
        # dry-run 不建 outdir，报告路径的上级目录可能还不存在
        os.makedirs(os.path.dirname(os.path.abspath(args.report)), exist_ok=True)
        with open(args.report, "w", encoding="utf-8") as f:
            json.dump(rep, f, ensure_ascii=False, indent=2, allow_nan=False)
