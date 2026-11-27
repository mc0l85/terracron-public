"""A failed weekly download keeps serving the cached copy without faking its age
(python -m tests.test_failed_refresh): the file's mtime (= the layer's data_time) stays put and
the failure is not retried on every check."""
import os
import sys
import time

from tests import _fakes
from tests._fakes import Checks

from terracron_engine import net
from terracron_engine.layer import cache_dir
from terracron_engine.layers import ham_grids, infrastructure

OLD = time.time() - 30 * 86400


def case(c, label, getter, path, check_s):
    calls = []

    def boom(*a, **k):
        calls.append(1)
        raise RuntimeError("HTTP 503")
    real = net.get
    net.get = boom
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"cached")
        os.utime(path, (OLD, OLD))
        got = getter()
        c.check(f"{label}: the cached copy is still served", got == path, str(got))
        c.check(f"{label}: mtime (data_time) is unchanged after the failure", int(path.stat().st_mtime) == int(OLD),
                f"{time.time() - path.stat().st_mtime:.0f}s old")
        getter()
        c.check(f"{label}: the failure is not retried on the next check", len(calls) == 1, f"{len(calls)} downloads")
    finally:
        net.get = real


def main():
    c = Checks()
    d = cache_dir("gppd")
    for f in d.glob("*"):
        f.unlink()
    case(c, "power plants", infrastructure._gppd_csv, d / infrastructure.GPPD_CSV, infrastructure.GPPD_CHECK)
    z = cache_dir("hamzones")
    for f in z.glob("*"):
        f.unlink()
    first = ham_grids.ZONE_SETS[0][1]
    case(c, "ham zones", lambda: ham_grids._zones_file(first), z / f"{first}.geojson", ham_grids.ZONES_CHECK)
    return c.done()


if __name__ == "__main__":
    sys.exit(main())
