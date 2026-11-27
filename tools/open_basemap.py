#!/usr/bin/env python3
"""Open base maps for TerraCron: drawn only from public-domain data, so they can
be shared.

Sources
  Natural Earth 1:10m vectors (public domain) - countries, borders, states and
    provinces, lakes, rivers, time zones, tropics and the date line, sea names,
    cities.  https://www.naturalearthdata.com
  NOAA ETOPO 2022, 60 arc-second surface elevation (public domain) - the ocean
    floor and the land relief shading.  https://www.ncei.noaa.gov/products/etopo-global-relief-model

Canvas: the same as every TerraCron base map - Web Mercator, 3600 x 2066, longitude
180W..180E, Mercator v 0.177..0.751 (latitude 75.03N..66.66S).

Style "oceanic" (political time-zone style): political colours over a
shaded ocean floor, time-zone boundaries with their letters (zones off the whole
hour labelled by their real offset: -9:30, +5:45, +13), the International Date Line, tropics, a dotted white prime meridian, the zone
letters in a strip along the bottom edge and one longitude ruler.

Output (in --out):
  oceanic.svg              every part as an SVG group over oceanic-relief@<k>x.png
                           (country colours blend with the relief by multiply)
  oceanic/relief.webp, oceanic/<part>.webp, oceanic/parts.json
                           the parts at 3600 x 2066, what a display loads
  oceanic.png              all parts flattened, for comparing

Parts: every layer of the map is also written on its own (oceanic/<part>.webp,
listed in oceanic/parts.json) so a display can turn parts off; build_assets.py
publishes them as the "Oceanic (open data)" style.

Usage: open_basemap.py [--fetch] [--cache DIR] [--out DIR] [--k 2] [--label-floor] [--relief-hq]
  --fetch  download the source data into --cache first (about 540 MB)
  --cache  holds ne/*.shp (Natural Earth 10m), etopo60s.nc and tbb/*.shp
           (default build/cache/open)
  --k      supersampling factor for drawing (2 = draw at 7200 x 4132)
  --label-floor  (or TERRACRON_LABEL_FLOOR=1; off by default) no name under 19.5 px at 3600 wide:
           names that then collide give way to higher-ranked ones; sea names kept off land
  --relief-hq    (or TERRACRON_RELIEF_HQ=1; off by default) multi-azimuth hillshade, lossless relief part
Needs: numpy, scipy, shapely >= 2.1, pyshp, h5py, resvg_py, Pillow.
Credit line for anything published from it: "Natural Earth; NOAA ETOPO 2022;
time zones: timezone-boundary-builder, (c) OpenStreetMap contributors".
"""
import argparse
import io
import math
import os
import sys
import time
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw
from scipy import ndimage
import shapefile                      # pyshp
from shapely.geometry import shape, Point, box, LineString, MultiLineString
from shapely.ops import unary_union, polylabel
import shapely
import shapely.affinity
import shapely.prepared

import fontpath                   # tools/fontpath.py: where the Liberation fonts live (Debian, Arch, ...)

sys.path.insert(0, str(Path(__file__).absolute().parent.parent / "engine"))
from terracron_engine import net  # noqa: E402  (the one User-Agent for every outbound request)

W, H = 3600, 2066
V_TOP, V_SPAN = 0.177, 0.574
ZONE_LETTERS = {0: "Z"}
for i, c in enumerate("ABCDEFGHIKLM"):
    ZONE_LETTERS[i + 1] = c
for i, c in enumerate("NOPQRSTUVWXY"):
    ZONE_LETTERS[-(i + 1)] = c

# ---------- palette (ours) ----------
DEPTH_RAMP = [(0, (70, 162, 234)), (-200, (50, 146, 228)), (-1000, (36, 132, 220)), (-3000, (28, 122, 212)),
              (-5000, (22, 113, 204)), (-8000, (16, 98, 188))]
LAKE = (92, 164, 230)
INK = "#111111"
MERIDIAN = "#ffffff"      # prime meridian: white (was magenta #d0168f)
MERIDIAN_WIDTH = 2.2      # px at k=1: dot diameter (round caps on zero-length dashes)
MERIDIAN_GAP = 7.0        # px at k=1 between dot centres


# ---------- build options: opt-in, so an unset option draws the signed-off maps byte for byte ----------
# TERRACRON_LABEL_FLOOR=1 (--label-floor): no name under LABEL_FLOOR px at 3600 wide (open_styles.MIN_TEXT,
#   9 px on a 1080p display), names that then collide give way to the higher-ranked one (thinned, never
#   shrunk) and sea names keep off land. Every builder here reads it: Oceanic, its zooms, Human, Ham.
# TERRACRON_RELIEF_HQ=1 (--relief-hq): multi-azimuth hillshade, the relief part kept lossless, and for the
#   regional maps <cache>/etopo15s.nc (ETOPO 2022 15 arc-second, same layout as etopo60s.nc) when present.
# Environment variables, so the Pool workers of the zoom builders see them too.
LABEL_FLOOR = 19.5
SEA_LAND_TOL = 0.04          # share of a sea name's box that may lie on land where it is anchored
MULTI_AZIMUTH = ((315.0, 0.55), (225.0, 0.15), (270.0, 0.15), (360.0, 0.15))   # the 315 light leads, three weaker fill lights


def _opt(name):
    return os.environ.get(name, "") not in ("", "0")


def label_floor():
    return _opt("TERRACRON_LABEL_FLOOR")


def relief_hq():
    return _opt("TERRACRON_RELIEF_HQ")


def floored(size, s):
    """a font size (canvas px at scale s) raised to the label floor when the option is on"""
    return max(size, LABEL_FLOOR * s) if label_floor() else size


def set_options(a):
    """--label-floor / --relief-hq of a builder's command line -> the environment (inherited by its workers)"""
    if getattr(a, "label_floor", False):
        os.environ["TERRACRON_LABEL_FLOOR"] = "1"
    if getattr(a, "relief_hq", False):
        os.environ["TERRACRON_RELIEF_HQ"] = "1"


def add_options(ap):
    ap.add_argument("--label-floor", action="store_true", help="no name under 19.5 px at 3600 wide; crowded names thinned; sea names kept off land")
    ap.add_argument("--relief-hq", action="store_true", help="multi-azimuth hillshade, lossless relief part, 15 arc-second zoom elevation if cached")


def land_share(land, bx):
    """the share of a box (x0, y0, x1, y1) that lies on `land` (pixel polygons; None = no land)"""
    if land is None or land.is_empty:
        return 0.0
    b = box(*bx)
    if not shapely.intersects(land, b):
        return 0.0
    return shapely.intersection(land, b).area / max(b.area, 1e-9)


def wet_ok(land, bx, at_anchor, size, s):
    """may a sea name's box go here? At its anchor with up to SEA_LAND_TOL of it on land; moved, only clear of
    land by a margin (italic glyphs overhang their measured box)"""
    if at_anchor:
        return land_share(land, bx) <= SEA_LAND_TOL
    g = max(2 * s, 0.15 * size)
    return land_share(land, (bx[0] - g, bx[1] - g, bx[2] + g, bx[3] + g)) == 0.0


def water_offsets(w, h, step, reach=(2.0, 3.0)):
    """where to try a sea name its anchor puts on land: offsets within reach (box widths, heights), nearest first"""
    nx, ny = int(reach[0] * w / step) + 1, int(reach[1] * h / step) + 1
    return sorted(((i * step, j * step) for i in range(-nx, nx + 1) for j in range(-ny, ny + 1) if i or j),
                  key=lambda t: (t[0] / max(w, 1)) ** 2 + (t[1] / max(h, 1)) ** 2)


def lat_of_v(v):
    return math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * v))))


LAT_TOP, LAT_BOTTOM = lat_of_v(V_TOP), lat_of_v(V_TOP + V_SPAN)


