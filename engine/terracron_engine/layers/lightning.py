"""Lightning from the GOES-19 (East) and GOES-18 (West) Geostationary Lightning
Mappers: Level-2 LCFA files on NOAA Open Data (AWS buckets noaa-goes19 /
noaa-goes18, GLM-L2-LCFA/YYYY/DDD/HH/, one netCDF4 file per 20 s, ~0.2-0.5 MB).

One shared flash store feeds both layers: each run lists the new files, fetches
each one exactly once, keeps flash lat/lon/time and drops the file. The store
(the last 30 minutes of flashes + the names of the files already read) is
saved to disk, so a restart never re-downloads a file. Where the two
satellites' views overlap, a flash is kept only from the satellite whose
sub-point is nearer in longitude, so it is not drawn twice.

Coverage is the GLM field of view: the Americas, the Atlantic and the eastern
Pacific (about 52°N..52°S, 165°E..10°W). Nothing over Europe, Africa or Asia.
"""
import io
import json
import re
import threading
import time
from calendar import timegm
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import h5py
import numpy as np
from PIL import Image

from .. import colormap, net, proj
from ..layer import JSONAsset, Layer, Unchanged, Update, cache_dir, write_atomic

SATS = {"G19": "https://noaa-goes19.s3.amazonaws.com", "G18": "https://noaa-goes18.s3.amazonaws.com"}
PREFIX = "GLM-L2-LCFA"
KEEP_S = 1800                 # rolling window held in the store (lightning-flashes shows all of it)
ANIM_WINDOW_S = 900           # lightning-loop animates the last 15 minutes
ANIM_CAP = 20000
MIN_REFRESH_S = 60            # lightning-flashes and lightning-loop run back to back: the second reuses the first's fetch
FETCH_WORKERS = 4
COVERAGE = "GOES GLM sees the Americas, Atlantic and E Pacific only"
CREDIT = "NOAA GOES-19/18 GLM (Americas, Atlantic, E Pacific only)"

_lock = threading.Lock()
_store = {"loaded": False, "refreshed": 0.0}
_TIME_RE = re.compile(r"_s(\d{4})(\d{3})(\d{2})(\d{2})(\d{2})(\d)_e(\d{4})(\d{3})(\d{2})(\d{2})(\d{2})(\d)_")


def _key_times(key):
    """(start, end) unix s from an LCFA file name."""
    m = _TIME_RE.search(key)
    if not m:
        return None
    g = [int(v) for v in m.groups()]
    s = timegm((g[0], 1, 1, g[2], g[3], g[4])) + (g[1] - 1) * 86400 + g[5] / 10
    e = timegm((g[6], 1, 1, g[8], g[9], g[10])) + (g[7] - 1) * 86400 + g[11] / 10
    return s, e


def _empty():
    return {"lat": np.zeros(0, np.float32), "lon": np.zeros(0, np.float32),
            "t": np.zeros(0, np.float64), "sat": np.zeros(0, np.int8)}


def _load_disk():
    d = cache_dir("glm")
    _store.update(flashes=_empty(), done=set(), sub={}, newest={})
    try:
        meta = json.loads((d / "store.json").read_text())
        with np.load(d / "flashes.npz") as z:
            fl = {k: z[k] for k in ("lat", "lon", "t", "sat")}
        _store.update(flashes=fl, done=set(meta["done"]), sub=meta["sub"], newest=meta["newest"])
    except Exception:          # first run or damaged cache (an empty .npz is an EOFError): start empty
        _store.update(flashes=_empty(), done=set(), sub={}, newest={})
    _store["loaded"] = True


def _save_disk():
    d = cache_dir("glm")
    fl = _store["flashes"]
    write_atomic(d / "flashes.npz", write=lambda tmp: np.savez(tmp, **fl))
    meta = {"done": sorted(_store["done"]), "sub": _store["sub"], "newest": _store["newest"]}
    write_atomic(d / "store.json", json.dumps(meta))


def _list_new(sat, since, done):
    """Keys of `sat` whose 20 s window ends after `since` and that are not in `done`
    (an hour prefix holds 180 files, well under one 1000-key listing page)."""
    keys = []
    hour = datetime.fromtimestamp(since, timezone.utc).replace(minute=0, second=0, microsecond=0)
    now = datetime.now(timezone.utc)
    while hour <= now:
        xml = net.get(f"{SATS[sat]}/?list-type=2&prefix={PREFIX}/{hour:%Y/%j/%H}/", timeout=30, max_bytes=net.SMALL).decode()
        keys += re.findall(r"<Key>([^<]+)</Key>", xml)
        hour += timedelta(hours=1)
    return [k for k in keys if k not in done and (_key_times(k) or (0, 0))[1] >= since]


def _scaled(ds):
    """Apply _Unsigned / scale_factor / add_offset of a packed netCDF variable."""
    raw = ds[()]
    if ds.attrs.get("_Unsigned", b"") in (b"true", "true") and raw.dtype.kind == "i":
        raw = raw.view(raw.dtype.str.replace("i", "u"))
    v = raw.astype(np.float64)
    if "scale_factor" in ds.attrs:
        v = v * float(np.ravel(ds.attrs["scale_factor"])[0])
    if "add_offset" in ds.attrs:
        v = v + float(np.ravel(ds.attrs["add_offset"])[0])
    return v


