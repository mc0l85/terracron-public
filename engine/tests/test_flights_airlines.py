"""Airline set list (python -m tests.test_flights_airlines): no defunct carriers, no
provenance comment naming another product, and the by-airline layer still buckets
rows by ICAO designator."""
import json
import re
import sys
from pathlib import Path

from terracron_engine.layers import _infra_flights as fl
from terracron_engine.layers import infrastructure as infra

DEFUNCT = {"AZA": "Alitalia (ceased 2021)", "VVC": "Viva Air Colombia (ceased 2023)"}


def main():
    bad = []
    for code, why in DEFUNCT.items():
        if code in fl.AIRLINES:
            bad.append(f"defunct carrier still listed: {code} {why}")
    for code, name in fl.AIRLINES.items():
        if not re.fullmatch(r"[A-Z]{3}", code) or not name:
            bad.append(f"bad entry {code!r}: {name!r}")
    if len(set(fl.AIRLINES.values())) != len(fl.AIRLINES):
        bad.append("duplicate airline names")
    data = json.loads((Path(fl.__file__).with_name("airlines.json")).read_text())
    if data["airlines"] != fl.AIRLINES:
        bad.append("AIRLINES is not the contents of airlines.json")
    for need in ("snapshot", "source", "overlap_with_previous"):
        if need not in data:
            bad.append(f"airlines.json lacks its provenance field {need!r}")
    notice = (Path(fl.__file__).parent.parent.parent.parent / "NOTICE.md").read_text()
    if "OpenFlights" not in notice or "build_airlines.py" not in notice:
        bad.append("NOTICE.md does not credit OpenFlights for the airline names")
    if len(fl.AIRLINES) < 50:
        bad.append(f"only {len(fl.AIRLINES)} airlines")
    src = Path(fl.__file__).read_text()
    if re.search("(?i)" + "geo" + "chron|catalog 179", src):
        bad.append("provenance comment naming another product is still in _infra_flights.py")

    rows = [["UAL1591", 40.0, -100.0, 35000, 90, 450, "B738"],
            ["BAW17R", 51.0, -1.0, 30000, 270, 430, "A320"],
            ["AZA123", 41.9, 12.5, 30000, 0, 400, "A320"],          # defunct: must not appear
            ["XXX1", 0.0, 0.0, 30000, 0, 400, "A320"]]
    real = infra._snapshot
    infra._snapshot = lambda state: {"t": 1.0, "rows": rows, "received": 4}
    try:
        up = infra.flights_by_airline({})
    finally:
        infra._snapshot = real
    if "AZA" in up.sets or "UAL" not in up.sets or "BAW" not in up.sets:
        bad.append(f"by-airline sets wrong: {sorted(up.sets)[:5]}...")
    if not up.sets["UAL"]["points"] or not up.sets["BAW"]["points"]:
        bad.append("UAL/BAW rows were not bucketed")
    if "2 of 4 flights" not in (up.note or ""):
        bad.append(f"note: {up.note!r}")
    for b in bad:
        print("FAIL", b)
    print("PASS" if not bad else "FAILED")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
