// Settings schema shared by the settings page (control.html, every row) and the
// on-screen menu (menu.js, the short remote-control list from quickSchema).
// Every display preference that works without a cloud account has a row here.
"use strict";

const HAM_BANDS = ["160m", "80m", "60m", "40m", "30m", "20m", "17m", "15m", "12m", "10m", "6m", "2m"];
const SAT_KEYS = { iss: "ISS", css: "CSS (Tiangong)", hst: "HST (Hubble)", fm: "AMSAT FM", linear: "AMSAT linear" };

const DEFAULTS = {
  // map
  set: "open", mode: "oceanic", zoom: "world", idlWhite: true,   // set/mode: replaced by sets.json's default on load
  scroll: "classic", center: 0, centerHome: false,
  autocycle: "off", autocycleSec: 60,
  // night side / terminator
  dark: 55, line: "normal", twilight: "standard", greyline: "color", lights: 80, lightsCurve: "gentle", shipping: 0, aero: 0, pollution: 0, population: 0,
  blend: "linear",              // linear (default) | classic: the night side's darkening, greyline and lights worked out in linear light (app.js map shader, uLinear)
  moon: false, moonOpacity: 40, moonFuzz: 30, moonFill: false, moonHue: 210,
  // display
  displayMode: "standard",      // standard | mechanical (a strip of film with odometers in its margin: app.js, Mechanical display mode)
  sun: true, analemma: false, gray: false, slim: false, zoneHighlight: "local", legends: true, home: true, font: "gsflex",
  baseParts: {},                // parts of a base map turned off, by "<set>/<mode>" (maps made of parts)
  nightMode: "off", nightStrength: 50, callsign: false, callsignSize: 3, callsignColor: "#ffffff", pins: true,
  callsignPos: "bc", callsignX: 0, callsignY: 0, callsignSlashZero: true,   // screen edge/corner + offset (px of a 1920 x 1080 screen)
  pipSize: 26, pipCorner: "br", pipStream: "swap",   // ISS live view (layer iss-cameras): width in % of the screen, corner, NASA stream (hd, live, or swap between them)
  // time
  h24: true, seconds: true, utc: true, utc12: false, dateFmt: "long", clockPos: "bottom",   // clockPos: top | middle | bottom (the clocks and dates)
  timeMode: "live", manualTime: "", fastHours: 6,
  // satellites
  sats: { iss: { name: true, info: true, future: true, footprint: true, trail: 45 },
          css: { name: true, info: false, future: true, footprint: false, trail: 45 },
          hst: { name: true, info: false, future: true, footprint: false, trail: 45 },
          fm: { name: true, info: false, future: false, footprint: false, trail: 20 },
          linear: { name: true, info: false, future: false, footprint: false, trail: 20 } },
  // ham radio spots (FT-8, WSPR, DX, POTA, SOTA)
  hamCall: "", hamPaths: true, hamBands: {},
  // layers
  layers: {}, layerSets: {},
  // profiles / system
  profile: "", profileRotate: 0, dailyReload: true, reloadNonce: 0,
  customPins: [],
  // colours, widths, sizes and shadows of everything drawn (styles.js; empty = built-in look)
  styles: {},
  activeLayers: "off",          // the active-layers readout: off | corner (bottom-right, above the clock: layers.js renderActiveLayers)
};

// Text fonts: bundled in web/fonts/ (SIL Open Font License; fonts.css), so a display
// needs no internet font service. "system" is whatever the screen's browser has.
const FONTS = {
  gsflex: { label: "Google Sans Flex", css: '"Google Sans Flex", system-ui, sans-serif' },
  gsans:  { label: "Google Sans", css: '"Google Sans", system-ui, sans-serif' },
  gscode: { label: "Google Sans Code (monospaced)", css: '"Google Sans Code", ui-monospace, monospace' },
  system: { label: "System (the screen's own)", css: "system-ui, sans-serif" },
};
// The base map actually drawn: the display's own art set and style, in Standard and in Mechanical mode
// alike (Mechanical mode is a frame around the map; any map can be on its film). One place decides it,
// so the map, its parts switches, the legend and the credits always agree.
function mapChoice(S, SETS) {
  return { set: S.set, mode: S.mode };
}
function fontCSS() { return (FONTS[typeof S !== "undefined" && S && S.font] || FONTS.gsflex).css; }

const pct = (v) => v + "%";
const lonLabel = (v) => (v === 0 ? "0°" : Math.abs(v) + "°" + (v < 0 ? "W" : "E"));

