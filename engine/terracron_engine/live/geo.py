"""Locations for live items: Maidenhead locators, ham bands, callsign prefixes
(cty.dat from country-files.com), great-circle miles, polygon simplification."""
import math
import re
import time
import urllib.request

from .. import net

CTY_URL = "https://www.country-files.com/cty/cty.dat"
CTY_MAX_AGE = 7 * 86400

# (band, low kHz, high kHz)
BANDS = [("2200m", 135.7, 137.8), ("630m", 472, 479), ("160m", 1800, 2000), ("80m", 3500, 4000),
         ("60m", 5250, 5450), ("40m", 7000, 7300), ("30m", 10100, 10150), ("20m", 14000, 14350),
         ("17m", 18068, 18168), ("15m", 21000, 21450), ("12m", 24890, 24990), ("10m", 28000, 29700),
         ("6m", 50000, 54000), ("4m", 70000, 71000), ("2m", 144000, 148000), ("1.25m", 222000, 225000),
         ("70cm", 420000, 450000), ("23cm", 1240000, 1300000)]

LOCATOR_RE = re.compile(r"^[A-R]{2}(?:[0-9]{2}(?:[A-X]{2}(?:[0-9]{2}(?:[A-X]{2})?)?)?)?$", re.I)
# SSIDs / skimmer marks ("-#", "-1") and portable suffixes that do not change the entity
SSID_RE = re.compile(r"(?:-[#0-9]{1,3})+$")
SUFFIXES = {"P", "M", "MM", "AM", "QRP", "A", "B", "LH", "R", "T", "J", "E"}
# US call districts -> rough centroid of the district's states (lat, lon)
US_DISTRICTS = {"0": (41.5, -97.5), "1": (43.0, -71.5), "2": (41.8, -74.5), "3": (40.2, -77.0),
                "4": (33.5, -83.5), "5": (32.5, -96.0), "6": (36.8, -119.5), "7": (42.5, -114.5),
                "8": (41.0, -83.0), "9": (41.5, -88.5)}
# Canadian VA/VE call areas -> province centroid
CA_DISTRICTS = {"1": (45.0, -63.0), "2": (47.0, -71.5), "3": (44.5, -79.5), "4": (50.0, -97.5),
                "5": (52.0, -106.0), "6": (53.0, -114.0), "7": (49.8, -123.0), "8": (62.5, -114.4),
                "9": (46.2, -66.5)}


def band_for_khz(khz):
    if khz is None:
        return None
    for name, lo, hi in BANDS:
        if lo <= khz <= hi:
            return name
    return None


def locator_to_latlon(loc):
    """Centre of a 2/4/6/8/10-character Maidenhead locator, or None."""
    if not loc or not LOCATOR_RE.match(loc.strip()):
        return None
    loc = loc.strip().upper()
    lon, lat = -180.0, -90.0
    lon += (ord(loc[0]) - 65) * 20
    lat += (ord(loc[1]) - 65) * 10
    w, h = 20.0, 10.0
    if len(loc) >= 4:
        lon += int(loc[2]) * 2
        lat += int(loc[3])
        w, h = 2.0, 1.0
    if len(loc) >= 6:
        lon += (ord(loc[4]) - 65) * (5 / 60)
        lat += (ord(loc[5]) - 65) * (2.5 / 60)
        w, h = 5 / 60, 2.5 / 60
    if len(loc) >= 8:
        lon += int(loc[6]) * (0.5 / 60)
        lat += int(loc[7]) * (0.25 / 60)
        w, h = 0.5 / 60, 0.25 / 60
    if len(loc) >= 10:
        lon += (ord(loc[8]) - 65) * (0.5 / 60 / 24)
        lat += (ord(loc[9]) - 65) * (0.25 / 60 / 24)
        w, h = 0.5 / 60 / 24, 0.25 / 60 / 24
    return round(lat + h / 2, 4), round(lon + w / 2, 4)


def miles(lat1, lon1, lat2, lon2):
    if None in (lat1, lon1, lat2, lon2):
        return None
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return round(3958.8 * 2 * math.asin(min(1.0, math.sqrt(a))))


# ---------------------------------------------------------------- cty.dat

_MOD_RE = re.compile(r"\(\d+\)|\[\d+\]|\{[A-Z]{2}\}|~[-0-9.]+~")
_LL_RE = re.compile(r"<([-0-9.]+)/([-0-9.]+)>")


