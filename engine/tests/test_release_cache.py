"""A damaged cache file never wedges a layer (cd engine && python -m tests.test_release_cache; pytest runs it too).
No pytest import: the acceptance suite runs every engine test as a script with an interpreter that has none.

load_cached drops a cached file whose CONTENT is bad and the caller fetches it again on the same run; an error that
says nothing about the content (EACCES, MemoryError, a network error from something the loader calls) keeps it.
  1. static maps: a cached copy failing its own check (LERC magic, GIBS colour table, airports, routes, PNG) is
     deleted and fetched again once, and the layer gets the fresh copy (also when a later release tightened the check).
  2. a .npz whose deflate stream is corrupt (zlib.error) and a .npy whose header no longer tokenizes
     (tokenize.TokenError) are dropped; RTOFS grid.npz is rebuilt on the same call.
  3. a loader raising PermissionError (errno set), MemoryError or a network RuntimeError keeps the file."""
import errno
import io
import os
import time
import zipfile

import numpy as np
from PIL import Image

from tests import _fakes  # noqa: F401  (sets a throwaway web root / cache before the engine imports)
from terracron_engine import layer
from terracron_engine.layer import cache_dir, load_cached
from terracron_engine.layers import static_maps as sm

SAMPLES = os.path.join(os.path.dirname(__file__), "samples")


class Checks:
    def __init__(self):
        self.failed = 0

    def check(self, label, ok, detail=""):
        print(("ok   " if ok else "FAIL ") + label + ("" if ok else f"  [{detail}]"))
        self.failed += not ok

    def done(self):
        print("PASS" if not self.failed else f"FAIL ({self.failed})")
        return 1 if self.failed else 0


def openflights():
    rows = [f'{i},"A{i}","c","x","{chr(65 + i // 676 % 26)}{chr(65 + i // 26 % 26)}{chr(65 + i % 26)}","","{(i % 150) - 70}.5",'
            f'"{(i % 340) - 170}.5",0,0,"U","tz","airport","OurAirports"' for i in range(1300)]
    airports = "\n".join(rows)
    codes = list(sm.parse_airports(airports))
    routes = "\n".join(f"AA,1,{a},1,{b},2,,0,320" for a, b in zip(codes[:1100], codes[1:1101]))
    return airports.encode(), routes.encode()


def png_bytes():
    bio = io.BytesIO()
    Image.effect_noise((64, 64), 40).convert("RGBA").save(bio, "PNG")
    return bio.getvalue()


def fetch_again(c, label, name, bad, good, check):
    """A fresh (not yet due) cached copy `bad` failing `check`: _download drops it, calls net.get once, caches `good`."""
    path = cache_dir("static_maps") / f"rc_{name}"
    path.write_bytes(bad)
    layer._attempt_marker(path).unlink(missing_ok=True)
    sm._verified.discard(path)
    calls = []

    def fake_get(url, timeout=60, **kw):
        calls.append(url)
        return good
    real, sm.net.get = sm.net.get, fake_get
    try:
        got, err = sm._download(path, f"https://example.invalid/{name}", 90 * 86400, check=check), None
    except Exception as ex:
        got, err = None, ex
    finally:
        sm.net.get = real
    c.check(f"static maps, {label}: the bad copy is fetched again once and the fresh one served",
            err is None and len(calls) == 1 and got == good and path.read_bytes() == good,
            f"err={err!r} calls={len(calls)} cached={path.read_bytes()[:16] if path.exists() else None!r}")


