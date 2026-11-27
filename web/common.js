// Helpers shared by the display page (app.js, layers.js) and the settings page (control.js).
// Classic scripts share one global scope, so each helper is defined here once and nowhere else.
// Loaded before app.js (index.html), before control.js (control.html) and by tools/test_web_settings.js.
"use strict";

const $ = (id) => document.getElementById(id);
const clamp = (x, a, b) => Math.min(b, Math.max(a, x));
const clone = (o) => JSON.parse(JSON.stringify(o));

function mergeSettings(base, over) {
  const out = clone(base);
  for (const [k, v] of Object.entries(over || {})) {
    if (v && typeof v === "object" && !Array.isArray(v) && out[k] && typeof out[k] === "object" && !Array.isArray(out[k])) out[k] = mergeSettings(out[k], v);
    else out[k] = v;
  }
  return out;
}
function opacityOf(id) { return +S.layers[id] || 0; }            // percent, 0 = off
function layerDefault(id) { const l = MAN && MAN.layers[id]; return l ? Math.round(l.opacity * 100) : 80; }
