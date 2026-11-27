# Live API — the live bus for event-stream layers and the control page

The live bus is part of the engine process (`terracron_engine/live/`, started by
`Engine.start_live()`). It serves:

- a **Server-Sent Events** stream of live items for the event layers
  (FT8 ft8, WSPR wspr, DX cluster spots dx-spots, POTA pota, SOTA sota, NWS alerts nws-alerts);
- the **control-page documents**: per-display settings, named presets, the site document;
- a **geocoder** proxy for the control page's home search.

It listens on **127.0.0.1:8417** only (env `TERRACRON_LIVE_PORT` overrides the port).
nginx proxies `/live/` and `/api/` to it; the stream needs buffering off:

```nginx
location /live/ {
    proxy_pass http://127.0.0.1:8417;
    proxy_http_version 1.1;
    proxy_set_header Connection "";
    proxy_buffering off;            # the server also sends X-Accel-Buffering: no
    proxy_read_timeout 1h;
}
location /api/ {
    proxy_pass http://127.0.0.1:8417;
    client_max_body_size 64k;
}
```

State lives in `$TERRACRON_STATE` (default `/var/lib/terracron/state`): `settings/<display>.json`,
`presets.json`, `site.json`, each written atomically (temp file + rename).
Caches (cty.dat, NWS zone shapes) live in `$TERRACRON_CACHE/live`.

Standalone, without the engine: `cd engine && python -m terracron_engine.live --port 8417 --state /tmp/s`
(`--no-collectors` serves the API only; `--ft8 sample` uses the light FT-8 feed).

## Endpoints

| Method | Path | Answer |
|---|---|---|
| GET | `/live/stream?layers=ft8,wspr&display=<name>` | SSE stream (below). `layers` optional: absent = every live layer, empty (`layers=`) = none (the stream then carries only settings / site / presets events); `display` optional — it selects which `settings` events this client gets. |
| GET | `/live/snapshot?layers=ft8,nws-alerts` | `{"t", "layers": {"<id>": {"layer", "t", "items": [...], "status": {...}}}}` — same content as the SSE snapshot events. |
| GET | `/live/status` | `{"t", "clients", "layers": {"<id>": status}}` |
| GET | `/api/displays` | `{"displays": [...]}`: names of the displays that have saved settings (the settings page lists them) |
| GET | `/api/settings/<display>` | the display's settings document; `{}` if never saved |
| PUT | `/api/settings/<display>` | replace it (whole JSON object); answers the stored document; broadcasts `settings` to that display's streams. Every key is checked against the types and ranges the settings page offers (400 otherwise); at most 64 displays can have saved settings |
| GET / PUT | `/api/presets` | the presets document (below); PUT replaces it and broadcasts `presets` |
| GET / PUT | `/api/site` | the site document (below); PUT replaces it and broadcasts `site` |
| GET | `/api/geocode?q=<text>` | `{"results": [{"name", "admin1", "country", "country_code", "lat", "lon", "timezone"}]}` (≤ 5) from the Open-Meteo geocoding API. `q` 1–100 characters; `"Greenwich, England"` searches "Greenwich" and prefers results whose state/country matches the text after the comma. |

Layer ids are slugs. A number from before the rename (`1741`) is still accepted in `layers=`, in settings and in presets, and is stored and answered as its slug (`ft8`).

`<display>` must match `^[a-z0-9-]{1,32}$`; `layers` is up to 20 numeric ids,
comma-separated (unknown ids are ignored).

**Revisions (conditional writes).** Each stored document (`/api/settings/<display>`,
`/api/presets`, `/api/site`) has a revision. GET and a successful PUT answer it as a strong
`ETag: "<rev>"` header; the body stays the bare document. A PUT may send the revision its
edit was based on as `If-Match: "<rev>"` (a `W/` prefix is tolerated; `*` matches anything).
If that is not the current revision the PUT changes nothing and answers **409**
`{"error", "doc": <the document as stored now>, "rev": "<its revision>"}` (also as the
`ETag`), so a tab left open cannot put back an old document; the client should show `doc`
and tell the user their change was not applied. A PUT without `If-Match` is accepted as
before. Every successful write gives a new revision. A revision is computed from the
document's file (its bytes and its modification time, which each write sets past the
previous one), so it survives an engine restart: an unchanged document keeps its revision,
and a hand edit of the file changes it. A display that was never saved has revision `"0"`.
Validation comes first: an invalid document is 400 whatever its revision.

**Errors** are JSON `{"error": "<reason>"}`: 400 bad name / query / body (not JSON,
wrong shape — the reason says which field), 404 unknown path, 405 other methods,
401 write token missing or wrong (only when `TERRACRON_WRITE_TOKEN` is set; see the end of this page),
409 stale `If-Match` (above; the body also carries `doc` and `rev`),
411 no Content-Length (chunked bodies are refused), 413 body over 64 KB,
429 geocode more than once per second (cached answers are exempt), 502 geocoder
unreachable, 503 more than 64 stream clients.

