"""Projection checks (check 3): run with `python -m tests.test_proj` from engine/.

1. 20 known places projected by proj.lonlat_to_xy match an independent
   EPSG:3857-metres -> pixel computation to within 2 px.
2. from_latlon_grid on synthetic lat/lon fields reproduces each pixel's own
   coordinates (catches flipped rows, shifted columns, wrong wrap).
"""
import math
import sys

import numpy as np

sys.path.insert(0, ".")
from terracron_engine import proj  # noqa: E402

R = 6378137.0
PLACES = {  # name: (lon, lat)
    "Austin": (-97.74, 30.27), "London": (-0.13, 51.51), "Tokyo": (139.69, 35.69), "Sydney": (151.21, -33.87),
    "Cape Town": (18.42, -33.92), "Honolulu": (-157.86, 21.31), "Anchorage": (-149.90, 61.22),
    "Reykjavik": (-21.94, 64.15), "Quito": (-78.47, -0.18), "Singapore": (103.82, 1.35),
    "Buenos Aires": (-58.38, -34.60), "Nairobi": (36.82, -1.29), "Moscow": (37.62, 55.76),
    "Mumbai": (72.88, 19.08), "Auckland": (174.76, -36.85), "Ushuaia": (-68.30, -54.80),
    "Tromso": (18.96, 69.65), "Fiji": (178.44, -18.14), "Samoa": (-171.76, -13.83), "McMurdo edge": (166.67, -66.0),
}


def independent_xy(lon, lat):
    mx = R * math.radians(lon)
    my = R * math.log(math.tan(math.pi / 4 + math.radians(lat) / 2))
    half = math.pi * R
    top = half * (1 - 2 * proj.V_TOP)                  # metres at the top edge of the canvas
    bottom = half * (1 - 2 * (proj.V_TOP + proj.V_SPAN))
    x = (mx + half) / (2 * half) * proj.W
    y = (top - my) / (top - bottom) * proj.H
    return x, y


def main():
    worst = 0.0
    for name, (lon, lat) in PLACES.items():
        x1, y1 = proj.lonlat_to_xy(lon, lat)
        x2, y2 = independent_xy(lon, lat)
        err = math.hypot(float(x1) - x2, float(y1) - y2)
        worst = max(worst, err)
        assert err <= 2.0, f"{name}: engine ({float(x1):.1f},{float(y1):.1f}) vs independent ({x2:.1f},{y2:.1f})"
    print(f"known points: {len(PLACES)} within {worst:.3f} px")

    lats = np.linspace(90, -90, 721)
    lons = np.arange(0, 360, 0.25)
    lat_field = np.repeat(lats[:, None], len(lons), axis=1)
    out = proj.from_latlon_grid(lat_field, 0.0, 0.25, lat0=90.0, dlat=-0.25)
    err_lat = np.nanmax(np.abs(out - proj.row_lats()[:, None]))
    lon_field = np.repeat(np.sin(np.radians(lons))[None, :], len(lats), axis=0)
    out = proj.from_latlon_grid(lon_field, 0.0, 0.25, lat0=90.0, dlat=-0.25)
    err_lon = np.nanmax(np.abs(out - np.sin(np.radians(proj.col_lons()))[None, :]))
    assert err_lat < 0.01, f"row latitude error {err_lat}"
    assert err_lon < 1e-3, f"column longitude error {err_lon}"
    # an explicit (Mercator-spaced) latitude axis, south-first, like GMGSI / kc2g
    merc_lats = np.degrees(np.arctan(np.sinh(np.linspace(-1.3, 1.3, 800))))
    field = np.repeat(merc_lats[:, None], 720, axis=1)
    out = proj.from_latlon_grid(field, -180.0, 0.5, lats=merc_lats)
    inside = ~np.isnan(out[:, 0])
    err_m = np.nanmax(np.abs(out[inside] - proj.row_lats()[inside][:, None]))
    assert err_m < 0.02, f"explicit-lat axis error {err_m}"
    print(f"grid resampling: lat err {err_lat:.4f} deg, lon err {err_lon:.2e}, explicit-axis err {err_m:.4f} deg")
    print("PASS")


if __name__ == "__main__":
    main()
