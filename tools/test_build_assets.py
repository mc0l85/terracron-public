#!/usr/bin/env python3
"""Self-test for the art-pack checks in tools/build_assets.py: pack ids, mode and
overlay keys must be plain names, and every image path must stay inside the pack's
maps folder (a pack file is operator-edited input, never trusted).
Run: python3 tools/test_build_assets.py"""
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_assets as ba   # noqa: E402


def main():
    FAILS = []


    def check(name, ok, detail=""):
        print(("ok    " if ok else "FAIL  ") + name + (f"   {detail}" if detail and not ok else ""))
        if not ok:
            FAILS.append(name)


    def good_pack(**kw):
        p = {"id": "mypack", "label": "My pack", "maps_dir": "maps",
             "modes": {"day": ["Day", "day.png"]},
             "lights": "lights.png", "overlays": {"shipping": ["Shipping", "ship.png"]},
             "zooms": {"NA": {"*": ["na.png", [52, -128, 24, -65]], "night": ["na-n.png", [52, -128, 24, -65]]}},
             "default": {"mode": "day"}}
        p.update(kw)
        return p


    def rejects(pack, maps):
        try:
            ba.validate_pack(pack, maps)
        except ValueError:
            return True
        return False


    with tempfile.TemporaryDirectory() as d:
        root = Path(d).resolve()
        maps = root / "maps"
        (maps / "sub").mkdir(parents=True)
        (maps / "day.png").write_bytes(b"x")
        (root / "secret.png").write_bytes(b"x")

        check("a normal pack is accepted", not rejects(good_pack(), maps))

        for bad in ("../../../../tmp/x", "a/b", "", "UP", "x" * 33, "a.b", "/etc"):
            check(f"pack id {bad!r} refused", rejects(good_pack(id=bad), maps))
        check("mode key with a slash refused", rejects(good_pack(modes={"../x": ["Day", "day.png"]}), maps))
        check("overlay key with a slash refused", rejects(good_pack(overlays={"a/b": ["S", "ship.png"]}), maps))
        check("zoom id with a slash refused", rejects(good_pack(zooms={"../NA": {"*": ["na.png", [1, 2, 3, 4]]}}), maps))
        check("zoom mode key with a slash refused", rejects(good_pack(zooms={"NA": {"../n": ["na.png", [1, 2, 3, 4]]}}), maps))
        check("id that is not a string refused", rejects(good_pack(id=7), maps))

        def path_ok(src):
            try:
                ba.art_path(maps, src)
                return True
            except ValueError:
                return False

        check("a file inside maps resolves", path_ok("day.png"))
        check("a file in a sub folder resolves", path_ok("sub/day.png"))
        check("absolute src refused", not path_ok("/etc/hostname"))
        check("parent-dir src refused", not path_ok("../secret.png"))
        check("sneaky parent-dir src refused", not path_ok("sub/../../secret.png"))
        (maps / "link.png").symlink_to(root / "secret.png")
        check("symlink out of maps refused", not path_ok("link.png"))
        check("non-string src refused", not path_ok(["day.png"]))

        # load_art_packs skips a bad pack and keeps a good one
        addons = root / "addons"
        addons.mkdir()
        (addons / "bad.json").write_text(json.dumps(good_pack(id="../../x", maps_dir="../maps")))
        (addons / "good.json").write_text(json.dumps(good_pack(maps_dir="../maps")))
        old = ba.ADDONS
        ba.ADDONS = addons
        try:
            packs = ba.load_art_packs()
        finally:
            ba.ADDONS = old
        check("load_art_packs keeps only the valid pack", [p["id"] for p, _ in packs] == ["mypack"], str([p["id"] for p, _ in packs]))

        # open zoom maps (tools/open_style_registry.py): the image is always <folder>/<id>.webp, only the viewport comes from zooms.json
        import open_style_registry as reg
        ob, out = root / "open-basemap", root / "out"
        zdir = ob / "zoom"
        zdir.mkdir(parents=True)
        (zdir / "NA.webp").write_bytes(b"x")
        vp = [52, -128, 24, -65]
        url = lambda p: f"assets/{p.relative_to(out).as_posix()}"
        def register(zid, entries):
            (zdir / "zooms.json").write_text(json.dumps({"zooms": entries}))
            z = {"id": zid, "maps": {"open": {}}}
            reg.register_zoom(z, zid, {"oceanic": {}}, out, ob, url, lambda v: v)
            return z["maps"]["open"]["oceanic"]
        check("a drawn zoom map is found", register("NA", {"NA": {"viewport": vp, "url": "../secret.png"}}) == {"url": "assets/zoom/open/NA-oceanic.webp", "extent": vp})
        for what, zid, entries in (("a region nobody drew", "EU", {"NA": {"viewport": vp}}), ("a listed map whose image is missing", "EU", {"EU": {"viewport": vp}})):
            try:
                register(zid, entries)
                ok = False
            except RuntimeError as ex:
                ok = "EU" in str(ex) and "open_zoom.py" in str(ex)
            check(f"{what} stops the build", ok)
        for bad in ([52, -128, 24], [52, -128, 24, "x"], "52,-128,24,-65", None, [True, 0, 0, 0]):
            try:
                register("NA", {"NA": {"viewport": bad}})
                ok = False
            except ValueError:
                ok = True
            check(f"viewport {bad!r} refused", ok)

    return 1 if FAILS else 0


def test_build_assets():                          # so pytest can run this file too
    try:
        rc = main()
    except SystemExit as e:                   # a failed check exits the script
        rc = e.code
    assert rc in (0, None)


if __name__ == "__main__":
    sys.exit(main())
