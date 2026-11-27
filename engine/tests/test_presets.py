"""Profiles (presets): the three starters, save / rename / delete / persistence on the server, and
old documents that name the removed weather bundles (python -m tests.test_presets).
Layer ids are read from the layer sources as text (h5py / pygrib are not needed)."""
import json
import re
import sys
import tempfile
from pathlib import Path

from tests._fakes import Checks

from terracron_engine import layer_ids
from terracron_engine.live import state as st

LAYERS = Path(__file__).resolve().parents[1] / "terracron_engine" / "layers"


def source_ids():
    ids = set()
    for p in LAYERS.glob("*.py"):
        ids |= set(re.findall(r'\b(?:Layer|client)\(\s*"([^"]+)"', p.read_text()))
    return ids


def rejected(doc):
    try:
        st.validate_presets(doc)
    except st.Invalid:
        return True
    return False


def main():
    c = Checks()
    ids = source_ids()
    seed = st.DEFAULT_PRESETS
    c.check("exactly three starter presets", list(seed) == ["Storm watch", "Wind & sea", "Air & fire"], str(list(seed)))
    c.check("the starters validate", not rejected(seed))
    c.check("every starter layer is a real layer", all(set(p["layers"]) <= ids for p in seed.values()),
            str({n: sorted(set(p["layers"]) - ids) for n, p in seed.items()}))
    c.check("every starter set is for a layer in it", all(set(p.get("sets", {})) <= set(p["layers"]) for p in seed.values()))
    c.check("starters are written in slugs", not any(layer_ids.canon(i) != i for p in seed.values() for i in p["layers"]))
    air = (LAYERS / "air_quality.py").read_text()
    c.check("the PM2.5 set Air & fire shows exists in air-pollutants", seed["Air & fire"]["sets"]["air-pollutants"] == "pm2_5" and '"pm2_5"' in air)

    with tempfile.TemporaryDirectory() as d:
        s = st.State(d)
        c.check("a new install is given the three starters", s.get_presets() == seed, str(s.get_presets()))
        # save
        doc = s.get_presets()
        doc["Mine"] = {"layers": {"temperature": 60, "ft8": 90}, "sets": {"forecast-fields": "wind"}}
        c.check("save: the preset is stored", s.put_presets(doc)["Mine"] == doc["Mine"])
        c.check("save: it survives a restart", st.State(d).get_presets()["Mine"] == doc["Mine"])
        # rename (the client sends the whole document with the key changed, in place)
        renamed = {("Mine 2" if k == "Mine" else k): v for k, v in s.get_presets().items()}
        s.put_presets(renamed)
        got = st.State(d).get_presets()
        c.check("rename: the new name is there, the old one gone, the order kept",
                list(got) == ["Storm watch", "Wind & sea", "Air & fire", "Mine 2"] and got["Mine 2"] == doc["Mine"], str(list(got)))
        # delete (a starter too)
        s.put_presets({k: v for k, v in got.items() if k not in ("Wind & sea", "Mine 2")})
        got = st.State(d).get_presets()
        c.check("delete: a starter and a saved preset are removable alike", list(got) == ["Storm watch", "Air & fire"], str(list(got)))
        c.check("delete: removed starters are not put back on restart", "Wind & sea" not in st.State(d).get_presets())
        # names
        c.check("an empty name is refused", rejected({"  ": {"layers": {}}}))
        c.check("a 41-character name is refused", rejected({"x" * 41: {"layers": {}}}))
        c.check("a 40-character name is accepted", not rejected({"x" * 40: {"layers": {}}}))

    # the install that still has the old six-preset seed gets the starters; an edited file is left alone
    with tempfile.TemporaryDirectory() as d:
        Path(d, "settings").mkdir()
        Path(d, "presets.json").write_text(json.dumps(st.OLD_SEED_PRESETS))
        c.check("migration: the untouched old seed becomes the starters", st.State(d).get_presets() == seed)
    with tempfile.TemporaryDirectory() as d:
        Path(d, "settings").mkdir()
        mine = {**st.OLD_SEED_PRESETS, "Ham": {"layers": {"ft8": 100}}}
        Path(d, "presets.json").write_text(json.dumps(mine))
        c.check("migration: a file the owner changed is kept as it is", st.State(d).get_presets() == mine)
    with tempfile.TemporaryDirectory() as d:
        Path(d, "settings").mkdir()
        Path(d, "presets.json").write_text(json.dumps({"Only": {"layers": {"ft8": 100}}}))
        c.check("migration: a one-preset file the owner made is kept", st.State(d).get_presets() == {"Only": {"layers": {"ft8": 100}}})
    c.check("old built-in bundle ids are not in any seed preset",
            not any(layer_ids.REMOVED & set(p["layers"]) for p in (*st.DEFAULT_PRESETS.values(), *st.OLD_SEED_PRESETS.values())))
    return c.done()


if __name__ == "__main__":
    sys.exit(main())
