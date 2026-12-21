"""Persistent control-page state under $TERRACRON_STATE: per-display settings,
named presets, and the site document (home, callsign, units, notifications).
Every write is atomic (temp file + rename); every document is validated here."""
import contextlib
import hashlib
import ipaddress
import json
import logging
import math
import os
import re
import shutil
import socket
import threading
import time
import urllib.parse
import zoneinfo
from functools import lru_cache
from pathlib import Path

from ..layer_ids import canon_keys, canon_sets

log = logging.getLogger("terracron")
DISPLAY_RE = re.compile(r"^[a-z0-9-]{1,32}$")
LAYER_ID_RE = re.compile(r"^(?:[a-z][a-z0-9-]{1,31}|[0-9]{1,6})$")   # a slug; or an old catalog number, translated on write and read
COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
CALLSIGN_RE = re.compile(r"^(?=.*[0-9])(?=.*[A-Z])[A-Z0-9]{1,4}(?:/?[A-Z0-9]{1,6}){0,2}$")
MAX_BODY = 64 * 1024
MAX_DISPLAYS = 64          # each display name is a file under settings/

# Seed presets (layer id -> opacity percent; sets: layer id -> the set shown). Three starters; like
# any preset they can be renamed, changed and deleted on the settings page.
DEFAULT_PRESETS = {
    "Storm watch": {"layers": {"precip-radar": 85, "lightning-flashes": 90, "nws-alerts": 90}},
    "Wind & sea": {"layers": {"wind-streamlines": 90, "wave-height": 80, "ocean-currents": 85}},
    "Air & fire": {"layers": {"air-quality-index": 70, "air-pollutants": 60, "fires-24h": 90}, "sets": {"air-pollutants": "pm2_5"}},
}
# The seed an install was given before the three starters: a presets file still equal to it was
# never edited, and is replaced by the starters; any other file is the owner's and is left alone.
OLD_SEED_PRESETS = {
    "Overview": {"layers": {"satellite-clouds": 90, "precip-radar": 80, "earthquakes": 90}},
    "Storm watch": {"layers": {"precip-radar": 85, "temperature": 60, "nws-alerts": 90}},
    "Ham": {"layers": {"muf-3000km": 70, "solar-terrestrial": 100, "ft8": 90, "wspr": 90, "dx-spots": 90, "pota": 100, "sota": 100}},
    "Weather": {"layers": {"satellite-clouds": 90, "precip-radar": 85, "temperature": 60}},
    "Aurora watch": {"layers": {"aurora-forecast": 85, "solar-terrestrial": 100}},
    "Sea surface": {"layers": {"sea-surface-temp": 85, "satellite-ir-bw": 60}},
}

DEFAULT_SITE = {
    "home": None,
    "callsign": "",
    "units": "us",
    "timezone": "",
    "publicUrl": "",           # the address phones use for this box (the menu's QR code); "" = not set
    "notify": {"radius_mi": 100, "nws": True, "quakes_min_mag": 4.5, "lightning": False},
}


class Invalid(ValueError):
    """Client sent a document that fails validation (HTTP 400)."""


class Conflict(Exception):
    """A conditional PUT was based on an older revision (HTTP 409): nothing was written.
    .doc / .rev are the document as stored now and its revision."""

    def __init__(self, doc, rev):
        super().__init__("changed elsewhere")
        self.doc, self.rev = doc, rev


NO_REV = "0"               # the revision of a document that was never saved


def _rev(mtime_ns, data):
    """A document's revision: its file's mtime (_write makes that strictly increase per file) and its
    bytes. Both live in the file, so a revision survives an engine restart, and a hand edit changes it."""
    return hashlib.sha256(b"%d:" % mtime_ns + data).hexdigest()[:20]


def rev_matches(if_match, rev):
    """True when an If-Match value (None = the client sent none) lets a write based on it through:
    absent, "*", or a list naming the current revision (quoted or bare, W/ tolerated)."""
    if if_match is None:
        return True
    for tag in if_match.split(","):
        tag = tag.strip()
        if tag == "*":
            return True
        if tag[:2] in ("W/", "w/"):
            tag = tag[2:]
        if tag.strip('"') == rev:
            return True
    return False


