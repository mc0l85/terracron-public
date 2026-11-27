"""JTWC products that are not warnings, and per-system failures (python -m tests.test_storms_jtwc).

2026-10-11: the JTWC feed listed wp9526.tcw, a Tropical Cyclone Formation Alert (an invest, not yet a
warned cyclone, so no "T000" forecast lines). parse_tcw died with "list index out of range", which
was appended to the layer note while the layer said ok. Samples are the real products fetched that day."""
import sys
import time
from pathlib import Path

from tests import _fakes
from tests._fakes import Checks

from terracron_engine.layers import storms

SAMPLES = Path(__file__).parent / "samples"
ALERT = (SAMPLES / "jtwc_wp9526_formation_alert.tcw").read_text(encoding="latin-1")
WARNING = (SAMPLES / "jtwc_wp2826_warning.tcw").read_text(encoding="latin-1")
RSS = ("<rss><channel><item><description>"
       "products/wp2826.tcw products/wp9526.tcw products/wp7726.tcw products/ep2026.tcw"
       "</description></item></channel></rss>")


def main():
    c = Checks()

    # a real warning still parses
    w = storms.parse_tcw(WARNING)
    c.check("a warning parses (28W, 25 kt, 4 forecast points)", (w["id"], w["kt"], len(w["fcst"])) == ("28W", 25, 4),
            f"{w['id']} {w['kt']} {len(w['fcst'])}")

    # a formation alert is recognised by name, not by an IndexError
    try:
        storms.parse_tcw(ALERT)
        got = "parsed"
    except storms.NotAWarning as ex:
        got = f"NotAWarning: {ex}"
    except Exception as ex:
        got = f"{type(ex).__name__}: {ex}"
    c.check("a formation alert raises NotAWarning (not IndexError)", got.startswith("NotAWarning") and "formation alert" in got.lower(), got)

    # the product type is its own line: a real warning that merely quotes the phrase is still a warning,
    # and an alert is an alert even when its text never says the phrase
    quoted = WARNING.replace("SUBJ:", "THIS CANCELS AND SUPERSEDES REF A (WTPN21 PGTW 110800), A TROPICAL CYCLONE FORMATION ALERT.\nSUBJ:", 1)
    try:
        q = storms.parse_tcw(quoted)
        got = f"parsed {q['id']}"
    except Exception as ex:
        got = f"{type(ex).__name__}: {ex}"
    c.check("a warning that quotes the formation-alert phrase still parses", got == "parsed 28W", got)
    bare_alert = ALERT.replace("TROPICAL CYCLONE FORMATION ALERT", "SYSTEM OF INTEREST")
    try:
        storms.parse_tcw(bare_alert)
        got = "parsed"
    except storms.NotAWarning:
        got = "NotAWarning"
    except Exception as ex:
        got = f"{type(ex).__name__}: {ex}"
    c.check("an ALERT product is skipped by its product-type line, whatever its text says", got == "NotAWarning", got)

    # a file that is neither says what is wrong with it
    try:
        storms.parse_tcw("WARNING\n\nnot a product\n")
        got = "parsed"
    except Exception as ex:
        got = f"{type(ex).__name__}: {ex}"
    c.check("a malformed product raises ValueError naming the problem, not IndexError",
            got.startswith("ValueError") and "header" in got.lower(), got)

    # the whole source: one alert, one broken product, one good warning
    files = {"rss": RSS, "wp2826.tcw": WARNING, "wp9526.tcw": ALERT, "wp7726.tcw": "WARNING\n\ngarbage\n"}

    def fake_fetch(state, url, timeout=60):
        if url == storms.JTWC_RSS:
            return files["rss"].encode(), True
        name = url.rsplit("/", 1)[1]
        if name.endswith(".kmz"):
            raise RuntimeError("HTTP 404")
        return files[name].encode(), True
    real_fetch, real_nhc, real_surface = storms._fetch_v, storms._nhc, storms._surface
    storms._fetch_v = fake_fetch
    storms._nhc = lambda state: []
    storms._surface = lambda state: {"t": time.time(), "shapes": [], "points": [], "n": (0, 0)}
    try:
        up = storms.storms({})
    finally:
        storms._fetch_v, storms._nhc, storms._surface = real_fetch, real_nhc, real_surface

    probs = up.problems or []
    c.check("the broken product is a named problem", any(p.startswith("wp7726:") for p in probs), str(probs))
    c.check("the lost danger swath of the good warning is a named problem", any(p.startswith("wp2826:") and "danger swath" in p for p in probs), str(probs))
    c.check("the formation alert is not a problem (it is not a cyclone yet)", not any(p.startswith("wp9526") for p in probs), str(probs))
    c.check("the formation alert is not drawn as a cyclone", "1 tropical cyclones" in up.note and "9526" not in str(up.panel), up.note)
    c.check("the note says the alert was seen and why it is not drawn", "wp9526" in up.note and "formation alert" in up.note.lower(), up.note)
    c.check("failures are not buried in the note", "list index" not in up.note and "garbage" not in up.note, up.note)

    # a changed problem list is a changed result: same storms + same fronts, new failure => republished
    st = {}
    files["wp7726.tcw"] = ALERT                                      # first an alert (no problem), same drawn storms
    storms._fetch_v, storms._nhc, storms._surface = fake_fetch, (lambda s: []), (lambda s: {"t": 1.0, "shapes": [], "points": [], "n": (0, 0)})
    try:
        a = storms.storms(st)
        files["wp7726.tcw"] = "WARNING\n\ngarbage\n"
        try:
            b = storms.storms(st)
            again = "republished"
        except Exception as ex:
            again = type(ex).__name__
    finally:
        storms._fetch_v, storms._nhc, storms._surface = real_fetch, real_nhc, real_surface
    c.check("a system that starts failing is republished, not hidden behind Unchanged", again == "republished", again)
    return c.done()


if __name__ == "__main__":
    sys.exit(main())
