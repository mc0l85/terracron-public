"""U.S. hazard outlooks drawn as filled areas:

- Fire weather outlook, Day 1: NWS Storm Prediction Center GeoJSON (wind/RH
  categories elevated / critical / extremely critical, plus isolated /
  scattered dry-thunderstorm areas, hatched). Issued ~0700Z, amended ~1700Z.
- Drought: U.S. Drought Monitor (NDMC / USDA / NOAA) current D0-D4
  shapefile, released Thursdays, valid the Tuesday before.

Also the weather and fire-weather bundles (radar-storms-lightning, storms-clouds-wind, fire-weather-hotspots).
"""
import hashlib
import json
from datetime import datetime, timezone

import numpy as np
from PIL import Image, ImageDraw

from .. import net, proj
from ..layer import Layer, Unchanged, Update
from ._hazards_gis import fill_rings, hex_rgba, outline_rings, read_zip

# ---- SPC fire weather outlook -------------------------------------------------
SPC = "https://www.spc.noaa.gov/products/fire_wx/"
FIRE_FILES = {"windrh": SPC + "day1fw_windrh.lyr.geojson", "dryt": SPC + "day1fw_dryt.lyr.geojson"}
# LABEL -> (legend text, fill, outline, hatched)
FIRE_CATS = {
    "ELEV": ("Elevated", "#ffbf80", "#ff7f00", False),
    "CRIT": ("Critical", "#ff6060", "#e00000", False),
    "EXTM": ("Extremely critical", "#ff55ff", "#c000c0", False),
    "IDRT": ("Isolated dry T-storms", "#d8b080", "#8b5a2b", True),
    "SDRT": ("Scattered dry T-storms", "#c07040", "#6b3010", True),
}
FIRE_FILL_ALPHA = 150


def _fetch_cached(state, name, url):
    """Body of `url`, conditional on the last fetch; the body is kept in state."""
    v = state.setdefault("validators", {}).setdefault(name, {})
    if name in state.get("bodies", {}):
        try:
            state["bodies"][name] = net.get(url, timeout=60, validators=v)
        except net.NotModified:
            pass
    else:
        v.clear()
        state.setdefault("bodies", {})[name] = net.get(url, timeout=60, validators=v)
    return state["bodies"][name]


def _polygons(geom):
    """GeoJSON geometry -> list of polygons (each a list of rings)."""
    t = geom.get("type")
    if t == "Polygon":
        return [geom["coordinates"]]
    if t == "MultiPolygon":
        return list(geom["coordinates"])
    if t == "GeometryCollection":
        return [p for g in geom.get("geometries", []) for p in _polygons(g)]
    return []


def _hatch():
    """Diagonal stripes over the whole grid (for the dry-thunderstorm areas)."""
    return ((np.arange(proj.W, dtype=np.int32)[None, :] + np.arange(proj.H, dtype=np.int32)[:, None]) % 9) < 3


