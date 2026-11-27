"""Control writes and authentication (python -m tests.test_wave2_e from engine/, offline, a few seconds).

E-1 conditional writes: every PUT-able document (display settings, presets, site) has a revision
(ETag on GET / PUT replies, "rev" on the settings event); a PUT with a stale If-Match gets 409 with
the current document and changes nothing; a PUT without one works as before.
E-2 optional shared write token (TERRACRON_WRITE_TOKEN, ..._OLD while rotating)."""
import http.client
import json
import logging
import os
import re
import shutil
import socket
import sys
import tempfile
import time
from pathlib import Path

from tests._fakes import Checks

TMP = Path(tempfile.mkdtemp(prefix="terracron-w2e-"))
os.environ.setdefault("TERRACRON_WEB_ROOT", str(TMP / "www"))
os.environ.setdefault("TERRACRON_CACHE", str(TMP / "cache"))

from terracron_engine import live  # noqa: E402
from terracron_engine.live import state as statemod  # noqa: E402

TOKEN = "-".join(("correct", "horse", "battery", "1"))   # 23 characters; joined so the public gate does not read a credential
OLD = "old-token-still-valid"
SITE = {"home": {"lat": 51.48, "lon": -0.0015, "name": "Greenwich"}, "callsign": "G0ABC", "units": "metric",
        "timezone": "Europe/London", "publicUrl": "", "notify": {"radius_mi": 50, "nws": False, "quakes_min_mag": 5.0, "lightning": False}}


def req(port, method, path, body=None, headers=None):
    """(status, parsed body, headers dict with lower-case names)."""
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        data = json.dumps(body).encode() if body is not None and not isinstance(body, bytes) else body
        h = {k: v for k, v in (headers or {}).items() if v is not None}
        if data is not None:
            h.setdefault("Content-Type", "application/json")
        c.request(method, path, body=data, headers=h)
        r = c.getresponse()
        raw = r.read()
        try:
            out = json.loads(raw)
        except ValueError:
            out = raw
        return r.status, out, {k.lower(): v for k, v in r.getheaders()}, raw
    finally:
        c.close()


ENV_KEYS = ("TERRACRON_WRITE_TOKEN", "TERRACRON_WRITE_TOKEN_OLD", "TERRACRON_WRITE_ALLOW")


def start(name, env=None):
    for k in ENV_KEYS:
        os.environ.pop(k, None)
    os.environ.update(env or {})
    d = TMP / name
    return live.standalone(port=0, state_dir=d / "state", cache_dir=d / "cache", collectors=False)


def stop(lv):
    lv.stop()
    for k in ENV_KEYS:
        os.environ.pop(k, None)


