#!/usr/bin/env python3
"""Build Bretton Woods Sans Math Light / ExtraLight: lighter weights of Noto Sans Math (which exists in Regular only).

INPUTS (all SIL OFL 1.1, no Reserved Font Name), relative to this file:
    sources/noto-sans-math/NotoSansMath-Regular.ttf     the base: glyph set, cmap, GSUB/GPOS/GDEF, MATH table
    sources/noto-sans/NotoSans-{ExtraLight,Light,Regular}.otf
    sources/noto-sans/NotoSans-{ExtraLightItalic,LightItalic,Italic}.otf
                                                        designed lighter weights of the text family
OUTPUTS:
    fonts/BrettonWoodsSansMath-Light.otf                CFF-flavoured OpenType math fonts, wght 300 / 200
    fonts/BrettonWoodsSansMath-ExtraLight.otf
    OFL.txt                                             licence (Noto authors + modification notice)
    build_report.json                                   what happened to every glyph, measured stems, MATH changes

HOW TO RUN (Python >= 3.9; needs fonttools, skia-pathops and numpy, none of them installed system-wide here):
    python3 -m venv .venv
    .venv/bin/pip install fonttools skia-pathops numpy
    .venv/bin/python build_light_math.py                        # about one to two minutes
The build is deterministic: the same inputs give byte-identical fonts.

METHOD. Every glyph of Noto Sans Math falls into one of five classes.

 1. "replaced": its Regular outline is, up to a translation, the outline of a glyph of Noto Sans Regular or Italic
    (found by comparing outlines, not names: letters, digits, the Mathematical Alphanumeric italics, punctuation,
    + - x / < >, accents ...). The outline of the same glyph of Noto Sans Light / ExtraLight (Italic) is used, with
    the same translation. The advance width follows the text family (math advance + text Light advance - text
    Regular advance), so letters keep the designed spacing of the lighter weight; top-accent positions and italic
    corrections in the MATH table are shifted by the resulting change of the outline.
 2. "ssty": script-size variants (.ssty1/.ssty2) of replaced letters and digits. In the Regular font they are the
    same letters at a heavier weight (stem x1.48 and x1.67) with extra side bearings. They are rebuilt by
    interpolating the designed Noto Sans masters at the weight that keeps that stem ratio, with the same extra
    side bearings.
 3. "thinned": everything else that carries strokes (operators, big operators, delimiters and their size variants
    and assembly pieces, radicals, braces, arrows, upright Greek, script, fraktur, double-struck, monospace,
    Arabic maths, geometric shapes ...). The outline is offset inwards, keeping its point structure. The offset at
    each point follows from the local stroke thickness there (ray cast across the stroke) through a thickness map
    measured on the designed masters (Regular 88 -> Light 57 -> ExtraLight 39 for stems, 71 -> 48 -> 34 for bars).
    Stroke ends and filled areas do not move, so strokes thin about their centre line. Each connected part then
    gets its original bounding box back where it spans it (a circle stays as large as it was); bars and dots thin
    about their own centre. Members of a stretchy family with an extensible assembly keep the extent along the
    stretch direction exactly and stay centred across it, so the pieces still join. If the result self-intersects,
    the glyph is thinned less (strength < 1, listed in the report).
 4. "bold": bold alphabets (Unicode name contains BOLD) are left as they are.
 5. "empty": spaces.

MATH table: variants and assemblies are kept; the four rule thicknesses (fraction, overbar, underbar, radical) are
set to the thinned bar thickness; variant measurements are refreshed from the new outlines. Spacing constants are
untouched.

The family is renamed (no "Noto" in the name: Noto is a trademark of Google); copyright lines and the OFL fields
are kept and a modification notice is added.
"""
from __future__ import annotations

import argparse
import collections
import json
import math
import sys
import time
import unicodedata
from pathlib import Path

import numpy as np
import pathops
from fontTools.fontBuilder import FontBuilder
from fontTools.misc.bezierTools import calcCubicBounds
from fontTools.misc.timeTools import timestampFromString
from fontTools.pens.basePen import BasePen
from fontTools.pens.qu2cuPen import Qu2CuPen
from fontTools.pens.recordingPen import DecomposingRecordingPen
from fontTools.pens.t2CharStringPen import T2CharStringPen
from fontTools.ttLib import TTFont, newTable

HERE = Path(__file__).resolve().parent
SRC_MATH = HERE / "sources/noto-sans-math/NotoSansMath-Regular.ttf"
SRC_MATH_OFL = HERE / "sources/noto-sans-math/OFL.txt"
SRC_TEXT_DIR = HERE / "sources/noto-sans"
OUT_DIR = HERE / "fonts"

FAMILY = "Bretton Woods Sans Math"
PS_FAMILY = "BrettonWoodsSansMath"
# Windows reads the legacy family name (name ID 1) into a 31-character field; longer names are cut off there.
LEGACY_STYLE = {"ExtraLight": "XLight"}
VERSION = "1.000"
WEIGHTS = {  # style name -> OS/2 weight class, text masters (upright, italic)
    "Light": dict(wght=300, upright="Light", italic="LightItalic"),
    "ExtraLight": dict(wght=200, upright="ExtraLight", italic="ExtraLightItalic"),
}
MASTERS = {"R": ("ExtraLight", "Light", "Regular"), "I": ("ExtraLightItalic", "LightItalic", "Italic")}

# ---------------------------------------------------------------------------------------------------------------
# Thickness map. Local stroke thickness measured at matching outline points of Noto Sans Regular, Light and
# ExtraLight (the three are point compatible); medians per thickness bin. Above the last entry strokes are thinned
# in proportion; from T_FILL on a boundary counts as a filled area or a stroke end and does not move.
# ---------------------------------------------------------------------------------------------------------------
TAB_R = [0, 29, 35, 47, 58, 64, 68, 72, 78, 82, 88, 91]
TAB = {
    "Light": [0, 19.3, 23.9, 31.1, 38.4, 43.7, 46.0, 48.3, 51.6, 53.8, 57.0, 58.8],
    "ExtraLight": [0, 13.7, 16.5, 21.9, 28.1, 32.0, 33.4, 34.3, 36.0, 37.0, 38.9, 39.0],
}
FLOOR = {"Light": 18.0, "ExtraLight": 14.0}        # hairlines are not thinned below this
DOT = {"Light": 88 / 124.0, "ExtraLight": 67 / 124.0}  # designed full stop: 124 -> 88 -> 67 units
T_PROP_MAX = 165.0     # strokes up to this thickness are thinned in proportion
T_FILL_EXTRA = 50.0    # ... and from T_PROP_MAX + this on nothing moves
MIN_RESTORE = 235.0    # a part smaller than this across is a bar or a dot: no bounding-box restoration
RAY_EPS = 1.5
CAP_TURN = math.radians(100)
STRENGTHS = (1.0, 0.9, 0.8, 0.65, 0.5, 0.35, 0.2)
MATCH_TOL = 2.0        # max outline distance (units) for "same outline as the text glyph"
QU2CU_ERR = 0.5        # tolerance when TrueType quadratics are merged back into cubics before thinning


class Law:
    """old local thickness -> new local thickness."""

    def __init__(self, weight, strength=1.0, prop_max=T_PROP_MAX):
        self.weight = weight
        self.tab = TAB[weight]
        self.ratio = self.tab[-1] / TAB_R[-1]
        self.floor = FLOOR[weight]
        self.strength = strength
        self.prop_max = prop_max
        self.fill = prop_max + T_FILL_EXTRA

    def target(self, t):
        if t <= TAB_R[-1]:
            nt = float(np.interp(t, TAB_R, self.tab))
        elif t <= self.prop_max:
            nt = t * self.ratio
        elif t >= self.fill:
            nt = t
        else:
            nt = t - self.prop_max * (1 - self.ratio) * (self.fill - t) / (self.fill - self.prop_max)
        return max(nt, min(t, self.floor))

    def new(self, t):
        return t - self.strength * (t - self.target(t))

    def dot_scale(self, size):
        lo, hi = TAB_R[-1], 124.0
        if size <= lo:
            f = self.target(size) / size
        elif size >= hi:
            f = DOT[self.weight]
        else:
            f = self.ratio + (DOT[self.weight] - self.ratio) * (size - lo) / (hi - lo)
        return 1 - self.strength * (1 - f)


