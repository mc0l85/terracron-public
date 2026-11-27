"""Ham radio reference grids.

CQ / ITU zones (cq-itu-zones): zone outlines from HB9HIL/hamradio-zones-geojson (MIT
licence; the zone data used by Wavelog): 40 CQ zones and 90 ITU zones, drawn
as one image per set, zone numbers as label points at each zone's label spot.
The GeoJSON is cached and re-validated weekly with a conditional GET.

Maidenhead Grid (maidenhead-grid): computed — fields every 20° lon x 10° lat (bright),
squares every 2° x 1° (faint), field names AA..RR as label points.

Text is never baked into the images; the browser draws the labels.
"""
import hashlib
import json
import os
import time

import numpy as np
from PIL import Image, ImageDraw

from .. import net, proj
from ..layer import Layer, Unchanged, Update, attempted_recently, cache_dir, load_cached, note_failed_attempt, refresh_failed, write_atomic

SS = 2                                   # supersampling for anti-aliased lines
ZONES_URL = "https://raw.githubusercontent.com/HB9HIL/hamradio-zones-geojson/main/{}.geojson"
ZONES_CHECK = 7 * 86400
ZONE_SETS = [  # set, file, number property, label-spot property, label, colour
    ("cq", "cqzones", "cq_zone_number", "cq_zone_name_loc", "CQ zones", "#ffe066"),
    ("itu", "ituzones", "itu_zone_number", "itu_zone_name_loc", "ITU zones", "#7fdcff"),
]
GRID_COLOR = "#e6e6e6"


def label(lat, lon, text, color):
    """A text-only point (r = 0: no marker, the client draws the text centred)."""
    return {"lat": round(lat, 2), "lon": round(lon, 2), "r": 0, "label": text, "color": color}


def _rgba(mask, color):
    """Colour + an 'L' coverage mask drawn at SS x the map grid -> map-grid RGBA."""
    a = mask.resize((proj.W, proj.H), Image.BOX)
    c = tuple(int(color[i:i + 2], 16) for i in (1, 3, 5))
    im = Image.new("RGBA", (proj.W, proj.H), c + (0,))
    im.putalpha(a)
    return im


def draw_lines(draw, lines, fill, width):
    """Polylines of (lon, lat) onto an SS-scaled map-grid canvas. Longitudes are
    unwrapped along each line and drawn at -360/0/+360, so a line crossing the
    antimeridian comes out whole; stretches running along the 180° meridian
    (where source rings are cut) are skipped."""
    wp = proj.W * SS
    for line in lines:
        pts = np.asarray(line, dtype=float)
        if len(pts) < 2:
            continue
        lon = np.concatenate([pts[:1, 0], pts[0, 0] + np.cumsum((np.diff(pts[:, 0]) + 180) % 360 - 180)])
        x = (lon + 180.0) / 360.0 * wp
        y = proj.lonlat_to_xy(0.0, pts[:, 1])[1] * SS
        m = np.mod(lon + 180.0, 360.0)
        on_seam = (m < 1e-6) | (m > 360 - 1e-6)
        cut = np.flatnonzero(on_seam[:-1] & on_seam[1:]) + 1          # break the line before these points
        for xs, ys in zip(np.split(x, cut), np.split(y, cut)):
            if len(xs) < 2:
                continue
            for off in (-wp, 0.0, wp):
                if xs.max() + off < 0 or xs.min() + off > wp:
                    continue
                draw.line(list(zip((xs + off).tolist(), ys.tolist())), fill=fill, width=width, joint="curve")


# ---- CQ / ITU zones ----------------------------------------------------------
def _zones_file(name):
    """Path of the cached GeoJSON; its mtime is when upstream last confirmed it."""
    d = cache_dir("hamzones")
    path = d / f"{name}.geojson"
    vfile = d / f"{name}.validators.json"
    load_cached(path, lambda p: None, vfile)        # drop a zero-length copy (with its validators) and fetch again
    if path.exists() and (time.time() - path.stat().st_mtime < ZONES_CHECK or attempted_recently(path)):
        return path
    validators = (load_cached(vfile, lambda p: json.loads(p.read_text())) or {}) if path.exists() else {}
    try:
        data = net.get(ZONES_URL.format(name), timeout=120, validators=validators)
    except net.NotModified:
        os.utime(path)
        return path
    except Exception:
        if path.exists():               # keep the copy we have, with its true age
            note_failed_attempt(path)
            return path
        raise
    json.loads(data)                    # refuse to cache a broken download
    write_atomic(path, data)
    write_atomic(vfile, json.dumps(validators))
    return path


