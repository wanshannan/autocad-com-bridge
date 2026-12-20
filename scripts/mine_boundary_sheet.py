# -*- coding: utf-8 -*-
"""Lean mine-right boundary sheet: mine.json -> ONE DWG + ONE PDF.

This is the integrated autocad-com-bridge workflow for the mine-cadastre data.
The original `mine-cadastre-shp-export` v1.1.0 skill remains standalone and
untouched.  For strict validation and all coordinate/zone/area normalization we
call the vendored unmodified build_mine_shp.main() into a TEMP directory; its
27-file full package is discarded.  We keep its strict-pass gate.

Default deliverable (2 files):
    <outdir>/<prefix>_矿权范围图.dwg
    <outdir>/<prefix>_矿权范围图.pdf
Optional: --report FILE (lean validation JSON), --preview PNG, --dry-run.

Drawing: A2 landscape, auto conventional scale 1:500 … 1:100000, CGCS2000
Gauss-Kruger E′/N (metres), X=E(east), Y=N(north), one closed boundary per
block, corner circles + point numbers, area labels, block/corner tables,
property sidebar, legend, graphical scale bar, north arrow and title band.
"""
from __future__ import annotations

import argparse
import datetime as _dt
import importlib.util
import json
import math
import os
import sys
import tempfile
import time
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
sys.stderr.reconfigure(encoding="utf-8")

SCRIPTS = Path(__file__).resolve().parent
MINE_DIR = SCRIPTS / "mine_cadastre"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import pythoncom
from win32com.client import VARIANT
import acad
import validate_drawing

W, H = 594.0, 420.0
FRAME = (10.0, 10.0, 584.0, 410.0)
HEADER_Y = 379.0
RIGHT_X = 400.0
MAP = (18.0, 48.0, 396.0, 378.0)
MAP_CX = (MAP[0] + MAP[2]) / 2.0
MAP_CY = (MAP[1] + MAP[3]) / 2.0
MAP_MAX_W = 330.0
MAP_MAX_H = 300.0
SCALE_CHOICES = [500, 1000, 1500, 2000, 2500, 3000, 4000, 5000, 7500,
                 10000, 15000, 20000, 25000, 30000, 40000, 50000, 75000, 100000]

SCALE_M = 1.0
BASE_X = 0.0
BASE_Y = 0.0


def P3(x, y, z=0.0):
    return VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_R8, [float(x), float(y), float(z)])


def PA2(points):
    flat = []
    for x, y in points:
        flat.extend([float(x), float(y)])
    return VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_R8, flat)


def mx(px):
    return BASE_X + px * SCALE_M


def my(py):
    return BASE_Y + py * SCALE_M


def add_line_mm(ms, layer, x1, y1, x2, y2):
    e = ms.AddLine(P3(mx(x1), my(y1)), P3(mx(x2), my(y2)))
    e.Layer = layer
    return e


def add_rect_mm(ms, layer, x0, y0, x1, y1):
    e = ms.AddLightWeightPolyline(PA2([(mx(x0), my(y0)), (mx(x1), my(y0)),
                                       (mx(x1), my(y1)), (mx(x0), my(y1))]))
    e.Layer = layer
    e.Closed = True
    return e


def add_text_mm(ms, s, px, py, hmm, layer="MINE-TEXT", align="left",
                rotation=0.0, fit_to=None):
    """Single-line TEXT in paper mm; `fit_to` shrinks height to fit a width."""
    if fit_to and s:
        units = sum(0.55 if ord(c) < 128 else 1.0 for c in str(s))
        if units > 0:
            hmm = min(hmm, fit_to / units)
    t = ms.AddText(str(s), P3(mx(px), my(py)), float(hmm * SCALE_M))
    t.StyleName = "GB"
    t.Layer = layer
    if align == "center":
        t.Alignment = 10
        t.TextAlignmentPoint = P3(mx(px), my(py))
    elif align == "right":
        t.Alignment = 11
        t.TextAlignmentPoint = P3(mx(px), my(py))
    elif align == "midleft":
        t.Alignment = 9
        t.TextAlignmentPoint = P3(mx(px), my(py))
    if rotation:
        t.Rotation = float(rotation)
    return t


