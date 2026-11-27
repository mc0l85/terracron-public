"""Freshness attribution (python -m tests.test_freshness): past its budget
(2 x cadence + latency) a layer is "late" when the engine did its part (checked on
schedule, no error: the source has nothing newer) and "stale" when the engine's
side failed (an error, or no recent check / live-bus heartbeat)."""
import sys
import time

from terracron_engine.__main__ import Engine
from terracron_engine.layer import Layer


def main():
    now = time.time()
    data = Layer("t1", "data", "Map", 300, "x", run=lambda s: None, check=120, latency=600)   # budget 20 min, grace 6 min
    live = Layer("t2", "live", "Map", 60, "x", kind="live")                                    # budget 2 min
    cases = [
        ("within budget", data, {"data_time": now - 600, "checked": now - 30}, "ok"),
        ("source late: checked on time, no error", data, {"data_time": now - 3600, "checked": now - 60}, "late"),
        ("fetch error", data, {"data_time": now - 3600, "checked": now - 60, "error": "HTTP 500"}, "stale"),
        ("no check for 10 min", data, {"data_time": now - 3600, "checked": now - 600}, "stale"),
        ("live feed quiet, bus heartbeat recent", live, {"data_time": now - 900, "checked": now - 50}, "late"),
        ("live bus silent", live, {"data_time": now - 900, "checked": now - 900}, "stale"),
        ("live feed disconnected", live, {"data_time": now - 900, "checked": now - 20, "error": "ConnectionResetError"}, "stale"),
        ("browser layer", Layer("t3", "c", "Map", 60, "x", kind="client"), {}, None),
    ]
    bad = 0
    for name, l, st, want in cases:
        got, _ = Engine.freshness(l, st, now)
        bad += got != want
        print(f"{'ok  ' if got == want else 'FAIL'} {name}: {got} (want {want})")
    print("PASS" if not bad else f"FAIL ({bad} cases)")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
