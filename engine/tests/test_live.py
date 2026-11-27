"""Live bus checks: run `python -m tests.test_live` from engine/ (offline, ~10 s).

  python -m tests.test_live --smoke 180   also runs the real collectors for 180 s
                                          (network) and prints what arrived per layer

1. HTTP API on a free port with a temp state dir: settings round-trip, bad
   display names (400), oversize / non-JSON / chunked bodies, presets, site.
2. SSE: snapshot with an injected item, then items / settings / heartbeat events.
3. Parsers against recorded samples in tests/samples/ (FT-8 MQTT, wspr.live,
   DX cluster, RBN, POTA, NWS + zone geometry), the MQTT client against a fake
   broker, NWS poll/remove logic, idle DX/RBN without a callsign, SOTA off.
4. live_status reaches a real Engine's manifest.
"""
import http.client
import json
import os
import shutil
import socket
import sys
import tempfile
import threading
import time
from pathlib import Path

TMP = Path(tempfile.mkdtemp(prefix="terracron-live-test-"))
os.environ.setdefault("TERRACRON_WEB_ROOT", str(TMP / "www"))
os.environ.setdefault("TERRACRON_CACHE", str(TMP / "cache"))
sys.path.insert(0, ".")

from terracron_engine import live  # noqa: E402
from terracron_engine.live import bus as busmod, collectors, geo, mqtt, server as srv, state as statemod  # noqa: E402

SAMPLES = Path(__file__).parent / "samples"
FAILS = []


def check(name, ok, detail=""):
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  ({detail})" if detail else ""))
    if not ok:
        FAILS.append(name)


def req(port, method, path, body=None, headers=None):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        c.request(method, path, body=body, headers=headers or {})
        r = c.getresponse()
        data = r.read()
        try:
            return r.status, json.loads(data)
        except ValueError:
            return r.status, data
    finally:
        c.close()


def raw_request(port, data):
    s = socket.create_connection(("127.0.0.1", port), timeout=10)
    s.sendall(data)
    out = b""
    try:
        while True:
            chunk = s.recv(65536)
            if not chunk:
                break
            out += chunk
    except OSError:
        pass
    s.close()
    return out


def fake_item(lid, n, t=None):
    return {"id": f"test:{n}", "t": t or time.time(), "layer": lid, "lat": 40.0 + n / 10, "lon": -96.0,
            "lat2": 51.5, "lon2": -0.1, "call": f"TEST{n}", "call2": "TESTRX", "band": "20m",
            "freq_khz": 14074.0, "mode": "FT8", "snr": -10, "label": f"TEST{n}"}


class SSEReader:
    def __init__(self, port, path):
        self.sock = socket.create_connection(("127.0.0.1", port), timeout=10)
        self.sock.sendall(f"GET {path} HTTP/1.1\r\nHost: x\r\n\r\n".encode())
        self.buf = b""
        self.head = None

    def _fill(self, deadline):
        self.sock.settimeout(max(0.05, deadline - time.time()))
        chunk = self.sock.recv(65536)
        if not chunk:
            raise EOFError
        self.buf += chunk

    def headers(self, timeout=5):
        deadline = time.time() + timeout
        while b"\r\n\r\n" not in self.buf:
            self._fill(deadline)
        self.head, self.buf = self.buf.split(b"\r\n\r\n", 1)
        return self.head.decode()

    def next_block(self, timeout=5):
        """Next SSE block (event or comment) as (event, data | comment text)."""
        deadline = time.time() + timeout
        while b"\n\n" not in self.buf:
            if time.time() > deadline:
                raise TimeoutError
            self._fill(deadline)
        block, self.buf = self.buf.split(b"\n\n", 1)
        ev, data, comment = None, [], []
        for line in block.decode().split("\n"):
            if line.startswith("event: "):
                ev = line[7:]
            elif line.startswith("data: "):
                data.append(line[6:])
            elif line.startswith(":"):
                comment.append(line[1:].strip())
        if ev:
            return ev, json.loads("\n".join(data))
        return None, " ".join(comment)

    def until(self, event, timeout=5):
        deadline = time.time() + timeout
        seen = []
        while time.time() < deadline:
            ev, data = self.next_block(deadline - time.time())
            seen.append(ev or f":{data}")
            if ev == event or (event.startswith(":") and ev is None and data == event[1:]):
                return data, seen
        raise TimeoutError(f"no {event}; saw {seen}")

    def close(self):
        self.sock.close()