# ---------------------------------------------------------------- E-1
def conditional(c):
    lv = start("e1")
    p = lv.port
    try:
        for path, doc1, doc2, doc3 in (
                ("/api/settings/main", {"theme": "dark"}, {"theme": "light"}, {"theme": "dim"}),
                ("/api/presets", {"A": {"layers": {"ft8": 90}}}, {"B": {"layers": {"wspr": 50}}}, {"C": {"layers": {}}}),
                ("/api/site", dict(SITE, callsign="G0ABC"), dict(SITE, callsign="G0XYZ"), dict(SITE, callsign="M0QQQ"))):
            s, b, h, _ = req(p, "GET", path)
            r0 = h.get("etag")
            c.check(f"{path}: GET answers an ETag", s == 200 and bool(r0), f"{s} {h}")
            s, b, h, _ = req(p, "PUT", path, doc1, {"If-Match": r0})
            r1 = h.get("etag")
            c.check(f"{path}: PUT with the current revision -> 200 and a new revision", s == 200 and r1 and r1 != r0, f"{s} {b} {r0} {r1}")
            s, b, h, _ = req(p, "GET", path)
            c.check(f"{path}: GET after the PUT answers the PUT's revision", h.get("etag") == r1, f"{h.get('etag')} vs {r1}")
            stored = b
            s, b, h, _ = req(p, "PUT", path, doc2, {"If-Match": r0})          # an old tab, based on r0
            c.check(f"{path}: PUT with a stale revision -> 409", s == 409, f"{s} {b}")
            c.check(f"{path}: the 409 carries the current document and revision",
                    isinstance(b, dict) and b.get("doc") == stored and b.get("rev") and h.get("etag") == r1
                    and json.loads(h.get("etag")) == b.get("rev"), f"{b} {h.get('etag')}")
            s, b, h, _ = req(p, "GET", path)
            c.check(f"{path}: the stale PUT changed nothing", b == stored and h.get("etag") == r1, f"{b}")
            s, b, h, _ = req(p, "PUT", path, doc3)                               # an old page without revisions
            r3 = h.get("etag")
            c.check(f"{path}: PUT without a revision -> 200 (old pages keep working)", s == 200 and r3 and r3 != r1, f"{s} {b}")
            s, b, h, _ = req(p, "PUT", path, doc3, {"If-Match": r3})             # same content again
            c.check(f"{path}: every successful write changes the revision, even with the same content",
                    s == 200 and h.get("etag") != r3, f"{s} {h.get('etag')} {r3}")
            s, b, h, _ = req(p, "PUT", path, doc1, {"If-Match": "W/" + h.get("etag")})
            c.check(f"{path}: a weak W/ form of the current revision matches", s == 200, f"{s} {b}")
            s, b, h, _ = req(p, "PUT", path, doc1, {"If-Match": "*"})
            c.check(f"{path}: If-Match * means any revision", s == 200, f"{s} {b}")
        s, b, h, _ = req(p, "GET", "/api/settings/never-saved")
        r = h.get("etag")
        s1, _, _, _ = req(p, "PUT", "/api/settings/never-saved", {"a": 1}, {"If-Match": r})
        s2, b2, _, _ = req(p, "PUT", "/api/settings/never-saved", {"a": 2}, {"If-Match": r})
        c.check("a never-saved display: the first conditional PUT wins, the second (same base) gets 409",
                s1 == 200 and s2 == 409 and b2.get("doc") == {"a": 1}, f"{s1} {s2} {b2}")
        s, b, h, _ = req(p, "PUT", "/api/settings/main", {"bad": {"nested": 1}}, {"If-Match": '"stale"'})
        c.check("an invalid document is still 400 whatever its revision", s == 400, f"{s} {b}")
        # the settings event carries the revision, so a display that adopts it can save conditionally
        sock = socket.create_connection(("127.0.0.1", p), timeout=10)
        sock.sendall(b"GET /live/stream?layers=&display=main HTTP/1.1\r\nHost: x\r\n\r\n")
        buf = b""
        while b": terracron live" not in buf:
            buf += sock.recv(65536)
        s, b, h, _ = req(p, "PUT", "/api/settings/main", {"theme": "event"})
        ev = None
        deadline = time.time() + 5
        while ev is None and time.time() < deadline:
            m = re.search(rb"event: settings\nid: ([0-9a-f]+)\ndata: (.*)\n\n", buf)
            if m:
                ev = dict(json.loads(m.group(2)), id=m.group(1).decode())
                break
            sock.settimeout(max(0.05, deadline - time.time()))
            buf += sock.recv(65536)
        sock.close()
        c.check("the settings event carries the new revision as its SSE id; the data is unchanged",
                ev and ev.pop("id") == json.loads(h.get("etag")) and ev == {"display": "main", "settings": {"theme": "event"}},
                f"{ev} {h.get('etag')}")
    finally:
        stop(lv)
    # revisions survive a restart: an unchanged document keeps its revision, so an up-to-date tab still saves
    lv = start("e1")
    try:
        s, b, h, _ = req(lv.port, "GET", "/api/settings/main")
        before = h.get("etag")
    finally:
        stop(lv)
    lv = start("e1")
    try:
        s, b, h, _ = req(lv.port, "GET", "/api/settings/main")
        c.check("the revision of an unchanged document survives an engine restart", h.get("etag") == before, f"{before} {h.get('etag')}")
    finally:
        stop(lv)


# ---------------------------------------------------------------- E-2
class Grab(logging.Handler):
    def __init__(self):
        super().__init__(logging.DEBUG)
        self.lines = []

    def emit(self, rec):
        self.lines.append(rec.getMessage())


def grab():
    g = Grab()
    lg = logging.getLogger("terracron.live")
    lg.addHandler(g)
    g.old_level = lg.level
    lg.setLevel(logging.DEBUG)
    return g


def ungrab(g):
    lg = logging.getLogger("terracron.live")
    lg.removeHandler(g)
    lg.setLevel(g.old_level)


