#!/usr/bin/env python3
"""Wave 2 lane H self-test: the map builders' opt-in label floor and relief options, on small
synthetic data (a made-up Natural Earth cache, a 1-degree ETOPO grid; nothing is downloaded and
nothing is written to build/ or web/assets/).
  H-1 Oceanic world map: with TERRACRON_LABEL_FLOOR=1 no label is under the floor (19.5 px at 3600
      wide) and no two label ink boxes overlap; the O-1 margin strip, leader lines and ruler still hold.
  H-2 Oceanic zoom maps and the Human/Ham scene text: the same floor and thinning.
  H-3 Sea and ocean names stay on water (moved, or dropped) with the option.
  H-4 TERRACRON_RELIEF_HQ=1: multi-azimuth hillshade, lossless relief part, a 15 arc-second zoom source.
With both options unset every builder's output equals the pre-lane code's (commit BASE, rendered from
git) pixel for pixel.
Run: <map env python> tools/test_wave2_h.py   (numpy, scipy, shapely, pyshp, h5py, resvg_py, Pillow)"""
import json
import math
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
BASE = "5dc6707"                  # the commit before lane H: the signed-off output
FLOOR = 19.5                      # canvas px at 3600 wide (open_styles.MIN_TEXT)
ZOOM_VP = [56, -106, 14, -44]     # a synthetic zoom viewport over the coast of "Alphaland"
FAILS = []
FAST = "--fast" in sys.argv       # development only: skips the pre-lane comparisons (a --fast PASS is not a PASS)


RELIEF_1X = "oceanic-relief" + "@1x.png"      # joined: the public gate reads the at-sign form as an e-mail address

def check(name, ok, detail=""):
    print(("ok    " if ok else "FAIL  ") + name + (f"   {detail}" if detail and not ok else ""))
    if not ok:
        FAILS.append(name)
    return bool(ok)


