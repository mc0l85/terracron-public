"""What a 403 says about who sent it, and only what the reply shows (python -m tests.test_net_challenge).

volcano.si.edu answers every client, whatever its User-Agent, with HTTP 403 and
"cf-mitigated: challenge" to python-urllib and the engine's own client; curl gets the same 403 from
"server: cloudflare" without that header (checked 2026-10-11 from two networks). The status page names
what the reply shows, rather than a bare "HTTP 403" (which reads like a header or URL bug) or a claim
about every client."""
import io
import sys
import urllib.error
import urllib.request

from tests import _fakes
from tests._fakes import Checks

from terracron_engine import net
from terracron_engine.layers import volcanoes


def main():
    c = Checks()
    real = urllib.request.urlopen

    def challenge(req, timeout=None):
        raise urllib.error.HTTPError(req.full_url, 403, "Forbidden", {"cf-mitigated": "challenge", "Server": "cloudflare"}, io.BytesIO(b"x"))

    def plain(req, timeout=None):
        raise urllib.error.HTTPError(req.full_url, 403, "Forbidden", {"Server": "nginx"}, io.BytesIO(b"x"))
    def cf_block(req, timeout=None):
        raise urllib.error.HTTPError(req.full_url, 403, "Forbidden", {"Server": "cloudflare"}, io.BytesIO(b"x"))

    def get_msg():
        try:
            net.get("https://example.org/feed.xml")
            return ""
        except RuntimeError as ex:
            return str(ex)
    try:
        urllib.request.urlopen = challenge
        try:
            net.get("https://example.org/feed.xml")
            msg = ""
        except RuntimeError as ex:
            msg = str(ex)
        c.check("a Cloudflare challenge 403 says so", "bot challenge" in msg.lower() and "403" in msg, msg)
        c.check("it does not claim every client is refused", "every client" not in msg.lower() and "not fixable" not in msg.lower(), msg)
        urllib.request.urlopen = cf_block
        msg = get_msg()
        c.check("a Cloudflare 403 without the challenge header does not claim a bot challenge",
                "cloudflare" in msg.lower() and "bot challenge" not in msg.lower() and msg.startswith("HTTP 403"), msg)
        urllib.request.urlopen = plain
        try:
            net.get("https://example.org/feed.xml")
            msg = ""
        except RuntimeError as ex:
            msg = str(ex)
        c.check("an ordinary 403 keeps the plain message", msg == "HTTP 403 for https://example.org/feed.xml", msg)
    finally:
        urllib.request.urlopen = real
    # the weekly report is a once-a-week file: a refused request is retried every 30 min, not every 5
    vol = next(l for l in volcanoes.LAYERS if l.id == "volcanoes")
    c.check("volcanoes does not retry a refused weekly fetch every 5 minutes", vol.retry >= 1800, str(vol.retry))
    return c.done()


if __name__ == "__main__":
    sys.exit(main())
