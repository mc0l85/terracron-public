"""Live collectors: one daemon thread per source. Each restarts itself with
backoff after an error and reports its state through the bus (which forwards
it to engine.live_status). Parse functions are pure so the tests can run them
against recorded samples in engine/tests/samples/.

Item schema (docs/LIVE-API.md): every item has id, t (unix s), layer, lat, lon;
spots also lat2/lon2 (the receiving/spotting station), call (the station
heard), call2 (the station that heard it), band, freq_khz, mode, snr, label."""
import gzip
import json
import logging
import random
import re
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

from .. import net
from . import geo
from .mqtt import Subscriber

log = logging.getLogger("terracron.live")

BACKOFF_MIN, BACKOFF_MAX = 10, 900
NEED_CALLSIGN = "set your callsign in the control page"


def http_get(url, headers=None, timeout=60, limit=50_000_000):
    h = {"User-Agent": net.user_agent(), "Accept-Encoding": "gzip"}
    h.update(headers or {})
    req = urllib.request.Request(url, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = r.read(limit)
            if r.headers.get("Content-Encoding") == "gzip":
                data = gzip.decompress(data)
            return data
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"HTTP {e.code} from {urllib.parse.urlsplit(url).netloc}") from None


def iso_to_unix(s):
    """ISO 8601 -> unix seconds; a string without an offset is UTC (POTA)."""
    if not s:
        return None
    try:
        d = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc)
    return d.timestamp()


def _snr(text):
    m = re.search(r"(?<![\w.])([-+]?\d{1,2})\s*dB\b", text or "", re.I)
    return int(m.group(1)) if m else None


class Sampler:
    """Keep about `target` of the incoming items per second, spread evenly
    (random with probability target / measured rate), with a hard burst cap."""

    def __init__(self, target):
        self.target = target
        self.rate = float(target)
        self.win_start, self.win_n = time.time(), 0
        self.sec, self.kept = int(time.time()), 0

    def keep(self):
        now = time.time()
        self.win_n += 1
        if now - self.win_start >= 5:
            self.rate = 0.5 * self.rate + 0.5 * self.win_n / (now - self.win_start)
            self.win_start, self.win_n = now, 0
        if int(now) != self.sec:
            self.sec, self.kept = int(now), 0
        if self.kept >= self.target * 1.5:
            return False
        if random.random() < self.target / max(self.rate, self.target):
            self.kept += 1
            return True
        return False


# ================================================================ parsers

def parse_pskr(payload, layer="ft8"):
    """One PSKReporter MQTT payload (JSON bytes/str) -> item or None."""
    try:
        p = json.loads(payload)
    except ValueError:
        return None
    sc, rc = (p.get("sc") or "").upper(), (p.get("rc") or "").upper()
    a, b = geo.locator_to_latlon(p.get("sl")), geo.locator_to_latlon(p.get("rl"))
    if not sc or not rc or not a or not b or p.get("sq") is None:
        return None
    khz = p["f"] / 1000 if isinstance(p.get("f"), (int, float)) else None
    t = p.get("t_tx") or p.get("t") or time.time()
    return {"id": f"ft8:{p['sq']}", "t": min(t, time.time()), "layer": layer, "kind": "pskr",
            "lat": a[0], "lon": a[1], "lat2": b[0], "lon2": b[1], "call": sc, "call2": rc,
            "grid": p.get("sl"), "grid2": p.get("rl"), "band": p.get("b") or geo.band_for_khz(khz),
            "freq_khz": round(khz, 3) if khz else None, "mode": p.get("md"), "snr": p.get("rp"),
            "dxcc": p.get("sa"), "dxcc2": p.get("ra"), "dist_mi": geo.miles(a[0], a[1], b[0], b[1]),
            "label": sc}


WSPR_BANDS = {-1: "2200m", 0: "630m", 1: "160m", 3: "80m", 5: "60m", 7: "40m", 10: "30m", 14: "20m",
              18: "17m", 21: "15m", 24: "12m", 28: "10m", 50: "6m", 70: "4m", 144: "2m", 432: "70cm",
              1296: "23cm"}
WSPR_MODES = {1: "WSPR", 2: "WSPR-15", 3: "FST4W-120", 4: "FST4W-300", 5: "FST4W-900", 8: "FST4W-1800"}


