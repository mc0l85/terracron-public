"""Wave 2 lane F: fetching, caching, scheduling (python -m tests.test_wave2_f). No network: every
download is a fake. F-1 failure backoff, F-2 download deadline / size cap, F-3 atomic cache writes,
F-4 plates cache only after a good parse, F-5 solar panel survives one failed part, F-6 watchdog pings."""
import json
import os
import socket
import sys
import tempfile
import threading
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from tests import _fakes
from tests._fakes import Checks

from terracron_engine import net
from terracron_engine import __main__ as eng_mod
from terracron_engine.layer import Layer, Unchanged, Update, cache_dir


def backoff(c):
    """F-1: consecutive failures wait retry, 2x, 4x (+-10 %), capped; a success or Unchanged resets."""
    mode = {"m": "fail"}

    def run(state):
        if mode["m"] == "fail":
            raise RuntimeError("HTTP 503 for https://example.org/x")
        if mode["m"] == "same":
            raise Unchanged("same")
        return Update(time.time(), points=[{"lat": 1, "lon": 2}])
    layer = Layer("w2f", "test", "Map", 4 * 3600, "x", run=run, retry=100, check=3600)
    eng = eng_mod.Engine([layer])
    st = lambda: eng.man["layers"]["w2f"]["status"]

    def delays(n):
        out = []
        for _ in range(n):
            t = time.time()
            eng.run_one(layer)
            out.append(eng.due["w2f"] - t)
        return out
    d = delays(3)
    for i, (got, want) in enumerate(zip(d, (100, 200, 400))):
        c.check(f"backoff: failure {i + 1} waits about {want} s", (want if i == 0 else 0.89 * want) <= got <= 1.11 * want, f"{got:.0f} s")
    c.check("backoff: status carries the failure count", st().get("fail_count") == 3, str(st()))
    c.check("backoff: status carries the next attempt", abs((st().get("retry_at") or 0) - eng.due["w2f"]) < 1, str(st()))
    mode["m"] = "ok"
    eng.run_one(layer)
    c.check("backoff: a success resets the count", st().get("fail_count") == 0, str(st()))
    mode["m"] = "fail"
    d = delays(1)
    c.check("backoff: after a success the next failure waits retry again", 89 <= d[0] <= 111, f"{d[0]:.0f} s")
    mode["m"] = "same"
    eng.run_one(layer)
    c.check("backoff: Unchanged resets the count", st().get("fail_count") == 0, str(st()))
    mode["m"] = "fail"
    d = delays(10)                                   # 100, 200, ... capped at check (3600)
    c.check("backoff: capped at the check interval", max(d) <= 3600 and d[-1] >= 0.85 * 3600, ", ".join(f"{x:.0f}" for x in d))
    # cap = 6 h when the check interval is longer
    slow = Layer("w2f-slow", "test", "Map", 7 * 86400, "x", run=run, retry=1800, check=86400)
    eng2 = eng_mod.Engine([slow])
    d = []
    for _ in range(8):
        t = time.time()
        eng2.run_one(slow)
        d.append(eng2.due["w2f-slow"] - t)
    c.check("backoff: never past 6 h", max(d) <= 6 * 3600 and d[-1] >= 0.85 * 6 * 3600, ", ".join(f"{x:.0f}" for x in d))
    # check interval shorter than retry: no backoff, never below retry's band
    fast = Layer("w2f-fast", "test", "Map", 300, "x", run=run, retry=300, check=120)
    eng3 = eng_mod.Engine([fast])
    d = []
    for _ in range(4):
        t = time.time()
        eng3.run_one(fast)
        d.append(eng3.due["w2f-fast"] - t)
    c.check("backoff: check interval below retry keeps retry", all(0.89 * 300 <= x <= 300.5 for x in d), ", ".join(f"{x:.0f}" for x in d))
    # jitter: layers failing together do not all get the same delay
    many = []
    for i in range(12):
        l = Layer(f"w2f-j{i}", "test", "Map", 4 * 3600, "x", run=run, retry=100, check=3600)
        e = eng_mod.Engine([l])
        t = time.time()
        e.run_one(l)
        many.append(round(e.due[l.id] - t, 1))
    c.check("backoff: jitter spreads layers that failed together", len(set(many)) > 3, str(many))


class Trickle:
    """urlopen response: read1 hands out `chunk` bytes per call, `total` in all (None = forever)."""
    def __init__(self, chunk=b"x" * 1024, total=None, pause=0.0, length=None):
        self.chunk, self.left, self.pause = chunk, total, pause
        self.headers = {"Content-Length": str(length)} if length is not None else {}

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read1(self, n=-1):
        time.sleep(self.pause)
        if self.left is not None:
            if self.left <= 0:
                return b""
            out = self.chunk[:min(len(self.chunk), self.left, n if n > 0 else len(self.chunk))]
            self.left -= len(out)
            return out
        return self.chunk[:n] if n > 0 else self.chunk

    def read(self, n=-1):                            # a whole-body read must not be used: it cannot time out
        raise AssertionError("read() used instead of read1()")


def fetch(make, *a, **k):
    real = urllib.request.urlopen
    urllib.request.urlopen = lambda req, timeout=None: make()
    t = time.time()
    try:
        return net.get("https://example.org/f", *a, **k), None, time.time() - t
    except BaseException as ex:
        return None, ex, time.time() - t
    finally:
        urllib.request.urlopen = real