class Proj:
    """lon/lat (degrees) -> canvas pixels at scale k."""
    def __init__(self, k):
        self.k, self.w, self.h = k, W * k, H * k

    def x(self, lon):
        return (np.asarray(lon, dtype=float) + 180.0) / 360.0 * self.w

    def y(self, lat):
        lat = np.clip(np.asarray(lat, dtype=float), -85.0, 85.0)
        v = 0.5 - np.log(np.tan(np.pi / 4 + np.radians(lat) / 2)) / (2 * np.pi)
        return (v - V_TOP) / V_SPAN * self.h

    def geom(self, g):
        """shapely geometry in degrees -> geometry in pixels"""
        return shapely.transform(g, lambda c: np.column_stack([self.x(c[:, 0]), self.y(c[:, 1])]))


def polys_only(g):
    """the polygon pieces of a geometry (overlay operations can leave stray lines)"""
    from shapely.geometry import MultiPolygon
    ps = []
    def walk(x):                      # collections can nest (make_valid of a collection)
        if x.geom_type == "Polygon":
            if not x.is_empty:
                ps.append(x)
        elif hasattr(x, "geoms"):
            for y in x.geoms:
                walk(y)
    walk(g)
    return MultiPolygon(ps) if len(ps) != 1 else ps[0]


def load_zones(cache, land_deg, countries=()):
    """Time zones as (polygon, standard UTC offset in hours).
    On land: the current IANA zones from timezone-boundary-builder (ODbL - credit
    "OpenStreetMap contributors"), by standard (winter) offset.
    At sea: Natural Earth's time-zone chart (the classic straight-line design), each
    sea area given today's offset - the offset of the land it belongs to, or of the
    ocean zone under it when it has no land.
    Without the timezone-boundary-builder files, Natural Earth's 2012 layer as is."""
    ne = [(g, float(r["zone"])) for g, r in read_shp(cache, "ne_10m_time_zones") if r.get("zone") is not None]
    shp = sorted((cache / "tbb").glob("*.shp")) if (cache / "tbb").exists() else []
    if not shp:
        return [(g, z, {"zone": z}) for g, z in ne]
    from datetime import datetime
    from zoneinfo import ZoneInfo
    r = shapefile.Reader(str(shp[0]))
    geoms, offs = [], []
    for sr in r.iterShapeRecords():
        tzid = sr.record.as_dict()["tzid"]
        zi = ZoneInfo(tzid)
        off = min(zi.utcoffset(datetime(2026, 1, 15)), zi.utcoffset(datetime(2026, 7, 15))).total_seconds() / 3600
        offs.append(off)
        geoms.append(shapely.make_valid(shape(sr.shape.__geo_interface__)))
    # one simplification over the whole coverage keeps shared edges shared
    geoms = list(shapely.coverage_simplify(np.array(geoms, dtype=object), 0.01))
    by_off = {}
    for g, o in zip(geoms, offs):
        by_off.setdefault(o, []).append(g)
    tbb = {o: shapely.make_valid(unary_union(gs)) for o, gs in by_off.items()}
    for iso, off in OFFICIAL_COUNTRY_OFFSET.items():
        cg = unary_union([g for g, r in countries if r.get("ADM0_A3") == iso])
        if cg.is_empty:
            continue
        tbb = {o: (shapely.make_valid(g.difference(cg)) if o != off else g) for o, g in tbb.items()}
        tbb[off] = shapely.make_valid(unary_union([tbb.get(off, cg), cg]))
    tbb_prep = [(shapely.prepared.prep(g), o) for o, g in tbb.items()]
    land_prep = shapely.prepared.prep(land_deg)
    sea = {}
    for g, z0 in ne:
        for part in getattr(g, "geoms", [g]):
            if part.is_empty:
                continue
            off = None
            if land_prep.intersects(part):                     # the offset most of its land has today
                lp = part.intersection(land_deg)
                best = max(((lp.intersection(tg).area, o) for o, tg in tbb.items() if tg.intersects(lp)), default=(0, None))
                off = best[1]
            if off is None:
                pt = part.representative_point()
                off = next((o for pg, o in tbb_prep if pg.contains(pt)), z0)
            sp = shapely.make_valid(part.difference(land_deg))
            if not sp.is_empty:
                sea.setdefault(off, []).append(sp)
    out = []
    for off in sorted(set(tbb) | set(sea)):
        onland = tbb[off].intersection(land_deg) if off in tbb else None
        pieces = ([onland] if onland is not None and not onland.is_empty else []) + sea.get(off, [])
        if pieces:
            out.append((polys_only(shapely.make_valid(unary_union(pieces))), off, {"zone": off}))
    return out


def rank(rec, key, default=9):
    """a numeric attribute that may be 0 (0 is the most important rank, so never `or`)"""
    v = rec.get(key)
    return default if v is None else v


def read_shp(cache, name, keep=None):
    r = shapefile.Reader(str(cache / "ne" / f"{name}.shp"), encoding="utf-8", encodingErrors="replace")
    out = []
    for sr in r.iterShapeRecords():
        if sr.shape.shapeType == 0:
            continue
        rec = sr.record.as_dict()
        if keep and not keep(rec):
            continue
        out.append((shape(sr.shape.__geo_interface__), rec))
    return out


# ---------- relief raster ----------
def load_etopo(cache, zoom=False):
    """ETOPO 2022 (z, lat, lon); for a regional map with --relief-hq the 15 arc-second grid
    <cache>/etopo15s.nc (same layout, south first) when it is there - never downloaded"""
    import h5py
    fine = Path(cache) / "etopo15s.nc"
    f = h5py.File(fine if zoom and relief_hq() and fine.exists() else Path(cache) / "etopo60s.nc", "r")
    z, lat, lon = f["z"], f["lat"][:], f["lon"][:]
    return z, lat, lon


def sample_elevation(z, lat, lat_rows, lon_cols, deg_per_px):
    """elevation (metres) of a global south-first grid at every (row, column) of a map grid: the source
    blurred to the pixel size when it is finer, then one interpolation (cubic when it is coarser)"""
    N, M = z.shape
    d = 180.0 / N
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
    return ndimage.map_coordinates(src, [rr, cc], order=3 if f < 1 else 1, mode="nearest").astype(np.float32)


def shade_mix(shade, *a, **k):
    """a hillshade function's result; with --relief-hq the MULTI_AZIMUTH blend of it (`shade` takes az=), so a
    ridge running along the 315 degree light still shows. Flat ground stays 1.0 (the weights add up to 1)."""
    if not relief_hq():
        return shade(*a, **k)
    return sum(w * shade(*a, az=az, **k) for az, w in MULTI_AZIMUTH)