## SSE stream

`GET /live/stream` answers `text/event-stream`. It starts with `retry: 5000`
(the browser's `EventSource` reconnects after 5 s) and then sends:

| Event | `data` (JSON) | When |
|---|---|---|
| `snapshot` | `{"layer", "t", "items": [...], "status": {...}}` | once per requested layer, right after connecting: the layer's recent items (last 30 min; NWS: every active alert), capped per layer |
| `items` | `{"layer", "items": [...]}` | new or updated items, batched once a second per layer |
| `remove` | `{"layer", "ids": [...]}` | items that left the server's store: an NWS alert that ended, an item past its `expires`, or a spot older than the 30-minute window |
| `status` | `{"layer", "state", "note", "error", "last_item", "items"}` | a collector's state changed |
| `settings` | `{"display", "settings": {...}}` | the stream's own display's settings were PUT (streams opened without `display` never get it). The event's SSE `id:` is the new revision (`MessageEvent.lastEventId`), so a display that adopts it can save conditionally |
| `site` | the site document | the site document was PUT |
| `presets` | the presets document | the presets were PUT |

A comment line `: hb` arrives every 15 s so proxies keep the connection open.

Rules for the client:
- **Items are keyed by `id`.** An item whose `id` you already have replaces the
  old one (a POTA activator re-spotted, an NWS alert updated). An item can arrive
  twice around the moment you connect (in the snapshot and in the first `items`
  event); replacing by id makes that harmless.
- Also age items out yourself (`t` older than the layer's `config.window_s`,
  1800 s, from the manifest): items dropped by the per-layer cap are not
  announced. NWS (nws-alerts) has `window_s: null` — never age alerts by `t` (an alert
  sent hours ago can still be active); drop them on `remove` or when `expires`
  (unix seconds, a number like every time field here) has passed.
- A client that falls behind (600 undelivered events) is disconnected;
  `EventSource` reconnects and gets fresh snapshots.

Per-layer caps (the snapshot is at most this many items): FT-8 4000, WSPR 5000,
DX 3000, POTA 1000, SOTA 500, NWS 3000.

**`status.state`**: `starting` | `running` | `idle` (waiting for something the
operator must set — DX/RBN without a callsign; `note` says what) | `error`
(`error` has the reason; the collector retries with backoff, 10 s doubling to
15 min) | `disabled` (not connected on purpose; `note` says why). `last_item` is
the newest item time (unix s). The same state is written to the engine manifest
(`layers.<id>.status`: `data_time`, `note`, `error`) for status.html.

## Items

Every item: `id` (string), `t` (unix seconds, float or int), `layer` (catalog
id string), `lat`, `lon` (degrees), `kind`, `label` (short text to print by
the marker; may be null).

**Spots** (ft8, wspr, dx-spots, pota) add:

| Field | Meaning |
|---|---|
| `call` | the station heard / spotted (FT-8 and WSPR: the transmitter; DX/RBN: the DX station; POTA: the activator). `lat`/`lon` is its location. |
| `call2`, `lat2`, `lon2` | the station that heard it (receiver, spotter, skimmer). `lat2`/`lon2` may be null. |
| `band` | `"160m"`, `"20m"`, `"70cm"`, … or null outside ham bands |
| `freq_khz` | float kHz |
| `mode` | `"FT8"`, `"CW"`, `"WSPR"`, … or null |
| `snr` | dB (int) or null |
| `dist_mi` | great-circle miles between the two ends, when both are known |
| `mine` | `true` when `call` or `call2` is the site callsign (such spots are never sampled away) |
| `prec`, `prec2` | how exact `lat/lon` / `lat2/lon2` are: `"prefix"` (country or call-area centroid from cty.dat), `"grid"` (Maidenhead locator); absent = locator / exact coordinates |

Per layer:

| Layer | `kind` | Extra fields | `id` |
|---|---|---|---|
| ft8 FT8 | `pskr` | `grid`, `grid2` (locators as reported), `dxcc`, `dxcc2` (ADIF entity numbers) | `ft8:<PSKReporter sequence>` |
| wspr WSPR | `wspr` | `grid`, `grid2`, `power_dbm`; `mode` WSPR / WSPR-15 / FST4W-* | `wspr:<wsprnet spot id>` |
| dx-spots DX cluster spots | `dxc` or `rbn` | `country`, `country2`; dxc: `comment`; rbn: `wpm`, `rbn_type` (CQ/BEACON/…, may be null) | `<kind>:<spotter>><dx>@<kHz>:<HHMM>` |
| pota POTA | `pota` | `park` (e.g. US-3310), `park_name`, `location` (e.g. US-MI), `grid`, `comments`, `source` (Web/RBN/…), `spot_id`, `qrt` (bool: comments say QRT) | `pota:<activator>@<park>` (a newer spot replaces it) |
| sota SOTA | — | no items (see Sources) | — |
| nws-alerts NWS | `nws` | `event`, `severity` (Extreme/Severe/Moderate/Minor/Unknown), `urgency`, `certainty`, `headline`, `area`, `sender`, `onset`, `expires`, `ends` (unix s or null), `message_type` (Alert/Update), `polygon` | the NWS alert id (`urn:oid:…`) |

NWS `polygon` is a list of outer rings, each `[[lon, lat], ...]` (closed,
holes dropped), simplified to about 600 points per alert (coordinates rounded
to 0.001°). Alerts without their own geometry get the rings of every zone they
cover (api.weather.gov/zones, cached 30 days); fill each ring. `lat`/`lon` is the area-weighted
centroid. `t` is the alert's `sent` time.

Example (FT-8, parsed from the recorded sample `engine/tests/samples/pskreporter_ft8.json`):
```json
{"id": "ft8:73046913593", "t": 1790202060, "layer": "1741", "kind": "pskr",
 "lat": 51.8958, "lon": 5.4583, "lat2": 50.7854, "lon2": 3.1958, "call": "PD7LJ", "call2": "ON5KQ",
 "grid": "JO21RV", "grid2": "JO10os38", "band": "40m", "freq_khz": 7074.678, "mode": "FT8", "snr": null,
 "dxcc": 263, "dxcc2": 209, "dist_mi": 124, "label": "PD7LJ"}
```

## Documents

**Settings** (`/api/settings/<display>`): any JSON object, owned by the web
client; the server only checks that it is an object under 64 KB and stores it.

**Presets** (`/api/presets`):
```json
{"Ham": {"layers": {"191": 70, "194": 100, "1741": 90}, "sets": {"71": "cloudcover"}}}
```
Name: 1–40 printable characters (≤ 100 presets). `layers`: catalog id → opacity
percent 0–100. `sets` (optional): layer id → set name (≤ 64 characters).
Seeded on first start: Overview (satellite-clouds, precip-radar, earthquakes), Storm watch (precip-radar, temperature, nws-alerts),
Ham (muf-3000km, solar-terrestrial, ft8, wspr, dx-spots, pota, sota), Weather (satellite-clouds, precip-radar, temperature),
Aurora watch (aurora-forecast, solar-terrestrial), Sea surface (sea-surface-temp, satellite-ir-bw).

**Reduced site document.** While `TERRACRON_WRITE_TOKEN` is set, `GET /api/site` and the `site`
stream event give a client the reduced document when its address is outside the write allow-list
and it sends no valid `Authorization: Bearer` token. That document has the full shape with `home: null`,
`callsign: ""`, `timezone: ""`, no `lanUrl`, the real `units`, `notify` and `publicUrl`, and
`"reduced": true`. The address comes from the `X-TerraCron-Client` header that nginx sets (never
the client's own value; see `deploy/install.sh`). The allow-list is `TERRACRON_WRITE_ALLOW` (space-
or comma-separated CIDRs; the installer writes the same list it gives nginx; unset = the built-in
private ranges). No header = not through nginx = local. An unreadable address = outside. A wrong token
gets the reduced document, not a 401. The stream decides once, when it connects. A PUT of a document
with `"reduced": true` is refused (400). A bad `TERRACRON_WRITE_ALLOW` entry while a token is set:
the live server does not start. Without a token, everyone gets the full document.

**Site** (`/api/site`):
```json
{"home": {"lat": 51.4779, "lon": -0.0015, "name": "Home"},
 "callsign": "",
 "units": "us",
 "timezone": "Europe/London",
 "publicUrl": "",
 "notify": {"radius_mi": 100, "nws": true, "quakes_min_mag": 4.5, "lightning": false},
 "lanUrl": "http://192.0.2.20"}
```
`home` null until set (lat −90..90, lon −180..180, name ≤ 100 — the pin's label, optional
`color` "#rrggbb" for the home pin). `callsign`: ""
(unset) or an amateur callsign (stored upper-case; letters, digits, optional
`/` prefix or suffix). `units`: `"us"` (default) or `"metric"`. `timezone`: an
IANA zone name for the display's local clock, header and night mode, or `""` (the
browser's own zone). `publicUrl`: `""` (unset, the default) or the address
phones should use for this box, e.g. `"http://clock.local/"` — the on-screen menu's
link and QR code point there. It must be an `http:` or `https:` URL with a host,
at most 200 characters, with no `user:password@`, query (`?`) or fragment (`#`);
`""` clears it. `lanUrl` (read-only): while `publicUrl` is empty, GET, the PUT
reply and the `site` event add `http://<this host's first non-loopback IPv4>`
(the kernel's route choice for a TEST-NET address; no packet is sent), and leave
it out when there is none. A `lanUrl` sent in a PUT is ignored, so a client can
send back the document it read. `notify`:
`radius_mi` 0–12500, `quakes_min_mag` 0–10, `nws` / `lightning` booleans. Unknown
fields are refused (400). A PUT takes effect at once: the DX cluster / RBN
feeds log in (or reconnect) with the new callsign, and FT-8 / WSPR start
flagging and keeping the operator's own spots.

## Sources and how they are used

| Layer | Source | How |
|---|---|---|
| ft8 FT8 | mqtt.pskreporter.info (MQTT over TLS, port 1884), topic `pskr/filter/v2/+/FT8/#` | The full FT-8 feed is ~550 spots/s (~130 KiB/s, ~11 GB/day); with `full` it is sampled evenly to about 20 spots/s, and spots with the site callsign are always kept. The default is the broker's 1 % sample `pskr/filter/v2raw_1pc/+/FT8/#` (~5 spots/s, ~1.5 KiB/s) plus the site callsign's own topics; `TERRACRON_FT8_FEED=full` switches to the full feed. |
| wspr WSPR | wspr.live ClickHouse HTTP API (`db1.wspr.live`) | One query every 3 min (their limit is 20/min): spots uploaded since the last poll (by spot id, last 30 min), a pseudo-random sample of up to 500, own-callsign spots first. wspr.live data is for non-commercial use with free results. Spots arrive 3–8 min after the 2-minute cycle. |
| dx-spots DX | DX cluster telnet (dxc.nc7j.com:7373, then dxc.ve7cc.net:23) and RBN telnet (telnet.reversebeacon.net:7000, sampled to 10 spots/s) | Both need a login callsign: they use the site callsign and **idle with "set your callsign in the control page" until one is set**; no callsign is ever built in. Locations from cty.dat (country-files.com, refreshed weekly) — country centroid, refined to the call area for US and Canadian calls. |
| pota POTA | api.pota.app `/spot/activator` | Polled every 60 s; park coordinates come in the spot (`/park/<ref>` fetched and kept for the rare spot without them). |
| sota SOTA | — | **Not connected.** The SOTA API terms (api-db2.sota.org.uk/docs) forbid AI-generated software from connecting without prior approval from the SOTA Management Team, and require the developer to join the SOTA Reflector "API-consumers" group. The collector makes no network calls and reports `disabled`. |
| nws-alerts NWS | api.weather.gov `/alerts/active?status=actual` (User-Agent `TerraCron/0.2 (+<TERRACRON_CONTACT>)`; set `TERRACRON_CONTACT` to an email or URL for whoever runs the install) | Polled every 120 s (gzip). Zone shapes for alerts without a polygon: at most 200 zone fetches per poll, 2 per second, cached on disk for 30 days, so a cold start takes a few polls to draw every alert (`note` counts those still waiting). |

**Who may write.** The engine listens on 127.0.0.1. The nginx that `deploy/install.sh` writes (and `deploy/nginx.conf`) answers `PUT` on `/api/` only for this machine and the private networks (10/8, 172.16/12, 192.168/16, fc00::/7); everything else gets 403. `GET` stays open. Add networks with `install.sh --write-allow CIDR`.

**Write token (optional).** With `TERRACRON_WRITE_TOKEN` set in the engine's environment (on an install: a line in `/etc/terracron/engine.env`, which the unit reads with `EnvironmentFile=` and no install overwrites; never in the unit itself), every PUT / POST / PATCH / DELETE must also carry `Authorization: Bearer <token>`, or it gets `401 {"error": "write token required"}` with `WWW-Authenticate: Bearer realm="terracron"`. The answer is the same for a missing and a wrong token, and the check comes before routing, so a 405 or 404 also needs the token. `TERRACRON_WRITE_TOKEN_OLD` is accepted as well while it is set (rotation). Unset or empty: no token is needed, as before. GET needs no token. A token in the query string is not accepted, and while a token is configured, query strings are left out of the engine's log lines. A token shorter than 16 characters, one with any character outside `A-Z a-z 0-9 . _ ~ + / = -`, or `_OLD` without the new one: the live server does not start, and the log says why. Clients: the settings page asks once on a 401 and keeps the token in `localStorage` (`terracron.writeToken`). The display page uses the same key, or `#t=<token>` on its own URL, and its menu QR adds `#t=<token>` (a fragment, never sent to the server) only when the display knows the token. See SECURITY.md.
