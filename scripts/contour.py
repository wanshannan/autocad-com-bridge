# -*- coding: utf-8 -*-
"""Survey-TIN contour helpers — the validated CAD-direct path (2026-12-19).

Validated on a 582-row CASS `.dat` (581 unique XYZ, 142–342 m) at 2 m intervals:
  * shifted scipy Delaunay: 1146 triangles, exactly equal to CASS LINKSJX;
  * matplotlib tricontour: 162 valid paths, raw cleaned length 114,549.844 m;
  * Chaikin 3x: 66,200 vertices, 110,129.062 m (CASS Length 108,546.371 m);
  * 30 index-contour labels passed the clearance placement routine.

The TIN must be built after subtracting the XY mean.  With raw easting/northing
around 39.6 million metres, qhull loses precision and returns only 1124 triangles.

This module only covers geometry.  For the validated A2 sheet, 1:2000 custom
plot scale, labels, frame, legend, scale bar and north arrow see
`references/cass-contours.md` and the example script
`output/tools/build_cad_contours_sheet.py` in the working project.
"""
from __future__ import annotations

import math
from pathlib import Path

import numpy as np


def load_unique_xyz(path, skip_header=0):
    """Read a CASS `.dat` as xyz from fields 3,4,5 and return unique XYZ, n_rows.

    Only whitespace/comma separation is assumed; delimiter is comma by CASS
    convention in this workflow.  Empty lines are skipped.  Duplicate XYZ
    triples are de-duplicated in first-seen order (the 371/392 pair is kept
    separately in the source inventory).
    """
    lines = Path(path).read_text(encoding="utf-8-sig").splitlines()
    if skip_header:
        lines = lines[skip_header:]
    rows = []
    for line in lines:
        if not line.strip():
            continue
        f = line.split(",")
        rows.append((float(f[2]), float(f[3]), float(f[4])))
    uniq = list(dict.fromkeys(rows))
    return np.asarray(uniq, dtype=float), len(rows)


def delaunay(xyz):
    """Delaunay on the shifted XY, returning scipy.spatial.Delaunay.

    Always shift the coordinates before calling qhull (see module docstring).
    """
    from scipy.spatial import Delaunay

    a = np.asarray(xyz, dtype=float)
    return Delaunay(a[:, :2] - a[:, :2].mean(axis=0))


def _clean_segment(seg, mean):
    """Drop contour duplicate closures and the trailing repeated-vertex spur."""
    seg = np.asarray(seg, dtype=float)
    closed = bool(np.allclose(seg[0], seg[-1], atol=1e-7))
    if closed:
        seg = seg[:-1]
    # At a level equal to a data vertex, matplotlib may add ...A→B→A.
    # Dropping the final point of this trailing backtrack fixed the 340 m
    # contour (F→G→F) and made its length equal CASS (143.430 m).
    while len(seg) > 2 and any(math.dist(seg[-1], seg[j]) < 1e-7
                               for j in range(len(seg) - 1)):
        seg = seg[:-1]
        closed = False
    pts = [(float(x + mean[0]), float(y + mean[1])) for x, y in seg]
    return pts, closed


def tin_contours(xyz, levels, simplices=None):
    """Extract polylines at `levels` from a Delaunay TIN of `xyz`.

    Returns (records, raw_length_m, triangles).
    records = [{'level': float, 'paths': [{'closed': bool, 'points': [(x,y)…]}]}]
    All output points are back in the original survey coordinates (metres).
    """
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.tri as mtri
    from matplotlib.figure import Figure

    a = np.asarray(xyz, dtype=float)
    mean = a[:, :2].mean(axis=0)
    xy = a[:, :2] - mean
    if simplices is None:
        simplices = delaunay(a).simplices
    tri = mtri.Triangulation(xy[:, 0], xy[:, 1], simplices)
    fig = Figure()
    ax = fig.add_subplot(111)
    cs = ax.tricontour(tri, a[:, 2], levels=list(levels))

    out = []
    raw_len = 0.0
    for i, L in enumerate(cs.levels):
        paths = []
        for seg in cs.allsegs[i]:
            if len(seg) < 2:
                continue
            pts, closed = _clean_segment(seg, mean)
            if len(pts) < 2:
                continue
            paths.append({"closed": closed, "points": pts})
            raw_len += polyline_length(pts, closed)
        if paths:
            out.append({"level": float(L), "paths": paths})
    return out, raw_len, np.asarray(simplices)


