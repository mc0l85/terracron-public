// Drawing styles: every line, marker and piece of text the map draws takes its
// colour, width, size, opacity and line style from here. Settings live in
// S.styles[element][property]; anything unset uses the default below, and the
// defaults reproduce the built-in look. Shared by the map (app.js, sky.js,
// layers.js, live.js, anim.js) and the settings page (control.js).
"use strict";

const STYLE_HEX = /^#[0-9a-f]{6}$/i;

// property kinds
const PROP_META = {
  color:       { type: "color", label: "colour" },
  textColor:   { type: "color", label: "text colour" },
  fill:        { type: "color", label: "fill colour" },
  lineColor:   { type: "color", label: "line colour", optional: true, unset: "the layer's own colours" },
  labelColor:  { type: "color", label: "text colour", optional: true, unset: "the layer's own colours" },
  width:       { type: "range", label: "line width", min: 0, max: 12, step: 0.5, unit: "px" },
  size:        { type: "range", label: "size", min: 0, max: 40, step: 1, unit: "px" },
  textSize:    { type: "range", label: "text size", min: 0, max: 60, step: 1, unit: "px" },
  opacity:     { type: "range", label: "opacity", min: 0, max: 100, step: 5, unit: "%" },
  fillOpacity: { type: "range", label: "fill opacity", min: 0, max: 100, step: 5, unit: "%" },
  scale:       { type: "range", label: "size", min: 30, max: 300, step: 10, unit: "%" },
  widthScale:  { type: "range", label: "line width", min: 0, max: 400, step: 10, unit: "%" },
  textScale:   { type: "range", label: "text size", min: 0, max: 400, step: 10, unit: "%" },
  markerScale: { type: "range", label: "marker size", min: 0, max: 400, step: 10, unit: "%" },
  density:     { type: "range", label: "number of particles", min: 10, max: 300, step: 10, unit: "%" },
  minElev:     { type: "range", label: "circle size: visible above", min: 0, max: 45, step: 1, unit: "° elevation" },
  dash:        { type: "choice", label: "line style", options: [["solid", "Solid"], ["dashed", "Dashed"], ["short", "Short dashes"], ["dotted", "Dotted"]] },
  shape:       { type: "choice", label: "marker shape", options: [["square", "Square"], ["diamond", "Diamond"], ["circle", "Circle"], ["triangle", "Triangle"], ["star", "Star"]] },
  outline:     { type: "toggle", label: "dark outline behind text" },
  casing:      { type: "toggle", label: "dark edge" },
  shadow:      { type: "toggle", label: "drop shadow" },
  shadowColor: { type: "color", label: "shadow colour" },
  shadowBlur:  { type: "range", label: "shadow blur", min: 0, max: 40, step: 1, unit: "px" },
  shadowX:     { type: "range", label: "shadow offset right", min: -30, max: 30, step: 1, unit: "px" },
  shadowY:     { type: "range", label: "shadow offset down", min: -30, max: 30, step: 1, unit: "px" },
  shadowOpacity: { type: "range", label: "shadow opacity", min: 0, max: 100, step: 5, unit: "%" },
  fade:        { type: "toggle", label: "fade older paths" },
};
// dotted = [0, …]: round dots, spaced by drawTrack from the line width
const DASHES = { solid: [], dashed: [6, 5], short: [4, 4], dotted: [0, 1] };
// drop shadow properties; the clocks default to their soft black glow, the callsign to none
const SHADOW = (on, blur) => [["shadow", on], ["shadowColor", "#000000"], ["shadowBlur", blur], ["shadowX", 0], ["shadowY", 0], ["shadowOpacity", 100]];

// element definitions: [id, group, name, [[prop, default, {meta overrides}], ...]]
const STYLE_DEFS = [];
const SAT_STYLE = { iss: ["ISS", "#ffe066", 7, "square"], css: ["CSS (Tiangong)", "#ff8f6b", 7, "square"], hst: ["HST (Hubble)", "#9ad0ff", 5, "square"],
  fm: ["AMSAT FM", "#9bff9b", 5, "diamond"], linear: ["AMSAT linear", "#d9a6ff", 5, "diamond"] };
