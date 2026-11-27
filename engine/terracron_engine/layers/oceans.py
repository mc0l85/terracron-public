"""Ocean layers: significant wave height (NOAA GFS-Wave), sea surface
temperature (NOAA Coral Reef Watch CoralTemp, via ERDDAP), surface currents
(NOAA RTOFS-Global, via NOMADS; see _oceans_rtofs) and US tide stations
(NOAA CO-OPS predictions). Land is NaN in every source grid, so it stays
transparent and the base map shows through."""
import gzip
import json
import re
import struct
import time
from datetime import datetime, timedelta, timezone

import numpy as np
import pygrib
from PIL import Image

from .. import colormap, net, proj
from ..layer import Layer, Unchanged, Update, cache_dir, load_cached, write_atomic
from . import _oceans_rtofs as rtofs
from ._gfs import find_cycle

MPH = 2.23694          # m/s -> mph
FT = 3.28084           # m -> ft


def _reach_coast(a):
    """Give NaN cells next to valid ones their neighbours' mean. Bilinear
    resampling is NaN wherever a corner is NaN, so without this a coarse field
    stops a whole grid cell short of the coast."""
    ok = ~np.isnan(a)
    z = np.where(ok, a, 0).astype(np.float32)
    s = np.zeros_like(z)
    n = np.zeros(a.shape, np.float32)
    for sh, ax in ((1, 1), (-1, 1), (1, 0), (-1, 0)):
        s += np.roll(z, sh, ax)
        n += np.roll(ok, sh, ax)
    return np.where(ok | (n == 0), a, s / np.maximum(n, 1)).astype(np.float32)


# ---- wave-height wave height: NOAA GFS-Wave (WAVEWATCH III) global 0.25° ------------
GFS = "https://noaa-gfs-bdp-pds.s3.amazonaws.com"
WAVE_FIELD = ":HTSGW:surface:"
WAVE_FT = [(0, "#0a1a66"), (2, "#1432c8"), (4, "#1f63ff"), (6, "#1ea7ff"), (8, "#21d7e8"),
           (10, "#3fe39a"), (13, "#a9ec3a"), (16, "#ffe135"), (20, "#ff9f1c"), (25, "#f23c2a"),
           (30, "#b8102e"), (40, "#ff5fd2")]


def _wave_run(now):
    """(url, cycle datetime, forecast hour) for the newest GFS-Wave file covering now."""
    return find_cycle(now, lambda c, f: f"{GFS}/gfs.{c:%Y%m%d}/{c:%H}/wave/gridded/"
                                        f"gfswave.t{c:%H}z.global.0p25.f{f:03d}.grib2", "GFS-Wave")


def _grib_message(url, field):
    lines = net.get(url + ".idx", timeout=30, max_bytes=net.SMALL).decode().splitlines()
    for i, line in enumerate(lines):
        if field in line:
            first = int(line.split(":")[1])
            last = int(lines[i + 1].split(":")[1]) - 1 if i + 1 < len(lines) else None
            return net.get(url, timeout=120, byte_range=(first, last))
    raise RuntimeError(f"{field} not in {url}.idx")


def wave_height(state):
    url, cyc, fh = _wave_run(datetime.now(timezone.utc))
    if state.get("url") == url:
        raise Unchanged(url)
    grb = pygrib.fromstring(_grib_message(url, WAVE_FIELD))
    m = np.ma.filled(grb.values.astype(np.float32), np.nan)       # 721 x 1440, 90N..90S, 0..359.75E; land masked
    lat0 = float(grb.latitudeOfFirstGridPointInDegrees)
    feet = _reach_coast(m * FT)
    on_map = proj.from_latlon_grid(feet, 0.0, 0.25, lat0=lat0, dlat=-0.25 if lat0 > 0 else 0.25)
    img = Image.fromarray(colormap.apply(on_map, WAVE_FT, alpha=0.85), "RGBA")
    state["url"] = url
    lg = colormap.legend("Wave height", "ft", WAVE_FT, position="right", ticks=[0, 5, 10, 15, 20, 30, 40],
                         note="significant wave height")
    top = float(np.nanmax(m)) * FT
    return Update((cyc + timedelta(hours=fh)).timestamp(), image=img, legend=lg,
                  note=f"GFS-Wave {cyc:%Y-%m-%d %H}Z +{fh}h, max {top:.0f} ft")


# ---- sea-surface-temp sea surface temperature: NOAA Coral Reef Watch CoralTemp 5 km --------
# NOAA's CoastWatch ERDDAP redirects its copy of this dataset (NOAA_DHW) here.
CRW = "https://pae-paha.pacioos.hawaii.edu/erddap/griddap/dhw_5km"
SST_F = [(28, "#5a1a9e"), (32, "#2a3fd4"), (40, "#1f78ff"), (50, "#16b4d6"), (58, "#27bf6a"),
         (65, "#9bd93a"), (72, "#ffe135"), (77, "#ffb020"), (81, "#ff6a1a"), (85, "#e8231f"), (90, "#9e0022")]


