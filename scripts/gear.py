# -*- coding: utf-8 -*-
"""Standard involute spur-gear outlines (pure Python, no COM dependency).

Returns lists of (x, y) points in REAL millimetres around the gear centre.
The returned point list is a closed loop (the first point is not repeated),
ready for a closed AutoCAD LightWeightPolyline::

    from gear import external_gear_points, internal_gear_points
    pts = external_gear_points(18, 3.0, phase=math.radians(90.0))
    poly = ms.AddLightWeightPolyline(VARIANT(VT_ARRAY | VT_R8, flatten(pts)))
    poly.Closed = True

Tested geometry for a planetary set: m=3, z_sun=18, z_planet=24, z_ring=66,
alpha=20 deg, ha*=1, c*=0.25, x=0. With the sun and ring tooth centres at the
planet angle beta, the planet phase is beta+180 deg+180/z_planet; for 3 planets
at 90/210/330 deg their polygons have no measurable interference with sun or ring
(shapely area <= 0.0004 mm^2 after numeric rounding).

Limits: root fillets are radial/root-arc approximations, no profile shift,
no tip modification; intended for concept/assembly drawings, not for
manufacturing or inspection.
"""
from __future__ import annotations

import math


def involute(a: float) -> float:
    """Involute function inv(a) = tan(a) - a (radians)."""
    return math.tan(a) - a


def external_gear_points(z: int, m: float, phase: float = 0.0,
                         pressure_angle_deg: float = 20.0,
                         addendum_factor: float = 1.0,
                         clearance_factor: float = 0.25,
                         n_flank: int = 8):
    """CCW outline of a standard external involute spur gear (real mm).

    phase: angle (radians) of the first tooth centre.
    """
    alpha = math.radians(pressure_angle_deg)
    r = m * z / 2.0
    rb = r * math.cos(alpha)
    ra = r + addendum_factor * m
    rf = r - (addendum_factor + clearance_factor) * m
    hp = math.pi / (2.0 * z)
    invp = math.tan(alpha) - alpha
    step = 2.0 * math.pi / z

    def half(rad: float) -> float:
        aa = math.acos(max(-1.0, min(1.0, rb / rad)))
        return hp + invp - involute(aa)

    start = max(rb, rf)
    hs = half(start)
    radii = [start + (ra - start) * i / n_flank for i in range(n_flank + 1)]
    htip = half(ra)
    pts = []
    for k in range(z):
        c = phase + k * step
        if rf < rb:
            pts.append((rf * math.cos(c - hs), rf * math.sin(c - hs)))
        for rad in radii:
            a = c - half(rad)
            pts.append((rad * math.cos(a), rad * math.sin(a)))
        # tip arc (endpoints already supplied by the two flanks)
        for j in range(1, 3):
            a = c - htip + 2.0 * htip * j / 3.0
            pts.append((ra * math.cos(a), ra * math.sin(a)))
        for rad in reversed(radii):
            a = c + half(rad)
            pts.append((rad * math.cos(a), rad * math.sin(a)))
        if rf < rb:
            pts.append((rf * math.cos(c + hs), rf * math.sin(c + hs)))
        # root arc down to the beginning of the next tooth
        a0, a1 = c + hs, c + step - hs
        for j in range(1, 4):
            a = a0 + (a1 - a0) * j / 4.0
            pts.append((rf * math.cos(a), rf * math.sin(a)))
    return pts


def internal_gear_points(z: int, m: float, phase: float = 0.0,
                         pressure_angle_deg: float = 20.0,
                         addendum_factor: float = 1.0,
                         clearance_factor: float = 0.25,
                         n_flank: int = 8):
    """Closed inner boundary of a standard internal ring gear (real mm).

    The returned loop goes around the gear centre and has the teeth pointing
    inward. Use it as the inner of two boundaries (outer circle drawn separately).
    """
    alpha = math.radians(pressure_angle_deg)
    r = m * z / 2.0
    rb = r * math.cos(alpha)
    rt = r - addendum_factor * m              # tip circle (inner)
    rr = r + (addendum_factor + clearance_factor) * m  # root circle (outer)
    hp = math.pi / (2.0 * z)
    invp = math.tan(alpha) - alpha
    step = 2.0 * math.pi / z

    def half(rad: float) -> float:
        aa = math.acos(max(-1.0, min(1.0, rb / rad)))
        return hp - invp + involute(aa)

    hr = half(rr)
    ht = half(rt)
    radii = [rr - (rr - rt) * i / n_flank for i in range(n_flank + 1)]
    pts = []
    for k in range(z):
        c = phase + k * step
        for rad in radii:
            a = c - half(rad)
            pts.append((rad * math.cos(a), rad * math.sin(a)))
        for j in range(1, 3):
            a = c - ht + 2.0 * ht * j / 3.0
            pts.append((rt * math.cos(a), rt * math.sin(a)))
        for rad in reversed(radii[:-1]):
            a = c + half(rad)
            pts.append((rad * math.cos(a), rad * math.sin(a)))
        # outer root arc to the next tooth
        a0, a1 = c + hr, c + step - hr
        for j in range(1, 4):
            a = a0 + (a1 - a0) * j / 4.0
            pts.append((rr * math.cos(a), rr * math.sin(a)))
    return pts
