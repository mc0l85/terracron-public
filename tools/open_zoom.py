#!/usr/bin/env python3
"""Open regional zoom maps for TerraCron: one detailed map per zoom region, drawn
only from public-domain data, so they can be shared. The Oceanic style of the open
set shows them when a display zooms in.

Sources
  Natural Earth 1:10m vectors (public domain) - countries, borders, states and
    provinces, lakes, rivers, roads (US interstates numbered on shields), cities,
    sea names.
  Natural Earth cross-blended hypsometric tints, 10m (public domain) - land colour.
  NOAA ETOPO 2022, 60 arc-second surface elevation (public domain) - the relief
    shading and the ocean floor.

Regions: ZOOM_REGIONS in build_assets.py. Each map is 3600 px wide, Web Mercator,
cut to its region's viewport.

Output (in --out):
  zoom/<REGION>.webp       the finished map
  zoom/zooms.json          the viewport each map was drawn for (build_assets.py
                           places the map by it)

Usage: open_zoom.py [--fetch] [--cache DIR] [--out DIR] [--k 2] [--only NA,EU] [--jobs 4] [--label-floor] [--relief-hq]
  --fetch  download the source data into --cache first (about 650 MB on top of
           what open_basemap.py --fetch takes)
  --only   draw just these regions
  --label-floor, --relief-hq   as open_basemap.py (off by default; TERRACRON_LABEL_FLOOR=1 /
           TERRACRON_RELIEF_HQ=1 do the same). --relief-hq also takes <cache>/etopo15s.nc when present.
Needs: the same packages as open_basemap.py.
"""
import argparse
import io
import json
import math
import multiprocessing
import sys
import time
from pathlib import Path

import numpy as np
from PIL import Image
from scipy import ndimage
from shapely.geometry import box
from shapely.ops import unary_union, polylabel, linemerge
import shapely
import shapely.affinity

import open_basemap as ob
from open_basemap import fmt, esc, path_d, rank, INK
from build_assets import ZOOM_REGIONS
sys.path.insert(0, str(Path(__file__).absolute().parent.parent / "engine"))  # own path, not open_basemap's
from terracron_engine import net  # noqa: E402

Image.MAX_IMAGE_PIXELS = None

WIDTH = 3600
HYP_URL = "https://naciscdn.org/naturalearth/10m/raster/HYP_HR.zip"
ROAD = "#8a2f1f"
RIVER = "#2d6fc0"
SEA_INK, LAND_INK = "#0b1c33", "#161616"
SHIELD_BLUE, SHIELD_RED = "#1f4e9c", "#c8202f"
SHIELD_EVERY = 560                                 # px at 3600 wide between the shields of one route
POSTAL_COUNTRIES = {"USA", "CAN", "AUS"}          # states and provinces lettered by postal code
STATE_COUNTRIES = {"USA", "CAN", "AUS", "RUS", "BRA", "CHN", "IND", "MEX", "ARG", "KAZ"}


def merc_v(lat):
    lat = np.clip(np.asarray(lat, dtype=float), -85.0, 85.0)
    return 0.5 - np.log(np.tan(np.pi / 4 + np.radians(lat) / 2)) / (2 * np.pi)


