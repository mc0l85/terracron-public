#!/usr/bin/env python3
"""Derive the 13 regional zoom viewports (ZOOM_REGIONS in tools/build_assets.py) from Natural Earth.

MEMBERS says which pieces make up each region: whole countries ("countries", ADM0_A3 codes) and
admin-1 states or provinces ("states", [ADM0_A3, admin-1 name]). A country whose polygon also
carries far-off pieces (France's overseas departments, Norway's Svalbard) is listed by its
admin-1 pieces instead, so those pieces never reach the box.

derive(cache) takes each member's polygons that are at least KEEP of that member's largest polygon
(this drops remote islands), takes the union bounds, pads each side by PAD of the span, widens the
short axis to the canvas aspect (build_assets W/H in Web Mercator), rounds outward to whole degrees,
and nudges outward by whole degrees (one edge where that is enough) until the aspect is within 2%.

Run:    <mapenv python> tools/derive_zoom_regions.py [cache-dir]      prints the table
        <mapenv python> tools/derive_zoom_regions.py [cache-dir] --write   rewrites ZOOM_REGIONS
        in tools/build_assets.py. The cache dir holds ne/ne_10m_admin_0_countries.shp etc.
"""
import functools
import itertools
import math
import os
import sys
from pathlib import Path

import shapefile
import shapely
from shapely.geometry import shape
from shapely.ops import unary_union

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_assets as ba  # noqa: E402  (canvas W, H, R and merc_y: the one projection)

DEFAULT_CACHE = Path(os.environ.get(
    "TC_CACHE", Path(__file__).resolve().parent.parent / "build" / "cache" / "open"))
COUNTRIES = "ne_10m_admin_0_countries"
STATES = "ne_10m_admin_1_states_provinces"

KEEP = 0.05      # a member keeps each polygon at least this share of its own largest polygon
PAD = 0.08       # margin on each side, as a share of the span
TARGET = ba.W / ba.H
ASPECT_TOL = 0.015

REGIONS = {      # zoom id -> label (the label sets the output order, A to Z)
    "NA": "North America", "EU": "Europe", "WUS": "Western US", "EUS": "Eastern US",
    "CAR": "Caribbean", "ECA": "Eastern Canada", "WCA": "Western Canada", "ALSK": "Alaska",
    "SAM": "South America", "ME": "Middle East", "SEA": "Southeast Asia", "JP": "Japan",
    "AUS": "Australia",
}

# Admin-1 names, exactly as Natural Earth spells them.
_US_WEST = ["Washington", "Oregon", "California", "Nevada", "Idaho", "Montana", "Wyoming",
            "Utah", "Colorado", "Arizona", "New Mexico"]          # west of the Rockies' east edge
# Everything else in the contiguous 48 (and DC) is east: Natural Earth's US admin-1 list minus
# the western states and the two that are not contiguous.
_US_NOT_EAST = _US_WEST + ["Alaska", "Hawaii"]
_CAN_WEST = ["British Columbia", "Alberta", "Saskatchewan", "Manitoba", "Yukon"]
_CAN_EAST = ["Ontario", "Québec", "New Brunswick", "Nova Scotia", "Prince Edward Island",
             "Newfoundland and Labrador"]
_AUS = ["Western Australia", "Northern Territory", "South Australia", "Queensland",
        "New South Wales", "Victoria", "Tasmania"]
