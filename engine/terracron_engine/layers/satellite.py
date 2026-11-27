"""Satellite layers from NOAA's Global Mosaic of Geostationary Satellite Imagery
(GMGSI): hourly global composites of GOES-East/West, Himawari and Meteosat,
public on AWS (noaa-gmgsi-pds). Grid: 4999 x 3000 Mercator, 72.7N..72.7S.

Values are 0..255 counts. For the IR and water-vapour channels higher = colder;
the counts follow T[K] = (660 - count) / 2 (fits clear tropical ocean ~298 K at
count 64 and deep convection ~205 K at count 250); count 255 is "no data".
"""
import threading
import time
from datetime import datetime, timedelta, timezone

import h5py
import numpy as np
from PIL import Image

from .. import colormap, net, proj, sun
from ..layer import Layer, Unchanged, Update, cache_dir, load_cached, write_atomic

BUCKET = "https://noaa-gmgsi-pds.s3.amazonaws.com"
CREDIT = "NOAA/NESDIS GMGSI (GOES, Himawari, Meteosat)"
_locks = {p: threading.Lock() for p in ("LW", "WV", "VIS")}


def _latest_key(product, now=None):
    now = now or datetime.now(timezone.utc)
    for back in range(0, 4):
        t = now - timedelta(hours=back)
        prefix = f"GMGSI_{product}/{t:%Y/%m/%d/%H}/"
        xml = net.get(f"{BUCKET}/?list-type=2&prefix={prefix}", timeout=30, max_bytes=net.SMALL).decode()
        keys = [k.split("</Key>")[0] for k in xml.split("<Key>")[1:]]
        if keys:
            return sorted(keys)[-1]
    raise RuntimeError(f"no GMGSI_{product} file in the last 4 hours")


def _read_nc(path):
    with h5py.File(path, "r") as f:
        return (f["data"][0].astype(np.float32), f["lat"][:, 0].astype(np.float64),
                f["lon"][0, :2].astype(np.float64), float(f["time"][0]))


def _load(product):
    """(counts float32 [3000x4999], lats [3000], lon0, dlon, start_time, key); cached per file."""
    with _locks[product]:
        key = _latest_key(product)
        d = cache_dir("gmgsi")
        path = d / f"{product}.nc"
        keyfile = d / f"{product}.key"
        got = None
        if path.exists() and keyfile.exists() and keyfile.read_text() == key:
            got = load_cached(path, _read_nc, keyfile)  # None for a zero-length / damaged copy (both dropped)
        if got is None:
            write_atomic(path, net.get(f"{BUCKET}/{key}", timeout=300, deadline=1800))
            write_atomic(keyfile, key)
            got = _read_nc(path)
        counts, lats, lon, t0 = got
        lon0 = lon[0] - 360.0 if lon[0] > lon[1] else lon[0]
        dlon = (lon[1] - lon0) % 360.0
    counts[gaps(counts)] = np.nan
    return counts, lats, lon0, dlon, t0, key


def _box(mask, shifts, grow, axes=(0, 1)):
    """Dilate (grow) or erode a mask along the given axes; each shift s widens or narrows it by s px each way."""
    for axis in axes:
        for s in shifts:
            a = mask.copy()
            fwd = (slice(s, None), slice(None)) if axis == 0 else (slice(None), slice(s, None))
            back = (slice(None, -s), slice(None)) if axis == 0 else (slice(None), slice(None, -s))
            if grow:
                a[fwd] |= mask[back]
                a[back] |= mask[fwd]
            else:
                a[fwd] &= mask[back]
                a[back] &= mask[fwd]
            mask = a
    return mask


def gaps(counts):
    """No-data mask. 255 marks a gap but is also a saturated pixel (a bright or very cold
    cloud top: the visible channel has hundreds in bright tropical cloud, in clusters up
    to 19 px across), so only runs of 31+ px of 255, across or down, count; a scattered
    pixel grown into a gap cut a ~4.5 degree square hole in the clouds. Gaps (missing
    sectors, strips along the polar edge) run hundreds of px. The band bordering a gap is
    blended toward 255 over ~2 degrees and reads as very cold cloud tops, so a gap is
    grown by 31 px (~2.2 degrees) each way."""
    raw = counts >= 255
    half = (1, 2, 4, 8)                                                   # 15 px each way
    gap = np.zeros_like(raw)
    for axis in (0, 1):
        run = _box(_box(raw, half, grow=False, axes=(axis,)), half, grow=True, axes=(axis,))
        gap |= run & raw
    return _box(gap, (1, 2, 4, 8, 16), grow=True)                         # 31 px each way