def parse_wspr(doc, layer="wspr"):
    """wspr.live JSONCompact result -> (items, max id seen)."""
    names = [m["name"] for m in doc.get("meta", [])]
    items, max_id = [], 0
    for row in doc.get("data", []):
        r = dict(zip(names, row))
        if "maxid" in r:
            max_id = max(max_id, int(r["maxid"] or 0))
        sid = int(r["id"])
        max_id = max(max_id, sid)
        if not r.get("tx_sign") or not r.get("rx_sign"):
            continue
        khz = int(r["frequency"]) / 1000 if r.get("frequency") is not None else None
        lat, lon, lat2, lon2 = (float(r[k]) for k in ("tx_lat", "tx_lon", "rx_lat", "rx_lon"))
        items.append({
            "id": f"wspr:{sid}", "t": int(r["t"]), "layer": layer, "kind": "wspr",
            "lat": round(lat, 4), "lon": round(lon, 4), "lat2": round(lat2, 4), "lon2": round(lon2, 4),
            "call": r["tx_sign"], "call2": r["rx_sign"], "grid": r.get("tx_loc"), "grid2": r.get("rx_loc"),
            "band": WSPR_BANDS.get(int(r["band"])) or geo.band_for_khz(khz),
            "freq_khz": round(khz, 3) if khz else None, "mode": WSPR_MODES.get(int(r.get("code") or 1), "WSPR"),
            "snr": int(r["snr"]), "power_dbm": int(r["power"]),
            "dist_mi": round(int(r["distance"]) * 0.621371), "label": r["tx_sign"]})
    return items, max_id


DX_RE = re.compile(r"^DX de\s+([A-Z0-9/#-]+?):?\s+(\d+(?:\.\d+)?)\s+([A-Z0-9/]+)\s+(.*?)\s*(\d{4})Z"
                   r"(?:\s+([A-R]{2}\d{2}(?:[A-X]{2})?))?\s*$", re.I)
MODE_RE = re.compile(r"\b(FT8|FT4|CW|SSB|USB|LSB|RTTY|PSK31|PSK63|PSK|JT65|JT9|FM|AM|SSTV|MSK144|Q65|JS8|"
                     r"OLIVIA|MFSK|FST4|WSPR|VARAC|DIGI)\b", re.I)
FT8_DIALS = [1840, 3573, 5357, 7074, 10136, 14074, 18100, 21074, 24915, 28074, 50313, 144174]
FT4_DIALS = [3575, 7047.5, 10140, 14080, 18104, 21140, 24919, 28180, 50318]


def _guess_mode(comment, khz):
    m = MODE_RE.search(comment or "")
    if m:
        mode = m.group(1).upper()
        return "SSB" if mode in ("USB", "LSB") else mode
    if any(0 <= khz - d <= 3 for d in FT8_DIALS):
        return "FT8"
    if any(0 <= khz - d <= 3 for d in FT4_DIALS):
        return "FT4"
    return None


def parse_dx_line(line, cty, kind=None, now=None):
    """One DX-cluster / RBN telnet line -> item or None. kind: "dxc" | "rbn"
    (default: rbn when the spotter carries the skimmer mark "-#")."""
    m = DX_RE.match(line.strip())
    if not m:
        return None
    spotter, freq, dx, comment, hhmm, grid = m.groups()
    spotter, dx = spotter.upper(), dx.upper()
    kind = kind or ("rbn" if spotter.endswith("-#") else "dxc")
    khz = float(freq)
    here = cty.lookup(dx) if cty else None
    if not here:
        return None
    there = cty.lookup(spotter)
    lat2 = lon2 = None
    prec2 = None
    if grid and geo.locator_to_latlon(grid):
        lat2, lon2 = geo.locator_to_latlon(grid)
        prec2 = "grid"
    elif there:
        lat2, lon2, prec2 = there[1], there[2], "prefix"
    now = now or time.time()
    item = {"id": f"{kind}:{geo.SSID_RE.sub('', spotter)}>{dx}@{round(khz)}:{hhmm}", "t": now, "layer": "dx-spots",
            "kind": kind, "lat": here[1], "lon": here[2], "prec": "prefix", "lat2": lat2, "lon2": lon2,
            "prec2": prec2, "call": dx, "call2": geo.SSID_RE.sub("", spotter), "country": here[0],
            "country2": there[0] if there else None, "band": geo.band_for_khz(khz), "freq_khz": khz,
            "mode": None, "snr": None, "label": dx}
    if kind == "rbn":
        toks = comment.split()
        item["mode"] = toks[0].upper() if toks and toks[0].isalpha() else None
        item["snr"] = _snr(comment)
        w = re.search(r"(\d+)\s*(?:WPM|BPS)\b", comment, re.I)
        item["wpm"] = int(w.group(1)) if w else None
        item["rbn_type"] = toks[-1].upper() if toks and toks[-1].isalpha() and toks[-1].upper() not in ("DB", "WPM", "BPS") else None
    else:
        item["mode"] = _guess_mode(comment, khz)
        item["snr"] = _snr(comment)
        item["comment"] = comment.strip()[:80]
    if lat2 is not None:
        item["dist_mi"] = geo.miles(item["lat"], item["lon"], lat2, lon2)
    return item


