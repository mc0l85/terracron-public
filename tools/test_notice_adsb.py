#!/usr/bin/env python3
"""NOTICE.md carries the adsb.lol terms: contact before production use, and who must do it."""
import sys
from pathlib import Path

NOTICE = (Path(__file__).resolve().parent.parent / "NOTICE.md").read_text()


def main():
    rows = [l for l in NOTICE.splitlines() if l.startswith("| [adsb.lol]")]
    if len(rows) != 1:
        print("FAIL expected exactly one adsb.lol row in NOTICE.md")
        return 1
    row = rows[0]
    for needle in ("contact them before production use", "public or heavy-traffic instance", "must contact adsb.lol"):
        if needle not in row:
            print(f"FAIL adsb.lol row lacks: {needle!r}")
            return 1
    print("OK adsb.lol terms recorded in NOTICE.md")
    return 0


def test_notice_adsb():                          # so pytest can run this file too
    try:
        rc = main()
    except SystemExit as e:                   # a failed check exits the script
        rc = e.code
    assert rc in (0, None)


if __name__ == "__main__":
    sys.exit(main())