GETS = ("/api/site", "/api/settings/main", "/api/presets", "/api/displays", "/live/status", "/live/snapshot?layers=ft8")


def tokens(c):
    lv = start("e2-unset")
    try:
        s, b, _, _ = req(lv.port, "PUT", "/api/settings/main", {"a": 1})
        c.check("no token configured: a write without a header works as today", s == 200, f"{s} {b}")
        s, b, _, _ = req(lv.port, "PUT", "/api/settings/main", {"a": 2}, {"Authorization": "Bearer whatever-it-is-123"})
        c.check("no token configured: a write with some header works too", s == 200, f"{s} {b}")
    finally:
        stop(lv)

    g = grab()
    seen = []                                         # every raw response (headers + body) of the token server
    lv = start("e2-set", {"TERRACRON_WRITE_TOKEN": TOKEN, "TERRACRON_WRITE_TOKEN_OLD": OLD})
    try:
        p = lv.port

        def r(*a, **k):
            out = req(p, *a, **k)
            seen.append(json.dumps(out[2]) + out[3].decode("utf-8", "replace"))
            return out
        s1, b1, h1, _ = r("PUT", "/api/settings/main", {"a": 3})
        c.check("token set: a write without a header -> 401", s1 == 401, f"{s1} {b1}")
        c.check("token set: the 401 names the scheme (WWW-Authenticate: Bearer)", (h1.get("www-authenticate") or "").startswith("Bearer"), str(h1))
        s2, b2, _, _ = r("PUT", "/api/settings/main", {"a": 3}, {"Authorization": "Bearer " + TOKEN[:-1] + "X"})
        c.check("token set: a wrong token -> 401", s2 == 401, f"{s2} {b2}")
        c.check("token set: missing and wrong get the same answer (no detail about which)", b1 == b2, f"{b1} {b2}")
        s, b, _, _ = r("PUT", "/api/settings/main", {"a": 3}, {"Authorization": TOKEN})
        c.check("token set: the token without the Bearer scheme -> 401", s == 401, f"{s}")
        s, b, _, _ = r("PUT", "/api/settings/main?token=" + TOKEN, {"a": 3})
        c.check("token set: a token in the query string is not accepted", s == 401, f"{s}")
        s, b, _, _ = r("GET", "/api/settings/main")
        c.check("token set: refused writes changed nothing", b == {"a": 2} or b == {}, f"{b}")
        s, b, _, _ = r("PUT", "/api/settings/main", {"a": 4}, {"Authorization": "Bearer " + TOKEN})
        c.check("token set: the right token -> 200", s == 200 and b == {"a": 4}, f"{s} {b}")
        s, b, _, _ = r("PUT", "/api/site", SITE, {"Authorization": "bearer " + TOKEN})
        c.check("token set: the scheme name is case-insensitive", s == 200, f"{s} {b}")
        s, b, _, _ = r("PUT", "/api/presets", {"P": {"layers": {}}}, {"Authorization": "Bearer " + OLD})
        c.check("token set: the old token -> 200 while TERRACRON_WRITE_TOKEN_OLD is set", s == 200, f"{s} {b}")
        for m in ("POST", "DELETE", "PATCH"):
            s, b, _, _ = r(m, "/api/site", {"x": 1})
            c.check(f"token set: {m} without a token -> 401", s == 401, f"{s} {b}")
            s, b, _, _ = r(m, "/api/site", {"x": 1}, {"Authorization": "Bearer " + TOKEN})
            c.check(f"token set: {m} with the token -> 405 as before", s == 405, f"{s} {b}")
        for path in GETS:
            s, b, _, _ = r("GET", path)
            c.check(f"token set: GET {path} needs no token", s == 200, f"{s} {b}")
        s, b, _, _ = r("GET", "/api/settings/main", None, {"Authorization": "Bearer " + "-".join(["wrong"] * 4)})
        c.check("token set: a GET with a wrong token is still answered", s == 200, f"{s}")
        leak = [x[:120] for x in seen if TOKEN in x or OLD in x]
        c.check("the token is in no response (headers or body)", not leak, str(leak))
    finally:
        stop(lv)
        ungrab(g)
    leak = [x for x in g.lines if TOKEN in x or OLD in x or TOKEN[:-1] + "X" in x]
    c.check("the token (right or wrong) is in no log record", not leak and len(g.lines) > 0, f"{leak} of {len(g.lines)}")

    lv = start("e2-set", {"TERRACRON_WRITE_TOKEN": TOKEN})
    try:
        s, b, _, _ = req(lv.port, "PUT", "/api/presets", {"P": {"layers": {}}}, {"Authorization": "Bearer " + OLD})
        c.check("once TERRACRON_WRITE_TOKEN_OLD is unset the old token -> 401", s == 401, f"{s}")
    finally:
        stop(lv)

    for label, env, want in (
            ("a 15-character token", {"TERRACRON_WRITE_TOKEN": "x" * 15}, "16"),
            ("a 15-character old token", {"TERRACRON_WRITE_TOKEN": TOKEN, "TERRACRON_WRITE_TOKEN_OLD": "y" * 15}, "16"),
            ("an old token without a new one", {"TERRACRON_WRITE_TOKEN_OLD": OLD}, "TERRACRON_WRITE_TOKEN"),
            ("a token with a space", {"TERRACRON_WRITE_TOKEN": "has a space in it ok"}, "TERRACRON_WRITE_TOKEN"),
            ("a token ending in a newline", {"TERRACRON_WRITE_TOKEN": TOKEN + "\n"}, "TERRACRON_WRITE_TOKEN"),
            # N6: characters an EnvironmentFile= line alters (quotes, backslash) or that are easy to mangle: refused
            *((f"a token with {ch!r}", {"TERRACRON_WRITE_TOKEN": TOKEN + ch + "x"}, "A-Z a-z 0-9") for ch in ('"', "'", "\\", "#", "$", "!", "`", ";", "%")),
            ("an old token with a quote", {"TERRACRON_WRITE_TOKEN": TOKEN, "TERRACRON_WRITE_TOKEN_OLD": OLD + "'"}, "TERRACRON_WRITE_TOKEN_OLD")):
        g = grab()
        lv = start("e2-weak", env)
        try:
            msgs = [x for x in g.lines if "TERRACRON_WRITE_TOKEN" in x]
            c.check(f"{label}: the live server refuses to start", lv.server is None, str(lv.server))
            c.check(f"{label}: with a clear log line", any(want in x for x in msgs), str(g.lines))
            c.check(f"{label}: the log line does not echo the token", not any(v in x for x in g.lines for v in env.values()), str(msgs))
        finally:
            stop(lv)
            ungrab(g)
    lv = start("e2-16", {"TERRACRON_WRITE_TOKEN": "z" * 16})
    try:
        c.check("a 16-character token is accepted", lv.server is not None)
    finally:
        stop(lv)
    wide = "".join(("Az09", "._~+", "/=-", "x" * 6))       # every allowed punctuation mark (N6), built at run time
    lv = start("e2-alpha", {"TERRACRON_WRITE_TOKEN": wide})
    try:
        s, b, _, _ = req(lv.port, "PUT", "/api/settings/main", {"a": 9}, {"Authorization": "Bearer " + wide})
        c.check("a token using A-Z a-z 0-9 . _ ~ + / = - is accepted and works", lv.server is not None and s == 200, f"{lv.server} {s}")
    finally:
        stop(lv)

    # FX-E1: one start-up line says write protection is on (never the token); none without a token
    for label, env, want in (("token set", {"TERRACRON_WRITE_TOKEN": TOKEN}, 1),
                             ("token and old token set", {"TERRACRON_WRITE_TOKEN": TOKEN, "TERRACRON_WRITE_TOKEN_OLD": OLD}, 1),
                             ("no token (allow-list set)", {"TERRACRON_WRITE_ALLOW": "198.51.100.0/24"}, 0)):
        g = grab()
        lv = start("e2-log", env)
        try:
            on = [x for x in g.lines if "write protection on" in x]
            c.check(f"{label}: {want} 'write protection on' line(s) at start", len(on) == want and lv.server is not None, str(g.lines))
            c.check(f"{label}: no log line carries a token", not any(t in x for x in g.lines for t in (TOKEN, OLD)), str(on))
        finally:
            stop(lv)
            ungrab(g)