# ---------------------------------------------------------------------------------------------------------------
# Outlines. A glyph is a list of closed contours; a contour is a list of segments; a segment is [p0, p1] (line)
# or [p0, p1, p2, p3] (cubic). TrueType quadratics are raised to cubics.
# ---------------------------------------------------------------------------------------------------------------
class CubicPen(BasePen):
    def __init__(self, glyphSet=None):
        super().__init__(glyphSet)
        self.contours = []
        self.cur = None
        self.pt = None
        self.start = None

    def _moveTo(self, p):
        self._flush()
        self.cur = []
        self.pt = p
        self.start = p

    def _lineTo(self, p):
        if p != self.pt:
            self.cur.append([self.pt, p])
        self.pt = p

    def _curveToOne(self, a, b, c):
        self.cur.append([self.pt, a, b, c])
        self.pt = c

    def _flush(self):
        if self.cur is not None:
            if self.pt != self.start:
                self.cur.append([self.pt, self.start])
            if self.cur:
                self.contours.append(self.cur)
        self.cur = None

    def _closePath(self):
        self._flush()

    _endPath = _closePath

    def result(self):
        self._flush()
        return [[[(float(x), float(y)) for x, y in s] for s in c] for c in self.contours]


def glyph_contours(glyphSet, name, qu2cu=None):
    pen = CubicPen(glyphSet)
    if qu2cu:
        glyphSet[name].draw(Qu2CuPen(pen, qu2cu, all_cubic=True))
    else:
        glyphSet[name].draw(pen)
    return pen.result()


def record(glyphSet, name):
    pen = DecomposingRecordingPen(glyphSet)
    glyphSet[name].draw(pen)
    return pen.value


def rec_contours(rec, dx=0.0, dy=0.0):
    pen = CubicPen()
    for op, args in rec:
        getattr(pen, op)(*[(x + dx, y + dy) for x, y in args])
    return pen.result()


def rec_compatible(*recs):
    sig = [[(op, len(a)) for op, a in r] for r in recs]
    return all(s == sig[0] for s in sig[1:])


def rec_mix(parts):
    """weighted sum of compatible recordings: parts = [(rec, weight), ...]"""
    out = []
    for i, (op, args) in enumerate(parts[0][0]):
        pts = []
        for j in range(len(args)):
            pts.append((sum(r[i][1][j][0] * w for r, w in parts), sum(r[i][1][j][1] * w for r, w in parts)))
        out.append((op, tuple(pts)))
    return out


def seg_pt(s, t):
    if len(s) == 2:
        return (s[0][0] + (s[1][0] - s[0][0]) * t, s[0][1] + (s[1][1] - s[0][1]) * t)
    a = (1 - t) ** 3
    b = 3 * (1 - t) ** 2 * t
    c = 3 * (1 - t) * t * t
    d = t ** 3
    return (a * s[0][0] + b * s[1][0] + c * s[2][0] + d * s[3][0], a * s[0][1] + b * s[1][1] + c * s[2][1] + d * s[3][1])


def seg_der(s, t):
    if len(s) == 2:
        return (s[1][0] - s[0][0], s[1][1] - s[0][1])
    a = 3 * (1 - t) ** 2
    b = 6 * (1 - t) * t
    c = 3 * t * t
    dx = a * (s[1][0] - s[0][0]) + b * (s[2][0] - s[1][0]) + c * (s[3][0] - s[2][0])
    dy = a * (s[1][1] - s[0][1]) + b * (s[2][1] - s[1][1]) + c * (s[3][1] - s[2][1])
    if abs(dx) + abs(dy) < 1e-9:  # zero-length handle
        if t < 0.5:
            q = s[2] if s[2] != s[0] else s[3]
            return (q[0] - s[0][0], q[1] - s[0][1])
        q = s[1] if s[1] != s[3] else s[0]
        return (s[3][0] - q[0], s[3][1] - q[1])
    return (dx, dy)


def unit(v):
    n = math.hypot(v[0], v[1])
    return (v[0] / n, v[1] / n) if n > 1e-12 else (0.0, 0.0)


def seg_len(s):
    return math.hypot(s[-1][0] - s[0][0], s[-1][1] - s[0][1])


def exact_bbox(conts):
    b = None
    for c in conts:
        for s in c:
            if len(s) == 2:
                bb = (min(s[0][0], s[1][0]), min(s[0][1], s[1][1]), max(s[0][0], s[1][0]), max(s[0][1], s[1][1]))
            else:
                bb = calcCubicBounds(*s)
            b = bb if b is None else (min(b[0], bb[0]), min(b[1], bb[1]), max(b[2], bb[2]), max(b[3], bb[3]))
    return b


def contour_area(c, n=16):
    pts = []
    for s in c:
        if len(s) == 2:
            pts.append(s[0])
        else:
            pts.extend(seg_pt(s, i / n) for i in range(n))
    a = 0.0
    for i in range(len(pts)):
        x0, y0 = pts[i]
        x1, y1 = pts[(i + 1) % len(pts)]
        a += x0 * y1 - x1 * y0
    return a / 2


def translate(conts, dx, dy):
    return [[[(p[0] + dx, p[1] + dy) for p in s] for s in c] for c in conts]


def reverse_contour(c):
    return [list(reversed(s)) for s in reversed(c)]


def round_contours(conts):
    out = []
    for c in conts:
        nc = [[(float(round(p[0])), float(round(p[1]))) for p in s] for s in c]
        nc = [s for s in nc if not (s[0] == s[-1] and (len(s) == 2 or (s[1] == s[0] and s[2] == s[0])))]
        if len(nc) >= 2 or (len(nc) == 1 and len(nc[0]) == 4):
            out.append(nc)
    return out


class Shape:
    """Flattened glyph for ray casting and winding tests."""

    def __init__(self, conts, n=16):
        A = []
        B = []
        self.owner = []
        ts = [i / n for i in range(n + 1)]
        for ci, c in enumerate(conts):
            for si, s in enumerate(c):
                pts = [s[0], s[1]] if len(s) == 2 else [seg_pt(s, t) for t in ts]
                A.extend(pts[:-1])
                B.extend(pts[1:])
                self.owner.extend([(ci, si)] * (len(pts) - 1))
        self.A = np.array(A, float).reshape(-1, 2)
        self.B = np.array(B, float).reshape(-1, 2)
        self.D = self.B - self.A

    def ray(self, o, v, eps=1e-6):
        """first hit of the ray o + s*v: (distance, opposed, owner). 'opposed' means the boundary hit is within
        40 degrees of perpendicular to the ray, i.e. it is the far side of a stroke rather than a flank."""
        if len(self.A) == 0:
            return float("inf"), False, None
        ax = self.A[:, 0] - o[0]
        ay = self.A[:, 1] - o[1]
        dx = self.D[:, 0]
        dy = self.D[:, 1]
        den = v[0] * dy - v[1] * dx
        with np.errstate(divide="ignore", invalid="ignore"):
            s = (ax * dy - ay * dx) / den
            u = (ax * v[1] - ay * v[0]) / den
        ok = (np.abs(den) > 1e-12) & (s > eps) & (u >= -1e-9) & (u <= 1 + 1e-9)
        if not ok.any():
            return float("inf"), False, None
        s = np.where(ok, s, np.inf)
        j = int(np.argmin(s))
        n = math.hypot(dx[j], dy[j])
        c = abs(v[0] * dx[j] + v[1] * dy[j]) / n if n > 0 else 1.0
        return float(s[j]), c <= 0.643, self.owner[j]

    def winding(self, p):
        ay = self.A[:, 1] - p[1]
        by = self.B[:, 1] - p[1]
        cr = (self.A[:, 0] - p[0]) * by - ay * (self.B[:, 0] - p[0])
        up = (ay <= 0) & (by > 0)
        dn = (ay > 0) & (by <= 0)
        return int((up & (cr > 0)).sum() - (dn & (cr < 0)).sum())


