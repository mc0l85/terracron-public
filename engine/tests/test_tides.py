"""One failing tide station does not stop the refresh (python -m tests.test_tides)."""
import sys
import time

from tests import _fakes
from tests._fakes import Checks

_fakes.stub_if_missing("pygrib", "h5py")

from terracron_engine.layers import oceans  # noqa: E402


def main():
    c = Checks()
    stations = [{"id": str(i), "name": f"S{i}", "lat": 30.0 + i, "lon": -80.0 + i} for i in range(1, 6)]
    calls = []

    def fetch(sid, now):
        calls.append(sid)
        if sid == "2":
            raise RuntimeError("HTTP 500")
        return {"t0": now - 40 * 3600, "dt": 360.0, "v": [3.0 + (k % 100) / 50 for k in range(4000)], "fetched": now}

    real = (oceans._tide_stations, oceans._fetch_predictions, oceans.time.sleep, oceans.cache_dir)
    import tempfile
    from pathlib import Path
    tmp = Path(tempfile.mkdtemp(prefix="terracron-tides-"))
    oceans._tide_stations = lambda: stations
    oceans._fetch_predictions = fetch
    oceans.time.sleep = lambda s: None
    oceans.cache_dir = lambda name: tmp
    try:
        state = {}
        try:
            up = oceans.tides(state)
        except Exception as ex:
            up = None
            c.check("tides() survives one failing station", False, f"{type(ex).__name__}: {ex}")
        c.check("stations 3-5 are still fetched after station 2 fails", calls == ["1", "2", "3", "4", "5"], str(calls))
        if up is not None:
            c.check("the other four stations are published", len(up.points) == 4, str(len(up.points)))
            c.check("the failing station is a named problem (status.problems), not text in the note",
                    len(up.problems or []) == 1 and "1 of 5 stations" in up.problems[0] and "HTTP 500" in up.problems[0],
                    str(up.problems))
            c.check("the note no longer carries the error count", "error" not in (up.note or ""), str(up.note))
        calls.clear()
        for s in stations:                         # force every good station to look stale
            state["pred"].pop(s["id"], None) if s["id"] != "2" else None
        try:
            oceans.tides(state)
        except Exception:
            pass
        c.check("the failing station is not retried straight away (backoff)", "2" not in calls, str(calls))
        c.check("the good stations are refetched", set(calls) == {"1", "3", "4", "5"}, str(calls))
    finally:
        oceans._tide_stations, oceans._fetch_predictions, oceans.time.sleep, oceans.cache_dir = real
    return c.done()


if __name__ == "__main__":
    sys.exit(main())