def _read_file(sat, key):
    """(lat, lon, t, subpoint lon) of every flash in one LCFA file."""
    body = net.get(f"{SATS[sat]}/{key}", timeout=60, max_bytes=net.MEDIUM)
    with h5py.File(io.BytesIO(body), "r") as f:
        lat = f["flash_lat"][()].astype(np.float32)
        lon = f["flash_lon"][()].astype(np.float32)
        off = f["flash_time_offset_of_first_event"]
        units = off.attrs["units"]
        units = units.decode() if isinstance(units, bytes) else str(units)
        m = re.search(r"since (\d{4}-\d{2}-\d{2})[ T](\d{2}:\d{2}:\d{2}(?:\.\d+)?)", units)
        if not m:
            raise RuntimeError(f"{key}: unexpected time units {units!r}")
        base = datetime.fromisoformat(f"{m.group(1)}T{m.group(2)}").replace(tzinfo=timezone.utc).timestamp()
        t = base + _scaled(off)
        sub = float(f["nominal_satellite_subpoint_lon"][()])
    return lat, lon, t, sub


def refresh():
    """Bring the shared flash store up to date (at most once a minute); return it."""
    with _lock:
        if not _store["loaded"]:
            _load_disk()
        now = time.time()
        if now - _store["refreshed"] < MIN_REFRESH_S:
            if _store.get("fail"):                  # the second layer must see the outage too
                raise RuntimeError(_store["fail"])
            return _store
        since = now - KEEP_S
        fl = _store["flashes"]
        keep = fl["t"] >= since
        parts = [{k: v[keep] for k, v in fl.items()}]
        done = {k for k in _store["done"] if (_key_times(k) or (0, 0))[1] >= since - 60}
        jobs, errors, fetched = [], [], 0
        for code, sat in enumerate(SATS):
            try:
                jobs += [(code, sat, k) for k in _list_new(sat, since, done)]
            except Exception as ex:        # one satellite's outage must not blank the other
                errors.append(f"{sat} list: {ex}")
        with ThreadPoolExecutor(FETCH_WORKERS) as ex:
            futs = [(code, sat, k, ex.submit(_read_file, sat, k)) for code, sat, k in jobs]
            for code, sat, k, fut in futs:
                try:
                    lat, lon, t, sub = fut.result()
                except Exception as e:     # retried next run (not marked done)
                    errors.append(f"{k.rsplit('/', 1)[-1]}: {e}")
                    continue
                parts.append({"lat": lat, "lon": lon, "t": t, "sat": np.full(len(lat), code, np.int8)})
                done.add(k)
                fetched += 1
                if -360 <= sub <= 360:
                    _store["sub"][sat] = sub
                _store["newest"][sat] = max(_store["newest"].get(sat, 0.0), _key_times(k)[1])
        merged = {k: np.concatenate([p[k] for p in parts]) for k in ("lat", "lon", "t", "sat")}
        order = np.argsort(merged["t"], kind="stable")
        _store["flashes"] = {k: v[order] for k, v in merged.items()}
        _store["done"] = done
        _store["refreshed"] = now
        _store["fetched"] = fetched
        _store["errors"] = errors
        _save_disk()
        # errors and not one file fetched: an outage. The store's newest time stops moving,
        # so without this both layers would answer "unchanged" and clear their error.
        _store["fail"] = ("GLM fetch failed: " + "; ".join(errors[:3])) if errors and not fetched else None
        if not _store["newest"]:
            raise RuntimeError("no GLM data yet: " + "; ".join(errors[:3]))
        if _store["fail"]:
            raise RuntimeError(_store["fail"])
        return _store


def _visible(st, window):
    """Flashes of the last `window` s, each seen by only the nearer satellite."""
    fl = st["flashes"]
    newest = max(st["newest"].values())
    m = fl["t"] >= newest - window
    lat, lon, t, sat = fl["lat"][m], fl["lon"][m], fl["t"][m], fl["sat"][m]
    names = list(SATS)
    live = [names.index(s) for s in names if st["newest"].get(s, 0) >= newest - 600 and s in st["sub"]]
    if len(live) == 2:                               # both reporting: split the overlap
        subs = np.array([st["sub"][n] for n in names], dtype=np.float32)
        own = np.abs((lon - subs[sat] + 180) % 360 - 180)
        other = np.abs((lon - subs[1 - sat] + 180) % 360 - 180)
        k = own <= other
        lat, lon, t, sat = lat[k], lon[k], t[k], sat[k]
    ok = np.isfinite(lat) & np.isfinite(lon) & np.isfinite(t)
    return lat[ok], lon[ok], t[ok], newest


def _status(st, n, window):
    ages = ", ".join(f"{s} {time.strftime('%H:%M:%SZ', time.gmtime(v))}" for s, v in sorted(st["newest"].items()))
    return f"{n} flashes in {window // 60} min; newest file {ages}; {st.get('fetched', 0)} files fetched"


