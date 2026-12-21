"""TerraCron layer engine.

  python -m terracron_engine run            service loop (systemd: terracron-engine.service)
  python -m terracron_engine once [ID ...]  update the given layers (default: all) now, then exit
  python -m terracron_engine list           list layers

Every layer is fetched on its own schedule, rendered into the map grid and
published to <web root>/layers (content-addressed assets + manifest.json).
A failing layer keeps its last good data; its error and data age are shown on
status.html. When the engine's own code changes on disk (a deploy), the loop
exits cleanly and systemd starts the new code.
"""
import hashlib
import json
import logging
import os
import random
import socket
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import store
from .layer import Unchanged, clean_leftovers
from .layer_ids import canon, canon_keys
from .layers import ALL, BROKEN

log = logging.getLogger("terracron")
PKG = Path(__file__).parent
GC_EVERY = 1800
SOAK_EVERY = 60
SOAK_RULE = "attributed-1"      # how stale minutes are counted; a new rule starts the soak over
# A layer whose data_time MEANING changed has a soak history that no longer compares (its worst ratio and late
# minutes were measured against another clock); change its tag and just that layer's figures start over.
LAYER_SOAK_TAG = {"nws-alerts": "poll-time-1"}      # nws-alerts: data_time = last good poll (was: the feed's change stamp)
LIVE_SILENT_S = 300             # live bus heartbeat missing this long = the bus is not running
RESTART_RECHECK_S = 60          # new code on disk but not yet importable: look again this often
IMPORT_CHECK_TIMEOUT_S = 90
WATCHDOG_EVERY = 10            # s between systemd watchdog pings from the main loop (WatchdogSec= must be well above
                                # the longest loop iteration: up to IMPORT_CHECK_TIMEOUT_S while new code is checked)
BACKOFF_CAP_S = 6 * 3600        # most a failing layer waits between attempts
BACKOFF_JITTER = 0.10           # +-10 %, so layers that failed together (one upstream down) do not retry together


def code_signature(pkg=None):
    """Hash of the engine's .py file list and contents (None while the package is missing
    or unreadable, e.g. for a moment during a directory swap by a deploy). Not the newest
    mtime: rsync -t keeps source mtimes, so a removed module or older files left the
    mtime unchanged and the engine kept serving the old code."""
    pkg = Path(pkg or PKG)
    if not pkg.is_dir():
        return None
    h, n = hashlib.sha256(), 0
    try:
        for p in sorted(pkg.rglob("*.py")):
            h.update(p.relative_to(pkg).as_posix().encode() + b"\0" + p.read_bytes() + b"\0")
            n += 1
    except OSError:
        return None
    return h.hexdigest() if n else None


