"""Satellite layers remember an hour's file key only after rendering it
(python -m tests.test_satellite_key). Recording it first meant one failed render
(MemoryError, odd NaN pattern) made every later check this hour 'unchanged'."""
import sys

import numpy as np

from tests import _fakes
from tests._fakes import Checks

_fakes.stub_if_missing("h5py")

from terracron_engine import proj
from terracron_engine.layer import Unchanged
from terracron_engine.layers import satellite as sat


def outcome(fn, state):
    try:
        fn(state)
    except Unchanged:
        return "unchanged"
    except Exception as ex:
        return "error:" + type(ex).__name__
    return "ok"


def main():
    c = Checks()
    grid = np.full((proj.H, proj.W), 100.0, np.float32)
    sat._on_map = lambda product: (grid, 1_700_000_000.0, f"key-{product}")
    real_feather = sat._feather
    for name, fn in (("ir_bw", sat.ir_bw), ("ir_color", sat.ir_color),
                     ("water_vapor", sat.water_vapor), ("clouds", sat.clouds)):
        state = {}

        def boom(alpha):
            raise MemoryError("render failed")
        sat._feather = boom
        first = outcome(fn, state)
        sat._feather = real_feather
        second = outcome(fn, state)
        third = outcome(fn, state)
        c.check(f"{name}: render failure is an error", first == "error:MemoryError", first)
        c.check(f"{name}: retry renders (not 'unchanged')", second == "ok", second)
        c.check(f"{name}: after a good render the same key is 'unchanged'", third == "unchanged", third)
    return c.done()


if __name__ == "__main__":
    sys.exit(main())
