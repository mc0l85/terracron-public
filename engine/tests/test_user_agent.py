"""Outbound User-Agent (python -m tests.test_user_agent): one TerraCron UA everywhere, with the
operator's contact from TERRACRON_CONTACT (api.weather.gov asks for contact info in the UA)."""
import os
import re
import sys
import tempfile
import urllib.request
from pathlib import Path

os.environ.setdefault("TERRACRON_CACHE", "/tmp/terracron-ua-test-cache")
sys.path.insert(0, ".")

from terracron_engine import net  # noqa: E402
from terracron_engine.live import collectors, geo, server  # noqa: E402

SEEN = []


class Resp:
    headers = {}
    def __enter__(self): return self
    def __exit__(self, *a): return False
    def read(self, n=-1): return b"{}"


def fake_urlopen(req, timeout=None):
    SEEN.append(req.get_header("User-agent"))
    return Resp()


def main():
    bad = []
    real = urllib.request.urlopen
    urllib.request.urlopen = fake_urlopen
    try:
        os.environ["TERRACRON_CONTACT"] = "ops@example.org"
        net.get("https://example.org/a")
        collectors.http_get("https://api.weather.gov/alerts/active?status=actual")
        server.Geocoder().search("Paris")
        try:
            geo.load_cty(Path(tempfile.mkdtemp()))     # the fake body is not a cty.dat; only the request matters
        except ValueError:
            pass
        for ua in SEEN:
            if not ua or not ua.startswith("TerraCron/") or "ops@example.org" not in ua:
                bad.append(f"UA lacks TerraCron name or contact: {ua!r}")
        if len(SEEN) < 3:
            bad.append(f"expected 3+ requests, saw {len(SEEN)}")
        del os.environ["TERRACRON_CONTACT"]
        SEEN.clear()
        net.get("https://example.org/b")
        if not SEEN or not SEEN[0].startswith("TerraCron/") or "@" in SEEN[0]:
            bad.append(f"UA without contact wrong: {SEEN}")
    finally:
        urllib.request.urlopen = real
    root = Path(__file__).resolve().parent.parent.parent
    for p in list((root / "engine").rglob("*.py")) + list((root / "tools").glob("*.py")):
        if p.name != "test_user_agent.py" and re.search(r"personal [a-z -]*display\)", p.read_text()):
            bad.append(f"old UA text in {p.relative_to(root)}")
    for b in bad:
        print("FAIL", b)
    print("PASS" if not bad else "FAILED")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
