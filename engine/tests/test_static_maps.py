"""population-density, shipping-lanes, airline-routes (python -m tests.test_static_maps): the source
parsers, the picture orientation, the antimeridian, the guards on a changed upstream, and the cache
behaviour of a failed refresh. Network is replaced by fixtures; the real sources are exercised by
`python -m terracron_engine once population-density shipping-lanes airline-routes`."""
import base64
import hashlib
import io
import json
import math
import os
import sys
import time
from pathlib import Path

from tests import _fakes
from tests._fakes import Checks

import numpy as np
from PIL import Image

from terracron_engine import __main__ as eng_mod
from terracron_engine import proj
from terracron_engine.layer import Unchanged
from terracron_engine.layers import static_maps as sm

SAMPLES = Path(__file__).parent / "samples"
# sha256 of each third-party option title, lower-cased (the titles themselves are not stored here)
THIRD_PARTY_DIGESTS = {
    "fef03f941fd0bebd9a8675db06a026d90b67793c66f9604a22f956533577ccb9",
    "91189b87d2339282507479b488c0ac3967fa1a389d5a7db37290c32dd591e72f",
    "e2b13b62e5aa626aa44d4a3be5b1af350a54d9af058eba1cd1e6d8ca003f8cdd",
    "e7810dfafb259aa70fa08a1c0aed9a374004ce58bbfbd13705e589f0be8613db",
}


def raises(fn, *a):
    try:
        fn(*a)
    except Exception as ex:
        return f"{type(ex).__name__}: {ex}"
    return None


def js_str(v):
    """What the browser's String(number) gives for a number that came through the manifest JSON (5.0 -> "5")."""
    v = float(json.loads(json.dumps(v)))
    return str(int(v)) if v.is_integer() else repr(v)


def pop_png(table, blocks, unknown=False):
    """2x-grid RGBA PNG: transparent except `blocks` = [(row, col, density_km2)] (each a 2 x 2 block at map pixel row, col)."""
    ss = sm.GPW_SS
    a = np.zeros((proj.H * ss, proj.W * ss, 4), dtype=np.uint8)
    by_val = {v: k for k, v in table.items()}
    for r, c, v in blocks:
        rgb = (1, 2, 3) if unknown else by_val[v]
        a[r * ss:(r + 1) * ss, c * ss:(c + 1) * ss] = (*rgb, 255)
    buf = io.BytesIO()
    Image.fromarray(a, "RGBA").save(buf, "PNG")
    return buf.getvalue()