# ------------------------------------------------------------------ 1. HTTP API

def test_http(lv):
    p = lv.port
    doc = {"layers": {"ft8": 80, "nws-alerts": 100}, "theme": "night", "kiosk": True}
    code, body = req(p, "PUT", "/api/settings/kitchen-1", json.dumps(doc), {"Content-Type": "application/json"})
    check("settings PUT 200", code == 200 and body == doc, f"{code}")
    code, body = req(p, "GET", "/api/settings/kitchen-1")
    check("settings GET round-trip", code == 200 and body == doc)
    check("settings persisted", json.loads((TMP / "state/settings/kitchen-1.json").read_text()) == doc)
    (TMP / "state/settings/not a display.json").write_text("{}")         # a stray file never shows up
    code, body = req(p, "GET", "/api/displays")
    check("displays lists saved displays only", code == 200 and body.get("displays") == ["kitchen-1"], f"{code} {body}")
    code, body = req(p, "GET", "/api/settings/never-set")
    check("settings GET unknown display = {}", code == 200 and body == {})
    for bad in ("..%2Fx", "A", "a" * 40, "", "a/b", "..", "%2e%2e", "k%00"):
        g = req(p, "GET", "/api/settings/" + bad)[0]
        u = req(p, "PUT", "/api/settings/" + bad, "{}", {"Content-Type": "application/json"})[0]
        check(f"bad display {bad[:12]!r} -> 400", g == 400 and u == 400, f"GET {g} PUT {u}")
    stray = [x.name for x in (TMP / "state").rglob("*") if x.is_file()
             and x.parent.name not in ("settings", "state")]
    check("no files written outside the state dir layout", not stray, str(stray))
    big = json.dumps({"x": "y" * (64 * 1024)})
    code, _ = req(p, "PUT", "/api/settings/kitchen-1", big, {"Content-Type": "application/json"})
    check("oversize body -> 413", code == 413, f"{code}")
    code, _ = req(p, "PUT", "/api/settings/kitchen-1", "not json {", {"Content-Type": "application/json"})
    check("non-JSON body -> 400", code == 400, f"{code}")
    code, _ = req(p, "PUT", "/api/settings/kitchen-1", "[1, 2]", {"Content-Type": "application/json"})
    check("non-object settings -> 400", code == 400, f"{code}")
    out = raw_request(p, b"PUT /api/settings/kitchen-1 HTTP/1.1\r\nHost: x\r\nTransfer-Encoding: chunked\r\n\r\n"
                         b"2\r\n{}\r\n0\r\n\r\n")
    check("chunked body -> 411", out.startswith(b"HTTP/1.0 411"), out[:20].decode(errors="replace"))
    code, _ = req(p, "POST", "/api/settings/kitchen-1", "{}")
    check("POST -> 405", code == 405, f"{code}")
    code, _ = req(p, "GET", "/api/nothing")
    check("unknown path -> 404", code == 404, f"{code}")
    code, _ = req(p, "GET", "/live/snapshot?layers=1741;rm")
    check("bad layers param -> 400", code == 400, f"{code}")
    code, body = req(p, "GET", "/live/snapshot?layers=")
    code2, body2 = req(p, "GET", "/live/snapshot")
    check("layers= means none, no layers param means all", body["layers"] == {} and set(body2["layers"]) == set(live.CAPS))

    code, pre = req(p, "GET", "/api/presets")
    check("seeded presets: the three starters", code == 200 and set(pre) == {"Storm watch", "Wind & sea", "Air & fire"}
          and pre["Storm watch"]["layers"].get("precip-radar") is not None and "wave-height" in pre["Wind & sea"]["layers"], f"{sorted(pre)}")
    bad = {"X": {"layers": {"ft8": 150}}}
    check("preset opacity 150 -> 400", req(p, "PUT", "/api/presets", json.dumps(bad))[0] == 400)
    bad = {"X": {"layers": {"../1": 50}}}
    check("preset bad layer id -> 400", req(p, "PUT", "/api/presets", json.dumps(bad))[0] == 400)
    pre["Night"] = {"layers": {"satellite-ir-bw": 70}, "sets": {"forecast-fields": "cloudcover"}}
    code, body = req(p, "PUT", "/api/presets", json.dumps(pre))
    check("presets PUT round-trip", code == 200 and req(p, "GET", "/api/presets")[1] == pre, f"{code} {body if code != 200 else ''}")

    code, site = req(p, "GET", "/api/site")
    check("default site", code == 200 and site["callsign"] == "" and site["units"] == "us"
          and set(site["notify"]) == {"radius_mi", "nws", "quakes_min_mag", "lightning"}, json.dumps(site))
    good = {"home": {"lat": 51.4779, "lon": -0.0015, "name": "Home", "color": "#ff8800"}, "callsign": "", "units": "us",
            "timezone": "Europe/London",
            "notify": {"radius_mi": 150, "nws": True, "quakes_min_mag": 5.0, "lightning": True}}
    code, body = req(p, "PUT", "/api/site", json.dumps(good))
    got = req(p, "GET", "/api/site")[1]; got.pop("lanUrl", None)          # the server's own LAN guess, shown while publicUrl is empty: never part of the stored document
    check("site PUT round-trip", code == 200 and got == {"publicUrl": "", **good}, f"{code} {body}")
    for bad in ({"callsign": "<script>"}, {"callsign": "x" * 30}, {"home": {"lat": 95, "lon": 0, "name": ""}},
                {"units": "imperial"}, {"notify": {"radius_mi": "far"}}, {"extra": 1}, {"notify": {"nws": "yes"}},
                {"timezone": "../../etc/localtime"}, {"timezone": "Mars/Olympus"},
                {"home": {"lat": 1, "lon": 1, "name": "x", "color": "red; x"}}):
        code, _ = req(p, "PUT", "/api/site", json.dumps(bad))
        check(f"site {list(bad)[0]} invalid -> 400", code == 400, f"{code}")
    code, _ = req(p, "GET", "/api/geocode?q=" + "x" * 101)
    check("geocode long q -> 400", code == 400, f"{code}")


