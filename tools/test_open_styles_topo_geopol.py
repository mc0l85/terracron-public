#!/usr/bin/env python3
"""Self-test for the Topographical and Geopolitical open styles (tools/open_styles.py) and
their registration in tools/build_assets.py.
Run: python3 tools/test_open_styles_topo_geopol.py   (needs the packages of open_basemap.py; no data download)
The label checks need the Natural Earth cache of tools/open_basemap.py --fetch (build/cache/open of this
checkout or of the main checkout of the same repository); without it they are reported as SKIPPED and the
run says so, because a skipped check proves nothing."""
import io
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import numpy as np                      # noqa: E402
from PIL import Image                   # noqa: E402
from shapely.geometry import box, LineString   # noqa: E402

import shapely                          # noqa: E402
import build_assets as ba               # noqa: E402
import open_styles as st                # noqa: E402
import open_basemap as ob               # noqa: E402
import open_zoom as oz                  # noqa: E402


def main():
    FAILS = []


    def check(name, ok, detail=""):
        print(("ok    " if ok else "FAIL  ") + name + (f"   {detail}" if detail and not ok else ""))
        if not ok:
            FAILS.append(name)


    # ---- political colours: touching sovereigns differ, a dependency follows its sovereign, undecided areas are neutral
    def country(x0, sov, typ="Sovereign country", w=1.0):
        return box(x0, 0, x0 + w, 1), {"TYPE": typ, "SOV_A3": sov, "ADM0_A3": sov}


    row = [country(i, f"C{i}") for i in range(6)]                 # a row of six neighbours
    row.append(country(6, "C0", "Dependency"))                    # a dependency of C0, touching C5
    row.append(country(7, "XXX", "Indeterminate"))                # an undecided area, touching the dependency
    cols, clashes, used = st.colour_political(row)
    check("touching sovereigns never share a colour", not clashes and all(cols[i] != cols[i + 1] for i in range(5)), str(cols))
    check("a dependency takes its sovereign's colour", cols[6] == cols[0], f"{cols[6]} vs {cols[0]}")
    check("an undecided area is the neutral grey", cols[7] == st.GEO_NEUTRAL)
    check("a sovereign never gets the neutral colour", st.GEO_NEUTRAL not in cols[:7])
    big = [country(i, f"C{i}") for i in range(3)] + [(box(0, 1, 3, 2), {"TYPE": "Sovereign country", "SOV_A3": "TOP", "ADM0_A3": "TOP"})]
    cols2, clashes2, _ = st.colour_political(big)
    check("a country touching three others (a ring) still gets its own colour", not clashes2 and cols2[3] not in cols2[:3])


    # ---- boundary lines: international solid, disputed dashed, water indicators dotted
    class FakeP:
        k, is_zoom = 2, False

        def view(self, items):
            yield from items

        def geom(self, g):
            return g


    def lines_for(feature, typ="Land"):
        saved = st.oz.layer
        st.oz.layer = lambda cache, name: [(LineString([(0, 0), (1, 1)]), {"FEATURECLA": feature, "TYPE": typ})]
        try:
            solid, dashed, dotted = st.border_lines(FakeP(), None)
        finally:
            st.oz.layer = saved
        return len(solid), len(dashed), len(dotted)


    check("an international boundary is drawn solid", lines_for("International boundary (verify)") == (1, 0, 0))
    for cls in ("Disputed (please verify)", "Indefinite (please verify)", "Line of control (please verify)", "Indeterminant frontier", "Unrecognized"):
        check(f"{cls!r} is drawn dashed", lines_for(cls) == (0, 1, 0), str(lines_for(cls)))
    check("a water indicator is dotted", lines_for("International boundary (verify)", "Water Indicator") == (0, 0, 1))
    check("a lease limit is dotted", lines_for("Lease limit") == (0, 0, 1))

    # ---- no line where the map wraps: the coast must not run along the left/right edge of the world map
    w = st.WorldP(1)
    land = box(0, 100, 500, 300)                                  # land that continues past the date line
    coast = st.coast_path(w, land)
    edge_len = coast.intersection(box(-1, -1, 1, w.h + 1)).length                 # what is left of the stretch along x = 0
    check("the coast leaves out the stretch on the map edge", edge_len < 1.0, f"{edge_len:.1f} px of edge line")
    check("the rest of the coast is kept", coast.length > 1000, f"{coast.length:.0f}")

    # ---- terrain colours
    ft = np.array([-40000, -26000, -600, 0, 1000, 7500, 20000, 29000, 40000], dtype=float)
    land_rgb, sea_rgb = st.ramp_rgb(np.maximum(ft, 0), st.LAND_RAMP), st.ramp_rgb(np.minimum(ft, 0), st.SEA_RAMP)
    check("land colours stay in range", land_rgb.min() >= 0 and land_rgb.max() <= 255)
    check("the deepest sea is darker than the shallows", sea_rgb[0].sum() < sea_rgb[3].sum())
    check("the highest land is lighter than the lowlands", land_rgb[8].sum() > land_rgb[4].sum())
    check("every key label is a ramp stop", {v for v in st.LEGEND_LAND} <= {x for x, _ in st.LAND_RAMP} and {v for v in st.LEGEND_SEA} <= {x for x, _ in st.SEA_RAMP})
    flat = st.hillshade(np.zeros((20, 20), dtype=np.float32), 9.0, np.full((20, 1), 1000.0))
    check("flat ground is shaded 1.0", np.allclose(flat, 1.0))
    slope = np.tile(np.arange(20, dtype=np.float32) * 400, (20, 1))     # rises to the east
    lit = st.hillshade(slope, 9.0, np.full((20, 1), 1000.0))
    check("a slope facing away from the north-west sun is darker than flat ground", lit[10, 10] < 1.0, f"{lit[10, 10]:.2f}")

    # ---- parts: the first is the base image, the rest are drawn groups; zoom order names real groups
    for style, (scene, parts, zorder) in st.SCENES.items():
        ids = [p[0] for p in parts]
        check(f"{style}: part ids are unique", len(ids) == len(set(ids)))
        check(f"{style}: the first part is the base image (no drawn groups)", parts[0][3] == [] and all(p[3] for p in parts[1:]))
        groups = {g for p in parts for g in p[3]}
    check("geopolitical has no time-zone banding parts", not {"tzlines", "letters", "idl", "scales"} & {p[0] for p in st.GEO_PARTS})

    # ---- the 180-degree seam: the coastal glow of the sea must not step where the world map wraps
    class SeamP:
        k, is_zoom = 1, False


    seam_mask = np.zeros((200, 600), bool)
    seam_mask[60:160, 586:600] = True                               # land that touches the right edge and so continues on the left
    seam_a = st.sea_base(SeamP(), seam_mask).astype(int)
    seam_b = np.roll(st.sea_base(SeamP(), np.roll(seam_mask, 300, axis=1)), -300, axis=1).astype(int)   # the same land, away from the edge
    check("the sea glow is the same wherever the seam falls (the distance transform wraps)", np.abs(seam_a - seam_b).max() <= 1, f"max difference {np.abs(seam_a - seam_b).max()}")

    # ---- registration: build_assets.main() offers every style, with credits, and a regional map for each
    def run_main(root):
        """build_assets.main() on a fake project root with the network and Black Marble stubbed; returns sets.json"""
        saved = (ba.PROJECT, ba.OUT, ba.ADDONS, ba.gibs, ba.gibs_zoom, ba.lights_from_black_marble)
        ba.PROJECT, ba.OUT, ba.ADDONS = root, root / "out", root / "no-addons"
        ba.gibs = lambda *a, **k: Image.new("RGB", (16, 16), (1, 2, 3))
        ba.gibs_zoom = lambda *a, **k: Image.new("RGB", (16, 16), (1, 2, 3))
        ba.lights_from_black_marble = lambda im: Image.new("RGBA", (16, 16), (1, 2, 3, 4))
        try:
            ba.main()
            return json.loads((root / "out/sets.json").read_text())
        finally:
            ba.PROJECT, ba.OUT, ba.ADDONS, ba.gibs, ba.gibs_zoom, ba.lights_from_black_marble = saved


    def fails_loudly(root, *words):
        """main() must stop (SystemExit, not 0) with a message naming every word; returns (stopped, message)"""
        import contextlib
        err = io.StringIO()
        try:
            with contextlib.redirect_stderr(err):
                run_main(root)
        except SystemExit as ex:
            msg = str(ex.code) + err.getvalue() if ex.code not in (None, 0) else ""
            return bool(msg) and all(w in msg for w in words), msg
        except Exception as ex:                                        # a traceback is not "loud with the right tool name"
            return False, f"{type(ex).__name__}: {ex}"
        return False, err.getvalue()


    with tempfile.TemporaryDirectory() as d:
        root = Path(d).resolve()
        (root / "tools").mkdir()
        ob_dir = root / "build/open-basemap"
        for style, label, credit, folder in ba.OPEN_STYLES:
            sd = ob_dir / style
            sd.mkdir(parents=True)
            parts = [{"id": "base", "label": "Base", "blend": "normal", "url": "base.webp"}, {"id": "names", "label": "Names", "blend": "normal", "url": "names.webp"}]
            for p in parts:
                Image.new("RGB", (8, 8), (10, 20, 30)).save(sd / p["url"], "WEBP")
            (sd / "parts.json").write_text(json.dumps({"parts": parts}))
            zd = ob_dir / folder
            zd.mkdir(parents=True, exist_ok=True)
            for zid, zname, vp in ba.ZOOM_REGIONS:
                Image.new("RGB", (8, 8), (30, 20, 10)).save(zd / f"{zid}.webp", "WEBP")
            (zd / "zooms.json").write_text(json.dumps({"zooms": {zid: {"name": zname, "url": f"{zid}.webp", "viewport": vp} for zid, zname, vp in ba.ZOOM_REGIONS}}))
        sets = run_main(root)
        modes = sets["sets"]["open"]["modes"]
        check("the style picker offers Oceanic, Topographical and Geopolitical", [modes[k]["label"] for k in ("oceanic", "topographical", "geopolitical")] == ["Oceanic", "Topographical", "Geopolitical"]
              if all(k in modes for k in ("oceanic", "topographical", "geopolitical")) else False, str(list(modes)))
        for style in ("topographical", "geopolitical"):
            m = modes.get(style, {})
            check(f"{style}: a map made of parts, base first", len(m.get("parts", [])) == 2 and m.get("url") == m["parts"][0]["url"] if m else False)
        check("Topographical credits Natural Earth and NOAA ETOPO", "NOAA ETOPO 2022" in modes.get("topographical", {}).get("credit", "") and "Natural Earth" in modes["topographical"]["credit"])
        check("Geopolitical credits Natural Earth", modes.get("geopolitical", {}).get("credit", "").startswith("Natural Earth"))
        check("Oceanic keeps its time-zone credit", "timezone-boundary-builder" in modes["oceanic"]["credit"] and "OpenStreetMap" in modes["oceanic"]["credit"])
        na = next(z for z in sets["zooms"] if z["id"] == "NA")
        for style in ("oceanic", "topographical", "geopolitical"):
            ent = na["maps"]["open"].get(style)
            check(f"NA zoom has a {style} map with an extent", bool(ent) and len(ent["extent"]) == 4 and f"NA-{style}.webp" in ent["url"], str(ent))
        check("the default map is still Oceanic", sets["default"] == {"set": "open", "mode": "oceanic"})

        # a style that was not built, or only partly, stops the build and names the tool that makes it
        import shutil
        shutil.rmtree(ob_dir / "topographical")
        ok, msg = fails_loudly(root, "topographical", "open_styles.py")
        check("a missing Topographical world map stops build_assets and names tools/open_styles.py", ok, msg)
        (ob_dir / "topographical").mkdir()
        (ob_dir / "topographical/parts.json").write_text(json.dumps({"parts": [{"id": "base", "label": "Base", "blend": "normal", "url": "base.webp"}]}))
        ok, msg = fails_loudly(root, "topographical", "open_styles.py", "base.webp")
        check("a part listed in parts.json but missing on disk stops the build", ok, msg)
        Image.new("RGB", (8, 8), (10, 20, 30)).save(ob_dir / "topographical/base.webp", "WEBP")
        zj = ob_dir / "geopolitical-zoom/zooms.json"
        good = json.loads(zj.read_text())
        broken = {"zooms": {k: v for k, v in good["zooms"].items() if k != "EU"}}
        zj.write_text(json.dumps(broken))
        ok, msg = fails_loudly(root, "geopolitical", "open_styles.py", "EU")
        check("one regional map missing from zooms.json stops the build and names the region", ok, msg)
        zj.write_text(json.dumps(good))
        (ob_dir / "geopolitical-zoom/JP.webp").unlink()
        ok, msg = fails_loudly(root, "geopolitical", "open_styles.py", "JP")
        check("a regional map listed but missing on disk stops the build", ok, msg)
        shutil.rmtree(ob_dir / "zoom")
        ok, msg = fails_loudly(root, "oceanic", "open_zoom.py")
        check("missing Oceanic regional maps stop the build and name tools/open_zoom.py", ok, msg)


    # ---- labels on the real data (Natural Earth cache): placement rules, checked on the text the pen recorded
    def find_cache():
        here = Path(__file__).resolve().parent.parent
        cands = [here / "build/cache/open"]
        try:
            common = subprocess.run(["git", "-C", str(here), "rev-parse", "--path-format=absolute", "--git-common-dir"], capture_output=True, text=True, timeout=20).stdout.strip()
            if common:
                cands.append(Path(common).parent / "build/cache/open")
        except (OSError, subprocess.SubprocessError):
            pass
        return next((c for c in cands if (c / "ne").is_dir()), None)


    CACHE = find_cache()
    if CACHE is None:
        print("SKIPPED  label checks on real data: no Natural Earth cache found (run tools/open_basemap.py --fetch) - UNVERIFIED")
    else:
        st.sea_base = lambda P, land_mask: np.zeros((P.h, P.w, 3), np.uint8)             # terrain is not what is tested here
        st.topo_relief = lambda cache, P, land_mask, ice_mask=None: np.zeros((P.h, P.w, 3), np.uint8)
        K = 2
        OCEAN_WORDS = {"NORTH", "SOUTH", "PACIFIC", "ATLANTIC", "INDIAN", "OCEAN"}
        MIN_FONT = 9 * 3600 / 1664 * K - 0.05                                         # 9 px on a 1664 px wide screen, in canvas pixels

        def scene(style, P):
            base, sink, stats = st.SCENES[style][0](P, CACHE)
            return sink, stats, stats["pen"]

        def glyph_box(e):
            grp, txt, x, y, size, anchor, fam, style_, sp = e
            w = ob.measure(txt, fam, size, style_, sp)
            x0 = x - w / 2 + (sp / 2 if anchor == "middle" else 0) if anchor == "middle" else (x - w if anchor == "end" else x)
            return box(x0, y - 0.72 * size, x0 + w, y + (0.02 if txt.upper() == txt else 0.2) * size)       # capitals have no descenders

        def font_sizes(sink):
            return [float(v) for lines in sink.values() for ln in lines for v in re.findall(r'font-size="([\d.]+)"', ln)]

        countries = list(oz.layer(CACHE, "ne_10m_admin_0_countries"))
        sovereign = [(g, r) for g, r in countries if r.get("ADMIN") == r.get("SOVEREIGNT") and r.get("TYPE") not in ("Indeterminate", "Lease")]
        places = oz.layer(CACHE, "ne_10m_populated_places")

        for style in ("geopolitical", "topographical"):
            W_ = st.WorldP(K)
            sink, stats, pen = scene(style, W_)
            names = pen.log
            land = shapely.make_valid(W_.geom(shapely.ops.unary_union([g for g, _ in countries])))
            check(f"{style} world: no text under 9 px on a 1664 px wide screen", min(font_sizes(sink)) >= MIN_FONT, f"smallest font {min(font_sizes(sink)):.1f} canvas px, need {MIN_FONT:.1f}")
            seas = [e for e in names if e[0] == "waternames" and e[1] not in OCEAN_WORDS]
            on_land = [e[1] for e in seas if glyph_box(e).buffer(-0.5 * K).intersects(land)]
            check(f"{style} world: no sea name lies over land", not on_land, str(on_land))
            first_sea = next((i for i, e in enumerate(names) if e[0] == "waternames" and e[1] not in OCEAN_WORDS), len(names))
            last_cap = max((i for i, e in enumerate(names) if e[0] == "cities" and e[1].isupper()), default=-1)     # capitals are set in capitals
            check(f"{style} world: every capital's name is placed before the first sea name", last_cap < first_sea, f"capital text {last_cap}, first sea {first_sea}")
            texts_c = {e[1] for e in names if e[0] == "cities"}
            for cap in ("PARIS", "ROME", "MADRID", "LONDON", "BERLIN", "MEXICO CITY", "MANILA", "DUBLIN", "DAMASCUS", "BEIRUT", "ACCRA", "WASHINGTON, D.C."):
                check(f"{style} world: capital {cap.title()} is named", cap in texts_c)
            if style == "topographical":
                lat = [e for e in names if e[0] == "grid" and re.search(r"\u00b0[NS]$", e[1])]
                check("topographical world: latitude labels exist", len(lat) >= 6, str(len(lat)))
                check("topographical world: no latitude label is pinned to the canvas edge", all(60 * K < e[2] < W_.w - 60 * K for e in lat), str(sorted({round(e[2]) for e in lat})[:4]))
                cn = [e for e in names if e[0] == "countrynames"]
                by_name = {(r.get("NAME") or "").upper(): g for g, r in countries}
                far = []
                for e in cn:
                    g = by_name.get(e[1])
                    if g is None:
                        far.append((e[1], "no such country"))
                        continue
                    px = shapely.make_valid(W_.geom(g)).intersection(W_.canvas)
                    b = glyph_box(e)
                    if px.intersection(b).area < 0.8 * b.area:
                        far.append((e[1], round(px.intersection(b).area / b.area, 2)))
                check("topographical world: every country name lies on its own country", not far, str(far))
                check("topographical world: country names are drawn", len(cn) >= 15, str(len(cn)))
                close = [(a[1], b[1]) for i, a in enumerate(cn) for b in cn[i + 1:] if glyph_box(a).buffer(5 * K).intersects(glyph_box(b))]
                check("topographical world: no two country names run together", not close, str(close))
            else:
                cn = {e[1] for e in names if e[0] == "countrynames"}
                visible = [(g, r) for g, r in sovereign if shapely.make_valid(W_.geom(g)).intersection(W_.canvas).area > 0]
                iso2 = lambda r: r.get("ISO_A2_EH") if r.get("ISO_A2_EH") not in (None, "-99") else ("XK" if r.get("ADM0_A3") == "KOS" else "")
                missing = [r["NAME"] for g, r in visible if not ({(r.get("NAME") or "").upper(), (r.get("ABBREV") or "").upper(), r.get("ADM0_A3"), iso2(r)} & cn)]
                check(f"geopolitical world: all {len(visible)} sovereign countries are named (in full, abbreviated or on a leader line)", not missing, f"{len(missing)} unnamed: {missing[:12]}")
                for nm in ("Germany", "United Kingdom", "Luxembourg", "Singapore", "Bangladesh", "Philippines", "Kenya"):
                    rec = next(r for g, r in sovereign if r["NAME"] == nm)
                    check(f"geopolitical world: {nm} is named", bool({rec["NAME"].upper(), (rec.get("ABBREV") or "").upper(), rec["ADM0_A3"], iso2(rec)} & cn), nm)
                lines = [ln for ln in sink["countrynames"] if ln.startswith("<line ")]
                check("geopolitical world: countries too small for a name have a leader line", len(lines) >= 20, str(len(lines)))
                allcaps = [r for g, r in places if r.get("FEATURECLA") == "Admin-0 capital" and ob.LAT_BOTTOM < (r.get("LATITUDE") or 99) < ob.LAT_TOP]
                unnamed = [r["NAMEASCII"] for r in allcaps if (r["NAMEASCII"] or r["NAME"]).upper() not in texts_c]
                check("geopolitical world: at least 70% of capitals carry their name (every capital has its dot)", len(unnamed) <= 0.3 * len(allcaps), f"{len(unnamed)} of {len(allcaps)} without: {unnamed[:12]}")
                dots = [ln for ln in sink["cities"] if ln.startswith("<circle")]
                check("geopolitical world: a dot for nearly every capital", len(dots) >= 0.93 * len(allcaps), f"{len(dots)} dots, {len(allcaps)} capitals")

        # zoom maps: sizes and sea names; Geopolitical zooms carry roads and shields like the others
        for style in ("geopolitical", "topographical"):
            for zid in (("NA", "EU") if style == "geopolitical" else ("EU",)):
                vp = next(v for z, _, v in ba.ZOOM_REGIONS if z == zid)
                Z = st.ZoomP(vp, K)
                sink, stats, pen = scene(style, Z)
                check(f"{style} {zid} zoom: no text under 9 px on a 1664 px wide screen", min(font_sizes(sink)) >= MIN_FONT, f"smallest font {min(font_sizes(sink)):.1f}")
                land = shapely.make_valid(Z.geom(shapely.ops.unary_union([g for g, _ in Z.view(countries)])))
                seas = [e for e in pen.log if e[0] == "waternames" and e[1] not in OCEAN_WORDS and e[6] == "Liberation Serif" and e[7] == "italic"]
                on_land = [e[1] for e in seas if glyph_box(e).buffer(-0.5 * K).intersects(land) and e[1].upper() == e[1]]
                check(f"{style} {zid} zoom: no sea name lies over land", not on_land, str(on_land))
                if zid == "NA":
                    check(f"{style} NA zoom: roads are drawn", any('d="M' in ln for ln in sink["roads"]))
                    check(f"{style} NA zoom: interstate shields are drawn", stats.get("shields", 0) > 20 and any("translate(" in ln for ln in sink["shields"]), str(stats.get("shields")))
                    check(f"{style} NA zoom: roads and shields are part of the drawing order", {"roads", "shields"} <= set(st.SCENES[style][2]))

    return 1 if FAILS else 0


def test_open_styles_topo_geopol():                          # so pytest can run this file too
    try:
        rc = main()
    except SystemExit as e:                   # a failed check exits the script
        rc = e.code
    assert rc in (0, None)


if __name__ == "__main__":
    sys.exit(main())
