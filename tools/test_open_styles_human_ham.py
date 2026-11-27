#!/usr/bin/env python3
"""Self-test for the open Human and Ham radio styles: the cty.dat reader, the density
reader, the Maidenhead locator, the registry that adds the styles to build_assets' sets.json,
and (when the source data is cached) the placement of DXCC prefixes and the zone outlines.
Run: python3 tools/test_open_styles_human_ham.py   (needs the map env: numpy, shapely, pyshp, Pillow ...)"""
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import numpy as np                      # noqa: E402
from PIL import Image                   # noqa: E402
import open_style_data as D             # noqa: E402
import open_style_registry as R         # noqa: E402
import open_ham as ham                  # noqa: E402
import open_human as human              # noqa: E402

HERE = Path(__file__).resolve().parent
CACHE = HERE.parent / "build/cache/open"
SAMPLE = HERE.parent / "engine/tests/samples/cty_subset.dat"
FAILS = []


def check(name, ok, detail=""):
    print(("ok    " if ok else "FAIL  ") + name + (f"   {detail}" if detail and not ok else ""))
    if not ok:
        FAILS.append(name)


def skip(name, why):
    print(f"skip  {name}   ({why})")


# ---------- cty.dat ----------
ents = D.parse_cty(SAMPLE.read_text(encoding="latin-1"))
by = {e["name"]: e for e in ents}
check("cty: the sample's entities are all read", len(ents) >= 30, len(ents))
de = by.get("Fed. Rep. of Germany")
check("cty: Germany is DL, CQ 14, ITU 28, Europe", de and (de["prefix"], de["cq"], de["itu"], de["cont"]) == ("DL", 14, 28, "EU"), de and de["prefix"])
check("cty: longitude is turned from the file's positive-west to east (Barbados 59.53 W)", abs(by["Barbados"]["lon"] + 59.53) < 1e-6, by["Barbados"]["lon"])
check("cty: alias lines are joined across line breaks (Chile has 3G..XR and the =CE6RFP exceptions)",
      {"CA", "XR", "=CE6RFP[16]"} <= set(by["Chile"]["aliases"]), by["Chile"]["aliases"][:5])
wae = D.parse_cty("Ducie:  32:  63:  OC:  -24.67:  124.79:  8.0:  *VP6D:\n    VP6D;\n")
check("cty: a leading * marks a non-DXCC entity and is stripped from the prefix", wae and wae[0]["wae"] and wae[0]["prefix"] == "VP6D", wae)

# ---------- density ----------
ramp = [(255, 239, 203), (253, 208, 142), (251, 165, 74), (230, 90, 40), (150, 20, 40)]
im = Image.new("RGBA", (len(ramp) + 1, 1), (0, 0, 0, 0))
for i, c in enumerate(ramp):
    im.putpixel((i, 0), c + (255,))
idx, has = D.density_index(im)
check("density: index rises along the GPW colour ramp", all(idx[0, i] < idx[0, i + 1] for i in range(len(ramp) - 1)), idx.tolist())
check("density: the palest class is index 0 but has data", idx[0, 0] == 0 and has[0, 0])
check("density: transparent (no data, sea) has no data", not has[0, len(ramp)] and idx[0, len(ramp)] == 0)
rgba = human.density_rgba(idx, has, np.ones(idx.shape, np.float32))
check("density: the empty class paints nothing, the densest is the most opaque", rgba[0, 0, 3] == 0 and rgba[0, len(ramp) - 1, 3] == rgba[0, :len(ramp), 3].max())
nodata = np.zeros((1, 9), bool)
nodata[0, 0] = True
filled = human.density_rgba(np.where(nodata, 0.5, 0.0).astype(np.float32), nodata, np.ones((1, 9), np.float32))
check("density: a hole in the data on land is filled from the nearest cell, but not far from any data", filled[0, 3, 3] > 0 and filled[0, 8, 3] == 0, filled[0, :, 3].tolist())
check("density: nothing is drawn where there is no land", human.density_rgba(np.full((1, 1), .5, np.float32), np.ones((1, 1), bool), np.zeros((1, 1), np.float32))[0, 0, 3] == 0)
check("population labels: millions with a decimal, thousands rounded", human.population_label(37_400_000) == "37.4M" and human.population_label(412_300) == "412k")

