"""Test helper for test-stream.sh: the real live bus (engine/terracron_engine/live) on a free port with a
temp state directory, no collectors, no network. Prints the port, then runs until stdin closes.
  python3 -I test-engine.py <engine dir> <state dir>"""
import sys
from pathlib import Path

engine, state = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()
sys.path.insert(0, str(engine))
from terracron_engine import live  # noqa: E402

lv = live.standalone(0, state, state.parent / "cache-live", collectors=False)
print(lv.port, flush=True)
sys.stdin.read()
lv.stop()