def parse_pota(spots, cty=None, parks=None, now=None):
    """POTA /spot/activator JSON -> items (one per activator + park; a newer spot replaces it)."""
    items = []
    for s in spots:
        if s.get("invalid"):
            continue
        call, ref = (s.get("activator") or "").upper(), s.get("reference") or ""
        if not call or not ref:
            continue
        lat, lon = s.get("latitude"), s.get("longitude")
        if (lat is None or lon is None) and parks and ref in parks:
            lat, lon = parks[ref]
        if lat is None or lon is None:
            continue
        try:
            khz = float(s.get("frequency") or 0) or None
        except ValueError:
            khz = None
        spotter = geo.SSID_RE.sub("", (s.get("spotter") or "").upper())
        there = cty.lookup(spotter) if cty and spotter else None
        comments = (s.get("comments") or "")[:120]
        items.append({
            "id": f"pota:{call}@{ref}", "t": iso_to_unix(s.get("spotTime")) or now or time.time(), "layer": "pota",
            "kind": "pota", "lat": round(float(lat), 4), "lon": round(float(lon), 4),
            "lat2": there[1] if there else None, "lon2": there[2] if there else None,
            "prec2": "prefix" if there else None, "call": call, "call2": spotter or None,
            "band": geo.band_for_khz(khz), "freq_khz": khz, "mode": (s.get("mode") or "").upper() or None,
            "snr": _snr(comments), "park": ref, "park_name": s.get("name") or s.get("parkName"),
            "location": s.get("locationDesc"), "grid": s.get("grid6") or s.get("grid4"),
            "comments": comments, "source": s.get("source"), "spot_id": s.get("spotId"),
            "qrt": bool(re.search(r"\bQRT\b", comments, re.I)), "label": f"{call} {ref}"})
    return items


def nws_alert_item(feat, rings):
    """NWS alert feature + its outer rings ([[lon, lat], ...]) -> item or None."""
    p = feat.get("properties") or {}
    if p.get("status") != "Actual" or not rings:
        return None
    rings = geo.simplify_rings(rings)
    c = geo.rings_centroid(rings)
    if not c or not rings:
        return None
    return {"id": p.get("id") or feat.get("id"), "t": iso_to_unix(p.get("sent")) or time.time(), "layer": "nws-alerts",
            "kind": "nws", "lat": c[0], "lon": c[1], "event": p.get("event"), "severity": p.get("severity"),
            "urgency": p.get("urgency"), "certainty": p.get("certainty"), "headline": p.get("headline"),
            "area": (p.get("areaDesc") or "")[:300], "sender": p.get("senderName"),
            "onset": iso_to_unix(p.get("onset")), "expires": iso_to_unix(p.get("expires")),
            "ends": iso_to_unix(p.get("ends")), "message_type": p.get("messageType"),
            "polygon": rings, "label": p.get("event")}


ZONE_URL_RE = re.compile(r"^https://api\.weather\.gov/zones/(forecast|county|fire|marine|coastal|offshore|public)/"
                         r"([A-Z]{2}[CZ][0-9]{3})$")


# ================================================================ collectors

