"""Layer ids are slugs and the old catalog numbers still work (python -m tests.test_layer_ids).
Reads the layer sources and web/ids.js as text (h5py / pygrib are not needed)."""
import json
import re
import sys
import tempfile
from pathlib import Path

from terracron_engine import layer_ids
from terracron_engine.live import state as st
from terracron_engine.live.__init__ import CAPS, WINDOWS
from terracron_engine.live.server import LAYERS_RE

ROOT = Path(__file__).resolve().parents[2]
LAYERS = ROOT / "engine" / "terracron_engine" / "layers"
WEB = ROOT / "web"
bad = []


def check(name, ok, detail=""):
    if not ok:
        bad.append(f"{name} {detail}".strip())


def source_ids():
    """Every layer, client layer and combo id in the layer modules, in file order."""
    ids = []
    for p in sorted(LAYERS.glob("*.py")):
        text = p.read_text()
        ids += re.findall(r'\b(?:Layer|client)\(\s*"([^"]+)"', text)
        ids += re.findall(r'"id":\s*"([^"]+)",\s*"name"', text)
    return ids


# layers built after the numbered catalog was mapped: they have no legacy number
NATIVE = {"population-density", "shipping-lanes", "airline-routes"}


def main():
    text = {p.name: p.read_text() for p in LAYERS.glob("*.py")}
    ids = source_ids()
    check("layer ids are unique", len(ids) == len(set(ids)), str(sorted(i for i in set(ids) if ids.count(i) > 1)))
    # layers built after the numbered catalog was mapped have no legacy number; any lane may add more, so the
    # native set is whatever the numbered table does not name (this lane's own must be among them)
    native = set(ids) - set(layer_ids.LEGACY.values())
    check("57 numbered layers + the native ones (the built-in weather bundles are gone)", len(ids) == 57 + len(native) and len(layer_ids.LEGACY) == 57, f"{len(ids)} layers, {len(native)} native, {len(layer_ids.LEGACY)} numbered")
    check("the native layers exist", NATIVE <= native, str(sorted(NATIVE - native)))
    check("every id is slug-shaped", all(layer_ids.SLUG_RE.match(i) for i in ids), str([i for i in ids if not layer_ids.SLUG_RE.match(i)]))
    legacy = layer_ids.LEGACY
    check("the legacy table maps each number to exactly one existing layer", len(set(legacy.values())) == len(legacy) and set(legacy.values()) <= set(ids),
          f"stray {sorted(set(legacy.values()) - set(ids))}")
    check("legacy keys are numbers", all(k.isdigit() for k in legacy))
    check("no layer is still declared under a number",
          not any(re.search(r'\b(?:Layer|client)\(\s*"[0-9]+"', t) or re.search(r'"id":\s*"[0-9]+"', t) for t in text.values()))
    # references between layers resolve
    everything = "\n".join(text.values())
    refs = set(re.findall(r'uses=\(([^)]*)\)', everything))
    refs = {r for grp in refs for r in re.findall(r'"([^"]+)"', grp)}
    for m in re.findall(r'"members":\s*\[([^\]]*)\]', everything):
        refs |= set(re.findall(r'"([^"]+)"', m))
    check("uses= and combo members name existing layers", refs <= set(ids), str(sorted(refs - set(ids))))
    live_refs = set(CAPS) | set(WINDOWS) | {i for p in st.DEFAULT_PRESETS.values() for i in p["layers"]}
    check("live caps, windows and seed presets name existing layers", live_refs <= set(ids), str(sorted(live_refs - set(ids))))
    check("seed presets are written in slugs", not any(layer_ids.canon(i) != i for p in st.DEFAULT_PRESETS.values() for i in p["layers"]))

    # the browser table is the same table
    js = (WEB / "ids.js").read_text()
    rows = re.findall(r'\["(\w+)", "([a-z][a-z0-9-]*)", "(\d+)"\]', js)
    check("web/ids.js has the same legacy table", {n: s for _, s, n in rows} == legacy,
          f"{len(rows)} rows vs {len(legacy)}")
    check("web/ids.js drops the same removed bundle ids", set(re.findall(r'"([0-9a-z-]+)"', re.search(r"REMOVED_LAYER_IDS = new Set\(\[(.*?)\]\)", js, re.S).group(1))) == set(layer_ids.REMOVED))
    check("web/ids.js has the same set aliases", '"power-plants": { lng: "gas" }' in js and layer_ids.SET_ALIAS == {"power-plants": {"lng": "gas"}})
    check("web/ids.js constant names are unique", len({c for c, _, _ in rows}) == len(rows))
    used = set()
    for p in sorted(WEB.glob("*.js")):
        if p.name != "ids.js":
            used |= set(re.findall(r"\bLID\.(\w+)", p.read_text()))
    check("every LID.<name> the web scripts use exists in web/ids.js", used <= {c for c, _, _ in rows}, str(sorted(used - {c for c, _, _ in rows})))
    leftover = []
    for p in sorted(WEB.glob("*.js")):
        if p.name == "ids.js":
            continue
        leftover += [f"{p.name}: {m}" for m in re.findall(r'["\'](%s)["\']' % "|".join(legacy), p.read_text())]
    check("no web script names a layer by its number", not leftover, str(leftover[:5]))

    # old numbers still work on the way in
    check("canon: number -> slug, slug and unknown unchanged",
          layer_ids.canon("1190") == "precip-radar" and layer_ids.canon("precip-radar") == "precip-radar" and layer_ids.canon("nope") == "nope")
    check("canon_keys: the slug's value wins", layer_ids.canon_keys({"1190": 1, "precip-radar": 2, "1201": 3}) == {"precip-radar": 2, "temperature": 3})
    check("the live server accepts slugs and numbers, not junk",
          LAYERS_RE.match("ft8,wspr") and LAYERS_RE.match("1741,wspr") and not LAYERS_RE.match("FT8") and not LAYERS_RE.match("a/b")
          and not LAYERS_RE.match("ft8,"))
    with tempfile.TemporaryDirectory() as d:
        s = st.State(d)
        got = s.put_settings("main", {"layers": {"1190": 50, "1201": 60}, "layerSets": {"71": "cloudcover"}})
        check("put_settings stores slugs", got["layers"] == {"precip-radar": 50, "temperature": 60} and got["layerSets"] == {"forecast-fields": "cloudcover"}, str(got))
        check("...and reads them back as slugs", json.loads((Path(d) / "settings" / "main.json").read_text())["layers"] == {"precip-radar": 50, "temperature": 60})
        (Path(d) / "settings" / "old.json").write_text(json.dumps({"layers": {"183": 90}, "theme": "night"}))
        check("a settings file written before the rename is read as slugs", s.get_settings("old") == {"layers": {"earthquakes": 90}, "theme": "night"}, str(s.get_settings("old")))
        pre = s.put_presets({"P": {"layers": {"1194": 90}, "sets": {"71": "wind"}}})
        check("put_presets stores slugs", pre == {"P": {"layers": {"satellite-clouds": 90}, "sets": {"forecast-fields": "wind"}}}, str(pre))
        (Path(d) / "presets.json").write_text(json.dumps({"Q": {"layers": {"1216": 85}}}))
        check("a presets file written before the rename is read as slugs", s.get_presets() == {"Q": {"layers": {"sea-surface-temp": 85}}}, str(s.get_presets()))
        # the removed weather bundles: an old file, preset or URL naming one is read as if it did not
        gone = ["1217", "1218", "1219", "1220", "1221", "1591", "radar-storms-lightning", "winds-jet-ir", "fire-weather-hotspots"]
        check("the bundles' numbers are no longer in the legacy table", not set(gone[:6]) & set(legacy))
        check("no layer module declares a bundle", not any("COMBOS = [" in t for t in text.values()))
        got = s.put_settings("main", {"layers": {**{g: 50 for g in gone}, "precip-radar": 85, "1201": 60}, "profile": "Mine"})
        check("put_settings drops a removed bundle id and keeps the layers picked one by one",
              got["layers"] == {"precip-radar": 85, "temperature": 60} and got["profile"] == "Mine", str(got))
        pre = s.put_presets({"Old": {"layers": {"1217": 90, "1190": 70}}})
        check("put_presets drops a removed bundle id, keeps the rest", pre == {"Old": {"layers": {"precip-radar": 70}}}, str(pre))
        (Path(d) / "presets.json").write_text(json.dumps({"Old": {"layers": {"winds-jet-ir": 90, "ft8": 60}}}))
        check("a presets file naming a removed bundle reads without it", s.get_presets() == {"Old": {"layers": {"ft8": 60}}}, str(s.get_presets()))
        check("canon_keys alone drops them", layer_ids.canon_keys({"1219": 1, "ft8": 2}) == {"ft8": 2})
        # power plants: the gas set was "lng"
        got = s.put_settings("main", {"layerSets": {"power-plants": "lng", "forecast-fields": "wind"}})
        check("an old power-plants set name 'lng' is stored as 'gas'", got["layerSets"] == {"power-plants": "gas", "forecast-fields": "wind"}, str(got))
        pre = s.put_presets({"Grid": {"layers": {"power-plants": 80}, "sets": {"power-plants": "lng"}}})
        check("...in a preset too", pre["Grid"]["sets"] == {"power-plants": "gas"}, str(pre))
        check("canon_sets: other layers' values and lists are untouched",
              layer_ids.canon_sets({"power-plants": "coal", "amateur-satellites": ["iss", "lng"], "x": "lng"}) == {"power-plants": "coal", "amateur-satellites": ["iss", "lng"], "x": "lng"})
        try:
            s.put_settings("main", {"layers": {"Bad Id": 5}})
            check("a malformed id is still refused", False)
        except st.Invalid:
            pass
    for b in bad:
        print("FAIL", b)
    print("FAILED" if bad else "PASS", f"({len(ids)} layers)")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