# ------------------------------------------------------------------ 2. SSE

def test_sse(lv):
    p, bus = lv.port, lv.bus
    srv.HEARTBEAT_S = 1
    bus.publish("ft8", [fake_item("ft8", 1), fake_item("ft8", 2, t=time.time() - 3600)])  # 2 is outside 30 min
    code, snap = req(p, "GET", "/live/snapshot?layers=1741,1854")
    ids = [it["id"] for it in snap["layers"]["ft8"]["items"]]
    check("snapshot JSON has the injected item (not the stale one)", code == 200 and ids == ["test:1"], str(ids))
    r = SSEReader(p, "/live/stream?layers=1741,1854&display=kitchen-1")
    head = r.headers()
    check("stream is text/event-stream", "200" in head.split("\r\n")[0] and "text/event-stream" in head)
    snaps = {}
    try:
        deadline = time.time() + 5
        while len(snaps) < 2:
            if time.time() > deadline:
                raise TimeoutError(f"snapshots for {sorted(snaps)} only")
            ev, data = r.next_block()
            if ev == "snapshot":
                snaps[data["layer"]] = data
        check("SSE snapshot per requested layer", set(snaps) == {"ft8", "nws-alerts"})
        check("SSE snapshot carries the injected item",
              [it["id"] for it in snaps["ft8"]["items"]] == ["test:1"] and "status" in snaps["ft8"])
        bus.publish("ft8", [fake_item("ft8", 3)])
        bus.publish("wspr", [fake_item("wspr", 4)])                  # not subscribed
        data, seen = r.until("items")
        ids = [i["id"] for i in data["items"]]
        check("SSE items event for new item (subscribed layers only)", data["layer"] == "ft8" and ids == ["test:3"],
              f"{data['layer']} {ids} {seen}")
        req(p, "PUT", "/api/settings/other-display", json.dumps({"a": 1}))
        req(p, "PUT", "/api/settings/kitchen-1", json.dumps({"b": 2}))
        data, seen = r.until("settings")
        check("SSE settings event only for this display", data == {"display": "kitchen-1", "settings": {"b": 2}}, str(data))
        _, seen = r.until(":hb", timeout=4)
        check("SSE heartbeat comment", True, f"after {seen}")
        bus.remove("ft8", ["test:3"])
        data, _ = r.until("remove")
        check("SSE remove event", data == {"layer": "ft8", "ids": ["test:3"]}, str(data))
    except (TimeoutError, EOFError) as ex:
        check("SSE stream", False, f"{type(ex).__name__}: {ex}")
    finally:
        r.close()
    s = busmod.Subscriber(["ft8"], None)
    for i in range(busmod.QUEUE_MAX + 1):
        s.offer(b"x")
    check("slow subscriber is dropped, not waited on", s.dead)


