#!/usr/bin/env python3
"""Shared machinery of the open "Human" (open_human.py) and "Ham radio" (open_ham.py)
styles: one Scene per map view (the whole world, or one of the 13 regional zoom
viewports of build_assets.ZOOM_REGIONS), a quiet land/sea base drawn from NOAA ETOPO 2022,
label placement, and the writers that turn a scene's parts into what the web client
loads:

  world:  <out>/<style>/<part>.webp + parts.json   (the same parts format as Oceanic:
          the first part is the base, the others are drawn over it in order, a
          "multiply" part is blended with what is below it)
  zoom:   <out>/<style>/zoom/<REGION>.webp + zooms.json   (one flattened picture each)

Both use the Web Mercator canvas of every TerraCron map, 3600 x 2066 for the world (lon
180W..180E, lat 75.03N..66.66S). The world is drawn through the same projection class
as a zoom (open_zoom.ZProj) with the whole canvas as its viewport.
"""
import argparse
import functools
import io
import json
import multiprocessing
import time
from pathlib import Path

import numpy as np
from PIL import Image
from scipy import ndimage
import shapely
from shapely.geometry import box
from shapely.ops import polylabel, unary_union, linemerge

import open_basemap as ob
import open_zoom as oz
from open_basemap import fmt, esc, path_d, rank
from build_assets import ZOOM_REGIONS

Image.MAX_IMAGE_PIXELS = None
W, H = ob.W, ob.H
WORLD_VP = [ob.LAT_TOP, -180.0, ob.LAT_BOTTOM, 180.0]
STATE_COUNTRIES = oz.STATE_COUNTRIES
POSTAL_COUNTRIES = oz.POSTAL_COUNTRIES
SHIELD_BLUE, SHIELD_RED = oz.SHIELD_BLUE, oz.SHIELD_RED