# ---------- Maidenhead ----------
for lon, lat, want in ((-87.63, 41.88, "EN61"), (-0.1, 51.5, "IO91"), (139.7, 35.7, "PM95"), (151.2, -33.9, "QF56"), (-179.9, -89.9, "AA00")):
    got = ham.locator(lon, lat)
    check(f"locator {want}: ({lon}, {lat})", got == want, got)

# ---------- registry ----------
with tempfile.TemporaryDirectory() as tmp:
    tmp = Path(tmp)
    ob, out = tmp / "open-basemap", tmp / "out"
    out.mkdir()
    for style, _, _, folder in R.OPEN_STYLES:
        (ob / style).mkdir(parents=True)
        (ob / folder).mkdir(parents=True, exist_ok=True)
        (ob / style / "relief.webp").write_bytes(b"r")
        (ob / style / "borders.webp").write_bytes(b"b")
        (ob / style / "parts.json").write_text(json.dumps({"parts": [{"id": "relief", "label": "Land", "blend": "normal", "url": "relief.webp"},
                                                                    {"id": "borders", "label": "Borders", "blend": "normal", "url": "borders.webp"}]}))
        (ob / folder / "EU.webp").write_bytes(b"z")
        (ob / folder / "zooms.json").write_text(json.dumps({"zooms": {"EU": {"name": "Europe", "url": "EU.webp", "viewport": [64, -30, 30.5, 60]}}}))
    url = lambda p: f"assets/{p.relative_to(out).as_posix()}?v=x"
    modes = {"bluemarble": {"label": "Blue Marble"}}
    added = R.register_modes(modes, out, ob, url)
    check("registry: all five styles join the open set's modes after the imagery ones, in the picker's order",
          added == ["oceanic", "topographical", "geopolitical", "human", "ham"] and list(modes) == ["bluemarble"] + added, list(modes))
    check("registry: a mode has label, base url, parts and a data credit", modes["ham"]["label"] == "Ham radio" and modes["ham"]["url"].startswith("assets/basemaps/open/ham/relief.webp")
          and len(modes["ham"]["parts"]) == 2 and "cty.dat" in modes["ham"]["credit"] and "CC BY 4.0" in modes["human"]["credit"], json.dumps(modes["ham"])[:200])
    check("registry: part images were copied beside the others", (out / "basemaps/open/human/borders.webp").read_bytes() == b"b")
    z = {"id": "EU", "maps": {"open": {}}}
    R.register_zoom(z, "EU", modes, out, ob, url, lambda vp: ["ext"] + vp)
    check("registry: each style's regional map is added under the style's id", set(z["maps"]["open"]) == set(added) and z["maps"]["open"]["ham"]["url"] == "assets/zoom/open/EU-ham.webp?v=x", z)
    z2 = {"id": "NA", "maps": {"open": {}}}
    try:
        R.register_zoom(z2, "NA", modes, out, ob, url, lambda vp: vp)
        check("registry: a region with no drawn map for a registered style fails loudly, naming the style, the region and the tool", False, z2["maps"]["open"])
    except RuntimeError as e:
        check("registry: a region with no drawn map for a registered style fails loudly, naming the style, the region and the tool", "NA" in str(e) and "oceanic" in str(e) and "open_zoom.py" in str(e), str(e))
    (ob / "ham/zoom" / "zooms.json").write_text(json.dumps({"zooms": {"EU": {"url": "EU.webp", "viewport": [1, 2, "x", 4]}}}))
    try:
        R.register_zoom({"id": "EU", "maps": {"open": {}}}, "EU", modes, out, ob, url, lambda vp: vp)
        check("registry: a bad viewport is refused", False)
    except ValueError:
        check("registry: a bad viewport is refused", True)
    (ob / "ham/zoom" / "zooms.json").write_text(json.dumps({"zooms": {"EU": {"url": "EU.webp", "viewport": [64, -30, 30.5, 60]}}}))
    (ob / "human" / "parts.json").rename(ob / "human" / "parts.json.off")
    try:
        R.register_modes({}, out, ob, url)
        check("registry: a style that was not drawn fails loudly, naming the script to run", False)
    except RuntimeError as e:
        check("registry: a style that was not drawn fails loudly, naming the script to run", "human" in str(e) and "open_human.py" in str(e), str(e))
    (ob / "human" / "parts.json.off").rename(ob / "human" / "parts.json")
    (ob / "human" / "borders.webp").unlink()
    try:
        R.register_modes({}, out, ob, url)
        check("registry: a part image missing from a drawn style fails loudly", False)
    except RuntimeError as e:
        check("registry: a part image missing from a drawn style fails loudly", "borders" in str(e), str(e))
    (ob / "human" / "borders.webp").write_bytes(b"b")

