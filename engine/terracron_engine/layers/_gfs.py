"""Shared NOAA GFS 0.25° access for the GFS layers (NOAA Open Data on AWS).

pick_run() finds the newest cycle whose forecast hour closest to "now" is
already uploaded. fields() pulls only the GRIB2 messages it is asked for, via
the .idx byte offsets (adjacent messages in one ranged GET), decodes them with
pygrib and caches each one on disk per (cycle, forecast hour, field), so the
several layers that update in the same hour never download a message twice.
Cached grids are 721 x 1440 float32, north up (90N..90S), 0..359.75E.
"""
import threading
import time
from collections import namedtuple
from datetime import datetime, timedelta, timezone

import numpy as np
import pygrib

from .. import net, proj
from ..layer import Unchanged, cache_dir, load_cached, write_atomic

BUCKET = "https://noaa-gfs-bdp-pds.s3.amazonaws.com"
LON0, DLON, LAT0, DLAT = 0.0, 0.25, 90.0, -0.25
NY, NX = 721, 1440
KEEP_S = 3600                # other runs' cached fields older than this are pruned
RUN_MEMO_S = 120             # layers checking within this window share one run lookup

FIELDS = {                   # name -> .idx match (the instantaneous message is preferred)
    "tcdc": ":TCDC:entire atmosphere:",
    "prate": ":PRATE:surface:",
    "prmsl": ":PRMSL:mean sea level:",
    "hgt": ":HGT:surface:",
    "tmp2m": ":TMP:2 m above ground:",
    "rh2m": ":RH:2 m above ground:",
    "vis": ":VIS:surface:",
    "u10": ":UGRD:10 m above ground:",
    "v10": ":VGRD:10 m above ground:",
    "u250": ":UGRD:250 mb:",
    "v250": ":VGRD:250 mb:",
}

_lock = threading.Lock()
_memo = {"t": 0.0, "run": None}


class Run(namedtuple("Run", "base cycle fh")):
    @property
    def key(self):
        return f"{self.cycle:%Y%m%d%H}_f{self.fh:03d}"

    @property
    def valid(self):
        return (self.cycle + timedelta(hours=self.fh)).timestamp()

    @property
    def label(self):
        return f"GFS {self.cycle:%Y-%m-%d %H}Z +{self.fh}h"


def atmos_url(cyc, fh):
    """the GFS atmosphere file (pgrb2) of one cycle and forecast hour; its .idx is the index"""
    return f"{BUCKET}/gfs.{cyc:%Y%m%d}/{cyc:%H}/atmos/gfs.t{cyc:%H}z.pgrb2.0p25.f{fh:03d}"


def find_cycle(now, url_of, what):
    """(url, cycle, forecast hour) of the newest cycle at or before now whose forecast hour nearest now
    is already uploaded (its url_of(cycle, fh) + '.idx' exists). Four cycles back at most; `what` names
    the product in the RuntimeError."""
    cyc = now.replace(minute=0, second=0, microsecond=0, hour=now.hour - now.hour % 6)
    for _ in range(4):
        fh = int(round((now - cyc).total_seconds() / 3600))
        if 0 <= fh <= 120:
            url = url_of(cyc, fh)
            if net.exists(url + ".idx"):
                return url, cyc, fh
        cyc -= timedelta(hours=6)
    raise RuntimeError(f"no {what} cycle with a current forecast hour found")


def pick_run(now=None):
    """The newest GFS file whose forecast hour is nearest to now."""
    with _lock:
        if now is None and _memo["run"] and time.time() - _memo["t"] < RUN_MEMO_S:
            return _memo["run"]
        t = now or datetime.now(timezone.utc)
        base, cyc, fh = find_cycle(t, atmos_url, "GFS")
        run = Run(base, cyc, fh)
        if now is None:
            _memo.update(t=time.time(), run=run)
        return run


def update(state, render):
    """render(run) for the current GFS run, or Unchanged if this layer already
    published it. The run is only remembered once render succeeds."""
    run = pick_run()
    if state.get("key") == run.key:
        raise Unchanged(run.key)
    up = render(run)
    state["key"] = run.key
    return up


def _index(run, d):
    p = d / f"{run.key}.idx"
    got = load_cached(p, _read_index)                # None for a zero-length / damaged copy (then dropped)
    if got is None:
        write_atomic(p, net.get(run.base + ".idx", timeout=30, max_bytes=net.SMALL))
        got = _read_index(p)
    return got


def _read_index(p):
    lines = p.read_text().splitlines()
    if not lines or not all(l.count(":") >= 2 for l in lines):
        raise ValueError("empty or damaged GFS index")
    return [int(l.split(":")[1]) for l in lines], lines


def _pick(lines, match):
    hits = [i for i, l in enumerate(lines) if match in l]
    inst = [i for i in hits if " ave " not in lines[i] and " acc " not in lines[i]]
    if not hits:
        raise RuntimeError(f"{match} not in the GFS index")
    return (inst or hits)[0]


def _decode(msg):
    grb = pygrib.fromstring(msg)
    if (grb.Nj, grb.Ni) != (NY, NX):
        raise RuntimeError(f"unexpected GFS grid {grb.Nj}x{grb.Ni}")
    v = np.ma.filled(grb.values, np.nan).astype(np.float32)
    if float(grb.latitudeOfFirstGridPointInDegrees) < 0:
        v = v[::-1]
    return v


def fields(run, *names):
    """{name: 721 x 1440 float32} for the given FIELDS names of this run."""
    d = cache_dir("gfs")
    out, want = {}, []
    with _lock:
        for n in names:
            v = load_cached(d / f"{run.key}_{n}.npy", np.load)    # a zero-length / damaged field is fetched again
            if v is not None:
                out[n] = v
            else:
                want.append(n)
        if want:
            offsets, lines = _index(run, d)
            idx = sorted((_pick(lines, FIELDS[n]), n) for n in want)
            groups = []                                  # runs of adjacent messages -> one GET
            for i, n in idx:
                if groups and groups[-1][-1][0] + 1 == i:
                    groups[-1].append((i, n))
                else:
                    groups.append([(i, n)])
            for g in groups:
                first = offsets[g[0][0]]
                last = offsets[g[-1][0] + 1] - 1 if g[-1][0] + 1 < len(offsets) else None
                blob = net.get(run.base, timeout=120, byte_range=(first, last))
                for i, n in g:
                    a = offsets[i] - first
                    b = offsets[i + 1] - first if i + 1 < len(offsets) else len(blob)
                    v = _decode(blob[a:b])
                    write_atomic(d / f"{run.key}_{n}.npy", write=lambda tmp: np.save(tmp, v))
                    out[n] = v
            _prune(d, run)
    return out


def _prune(d, run):
    cutoff = time.time() - KEEP_S
    for p in d.iterdir():
        if not p.name.startswith(run.key) and p.stat().st_mtime < cutoff:
            p.unlink(missing_ok=True)


def to_map(grid):
    """A cached GFS grid resampled onto the map grid (float32 H x W)."""
    return proj.from_latlon_grid(grid, LON0, DLON, lat0=LAT0, dlat=DLAT)


def speed(u, v):
    return np.hypot(u, v).astype(np.float32)


MS_TO_MPH = 2.236936
