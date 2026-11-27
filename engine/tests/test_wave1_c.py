"""Layers that keep publishing when one of their two downloads fails (python -m tests.test_wave1_c):
volcanoes with the weekly report refused (the list is cached), earthquakes with the plate-boundary
download refused (the quake feed is up). The failure is a problem on the status page, not a dead layer."""
import json
import os
import sys
import time
from pathlib import Path

from tests import _fakes
from tests._fakes import Checks

from terracron_engine import net
from terracron_engine import __main__ as eng_mod
from terracron_engine.layer import Layer, Unchanged, Update, cache_dir
from terracron_engine.layers import quakes, volcanoes

LIST = {"fetched": time.time(), "version": None,
        "volcanoes": [{"vn": 1, "name": "A", "country": "X", "lat": 1.0, "lon": 2.0, "year": 2021},
                      {"vn": 2, "name": "B", "country": "Y", "lat": -3.0, "lon": 4.0, "year": 1500}]}
FEED = {"metadata": {"generated": time.time() * 1000},
        "features": [{"properties": {"mag": 5.1, "time": time.time() * 1000, "place": "somewhere"},
                      "geometry": {"coordinates": [10.0, 20.0, 5.0]}}]}


def boom(*a, **k):
    raise RuntimeError("HTTP 403 (challenge)")


def weekly_refused(c):
    real = volcanoes._weekly
    volcanoes._weekly = boom
    try:
        for label, state in (("no earlier report", {"list": json.loads(json.dumps(LIST))}),
                             ("earlier report kept", {"list": json.loads(json.dumps(LIST)),
                                                      "weekly": (time.time() - 86400, [
                                                          {"vn": 9, "name": "Etna", "country": "Italy",
                                                           "lat": 37.7, "lon": 15.0, "new": False}])})):
            try:
                u = volcanoes.volcanoes(state)
            except Exception as ex:
                c.check(f"volcanoes ({label}): publishes with the weekly report refused", False,
                        f"{type(ex).__name__}: {ex}")
                continue
            n = sum(len(s["points"]) for s in u.sets.values())
            c.check(f"volcanoes ({label}): the cached list's dots are published", n >= 2, f"{n} points")
            c.check(f"volcanoes ({label}): the refusal is a problem", any("403" in p for p in u.problems or []),
                    str(u.problems))
            c.check(f"volcanoes ({label}): data_time is a number", isinstance(u.data_time, (int, float)),
                    repr(u.data_time))
            if "weekly" in state and state["weekly"]:
                c.check(f"volcanoes ({label}): the last weekly report is still shown",
                        len(u.sets["current"]["points"]) == 1, str(u.sets["current"]["points"]))
    finally:
        volcanoes._weekly = real


def weekly_retry(c):
    """While the weekly report is refused the layer asks to run again at its failure pace (30 min),
    on the publishing run and on every unchanged run after it; a working report asks for nothing."""
    real = volcanoes._weekly
    volcanoes._weekly = boom
    state = {"list": json.loads(json.dumps(LIST))}
    try:
        u = volcanoes.volcanoes(state)
        c.check("volcanoes: a refused weekly report asks for a 30 min rerun", getattr(u, "again", None) == 1800,
                repr(getattr(u, "again", None)))
        try:
            volcanoes.volcanoes(state)
            c.check("volcanoes: second refused run is Unchanged", False, "published again")
        except Unchanged as un:
            c.check("volcanoes: the unchanged run also asks for a 30 min rerun", getattr(un, "again", None) == 1800,
                    repr(getattr(un, "again", None)))
        volcanoes._weekly = lambda st: st.setdefault("weekly", (time.time(), []))
        u = volcanoes.volcanoes(state)
        c.check("volcanoes: a working report asks for no early rerun", getattr(u, "again", None) is None,
                repr(getattr(u, "again", None)))
        c.check("volcanoes: ... and clears the problem", not (u.problems or []), str(u.problems))
    finally:
        volcanoes._weekly = real


