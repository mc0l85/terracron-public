"""Amateur satellites for the AMSAT layer (amateur-satellites), split FM repeater vs linear
transponder.

Source: AMSAT's published frequency summaries, read 2026-09-23 —
  https://www.amsat.org/live-fm-satellites/      ("Live FM Satellites", updated 2026-07-10)
  https://www.amsat.org/live-linear-satellites/  ("Live Linear Satellites", updated 2026-03-24)
Catalog numbers matched against CelesTrak's amateur group / SATCAT. Current
on-air status changes daily: https://www.amsat.org/status/ . When AMSAT
edits those two pages, edit this list to match.

Each entry: (AMSAT name, NORAD catalog number, frequencies as AMSAT lists them).
"""

FM = [
    ("AO-91 (Fox-1B)", 43017, "up 435.250 / down 145.960 MHz"),
    ("AO-123 (ASRTU-1)", 61781, "up 145.850 (67 Hz) / down 435.400 MHz"),
    ("CAS-3H (LilacSat-2)", 40908, "up 144.350 / down 437.200 MHz"),
    # IO-86 (LAPAN-A2, 40931; up 145.880 / down 435.880 MHz) is on AMSAT's list, but CelesTrak
    # has no current element set for it (GP query 404, 2026-09-23). Re-add when it does.
    ("ISS", 25544, "up 145.990 (67 Hz) / down 437.800 MHz"),
    ("PO-101 (Diwata-2)", 43678, "up 437.500 (141.3 Hz) / down 145.900 MHz"),
    ("RS95S (QMR-KWT-2)", 67291, "up 145.920 (67 Hz) / down 436.950 MHz"),
    ("SO-50 (SaudiSat-1C)", 27607, "up 145.850 (67 Hz) / down 436.795 MHz"),
    ("TEVEL2-1", 63217, "up 145.970 / down 436.400 MHz"),
    ("TEVEL2-2", 63219, "up 145.970 / down 436.400 MHz"),
    ("TEVEL2-3", 63218, "up 145.970 / down 436.400 MHz"),
    ("TEVEL2-4", 63213, "up 145.970 / down 436.400 MHz"),
    ("TEVEL2-5", 63214, "up 145.970 / down 436.400 MHz"),
    ("TEVEL2-6", 63215, "up 145.970 / down 436.400 MHz"),
    ("TEVEL2-7", 63238, "up 145.970 / down 436.400 MHz"),
    ("TEVEL2-8", 63239, "up 145.970 / down 436.400 MHz"),
    ("TEVEL2-9", 63237, "up 145.970 / down 436.400 MHz"),
]

LINEAR = [
    ("AO-7", 7530, "A: up 145.850-145.950 / down 29.400-29.500; B: up 432.125-432.175 / down 145.925-145.975 MHz"),
    ("AO-73 (FUNcube-1)", 39444, "up 435.130-435.150 / down 145.950-145.970 MHz"),
    ("CatSat", 60246, "up 5.663 / down 10.47 GHz"),
    ("FO-29 (JAS-2)", 24278, "up 145.900-146.000 / down 435.800-435.900 MHz"),
    ("JO-97 (JY1Sat)", 43803, "up 435.100-435.120 / down 145.855-145.875 MHz"),
    ("RS-44", 44909, "up 145.935-145.995 / down 435.610-435.670 MHz"),
    ("TO-108 (CAS-6)", 44881, "up 435.270-435.290 / down 145.915-145.935 MHz"),
    ("QO-100 (Es'hail-2)", 43700, "up 2400.000-2400.500 / down 10489.500-10490.000 MHz"),
]

SETS = {"fm": ("FM repeaters", FM), "linear": ("Linear transponders", LINEAR)}
