"""A layer publish on a full web-root filesystem (python -m tests.test_enospc): the failure is
logged, shown in status.error, the next try waits for the layer's retry delay (no 5 s resubmit
loop), and `once` does not die with a traceback. Uses a real 64 KiB tmpfs inside an
unprivileged user+mount namespace (unshare -rm); prints SKIP and exits 0 where that is not allowed."""
import os
import shutil
import subprocess
import sys
import tempfile
import time


def outer():
    if not shutil.which("unshare"):
        print("SKIP  unshare not available")
        return 0
    d = tempfile.mkdtemp(prefix="terracron-enospc-")
    try:
        r = subprocess.run(
            ["unshare", "-rm", "sh", "-c",
             'mount -t tmpfs -o size=64k tmpfs "$1" && TERRACRON_WEB_ROOT="$1/www" TERRACRON_CACHE="$1/cache" '
             'TERRACRON_ENOSPC_INNER=1 exec python3 -m tests.test_enospc', "sh", d],
            capture_output=True, text=True, timeout=120)
        sys.stdout.write(r.stdout)
        if r.returncode != 0 and "mount:" in r.stderr and not r.stdout:
            print("SKIP  cannot mount a tmpfs here:", r.stderr.strip()[:200])
            return 0
        if r.returncode != 0:
            sys.stderr.write(r.stderr[-2000:])
        return r.returncode
    finally:
        shutil.rmtree(d, ignore_errors=True)


def inner():
    import logging
    sys.path.insert(0, ".")
    from tests._fakes import Checks
    from terracron_engine import __main__ as eng_mod
    from terracron_engine.layer import Layer, Update

    msgs = []

    class H(logging.Handler):
        def emit(self, rec):
            msgs.append(rec.getMessage())
    logging.getLogger("terracron").addHandler(H())

    c = Checks()
    big = os.urandom(300_000)                       # more than the 64 KiB filesystem holds
    layer = Layer("t1", "full-disk", "Map", 300, "x", retry=77,
                  run=lambda st: Update(time.time(), files={"blob": (big, "bin")}))
    free = shutil.disk_usage(os.environ["TERRACRON_WEB_ROOT"].rsplit("/", 1)[0]).free
    c.check("the web root filesystem really is tiny", free < 100_000, str(free))
    eng_mod.ALL[:] = [layer]
    eng = eng_mod.Engine([layer])
    before = time.time()
    rc, err = None, None
    try:
        rc = eng_mod.main(["once", "t1"])
    except BaseException as ex:
        err = f"{type(ex).__name__}: {ex}"
    c.check("once does not die with an exception", err is None, err)
    c.check("once reports failure (exit 1)", rc == 1, str(rc))
    res = eng.run_one(layer)
    st = eng.man["layers"]["t1"]["status"]
    c.check("run_one returns an error result", res.startswith("error"), res)
    c.check("status.error says no space", "No space left" in (st.get("error") or ""), str(st.get("error")))
    c.check("the failure is logged", any("t1" in m and "No space left" in m for m in msgs), str(msgs[-3:]))
    c.check("due advances by the retry delay, not 5 s", eng.due["t1"] >= before + 77 - 1, f"{eng.due['t1'] - before:.0f}s")
    return c.done()


if __name__ == "__main__":
    sys.exit(inner() if os.environ.get("TERRACRON_ENOSPC_INNER") else outer())