def download_limits(c):
    """F-2: a trickle that never ends trips the deadline, an oversized body trips the cap, a normal body
    comes back whole; get_json passes the limits on; a body without read1 is still capped."""
    body, ex, took = fetch(lambda: Trickle(pause=0.01), deadline=0.3)
    c.check("net.get: an endless trickle trips the deadline", isinstance(ex, RuntimeError) and "deadline" in str(ex),
            repr(ex))
    c.check("net.get: ... within about the deadline", took < 2, f"{took:.1f} s")
    body, ex, _ = fetch(lambda: Trickle(total=10 * 1024), max_bytes=4096)
    c.check("net.get: a body over the cap trips the size cap", isinstance(ex, RuntimeError) and "size cap" in str(ex),
            repr(ex))
    body, ex, _ = fetch(lambda: Trickle(total=10 * 1024, length=10 * 1024), max_bytes=4096)
    c.check("net.get: a Content-Length over the cap is refused before reading",
            isinstance(ex, RuntimeError) and "size cap" in str(ex), repr(ex))
    body, ex, _ = fetch(lambda: Trickle(total=300 * 1024 + 7))
    c.check("net.get: a normal body is returned whole", ex is None and body == b"x" * (300 * 1024 + 7),
            f"{ex!r} {len(body or b'')}")
    c.check("net.get: defaults are 10 min and 512 MB", net.DEADLINE_S == 600 and net.MAX_BYTES == 512 << 20)

    class Whole:                                     # a response with only read(): one capped read
        headers = {}
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self, n=-1): return b"y" * 5000
    body, ex, _ = fetch(Whole, max_bytes=4096)
    c.check("net.get: a read()-only body over the cap trips it too", isinstance(ex, RuntimeError) and "size cap" in str(ex),
            repr(ex))
    body, ex, _ = fetch(lambda: Trickle(total=10 * 1024), byte_range=(0, 1023))
    c.check("net.get: a Range reply longer than the range (Range ignored) trips the cap",
            isinstance(ex, RuntimeError) and "size cap" in str(ex), repr(ex))
    body, ex, _ = fetch(lambda: Trickle(total=1024), byte_range=(0, 1023))
    c.check("net.get: a Range reply of the asked length is returned", ex is None and len(body) == 1024, repr(ex))
    real = urllib.request.urlopen
    urllib.request.urlopen = lambda req, timeout=None: Trickle(chunk=b'{"a": 1}', total=8)
    try:
        c.check("net.get_json: a small body parses", net.get_json("https://example.org/j") == {"a": 1})
        urllib.request.urlopen = lambda req, timeout=None: Trickle(chunk=b"[" + b"1," * 5000 + b"1]", total=10003)
        try:
            net.get_json("https://example.org/j", max_bytes=1000)
            got = None
        except RuntimeError as ex:
            got = ex
        c.check("net.get_json: passes max_bytes on", got is not None and "size cap" in str(got), repr(got))
    finally:
        urllib.request.urlopen = real


def atomic_writes(c):
    """F-3: one helper writes every cache / state file through a temp name in the same folder and a rename.
    A write that dies midway (after the temp file is written, or in the rename) leaves the old file and no temp."""
    from terracron_engine import layer, store
    d = cache_dir("w2f-atomic")
    p = d / "state.json"
    p.write_text("old")
    write_atomic = getattr(layer, "write_atomic", None)
    c.check("layer.write_atomic exists", callable(write_atomic))
    if not callable(write_atomic):
        return

    def dies(tmp):
        Path(tmp).write_text("half a fi")
        raise OSError(28, "No space left on device")
    try:
        write_atomic(p, write=dies)
        c.check("write_atomic: a failing write raises", False)
    except OSError:
        pass
    c.check("write_atomic: the old file is intact after a write that died", p.read_text() == "old", p.read_text())
    c.check("write_atomic: no temp file is left", sorted(x.name for x in d.iterdir()) == ["state.json"],
            str(sorted(x.name for x in d.iterdir())))
    real = os.replace

    def bad_replace(a, b):
        raise OSError(5, "I/O error")
    os.replace = bad_replace
    try:
        write_atomic(p, b"new")
    except OSError:
        pass
    finally:
        os.replace = real
    c.check("write_atomic: a failed rename leaves the old file and no temp",
            p.read_text() == "old" and sorted(x.name for x in d.iterdir()) == ["state.json"],
            str(sorted(x.name for x in d.iterdir())))
    write_atomic(p, "new text")
    c.check("write_atomic: str is written", p.read_text() == "new text")
    write_atomic(p, b"new bytes")
    c.check("write_atomic: bytes are written", p.read_bytes() == b"new bytes")
    seen = []
    write_atomic(d / "grid.npz", write=lambda tmp: (seen.append(Path(tmp).name), Path(tmp).write_bytes(b"z")))
    c.check("write_atomic: the temp name keeps the extension (np.save / PIL pick the format from it)",
            seen and seen[0].endswith(".npz") and seen[0] != "grid.npz", str(seen))
    c.check("write_atomic: no temp left after success", sorted(x.name for x in d.iterdir()) == ["grid.npz", "state.json"],
            str(sorted(x.name for x in d.iterdir())))
    # a call site: static_maps' cache store and the web asset store go through the same helper
    from terracron_engine.layers import static_maps
    q = d / "map.png"
    q.write_bytes(b"old map")
    os.replace = bad_replace
    try:
        static_maps._store(q, b"new map")
    except OSError:
        pass
    finally:
        os.replace = real
    c.check("static_maps._store: a failed write keeps the old copy, no temp",
            q.read_bytes() == b"old map" and not [x for x in d.iterdir() if x.name.startswith("map.png.")],
            str(sorted(x.name for x in d.iterdir())))
    m = store.LAYERS / "w2f-test.json"
    m.parent.mkdir(parents=True, exist_ok=True)
    m.write_bytes(b"old manifest")
    os.replace = bad_replace
    try:
        store._write_atomic(m, b"new")
    except OSError:
        pass
    finally:
        os.replace = real
    c.check("store._write_atomic: a failed write keeps the old file, no temp",
            m.read_bytes() == b"old manifest" and not [x for x in m.parent.iterdir() if "w2f-test.json." in x.name],
            str(sorted(x.name for x in m.parent.iterdir())))
    m.unlink()


