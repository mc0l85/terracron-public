"""The live bus: recent items per layer, SSE subscribers, collector status.

Collectors call publish() / remove(); nothing here ever blocks them. A flusher
thread batches new items into one `items` event per layer per second and puts
the encoded event on each subscriber's bounded queue; a subscriber whose queue
is full is dropped (its HTTP thread sees `dead` and closes the stream)."""
import json
import logging
import queue
import threading
import time
from collections import OrderedDict

log = logging.getLogger("terracron.live")

WINDOW_S = 1800                 # snapshot = items from the last 30 minutes
FLUSH_S = 1.0
HEARTBEAT_S = 60
QUEUE_MAX = 600                 # events per subscriber before it is dropped
MAX_SUBSCRIBERS = 64


def sse(event, data):
    return f"event: {event}\ndata: {json.dumps(data, separators=(',', ':'), ensure_ascii=False)}\n\n".encode()


class Subscriber:
    def __init__(self, layers, display, guest=False):
        self.layers, self.display = set(layers), display
        self.guest = guest            # gets broadcast_all's guest_data (the reduced site document) instead
        self.q = queue.Queue(QUEUE_MAX)
        self.dead = False

    def offer(self, chunk):
        if self.dead:
            return
        try:
            self.q.put_nowait(chunk)
        except queue.Full:
            self.dead = True          # slow client: drop it rather than block anyone


class LayerStore:
    """Items by id (insertion ordered). A re-published id replaces the old item."""

    def __init__(self, cap, window=WINDOW_S):
        self.cap, self.window = cap, window
        self.items = OrderedDict()

    def add(self, item):
        self.items[item["id"]] = item
        self.items.move_to_end(item["id"])
        while len(self.items) > self.cap:
            self.items.popitem(last=False)

    def prune(self, now):
        """Drop items older than the window (window=None: keep until expired/removed)."""
        gone = []
        if self.window is not None:
            cutoff = now - self.window
            for iid, it in list(self.items.items()):
                if (it.get("t") or 0) < cutoff:
                    gone.append(iid)
        for iid, it in list(self.items.items()):
            if it.get("expires") and it["expires"] < now:
                gone.append(iid)
        for iid in set(gone):
            self.items.pop(iid, None)
        return gone

    def recent(self, now):
        cutoff = now - self.window if self.window is not None else None
        return [it for it in self.items.values()
                if (cutoff is None or (it.get("t") or 0) >= cutoff)
                and not (it.get("expires") and it["expires"] < now)]


