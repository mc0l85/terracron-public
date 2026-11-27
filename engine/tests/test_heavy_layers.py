"""Full-grid raster layers are marked heavy (python -m tests.test_heavy_layers): they peak near
320 MB each, so two must never run at once under MemoryMax=3000M. Reads the sources as text
(h5py / pygrib are not needed)."""
import re
import sys
from pathlib import Path

LAYERS = Path(__file__).resolve().parent.parent / "terracron_engine" / "layers"
# every layer below renders a full-grid raster (not points, arrows or client-side drawing)
RASTER = {
    "gfs_fields.py": ["forecast-fields", "relative-humidity", "surface-visibility", "high-altitude-wind", "wind-speed-10m", "wind-streamlines"],
    "temperature.py": ["temperature"],
    "satellite.py": ["satellite-ir-bw", "satellite-ir-color", "satellite-water-vapor", "satellite-clouds"],
    "static_maps.py": ["population-density", "shipping-lanes", "airline-routes"],
}


def blocks(text):
    """{layer id: source of its Layer(...) call}"""
    out = {}
    starts = [(m.start(), m.group(1)) for m in re.finditer(r'\bLayer\(\s*"([\w-]+)"', text)]
    for k, (pos, lid) in enumerate(starts):
        end = starts[k + 1][0] if k + 1 < len(starts) else len(text)
        out[lid] = text[pos:end]
    return out


def main():
    bad = []
    for fname, ids in RASTER.items():
        found = blocks((LAYERS / fname).read_text())
        for lid in ids:
            if lid not in found:
                bad.append(f"{fname}: layer {lid} not found")
            elif not re.search(r"\bheavy\s*=\s*True\b", found[lid]):
                bad.append(f"{fname}: layer {lid} renders a full-grid raster but is not heavy=True")
    for b in bad:
        print("FAIL", b)
    print("PASS" if not bad else "FAILED", f"({sum(map(len, RASTER.values()))} raster layers checked)")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
