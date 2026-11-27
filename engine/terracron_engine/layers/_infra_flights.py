"""Shared live-flight snapshot for the flight layers (aircraft-adsb by region, flights-by-airline by airline).

Source: adsb.lol v2 API (https://api.adsb.lol, data under ODbL 1.0). It is free and
key-free; its terms ask callers to be gentle ("rate limits are dynamic") and to
get in touch before production use. It has no global "all aircraft" query for
non-feeders, but /v2/type/<t1,t2,...> returns every aircraft of the listed ICAO
type designators worldwide, so one request with the airliner (+ fractional
bizjet) types is one global fetch of commercial traffic (~4 MB JSON, ~0.9 MB
gzipped). Both layers share the snapshot below: at most one upstream call per
SNAPSHOT_TTL, kept on disk so an engine restart does not fetch again.

Rejected: OpenSky /states/all (terms require a written licence for any
automated-system use of the REST API, even non-profit); airplanes.live (the API
answers anonymous callers with 403 "contact us").
"""
import gzip
import json
import re
import threading
import time
from pathlib import Path

from .. import net
from ..layer import cache_dir, write_atomic

API = "https://api.adsb.lol/v2/type/"
SNAPSHOT_TTL = 540            # layers run every 600 s; both reuse one fetch
BACKOFF_429 = 1800            # a rate-limit / refusal answer silences us for 30 min
ERROR_HOLD = 300              # after any other failure, no new request for 5 min
MAX_POS_AGE = 60              # s since the last position report

AIRLINER = """A19N A20N A21N A318 A319 A320 A321 A306 A30B A310 A332 A333 A338 A339 A342 A343 A345 A346
A359 A35K A388 BCS1 BCS3 B712 B721 B722 B732 B733 B734 B735 B736 B737 B738 B739 B37M B38M B39M B3XM
B742 B744 B748 B74S B752 B753 B762 B763 B764 B772 B773 B77L B77W B778 B779 B788 B789 B78X MD11 MD81
MD82 MD83 MD87 MD88 MD90 DC10 DC93 E170 E75L E75S E190 E195 E290 E295 E135 E145 E45X CRJ1 CRJ2 CRJ7
CRJ9 CRJX AT43 AT45 AT46 AT72 AT73 AT75 AT76 DH8A DH8B DH8C DH8D SU95 C919 AJ27 F70 F100 B461 B462
B463 RJ70 RJ85 RJ1H SF34 SB20 JS41 D328 J328 IL96 IL76 IL62 T204 A124 A225 A400 AN26 AN24 YK42 SW4
B190 DHC6 C208 L410""".split()
# business jets flown by the fractional / charter operators in the airline list (NetJets, Flexjet)
BIZJET = """C68A C700 C750 C680 C56X C560 C25A C25B C25C C510 C525 E55P E545 E550 E50P E35L CL30 CL35
CL60 GLEX GL5T GL6T GL7T GL8T FA7X FA8X FA6X F900 F2TH FA50 G280 GLF4 GLF5 GLF6 G150 GALX LJ35 LJ45
LJ60 LJ75 PC12 PC24 BE40 H25B HDJT""".split()

# ICAO airline designator (3 letters) + flight number: "UAL1591", "BAW17R", "RYR6EX".
# Excludes registrations used as callsigns (N123AB, GABCD, C-FXYZ) = private flights.
AIRLINE_CALLSIGN = re.compile(r"^[A-Z]{3}[0-9][0-9A-Z]{0,4}$")

REGIONS = [("NorthAmerica", "North America"), ("SouthAmerica", "South America"), ("Europe", "Europe"),
           ("Africa", "Africa"), ("Asia", "Asia"), ("Australia", "Australia & Oceania")]

# Operators with their own set in the by-airline layer: ICAO designator -> name. The list is data, not code:
# airlines.json is built by tools/build_airlines.py from one adsb.lol snapshot (the busiest operators by airborne
# flights) with names from the OpenFlights airline table (ODbL 1.0, see NOTICE.md). Rebuild it to refresh.
def _load_airlines():
    with open(Path(__file__).with_name("airlines.json"), encoding="utf-8") as fh:
        return dict(json.load(fh)["airlines"])


AIRLINES = _load_airlines()

_lock = threading.Lock()
_snap = {}
_blocked_until = 0.0
_last_error = (0.0, "")


def _num(v):
    return v if isinstance(v, (int, float)) else None


