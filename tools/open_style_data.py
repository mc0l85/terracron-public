#!/usr/bin/env python3
"""Extra source data for the open "Human" and "Ham radio" styles (open_human.py,
open_ham.py). Everything here is fetched into the cache by this script and never
committed:

  Natural Earth 1:10m urban areas, railroads, ports, airports   public domain
    https://www.naturalearthdata.com
  GPW v4.11 population density, 2020 (CIESIN, Columbia University / NASA SEDAC),
    as the colour-coded NASA GIBS layer GPW_Population_Density_2020      CC BY 4.0
    https://www.earthdata.nasa.gov/data/catalog/sedac-ciesin-sedac-gpwv4-popdens-r11-4.11
  cty.dat (Big CTY) - DXCC entities, their prefixes, CQ/ITU zone, continent,
    position.  AD1C, country-files.com                                   MIT licence
    https://www.country-files.com/copyright/
  CQ and ITU zone outlines, HB9HIL/hamradio-zones-geojson              MIT licence
    https://github.com/HB9HIL/hamradio-zones-geojson

Usage: open_style_data.py [--cache DIR]      (default build/cache/open)
"""
import argparse
import io
import math
import re
import sys
import urllib.request
import zipfile
from pathlib import Path

import numpy as np
from PIL import Image

Image.MAX_IMAGE_PIXELS = None

NE_EXTRA = ["cultural/ne_10m_urban_areas", "cultural/ne_10m_railroads", "cultural/ne_10m_ports", "cultural/ne_10m_airports"]
CTY_URL = "https://www.country-files.com/bigcty/cty.dat"
ZONES_URL = "https://raw.githubusercontent.com/HB9HIL/hamradio-zones-geojson/main/{}.geojson"
GPW_LAYER = "GPW_Population_Density_2020"

from open_style_registry import CREDIT_HUMAN, CREDIT_HAM   # noqa: E402,F401  (the credit lines live with the registry, which build_assets imports)

sys.path.insert(0, str(Path(__file__).absolute().parent.parent / "engine"))
from terracron_engine import net  # noqa: E402  (the one User-Agent for every outbound request)
from build_assets import merc_y  # noqa: E402  (the one Mercator y, shared with build_assets)


def _get(url, timeout=600):
    req = urllib.request.Request(url, headers={"User-Agent": net.user_agent()})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def _store(dest, data):
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    tmp.write_bytes(data)
    tmp.rename(dest)
    dest.chmod(0o777)


def fetch(cache):
    """Download whatever of the extra data the cache does not hold yet."""
    cache = Path(cache)
    for layer in NE_EXTRA:
        name = layer.split("/")[1]
        if not (cache / "ne" / f"{name}.shp").exists():
            print("fetching", layer, flush=True)
            zipfile.ZipFile(io.BytesIO(_get(f"https://naciscdn.org/naturalearth/10m/{layer}.zip"))).extractall(cache / "ne")
    if not (cache / "ham" / "cty.dat").exists():
        print("fetching", CTY_URL, flush=True)
        data = _get(CTY_URL)
        if len(parse_cty(data.decode("latin-1"))) < 300:
            raise RuntimeError("cty.dat: fewer than 300 entities, refusing to cache it")
        _store(cache / "ham" / "cty.dat", data)
    for name in ("cqzones", "ituzones"):
        if not (cache / "ham" / f"{name}.geojson").exists():
            print("fetching", name, flush=True)
            data = _get(ZONES_URL.format(name))
            import json
            if len(json.loads(data)["features"]) < 40:
                raise RuntimeError(f"{name}: too few zones, refusing to cache it")
            _store(cache / "ham" / f"{name}.geojson", data)
    gpw_world(cache)


# ---------- GPW population density, from NASA GIBS ----------
def _gibs_png(layer, bbox, width, height):
    url = ("https://gibs.earthdata.nasa.gov/wms/epsg3857/best/wms.cgi?SERVICE=WMS&REQUEST=GetMap&VERSION=1.3.0"
           f"&LAYERS={layer}&STYLES=&CRS=EPSG:3857&BBOX={bbox}&WIDTH={width}&HEIGHT={height}&FORMAT=image/png&TRANSPARENT=TRUE")
    data = _get(url, 180)
    if data[:4] != b"\x89PNG":
        raise RuntimeError(f"GIBS {layer}: not an image: {data[:200]!r}")
    return Image.open(io.BytesIO(data)).convert("RGBA")


R_EARTH = 6378137.0


def _merc_x(lon):
    return R_EARTH * math.radians(lon)


# a density image that has to carry data: the share of its pixels that show some population
MIN_COVER_WORLD, MIN_COVER_VIEW = 0.08, 0.02        # (the cached world image shows 30 %; the emptiest zoom view 15 %)


