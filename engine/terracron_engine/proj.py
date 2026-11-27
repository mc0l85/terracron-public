"""The map grid every layer is rendered into — Web Mercator, 3600 x 2066.

Web Mercator, W x H pixels, longitude -180..180 left to right, Mercator v
(0 = 85.05N, 1 = 85.05S) V_TOP..V_TOP+V_SPAN top to bottom, i.e. 75.03N..66.66S.
The web client reads the same constants from assets/sets.json.
"""
import math

import numpy as np

W, H = 3600, 2066
V_TOP, V_SPAN = 0.177, 0.574
LAT_TOP = math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * V_TOP))))
LAT_BOTTOM = math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * (V_TOP + V_SPAN)))))


def lonlat_to_xy(lon, lat):
    """Degrees -> pixel coordinates (float; pixel centres are at .5)."""
    lon = np.asarray(lon, dtype=float)
    lat = np.clip(np.asarray(lat, dtype=float), -85.05, 85.05)
    x = (np.mod(lon + 180.0, 360.0) / 360.0) * W
    v = 0.5 - np.log(np.tan(np.pi / 4 + np.radians(lat) / 2)) / (2 * np.pi)
    y = (v - V_TOP) / V_SPAN * H
    return x, y


def row_lats():
    """Latitude (degrees) of each pixel row centre, top to bottom."""
    v = V_TOP + V_SPAN * (np.arange(H) + 0.5) / H
    return np.degrees(np.arctan(np.sinh(np.pi * (1 - 2 * v))))


def col_lons():
    """Longitude (degrees) of each pixel column centre, left to right."""
    return -180.0 + 360.0 * (np.arange(W) + 0.5) / W


def _row_index(lats, lat0, dlat, ny):
    """Fractional source-row index for each map row (NaN outside the grid)."""
    target = row_lats()
    if lats is None:
        fi = (target - lat0) / dlat
        fi[(fi < 0) | (fi > ny - 1)] = np.nan
        return fi
    lats = np.asarray(lats, dtype=float)
    idx = np.arange(len(lats), dtype=float)
    if lats[0] > lats[-1]:
        lats, idx = lats[::-1], idx[::-1]
    return np.interp(target, lats, idx, left=np.nan, right=np.nan)


def from_latlon_grid(data, lon0, dlon, lat0=None, dlat=None, lats=None, fill=np.nan):
    """Bilinearly resample a lat/lon grid onto the map grid.

    Columns are regular: data[:, j] sits at lon0 + j*dlon (wraps when the grid
    spans the globe). Rows are either regular (lat0 + i*dlat, dlat may be
    negative) or given explicitly by `lats` (any monotonic spacing, e.g. a
    Mercator source). Map rows outside the source get `fill`.
    """
    data = np.asarray(data, dtype=np.float32)
    ny, nx = data.shape
    fi = _row_index(lats, lat0, dlat, ny)
    inside = ~np.isnan(fi)
    fi = np.where(inside, fi, 0.0)
    fj = np.mod(col_lons() - lon0, 360.0) / dlon
    wraps = abs(nx * dlon - 360.0) < abs(dlon) * 1.5

    i0 = np.floor(fi).astype(int)
    ti = (fi - i0).astype(np.float32)
    i0c = np.clip(i0, 0, ny - 1)
    i1c = np.clip(i0 + 1, 0, ny - 1)

    j0 = np.floor(fj).astype(int)
    tj = (fj - j0).astype(np.float32)
    if wraps:
        j0c, j1c = np.mod(j0, nx), np.mod(j0 + 1, nx)
        jin = np.ones(W, bool)
    else:
        jin = fj <= nx - 1
        j0c, j1c = np.clip(j0, 0, nx - 1), np.clip(j0 + 1, 0, nx - 1)

    top = data[i0c][:, j0c] * (1 - tj) + data[i0c][:, j1c] * tj
    bot = data[i1c][:, j0c] * (1 - tj) + data[i1c][:, j1c] * tj
    out = top * (1 - ti)[:, None] + bot * ti[:, None]
    out[~inside, :] = fill
    out[:, ~jin] = fill
    return out


def mercator_crop_box(world_px):
    """Pixel box (left, top, right, bottom) of the map grid inside a square
    Web Mercator world image `world_px` wide (e.g. 256 * 2**zoom)."""
    return (0, V_TOP * world_px, world_px, (V_TOP + V_SPAN) * world_px)