class ZProj:
    """lon/lat (degrees) -> pixels of one zoom viewport at scale k. Longitudes run on
    from the left edge, so a viewport across 180 goes past +180 (see clip)."""
    def __init__(self, viewport, k):
        self.top, self.left, self.bottom, right = viewport
        self.span = (right - self.left) % 360 or 360
        self.v0 = float(merc_v(self.top))
        self.dv = float(merc_v(self.bottom)) - self.v0
        self.k, self.w = k, WIDTH * k
        self.h = round(WIDTH * self.dv / (self.span / 360)) * k       # same height build_assets gives a zoom image

    def x(self, lon):
        return (np.asarray(lon, dtype=float) - self.left) / self.span * self.w

    def y(self, lat):
        return (merc_v(lat) - self.v0) / self.dv * self.h

    def lon(self, lon):
        """a longitude as this viewport counts it"""
        return self.left + (lon - self.left) % 360

    def geom(self, g):
        return shapely.transform(g, lambda c: np.column_stack([self.x(c[:, 0]), self.y(c[:, 1])]))

    def clip(self, g, m=1.0):
        """the part of a geometry (degrees) inside the viewport plus a margin, with
        the piece beyond 180 moved round to follow on"""
        lo, hi, right = self.bottom - m, self.top + m, self.left + self.span + m
        x0, y0, x1, y1 = g.bounds
        if y1 < lo or y0 > hi or not ((x1 >= self.left - m and x0 <= right) or (right > 180 and x0 <= right - 360)):
            return None
        a = g.intersection(box(self.left - m, lo, min(right, 180), hi))
        if right > 180:
            b = shapely.affinity.translate(g.intersection(box(-180, lo, right - 360, hi)), xoff=360)
            if not b.is_empty:
                a = unary_union([a, b]) if not a.is_empty else b
        return None if a.is_empty else a

    def view(self, items):
        for g, r in items:
            c = self.clip(g)
            if c is not None:
                yield c, r


_DATA = {}


def layer(cache, name):
    if name not in _DATA:
        _DATA[name] = ob.read_shp(cache, name)
    return _DATA[name]


def hyp(cache):
    if "hyp" not in _DATA:
        _DATA["hyp"] = np.asarray(Image.open(cache / "hyp" / "HYP_HR" / "HYP_HR.tif").convert("RGB"))
    return _DATA["hyp"]


# ---------- relief raster ----------
def relief(cache, P, land_mask):
    """land: hypsometric tint x hillshade; ocean: depth colour x hillshade.
    Returns an RGB uint8 array (h, w, 3)."""
    t0 = time.time()
    z, lat, lon = ob.load_etopo(cache)
    tint = hyp(cache)
    N, M = z.shape
    d = 180.0 / N                                             # both grids: 60 arc-second cells, all longitudes
    if tint.shape[:2] != (N, M) or lat[0] > lat[-1]:
        raise RuntimeError("ETOPO and the hypsometric tints must be the same 60 arc-second grid, ETOPO south first")
    v = P.v0 + (np.arange(P.h) + 0.5) / P.h * P.dv
    lat_rows = np.degrees(np.arctan(np.sinh(np.pi * (1 - 2 * v))))
    lon_cols = P.left + (np.arange(P.w) + 0.5) / P.w * P.span
    fr = (90 - d / 2 - lat_rows) / d                          # rows counted from the north
    fc = (lon_cols - (-180 + d / 2)) / d
    r0, r1 = max(0, int(fr.min()) - 8), min(N, int(fr.max()) + 10)
    c0, c1 = int(math.floor(fc.min())) - 8, int(fc.max()) + 10
    cols = np.arange(c0, c1) % M
    e_src = np.asarray(z[N - r1:N - r0], dtype=np.float32)[::-1][:, cols]
    t_src = tint[r0:r1][:, cols].astype(np.float32)
    # the tints' flat sea colour must not bleed onto the coast: sea cells take the nearest land colour
    sea = e_src <= 0
    if sea.any() and not sea.all():
        idx = ndimage.distance_transform_edt(sea, return_distances=False, return_indices=True)
        t_src = t_src[idx[0], idx[1]]
    f = (P.span / P.w) / d                                    # source cells per pixel
    if f > 1:
        e_src = ndimage.gaussian_filter(e_src, 0.5 * f)
        t_src = ndimage.gaussian_filter(t_src, (0.5 * f, 0.5 * f, 0))
    rr, cc = np.meshgrid((fr - r0).astype(np.float32), (fc - c0).astype(np.float32), indexing="ij")
    e = ndimage.map_coordinates(e_src, [rr, cc], order=3 if f < 1 else 1, mode="nearest").astype(np.float32)
    land = np.stack([ndimage.map_coordinates(t_src[..., i], [rr, cc], order=1, mode="nearest") for i in range(3)], axis=-1)
    del rr, cc, e_src, t_src
    m_per_px = (2 * math.pi * 6371000.0 * (P.span / 360) / P.w) * np.cos(np.radians(lat_rows))[:, None]
    def shade(elev, exag, az=315.0, alt=45.0):
        gy, gx = np.gradient(elev * exag)
        gx, gy = gx / m_per_px, gy / m_per_px
        slope = np.arctan(np.hypot(gx, gy))
        aspect = np.arctan2(-gx, gy)
        a, zen = math.radians(az), math.radians(90 - alt)
        hs = math.cos(zen) * np.cos(slope) + math.sin(zen) * np.sin(slope) * np.cos(a - aspect)
        return hs / math.cos(zen)                                      # flat ground = 1.0
    # the world map exaggerates 9x and 12x at 360 degrees wide; a closer view needs less
    if ob.relief_hq() and (Path(cache) / "etopo15s.nc").exists():
        # --relief-hq: the shading from the 15 arc-second grid (the tints above stay on their 60 arc-second one)
        zf, latf, _ = ob.load_etopo(cache, zoom=True)
        e = ob.sample_elevation(zf, latf, lat_rows, lon_cols, P.span / P.w)
    land_hs = ob.shade_mix(shade, np.maximum(e, 0), max(2.0, 9.0 * P.span / 180))
    ocean_hs = ob.shade_mix(shade, np.minimum(e, 0), max(3.0, 12.0 * P.span / 180))
    dd = np.array([s[0] for s in ob.DEPTH_RAMP], dtype=float)[::-1]
    dc = np.array([s[1] for s in ob.DEPTH_RAMP], dtype=float)[::-1]
    depth = np.minimum(e, 0)
    ocean = np.stack([np.interp(depth, dd, dc[:, i]) for i in range(3)], axis=-1) * np.clip(1 + 0.42 * (ocean_hs - 1), 0.6, 1.3)[..., None]
    land = (land * 0.93 + 255 * 0.07) * np.clip(0.97 + 0.5 * (land_hs - 1), 0.5, 1.12)[..., None]     # lightened a little so names read
    out = np.clip(np.where(land_mask[..., None], land, ocean), 0, 255).astype(np.uint8)
    print(f"  relief {P.w}x{P.h} in {time.time() - t0:.0f} s", flush=True)
    return out