def check_density(im, what, min_cover, path=None):
    """Refuse a GIBS density image that carries no data (blank, transparent, all sea or an error tile).
    GPW's colour ramp paints land cream -> orange -> dark red over black where there is no data; an
    image with almost no such pixels would render the Human style with no density and exit 0."""
    idx, has = density_index(im)
    cover = float(has.mean())
    if cover < min_cover:
        where = f" - delete {path} and run tools/open_style_data.py again" if path else ""
        raise RuntimeError(f"GPW density image for {what} has no population data ({cover:.1%} of its pixels, at least {min_cover:.0%} expected){where}")
    return im


def gpw_world(cache, canvas=(3600, 2066), v_top=0.177, v_span=0.574):
    """the density image in the world canvas, cached as gpw/world.png (a blank one is refused)"""
    dest = Path(cache) / "gpw" / "world.png"
    if dest.exists():
        return check_density(Image.open(dest).convert("RGBA"), "the world", MIN_COVER_WORLD, dest)
    lat = lambda v: math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * v))))
    print("fetching GIBS", GPW_LAYER, flush=True)
    bbox = f"{-math.pi * R_EARTH:.4f},{merc_y(lat(v_top + v_span)):.4f},{math.pi * R_EARTH:.4f},{merc_y(lat(v_top)):.4f}"
    im = check_density(_gibs_png(GPW_LAYER, bbox, *canvas), "the world", MIN_COVER_WORLD)
    dest.parent.mkdir(parents=True, exist_ok=True)
    im.save(dest)
    dest.chmod(0o777)
    return im


def gpw_view(cache, viewport, width, height):
    """the density image for a zoom viewport [lat_top, lon_left, lat_bottom, lon_right],
    cached by viewport (a blank one is refused). A viewport that wraps 180 is cut from the world
    image (GIBS returns bad strips beside the antimeridian)."""
    top, left, bottom, right = viewport
    dest = Path(cache) / "gpw" / f"view_{top}_{left}_{bottom}_{right}.png"
    if dest.exists():
        return check_density(Image.open(dest).convert("RGBA"), f"view {viewport}", MIN_COVER_VIEW, dest)
    if right > left:
        bbox = f"{_merc_x(left):.4f},{merc_y(bottom):.4f},{_merc_x(right):.4f},{merc_y(top):.4f}"
        im = _gibs_png(GPW_LAYER, bbox, width, height)
    else:
        world = gpw_world(cache)
        W, H = world.size
        v = lambda la: 0.5 - math.log(math.tan(math.pi / 4 + math.radians(la) / 2)) / (2 * math.pi)
        x0, span = (left + 180) / 360 * W, ((right - left) % 360) / 360 * W
        y0, y1 = (v(top) - 0.177) / 0.574 * H, (v(bottom) - 0.177) / 0.574 * H
        dbl = Image.new("RGBA", (2 * W, H))
        dbl.paste(world, (0, 0))
        dbl.paste(world, (W, 0))
        im = dbl.crop((round(x0), round(y0), round(x0 + span), round(y1))).resize((width, height), Image.BILINEAR)
    check_density(im, f"view {viewport}", MIN_COVER_VIEW)
    dest.parent.mkdir(parents=True, exist_ok=True)
    im.save(dest)
    dest.chmod(0o777)
    return im


def density_index(im):
    """GIBS paints GPW density cream -> orange -> dark red over black where there is no
    data (sea). Returns (index 0..1 rising with density, land-data mask)."""
    a = np.asarray(im.convert("RGBA")).astype(np.float32)
    has = (a[..., 3] > 128) & (a[..., :3].max(axis=-1) > 60)
    idx = np.clip((235.0 - a[..., 1]) / 215.0, 0, 1)         # the green channel falls along the whole ramp
    return np.where(has, idx, 0.0).astype(np.float32), has


# ---------- cty.dat ----------
def parse_cty(text):
    """[{name, cq, itu, cont, lat, lon (degrees east), prefix, aliases}] from cty.dat.
    A header line carries eight colon-separated fields; the alias lines after it end at
    a semicolon. A leading '*' on the primary prefix marks an entity outside the DXCC list."""
    out, cur = [], None
    for raw in text.replace("\r", "").split("\n"):
        if not raw.strip():
            continue
        if not raw.startswith((" ", "\t")):
            f = [x.strip() for x in raw.split(":")]
            if len(f) < 8:
                continue
            cur = {"name": f[0], "cq": int(f[1]), "itu": int(f[2]), "cont": f[3], "lat": float(f[4]),
                   "lon": -float(f[5]), "prefix": f[7].lstrip("*"), "wae": f[7].startswith("*"), "aliases": []}
            out.append(cur)
        elif cur is not None:
            cur["aliases"] += [p for p in re.split(r"[,;]", raw.strip()) if p]
    return out


def load_cty(cache):
    return parse_cty((Path(cache) / "ham" / "cty.dat").read_text(encoding="latin-1"))


def main():
    here = Path(__file__).absolute().parent.parent
    ap = argparse.ArgumentParser()
    ap.add_argument("--cache", type=Path, default=here / "build/cache/open")
    a = ap.parse_args()
    fetch(a.cache)
    print("cache ready:", a.cache)


if __name__ == "__main__":
    sys.exit(main())
