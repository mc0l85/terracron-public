#!/usr/bin/env node
// Self-test for wave 2 lane D1 (display core: settings and shader) in web/app.js and web/schema.js
// (run: node tools/test_wave2_d1.js). Same approach as test_wave1_a.js: the scripts load unchanged into
// a vm with browser stubs; the map canvas hands out a recording WebGL2 stub, so the uniforms a frame sets
// and the textures it binds and deletes can be read back (no GPU: the GLSL is checked only as text).
"use strict";
process.env.TZ = "UTC";
const vm = require("vm"), fs = require("fs"), path = require("path");
const WEB = path.join(__dirname, "..", "web");

function recGL() {                                     // WebGL2 stand-in: uniforms set, textures bound / deleted
  const set = {}, calls = [], bound = {}, deleted = [];
  let unit = "TEXTURE0", nTex = 0;
  const impl = {
    getUniformLocation: (p, n) => ({ n }),
    getShaderParameter: () => true, getProgramParameter: () => true,
    createTexture: () => ({ id: ++nTex }), createBuffer: () => ({}), createProgram: () => ({}), createShader: () => ({}),
    activeTexture: (u) => { unit = u; },
    bindTexture: (k, t) => { bound[unit] = t; },
    deleteTexture: (t) => { deleted.push(t); },
  };
  const gl = new Proxy({}, {
    get: (t, k) => {
      if (k in impl) return impl[k];
      if (typeof k === "string" && /^[A-Z_0-9]+$/.test(k)) return k;
      if (typeof k === "string" && k.startsWith("uniform")) return (loc, ...v) => { if (loc) set[loc.n] = v.length === 1 ? v[0] : v; };
      return (...a) => { calls.push(k); return {}; };
    },
  });
  return { gl, set, calls, bound, deleted };
}

function load(search, opts = {}) {
  const store = {}, timers = [], intervals = [], els = {}, puts = [];
  const G = recGL();
  const h = { store, intervals, els, gl: G, puts, serverDoc: opts.serverDoc || {} };
  const el = () => new Proxy(function () {}, {
    get: (t, k) => (k === "style" || k === "classList" ? new Proxy({}, { get: () => () => {}, set: () => true }) : () => el()),
    set: () => true,
  });
  const json = (o) => ({ ok: true, status: 200, json: async () => o });
  const fetch = async (url, o) => {
    if (o && o.method === "PUT") { puts.push(JSON.parse(o.body)); return json({}); }
    if (url.startsWith("assets/sets.json")) return json({ default: { set: "a", mode: "b" }, sets: { a: { modes: { b: {} } } }, zooms: [] });
    if (url.startsWith("api/settings/")) return json(JSON.parse(JSON.stringify(h.serverDoc)));
    return json({});
  };
  const byId = (id) => {
    if (id in els) return els[id];
    if (id === "map") return { getContext: () => G.gl };
    return el();
  };
  const ctx = vm.createContext({
    console, URLSearchParams, URL, AbortController, fetch,
    location: { search, origin: "http://test", reload() { h.reloaded = true; } },
    localStorage: { getItem: (k) => (k in store ? store[k] : null), setItem: (k, v) => { store[k] = String(v); } },
    document: { getElementById: byId, createElement: () => el(), body: el(), addEventListener() {} },
    window: { addEventListener() {}, innerHeight: 1080, matchMedia: opts.matchMedia }, navigator: {}, EventSource: function () {},
    setInterval(fn, ms) { intervals.push({ fn, ms }); return intervals.length; }, clearInterval() {}, requestAnimationFrame() {},
    setTimeout(fn) { timers.push(fn); return timers.length; },
    clearTimeout(id) { if (id > 0) timers[id - 1] = null; },
    performance: { now: () => h.clock || 0 },
  });
  for (const f of ["ids.js", "styles.js", "schema.js", "common.js", "app.js", "layers.js", "sky.js", "anim.js", "live.js"]) {
    vm.runInContext(fs.readFileSync(path.join(WEB, f), "utf8"), ctx, { filename: f });
  }
  h.run = (code) => vm.runInContext(code, ctx);
  h.J = (code) => JSON.parse(h.run(`JSON.stringify(${code})`));
  h.tick = async () => { for (let i = 0; i < 6; i++) await new Promise((r) => setImmediate(r)); };
  return h;
}