FEED = {"metadata": {"generated": time.time() * 1000},
        "features": [{"properties": {"mag": 5.1, "time": time.time() * 1000, "place": "somewhere"},
                      "geometry": {"coordinates": [10.0, 20.0, 5.0]}}]}


def plates_bad_body(c):
    """F-4: a plates download that is not GeoJSON with features (an HTML error page served with 200, an empty
    collection) is not cached; the quakes still publish with a problem line."""
    from terracron_engine.layers import quakes
    d = cache_dir("static")
    real_get, real_json = net.get, net.get_json
    net.get_json = lambda url, *a, **k: json.loads(json.dumps(FEED))
    try:
        for label, body in (("an HTML page", b"<html><body>Rate limit exceeded</body></html>"),
                            ("an empty collection", b'{"type": "FeatureCollection", "features": []}')):
            for name in ("faults.png", "PB2002_boundaries.json"):
                (d / name).unlink(missing_ok=True)
            net.get = lambda *a, body=body, **k: body
            state = {}
            try:
                u = quakes.quakes(state)
            except Exception as ex:
                c.check(f"plates ({label}): quakes still publish", False, f"{type(ex).__name__}: {ex}")
                continue
            c.check(f"plates ({label}): nothing cached", not (d / "PB2002_boundaries.json").exists()
                    and not [x for x in d.iterdir() if x.name.startswith("PB2002")], str(sorted(x.name for x in d.iterdir())))
            c.check(f"plates ({label}): the points are published", len(u.points or []) == 1, str(u.points))
            c.check(f"plates ({label}): a problem names the plate boundaries",
                    any("plate boundaries" in p for p in u.problems or []), str(u.problems))
            c.check(f"plates ({label}): the next run retries", not state.get("faults"), str(state))
    finally:
        net.get, net.get_json = real_get, real_json
        for name in ("faults.png", "PB2002_boundaries.json"):
            (d / name).unlink(missing_ok=True)


SWPC_DOCS = {
    "noaa-planetary-k-index.json": [{"time_tag": "2026-11-25T09:00:00", "Kp": 2.33, "a_running": 7}],
    "xrays-6-hour.json": [{"energy": "0.1-0.8nm", "flux": 2.1e-6, "time_tag": "2026-11-25T11:58:00Z"},
                          {"energy": "0.05-0.4nm", "flux": 1e-8, "time_tag": "2026-11-25T11:58:00Z"}],
    "integral-protons-6-hour.json": [{"energy": ">=10 MeV", "flux": 0.31, "time_tag": "2026-11-25T11:55:00Z"}],
    "solar-wind-speed.json": [{"proton_speed": 412, "time_tag": "2026-11-25T11:59:00"}],
    "solar-wind-mag-field.json": [{"bt": 5, "bz_gsm": -2, "time_tag": "2026-11-25T11:59:00"}],
    "10cm-flux.json": [{"flux": 151, "time_tag": "2026-11-25T00:00:00"}],
    "noaa-scales.json": {"0": {"R": {"Scale": "0"}, "S": {"Scale": None}, "G": {"Scale": "1"}}},
}
SSN_TXT = b"# header\n2026 11 24   150    112   1230      0    -999      *   3  0  0  0  0  0  0\n"


