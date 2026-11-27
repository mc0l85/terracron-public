#!/usr/bin/env python3
"""The open "Ham radio" style of TerraCron: an operator's map on quiet colours, so
overlays (FT8 spots, DX spots, grey line) read on top. DXCC entity prefixes on each country,
CQ and ITU zone outlines and numbers, the Maidenhead field grid with its lettering
(squares too on the zoom maps), and continent abbreviations over soft continent tints.
The world map (in switchable parts) and the 13 regional zoom maps.

Sources (all open; see open_style_data.py for where each is fetched)
  cty.dat (Big CTY) by AD1C, country-files.com, MIT licence - DXCC entities, their
    primary prefixes and positions.
  HB9HIL/hamradio-zones-geojson, MIT licence - the CQ and ITU zone outlines (the same data
    as the engine's cq-itu-zones layer).
  Natural Earth 1:10m vectors (public domain) - countries, borders, states, capitals.
  NOAA ETOPO 2022 (public domain) - the faint hillshade of the base.
Credit line: open_style_data.CREDIT_HAM.

Usage: open_ham.py [--cache DIR] [--out DIR] [--k 2] [--only NA,EU] [--jobs 2] [--no-world] [--no-zoom]
"""
import json
import math
from pathlib import Path

import numpy as np
import shapely
from shapely.geometry import box, shape, Point
from shapely.geometry import MultiLineString
from shapely.ops import unary_union, polylabel, linemerge, substring
from shapely.strtree import STRtree

import open_basemap as ob
import open_zoom as oz
import open_style_common as C
import open_style_data as D
from open_basemap import fmt, path_d, rank

STYLE = "ham"
SPEC = [("relief", "Land & sea", "normal"), ("fills", "Continent tints", "multiply"), ("states", "State & province lines", "normal"),
        ("borders", "Borders & coastlines", "normal"), ("maidenhead", "Maidenhead fields", "normal"),
        ("gridsq", "Maidenhead squares", "normal"), ("itu", "ITU zones", "normal"), ("cq", "CQ zones", "normal"),
        ("continents", "Continents", "normal"), ("cities", "Capitals", "normal"), ("prefixes", "DXCC prefixes", "normal")]
LAND, SEA_SHALLOW, SEA_DEEP = (247, 247, 243), (224, 231, 237), (212, 223, 233)
HALO = ("#ffffff", 0.75)
INK = "#27364a"               # prefixes
GRID = "#6a5a96"              # Maidenhead lines
GRID_INK = "#43337a"          # Maidenhead lettering: darker than the lines so it reads over the tints
CQ_COL, ITU_COL = "#c0651c", "#2a6aa6"
TINTS = {"NA": (214, 232, 200), "SA": (198, 232, 220), "EU": (224, 214, 242), "AF": (240, 226, 190),
         "AS": (240, 214, 214), "OC": (240, 221, 196), "AN": (240, 244, 249)}       # by cty.dat's continent code
CONT_NAME = {"North America": "NA", "South America": "SA", "Europe": "EU", "Africa": "AF", "Asia": "AS", "Oceania": "OC", "Antarctica": "AN"}
EURASIA_SPLIT = 60.0          # Russia: European (UA) west of the Urals, Asiatic (UA9) east of them
SEAM = shapely.union_all([box(179.99, -91, 181, 91), box(-181, -91, -179.99, 91)])

# DXCC entities that are an office, not a territory: they take no share of the country they sit in
# (Sovereign Military Order of Malta, ITU Geneva, UN Vienna, UN New York)
NO_AREA = {"1A", "4U1I", "4U1V", "4U1U"}
# DXCC entities that are an islet or an enclave within or beside a much bigger country: Natural Earth draws no
# land of their own, so they get a small label (and a dot) at their cty.dat position, never a share of the neighbour's
# area: Market Reef (beside Sweden), St. Paul Island (off Cape Breton), Guantanamo Bay (in Cuba), Mount Athos (in Greece)
TINY = {"OJ0", "CY9", "KG4", "SV/a"}
CLUSTER_GAP = 1.0             # degrees: land of one Natural Earth country closer than this is one island group / one country
INSIDE = 0.02                 # degrees: a cty.dat position this close to a piece of land is on it
_CACHE = {}
CONT_CODES = {"North America": "NA", "South America": "SA", "Europe": "EU", "Africa": "AF", "Asia": "AS", "Oceania": "OC", "Antarctica": "AN"}


