#!/usr/bin/env python3
"""The open "Human" style of TerraCron: the human footprint on a quiet land and sea
base. Populated places sized by population, population density, urban areas, roads,
railways, ports and airports; borders and country names kept light so the people read first.
The world map (in switchable parts, like Oceanic) and the 13 regional zoom maps.

Sources (all open; see open_style_data.py for where each is fetched)
  Natural Earth 1:10m vectors (public domain) - countries, states, lakes, rivers, roads,
    railroads, ports, airports, urban areas, populated places.
  GPW v4.11 population density 2020, CIESIN Columbia University / NASA SEDAC, CC BY 4.0,
    through the NASA GIBS layer GPW_Population_Density_2020.
  NOAA ETOPO 2022 (public domain) - the faint hillshade of the base.
Credit line: open_style_data.CREDIT_HUMAN.

Usage: open_human.py [--cache DIR] [--out DIR] [--k 2] [--only NA,EU] [--jobs 2] [--no-world] [--no-zoom]
Needs the data of open_basemap.py --fetch and open_style_data.py.
"""
import math
from pathlib import Path

import numpy as np
from PIL import Image
from scipy import ndimage
import shapely
from shapely.ops import unary_union

import open_basemap as ob
import open_zoom as oz
import open_style_common as C
import open_style_data as D
from open_basemap import fmt, path_d, rank

STYLE = "human"
SPEC = [("relief", "Land & sea", "normal"), ("density", "Population density", "multiply"), ("urban", "Urban areas", "normal"),
        ("water", "Lakes & rivers", "normal"), ("states", "State & province lines", "normal"),
        ("borders", "Borders & coastlines", "normal"), ("rail", "Railways", "normal"), ("roads", "Roads", "normal"),
        ("ports", "Ports", "normal"), ("airports", "Airports", "normal"), ("countrynames", "Country names", "normal"),
        ("cities", "Cities by population", "normal")]
LAND, SEA_SHALLOW, SEA_DEEP = (243, 239, 230), (207, 223, 235), (190, 210, 228)
INK, QUIET_INK, URBAN, DOT = "#2a2321", "#4f4943", "#a8392b", "#2d2468"
HALO = ("#fbf8f2", 0.92)
PLATE = ("#fbf8f2", 0.8)        # behind city names: they sit on the densest, darkest ground
DENSITY_FLOOR = 0.03        # a place of 250 000+ with no more density than this around it is not a city

# density index (0..1 along the GPW colour ramp) -> colour and strength; the ramp's palest class is "almost nobody"
DENSITY_STOPS = [(0.0, (255, 240, 205), 0.0), (0.012, (255, 238, 196), 0.14), (0.07, (254, 228, 165), 0.3), (0.2, (253, 208, 130), 0.42),
                 (0.36, (248, 174, 96), 0.56), (0.55, (230, 122, 72), 0.7), (0.8, (190, 70, 62), 0.8), (1.0, (140, 40, 70), 0.86)]


def density_rgba(idx, has, land_cov):
    """RGBA image array from the density index; land only, holes in the data filled from the nearest cell"""
    near = ndimage.distance_transform_edt(~has, return_distances=True, return_indices=True)
    dist, ind = near
    filled = np.where(has, idx, np.where(dist <= 4, idx[ind[0], ind[1]], 0.0))
    ks = np.array([s[0] for s in DENSITY_STOPS])
    rgb = np.stack([np.interp(filled, ks, [s[1][i] for s in DENSITY_STOPS]) for i in range(3)], axis=-1)
    a = np.interp(filled, ks, [s[2] for s in DENSITY_STOPS]) * land_cov
    return np.dstack([rgb, a * 255]).clip(0, 255).astype(np.uint8)


def place_pop(r):
    """the population to print for a Natural Earth populated place. POP_MAX is the metropolitan figure; POP_OTHER
    is a second source's. A POP_MAX with no second source at all is not trusted: the city's own figure POP_MIN
    is used (Amaravati, 5.8M against 103k - it is the only such place of 250 000+)."""
    pop = r.get("POP_MAX") or 0
    if r.get("POP_OTHER") is None and (r.get("POP_MIN") or 0) > 0:
        return min(pop, r["POP_MIN"])
    return pop


