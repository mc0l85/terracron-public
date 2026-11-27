"""Maximum usable frequency, 3000 km path (MUF(3000)F2), from KC2G's
ionosonde-assimilated IRI map (prop.kc2g.com, data from GIRO and NOAA
ionosondes). The grid in assimilated.h5 is 1° x 1°, row 0 = 90°S, column
0 = 180°W (checked against the station readings in the same file)."""
import io
import json
import time

import h5py
import hdf5plugin  # noqa: F401  (registers the HDF5 compression filter the file uses)
from PIL import Image

from .. import colormap, proj
from .. import net
from ..layer import Layer, Unchanged, Update

URL = "https://prop.kc2g.com/api/assimilated.h5"
STOPS = [(5, "#440154"), (7, "#472c7a"), (10.1, "#3b518b"), (14, "#2c718e"), (18, "#21908d"),
         (21, "#27ad81"), (24.9, "#5cc863"), (28, "#aadc32"), (35, "#fde725")]
BAND_TICKS = [7, 10.1, 14, 18, 21, 24.9, 28]       # 40m 30m 20m 17m 15m 12m 10m
STATION_MAX_AGE = 3 * 3600


def muf(state):
    with h5py.File(io.BytesIO(net.get(URL, timeout=90)), "r") as f:
        ts = float(f["ts"][()])
        if state.get("ts") == ts:
            raise Unchanged(ts)
        grid = f["maps/mufd"][()]
        stations = json.loads(f["stationdata/curr"][()])
    on_map = proj.from_latlon_grid(grid, -180.0, 1.0, lat0=-90.0, dlat=1.0)
    img = Image.fromarray(colormap.apply(on_map, STOPS, alpha=0.8), "RGBA")
    rgba = colormap.apply([s.get("mufd") or 0 for s in stations], STOPS)
    pts = []
    for s, c in zip(stations, rgba):
        if s.get("mufd") is None or ts - s["time"] / 1000 > STATION_MAX_AGE:
            continue
        pts.append({"lat": float(s["station.latitude"]), "lon": float(s["station.longitude"]), "r": 16,
                    "color": "#%02x%02x%02x" % tuple(int(v) for v in c[:3]), "label": f"{s['mufd']:.0f}",
                    "stroke": "#10202a"})
    state["ts"] = ts
    lg = colormap.legend("MUF 3000 km", "MHz", STOPS, ticks=BAND_TICKS, position="left")
    return Update(ts, image=img, points=pts, legend=lg, note=f"{len(pts)} ionosondes reporting")


LAYERS = [
    Layer("muf-3000km", "MUF (3000 km)", "Space & ham", 900, "prop.kc2g.com (GIRO, NOAA ionosondes)",
          order=15, z="under", opacity=0.75, run=muf, check=300),
]