class Cty:
    """Callsign -> (country, lat, lon) by longest prefix match on cty.dat.
    cty.dat longitudes are positive WEST; they are flipped here."""

    def __init__(self, text=""):
        self.prefixes, self.exact = {}, {}
        self.loaded = 0.0
        if text:
            self.parse(text)

    def parse(self, text):
        prefixes, exact = {}, {}
        for rec in text.split(";"):
            rec = rec.strip()
            if not rec:
                continue
            head, _, aliases = rec.partition("\n")
            f = [x.strip() for x in head.split(":")]
            if len(f) < 8:
                continue
            try:
                name, lat, lon = f[0], float(f[4]), -float(f[5])
            except ValueError:
                continue
            ent = (name, lat, lon, False)
            for tok in aliases.replace("\n", "").split(","):
                tok = tok.strip()
                if not tok:
                    continue
                m = _LL_RE.search(tok)
                val = (name, float(m.group(1)), -float(m.group(2)), True) if m else ent
                tok = _MOD_RE.sub("", _LL_RE.sub("", tok))
                if tok.startswith("="):
                    exact[tok[1:]] = val
                else:
                    prefixes[tok] = val
        if not prefixes:
            raise ValueError("cty.dat parse produced no prefixes")
        self.prefixes, self.exact, self.loaded = prefixes, exact, time.time()

    def _longest(self, s):
        for i in range(len(s), 0, -1):
            v = self.prefixes.get(s[:i])
            if v:
                return v
        return None

    def lookup(self, call):
        """(country, lat, lon) or None. Handles SSIDs, /P-style suffixes and
        prefix/CALL or CALL/prefix portable forms; US and Canadian calls are
        placed at their call area unless cty.dat gives the call its own spot."""
        if not call or not self.prefixes:
            return None
        c = SSID_RE.sub("", call.strip().upper())
        parts = [p for p in c.split("/") if p]
        if not parts:
            return None
        v = self.exact.get(c)
        bi = max(range(len(parts)), key=lambda i: len(parts[i]))
        base = parts[bi]
        others = [p for i, p in enumerate(parts) if i != bi and p not in SUFFIXES and not p.isdigit()]
        if v is None and others:            # KH6/W1ABC, W1ABC/VE3, CX/N7JI: the short part is the prefix
            v = self._longest(min(others, key=len))
            if v:
                return v[:3]
        if v is None:
            v = self.exact.get(base) or self._longest(base)
        if not v:
            return None
        if not v[3] and v[0] in ("United States", "Canada"):     # refine to the call area
            m = re.search(r"\d", base)
            digit = next((p for p in parts if p.isdigit()), m.group(0) if m else None)
            table = US_DISTRICTS if v[0] == "United States" else (CA_DISTRICTS if base[:2] in ("VA", "VE") else {})
            if digit in table:
                return (v[0],) + table[digit]
        return v[:3]


def load_cty(cache_dir, cty=None, fetch=True):
    """Return a Cty loaded from the weekly-refreshed cache (downloaded when missing
    or older than a week; a stale copy is used if the download fails)."""
    cty = cty or Cty()
    path = cache_dir / "cty.dat"
    fresh = path.exists() and time.time() - path.stat().st_mtime < CTY_MAX_AGE
    if fetch and not fresh:
        try:
            req = urllib.request.Request(CTY_URL, headers={"User-Agent": net.user_agent()})
            with urllib.request.urlopen(req, timeout=60) as r:
                data = r.read(2_000_000)
            Cty(data.decode("latin-1"))                 # validate before replacing the cache
            cache_dir.mkdir(parents=True, exist_ok=True)
            tmp = path.with_name(".cty.dat.tmp")
            tmp.write_bytes(data)
            tmp.replace(path)
        except Exception:
            if not path.exists():
                raise
    if path.exists() and (not cty.prefixes or path.stat().st_mtime > cty.loaded):
        cty.parse(path.read_text(encoding="latin-1"))
    return cty


# ---------------------------------------------------------------- polygons

def _dp(pts, tol):
    """Douglas-Peucker on [[lon, lat], ...] (iterative)."""
    if len(pts) < 3:
        return pts
    keep = [False] * len(pts)
    keep[0] = keep[-1] = True
    stack = [(0, len(pts) - 1)]
    while stack:
        a, b = stack.pop()
        ax, ay = pts[a]
        bx, by = pts[b]
        dx, dy = bx - ax, by - ay
        norm = math.hypot(dx, dy)
        best, idx = -1.0, None
        for i in range(a + 1, b):
            px, py = pts[i]
            d = (abs(dy * px - dx * py + bx * ay - by * ax) / norm) if norm else math.hypot(px - ax, py - ay)
            if d > best:
                best, idx = d, i
        if idx is not None and best > tol:
            keep[idx] = True
            stack.append((a, idx))
            stack.append((idx, b))
    return [p for p, k in zip(pts, keep) if k]


def simplify_rings(rings, tol=0.01, max_points=600):
    """Simplify outer rings ([[lon, lat], ...]); raise the tolerance until the
    total point count fits max_points. Rings that collapse are dropped."""
    thin = []
    for r in rings:                         # very long rings: keep every k-th point first (DP is O(n^2) worst case)
        k = len(r) // 4000 + 1
        thin.append(r[::k] + ([r[-1]] if k > 1 and (len(r) - 1) % k else []))
    while True:
        out = []
        for r in thin:
            s = _dp([[round(x, 3), round(y, 3)] for x, y in r], tol)
            if len(s) >= 4:
                out.append(s)
        if sum(len(r) for r in out) <= max_points or tol > 1.0:
            return out
        tol *= 2


def geometry_rings(geom):
    """Outer rings of a GeoJSON Polygon / MultiPolygon (holes dropped)."""
    if not geom:
        return []
    if geom.get("type") == "Polygon":
        return [geom["coordinates"][0]] if geom.get("coordinates") else []
    if geom.get("type") == "MultiPolygon":
        return [p[0] for p in geom.get("coordinates") or [] if p]
    if geom.get("type") == "GeometryCollection":
        return [r for g in geom.get("geometries") or [] for r in geometry_rings(g)]
    return []


def rings_centroid(rings):
    """Area-weighted centroid (lat, lon) of rings; vertex mean if degenerate."""
    ax = ay = aa = 0.0
    n = sx = sy = 0
    for r in rings:
        for (x0, y0), (x1, y1) in zip(r, r[1:] + r[:1]):
            c = x0 * y1 - x1 * y0
            aa += c
            ax += (x0 + x1) * c
            ay += (y0 + y1) * c
        for x, y in r:
            sx += x
            sy += y
            n += 1
    if not n:
        return None
    if abs(aa) < 1e-9:
        return round(sy / n, 4), round(sx / n, 4)
    return round(ay / (3 * aa), 4), round(ax / (3 * aa), 4)