// Each row: {key, label, type: toggle|choice|range|action|layer|combo|set|text, need?, ...}
// `ctx` = {S, SITE, SETS, MAN, presets, run: {...actions}} supplied by the caller.
// `need` says why a row has no visible effect right now (a setting it depends on
// is off, or the site has no home/callsign yet); the menu and the settings page show it.
const HAM_LAYERS = [LID.ft8, LID.wspr, LID.dxSpots, LID.pota, LID.sota];
const SAT_LAYER = { iss: LID.issOrbit, hst: LID.hubbleOrbit, css: LID.cssOrbit, fm: LID.amateurSatellites, linear: LID.amateurSatellites };
function settingsSchema(ctx) {
  const SETS = ctx.SETS || { sets: {}, zooms: [], overlays: {} };
  const S = ctx.S, SITE = ctx.SITE || {};
  const fx = mapChoice(S, SETS), set = SETS.sets[fx.set] || { modes: {} };
  const rows = [];
  const sec = (title, id) => rows.push({ section: title, id });
  const on = (id) => (+S.layers[id] || 0) > 0;
  const world = S.zoom === "world";
  const mechOn = S.displayMode === "mechanical";
  const noHome = !(SITE.home && isFinite(SITE.home.lat)) && "set Home in Settings › Home & pins";
  const moonOff = !S.moon && !on(LID.moonSubpoint) && "turn on Moon terminator";
  const centerHome = S.centerHome || on(LID.centerOnHome);            // layer center-on-home is the catalog's switch for the same thing
  const hamOff = !HAM_LAYERS.some(on) && "turn on a ham layer (FT8, WSPR, DX, POTA)";
  const satNeed = (k) => {
    const id = SAT_LAYER[k], sets = S.layerSets[id];
    if (!on(id)) return "turn on the " + (id === LID.amateurSatellites ? "AMSAT" : SAT_KEYS[k]) + " layer";
    if (id === LID.amateurSatellites && Array.isArray(sets) && !sets.includes(k)) return "turn on " + SAT_KEYS[k] + " in the AMSAT layer";
    return null;
  };

  // Layers (generated from the engine manifest)
  rows.push(...layerRows(ctx));

  sec("Map", "map");
  const chosen = SETS.sets[S.set] || { modes: {} };
  rows.push({ label: "Art set", type: "choice", key: "set", options: Object.keys(SETS.sets).map((k) => [k, SETS.sets[k].label]) });
  rows.push({ label: "Map style", type: "choice", key: "mode", options: Object.keys(chosen.modes).map((k) => [k, chosen.modes[k].label]) });
  // the International Date Line is a part of the open map (tools/open_basemap.py); a set without one leaves this inert
  const idlPart = world && ((set.modes[fx.mode] || {}).parts || []).some((p) => p.id === "idl");
  const idlOff = ((S.baseParts || {})[fx.set + "/" + fx.mode] || {}).idl === false;
  rows.push({ label: "White date line at night", type: "toggle", key: "idlWhite",
    need: !world ? "world map only" : !idlPart ? "this map has no date line" : idlOff ? "turn on the date line in the map parts" : null });
  rows.push({ label: "Zoom", type: "choice", key: "zoom", options: [["world", "World"], ...(SETS.zooms || []).map((z) => [z.id, z.name])] });
  rows.push({ label: "Map motion", type: "choice", key: "scroll", options: [["classic", "Classic: map scrolls, night side fixed"], ["fixed", "Fixed map: night side moves"]],
    need: !world ? "zoomed maps never scroll" : mechOn ? "Mechanical mode always scrolls the map" : centerHome && S.scroll !== "fixed" ? "Center on home holds the map still" : null });
  rows.push({ label: "Center longitude (fixed map)", type: "range", key: "center", min: -180, max: 165, step: 15, fmt: lonLabel,
    need: !world ? "world map only" : mechOn ? "Mechanical mode keeps noon at the centre" : centerHome && !noHome ? "Center on home is on" : S.scroll !== "fixed" && !centerHome ? "only with Map motion: Fixed map" : null });
  rows.push({ label: "Center on home (fixes the map)", type: "toggle", key: "centerHome", need: noHome || (!world && "world map only") || (mechOn && "Mechanical mode keeps noon at the centre") || null });
  rows.push({ label: "Cycle maps (demo)", type: "choice", key: "autocycle", options: [["off", "Off"], ["cycle", "Cycle maps"], ["zoom", "Cycle zoom maps"]] });
  rows.push({ label: "Cycle interval", type: "range", key: "autocycleSec", min: 30, max: 300, step: 30, fmt: (v) => v + " s",
    need: S.autocycle === "off" ? "turn on Cycle maps (demo)" : null });

  sec("Night side", "night");
  rows.push({ label: "Night side darkness", type: "range", key: "dark", min: 0, max: 100, step: 5, fmt: pct });
  rows.push({ label: "Terminator line", type: "choice", key: "line", need: mechOn ? "Mechanical mode has one soft penumbra" : null, options: [["hard", "Hard"], ["normal", "Normal"], ["soft", "Soft"]] });
  rows.push({ label: "Twilight bands", type: "choice", key: "twilight", need: mechOn ? "Mechanical mode has one soft penumbra" : null,
    options: [["standard", "Off (smooth fade)"], ["civil", "Civil (sun 0–6° down)"], ["nautical", "Nautical (sun 0–12° down)"],
              ["astronomical", "Astronomical (sun 0–18° down)"], ["all", "All three, stepped"]] });
  rows.push({ label: "Twilight colour", type: "choice", key: "greyline", need: mechOn ? "Mechanical mode has its own flat night side" : null,
    options: [["color", "Colour"], ["neutral", "Neutral"]] });
  rows.push({ label: "Blending", type: "choice", key: "blend", need: mechOn ? "Mechanical mode has its own film look" : null,
    options: [["classic", "Classic"], ["linear", "Linear light"]] });
  rows.push({ label: "Human lights", type: "range", key: "lights", min: 0, max: 100, step: 10, fmt: pct });
  rows.push({ label: "Human lights fade-in", type: "choice", key: "lightsCurve", need: mechOn ? "Mechanical mode has its own pinpricks" : null,
    options: [["gentle", "Gentle (come up as it gets dark)"], ["classic", "Classic (straight with the twilight)"]] });
  for (const [k, o] of Object.entries(SETS.overlays || {})) rows.push({ label: o.label, type: "range", key: k, min: 0, max: 100, step: 10, fmt: pct });
  rows.push({ label: "Moon terminator", type: "toggle", key: "moon" });
  rows.push({ label: "Moon opacity", type: "range", key: "moonOpacity", min: 10, max: 100, step: 10, fmt: pct, need: moonOff || null });
  rows.push({ label: "Moon edge softness", type: "range", key: "moonFuzz", min: 0, max: 100, step: 10, fmt: pct, need: moonOff || null });
  rows.push({ label: "Moon fill", type: "toggle", key: "moonFill", need: moonOff || null });
  rows.push({ label: "Moon colour", type: "range", key: "moonHue", min: 0, max: 330, step: 30, fmt: (v) => v + "°", need: moonOff || null });

  sec("Display", "display");
  rows.push({ label: "Display mode", type: "choice", key: "displayMode",
    options: [["standard", "Standard"], ["mechanical", "Mechanical: film strip with odometers"]] });
  rows.push({ label: "Text font", type: "choice", key: "font", options: Object.entries(FONTS).map(([k, f]) => [k, f.label]) });
  rows.push({ label: "Sun marker", type: "toggle", key: "sun" });
  rows.push({ label: "Analemma", type: "toggle", key: "analemma" });
  rows.push({ label: "Grayscale mode", type: "toggle", key: "gray" });
  rows.push({ label: "Slim time band", type: "toggle", key: "slim", need: mechOn ? "Mechanical mode keeps the standard hour columns" : null });
  rows.push({ label: "Highlight in the time band", type: "choice", key: "zoneHighlight", need: null,
    options: [["local", "Your time zone"], ["utc", "UTC (zone Z)"], ["both", "Both"], ["off", "Off"]] });
  const pinsSet = (S.customPins || []).length > 0;
  const noCall = !SITE.callsign && "set your callsign in Settings › Callsign";
  rows.push({ label: "Legends", type: "toggle", key: "legends", need: !Object.values(S.layers).some((v) => +v > 0) ? "no layers are on" : null });
  rows.push({ label: "Active layers list", type: "choice", key: "activeLayers", options: [["off", "Off"], ["corner", "Bottom right corner"]] });
  rows.push({ label: "Home marker", type: "toggle", key: "home", need: noHome || null });
  rows.push({ label: "Custom pins", type: "toggle", key: "pins", need: !pinsSet ? "add a pin below" : null });
  rows.push({ label: "Callsign on map", type: "toggle", key: "callsign", need: noCall || null });
  const callNeed = noCall || (!S.callsign && !on(LID.callsignOnMap) ? "turn on Callsign on map" : null);
  rows.push({ label: "Callsign size", type: "range", key: "callsignSize", min: 1, max: 5, step: 1, fmt: (v) => v + " of 5", need: callNeed });
  rows.push({ label: "Callsign colour", type: "color", key: "callsignColor", need: callNeed });
  rows.push({ label: "Slashed zeros (Ø)", type: "toggle", key: "callsignSlashZero", need: callNeed });
  rows.push({ label: "Callsign position", type: "choice", key: "callsignPos", need: callNeed,
    options: [["bc", "Bottom centre (level with the clocks)"], ["bl", "Bottom left (above the clock)"], ["br", "Bottom right (above the date)"],
              ["tl", "Top left"], ["tc", "Top centre"], ["tr", "Top right"]] });
  rows.push({ label: "Callsign nudge right", type: "range", key: "callsignX", min: -960, max: 960, step: 1, fmt: () => "px", need: callNeed });
  rows.push({ label: "Callsign nudge down", type: "range", key: "callsignY", min: -540, max: 540, step: 1, fmt: () => "px", need: callNeed });
  rows.push({ label: "Night mode (dim screen)", type: "choice", key: "nightMode", options: [["off", "Off"], ["auto", "Auto"], ["manual", "Manual"]],
    need: S.nightMode === "auto" && noHome ? "Auto uses 10 PM–6 AM until Home is set" : null });
  rows.push({ label: "Night mode strength", type: "range", key: "nightStrength", min: 0, max: 90, step: 10, fmt: pct,
    need: S.nightMode === "off" ? "turn on Night mode" : null });

  sec("Time", "time");
  rows.push({ label: "24-hour scale", type: "toggle", key: "h24" });
  rows.push({ label: "Show seconds", type: "toggle", key: "seconds", need: mechOn ? "Mechanical mode shows hours and minutes on its odometer" : null });
  rows.push({ label: "Show UTC", type: "toggle", key: "utc" });          // Mechanical mode: a UTC drum under the home clock in the right column
  rows.push({ label: "UTC 12-hour", type: "toggle", key: "utc12", need: !S.utc ? "turn on Show UTC" : null });
  rows.push({ label: "Date format", type: "choice", key: "dateFmt", need: mechOn ? "Mechanical mode has a lettered date odometer" : null, options: [["long", "Wed, Sep 23, 2026"], ["numeric", "9/23/2026"], ["iso", "2026-09-23"], ["day", "Wednesday 23 September"]] });
  rows.push({ label: "Clock & date position", type: "choice", key: "clockPos", need: mechOn ? "Mechanical mode keeps its odometers in the film margin" : null, options: [["top", "Top"], ["middle", "Middle"], ["bottom", "Bottom"]] });
  rows.push({ label: "Clock", type: "choice", key: "timeMode", options: [["live", "Live"], ["manual", "Manual time"], ["fast", "Fast forward"]] });
  rows.push({ label: "Manual time", type: "text", key: "manualTime", placeholder: "2026-12-21T12:00", need: S.timeMode !== "manual" ? "only with Clock: Manual time" : null });
  rows.push({ label: "Fast forward speed", type: "range", key: "fastHours", min: 1, max: 48, step: 1, fmt: (v) => v + " h / s", need: S.timeMode !== "fast" ? "only with Clock: Fast forward" : null });

  sec("Ham radio", "ham");
  rows.push({ label: "Callsign filter", type: "text", key: "hamCall", placeholder: "e.g. W1AW (blank = all)", need: hamOff || null });
  rows.push({ label: "Show paths", type: "toggle", key: "hamPaths", need: ![LID.ft8, LID.wspr, LID.dxSpots].some(on) ? "turn on FT8, WSPR or DX cluster spots" : null });
  for (const b of HAM_BANDS) rows.push({ label: "Band " + b, type: "band", band: b, need: hamOff || null });

  sec("Satellites", "sats");
  const pipOff = !on(LID.issCameras) && "turn on ISS camera streams";
  rows.push({ label: "ISS live view feed", type: "choice", key: "pipStream", need: pipOff || null,
    options: [["swap", "Both, swapping every 10 minutes"], ["hd", "HD Earth views"], ["live", "Live video: crew cabin or Earth"]] });
  rows.push({ label: "ISS live view size", type: "range", key: "pipSize", min: 10, max: 60, step: 2, fmt: (v) => v + "% of screen width", need: pipOff || null });
  rows.push({ label: "ISS live view position", type: "choice", key: "pipCorner", need: pipOff || null,
    options: [["br", "Bottom right"], ["bl", "Bottom left"], ["tr", "Top right"], ["tl", "Top left"]] });
  for (const [k, name] of Object.entries(SAT_KEYS)) {
    const need = satNeed(k);
    rows.push({ label: name + " · names", type: "sat", sat: k, field: "name", need });
    rows.push({ label: name + " · info", type: "sat", sat: k, field: "info", need });
    rows.push({ label: name + " · future path", type: "sat", sat: k, field: "future", need });
    rows.push({ label: name + " · footprint", type: "sat", sat: k, field: "footprint", need });
    rows.push({ label: name + " · trail", type: "satrange", sat: k, field: "trail", min: 0, max: 600, step: 15, fmt: (v) => v + " min", need });
  }

  sec("Profiles", "profiles");
  for (const name of Object.keys(ctx.presets || {})) rows.push({ label: "Use “" + name + "”", type: "action", run: () => ctx.run.applyPreset(name) });
  rows.push({ label: "Rotate profiles", type: "range", key: "profileRotate", min: 0, max: 120, step: 5, fmt: (v) => (v ? v + " min" : "Off"),
    need: !Object.keys(ctx.presets || {}).length ? "no profiles saved" : null });

  sec("System", "system");
  rows.push({ label: "Auto-maintenance (reload 3 AM)", type: "toggle", key: "dailyReload" });
  rows.push({ label: "Layer status page", type: "action", run: () => ctx.run.open("status.html") });
  rows.push({ label: "Reload the display", type: "action", run: () => ctx.run.reload() });
  rows.push({ label: "Restore every setting", type: "action", run: () => ctx.run.reset() });
  return rows;
}

