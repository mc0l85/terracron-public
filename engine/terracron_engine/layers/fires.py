"""Active fires, last 24 hours: NASA FIRMS VIIRS global CSVs of the three satellites that carry the
sensor (NOAA-20, NOAA-21, Suomi NPP). The open 24 h files need no MAP_KEY. Each detection is a small
dot coloured by fire radiative power.

A satellite can go quiet on its own (its file stops getting new rows, is empty, or does not download)
while another still reports, so the layer draws every satellite's detections from the 24 h up to the
NEWEST detection of any of them: a frozen file only adds rows that are still inside that window, never
older ones, and the layer's age is the newest detection, so when all of them go quiet it ages and is
marked late as before. A detection of the same fire on two passes (or by two satellites) is two
detections; the count says so and nothing is merged.

Nothing is drawn again while the downloaded files are byte for byte the ones already drawn (and the
published picture is still on disk): the picture depends on the data only, not on the clock."""
import csv
import hashlib
import io
from datetime import datetime, timezone

import numpy as np
from PIL import Image, ImageDraw

from .. import colormap, net, proj
from ..layer import Layer, Unchanged, Update

BASE = "https://firms.modaps.eosdis.nasa.gov/data/active_fire/"
SOURCES = [("NOAA-20", BASE + "noaa-20-viirs-c2/csv/J1_VIIRS_C2_Global_24h.csv"),
           ("NOAA-21", BASE + "noaa-21-viirs-c2/csv/J2_VIIRS_C2_Global_24h.csv"),
           ("Suomi NPP", BASE + "suomi-npp-viirs-c2/csv/SUOMI_VIIRS_C2_Global_24h.csv")]
FRP_STOPS = [(0, "#ffd000"), (10, "#ff8a00"), (50, "#ff3000"), (200, "#c00000")]
WINDOW_S = 24 * 3600


def _parse(body):
    """(lat, lon, frp, t) numpy arrays of one CSV (t: unix seconds); empty arrays for a header-only file."""
    rows = list(csv.DictReader(io.StringIO(body.decode())))
    when = np.array([f"{r['acq_date']}T{r['acq_time'].zfill(4)[:2]}:{r['acq_time'].zfill(4)[2:]}" for r in rows],
                    dtype="datetime64[m]").astype("int64") * 60
    return (np.array([float(r["latitude"]) for r in rows]), np.array([float(r["longitude"]) for r in rows]),
            np.array([float(r.get("frp") or 0) for r in rows]), when.astype(float))


def _fetch(state):
    """Download every file that changed. state["srcs"][name] keeps the last good parse and its validators,
    so a failed or unchanged (304) file still contributes. Returns ({name: error}, how many answered)."""
    srcs = state.setdefault("srcs", {})
    errors, answered = {}, 0
    for name, url in SOURCES:
        s = srcs.setdefault(name, {"validators": {}})
        try:
            body = net.get(url, timeout=180, validators=s["validators"], commit=False)
        except net.NotModified:
            answered += 1
            continue
        except Exception as ex:
            errors[name] = f"{type(ex).__name__}: {ex}"
            continue
        digest = hashlib.sha256(body).hexdigest()
        if digest != s.get("digest"):
            try:
                s["data"] = _parse(body)
            except Exception as ex:                          # a file that does not parse is a failed download
                errors[name] = f"{type(ex).__name__}: {ex}"
                continue
            s["digest"] = digest
        net.commit_validators(s["validators"])               # only now: the body was usable
        answered += 1
    return errors, answered


def fires(state):
    errors, answered = _fetch(state)
    if not answered:
        raise RuntimeError("FIRMS: no file could be fetched: " + "; ".join(f"{n}: {e}" for n, e in errors.items()))
    srcs = state["srcs"]
    key = (tuple((n, srcs[n].get("digest")) for n, _ in SOURCES), tuple(sorted(errors.items())))
    if state.get("key") == key and state.get("_assets_ok", True):
        raise Unchanged("same files, picture on disk")
    got = {n: srcs[n]["data"] for n, _ in SOURCES if srcs[n].get("data") and len(srcs[n]["data"][3])}
    if not got:
        raise RuntimeError("FIRMS: no detections in any file")
    newest = max(d[3].max() for d in got.values())
    lat, lon, frp, parts, note = [], [], [], [], []
    for name, _ in SOURCES:
        d = got.get(name)
        keep = d[3] >= newest - WINDOW_S if d else None
        n = int(keep.sum()) if d else 0
        if n:
            lat.append(d[0][keep]); lon.append(d[1][keep]); frp.append(d[2][keep]); parts.append(name)
        last = datetime.fromtimestamp(d[3].max(), timezone.utc) if d else None
        note.append(f"{name} {n}" + (f" (newest {last:%m-%d %H:%MZ})" if d and not n else "" if d else " (no rows)"))
    lat, lon, frp = np.concatenate(lat), np.concatenate(lon), np.concatenate(frp)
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
    newest_dt = datetime.fromtimestamp(newest, timezone.utc)
    text = (f"{len(lat)} detections in the 24 h to {newest_dt:%m-%d %H:%MZ} "
            f"(one fire seen on two passes counts twice): " + ", ".join(note))
    state["key"] = key
    return Update(float(newest), image=im, legend=lg, note=text,
                  problems=[f"{n}: {e}" + (" (its last good download is still used)" if n in got else "") for n, e in errors.items()],
                  extra={"credit": f"NASA FIRMS (VIIRS {', '.join(parts)})"})


LAYERS = [
    Layer("fires-24h", "Fires (24 h)", "Hazards", 3 * 3600, "NASA FIRMS (VIIRS NOAA-20, NOAA-21, Suomi NPP)",
          order=65, opacity=1.0, run=fires, check=1800, latency=3 * 3600),
]
