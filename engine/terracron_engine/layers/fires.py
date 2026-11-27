"""Active fires, last 24 hours: NASA FIRMS VIIRS (NOAA-20) global CSV. The
open 24 h file needs no MAP_KEY. Each detection is a small dot coloured by
fire radiative power."""
import csv
import io
from datetime import datetime, timezone

import numpy as np
from PIL import Image, ImageDraw

from .. import colormap, net, proj
from ..layer import Layer, Unchanged, Update

URL = "https://firms.modaps.eosdis.nasa.gov/data/active_fire/noaa-20-viirs-c2/csv/J1_VIIRS_C2_Global_24h.csv"
FRP_STOPS = [(0, "#ffd000"), (10, "#ff8a00"), (50, "#ff3000"), (200, "#c00000")]


def fires(state):
    validators = state.setdefault("validators", {})
    try:
        body = net.get(URL, timeout=180, validators=validators, commit=False)
    except net.NotModified:
        raise Unchanged("not modified") from None
    rows = list(csv.DictReader(io.StringIO(body.decode())))
    if not rows:
        raise RuntimeError("FIRMS CSV has no rows")
    lat = np.array([float(r["latitude"]) for r in rows])
    lon = np.array([float(r["longitude"]) for r in rows])
    frp = np.array([float(r.get("frp") or 0) for r in rows])
    newest = max(datetime.strptime(r["acq_date"] + r["acq_time"].zfill(4), "%Y-%m-%d%H%M")
                 .replace(tzinfo=timezone.utc) for r in rows)
    x, y = proj.lonlat_to_xy(lon, lat)
    rgba = colormap.apply(frp, FRP_STOPS)
    im = Image.new("RGBA", (proj.W, proj.H), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    order = np.argsort(frp)                                  # hottest drawn last
    for i in order:
        if 0 <= y[i] < proj.H:
            r = 1.3 if frp[i] < 10 else 1.9
            d.ellipse((x[i] - r, y[i] - r, x[i] + r, y[i] + r), fill=tuple(int(c) for c in rgba[i]))
    lg = colormap.legend("Fire power", "MW", FRP_STOPS, position="left")
    lg["even"] = True
    up = Update(newest.timestamp(), image=im, legend=lg, note=f"{len(rows)} detections")
    net.commit_validators(validators)                        # only now: the body was usable
    return up


LAYERS = [
    Layer("fires-24h", "Fires (24 h)", "Hazards", 3 * 3600, "NASA FIRMS (VIIRS NOAA-20)",
          order=65, opacity=1.0, run=fires, check=1800, latency=3 * 3600),
]