# ---------- build_assets.main registers both styles in sets.json ----------
import build_assets as ba                # noqa: E402
with tempfile.TemporaryDirectory() as tmp:
    tmp = Path(tmp)
    proj = tmp / "proj"
    for style, _, _, folder in R.OPEN_STYLES:
        d = proj / "build/open-basemap" / style
        d.mkdir(parents=True)
        zd = proj / "build/open-basemap" / folder
        zd.mkdir(parents=True, exist_ok=True)
        for f in ("relief", "water"):
            Image.new("RGB", (4, 4), (9, 9, 9)).save(d / f"{f}.webp", "WEBP")
        (d / "parts.json").write_text(json.dumps({"parts": [{"id": "relief", "label": "Land", "blend": "normal", "url": "relief.webp"},
                                                            {"id": "water", "label": "Water", "blend": "normal", "url": "water.webp"}]}))
        for zid, _, vp in ba.ZOOM_REGIONS:
            Image.new("RGB", (4, 4), (9, 9, 9)).save(zd / f"{zid}.webp", "WEBP")
        (zd / "zooms.json").write_text(json.dumps({"zooms": {zid: {"name": n, "url": f"{zid}.webp", "viewport": vp} for zid, n, vp in ba.ZOOM_REGIONS}}))
    saved = (ba.PROJECT, ba.OUT, ba.ADDONS, ba.gibs, ba.gibs_zoom, ba.lights_from_black_marble)
    try:
        ba.PROJECT, ba.OUT, ba.ADDONS = proj, tmp / "www/assets", tmp / "no-addons"
        ba.gibs = lambda *a, **k: Image.new("RGB", (4, 4))
        ba.gibs_zoom = lambda *a, **k: Image.new("RGB", (4, 4))
        ba.lights_from_black_marble = lambda im: Image.new("RGBA", (4, 4))
        ba.main()
        sets = json.loads((tmp / "www/assets/sets.json").read_text())
    finally:
        ba.PROJECT, ba.OUT, ba.ADDONS, ba.gibs, ba.gibs_zoom, ba.lights_from_black_marble = saved
    modes = sets["sets"]["open"]["modes"]
    check("build_assets: Human and Ham radio are in the open set's style picker after the imagery modes", list(modes) == ["bluemarble", "relief", "oceanic", "topographical", "geopolitical", "human", "ham"], list(modes))
    check("build_assets: their credits ride on the modes", "GPW" in modes["human"]["credit"] and "cty.dat" in modes["ham"]["credit"])
    check("build_assets: all 13 zoom regions carry a Human and a Ham radio map with an extent",
          len(sets["zooms"]) == 13 and all({"human", "ham"} <= set(z["maps"]["open"]) and len(z["maps"]["open"]["ham"]["extent"]) == 4 for z in sets["zooms"]), [list(z["maps"]["open"]) for z in sets["zooms"]][:2])
    check("build_assets: the default map is still Oceanic", sets["default"] == {"set": "open", "mode": "oceanic"}, sets["default"])
    check("build_assets: part images are published under the style's own folder with a fingerprint", modes["ham"]["parts"][1]["url"].startswith("assets/basemaps/open/ham/water.webp?v="), modes["ham"]["parts"][1]["url"])