class Scene:
    """one map view: its projection, label book and the SVG elements of each part"""

    def __init__(self, cache, viewport, K, part_ids, world=False, halo=("#ffffff", 0.6)):
        self.cache, self.vp, self.K, self.world, self.halo = Path(cache), viewport, K, world, halo
        self.P = oz.ZProj(viewport, K)
        self.s = K                                         # pixel scale for sizes given at 3600 wide
        self.ppd = oz.WIDTH / self.P.span                  # pixels per degree: how much detail fits
        self.L = ob.Labels(self.P.w, self.P.h)
        self.canvas = box(0, 0, self.P.w, self.P.h)
        self.svg = {pid: [] for pid in part_ids}
        self.rasters = {}                                  # part id -> RGBA image at output size
        self.ow, self.oh = oz.WIDTH, self.P.h // K         # output size

    # ----- data -----
    def layer(self, name):
        return oz.layer(self.cache, name)

    def view(self, name, keep=None):
        for g, r in self.P.view(self.layer(name)):
            if keep is None or keep(r):
                yield g, r

    def land(self):
        """(land polygon in pixels, boolean mask at drawing size)"""
        countries = list(self.P.view(self.layer("ne_10m_admin_0_countries")))
        if not countries:
            return None, np.zeros((self.P.h, self.P.w), bool)
        land_px = shapely.make_valid(self.P.geom(unary_union([g for g, _ in countries])))
        return land_px, ob.raster_mask([land_px], self.P)

    # ----- text -----
    def put_text(self, part, x, y, txt, fam, size, style="", spacing=0.0, anchor="start", fill="#222", halo=True, opacity=None,
                 halo_w=0.2, plate=None):
        """a text; `halo` outlines it in the scene's halo colour (width halo_w x size), `plate` = (colour, opacity)
        puts a rounded plate behind it (for text over a busy or dark ground)"""
        weight = ' font-weight="bold"' if style == "bold" else ""
        ital = ' font-style="italic"' if style == "italic" else ""
        sp = f' letter-spacing="{fmt(spacing)}"' if spacing else ""
        op = f' fill-opacity="{opacity}"' if opacity is not None else ""
        h = (f' stroke="{self.halo[0]}" stroke-opacity="{self.halo[1]}" stroke-width="{fmt(size * halo_w)}" '
             f'stroke-linejoin="round" paint-order="stroke"') if halo else ""
        if plate:
            w = ob.measure(txt, fam, size, style, spacing)
            x0 = x - w / 2 if anchor == "middle" else x - w if anchor == "end" else x
            pad = size * 0.22
            self.svg[part].append(f'<rect x="{fmt(x0 - pad)}" y="{fmt(y - size * 0.86)}" width="{fmt(w + 2 * pad)}" height="{fmt(size * 1.2)}" '
                                  f'rx="{fmt(size * 0.3)}" fill="{plate[0]}" fill-opacity="{plate[1]}"/>')
        self.svg[part].append(f'<text x="{fmt(x)}" y="{fmt(y)}" font-family="{fam}" font-size="{fmt(size)}"{weight}{ital}{sp} '
                              f'text-anchor="{anchor}" fill="{fill}"{op}{h}>{esc(txt)}</text>')

    def block(self, part, cx, cy, lines, fam, size, style="", spacing=0.0, fill="#222", lead=1.3, nudge=True, force=False, **kw):
        """centred multi-line label; tries nearby spots; returns True if placed. With --label-floor
        (ob.label_floor) never under ob.LABEL_FLOOR and never forced: a crowded name is left out"""
        s = self.s
        if ob.label_floor():
            size, spacing, force = ob.floored(size, s), spacing * ob.floored(size, s) / size, False
        w, h = max(ob.measure(l, fam, size, style, spacing) for l in lines), len(lines) * size * lead
        for dy in ((0, size * 1.6, -size * 1.6, size * 3.2, -size * 3.2) if nudge else (0,)):
            bx = (cx - w / 2, cy + dy - h / 2, cx + w / 2, cy + dy + h / 2)
            if force or self.L.free(bx, pad=max(2 * s, size * 0.45)):
                self.L.take(bx)
                for i, line in enumerate(lines):
                    self.put_text(part, cx - (spacing / 2 if spacing else 0), cy + dy - h / 2 + (i + 0.78) * size * lead,
                                  line, fam, size, style, spacing, "middle", fill, **kw)
                return True
        return False

    def point_label(self, part, x, y, txt, fam, size, style="", fill="#222", gap=5.5, **kw):
        """a label beside a point: right, left, then the six other positions"""
        size = ob.floored(size, self.s)
        w, h, g = ob.measure(txt, fam, size, style), size * 1.0, gap * self.s
        for bx0, by0 in [(x + g, y - h * 0.55), (x - g - w, y - h * 0.55), (x + g * 0.7, y - g * 0.5 - h), (x + g * 0.7, y + g * 0.5),
                         (x - w / 2, y - g - h), (x - w / 2, y + g), (x - g * 0.7 - w, y - g * 0.5 - h), (x - g * 0.7 - w, y + g * 0.5)]:
            bx = (bx0, by0, bx0 + w, by0 + h)
            if self.L.free(bx, pad=1):
                self.L.take(bx)
                self.put_text(part, bx0, by0 + h * 0.8, txt, fam, size, style, fill=fill, **kw)
                return True
        return False

    def anchor(self, g):
        """(point, area in 3600-wide pixels) of the biggest piece of a polygon (degrees) on the canvas"""
        vis = ob.polys_only(shapely.make_valid(self.P.geom(g)).intersection(self.canvas))
        pieces = [q for q in getattr(vis, "geoms", [vis]) if not q.is_empty]
        if not pieces:
            return None, 0.0
        big = max(pieces, key=lambda q: q.area)
        return polylabel(big, tolerance=3 * self.s), sum(q.area for q in pieces) / (self.s * self.s)


