# Layer API — how to add a layer to TerraCron

One layer family = one new file in `engine/terracron_engine/layers/<family>.py`.
The registry imports every module there automatically; never edit
`layers/__init__.py`, `__main__.py`, or another family's module.

## The map grid
Everything is drawn in one map grid: Web Mercator, `proj.W x proj.H`
= 3600 x 2066 px, longitude -180..180 left to right, latitude 75.03 N (top) to
66.66 S (bottom). Helpers in `terracron_engine/proj.py`:

- `proj.lonlat_to_xy(lon, lat)` — degrees to pixel (arrays ok).
- `proj.row_lats()`, `proj.col_lons()` — latitude of every pixel row, longitude of every column.
- `proj.from_latlon_grid(data, lon0, dlon, lat0=, dlat=)` or `lats=` — bilinear
  resample of any regular lat/lon (or explicit-latitude, e.g. Mercator) grid;
  longitude wraps automatically for global grids; returns float32 H x W with
  NaN outside the source.
- `proj.mercator_crop_box(world_px)` — crop box of the grid inside a square
  Web Mercator world image (for XYZ tiles).

## A module
```python
from .. import colormap, net, proj
from ..layer import JSONAsset, Layer, Unchanged, Update, cache_dir

def my_layer(state):                      # state: dict that persists between runs (in memory)
    ...                                   # fetch with net.get / net.get_json (timeouts, UA)
    if state.get("key") == key:           # nothing new upstream -> raise Unchanged
        raise Unchanged(key)
    state["key"] = key
    return Update(data_time, image=pil_rgba, legend=..., note="shown on status page")

LAYERS = [Layer("relative-humidity", "Relative humidity", "Weather", cadence=3600, credit="NOAA GFS",
                order=22, opacity=0.75, run=my_layer, check=600, latency=0, heavy=False)]
COMBOS = []        # optional: bundles of other layers {"id","name","group","members":[...]}
```

`Layer` fields: `id` (layer id, string), `name`, `group` (menu
section: Weather, Satellite, Wind, Oceans, Hazards, Air, Space & ham, Orbits,
Infrastructure, Map), `cadence` (seconds between upstream updates), `credit`
(data attribution — required), `order` (draw order; satellites 30s, weather
fields 20s, radar 70, points 60s), `z` ("under" = darkened on the night side
like the base map; "over" = drawn as-is), `opacity` (default when switched
on), `check` (how often to look for new data), `latency` (normal upstream
publishing delay; with `cadence` it sets the freshness budget, `Layer.budget()`: cadence + latency + a
grace of one more cadence for feeds updating at least daily, else 24 h + one `check` interval), `heavy`
(True for jobs holding several full-grid float arrays; they run one at a
time — the server has 2 GB), `set_mode` ("one"/"many" for layers with sets).

