"""Fetchers shared by the air-quality layers (air_quality.py).

Gridded: NASA GMAO GEOS-CF v2 near-real-time forecast (GEOS + GEOS-Chem with
assimilation, 0.25°, hourly means, one run a day at 09Z published ~16Z with
120 h ahead). The surface "aqc" file for the current hour carries CO, NO2, O3,
SO2 (mol/mol), PM2.5 and PM10 (µg/m³ at RH 35 %) in one ~6.5 MB netCDF-4.
Ammonia is only in the 61 MB "chm" file, so it is pulled as a 0.5° OPeNDAP
subset (~1 MB) from the NCCS GrADS Data Server instead.

Cities: CAMS forecasts via the Open-Meteo Air Quality API (free for
non-commercial use): one request for all cities returns 48 hourly values, so it
is refetched only every 6 h (150 locations x 4 = 600 calls/day of the 10 000 allowed).

Open-ocean fade: Natural Earth 1:50m land (public domain), downloaded once a
month, rasterised to a weight that is 1 over land and up to ~1.5° offshore and
fades to OCEAN_FLOOR further out (storm sea spray there is not anyone's air).
"""
import json
import re
import threading
import time
from datetime import datetime, timedelta, timezone

import h5py
import numpy as np
from PIL import Image, ImageDraw, ImageFilter

from .. import net, proj
from ..layer import cache_dir, load_cached, write_atomic
from ._air_cities import CITIES

PORTAL = "https://portal.nccs.nasa.gov/datashare/gmao/geos-cf/v2"
AQC_CTL = PORTAL + "/opendap/fcst/aqc_tavg_1hr_glo_L1440x721_slv.latest"
AQC_FILE = "GEOS.cf.fcst.aqc_tavg_1hr_glo_L1440x721_slv.{run:%Y%m%d_%H}z%2B{valid:%Y%m%d_%H%M}z.R0.nc4"
GDS_CHM = "https://opendap.nccs.nasa.gov/dods/gmao/geos-cf/v2/fcst/chm_tavg_1hr_glo_L1440x721_slv.latest.dods"
FCST_HOURS = 120
CTL_REUSE = 1800
# netCDF variable -> (our name, factor to display units)
AQC_VARS = {"CO": ("co", 1e6), "NO2": ("no2", 1e9), "O3": ("o3", 1e9), "SO2": ("so2", 1e9),
            "PM25_RH35": ("pm2_5", 1.0), "PM10_RH35": ("pm10", 1.0)}

OPEN_METEO = "https://air-quality-api.open-meteo.com/v1/air-quality"
OM_VARS = ["us_aqi", "pm2_5", "pm10", "ozone", "nitrogen_dioxide", "sulphur_dioxide", "carbon_monoxide"]
OM_REFETCH = 6 * 3600
OM_RETRY = 1800                 # after a failed refetch, keep the cached hours this long before trying again

LAND = "https://raw.githubusercontent.com/nvkelso/natural-earth-vector/master/geojson/ne_50m_land.geojson"
LAND_MAX_AGE = 30 * 86400
OCEAN_FLOOR = 0.35

_grid_lock = threading.Lock()
_city_lock = threading.Lock()
_land_lock = threading.Lock()
_cities_mem = {}
_ctl_mem = {}
MONTHS = ["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"]


def _run_from_ctl():
    """(run datetime, first valid time) of the newest GEOS-CF v2 forecast.
    A new run appears once a day, so the answer is reused for CTL_REUSE seconds."""
    hit = _ctl_mem.get("v")
    if hit and time.time() - hit[0] < CTL_REUSE:
        return hit[1]
    ctl = net.get(AQC_CTL, timeout=60, max_bytes=net.SMALL).decode()
    run = re.search(r"\.(\d{8}_\d{2})z\+", ctl)
    tdef = re.search(r"TDEF\s+\d+\s+LINEAR\s+(\d\d):(\d\d)Z(\d\d)([A-Za-z]{3})(\d{4})", ctl)
    if not run or not tdef:
        raise RuntimeError("GEOS-CF .latest descriptor not understood")
    rdt = datetime.strptime(run.group(1), "%Y%m%d_%H").replace(tzinfo=timezone.utc)
    hh, mm, dd, mon, yy = tdef.groups()
    t0 = datetime(int(yy), MONTHS.index(mon.upper()) + 1, int(dd), int(hh), int(mm), tzinfo=timezone.utc)
    _ctl_mem["v"] = (time.time(), (rdt, t0))
    return rdt, t0