def _zone_image(gj, color, digest):
    out = cache_dir("hamzones") / f"img_{digest}.png"
    im = load_cached(out, lambda p: Image.open(p).copy())
    if im is not None:
        return im
    mask = Image.new("L", (proj.W * SS, proj.H * SS), 0)
    d = ImageDraw.Draw(mask)
    for f in gj["features"]:
        g = f["geometry"]
        polys = g["coordinates"] if g["type"] == "MultiPolygon" else [g["coordinates"]]
        draw_lines(d, [ring for poly in polys for ring in poly], 235, 2 * SS)
    im = _rgba(mask, color)
    del mask
    write_atomic(out, write=im.save)
    return im


def zones(state):
    paths = {name: _zones_file(fname) for name, fname, *_ in ZONE_SETS}
    stamp = min(p.stat().st_mtime for p in paths.values())
    problems = [f"{name} zones: the last refresh failed; showing the copy last confirmed "
                f"{time.strftime('%Y-%m-%d', time.gmtime(p.stat().st_mtime))}" for name, p in paths.items() if refresh_failed(p)]
    if state.get("stamp") == (stamp, tuple(problems)):
        raise Unchanged(stamp)
    lat_lo, lat_hi = proj.LAT_BOTTOM + 2.5, proj.LAT_TOP - 2.5
    sets = {}
    for name, fname, num_key, loc_key, title, color in ZONE_SETS:
        raw = paths[name].read_bytes()
        gj = json.loads(raw)
        img = _zone_image(gj, color, hashlib.sha256(raw + color.encode()).hexdigest()[:16])
        pts = []
        for f in gj["features"]:
            p = f["properties"]
            lat, lon = p[loc_key]
            if lat < proj.LAT_BOTTOM - 10 or lat > proj.LAT_TOP + 10:     # polar zone, (almost) off the map
                continue
            if not -180 <= lon <= 180:
                lon = (lon + 180) % 360 - 180
            lon = min(max(lon, -176.0), 176.0)                            # not split by the map edge
            pts.append(label(min(max(lat, lat_lo), lat_hi), lon, str(p[num_key]), color))
        sets[name] = {"label": title, "image": img, "points": pts,
                      "legend": {"kind": "swatches", "title": title, "position": "left",
                                 "items": [[f"{title} ({len(pts)})", color]]}}
        del gj, raw
    state["stamp"] = (stamp, tuple(problems))
    return Update(stamp, sets=sets, note="CQ 40 + ITU 90 zones, HB9HIL/hamradio-zones-geojson", problems=problems)


# ---- Maidenhead grid ---------------------------------------------------------
def maidenhead_image():
    """Field lines every 20° x 10° (bright) and square lines every 2° x 1° (faint)."""
    mask = Image.new("L", (proj.W * SS, proj.H * SS), 0)
    d = ImageDraw.Draw(mask)
    lat_min, lat_max = int(np.floor(proj.LAT_BOTTOM)), int(np.ceil(proj.LAT_TOP))
    for fine, step_lon, step_lat, value, width in ((True, 2, 1, 70, SS), (False, 20, 10, 210, 2 * SS)):
        lines = [[(lon, lat_min), (lon, lat_max)] for lon in range(-180 + step_lon, 180, step_lon)]
        lines += [[(-180.0, lat), (180.0, lat)] for lat in range(-90, 91, step_lat) if lat_min <= lat <= lat_max]
        for (lon0, lat0), (lon1, lat1) in lines:
            x0, y0 = proj.lonlat_to_xy(lon0, lat0)
            x1, y1 = proj.lonlat_to_xy(lon1, lat1) if lon1 < 180 else (proj.W, proj.lonlat_to_xy(0, lat1)[1])
            d.line([(float(x0) * SS, float(y0) * SS), (float(x1) * SS, float(y1) * SS)], fill=value, width=width)
    im = _rgba(mask, GRID_COLOR)
    del mask
    return im


def maidenhead_labels():
    pts = []
    for j in range(18):
        lo, hi = max(-90 + 10 * j, proj.LAT_BOTTOM), min(-80 + 10 * j, proj.LAT_TOP)
        if hi - lo < 3:                  # field (almost) off the map
            continue
        for i in range(18):
            pts.append(label((lo + hi) / 2, -170 + 20 * i, chr(65 + i) + chr(65 + j), GRID_COLOR))
    return pts


def maidenhead(state):
    if "image" not in state:
        state["image"], state["points"] = maidenhead_image(), maidenhead_labels()
    return Update(time.time(), image=state["image"], points=state["points"], note="computed grid")


LAYERS = [
    Layer("cq-itu-zones", "CQ / ITU zones", "Space & ham", ZONES_CHECK,
          "Zones: HB9HIL/hamradio-zones-geojson (MIT)", order=84, opacity=0.9, run=zones,
          check=86400, retry=3600, set_mode="many"),
    Layer("maidenhead-grid", "Maidenhead grid", "Space & ham", 7 * 86400, "Maidenhead locator grid (computed)",
          order=85, opacity=0.8, run=maidenhead, check=86400),
]
