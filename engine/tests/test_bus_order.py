"""Concurrent flushes deliver in order (python -m tests.test_bus_order): a remove never overtakes
the items event it follows, so a client that replays the events never ends with a ghost spot."""
import json
import sys
import threading
import time

from tests._fakes import Checks

from terracron_engine.live import bus as busmod

TRIALS = 20


class Engine:
    def live_status(self, *a, **k):
        pass


def replay(sub):
    """What a client shows after the events in sub's queue: ids currently on the map."""
    shown = set()
    while not sub.q.empty():
        chunk = sub.q.get_nowait().decode()
        ev, data = chunk.split("\n")[0][7:], json.loads(chunk.split("\n")[1][6:])
        if ev == "items":
            shown |= {i["id"] for i in data["items"]}
        elif ev == "remove":
            shown -= set(data["ids"])
    return shown


def main():
    c = Checks()
    ghosts = 0
    for i in range(TRIALS):
        bus = busmod.Bus(Engine(), {"L": 100}, {"L": None})
        sub = bus.subscribe(["L"], "d")
        sub.q.get_nowait()                                   # the initial snapshot
        delivering = threading.Event()
        real_offer = sub.offer

        def slow_offer(chunk, real_offer=real_offer):        # the first flush is slow to hand its event over
            if chunk.startswith(b"event: items"):
                delivering.set()
                time.sleep(0.05)
            real_offer(chunk)
        sub.offer = slow_offer
        bus.publish("L", [{"id": "X", "t": 1e12}])
        a = threading.Thread(target=bus.flush)
        a.start()
        delivering.wait(5)                                   # flush A has taken the batch and is delivering it
        bus.remove("L", ["X"])
        bus.flush()                                          # flush B: its remove is delivered before A's items?
        a.join()
        bus.flush()
        if "X" in replay(sub):
            ghosts += 1
    c.check(f"no ghost item after {TRIALS} overlapping flushes", ghosts == 0, f"{ghosts} ghosts")
    return c.done()


if __name__ == "__main__":
    sys.exit(main())
