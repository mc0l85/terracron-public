"""Server-side validation of a display's settings document, and the cap on the
number of displays (python -m tests.test_settings_validation). The HTTP API is open to
the local network, so a document must be checked against the same types and ranges the
settings page offers (web/schema.js DEFAULTS), not just "is a JSON object"."""
import copy
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from tests._fakes import Checks

from terracron_engine.live import state as st

SCHEMA_JS = Path(__file__).resolve().parents[2] / "web" / "schema.js"
IDS_JS = SCHEMA_JS.with_name("ids.js")        # schema.js names layers through LID (a browser global)


def rejected(doc):
    try:
        st.validate_settings(doc)
    except st.Invalid:
        return True
    return False


def js_defaults():
    """DEFAULTS exactly as the settings page defines them (needs node)."""
    if not shutil.which("node"):
        return None
    out = subprocess.run(["node", "-e", f"globalThis.LID = require({json.dumps(str(IDS_JS))}).LID;"
                          f"console.log(JSON.stringify(require({json.dumps(str(SCHEMA_JS))}).DEFAULTS))"],
                         capture_output=True, text=True, timeout=20)
    return json.loads(out.stdout) if out.returncode == 0 else None


def main():
    c = Checks()
    defaults = js_defaults()
    if defaults is None:
        print("skip  schema.js DEFAULTS (node not available): using a built-in sample")
        defaults = {"autocycle": "off", "autocycleSec": 60, "dark": 55, "layers": {}, "profileRotate": 0,
                    "sats": {"iss": {"name": True, "trail": 45}}, "customPins": [], "styles": {}}
    else:
        c.check("every key of web/schema.js DEFAULTS is known to the server",
                set(defaults) <= set(st.SETTINGS_SPEC), str(sorted(set(defaults) - set(st.SETTINGS_SPEC))))
    c.check("the page's own DEFAULTS validate", not rejected(defaults))
    c.check("empty settings validate", not rejected({}))
    c.check("unknown scalar keys stay allowed (older pages)", not rejected({"theme": "night", "kiosk": True, "a": 1}))
    c.check("a realistic saved document validates", not rejected(
        {**defaults, "layers": {"ft8": 80, "nws-alerts": 100}, "layerSets": {"amateur-satellites": ["iss", "fm"], "precip-radar": "radar"},
         "profile": "Ham", "profileRotate": 15, "hamBands": {"20m": False},
         "customPins": [{"label": "Home", "lat": 41.5, "lon": -93.6, "color": "#ff0000"}],
         "reloadNonce": 1791000000000, "manualTime": "2026-12-21T12:00", "center": -45, "scroll": "fixed"}))

    base = copy.deepcopy(defaults)

    def bad(name, **kw):
        c.check(f"refused: {name}", rejected({**base, **kw}))

    bad("autocycleSec 0 (the kiosk-thrash PUT)", autocycle="cycle", autocycleSec=0)
    bad("autocycleSec 1e9", autocycleSec=10 ** 9)
    bad("autocycleSec as a string", autocycleSec="60")
    bad("autocycleSec as a bool", autocycleSec=True)
    bad("autocycle not a known mode", autocycle="always")
    bad("profileRotate negative", profileRotate=-5)
    bad("profileRotate 99999", profileRotate=99999)
    bad("dark 101", dark=101)
    bad("zoom a number", zoom=7)
    bad("zoom very long", zoom="x" * 500)
    bad("toggle as a number", sun=1)
    bad("font unknown", font="comic")
    bad("callsignColor not #rrggbb", callsignColor="red")
    bad("callsignX out of range", callsignX=100000)
    bad("hamCall too long", hamCall="W" * 40)
    bad("manualTime too long", manualTime="9" * 100)
    bad("layers: id with upper case and a slash", layers={"Abc/x": 50})
    bad("layers: id too long", layers={"a" * 40: 50})
    bad("layers: id with a space", layers={"precip radar": 50})
    bad("layers: opacity 500", layers={"ft8": 500})
    bad("layers: opacity as text", layers={"ft8": "high"})
    bad("layers: 5000 entries", layers={str(i): 1 for i in range(5000)})
    bad("layers is a list", layers=[1, 2])
    bad("sats: unknown satellite", sats={"evil": {"name": True}})
    bad("sats: trail as text", sats={"iss": {"trail": "long"}})
    bad("hamBands not an object", hamBands=[1])
    bad("customPins: 500 pins", customPins=[{"label": "p", "lat": 1, "lon": 1, "color": "#000000"}] * 500)
    bad("customPins: lat 200", customPins=[{"label": "p", "lat": 200, "lon": 1, "color": "#000000"}])
    bad("customPins: not a list", customPins={"a": 1})
    bad("styles is a list", styles=[1])
    bad("reloadNonce as text", reloadNonce="now")
    bad("unknown key holding an object", sneaky={"x": {"y": 1}})
    bad("unknown key holding a long text", sneaky="z" * 5000)
    bad("unknown key name with odd characters", **{"../x": 1})
    bad("more than 20 unknown keys", **{f"k{i}": i for i in range(25)})
    bad("NaN", dark=float("nan"))
    bad("clockPos not a position", clockPos="left")
    bad("clockPos as a number", clockPos=1)
    bad("idlWhite as text", idlWhite="yes")
    bad("idlWhite as a number", idlWhite=1)
    bad("pipStream not a stream choice", pipStream="both")
    bad("displayMode not a mode", displayMode="film")
    bad("displayMode as a number", displayMode=1)
    bad("displayMode as a bool", displayMode=True)
    bad("displayMode empty", displayMode="")
    c.check("displayMode: standard and mechanical validate", all(not rejected({**base, "displayMode": m}) for m in ("standard", "mechanical")))
    c.check("the page default is displayMode standard (nothing changes for existing installs)", defaults.get("displayMode", "standard") == "standard")
    c.check("pipStream: hd, live and swap validate", all(not rejected({**base, "pipStream": p}) for p in ("hd", "live", "swap")))
    c.check("clockPos: top, middle and bottom validate", all(not rejected({**base, "clockPos": p}) for p in ("top", "middle", "bottom")))
    c.check("idlWhite: true and false validate", all(not rejected({**base, "idlWhite": b}) for b in (True, False)))
    c.check("the page defaults are clockPos bottom, idlWhite on (nothing changes for existing installs)",
            defaults.get("clockPos", "bottom") == "bottom" and defaults.get("idlWhite", True) is True)
    bad("displayMode not a known mode", displayMode="retro")
    bad("displayMode as a bool", displayMode=True)
    bad("displayMode as a number", displayMode=1)
    c.check("displayMode: standard and mechanical validate", all(not rejected({**base, "displayMode": m}) for m in ("standard", "mechanical")))
    c.check("refused: a list", rejected([1, 2]))
    c.check("refused: null", rejected(None))

    # the display cap
    d = tempfile.mkdtemp(prefix="terracron-state-")
    s = st.State(d)
    cap = st.MAX_DISPLAYS
    c.check("the display cap is a sane number", 8 <= cap <= 256, str(cap))
    for i in range(cap):
        s.put_settings(f"d{i}", {"dark": 50})
    try:
        s.put_settings("one-too-many", {"dark": 50})
        refused = False
    except st.Invalid:
        refused = True
    c.check("a new display beyond the cap is refused", refused)
    c.check("... and no file was created for it", "one-too-many" not in s.list_displays())
    try:
        s.put_settings("d0", {"dark": 60})
        updated = True
    except st.Invalid:
        updated = False
    c.check("an existing display can still be updated at the cap", updated and s.get_settings("d0") == {"dark": 60})
    return c.done()


if __name__ == "__main__":
    sys.exit(main())