def _load_mine_module():
    path = MINE_DIR / "build_mine_shp.py"
    spec = importlib.util.spec_from_file_location("_acad_mine_cadastre_build", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _fnum(v):
    try:
        return float(v)
    except Exception:
        return None


def _find_poly_and_point_shp(td, report):
    prefix = report["prefix"]
    zone = report["crs"]["zone"]
    tag = f"CGCS2000_GK{zone}"
    f1 = Path(td) / f"{prefix}_矿区范围_{tag}.shp"
    f2 = Path(td) / f"{prefix}_拐点_{tag}.shp"
    if not f1.exists() or not f2.exists():
        raise RuntimeError("mine builder did not produce expected engineering SHP: " + str(f1))
    return f1, f2


def read_prepared(td, report):
    """Read engineering SHP (E′/N, metres) from the temp full package."""
    import shapefile

    poly_shp, point_shp = _find_poly_and_point_shp(td, report)
    name_by = {str(b.get("no")): str(b.get("name") or "") for b in report["blocks"]}
    blocks = []
    rr = shapefile.Reader(str(poly_shp), encoding="utf-8")
    try:
        for i in range(len(rr)):
            d = rr.record(i).as_dict()
            shape = rr.shape(i)
            if len(shape.parts) > 1:
                raise RuntimeError("unexpected multi-part boundary for block " + str(d.get("BLOCK")))
            pts = [(float(x), float(y)) for x, y in shape.points]
            # shapefile ring is closed (last == first)
            while len(pts) > 1 and math.dist(pts[0], pts[-1]) < 1e-9:
                pts.pop()
            no = str(d.get("BLOCK", "")).strip()
            blocks.append({"no": no, "name": name_by.get(no, ""),
                           "area_km2": float(d.get("AREA_CALC") or 0.0),
                           "area_reported_km2": _fnum(d.get("AREA")),
                           "points": []})
    finally:
        rr.close()
    byno = {b["no"]: b for b in blocks}

    rp = shapefile.Reader(str(point_shp), encoding="utf-8")
    try:
        for i in range(len(rp)):
            d = rp.record(i).as_dict()
            bno = str(d.get("BLOCK", "")).strip()
            no = str(d.get("PTNO", "")).strip()
            x, y = rp.shape(i).points[0]
            if bno not in byno:
                raise RuntimeError("point block not in polygon shapfile: " + bno)
            byno[bno]["points"].append((no, float(x), float(y)))
    finally:
        rp.close()
    for b in blocks:
        if len(b["points"]) < 3:
            raise RuntimeError("block %s has too few points" % b["no"])
    return blocks


def choose_scale(blocks):
    xs = [p[1] for b in blocks for p in b["points"]]
    ys = [p[2] for b in blocks for p in b["points"]]
    spanx, spany = max(xs) - min(xs), max(ys) - min(ys)
    for sc in SCALE_CHOICES:
        # `sc` is the nominal ground scale (1:sc); map mm = span_m / (sc/1000).
        if spanx * 1000.0 / sc <= MAP_MAX_W and spany * 1000.0 / sc <= MAP_MAX_H:
            return sc, (min(xs) + max(xs)) / 2.0, (min(ys) + max(ys)) / 2.0
    # fall back to a bigger round ratio
    sc = 1
    while spanx * 1000.0 / sc > MAP_MAX_W or spany * 1000.0 / sc > MAP_MAX_H:
        sc = int(sc * 1.25 + 1)
    return sc, (min(xs) + max(xs)) / 2.0, (min(ys) + max(ys)) / 2.0


def draw_sheet_base(ms):
    add_rect_mm(ms, "MINE-FRAME", *FRAME)
    add_line_mm(ms, "MINE-TABLE", 10, HEADER_Y, 584, HEADER_Y)
    add_line_mm(ms, "MINE-TABLE", RIGHT_X, 10, RIGHT_X, HEADER_Y)
    # map window (nice to have a rectangle; reference map border)
    add_rect_mm(ms, "MINE-TABLE", *MAP)
    # note block bottom left
    add_line_mm(ms, "MINE-TABLE", 10, 43, RIGHT_X, 43)


def draw_property_blocks(ms, cfg, report, blocks):
    meta = cfg.get("meta") or {}
    crs = report["crs"]
    y = 365.0
    add_text_mm(ms, "矿权信息", 403, y, 4.2, layer="MINE-TEXT")
    y -= 9.0
    rt = str(report.get("right_type") or meta.get("right_type") or "")
    rows = [
        ("权利人", str(meta.get("holder", "—"))),
        ("许可证号", str(meta.get("licno", "—"))),
        ("矿山名称", str(meta.get("minename", "—"))),
        ("权利类型", rt),
        ("矿种", str(meta.get("mineral", "—"))),
        ("证载面积", f"{report['area_reported_km2']:g} km2"),
        ("计算面积", f"{report['area_computed_km2']:.4f} km2（差 {report['area_rel_error']*100:.3f}%）"),
        ("有效期", str(meta.get("valid", "—"))),
        ("发证机关", str(meta.get("issuer", "—"))),
        ("矿区位置", str(meta.get("location", "—"))),
    ]
    if rt == "采矿权":
        rows += [("开采方式", str(meta.get("method") or "—")),
                 ("生产规模", str(meta.get("scale") or "—")),
                 ("开采深度", str(meta.get("depth") or "—"))]
    for label, val in rows:
        add_text_mm(ms, label, 403, y, 3.0, layer="MINE-TEXT", fit_to=25)
        add_text_mm(ms, val, 434, y, 3.0, layer="MINE-TEXT", fit_to=143)
        y -= 5.05
    y -= 1.5
    add_line_mm(ms, "MINE-TABLE", RIGHT_X, y, 584, y)
    y -= 7.0
    add_text_mm(ms, "区块面积", 403, y, 3.7, layer="MINE-TEXT")
    y -= 5.2
    for b in blocks:
        nm = (" " + b["name"]) if b["name"] else ""
        add_text_mm(ms, f"区块 {b['no']}{nm}", 403, y, 2.9, layer="MINE-TEXT", fit_to=110)
        add_text_mm(ms, f"{b['area_km2']:.4f} km2", 584, y, 2.9, layer="MINE-TEXT",
                    align="right")
        y -= 4.7
    add_text_mm(ms, f"合计 {report['area_computed_km2']:.4f} km2", 403, y, 2.9,
                layer="MINE-TEXT")
    y -= 7.0
    add_line_mm(ms, "MINE-TABLE", RIGHT_X, y, 584, y)
    y -= 7.0
    add_text_mm(ms, "拐点坐标（X=E 东，Y=N 北；m）", 403, y, 3.7, layer="MINE-TEXT")
    y -= 4.5
    return y


def draw_coordinate_table(ms, blocks, y_top):
    pts = [(b["no"], p[0], p[1], p[2]) for b in blocks for p in b["points"]]
    n = len(pts)
    # table row height chosen so the legend+scale below still fit (~92 mm).
    bottom_for_coords = 92.0
    head = 5.5
    avail = max(20.0, y_top - bottom_for_coords - head)
    row_h = min(5.0, avail / max(1, n))
    font_h = min(2.9, max(1.8, row_h * 0.66))
    add_text_mm(ms, "区块", 403, y_top - 1.5, font_h, layer="MINE-TEXT")
    add_text_mm(ms, "点号", 421, y_top - 1.5, font_h, layer="MINE-TEXT")
    add_text_mm(ms, "X=E（m）", 446, y_top - 1.5, font_h, layer="MINE-TEXT")
    add_text_mm(ms, "Y=N（m）", 514, y_top - 1.5, font_h, layer="MINE-TEXT")
    yy = y_top - head
    add_line_mm(ms, "MINE-TABLE", 402, yy, 584, yy)
    yy -= row_h * 0.78
    for bno, pno, e, nn in pts:
        add_text_mm(ms, bno, 403, yy, font_h, layer="MINE-TEXT")
        add_text_mm(ms, pno, 421, yy, font_h, layer="MINE-TEXT")
        add_text_mm(ms, f"{e:.3f}", 446, yy, font_h, layer="MINE-TEXT")
        add_text_mm(ms, f"{nn:.3f}", 514, yy, font_h, layer="MINE-TEXT")
        yy -= row_h
    return yy


def draw_legend_scale_north(ms, scale_y, S, nominal_scale):
    """Below the coordinate table: legend, graphical scale, north arrow."""
    y = scale_y - 1.0
    add_line_mm(ms, "MINE-TABLE", RIGHT_X, y, 584, y)
    y -= 8.0
    add_text_mm(ms, "图例", 403, y, 3.7, layer="MINE-TEXT")
    # boundary sample
    add_line_mm(ms, "MINE-BOUNDARY", 420, y - 1.0, 454, y - 1.0)
    add_text_mm(ms, "矿权范围界线（每区块独立闭合）", 459, y, 2.8,
                layer="MINE-TEXT", align="midleft")
    y -= 6.2
    c = ms.AddCircle(P3(mx(430), my(y - 1.0)), 1.2 * SCALE_M)
    c.Layer = "MINE-POINT"
    add_text_mm(ms, "拐点及点号", 459, y, 2.8, layer="MINE-TEXT", align="midleft")
    y -= 12.0
    add_text_mm(ms, f"比例尺  1:{nominal_scale:g}", 403, y, 4.0, layer="MINE-TEXT")
    bx0, bx1 = 403.0, 503.0        # 100 mm bar
    by0, by1 = y - 11.0, y - 7.8
    for k in range(4):
        xa = bx0 + k * 25.0
        xb = xa + 25.0
        add_rect_mm(ms, "MINE-TABLE", xa, by0, xb, by1)
        if k % 2 == 0:
            try:
                s = ms.AddSolid(P3(mx(xa), my(by0)), P3(mx(xb), my(by0)),
                                P3(mx(xa), my(by1)), P3(mx(xb), my(by1)))
                s.Layer = "MINE-FILL"
            except Exception as exc:
                print("scale fill err", exc, flush=True)
    for i in range(5):
        lab = f"{i * 25.0 * S:g}" + (" m" if i == 4 else "")
        add_text_mm(ms, lab, bx0 + i * 25.0, y - 17.0, 2.6,
                    layer="MINE-TEXT", align="center")
    add_text_mm(ms, f"图上 25 mm = {25*S:g} m", 403, y - 23.0, 2.6, layer="MINE-TEXT")
    # north arrow at right
    nx, ny = 555.0, y - 3.0
    arrow = [(nx, ny + 14.0), (nx - 9.0, ny - 2.0), (nx, ny + 2.6), (nx + 9.0, ny - 2.0)]
    e = ms.AddLightWeightPolyline(PA2([(mx(x), my(yy)) for x, yy in arrow]))
    e.Layer = "MINE-TABLE"; e.Closed = True
    add_line_mm(ms, "MINE-TABLE", nx, ny - 14.0, nx, ny + 2.0)
    add_text_mm(ms, "北", nx, ny + 16.0, 3.6, layer="MINE-TEXT", align="center")
    return y - 30.0


def draw_geometry(ms, blocks, S):
    from shapely.geometry import Polygon
    for b in blocks:
        ring = [(p[1], p[2]) for p in b["points"]]
        e = ms.AddLightWeightPolyline(PA2(ring))
        e.Layer = "MINE-BOUNDARY"
        e.Closed = True
        e.Lineweight = 50
        # boundary point symbols and numbers
        poly = Polygon(ring)
        cen = poly.centroid
        for no, x, y in b["points"]:
            c = ms.AddCircle(P3(x, y), 1.1 * S)
            c.Layer = "MINE-POINT"
            dx, dy = x - cen.x, y - cen.y
            d = math.hypot(dx, dy)
            if d < 1e-12:
                dx, dy, d = 1.0, 1.0, math.sqrt(2.0)
            ox = x + dx / d * 2.8 * S
            oy = y + dy / d * 2.4 * S
            add_text_mm(ms, no, (ox - BASE_X) / S, (oy - BASE_Y) / S, 2.8,
                        layer="MINE-POINT-TXT", align="center")
        # block label near a representative interior point
        rp = poly.representative_point()
        add_text_mm(ms, f"区块 {b['no']}  {b['area_km2']:.4f} km2",
                    (rp.x - BASE_X) / S, (rp.y - BASE_Y) / S, 3.2,
                    layer="MINE-AREA-TEXT", align="center")
    return


def build_document(cfg, report, blocks, outdir, prefix, S, doc, nominal_scale):
    global SCALE_M, BASE_X, BASE_Y
    SCALE_M = float(S)
    ec = (min(p[1] for b in blocks for p in b["points"]) + max(p[1] for b in blocks for p in b["points"])) / 2.0
    nc = (min(p[2] for b in blocks for p in b["points"]) + max(p[2] for b in blocks for p in b["points"])) / 2.0
    BASE_X = ec - MAP_CX * S
    BASE_Y = nc - MAP_CY * S

    for nm, val in [("INSUNITS", 6), ("MEASUREMENT", 1), ("OSMODE", 0), ("CMDECHO", 0),
                    ("FILEDIA", 0), ("UCSICON", 0), ("LUNITS", 2), ("LUPREC", 3),
                    ("ISAVEBAK", 0)]:
        try:
            acad.com_retry(lambda nm=nm, val=val: doc.SetVariable(nm, val), "setvar " + nm, tries=30)
        except Exception as exc:
            print("setvar", nm, exc, flush=True)
    for nm, color, lw in [("MINE-BOUNDARY", 1, 50), ("MINE-POINT", 2, 25),
                          ("MINE-TEXT", 7, 25), ("MINE-POINT-TXT", 2, 25),
                          ("MINE-AREA-TEXT", 3, 25), ("MINE-FRAME", 7, 70),
                          ("MINE-TABLE", 7, 25), ("MINE-FILL", 7, 25)]:
        acad.ensure_layer(doc, nm, color=color, lineweight=lw)
    acad.ensure_text_style(doc, "GB", "txt.shx", "gbcbig.shx")
    ms = doc.ModelSpace
    draw_sheet_base(ms)
    draw_geometry(ms, blocks, S)
    y_after_table = draw_property_blocks(ms, cfg, report, blocks)
    y_end = draw_coordinate_table(ms, blocks, y_after_table)
    draw_legend_scale_north(ms, y_end, S, nominal_scale)

    # Header title and subtitle
    title = f"{cfg.get('meta', {}).get('minename', '')} 矿权范围图"
    add_text_mm(ms, title, 20, 395, 7.0, layer="MINE-TEXT", fit_to=350)
    zt = report["crs"]["zone_type"]; zz = report["crs"]["zone"]
    cm = report["crs"]["central_meridian"]
    epsg = report["crs"].get("epsg")
    sub = (f"CGCS2000 高斯-克吕格投影  {zt}°带 第{zz}带  中央经线 {cm:g}°E"
           + (f"  EPSG:{epsg}" if epsg else "")
           + "  ·  X=E 东坐标（已剥带号）  Y=N 北坐标  ·  单位 m  ·  比例尺 1:%g" % nominal_scale)
    if report["crs"].get("zone_auto"):
        sub += "  ·  带号按平均经度自动判定"
    add_text_mm(ms, sub, 20, 384.5, 3.0, layer="MINE-TEXT", fit_to=560)

    # footer notes, 4 compact lines
    notes = [
        "注：1. 本图依据证书拐点坐标，由 mine-cadastre-shp-export v1.1.0 的严格校验（带号、中央经线、拓扑、面积）通过后自动生成；本图仅表示矿权平面范围，不代表矿体边界或可采储量。",
        f"2. 坐标系为 CGCS2000 高斯-克吕格投影，{zt}°带第{zz}带，中央经线 {cm:g}°E；E 为工程东坐标（不带带号前缀），N 为北坐标；完整含带号 E = E + {zz}000000。",
        "3. 各区块相互独立，面环为独立闭合多段线，拐点编号按证载顺序；区块面积与证载面积已通过 1% 门禁复核。",
        f"4. 本图为 DSH 自动化 CAD 出图（A2，按 1:{nominal_scale:g} 出图）；坐标系与高程基准以证书/主管部门为准，不作为正式测量成果。",
    ]
    for i, line in enumerate(notes):
        add_text_mm(ms, line, 20, 40.0 - i * 6.2, 2.6, layer="MINE-TEXT", fit_to=545)

    # date in lower right corner
    add_text_mm(ms, f"生成日期 { _dt.date.today().isoformat() }", 584, 15, 2.7,
                layer="MINE-TEXT", align="right")

    try:
        doc.SetVariable("MODEMACRO", "")
        app = acad.connect(autostart=False)
        app.ZoomExtents(); app.Update()
    except Exception as exc:
        print("zoom", exc, flush=True)

    dwg_path = Path(outdir) / f"{prefix}_矿权范围图.dwg"
    pdf_path = Path(outdir) / f"{prefix}_矿权范围图.pdf"
    if dwg_path.exists():
        raise FileExistsError("目标 DWG 已存在：" + str(dwg_path))
    acad.save_as(doc, str(dwg_path))
    # custom plot scale: this model is metres; denominator is metres per mm
    def _set_layout_scale():
        layout = doc.ActiveLayout
        layout.UseStandardScale = False
        layout.SetCustomScale(1, float(S))
        return layout.GetCustomScale()

    try:
        print("layout custom scale:", acad.com_retry(_set_layout_scale, "custom layout scale",
                                                    tries=45, delay=1.5), flush=True)
    except Exception as exc:
        print("set layout scale error:", exc, flush=True)
    acad.plot_pdf(doc, str(pdf_path), media="ISO_full_bleed_A2_(594.00_x_420.00_MM)",
                  overwrite=False)
    try:
        acad.com_retry(lambda: doc.Save(), "save after plot", tries=30)
    except Exception as exc:
        print("post plot save", exc, flush=True)
    print("dwg", dwg_path, dwg_path.stat().st_size, flush=True)
    print("pdf", pdf_path, pdf_path.stat().st_size, flush=True)
    return dwg_path, pdf_path


def print_summary(rep):
    print("strict_pass:", rep.get("strict_pass"), flush=True)
    print("right_type:", rep.get("right_type"), "kind:", rep.get("kind"),
          "blocks:", len(rep.get("blocks", [])), "corners:", rep.get("corners"), flush=True)
    print("crs:", rep.get("crs"), flush=True)
    print("area_reported_km2:", rep.get("area_reported_km2"),
          "area_computed_km2:", rep.get("area_computed_km2"),
          "rel_error:", rep.get("area_rel_error"), flush=True)
    for w in rep.get("warnings", []):
        print("WARN:", w, flush=True)


def main(argv=None):
    ap = argparse.ArgumentParser(description="mine.json -> lean A2 mine-boundary CAD sheet (DWG + PDF)")
    ap.add_argument("--config", required=True)
    ap.add_argument("--outdir", help="覆盖配置 output.dir")
    ap.add_argument("--report", help="可选：另存一份精简 JSON 校验报告")
    ap.add_argument("--preview", help="可选：另存一个 PNG 预览路径")
    ap.add_argument("--dry-run", action="store_true", help="只做原技能严格校验，不启动 CAD")
    ap.add_argument("--autostart", action="store_true", help="AutoCAD 未运行时允许启动")
    ap.add_argument("--no-overwrite", dest="overwrite", action="store_false",
                    default=True, help="目标文件存在时拒绝覆盖（默认会先备份再覆盖）")
    args = ap.parse_args(argv)

    cfg = json.loads(Path(args.config).read_text(encoding="utf-8-sig"))
    prefix = (cfg.get("output") or {}).get("prefix")
    if not prefix:
        raise SystemExit("配置缺少 output.prefix")
    outdir = args.outdir or (cfg.get("output") or {}).get("dir")
    if not outdir:
        raise SystemExit("output.dir 或 --outdir 必填")
    # resolve relative outdir against current working dir (same as original docs)
    outdir = Path(outdir).resolve()

    mb = _load_mine_module()
    print("mine-cadastre-shp-export", getattr(mb, "__version__", "?"), "vendored in", MINE_DIR)
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        # Full validation + full 27-file package → temp dir only; we keep its gate.
        report = mb.main(cfg, outdir=td, dry_run=args.dry_run, strict=True)
        if args.dry_run:
            print_summary(report)
            if args.report:
                Path(args.report).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
            return 0
        print_summary(report)
        blocks = read_prepared(td, report)
        nominal_scale, _, _ = choose_scale(blocks)
        S = nominal_scale / 1000.0
        print("chosen scale 1:%g, blocks %d (%.3g m per paper mm)" % (nominal_scale, len(blocks), S), flush=True)

        if args.preview:
            Path(args.preview).parent.mkdir(parents=True, exist_ok=True)
        # actual outdir can exist (may contain old artifacts); create now
        outdir.mkdir(parents=True, exist_ok=True)
        old_dwg = outdir / f"{prefix}_矿权范围图.dwg"
        old_pdf = outdir / f"{prefix}_矿权范围图.pdf"
        if (old_dwg.exists() or old_pdf.exists()) and not args.overwrite:
            raise SystemExit("目标文件已存在；去掉 --no-overwrite 可备份覆盖")
        if old_dwg.exists():
            bak = old_dwg.with_name(old_dwg.stem + ".bak-" + time.strftime("%Y%m%d-%H%M%S") + old_dwg.suffix)
            os.replace(old_dwg, bak)
        if old_pdf.exists():
            bak = old_pdf.with_name(old_pdf.stem + ".bak-" + time.strftime("%Y%m%d-%H%M%S") + old_pdf.suffix)
            os.replace(old_pdf, bak)

        app = acad.connect(autostart=args.autostart)
        doc = acad.new_document(app)
        print("new document", doc.Name, flush=True)
        dwg_path, pdf_path = build_document(cfg, report, blocks, outdir, prefix, S, doc,
                                             nominal_scale)

    if args.preview:
        try:
            validate_drawing.render_pdf_preview(str(pdf_path), str(args.preview), 120)
            print("preview", args.preview)
        except Exception as exc:
            print("preview error", exc)
    if args.report:
        mine = dict(report)
        mine["outputs"] = {"dwg": str(dwg_path), "pdf": str(pdf_path)}
        mine["source_config"] = str(Path(args.config).resolve())
        mine["lean_wrapper"] = {
            "generator": "autocad-com-bridge/scripts/mine_boundary_sheet.py",
            "output_count": 2,
            "sheet": "A2 594x420 mm",
            "scale": f"1:{nominal_scale:g}",
            "blocks": len(blocks),
            "labels": sum(len(b["points"]) for b in blocks),
            "cross_checked": "block ring/point coordinates read back from the strict-validated engineering SHP",
        }
        Path(args.report).write_text(json.dumps(mine, ensure_ascii=False, indent=2), encoding="utf-8")
        print("report", args.report)
    print("done: 2 lean files (DWG + PDF)", flush=True)


if __name__ == "__main__":
    main()
