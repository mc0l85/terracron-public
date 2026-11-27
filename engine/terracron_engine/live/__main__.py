"""Run the live bus without the layer engine:

  python -m terracron_engine.live [--port 8417] [--state DIR] [--cache DIR] [--no-collectors] [--ft8 full|sample]
"""
import argparse
import logging
import sys
import time

from . import standalone


def main(argv):
    ap = argparse.ArgumentParser(prog="python -m terracron_engine.live")
    ap.add_argument("--port", type=int, default=8417)
    ap.add_argument("--state", default=None, help="state dir (default $TERRACRON_STATE or /var/lib/terracron/state)")
    ap.add_argument("--cache", default=None, help="cache dir (default <state>/../cache-live)")
    ap.add_argument("--no-collectors", action="store_true")
    ap.add_argument("--ft8", choices=("full", "sample"), default=None)
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", stream=sys.stdout)
    live = standalone(a.port, a.state, a.cache, collectors=not a.no_collectors, ft8_feed=a.ft8)
    print(f"live bus on http://127.0.0.1:{live.port}/live/status", flush=True)
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        live.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