def fire_outlook(state):
    bodies = {k: _fetch_cached(state, k, u) for k, u in FIRE_FILES.items()}
    key = hashlib.sha256(b"".join(bodies[k] for k in sorted(bodies))).hexdigest()
    if state.get("key") == key:
        raise Unchanged(key)
    feats = []
    for k in ("windrh", "dryt"):
        feats += json.loads(bodies[k])["features"]
    if not feats:
        raise RuntimeError("SPC fire outlook has no features")
    issue = max(datetime.strptime(f["properties"]["ISSUE"], "%Y%m%d%H%M").replace(tzinfo=timezone.utc)
                for f in feats)
    valid = min(f["properties"]["VALID"] for f in feats)
    expire = max(f["properties"]["EXPIRE"] for f in feats)

    im = Image.new("RGBA", (proj.W, proj.H), (0, 0, 0, 0))
    rgba = np.asarray(im).copy()
    outlines = []
    hatch = None
    present = []
    # wind/RH categories in increasing severity, then the dry-thunder hatching on top
    feats.sort(key=lambda f: (f["properties"]["LABEL"] in ("IDRT", "SDRT"), f["properties"].get("DN", 0)))
    for f in feats:
        lab = f["properties"].get("LABEL", "")
        if lab not in FIRE_CATS:
            continue
        name, fill, stroke, hatched = FIRE_CATS[lab]
        rings = [r for poly in _polygons(f["geometry"]) for r in poly]
        if not rings:
            continue
        present.append(name)
        mask = np.zeros((proj.H, proj.W), bool)
        fill_rings(mask, rings)
        if hatched:
            if hatch is None:
                hatch = _hatch()
            mask &= hatch
            rgba[mask] = hex_rgba(fill, 235)
        else:
            rgba[mask] = hex_rgba(fill, FIRE_FILL_ALPHA)
        del mask
        outlines.append((rings, hex_rgba(stroke)))
    im = Image.fromarray(rgba, "RGBA")
    del rgba, hatch
    d = ImageDraw.Draw(im)
    for rings, color in outlines:
        outline_rings(d, rings, color, width=2)

    state["key"] = key
    lg = {"kind": "swatches", "title": "Fire weather outlook (Day 1)", "position": "left",
          "items": [[v[0], v[1]] for v in FIRE_CATS.values()]}
    note = (f"SPC issued {issue:%Y-%m-%d %H%MZ}, valid {valid[6:8]}/{valid[8:]}Z-{expire[6:8]}/{expire[8:]}Z: "
            + (", ".join(dict.fromkeys(present)) if present else "no areas"))
    return Update(issue.timestamp(), image=im, legend=lg, note=note)


# ---- U.S. Drought Monitor ------------------------------------------------------
USDM = "https://droughtmonitor.unl.edu/data/shapefiles_m/USDM_current_M.zip"
DROUGHT = [  # DM class -> (legend, colour); the USDM's own palette
    ("Abnormally dry (D0)", "#ffff00"),
    ("Moderate (D1)", "#fcd37f"),
    ("Severe (D2)", "#ffaa00"),
    ("Extreme (D3)", "#e60000"),
    ("Exceptional (D4)", "#730000"),
]
DROUGHT_ALPHA = 190


def drought(state):
    validators = state.setdefault("validators", {})
    if state.get("key"):
        try:
            blob = net.get(USDM, timeout=180, validators=validators, commit=False)
        except net.NotModified:
            raise Unchanged(state["key"]) from None
    else:
        validators.clear()
        blob = net.get(USDM, timeout=180, validators=validators, commit=False)
    layers = read_zip(blob)
    if not layers:
        raise RuntimeError("USDM zip has no shapefile")
    stem, recs = next((k, v) for k, v in layers.items() if k.startswith("usdm_"))
    valid = datetime.strptime(stem[5:13], "%Y%m%d").replace(hour=12, tzinfo=timezone.utc)   # 8 am EDT
    if state.get("key") == stem:
        net.commit_validators(validators)
        raise Unchanged(stem)
    rgba = np.zeros((proj.H, proj.W, 4), np.uint8)
    for attrs, parts in sorted(recs, key=lambda r: r[0].get("DM") or 0):
        dm = int(attrs.get("DM") or 0)
        if not 0 <= dm < len(DROUGHT) or not parts:
            continue
        mask = np.zeros((proj.H, proj.W), bool)
        fill_rings(mask, parts)
        rgba[mask] = hex_rgba(DROUGHT[dm][1], DROUGHT_ALPHA)
        del mask
    state["key"] = stem
    lg = {"kind": "swatches", "title": "U.S. Drought Monitor", "position": "right",
          "items": [list(x) for x in DROUGHT]}
    up = Update(valid.timestamp(), image=Image.fromarray(rgba, "RGBA"), legend=lg,
                note=f"USDM valid {valid:%Y-%m-%d}")
    net.commit_validators(validators)
    return up


LAYERS = [
    Layer("fire-weather-outlook-us", "Fire Weather Outlook (US)", "Hazards", 12 * 3600, "NOAA/NWS Storm Prediction Center",
          order=45, opacity=0.85, run=fire_outlook, check=1800, latency=3600),
    Layer("drought-monitor-us", "Drought Monitor (US)", "Hazards", 7 * 86400, "U.S. Drought Monitor (NDMC, USDA, NOAA)",
          order=24, z="under", opacity=0.75, run=drought, check=3 * 3600, latency=60 * 3600),
]