let bad = 0;
function check(name, ok, detail) {
  if (!ok) bad++;
  console.log((ok ? "ok   " : "FAIL ") + name + (!ok && detail !== undefined ? ` (${detail})` : ""));
}

// ---- D1-1: scroll / center / centerHome are real defaults (they were inside a // comment) -----------
function testMapDefaults() {
  const h = load("?display=main");
  const D = h.J("DEFAULTS");
  check("D1-1: DEFAULTS.scroll === \"classic\"", D.scroll === "classic", D.scroll);
  check("D1-1: DEFAULTS.center === 0", D.center === 0, D.center);
  check("D1-1: DEFAULTS.centerHome === false", D.centerHome === false, D.centerHome);
  const src = fs.readFileSync(path.join(WEB, "schema.js"), "utf8");
  check("D1-1: no setting key is left inside a // comment on the map lines", !/\/\/[^\n]*\bscroll: "classic"/.test(src));
  // a saved document without the three keys: the fixed map centres on 0, not on NaN
  h.run('S = mergeSettings(DEFAULTS, { scroll: "fixed" }); layout.vw = 1920; layout.vh = 1080; computeView()');
  check("D1-1: a fixed map saved without a centre gets centre 0 (u0 a number)", h.run("view.u0") === 0, h.run("view.u0"));
}

// ---- D1-2: a server push keeps the URL overrides whose key the server did not change -----------------
async function boot(search, doc) {
  const h = load(search, { serverDoc: doc });
  h.run(`settingsChanged = () => {}; initGL = () => true; computeView = () => {}; computeLayout = () => {};
         applyTextStyles = () => {}; ensureTextures = async () => {}; draw = () => {}; fetchManifest = async () => {};
         syncLayers = async () => {}; scheduleTimers = () => {}; liveConnect = () => {};
         waitForLayerTextures = async () => {}; layerDefault = () => 80;`);
  await h.run("main()"); await h.tick();
  return h;
}
async function testServerPushKeepsOverrides() {
  const doc = { dark: 40, line: "normal", timeMode: "live", greyline: "color" };
  const h = await boot("?display=main&time=2026-03-20T12:00&line=soft", doc);
  const eff = () => h.J("[S.timeMode, S.manualTime, S.line]");
  check("D1-2: boot applies ?time= and ?line=", JSON.stringify(eff()) === '["manual","2026-03-20T12:00","soft"]', JSON.stringify(eff()));
  const push = (d) => h.run(`applySettings(${JSON.stringify(d)}, true)`);
  push(doc); push(doc);
  check("D1-2: the same document pushed twice keeps both overrides", JSON.stringify(eff()) === '["manual","2026-03-20T12:00","soft"]', JSON.stringify(eff()));
  check("D1-2: ... and the server's other values are taken", h.run("S.dark") === 40, h.run("S.dark"));
  const st = JSON.parse(h.store["terracron.settings.v1"]);
  check("D1-2: what a push stores locally is the server's document, not the overrides", st.line === "normal" && st.timeMode === "live", `${st.line} ${st.timeMode}`);
  let p = h.J("persistable()");
  check("D1-2: persistable() still gives the saved values under the kept overrides", p.line === "normal" && p.timeMode === "live" && p.manualTime === "", `${p.line} ${p.timeMode} ${p.manualTime}`);
  push({ ...doc, line: "hard" });
  check("D1-2: a push that changes line: line follows the server", h.run("S.line") === "hard", h.run("S.line"));
  check("D1-2: ... and the ?time= override stays", h.run("S.timeMode") === "manual" && h.run("S.manualTime") === "2026-03-20T12:00", JSON.stringify(eff()));
  check("D1-2: ... line is no longer an override", !h.run('"line" in URL_OVR') && h.run('"manualTime" in URL_OVR'));
  push({ ...doc, line: "hard", timeMode: "fast" });
  check("D1-2: a push that changes timeMode drops that override (manualTime, unchanged, stays one)", h.run("S.timeMode") === "fast" && !h.run('"timeMode" in URL_OVR'), JSON.stringify(eff()));
  // reset (not from the server) still clears every override
  const h2 = await boot("?display=main&time=2026-03-20T12:00&line=soft", doc);
  h2.run(`applySettings({ ...clone(DEFAULTS) })`);
  check("D1-2: a reset clears every override", h2.run("Object.keys(URL_OVR).length") === 0 && h2.run("S.timeMode") === "live" && h2.run("S.line") === "normal", h2.run("JSON.stringify(URL_OVR)"));
  // no live server at boot: the first push is compared with the settings the page started from
  const h3 = await boot("?display=main&line=soft", {});
  h3.run(`applySettings(${JSON.stringify({ dark: 30 })}, true)`);
  check("D1-2: with no server document at boot, an unchanged key keeps its override on the first push", h3.run("S.line") === "soft", h3.run("S.line"));
}