def relief(cache, P, land_mask):
    """ocean: depth colour x hillshade; land: grey hillshade (multiplied by the
    country colours in the SVG). Returns an RGB uint8 array (h, w, 3)."""
    t0 = time.time()
    z, lat, lon = load_etopo(cache)
    zs = np.asarray(z[:], dtype=np.float32)                        # (10800, 21600), lat ascending
    if lat[0] > lat[-1]:
        zs, lat = zs[::-1], lat[::-1]
    # columns: straight block mean onto the canvas width
    f = zs.shape[1] // P.w
    if f >= 1 and zs.shape[1] % P.w == 0:
        zc = zs.reshape(zs.shape[0], P.w, f).mean(axis=2)
    else:
        zc = ndimage.zoom(zs, (1, P.w / zs.shape[1]), order=1)
    del zs
    # rows: Mercator spacing -> map_coordinates with a light anti-alias blur
    rows = np.arange(P.h) + 0.5
    v = V_TOP + rows / P.h * V_SPAN
    lat_rows = np.degrees(np.arctan(np.sinh(np.pi * (1 - 2 * v))))
    src_row = (lat_rows - lat[0]) / (lat[1] - lat[0])
    zc = ndimage.gaussian_filter1d(zc, sigma=1.0, axis=0)
    cols = np.arange(P.w)
    rr, cc = np.meshgrid(src_row, cols, indexing="ij")
    e = ndimage.map_coordinates(zc, [rr, cc], order=1, mode="nearest").astype(np.float32)
    del zc, rr, cc
    # hillshade on the conformal grid: metres per pixel = 2*pi*R/w * cos(lat)
    m_per_px = (2 * math.pi * 6371000.0 / P.w) * np.cos(np.radians(lat_rows))[:, None]
    def shade(elev, exag, az=315.0, alt=45.0):
        gy, gx = np.gradient(elev * exag)
        gx, gy = gx / m_per_px, gy / m_per_px
        slope = np.arctan(np.hypot(gx, gy))
        aspect = np.arctan2(-gx, gy)
        a, zen = math.radians(az), math.radians(90 - alt)
        hs = math.cos(zen) * np.cos(slope) + math.sin(zen) * np.sin(slope) * np.cos(a - aspect)
        return hs / math.cos(zen)                                      # flat ground = 1.0
    ocean_hs = shade_mix(shade, np.minimum(e, 0), 12.0)
    land_hs = shade_mix(shade, np.maximum(e, 0), 9.0)
    # ocean colour by depth
    d = np.array([s[0] for s in DEPTH_RAMP], dtype=float)[::-1]
    cols_ = np.array([s[1] for s in DEPTH_RAMP], dtype=float)[::-1]
    depth = np.minimum(e, 0)
    rgb = np.stack([np.interp(depth, d, cols_[:, i]) for i in range(3)], axis=-1)
    k = np.clip(1 + 0.42 * (ocean_hs - 1), 0.6, 1.3)[..., None]
    ocean = np.clip(rgb * k, 0, 255)
    # land: grey, flat = 0.93, shadows darker, lit slopes up to 1.0
    g = np.clip(0.93 + 0.45 * (land_hs - 1), 0.55, 1.0)[..., None] * 255
    if land_mask.dtype == bool:
        out = np.where(land_mask[..., None], g, ocean).astype(np.uint8)
    else:                                                              # a land share per pixel (--relief-hq at output size)
        out = np.clip(g * land_mask[..., None] + ocean * (1 - land_mask[..., None]) + 0.5, 0, 255).astype(np.uint8)
    print(f"  relief {P.w}x{P.h} in {time.time() - t0:.0f} s", flush=True)
    return out


def raster_mask(geoms_px, P):
    im = Image.new("L", (P.w, P.h), 0)
    dr = ImageDraw.Draw(im)
    for g in geoms_px:
        for poly in getattr(g, "geoms", [g]):
            if poly.is_empty or poly.geom_type != "Polygon":
                continue
            dr.polygon([tuple(p) for p in np.asarray(poly.exterior.coords)], fill=255)
            for hole in poly.interiors:
                dr.polygon([tuple(p) for p in np.asarray(hole.coords)], fill=0)
    return np.asarray(im) > 127


# ---------- SVG helpers ----------
def fmt(v):
    return f"{v:.1f}".rstrip("0").rstrip(".")


def path_d(g):
    """shapely geometry (pixels) -> SVG path data"""
    parts = []
    def ring(coords, close):
        c = np.asarray(coords)
        if len(c) < 2:
            return
        parts.append("M" + " L".join(f"{fmt(x)} {fmt(y)}" for x, y in c) + (" Z" if close else ""))
    def walk(x):
        t = x.geom_type
        if t == "Polygon":
            ring(x.exterior.coords, True)
            for i in x.interiors:
                ring(i.coords, True)
        elif t == "LineString":
            ring(x.coords, False)
        elif t in ("MultiPolygon", "MultiLineString", "GeometryCollection"):
            for y in x.geoms:
                walk(y)
    walk(g)
    return " ".join(parts)


def esc(s):
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