def again_schedule(c):
    """The engine honours Update.again / Unchanged.again in place of the layer's check interval."""
    def run(state):
        if state.get("key") == "k":
            raise Unchanged("same", again=state.get("again"))
        state["key"] = "k"
        return Update(time.time(), points=[{"lat": 1, "lon": 2}], again=state.get("again"))
    layer = Layer("w1c", "test", "Map", 300, "x", run=run, retry=77, check=7200)
    eng = eng_mod.Engine([layer])
    for label, again, want in (("with again=600", 600, 600), ("without again", None, 7200)):
        eng.state["w1c"].clear()
        eng.state["w1c"]["again"] = again
        for kind in ("updated", "unchanged"):
            t = time.time()
            res = eng.run_one(layer)
            d = eng.due["w1c"] - t
            c.check(f"engine: {kind} run {label} is due in {want} s", res == kind and abs(d - want) < 5, f"{res}, {d:.0f} s")


def plates_refused(c):
    d = cache_dir("static")
    for name in ("faults.png", "PB2002_boundaries.json"):
        (d / name).unlink(missing_ok=True)
    real_get, real_json = net.get, net.get_json
    net.get = boom                                   # the plates download
    net.get_json = lambda url, timeout=60: json.loads(json.dumps(FEED))
    state = {}
    try:
        try:
            u = quakes.quakes(state)
        except Exception as ex:
            c.check("quakes: publishes with the plates download refused", False, f"{type(ex).__name__}: {ex}")
            return
        c.check("quakes: the points are published", len(u.points or []) == 1, str(u.points))
        c.check("quakes: no plates image", u.image is None)
        c.check("quakes: the refusal is a problem", any("403" in p for p in u.problems or []), str(u.problems))
        c.check("quakes: state has no truthy faults (next run retries)", not state.get("faults"), str(state))
        c.check("quakes: no half-written cache file", not list(d.glob("*.part")), str(list(d.glob("*.part"))))
    finally:
        net.get, net.get_json = real_get, real_json


def plates_written(c):
    """The working path: both cache files land under their real names via a .part rename."""
    d = cache_dir("static")
    for name in ("faults.png", "PB2002_boundaries.json"):
        (d / name).unlink(missing_ok=True)
    gj = {"type": "FeatureCollection",
          "features": [{"geometry": {"type": "LineString", "coordinates": [[0, 0], [10, 10]]}}]}
    real_get, real_json = net.get, net.get_json
    net.get = lambda *a, **k: json.dumps(gj).encode()
    net.get_json = lambda url, timeout=60: json.loads(json.dumps(FEED))
    renamed, real_replace = [], os.replace

    def replace(src, dst):
        renamed.append((Path(src).name, Path(dst).name))
        real_replace(src, dst)
    os.replace = replace
    state = {}
    try:
        u = quakes.quakes(state)
        c.check("quakes: plates image published when the download works", u.image is not None and not u.problems,
                str(u.problems))
        c.check("quakes: faults set after a good run", state.get("faults") is True, str(state))
        names = sorted(p.name for p in d.iterdir())
        c.check("quakes: both cache files written, no .part left",
                "faults.png" in names and "PB2002_boundaries.json" in names and not any(".part" in n for n in names),
                str(names))
        c.check("quakes: both cache files land by rename from a temp name in the same folder",
                {dst for src, dst in renamed if src != dst} >= {"faults.png", "PB2002_boundaries.json"}, str(renamed))
    finally:
        net.get, net.get_json, os.replace = real_get, real_json, real_replace
        for name in ("faults.png", "PB2002_boundaries.json"):
            (d / name).unlink(missing_ok=True)


def main():
    c = Checks()
    weekly_refused(c)
    weekly_retry(c)
    again_schedule(c)
    plates_refused(c)
    plates_written(c)
    return c.done()


def test_wave1_c():                                  # so pytest can run this file too
    assert main() == 0


if __name__ == "__main__":
    sys.exit(main())