def ink_sides(conts, shape):
    """per contour: +1 if the ink lies to the right of the direction of travel, -1 if to the left."""
    out = []
    for c in conts:
        votes = 0
        for s in c:
            for t in (0.3, 0.7):
                p = seg_pt(s, t)
                T = unit(seg_der(s, t))
                r = (T[1], -T[0])
                wr = shape.winding((p[0] + 0.7 * r[0], p[1] + 0.7 * r[1])) != 0
                wl = shape.winding((p[0] - 0.7 * r[0], p[1] - 0.7 * r[1])) != 0
                if wr and not wl:
                    votes += 1
                elif wl and not wr:
                    votes -= 1
        out.append(1 if votes >= 0 else -1)
    return out


def thickness(shape, s, t, side):
    """local stroke thickness at parameter t of segment s: (distance across the ink, opposed)."""
    p = seg_pt(s, t)
    T = unit(seg_der(s, t))
    n = (side * T[1], -side * T[0])
    d, opp, _ = shape.ray((p[0] + RAY_EPS * n[0], p[1] + RAY_EPS * n[1]), n)
    return d + RAY_EPS, opp


class Walk:
    """Arc-length walk along a closed contour, to measure how much the outline turns around a point."""

    def __init__(self, c, n=16):
        pts = []
        self.tabs = []
        s = 0.0
        for seg in c:
            q = [seg[0], seg[1]] if len(seg) == 2 else [seg_pt(seg, i / n) for i in range(n + 1)]
            tab = [s]
            for a, b in zip(q[:-1], q[1:]):
                pts.append(a)
                s += math.hypot(b[0] - a[0], b[1] - a[1])
                tab.append(s)
            self.tabs.append(tab)
        self.total = s
        m = len(pts)
        dirs = [math.atan2(pts[(j + 1) % m][1] - pts[j][1], pts[(j + 1) % m][0] - pts[j][0]) for j in range(m)]
        self.pos = []
        self.ang = []
        acc = 0.0
        for j in range(m):
            d = dirs[j] - dirs[j - 1]
            while d > math.pi:
                d -= 2 * math.pi
            while d <= -math.pi:
                d += 2 * math.pi
            self.pos.append(acc)
            self.ang.append(d)
            acc += math.hypot(pts[(j + 1) % m][0] - pts[j][0], pts[(j + 1) % m][1] - pts[j][1])

    def arcpos(self, k, t):
        tab = self.tabs[k]
        n = len(tab) - 1
        x = t * n
        i = min(int(x), n - 1)
        return tab[i] + (tab[i + 1] - tab[i]) * (x - i)

    def turning(self, s0, w):
        if 2 * w >= self.total:
            return sum(self.ang)
        tot = 0.0
        for p, a in zip(self.pos, self.ang):
            d = (p - s0) % self.total
            if d > self.total / 2:
                d -= self.total
            if -w < d < w:
                tot += a
        return tot


# ---------------------------------------------------------------------------------------------------------------
# skia-pathops: overlap removal and the "is this outline free of self-intersections" test
# ---------------------------------------------------------------------------------------------------------------
def to_path(conts):
    p = pathops.Path()
    for c in conts:
        p.moveTo(*c[0][0])
        for s in c:
            if len(s) == 2:
                p.lineTo(*s[1])
            else:
                p.cubicTo(s[1][0], s[1][1], s[2][0], s[2][1], s[3][0], s[3][1])
        p.close()
    return p


def from_path(p):
    pen = CubicPen()
    p.draw(pen)
    return pen.result()


def is_clean(conts):
    """no overlapping or self-intersecting contours: simplifying leaves contour count and area unchanged."""
    if not conts:
        return True
    try:
        c2 = from_path(pathops.simplify(to_path(conts), fix_winding=False, keep_starting_points=False))
    except Exception:
        return False
    a1 = abs(sum(contour_area(c) for c in conts))
    a2 = abs(sum(contour_area(c) for c in c2))
    return len(c2) == len(conts) and abs(a1 - a2) <= max(3.0, 0.002 * a1)


def remove_overlaps(conts):
    return from_path(pathops.simplify(to_path(conts), fix_winding=True, keep_starting_points=True))


# ---------------------------------------------------------------------------------------------------------------
# Thinning
# ---------------------------------------------------------------------------------------------------------------
def contour_thickness(shape, c, side, prop_max):
    """per segment (t_start, t_end): local stroke thickness; inf = stroke end or filled area (does not move)."""
    INF = float("inf")
    wk = Walk(c)
    n = len(c)
    est = [None] * n
    flag = [[False, False] for _ in range(n)]
    mids = [None] * n
    for k, s in enumerate(c):
        L = seg_len(s)
        if len(s) == 2:
            ps = (0.5,) if L < 8 else (0.1, 0.3, 0.5, 0.7, 0.9)
            sm = [thickness(shape, s, p, side) for p in ps]
            opp = [t for t, o in sm if o]
            if len(opp) < 0.4 * len(sm):          # nothing parallel opposite: a cut-off tip
                est[k] = [INF, INF]
                mids[k] = INF
                continue
            t = min(opp)
            conv = -side * wk.turning(wk.arcpos(k, 0.5), L / 2 + 6)
            if conv >= CAP_TURN and min(t for t, o in sm) >= 1.2 * L:   # flat end of a stroke
                est[k] = [INF, INF]
                mids[k] = INF
                continue
            est[k] = [t, t]
            mids[k] = t
            if t >= prop_max:
                flag[k] = [True, True]
        else:
            sm = [thickness(shape, s, p, side) for p in (0.08, 0.25, 0.5, 0.75, 0.92)]

            def pick(idx):
                v = [sm[i][0] for i in idx if sm[i][1]]
                return min(v) if v else min(sm[i][0] for i in idx)

            est[k] = [pick((0, 1)), pick((3, 4))]
            mids[k] = sm[2][0]
            for e, par in ((0, 0.0), (1, 1.0)):
                val = est[k][e]
                if val >= prop_max:
                    turn = -side * wk.turning(wk.arcpos(k, par), 75.0)
                    if turn >= CAP_TURN and val >= 1.2 * (300.0 / max(turn, 1e-6)):   # round end of a stroke
                        est[k][e] = INF
                    else:
                        flag[k][e] = True
    # a ray that ran along a joining stroke (T or X junction): take a clean estimate from next to it
    for k in range(n):
        for e in (0, 1):
            if not flag[k][e]:
                continue
            cands = [mids[k]]
            if not flag[k][1 - e]:
                cands.append(est[k][1 - e])
            nb = (k - 1) % n if e == 0 else (k + 1) % n
            if not flag[nb][1 - e]:
                cands.append(est[nb][1 - e])
            cands.append(mids[nb])
            cands = [v for v in cands if v is not None and v < prop_max]
            if cands:
                est[k][e] = min(cands)
    return [tuple(v) for v in est]


def stroke_p90(shape, conts, sides):
    """90th percentile (by outline length) of the stroke thickness of a glyph; None for filled shapes."""
    vals = []
    for c, sd in zip(conts, sides):
        for s in c:
            t, opp = thickness(shape, s, 0.5, sd)
            if opp and t <= 330:
                vals.append((t, max(seg_len(s), 1.0)))
    if not vals:
        return None
    vals.sort()
    tot = sum(w for _, w in vals)
    acc = 0.0
    for v, w in vals:
        acc += w
        if acc >= 0.9 * tot:
            return v
    return vals[-1][0]


def _intersect(p, u, q, v):
    den = u[0] * v[1] - u[1] * v[0]
    if abs(den) < 1e-9:
        return None
    s = ((q[0] - p[0]) * v[1] - (q[1] - p[1]) * v[0]) / den
    return (p[0] + s * u[0], p[1] + s * u[1]), s