class Collector:
    layer = None
    name = "collector"

    def __init__(self, live):
        self.live = live
        self.bus = live.bus
        self.stop = live.bus.stop

    def start(self):
        t = threading.Thread(target=self._run, name=f"live-{self.name}", daemon=True)
        t.start()
        return t

    def _run(self):
        backoff = BACKOFF_MIN
        while not self.stop.is_set():
            started = time.time()
            try:
                self.work()
                backoff = BACKOFF_MIN
            except Exception as ex:
                msg = f"{type(ex).__name__}: {ex}"[:300]
                log.warning("live %s (%s): %s; retry in %d s", self.name, self.layer, msg, backoff)
                self.bus.set_status(self.layer, "error", error=msg)
                if time.time() - started > 300:          # it ran a good while before failing
                    backoff = BACKOFF_MIN
                if self.stop.wait(backoff):
                    return
                backoff = min(backoff * 2, BACKOFF_MAX)

    def work(self):
        raise NotImplementedError


class Poller(Collector):
    interval = 60

    def work(self):
        self.poll()
        self.stop.wait(self.interval)

    def poll(self):
        raise NotImplementedError


# ---------------------------------------------------------------- FT-8

class PSKReporter(Collector):
    """FT8 spots from mqtt.pskreporter.info. feed="full": every FT8 spot
    (~500/s, ~130 KiB/s), sampled here to TARGET/s; feed="sample": the broker's
    1% sample (~5/s, ~1.5 KiB/s). Spots involving the site callsign are always kept."""
    layer, name = "ft8", "pskreporter"
    HOST, PORT = "mqtt.pskreporter.info", 1884          # MQTT over TLS
    TARGET = 20
    NOTES = {"full": f"full FT8 feed sampled to about {TARGET} spots/s", "sample": "PSKReporter 1% sample"}

    def __init__(self, live, feed="sample"):
        super().__init__(live)
        self.feed = feed

    def topics(self, call):
        if self.feed == "sample":
            t = ["pskr/filter/v2raw_1pc/+/FT8/#"]
            if call and "/" not in call:
                t += [f"pskr/filter/v2/+/FT8/{call}/#", f"pskr/filter/v2/+/FT8/+/{call}/#"]
            return t
        return ["pskr/filter/v2/+/FT8/#"]

    def work(self):
        call = self.live.state.callsign()
        sub = Subscriber(self.HOST, self.PORT, self.topics(call), tls=True)
        sampler = Sampler(self.TARGET)
        batch, last_flush, last_check = [], time.time(), time.time()
        self.bus.set_status(self.layer, "running", note=self.NOTES[self.feed])
        for topic, payload in sub.messages(self.stop):
            seg = topic.split("/")                       # pskr/filter/v2/{band}/{mode}/{tx}/{rx}/...
            mine = bool(call) and len(seg) > 6 and call in (seg[5], seg[6])
            if mine or self.feed == "sample" or sampler.keep():
                item = parse_pskr(payload)
                if item:
                    if mine:
                        item["mine"] = True
                    batch.append(item)
            now = time.time()
            if now - last_flush >= 0.5:
                self.bus.publish(self.layer, batch)
                batch, last_flush = [], now
            if now - last_check >= 5:
                last_check = now
                if self.live.state.callsign() != call:
                    return                               # reconnect with the new filter
        self.bus.publish(self.layer, batch)
        if not self.stop.is_set():
            raise RuntimeError("MQTT feed ended")


# ---------------------------------------------------------------- WSPR

class WSPR(Poller):
    """New spots from wspr.live every 3 minutes (their limit is 20 queries/min;
    this makes one). Each poll takes a pseudo-random sample of up to SAMPLE of the
    spots uploaded since the last poll, own-callsign spots first."""
    layer, name, interval = "wspr", "wspr", 180
    URL = "https://db1.wspr.live/"
    SAMPLE = 500

    def __init__(self, live):
        super().__init__(live)
        self.last_id = 0

    def query(self, call):
        own = f"(tx_sign = '{call}' OR rx_sign = '{call}') DESC, " if call else ""
        where = f"time > now() - INTERVAL 30 MINUTE AND id > {int(self.last_id)}"
        return (f"WITH (SELECT max(id) FROM wspr.rx WHERE {where}) AS maxid "
                f"SELECT id, toUnixTimestamp(time) AS t, band, rx_sign, rx_lat, rx_lon, rx_loc, tx_sign, tx_lat, "
                f"tx_lon, tx_loc, distance, frequency, power, snr, code, maxid FROM wspr.rx WHERE {where} "
                f"ORDER BY {own}cityHash64(id) LIMIT {self.SAMPLE} FORMAT JSONCompact")

    def poll(self):
        call = self.live.state.callsign()
        url = self.URL + "?" + urllib.parse.urlencode({"query": self.query(call)})
        doc = json.loads(http_get(url, timeout=60))
        items, max_id = parse_wspr(doc)
        if call:
            for it in items:
                if call in (it["call"], it["call2"]):
                    it["mine"] = True
        if max_id:
            self.last_id = max(self.last_id, max_id)
        self.bus.publish(self.layer, items)
        if not items:
            self.bus.set_status(self.layer, "running", note="no new spots in the last poll")
        else:
            self.bus.set_status(self.layer, "running")