# ---------- DXCC entities placed on Natural Earth countries ----------
def _ne(cache):
    """the polygon pieces of Natural Earth's countries: (pieces, record of each, record number of each, STRtree)"""
    key = ("ne", str(cache))
    if key not in _CACHE:
        parts, recs, rid = [], [], []
        for n, (g, r) in enumerate(oz.layer(Path(cache), "ne_10m_admin_0_countries")):
            for poly in getattr(g, "geoms", [g]):
                if poly.geom_type == "Polygon" and not poly.is_empty:
                    parts.append(poly)
                    recs.append(r)
                    rid.append(n)
        _CACHE[key] = (parts, recs, rid, STRtree(parts))
    return _CACHE[key]


def _cluster(cache, i):
    """indices of the pieces that make one island group or country with piece i: pieces of the same
    Natural Earth country, chained together by gaps under CLUSTER_GAP degrees (the Philippines, Hawaii)"""
    parts, recs, rid, tree = _ne(cache)
    key = ("cl", str(cache))
    memo = _CACHE.setdefault(key, {})
    if i in memo:
        return memo[i]
    seen, todo = {i}, [i]
    while todo:
        j = todo.pop()
        x0, y0, x1, y1 = parts[j].bounds
        for k in tree.query(box(x0 - CLUSTER_GAP, y0 - CLUSTER_GAP, x1 + CLUSTER_GAP, y1 + CLUSTER_GAP)):
            k = int(k)
            if k not in seen and rid[k] == rid[i] and parts[k].distance(parts[j]) <= CLUSTER_GAP:
                seen.add(k)
                todo.append(k)
    members = sorted(seen)
    for m in members:
        memo[m] = members
    return members


def _piece(cache, e):
    """index of the Natural Earth piece of land that holds a cty.dat entity's position: the smallest piece
    holding or touching it (the Vatican, not Italy), else the nearest within 0.6 degrees, else None"""
    parts, recs, rid, tree = _ne(cache)
    pt = Point(e["lon"], e["lat"])
    inside = [int(i) for i in tree.query(pt.buffer(INSIDE), predicate="intersects")]
    if inside:
        return min(inside, key=lambda j: parts[j].area)
    i = int(tree.nearest(pt))
    return i if pt.distance(parts[i]) <= 0.6 else None


def entities(cache):
    """[(entity, land (degrees) or None, number of entities sharing that land)] sorted most
    important first. An entity's land is the island group / country of the Natural Earth piece
    that holds its cty.dat position (or the nearest piece within 0.6 degrees): its drawn area is
    that land's, shared equally with any other entity on it. TINY entities, and ones Natural
    Earth draws no land for, have none (they are placed at their cty.dat position)."""
    key = ("ent", str(cache))
    if key in _CACHE:
        return _CACHE[key]
    parts, recs, rid, tree = _ne(cache)
    out = []
    for e in D.load_cty(cache):
        if e["wae"] or not (ob.LAT_BOTTOM - 0.5 < e["lat"] < ob.LAT_TOP + 0.5):
            continue
        i = None if e["prefix"] in TINY else _piece(cache, e)
        out.append([e, None if i is None else _cluster(cache, i)[0], i])
    share = {}
    for e, root, i in out:
        if root is not None and e["prefix"] not in NO_AREA:
            share[root] = share.get(root, 0) + 1
    lands = {}
    def land(root):
        if root not in lands:
            lands[root] = unary_union([parts[m] for m in _cluster(cache, root)])
        return lands[root]
    res = []
    for e, root, i in out:
        if root is None:
            res.append((e, None, 0))
        elif e["prefix"] in NO_AREA:
            res.append((e, parts[i], 0))             # an office: no area of its own, just its place
        else:
            res.append((e, land(root), share[root]))
    res.sort(key=lambda t: (t[1] is None, t[2] == 0, -(t[1].area / max(t[2], 1)) if t[1] is not None else 0))
    _CACHE[key] = res
    return res