# ------------------------------------------------------------------ 3. parsers + collectors

def test_parsers(lv):
    msgs = json.loads((SAMPLES / "pskreporter_ft8.json").read_text())["messages"]
    items = [collectors.parse_pskr(json.dumps(m["payload"])) for m in msgs]
    ok = [i for i in items if i]
    check("FT-8 MQTT payloads parse", len(ok) == len(msgs) and len({i["id"] for i in ok}) == len(ok), f"{len(ok)}/{len(msgs)}")
    check("FT-8 items complete", all(-90 <= i["lat"] <= 90 and -180 <= i["lon"] <= 180 and i["lat2"] is not None
                                     and i["band"] and i["freq_khz"] and i["call"] and i["call2"] for i in ok))
    loc = geo.locator_to_latlon("FN31pr")
    check("Maidenhead FN31pr", abs(loc[0] - 41.7292) < 0.01 and abs(loc[1] - (-72.7083)) < 0.01, str(loc))
    loc = geo.locator_to_latlon("EM89bt81di")
    check("Maidenhead 10-char EM89bt81di", abs(loc[0] - 39.7973) < 0.001 and abs(loc[1] - (-83.8488)) < 0.001, str(loc))
    check("Maidenhead rejects junk", geo.locator_to_latlon("ZZ99") is None and geo.locator_to_latlon("") is None)

    doc = json.loads((SAMPLES / "wsprlive_rx.json").read_text())
    items, max_id = collectors.parse_wspr(doc)
    check("wspr.live rows parse", len(items) == len(doc["data"]) and max_id >= max(int(r[0]) for r in doc["data"]),
          f"{len(items)} max_id {max_id}")
    check("WSPR items: band, miles, mode", all(i["band"] and i["dist_mi"] is not None and i["mode"] for i in items))
    q = collectors.WSPR.query(type("W", (), {"last_id": 5, "SAMPLE": 500})(), "")
    check("WSPR query filters by time and id", "time > now() - INTERVAL 30 MINUTE" in q and "id > 5" in q and "LIMIT 500" in q)

    cty = geo.Cty((SAMPLES / "cty_subset.dat").read_text(encoding="latin-1"))
    check("cty: CX/N7JI -> Uruguay", cty.lookup("CX/N7JI")[0] == "Uruguay")
    check("cty: KM3T-5-# -> US district 3", cty.lookup("KM3T-5-#") == ("United States", 40.2, -77.0))
    check("cty: lon sign flipped (Japan east)", cty.lookup("JA1ADU")[2] > 100)
    check("cty: US call on the exact list still placed by call area", cty.lookup("AA0BY") == ("United States", 41.5, -97.5),
          str(cty.lookup("AA0BY")))
    lines = (SAMPLES / "dxcluster_lines.txt").read_text().splitlines()
    spots = [l for l in lines if l.startswith("DX de") and "BROKEN" not in l]
    items = [collectors.parse_dx_line(l, cty) for l in lines]
    ok = [i for i in items if i]
    check("DX cluster lines parse (junk ignored)", len(ok) == len(spots), f"{len(ok)}/{len(spots)}")
    check("DX items kind dxc with both ends", all(i["kind"] == "dxc" and i["lat2"] is not None and i["band"] for i in ok))
    check("DX trailing locator -> spotter grid", ok[-1]["prec2"] == "grid", str(ok[-1].get("prec2")))
    lines = (SAMPLES / "rbn_lines.txt").read_text().splitlines()
    ok = [i for i in (collectors.parse_dx_line(l, cty, kind="rbn") for l in lines) if i]
    check("RBN lines parse", len(ok) == 5, str(len(ok)))
    check("RBN snr / wpm / skimmer call", all(i["snr"] is not None and i["wpm"] and "-" not in i["call2"]
                                              and i["mode"] == "CW" for i in ok), json.dumps(ok[0])[:200])

    spots = json.loads((SAMPLES / "pota_activator.json").read_text())
    items = collectors.parse_pota(spots, cty=cty)
    check("POTA spots parse", len(items) == sum(1 for s in spots if not s.get("invalid")), f"{len(items)}/{len(spots)}")
    check("POTA items: park, time, place", all(i["park"] and i["t"] > 1.7e9 and i["lat"] is not None for i in items))

    nws = json.loads((SAMPLES / "nws_alerts.json").read_text())
    zone = json.loads((SAMPLES / "nws_zone_NCZ205.json").read_text())
    feats = nws["features"]
    with_geom = [f for f in feats if f["geometry"]]
    its = [collectors.nws_alert_item(f, geo.geometry_rings(f["geometry"])) for f in with_geom]
    check("NWS alerts with geometry -> items", all(its) and all(i["polygon"] and i["event"] and i["expires"] for i in its))
    zrings = geo.simplify_rings(geo.geometry_rings(zone["geometry"]), max_points=400)
    zf = [f for f in feats if not f["geometry"] and f["properties"]["status"] == "Actual"][0]
    it = collectors.nws_alert_item(zf, zrings)
    n = sum(len(r) for r in it["polygon"])
    check("NWS zone-only alert -> polygon from zone, simplified", it and 4 <= n <= 600
          and 34 < it["lat"] < 37 and -77 < it["lon"] < -75, f"{n} points, centroid {it['lat']},{it['lon']}")
    tf = [f for f in feats if f["properties"]["status"] != "Actual"][0]
    check("NWS Test alerts dropped", collectors.nws_alert_item(tf, zrings) is None)