def polyline_length(points, closed=False):
    pts = np.asarray(points, dtype=float)
    s = sum(math.dist(pts[i - 1], pts[i]) for i in range(1, len(pts)))
    if closed:
        s += math.dist(pts[0], pts[-1])
    return s


def chaikin(points, closed=False, iterations=3):
    """Chaikin corner cutting (converges to a quadratic uniform B-spline).

    Rounds corners without the overshoot of an interpolating spline.  Three
    rounds were validated at 1:2000 for contours of this dataset.
    """
    q = [(float(x), float(y)) for x, y in points]
    for _ in range(iterations):
        out = []
        if closed:
            for i in range(len(q)):
                a, b = q[i], q[(i + 1) % len(q)]
                out.append((0.75 * a[0] + 0.25 * b[0], 0.75 * a[1] + 0.25 * b[1]))
                out.append((0.25 * a[0] + 0.75 * b[0], 0.25 * a[1] + 0.75 * b[1]))
        else:
            out.append(q[0])
            for i in range(len(q) - 1):
                a, b = q[i], q[i + 1]
                out.append((0.75 * a[0] + 0.25 * b[0], 0.75 * a[1] + 0.25 * b[1]))
                out.append((0.25 * a[0] + 0.75 * b[0], 0.25 * a[1] + 0.75 * b[1]))
            out.append(q[-1])
        q = out
    return np.asarray(q, dtype=float)


def smooth_records(records, iterations=3):
    """Chaikin-smooth every path; return new records."""
    out = []
    for rec in records:
        out.append({"level": rec["level"],
                    "paths": [{"closed": p["closed"],
                               "points": chaikin(p["points"], p["closed"], iterations).tolist()}
                              for p in rec["paths"]]})
    return out


def _point_at_fraction(pts, closed, frac):
    p = np.asarray(pts, dtype=float)
    w = np.vstack([p, p[0]]) if closed else p
    d = np.hypot(np.diff(w[:, 0]), np.diff(w[:, 1]))
    cum = np.r_[0.0, np.cumsum(d)]
    tt = frac * cum[-1]
    i = max(0, min(int(np.searchsorted(cum, tt, side="right") - 1), len(d) - 1))
    aa = (tt - cum[i]) / d[i] if d[i] > 1e-12 else 0.0
    return w[i] + aa * (w[i + 1] - w[i]), (w[i + 1] - w[i]) / d[i]


def pick_index_labels(records, index_multiple=10.0, min_length=70.0,
                      text_height=5.2, offset_m=None):
    """Choose one contour label per long index path, at the clearest candidate.

    `offset_m` defaults to one text height (5.2 m in the validated 1:2000 sheet).
    The candidate search checks 7 arc fractions x both
    sides against all other contour lines via shapely.  Returns dicts with
    level,x,y,rotation_deg,clearance_m (30 labels, worst 1.12 m on the test set).
    """
    from shapely.geometry import LineString, Point

    if offset_m is None:
        offset_m = text_height
    geoms = []
    for rec in records:
        for j, p in enumerate(rec["paths"]):
            q = np.asarray(p["points"], dtype=float)
            if p["closed"]:
                q = np.vstack([q, q[0]])
            geoms.append((rec["level"], j, LineString(q)))

    labels = []
    for rec in records:
        L = rec["level"]
        if abs(L / index_multiple - round(L / index_multiple)) > 1e-9:
            continue
        for j, p in enumerate(rec["paths"]):
            pts = np.asarray(p["points"], dtype=float)
            if polyline_length(pts, p["closed"]) < min_length:
                continue
            best = None
            for frac in (0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8):
                q, t = _point_at_fraction(pts, p["closed"], frac)
                n = np.array([-t[1], t[0]])
                for side in (-1.0, 1.0):
                    center = q + n * side * offset_m
                    mind = min(g.distance(Point(*center)) for ll, jj, g in geoms
                               if not (ll == L and jj == j))
                    deg = math.degrees(math.atan2(t[1], t[0]))
                    if deg > 90.0:
                        deg -= 180.0
                    if deg < -90.0:
                        deg += 180.0
                    cand = (mind, float(center[0]), float(center[1]), deg)
                    if best is None or cand[0] > best[0]:
                        best = cand
            if best is not None:
                labels.append({"level": float(L), "x": best[1], "y": best[2],
                               "rotation_deg": best[3], "clearance_m": best[0]})
    return labels