def _on_map(product):
    counts, lats, lon0, dlon, t0, key = _load(product)
    return proj.from_latlon_grid(counts, lon0, dlon, lats=lats), t0, key


def _skip_if_same(state, key):
    if state.get("key") == key:
        raise Unchanged(key)


def _done(state, key, update):
    """Record the file key only once the Update exists: a failed render must be
    retried, not reported as 'unchanged' for the rest of the hour."""
    state["key"] = key
    return update


def _smooth(x, a, b):
    t = np.clip((x - a) / (b - a), 0.0, 1.0)
    return t * t * (3 - 2 * t)


# The mosaic ends at 72.7N, the map at 75.0N. A straight fade there still reads as a line
# under the time band, so the clouds thin out over a ragged 2-7 degrees instead, shaped by
# fixed value noise (the same every hour; nothing is made up past the data). The south
# edge (72.7S) is below the map's bottom (66.6S), so it is never shown.
GRID_EDGE_LAT, FEATHER_RAGGED, FEATHER_RAMP = 72.7, 5.0, 2.0
_edge = None


def _value_noise(ys, xs, cell, rng):
    """Smooth value noise (0..1) on a square lattice of `cell` degrees, seamless across 180 in x."""
    nx = int(round(360 / cell))
    x, y = (xs + 180.0) / (360.0 / nx), (ys - ys.min()) / cell
    g = rng.random((int(y.max()) + 2, nx), dtype=np.float32)
    x0, y0 = np.floor(x).astype(int), np.floor(y).astype(int)
    fx, fy = x - x0, y - y0
    fx, fy = fx * fx * (3 - 2 * fx), fy * fy * (3 - 2 * fy)
    x0 %= nx
    x1 = (x0 + 1) % nx
    top = g[y0][:, x0] * (1 - fx) + g[y0][:, x1] * fx
    bot = g[y0 + 1][:, x0] * (1 - fx) + g[y0 + 1][:, x1] * fx
    return top * (1 - fy)[:, None] + bot * fy[:, None]


def feather_mask():
    """Per-pixel multiplier (map grid): 0 at the mosaic's north edge, 1 once 2-7 degrees below it."""
    global _edge
    if _edge is None:
        lats, lons = proj.row_lats(), proj.col_lons()
        near = lats > GRID_EDGE_LAT - FEATHER_RAGGED - FEATHER_RAMP - 0.5
        rng = np.random.default_rng(72)
        ys = np.degrees(np.arcsinh(np.tan(np.radians(lats[near]))))  # Mercator y, so the noise is round on screen
        n = sum(w * _value_noise(ys, lons, c, rng) for c, w in ((12, 0.4), (6, 0.3), (3, 0.2), (1.5, 0.1)))
        n = np.clip((n - 0.5) * 2.2 + 0.5, 0.0, 1.0)                # widen fbm's narrow spread
        edge = np.ones((len(lats), len(lons)), np.float32)
        edge[near] = _smooth((GRID_EDGE_LAT - lats[near])[:, None] - n * FEATHER_RAGGED, 0.0, FEATHER_RAMP)
        _edge = edge
    return _edge


def _feather(alpha):
    return alpha * feather_mask()


def _rgba(gray_or_rgb, alpha):
    a = np.clip(alpha * 255, 0, 255).astype(np.uint8)
    if gray_or_rgb.ndim == 2:
        g = np.clip(gray_or_rgb, 0, 255).astype(np.uint8)
        arr = np.dstack([g, g, g, a])
    else:
        arr = np.dstack([np.clip(gray_or_rgb, 0, 255).astype(np.uint8), a])
    return Image.fromarray(arr, "RGBA")


def _kelvin(c):
    return (660.0 - c) / 2.0


# ---- IR black & white -------------------------------------------------------
def ir_bw(state):
    c, t0, key = _on_map("LW")
    _skip_if_same(state, key)
    gray = 90 + (c - 60) * 1.05
    alpha = _smooth(c, 85, 175) * 0.92
    alpha[np.isnan(c)] = 0
    return _done(state, key, Update(t0, image=_rgba(np.nan_to_num(gray), _feather(alpha))))