A failing `run` just raises; the engine keeps the last good data, records the
error, and retries after `retry` seconds. While the last fetch is failing the
layer's `status.fresh` is `"error"` (data inside its budget), `"stale"` or
`"late"` (past it) — never `"ok"`. Past the budget a layer is `"late"` only when the engine did its part
(checked on schedule, last fetch and every part of it worked); an error, a failing part (`problems`) or a
missed check make it `"stale"`. Every layer module follows this: a failure of one part, or a refresh that
could not renew a cached copy the layer keeps serving, goes into `problems` (`layer.refresh_failed(path)` tells
whether a cached download's last refresh failed).

When `run` succeeds but part of the update could not be built (one storm's file
did not parse, one satellite has no element set), do not bury it in `note`:
return it as `Update(..., problems=["wp9526: ...", ...])`, one short line per
failed part. They show on the status page as PARTIAL, replace the previous list
on every update, and must be part of the key you compare before raising
`Unchanged` (a changed failure list is a change to publish).

## What an Update can carry
| Field | What | Client draws it as |
|---|---|---|
| `image` | PIL RGBA, exactly 3600 x 2066 | a texture over the map (WebGL), with the layer's opacity |
| `points` | list of dicts (below) | circles / icons on the overlay canvas |
| `shapes` | list of dicts (below) | lines and polygons on the overlay canvas |
| `legend` | dict (below) | a legend box at `position` |
| `panel` | dict (below) | a DOM panel (tables, lists) |
| `sets` | `{name: {label, image?, points?, shapes?, legend?}}` | one set shown at a time (`set_mode="one"`) or each toggled (`"many"`) |
| `anim` | dict (below) | an animation |
| `extra` | dict of more manifest fields; PIL images / `JSONAsset(obj)` inside become URLs | layer-specific client code |
| `files` | `{name: (bytes, ext)}` | published as-is (e.g. a JPEG) |

**Points**: `{"lat", "lon", "r"}` (+ optional `color` "#rrggbb", `stroke`,
`alpha` 0-1, `label` short text inside the marker, `text` longer text to the
right, `icon` circle|triangle|square|diamond|star|plane|arrow, `rot` degrees
clockwise from north for plane/arrow, `t` unix time, `group`). `r` is in
map-grid pixels (the client scales to the screen).

**Shapes**: `{"type": "line", "coords": [[lon, lat], ...], "stroke": "#rrggbb",
"width": 2, "dash": [6, 4]?, "alpha"?}` or `{"type": "poly", "coords":
[[lon, lat], ...] (one ring) or [[[lon, lat], ...], ...] (rings), "fill":
"#rrggbbaa", "stroke"?, "width"?}`; optional `"label": {"text", "lon", "lat"}`.
Longitudes may cross the antimeridian; the client splits them.

**Legends** (`colormap.legend(title, unit, stops, ticks=, position=)`):
`{"kind": "gradient", "title", "unit", "stops": [[value, "#rrggbb"], ...],
"ticks"?: [values], "labels"?: {"value": "text"}, "even"?: true (stops evenly
spaced on the bar), "position": left|right}` or `{"kind": "swatches",
"title", "items": [["label", "#rrggbb"], ...], "position"}`.

**Panels**: `{"kind": "table", "title", "rows": [[key, value], ...], "position"}`
or `{"kind": "list", "title", "rows": [{"value", "title", "subtitle"?, "t"?}],
"position"}` (`t` is shown as local date/time).

**Animations**:
- `{"type": "timelapse", "frame_ms": 200, "hold_ms": 1500, "frames": [{"t", "image": PIL}]}`
- `{"type": "flow", "field": PIL RGB (any size covering the map grid extent),
  "scale": S}` — R = u, G = v (m/s), encoded `round(value / S * 127.5 + 127.5)`;
  B = 255 where valid. The client advects particles through it.
- `{"type": "strikes", "points": JSONAsset([{"lat", "lon", "t"}]), "window_s": 900}`

## Conventions
- **US units** on everything shown: °F, mph, miles, feet, inches, inHg. Convert at render time.
- Colour ramps: `colormap.apply(values, stops, alpha=)`; NaN = transparent.
- Fetch politely: honour the source's rate limits; use `net.get(..., validators=state.setdefault("validators", {}))`
  for conditional GETs where the server supports them; one fetch per update, not per display.
- No API keys or secrets. If a source needs a key, pick another source.
- Keep memory down: work in float32, delete big intermediates, mark `heavy=True` if
  you hold more than ~3 full-grid arrays.
- `cache_dir(name)` gives a persistent cache directory (static datasets downloaded once).

## Testing a module locally
```bash
cd engine
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
V=.venv/bin/python
TERRACRON_WEB_ROOT=../build/www TERRACRON_CACHE=../build/cache/engine $V -m terracron_engine once relative-humidity
```
Then look at the result: composite the published image over
`build/www/assets/basemaps/open/bluemarble.webp` and inspect it, and check
coastlines line up. The web client can be served from `build/www`
(`python3 -m http.server`) and opened with `?layers=<id>`.