# ---------- one region ----------
def build_zoom(cache, out, zid, zname, viewport, K):
    t0 = time.time()
    P = ZProj(viewport, K)
    s = K                                   # px scale for sizes given at 3600 wide
    fl = ob.label_floor()                   # --label-floor (open_basemap.py): no name under the floor, crowded ones thinned
    F = (lambda z: max(z, ob.LABEL_FLOOR * s)) if fl else (lambda z: z)
    ppd = WIDTH / P.span                    # pixels per degree: how much detail fits
    canvas = box(0, 0, P.w, P.h)
    svg = []

    countries = list(P.view(layer(cache, "ne_10m_admin_0_countries")))
    land_px = shapely.make_valid(P.geom(unary_union([g for g, _ in countries]))) if countries else None
    land_mask = ob.raster_mask([land_px], P) if land_px is not None else np.zeros((P.h, P.w), bool)
    rel = relief(cache, P, land_mask)

    # rivers
    lakes = [(g, r) for g, r in P.view(layer(cache, "ne_10m_lakes")) if rank(r, "scalerank") <= (9 if ppd >= 40 else 6)]
    svg.append(f'<g fill="none" stroke="{RIVER}" stroke-linejoin="round" stroke-linecap="round">')
    for g, r in P.view(layer(cache, "ne_10m_rivers_lake_centerlines")):
        rk = rank(r, "scalerank")
        if rk <= (9 if ppd >= 40 else 6):
            svg.append(f'<path stroke-width="{(0.95 if rk <= 4 else 0.55) * s}" d="{path_d(P.geom(g))}"/>')
    svg.append("</g>")

    # roads: main highways heavier
    road_cut = 10 if ppd >= 40 else 7 if ppd >= 30 else 5
    minor, major, routes = [], [], {}
    for g, r in P.view(layer(cache, "ne_10m_roads")):
        kind = r.get("type") or ""
        if kind.startswith("Ferry") or kind == "Track" or rank(r, "scalerank") > road_cut:
            continue
        gp = P.geom(g)
        (major if kind in ("Major Highway", "Beltway", "Bypass") else minor).append(path_d(gp))
        num = (r.get("name") or "").strip()
        if r.get("sov_a3") == "USA" and r.get("level") == "Interstate" and num.isdigit():
            routes.setdefault(num, []).append(gp)
    svg.append(f'<g fill="none" stroke="{ROAD}" stroke-linejoin="round" stroke-linecap="round">')
    svg.append(f'<path stroke-width="{0.55 * s}" stroke-opacity="0.8" d="{" ".join(minor)}"/>')
    svg.append(f'<path stroke-width="{1.05 * s}" d="{" ".join(major)}"/></g>')

    # states, coast, borders
    svg.append(f'<g fill="none" stroke="{INK}" stroke-linejoin="round">')
    svg.append(f'<g stroke-width="{1.3 * s}">')
    for g, r in P.view(layer(cache, "ne_10m_admin_1_states_provinces_lines")):
        if r.get("ADM0_A3") in STATE_COUNTRIES:
            svg.append(f'<path d="{path_d(P.geom(g))}"/>')
    svg.append("</g>")
    if land_px is not None:
        svg.append(f'<path stroke="#222" stroke-width="{0.7 * s}" d="{path_d(land_px.boundary)}"/>')
    svg.append(f'<g stroke-width="{2.1 * s}">')
    for g, r in P.view(layer(cache, "ne_10m_admin_0_boundary_lines_land")):
        svg.append(f'<path d="{path_d(P.geom(g))}"/>')
    svg.append("</g></g>")
    # lakes go over the lines, so a border or state line that runs through a lake is not drawn across the water
    svg.append(f'<g fill="rgb{ob.LAKE}" stroke="#1a3d66" stroke-width="{0.4 * s}">')
    for g, r in lakes:
        svg.append(f'<path d="{path_d(P.geom(g))}"/>')
    svg.append("</g>")

    # ---------- names: placed in priority order; each takes its box so later ones avoid it ----------
    L = ob.Labels(P.w, P.h)
    def put_text(x, y, txt, fam, size, style="", spacing=0.0, anchor="start", fill=LAND_INK):
        weight = ' font-weight="bold"' if style == "bold" else ""
        ital = ' font-style="italic"' if style == "italic" else ""
        sp = f' letter-spacing="{fmt(spacing)}"' if spacing else ""
        svg.append(f'<text x="{fmt(x)}" y="{fmt(y)}" font-family="{fam}" font-size="{fmt(size)}"{weight}{ital}{sp} text-anchor="{anchor}" '
                   f'fill="{fill}" stroke="#ffffff" stroke-opacity="0.55" stroke-width="{fmt(size * 0.2)}" stroke-linejoin="round" paint-order="stroke">{esc(txt)}</text>')

    if fl and land_px is not None:
        shapely.prepare(land_px)

    def block(cx, cy, lines, fam, size, style="", spacing=0.0, fill=LAND_INK, lead=1.3, wet=False):
        """centred multi-line label; tries nearby spots; returns True if placed. With the floor a `wet`
        (sea) name whose box is on land past ob.SEA_LAND_TOL moves fully onto water within reach, or is left out"""
        if fl:
            size, spacing = F(size), spacing * F(size) / size
        w, h = max(ob.measure(l, fam, size, style, spacing) for l in lines), len(lines) * size * lead
        spots = [(0, dy) for dy in (0, size * 1.6, -size * 1.6, size * 3.2, -size * 3.2)]
        if fl and wet:
            spots += [o for o in ob.water_offsets(w, h, max(size * 0.5, 5 * s)) if o not in spots]
        for k_, (dx, dy) in enumerate(spots):
            bx = (cx + dx - w / 2, cy + dy - h / 2, cx + dx + w / 2, cy + dy + h / 2)
            if fl and wet and not ob.wet_ok(land_px, bx, k_ == 0, size, s):
                continue
            if L.free(bx, pad=max(2 * s, size * 0.45)):
                L.take(bx)
                for i, line in enumerate(lines):
                    put_text(cx + dx - (spacing / 2 if spacing else 0), cy + dy - h / 2 + (i + 0.78) * size * lead, line, fam, size, style, spacing, "middle", fill)
                return True
        return False

    def point_label(x, y, txt, fam, size, style="", fill=LAND_INK, gap=5.5):
        """a label beside a point: right, left, then the six other positions"""
        size = F(size)
        w, h, g = ob.measure(txt, fam, size, style), size * 1.0, gap * s
        for bx0, by0 in [(x + g, y - h * 0.55), (x - g - w, y - h * 0.55), (x + g * 0.7, y - g * 0.5 - h), (x + g * 0.7, y + g * 0.5),
                         (x - w / 2, y - g - h), (x - w / 2, y + g), (x - g * 0.7 - w, y - g * 0.5 - h), (x - g * 0.7 - w, y + g * 0.5)]:
            bx = (bx0, by0, bx0 + w, by0 + h)
            if L.free(bx, pad=1):
                L.take(bx)
                put_text(bx0, by0 + h * 0.8, txt, fam, size, style, fill=fill)
                return True
        return False

    def anchor(g):
        """(point, area in 3600-wide pixels) of the biggest piece of a polygon on the canvas"""
        vis = ob.polys_only(shapely.make_valid(P.geom(g)).intersection(canvas))
        pieces = [q for q in getattr(vis, "geoms", [vis]) if not q.is_empty]
        if not pieces:
            return None, 0.0
        big = max(pieces, key=lambda q: q.area)
        return polylabel(big, tolerance=3 * s), sum(q.area for q in pieces) / (s * s)

    # 1 state and province letters
    for g, r in P.view(layer(cache, "ne_10m_admin_1_states_provinces")):
        code = (r.get("postal") or "").strip()
        if r.get("adm0_a3") in POSTAL_COUNTRIES and code:
            pt, area = anchor(g)
            if pt is not None and area >= 38 ** 2:
                block(pt.x, pt.y, [code], "Liberation Sans", 20 * s, "bold", 5 * s)

    # 2 countries (not the one the view is of)
    whole = WIDTH * P.h / K
    for g, r in sorted(countries, key=lambda t: -t[0].area):
        pt, area = anchor(g)
        if pt is None or area < 34 ** 2 or area > 0.3 * whole:
            continue
        nm = (r.get("NAME") or "").upper()
        if area >= 300 ** 2:
            block(pt.x, pt.y, [nm], "Liberation Serif", 27 * s, "", 14 * s)
        elif area >= 120 ** 2:
            block(pt.x, pt.y, [nm], "Liberation Serif", 20 * s, "", 5.5 * s)
        else:
            block(pt.x, pt.y, [nm], "Liberation Sans", 14.5 * s, "", 1.1 * s)

    # 3 cities: capitals first, then by rank; dots are reserved too
    city_cut = 10 if ppd >= 50 else 8 if ppd >= 40 else 7 if ppd >= 30 else 6
    cities = []
    for g, r in layer(cache, "ne_10m_populated_places"):
        lat, lon = r.get("LATITUDE"), r.get("LONGITUDE")
        if lat is None or rank(r, "SCALERANK") > city_cut:
            continue
        x, y = float(P.x(P.lon(lon))), float(P.y(lat))
        if 0 <= x <= P.w and 0 <= y <= P.h:
            cities.append((x, y, r))
    order = {"Admin-0 capital": 0, "Admin-1 capital": 1}
    dots = []
    for x, y, r in sorted(cities, key=lambda t: (rank(t[2], "SCALERANK") + order.get(t[2].get("FEATURECLA"), 2), -(t[2].get("POP_MAX") or 0))):
        cap, rk = order.get(r.get("FEATURECLA"), 2), rank(r, "SCALERANK")
        nm = r.get("NAMEASCII") or r.get("NAME") or ""
        dot = (x - 3 * s, y - 3 * s, x + 3 * s, y + 3 * s)
        if not nm or not L.free(dot, pad=0):
            continue
        size = (17 if rk <= 1 else 15 if rk <= 3 else 13 if rk <= 6 else 11.5) * s      # 1080p shows the map at about half size
        fam = "Liberation Sans" if cap < 2 or rk <= 3 else "Liberation Sans Narrow"
        if point_label(x, y, nm.upper() if cap == 0 else nm, fam, size, "bold" if cap < 2 else ""):
            L.take(dot)
            dots.append(f'<circle cx="{fmt(x)}" cy="{fmt(y)}" r="{fmt((3.0 if cap < 2 else 2.4) * s)}" fill="{INK}" stroke="#fff" stroke-width="{0.4 * s}"/>')
    svg.extend(dots)

    # 4 interstate shields: main routes first (two digits; those ending 0 or 5 lead), spaced along each route
    a, b = 13 * s, 14 * s                    # half width and half height
    if fl:                                   # with the floor the shield grows with its number (14 -> 19.5 px)
        a, b = a * F(14 * s) / (14 * s), b * F(14 * s) / (14 * s)
    outline = (f"M{fmt(-a)},{fmt(-b)} Q0,{fmt(-b * 0.72)} {fmt(a)},{fmt(-b)} C{fmt(a * 1.12)},{fmt(-b * 0.2)} {fmt(a * 0.95)},{fmt(b * 0.45)} 0,{fmt(b)} "
               f"C{fmt(-a * 0.95)},{fmt(b * 0.45)} {fmt(-a * 1.12)},{fmt(-b * 0.2)} {fmt(-a)},{fmt(-b)} Z")
    svg.append(f'<defs><clipPath id="shield"><path d="{outline}"/></clipPath></defs>')
    shields = 0
    for num in sorted(routes, key=lambda n: (len(n), int(n) % 5 != 0, int(n))):
        if len(num) > 2 and ppd < 60:
            continue
        merged = unary_union(routes[num])
        if merged.geom_type == "MultiLineString":
            merged = linemerge(merged)
        for line in getattr(merged, "geoms", [merged]):
            if line.geom_type != "LineString" or line.length < 70 * s:
                continue
            n = max(1, round(line.length / (SHIELD_EVERY * s)))
            for i in range(n):
                for off in (0, 0.12, -0.12, 0.25, -0.25, 0.38, -0.38):
                    pt = line.interpolate((i + 0.5 + off) / n, normalized=True)
                    bx = (pt.x - a, pt.y - b, pt.x + a, pt.y + b)
                    if L.free(bx, pad=3 * s):
                        L.take(bx)
                        size = F((14 if len(num) < 3 else 10.5) * s)
                        svg.append(f'<g transform="translate({fmt(pt.x)},{fmt(pt.y)})"><path d="{outline}" fill="none" stroke="#10254a" stroke-width="{fmt(3.2 * s)}"/>'
                                   f'<g clip-path="url(#shield)"><rect x="{fmt(-a * 1.2)}" y="{fmt(-b)}" width="{fmt(a * 2.4)}" height="{fmt(b * 2)}" fill="{SHIELD_BLUE}"/>'
                                   f'<rect x="{fmt(-a * 1.2)}" y="{fmt(-b)}" width="{fmt(a * 2.4)}" height="{fmt(b * 0.52)}" fill="{SHIELD_RED}"/></g>'
                                   f'<path d="{outline}" fill="none" stroke="#ffffff" stroke-width="{fmt(1.5 * s)}"/>'
                                   f'<text x="0" y="{fmt(b * 0.52)}" font-family="Liberation Sans" font-weight="bold" font-size="{fmt(size)}" text-anchor="middle" fill="#ffffff">{num}</text></g>')
                        shields += 1
                        break

    # 5 seas, gulfs, bays and the larger lakes
    for g, r in sorted(P.view(layer(cache, "ne_10m_geography_marine_polys")), key=lambda t: rank(t[1], "scalerank")):
        nm = (r.get("name") or "").strip()
        pt, area = anchor(g)
        if not nm or pt is None or area < 60 ** 2:
            continue
        ocean = (r.get("featurecla") or "").lower() == "ocean"
        block(pt.x, pt.y, nm.upper().split() if ocean else [nm], "Liberation Serif", (14 if ocean else 9 if rank(r, "scalerank") <= 3 else 7.5) * s,
              "italic", (12 if ocean else 1) * s, SEA_INK, lead=1.9 if ocean else 1.3, wet=True)
    for g, r in sorted(lakes, key=lambda t: rank(t[1], "scalerank")):
        nm = (r.get("name") or "").strip()
        pt, area = anchor(g)
        if nm and pt is not None and area >= 22 ** 2:
            block(pt.x, pt.y, [nm], "Liberation Serif", 7.2 * s, "italic", 0.4 * s, "#0d3a78")

    import resvg_py
    head = f'<svg xmlns="http://www.w3.org/2000/svg" width="{P.w}" height="{P.h}" viewBox="0 0 {P.w} {P.h}">'
    png = resvg_py.svg_to_bytes(svg_string=head + "\n".join(svg) + "</svg>")
    im = Image.fromarray(rel).convert("RGBA")
    im.alpha_composite(Image.open(io.BytesIO(bytes(png))).convert("RGBA"))
    (out / "zoom").mkdir(parents=True, exist_ok=True)
    im.convert("RGB").resize((WIDTH, P.h // K), Image.LANCZOS).save(out / "zoom" / f"{zid}.webp", "WEBP", quality=90, method=6)
    print(f"{zid} {zname}: {len(dots)} cities, {shields} shields, {WIDTH}x{P.h // K}, {time.time() - t0:.0f} s", flush=True)
    return zid, {"name": zname, "url": f"{zid}.webp", "viewport": viewport}


def _job(a):
    return build_zoom(*a)


def fetch(cache):
    import urllib.request
    import zipfile
    ob.fetch(cache)
    if not (cache / "hyp" / "HYP_HR" / "HYP_HR.tif").exists():
        (cache / "hyp").mkdir(parents=True, exist_ok=True)
        z = cache / "hyp" / "HYP_HR.zip"
        print("fetching", HYP_URL, flush=True)
        req = urllib.request.Request(HYP_URL, headers={"User-Agent": net.user_agent()})
        with urllib.request.urlopen(req, timeout=600) as r, open(z, "wb") as f:
            while chunk := r.read(1 << 20):
                f.write(chunk)
        zipfile.ZipFile(z).extractall(cache / "hyp")
        z.unlink()


def main():
    here = Path(__file__).absolute().parent.parent
    ap = argparse.ArgumentParser()
    ap.add_argument("--fetch", action="store_true")
    ap.add_argument("--cache", type=Path, default=here / "build/cache/open")
    ap.add_argument("--out", type=Path, default=here / "build/open-basemap")
    ap.add_argument("--k", type=int, default=2)
    ap.add_argument("--only", default="")
    ap.add_argument("--jobs", type=int, default=4)
    ob.add_options(ap)
    a = ap.parse_args()
    ob.set_options(a)
    if a.fetch:
        fetch(a.cache)
    only = {x for x in a.only.split(",") if x}
    unknown = only - {zid for zid, _, _ in ZOOM_REGIONS}
    if unknown:
        raise SystemExit(f"unknown region(s): {sorted(unknown)}")
    jobs = [(a.cache, a.out, zid, zname, vp, a.k) for zid, zname, vp in ZOOM_REGIONS if not only or zid in only]
    with multiprocessing.Pool(min(a.jobs, len(jobs))) as pool:
        done = dict(pool.imap_unordered(_job, jobs))
    man = a.out / "zoom" / "zooms.json"
    zooms = json.loads(man.read_text())["zooms"] if man.exists() else {}
    zooms.update(done)
    man.write_text(json.dumps({"zooms": zooms}, indent=1))
    print("wrote", man, flush=True)


if __name__ == "__main__":
    main()
