"""Storm tracking: active tropical cyclones plus the WPC North America surface
analysis (fronts, highs and lows).

Tropical cyclones:
- Atlantic, East and Central Pacific from NHC: CurrentStorms.json for the
  current position, and per storm the 5-day forecast GIS zip (forecast points,
  track line, cone) and the best-track GIS zip (past track).
- West Pacific, North Indian and Southern Hemisphere from JTWC: the RSS feed
  lists the storms under warning; each storm's JMV 3.0 file (.tcw) has the
  forecast positions and the past track, and its KMZ the 34-kt danger swath.
Intensities are 1-minute winds in knots, shown in mph and coloured on the
Saffir-Simpson scale for every basin.

Surface analysis: the WPC coded surface bulletin (ASUS02 KWBC, every 3 h).
Each source keeps its last good result if a later fetch fails.
"""
import hashlib
import io
import json
import re
import time
import zipfile
from datetime import datetime, timezone
from xml.etree import ElementTree

from .. import net
from ..layer import Layer, Unchanged, Update
from . import _hazards_fronts as fronts
from ._hazards_gis import find, read_zip

NHC = "https://www.nhc.noaa.gov/CurrentStorms.json"
JTWC_RSS = "https://www.metoc.navy.mil/jtwc/rss/jtwc.rss"
JTWC_PRODUCTS = "https://www.metoc.navy.mil/jtwc/products/"
CODSUS = "https://tgftp.nws.noaa.gov/data/raw/as/asus02.kwbc.cod.sus.txt"
KEEP_LAST_GOOD = 12 * 3600
KT_MPH = 1.15078

CATS = {  # code -> (legend, colour)
    "L": ("Low / post-tropical", "#a8a8a8"),
    "D": ("Tropical depression", "#5ebaff"),
    "S": ("Tropical storm", "#00e8e0"),
    "1": ("Cat 1 (74-95 mph)", "#ffffcc"),
    "2": ("Cat 2 (96-110 mph)", "#ffe775"),
    "3": ("Cat 3 (111-129 mph)", "#ffc140"),
    "4": ("Cat 4 (130-156 mph)", "#ff8f20"),
    "5": ("Cat 5 (157+ mph)", "#ff6060"),
}
NOT_TROPICAL = {"LO", "RL", "PT", "PTC", "PC", "EX", "DB", "WV"}
KIND_WORDS = {"L": "Low", "D": "Tropical Depression", "S": "Tropical Storm"}
CLASS_WORDS = {"PTC": "Potential Tropical Cyclone", "PC": "Post-Tropical Cyclone", "RL": "Remnants of",
               "STD": "Subtropical Depression", "STS": "Subtropical Storm"}


def category(kt, kind=""):
    if kind in NOT_TROPICAL or kt is None:
        return "L"
    for limit, c in ((34, "D"), (64, "S"), (83, "1"), (96, "2"), (113, "3"), (137, "4")):
        if kt < limit:
            return c
    return "5"


def _title(c, name, basin, cls=""):
    if cls in CLASS_WORDS:
        return f"{CLASS_WORDS[cls]} {name}"
    if c in KIND_WORDS:
        return f"{KIND_WORDS[c]} {name}"
    word = "Typhoon" if basin == "wp" else "Cyclone" if basin in ("io", "sh") else "Hurricane"
    return f"{word} {name} (Cat {c})"


def _fetch_v(state, url, timeout=60):
    """Body of `url` via a conditional GET; the last body is kept in state."""
    cache = state.setdefault("http", {})
    state.setdefault("used", set()).add(url)
    ent = cache.setdefault(url, {"validators": {}, "body": None})
    if ent["body"] is None:
        ent["validators"].clear()
    try:
        ent["body"] = net.get(url, timeout=timeout, validators=ent["validators"])
        return ent["body"], True
    except net.NotModified:
        return ent["body"], False


