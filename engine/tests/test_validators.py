"""ETag / Last-Modified are committed only after the caller built its Update
(python -m tests.test_validators). If they were saved as soon as the body arrived,
one parse or render failure would turn every later poll into a 304 -> "unchanged",
which clears the layer's error and blames the delay on the source."""
import json
import sys

from tests import _fakes
from tests._fakes import Checks, FakeServer

from terracron_engine.layer import Unchanged
from terracron_engine.layers import fires as fires_mod
from terracron_engine.layers import hazards_outlooks as ho
from terracron_engine.layers import space_weather as sw


def outcome(fn, state):
    """'unchanged' | 'error:<type>' | 'ok'"""
    try:
        fn(state)
    except Unchanged:
        return "unchanged"
    except Exception as ex:
        return "error:" + type(ex).__name__
    return "ok"


def twice(c, name, fn, state, srv):
    """Serve a broken body twice: both polls must fail, never 'unchanged'."""
    first, second = outcome(fn, state), outcome(fn, state)
    c.check(f"{name}: first poll fails", first.startswith("error:"), first)
    c.check(f"{name}: second poll fails again, not 'unchanged'", second.startswith("error:"), second)


def main():
    c = Checks()

    # fires: header-only CSV -> "no rows"
    srv = FakeServer(b"latitude,longitude,frp,acq_date,acq_time\n").install()
    try:
        twice(c, "fires", fires_mod.fires, {}, srv)
        srv.body, srv.etag = b"latitude,longitude,frp,acq_date,acq_time\n40,-96,5,2026-10-06,1200\n", '"v2"'
        st = {"validators": {}}
        c.check("fires: good body updates", outcome(fires_mod.fires, st) == "ok")
        c.check("fires: after success the validators are kept (304 -> unchanged)", outcome(fires_mod.fires, st) == "unchanged")
    finally:
        srv.uninstall()

    # DRAP: malformed table
    srv = FakeServer(b"not a drap table").install()
    try:
        twice(c, "drap", sw.drap, {}, srv)
    finally:
        srv.uninstall()

    # OVA: broken JSON, then a good body
    srv = FakeServer(b'{"Observation Time":').install()
    try:
        twice(c, "ova", sw.ova, {}, srv)
        good = {"Observation Time": "2026-10-06T12:00:00Z", "Forecast Time": "2026-10-06T12:30:00Z",
                "coordinates": [[10, 20, 50]]}
        srv.body, srv.etag = json.dumps(good).encode(), '"v2"'
        st = {"validators": {}}
        c.check("ova: good body updates", outcome(sw.ova, st) == "ok")
        c.check("ova: after success 304 -> unchanged", outcome(sw.ova, st) == "unchanged")
    finally:
        srv.uninstall()

    # drought: only conditional once a previous run succeeded (state["key"])
    srv = FakeServer(b"not a zip").install()
    try:
        twice(c, "drought", ho.drought, {"key": "usdm_20260101"}, srv)
        real = ho.read_zip
        ho.read_zip = lambda blob: {"usdm_20261001": []}
        try:
            srv.body, srv.etag = b"zip", '"v2"'
            st = {"key": "usdm_20260101", "validators": {}}
            c.check("drought: good body updates", outcome(ho.drought, st) == "ok")
            st["key"] = "usdm_20260101"       # as if the next run still has to see the newer file
            c.check("drought: after success 304 -> unchanged", outcome(ho.drought, st) == "unchanged")
        finally:
            ho.read_zip = real
    finally:
        srv.uninstall()

    return c.done()


if __name__ == "__main__":
    sys.exit(main())
