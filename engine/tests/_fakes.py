"""Shared test helpers: a throwaway web root / cache, a stub for optional C
libraries that are not installed on every dev machine, and a fake HTTP server
that honours If-None-Match (patched over urllib.request.urlopen)."""
import os
import sys
import tempfile
import types
import urllib.error
import urllib.request

_TMP = tempfile.mkdtemp(prefix="terracron-test-")
os.environ.setdefault("TERRACRON_WEB_ROOT", os.path.join(_TMP, "www"))
os.environ.setdefault("TERRACRON_CACHE", os.path.join(_TMP, "cache"))


def stub_if_missing(*names):
    """Importable placeholder for h5py / pygrib when the real library is absent
    (the code under test is the logic around them, never the library)."""
    for n in names:
        try:
            __import__(n)
        except ImportError:
            sys.modules[n] = types.ModuleType(n)


class _Resp:
    def __init__(self, body, headers):
        self._body, self.headers = body, headers

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class FakeServer:
    """urlopen replacement: serves `body` with `etag`; answers 304 when the request
    carries that ETag. Counts requests."""
    def __init__(self, body, etag='"v1"'):
        self.body, self.etag, self.requests = body, etag, 0

    def urlopen(self, req, timeout=None):
        self.requests += 1
        if req.get_header("If-none-match") == self.etag:
            raise urllib.error.HTTPError(req.full_url, 304, "Not Modified", {}, None)
        return _Resp(self.body, {"ETag": self.etag})

    def install(self):
        self._orig = urllib.request.urlopen
        urllib.request.urlopen = self.urlopen
        return self

    def uninstall(self):
        urllib.request.urlopen = self._orig


class Checks:
    def __init__(self):
        self.bad = 0

    def check(self, name, ok, detail=""):
        self.bad += not ok
        print(f"{'ok  ' if ok else 'FAIL'} {name}" + (f" ({detail})" if detail and not ok else ""))

    def done(self):
        print("PASS" if not self.bad else f"FAIL ({self.bad} checks)")
        return 1 if self.bad else 0
