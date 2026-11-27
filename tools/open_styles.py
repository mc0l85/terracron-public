#!/usr/bin/env python3
"""Two more open base-map styles for TerraCron ("Earth View" set), drawn only from
public-domain data like Oceanic (tools/open_basemap.py), with the same 13 regional
zoom maps (tools/open_zoom.py regions and viewports).

  topographical  Terrain map: hypsometric tint and hillshade from the land surface,
                 the ocean floor tinted by depth, lakes and rivers, a faint lat/long
                 grid, restrained borders and names, peaks with their height in feet,
                 an elevation key.  Zoom maps add the main highways and US interstate
                 shields.
  geopolitical   Political map: flat country colours (neighbours never alike; a
                 dependency takes its sovereign's colour; areas Natural Earth leaves
                 undecided are hatched grey), clear borders with the disputed lines
                 dashed as Natural Earth marks them, country names, capitals, no
                 time-zone banding. Zoom maps add the same faint highways and
                 interstate shields as the Topographical ones.

Labels (both styles)
  No text is smaller than MIN_TEXT: 9 px on a 1080p display, which shows the 3600 px
  canvas about 1664 px wide. On the world maps the order of priority is: ocean names,
  capitals (dot, then name), country names, sea names (inside their water, never over
  land). Geopolitical: every sovereign country is named: in full inside its shape, or
  by the short form Natural Earth gives, or its code, or, when too small for any, on a
  leader line to a free spot (open water first).

Sources (credit line: see CREDIT)
  Natural Earth 1:10m vectors (public domain) - countries, boundary lines with their
    status (international / disputed / line of control ...), states and provinces,
    lakes, rivers, roads, cities, sea names, ranges and peaks.
  NOAA ETOPO 2022, 60 arc-second surface elevation (public domain) - terrain and
    ocean floor.

Output (in --out, default build/open-basemap):
  <style>/relief.webp (topographical) or <style>/sea.webp (geopolitical), then
  <style>/<part>.webp and <style>/parts.json   the world map, parts a display can
                                               turn off, like Oceanic's
  <style>.png                                  the parts flattened, for looking at
  <style>-zoom/<REGION>.webp, <style>-zoom/zooms.json   the 13 regional maps

Usage: open_styles.py [--style topographical,geopolitical] [--world] [--zoom]
                      [--only NA,EU] [--k 2] [--jobs 2] [--cache DIR] [--out DIR] [--fetch]
Needs: the packages of open_basemap.py.
"""
import argparse
import io
import json
import math
import multiprocessing
import time
from collections import defaultdict
from pathlib import Path

import numpy as np
from PIL import Image
from scipy import ndimage
from shapely.geometry import box, Point
from shapely.ops import unary_union, polylabel, linemerge
import shapely

import open_basemap as ob
import open_zoom as oz
from open_basemap import fmt, esc, path_d, rank
from build_assets import ZOOM_REGIONS, W, H
from open_style_common import hillshade   # the one hillshade (tools/test_open_styles_topo_geopol.py calls it as st.hillshade)

Image.MAX_IMAGE_PIXELS = None

CREDIT = "Natural Earth; NOAA ETOPO 2022"
M_TO_FT = 3.28084
# The canvas is 3600 px wide and a 1080p display shows it about 1664 px wide, so 1 canvas px is
# 0.46 screen px. Nothing a viewer has to read may be smaller than 9 screen px = 19.5 canvas px.
MIN_TEXT = 19.5

# ---------------------------------------------------------------- palettes
# Land tint by elevation in feet (stops: feet, RGB), then the sea by depth in feet.
LAND_RAMP = [(-1000, (126, 166, 128)), (0, (158, 198, 150)), (500, (182, 212, 158)), (1000, (206, 224, 166)),
             (2000, (234, 232, 176)), (3500, (238, 214, 154)), (5000, (226, 190, 138)), (7500, (206, 164, 120)),
             (10000, (186, 142, 110)), (13000, (170, 140, 122)), (16500, (192, 182, 174)), (20000, (232, 230, 228)),
             (29000, (252, 252, 252))]
SEA_RAMP = [(0, (172, 218, 234)), (-600, (150, 202, 228)), (-3000, (112, 176, 220)), (-10000, (78, 144, 206)),
            (-16000, (58, 118, 192)), (-26000, (42, 90, 166)), (-36000, (30, 70, 140))]
ICE = (236, 242, 248)
LEGEND_LAND = [0, 1000, 3500, 7500, 13000, 20000]
LEGEND_SEA = [0, -600, -3000, -10000, -26000, -36000]

TOPO_LAKE, TOPO_LAKE_EDGE, TOPO_RIVER = (150, 202, 236), "#3f78ab", "#3f84c4"
TOPO_INK, TOPO_SOFT, TOPO_SEA_INK, TOPO_RELIEF_INK = "#2d2923", "#5e5446", "#0d2240", "#5a3b1f"
TOPO_BORDER = "#7a4a63"

GEO_SEA, GEO_SEA_LIGHT = (170, 204, 230), (206, 228, 244)
GEO_PALETTE = [(238, 214, 158), (184, 214, 158), (240, 180, 170), (204, 190, 226), (248, 236, 148),
               (160, 212, 194), (234, 188, 212), (246, 200, 150)]
GEO_NEUTRAL, GEO_HATCH = (228, 224, 216), "#8f8a80"
GEO_INK, GEO_SEA_INK, GEO_BORDER, GEO_DISPUTED = "#1f1b26", "#1c3d63", "#3a3340", "#a1245a"
GEO_LAKE_EDGE = "#6f93b5"
GEO_ROAD = "#a8553a"

POSTAL_COUNTRIES = oz.POSTAL_COUNTRIES
STATE_COUNTRIES = oz.STATE_COUNTRIES
SHIELD_EVERY = oz.SHIELD_EVERY
DISPUTED_CLASSES = ("Disputed", "Indefinite", "Line of control", "Indeterminant", "Unrecognized")

# ----------------------------------------------------------- parts of the world maps
# (id, label, blend, [drawing groups], bottom to top; the first is the base image)
TOPO_PARTS = [("relief", "Terrain & ocean floor", "normal", []), ("grid", "Latitude & longitude grid", "normal", ["grid"]),
              ("water", "Lakes & rivers", "normal", ["rivers", "lakes"]), ("states", "State & province lines", "normal", ["states"]),
              ("borders", "Borders & coastlines", "normal", ["coast", "borders"]), ("lines", "Equator, tropics & polar circles", "normal", ["lines"]),
              ("waternames", "Ocean & sea names", "normal", ["waternames"]), ("countrynames", "Country names", "normal", ["countrynames"]),
              ("features", "Ranges, peaks & islands", "normal", ["features"]), ("cities", "Cities", "normal", ["cities"]),
              ("legend", "Elevation key", "normal", ["legend"])]
GEO_PARTS = [("sea", "Sea", "normal", []), ("fills", "Country colours", "normal", ["fills"]),
             ("water", "Lakes", "normal", ["lakes"]), ("states", "State & province lines", "normal", ["states"]),
             ("borders", "Borders & coastlines", "normal", ["coast", "borders"]), ("waternames", "Ocean & sea names", "normal", ["waternames"]),
             ("countrynames", "Country names", "normal", ["countrynames"]), ("cities", "Capitals", "normal", ["cities"])]
# zoom maps are one flat image: groups in drawing order
TOPO_ZOOM_ORDER = ["rivers", "roads", "states", "coast", "borders", "lakes", "features", "waternames", "countrynames", "stateletters",
                   "cities", "shields"]
GEO_ZOOM_ORDER = ["fills", "lakes", "roads", "states", "coast", "borders", "waternames", "countrynames", "stateletters", "cities", "shields"]


# ---------------------------------------------------------------- projections
class WorldP(ob.Proj):
    """the world canvas (3600 x 2066 at k = 1), with the same view() as a zoom viewport"""
    is_zoom = False

    def __init__(self, k):
        super().__init__(k)
        self.ppd = W / 360.0
        self.frame = box(-180, max(ob.LAT_BOTTOM - 2, -85), 180, min(ob.LAT_TOP + 2, 85))
        self.canvas = box(0, 0, self.w, self.h)
        self.span = 360.0

    def lon(self, lon):
        return lon

    def view(self, items):
        for g, r in items:
            c = g.intersection(self.frame)
            if not c.is_empty:
                yield c, r

    def grid(self):
        """(latitude of each row, longitude of each column, metres per pixel of each row, degrees per pixel)"""
        rows = np.arange(self.h) + 0.5
        v = ob.V_TOP + rows / self.h * ob.V_SPAN
        lat = np.degrees(np.arctan(np.sinh(np.pi * (1 - 2 * v))))
        lon = -180 + (np.arange(self.w) + 0.5) / self.w * 360.0
        return lat, lon, (2 * math.pi * 6371000.0 / self.w) * np.cos(np.radians(lat)), 360.0 / self.w

    def exaggeration(self):
        return 9.0, 12.0


class ZoomP(oz.ZProj):
    is_zoom = True

    def __init__(self, viewport, k):
        super().__init__(viewport, k)
        self.ppd = oz.WIDTH / self.span
        self.canvas = box(0, 0, self.w, self.h)

    def grid(self):
        v = self.v0 + (np.arange(self.h) + 0.5) / self.h * self.dv
        lat = np.degrees(np.arctan(np.sinh(np.pi * (1 - 2 * v))))
        lon = self.left + (np.arange(self.w) + 0.5) / self.w * self.span
        return lat, lon, (2 * math.pi * 6371000.0 * (self.span / 360) / self.w) * np.cos(np.radians(lat)), self.span / self.w

    def exaggeration(self):
        return max(4.0, 9.0 * self.span / 120), max(3.0, 12.0 * self.span / 180)