def modules_broken_in(root, timeout=IMPORT_CHECK_TIMEOUT_S):
    """{module: error} for the layer modules that fail to import from the code under `root`
    (the directory that holds terracron_engine/). Runs in a subprocess so this process keeps its
    own modules. A package that cannot be imported at all is {"terracron_engine": error}."""
    code = "import json, sys; from terracron_engine import layers; sys.stdout.write('\\n' + json.dumps(layers.BROKEN))"
    try:
        r = subprocess.run([sys.executable, "-c", code], cwd=str(root), capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as ex:
        return {"terracron_engine": f"import check did not finish: {type(ex).__name__}"}
    if r.returncode != 0:
        tail = (r.stderr.strip().splitlines() or ["import failed"])[-1]
        return {"terracron_engine": tail}
    try:
        return json.loads(r.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        return {"terracron_engine": "import check printed nothing usable"}


def code_change_blockers(root, known_broken):
    """Layer modules that would be dropped by a restart into the code under `root`: they
    fail to import there and were not already broken in the running process."""
    return {m: e for m, e in modules_broken_in(root).items() if m not in known_broken}


def version():
    try:
        return (PKG.parent / "VERSION").read_text().strip()
    except OSError:
        return "dev"


def publish_parts(part):
    """Publish the asset fields of an Update (or a set dict); return manifest fields."""
    get = part.get if isinstance(part, dict) else lambda k: getattr(part, k, None)
    out = {}
    if get("image") is not None:
        out["image"] = store.put_image(get("image"))
    for k in ("points", "shapes", "panel"):
        if get(k) is not None:
            out[k] = store.put_json(get(k))
    if get("legend") is not None:
        out["legend"] = get("legend")
    return out


def sd_notify(msg):
    """Send `msg` (READY=1, WATCHDOG=1) to systemd's NOTIFY_SOCKET; False when unset or unreachable. Standard
    library only: one datagram to the socket path, or to the abstract-namespace name for an "@..." address."""
    addr = os.environ.get("NOTIFY_SOCKET")
    if not addr:
        return False
    if addr[0] == "@":
        addr = "\0" + addr[1:]
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM | socket.SOCK_CLOEXEC) as s:
            s.connect(addr)
            s.sendall(msg.encode())
        return True
    except OSError as ex:                   # logged once, not every 10 s
        (log.debug if getattr(sd_notify, "warned", False) else log.warning)("sd_notify %s failed: %s", msg, ex)
        sd_notify.warned = True
        return False


def backoff_delay(l, fails, rnd=random.random):
    """Seconds before the next attempt after `fails` failures in a row: l.retry, then doubled each time, capped
    at l.check_every() (a failing layer is never polled slower than a healthy one) and at BACKOFF_CAP_S, but
    never below l.retry. Jittered +-BACKOFF_JITTER, reflected at both bounds (the first retry only lengthens, the
    capped one only shortens), so the bounds hold and layers that failed together still spread out."""
    cap = max(l.retry, min(BACKOFF_CAP_S, l.check_every()))
    base = min(cap, l.retry * 2 ** max(0, min(fails - 1, 30)))
    jit = (2 * rnd() - 1) * BACKOFF_JITTER * base
    d = base + jit
    if d > cap:
        d = cap - abs(jit)
    if d < l.retry:
        d = l.retry + abs(jit)
    return min(d, cap)


def _fetched(entry):
    return (entry.get("status") or {}).get("fetched") or 0


class Engine:
    def __init__(self, layers):
        self.layers = {l.id: l for l in layers}
        self.man = store.read_manifest()
        # a manifest written before the ids became slugs keeps its entries (and the images they point at)
        # under the new keys, instead of every layer disappearing until it has been rendered again
        self.man["layers"] = {canon(k): v for k, v in self.man.get("layers", {}).items() if canon(k) in self.layers}
        # what the previous run used as each layer's budget (before _entry overwrites cadence / latency)
        previous = {lid: e.get("budget") or 2 * e["cadence"] + (e.get("latency") or 0)
                    for lid, e in self.man["layers"].items() if e.get("cadence")}
        self.man["engine"] = {"version": version(), "started": time.time()}
        # Exit check: 48 h with no stale minute the engine caused. Minutes a source was
        # late in publishing are counted apart (late_min) and do not fail it. Survives
        # engine restarts; starts over when the layer set or the counting rule changes,
        # so the 48 h always cover every current layer under the current rule.
        soaked = sorted(lid for lid, l in self.layers.items() if l.kind != "client")
        old = self.man.get("soak") or {}
        if old:
            old = dict(old, layers=sorted(canon(x) for x in old.get("layers") or []),
                       **{k: canon_keys(old.get(k) or {}) for k in ("worst", "stale_min", "late_min", "budget", "rebudgeted", "tags")})
            self.man["soak"] = old
        if old.get("layers") != soaked or old.get("rule") != SOAK_RULE:
            self.man["soak"] = {"since": time.time(), "layers": soaked, "rule": SOAK_RULE,
                                "worst": {}, "stale_min": {}, "late_min": {},
                                "budget": {lid: self.layers[lid].budget() for lid in soaked}, "rebudgeted": {},
                                "tags": dict(LAYER_SOAK_TAG)}
        else:
            self._rebudget(self.man["soak"], previous)
        self.lock = threading.Lock()
        self.state = {lid: {} for lid in self.layers}
        self.due = {lid: (0.0 if l.run else float("inf")) for lid, l in self.layers.items()}
        self.running = set()
        self.fails = {lid: 0 for lid in self.layers}     # failures in a row (memory only: a restart starts fresh)
        self.last_ping = None                            # last systemd watchdog ping (None = READY=1 not sent yet)
        for l in layers:
            self._entry(l)

    def _rebudget(self, soak, previous, now=None):
        """Keep the soak history consistent when a layer's budget changed (a retuned cadence / latency, or
        a new freshness rule): every worst-ratio is age / budget, so the stored ones are converted exactly
        to the new budget, and the layer's late minutes (counted against the old budget) start over. Its
        stale minutes are kept: they are the engine's own failures and a retune must not forgive them."""
        now = now or time.time()
        recorded = soak.setdefault("budget", {})
        changed = soak.setdefault("rebudgeted", {})
        tags = soak.setdefault("tags", {})
        for lid, l in self.layers.items():
            if l.kind == "client":                               # computed in the browser: no data age, not in the soak
                continue
            new = l.budget()
            old = recorded.get(lid) or previous.get(lid)
            if tags.get(lid) != LAYER_SOAK_TAG.get(lid) and lid in soak["worst"]:
                soak["worst"].pop(lid, None)                      # its clock changed: the old ratios are another measure
                soak["late_min"].pop(lid, None)
                changed[lid] = now
                log.info("%s data_time meaning changed: soak worst and late minutes restarted", lid)
            elif old and abs(old - new) > 1:
                if lid in soak["worst"]:
                    soak["worst"][lid] = round(soak["worst"][lid] * old / new, 3)
                soak["late_min"].pop(lid, None)
                changed[lid] = now
                log.info("%s budget %.1f h -> %.1f h: soak worst rescaled, late minutes restarted", lid, old / 3600, new / 3600)
            recorded[lid] = new
            if lid in LAYER_SOAK_TAG:
                tags[lid] = LAYER_SOAK_TAG[lid]

    def _entry(self, l):
        e = self.man["layers"].setdefault(l.id, {})
        e.update(id=l.id, name=l.name, group=l.group, order=l.order, z=l.z, credit=l.credit,
                 opacity=l.opacity, cadence=l.cadence, latency=l.latency, budget=l.budget(), kind=l.kind)
        for k in ("set_mode", "config"):
            if getattr(l, k):
                e[k] = getattr(l, k)
        if l.uses:
            e["uses"] = list(l.uses)
        e.setdefault("status", {})
        return e

    def live_status(self, lid, data_time, note=None, error=None):
        """Called by live-bus collectors: record the newest event they delivered."""
        with self.lock:
            st = self.man["layers"][lid]["status"]
            if data_time:
                st["data_time"] = max(data_time, st.get("data_time") or 0)
            st.update(checked=time.time(), error=error)
            if note is not None:
                st["note"] = note

    def publish(self, only=None):
        """Write the manifest. The service (`only` None) and `once` runs all write the same file, so
        every write is read-merge-write under a file lock. `only` (a set of layer ids) puts just those
        entries over the manifest on disk. A full write keeps, for each layer, whichever of the disk
        entry and ours was fetched last, and adopts the disk entry when it is newer (a `once` run
        updated that layer meanwhile)."""
        with self.lock, store.manifest_lock():
            disk = store.read_manifest()
            disk.setdefault("layers", {})
            if only is None:
                for lid, mine in list(self.man["layers"].items()):
                    theirs = disk["layers"].get(lid)
                    if theirs is not None and _fetched(theirs) > _fetched(mine):
                        self.man["layers"][lid] = theirs           # adopt the newer entry
                    else:
                        disk["layers"][lid] = mine
                for lid in [k for k in disk["layers"] if k not in self.layers]:
                    del disk["layers"][lid]                        # a layer this build no longer has
                for k in self.man:
                    if k != "layers":
                        disk[k] = self.man[k]
            else:
                for lid in only:
                    disk["layers"][lid] = self.man["layers"][lid]
                disk["engine"] = self.man["engine"]
                disk.setdefault("soak", self.man.get("soak"))
            store.write_manifest(disk)

    def run_one(self, l):
        """Run one layer and publish its Update. Never raises: whatever goes wrong
        (the layer, storing its assets, a full disk) is logged, shown in the layer's
        status.error, and retried after l.retry, doubling on each failure in a row
        (backoff_delay); self.due is always moved on, so a broken layer is never
        resubmitted every loop tick. status.fail_count / retry_at show the backoff.

        The layer works on a copy of its state. After a failed publish the copy is
        dropped, so the retry starts from the state the last good publish left (a
        layer that had already recorded "seen this file" would otherwise answer
        "unchanged" and sit on old data). Nested containers a layer mutates in place
        are not rolled back, and state set by a run that failed or was Unchanged is
        kept (throttles, caches)."""
        started = time.time()
        delay = l.retry
        live = self.state[l.id]
        work = dict(live)
        with self.lock:                  # a layer that skips a render for unchanged input renders again if its files are gone
            work["_assets_ok"] = store.assets_present(self.man["layers"][l.id])

        def commit():
            live.clear()
            live.update(work)
        try:
            try:
                up = l.run(work)
            except Unchanged as un:
                commit()
                with self.lock:
                    st = self.man["layers"][l.id]["status"]
                    st.update(checked=started, error=None)
                    fresh = self.freshness(l, st, time.time())[0]      # a fetch that works again is not "error" any more
                    if fresh:
                        st["fresh"] = fresh
                delay = un.again or l.check_every()
                self.fails[l.id] = 0
                return "unchanged"
            except Exception:
                commit()
                raise
            assets = publish_parts(up)
            if up.sets is not None:
                assets["sets"] = {name: {"label": part.get("label", name), **publish_parts(part)}
                                  for name, part in up.sets.items()}
            if up.anim is not None:
                assets["anim"] = store.materialize(up.anim)
            if up.extra:
                assets.update(store.materialize(up.extra))
            files = {name: store.put_bytes(data, ext) for name, (data, ext) in up.files.items()}
            with self.lock:
                e = self.man["layers"][l.id]
                e.update(assets)
                if files:
                    e["files"] = files
                e["status"] = {"data_time": up.data_time, "fetched": time.time(), "checked": started,
                               "error": None, "render_ms": round((time.time() - started) * 1000),
                               "note": up.note, "problems": list(up.problems or [])}
                e["status"]["fresh"] = self.freshness(l, e["status"], time.time())[0]   # new data can still be old
            commit()
            delay = up.again or l.check_every()
            self.fails[l.id] = 0
            log.info("%s %s updated (data %s, %d ms)", l.id, l.name,
                     time.strftime("%Y-%m-%d %H:%M:%SZ", time.gmtime(up.data_time)),
                     self.man["layers"][l.id]["status"]["render_ms"])
            return "updated"
        except Exception as ex:          # one broken layer or upstream must not stop the others
            msg = f"{type(ex).__name__}: {ex}"
            self.fails[l.id] = self.fails.get(l.id, 0) + 1
            delay = backoff_delay(l, self.fails[l.id])
            log.warning("%s %s failed (%d in a row, next try in %d s): %s", l.id, l.name, self.fails[l.id], delay, msg)
            with self.lock:
                st = self.man["layers"][l.id]["status"]
                st.update(checked=started, error=msg, error_time=time.time())
                fresh = self.freshness(l, st, time.time())[0]      # data inside its budget no longer reads "ok"
                if fresh:
                    st["fresh"] = fresh
            return "error: " + msg
        finally:
            self.due[l.id] = time.time() + delay
            with self.lock:
                st = self.man["layers"][l.id]["status"]
                st.update(fail_count=self.fails.get(l.id, 0), retry_at=self.due[l.id] if self.fails.get(l.id) else None)

    def start_live(self):
        """Live bus (SSE server + collectors + settings API), if the live package is present."""
        try:
            from . import live
        except ImportError:
            return
        try:
            live.start(self)
        except Exception as ex:           # the map layers keep working without the live bus
            log.error("live bus failed to start: %s: %s", type(ex).__name__, ex)

    @staticmethod
    def freshness(l, st, now):
        """(fresh, ratio), ratio = data age / l.budget(). Within the budget: "ok", or "error" when the last
        fetch failed (the data on show is one or more updates old and the next one is not coming until the
        fetch works). Past the budget: "late" when the engine is doing its part (checked on schedule, the
        last fetch and every part of it worked, so the source has published nothing newer) or "stale" when
        it is not: an error, a failing part (st.problems: a layer serving cached data while its own fetch
        fails), or no check."""
        t = st.get("data_time")
        if not t or l.kind == "client":
            return None, 0.0
        ratio = (now - t) / l.budget()
        if ratio <= 1:
            return ("error" if st.get("error") else "ok"), ratio
        checked = st.get("checked") or 0
        grace = LIVE_SILENT_S if l.kind == "live" else 2 * l.check_every() + 120
        ours = st.get("error") or st.get("problems") or now - checked > grace
        return ("stale" if ours else "late"), ratio

    def soak_tick(self, count=True):
        """Every minute: mark each layer ok / late / stale in its status (status page,
        legends), and once the start-up minutes are over, count the soak."""
        now, soak = time.time(), self.man["soak"]
        with self.lock:
            for lid, l in self.layers.items():
                st = self.man["layers"][lid]["status"]
                fresh, ratio = self.freshness(l, st, now)
                if fresh is None:
                    continue
                st["fresh"] = fresh
                if not count:
                    continue
                soak["worst"][lid] = round(max(soak["worst"].get(lid, 0.0), ratio), 3)
                if fresh in ("stale", "late"):       # "error" = inside the budget: the data is not stale yet
                    key = "stale_min" if fresh == "stale" else "late_min"
                    soak[key][lid] = soak[key].get(lid, 0) + SOAK_EVERY // 60

    def _job(self, l):
        try:
            self.run_one(l)
            self.publish()
        except Exception as ex:          # nobody reads a pool future: log it here
            log.error("manifest write after %s %s failed: %s: %s", l.id, l.name, type(ex).__name__, ex)
        finally:
            self.running.discard(l.id)

    def dispatch_due(self, light_pool, heavy_pool, now=None):
        """Submit every layer that is due and not already running; returns how many.
        Heavy (big-raster) layers go to heavy_pool, which has ONE worker, so they run one
        at a time without ever occupying a light_pool worker: lightning, DRAP and quakes
        are never queued behind a start-up or GFS-turnover pile of renders."""
        now = time.time() if now is None else now
        n = 0
        for lid, l in self.layers.items():
            if lid not in self.running and now >= self.due[lid]:
                self.running.add(lid)
                (heavy_pool if l.heavy else light_pool).submit(self._job, l)
                n += 1
        return n

    def _watchdog(self, now):
        """From the main scheduling loop only (a side thread would keep pinging while this loop hangs): READY=1
        the first time, then WATCHDOG=1 at most every WATCHDOG_EVERY s. Nothing at all without NOTIFY_SOCKET.
        True when a WATCHDOG=1 went out."""
        if not os.environ.get("NOTIFY_SOCKET"):
            return False
        if self.last_ping is None:
            sd_notify("READY=1")
        elif now - self.last_ping < WATCHDOG_EVERY:
            return False
        self.last_ping = now
        # This detects a hung scheduling loop, not a hung worker: layer work runs in the pools, so one stuck
        # job cannot stop the pings. A worker stuck in a download is ended by net.get's deadline (F-2) instead,
        # which fails that one layer (status.error, backoff) rather than restarting the whole engine.
        return sd_notify("WATCHDOG=1")

    def loop(self, workers=3):
        sig = code_signature()
        last_gc = last_soak = recheck_at = 0.0
        n = clean_leftovers()                   # temps a killed run left in the cache (never a young one)
        if n:
            log.info("removed %d leftover .part files from the cache", n)
        self.start_live()
        self.publish()
        with ThreadPoolExecutor(workers) as ex, ThreadPoolExecutor(1) as heavy_ex:
            while True:
                now = time.time()
                self._watchdog(now)
                self.dispatch_due(ex, heavy_ex, now)
                if now - last_soak >= SOAK_EVERY:
                    # the soak skips the first 5 min: layers are still filling
                    self.soak_tick(count=now - self.man["engine"]["started"] > 300)
                    self.publish()
                    last_soak = now
                if now - last_gc > GC_EVERY:
                    with self.lock:
                        n = store.gc(self.man)
                    if n:
                        log.info("gc removed %d old assets", n)
                    last_gc = now
                now_sig = code_signature()
                if now_sig is not None and now_sig != sig and now >= recheck_at:
                    # A deploy is copying files (or pip has not finished): restarting into code
                    # with a module that cannot import would drop its layers from the manifest and
                    # restart the 48 h soak. Keep running the current code and look again.
                    blockers = code_change_blockers(PKG.parent, set(BROKEN))
                    if blockers:
                        log.warning("engine code changed on disk but not restarting yet; cannot import: %s",
                                    "; ".join(f"{m}: {e}" for m, e in sorted(blockers.items())))
                        recheck_at = time.time() + RESTART_RECHECK_S
                    else:
                        log.info("engine code changed on disk; exiting so systemd starts the new version")
                        while self.running:
                            self._watchdog(time.time())     # still alive while the last jobs finish
                            time.sleep(1)
                        return 0
                time.sleep(5)


def main(argv):
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s", stream=sys.stdout)
    cmd = argv[0] if argv else "run"
    if cmd == "list":
        for l in ALL:
            print(f"{l.id:<24} {l.kind:<6} {l.group:<14} {l.name:<40} every {l.cadence}s  {l.credit}")
        return 0
    if cmd == "once":
        want = {canon(a) for a in argv[1:]}      # a legacy catalog number works too
        eng = Engine(ALL)
        rc, ran = 0, set()
        for l in ALL:
            if (want and l.id not in want) or not l.run:
                continue
            res = eng.run_one(l)
            ran.add(l.id)
            print(f"{l.id:<24} {l.name}: {res}")
            rc |= res.startswith("error")
        try:
            eng.publish(only=ran | {l.id for l in ALL if not l.run})
        except Exception as ex:          # a full disk must end `once` with a logged error, not a traceback
            log.error("manifest write failed: %s: %s", type(ex).__name__, ex)
            rc = 1
        return rc
    if cmd == "run":
        return Engine(ALL).loop()
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
