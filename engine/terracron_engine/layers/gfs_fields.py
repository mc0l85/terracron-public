"""Weather and wind fields from NOAA GFS 0.25° (NOAA Open Data on AWS), all
from the forecast hour nearest to now of the newest uploaded cycle. The GRIB2
messages are fetched once per hour into a shared cache (see _gfs.py), so these
layers together cost about ten ~0.5 MB range requests an hour.

Weather (forecast-fields) is one layer with a set per field; the pressure set also carries
isobars every 0.1 inHg (marching squares on a smoothed 1° grid) and H/L centres.
Wind direction (wind-direction) is a regular grid of arrows; wind animation (wind-streamlines) is the
10 m u/v field for the client's particle flow.
"""
import io

import numpy as np
from PIL import Image

from .. import colormap, proj, store
from ..layer import Layer, Update
from . import _gfs
from .temperature import STOPS_F

CREDIT = "NOAA GFS"
MPH = _gfs.MS_TO_MPH
M_PER_MILE = 1609.344
PA_PER_INHG = 3386.389

WIND_MPH = [(0, "#16207a"), (5, "#1f4fd6"), (10, "#1fa5e8"), (15, "#22c7a0"), (20, "#6ad13b"),
            (25, "#e3e31f"), (30, "#f5b41c"), (40, "#f06a1a"), (50, "#e0301e"), (60, "#c0182a"),
            (75, "#e0507a"), (100, "#f4a7c4")]
JET_MPH = [(60, "#4a5fb000"), (75, "#4a6fe0b0"), (92, "#2f7bff"), (110, "#1fb6e8"), (130, "#22c55e"),
           (150, "#e5e51f"), (170, "#f59e0b"), (190, "#ef4444"), (210, "#b91c1c"), (230, "#9d174d"),
           (250, "#ec4899"), (270, "#fbcfe8")]
RH_PCT = [(0, "#6b3f1d"), (20, "#a8773f"), (35, "#d6c08a"), (50, "#b5e08a"), (65, "#5cc85c"),
          (80, "#1f9e4f"), (90, "#11867a"), (100, "#1d5fa8")]
VIS_MI = [(0, "#ff6a00"), (1, "#ff9500"), (2, "#ffc400"), (3, "#f2e03a"), (5, "#c8c070c8"),
          (7, "#a0a08890"), (9, "#88888840"), (10, "#88888800")]
CLOUD_PCT = [(0, "#ffffff00"), (10, "#ffffff00"), (30, "#e4e9ef60"), (60, "#eff2f6b0"),
             (90, "#f8f9fbe0"), (100, "#ffffffeb")]
PRECIP_INHR = [(0.004, "#4fd1a500"), (0.01, "#4fd1a5b8"), (0.03, "#2fbf4a"), (0.06, "#178a2a"),
               (0.1, "#e8e82a"), (0.2, "#f5a623"), (0.4, "#e8341c"), (0.8, "#b0106a"), (1.5, "#e070ff")]
PRESS_INHG = [(28.5, "#5b2a86"), (29.0, "#3d4db7"), (29.5, "#2f8fdf"), (29.8, "#7cc4e8"),
              (29.92, "#e8eef2"), (30.1, "#f6d58a"), (30.3, "#f59e3d"), (30.6, "#e0522c"), (31.0, "#9c1a3c")]


def _ramp(values, stops, alpha=None):
    return Image.fromarray(colormap.apply(values, stops, alpha=alpha), "RGBA")


def _legend(title, unit, stops, ticks, position, even=False, from_value=None):
    """Legend from a ramp: colours made opaque, transparent lead-in stops dropped."""
    st = [(v, c[:7]) for v, c in stops if from_value is None or v >= from_value]
    lg = colormap.legend(title, unit, st, ticks=ticks, position=position)
    if even:
        lg["even"] = True
    return lg


def _hex(rgba):
    return "#%02x%02x%02x" % tuple(int(x) for x in rgba[:3])


# ---- single-field layers ----------------------------------------------------
def humidity(state):
    def render(run):
        rh = _gfs.fields(run, "rh2m")["rh2m"]
        img = _ramp(_gfs.to_map(rh), RH_PCT, alpha=0.8)
        lg = _legend("Humidity", "%", RH_PCT, [0, 20, 40, 60, 80, 100], "right")
        return Update(run.valid, image=img, legend=lg, note=run.label)
    return _gfs.update(state, render)


