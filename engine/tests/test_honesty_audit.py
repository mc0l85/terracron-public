"""Per-part failures reach Update.problems in every layer that swallows one (python -m tests.test_honesty_audit).

The generic honesty pass (2026-10-12): a layer that keeps working on a cached copy or without one of its parts
must say so in status.problems, not in the note and not nowhere. Found by reading every `except` in
terracron_engine/layers: tide-level, both lightning layers (their own tests), power-plants and cq-itu-zones
(a failed refresh of the cached download), air-pollutants (NH3) and the two city air-quality layers (the
cached forecast that could not be renewed)."""
import os
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from tests import _fakes
from tests._fakes import Checks

_fakes.stub_if_missing("pygrib", "h5py")

from terracron_engine import layer as layer_mod  # noqa: E402
from terracron_engine.layer import Unchanged, note_failed_attempt, refresh_failed  # noqa: E402
from terracron_engine.layers import _air_sources as src, air_quality, ham_grids, infrastructure  # noqa: E402


def main():
    c = Checks()
    tmp = Path(tempfile.mkdtemp(prefix="terracron-audit-"))

    # refresh_failed: a failure noted after the file was last confirmed; a 304 (utime) or a download clears it
    f = tmp / "copy.csv"
    f.write_text("x")
    os.utime(f, (time.time() - 9 * 86400,) * 2)
    c.check("no failure noted: refresh did not fail", not refresh_failed(f))
    note_failed_attempt(f)
    c.check("a failure noted after the copy was confirmed: refresh failed", refresh_failed(f))
    os.utime(f)
    c.check("a later 304 (copy confirmed again) clears it", not refresh_failed(f))

    # power-plants: the cached CSV could not be renewed
    csv = tmp / "gppd.csv"
    csv.write_text("primary_fuel,capacity_mw,latitude,longitude\nSolar,100,35.0,-100.0\n")
    old = time.time() - 9 * 86400
    os.utime(csv, (old, old))
    note_failed_attempt(csv)
    real = infrastructure._gppd_csv
    infrastructure._gppd_csv = lambda: csv
    try:
        st = {}
        up = infrastructure.energy(st)
        c.check("power-plants: a failed refresh is a named problem", len(up.problems) == 1 and "refresh failed" in up.problems[0], str(up.problems))
        c.check("power-plants: the copy keeps its true age", abs(up.data_time - old) < 2, str(up.data_time - old))
        try:
            infrastructure.energy(st)
            again = "rendered"
        except Unchanged:
            again = "unchanged"
        c.check("power-plants: same copy, same failure: unchanged", again == "unchanged", again)
        os.utime(csv)                                        # the refresh worked at last (304)
        up2 = infrastructure.energy(st)
        c.check("power-plants: once the refresh works the problem clears (republished, not hidden by Unchanged)", up2.problems == [], str(up2.problems))
    finally:
        infrastructure._gppd_csv = real

    # cq-itu-zones: same pattern, two files
    zone_dir = tmp / "zones"
    zone_dir.mkdir()
    gj = '{"type":"FeatureCollection","features":[]}'
    paths = {}
    for name, fname, *_ in ham_grids.ZONE_SETS:
        p = zone_dir / f"{fname}.geojson"
        p.write_text(gj)
        os.utime(p, (old, old))
        paths[name] = p
    note_failed_attempt(paths["itu"])
    real_zf, real_img = ham_grids._zones_file, ham_grids._zone_image
    ham_grids._zones_file = lambda fname: next(p for p in paths.values() if p.name.startswith(fname))
    ham_grids._zone_image = lambda gj_, color, digest: None
    try:
        up = ham_grids.zones({})
        c.check("cq-itu-zones: only the file whose refresh failed is named",
                len(up.problems) == 1 and up.problems[0].startswith("itu zones:"), str(up.problems))
    finally:
        ham_grids._zones_file, ham_grids._zone_image = real_zf, real_img

    # air-pollutants: NH3 comes from a separate server; its failure is a problem, not note text
    valid = datetime(2026, 10, 12, 12, tzinfo=timezone.utc)

    def boom(v):
        raise RuntimeError("HTTP 502")
    real_nh3 = src.geoscf_nh3
    src.geoscf_nh3 = boom
    try:
        grid, problems = air_quality._nh3({}, valid)
        c.check("NH3 down, nothing cached: a problem 'NH3 unavailable'", grid is None and len(problems) == 1 and "HTTP 502" in problems[0], str(problems))
        grid, problems = air_quality._nh3({"nh3": (valid - timedelta(hours=1), "OLD")}, valid)
        c.check("NH3 down, 1 h old copy: the copy is used and the problem says so", grid == "OLD" and len(problems) == 1 and "failed" in problems[0], str(problems))
    finally:
        src.geoscf_nh3 = real_nh3

    # city air quality: the cached forecast still covers now, the refresh failed
    now = time.time()
    src._cities_mem.clear()
    src._cities_mem["c"] = {"fetched": now - 7 * 3600, "time": [now - 3600, now + 40 * 3600], "cities": []}

    def city_boom():
        raise RuntimeError("HTTP 429")
    real_fc = src._fetch_cities
    src._fetch_cities = city_boom
    try:
        src.cities()
        why = src.cities_problem()
        c.check("cities: a failed refresh with a covering cache is reported", bool(why) and "HTTP 429" in why and "showing the forecast fetched" in why, str(why))
        src._cities_mem["tried"] = 0
        src._fetch_cities = lambda: {"fetched": time.time(), "time": [now - 3600, now + 40 * 3600], "cities": []}
        src.cities()
        c.check("cities: a refresh that works clears it", src.cities_problem() is None, str(src.cities_problem()))
    finally:
        src._fetch_cities = real_fc
        src._cities_mem.clear()
    return c.done()


if __name__ == "__main__":
    sys.exit(main())
