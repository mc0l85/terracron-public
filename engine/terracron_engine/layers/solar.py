"""Solar-terrestrial panel from NOAA SWPC: solar flux, sunspots, A/K indices,
X-ray class, protons, solar wind, NOAA R/S/G scales, and the OVATION aurora
forecast images (north + south)."""
from datetime import datetime, timezone

from .. import net
from ..layer import Layer, Update

SWPC = "https://services.swpc.noaa.gov"


def _t(s):
    s = s.rstrip("Z")
    return datetime.fromisoformat(s).replace(tzinfo=timezone.utc).timestamp()


def xray_class(flux):
    for letter, base in (("X", 1e-4), ("M", 1e-5), ("C", 1e-6), ("B", 1e-7), ("A", 1e-8)):
        if flux >= base:
            return f"{letter}{flux / base:.1f}"
    return "A0.0"


DASH = "—"


def _ssn(body):
    for line in reversed(body.decode().splitlines()):
        if line[:4].isdigit():
            return int(line.split()[4])
    raise ValueError("no data line in daily-solar-indices.txt")


def solar(state):
    """Each SWPC document is its own part: one that fails blanks only its rows (a dash, named in
    panel["missing"]) and is a problem line; the layer fails only when no part with a time stamp worked."""
    problems, missing, got = [], [], {}

    def part(key, url, parse, rows=()):
        try:
            got[key] = parse(url)
        except Exception as ex:
            problems.append(f"{url.rsplit('/', 1)[-1]}: {type(ex).__name__}: {ex}")
            missing.extend(rows)
    j = lambda url: net.get_json(url, timeout=60, max_bytes=net.SMALL)
    part("kp", f"{SWPC}/products/noaa-planetary-k-index.json", lambda u: j(u)[-1], ("A index", "K index"))
    part("xr", f"{SWPC}/json/goes/primary/xrays-6-hour.json",
         lambda u: [x for x in j(u) if x["energy"] == "0.1-0.8nm"][-1], ("X-ray",))
    part("pr", f"{SWPC}/json/goes/primary/integral-protons-6-hour.json",
         lambda u: [x for x in j(u) if x["energy"] == ">=10 MeV"], ("Protons ≥10 MeV",))
    part("wind", f"{SWPC}/products/summary/solar-wind-speed.json", lambda u: j(u)[0], ("Solar wind",))
    part("mag", f"{SWPC}/products/summary/solar-wind-mag-field.json", lambda u: j(u)[0], ("Bt / Bz",))
    part("sfi", f"{SWPC}/products/summary/10cm-flux.json", lambda u: j(u)[0], ("Solar flux (SFI)",))
    part("scales", f"{SWPC}/products/noaa-scales.json", lambda u: j(u)["0"],
         ("Radio blackout", "Radiation storm", "Geomagnetic storm"))
    part("ssn", f"{SWPC}/text/daily-solar-indices.txt", lambda u: _ssn(net.get(u, timeout=60, max_bytes=net.SMALL)),
         ("Sunspot number",))
    kp, xr, pr, wind, mag, sfi, scales = (got.get(k) for k in ("kp", "xr", "pr", "wind", "mag", "sfi", "scales"))
    sc = lambda k: k + (scales[k]["Scale"] or "0") if scales else DASH
    rows = [
        ["Solar flux (SFI)", sfi["flux"] if sfi else DASH],
        ["Sunspot number", got.get("ssn", DASH)],
        ["A index", kp.get("a_running") if kp else DASH],
        ["K index", round(kp["Kp"], 1) if kp else DASH],
        ["X-ray", xray_class(xr["flux"]) if xr else DASH],
        ["Protons ≥10 MeV", f"{pr[-1]['flux']:.2f} pfu" if pr else DASH],
        ["Solar wind", f"{wind['proton_speed']} km/s" if wind else DASH],
        ["Bt / Bz", f"{mag['bt']} / {mag['bz_gsm']} nT" if mag else DASH],
        ["Radio blackout", sc("R")],
        ["Radiation storm", sc("S")],
        ["Geomagnetic storm", sc("G")],
    ]
    files = {}
    for name, hemi in (("aurora_north", "northern"), ("aurora_south", "southern")):
        try:
            files[name] = (net.get(f"{SWPC}/images/aurora-forecast-{hemi}-hemisphere.jpg", timeout=60,
                                   max_bytes=net.SMALL), "jpg")
        except Exception as ex:
            problems.append(f"{name}: {type(ex).__name__}: {ex}")
            missing.append(name)
    stamps = [_t(d["time_tag"]) for d in (xr, wind, kp) if d]
    if not stamps:                       # no part that says how old the data is: nothing honest to publish
        raise RuntimeError("no SWPC time-stamped document came back: " + "; ".join(problems))
    panel = {"kind": "table", "position": "left", "title": "Solar-Terrestrial", "rows": rows,
             "images_position": "topright"}
    if missing:
        panel["missing"] = missing       # row labels / image names the page shows as a dash
    return Update(max(stamps), panel=panel, files=files, problems=problems)


LAYERS = [
    Layer("solar-terrestrial", "Solar-Terrestrial", "Space & ham", 900, "NOAA SWPC", order=90, opacity=1.0, run=solar, check=300),
]
