"""HTTP side of the live bus (stdlib ThreadingHTTPServer, bound to 127.0.0.1;
nginx proxies /live/ and /api/ to it). See docs/LIVE-API.md."""
import hashlib
import hmac
import ipaddress
import json
import logging
import re
import threading
import time
import urllib.parse
import urllib.request
from collections import OrderedDict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .. import net
from ..layer_ids import canon
from .state import DISPLAY_RE, MAX_BODY, Conflict, Invalid, guest_view, site_view

log = logging.getLogger("terracron.live")

HEARTBEAT_S = 15
_ID = r"(?:[a-z][a-z0-9-]{1,31}|[0-9]{1,6})"           # a layer slug, or an old catalog number
LAYERS_RE = re.compile(rf"^{_ID}(?:,{_ID}){{0,19}}$")
SETTINGS_RE = re.compile(r"^/api/settings/(.*)$")
DRAIN_MAX = 1024 * 1024          # oversize bodies up to this are read and discarded so the 413 arrives cleanly
GEOCODE_URL = "https://geocoding-api.open-meteo.com/v1/search"
GEOCODE_MIN_GAP = 1.0            # seconds between upstream geocoding calls (whole server)
TOKEN_MIN = 16                   # a shorter write token is refused (the live server does not start)
# A-Z a-z 0-9 . _ ~ + / = - only (the Bearer token68 alphabet): such a token passes unchanged through an
# EnvironmentFile= line (no quotes, backslashes, # or $ for systemd to strip or expand) and an HTTP header.
TOKEN_RE = re.compile(r"[A-Za-z0-9._~+/=-]+")
TOKEN_CHARS = "A-Z a-z 0-9 . _ ~ + / = -"
WRITE_METHODS = ("PUT", "POST", "PATCH", "DELETE")


def write_tokens(env):
    """The write tokens a state-changing request may carry (TERRACRON_WRITE_TOKEN, plus
    TERRACRON_WRITE_TOKEN_OLD while rotating), as sha256 digests; () = none needed, exactly as
    before tokens existed. ValueError (whose text never contains a token) for a weak one."""
    new, old = env.get("TERRACRON_WRITE_TOKEN", ""), env.get("TERRACRON_WRITE_TOKEN_OLD", "")
    if not new:
        if old:                                         # rotation half done: refuse rather than drop to "no token"
            raise ValueError("TERRACRON_WRITE_TOKEN_OLD is set but TERRACRON_WRITE_TOKEN is empty; set the new token as well, or unset both")
        return ()
    out = []
    for name, v in (("TERRACRON_WRITE_TOKEN", new), ("TERRACRON_WRITE_TOKEN_OLD", old)):
        if not v:
            continue
        if len(v) < TOKEN_MIN:
            raise ValueError(f"{name} is shorter than {TOKEN_MIN} characters; use a longer one (e.g. openssl rand -hex 24)")
        if not TOKEN_RE.fullmatch(v):               # fullmatch: "$" would let a trailing newline through
            raise ValueError(f"{name} may use only the characters {TOKEN_CHARS} (no spaces, quotes or backslashes)")
        out.append(hashlib.sha256(v.encode()).digest())
    return tuple(out)


# Who counts as local for reading the full site document while a write token is set: the same networks
# nginx lets write. deploy/install.sh passes its list (built-in + --write-allow) as TERRACRON_WRITE_ALLOW;
# unset, this built-in list applies (keep it equal to install.sh's WRITE_ALLOW_BUILTIN).
WRITE_ALLOW_BUILTIN = "127.0.0.0/8 ::1 10.0.0.0/8 172.16.0.0/12 192.168.0.0/16 fc00::/7 fe80::/10"
CLIENT_HEADER = "X-TerraCron-Client"   # set by nginx from $remote_addr, overwriting what the client sent


def write_allow(env):
    """TERRACRON_WRITE_ALLOW (CIDRs or addresses, space- or comma-separated) as networks; ValueError names a bad entry."""
    out = []
    for x in re.split(r"[\s,]+", env.get("TERRACRON_WRITE_ALLOW") or WRITE_ALLOW_BUILTIN):
        if x:
            try:
                out.append(ipaddress.ip_network(x, strict=False))
            except ValueError:
                raise ValueError(f"TERRACRON_WRITE_ALLOW: {x[:60]!r} is not an address or CIDR") from None
    return tuple(out)