def test_nws_poll(lv):
    nws = json.loads((SAMPLES / "nws_alerts.json").read_text())
    zone = (SAMPLES / "nws_zone_NCZ205.json").read_bytes()
    calls = []
    real = collectors.http_get

    def fake(url, headers=None, timeout=60, limit=0):
        calls.append(url)
        if url.startswith(collectors.NWS.URL):
            return json.dumps(nws).encode()
        if url == "https://api.weather.gov/zones/forecast/NCZ205":
            return zone
        raise AssertionError(f"unexpected fetch {url}")

    collectors.http_get = fake
    try:
        c = collectors.NWS(lv)
        c.ZONE_GAP = 0
        c.poll()
        have = set(lv.bus.stores["nws-alerts"].items)
        actual = [f for f in nws["features"] if f["properties"]["status"] == "Actual"]
        check("NWS poll publishes every Actual alert", have == {f["properties"]["id"] for f in actual}, f"{len(have)}")
        check("NWS zone fetched once and cached on disk", calls.count("https://api.weather.gov/zones/forecast/NCZ205") == 1
              and (lv.cache_dir / "nws_zones/forecast-NCZ205.json").exists())
        c2 = collectors.NWS(lv)
        c2.poll()
        check("NWS zone cache reused by a new collector", calls.count("https://api.weather.gov/zones/forecast/NCZ205") == 1)
        gone = actual[0]["properties"]["id"]
        nws["features"] = [f for f in nws["features"] if f["properties"]["id"] != gone]
        c.poll()
        check("NWS alert gone from feed -> removed", gone not in lv.bus.stores["nws-alerts"].items
              and gone in lv.bus.removed["nws-alerts"])
        check("NWS status data_time = feed updated", lv.engine.man["layers"]["nws-alerts"]["status"].get("data_time"))
        # "updated" is the last CHANGE of the alert set, not a heartbeat: a quiet spell is not an old feed
        st = lambda: lv.engine.man["layers"]["nws-alerts"]["status"]
        nws["updated"] = time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(time.time() - 1200))      # unchanged for 20 min
        c.poll()
        lv.bus._report("nws-alerts", force=True)
        check("NWS: a feed unchanged for 20 min is still current (data_time = our last good poll)",
              abs(st()["data_time"] - time.time()) < 30, f"age {time.time() - st()['data_time']:.0f} s")
        check("NWS: the clients' last_item stays the feed's own stamp",
              abs(lv.bus.status["nws-alerts"]["last_item"] - (time.time() - 1200)) < 30)
        nws["updated"] = time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(time.time() - 2700))      # 45 min: stuck
        stuck_at = time.time() - 2700
        lv.engine.man["layers"]["nws-alerts"]["status"].pop("data_time", None)
        lv.bus.status["nws-alerts"].update(last_item=None, current=None)
        c.poll()
        lv.bus._report("nws-alerts", force=True)
        check("NWS: a feed unchanged for 45 min is called old (data_time = its stamp)",
              abs(st()["data_time"] - stuck_at) < 30, f"age {time.time() - st()['data_time']:.0f} s")
    finally:
        collectors.http_get = real


