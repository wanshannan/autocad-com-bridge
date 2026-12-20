# -*- coding: utf-8 -*-
"""Small validation helpers used after an AutoCAD COM drawing run.

Uses late-bound dynamic dispatch for properties such as TextString and
Coordinates, because ModelSpace.Item(i) can hand back a generic IAcadEntity
wrapper after win32com has generated type-library wrappers.

Typical checks:
    overflow = text_box_overflows(doc, (25, 10, 584, 410))
    pts = point_coordinates(doc)          # 582 (x, y, z) tuples
    stats = render_pdf_preview(pdf, png)
"""
from __future__ import annotations

import os

import win32com.client


def _dyn(obj):
    return win32com.client.dynamic.Dispatch(obj._oleobj_)


def text_strings(doc):
    """Return [(handle, ObjectName, text_string), ...] for Text / MText objects."""
    ms = doc.ModelSpace
    rows = []
    for i in range(ms.Count):
        o = ms.Item(i)
        name = o.ObjectName
        if name in ("AcDbText", "AcDbMText"):
            try:
                s = str(_dyn(o).TextString)
            except Exception:
                try:
                    s = str(o.TextString)
                except Exception:
                    continue
            rows.append((str(o.Handle), name, s))
    return rows


def text_box_overflows(doc, bounds=(25.0, 10.0, 584.0, 410.0), tol: float = 0.05):
    """Return [(handle, text, (x0,y0,x1,y1)), ...] for TEXT outside `bounds`.

    `bounds` is (xmin, ymin, xmax, ymax) in model space. This is the check
    that caught a title-block date overflowing its cell by 2.1 mm in the first
    planetary drawing pass (and why the final run sets smaller type there).
    """
    xmin, ymin, xmax, ymax = [float(v) for v in bounds]
    out = []
    ms = doc.ModelSpace
    for i in range(ms.Count):
        o = ms.Item(i)
        if o.ObjectName not in ("AcDbText", "AcDbMText"):
            continue
        try:
            mn, mx = o.GetBoundingBox()
            x0, y0, x1, y1 = float(mn[0]), float(mn[1]), float(mx[0]), float(mx[1])
        except Exception:
            continue
        if x0 < xmin - tol or y0 < ymin - tol or x1 > xmax + tol or y1 > ymax + tol:
            try:
                s = str(_dyn(o).TextString)
            except Exception:
                s = ""
            out.append((str(o.Handle), s, (x0, y0, x1, y1)))
    return out


def point_coordinates(doc):
    """Return [(x, y, z), ...] for every AcDbPoint in ModelSpace."""
    pts = []
    ms = doc.ModelSpace
    for i in range(ms.Count):
        o = ms.Item(i)
        if o.ObjectName == "AcDbPoint":
            try:
                co = _dyn(o).Coordinates
            except Exception:
                co = o.Coordinates
            pts.append((float(co[0]), float(co[1]), float(co[2])))
    return pts


def compare_point_sets(actual, expected, digits: int = 3):
    """Compare two iterables of 3-D points at a decimal rounding tolerance.

    Returns (ok, summary dict). Duplicate coordinates are represented once in
    each rounded set (the DAT test had 582 points but 581 unique triples).
    """
    ar = {(round(float(a), digits), round(float(b), digits), round(float(c), digits))
          for a, b, c in actual}
    er = {(round(float(a), digits), round(float(b), digits), round(float(c), digits))
          for a, b, c in expected}
    return ar == er, {"actual_points": len(actual), "expected_points": len(expected),
                      "actual_unique": len(ar), "expected_unique": len(er),
                      "missing_sample": list(er - ar)[:5],
                      "extra_sample": list(ar - er)[:5]}


def render_pdf_preview(pdf_path: str, png_path: str, dpi: int = 120):
    """Render page 1 of a plotted PDF to PNG and return page/preview metadata."""
    import fitz
    d = fitz.open(str(pdf_path))
    pg = d[0]
    pix = pg.get_pixmap(dpi=dpi, alpha=False)
    os.makedirs(os.path.dirname(os.path.abspath(png_path)), exist_ok=True)
    pix.save(str(png_path))
    meta = {"pages": d.page_count, "width_pt": pg.rect.width, "height_pt": pg.rect.height,
            "width_mm": round(pg.rect.width / 72 * 25.4, 2),
            "height_mm": round(pg.rect.height / 72 * 25.4, 2),
            "preview": str(png_path), "dpi": dpi}
    d.close()
    return meta
