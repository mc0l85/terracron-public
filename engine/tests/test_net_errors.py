"""Timeouts and connection errors are RuntimeErrors like HTTP errors (python -m tests.test_net_errors),
so callers' "try the previous run" fallbacks run: here _air_sources.geoscf_grids."""
import socket
import sys
import tempfile
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

import numpy as np

from tests import _fakes
from tests._fakes import Checks

_fakes.stub_if_missing("h5py")

from terracron_engine import net  # noqa: E402
from terracron_engine.layers import _air_sources as src  # noqa: E402


class FakeFile:
    """h5py.File stand-in: every variable is a 1x1x721x1440 field of ones; lat/lon give the expected grid."""
    def __init__(self, path, mode):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def __getitem__(self, k):
        if k == "lat":
            return np.array([-90.0, -89.75])
        if k == "lon":
            return np.array([-180.0, -179.75])
        return np.ones((1, 1, 721, 1440), dtype=np.float32)


def main():
    c = Checks()
    real_open = urllib.request.urlopen
    for exc in (socket.timeout("timed out"), urllib.error.URLError("connection refused"), ConnectionResetError("reset")):
        def boom(req, timeout=None, exc=exc):
            raise exc
        urllib.request.urlopen = boom
        try:
            net.get("https://example.org/x")
            got = None
        except RuntimeError as ex:
            got = ex
        except BaseException as ex:
            got = ex
        finally:
            urllib.request.urlopen = real_open
        c.check(f"net.get turns {type(exc).__name__} into RuntimeError", isinstance(got, RuntimeError), repr(got))

    # geoscf_grids: today's run times out, yesterday's answers
    run = datetime(2026, 10, 6, 9, tzinfo=timezone.utc)
    valid = datetime(2026, 10, 7, 4, 30, tzinfo=timezone.utc)
    first = run
    urls = []

    class Resp:
        headers = {}
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self): return b"netcdf"

    def fake_open(req, timeout=None):
        urls.append(req.full_url)
        if "D06" in req.full_url:                       # the newest run: still being copied, times out
            raise socket.timeout("timed out")
        return Resp()

    saved = (src.current_valid, src._run_from_ctl, src.cache_dir, src.h5py)
    tmp = tempfile.mkdtemp(prefix="terracron-air-")
    from pathlib import Path
    src.current_valid = lambda now=None: valid
    src._run_from_ctl = lambda: (run, first - timedelta(days=0))
    src.cache_dir = lambda name: Path(tmp)
    src.h5py = type("H", (), {"File": FakeFile})
    urllib.request.urlopen = fake_open
    try:
        # newest run's first valid time is 2026-10-06 09:30; yesterday's is a day earlier, both cover `valid` (< 120 h)
        grids, v, key, r = src.geoscf_grids()
        c.check("it fell back to the previous day's run after the timeout", r == run - timedelta(days=1), str(r))
        c.check("both runs were tried, newest first", len(urls) == 2 and "D06" in urls[0] and "D05" in urls[1], str(urls))
        c.check("fields came back", "pm2_5" in grids, str(list(grids)))
    except BaseException as ex:
        c.check("geoscf_grids survives a timeout on the newest run", False, f"{type(ex).__name__}: {ex}")
    finally:
        urllib.request.urlopen = real_open
        src.current_valid, src._run_from_ctl, src.cache_dir, src.h5py = saved
    return c.done()


if __name__ == "__main__":
    sys.exit(main())