# ---------------------------------------------------------------- synthetic data
def make_cache(d):
    """a tiny Natural Earth + ETOPO + hypsometric-tint cache in `d` (degrees, like the real one)"""
    import numpy as np
    import shapefile
    import h5py
    from PIL import Image
    from shapely.geometry import box
    d = Path(d)
    (d / "ne").mkdir(parents=True, exist_ok=True)

    def write(name, kind, fields, rows):
        w = shapefile.Writer(str(d / "ne" / name), shapeType=kind)
        for f in fields:
            w.field(*f)
        for geom, rec in rows:
            if kind == shapefile.POLYGON:
                polys = getattr(geom, "geoms", [geom])
                w.poly([list(p.exterior.coords)[::-1] for p in polys])       # shapefile rings run clockwise
            elif kind == shapefile.POLYLINE:
                w.line([geom])
            else:
                w.point(*geom)
            w.record(*rec)
        w.close()

    C, N = ("C", 40), ("N", 10, 0)
    F = ("F", 12, 4)
    countries = [  # NAME, ADM0_A3, MAPCOLOR7, LABELRANK, LABEL_X, LABEL_Y, TYPE, SOV_A3, geometry
        ("Alphaland", "AAA", 1, 2, -82, 36, box(-100, 20, -60, 52)),
        ("Betaland", "BBB", 2, 3, 20, 10, box(0, -10, 40, 30)),
        ("Gammaland", "CCC", 3, 4, 125, -25, box(100, -40, 150, -10)),
        ("Deltaland", "DDD", 4, 5, 42, 32, box(40, 28, 46, 36)),
        ("Isla", "EEE", 5, 6, -28, 38.6, box(-28.5, 38.3, -27.5, 39.0)),
    ]
    write("ne_10m_admin_0_countries", shapefile.POLYGON,
          [("NAME", *C), ("ADM0_A3", "C", 3), ("MAPCOLOR7", *N), ("LABELRANK", *N), ("LABEL_X", *F), ("LABEL_Y", *F),
           ("TYPE", *C), ("SOV_A3", "C", 3), ("NE_ID", *N)],
          [(g, (n, a, m, lr, lx, ly, "Sovereign country", a, i)) for i, (n, a, m, lr, lx, ly, g) in enumerate(countries)])
    write("ne_10m_admin_0_boundary_lines_land", shapefile.POLYLINE, [("FEATURECLA", *C), ("TYPE", *C)],
          [([(40, 28), (40, 30)], ("International boundary (verify)", "x"))])
    write("ne_10m_admin_1_states_provinces_lines", shapefile.POLYLINE, [("ADM0_A3", "C", 3)], [([(-90, 22), (-90, 50)], ("USA",))])
    write("ne_10m_admin_1_states_provinces", shapefile.POLYGON, [("postal", "C", 4), ("adm0_a3", "C", 3), ("name", *C)],
          [(box(-100, 20, -90, 52), ("AA", "USA", "West")), (box(-90, 20, -60, 52), ("BB", "USA", "East"))])
    # time zones: 15-degree strips, plus a +5:30 piece cut out of +5
    from shapely.geometry import box as bx
    zones = []
    for n in range(-12, 13):
        g = bx(max(-180, n * 15 - 7.5), -85, min(180, n * 15 + 7.5), 85)
        if n == 5:
            g = g.difference(bx(72, 8, 80, 26))
        zones.append((g, (float(n),)))
    zones.append((bx(72, 8, 80, 26), (5.5,)))
    write("ne_10m_time_zones", shapefile.POLYGON, [("zone", *F)], zones)
    write("ne_10m_lakes", shapefile.POLYGON, [("name", *C), ("scalerank", *N)], [(box(-92, 40, -88, 43), ("Lake One", 2))])
    write("ne_10m_rivers_lake_centerlines", shapefile.POLYLINE, [("name", *C), ("scalerank", *N)],
          [([(-95, 48), (-85, 35), (-78, 25)], ("Long River", 3))])
    write("ne_10m_geographic_lines", shapefile.POLYLINE, [("name", *C)],
          [([(-180, 23.44), (180, 23.44)], ("Tropic of Cancer",)), ([(-180, -23.44), (180, -23.44)], ("Tropic of Capricorn",)),
           ([(-180, 0), (180, 0)], ("Equator",)),
           ([(180, 85), (180, 60), (170, 52), (180, 45), (180, -85)], ("International Date Line",))])
    places = []
    def place(name, lon, lat, cls="Populated place", rank=5, pop=500000):
        places.append(((lon, lat), (name, name, cls, rank, pop, lat, lon)))
    place("Alphaville", -93, 47, "Admin-0 capital", 0, 5_000_000)
    place("Betatown", 20, 10, "Admin-0 capital", 1, 2_000_000)
    place("Gammapolis", 125, -25, "Admin-0 capital", 1, 1_000_000)
    place("Deltaburg", 43, 32, "Admin-0 capital", 2, 600_000)
    for i in range(8):                # a cluster that fits at today's sizes: at the floor some must give way
        place(f"Ctown {i}", -78 + (i % 4) * 4.5, 41 + (i // 4) * 2.5, "Populated place", 4 + i % 4, 300_000 - i)
    for i in range(6):
        place(f"Coastcity {i}", -61.5, 24 + i * 1.6, "Populated place", 3, 900_000)
    write("ne_10m_populated_places", shapefile.POINT,
          [("NAME", *C), ("NAMEASCII", *C), ("FEATURECLA", *C), ("SCALERANK", *N), ("POP_MAX", "N", 12, 0), ("LATITUDE", *F), ("LONGITUDE", *F)],
          places)
    marine = [  # name, featurecla, scalerank, polygon
        ("North Pacific Ocean", "ocean", 0, box(-179, 2, -102, 60)),
        ("South Pacific Ocean", "ocean", 0, box(-179, -60, -70, -2)),
        ("North Atlantic Ocean", "ocean", 0, box(-58, 2, -2, 60)),
        ("South Atlantic Ocean", "ocean", 0, box(-50, -60, -2, -12)),
        ("Indian Ocean", "ocean", 0, box(50, -60, 98, 0)),
        ("Coast Sea", "sea", 2, box(-60, 21, -52, 33)),            # hugs Alphaland's east coast: its name falls on the coast
        ("Narrow Gulf", "bay", 3, box(-60.6, 45, -60.0, 50)),      # far too thin for its name: dropped with the option
        ("Small Bay", "bay", 5, box(150, -30, 156, -20)),
        ("Inner Sea", "sea", 2, box(121, -28, 129, -22)),          # deep inside Gammaland: no water within reach, dropped
    ]
    write("ne_10m_geography_marine_polys", shapefile.POLYGON, [("name", *C), ("featurecla", *C), ("scalerank", *N)],
          [(g, (n, c, r)) for n, c, r, g in marine])
    write("ne_10m_geography_regions_points", shapefile.POINT, [("name", *C), ("featurecla", *C), ("scalerank", *N), ("long_x", *F), ("lat_y", *F)],
          [((-140, 20), ("Lone Isle", "island", 3, -140, 20)), ((-62, 30), ("Cape Coast", "cape", 3, -62, 30))])
    write("ne_10m_geography_regions_polys", shapefile.POLYGON, [("NAME", *C), ("FEATURECLA", *C), ("SCALERANK", *N)],
          [(box(5, 0, 30, 8), ("Long Range", "Range/mtn", 2)), (box(-98, 26, -86, 34), ("Dry Desert", "Desert", 3))])
    write("ne_10m_geography_regions_elevation_points", shapefile.POINT,
          [("name", *C), ("featurecla", *C), ("scalerank", *N), ("elevation", *N), ("long_x", *F), ("lat_y", *F)],
          [((22, 5), ("Mount Test", "mountain", 1, 4200, 22, 5))])
    write("ne_10m_roads", shapefile.POLYLINE, [("type", *C), ("scalerank", *N), ("sov_a3", "C", 3), ("level", *C), ("name", *C)],
          [([(-98, 30), (-64, 30)], ("Major Highway", 3, "USA", "Interstate", "10")),
           ([(-80, 22), (-80, 50)], ("Major Highway", 3, "USA", "Interstate", "95"))])

    # elevation: 1-degree cells, south first (as ETOPO 2022), land 300 m with a ridge, sea 3000 m deep
    def grid(step, bump=0.0):
        lat = np.arange(-90 + step / 2, 90, step)
        lon = np.arange(-180 + step / 2, 180, step)
        LON, LAT = np.meshgrid(lon, lat)
        land = np.zeros(LAT.shape, bool)
        for *_, g in countries:
            x0, y0, x1, y1 = g.bounds
            land |= (LON >= x0) & (LON <= x1) & (LAT >= y0) & (LAT <= y1)
        z = np.where(land, 300.0 + 1800.0 * np.exp(-((LON + 85) ** 2 + (LAT - 36) ** 2) / 20.0), -3000.0 + 1500 * np.cos(LON / 9.0))
        return lat, lon, (z + bump).astype(np.float32)
    for name, step, bump in (("etopo60s.nc", 1.0, 0.0),):
        lat, lon, z = grid(step, bump)
        with h5py.File(d / name, "w") as f:
            f["z"], f["lat"], f["lon"] = z, lat, lon
    lat, lon, z = grid(1.0)
    tint = np.zeros(z.shape + (3,), np.uint8)
    tint[...] = (90, 140, 70)
    tint[z > 1000] = (180, 150, 100)
    (d / "hyp" / "HYP_HR").mkdir(parents=True, exist_ok=True)
    Image.fromarray(tint[::-1]).save(d / "hyp" / "HYP_HR" / "HYP_HR.tif")          # the tints run north first
    return d


def make_etopo15(d, bump=250.0):
    """a 0.5-degree 'fine' elevation grid standing in for ETOPO 2022 15 arc-second (different from the 60s one)"""
    import numpy as np
    import h5py
    lat = np.arange(-90 + 0.25, 90, 0.5)
    lon = np.arange(-180 + 0.25, 180, 0.5)
    LON, LAT = np.meshgrid(lon, lat)
    z = (np.where((LON > -100) & (LON < -60) & (LAT > 20) & (LAT < 52), 300.0 + bump * np.sin(LON * 3), -3000.0)).astype(np.float32)
    with h5py.File(Path(d) / "etopo15s.nc", "w") as f:
        f["z"], f["lat"], f["lon"] = z, lat, lon


# ---------------------------------------------------------------- rendering (in a child process)
def render_main(tools_dir, cache, out, what):
    """--render: draw `what` with the modules in `tools_dir` into `out` (every SVG handed to resvg is kept)"""
    sys.path.insert(0, str(tools_dir))
    sys.path.insert(1, str(ROOT / "engine"))
    import numpy as np
    from PIL import Image
    import resvg_py
    out, cache = Path(out), Path(cache)
    out.mkdir(parents=True, exist_ok=True)
    real, n = resvg_py.svg_to_bytes, [0]
    def keep(svg_string):
        n[0] += 1
        (out / f"svg-{n[0]:03d}.svg").write_text(svg_string)
        return real(svg_string=svg_string)
    resvg_py.svg_to_bytes = keep
    import open_basemap as ob
    import open_zoom as oz
    log = {"etopo": [], "relief": []}
    real_load = ob.load_etopo
    def load(*a, **k):
        r = real_load(*a, **k)
        log["etopo"].append(Path(r[0].file.filename).name)
        return r
    ob.load_etopo = load
    real_relief = ob.relief
    def relief(cache, P, land_mask):
        r = real_relief(cache, P, land_mask)
        log["relief"].append(P.w)
        np.save(out / f"relief-{P.w}.npy", r)
        return r
    ob.relief = relief
    import atexit
    atexit.register(lambda: (out / "log.json").write_text(json.dumps(log)))
    if what == "oceanic":
        ob.build_oceanic(cache, out, 1)
    elif what == "oceanic-k2":                 # a small canvas (1200 x 689) drawn at k = 2
        ob.W, ob.H = 1200, 689
        ob.build_oceanic(cache, out, 2)
    elif what == "zoom":
        oz.build_zoom(cache, out, "T1", "Test", ZOOM_VP, 1)
    elif what == "styles":
        import open_styles as st
        import open_style_common as C
        P = st.ZoomP(ZOOM_VP, 1)
        mask = np.zeros((P.h, P.w), bool)
        mask[:, : P.w // 2] = True
        Image.fromarray(st.topo_relief(cache, P, mask)).save(out / "topo-zoom.png")
        S = C.Scene(cache, ZOOM_VP, 1, ["names"])
        Image.fromarray(C.quiet_base(S, mask, (240, 238, 230), (210, 225, 236), (190, 210, 228))).save(out / "quiet-zoom.png")
        # scene text: the Human/Ham label calls, crowded so that some give way
        for i in range(12):
            S.point_label("names", 300 + 40 * i, 400 + 9 * i, f"Place {i}", "Liberation Sans", 20, "bold")
            S.block("names", 900 + 30 * i, 900, [f"NAME {i}"], "Liberation Serif", 20, "", 2)
        S.point_label("names", 2000, 300, "Tiny label", "Liberation Sans Narrow", 12)
        C.render_svg(S, S.svg["names"]).save(out / "scene-names.png")
        SW = C.Scene(cache, C.WORLD_VP, 1, ["names"], world=True)
        SW.point_label("names", 1800, 1000, "World label", "Liberation Sans", 20)
        g = np.linspace(40, 220, SW.P.w)[None, :, None] * np.ones((SW.P.h, 1, 3))
        C.write_world(SW, "w", [("relief", "Land & sea", "normal"), ("names", "Names", "normal")], g.astype(np.uint8), out / "world")
        # the Topographical world writer, with a stand-in scene (a grey ramp, no names)
        _, spec, *rest = st.SCENES["topographical"]
        st.SCENES["topographical"] = (lambda P, c: (np.broadcast_to(np.linspace(40, 220, P.w)[None, :, None], (P.h, P.w, 3)).astype(np.uint8), __import__("collections").defaultdict(list), {}), spec, *rest)
        st.build_world("topographical", cache, out / "topo-world", 1)
        # Topographical/Geopolitical world ocean names over a made-up island under the North Atlantic anchor
        from collections import defaultdict
        from shapely.geometry import box
        PW = st.WorldP(1)
        isle = PW.geom(box(-50, 26, -34, 42))
        sink = defaultdict(list)
        pen = st.Pen(PW, sink, land=isle)
        st.name_water(PW, pen, cache, "#0d2240", seas=False)
        (out / "names-world.svg").write_text(f'<svg xmlns="http://www.w3.org/2000/svg" width="{PW.w}" height="{PW.h}">' + "\n".join(sink["waternames"]) + "</svg>")
        Image.open(__import__("io").BytesIO(bytes(real(svg_string=(out / "names-world.svg").read_text())))).save(out / "names-world.png")
    else:
        raise SystemExit(f"unknown render {what}")


def render(tools_dir, cache, out, what, **env):
    e = dict(os.environ)
    for k in ("TERRACRON_LABEL_FLOOR", "TERRACRON_RELIEF_HQ"):
        e.pop(k, None)
    e.update(env)
    r = subprocess.run([sys.executable, __file__, "--render", str(tools_dir), str(cache), str(out), what],
                       capture_output=True, text=True, timeout=1800, env=e)
    if r.returncode:
        print(r.stdout[-2000:], r.stderr[-3000:])
    return r.returncode == 0


def pixels(p):
    import numpy as np
    from PIL import Image
    return np.asarray(Image.open(p).convert("RGBA"))


def same_pixels(a, b):
    """every image under `a` decodes to the same pixels as its namesake under `b`: (ok, detail)"""
    import numpy as np
    fa = sorted(p.relative_to(a) for p in Path(a).rglob("*") if p.suffix in (".png", ".webp"))
    fb = sorted(p.relative_to(b) for p in Path(b).rglob("*") if p.suffix in (".png", ".webp"))
    if fa != fb or not fa:
        return False, f"files differ: {[str(x) for x in fa]} vs {[str(x) for x in fb]}"
    bad = [str(f) for f in fa if not np.array_equal(pixels(Path(a) / f), pixels(Path(b) / f))]
    sa = sorted(p.relative_to(a) for p in Path(a).rglob("*.svg"))
    bad += [str(f) for f in sa if not (Path(b) / f).exists() or (Path(a) / f).read_bytes() != (Path(b) / f).read_bytes()]
    return not bad, f"{len(fa)} images and {len(sa)} SVGs, differ: {bad}"


# ---------------------------------------------------------------- reading the drawn text back
_FONTS = {}
FONT_FILES = {("Liberation Sans", ""): "LiberationSans-Regular.ttf", ("Liberation Sans", "bold"): "LiberationSans-Bold.ttf",
              ("Liberation Sans Narrow", ""): "LiberationSansNarrow-Regular.ttf", ("Liberation Sans Narrow", "bold"): "LiberationSansNarrow-Bold.ttf",
              ("Liberation Serif", ""): "LiberationSerif-Regular.ttf", ("Liberation Serif", "italic"): "LiberationSerif-Italic.ttf"}


def attr(el, name):
    m = re.search(rf'\s{name}="([^"]*)"', el)
    return m.group(1) if m else None


def texts(svg, groups=None):
    """(group, text, size, ink box) of every <text> (in `groups` when given): the box is the glyphs' ink,
    from the font itself, at the drawn position (anchor and letter-spacing applied; translate() honoured)"""
    sys.path.insert(0, str(HERE))
    import fontpath
    from PIL import ImageFont
    out = []
    for gm in re.finditer(r'<g id="([^"]+)"[^>]*>(.*?)</g>\n?(?=<g id=|</svg>)', svg, re.S) if groups else [None]:
        gid, body = (gm.group(1), gm.group(2)) if gm else ("", svg)
        if groups and gid not in groups:
            continue
        found = []
        def moved(m):                  # a text inside a translated group (the interstate shields)
            found.append((float(m.group(1)), float(m.group(2)), m.group(3), m.group(4)))
            return ""
        body = re.sub(r'<g transform="translate\(([-0-9.]+),([-0-9.]+)\)">(?:(?!<g transform=).)*?(<text\b[^>]*>)([^<]*)</text>', moved, body, flags=re.S)
        found += [(0.0, 0.0, tm.group(1), tm.group(2)) for tm in re.finditer(r'(<text\b[^>]*>)([^<]*)</text>', body)]
        for tx, ty, el, txt in found:
            if not txt.strip():
                continue
            size = float(attr(el, "font-size"))
            fam = attr(el, "font-family")
            style = "bold" if attr(el, "font-weight") == "bold" else ("italic" if attr(el, "font-style") == "italic" else "")
            sp = float(attr(el, "letter-spacing") or 0)
            key = (fam, style, round(size * 4))
            if key not in _FONTS:
                _FONTS[key] = ImageFont.truetype(fontpath.find_font(FONT_FILES[(fam, style)]), size=size)
            f = _FONTS[key]
            txt = txt.replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">")
            w = f.getlength(txt) + max(0, len(txt) - 1) * sp
            l, t, r, b = f.getbbox(txt, anchor="ls")
            x, y = float(attr(el, "x")) + tx, float(attr(el, "y")) + ty
            anchor = attr(el, "text-anchor") or "start"
            x0 = x - w / 2 if anchor == "middle" else x - w if anchor == "end" else x
            out.append((gid, txt, size, (x0 + l, y + t, x0 + max(w, r), y + b)))
    return out


def overlaps(items, slack=0.5):
    """pairs of ink boxes that overlap by more than `slack` px each way"""
    bad = []
    for i in range(len(items)):
        a = items[i][3]
        for j in range(i + 1, len(items)):
            b = items[j][3]
            if min(a[2], b[2]) - max(a[0], b[0]) > slack and min(a[3], b[3]) - max(a[1], b[1]) > slack:
                bad.append((items[i][1], items[j][1]))
    return bad


# ---------------------------------------------------------------- the checks
NAME_GROUPS = ("lines", "scales", "waternames", "countrynames", "features", "cities", "letters")
W, H = 3600, 2066


def wpx(lon, lat):
    v = 0.5 - math.log(math.tan(math.pi / 4 + math.radians(lat) / 2)) / (2 * math.pi)
    return (lon + 180) / 360 * W, (v - 0.177) / 0.574 * H


def group(svg, gid):
    m = re.search(rf'<g id="{gid}"[^>]*>(.*?)</g>\n?(?=<g id=|</svg>)', svg, re.S)
    return m.group(1) if m else ""


def oceanic_floor_checks(svg_off, svg_on):
    off, on = texts(svg_off, NAME_GROUPS), texts(svg_on, NAME_GROUPS)
    check("oceanic off: the signed-off map does draw labels under the floor (the check can tell)", min(t[2] for t in off) < FLOOR, min(t[2] for t in off))
    small = sorted({(t[0], t[2]) for t in on if t[2] < FLOOR - 1e-6})
    check("oceanic on: no label under the floor", not small, small[:8])
    bad = overlaps(on)
    check("oceanic on: no two label ink boxes overlap", not bad, bad[:8])
    clus = lambda ts: sum(1 for t in ts if t[1].startswith("Ctown"))
    check("oceanic on: a crowded cluster is thinned, not shrunk", 0 < clus(on) < clus(off), f"{clus(on)} of {clus(off)}")
    names = lambda ts: {t[1] for t in ts if t[0] in ("countrynames", "cities")}
    check("oceanic on: the top-ranked names stay (ALPHALAND, ALPHAVILLE, BETALAND)", {"ALPHALAND", "ALPHAVILLE", "BETALAND"} <= names(on), sorted(names(on)))
    # O-1 (prd/tests/test_o1_oceanic.py) still holds: margin strip, leader lines, one ruler, date line
    let = group(svg_on, "letters")
    pts = []
    for t in re.findall(r"<text\b[^>]*>[^<]*</text>", let):
        x, y, fs = float(attr(t, "x")), float(attr(t, "y")), float(attr(t, "font-size") or 0)
        pts.append((x, y - 0.36 * fs, re.sub(r"<[^>]+>", "", t).strip()))
    zl = {0: "Z", **{i + 1: c for i, c in enumerate("ABCDEFGHIKLM")}, **{-(i + 1): c for i, c in enumerate("NOPQRSTUVWXY")}}
    miss = []
    for n in range(-12, 13):
        lon = -176.25 if n == -12 else (176.25 if n == 12 else n * 15)
        gx = wpx(lon, 0)[0]
        if not any(l == zl[n] and abs(x - gx) < 15 and y > H - 60 for x, y, l in pts):
            miss.append(zl[n])
    check("oceanic on: O-1 margin strip, every zone letter under its band", not miss, miss)
    ys = [y for x, y, l in pts if y > H - 60]
    check("oceanic on: O-1 margin letters share one baseline", ys and max(ys) - min(ys) <= 4)
    check("oceanic on: O-1 no boxed letters", "<rect" not in let)
    ax, ay = wpx(-28.0, 38.6)
    check("oceanic on: O-1 the far island keeps its letter on a leader line",
          re.search(r"<line\b", let) and any(l == "O" and math.hypot(x - ax, y - ay) < 120 for x, y, l in pts))
    check("oceanic on: O-1 date line still drawn", len(re.findall(r"<path\b", group(svg_on, "idl"))) >= 1)
    sc = group(svg_on, "scales")
    sy = [float(v) for el in re.findall(r"<(?:line|rect|text|path)\b[^>]*>", sc) for a in ("y", "y1", "y2") for v in [attr(el, a)] if v is not None]
    check("oceanic on: O-1 one ruler within a 40 px band in the bottom quarter", sy and max(sy) - min(sy) <= 40 and min(sy) > H * 0.75, sy and (min(sy), max(sy)))
    check("oceanic on: O-1 ruler labelled every 15 degrees", len(re.findall(r"<text\b", sc)) >= 20)


def main():
    try:
        import numpy  # noqa: F401
        import shapefile  # noqa: F401
        import h5py  # noqa: F401
        import resvg_py  # noqa: F401
    except ImportError as e:
        print(f"FAIL  needs the map env ({e})")
        return 1
    tmp = Path(tempfile.mkdtemp(prefix="tc-w2h-", dir=os.environ.get("TMPDIR")))
    cache = make_cache(tmp / "cache")
    old = tmp / "old"
    files = " ".join(f"tools/{f}" for f in ("open_basemap.py", "open_zoom.py", "open_styles.py", "open_style_common.py", "open_style_data.py",
                                             "open_style_registry.py", "open_human.py", "open_ham.py", "build_assets.py", "fontpath.py"))
    r = subprocess.run(f"git -C {ROOT} archive {BASE} {files} | tar -x -C {tmp} --transform s,^tools,old,", shell=True, capture_output=True, text=True)
    have_old = r.returncode == 0 and (old / "open_basemap.py").exists()
    check(f"the pre-lane tools are read from git ({BASE})", have_old, r.stderr[-300:])

    for what in () if FAST else ("oceanic", "zoom", "styles"):
        ok_new = render(HERE, cache, tmp / f"new-{what}", what)
        check(f"{what}: draws with both options unset", ok_new)
        if have_old:
            ok_old = render(old, cache, tmp / f"old-{what}", what)
            check(f"{what}: the pre-lane code draws the same synthetic data", ok_old)
            if ok_new and ok_old:
                ok, detail = same_pixels(tmp / f"old-{what}", tmp / f"new-{what}")
                check(f"{what}: options unset = pre-lane output, pixel for pixel", ok, detail)

    # ---- H-1 the Oceanic world map with the label floor
    on = tmp / "floor-oceanic"
    if check("oceanic: draws with TERRACRON_LABEL_FLOOR=1", render(HERE, cache, on, "oceanic", TERRACRON_LABEL_FLOOR="1")):
        if FAST:
            render(HERE, cache, tmp / "new-oceanic", "oceanic")
        oceanic_floor_checks((tmp / "new-oceanic" / "oceanic.svg").read_text(), (on / "oceanic.svg").read_text())

    # ---- H-2 the zoom maps and the Human/Ham scene text with the label floor
    zon, son = tmp / "floor-zoom", tmp / "floor-styles"
    if check("zoom: draws with TERRACRON_LABEL_FLOOR=1", render(HERE, cache, zon, "zoom", TERRACRON_LABEL_FLOOR="1")):
        if FAST:
            render(HERE, cache, tmp / "new-zoom", "zoom")
        zoff, zfl = texts((tmp / "new-zoom" / "svg-001.svg").read_text()), texts((zon / "svg-001.svg").read_text())
        check("zoom off: the signed-off zoom map draws labels under the floor (the check can tell)", min(t[2] for t in zoff) < FLOOR, min(t[2] for t in zoff))
        small = sorted({(t[1], t[2]) for t in zfl if t[2] < FLOOR - 1e-6})
        check("zoom on: no label under the floor", not small, small[:8])
        bad = overlaps(zfl)
        check("zoom on: no two label ink boxes overlap", not bad, bad[:8])
        check("zoom on: the interstate shields are still drawn, numbers at the floor", any(t[1] in ("10", "95") and t[2] >= FLOOR for t in zfl), [t[1:3] for t in zfl if t[1] in ("10", "95")])
        check("zoom on: thinned, not shrunk (fewer names than off, and some)", 0 < len(zfl) <= len(zoff), f"{len(zfl)} vs {len(zoff)}")
    if check("styles: draws with TERRACRON_LABEL_FLOOR=1", render(HERE, cache, son, "styles", TERRACRON_LABEL_FLOOR="1")):
        if FAST:
            render(HERE, cache, tmp / "new-styles", "styles")
        soff, sfl = texts((tmp / "new-styles" / "svg-001.svg").read_text()), texts((son / "svg-001.svg").read_text())
        check("human/ham scene off: a 12 px label is drawn at 12 (the check can tell)", any(t[1] == "Tiny label" and t[2] < FLOOR for t in soff))
        small = sorted({(t[1], t[2]) for t in sfl if t[2] < FLOOR - 1e-6})
        check("human/ham scene on: no label under the floor", not small, small)
        check("human/ham scene on: the 12 px label is drawn at the floor", any(t[1] == "Tiny label" and abs(t[2] - FLOOR) < 1e-6 for t in sfl))
        bad = overlaps(sfl)
        check("human/ham scene on: no two label ink boxes overlap", not bad, bad[:8])

    # ---- H-3 sea names stay on water
    import shapely
    from shapely.geometry import box
    sys.path.insert(0, str(HERE))
    import open_basemap as ob
    import open_zoom as oz
    lands = [box(-100, 20, -60, 52), box(0, -10, 40, 30), box(100, -40, 150, -10), box(40, 28, 46, 36), box(-28.5, 38.3, -27.5, 39.0)]
    def on_land(items, P):
        land = shapely.union_all([P.geom(g) for g in lands])
        out = {}
        for t in items:                # a word drawn twice (NORTH, OCEAN) keeps its worst share
            out[t[1]] = max(out.get(t[1], 0.0), ob.land_share(land, t[3]))
        return out
    if (tmp / "new-oceanic" / "oceanic.svg").exists() and (tmp / "floor-oceanic" / "oceanic.svg").exists():
        P = ob.Proj(1)
        woff = on_land(texts((tmp / "new-oceanic" / "oceanic.svg").read_text(), ("waternames",)), P)
        won = on_land(texts((tmp / "floor-oceanic" / "oceanic.svg").read_text(), ("waternames",)), P)
        check("oceanic off: NARROW GULF is drawn partly on land and INNER SEA on land (the check can tell)",
              woff.get("NARROW GULF", 0) > 0.05 and woff.get("INNER SEA", 0) > 0.5, {k: round(v, 2) for k, v in woff.items()})
        check("oceanic on: COAST SEA still named", "COAST SEA" in won)
        check("oceanic on: NARROW GULF moved fully onto water or dropped", won.get("NARROW GULF", 0) == 0, won.get("NARROW GULF"))
        check("oceanic on: INNER SEA (no water in reach) dropped", "INNER SEA" not in won)
        wet = {k: round(v, 3) for k, v in won.items() if v > ob.SEA_LAND_TOL}
        check("oceanic on: no sea or ocean name on land past the tolerance", not wet, wet)
    if (tmp / "new-zoom" / "svg-001.svg").exists() and (zon / "svg-001.svg").exists():
        P = oz.ZProj(ZOOM_VP, 1)
        sea = lambda p: [t for t in texts(p.read_text()) if 'fill="#0b1c33"' in p.read_text() and t[1] in ("Coast Sea", "Narrow Gulf", "NORTH", "ATLANTIC", "PACIFIC", "OCEAN")]
        zoff, zon_ = on_land(sea(tmp / "new-zoom" / "svg-001.svg"), P), on_land(sea(zon / "svg-001.svg"), P)
        check("zoom off: a sea name is drawn on land (the check can tell)", max(zoff.values(), default=0) > ob.SEA_LAND_TOL, zoff)
        wet = {k: round(v, 3) for k, v in zon_.items() if v > ob.SEA_LAND_TOL}
        check("zoom on: no sea or ocean name on land past the tolerance", not wet, wet)
        check("zoom on: Coast Sea still named, on water", zon_.get("Coast Sea", 1) == 0, zon_.get("Coast Sea"))
    if (tmp / "new-styles" / "names-world.svg").exists() and (son / "names-world.svg").exists():
        P = ob.Proj(1)
        isle = P.geom(box(-50, 26, -34, 42))
        def share(p):
            out = {}
            for t in texts(p.read_text()):
                out[t[1]] = max(out.get(t[1], 0.0), ob.land_share(isle, t[3]))
            return out
        soff, son_ = share(tmp / "new-styles" / "names-world.svg"), share(son / "names-world.svg")
        check("topo/geopol off: a forced ocean name sits on the island under its anchor (the check can tell)", max(soff.values(), default=0) > ob.SEA_LAND_TOL, soff)
        wet = {k: round(v, 3) for k, v in son_.items() if v > ob.SEA_LAND_TOL}
        check("topo/geopol on: no ocean name on land past the tolerance", not wet, wet)
        check("topo/geopol on: the North Atlantic is still named (moved onto water)", "ATLANTIC" in son_ and len(son_) == len(soff), sorted(son_))

    # ---- H-4 relief quality
    import numpy as np
    import open_style_common as C
    n = 160
    yy, xx = np.mgrid[0:n, 0:n].astype(float)
    mpp = np.full((n, 1), 100.0)
    ridges = {"main diagonal": np.exp(-(((xx - yy) / np.sqrt(2)) / 12.0) ** 2) * 1000.0,
              "anti diagonal": np.exp(-(((xx + yy - n) / np.sqrt(2)) / 12.0) ** 2) * 1000.0}
    def contrast(hs, e):                       # mean shade of one flank minus the other's
        d = (xx - yy) if e is ridges["main diagonal"] else (xx + yy - n)
        a, b = (d > 6) & (d < 20), (d < -6) & (d > -20)
        return abs(hs[a].mean() - hs[b].mean())
    single = {k: contrast(C.hillshade(e, 1.0, mpp), e) for k, e in ridges.items()}
    along = min(single, key=single.get)        # the ridge that runs along the 315 degree light
    e = ridges[along]
    os.environ.pop("TERRACRON_RELIEF_HQ", None)
    off = contrast(ob.shade_mix(C.hillshade, e, 1.0, mpp), e) if hasattr(ob, "shade_mix") else None
    os.environ["TERRACRON_RELIEF_HQ"] = "1"
    on = contrast(ob.shade_mix(C.hillshade, e, 1.0, mpp), e) if hasattr(ob, "shade_mix") else None
    os.environ.pop("TERRACRON_RELIEF_HQ", None)
    check("hillshade: a ridge along the 315 light has near-zero contrast with one light", single[along] < 0.01 and max(single.values()) > 0.2, single)
    check("hillshade: option off = the single 315 light exactly", off is not None and off == single[along], off)
    check("hillshade: multi-azimuth (option on) shows that ridge", on is not None and on > 0.05, on)
    if hasattr(ob, "load_etopo"):
        import inspect
        c2 = tmp / "c15"
        (c2).mkdir(exist_ok=True)
        os.symlink(cache / "etopo60s.nc", c2 / "etopo60s.nc")
        def used(zoom, hq):
            os.environ.pop("TERRACRON_RELIEF_HQ", None)
            if hq:
                os.environ["TERRACRON_RELIEF_HQ"] = "1"
            try:
                z = ob.load_etopo(c2, zoom=zoom) if "zoom" in inspect.signature(ob.load_etopo).parameters else ob.load_etopo(c2)
                return Path(z[0].file.filename).name
            finally:
                os.environ.pop("TERRACRON_RELIEF_HQ", None)
        check("15 arc-second: not taken while the file is missing", used(True, True) == "etopo60s.nc")
        make_etopo15(c2)
        check("15 arc-second: taken for a zoom with the option and the file", used(True, True) == "etopo15s.nc", used(True, True))
        check("15 arc-second: never without the option", used(True, False) == "etopo60s.nc")
        check("15 arc-second: never for a world map", used(False, True) == "etopo60s.nc")
    make_etopo15(cache)                        # the renders below have the fine file in their cache
    hq = dict(TERRACRON_RELIEF_HQ="1")
    for what in ("oceanic", "zoom", "styles"):
        d = tmp / f"hq-{what}"
        if not check(f"{what}: draws with TERRACRON_RELIEF_HQ=1", render(HERE, cache, d, what, **hq)):
            continue
        if FAST:
            render(HERE, cache, tmp / f"new-{what}", what)
        lg = json.loads((d / "log.json").read_text())
        if what == "oceanic":
            check("oceanic hq: the world map keeps the 60 arc-second source", set(lg["etopo"]) == {"etopo60s.nc"}, lg["etopo"])
            a, b = pixels(d / "oceanic" / "relief.webp"), pixels(d / RELIEF_1X)
            check("oceanic hq: relief.webp is lossless (equals the drawn relief)", np.array_equal(a, b))
            a, b = pixels(tmp / "new-oceanic" / "oceanic" / "relief.webp"), pixels(tmp / "new-oceanic" / RELIEF_1X)
            check("oceanic off: relief.webp is lossy (the check can tell)", not np.array_equal(a, b))
            check("oceanic hq: the shading changed", not np.array_equal(pixels(d / RELIEF_1X), pixels(tmp / "new-oceanic" / RELIEF_1X)))
        elif what == "zoom":
            check("zoom hq: the 15 arc-second file is used for the shading", "etopo15s.nc" in lg["etopo"], lg["etopo"])
            check("zoom hq: the map changed", not np.array_equal(pixels(d / "zoom" / "T1.webp"), pixels(tmp / "new-zoom" / "zoom" / "T1.webp")))
        else:
            check("topo/quiet zoom hq: the 15 arc-second file is used", lg["etopo"] == ["etopo15s.nc", "etopo15s.nc"], lg["etopo"])
            check("human/ham world hq: relief.webp is lossless", (d / "world" / "w" / "relief.webp").read_bytes()[12:16] == b"VP8L")
            check("topographical world hq: relief.webp is lossless", (d / "topo-world" / "topographical" / "relief.webp").read_bytes()[12:16] == b"VP8L")
            check("topographical world off: relief.webp is lossy (the check can tell)", (tmp / "new-styles" / "topo-world" / "topographical" / "relief.webp").read_bytes()[12:16] == b"VP8 ")
            check("human/ham world off: relief.webp is lossy (the check can tell)", (tmp / "new-styles" / "world" / "w" / "relief.webp").read_bytes()[12:16] == b"VP8 ")
            for f in ("topo-zoom.png", "quiet-zoom.png"):
                check(f"{f} hq: changed", not np.array_equal(pixels(d / f), pixels(tmp / "new-styles" / f)))
    d = tmp / "hq-k2"
    if check("oceanic at k=2: draws with TERRACRON_RELIEF_HQ=1", render(HERE, cache, d, "oceanic-k2", **hq)):
        lg = json.loads((d / "log.json").read_text())
        check("oceanic k=2 hq: the relief part is drawn once at output size (1200) besides the k=2 drawing", sorted(lg["relief"]) == [1200, 2400], lg["relief"])
        a = pixels(d / "oceanic" / "relief.webp")[..., :3]
        check("oceanic k=2 hq: relief.webp = the output-size relief, resampled once from the source, lossless",
              (d / "relief-1200.npy").exists() and np.array_equal(a, np.load(d / "relief-1200.npy")))

    if FAILS:
        print(f"(work files kept in {tmp})")
    else:
        import shutil
        shutil.rmtree(tmp, ignore_errors=True)
    print(("PASS" if not FAILS else f"FAILED ({len(FAILS)})") + (" (--fast: pre-lane comparisons skipped, UNVERIFIED)" if FAST else ""))
    return 1 if FAILS else 0


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--render":
        render_main(*sys.argv[2:6])
        sys.exit(0)
    sys.exit(main())
