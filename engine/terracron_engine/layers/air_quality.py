"""Air quality: gridded pollutant maps from NASA GMAO GEOS-CF (air-pollutants, air-quality-index) and
city readings from CAMS via Open-Meteo (city-air-quality points, worst-air-cities panel).
Fetching lives in _air_sources.py, the city list in _air_cities.py.

Everything is scored on the US EPA AQI (breakpoints of the May 2024 rule).
The EPA averages PM over 24 h and O3/CO over 8 h; the gridded maps and the
per-pollutant city values apply those breakpoints to hourly concentrations (a
NowCast-style reading), while the cities' AQI set is Open-Meteo's own US AQI,
which does the rolling averages. A combined AQI is the worst of the PM2.5,
PM10, O3, NO2, SO2 and CO sub-indices. On the maps, PM10 leaves out sea spray
(see SEA_SPRAY_RATIO) and colours fade over open ocean more than ~2° from land
(_air_sources.coast_weight). Units: µg/m³ for PM, ppb for O3/NO2/SO2/NH3, ppm for CO.
"""
import time
from datetime import timedelta

import numpy as np
from PIL import Image

from .. import colormap, proj
from ..layer import Layer, Unchanged, Update
from . import _air_sources as src

GREEN, YELLOW, ORANGE, RED, PURPLE, MAROON = "#00e400", "#ffff00", "#ff7e00", "#ff0000", "#8f3f97", "#7e0023"
CATS = [("Good", GREEN), ("Moderate", YELLOW), ("Unhealthy for sensitive groups", ORANGE),
        ("Unhealthy", RED), ("Very unhealthy", PURPLE), ("Hazardous", MAROON)]
AQI_TOPS = [50, 100, 150, 200, 300, 500]

# name: (label, short name, unit, EPA concentration at the top of each category,
#        "visible from", "clearly elevated") — the last two only shape the air-pollutants maps
POLL = {
    "pm2_5": ("Fine Particulates (PM2.5)", "PM2.5", "µg/m³", [9.0, 35.4, 55.4, 125.4, 225.4, 325.4], 6, 8),
    "pm10": ("Coarse Particulates (PM10)", "PM10", "µg/m³", [54, 154, 254, 354, 424, 604], 25, 40),
    "o3": ("Ozone (O3), ground level", "O3", "ppb", [54, 70, 85, 105, 200, 604], 40, 47),
    "no2": ("Nitrogen Dioxide (NO2)", "NO2", "ppb", [53, 100, 360, 649, 1249, 2049], 2, 8),
    "so2": ("Sulfur Dioxide (SO2)", "SO2", "ppb", [35, 75, 185, 304, 604, 1004], 1, 4),
    "co": ("Carbon Monoxide (CO)", "CO", "ppm", [4.4, 9.4, 12.4, 15.4, 30.4, 50.4], 0.15, 0.4),
}
# (O3 above 200 ppb switches to the EPA 1-hour table, which tops out at 604 ppb.)
NH3_STOPS = [(5, "#2ec4b600"), (10, "#2ec4b680"), (25, "#a8d940b3"), (50, "#ffd23fcc"),
             (100, "#ff9f1cd9"), (200, "#f94144e6"), (400, "#b5179ee6")]
AQI_HAZARD = (35, 45)            # the air-pollutants AQI set: transparent below 35, clearly visible by 45
CLEAN = "#4cc9f0"                # air-pollutants: elevated but still "Good" (EPA green would vanish into the vegetation)
# GEOS-CF PM includes sea salt: storm spray over open ocean reaches 100-300 µg/m³
# of PM10 with PM2.5 near 5 (PM10/PM2.5 of 10-35, against 1-6 for smoke, smog and
# desert dust). PM10 is counted at most this many times PM2.5, which drops the
# sea spray and keeps dust plumes.
SEA_SPRAY_RATIO = 10


