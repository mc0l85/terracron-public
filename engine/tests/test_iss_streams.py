"""A stream NASA no longer lists live is not republished as current (python -m tests.test_iss_streams)."""
import sys

from tests import _fakes
from tests._fakes import Checks

from terracron_engine import net
from terracron_engine.layers import client_layers as cl

HD = "Live High-Definition Views from the International Space Station"
LIVE = "Live Video from the International Space Station"


def page(*streams):
    return ("<html>" + "".join(
        '{"richItemRenderer":{"x":"i.ytimg.com/vi/%s/hq.jpg","title":{"content":"%s"},"badge":"LIVE"}}' % (vid, title)
        for title, vid in streams)).encode()


def run(state, body):
    real = net.get
    net.get = lambda *a, **k: body
    try:
        return cl.iss_streams(state), None
    except Exception as ex:
        return None, ex
    finally:
        net.get = real


def main():
    c = Checks()
    # 1. nothing is live any more, ids were stored from earlier runs: the layer is marked down
    state = {"hd": "OLDOLDOLD01", "live": "OLDOLDOLD02", "n": 2, "seen_live": True}
    up, err = run(state, page())
    c.check("empty live list with stored ids is an error (stream down), not an Update", up is None and isinstance(err, RuntimeError), repr(err))
    c.check("the stale ids are forgotten", "hd" not in state and "live" not in state, str(state))
    # 2. only one stream is still live: the other's old id is not published
    state = {"hd": "OLDOLDOLD01", "live": "OLDOLDOLD02", "n": 2, "seen_live": True}
    up, err = run(state, page((LIVE, "NEWNEWNEW02")))
    streams = (up.extra or {}).get("streams", {}) if up else {}
    c.check("the live stream is published", "NEWNEWNEW02" in str(streams), str(streams) + repr(err))
    c.check("the stream that dropped out is not republished", "OLDOLDOLD01" not in str(up.extra if up else "") and "hd" not in streams, str(streams))
    # 3. both live: unchanged behaviour
    state = {}
    up, err = run(state, page((HD, "HDHDHDHDHD1"), (LIVE, "LVLVLVLVLV2")))
    c.check("both live -> both published", up is not None and set(up.extra["streams"]) == {"hd", "live"}, repr(err))
    up2, err2 = run(state, page((HD, "HDHDHDHDHD1"), (LIVE, "LVLVLVLVLV2")))
    c.check("same page again -> Unchanged", up2 is None and type(err2).__name__ == "Unchanged", repr(err2))
    # 4. cold start with an unreadable page: no id is guessed; the display falls back to the channel embed
    state = {}
    up, err = run(state, page())
    c.check("cold start with nothing live is an error, no id is made up", up is None and isinstance(err, RuntimeError), repr(err))
    c.check("cold start stores no stream id", "hd" not in state and "live" not in state, str(state))
    return c.done()


if __name__ == "__main__":
    sys.exit(main())