def part_continents(cache):
    """[(polygon piece (degrees), continent code NA SA EU AF AS OC AN)] for every piece of land of Natural
    Earth's countries, the continent being the one cty.dat gives the DXCC entity that holds it. Pieces no
    entity holds take it from a piece of the same island group, else Natural Earth's own continent field
    (Russia is told apart further at EURASIA_SPLIT: its entities are in both Europe and Asia)."""
    key = ("pc", str(cache))
    if key in _CACHE:
        return _CACHE[key]
    parts, recs, rid, tree = _ne(cache)
    direct = {}                                      # piece -> continents of the entities whose position is on it
    for e in D.load_cty(cache):
        if e["wae"] or e["prefix"] in TINY or e["prefix"] in NO_AREA:
            continue
        i = _piece(cache, e)
        if i is not None:
            direct.setdefault(i, []).append(e["cont"])
    out = []
    for i, poly in enumerate(parts):
        if recs[i].get("ADM0_A3") == "RUS":          # Russia spans two continents: Europe west of the Urals, Asia east of them
            for half, c in ((poly.intersection(box(0, -90, EURASIA_SPLIT, 90)), "EU"), (poly.difference(box(0, -90, EURASIA_SPLIT, 90)), "AS")):
                if not half.is_empty:
                    out.append((half, c))
            continue
        conts = direct.get(i) or next((direct[m] for m in _cluster(cache, i) if m in direct), None)
        if not conts:                                # else the nearest piece of the same country an entity holds (Kalimantan: Indonesia is Oceania)
            owned = [k for k in direct if rid[k] == rid[i]]
            if owned:
                conts = direct[min(owned, key=lambda k: parts[k].distance(poly))]
        cont = max(set(conts), key=conts.count) if conts else CONT_CODES.get(recs[i].get("CONTINENT") or "")
        out.append((poly, cont or "AN"))
    _CACHE[key] = out
    return out


def prefix_labels(S):
    """DXCC primary prefixes on their countries (and, on the zoom maps, the entity name below). Sized by the
    area the entity has to itself; an islet or enclave (no land of its own) gets a small label beside a dot.
    Nothing is set under 9 px at 1080p: the world map names the countries big enough to carry it."""
    P, s, world = S.P, S.s, S.world
    n, fallback = 0, set()
    groups = {}
    for e, part, nshare in entities(S.cache):
        if part is not None and nshare > 1:
            groups.setdefault(id(part), []).append(e)
    for e, part, nshare in entities(S.cache):
        if e["prefix"] in NO_AREA:                    # an office, not a place on the map
            continue
        x, y = float(P.x(P.lon(e["lon"]))), float(P.y(e["lat"]))
        if part is not None:
            vis = P.clip(part)                       # the piece in view (a view across 180 follows on past it)
            if nshare == 1:
                pt, area = S.anchor(vis) if vis is not None else (None, 0.0)
                if pt is None:
                    continue
                x, y = pt.x, pt.y
            else:
                area = (P.geom(vis).intersection(S.canvas).area / (s * s) / nshare) if vis is not None and nshare else 0.0
        else:
            area = 0.0
        if part is not None and nshare > 1 and not (0 <= x <= P.w and 0 <= y <= P.h) and id(part) not in fallback:
            vis = P.clip(part)                       # an entity whose own position is off the view but whose country shows (Asiatic Russia on the Alaska map)
            pt, a2 = S.anchor(vis) if vis is not None else (None, 0.0)
            if pt is not None and a2 >= 120 ** 2:
                lon_a = P.left + pt.x / P.w * P.span
                near = min(groups[id(part)], key=lambda q: abs((q["lon"] - lon_a + 180) % 360 - 180))
                if near is e:                        # the sharer whose position is nearest the visible piece
                    fallback.add(id(part))
                    x, y, area = pt.x, pt.y, a2 / nshare
        if not (0 <= x <= P.w and 0 <= y <= P.h):
            continue
        # sizes by the area (at 3600 wide) each entity has to itself; 20 is the smallest (9 px on a 1080p screen)
        if world:
            if part is None or area < 28 ** 2:
                continue
            size = (30 if area >= 250 ** 2 else 24 if area >= 100 ** 2 else 20) * s
        else:
            size = (48 if area >= 300 ** 2 else 36 if area >= 120 ** 2 else 28 if area >= 50 ** 2 else 22 if area >= 20 ** 2 else 20) * s
        name = e["name"]
        two_lines = (not world) and size >= 28 * s
        w = max(ob.measure(e["prefix"], "Liberation Sans", size, "bold", 0.04 * size), ob.measure(name, "Liberation Sans", 20 * s) if two_lines else 0)
        h = size * 1.05 + (20 * s * 1.25 if two_lines else 0)
        tiny = part is None                          # a dot at its place, the label just off it
        offsets = (-size * 0.95, size * 0.95, -size * 1.9, size * 1.9) if tiny else (0, size * 0.9, -size * 0.9, size * 1.8, -size * 1.8)
        placed = False
        tries = [(0, dy) for dy in offsets] + ([] if tiny else [(dx, dy) for dx in (w * 0.8, -w * 0.8) for dy in offsets])
        for dx, dy in tries:
            bx = (x + dx - w / 2, y + dy - h / 2, x + dx + w / 2, y + dy + h / 2)
            if S.L.free(bx, pad=max(2 * s, size * 0.12)):
                S.L.take(bx)
                top = y + dy - h / 2
                S.put_text("prefixes", x + dx, top + size * 0.82, e["prefix"], "Liberation Sans", size, "bold", 0.04 * size, "middle", INK)
                if two_lines:
                    S.put_text("prefixes", x + dx, top + size * 1.05 + 20 * s * 0.95, name, "Liberation Sans", 20 * s, "", 0, "middle", "#3a475a")
                if tiny:
                    S.svg["prefixes"].append(f'<circle cx="{fmt(x)}" cy="{fmt(y)}" r="{fmt(2.4 * s)}" fill="{INK}" fill-opacity="0.8" stroke="#ffffff" stroke-width="{fmt(0.8 * s)}"/>')
                placed = True
                break
        n += placed
    return n


