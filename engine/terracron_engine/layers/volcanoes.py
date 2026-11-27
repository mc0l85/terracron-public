"""Holocene volcanoes coloured by the year of their last eruption, from the
Smithsonian Global Volcanism Program's Volcanoes of the World database (GVP
GeoServer WFS; the list changes a few times a year, so it is cached on disk
and refreshed weekly), plus the volcanoes erupting now: those reported with
new or continuing eruptive activity in the Smithsonian / USGS Weekly Volcanic
Activity Report (RSS, Thursdays by 2300 UTC).

volcano.si.edu sits behind a Cloudflare bot challenge that, from 2026-10-02, refuses nearly every
request whatever its headers (net.get names it in the error). The engine cannot fix that, so a refused
weekly fetch is a problem on the status page (PARTIAL): the dots from the cached list are still published
with the last weekly report this process got (or none). Only with neither does the layer fail, and then
it is retried every 30 minutes, not every 5.

Each age class is its own set so they can be toggled; the erupting-now set
is labelled on the map. White = most recent, fading to dim brown.
"""
import json
import re
import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from xml.etree import ElementTree

from .. import net
from ..layer import Layer, Unchanged, Update, cache_dir, load_cached, write_atomic

WFS = "https://webservices.volcano.si.edu/geoserver/GVP-VOTW/ows"
HOLOCENE = (WFS + "?service=WFS&version=2.0.0&request=GetFeature"
            "&typeName=GVP-VOTW:Smithsonian_VOTW_Holocene_Volcanoes&outputFormat=application%2Fjson")
CAPABILITIES = WFS + "?service=WFS&version=2.0.0&request=GetCapabilities"
WEEKLY = "https://volcano.si.edu/news/WeeklyVolcanoRSS.xml"
LIST_MAX_AGE = 7 * 86400
CREDIT = "Smithsonian GVP (Volcanoes of the World)"

# set name -> (label, first year, colour, radius, alpha); the list is checked in order
AGES = [
    ("current", "Erupting now", None, "#ffffff", 8.0, 1.0),
    ("since-2020", "Last eruption 2020 or later", 2020, "#fff1c8", 6.0, 0.95),
    ("2000-2019", "2000 - 2019", 2000, "#ffd27a", 5.0, 0.9),
    ("1900-1999", "1900 - 1999", 1900, "#f0a040", 4.5, 0.85),
    ("1000-1899", "1000 - 1899", 1000, "#c0702c", 4.0, 0.8),
    ("before-1000", "Before 1000 CE or undated", None, "#7a4a28", 3.5, 0.75),
]


def _field(props, *names):
    low = {k.lower(): v for k, v in props.items()}
    for n in names:
        v = low.get(n.lower())
        if v not in (None, ""):
            return v
    return None


def _year(v):
    """GVP last-eruption year (number, or text like '1500 BCE' / 'Unknown') -> int or None."""
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return int(v)
    m = re.search(r"(\d+)\s*(BCE|BC|CE|AD)?", str(v), re.I)
    if not m:
        return None
    y = int(m.group(1))
    return -y if (m.group(2) or "").upper() in ("BCE", "BC") else y


def _holocene_from_wfs():
    feats = json.loads(net.get(HOLOCENE, timeout=180, max_bytes=net.MEDIUM))["features"]
    out = []
    for f in feats:
        p = f.get("properties") or {}
        g = f.get("geometry") or {}
        lon, lat = (g.get("coordinates") or [None, None])[:2]
        lat = _field(p, "Latitude") if lat is None else lat
        lon = _field(p, "Longitude") if lon is None else lon
        if lat is None or lon is None:
            continue
        out.append({"vn": _field(p, "Volcano_Number", "VolcanoNumber", "VNum"),
                    "name": _field(p, "Volcano_Name", "VolcanoName", "Name") or "?",
                    "country": _field(p, "Country") or "",
                    "lat": round(float(lat), 4), "lon": round(float(lon), 4),
                    "year": _year(_field(p, "Last_Eruption_Year", "LastEruptionYear", "Last_Known_Eruption",
                                         "LastKnownEruption"))})
    if len(out) < 500:
        raise RuntimeError(f"GVP WFS returned only {len(out)} volcanoes")
    if sum(v["year"] is not None for v in out) < len(out) // 4:      # field renamed upstream: don't cache it
        raise RuntimeError(f"GVP WFS: no last-eruption years; fields are {sorted(feats[0].get('properties') or {})}")
    version = None
    try:
        caps = net.get(CAPABILITIES, timeout=60, max_bytes=net.MEDIUM).decode("utf-8", "replace")
        m = re.search(r"v(?:ersion|\.)\s*(\d+\.\d+(?:\.\d+)?)", caps, re.I)
        version = m and f"v. {m.group(1)}"
    except Exception:
        pass
    return {"fetched": time.time(), "version": version, "volcanoes": out}


def _read_list(p):
    data = json.loads(p.read_text())
    if not isinstance(data, dict) or not isinstance(data.get("fetched"), (int, float)):
        raise ValueError("no fetched stamp")  # a copy without its stamp is as unusable as an empty one
    return data