# ---------------------------------------------------------------- DX cluster / RBN

class Telnet(Collector):
    """Line-oriented spot feed that needs the operator's callsign to log in.
    Idles (status note) until a callsign is set in the site settings."""
    NODES = []
    KIND = "dxc"
    TARGET = None               # items/s cap (None = keep all)
    SILENT_S = 600

    def __init__(self, live):
        super().__init__(live)
        self.node = 0

    def status(self, state, text):
        """DX cluster and RBN share layer dx-spots: combine their states into one status."""
        parts = self.live.dx_parts
        with self.live.lock:
            parts[self.KIND] = (state, text)
            states = {s for s, _ in parts.values()}
            note = "; ".join(f"{k}: {t}" for k, (s, t) in sorted(parts.items()) if t)
        if states == {"idle"}:
            self.bus.set_status(self.layer, "idle", note=NEED_CALLSIGN)
        elif "running" in states:
            self.bus.set_status(self.layer, "running", note=note)
        else:
            self.bus.set_status(self.layer, state, note=note, error=text if state == "error" else None)

    def work(self):
        call = self.live.state.callsign()
        if not call:
            self.status("idle", NEED_CALLSIGN)
            while not self.stop.is_set() and not self.live.state.callsign():
                self.stop.wait(5)
            return
        host, port = self.NODES[self.node % len(self.NODES)]
        try:
            cty = self.live.cty(required=True)
            self.session(host, port, call, cty)
        except Exception as ex:
            self.node += 1                                  # next node on the next attempt
            self.status("error", f"{host}: {type(ex).__name__}: {ex}"[:200])
            raise

    def session(self, host, port, call, cty):
        sock = socket.create_connection((host, port), timeout=30)
        sock.settimeout(1.0)
        buf, logged_in = b"", False
        started = last_rx = time.time()
        sampler = Sampler(self.TARGET) if self.TARGET else None
        batch, last_flush = [], time.time()
        try:
            while not self.stop.is_set():
                if self.live.state.callsign() != call:
                    return
                try:
                    chunk = sock.recv(8192)
                    if not chunk:
                        raise ConnectionError(f"{host} closed the connection")
                    last_rx = time.time()
                    buf += self._telnet(sock, chunk)
                except socket.timeout:
                    pass
                if not logged_in:
                    tail = buf[-200:].decode("latin-1").lower().strip()
                    if re.search(r"(login|call|callsign)\s*[:>]?$", tail) or time.time() - started > 20:
                        sock.sendall(call.encode() + b"\r\n")
                        logged_in = True
                        buf = b""
                        self.status("running", f"via {host}")
                    continue
                *done, buf = buf.split(b"\n")
                for raw in done:
                    line = raw.decode("latin-1").replace("\x07", "").strip()
                    it = parse_dx_line(line, cty, kind=self.KIND)
                    if not it:
                        continue
                    if call in (it["call"], it["call2"]):
                        it["mine"] = True
                        batch.append(it)
                    elif sampler is None or sampler.keep():
                        batch.append(it)
                if len(buf) > 65536:
                    buf = b""
                now = time.time()
                if batch and now - last_flush >= 1:
                    self.bus.publish(self.layer, batch)
                    batch, last_flush = [], now
                if now - last_rx > self.SILENT_S:
                    raise ConnectionError(f"{host} silent for {self.SILENT_S} s")
        finally:
            try:
                sock.close()
            except OSError:
                pass

    @staticmethod
    def _telnet(sock, data):
        """Strip telnet IAC negotiation; refuse every option (WONT/DONT)."""
        out, i = bytearray(), 0
        while i < len(data):
            b = data[i]
            if b != 255:
                out.append(b)
                i += 1
                continue
            if i + 1 >= len(data):
                break
            cmd = data[i + 1]
            if cmd == 255:
                out.append(255)
                i += 2
            elif cmd in (251, 252, 253, 254) and i + 2 < len(data):
                opt = data[i + 2]
                if cmd in (251, 253):                    # WILL -> DONT, DO -> WONT
                    try:
                        sock.sendall(bytes([255, 254 if cmd == 251 else 252, opt]))
                    except OSError:
                        pass
                i += 3
            else:
                i += 2
        return bytes(out)