def offset_contour(c, side, dS, dE, clamp=None):
    """Move a contour inwards, keeping its structure. dS[k] / dE[k]: distance at the start / end of segment k.
    Every leg of the control polygon is shifted along its normal and the new points are the intersections of
    neighbouring legs (Tiller-Hanson); tangent directions at the nodes are kept, so smooth joins stay smooth.
    Returns (new contour, indices of segments that turned round, i.e. collapsed)."""
    n = len(c)
    us = [unit(seg_der(s, 0.0)) for s in c]
    ue = [unit(seg_der(s, 1.0)) for s in c]

    def nrm(u):
        return (side * u[1], -side * u[0])

    newP = [None] * n
    dnode = [None] * n
    for i in range(n):
        P = c[i][0]
        uin = ue[i - 1]
        uout = us[i]
        din = dE[i - 1]
        dout = dS[i]
        cr = uin[0] * uout[1] - uin[1] * uout[0]
        dt = uin[0] * uout[0] + uin[1] * uout[1]
        nin = nrm(uin)
        nout = nrm(uout)
        if abs(cr) < 0.035 and dt > 0:        # smooth node
            d = 0.5 * (din + dout)
            nn = unit((nin[0] + nout[0], nin[1] + nout[1]))
            newP[i] = (P[0] + d * nn[0], P[1] + d * nn[1])
            dnode[i] = (d, d)
        elif abs(cr) < 0.035:                 # cusp
            newP[i] = P
            dnode[i] = (din, dout)
        else:                                 # corner: mitre
            r = _intersect((P[0] + din * nin[0], P[1] + din * nin[1]), uin,
                           (P[0] + dout * nout[0], P[1] + dout * nout[1]), uout)
            newP[i] = r[0]
            dnode[i] = (din, dout)
    if clamp is not None:
        for i in range(n):
            P = c[i][0]
            Q = newP[i]
            vx = Q[0] - P[0]
            vy = Q[1] - P[1]
            L = math.hypot(vx, vy)
            if L < 2.0:
                continue
            # a node sliding along one of its own edges (a stroke end getting narrower) is never held back
            if abs(vx * ue[i - 1][1] - vy * ue[i - 1][0]) < 0.08 * L or abs(vx * us[i][1] - vy * us[i][0]) < 0.08 * L:
                continue
            newP[i] = clamp(P, Q)
    out = []
    collapsed = []
    for k in range(n):
        s = c[k]
        P0n = newP[k]
        P3n = newP[(k + 1) % n]
        och = (s[-1][0] - s[0][0], s[-1][1] - s[0][1])
        nch = (P3n[0] - P0n[0], P3n[1] - P0n[1])
        if n > 1 and och[0] * nch[0] + och[1] * nch[1] <= 1e-9 and abs(och[0]) + abs(och[1]) > 0:
            collapsed.append(k)
        if len(s) == 2:
            out.append([P0n, P3n])
            continue
        P0, P1, P2, P3 = s
        d0 = dnode[k][1]
        d3 = dnode[(k + 1) % n][0]
        d1 = d0 + (d3 - d0) / 3
        d2 = d0 + 2 * (d3 - d0) / 3
        u01 = us[k]
        u23 = ue[k]
        lo = math.hypot(*och)
        ratio = math.hypot(*nch) / lo if lo > 1e-9 else 1.0
        h1 = math.hypot(P1[0] - P0[0], P1[1] - P0[1])
        h2 = math.hypot(P3[0] - P2[0], P3[1] - P2[1])
        a1 = h1 * ratio
        a2 = h2 * ratio
        m = (P2[0] - P1[0], P2[1] - P1[1])
        if abs(m[0]) + abs(m[1]) > 1e-6:
            u12 = unit(m)
            n12 = nrm(u12)
            M1 = (P1[0] + d1 * n12[0], P1[1] + d1 * n12[1])
            M2 = (P2[0] + d2 * n12[0], P2[1] + d2 * n12[1])
            mv = (M2[0] - M1[0], M2[1] - M1[1])
            if h1 > 1e-6 and abs(u01[0] * u12[1] - u01[1] * u12[0]) > 0.12:
                r = _intersect(P0n, u01, M1, mv)
                if r and 0.3 * h1 <= r[1] <= 3.0 * h1:
                    a1 = r[1]
            if h2 > 1e-6 and abs(u23[0] * u12[1] - u23[1] * u12[0]) > 0.12:
                r = _intersect(P3n, (-u23[0], -u23[1]), M1, mv)
                if r and 0.3 * h2 <= r[1] <= 3.0 * h2:
                    a2 = r[1]
        P1n = (P0n[0] + a1 * u01[0], P0n[1] + a1 * u01[1]) if h1 > 1e-6 else P0n
        P2n = (P3n[0] - a2 * u23[0], P3n[1] - a2 * u23[1]) if h2 > 1e-6 else P3n
        out.append([P0n, P1n, P2n, P3n])
    return out, collapsed


def remove_segment(c, th, k):
    """drop segment k (it would collapse): its two nodes merge where the neighbouring edges meet."""
    n = len(c)
    if n <= 3:
        return None
    s = c[k]
    A = s[0]
    B = s[-1]
    pk = (k - 1) % n
    nk = (k + 1) % n
    ue = unit(seg_der(c[pk], 1.0))
    us = unit(seg_der(c[nk], 0.0))
    X = None
    r = _intersect(A, ue, B, us)
    L = seg_len(s)
    if r is not None:
        q, sa = r
        sb = (q[0] - B[0]) * us[0] + (q[1] - B[1]) * us[1]
        lim = 4 * L + 12
        if sa >= -1e-6 and sb <= 1e-6 and math.hypot(q[0] - A[0], q[1] - A[1]) <= lim and math.hypot(q[0] - B[0], q[1] - B[1]) <= lim:
            X = q
    if X is None:
        X = ((A[0] + B[0]) / 2, (A[1] + B[1]) / 2)
    c2 = [[tuple(p) for p in seg] for seg in c]
    sp = c2[pk]
    sn = c2[nk]
    if len(sp) == 4:
        sp[2] = (sp[2][0] + X[0] - A[0], sp[2][1] + X[1] - A[1])
    sp[-1] = X
    if len(sn) == 4:
        sn[1] = (sn[1][0] + X[0] - B[0], sn[1][1] + X[1] - B[1])
    sn[0] = X
    del c2[k]
    th2 = list(th)
    del th2[k]
    return c2, th2


def components(conts, sides):
    """connected ink parts: [[outer contour index, hole indices ...], ...]"""
    polys = []
    for c in conts:
        pts = []
        for s in c:
            if len(s) == 2:
                pts.append(s[0])
            else:
                pts.extend(seg_pt(s, i / 6) for i in range(6))
        polys.append(pts)
    areas = [contour_area(c, 8) for c in conts]
    outer = [(a < 0 and sd > 0) or (a > 0 and sd < 0) for a, sd in zip(areas, sides)]

    def inside(pt, poly):
        x, y = pt
        w = False
        for i in range(len(poly)):
            x0, y0 = poly[i]
            x1, y1 = poly[(i + 1) % len(poly)]
            if (y0 > y) != (y1 > y) and x < x0 + (y - y0) * (x1 - x0) / (y1 - y0):
                w = not w
        return w

    comps = {i: [i] for i in range(len(conts)) if outer[i]}
    for i in range(len(conts)):
        if outer[i]:
            continue
        best = None
        for j in comps:
            if j != i and outer[j] and inside(polys[i][0], polys[j]):
                if best is None or abs(areas[j]) < abs(areas[best]):
                    best = j
        if best is None:
            comps[i] = [i]
        else:
            comps[best].append(i)
    return list(comps.values())


def _free_end(new_c, dS, dE, axis, ext):
    """is the extreme 'ext' of the offset part a free stroke end: attained only at corner nodes that touch an
    edge which did not move, and not along an edge lying on the extreme?"""
    found = False
    for nc, ds, de in zip(new_c, dS, dE):
        n = len(nc)
        for k in range(n):
            p = nc[k][0]
            if abs(p[axis] - ext) < 0.75:
                q = nc[(k + 1) % n][0]
                r = nc[k - 1][0]
                if abs(q[axis] - ext) < 0.75 and len(nc[k]) == 2 and ds[k] >= 0.25:
                    return False
                if abs(r[axis] - ext) < 0.75 and len(nc[k - 1]) == 2 and de[k - 1] >= 0.25:
                    return False
                if de[k - 1] < 0.25 or ds[k] < 0.25:
                    found = True
                else:
                    return False
    return found


