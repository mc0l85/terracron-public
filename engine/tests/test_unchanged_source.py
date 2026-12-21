"""The fires layer survives one satellite going quiet and does not draw the same files again
(python -m tests.test_unchanged_source): a frozen, empty or failing satellite file leaves the others'
detections on the map with an honest age, credit and note; the age is the newest detection of any, so a layer
whose files all went quiet still ages into "late"; unchanged files (same bytes, or 304) skip the render, but
a changed file, a failed one, a missing published picture or a fresh process (new render code) draw again."""
import hashlib
import sys
import time
import types
import urllib.error
import urllib.request
from datetime import datetime, timezone

from tests import _fakes
from tests._fakes import Checks

from terracron_engine import __main__ as eng_mod
from terracron_engine import store
from terracron_engine.layer import Unchanged
from terracron_engine.layers import fires

BASE = "https://firms.modaps.eosdis.nasa.gov/data/active_fire/"
N20 = BASE + "noaa-20-viirs-c2/csv/J1_VIIRS_C2_Global_24h.csv"
N21 = BASE + "noaa-21-viirs-c2/csv/J2_VIIRS_C2_Global_24h.csv"
SNPP = BASE + "suomi-npp-viirs-c2/csv/SUOMI_VIIRS_C2_Global_24h.csv"
HEAD = "latitude,longitude,bright_ti4,scan,track,acq_date,acq_time,satellite,confidence,version,bright_ti5,frp,daynight\n"


def utc(s):
    return datetime.strptime(s, "%Y-%m-%d %H:%M").replace(tzinfo=timezone.utc).timestamp()


def csv_of(*rows):
    """rows: (lat, lon, "YYYY-MM-DD HHMM", frp)"""
    return (HEAD + "".join(f"{la},{lo},300,0.4,0.4,{t[:10]},{t[11:15]},N,nominal,2.0NRT,280,{frp},N\n"
                           for la, lo, t, frp in rows)).encode()


class Net:
    """Patched urlopen: serves bodies by URL with an ETag (so a repeat is a 304), a dict value that is an
    Exception is raised (a failed download)."""
    def __init__(self, bodies, etags=True):
        self.bodies, self.requests, self.etags = dict(bodies), [], etags

    def urlopen(self, req, timeout=None):
        url = req.full_url
        self.requests.append(url)
        b = self.bodies[url]
        if isinstance(b, Exception):
            raise b
        etag = '"' + hashlib.md5(b).hexdigest() + '"'
        if self.etags and req.get_header("If-none-match") == etag:
            raise urllib.error.HTTPError(url, 304, "Not Modified", {}, None)
        return _fakes._Resp(b, {"ETag": etag})

    def __enter__(self):
        self._orig = urllib.request.urlopen
        urllib.request.urlopen = self.urlopen
        return self

    def __exit__(self, *a):
        urllib.request.urlopen = self._orig


DOWN = lambda: urllib.error.URLError("down")
DAY1, DAY2 = "2026-12-19", "2026-12-20"
A = csv_of((10, 20, f"{DAY2} 2358", 5), (11, 21, f"{DAY2} 1000", 60))          # NOAA-21 (current)
B = csv_of((-5, 30, f"{DAY2} 2301", 12), (-6, 31, f"{DAY2} 0030", 1))           # NOAA-20 (current)
FROZEN = csv_of((-5, 30, f"{DAY1} 2337", 12), (-6, 31, f"{DAY1} 1000", 1), (-7, 32, f"{DAY1} 0900", 2))      # NOAA-20 stopped at 12-19 23:37
EMPTY = HEAD.encode()


def run(state, bodies):
    with Net(bodies):
        try:
            return fires.fires(state), None
        except Unchanged:
            return "unchanged", None
        except Exception as ex:
            return None, f"{type(ex).__name__}: {ex}"


def credit(up):
    return ((up.extra or {}).get("credit")) if hasattr(up, "extra") else None


def counted_renders():
    """Count the pictures drawn (PIL Image.new in the layer)."""
    n = [0]
    real = fires.Image.new

    def new(*a, **k):
        n[0] += 1
        return real(*a, **k)
    fires.Image.new = new
    return n, lambda: setattr(fires.Image, "new", real)