def static_maps_checks(c):
    airports, routes = openflights()
    ap_table = sm.parse_airports(airports.decode())
    xml = open(os.path.join(SAMPLES, "gpw_colormap.xml"), "rb").read()
    png = png_bytes()
    fetch_again(c, "LERC tile without its magic", "t.lerc", b"<html>gateway error</html>", b"Lerc2 tile", sm._need_lerc)
    fetch_again(c, "GIBS colour table not understood", "cm.xml", b"<ColorMap></ColorMap>", xml, sm.parse_gpw_colormap)
    fetch_again(c, "airports table too short", "ap.dat", airports[:2000],
                airports, lambda b: sm.parse_airports(b.decode("utf-8", "replace")))
    fetch_again(c, "routes table too short", "rt.dat", routes[:500],
                routes, lambda b: sm.parse_routes(b.decode("utf-8", "replace"), ap_table))
    fetch_again(c, "PNG cut off", "pop.png", png[:len(png) // 2], png, lambda b: Image.open(io.BytesIO(b)).load())

    def tightened(b):                                   # a later release asks more of the same file
        if b"v2" not in b:
            raise RuntimeError("older table format")
    fetch_again(c, "copy that passed an older, looser check", "tight.dat", b"table v1 that passed before", b"table v2", tightened)

    # end to end: the airline-routes layer with a damaged airports.dat in the cache draws from the fresh copy
    d = cache_dir("static_maps")
    ap, rt = d / "openflights_airports.dat", d / "openflights_routes.dat"
    ap.write_bytes(b"1,\"Nowhere\"\n")
    rt.write_bytes(routes)
    for p in (ap, rt):
        layer._attempt_marker(p).unlink(missing_ok=True)
        sm._verified.discard(p)
    calls = []

    def fake_get(url, timeout=60, **kw):
        calls.append(url)
        if url.endswith("airports.dat"):
            return airports
        raise RuntimeError("HTTP 503 for " + url)
    real, sm.net.get = sm.net.get, fake_get
    try:
        up, err = sm.airline_routes({}), None
    except Exception as ex:
        up, err = None, ex
    finally:
        sm.net.get = real
    c.check("airline-routes: a damaged airports.dat is fetched again and the layer draws",
            err is None and up is not None and up.image is not None and len(calls) == 1 and ap.read_bytes() == airports,
            f"err={err!r} calls={calls}")


def corrupt_npz(path):
    """Flip bytes inside the first member's deflate stream until np.load reports zlib.error (not a CRC error)."""
    import zlib
    raw = path.read_bytes()
    with zipfile.ZipFile(path) as z:
        info = z.infolist()[0]
    start = info.header_offset + 30 + len(info.filename) + len(info.extra)
    for k in range(4, info.compress_size):
        b = bytearray(raw)
        b[start + k] ^= 0xFF
        path.write_bytes(bytes(b))
        try:
            with np.load(path) as zz:
                {n: zz[n] for n in zz.files}
        except zlib.error:
            return True
        except Exception:
            continue
    return False


def numpy_files(c):
    import tokenize
    _fakes.stub_if_missing("h5py")                     # the RTOFS module imports it; the grid cache never uses it
    from terracron_engine.layers import _oceans_rtofs as ro
    d = cache_dir("rc-np")

    # .npz with a corrupt deflate stream, through load_cached and through the RTOFS grid cache itself
    g = {"reg_lats": (np.arange(4000, dtype=np.float32) % 13), "lon0": np.float64(74.16)}
    f = d / "grid.npz"
    np.savez_compressed(f, **g)
    c.check("a flipped byte in the .npz deflate stream gives zlib.error", corrupt_npz(f))
    k = d / "grid.key"
    k.write_text("k")
    try:
        got, err = load_cached(f, ro._read_grid, k), None
    except Exception as ex:
        got, err = None, ex
    c.check("load_cached: a .npz with a corrupt deflate stream is dropped (with its key)",
            err is None and got is None and not f.exists() and not k.exists(), f"err={err!r} kept={f.exists()}")

    path = cache_dir("rtofs") / "grid.npz"
    np.savez_compressed(path, **g)
    corrupt_npz(path)
    built = []
    real_build, ro._grid = ro._build_grid, None
    ro._build_grid = lambda url: built.append(url) or dict(g)
    try:
        grid, err = ro.grid("https://example.invalid/rtofs"), None
    except Exception as ex:
        grid, err = None, ex
    finally:
        ro._build_grid, ro._grid = real_build, None
    c.check("RTOFS: a damaged grid.npz is rebuilt on the same call",
            err is None and len(built) == 1 and grid is not None and np.array_equal(grid["reg_lats"], g["reg_lats"])
            and np.array_equal(ro._read_grid(path)["reg_lats"], g["reg_lats"]), f"err={err!r} built={len(built)}")

    # .npy (the GFS field cache) whose header no longer tokenizes
    f = d / "field.npy"
    np.save(f, np.ones((10, 10), np.float32))
    raw = f.read_bytes()
    hl = int.from_bytes(raw[8:10], "little")
    f.write_bytes(raw[:10] + raw[10:10 + hl].replace(b"(10, 10)", b"(10, 10 ") + raw[10 + hl:])
    try:
        np.load(f)
        kind = None
    except Exception as ex:
        kind = ex
    c.check("a .npy with a damaged header gives tokenize.TokenError", isinstance(kind, tokenize.TokenError), repr(kind))
    try:
        got, err = load_cached(f, np.load), None
    except Exception as ex:
        got, err = None, ex
    c.check("load_cached: a .npy with a damaged header is dropped", err is None and got is None and not f.exists(),
            f"err={err!r} kept={f.exists()}")


def transient_errors_keep(c):
    d = cache_dir("rc-keep")
    for label, exc in (("PermissionError (EACCES)", PermissionError(errno.EACCES, "Permission denied")),
                       ("MemoryError", MemoryError()),
                       ("network error from something the loader calls", RuntimeError("HTTP 503 for https://example.org/x"))):
        f, k = d / "f.bin", d / "f.key"
        f.write_bytes(b"good copy")
        k.write_text("k")

        def load(p):
            raise exc
        try:
            load_cached(f, load, k)
            raised = None
        except BaseException as ex:
            raised = ex
        c.check(f"load_cached: {label} is raised and the copy kept", raised is exc and f.exists() and k.exists(),
                f"raised={raised!r} kept={f.exists()}")

    # the same through a static-map check: the copy is kept and nothing is downloaded
    for label, exc in (("PermissionError (EACCES)", PermissionError(errno.EACCES, "Permission denied")), ("MemoryError", MemoryError())):
        path = cache_dir("static_maps") / "rc_keep.dat"
        path.write_bytes(b"good copy")
        sm._verified.discard(path)
        calls = []

        def check(b):
            raise exc

        def fake_get(url, timeout=60, **kw):
            calls.append(url)
            return b"other"
        real, sm.net.get = sm.net.get, fake_get
        try:
            sm._download(path, "https://example.invalid/keep", 90 * 86400, check=check)
            raised = None
        except BaseException as ex:
            raised = ex
        finally:
            sm.net.get = real
        c.check(f"static maps: a check failing with {label} keeps the copy and does not download",
                raised is exc and path.read_bytes() == b"good copy" and not calls, f"raised={raised!r} calls={calls}")


def main():
    c = Checks()
    static_maps_checks(c)
    numpy_files(c)
    transient_errors_keep(c)
    return c.done()


def test_release_cache():                              # so pytest can run this file too
    assert main() == 0


if __name__ == "__main__":
    import sys
    sys.exit(main())