def main():
    c = Checks()
    table = sm.parse_gpw_colormap((SAMPLES / "gpw_colormap.xml").read_text())
    c.check("GIBS colour table parsed (37 classes incl. the open top class)", len(table) == 37, str(len(table)))
    c.check("classes are in people per km2: first class is 0.5, top class 1000", sorted(table.values())[0] == 0.5 and max(table.values()) == 1000.0)
    c.check("a colour table with no classes is refused", raises(sm.parse_gpw_colormap, "<ColorMaps/>") is not None)

    # --- population: numbers back from colours, then people per square mile ---------------------------
    v_city = max(table.values())                                  # 1000 / km2 = 2590 / mi2
    v_field = sorted(table.values())[10]
    dens = sm.density_from_png(pop_png(table, [(100, 200, v_city), (500, 900, v_field)]), table)
    c.check("density grid is map sized", dens.shape == (proj.H, proj.W))
    c.check("block value is the class value (km2)", abs(dens[100, 200] - v_city) < 1e-3 and abs(dens[500, 900] - v_field) < 1e-3, f"{dens[100, 200]} {dens[500, 900]}")
    c.check("no-data pixels stay NaN", np.isnan(dens[0, 0]) and np.isnan(dens[101, 200]))
    img = sm.population_image(dens)
    px = np.asarray(img)
    want = 1000.0 / sm.SQMI_PER_SQKM                              # 2590 people / mi2
    c.check("2590 people / mi2 is drawn in the top colour of the legend", abs(want - sm.POP_TOP) < 2 and max(abs(int(a) - int(b)) for a, b in zip(px[100, 200], sm.colormap.apply([float(sm.POP_TOP)], sm.POP_STOPS)[0])) <= 1, str(px[100, 200]))
    c.check("no data is transparent", px[0, 0, 3] == 0 and px[101, 200, 3] == 0)
    one_px = np.zeros((proj.H * 2, proj.W * 2, 4), dtype=np.uint8)
    one_px[200, 400] = (*{v: k for k, v in table.items()}[v_city], 255)           # 1 of the 4 pixels of block (100, 200)
    buf = io.BytesIO()
    Image.fromarray(one_px, "RGBA").save(buf, "PNG")
    c.check("a block with one land pixel in four averages to a quarter of its value", abs(sm.density_from_png(buf.getvalue(), table)[100, 200] - v_city / 4) < 1e-3)
    c.check("a palette that is not GIBS's is refused", "palette changed" in (raises(sm.density_from_png, pop_png(table, [(100, 200, v_city)], unknown=True), table) or ""))
    c.check("a wrong size image is refused", raises(sm.density_from_png, io.BytesIO().getvalue() or _tiny_png(), table) is not None)

    # --- shipping: orientation of the geographic mosaic against the map grid --------------------------
    row_lo, row_hi, col_lo, col_hi = sm.ship_tile_range()
    c.check("tile range covers the map (8 rows x 18 cols at the 0.08 degree level)", (row_hi - row_lo + 1, col_hi - col_lo + 1) == (8, 18), str((row_lo, row_hi, col_lo, col_hi)))
    seen = []
    mos, top, left = sm.mosaic_ship_tiles(lambda l, r, cc: (seen.append((l, r, cc)) or b"Lerc" + bytes([r, cc])),
                                          decode=lambda d: np.full((256, 256), 1000 * d[4] + d[5], dtype=np.float32))
    c.check("every tile of the range was asked for once, at the right level", len(seen) == 144 and len(set(seen)) == 144 and {s[0] for s in seen} == {sm.SHIP_LEVEL})
    lon, lat = 2.35, 48.85                                         # Paris
    span = 256 * sm.SHIP_RES
    r_tile, c_tile = int((sm.SHIP_ORIGIN[1] - lat) // span), int((lon - sm.SHIP_ORIGIN[0]) // span)
    i, j = int((top - lat) / sm.SHIP_RES), int((lon - left) / sm.SHIP_RES)
    c.check("the mosaic cell at Paris holds the tile that contains Paris", mos[i, j] == 1000 * r_tile + c_tile, f"{mos[i, j]} vs {1000 * r_tile + c_tile}")
    hot = np.zeros_like(mos)
    hot[i - 1:i + 2, j - 1:j + 2] = 10 ** 7.5
    simg = np.asarray(sm.ship_image(hot, top, left))
    x, y = proj.lonlat_to_xy(lon, lat)
    xi, yi = int(x), int(y)
    c.check("a busy cell at Paris lands on Paris on the map (not mirrored, not shifted)", simg[yi - 3:yi + 4, xi - 3:xi + 4, 3].max() > 200 and simg[:, :, 3].astype(bool).sum() < 2000, str(simg[:, :, 3].astype(bool).sum()))
    one_sample = np.zeros_like(mos)
    one_sample[i, j] = 5.0                                         # an isolated off-lane sample of a few reports
    c.check("an isolated small sample (open water) is nearly invisible", np.asarray(sm.ship_image(one_sample, top, left))[:, :, 3].max() < 25)
    c.check("a reply that is not LERC is refused", "not a LERC" in (raises(sm.mosaic_ship_tiles, lambda l, r, cc: b"<html>", lambda d: None) or ""))
    try:
        import lerc  # noqa: F401
        tile = sm._lerc_decode(base64.b64decode((SAMPLES / "ship_tile_4_5_8.lerc.b64").read_text()))      # a real tile of the service (level 4, row 5, col 8)
        c.check("a real LERC tile decodes: 256 x 256, busiest cell 5593037, no negative counts", tile.shape == (256, 256) and tile.max() == 5593037 and tile.min() >= 0, f"{tile.shape} {tile.max()}")
    except ImportError:
        print("skip real LERC tile (lerc not installed)")

    # --- airline routes ------------------------------------------------------------------------------
    rows = [f'{i},"A{i}","c","x","{chr(65 + i // 676 % 26)}{chr(65 + i // 26 % 26)}{chr(65 + i % 26)}","","{(i % 150) - 70}.5","{(i % 340) - 170}.5",0,0,"U","tz","airport","OurAirports"' for i in range(1300)]
    rows += ['9001,"Kennedy","NYC","US","JFK","KJFK",40.64,-73.78,0,0,"A","tz","airport","x"',
             '9002,"Heathrow","LON","GB","LHR","EGLL",51.47,-0.45,0,0,"A","tz","airport","x"',
             '9003,"Kingsford Smith","SYD","AU","SYD","YSSY",-33.95,151.18,0,0,"O","tz","airport","x"',
             '9004,"LAX","LA","US","LAX","KLAX",33.94,-118.41,0,0,"A","tz","airport","x"',
             '9005,"Bad","x","x","\\N","\\N","\\N","\\N",0,0,"U","tz","airport","x"']
    airports = sm.parse_airports("\n".join(rows))
    c.check("airports parsed by IATA code, rows with no code or coordinates skipped", "JFK" in airports and "\\N" not in airports and airports["LHR"] == (51.47, -0.45))
    bulk = "\n".join(f"AA,1,{a},1,{b},2,,0,320" for a, b in zip(list(airports)[:1100], list(airports)[1:1101]))
    pairs = sm.parse_routes(bulk + "\nBA,1,JFK,1,LHR,2,,0,777\nVS,1,LHR,1,JFK,2,,0,333\nXX,1,JFK,1,ZZZ,2,,0,1\nBA,1,LHR,1,LHR,2,,0,1\nQF,1,LAX,1,SYD,2,,0,388", airports)
    c.check("both directions of a route merge into one pair counting both", pairs[("JFK", "LHR")] == 2, str(pairs.get(("JFK", "LHR"))))
    c.check("unknown airport and a loop to itself are dropped", not any("ZZZ" in k for k in pairs) and ("LHR", "LHR") not in pairs)
    c.check("a table with almost no usable routes is refused", raises(sm.parse_routes, "AA,1,JFK,1,LHR,2,,0,1", airports) is not None)

    one = sm.route_counts({("JFK", "LHR"): 2}, airports)
    ys, xs = np.nonzero(one)
    lat1, lon1 = map(math.radians, airports["JFK"])
    lat2, lon2 = map(math.radians, airports["LHR"])
    mid = np.array([math.cos(lat1) * math.cos(lon1) + math.cos(lat2) * math.cos(lon2), math.cos(lat1) * math.sin(lon1) + math.cos(lat2) * math.sin(lon2), math.sin(lat1) + math.sin(lat2)])
    mid /= np.linalg.norm(mid)
    mlat, mlon = math.degrees(math.asin(mid[2])), math.degrees(math.atan2(mid[1], mid[0]))
    mx, my = proj.lonlat_to_xy(mlon, mlat)
    c.check("the JFK-LHR arc passes through the great-circle midpoint (north of both airports)", mlat > 51.47 and one[int(my) - 2:int(my) + 3, int(mx) - 2:int(mx) + 3].max() == 1.0, f"mid {mlat:.1f},{mlon:.1f}")
    c.check("a route counts once per pixel however finely it is sampled", one.max() == 1.0)
    cross = sm.route_counts({("LAX", "SYD"): 1}, airports)
    ys, xs = np.nonzero(cross)
    c.check("LAX-SYD crosses the date line: drawn at both map edges", (xs < 60).any() and (xs > proj.W - 60).any())
    c.check("...and goes the short way over the Pacific, nothing between Mexico City and Perth's longitudes", ((xs > 700) & (xs < 3300)).sum() == 0, str(((xs > 700) & (xs < 3300)).sum()))
    rimg = np.asarray(sm.route_image(cross))
    c.check("route picture is RGBA map sized, empty where there is no route", rimg.shape == (proj.H, proj.W, 4) and rimg[0, 0, 3] == 0 and rimg[:, :, 3].max() >= 30)

    # --- registration + naming -------------------------------------------------------------------------
    ids = {l.id: l for l in sm.LAYERS}
    c.check("three layers, slug ids", set(ids) == {"population-density", "shipping-lanes", "airline-routes"})
    c.check("every layer names its source and is a heavy raster", all(l.credit and l.heavy and l.run for l in ids.values()))
    c.check("no display name equals a third-party option title", not ({hashlib.sha256(l.name.lower().encode("utf-8")).hexdigest() for l in ids.values()} & THIRD_PARTY_DIGESTS))
    c.check("US units on the population legend", "mi" in sm.population_legend()["unit"] and "km" not in sm.population_legend()["unit"].lower())

    # --- end to end with a fake network + the cache -----------------------------------------------------
    xml = (SAMPLES / "gpw_colormap.xml").read_bytes()
    png = pop_png(table, [(100, 200, v_city)])
    calls = []

    def fake_get(url, timeout=60, **kw):
        calls.append(url)
        if url.endswith(".xml"):
            return xml
        if "wms.cgi" in url:
            return png
        raise RuntimeError("HTTP 503 for " + url)
    real = sm.net.get
    sm.net.get = fake_get
    try:
        state = {}
        up = sm.population(state)
        c.check("population() returns a map-sized image, a legend with US unit and a note", up.image.size == (proj.W, proj.H) and up.legend["unit"].startswith("people per mi") and "2020" in up.note, str(up.note))
        c.check("it asked for the map extent at 2x", any(f"WIDTH={proj.W * 2}&HEIGHT={proj.H * 2}" in u for u in calls), str(calls))
        n = len(calls)
        c.check("second run: nothing newer -> Unchanged, no new download", raises(sm.population, state) is not None and "Unchanged" in raises(sm.population, state) and len(calls) == n)
        # a refresh that fails keeps the copy we have and does not raise
        path = sm.cache_dir("static_maps") / f"gpw{sm.GPW_YEAR}_{sm.GPW_SS}x.png"
        old = time.time() - sm.POP_MAX_AGE - 10
        os.utime(path, (old, old))
        got = sm._download(path, "https://example.invalid/x", sm.POP_MAX_AGE)
        c.check("failed refresh returns the cached bytes", got == png)
        c.check("...and records the attempt so it is not retried every minute", sm.attempted_recently(path))
        # a refresh that returns garbage is not cached
        fresh = sm.cache_dir("static_maps") / "probe.bin"
        err = raises(sm._download, fresh, "https://example.invalid/y", 10, lambda b: (_ for _ in ()).throw(RuntimeError("bad body")))
        c.check("with nothing cached a failed download raises (and caches nothing)", err is not None and not fresh.exists(), str(err))
    finally:
        sm.net.get = real
    legends_and_freshness(c, table, xml, v_city)
    return c.done()


def legends_and_freshness(c, table, xml, v_city):
    """What the three legends say, what the data can reach, and when each layer reads ok / late / error."""
    day = 86400
    ids = {l.id: l for l in sm.LAYERS}

    # synthetic upstreams: the population PNG, a sampled ship mosaic, OpenFlights tables
    png = pop_png(table, [(100, 200, v_city), (300, 300, sorted(table.values())[12])])
    rows = [f'{i},"A{i}","c","x","{chr(65 + i // 676 % 26)}{chr(65 + i // 26 % 26)}{chr(65 + i % 26)}","","{(i % 150) - 70}.5","{(i % 340) - 170}.5",0,0,"U","tz","airport","OurAirports"' for i in range(1300)]
    airports_txt = "\n".join(rows)
    codes = list(sm.parse_airports(airports_txt))
    routes_txt = "\n".join(f"AA,1,{a},1,{b},2,,0,320" for a, b in zip(codes[:1100], codes[1:1101]))
    down = {"on": False}

    def fake_get(url, timeout=60, **kw):
        if down["on"]:
            raise RuntimeError("HTTP 503 for " + url)
        if url.endswith(".xml"):
            return xml
        if "wms.cgi" in url:
            return png
        if url.endswith("airports.dat"):
            return airports_txt.encode()
        if url.endswith("routes.dat"):
            return routes_txt.encode()
        raise RuntimeError("unexpected " + url)
    rng = np.random.default_rng(1)
    mos = np.where(rng.random((8 * 256, 18 * 256)) < 0.3, rng.integers(1, 10, (8 * 256, 18 * 256)), 0).astype(np.float32)
    mos[1000:1004, 2000:2400] = 2.0e7                              # a lane
    real_get, real_mosaic = sm.net.get, sm.mosaic_ship_tiles
    sm.net.get = fake_get
    sm.mosaic_ship_tiles = lambda fetch: (mos, sm.SHIP_ORIGIN[1], sm.SHIP_ORIGIN[0])
    try:
        ships_dir = sm.cache_dir("static_maps") / "ship_tiles"
        ships_dir.mkdir(exist_ok=True)
        (ships_dir / "4_0_0.lerc").write_bytes(b"Lerc")
        up = {k: v for k, v in {"population-density": sm.population({}), "shipping-lanes": sm.shipping({}),
                                "airline-routes": sm.airline_routes({})}.items()}
        # --- legends -------------------------------------------------------------------------------------
        for lid, u in up.items():
            lg = u.legend
            lo, hi = min(s[0] for s in lg["stops"]), max(s[0] for s in lg["stops"])
            c.check(f"{lid}: every legend tick is inside the colour stops", all(lo <= t <= hi for t in lg["ticks"]), str(lg["ticks"]))
            if lg.get("labels"):
                c.check(f"{lid}: each tick's label is found under the key the browser looks up (String(tick))",
                        all(js_str(t) in lg["labels"] for t in lg["ticks"]), f"ticks {[js_str(t) for t in lg['ticks']]} labels {list(lg['labels'])}")
            c.check(f"{lid}: data vintage is published for the legend header", bool((u.extra or {}).get("vintage")), str(u.extra))
        pl = up["population-density"].legend
        reach = v_city / sm.SQMI_PER_SQKM                               # the top class of the source, per square mile
        c.check("population legend stops at the highest density the source can show (no unreachable range)", max(s[0] for s in pl["stops"]) <= reach * 1.01 and max(pl["ticks"]) <= reach * 1.01,
                f"top stop {max(s[0] for s in pl['stops'])} vs reachable {reach:.0f}")
        c.check("...and says the top class is open ended", "+" in "".join(pl["labels"].values()), str(pl["labels"]))
        sl = up["shipping-lanes"].legend
        c.check("ship legend is a relative density, not a count per cell", "relative" in (sl["unit"] + sl["title"]).lower() and "cell" not in sl["unit"], sl["unit"])
        c.check("ship legend ticks are words (light ... busiest), not log10 numbers", all(not v.replace('.', '').isdigit() for v in sl["labels"].values()), str(sl["labels"]))
        rl = up["airline-routes"].legend
        c.check("route legend runs to the data's maximum (about 270 routes through a pixel)", 200 <= max(s[0] for s in rl["stops"]) <= 400, str(rl["stops"][-1]))
        c.check("route legend says route data ends 2014 (the upstream's own statement), not 2017", "2014" in rl["note"] and "2017" not in rl["note"], rl["note"])
        # --- routes must not haze the base map -----------------------------------------------------------
        for n, ceiling in ((1, 0.25), (4, 0.30)):
            a = np.asarray(sm.route_image(np.full((proj.H, proj.W), float(n), dtype=np.float32)))[0, 0, 3] / 255
            c.check(f"{n} route(s) through a pixel is at most {ceiling:.0%} opaque (a corridor must not wash out the map)", a <= ceiling, f"{a:.2f}")
        top = np.asarray(sm.route_image(np.full((proj.H, proj.W), 250.0, dtype=np.float32)))[0, 0, 3] / 255
        c.check("the busiest corridors are still strong (>= 85% opaque)", top >= 0.85, f"{top:.2f}")

        # --- cadence: a static dataset never reads late while it is refreshed on schedule ----------------------
        now = time.time()
        for lid, l in ids.items():
            fine = all(eng_mod.Engine.freshness(l, {"data_time": now - f * l.cadence, "checked": now - 600, "error": None}, now)[0] == "ok" for f in (0.0, 0.5, 1.0, 1.5))
            c.check(f"{lid}: reads ok through a whole refresh interval (cadence {l.cadence // day} d)", fine)
        # --- a dead upstream becomes an error before the layer would read late ----------------------------------
        for lid, fn, name in (("population-density", sm.population, f"gpw{sm.GPW_YEAR}_{sm.GPW_SS}x.png"), ("airline-routes", sm.airline_routes, "openflights_routes.dat")):
            l = ids[lid]
            path = sm.cache_dir("static_maps") / name
            state = {}
            fn(state)
            old = time.time() - 1.2 * l.cadence                          # refresh is due, upstream is down
            for p in sm.cache_dir("static_maps").glob("*"):
                if p.is_file():
                    os.utime(p, (old, old))
            down["on"] = True
            r1 = raises(fn, state)
            c.check(f"{lid}: refresh fails but the copy is only 1.2 intervals old -> keeps serving it ({r1})", r1 is None or r1.startswith("Unchanged"))
            for p in list(sm.cache_dir("static_maps").glob("*")):
                if p.is_file() and not p.name.endswith(".attempt"):
                    t = time.time() - (2 * l.cadence - 1.5 * day)             # one check interval before it would read late
                    os.utime(p, (t, t))
            r2 = raises(fn, state)
            c.check(f"{lid}: upstream dead and the copy is nearly 2 intervals old -> an error, not 'unchanged'", r2 is not None and not r2.startswith("Unchanged"), str(r2))
            eng = eng_mod.Engine([l])
            res = eng.run_one(l)
            st = eng.man["layers"][lid]["status"]
            c.check(f"{lid}: through the engine the status carries the error", res.startswith("error") and st.get("error"), f"{res} / {st.get('error')}")
            down["on"] = False
        # the ship tiles go through the same download rule
        tile = ships_dir / "4_0_0.lerc"
        t = time.time() - (2 * sm.SHIP_MAX_AGE - 1.5 * day)
        os.utime(tile, (t, t))
        for m in ships_dir.glob("*.attempt"):
            m.unlink()
        down["on"] = True
        c.check("shipping-lanes: a dead upstream with a nearly 2-interval-old tile is an error", "upstream unreachable" in (raises(sm._ship_tile, 4, 0, 0) or ""))
        t = time.time() - 1.2 * sm.SHIP_MAX_AGE
        os.utime(tile, (t, t))
        for m in ships_dir.glob("*.attempt"):
            m.unlink()
        c.check("...but a tile only 1.2 intervals old is served from the cache", sm._ship_tile(4, 0, 0) == b"Lerc")
        down["on"] = False
        # the cadence is the refresh age, so a copy refreshed on schedule never reads late
        c.check("cadence equals the refresh age for every layer", {i: l.cadence for i, l in ids.items()} == {"population-density": sm.POP_MAX_AGE, "shipping-lanes": sm.SHIP_MAX_AGE, "airline-routes": sm.OF_MAX_AGE})
    finally:
        sm.net.get, sm.mosaic_ship_tiles = real_get, real_mosaic


def _tiny_png():
    buf = io.BytesIO()
    Image.new("RGBA", (10, 10)).save(buf, "PNG")
    return buf.getvalue()


if __name__ == "__main__":
    sys.exit(main())
