// TerraCron — web map client core: settings, time, view/zoom, WebGL base map
// (day/night, city lights, moon terminator), time-zone header, clocks, render
// loop and boot. Layers: layers.js · animations: anim.js · sun/moon/orbits/pins:
// sky.js · live bus + server settings: live.js · on-screen menu: menu.js.
// Projection: Web Mercator, 3600x2066,
// lon 180W..180E, Mercator v 0.177..0.751.
"use strict";

const V_TOP = 0.177, V_SPAN = 0.574, GRID_W = 3600, GRID_H = 2066;
const DEG = Math.PI / 180;
const STORE_KEY = "terracron.settings.v1";
const MANIFEST_EVERY_MS = 60000;

const mod = (a, n) => ((a % n) + n) % n;

function lsGet(k) { try { return localStorage.getItem(k); } catch (e) { return null; } }
function lsSet(k, v) { try { localStorage.setItem(k, v); } catch (e) { /* storage unavailable */ } }

// ---------- settings ----------
let SETS = null, MAN = null, SITE = {}, PRESETS = {};
let S = clone(DEFAULTS);
const PARAMS = new URLSearchParams(location.search);
const DISPLAY = ((PARAMS.get("display") || lsGet("terracron.display") || "main").toLowerCase().replace(/[^a-z0-9-]/g, "").slice(0, 32)) || "main";

function loadLocalSettings() {
  try { S = mergeSettings(DEFAULTS, canonSettings(JSON.parse(lsGet(STORE_KEY) || "{}"))); } catch (e) { S = clone(DEFAULTS); }
  try { SITE = JSON.parse(lsGet("terracron.site") || "{}"); } catch (e) { SITE = {}; }
}
// One-off URL parameters (?time=, ?zoom=, ?layers= ...) change what this page shows and
// nothing else. S is the effective settings; URL_OVR remembers, per key, the override and
// the saved value underneath it. Every save (this browser's storage and the server's copy
// for the display) goes through persistable(), which puts the saved values back, so a
// screenshot link or a kiosk preset never rewrites the display's real settings. Once a key
// no longer holds the override (a menu edit, profile rotation, a server push) it is a real
// change and is saved as such.
let URL_OVR = {};
const copyOf = (v) => (v === undefined ? v : clone(v));
function overrideSetting(k, v) {
  if (!(k in URL_OVR)) URL_OVR[k] = { base: copyOf(S[k]) };
  URL_OVR[k].over = copyOf(v);
  S[k] = v;
}
function persistable() {
  const out = clone(S);
  for (const [k, o] of Object.entries(URL_OVR)) {
    if (JSON.stringify(S[k]) !== JSON.stringify(o.over)) delete URL_OVR[k];
    else if (o.base === undefined) delete out[k];
    else out[k] = copyOf(o.base);
  }
  return out;
}
let saveTimer = null;
function saveSettings() {
  lsSet(STORE_KEY, JSON.stringify(persistable()));
  clearTimeout(saveTimer);
  saveTimer = setTimeout(() => { if (typeof serverSaveSettings === "function") serverSaveSettings(persistable()); }, 400);
}
// The last settings document the server gave this page (merged with DEFAULTS, as S is built), for
// applySettings to tell which keys a push really changed. Set at boot after serverLoad (the local
// settings when no server answered) and on every server push.
let lastServerDoc = null;
function applySettings(next, fromServer) {      // whole-document replace (server push or reset)
  const prevMode = S.timeMode, prevManual = S.manualTime;
  // "Reload the display" on the settings page bumps reloadNonce
  if (fromServer && next && next.reloadNonce && next.reloadNonce !== S.reloadNonce) { reloadPage(); return; }
  const doc = mergeSettings(DEFAULTS, canonSettings(next)), prev = lastServerDoc, ovr = URL_OVR, was = S;
  S = doc; URL_OVR = {};                         // a reset drops every one-off override
  // A push (the event stream re-sends the document on every reconnect) keeps an override whose key the
  // server left as it was in its previous document; a key the server changed is a real change and wins.
  if (fromServer) {
    lastServerDoc = clone(doc);
    for (const [k, o] of Object.entries(ovr)) {
      if (!prev || JSON.stringify(prev[k]) !== JSON.stringify(doc[k]) || JSON.stringify(was[k]) !== JSON.stringify(o.over)) continue;   // (the last: an edit already replaced it)
      URL_OVR[k] = { base: copyOf(doc[k]), over: copyOf(o.over) };
      S[k] = copyOf(o.over);
    }
  }
  if (S.timeMode !== prevMode || S.manualTime !== prevManual) resetClock();
  if (!fromServer) saveSettings(); else lsSet(STORE_KEY, JSON.stringify(persistable()));
  settingsChanged();
}

// ---------- clock (live / manual / fast forward) ----------
let clockBase = { real: Date.now(), sim: Date.now() };
// "2026-12-21T12:00" means 12:00 on the wall clock of the site's zone (the browser's when none is
// set); a string that names its own offset (Z, +01:00) is taken as written. NaN when unparsable.
function parseSiteTime(str) {
  const m = /^(\d{4})-(\d\d)-(\d\d)[T ](\d\d):(\d\d)(?::(\d\d))?$/.exec(String(str).trim());
  const z = localTZ();
  if (!m || !z) return Date.parse(str);
  const want = Date.UTC(+m[1], +m[2] - 1, +m[3], +m[4], +m[5], +(m[6] || 0));
  const f = new Intl.DateTimeFormat("en-US", { timeZone: z, hourCycle: "h23", year: "numeric", month: "numeric", day: "numeric", hour: "numeric", minute: "numeric", second: "numeric" });
  const wall = (t) => { const p = {}; for (const x of f.formatToParts(new Date(t))) p[x.type] = +x.value; return Date.UTC(p.year, p.month - 1, p.day, p.hour % 24, p.minute, p.second); };
  let t = want - (wall(want) - want);            // first guess with the offset at the naive instant
  t = want - (wall(t) - t);                      // again with the offset at the guess (DST edges)
  return t;
}
function resetClock() {
  const t = S.timeMode === "manual" && S.manualTime ? parseSiteTime(S.manualTime) : Date.now();
  clockBase = { real: Date.now(), sim: isNaN(t) ? Date.now() : t };
}
function now() {
  if (S.timeMode === "manual") return new Date(clockBase.sim + (Date.now() - clockBase.real));
  if (S.timeMode === "fast") return new Date(clockBase.sim + (Date.now() - clockBase.real) * S.fastHours * 3600);
  return new Date();
}

// ---------- view (world or a zoom region), in world-Mercator units ----------
// u: 0..1 = lon -180..180, v: 0..1 = Mercator 85N..85S.
const view = { u0: 0, du: 1, v0: V_TOP, dv: V_SPAN, zoom: null, classic: false };
function homeLon() { return SITE.home && isFinite(SITE.home.lon) ? +SITE.home.lon : null; }
// Map motion: "classic" scrolls the world map so
// local noon stays at the centre of the screen and the night side stands still,
// moving with mean solar time (UTC day fraction + 0.5); "fixed"
// holds the map at a chosen centre (or home) and the night side moves across it.
// Centre-on-home and zoomed maps are always fixed.
function scrollClassic() { return isMech() || (S.scroll !== "fixed" && !S.centerHome && !layerOn(LID.centerOnHome)); }   // Mechanical mode is a belt: it always scrolls
function meanNoonLon(t) {
  const f = (t.getUTCHours() * 3600 + t.getUTCMinutes() * 60 + t.getUTCSeconds() + t.getUTCMilliseconds() / 1000) / 86400;
  return 180 - 360 * f;
}
function computeView() {
  const z = S.zoom !== "world" && SETS && (SETS.zooms || []).find((x) => x.id === S.zoom);
  if (z) {
    Object.assign(view, { u0: z.extent[0], du: z.extent[1], v0: z.extent[2], dv: z.extent[3], zoom: z, classic: false });
  } else {
    const classic = scrollClassic();
    let center = S.center;
    if (classic) center = isMech() ? mechCenterLon(now()) : meanNoonLon(now());
    else if ((S.centerHome || layerOn(LID.centerOnHome)) && homeLon() !== null) center = homeLon();
    Object.assign(view, { u0: mod(center / 360, 1), du: 1, v0: V_TOP, dv: V_SPAN, zoom: null, classic });
  }
  fillWidth();
}
// Fill the screen's width: the map's own window (75N..66.6S for the world) is
// 1.74:1, a 16:9 screen below the time band is ~1.87:1, so fitting by height
// left black bands at the sides. Trim the window's top and bottom evenly until
// its aspect matches the area under the band (at 1080p ~4 deg each end);
// the projection is untouched. A screen taller than the window keeps the fit.
function fillWidth() {
  const vw = window.innerWidth, vh = window.innerHeight;
  let avail = vw / Math.max(1, vh - headerPx(vh));
  if (isMech()) { const g = mechBox(vw, vh); avail = Math.min(g.rectW / Math.max(1, g.rectH), MECH_ASPECT); }
  const dv = view.du / avail;
  if (dv < view.dv) { view.v0 += (view.dv - dv) / 2; view.dv = dv; }
}
function lonToU(lon) { return (lon + 180) / 360; }
function mercV(latRad) { return 0.5 - Math.log(Math.tan(Math.PI / 4 + clamp(latRad, -1.4844, 1.4844) / 2)) / (2 * Math.PI); }
function lonToX(lonDeg) {
  const off = mod(lonToU(lonDeg) - view.u0, 1);
  const xf = (off / view.du) * layout.mapW;
  return layout.mapX + (isMech() && layout.mech ? rollX(xf) : xf);      // Mechanical mode: the film curves away over a roller at each end
}
function latToY(latRad) { return layout.mapY + ((mercV(latRad) - view.v0) / view.dv) * layout.mapH; }
// fixed stroke widths (marker edges, label outlines, separators) are tuned on a 1080-line screen: thicker on a taller one, never thinner
function strokeW(w) { return w * Math.max(1, layout.vh / 1080); }
function worldPx() { return layout.mapW / view.du; }            // screen px per 360° of longitude
function gridScale() { return worldPx() / GRID_W; }             // screen px per engine map-grid px