# ---- IR colour-enhanced (cold cloud tops) -----------------------------------
IR_STOPS_K = [(185, "#ffffff"), (195, "#000000"), (203, "#7a0000"), (208, "#d40000"),
              (213, "#ff6a00"), (218, "#ffd000"), (223, "#c040ff"), (233, "#3c3cff"),
              (243, "#7aa0ff")]


def ir_color(state):
    c, t0, key = _on_map("LW")
    _skip_if_same(state, key)
    k = _kelvin(c)
    gray = np.nan_to_num(90 + (c - 60) * 1.05)
    base = np.dstack([gray, gray, gray])
    col = colormap.apply(np.where(k < 243, k, np.nan), IR_STOPS_K)[..., :3].astype(np.float32)
    w = _smooth(-k, -248, -238)[..., None]            # fade colour in below ~243 K
    w = np.nan_to_num(w)
    rgb = base * (1 - w) + col * w
    alpha = np.maximum(_smooth(c, 85, 175) * 0.92, w[..., 0])
    alpha[np.isnan(c)] = 0
    alpha = _feather(alpha)
    lg = colormap.legend("Cloud-top temp", "°F", [(round((k - 273.15) * 9 / 5 + 32), s) for k, s in IR_STOPS_K],
                         position="left")
    lg["even"] = True
    return _done(state, key, Update(t0, image=_rgba(rgb, alpha), legend=lg))


# ---- water vapour -----------------------------------------------------------
WV_STOPS = [(120, "#1a0d05"), (150, "#5a2a0a"), (165, "#b8631b"), (178, "#e8c9a0"),
            (190, "#ffffff"), (205, "#8fc8ff"), (220, "#2f6bff"), (235, "#16a34a"), (250, "#b6ff5c")]


def water_vapor(state):
    c, t0, key = _on_map("WV")
    _skip_if_same(state, key)
    img = colormap.apply(c, WV_STOPS, alpha=0.9)
    img[..., 3] = (_feather(img[..., 3].astype(np.float32))).astype(np.uint8)
    lg = {"kind": "gradient", "title": "Water vapor", "unit": "", "position": "left",
          "stops": [[v, s] for v, s in WV_STOPS], "labels": {"120": "Dry", "250": "Moist"}}
    return _done(state, key, Update(t0, image=Image.fromarray(img, "RGBA"), legend=lg))


# ---- geocolor-style clouds: visible by day, infrared by night ---------------
def clouds(state):
    vis, t0, key_v = _on_map("VIS")
    ir, _, key_i = _on_map("LW")
    _skip_if_same(state, key_v + key_i)
    cz = sun.cos_zenith(t0 + 300, proj.row_lats(), proj.col_lons()).astype(np.float32)
    day = _smooth(cz, -0.02, 0.18)
    a_day = _smooth(np.nan_to_num(vis), 75, 175)
    a_night = _smooth(np.nan_to_num(ir), 130, 200) * 0.75
    alpha = a_day * day + a_night * (1 - day)
    shade_day = 205 + 50 * _smooth(np.nan_to_num(vis), 120, 230)
    rgb_day = np.dstack([shade_day, shade_day, shade_day])
    rgb_night = np.dstack([np.full_like(ir, 175), np.full_like(ir, 190), np.full_like(ir, 215)])
    rgb = rgb_day * day[..., None] + rgb_night * (1 - day[..., None])
    alpha[np.isnan(ir) & np.isnan(vis)] = 0
    return _done(state, key_v + key_i, Update(t0, image=_rgba(rgb, _feather(alpha))))


LAYERS = [
    Layer("satellite-ir-bw", "Satellite IR B/W", "Satellite", 3600, CREDIT, order=30, opacity=0.9, run=ir_bw, check=600, latency=2700, heavy=True),
    Layer("satellite-ir-color", "Satellite IR Color", "Satellite", 3600, CREDIT, order=31, opacity=0.9, run=ir_color, check=600, latency=2700, heavy=True),
    Layer("satellite-water-vapor", "Satellite water-vapor imagery", "Satellite", 3600, CREDIT, order=32, opacity=0.85, run=water_vapor, check=600, latency=2700, heavy=True),
    Layer("satellite-clouds", "Satellite Clouds (Geocolor-style)", "Satellite", 3600, CREDIT, order=33, opacity=1.0, run=clouds, check=600, latency=2700, heavy=True),
]