def solar_partial(c):
    """F-5: one failing SWPC document blanks only its own rows (a dash, listed in panel.missing) and is a problem
    line naming it; the other rows and the aurora images are still published."""
    from terracron_engine.layers import solar
    real_get, real_json = net.get, net.get_json

    def fake_json(url, *a, **k):
        if "solar-wind-speed" in url:
            raise RuntimeError(f"HTTP 503 for {url}")
        return json.loads(json.dumps(SWPC_DOCS[url.rsplit("/", 1)[1]]))

    def fake_get(url, *a, **k):
        if url.endswith(".txt"):
            return SSN_TXT
        if "southern" in url:
            raise RuntimeError(f"HTTP 404 for {url}")
        return b"\xff\xd8jpeg"
    net.get, net.get_json = fake_get, fake_json
    try:
        try:
            u = solar.solar({})
        except Exception as ex:
            c.check("solar: publishes with one document failing", False, f"{type(ex).__name__}: {ex}")
            return
        rows = dict((r[0], r[1]) for r in u.panel["rows"])
        c.check("solar: the working parts are there", rows.get("Solar flux (SFI)") == 151 and rows.get("Sunspot number") == 112
                and rows.get("K index") == 2.3 and rows.get("Bt / Bz") == "5 / -2 nT" and rows.get("X-ray") == "C2.1", str(rows))
        c.check("solar: the failed part shows a dash", rows.get("Solar wind") == "—", str(rows))
        c.check("solar: panel.missing names the failed parts",
                "Solar wind" in (u.panel.get("missing") or []) and "aurora_south" in (u.panel.get("missing") or []),
                str(u.panel.get("missing")))
        c.check("solar: a problem line names the failed document",
                any("solar-wind-speed" in p for p in u.problems or []), str(u.problems))
        c.check("solar: a problem line names the failed aurora image",
                any("aurora_south" in p for p in u.problems or []), str(u.problems))
        c.check("solar: the working aurora image is published", "aurora_north" in u.files and "aurora_south" not in u.files,
                str(list(u.files)))
        c.check("solar: data time from the parts that worked", u.data_time > 0, repr(u.data_time))
        # everything working: no problems, no missing
        net.get_json = lambda url, *a, **k: json.loads(json.dumps(SWPC_DOCS[url.rsplit("/", 1)[1]]))
        net.get = lambda url, *a, **k: SSN_TXT if url.endswith(".txt") else b"\xff\xd8jpeg"
        u = solar.solar({})
        c.check("solar: all parts working gives no problems", not (u.problems or []) and not u.panel.get("missing"),
                f"{u.problems} {u.panel.get('missing')}")
        # every document failing: the layer fails (nothing to publish)
        net.get_json = net.get = lambda url, *a, **k: (_ for _ in ()).throw(RuntimeError("down"))
        try:
            solar.solar({})
            c.check("solar: everything failing fails the layer", False, "published")
        except RuntimeError:
            c.check("solar: everything failing fails the layer", True)
    finally:
        net.get, net.get_json = real_get, real_json


class StopLoop(Exception):
    pass


def one_loop_iteration(eng):
    """Run Engine.loop() until its first sleep (the end of one iteration), with the live bus off."""
    real_sleep = eng_mod.time.sleep
    eng.start_live = lambda: None

    def stop(s):
        raise StopLoop()
    eng_mod.time.sleep = stop
    try:
        eng.loop(workers=1)
    except StopLoop:
        pass
    finally:
        eng_mod.time.sleep = real_sleep


def watchdog(c):
    """F-6: with NOTIFY_SOCKET set, the main loop sends READY=1 once and WATCHDOG=1 (a datagram, path or
    abstract @ address); without it no socket is opened."""
    layer = Layer("w2f-wd", "test", "Map", 300, "x", run=lambda st: Update(time.time()), retry=60, check=600)
    saved = os.environ.pop("NOTIFY_SOCKET", None)
    try:
        for label, addr in (("path", os.path.join(tempfile.mkdtemp(prefix="w2f-notify-"), "notify")),
                            ("abstract", f"@w2f-notify-{os.getpid()}")):
            srv = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
            srv.bind("\0" + addr[1:] if addr.startswith("@") else addr)
            srv.settimeout(2)
            os.environ["NOTIFY_SOCKET"] = addr
            try:
                one_loop_iteration(eng_mod.Engine([layer]))
                got = []
                try:
                    while True:
                        srv.settimeout(0.5)
                        got.append(srv.recv(256).decode())
                except socket.timeout:
                    pass
                c.check(f"watchdog ({label}): one loop iteration sends READY=1", "READY=1" in got, str(got))
                c.check(f"watchdog ({label}): ... and WATCHDOG=1", "WATCHDOG=1" in got, str(got))
            finally:
                srv.close()
                del os.environ["NOTIFY_SOCKET"]
        # the ping is rate-limited: at most every 10 s
        addr = os.path.join(tempfile.mkdtemp(prefix="w2f-notify-"), "notify")
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        srv.bind(addr)
        os.environ["NOTIFY_SOCKET"] = addr
        try:
            n = getattr(eng_mod, "WATCHDOG_EVERY", None)
            c.check("watchdog: pings at most every 10 s", n is not None and n <= 10, repr(n))
            eng = eng_mod.Engine([layer])
            pinger = getattr(eng, "_watchdog", None)
            c.check("watchdog: Engine._watchdog(now) exists", callable(pinger))
            if pinger:
                t = time.time()
                sent = [pinger(t + dt) for dt in (0, 1, 5, 9.9, 10, 12, 20.5)]
                c.check("watchdog: a ping, then none until 10 s have passed", sent == [True, False, False, False, True, False, True],
                        str(sent))
        finally:
            srv.close()
            del os.environ["NOTIFY_SOCKET"]
        # without NOTIFY_SOCKET: no socket at all
        opened, real_sock = [], socket.socket

        def spy(*a, **k):
            opened.append(a)
            return real_sock(*a, **k)
        socket.socket = spy
        try:
            one_loop_iteration(eng_mod.Engine([layer]))
        finally:
            socket.socket = real_sock
        c.check("watchdog: without NOTIFY_SOCKET no socket is opened", not opened, str(opened))
    finally:
        if saved is not None:
            os.environ["NOTIFY_SOCKET"] = saved