def main():
    c = Checks()

    # --- goal 1: one satellite quiet, another still reports
    up, err = run({}, {N20: B, N21: A, SNPP: EMPTY})
    c.check("three satellites (one header-only): layer renders", up is not None and up != "unchanged", str(err))
    c.check("their detections are all drawn, none merged or dropped", up and "4 detections" in up.note, up and up.note)
    c.check("age = the newest detection of any satellite", up and up.data_time == utc(f"{DAY2} 23:58"), up and str(up.data_time))
    c.check("credit names the satellites that reported, not the empty one",
            up and credit(up) == "NASA FIRMS (VIIRS NOAA-20, NOAA-21)", up and str(getattr(up, "extra", None)))
    c.check("the empty satellite is said to have no rows", up and "Suomi NPP 0 (no rows)" in up.note, up and up.note)

    up, err = run({}, {N20: FROZEN, N21: A, SNPP: EMPTY})
    c.check("frozen NOAA-20 (12-19 23:37) beside current NOAA-21: renders", up is not None and up != "unchanged", str(err))
    c.check("its rows older than 24 h before the newest detection are not drawn", up and "2 detections" in up.note, up and up.note)
    c.check("the layer says when that satellite stopped", up and "NOAA-20 0 (newest 12-19 23:37Z)" in up.note, up and up.note)
    c.check("credit names only the satellite that is drawn", up and credit(up) == "NASA FIRMS (VIIRS NOAA-21)",
            up and str(getattr(up, "extra", None)))
    c.check("age is the live satellite's, not the frozen file's", up and up.data_time == utc(f"{DAY2} 23:58"))

    up, err = run({}, {N20: DOWN(), N21: A, SNPP: EMPTY})
    c.check("NOAA-20 fails to download on the first run: the others render", up is not None and up != "unchanged", str(err))
    c.check("the failure is a problem on the status page", up and any(p.startswith("NOAA-20:") for p in (up.problems or [])),
            up and str(up.problems))

    st = {}
    run(st, {N20: B, N21: A, SNPP: EMPTY})
    up, err = run(st, {N20: DOWN(), N21: A, SNPP: EMPTY})
    c.check("NOAA-20 fails after a good download: its last good rows are kept", up and up != "unchanged" and "4 detections" in up.note,
            str(err) or (up and getattr(up, "note", up)))
    c.check("and it says so", up and up != "unchanged" and any("last good download" in p for p in up.problems), up and str(getattr(up, "problems", "")))

    up, err = run({}, {N20: EMPTY, N21: A, SNPP: DOWN()})
    c.check("one empty file and one failed download: NOAA-21 still draws", up is not None and up != "unchanged" and "2 detections" in up.note,
            str(err))

    # --- all quiet: never falsely fresh
    up, err = run({}, {N20: EMPTY, N21: EMPTY, SNPP: EMPTY})
    c.check("every file empty: the run fails (as an empty file always did)", up is None and "no detections" in (err or ""), str(err))
    up, err = run({}, {N20: DOWN(), N21: DOWN(), SNPP: DOWN()})
    c.check("every download fails: the run fails", up is None and err, str(err))
    st = {}
    run(st, {N20: FROZEN, N21: A, SNPP: EMPTY})
    up, err = run(st, {N20: FROZEN, N21: A, SNPP: EMPTY})
    layer = fires.LAYERS[0]
    last = utc(f"{DAY2} 23:58")
    fresh_then, _ = eng_mod.Engine.freshness(layer, {"data_time": last, "checked": last + 60 * 60 * 30}, last + 60 * 60 * 30)
    c.check("all satellites quiet for 30 h: the layer is marked late, not ok", fresh_then == "late", str(fresh_then))
    fresh_now, _ = eng_mod.Engine.freshness(layer, {"data_time": last, "checked": last + 600}, last + 600)
    c.check("a few minutes after the newest detection it is ok", fresh_now == "ok", str(fresh_now))

    # --- goal 2: unchanged source skips the render
    n, undo = counted_renders()
    try:
        st = {}
        both = {N20: B, N21: A, SNPP: EMPTY}
        run(st, both)
        c.check("first run draws once", n[0] == 1, str(n[0]))
        res, _ = run(st, both)
        c.check("same files again (304 on all): unchanged, nothing drawn", res == "unchanged" and n[0] == 1, f"{res} {n[0]}")
        with Net(both, etags=False):                          # a server that never answers 304
            try:
                fires.fires(st)
                res = None
            except Unchanged:
                res = "unchanged"
        c.check("same bytes without a 304: unchanged, nothing drawn", res == "unchanged" and n[0] == 1, f"{res} {n[0]}")
        res, _ = run(st, {N20: B, N21: A + csv_of((1, 1, f"{DAY2} 2359", 3))[len(HEAD):], SNPP: EMPTY})
        c.check("one file gains a row: drawn again", res != "unchanged" and n[0] == 2, f"{n[0]}")
        res, _ = run(st, {N20: B, N21: DOWN(), SNPP: EMPTY})
        c.check("a download starts failing: drawn again (the problem must show)", res is not None and res != "unchanged" and n[0] == 3, f"{n[0]}")
        res, _ = run(st, {N20: B, N21: DOWN(), SNPP: EMPTY})
        c.check("the same failure again: unchanged", res == "unchanged" and n[0] == 3, f"{res} {n[0]}")
        res, _ = run(st, {N20: B, N21: A, SNPP: EMPTY})
        c.check("it recovers: drawn again", res != "unchanged" and n[0] == 4, f"{res} {n[0]}")
        st["_assets_ok"] = False
        res, _ = run(st, {N20: B, N21: A, SNPP: EMPTY})
        c.check("the published picture is gone: drawn again though the files are the same", res != "unchanged" and n[0] == 5, f"{res} {n[0]}")
        res, _ = run({}, {N20: B, N21: A, SNPP: EMPTY})
        c.check("a new process (new render code after a deploy) draws again", res != "unchanged" and n[0] == 6, f"{n[0]}")
    finally:
        undo()

    # --- through the engine: age keeps counting while unchanged, a deleted picture is rebuilt
    layer = fires.LAYERS[0]
    eng = eng_mod.Engine([layer])
    with Net({N20: B, N21: A, SNPP: EMPTY}):
        r1 = eng.run_one(layer)
        e = eng.man["layers"]["fires-24h"]
        img = store.WEB_ROOT / e["image"]
        c.check("engine: first run publishes the picture and its credit",
                r1 == "updated" and img.exists() and e["credit"] == "NASA FIRMS (VIIRS NOAA-20, NOAA-21)", f"{r1} {e.get('credit')}")
        fetched = e["status"]["fetched"]
        r2 = eng.run_one(layer)
        c.check("engine: unchanged files: 'unchanged', same picture, data_time kept",
                r2 == "unchanged" and e["status"]["data_time"] == utc(f"{DAY2} 23:58") and e["status"]["fetched"] == fetched, str(r2))
        later = utc(f"{DAY2} 23:58") + 40 * 3600                # 40 h on; the engine kept checking on schedule
        fresh = eng.freshness(layer, {**e["status"], "checked": later - 600}, later)[0]
        c.check("engine: the unchanged layer still ages into late", fresh == "late", str(fresh))
        img.unlink()
        r3 = eng.run_one(layer)
        c.check("engine: picture deleted from disk: drawn again, file back", r3 == "updated" and img.exists(), f"{r3}")
        pic = store.WEB_ROOT / e["image"]
        pic.write_bytes(b"")
        r4 = eng.run_one(layer)
        c.check("engine: picture truncated to zero bytes: drawn again", r4 == "updated" and pic.stat().st_size > 0, f"{r4}")
        old = store.WEB_ROOT / "layers" / "img" / "stale.webp"
        old.write_bytes(b"x")
        t = time.time() - 3 * 3600
        import os
        os.utime(old, (t, t))
        first = store.gc(eng.man)               # the grace counts from when gc first saw it unreferenced
        real_time = store.time
        store.time = types.SimpleNamespace(time=lambda: time.time() + store.KEEP_UNREFERENCED_S + 60)
        try:
            n_removed = store.gc(eng.man)
        finally:
            store.time = real_time
        c.check("engine: gc still removes old unreferenced pictures (after the grace) and keeps the published one",
                first == 0 and n_removed == 1 and not old.exists() and (store.WEB_ROOT / e["image"]).exists(), f"{first} {n_removed}")
    return c.done()


if __name__ == "__main__":
    sys.exit(main())
