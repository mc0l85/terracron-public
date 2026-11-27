"""WPC coded surface bulletin (CODSUS) -> fronts and pressure centres as
LAYER-API shapes and points, drawn with the conventional symbols.

Bulletin format (ASUS02 KWBC, high-resolution version): after "VALID MMDDHHZ",
records start with HIGHS / LOWS (pairs of pressure hPa + position) or a front
type (COLD, WARM, STNRY, OCFNT, TROF, ...) followed by positions; a record may
wrap onto following lines. A position is LLLOOOO (lat, west longitude, both
in tenths of a degree); the low-resolution ASUS01 uses LLOO / LLOOO whole
degrees. The frontal symbols go on the left of the direction the points are
listed in (checked against the lows each cold/warm front leaves from).
"""
import re
from datetime import datetime, timezone

import numpy as np

from .. import proj
from ._hazards_gis import xy_to_lonlat

FRONT_KINDS = ("COLD", "WARM", "STNRY", "OCFNT", "TROF", "DRYLN", "SQLN")
COLD, WARM, OCCL, TROF = "#1e5bff", "#ff2a2a", "#b04fe0", "#e08a2a"
PIP_EVERY = 26.0            # map-grid px between symbols
PIP_BASE, PIP_H, PIP_R = 9.0, 7.0, 4.2
LINE_W = 2


def _pos(tok):
    if len(tok) == 7:
        lat, lonw = int(tok[:3]) / 10, int(tok[3:]) / 10
    elif len(tok) in (4, 5):
        lat, lonw = int(tok[:2]), int(tok[2:])
    else:
        return None
    lon = (-lonw + 180.0) % 360.0 - 180.0
    return [round(lon, 2), lat]


def parse(text, now=None):
    """-> (valid datetime, [(kind, [[lon, lat], ...])], [(H|L, hPa, lon, lat)])."""
    now = now or datetime.now(timezone.utc)
    m = re.search(r"^VALID (\d\d)(\d\d)(\d\d)Z", text, re.M)
    if not m:
        raise ValueError("CODSUS: no VALID line")
    mon, day, hour = (int(g) for g in m.groups())
    year = now.year - (1 if mon > now.month + 6 else 0)        # December analysis read in January
    valid = datetime(year, mon, day, hour, tzinfo=timezone.utc)
    records, cur = [], None
    for line in text[m.end():].splitlines():
        toks = line.split()
        if not toks:
            continue
        if toks[0] in ("HIGHS", "LOWS") + FRONT_KINDS:
            cur = [toks[0], []]
            records.append(cur)
            toks = toks[1:]
        elif toks[0].startswith("$$") or not toks[0][0].isdigit() or cur is None:
            cur = None
            continue
        cur[1].extend(toks)
    fronts, centers = [], []
    for kind, toks in records:
        nums = [t for t in toks if t.isdigit()]
        if kind in ("HIGHS", "LOWS"):
            for p, loc in zip(nums[0::2], nums[1::2]):
                pos = _pos(loc)
                if pos:
                    centers.append((kind[0], int(p), pos[0], pos[1]))
        else:
            pts = [p for p in (_pos(t) for t in nums) if p]
            if len(pts) >= 2:
                fronts.append((kind, pts))
    return valid, fronts, centers


def _unwrapped_xy(coords):
    lon, lat = np.asarray(coords, float).T
    x, y = proj.lonlat_to_xy(lon, lat)
    dx = np.diff(x)
    x = x.copy()
    x[1:] -= np.cumsum(np.where(dx > proj.W / 2, proj.W, np.where(dx < -proj.W / 2, -proj.W, 0)))
    return x, y


def _ll(pts):
    lon, lat = xy_to_lonlat([p[0] for p in pts], [p[1] for p in pts])
    return [[round(float(a), 3), round(float(b), 3)] for a, b in zip(lon, lat)]