def sub_index(name, conc):
    """EPA AQI sub-index of a concentration (array ok), linear inside each category."""
    tops = POLL[name][3]
    return np.interp(conc, [0.0] + list(tops), [0.0] + AQI_TOPS).astype(np.float32)


def category(aqi):
    for i, top in enumerate(AQI_TOPS):
        if aqi <= top:
            return i
    return len(CATS) - 1


def hazard_stops(tops, vis, elevated):
    """Transparent below `vis`, faint blue by `elevated`, then the EPA colours
    reached at the top of each category, growing more opaque as they go."""
    return [(vis, CLEAN + "00"), (elevated, CLEAN + "73"), (tops[0], CLEAN + "99"), (tops[1], YELLOW + "b3"),
            (tops[2], ORANGE + "cc"), (tops[3], RED + "d9"), (tops[4], PURPLE + "e6"), (tops[5], MAROON + "e6")]


def _legend(title, unit, stops, ticks):
    lg = colormap.legend(title, unit, [(v, c[:7]) for v, c in stops], ticks=ticks, position="left")
    lg["even"] = True
    return lg


def _map_image(grid, deg, stops, weight=None, calm=None):
    """Resample a global grid (row 0 = 90°S, column 0 = 180°W) onto the map and
    colour it. `weight` (uint8, map grid) fades the open ocean: by alpha, or
    with `calm` by easing values above `calm` down to it (crisp colours, no
    muddy half-transparent blends)."""
    on_map = proj.from_latlon_grid(grid, -180.0, deg, lat0=-90.0, dlat=deg)
    if weight is not None and calm is not None:
        wn = np.clip((weight.astype(np.float32) / 255 - src.OCEAN_FLOOR) / (1 - src.OCEAN_FLOOR), 0, 1)
        on_map = np.where(on_map > calm, calm + (on_map - calm) * wn, on_map)
        del wn
    rgba = colormap.apply(on_map, stops)
    del on_map
    if weight is not None and calm is None:
        rgba[..., 3] = (rgba[..., 3].astype(np.uint16) * weight // 255).astype(np.uint8)
    return Image.fromarray(rgba, "RGBA")


def pm10_without_spray(grids):
    return np.minimum(grids["pm10"], SEA_SPRAY_RATIO * grids["pm2_5"])


def combined_aqi(grids):
    aqi = None
    for name in POLL:
        s = sub_index(name, pm10_without_spray(grids) if name == "pm10" else grids[name])
        aqi = s if aqi is None else np.fmax(aqi, s)
    return aqi


def _load_grids(state):
    grids, valid, key, run = src.geoscf_grids()
    if state.get("key") == key:
        raise Unchanged(key)
    return grids, valid, key, run


# ---- air-quality-index: US EPA AQI map ---------------------------------------------------
# Near-stepped EPA categories (a 4-AQI blend at each boundary so the edges are
# not jagged); "Good" is kept see-through so the map shows under clean air.
AQI_STEP = [(0, GREEN + "47"), (48, GREEN + "47"), (52, YELLOW + "b3"), (98, YELLOW + "b3"),
            (102, ORANGE + "d1"), (148, ORANGE + "d1"), (152, RED + "d9"), (198, RED + "d9"),
            (202, PURPLE + "e0"), (298, PURPLE + "e0"), (302, MAROON + "e6"), (500, MAROON + "e6")]


def aqi_map(state):
    grids, valid, key, run = _load_grids(state)
    aqi = combined_aqi(grids)
    del grids
    img = _map_image(aqi, 0.25, AQI_STEP, src.coast_weight(), calm=47)     # open ocean eases to "Good"
    state["key"] = key
    lg = {**_swatches("aqi"), "title": "US EPA Air Quality Index"}
    return Update(valid.timestamp(), image=img, legend=lg,
                  note=f"GEOS-CF {run:%Y-%m-%d %H}Z +{int((valid - run).total_seconds() // 3600)}h; "
                       f"worst of PM2.5/PM10/O3/NO2/SO2/CO, PM10 sea spray left out")


# ---- air-pollutants: per-pollutant maps, hazardous levels only --------------------------
def pollutant_maps(state):
    grids, valid, key, run = _load_grids(state)
    weight = src.coast_weight()
    sets = {}
    vis, elev = AQI_HAZARD
    stops = hazard_stops(AQI_TOPS, vis, elev)
    sets["aqi"] = {"label": "Air Quality Index (AQI)", "image": _map_image(combined_aqi(grids), 0.25, stops, weight),
                   "legend": _legend("US EPA AQI", "", stops, AQI_TOPS[:5])}
    grids["pm10"] = pm10_without_spray(grids)
    for name in ("co", "no2", "o3", "so2", "pm2_5", "pm10"):
        label, short, unit, tops, vis, elev = POLL[name]
        stops = hazard_stops(tops, vis, elev)
        title = "PM10 (sea spray left out)" if name == "pm10" else short
        sets[name] = {"label": label, "image": _map_image(grids.pop(name), 0.25, stops, weight),
                      "legend": _legend(title, unit, stops, tops[:5])}
    nh3, problems = _nh3(state, valid)
    if nh3 is not None:
        sets["nh3"] = {"label": "Ammonia (NH3)", "image": _map_image(nh3, 0.5, NH3_STOPS, weight),
                       "legend": _legend("NH3 (no EPA AQI)", "ppb", NH3_STOPS, [10, 25, 50, 100, 200])}
    state["key"] = key
    return Update(valid.timestamp(), sets=sets,
                  note=f"GEOS-CF {run:%Y-%m-%d %H}Z +{int((valid - run).total_seconds() // 3600)}h", problems=problems)


def _nh3(state, valid):
    """(NH3 grid, problems) for this hour; the last one (up to 3 h old) if the OPeNDAP server fails. A
    failure is a problem for status.problems, not text in the note."""
    try:
        grid = src.geoscf_nh3(valid)
        state["nh3"] = (valid, grid)
        return grid, []
    except Exception as ex:
        err = f"{type(ex).__name__}: {ex}"
        old = state.get("nh3")
        if old and valid - old[0] <= timedelta(hours=3):
            return old[1], [f"NH3 from {old[0]:%H:%M}Z (this hour's fetch failed: {err})"]
        return None, [f"NH3 unavailable ({err})"]


# ---- city-air-quality / worst-air-cities: cities -------------------------------------------------------
# The "aqi" set is Open-Meteo's US AQI (24 h PM / 8 h O3 and CO averages). The
# pollutant sets show the current hourly concentration, coloured with the same
# EPA breakpoints as the air-pollutants maps, so a marker's colour always matches its number.
OM_CONC = {"pm2_5": ("pm2_5", 1.0), "pm10": ("pm10", 1.0), "o3": ("ozone", 24.45 / 48.00),
           "no2": ("nitrogen_dioxide", 24.45 / 46.01), "so2": ("sulphur_dioxide", 24.45 / 64.07),
           "co": ("carbon_monoxide", 24.45 / 28.01 / 1000)}        # µg/m³ -> ppb (ppm for CO) at 25 °C
CITY_SETS = ["aqi", "pm2_5", "pm10", "o3", "no2", "so2", "co"]


def _fmt(v):
    return f"{v:.0f}" if v >= 9.95 else f"{v:.1f}"


def _set_label(sname):
    return "Air Quality Index (AQI)" if sname == "aqi" else POLL[sname][0]


def _city_readings(state):
    """({set: [reading]}, hour, key, problems) for the current hour; reading = dict(name, cc, lat, lon, aqi, value, label, note)."""
    c = src.cities()
    problems = [p for p in (src.cities_problem(),) if p]
    now = time.time()
    i = min(range(len(c["time"])), key=lambda k: abs(c["time"][k] - now))
    t = c["time"][i]
    if abs(t - now) > 1800:
        raise RuntimeError("city forecast does not cover the current hour")
    key = (t, c["fetched"], tuple(problems))       # a changed problem is a change to publish
    if state.get("key") == key:
        raise Unchanged(key)
    out = {s: [] for s in CITY_SETS}
    for name, cc, lat, lon, h in c["cities"]:
        base = {"name": name, "cc": cc, "lat": lat, "lon": lon}
        subs = []
        for sname, (var, factor) in OM_CONC.items():
            if h[var][i] is None:
                continue
            v = h[var][i] * factor
            aqi = float(sub_index(sname, v))
            subs.append((aqi, POLL[sname][1]))
            out[sname].append({**base, "aqi": aqi, "value": v, "label": _fmt(v), "note": None})
        us = h["us_aqi"][i]
        if us is not None:
            out["aqi"].append({**base, "aqi": us, "value": us, "label": str(round(us)) if us <= 500 else "500+",
                               "note": max(subs)[1] if subs else None})
    return out, t, key, problems


def _swatches(sname):
    ranges = ["0–50", "51–100", "101–150", "151–200", "201–300", "301+"]
    if sname != "aqi":
        tops = POLL[sname][3]
        ranges = [f"≤ {top:g}" for top in tops[:5]] + [f"> {tops[4]:g}"]
    title = "US EPA AQI" if sname == "aqi" else f"{POLL[sname][1]} ({POLL[sname][2]})"
    return {"kind": "swatches", "title": title, "position": "left",
            "items": [[f"{n} ({r})", col] for (n, col), r in zip(CATS, ranges)]}


def city_points(state):
    readings, t, key, problems = _city_readings(state)
    sets = {}
    for sname, rows in readings.items():
        pts = [{"lat": r["lat"], "lon": r["lon"], "r": 15, "color": CATS[category(r["aqi"])][1],
                "stroke": "#ffffff", "label": r["label"], "name": r["name"]}
               for r in sorted(rows, key=lambda r: r["aqi"])]          # worst drawn last, on top
        sets[sname] = {"label": _set_label(sname), "points": pts, "legend": _swatches(sname)}
    state["key"] = key
    return Update(t, sets=sets, note=f"{len(readings['aqi'])} cities", problems=problems)


def worst_cities(state):
    readings, t, key, problems = _city_readings(state)
    sets = {}
    for sname, rows in readings.items():
        rows = sorted(rows, key=lambda r: r["value"], reverse=True)[:12]
        out = []
        for r in rows:
            cat = CATS[category(r["aqi"])]
            sub = cat[0] + (f" · {r['note']}" if r["note"] else "")
            out.append({"value": r["label"], "title": f"{r['name']}, {r['cc']}", "subtitle": sub, "color": cat[1]})
        title = ("Worst air now (US AQI)" if sname == "aqi"
                 else f"Highest {POLL[sname][1]} now ({POLL[sname][2]})")
        sets[sname] = {"label": _set_label(sname),
                       "panel": {"kind": "list", "title": title, "position": "right", "rows": out}}
    state["key"] = key
    worst = sets["aqi"]["panel"]["rows"][:1]
    return Update(t, sets=sets, note=f"worst: {worst[0]['title']} AQI {worst[0]['value']}" if worst else None,
                  problems=problems)


GEOS_CF = "NASA GMAO GEOS-CF"
CAMS = "CAMS via Open-Meteo"

LAYERS = [
    Layer("air-quality-index", "Air quality index map", "Air", 3600, GEOS_CF, order=24, opacity=0.7, run=aqi_map, check=600,
          heavy=True),
    Layer("air-pollutants", "Air pollutants", "Air", 3600, GEOS_CF, order=25, opacity=0.8, run=pollutant_maps,
          check=600, heavy=True, set_mode="one"),
    Layer("city-air-quality", "City air-quality readings", "Air", 3600, CAMS, order=62, opacity=1.0, run=city_points, check=600,
          set_mode="one"),
    Layer("worst-air-cities", "Worst-air cities", "Air", 3600, CAMS, order=63, opacity=1.0, run=worst_cities, check=600,
          set_mode="one"),
]