_BAD = {}


def implausible_places(cache):
    """NE_ID of the populated places (250 000+) whose population cannot be right, judged against GPW:
    a city with next to no people around it (a 980 000 'Natal' in the Amazon forest), and, of several places of one
    name and country that carry the very same figure far apart, all but the one with the most people around it
    (the figure was copied from the real one)"""
    key = str(cache)
    if key in _BAD:
        return _BAD[key]
    idx, has = D.density_index(D.gpw_world(cache))
    mx = ndimage.maximum_filter(idx, size=5)
    H, W = mx.shape
    dens = {}
    rows = []
    for g, r in oz.layer(Path(cache), "ne_10m_populated_places"):
        pop = place_pop(r)
        lat, lon = r.get("LATITUDE"), r.get("LONGITUDE")
        if lat is None or pop < 250_000:
            continue
        x = min(W - 1, max(0, int((lon + 180) / 360 * W)))
        y = min(H - 1, max(0, int((oz.merc_v(lat) - 0.177) / 0.574 * H)))
        dens[r.get("NE_ID")] = float(mx[y, x])
        rows.append((r, pop))
    bad = {i for i, d in dens.items() if d < DENSITY_FLOOR}
    groups = {}
    for r, pop in rows:
        groups.setdefault((r.get("NAMEASCII"), r.get("ADM0NAME"), r.get("POP_MAX")), []).append(r)
    for rs in groups.values():
        apart = [r for r in rs if any(abs(r["LATITUDE"] - q["LATITUDE"]) + abs(r["LONGITUDE"] - q["LONGITUDE"]) > 1.0 for q in rs)]
        if len(apart) > 1:
            best = max(apart, key=lambda r: dens[r.get("NE_ID")])
            bad |= {r.get("NE_ID") for r in apart if r is not best}
    _BAD[key] = bad
    return bad


def population_label(pop):
    return f"{pop / 1e6:.1f}M" if pop >= 1e6 else f"{round(pop / 1e3):,}k"