// ---- D1-3: a base map change cross-fades over 1.2 s in the map shader -----------------------------------
const FADE_SETS = '{ default: { set: "a", mode: "b" }, sets: { a: { lights: "l.png", modes: { b: { url: "b.png" }, c: { url: "c.png" }, d: { url: "d.png" } } } }, zooms: [], overlays: {} }';
function fadeRig(opts) {
  const h = load("?display=main", opts);
  h.clock = 1000;
  h.run(`initGL(); SETS = ${FADE_SETS}; S.set = "a"; S.mode = "b";
    loadTexture = async (u) => { const t = gl.createTexture(); t.url = u; return t; };
    drawCredit = () => {}; layerTexturePasses = () => [];
    layout.vw = 1920; layout.vh = 1080; layout.dpr = 1; layout.mapX = 0; layout.mapY = 60; layout.mapW = 1920; layout.mapH = 1000; canvas.width = 1920; canvas.height = 1080;
    computeView()`);
  h.frame = () => { h.run("drawGL(now(), sunPosition(now()), moonPosition(now()))"); return h.gl.set; };
  h.style = async (m) => { h.run(`S.mode = "${m}"; ensureTextures()`); await h.tick(); };
  return h;
}
async function testCrossFade() {
  const h = fadeRig();
  await h.style("b");
  const first = h.run("texBase.url");
  check("D1-3: first load: no fade (uFade 1, nothing outgoing)", h.frame().uFade === 1 && h.run("baseFade") === null, `${h.gl.set.uFade} ${first}`);
  const outgoing = h.run("texBase");
  await h.style("c");
  check("D1-3: a style change starts a fade from the old texture", h.run("baseFade && baseFade.tex.url") === "b.png" && h.run("texBase.url") === "c.png", h.run("JSON.stringify(baseFade)"));
  const vals = [];
  for (let ms = 0; ms <= 1200; ms += 1000 / 30) { h.clock = 1000 + ms; vals.push(h.frame().uFade); if (ms === 0) check("D1-3: the outgoing texture is bound on unit 3 during the fade", h.gl.bound.TEXTURE3 && h.gl.bound.TEXTURE3.url === "b.png", JSON.stringify(h.gl.bound.TEXTURE3)); }
  check("D1-3: uFade starts at 0", vals[0] === 0, vals[0]);
  check("D1-3: uFade rises monotonically", vals.every((v, i) => !i || v >= vals[i - 1]), vals.map((v) => v.toFixed(3)).join());
  const q = vals[9], m = vals[18];                                         // frames at 300 ms and 600 ms
  check("D1-3: ease-in-out: 1/4 of the way at 300 ms is < 0.25, half at 600 ms", q < 0.25 && q > 0.05 && Math.abs(m - 0.5) < 1e-9, `${q} ${m}`);
  h.clock = 1000 + 1200; h.frame(); h.clock = 1000 + 1500;
  check("D1-3: uFade is 1 at and after 1.2 s", h.frame().uFade === 1);
  check("D1-3: the outgoing texture is released when the fade ends", h.gl.deleted.some((t) => t.url === "b.png") && h.run("baseFade") === null);
  check("D1-3: the new texture is not released", !h.gl.deleted.some((t) => t.url === "c.png"));
  // a second change during a fade restarts from the outgoing texture; the half-faded-in one is released
  await h.style("d"); h.clock = 1000 + 1500 + 400; h.frame();
  await h.style("b");
  check("D1-3: a change during a fade keeps the outgoing texture (c) and releases the half-shown one (d)",
    h.run("baseFade.tex.url") === "c.png" && h.gl.deleted.some((t) => t.url === "d.png") && h.run("texBase.url") === "b.png", h.run("JSON.stringify(baseFade)"));
  check("D1-3: ... and starts again from 0", h.frame().uFade === 0, h.gl.set.uFade);
  check("D1-3: the render loop runs at full pace while fading", /fading\(\)/.test(h.run("loop.toString()")));
  // reduced motion: swap at once
  const r = fadeRig({ matchMedia: (q) => ({ matches: /prefers-reduced-motion: reduce/.test(q) }) });
  await r.style("b"); await r.style("c");
  check("D1-3: prefers-reduced-motion: no fade, old texture released at once", r.run("baseFade") === null && r.frame().uFade === 1 && r.gl.deleted.some((t) => t.url === "b.png"));
  // the same base re-made (lights or date line changed only): no fade
  const s2 = fadeRig();
  await s2.style("b"); s2.run('S.idlWhite = !S.idlWhite; texKey = "x"'); s2.run("ensureTextures()"); await s2.tick();
  check("D1-3: a rebuild of the same base map does not fade", s2.run("baseFade") === null);
  // shader: declared, sampled with its own extent, mixed into base before any night maths
  const fsrc = h.run("FS");
  check("D1-3: FS declares uOld, uOldExt, uFade", /uniform sampler2D [^;]*\buOld\b/.test(fsrc) && /uniform vec4 uOldExt;/.test(fsrc) && /uniform float uFade;/.test(fsrc));
  const body = fsrc.split("void main()")[1];
  check("D1-3: the fade mixes into base before the night side is computed", body.indexOf("uFade") > 0 && body.indexOf("uFade") < body.indexOf("float day = dayOf(uv);"));
}