// ---------- WebGL ----------
const VS = `#version 300 es
in vec2 aPos; out vec2 vUv;
void main() { vUv = vec2(aPos.x * 0.5 + 0.5, 0.5 - aPos.y * 0.5); gl_Position = vec4(aPos, 0.0, 1.0); }`;
const COMMON = `
uniform vec4 uView;            // u0, du, v0, dv
uniform vec2 uSun;             // sub-solar lat, lon (rad)
uniform vec2 uTw;              // twilight smoothstep edges on cos(zenith)
uniform vec2 uBand;            // twilight bands: mode (0 smooth fade, 1 civil, 2 nautical, 3 astronomical, 4 all), edge half-width on cos(zenith)
uniform float uDark;
uniform vec2 uRoll;            // Mechanical mode: the film wraps over a roller at each end: (width of the curved zone, roller radius) as fractions of the map width; 0 = flat
uniform float uPen;            // Mechanical mode: half-width (px) of the plate's penumbra; 0 = the usual twilight
const float PI = 3.14159265358979;
float rollU(float x) {          // screen x -> where along the film that is (the film is foreshortened where it curves away)
  if (uRoll.x <= 0.0) return x;
  if (x < uRoll.x) return uRoll.x - uRoll.y * asin(clamp((uRoll.x - x) / uRoll.y, 0.0, 1.0));
  if (x > 1.0 - uRoll.x) return 1.0 - uRoll.x + uRoll.y * asin(clamp((x - 1.0 + uRoll.x) / uRoll.y, 0.0, 1.0));
  return x;
}
vec2 worldUV(vec2 st) { return vec2(uView.x + rollU(st.x) * uView.y, uView.z + st.y * uView.w); }
float latOf(float v) { return atan(sinh(PI * (1.0 - 2.0 * v))); }
float bandEdge(float cz, float at) { return smoothstep(at - uBand.y, at + uBand.y, cz); }
float dayOf(vec2 uv) {
  float lat = latOf(uv.y), lon = (fract(uv.x) * 2.0 - 1.0) * PI;
  float cz = sin(lat) * sin(uSun.x) + cos(lat) * cos(uSun.x) * cos(lon - uSun.y);
  if (uPen > 0.0) {            // the shadow of a plate a short way behind the film: one soft edge of constant pixel width, and a slightly harder core (thickness)
    float w = max(uPen * fwidth(cz), 1e-4);
    return mix(smoothstep(-w, w, cz), smoothstep(-0.38 * w, 0.38 * w, cz - 0.1 * w), 0.35);
  }
  if (uBand.x < 0.5) return smoothstep(uTw.x, uTw.y, cz);
  // cos(zenith) = sin(sun altitude): sunset -0.833 deg (top of the sun on the horizon), then -6, -12, -18 deg
  float rise = bandEdge(cz, -0.014538);
  if (uBand.x > 3.5) return 0.3 * rise + 0.25 * bandEdge(cz, -0.104528) + 0.25 * bandEdge(cz, -0.207912) + 0.2 * bandEdge(cz, -0.309017);
  return 0.5 * rise + 0.5 * bandEdge(cz, uBand.x < 1.5 ? -0.104528 : uBand.x < 2.5 ? -0.207912 : -0.309017);
}
// the sRGB transfer function (IEC 61966-2-1) and its inverse; srgbToLinear / linearToSrgb below are the same in JS
vec3 toLin(vec3 c) { return mix(c / 12.92, pow((c + 0.055) / 1.055, vec3(2.4)), step(0.04045, c)); }
vec3 toSrgb(vec3 c) { c = max(c, 0.0); return mix(c * 12.92, 1.055 * pow(c, vec3(1.0 / 2.4)) - 0.055, step(0.0031308, c)); }
vec2 gridUV(vec2 uv) { return vec2(uv.x, (uv.y - ${V_TOP}) / ${V_SPAN}); }`;
const FS = `#version 300 es
precision highp float;
in vec2 vUv; out vec4 outColor;
uniform sampler2D uBase, uLights, uIdl, uOld;
uniform float uFade;           // base map cross-fade: 0 = only the outgoing map (uOld), 1 = only the new one (uBase); 1 when no fade runs
uniform vec4 uOldExt;          // extent of the outgoing map in world units (a zoom change swaps extents too)
uniform float uOldWrap;        // 1 = the outgoing map is a world map (wraps in longitude); 0 = a region map, absent outside its extent
uniform float uIdlOn;          // 1 = draw the date line white on the night side (uIdl: its white copy)
uniform vec4 uBaseExt;         // extent of the base texture in world units (u0, du, v0, dv)
uniform float uLightsOp;
uniform float uLightsGamma;    // city lights' fade-in with darkness: (1 - day)^gamma; 2.2 gentle, 1.0 classic (S.lightsCurve)
uniform float uLightsBase;     // 1 = the lights texture covers the base texture's extent (Mechanical mode's pinpricks on a zoomed map), not the whole grid
uniform vec3 uMoon;            // lat, lon (rad), enabled
uniform vec4 uMoonStyle;       // opacity, fuzz, fill, -
uniform vec3 uMoonColor;
uniform float uMech;           // 1 = Mechanical mode: backlit film (warm lamp day side, flat dim night side)
uniform float uGrey;           // 1 = twilight colour (S.greyline "color"): a cool night side and a warm band at the greyline; 0 = neutral (and in Mechanical mode)
uniform float uLinear;         // 1 = S.blend "linear": darkening, greyline and lights work on linear light (decoded base, encoded back before the marks and the dither); 0 = classic (and in Mechanical mode)
${COMMON}
float luma(vec3 c) { return dot(c, vec3(0.299, 0.587, 0.114)); }
float czOf(vec2 uv) {           // cos(solar zenith) at a world uv (= sin of the sun's altitude); dayOf turns the same value into the day weight
  float lat = latOf(uv.y), lon = (fract(uv.x) * 2.0 - 1.0) * PI;
  return sin(lat) * sin(uSun.x) + cos(lat) * cos(uSun.x) * cos(lon - uSun.y);
}
float hash21(vec2 p) { return fract(sin(dot(p, vec2(12.9898, 78.233))) * 43758.5453); }   // per-pixel noise in 0..1: Mechanical grain, output dither
void main() {
  vec2 uv = worldUV(vUv);
  vec2 buv = vec2((uv.x - uBaseExt.x) / uBaseExt.y, (uv.y - uBaseExt.z) / uBaseExt.w);
  vec3 base = textureGrad(uBase, buv, dFdx(buv), dFdy(buv)).rgb;
  if (uFade < 1.0) {           // a base map change: the outgoing map fades into the new one (where the old one has no picture, the new one shows at once)
    vec2 obuv = vec2((uv.x - uOldExt.x) / uOldExt.y, (uv.y - uOldExt.z) / uOldExt.w);
    float oin = step(0.0, obuv.y) * step(obuv.y, 1.0) * (uOldWrap > 0.5 ? 1.0 : step(0.0, obuv.x) * step(obuv.x, 1.0));
    base = mix(textureGrad(uOld, obuv, dFdx(obuv), dFdy(obuv)).rgb, base, mix(1.0, uFade, oin));
  }
  float day = dayOf(uv);
  vec3 dn = base * (1.0 - uDark);
  // twilight colour: the darkened night side a little desaturated (25% toward its luminance) and cooled; the mix below weights it by (1 - day)
  if (uGrey > 0.5 && uMech < 0.5) dn = mix(dn, vec3(luma(dn)), 0.25) * vec3(0.86, 0.93, 1.08);
  if (uLinear > 0.5) { base = toLin(base); dn = toLin(dn); }   // uLinear: the night colour above is computed on code values (where S.dark and the tint were chosen), so it is the same in both modes; only the fade to day and the lights work on light
  vec3 col = mix(dn, base, day);
  // ... and a warm band just on the night side of the horizon (Gaussian in cos(zenith) at -0.03, sigma 0.045), scaled by the map's own brightness so it tints rather than paints a stripe
  if (uGrey > 0.5 && uMech < 0.5) {            // greyline: recolour (not brighten) a band that follows the Terminator line setting; violet on its night side, amber on its day side
    if (uLinear > 0.5) col = toSrgb(col);        // uLinear: the greyline is a colour grade, not light: always applied on code values (decoded again after the block)
    float gc = mix(uTw.x, uTw.y, 0.625), gs = 0.375 * (uTw.y - uTw.x), gz = czOf(uv);
    float gw = exp(-0.5 * pow((gz - gc) / gs, 2.0)), gt = smoothstep(gc - gs, gc + gs, gz);
    vec3 gg = (0.06 + luma(col)) * mix(vec3(1.15, 0.55, 0.95), vec3(1.55, 0.95, 0.45), gt);
    col = mix(col, gg, 0.45 * gw); }
  if (uLinear > 0.5 && uGrey > 0.5) col = toLin(col);
  if (uMech > 0.5) {           // backlit film: a warm lamp behind the day side, brighter toward the centre; the night side has no light behind it (dim, flat, untinted)
    float lamp = 1.0 + 0.16 * (1.0 - clamp(length((vUv - 0.5) * vec2(1.0, 0.9)) * 1.5, 0.0, 1.0));
    vec3 nb = base * (1.0 - uDark) * 0.92;
    nb = mix(vec3(dot(nb, vec3(0.299, 0.587, 0.114))), nb, 0.8);       // flat: no colour cast of its own
    col = mix(nb, base * vec3(1.05, 0.995, 0.88) * lamp, day);
    col *= 1.0 - 0.035 * (1.0 - day) * smoothstep(0.640, 0.644, vUv.y);      // a barely-there straight edge, as if a plate ended behind the film
    col *= 0.985 + 0.03 * hash21(gl_FragCoord.xy);   // light, static grain
  }
  // where the film lies on a drum there is no lamp behind it: the picture is dimmer there and the pinpricks are out
  float onRoll = uRoll.x > 0.0 ? 1.0 - smoothstep(uRoll.x * 0.8, uRoll.x * 1.05, min(vUv.x, 1.0 - vUv.x)) : 0.0;
  if (uMech > 0.5) col *= 1.0 - 0.42 * onRoll;
  vec2 g = gridUV(uv);
  vec2 lg = uLightsBase > 0.5 ? buv : g;
  vec4 L = textureGrad(uLights, lg, dFdx(lg), dFdy(lg));
  if (uLinear > 0.5) L.rgb = toLin(L.rgb);
  if (uMech > 0.5) col = mix(col, L.rgb, L.a * uLightsOp * (1.0 - day) * (1.0 - onRoll));
  else {                       // the lights emit: they add light to the night side (a dark sea stays dark around a lit coast) and soft-clip, never past 1.0
    vec3 add = L.rgb * L.a * uLightsOp * 1.65 * pow(max(1.0 - day, 0.0), uLightsGamma);
    if (uLinear > 0.5) add *= 1.1 / 1.65;        // uLinear gain 1.1: fitted so the same share of pixels reads bright as with 1.65 on code values
    col = col + (1.0 - col) * (1.0 - exp(-add));
  }
  if (uLinear > 0.5) col = toSrgb(col);          // back to sRGB: the date line and moon marks below keep their classic colours and blend
  if (uIdlOn > 0.5) col = mix(col, vec3(0.70, 0.74, 0.80), 0.85 * textureGrad(uIdl, buv, dFdx(buv), dFdy(buv)).a * (1.0 - day));   // soft blue-grey, not pure white
  if (uMoon.z > 0.5) {
    float lat = latOf(uv.y), lon = (fract(uv.x) * 2.0 - 1.0) * PI;
    float mz = sin(lat) * sin(uMoon.x) + cos(lat) * cos(uMoon.x) * cos(lon - uMoon.y);
    float w = 0.004 + uMoonStyle.y * 0.12;
    float edge = 1.0 - smoothstep(0.0, w, abs(mz));
    float up = smoothstep(-w, w, mz) * uMoonStyle.z * 0.35;
    col = mix(col, uMoonColor, clamp(max(edge, up) * uMoonStyle.x, 0.0, 1.0));
  }
  // dither: +-0.5/255 of noise, so the long smooth night gradients do not band on an 8-bit buffer (Mechanical mode has its own grain)
  if (uMech < 0.5) col += (hash21(gl_FragCoord.xy) - 0.5) / 255.0;
  outColor = vec4(col, 1.0);
}`;
// Data layers / overlays: premultiplied RGBA in the map grid.
const OFS = `#version 300 es
precision highp float;
in vec2 vUv; out vec4 outColor;
uniform sampler2D uTex;
uniform float uOpacity, uShade;
uniform float uLinear;          // 1 = S.blend "linear" (as in the map shader)
${COMMON}
void main() {
  vec2 uv = worldUV(vUv);
  vec2 g = gridUV(uv);
  if (g.y < 0.0 || g.y > 1.0) { outColor = vec4(0.0); return; }
  vec4 c = textureGrad(uTex, g, dFdx(g), dFdy(g));
  if (uShade > 0.5 && uLinear < 0.5) c.rgb *= mix(1.0 - uDark, 1.0, dayOf(uv));
  // linear light: the map fades night to day as light, so an "under" layer does the same with its own colour (c is premultiplied: divide, shade, multiply back); a plain factor would leave it up to 17/255 darker than the map in the twilight band
  if (uShade > 0.5 && uLinear > 0.5) { vec3 s = min(c.rgb / max(c.a, 1e-6), 1.0); c.rgb = toSrgb(mix(toLin(s * (1.0 - uDark)), toLin(s), dayOf(uv))) * c.a; }
  outColor = c * uOpacity;
}`;

// The data-credits line sits between the base map and the layers (clouds and data may
// cover it, the map never does): the #credit div keeps its text, style and place but is
// hidden, and drawn into the map canvas from a texture.
const CVS = `#version 300 es
in vec2 aPos; out vec2 vUv;
uniform vec4 uRect;            // left, bottom, right, top in clip space
void main() { vUv = vec2(aPos.x * 0.5 + 0.5, 0.5 - aPos.y * 0.5); gl_Position = vec4(mix(uRect.xy, uRect.zw, aPos * 0.5 + 0.5), 0.0, 1.0); }`;
const CFS = `#version 300 es
precision highp float;
in vec2 vUv; out vec4 outColor;
uniform sampler2D uTex;
void main() { outColor = texture(uTex, vUv); }`;

const canvas = $("map"), overlay = $("overlay");
const gl = canvas.getContext("webgl2", { antialias: false, preserveDrawingBuffer: true });
let prog, oprog, cprog, uni = {}, ouni = {}, cuni = {};
const layout = { vw: 0, vh: 0, dpr: 1, header: 0, mapX: 0, mapY: 0, mapW: 0, mapH: 0 };

function fail(msg) { const e = $("error"); e.textContent = msg; e.hidden = false; }
function compile(type, src) {
  const s = gl.createShader(type); gl.shaderSource(s, src); gl.compileShader(s);
  if (!gl.getShaderParameter(s, gl.COMPILE_STATUS)) throw new Error(gl.getShaderInfoLog(s));
  return s;
}
function link(fs, names, vs = VS) {
  const p = gl.createProgram();
  gl.attachShader(p, compile(gl.VERTEX_SHADER, vs));
  gl.attachShader(p, compile(gl.FRAGMENT_SHADER, fs));
  gl.bindAttribLocation(p, 0, "aPos");
  gl.linkProgram(p);
  if (!gl.getProgramParameter(p, gl.LINK_STATUS)) throw new Error(gl.getProgramInfoLog(p));
  const u = {};
  for (const n of names) u[n] = gl.getUniformLocation(p, n);
  return [p, u];
}
const COMMON_U = ["uView", "uSun", "uTw", "uBand", "uDark", "uPen", "uRoll"];
function initGL() {
  if (!gl) { fail("WebGL2 is not available in this browser."); return false; }
  [prog, uni] = link(FS, [...COMMON_U, "uBase", "uLights", "uIdl", "uIdlOn", "uBaseExt", "uLightsOp", "uLightsGamma", "uLightsBase", "uMoon", "uMoonStyle", "uMoonColor", "uMech", "uGrey", "uOld", "uFade", "uOldExt", "uOldWrap", "uLinear"]);
  [oprog, ouni] = link(OFS, [...COMMON_U, "uTex", "uOpacity", "uShade", "uLinear"]);
  [cprog, cuni] = link(CFS, ["uTex", "uRect"], CVS);
  const buf = gl.createBuffer(); gl.bindBuffer(gl.ARRAY_BUFFER, buf);
  gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 1, -1, -1, 1, 1, 1]), gl.STATIC_DRAW);
  gl.enableVertexAttribArray(0); gl.vertexAttribPointer(0, 2, gl.FLOAT, false, 0, 0);
  gl.useProgram(prog); gl.uniform1i(uni.uBase, 0); gl.uniform1i(uni.uLights, 1); gl.uniform1i(uni.uIdl, 2); gl.uniform1i(uni.uOld, 3);
  gl.useProgram(oprog); gl.uniform1i(ouni.uTex, 0);
  gl.useProgram(cprog); gl.uniform1i(cuni.uTex, 0);
  return true;
}
const IMG_CACHE = new Map();      // url -> Promise<Image> (base-map parts are reused on every toggle)
function loadImage(url) {
  if (!IMG_CACHE.has(url)) {
    IMG_CACHE.set(url, new Promise((resolve, reject) => {
      const img = new Image();
      img.onload = () => resolve(img);
      img.onerror = () => { IMG_CACHE.delete(url); reject(new Error("could not load " + url)); };
      img.src = url;
    }));
  }
  return IMG_CACHE.get(url);
}
function textureFrom(src, premultiply = false, wrapX = true) {
  const t = gl.createTexture(); gl.bindTexture(gl.TEXTURE_2D, t);
  gl.pixelStorei(gl.UNPACK_PREMULTIPLY_ALPHA_WEBGL, premultiply);
  gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, src);
  gl.generateMipmap(gl.TEXTURE_2D);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR_MIPMAP_LINEAR);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, wrapX ? gl.REPEAT : gl.CLAMP_TO_EDGE);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
  return t;
}
async function loadTexture(url, premultiply = false, wrapX = true) {
  return textureFrom(url instanceof HTMLCanvasElement ? url : await loadImage(url), premultiply, wrapX);
}
// A base map made of parts (tools/open_basemap.py): the first part is the relief,
// the rest are drawn over it in order ("multiply" parts blend with it), skipping
// the parts turned off for this map in S.baseParts["<set>/<mode>"].
function partsOn(setId, modeId, parts) {
  const off = (S.baseParts || {})[setId + "/" + modeId] || {};
  return parts.filter((p, i) => i === 0 || off[p.id] !== false);
}
async function composeParts(parts) {
  const imgs = await Promise.all(parts.map((p) => loadImage(p.url)));
  const cv = document.createElement("canvas");
  cv.width = imgs[0].naturalWidth; cv.height = imgs[0].naturalHeight;
  const c = cv.getContext("2d");
  imgs.forEach((im, i) => { c.globalCompositeOperation = parts[i].blend === "multiply" ? "multiply" : "source-over"; c.drawImage(im, 0, 0); });
  return cv;
}

// The International Date Line part, recoloured white: only its shape (alpha) is kept. The
// shader draws it over the night shading, weighted by how dark each pixel is, so the line
// is white in the dark and stays black in daylight, and follows the terminator on every frame.
async function whiteCopy(url) {
  const im = await loadImage(url);
  const cv = document.createElement("canvas");
  cv.width = im.naturalWidth; cv.height = im.naturalHeight;
  const c = cv.getContext("2d");
  c.drawImage(im, 0, 0);
  c.globalCompositeOperation = "source-in"; c.fillStyle = "#fff"; c.fillRect(0, 0, cv.width, cv.height);
  return cv;
}
let texIdl = null, texNone = null;
// base map texture: world art, or the region's own map when zoomed
let texBase = null, texLights = null, texKey = "", baseExt = [0, 1, V_TOP, V_SPAN], lightsBase = false, baseUrl = "", baseWorld = true;
// A change of base map (style, zoom, autocycle) cross-fades: the outgoing texture stays bound (unit 3) and the map
// shader mixes it into the new one over BASE_FADE_MS, eased in and out; it is released when the fade ends. Not on
// first load, not with prefers-reduced-motion. A second change during a fade starts again from the same outgoing
// texture (the half-shown one is dropped): a jump back to the old map, never a blank frame.
const BASE_FADE_MS = 1200;
let baseFade = null;              // { tex, ext, wrap, t0 } while a fade runs
const baseReducedMotion = () => !!(window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches);
const fading = () => baseFade !== null;
function baseFadeMix() {          // eased 0..1 for this frame; ends the fade (and frees the outgoing texture) at 1
  if (!baseFade) return 1;
  const p = clamp((rollNow() - baseFade.t0) / BASE_FADE_MS, 0, 1);
  if (p >= 1) { gl.deleteTexture(baseFade.tex); baseFade = null; return 1; }
  return p * p * (3 - 2 * p);
}
let texRetry = null, texRetryMs = 5000, texFailed = false;      // a failed map download is tried again after 5 s, then 10 s ... up to 5 min
const TEX_RETRY_MAX_MS = 300000;
const TEX_OVL = {};             // night-tab overlays (shipping, aero, ...) by key
function baseChoice() {
  // an art set this server doesn't have (e.g. a private art pack not installed): use the default map
  if (!SETS.sets[S.set]) { S.set = SETS.default.set; S.mode = SETS.default.mode; }
  if (!SETS.sets[S.set].modes[S.mode]) S.mode = S.set === SETS.default.set && SETS.sets[S.set].modes[SETS.default.mode] ? SETS.default.mode : Object.keys(SETS.sets[S.set].modes)[0];
  const { set: setId, mode: modeId } = mapChoice(S, SETS), set = SETS.sets[setId];
  if (view.zoom) {
    const maps = view.zoom.maps[setId] || view.zoom.maps.open || {};
    const m = maps[modeId] || maps["*"] || Object.values(maps)[0];
    if (m) return { url: m.url, ext: m.extent, world: false, lights: set.lights };
  }
  const m = set.modes[modeId];
  if (m.parts) {
    const on = partsOn(setId, modeId, m.parts);
    const idl = S.idlWhite && on.find((p) => p.id === "idl");     // a set without a date line part leaves the toggle inert
    return { url: on.map((p) => p.url).join("+"), parts: on, idl: idl ? idl.url : "", ext: [0, 1, V_TOP, V_SPAN], world: true, lights: set.lights };
  }
  return { url: m.url, ext: [0, 1, V_TOP, V_SPAN], world: true, lights: set.lights };
}
async function ensureTextures() {
  const c = baseChoice();
  const pts = isMech() ? await mechPlaces() : null;       // Mechanical mode: the city lights are pinpricks, drawn from the populated places
  const key = c.url + "|" + (pts ? "pinpricks" : c.lights) + "|" + (c.idl || "");
  if (key !== texKey) {
    texKey = key;
    let b, l, w;
    try {
      [b, l, w] = await Promise.all([loadTexture(c.parts ? await composeParts(c.parts) : c.url, false, c.world), loadTexture(pts ? mechPinpricks(pts, c.world ? null : c.ext) : c.lights),
                                     c.idl ? whiteCopy(c.idl).then((cv) => textureFrom(cv, false, true)) : null]);
    } catch (e) {                                   // the download failed: keep the map on screen and try again later (backed off), unless a newer choice took over
      console.error(e);
      if (texKey === key) {
        texKey = "";
        if (!texBase) { texFailed = true; fail("The map could not be loaded (" + e.message + "); trying again"); }
        clearTimeout(texRetry); texRetry = setTimeout(() => ensureTextures().catch((e2) => fail(e2.message)), texRetryMs);
        texRetryMs = Math.min(texRetryMs * 2, TEX_RETRY_MAX_MS);
      }
      return;
    }
    texRetryMs = 5000;
    if (texFailed) { texFailed = false; $("error").hidden = true; }
    if (texKey !== key) { gl.deleteTexture(b); gl.deleteTexture(l); if (w) gl.deleteTexture(w); return; }
    if (texBase && c.url !== baseUrl && !baseReducedMotion()) {          // a different map: fade from the one on screen
      if (baseFade) gl.deleteTexture(texBase);                          // mid-fade: keep the fade's outgoing map, drop the half-shown one
      else baseFade = { tex: texBase, ext: baseExt, wrap: baseWorld };
      baseFade.t0 = rollNow();
    } else if (texBase) gl.deleteTexture(texBase);
    if (texLights) gl.deleteTexture(texLights);
    if (texIdl) gl.deleteTexture(texIdl);
    texBase = b; texLights = l; texIdl = w; baseExt = c.ext; baseUrl = c.url; baseWorld = c.world; lightsBase = !!pts && !c.world; pinsOn = !!pts;
    renderCredit();
  }
  for (const [k, o] of Object.entries(SETS.overlays || {})) {
    const want = (+S[k] || 0) > 0;
    if (want && !TEX_OVL[k]) {
      TEX_OVL[k] = "loading";
      loadTexture(o.url, true).then((t) => { TEX_OVL[k] = t; requestDraw(); }).catch(() => { delete TEX_OVL[k]; });
    } else if (!want && TEX_OVL[k] && TEX_OVL[k] !== "loading") { gl.deleteTexture(TEX_OVL[k]); delete TEX_OVL[k]; }
  }
  requestDraw();
}