def current_valid(now=None):
    """Centre of the hour-mean GEOS-CF slot that contains `now`."""
    now = now or datetime.now(timezone.utc)
    return now.replace(minute=30, second=0, microsecond=0)


def _read_aqc(path):
    grids = {}
    with h5py.File(path, "r") as f:
        for var, (name, factor) in AQC_VARS.items():
            a = f[var][0, 0].astype(np.float32)
            a[a > 1e14] = np.nan
            a *= factor
            grids[name] = a
        return grids, f["lat"][:2], f["lon"][:2]


def geoscf_grids():
    """Current-hour GEOS-CF surface fields.

    Returns (grids, valid, key, run): grids = {name: float32 [721 x 1440]} in
    display units (ppm CO; ppb NO2, O3, SO2; µg/m³ PM), row 0 = 90°S,
    column 0 = 180°W, 0.25° spacing. The file is cached, so the two layers
    that use it download it once an hour between them."""
    valid = current_valid()
    with _grid_lock:
        run, t0 = _run_from_ctl()
        d = cache_dir("geos_cf")
        path, keyfile = d / "aqc.nc4", d / "aqc.key"
        last_err = None
        for r, first in ((run, t0), (run - timedelta(days=1), t0 - timedelta(days=1))):
            step = (valid - first).total_seconds() / 3600
            if not 0 <= step < FCST_HOURS:
                continue
            url = f"{PORTAL}/fcst/Y{r:%Y}/M{r:%m}/D{r:%d}/" + AQC_FILE.format(run=r, valid=valid)
            if path.exists() and keyfile.exists() and keyfile.read_text() == url:
                got = load_cached(path, _read_aqc, keyfile)   # None for a zero-length / damaged copy (both dropped)
                if got is not None:
                    break
            try:
                data = net.get(url, timeout=300, deadline=1800)
            except RuntimeError as ex:          # e.g. a run still being copied: use the day before
                last_err = ex
                continue
            write_atomic(path, data)
            del data
            write_atomic(keyfile, url)
            got = _read_aqc(path)
            break
        else:
            raise RuntimeError(f"no GEOS-CF file for {valid:%Y-%m-%d %H:%M}Z ({last_err})")
        grids, lat, lon = got
    if not (lat[0] == -90 and lon[0] == -180 and abs(lat[1] - lat[0] - 0.25) < 1e-6):
        raise RuntimeError(f"unexpected GEOS-CF grid lat {lat} lon {lon}")
    return grids, valid, url.rsplit("/", 1)[1], r


def _xdr_array(buf, p, dtype):
    n = int(np.frombuffer(buf, ">u4", 1, p)[0])
    size = np.dtype(dtype).itemsize
    return np.frombuffer(buf, dtype, n, p + 8), p + 8 + n * size


def geoscf_nh3(valid, run_t0=None):
    """Ammonia (ppb) for the `valid` hour as a 0.5° grid [361 x 720] from 90°S /
    180°W, via an OPeNDAP binary subset of the GEOS-CF chm collection."""
    if run_t0 is None:
        run_t0 = _run_from_ctl()[1]
    i = int(round((valid - run_t0).total_seconds() / 3600))
    if not 0 <= i < FCST_HOURS:
        raise RuntimeError(f"NH3 slot {i} outside the forecast")
    url = f"{GDS_CHM}?nh3%5B{i}%5D%5B0%5D%5B0:2:720%5D%5B0:2:1439%5D"
    for attempt in range(2):                  # the GDS proxy answers 502 now and then
        try:
            buf = net.get(url, timeout=120)
            break
        except RuntimeError:
            if attempt:
                raise
            time.sleep(5)
    p = buf.index(b"\nData:\n") + 7
    a, p = _xdr_array(buf, p, ">f4")
    t, p = _xdr_array(buf, p, ">f8")
    # GrADS "days since 1-1-1" runs two days ahead of the proleptic Gregorian calendar
    got = datetime(1, 1, 1, tzinfo=timezone.utc) + timedelta(days=float(t[0]) - 2)
    if abs((got - valid).total_seconds()) > 120:
        raise RuntimeError(f"NH3 slot is {got:%Y-%m-%d %H:%M}Z, wanted {valid:%H:%M}Z")
    a = a.astype(np.float32).reshape(361, 720)
    a[a > 1e14] = np.nan
    return a * 1e9