// The on-screen menu: what a TV remote is good for. Everything else (text boxes,
// home, callsign, pins, every option) is on the settings page at ctx.settingsUrl.
const QUICK_KEYS = new Set(["set", "mode", "zoom", "scroll", "displayMode"]);
function quickSchema(ctx) {
  const rows = [{ section: "All settings", id: "quick-url" }, { label: ctx.settingsUrl || "control.html", type: "info" }];
  const presets = Object.keys(ctx.presets || {});
  if (presets.length) {
    rows.push({ section: "Profiles", id: "quick-profiles" });
    for (const n of presets) rows.push({ label: "Use “" + n + "”", type: "action", run: () => ctx.run.applyPreset(n) });
  }
  rows.push({ section: "Map", id: "quick-map" });
  rows.push(...settingsSchema(ctx).filter((r) => r.key && QUICK_KEYS.has(r.key)));
  rows.push(...layerRows(ctx));
  rows.push({ section: "Display", id: "quick-display" }, { label: "Reload", type: "action", run: () => ctx.run.reload() });
  return rows;
}

function layerRows(ctx) {
  const MAN = ctx.MAN;
  const out = [];
  if (!MAN) return [{ section: "Layers" }, { label: "Layer engine not reachable yet", type: "action", run: () => ctx.run.refresh() }];
  const ORDER = ["Weather", "Satellite", "Wind", "Oceans", "Hazards", "Air", "Space & ham", "Orbits", "Infrastructure", "Map"];
  const layers = Object.values(MAN.layers).sort((a, b) => a.order - b.order || a.name.localeCompare(b.name));
  const groups = [...new Set([...ORDER, ...layers.map((l) => l.group)])];
  for (const g of groups) {
    const ls = layers.filter((l) => l.group === g);
    const combos = (MAN.combos || []).filter((c) => c.group === g);
    if (!ls.length && !combos.length) continue;
    out.push({ section: "Layers · " + g, id: "layers-" + g });
    for (const l of ls) {
      out.push({ label: l.name, type: "layer", id: l.id, def: Math.round(l.opacity * 100) });
      const on = (+ctx.S.layers[l.id] || 0) > 0;
      if (on && l.set_mode && l.sets) {
        const names = Object.keys(l.sets);
        if (l.set_mode === "one") out.push({ label: "  " + l.name + " · show", type: "set", id: l.id, options: names.map((n) => [n, l.sets[n].label || n]) });
        else for (const n of names) out.push({ label: "  " + (l.sets[n].label || n), type: "setmany", id: l.id, name: n });
      }
    }
    for (const c of combos) out.push({ label: c.name, type: "combo", members: c.members });
  }
  return out;
}

if (typeof module !== "undefined") module.exports = { DEFAULTS, settingsSchema, quickSchema };
