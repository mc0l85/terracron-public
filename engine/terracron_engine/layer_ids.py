"""Layer ids are lower-case slugs ("precip-radar"). The catalog this project was first modelled on
numbered its layers; those numbers are kept only here so a settings file, preset or URL saved
under a number still works: LEGACY maps number -> slug and every input that names a layer runs
through canon() / canon_keys(). web/ids.js carries the same table (tests.test_layer_ids keeps the
two, and the layers in the code, in step).
"""
import re

SLUG_RE = re.compile(r"^[a-z][a-z0-9-]{1,31}$")

LEGACY = {
    "320": "air-pollutants",
    "1208": "air-quality-index",
    "126": "aircraft-adsb",
    "1858": "amateur-satellites",
    "2028": "aurora-forecast",
    "190": "callsign-on-map",
    "856": "center-on-home",
    "319": "city-air-quality",
    "1270": "cq-itu-zones",
    "1883": "css-orbit",
    "1235": "cyclones-fronts",
    "1206": "drought-monitor-us",
    "1743": "dx-spots",
    "183": "earthquakes",
    "1205": "fire-weather-outlook-us",
    "1204": "fires-24h",
    "179": "flights-by-airline",
    "71": "forecast-fields",
    "1741": "ft8",
    "2027": "hf-absorption",
    "1210": "high-altitude-wind",
    "1882": "hubble-orbit",
    "700": "iss-cameras",
    "1881": "iss-orbit",
    "1857": "lightning-alerts",
    "1199": "lightning-flashes",
    "1196": "lightning-loop",
    "157": "lunar-phase",
    "1375": "maidenhead-grid",
    "1269": "moon-subpoint",
    "191": "muf-3000km",
    "1854": "nws-alerts",
    "1215": "ocean-currents",
    "1766": "pota",
    "1050": "power-plants",
    "1190": "precip-radar",
    "1195": "precip-radar-loop",
    "1856": "quake-alerts",
    "1044": "quake-ripples",
    "1200": "relative-humidity",
    "1194": "satellite-clouds",
    "1193": "satellite-ir-bw",
    "1198": "satellite-ir-color",
    "1234": "satellite-water-vapor",
    "1216": "sea-surface-temp",
    "194": "solar-terrestrial",
    "1851": "sota",
    "1209": "surface-visibility",
    "1201": "temperature",
    "1214": "tide-level",
    "252": "volcanoes",
    "1213": "wave-height",
    "1212": "wind-direction",
    "1211": "wind-speed-10m",
    "1197": "wind-streamlines",
    "318": "worst-air-cities",
    "1742": "wspr",
}


# The six built-in weather bundles (combos) that used to be listed beside the layers are gone:
# presets (Settings > Profiles) are the user's own now. An old settings file, preset or ?layers= URL
# that names one of them (by number or slug) is read as if it did not: the id is dropped and the
# layers picked one by one stay as they were.
REMOVED = frozenset({"1217", "1218", "1219", "1220", "1221", "1591", "radar-storms-lightning", "storms-clouds-wind",
                     "satellite-clouds-radar", "temp-radar-wind", "winds-jet-ir", "fire-weather-hotspots"})

# A set renamed within a layer: {layer: {old set name: new}}. The power plants' gas set carries the
# database's own word for the fuel.
SET_ALIAS = {"power-plants": {"lng": "gas"}}


def canon(lid):
    """The slug for a layer id given as a slug or as a legacy number (anything else is returned as is)."""
    return LEGACY.get(lid, lid) if isinstance(lid, str) else lid


def canon_keys(doc):
    """A copy of a {layer id: value} dict with legacy-number keys turned into slugs; when both
    spellings of one layer are present the slug's value wins."""
    out = {k: v for k, v in doc.items() if canon(k) == k and k not in REMOVED}
    for k, v in doc.items():
        if k not in REMOVED:
            out.setdefault(canon(k), v)
    return out


def canon_sets(layer_sets):
    """layerSets / a preset's sets with renamed set names (SET_ALIAS) in their current spelling;
    a value is one set name or, for the layers that allow several, a list of them."""
    out = {}
    for lid, v in layer_sets.items():
        alias = SET_ALIAS.get(lid, {})
        out[lid] = alias.get(v, v) if isinstance(v, str) else [alias.get(x, x) for x in v] if isinstance(v, list) else v
    return out