# ---------------------------------------------------------------- terrain
def elevation(cache, lat_rows, lon_cols, deg_per_px, zoom=False):
    """ETOPO 2022 surface elevation in metres at every (row, column) of a map grid (a regional map with
    --relief-hq: the 15 arc-second grid when cached, see ob.load_etopo)"""
    z, lat, lon = ob.load_etopo(cache, zoom=zoom)
    N, M = z.shape
    d = 180.0 / N                                             # 60 arc-second cells, all longitudes
    if lat[0] > lat[-1]:
        raise RuntimeError("ETOPO must be south first")
    fr = (90 - d / 2 - lat_rows) / d                          # rows counted from the north
    fc = (lon_cols - (-180 + d / 2)) / d
    r0, r1 = max(0, int(fr.min()) - 8), min(N, int(fr.max()) + 10)
    c0, c1 = int(math.floor(fc.min())) - 8, int(fc.max()) + 10
    cols = np.arange(c0, c1) % M
    src = np.asarray(z[N - r1:N - r0], dtype=np.float32)[::-1][:, cols]
    f = deg_per_px / d                                        # source cells per pixel
    if f > 1:
        src = ndimage.gaussian_filter(src, 0.5 * f)
    rr, cc = np.meshgrid((fr - r0).astype(np.float32), (fc - c0).astype(np.float32), indexing="ij")
    e = ndimage.map_coordinates(src, [rr, cc], order=3 if f < 1 else 1, mode="nearest").astype(np.float32)
    return e



def ramp_rgb(values_ft, ramp):
    """colour at each elevation (feet) from a ramp of (feet, RGB) stops"""
    stops = sorted(ramp)
    xs = np.array([x for x, _ in stops], dtype=float)
    cs = np.array([c for _, c in stops], dtype=float)
    return np.stack([np.interp(values_ft, xs, cs[:, i]) for i in range(3)], axis=-1)


def topo_relief(cache, P, land_mask, ice_mask=None):
    """hypsometric tint x hillshade on land, depth tint x hillshade at sea (uint8 RGB)"""
    t0 = time.time()
    lat, lon, m_per_px, dpp = P.grid()
    e = elevation(cache, lat, lon, dpp, zoom=P.is_zoom)
    m_per_px = m_per_px[:, None]
    ex_land, ex_sea = P.exaggeration()
    if ob.relief_hq():                                         # --relief-hq: multi-azimuth
        land_hs = ob.shade_mix(hillshade, np.maximum(e, 0), ex_land, m_per_px)
        sea_hs = ob.shade_mix(hillshade, np.minimum(e, 0), ex_sea, m_per_px)
    else:
        land_hs = hillshade(np.maximum(e, 0), ex_land, m_per_px)
        sea_hs = hillshade(np.minimum(e, 0), ex_sea, m_per_px)
    ft = e * M_TO_FT
    land = ramp_rgb(ft, LAND_RAMP) * np.clip(0.96 + 0.62 * (land_hs - 1), 0.5, 1.12)[..., None]
    if ice_mask is not None:                                   # ice sheets: the tint fades to white-blue with height
        w = (np.clip((ft - 600) / 3000.0, 0, 1) * ice_mask)[..., None]
        land = land * (1 - w * 0.9) + np.array(ICE, dtype=float) * np.clip(0.97 + 0.5 * (land_hs - 1), 0.7, 1.05)[..., None] * (w * 0.9)
    sea = ramp_rgb(np.minimum(ft, 0), SEA_RAMP) * np.clip(1 + 0.4 * (sea_hs - 1), 0.62, 1.25)[..., None]
    out = np.clip(np.where(land_mask[..., None], land, sea), 0, 255).astype(np.uint8)
    print(f"  terrain {P.w}x{P.h} in {time.time() - t0:.0f} s", flush=True)
    return out