# ---------- the quiet base ----------
def _elevation(S):
    """(elevation in metres, latitude of each row, metres per pixel) on the scene's pixel grid"""
    P = S.P
    z, lat, lon = ob.load_etopo(S.cache, zoom=not S.world)          # --relief-hq: 15 arc-second for a regional map, if cached
    N, M = z.shape
    d = 180.0 / N
    if lat[0] > lat[-1]:
        raise RuntimeError("ETOPO must run south first")
    v = P.v0 + (np.arange(P.h) + 0.5) / P.h * P.dv
    lat_rows = np.degrees(np.arctan(np.sinh(np.pi * (1 - 2 * v))))
    lon_cols = P.left + (np.arange(P.w) + 0.5) / P.w * P.span
    fr = (90 - d / 2 - lat_rows) / d
    fc = (lon_cols - (-180 + d / 2)) / d
    r0, r1 = max(0, int(fr.min()) - 8), min(N, int(fr.max()) + 10)
    c0, c1 = int(np.floor(fc.min())) - 8, int(fc.max()) + 10
    cols = np.arange(c0, c1) % M
    e_src = np.asarray(z[N - r1:N - r0], dtype=np.float32)[::-1][:, cols]
    f = (P.span / P.w) / d
    if f > 1:
        e_src = ndimage.gaussian_filter(e_src, 0.5 * f)
    rr, cc = np.meshgrid((fr - r0).astype(np.float32), (fc - c0).astype(np.float32), indexing="ij")
    e = ndimage.map_coordinates(e_src, [rr, cc], order=3 if f < 1 else 1, mode="nearest").astype(np.float32)
    m_per_px = (2 * np.pi * 6371000.0 * (P.span / 360) / P.w) * np.cos(np.radians(lat_rows))[:, None]
    return e, lat_rows, m_per_px


def hillshade(elev, exag, m_per_px, az=315.0, alt=45.0):
    gy, gx = np.gradient(elev * exag)
    gx, gy = gx / m_per_px, gy / m_per_px
    slope = np.arctan(np.hypot(gx, gy))
    aspect = np.arctan2(-gx, gy)
    a, zen = np.radians(az), np.radians(90 - alt)
    hs = np.cos(zen) * np.cos(slope) + np.sin(zen) * np.sin(slope) * np.cos(a - aspect)
    return hs / np.cos(zen)                                    # flat ground = 1.0


def quiet_base(S, land_mask, land, sea_shallow, sea_deep, land_k=0.35, sea_k=0.12, land_lift=None):
    """A calm base map: land one flat colour with a faint hillshade, sea one colour
    deepening a little with depth. Colours are RGB tuples. Returns RGB uint8 (h, w, 3)."""
    t0 = time.time()
    e, lat_rows, m_per_px = _elevation(S)
    span = S.P.span
    land_hs = ob.shade_mix(hillshade, np.maximum(e, 0), max(2.0, 9.0 * span / 180), m_per_px)   # --relief-hq: multi-azimuth
    sea_hs = ob.shade_mix(hillshade, np.minimum(e, 0), max(3.0, 12.0 * span / 180), m_per_px)
    t = np.clip(-np.minimum(e, 0) / 4500.0, 0, 1)[..., None]
    sea = np.asarray(sea_shallow, float) * (1 - t) + np.asarray(sea_deep, float) * t
    sea = sea * np.clip(1 + sea_k * (sea_hs - 1), 0.85, 1.1)[..., None]
    lnd = np.asarray(land, float) * np.clip(1 + land_k * (land_hs - 1), 0.7, 1.04)[..., None]
    out = np.clip(np.where(land_mask[..., None], lnd, sea), 0, 255).astype(np.uint8)
    print(f"  base {S.P.w}x{S.P.h} in {time.time() - t0:.0f} s", flush=True)
    return out


