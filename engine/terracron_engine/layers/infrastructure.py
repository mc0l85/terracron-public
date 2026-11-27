"""Infrastructure: world power plants and live commercial flights.

Power plants (power-plants): WRI Global Power Plant Database v1.3.0 (CC BY 4.0), ~35,000
plants; one set per fuel, circle area proportional to capacity. The zip is
downloaded once into the cache and re-validated weekly with a conditional GET.

Flights (aircraft-adsb by region, flights-by-airline by airline): one shared global adsb.lol snapshot
every 10 min (see _infra_flights), drawn as plane icons turned to the true
track and coloured by altitude.
"""
import csv
import io
import json
import math
import os
import time
import zipfile

import numpy as np

from .. import colormap, net
from ..layer import Layer, Unchanged, Update, attempted_recently, cache_dir, load_cached, note_failed_attempt, refresh_failed, write_atomic
from . import _infra_flights as fl

# ---- Power plants -------------------------------------------------------------
GPPD_URL = "https://wri-dataportal-prod.s3.amazonaws.com/manual/global_power_plant_database_v_1_3.zip"
GPPD_CSV = "global_power_plant_database.csv"
GPPD_CHECK = 7 * 86400
FUELS = [  # set, GPPD primary_fuel, label, colour
    ("coal", "Coal", "Coal", "#c08457"),
    ("gas", "Gas", "Natural gas", "#3fa9f5"),
    ("nuclear", "Nuclear", "Nuclear", "#c6ff3d"),
    ("oil", "Oil", "Oil", "#ff5c8a"),
    ("solar", "Solar", "Solar", "#ffd23f"),
    ("wind", "Wind", "Wind", "#7fe3e0"),
]
SIZE_SAMPLES = [10, 100, 1000, 5000]           # MW shown in the legend


def plant_radius(mw):
    """Map-grid px; area grows with capacity (1 MW 2.3, 1 GW 10.9, capped at 24)."""
    return round(min(24.0, 2.0 + 0.28 * math.sqrt(max(mw, 0.0))), 1)


def _gppd_csv():
    """Path of the cached CSV; its mtime is when upstream last confirmed it."""
    d = cache_dir("gppd")
    path = d / GPPD_CSV
    vfile = d / "validators.json"
    load_cached(path, lambda p: None, vfile)        # a zero-length copy is dropped (with its validators); its
                                                    # content is not parsed here: energy() reads it row by row
    if path.exists() and (time.time() - path.stat().st_mtime < GPPD_CHECK or attempted_recently(path)):
        return path
    validators = {}
    if path.exists():
        validators = load_cached(vfile, lambda p: json.loads(p.read_text())) or {}
    try:
        data = net.get(GPPD_URL, timeout=300, validators=validators)
    except net.NotModified:
        os.utime(path)
        return path
    except Exception:
        if path.exists():            # keep serving the copy we have; it keeps its true age
            note_failed_attempt(path)
            return path
        raise
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        write_atomic(path, z.read(next(n for n in z.namelist() if n.endswith(GPPD_CSV))))
    write_atomic(vfile, json.dumps(validators))
    return path


