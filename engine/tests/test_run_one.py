"""A failure after a layer's run() (while storing assets, writing the manifest) is
logged, shown in the layer's status.error, retried on the layer's own schedule, and
does not commit the layer's state (python -m tests.test_run_one)."""
import errno
import logging
import sys
import time

from tests import _fakes
from tests._fakes import Checks

from terracron_engine import __main__ as eng_mod
from terracron_engine.layer import Layer, Unchanged, Update


class Capture(logging.Handler):
    def __init__(self):
        super().__init__()
        self.records = []

    def emit(self, record):
        self.records.append(record.getMessage())


def attempt(fn, *a):
    try:
        return fn(*a), None
    except BaseException as ex:                      # a raise out of run_one is the bug
        return None, f"{type(ex).__name__}: {ex}"


def main():
    c = Checks()
    cap = Capture()
    logging.getLogger("terracron").addHandler(cap)
    logging.getLogger("terracron").setLevel(logging.INFO)

    def run(state):
        seen.append(dict(state))
        if state.get("key") == "k":
            raise Unchanged("same")
        state["key"] = "k"
        return Update(time.time(), points=[{"lat": 1, "lon": 2}])
    seen = []
    layer = Layer("t1", "test", "Map", 300, "x", run=run, retry=77, check=120)
    eng = eng_mod.Engine([layer])
    st = lambda: eng.man["layers"]["t1"]["status"]

    # 1. publish step fails (disk full)
    real = eng_mod.publish_parts

    def full(part):
        raise OSError(errno.ENOSPC, "No space left on device")
    eng_mod.publish_parts = full
    before = time.time()
    res, raised = attempt(eng.run_one, layer)
    eng_mod.publish_parts = real
    c.check("failed publish does not raise out of run_one", raised is None, raised)
    c.check("it reports an error result", bool(res) and res.startswith("error"), str(res))
    c.check("status.error records it", "No space left" in (st().get("error") or ""), str(st().get("error")))
    c.check("the failure is logged", any("t1" in m and "No space left" in m for m in cap.records), str(cap.records))
    c.check("retry is scheduled on the layer's retry delay, not immediately",
            eng.due["t1"] >= before + 77 - 1, f"due in {eng.due['t1'] - before:.0f}s")
    c.check("layer state is not committed after a failed publish", "key" not in eng.state["t1"], str(eng.state["t1"]))

    # 2. the retry runs the layer afresh (it does not see 'unchanged') and succeeds
    res, raised = attempt(eng.run_one, layer)
    c.check("retry after the failed publish updates", res == "updated", f"{res} {raised}")
    c.check("state is committed after a successful publish", eng.state["t1"].get("key") == "k", str(eng.state["t1"]))
    c.check("error cleared", st().get("error") is None)
    res, raised = attempt(eng.run_one, layer)
    c.check("next check is unchanged", res == "unchanged", f"{res} {raised}")

    # 3. state a layer sets before raising Unchanged / an error is kept (throttles, caches)
    def noisy(state):
        state["tried"] = state.get("tried", 0) + 1
        if state["tried"] == 1:
            raise RuntimeError("HTTP 500")
        raise Unchanged("same")
    l2 = Layer("t2", "noisy", "Map", 300, "x", run=noisy)
    eng2 = eng_mod.Engine([l2])
    r1, _ = attempt(eng2.run_one, l2)
    r2, _ = attempt(eng2.run_one, l2)
    c.check("run() error: state kept, error result", r1 == "error: RuntimeError: HTTP 500" and eng2.state["t2"].get("tried") == 2, f"{r1} {eng2.state['t2']}")
    c.check("run() Unchanged: state kept", r2 == "unchanged" and eng2.state["t2"].get("tried") == 2, f"{r2} {eng2.state['t2']}")

    # 4. the manifest write after the job fails: logged, not left in a dead future
    eng3 = eng_mod.Engine([Layer("t3", "w", "Map", 300, "x", run=lambda s: Update(time.time(), points=[]))])
    l3 = eng3.layers["t3"]
    eng3.running.add("t3")

    def bad_publish(only=None):
        raise OSError(errno.ENOSPC, "No space left on device")
    eng3.publish = bad_publish
    n = len(cap.records)
    _, raised = attempt(eng3._job, l3)
    c.check("_job does not leak the manifest-write failure", raised is None, raised)
    c.check("_job logs it", any("manifest" in m.lower() for m in cap.records[n:]), str(cap.records[n:]))
    c.check("_job still releases the layer", "t3" not in eng3.running)
    return c.done()


if __name__ == "__main__":
    sys.exit(main())
