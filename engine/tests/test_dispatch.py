"""Heavy layers run one at a time on their own worker, so they cannot occupy the
workers the light layers need (python -m tests.test_dispatch). With the old
"every job takes a pool worker, then waits for the heavy lock" design, three due heavy
layers held all three workers and a light layer (lightning, DRAP) waited behind them."""
import sys
import threading
import time

from tests import _fakes
from tests._fakes import Checks

from concurrent.futures import ThreadPoolExecutor

from terracron_engine import __main__ as eng_mod
from terracron_engine.layer import Layer, Update


def main():
    c = Checks()
    release = threading.Event()
    lock = threading.Lock()
    active = {"heavy": 0, "max_heavy": 0}
    started = {"light": threading.Event(), "heavy": []}

    def heavy_run(state):
        with lock:
            active["heavy"] += 1
            active["max_heavy"] = max(active["max_heavy"], active["heavy"])
            started["heavy"].append(time.time())
        release.wait(20)
        with lock:
            active["heavy"] -= 1
        return Update(time.time(), points=[{"lat": 1, "lon": 2}])

    def light_run(state):
        started["light"].set()
        return Update(time.time(), points=[{"lat": 3, "lon": 4}])

    heavies = [Layer(f"h{i}", f"heavy {i}", "Weather", 300, "x", run=heavy_run, heavy=True) for i in range(5)]
    light = Layer("l1", "light", "Weather", 120, "x", run=light_run)
    eng = eng_mod.Engine(heavies + [light])

    light_pool, heavy_pool = ThreadPoolExecutor(3), ThreadPoolExecutor(1)
    try:
        # all five heavy layers come due first (start-up), the light one right after
        for l in heavies + [light]:
            eng.due[l.id] = 0.0
        n = eng.dispatch_due(light_pool, heavy_pool)
        c.check("all six due layers are dispatched", n == 6, str(n))
        got = started["light"].wait(5)
        c.check("the light layer runs while the heavy ones are still busy", got and active["heavy"] == 1,
                f"light started={got} heavy running={active['heavy']}")
        time.sleep(0.5)
        c.check("only one heavy layer runs at a time", active["max_heavy"] == 1, str(active["max_heavy"]))
        c.check("a layer already running is not dispatched twice", eng.dispatch_due(light_pool, heavy_pool) == 0)
        release.set()
        deadline = time.time() + 20
        while eng.running and time.time() < deadline:
            time.sleep(0.05)
        c.check("all heavy layers finish, one after the other", len(started["heavy"]) == 5 and active["max_heavy"] == 1,
                f"{len(started['heavy'])} {active['max_heavy']}")
        c.check("nothing is left marked running", not eng.running, str(eng.running))
    finally:
        release.set()
        light_pool.shutdown(wait=True)
        heavy_pool.shutdown(wait=True)
    return c.done()


if __name__ == "__main__":
    sys.exit(main())
