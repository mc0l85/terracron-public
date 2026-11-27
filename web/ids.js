// Layer ids: the one place the client names them. Each row is [name in LID, layer id (a slug), the
// number the catalog this project was first modelled on gave the layer]. The number survives only so
// a saved settings file, preset or ?layers= URL written under it still works (canonLayerId,
// canonLayerKeys); engine/terracron_engine/layer_ids.py carries the same table, and
// engine/tests/test_layer_ids.py keeps the two, and the layers in the engine, in step.
"use strict";
// Browser storage written before the rename (keys "geovm.*") carries over once to "terracron.*".
// The old keys stay, so an older build still finds its settings. ids.js is the first script of the
// map and the settings page, so this runs before anything reads storage.
(function carryOverStorage() {
  try {
    const OLD = "geo" + "vm.", NEW = "terracron.";
    for (let i = localStorage.length - 1; i >= 0; i--) {
      const k = localStorage.key(i);
      if (k && k.startsWith(OLD) && localStorage.getItem(NEW + k.slice(OLD.length)) === null)
        localStorage.setItem(NEW + k.slice(OLD.length), localStorage.getItem(k));
    }
  } catch (e) { /* storage unavailable: nothing to carry */ }
})();
const LAYER_ID_TABLE = [
  ["airPollutants", "air-pollutants", "320"],
  ["airQualityIndex", "air-quality-index", "1208"],
  ["aircraftAdsb", "aircraft-adsb", "126"],
  ["amateurSatellites", "amateur-satellites", "1858"],
  ["auroraForecast", "aurora-forecast", "2028"],
  ["callsignOnMap", "callsign-on-map", "190"],
  ["centerOnHome", "center-on-home", "856"],
  ["cityAirQuality", "city-air-quality", "319"],
  ["cqItuZones", "cq-itu-zones", "1270"],
  ["cssOrbit", "css-orbit", "1883"],
  ["cyclonesFronts", "cyclones-fronts", "1235"],
  ["droughtMonitorUs", "drought-monitor-us", "1206"],
  ["dxSpots", "dx-spots", "1743"],
  ["earthquakes", "earthquakes", "183"],
  ["fireWeatherOutlookUs", "fire-weather-outlook-us", "1205"],
  ["fires24h", "fires-24h", "1204"],
  ["flightsByAirline", "flights-by-airline", "179"],
  ["forecastFields", "forecast-fields", "71"],
  ["ft8", "ft8", "1741"],
  ["hfAbsorption", "hf-absorption", "2027"],
  ["highAltitudeWind", "high-altitude-wind", "1210"],
  ["hubbleOrbit", "hubble-orbit", "1882"],
  ["issCameras", "iss-cameras", "700"],
  ["issOrbit", "iss-orbit", "1881"],
  ["lightningAlerts", "lightning-alerts", "1857"],
  ["lightningFlashes", "lightning-flashes", "1199"],
  ["lightningLoop", "lightning-loop", "1196"],
  ["lunarPhase", "lunar-phase", "157"],
  ["maidenheadGrid", "maidenhead-grid", "1375"],
  ["moonSubpoint", "moon-subpoint", "1269"],
  ["muf3000km", "muf-3000km", "191"],
  ["nwsAlerts", "nws-alerts", "1854"],
  ["oceanCurrents", "ocean-currents", "1215"],
  ["pota", "pota", "1766"],
  ["powerPlants", "power-plants", "1050"],
  ["precipRadar", "precip-radar", "1190"],
  ["precipRadarLoop", "precip-radar-loop", "1195"],
  ["quakeAlerts", "quake-alerts", "1856"],
  ["quakeRipples", "quake-ripples", "1044"],
  ["relativeHumidity", "relative-humidity", "1200"],
  ["satelliteClouds", "satellite-clouds", "1194"],
  ["satelliteIrBw", "satellite-ir-bw", "1193"],
  ["satelliteIrColor", "satellite-ir-color", "1198"],
  ["satelliteWaterVapor", "satellite-water-vapor", "1234"],
  ["seaSurfaceTemp", "sea-surface-temp", "1216"],
  ["solarTerrestrial", "solar-terrestrial", "194"],
  ["sota", "sota", "1851"],
  ["surfaceVisibility", "surface-visibility", "1209"],
  ["temperature", "temperature", "1201"],
  ["tideLevel", "tide-level", "1214"],
  ["volcanoes", "volcanoes", "252"],
  ["waveHeight", "wave-height", "1213"],
  ["windDirection", "wind-direction", "1212"],
  ["windSpeed10m", "wind-speed-10m", "1211"],
  ["windStreamlines", "wind-streamlines", "1197"],
  ["worstAirCities", "worst-air-cities", "318"],
  ["wspr", "wspr", "1742"],
];
const LID = {};                       // LID.precipRadar === "precip-radar"
const LEGACY_LAYER_ID = {};           // "1190" -> "precip-radar"
for (const [name, slug, legacy] of LAYER_ID_TABLE) { LID[name] = slug; LEGACY_LAYER_ID[legacy] = slug; }
Object.freeze(LID);