// ---- D1-4: S.blend "classic" (today's maths) | "linear" (night maths in linear light), uniform uLinear ----------
// the map shader's main() as it was before the setting (after D1-3): with every line naming uLinear removed, the
// shader must be exactly this, so Classic is today's expression
const CLASSIC_MAIN = " {\n  vec2 uv = worldUV(vUv);\n  vec2 buv = vec2((uv.x - uBaseExt.x) / uBaseExt.y, (uv.y - uBaseExt.z) / uBaseExt.w);\n  vec3 base = textureGrad(uBase, buv, dFdx(buv), dFdy(buv)).rgb;\n  if (uFade < 1.0) {           // a base map change: the outgoing map fades into the new one (where the old one has no picture, the new one shows at once)\n    vec2 obuv = vec2((uv.x - uOldExt.x) / uOldExt.y, (uv.y - uOldExt.z) / uOldExt.w);\n    float oin = step(0.0, obuv.y) * step(obuv.y, 1.0) * (uOldWrap > 0.5 ? 1.0 : step(0.0, obuv.x) * step(obuv.x, 1.0));\n    base = mix(textureGrad(uOld, obuv, dFdx(obuv), dFdy(obuv)).rgb, base, mix(1.0, uFade, oin));\n  }\n  float day = dayOf(uv);\n  vec3 dn = base * (1.0 - uDark);\n  // twilight colour: the darkened night side a little desaturated (25% toward its luminance) and cooled; the mix below weights it by (1 - day)\n  if (uGrey > 0.5 && uMech < 0.5) dn = mix(dn, vec3(luma(dn)), 0.25) * vec3(0.86, 0.93, 1.08);\n  vec3 col = mix(dn, base, day);\n  // ... and a warm band just on the night side of the horizon (Gaussian in cos(zenith) at -0.03, sigma 0.045), scaled by the map's own brightness so it tints rather than paints a stripe\n  if (uGrey > 0.5 && uMech < 0.5) {            // greyline: recolour (not brighten) a band that follows the Terminator line setting; violet on its night side, amber on its day side\n    float gc = mix(uTw.x, uTw.y, 0.625), gs = 0.375 * (uTw.y - uTw.x), gz = czOf(uv);\n    float gw = exp(-0.5 * pow((gz - gc) / gs, 2.0)), gt = smoothstep(gc - gs, gc + gs, gz);\n    vec3 gg = (0.06 + luma(col)) * mix(vec3(1.15, 0.55, 0.95), vec3(1.55, 0.95, 0.45), gt);\n    col = mix(col, gg, 0.45 * gw); }\n  if (uMech > 0.5) {           // backlit film: a warm lamp behind the day side, brighter toward the centre; the night side has no light behind it (dim, flat, untinted)\n    float lamp = 1.0 + 0.16 * (1.0 - clamp(length((vUv - 0.5) * vec2(1.0, 0.9)) * 1.5, 0.0, 1.0));\n    vec3 nb = base * (1.0 - uDark) * 0.92;\n    nb = mix(vec3(dot(nb, vec3(0.299, 0.587, 0.114))), nb, 0.8);       // flat: no colour cast of its own\n    col = mix(nb, base * vec3(1.05, 0.995, 0.88) * lamp, day);\n    col *= 1.0 - 0.035 * (1.0 - day) * smoothstep(0.640, 0.644, vUv.y);      // a barely-there straight edge, as if a plate ended behind the film\n    col *= 0.985 + 0.03 * hash21(gl_FragCoord.xy);   // light, static grain\n  }\n  // where the film lies on a drum there is no lamp behind it: the picture is dimmer there and the pinpricks are out\n  float onRoll = uRoll.x > 0.0 ? 1.0 - smoothstep(uRoll.x * 0.8, uRoll.x * 1.05, min(vUv.x, 1.0 - vUv.x)) : 0.0;\n  if (uMech > 0.5) col *= 1.0 - 0.42 * onRoll;\n  vec2 g = gridUV(uv);\n  vec2 lg = uLightsBase > 0.5 ? buv : g;\n  vec4 L = textureGrad(uLights, lg, dFdx(lg), dFdy(lg));\n  if (uMech > 0.5) col = mix(col, L.rgb, L.a * uLightsOp * (1.0 - day) * (1.0 - onRoll));\n  else {                       // the lights emit: they add light to the night side (a dark sea stays dark around a lit coast) and soft-clip, never past 1.0\n    vec3 add = L.rgb * L.a * uLightsOp * 1.65 * pow(max(1.0 - day, 0.0), uLightsGamma);\n    col = col + (1.0 - col) * (1.0 - exp(-add));\n  }\n  if (uIdlOn > 0.5) col = mix(col, vec3(0.70, 0.74, 0.80), 0.85 * textureGrad(uIdl, buv, dFdx(buv), dFdy(buv)).a * (1.0 - day));   // soft blue-grey, not pure white\n  if (uMoon.z > 0.5) {\n    float lat = latOf(uv.y), lon = (fract(uv.x) * 2.0 - 1.0) * PI;\n    float mz = sin(lat) * sin(uMoon.x) + cos(lat) * cos(uMoon.x) * cos(lon - uMoon.y);\n    float w = 0.004 + uMoonStyle.y * 0.12;\n    float edge = 1.0 - smoothstep(0.0, w, abs(mz));\n    float up = smoothstep(-w, w, mz) * uMoonStyle.z * 0.35;\n    col = mix(col, uMoonColor, clamp(max(edge, up) * uMoonStyle.x, 0.0, 1.0));\n  }\n  // dither: +-0.5/255 of noise, so the long smooth night gradients do not band on an 8-bit buffer (Mechanical mode has its own grain)\n  if (uMech < 0.5) col += (hash21(gl_FragCoord.xy) - 0.5) / 255.0;\n  outColor = vec4(col, 1.0);\n}";
const SCHEMA = 'JSON.stringify(settingsSchema({ S, SITE: {}, SETS: { default: { set: "a", mode: "b" }, sets: { a: { label: "A", modes: { b: { label: "B" } } } }, zooms: [], overlays: {} }, MAN: null, presets: {}, run: {} }))';
function frame(h, setup) {
  h.run(`initGL();
    SETS = { default: { set: "a", mode: "b" }, sets: { a: { modes: { b: {} } } }, zooms: [], overlays: {} };
    texBase = {}; texLights = {}; drawCredit = () => {}; layerTexturePasses = () => [];
    layout.vw = 1920; layout.vh = 1080; layout.dpr = 1; layout.mapX = 0; layout.mapY = 60; layout.mapW = 1920; layout.mapH = 1000; canvas.width = 1920; canvas.height = 1080;
    ${setup || ""};
    computeView(); drawGL(now(), sunPosition(now()), moonPosition(now()))`);
  return h.gl.set;
}
async function testBlend() {
  const h = load("?display=main");
  check("D1-4: blend defaults to linear", h.J("DEFAULTS").blend === "linear" && h.run("S.blend") === "linear", h.J("DEFAULTS").blend);
  const schemaSrc = fs.readFileSync(path.join(WEB, "schema.js"), "utf8").split("\n");
  const gi = schemaSrc.findIndex((l) => /\bgreyline: "color"/.test(l));
  check("D1-4: DEFAULTS has blend on its own line right after the greyline line", gi > 0 && /^\s*blend: "linear",/.test(schemaSrc[gi + 1]), schemaSrc[gi + 1]);
  const rows = JSON.parse(h.run(SCHEMA)), i = rows.findIndex((r) => r.key === "blend"), gr = rows.findIndex((r) => r.key === "greyline");
  check("D1-4: schema row 'Blending' with Classic / Linear light", i >= 0 && rows[i].label === "Blending" && rows[i].type === "choice" && JSON.stringify(rows[i].options) === '[["classic","Classic"],["linear","Linear light"]]', JSON.stringify(rows[i]));
  check("D1-4: the row sits right after 'Twilight colour'", i === gr + 1, `${i} vs ${gr}`);
  check("D1-4: draw path sets uLinear 1 by default", frame(load("?display=main")).uLinear === 1);
  check("D1-4: draw path sets uLinear 0 with blend classic", frame(load("?display=main"), 'S.blend = "classic"').uLinear === 0);
    check("D1-4: ?blend=linear is a one-off URL override", h.run("main.toString()").match(/for \(const k of \[[^\]]*"blend"[^\]]*\]\) if \(PARAMS\.has\(k\)\) overrideSetting\(k, PARAMS\.get\(k\)\)/) !== null);
  h.run('S.blend = "classic"; saveSettings()');
  check("D1-4: classic is stored", JSON.parse(h.store["terracron.settings.v1"]).blend === "classic");
  // shader text: classic is today's expression
  const fsrc = h.run("FS"), main = fsrc.split("void main()")[1];
  const stripped = main.split("\n").filter((l) => !/uLinear/.test(l)).join("\n");
  check("D1-4: FS declares uLinear", /uniform float uLinear;/.test(fsrc));
  check("D1-4: with the uLinear lines removed, main() is exactly the classic shader", stripped === CLASSIC_MAIN,
    (() => { const a = stripped.split("\n"), b = CLASSIC_MAIN.split("\n"); const k = a.findIndex((l, j) => l !== b[j]); return `line ${k}: ${a[k]} | ${b[k]}`; })());
  const L = main.split("\n");
  const at = (re) => L.findIndex((l) => re.test(l));
  const dec = at(/uLinear[^\n]*base = toLin\(base\); dn = toLin\(dn\);/), dk = at(/vec3 dn = base \* \(1\.0 - uDark\);/), mixl = at(/vec3 col = mix\(dn, base, day\);/), lit = at(/uLinear[^\n]*L\.rgb = toLin\(L\.rgb\)/), add = at(/vec3 add = L\.rgb/);
  const enc = at(/uLinear[^\n]*col = toSrgb\(col\);\s*\/\/ back to sRGB/), dith = at(/col \+= \(hash21/), grey = at(/col = mix\(col, gg, 0\.45 \* gw\)/);
  // the night colour (S.dark, the cool tint) is computed on code values in both modes, so deep night looks the same; linear decodes day and night just before mixing them
  check("D1-4: linear decodes base and the night colour after the darkening, right before the day/night mix", dk >= 0 && dec > dk && dec === mixl - 1, `${dk} ${dec} ${mixl}`);
  const gdec = at(/uLinear[^\n]*col = toSrgb\(col\);[^\n]*greyline/), gz = at(/float gc = mix\(uTw\.x/), genc = at(/uLinear > 0\.5 && uGrey > 0\.5\) col = toLin\(col\);/);
  check("D1-4: linear applies the greyline on code values (encode before it, decode after it)", gdec >= 0 && gdec < gz && genc === grey + 1, `${gdec} ${gz} ${genc} ${grey}`);
  check("D1-4: linear lights gain 1.1 (classic 1.65)", /if \(uLinear > 0\.5\) add \*= 1\.1 \/ 1\.65;/.test(L[add + 1] || ""), L[add + 1]);
  check("D1-4: linear decodes the lights before they are added", lit >= 0 && lit < add, `${lit} ${add}`);
  check("D1-4: linear encodes back to sRGB after darkening, greyline and lights, before the dither", enc > add && enc > grey && enc < dith, `${enc} ${add} ${dith}`);
  // the overlay pass ("under" layers are darkened with the map): in linear light it must use the map's own night-to-day ratio, or an under layer is up to 17/255 darker than the map in the twilight band
  const osrc = h.run("OFS");
  check("D1-4: overlay shader keeps the classic shade when uLinear is off", /if \(uShade > 0\.5 && uLinear < 0\.5\) c\.rgb \*= mix\(1\.0 - uDark, 1\.0, dayOf\(uv\)\);/.test(osrc));
  check("D1-4: overlay shader, uLinear on: the layer's own colour (un-premultiplied) is darkened and mixed in linear light, exactly as the map does", /if \(uShade > 0\.5 && uLinear > 0\.5\) \{ vec3 s = min\(c\.rgb \/ max\(c\.a, 1e-6\), 1\.0\); c\.rgb = toSrgb\(mix\(toLin\(s \* \(1\.0 - uDark\)\), toLin\(s\), dayOf\(uv\)\)\) \* c\.a; \}/.test(osrc) && /uniform float uLinear;/.test(osrc) && /vec3 toLin\(vec3 c\)/.test(osrc));
  check("D1-4: the overlay program gets uLinear with the map's value", /gl\.uniform1f\(ouni\.uLinear, S\.blend === "linear" && !isMech\(\) \? 1 : 0\);/.test(h.run("drawGL.toString()")));
  if (h.run("typeof srgbToLinear") === "function") {
    const k = 0.45, worst = Math.max(...[0.1, 0.25, 0.4, 0.5, 0.75].map((d) => { const m = h.run(`linearToSrgb(srgbToLinear(${k}) * ${1 - d} + ${d})`), o = h.run(`linearToSrgb(srgbToLinear(${k}) * ${1 - d} + srgbToLinear(1) * ${d})`); return Math.abs(m - o); }));
    check("D1-4: white under the linear shade equals the map's white at every day weight", worst < 1e-9, worst);
  }
  const lin = (fsrc.match(/vec3 toLin\(vec3 c\)[^\n]*/) || [""])[0], enc2 = (fsrc.match(/vec3 toSrgb\(vec3 c\)[^\n]*/) || [""])[0];
  check("D1-4: GLSL helpers use the sRGB transfer function constants",
    ["0.04045", "12.92", "0.055", "1.055", "2.4"].every((k) => lin.includes(k)) && ["0.0031308", "12.92", "1.055", "1.0 / 2.4", "0.055"].every((k) => enc2.includes(k)), lin + " | " + enc2);
  // numbers: the JS mirror of the shader helpers
  const ok = h.run("typeof srgbToLinear") === "function" && h.run("typeof linearToSrgb") === "function";
  check("D1-4: JS helpers srgbToLinear / linearToSrgb exist", ok);
  if (ok) {
    const worst = h.run("Math.max(...Array.from({ length: 256 }, (_, i) => Math.abs(linearToSrgb(srgbToLinear(i / 255)) - i / 255)))");
    check("D1-4: round trip within 1/255 over all 8-bit values", worst < 1 / 255, worst);
    const mid = h.run("linearToSrgb(srgbToLinear(0.5) * 0.5)");
    check("D1-4: 0.5 grey darkened 50% in linear light comes out near 0.36 (not 0.25)", Math.abs(mid - 0.36) < 0.01, mid);
    check("D1-4: known points: 0 -> 0, 1 -> 1, sRGB 0.5 -> 0.214 linear", h.run("srgbToLinear(0)") === 0 && Math.abs(h.run("srgbToLinear(1)") - 1) < 1e-12 && Math.abs(h.run("srgbToLinear(0.5)") - 0.2140) < 1e-3);
  }
  // shared files: control page card, engine settings spec
  const ctl = fs.readFileSync(path.join(WEB, "control.js"), "utf8"), st = fs.readFileSync(path.join(__dirname, "..", "engine", "terracron_engine", "live", "state.py"), "utf8");
  check("D1-4: control.js card lists blend next to greyline", /"greyline", "blend"/.test(ctl));
  check("D1-4: engine settings spec picks blend from classic | linear, next to greyline", /"greyline": _pick\("greyline", "color", "neutral"\),\n\s*"blend": _pick\("blend", "classic", "linear"\),/.test(st));
}

(async () => {
  testMapDefaults();
  await testServerPushKeepsOverrides();
  await testCrossFade();
  await testBlend();
  console.log(bad ? `FAIL (${bad} checks)` : "PASS");
  process.exit(bad ? 1 : 0);
})().catch((e) => { console.log("FAIL (test crashed): " + e.stack); process.exit(1); });