# ---- NHC --------------------------------------------------------------------
def _nhc(state):
    body, _ = _fetch_v(state, NHC)
    storms = json.loads(body).get("activeStorms") or []
    out = []
    for s in storms:
        kt = float(s.get("intensity") or 0)
        c = category(kt, s.get("classification", ""))
        name = s.get("name", "?")
        basin = s.get("id", "")[:2]
        issued = datetime.strptime(s["lastUpdate"][:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
        storm = {"id": s["id"], "name": name, "cat": c, "kt": kt, "lat": s["latitudeNumeric"],
                 "lon": s["longitudeNumeric"], "t": issued.timestamp(), "basin": basin,
                 "hpa": float(s.get("pressure") or 0) or None,
                 "move": (s.get("movementDir"), s.get("movementSpeed")), "past": [], "fcst": [],
                 "track": None, "cone": None, "src": "NHC", "cls": s.get("classification", "")}
        fz = (s.get("forecastTrack") or s.get("trackCone") or {}).get("zipFile")
        if fz:
            try:
                layers = read_zip(_fetch_v(state, fz)[0])
                for a, parts in find(layers, "_pts"):
                    if parts and (a.get("TAU") or 0) > 0:
                        low = re.search(r"post|remnant|low|extratrop|dissipat", a.get("TCDVLP") or "", re.I)
                        storm["fcst"].append({"lon": float(parts[0][0][0]), "lat": float(parts[0][0][1]),
                                              "cat": category(a.get("MAXWIND"), "PT" if low else ""),
                                              "tau": a.get("TAU")})
                lin = find(layers, "_lin")
                if lin and lin[0][1]:
                    storm["track"] = lin[0][1][0].round(3).tolist()
                pgn = find(layers, "_pgn")
                if pgn and pgn[0][1]:
                    storm["cone"] = max(pgn[0][1], key=len).round(3).tolist()
            except Exception as ex:          # the storm itself still shows
                storm["warn"] = f"forecast GIS: {ex}"
        bz = (s.get("bestTrackGIS") or {}).get("zipFile")
        if bz:
            try:
                pts = find(read_zip(_fetch_v(state, bz)[0]), "_pts")
                for a, parts in sorted(pts, key=lambda r: r[0].get("DTG") or 0):
                    if parts:
                        storm["past"].append({"lon": float(parts[0][0][0]), "lat": float(parts[0][0][1]),
                                              "cat": category(a.get("INTENSITY"), a.get("STORMTYPE", ""))})
            except Exception as ex:
                storm["warn"] = f"best track GIS: {ex}"
        out.append(storm)
    return out


# ---- JTWC -------------------------------------------------------------------
def _latlon(la, lo):
    lat = int(la[:-1]) / 10 * (-1 if la[-1] == "S" else 1)
    lon = int(lo[:-1]) / 10 * (-1 if lo[-1] == "W" else 1)
    return lat, (lon + 180) % 360 - 180


class NotAWarning(Exception):
    """A JTWC product that is real but is not a numbered warning (so there is nothing to draw)."""


HEAD_RE = re.compile(r"^(\d{10}) (\d{2}[A-Z]) (\S+)")
PRODUCT_RE = re.compile(r"^(WARNING|ALERT)\s+AT[A-Z]{2}\s")


def parse_tcw(text):
    lines = text.splitlines()
    # The product type is its own line ("ALERT      ATCF MIL 95W ..." or "WARNING    ATCG MIL 28W ..."),
    # not a phrase somewhere in the text: a real warning can quote "TROPICAL CYCLONE FORMATION ALERT"
    # in a remark and must still parse.
    kind = next((m.group(1) for m in (PRODUCT_RE.match(ln) for ln in lines[:4]) if m), None)
    if kind == "ALERT":
        # an invest JTWC thinks may become a cyclone: a circulation position and a past track, no
        # numbered warning, no T000 forecast lines. Not a cyclone yet, so it is not drawn as one.
        m = re.search(r"CENTER IS LOCATED\s+NEAR (\d+\.\d[NS]) (\d+\.\d[EW])", " ".join(text.split()))
        raise NotAWarning("formation alert" + (f" near {m.group(1)} {m.group(2)}" if m else "")
                          + ", not yet a warned cyclone (not drawn)")
    head = next((HEAD_RE.match(ln.strip()) for ln in lines[:8] if HEAD_RE.match(ln.strip())), None)
    if head is None:
        raise ValueError(f"no warning header line (DTG, storm id, name) in the first 8 lines: {(lines[2:3] or [''])[0][:60]!r}")
    dtg, sid, name = head.groups()
    storm = {"id": sid, "name": name.title(), "fcst": [], "past": [],
             "t": datetime.strptime(dtg, "%Y%m%d%H").replace(tzinfo=timezone.utc).timestamp()}
    for ln in lines:
        m = re.match(r"^T(\d{3}) (\d{3,4}[NS]) (\d{4,5}[EW]) (\d{3})", ln)
        if m:
            lat, lon = _latlon(m.group(2), m.group(3))
            kt = int(m.group(4))
            if m.group(1) == "000":
                storm.update(lat=lat, lon=lon, kt=kt)
            else:
                storm["fcst"].append({"lat": lat, "lon": lon, "cat": category(kt), "tau": int(m.group(1))})
        m = re.match(r"^\d{10} (\d{3,4}[NS])(\d{4,5}[EW]) +(\d+)", ln)
        if m:
            lat, lon = _latlon(m.group(1), m.group(2))
            storm["past"].append({"lat": lat, "lon": lon, "cat": category(int(m.group(3)))})
    if "lat" not in storm:
        raise ValueError(f"{sid}: no T000 line")
    m = re.search(r"MINIMUM CENTRAL PRESSURE AT \d+Z IS (\d+) MB", text)
    storm["hpa"] = float(m.group(1)) if m else None
    m = re.search(r"MOVEMENT PAST SIX HOURS - (\d+) DEGREES AT (\d+) KTS", text)
    storm["move"] = (int(m.group(1)), round(int(m.group(2)) * KT_MPH)) if m else (None, None)
    return storm


def _danger_swath(kmz):
    z = zipfile.ZipFile(io.BytesIO(kmz))
    kml = next(n for n in z.namelist() if n.endswith(".kml"))
    root = ElementTree.fromstring(z.read(kml))
    ns = root.tag.split("}")[0] + "}" if root.tag.startswith("{") else ""
    for pm in root.iter(ns + "Placemark"):
        nm = pm.find(ns + "name")
        if nm is not None and "danger swath" in (nm.text or "").lower():
            ring = pm.find(f".//{ns}outerBoundaryIs//{ns}coordinates")
            if ring is not None:
                pts = [[round(float(c.split(",")[0]), 3), round(float(c.split(",")[1]), 3)]
                       for c in ring.text.split() if "," in c]
                return pts or None
    return None


def _jtwc(state):
    rss, _ = _fetch_v(state, JTWC_RSS)
    ids = sorted(set(re.findall(r"products/([a-z]{2}\d{4})\.tcw", rss.decode("utf-8", "replace"))))
    out = []
    for pid in ids:
        basin = pid[:2]
        if basin in ("ep", "cp", "al"):          # NHC is the authority there
            continue
        try:
            st = parse_tcw(_fetch_v(state, JTWC_PRODUCTS + pid + ".tcw")[0].decode("latin-1"))
        except NotAWarning as ex:
            out.append({"id": pid, "skipped": str(ex)})
            continue
        except Exception as ex:
            out.append({"id": pid, "error": f"{type(ex).__name__}: {ex}"})
            continue
        st.update(pid=pid, basin=basin, cat=category(st["kt"]), src="JTWC", cls="",
                  track=[[st["lon"], st["lat"]]] + [[f["lon"], f["lat"]] for f in st["fcst"]], cone=None)
        try:
            st["cone"] = _danger_swath(_fetch_v(state, JTWC_PRODUCTS + pid + ".kmz", timeout=120)[0])
        except Exception as ex:
            st["warn"] = f"danger swath: {ex}"
        out.append(st)
    return out


# ---- drawing ----------------------------------------------------------------
def _tc_assets(storms):
    shapes, pts, rows = [], [], []
    for s in storms:
        if s.get("cone"):
            shapes.append({"type": "poly", "coords": s["cone"], "fill": "#ffffff2e", "stroke": "#ffffffb0",
                           "width": 1})
    for s in storms:
        past = [[p["lon"], p["lat"]] for p in s["past"]]
        if past and (past[-1][0], past[-1][1]) != (s["lon"], s["lat"]):
            past.append([s["lon"], s["lat"]])
        if len(past) >= 2:
            shapes.append({"type": "line", "coords": past, "stroke": "#e8e8e8", "width": 1.5, "alpha": 0.8})
        track = s.get("track") or []
        if len(track) >= 2:
            shapes.append({"type": "line", "coords": track, "stroke": "#ffffff", "width": 1.5, "dash": [5, 4]})
        for p in s["past"]:
            pts.append({"lat": p["lat"], "lon": p["lon"], "r": 3, "color": CATS[p["cat"]][1], "alpha": 0.75,
                        "stroke": "#000000", "group": "tc-past"})
        for p in s["fcst"]:
            pts.append({"lat": p["lat"], "lon": p["lon"], "r": 5.5, "color": CATS[p["cat"]][1],
                        "stroke": "#000000", "group": "tc-forecast"})
    for s in storms:
        mph = round(s["kt"] * KT_MPH / 5) * 5
        pts.append({"lat": s["lat"], "lon": s["lon"], "r": 14, "color": CATS[s["cat"]][1], "stroke": "#000000",
                    "label": s["cat"], "text": f"{s['name']} {mph:.0f} mph", "t": s["t"], "group": "tc"})
        sub = [f"{mph:.0f} mph"]
        if s.get("hpa"):
            sub.append(f"{s['hpa'] * 0.02953:.2f} inHg")
        d, v = s["move"]
        if d is not None and v:
            sub.append(f"moving {_compass(d)} {v} mph")
        sub.append(s["src"])
        rows.append({"value": s["cat"], "title": _title(s["cat"], s["name"], s["basin"], s["cls"]),
                     "subtitle": " · ".join(sub), "kt": s["kt"]})
    rows.sort(key=lambda r: -r.pop("kt"))
    return shapes, pts, rows


def _compass(deg):
    return ["N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE", "S", "SSW", "SW", "WSW", "W", "WNW", "NW", "NNW"][
        int((deg % 360) / 22.5 + 0.5) % 16]


def _surface(state):
    body, _ = _fetch_v(state, CODSUS)
    valid, frs, centers = fronts.parse(body.decode("latin-1"))
    shapes = []
    for kind, coords in sorted(frs, key=lambda f: f[0] != "TROF"):   # troughs underneath
        shapes += fronts.front_shapes(kind, coords)
    return {"t": valid.timestamp(), "shapes": shapes, "points": fronts.center_points(centers),
            "n": (len(frs), len(centers))}


def _source(state, name, fn):
    """Run one source; on failure fall back to its last good result (if recent)."""
    try:
        res = fn(state)
        state.setdefault("good", {})[name] = (time.time(), res)
        return res, None
    except Exception as ex:
        t, res = state.get("good", {}).get(name, (0, None))
        if res is not None and time.time() - t < KEEP_LAST_GOOD:
            return res, f"{name}: {type(ex).__name__}: {ex} (showing last good)"
        return None, f"{name}: {type(ex).__name__}: {ex}"


def storms(state):
    state["used"] = set()
    nhc, e1 = _source(state, "NHC", _nhc)
    jtwc, e2 = _source(state, "JTWC", _jtwc)
    sfc, e3 = _source(state, "WPC", _surface)
    for url in list(state.get("http", {})):             # forget files of storms that are gone
        if url not in state["used"]:
            del state["http"][url]
    errors = [e for e in (e1, e2, e3) if e]
    if nhc is None and jtwc is None and sfc is None:
        raise RuntimeError("; ".join(errors))
    tcs = [s for s in (nhc or []) + (jtwc or []) if "lat" in s]
    # per-system failures go to status.problems (not the note) so the status page can flag the layer
    errors += [f"{s['id']}: {s['error']}" for s in (jtwc or []) if "error" in s]
    errors += [f"{s.get('pid') or s['id']}: {s['warn']}" for s in tcs if "warn" in s]
    skipped = [f"{s['id']} {s['skipped']}" for s in (jtwc or []) if "skipped" in s]
    key = hashlib.sha256(repr((tcs, sfc and sfc["t"], sfc and sfc["shapes"], errors, skipped)).encode()).hexdigest()
    if state.get("key") == key:
        raise Unchanged(key)
    tc_shapes, tc_pts, rows = _tc_assets(tcs)
    shapes = (sfc["shapes"] if sfc else []) + tc_shapes
    points = (sfc["points"] if sfc else []) + tc_pts
    times = [s["t"] for s in tcs]
    lg = {"kind": "swatches", "title": "Tropical cyclones", "position": "left",
          "items": [list(v) for v in CATS.values()]}
    panel = {"kind": "list", "title": "Active tropical cyclones", "position": "right",
             "rows": rows or [{"value": "-", "title": "None active"}]}
    note = (f"{len(tcs)} tropical cyclones" if tcs else "No active tropical cyclones")
    if sfc:
        note += (f"; surface analysis valid {datetime.fromtimestamp(sfc['t'], timezone.utc):%Y-%m-%d %HZ}"
                 f" ({sfc['n'][0]} fronts/troughs, {sfc['n'][1]} H/L)")
    if skipped:
        note += "; " + "; ".join(skipped)
    state["key"] = key
    data_time = sfc["t"] if sfc else max(times, default=time.time())
    return Update(data_time, shapes=shapes, points=points, legend=lg, panel=panel, note=note, problems=errors)


LAYERS = [
    Layer("cyclones-fronts", "Tropical cyclones and fronts", "Hazards", 3 * 3600,
          "NOAA NHC & WPC; JTWC (U.S. Navy)", order=62, opacity=1.0, run=storms, check=900, latency=7200),
]