def draw(S, land_px, land_mask):
    """fill the scene's parts"""
    P, s, ppd, world = S.P, S.s, S.ppd, S.world
    zf = 1.0 if world else 1.7                                # zoom maps are drawn bigger: 1080p shows them at about half size
    svg = S.svg

    # ----- density (a raster part, at output size) -----
    im = D.gpw_world(S.cache) if world else D.gpw_view(S.cache, S.vp, S.ow, S.oh)
    if im.size != (S.ow, S.oh):
        im = im.resize((S.ow, S.oh), Image.BILINEAR)
    idx, has = D.density_index(im)
    cov = np.asarray(Image.fromarray((land_mask * 255).astype(np.uint8)).resize((S.ow, S.oh), Image.BOX)).astype(np.float32) / 255
    S.rasters["density"] = Image.fromarray(density_rgba(idx, has, cov), "RGBA")

    # ----- urban areas -----
    svg["urban"].append(f'<g fill="{URBAN}" stroke="{URBAN}" stroke-width="{(0.5 if world else 0.8) * s}" stroke-linejoin="round" fill-opacity="0.85">')
    for g, r in S.view("ne_10m_urban_areas"):
        svg["urban"].append(f'<path d="{path_d(P.geom(g))}"/>')
    svg["urban"].append("</g>")

    # ----- water -----
    lakes = [(g, r) for g, r in S.view("ne_10m_lakes") if rank(r, "scalerank") <= (9 if ppd >= 40 else 6)]
    svg["water"].append(f'<g fill="rgb{SEA_SHALLOW}" stroke="#8fb0cc" stroke-width="{0.4 * s}">')
    for g, r in lakes:
        svg["water"].append(f'<path d="{path_d(P.geom(g))}"/>')
    svg["water"].append(f'</g><g fill="none" stroke="#9dbbd4" stroke-width="{(0.5 if world else 0.8) * s}" stroke-linejoin="round" stroke-linecap="round">')
    for g, r in S.view("ne_10m_rivers_lake_centerlines"):
        if rank(r, "scalerank") <= (9 if ppd >= 40 else 5):
            svg["water"].append(f'<path d="{path_d(P.geom(g))}"/>')
    svg["water"].append("</g>")

    # ----- states, borders, coast -----
    svg["states"].append(f'<g fill="none" stroke="#c4bcb2" stroke-width="{(0.5 if world else 1.1) * s}" stroke-linejoin="round">')
    for g, r in S.view("ne_10m_admin_1_states_provinces_lines", lambda r: r.get("ADM0_A3") in C.STATE_COUNTRIES):
        svg["states"].append(f'<path d="{path_d(P.geom(g))}"/>')
    svg["states"].append("</g>")
    svg["borders"].append(f'<path fill="none" stroke="#8c97a2" stroke-width="{(0.7 if world else 0.9) * s}" stroke-linejoin="round" d="{path_d(land_px.boundary)}"/>')
    svg["borders"].append(f'<g fill="none" stroke="#9b9289" stroke-width="{(0.8 if world else 1.6) * s}" stroke-linejoin="round">')
    for g, r in S.view("ne_10m_admin_0_boundary_lines_land"):
        svg["borders"].append(f'<path d="{path_d(P.geom(g))}"/>')
    svg["borders"].append("</g>")

    # ----- railways -----
    rail_cut = 4 if world else 6 if ppd < 40 else 8
    svg["rail"].append(f'<g fill="none" stroke="#4d4741" stroke-width="{(0.5 if world else 0.9) * s}" stroke-linejoin="round" stroke-opacity="0.85">')
    for g, r in S.view("ne_10m_railroads", lambda r: rank(r, "scalerank", 10) <= rail_cut and "ferry" not in (r.get("featurecla") or "").lower()):
        svg["rail"].append(f'<path d="{path_d(P.geom(g))}"/>')
    svg["rail"].append("</g>")

    # ----- roads (and the US interstate numbers on the zoom maps) -----
    road_cut = 3 if world else 10 if ppd >= 40 else 7 if ppd >= 30 else 5
    minor, major, routes = [], [], {}
    for g, r in S.view("ne_10m_roads"):
        kind = r.get("type") or ""
        if kind.startswith("Ferry") or kind == "Track" or rank(r, "scalerank") > road_cut:
            continue
        gp = P.geom(g)
        is_major = kind in ("Major Highway", "Beltway", "Bypass")
        if world and not is_major:
            continue
        (major if is_major else minor).append(path_d(gp))
        num = (r.get("name") or "").strip()
        if not world and r.get("sov_a3") == "USA" and r.get("level") == "Interstate" and num.isdigit():
            routes.setdefault(num, []).append(gp)
    svg["roads"].append(f'<g fill="none" stroke="#c0623f" stroke-linejoin="round" stroke-linecap="round">')
    if minor:
        svg["roads"].append(f'<path stroke-width="{0.5 * s}" stroke-opacity="0.55" d="{" ".join(minor)}"/>')
    svg["roads"].append(f'<path stroke-width="{(0.55 if world else 1.1) * s}" stroke-opacity="0.9" d="{" ".join(major)}"/></g>')

    # ----- names: placed in priority order, each takes its box so later ones avoid it -----
    nstate = 0 if world else C.state_letters(S, "countrynames", QUIET_INK, opacity=1)
    country_names(S, world)
    places(S, world, zf)
    if routes:
        C.interstate_shields(S, "roads", routes)
    transport(S, world, zf)
    return nstate