def test_nws_incomplete_removed(lv):
    """An alert published with only some of its zone shapes (the fetch budget ran out) still
    disappears when it leaves the feed."""
    nws = json.loads((SAMPLES / "nws_alerts.json").read_text())
    zone = (SAMPLES / "nws_zone_NCZ205.json").read_bytes()
    zf = [f for f in nws["features"] if not f["geometry"] and f["properties"]["status"] == "Actual"][0]
    aid = zf["properties"]["id"]
    zf["properties"]["affectedZones"] = ["https://api.weather.gov/zones/forecast/NCZ205",
                                         "https://api.weather.gov/zones/forecast/NCZ206"]
    real = collectors.http_get

    def fake(url, headers=None, timeout=60, limit=0):
        if url.startswith(collectors.NWS.URL):
            return json.dumps(nws).encode()
        if url.endswith("NCZ205"):
            return zone
        raise AssertionError(f"unexpected fetch {url}")      # budget 1: the second zone is never fetched

    collectors.http_get = fake
    try:
        lv.bus.remove("nws-alerts", list(lv.bus.stores["nws-alerts"].items))      # start from an empty layer
        c = collectors.NWS(lv)
        c.zdir = TMP / "nws_zones_partial"
        c.zdir.mkdir(exist_ok=True)
        c.ZONE_BUDGET = 1
        c.ZONE_GAP = 0
        c.poll()
        check("NWS: an alert with only some zone shapes is shown", aid in lv.bus.stores["nws-alerts"].items)
        nws["features"] = [f for f in nws["features"] if f["properties"]["id"] != aid]
        c.poll()
        check("NWS: that alert is removed when it leaves the feed",
              aid not in lv.bus.stores["nws-alerts"].items and aid in lv.bus.removed["nws-alerts"])
    finally:
        collectors.http_get = real