class Prep:
    """Everything about a glyph that does not depend on the target weight."""

    def __init__(self, conts, adaptive=False):
        self.conts = conts
        self.shape = Shape(conts)
        self.sides = ink_sides(conts, self.shape)
        self.comps = components(conts, self.sides)
        self.prop_max = T_PROP_MAX
        if adaptive:  # letters with thick stems (script, fraktur): thin all of their strokes in proportion
            p90 = stroke_p90(self.shape, conts, self.sides)
            if p90:
                self.prop_max = min(300.0, max(T_PROP_MAX, 1.25 * p90))
        self.th = [contour_thickness(self.shape, c, sd, self.prop_max) for c, sd in zip(conts, self.sides)]
        self.bbox = exact_bbox(conts)


def thin_glyph(prep, weight, mode="auto", strength=1.0, notes=None):
    """mode 'auto': every part gets its bounding box back where it spans it; 'V' / 'H': member of a vertical /
    horizontal stretchy family: the extent along the stretch direction is kept exactly, across it nothing is
    rescaled (strokes stay centred where assembly pieces meet)."""
    conts = prep.conts
    shape = prep.shape
    law = Law(weight, strength, prep.prop_max)

    def half(t):
        return max(0.0, (t - law.new(t)) / 2) if math.isfinite(t) else 0.0

    dref = [[0.5 * (half(a) + half(b)) for a, b in tc] for tc in prep.th]
    nclamp = [0]

    def clamp(P, Q):
        """hold back a node that would run into the opposite boundary (the crotch of an acute join)."""
        vx = Q[0] - P[0]
        vy = Q[1] - P[1]
        L = math.hypot(vx, vy)
        u = (vx / L, vy / L)
        tb, opp, own = shape.ray((P[0] + RAY_EPS * u[0], P[1] + RAY_EPS * u[1]), u)
        if own is None or not opp:
            return Q
        tb += RAY_EPS
        do = dref[own[0]][own[1]]
        need = law.new(min(tb, TAB_R[-1]))
        if tb - L - do >= 0.85 * need:
            return Q
        Lmax = max(0.0, tb - do - need)
        if Lmax >= L:
            return Q
        nclamp[0] += 1
        return (P[0] + u[0] * Lmax, P[1] + u[1] * Lmax)

    out = [None] * len(conts)
    ncol_total = 0
    for comp in prep.comps:
        cc = [conts[i] for i in comp]
        tt = [list(prep.th[i]) for i in comp]
        sd = [prep.sides[i] for i in comp]
        x0, y0, x1, y1 = exact_bbox(cc)
        W = x1 - x0
        H = y1 - y0
        if mode == "auto" and len(comp) == 1 and max(W, H) <= 200 and max(W, H) <= 1.6 * min(W, H):
            f = law.dot_scale(min(W, H))       # a dot: scale it about its centre
            cx = (x0 + x1) / 2
            cy = (y0 + y1) / 2
            out[comp[0]] = [[(cx + (p[0] - cx) * f, cy + (p[1] - cy) * f) for p in s] for s in cc[0]]
            continue
        fx = fy = 1.0
        res = None
        for _ in range(5):   # the box restoration rescales strokes a little: iterate so the thickness comes out right
            new = []
            allS = []
            allE = []
            ncol = 0
            for ci in range(len(cc)):
                for _attempt in range(12):
                    c = cc[ci]
                    dS = []
                    dE = []
                    for k, s in enumerate(c):
                        vals = []
                        for t, par in ((tt[ci][k][0], 0.0), (tt[ci][k][1], 1.0)):
                            if not math.isfinite(t):
                                vals.append(0.0)
                                continue
                            nt = law.new(t)
                            u = unit(seg_der(s, par))
                            ph = math.hypot(fx * u[1], fy * u[0])
                            vals.append(max(0.0, (t - nt / ph) / 2) if nt < t else 0.0)
                        dS.append(vals[0])
                        dE.append(vals[1])
                    oc, cl = offset_contour(c, sd[ci], dS, dE, clamp)
                    if not cl:
                        break
                    r = remove_segment(c, tt[ci], min(cl, key=lambda k: seg_len(c[k])))
                    if r is None:
                        break
                    cc[ci], tt[ci] = r
                    ncol += 1
                new.append(oc)
                allS.append(dS)
                allE.append(dE)
            nb = exact_bbox(new)
            targ = []
            for axis, (lo, hi, olo, ohi, ext) in enumerate(((nb[0], nb[2], x0, x1, W), (nb[1], nb[3], y0, y1, H))):
                if (mode == "V" and axis == 1) or (mode == "H" and axis == 0):
                    r_lo = r_hi = True
                elif mode in ("V", "H"):
                    r_lo = r_hi = False
                else:
                    ok = ext >= MIN_RESTORE
                    r_lo = ok and not _free_end(new, allS, allE, axis, lo)
                    r_hi = ok and not _free_end(new, allS, allE, axis, hi)
                tl = olo if r_lo else lo
                th_ = ohi if r_hi else hi
                f = (th_ - tl) / (hi - lo) if hi - lo > 1e-6 else 1.0
                if not (0.7 <= f <= 1.45) and mode == "auto":
                    tl, th_, f = lo, hi, 1.0
                targ.append((lo, tl, f))
            res = (new, targ, ncol)
            if abs(targ[0][2] - fx) < 0.002 and abs(targ[1][2] - fy) < 0.002:
                break
            fx, fy = targ[0][2], targ[1][2]
        new, targ, ncol = res
        ncol_total += ncol
        (lx, tx, sx), (ly, ty, sy) = targ
        for i, oc in zip(comp, new):
            out[i] = [[(tx + (p[0] - lx) * sx, ty + (p[1] - ly) * sy) for p in s] for s in oc]
    if notes is not None:
        if ncol_total:
            notes.append(("collapsed-edges-removed", ncol_total))
        if nclamp[0]:
            notes.append(("crotch-clamped", nclamp[0]))
    return out


def thin_safe(prep, weight, mode="auto"):
    """thin with the largest strength that gives a clean outline inside the original bounding box.
    Returns (contours, strength, notes); strength 0 means the glyph was left unchanged."""
    b0 = prep.bbox
    for st in STRENGTHS:
        notes = []
        try:
            o = round_contours(thin_glyph(prep, weight, mode, st, notes))
        except Exception as e:  # pragma: no cover - degenerate geometry
            notes = [("error", repr(e))]
            continue
        if len(o) != len(prep.conts) or not is_clean(o):
            continue
        b = exact_bbox(o)
        if b[0] < b0[0] - 1.5 or b[1] < b0[1] - 1.5 or b[2] > b0[2] + 1.5 or b[3] > b0[3] + 1.5:
            continue
        return o, st, notes
    return round_contours(prep.conts), 0.0, [("unchanged", "no clean result")]


# ---------------------------------------------------------------------------------------------------------------
# Outline comparison (which math glyphs are text glyphs?)
# ---------------------------------------------------------------------------------------------------------------
def flatten(conts, n=16):
    out = []
    ts = np.linspace(0, 1, n + 1)[:-1][:, None]
    for c in conts:
        pts = []
        for s in c:
            if len(s) == 2:
                pts.append(np.array([s[0]], float))
            else:
                p0, p1, p2, p3 = [np.array(x, float) for x in s]
                pts.append((1 - ts) ** 3 * p0 + 3 * (1 - ts) ** 2 * ts * p1 + 3 * (1 - ts) * ts ** 2 * p2 + ts ** 3 * p3)
        out.append(np.vstack(pts))
    return out


def _dense(polys, step=6.0):
    out = []
    for p in polys:
        q = np.roll(p, -1, axis=0)
        for a, b in zip(p, q):
            k = max(1, int(np.hypot(*(b - a)) / step))
            out.append(a + (b - a) * np.linspace(0, 1, k, endpoint=False)[:, None])
    return np.vstack(out)


def _dist(P, polys):
    A = np.vstack(polys)
    B = np.vstack([np.roll(p, -1, axis=0) for p in polys])
    d = B - A
    L2 = (d * d).sum(1)
    L2[L2 == 0] = 1e-9
    t = np.clip(((P[:, None, :] - A[None, :, :]) * d[None, :, :]).sum(2) / L2[None, :], 0, 1)
    proj = A[None, :, :] + t[:, :, None] * d[None, :, :]
    return np.sqrt(((P[:, None, :] - proj) ** 2).sum(2).min(1))