def cities():
    """Hourly CAMS forecast for every city: {"fetched", "time": [unix], "cities": [[name, cc, lat, lon, {var: [..]}]]}.

    Refetched every 6 h (or when the cached hours no longer cover now); a
    failed refetch keeps using the cached forecast while it still covers now."""
    with _city_lock:
        now = time.time()
        c = _cities_mem.get("c")
        if c is None:
            p = cache_dir("air") / "cities.json"
            if p.exists():
                try:
                    c = json.loads(p.read_text())
                except ValueError:
                    c = None
            if c and ([x[0] for x in c["cities"]] != [x[0] for x in CITIES]
                      or not set(OM_VARS) <= set(c["cities"][0][4])):
                c = None                                   # cached for another city list / variable set
        covered = c is not None and c["time"] and c["time"][0] <= now <= c["time"][-1] + 1800
        stale = c is None or now - c["fetched"] > OM_REFETCH
        if not covered or (stale and now - _cities_mem.get("tried", 0) > OM_RETRY):
            _cities_mem["tried"] = now
            try:
                c = _fetch_cities()
                _cities_mem.pop("error", None)
            except Exception as ex:
                if not covered:
                    raise
                # the cached hours still cover now, so the layer keeps working, but it is on a forecast it
                # could not renew: cities_problem() hands that to the layer for status.problems
                _cities_mem["error"] = (f"Open-Meteo city forecast refresh failed ({type(ex).__name__}: {ex}); "
                                        f"showing the forecast fetched {time.strftime('%Y-%m-%d %H:%MZ', time.gmtime(c['fetched']))}")
        _cities_mem["c"] = c
        return c


def cities_problem():
    """Why the cached city forecast could not be renewed, or None."""
    with _city_lock:
        return _cities_mem.get("error")


def _fetch_cities():
    q = (f"latitude={','.join(f'{c[2]:.2f}' for c in CITIES)}"
         f"&longitude={','.join(f'{c[3]:.2f}' for c in CITIES)}"
         f"&hourly={','.join(OM_VARS)}&forecast_days=2&timezone=GMT&timeformat=unixtime")
    res = net.get_json(f"{OPEN_METEO}?{q}", timeout=120)
    if isinstance(res, dict):
        res = [res]
    if len(res) != len(CITIES):
        raise RuntimeError(f"Open-Meteo returned {len(res)} locations for {len(CITIES)} cities")
    times = res[0]["hourly"]["time"]
    out = {"fetched": time.time(), "time": times, "cities": []}
    for (name, cc, lat, lon), r in zip(CITIES, res):
        h = r["hourly"]
        if h["time"] != times:
            raise RuntimeError("Open-Meteo locations disagree on the hours")
        out["cities"].append([name, cc, lat, lon, {v: h[v] for v in OM_VARS}])
    p = cache_dir("air") / "cities.json"
    write_atomic(p, json.dumps(out, separators=(",", ":")))
    return out


def coast_weight():
    """uint8 [proj.H x proj.W]: 255 over land and up to ~1.5° offshore, easing down
    to OCEAN_FLOOR * 255 by ~4° out. None if the land outline was never fetched."""
    d = cache_dir("static")
    land, out = d / "ne_50m_land.geojson", d / "air_coast_weight.png"
    with _land_lock:
        if not land.exists() or time.time() - land.stat().st_mtime > LAND_MAX_AGE:
            try:
                data = net.get(LAND, timeout=120)
                json.loads(data)
                write_atomic(land, data)
            except Exception:
                if not land.exists():
                    return None                   # draw unfaded until the outline arrives
        if out.exists() and out.stat().st_mtime >= land.stat().st_mtime:
            return np.asarray(Image.open(out))
        im = Image.new("L", (1440, 720), 0)       # 0.25° cells, row 0 = 90°N, column 0 = 180°W
        dr = ImageDraw.Draw(im)
        for feat in json.loads(land.read_text())["features"]:
            g = feat["geometry"]
            for poly in (g["coordinates"] if g["type"] == "MultiPolygon" else [g["coordinates"]]):
                for k, ring in enumerate(poly):
                    dr.polygon([((lon + 180) * 4, (90 - lat) * 4) for lon, lat in ring], fill=0 if k else 255)
        land_f = np.asarray(im, dtype=np.float32) / 255
        near = np.asarray(im.filter(ImageFilter.GaussianBlur(6)), dtype=np.float32) / 255   # land share within ~1.5°
        w = OCEAN_FLOOR + (1 - OCEAN_FLOOR) * np.maximum(land_f, np.clip(near * 6, 0, 1))
        on_map = proj.from_latlon_grid(w, -179.875, 0.25, lat0=89.875, dlat=-0.25)
        w8 = np.clip(np.nan_to_num(on_map, nan=1.0) * 255 + 0.5, 0, 255).astype(np.uint8)
        write_atomic(out, write=Image.fromarray(w8, "L").save)
        return w8