def fsync_and_leftovers(c):
    """FX-F1: trusted cache writes fsync the temp before the rename (the published asset store does not);
    a kill between temp write and rename keeps the old file; at engine start .part leftovers older than an
    hour under the cache root are removed and younger ones kept."""
    from terracron_engine import layer, store
    from terracron_engine.layers import static_maps
    import numpy as np
    d = cache_dir("w2f-fsync")
    synced, real_fsync = [], os.fsync

    def spy(fd):
        synced.append(os.readlink(f"/proc/self/fd/{fd}"))
        return real_fsync(fd)
    os.fsync = spy
    try:
        static_maps._store(d / "tile.lerc", b"tile")
        layer.write_atomic(d / "run_t.npy", write=lambda tmp: np.save(tmp, np.arange(3)))
        n_cache = list(synced)
        synced.clear()
        store.put_bytes(b"w2f-asset-%f" % time.time(), "json", kind="data")
        n_asset = list(synced)
    finally:
        os.fsync = real_fsync
    c.check("fsync: static_maps cache store syncs its temp before the rename",
            any(".part" in x and "tile.lerc" in x for x in n_cache), str(n_cache))
    c.check("fsync: a write(tmp) cache file (np.save) is synced too",
            any(".part" in x and "run_t.npy" in x for x in n_cache), str(n_cache))
    c.check("fsync: the published asset store (high frequency) does not sync", not n_asset, str(n_asset))
    # a kill between temp write and rename: the temp is written and synced, the rename never happens
    q = d / "state.json"
    q.write_text("old")
    real_replace = os.replace

    def killed(a, b):
        raise KeyboardInterrupt("killed")
    os.replace = killed
    try:
        layer.write_atomic(q, "new")
    except KeyboardInterrupt:
        pass
    finally:
        os.replace = real_replace
    c.check("kill before the rename: the old file is intact", q.read_text() == "old", q.read_text())
    # a published asset that came back zero-length (power cut, no fsync) is written again, not kept forever
    data = b"w2f-zero-%f" % time.time()
    url = store.put_bytes(data, "json", kind="data")
    (store.WEB_ROOT / url).write_bytes(b"")
    store.put_bytes(data, "json", kind="data")
    c.check("put_bytes: a zero-length existing asset is rewritten", (store.WEB_ROOT / url).read_bytes() == data)
    # start-up cleanup
    sub = cache_dir("w2f-left") / "deep"
    sub.mkdir(parents=True, exist_ok=True)
    old = [sub / "a.json.123-456.part", sub / "b.npy.9-9.part.npy", cache_dir("w2f-left") / "flashes.part.npz"]
    young = sub / "c.json.77-1.part"
    keep = [sub / "partition.json", sub / "real.npy"]
    for f in old + [young] + keep:
        f.write_bytes(b"x")
    two_h = time.time() - 7200
    for f in old + keep:
        os.utime(f, (two_h, two_h))
    layer_ = Layer("w2f-clean", "test", "Map", 300, "x", run=lambda st: Update(time.time()), retry=60, check=600)
    one_loop_iteration(eng_mod.Engine([layer_]))
    c.check("start-up: .part leftovers older than an hour are removed", not any(f.exists() for f in old),
            str([f.name for f in old if f.exists()]))
    c.check("start-up: a young .part (maybe being written) is kept", young.exists())
    c.check("start-up: real cache files are kept, however old", all(f.exists() for f in keep))


def _tle_line(body):
    """body (68 chars) + the mod-10 checksum digit."""
    return body + str(sum(int(ch) if ch.isdigit() else ch == "-" for ch in body) % 10)


def _zero(path):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_bytes(b"")
    return Path(path)


class FakeH5:
    """h5py stand-in: File(path) refuses a zero-length file (as HDF5 does) and otherwise serves `arrays`."""
    def __init__(self, arrays):
        self.arrays, self.opened = arrays, []

    def File(self, path, mode="r"):
        self.opened.append(str(path))
        if Path(path).stat().st_size == 0:
            raise OSError("Unable to open file (file signature not found)")
        arrays = self.arrays

        class F:
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def __getitem__(self, k): return arrays[k]
        return F()