# ---------- continents, zones, grid ----------
def fills_and_continents(S, land_px):
    """continent tints, each piece of land in the continent cty.dat gives its DXCC entity (so French Guiana
    is South American, Hawaii Oceanian), and the big faint continent abbreviations over them"""
    P, s = S.P, S.s
    by_cont = {}
    S.svg["fills"].append("<g>")
    for poly, cont in part_continents(S.cache):
        gg = P.clip(poly)
        if gg is None:
            continue
        S.svg["fills"].append(f'<path fill="rgb{TINTS[cont]}" d="{path_d(P.geom(gg))}"/>')
        by_cont.setdefault(cont, []).append(gg)
    S.svg["fills"].append("</g>")
    # continent abbreviations: big, faint, under everything else (they take no room)
    for cn, gs in by_cont.items():
        if cn not in CONT_NAME.values() or cn == "AN":
            continue
        pt, area = S.anchor(unary_union(gs))
        if pt is None or area < 60 ** 2:
            continue
        size = min(190, max(40, 0.2 * math.sqrt(area))) * s
        S.svg["continents"].append(f'<text x="{fmt(pt.x)}" y="{fmt(pt.y + size * 0.36)}" font-family="Liberation Sans" font-weight="bold" '
                                   f'font-size="{fmt(size)}" letter-spacing="{fmt(size * 0.12)}" text-anchor="middle" fill="#2f3f5a" fill-opacity="0.16">{cn}</text>')


def zones(cache, name):
    """[(outline lines without the cuts along 180, polygon, number)] of a zone set"""
    key = ("zones", str(cache), name)
    if key not in _CACHE:
        gj = json.loads((Path(cache) / "ham" / f"{name}.geojson").read_text())
        num = "cq_zone_number" if name == "cqzones" else "itu_zone_number"
        out = []
        for f in gj["features"]:
            g = ob.polys_only(shapely.make_valid(shape(f["geometry"])))
            out.append((g.boundary.difference(SEAM), g, f["properties"][num]))
        _CACHE[key] = out
    return _CACHE[key]


def zone_lines(S, name):
    """the outline of a zone set in the scene's pixels, joined into as few long lines as it will go
    (a boundary the source cuts into short pieces must still dash as one line)"""
    segs = []
    for bd, g, num in zones(S.cache, name):
        c = S.P.clip(bd)
        if c is not None:
            px = S.P.geom(c)
            segs.extend(q for q in getattr(px, "geoms", [px]) if q.geom_type == "LineString" and q.length > 0)
    if not segs:
        return MultiLineString()
    merged = linemerge(unary_union(segs))
    return merged if merged.geom_type == "MultiLineString" else MultiLineString([merged])


