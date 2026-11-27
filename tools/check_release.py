#!/usr/bin/env python3
"""Release guard: a built www/ may hold only the open-data art. Art packs are
private (their owners' rights, personal displays) and must never be distributed. Allow-list, so a new private file fails instead of slipping through.
Usage: check_release.py <www-dir>; exit 1 with the offending paths."""
import json
import sys
from pathlib import Path

www = Path(sys.argv[1])
assets = www / "assets"
ALLOWED = ("sets.json", "basemaps/open/", "lights/open.webp", "lights/places.json", "zoom/open/")
bad = [p.relative_to(assets).as_posix() for p in assets.rglob("*") if p.is_file()
       and not any(p.relative_to(assets).as_posix() == a or p.relative_to(assets).as_posix().startswith(a) for a in ALLOWED)]
sets = json.loads((assets / "sets.json").read_text())
if set(sets.get("sets", {})) != {"open"}:
    bad.append(f"sets.json art sets {sorted(sets.get('sets', {}))} (only 'open' may ship)")
if sets.get("overlays"):
    bad.append(f"sets.json overlays {sorted(sets['overlays'])} (come from an art pack)")
urls = [u for u in json.dumps(sets).split('"') if u.startswith("assets/")]
bad += [f"sets.json points at {u}" for u in urls if not any(u.split("?")[0][len("assets/"):].startswith(a) for a in ALLOWED)]
if bad:
    print("RELEASE BLOCKED: private art in", www)
    for b in bad[:40]:
        print("  ", b)
    if len(bad) > 40:
        print(f"   … and {len(bad) - 40} more")
    sys.exit(1)
print(f"release art check: ok ({sum(1 for p in assets.rglob('*') if p.is_file())} files, open data only)")