# ---------- shared pieces: shields and state letters ----------
def interstate_shields(S, part, routes):
    """US interstate shields on the main routes, spaced along each route (as the zoom maps do)"""
    s, L = S.s, S.L
    a, b = 21 * s, 23 * s
    outline = (f"M{fmt(-a)},{fmt(-b)} Q0,{fmt(-b * 0.72)} {fmt(a)},{fmt(-b)} C{fmt(a * 1.12)},{fmt(-b * 0.2)} {fmt(a * 0.95)},{fmt(b * 0.45)} 0,{fmt(b)} "
               f"C{fmt(-a * 0.95)},{fmt(b * 0.45)} {fmt(-a * 1.12)},{fmt(-b * 0.2)} {fmt(-a)},{fmt(-b)} Z")
    S.svg[part].append(f'<defs><clipPath id="shield"><path d="{outline}"/></clipPath></defs>')
    n_shields = 0
    for num in sorted(routes, key=lambda n: (len(n), int(n) % 5 != 0, int(n))):
        if len(num) > 2 and S.ppd < 60:
            continue
        merged = unary_union(routes[num])
        if merged.geom_type == "MultiLineString":
            merged = linemerge(merged)
        for line in getattr(merged, "geoms", [merged]):
            if line.geom_type != "LineString" or line.length < 110 * s:
                continue
            n = max(1, round(line.length / (oz.SHIELD_EVERY * s)))
            for i in range(n):
                for off in (0, 0.12, -0.12, 0.25, -0.25, 0.38, -0.38):
                    pt = line.interpolate((i + 0.5 + off) / n, normalized=True)
                    bx = (pt.x - a, pt.y - b, pt.x + a, pt.y + b)
                    if L.free(bx, pad=3 * s):
                        L.take(bx)
                        size = (23 if len(num) < 3 else 19.5) * s
                        S.svg[part].append(
                            f'<g transform="translate({fmt(pt.x)},{fmt(pt.y)})"><path d="{outline}" fill="none" stroke="#10254a" stroke-width="{fmt(3.2 * s)}"/>'
                            f'<g clip-path="url(#shield)"><rect x="{fmt(-a * 1.2)}" y="{fmt(-b)}" width="{fmt(a * 2.4)}" height="{fmt(b * 2)}" fill="{SHIELD_BLUE}"/>'
                            f'<rect x="{fmt(-a * 1.2)}" y="{fmt(-b)}" width="{fmt(a * 2.4)}" height="{fmt(b * 0.52)}" fill="{SHIELD_RED}"/></g>'
                            f'<path d="{outline}" fill="none" stroke="#ffffff" stroke-width="{fmt(1.5 * s)}"/>'
                            f'<text x="0" y="{fmt(b * 0.52)}" font-family="Liberation Sans" font-weight="bold" font-size="{fmt(size)}" text-anchor="middle" fill="#ffffff">{num}</text></g>')
                        n_shields += 1
                        break
    return n_shields


def state_letters(S, part, fill, size=20, spacing=5, opacity=None):
    """state and province postal letters (USA, Canada, Australia) as the zoom maps draw them"""
    n = 0
    for g, r in S.view("ne_10m_admin_1_states_provinces"):
        code = (r.get("postal") or "").strip()
        if r.get("adm0_a3") in POSTAL_COUNTRIES and code:
            pt, area = S.anchor(g)
            if pt is not None and area >= 38 ** 2:
                n += S.block(part, pt.x, pt.y, [code], "Liberation Sans", size * S.s, "bold", spacing * S.s, fill, opacity=opacity)
    return n


# ---------- writing ----------
def render_svg(S, elements):
    """SVG elements at drawing size -> RGBA image at output size"""
    import resvg_py
    head = f'<svg xmlns="http://www.w3.org/2000/svg" width="{S.P.w}" height="{S.P.h}" viewBox="0 0 {S.P.w} {S.P.h}">'
    png = resvg_py.svg_to_bytes(svg_string=head + "\n".join(elements) + "</svg>")
    im = Image.open(io.BytesIO(bytes(png))).convert("RGBA")
    if im.size != (S.ow, S.oh):
        im = im.convert("RGBa").resize((S.ow, S.oh), Image.LANCZOS).convert("RGBA")
    return im


def part_images(S, spec):
    """[(id, label, blend, RGBA image)] for the parts of a spec [(id, label, blend)] after the base"""
    out = []
    for pid, label, blend in spec:
        t0 = time.time()
        if pid in S.rasters:
            im = S.rasters[pid]
        elif S.svg.get(pid):
            im = render_svg(S, S.svg[pid])
        else:
            continue
        out.append((pid, label, blend, im))
        print(f"  {pid}: {len(S.svg.get(pid, []))} elements, {time.time() - t0:.0f} s", flush=True)
    return out


def flatten(base_rgb, parts):
    """the picture a display composes: the base, then each part over it (multiply parts blended)"""
    acc = np.asarray(base_rgb).astype(np.float32) / 255
    for pid, label, blend, im in parts:
        lay = np.asarray(im.convert("RGBA")).astype(np.float32) / 255
        a = lay[..., 3:4]
        src = acc * lay[..., :3] if blend == "multiply" else lay[..., :3]
        acc = acc * (1 - a) + src * a
    return Image.fromarray((acc * 255 + 0.5).astype(np.uint8))