def _problems(st, keep=3):
    """What failed in the last refresh (a satellite's file list, single files): each one a line for
    status.problems, so the status page flags the layer instead of the failure sitting in the note."""
    errs = list(st.get("errors") or [])
    out = [f"GLM: {e}" for e in errs[:keep]]
    if len(errs) > keep:
        out.append(f"GLM: {len(errs) - keep} more fetch errors")
    return out


# ---- lightning-flashes: static image of the last 30 minutes -----------------------------
# freshness f = 1 (just now) .. 0 (30 min ago): white -> yellow -> orange -> dim red
AGE_STOPS = [(0.0, "#6e2a2a70"), (0.33, "#c8401ca0"), (0.67, "#ff9f1cd8"), (0.9, "#ffe45cf5"), (1.0, "#fffbe6ff")]
DOT_R = 2.0


def _dot_kernel(r):
    k = int(np.ceil(r))
    dy, dx = np.mgrid[-k:k + 1, -k:k + 1]
    w = np.clip(r - np.hypot(dy, dx), 0, 1).astype(np.float32)      # 1 inside, soft 1 px edge
    m = w > 0
    return dy[m], dx[m], w[m]


def render_strikes(lat, lon, t, now, window=KEEP_S):
    """Colour each flash by its age against `now` (the wall clock), not against the
    newest flash: during an outage the newest one would otherwise stay "just now"."""
    x, y = proj.lonlat_to_xy(lon, lat)
    xi, yi = np.round(x - 0.5).astype(np.int64), np.round(y - 0.5).astype(np.int64)
    f = np.clip(1 - (now - t) / window, 0, 1).astype(np.float32)
    fresh = np.zeros(proj.H * proj.W, np.float32)
    cover = np.zeros(proj.H * proj.W, np.float32)
    for dy, dx, w in zip(*_dot_kernel(DOT_R)):
        yy, xx = yi + dy, (xi + dx) % proj.W
        ok = (yy >= 0) & (yy < proj.H)
        idx = yy[ok] * proj.W + xx[ok]
        np.maximum.at(fresh, idx, f[ok])
        np.maximum.at(cover, idx, w)
    nz = np.nonzero(cover)[0]
    rgba = np.zeros((proj.H * proj.W, 4), np.uint8)
    col = colormap.apply(fresh[nz], AGE_STOPS)
    col[:, 3] = (col[:, 3] * cover[nz]).astype(np.uint8)
    rgba[nz] = col
    return Image.fromarray(rgba.reshape(proj.H, proj.W, 4), "RGBA")


def strikes(state):
    st = refresh()
    lat, lon, t, newest = _visible(st, KEEP_S)
    problems = _problems(st)
    if state.get("newest") == (newest, tuple(problems)):      # a changed problem list is a change to publish
        raise Unchanged(newest)
    img = render_strikes(lat, lon, t, time.time())
    state["newest"] = (newest, tuple(problems))
    lg = {"kind": "swatches", "title": "Lightning (GOES GLM)", "position": "left", "note": COVERAGE,
          "items": [["< 3 min ago", "#fffbe6"], ["3-10 min", "#ffe45c"], ["10-20 min", "#ff9f1c"],
                    ["20-30 min", "#c8401c"]]}
    return Update(newest, image=img, legend=lg, note=_status(st, len(t), KEEP_S), problems=problems)


# ---- lightning-loop: strike animation, last 15 minutes -------------------------------
def animation(state):
    st = refresh()
    lat, lon, t, newest = _visible(st, ANIM_WINDOW_S)
    problems = _problems(st)
    if state.get("newest") == (newest, tuple(problems)):
        raise Unchanged(newest)
    n = len(t)
    if n > ANIM_CAP:                     # thin evenly through time, so the whole window stays represented
        pick = np.linspace(0, n - 1, ANIM_CAP).astype(np.int64)
        lat, lon, t = lat[pick], lon[pick], t[pick]
    pts = [{"lat": round(float(a), 2), "lon": round(float(b), 2), "t": int(c)}     # GLM pixels are ~8 km
           for a, b, c in zip(lat, lon, t)]
    state["newest"] = (newest, tuple(problems))
    lg = {"kind": "swatches", "title": "Lightning flashes, last 15 min", "position": "left", "note": COVERAGE,
          "items": [["Flash (GOES GLM)", "#fffbe6"]]}
    anim = {"type": "strikes", "points": JSONAsset(pts), "window_s": ANIM_WINDOW_S, "t_end": newest}
    note = _status(st, n, ANIM_WINDOW_S) + (f"; thinned to {ANIM_CAP}" if n > ANIM_CAP else "")
    return Update(newest, anim=anim, legend=lg, note=note, problems=problems)


LAYERS = [
    Layer("lightning-flashes", "Recent lightning flashes", "Weather", 120, CREDIT, order=72, opacity=1.0, run=strikes,
          check=120, latency=60),
    Layer("lightning-loop", "Lightning flashes (loop)", "Weather", 120, CREDIT, order=73, opacity=1.0, run=animation,
          check=120, latency=60),
]
