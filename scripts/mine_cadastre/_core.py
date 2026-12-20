"""build_mine_shp / validate_shp 共用：source_crs 归一化、拐点解析（含经纬度度分秒）、
区块拆分、环方向与自相交判定。

不依赖第三方库，便于单独做单元测试。
"""

import math
import re
import unicodedata

SUPPORTED_CRS = "CGCS2000"

# 归一化后统一映射到 CGCS2000 的等价写法
_CANON = "cgcs2000"
_ALIASES = {
    "cgcs2000",            # CGCS2000 / CGCS 2000 / CGCS-2000
    "cgs2000",             # CGS2000
    "2000",                # 2000
    "4490",                # 4490 / EPSG:4490
    "epsg4490",
    "2000国家大地坐标系",    # 2000 国家大地坐标系
    "国家2000坐标系",        # 国家2000坐标系
}

ACCEPTED_HINT = ("CGCS2000、CGCS 2000、CGCS-2000、CGS2000、2000、4490、EPSG:4490、"
                 "2000国家大地坐标系、国家2000坐标系")

# 输入形态
KIND_GK = "gk"          # 米制高斯-克吕格投影坐标
KIND_LONLAT = "lonlat"  # 经纬度（十进制度或度分秒）

_KIND_ALIASES = {
    "gk": KIND_GK, "gauss": KIND_GK, "projected": KIND_GK, "投影": KIND_GK,
    "lonlat": KIND_LONLAT, "geographic": KIND_LONLAT, "经纬度": KIND_LONLAT,
}


def normalize_source_crs(value) -> str:
    """去空白（含全角空格）/连字符/下划线/斜杠/冒号，转小写。"""
    return re.sub(r"[ \t\u3000\-_/：:]", "", str(value)).strip().casefold()


def resolve_source_crs(value) -> str | None:
    """归一化后匹配 CGCS2000 别名；不匹配返回 None。"""
    return _CANON if normalize_source_crs(value) in _ALIASES else None


def is_wgs84_semantic(value) -> bool:
    """是否为 WGS84 / 经纬度语义。"""
    text = str(value)
    n = normalize_source_crs(text)
    return "wgs84" in n or "4326" in n or "经纬度" in text


# --- 角度解析 -------------------------------------------------------------

_HEMI = {"E": 1.0, "N": 1.0, "W": -1.0, "S": -1.0}
_ANGLE_SEP = re.compile(r"[°º˚度dD分mM'′’`秒sS\"″”“]")


def parse_angle(value) -> float:
    """把角度解析为十进制度。

    支持：111.42435879、111°25′27.69″E、N31°39′58.60″、111 25 27.69、
    111°25.6917′、111度25分27.69秒。W/S 取负。
    """
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    text = unicodedata.normalize("NFKC", str(value)).strip()
    if not text:
        raise ValueError("角度值为空")
    sign = 1.0
    m = re.match(r"^([NSEWnsew])\s*(.+)$", text)
    if m:
        sign = _HEMI[m.group(1).upper()]
        text = m.group(2)
    else:
        m = re.search(r"([NSEWnsew])\s*$", text)
        if m:
            sign = _HEMI[m.group(1).upper()]
            text = text[:m.start()]
    body = _ANGLE_SEP.sub(" ", text)
    nums = re.findall(r"-?\d+(?:\.\d+)?", body)
    if not 1 <= len(nums) <= 3:
        raise ValueError(f"无法识别的角度格式：{value!r}")
    deg = float(nums[0])
    if len(nums) >= 2:
        deg += float(nums[1]) / 60.0
    if len(nums) >= 3:
        deg += float(nums[2]) / 3600.0
    if deg < 0:
        return deg
    return sign * deg


# --- 区块与拐点归一化 -----------------------------------------------------

def detect_corner_kind(corner: dict) -> str | None:
    """按拐点键名判断输入形态。"""
    keys = {str(k).strip().lower() for k in corner}
    if keys & {"lon", "lng", "经度"} and keys & {"lat", "纬度"}:
        return KIND_LONLAT
    if "n" in keys and "e" in keys:
        return KIND_GK
    return None


def _corner_no(corner: dict, index: int) -> str:
    no = corner.get("no", index)
    text = str(no).strip()
    return text if text else str(index)