class Labels:
    """greedy collision check on label boxes (pixels), hashed on a grid"""
    def __init__(self, w, h, cell=64):
        self.w, self.h, self.cell, self.grid = w, h, cell, {}

    def _cells(self, b):
        c = self.cell
        for i in range(int(b[0] // c), int(b[2] // c) + 1):
            for j in range(int(b[1] // c), int(b[3] // c) + 1):
                yield (i, j)

    def free(self, b, pad=2):
        x0, y0, x1, y1 = b
        if x0 < 0 or y0 < 0 or x1 > self.w or y1 > self.h:
            return False
        for k in self._cells((x0 - pad, y0 - pad, x1 + pad, y1 + pad)):
            for a in self.grid.get(k, ()):
                if not (x1 + pad < a[0] or a[2] + pad < x0 or y1 + pad < a[1] or a[3] + pad < y0):
                    return False
        return True

    def take(self, b):
        for k in self._cells(b):
            self.grid.setdefault(k, []).append(b)


FONT_FILES = {("Liberation Sans", ""): "LiberationSans-Regular.ttf", ("Liberation Sans", "bold"): "LiberationSans-Bold.ttf",
              ("Liberation Sans Narrow", ""): "LiberationSansNarrow-Regular.ttf",
              ("Liberation Serif", ""): "LiberationSerif-Regular.ttf", ("Liberation Serif", "italic"): "LiberationSerif-Italic.ttf"}
_FONTS = {}


def measure(text, family, size, style="", spacing=0.0):
    """advance width of a label in pixels, from the font itself"""
    from PIL import ImageFont
    key = (family, style, round(size * 4))
    if key not in _FONTS:
        _FONTS[key] = ImageFont.truetype(fontpath.find_font(FONT_FILES[(family, style)]), size=size)
    return _FONTS[key].getlength(text) + max(0, len(text) - 1) * spacing


def zigzag(line_px, step, amp):
    """a sawtooth along a line (pixels), for the date line"""
    c = np.asarray(line_px.coords)
    seg = np.diff(c, axis=0)
    ln = np.hypot(seg[:, 0], seg[:, 1])
    total = ln.sum()
    if total < step:
        return c
    s = np.arange(0, total, step / 2)
    cum = np.concatenate([[0], np.cumsum(ln)])
    pts = []
    for i, d in enumerate(s):
        j = min(np.searchsorted(cum, d, side="right") - 1, len(seg) - 1)
        tt = (d - cum[j]) / ln[j] if ln[j] else 0
        p = c[j] + seg[j] * tt
        nrm = np.array([-seg[j][1], seg[j][0]]) / (ln[j] or 1)
        off = amp if i % 2 else -amp
        pts.append(p + nrm * off)
    pts.append(c[-1])
    return np.array(pts)


# ---------- the oceanic style ----------
# Colours: our palette. Every country takes its Natural Earth MAPCOLOR7 colour
# (neighbours kept apart, a fallback when two would match), except the United
# States and its territories, pinned to moss.
PALETTE = {"moss": (127, 166, 83), "mustard": (224, 180, 76), "terracotta": (208, 120, 78), "violet": (143, 118, 196),
           "olive": (183, 166, 78), "rose": (217, 120, 138), "stone": (205, 184, 146), "apricot": (232, 154, 92),
           "fern": (95, 158, 90), "plum": (176, 104, 158), "wheat": (230, 207, 126), "rust": (191, 106, 68)}
BY_MAPCOLOR7 = {1: "moss", 2: "mustard", 3: "terracotta", 4: "violet", 5: "olive", 6: "rose", 7: "stone"}
FALLBACK = ["mustard", "terracotta", "moss", "rose", "olive", "wheat", "violet", "stone", "apricot", "fern", "plum", "rust"]
FIXED = {iso: "moss" for iso in ("USA", "PRI", "VIR", "GUM", "MNP", "ASM", "UMI")}


def colour_countries(countries):
    """FIXED first, then each other country its Natural Earth MAPCOLOR7 colour
    unless a neighbour already has it (then the first free fallback colour)"""
    from shapely.strtree import STRtree
    geoms = [g for g, r in countries]
    tree = STRtree(geoms)
    isos = [r.get("ADM0_A3") for g, r in countries]
    col = {}
    for i, iso in enumerate(isos):
        if iso in FIXED:
            col[i] = FIXED[iso]
    order = sorted((i for i in range(len(isos)) if i not in col), key=lambda i: -geoms[i].area)
    for i in order:
        nb = {col[j] for j in tree.query(geoms[i].buffer(0.05), predicate="intersects") if j != i and j in col}
        want = BY_MAPCOLOR7.get(int(countries[i][1].get("MAPCOLOR7") or 1), "moss")
        col[i] = want if want not in nb else next((c for c in FALLBACK if c not in nb), want)
    clashes = [(isos[i], isos[j]) for i in range(len(isos)) for j in tree.query(geoms[i].buffer(0.05), predicate="intersects")
               if i < j and col[i] == col[j] and isos[i] != isos[j]]
    return [PALETTE[col[i]] for i in range(len(isos))], clashes


# countries shown on their official national time rather than their IANA zones
# (Xinjiang keeps UTC+6 locally, Asia/Urumqi; China's official time is UTC+8)
OFFICIAL_COUNTRY_OFFSET = {"CHN": 8.0}
# The parts of the map, bottom to top; each is its own image so a display can turn
# it off. "multiply" parts are blended with what is below them.
PARTS = [("relief", "Ocean floor & relief", "normal"), ("fills", "Country colours", "multiply"),
         ("water", "Lakes & rivers", "normal"), ("states", "State & province lines", "normal"),
         ("borders", "Borders & coastlines", "normal"), ("lines", "Tropics & polar circles", "normal"),
         ("meridian", "Prime meridian", "normal"), ("tzlines", "Time-zone boundaries", "normal"),
         ("idl", "International Date Line", "normal"), ("scales", "Longitude scales", "normal"),
         ("waternames", "Ocean & sea names", "normal"), ("countrynames", "Country names", "normal"),
         ("features", "Islands, capes & peaks", "normal"), ("cities", "Cities", "normal"), ("letters", "Zone letters", "normal")]


def build_oceanic(cache, out, K):
    P = Proj(K)
    s = K                                   # px scale for sizes given at 3600 wide
    fl = label_floor()                      # --label-floor: every name at least LABEL_FLOOR, crowded ones thinned
    F = (lambda z: max(z, LABEL_FLOOR * s)) if fl else (lambda z: z)
    parts = {pid: [] for pid, _, _ in PARTS}
    print("loading Natural Earth", flush=True)
    frame = box(-180, max(LAT_BOTTOM - 2, -85), 180, min(LAT_TOP + 2, 85))
    countries = read_shp(cache, "ne_10m_admin_0_countries")
    land_deg = unary_union([g for g, _ in countries]).intersection(frame)
    land_px = shapely.make_valid(P.geom(land_deg))
    lakes = read_shp(cache, "ne_10m_lakes", lambda r: rank(r, "scalerank", 9) <= 6)
    zones = load_zones(cache, land_deg, countries)
    print(f"  {len(zones)} time-zone offsets", flush=True)
    geolines = read_shp(cache, "ne_10m_geographic_lines")
    borders = read_shp(cache, "ne_10m_admin_0_boundary_lines_land")
    STATE_COUNTRIES = {"USA", "CAN", "AUS", "RUS", "BRA", "CHN", "IND", "MEX", "ARG", "KAZ"}
    states = read_shp(cache, "ne_10m_admin_1_states_provinces_lines", lambda r: r.get("ADM0_A3") in STATE_COUNTRIES)
    rivers = read_shp(cache, "ne_10m_rivers_lake_centerlines", lambda r: rank(r, "scalerank", 9) <= 5)
    places = read_shp(cache, "ne_10m_populated_places", lambda r: rank(r, "SCALERANK", 9) <= 7 or r.get("FEATURECLA") == "Admin-0 capital")
    marine = read_shp(cache, "ne_10m_geography_marine_polys", lambda r: rank(r, "scalerank", 9) <= 6)
    feat_pts = read_shp(cache, "ne_10m_geography_regions_points", lambda r: r.get("featurecla") in ("island", "cape", "island group") and rank(r, "scalerank", 9) <= 6)
    feat_polys = read_shp(cache, "ne_10m_geography_regions_polys",
                          lambda r: r.get("FEATURECLA") in ("Island", "Island group", "Range/mtn", "Desert", "Peninsula", "Pen/cape") and rank(r, "SCALERANK", 9) <= 4)
    peaks = read_shp(cache, "ne_10m_geography_regions_elevation_points", lambda r: r.get("featurecla") == "mountain" and rank(r, "scalerank", 9) <= 2)

    print("relief", flush=True)
    land_mask = raster_mask([land_px], P)
    rel = relief(cache, P, land_mask)
    (out / "oceanic").mkdir(exist_ok=True)
    Image.fromarray(rel).save(out / f"oceanic-relief@{K}x.png")

    # country fills
    fill_cols, clashes = colour_countries(countries)
    if clashes:
        print(f"  WARNING neighbours with the same colour: {clashes}", flush=True)
    for (g, r), c in zip(countries, fill_cols):
        gp = P.geom(g.intersection(frame))
        if not gp.is_empty:
            parts["fills"].append(f'<path fill="rgb{c}" d="{path_d(gp)}"/>')
    # lakes and rivers
    parts["water"].append(f'<g fill="rgb{LAKE}" stroke="#1a3d66" stroke-width="{0.4 * s}">')
    for g, r in lakes:
        parts["water"].append(f'<path d="{path_d(P.geom(g.intersection(frame)))}"/>')
    parts["water"].append(f'</g><g fill="none" stroke="#2d6fc0" stroke-width="{0.6 * s}" stroke-linejoin="round">')
    for g, r in rivers:
        parts["water"].append(f'<path d="{path_d(P.geom(g.intersection(frame)))}"/>')
    parts["water"].append("</g>")
    # states, borders, coast
    parts["states"].append(f'<g fill="none" stroke="#2e2e2e" stroke-width="{0.5 * s}" stroke-linejoin="round">')
    for g, r in states:
        parts["states"].append(f'<path d="{path_d(P.geom(g.intersection(frame)))}"/>')
    parts["states"].append("</g>")
    parts["borders"].append(f'<path fill="none" stroke="#222" stroke-width="{0.7 * s}" stroke-linejoin="round" d="{path_d(land_px.boundary)}"/>')
    parts["borders"].append(f'<g fill="none" stroke="{INK}" stroke-width="{1.0 * s}" stroke-linejoin="round">')
    for g, r in borders:
        parts["borders"].append(f'<path d="{path_d(P.geom(g.intersection(frame)))}"/>')
    parts["borders"].append("</g>")

    # tropics, polar circles, equator (dashed, with their names)
    parts["lines"].append(f'<g fill="none" stroke="{INK}" stroke-width="{0.8 * s}" stroke-dasharray="{7 * s} {5 * s}">')
    line_lats = {}
    for g, r in geolines:
        nm = (r.get("name") or "")
        if "Date" in nm:
            continue
        gi = g.intersection(frame)
        if gi.is_empty:
            continue
        line_lats[nm] = gi.bounds[1]
        parts["lines"].append(f'<path d="{path_d(P.geom(gi))}"/>')
    parts["lines"].append("</g>")
    line_names = []                         # with the floor: placed last, where there is room (the lowest rank)
    for nm, lat_l in line_lats.items():
        for lon in (-172, -118, -32, 58, 150):
            x, y = float(P.x(lon)), float(P.y(lat_l))
            if fl:
                line_names.append((x, y - 3 * s, nm.upper()))
                continue
            parts["lines"].append(f'<text x="{fmt(x)}" y="{fmt(y - 3 * s)}" font-family="Liberation Sans" font-size="{7 * s}" fill="{INK}">{esc(nm.upper())}</text>')
    x0 = float(P.x(0))
    parts["meridian"].append(f'<line x1="{fmt(x0)}" y1="0" x2="{fmt(x0)}" y2="{P.h}" stroke="{MERIDIAN}" stroke-width="{MERIDIAN_WIDTH * s}" stroke-linecap="round" stroke-dasharray="0 {MERIDIAN_GAP * s}"/>')

    # ---------- time zones ----------
    edges = []
    for g, zv, r in zones:
        for poly in getattr(g, "geoms", [g]):
            c = np.asarray(poly.exterior.coords)
            cur = [c[0]]
            for a, bb in zip(c[:-1], c[1:]):
                on_frame = (abs(a[0]) > 179.999 and abs(bb[0]) > 179.999 and abs(a[0] - bb[0]) < 1e-6) or (abs(a[1]) > 84 and abs(bb[1]) > 84)
                if on_frame:
                    if len(cur) > 1:
                        edges.append(LineString(cur))
                    cur = [bb]
                else:
                    cur.append(bb)
            if len(cur) > 1:
                edges.append(LineString(cur))
    tz_lines = unary_union(edges).intersection(frame).difference(land_deg.boundary.buffer(0.03))
    parts["tzlines"].append(f'<path fill="none" stroke="{INK}" stroke-width="{1.25 * s}" stroke-linejoin="round" d="{path_d(P.geom(tz_lines))}"/>')

    # International Date Line: Natural Earth's line (one continuous path with the
    # Aleutian, Kiribati, Samoa and Tokelau detours), drawn as a sawtooth. Where it
    # runs along 180 it is drawn at both map edges, which meet when the map wraps.
    idl_px = []
    for g, r in geolines:
        if "Date" not in (r.get("name") or ""):
            continue
        for ln in getattr(g, "geoms", [g]):
            c = np.asarray(ln.coords)
            cut = np.nonzero(np.abs(np.diff(c[:, 0])) > 180)[0] + 1       # jumps across 180 start a new piece
            for piece in np.split(c, cut):
                if len(piece) < 2:
                    continue
                piece = piece[(piece[:, 1] > LAT_BOTTOM - 3) & (piece[:, 1] < LAT_TOP + 3)]
                if len(piece) < 2:
                    continue
                lp = LineString(np.column_stack([P.x(piece[:, 0]), P.y(piece[:, 1])]))
                for off in (-P.w, 0, P.w):
                    idl_px.append(shapely.affinity.translate(lp, xoff=off))
                zz = zigzag(lp, 11 * s, 3.6 * s)
                for off in (-P.w, 0, P.w):
                    parts["idl"].append(f'<path fill="none" stroke="{INK}" stroke-width="{4.2 * s}" stroke-linejoin="miter" d="M' +
                                        " L".join(f"{fmt(a + off)} {fmt(b)}" for a, b in zz) + '"/>')
    idl_keepout = unary_union(idl_px).buffer(8 * s) if idl_px else None

    # one longitude ruler along the bottom edge: a baseline, a tick every 5 degrees (longer
    # every 15) and a label every 15 degrees, centred on its tick
    base = P.h - 7 * s
    ticks = []
    for d in range(-180, 181, 5):
        x = float(P.x(d))
        ticks.append(f"M{fmt(x)} {fmt(base)}V{fmt(base - (10 if d % 15 == 0 else 5) * s)}")
    parts["scales"].append(f'<path fill="none" stroke="{INK}" stroke-width="{1.2 * s}" d="M0 {fmt(base)}H{P.w}{"".join(ticks)}"/>')
    for d in range(-180, 180, 15):
        txt = "180°" if d == -180 else ("0°" if d == 0 else f"{abs(d)}°{'W' if d < 0 else 'E'}")
        x = float(P.x(d)) + (4 * s if d == -180 else 0)
        anchor = "start" if d == -180 else "middle"
        parts["scales"].append(f'<text x="{fmt(x)}" y="{fmt(base - 13 * s)}" font-family="Liberation Sans" font-weight="bold" font-size="{F(12 * s)}" '
                               f'text-anchor="{anchor}" fill="{INK}" stroke="#ffffff" stroke-width="{2.2 * s}" stroke-opacity="0.75" paint-order="stroke">{txt}</text>')

    L = Labels(P.w, P.h)
    # with the floor the ruler labels are 19.5 px, so the margin letters sit 7 px higher (still inside the
    # bottom 60 px strip O-1 asks for) and everything else keeps 12 px further off
    strip_top, land_top, margin_dy = (base - 62 * s, base - 75 * s, 47) if fl else (base - 50 * s, base - 60 * s, 40)
    L.take((0, strip_top, P.w, P.h))              # names keep off the ruler and the margin letters
    # ---------- zone letters ----------
    def zone_label(zv):
        """(label, odd): a whole-hour zone's letter, or for any other zone its real UTC
        offset (\u22129:30, +5:45, +13) with odd=True"""
        if zv == int(zv) and abs(zv) <= 12:
            return ZONE_LETTERS.get(int(zv), "?"), False
        h, m = divmod(round(abs(zv) * 60), 60)
        return ("\u2212" if zv < 0 else "+") + str(h) + (f":{m:02d}" if m else ""), True

    from shapely import prepared
    big = 32 * s
    letters = []
    def near_same(x, y, label, odd, dist, boxed=False):
        return any(l == label and e == odd and bx == boxed and math.hypot(x - a, y - b) < dist for a, b, l, e, bx in letters)
    def bands(q, cell=340 * s):
        """a large land area gets a letter per cell of a grid, repeated across big zones"""
        q = polys_only(shapely.make_valid(q))
        x0, y0, x1, y1 = q.bounds
        nx, ny = max(1, round((x1 - x0) / cell)), max(1, round((y1 - y0) / cell))
        if nx == 1 and ny == 1:
            return [q]
        out_ = []
        for i in range(nx):
            for j in range(ny):
                cut = polys_only(q.intersection(box(x0 + i * (x1 - x0) / nx, y0 + j * (y1 - y0) / ny, x0 + (i + 1) * (x1 - x0) / nx, y0 + (j + 1) * (y1 - y0) / ny)))
                out_.extend(t for t in getattr(cut, "geoms", [cut]) if not t.is_empty)
        return out_
    for g, zv, r in sorted(zones, key=lambda t: -t[0].area):
        label, odd = zone_label(zv)
        gp = polys_only(shapely.make_valid(P.geom(g.intersection(frame))))
        for part in sorted(getattr(gp, "geoms", [gp]), key=lambda t: -t.area):     # mainland before islands
            if part.is_empty or part.geom_type != "Polygon":
                continue
            landpart = polys_only(shapely.make_valid(part.intersection(land_px).intersection(box(0, 0, P.w, land_top))))   # land letters stay above the margin strip
            pieces = sorted([q for q in getattr(landpart, "geoms", [landpart]) if not q.is_empty], key=lambda t: -t.area)
            placed = False
            for q in pieces:
                if q.area < (85 * s) ** 2:
                    break
                placed = True
                for qb in sorted(bands(q), key=lambda t: -t.area):
                    if qb.area < (85 * s) ** 2:
                        continue
                    pt = polylabel(qb, tolerance=2 * s)
                    if not near_same(pt.x, pt.y, label, odd, 200 * s):
                        letters.append((pt.x, pt.y, label, odd, False))
            if placed:
                continue
            if odd:                        # half-hour and +13/+14 zones: always labelled
                pt = polylabel(part, tolerance=2 * s)
                boxed = part.area < (90 * s) ** 2 and not (pieces and pieces[0].area > (40 * s) ** 2)   # a real island: unboxed
                if not near_same(pt.x, pt.y, label, odd, 200 * s, boxed) and not near_same(pt.x, pt.y, label, odd, 200 * s, not boxed):
                    letters.append((pt.x, pt.y, label, odd, boxed))
            elif pieces and part.area >= (120 * s) ** 2 and sum(q.area for q in pieces) >= (45 * s) ** 2:
                # land too small for a letter of its own (Japan, island arcs): letter the
                # zone's sea around it
                pt = polylabel(part, tolerance=2 * s)
                if not near_same(pt.x, pt.y, label, odd, 200 * s):
                    letters.append((pt.x, pt.y, label, odd, False))
            elif pieces:
                # a box only for an island far from the rest of its own zone (St Pierre,
                # Howland), not one just off its own coast (Anticosti)
                others = [q for q in getattr(gp, "geoms", [gp]) if q is not part and q.geom_type == "Polygon" and q.area > (30 * s) ** 2]
                if any(q.distance(part) < 70 * s for q in others):
                    continue
                pt = polylabel(part, tolerance=2 * s) if part.area < (30 * s) ** 2 else pieces[0].centroid
                if not near_same(pt.x, pt.y, label, odd, 150 * s, True):
                    letters.append((pt.x, pt.y, label, odd, True))
    # Zone letters along the bottom margin, the way standard time-zone charts label them: one per
    # whole-hour zone, centred on its 15-degree band just above the longitude ruler (the two
    # half-bands at the date line get theirs at the map edges). The open sea carries no letters.
    margin_y = base - margin_dy * s                # clear of the ruler labels below
    margin = []
    for n in range(-12, 13):
        lon = -176.25 if n == -12 else (176.25 if n == 12 else n * 15)
        margin.append((float(P.x(lon)), margin_y, ZONE_LETTERS.get(n, "?"), False, False))
    # with the floor the strip (which O-1 needs whole) is placed first and every other letter gives way to
    # what is already placed; otherwise the strip goes last, as signed off
    letters = margin + letters if fl else letters + margin
    n_margin = len(margin) if fl else 0
    def off_idl(x, y, w, h):
        """nudge a label box (centred on x, y) off the date line"""
        if idl_keepout is None or not idl_keepout.intersects(box(x - w / 2, y - h / 2, x + w / 2, y + h / 2)):
            return x, y
        for r_ in (12, 24, 36, 50, 65, 80, 100):
            for ang in range(0, 360, 30):
                nx, ny = x + r_ * s * math.cos(math.radians(ang)), y + r_ * s * math.sin(math.radians(ang))
                if not idl_keepout.intersects(box(nx - w / 2, ny - h / 2, nx + w / 2, ny + h / 2)):
                    return nx, ny
        return x, y
    land_prep = prepared.prep(land_px.buffer(3 * s))
    tz_prep = prepared.prep(P.geom(tz_lines))          # tested against a letter box grown by 10 px
    def leader_spot(ix, iy, w, h):
        """open water near an island for its letter: the first of 16 directions, at a
        growing distance, where the letter box touches no land, no other letter and not
        the date line"""
        for r_ in (58, 74, 92):
            for k_ in range(16):
                ang = math.radians(-45 - 22.5 * k_)               # start up and to the right
                cx, cy = ix + r_ * s * math.cos(ang), iy + r_ * s * math.sin(ang)
                b = box(cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2)
                if cx - w / 2 < 0 or cx + w / 2 > P.w or cy - h / 2 < 0 or cy + h / 2 > strip_top:
                    continue                                   # on the canvas, above the margin strip
                if land_prep.intersects(b) or tz_prep.intersects(b.buffer(10 * s)) or (idl_keepout is not None and idl_keepout.intersects(b)):
                    continue
                if any(abs(cx - a) < (w + 30 * s) / 2 and abs(cy - b_) < (h + 30 * s) / 2 for a, b_, *_ in placed_letters):
                    continue
                if fl and not L.free((cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2), pad=2 * s):
                    continue
                return cx, cy
        return ix, min(iy, strip_top - h / 2)                 # nowhere clear: on the island itself
    def letter_box(x, y, txt, fs):
        wl = measure(txt, "Liberation Sans", fs, "bold")
        return (x - wl / 2, y - fs * 0.5, x + wl / 2, y + fs * 0.45)
    placed_letters = []
    for i_, (x, y, label, odd, boxed) in enumerate(letters):
        txt = label
        if boxed and y > base - 60 * s:
            continue                                   # an island down in the margin strip: its zone's letter is already there
        if boxed:
            fs = 24 * s
            w_ = measure(txt, "Liberation Sans", fs, "bold")
            cx, cy = leader_spot(x, y, w_ + 6 * s, fs)
            if fl:                                     # thinned: a letter that finds no free spot is left out
                if not L.free(letter_box(cx, cy, txt, fs), pad=2 * s):
                    continue
                L.take(letter_box(cx, cy, txt, fs))
            placed_letters.append((cx, cy, label, odd, (x, y)))
            continue
        else:
            fs = big if not odd else 24 * s
            x, y = off_idl(x, y - fs * 0.07, measure(txt, "Liberation Sans", fs, "bold"), fs * 0.95)
            y += fs * 0.07
        if fl and i_ >= n_margin:                      # the margin strip has its own reserved band
            if not L.free(letter_box(x, y, txt, fs), pad=2 * s):
                continue
            L.take(letter_box(x, y, txt, fs))
        placed_letters.append((x, y, label, odd, boxed))
    for x, y, label, odd, boxed in placed_letters:
        txt = label
        if boxed:
            # a far-off island's letter sits in open water beside it, with a thin leader line
            # from the letter's edge to the island
            ix, iy = boxed
            fs = 24 * s
            wl = measure(txt, "Liberation Sans", fs, "bold")
            dx, dy = ix - x, iy - y
            dist = math.hypot(dx, dy) or 1
            gap = max(wl, fs * 0.72) / 2 + 3 * s
            sx, sy = x + dx / dist * gap, y + dy / dist * gap
            ex, ey = ix - dx / dist * 4 * s, iy - dy / dist * 4 * s
            parts["letters"].append(f'<line x1="{fmt(sx)}" y1="{fmt(sy)}" x2="{fmt(ex)}" y2="{fmt(ey)}" stroke="{INK}" stroke-width="{1.5 * s}" stroke-linecap="round"/>')
            parts["letters"].append(f'<text x="{fmt(x)}" y="{fmt(y + fs * 0.36)}" font-family="Liberation Sans" font-weight="bold" font-size="{fs}" text-anchor="middle" fill="{INK}">{esc(txt)}</text>')
            L.take((x - wl / 2, y - fs * 0.5, x + wl / 2, y + fs * 0.45))
        else:
            fs = big if not odd else 24 * s
            parts["letters"].append(f'<text x="{fmt(x)}" y="{fmt(y + fs * 0.36)}" font-family="Liberation Sans" font-weight="bold" font-size="{fs}" text-anchor="middle" fill="{INK}">{esc(txt)}</text>')
            wl = measure(txt, "Liberation Sans", fs, "bold")
            L.take((x - wl / 2, y - fs * 0.5, x + wl / 2, y + fs * 0.45))
        # letters leave room: names placed later avoid them

    # ---------- names ----------
    # Placed in priority order; each takes its box so later ones avoid it.
    SEA_INK, LAND_INK, RELIEF_INK = "#0b1c33", "#1b1b1b", "#4a3016"
    def put_text(part, x, y, txt, fam, size, style="", spacing=0.0, anchor="start", fill=LAND_INK):
        weight = ' font-weight="bold"' if style == "bold" else ""
        ital = ' font-style="italic"' if style == "italic" else ""
        sp = f' letter-spacing="{fmt(spacing)}"' if spacing else ""
        parts[part].append(f'<text x="{fmt(x)}" y="{fmt(y)}" font-family="{fam}" font-size="{fmt(size)}"{weight}{ital}{sp} '
                           f'text-anchor="{anchor}" fill="{fill}">{esc(txt)}</text>')

    if fl:
        shapely.prepare(land_px)

    def block(part, cx, cy, lines, fam, size, style="", spacing=0.0, fill=LAND_INK, lead=1.3, force=False, nudge=True, wet=False):
        """centred multi-line label; tries nearby spots; returns True if placed. With the floor: never
        forced, and a `wet` (sea) name whose box is on land past SEA_LAND_TOL moves fully onto water
        within reach, or is left out"""
        if fl:
            size, spacing, force = F(size), spacing * F(size) / size, False
        ws = [measure(l, fam, size, style, spacing) for l in lines]
        w, h = max(ws), len(lines) * size * lead
        spots = [(0, dy) for dy in ((0, size * 1.6, -size * 1.6, size * 3.2, -size * 3.2) if nudge else (0,))]
        if fl and wet:
            spots += [o for o in water_offsets(w, h, max(size * 0.5, 5 * s)) if o not in spots]
        for k_, (dx, dy) in enumerate(spots):
            bx = (cx + dx - w / 2, cy + dy - h / 2, cx + dx + w / 2, cy + dy + h / 2)
            if fl and wet and not wet_ok(land_px, bx, k_ == 0, size, s):
                continue
            if force or L.free(bx, pad=max(2 * s, size * 0.45)):
                L.take(bx)
                for i, line in enumerate(lines):
                    # letter-spacing adds after each glyph: shift left by half of it to stay centred
                    put_text(part, cx + dx - (spacing / 2 if spacing else 0), cy + dy - h / 2 + (i + 0.78) * size * lead, line, fam, size, style, spacing, "middle", fill)
                return True
        return False

    def point_label(part, x, y, txt, fam, size, style="", fill=LAND_INK, gap=4.0):
        """a label beside a point: right, left, then the six other positions"""
        size = F(size)
        w, h = measure(txt, fam, size, style), size * 1.0
        g = gap * s
        cands = [(x + g, y - h * 0.55), (x - g - w, y - h * 0.55), (x + g * 0.7, y - g * 0.5 - h), (x + g * 0.7, y + g * 0.5),
                 (x - w / 2, y - g - h), (x - w / 2, y + g), (x - g * 0.7 - w, y - g * 0.5 - h), (x - g * 0.7 - w, y + g * 0.5)]
        for bx0, by0 in cands:
            bx = (bx0, by0, bx0 + w, by0 + h)
            if L.free(bx, pad=1):
                L.take(bx)
                put_text(part, bx0, by0 + h * 0.8, txt, fam, size, style, fill=fill)
                return True
        return False

    def poly_anchor(g):
        gp = P.geom(g.intersection(frame))
        if gp.is_empty:
            return None
        big_poly = max(getattr(gp, "geoms", [gp]), key=lambda q: q.area)
        return polylabel(big_poly, tolerance=3 * s) if big_poly.geom_type == "Polygon" else big_poly.centroid

    # 1 oceans: fixed anchors, spaced italic capitals over three lines (always drawn)
    OCEANS = {"North Pacific Ocean": (-158, 24), "South Pacific Ocean": (-128, -38), "North Atlantic Ocean": (-42, 34),
              "South Atlantic Ocean": (-18, -32), "INDIAN OCEAN": (78, -27), "Indian Ocean": (78, -27)}
    for g, r in marine:
        nm = (r.get("name") or "").strip()
        if (r.get("featurecla") or "").lower() == "ocean" and nm in OCEANS:
            lon, lat = OCEANS[nm]
            block("waternames", float(P.x(lon)), float(P.y(lat)), nm.upper().split(), "Liberation Serif", 16 * s, "italic", 26 * s,
                  SEA_INK, lead=2.2, force=True, wet=True)

    # 2 countries, big first: spaced serif capitals for the largest, sans for the rest
    ranked = sorted(countries, key=lambda t: (t[1].get("LABELRANK") or 9, -(t[0].area)))
    def country_names(lo, hi):
        for g, r in ranked:
            rank = r.get("LABELRANK") or 9
            if not (lo <= rank <= hi):
                continue
            lx, ly = r.get("LABEL_X"), r.get("LABEL_Y")
            if lx is None or not (LAT_BOTTOM < ly < LAT_TOP):
                continue
            nm = (r.get("NAME") or "").upper()
            x, y = float(P.x(lx)), float(P.y(ly))
            area = P.geom(g.intersection(frame)).area / (s * s)          # at 3600 wide
            if area < 25 ** 2:
                continue                                                  # too small to name
            if area < 70 ** 2:
                rank = max(rank, 6)
            if rank <= 2:
                block("countrynames", x, y, [nm], "Liberation Serif", 16 * s, "", 9 * s)
            elif rank <= 3:
                block("countrynames", x, y, [nm], "Liberation Serif", 11 * s, "", 3 * s)
            elif rank <= 5:
                block("countrynames", x, y, [nm], "Liberation Sans", 8 * s, "", 0.6 * s)
            else:
                block("countrynames", x, y, [nm], "Liberation Sans", 6.5 * s, "", 0.3 * s)
    country_names(0, 3)

    # 3 cities: capitals first (in capitals, ringed dot), then by rank; dots are reserved too
    def cities(pred, size_of):
        for g, r in sorted(places, key=lambda t: (t[1].get("FEATURECLA") != "Admin-0 capital", t[1].get("SCALERANK") or 9, -(t[1].get("POP_MAX") or 0))):
            if not pred(r):
                continue
            lat, lon = r.get("LATITUDE"), r.get("LONGITUDE")
            if lat is None or not (LAT_BOTTOM < lat < LAT_TOP):
                continue
            cap = r.get("FEATURECLA") == "Admin-0 capital"
            nm = (r.get("NAMEASCII") or r.get("NAME") or "")
            nm = nm.upper() if cap else nm
            x, y = float(P.x(lon)), float(P.y(lat))
            dot = (x - 2 * s, y - 2 * s, x + 2 * s, y + 2 * s)
            if not L.free(dot, pad=0):
                continue
            if not point_label("cities", x, y, nm, "Liberation Sans Narrow", size_of(r), fill="#111"):
                continue
            L.take(dot)
            parts["cities"].append(f'<circle cx="{fmt(x)}" cy="{fmt(y)}" r="{fmt(1.8 * s)}" fill="none" stroke="{INK}" stroke-width="{0.6 * s}"/>')
            if cap:
                parts["cities"].append(f'<circle cx="{fmt(x)}" cy="{fmt(y)}" r="{fmt(0.8 * s)}" fill="{INK}"/>')
    cities(lambda r: r.get("FEATURECLA") == "Admin-0 capital", lambda r: 8.8 * s)

    # 4 seas, gulfs and bays: italic capitals
    for g, r in sorted(marine, key=lambda t: rank(t[1], "scalerank")):
        cls = (r.get("featurecla") or "").lower()
        nm = (r.get("name") or "").strip()
        if cls == "ocean" or not nm or rank(r, "scalerank", 9) > 4:
            continue
        p = poly_anchor(g)
        if p is not None:
            block("waternames", p.x, p.y, [nm.upper()], "Liberation Serif", (8.5 if cls == "sea" else 7.5) * s, "italic", 1.2 * s, SEA_INK, wet=True)
    country_names(4, 6)
    cities(lambda r: rank(r, "SCALERANK", 9) <= 3, lambda r: 8.5 * s)

    # 5 islands, capes, ranges, deserts, peaks
    for g, r in sorted(feat_polys, key=lambda t: rank(t[1], "SCALERANK")):
        cls, nm = r.get("FEATURECLA"), (r.get("NAME") or "").strip()
        p = poly_anchor(g) if nm else None
        if p is None:
            continue
        if cls in ("Range/mtn", "Desert"):
            block("features", p.x, p.y, [nm.upper()], "Liberation Serif", 7.5 * s, "", 2.5 * s, RELIEF_INK, nudge=False)
        elif cls == "Island group":
            block("features", p.x, p.y, [nm], "Liberation Serif", 7.5 * s, "italic", 0.8 * s, SEA_INK, nudge=False)
        else:
            block("features", p.x, p.y, [nm], "Liberation Serif", 7 * s, "italic", 0, LAND_INK, nudge=False)
    for g, r in sorted(feat_pts, key=lambda t: rank(t[1], "scalerank")):
        nm = (r.get("name") or "").strip()
        lon, lat = r.get("long_x"), r.get("lat_y")
        if not nm or lon is None or not (LAT_BOTTOM < lat < LAT_TOP):
            continue
        point_label("features", float(P.x(lon)), float(P.y(lat)), nm, "Liberation Serif", 7 * s, "italic", SEA_INK, gap=2.5)
    for g, r in sorted(peaks, key=lambda t: -(t[1].get("elevation") or 0)):
        nm, lon, lat, elev = (r.get("name") or "").strip(), r.get("long_x"), r.get("lat_y"), r.get("elevation")
        if not nm or lon is None or not (LAT_BOTTOM < lat < LAT_TOP):
            continue
        x, y = float(P.x(lon)), float(P.y(lat))
        txt = f"{nm} {round(elev * 3.28084):,} ft" if elev else nm            # US units
        if point_label("features", x, y, txt, "Liberation Sans Narrow", 7 * s, "", RELIEF_INK, gap=4):
            t = 2.6 * s
            parts["features"].append(f'<path d="M{fmt(x)} {fmt(y - t)} L{fmt(x + t)} {fmt(y + t * 0.8)} L{fmt(x - t)} {fmt(y + t * 0.8)} Z" fill="{RELIEF_INK}"/>')

    # 6 smaller seas and bays, then the rest of the cities, smaller
    for g, r in sorted(marine, key=lambda t: rank(t[1], "scalerank")):
        cls = (r.get("featurecla") or "").lower()
        nm = (r.get("name") or "").strip()
        if cls == "ocean" or not nm or rank(r, "scalerank", 9) <= 4:
            continue
        p = poly_anchor(g)
        if p is not None:
            block("waternames", p.x, p.y, [nm], "Liberation Serif", 7 * s, "italic", 0.5 * s, SEA_INK, nudge=False, wet=True)
    cities(lambda r: 4 <= rank(r, "SCALERANK", 9) <= 7, lambda r: (7.6 if rank(r, "SCALERANK", 9) <= 5 else 6.8) * s)
    # 7 with the floor: the tropic and circle names last, each where it is free (above its line, else below)
    for x, y, txt in line_names:
        size = F(7 * s)
        w = measure(txt, "Liberation Sans", size)
        for by in (y, y + 3 * s + size + 6 * s):              # baseline 3 px above the line, or the text just under it
            bx = (x, by - size * 0.8, x + w, by + size * 0.2)
            if L.free(bx, pad=2 * s):
                L.take(bx)
                parts["lines"].append(f'<text x="{fmt(x)}" y="{fmt(by)}" font-family="Liberation Sans" font-size="{fmt(size)}" fill="{INK}">{esc(txt)}</text>')
                break
    print(f"  labels: {sum(len(v) for k, v in parts.items() if k in ('waternames', 'countrynames', 'cities', 'features'))} elements", flush=True)

    # ---------- write: one SVG with every part as a group, plus one image per part ----------
    import resvg_py
    head = f'<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" width="{P.w}" height="{P.h}" viewBox="0 0 {P.w} {P.h}">'
    whole = [head, f'<image id="relief" x="0" y="0" width="{P.w}" height="{P.h}" xlink:href="oceanic-relief@{K}x.png"/>']
    manifest = []
    for pid, label, blend in PARTS:
        if pid == "relief" and relief_hq():
            # --relief-hq: the part a display loads is drawn straight at output size (resampled once from the
            # source, not drawn k times larger and shrunk) and stored lossless; the coast blends by land share
            part = rel if K == 1 else relief(cache, Proj(1), land_mask.reshape(H, K, W, K).mean(axis=(1, 3), dtype=np.float32))
            Image.fromarray(part).save(out / "oceanic" / "relief.webp", "WEBP", lossless=True, method=6)
            manifest.append({"id": pid, "label": label, "blend": blend, "url": "relief.webp"})
            continue
        if pid == "relief":
            Image.fromarray(rel).resize((W, H), Image.LANCZOS).save(out / "oceanic" / "relief.webp", "WEBP", quality=90, method=6)
            manifest.append({"id": pid, "label": label, "blend": blend, "url": "relief.webp"})
            continue
        style = ' style="mix-blend-mode:multiply"' if blend == "multiply" else ""
        whole.append(f'<g id="{pid}"{style}>' + "\n".join(parts[pid]) + "</g>")
        t0 = time.time()
        png = resvg_py.svg_to_bytes(svg_string=head + "\n".join(parts[pid]) + "</svg>")
        im = Image.open(io.BytesIO(bytes(png))).convert("RGBA").convert("RGBa").resize((W, H), Image.LANCZOS).convert("RGBA")
        im.save(out / "oceanic" / f"{pid}.webp", "WEBP", lossless=True, method=6)
        manifest.append({"id": pid, "label": label, "blend": blend, "url": f"{pid}.webp"})
        print(f"  {pid}: {len(parts[pid])} elements, {time.time() - t0:.0f} s", flush=True)
    whole.append("</svg>")
    (out / "oceanic.svg").write_text("\n".join(whole))
    import json
    (out / "oceanic" / "parts.json").write_text(json.dumps({"parts": manifest}, indent=1))
    # the flattened map, composed exactly as a display does it
    base = Image.open(out / "oceanic" / "relief.webp").convert("RGB")
    acc = np.asarray(base).astype(np.float32) / 255
    for m in manifest[1:]:
        lay = np.asarray(Image.open(out / "oceanic" / m["url"]).convert("RGBA")).astype(np.float32) / 255
        a = lay[..., 3:4]
        src = acc * lay[..., :3] if m["blend"] == "multiply" else lay[..., :3]
        acc = acc * (1 - a) + src * a
    Image.fromarray((acc * 255 + 0.5).astype(np.uint8)).save(out / "oceanic.png")
    print(f"  wrote {out / 'oceanic.png'} and {len(manifest)} parts", flush=True)


NE_LAYERS = ["cultural/ne_10m_admin_0_countries", "cultural/ne_10m_admin_0_boundary_lines_land",
             "cultural/ne_10m_admin_1_states_provinces_lines", "cultural/ne_10m_time_zones", "cultural/ne_10m_populated_places",
             "cultural/ne_10m_admin_1_states_provinces", "cultural/ne_10m_roads",          # the zoom maps (open_zoom.py)
             "physical/ne_10m_lakes", "physical/ne_10m_rivers_lake_centerlines", "physical/ne_10m_geographic_lines",
             "physical/ne_10m_geography_marine_polys", "physical/ne_10m_geography_regions_points",
             "physical/ne_10m_geography_regions_polys", "physical/ne_10m_geography_regions_elevation_points"]
ETOPO_URL = "https://www.ngdc.noaa.gov/thredds/fileServer/global/ETOPO2022/60s/60s_surface_elev_netcdf/ETOPO_2022_v1_60s_N90W180_surface.nc"
TBB_URL = "https://github.com/evansiroky/timezone-boundary-builder/releases/download/2026d/timezones-with-oceans-now.shapefile.zip"


def fetch(cache):
    import urllib.request
    import zipfile
    def get(url, dest):
        if dest.exists():
            return
        print("fetching", url, flush=True)
        tmp = dest.with_suffix(dest.suffix + ".part")
        req = urllib.request.Request(url, headers={"User-Agent": net.user_agent()})
        with urllib.request.urlopen(req, timeout=600) as r, open(tmp, "wb") as f:
            while chunk := r.read(1 << 20):
                f.write(chunk)
        tmp.rename(dest)
    (cache / "ne").mkdir(parents=True, exist_ok=True)
    for layer in NE_LAYERS:
        name = layer.split("/")[1]
        if not (cache / "ne" / f"{name}.shp").exists():
            z = cache / "ne" / f"{name}.zip"
            get(f"https://naciscdn.org/naturalearth/10m/{layer}.zip", z)
            zipfile.ZipFile(z).extractall(cache / "ne")
            z.unlink()
    get(ETOPO_URL, cache / "etopo60s.nc")
    (cache / "tbb").mkdir(exist_ok=True)
    if not list((cache / "tbb").glob("*.shp")):
        z = cache / "tbb" / "tz.zip"
        get(TBB_URL, z)
        zipfile.ZipFile(z).extractall(cache / "tbb")
        z.unlink()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--fetch", action="store_true")
    ap.add_argument("--cache", type=Path, default=Path(__file__).absolute().parent.parent / "build/cache/open")
    ap.add_argument("--out", type=Path, default=Path(__file__).absolute().parent.parent / "build/open-basemap")
    ap.add_argument("--k", type=int, default=2)
    add_options(ap)
    a = ap.parse_args()
    set_options(a)
    a.out.mkdir(parents=True, exist_ok=True)
    if a.fetch:
        fetch(a.cache)
    build_oceanic(a.cache, a.out, a.k)


if __name__ == "__main__":
    main()