def sea_base(P, land_mask):
    """flat sea colour that lightens toward the coast (uint8 RGB). On the world map the land
    wraps round the date line, so the distance to the coast does too (no step at 180 degrees)."""
    pad = 0 if P.is_zoom else min(land_mask.shape[1] // 2, int(240 * P.k))     # the glow dies out well inside 8 x 30 px
    if pad:
        land_mask = np.concatenate([land_mask[:, -pad:], land_mask, land_mask[:, :pad]], axis=1)
    lab, n = ndimage.label(land_mask)                         # no glow round specks of land: it reads as blotches
    if n:
        size = ndimage.sum(land_mask, lab, index=np.arange(1, n + 1))
        land_mask = np.isin(lab, 1 + np.nonzero(size >= (14 * P.k) ** 2)[0])
    dist = ndimage.distance_transform_edt(~land_mask)
    if pad:
        dist = dist[:, pad:-pad]
    glow = (np.exp(-dist / (9.0 * P.k)) * 0.75 + np.exp(-dist / (30.0 * P.k)) * 0.25)[..., None]
    a, b = np.array(GEO_SEA, dtype=float), np.array(GEO_SEA_LIGHT, dtype=float)
    return np.clip(a + (b - a) * glow, 0, 255).astype(np.uint8)


# ---------------------------------------------------------------- political colours
def colour_political(countries):
    """country index -> RGB.  A sovereign and its dependencies share a colour; touching
    sovereigns never do (DSATUR over the touching graph, the least used colour among the
    free ones, so islands vary); areas Natural Earth calls indeterminate are neutral."""
    from shapely.strtree import STRtree
    geoms = [g for g, r in countries]
    key = []
    for g, r in countries:
        key.append(None if r.get("TYPE") == "Indeterminate" else (r.get("SOV_A3") or r.get("ADM0_A3")))
    groups = defaultdict(list)
    for i, k in enumerate(key):
        if k is not None:
            groups[k].append(i)
    tree = STRtree(geoms)
    adj = defaultdict(set)
    for k, idx in groups.items():
        for i in idx:
            for j in tree.query(geoms[i].buffer(0.05), predicate="intersects"):
                kj = key[j]
                if kj is not None and kj != k:
                    adj[k].add(kj)
                    adj[kj].add(k)
    colour, used = {}, [0] * len(GEO_PALETTE)
    todo = set(groups)
    while todo:
        k = max(todo, key=lambda k: (len({colour[n] for n in adj[k] if n in colour}), len(adj[k]), sum(geoms[i].area for i in groups[k])))
        taken = {colour[n] for n in adj[k] if n in colour}
        free = [c for c in range(len(GEO_PALETTE)) if c not in taken]
        if not free:
            raise RuntimeError(f"the palette is too small for {k}")
        colour[k] = min(free, key=lambda c: (used[c], c))
        used[colour[k]] += 1
        todo.discard(k)
    clashes = [(k, n) for k in adj for n in adj[k] if k < n and colour[k] == colour[n]]
    return [GEO_NEUTRAL if key[i] is None else GEO_PALETTE[colour[key[i]]] for i in range(len(countries))], clashes, len(set(colour.values()))


_POLITICAL = {}


def political_colours(cache):
    """NE_ID -> RGB over all countries (not just those in view), so the world map and every
    regional map colour a country alike"""
    if "c" not in _POLITICAL:
        allc = oz.layer(cache, "ne_10m_admin_0_countries")
        cols, clashes, n = colour_political(allc)
        if clashes:
            raise RuntimeError(f"neighbours with the same colour: {clashes}")
        _POLITICAL["c"] = ({r["NE_ID"]: c for (g, r), c in zip(allc, cols)}, n)
    return _POLITICAL["c"]


# ---------------------------------------------------------------- label pen
def T(size):
    """a font size (3600 px wide units) raised to the smallest a viewer can read"""
    return max(size, MIN_TEXT)


class Pen:
    """label placement on one map: collision check (ob.Labels), text with a halo, into the
    drawing groups of `sink`. No text is ever drawn under MIN_TEXT. With `land` (pixels) set,
    in_water() tells whether a box clears the land."""
    def __init__(self, P, sink, halo=("#ffffff", 0.55), land=None):
        self.P, self.sink, self.s, self.halo = P, sink, P.k, halo
        self.L = ob.Labels(P.w, P.h)
        self.log = []                                          # every text drawn: (group, text, x, y, size, anchor, family, style, spacing)
        self.D = ob.Labels(P.w, P.h)                           # capital dots and name spots not yet drawn: a country name avoids them if it can
        self.slotmap = {}                                      # capital record -> the spot held back for its name
        self.land = land
        if land is not None:
            shapely.prepare(land)

    def floor(self, size):
        return max(size, MIN_TEXT * self.s)

    def in_water(self, bx, shrink=0.08):
        """True when the glyph part of a box (its top and bottom margins left out) touches no land"""
        if self.land is None:
            return True
        x0, y0, x1, y1 = bx
        m = (y1 - y0) * shrink
        return not shapely.intersects(self.land, box(x0, y0 + m, x1, y1 - m))

    def text(self, grp, x, y, txt, fam, size, style="", spacing=0.0, anchor="start", fill="#111", halo=True):
        size = self.floor(size)
        self.log.append((grp, txt, x, y, size, anchor, fam, style, spacing))
        weight = ' font-weight="bold"' if style == "bold" else ""
        ital = ' font-style="italic"' if style == "italic" else ""
        sp = f' letter-spacing="{fmt(spacing)}"' if spacing else ""
        hl = (f' stroke="{self.halo[0]}" stroke-opacity="{self.halo[1]}" stroke-width="{fmt(size * 0.2)}" '
              f'stroke-linejoin="round" paint-order="stroke"') if halo else ""
        self.sink[grp].append(f'<text x="{fmt(x)}" y="{fmt(y)}" font-family="{fam}" font-size="{fmt(size)}"{weight}{ital}{sp} '
                              f'text-anchor="{anchor}" fill="{fill}"{hl}>{esc(txt)}</text>')

    def block(self, grp, cx, cy, lines, fam, size, style="", spacing=0.0, fill="#111", lead=1.3, nudge=True, force=False, halo=True, wet=False):
        """centred multi-line label; tries nearby spots; True if placed. With --label-floor (ob.label_floor) a
        `wet` (ocean) name is not forced: on land past ob.SEA_LAND_TOL it moves fully onto water within reach, or is left out"""
        size, spacing = self.floor(size), spacing * self.floor(size) / size
        w = max(ob.measure(l, fam, size, style, spacing) for l in lines)
        h = len(lines) * size * lead
        wet = wet and ob.label_floor() and self.land is not None
        spots = [(0, dy) for dy in ((0, size * 1.6, -size * 1.6, size * 3.2, -size * 3.2) if nudge else (0,))]
        if wet:
            force = False
            spots += [o for o in ob.water_offsets(w, h, max(size * 0.5, 5 * self.s)) if o not in spots]
        for k, (dx, dy) in enumerate(spots):
            bx = (cx + dx - w / 2, cy + dy - h / 2, cx + dx + w / 2, cy + dy + h / 2)
            if wet and not ob.wet_ok(self.land, bx, k == 0, size, self.s):
                continue
            if force or self.L.free(bx, pad=max(2 * self.s, size * 0.45)):
                self.L.take(bx)
                for i, line in enumerate(lines):
                    self.text(grp, cx + dx - (spacing / 2 if spacing else 0), cy + dy - h / 2 + (i + 0.78) * size * lead, line, fam, size, style,
                              spacing, "middle", fill, halo)
                return True
        return False

    def slots(self, x, y, w, h, gap=5.5, wide=False):
        """the places for a label of w x h beside a point, best first: right, left, then the six other positions
        (wide: and a second ring a little further out). Yields (x0, y0)."""
        g = gap * self.s
        near = [(x + g, y - h * 0.55), (x - g - w, y - h * 0.55), (x + g * 0.7, y - g * 0.5 - h), (x + g * 0.7, y + g * 0.5),
                (x - w / 2, y - g - h), (x - w / 2, y + g), (x - g * 0.7 - w, y - g * 0.5 - h), (x - g * 0.7 - w, y + g * 0.5)]
        if wide:
            g2 = g * 2.1
            near += [(x + g2, y - h * 0.55), (x - g2 - w, y - h * 0.55), (x - w / 2, y - g2 - h), (x - w / 2, y + g2),
                     (x + g * 1.2, y - g2 * 0.8 - h), (x + g * 1.2, y + g2 * 0.8), (x - g * 1.2 - w, y - g2 * 0.8 - h), (x - g * 1.2 - w, y + g2 * 0.8)]
        return near

    def point_label(self, grp, x, y, txt, fam, size, style="", fill="#111", gap=5.5, halo=True, water=False, wide=False, first=None):
        """a label beside a point: right, left, then the six other positions (water: only where it clears the land);
        `first`: a spot to try before those"""
        size = self.floor(size)
        w, h = ob.measure(txt, fam, size, style), size * 1.0
        for bx0, by0 in ([first] if first else []) + self.slots(x, y, w, h, gap, wide):
            bx = (bx0, by0, bx0 + w, by0 + h)
            if self.L.free(bx, pad=1) and (not water or self.in_water(bx)):
                self.L.take(bx)
                self.text(grp, bx0, by0 + h * 0.8, txt, fam, size, style, fill=fill, halo=halo)
                return True
        return False

    def fit(self, grp, poly, txt, fam, sizes, spacing, style="", fill="#111", min_fill=0.8, spill=False, scan=None):
        """a country name inside its own shape: the first of `sizes` (descending) whose
        box lies at least min_fill inside the polygon and is free; with spill, the
        smallest size may overhang. Without `scan`, offsets from the label point are tried nearest first."""
        pt = polylabel(poly, tolerance=3 * self.s)
        simple = poly.simplify(0.5 * self.s, preserve_topology=True)
        shapely.prepare(simple)
        sizes = sorted({round(self.floor(z), 2) for z in sizes}, reverse=True)
        for avoid_dots in ((True, False) if scan is None else (False,)):
            for i, size in enumerate(sizes):
                sp = spacing(size)
                w, h = ob.measure(txt, fam, size, style, sp), size * 0.8
                offs = scan
                if offs is None:
                    sx, sy = max(size * 0.5, w * 0.12), size * 0.5
                    offs = sorted(((a * sx, b * sy) for a in range(-7, 8) for b in range(-4, 5)), key=lambda t: (t[0] / max(w, 1)) ** 2 + (t[1] / size) ** 2)
                for dx, dy in offs:
                    bx = (pt.x + dx - w / 2, pt.y + dy - h / 2, pt.x + dx + w / 2, pt.y + dy + h / 2)
                    if not self.L.free(bx, pad=max(2 * self.s, size * 0.3)) or (avoid_dots and not self.D.free(bx, pad=1)):
                        continue
                    b = box(*bx)
                    if not (shapely.contains(simple, b) or (min_fill < 1 and simple.intersection(b).area / (w * h) >= min_fill)
                            or (spill and i == len(sizes) - 1)):
                        continue
                    self.L.take(bx)
                    self.text(grp, pt.x + dx - sp / 2, pt.y + dy + 0.36 * size, txt, fam, size, style, sp, "middle", fill)           # capitals centred on the box
                    return True
        return False

    def sea(self, water, txt, fam, size, style, spacing_em, fill, min_in=(0.85, 0.5), reach=(5.0, 6.0), dry=False, flex=True):
        """a water name inside its sea (pixel geometry), clear of land and of every label placed so far;
        nearest the sea's middle first; dry: a lake, which the country shapes include, so no land test.
        A name too long for its sea is tried again with tighter letters, then on two lines. True if placed."""
        size = self.floor(size)
        words = txt.split()
        variants = [([txt], spacing_em)]
        if flex:
            variants.append(([txt], 0.02))
            if len(words) > 1:
                mid = min(range(1, len(words)), key=lambda i: abs(len(" ".join(words[:i])) - len(" ".join(words[i:]))))
                variants.append(([" ".join(words[:mid]), " ".join(words[mid:])], 0.02))
        pieces = [q for q in getattr(water, "geoms", [water]) if q.geom_type == "Polygon" and not q.is_empty]
        for lines, em in variants:
            spacing = em * size
            w = max(ob.measure(l, fam, size, style, spacing) for l in lines)
            h = size * 1.0 * len(lines) + (size * 0.25 if len(lines) > 1 else 0)
            for q in sorted(pieces, key=lambda q: -q.area):
                qs = q.simplify(0.5 * self.s, preserve_topology=True)
                shapely.prepare(qs)
                pt = polylabel(qs, tolerance=3 * self.s)
                step = max(size * 0.5, 5 * self.s)
                nx, ny = int(reach[0] * w / step) + 1, int(reach[1] * h / step) + 1
                cands = sorted(((i * step, j * step) for i in range(-nx, nx + 1) for j in range(-ny, ny + 1)), key=lambda t: (t[0] / max(w, 1)) ** 2 + (t[1] / max(h, 1)) ** 2)
                for need in min_in:
                    for dx, dy in cands:
                        bx = (pt.x + dx - w / 2, pt.y + dy - h / 2, pt.x + dx + w / 2, pt.y + dy + h / 2)
                        if not self.L.free(bx, pad=max(2 * self.s, size * 0.3)) or not (dry or self.in_water(bx)):
                            continue
                        b = box(*bx)
                        if shapely.contains(qs, b) or qs.intersection(b).area >= need * w * h:
                            self.L.take(bx)
                            for i, line in enumerate(lines):
                                self.text("waternames", pt.x + dx - spacing / 2, pt.y + dy - h / 2 + size * (0.5 + 1.2 * i + 0.36), line, fam, size, style, spacing, "middle", fill, halo=False)
                            return True
        return False

    def leader_plan(self, pt, txt, fam, size, style, prefer_water=True, land_ok=True, cross_ok=False):
        """the nearest free spot for a name joined to `pt` by a straight line, water first:
        (cost, ...) or None. The line may not run through another label, dot or line (unless cross_ok)."""
        size = self.floor(size)
        w, h = ob.measure(txt, fam, size, style, 0.0), size * 1.0
        s, best = self.s, None
        for r in (22, 34, 50, 70, 95, 125, 165, 215, 280, 360, 460, 600, 800):
            d = r * s
            if best and d > best[0]:
                break
            for deg in range(0, 360, 10):
                c, sn = math.cos(math.radians(deg)), math.sin(math.radians(deg))
                hw, hh = w / 2, h / 2
                t = min(hw / abs(c) if abs(c) > 1e-6 else 1e9, hh / abs(sn) if abs(sn) > 1e-6 else 1e9)
                cx, cy = pt.x + c * (d + t), pt.y + sn * (d + t)
                bx = (cx - hw, cy - hh, cx + hw, cy + hh)
                if not self.L.free(bx, pad=max(2 * s, size * 0.25)):
                    continue
                wet = self.in_water(bx)
                if not (wet or land_ok):
                    continue
                cost = d + (0 if not prefer_water or wet else 140 * s)
                if best and cost >= best[0]:
                    continue
                if not cross_ok and any(not self.L.free((pt.x + c * k * 3 * s - 0.8 * s, pt.y + sn * k * 3 * s - 0.8 * s, pt.x + c * k * 3 * s + 0.8 * s, pt.y + sn * k * 3 * s + 0.8 * s), pad=0)
                                        for k in range(3, int(d / (3 * s)))):
                    continue
                best = (cost, d, c, sn, cx, cy, bx, size)
        return best

    def leader_put(self, pt, txt, fam, style, fill, plan, grp="countrynames", dot=True):
        """draw a planned leader name: the line from `pt`, the name at its end"""
        _, d, c, sn, cx, cy, bx, size = plan
        s = self.s
        self.L.take(bx)
        x1, y1 = pt.x + c * d, pt.y + sn * d
        for k in range(2, int(d / (3 * s)) + 1):                       # reserve the line so nothing is placed across it
            self.L.take((pt.x + c * k * 3 * s - 0.8 * s, pt.y + sn * k * 3 * s - 0.8 * s, pt.x + c * k * 3 * s + 0.8 * s, pt.y + sn * k * 3 * s + 0.8 * s))
        self.sink[grp].append(f'<line x1="{fmt(pt.x)}" y1="{fmt(pt.y)}" x2="{fmt(x1)}" y2="{fmt(y1)}" stroke="{fill}" stroke-width="{fmt(0.9 * s)}" stroke-opacity="0.8"/>'
                              + (f'<circle cx="{fmt(pt.x)}" cy="{fmt(pt.y)}" r="{fmt(1.6 * s)}" fill="{fill}"/>' if dot else ""))
        self.text(grp, cx, cy + 0.36 * size, txt, fam, size, style, 0.0, "middle", fill)


def anchor(P, g):
    """(label point, area in 3600-wide pixels, biggest piece) of a degree geometry on the canvas"""
    vis = ob.polys_only(shapely.make_valid(P.geom(g)).intersection(P.canvas))
    pieces = [q for q in getattr(vis, "geoms", [vis]) if not q.is_empty]
    if not pieces:
        return None, 0.0, None
    big = max(pieces, key=lambda q: q.area)
    return polylabel(big, tolerance=3 * P.k), sum(q.area for q in pieces) / (P.k * P.k), big


# ---------------------------------------------------------------- shared drawing
def lakes_of(P, cache):
    cut = 9 if P.ppd >= 40 else 6
    return [(g, r) for g, r in P.view(oz.layer(cache, "ne_10m_lakes")) if rank(r, "scalerank") <= cut]


def draw_lakes(P, sink, lakes, fill, edge):
    s = P.k
    sink["lakes"].append(f'<g fill="rgb{fill}" stroke="{edge}" stroke-width="{0.5 * s}" stroke-linejoin="round">')
    for g, r in lakes:
        sink["lakes"].append(f'<path d="{path_d(P.geom(g))}"/>')
    sink["lakes"].append("</g>")


def border_lines(P, cache):
    """(solid, dashed, dotted) boundary geometries in pixels, as Natural Earth marks them.
    Solid: international boundaries.  Dashed: disputed, indefinite, line of control,
    indeterminate frontier, unrecognized.  Dotted: lease and overlay limits and the water
    indicators, which only continue a border over a lake or river."""
    solid, dashed, dotted = [], [], []
    for g, r in P.view(oz.layer(cache, "ne_10m_admin_0_boundary_lines_land")):
        cls = r.get("FEATURECLA") or ""
        gp = P.geom(g)
        if any(cls.startswith(c) for c in DISPUTED_CLASSES):
            dashed.append(gp)
        elif r.get("TYPE") == "Water Indicator" or cls.startswith(("Overlay", "Lease")):
            dotted.append(gp)
        else:
            solid.append(gp)
    return solid, dashed, dotted


def coast_path(P, land_px):
    """the coast, without the stretches that only lie on the map edge (the date line cut
    and the frame), so no line shows where the map wraps"""
    b = land_px.boundary
    s = P.k
    edge = unary_union([box(-5, -5, 1.5 * s, P.h + 5), box(P.w - 1.5 * s, -5, P.w + 5, P.h + 5),
                        box(-5, -5, P.w + 5, 0.5 * s), box(-5, P.h - 0.5 * s, P.w + 5, P.h + 5)]) if not P.is_zoom else None
    return b.difference(edge) if edge is not None else b


def draw_borders(P, sink, cache, land_px, style):
    s, z = P.k, P.is_zoom
    solid, dashed, dotted = border_lines(P, cache)
    if style == "topo":
        coast = f'stroke="#3d3a33" stroke-width="{(0.7 if not z else 0.9) * s}"'
        ink, wid = TOPO_BORDER, (1.1 if not z else 1.9) * s
        dash_solid = f'stroke-dasharray="{6 * s} {2 * s} {1.2 * s} {2 * s}"'
        dash_disp, dash_dot = f'stroke-dasharray="{3 * s} {3 * s}"', f'stroke-dasharray="{1 * s} {3 * s}"'
        dcol = TOPO_BORDER
    else:
        coast = f'stroke="#56627a" stroke-width="{(0.8 if not z else 1.0) * s}"'
        ink, wid = GEO_BORDER, (1.5 if not z else 2.4) * s
        dash_solid = ""
        dash_disp, dash_dot = f'stroke-dasharray="{5 * s} {3 * s}"', f'stroke-dasharray="{1.2 * s} {3 * s}"'
        dcol = GEO_DISPUTED
    sink["coast"].append(f'<path fill="none" {coast} stroke-linejoin="round" d="{path_d(coast_path(P, land_px))}"/>')
    sink["borders"].append(f'<g fill="none" stroke-linejoin="round" stroke-linecap="butt">')
    sink["borders"].append(f'<path stroke="{ink}" stroke-width="{wid}" {dash_solid} d="{path_d(unary_union(solid) if solid else shapely.GeometryCollection())}"/>')
    if dashed:
        sink["borders"].append(f'<path stroke="{dcol}" stroke-width="{wid * 1.05}" {dash_disp} d="{path_d(unary_union(dashed))}"/>')
    if dotted:
        sink["borders"].append(f'<path stroke="{ink}" stroke-opacity="0.7" stroke-width="{wid * 0.8}" {dash_dot} stroke-linecap="round" d="{path_d(unary_union(dotted))}"/>')
    sink["borders"].append("</g>")


def draw_states(P, sink, cache, colour, opacity):
    s = P.k
    sink["states"].append(f'<g fill="none" stroke="{colour}" stroke-opacity="{opacity}" stroke-width="{(0.6 if not P.is_zoom else 1.3) * s}" stroke-linejoin="round">')
    for g, r in P.view(oz.layer(cache, "ne_10m_admin_1_states_provinces_lines")):
        if r.get("ADM0_A3") in STATE_COUNTRIES:
            sink["states"].append(f'<path d="{path_d(P.geom(g))}"/>')
    sink["states"].append("</g>")


OCEAN_ANCHORS = {"North Pacific Ocean": (-158, 24), "South Pacific Ocean": (-128, -38), "North Atlantic Ocean": (-42, 34),
                 "South Atlantic Ocean": (-18, -32), "INDIAN OCEAN": (78, -27), "Indian Ocean": (78, -27)}


def sea_pixels(P, g):
    """the part of a water feature (degrees) that lies on the canvas, as pixel polygons"""
    return ob.polys_only(shapely.make_valid(P.geom(g)).intersection(P.canvas))


def name_water(P, pen, cache, ink, oceans=True, seas=True, sea_rank=4, small_rank=6, small=True):
    """ocean names (fixed anchors on the world map, the polygon's centre in a zoom), then seas,
    gulfs and bays inside their water and clear of land, as spaced italic capitals; smaller bays plain.
    A name that does not fit in its sea is left out rather than laid over land."""
    s, z = P.k, P.is_zoom
    marine = list(P.view(oz.layer(cache, "ne_10m_geography_marine_polys")))
    if oceans:
        for g, r in marine:
            nm = (r.get("name") or "").strip()
            if (r.get("featurecla") or "").lower() != "ocean":
                continue
            if z:
                pt, area, _ = anchor(P, g)
                if pt is not None and area >= 60 ** 2:
                    pen.block("waternames", pt.x, pt.y, nm.upper().split(), "Liberation Serif", T(14) * s, "italic", 12 * s, ink, lead=1.9, halo=False, wet=True)
            elif nm in OCEAN_ANCHORS:
                lon, lat = OCEAN_ANCHORS[nm]
                pen.block("waternames", float(P.x(lon)), float(P.y(lat)), nm.upper().split(), "Liberation Serif", 26 * s, "italic", 28 * s,
                          ink, lead=2.3, force=True, halo=False, wet=True)
    if not seas:
        return
    for g, r in sorted(marine, key=lambda t: rank(t[1], "scalerank")):
        cls = (r.get("featurecla") or "").lower()
        nm = (r.get("name") or "").strip()
        rk = rank(r, "scalerank")
        if cls == "ocean" or not nm:
            continue
        pt, area, _ = anchor(P, g)
        if pt is None or area < (60 if z else 25) ** 2:
            continue
        if z:
            pen.sea(sea_pixels(P, g), nm, "Liberation Serif", T(9 if rk <= 3 else 7.5) * s, "italic", 0.05, ink)
        elif rk <= sea_rank:
            pen.sea(sea_pixels(P, g), nm.upper(), "Liberation Serif", T(13 if cls == "sea" else 11.5) * s, "italic", 0.12, ink)
        elif small and rk <= small_rank:
            pen.sea(sea_pixels(P, g), nm, "Liberation Serif", T(10.5) * s, "italic", 0.05, ink)


def state_letters(P, pen, cache, ink):
    for g, r in P.view(oz.layer(cache, "ne_10m_admin_1_states_provinces")):
        code = (r.get("postal") or "").strip()
        if r.get("adm0_a3") in POSTAL_COUNTRIES and code:
            pt, area, _ = anchor(P, g)
            if pt is not None and area >= 38 ** 2:
                pen.block("stateletters", pt.x, pt.y, [code], "Liberation Sans", 20 * P.k, "bold", 5 * P.k, ink)


def zoom_country_names(P, pen, countries, ink, fit=False):
    s = P.k
    whole = oz.WIDTH * P.h / s
    for g, r in sorted(countries, key=lambda t: -t[0].area):
        pt, area, big = anchor(P, g)
        postal = r.get("ADM0_A3") in POSTAL_COUNTRIES
        if pt is None or area < 34 ** 2 or (postal and area > 0.3 * whole):
            continue
        nm = (r.get("NAME") or "").upper()
        if area >= 300 ** 2:
            fam, sizes, sp = "Liberation Serif", [27 * s], lambda sz: sz * 0.52
        elif area >= 120 ** 2:
            fam, sizes, sp = "Liberation Serif", [T(21) * s], lambda sz: sz * 0.275
        else:
            fam, sizes, sp = "Liberation Sans", [T(14.5) * s], lambda sz: sz * 0.076
        if fit:
            sizes = [sizes[0], sizes[0] * 0.8, sizes[0] * 0.65]
            if not pen.fit("countrynames", big, nm, fam, sizes, sp, fill=ink, min_fill=0.78, spill=area >= 120 ** 2):
                continue
        else:
            pen.block("countrynames", pt.x, pt.y, [nm], fam, sizes[0], "", sp(sizes[0]), ink)


def zoom_cities(P, pen, cache, ink, city_cut_delta=0, capitals_only=False, dot_fill="#111", select=None):
    """capitals first, then by rank; dots are reserved too (as oz.build_zoom does)"""
    s, ppd = P.k, P.ppd
    cut = (10 if ppd >= 50 else 8 if ppd >= 40 else 7 if ppd >= 30 else 6) + city_cut_delta
    order = {"Admin-0 capital": 0, "Admin-1 capital": 1}
    cities = []
    for g, r in oz.layer(cache, "ne_10m_populated_places"):
        lat, lon = r.get("LATITUDE"), r.get("LONGITUDE")
        if lat is None or rank(r, "SCALERANK") > cut:
            continue
        if capitals_only and r.get("FEATURECLA") != "Admin-0 capital" and rank(r, "SCALERANK") > cut - 3:
            continue
        if select is not None and not select(r):
            continue
        x, y = float(P.x(P.lon(lon))), float(P.y(lat))
        if 0 <= x <= P.w and 0 <= y <= P.h:
            cities.append((x, y, r))
    n = 0
    for x, y, r in sorted(cities, key=lambda t: (rank(t[2], "SCALERANK") + order.get(t[2].get("FEATURECLA"), 2), -(t[2].get("POP_MAX") or 0))):
        cap, rk = order.get(r.get("FEATURECLA"), 2), rank(r, "SCALERANK")
        nm = r.get("NAMEASCII") or r.get("NAME") or ""
        dot = (x - 3 * s, y - 3 * s, x + 3 * s, y + 3 * s)
        if not nm or not pen.L.free(dot, pad=0):
            continue
        size = (22 if rk <= 1 else 20.5 if rk <= 3 else MIN_TEXT) * s
        fam = "Liberation Sans" if cap < 2 or rk <= 3 else "Liberation Sans Narrow"
        if pen.point_label("cities", x, y, nm.upper() if cap == 0 else nm, fam, size, "bold" if cap < 2 else "", ink):
            pen.L.take(dot)
            pen.sink["cities"].append(f'<circle cx="{fmt(x)}" cy="{fmt(y)}" r="{fmt((3.0 if cap < 2 else 2.4) * s)}" fill="{dot_fill}" stroke="#fff" stroke-width="{0.4 * s}"/>')
            n += 1
    return n


def capital_dots(P, pen, cache, pred):
    """capitals on the world map: [(x, y, record)], the biggest first. Their boxes go in pen.D, which a country
    name avoids when it can; draw_capital_dots() then draws them."""
    s = P.k
    caps = []
    for g, r in oz.layer(cache, "ne_10m_populated_places"):
        lat, lon = r.get("LATITUDE"), r.get("LONGITUDE")
        if lat is None or not (ob.LAT_BOTTOM < lat < ob.LAT_TOP) or not pred(r):
            continue
        caps.append((float(P.x(lon)), float(P.y(lat)), r))
    caps.sort(key=lambda t: (rank(t[2], "SCALERANK"), -(t[2].get("POP_MAX") or 0)))
    dots = []
    for x, y, r in caps:
        dot = (x - 3 * s, y - 3 * s, x + 3 * s, y + 3 * s)
        if not pen.D.free(dot, pad=0):                              # on top of another capital's dot (Vatican City on Rome)
            continue
        pen.D.take(dot)
        dots.append((x, y, r))
    for x, y, r in dots:                                            # each name's best free spot is held back too
        nm = (r.get("NAMEASCII") or r.get("NAME") or "").upper()
        w, h = ob.measure(nm, "Liberation Sans Narrow", MIN_TEXT * s), MIN_TEXT * s
        for bx0, by0 in pen.slots(x, y, w, h, 5, wide=True):
            if pen.D.free((bx0, by0, bx0 + w, by0 + h), pad=1):
                pen.D.take((bx0, by0, bx0 + w, by0 + h))
                pen.slotmap[id(r)] = (bx0, by0)
                break
    return dots


def draw_capital_dots(P, pen, dots):
    """draw the dots and take their boxes: from here on every name keeps clear of them"""
    s = P.k
    for x, y, r in dots:
        pen.L.take((x - 3 * s, y - 3 * s, x + 3 * s, y + 3 * s))
        pen.sink["cities"].append(f'<circle cx="{fmt(x)}" cy="{fmt(y)}" r="{fmt(2.8 * s)}" fill="#111" stroke="#fff" stroke-width="{0.6 * s}"/>')


def capital_names(P, pen, dots, ink, skip=(), lead_over=1_000_000):
    """the name beside each capital's dot where there is room, the biggest cities first; `skip`: country codes
    (ADM0_A3) whose capital is left for later. A capital of lead_over people or more that finds no room is
    named on a leader line instead. Returns how many were named."""
    named, left = 0, []
    for x, y, r in dots:
        nm = (r.get("NAMEASCII") or r.get("NAME") or "").upper()
        if not nm or r.get("ADM0_A3") in skip:
            continue
        if pen.point_label("cities", x, y, nm, "Liberation Sans Narrow", MIN_TEXT * P.k, "", ink, gap=5, wide=True, first=pen.slotmap.get(id(r))):
            named += 1
        elif (r.get("POP_MAX") or 0) >= lead_over:
            left.append((x, y, nm))
    for x, y, nm in left:
        plan = pen.leader_plan(Point(x, y), nm, "Liberation Sans Narrow", MIN_TEXT * P.k, "", land_ok=True)
        if plan:
            pen.leader_put(Point(x, y), nm, "Liberation Sans Narrow", "", ink, plan, grp="cities", dot=False)
            named += 1
    return named


def world_cities(P, pen, cache, ink, pred, size_of):
    """the other large cities on the world map, by rank: a ringed dot and a name"""
    s = P.k
    n = 0
    places = oz.layer(cache, "ne_10m_populated_places")
    for g, r in sorted(places, key=lambda t: (rank(t[1], "SCALERANK"), -(t[1].get("POP_MAX") or 0))):
        if not pred(r):
            continue
        lat, lon = r.get("LATITUDE"), r.get("LONGITUDE")
        if lat is None or not (ob.LAT_BOTTOM < lat < ob.LAT_TOP):
            continue
        nm = r.get("NAMEASCII") or r.get("NAME") or ""
        x, y = float(P.x(lon)), float(P.y(lat))
        dot = (x - 3 * s, y - 3 * s, x + 3 * s, y + 3 * s)
        if not pen.L.free(dot, pad=0):
            continue
        if not pen.point_label("cities", x, y, nm, "Liberation Sans Narrow", size_of(r) * s, "", ink, gap=5):
            continue
        pen.L.take(dot)
        pen.sink["cities"].append(f'<circle cx="{fmt(x)}" cy="{fmt(y)}" r="{fmt(2.3 * s)}" fill="#fff" stroke="#111" stroke-width="{0.9 * s}"/>')
        n += 1
    return n


def name_em(size_px, s):
    """letter spacing (in em) of a country name: wide on the big ones, tight at the smallest size"""
    return 0.04 + max(0.0, 0.045 * (size_px / s - MIN_TEXT))


def is_sovereign(r):
    return r.get("ADMIN") == r.get("SOVEREIGNT") and r.get("TYPE") not in ("Indeterminate", "Lease")


def world_country_names(P, pen, countries, ink, geo):
    """country names on the world map. Each goes inside its own country, the full name first, then
    the short form NE gives and the 3-letter code. Geopolitical: every sovereign country gets a
    name, and one too small for it gets a leader line to a free spot beside it (sea first).
    Topographical: only the countries that hold their name, none off its country.
    Returns (number inside, the sovereign countries still to be named on a leader line: world_leaders)."""
    s = P.k
    items = []
    for g, r in countries:
        pt, area, big = anchor(P, g)
        if pt is None:
            continue
        if geo and (r.get("TYPE") == "Indeterminate" and area < 90 ** 2):
            continue
        if not geo and ((r.get("LABELRANK") or 9) > 4 or area < 40 ** 2 or r.get("TYPE") in ("Indeterminate", "Lease")
                        or not (is_sovereign(r) or (r.get("LABELRANK") or 9) <= 3)):
            continue
        items.append((g, r, pt, area, big))
    items.sort(key=lambda t: -t[3])
    inside, todo = 0, []
    for g, r, pt, area, big in items:
        nm = (r.get("NAME") or "").upper()
        forms = [nm]
        if geo:
            iso2 = r.get("ISO_A2_EH") if r.get("ISO_A2_EH") not in (None, "-99") else ("XK" if r.get("ADM0_A3") == "KOS" else "")
            for alt in ((r.get("ABBREV") or "").upper(), r.get("ADM0_A3") or "", iso2 or ""):
                if alt and alt not in forms and len(alt) < len(forms[-1]) + (0 if len(alt) > 2 else 99):
                    forms.append(alt)
        if area >= 330 ** 2:
            fam, sizes = "Liberation Serif", [28 * s, 22 * s, MIN_TEXT * s]
        elif area >= 150 ** 2:
            fam, sizes = "Liberation Serif", [22 * s, MIN_TEXT * s]
        else:
            fam, sizes = "Liberation Sans", [MIN_TEXT * s]
        placed = False
        for form in forms:
            if pen.fit("countrynames", big, form, fam, sizes, lambda sz: name_em(sz, s) * sz, fill=ink, min_fill=0.85 if geo else 0.9):
                placed = True
                break
        if placed:
            inside += 1
        elif geo and is_sovereign(r):
            todo.append((g, r, pt, nm))
    return inside, todo


def world_leaders(P, pen, todo, ink):
    """a leader line to a free spot for each country too small for its name, the most populous first: into
    open water if there is any near; the full name, or the short form when that finds a much nearer spot.
    Those left get any free spot, then a line that may cross other labels. Returns (placed, names left)."""
    s = P.k
    fam, size = "Liberation Sans", MIN_TEXT * s
    left = sorted(todo, key=lambda t: -(t[1].get("POP_EST") or 0))
    lead = 0
    for land_ok, cross_ok in ((False, False), (True, False), (True, True)):
        again = []
        for g, r, pt, nm in left:
            short = (r.get("ABBREV") or r.get("ADM0_A3") or "").upper()
            forms = [nm] + ([short] if short and short != nm else [])
            plans = [(f, pen.leader_plan(pt, f, fam, size, "", land_ok=land_ok, cross_ok=cross_ok)) for f in forms]
            plans = [(f, p) for f, p in plans if p]
            if not plans:
                again.append((g, r, pt, nm))
                continue
            f, p = plans[0]
            for f2, p2 in plans[1:]:                                    # the short form wins when it is much nearer
                if p2[0] + 100 * s < p[0]:
                    f, p = f2, p2
            pen.leader_put(pt, f, fam, "", ink, p)
            lead += 1
        left = again
    return lead, [r["NAME"] for g, r, pt, nm in left]


def scatter(P, pen, y, txt, fam, size, ink, bases, gap_deg=0, spread=(0, 8, -8, 16, -16, 24, -24, 32, -32)):
    """one label at several places along a horizontal line (the equator, a parallel), so one is in
    view wherever the display centres the map: near each base longitude, the nearest free spot,
    over water first. Returns how many were placed."""
    s, size = P.k, pen.floor(size)
    w = ob.measure(txt, fam, size)
    n = 0
    for base in bases:
        done = False
        for need_water in (True, False):
            for off in spread:
                x = float(P.x(base + off))
                bx = (x - w / 2, y - size * 1.1, x + w / 2, y - size * 0.1)
                if (not need_water or pen.in_water((bx[0], bx[1], bx[2], bx[3] + size * 0.1))) and pen.L.free(bx, pad=2 * s):
                    pen.L.take(bx)
                    pen.text("grid" if fam.endswith("Narrow") else "lines", x, y - size * 0.28, txt, fam, size, "", 0.0, "middle", ink, halo=True)
                    done = True
                    break
            if done:
                break
        n += done
    return n


# ---------------------------------------------------------------- topographical
def topo_legend(P, pen, sink):
    """a small elevation key in the empty Pacific at the bottom edge of the world map (feet);
    its numbers are 9 screen px, so the key is larger than it was"""
    s = P.k
    fs = MIN_TEXT * s
    bw, bh, gap = 400 * s, 15 * s, 44 * s
    plate_w, plate_h = 2 * bw + gap + 54 * s, 92 * s
    x0 = float(P.x(-178))
    y0 = min(float(P.y(-59.4)), P.h - plate_h - 12 * s)
    pen.L.take((x0, y0, x0 + plate_w, y0 + plate_h))
    g = sink["legend"]
    g.append(f'<rect x="{fmt(x0)}" y="{fmt(y0)}" width="{fmt(plate_w)}" height="{fmt(plate_h)}" rx="{6 * s}" fill="#ffffff" fill-opacity="0.82" stroke="#4a4338" stroke-opacity="0.5" stroke-width="{0.8 * s}"/>')
    g.append(f'<text x="{fmt(x0 + 14 * s)}" y="{fmt(y0 + 22 * s)}" font-family="Liberation Sans" font-weight="bold" font-size="{fmt(fs)}" letter-spacing="{1.2 * s}" fill="{TOPO_INK}">ELEVATION IN FEET</text>')
    for ox, ramp, labels, caption in ((x0 + 14 * s, LAND_RAMP, LEGEND_LAND, "land"), (x0 + 14 * s + bw + gap, SEA_RAMP, LEGEND_SEA, "sea depth")):
        by = y0 + 34 * s
        vals = sorted(labels, reverse=(ramp is SEA_RAMP))                  # left to right: 0 first, then away from the shore
        feet_at = lambda t: np.interp(t, np.linspace(0, 1, len(vals)), vals)       # even steps along the bar
        n = 90
        for i in range(n):
            ft = float(feet_at((i + 0.5) / n))
            c = ramp_rgb(np.array([ft]), ramp)[0]
            g.append(f'<rect x="{fmt(ox + i * bw / n)}" y="{fmt(by)}" width="{fmt(bw / n + 0.6)}" height="{fmt(bh)}" fill="rgb({int(c[0])},{int(c[1])},{int(c[2])})"/>')
        g.append(f'<rect x="{fmt(ox)}" y="{fmt(by)}" width="{fmt(bw)}" height="{fmt(bh)}" fill="none" stroke="#4a4338" stroke-width="{0.7 * s}"/>')
        for i, v in enumerate(vals):
            tx = ox + i * bw / (len(labels) - 1)
            txt = f"{abs(v):,}" if v else "0"
            g.append(f'<line x1="{fmt(tx)}" y1="{fmt(by + bh)}" x2="{fmt(tx)}" y2="{fmt(by + bh + 3 * s)}" stroke="#4a4338" stroke-width="{0.7 * s}"/>')
            anchor_ = "start" if i == 0 else "middle"       # the last numbers stay clear of each other
            g.append(f'<text x="{fmt(tx)}" y="{fmt(by + bh + 22 * s)}" font-family="Liberation Sans Narrow" font-size="{fmt(fs)}" text-anchor="{anchor_}" fill="{TOPO_INK}">{txt}</text>')
        g.append(f'<text x="{fmt(ox + bw)}" y="{fmt(y0 + 22 * s)}" font-family="Liberation Sans" font-size="{fmt(fs)}" text-anchor="end" fill="{TOPO_SOFT}">{caption}</text>')


def topo_grid_lines(P, sink):
    """the 30-degree lat/long grid (dashed); its numbers come later (topo_grid_labels), after the names"""
    s = P.k
    sink["grid"].append(f'<g fill="none" stroke="#5a4a30" stroke-opacity="0.32" stroke-width="{0.7 * s}" stroke-dasharray="{2 * s} {4 * s}">')
    for lon in range(-150, 180, 30):
        x = float(P.x(lon))
        sink["grid"].append(f'<line x1="{fmt(x)}" y1="0" x2="{fmt(x)}" y2="{P.h}"/>')
    for lat in range(-60, 76, 30):
        if ob.LAT_BOTTOM < lat < ob.LAT_TOP:
            y = float(P.y(lat))
            sink["grid"].append(f'<line x1="0" y1="{fmt(y)}" x2="{P.w}" y2="{fmt(y)}"/>')
    sink["grid"].append("</g>")


def topo_grid_labels(P, pen):
    """longitude numbers along the top; latitude numbers repeated along each parallel (4 places 90 degrees
    apart, over water where possible) so that wherever a display puts the date-line seam, some are on screen"""
    s = P.k
    for lon in range(-150, 180, 30):
        x = float(P.x(lon))
        txt = f"{abs(lon)}\u00b0{'W' if lon < 0 else 'E'}" if lon not in (0, 180) else "0\u00b0"
        size = MIN_TEXT * s
        w = ob.measure(txt, "Liberation Sans Narrow", size)
        bx = (x + 3 * s, 0.2 * size, x + 3 * s + w, 1.2 * size)
        if pen.L.free(bx, pad=1):
            pen.L.take(bx)
            pen.text("grid", x + 3 * s, 0.95 * size, txt, "Liberation Sans Narrow", size, fill=TOPO_SOFT, halo=True)
    for lat in range(-60, 76, 30):
        if ob.LAT_BOTTOM < lat < ob.LAT_TOP and lat != 0:
            scatter(P, pen, float(P.y(lat)), f"{abs(lat)}\u00b0{'N' if lat > 0 else 'S'}", "Liberation Sans Narrow", MIN_TEXT * s, TOPO_SOFT,
                    (-135, -45, 45, 135))


def draw_roads(P, sink, cache, ink="#8a5a3c"):
    """main highways (thin) and the numbered US interstates for the shields"""
    s, ppd = P.k, P.ppd
    road_cut = 8 if ppd >= 40 else 6 if ppd >= 30 else 5
    minor, major, routes = [], [], {}
    for g, r in P.view(oz.layer(cache, "ne_10m_roads")):
        kind = r.get("type") or ""
        if kind.startswith("Ferry") or kind == "Track" or rank(r, "scalerank") > road_cut:
            continue
        gp = P.geom(g)
        (major if kind in ("Major Highway", "Beltway", "Bypass") else minor).append(path_d(gp))
        num = (r.get("name") or "").strip()
        if r.get("sov_a3") == "USA" and r.get("level") == "Interstate" and num.isdigit():
            routes.setdefault(num, []).append(gp)
    sink["roads"].append(f'<g fill="none" stroke="{ink}" stroke-linejoin="round" stroke-linecap="round">')
    sink["roads"].append(f'<path stroke-width="{0.5 * s}" stroke-opacity="0.55" d="{" ".join(minor)}"/>')
    sink["roads"].append(f'<path stroke-width="{0.9 * s}" stroke-opacity="0.85" d="{" ".join(major)}"/></g>')
    return routes


def draw_shields(P, pen, routes):
    """numbered interstate shields, main routes first, spaced along each route (as open_zoom.py)"""
    s, ppd = P.k, P.ppd
    a, b = 21 * s, 22.5 * s                        # big enough for numbers at the 9 screen px minimum
    outline = (f"M{fmt(-a)},{fmt(-b)} Q0,{fmt(-b * 0.72)} {fmt(a)},{fmt(-b)} C{fmt(a * 1.12)},{fmt(-b * 0.2)} {fmt(a * 0.95)},{fmt(b * 0.45)} 0,{fmt(b)} "
               f"C{fmt(-a * 0.95)},{fmt(b * 0.45)} {fmt(-a * 1.12)},{fmt(-b * 0.2)} {fmt(-a)},{fmt(-b)} Z")
    pen.sink["shields"].append(f'<defs><clipPath id="shield"><path d="{outline}"/></clipPath></defs>')
    n = 0
    for num in sorted(routes, key=lambda n_: (len(n_), int(n_) % 5 != 0, int(n_))):
        if len(num) > 2 and ppd < 60:
            continue
        merged = unary_union(routes[num])
        if merged.geom_type == "MultiLineString":
            merged = linemerge(merged)
        for line in getattr(merged, "geoms", [merged]):
            if line.geom_type != "LineString" or line.length < 70 * s:
                continue
            cnt = max(1, round(line.length / (SHIELD_EVERY * s)))
            for i in range(cnt):
                for off in (0, 0.12, -0.12, 0.25, -0.25, 0.38, -0.38):
                    pt = line.interpolate((i + 0.5 + off) / cnt, normalized=True)
                    bx = (pt.x - a, pt.y - b, pt.x + a, pt.y + b)
                    if pen.L.free(bx, pad=3 * s):
                        pen.L.take(bx)
                        size = MIN_TEXT * s
                        pen.sink["shields"].append(
                            f'<g transform="translate({fmt(pt.x)},{fmt(pt.y)})"><path d="{outline}" fill="none" stroke="#10254a" stroke-width="{fmt(3.2 * s)}"/>'
                            f'<g clip-path="url(#shield)"><rect x="{fmt(-a * 1.2)}" y="{fmt(-b)}" width="{fmt(a * 2.4)}" height="{fmt(b * 2)}" fill="{oz.SHIELD_BLUE}"/>'
                            f'<rect x="{fmt(-a * 1.2)}" y="{fmt(-b)}" width="{fmt(a * 2.4)}" height="{fmt(b * 0.52)}" fill="{oz.SHIELD_RED}"/></g>'
                            f'<path d="{outline}" fill="none" stroke="#ffffff" stroke-width="{fmt(1.5 * s)}"/>'
                            f'<text x="0" y="{fmt(b * 0.52)}" font-family="Liberation Sans" font-weight="bold" font-size="{fmt(size)}" text-anchor="middle" fill="#ffffff">{num}</text></g>')
                        n += 1
                        break
    return n


def topo_features(P, pen, cache):
    """ranges, deserts, plateaus (spaced capitals), islands, peaks with their height in feet"""
    s, z = P.k, P.is_zoom
    polys = [(g, r) for g, r in P.view(oz.layer(cache, "ne_10m_geography_regions_polys"))
             if r.get("FEATURECLA") in ("Island", "Island group", "Range/mtn", "Desert", "Plateau", "Peninsula", "Pen/cape")
             and rank(r, "SCALERANK") <= (6 if z else 3)]
    for g, r in sorted(polys, key=lambda t: rank(t[1], "SCALERANK")):
        cls, nm = r.get("FEATURECLA"), (r.get("NAME") or "").strip()
        if not nm:
            continue
        pt, area, _ = anchor(P, g)
        if pt is None or area < (28 if z else 20) ** 2:
            continue
        if cls in ("Range/mtn", "Desert", "Plateau"):
            pen.block("features", pt.x, pt.y, [nm.upper()], "Liberation Serif", MIN_TEXT * s, "", 3.5 * s, TOPO_RELIEF_INK, nudge=False)
        elif cls == "Island group":
            pen.block("features", pt.x, pt.y, [nm], "Liberation Serif", MIN_TEXT * s, "italic", 0.8 * s, TOPO_SEA_INK, nudge=False)
        elif cls == "Island" and z:
            pen.block("features", pt.x, pt.y, [nm], "Liberation Serif", MIN_TEXT * s, "italic", 0.3 * s, TOPO_INK, nudge=False)
    cut = 5 if P.ppd >= 40 else 4 if z else 2
    for g, r in sorted(oz.layer(cache, "ne_10m_geography_regions_elevation_points"), key=lambda t: -(t[1].get("elevation") or 0)):
        nm, lon, lat, elev = (r.get("name") or "").strip(), r.get("long_x"), r.get("lat_y"), r.get("elevation")
        if not nm or lon is None or r.get("featurecla") != "mountain" or rank(r, "scalerank") > cut:
            continue
        x, y = float(P.x(P.lon(lon))), float(P.y(lat))
        if not (0 <= x <= P.w and 0 <= y <= P.h):
            continue
        txt = f"{nm} {round(elev * M_TO_FT):,} ft" if elev else nm
        if pen.point_label("features", x, y, txt, "Liberation Sans Narrow", MIN_TEXT * s, "", TOPO_RELIEF_INK, gap=4):
            t = 3.2 * s
            pen.sink["features"].append(f'<path d="M{fmt(x)} {fmt(y - t)} L{fmt(x + t)} {fmt(y + t * 0.8)} L{fmt(x - t)} {fmt(y + t * 0.8)} Z" fill="{TOPO_RELIEF_INK}" stroke="#fff" stroke-width="{0.5 * s}"/>')


TOPO_NAME_INK = "#3b3023"


def scene_topo(P, cache):
    """draw the topographical map: (base RGB array, drawing groups)"""
    s, z = P.k, P.is_zoom
    sink = defaultdict(list)
    countries = list(P.view(oz.layer(cache, "ne_10m_admin_0_countries")))
    land_px = shapely.make_valid(P.geom(unary_union([g for g, _ in countries]))) if countries else shapely.GeometryCollection()
    pen = Pen(P, sink, land=land_px)
    land_mask = ob.raster_mask([land_px], P) if countries else np.zeros((P.h, P.w), bool)
    ice_px = [P.geom(g) for g, r in countries if r.get("ADM0_A3") in ("GRL", "ATA")]
    base = topo_relief(cache, P, land_mask, ob.raster_mask(ice_px, P).astype(np.float32) if ice_px else None)

    # rivers (heavier for the big ones) and lakes
    rcut = 9 if P.ppd >= 40 else 6 if z else 5
    sink["rivers"].append(f'<g fill="none" stroke="{TOPO_RIVER}" stroke-linejoin="round" stroke-linecap="round">')
    for g, r in P.view(oz.layer(cache, "ne_10m_rivers_lake_centerlines")):
        rk = rank(r, "scalerank")
        if rk <= rcut:
            sink["rivers"].append(f'<path stroke-width="{((1.15 if rk <= 3 else 0.8 if rk <= 5 else 0.55) * (1.0 if z else 1.1)) * s}" d="{path_d(P.geom(g))}"/>')
    sink["rivers"].append("</g>")
    lakes = lakes_of(P, cache)
    draw_lakes(P, sink, lakes, TOPO_LAKE, TOPO_LAKE_EDGE)
    draw_states(P, sink, cache, "#6d5d6a", 0.7)
    draw_borders(P, sink, cache, land_px, "topo")
    routes = {}
    if not z:
        topo_legend(P, pen, sink)
        topo_grid_lines(P, sink)
    else:
        routes = draw_roads(P, sink, cache)

    stats = {}
    if z:
        # names, in priority order (each takes its box so later ones avoid it)
        state_letters(P, pen, cache, TOPO_SOFT)
        zoom_country_names(P, pen, countries, TOPO_SOFT)
        stats["cities"] = zoom_cities(P, pen, cache, TOPO_INK, city_cut_delta=-2)
        stats["shields"] = draw_shields(P, pen, routes)
        name_water(P, pen, cache, TOPO_SEA_INK)
        topo_features(P, pen, cache)
        for g, r in sorted(lakes, key=lambda t: rank(t[1], "scalerank")):
            nm = (r.get("name") or "").strip()
            pt, area, _ = anchor(P, g)
            if nm and pt is not None and area >= 22 ** 2:
                pen.sea(sea_pixels(P, g), nm, "Liberation Serif", T(7.2) * s, "italic", 0.03, "#0d3a78", min_in=(0.95,), dry=True)
    else:
        # order of priority: ocean names, capitals (dot and name), country names, then seas (in water only),
        # lines of latitude, ranges and peaks, other large cities, the grid numbers
        name_water(P, pen, cache, TOPO_SEA_INK, seas=False)
        dots = capital_dots(P, pen, cache, lambda r: r.get("FEATURECLA") == "Admin-0 capital" and rank(r, "SCALERANK") <= 4)
        draw_capital_dots(P, pen, dots)
        stats["capitals"] = f"{capital_names(P, pen, dots, TOPO_INK)} named of {len(dots)}"
        inside, _ = world_country_names(P, pen, countries, TOPO_NAME_INK, geo=False)
        stats["countries"] = inside
        name_water(P, pen, cache, TOPO_SEA_INK, oceans=False, sea_rank=3, small=False)
        # equator, tropics and polar circles, dashed, named
        sink["lines"].append(f'<g fill="none" stroke="{TOPO_INK}" stroke-opacity="0.6" stroke-width="{0.8 * s}" stroke-dasharray="{8 * s} {6 * s}">')
        names = {}
        for g, r in oz.layer(cache, "ne_10m_geographic_lines"):
            nm = r.get("name") or ""
            gi = g.intersection(P.frame)
            if "Date" in nm or gi.is_empty:
                continue
            names[nm] = gi.bounds[1]
            sink["lines"].append(f'<path d="{path_d(P.geom(gi))}"/>')
        sink["lines"].append("</g>")
        for nm, lat_l in names.items():
            scatter(P, pen, float(P.y(lat_l)), nm.upper(), "Liberation Sans", MIN_TEXT * s, TOPO_SOFT, (-150, -30, 90))
        topo_features(P, pen, cache)
        stats["cities"] = world_cities(P, pen, cache, TOPO_INK, lambda r: rank(r, "SCALERANK") <= 2 and r.get("FEATURECLA") != "Admin-0 capital",
                                       lambda r: MIN_TEXT)
        topo_grid_labels(P, pen)
    stats["pen"] = pen
    return base, sink, stats


# ---------------------------------------------------------------- geopolitical
def scene_geo(P, cache):
    """draw the geopolitical map: (base RGB array, drawing groups)"""
    s, z = P.k, P.is_zoom
    sink = defaultdict(list)
    countries = list(P.view(oz.layer(cache, "ne_10m_admin_0_countries")))
    land_px = shapely.make_valid(P.geom(unary_union([g for g, _ in countries]))) if countries else shapely.GeometryCollection()
    pen = Pen(P, sink, halo=("#ffffff", 0.6), land=land_px)
    land_mask = ob.raster_mask([land_px], P) if countries else np.zeros((P.h, P.w), bool)
    base = sea_base(P, land_mask)

    # flat colours; the undecided areas hatched
    by_id, ncol = political_colours(cache)
    cols = [by_id[r["NE_ID"]] for g, r in countries]
    sink["fills"].append(f'<defs><pattern id="hatch" patternUnits="userSpaceOnUse" width="{5 * s}" height="{5 * s}" patternTransform="rotate(45)">'
                         f'<line x1="0" y1="0" x2="0" y2="{5 * s}" stroke="{GEO_HATCH}" stroke-width="{1.1 * s}"/></pattern></defs>')
    for (g, r), c in zip(countries, cols):
        gp = P.geom(g)
        if gp.is_empty:
            continue
        sink["fills"].append(f'<path fill="rgb{c}" stroke="rgb{c}" stroke-width="{0.6 * s}" stroke-linejoin="round" d="{path_d(gp)}"/>')
        if c == GEO_NEUTRAL:
            sink["fills"].append(f'<path fill="url(#hatch)" d="{path_d(gp)}"/>')
    lakes = lakes_of(P, cache)
    draw_lakes(P, sink, lakes, GEO_SEA, GEO_LAKE_EDGE)
    routes = draw_roads(P, sink, cache, GEO_ROAD) if z else {}
    draw_states(P, sink, cache, "#6b6478", 0.75 if z else 0.6)
    draw_borders(P, sink, cache, land_px, "geo")

    stats = {"colours": ncol}
    if z:
        is_cap = lambda r: r.get("FEATURECLA") == "Admin-0 capital"
        stats["capitals"] = zoom_cities(P, pen, cache, GEO_INK, city_cut_delta=-3, select=is_cap)    # a capital is never lost to a name
        state_letters(P, pen, cache, "#6f6880")
        zoom_country_names(P, pen, countries, GEO_INK, fit=True)
        big_postal = [(g, r) for g, r in countries if r.get("ADM0_A3") in POSTAL_COUNTRIES and anchor(P, g)[1] > 0.3 * oz.WIDTH * P.h / s]
        for g, r in big_postal:                                   # too big for the usual rule: named where there is room, before the other cities fill it
            pt, area, big = anchor(P, g)
            scan = [(dx * s, dy * s) for dy in (0, -60, 60, -120, 120, -180, 180, -240, 240) for dx in (0, -150, 150, -300, 300, -450, 450, -600, 600)]
            pen.fit("countrynames", big, (r.get("NAME") or "").upper(), "Liberation Serif", [24 * s, 20 * s, MIN_TEXT * s], lambda sz: sz * 0.45, fill=GEO_INK, min_fill=0.75, scan=scan)
        stats["cities"] = zoom_cities(P, pen, cache, GEO_INK, city_cut_delta=-3, select=lambda r: not is_cap(r))
        stats["shields"] = draw_shields(P, pen, routes)
        name_water(P, pen, cache, GEO_SEA_INK)
        for g, r in sorted(lakes, key=lambda t: rank(t[1], "scalerank")):
            nm = (r.get("name") or "").strip()
            pt, area, _ = anchor(P, g)
            if nm and pt is not None and area >= 22 ** 2:
                pen.sea(sea_pixels(P, g), nm, "Liberation Serif", T(7.2) * s, "italic", 0.03, GEO_SEA_INK, min_in=(0.95,), dry=True)
    else:
        # order of priority: ocean names, capitals (dot and name), country names (inside, short form,
        # or on a leader line), and only then the seas, which stay in water
        name_water(P, pen, cache, GEO_SEA_INK, seas=False)
        dots = capital_dots(P, pen, cache, lambda r: r.get("FEATURECLA") == "Admin-0 capital")
        inside, todo = world_country_names(P, pen, countries, GEO_INK, geo=True)
        draw_capital_dots(P, pen, dots)
        stats["capitals"] = f"{capital_names(P, pen, dots, GEO_INK)} named of {len(dots)}"
        name_water(P, pen, cache, GEO_SEA_INK, oceans=False, sea_rank=3, small=False)
        lead, left = world_leaders(P, pen, todo, GEO_INK)
        stats["countries"] = f"{inside} inside, {lead} on a leader line, {len(left)} left out {left}"
    stats["pen"] = pen
    return base, sink, stats


SCENES = {"topographical": (scene_topo, TOPO_PARTS, TOPO_ZOOM_ORDER), "geopolitical": (scene_geo, GEO_PARTS, GEO_ZOOM_ORDER)}


# ---------------------------------------------------------------- output
def raster(svg_body, w, h):
    import resvg_py
    head = f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}">'
    png = resvg_py.svg_to_bytes(svg_string=head + svg_body + "</svg>")
    return Image.open(io.BytesIO(bytes(png))).convert("RGBA")