function headerPx(vh) { return Math.round(vh * (S.slim ? 0.03 : 0.05)); }
function computeLayout() {
  const vw = window.innerWidth, vh = window.innerHeight, dpr = Math.min(window.devicePixelRatio || 1, 2);
  const aspect = view.du / view.dv;
  applyDisplayMode();
  if (isMech()) {                          // the film strip: hour columns, perforations, map, perforations, margin (see Mechanical display mode)
    const g = mechBox(vw, vh);
    let mapW = g.rectW, mapH = mapW / aspect;
    if (mapH > g.rectH) { mapH = g.rectH; mapW = mapH * aspect; }
    mapW = Math.round(mapW); mapH = Math.round(mapH);
    Object.assign(layout, { vw, vh, dpr, header: g.header, mapW, mapH, mapX: Math.round((vw - mapW) / 2), mapY: g.header + g.perf, mech: { g } });
  } else {
    const header = headerPx(vh);
    let mapW = vw, mapH = vw / aspect;
    if (mapH > vh - header) { mapH = vh - header; mapW = mapH * aspect; }
    Object.assign(layout, { vw, vh, dpr, header, mapW, mapH, mapX: (vw - mapW) / 2, mapY: header, mech: null });
  }
  for (const c of [canvas, overlay, $("anim")]) { c.width = Math.round(vw * dpr); c.height = Math.round(vh * dpr); }
  const root = document.documentElement.style;
  root.setProperty("--header", layout.header + "px");
  for (const [k, v] of [["x", layout.mapX], ["y", layout.mapY], ["w", layout.mapW], ["h", layout.mapH]]) root.setProperty("--map-" + k, v + "px");
  placeMech();
  creditDirty = true;
}

const TWILIGHT = { hard: [-0.004, 0.004], normal: [-0.105, 0.015], soft: [-0.30, 0.06] };
// Twilight bands: one band from sunset to the end of the chosen twilight, or all three stepped.
// With bands on, Terminator line sets how soft each band's edge is (half-width ~0.1, 0.5, 1.4 deg).
const TW_BANDS = { standard: 0, civil: 1, nautical: 2, astronomical: 3, all: 4 };
const BAND_EDGE = { hard: 0.002, normal: 0.008, soft: 0.025 };
function setCommon(u, sun) {
  gl.uniform4f(u.uView, view.u0, view.du, view.v0, view.dv);
  gl.uniform2f(u.uSun, sun.lat, sun.lon);
  const tw = TWILIGHT[S.line] || TWILIGHT.normal;
  gl.uniform2f(u.uTw, tw[0], tw[1]);
  gl.uniform2f(u.uBand, isMech() ? 0 : TW_BANDS[S.twilight] || 0, BAND_EDGE[S.line] || BAND_EDGE.normal);
  gl.uniform1f(u.uPen, isMech() ? 22 * layout.dpr * layout.vh / 1080 : 0);       // Mechanical mode: one soft penumbra, this many px either side of the line
  gl.uniform1f(u.uDark, S.dark / 100);
  const ro = isMech() && layout.mech ? mechRoll() : null;
  gl.uniform2f(u.uRoll, ro ? ro.E / layout.mapW : 0, ro ? ro.R / layout.mapW : 0);
}
// sRGB <-> linear light, one channel 0..1: the JS twins of the map shader's toLin / toSrgb (S.blend "linear")
const srgbToLinear = (c) => (c < 0.04045 ? c / 12.92 : Math.pow((c + 0.055) / 1.055, 2.4));
const linearToSrgb = (c) => (c = Math.max(c, 0), c < 0.0031308 ? c * 12.92 : 1.055 * Math.pow(c, 1 / 2.4) - 0.055);
function hueRGB(h) {             // hue (deg) -> rgb 0..1, pastel
  const f = (n) => { const k = (n + h / 30) % 12; return 0.62 - 0.3 * Math.max(-1, Math.min(k - 3, 9 - k, 1)); };
  return [f(0), f(8), f(4)];
}
let texCredit = null, creditBox = null, creditDirty = true;
let pinsOn = false;               // the city lights drawn are Mechanical mode's pinpricks (Natural Earth populated places): credited on screen
function creditTexture() {
  creditDirty = false;
  if (texCredit) { gl.deleteTexture(texCredit); texCredit = null; }
  const el = $("credit"), txt = el.textContent;
  if (!txt) return;
  // the div's font and colour, centred 0.6vh above the bottom, wrapped at 90% of the width
  const cs = getComputedStyle(el), fs = parseFloat(cs.fontSize), lh = fs * 1.25, dpr = layout.dpr, pad = 6;
  const cv = document.createElement("canvas"), c = cv.getContext("2d");
  c.font = cs.font;
  const lines = [];
  for (const w of txt.split(" ")) {
    const last = lines.length ? lines[lines.length - 1] + " " + w : w;
    if (lines.length && c.measureText(last).width <= layout.vw * 0.9) lines[lines.length - 1] = last; else lines.push(w);
  }
  const w = Math.max(...lines.map((l) => c.measureText(l).width)), h = lines.length * lh;
  cv.width = Math.ceil((w + 2 * pad) * dpr); cv.height = Math.ceil((h + 2 * pad) * dpr);
  c.scale(dpr, dpr);
  c.font = cs.font; c.fillStyle = cs.color; c.textAlign = "center"; c.textBaseline = "middle";
  c.shadowColor = "#000"; c.shadowBlur = 4 * dpr;          // the div's text-shadow: 0 0 4px #000
  lines.forEach((l, i) => c.fillText(l, w / 2 + pad, pad + (i + 0.5) * lh));
  texCredit = textureFrom(cv, true, false);
  const bottom = layout.vh * 0.994;
  creditBox = [layout.vw / 2 - w / 2 - pad, bottom - h - pad, layout.vw / 2 + w / 2 + pad, bottom + pad];
}
function drawCredit() {
  if (creditDirty) creditTexture();
  if (!texCredit) return;
  const [x0, y0, x1, y1] = creditBox, { vw, vh } = layout;
  gl.useProgram(cprog);
  gl.uniform4f(cuni.uRect, x0 / vw * 2 - 1, 1 - y1 / vh * 2, x1 / vw * 2 - 1, 1 - y0 / vh * 2);
  gl.activeTexture(gl.TEXTURE0); gl.bindTexture(gl.TEXTURE_2D, texCredit);
  gl.enable(gl.BLEND); gl.blendFuncSeparate(gl.ONE, gl.ONE_MINUS_SRC_ALPHA, gl.ZERO, gl.ONE);
  gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
  gl.disable(gl.BLEND);
}
function drawGL(t, sun, moon) {
  const { dpr } = layout;
  gl.useProgram(prog);
  gl.viewport(0, 0, canvas.width, canvas.height);
  if (isMech()) gl.clearColor(0.055, 0.047, 0.039, 1); else gl.clearColor(0, 0, 0, 1);     // Mechanical mode: the film base (MECH_FILM)
  gl.clear(gl.COLOR_BUFFER_BIT);
  const mapVP = [Math.round(layout.mapX * dpr), Math.round((layout.vh - layout.mapY - layout.mapH) * dpr),
                 Math.round(layout.mapW * dpr), Math.round(layout.mapH * dpr)];
  gl.viewport(...mapVP);
  gl.activeTexture(gl.TEXTURE0); gl.bindTexture(gl.TEXTURE_2D, texBase);
  gl.activeTexture(gl.TEXTURE1); gl.bindTexture(gl.TEXTURE_2D, texLights);
  gl.activeTexture(gl.TEXTURE2);
  if (!texNone) {                                          // a clear 1x1 stands in when there is no date line copy
    texNone = gl.createTexture(); gl.bindTexture(gl.TEXTURE_2D, texNone);
    gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, 1, 1, 0, gl.RGBA, gl.UNSIGNED_BYTE, new Uint8Array(4));
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.NEAREST);
  }
  gl.bindTexture(gl.TEXTURE_2D, texIdl || texNone);
  gl.uniform1f(uni.uIdlOn, texIdl ? 1 : 0);
  const fade = baseFadeMix(), of = baseFade;
  gl.activeTexture(gl.TEXTURE3); gl.bindTexture(gl.TEXTURE_2D, of ? of.tex : texNone);
  gl.uniform1f(uni.uFade, fade);
  const oe = of ? of.ext : baseExt; gl.uniform4f(uni.uOldExt, oe[0], oe[1], oe[2], oe[3]);
  gl.uniform1f(uni.uOldWrap, of && of.wrap ? 1 : 0);
  setCommon(uni, sun);
  gl.uniform4f(uni.uBaseExt, baseExt[0], baseExt[1], baseExt[2], baseExt[3]);
  gl.uniform1f(uni.uLightsOp, S.lights / 100);
  gl.uniform1f(uni.uLightsGamma, S.lightsCurve === "classic" ? 1.0 : 2.2);
  gl.uniform1f(uni.uLightsBase, lightsBase ? 1 : 0);
  gl.uniform1f(uni.uMech, isMech() ? 1 : 0);
  gl.uniform1f(uni.uGrey, S.greyline !== "neutral" && !isMech() ? 1 : 0);   // twilight colour; Mechanical mode keeps its own flat night side
  gl.uniform1f(uni.uLinear, S.blend === "linear" && !isMech() ? 1 : 0);      // blending in linear light; Mechanical mode keeps its own film look
  gl.uniform3f(uni.uMoon, moon.lat, moon.lon, moonOn() ? 1 : 0);
  gl.uniform4f(uni.uMoonStyle, S.moonOpacity / 100, S.moonFuzz / 100, S.moonFill ? 1 : 0, 0);
  const mc = hueRGB(S.moonHue); gl.uniform3f(uni.uMoonColor, mc[0], mc[1], mc[2]);
  gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
  gl.viewport(0, 0, canvas.width, canvas.height);
  drawCredit();                                            // over the map, under every layer
  gl.viewport(...mapVP);

  const passes = [];
  for (const k of Object.keys(SETS.overlays || {})) {
    const tex = TEX_OVL[k];
    if (tex && tex !== "loading" && S[k] > 0) passes.push({ tex, op: S[k] / 100, z: "under", order: 1 });
  }
  passes.push(...layerTexturePasses(t));                  // layers.js (+ timelapse frames from anim.js)
  if (!passes.length) return;
  gl.useProgram(oprog);
  gl.enable(gl.BLEND);
  gl.blendFuncSeparate(gl.ONE, gl.ONE_MINUS_SRC_ALPHA, gl.ZERO, gl.ONE);
  setCommon(ouni, sun);
  gl.uniform1f(ouni.uLinear, S.blend === "linear" && !isMech() ? 1 : 0);
  gl.activeTexture(gl.TEXTURE0);
  for (const pass of ["under", "over"]) {
    for (const p of passes.filter((x) => x.z === pass).sort((a, b) => a.order - b.order)) {
      gl.bindTexture(gl.TEXTURE_2D, p.tex);
      gl.uniform1f(ouni.uOpacity, p.op);
      gl.uniform1f(ouni.uShade, pass === "under" ? 1 : 0);
      gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
    }
  }
  gl.disable(gl.BLEND);
}

// ---------- overlay canvas: time-zone header ----------
const ZONE_LETTERS = { 0: "Z" };
"ABCDEFGHIKLM".split("").forEach((c, i) => { ZONE_LETTERS[i + 1] = c; });
"NOPQRSTUVWXY".split("").forEach((c, i) => { ZONE_LETTERS[-(i + 1)] = c; });