def dash_geom(lines, dash, gap):
    """lines cut into dashes: each line gets a whole number of (dash + gap) periods, so every
    line, long or short, shows its dashes. Returns a MultiLineString."""
    if getattr(lines, "geoms", None) is not None and len(lines.geoms) > 1:
        lines = linemerge(unary_union(lines))
    out = []
    for line in getattr(lines, "geoms", [lines]):
        if line.length <= 0:
            continue
        n = max(1, round(line.length / (dash + gap)))
        period = line.length / n
        on = period * dash / (dash + gap)
        for i in range(n):
            seg = substring(line, i * period, i * period + on)
            if seg.geom_type == "LineString" and seg.length > 0:
                out.append(seg)
    return MultiLineString(out)


ITU_DASH = (20, 14)            # on / off, in pixels at 3600 wide: 9 on / 6 off at 1080p, so a dash is still a dash over a border line


def zone_part(S, part, name, colour, dash):
    P, s, world = S.P, S.s, S.world
    chips = []
    for bd, g, num in zones(S.cache, name):
        gc = P.clip(g)
        if gc is not None:
            pt, area = S.anchor(gc)
            if pt is not None and area >= (60 if world else 120) ** 2:
                chips.append((num, pt))
    lines = zone_lines(S, name)
    if dash:                                        # drawn as real dashes: a dash array restarts on every little piece
        lines = dash_geom(lines, dash[0] * s, dash[1] * s)
    d = path_d(lines) if not lines.is_empty else ""
    wd = (1.4 if world else 2.2) * s
    if dash:                                        # a white edge on each dash keeps it apart from a border line it runs along
        S.svg[part].append(f'<path fill="none" stroke="#ffffff" stroke-opacity="0.7" stroke-width="{wd * 2.1}" stroke-linejoin="round" stroke-linecap="butt" d="{d}"/>')
    S.svg[part].append(f'<path fill="none" stroke="{colour}" stroke-opacity="0.9" stroke-width="{wd}" stroke-linejoin="round" stroke-linecap="butt" d="{d}"/>')
    return chips


def zone_chips(S, part, chips, colour):
    """the zone numbers: a small white chip each, placed where there is room"""
    s, world = S.s, S.world
    size = 20 * s
    n = 0
    for num, pt in chips:
        txt = str(num)
        w, h = ob.measure(txt, "Liberation Sans", size, "bold") + 0.7 * size, size * 1.35
        for dy, dx in ((0, 0), (h * 1.1, 0), (-h * 1.1, 0), (0, w * 1.2), (0, -w * 1.2), (h * 1.1, w * 1.2), (-h * 1.1, -w * 1.2)):
            bx = (pt.x + dx - w / 2, pt.y + dy - h / 2, pt.x + dx + w / 2, pt.y + dy + h / 2)
            if S.L.free(bx, pad=1.5 * s):
                S.L.take(bx)
                S.svg[part].append(f'<rect x="{fmt(bx[0])}" y="{fmt(bx[1])}" width="{fmt(w)}" height="{fmt(h)}" rx="{fmt(h * 0.3)}" fill="#ffffff" fill-opacity="0.88" '
                                   f'stroke="{colour}" stroke-width="{fmt(1.2 * s)}"/>')
                S.svg[part].append(f'<text x="{fmt(pt.x + dx)}" y="{fmt(pt.y + dy + size * 0.36)}" font-family="Liberation Sans" font-weight="bold" font-size="{fmt(size)}" '
                                   f'text-anchor="middle" fill="{colour}">{txt}</text>')
                n += 1
                break
    return n


def locator(lon, lat):
    """the four-character Maidenhead locator (field and square) of a position: EN61 for Chicago"""
    x, y = lon + 180.0, lat + 90.0
    return f"{chr(65 + int(x // 20))}{chr(65 + int(y // 10))}{int((x % 20) // 2)}{int(y % 10)}"