def _walk(x, y, every, first):
    """Stations along a polyline: (distance, point, unit tangent) every `every` px."""
    seg = np.hypot(np.diff(x), np.diff(y))
    cum = np.concatenate([[0.0], np.cumsum(seg)])
    out = []
    s = first
    while s < cum[-1]:
        i = min(int(np.searchsorted(cum, s, side="right")) - 1, len(seg) - 1)
        if seg[i] == 0:
            s += 1
            continue
        t = (s - cum[i]) / seg[i]
        p = np.array([x[i] + (x[i + 1] - x[i]) * t, y[i] + (y[i + 1] - y[i]) * t])
        tan = np.array([x[i + 1] - x[i], y[i + 1] - y[i]]) / seg[i]
        out.append((s, p, tan))
        s += every
    return out, cum[-1]


def _triangle(p, tan, side):
    n = np.array([tan[1], -tan[0]]) * side            # side=+1: left of travel (y axis points down)
    return [p - tan * PIP_BASE / 2, p + n * PIP_H, p + tan * PIP_BASE / 2]


def _semicircle(p, tan, side):
    n = np.array([tan[1], -tan[0]]) * side
    return [p + PIP_R * (np.cos(a) * tan + np.sin(a) * n) for a in np.linspace(0, np.pi, 9)]


def _pip(pts, color):
    return {"type": "poly", "coords": _ll(pts + [pts[0]]), "fill": color, "stroke": color, "width": 1}


def front_shapes(kind, coords):
    x, y = _unwrapped_xy(coords)
    shapes = []
    if kind == "STNRY":
        # alternating blue / red pieces, cold triangles on the left, warm bumps on the right
        stations, total = _walk(x, y, PIP_EVERY, 0.0)
        cuts = [s for s, _, _ in stations] + [total]
        seg = np.hypot(np.diff(x), np.diff(y))
        cum = np.concatenate([[0.0], np.cumsum(seg)])
        for k, (a, b) in enumerate(zip(cuts[:-1], cuts[1:])):
            inner = [i for i in range(len(x)) if a < cum[i] < b]
            pa = np.interp(a, cum, x), np.interp(a, cum, y)
            pb = np.interp(b, cum, x), np.interp(b, cum, y)
            piece = [pa] + [(x[i], y[i]) for i in inner] + [pb]
            color = COLD if k % 2 == 0 else WARM
            shapes.append({"type": "line", "coords": _ll(piece), "stroke": color, "width": LINE_W})
        for k, (s, p, tan) in enumerate(_walk(x, y, PIP_EVERY, PIP_EVERY / 2)[0]):
            shapes.append(_pip(_triangle(p, tan, 1), COLD) if k % 2 == 0 else _pip(_semicircle(p, tan, -1), WARM))
        return shapes
    ll = _ll(list(zip(x, y)))
    if kind in ("TROF", "DRYLN", "SQLN"):
        color = {"TROF": TROF, "DRYLN": "#c8a060", "SQLN": WARM}[kind]
        return [{"type": "line", "coords": ll, "stroke": color, "width": LINE_W, "dash": [7, 5]}]
    color = {"COLD": COLD, "WARM": WARM, "OCFNT": OCCL}[kind]
    shapes.append({"type": "line", "coords": ll, "stroke": color, "width": LINE_W})
    for k, (s, p, tan) in enumerate(_walk(x, y, PIP_EVERY, PIP_EVERY / 2)[0]):
        tri = kind == "COLD" or (kind == "OCFNT" and k % 2 == 0)
        shapes.append(_pip(_triangle(p, tan, 1) if tri else _semicircle(p, tan, 1), color))
    return shapes


def center_points(centers):
    return [{"lat": lat, "lon": lon, "r": 11, "label": hl, "color": COLD if hl == "H" else WARM,
             "stroke": "#ffffff", "hpa": p, "group": "surface"} for hl, p, lon, lat in centers]
