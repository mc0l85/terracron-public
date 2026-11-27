"""Air temperature 2 m above ground from NOAA GFS 0.25° (NOAA Open Data on AWS).

Picks the newest cycle whose forecast hour closest to "now" is already
uploaded, and pulls only that one GRIB2 message via the .idx byte offsets
(~0.5 MB). Shown in °F."""
import time
from datetime import datetime, timedelta, timezone

import numpy as np
import pygrib
from PIL import Image

from .. import colormap, net, proj
from ..layer import Layer, Unchanged, Update
from ._gfs import atmos_url, find_cycle

FIELD = ":TMP:2 m above ground:"

STOPS_F = [(-60, "#f3d9ff"), (-40, "#c77dff"), (-20, "#7b2cbf"), (0, "#3c096c"), (10, "#1d3fbf"),
           (20, "#2f6bff"), (32, "#3fb7ff"), (45, "#2ec4b6"), (55, "#2fbf4a"), (65, "#a8d940"),
           (75, "#ffd23f"), (85, "#ff9f1c"), (95, "#f94144"), (105, "#b5179e"), (120, "#ff8fd8")]


def _pick_run(now):
    """(url_base, cycle datetime, forecast hour) for the newest usable GFS file."""
    return find_cycle(now, atmos_url, "GFS")


def _message(base):
    lines = net.get(base + ".idx", timeout=30, max_bytes=net.SMALL).decode().splitlines()
    for i, line in enumerate(lines):
        if FIELD in line:
            first = int(line.split(":")[1])
            last = int(lines[i + 1].split(":")[1]) - 1 if i + 1 < len(lines) else None
            return net.get(base, timeout=120, byte_range=(first, last))
    raise RuntimeError(f"{FIELD} not in {base}.idx")


def temperature(state):
    base, cyc, fh = _pick_run(datetime.now(timezone.utc))
    if state.get("base") == base:
        raise Unchanged(base)
    grb = pygrib.fromstring(_message(base))
    kelvin = grb.values.astype(np.float32)                 # 721 x 1440, 90N..90S, 0..359.75E
    lat0 = float(grb.latitudeOfFirstGridPointInDegrees)
    dlat = -0.25 if lat0 > 0 else 0.25
    f = (kelvin - 273.15) * 9 / 5 + 32
    img = colormap.apply(proj.from_latlon_grid(f, 0.0, 0.25, lat0=lat0, dlat=dlat), STOPS_F, alpha=0.85)
    state["base"] = base
    valid = (cyc + timedelta(hours=fh)).timestamp()
    lg = colormap.legend("Temperature", "°F", STOPS_F, position="right",
                         ticks=[-60, -40, -20, 0, 20, 40, 60, 80, 100, 120])
    return Update(valid, image=Image.fromarray(img, "RGBA"), legend=lg,
                  note=f"GFS {cyc:%Y-%m-%d %H}Z +{fh}h")


LAYERS = [
    Layer("temperature", "Temperature", "Weather", 3600, "NOAA GFS", order=20, opacity=0.75, run=temperature, check=600, heavy=True),
]