def visibility(state):
    def render(run):
        mi = _gfs.to_map(_gfs.fields(run, "vis")["vis"]) / M_PER_MILE
        mi[mi >= 10] = np.nan
        img = _ramp(mi, VIS_MI, alpha=0.9)
        lg = _legend("Visibility", "mi", VIS_MI, [0, 1, 2, 3, 5, 7, 10], "right")
        return Update(run.valid, image=img, legend=lg, note=run.label)
    return _gfs.update(state, render)


def _speed_mph(run, u, v):
    f = _gfs.fields(run, u, v)
    return _gfs.speed(f[u], f[v]) * MPH


def jet_stream(state):
    def render(run):
        img = _ramp(_gfs.to_map(_speed_mph(run, "u250", "v250")), JET_MPH, alpha=0.9)
        lg = _legend("Jet stream (250 mb)", "mph", JET_MPH, [75, 100, 130, 160, 190, 220, 250], "left",
                     from_value=75)
        return Update(run.valid, image=img, legend=lg, note=run.label)
    return _gfs.update(state, render)


def _wind_legend(position):
    return _legend("Wind speed", "mph", WIND_MPH, [0, 10, 20, 30, 40, 50, 60, 75, 100], position)


def wind_speed(state):
    def render(run):
        img = _ramp(_gfs.to_map(_speed_mph(run, "u10", "v10")), WIND_MPH, alpha=0.85)
        return Update(run.valid, image=img, legend=_wind_legend("right"), note=run.label)
    return _gfs.update(state, render)


# ---- wind direction arrows --------------------------------------------------
ARROW_PX = 50                    # arrow spacing in map pixels (5° of longitude)
ARROW_MPH = [(0, "#b8d4ff"), (10, "#5cc8f5"), (20, "#6ad13b"), (30, "#e3e31f"), (40, "#f5a623"),
             (50, "#f06a1a"), (60, "#e0301e"), (75, "#ff5c8a")]      # light low end: arrows sit on dark seas
ARROW_BINS = [(5, "0-10"), (15, "10-20"), (25, "20-30"), (37, "30-45"), (55, "45+")]   # (swatch mph, label)


def _arrow_sites():
    """(lats, lons) of a regular arrow grid: 5° apart in longitude and the same
    pixel spacing in y, so arrows are evenly spaced on the Mercator map."""
    xs = np.arange(ARROW_PX / 2, proj.W, ARROW_PX)
    ys = np.arange(ARROW_PX / 2, proj.H, ARROW_PX)
    v = proj.V_TOP + proj.V_SPAN * ys / proj.H
    lats = np.degrees(np.arctan(np.sinh(np.pi * (1 - 2 * v))))
    lons = -180.0 + 360.0 * xs / proj.W
    return np.meshgrid(lats, lons, indexing="ij")


def _sample(grid, lats, lons):
    """Nearest GFS grid value at each (lat, lon)."""
    i = np.clip(np.rint((_gfs.LAT0 - lats) / -_gfs.DLAT).astype(int), 0, _gfs.NY - 1)
    j = np.rint(np.mod(lons - _gfs.LON0, 360.0) / _gfs.DLON).astype(int) % _gfs.NX
    return grid[i, j]


def wind_direction(state):
    def render(run):
        f = _gfs.fields(run, "u10", "v10")
        lats, lons = _arrow_sites()
        u, v = _sample(f["u10"], lats, lons), _sample(f["v10"], lats, lons)
        mph = np.hypot(u, v) * MPH
        toward = np.mod(np.degrees(np.arctan2(u, v)), 360.0)
        cols = colormap.apply(mph, ARROW_MPH)
        pts = []
        for k in np.flatnonzero(mph.ravel() >= 0.5):
            s = float(mph.flat[k])
            pts.append({"lat": round(float(lats.flat[k]), 2), "lon": round(float(lons.flat[k]), 2),
                        "r": round(7 + min(s, 50) / 50 * 9, 1), "icon": "arrow", "rot": int(round(toward.flat[k])),
                        "color": _hex(cols.reshape(-1, 4)[k]), "stroke": "#10202a", "alpha": 0.9})
        pts.sort(key=lambda p: p["r"])                         # strong winds on top
        items = [[f"{label} mph", _hex(colormap.apply([mid], ARROW_MPH)[0])] for mid, label in ARROW_BINS]
        lg = {"kind": "swatches", "title": "Wind (10 m)", "items": items, "position": "left"}
        return Update(run.valid, points=pts, legend=lg, note=f"{run.label}, {len(pts)} arrows")
    return _gfs.update(state, render)