def build_world(style, cache, out, K):
    t0 = time.time()
    scene, parts_spec, _ = SCENES[style]
    P = WorldP(K)
    print(f"{style}: world map", flush=True)
    base, sink, stats = scene(P, cache)
    dest = out / style
    dest.mkdir(parents=True, exist_ok=True)
    manifest = []
    for pid, label, blend, groups in parts_spec:
        if not groups and ob.relief_hq():                         # --relief-hq: the base image kept lossless
            Image.fromarray(base).resize((W, H), Image.LANCZOS).save(dest / f"{pid}.webp", "WEBP", lossless=True, method=6)
        elif not groups:                                          # the base image
            Image.fromarray(base).resize((W, H), Image.LANCZOS).save(dest / f"{pid}.webp", "WEBP", quality=90, method=6)
        else:
            body = "\n".join("\n".join(sink[g]) for g in groups)
            im = raster(body, P.w, P.h).convert("RGBa").resize((W, H), Image.LANCZOS).convert("RGBA")
            im.save(dest / f"{pid}.webp", "WEBP", lossless=True, method=6)
        manifest.append({"id": pid, "label": label, "blend": blend, "url": f"{pid}.webp"})
    (dest / "parts.json").write_text(json.dumps({"parts": manifest}, indent=1))
    acc = np.asarray(Image.open(dest / manifest[0]["url"]).convert("RGB")).astype(np.float32) / 255      # flattened, as a display composes it
    for m in manifest[1:]:
        lay = np.asarray(Image.open(dest / m["url"]).convert("RGBA")).astype(np.float32) / 255
        a = lay[..., 3:4]
        acc = acc * (1 - a) + lay[..., :3] * a
    Image.fromarray((acc * 255 + 0.5).astype(np.uint8)).save(out / f"{style}.png")
    print(f"{style}: world map written, { {k: v for k, v in stats.items() if k != 'pen'} }, {time.time() - t0:.0f} s", flush=True)


