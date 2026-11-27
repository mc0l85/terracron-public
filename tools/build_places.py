#!/usr/bin/env python3
"""Populated places for Mechanical display mode's night side: each one is drawn as a pinprick of
lamp light through the "plate" (web/app.js, mechPlaces). Public-domain data only: Natural Earth
1:10m populated places (https://www.naturalearthdata.com), the same download tools/open_basemap.py
caches. No third-party art is an input.

Output: assets/lights/places.json, a flat list [lon*100, lat*100, size class, ...] (class 0..4 from the
city's largest population: <100k, <500k, <2M, <8M, bigger), roughly 7,300 places, about 90 KB.
tools/build_assets.py runs this as part of the normal asset build.
Usage: build_places.py [--ne DIR] [--out FILE]
Needs: pyshp."""
import argparse
import json
import math
from pathlib import Path

import shapefile

ROOT = Path(__file__).resolve().parents[1]
NE = ROOT / "build/cache/open/ne"


def build(ne, out):
    """Write the places file from the Natural Earth cache folder `ne`; returns how many places, or 0
    (nothing written) when the cache does not hold the populated-places shapefile."""
    src = Path(ne) / "ne_10m_populated_places"
    if not src.with_suffix(".shp").exists():
        return 0
    r = shapefile.Reader(str(src))
    names = [f[0].upper() for f in r.fields[1:]]
    ip = names.index("POP_MAX")
    flat = []
    for sr in r.iterShapeRecords():
        lon, lat = sr.shape.points[0]
        pop = sr.record[ip] or 0
        k = 0 if pop < 1e5 else 1 if pop < 5e5 else 2 if pop < 2e6 else 3 if pop < 8e6 else 4
        flat += [round(lon * 100), round(lat * 100), k]
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(flat, separators=(",", ":")))
    return len(flat) // 3


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--ne", default=str(NE))
    ap.add_argument("--out", default=str(ROOT / "build/www/assets/lights/places.json"))
    a = ap.parse_args()
    n = build(a.ne, a.out)
    if not n:
        raise SystemExit(f"no ne_10m_populated_places in {a.ne}: run tools/open_basemap.py first")
    print(f"{n} places -> {a.out} ({Path(a.out).stat().st_size} bytes)")


if __name__ == "__main__":
    main()
