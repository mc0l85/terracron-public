"""Slow-changing reference maps drawn from public datasets: where people live, where ships sail, where
airlines fly. Each is downloaded once, kept in the cache and only looked at again after months.

population-density: NASA SEDAC Gridded Population of the World v4 (CC BY 4.0), 2020 estimate, read from
NASA GIBS (the colour-coded WMS rendering of the dataset) and turned back into numbers through the
colour table GIBS publishes for it, then re-coloured here in people per square mile.

shipping-lanes: IMF / World Bank "Global Shipping Traffic Density" (CC BY 4.0): hourly AIS position reports,
Jan 2015 - Feb 2021. Read from Esri's hosted copy (tile service, LERC encoded, 0.08 degree level) so the
535 MB GeoTIFF is never downloaded. The tile values at that level are samples, not counts per cell, so the
layer is drawn as a relative density (see SHIP_LOG_MAX).

airline-routes: OpenFlights route + airport tables (ODbL 1.0). Every airport pair with a scheduled
route is drawn as a great circle; where routes pile up the line is brighter. The tables were last
updated in 2014 (OpenFlights' own page: its route source stopped updating in June 2014; the files were
last re-exported in 2017), so this is the shape of the network, not a count of today's flights (the live
aircraft layers show those).

Static data has no "newer upstream" moment, so `data_time` is when the cached copy was last confirmed
(the same convention as the CQ / ITU zones), and each layer's `cadence` is the age at which the copy is
looked at again: a copy kept on schedule therefore never reads late. The age the legend shows is the
dataset's own vintage (`vintage` in the manifest entry, from Update.extra). A copy whose refresh keeps
failing is served until just before it would read late, then the layer raises, so a dead upstream shows up
as an error.
"""
import io
import math
import re
import time
import concurrent.futures as cf

import numpy as np
from PIL import Image

from .. import colormap, net, proj
from ..layer import Layer, Unchanged, Update, attempted_recently, cache_dir, load_cached, note_failed_attempt, write_atomic

SQMI_PER_SQKM = 0.386102          # 1 km2 = 0.386102 mi2
R_EARTH = 6378137.0


GIVE_UP_MARGIN = 3 * 86400          # an error is raised this long before the layer would read late (2 x cadence)


def give_up_age(max_age):
    """Age of a cached copy beyond which a failing refresh is an error instead of 'keep what we have'."""
    return 2 * max_age - GIVE_UP_MARGIN


def _age(path):
    return time.time() - path.stat().st_mtime


def _store(path, data):
    write_atomic(path, data)


_verified = set()                       # cached paths whose copy passed load_cached / check in this process


def _verify(data, check):
    """check(data) for a cached copy. A check only parses bytes already in memory, so whatever it raises says the
    content is not what we asked for (RuntimeError from the parse_* tables, LERC magic, a newer release asking more of
    an old copy): raised as ValueError so load_cached drops the copy and it is fetched again. MemoryError and OSError
    pass through as they are: load_cached keeps the copy for those that are the system's (an errno, out of memory)."""
    if check is None:
        return
    try:
        check(data)
    except (MemoryError, OSError):
        raise
    except Exception as ex:
        raise ValueError(f"fails its check ({type(ex).__name__}: {ex})") from ex


def _download(path, url, max_age, check=None, timeout=180):
    """Bytes of the cached download, refreshed when older than max_age. `check(bytes)` must raise on a body
    that is not what we asked for (it is then not cached). A failed refresh keeps the copy we have (and is not
    tried again for FAIL_RETRY_S) until the copy is older than give_up_age(max_age): then it raises, so the
    layer shows an error before it would read late."""
    have = path.exists()
    if have and path not in _verified:   # once per process: a zero-length / damaged copy is dropped, not served
        load_cached(path, lambda p: _verify(p.read_bytes(), check))     # deletes a copy that fails its check
        have = path.exists()
        if have:
            _verified.add(path)
    if have and _age(path) < max_age:
        return path.read_bytes()
    giving_up = have and _age(path) >= give_up_age(max_age)
    if have and not giving_up and attempted_recently(path):
        return path.read_bytes()
    if giving_up and attempted_recently(path):
        raise RuntimeError(f"upstream unreachable: the cached copy is {int(_age(path) // 86400)} days old and could not be refreshed")
    try:
        data = net.get(url, timeout=timeout)
        if check:
            check(data)
    except Exception as ex:
        if have and not giving_up:
            note_failed_attempt(path)
            return path.read_bytes()
        if have:
            note_failed_attempt(path)
            raise RuntimeError(f"upstream unreachable: the cached copy is {int(_age(path) // 86400)} days old and could not be refreshed ({ex})") from ex
        raise
    _store(path, data)
    return data


