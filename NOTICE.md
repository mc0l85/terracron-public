# Notices and data attribution

TerraCron draws its map from public data feeds and bundles a few third-party files.
This page lists every one of them, with the credit each provider asks for.
On screen, each layer carries its own credit (the `credit` field in the manifest), and the
base map's credit is drawn in the data-credits line along the bottom of the map. Leave that line
switched on: several of the licences below require visible attribution.

Where a licence is named below, it is the one the provider publishes. Where none is named, the
provider asks for credit or sets terms of use without a formal licence; follow the link and
read those terms before you run a public or heavy-traffic install.

## Bundled third-party code, fonts and data

| Path | What | Licence |
|---|---|---|
| `web/vendor/satellite.min.js` | satellite.js (SGP4 orbit propagation) | MIT, `web/vendor/satellite.LICENSE.md` |
| `web/vendor/qrcode.js` | qrcode-generator 1.4.4 by Kazuhiko Arase | MIT, `web/vendor/qrcode.LICENSE` |
| `web/fonts/GoogleSans*.woff2` | Google Sans, Google Sans Code, Google Sans Flex | SIL Open Font License 1.1, `web/fonts/OFL-*.txt`. The fonts carry no Reserved Font Names, but the Google trademarks may not be used to name or brand this project (`web/fonts/TRADEMARKS-*.md`). |
| `engine/terracron_engine/layers/airlines.json` | Airline table for the by-airline flights layer: operator ranking from one adsb.lol snapshot, names from OpenFlights `airlines.dat` (built by `tools/build_airlines.py`) | Open Database License 1.0 (https://opendatacommons.org/licenses/odbl/1-0/), not under TerraCron's own licence: it is a derived database of two ODbL sources. Contains information from OpenFlights and adsb.lol, which are made available under the ODbL. If you change it and share it publicly, share it under the ODbL too. |

## Base maps (built by `tools/build_assets.py`, `tools/open_basemap.py` and `tools/open_zoom.py`)

| Source | Used for | Licence or terms |
|---|---|---|
| [Natural Earth](https://www.naturalearthdata.com) 1:10m and 1:50m | Coastlines, countries, borders (with Natural Earth's own marking of disputed boundaries on the Geopolitical map), states, populated places, rivers, lakes, ranges and peaks, land mask; roads and cross-blended hypsometric tints on the Oceanic regional zoom maps; urban areas, railroads, ports and airports of the Human style; country shapes of the Ham radio style | Public domain. Credit: "Natural Earth" |
| [Natural Earth](https://www.naturalearthdata.com) 1:10m populated places | Mechanical display mode's night-side city lights, drawn as pinpricks (`tools/build_places.py` writes `assets/lights/places.json`) | Public domain. Shown on screen in the data-credits line as "Natural Earth populated places (city lights)" while Mechanical mode is on. |
| [NOAA ETOPO 2022](https://www.ncei.noaa.gov/products/etopo-global-relief-model), 60 arc-second | Ocean depth and land relief (Oceanic), terrain tint, hillshade and ocean-floor tint (Topographical), relief under the Human and Ham radio styles | Public domain (US government work). Credit: "NOAA ETOPO 2022" |
| [timezone-boundary-builder](https://github.com/evansiroky/timezone-boundary-builder) | Time-zone areas on land (Oceanic only; the Topographical, Geopolitical, Human and Ham radio maps draw no time zones) | ODbL 1.0. Credit: "© OpenStreetMap contributors" |
| [NASA GIBS](https://www.earthdata.nasa.gov/eosdis/science-system-description/eosdis-components/gibs): Blue Marble, Black Marble, shaded relief | "Earth View" base map and city lights | NASA imagery, no restriction on use. Credit: "NASA GIBS / Blue Marble / Black Marble" |
| [GPW v4.11 population density, 2020](https://www.earthdata.nasa.gov/data/catalog/sedac-ciesin-sedac-gpwv4-popdens-r11-4.11) (CIESIN, Columbia University / NASA SEDAC), fetched as the colour-coded NASA GIBS layer `GPW_Population_Density_2020` | Population density under the "Human" map style (`tools/open_human.py`; fetched into the build cache by `tools/open_style_data.py`, never committed) | CC BY 4.0. Credit: "GPW v4 (CIESIN, Columbia University / NASA SEDAC)" |

## Live layers (fetched by the engine and the live bus)

| Source | Layers | Licence or terms |
|---|---|---|
| NOAA: [GFS and GFS-Wave](https://registry.opendata.aws/noaa-gfs-bdp-pds/), [GMGSI](https://registry.opendata.aws/noaa-gmgsi/), [GOES GLM](https://registry.opendata.aws/noaa-goes/) (via the NOAA Open Data Dissemination program on AWS), [RTOFS](https://nomads.ncep.noaa.gov), [SWPC](https://www.swpc.noaa.gov), [CO-OPS tides](https://tidesandcurrents.noaa.gov), [NHC](https://www.nhc.noaa.gov), [SPC](https://www.spc.noaa.gov), [National Weather Service API](https://www.weather.gov/documentation/services-web-api) | Weather, wind, temperature, waves, ocean currents, global satellite mosaic, lightning, solar and space weather, aurora, tides, storms, outlooks, NWS alerts | Public domain (US government work). The NWS API asks every client to send a User-Agent that includes contact details. |
| [NOAA Coral Reef Watch CoralTemp](https://coralreefwatch.noaa.gov), served by [PacIOOS ERDDAP](https://pae-paha.pacioos.hawaii.edu/erddap/) | Sea-surface temperature | Public domain (US government work). Credit NOAA Coral Reef Watch and PacIOOS. |
| [USGS Earthquake Hazards](https://earthquake.usgs.gov) | Earthquakes | Public domain (US government work) |
| [NASA FIRMS](https://firms.modaps.eosdis.nasa.gov) | Active fires | NASA data, no restriction on use. Credit NASA FIRMS. |
| [NASA GMAO GEOS-CF](https://gmao.gsfc.nasa.gov/weather_prediction/GEOS-CF/) via NASA NCCS | Air pollutants | NASA data, no restriction on use. Credit NASA GMAO. |
| [Open-Meteo](https://open-meteo.com) Air Quality and Geocoding APIs | City air quality, place search in the settings page | Data under CC BY 4.0. Credit: "Weather data by Open-Meteo.com". The free API is for non-commercial use only, within its daily and hourly limits ([terms](https://open-meteo.com/en/terms)); a commercial install needs an Open-Meteo API key. Place names come from GeoNames (CC BY 4.0). |
| [U.S. Drought Monitor](https://droughtmonitor.unl.edu) | Drought | Credit: National Drought Mitigation Center, USDA and NOAA |
| [U.S. Navy JTWC](https://www.metoc.navy.mil/jtwc/jtwc.html) | Western Pacific and Indian Ocean tropical cyclones | US government work |
| [Smithsonian Global Volcanism Program](https://volcano.si.edu) | Volcanoes | Credit requested: Global Volcanism Program, Smithsonian Institution. GVP's citation form: "Global Volcanism Program, YEAR. [Database] Volcanoes of the World (v. VERSION). Distributed by Smithsonian Institution", with the version's DOI (for example https://doi.org/10.5479/si.GVP.VOTW5-2026.5.4). Smithsonian content not marked CC0 is for non-commercial use ([terms](https://www.si.edu/termsofuse)). |
| [RainViewer](https://www.rainviewer.com/api.html) | Radar | Credit, shown with the layer: "Weather data by RainViewer", linked to rainviewer.com. The API page offers it for personal, educational and small community use, and RainViewer's [terms](https://www.rainviewer.com/terms.html) forbid copying or distributing its content without written permission. The engine caches radar tiles and serves the rendered frames to your own displays, so get RainViewer's written permission before running a public instance. The radar legend in `engine/terracron_engine/layers/radar.py` is RainViewer's published colour table. |
| [adsb.lol](https://adsb.lol) | Live commercial flights | ODbL 1.0. adsb.lol asks API users to keep request rates low and to contact them before production use. No contact has been made for this private install; whoever runs a public or heavy-traffic instance must contact adsb.lol first. |
| [OpenFlights](https://openflights.org/data.php) airline table (`airlines.dat`) | Airline names for the by-airline flights layer (`engine/terracron_engine/layers/airlines.json`, built by `tools/build_airlines.py`) | Open Database License 1.0 (contents under the Database Contents License). Credit: OpenFlights.org and its contributors. Operator ranking comes from one adsb.lol snapshot (above). |
| [NASA SEDAC Gridded Population of the World v4](https://sedac.ciesin.columbia.edu/data/collection/gpw-v4) via [NASA GIBS](https://earthdata.nasa.gov/gibs) | People per square mile | CC BY 4.0. Credit: CIESIN, Columbia University; NASA SEDAC; NASA GIBS. |
| IMF / World Bank [Global Shipping Traffic Density](https://datacatalog.worldbank.org/search/dataset/0037580) (Cerdeiro, Komaromi, Liu and Saeed, 2020), Esri-hosted copy | Ship traffic density (AIS) | CC BY 4.0. Credit: International Monetary Fund, World Bank Group (ESMAP, PROBLUE), Esri Oceans. |
| [OpenFlights](https://openflights.org/data.php) route and airport tables (`routes.dat`, `airports.dat`) | Airline route network | Open Database License 1.0. Credit: OpenFlights.org and its contributors. The route data ends June 2014 (the files were last re-exported in 2017). |
| [WRI Global Power Plant Database](https://datasets.wri.org/dataset/globalpowerplantdatabase) v1.3.0 | Energy grid | CC BY 4.0. Credit World Resources Institute. |
| PB2002 plate boundaries (Bird, 2003, *Geochemistry, Geophysics, Geosystems* 4(3), 1027) via [fraxen/tectonicplates](https://github.com/fraxen/tectonicplates) | Plate boundaries under the earthquake layer | ODC-BY 1.0 |
| [HB9HIL/hamradio-zones-geojson](https://github.com/HB9HIL/hamradio-zones-geojson) | CQ and ITU zones (the CQ / ITU zones layer and the "Ham radio" map style) | MIT |
| [CelesTrak](https://celestrak.org) and [AMSAT](https://www.amsat.org) | Satellite orbits (TLEs), amateur satellite list | Credit CelesTrak and AMSAT. CelesTrak's [usage policy](https://celestrak.org/usage-policy.php) asks for no more than one query an hour per data set and for clients to stop on any error response. The FM and linear satellite lists in `engine/terracron_engine/layers/_space_amsat.py` (names, catalog numbers, frequencies) are transcribed from AMSAT's "Live FM Satellites" and "Live Linear Satellites" pages; AMSAT publishes no reuse terms for them. |
| [prop.kc2g.com](https://prop.kc2g.com) (GIRO and NOAA ionosondes) | MUF and foF2 propagation maps | Credit KC2G. KC2G publishes no licence for its assimilated maps (see its [about page](https://prop.kc2g.com/about/)); ask KC2G for permission before running a public instance. |
| [PSKReporter](https://pskreporter.info) (MQTT feed at mqtt.pskreporter.info) | FT8 and digital-mode spots | Credit PSKReporter (Philip Gladstone). Use the sampled feed unless you need the full one. |
| [WSPR.live](https://wspr.live) (wsprnet.org spots) | WSPR spots | Credit WSPR.live and WSPRnet. Its query API has rate limits. WSPR.live allows use in projects whose results are free of charge for everyone and forbids commercial or profit-oriented use. |
| [Parks on the Air](https://pota.app) | POTA spots | Credit Parks on the Air. |
| DX cluster (NC7J / VE7CC nodes), [Reverse Beacon Network](https://reversebeacon.net); country data from [country-files.com](https://www.country-files.com) (cty.dat, AD1C; MIT licence, [text](https://www.country-files.com/copyright/)) | DX and RBN spots and their locations; the DXCC entity prefixes of the "Ham radio" map style (`tools/open_ham.py`, which fetches Big CTY into the build cache) | MIT. Credit the cluster nodes, the RBN and AD1C; keep AD1C's copyright notice and the MIT permission notice with copies. |
| [NASA](https://www.youtube.com/@NASA) live ISS streams on YouTube | ISS live video | Played in YouTube's embedded player under YouTube's terms. NASA imagery is not copyrighted. |

Summits on the Air (sota.org.uk) is wired into the live bus but **not connected**: the SOTA API
terms require approval from the SOTA Management Team before AI-written software may connect.

## Streaming a display publicly

The installer's `--stream` role broadcasts one display to YouTube. A public stream is a public
instance: the terms above that say "ask permission before running a public instance" or forbid
copying or distributing the content apply to it. Leave these layers off on a streamed display:
RainViewer radar (`precip-radar`, `precip-radar-loop`) and the KC2G MUF map (`muf-3000km`), until
the provider has given permission, and the ISS video embed (`iss-cameras`), which plays NASA's
YouTube streams inside someone else's player. The installer saves a new stream display with those
layers, the home pin, custom pins, the callsign and the near-home alert layers (quake, lightning,
NWS alerts) off, and the data-credits line on; keep the credits line on, since several licences above
require visible attribution. Other layers also carry terms (WSPR.live, Open-Meteo and others above
allow non-commercial use only): read each row before you turn one on.

## Not affiliated

TerraCron is an independent project. It is not affiliated with or endorsed by any data
provider listed here.

## Provenance

Some layers also answer to a legacy number (`engine/terracron_engine/layer_ids.py`, `web/ids.js`).
Those numbers are kept only so older settings files, presets and URLs still load; they carry no
content.