# France's metropolitan departments (all 96). The France polygon also carries French Guiana,
# Martinique, Guadeloupe, Reunion and Mayotte, which would stretch Europe to South America.
_FRA_METRO = [
    "Nord", "Ardennes", "Aisne", "Meuse", "Meurthe-et-Moselle", "Moselle", "Alpes-Maritimes",
    "Alpes-de-Haute-Provence", "Hautes-Alpes", "Savoie", "Haute-Savoie", "Pyrénées-Atlantiques",
    "Haute-Garonne", "Hautes-Pyrénées", "Ariège", "Pyrénées-Orientales", "Bas-Rhin", "Haute-Rhin",
    "Territoire de Belfort", "Doubs", "Ain", "Jura", "Var", "Bouches-du-Rhône", "Gard", "Hérault",
    "Aude", "Landes", "Gironde", "Charente-Maritime", "Vendée", "Loire-Atlantique", "Morbihan",
    "Finistère", "Côtes-d'Armor", "Ille-et-Vilaine", "Manche", "Calvados", "Eure", "Seine-Maritime",
    "Somme", "Pas-de-Calais", "Haute-Corse", "Corse-du-Sud", "Gers", "Haute-Vienne", "Corrèze",
    "Tarn-et-Garonne", "Tarn", "Isère", "Drôme", "Aveyron", "Lot", "Indre-et-Loire", "Indre",
    "Loir-et-Cher", "Creuse", "Mayenne", "Sarthe", "Vaucluse", "Haute-Marne", "Marne", "Dordogne",
    "Rhône", "Vosges", "Ardèche", "Loire", "Puy-de-Dôme", "Allier", "Loiret", "Maine-et-Loire",
    "Aube", "Paris", "Hauts-de-Seine", "Seine-Saint-Denis", "Val-d'Oise", "Yvelines", "Charente",
    "Cher", "Eure-et-Loir", "Haute-Loire", "Cantal", "Lot-et-Garonne", "Lozère", "Nièvre",
    "Côte-d'Or", "Oise", "Orne", "Haute-Saône", "Saône-et-Loire", "Deux-Sèvres", "Vienne", "Yonne",
    "Essonne", "Seien-et-Marne", "Val-de-Marne",
]
# Norway's 19 mainland counties (Svalbard, at 78N, is left out).
_NOR = [
    "Troms", "Nordland", "Nord-Trøndelag", "Sør-Trøndelag", "Hedmark", "Akershus", "Østfold",
    "Finnmark", "Oslo", "Buskerud", "Vestfold", "Telemark", "Aust-Agder", "Vest-Agder",
    "Rogaland", "Hordaland", "Sogn og Fjordane", "Møre og Romsdal", "Oppland",
]

MEMBERS = {
    # Lower 48 and northern Mexico. Canada's provinces sit in ECA and WCA: adding them would
    # stretch this box north to the Arctic at the canvas aspect.
    "NA": {"countries": ["MEX"], "states": [["USA", "*"]], "except": ["Alaska", "Hawaii"]},
    # Europe west of Russia. Iceland is kept; Svalbard, overseas France and the Caribbean
    # are not (see the notes above).
    "EU": {
        "countries": [
            "ALB", "AND", "AUT", "BEL", "BGR", "BIH", "BLR", "CHE", "CZE", "DEU", "DNK", "ESP",
            "EST", "FIN", "GBR", "GRC", "HRV", "HUN", "IRL", "ISL", "ITA", "LIE", "LTU", "LUX",
            "LVA", "MCO", "MDA", "MKD", "MLT", "MNE", "NLD", "POL", "PRT", "ROU", "SMR", "SRB",
            "SVK", "SVN", "SWE", "UKR", "VAT", "KOS", "ALD", "GIB", "GGY", "JEY", "IMN", "FRO",
        ],
        "states": [["FRA", n] for n in _FRA_METRO] + [["NOR", n] for n in _NOR],
    },
    "WUS": {"states": [["USA", n] for n in _US_WEST]},
    "EUS": {"states": [["USA", "*"]], "except": _US_NOT_EAST},
    "CAR": {"countries": [
        "CUB", "JAM", "HTI", "DOM", "PRI", "BHS", "TTO", "CYM", "TCA", "ATG", "DMA", "GRD",
        "KNA", "LCA", "VCT", "BRB", "ABW", "CUW", "VGB", "VIR", "AIA", "MSR", "BLM", "MAF",
        "SXM", "BLZ", "GTM", "HND", "SLV", "NIC", "CRI", "PAN",
    ]},
    # The Maritimes, Newfoundland and Labrador, Ontario and Quebec. Nunavut is left out.
    "ECA": {"states": [["CAN", n] for n in _CAN_EAST]},
    # The Canadian west. The Northwest Territories are left out: their Arctic islands (Banks,
    # Melville) reach about 75N, which at the canvas aspect stretches the box to about 125
    # degrees wide, from the Pacific across Hudson Bay. Nunavut is left out for the same reason.
    "WCA": {"states": [["CAN", n] for n in _CAN_WEST]},
    "ALSK": {"states": [["USA", "Alaska"]]},
    "SAM": {"countries": [
        "ARG", "BOL", "BRA", "CHL", "COL", "ECU", "GUY", "PER", "PRY", "SUR", "URY", "VEN",
    ]},
    # Turkey to Egypt and the Gulf, with the Caucasus.
    "ME": {"countries": [
        "TUR", "CYP", "CYN", "SYR", "LBN", "ISR", "PSX", "JOR", "IRQ", "IRN", "SAU", "YEM",
        "OMN", "ARE", "QAT", "BHR", "KWT", "EGY", "GEO", "ARM", "AZE",
    ]},
    # South Asia and mainland Southeast Asia, the Malay archipelago and the Philippines. China
    # and Pakistan are left out.
    "SEA": {"countries": [
        "IND", "BGD", "NPL", "BTN", "LKA", "MMR", "THA", "LAO", "KHM", "VNM", "MYS", "SGP",
        "BRN", "IDN", "PHL", "TLS",
    ]},
    # Japan with the two Koreas.
    "JP": {"countries": ["JPN", "KOR", "PRK"]},
    # Australia by state: Tasmania is about 1% of the mainland's area, so as part of the
    # AUS country it would fall under KEEP.
    "AUS": {"states": [["AUS", n] for n in _AUS]},
}


