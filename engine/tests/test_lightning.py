"""Lightning outages are reported, and flash colours follow the wall clock
(python -m tests.test_lightning)."""
import sys
import time

import numpy as np

from tests import _fakes
from tests._fakes import Checks

_fakes.stub_if_missing("h5py")

from terracron_engine import proj
from terracron_engine.layer import Unchanged
from terracron_engine.layers import lightning as lt


def outcome(fn, *a):
    try:
        return "ok", fn(*a)
    except Unchanged:
        return "unchanged", None
    except Exception as ex:
        return "error:" + type(ex).__name__, None


def store_with_flash(age_s, lat=40.0, lon=-96.0):
    t = time.time() - age_s
    fl = {"lat": np.array([lat], np.float32), "lon": np.array([lon], np.float32),
          "t": np.array([t]), "sat": np.zeros(1, np.int8)}
    return {"loaded": True, "refreshed": 0.0, "flashes": fl, "done": set(), "sub": {"G19": -75.0},
            "newest": {"G19": t}, "errors": [], "fetched": 0}, t


def main():
    c = Checks()

    # 1. outage: every listing fails, nothing fetched -> refresh and both layers raise
    st, t = store_with_flash(1500)
    lt._store.clear()
    lt._store.update(st)

    def down(sat, since, done):
        raise RuntimeError("HTTP 503")
    real_list = lt._list_new
    lt._list_new = down
    try:
        r1 = outcome(lt.refresh)[0]
        r2 = outcome(lt.refresh)[0]                      # inside MIN_REFRESH_S: still the outage
        s1 = outcome(lt.strikes, {"newest": t})[0]       # as if it had rendered this flash before
        a1 = outcome(lt.animation, {"newest": t})[0]
    finally:
        lt._list_new = real_list
    c.check("outage: refresh raises", r1 == "error:RuntimeError", r1)
    c.check("outage: a second refresh within a minute still raises", r2 == "error:RuntimeError", r2)
    c.check("outage: strikes() raises instead of 'unchanged'", s1 == "error:RuntimeError", s1)
    c.check("outage: animation() raises instead of 'unchanged'", a1 == "error:RuntimeError", a1)

    # 2. quiet but healthy: listing works, no new files -> no error
    st, t = store_with_flash(1500)
    lt._store.clear()
    lt._store.update(st)
    lt._list_new = lambda sat, since, done: []
    try:
        q = outcome(lt.refresh)[0]
    finally:
        lt._list_new = real_list
    c.check("healthy and quiet: refresh is fine", q == "ok", q)

    # 3. colour by wall clock: a 25 min old flash must not be drawn as 'just now'
    st, t = store_with_flash(1500)
    lt.refresh = lambda: st
    kind, up = outcome(lt.strikes, {})
    c.check("strikes renders", kind == "ok", kind)
    if up is not None:
        x, y = proj.lonlat_to_xy(np.array([-96.0]), np.array([40.0]))
        px = np.asarray(up.image)[int(y[0]), int(x[0])]
        c.check("25 min old flash is dim, not the '< 3 min' white", px[1] < 150 and px[3] < 220, str(px.tolist()))
    st, t = store_with_flash(10)
    kind, up = outcome(lt.strikes, {})
    px = np.asarray(up.image)[int(y[0]), int(x[0])]
    c.check("10 s old flash is bright", px[1] > 220 and px[3] > 240, str(px.tolist()))

    # 4. one satellite's listing fails while the other delivers: a named problem, not text in the note
    st, t = store_with_flash(30)
    st["errors"], st["fetched"] = ["G18 list: HTTP 503"], 3
    lt.refresh = lambda: st
    k1, up1 = outcome(lt.strikes, {})
    k2, up2 = outcome(lt.animation, {})
    c.check("partial failure: both layers still render", (k1, k2) == ("ok", "ok"), f"{k1} {k2}")
    for name, up in (("strikes", up1), ("animation", up2)):
        if up is not None:
            c.check(f"partial failure: {name} names the failure in problems", any("G18 list: HTTP 503" in p for p in up.problems or []), str(up.problems))
            c.check(f"partial failure: {name} keeps it out of the note", "503" not in (up.note or "") and "errors" not in (up.note or ""), str(up.note))
    state = {}
    outcome(lt.strikes, state)
    st["errors"] = []                                  # recovered, newest flash unchanged
    k3, up3 = outcome(lt.strikes, state)
    c.check("recovery with no newer flash is republished so the problem clears", k3 == "ok" and up3.problems == [], f"{k3} {getattr(up3, 'problems', None)}")
    return c.done()


if __name__ == "__main__":
    sys.exit(main())