def client_allowed(addr, nets):
    """True when the client address nginx reported is inside nets. Unreadable = outside (fails closed)."""
    try:
        ip = ipaddress.ip_address(addr.strip())
    except ValueError:
        return False
    if ip.version == 6 and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return any(ip in n for n in nets)


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 32

    def __init__(self, live, port):
        self.live = live
        super().__init__(("127.0.0.1", port), Handler)


class Geocoder:
    def __init__(self):
        self.lock = threading.Lock()
        self.cache = OrderedDict()
        self.last = 0.0

    def search(self, q):
        key = q.lower()
        with self.lock:
            if key in self.cache:
                self.cache.move_to_end(key)
                return self.cache[key]
            if time.time() - self.last < GEOCODE_MIN_GAP:
                return None                            # caller answers 429
            self.last = time.time()
        name, _, rest = q.partition(",")
        url = GEOCODE_URL + "?" + urllib.parse.urlencode(
            {"name": name.strip(), "count": 10 if rest.strip() else 5, "language": "en", "format": "json"})
        req = urllib.request.Request(url, headers={"User-Agent": net.user_agent()})
        with urllib.request.urlopen(req, timeout=15) as r:
            raw = json.loads(r.read(1_000_000))
        res = [{"name": x.get("name"), "admin1": x.get("admin1"), "country": x.get("country"),
                "country_code": x.get("country_code"), "lat": x.get("latitude"), "lon": x.get("longitude"),
                "timezone": x.get("timezone")} for x in raw.get("results") or []]
        want = rest.strip().lower()
        if want:                                        # "Greenwich, England": filter on the part after the comma
            hit = [x for x in res if any(want in (x.get(k) or "").lower() for k in ("admin1", "country", "country_code"))]
            res = hit or res
        out = {"results": res[:5]}
        with self.lock:
            self.cache[key] = out
            while len(self.cache) > 200:
                self.cache.popitem(last=False)
        return out