class DXCluster(Telnet):
    layer, name, KIND = "dx-spots", "dxcluster", "dxc"
    NODES = [("dxc.nc7j.com", 7373), ("dxc.ve7cc.net", 23)]


class RBN(Telnet):
    layer, name, KIND = "dx-spots", "rbn", "rbn"
    NODES = [("telnet.reversebeacon.net", 7000)]
    TARGET = 10


# ---------------------------------------------------------------- POTA

class POTA(Poller):
    layer, name, interval = "pota", "pota", 60
    URL = "https://api.pota.app/spot/activator"
    PARK_URL = "https://api.pota.app/park/"
    PARK_RE = re.compile(r"^[A-Z0-9]{1,4}-[0-9]{4,5}$")

    def __init__(self, live):
        super().__init__(live)
        self.seen = {}              # item id -> spotId last published
        self.parks = {}

    def poll(self):
        spots = json.loads(http_get(self.URL, timeout=30))
        fetched = 0
        for s in spots:                                   # parks without coordinates in the spot (rare)
            ref = s.get("reference") or ""
            if s.get("latitude") is None and ref not in self.parks and self.PARK_RE.match(ref) and fetched < 10:
                fetched += 1
                try:
                    p = json.loads(http_get(self.PARK_URL + ref, timeout=30))
                    if p and p.get("latitude") is not None:
                        self.parks[ref] = (p["latitude"], p["longitude"])
                except Exception as ex:
                    log.debug("pota park %s: %s", ref, ex)
        items = parse_pota(spots, cty=self.live.cty(), parks=self.parks)
        new = [it for it in items if self.seen.get(it["id"]) != it["spot_id"]]
        for it in new:
            self.seen[it["id"]] = it["spot_id"]
        if len(self.seen) > 5000:
            self.seen = {it["id"]: it["spot_id"] for it in items}
        self.bus.publish(self.layer, new)
        self.bus.set_status(self.layer, "running", data_time=max((it["t"] for it in items), default=None))


# ---------------------------------------------------------------- SOTA

SOTA_NOTE = ("not connected: the SOTA API terms require SOTA Management Team approval "
             "before AI-written software may use it")


class SOTA(Collector):
    """Deliberately makes no network calls (see SOTA_NOTE and docs/LIVE-API.md)."""
    layer, name = "sota", "sota"

    def work(self):
        self.bus.set_status(self.layer, "disabled", note=SOTA_NOTE)
        self.stop.wait()


# ---------------------------------------------------------------- NWS