# ---- wind animation ---------------------------------------------------------
FLOW_SCALE = 50.0                # m/s at the ends of the 0..255 encoding (10 m winds reach ~50 in typhoons)
FAINT_MPH = [(0, "#1f4fd600"), (8, "#1fa5e800"), (15, "#22c7a030"), (25, "#e3e31f48"), (40, "#f06a1a60"),
             (60, "#c0182a70"), (100, "#f4a7c480")]     # backdrop under the particles: calm = clear


def _encode(x):
    return np.clip(np.rint(x / FLOW_SCALE * 127.5 + 127.5), 0, 255).astype(np.uint8)


def wind_animation(state):
    def render(run):
        f = _gfs.fields(run, "u10", "v10")
        h, w = proj.H // 2, proj.W // 2
        u = _gfs.to_map(f["u10"])
        valid = np.isfinite(u)
        u = np.nan_to_num(u).reshape(h, 2, w, 2).mean(axis=(1, 3))
        v = np.nan_to_num(_gfs.to_map(f["v10"])).reshape(h, 2, w, 2).mean(axis=(1, 3))
        ok = valid.reshape(h, 2, w, 2).all(axis=(1, 3))
        field = np.dstack([_encode(u), _encode(v), np.where(ok, 255, 0).astype(np.uint8)])
        field[~ok, :2] = 128
        del u, v, ok, valid
        img = _ramp(_gfs.to_map(_gfs.speed(f["u10"], f["v10"]) * MPH), FAINT_MPH)
        # Published losslessly here: the engine's lossy WebP (4:2:0 chroma) moves u/v by up to 16 m/s.
        buf = io.BytesIO()
        Image.fromarray(field, "RGB").save(buf, "WEBP", lossless=True)
        anim = {"type": "flow", "field": store.put_bytes(buf.getvalue(), "webp"), "scale": FLOW_SCALE}
        lg = _legend("Wind speed", "mph", FAINT_MPH, [15, 25, 40, 60, 100], "right", from_value=15)
        return Update(run.valid, image=img, anim=anim, legend=lg, note=run.label)
    return _gfs.update(state, render)


# ---- isobars (marching squares) ---------------------------------------------
_SEGS = {1: [(3, 2)], 2: [(2, 1)], 3: [(3, 1)], 4: [(0, 1)], 6: [(0, 2)], 7: [(3, 0)], 8: [(3, 0)],
         9: [(0, 2)], 11: [(0, 1)], 12: [(3, 1)], 13: [(1, 2)], 14: [(3, 2)]}
_SADDLE = {5: ([(3, 0), (1, 2)], [(0, 1), (3, 2)]),      # (centre above level, centre below)
           10: ([(0, 1), (3, 2)], [(3, 0), (1, 2)])}    # edges: 0 top, 1 right, 2 bottom, 3 left


def _isolines(f, lats, lons, level):
    """Polylines [[lon, lat], ...] where f == level. f rows = lats, cols = lons."""
    ny, nx = f.shape
    up = f > level
    code = up[:-1, :-1] * 8 + up[:-1, 1:] * 4 + up[1:, 1:] * 2 + up[1:, :-1] * 1
    adj = {}
    for i, j in zip(*np.nonzero((code > 0) & (code < 15))):
        c = int(code[i, j])
        if c in _SADDLE:
            segs = _SADDLE[c][0 if f[i:i + 2, j:j + 2].mean() > level else 1]
        else:
            segs = _SEGS[c]
        # crossing ids: horizontal edges i*nx+j, vertical edges ny*nx + i*nx+j
        ids = (i * nx + j, ny * nx + i * nx + j + 1, (i + 1) * nx + j, ny * nx + i * nx + j)
        for a, b in segs:
            adj.setdefault(ids[a], []).append(ids[b])
            adj.setdefault(ids[b], []).append(ids[a])

    def xy(n):
        if n < ny * nx:
            i, j = divmod(n, nx)
            t = (level - f[i, j]) / (f[i, j + 1] - f[i, j])
            return [round(float(lons[j] + t * (lons[j + 1] - lons[j])), 2), round(float(lats[i]), 2)]
        i, j = divmod(n - ny * nx, nx)
        t = (level - f[i, j]) / (f[i + 1, j] - f[i, j])
        return [round(float(lons[j]), 2), round(float(lats[i] + t * (lats[i + 1] - lats[i])), 2)]

    seen, lines = set(), []
    for s in [n for n, nb in adj.items() if len(nb) == 1] + list(adj):
        if s in seen:
            continue
        line, prev, cur = [s], None, s
        seen.add(s)
        while True:
            nxt = [n for n in adj[cur] if n != prev and n not in seen]
            if not nxt:
                if len(line) > 2 and s in adj[cur]:
                    line.append(s)                          # closed ring
                break
            prev, cur = cur, nxt[0]
            line.append(cur)
            seen.add(cur)
        lines.append([xy(n) for n in line])
    return lines