for (const [k, [name, col, size, shape]] of Object.entries(SAT_STYLE)) {
  STYLE_DEFS.push([`sat.${k}.marker`, "Satellites", name + " · marker", [["color", col], ["size", size], ["shape", shape]]]);
  // tracks get a dark edge by default: without it a thin line breaks up over light map colours
  STYLE_DEFS.push([`sat.${k}.trail`, "Satellites", name + " · track behind", [["color", col], ["width", 2], ["opacity", 75], ["dash", "solid"], ["casing", true]]]);
  STYLE_DEFS.push([`sat.${k}.future`, "Satellites", name + " · path ahead", [["color", col], ["width", 1.5], ["opacity", 45], ["dash", "dashed"], ["casing", true]]]);
  STYLE_DEFS.push([`sat.${k}.footprint`, "Satellites", name + " · footprint circle",
    [["color", col], ["width", 1.5], ["opacity", 60], ["dash", "short"], ["casing", false], ["fillOpacity", 0], ["minElev", 0]]]);
  STYLE_DEFS.push([`sat.${k}.label`, "Satellites", name + " · label", [["textColor", "#ffffff"], ["textSize", 12], ["outline", true]]]);
}
STYLE_DEFS.push(
  ["pin.marker", "Pins & callsign", "Pins · marker", [["scale", 100]]],
  ["pin.label", "Pins & callsign", "Pins · label", [["textColor", "#ffffff"], ["textSize", 13], ["outline", true]]],
  ["callsign", "Pins & callsign", "Callsign", [["outline", true], ...SHADOW(false, 8)]],
  ["sun", "Sun & moon", "Sun marker", [["color", "#ffd25a"], ["scale", 100]]],
  ["analemma", "Sun & moon", "Analemma", [["color", "#ffe68c"], ["size", 1.3, { label: "dot size", step: 0.1, max: 8 }], ["opacity", 80]]],
  ["moon.glyph", "Sun & moon", "Moon marker", [["scale", 100]]],
  ["ham.path", "Ham radio", "Spot paths", [["width", 1.3], ["opacity", 70], ["fade", true]]],
  ["ham.spot", "Ham radio", "Spot markers", [["size", 3, { label: "transmitter size" }], ["scale", 100, { label: "POTA/SOTA marker size" }]]],
  ["ham.label", "Ham radio", "POTA / SOTA labels", [["textColor", "#ffffff"], ["textSize", 10], ["outline", true]]],
  ["ham.bands", "Ham radio", "Band colours", [
    ["b160m", "#8b5cf6", { type: "color", label: "160 m" }], ["b80m", "#3b82f6", { type: "color", label: "80 m" }], ["b60m", "#06b6d4", { type: "color", label: "60 m" }],
    ["b40m", "#10b981", { type: "color", label: "40 m" }], ["b30m", "#84cc16", { type: "color", label: "30 m" }], ["b20m", "#eab308", { type: "color", label: "20 m" }],
    ["b17m", "#f97316", { type: "color", label: "17 m" }], ["b15m", "#ef4444", { type: "color", label: "15 m" }], ["b12m", "#ec4899", { type: "color", label: "12 m" }],
    ["b10m", "#d946ef", { type: "color", label: "10 m" }], ["b6m", "#f5f5f5", { type: "color", label: "6 m" }], ["b4m", "#cbd5e1", { type: "color", label: "4 m" }],
    ["b2m", "#94a3b8", { type: "color", label: "2 m" }], ["b70cm", "#64748b", { type: "color", label: "70 cm" }],
    ["b2200m", "#6b7280", { type: "color", label: "2200 m" }], ["b630m", "#78716c", { type: "color", label: "630 m" }],
    ["other", "#cccccc", { type: "color", label: "other bands" }]]],
  ["nws", "Weather alerts", "Alert areas", [["width", 2, { label: "outline width" }], ["fillOpacity", 33]]],
  ["nws.colors", "Weather alerts", "Alert colours by severity", [
    ["extreme", "#d000ff", { type: "color", label: "extreme" }], ["severe", "#ff2d2d", { type: "color", label: "severe" }],
    ["moderate", "#ff9a1f", { type: "color", label: "moderate" }], ["minor", "#ffe14d", { type: "color", label: "minor" }],
    ["unknown", "#9ca3af", { type: "color", label: "unknown" }]]],
  ["anim.wind", "Animations", "Wind particles", [["color", "#ffffff"], ["width", 0.9], ["opacity", 85], ["density", 100]]],
  ["anim.currents", "Animations", "Ocean current particles", [["color", "#8ce6ff"], ["width", 0.9], ["opacity", 90], ["density", 100]]],
  ["anim.lightning", "Animations", "Lightning", [["color", "#fff3a0", { label: "flash colour" }], ["size", 11, { label: "flash size" }],
    ["fill", "#ffe98a", { label: "strike dot colour" }]]],
  ["anim.ripples", "Animations", "Earthquake ripples", [["color", "#ff4632", { label: "M6+ colour" }], ["fill", "#ffbe46", { label: "M4–6 colour" }],
    ["width", 2.2], ["scale", 100]]],
  ["clock.local", "Clocks & time band", "Local clock", [["textColor", "#ffffff"], ["scale", 100], ...SHADOW(true, 6)]],
  ["clock.utc", "Clocks & time band", "UTC clock", [["textColor", "#d9ccb7"], ["scale", 100], ...SHADOW(true, 6)]],
  ["clock.date", "Clocks & time band", "Local date", [["textColor", "#ffffff"], ["scale", 100], ...SHADOW(true, 6)]],
  ["clock.utcdate", "Clocks & time band", "UTC date", [["textColor", "#d9ccb7"], ["scale", 100], ...SHADOW(true, 6)]],
  // the zone highlight takes the matching clock's colour (app.js drawHeader)
  ["header", "Clocks & time band", "Time band", [["textColor", "#e9eef5", { label: "hour colour" }], ["color", "#8fa3ba", { label: "zone letter colour" }],
    ["scale", 100, { label: "text size" }]]],
  ["legends", "Clocks & time band", "Legends and panels", [["scale", 100]]],
  ["banners", "Clocks & time band", "Alert banners", [["scale", 100]]],
  // the credits stay on screen (the map data's licences ask for it) but default to tiny
  ["credit", "Clocks & time band", "Data credits line", [["textColor", "#b9c3cf"], ["scale", 30, { min: 10 }]]],
);
const STYLE_INDEX = {};
for (const [id, group, name, props] of STYLE_DEFS) {
  const defs = {}, meta = {};
  for (const [p, d, over] of props) { defs[p] = d; meta[p] = { ...PROP_META[p] || {}, ...(over || {}) }; }
  STYLE_INDEX[id] = { id, group, name, props: props.map((x) => x[0]), defs, meta };
}
// Engine-drawn layers (lines, markers, labels from the layer data) get per-layer
// overrides; their ids are "layer.<catalog id>".
const LAYER_STYLE_PROPS = [["widthScale", 100], ["lineColor", null], ["markerScale", 100], ["textScale", 100], ["labelColor", null]];
function styleDef(id) {
  if (STYLE_INDEX[id]) return STYLE_INDEX[id];
  if (id.startsWith("layer.")) {
    const defs = {}, meta = {};
    for (const [p, d] of LAYER_STYLE_PROPS) { defs[p] = d; meta[p] = { ...PROP_META[p] }; }
    return (STYLE_INDEX[id] = { id, group: "Layer lines & labels", name: id, props: LAYER_STYLE_PROPS.map((x) => x[0]), defs, meta });
  }
  return null;
}