def normalize_blocks(cfg: dict):
    """把配置归一化为 (kind, blocks)。

    blocks 元素：
        {"no": "1", "name": "", "area_km2": float | None,
         "corners": [{"no": "1", "e": ..., "n": ...}]}            # kind == gk
        或 [{"no": "1", "lon": ..., "lat": ...}]                   # kind == lonlat

    兼容旧配置：只给 cfg["corners"] 时视为单个区块（no="1"）。
    ValueError 携带中文原因，由调用方转成可读退出信息。
    """
    coord = cfg.get("coord") or {}
    raw_blocks = cfg.get("blocks")
    if raw_blocks is None:
        if "corners" not in cfg:
            raise ValueError("配置缺少 corners（单区块）或 blocks（多区块）")
        raw_blocks = [{"no": "1", "corners": cfg["corners"]}]
    if not isinstance(raw_blocks, list) or not raw_blocks:
        raise ValueError("blocks 必须是非空数组")

    hint_raw = str(coord.get("input_kind") or "").strip().lower()
    hint = _KIND_ALIASES.get(hint_raw) if hint_raw else None
    if hint_raw and hint is None:
        raise ValueError(f"coord.input_kind 仅支持 gk / lonlat，收到 {coord.get('input_kind')!r}")

    blocks, kind, seen_no = [], None, set()
    for bi, raw in enumerate(raw_blocks, 1):
        if not isinstance(raw, dict):
            raise ValueError(f"第 {bi} 个区块不是对象")
        block_no = str(raw.get("no", bi)).strip() or str(bi)
        if block_no in seen_no:
            raise ValueError(f"区块号重复：{block_no}")
        seen_no.add(block_no)
        corners = raw.get("corners")
        if not isinstance(corners, list) or len(corners) < 3:
            raise ValueError(f"区块 {block_no} 的拐点不足 3 个，无法构成面")

        area = raw.get("area_km2")
        if area is not None:
            try:
                area = float(area)
            except (TypeError, ValueError):
                raise ValueError(f"区块 {block_no} 的 area_km2 不是数值：{area!r}")

        parsed, seen_pt = [], set()
        for ci, corner in enumerate(corners, 1):
            if not isinstance(corner, dict):
                raise ValueError(f"区块 {block_no} 第 {ci} 个拐点不是对象")
            corner_kind = detect_corner_kind(corner)
            if corner_kind is None:
                raise ValueError(
                    f"区块 {block_no} 第 {ci} 个拐点缺少坐标键："
                    "米制投影用 N/E，经纬度用 lon/lat")
            if kind is None:
                kind = corner_kind
            elif corner_kind != kind:
                raise ValueError(
                    f"区块 {block_no} 第 {ci} 个拐点的坐标键与前面不一致"
                    f"（{corner_kind} ≠ {kind}）")
            no = _corner_no(corner, ci)
            if no in seen_pt:
                raise ValueError(f"区块 {block_no} 内拐点号重复：{no}")
            seen_pt.add(no)
            try:
                if kind == KIND_GK:
                    item = {"no": no, "e": float(corner["E"]), "n": float(corner["N"]),
                            "e_raw": str(corner["E"]), "n_raw": str(corner["N"])}
                else:
                    lon_raw = corner.get("lon", corner.get("lng", corner.get("经度")))
                    lat_raw = corner.get("lat", corner.get("纬度"))
                    lon = parse_angle(lon_raw)
                    lat = parse_angle(lat_raw)
                    item = {"no": no, "lon": lon, "lat": lat,
                            "lon_raw": str(lon_raw), "lat_raw": str(lat_raw)}
            except (KeyError, TypeError, ValueError) as exc:
                raise ValueError(f"区块 {block_no} 拐点 {no} 坐标无法解析：{exc}")
            parsed.append(item)

        blocks.append({"no": block_no, "name": str(raw.get("name") or ""),
                       "area_km2": area, "corners": parsed})

    if hint and kind and hint != kind:
        raise ValueError(f"coord.input_kind={coord.get('input_kind')!r} 与拐点键名不符"
                         f"（实际为 {kind}）")
    return (kind or KIND_GK), blocks


# --- 环方向与自相交 -------------------------------------------------------

def signed_area_xy(pts) -> float:
    """鞋带公式有符号面积；x=东、y=北 平面上，正值 = 逆时针。"""
    s = 0.0
    m = len(pts)
    for i in range(m):
        x1, y1 = pts[i]; x2, y2 = pts[(i + 1) % m]
        s += x1 * y2 - x2 * y1
    return s / 2.0


def _orient(a, b, c) -> float:
    return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])


def _proper_cross(a1, a2, b1, b2) -> bool:
    """两线段严格相交（端点接触、共线不计）。"""
    d1 = _orient(b1, b2, a1); d2 = _orient(b1, b2, a2)
    d3 = _orient(a1, a2, b1); d4 = _orient(a1, a2, b2)
    return d1 * d2 < 0 and d3 * d4 < 0