def zero_length_caches(c):
    """FX-F2: a zero-length (or unreadable) cache file the engine trusts is dropped and fetched again in the
    same run; the layer publishes instead of failing on every run until its key or max age changes."""
    import numpy as np
    from PIL import Image
    from terracron_engine import layer
    _fakes.stub_if_missing("h5py", "pygrib")
    load_cached = getattr(layer, "load_cached", None)
    c.check("layer.load_cached exists", callable(load_cached))
    if not callable(load_cached):
        return
    d = cache_dir("w2f-zero")
    z, key = _zero(d / "a.json"), d / "a.key"
    key.write_text("k")
    c.check("load_cached: a zero-length file gives None", load_cached(z, lambda p: json.loads(p.read_text())) is None)
    _zero(z); key.write_text("k")
    load_cached(z, lambda p: json.loads(p.read_text()), key)
    c.check("load_cached: the bad file and its key are deleted", not z.exists() and not key.exists())
    (d / "b.json").write_text('{"x": 1}')
    c.check("load_cached: a good file loads", load_cached(d / "b.json", lambda p: json.loads(p.read_text())) == {"x": 1})
    c.check("load_cached: a missing file gives None", load_cached(d / "nope.json", lambda p: 1) is None)
    real_get, real_json = net.get, net.get_json
    calls = []
    try:
        # volcanoes: the cached Holocene list
        from terracron_engine.layers import volcanoes
        _zero(cache_dir("gvp") / "holocene.json")
        real_wfs, real_weekly = volcanoes._holocene_from_wfs, volcanoes._weekly
        volcanoes._holocene_from_wfs = lambda: (calls.append("wfs"), json.loads(json.dumps(
            {"fetched": time.time(), "version": None,
             "volcanoes": [{"vn": 1, "name": "A", "country": "X", "lat": 1.0, "lon": 2.0, "year": 2021}]})))[1]
        volcanoes._weekly = lambda st: st.setdefault("weekly", (time.time(), []))
        try:
            u = volcanoes.volcanoes({})
            c.check("zero-length holocene.json: refetched and published",
                    "wfs" in calls and sum(len(x["points"]) for x in u.sets.values()) >= 1, str(calls))
        except Exception as ex:
            c.check("zero-length holocene.json: refetched and published", False, f"{type(ex).__name__}: {ex}")
        finally:
            volcanoes._holocene_from_wfs, volcanoes._weekly = real_wfs, real_weekly
        # quakes: the rendered plate image
        from terracron_engine.layers import quakes
        st = cache_dir("static")
        (st / "PB2002_boundaries.json").write_text(json.dumps(
            {"features": [{"geometry": {"type": "LineString", "coordinates": [[0, 0], [10, 10]]}}]}))
        _zero(st / "faults.png")
        net.get_json = lambda url, *a, **k: json.loads(json.dumps(FEED))
        try:
            u = quakes.quakes({})
            c.check("zero-length faults.png: re-rendered and published", u.image is not None and not u.problems, str(u.problems))
        except Exception as ex:
            c.check("zero-length faults.png: re-rendered and published", False, f"{type(ex).__name__}: {ex}")
        for n in ("faults.png", "PB2002_boundaries.json"):
            (st / n).unlink(missing_ok=True)
        # static_maps: any cached download
        from terracron_engine.layers import static_maps
        q = _zero(cache_dir("w2f-zero") / "routes.dat")
        net.get = lambda url, *a, **k: (calls.append(url), b"fresh")[1]
        try:
            got = static_maps._download(q, "https://example.org/routes.dat", 86400)
            c.check("zero-length static_maps cache: refetched", got == b"fresh" and q.read_bytes() == b"fresh", repr(got))
        except Exception as ex:
            c.check("zero-length static_maps cache: refetched", False, f"{type(ex).__name__}: {ex}")
        q.write_bytes(b"not a png")                    # non-empty but fails its check: dropped on the first serve
        calls.clear()
        try:                                           # the fake refetch is not a PNG either: it raises after the GET
            static_maps._download(q, "https://example.org/x.png", 86400, check=lambda b: Image.open(__import__("io").BytesIO(b)).load())
        except Exception:
            pass
        c.check("unparsable static_maps cache: refetched once", calls == ["https://example.org/x.png"], str(calls))
        # orbits: a cached TLE set
        from terracron_engine.layers import orbits
        l1 = _tle_line("1 25544U 98067A   26329.50000000  .00016717  00000-0  10270-3 0  999")
        l2 = _tle_line("2 25544  51.6400 208.9163 0006317  69.9862  25.2906 15.50000000 1234")
        _zero(cache_dir("celestrak") / "catnr_25544.tle")
        (cache_dir("celestrak") / "catnr_25544.next_try").unlink(missing_ok=True)
        net.get = lambda url, *a, **k: f"ISS (ZARYA)\n{l1}\n{l2}\n".encode()
        try:
            sets, prob = orbits.dataset("CATNR=25544")
            c.check("zero-length TLE cache: refetched", 25544 in sets, f"{sets} {prob}")
        except Exception as ex:
            c.check("zero-length TLE cache: refetched", False, f"{type(ex).__name__}: {ex}")
        # GFS: a cached field and the cached index
        from terracron_engine.layers import _gfs
        run = _gfs.Run("https://example.org/gfs.t00z.pgrb2.0p25.f003", datetime(2026, 11, 25, 0), 3)
        gd = cache_dir("gfs")
        name = sorted(_gfs.FIELDS)[0]
        _zero(gd / f"{run.key}_{name}.npy")
        _zero(gd / f"{run.key}.idx")
        idx = f"1:0:d=x:{_gfs.FIELDS[name]}:anl:\n2:100:d=x:OTHER:anl:\n".encode()
        net.get = lambda url, *a, **k: idx if url.endswith(".idx") else b"m" * 100
        real_decode = _gfs._decode
        _gfs._decode = lambda msg: np.ones((2, 2), np.float32)
        try:
            out = _gfs.fields(run, name)
            c.check("zero-length GFS .npy and .idx: refetched", out[name].shape == (2, 2) and (gd / f"{run.key}.idx").stat().st_size > 0,
                    str(out))
        except Exception as ex:
            c.check("zero-length GFS .npy and .idx: refetched", False, f"{type(ex).__name__}: {ex}")
        finally:
            _gfs._decode = real_decode
        # RTOFS static grid
        from terracron_engine.layers import _oceans_rtofs as rt
        _zero(cache_dir("rtofs") / "grid.npz")
        real_build, rt._grid = rt._build_grid, None
        rt._build_grid = lambda url: {"reg_lats": np.zeros(2), "lon0": np.float64(0), "p0": np.zeros(2), "look": np.zeros(2)}
        try:
            g = rt.grid("https://example.org/rtofs")
            c.check("zero-length rtofs grid.npz: rebuilt", "look" in g, str(g))
        except Exception as ex:
            c.check("zero-length rtofs grid.npz: rebuilt", False, f"{type(ex).__name__}: {ex}")
        finally:
            rt._build_grid, rt._grid = real_build, None
        # lightning: the flash store
        from terracron_engine.layers import lightning
        (cache_dir("glm") / "store.json").write_text(json.dumps({"done": [], "sub": {}, "newest": {}}))
        _zero(cache_dir("glm") / "flashes.npz")
        try:
            lightning._load_disk()
            c.check("zero-length glm flashes.npz: start empty", len(lightning._store["flashes"]["lat"]) == 0)
        except Exception as ex:
            c.check("zero-length glm flashes.npz: start empty", False, f"{type(ex).__name__}: {ex}")
        # ham zones GeoJSON (fresh by mtime, but empty) and validators
        from terracron_engine.layers import ham_grids
        fname = ham_grids.ZONE_SETS[0][1]
        _zero(cache_dir("hamzones") / f"{fname}.geojson")
        _zero(cache_dir("hamzones") / f"{fname}.validators.json")
        gj = b'{"type": "FeatureCollection", "features": []}'
        net.get = lambda url, *a, **k: (calls.append(url), gj)[1]
        calls.clear()
        try:
            pth = ham_grids._zones_file(fname)
            c.check("zero-length ham zones GeoJSON: refetched", calls and pth.read_bytes() == gj, str(calls))
        except Exception as ex:
            c.check("zero-length ham zones GeoJSON: refetched", False, f"{type(ex).__name__}: {ex}")
        # power plants CSV
        from terracron_engine.layers import infrastructure
        import io as _io
        import zipfile
        buf = _io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr(infrastructure.GPPD_CSV, "name,primary_fuel,capacity_mw,latitude,longitude\nA,Solar,5,1,2\n")
        _zero(cache_dir("gppd") / infrastructure.GPPD_CSV)
        _zero(cache_dir("gppd") / "validators.json")
        net.get = lambda url, *a, **k: buf.getvalue()
        try:
            pth = infrastructure._gppd_csv()
            c.check("zero-length GPPD CSV: refetched", "primary_fuel" in pth.read_text(), pth.read_text()[:60])
        except Exception as ex:
            c.check("zero-length GPPD CSV: refetched", False, f"{type(ex).__name__}: {ex}")
        # tide stations and predictions
        from terracron_engine.layers import oceans
        _zero(cache_dir("tides") / "stations.json")
        net.get = lambda url, *a, **k: json.dumps({"stations": [{"id": "1", "name": "A", "lat": 10.0, "lng": 20.0,
                                                                  "tidal": True}]}).encode()
        try:
            stations = oceans._tide_stations()
            c.check("zero-length tide stations.json: refetched", len(stations) == 1, str(stations))
        except Exception as ex:
            c.check("zero-length tide stations.json: refetched", False, f"{type(ex).__name__}: {ex}")
        loadp = getattr(oceans, "_load_predictions", None)
        _zero(cache_dir("tides") / "predictions.json")
        c.check("zero-length tide predictions.json: start empty", callable(loadp) and loadp(cache_dir("tides") / "predictions.json") == {})
        # GMGSI satellite file with a matching key
        from terracron_engine.layers import satellite
        sd = cache_dir("gmgsi")
        _zero(sd / "LW.nc")
        (sd / "LW.key").write_text("GMGSI_LW/k.nc")
        fake = FakeH5({"data": np.ones((1, 2, 3), np.float32), "lat": np.zeros((2, 3)), "lon": np.array([[0.0, 1.0, 2.0]]),
                       "time": np.array([1.7e9])})
        real_h5, real_key, real_gaps = satellite.h5py, satellite._latest_key, satellite.gaps
        satellite.h5py, satellite._latest_key = fake, lambda product, now=None: "GMGSI_LW/k.nc"
        satellite.gaps = lambda a: np.zeros(a.shape, bool)
        net.get = lambda url, *a, **k: b"HDF5 body"
        try:
            out = satellite._load("LW")
            c.check("zero-length GMGSI .nc with its key: refetched", out[-1] == "GMGSI_LW/k.nc" and (sd / "LW.nc").read_bytes() == b"HDF5 body")
        except Exception as ex:
            c.check("zero-length GMGSI .nc with its key: refetched", False, f"{type(ex).__name__}: {ex}")
        finally:
            satellite.h5py, satellite._latest_key, satellite.gaps = real_h5, real_key, real_gaps
        # GEOS-CF file with a matching key
        from terracron_engine.layers import _air_sources as src
        run = datetime(2026, 10, 6, 12, tzinfo=timezone.utc)
        valid = datetime(2026, 10, 7, 4, 30, tzinfo=timezone.utc)
        ad = cache_dir("geos_cf")
        url = f"{src.PORTAL}/fcst/Y{run:%Y}/M{run:%m}/D{run:%d}/" + src.AQC_FILE.format(run=run, valid=valid)
        _zero(ad / "aqc.nc4")
        (ad / "aqc.key").write_text(url)
        arr = {v: np.ones((1, 1, 721, 1440), np.float32) for v in src.AQC_VARS}
        arr.update(lat=np.array([-90.0, -89.75]), lon=np.array([-180.0, -179.75]))
        saved = (src.current_valid, src._run_from_ctl, src.h5py)
        src.current_valid, src._run_from_ctl = (lambda now=None: valid), (lambda: (run, run))
        src.h5py = FakeH5(arr)
        net.get = lambda url, *a, **k: b"nc4 body"
        try:
            grids, v, k, r = src.geoscf_grids()
            c.check("zero-length GEOS-CF .nc4 with its key: refetched", r == run and (ad / "aqc.nc4").read_bytes() == b"nc4 body",
                    str(r))
        except Exception as ex:
            c.check("zero-length GEOS-CF .nc4 with its key: refetched", False, f"{type(ex).__name__}: {ex}")
        finally:
            src.current_valid, src._run_from_ctl, src.h5py = saved
    finally:
        net.get, net.get_json = real_get, real_json


