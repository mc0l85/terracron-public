"""asset gc racing put_bytes of the same content (python -m tests.test_store_race): put_bytes never
raises and never returns the URL of a file gc has just deleted."""
import os
import sys
import threading
import time

from tests import _fakes
from tests._fakes import Checks

from terracron_engine import store

TRIALS = 3000


def main():
    c = Checks()
    sys.setswitchinterval(1e-6)                      # make thread switches land inside the check-then-act windows
    data = b"x" * 64
    errors, ghosts = [], []
    old = time.time() - store.KEEP_UNREFERENCED_S - 600
    for i in range(TRIALS):
        url = store.put_bytes(data, "bin")
        path = store.WEB_ROOT / url
        os.utime(path, (old, old))                   # unreferenced and old enough to be collected
        gate = threading.Barrier(2)

        def do_gc():
            gate.wait()
            try:
                store.gc({"layers": {}})
            except Exception as ex:
                errors.append(f"gc: {type(ex).__name__}: {ex}")

        def do_put():
            gate.wait()
            try:
                u = store.put_bytes(data, "bin")
                if not (store.WEB_ROOT / u).exists():
                    ghosts.append(i)
            except Exception as ex:
                errors.append(f"put: {type(ex).__name__}: {ex}")

        ts = [threading.Thread(target=do_gc), threading.Thread(target=do_put)]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        if errors or ghosts:
            break
    c.check(f"no exception in {TRIALS} gc-vs-put_bytes races", not errors, errors[0] if errors else "")
    c.check("put_bytes never returns a path that gc has just deleted", not ghosts, f"trial {ghosts[:1]}")
    return c.done()


if __name__ == "__main__":
    sys.exit(main())