def _layer(cache, name, key_of):
    r = shapefile.Reader(str(Path(cache) / "ne" / f"{name}.shp"), encoding="utf-8",
                         encodingErrors="replace")
    idx = {}
    for sr in r.iterShapeRecords():
        if sr.shape.shapeType == 0:
            continue
        idx.setdefault(key_of(sr.record.as_dict()), []).append(shape(sr.shape.__geo_interface__))
    return idx


@functools.lru_cache(maxsize=None)
def _country_index(cache):
    return _layer(cache, COUNTRIES, lambda r: r["ADM0_A3"])


@functools.lru_cache(maxsize=None)
def _state_index(cache):
    return _layer(cache, STATES, lambda r: (r["adm0_a3"], r["name"]))


def member_shapes(cache, zid):
    """Shapely geometries (degrees), one per member of region zid: a whole country, or one state."""
    m = MEMBERS[zid]
    out = []
    for code in m.get("countries", []):
        geoms = _country_index(str(cache)).get(code)
        if not geoms:
            raise KeyError(f"{zid}: no country {code!r} in {COUNTRIES}")
        out.append(unary_union(geoms))
    idx = _state_index(str(cache))
    for code, name in m.get("states", []):
        if name == "*":                       # every admin-1 of that country but the exceptions
            names = sorted(n for c, n in idx if c == code and n not in m.get("except", []))
            out.extend(unary_union(idx[(code, n)]) for n in names)
            continue
        geoms = idx.get((code, name))
        if not geoms:
            raise KeyError(f"{zid}: no admin-1 {(code, name)!r} in {STATES}")
        out.append(unary_union(geoms))
    return out


def _kept(geom):
    parts = sorted(getattr(geom, "geoms", [geom]), key=lambda p: -p.area)
    return [p for p in parts if p.area >= KEEP * parts[0].area]


def _bounds(parts):
    """(bottom, left, top, right) of the union. Longitudes are counted 0..360 when the union
    straddles the antimeridian, so the caller can wrap them."""
    u = unary_union(parts)
    minx, miny, maxx, maxy = u.bounds
    if maxx - minx > 180:
        xs = shapely.get_coordinates(u)[:, 0] % 360
        minx, maxx = float(xs.min()), float(xs.max())
    return miny, minx, maxy, maxx


def _merc_h(top, bottom):
    """Mercator height of a latitude band, in units of the sphere radius."""
    return (ba.merc_y(top) - ba.merc_y(bottom)) / ba.R