def _num(v, lo, hi, what):
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or not lo <= v <= hi:
        raise Invalid(f"{what} must be a number in {lo}..{hi}")
    return v


def _text(v, maxlen, what):
    if not isinstance(v, str) or len(v) > maxlen or any(ord(c) < 32 for c in v):
        raise Invalid(f"{what} must be a string of at most {maxlen} printable characters")
    return v


@lru_cache(maxsize=1)
def _zones():
    return frozenset(zoneinfo.available_timezones())


def _public_url(v):
    """"" or an absolute http(s) address with a host and no credentials, query or fragment: it becomes
    a link and a QR code that every phone on the network is invited to open."""
    _text(v, 200, "publicUrl")
    if v == "":
        return v
    bad = Invalid('publicUrl must be an http:// or https:// address like "http://clock.local/" '
                  "(no user:password, ? or #), or \"\" to clear it")
    try:
        u = urllib.parse.urlsplit(v)
        u.port                                          # raises on a port that is not a number in range
    except ValueError:
        raise bad from None
    if u.scheme not in ("http", "https") or not u.hostname or "@" in u.netloc or "?" in v or "#" in v or " " in v:
        raise bad
    return v


def lan_url():
    """http://<this host's first non-loopback IPv4>, or None. A UDP connect to TEST-NET-1 only asks the
    kernel which source address it would route from; no packet is sent."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 9))
            ip = s.getsockname()[0]
        a = ipaddress.IPv4Address(ip)
    except (OSError, ValueError):
        return None
    return None if a.is_loopback or a.is_unspecified else f"http://{a}"


def site_view(doc):
    """The site document as GET / PUT / SSE report it: plus the read-only lanUrl while publicUrl is empty."""
    out = json.loads(json.dumps(doc))
    if not out.get("publicUrl"):
        lan = lan_url()
        if lan:
            out["lanUrl"] = lan
    return out


# What a client outside the write allow-list gets while a write token is set (and it sends none): the
# shape of the site document, with everything that locates the owner blanked (home, callsign,
# timezone) or left out (lanUrl), and "reduced": true. Kept: what a guest display renders with.
GUEST_KEEP = ("units", "notify", "publicUrl")


def guest_view(doc):
    out = json.loads(json.dumps(DEFAULT_SITE))
    out.update({k: json.loads(json.dumps(doc[k])) for k in GUEST_KEEP if k in doc})
    out["reduced"] = True
    return out


def validate_site(doc):
    if not isinstance(doc, dict):
        raise Invalid("site must be a JSON object")
    if doc.get("reduced"):                                      # stored back, it would wipe home and callsign
        raise Invalid("this is the reduced site document a guest sees (reduced: true); load the full one to change the site")
    doc = {k: v for k, v in doc.items() if k != "lanUrl"}      # read-only: the page sends back what it read
    extra = set(doc) - set(DEFAULT_SITE)
    if extra:
        raise Invalid(f"unknown site fields: {', '.join(sorted(extra))}")
    out = json.loads(json.dumps(DEFAULT_SITE))
    home = doc.get("home")
    if home is not None:
        if not isinstance(home, dict) or set(home) - {"lat", "lon", "name", "color"}:
            raise Invalid("home must be {lat, lon, name, color?}")
        out["home"] = {"lat": _num(home.get("lat"), -90, 90, "home.lat"),
                       "lon": _num(home.get("lon"), -180, 180, "home.lon"),
                       "name": _text(home.get("name", ""), 100, "home.name")}
        if home.get("color") is not None:
            if not isinstance(home["color"], str) or not COLOR_RE.match(home["color"]):
                raise Invalid('home.color must be "#rrggbb"')
            out["home"]["color"] = home["color"].lower()
    call = doc.get("callsign", "")
    if call is None:
        call = ""
    call = _text(call, 15, "callsign").strip().upper()
    if call and not CALLSIGN_RE.match(call):
        raise Invalid("callsign must look like an amateur callsign (letters, digits, optional /suffix)")
    out["callsign"] = call
    units = doc.get("units", "us")
    if units not in ("us", "metric"):
        raise Invalid('units must be "us" or "metric"')
    out["units"] = units
    tz = doc.get("timezone") or ""
    if tz and (not isinstance(tz, str) or tz not in _zones()):
        raise Invalid('timezone must be an IANA zone name like "Europe/London", or "" for the browser\'s own zone')
    out["timezone"] = tz
    out["publicUrl"] = _public_url(doc.get("publicUrl", ""))
    n = doc.get("notify")
    if n is not None:
        if not isinstance(n, dict) or set(n) - set(DEFAULT_SITE["notify"]):
            raise Invalid("notify must be {radius_mi, nws, quakes_min_mag, lightning}")
        for k in ("nws", "lightning"):
            if k in n:
                if not isinstance(n[k], bool):
                    raise Invalid(f"notify.{k} must be true or false")
                out["notify"][k] = n[k]
        if "radius_mi" in n:
            out["notify"]["radius_mi"] = _num(n["radius_mi"], 0, 12500, "notify.radius_mi")
        if "quakes_min_mag" in n:
            out["notify"]["quakes_min_mag"] = _num(n["quakes_min_mag"], 0, 10, "notify.quakes_min_mag")
    return out


def validate_presets(doc):
    if not isinstance(doc, dict) or len(doc) > 100:
        raise Invalid("presets must be a JSON object of at most 100 presets")
    for name, p in doc.items():
        _text(name, 40, "preset name")
        if not name.strip():
            raise Invalid("preset name must not be empty")
        if not isinstance(p, dict) or set(p) - {"layers", "sets"} or not isinstance(p.get("layers"), dict):
            raise Invalid(f"preset {name!r} must be {{layers: {{id: opacity}}, sets?: {{id: name}}}}")
        for lid, op in p["layers"].items():
            if not LAYER_ID_RE.match(lid):
                raise Invalid(f"preset {name!r}: bad layer id {lid!r}")
            _num(op, 0, 100, f"preset {name!r} layer {lid} opacity")
        sets = p.get("sets")
        if sets is not None:
            if not isinstance(sets, dict):
                raise Invalid(f"preset {name!r}: sets must be {{id: name}}")
            for lid, sname in sets.items():
                if not LAYER_ID_RE.match(lid):
                    raise Invalid(f"preset {name!r}: bad layer id {lid!r} in sets")
                _text(sname, 64, f"preset {name!r} set name")
    return doc


# ---- a display's settings document
# One checker per key the settings page saves (web/schema.js DEFAULTS and the rows it
# builds), with the types and ranges the page itself offers. The page's own values always
# pass (tests.test_settings_validation runs schema.js's DEFAULTS through this); nothing the
# page cannot produce does: autocycleSec 0 would make every kiosk on a display switch maps
# continuously. Keys this list does not know (older pages, art-pack overlay keys) are kept
# when they are a plain number, bool or short text, at most MAX_EXTRA_KEYS of them.
MAX_EXTRA_KEYS = 20
KEY_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_.-]{0,39}$")


def _bool(what):
    def chk(v):
        if not isinstance(v, bool):
            raise Invalid(f"{what} must be true or false")
        return v
    return chk


def _rng(what, lo, hi):
    return lambda v: _num(v, lo, hi, what)


def _str(what, maxlen=64):
    return lambda v: _text(v, maxlen, what)


def _pick(what, *opts):
    def chk(v):
        if v not in opts:
            raise Invalid(f"{what} must be one of {', '.join(opts)}")
        return v
    return chk


def _color(what):
    def chk(v):
        if not isinstance(v, str) or not COLOR_RE.match(v):
            raise Invalid(f'{what} must be "#rrggbb"')
        return v
    return chk


def _scalar(what, maxlen=200):
    def chk(v):
        if isinstance(v, bool):
            return v
        if isinstance(v, (int, float)):
            return _num(v, -1e15, 1e15, what)
        return _text(v, maxlen, what)
    return chk


def _dict_of(what, key_chk, val_chk, limit):
    def chk(v):
        if not isinstance(v, dict) or len(v) > limit:
            raise Invalid(f"{what} must be an object of at most {limit} entries")
        for k, x in v.items():
            key_chk(k)
            val_chk(x)
        return v
    return chk


def _layers(v):
    def lid(k):
        if not LAYER_ID_RE.match(k):
            raise Invalid(f"layers: bad layer id {k!r}")
    return _dict_of("layers", lid, _rng("layer opacity", 0, 100), 500)(v)


def _layer_sets(v):
    def lid(k):
        if not LAYER_ID_RE.match(k):
            raise Invalid(f"layerSets: bad layer id {k!r}")

    def names(x):
        if isinstance(x, list):
            if len(x) > 64:
                raise Invalid("layerSets: at most 64 names per layer")
            for n in x:
                _text(n, 64, "layerSets name")
        else:
            _text(x, 64, "layerSets name")
    return _dict_of("layerSets", lid, names, 500)(v)


def _sats(v):
    fields = {"name": _bool("sats name"), "info": _bool("sats info"), "future": _bool("sats future"),
              "footprint": _bool("sats footprint"), "trail": _rng("sats trail", 0, 600)}

    def one(x):
        if not isinstance(x, dict) or set(x) - set(fields):
            raise Invalid("each satellite must be {name, info, future, footprint, trail}")
        for k, val in x.items():
            fields[k](val)
    return _dict_of("sats", _pick("satellite", "iss", "css", "hst", "fm", "linear"), one, 5)(v)


def _pins(v):
    if not isinstance(v, list) or len(v) > 200:
        raise Invalid("customPins must be a list of at most 200 pins")
    for p in v:
        if not isinstance(p, dict) or set(p) - {"label", "lat", "lon", "color"}:
            raise Invalid("a pin must be {label, lat, lon, color}")
        _text(p.get("label", ""), 100, "pin label")
        _num(p.get("lat"), -90, 90, "pin lat")
        _num(p.get("lon"), -180, 180, "pin lon")
        if p.get("color") is not None:
            _color("pin color")(p["color"])
    return v


def _base_parts(v):
    return _dict_of("baseParts", _str("baseParts key", 80),
                    _dict_of("baseParts entry", _str("part id", 64), _bool("part"), 64), 64)(v)


_STYLE_NAME = _str("style name", 64)
_STYLE_VAL = _scalar("style value", 200)


def _styles(v):
    return _dict_of("styles", _STYLE_NAME, _dict_of("style", _STYLE_NAME, _STYLE_VAL, 64), 400)(v)


_PCT = ("shipping", "aero", "pollution", "population", "lights", "dark")
SETTINGS_SPEC = {
    # map
    "set": _str("set"), "mode": _str("mode"), "zoom": _str("zoom"),
    "scroll": _pick("scroll", "classic", "fixed"), "center": _rng("center", -180, 180), "centerHome": _bool("centerHome"),
    "idlWhite": _bool("idlWhite"),
    "autocycle": _pick("autocycle", "off", "cycle", "zoom"), "autocycleSec": _rng("autocycleSec", 30, 300),
    # night side
    **{k: _rng(k, 0, 100) for k in _PCT},
    "line": _pick("line", "hard", "normal", "soft"),
    "twilight": _pick("twilight", "standard", "civil", "nautical", "astronomical", "all"),
    "greyline": _pick("greyline", "color", "neutral"),
    "blend": _pick("blend", "classic", "linear"),
    "lightsCurve": _pick("lightsCurve", "gentle", "classic"),
    "moon": _bool("moon"), "moonOpacity": _rng("moonOpacity", 0, 100), "moonFuzz": _rng("moonFuzz", 0, 100),
    "moonFill": _bool("moonFill"), "moonHue": _rng("moonHue", 0, 360),
    # display
    "displayMode": _pick("displayMode", "standard", "mechanical"),
    "sun": _bool("sun"), "analemma": _bool("analemma"), "gray": _bool("gray"), "slim": _bool("slim"),
    "zoneHighlight": _pick("zoneHighlight", "local", "utc", "both", "off"),
    "legends": _bool("legends"), "home": _bool("home"), "font": _pick("font", "gsflex", "gsans", "gscode", "system"),
    "baseParts": _base_parts,
    "nightMode": _pick("nightMode", "off", "auto", "manual"), "nightStrength": _rng("nightStrength", 0, 100),
    "callsign": _bool("callsign"), "callsignSize": _rng("callsignSize", 0, 10), "callsignColor": _color("callsignColor"),
    "pins": _bool("pins"),
    "callsignPos": _pick("callsignPos", "bc", "bl", "br", "tl", "tc", "tr"),
    "callsignX": _rng("callsignX", -1920, 1920), "callsignY": _rng("callsignY", -1080, 1080),
    "callsignSlashZero": _bool("callsignSlashZero"),
    "pipSize": _rng("pipSize", 0, 100), "pipCorner": _pick("pipCorner", "br", "bl", "tr", "tl"),
    "pipStream": _pick("pipStream", "hd", "live", "swap"), "pipPlayer": _pick("pipPlayer", "video", "frames"),
    # time
    "h24": _bool("h24"), "seconds": _bool("seconds"), "utc": _bool("utc"), "utc12": _bool("utc12"),
    "dateFmt": _pick("dateFmt", "long", "numeric", "iso", "day"), "clockPos": _pick("clockPos", "top", "middle", "bottom"),
    "timeMode": _pick("timeMode", "live", "manual", "fast"), "manualTime": _str("manualTime", 40),
    "fastHours": _rng("fastHours", 1, 48),
    # satellites, ham
    "sats": _sats, "hamCall": _str("hamCall", 15), "hamPaths": _bool("hamPaths"),
    "hamBands": _dict_of("hamBands", _str("band", 8), _bool("hamBands value"), 32),
    # layers
    "layers": _layers, "layerSets": _layer_sets,
    # profiles / system
    "profile": _str("profile", 40), "profileRotate": _rng("profileRotate", 0, 120), "dailyReload": _bool("dailyReload"),
    "reloadNonce": _rng("reloadNonce", 0, 1e15), "customPins": _pins, "styles": _styles,
    "activeLayers": _pick("activeLayers", "off", "corner"),
}


def validate_settings(doc):
    if not isinstance(doc, dict):
        raise Invalid("settings must be a JSON object")
    extra = 0
    for k, v in doc.items():
        chk = SETTINGS_SPEC.get(k)
        if chk is not None:
            chk(v)
            continue
        if not isinstance(k, str) or not KEY_RE.match(k):
            raise Invalid(f"unknown settings key {str(k)[:40]!r}")
        extra += 1
        if extra > MAX_EXTRA_KEYS:
            raise Invalid(f"at most {MAX_EXTRA_KEYS} settings keys the page does not know")
        _scalar(f"settings key {k}")(v)
    return doc


def canon_settings(doc):
    """A settings document with legacy numeric layer ids (layers, layerSets) turned into slugs."""
    if isinstance(doc, dict):
        doc = dict(doc)
        for k in ("layers", "layerSets"):
            if isinstance(doc.get(k), dict):
                doc[k] = canon_keys(doc[k])
        if isinstance(doc.get("layerSets"), dict):
            doc["layerSets"] = canon_sets(doc["layerSets"])
    return doc


def canon_presets(doc):
    """The same for presets ({name: {layers, sets?}})."""
    if not isinstance(doc, dict):
        return doc
    out = {}
    for name, p in doc.items():
        if isinstance(p, dict):
            p = dict(p)
            for k in ("layers", "sets"):
                if isinstance(p.get(k), dict):
                    p[k] = canon_keys(p[k])
            if isinstance(p.get("sets"), dict):
                p["sets"] = canon_sets(p["sets"])
        out[name] = p
    return out


class State:
    def __init__(self, root):
        self.root = Path(root)
        (self.root / "settings").mkdir(parents=True, exist_ok=True)
        self.lock = threading.Lock()
        if not (self.root / "presets.json").exists() or self._read(self.root / "presets.json", None) == OLD_SEED_PRESETS:
            self._write(self.root / "presets.json", DEFAULT_PRESETS)
        self._site = self._load_site()

    def _load_site(self):
        """site.json as validated; a file that fails is copied to site.json.bad (one name, overwritten, so
        it never accumulates) and logged, and the fields that pass on their own are kept: the next save
        must not turn a bad file into an empty home and callsign."""
        path = self.root / "site.json"
        doc = self._read(path, None)
        if doc is None and not path.exists():
            return json.loads(json.dumps(DEFAULT_SITE))
        try:
            if doc is None:
                raise Invalid("not a JSON document")
            return validate_site(doc)
        except Invalid as ex:
            log.error("%s is not valid (%s): kept as %s.bad, using the fields that pass", path, ex, path.name)
            with contextlib.suppress(OSError):
                shutil.copyfile(path, path.with_name(path.name + ".bad"))
        out = json.loads(json.dumps(DEFAULT_SITE))
        for k, v in (doc.items() if isinstance(doc, dict) else ()):
            try:
                out[k] = validate_site({k: v})[k]
            except (Invalid, KeyError):
                pass
        return out

    @staticmethod
    def _read(path, default):
        try:
            return json.loads(path.read_text())
        except (OSError, ValueError):
            return default

    @staticmethod
    def _read_rev(path, default):
        """(document, revision) read from one open file, so the two always belong together."""
        try:
            with open(path, "rb") as f:
                mt, data = os.fstat(f.fileno()).st_mtime_ns, f.read()
        except OSError:
            return default, NO_REV
        try:
            return json.loads(data), _rev(mt, data)
        except ValueError:
            return default, _rev(mt, data)

    @staticmethod
    def _write(path, obj):
        """Atomic replace; returns the new revision. The new file's mtime is set past the old one's,
        so two writes in the same clock tick (or with the clock stepped back) still differ."""
        data = json.dumps(obj, indent=1, ensure_ascii=False).encode()
        tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        try:
            prev = path.stat().st_mtime_ns
        except OSError:
            prev = 0
        with open(tmp, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, 0o644)
        t = max(time.time_ns(), prev + 1000)              # 1 us: survives a filesystem that keeps only microseconds
        os.utime(tmp, ns=(t, t))
        os.replace(tmp, path)
        return _rev(path.stat().st_mtime_ns, data)

    def _check(self, path, if_match, view):
        """Under self.lock: raise Conflict unless if_match allows writing over what path holds now."""
        if if_match is None:
            return
        cur, rev = self._read_rev(path, None)
        if not rev_matches(if_match, rev):
            raise Conflict(view(cur), rev)

    def _settings_path(self, display):
        if not DISPLAY_RE.match(display or ""):          # never join unvalidated input into a path
            raise Invalid("display name must match ^[a-z0-9-]{1,32}$")
        return self.root / "settings" / f"{display}.json"

    def list_displays(self):
        """Names of the displays that have saved settings."""
        return sorted(p.stem for p in (self.root / "settings").glob("*.json") if DISPLAY_RE.match(p.stem))

    # get_* / put_* answer the document; with rev=True, (document, revision). put_* with if_match
    # (an If-Match header value) raise Conflict instead of writing over a newer revision.
    def get_settings(self, display, rev=False):
        doc, r = self._read_rev(self._settings_path(display), {})
        doc = canon_settings(doc if isinstance(doc, dict) else {})
        return (doc, r) if rev else doc

    def put_settings(self, display, doc, if_match=None, rev=False):
        path = self._settings_path(display)
        doc = canon_settings(validate_settings(doc))
        with self.lock:
            self._check(path, if_match, lambda d: canon_settings(d if isinstance(d, dict) else {}))
            if not path.exists() and len(self.list_displays()) >= MAX_DISPLAYS:
                raise Invalid(f"at most {MAX_DISPLAYS} displays can have saved settings")
            r = self._write(path, doc)
        return (doc, r) if rev else doc

    def get_presets(self, rev=False):
        doc, r = self._read_rev(self.root / "presets.json", DEFAULT_PRESETS)
        doc = canon_presets(doc)
        return (doc, r) if rev else doc

    def put_presets(self, doc, if_match=None, rev=False):
        doc = canon_presets(validate_presets(doc))
        with self.lock:
            self._check(self.root / "presets.json", if_match, lambda d: canon_presets(d if d is not None else DEFAULT_PRESETS))
            r = self._write(self.root / "presets.json", doc)
        return (doc, r) if rev else doc

    def get_site(self, rev=False):
        with self.lock:
            doc = json.loads(json.dumps(self._site))
            return (doc, self._read_rev(self.root / "site.json", None)[1]) if rev else doc

    def put_site(self, doc, if_match=None, rev=False):
        doc = validate_site(doc)
        with self.lock:
            self._check(self.root / "site.json", if_match, lambda d: json.loads(json.dumps(self._site)))
            r = self._write(self.root / "site.json", doc)
            self._site = doc
        doc = json.loads(json.dumps(doc))
        return (doc, r) if rev else doc

    def callsign(self):
        with self.lock:
            return self._site.get("callsign") or ""