# =============================================================================================
# population-density
# =============================================================================================
GPW_LAYER = "GPW_Population_Density_2020"
GIBS = "https://gibs.earthdata.nasa.gov"
GPW_COLORMAP = f"{GIBS}/colormaps/v1.3/{GPW_LAYER}.xml"
GPW_SS = 2                                    # fetch at 2x the map grid and average 2 x 2 blocks
POP_MAX_AGE = 90 * 86400
GPW_YEAR = 2020
# The source is a colour-classed picture, not a grid of numbers: its classes stop at "1,000 people per km2 and
# more" (= 2,590 per square mile), so no cell can ever be drawn denser than that. The legend ends there too.
POP_TOP_KM2 = 1000.0
POP_TOP = round(POP_TOP_KM2 / SQMI_PER_SQKM)  # 2590 people per square mile
# people per square mile -> colour: bare land (< 10 / mi2) stays clear, towns go from yellow to orange to magenta
POP_STOPS = [(0, "#ffd36600"), (10, "#ffd36630"), (50, "#ffc24f90"), (250, "#ff8a2ac8"), (1000, "#f0401ee0"),
             (POP_TOP, "#b0147af0")]
POP_TICKS = [10, 50, 250, 1000, POP_TOP]
POP_LABELS = {"10": "10", "50": "50", "250": "250", "1000": "1,000", str(POP_TOP): f"{POP_TOP:,}+"}


def gpw_url(width, height):
    top, bottom = proj.LAT_TOP, proj.LAT_BOTTOM
    my = lambda lat: R_EARTH * math.log(math.tan(math.pi / 4 + math.radians(lat) / 2))
    bbox = f"{-math.pi * R_EARTH:.4f},{my(bottom):.4f},{math.pi * R_EARTH:.4f},{my(top):.4f}"
    return (f"{GIBS}/wms/epsg3857/best/wms.cgi?SERVICE=WMS&REQUEST=GetMap&VERSION=1.3.0&LAYERS={GPW_LAYER}"
            f"&STYLES=&CRS=EPSG:3857&BBOX={bbox}&WIDTH={width}&HEIGHT={height}&FORMAT=image/png&TRANSPARENT=true")


def parse_gpw_colormap(xml_text):
    """{(r, g, b): people per km2 at the middle of the class} from the GIBS colour table of the layer.
    The top class is open ended ([1000, 1000000)): it is taken as 1000."""
    if isinstance(xml_text, bytes):
        xml_text = xml_text.decode("utf-8", "replace")
    out = {}
    for m in re.finditer(r'<ColorMapEntry rgb="(\d+),(\d+),(\d+)" transparent="false"[^>]*?'
                         r'sourceValue="\[([-\d.eE+]+),([-\d.eE+]+)\)"', xml_text):
        r, g, b, lo, hi = int(m[1]), int(m[2]), int(m[3]), float(m[4]), float(m[5])
        out[(r, g, b)] = POP_TOP_KM2 if hi >= 1e5 else (lo + hi) / 2 if lo > 0 else 0.5
    if len(out) < 20:
        raise RuntimeError(f"GIBS colour table for {GPW_LAYER} not understood ({len(out)} classes)")
    return out