class NWS(Poller):
    layer, name, interval = "nws-alerts", "nws", 120
    URL = "https://api.weather.gov/alerts/active?status=actual"
    ZONE_TTL = 30 * 86400
    MISSING_TTL = 86400
    ZONE_BUDGET = 200           # zone geometry fetches per poll (cached on disk for 30 days)
    ZONE_GAP = 0.5              # seconds between zone fetches
    SEVERITY = {"Extreme": 0, "Severe": 1, "Moderate": 2, "Minor": 3}
    HEADERS = {"Accept": "application/geo+json"}
    # The feed's "updated" is when the active alerts last CHANGED, not a heartbeat (measured 2026-10-12, 41
    # polls 30 s apart: it moved on every poll where the alert set changed, and stood still, even backwards
    # across nodes, in between; on the reference server it stood still 04:03:35Z to 04:13:35Z, a quiet Sunday night, and the
    # layer read "late" for it with a healthy collector). A quiet spell is not an old feed, so the layer is
    # as current as our last good poll. The 17-day soak's longest quiet spell was 12 min; a feed unchanged
    # for this long (never seen) is called old.
    CHANGE_STUCK_S = 1800

    def __init__(self, live):
        super().__init__(live)
        self.zdir = live.cache_dir / "nws_zones"
        self.zdir.mkdir(parents=True, exist_ok=True)
        self.zones = {}
        self.sig = {}               # alert id -> signature last published (complete shapes only)
        self.shown = set()          # every alert id on the bus, complete or not, so it can be removed

    def zone_rings(self, url, budget):
        """Cached simplified rings for a zone URL; fetches (spending budget) when missing."""
        m = ZONE_URL_RE.match(url or "")
        if not m:
            return None
        key = f"{m.group(1)}-{m.group(2)}"
        z = self.zones.get(key)
        if z is None:
            path = self.zdir / f"{key}.json"
            try:
                z = json.loads(path.read_text())
                self.zones[key] = z
            except (OSError, ValueError):
                z = None
        now = time.time()
        if z is not None:
            ttl = self.MISSING_TTL if z.get("missing") else self.ZONE_TTL
            if now - z.get("fetched", 0) < ttl:
                return z.get("rings") or []
        if budget[0] <= 0:
            return (z.get("rings") or []) if z else None
        budget[0] -= 1
        time.sleep(self.ZONE_GAP)
        try:
            doc = json.loads(http_get(url, headers=self.HEADERS, timeout=30))
            rings = geo.simplify_rings(geo.geometry_rings(doc.get("geometry")), tol=0.01, max_points=400)
            z = {"rings": rings, "fetched": now} if rings else {"missing": True, "fetched": now}
        except RuntimeError as ex:
            if "HTTP 404" not in str(ex):
                raise
            z = {"missing": True, "fetched": now}
        self.zones[key] = z
        tmp = self.zdir / f".{key}.tmp"
        tmp.write_text(json.dumps(z, separators=(",", ":")))
        tmp.replace(self.zdir / f"{key}.json")
        return z.get("rings") or []

    def poll(self):
        doc = json.loads(http_get(self.URL, headers=self.HEADERS, timeout=60))
        got = time.time()                  # the answer is as current as this moment (the zone fetches below are slow)
        changed = iso_to_unix(doc.get("updated"))
        stuck = bool(changed) and got - changed > self.CHANGE_STUCK_S
        if not stuck:                      # say so now, not after the zone fetches (minutes when many shapes are missing)
            self.bus.set_status(self.layer, "running", note=self.bus.status[self.layer]["note"], current=got)
        feats = [f for f in doc.get("features") or [] if (f.get("properties") or {}).get("status") == "Actual"]
        # alerts that carry their own polygon first (no fetches), then by severity
        feats.sort(key=lambda f: (f.get("geometry") is None, self.SEVERITY.get(f["properties"].get("severity"), 9)))
        budget = [self.ZONE_BUDGET]
        active, new, waiting, last_pub = set(), [], 0, time.time()
        for f in feats:
            p = f["properties"]
            aid = p.get("id")
            if not aid:
                continue
            active.add(aid)
            sig = (p.get("sent"), p.get("expires"))
            if self.sig.get(aid) == sig:
                continue
            rings = geo.geometry_rings(f.get("geometry"))
            complete = True
            if not rings:
                parts = [self.zone_rings(u, budget) for u in p.get("affectedZones") or []]
                complete = all(r is not None for r in parts)
                if not complete:
                    waiting += 1                          # some zone shapes not fetched yet
                rings = [r for part in parts if part for r in part]
            it = nws_alert_item(f, rings)
            if it:
                new.append(it)                            # partial shapes are re-sent once complete
                self.shown.add(aid)
            if complete:
                self.sig[aid] = sig
            if new and time.time() - last_pub > 5:         # zone fetches are slow: publish as we go
                self.bus.publish(self.layer, new)
                new, last_pub = [], time.time()
        gone = [aid for aid in set(self.sig) | self.shown if aid not in active]
        for aid in gone:
            self.sig.pop(aid, None)
            self.shown.discard(aid)
        self.bus.publish(self.layer, new)
        self.bus.remove(self.layer, gone)
        note = f"{len(active)} active alerts" + (f", {waiting} waiting for zone shapes" if waiting else "")
        if changed:
            note += f"; alert set last changed {time.strftime('%H:%M:%SZ', time.gmtime(changed))}"
        self.bus.set_status(self.layer, "running", note=note, data_time=changed, current=None if stuck else got)