def _ratio(top, left, bottom, right):
    """Width over height in Web Mercator, divided by the canvas aspect (1.0 is a match)."""
    return math.radians(right - left) / _merc_h(top, bottom) / TARGET


def _inv_merc(y):
    return math.degrees(2 * math.atan(math.exp(y / ba.R)) - math.pi / 2)


def _fit(bottom, left, top, right):
    """Pad each side by PAD of the span, then widen the short axis to the canvas aspect."""
    lat_pad = PAD * (top - bottom)
    lon_pad = PAD * (right - left)
    top, bottom = top + lat_pad, bottom - lat_pad
    left, right = left - lon_pad, right + lon_pad
    w = math.radians(right - left)
    h = _merc_h(top, bottom)
    if w / h < TARGET:
        extra = (math.degrees(TARGET * h) - (right - left)) / 2
        left, right = left - extra, right + extra
    elif w / h > TARGET:
        y_mid = (ba.merc_y(top) + ba.merc_y(bottom)) / 2
        half = (w / TARGET) * ba.R / 2
        top, bottom = _inv_merc(y_mid + half), _inv_merc(y_mid - half)
    return top, left, bottom, right


def _snap(top, left, bottom, right):
    """Round outward to whole degrees, then nudge edges outward by whole degrees until the
    aspect is within ASPECT_TOL. Fewest edges moved first, then fewest degrees."""
    t, l, b, r = math.ceil(top), math.floor(left), math.floor(bottom), math.ceil(right)
    steps = sorted(itertools.product(range(7), repeat=4),
                   key=lambda c: (sum(1 for x in c if x), sum(c)))
    for dt, dl, db, dr in steps:
        cand = (t + dt, l - dl, b - db, r + dr)   # top, left, bottom, right
        if abs(_ratio(cand[0], cand[1], cand[2], cand[3]) - 1) < ASPECT_TOL:
            return cand
    raise ValueError(f"no whole-degree box within {ASPECT_TOL} of the canvas aspect near {t, l, b, r}")


def _wrap_lon(left, right):
    """Put left in -180..180; right follows, so right < left when the box wraps."""
    left_n = ((left + 180) % 360) - 180
    right_n = left_n + (right - left)
    if right_n > 180:
        right_n -= 360
    return float(left_n), float(right_n)


def region_box(cache, zid):
    parts = []
    for g in member_shapes(cache, zid):
        parts.extend(_kept(g))
    bottom, left, top, right = _bounds(parts)
    top, left, bottom, right = _fit(bottom, left, top, right)
    t, l, b, r = _snap(top, left, bottom, right)
    left_n, right_n = _wrap_lon(l, r)
    return [float(t), left_n, float(b), right_n]


def derive(cache):
    """[(zid, label, [lat_top, lon_left, lat_bottom, lon_right]), ...], sorted by label."""
    if set(MEMBERS) != set(REGIONS):
        raise ValueError("MEMBERS and REGIONS must name the same zoom ids")
    cache = Path(cache)
    rows = [(zid, REGIONS[zid], region_box(cache, zid)) for zid in REGIONS]
    return sorted(rows, key=lambda row: row[1])


def format_table(table):
    lines = ["ZOOM_REGIONS = ["]
    for zid, label, (t, l, b, r) in table:
        lines.append(f'    ("{zid}", "{label}", [{int(t)}, {int(l)}, {int(b)}, {int(r)}]),')
    lines.append("]")
    return "\n".join(lines) + "\n"


def write_table(table, path):
    path = Path(path)
    src = path.read_text(encoding="utf-8")
    start = src.index("ZOOM_REGIONS = [")
    end = src.index("\n]\n", start) + len("\n]\n")
    path.write_text(src[:start] + format_table(table) + src[end:], encoding="utf-8")


def main(argv):
    cache = next((Path(a) for a in argv if not a.startswith("--")), DEFAULT_CACHE)
    table = derive(cache)
    if "--write" in argv:
        write_table(table, Path(ba.__file__))
        print(f"wrote {len(table)} regions to {ba.__file__}")
    else:
        print(format_table(table), end="")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