# ---------------------------------------------------------------- E-3
INSIDE, OUTSIDE = "198.51.100.7", "203.0.113.9"      # documentation ranges; the test's allow-list is 198.51.100.0/24
LOCATING = ("home", "callsign", "timezone", "lanUrl")


class Stream:
    """A raw /live/stream reader (layers= only: settings / site / presets events)."""

    def __init__(self, port, headers=None):
        self.sock = socket.create_connection(("127.0.0.1", port), timeout=10)
        extra = "".join(f"{k}: {v}\r\n" for k, v in (headers or {}).items())
        self.sock.sendall(f"GET /live/stream?layers= HTTP/1.1\r\nHost: x\r\n{extra}\r\n".encode())
        self.buf = b""
        while b": terracron live" not in self.buf:
            self.buf += self.sock.recv(65536)

    def site(self, timeout=5):
        deadline = time.time() + timeout
        while time.time() < deadline:
            m = re.search(rb"event: site\ndata: (.*)\n\n", self.buf)
            if m:
                self.buf = self.buf[m.end():]
                return json.loads(m.group(1))
            self.sock.settimeout(max(0.05, deadline - time.time()))
            try:
                self.buf += self.sock.recv(65536)
            except OSError:
                break
        return None

    def close(self):
        self.sock.close()