def maidenhead(S):
    """field lines every 20 x 10 degrees with the field letters (AA..RR) in each field's top left
    corner, and on the zoom maps the faint lines of the 2 x 1 degree squares (their names:
    square_names, drawn once everything else has its place)"""
    P, s, world, ppd = S.P, S.s, S.world, S.ppd
    lonx = lambda lon: float(P.x(P.lon(lon)))
    laty = lambda lat: float(P.y(lat))
    d = []
    for i in range(1, 18):
        x = lonx(-180 + 20 * i)
        if 0 < x < P.w:
            d.append(f"M{fmt(x)} 0 V{P.h}")
    for j in range(1, 18):
        y = laty(-90 + 10 * j)
        if 0 < y < P.h:
            d.append(f"M0 {fmt(y)} H{P.w}")
    S.svg["maidenhead"].append(f'<path fill="none" stroke="{GRID}" stroke-opacity="0.6" stroke-width="{(1.2 if world else 1.8) * s}" stroke-dasharray="{9 * s} {6 * s}" d="{" ".join(d)}"/>')
    size = (26 if world else 40) * s                 # one size everywhere; 12 px / 18 px at 1080p
    for i in range(18):
        for j in range(18):
            x0 = lonx(-180 + 20 * i)
            x1 = x0 + 20 / P.span * P.w
            y0, y1 = laty(-80 + 10 * j), laty(-90 + 10 * j)
            cx0, cx1, cy0, cy1 = max(x0, 0), min(x1, P.w), max(y0, 0), min(y1, P.h)
            if cx1 - cx0 < 60 * s or cy1 - cy0 < 40 * s:
                continue
            name = f"{chr(65 + i)}{chr(65 + j)}"
            w = ob.measure(name, "Liberation Sans", size, "bold", size * 0.06)
            bx = (cx0 + 6 * s, cy0 + 6 * s, cx0 + 6 * s + w, cy0 + 6 * s + size * 1.05)
            S.L.take(bx)                             # the other labels keep clear of it
            S.put_text("maidenhead", bx[0], bx[1] + size * 0.82, name, "Liberation Sans", size, "bold", size * 0.06, "start", GRID_INK, opacity=0.62)
    if world or ppd < 21:                     # 21: the widest regional map (South America, 21.7 px/deg) keeps its squares
        return
    # the squares: faint lines
    d = []
    for k in range(180):
        x = lonx(-180 + 2 * k)
        if 0 < x < P.w and k % 10:
            d.append(f"M{fmt(x)} 0 V{P.h}")
    for k in range(180):
        y = laty(-90 + k)
        if 0 < y < P.h and k % 10:
            d.append(f"M0 {fmt(y)} H{P.w}")
    S.svg["gridsq"].append(f'<path fill="none" stroke="{GRID}" stroke-opacity="0.32" stroke-width="{0.8 * s}" d="{" ".join(d)}"/>')


SQUARE_PX = 22                 # the square names' size at 3600 wide: 10 px at 1080p


def square_names(S):
    """the Maidenhead square names (EN61), one in each 2 x 1 degree square, from the bottom of the map to
    the top of it. Where the view is wide the squares are too small for every name: every second column
    or row is named. A name that would sit on a label already placed is left out (call this last)."""
    P, s, world, ppd = S.P, S.s, S.world, S.ppd
    if world or ppd < 21:
        return 0
    size = SQUARE_PX * s
    w = ob.measure("MM00", "Liberation Sans Narrow", size)
    kx = 1 if 2 * ppd * s >= 1.6 * w else 2 if 4 * ppd * s >= 1.6 * w else 3          # at least a name and a half between names across
    n = 0
    for fi in range(0, 180, kx):
        lon0 = -180 + 2 * fi
        x = float(P.x(P.lon(lon0 + 1)))
        if not (0 < x < P.w):
            continue
        last_y = None
        for fj in range(180):
            lat0 = -90 + fj
            y = float(P.y(lat0 + 0.5))
            if not (0 < y < P.h):
                continue
            if last_y is not None and abs(last_y - y) < size * 1.8:         # rows closer than 1.8 name heights: skip one
                continue
            bx = (x - w / 2, y - size * 0.5, x + w / 2, y + size * 0.5)
            if not S.L.free(bx, pad=0):
                continue
            last_y = y
            n += 1
            S.put_text("gridsq", x, y + size * 0.34, locator(lon0 + 1, lat0 + 0.5), "Liberation Sans Narrow", size, "", 0, "middle", GRID_INK, opacity=0.8)
    return n


