#!/usr/bin/env python3
"""Build the by-airline layer's operator list from public data.

The list is not copied from anywhere: it is the airlines that actually fly in one adsb.lol snapshot, ranked by how many
airborne flights each has, with names from the OpenFlights airline table.

  adsb.lol v2 /type/ snapshot (ODbL 1.0)  ->  count airborne flights per 3-letter ICAO callsign prefix
  OpenFlights airlines.dat  (ODbL 1.0 / DbCL)  ->  ICAO designator -> airline name (active airlines only)

Output: engine/terracron_engine/layers/airlines.json (read by _infra_flights.py). Every run records, in the file, where
the numbers came from (snapshot time, aircraft counted) and the overlap with the list it replaces.

Usage
  python3 tools/build_airlines.py --fetch --airlines-dat airlines.dat [--top 80] [--compare old.json]
  python3 tools/build_airlines.py --snapshot snap.json --airlines-dat airlines.dat

--fetch makes ONE request to api.adsb.lol (the same one the live layers make, ~0.9 MB gzipped) and keeps the raw reply
next to the output with --keep-snapshot. --snapshot reads such a reply (or the engine's flights/snapshot.json cache)
instead and makes no request. airlines.dat comes from
https://raw.githubusercontent.com/jpatokal/openflights/master/data/airlines.dat .
"""
import argparse
import csv
import gzip
import json
import re
import sys
import time
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "engine"))

from terracron_engine.layers import _infra_flights as fl  # noqa: E402
from terracron_engine import net  # noqa: E402

OUT = ROOT / "engine" / "terracron_engine" / "layers" / "airlines.json"
SOURCE = {
    "traffic": "adsb.lol v2 API (ODbL 1.0), https://adsb.lol",
    "names": "OpenFlights airlines.dat (Open Database License 1.0), https://openflights.org/data.php",
}


# Operators that are busy in the snapshot but have no ACTIVE row in the OpenFlights table (cargo and regional
# carriers mostly). Written by hand from the ICAO designator assignments (ICAO Doc 8585, public) and used ONLY
# for a code the table lacks; each use is marked in the output ("name_source"). Keep this list short.
NAME_OVERRIDES = {
    "FDX": "FedEx Express", "UPS": "UPS Airlines", "EDV": "Endeavor Air", "JIA": "PSA Airlines",
    "BCS": "European Air Transport", "ROU": "Air Canada Rouge", "QLK": "QantasLink", "APJ": "Peach Aviation",
    "LXJ": "Flexjet", "ATN": "Air Transport International", "CKS": "Kalitta Air", "VIV": "VivaAerobus",
    "MXY": "Breeze Airways", "AKJ": "Akasa Air", "ENT": "Enter Air",
}
_YEARS = re.compile(r"\s*\(\d{4}\s*-\s*(\d{4})?\)\s*$")


def load_names(path):
    """ICAO designator -> name, active airlines only; the first active row for a code wins."""
    names = {}
    with open(path, newline="", encoding="utf-8") as fh:
        for row in csv.reader(fh):
            if len(row) < 8:
                continue
            name, icao, active = row[1].strip(), row[4].strip(), row[7].strip()
            if active != "Y" or len(icao) != 3 or not icao.isalpha() or not icao.isupper() or name in ("", "\\N"):
                continue
            names.setdefault(icao, _YEARS.sub("", name))      # "Piedmont Airlines (1948-1989)" -> "Piedmont Airlines"
    return names


def fetch_snapshot():
    body = net.get(fl.API + ",".join(fl.AIRLINER + fl.BIZJET), timeout=120, headers={"Accept-Encoding": "gzip"})
    if body[:2] == b"\x1f\x8b":
        body = gzip.decompress(body)
    return json.loads(body)


def rows_of(snap):
    """Callsign rows from either a raw adsb.lol reply ({"ac": [...]}) or the engine cache ({"rows": [...]})."""
    if "ac" in snap:
        return fl._rows(snap["ac"]), len(snap["ac"]), (snap.get("now") or time.time() * 1000) / 1000
    return snap["rows"], snap.get("received", len(snap["rows"])), snap.get("t", snap.get("fetched", time.time()))


def build(snap, names, top):
    rows, received, t = rows_of(snap)
    counts = Counter(r[0][:3] for r in rows)
    ranked, unnamed, manual = [], [], []
    for code, n in counts.most_common():
        if code in names:
            ranked.append((code, n))
        elif code in NAME_OVERRIDES:
            ranked.append((code, n))
            manual.append(code)
        else:
            unnamed.append(code)
        if len(ranked) >= top:
            break
    return {
        "airlines": {code: names.get(code) or NAME_OVERRIDES[code] for code, _ in ranked},
        "name_from_icao_assignment_not_openflights": manual,
        "flights_in_snapshot": {code: n for code, n in ranked},
        "snapshot": {"time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t)), "aircraft_received": received,
                     "airborne_airline_flights": len(rows), "top": top},
        "prefixes_without_a_name_in_the_table": unnamed[:20],
        "source": SOURCE,
    }


def overlap(new, old):
    both = sorted(set(new) & set(old))
    return {"previous_count": len(old), "new_count": len(new), "in_both": len(both),
            "share_of_new_also_in_previous": round(len(both) / len(new), 3) if new else 0.0,
            "only_in_new": sorted(set(new) - set(old)), "only_in_previous": sorted(set(old) - set(new))}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--fetch", action="store_true", help="one request to api.adsb.lol")
    src.add_argument("--snapshot", help="a saved adsb.lol reply or the engine's flights/snapshot.json")
    ap.add_argument("--airlines-dat", required=True)
    ap.add_argument("--top", type=int, default=80)
    ap.add_argument("--compare", help="JSON {code: name} (or an airlines.json) of the list being replaced")
    ap.add_argument("--keep-snapshot", help="write the fetched raw reply here")
    ap.add_argument("--out", default=str(OUT))
    a = ap.parse_args()

    if a.fetch:
        snap = fetch_snapshot()
        if a.keep_snapshot:
            Path(a.keep_snapshot).write_text(json.dumps(snap, separators=(",", ":")))
    else:
        snap = json.loads(Path(a.snapshot).read_text())
    out = build(snap, load_names(a.airlines_dat), a.top)
    if a.compare:
        old = json.loads(Path(a.compare).read_text())
        out["overlap_with_previous"] = overlap(out["airlines"], old.get("airlines", old))
    Path(a.out).write_text(json.dumps(out, ensure_ascii=False, indent=1) + "\n")
    print(f"{len(out['airlines'])} airlines from {out['snapshot']['airborne_airline_flights']} airborne flights "
          f"({out['snapshot']['aircraft_received']} aircraft) at {out['snapshot']['time']} -> {a.out}")
    if "overlap_with_previous" in out:
        o = out["overlap_with_previous"]
        print(f"overlap with previous list: {o['in_both']} of {o['new_count']} new "
              f"({o['share_of_new_also_in_previous']:.0%}), previous had {o['previous_count']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