def _box(a, k, axis, wrap):
    """k-point running mean along one axis (edge-clamped, or wrapped)."""
    out = np.zeros_like(a)
    for s in range(-(k // 2), k // 2 + 1):
        if wrap:
            out += np.roll(a, s, axis=axis)
        else:
            idx = np.clip(np.arange(a.shape[axis]) + s, 0, a.shape[axis] - 1)
            out += np.take(a, idx, axis=axis)
    return out / k


def _coarse(grid):
    """A GFS grid smoothed onto 1°, lon -180..180 (last column = first), rows
    80N..72S (a margin around the map). Returns (grid, lats, lons)."""
    g = _box(_box(grid, 5, 1, True), 5, 0, False)[::4, ::4]       # 181 x 360, 90N.., 0E..
    lats = _gfs.LAT0 + 4 * _gfs.DLAT * np.arange(g.shape[0])
    g = np.roll(g, 180, axis=1)
    g = np.concatenate([g, g[:, :1]], axis=1)
    lons = np.arange(-180.0, 181.0)
    lons[-1] = 179.99                                                 # 180 would wrap to the left edge
    keep = (lats <= 80) & (lats >= -72)
    return g[keep], lats[keep], lons


def _highs_lows(p, terrain, lats, lons, half=8, closed=0.06, max_terrain=1000):
    """H/L centres: extremes of their (2*half+1)° box whose whole box edge is at
    least `closed` inHg lower (H) / higher (L), i.e. an isobar closes round them.
    Skipped over high ground, where sea-level pressure is an extrapolation."""
    core = p[:, :-1]                                              # 360 columns, wraps in longitude

    def box(a, fn, axis):
        m = a.copy()
        for s in range(1, half + 1):
            m = fn(fn(m, np.roll(a, s, axis=axis)), np.roll(a, -s, axis=axis))
        return m

    def extremes(fn):
        along_rows, along_cols = box(core, fn, 1), box(core, fn, 0)
        edge = fn(fn(np.roll(along_rows, half, 0), np.roll(along_rows, -half, 0)),
                  fn(np.roll(along_cols, half, 1), np.roll(along_cols, -half, 1)))
        return box(along_rows, fn, 0), edge

    mx, edge_mx = extremes(np.maximum)
    mn, edge_mn = extremes(np.minimum)
    pts = []
    for kind, hit, color in (("H", (core >= mx) & (core - edge_mx >= closed), "#1f5fd6"),
                             ("L", (core <= mn) & (edge_mn - core >= closed), "#d62f2f")):
        hit[:half] = hit[-half:] = False                              # no rolled-over rows
        hit &= terrain[:, :-1] < max_terrain
        for i, j in zip(*np.nonzero(hit)):
            if not (proj.LAT_BOTTOM + 2 < lats[i] < proj.LAT_TOP - 2):
                continue
            pts.append({"lat": float(lats[i]), "lon": float(lons[j]), "r": 15, "label": kind,
                        "color": color, "stroke": "#ffffff", "text": f"{core[i, j]:.2f}"})
    return pts


def _isobars(prmsl, hgt):
    p, lats, lons = _coarse(prmsl / PA_PER_INHG)
    shapes = []
    for level in np.round(np.arange(28.0, 31.51, 0.1), 1):
        major = abs(level * 2 - round(level * 2)) < 1e-6              # every 0.5 inHg
        for line in _isolines(p, lats, lons, level):
            if len(line) < 6:
                continue                                              # drop specks
            sh = {"type": "line", "coords": line, "stroke": "#ffffff", "width": 2.2 if major else 1.2,
                  "alpha": 0.85 if major else 0.55}
            if len(line) >= 25:
                mid = line[len(line) // 2]
                sh["label"] = {"text": f"{level:.1f}", "lon": mid[0], "lat": mid[1]}
            shapes.append(sh)
    return shapes, _highs_lows(p, _coarse(hgt)[0], lats, lons)


# ---- Weather (one field at a time) ------------------------------------------
def weather(state):
    def render(run):
        f = _gfs.fields(run, "tcdc", "prate", "prmsl", "hgt", "tmp2m", "u10", "v10")
        sets = {}
        sets["cloudcover"] = {
            "label": "Cloud cover", "image": _ramp(_gfs.to_map(f["tcdc"]), CLOUD_PCT),
            "legend": _legend("Cloud cover", "%", [(0, "#3a4450"), (30, "#8894a0"), (60, "#c8d0d8"),
                                                   (100, "#ffffff")], [0, 20, 40, 60, 80, 100], "right")}
        inhr = _gfs.to_map(f["prate"]) * (3600 / 25.4)
        inhr[inhr < PRECIP_INHR[0][0]] = np.nan
        sets["precipitation"] = {
            "label": "Precipitation", "image": _ramp(inhr, PRECIP_INHR, alpha=0.9),
            "legend": _legend("Precipitation", "in/hr", PRECIP_INHR, [0.01, 0.03, 0.06, 0.1, 0.2, 0.4, 0.8, 1.5],
                              "right", even=True, from_value=0.01)}
        del inhr
        shapes, hl = _isobars(f["prmsl"], f["hgt"])
        sets["pressure"] = {
            "label": "Pressure", "image": _ramp(_gfs.to_map(f["prmsl"]) / PA_PER_INHG, PRESS_INHG, alpha=0.7),
            "shapes": shapes, "points": hl,
            "legend": _legend("Sea-level pressure", "inHg", PRESS_INHG, [28.5, 29.0, 29.5, 29.92, 30.3, 30.6, 31.0],
                              "right", even=True)}
        temp_f = (_gfs.to_map(f["tmp2m"]) - 273.15) * 9 / 5 + 32
        sets["temperature"] = {
            "label": "Temperature", "image": _ramp(temp_f, STOPS_F, alpha=0.85),
            "legend": _legend("Temperature", "°F", STOPS_F, [-60, -40, -20, 0, 20, 40, 60, 80, 100, 120], "right")}
        del temp_f
        sets["wind"] = {
            "label": "Wind", "image": _ramp(_gfs.to_map(_gfs.speed(f["u10"], f["v10"]) * MPH), WIND_MPH, alpha=0.85),
            "legend": _wind_legend("right")}
        return Update(run.valid, sets=sets, note=f"{run.label}, {len(shapes)} isobars")
    return _gfs.update(state, render)


LAYERS = [      # one full-grid raster peaks near 320 MB, so every raster job is heavy (one at a time)
    Layer("forecast-fields", "Forecast fields (pick one)", "Weather", 3600, CREDIT, order=21, opacity=0.75, run=weather, check=600,
          heavy=True, set_mode="one"),
    Layer("relative-humidity", "Relative humidity", "Weather", 3600, CREDIT, order=22, opacity=0.7, run=humidity, check=600, heavy=True),
    Layer("surface-visibility", "Surface visibility forecast", "Weather", 3600, CREDIT, order=24, opacity=0.85, run=visibility, check=600,
          heavy=True),
    Layer("high-altitude-wind", "High-altitude wind speed", "Wind", 3600, CREDIT, order=26, opacity=0.8, run=jet_stream, check=600, heavy=True),
    Layer("wind-speed-10m", "10 m wind speed", "Wind", 3600, CREDIT, order=23, opacity=0.7, run=wind_speed, check=600, heavy=True),
    Layer("wind-direction", "Wind Direction", "Wind", 3600, CREDIT, order=62, opacity=0.9, run=wind_direction, check=600),
    Layer("wind-streamlines", "Wind flow streamlines", "Wind", 3600, CREDIT, order=45, opacity=1.0, run=wind_animation, check=600,
          heavy=True),
]
