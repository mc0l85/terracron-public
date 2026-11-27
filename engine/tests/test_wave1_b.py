"""Site document: the optional publicUrl (the address the on-screen QR code points a phone at) and the
read-only lanUrl the server reports while publicUrl is empty (cd engine && python -m tests.test_wave1_b; pytest runs it too).
No pytest import: the acceptance suite runs every engine test as a script with an interpreter that has none.
The HTTP API is open to the local network, so publicUrl is checked like every other site field."""
import http.client
import json
import shutil
import tempfile
from pathlib import Path

from tests import _fakes  # noqa: F401  (sets a throwaway web root / cache before the engine imports)
from terracron_engine import live
from terracron_engine.live import state as st


BAD = ["javascript:x", "http://u:p@h/", "https://clock.example/" + "a" * 280,
       "ftp://clock.example/", "https://clock.example/?a=1", "https://clock.example/#x",
       "http:///nohost", "http://h/\n", 7]


def req(port, method, path, body=None):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        c.request(method, path, body=None if body is None else json.dumps(body), headers={"Content-Type": "application/json"})
        r = c.getresponse()
        return r.status, json.loads(r.read())
    finally:
        c.close()


BASE = {"callsign": "", "units": "us", "timezone": ""}


def bad_public_url_refused(port, bad):
    code, body = req(port, "PUT", "/api/site", {**BASE, "publicUrl": bad})
    assert code == 400, body
    try:
        st.validate_site({"publicUrl": bad})
    except st.Invalid:
        return
    raise AssertionError(f"validate_site accepted {bad!r}")


def public_url_stored_and_returned(port):
    code, body = req(port, "PUT", "/api/site", {**BASE, "publicUrl": "https://clock.example/"})
    assert code == 200 and body["publicUrl"] == "https://clock.example/", body
    code, body = req(port, "GET", "/api/site")
    assert code == 200 and body["publicUrl"] == "https://clock.example/", body
    assert "lanUrl" not in body                          # only reported while publicUrl is empty


def empty_clears_and_lan_url_is_read_only(port):
    req(port, "PUT", "/api/site", {**BASE, "publicUrl": "https://clock.example/"})
    code, body = req(port, "PUT", "/api/site", {**BASE, "publicUrl": "", "lanUrl": "http://evil.example"})
    assert code == 200 and not body.get("publicUrl"), body
    code, body = req(port, "GET", "/api/site")
    assert not body.get("publicUrl")
    assert body.get("lanUrl") != "http://evil.example"   # a client never sets it
    lan = st.lan_url()
    if lan is None:
        assert "lanUrl" not in body
    else:
        assert body["lanUrl"] == lan and lan.startswith("http://") and not lan.startswith("http://127."), body
    # the page PUTs back what it read, lanUrl included: that must still save
    code, again = req(port, "PUT", "/api/site", body)
    assert code == 200, again


def lan_url_never_loopback():
    real = st.socket.socket
    try:
        _lan_url_cases()
    finally:
        st.socket.socket = real


def _lan_url_cases():
    class Sock:
        def __init__(self, ip): self.ip = ip
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def connect(self, addr): self.addr = addr
        def getsockname(self): return (self.ip, 5)
    for ip, want in (("192.0.2.3", "http://192.0.2.3"), ("127.0.0.1", None), ("0.0.0.0", None)):
        st.socket.socket = lambda *a, _ip=ip: Sock(_ip)
        assert st.lan_url() == want, ip
    def boom(*a):
        raise OSError("network unreachable")
    st.socket.socket = boom
    assert st.lan_url() is None


def main():
    tmp = Path(tempfile.mkdtemp(prefix="terracron-w1b-"))
    lv = live.standalone(0, tmp / "state", tmp / "cache", collectors=False)
    try:
        for bad in BAD:
            bad_public_url_refused(lv.port, bad)
        public_url_stored_and_returned(lv.port)
        empty_clears_and_lan_url_is_read_only(lv.port)
    finally:
        lv.stop()
        shutil.rmtree(tmp, ignore_errors=True)
    lan_url_never_loopback()
    print("PASS")
    return 0


def test_wave1_b():                                  # so pytest can run this file too
    assert main() == 0


if __name__ == "__main__":
    import sys
    sys.exit(main())