def energy(state):
    path = _gppd_csv()
    stamp = path.stat().st_mtime
    # a refresh that failed leaves the old copy on show: say so (the copy keeps its true age)
    problems = ([f"WRI GPPD: the last refresh failed; showing the copy last confirmed {time.strftime('%Y-%m-%d', time.gmtime(stamp))}"]
                if refresh_failed(path) else [])
    if state.get("stamp") == (stamp, tuple(problems)):
        raise Unchanged(stamp)
    want = {fuel: (name, label, color) for name, fuel, label, color in FUELS}
    pts = {name: [] for name, *_ in FUELS}
    with path.open(newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            spec = want.get(row["primary_fuel"])
            if not spec:
                continue
            try:
                mw, lat, lon = float(row["capacity_mw"]), float(row["latitude"]), float(row["longitude"])
            except ValueError:
                continue
            pts[spec[0]].append({"lat": round(lat, 3), "lon": round(lon, 3), "r": plant_radius(mw),
                                 "color": spec[2], "stroke": "#1a1a1a", "mw": round(mw, 1)})
    sets = {}
    for name, fuel, label, color in FUELS:
        p = sorted(pts[name], key=lambda q: -q["mw"])      # big circles first, small ones stay visible on top
        gw = sum(q["mw"] for q in p) / 1000
        items = [[f"{mw:,} MW", color, plant_radius(mw)] for mw in SIZE_SAMPLES]
        sets[name] = {"label": label, "points": p,
                      "legend": {"kind": "swatches", "position": "left",
                                 "title": f"{label} power plants: {len(p):,} ({gw:,.0f} GW)", "items": items}}
    state["stamp"] = (stamp, tuple(problems))
    n = sum(len(s["points"]) for s in sets.values())
    return Update(stamp, sets=sets, note=f"WRI GPPD v1.3.0 (2021): {n:,} plants in 6 fuel sets", problems=problems)


# ---- Live flights ------------------------------------------------------------
ALT_STOPS = [(0, "#ff4d4d"), (5000, "#ff9f1c"), (10000, "#ffd23f"), (20000, "#7bd389"),
             (30000, "#3fb7ff"), (40000, "#c77dff")]
ALT_TICKS = [0, 10000, 20000, 30000, 40000]
PLANE_R = 7


def _plane_points(rows):
    rgba = colormap.apply(np.array([r[3] if r[3] is not None else np.nan for r in rows], dtype=np.float32),
                          ALT_STOPS) if rows else []
    pts = []
    for (cs, lat, lon, alt, trk, gs, typ), c in zip(rows, rgba):
        p = {"lat": lat, "lon": lon, "r": PLANE_R, "icon": "plane", "stroke": "#0b1320", "cs": cs,
             "color": "#%02x%02x%02x" % tuple(int(v) for v in c[:3]) if alt is not None else "#bbbbbb"}
        if trk is not None:
            p["rot"] = trk
        if alt is not None:
            p["alt"] = alt
        pts.append(p)
    return pts


def _alt_legend(title):
    lg = colormap.legend(title, "altitude, ft", ALT_STOPS, ticks=ALT_TICKS, position="right")
    lg["labels"] = {str(v): (f"{v // 1000}k" if v else "0") for v in ALT_TICKS}
    return lg


def _snapshot(state):
    snap = fl.snapshot()
    if state.get("t") == snap["t"]:
        raise Unchanged(snap["t"])
    state["t"] = snap["t"]
    return snap


def flights_by_region(state):
    snap = _snapshot(state)
    rows, total = snap["rows"], len(snap["rows"])
    by = {k: [] for k, _ in fl.REGIONS}
    for r in rows:
        by[fl.region(r[1], r[2])].append(r)
    sets = {k: {"label": label, "points": _plane_points(by[k]),
                "legend": _alt_legend(f"{label}: {len(by[k]):,} of {total:,} flights")}
            for k, label in fl.REGIONS}
    return Update(snap["t"], sets=sets,
                  note=f"{total:,} airborne airline flights of {snap['received']:,} aircraft received")


def flights_by_airline(state):
    snap = _snapshot(state)
    rows, total = snap["rows"], len(snap["rows"])
    by = {k: [] for k in fl.AIRLINES}
    for r in rows:
        if r[0][:3] in by:
            by[r[0][:3]].append(r)
    sets = {k: {"label": f"{name} ({k})", "points": _plane_points(by[k]),
                "legend": _alt_legend(f"{name}: {len(by[k]):,} of {total:,} flights")}
            for k, name in fl.AIRLINES.items()}
    shown = sum(len(v) for v in by.values())
    return Update(snap["t"], sets=sets, note=f"{shown:,} of {total:,} flights belong to the {len(by)} airlines")


LAYERS = [
    Layer("power-plants", "Power plants", "Infrastructure", GPPD_CHECK, "WRI Global Power Plant Database v1.3.0 (CC BY 4.0)",
          order=62, opacity=1.0, run=energy, check=86400, retry=3600, set_mode="one"),
    Layer("aircraft-adsb", "Aircraft in flight (ADS-B)", "Infrastructure", 600, "adsb.lol (ODbL)",
          order=66, opacity=1.0, run=flights_by_region, check=600, retry=600, set_mode="one"),
    Layer("flights-by-airline", "Flights by airline", "Infrastructure", 600, "adsb.lol (ODbL)",
          order=67, opacity=1.0, run=flights_by_airline, check=600, retry=600, set_mode="one"),
]
