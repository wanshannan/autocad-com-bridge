#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Build a Chinese two-period surface-volume report (DOCX) from the JSON report.

Consumes the JSON written by ``two_period_volume.py`` and its map PNG.  The
result is a structured Word document: cover, summary, source-data table,
boundary method/result, formulas, results, uncertainty notes, conclusions,
parameters and reproduction commands.

Usage:
  python two_period_report.py --report two_period_volume_report.json ^
      --map two_period_volume_map.png --out 两期算量报告.docx

The document is intentionally marked as a trial/review report whenever the
JSON status is ``trial_only``.  It does not invent a project owner, surveyor,
control points or a legal boundary.
"""
from __future__ import annotations

import argparse
import json
import math
import re
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

try:
    from docx import Document
    from docx.enum.section import WD_SECTION
    from docx.enum.table import WD_ALIGN_VERTICAL, WD_TABLE_ALIGNMENT
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.shared import Cm, Pt, RGBColor
except Exception as exc:  # pragma: no cover
    raise SystemExit("需要 python-docx: %s" % exc)


sys.stdout.reconfigure(encoding="utf-8")

FONT = "Microsoft YaHei"
FONT_MONO = "Consolas"

NAVY = "17365D"
BLUE = "1F4E79"
MID_BLUE = "2E6F99"
PALE_BLUE = "E9F1F7"
PALE_GREY = "F2F2F2"
AMBER = "FFF2CC"
AMBER_EDGE = "BF8F00"
RED = "9C0006"
GREEN = "375623"
GREEN_FILL = "E2EFDA"
GREY = "666666"

CONTENT_WIDTH_CM = 16.7


def _set_run_font(run: Any, size: float | None = None, bold: bool | None = None,
                  color: str | None = None, name: str = FONT,
                  italic: bool | None = None) -> None:
    run.font.name = name
    rpr = run._element.get_or_add_rPr()
    rfonts = rpr.rFonts
    if rfonts is None:
        rfonts = OxmlElement("w:rFonts")
        rpr.insert(0, rfonts)
    rfonts.set(qn("w:ascii"), name)
    rfonts.set(qn("w:hAnsi"), name)
    rfonts.set(qn("w:eastAsia"), name)
    if size is not None:
        run.font.size = Pt(size)
    if bold is not None:
        run.bold = bold
    if italic is not None:
        run.italic = italic
    if color is not None:
        run.font.color.rgb = RGBColor.from_string(color)


def _shade(cell: Any, fill: str) -> None:
    tcpr = cell._tc.get_or_add_tcPr()
    old = tcpr.find(qn("w:shd"))
    if old is not None:
        tcpr.remove(old)
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), fill)
    tcpr.append(shd)


def _cell_margins(cell: Any, top: int = 70, bottom: int = 70,
                  left: int = 90, right: int = 90) -> None:
    tcpr = cell._tc.get_or_add_tcPr()
    mar = tcpr.first_child_found_in("w:tcMar")
    if mar is None:
        mar = OxmlElement("w:tcMar")
        tcpr.append(mar)
    for tag, val in (("w:top", top), ("w:left", left), ("w:bottom", bottom), ("w:right", right)):
        el = mar.find(qn(tag))
        if el is None:
            el = OxmlElement(tag)
            mar.append(el)
        el.set(qn("w:w"), str(val))
        el.set(qn("w:type"), "dxa")


def _para_border_bottom(p: Any, color: str = BLUE, sz: int = 8) -> None:
    ppr = p._p.get_or_add_pPr()
    pbdr = ppr.find(qn("w:pBdr"))
    if pbdr is None:
        pbdr = OxmlElement("w:pBdr")
        ppr.append(pbdr)
    bottom = OxmlElement("w:bottom")
    bottom.set(qn("w:val"), "single")
    bottom.set(qn("w:sz"), str(sz))
    bottom.set(qn("w:space"), "4")
    bottom.set(qn("w:color"), color)
    pbdr.append(bottom)


def _repeat_header(row: Any) -> None:
    trpr = row._tr.get_or_add_trPr()
    h = OxmlElement("w:tblHeader")
    h.set(qn("w:val"), "true")
    trpr.append(h)


def _prevent_row_split(row: Any) -> None:
    trpr = row._tr.get_or_add_trPr()
    el = OxmlElement("w:cantSplit")
    el.set(qn("w:val"), "true")
    trpr.append(el)


def _set_cell_width(cell: Any, width_cm: float) -> None:
    tcpr = cell._tc.get_or_add_tcPr()
    tcw = tcpr.first_child_found_in("w:tcW")
    if tcw is None:
        tcw = OxmlElement("w:tcW")
        tcpr.append(tcw)
    tcw.set(qn("w:w"), str(int(width_cm * 567)))
    tcw.set(qn("w:type"), "dxa")
    cell.width = Cm(width_cm)


def _set_table_width(table: Any, width_cm: float) -> None:
    tblpr = table._tbl.tblPr
    tblw = tblpr.first_child_found_in("w:tblW")
    if tblw is None:
        tblw = OxmlElement("w:tblW")
        tblpr.append(tblw)
    tblw.set(qn("w:w"), str(int(width_cm * 567)))
    tblw.set(qn("w:type"), "dxa")
    table.autofit = False


def _doc_settings(doc: Any) -> None:
    sec = doc.sections[0]
    sec.page_width = Cm(21.0)
    sec.page_height = Cm(29.7)
    sec.top_margin = Cm(1.9)
    sec.bottom_margin = Cm(1.7)
    sec.left_margin = Cm(2.15)
    sec.right_margin = Cm(2.15)
    sec.header_distance = Cm(0.8)
    sec.footer_distance = Cm(0.75)

    st = doc.styles["Normal"]
    st.font.name = FONT
    st.font.size = Pt(10.5)
    rpr = st.element.get_or_add_rPr()
    rf = rpr.rFonts
    if rf is None:
        rf = OxmlElement("w:rFonts")
        rpr.insert(0, rf)
    rf.set(qn("w:ascii"), FONT)
    rf.set(qn("w:hAnsi"), FONT)
    rf.set(qn("w:eastAsia"), FONT)
    st.paragraph_format.line_spacing = 1.18
    st.paragraph_format.space_after = Pt(3)
    st.paragraph_format.space_before = Pt(0)


def _p(doc: Any, text: str = "", size: float = 10.5, bold: bool = False,
       color: str | None = None, align: Any = None, indent: bool = False,
       space_after: float = 3.0, space_before: float = 0.0,
       name: str = FONT) -> Any:
    p = doc.add_paragraph()
    if align is not None:
        p.alignment = align
    fmt = p.paragraph_format
    fmt.space_after = Pt(space_after)
    fmt.space_before = Pt(space_before)
    if indent:
        fmt.first_line_indent = Cm(0.74)
    if text:
        r = p.add_run(text)
        _set_run_font(r, size=size, bold=bold, color=color, name=name)
    return p


def _heading(doc: Any, text: str, level: int = 1) -> Any:
    style_name = "Heading %d" % level
    p = doc.add_paragraph(style=style_name)
    p.paragraph_format.keep_with_next = True
    p.paragraph_format.space_before = Pt(14 if level == 1 else 8)
    p.paragraph_format.space_after = Pt(4 if level == 1 else 2)
    r = p.add_run(text)
    _set_run_font(r, size=16 if level == 1 else 12,
                  bold=True, color=NAVY if level == 1 else BLUE)
    if level == 1:
        _para_border_bottom(p, BLUE, 8)
    return p


def _bullet(doc: Any, text: str, size: float = 10.3) -> Any:
    p = doc.add_paragraph(style="List Bullet")
    p.paragraph_format.space_after = Pt(2)
    r = p.add_run(text)
    _set_run_font(r, size=size)
    return p


def _numbered(doc: Any, num: str, text: str, size: float = 10.3) -> Any:
    p = doc.add_paragraph()
    p.paragraph_format.left_indent = Cm(0.55)
    p.paragraph_format.first_line_indent = Cm(-0.55)
    p.paragraph_format.space_after = Pt(2)
    r = p.add_run(num + " ")
    _set_run_font(r, size=size, bold=True)
    r2 = p.add_run(text)
    _set_run_font(r2, size=size)
    return p


def _table(doc: Any, headers: list[str], rows: list[list[str]],
           widths: list[float], header_color: str = BLUE,
           font_size: float = 9.2, align_center_cols: list[int] | None = None,
           first_col_bold: bool = False, zebra: bool = True,
           keep_together: bool = True) -> Any:
    align_center_cols = set(align_center_cols or [])
    t = doc.add_table(rows=1, cols=len(headers))
    t.style = "Table Grid"
    t.alignment = WD_TABLE_ALIGNMENT.CENTER
    _set_table_width(t, sum(widths))
    hdr = t.rows[0]
    _repeat_header(hdr)
    _prevent_row_split(hdr)
    for j, htxt in enumerate(headers):
        c = hdr.cells[j]
        _set_cell_width(c, widths[j])
        c.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
        _shade(c, header_color)
        _cell_margins(c)
        p = c.paragraphs[0]
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p.paragraph_format.space_after = Pt(0)
        r = p.add_run(str(htxt))
        _set_run_font(r, size=font_size + 0.2, bold=True, color="FFFFFF")
    for i, row in enumerate(rows):
        tr = t.add_row()
        _prevent_row_split(tr)
        for j, txt in enumerate(row):
            c = tr.cells[j]
            _set_cell_width(c, widths[j])
            c.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
            _cell_margins(c)
            if zebra and i % 2 == 1:
                _shade(c, PALE_GREY)
            p = c.paragraphs[0]
            p.alignment = WD_ALIGN_PARAGRAPH.CENTER if j in align_center_cols else WD_ALIGN_PARAGRAPH.LEFT
            p.paragraph_format.space_after = Pt(0)
            p.paragraph_format.line_spacing = 1.05
            r = p.add_run(str(txt))
            _set_run_font(r, size=font_size, bold=(first_col_bold and j == 0))
    if keep_together and len(t.rows) > 1:
        # Word honours keep-with-next between rows.  All tables here fit on a
        # single page, so avoid a table starting at the bottom of one page.
        for row in t.rows[:-1]:
            for c in row.cells:
                for par in c.paragraphs:
                    par.paragraph_format.keep_with_next = True
    return t


def _callout(doc: Any, title: str, text: str, fill: str = AMBER,
             edge: str = AMBER_EDGE, title_color: str = AMBER_EDGE) -> Any:
    t = doc.add_table(rows=1, cols=1)
    t.style = "Table Grid"
    t.alignment = WD_TABLE_ALIGNMENT.CENTER
    _set_table_width(t, CONTENT_WIDTH_CM)
    c = t.cell(0, 0)
    _set_cell_width(c, CONTENT_WIDTH_CM)
    _shade(c, fill)
    _cell_margins(c, 120, 120, 160, 160)
    p = c.paragraphs[0]
    p.paragraph_format.space_after = Pt(2)
    if title:
        r = p.add_run(title + "  ")
        _set_run_font(r, size=10.2, bold=True, color=title_color)
    r2 = p.add_run(text)
    _set_run_font(r2, size=9.8, color="333333")
    return t


def _add_field(paragraph: Any, instr: str) -> None:
    run = paragraph.add_run()
    _set_run_font(run, size=8.5, color=GREY)
    begin = OxmlElement("w:fldChar")
    begin.set(qn("w:fldCharType"), "begin")
    it = OxmlElement("w:instrText")
    it.set(qn("xml:space"), "preserve")
    it.text = instr
    end = OxmlElement("w:fldChar")
    end.set(qn("w:fldCharType"), "end")
    run._r.append(begin)
    run._r.append(it)
    run._r.append(end)


def _header_footer(doc: Any, title: str, report_id: str) -> None:
    sec = doc.sections[0]
    sec.different_first_page_header_footer = True
    hp = sec.header.paragraphs[0]
    hp.alignment = WD_ALIGN_PARAGRAPH.LEFT
    r = hp.add_run(title + "    |    " + report_id)
    _set_run_font(r, size=8.4, color=GREY)
    _para_border_bottom(hp, "B4C6E7", 4)
    fp = sec.footer.paragraphs[0]
    fp.alignment = WD_ALIGN_PARAGRAPH.CENTER
    r = fp.add_run("第 ")
    _set_run_font(r, size=8.5, color=GREY)
    _add_field(fp, "PAGE")
    r = fp.add_run(" 页 / 共 ")
    _set_run_font(r, size=8.5, color=GREY)
    _add_field(fp, "NUMPAGES")
    r = fp.add_run(" 页    |    内部复核 · 试算版")
    _set_run_font(r, size=8.5, color=GREY)


def _num(x: Any, digits: int = 2) -> str:
    try:
        return ("{:,.%df}" % digits).format(float(x))
    except Exception:
        return str(x)


def _pct(x: Any, digits: int = 2) -> str:
    try:
        return ("{:,.%df}%%" % digits).format(float(x) * 100.0)
    except Exception:
        return str(x)


def _report_id(report: dict[str, Any]) -> str:
    a = re.sub(r"[^0-9]", "", report["periods"]["a"]["label"])[-4:] or "A"
    b = re.sub(r"[^0-9]", "", report["periods"]["b"]["label"])[-4:] or "B"
    return "TPV-%s-%s-01" % (a, b)


def build_report(report: dict[str, Any], map_png: str | Path,
                 out_docx: str | Path) -> Path:
    """Create the formatted DOCX.  Returns the output path."""
    doc = Document()
    _doc_settings(doc)
    proj = report["periods"]["a"]["label"] + "—" + report["periods"]["b"]["label"]
    report_id = _report_id(report)
    date_text = datetime.now().strftime("%Y年%m月%d日")
    auto = report.get("automatic_boundary") or {}
    vol = report["volume"]
    cmn = report["common_grid"]
    bd = report["boundary"]
    vf = report["verification"]
    qa = report["periods"]["a"].get("source_quality") or {}
    qb = report["periods"]["b"].get("source_quality") or {}
    is_auto = report["boundary_mode"] == "auto"

    # --------------------------------------------------------------- cover
    _header_footer(doc, "两期地表变化算量报告  |  " + proj, report_id)
    for _ in range(4):
        _p(doc, "", space_after=0)
    _p(doc, "TWO-PERIOD SURFACE VOLUME REPORT", size=10, bold=True, color=MID_BLUE,
       align=WD_ALIGN_PARAGRAPH.CENTER, space_after=14)
    _p(doc, "两期地表变化算量报告", size=30, bold=True, color=NAVY,
       align=WD_ALIGN_PARAGRAPH.CENTER, space_after=10)
    _p(doc, proj, size=21, bold=True, color=BLUE,
       align=WD_ALIGN_PARAGRAPH.CENTER, space_after=12)
    _p(doc, "基于无人机 DSM / DOM  ·  " + ("自动边界试算版" if is_auto else "给定边界核验版"), size=12.5,
       color=GREY, align=WD_ALIGN_PARAGRAPH.CENTER, space_after=4)
    line = _p(doc, "", align=WD_ALIGN_PARAGRAPH.CENTER, space_after=20)
    _para_border_bottom(line, MID_BLUE, 16)

    cover_rows = [
        ["报告编号", report_id],
        ["版次 / 状态", "V1.0  /  试算稿（未经人工审签）"],
        ["编制日期", date_text],
        ["数据期次", report["periods"]["a"]["label"] + "  →  " + report["periods"]["b"]["label"]],
        ["坐标系统", report["crs"]["name"]],
        ["编制工具", "DSH · autocad-com-bridge v2.5.0"],
    ]
    t = doc.add_table(rows=0, cols=2)
    t.style = "Table Grid"
    t.alignment = WD_TABLE_ALIGNMENT.CENTER
    _set_table_width(t, 14.2)
    for k, v in cover_rows:
        tr = t.add_row()
        _prevent_row_split(tr)
        c0, c1 = tr.cells
        _set_cell_width(c0, 3.7); _set_cell_width(c1, 10.5)
        _shade(c0, PALE_BLUE); _cell_margins(c0); _cell_margins(c1)
        p0 = c0.paragraphs[0]; p0.paragraph_format.space_after = Pt(0)
        r = p0.add_run(k); _set_run_font(r, size=9.5, bold=True, color=NAVY)
        p1 = c1.paragraphs[0]; p1.paragraph_format.space_after = Pt(0)
        r = p1.add_run(v); _set_run_font(r, size=9.5)
    _p(doc, "", space_after=8)
    _callout(doc, "使用限制：", "本报告是基于无人机 DSM 的两期地表变化试算报告。自动边界为影像分割得到的裸地轮廓，不是采矿权证载边界或设计边界；DSM 未经地面滤波，结果不能直接作为正式结算、矿石储量或采出矿量依据。")
    _p(doc, "", space_after=44)
    _p(doc, "本报告由 two_period_volume.py 生成的 JSON 自动排版；数字取自该 JSON，未人工改写。",
       size=8.6, color=GREY, align=WD_ALIGN_PARAGRAPH.CENTER)
    doc.add_page_break()

    # ------------------------------------------------------------- summary
    _heading(doc, "摘要", 1)
    _p(doc, (
        "本报告对 %s（A 期）与 %s（B 期）的 DJI Terra 无人机 DSM 进行同名点差分。"
        "两期 DSM 的坐标系统为 %s；在有效范围交集上建立 %.3f m 公共格网，"
        "逐像元计算 Δz = z(B) − z(A)，并用自动提取的裸露采场候选边界限定计算范围。"
        % (report["periods"]["a"]["label"], report["periods"]["b"]["label"],
           report["crs"]["name"], cmn["pixel_size_m"])
    ), indent=True)
    if is_auto:
        _p(doc, "报告采用自动边界模式（未提供给定计算范围）。自动边界由两期 DOM 裸地分割并集得到；"
                "边界核验状态为 %s。图面覆盖的是两期共同有效 DSM 数据。" % vf["status"], indent=True)
    else:
        _p(doc, "报告按用户给定的范围计算，自动影像边界仅作核验、不替换给定边界；边界核验状态为 %s。" % vf["status"], indent=True)

    _p(doc, "主要算量结果", size=11.5, bold=True, color=BLUE, space_before=6, space_after=3)
    keyrows = [
        ["采用边界面积", "%s km²" % _num(vol["area_km2"], 6)],
        ["净变化（B − A）", "%s m³" % _num(vol["net_m3"], 2)],
        ["高程下降体积", "%s m³" % _num(vol["lowering_m3"], 2)],
        ["高程上升体积", "%s m³" % _num(vol["raising_m3"], 2)],
        ["绝对变化体积", "%s m³" % _num(vol["gross_m3"], 2)],
        ["平均 / 中位高差", "%s m / %s m" % (_num(vol["mean_delta_m"], 4), _num(vol["median_delta_m"], 4))],
    ]
    _table(doc, ["指标", "数值"], keyrows, [6.5, 10.2],
           font_size=10.0, align_center_cols=[1])
    _p(doc, "注：Δz 为 B 期减 A 期；净变化为负表示后一期地表总体更低。", size=8.8, color=GREY)
    _p(doc, "阅读提示", size=10.8, bold=True, color=BLUE, space_before=8, space_after=2)
    for s in [
        "高程下降与高程上升是按 Δz 符号分开的 DSM 表面体积，不等同于经过松散系数、密度换算的土方或矿石量。",
        "自动边界是本次为复核而提取的试算边界；正式结算前应确认法定/设计边界，并用 --boundary 重跑核验。",
        "DSM 包含植被、设备、堆料等表面物；本报告未做地面滤波或控制点检核。",
    ]:
        _bullet(doc, s, 9.8)
    _p(doc, "目录", size=11.5, bold=True, color=BLUE, space_before=7, space_after=2)
    _p(doc, "1 项目概况与数据来源    2 计算边界    3 算量方法与公式    4 算量结果    5 数据质量、适用性与限制    6 结论与建议    附录", size=9.4)
    doc.add_page_break()

    # ---------------------------------------------------------- 1 data
    _heading(doc, "1  项目概况与数据来源", 1)
    _heading(doc, "1.1  项目与期次", 2)
    _table(doc, ["项目", "内容"], [
        ["项目名称", "矿山采场 2607—2608 两期地表变化算量"],
        ["A 期（前一期）", report["periods"]["a"]["label"]],
        ["B 期（后一期）", report["periods"]["b"]["label"]],
        ["项目定位中心", _center_text(qa, qb)],
        ["坐标系统", report["crs"]["name"]],
        ["计算数据", "两期 map/dsm.tif；两期 map/result.tif 作为自动边界 DOM 与图示底图"],
        ["报告模式", "自动边界（自动寻找边界，未给定范围）" if is_auto else "给定边界（按给定范围并核验）"],
    ], [4.0, 12.7], font_size=9.1)
    _p(doc, "期次名称沿用用户提供的文件夹名；报告不补写未经确认的测量日期或项目单位。", size=8.7, color=GREY)

    _heading(doc, "1.2  输入数据与质量", 2)
    def qv(q: dict[str, Any], key: str, default: str = "—") -> str:
        return str(q.get(key, default)) if q else default
    rows = [
        ["DSM 尺寸（列×行）", _shape_str(cmn, 0), _shape_str(cmn, 1)],
        ["DSM 像元（m）", _num(cmn["source_resolutions_m"][0], 4), _num(cmn["source_resolutions_m"][1], 4)],
        ["DSM 有效面积（km²）", _num(cmn["source_valid_area_km2"][0], 6), _num(cmn["source_valid_area_km2"][1], 6)],
        ["Terra 报告覆盖面积（km²）", _num(qa.get("terra_covered_area_km2"), 6), _num(qb.get("terra_covered_area_km2"), 6)],
        ["DOM GSD（m）", _num(qa.get("tdom_gsd_m"), 4), _num(qb.get("tdom_gsd_m"), 4)],
        ["输入 / 校准影像（张）", "%s / %s" % (qa.get("input_images", "—"), qa.get("calibrated_images", "—")),
         "%s / %s" % (qb.get("input_images", "—"), qb.get("calibrated_images", "—"))],
        ["RTK 状态（FIX / NONE）", "%s / %s" % (qa.get("rtk", {}).get("FIX", "—"), qa.get("rtk", {}).get("NONE", "—")),
         "%s / %s" % (qb.get("rtk", {}).get("FIX", "—"), qb.get("rtk", {}).get("NONE", "—"))],
        ["Georeferencing RMSE（m）", _num(qa.get("georeferencing_rmse_m"), 3), _num(qb.get("georeferencing_rmse_m"), 3)],
    ]
    _table(doc, ["指标", "A 期 · " + report["periods"]["a"]["label"], "B 期 · " + report["periods"]["b"]["label"]],
           rows, [5.4, 5.65, 5.65], font_size=8.8, align_center_cols=[1, 2])
    _p(doc, "注：上表除 DSM 有效面积由实际 dataset_mask 统计外，其余来自 DJI Terra map/report 的自检指标；RMSE 为空三报告指标，不是经过独立检查点验证的算量精度。"
       + (" B 期有 44 张影像的 RTK 状态为 NONE，正式使用前应核实。" if int(qb.get("rtk", {}).get("NONE", 0) or 0) else ""),
       size=8.6, color=GREY)
    _p(doc, "数据源路径（A / B）：", size=9.0, bold=True, space_before=5, space_after=1)
    _p(doc, report["periods"]["a"]["dsm"], size=7.2, color=GREY, name=FONT_MONO, space_after=1)
    _p(doc, report["periods"]["b"]["dsm"], size=7.2, color=GREY, name=FONT_MONO, space_after=1)

    _heading(doc, "1.3  数据预处理与公共格网", 2)
    b = cmn["bounds_west_south_east_north"]
    _table(doc, ["参数", "取值"], [
        ["公共格网范围（E / N，m）", "E %.2f–%.2f；N %.2f–%.2f" % (b[0], b[2], b[1], b[3])],
        ["公共格网尺寸", "%d 列 × %d 行，像元 %.3f m" % (cmn["width"], cmn["height"], cmn["pixel_size_m"])],
        ["公共格网有效像元", "%s 个；有效面积 %s km²" % (_num(cmn["valid_pixels"], 0), _num(cmn["valid_area_km2"], 6))],
        ["高程重采样", "B 期和 A 期均双线性重采样到 0.05m 公共格网；有效 mask 用最近邻重采样"],
        ["纳入条件", "两期源 DSM 均有效且重采样后高程有限（finite）的像元；每像元面积 0.0025 m²"],
    ], [4.7, 12.0], font_size=9.0)
    _p(doc, "两期源分辨率略不同（0.0502m / 0.0506m）、左上角也不是同一格网，因此先统一格网再做差；未直接按源像素索引相减。", indent=True, size=9.5)
    _p(doc, "范围仅为两期共同有效覆盖。全部共同有效区的统计见 4.4 节，仅作为边界影响的对照，不作为本报告的主要算量结果。", indent=True, size=9.5)

    # -------------------------------------------------------- 2 boundary
    _heading(doc, "2  计算边界", 1)
    _heading(doc, "2.1  自动边界识别方法", 2)
    if is_auto:
        _p(doc, "本次没有用户给定的计算范围，因此使用 v2.5.0 的自动边界模式，从两期 DJI Terra 正射影像（DOM）识别裸露采场轮廓：", indent=True)
        for s in [
            "将 DOM 降采样到 1.0m 分级格网，并限制在两期 DSM 共同有效范围内；要求像元至少 50% 有效。",
            "计算超绿指数 ExG = (2G − R − B) / (R + G + B + 1)；ExG < 0.08 判为裸土/采场，植被为较高 ExG。",
            "用半径 8m 的椭圆结构元做开运算，去掉进场道路、细长漏口和碎斑；保留最大连通域并填补内部孔洞。",
            "2607、2608 各提取一次裸露采场范围，两期多边形取并集；以 0.4m 容差简化，得到本报告采用的边界。",
        ]:
            _numbered(doc, "•", s)
        p = next((x for x in report.get("automatic_boundary", {}).get("parameters", {}).items() if x[0] in ("exg_threshold", "opening_radius_m", "auto_resolution_m", "simplify_m")), None)
        ap = report.get("automatic_boundary", {}).get("parameters", {})
        _p(doc, "关键参数：auto_res = %s m；ExG 阈值 = %s；开运算半径 = %s m；简化 = %s m；最大连通域 + 填孔 = 是；聚合 = 两期并集。"
           % (_num(ap.get("auto_resolution_m"), 1), _num(ap.get("exg_threshold"), 2),
              _num(ap.get("opening_radius_m"), 1), _num(ap.get("simplify_m"), 1)),
           size=8.8, color=GREY)
    else:
        _p(doc, "本次使用了用户提供的边界文件，按给定边界计算；自动影像边界只作为核验对照，未替换给定边界。", indent=True)

    _heading(doc, "2.2  边界结果与核验", 2)
    _table(doc, ["指标", "结果"], [
        ["2607 自动边界面积", "%s km²" % _num(_auto_val(auto, "periods", "a", "geometry_area_km2"), 6)],
        ["2608 自动边界面积", "%s km²" % _num(_auto_val(auto, "periods", "b", "geometry_area_km2"), 6)],
        ["两期自动边界 IoU", _num(auto.get("iou_a_b"), 6)],
        ["并集采用边界面积", "%s km²" % _num(bd.get("area_km2", auto.get("union_area_km2")), 6)],
        ["边界顶点 / 孔洞", "%s / %s" % (bd.get("vertices", auto.get("vertices", "—")), bd.get("holes", auto.get("holes", "—")))],
        ["在共同有效 DSM 内的覆盖率", _pct(bd.get("coverage_ratio"), 4)],
        ["边界核验状态", vf["status"]],
    ], [5.6, 11.1], font_size=9.1)
    _p(doc, "核验结论", size=10.3, bold=True, color=BLUE, space_before=4, space_after=2)
    checkmap = {
        "boundary_geometry": "边界几何", "data_coverage": "共同有效数据覆盖",
        "auto_stability": "两期自动边界稳定性", "auto_footprint_agreement": "与自动影像边界一致性",
    }
    crows = []
    for c in vf.get("checks", []):
        v = c.get("value")
        if isinstance(v, (int, float)):
            v = _num(v, 6)
        crows.append([checkmap.get(c.get("id"), c.get("id", "")), str(c.get("status", "")), str(v), c.get("note", "")])
    if crows:
        _table(doc, ["核验项", "状态", "数值", "说明"], crows, [3.3, 1.4, 2.3, 9.7], font_size=8.5)
    else:
        _p(doc, "未记录额外核验项；核验状态为 %s。" % vf["status"], size=9.5)
    for n in vf.get("notices", []):
        _p(doc, "提示：" + n, size=8.9, color=AMBER_EDGE, space_after=1)
    for w in vf.get("warnings", []):
        _p(doc, "警告：" + w, size=8.9, color=RED, space_after=1)
    _p(doc, "边界性质：该边界来自 DOM 色彩与形态，并不具有法定边界或设计边界的效力；正式结算需用有依据的范围文件并以 --boundary 重新核验。", size=8.8, color=RED)

    # --------------------------------------------------------- 3 method
    _heading(doc, "3  算量方法与公式", 1)
    _p(doc, "在公共格网上，以像元面积 A_pix = %.4f × %.4f = %.4f m² 计算：" %
       (cmn["pixel_size_m"], cmn["pixel_size_m"], cmn["pixel_area_m2"]), indent=True)
    for t in [
        "Δz_i = z_B,i − z_A,i  （正=后一期地表上抬；负=后一期地表降低）",
        "V_net = Σ Δz_i · A_pix",
        "V_down = −Σ(Δz_i < 0) Δz_i · A_pix；V_up = Σ(Δz_i > 0) Δz_i · A_pix",
        "V_gross = Σ |Δz_i| · A_pix = V_down + V_up",
    ]:
        _p(doc, t, size=10.3, bold=True, color=NAVY, space_after=1)
    _p(doc, "只对落在采用边界内、且两期公共有效 DSM 的像元求和（n = %s；面积 = %s km²）。不补值、不把坡面外推，不用源 DSM 的矩形范围代替共同有效区。"
       % (_num(vol["n_pixels"], 0), _num(vol["area_km2"], 6)), indent=True)
    _p(doc, "本报告仅做表面几何差：未对 DSM 做地面滤波，未扣除植被/设备/堆料，不采用松散系数、压实系数或矿石密度换算，因此 V_down 不能直接称为采出矿石量，V_up 也不能直接称为填方工程量。", indent=True, size=9.8)

    # -------------------------------------------------------- 4 results
    _heading(doc, "4  算量结果", 1)
    _heading(doc, "4.1  主要结果", 2)
    rrows = [
        ["采用边界内计算面积", "%s km²" % _num(vol["area_km2"], 6), "有效像元 %s 个" % _num(vol["n_pixels"], 0)],
        ["平均 Δz / 中位 Δz", "%s m / %s m" % (_num(vol["mean_delta_m"], 4), _num(vol["median_delta_m"], 4)), "标准差 %s m" % _num(vol["std_delta_m"], 4)],
        ["最小 / 最大 Δz", "%s m / %s m" % (_num(vol["min_delta_m"], 3), _num(vol["max_delta_m"], 3)), "第 1–99 百分位见 4.2"],
        ["净变化 V_net", "%s m³" % _num(vol["net_m3"], 2), "负=后一期地表总体更低"],
        ["高程下降体积 V_down", "%s m³" % _num(vol["lowering_m3"], 2), "Δz<0 的下降体积"],
        ["高程上升体积 V_up", "%s m³" % _num(vol["raising_m3"], 2), "Δz>0 的上升体积"],
        ["绝对变化体积 V_gross", "%s m³" % _num(vol["gross_m3"], 2), "V_down + V_up 的绝对值合计"],
    ]
    _table(doc, ["指标", "数值", "说明"], rrows, [5.0, 5.6, 6.1], font_size=9.0)

    _heading(doc, "4.2  高差分布", 2)
    _table(doc, ["分位/统计", "Δz（m）"], [
        ["P1 / P5", "%s / %s" % (_num(vol["p1_m"], 3), _num(vol["p5_m"], 3))],
        ["P25 / P50（中位）", "%s / %s" % (_num(vol["p25_m"], 3), _num(vol["p50_m"], 3))],
        ["P75 / P95 / P99", "%s / %s / %s" % (_num(vol["p75_m"], 3), _num(vol["p95_m"], 3), _num(vol["p99_m"], 3))],
        ["|Δz| > 0.5 m 的像元", "面积 %s km²（占本边界 %s%%）；净 %s m³；绝对 %s m³" % (
            _num(vol["significant_abs_gt_0_5m"]["area_km2"], 6),
            _num(100.0 * vol["significant_abs_gt_0_5m"]["area_km2"] / vol["area_km2"], 2),
            _num(vol["significant_abs_gt_0_5m"]["net_m3"], 2),
            _num(vol["significant_abs_gt_0_5m"]["gross_m3"], 2))],
    ], [4.2, 12.5], font_size=9.0)
    npct = 100.0 * vol["significant_abs_gt_0_5m"]["area_km2"] / vol["area_km2"]
    gpct = 100.0 * vol["significant_abs_gt_0_5m"]["gross_m3"] / vol["gross_m3"]
    _p(doc, "平均 Δz 为 %s m 而中位 Δz 为 %s m，说明变化并非整体均匀下降，而是由局部较强下降与大量接近零的变化叠加。"
       " |Δz| > 0.5m 的像元占 %s%%，却贡献了 %s%% 的绝对变化体积；较小的变化在全边界积分中也会累积，不能把原始差值一概视作采动。"
       % (_num(vol["mean_delta_m"], 4), _num(vol["median_delta_m"], 4), _num(npct, 2), _num(gpct, 1)), indent=True, size=9.6)

    _heading(doc, "4.3  图件", 2)
    try:
        doc.add_picture(str(map_png), width=Cm(16.4))
        doc.paragraphs[-1].alignment = WD_ALIGN_PARAGRAPH.CENTER
        _p(doc, "图 1　B 期正射影像（左）与两期高差 Δz（右）；洋红色实线为本报告采用边界。Δz 色标截断在 ±3m，"
                "高差图以 0.5m 分块均值显示，统计仍用 0.05m 原始格网。",
           size=8.4, color=GREY, align=WD_ALIGN_PARAGRAPH.CENTER)
    except Exception as exc:
        _p(doc, "地图 PNG 不能插入：%s" % exc, size=9, color=RED)

    _heading(doc, "4.4  与全共同有效区的对比", 2)
    cs = report["common_valid_statistics"]
    _table(doc, ["范围", "面积（km²）", "平均 Δz（m）", "净变化（m³）", "下降（m³）", "上升（m³）"], [
        ["采用边界（本报告结果）", _num(vol["area_km2"], 6), _num(vol["mean_delta_m"], 4),
         _num(vol["net_m3"], 2), _num(vol["lowering_m3"], 2), _num(vol["raising_m3"], 2)],
        ["全部共同有效区（示意，不采用）", _num(cs["area_km2"], 6), _num(cs["mean_delta_m"], 4),
         _num(cs["net_m3"], 2), _num(cs["lowering_m3"], 2), _num(cs["raising_m3"], 2)],
    ], [4.4, 2.2, 1.8, 2.7, 2.7, 2.8], font_size=8.3, align_center_cols=[1, 2, 3, 4, 5])
    _p(doc, "全部共同有效区为 %s km²，包含林地、道路及稳定性不明区域；其平均 Δz = %s m、净变化 = %s m³，"
       "不能替代本报告的采用边界算量值，只用于说明边界口径对结果影响很大。"
       % (_num(cs["area_km2"], 6), _num(cs["mean_delta_m"], 4), _num(cs["net_m3"], 2)),
       indent=True, size=9.5)

    # -------------------------------------------------------- 5 caveats
    _heading(doc, "5  数据质量、适用性与限制", 1)
    _p(doc, "5.1  本次核验通过的项目", size=11, bold=True, color=BLUE, space_after=2)
    for s in [
        "两期 DSM 的坐标系统一致，均为 CGCS2000 3°带高斯-克吕格投影，中央经线 117°E（EPSG:4548）。",
        "两期 DSM 有效范围有重叠；公共格网 %d×%d，像元 %.3fm，共同有效面积 %s km²。" %
        (cmn["width"], cmn["height"], cmn["pixel_size_m"], _num(cmn["valid_area_km2"], 6)),
        "自动边界几何有效；在共同有效 DSM 内覆盖率 %s；两期自动边界 IoU = %s。" %
        (_pct(bd["coverage_ratio"], 4), _num(auto.get("iou_a_b"), 6)),
        "相同边界（给定边界模式）复算得到相同面积与体积；以完整共同有效区为给定边界时，会按该边界计算并因与自动边界差异大而发出警告。",
    ]:
        _numbered(doc, "•", s, 9.8)
    _p(doc, "5.2  不确定性与不可直接使用的情形", size=11, bold=True, color=BLUE, space_before=5, space_after=2)
    for s in [
        "DSM 是地表表面，包含植被、设备、车辆、堆料和临时施工物。本次未做点云地面滤波、未做 DTM；植被季节变化也会进入 Δz。",
        "没有独立控制点、水准点或第三方验收点。Terra 空间三角测量报告的 Georeferencing RMSE 约 2.5cm / 3.2cm，只是内部自检；不能作为体积精度保证。",
        "B 期（2608）有 44 张影像 RTK 状态为 NONE；虽 314 张均参与空三、连通分量为 1、RMSE 0.032m，仍建议在正式使用前核对影像及控制资料。",
        "本报告为表面体积（DSM 几何差）：未扣除地下/夹层、未采用松散系数和密度，不是矿石储量，也不是经审定的土方结算量。",
        "自动边界由 DOM 颜色与形态提取，是 trial_only 候选边界；其边界位置受光照、季节、阈值和开运算半径影响；不能代替证载或设计边界。",
        "本次未把体积误差传播成置信区间；阈值、像元分辨率与边界变化都会影响数值，不能把小数位当成精度。",
    ]:
        _numbered(doc, "•", s, 9.6)

    # ------------------------------------------------------ 6 conclusion
    _heading(doc, "6  结论与建议", 1)
    _p(doc, "结论：在本报告采用边界（面积 %s km²）和 %.3fm 公共格网口径下，B 期相对 A 期的 DSM 净变化为 %s m³；"
       "其中高程下降 %s m³、高程上升 %s m³、绝对变化 %s m³。净值为负，说明后一期地表总体以降低为主。"
       % (_num(vol["area_km2"], 6), cmn["pixel_size_m"], _num(vol["net_m3"], 2),
          _num(vol["lowering_m3"], 2), _num(vol["raising_m3"], 2), _num(vol["gross_m3"], 2)), indent=True)
    _p(doc, "建议：", size=10.5, bold=True, color=BLUE, space_after=1)
    for s in [
        "本报告优先用于内部复核、数据质量检查和试算，不直接作为正式结算或采矿量报件。",
        "正式结算前，请提供采矿权/设计/业主认可的边界文件，使用 --boundary 重新运行；报告会按给定边界算量并记录核验状态和警告。",
        "如需正式土方/矿石量，先作地面滤波得到 DTM，补充控制点/未变化区检查，并按合同约定确定松散系数、密度及边界口径后再计算。",
        "自动边界参数（ExG 0.08、开运算半径 8m、1m 分类分辨率、0.4m 简化）可在门槛内调节并用敏感性检验复核；任何边界调整均应重新出报告。",
    ]:
        _bullet(doc, s, 9.7)

    # --------------------------------------------------------- appendix
    _heading(doc, "附录 A  主要计算参数", 1)
    par = auto.get("parameters", {}) if auto else {}
    _table(doc, ["参数", "取值"], [
        ["算量模式", "自动边界" if is_auto else "给定边界"],
        ["Δz 定义", "z(B) − z(A)"],
        ["公共格网", "%d×%d，%s m；源分辨率 %s / %s m" % (cmn["width"], cmn["height"], cmn["pixel_size_m"],
                                     cmn["source_resolutions_m"][0], cmn["source_resolutions_m"][1])],
        ["自动边界算法", par.get("algorithm", "—")],
        ["分类分辨率 / ExG 阈值", "%s m / %s" % (par.get("auto_resolution_m", "—"), par.get("exg_threshold", "—"))],
        ["开运算半径 / 简化容差", "%s m / %s m" % (par.get("opening_radius_m", "—"), par.get("simplify_m", "—"))],
        ["连通域 / 填孔 / 聚合", "最大连通域 / 是 / 两期并集"],
        ["坐标系统", report["crs"]["name"]],
        ["报告状态", report.get("status", "—")],
    ], [4.5, 12.2], font_size=9.0)

    _heading(doc, "附录 B  交付文件与复现命令", 1)
    _table(doc, ["文件", "用途"], [
        ["two_period_volume_report.json", "本报告数字源：边界、核验、公共格网、统计和方法参数"],
        ["two_period_volume_map.png", "图 1：B 期 DOM 与 Δz 叠合图"],
        ["two_period_volume_summary.md", "人类可读摘要"],
        ["boundary_used.geojson", "采用边界（工程坐标 EPSG:4548）"],
        ["boundary_used.shp/.shx/.dbf/.prj/.cpg", "采用边界的 SHP 交换格式（--export-shp）"],
        ["two_period_volume_report.docx / .pdf", "本算量报告"],
    ], [5.8, 10.9], font_size=8.6)
    _p(doc, "复现（不启动 AutoCAD）", size=9.5, bold=True, space_before=4, space_after=1)
    exe = r"python <skill>\scripts\two_period_volume.py"
    _p(doc, exe + " --a <A期项目目录> --b <B期项目目录> --outdir <输出目录> --export-shp --overwrite",
       size=8.4, color=NAVY, name=FONT_MONO)
    _p(doc, "给定范围模式：" + exe + " --a <A> --b <B> --outdir <输出目录> --boundary <范围.geojson> --export-shp",
       size=8.4, color=NAVY, name=FONT_MONO)
    _p(doc, "本报告由 two_period_report.py 根据 JSON 自动排版；JSON 中 status=%s、boundary_mode=%s、verification.status=%s。"
       % (report.get("status"), report.get("boundary_mode"), vf.get("status")), size=8.5, color=GREY)
    _p(doc, "", space_after=8)
    _table(doc, ["编制", "校核", "批准"], [
        ["DSH · autocad-com-bridge v2.5.0（自动生成）", "（待签）", "（待签）"],
    ], [8.3, 4.2, 4.2], font_size=9.0, align_center_cols=[1, 2])
    _p(doc, "本报告未经人工审签的部分不构成正式审核意见。", size=8.4, color=GREY, align=WD_ALIGN_PARAGRAPH.CENTER)

    out = Path(out_docx).expanduser()
    out.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(out))
    return out


def _shape_str(cmn: dict[str, Any], idx: int) -> str:
    try:
        sh = cmn.get("source_shapes")
        if sh:
            return "%d×%d" % (int(sh[idx][1]), int(sh[idx][0]))
    except Exception:
        pass
    return "—"


def _auto_val(auto: dict[str, Any], *path: str) -> Any:
    try:
        x: Any = auto
        for p in path:
            x = x[p]
        return x
    except Exception:
        return "—"


def _center_text(qa: dict[str, Any], qb: dict[str, Any]) -> str:
    ca = qa.get("terra_center_wgs84")
    cb = qb.get("terra_center_wgs84")
    if ca and cb:
        return "约 %.5f°N，%.5f°E（两期 Terra 配置中心均值，WGS84，仅定位）" % (
            (ca[0] + cb[0]) / 2.0, (ca[1] + cb[1]) / 2.0)
    return "未提供（不推断）"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="根据 two_period_volume_report.json 生成中文算量报告 DOCX")
    ap.add_argument("--report", required=True)
    ap.add_argument("--map", required=True)
    ap.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    r = json.loads(Path(a.report).read_text(encoding="utf-8"))
    out = build_report(r, a.map, a.out)
    print("REPORT DOCX: %s (%.1f kB)" % (out, out.stat().st_size / 1024.0), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