def load_cached_scope(c):
    """N4: load_cached drops the file only for zero length or a format / decoding error of the file itself
    (EOFError, ValueError, a bad zip, an OSError without errno as h5py / PIL raise for a damaged file); any
    other error (a code bug, an upstream format change, EMFILE / EIO) is raised and the copy is kept."""
    import errno
    import zipfile
    from PIL import UnidentifiedImageError
    from terracron_engine.layer import load_cached
    d = cache_dir("w2f-scope")

    def run(exc):
        f, k = d / "f.bin", d / "f.key"
        f.write_bytes(b"good copy")
        k.write_text("k")

        def load(p):
            raise exc
        try:
            got, raised = load_cached(f, load, k), None
        except BaseException as ex:
            got, raised = None, ex
        return got, raised, f.exists() and k.exists()
    for label, exc in (("EOFError", EOFError("No data left in file")), ("ValueError", ValueError("bad json")),
                       ("bad zip", zipfile.BadZipFile("not a zip")),
                       ("PIL format", UnidentifiedImageError("cannot identify image file")),
                       ("h5py signature", OSError("Unable to open file (file signature not found)"))):
        got, raised, kept = run(exc)
        c.check(f"load_cached: {label} drops the copy and its key", got is None and raised is None and not kept,
                f"raised={raised!r} kept={kept}")
    for label, exc in (("KeyError (code bug / format change)", KeyError("CO")), ("EMFILE", OSError(errno.EMFILE, "Too many open files")),
                       ("EIO", OSError(errno.EIO, "Input/output error")), ("TypeError", TypeError("bug"))):
        got, raised, kept = run(exc)
        c.check(f"load_cached: {label} is raised and the copy kept", raised is exc and kept, f"raised={raised!r} kept={kept}")