// The six built-in weather bundles are gone (presets are the user's own now). A saved settings file,
// preset or ?layers= URL that names one is read as if it did not; the layers picked one by one stay.
const REMOVED_LAYER_IDS = new Set(["1217", "1218", "1219", "1220", "1221", "1591", "radar-storms-lightning", "storms-clouds-wind",
  "satellite-clouds-radar", "temp-radar-wind", "winds-jet-ir", "fire-weather-hotspots"]);
// a set renamed within a layer: {layer: {old set name: new}} (the power plants' gas set was "lng")
const SET_ALIAS = { "power-plants": { lng: "gas" } };
function canonLayerSets(obj) {
  const out = {};
  for (const [id, v] of Object.entries(obj)) {
    const al = Object.prototype.hasOwnProperty.call(SET_ALIAS, id) ? SET_ALIAS[id] : {};
    const one = (x) => (typeof x === "string" && Object.prototype.hasOwnProperty.call(al, x) ? al[x] : x);
    out[id] = Array.isArray(v) ? v.map(one) : one(v);
  }
  return out;
}

// a layer id given as a slug or as an old catalog number -> the slug
function canonLayerId(id) { return Object.prototype.hasOwnProperty.call(LEGACY_LAYER_ID, id) ? LEGACY_LAYER_ID[id] : id; }

// {layer id: value} with old-number keys turned into slugs; when both spellings are present the slug's value wins
function canonLayerKeys(obj) {
  const out = {};
  if (!obj || typeof obj !== "object") return out;
  for (const k of Object.keys(obj)) if (canonLayerId(k) === k && !REMOVED_LAYER_IDS.has(k)) out[k] = obj[k];
  for (const k of Object.keys(obj)) if (!REMOVED_LAYER_IDS.has(k) && !(canonLayerId(k) in out)) out[canonLayerId(k)] = obj[k];
  return out;
}

// a settings document read from storage or the server, with old-number keys in layers / layerSets turned into slugs
function canonSettings(doc) {
  if (!doc || typeof doc !== "object") return doc;
  const out = Object.assign({}, doc);
  for (const k of ["layers", "layerSets"]) if (out[k] && typeof out[k] === "object") out[k] = canonLayerKeys(out[k]);
  if (out.layerSets && typeof out.layerSets === "object") out.layerSets = canonLayerSets(out.layerSets);
  return out;
}

// presets ({name: {layers, sets?}}) the same way
function canonPresets(doc) {
  if (!doc || typeof doc !== "object") return doc;
  const out = {};
  for (const [name, p] of Object.entries(doc)) {
    out[name] = p && typeof p === "object" ? Object.assign({}, p) : p;
    for (const k of ["layers", "sets"]) if (p && p[k] && typeof p[k] === "object") out[name][k] = canonLayerKeys(p[k]);
    if (p && p.sets && typeof p.sets === "object") out[name].sets = canonLayerSets(out[name].sets);
  }
  return out;
}

// a manifest from an engine that still publishes the old numbers (a deploy in progress): re-keyed so the client sees slugs
function canonManifest(man) {
  if (!man || typeof man !== "object" || !man.layers) return man;
  const layers = {};
  for (const [id, l] of Object.entries(man.layers)) {
    const slug = canonLayerId(id);
    layers[slug] = Object.assign({}, l, { id: slug });
    if (Array.isArray(l.uses)) layers[slug].uses = l.uses.map(canonLayerId);
  }
  const combos = (man.combos || []).map((c) => Object.assign({}, c, { id: canonLayerId(c.id), members: (c.members || []).map(canonLayerId) }));
  return Object.assign({}, man, { layers, combos });
}

if (typeof module !== "undefined") module.exports = { REMOVED_LAYER_IDS, canonLayerSets, LID, LEGACY_LAYER_ID, canonLayerId, canonLayerKeys, canonSettings, canonPresets, canonManifest };