class Bus:
    def __init__(self, engine, caps, windows=None):
        self.engine = engine
        self.lock = threading.Lock()
        self.flush_lock = threading.Lock()     # one flush at a time: batches reach subscribers in the order they were cut
        self.stores = {lid: LayerStore(cap, (windows or {}).get(lid, WINDOW_S)) for lid, cap in caps.items()}
        self.pending = {lid: [] for lid in caps}
        self.removed = {lid: [] for lid in caps}
        self.status = {lid: {"state": "starting", "note": None, "error": None, "last_item": None,
                             "current": None, "received": 0} for lid in caps}
        self._reported = {}
        self.subs = []
        self.stop = threading.Event()

    # ---- collectors
    def publish(self, lid, items):
        if not items:
            return
        with self.lock:
            st = self.stores[lid]
            for it in items:
                st.add(it)
            self.pending[lid].extend(items)
            s = self.status[lid]
            s["received"] += len(items)
            newest = max((it.get("t") or 0) for it in items)
            s["last_item"] = max(newest, s["last_item"] or 0)
            if s["state"] != "running" or s["error"]:
                s.update(state="running", error=None)

    def remove(self, lid, ids):
        if not ids:
            return
        with self.lock:
            for iid in ids:
                if self.stores[lid].items.pop(iid, None) is not None:
                    self.removed[lid].append(iid)

    def set_status(self, lid, state, note=None, error=None, data_time=None, current=None):
        """Collector state change: running | idle | error | disabled. Reported to the engine.
        data_time = the newest item / feed stamp (the clients' `last_item`); current = the time the source was
        last confirmed up to date, for a feed whose own stamp only moves when its content changes (a quiet
        feed is not an old one). The engine ages the layer from whichever is newer."""
        with self.lock:
            s = self.status[lid]
            changed = (s["state"], s["note"], s["error"]) != (state, note, error)
            s.update(state=state, note=note, error=error)
            if data_time:
                s["last_item"] = max(data_time, s["last_item"] or 0)
            if current:
                s["current"] = max(current, s["current"] or 0)
            now_status = self.layer_status(lid)
        if changed:
            self._report(lid, force=True)
            self.broadcast_all("status", {"layer": lid, **now_status})

    def layer_status(self, lid):
        s = self.status[lid]
        return {"state": s["state"], "note": s["note"], "error": s["error"], "last_item": s["last_item"],
                "items": len(self.stores[lid].items)}

    def _report(self, lid, force=False):
        now = time.time()
        if not force and now - self._reported.get(lid, 0) < 10:
            return
        self._reported[lid] = now
        s = self.status[lid]
        note = s["note"]
        if s["state"] == "running":
            n = len(self.stores[lid].items)
            note = f"{n} items" + ("" if self.stores[lid].window is None else " in the last 30 min") \
                + (f"; {note}" if note else "")
        try:
            data_time = max(s["last_item"] or 0, s["current"] or 0) or None
            self.engine.live_status(lid, data_time, note=note, error=s["error"])
        except Exception as ex:          # the engine's bookkeeping must never stop the bus
            log.debug("live_status(%s) failed: %s", lid, ex)

    # ---- readers
    def snapshot(self, lid, now=None):
        now = now or time.time()
        with self.lock:
            items = self.stores[lid].recent(now)
            return {"layer": lid, "t": now, "items": items, "status": self.layer_status(lid)}

    def subscribe(self, layers, display, guest=False):
        """New SSE client: queue one snapshot per layer. Items published around
        the moment of subscribing can also arrive in the next `items` event;
        clients replace items by id, so the repeat is harmless."""
        sub = Subscriber([l for l in layers if l in self.stores], display, guest)
        self.flush()                      # send what is pending to existing clients first
        with self.lock:
            live = [s for s in self.subs if not s.dead]
            if len(live) >= MAX_SUBSCRIBERS:
                return None
            live.append(sub)
            self.subs = live
            # queue the snapshots under the lock so no `items` event can precede them
            now = time.time()
            for lid in sorted(sub.layers):
                sub.offer(sse("snapshot", {"layer": lid, "t": now, "items": self.stores[lid].recent(now),
                                           "status": self.layer_status(lid)}))
        return sub

    def unsubscribe(self, sub):
        sub.dead = True
        with self.lock:
            self.subs = [s for s in self.subs if s is not sub and not s.dead]

    def broadcast_all(self, event, data, guest_data=None):
        """guest_data, when given, goes to guest subscribers in place of data."""
        chunk = sse(event, data)
        gchunk = chunk if guest_data is None else sse(event, guest_data)
        with self.lock:
            subs = list(self.subs)
        for s in subs:
            s.offer(gchunk if s.guest else chunk)

    def broadcast_display(self, display, event, data):
        chunk = sse(event, data)
        with self.lock:
            subs = [s for s in self.subs if s.display == display]
        for s in subs:
            s.offer(chunk)

    def client_count(self):
        with self.lock:
            return sum(1 for s in self.subs if not s.dead)

    # ---- flusher
    def flush(self):
        with self.flush_lock:
            self._flush()

    def _flush(self):
        now = time.time()
        with self.lock:
            out = []
            for lid in self.stores:
                gone = self.stores[lid].prune(now)
                items = self.stores[lid].items
                pend = list({it["id"]: it for it in self.pending[lid] if it["id"] in items}.values())
                removed = self.removed[lid] + gone
                self.pending[lid], self.removed[lid] = [], []
                if pend:
                    out.append((lid, sse("items", {"layer": lid, "items": pend})))
                if removed:
                    out.append((lid, sse("remove", {"layer": lid, "ids": removed})))
            subs = list(self.subs)
        for lid, chunk in out:
            for s in subs:
                if lid in s.layers:
                    s.offer(chunk)
        for lid in self.stores:
            if self.status[lid]["state"] == "running":
                self._report(lid)

    def run_flusher(self):
        beat = 0.0
        while not self.stop.wait(FLUSH_S):
            try:
                self.flush()
                # heartbeat: every feed's state reaches the engine each minute, even a quiet
                # one, so "the source is quiet" can be told apart from "the bus stopped"
                if time.time() - beat >= HEARTBEAT_S:
                    beat = time.time()
                    for lid in list(self.status):
                        self._report(lid, force=True)
            except Exception as ex:
                log.error("live flush failed: %s: %s", type(ex).__name__, ex)