def write_world(S, style, spec, base_rgb, out):
    """<out>/<style>/relief.webp, <part>.webp, parts.json and the flattened <out>/<style>.png"""
    dest = Path(out) / style
    dest.mkdir(parents=True, exist_ok=True)
    parts = part_images(S, spec[1:])
    base = Image.fromarray(base_rgb)
    if base.size != (W, H):
        base = base.resize((W, H), Image.LANCZOS)
    if ob.relief_hq():                                               # --relief-hq: the base part kept lossless
        base.save(dest / "relief.webp", "WEBP", lossless=True, method=6)
    else:
        base.save(dest / "relief.webp", "WEBP", quality=90, method=6)
    manifest = [{"id": spec[0][0], "label": spec[0][1], "blend": spec[0][2], "url": "relief.webp"}]
    for pid, label, blend, im in parts:
        im.save(dest / f"{pid}.webp", "WEBP", lossless=True, method=6)
        manifest.append({"id": pid, "label": label, "blend": blend, "url": f"{pid}.webp"})
    (dest / "parts.json").write_text(json.dumps({"parts": manifest}, indent=1))
    flatten(base, parts).save(Path(out) / f"{style}.png")
    for f in dest.iterdir():
        f.chmod(0o777)
    dest.chmod(0o777)
    print(f"  wrote {dest} ({len(manifest)} parts)", flush=True)


def write_zoom(S, style, spec, base_rgb, out, zid, zname, viewport):
    t0 = time.time()
    parts = part_images(S, spec[1:])
    base = Image.fromarray(base_rgb)
    if base.size != (S.ow, S.oh):
        base = base.resize((S.ow, S.oh), Image.LANCZOS)
    dest = Path(out) / style / "zoom"
    dest.mkdir(parents=True, exist_ok=True)
    f = dest / f"{zid}.webp"
    flatten(base, parts).save(f, "WEBP", quality=90, method=6)
    f.chmod(0o777)
    print(f"{style} {zid} {zname}: {S.ow}x{S.oh}, {time.time() - t0:.0f} s", flush=True)
    return zid, {"name": zname, "url": f"{zid}.webp", "viewport": viewport}


def merge_zooms(out, style, done):
    man = Path(out) / style / "zoom" / "zooms.json"
    zooms = json.loads(man.read_text())["zooms"] if man.exists() else {}
    zooms.update(done)
    man.write_text(json.dumps({"zooms": zooms}, indent=1))
    man.chmod(0o777)
    return man


# ---- the command line and the two steps the Human and Ham radio styles share. Each style passes its own
# make_scene(cache, vp, K, world) -> (Scene, base_rgb), its STYLE and its SPEC (the parts, bottom to top).
def build_world(make_scene, style, spec, cache, out, K):
    S, base = make_scene(cache, WORLD_VP, K, True)
    write_world(S, style, spec, base, out)


def _zoom_job(make_scene, style, spec, a):
    cache, out, zid, zname, vp, K = a
    S, base = make_scene(cache, vp, K, False)
    return write_zoom(S, style, spec, base, out, zid, zname, vp)


def main(make_scene, style, spec):
    here = Path(__file__).absolute().parent.parent
    ap = argparse.ArgumentParser()
    ap.add_argument("--cache", type=Path, default=here / "build/cache/open")
    ap.add_argument("--out", type=Path, default=here / "build/open-basemap")
    ap.add_argument("--k", type=int, default=2)
    ap.add_argument("--only", default="")
    ap.add_argument("--jobs", type=int, default=2)
    ap.add_argument("--no-world", action="store_true")
    ap.add_argument("--no-zoom", action="store_true")
    a = ap.parse_args()                    # the options of open_basemap.py come as TERRACRON_LABEL_FLOOR=1 /
                                           # TERRACRON_RELIEF_HQ=1 here: this command line is locked (prd S-1)
    a.out.mkdir(parents=True, exist_ok=True)
    only = {x for x in a.only.split(",") if x}
    unknown = only - {zid for zid, _, _ in ZOOM_REGIONS}
    if unknown:
        raise SystemExit(f"unknown region(s): {sorted(unknown)}")
    if not a.no_world and not only:
        build_world(make_scene, style, spec, a.cache, a.out, a.k)
    if not a.no_zoom:
        jobs = [(a.cache, a.out, zid, zname, vp, a.k) for zid, zname, vp in ZOOM_REGIONS if not only or zid in only]
        job = functools.partial(_zoom_job, make_scene, style, spec)
        with multiprocessing.Pool(min(a.jobs, len(jobs))) as pool:
            done = dict(pool.imap_unordered(job, jobs))
        print("wrote", merge_zooms(a.out, style, done))