proper_cross = _proper_cross


def _collinear_overlap(a1, a2, b1, b2, tol: float = 1e-6) -> bool:
    """两线段共线且投影区间重叠长度 > tol（米）。"""
    def dist(a, b, p):
        dx, dy = b[0] - a[0], b[1] - a[1]
        length = math.hypot(dx, dy)
        if length == 0:
            return math.hypot(p[0] - a[0], p[1] - a[1])
        return abs((p[0] - a[0]) * dy - (p[1] - a[1]) * dx) / length

    if max(dist(a1, a2, b1), dist(a1, a2, b2), dist(b1, b2, a1), dist(b1, b2, a2)) > tol:
        return False
    dx, dy = a2[0] - a1[0], a2[1] - a1[1]
    length = math.hypot(dx, dy)
    if length == 0:
        return False
    ux, uy = dx / length, dy / length
    tb1 = (b1[0] - a1[0]) * ux + (b1[1] - a1[1]) * uy
    tb2 = (b2[0] - a1[0]) * ux + (b2[1] - a1[1]) * uy
    lo = max(0.0, min(tb1, tb2))
    hi = min(length, max(tb1, tb2))
    return (hi - lo) > tol


def self_intersections_xy(pts):
    """O(n²) 检出顶点序异常；返回 (边i, 边j, 类型)，类型为「相交」或「重叠」，边号 1 起。

    相邻边（含首尾边）只可能重叠（退化尖角），不做严格相交判定。
    """
    m = len(pts)
    hits = []
    for i in range(m):
        a1, a2 = pts[i], pts[(i + 1) % m]
        for j in range(i + 1, m):
            b1, b2 = pts[j], pts[(j + 1) % m]
            adjacent = (j - i) % m in (1, m - 1)
            if not adjacent and _proper_cross(a1, a2, b1, b2):
                hits.append((i + 1, j + 1, "相交"))
            elif _collinear_overlap(a1, a2, b1, b2):
                hits.append((i + 1, j + 1, "重叠"))
    return hits


def blocks_crossed(blocks_xy):
    """检查不同区块的边是否真正相交（共享边/端点不算），返回区块号对列表。

    区块之间只应边界相接，不应内部交叉；相交说明坐标混组或区块重叠。
    """
    crossed = []
    for i in range(len(blocks_xy)):
        a_no, a_pts = blocks_xy[i]
        for j in range(i + 1, len(blocks_xy)):
            b_no, b_pts = blocks_xy[j]
            hit = False
            for k in range(len(a_pts)):
                a1, a2 = a_pts[k], a_pts[(k + 1) % len(a_pts)]
                for m in range(len(b_pts)):
                    b1, b2 = b_pts[m], b_pts[(m + 1) % len(b_pts)]
                    if _proper_cross(a1, a2, b1, b2):
                        hit = True
                        break
                if hit:
                    break
            if hit:
                crossed.append((a_no, b_no))
    return crossed


def resolve_zone(coord: dict, kind: str, blocks):
    """解析工程包带号，返回 (zone_type, zone, central_meridian, zone_auto)。

    gk 输入必须给 zone 或 central_meridian；lonlat 未给时按平均经度自动取带。
    ValueError 携带中文原因。
    """
    ztype = str(coord.get("zone_type", "3"))
    if ztype not in ("3", "6"):
        raise ValueError(f"coord.zone_type 仅支持 3 / 6，收到 {coord.get('zone_type')!r}")
    cm_in = coord.get("central_meridian")
    zone_raw = coord.get("zone")
    if zone_raw is not None:
        try:
            zone = int(zone_raw)
        except (TypeError, ValueError):
            raise ValueError(f"coord.zone 必须是整数带号，收到 {zone_raw!r}")
        if cm_in is not None:
            return ztype, zone, float(cm_in), False
        return ztype, zone, float(zone * 3 if ztype == "3" else zone * 6 - 3), False
    if cm_in is not None:
        cm = float(cm_in)
        zone = int(round(cm / 3)) if ztype == "3" else int(round((cm + 3) / 6))
        return ztype, zone, cm, False
    if kind == KIND_GK:
        raise ValueError("米制投影输入缺少 coord.zone（用于剥带号与命名），"
                         "或改用 coord.central_meridian。")
    lons = [c["lon"] for b in blocks for c in b["corners"]]
    mean_lon = sum(lons) / len(lons)
    zone = int(round(mean_lon / 3)) if ztype == "3" else int(mean_lon / 6) + 1
    cm = float(zone * 3 if ztype == "3" else zone * 6 - 3)
    return ztype, zone, cm, True
