"""GMGSI gap mask (python -m tests.test_gaps): count 255 is a gap only where it forms a
solid block; scattered saturated pixels (bright cloud) must not become holes."""
import sys

import numpy as np

from terracron_engine.layers.satellite import gaps


def main():
    c = np.full((400, 600), 100.0, np.float32)
    c[50, 50] = 255                       # one saturated pixel
    c[100:105, 200:219] = 255             # a saturated cluster as wide as the largest seen (19 px)
    c[250:, 300:] = 255                   # a real gap, 150 x 300 px, touching the image edge
    c[20:25, 300:500] = 255               # a gap strip only 5 px tall (the polar edge has these)
    m = gaps(c)
    cases = [
        ("single saturated pixel kept", m[50, 50], False),
        ("no hole around it", m[50, 70], False),
        ("saturated cluster kept", m[102, 210], False),
        ("gap masked", m[300, 400], True),
        ("thin gap strip masked", m[22, 400], True),
        ("thin strip grown 31 px down", m[24 + 31, 400], True),
        ("gap edge at the image border masked", m[399, 599], True),
        ("gap grown 31 px up", m[219, 400], True),
        ("not 32 px up", m[218, 400], False),
        ("gap grown 31 px left", m[300, 269], True),
        ("not 32 px left", m[300, 268], False),
    ]
    bad = 0
    for name, got, want in cases:
        bad += bool(got) != want
        print(f"{'ok  ' if bool(got) == want else 'FAIL'} {name}: {bool(got)} (want {want})")
    print("PASS" if not bad else f"FAIL ({bad} cases)")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