def capitals(S):
    """capitals (and the larger cities, on the closer zoom maps), 9 px or more at 1080p"""
    P, s, ppd = S.P, S.s, S.ppd
    cut = 1 if ppd < 40 else 2 if ppd < 50 else 3
    items = []
    for g, r in S.layer("ne_10m_populated_places"):
        lat, lon = r.get("LATITUDE"), r.get("LONGITUDE")
        cap = r.get("FEATURECLA") == "Admin-0 capital"
        if lat is None or not (cap or rank(r, "SCALERANK") <= cut):
            continue
        x, y = float(P.x(P.lon(lon))), float(P.y(lat))
        if 0 <= x <= P.w and 0 <= y <= P.h:
            items.append((x, y, r, cap))
    for x, y, r, cap in sorted(items, key=lambda t: (not t[3], rank(t[2], "SCALERANK"), -(t[2].get("POP_MAX") or 0))):
        rk = rank(r, "SCALERANK")
        dot = (x - 3 * s, y - 3 * s, x + 3 * s, y + 3 * s)
        nm = r.get("NAMEASCII") or r.get("NAME") or ""
        if not nm or not S.L.free(dot, pad=0):
            continue
        size = (24 if rk <= 1 else 22 if rk <= 3 else 20) * s
        if S.point_label("cities", x, y, nm.upper() if cap else nm, "Liberation Sans", size, "bold" if cap else "", "#2f3a4a"):
            S.L.take(dot)
            S.svg["cities"].append(f'<circle cx="{fmt(x)}" cy="{fmt(y)}" r="{fmt((3.4 if cap else 2.8) * s)}" fill="#2f3a4a" stroke="#fff" stroke-width="{0.5 * s}"/>')


def draw(S, land_px):
    P, s, world = S.P, S.s, S.world
    fills_and_continents(S, land_px)
    S.svg["states"].append(f'<g fill="none" stroke="#9aa4b1" stroke-opacity="0.7" stroke-width="{(0.5 if world else 1.1) * s}" stroke-linejoin="round">')
    for g, r in S.view("ne_10m_admin_1_states_provinces_lines", lambda r: r.get("ADM0_A3") in C.STATE_COUNTRIES):
        S.svg["states"].append(f'<path d="{path_d(P.geom(g))}"/>')
    S.svg["states"].append("</g>")
    S.svg["borders"].append(f'<path fill="none" stroke="#6f7c8c" stroke-width="{(0.7 if world else 0.9) * s}" stroke-linejoin="round" d="{path_d(land_px.boundary)}"/>')
    S.svg["borders"].append(f'<g fill="none" stroke="#5d6a7b" stroke-width="{(0.9 if world else 1.7) * s}" stroke-linejoin="round">')
    for g, r in S.view("ne_10m_admin_0_boundary_lines_land"):
        S.svg["borders"].append(f'<path d="{path_d(P.geom(g))}"/>')
    S.svg["borders"].append("</g>")
    maidenhead(S)
    cq_chips = zone_part(S, "cq", "cqzones", CQ_COL, None)
    itu_chips = zone_part(S, "itu", "ituzones", ITU_COL, ITU_DASH)
    # labels, most important first
    nstate = 0 if world else C.state_letters(S, "states", "#66727f", opacity=0.9)
    npre = prefix_labels(S)
    if not world:
        capitals(S)
    zone_chips(S, "cq", cq_chips, CQ_COL)
    zone_chips(S, "itu", itu_chips, ITU_COL)
    square_names(S)
    return npre


def make_scene(cache, vp, K, world):
    S = C.Scene(cache, vp, K, [pid for pid, _, _ in SPEC], world=world, halo=HALO)
    land_px, land_mask = S.land()
    base = C.quiet_base(S, land_mask, LAND, SEA_SHALLOW, SEA_DEEP, land_k=0.3, sea_k=0.08)
    if land_px is not None:
        n = draw(S, land_px)
        print(f"  {n} prefixes", flush=True)
    return S, base


if __name__ == "__main__":
    C.main(make_scene, STYLE, SPEC)
