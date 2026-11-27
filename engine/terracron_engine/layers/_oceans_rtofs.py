"""NOAA RTOFS-Global (HYCOM, 1/12°) surface currents from NOMADS, read with
HTTP range requests: only the HDF5 metadata and the u/v chunks of one 2-D
prognostic file are transferred (~70 MB of ~155 MB, in about ten requests).

The model grid is 4500 x 3298 tripolar. Rows south of ~47N are a regular
Mercator grid (lon = 74.16E + 0.08 j, one latitude per row) and go through
proj.from_latlon_grid; north of that is the bipolar Arctic patch, mapped onto
the map grid through a nearest-cell lookup built once from the model's own
Latitude/Longitude arrays and cached. u/v in the file are already eastward /
northward everywhere, including the rotated Arctic patch (checked: flow along
coasts stays tangent to them at every grid angle only without rotating it).
"""
import io
import threading
import urllib.error
import urllib.request

import h5py
import numpy as np

from .. import net, proj
from ..layer import cache_dir, load_cached, write_atomic

NOMADS = "https://nomads.ncep.noaa.gov/pub/data/nccf/com/rtofs/prod"
BLOCK = 1 << 20
NX = 4500
_grid = None
_grid_lock = threading.Lock()


def size_of(url):
    """Content-Length of `url` (HEAD), or None when it does not exist."""
    req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": net.user_agent()})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return int(r.headers["Content-Length"])
    except urllib.error.HTTPError:
        return None


class RangeFile(io.RawIOBase):
    """Read-only file over HTTP range requests with a 1 MB block cache, for h5py.
    prefetch() pulls byte spans in with one request per contiguous run."""

    def __init__(self, url, size):
        self.url, self.size, self.pos, self.blocks, self.requests = url, size, 0, {}, 0

    def readable(self):
        return True

    def seekable(self):
        return True

    def tell(self):
        return self.pos

    def seek(self, off, whence=0):
        self.pos = off if whence == 0 else self.pos + off if whence == 1 else self.size + off
        return self.pos

    def _fetch(self, first, last):
        """Load blocks first..last (inclusive) with one request."""
        a, b = first * BLOCK, min(self.size, (last + 1) * BLOCK) - 1
        data = net.get(self.url, timeout=120, byte_range=(a, b))
        if len(data) != b - a + 1:
            raise RuntimeError(f"short range read {len(data)} != {b - a + 1} from {self.url}")
        self.requests += 1
        for i in range(first, last + 1):
            self.blocks[i] = data[(i - first) * BLOCK:(i - first + 1) * BLOCK]

    def prefetch(self, spans):
        need = sorted({i for off, n in spans for i in range(off // BLOCK, (off + n - 1) // BLOCK + 1)}
                      - set(self.blocks))
        run = []
        for i in need + [None]:
            if run and (i is None or i != run[-1] + 1):
                self._fetch(run[0], run[-1])
                run = []
            if i is not None:
                run.append(i)

    def readinto(self, buf):
        n = max(0, min(len(buf), self.size - self.pos))
        out, p = bytearray(), self.pos
        while len(out) < n:
            i = p // BLOCK
            if i not in self.blocks:
                self._fetch(i, i)
            chunk = self.blocks[i][p - i * BLOCK:p - i * BLOCK + n - len(out)]
            out += chunk
            p += len(chunk)
        buf[:n] = out
        self.pos += n
        return n


def read_fields(url, names):
    """{name: 2-D float32 array} for 2-D/3-D/4-D variables of a remote netCDF4 file."""
    size = size_of(url)
    if not size:
        raise RuntimeError(f"not on NOMADS: {url}")
    rf = RangeFile(url, size)
    out = {}
    with h5py.File(rf, "r") as f:
        spans = []
        for name in names:
            ds = f[name]
            spans += [(ci.byte_offset, ci.size) for ci in
                      (ds.id.get_chunk_info(i) for i in range(ds.id.get_num_chunks()))]
        rf.prefetch(spans)
        for name in names:
            ds = f[name]
            a = ds[(0,) * (ds.ndim - 2)].astype(np.float32)
            a[~(np.abs(a) < 1e20)] = np.nan               # _FillValue 1.27e30 = land
            out[name] = a
    return out, rf.requests


def _build_grid(url):
    """Regular-part row latitudes plus the Arctic-patch lookup onto the map grid."""
    ll, _ = read_fields(url, ["Latitude", "Longitude"])
    lat, lon = ll["Latitude"].astype(np.float64), ll["Longitude"].astype(np.float64)
    del ll
    spread = lat.max(1) - lat.min(1)
    reg_n = int(np.argmax(spread > 1e-4))                   # first row that is not a latitude circle
    reg_lats = lat[:reg_n, 0].copy()
    lon0 = float(lon[0, 0])
    p0 = reg_n - 2                                          # patch rows (small overlap with the regular part)
    plat, plon = lat[p0:], np.mod(lon[p0:] + 180.0, 360.0) - 180.0
    del lat, lon
    rows = int(np.sum(proj.row_lats() > reg_lats[-1]))      # map rows north of the regular part
    x, y = proj.lonlat_to_xy(plon, plat)
    xi = np.floor(x).astype(np.int64) % proj.W
    yi = np.floor(y).astype(np.int64)
    del x, y, plat, plon
    keep = (yi >= 0) & (yi < rows)
    look = np.full((rows, proj.W), -1, np.int32)
    src = np.arange(xi.size, dtype=np.int32).reshape(xi.shape)
    look[yi[keep], xi[keep]] = src[keep]
    del xi, yi, keep, src
    for _ in range(12):                                     # fill pixels finer than the model grid
        holes = look < 0
        if not holes.any():
            break
        for sh, ax in ((1, 1), (-1, 1), (1, 0), (-1, 0)):
            cand = np.roll(look, sh, ax)
            if ax == 0:                                     # no wrap top/bottom
                cand[0 if sh == 1 else -1] = -1
            look = np.where(holes & (cand >= 0), cand, look)
            holes = look < 0
    return {"reg_lats": reg_lats, "lon0": lon0, "p0": p0, "look": look}


def _read_grid(path):
    with np.load(path) as z:
        return {k: z[k] for k in z.files}


def grid(url):
    """The static grid description, built once from `url` and cached on disk."""
    global _grid
    with _grid_lock:
        if _grid is None:
            path = cache_dir("rtofs") / "grid.npz"
            _grid = load_cached(path, _read_grid)       # None when missing, zero-length or damaged (then dropped)
            if _grid is None:
                g = _build_grid(url)
                write_atomic(path, write=lambda tmp: np.savez_compressed(tmp, **g))
                _grid = _read_grid(path)
        return _grid


def to_map(g, a):
    """A model field (e.g. u or v) -> float32 map-grid array (NaN = land)."""
    out = proj.from_latlon_grid(a[:len(g["reg_lats"])], float(g["lon0"]), 360.0 / NX, lats=g["reg_lats"])
    look = g["look"]
    out[:look.shape[0]] = np.where(look >= 0, a[int(g["p0"]):].ravel()[np.maximum(look, 0)], np.nan)
    return out
