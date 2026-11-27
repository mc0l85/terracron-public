"""Orbiting spacecraft: current two-line element sets from CelesTrak GP; the
browser propagates them itself (SGP4), so the engine only delivers fresh sets.

CelesTrak asks for at most one download per data set every 2 hours and blocks
IPs that repeat failing requests. So every data set is cached on disk and
re-fetched only when the copy is REFRESH_S old, and the earliest time of the
next request is stamped on disk BEFORE each request: MIN_TRY_S after an
ordinary failure, GONE_S after a 403/404 (CelesTrak: those do not change on
repeat). A failed refresh keeps serving the cached sets.

data_time = element-set epoch of the newest entry (TLEs trail real time by
hours; the layers' latency allows for that).
"""
import threading
import time
from calendar import timegm

from .. import net
from ..layer import JSONAsset, Layer, Unchanged, Update, cache_dir, load_cached, write_atomic
from ._space_amsat import SETS as AMSAT_SETS

GP = "https://celestrak.org/NORAD/elements/gp.php"
REFRESH_S = 6 * 3600          # CelesTrak's GP data itself only changes 2-3 times a day per object
MIN_TRY_S = 2 * 3600 + 600    # never two requests for one data set inside CelesTrak's 2 h window
GONE_S = 86400
_lock = threading.Lock()


def _checksum_ok(line):
    s = sum(int(c) if c.isdigit() else (1 if c == "-" else 0) for c in line[:68])
    return len(line) == 69 and line[68].isdigit() and s % 10 == int(line[68])


def tle_epoch(line1):
    """Unix time of a TLE's epoch (line 1 cols 19-32: YYDDD.DDDDDDDD)."""
    yy, doy = int(line1[18:20]), float(line1[20:32])
    year = 2000 + yy if yy < 57 else 1900 + yy
    return timegm((year, 1, 1, 0, 0, 0)) + (doy - 1) * 86400


def parse_tle(text):
    """{norad: {"name", "norad", "line1", "line2", "epoch"}} from 3-line TLE text; bad sets skipped."""
    lines = [l.rstrip() for l in text.splitlines() if l.strip()]
    out = {}
    for i in range(len(lines) - 2):
        name, l1, l2 = lines[i], lines[i + 1], lines[i + 2]
        if not (l1.startswith("1 ") and l2.startswith("2 ") and l1[2:7] == l2[2:7]):
            continue
        if not (_checksum_ok(l1) and _checksum_ok(l2)):
            continue
        norad = int(l1[2:7])
        out[norad] = {"name": name.strip(), "norad": norad, "line1": l1, "line2": l2, "epoch": tle_epoch(l1)}
    return out


def _read_tle(p):
    sets = parse_tle(p.read_text())
    if not sets:
        raise ValueError("no element sets")
    return sets


def dataset(query):
    """Parsed TLEs of one GP data set ("GROUP=STATIONS", "CATNR=20580") and a problem string or None."""
    d = cache_dir("celestrak")
    slug = query.replace("=", "_").lower()
    path, stamp = d / f"{slug}.tle", d / f"{slug}.next_try"
    with _lock:
        now = time.time()
        load_cached(path, _read_tle)                     # a zero-length / damaged copy is dropped: fetch again
        age = now - path.stat().st_mtime if path.exists() else float("inf")
        try:
            next_try = float(stamp.read_text())
        except (OSError, ValueError):
            next_try = 0.0
        problem = None
        if age >= REFRESH_S and now >= next_try:
            write_atomic(stamp, str(now + MIN_TRY_S))
            try:
                text = net.get(f"{GP}?{query}&FORMAT=TLE", timeout=60, max_bytes=net.SMALL).decode("utf-8", "replace")
                if not parse_tle(text):
                    raise RuntimeError(f"no element sets in reply: {text.strip()[:120]!r}")
                write_atomic(path, text)
            except Exception as ex:
                if "HTTP 403" in str(ex) or "HTTP 404" in str(ex):
                    write_atomic(stamp, str(now + GONE_S))
                problem = f"CelesTrak {query}: {ex}"
        elif age >= REFRESH_S:
            problem = f"CelesTrak {query}: next try {time.strftime('%H:%MZ', time.gmtime(next_try))}"
        if not path.exists():
            raise RuntimeError(problem or f"CelesTrak {query}: no cached data")
        return parse_tle(path.read_text()), problem


def _collect(wanted, groups):
    """wanted: [(norad, display name)]; groups: GP data sets expected to hold them.
    Anything the groups lack is fetched on its own by catalog number.
    Returns (entries, problems)."""
    have, problems = {}, []

    def use(query):
        try:
            sets, p = dataset(query)
            have.update(sets)
            if p:
                problems.append(p)
        except Exception as ex:
            problems.append(str(ex))
    for q in groups:
        use(q)
    for norad, _ in wanted:
        if norad not in have:
            use(f"CATNR={norad}")
    out = []
    for norad, name in wanted:
        e = have.get(norad)
        if e:
            out.append({"name": name, "norad": norad, "line1": e["line1"], "line2": e["line2"],
                        "epoch": round(e["epoch"])})
        else:
            problems.append(f"no element set for {name} ({norad})")
    return out, problems