def test_mqtt():
    msgs = json.loads((SAMPLES / "pskreporter_ft8.json").read_text())["messages"][:3]
    srv_sock = socket.socket()
    srv_sock.bind(("127.0.0.1", 0))
    srv_sock.listen(1)
    port = srv_sock.getsockname()[1]
    got_sub = []

    def broker():
        conn, _ = srv_sock.accept()
        conn.settimeout(5)
        conn.recv(1024)                                        # CONNECT
        conn.sendall(bytes([0x20, 2, 0, 0]))                   # CONNACK ok
        got_sub.append(conn.recv(1024))                        # SUBSCRIBE
        conn.sendall(bytes([0x90, 3, 0, 1, 0]))                # SUBACK
        pk = b"".join(mqtt.publish_packet(m["topic"], json.dumps(m["payload"]).encode()) for m in msgs)
        conn.sendall(pk[:7])                                   # split mid-packet
        time.sleep(0.2)
        conn.sendall(pk[7:])
        time.sleep(0.2)
        conn.close()

    t = threading.Thread(target=broker, daemon=True)
    t.start()
    sub = mqtt.Subscriber("127.0.0.1", port, ["pskr/filter/v2/+/FT8/#"])
    out, err = [], None
    try:
        for topic, payload in sub.messages(threading.Event()):
            out.append((topic, json.loads(payload)))
    except mqtt.MQTTError as ex:
        err = str(ex)
    check("MQTT client: 3 PUBLISH across split reads", [o[0] for o in out] == [m["topic"] for m in msgs]
          and out[0][1] == msgs[0]["payload"], f"{len(out)} msgs")
    check("MQTT client: subscribe topic sent", b"pskr/filter/v2/+/FT8/#" in got_sub[0])
    check("MQTT client: broker close raises", err == "connection closed by broker", str(err))
    srv_sock.close()


def test_telnet_session(lv):
    """DX-cluster session against a local fake node. The login token is a test
    string that is not a callsign (no digit) and never leaves this machine."""
    token = "TESTLOGIN"
    lines = [l for l in (SAMPLES / "dxcluster_lines.txt").read_text().splitlines() if l.startswith("DX de")][:2]
    srv_sock = socket.socket()
    srv_sock.bind(("127.0.0.1", 0))
    srv_sock.listen(1)
    port = srv_sock.getsockname()[1]
    got = {}

    def node():
        conn, _ = srv_sock.accept()
        conn.settimeout(5)
        conn.sendall(bytes([255, 253, 1]) + b"Welcome\r\nPlease enter your call: ")   # IAC DO ECHO + prompt
        data = b""
        while b"\r\n" not in data:
            data += conn.recv(1024)
        got["login"] = data
        conn.sendall(("\r\n".join(["WWV de X <21>: SFI=150"] + lines) + "\r\n").encode())
        time.sleep(2.5)
        conn.close()

    threading.Thread(target=node, daemon=True).start()
    cty = geo.Cty((SAMPLES / "cty_subset.dat").read_text(encoding="latin-1"))
    real = lv.state.callsign
    lv.state.callsign = lambda: token
    c = collectors.DXCluster(lv)
    err = None
    try:
        c.session("127.0.0.1", port, token, cty)
    except ConnectionError as ex:
        err = str(ex)
    finally:
        lv.state.callsign = real
    srv_sock.close()
    check("telnet: refuses options, then logs in with the configured login",
          got.get("login", b"").endswith(token.encode() + b"\r\n") and got["login"].startswith(bytes([255, 252, 1])),
          repr(got.get("login")))
    ids = [i for i in lv.bus.stores["dx-spots"].items if i.startswith("dxc:")]
    check("telnet: spot lines become 1743 items", len(ids) == len(lines), str(ids))
    check("telnet: node closing is an error (collector retries)", err is not None and "closed" in err, str(err))


def test_idle_and_sota(lv):
    real_conn, real_get = socket.create_connection, collectors.http_get

    def no_net(*a, **k):
        raise AssertionError("network used")

    socket.create_connection = no_net
    collectors.http_get = no_net
    try:
        bus = lv.bus
        stop = threading.Event()                               # private stop for these collector threads
        cs = [collectors.DXCluster(lv), collectors.RBN(lv), collectors.SOTA(lv)]
        for c in cs:
            c.stop = stop
            c.start()
        time.sleep(1.0)
        s43, s51 = bus.layer_status("dx-spots"), bus.layer_status("sota")
        check("DX/RBN idle without a callsign", s43["state"] == "idle" and s43["note"] == collectors.NEED_CALLSIGN, str(s43))
        check("DX status reaches the engine", lv.engine.man["layers"]["dx-spots"]["status"].get("note") == collectors.NEED_CALLSIGN)
        check("SOTA disabled, no network", s51["state"] == "disabled" and "approval" in s51["note"], str(s51))
        stop.set()
    finally:
        socket.create_connection, collectors.http_get = real_conn, real_get