def density_from_png(png, table, ss=GPW_SS):
    """GIBS PNG (RGBA, ss x the map grid) -> float32 [H, W] people per km2, NaN where there is no data.
    Each ss x ss block is averaged (no-data counts as empty when part of a block is land)."""
    im = Image.open(io.BytesIO(png)).convert("RGBA")
    if im.size != (proj.W * ss, proj.H * ss):
        raise RuntimeError(f"GIBS returned a {im.size} image, wanted {(proj.W * ss, proj.H * ss)}")
    a = np.asarray(im)
    del im
    key = (a[..., 0].astype(np.uint32) << 16) | (a[..., 1].astype(np.uint32) << 8) | a[..., 2].astype(np.uint32)
    opaque = a[..., 3] > 0
    del a
    lut_keys = np.array([(r << 16) | (g << 8) | b for r, g, b in table], dtype=np.uint32)
    lut_vals = np.array(list(table.values()), dtype=np.float32)
    order = np.argsort(lut_keys)
    lut_keys, lut_vals = lut_keys[order], lut_vals[order]
    pos = np.clip(np.searchsorted(lut_keys, key), 0, len(lut_keys) - 1)
    known = lut_keys[pos] == key
    unknown = opaque & ~known
    if unknown.sum() > 0.01 * max(1, opaque.sum()):
        raise RuntimeError(f"{int(unknown.sum())} of {int(opaque.sum())} land pixels have a colour that is not in the "
                           "GIBS table: the layer's palette changed")
    vals = np.where(opaque & known, lut_vals[pos], 0.0).astype(np.float32)
    land = (opaque & known).astype(np.float32)
    del key, pos, known, unknown, opaque
    h, w = proj.H, proj.W
    mean = vals.reshape(h, ss, w, ss).sum(axis=(1, 3)) / (ss * ss)
    cover = land.reshape(h, ss, w, ss).sum(axis=(1, 3))
    mean[cover == 0] = np.nan
    return mean


def population_image(density_km2):
    per_sqmi = density_km2 * np.float32(1.0 / SQMI_PER_SQKM)
    return Image.fromarray(colormap.apply(per_sqmi, POP_STOPS), "RGBA")


def population_legend():
    lg = colormap.legend("People per square mile", "people per mi²", POP_STOPS, ticks=POP_TICKS, position="left",
                         note=f"GPW v4, {GPW_YEAR}; the source's top class is {POP_TOP:,}+")
    lg["even"] = True
    lg["labels"] = dict(POP_LABELS)
    return lg


def population(state):
    d = cache_dir("static_maps")
    path = d / f"gpw{GPW_YEAR}_{GPW_SS}x.png"
    cm_path = d / f"gpw{GPW_YEAR}_colormap.xml"
    png = _download(path, gpw_url(proj.W * GPW_SS, proj.H * GPW_SS), POP_MAX_AGE, check=lambda b: Image.open(io.BytesIO(b)).load(), timeout=240)
    table = parse_gpw_colormap(_download(cm_path, GPW_COLORMAP, POP_MAX_AGE, check=parse_gpw_colormap, timeout=60))
    stamp = path.stat().st_mtime
    if state.get("stamp") == stamp:
        raise Unchanged(stamp)
    dens = density_from_png(png, table)
    del png
    img = population_image(dens)
    land = int((~np.isnan(dens)).sum())
    del dens
    state["stamp"] = stamp
    return Update(stamp, image=img, legend=population_legend(), note=f"{GPW_YEAR} estimate, {land:,} land pixels",
                  extra={"vintage": f"{GPW_YEAR} estimate"})


# =============================================================================================
# shipping-lanes
# =============================================================================================
SHIP_SERVICE = "https://tiledimageservices.arcgis.com/P3ePLMYs2RVChkJx/arcgis/rest/services/Global_Ship_Density_Global/ImageServer"
SHIP_LEVEL = 4                                # 0.08 degree per pixel, 256 px tiles
SHIP_RES = 1.28 / 2 ** SHIP_LEVEL
SHIP_ORIGIN = (-180.015311275, 85.0026479370001)      # top-left corner of tile (0, 0): the service's tileInfo
SHIP_MAX_AGE = 180 * 86400
# What a tile value is: the service's pyramid levels are sampled, not summed. A level-4 pixel (0.08 degree, about
# 5.5 mi) holds one value taken from the 0.005 degree AIS-position count beneath it (it equals no sum, mean or
# maximum of those cells), so it is either a small count (an off-lane sample, 1 to about 30) or a lane's count
# (up to tens of millions). Individual values are therefore not "reports per cell". What is reliable is where
# the lanes run and which are busier, so the layer draws a RELATIVE density: log10 of the value on a 0..1 scale,
# averaged over 3 x 3 cells (about 17 mi) so the sampling speckle becomes lane strength.
SHIP_LOG_MAX = 7.5                            # log10 of the busiest cells (65 million is 7.8): index 1.0
SHIP_STOPS = [(0.0, "#2ec4ff00"), (0.02, "#2ec4ff10"), (0.08, "#2ec4ff78"), (0.3, "#3fb7ffb8"), (0.6, "#7be0d8e8"),
              (0.9, "#ffe066ff")]
