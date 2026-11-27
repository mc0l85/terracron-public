"""Space weather maps from NOAA SWPC.

DRAP: D-Region Absorption Prediction, the highest HF frequency (MHz) suffering
1 dB of absorption, on a 2° x 4° global grid (rows 89N..89S, columns
178W..178E); SWPC re-runs it every 2 minutes from the GOES X-ray and proton
fluxes. Zero = no absorption = transparent.

OVA: OVATION Prime aurora forecast, probability (%) of visible aurora on a 1°
grid (columns 0..359E, rows 90S..90N), about 30-90 min ahead; refreshed every
few minutes. Drawn green -> yellow -> red, transparent below ~10 %.
"""
import json
from datetime import datetime, timezone

import numpy as np
from PIL import Image

from .. import colormap, net, proj
from ..layer import Layer, Unchanged, Update

SWPC = "https://services.swpc.noaa.gov"
DRAP_URL = f"{SWPC}/text/drap_global_frequencies.txt"
OVA_URL = f"{SWPC}/json/ovation_aurora_latest.json"

# 0 MHz fades to fully transparent; the quiet-sun dayside sits at 1-5 MHz,
# X-class flares push the subsolar point past 25 MHz.
DRAP_STOPS = [(0, "#3a0ca300"), (0.5, "#3a0ca320"), (2, "#4361ee50"), (5, "#3fb7ff80"), (8, "#2ec4b6a8"),
              (11, "#2fbf4ac0"), (15, "#a8d940d8"), (20, "#ffd23fe6"), (25, "#ff9f1cf0"), (30, "#f94144f8"),
              (35, "#b5179eff")]
OVA_STOPS = [(0, "#00ff4000"), (5, "#00ff4000"), (10, "#19e84a80"), (20, "#3fdc3ac0"), (35, "#b8ef2ce0"),
             (50, "#ffe23af0"), (70, "#ff9a1af5"), (90, "#ff2a1aff"), (100, "#d4003cff")]


def _swpc_time(s):
    """'2026-09-23 22:13 UTC' or '2026-09-23T22:04:00Z' -> unix s."""
    s = s.replace("UTC", "").replace("Z", "").strip().replace("T", " ")
    fmt = "%Y-%m-%d %H:%M:%S" if s.count(":") == 2 else "%Y-%m-%d %H:%M"
    return datetime.strptime(s, fmt).replace(tzinfo=timezone.utc).timestamp()


def _get(state, url):
    try:
        return net.get(url, timeout=60, validators=state.setdefault("validators", {}), commit=False)
    except net.NotModified:
        raise Unchanged(url) from None


def _commit(state):
    """The body was usable: from now on poll conditionally."""
    net.commit_validators(state["validators"])


def parse_drap(text):
    """(valid unix time, lats[90], lons[90], grid[90 x 90] MHz, header dict)."""
    head, lats, rows, lons = {}, [], [], None
    for line in text.splitlines():
        if line.startswith("#"):
            k, _, v = line.lstrip("# ").partition(":")
            if v:
                head[k.strip()] = v.strip()
        elif "|" in line:
            a, b = line.split("|", 1)
            lats.append(float(a))
            rows.append([float(v) for v in b.split()])
        elif lons is None and line.strip() and not line.strip().startswith("--"):
            lons = [float(v) for v in line.split()]          # the longitude header row
    grid = np.array(rows, dtype=np.float32)
    if lons is None or grid.shape != (len(lats), len(lons)):
        raise RuntimeError(f"DRAP table malformed: {grid.shape}, {len(lons or [])} longitudes")
    return _swpc_time(head["Product Valid At"]), np.array(lats), np.array(lons), grid, head


def drap(state):
    t, lats, lons, grid, head = parse_drap(_get(state, DRAP_URL).decode())
    if state.get("t") == t:
        _commit(state)                  # parsed fine, just nothing newer
        raise Unchanged(t)
    dlat, dlon = float(lats[1] - lats[0]), float(lons[1] - lons[0])
    on_map = proj.from_latlon_grid(grid, float(lons[0]), dlon, lat0=float(lats[0]), dlat=dlat)
    img = Image.fromarray(colormap.apply(on_map, DRAP_STOPS), "RGBA")
    del on_map
    state["t"] = t
    xray = head.get("X-RAY Message", "")
    proton = head.get("Proton Message", "")
    lg = colormap.legend("HF absorption (DRAP)", "MHz", DRAP_STOPS, ticks=[0, 5, 10, 15, 20, 25, 30, 35],
                         position="left", note="Highest frequency with 1 dB of D-region absorption")
    up = Update(t, image=img, legend=lg,
                note=f"max {grid.max():.1f} MHz; {xray}; {proton}; recovery: {head.get('Estimated Recovery Time', '?')}")
    _commit(state)
    return up


def _smooth(grid, passes=2):
    """[1 2 1] / 4 filter in both directions (longitude wraps): takes the 1° stair-steps off the oval edge."""
    g = grid
    for _ in range(passes):
        g = (np.roll(g, 1, axis=1) + 2 * g + np.roll(g, -1, axis=1)) / 4
        p = np.pad(g, ((1, 1), (0, 0)), mode="edge")
        g = (p[:-2] + 2 * p[1:-1] + p[2:]) / 4
    return g.astype(np.float32)


def ova(state):
    d = json.loads(_get(state, OVA_URL))
    t_obs, t_fc = _swpc_time(d["Observation Time"]), _swpc_time(d["Forecast Time"])
    if state.get("t") == (t_obs, t_fc):
        _commit(state)
        raise Unchanged(t_obs)
    c = np.asarray(d["coordinates"], dtype=np.float32)          # [lon 0..359, lat -90..90, %]
    del d
    grid = np.zeros((181, 360), dtype=np.float32)
    grid[c[:, 1].astype(int) + 90, c[:, 0].astype(int) % 360] = c[:, 2]
    on_map = proj.from_latlon_grid(_smooth(grid), 0.0, 1.0, lat0=-90.0, dlat=1.0)
    img = Image.fromarray(colormap.apply(on_map, OVA_STOPS), "RGBA")
    del on_map
    state["t"] = (t_obs, t_fc)
    lg = colormap.legend("Aurora probability", "%", OVA_STOPS[2:], ticks=[10, 20, 35, 50, 70, 90],
                         position="left", note=f"OVATION forecast for {datetime.fromtimestamp(t_fc, timezone.utc):%H:%M} UTC")
    up = Update(t_obs, image=img, legend=lg,
                note=f"max {grid.max():.0f} %; forecast valid {datetime.fromtimestamp(t_fc, timezone.utc):%H:%M}Z")
    _commit(state)
    return up


LAYERS = [
    # latency from the lag measured on our server, 2026-09-23/24 (published minus data time):
    # DRAP p99 5.0 min, max 5.6; OVA (observation time) p99 48 min, max 54
    Layer("hf-absorption", "HF radio absorption (D-region)", "Space & ham", 120, "NOAA SWPC", order=16, opacity=0.9, run=drap, check=60, latency=360),
    Layer("aurora-forecast", "Aurora forecast (OVATION)", "Space & ham", 300, "NOAA SWPC", order=17, opacity=0.9, run=ova, check=120, latency=3000),
]
