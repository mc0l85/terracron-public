"""Value -> RGBA colour ramps, shared by the rasters and their legends."""
import numpy as np


def _rgba(hexstr):
    h = hexstr.lstrip("#")
    if len(h) == 6:
        h += "ff"
    return [int(h[i:i + 2], 16) for i in (0, 2, 4, 6)]


def apply(values, stops, alpha=None):
    """Map a float array through [(value, "#rrggbb[aa]"), ...] stops.

    NaN -> fully transparent. `alpha` (0..1) scales the ramp's alpha."""
    vals = np.array([s[0] for s in stops], dtype=float)
    cols = np.array([_rgba(s[1]) for s in stops], dtype=float)
    v = np.asarray(values, dtype=np.float32)
    out = np.empty(v.shape + (4,), dtype=np.uint8)
    nan = np.isnan(v)
    vv = np.where(nan, vals[0], v)
    for c in range(4):
        out[..., c] = np.interp(vv, vals, cols[:, c]).astype(np.uint8)
    if alpha is not None:
        out[..., 3] = (out[..., 3] * alpha).astype(np.uint8)
    out[nan, 3] = 0
    return out


def legend(title, unit, stops, ticks=None, position="left", note=None):
    """Legend block for the manifest; the client draws it from the same stops."""
    lg = {"kind": "gradient", "title": title, "unit": unit, "position": position,
          "stops": [[float(v), c] for v, c in stops]}
    if ticks is not None:
        lg["ticks"] = ticks
    if note:
        lg["note"] = note
    return lg