def country_names(S, world):
    """country names, none under 9 px at 1080p (19.5 at 3600 wide); a thick halo keeps them readable over the density"""
    P, s = S.P, S.s
    if world:                              # as Oceanic's world map, in a quiet ink
        ranked = sorted(S.view("ne_10m_admin_0_countries"), key=lambda t: (t[1].get("LABELRANK") or 9, -t[0].area))
        for g, r in ranked:
            rk = r.get("LABELRANK") or 9
            lx, ly = r.get("LABEL_X"), r.get("LABEL_Y")
            if rk > 3 or lx is None or not (ob.LAT_BOTTOM < ly < ob.LAT_TOP):
                continue
            area = P.geom(g).area / (s * s)
            if area < 30 ** 2:
                continue
            nm = (r.get("NAME") or "").upper()
            x, y = float(P.x(lx)), float(P.y(ly))
            if rk <= 2:
                S.block("countrynames", x, y, [nm], "Liberation Serif", 24 * s, "", 6 * s, QUIET_INK, opacity=1, halo_w=0.34)
            else:
                S.block("countrynames", x, y, [nm], "Liberation Serif", 20 * s, "", 2 * s, QUIET_INK, opacity=1, halo_w=0.34)
        return
    for g, r in sorted(S.view("ne_10m_admin_0_countries"), key=lambda t: -t[0].area):
        pt, area = S.anchor(g)
        if pt is None or area < 34 ** 2:                     # (the biggest country in view gets its name too)
            continue
        nm = (r.get("NAME") or "").upper()
        if area >= 300 ** 2:
            S.block("countrynames", pt.x, pt.y, [nm], "Liberation Serif", 34 * s, "", 14 * s, QUIET_INK, opacity=1, halo_w=0.3)
        elif area >= 120 ** 2:
            S.block("countrynames", pt.x, pt.y, [nm], "Liberation Serif", 26 * s, "", 5.5 * s, QUIET_INK, opacity=1, halo_w=0.3)
        else:
            S.block("countrynames", pt.x, pt.y, [nm], "Liberation Sans", 20 * s, "", 1.1 * s, QUIET_INK, opacity=1, halo_w=0.3)


def places(S, world, zf):
    """a dot for every populated place above a cut, sized by its population (area follows
    population, so the radius goes with its square root); names and populations for as many as fit.
    Populations are sanity-filtered (place_pop, implausible_places); names are on a plate over the dark density."""
    P, s, ppd = S.P, S.s, S.ppd
    dot_cut = 400_000 if world else 60_000 if ppd >= 50 else 100_000 if ppd >= 40 else 160_000 if ppd >= 30 else 250_000
    name_cut = 1_500_000 if world else 80_000 if ppd >= 50 else 150_000 if ppd >= 40 else 250_000 if ppd >= 30 else 400_000
    bad = implausible_places(S.cache)
    items = []
    for g, r in S.layer("ne_10m_populated_places"):
        lat, lon = r.get("LATITUDE"), r.get("LONGITUDE")
        pop = place_pop(r)
        cap = r.get("FEATURECLA") == "Admin-0 capital"
        if lat is None or not (pop >= dot_cut or (cap and world is False and pop >= name_cut / 2)) or r.get("NE_ID") in bad:
            continue
        x, y = float(P.x(P.lon(lon))), float(P.y(lat))
        if 0 <= x <= P.w and 0 <= y <= P.h:
            items.append((x, y, r, pop, cap))
    items.sort(key=lambda t: -t[3])
    dots, labelled = [], 0
    def radius(pop):
        return min(9.0, 0.9 + 0.95 * math.sqrt(pop / 1e6)) * s * zf
    for x, y, r, pop, cap in items:
        rad = radius(pop)
        ring = (f'<circle cx="{fmt(x)}" cy="{fmt(y)}" r="{fmt(rad + 2.2 * s * zf)}" fill="none" stroke="{DOT}" stroke-width="{fmt(0.8 * s * zf)}"/>') if cap and pop >= 1e6 else ""
        dots.append(f'<circle cx="{fmt(x)}" cy="{fmt(y)}" r="{fmt(rad)}" fill="{DOT}" fill-opacity="0.82" stroke="#ffffff" stroke-width="{fmt(0.5 * s * zf)}"/>{ring}')
        if pop < name_cut:
            S.L.take((x - rad, y - rad, x + rad, y + rad))
            continue
        nm = r.get("NAMEASCII") or r.get("NAME") or ""
        size = ((24 if pop >= 5e6 else 22 if pop >= 3e6 else 20) * s) if world else ((26 if pop >= 5e6 else 24 if pop >= 1.5e6 else 22 if pop >= 5e5 else 20) * s)
        txt = nm + (f" {population_label(pop)}" if pop >= (5e6 if world else 1e6) else "")
        fam = "Liberation Sans" if (cap or pop >= 3e6) else "Liberation Sans Narrow"
        if S.point_label("cities", x, y, txt, fam, size, "bold" if cap else "", INK, gap=rad / s + 1.5, plate=PLATE, halo_w=0.3):
            labelled += 1
        S.L.take((x - rad, y - rad, x + rad, y + rad))
    S.svg["cities"].extend(reversed(dots))                             # small dots over big ones
    return labelled