def hausdorff(pa, pb):
    return max(_dist(_dense(pa), pb).max(), _dist(_dense(pb), pa).max())


def poly_bbox(polys):
    a = np.vstack(polys)
    return float(a[:, 0].min()), float(a[:, 1].min()), float(a[:, 0].max()), float(a[:, 1].max())


# ---------------------------------------------------------------------------------------------------------------
# The build
# ---------------------------------------------------------------------------------------------------------------
class Builder:
    def __init__(self, log=print):
        self.log = log
        t0 = time.time()
        self.math = TTFont(SRC_MATH)
        self.mgs = self.math.getGlyphSet()
        self.order = self.math.getGlyphOrder()
        self.text = {}
        for style in MASTERS:
            for key in MASTERS[style]:
                f = TTFont(SRC_TEXT_DIR / f"NotoSans-{key}.otf")
                self.text[key] = (f, f.getGlyphSet())
        self.cmap = self.math.getBestCmap()
        self.rev = collections.defaultdict(list)
        for u, g in self.cmap.items():
            self.rev[g].append(u)
        self.adv = {g: self.math["hmtx"][g][0] for g in self.order}
        # exact outlines of the Regular math font
        self.src = {g: glyph_contours(self.mgs, g) for g in self.order}
        self.src_bbox = {g: (exact_bbox(c) if c else None) for g, c in self.src.items()}
        self._stems()
        self._families()
        self._classify()
        self._prepare()
        self.log(f"analysis done in {time.time() - t0:.0f}s")

    # -- helpers ---------------------------------------------------------------------------------------------
    def base_name(self, g):
        return g if g.startswith(".") else g.split(".")[0]

    def codepoints(self, g):
        return self.rev.get(g) or self.rev.get(self.base_name(g)) or []

    def is_bold(self, g):
        return any("BOLD" in unicodedata.name(chr(u), "") for u in self.codepoints(g))

    def is_letterlike(self, g):
        for u in self.codepoints(g):
            ch = unicodedata.normalize("NFKD", chr(u))[0]
            if unicodedata.category(ch)[0] == "L" or unicodedata.category(ch) == "Nd" or unicodedata.category(chr(u))[0] == "L":
                return True
        return False

    def _stems(self):
        """vertical stem of 'l' in the three text masters and in the math font's script variants"""
        def w(conts):
            b = exact_bbox(conts)
            return b[2] - b[0]
        self.stem = {k: w(glyph_contours(self.text[k][1], "l")) for k in MASTERS["R"]}
        base = w(self.src["l"])
        self.ssty_ratio = {1: w(self.src["l.ssty1"]) / base, 2: w(self.src["l.ssty2"]) / base}
        self.log(f"stems: {self.stem}; math l {base:.0f}; ssty ratios {self.ssty_ratio}")

    def _families(self):
        """stretchy families from the MATH table: glyph -> 'V' or 'H'"""
        mv = self.math["MATH"].table.MathVariants
        self.mode = {}
        for cov, cons, tag, need_assembly in ((mv.VertGlyphCoverage, mv.VertGlyphConstruction, "V", True),
                                              (mv.HorizGlyphCoverage, mv.HorizGlyphConstruction, "H", False)):
            if cov is None:
                continue
            for g, c in zip(cov.glyphs, cons):
                if need_assembly and not c.GlyphAssembly:
                    continue   # big operators with a display size only: treated like any other glyph
                members = [g] + [r.VariantGlyph for r in c.MathGlyphVariantRecord]
                if c.GlyphAssembly:
                    members += [p.glyph for p in c.GlyphAssembly.PartRecords]
                for m in members:
                    if self.mode.get(m, tag) != tag:
                        self.log(f"note: {m} is in both a vertical and a horizontal family; keeping {self.mode[m]}")
                        continue
                    self.mode[m] = tag

    def _classify(self):
        t0 = time.time()
        # index the text glyphs (Regular and Italic) by bounding-box size
        tdata = {}
        index = collections.defaultdict(list)
        for style in ("R", "I"):
            f, gs = self.text[MASTERS[style][2]]
            for n in f.getGlyphOrder():
                c = glyph_contours(gs, n)
                if not c:
                    continue
                pl = flatten(c)
                b = poly_bbox(pl)
                tdata[(style, n)] = (pl, b)
                index[(round(b[2] - b[0]) // 4, round(b[3] - b[1]) // 4)].append((style, n))
        self.cls = {}
        self.match = {}
        for g in self.order:
            c = self.src[g]
            if not c:
                self.cls[g] = "empty"
                continue
            if self.is_bold(g):
                self.cls[g] = "bold"
                continue
            if g in self.mode:
                self.cls[g] = "thinned"
                continue
            pl = flatten(c)
            b = poly_bbox(pl)
            w = b[2] - b[0]
            h = b[3] - b[1]
            best = None
            seen = set()
            cps = set(self.codepoints(g))
            for dw in (-1, 0, 1):
                for dh in (-1, 0, 1):
                    for key in index.get((round(w) // 4 + dw, round(h) // 4 + dh), ()):
                        if key in seen:
                            continue
                        seen.add(key)
                        tpl, tb = tdata[key]
                        if abs((tb[2] - tb[0]) - w) > 3 or abs((tb[3] - tb[1]) - h) > 3:
                            continue
                        dx = (b[0] + b[2]) / 2 - (tb[0] + tb[2]) / 2
                        dy = (b[1] + b[3]) / 2 - (tb[1] + tb[3]) / 2
                        hd = hausdorff(pl, [p + np.array([dx, dy]) for p in tpl])
                        if hd > MATCH_TOL:
                            continue
                        rank = (0 if key[1] == g else 1, round(hd, 1), key)
                        if best is None or rank < best[0]:
                            best = (rank, key, dx, dy, hd)
            if best is None:
                self.cls[g] = "thinned"
            else:
                _, (style, tn), dx, dy, hd = best
                self.cls[g] = "replaced"
                self.match[g] = dict(style=style, glyph=tn, dx=int(round(dx)), dy=int(round(dy)), dist=round(float(hd), 2))
        # script-size variants of replaced letters and digits: rebuilt from the designed masters
        self.ssty = {}
        sE, sL, sR = (self.stem[k] for k in MASTERS["R"])
        for g in self.order:
            if self.cls[g] != "thinned" or g in self.mode:
                continue
            for k in (1, 2):
                suffix = f".ssty{k}"
                if not g.endswith(suffix):
                    continue
                base = g[: -len(suffix)]
                m = self.match.get(base)
                if not m or self.cls.get(base) != "replaced" or not self.is_letterlike(base):
                    continue
                keys = MASTERS[m["style"]]
                recs = [record(self.text[key][1], m["glyph"]) for key in keys]
                if not rec_compatible(*recs):
                    continue
                lam = sR * (self.ssty_ratio[k] - 1) / (sR - sL)     # how far beyond Regular the Regular ssty sits
                E = rec_contours(rec_mix([(recs[1], -lam), (recs[2], 1 + lam)]))
                bE = exact_bbox(E)
                bS = self.src_bbox[g]
                dx = (bS[0] + bS[2]) / 2 - (bE[0] + bE[2]) / 2
                dy = m["dy"]
                hd = hausdorff(flatten(self.src[g]), flatten(translate(E, dx, dy)))
                if hd > 45:
                    continue
                aL = self.text[keys[1]][0]["hmtx"][m["glyph"]][0]
                aR = self.text[keys[2]][0]["hmtx"][m["glyph"]][0]
                self.ssty[g] = dict(style=m["style"], glyph=m["glyph"], k=k, dx=int(round(dx)), dy=dy,
                                    adv_extra=self.adv[g] - (aR + lam * (aR - aL)), dist=round(float(hd), 1))
                self.cls[g] = "ssty"
        cnt = collections.Counter(self.cls.values())
        self.log(f"classes: {dict(cnt)} ({time.time() - t0:.0f}s)")

    def _prepare(self):
        """weight-independent preparation of the glyphs that are thinned"""
        t0 = time.time()
        self.prep = {}
        self.overlapped = []
        for g in self.order:
            if self.cls[g] != "thinned":
                continue
            c = glyph_contours(self.mgs, g, qu2cu=QU2CU_ERR)
            if not is_clean(c):
                c = remove_overlaps(c)
                self.overlapped.append(g)
            self.prep[g] = Prep(c, adaptive=self.is_letterlike(g))
        self.log(f"prepared {len(self.prep)} glyphs for thinning, {len(self.overlapped)} with overlaps removed ({time.time() - t0:.0f}s)")

    # -- one weight --------------------------------------------------------------------------------------------
    def master_mix(self, style, stem):
        """designed masters (and weights) that give the wanted vertical stem"""
        kE, kL, kR = MASTERS[style]
        sE, sL, sR = (self.stem[k] for k in MASTERS["R"])
        if stem <= sL:
            t = max(0.0, (stem - sE) / (sL - sE))
            return [(kE, 1 - t), (kL, t)]
        t = min(1.35, (stem - sL) / (sR - sL))
        return [(kL, 1 - t), (kR, t)]

    def build_glyphs(self, weight):
        """-> {glyph: (contours in PostScript direction, advance)}, per-glyph info"""
        t0 = time.time()
        wkey = {"R": WEIGHTS[weight]["upright"], "I": WEIGHTS[weight]["italic"]}
        base_stem = self.stem[WEIGHTS[weight]["upright"]]
        glyphs = {}
        info = {}
        for g in self.order:
            cls = self.cls[g]
            adv = self.adv[g]
            if cls == "empty":
                glyphs[g] = ([], adv)
                continue
            if cls == "replaced":
                m = self.match[g]
                f, gs = self.text[wkey[m["style"]]]
                fR = self.text[MASTERS[m["style"]][2]][0]
                c = glyph_contours(gs, m["glyph"])
                aW = f["hmtx"][m["glyph"]][0]
                aR = fR["hmtx"][m["glyph"]][0]
                dx = m["dx"]
                if aR == 0 or adv == 0:      # combining marks: keep the mark centred where it was
                    bW = exact_bbox(c)
                    bR = exact_bbox(glyph_contours(self.text[MASTERS[m["style"]][2]][1], m["glyph"]))
                    dx += int(round((bR[0] + bR[2]) / 2 - (bW[0] + bW[2]) / 2))
                else:
                    adv = adv + aW - aR
                glyphs[g] = (round_contours(translate(c, dx, m["dy"])), adv)
                info[g] = dict(cls=cls, src=f"{wkey[m['style']]}:{m['glyph']}")
                continue
            if cls == "ssty":
                m = self.ssty[g]
                mix = self.master_mix(m["style"], base_stem * self.ssty_ratio[m["k"]])
                recs = [(record(self.text[key][1], m["glyph"]), w) for key, w in mix]
                a_mix = sum(self.text[key][0]["hmtx"][m["glyph"]][0] * w for key, w in mix)
                c = rec_contours(rec_mix(recs), m["dx"], m["dy"])
                glyphs[g] = (round_contours(c), int(round(a_mix + m["adv_extra"])))
                info[g] = dict(cls=cls, src="+".join(f"{w:.3f}*{key}:{m['glyph']}" for key, w in mix))
                continue
            if cls == "bold":
                c = self.src[g]
                sides = ink_sides(c, Shape(c))
                glyphs[g] = ([reverse_contour(x) if sd > 0 else x for x, sd in zip(round_contours(c), sides)], adv)
                continue
            prep = self.prep[g]
            o, st, notes = thin_safe(prep, weight, self.mode.get(g, "auto"))
            if len(o) == len(prep.sides):
                o = [reverse_contour(x) if sd > 0 else x for x, sd in zip(o, prep.sides)]
            else:  # pragma: no cover
                o = [reverse_contour(x) if sd > 0 else x for x, sd in zip(o, ink_sides(o, Shape(o)))]
            glyphs[g] = (o, adv)
            info[g] = dict(cls=cls, strength=st, mode=self.mode.get(g, "auto"))
            if notes:
                info[g]["notes"] = notes
        self.log(f"{weight}: outlines built in {time.time() - t0:.0f}s")
        return glyphs, info

    def assemble(self, weight, glyphs, info):
        style = weight
        psname = f"{PS_FAMILY}-{style}"
        font = TTFont(SRC_MATH)
        order = font.getGlyphOrder()
        law = Law(weight)
        rule = int(round(law.new(71.0)))
        report = dict(weight=weight)

        # -- CFF outlines ------------------------------------------------------------------------------------
        advs = collections.Counter(a for _, a in glyphs.values())
        default_w = advs.most_common(1)[0][0]
        nominal_w = int(np.median([a for _, a in glyphs.values()]))
        charstrings = {}
        metrics = {}
        bboxes = {}
        for g in order:
            conts, adv = glyphs[g]
            pen = T2CharStringPen(None if adv == default_w else adv - nominal_w, None)
            for c in conts:
                pen.moveTo(c[0][0])
                for s in c:
                    if len(s) == 2:
                        pen.lineTo(s[1])
                    else:
                        pen.curveTo(s[1], s[2], s[3])
                pen.closePath()
            charstrings[g] = pen.getCharString()
            b = exact_bbox(conts) if conts else None
            bboxes[g] = b
            metrics[g] = (adv, int(math.floor(b[0] + 0.5)) if b else 0)
        tfont = self.text[WEIGHTS[weight]["upright"]][0]
        tpriv = tfont["CFF "].cff.topDictIndex[0].Private
        blues = []
        for lo, hi in zip(tpriv.BlueValues[0::2], tpriv.BlueValues[1::2]):
            if (lo, hi) not in blues:
                blues.append((lo, hi))
        private = dict(BlueValues=[v for z in blues for v in z], OtherBlues=list(tpriv.OtherBlues),
                       BlueScale=tpriv.BlueScale, BlueFuzz=0, StdHW=tpriv.StdHW, StdVW=tpriv.StdVW,
                       defaultWidthX=default_w, nominalWidthX=nominal_w)
        copyright_ = ("Copyright 2022 Google LLC. All Rights Reserved. "
                      "Copyright 2022 The Noto Project Authors (https://github.com/notofonts/math). "
                      "Copyright 2022 The Noto Project Authors (https://github.com/notofonts/latin-greek-cyrillic). "
                      f"{FAMILY} {style} is a modified version of Noto Sans Math Regular 3.000 and Noto Sans 2.015; "
                      "it is not a Noto font.")
        fb = FontBuilder(unitsPerEm=1000, isTTF=False)
        fb.setupGlyphOrder(order)
        fb.setupCFF(psname, dict(version=VERSION, FullName=f"{FAMILY} {style}", FamilyName=FAMILY, Weight=style,
                                 Copyright=copyright_.replace("(", "").replace(")", ""),
                                 Notice="Modified version of Noto Sans Math and Noto Sans. Noto is a trademark of Google LLC."),
                    charstrings, private)
        for tag in ("glyf", "loca", "cvt ", "fpgm", "prep", "gasp"):
            if tag in font:
                del font[tag]
        font.sfntVersion = "OTTO"
        font["CFF "] = fb.font["CFF "]
        font["CFF "].cff.otFont = font
        maxp = newTable("maxp")
        maxp.tableVersion = 0x00005000
        maxp.numGlyphs = len(order)
        font["maxp"] = maxp
        post = font["post"]
        post.formatType = 3.0
        for attr in ("extraNames", "mapping", "glyphOrder"):
            if hasattr(post, attr):
                delattr(post, attr)
        post.underlineThickness = rule
        font["hmtx"].metrics = metrics
        head = font["head"]
        head.flags = 0b0011
        head.fontRevision = float(VERSION)
        head.modified = head.created = timestampFromString("Thu Nov 26 12:00:00 2026")
        font.recalcTimestamp = False

        # -- OS/2, name ----------------------------------------------------------------------------------------
        os2 = font["OS/2"]
        os2.usWeightClass = WEIGHTS[weight]["wght"]
        os2.achVendID = "NONE"
        os2.sxHeight = tfont["OS/2"].sxHeight
        os2.yStrikeoutSize = rule
        os2.xAvgCharWidth = int(round(sum(a for a, _ in metrics.values() if a > 0) / max(1, sum(1 for a, _ in metrics.values() if a > 0))))
        name = font["name"]
        keep = [n for n in name.names if n.nameID >= 256]
        name.names = keep
        strings = {
            0: copyright_,
            1: f"{FAMILY} {style}" if len(f"{FAMILY} {style}") <= 31 else f"{FAMILY} {LEGACY_STYLE[style]}",
            2: "Regular",
            3: f"{VERSION};NONE;{psname}",
            4: f"{FAMILY} {style}",
            5: f"Version {VERSION}; derived from Noto Sans Math 3.000 and Noto Sans 2.015",
            6: psname,
            7: "Noto is a trademark of Google LLC. Bretton Woods Sans Math is not a Noto font and is not endorsed by Google.",
            8: "Derived from fonts by Monotype Imaging Inc. and Delve Fonts LLC",
            9: "Monotype Design Team, Delve Withrington, Jeff Kellem (Noto Sans Math); Monotype Design Team, Irene Vlachou (Noto Sans)",
            10: (f"{FAMILY} {style} is a modified version of Noto Sans Math Regular. Glyphs that Noto Sans Math shares "
                 f"with Noto Sans use the outlines of Noto Sans {style} and {style} Italic; all other glyphs were reduced "
                 "in weight algorithmically (build_light_math.py). Bold alphabets are unchanged."),
            12: "http://www.monotype.com/studio",
            13: ("This Font Software is licensed under the SIL Open Font License, Version 1.1. This license is available "
                 "with a FAQ at: https://openfontlicense.org"),
            14: "https://openfontlicense.org",
            16: FAMILY,
            17: style,
        }
        for nid, s in strings.items():
            name.setName(s, nid, 3, 1, 0x409)

        # -- MATH ----------------------------------------------------------------------------------------------
        M = font["MATH"].table
        consts = {}
        for key in ("FractionRuleThickness", "OverbarRuleThickness", "UnderbarRuleThickness", "RadicalRuleThickness"):
            rec = getattr(M.MathConstants, key)
            consts[key] = [rec.Value, rule]
            rec.Value = rule
        # the radical: if the glyph ends in a horizontal stub at its top right, the rule must be as thick as the
        # stub. Noto's radical ends in a point instead (no stub), and then the scaled rule thickness above applies.
        stub = {}
        for g in order:
            if self.base_name(g) == "uni221A" and ".rtlm" not in g and glyphs[g][0] and not g.endswith(".x"):
                b = bboxes[g]
                ys = [p[1] for c in glyphs[g][0] for s in c for p in (s[0], s[-1]) if abs(p[0] - b[2]) < 0.5]
                if max(ys, default=0) - min(ys, default=0) > 0 and abs(max(ys) - b[3]) < 0.5:
                    stub[g] = max(ys) - min(ys)
        if stub:
            vals = sorted(stub.values())
            rad = int(round(vals[len(vals) // 2]))
            M.MathConstants.RadicalRuleThickness.Value = rad
            consts["RadicalRuleThickness"][1] = rad
            report["radical_stub_thickness"] = {g: v for g, v in stub.items()}
        report["math_constants"] = consts
        gi = M.MathGlyphInfo
        n_ta = n_ic = 0
        ta = gi.MathTopAccentAttachment
        for g, rec in zip(ta.TopAccentCoverage.glyphs, ta.TopAccentAttachment):
            if self.cls[g] in ("replaced", "ssty") and bboxes[g] and self.src_bbox[g]:
                ob = self.src_bbox[g]
                nb = bboxes[g]
                d = int(round((nb[0] + nb[2]) / 2 - (ob[0] + ob[2]) / 2))
                if d:
                    rec.Value += d
                    n_ta += 1
        ic = gi.MathItalicsCorrectionInfo
        for g, rec in zip(ic.Coverage.glyphs, ic.ItalicsCorrection):
            if self.cls[g] in ("replaced", "ssty") and bboxes[g] and self.src_bbox[g]:
                d = int(round((bboxes[g][2] - glyphs[g][1]) - (self.src_bbox[g][2] - self.adv[g])))
                if d:
                    rec.Value = max(0, rec.Value + d)
                    n_ic += 1
        report["top_accent_shifted"] = n_ta
        report["italic_correction_adjusted"] = n_ic
        mv = M.MathVariants
        n_var = 0
        for cov, cons, vert in ((mv.VertGlyphCoverage, mv.VertGlyphConstruction, True),
                                (mv.HorizGlyphCoverage, mv.HorizGlyphConstruction, False)):
            if cov is None:
                continue
            for g, c in zip(cov.glyphs, cons):
                for r in c.MathGlyphVariantRecord:
                    ob = self.src_bbox[r.VariantGlyph]
                    nb = bboxes[r.VariantGlyph]
                    if not ob or not nb:
                        continue
                    oe = (ob[3] - ob[1]) if vert else (ob[2] - ob[0])
                    ne = (nb[3] - nb[1]) if vert else (nb[2] - nb[0])
                    if abs(oe - r.AdvanceMeasurement) <= 1 and int(round(ne)) != r.AdvanceMeasurement:
                        r.AdvanceMeasurement = int(round(ne))
                        n_var += 1
        report["variant_measurements_updated"] = n_var

        # -- report ----------------------------------------------------------------------------------------------
        cnt = collections.Counter(self.cls.values())
        st = collections.Counter(v["strength"] for v in info.values() if v.get("cls") == "thinned")
        report["glyphs"] = len(order)
        report["classes"] = dict(cnt)
        report["thinned_by_strength"] = {str(k): v for k, v in sorted(st.items(), reverse=True)}
        report["thinned_less_than_full"] = {g: v["strength"] for g, v in info.items() if v.get("cls") == "thinned" and v["strength"] < 1.0}
        report["rule_thickness"] = rule
        report["stem_targets"] = {"vertical stem (l)": [self.stem["Regular"], self.stem[WEIGHTS[weight]["upright"]]],
                                  "bar (minus, 71)": [71, round(law.new(71.0), 1)],
                                  "hyphen (78)": [78, round(law.new(78.0), 1)],
                                  "math stem (88)": [88, round(law.new(88.0), 1)]}
        OUT_DIR.mkdir(parents=True, exist_ok=True)
        out = OUT_DIR / f"{psname}.otf"
        font.save(out)
        self.log(f"{weight}: wrote {out} ({out.stat().st_size / 1024:.0f} kB)")
        return report


def write_ofl():
    src = SRC_MATH_OFL.read_text(encoding="utf-8")
    body = src[src.index("This Font Software is licensed"):]
    header = (
        "Copyright 2022 The Noto Project Authors (https://github.com/notofonts/math)\n"
        "Copyright 2022 The Noto Project Authors (https://github.com/notofonts/latin-greek-cyrillic)\n"
        "\n"
        "Bretton Woods Sans Math Light and Bretton Woods Sans Math ExtraLight are Modified Versions of Noto Sans\n"
        "Math Regular and Noto Sans (Light, ExtraLight and their italics), made in 2026 with build_light_math.py.\n"
        "They are not Noto fonts. Noto is a trademark of Google LLC.\n"
        "\n"
    )
    (HERE / "OFL.txt").write_text(header + body, encoding="utf-8")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--weights", nargs="+", default=list(WEIGHTS), choices=list(WEIGHTS))
    args = ap.parse_args(argv)
    t0 = time.time()
    b = Builder()
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    reports = {}
    for w in args.weights:
        glyphs, info = b.build_glyphs(w)
        rep = b.assemble(w, glyphs, info)
        rep["glyph_info"] = info
        reports[w] = rep
    write_ofl()
    summary = dict(
        source_math=str(SRC_MATH.relative_to(HERE)),
        text_stems={k: b.stem[k] for k in MASTERS["R"]},
        ssty_stem_ratio={str(k): round(v, 4) for k, v in b.ssty_ratio.items()},
        overlaps_removed=b.overlapped,
        replaced={g: m for g, m in b.match.items() if b.cls[g] == "replaced"},
        ssty={g: {k: (round(v, 2) if isinstance(v, float) else v) for k, v in m.items()} for g, m in b.ssty.items()},
        stretch_mode=b.mode,
        weights=reports,
    )
    (HERE / "build_report.json").write_text(json.dumps(summary, indent=1, sort_keys=True), encoding="utf-8")
    print(f"done in {time.time() - t0:.0f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