def test_engine_status():
    from terracron_engine.__main__ import Engine
    from terracron_engine.layers import ALL
    eng = Engine([l for l in ALL if l.kind == "live"])
    lv = live.Live(eng, port=0, state_dir=TMP / "state-engine", cache_dir=TMP / "cache-engine").start(
        run_collectors=False, bind_now=True)
    try:
        lv.bus.set_status("pota", "running", note="test note", data_time=1234.0)
        st = eng.man["layers"]["pota"]["status"]
        check("live_status lands in the real Engine manifest", st.get("data_time") == 1234.0 and "test note" in st.get("note", ""),
              json.dumps(st))
        check("live layers are kind=live with no run", all(l.run is None and l.kind == "live"
                                                           for l in ALL if l.id in live.CAPS) and
              {l.id for l in ALL if l.kind == "live"} >= set(live.CAPS))
    finally:
        lv.stop()


# ------------------------------------------------------------------ smoke run

def smoke(seconds):
    d = Path(tempfile.mkdtemp(prefix="terracron-live-smoke-"))
    lv = live.standalone(0, d / "state", d / "cache")
    print(f"smoke: live bus on 127.0.0.1:{lv.port}, state {d}, running {seconds} s")
    t0 = time.time()
    r = SSEReader(lv.port, "/live/stream?layers=1741,1742,1743,1766,1851,1854&display=smoke")
    r.headers()
    counts, first = {}, {}
    while time.time() - t0 < seconds:
        try:
            ev, data = r.next_block(timeout=5)
        except TimeoutError:
            continue
        if ev in ("snapshot", "items"):
            n = len(data["items"])
            counts[data["layer"]] = counts.get(data["layer"], 0) + n
            if n and data["layer"] not in first:
                first[data["layer"]] = (round(time.time() - t0, 1), data["items"][0])
    r.close()
    code, status = req(lv.port, "GET", "/live/status")
    print(f"\nsmoke after {round(time.time() - t0)} s (items received over SSE; status from /live/status):")
    for lid in sorted(live.CAPS):
        s = status["layers"][lid]
        f = first.get(lid)
        age = f"newest item {round(time.time() - s['last_item'])} s old" if s["last_item"] else "no items"
        print(f"  {lid}: {counts.get(lid, 0):>6} items  state={s['state']:<8} {age}; "
              f"first after {f[0] if f else '-'} s; note={s['note']!r} error={s['error']!r}")
    for lid, (_, it) in sorted(first.items()):
        short = {k: it[k] for k in list(it)[:14] if k != "polygon"}
        print(f"  sample {lid}: {json.dumps(short)[:300]}")
    lv.stop()
    shutil.rmtree(d, ignore_errors=True)
    return counts, status


def main(argv):
    if argv[:1] == ["--smoke"]:
        counts, status = smoke(int(argv[1]) if len(argv) > 1 else 180)
        want = ["ft8", "wspr", "pota", "nws-alerts"]
        missing = [l for l in want if not counts.get(l)]
        print("SMOKE", "PASS" if not missing else f"FAIL (no items for {missing})")
        return 1 if missing else 0
    lv = live.standalone(0, TMP / "state", TMP / "cache", collectors=False)
    try:
        test_http(lv)
        test_sse(lv)
        test_parsers(lv)
        test_nws_poll(lv)
        test_nws_incomplete_removed(lv)
        test_telnet_session(lv)
        test_idle_and_sota(lv)
    finally:
        lv.stop()
    test_mqtt()
    test_engine_status()
    shutil.rmtree(TMP, ignore_errors=True)
    print(f"\n{'ALL PASS' if not FAILS else 'FAILED: ' + ', '.join(FAILS)}")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