function drawHeader(c, t) {
  const { header, mapX, mapW, vw } = layout;
  c.fillStyle = "#05080d"; c.fillRect(0, 0, vw, header);
  const utcH = t.getUTCHours() + t.getUTCMinutes() / 60;
  const wpx = worldPx(), zoneW = wpx / 24, rowH = header / 2;
  c.save(); c.beginPath(); c.rect(mapX, 0, mapW, header); c.clip();
  c.textAlign = "center"; c.textBaseline = "middle";
  const localZone = Math.round(tzOffsetHours(t));
  // Classic motion: the hour band is a fixed ruler (noon at the
  // centre) and only the lettered zone bar scrolls with the map; read a zone's
  // time off the ruler above its letter.
  const ruler = view.classic && !S.slim;
  // colours and text size from the "Time band" style (styles.js)
  const hourC = sty("header", "textColor"), letterC = sty("header", "color"), fk = sty("header", "scale") / 100;
  const font = (w, px) => `${w} ${Math.round(px * fk)}px ${fontCSS()}`;
  // Zone highlight (setting "Highlight in the time band"): a solid chip in the colour
  // of the matching clock — your zone in the local clock's colour, Z in the UTC
  // clock's — with dark or white text, whichever reads on that colour.
  const hl = S.zoneHighlight || "local";
  const chipOf = (n) => ((hl === "local" || hl === "both") && n === localZone ? sty("clock.local", "textColor")
    : (hl === "utc" || hl === "both") && n === 0 ? sty("clock.utc", "textColor") : null);
  const inkOn = (hex) => { const [r, g, b] = [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16)); return 0.299 * r + 0.587 * g + 0.114 * b > 140 ? "#111111" : "#ffffff"; };
  // Mechanical mode: the film wraps over a roller at each end (rollX), so a cell's edges are found by sending its two
  // film distances through the same mapping as the picture below it, and its text is squeezed by the cell's own
  // foreshortening. (A cell right at the end has no width left to show, and is not drawn.) Off, this is the plain ruler.
  const wrap = isMech() && layout.mech;
  const bx = (f) => mapX + (wrap ? rollX(f) : f);
  // draws one cell: film distance f0..f1 along the strip, rows y0..y1; texts = [text, font, colour, y]; wide: room for its text
  const cell = (f0, f1, y0, y1, fill, chip, texts, wide) => {
    const x0 = bx(f0), w = bx(f1) - x0, sx = w / (f1 - f0);
    if (x0 > mapX + mapW || x0 + w < mapX || w < 0.75) return;
    c.fillStyle = fill; c.fillRect(x0, y0, w, y1 - y0);
    if (chip && w > 8) { c.fillStyle = chip; c.beginPath(); c.roundRect(x0 + 2 * sx, y0 + 2, w - 4 * sx, y1 - y0 - 4, 4); c.fill(); }
    c.strokeStyle = "rgba(255,255,255,0.10)"; c.lineWidth = strokeW(1); c.beginPath(); c.moveTo(x0 + 0.5, y0); c.lineTo(x0 + 0.5, y1); c.stroke();
    if (!wide) return;
    c.save(); c.translate(x0 + w / 2, 0); c.scale(sx, 1);
    for (const [txt, f, col, y] of texts) { c.font = f; c.fillStyle = col; c.fillText(txt, 0, y); }
    c.restore();
  };
  if (ruler) {
    for (let k = -13; k <= 13; k++) {
      let h = mod(12 + k, 24); if (!S.h24) h = mod(h - 1, 12) + 1;
      const fa = mapW / 2 + (k - 0.5) * zoneW;
      cell(fa, fa + zoneW, 0, rowH, mod(k, 2) ? "#0b1320" : "#101b2c", null, [[String(h), font(600, rowH * 0.78), hourC, rowH * 0.55]], true);
    }
  }
  for (let n = -12; n <= 12; n++) {
    const lo = Math.max(-180, 15 * n - 7.5), hi = Math.min(180, 15 * n + 7.5);
    const wf = ((hi - lo) / 15) * zoneW;
    const hour = mod(Math.floor(utcH + n), 24);
    const chip = chipOf(n), chipInk = chip && inkOn(chip);
    const fa = (mod(lonToU(lo) - view.u0, 1) / view.du) * mapW;
    for (const f0 of [fa, fa - wpx, fa + wpx]) {
      const top = ruler ? rowH : 0;             // with the ruler, zone boxes fill only the letter row
      let h = hour; if (!S.h24) h = mod(h - 1, 12) + 1;
      const texts = [];
      if (S.slim) texts.push([h + " " + ZONE_LETTERS[n], font(600, header * 0.62), chipInk || hourC, header * 0.52]);
      else {
        if (!ruler) texts.push([String(h), font(600, rowH * 0.78), chipInk || hourC, rowH * 0.55]);
        texts.push([ZONE_LETTERS[n], font(700, rowH * 0.62), chipInk || letterC, rowH * 1.45]);
      }
      cell(f0, f0 + wf, top, header, mod(n, 2) ? "#0b1320" : "#101b2c", chip, texts, wf >= zoneW * 0.75);
    }
  }
  c.restore();
}

// ---------- clocks ----------
function fmtTime(d, tz, h12) {
  const o = { hour: "2-digit", minute: "2-digit", hour12: h12, timeZone: tz };
  if (S.seconds) o.second = "2-digit";
  return new Intl.DateTimeFormat(undefined, o).format(d);
}
function fmtDate(d, tz) {
  if (S.dateFmt === "iso") return new Intl.DateTimeFormat("en-CA", { timeZone: tz }).format(d);
  const f = {
    long: { weekday: "short", month: "short", day: "numeric", year: "numeric" },
    numeric: { month: "numeric", day: "numeric", year: "numeric" },
    day: { weekday: "long", day: "numeric", month: "long" },
  }[S.dateFmt] || { weekday: "short", month: "short", day: "numeric", year: "numeric" };
  return new Intl.DateTimeFormat(undefined, { ...f, timeZone: tz }).format(d);
}
// The display's time zone comes from the site settings (set on the phone page), so
// a kiosk needs no OS time-zone configuration; falls back to the browser's zone.
function localTZ() {
  const z = SITE && SITE.timezone;
  if (z) { try { new Intl.DateTimeFormat("en-US", { timeZone: z }); return z; } catch (e) { /* bad zone name */ } }
  return undefined;
}
function tzOffsetHours(d) {
  const p = new Intl.DateTimeFormat("en-US", { timeZone: localTZ(), timeZoneName: "longOffset" }).formatToParts(d).find((x) => x.type === "timeZoneName");
  const m = p && p.value.match(/GMT([+-])(\d{2}):?(\d{2})?/);
  return m ? (m[1] === "-" ? -1 : 1) * (+m[2] + (+m[3] || 0) / 60) : -d.getTimezoneOffset() / 60;
}
function tzAbbrev(d) {
  const p = new Intl.DateTimeFormat("en-US", { timeZone: localTZ(), timeZoneName: "short" }).formatToParts(d).find((x) => x.type === "timeZoneName");
  return p ? p.value : "";
}
// clock, date, legend, banner and credit styles (styles.js) onto the HTML overlays
const CLOCK_EL = { "t-local": ["clock.local", 3.1], "t-utc": ["clock.utc", 2.3], "d-local": ["clock.date", 3.1], "d-utc": ["clock.utcdate", 2.3] };
function applyTextStyles() {
  for (const [id, [st, vw]] of Object.entries(CLOCK_EL)) {
    const e = $(id).style;
    e.color = sty(st, "textColor"); e.fontSize = (vw * sty(st, "scale") / 100).toFixed(2) + "vw"; e.textShadow = styShadowCSS(st);
  }
  const root = document.documentElement.style;
  root.setProperty("--font", fontCSS());
  // canvas text only uses a web font once it has loaded: redraw when it has
  if (document.fonts) document.fonts.load(`600 20px ${fontCSS()}`).then(() => { creditDirty = true; requestDraw(); }, () => {});
  root.setProperty("--legend-zoom", sty("legends", "scale") / 100);
  root.setProperty("--banner-zoom", sty("banners", "scale") / 100);
  const cr = $("credit").style;
  cr.color = sty("credit", "textColor"); cr.fontSize = (0.8 * sty("credit", "scale") / 100).toFixed(2) + "vw";
  creditDirty = true;
  applyClockPos();
}
// Where the clock and date block sits: S.clockPos top | middle | bottom (default). The CSS
// classes move it; --clock-h (px, the taller of the two blocks) lets the legends make room.
function applyClockPos() {
  document.body.classList.toggle("clock-top", S.clockPos === "top" && !isMech());   // Mechanical mode has no clock block to make room for
  document.body.classList.toggle("clock-mid", S.clockPos === "middle" && !isMech());
}
let clockH = -1;
function syncClockBox() {
  const h = S.clockPos === "top" || S.clockPos === "middle" ? Math.max($("clock-left").offsetHeight, $("clock-right").offsetHeight) : 0;
  if (h === clockH) return;
  clockH = h;
  document.documentElement.style.setProperty("--clock-h", h + "px");
}
function drawClocks(t) {
  const flag = S.timeMode === "live" ? "" : S.timeMode === "fast" ? " FAST" : " PAUSED";     // plain words, no emoji
  $("t-local").textContent = fmtTime(t, localTZ(), !S.h24) + " " + tzAbbrev(t) + flag;
  $("t-utc").textContent = S.utc ? fmtTime(t, "UTC", S.utc12) + " UTC" : "";
  $("d-local").textContent = fmtDate(t, localTZ());
  $("d-utc").textContent = S.utc ? fmtDate(t, "UTC") : "";
  syncClockBox();
}

// ---------- Mechanical display mode (S.displayMode "mechanical") ----------
// The map is a strip of 35mm film seen through an opening in a deck plate: the film and the drum it turns over at
// each end lie below the plate. Top to bottom: the hour columns (the standard time band, plain: they are the
// scale, and they stay put), a row of perforations, the map, a second row of perforations, and the bottom row of
// instruments between the inside edges of the two drums: a time odometer, a date odometer and an odometer of
// how far the day/night line has travelled. The deck's two side columns carry the rest. Left, the sky: a seconds
// wheel, the moon's phase, sunrise, sunset and daylight at home, sundial against clock, and the season dial.
// Right, the earth: home's clock, UTC (while "Show UTC" is on) and three cities, the frame counter, the space
// station's place and its next pass over home (while its orbit layer is on), and a latitude scale down the
// film's edge with the sun's and the moon's.
//   What moves: in this renderer the map scrolls (classic motion: noon fixed at the centre) while the hour
//   columns stay put, so the perforations ride with the MAP. They are placed through lonToX() like the map
//   itself, a whole number of them to the turn of the world, in 35mm proportions (mechPerf). The belt advances in 1-px clicks (true rate: one turn a day =
//   the map's width in pixels per 24 h, about 1 px per 50 s at 1080p) with a small settle, and the frame counter
//   rolls on each click. A wheel rolls only when its value changes. The right-hand wheel of the distance
//   odometer creeps, and the seconds wheel turns without a stop. The night side is the same film with no lamp
//   behind it; so is the film on a drum, where the perforations show the drum's steel and the pinpricks are out.
//   The day/night line is
//   one soft penumbra (the shader's uPen); its shape (the sun's declination) changes once a day, at local
//   midnight, with a click, and the season dial shows where in the year that is. Night-side cities are
//   pinpricks from Natural Earth populated places (tools/build_places.py), never an image of anyone's art.
// The film, perforations, drums and deck paint into the overlay canvas; the instruments have their own canvas
// (#mechcv, over the whole screen) redrawn about 20 times a second, so the heavy map pass keeps its usual pace.
const MECH_ASPECT = 1.87;                       // widest map window: the same ~4 deg trim top and bottom the full-screen modes use
const MECH_FILM = "#0e0c0a", MECH_IVORY = "#efe9d8", MECH_MUTED = "#8f8878", MECH_RED = "#e8643c";
const MECH_ROLL_MS = 620, MECH_SETTLE_MS = 750, MILES_EQUATOR = 24901.461;
const MECH_PLACES_CREDIT = "Natural Earth populated places (city lights)";
const MECH_LABEL = "#a9a290";                    // engraved labels (read from across a room)
const MECH_BASE = "#1c1814";                     // the film base: the strip the perforations are punched in (lighter than the deck round it)
const isMech = () => S.displayMode === "mechanical";
function mechBox(vw, vh) {
  const u = vh / 1080, g = { u, iu: u * 1.1, header: headerPx(vh), perf: Math.round(30 * u), margin: Math.round(104 * u), side: Math.round(134 * u), radius: Math.round(18 * u) };
  g.rectW = vw - 2 * g.side;
  g.rectH = vh - g.header - 2 * g.perf - g.margin;
  return g;
}
// Natural Earth populated places (tools/build_places.py -> assets/lights/places.json), loaded once; null when the file is not there
let placesP = null;
function mechPlaces() {
  if (!placesP) placesP = fetch("assets/lights/places.json").then((r) => (r.ok ? r.json() : null)).then((a) => (Array.isArray(a) && a.length >= 30 ? a : null)).catch(() => null);
  return placesP;
}
// the pinpricks: holes in the plate, a little uneven in size and brightness, each with a faint rim of leaked light, in the map grid
// On the world they are drawn in the map grid; on a zoomed map, in that map's own extent (u0, du, v0, dv in world
// units), so a hole stays a pinprick instead of being magnified with the map.
let pinCv = null, pinKey = "";
function mechPinpricks(pts, ext) {
  const key = ext ? ext.join() : "world";
  if (pinCv && pinKey === key) return pinCv;
  pinKey = key;
  pinCv = document.createElement("canvas");
  pinCv.width = ext ? 2400 : GRID_W; pinCv.height = ext ? Math.round(2400 * ext[3] / ext[1]) : GRID_H;
  const k = pinCv.getContext("2d"), W = pinCv.width, H = pinCv.height;
  const R = [1.5, 1.9, 2.4, 2.9, 3.5], [u0, du, v0, dv] = ext || [0, 1, V_TOP, V_SPAN], zs = ext ? 1.5 : 1;
  for (let i = 0; i + 2 < pts.length; i += 3) {
    let u = (pts[i] / 100 + 180) / 360; if (u < u0) u += 1;           // an extent may run on past the antimeridian
    const x = (u - u0) / du * W, y = (mercV(pts[i + 1] / 100 * DEG) - v0) / dv * H;
    if (y < -8 || y > H + 8 || x < -8 || x > W + 8) continue;
    const h1 = Math.abs(Math.sin(i * 12.9898) * 43758.5453) % 1, h2 = Math.abs(Math.sin(i * 78.233 + 1.7) * 24634.6345) % 1;
    const r = R[pts[i + 2]] * (0.75 + 0.55 * h1) * zs, a = 0.7 + 0.3 * h2;
    k.fillStyle = `rgba(255,214,150,${(0.16 * a).toFixed(3)})`; k.beginPath(); k.arc(x, y, r * 2.2, 0, 7); k.fill();
    k.fillStyle = `rgba(255,236,196,${a.toFixed(3)})`; k.beginPath(); k.arc(x, y, r, 0, 7); k.fill();
  }
  return pinCv;
}
let mcv = null, mctx = null;
function applyDisplayMode() {
  const on = isMech();
  document.body.classList.toggle("mech", on);
  if (!on || mcv) return;
  mcv = document.createElement("canvas"); mcv.id = "mechcv";            // created on first use: the page's HTML needs no change
  $("stage").insertBefore(mcv, overlay.nextSibling);
  mctx = mcv.getContext("2d");
}
function placeMech() {
  const m = layout.mech;
  if (!m || !mcv) return;
  Object.assign(mcv.style, { left: "0px", top: "0px", width: layout.vw + "px", height: layout.vh + "px" });
  mcv.width = Math.round(layout.vw * layout.dpr); mcv.height = Math.round(layout.vh * layout.dpr);
  mside.key = ""; mside.sec = -1; mside.settled = false;                // a new canvas is blank: the side columns paint again
}
// a click: 0 -> 1 with a small overshoot that dies away (ms since it clicked)
const settle = (ms) => (ms >= MECH_SETTLE_MS ? 1 : 1 - Math.exp(-ms / 90) * Math.cos(ms / 55));