def _holocene(state):
    """The cached list, refreshed weekly; a failed refresh keeps the cached copy."""
    path = cache_dir("gvp") / "holocene.json"
    data = state.get("list")
    if data is None:                     # a zero-length / damaged copy is dropped and fetched again
        data = load_cached(path, _read_list)
    if data is None or time.time() - data["fetched"] > LIST_MAX_AGE:
        last_try = state.get("list_tried", 0)
        if data is None or time.time() - last_try > 6 * 3600:
            state["list_tried"] = time.time()
            try:
                data = _holocene_from_wfs()
                write_atomic(path, json.dumps(data))
            except Exception as ex:
                state["list_error"] = f"{type(ex).__name__}: {ex}"
                if data is None:
                    return None
            else:
                state.pop("list_error", None)
    state["list"] = data
    return data


WEEKLY_RETRY_S = 1800      # pace after a failed run, and while the weekly report is refused but the list still publishes


def _weekly(state):
    """Volcanoes with new or continuing eruptive activity this week, and the report time."""
    validators = state.setdefault("validators", {})
    if not state.get("weekly"):
        validators.clear()
    try:
        body = net.get(WEEKLY, timeout=60, max_bytes=net.SMALL, validators=validators)
    except net.NotModified:
        return state["weekly"]
    root = ElementTree.fromstring(body)
    ns = {"georss": "http://www.georss.org/georss"}
    pub = parsedate_to_datetime(root.findtext("channel/pubDate")).timestamp()
    current = []
    for it in root.iter("item"):
        title = it.findtext("title") or ""
        if "eruptive activity" not in title.lower():
            continue
        pt = (it.findtext("georss:point", namespaces=ns) or "").split()
        m = re.match(r"(.+?) \(([^)]*)\) - ", title)
        vn = re.search(r"vn_(\d+)", it.findtext("guid") or "")
        if len(pt) != 2 or not m:
            continue
        current.append({"vn": int(vn.group(1)) if vn else None, "name": m.group(1), "country": m.group(2),
                        "lat": float(pt[0]), "lon": float(pt[1]), "new": "new eruptive" in title.lower()})
    state["weekly"] = (pub, current)
    return state["weekly"]


def _pt(v, age, text=None):
    _, _, _, color, r, alpha = age
    p = {"lat": v["lat"], "lon": v["lon"], "r": r, "color": color, "alpha": alpha, "icon": "triangle",
         "stroke": "#ff3b1f" if age[0] == "current" else "#1a0f08"}
    if text:
        p["text"] = text
    return p


def volcanoes(state):
    try:                                     # a refused report (the bot challenge) must not hide the cached list
        pub, current = _weekly(state)
        state.pop("weekly_error", None)
    except Exception as ex:
        state["weekly_error"] = f"{type(ex).__name__}: {ex}"
        pub, current = state.get("weekly") or (None, [])
    data = _holocene(state)
    if pub is None and data is None:         # nothing at all to show: fail as before, so the layer retries
        raise RuntimeError(f"weekly report: {state['weekly_error']}; Holocene list not loaded")
    key = (pub, data and data["fetched"], state.get("list_error"), state.get("weekly_error"))
    again = WEEKLY_RETRY_S if state.get("weekly_error") else None    # a refused report is asked for again at the failure pace, not every 6 h
    if state.get("key") == key:
        raise Unchanged(key, again=again)
    sets = {name: {"label": label, "points": []} for name, label, *_ in AGES}
    cur_vn = {c["vn"] for c in current}
    for c in current:
        sets["current"]["points"].append(_pt(c, AGES[0], text=c["name"]))
    n = 0
    for v in (data or {}).get("volcanoes", []):
        y = v["year"]
        if v["vn"] in cur_vn and (y is None or y < 2020):
            y = datetime.now(timezone.utc).year              # erupting now, list not yet updated
        age = next((a for a in AGES[1:-1] if y is not None and y >= a[2]), AGES[-1])
        sets[age[0]]["points"].append(_pt(v, age))
        n += 1
    lg = {"kind": "swatches", "title": "Volcanoes: last eruption", "position": "left",
          "items": [[a[1], a[3]] for a in AGES]}
    note = (f"{len(current)} erupting (weekly report {datetime.fromtimestamp(pub, timezone.utc):%Y-%m-%d})"
            if pub is not None else "weekly report not loaded yet")
    if data:
        note += f"; {n} Holocene volcanoes, GVP list {datetime.fromtimestamp(data['fetched'], timezone.utc):%Y-%m-%d}"
    else:
        note += "; Holocene list not loaded yet"
    problems = [f"GVP WFS: {state['list_error']}"] if state.get("list_error") else []
    if state.get("weekly_error"):
        problems.append(f"weekly report: {state['weekly_error']}")
    credit = CREDIT
    if data and data.get("version"):
        credit = f"Smithsonian GVP (Volcanoes of the World, {data['version']})"
    state["key"] = key
    return Update(pub if pub is not None else data["fetched"], sets=sets, legend=lg, note=note, problems=problems, again=again,
                  extra={"credit": credit})


LAYERS = [
    Layer("volcanoes", "Volcanoes", "Hazards", 7 * 86400, CREDIT, order=61, opacity=1.0, run=volcanoes,
          check=6 * 3600, latency=86400, retry=WEEKLY_RETRY_S, set_mode="many"),
]