def _note(entries):
    newest = max(e["epoch"] for e in entries)
    return f"{len(entries)} element sets, newest epoch {time.strftime('%Y-%m-%d %H:%MZ', time.gmtime(newest))}"


def _single(norad, name, groups):
    def run(state):
        entries, problems = _collect([(norad, name)], groups)
        if not entries:
            raise RuntimeError("; ".join(problems))
        key = (entries[0]["line1"], tuple(problems))         # a changed problem list is a change to publish
        if state.get("key") == key:
            raise Unchanged(key)
        state["key"] = key
        return Update(entries[0]["epoch"], extra={"tle": JSONAsset(entries)}, note=_note(entries), problems=problems)
    return run


def amsat(state):
    wanted = {name: [(n, label) for label, n, _ in sats] for name, (_, sats) in AMSAT_SETS.items()}
    info = {n: freq for _, sats in AMSAT_SETS.values() for _, n, freq in sats}
    entries, problems = _collect([w for ws in wanted.values() for w in ws], ["GROUP=AMATEUR"])
    if not entries:
        raise RuntimeError("; ".join(problems))
    got = {(e["norad"], e["name"]): e for e in entries}
    tle_sets, sets = {}, {}
    for name, (label, _) in AMSAT_SETS.items():
        lst = [dict(got[w], info=info[w[0]]) for w in wanted[name] if w in got]
        tle_sets[name] = JSONAsset(lst)
        sets[name] = {"label": f"{label} ({len(lst)})", "points": None}
    key = (tuple(sorted(e["line1"] for e in entries)), tuple(problems))
    if state.get("key") == key:
        raise Unchanged(len(key[0]))
    state["key"] = key
    return Update(max(e["epoch"] for e in entries), sets=sets, extra={"tle_sets": tle_sets},
                  note=_note(entries), problems=problems)


def _orbit(color, icon):
    return {"feature": "orbit", "color": color, "icon": icon, "trail_min": 90, "footprint": True}


# Budgets (age of the newest element-set epoch after which a layer is overdue) come from the live manifest's
# 17-day soak, which kept the oldest each layer's data got: ISS 37.7 h, CSS 44.9 h, Hubble 60.4 h,
# amateur satellites 33.9 h (soak worst-ratio x the budget then in force). Each budget below is that worst
# case plus 25 %, rounded up to a whole hour, so a repeat of the worst case reads ok and only something
# clearly worse reads late. Where the time goes (reference-server engine journal 2026-10-06..11, 4.5 days): CelesTrak
# publishes a new epoch every 2-20 h (ISS and Hubble up to 20-24 h apart, CSS 17 h, the 24 amateur
# satellites' newest 13 h), a new epoch reaches the engine 4-17 h after its epoch time, and our own REFRESH_S
# (6 h) hold-back adds up to 6 h more. The schedule is unchanged: CelesTrak asks for one fetch per data set
# per 2 h at most. "latency" below therefore carries the epoch gaps + publication lag + hold-back, not just
# the lag.
LAYERS = [
    Layer("iss-orbit", "ISS orbit track", "Orbits", 43200, "CelesTrak", order=82, opacity=1.0, check=1800, latency=24 * 3600,
          retry=1800, run=_single(25544, "ISS", ["GROUP=STATIONS"]), config=_orbit("#ffff00", "iss")),       # 48 h
    Layer("hubble-orbit", "Hubble telescope orbit track", "Orbits", 86400, "CelesTrak", order=81, opacity=1.0, check=1800,
          latency=28 * 3600, retry=1800, run=_single(20580, "HST", []), config=_orbit("#00ff22", "hst")),      # 76 h
    Layer("css-orbit", "Chinese space station orbit track", "Orbits", 43200, "CelesTrak", order=80, opacity=1.0, check=1800,
          latency=33 * 3600, retry=1800, run=_single(48274, "CSS (Tianhe)", ["GROUP=STATIONS"]),
          config=_orbit("#ff00ff", "css")),                                                                    # 57 h
    # data_time is the newest element-set epoch of the 24 satellites: bursts about every 8 h (typical),
    # 13 h longest gap; budget 2 x 8 + 27 = 43 h against a measured worst of 33.9 h.
    Layer("amateur-satellites", "Amateur satellites", "Orbits", 8 * 3600, "CelesTrak; AMSAT", order=83, opacity=1.0, check=1800,
          latency=27 * 3600, retry=1800, run=amsat, set_mode="many",
          config={"feature": "orbit", "colors": {"fm": "#ff3333", "linear": "#41a8f2"}, "trail_min": 10,
                  "footprint": True}),
]
