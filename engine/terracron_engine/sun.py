"""Sub-solar point (NOAA low-precision; same formula as the web client)."""
import math

import numpy as np


def subsolar(t):
    """Unix time -> (lat_deg, lon_deg) of the sub-solar point."""
    n = t / 86400.0 + 2440587.5 - 2451545.0
    L = (280.460 + 0.9856474 * n) % 360
    g = math.radians((357.528 + 0.9856003 * n) % 360)
    lam = math.radians(L + 1.915 * math.sin(g) + 0.020 * math.sin(2 * g))
    eps = math.radians(23.439 - 0.0000004 * n)
    dec = math.asin(math.sin(eps) * math.sin(lam))
    ra = math.atan2(math.cos(eps) * math.sin(lam), math.cos(lam))
    gmst = math.radians((280.46061837 + 360.98564736629 * n) % 360)
    lon = (ra - gmst + math.pi) % (2 * math.pi) - math.pi
    return math.degrees(dec), math.degrees(lon)


def cos_zenith(t, lats_deg, lons_deg):
    """cos(solar zenith) on a lat (rows) x lon (cols) grid."""
    dec, slon = (math.radians(v) for v in subsolar(t))
    la = np.radians(np.asarray(lats_deg))[:, None]
    lo = np.radians(np.asarray(lons_deg))[None, :]
    return np.sin(la) * math.sin(dec) + np.cos(la) * math.cos(dec) * np.cos(lo - slon)
