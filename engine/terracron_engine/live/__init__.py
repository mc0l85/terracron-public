"""Live bus: an SSE server with control-page settings, plus the collectors
for the event-stream layers (FT-8, WSPR, DX spotting, POTA, SOTA, NWS alerts).

Engine.start_live() calls start(engine); everything runs in daemon threads and
nothing here can stop or block the engine. standalone() runs the same thing
without the engine (tests, smoke runs: python -m terracron_engine.live).
Protocol and item schemas: docs/LIVE-API.md."""
import logging
import os
import threading
import time
from pathlib import Path

from . import collectors, geo
from .bus import Bus
from .server import Geocoder, Server, write_allow, write_tokens
from .state import State

log = logging.getLogger("terracron.live")

DEFAULT_PORT = 8417
# layer id -> most items kept (the snapshot sends at most this many)
CAPS = {"ft8": 4000, "wspr": 5000, "dx-spots": 3000, "pota": 1000, "sota": 500, "nws-alerts": 3000}
WINDOWS = {"nws-alerts": None}            # NWS alerts stay while active instead of 30 minutes
COLLECTORS = [collectors.PSKReporter, collectors.WSPR, collectors.DXCluster, collectors.RBN,
              collectors.POTA, collectors.SOTA, collectors.NWS]
BIND_RETRY_S = 30
CTY_RETRY_S = 3600              # at most one cty.dat download attempt per hour


class Live:
    def __init__(self, engine, port=None, state_dir=None, cache_dir=None):
        self.engine = engine
        self.port = int(port if port is not None else os.environ.get("TERRACRON_LIVE_PORT", DEFAULT_PORT))
        self.state = State(state_dir or os.environ.get("TERRACRON_STATE", "/var/lib/terracron/state"))
        if cache_dir is None:
            from ..layer import CACHE
            cache_dir = CACHE / "live"
        self.cache_dir = Path(cache_dir)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.bus = Bus(engine, CAPS, WINDOWS)
        self.geocoder = Geocoder()
        self.lock = threading.Lock()
        self.dx_parts = {}
        self._cty = geo.Cty()
        self._cty_lock = threading.Lock()
        self._cty_tried = 0.0
        self.server = None
        self.threads = []
        self.write_tokens = ()               # set by start() from TERRACRON_WRITE_TOKEN (+ _OLD)
        self.write_allow = ()                # set by start() from TERRACRON_WRITE_ALLOW, only used with a token

    # ---- shared helpers for collectors
    def cty(self, required=False):
        """The callsign-prefix table (downloaded weekly). required=False returns an
        empty table instead of raising when it cannot be had."""
        with self._cty_lock:
            try:
                due = not self._cty.prefixes or time.time() - self._cty.loaded > geo.CTY_MAX_AGE
                if due and time.time() - self._cty_tried > CTY_RETRY_S:
                    self._cty_tried = time.time()
                    geo.load_cty(self.cache_dir, self._cty)
            except Exception as ex:
                if required and not self._cty.prefixes:
                    raise
                log.warning("cty.dat unavailable: %s: %s", type(ex).__name__, ex)
            return self._cty

    def site_changed(self):
        """Collectors re-read the callsign themselves; nothing to push."""

    # ---- lifecycle
    def _serve(self):
        while not self.bus.stop.is_set():
            if self.server is None:
                try:
                    self.server = Server(self, self.port)
                except OSError as ex:
                    log.error("live server cannot bind 127.0.0.1:%d (%s); retrying in %d s", self.port, ex, BIND_RETRY_S)
                    if self.bus.stop.wait(BIND_RETRY_S):
                        return
                    continue
            log.info("live bus listening on 127.0.0.1:%d", self.server.server_address[1])
            try:
                self.server.serve_forever(poll_interval=0.5)
                return
            except Exception as ex:
                log.error("live server stopped: %s: %s; restarting", type(ex).__name__, ex)
                self.bus.stop.wait(5)

    def _thread(self, target, name):
        t = threading.Thread(target=target, name=name, daemon=True)
        t.start()
        self.threads.append(t)

    def start(self, run_collectors=True, bind_now=False, ft8_feed=None):
        try:
            self.write_tokens = write_tokens(os.environ)
            self.write_allow = write_allow(os.environ) if self.write_tokens else ()
        except ValueError as ex:            # never run with a weak token: no live server at all (the map layers go on)
            log.error("live server NOT started: %s", ex)
            return self
        if self.write_tokens:               # so an owner can see the token file was read (the token is never logged)
            log.info("write protection on: settings writes need the write token (%d accepted%s); %d allow-list networks",
                     len(self.write_tokens), ", incl. TERRACRON_WRITE_TOKEN_OLD" if len(self.write_tokens) > 1 else "",
                     len(self.write_allow))
        if bind_now:                        # standalone: fail loudly and know the port
            self.server = Server(self, self.port)
            self.port = self.server.server_address[1]
        self._thread(self._serve, "live-http")
        self._thread(self.bus.run_flusher, "live-flush")
        if run_collectors:
            feed = ft8_feed or os.environ.get("TERRACRON_FT8_FEED", "sample")
            for cls in COLLECTORS:
                c = cls(self, feed=feed) if cls is collectors.PSKReporter else cls(self)
                self.threads.append(c.start())
        return self

    def stop(self):
        self.bus.stop.set()
        if self.server is not None:
            t = threading.Thread(target=self.server.shutdown, daemon=True)
            t.start()
            t.join(5)                       # shutdown() waits forever if serve_forever never ran
            self.server.server_close()


def start(engine):
    """Called by Engine.start_live(). Returns immediately; binding the port is
    retried in the background, so an occupied port never blocks the engine."""
    return Live(engine).start()


class StubEngine:
    """Enough of Engine for standalone runs: records live_status like the engine does."""

    def __init__(self, layer_ids):
        self.lock = threading.Lock()
        self.man = {"layers": {lid: {"status": {}} for lid in layer_ids}}

    def live_status(self, lid, data_time, note=None, error=None):
        with self.lock:
            st = self.man["layers"][lid]["status"]
            if data_time:
                st["data_time"] = max(data_time, st.get("data_time") or 0)
            st.update(checked=time.time(), error=error)
            if note is not None:
                st["note"] = note


def standalone(port=0, state_dir=None, cache_dir=None, collectors=True, ft8_feed=None):
    """Run the live bus without the engine. port=0 picks a free port (see .port).
    Returns the Live object; call .stop() to end it."""
    state_dir = Path(state_dir or os.environ.get("TERRACRON_STATE", "/var/lib/terracron/state"))
    cache_dir = Path(cache_dir) if cache_dir else state_dir.parent / "cache-live"
    live = Live(StubEngine(CAPS), port=port, state_dir=state_dir, cache_dir=cache_dir)
    return live.start(run_collectors=collectors, bind_now=True, ft8_feed=ft8_feed)