def build_zoom(args):
    style, cache, out, zid, zname, viewport, K = args
    t0 = time.time()
    scene, _, order = SCENES[style]
    P = ZoomP(viewport, K)
    base, sink, stats = scene(P, cache)
    body = "\n".join("\n".join(sink[g]) for g in order)
    im = Image.fromarray(base).convert("RGBA")
    im.alpha_composite(raster(body, P.w, P.h))
    (out / f"{style}-zoom").mkdir(parents=True, exist_ok=True)
    im.convert("RGB").resize((oz.WIDTH, P.h // K), Image.LANCZOS).save(out / f"{style}-zoom" / f"{zid}.webp", "WEBP", quality=90, method=6)
    print(f"{style} {zid} {zname}: { {k: v for k, v in stats.items() if k != 'pen'} }, {oz.WIDTH}x{P.h // K}, {time.time() - t0:.0f} s", flush=True)
    return style, zid, {"name": zname, "url": f"{zid}.webp", "viewport": viewport}


def main():
    here = Path(__file__).absolute().parent.parent
    ap = argparse.ArgumentParser()
    ap.add_argument("--fetch", action="store_true")
    ap.add_argument("--cache", type=Path, default=here / "build/cache/open")
    ap.add_argument("--out", type=Path, default=here / "build/open-basemap")
    ap.add_argument("--style", default=",".join(SCENES))
    ap.add_argument("--k", type=int, default=2)
    ap.add_argument("--world", action="store_true", help="draw only the world map")
    ap.add_argument("--zoom", action="store_true", help="draw only the regional maps")
    ap.add_argument("--only", default="")
    ap.add_argument("--jobs", type=int, default=2)
    ob.add_options(ap)                     # --label-floor (ocean names kept off land), --relief-hq; off by default
    a = ap.parse_args()
    ob.set_options(a)
    styles = [x for x in a.style.split(",") if x]
    unknown = set(styles) - set(SCENES)
    if unknown:
        raise SystemExit(f"unknown style(s): {sorted(unknown)}")
    only = {x for x in a.only.split(",") if x}
    bad = only - {zid for zid, _, _ in ZOOM_REGIONS}
    if bad:
        raise SystemExit(f"unknown region(s): {sorted(bad)}")
    a.out.mkdir(parents=True, exist_ok=True)
    if a.fetch:
        oz.fetch(a.cache)
    do_world, do_zoom = a.world or not a.zoom, a.zoom or not a.world
    for style in styles:
        if do_world:
            build_world(style, a.cache, a.out, a.k)
    if do_zoom:
        jobs = [(st, a.cache, a.out, zid, zname, vp, a.k) for st in styles for zid, zname, vp in ZOOM_REGIONS if not only or zid in only]
        with multiprocessing.Pool(min(a.jobs, len(jobs))) as pool:
            done = list(pool.imap_unordered(build_zoom, jobs))
        for st in styles:
            man = a.out / f"{st}-zoom" / "zooms.json"
            zooms = json.loads(man.read_text())["zooms"] if man.exists() else {}
            zooms.update({zid: v for s_, zid, v in done if s_ == st})
            man.write_text(json.dumps({"zooms": zooms}, indent=1))
            print("wrote", man, flush=True)


if __name__ == "__main__":
    main()
