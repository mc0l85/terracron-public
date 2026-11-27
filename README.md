# TerraCron

**A live world map and clock for your wall, built entirely from public data.**

TerraCron shows the Earth as it is right now: the line between day and night, city lights on the
night side, a time-zone header, clocks, and dozens of live layers you can switch on, from weather
radar and earthquakes to the space station and amateur-radio spots. It runs on a small Linux box
or a Raspberry Pi, and any browser on your network can be a screen.

TerraCron is an independent project, not made or endorsed by Geochron.

Free for noncommercial use ([licence](#license)); commercial use is not permitted.

![TerraCron: the Oceanic map with the day/night line, city lights, the time-zone strip, clocks and the space station's track](docs/img/terracron.png)

## What you get

- **The day/night line, live.** Twilight bands, city lights on the night side, the sun's position, and
  optionally the moon. Clocks for home time and UTC, and a time-zone strip along the top.
- **Seven map styles**, all drawn from open data: Blue Marble (satellite imagery), Relief + bathymetry,
  Oceanic, Topographical, Geopolitical, Human, and Ham radio. Each has 13 regional zoom maps.
- **About 60 live layers**: rain radar, satellite clouds, temperature, wind, waves and sea temperature,
  earthquakes, fires, volcanoes, cyclones, lightning, air quality, aurora, aircraft, satellite orbits,
  and more. Every layer shows its own credit and how fresh it is.
- **For radio amateurs**: DXCC prefixes, CQ and ITU zones, the Maidenhead grid, FT8 / WSPR / DX-cluster /
  POTA spots, MUF maps, solar conditions, and amateur satellites.
- **A Mechanical display mode** that draws whichever map you choose as a strip of film with odometer
  counters, for the look of a classic mechanical world clock.
- **Settings from your phone.** A settings page for every option; each screen keeps its own settings.
- **No account, no cloud, no tracking.** It runs on your own machine and talks only to the public data
  sources listed below.

| Mechanical display mode, on the Blue Marble map | Ham radio map, Europe zoom |
|---|---|
| ![Mechanical display mode: the Blue Marble map as a strip of film, with counters for time, date and the night line](docs/img/terracron-mechanical.png) | ![The Ham radio map style zoomed on Europe: call-sign prefixes, zones and grid squares](docs/img/terracron-ham.png) |

![The settings page: home location, callsign, map, clocks, layers](docs/img/terracron-settings.png)

## Quickstart

Download a release (`terracron-<version>.tar.gz`), unpack it, and pick one of three ways.
Step-by-step instructions for each are in [`docs/INSTALL.md`](docs/INSTALL.md).

```bash
tar xzf terracron-<version>.tar.gz
cd terracron-<version>
```

**1. Docker** (any machine with Docker; the quickest way to try it):
```bash
docker compose up -d
```
Then open `http://<this machine>:8080/`.

**2. A Linux server** (Debian, Ubuntu, Arch Linux, Raspberry Pi OS; browsers on your network are the screens):
```bash
sudo ./deploy/install.sh --engine --web
```

**3. A dedicated display** (a small PC or Raspberry Pi wired to a TV: server and screen in one box):
```bash
sudo ./deploy/install.sh --all
```

More layouts:
```bash
# a screen that shows another machine's map
sudo ./deploy/install.sh --kiosk --server http://map-server

# engine on one machine, map on another
sudo ./deploy/install.sh --engine                                 # engine box
sudo ./deploy/install.sh --web --engine-url http://engine-box    # web box
```

Any device with a modern browser can also be a screen, with no install: open
`http://<server>/?kiosk&display=<name>` full screen.

After installing: the map is at `http://<machine>/`, settings at
`http://<machine>/control.html?display=<name>`, and layer freshness at `http://<machine>/status.html`.
The first start needs a few minutes to fetch every layer.

**Keep it on your own network.** TerraCron has no login: anyone on your local network can change its
settings. Do not forward its port from your router. Details and the optional write token:
[`SECURITY.md`](SECURITY.md).

## Requirements
| Part | What it does | Needs |
|---|---|---|
| **engine** | Fetches public data (NOAA, NASA, USGS, CelesTrak, ham networks…), renders the map layers, runs the live bus (spots, alerts, per-display settings). Serves `/layers`, `/live`, `/api` over HTTP. | Linux, 64-bit (x86-64 or ARM64): Arch Linux, Debian 12+, Ubuntu 24.04+ or Raspberry Pi OS (64-bit). Python 3.11+, 2 CPU cores, 3 GB RAM, internet |
| **web** | The map itself, the settings page and the base-map pictures, for any browser. | Arch Linux or Debian / Ubuntu / Raspberry Pi OS |
| **kiosk** | This machine's screen shows the map full screen (cage + Chromium), restarted within seconds if the browser dies. Makes the machine a dedicated display. | 64-bit Arch Linux, Debian 12+, Ubuntu 24.04+ or Raspberry Pi OS (Bookworm or newer); a screen; a GPU (Intel iGPU or a Raspberry Pi 4 / 5 is fine) |
| **Docker** | Engine and web in one container. | Docker with Compose, 64-bit x86 or ARM, 3 GB RAM |

Browsers need WebGL2. The kiosk USB image boots any UEFI x86-64 PC (`docs/USB-KIOSK.md`).

## Known limits
This is a first public release. What has been run, and what has not:

- **Run on virtual machines:** the installer and the kiosk on Arch Linux, Debian 13 and Ubuntu 24.04
  (x86-64), each rebooted to a screen showing the map; the Docker image on Debian 13 (x86-64).
- **Kiosk on real hardware: not yet.** The kiosk ran on virtual machines with software rendering and
  a virtual screen. It has not been run on a real GPU with a real television.
- **Raspberry Pi and other ARM64 machines: not yet.** Everything was run on x86-64. Each library the
  engine needs publishes a ready-built ARM64 package, but neither the installer, the kiosk nor the
  Docker image has been run on ARM64 or on Raspberry Pi OS.
- **Docker Desktop (macOS, Windows): not yet.** The image was built and run with Docker on Linux.
- **Night shading on a physical display: not yet.** The default night-side blending (worked out in
  linear light) was checked on 4K captures, not on a wall display. Settings has the classic
  blending if it looks wrong on your screen.

Reports from any of these are welcome.

## Data Sources & Attribution

TerraCron fetches only from public feeds: government and scientific agencies, community projects
and a few free public services. It never contacts any proprietary appliance's servers, and it
needs no account or key. The base maps are drawn from open data when a release is built; the
live layers are fetched by the engine on your machine, directly from each source.

**Base maps**
- [Natural Earth](https://www.naturalearthdata.com): coastlines, countries, borders, cities, roads, rivers
- [NASA GIBS](https://www.earthdata.nasa.gov/eosdis/science-system-description/eosdis-components/gibs): Blue Marble imagery, Black Marble city lights, shaded relief
- [NOAA ETOPO 2022](https://www.ncei.noaa.gov/products/etopo-global-relief-model): land relief and ocean depth
- [timezone-boundary-builder](https://github.com/evansiroky/timezone-boundary-builder) (OpenStreetMap contributors): time-zone areas
- CIESIN / NASA SEDAC Gridded Population of the World: population density

**Weather & Earth science**
- NOAA: GFS forecasts (temperature, wind, humidity, waves, ocean currents), global satellite mosaics, GOES lightning, tides, storm outlooks, weather alerts
- NOAA Coral Reef Watch: sea-surface temperature
- USGS: earthquakes; PB2002 plate boundaries (Bird, 2003)
- NASA FIRMS: active fires; NASA GMAO GEOS-CF: air pollutants
- Smithsonian Global Volcanism Program: volcanoes
- U.S. Navy JTWC: tropical cyclones; U.S. Drought Monitor: drought
- RainViewer: rain and snow radar; Open-Meteo: city air quality and place search

**Space & satellites**
- NOAA Space Weather Prediction Center: aurora forecast, solar and geomagnetic conditions
- CelesTrak: satellite orbits (space station, Hubble, amateur satellites)
- NASA: live video from the International Space Station (YouTube's player)

**Aviation, maritime & infrastructure**
- adsb.lol: live aircraft positions
- OpenFlights: airline routes, airports and airline names
- IMF / World Bank Global Shipping Traffic Density: ship traffic
- WRI Global Power Plant Database: power plants

**Amateur radio**
- PSKReporter: FT8 and digital-mode spots; WSPR.live / WSPRnet: WSPR spots
- DX cluster nodes and the Reverse Beacon Network: DX spots; Parks on the Air: POTA spots
- prop.kc2g.com: MUF and foF2 propagation maps; AMSAT: amateur satellite list
- country-files.com (AD1C): DXCC prefixes; HB9HIL: CQ and ITU zone outlines

The complete table, with each source's licence, the credit it asks for and its terms of use, is in
[`NOTICE.md`](NOTICE.md). Some sources set conditions for public or commercial installs
(RainViewer, KC2G, Open-Meteo, WSPR.live): read them before you run TerraCron for anyone but
yourself. Each layer's credit is shown on screen; please leave the credits line switched on.

## Documentation
- [`docs/INSTALL.md`](docs/INSTALL.md) — Installing: Docker, a Linux server, a Raspberry Pi kiosk
- [`docs/USB-KIOSK.md`](docs/USB-KIOSK.md) — USB kiosk
- [`docs/LIVE-API.md`](docs/LIVE-API.md) — Live bus API
- [`docs/LAYER-API.md`](docs/LAYER-API.md) — Writing a layer
- [`SECURITY.md`](SECURITY.md) — Who can change settings
- [`NOTICE.md`](NOTICE.md) — Data sources and credits

## The name
**Terra**, the Earth, plus **cron**, the Linux scheduler (its name comes from *chronos*, Greek for
time). It is a map of the Earth that keeps time, and it runs on Linux — so the pun holds up.

## How it runs
- **Server:**
  - nginx serves `/srv/terracron/www` on port 80: the map at `/`, layer freshness at `/status.html`.
  - `terracron-engine.service` (user `terracron`) fetches and renders layers into `/srv/terracron/www/layers`,
    and runs the live bus on `127.0.0.1:8417` (nginx proxies `/live/` and `/api/`; `docs/LIVE-API.md`).
  - Settings page: `http://<server>/control.html?display=<name>` — every setting, laid out for a desktop browser (works on a phone). The on-screen `m` menu is the short remote list and shows this address as a QR code.
- **Kiosk:** cage + Chromium full screen (`deploy/kiosk/setup-kiosk.sh`; Arch Linux, Debian, Ubuntu, Raspberry Pi OS). Exit checks: `deploy/kiosk/check-kiosk.py recovery|frames`.
- **Any UEFI x86-64 PC:** boots the kiosk from the USB image built by `deploy/kiosk/build-usb-image.sh` — steps in `docs/USB-KIOSK.md`.

## Layout
| Path | What |
|---|---|
| `web/` | The map client (plain WebGL2 + DOM, no build step). `m` opens the on-screen menu; `?layers=precip-radar,temperature` switches layers on for that load; `?kiosk` hides the cursor. `status.html` is the freshness page. |
| `engine/` | Layer engine (Python). `python -m terracron_engine run \| once [ID…] \| list`. One module per layer family in `terracron_engine/layers/`. |
| `engine/terracron_engine/live/` | Live bus: SSE for FT-8 / WSPR / DX / POTA / NWS alerts, per-display settings, presets, site (home, callsign, time zone). |
| `engine/tests/` | `python -m tests.test_proj` (projection vs independent EPSG:3857 math), `python -m tests.test_live` (live bus, recorded samples), `test_freshness`, `test_gaps`, `test_run_one`, `test_validators`, `test_satellite_key`, `test_lightning`, `test_settings_validation`, `test_presets`, `test_dispatch`, `test_code_signature`. |
| `tools/test_build_assets.py`, `deploy/test-install-nginx.sh`, `deploy/kiosk/test-build-usb-image.sh` | Art-pack path checks (`python3 tools/test_build_assets.py`); dry-run checks of the installer's nginx / pacman handling and of the USB build's pacman config (`bash <script>`, no root, nothing outside a temp dir is touched). |
| `tools/test_open_styles_topo_geopol.py`, `tools/test_open_styles_human_ham.py` | Self-tests of the open map styles and their registration in `build_assets.py` (`python3 tools/<file>`; the label checks need the Natural Earth cache under `build/cache/open`, take minutes, and print SKIPPED without it). |
| `tools/test_web_settings.js` | `node tools/test_web_settings.js`: the settings save, notification and URL-override code in `web/` (loaded into a vm, no browser). |
| `web/control.html` | Settings page: every setting with sidebar + search, home/callsign/time zone/alerts, profiles, custom pins, remote reload of a display. |
| `docs/` | `LAYER-API.md` (layer contract), `LIVE-API.md`, `USB-KIOSK.md`, `INSTALL.md`. |
| `tools/build_assets.py` | Builds base-map and city-lights textures: the **open** set (NASA GIBS Blue Marble / relief / Black Marble, and the Oceanic map from `tools/open_basemap.py`, the Topographical and Geopolitical maps from `tools/open_styles.py`, the Human and Ham radio maps from `tools/open_human.py` and `tools/open_ham.py`) plus any **art packs** you have the rights to use, from `TERRACRON_ADDONS` (default `addons/`, not in git). Without one the build is open data only. It stops with the tool to run (`tools/open_basemap.py`, `tools/open_zoom.py` or `tools/open_styles.py`) when a style's world map or any of its 13 regional maps has not been built. |
| `tools/open_basemap.py` | Draws the open-data Oceanic map (Natural Earth, NOAA ETOPO 2022, timezone-boundary-builder) in switchable parts. |
| `tools/open_zoom.py` | Draws the open-data regional maps the Oceanic map shows when zoomed in (Natural Earth roads with US interstate shields, cities, states and hypsometric tints over NOAA ETOPO 2022 relief). |
| `tools/open_styles.py` | Draws the open-data Topographical (terrain tint and hillshade, ocean-floor depth tint, elevation key in feet) and Geopolitical (flat country colours, disputed borders dashed, capitals, every sovereign country named, no time zones) maps, each with its 13 regional maps carrying roads and interstate shields (Natural Earth, NOAA ETOPO 2022). No text is under 9 px on a 1080p display. |
| `tools/open_human.py`, `tools/open_ham.py` | Draw the open-data **Human** (population density, urban areas, roads, rail, ports, airports, cities by population) and **Ham radio** (DXCC prefixes, CQ and ITU zones, Maidenhead grid, continents) map styles: the world map in switchable parts and the 13 regional zoom maps each. `tools/open_style_data.py` fetches their extra source data (GPW population density, Natural Earth railroads/ports/airports/urban areas, cty.dat, zone outlines) into the build cache; `tools/open_style_common.py` is shared drawing code. |
| `tools/open_style_registry.py` | The one table of the open map styles (Oceanic, Topographical, Geopolitical, Human, Ham radio: label, credit, regional-map folder, the tool that draws each) and the code that adds them to the style picker; `build_assets.py` stops, naming the script to run, when any of them is not drawn or lacks a part or one of its 13 regional maps. |
| `deploy/install.sh`, `deploy/make-release.sh` | Installer for any mix of engine / web / kiosk, and the release it installs from (`docs/INSTALL.md`). |
| `Dockerfile`, `docker-compose.yml`, `deploy/docker/` | The container image (nginx + engine), built from an unpacked release; `python3 tools/test_docker_files.py` checks it against the release layout. |
| `build/` | Generated (gitignored). |

## Layers
Each layer has a stable numeric id; saved settings refer to layers by it.
`python -m terracron_engine list` prints all of them with sources.
Not built (`layers/dropped.py`): undersea cables, ROTI, active carrier groups, a vendor's
customer map (1650); "Allow Zooming" (1106) is the client's zoom menu instead. SOTA (sota) is wired but not connected: the SOTA API terms require their
management team's approval before AI-written software may use it.

The first layers (M2). A layer id is a lower-case slug; settings, presets, `?layers=` URLs and the live API still accept the number the layer had before the rename (`engine/terracron_engine/layer_ids.py`, `web/ids.js`):

| ID | Layer | Source | Updates |
|---|---|---|---|
| precip-radar | Rain and snow radar | RainViewer public API (single "Universal Blue" scheme) | 10 min |
| satellite-ir-bw / satellite-ir-color / satellite-water-vapor | Satellite IR B/W, IR color, water-vapor imagery | NOAA GMGSI global geostationary mosaic (AWS) | hourly, ~40 min latency |
| satellite-clouds | Satellite clouds (geocolor-style: visible by day, IR by night) | NOAA GMGSI | hourly |
| satellite-clouds-radar | Satellite Imagery = satellite-clouds + precip-radar (menu bundle) | — | — |
| temperature | Temperature 2 m (°F) | NOAA GFS 0.25° via AWS, one GRIB2 message by byte range | hourly forecast step |
| earthquakes | Earthquakes M2.5+ past week + plate boundaries | USGS GeoJSON; PB2002 (Bird 2003) | 5 min |
| fires-24h | Fires, last 24 h | NASA FIRMS VIIRS NOAA-20 open CSV (no key) | ~hourly, ~3 h latency |
| solar-terrestrial | Solar-terrestrial panel + aurora forecast | NOAA SWPC | 15 min |
| muf-3000km | MUF 3000 km + ionosonde readings | prop.kc2g.com assimilated map (GIRO, NOAA) | 15 min |
| population-density | People per square mile (2020 estimate) | NASA SEDAC GPW v4 via NASA GIBS, CC BY 4.0 | static, rechecked every 90 days |
| shipping-lanes | Ship traffic, relative density from hourly AIS positions 2015-2021 | IMF / World Bank Global Shipping Traffic Density (Esri-hosted tiles), CC BY 4.0 | static, rechecked every 180 days |
| airline-routes | Airline route network (great circles between airports with a scheduled route) | OpenFlights route and airport tables, ODbL 1.0 (route data to 2014) | static, refreshed every 90 days |

A layer that fails keeps its last good data; the legend shows its age and turns
orange when stale (older than 2 × update interval + the source's normal delay).
The engine records a 48 h soak (worst age per layer, stale minutes) shown at the
top of `status.html`. It starts over whenever the set of layers changes, and a data
layer that never delivers fails it.

## Projection
Web Mercator, 3600×2066 canvas, longitude 180°W→180°E, Mercator v 0.177→0.751
(75.03°N → 66.66°S). Art packs are drawn on this canvas so they line up without resampling.

## License
TerraCron is free to use, change and share for **noncommercial purposes** under the
[PolyForm Noncommercial License 1.0.0](LICENSE). Personal use, hobby projects, study, and use by
charities, schools, public research and government bodies are all allowed. **Commercial use is not
permitted**: you may not sell TerraCron, sell a product or service built on it, or use it in a business.

Not everything in this repository is under that licence. Map data and imagery come from public
sources under their own licences, credited in `NOTICE.md`; the two bundled libraries in `web/vendor`
are MIT; the fonts are under the SIL Open Font License (`web/fonts`); the airline table
`engine/terracron_engine/layers/airlines.json` is under the ODbL 1.0. Some live sources also set
their own terms for public or commercial installs (RainViewer, KC2G, Open-Meteo, WSPR.live);
`NOTICE.md` lists them.

Release 0.1.0 was published under the MIT licence and then withdrawn; copies of that release keep
the terms they were published under.
