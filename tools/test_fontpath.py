#!/usr/bin/env python3
"""Self-test for tools/fontpath.py (run: python3 tools/test_fontpath.py)."""
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fontpath  # noqa: E402


def main():
    bad = []
    def check(name, ok, detail=""):
        print(("ok   " if ok else "FAIL ") + name + ("" if ok else f" ({detail})"))
        if not ok:
            bad.append(name)

    T = Path(tempfile.mkdtemp(prefix="terracron-font-"))
    os.environ.pop("TERRACRON_FONT_DIR", None)
    NAME = "LiberationSans-Regular.ttf"
    # Arch layout only: <root>/liberation/<file>, not <root>/truetype/liberation/<file>
    (T / "liberation").mkdir()
    (T / "liberation" / NAME).write_bytes(b"x")
    dirs = [str(T / "truetype" / "liberation"), str(T / "liberation")]
    check("finds the font when only the Arch-style folder exists", fontpath.find_font(NAME, dirs=dirs, roots=[]) == str(T / "liberation" / NAME))
    # a Debian-style folder wins when both exist
    (T / "truetype" / "liberation").mkdir(parents=True)
    (T / "truetype" / "liberation" / NAME).write_bytes(b"y")
    check("the first folder in the list wins", fontpath.find_font(NAME, dirs=dirs, roots=[]) == str(T / "truetype" / "liberation" / NAME))
    # neither listed folder, but the file is somewhere under a font root
    U = Path(tempfile.mkdtemp(prefix="terracron-font2-"))
    (U / "odd" / "place").mkdir(parents=True)
    (U / "odd" / "place" / NAME).write_bytes(b"z")
    check("falls back to a search under the font roots", fontpath.find_font(NAME, dirs=[str(U / "nope")], roots=[str(U)]) == str(U / "odd" / "place" / NAME))
    # explicit override
    os.environ["TERRACRON_FONT_DIR"] = str(U / "odd" / "place")
    check("TERRACRON_FONT_DIR is tried first", fontpath.find_font(NAME, dirs=dirs, roots=[]) == str(U / "odd" / "place" / NAME))
    del os.environ["TERRACRON_FONT_DIR"]
    try:
        fontpath.find_font("Nope.ttf", dirs=dirs, roots=[])
        check("a missing font raises FileNotFoundError", False)
    except FileNotFoundError as ex:
        check("a missing font raises FileNotFoundError saying where it looked", "liberation" in str(ex) and "TERRACRON_FONT_DIR" in str(ex), str(ex))
    # open_basemap really goes through it (no hard-coded Debian path left)
    src = (Path(__file__).resolve().parent / "open_basemap.py").read_text()
    check("open_basemap.py has no hard-coded font folder", "/usr/share/fonts/truetype/liberation" not in src and "fontpath.find_font" in src)
    print("FAIL" if bad else "PASS")
    return 1 if bad else 0


def test_fontpath():                          # so pytest can run this file too
    try:
        rc = main()
    except SystemExit as e:                   # a failed check exits the script
        rc = e.code
    assert rc in (0, None)


if __name__ == "__main__":
    sys.exit(main())
