"""Earthquakes (USGS real-time GeoJSON, M2.5+ past week) drawn by the client as
circles sized by magnitude and coloured by age, plus the latest M4+ list, over
a dotted plate-boundary overlay (PB2002, Bird 2003, via fraxen/tectonicplates,
ODC-BY 1.0)."""
import json
import time

from PIL import Image, ImageDraw

from .. import net, proj
from ..layer import Layer, Update, cache_dir, load_cached, write_atomic

FEED = "https://earthquake.usgs.gov/earthquakes/feed/v1.0/summary/2.5_week.geojson"
PLATES = "https://raw.githubusercontent.com/fraxen/tectonicplates/master/GeoJSON/PB2002_boundaries.json"
PLATES_MAX_AGE = 30 * 86400
AGE_COLORS = [(3600, "#ff2a2a"), (86400, "#ff8c1a"), (7 * 86400, "#ffd23f")]


def _plates_parse(body):
    """The GeoJSON, or ValueError when `body` is not a collection with features (an HTML error page served
    with 200 would otherwise be cached for PLATES_MAX_AGE and fail every render until then)."""
    gj = json.loads(body)
    if not isinstance(gj, dict) or not isinstance(gj.get("features"), list) or not gj["features"]:
        raise ValueError("plate boundaries download is not GeoJSON with features")
    return gj


def _plates_geojson():
    p = cache_dir("static") / "PB2002_boundaries.json"
    if p.exists() and time.time() - p.stat().st_mtime <= PLATES_MAX_AGE:
        try:
            return _plates_parse(p.read_bytes())
        except ValueError:                         # a bad copy cached by an older build: fetch it again
            pass
    body = net.get(PLATES, timeout=120, max_bytes=net.MEDIUM)
    gj = _plates_parse(body)                       # parse first, then cache the body as served
    write_atomic(p, body)                          # temp + rename: a killed run never leaves half a file
    return gj


def faults_image():
    """Dotted plate boundaries, rendered once and cached."""
    out = cache_dir("static") / "faults.png"
    if out.exists() and time.time() - out.stat().st_mtime < PLATES_MAX_AGE:
        im = load_cached(out, lambda p: Image.open(p).copy())    # None (dropped) when it no longer opens
        if im is not None:
            return im
    im = Image.new("RGBA", (proj.W, proj.H), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    spacing, r = 7.0, 1.6
    for feat in _plates_geojson()["features"]:
        geom = feat["geometry"]
        lines = geom["coordinates"] if geom["type"] == "MultiLineString" else [geom["coordinates"]]
        for line in lines:
            xs, ys = proj.lonlat_to_xy([p[0] for p in line], [p[1] for p in line])
            carry = 0.0
            for (x0, y0, x1, y1) in zip(xs[:-1], ys[:-1], xs[1:], ys[1:]):
                if abs(x1 - x0) > proj.W / 2:          # crosses the antimeridian: skip the wrap segment
                    continue
                seg = ((x1 - x0) ** 2 + (y1 - y0) ** 2) ** 0.5
                t = carry
                while t < seg:
                    x, y = x0 + (x1 - x0) * t / seg, y0 + (y1 - y0) * t / seg
                    d.ellipse((x - r, y - r, x + r, y + r), fill=(235, 100, 40, 230))
                    t += spacing
                carry = t - seg
    write_atomic(out, write=lambda tmp: im.save(tmp, format="PNG"))
    return im


def _age_color(age):
    for limit, color in AGE_COLORS:
        if age <= limit:
            return color
    return AGE_COLORS[-1][1]


def quakes(state):
    feed = net.get_json(FEED, timeout=60)
    now = time.time()
    pts, recent = [], []
    for f in feed["features"]:
        p, (lon, lat, depth) = f["properties"], f["geometry"]["coordinates"]
        mag = p.get("mag")
        if mag is None:
            continue
        t = p["time"] / 1000
        pt = {"lat": lat, "lon": lon, "r": round(4 + max(0.0, mag - 2.5) * 4.2, 1),
              "color": _age_color(now - t), "mag": mag, "t": t}
        if mag >= 5:
            pt["label"] = f"{mag:.1f}"
        pts.append(pt)
        if mag >= 4:
            recent.append({"value": f"{mag:.1f}", "title": p.get("place") or "", "t": t})
    pts.sort(key=lambda q: q["mag"])                         # big circles on top
    recent.sort(key=lambda q: -q["t"])
    panel = {"kind": "list", "position": "right", "title": "Last 13 Earthquakes M 4.0+",
             "rows": recent[:13]}
    lg = {"kind": "swatches", "title": "Earthquake age", "position": "right",
          "items": [["< 1 hour", AGE_COLORS[0][1]], ["< 1 day", AGE_COLORS[1][1]], ["< 1 week", AGE_COLORS[2][1]]]}
    img, problems = None, []
    if not state.get("faults"):
        try:                                     # a failed plates download must not hide the quakes;
            img = faults_image()                 # "faults" stays unset so the next run retries it
            state["faults"] = True
        except Exception as ex:
            problems.append(f"plate boundaries: {type(ex).__name__}: {ex}")
    return Update(feed["metadata"]["generated"] / 1000, image=img, points=pts, panel=panel, legend=lg,
                  note=f"{len(pts)} events M2.5+ past week", problems=problems)


LAYERS = [
    Layer("earthquakes", "Earthquakes + plate boundaries", "Hazards", 300, "USGS; plates: Bird (2003) PB2002",
          order=60, opacity=1.0, run=quakes, check=120),
]
