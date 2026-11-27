"""How the running engine decides its code was redeployed (python -m tests.test_code_signature).
  * the signature covers the file list AND the contents, not just the newest mtime: removing
    a module, or shipping files older than the newest one (rsync -t keeps source mtimes),
    still counts as a change;
  * a package that is missing for a moment (a directory swap) is "no signature", never a crash
    and never a change;
  * a restart is blocked while the new code has a layer module that fails to import (the
    engine would drop that layer from the manifest and restart the 48 h soak)."""
import os
import shutil
import sys
import tempfile
from pathlib import Path

from tests import _fakes
from tests._fakes import Checks

from terracron_engine import __main__ as eng_mod


def main():
    c = Checks()
    root = Path(tempfile.mkdtemp(prefix="terracron-sig-"))
    pkg = root / "terracron_engine"
    shutil.copytree(eng_mod.PKG, pkg, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    sig = lambda: eng_mod.code_signature(pkg)

    s0 = sig()
    c.check("signature is a stable string", isinstance(s0, str) and s0 == sig(), str(s0))

    # same size, same mtime, different bytes: the old max-mtime check saw nothing
    target = pkg / "sun.py"
    st = target.stat()
    data = target.read_bytes()
    target.write_bytes(data.replace(b"a", b"b", 1) if b"a" in data else data + b" ")
    os.utime(target, ns=(st.st_atime_ns, st.st_mtime_ns))
    s1 = sig()
    c.check("a content change with an unchanged mtime changes the signature", s1 != s0)
    target.write_bytes(data)
    os.utime(target, ns=(st.st_atime_ns, st.st_mtime_ns))
    c.check("restoring the bytes restores the signature", sig() == s0)

    # a removed module, with every remaining mtime older than the newest one
    extra = pkg / "layers" / "zz_extra.py"
    extra.write_text("LAYERS = []\n")
    s2 = sig()
    c.check("adding a module changes the signature", s2 != s0)
    extra.unlink()
    c.check("removing a module changes the signature (no newer mtime appears)", sig() == s0 and sig() != s2)

    (pkg / "__pycache__").mkdir(exist_ok=True)
    (pkg / "__pycache__" / "x.cpython-311.pyc").write_bytes(b"\0")
    (pkg.parent / "VERSION").write_text("abc1234\n")
    c.check("bytecode and VERSION do not count", sig() == s0)

    # mid-swap: the directory is gone for a moment
    moved = root / "terracron_engine.old"
    pkg.rename(moved)
    try:
        missing = eng_mod.code_signature(pkg)
    except Exception as ex:                           # noqa: BLE001
        missing = f"raised {type(ex).__name__}"
    moved.rename(pkg)
    c.check("a missing package gives no signature instead of raising", missing is None, str(missing))
    c.check("and the signature is back once it returns", sig() == s0)

    # restart gate: a module of the new code that cannot be imported blocks the restart
    known = set(eng_mod.modules_broken_in(root) or {})          # broken here for lack of an optional library
    ok = eng_mod.code_change_blockers(root, known)
    c.check("unchanged package: nothing blocks a restart", ok == {}, str(ok))
    broken = pkg / "layers" / "zz_broken.py"
    broken.write_text("raise ImportError('half-copied file')\n")
    bad = eng_mod.code_change_blockers(root, known)
    c.check("a layer module that fails to import blocks the restart", list(bad) == ["zz_broken"], str(bad))
    c.check("a module that was already broken before does not", eng_mod.code_change_blockers(root, known | {"zz_broken"}) == {})
    broken.write_text("def oops(:\n")
    bad = eng_mod.code_change_blockers(root, known)
    c.check("a syntax error blocks the restart", list(bad) == ["zz_broken"], str(bad))
    broken.unlink()
    c.check("the block lifts once the file is fixed", eng_mod.code_change_blockers(root, known) == {})
    (pkg / "layer.py").write_text("def oops(:\n")
    bad = eng_mod.code_change_blockers(root, known)
    c.check("a broken core module blocks the restart too", bool(bad), str(bad))

    shutil.rmtree(root, ignore_errors=True)
    return c.done()


if __name__ == "__main__":
    sys.exit(main())
