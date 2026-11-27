"""Small GIS helpers shared by the Hazards layers: a zipped-shapefile reader
(.shp + .dbf, points / lines / polygons, XY only) and an even-odd polygon
rasteriser into the map grid. Stdlib + numpy + PIL, no GDAL."""
import io
import struct
import zipfile

import numpy as np
from PIL import Image, ImageDraw

from .. import proj


def read_dbf(data, encoding="latin-1"):
    """dBase III table -> list of dicts (numbers parsed, strings stripped)."""
    n, hlen, rlen = struct.unpack("<IHH", data[4:12])
    fields, off = [], 32
    while data[off] != 0x0D:
        name = data[off:off + 11].split(b"\0")[0].decode("ascii")
        fields.append((name, chr(data[off + 11]), data[off + 16]))
        off += 32
    rows = []
    for i in range(n):
        rec = data[hlen + i * rlen: hlen + (i + 1) * rlen]
        if not rec or rec[0:1] == b"*":
            continue
        pos, row = 1, {}
        for name, typ, flen in fields:
            raw = rec[pos:pos + flen].decode(encoding, "replace").strip()
            pos += flen
            if typ in "NF":
                try:
                    row[name] = float(raw) if raw else None
                except ValueError:
                    row[name] = None
            else:
                row[name] = raw
        rows.append(row)
    return rows


def read_shp(data):
    """Shapefile geometries: one list of parts (N x 2 float arrays of lon, lat)
    per record; [] for a null shape. Z/M values are ignored."""
    out, off = [], 100
    while off + 8 <= len(data):
        clen = struct.unpack(">i", data[off + 4:off + 8])[0] * 2
        rec = data[off + 8:off + 8 + clen]
        off += 8 + clen
        st = struct.unpack("<i", rec[:4])[0]
        if st == 0:
            out.append([])
        elif st in (1, 11, 21):
            out.append([np.array([struct.unpack("<2d", rec[4:20])])])
        elif st in (8, 18, 28):
            npts = struct.unpack("<i", rec[36:40])[0]
            out.append([np.frombuffer(rec, "<f8", npts * 2, 40).reshape(-1, 2)])
        elif st in (3, 5, 13, 15, 23, 25):
            nparts, npts = struct.unpack("<2i", rec[36:44])
            starts = list(struct.unpack(f"<{nparts}i", rec[44:44 + 4 * nparts])) + [npts]
            pts = np.frombuffer(rec, "<f8", npts * 2, 44 + 4 * nparts).reshape(-1, 2)
            out.append([pts[a:b] for a, b in zip(starts[:-1], starts[1:]) if b > a])
        else:
            raise ValueError(f"shape type {st} not supported")
    return out


def read_zip(blob):
    """All shapefiles in a zip -> {stem: [(attributes, parts), ...]}."""
    z = zipfile.ZipFile(io.BytesIO(blob))
    names = {n.lower(): n for n in z.namelist()}
    layers = {}
    for low, name in names.items():
        if not low.endswith(".shp"):
            continue
        stem = low[:-4]
        geoms = read_shp(z.read(name))
        enc = "latin-1"
        if stem + ".cpg" in names:
            enc = z.read(names[stem + ".cpg"]).decode("ascii", "replace").strip() or enc
            enc = {"65001": "utf-8"}.get(enc, enc)
        attrs = read_dbf(z.read(names[stem + ".dbf"]), enc) if stem + ".dbf" in names else [{}] * len(geoms)
        layers[stem.rsplit("/", 1)[-1]] = list(zip(attrs, geoms))
    return layers


def find(layers, suffix):
    """The one layer whose name ends with `suffix` (e.g. "_pts"), else []."""
    for k, v in layers.items():
        if k.endswith(suffix):
            return v
    return []


def _ring_xy(ring):
    """Map-grid pixel x, y for a lon/lat ring, unwrapped across the antimeridian
    (x may then run past W; the caller also draws a copy shifted by -W)."""
    lon, lat = np.asarray(ring, dtype=float).T
    x, y = proj.lonlat_to_xy(lon, lat)
    if x.max() - x.min() > proj.W / 2:
        x = np.where(x < proj.W / 2, x + proj.W, x)
    return x, y


def fill_rings(mask, rings):
    """XOR every ring into the boolean map-grid `mask` (even-odd rule, so
    holes come out right whatever the ring order or winding)."""
    H, W = mask.shape
    for ring in rings:
        if len(ring) < 3:
            continue
        x, y = _ring_xy(ring)
        for shift in (0, -W) if x.max() >= W else (0,):
            xs = x + shift
            x0, x1 = int(max(0, np.floor(xs.min()))), int(min(W, np.ceil(xs.max()) + 1))
            y0, y1 = int(max(0, np.floor(y.min()))), int(min(H, np.ceil(y.max()) + 1))
            if x1 <= x0 or y1 <= y0:
                continue
            sub = Image.new("1", (x1 - x0, y1 - y0), 0)
            ImageDraw.Draw(sub).polygon(list(zip(xs - x0, y - y0)), fill=1)
            mask[y0:y1, x0:x1] ^= np.asarray(sub, dtype=bool)


def outline_rings(draw, rings, fill, width=1):
    """Stroke ring outlines onto an ImageDraw (antimeridian-safe)."""
    for ring in rings:
        if len(ring) < 2:
            continue
        x, y = _ring_xy(ring)
        for shift in (0, -proj.W) if x.max() >= proj.W else (0,):
            draw.line(list(zip(x + shift, y)) + [(x[0] + shift, y[0])], fill=fill, width=width)


def xy_to_lonlat(x, y):
    """Inverse of proj.lonlat_to_xy."""
    x, y = np.asarray(x, dtype=float), np.asarray(y, dtype=float)
    lon = x / proj.W * 360.0 - 180.0
    v = proj.V_TOP + y / proj.H * proj.V_SPAN
    lat = np.degrees(np.arctan(np.sinh(np.pi * (1 - 2 * v))))
    return lon, lat


def hex_rgba(h, alpha=None):
    h = h.lstrip("#")
    c = [int(h[i:i + 2], 16) for i in (0, 2, 4)]
    a = int(h[6:8], 16) if len(h) == 8 else 255
    return tuple(c) + (a if alpha is None else alpha,)