def _dods_arrays(body):
    """Arrays of a DAP2 .dods response, in DDS order (for a GRID: data, then its maps)."""
    i = body.index(b"\nData:\n") + len(b"\nData:\n")
    kinds = re.findall(r"(Float64|Float32)\s+\w+((?:\[\w+ = \d+\])+);", body[:i].decode())
    size = {"Float64": ">f8", "Float32": ">f4"}
    out = []
    for kind, dims in kinds:
        shape = [int(d) for d in re.findall(r"= (\d+)", dims)]
        n = struct.unpack(">I", body[i:i + 4])[0]
        dt = np.dtype(size[kind])
        out.append(np.frombuffer(body, dt, n, i + 8).reshape(shape))
        i += 8 + n * dt.itemsize
    return out


def sea_temp(state):
    last = net.get(CRW + ".csv?time%5B(last)%5D", timeout=60, max_bytes=net.SMALL).decode().split()[-1]   # e.g. 2026-09-22T12:00:00Z
    if state.get("time") == last:
        raise Unchanged(last)
    # every 2nd 0.05° cell (0.1°, the map's own pixel width), rows 75N..67S: ~6 MB gzipped
    q = f"CRW_SST%5B({last})%5D%5B(75.1):2:(-66.8)%5D%5B(-179.975):2:(179.975)%5D"
    body = net.get(f"{CRW}.dods?{q}", timeout=300, headers={"Accept-Encoding": "gzip"})
    if body[:2] == b"\x1f\x8b":
        body = gzip.decompress(body)
    data, _, lats, lons = _dods_arrays(body)
    del body
    c = data[0].astype(np.float32)
    del data
    c[(c < -5) | (c > 45)] = np.nan                               # _FillValue -327.68 = land
    f = _reach_coast(c * 9 / 5 + 32)
    lons = lons.astype(np.float64)
    on_map = proj.from_latlon_grid(f, lons[0], (lons[-1] - lons[0]) / (len(lons) - 1), lats=lats.astype(np.float64))
    img = Image.fromarray(colormap.apply(on_map, SST_F, alpha=0.85), "RGBA")
    state["time"] = last
    t = datetime.strptime(last, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    lg = colormap.legend("Sea surface temp", "°F", SST_F, position="right",
                         ticks=[30, 40, 50, 60, 70, 80, 90])
    return Update(t.timestamp(), image=img, legend=lg, note=f"CoralTemp {t:%Y-%m-%d} daily, 0.1°")


# ---- ocean-currents surface currents: NOAA RTOFS-Global 1/12° ----------------------------
CUR_MPH = [(0, "#071338"), (0.1, "#0b2a78"), (0.25, "#1049b5"), (0.5, "#1a78ec"), (0.8, "#25b0ff"),
           (1.2, "#5fe2ff"), (1.6, "#b9f55a"), (2.2, "#ffe135"), (3, "#ff8a1c"), (4, "#ee2d2a"), (5, "#ffd0f0")]
FLOW_SCALE = 2.5       # m/s at full encoding range
FLOW_DOWN = 2          # flow field = map grid / 2 (1800 x 1033)
STEP_H = 6


def _rtofs_file(now):
    """(url, run datetime, forecast hour) of the RTOFS file valid nearest now (6-hourly steps)."""
    today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    for run in (today, today - timedelta(days=1)):
        fh = int(round((now - run).total_seconds() / 3600 / STEP_H)) * STEP_H
        url = f"{rtofs.NOMADS}/rtofs.{run:%Y%m%d}/rtofs_glo_2ds_f{fh:03d}_prog.nc"
        if fh <= 72 and rtofs.size_of(url):
            return url, run, fh
    raise RuntimeError("no RTOFS-Global run on NOMADS covers now")


def _flow_field(u, v):
    """PIL RGB flow texture over the map grid (LAYER-API 'flow' encoding)."""
    h, w = proj.H // FLOW_DOWN, proj.W // FLOW_DOWN
    out = []
    for a in (u, v):
        blk = a[:h * FLOW_DOWN, :w * FLOW_DOWN].reshape(h, FLOW_DOWN, w, FLOW_DOWN)
        n = (~np.isnan(blk)).sum(axis=(1, 3))
        out.append(np.where(n > 0, np.nansum(blk, axis=(1, 3)) / np.maximum(n, 1), np.nan))
    ok = ~np.isnan(out[0]) & ~np.isnan(out[1])
    rgb = np.zeros((h, w, 3), np.uint8)
    for c, a in enumerate(out):
        enc = np.round(np.clip(np.nan_to_num(a) / FLOW_SCALE, -1, 1) * 127.5 + 127.5)
        rgb[..., c] = np.where(ok, enc, 128).astype(np.uint8)
    rgb[..., 2] = np.where(ok, 255, 0)
    return Image.fromarray(rgb, "RGB")


def currents(state):
    url, run, fh = _rtofs_file(datetime.now(timezone.utc))
    if state.get("url") == url:
        raise Unchanged(url)
    g = rtofs.grid(url)
    fields, nreq = rtofs.read_fields(url, ["u_velocity", "v_velocity"])
    u = rtofs.to_map(g, fields.pop("u_velocity"))
    v = rtofs.to_map(g, fields.pop("v_velocity"))
    mph = np.hypot(u, v) * MPH
    img = Image.fromarray(colormap.apply(mph, CUR_MPH, alpha=0.85), "RGBA")
    top = float(np.nanpercentile(mph, 99.9))
    del mph
    anim = {"type": "flow", "field": _flow_field(u, v), "scale": FLOW_SCALE}
    del u, v
    state["url"] = url
    lg = colormap.legend("Current speed", "mph", CUR_MPH, position="right", ticks=[0, 0.5, 1, 2, 3, 4, 5])
    return Update((run + timedelta(hours=fh)).timestamp(), image=img, legend=lg, anim=anim,
                  note=f"RTOFS {run:%Y-%m-%d} 00Z +{fh}h ({nreq} range requests), 99.9th pct {top:.1f} mph")


# ---- tide-level tide height: NOAA CO-OPS tide predictions at US water-level stations --
COOPS_STATIONS = "https://api.tidesandcurrents.noaa.gov/mdapi/prod/webapi/stations.json?type=waterlevels"
COOPS_DATA = "https://api.tidesandcurrents.noaa.gov/api/prod/datagetter"
STATIONS_MAX_AGE = 30 * 86400
LABEL_BOX = (40, 14)       # map-grid px a marker plus its text needs; shown stations never share one
MAX_STATIONS = 150
PRED_BACK_H, PRED_RANGE_H = 12, 72
REFETCH_AHEAD_S = 24 * 3600    # refetch a station once its predictions end within a day
BAD_RETRY_S = 7 * 86400
MAX_FETCHES = 150              # per run
FAIL_BACKOFF_S = 1800          # a station whose fetch failed is left alone this long (the others carry on)
STAGE = [(0, "#ffcf33"), (0.5, "#9ad8c4"), (1, "#2e7dff")]


def _read_stations(p):
    st = json.loads(p.read_text())
    if not (isinstance(st, list) and st and isinstance(st[0], dict) and "id" in st[0]):
        raise ValueError("not a station list")
    return st


def _tide_stations():
    """Tidal water-level stations, thinned so no two markers + labels overlap."""
    p = cache_dir("tides") / "stations.json"
    load_cached(p, _read_stations)                                   # drop a zero-length / damaged copy
    if not p.exists() or time.time() - p.stat().st_mtime > STATIONS_MAX_AGE:
        raw = json.loads(net.get(COOPS_STATIONS, timeout=120))["stations"]
        keep = [{"id": s["id"], "name": s["name"], "lat": s["lat"], "lon": s["lng"]}
                for s in raw if s.get("tidal") and not s.get("greatlakes")]
        if not keep:
            raise RuntimeError("CO-OPS station list has no tidal stations")
        write_atomic(p, json.dumps(keep))
    st = sorted(json.loads(p.read_text()), key=lambda s: s["id"])
    x, y = proj.lonlat_to_xy([s["lon"] for s in st], [s["lat"] for s in st])
    picked = []
    for i in range(len(st)):
        if all(abs(x[i] - x[j]) >= LABEL_BOX[0] or abs(y[i] - y[j]) >= LABEL_BOX[1] for j in picked):
            picked.append(i)
    return [st[i] for i in picked[:MAX_STATIONS]]


def _fetch_predictions(sid, now):
    begin = datetime.fromtimestamp(now - PRED_BACK_H * 3600, timezone.utc).replace(minute=0, second=0)
    q = (f"{COOPS_DATA}?product=predictions&application=terracron&station={sid}"
         f"&begin_date={begin:%Y%m%d}%20{begin:%H:%M}&range={PRED_RANGE_H}"
         f"&datum=MLLW&time_zone=gmt&units=english&interval=6&format=json")
    d = net.get_json(q, timeout=60)
    if "predictions" not in d:
        raise ValueError(d.get("error", {}).get("message", "no predictions"))
    t = [datetime.strptime(p["t"], "%Y-%m-%d %H:%M").replace(tzinfo=timezone.utc).timestamp()
         for p in d["predictions"]]
    return {"t0": t[0], "dt": t[1] - t[0], "v": [float(p["v"]) for p in d["predictions"]], "fetched": now}


def _level(pred, t):
    """Predicted level (ft) at unix time t, or None outside the series."""
    f = (t - pred["t0"]) / pred["dt"]
    i = int(f)
    if i < 0 or i + 1 >= len(pred["v"]):
        return None
    return pred["v"][i] + (pred["v"][i + 1] - pred["v"][i]) * (f - i)


def _load_predictions(path):
    """The cached predictions, or {} (fetch them all again) when missing, zero-length or damaged."""
    got = load_cached(path, lambda p: json.loads(p.read_text()))
    return got if isinstance(got, dict) else {}


def tides(state):
    now = time.time()
    path = cache_dir("tides") / "predictions.json"
    if "pred" not in state:
        state["pred"] = _load_predictions(path)
    pred = state["pred"]
    stations = _tide_stations()
    fetched = errors = 0
    failed = state.setdefault("tide_fail", {})       # station id -> when its last fetch failed (memory only)
    why = state.setdefault("tide_why", {})           # station id -> what that failure said
    for s in stations:
        if now - failed.get(s["id"], 0) < FAIL_BACKOFF_S:
            continue
        p = pred.get(s["id"])
        if p and p.get("bad"):
            if now - p["bad"] < BAD_RETRY_S:
                continue
        elif p and p["t0"] + p["dt"] * (len(p["v"]) - 1) - now > REFETCH_AHEAD_S:
            continue
        if fetched >= MAX_FETCHES:
            break
        fetched += 1
        try:
            pred[s["id"]] = _fetch_predictions(s["id"], now)
        except ValueError:                        # station has no predictions (e.g. discontinued)
            pred[s["id"]] = {"bad": now}
        except Exception as ex:                   # this station's trouble: keep what we have, go on with the rest
            errors += 1
            failed[s["id"]] = now
            why[s["id"]] = f"{type(ex).__name__}: {ex}"[:160]
            continue
        time.sleep(0.1)
    if fetched:
        write_atomic(path, json.dumps(pred))
    # stations whose fetch is failing right now (this run's, and those still in their back-off): a
    # per-part failure belongs in status.problems, where the status page shows it, not in the note
    broken = [s for s in stations if now - failed.get(s["id"], 0) < FAIL_BACKOFF_S]
    problems = []
    if broken:
        first = broken[0]
        problems.append(f"tide predictions: {len(broken)} of {len(stations)} stations failing to fetch "
                        f"(first {first['id']} {first['name']}: {why.get(first['id'], 'fetch failed')})")
    pts = []
    for s in stations:
        p = pred.get(s["id"])
        if not p or p.get("bad"):
            continue
        h, before, after = _level(p, now), _level(p, now - 600), _level(p, now + 600)
        window = [x for x in (_level(p, now + k * 1800) for k in range(-26, 27)) if x is not None]
        if None in (h, before, after) or len(window) < 40:
            continue
        lo, hi = min(window), max(window)
        stage = (h - lo) / (hi - lo) if hi > lo else 0.5
        rgba = colormap.apply([stage], STAGE)[0]
        rising = after > before
        pts.append({"lat": s["lat"], "lon": s["lon"], "r": 7, "icon": "arrow", "rot": 0 if rising else 180,
                    "color": "#%02x%02x%02x" % tuple(int(c) for c in rgba[:3]), "stroke": "#10202a",
                    "text": f"{h:.1f} ft", "name": s["name"], "t": now})
    if not pts:
        raise RuntimeError(f"no tide predictions available ({len(broken)} stations failing to fetch)")
    lg = colormap.legend("Tide", "", STAGE, position="right", ticks=[0, 1],
                         note="feet above MLLW; arrow up = rising, down = falling")
    lg["labels"] = {"0": "Low", "1": "High"}
    return Update(now, points=pts, legend=lg, problems=problems,
                  note=f"{len(pts)} stations, {fetched} prediction fetches")


LAYERS = [
    Layer("wave-height", "Significant wave height", "Oceans", 3600, "NOAA GFS-Wave (WAVEWATCH III)", order=21, opacity=0.8,
          run=wave_height, check=600, latency=0),
    Layer("tide-level", "Predicted tide level", "Oceans", 600, "NOAA CO-OPS tide predictions", order=62, opacity=1.0,
          run=tides, check=600),
    Layer("ocean-currents", "Ocean current flow", "Oceans", 21600, "NOAA RTOFS-Global (NOMADS)", order=22, opacity=0.85,
          run=currents, check=1800, latency=10800, heavy=True),
    Layer("sea-surface-temp", "Sea-surface temperature", "Oceans", 86400, "NOAA Coral Reef Watch CoralTemp (PacIOOS ERDDAP)", order=23,
          opacity=0.8, run=sea_temp, check=3600, latency=86400, heavy=True),
]
