"""FT-8 feed default (python -m tests.test_ft8_default): with TERRACRON_FT8_FEED unset the engine
subscribes to the broker's 1 % sample topic, never the full feed (~550 spots/s)."""
import os
import sys
import tempfile

TMP = tempfile.mkdtemp(prefix="terracron-ft8-test-")
os.environ["TERRACRON_WEB_ROOT"] = TMP + "/www"
os.environ["TERRACRON_CACHE"] = TMP + "/cache"
os.environ.pop("TERRACRON_FT8_FEED", None)
sys.path.insert(0, ".")

from terracron_engine import live  # noqa: E402
from terracron_engine.live import collectors  # noqa: E402


class Spy:
    started = []

    def __init__(self, lv, feed=None):
        self.feed = feed if feed is not None else "n/a"

    def start(self):
        Spy.started.append(self.feed)
        return None


def run(**kw):
    Spy.started.clear()
    real = live.COLLECTORS
    realcls = collectors.PSKReporter
    live.COLLECTORS = [Spy]
    collectors.PSKReporter = Spy                # the isinstance test in start() compares with this name
    lv = live.Live(live.StubEngine(["ft8"]), port=0, state_dir=TMP + "/state", cache_dir=TMP + "/c")
    try:
        lv.threads = []
        lv._thread = lambda *a, **k: None        # no http server / flusher for this check
        lv.start(**kw)
    finally:
        live.COLLECTORS = real
        collectors.PSKReporter = realcls
    return list(Spy.started)


def main():
    bad = []
    got = run()
    if got != ["sample"]:
        bad.append(f"unset env should give the sample feed, got {got}")
    os.environ["TERRACRON_FT8_FEED"] = "full"
    if run() != ["full"]:
        bad.append("explicit TERRACRON_FT8_FEED=full must still work")
    del os.environ["TERRACRON_FT8_FEED"]
    t = collectors.PSKReporter.topics(type("X", (), {"feed": "sample"})(), "")
    if not any("v2raw_1pc" in x for x in t):
        bad.append(f"sample feed topic wrong: {t}")
    for b in bad:
        print("FAIL", b)
    print("PASS" if not bad else "FAILED")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