# ---------- placement, with the cached source data ----------
if (CACHE / "ham" / "cty.dat").exists() and (CACHE / "ne" / "ne_10m_admin_0_countries.shp").exists():
    ent = ham.entities(CACHE)
    pref = {e["prefix"]: (part, n) for e, part, n in ent}
    check("entities: a polygon for most of the DXCC list", sum(1 for e, p, n in ent if p is not None) > 0.6 * len(ent), f"{sum(1 for e, p, n in ent if p is not None)} of {len(ent)}")
    from shapely.geometry import Point
    de_part, de_n = pref["DL"]
    check("entities: Germany's prefix DL sits on a Germany polygon that no other entity takes", de_part is not None and de_n == 1 and de_part.contains(Point(10.4, 51.0)), de_n)
    check("entities: Hawaii (KH6) and Alaska (KL) get pieces of their own, apart from the lower 48 (K)",
          pref["KH6"][0] is not None and pref["KL"][0] is not None and pref["K"][0] is not None and pref["KL"][0] != pref["K"][0] and not pref["K"][0].equals(pref["KH6"][0]))
    check("entities: England, Scotland and Wales share the one island piece", pref["G"][0].equals(pref["GM"][0]) and pref["G"][1] >= 2, pref["G"][1])
    check("entities: the Vatican (HV) gets its own piece, not Italy's", pref["HV"][0] is not None and not pref["HV"][0].equals(pref["I"][0]) and pref["HV"][1] == 1, pref["HV"][1])
    check("entities: the Order of Malta (1A) in Rome takes no share of Italy's area", pref["1A"][1] == 0 and pref["I"][1] == 1, (pref["1A"][1], pref["I"][1]))
    import re
    import open_style_common as C
    from build_assets import ZOOM_REGIONS
    def prefixes(zid):
        vp = next(v for z, n, v in ZOOM_REGIONS if z == zid)
        S = C.Scene(CACHE, vp, 1, [p for p, _, _ in ham.SPEC])
        ham.prefix_labels(S)
        return re.findall(r">([^<]+)</text>", "".join(S.svg["prefixes"]))
    wca = prefixes("WCA")
    check("prefixes: the Western Canada map (159W..69W) names Alaska, Canada, the US", {"KL", "VE", "K"} <= set(wca), wca)
    alsk = prefixes("ALSK")
    check("prefixes: a view across 180 (Alaska, 172E..108W) has east Russia as Asiatic Russia (UA9), not European (UA)", "UA9" in alsk and "UA" not in alsk, alsk)
    eu = prefixes("EU")
    check("prefixes: the Europe map has Germany, France and Italy, and not the offices (1A, 4U1I)", {"DL", "F", "I"} <= set(eu) and not ({"1A", "4U1I", "4U1U"} & set(eu)), len(eu))
    zs = ham.zones(CACHE, "cqzones")
    check("zones: 40 CQ zones, numbered 1..40", sorted(n for _, _, n in zs) == list(range(1, 41)), len(zs))
    seam = [bd for bd, g, n in zs if bd.intersects(ham.shapely.geometry.LineString([(180, -80), (180, 80)]).buffer(0.0001))]
    check("zones: the lines the source cuts along 180 are not kept", not seam, len(seam))
    check("zones: 90 ITU zones", len(ham.zones(CACHE, "ituzones")) == 90)
else:
    skip("placement and zone checks", "run tools/open_style_data.py to fetch the source data")


# ---------- fix round: legibility at 1080p, placement by drawn area, tints, dashes, density, sane places ----------
import re                                # noqa: E402
import open_style_common as C            # noqa: E402
from build_assets import ZOOM_REGIONS    # noqa: E402


