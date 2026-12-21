"""A bad site.json is kept aside and its good fields survive; an asset's 2 h grace counts from when it
stopped being referenced (python -m tests.test_state_safety)."""
import json
import os
import sys
import tempfile
import types
from pathlib import Path

from tests import _fakes  # noqa: F401  (sets the throwaway roots)
from tests._fakes import Checks

from terracron_engine import store
from terracron_engine.live import state as st

GOOD = {"home": {"lat": 40.5, "lon": -105.1, "name": "Home"}, "callsign": "W1AW"}


def site_cases(c):
    root = Path(tempfile.mkdtemp(prefix="tc-state-"))
    raw = json.dumps(dict(GOOD, futureField=1)).encode()    # fails validation: a key this build does not know
    (root / "site.json").write_bytes(raw)
    s = st.State(root)
    site = s.get_site()
    c.check("good fields of an invalid site.json survive", site["home"] == GOOD["home"] and site["callsign"] == "W1AW", site)
    aside = root / "site.json.bad"
    c.check("the invalid file is kept aside, byte for byte", aside.exists() and aside.read_bytes() == raw)
    s.put_site(dict(site, units="metric"))
    c.check("a later save does not touch the kept copy", aside.exists() and aside.read_bytes() == raw)
    for _ in range(3):
        st.State(root)
    c.check("restarts add no more files than the one kept copy",
            sorted(p.name for p in root.glob("site.json*")) == ["site.json", "site.json.bad"])
    root = Path(tempfile.mkdtemp(prefix="tc-state-"))
    (root / "site.json").write_text('{"home": {"lat": 1')   # not JSON at all
    site = st.State(root).get_site()
    c.check("an unreadable site.json is kept aside too, defaults served",
            (root / "site.json.bad").exists() and (root / "site.json.bad").read_text() == '{"home": {"lat": 1' and site == st.DEFAULT_SITE, site)
    root = Path(tempfile.mkdtemp(prefix="tc-state-"))
    (root / "site.json").write_text(json.dumps(GOOD))
    s = st.State(root)
    c.check("a valid site.json leaves nothing aside", not (root / "site.json.bad").exists() and s.get_site()["callsign"] == "W1AW")
    try:
        st.validate_site(dict(GOOD, futureField=1))
        loose = True
    except st.Invalid:
        loose = False
    c.check("the API still rejects an unknown site field", not loose)


def gc_cases(c):
    now = [1_000_000.0]
    real = store.time
    store.time = types.SimpleNamespace(time=lambda: now[0])
    try:
        url = store.put_bytes(b"old image", "bin")
        path = store.WEB_ROOT / url
        os.utime(path, (now[0] - 3 * 3600,) * 2)             # published 3 h ago, replaced just now
        refs = {"layers": {"a": {"img": url}}}
        gone = {"layers": {}}
        store.gc(refs)
        store.gc(gone)
        c.check("a 3 h old file is kept right after it stops being referenced", path.exists())
        now[0] += store.KEEP_UNREFERENCED_S - 60
        store.gc(gone)
        c.check("still kept just inside the grace", path.exists())
        now[0] += 120
        store.gc(gone)
        c.check("deleted once the grace has passed", not path.exists())
        c.check("no bookkeeping left for a deleted file", not (store.LAYERS / ".unref.json").exists()
                 or not json.loads((store.LAYERS / ".unref.json").read_text()))
        # referenced again (content hash reused): the clock starts over
        url = store.put_bytes(b"reused", "bin")
        path = store.WEB_ROOT / url
        os.utime(path, (now[0] - 3 * 3600,) * 2)
        store.gc(gone)
        now[0] += store.KEEP_UNREFERENCED_S - 60
        store.gc({"layers": {"a": url}})                      # referenced again
        now[0] += 3600
        store.gc(gone)                                         # unreferenced again, 1 h later
        c.check("a file referenced again gets a fresh grace", path.exists())
        # a lost or corrupt record means "unsure": keep
        (store.LAYERS / ".unref.json").write_text("{not json")
        now[0] += 10 * 3600
        store.gc(gone)
        c.check("an unreadable record keeps files (clock restarts)", path.exists())
        now[0] += store.KEEP_UNREFERENCED_S + 60
        store.gc(gone)
        c.check("and they are still collected afterwards", not path.exists())
    finally:
        store.time = real


def main():
    c = Checks()
    site_cases(c)
    gc_cases(c)
    return c.done()


if __name__ == "__main__":
    sys.exit(main())