class Handler(BaseHTTPRequestHandler):
    server_version = "terracron-live/1"
    protocol_version = "HTTP/1.0"
    timeout = 30                        # a client that stops sending mid-request frees its thread

    def log_message(self, fmt, *args):
        msg = fmt % args
        if self._tokens():                      # a client that put the token in a URL must not get it logged
            msg = re.sub(r"\?[^\s\"]*", "?…", msg)
        log.debug("http %s %s", self.address_string(), msg)

    def _authorized(self):
        """True when no write token is configured, or the request carries one (Authorization: Bearer).
        Compared as sha256 digests with hmac.compare_digest: constant time, length included."""
        tokens = self._tokens()
        if not tokens:
            return True
        scheme, _, cand = (self.headers.get("Authorization") or "").strip().partition(" ")
        if scheme.lower() != "bearer":
            cand = ""
        d = hashlib.sha256(cand.strip().encode("utf-8", "surrogateescape")).digest()
        ok = False
        for t in tokens:                                # every token is compared; no early exit
            ok |= hmac.compare_digest(d, t)
        return ok

    def _full_site(self):
        """Whether this client may see home, callsign and time zone (E-3). Always with no write token
        configured; with one: a client inside the write allow-list, or one carrying the token. No
        client-address header = not through nginx (tests, loopback) = local."""
        if not self._tokens():
            return True
        addr = self.headers.get(CLIENT_HEADER)
        return addr is None or client_allowed(addr, self.live.write_allow) or self._authorized()

    # ---- helpers
    @property
    def live(self):
        return self.server.live

    def _tokens(self):
        """The configured write tokens, () when there are none. Read defensively: the error path runs for a handler
        that failed before it had a server, and an embedding Live need not carry the attribute (no token = open, as before)."""
        return getattr(getattr(getattr(self, "server", None), "live", None), "write_tokens", ()) or ()

    def _send(self, code, obj, headers=None):
        body = json.dumps(obj, separators=(",", ":"), ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _send_rev(self, code, obj, rev):
        """A stored document with its revision as the ETag (the body stays the bare document)."""
        self._send(code, obj, {"ETag": f'"{rev}"'})

    def _error(self, code, msg, headers=None):
        self.close_connection = True
        if self.command in WRITE_METHODS:
            self._drain()                   # unread request bytes would turn our close into a reset
        self._send(code, {"error": msg}, headers)

    def _drain(self):
        if getattr(self, "_drained", False):
            return
        self._drained = True
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return
        if 0 < n <= DRAIN_MAX and not self.headers.get("Transfer-Encoding"):
            self.connection.settimeout(10)
            while n > 0:
                got = self.rfile.read(min(n, 65536))
                if not got:
                    break
                n -= len(got)

    def _query(self, q):
        try:
            return urllib.parse.parse_qs(q, keep_blank_values=True, strict_parsing=False, max_num_fields=10)
        except ValueError:
            return None

    def _one(self, qs, name):
        v = qs.get(name)
        return v[0] if v else None

    def _body(self):
        """Parsed JSON body, or None after sending the error response."""
        if self.headers.get("Transfer-Encoding"):
            self._error(411, "send a Content-Length (chunked bodies are not accepted)")
            return None
        try:
            n = int(self.headers.get("Content-Length", ""))
        except ValueError:
            self._error(411, "Content-Length required")
            return None
        if n < 0:
            self._error(400, "bad Content-Length")
            return None
        if n > MAX_BODY:
            self._error(413, f"body larger than {MAX_BODY} bytes")
            return None
        self._drained = True
        self.connection.settimeout(10)
        raw = self.rfile.read(n)
        try:
            return {"doc": json.loads(raw.decode("utf-8"))}
        except (UnicodeDecodeError, ValueError):
            self._error(400, "body is not valid JSON")
            return None

    def _layers(self, qs):
        v = self._one(qs, "layers")
        if v is None:                                   # no parameter: every live layer
            return sorted(self.live.bus.stores)
        if v == "":                                     # "layers=": none (settings/site events only)
            return []
        if not LAYERS_RE.match(v):
            return None
        return [l for l in dict.fromkeys(canon(x) for x in v.split(",")) if l in self.live.bus.stores]

    # ---- routes
    def _guard(self, fn):
        try:
            fn()
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            pass
        except Exception as ex:
            where = self.path.split("?")[0] if self._tokens() else self.path
            log.warning("%s %s failed: %s: %s", self.command, where[:80], type(ex).__name__, ex)
            try:
                self._error(500, "internal error")
            except OSError:
                pass

    def do_GET(self):
        self._guard(self._get)

    def do_PUT(self):
        self._guard(lambda: self._write(self._put))

    def _write(self, fn):
        """Every state-changing method passes here first: with a write token configured, no route
        (not even a 405) is answered without it. Missing and wrong get the same 401."""
        if not self._authorized():
            return self._error(401, "write token required", {"WWW-Authenticate": 'Bearer realm="terracron"'})
        fn()

    def _method_not_allowed(self):
        self._error(405, "method not allowed")

    def do_POST(self):
        self._guard(lambda: self._write(self._method_not_allowed))

    do_DELETE = do_PATCH = do_POST

    def _get(self):
        u = urllib.parse.urlsplit(self.path)
        path, qs = u.path, self._query(u.query)
        if qs is None:
            return self._error(400, "bad query string")
        st = self.live.state
        if path == "/live/stream":
            return self._stream(qs)
        if path == "/live/snapshot":
            layers = self._layers(qs)
            if layers is None:
                return self._error(400, "layers must be comma-separated layer ids")
            now = time.time()
            return self._send(200, {"t": now, "layers": {l: self.live.bus.snapshot(l, now) for l in layers}})
        if path == "/live/status":
            bus = self.live.bus
            with bus.lock:
                layers = {l: bus.layer_status(l) for l in bus.stores}
            return self._send(200, {"t": time.time(), "clients": bus.client_count(), "layers": layers})
        m = SETTINGS_RE.match(path)
        if m:
            if not DISPLAY_RE.match(m.group(1)):
                return self._error(400, "display name must match ^[a-z0-9-]{1,32}$")
            return self._send_rev(200, *st.get_settings(m.group(1), rev=True))
        if path == "/api/displays":
            return self._send(200, {"displays": st.list_displays()})
        if path == "/api/presets":
            return self._send_rev(200, *st.get_presets(rev=True))
        if path == "/api/site":
            doc, rev = st.get_site(rev=True)
            return self._send_rev(200, site_view(doc) if self._full_site() else guest_view(doc), rev)
        if path == "/api/geocode":
            q = (self._one(qs, "q") or "").strip()
            if not 1 <= len(q) <= 100 or any(ord(c) < 32 for c in q):
                return self._error(400, "q must be 1-100 printable characters")
            try:
                res = self.live.geocoder.search(q)
            except Exception as ex:
                return self._error(502, f"geocoder unavailable ({type(ex).__name__})")
            if res is None:
                return self._error(429, "one geocoding search per second")
            return self._send(200, res)
        return self._error(404, "not found")

    def _put(self):
        u = urllib.parse.urlsplit(self.path)
        path = u.path
        st, bus = self.live.state, self.live.bus
        m = SETTINGS_RE.match(path)
        if m and not DISPLAY_RE.match(m.group(1)):
            return self._error(400, "display name must match ^[a-z0-9-]{1,32}$")
        if not m and path not in ("/api/presets", "/api/site"):
            return self._error(404, "not found")
        body = self._body()
        if body is None:
            return
        im = self.headers.get("If-Match")                # the revision the client's edit was based on (E-1)
        try:
            if m:
                doc, rev = st.put_settings(m.group(1), body["doc"], if_match=im, rev=True)
                # the revision rides as the event's SSE id (ev.lastEventId), so the data stays as before
                bus.broadcast_display(m.group(1), f"settings\nid: {rev}", {"display": m.group(1), "settings": doc})
            elif path == "/api/presets":
                doc, rev = st.put_presets(body["doc"], if_match=im, rev=True)
                bus.broadcast_all("presets", doc)
            else:
                doc, rev = st.put_site(body["doc"], if_match=im, rev=True)
                doc = site_view(doc)
                bus.broadcast_all("site", doc, guest_view(doc) if self._tokens() else None)
                self.live.site_changed()
        except Invalid as ex:
            return self._error(400, str(ex))
        except Conflict as ex:                           # an old tab: change nothing, hand it what is stored now
            cur = site_view(ex.doc) if path == "/api/site" else ex.doc
            return self._send_rev(409, {"error": "changed elsewhere since this page loaded it; nothing was saved",
                                        "doc": cur, "rev": ex.rev}, ex.rev)
        return self._send_rev(200, doc, rev)

    def _stream(self, qs):
        layers = self._layers(qs)
        if layers is None:
            return self._error(400, "layers must be comma-separated layer ids")
        display = self._one(qs, "display")
        if display is not None and not DISPLAY_RE.match(display):
            return self._error(400, "display name must match ^[a-z0-9-]{1,32}$")
        bus = self.live.bus
        sub = bus.subscribe(layers, display, guest=not self._full_site())
        if sub is None:
            return self._error(503, "too many live clients")
        self.close_connection = True
        try:
            self.connection.settimeout(20)          # a stalled client can hold only its own thread
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Accel-Buffering", "no")
            self.end_headers()
            self.wfile.write(b"retry: 5000\n: terracron live\n\n")
            self.wfile.flush()
            last_hb = time.time()
            while not sub.dead and not bus.stop.is_set():
                try:
                    chunk = sub.q.get(timeout=1.0)
                except Exception:
                    chunk = None
                if chunk:
                    self.wfile.write(chunk)
                if time.time() - last_hb >= HEARTBEAT_S:
                    self.wfile.write(b": hb\n\n")
                    last_hb = time.time()
                self.wfile.flush()
        except OSError:
            pass
        finally:
            bus.unsubscribe(sub)