// the value to draw with: the setting if it is valid, else the default
function sty(id, prop) {
  const d = styleDef(id);
  if (!d) return undefined;
  const def = d.defs[prop], m = d.meta[prop] || {};
  const v = typeof S !== "undefined" && S && S.styles && S.styles[id] ? S.styles[id][prop] : undefined;
  if (v === undefined || v === null || v === "") return def;
  if (m.type === "color") return STYLE_HEX.test(v) ? v : def;
  if (m.type === "range") return isFinite(+v) ? Math.min(m.max, Math.max(m.min, +v)) : def;
  if (m.type === "choice") return m.options.some((o) => o[0] === v) ? v : def;
  if (m.type === "toggle") return !!v;
  return def;
}
function styDash(id) { return DASHES[sty(id, "dash")] || []; }
function styShadowCSS(id) {                    // CSS text-shadow from an element's shadow settings
  if (!sty(id, "shadow")) return "none";
  const c = styA(id, "shadowColor", "shadowOpacity"), x = sty(id, "shadowX"), y = sty(id, "shadowY"), b = sty(id, "shadowBlur");
  return `${x}px ${y}px ${b}px ${c}, ${x}px ${y}px ${Math.max(1, b / 3)}px ${c}`;
}
function styShadowCanvas(c, id, k) {           // same on a canvas context (k = drawing scale); call c.save() first
  if (!sty(id, "shadow")) return;
  c.shadowColor = styA(id, "shadowColor", "shadowOpacity"); c.shadowBlur = sty(id, "shadowBlur") * k;
  c.shadowOffsetX = sty(id, "shadowX") * k; c.shadowOffsetY = sty(id, "shadowY") * k;
}
function styA(id, prop, alphaProp) {            // colour with the element's opacity, "rgba(...)"
  return tint(sty(id, prop), 0, alphaProp ? sty(id, alphaProp) / 100 : 1);
}
function tint(h, f, a) {                          // "#rrggbb" moved fraction f toward white, with alpha a
  const rgb = [1, 3, 5].map((i) => parseInt(h.slice(i, i + 2), 16));
  return `rgba(${rgb.map((v) => Math.round(v + (255 - v) * f)).join(",")},${a})`;
}

// settings-page rows: one per element property
function styleRows(layerIds) {
  const rows = [];
  for (const d of Object.values(STYLE_INDEX)) {
    if (d.id.startsWith("layer.")) continue;
    for (const p of d.props) rows.push({ type: "style", el: d.id, prop: p, group: d.group, label: d.name + " · " + d.meta[p].label, meta: d.meta[p], def: d.defs[p] });
  }
  for (const [id, name] of layerIds || []) {
    const d = styleDef("layer." + id);
    for (const p of d.props) rows.push({ type: "style", el: d.id, prop: p, group: d.group, label: name + " · " + d.meta[p].label, meta: d.meta[p], def: d.defs[p] });
  }
  return rows;
}

if (typeof module !== "undefined") module.exports = { STYLE_DEFS, STYLE_INDEX, PROP_META, sty, styleRows };
