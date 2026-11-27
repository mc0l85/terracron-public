"""pytest over the tools' self-tests (python3 -m pytest tools -q). Each test_*.py here is a script
(python3 tools/test_<name>.py) with a test_<name>() wrapper that asserts its main() result. A file
whose import needs an optional package that this machine does not have (the map-build stack:
pyshp, shapely, numpy, Pillow ...) is SKIPPED with the package named, not reported as an error;
any other import error still fails."""
import importlib.util

import pytest

OPTIONAL = {"shapefile", "shapely", "numpy", "PIL", "pyproj", "fiona", "rasterio", "scipy", "h5py", "pygrib"}


def missing_optional(exc):
    """the optional top-level package an import error is about, when it is really not installed"""
    while exc is not None:
        if isinstance(exc, ModuleNotFoundError) and exc.name:
            top = exc.name.split(".")[0]
            if top in OPTIONAL and importlib.util.find_spec(top) is None:
                return top
        exc = exc.__cause__ or exc.__context__
    return None


class _Module(pytest.Module):
    def _getobj(self):
        try:
            return super()._getobj()
        except self.CollectError as e:
            top = missing_optional(e)
            if top:
                pytest.skip(f"optional package {top!r} is not installed", allow_module_level=True)
            raise


def pytest_pycollect_makemodule(module_path, parent):
    return _Module.from_parent(parent, path=module_path)
