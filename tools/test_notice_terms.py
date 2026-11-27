#!/usr/bin/env python3
"""NOTICE.md records the terms that bind a public install, and the ODbL file that ships in the repo.

Each check names the provider row and phrases that must appear in it (terms checked 2026-11-08
against the providers' own pages, linked in NOTICE.md).
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NOTICE = (ROOT / "NOTICE.md").read_text()
README = (ROOT / "README.md").read_text()

ROWS = {
    "| `engine/terracron_engine/layers/airlines.json`": ["Open Database License 1.0", "not under TerraCron's own licence",
                                                         "opendatacommons.org/licenses/odbl/1-0"],
    "| [RainViewer]": ["written permission", "rainviewer.com/terms.html", "Weather data by RainViewer",
                       "radar.py"],
    "| [Open-Meteo]": ["non-commercial", "open-meteo.com/en/terms", "GeoNames"],
    "| [WSPR.live]": ["free of charge", "commercial"],
    "| [prop.kc2g.com]": ["publishes no licence", "permission"],
    "| [Smithsonian Global Volcanism Program]": ["doi.org/10.5479/si.GVP.VOTW5", "si.edu/termsofuse"],
    "| [CelesTrak]": ["celestrak.org/usage-policy.php", "_space_amsat.py"],
}


def main():
    lines = NOTICE.splitlines()
    bad = 0
    for start, needles in ROWS.items():
        rows = [l for l in lines if l.startswith(start)]
        if len(rows) != 1:
            print(f"FAIL expected exactly one NOTICE.md row starting {start!r}, found {len(rows)}")
            bad += 1
            continue
        for n in needles:
            if n not in rows[0]:
                print(f"FAIL row {start!r} lacks {n!r}")
                bad += 1
    if "airlines.json" not in README or "ODbL" not in README:
        print("FAIL README licence line does not name airlines.json as ODbL")
        bad += 1
    if bad:
        return 1
    print("OK NOTICE.md records provider terms and the ODbL file")
    return 0


def test_notice_terms():                          # so pytest can run this file too
    try:
        rc = main()
    except SystemExit as e:                   # a failed check exits the script
        rc = e.code
    assert rc in (0, None)


if __name__ == "__main__":
    sys.exit(main())