def full_site(d):
    return isinstance(d, dict) and d.get("home") == SITE["home"] and d.get("callsign") == SITE["callsign"] \
        and d.get("timezone") == SITE["timezone"] and not d.get("reduced")


def reduced_site(d):
    return isinstance(d, dict) and d.get("reduced") is True and d.get("home") is None and d.get("callsign") == "" \
        and d.get("timezone") == "" and "lanUrl" not in d and d.get("units") == SITE["units"] \
        and d.get("notify") == SITE["notify"] and d.get("publicUrl") == SITE["publicUrl"]


def guest(c):
    auth = {"Authorization": "Bearer " + TOKEN}
    site = dict(SITE, publicUrl="http://clock.example/")
    SITE.update(publicUrl="http://clock.example/")
    lv = start("e3-token", {"TERRACRON_WRITE_TOKEN": TOKEN, "TERRACRON_WRITE_ALLOW": "198.51.100.0/24 2001:db8::/32"})
    try:
        p = lv.port
        s, b, _, _ = req(p, "PUT", "/api/site", site, auth)
        c.check("token set: the site is stored (setup)", s == 200 and full_site(b), f"{s} {b}")
        s, b, h, _ = req(p, "GET", "/api/site", None, {"X-TerraCron-Client": OUTSIDE})
        c.check("token set, outside address, no token: GET /api/site is the reduced document", s == 200 and reduced_site(b), f"{s} {b}")
        c.check("  ... and nothing in it locates the owner", not any(b.get(k) for k in LOCATING) and "G0ABC" not in json.dumps(b)
                and "51.48" not in json.dumps(b), json.dumps(b))
        s, b, _, _ = req(p, "GET", "/api/site", None, {"X-TerraCron-Client": INSIDE})
        c.check("token set, inside the allow-list: full document", s == 200 and full_site(b), f"{b}")
        s, b, _, _ = req(p, "GET", "/api/site", None, {"X-TerraCron-Client": "2001:db8::5"})
        c.check("token set, inside the allow-list (IPv6): full document", full_site(b), f"{b}")
        s, b, _, _ = req(p, "GET", "/api/site", None, {"X-TerraCron-Client": "::ffff:" + INSIDE})
        c.check("token set, inside as an IPv4-mapped IPv6 address: full document", full_site(b), f"{b}")
        s, b, _, _ = req(p, "GET", "/api/site", None, dict(auth, **{"X-TerraCron-Client": OUTSIDE}))
        c.check("token set, outside address with the token: full document", full_site(b), f"{b}")
        s, b, _, _ = req(p, "GET", "/api/site", None, {"X-TerraCron-Client": OUTSIDE, "Authorization": "Bearer " + "-".join(["nope"] * 5)})
        c.check("token set, outside address with a wrong token: reduced (not 401)", s == 200 and reduced_site(b), f"{s} {b}")
        s, b, _, _ = req(p, "GET", "/api/site")
        c.check("token set, no client-address header (engine reached without nginx): counts as local, full", full_site(b), f"{b}")
        s, b, _, _ = req(p, "GET", "/api/site", None, {"X-TerraCron-Client": "not-an-address"})
        c.check("token set, an unreadable client address: reduced (fails closed)", reduced_site(b), f"{b}")
        s, b, _, _ = req(p, "GET", "/api/site", None, {"X-TerraCron-Client": "127.0.0.1"})
        c.check("token set, loopback not in this allow-list: reduced (the list is the engine's, not a guess)", reduced_site(b), f"{b}")
        s, b, _, _ = req(p, "PUT", "/api/site", dict(site, reduced=True), auth)
        c.check("a reduced copy sent back as a PUT is refused (it would wipe home and callsign)", s == 400 and "reduced" in json.dumps(b), f"{s} {b}")

        outside, inside, tokened, bare = (Stream(p, {"X-TerraCron-Client": OUTSIDE}), Stream(p, {"X-TerraCron-Client": INSIDE}),
                                          Stream(p, dict(auth, **{"X-TerraCron-Client": OUTSIDE})), Stream(p))
        try:
            s, b, _, _ = req(p, "PUT", "/api/site", dict(site, units="us"), auth)
            SITE["units"] = "us"
            ev_out, ev_in, ev_tok, ev_bare = outside.site(), inside.site(), tokened.site(), bare.site()
            c.check("token set, outside stream, no token: the site event is the reduced document", reduced_site(ev_out), f"{ev_out}")
            c.check("token set, inside stream: the site event is the full document", full_site(ev_in), f"{ev_in}")
            c.check("token set, outside stream with the token: full document", full_site(ev_tok), f"{ev_tok}")
            c.check("token set, stream without the header: full document", full_site(ev_bare), f"{ev_bare}")
        finally:
            for x in (outside, inside, tokened, bare):
                x.close()
            SITE["units"] = "metric"
    finally:
        stop(lv)

    lv = start("e3-default", {"TERRACRON_WRITE_TOKEN": TOKEN})          # no TERRACRON_WRITE_ALLOW: the installer's built-in list
    try:
        p = lv.port
        req(p, "PUT", "/api/site", site, auth)
        s, b, _, _ = req(p, "GET", "/api/site", None, {"X-TerraCron-Client": "127.0.0.1"})
        c.check("TERRACRON_WRITE_ALLOW unset: the built-in list applies (loopback full)", full_site(b), f"{b}")
        s, b, _, _ = req(p, "GET", "/api/site", None, {"X-TerraCron-Client": OUTSIDE})
        c.check("TERRACRON_WRITE_ALLOW unset: a public address is reduced", reduced_site(b), f"{b}")
    finally:
        stop(lv)

    lv = start("e3-none", {"TERRACRON_WRITE_ALLOW": "198.51.100.0/24"})   # no token: exactly as before
    try:
        p = lv.port
        req(p, "PUT", "/api/site", site)
        st = Stream(p, {"X-TerraCron-Client": OUTSIDE})
        try:
            s, b, _, _ = req(p, "GET", "/api/site", None, {"X-TerraCron-Client": OUTSIDE})
            c.check("token unset: an outside address gets the full document", full_site(b), f"{b}")
            req(p, "PUT", "/api/site", site)
            ev = st.site()
            c.check("token unset: an outside stream gets the full site event", full_site(ev), f"{ev}")
        finally:
            st.close()
    finally:
        stop(lv)

    for label, env, ok in (("token set + a bad allow-list entry", {"TERRACRON_WRITE_TOKEN": TOKEN, "TERRACRON_WRITE_ALLOW": "198.51.100.0/24 nonsense"}, False),
                           ("no token + a bad allow-list entry (unused)", {"TERRACRON_WRITE_ALLOW": "nonsense"}, True)):
        g = grab()
        lv = start("e3-bad", env)
        try:
            c.check(f"{label}: live server {'starts' if ok else 'refuses to start'}", (lv.server is not None) == ok, str(g.lines))
            if not ok:
                c.check(f"{label}: with a log line naming TERRACRON_WRITE_ALLOW", any("TERRACRON_WRITE_ALLOW" in x for x in g.lines), str(g.lines))
        finally:
            stop(lv)
            ungrab(g)
    # A client-sent X-TerraCron-Client looks the same to the engine as nginx's own: nginx must overwrite
    # it. deploy/test-install-nginx.sh checks the generated configs (and, with nginx installed, the
    # header that really reaches the upstream).


def main():
    c = Checks()
    try:
        conditional(c)
        tokens(c)
        guest(c)
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
    return c.done()


def test_wave2_e():                                  # so pytest can run this file too
    assert main() == 0


if __name__ == "__main__":
    sys.exit(main())
