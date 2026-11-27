"""A layer must not read "ok" while its fetch is failing (python -m tests.test_status_honesty).

Found on the live manifest 2026-10-11: volcanoes had returned HTTP 403 for nine days, its data was
inside the 2 x cadence + latency budget, so the engine marked it fresh "ok" with an error beside
it; cyclones-fronts carried "wp9526: list index out of range" in its note while saying ok. Here:
fresh is "error" when the last fetch failed even though the data is still inside its budget;
a layer's per-part failures (Update.problems) reach status.problems, survive an Unchanged check and
clear on the next clean update; an error does not count as a stale or late soak minute."""
import sys
import time

from tests import _fakes
from tests._fakes import Checks

from terracron_engine import __main__ as eng_mod
from terracron_engine.__main__ import Engine
from terracron_engine.layer import Layer, Unchanged, Update


def main():
    c = Checks()
    now = time.time()
    data = Layer("t1", "data", "Map", 3600, "x", run=lambda s: None, check=900, latency=1800)   # budget 2.5 h
    live = Layer("t2", "live", "Map", 300, "x", kind="live")                                      # budget 10 min

    cases = [
        ("inside budget, no error", data, {"data_time": now - 600, "checked": now - 30}, "ok"),
        ("inside budget, last fetch errored", data,
         {"data_time": now - 600, "checked": now - 30, "error": "RuntimeError: HTTP 403"}, "error"),
        ("old data inside budget, last fetch errored (the volcanoes case)", data,
         {"data_time": now - 7200, "checked": now - 30, "error": "RuntimeError: HTTP 403"}, "error"),
        ("past budget, fetch errored: still stale", data,
         {"data_time": now - 20000, "checked": now - 30, "error": "HTTP 403"}, "stale"),
        ("past budget, checked on time: late", data, {"data_time": now - 20000, "checked": now - 30}, "late"),
        ("live feed inside budget, collector errored", live,
         {"data_time": now - 60, "checked": now - 20, "error": "HTTP 500"}, "error"),
    ]
    for name, l, st, want in cases:
        got, _ = Engine.freshness(l, st, now)
        c.check(f"freshness: {name}", got == want, f"{got} (want {want})")

    # run_one: a failure on a layer that has data re-marks it at once, not a minute later
    calls = []

    def flaky(state):
        calls.append(1)
        if len(calls) == 2:
            raise RuntimeError("HTTP 403 for https://example.org/feed")
        if len(calls) == 4:
            raise Unchanged("same")
        return Update(time.time() - 600, points=[{"lat": 1, "lon": 2}], note="all good",
                      problems=["wp9526: header line missing"] if len(calls) == 1 else [])
    layer = Layer("t3", "flaky", "Map", 3600, "x", run=flaky, check=900, latency=1800)
    eng = Engine([layer])
    st = lambda: eng.man["layers"]["t3"]["status"]

    eng.run_one(layer)
    c.check("a clean fetch is fresh ok", st().get("fresh") == "ok", str(st().get("fresh")))
    c.check("Update.problems reaches status.problems", st().get("problems") == ["wp9526: header line missing"],
            str(st().get("problems")))
    eng.run_one(layer)
    c.check("a failed fetch marks the layer fresh=error immediately (data is still inside its budget)",
            st().get("fresh") == "error" and "HTTP 403" in (st().get("error") or ""), f"{st().get('fresh')} {st().get('error')}")
    eng.run_one(layer)
    c.check("the next good fetch is ok again and the problems list is replaced (now empty)",
            st().get("fresh") == "ok" and not st().get("error") and st().get("problems") == [], str(st()))
    eng.run_one(layer)
    c.check("an Unchanged check keeps the status (problems list not wiped)", st().get("problems") == [], str(st().get("problems")))

    # problems persist through Unchanged
    keep = Layer("t4", "keeps", "Map", 3600, "x", check=900,
                 run=lambda s: (_ for _ in ()).throw(Unchanged("same")) if s.get("n") else
                 (s.update(n=1), Update(time.time(), points=[], problems=["a: broken"]))[1])
    eng4 = Engine([keep])
    eng4.run_one(keep)
    res = eng4.run_one(keep)
    c.check("problems survive an Unchanged check", res == "unchanged" and eng4.man["layers"]["t4"]["status"].get("problems") == ["a: broken"],
            f"{res} {eng4.man['layers']['t4']['status'].get('problems')}")

    # soak: an error inside the budget is not a stale or late minute (the data is not stale)
    eng.man["layers"]["t3"]["status"].update(error="HTTP 403", checked=time.time())
    before = (dict(eng.man["soak"]["stale_min"]), dict(eng.man["soak"]["late_min"]))
    eng.soak_tick(count=True)
    c.check("soak_tick marks the errored layer fresh=error", st().get("fresh") == "error", str(st().get("fresh")))
    c.check("an error inside the budget does not add stale or late soak minutes",
            (eng.man["soak"]["stale_min"], eng.man["soak"]["late_min"]) == before,
            f"{eng.man['soak']['stale_min']} {eng.man['soak']['late_min']}")

    # layers that used to append failures to their note now report them as problems
    from terracron_engine.layers import orbits
    entry = {"name": "ISS", "norad": 25544, "line1": "1 25544U", "line2": "2 25544", "epoch": time.time() - 3600}
    real = orbits._collect
    orbits._collect = lambda wanted, groups: ([entry], ["CelesTrak CATNR=63214: HTTP 404"])
    try:
        up = orbits._single(25544, "ISS", ["GROUP=STATIONS"])({})
    finally:
        orbits._collect = real
    c.check("orbit layers report a failed element-set fetch as a problem, not in the note",
            up.problems == ["CelesTrak CATNR=63214: HTTP 404"] and "404" not in (up.note or ""), f"{up.problems} / {up.note}")

    # orbit budgets come from the live manifest's 17-day soak (oldest data each layer had, in hours): each
    # budget must hold that worst case plus 25 % margin (amateur-satellites was set to exactly its worst case)
    measured_worst_h = {"iss-orbit": 37.7, "css-orbit": 44.9, "hubble-orbit": 60.4, "amateur-satellites": 33.9}
    for l in orbits.LAYERS:
        need = 1.25 * measured_worst_h[l.id]
        c.check(f"{l.id} budget {l.budget() / 3600:.1f} h holds its measured worst {measured_worst_h[l.id]} h + 25 % ({need:.1f} h)",
                l.budget() / 3600 >= need, f"{l.budget() / 3600:.1f} h")

    # (i) the rule: a feed that updates at least daily keeps "one extra interval" of grace; a slower one gets
    # 24 h + one check interval, so a weekly report that never came is overdue about 30 h after it was due
    daily = Layer("t5", "d", "Map", 3600, "x", run=lambda s: None, check=900, latency=1800)
    c.check("budget, fast feed: interval + latency + one more interval", daily.budget() == 3600 + 1800 + 3600, str(daily.budget()))
    weekly = Layer("t6", "w", "Map", 7 * 86400, "x", run=lambda s: None, check=6 * 3600, latency=86400)
    c.check("budget, weekly report: 7 d + 1 d latency + 24 h + 6 h check = 9.25 d",
            weekly.budget() == 7 * 86400 + 86400 + 24 * 3600 + 6 * 3600, f"{weekly.budget() / 86400} d")
    daily_feed = Layer("t5b", "dd", "Map", 86400, "x", run=lambda s: None, check=3600, latency=86400)
    c.check("budget, daily feed keeps the old 2 x cadence + latency (soak history of daily layers is unchanged)",
            daily_feed.budget() == 2 * 86400 + 86400, f"{daily_feed.budget() / 3600} h")
    for name, age_d, st_extra, want in [
        ("weekly report 8 d old, fetch fine: ok", 8.0, {}, "ok"),
        ("weekly report missed (10 d old), fetch fine, checked on time: late", 10.0, {}, "late"),
        ("weekly report 9 d old (one day past its due time), fetch fine: still ok", 9.0, {}, "ok"),
        ("weekly report missed (10 d old) and the fetch is failing: stale", 10.0, {"error": "HTTP 403"}, "stale"),
    ]:
        got, _ = Engine.freshness(weekly, {"data_time": now - age_d * 86400, "checked": now - 60, **st_extra}, now)
        c.check(f"freshness: {name}", got == want, f"{got} (want {want})")

    # (c) a layer past its budget whose own parts are failing (serving cached data) is the engine's problem
    got, _ = Engine.freshness(data, {"data_time": now - 20000, "checked": now - 30, "problems": ["CelesTrak GROUP=AMATEUR: HTTP 403"]}, now)
    c.check("freshness: past budget with a failing part (status.problems): stale, not 'source late'", got == "stale", got)
    got, _ = Engine.freshness(data, {"data_time": now - 600, "checked": now - 30, "problems": ["x: broken"]}, now)
    c.check("freshness: a failing part inside the budget is still ok (the PARTIAL pill shows it)", got == "ok", got)

    # (e) fresh must not stay "error" after recovery through the Unchanged path (a `once` run never ticks)
    seq = []

    def recover(state):
        seq.append(1)
        if len(seq) == 1:
            return Update(time.time() - 600, points=[], note="first")
        if len(seq) == 2:
            raise RuntimeError("HTTP 500")
        raise Unchanged("same")
    rec = Layer("t7", "rec", "Map", 3600, "x", run=recover, check=900, latency=1800)
    er = Engine([rec])
    rs = lambda: er.man["layers"]["t7"]["status"]
    er.run_one(rec)
    er.run_one(rec)
    c.check("a failed fetch is fresh=error", rs().get("fresh") == "error", str(rs().get("fresh")))
    res = er.run_one(rec)
    c.check("recovery through the Unchanged path clears error AND fresh at once (no soak tick needed)",
            res == "unchanged" and rs().get("error") is None and rs().get("fresh") == "ok", f"{res} fresh={rs().get('fresh')} error={rs().get('error')}")

    # soak history stays consistent when a budget changes: worst is converted exactly, late minutes restart,
    # the engine's own stale minutes are kept
    from terracron_engine import store
    ids = ["t8", "t9"]
    lay = [Layer("t8", "retuned", "Map", 8 * 3600, "x", run=lambda s: None, check=1800, latency=27 * 3600),
           Layer("t9", "same", "Map", 3600, "x", run=lambda s: None, check=900, latency=1800)]
    old_budget = 2 * 21600 + 43200                      # t8 used to be cadence 6 h / latency 12 h (24 h)
    store.write_manifest({"layers": {
        "t8": {"id": "t8", "cadence": 21600, "latency": 43200, "status": {}},
        "t9": {"id": "t9", "cadence": 3600, "latency": 1800, "status": {}}},
        "soak": {"since": time.time() - 1000, "layers": ids, "rule": eng_mod.SOAK_RULE,
                 "worst": {"t8": 1.414, "t9": 0.5}, "stale_min": {"t8": 4, "t9": 1}, "late_min": {"t8": 666, "t9": 7}}})
    e8 = Engine(lay)
    sk = e8.man["soak"]
    c.check("retuned layer: worst converted to the new budget (age = ratio x budget is kept)",
            abs(sk["worst"]["t8"] - round(1.414 * old_budget / lay[0].budget(), 3)) < 0.002, str(sk["worst"]))
    c.check("retuned layer: late minutes start over, stale minutes are kept",
            "t8" not in sk["late_min"] and sk["stale_min"]["t8"] == 4, f"{sk['late_min']} {sk['stale_min']}")
    c.check("an untouched layer keeps all its soak figures", sk["worst"]["t9"] == 0.5 and sk["late_min"]["t9"] == 7 and sk["stale_min"]["t9"] == 1, str(sk))
    c.check("the retune is recorded for the status page", "t8" in sk["rebudgeted"] and "t9" not in sk["rebudgeted"], str(sk["rebudgeted"]))
    c.check("the manifest entry carries the budget", e8.man["layers"]["t8"]["budget"] == lay[0].budget(), str(e8.man["layers"]["t8"].get("budget")))
    # a second start with the same code changes nothing more
    store.write_manifest({"layers": e8.man["layers"], "soak": e8.man["soak"]})
    e8b = Engine(lay)
    c.check("a restart with unchanged budgets leaves the soak alone", e8b.man["soak"]["worst"] == sk["worst"] and e8b.man["soak"]["rebudgeted"] == sk["rebudgeted"],
            str(e8b.man["soak"]["worst"]))

    # a layer whose data_time meaning changed (nws-alerts: feed change stamp -> last good poll) starts over
    nws = Layer("nws-alerts", "NWS alerts", "Hazards", 300, "x", kind="live")
    store.write_manifest({"layers": {"nws-alerts": {"id": "nws-alerts", "cadence": 300, "latency": 0, "status": {}}},
                          "soak": {"since": time.time() - 1000, "layers": ["nws-alerts"], "rule": eng_mod.SOAK_RULE,
                                   "worst": {"nws-alerts": 1.198}, "stale_min": {}, "late_min": {"nws-alerts": 139}}})
    en = Engine([nws])
    c.check("nws-alerts: ratios and late minutes measured on the old clock are dropped",
            "nws-alerts" not in en.man["soak"]["worst"] and "nws-alerts" not in en.man["soak"]["late_min"], str(en.man["soak"]))
    return c.done()


if __name__ == "__main__":
    sys.exit(main())