def main():
    MIN_PX = 19.5          # 9 px on screen: the 3600-wide canvas is shown at about 1664 px (x0.462)


    def attempt(name, fn):
        """run fn; it returns (ok, detail); an exception is a failed check, not a crashed test run"""
        try:
            ok, detail = fn()
        except Exception as e:                # noqa: BLE001
            ok, detail = False, f"{type(e).__name__}: {e}"
        check(name, ok, detail)


    def vp_of(zid):
        return next(v for z, n, v in ZOOM_REGIONS if z == zid)


    def texts(S, part):
        """[(text, font-size, fill-opacity or None)] of a scene part"""
        out = []
        for m in re.finditer(r"<text ([^>]*)>([^<]+)</text>", "".join(S.svg[part])):
            size = re.search(r'font-size="([\d.]+)"', m.group(1))
            op = re.search(r'fill-opacity="([\d.]+)"', m.group(1))
            out.append((m.group(2), float(size.group(1)), float(op.group(1)) if op else None))
        return out


    if (CACHE / "ham" / "cty.dat").exists() and (CACHE / "ne" / "ne_10m_admin_0_countries.shp").exists():
        def ham_scene(zid, labels=True):
            vp = C.WORLD_VP if zid == "WORLD" else vp_of(zid)
            S = C.Scene(CACHE, vp, 1, [p for p, _, _ in ham.SPEC], world=(zid == "WORLD"), halo=ham.HALO)
            ham.maidenhead(S)
            if labels:
                ham.prefix_labels(S)
            if hasattr(ham, "square_names"):
                ham.square_names(S)
            return S

        def squares_to_top():
            out = []
            for zid, top_band in (("EU", "P"), ("ECA", "P"), ("WCA", "Q"), ("ALSK", "Q")):
                S = ham_scene(zid, labels=False)
                names = [t for t, _, _ in texts(S, "gridsq")]
                hi = [n for n in names if len(n) == 4 and n[1] >= top_band]
                top = vp_of(zid)[0]
                out.append((zid, len(hi), top))
                if not hi:
                    return False, f"{zid}: no square name at or above the {top_band} band (top {top}N); {out}"
            return True, out
        attempt("ham squares: the names run to the top of EU, ECA, WCA and ALSK, not 60N", squares_to_top)

        def legible_ham():
            bad = []
            for zid in ("EU", "SAM", "WORLD"):
                S = ham_scene(zid)
                for part in ("maidenhead", "gridsq", "cq", "itu", "cities", "prefixes", "states"):
                    for t, size, op in texts(S, part):
                        if size < MIN_PX:
                            bad.append((zid, part, t, size))
                        if part in ("gridsq", "maidenhead") and (op is None or op < 0.45):
                            bad.append((zid, part, t, "opacity", op))
            return not bad, bad[:6]
        attempt("ham: no lettering under 9 px at 1080p (19.5 at 3600 wide), grid text at least 45% opaque", legible_ham)

        def squares_not_smudged():
            S = ham_scene("SAM")        # the widest zoom (21.7 px/deg since the Natural Earth viewports): it still has its square names, and none overlap
            xs = []
            for m in re.finditer(r"<text ([^>]*)>([^<]+)</text>", "".join(S.svg["gridsq"])):
                xs.append((float(re.search(r'(?:^| )x="([\d.]+)"', m.group(1)).group(1)), float(re.search(r'(?:^| )y="([\d.]+)"', m.group(1)).group(1)),
                           float(re.search(r'font-size="([\d.]+)"', m.group(1)).group(1)), m.group(2)))
            over = 0
            for i, (x, y, sz, t) in enumerate(xs):
                w = ham.ob.measure(t, "Liberation Sans Narrow", sz)
                for x2, y2, sz2, t2 in xs[i + 1:]:
                    w2 = ham.ob.measure(t2, "Liberation Sans Narrow", sz2)
                    if abs(x - x2) < (w + w2) / 2 and abs(y - y2) < sz * 0.8:
                        over += 1
            return len(xs) > 40 and over == 0, f"{len(xs)} names, {over} overlapping pairs"
        attempt("ham squares: where the zoom is wide the names are thinned so none overlap another", squares_not_smudged)

        def sizes(zid):
            S = ham_scene(zid)
            d = {}
            for t, size, op in texts(S, "prefixes"):
                d.setdefault(t, size)
            return d
        EU, EUS, CAR, SEA = sizes("EU"), sizes("EUS"), sizes("CAR"), sizes("SEA")
        attempt("prefixes: OJ0 Market Reef is a small label, SM Sweden keeps its size", lambda: ("OJ0" in EU and "SM" in EU and EU["OJ0"] <= 22 and EU["SM"] >= 34, (EU.get("OJ0"), EU.get("SM"))))
        attempt("prefixes: SV/a Mount Athos is a small label next to SV Greece", lambda: ("SV/a" in EU and "SV" in EU and EU["SV/a"] <= 22 and EU["SV"] >= 28, (EU.get("SV/a"), EU.get("SV"))))
        attempt("prefixes: CY9 St. Paul Island is a small label, not Cape Breton's size", lambda: ("CY9" in EUS and EUS["CY9"] <= 22, EUS.get("CY9")))
        attempt("prefixes: KG4 Guantanamo is small next to CM Cuba", lambda: ("KG4" in CAR and "CM" in CAR and CAR["KG4"] <= 22 and CAR["CM"] >= 34, (CAR.get("KG4"), CAR.get("CM"))))
        attempt("prefixes: DU Philippines is sized by the whole archipelago, bigger than a mountain kingdom's A5", lambda: ("DU" in SEA and "A5" in SEA and SEA["DU"] >= 34 and SEA["DU"] > SEA["A5"], (SEA.get("DU"), SEA.get("A5"))))

        def tints():
            pc = ham.part_continents(CACHE)
            def at(lon, lat):
                pt = Point(lon, lat)
                return {c for poly, c in pc if poly.contains(pt)}
            want = {"French Guiana": ((-53.0, 4.0), "SA"), "Guadeloupe": ((-61.68, 16.15), "NA"), "Hawaii (Oahu)": ((-158.0, 21.45), "OC"),
                    "Germany": ((10.4, 51.0), "EU"), "Alaska": ((-150.0, 64.0), "NA"), "Australia": ((134.0, -25.0), "OC"),
                    "Brazil": ((-55.0, -10.0), "SA"), "Kazakhstan": ((67.0, 48.0), "AS"), "South Africa": ((24.0, -29.0), "AF"),
                    "Kalimantan (Indonesian Borneo)": ((114.0, -1.5), "OC"), "Malay peninsula": ((101.7, 3.1), "AS")}
            got = {k: at(*xy) for k, (xy, c) in want.items()}
            bad = {k: got[k] for k, (xy, c) in want.items() if got[k] != {c}}
            return not bad, bad
        from shapely.geometry import Point       # noqa: E402
        attempt("tints: each country takes the continent cty.dat gives its entity (French Guiana SA, Hawaii OC ...)", tints)

        def itu_dashes():
            import shapely
            from shapely.geometry import LineString, MultiLineString
            # a boundary cut into many short pieces (a coast), each shorter than one dash
            pieces = [LineString([(i * 5.0, 0), (i * 5.0 + 5.0, 0)]) for i in range(400)]
            dg = ham.dash_geom(MultiLineString(pieces), 14.0, 8.0)
            frac = dg.length / 2000.0
            gaps = [LineString([(x, 0), (x + 0.5, 0)]) for x in range(0, 2000, 3)]
            gap_hits = sum(1 for g in gaps if not dg.intersects(g))
            return 0.5 < frac < 0.72 and gap_hits > 200, f"drawn fraction {frac:.2f}, {gap_hits} gap probes"
        attempt("itu: a boundary of many short pieces is joined and dashed (about 14 on / 8 off), not left solid", itu_dashes)

        def itu_real():
            S = ham_scene("EUS", labels=False)
            lines = ham.zone_lines(S, "ituzones")
            dg = ham.dash_geom(lines, *ham.ITU_DASH)
            frac = dg.length / lines.length
            return 0.5 < frac < 0.72, f"{frac:.2f} of {lines.length:.0f} px drawn"
        attempt("itu: on the real Eastern US map the ITU outline is dashed along its whole length", itu_real)

    # ---------- Human ----------
    if (CACHE / "ne" / "ne_10m_populated_places.shp").exists():
        def human_scene(zid):
            vp = C.WORLD_VP if zid == "WORLD" else vp_of(zid)
            S = C.Scene(CACHE, vp, 1, [p for p, _, _ in human.SPEC], world=(zid == "WORLD"), halo=human.HALO)
            return S

        def names(zid):
            S = human_scene(zid)
            human.country_names(S, S.world)
            return {t for t, _, _ in texts(S, "countrynames")}
        jp, alsk = names("JP"), names("ALSK")
        attempt("human: the largest country of a zoom still gets its name (China on Japan & Korea, Canada on Alaska)", lambda: ("CHINA" in jp and "CANADA" in alsk, (sorted(jp), sorted(alsk))))

        def pop_checks():
            import open_zoom as oz
            rows = {}
            for g, r in oz.layer(CACHE, "ne_10m_populated_places"):
                rows[(r["NAME"], r["ADM1NAME"])] = r
            am = human.place_pop(rows[("Amaravati", "Andhra Pradesh")])
            hy = human.place_pop(rows[("Hyderabad", "Telangana")])
            return am is not None and am < 200_000 and hy == 6_376_000, (am, hy)
        attempt("human places: Amaravati's 5.8M (no second source, city figure 103k) is not printed as a headline", pop_checks)

        def amazon_natal():
            S = human_scene("SAM")
            human.places(S, False, 1.7)
            labels = [t for t, _, _ in texts(S, "cities")]
            n = sum(1 for t in labels if t.startswith("Natal"))
            return n <= 1, f"{n} Natal labels"
        attempt("human places: a 980k 'Natal' in the empty Amazon is dropped by the density cross-check (one Natal, on the coast)", amazon_natal)

        def human_legible():
            bad = []
            for zid in ("JP", "WORLD"):
                S = human_scene(zid)
                land_px, land_mask = S.land()
                human.draw(S, land_px, land_mask)
                for part in ("countrynames", "cities", "airports", "roads"):
                    for t, size, op in texts(S, part):
                        if size < MIN_PX and not t.isdigit():
                            bad.append((zid, part, t, size))
            return not bad, bad[:6]
        attempt("human: no label under 9 px at 1080p (19.5 at 3600 wide); interstate numbers excepted by their shields", human_legible)

    # ---------- GPW density fetch ----------
    def blank_density():
        blank = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
        fake = lambda layer, bbox, w, h: blank
        saved = D._gibs_png
        D._gibs_png = fake
        try:
            with tempfile.TemporaryDirectory() as tmp:
                out = []
                for call in (lambda: D.gpw_world(tmp), lambda: D.gpw_view(tmp, [50, 0, 40, 10], 64, 64)):
                    try:
                        call()
                        out.append("accepted")
                    except RuntimeError as e:
                        out.append("rejected" if "density" in str(e) else f"other: {e}")
                cached = list(Path(tmp).rglob("*.png"))
        finally:
            D._gibs_png = saved
        return out == ["rejected", "rejected"] and not cached, (out, [p.name for p in cached])
    attempt("density: a blank / transparent GIBS image is rejected and never cached", blank_density)


    def blank_density_cached():
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "gpw").mkdir()
            Image.new("RGBA", (64, 64), (0, 0, 0, 0)).save(Path(tmp) / "gpw" / "world.png")
            try:
                D.gpw_world(tmp)
            except RuntimeError as e:
                return "density" in str(e) and "world.png" in str(e), str(e)
        return False, "a blank cached world.png was accepted"
    attempt("density: a blank image already in the cache stops the build and names the file to delete", blank_density_cached)


    def healthy_density():
        ramp = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
        for x in range(64):
            for y in range(40):
                ramp.putpixel((x, y), (253, 208, 142, 255))
        saved = D._gibs_png
        D._gibs_png = lambda layer, bbox, w, h: ramp
        try:
            with tempfile.TemporaryDirectory() as tmp:
                D.gpw_world(tmp)
                return (Path(tmp) / "gpw" / "world.png").is_file(), "no cache file"
        finally:
            D._gibs_png = saved
    attempt("density: a healthy image is accepted and cached", healthy_density)

    print("\nFAIL" if FAILS else "\nPASS", f"({len(FAILS)} failed)" if FAILS else "")
    return 1 if FAILS else 0


def test_open_styles_human_ham():                          # so pytest can run this file too
    try:
        rc = main()
    except SystemExit as e:                   # a failed check exits the script
        rc = e.code
    assert rc in (0, None)


if __name__ == "__main__":
    sys.exit(main())