def transport(S, world, zf):
    """port anchors and airport planes, with airport codes on the zoom maps"""
    P, s, ppd = S.P, S.s, S.ppd
    k = (0.85 if world else 1.5) * s
    anchor = ('<g id="anchor" fill="none" stroke="#1d4e89" stroke-width="1.3" stroke-linecap="round"><circle cx="0" cy="-4.6" r="1.5"/>'
              '<path d="M0,-3.1 V5 M-2.4,-1 H2.4 M-4,1.6 Q-3.6,5.4 0,5.4 Q3.6,5.4 4,1.6"/></g>')
    plane = ('<path id="plane" fill="#17566f" stroke="#ffffff" stroke-width="0.7" stroke-linejoin="round" '
             'd="M0,-6.4 L1,-2.4 L6.4,1.2 L6.4,2.8 L1,1.2 L1,4.4 L2.6,5.4 L2.6,6.6 L0,5.8 L-2.6,6.6 L-2.6,5.4 L-1,4.4 L-1,1.2 L-6.4,2.8 L-6.4,1.2 L-1,-2.4 Z"/>')
    S.svg["ports"].append(f"<defs>{anchor}</defs>")
    S.svg["airports"].append(f"<defs>{plane}</defs>")
    port_cut = 3 if world else 4 if ppd < 40 else 6
    for g, r in sorted(S.view("ne_10m_ports", lambda r: rank(r, "scalerank", 9) <= port_cut), key=lambda t: rank(t[1], "scalerank", 9)):
        x, y = float(P.x(g.x)), float(P.y(g.y))
        S.svg["ports"].append(f'<use href="#anchor" transform="translate({fmt(x)},{fmt(y)}) scale({fmt(k)})"/>')
    want = ("major",) if world or ppd < 30 else ("major", "mid")
    ap = [(g, r) for g, r in S.view("ne_10m_airports") if any(w in (r.get("type") or "") for w in want) and "military" not in (r.get("type") or "").replace("and military", "")]
    for g, r in sorted(ap, key=lambda t: ("major" not in (t[1].get("type") or ""), rank(t[1], "scalerank", 9))):
        x, y = float(P.x(g.x)), float(P.y(g.y))
        S.svg["airports"].append(f'<use href="#plane" transform="translate({fmt(x)},{fmt(y)}) scale({fmt(k * 0.8)})"/>')
        code = (r.get("iata_code") or r.get("abbrev") or "").strip()
        if not world and code and "major" in (r.get("type") or "") and ppd >= 30:
            S.point_label("airports", x, y, code, "Liberation Sans Narrow", 20 * s, "", "#17566f", gap=7, plate=PLATE, halo_w=0.3)


def make_scene(cache, vp, K, world):
    S = C.Scene(cache, vp, K, [pid for pid, _, _ in SPEC], world=world, halo=HALO)
    land_px, land_mask = S.land()
    base = C.quiet_base(S, land_mask, LAND, SEA_SHALLOW, SEA_DEEP)
    if land_px is not None:
        draw(S, land_px, land_mask)
    return S, base


if __name__ == "__main__":
    C.main(make_scene, STYLE, SPEC)