class OwnedLock:
    """threading.Lock that remembers which thread holds it."""
    def __init__(self):
        self._l, self.owner = threading.Lock(), None

    def acquire(self, *a, **k):
        ok = self._l.acquire(*a, **k)
        if ok:
            self.owner = threading.get_ident()
        return ok

    def release(self):
        self.owner = None
        self._l.release()

    def locked(self):
        return self._l.locked()

    __enter__ = acquire

    def __exit__(self, *a):
        self.release()


def manifest_no_fsync(c):
    """N5: the manifest write does not fsync, and no fsync runs while the engine lock or the manifest flock is
    held, from the main scheduling loop or from a job's publish (a slow disk must not stall the watchdog loop)."""
    import contextlib
    from terracron_engine import layer, store
    flock_owner = set()
    real_lock = store.manifest_lock

    @contextlib.contextmanager
    def lock_spy():
        with real_lock():
            flock_owner.add(threading.get_ident())
            try:
                yield
            finally:
                flock_owner.discard(threading.get_ident())
    seen, real_fsync = [], os.fsync
    eng = None

    def spy(fd):
        me = threading.get_ident()
        seen.append({"main": threading.current_thread() is threading.main_thread(),
                     "engine_lock": bool(eng and eng.lock.owner == me), "flock": me in flock_owner})
        return real_fsync(fd)

    def run(state):                                  # a job that writes a trusted cache file (that one may fsync)
        layer.write_atomic(cache_dir("w2f-n5") / "state.json", "{}")
        return Update(time.time(), points=[{"lat": 1, "lon": 2}])
    os.fsync, store.manifest_lock = spy, lock_spy
    try:
        store.write_manifest({"layers": {}})
        c.check("manifest write does not fsync", not seen, str(seen))
        seen.clear()
        eng = eng_mod.Engine([Layer("w2f-n5", "test", "Map", 300, "x", run=run, retry=60, check=600)])
        eng.lock = OwnedLock()
        one_loop_iteration(eng)                      # leaves the pool only after the job (and its publish) finished
        eng.publish()
    finally:
        os.fsync, store.manifest_lock = real_fsync, real_lock
    c.check("the job's cache write still fsyncs (outside the locks)",
            any(not x["main"] and not x["flock"] and not x["engine_lock"] for x in seen), str(seen))
    c.check("no fsync while the engine lock or manifest flock is held", not any(x["flock"] or x["engine_lock"] for x in seen),
            str(seen))
    c.check("no fsync from the main scheduling loop", not any(x["main"] for x in seen), str(seen))


def main():
    c = Checks()
    backoff(c)
    download_limits(c)
    atomic_writes(c)
    plates_bad_body(c)
    solar_partial(c)
    watchdog(c)
    fsync_and_leftovers(c)
    zero_length_caches(c)
    load_cached_scope(c)
    manifest_no_fsync(c)
    return c.done()


def test_wave2_f():                                  # so pytest can run this file too
    assert main() == 0


if __name__ == "__main__":
    sys.exit(main())