def _rows(ac):
    """Airborne aircraft with an airline callsign -> compact rows
    [callsign, lat, lon, altitude ft, track deg, ground speed kt, type]."""
    out, seen = [], set()
    for a in ac:
        cs = (a.get("flight") or "").strip()
        lat, lon = _num(a.get("lat")), _num(a.get("lon"))
        alt = a.get("alt_baro")
        if lat is None or lon is None or alt == "ground" or not AIRLINE_CALLSIGN.match(cs):
            continue
        if (_num(a.get("seen_pos")) or 0) > MAX_POS_AGE or a.get("hex") in seen:
            continue
        gs = _num(a.get("gs"))
        if gs is not None and gs < 50:                  # taxiing / parked with a stale airborne flag
            continue
        seen.add(a.get("hex"))
        alt = _num(alt) if _num(alt) is not None else _num(a.get("alt_geom"))
        trk = _num(a.get("track"))
        if trk is None:
            trk = _num(a.get("true_heading"))
        out.append([cs, round(lat, 3), round(lon, 3), None if alt is None else int(alt),
                    None if trk is None else int(round(trk)) % 360, None if gs is None else int(gs), a.get("t")])
    return out


def _fetch():
    global _blocked_until, _last_error
    if time.time() < _blocked_until:
        raise RuntimeError(f"adsb.lol refused us; waiting until {time.strftime('%H:%M:%SZ', time.gmtime(_blocked_until))}")
    if time.time() - _last_error[0] < ERROR_HOLD:          # the other flight layer just saw this fail
        raise RuntimeError(_last_error[1])
    try:
        body = net.get(API + ",".join(AIRLINER + BIZJET), timeout=120, headers={"Accept-Encoding": "gzip"})
    except Exception as ex:
        if "HTTP 429" in str(ex) or "HTTP 403" in str(ex):
            _blocked_until = time.time() + BACKOFF_429
        _last_error = (time.time(), f"{type(ex).__name__}: {ex}")
        raise
    if body[:2] == b"\x1f\x8b":
        body = gzip.decompress(body)
    d = json.loads(body)
    ac = d.get("ac") or []
    del body
    t = (d.get("now") or time.time() * 1000) / 1000
    return {"t": t, "fetched": time.time(), "received": len(ac), "rows": _rows(ac)}


def snapshot():
    """The current shared snapshot, fetching at most once per SNAPSHOT_TTL."""
    global _snap
    with _lock:
        if _snap and time.time() - _snap["fetched"] < SNAPSHOT_TTL:
            return _snap
        path = cache_dir("flights") / "snapshot.json"
        if not _snap and path.exists():
            try:
                disk = json.loads(path.read_text())
                if time.time() - disk["fetched"] < SNAPSHOT_TTL:
                    _snap = disk
                    return _snap
            except (OSError, ValueError, KeyError):
                pass
        _snap = _fetch()
        write_atomic(path, json.dumps(_snap, separators=(",", ":")))
        return _snap


def region(lat, lon):
    """One region per position (flights over the oceans go to the nearest side)."""
    lon = (lon + 180.0) % 360.0 - 180.0
    west = -30.0 if lat >= 0 else -15.0                 # Atlantic split: Americas | Europe/Africa
    if lon >= 170 and 50 <= lat < 62:                   # Aleutians
        return "NorthAmerica"
    if lon < west:
        if lat < 0 and lon < -115:                      # South Pacific islands
            return "Australia"
        if lat < 0 or (lat < 12.5 and lon >= -92 and not (lon < -77.2 and lat > 7.0)):
            return "SouthAmerica"
        return "NorthAmerica"
    if lon >= 100 and (lat < -11 or (lon >= 141 and lat < 0) or (lon >= 135 and lat < 24)):
        return "Australia"
    if lat < -11:
        return "Africa" if lon < 80 else "Australia"
    # Europe / Africa across the Mediterranean, Europe / Asia along Turkey, the Caucasus and the Urals
    if lon < 34:
        med = 35.95 if lon < -2 else 37.5 if lon < 12 else 34.0
        if lat >= med:
            return "Europe"
    elif lat >= 47 and lon < 60 or lat >= 41 and lon < 50 or lat >= 37 and lon < 45:
        return "Europe"
    if lat >= 27.5:
        africa = lon < 34.0
    elif lat >= 12.6:
        africa = lon < 34.0 + (27.5 - lat) * 0.63     # the Red Sea centre line
    else:
        africa = lon < 60
    return "Africa" if africa else "Asia"