SHIP_TICKS = [0.1, 0.3, 0.6, 0.9]
SHIP_LABELS = {"0.1": "light", "0.3": "moderate", "0.6": "heavy", "0.9": "busiest"}


def ship_tile_range():
    """(first row, last row, first col, last col) of the tiles that cover the map grid at SHIP_LEVEL."""
    span = 256 * SHIP_RES
    x0, y0 = SHIP_ORIGIN
    col_hi = int((180.0 - x0) // span)
    row_lo = int((y0 - proj.LAT_TOP) // span)
    row_hi = int((y0 - proj.LAT_BOTTOM) // span)
    return row_lo, row_hi, 0, col_hi


def _lerc_decode(data):
    """int array [256, 256] (0 where the tile has no value) from one LERC2D tile."""
    import lerc
    res = lerc.decode(data)
    if res[0] != 0:
        raise RuntimeError(f"LERC decode failed ({res[0]})")
    arr, mask = res[1].astype(np.float32), res[2]
    if mask is not None and mask.shape == arr.shape:
        arr = np.where(mask > 0, arr, 0)
    return arr


def mosaic_ship_tiles(fetch_tile, decode=_lerc_decode):
    """Geographic mosaic [rows x cols] float32 of the tiles that cover the map; fetch_tile(level, row, col) -> bytes.
    Returns (array, row_lo, first-row latitude, first-column longitude)."""
    row_lo, row_hi, col_lo, col_hi = ship_tile_range()
    jobs = [(r, c) for r in range(row_lo, row_hi + 1) for c in range(col_lo, col_hi + 1)]
    mos = np.zeros(((row_hi - row_lo + 1) * 256, (col_hi - col_lo + 1) * 256), dtype=np.float32)
    with cf.ThreadPoolExecutor(4) as ex:
        tiles = list(ex.map(lambda rc: (rc, fetch_tile(SHIP_LEVEL, *rc)), jobs))
    for (r, c), data in tiles:
        if data[:4] != b"Lerc":
            raise RuntimeError(f"ship-density tile {SHIP_LEVEL}/{r}/{c} is not a LERC tile")
        mos[(r - row_lo) * 256:(r - row_lo + 1) * 256, (c - col_lo) * 256:(c - col_lo + 1) * 256] = decode(data)
    top_lat = SHIP_ORIGIN[1] - row_lo * 256 * SHIP_RES
    return mos, top_lat, SHIP_ORIGIN[0] + col_lo * 256 * SHIP_RES


def ship_index(mos):
    """Relative traffic index 0..1 from the mosaic: log10 of each value over SHIP_LOG_MAX, 3 x 3 mean."""
    lv = np.minimum(np.log10(1.0 + mos) / SHIP_LOG_MAX, 1.0).astype(np.float32)
    pad = np.pad(lv, 1)
    h, w = lv.shape
    out = np.zeros_like(lv)
    for dy in range(3):
        for dx in range(3):
            out += pad[dy:dy + h, dx:dx + w]
    return out / 9.0


def ship_image(mos, top_lat, left_lon):
    """Map-grid RGBA from the geographic mosaic (relative traffic index through SHIP_STOPS)."""
    idx = ship_index(mos)
    # pixel centres: row i is at top_lat - (i + .5) * res; from_latlon_grid wants the cell-centre latitude of row 0
    on_map = proj.from_latlon_grid(idx, left_lon + SHIP_RES / 2, SHIP_RES, lat0=top_lat - SHIP_RES / 2, dlat=-SHIP_RES,
                                   fill=0.0)
    del idx
    return Image.fromarray(colormap.apply(on_map, SHIP_STOPS), "RGBA")


def ship_legend():
    lg = colormap.legend("Ship traffic (relative)", "relative density, not a ship count", SHIP_STOPS, ticks=SHIP_TICKS,
                         position="left", note="AIS reports 2015-2021, smoothed to about 17 mi")
    lg["labels"] = dict(SHIP_LABELS)
    return lg


def _need_lerc(data):
    if data[:4] != b"Lerc":
        raise RuntimeError("not a LERC tile")


def _ship_tile(level, row, col):
    d = cache_dir("static_maps") / "ship_tiles"
    d.mkdir(exist_ok=True)
    path = d / f"{level}_{row}_{col}.lerc"
    return _download(path, f"{SHIP_SERVICE}/tile/{level}/{row}/{col}", SHIP_MAX_AGE,
                     check=_need_lerc, timeout=60)


def shipping(state):
    row_lo, row_hi, col_lo, col_hi = ship_tile_range()
    mos, top_lat, left_lon = mosaic_ship_tiles(_ship_tile)
    stamp = min(p.stat().st_mtime for p in (cache_dir("static_maps") / "ship_tiles").glob("*.lerc"))
    if state.get("stamp") == stamp:
        raise Unchanged(stamp)
    img = ship_image(mos, top_lat, left_lon)
    busy = int((mos >= 10 ** 4).sum())
    del mos
    state["stamp"] = stamp
    return Update(stamp, image=img, legend=ship_legend(), note=f"{busy:,} lane cells ({(col_hi - col_lo + 1) * (row_hi - row_lo + 1)} tiles)",
                  extra={"vintage": "2015-2021 data"})


# =============================================================================================
# airline-routes
# =============================================================================================
OF_BASE = "https://raw.githubusercontent.com/jpatokal/openflights/master/data"
OF_MAX_AGE = 90 * 86400
# Airport pairs through a pixel: 1 to about 270 on the real tables, the corridors of western Europe, eastern China
# and the eastern US being under 4 or more routes everywhere. A single route is a faint hint, a corridor builds
# up gently, only the busiest are bright, so the base map and its names stay readable underneath.
ROUTE_STOPS = [(0, "#ffb34700"), (1, "#ffb34738"), (4, "#ffc85a4c"), (16, "#ffe08a8c"), (64, "#fff2b8cc"),
               (250, "#ffffffff")]
ROUTE_TICKS = [1, 4, 16, 64, 250]
ROUTE_LABELS = {"1": "1", "4": "4", "16": "16", "64": "64", "250": "250+"}


def parse_airports(text):
    """{IATA code: (lat, lon)} from OpenFlights airports.dat (CSV; '\\N' = unknown)."""
    import csv
    out = {}
    for row in csv.reader(io.StringIO(text)):
        if len(row) < 8 or not re.fullmatch(r"[A-Z0-9]{3}", row[4]):
            continue
        try:
            out[row[4]] = (float(row[6]), float(row[7]))
        except ValueError:
            continue
    if len(out) < 1000:
        raise RuntimeError(f"airports table has only {len(out)} airports with an IATA code")
    return out


def parse_routes(text, airports):
    """{(a, b): number of airline route records} for airport pairs we can place; a < b (direction ignored)."""
    pairs = {}
    for line in text.splitlines():
        f = line.split(",")
        if len(f) < 6:
            continue
        a, b = f[2], f[4]
        if a == b or a not in airports or b not in airports:
            continue
        k = (a, b) if a < b else (b, a)
        pairs[k] = pairs.get(k, 0) + 1
    if len(pairs) < 1000:
        raise RuntimeError(f"only {len(pairs)} usable routes")
    return pairs


def great_circle(lat1, lon1, lat2, lon2, step_deg):
    """Points (lat, lon arrays) along the great circle, about step_deg apart (both ends included)."""
    p1, l1, p2, l2 = map(math.radians, (lat1, lon1, lat2, lon2))
    v1 = np.array([math.cos(p1) * math.cos(l1), math.cos(p1) * math.sin(l1), math.sin(p1)])
    v2 = np.array([math.cos(p2) * math.cos(l2), math.cos(p2) * math.sin(l2), math.sin(p2)])
    ang = math.acos(min(1.0, max(-1.0, float(v1 @ v2))))
    n = max(2, int(math.ceil(math.degrees(ang) / step_deg)) + 1)
    if ang < 1e-9:
        return np.array([lat1]), np.array([lon1])
    t = np.linspace(0.0, 1.0, n)
    pts = (np.sin((1 - t) * ang)[:, None] * v1 + np.sin(t * ang)[:, None] * v2) / math.sin(ang)
    return np.degrees(np.arcsin(np.clip(pts[:, 2], -1, 1))), np.degrees(np.arctan2(pts[:, 1], pts[:, 0]))


def route_counts(pairs, airports):
    """float32 [H, W]: how many routes cross each map pixel (routes drawn 2 px wide: each sample is a 2 x 2 dot)."""
    counts = np.zeros((proj.H, proj.W), dtype=np.float32)
    step = 0.05                                            # degrees; 0.1 deg = 1 px at the equator
    for a, b in pairs:
        lat, lon = great_circle(*airports[a], *airports[b], step)
        x, y = proj.lonlat_to_xy(lon, lat)
        xi, yi = np.floor(x).astype(int) % proj.W, np.floor(y).astype(int)
        ok = (yi >= 0) & (yi < proj.H)
        cell = np.unique(yi[ok] * proj.W + xi[ok])         # one count per route per pixel, however many samples fall in it
        counts.reshape(-1)[cell] += 1.0
    return counts


def route_image(counts):
    # widen to 2 px so a single route still reads at 1080p: the brightest neighbour wins
    wide = np.maximum(counts, np.roll(counts, 1, axis=1))
    wide = np.maximum(wide, np.roll(counts, 1, axis=0))
    wide = np.where(wide > 0, wide, np.nan)
    return Image.fromarray(colormap.apply(wide, ROUTE_STOPS), "RGBA")


def airline_routes(state):
    d = cache_dir("static_maps")
    ap = d / "openflights_airports.dat"
    rt = d / "openflights_routes.dat"
    airports = parse_airports(_download(ap, f"{OF_BASE}/airports.dat", OF_MAX_AGE, check=lambda b: parse_airports(b.decode("utf-8", "replace")), timeout=120).decode("utf-8", "replace"))
    pairs = parse_routes(_download(rt, f"{OF_BASE}/routes.dat", OF_MAX_AGE, check=lambda b: parse_routes(b.decode("utf-8", "replace"), airports), timeout=120).decode("utf-8", "replace"), airports)
    stamp = max(ap.stat().st_mtime, rt.stat().st_mtime)
    if state.get("stamp") == stamp:
        raise Unchanged(stamp)
    counts = route_counts(pairs, airports)
    img = route_image(counts)
    del counts
    lg = colormap.legend("Airline routes", "airport pairs through a pixel", ROUTE_STOPS, ticks=ROUTE_TICKS, position="left",
                         note="route data ends 2014; not live flights")
    lg["even"] = True
    lg["labels"] = dict(ROUTE_LABELS)
    state["stamp"] = stamp
    return Update(stamp, image=img, legend=lg, note=f"{len(pairs):,} airport pairs, {len(airports):,} airports",
                  extra={"vintage": "2014 route data"})


# latency = the refresh age: a cached copy is renewed once per interval, so on a healthy day it is
# anything up to one interval old, and the give-up error (2 x age - 3 d) still comes before overdue
LAYERS = [
    Layer("population-density", "People per square mile", "Map", POP_MAX_AGE,
          "NASA SEDAC GPW v4 (CC BY 4.0) via NASA GIBS", order=12, z="under", opacity=0.7, run=population,
          latency=POP_MAX_AGE, check=86400, retry=3600, heavy=True),
    Layer("shipping-lanes", "Ship traffic density (AIS)", "Oceans", SHIP_MAX_AGE,
          "IMF / World Bank AIS ship density (CC BY 4.0), Esri-hosted copy", order=13, z="under", opacity=0.85,
          run=shipping, latency=SHIP_MAX_AGE, check=86400, retry=3600, heavy=True),
    Layer("airline-routes", "Airline route network", "Infrastructure", OF_MAX_AGE,
          "OpenFlights routes (ODbL 1.0)", order=14, z="over", opacity=0.8, run=airline_routes,
          latency=OF_MAX_AGE, check=86400, retry=3600, heavy=True),
]
