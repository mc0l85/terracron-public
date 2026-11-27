"""pytest over the engine's tests (python3 -m pytest engine/tests -q).

Most files here are scripts (python -m tests.<name>, from engine/): their test_* functions are
helpers that main() calls with arguments, and each sets environment and module state for one run
per process. So a script-style file (a main() and an `if __name__ == "__main__"` block) is
collected as ONE item that runs it exactly as a script, in its own process from engine/, and
passes when it exits 0 — its helpers are not collected. pytest-style files (no main) are
collected as usual. A file that needs an optional package this machine does not have (h5py,
pygrib, ...) is SKIPPED with the package named; any other failure still fails."""
import ast
import importlib.util
import re
import subprocess
import sys
from pathlib import Path

import pytest

ENGINE = Path(__file__).resolve().parent.parent
OPTIONAL = {"h5py", "hdf5plugin", "pygrib", "lerc", "numpy", "PIL"}


def absent(name):
    top = (name or "").split(".")[0]
    return top if top in OPTIONAL and importlib.util.find_spec(top) is None else None


def is_script(path):
    tree = ast.parse(path.read_text())
    has_main = any(isinstance(n, ast.FunctionDef) and n.name == "main" for n in tree.body)
    guard = any(isinstance(n, ast.If) and "__main__" in ast.unparse(n.test) for n in tree.body)
    return has_main and guard


class ScriptFailed(Exception):
    pass


class ScriptItem(pytest.Item):
    def runtest(self):
        r = subprocess.run([sys.executable, "-m", f"tests.{self.path.stem}"], cwd=ENGINE,
                           capture_output=True, text=True, timeout=900)
        if r.returncode == 0:
            return
        m = re.search(r"ModuleNotFoundError: No module named '([\w.]+)'", r.stderr)
        if m and absent(m.group(1)):
            pytest.skip(f"optional package {absent(m.group(1))!r} is not installed")
        raise ScriptFailed(f"python -m tests.{self.path.stem} exited {r.returncode}\n"
                           + "\n".join((r.stdout + r.stderr).splitlines()[-40:]))

    def repr_failure(self, excinfo):
        if excinfo.errisinstance(ScriptFailed):
            return str(excinfo.value)
        return super().repr_failure(excinfo)

    def reportinfo(self):
        return self.path, 0, f"python -m tests.{self.path.stem}"


class ScriptFile(pytest.File):
    def collect(self):
        yield ScriptItem.from_parent(self, name=self.path.stem)


class _Module(pytest.Module):
    def _getobj(self):
        try:
            return super()._getobj()
        except self.CollectError as e:
            exc = e
            while exc is not None:
                if isinstance(exc, ModuleNotFoundError) and absent(exc.name):
                    pytest.skip(f"optional package {absent(exc.name)!r} is not installed", allow_module_level=True)
                exc = exc.__cause__ or exc.__context__
            raise


def pytest_pycollect_makemodule(module_path, parent):
    if is_script(module_path):
        return ScriptFile.from_parent(parent, path=module_path)
    return _Module.from_parent(parent, path=module_path)