// ---- the site's wall clock (hour, date, weekday in the display's zone)
let wpFmt = null, wpTz = "\0";
function wallParts(t) {
  const z = localTZ();
  if (!wpFmt || wpTz !== z) {
    wpTz = z;
    wpFmt = new Intl.DateTimeFormat("en-US", { timeZone: z, hourCycle: "h23", year: "numeric", month: "numeric", day: "numeric", hour: "numeric", minute: "numeric", second: "numeric", weekday: "short" });
  }
  const p = {};
  for (const x of wpFmt.formatToParts(t)) p[x.type] = x.value;
  return { y: +p.year, mo: +p.month, d: +p.day, h: (+p.hour) % 24, mi: +p.minute, s: +p.second, wd: ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"].indexOf(p.weekday) };
}
// The instant the site's day began: the wall clock is asked again after each step back, so a day that is
// 23 or 25 hours long (a DST change) still gives its real midnight, not one an hour off.
function localMidnightMs(t) {
  const w = wallParts(t), secs = (x) => (x.h * 60 + x.mi) * 60 + x.s;
  let ms = Math.floor(t.getTime() / 1000) * 1000 - secs(w) * 1000;
  for (let i = 0; i < 3; i++) {
    const x = wallParts(new Date(ms)), sx = secs(x);
    if (x.d === w.d && x.mo === w.mo) { if (!sx) break; ms -= sx * 1000; }     // still today, past midnight (the hour that came twice)
    else ms += (86400 - sx) * 1000;                                            // fell into yesterday (the hour that never was)
  }
  return ms;
}
const declAt = (ms) => sunPosition(new Date(ms)).lat;
// Only the day/night line's SHAPE (the terminator in the map shader and on the layer textures it shades) and the
// sun marker's latitude use the frozen declination; the sun's longitude is always the true one. The true sun
// feeds night-mode auto dimming; sunrise/sunset times, satellite positions and layer data are never derived from it.
function sunShape(t, sun) { return isMech() ? { ...sun, lat: mechDecl(t) } : sun; }
// The shape of the day/night line is cut by a cam that moves once a day: the declination at noon of the
// site's day, reached with a click at local midnight (from the day before's).
function mechDecl(t) {
  const mid = localMidnightMs(t), k = settle(t.getTime() - mid);
  const prev = declAt(mid - 12 * 3600e3), cur = declAt(mid + 12 * 3600e3);
  return prev + (cur - prev) * k;
}
function dayOfYear(ms) { const w = wallParts(new Date(ms)); return Math.round((Date.UTC(w.y, w.mo - 1, w.d) - Date.UTC(w.y, 0, 1)) / 864e5); }
// the season dial: June solstice at the top, equinoxes left and right, December solstice at the bottom
function seasonAngle(ms) {
  const w = wallParts(new Date(ms)), yl = (Date.UTC(w.y + 1, 0, 1) - Date.UTC(w.y, 0, 1)) / 864e5;
  return ((dayOfYear(ms) - 171) / yl) * 2 * Math.PI;
}
// ---- the belt: classic motion, but in 1-px clicks with a settle
function mechClicks(t) {                           // clicks so far this UTC day (1 px each) and ms since the last one
  const W = layout.mapW || 1600, ms = ((t.getTime() % 864e5) + 864e5) % 864e5, n = Math.floor(ms / 864e5 * W);
  return { n, W, since: ms - n / W * 864e5 };
}
function mechCenterLon(t) {
  const { n, W, since } = mechClicks(t);
  return 180 - 360 * (n - 1 + settle(since)) / W;
}
// per frame: has the belt clicked, or the cam moved? then draw at full pace for the settle
let mechSeen = { n: -1, day: -1 }, mechAnimUntil = 0;
function mechPoll(ts) {
  const t = now(), c = mechClicks(t).n, day = Math.floor(localMidnightMs(t) / 1000);
  const first = mechSeen.n < 0, changed = !first && (c !== mechSeen.n || day !== mechSeen.day);
  mechSeen = { n: c, day };
  if (changed) mechAnimUntil = ts + MECH_SETTLE_MS;
  return changed;
}
const mechRolling = () => isMech() && mechAnimUntil > 0 && rollNow() < mechAnimUntil;

// ---- film: gate corners, perforations, grain
let grainPat = null;
function grain(c) {
  if (!grainPat) {
    const cv = document.createElement("canvas"); cv.width = cv.height = 128;
    const k = cv.getContext("2d"), im = k.createImageData(128, 128);
    let s = 12345;
    for (let i = 0; i < im.data.length; i += 4) { s = (s * 1103515245 + 12345) & 0x7fffffff; const v = (s >> 16) & 255; im.data[i] = im.data[i + 1] = im.data[i + 2] = v; im.data[i + 3] = 255; }
    k.putImageData(im, 0, 0);
    grainPat = c.createPattern(cv, "repeat");
  }
  return grainPat;
}
// 35mm perforations: 2.8 wide to 2.0 tall, 4.75 from one to the next, about 18 px wide at 1080p. On the
// scrolling world there is a whole number of them to the turn, so the row joins up as the belt goes round.
function mechPerf(g) {
  const pw = 18 * g.u, ph = pw * 2.0 / 2.8, want = pw * 4.75 / 2.8, world = (layout.mapW || 1600) / (view.du || 1);
  const n = Math.max(12, Math.round(world / want));
  return { pw, ph, n, pitch: view.classic ? world / n : want };
}
// The two ends of the film wrap away over a roller (an illusion: shading and foreshortening, no machine).
// The film is flat up to E px from each end of the map, then follows a cylinder of radius R for 68 degrees,
// which is where the picture ends. rollX: a distance along the film (0 = the map's left edge when flat)
// -> screen x within the map. The map shader does the same the other way round (uRoll, rollU).
const MECH_WRAP = 68 * Math.PI / 180;
function mechRoll() { const E = 58 * layout.vh / 1080, R = E / Math.sin(MECH_WRAP); return { E, R, over: R * MECH_WRAP - E }; }
function rollX(f) {
  const { E, R } = mechRoll(), W = layout.mapW;
  if (f < E) return E - R * Math.sin(Math.min((E - f) / R, Math.PI / 2));
  if (f > W - E) return W - E + R * Math.sin(Math.min((f - W + E) / R, Math.PI / 2));
  return f;
}
const rollCos = (f) => { const { E, R } = mechRoll(), W = layout.mapW; return Math.cos(Math.min(Math.max(E - f, f - W + E, 0) / R, Math.PI / 2)); };
const MECH_HOLE = "rgb(228,211,172)";           // every perforation over the flat is the same: the lamp seen through a hole, whatever the picture beside it shows
const MECH_STEEL = "#514e47";                   // a perforation on a drum: the drum blocks the lamp, so the hole shows its steel
function drawFilm(c) {
  const g = layout.mech.g, { mapX, mapY, mapW, mapH } = layout, r = g.radius, top = g.header, bot = mapY + mapH + g.perf;
  // the film base: as wide as the picture, with a perforated edge above and below it, and the gate's rounded corners
  c.save();
  c.beginPath(); c.rect(mapX, top, mapW, bot - top); c.clip();
  c.fillStyle = MECH_BASE;
  c.beginPath(); c.rect(mapX, top, mapW, bot - top); c.roundRect(mapX, mapY, mapW, mapH, r); c.fill("evenodd");
  c.strokeStyle = "rgba(255,240,210,0.14)"; c.lineWidth = 1; c.beginPath(); c.roundRect(mapX + 0.5, mapY + 0.5, mapW - 1, mapH - 1, r); c.stroke();
  // light grain on the film base (static)
  c.save(); c.globalAlpha = 0.07; c.fillStyle = grain(c); c.fillRect(mapX, top, mapW, g.perf); c.fillRect(mapX, mapY + mapH, mapW, g.perf); c.restore();
  // the film's cut edges: a bright line with a dark one outside it
  const e = Math.max(1, Math.round(g.u * 1.5));
  c.fillStyle = "rgba(0,0,0,0.9)"; c.fillRect(mapX, top, mapW, e); c.fillRect(mapX, bot - e, mapW, e);
  c.fillStyle = "rgba(255,236,200,0.34)"; c.fillRect(mapX, top + e, mapW, e); c.fillRect(mapX, bot - 2 * e, mapW, e);
  // perforations: they ride with the map (the film), a fixed distance along it, so they close up where the film curves away
  const { pw, ph, pitch } = mechPerf(g), rad = ph * 0.24, lw = Math.max(1, g.u * 1.2), { over, E } = mechRoll();
  const f0 = (view.classic ? mod(lonToU(-180) - view.u0, 1) / view.du * mapW : 0) + pitch / 2;
  for (const cy of [top + g.perf / 2, mapY + mapH + g.perf / 2]) {
    for (let n = Math.ceil((-over - pw - f0) / pitch), f = f0 + n * pitch; f < mapW + over + pw; n++, f += pitch) {
      const k = rollCos(f), w = pw * k, x = mapX + rollX(f) - w / 2, y = cy - ph / 2, rr = Math.min(rad, w / 2);
      if (w < 0.5) continue;
      const lit = clamp((Math.min(f, mapW - f) - E) / pw + 0.5, 0, 1);       // 1 on the flat, 0 once the whole hole is on the drum
      c.fillStyle = MECH_STEEL; c.beginPath(); c.roundRect(x, y, w, ph, rr); c.fill();
      if (lit > 0) { c.globalAlpha = lit; c.fillStyle = MECH_HOLE; c.fill(); c.globalAlpha = 1; }
      c.lineWidth = lw; c.strokeStyle = "rgba(0,0,0,0.6)"; c.beginPath(); c.roundRect(x - lw / 2, y - lw / 2, w + lw, ph + lw, rr + lw / 2); c.stroke();
    }
  }
  c.restore();
}
// The deck: a plate with an opening the film is seen through. The opening runs a little past each end of the
// picture and drops lower at each end (an ear), where the end of the drum shows below the film.
function mechSide() {
  const g = layout.mech.g, { E, R } = mechRoll(), pad = 10 * g.u, WL = layout.mapX - pad, WR = layout.mapX + layout.mapW + pad;
  const bot = layout.mapY + layout.mapH + g.perf, in0 = 24 * g.u;      // in0: room for the latitude scale beside the opening
  return { WL, WR, top: g.header, bot, EW: pad + E + R + 13 * g.u, EB: bot + 21 * g.u, lcx: WL / 2, rcx: WR + in0 + (layout.vw - WR - in0) / 2 };
}
function wellPath(c) {
  const s = mechSide();
  c.moveTo(s.WL, s.top); c.lineTo(s.WR, s.top); c.lineTo(s.WR, s.EB); c.lineTo(s.WR - s.EW, s.EB); c.lineTo(s.WR - s.EW, s.bot);
  c.lineTo(s.WL + s.EW, s.bot); c.lineTo(s.WL + s.EW, s.EB); c.lineTo(s.WL, s.EB); c.closePath();
}
// a steel drum lit from the front left: the same light on both, so the two are not mirror images
const MECH_DRUM = [[0, "#0a0908"], [0.1, "#2e2c28"], [0.26, "#6d6a63"], [0.36, "#b9b3a4"], [0.40, "#e2dbca"], [0.44, "#b0aa9b"], [0.58, "#5a5750"], [0.8, "#1d1c19"], [0.95, "#2b2926"], [1, "#070706"]];
function drumGrad(c, x0, x1) { const q = c.createLinearGradient(x0, 0, x1, 0); for (const [p, col] of MECH_DRUM) q.addColorStop(p, col); return q; }
// Under the film: the floor of the well, and in each ear the end of the drum (bare steel, then a flange a
// little proud of it whose knurl turns with the film).
function drawWell(c) {
  const g = layout.mech.g, u = g.u, s = mechSide(), { E, R } = mechRoll(), { mapX, mapW } = layout;
  c.fillStyle = "#040403";
  c.fillRect(s.WL, s.top, mapX - s.WL, s.bot - s.top); c.fillRect(mapX + mapW, s.top, s.WR - mapX - mapW, s.bot - s.top);
  c.fillRect(s.WL, s.bot, s.EW, s.EB - s.bot); c.fillRect(s.WR - s.EW, s.bot, s.EW, s.EB - s.bot);
  const RF = R + 6 * u, fl = 4 * u, fy = s.bot + 14 * u, off = view.classic ? mod(lonToU(-180) - view.u0, 1) / view.du * mapW : 0;
  for (const ax of [mapX + E, mapX + mapW - E]) {
    c.fillStyle = drumGrad(c, ax - R, ax + R); c.fillRect(ax - R, s.bot, 2 * R, fy - s.bot);
    c.fillStyle = drumGrad(c, ax - RF, ax + RF); c.fillRect(ax - RF, fy, 2 * RF, fl);
    c.fillStyle = "rgba(255,246,224,0.18)"; c.fillRect(ax - RF, fy, 2 * RF, Math.max(1, u));
    c.fillStyle = "rgba(0,0,0,0.6)"; c.fillRect(ax - R, s.bot, 2 * R, 3 * u);                 // the film's shadow on the bare drum
    for (let i = 0; i < 60; i++) {
      const th = mod(i * Math.PI / 30 + off / RF + Math.PI, 2 * Math.PI) - Math.PI;
      if (Math.abs(th) > Math.PI / 2 - 0.05) continue;
      c.fillStyle = `rgba(239,233,216,${(0.55 * Math.cos(th)).toFixed(2)})`; c.fillRect(ax + RF * Math.sin(th) - 0.5, fy + 0.5, 1, fl - 1);
    }
  }
}
// Drawn over the picture and everything on it: the drum's edge past the end of the film, and the film on the
// drum, darker as it turns away. The left one faces the light and carries a line of gloss; the right one is
// turned from it and keeps only a faint rim.
function drawRollers(c) {
  const g = layout.mech.g, { mapX, mapY, mapW, mapH } = layout, top = g.header, bot = mapY + mapH + g.perf, { E, R } = mechRoll();
  for (const side of [0, 1]) {
    const x0 = side ? mapX + mapW - E : mapX + E, dir = side ? 1 : -1, X = (s) => x0 + dir * s;     // s: px out from where the film leaves the flat
    const a = Math.min(X(0), X(E)), grad = (stops) => { const q = c.createLinearGradient(X(0), 0, X(E), 0); for (const [s, col] of stops) q.addColorStop(clamp(s / E, 0, 1), col); return q; };
    c.fillStyle = drumGrad(c, x0 - R, x0 + R); c.fillRect(Math.min(X(E), X(R)), top, Math.abs(R - E), bot - top);
    const stops = [], k = side ? 1.6 : 1.15, cap = side ? 0.93 : 0.8;
    for (let i = 0; i <= 10; i++) { const s = E * i / 10, th = Math.asin(s / R); stops.push([s, `rgba(0,0,0,${Math.min(cap, (1 - Math.cos(th)) * k).toFixed(3)})`]); }
    c.fillStyle = grad(stops); c.fillRect(a, top, E, bot - top);
    if (!side) {
      const sp = R * Math.sin(0.6), hw = E * 0.2, core = Math.max(1.5, 2 * g.u);
      c.fillStyle = grad([[sp - hw, "rgba(255,246,224,0)"], [sp, "rgba(255,246,224,0.16)"], [sp + hw, "rgba(255,246,224,0)"]]); c.fillRect(a, top, E, bot - top);
      c.fillStyle = grad([[sp - core, "rgba(255,250,236,0)"], [sp, "rgba(255,250,236,0.34)"], [sp + core, "rgba(255,250,236,0)"]]); c.fillRect(a, top, E, bot - top);
    } else {
      c.fillStyle = grad([[E - 7 * g.u, "rgba(255,230,190,0)"], [E - 1.5 * g.u, "rgba(255,230,190,0.12)"], [E, "rgba(255,230,190,0.12)"]]); c.fillRect(a, top, E, bot - top);
    }
  }
}
// The plate shades what lies below its upper and left edges, its lower and right edges catch the light, and its
// two side columns run the height of the screen (the hour band stops at the opening). It is drawn thin enough
// that the credits line under it still reads. The same picture until the layout changes: painted once into
// its own canvas (deckPaint), then copied over everything else on each draw.
function deckPaint(c) {
  const g = layout.mech.g, u = g.u, s = mechSide(), { vw, vh, dpr } = layout;
  c.save(); c.beginPath(); wellPath(c); c.clip();
  c.shadowColor = "rgba(0,0,0,0.95)"; c.shadowBlur = 16 * u * dpr; c.shadowOffsetX = 9 * u * dpr; c.shadowOffsetY = 5 * u * dpr;
  c.fillStyle = MECH_FILM; c.beginPath(); c.rect(-40, -40, vw + 80, vh + 80); wellPath(c); c.fill("evenodd");
  c.restore();
  c.save(); c.beginPath(); c.rect(0, 0, vw, vh); wellPath(c); c.rect(s.WL, 0, s.WR - s.WL, s.top); c.clip("evenodd");
  c.fillStyle = "rgba(255,236,205,0.03)"; c.fillRect(0, 0, vw, vh);
  const bc = document.createElement("canvas"); bc.width = bc.height = 256;      // a brushed plate, very faint
  const bk = bc.getContext("2d"); let r = 99;
  for (let y = 0; y < 256; y++) { r = (r * 1103515245 + 12345) & 0x7fffffff; bk.fillStyle = `rgba(255,240,210,${(r / 0x7fffffff * 0.055).toFixed(3)})`; bk.fillRect(0, y, 256, 1); }
  c.fillStyle = c.createPattern(bc, "repeat"); c.fillRect(0, 0, vw, vh);
  c.translate(2 * u, 2 * u); c.strokeStyle = "rgba(255,238,205,0.30)"; c.lineWidth = 3 * u; c.beginPath(); wellPath(c); c.stroke();
  c.translate(-2 * u, -2 * u); c.strokeStyle = "rgba(0,0,0,0.9)"; c.lineWidth = 1.5 * u; c.beginPath(); wellPath(c); c.stroke();
  for (const sx of [0, 1]) for (const [dx, y] of [[14, vh - 60 * u], [108, vh - 60 * u], [14, vh - 14 * u], [108, vh - 14 * u]]) {      // slot-head screws in the lower corners
    const x = sx ? vw - dx * u : dx * u, rr = 4.5 * u, q = c.createRadialGradient(x - rr * 0.3, y - rr * 0.3, rr * 0.2, x, y, rr);
    q.addColorStop(0, "#8d887c"); q.addColorStop(1, "#2a2825");
    c.fillStyle = q; c.beginPath(); c.arc(x, y, rr, 0, 7); c.fill();
    c.strokeStyle = "rgba(0,0,0,0.75)"; c.lineWidth = Math.max(1, 1.4 * u); c.beginPath(); c.moveTo(x - rr * 0.65, y + rr * 0.25); c.lineTo(x + rr * 0.65, y - rr * 0.25); c.stroke();
  }
  c.restore();
}
let deckCv = null, deckKey = "";
function drawDeck(c) {
  const s = mechSide(), { vw, vh, dpr } = layout, key = [vw, vh, dpr, layout.mapX, layout.mapY, layout.mapW, layout.mapH, s.top].join();
  if (key !== deckKey || !deckCv) {
    deckKey = key;
    deckCv = document.createElement("canvas"); deckCv.width = Math.round(vw * dpr); deckCv.height = Math.round(vh * dpr);
    const k = deckCv.getContext("2d"); k.setTransform(dpr, 0, 0, dpr, 0, 0);
    deckPaint(k);
  }
  c.clearRect(0, 0, s.WL, s.top); c.clearRect(s.WR, 0, vw - s.WR, s.top);          // the hour band stops at the opening
  c.drawImage(deckCv, 0, 0, vw, vh);
}

// ---- odometer wheels: each holds a list of symbols and rolls only when its value changes
const mkWheel = (syms, w, fk = 1) => ({ syms, n: syms.length, w, fk, shown: -1, pos: 0, from: 0, t0: -1e9 });
const rollNow = () => (typeof performance !== "undefined" ? performance.now() : Date.now());
function wheelValue(w, now) {
  const p = clamp((now - w.t0) / MECH_ROLL_MS, 0, 1), q = p - 1, e = 1 + 2.2 * q * q * q + 1.2 * q * q;     // eases out, a small overrun at the end
  return w.from + (w.pos - w.from) * e;
}
function wheelSet(w, idx, now, snap) {
  if (w.shown === idx) return;
  if (w.shown < 0 || snap) { w.shown = idx; w.pos = w.from = idx; w.t0 = -1e9; return; }
  let d = mod(idx - w.shown, w.n); if (d > w.n / 2) d -= w.n;     // the shorter way round
  w.from = wheelValue(w, now); w.pos += d; w.shown = idx; w.t0 = now;
}
const wheelsRolling = (ws, now) => ws.some((w) => now - w.t0 < MECH_ROLL_MS);
const DIG = (n) => Array.from({ length: n }, (_, i) => String(i));
let mw = null;                                                    // the time and date wheels (rebuilt when 12/24-hour changes)
// the four digits of a clock face (tens and units of hours, then of minutes) and whether it is PM
function clockDigits(h, mi, h12) {
  const hr = h12 ? h % 12 || 12 : h;
  return { d: [Math.floor(hr / 10), hr % 10, Math.floor(mi / 10), mi % 10], pm: h >= 12 };
}
function mechWheels() {
  if (mw && mw.h24 === !!S.h24) return mw;
  const dg = (n) => mkWheel(DIG(n), 24), lt = (a, wd) => mkWheel(a, wd, 0.82);
  const clock = (h12) => [mkWheel(h12 ? ["", "1"] : DIG(3), 24), dg(10), dg(6), dg(10)];     // 12-hour: no leading zero (3:07 PM)
  mw = { h24: !!S.h24,
    time: clock(!S.h24), ap: mkWheel(["AM", "PM"], 44, 0.62),
    dow: lt(["SUN", "MON", "TUE", "WED", "THU", "FRI", "SAT"], 66), mon: lt(["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"], 66),
    day: [dg(4), dg(10)], year: [dg(10), dg(10), dg(10), dg(10)] };
  return mw;
}
function paintWheel(k, w, x, y, h, fs, now, vv) {
  const v = vv === undefined ? wheelValue(w, now) : vv, f = Math.floor(v), cw = w.w * layout.mech.g.iu, pad = 1.5;
  k.save(); k.beginPath(); k.roundRect(x, y, cw, h, 2.5 * layout.mech.g.iu); k.clip();
  const gr = k.createLinearGradient(0, y, 0, y + h);
  gr.addColorStop(0, "#050505"); gr.addColorStop(0.3, "#2a2825"); gr.addColorStop(0.5, "#34312d"); gr.addColorStop(0.7, "#2a2825"); gr.addColorStop(1, "#050505");
  k.fillStyle = gr; k.fillRect(x, y, cw, h);
  k.fillStyle = MECH_IVORY; k.textAlign = "center"; k.textBaseline = "middle"; k.font = mfont(700, fs * w.fk);
  for (let j = f - 1; j <= f + 2; j++) k.fillText(w.syms[mod(j, w.n)], x + cw / 2, y + h / 2 + (j - v) * h * 0.9 + pad * 0.3);
  const sh = k.createLinearGradient(0, y, 0, y + h);
  sh.addColorStop(0, "rgba(0,0,0,0.86)"); sh.addColorStop(0.3, "rgba(0,0,0,0)"); sh.addColorStop(0.7, "rgba(0,0,0,0)"); sh.addColorStop(1, "rgba(0,0,0,0.86)");
  k.fillStyle = sh; k.fillRect(x, y, cw, h);
  k.restore();
  k.strokeStyle = "rgba(0,0,0,0.85)"; k.lineWidth = 1; k.beginPath(); k.roundRect(x + 0.5, y + 0.5, cw - 1, h - 1, 2.5 * layout.mech.g.iu); k.stroke();
  return cw;
}
// The bottom row, left to right: time, date, night-line miles, spread evenly between the inside edges of the two
// drums (mechRow) and clear of them. Pure geometry: widths in px at this scale (g.iu), the free gap between
// neighbours, and where each begins.
function mechClusters(g, x0, span) {
  const u = g.iu, W = mechWheels(), bz = Math.max(1.5, 2.6 * u), pad = 4 * u, cgap = 9 * u, hh = 52 * u, h12 = !S.h24;
  const list = [["time", W.time.reduce((s, w) => s + w.w * u, 0) + cgap + (h12 ? W.ap.w * u + cgap : 0) + 2 * (bz + pad) + 3 * 1.5],
    ["date", W.dow.w * u + W.mon.w * u + 2 * W.day[0].w * u + 4 * 24 * u + 4 * cgap + 2 * (bz + pad) + 8],
    ["odo", 7 * 24 * u + 2 * (bz + pad) + 6 + 34 * u]];
  const total = () => list.reduce((a, [, w]) => a + w, 0);
  if (total() + 2 * 8 * u > span) list.pop();                      // too narrow for all three (a 5:4 screen in 12-hour): the miles go, time and date keep their size
  const gap = Math.max(8 * u, (span - total()) / (list.length - 1));
  const out = { gap, bz, pad, cgap, hh, w: {}, x: {}, ids: list.map(([id]) => id) };
  let x = x0;
  for (const [id, w] of list) { out.w[id] = w; out.x[id] = x; x += w + gap; }
  return out;
}
// where the bottom row may stand: from the inside edge of one drum to the inside edge of the other, less a clear gap
function mechRow() {
  const g = layout.mech.g, { E, R } = mechRoll(), inset = E + R + 44 * g.u;
  return [layout.mapX + inset, layout.mapW - 2 * inset];
}
const mfont = (w, px) => `${w} ${Math.round(px * 10) / 10}px ${fontCSS()}`;
const spaced = (k, px) => { if ("letterSpacing" in k) k.letterSpacing = px + "px"; };
// a housing: a thin graphite bezel round a black recess
function housing(k, x, y, w, h, u, round = 5) {
  const bz = Math.max(1.5, 2.6 * u), gr = k.createLinearGradient(0, y, 0, y + h);
  gr.addColorStop(0, "#77746e"); gr.addColorStop(0.5, "#3d3b37"); gr.addColorStop(1, "#1b1a18");
  k.fillStyle = gr; k.beginPath(); k.roundRect(x, y, w, h, round * u); k.fill();
  k.fillStyle = "#040404"; k.beginPath(); k.roundRect(x + bz, y + bz, w - 2 * bz, h - 2 * bz, Math.max(1, (round - 2) * u)); k.fill();
  return bz;
}
function engrave(k, txt, x, y, u, align = "left") {
  k.textAlign = align; k.textBaseline = "alphabetic"; spaced(k, 2.2 * u);
  k.fillStyle = MECH_LABEL; k.font = mfont(600, 13.5 * u); k.fillText(txt, x, y); spaced(k, 0);
}
// ---- the side columns: small drum clusters and dials
const msw = {};
function sideWheels(key, syms) { return msw[key] || (msw[key] = syms.map((s) => mkWheel(s, 14.5))); }
function sideLabel(k, txt, cx, y, col) {
  const s = layout.mech.g.u, f = Math.min(1, 9 / txt.length);             // a long name is set smaller, to stay in its column
  k.textAlign = "center"; k.textBaseline = "alphabetic"; spaced(k, 1.8 * s * f);
  k.fillStyle = col || MECH_LABEL; k.font = mfont(600, 12 * s * f); k.fillText(txt, cx + 0.9 * s * f, y); spaced(k, 0);
}
function sideNote(k, txt, cx, y, col) {
  k.textAlign = "center"; k.textBaseline = "alphabetic"; k.fillStyle = col || MECH_MUTED; k.font = mfont(700, 12.5 * layout.mech.g.u); k.fillText(txt, cx, y);
}
// a label over a housing of narrow wheels, centred on cx; colon: the wheel a colon follows (-1: none)
function sideDrum(k, cx, y, label, key, syms, vals, colon, nowMs, snap, col) {
  const g = layout.mech.g, s = g.u, ws = sideWheels(key, syms), bz = Math.max(1.5, 2.6 * 0.85 * s), pad = 3 * s, hh = 44 * s, wh = 35 * s, fs = 25 * s, cg = 7 * s;
  const w = ws.reduce((a, q) => a + q.w * g.iu + 1.5, -1.5) + (colon >= 0 ? cg : 0) + 2 * (bz + pad), x = Math.round(cx - w / 2);
  sideLabel(k, label, cx, y, col);
  housing(k, x, y + 6 * s, w, hh, 0.85 * s);
  let wx = x + bz + pad; const wy = y + 6 * s + (hh - wh) / 2;
  ws.forEach((q, i) => {
    wheelSet(q, vals[i], nowMs, snap); wx += paintWheel(k, q, wx, wy, wh, fs, nowMs) + 1.5;
    if (i === colon) { k.fillStyle = MECH_IVORY; k.font = mfont(700, fs); k.textAlign = "center"; k.textBaseline = "middle"; k.fillText(":", wx + cg / 2 - 1, wy + wh / 2 - 1.5 * s); wx += cg; }
  });
}
function dialFace(k, cx, cy, R) {
  const bg = k.createRadialGradient(cx, cy, 0, cx, cy, R); bg.addColorStop(0, "#14120f"); bg.addColorStop(1, "#050504");
  k.fillStyle = bg; k.beginPath(); k.arc(cx, cy, R, 0, 7); k.fill();
}
function dialRing(k, cx, cy, R) { k.strokeStyle = "#5e5b55"; k.lineWidth = Math.max(1.5, 2.2 * layout.mech.g.u); k.beginPath(); k.arc(cx, cy, R, 0, 7); k.stroke(); }
// the seconds wheel: it turns once a minute under a fixed index, so the second now is at the top
function paintSecondsWheel(k, cx, cy, R, t) {
  const sec = (t.getTime() % 60000) / 1000;
  dialFace(k, cx, cy, R);
  k.save(); k.translate(cx, cy); k.rotate(-sec / 60 * 2 * Math.PI);
  k.strokeStyle = "#23211e"; k.lineWidth = R * 0.5; k.beginPath(); k.arc(0, 0, R * 0.72, 0, 7); k.stroke();
  k.font = mfont(700, R * 0.3); k.textAlign = "center"; k.textBaseline = "middle";
  for (let i = 0; i < 60; i++) {
    k.fillStyle = i % 5 ? "rgba(239,233,216,0.55)" : MECH_IVORY; k.fillRect(-0.75, -R * 0.96, 1.5, i % 5 ? R * 0.09 : R * 0.16);
    if (i % 10 === 0) k.fillText(String(i).padStart(2, "0"), 0, -R * 0.62);
    k.rotate(Math.PI / 30);
  }
  k.strokeStyle = "#8c867a"; k.lineWidth = Math.max(1, R * 0.04); k.beginPath(); for (let i = 0; i < 3; i++) { const a = i * 2.094; k.moveTo(0, 0); k.lineTo(Math.cos(a) * R * 0.42, Math.sin(a) * R * 0.42); } k.stroke();
  k.fillStyle = "#e8e0cc"; k.beginPath(); k.arc(0, 0, Math.max(1.5, R * 0.065), 0, 7); k.fill();
  k.restore();
  dialRing(k, cx, cy, R);
  k.fillStyle = MECH_RED; k.beginPath(); k.moveTo(cx, cy - R + R * 0.2); k.lineTo(cx - R * 0.11, cy - R - R * 0.06); k.lineTo(cx + R * 0.11, cy - R - R * 0.06); k.closePath(); k.fill();
}
// the moon's phase in a round window (the lit side as seen from the northern hemisphere, as on the map's own glyph)
function paintMoonDisc(k, cx, cy, R, m) {
  const rim = 5 * layout.mech.g.u, q = 1 - 2 * m.illum, right = m.waxing;
  dialFace(k, cx, cy, R + rim);
  k.fillStyle = "#1d1b18"; k.beginPath(); k.arc(cx, cy, R, 0, 7); k.fill();
  k.beginPath(); k.arc(cx, cy, R, -Math.PI / 2, Math.PI / 2, !right);
  k.ellipse(cx, cy, Math.abs(q) * R, R, 0, Math.PI / 2, -Math.PI / 2, (q > 0) === right);
  k.fillStyle = "#e9e2cd"; k.fill();
  dialRing(k, cx, cy, R + rim);
}
// sundial against clock: a needle over a scale of 16 minutes either way
function paintEot(k, cx, cy, R, eot) {
  dialFace(k, cx, cy, R);
  k.save(); k.translate(cx, cy);
  for (let m = -16; m <= 16; m += 2) {
    k.save(); k.rotate(m / 16 * 1.15);
    k.fillStyle = m % 8 ? "rgba(239,233,216,0.5)" : MECH_IVORY; k.fillRect(-0.75, -R * 0.95, 1.5, m % 8 ? R * 0.1 : R * 0.2); k.restore();
  }
  k.fillStyle = MECH_LABEL; k.font = mfont(700, R * 0.26); k.textAlign = "center"; k.textBaseline = "middle";
  k.fillText("SLOW", -R * 0.42, R * 0.42); k.fillText("FAST", R * 0.42, R * 0.42);
  k.rotate(clamp(eot, -16, 16) / 16 * 1.15);
  k.strokeStyle = MECH_RED; k.lineWidth = Math.max(1.5, R * 0.052); k.beginPath(); k.moveTo(0, R * 0.15); k.lineTo(0, -R * 0.86); k.stroke();
  k.fillStyle = "#e8e0cc"; k.beginPath(); k.arc(0, 0, Math.max(1.5, R * 0.07), 0, 7); k.fill();
  k.restore();
  dialRing(k, cx, cy, R);
}
function paintSeason(k, cx, cy, R, u, t) {
  const mid = localMidnightMs(t), a0 = seasonAngle(mid - 12 * 3600e3), a1 = seasonAngle(mid + 12 * 3600e3);
  let da = a1 - a0; if (da > Math.PI) da -= 2 * Math.PI; if (da < -Math.PI) da += 2 * Math.PI;
  const a = a0 + da * settle(t.getTime() - mid);
  k.save(); k.translate(cx, cy);
  const bg = k.createRadialGradient(0, 0, 0, 0, 0, R); bg.addColorStop(0, "#14120f"); bg.addColorStop(1, "#050504");
  k.fillStyle = bg; k.beginPath(); k.arc(0, 0, R, 0, 7); k.fill();
  k.strokeStyle = "rgba(239,233,216,0.5)"; k.lineWidth = 1;                              // a tick for every ~week
  k.beginPath(); for (let i = 0; i < 52; i++) { const q = i / 52 * 2 * Math.PI; k.moveTo(Math.sin(q) * R * 0.86, -Math.cos(q) * R * 0.86); k.lineTo(Math.sin(q) * R * 0.97, -Math.cos(q) * R * 0.97); } k.stroke();
  // solstices (long ticks, top and bottom) and equinoxes (diamonds, left and right)
  k.strokeStyle = MECH_IVORY; k.lineWidth = Math.max(1.5, 2 * u); k.beginPath();
  for (const q of [0, Math.PI]) { k.moveTo(Math.sin(q) * R * 0.66, -Math.cos(q) * R * 0.66); k.lineTo(Math.sin(q) * R * 0.97, -Math.cos(q) * R * 0.97); } k.stroke();
  k.fillStyle = MECH_IVORY;
  for (const q of [Math.PI / 2, -Math.PI / 2]) { const x = Math.sin(q) * R * 0.8, d = R * 0.12; k.beginPath(); k.moveTo(x - d, 0); k.lineTo(x, -d); k.lineTo(x + d, 0); k.lineTo(x, d); k.closePath(); k.fill(); }
  k.fillStyle = MECH_LABEL; k.font = mfont(700, R * 0.3); k.textAlign = "center"; k.textBaseline = "middle";
  k.fillText("JUN", 0, -R * 0.47); k.fillText("DEC", 0, R * 0.47);
  // the cam: an eccentric lobe on the year's shaft, with its pointer
  k.rotate(a);
  k.fillStyle = "#3a3733"; k.beginPath(); k.ellipse(0, -R * 0.1, R * 0.2, R * 0.3, 0, 0, 7); k.fill();
  k.strokeStyle = MECH_RED; k.lineWidth = Math.max(1.5, 2 * u); k.beginPath(); k.moveTo(0, 0); k.lineTo(0, -R * 0.92); k.stroke();
  k.fillStyle = MECH_RED; k.beginPath(); k.arc(0, -R * 0.92, Math.max(1.8, 2.6 * u), 0, 7); k.fill();
  k.fillStyle = "#e8e0cc"; k.beginPath(); k.arc(0, 0, Math.max(1.5, 2.4 * u), 0, 7); k.fill();
  k.restore();
  k.strokeStyle = "#5e5b55"; k.lineWidth = Math.max(1.5, 2 * u); k.beginPath(); k.arc(cx, cy, R, 0, 7); k.stroke();
}

// ---- what the side columns show
const tzFmt = {};
function zoneHM(t, tz) {                           // hour and minute on the wall clock of a named zone
  const f = tzFmt[tz] || (tzFmt[tz] = new Intl.DateTimeFormat("en-US", { timeZone: tz, hourCycle: "h23", hour: "numeric", minute: "numeric" }));
  const p = {}; for (const x of f.formatToParts(t)) p[x.type] = x.value;
  return [(+p.hour) % 24, +p.minute];
}
const MECH_CITIES = [["LONDON", "Europe/London"], ["TOKYO", "Asia/Tokyo"], ["SYDNEY", "Australia/Sydney"]];
// home's zone: the site's (set on the phone page), else the browser's own; its clock is named for the zone's city
function homeZone() { let z = ""; try { z = Intl.DateTimeFormat().resolvedOptions().timeZone; } catch (e) { /* no zone name */ } return localTZ() || z || "UTC"; }
const zoneCity = (tz) => tz.split("/").pop().replace(/_/g, " ").toUpperCase();
// sunrise and sunset at home on the site's day (the sun's upper edge on the horizon, -0.833 deg), found by
// walking the day in 2-minute steps once a day; null with no home set. rise/set: ms, or null when the sun
// does not cross that day; len: hours of daylight.
let sunDay = { key: "", v: null };
function mechSunTimes(t) {
  const h = SITE.home;
  if (!h || !isFinite(h.lat) || !isFinite(h.lon) || h.lat === null || h.lat === "") return null;
  const mid = localMidnightMs(t), key = [mid, h.lat, h.lon].join();
  if (sunDay.key === key) return sunDay.v;
  const la = h.lat * DEG, lo = h.lon * DEG, h0 = Math.sin(-0.833 * DEG);
  const alt = (ms) => { const s = sunPosition(new Date(ms)); return Math.sin(la) * Math.sin(s.lat) + Math.cos(la) * Math.cos(s.lat) * Math.cos(lo - s.lon) - h0; };
  let rise = null, riseM = 0, set = null, prev = alt(mid);
  const upAtStart = prev > 0;
  // a rise is looked for through the site's day (25 h: a DST day); the set that ends it, for a day after that rise.
  // A set before the day's rise ended yesterday's daylight and is not today's.
  for (let m = 2; set === null && (rise === null ? m <= 1500 : m <= riseM + 1440); m += 2) {
    const ms = mid + m * 60000, a = alt(ms), x = ms - 120000 * a / (a - prev || 1);
    if (prev <= 0 && a > 0 && rise === null) { rise = x; riseM = m; }
    else if (prev > 0 && a <= 0 && rise !== null) set = x;
    prev = a;
  }
  const len = rise === null ? (upAtStart ? 24 : 0) : set === null ? 24 : (set - rise) / 3600e3;      // no crossing at all: the sun stays up, or stays down
  sunDay = { key, v: { rise, set, len } };
  return sunDay.v;
}
// The space station, while its orbit layer is on: where it is, and the minutes until it next climbs 10 degrees
// above home's horizon (0 while it is up; null with no home, in fast-forward, or with no pass in two days).
let passMemo = { key: "", from: 0, rise: null, until: 0 };
function mechNextPass(rec, t) {
  const h = SITE.home;
  if (!h || !isFinite(h.lat) || !isFinite(h.lon) || h.lat === null || h.lat === "" || S.timeMode === "fast") return null;
  const key = [rec.satnum, h.lat, h.lon].join(), ms = t.getTime();
  if (passMemo.key !== key || ms > passMemo.until || ms < passMemo.from) {
    const gd = { latitude: h.lat * DEG, longitude: h.lon * DEG, height: 0 };
    const up = (at) => {
      const d = new Date(at), pv = satellite.propagate(rec, d);
      return !!(pv && pv.position) && satellite.ecfToLookAngles(gd, satellite.eciToEcf(pv.position, satellite.gstime(d))).elevation > 10 * DEG;
    };
    let rise = null, set = null;
    for (let at = ms; at < ms + 48 * 3600e3 && set === null; at += 30000) { const u = up(at); if (rise === null) { if (u) rise = at; } else if (!u) set = at; }
    passMemo = { key, from: ms, rise, until: rise === null ? ms + 3600e3 : set === null ? rise + 600e3 : set };
  }
  return passMemo.rise === null ? null : Math.max(0, Math.ceil((passMemo.rise - ms) / 60000));
}
function mechIss(t) {
  if (typeof satellite === "undefined") return null;
  const s = satList().find((x) => x.key === "iss"), p = s && satAt(s.rec, t);
  if (!p) return null;
  return { lat: p.lat / DEG, lon: mod(p.lon + 180, 360) - 180, next: mechNextPass(s.rec, t) };
}
function mechSideData(t) {
  const wp = wallParts(t), tz = homeZone(), moon = moonPosition(t), sun = sunPosition(t), st = mechSunTimes(t);
  const clocks = [{ name: zoneCity(tz), key: "home", h12: !S.h24, hm: [wp.h, wp.mi], home: true }];
  if (S.utc && tz !== "UTC") clocks.push({ name: "UTC", key: "utc", h12: !!S.utc12, hm: [t.getUTCHours(), t.getUTCMinutes()] });
  for (const [name, z] of MECH_CITIES) if (z !== tz) clocks.push({ name, key: z, h12: !S.h24, hm: zoneHM(t, z) });
  const hmOf = (ms) => { if (ms === null) return null; const w = wallParts(new Date(ms + 30000)); return [w.h, w.mi]; };      // null: the sun does not rise (or set) that day
  return { clocks, frame: mechClicks(t).n, day: wp.d, moon: { illum: moon.illum, waxing: moon.waxing, lat: moon.lat },
    sun: st && { rise: hmOf(st.rise), set: hmOf(st.set), len: [Math.floor(st.len + 1 / 120), Math.floor((st.len + 1 / 120) % 1 * 60)] },
    eot: (mod(meanNoonLon(t) - sun.lon / DEG + 180, 360) - 180) * 4, decl: mechDecl(t), iss: mechIss(t) };
}
const sideKey = (d) => JSON.stringify([d.clocks.map((c) => [c.name, c.h12, c.hm]), d.frame, d.day, Math.round(d.moon.illum * 100), d.moon.waxing, Math.round(d.moon.lat / DEG * 2), d.sun,
  d.eot.toFixed(1), (d.decl / DEG).toFixed(1), d.iss && [Math.round(d.iss.lat), Math.round(d.iss.lon), d.iss.next], layout.vw, layout.vh, layout.mapW, layout.mapH, S.h24, view.v0, view.dv]);
const CLK24 = [DIG(3), DIG(10), DIG(6), DIG(10)], CLK12 = [["", "1"], DIG(10), DIG(6), DIG(10)];
// latitude down the film's right edge, with the sun's (the red pointer) and the moon's (the small crescent)
function paintLatScale(k, x, d) {
  const s = layout.mech.g.u, y0 = layout.mapY, y1 = layout.mapY + layout.mapH, inside = (y) => y >= y0 && y <= y1;
  k.fillStyle = "rgba(239,233,216,0.45)"; k.fillRect(x, y0, 1, y1 - y0);
  k.font = mfont(700, 10 * s); k.textAlign = "left"; k.textBaseline = "middle";
  for (let la = -85; la <= 85; la += 5) {
    const y = latToY(la * DEG), big = la % 30 === 0;
    if (!inside(y)) continue;
    k.fillStyle = big ? MECH_IVORY : "rgba(239,233,216,0.5)"; k.fillRect(x, y - 0.5, (big ? 8 : la % 15 === 0 ? 6 : 3) * s, 1);
    if (big) { k.fillStyle = MECH_LABEL; k.fillText(String(Math.abs(la)), x + 9.5 * s, y + 0.5); }
  }
  const ym = latToY(d.moon.lat), ys = latToY(d.decl);
  if (inside(ym)) { k.fillStyle = "#cfc8b6"; k.beginPath(); k.arc(x + 4 * s, ym, 4 * s, 0, 7); k.fill(); k.fillStyle = "#15120f"; k.beginPath(); k.arc(x + 5.5 * s, ym, 3 * s, 0, 7); k.fill(); }
  if (inside(ys)) { k.fillStyle = MECH_RED; k.beginPath(); k.moveTo(x - s, ys); k.lineTo(x + 9 * s, ys - 5.5 * s); k.lineTo(x + 9 * s, ys + 5.5 * s); k.closePath(); k.fill(); }
}
// Everything in the two columns but the seconds wheel. Painted only when something in them changes, and for
// the length of a wheel's roll after that.
function paintSides(k, d, t, nowMs, snap, sd) {
  const g = layout.mech.g, s = g.u, lx = sd.lcx, rx = sd.rcx;
  // left: the sky
  sideLabel(k, "SECONDS", lx, 30 * s);
  sideLabel(k, "MOON", lx, 178 * s); paintMoonDisc(k, lx, 228 * s, 34 * s, d.moon);
  sideNote(k, Math.round(d.moon.illum * 100) + "% " + (d.moon.waxing ? "WAXING" : "WANING"), lx, 288 * s);
  if (d.sun) {
    const h12 = !S.h24, sfx = h12 ? "12" : "24", syms = h12 ? CLK12 : CLK24;      // 12-hour: no AM/PM here (sunrise is the morning one)
    const sunDrum = (y, label, key, hm) => {                 // a day with no sunrise (or no sunset) shows no time for it
      if (hm) sideDrum(k, lx, y, label, key + sfx, syms, clockDigits(hm[0], hm[1], h12).d, 1, nowMs, snap);
      else { sideLabel(k, label, lx, y); sideNote(k, d.sun.len[0] >= 24 ? "SUN STAYS UP" : "NONE TODAY", lx, y + 34 * s); }
    };
    sunDrum(334 * s, "SUNRISE", "rise", d.sun.rise); sunDrum(424 * s, "SUNSET", "set", d.sun.set);
    sideDrum(k, lx, 514 * s, "DAYLIGHT", "len", CLK24, clockDigits(d.sun.len[0], d.sun.len[1], false).d, 1, nowMs, snap);
  }
  sideLabel(k, "SUNDIAL", lx, 624 * s); paintEot(k, lx, 676 * s, 42 * s, d.eot);
  sideNote(k, (d.eot < 0 ? "−" : "+") + Math.abs(d.eot).toFixed(1) + " MIN", lx, 738 * s, MECH_IVORY);
  sideLabel(k, "SEASON", lx, 790 * s); paintSeason(k, lx, 846 * s, 46 * s, g.iu, t);
  sideNote(k, (d.decl < 0 ? "−" : "+") + Math.abs(d.decl / DEG).toFixed(1) + "° DECL.", lx, 912 * s, MECH_IVORY);
  // right: the earth. Home's clock first, then UTC and the cities
  let y = 30 * s;
  for (const c of d.clocks) {
    const cd = clockDigits(c.hm[0], c.hm[1], c.h12), ap = c.h12 ? (cd.pm ? "PM" : "AM") : "";
    sideDrum(k, rx, y, c.name, c.key + (c.h12 ? "12" : "24"), c.h12 ? CLK12 : CLK24, cd.d, 1, nowMs, snap, c.home ? MECH_RED : null);
    if (c.home) sideNote(k, ap ? "HOME · " + ap : "HOME", rx, y + 66 * s); else if (ap) sideNote(k, ap, rx, y + 66 * s);
    y += (c.home ? 106 : ap ? 100 : 88) * s;
  }
  y += 22 * s;
  sideDrum(k, rx, y, "FRAME", "frame", [DIG(10), DIG(10), DIG(10), DIG(10)], String(d.frame).padStart(4, "0").slice(-4).split("").map(Number), -1, nowMs, snap);
  sideNote(k, "OF " + Math.round(layout.mapW) + " A DAY", rx, y + 66 * s); y += 112 * s;
  if (d.iss) {
    const la = Math.min(99, Math.round(Math.abs(d.iss.lat))), lo = Math.min(180, Math.round(Math.abs(d.iss.lon)));
    sideDrum(k, rx, y, "ISS LAT", "ilat", [DIG(10), DIG(10), ["N", "S"]], [Math.floor(la / 10), la % 10, d.iss.lat < 0 ? 1 : 0], -1, nowMs, snap); y += 88 * s;
    sideDrum(k, rx, y, "ISS LON", "ilon", [DIG(2), DIG(10), DIG(10), ["E", "W"]], [Math.floor(lo / 100), Math.floor(lo / 10) % 10, lo % 10, d.iss.lon < 0 ? 1 : 0], -1, nowMs, snap); y += 88 * s;
    if (d.iss.next !== null) {
      const hr = Math.min(99, Math.floor(d.iss.next / 60)), mi = d.iss.next % 60;
      sideDrum(k, rx, y, "NEXT PASS", "ipass", [DIG(10), DIG(10), DIG(6), DIG(10)], [Math.floor(hr / 10), hr % 10, Math.floor(mi / 10), mi % 10], 1, nowMs, snap);
      sideNote(k, d.iss.next ? "HR : MIN" : "OVERHEAD", rx, y + 66 * s);
    }
  }
  paintLatScale(k, sd.WR + 5 * s, d);
}
const mside = { sec: -1, key: "", settled: false, d: null };
const sideRolling = (nowMs) => Object.values(msw).some((ws) => wheelsRolling(ws, nowMs));
function mechSides(k, t, nowMs, snap, sd) {
  const s = layout.mech.g.u, sec = Math.floor(t.getTime() / 1000);
  if (sec !== mside.sec || !mside.d || mechClicks(t).n !== mside.d.frame) {       // what they show is worked out once a second, and at once when the film clicks
    mside.sec = sec; mside.d = mechSideData(t);
    const key = sideKey(mside.d);
    if (key !== mside.key) { mside.key = key; mside.settled = false; }
  }
  if (!mside.settled) {
    k.clearRect(0, 0, sd.WL, layout.vh); k.clearRect(sd.WR, 0, layout.vw - sd.WR, layout.vh);
    paintSides(k, mside.d, t, nowMs, snap, sd);
    mside.settled = !sideRolling(nowMs);            // asked after the paint (a changed wheel starts its roll inside it): a late tick still paints the wheels at rest
  }
  k.clearRect(sd.lcx - 54 * s, 36 * s, 108 * s, 108 * s);
  paintSecondsWheel(k, sd.lcx, 90 * s, 46 * s, t);
}

function mechTick(ts) {
  if (!isMech() || !layout.mech || !mctx || !mcv.width) return;
  if (ts - (mechTick.last || 0) < 48) return;
  mechTick.last = ts;
  const k = mctx, g = layout.mech.g, u = g.iu, t = now(), nowMs = rollNow(), sd = mechSide();
  k.setTransform(layout.dpr, 0, 0, layout.dpr, 0, 0);
  k.clearRect(sd.WL, sd.bot, sd.WR - sd.WL, layout.vh - sd.bot);
  if ("letterSpacing" in k) k.letterSpacing = "0px";
  const W = mechWheels(), snap = S.timeMode === "fast", wp = wallParts(t);
  const lc = clockDigits(wp.h, wp.mi, !S.h24), h12 = !S.h24;
  lc.d.forEach((v, i) => wheelSet(W.time[i], v, nowMs, snap));
  wheelSet(W.ap, lc.pm ? 1 : 0, nowMs, snap);
  wheelSet(W.dow, wp.wd, nowMs, snap); wheelSet(W.mon, wp.mo - 1, nowMs, snap);
  wheelSet(W.day[0], Math.floor(wp.d / 10), nowMs, snap); wheelSet(W.day[1], wp.d % 10, nowMs, snap);
  String(wp.y).padStart(4, "0").split("").forEach((c, i) => wheelSet(W.year[i], +c, nowMs, snap));
  // the bottom row: its groups spread evenly between the inside edges of the drums (drawn from the film's lower edge down)
  const hh = 52 * u, hy = 24 * u, ly = hy - 6 * u, wh = 42 * u, fs = 32 * u, bz = Math.max(1.5, 2.6 * u), pad = 4 * u, cgap = 9 * u;
  const L = mechClusters(g, ...mechRow());
  k.save(); k.translate(0, sd.bot);
  // 1. time: four digit wheels round a colon (and AM/PM in 12-hour)
  { const gx = L.x.time;
    housing(k, gx, hy, L.w.time, hh, u); engrave(k, "TIME", gx, ly, u);
    let wx = gx + bz + pad; const wy = hy + (hh - wh) / 2;
    for (let i = 0; i < 4; i++) {
      wx += paintWheel(k, W.time[i], wx, wy, wh, fs, nowMs) + 1.5;
      if (i === 1) {
        k.fillStyle = MECH_IVORY; k.font = mfont(700, fs); k.textAlign = "center"; k.textBaseline = "middle"; k.fillText(":", wx + cgap / 2 - 0.5, wy + wh / 2 - 1.5 * u); wx += cgap;
      }
    }
    if (h12) { wx += cgap - 1.5; paintWheel(k, W.ap, wx, wy, wh, fs, nowMs); } }
  // 2. date: weekday and month on lettered wheels, day and year on number wheels
  { const gx = L.x.date;
    housing(k, gx, hy, L.w.date, hh, u); engrave(k, "DATE", gx, ly, u);
    let wx = gx + bz + pad; const wy = hy + (hh - wh) / 2;
    wx += paintWheel(k, W.dow, wx, wy, wh, fs, nowMs) + 1.5 + cgap / 2;
    wx += paintWheel(k, W.mon, wx, wy, wh, fs, nowMs) + cgap + 1.5;
    for (const w of W.day) wx += paintWheel(k, w, wx, wy, wh, fs, nowMs) + 1.5;
    wx += cgap;
    for (const w of W.year) wx += paintWheel(k, w, wx, wy, wh, fs, nowMs) + 1.5; }
  // 3. how far the day/night line has travelled this year: whole miles, the right-hand wheel creeping
  if (L.x.odo !== undefined) { const gx = L.x.odo, yr = Date.UTC(new Date(t).getUTCFullYear(), 0, 1), miles = MILES_EQUATOR * (t.getTime() - yr) / 864e5;
    housing(k, gx, hy, L.w.odo, hh, u); engrave(k, "NIGHT LINE TRAVEL", gx, ly, u);
    let wx = gx + bz + pad; const wy = hy + (hh - wh) / 2, dw = { w: 24, n: 10, syms: DIG(10), fk: 1 };
    for (let i = 6; i >= 0; i--) {
      const q = miles / 10 ** i, f = q - Math.floor(q), v = i === 0 ? miles : Math.floor(q) + clamp(f * 10 - 9, 0, 1);
      wx += paintWheel(k, dw, wx, wy, wh, fs, nowMs, v) + 1;
    }
    k.fillStyle = MECH_MUTED; k.font = mfont(700, 14.5 * u); k.textAlign = "left"; k.textBaseline = "middle"; spaced(k, 1.5 * u); k.fillText("MI", wx + 6 * u, wy + wh / 2); spaced(k, 0); }
  k.restore();
  mechSides(k, t, nowMs, snap, sd);                 // the two side columns
}

// ---------- night mode (screen dimming) ----------
function nightDim(sun, t) {
  let on = S.nightMode === "manual";
  if (S.nightMode === "auto") {
    const h = SITE.home;
    if (h && isFinite(h.lat)) {          // on from sunset to sunrise at home: cos(zenith) below sin(-0.833 deg), the sun's upper limb on the horizon (refraction included)
      const la = h.lat * DEG, lo = h.lon * DEG;
      on = Math.sin(la) * Math.sin(sun.lat) + Math.cos(la) * Math.cos(sun.lat) * Math.cos(lo - sun.lon) < -0.0145;
    } else { const hr = +new Intl.DateTimeFormat("en-US", { hour: "numeric", hourCycle: "h23", timeZone: localTZ() }).format(t); on = hr >= 22 || hr < 6; }
  }
  $("dim").style.opacity = on ? (S.nightStrength / 100).toFixed(2) : "0";
}

// ---------- frame ----------
let drawQueued = false;
function requestDraw() { if (!drawQueued) { drawQueued = true; requestAnimationFrame(() => { drawQueued = false; draw(); }); } }
function draw() {
  if (!texBase || !texLights) return;
  const t = now(), sun = sunPosition(t), moon = moonPosition(t);
  drawnMinute = Math.floor(t.getTime() / 60000); drawnSig = drawSig();      // what loop() compares with, to know when a draw is due
  const shape = sunShape(t, sun);           // the sun as the plate's day/night line and the sun marker see it; everything else gets `sun`
  if (view.classic) computeView();          // classic motion: the map follows the clock
  drawGL(t, shape, moon);
  const c = overlay.getContext("2d");
  c.setTransform(layout.dpr, 0, 0, layout.dpr, 0, 0);
  c.clearRect(0, 0, layout.vw, layout.vh);
  drawHeader(c, t);
  if (isMech()) { drawWell(c); drawFilm(c); }
  c.save(); c.beginPath();
  if (isMech()) c.roundRect(layout.mapX, layout.mapY, layout.mapW, layout.mapH, layout.mech.g.radius); else c.rect(layout.mapX, layout.mapY, layout.mapW, layout.mapH);
  c.clip();
  drawLayerVectors(c, t);        // layers.js: shapes + points
  drawSky(c, t, shape, moon);    // sky.js: analemma, moon, sun, orbits, home, pins (it uses the sun only for the marker)
  c.restore();
  drawCallsign(c);               // sky.js: anywhere on the screen, not clipped to the map
  if (isMech()) { drawRollers(c); drawDeck(c); }  // the film curving away at its two ends, then the deck plate: over everything drawn on the film
  if (!isMech()) drawClocks(t);  // Mechanical mode reads the time off its odometers
  nightDim(sun, t);          // display clock, so manual / fast-forward time dims too
  document.body.classList.toggle("gray", !!S.gray);
}
// Nothing animated: a pixel can change only as the sun moves (the day/night line, the sun marker, the analemma's ring: 360
// degrees a day, so worldPx() / 86400 px a second, more on a zoomed map) or as the clock text changes. So the map is drawn
// when the sun has moved half a pixel, but at most every 10 s on the world map, never slower than the old once a second,
// and at once when the displayed minute turns. Seconds on the clock and Mechanical mode (its belt and wheels) stay at 1 s.
const IDLE_MAX_MS = 10000, IDLE_SUN_PX = 0.5;
function idleMs() {
  if (S.seconds || isMech()) return 1000;
  return clamp(IDLE_SUN_PX * 86400000 / (worldPx() * layout.dpr), 1000, IDLE_MAX_MS);
}
// Everything a draw reads that is not time and not announced by requestDraw(): checked once a second, as the old
// loop's redraw would have caught it, so a state change that forgot to ask for a frame shows within a second too.
const drawSig = () => JSON.stringify(S) + "|" + layout.vw + "x" + layout.vh + "|" + layout.dpr;
let lastFrame = 0, lastSigAt = 0, drawnMinute = NaN, drawnSig = "", wasAnimated = false;
function loop(ts) {
  const mechClick = isMech() && mechPoll(ts);               // the belt or the cam just clicked: draw now, then at full pace while it settles
  const animated = animActive() || orbitsActive() || S.timeMode === "fast" || mechRolling() || fading();      // (a base map cross-fade at full pace too)
  const interval = animated ? 1000 / 30 : idleMs();
  if (isMech()) mechTick(ts);                               // the film margin's instruments, on their own small canvas
  let due = mechClick || ts - lastFrame >= interval - 2 || (wasAnimated && !animated)      // (the last frame after an animation ends)
    || (!animated && Math.floor(now().getTime() / 60000) !== drawnMinute);
  if (!due && ts - lastSigAt >= 1000) { lastSigAt = ts; due = drawSig() !== drawnSig; }
  wasAnimated = animated;
  if (due) {
    lastFrame = lastSigAt = ts;
    draw();
    stepAnimations(now(), ts);     // anim.js: particles, strikes, ripples on the #anim canvas
  }
  requestAnimationFrame(loop);
}

// ---------- reacting to settings ----------
function settingsChanged() {
  computeView(); computeLayout();         // (computeLayout applies the display mode)
  ensureTextures().catch((e) => fail(e.message));
  syncLayers();
  resetAnimations();
  scheduleTimers();
  applyTextStyles();
  if (typeof updatePip === "function") updatePip();      // sky.js: the ISS view makes room for the clocks
  if (!$("menu").hidden) renderMenu();
  requestDraw();
}
function creditParts() {
  const fx = SETS && mapChoice(S, SETS), set = SETS && (SETS.sets[fx.set] || {});
  const mode = set && set.modes && set.modes[fx.mode];
  const parts = [mode && mode.credit, set && set.credit].concat(activeLayers().map((l) => l.credit)).filter(Boolean);
  if (isMech() && pinsOn) parts.push(MECH_PLACES_CREDIT);       // the pinpricks are Natural Earth data: credited while they are what is drawn
  return [...new Set(parts)];
}
function renderCredit() {
  $("credit").textContent = creditParts().join(" · ");
  creditDirty = true; requestDraw();
}

// demonstration mode, profile rotation, daily reload
let timers = [];
function scheduleTimers() {
  timers.forEach(clearInterval); timers = [];
  if (S.autocycle !== "off") {
    timers.push(setInterval(() => {
      // the demo's map is shown, never saved: it goes in as a one-off override (like ?mode=), so persistable() keeps the saved map
      if (S.autocycle === "cycle") {
        const modes = Object.keys(SETS.sets[S.set].modes);
        overrideSetting("mode", modes[(modes.indexOf(S.mode) + 1) % modes.length]);
      } else {
        const ids = ["world", ...(SETS.zooms || []).map((z) => z.id)];
        overrideSetting("zoom", ids[(ids.indexOf(S.zoom) + 1) % ids.length]);
      }
      computeView(); computeLayout(); ensureTextures(); syncLayers(); resetAnimations(); requestDraw();
    }, Math.max(30, +S.autocycleSec || 30) * 1000));   // a stale or hand-edited doc must not thrash the kiosk
  }
  if (S.profileRotate > 0 && Object.keys(PRESETS).length) {
    timers.push(setInterval(() => {
      const names = Object.keys(PRESETS);
      applyPreset(names[(names.indexOf(S.profile) + 1) % names.length]);
    }, Math.max(1, +S.profileRotate || 1) * 60000));
  }
}
function applyPreset(name) {
  const p = PRESETS[name];
  if (!p) return;
  S.profile = name;
  S.layers = clone(p.layers || {});
  if (p.sets) S.layerSets = clone(p.sets);
  saveSettings(); settingsChanged();
}
const BOOTED = Date.now();
// hour and minute on the wall clock of the site's zone (the browser's own when none is set)
function wallHM(d) {
  const p = zoneHM(d, localTZ());
  return { h: p[0], m: p[1] };
}
setInterval(() => {
  const d = new Date(), w = wallHM(d);
  if (S.dailyReload && w.h === 3 && w.m === 0 && Date.now() - BOOTED > 3600e3) reloadPage();
}, 30000);
// Reload the page, but first close the ISS video and give the browser a moment to let go of it. A UC Cast
// (Android WebView) that reloaded with the video still playing came back with the video downloading but never
// drawn (a black box) until the whole browser was restarted: the old player kept the device's video decoder.
let RELOADING = false;
function reloadPage() {
  if (RELOADING) return;
  RELOADING = true;
  const f = document.getElementById("pip"), v = f && f.querySelector("iframe");
  if (v) v.src = "about:blank";
  if (f) f.remove();
  setTimeout(() => location.reload(), 2000);
}

// ---------- boot ----------
// An error while the page starts (the server is down, a half-sent file) is tried again after 5 s, then 10 s ... up to 5 min,
// so a display left alone comes back by itself and a permanent error stays quiet. What is wired once (listeners, loop,
// timers) is wired once, however many tries it takes.
let bootTries = 0, glReady = false;
const WIRED = new Set();
function once(name, fn) { if (!WIRED.has(name)) { WIRED.add(name); fn(); } }
async function main() {
  if (PARAMS.has("kiosk")) document.body.classList.add("kiosk");
  lsSet("terracron.display", DISPLAY);
  try {
    SETS = await (await fetch("assets/sets.json", { cache: "no-cache" })).json();
    DEFAULTS.set = SETS.default.set; DEFAULTS.mode = SETS.default.mode;
    loadLocalSettings();
    if (!SETS.sets[S.set]) { S.set = SETS.default.set; S.mode = SETS.default.mode; }
    await serverLoad();                         // live.js: settings/site/presets from the server when reachable
    lastServerDoc = clone(S);                   // what a later push is compared with (before the URL overrides go on)
    for (const k of ["zoom", "mode", "set", "line", "twilight", "greyline", "blend", "lightsCurve", "activeLayers", "displayMode"]) if (PARAMS.has(k)) overrideSetting(k, PARAMS.get(k));
    for (const k of ["moon", "analemma", "gray", "slim"]) if (PARAMS.has(k)) overrideSetting(k, PARAMS.get(k) !== "0");
    for (const k of ["shipping", "aero", "pollution", "population", "dark", "lights", "center"]) if (PARAMS.has(k)) overrideSetting(k, +PARAMS.get(k));
    if (PARAMS.has("time")) { overrideSetting("timeMode", "manual"); overrideSetting("manualTime", PARAMS.get("time")); }
    resetClock();
    if (!glReady) { if (!initGL()) return; glReady = true; }
    computeView(); computeLayout(); applyTextStyles();
    await ensureTextures();
    draw();
    once("resize", () => window.addEventListener("resize", () => { computeView(); computeLayout(); resetAnimations(); requestDraw(); }));
    await fetchManifest();
    if (PARAMS.has("layers")) {                 // e.g. ?layers=precip-radar,temperature — kiosk presets and screenshots
      const lay = {};
      for (const id of PARAMS.get("layers").split(",").filter(Boolean)) { if (REMOVED_LAYER_IDS.has(id)) continue; const slug = canonLayerId(id); lay[slug] = layerDefault(slug); }
      overrideSetting("layers", lay);
      await syncLayers();
    }
    once("manifest", () => setInterval(fetchManifest, MANIFEST_EVERY_MS));
    scheduleTimers();
    once("live", liveConnect);                  // live.js
    once("loop", () => requestAnimationFrame(loop));
    once("hint", () => setTimeout(() => $("hint").classList.add("gone"), 8000));
    await waitForLayerTextures();
    draw();
    window.TERRACRON_READY = true;
    bootTries = 0; $("error").hidden = true;
  } catch (e) {
    const wait = Math.min(5 * 2 ** bootTries++, 300);
    fail("TerraCron failed to start: " + e.message + " (trying again in " + wait + " s)"); console.error(e);
    setTimeout(main, wait * 1000);
  }
}
