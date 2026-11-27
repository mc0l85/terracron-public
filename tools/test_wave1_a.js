#!/usr/bin/env node
// Self-test for wave 1 lane A (shader, canvas, display) in web/app.js, sky.js, layers.js, anim.js,
// schema.js and style.css (run: node tools/test_wave1_a.js). Same approach as test_web_settings.js:
// the scripts load unchanged into a vm with browser stubs; the map canvas hands out a recording
// WebGL2 stub, so the uniforms a frame sets can be read back (no GPU: the GLSL itself is checked
// only as text — declared, linked and set — and its pixels by screenshot elsewhere).
"use strict";
process.env.TZ = "UTC";
const vm = require("vm"), fs = require("fs"), path = require("path");
const WEB = path.join(__dirname, "..", "web");

function recGL() {                                     // WebGL2 stand-in: records programs' uniform names and each uniform*() call
  const set = {}, calls = [];
  const impl = {
    getUniformLocation: (p, n) => ({ n }),
    getShaderParameter: () => true, getProgramParameter: () => true,
    createTexture: () => ({}), createBuffer: () => ({}), createProgram: () => ({}), createShader: () => ({}),
  };
  const gl = new Proxy({}, {
    get: (t, k) => {
      if (k in impl) return impl[k];
      if (typeof k === "string" && /^[A-Z_0-9]+$/.test(k)) return k;
      if (typeof k === "string" && k.startsWith("uniform")) return (loc, ...v) => { if (loc) set[loc.n] = v.length === 1 ? v[0] : v; };
      return (...a) => { calls.push(k); return {}; };
    },
  });
  return { gl, set, calls };
}

function load(search) {
  const store = {}, timers = [], intervals = [], els = {};
  const G = recGL();
  const h = { store, intervals, els, gl: G };
  const el = () => new Proxy(function () {}, {
    get: (t, k) => (k === "style" || k === "classList" ? new Proxy({}, { get: () => () => {}, set: () => true }) : () => el()),
    set: () => true,
  });
  const json = (o) => ({ ok: true, status: 200, json: async () => o });
  const fetch = async (url, opts) => {
    if (opts && opts.method === "PUT") return json({});
    if (url.startsWith("assets/sets.json")) return json({ default: { set: "a", mode: "b" }, sets: { a: { modes: { b: {} } } }, zooms: [] });
    return json({});
  };
  const byId = (id) => {
    if (id in els) return els[id];
    if (id === "map") return { getContext: () => G.gl };
    if (id === "dim") return (els.dim = { style: {} });
    return el();
  };
  const ctx = vm.createContext({
    console, URLSearchParams, URL, AbortController, fetch,
    location: { search, origin: "http://test" },
    localStorage: { getItem: (k) => (k in store ? store[k] : null), setItem: (k, v) => { store[k] = String(v); } },
    document: { getElementById: byId, createElement: () => el(), body: el(), addEventListener() {} },
    window: { addEventListener() {}, innerHeight: 1080 }, navigator: {}, EventSource: function () {},
    setInterval(fn, ms) { intervals.push({ fn, ms }); return intervals.length; }, clearInterval() {}, requestAnimationFrame() {},
    setTimeout(fn) { timers.push(fn); return timers.length; },
    clearTimeout(id) { if (id > 0) timers[id - 1] = null; },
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

// one standard-mode frame of drawGL against the recording stub; returns the uniforms it set (name -> value)
function frame(h, setup) {
  h.run(`initGL();
    SETS = { default: { set: "a", mode: "b" }, sets: { a: { modes: { b: {} } } }, zooms: [], overlays: {} };
    texBase = {}; texLights = {}; creditDirty = false; texCredit = null; layerTexturePasses = () => [];
    layout.vw = 1920; layout.vh = 1080; layout.dpr = 1; layout.mapX = 0; layout.mapY = 60; layout.mapW = 1920; layout.mapH = 1000; canvas.width = 1920; canvas.height = 1080;
    ${setup || ""};
    computeView(); drawGL(now(), sunPosition(now()), moonPosition(now()))`);
  return h.gl.set;
}
// the uniform names a program was linked with (and its shader sources), by capturing link()'s arguments
function linked(h) {
  h.run(`globalThis.__LINKS = []; { const _l = link; link = (fs, names, vs) => { __LINKS.push({ fs: fs + (vs || VS), names }); return _l(fs, names, vs); }; } initGL()`);
  return h.J("__LINKS");
}
const declared = (src) => [...src.matchAll(/^\s*uniform\s+\w+\s+([^;]+);/gm)].flatMap((m) => m[1].split(",").map((s) => s.trim()));
// main() body of the map fragment shader, comments dropped
const fsMain = (h) => h.run("FS").split("void main()")[1].replace(/\/\/[^\n]*/g, "");

// ---- the map shaders stay consistent: every uniform declared is linked, every one linked is declared and set each frame ----
function testGLSLConsistency() {
  const h = load("?display=main");
  const L = linked(h);
  for (const { fs, names } of L) {
    const d = declared(fs);
    check(`glsl: ${names.length} uniforms linked = declared (${names.slice(-2).join(",")})`, d.length === names.length && d.every((n) => names.includes(n)),
      JSON.stringify({ declaredOnly: d.filter((n) => !names.includes(n)), linkedOnly: names.filter((n) => !d.includes(n)) }));
  }
  const map = L[0].names, samplers = ["uBase", "uLights", "uIdl"];
  for (const mech of [false, true]) {
    const h2 = load("?display=main");
    const u = frame(h2, mech ? 'S.displayMode = "mechanical"; layout.mech = { g: mechBox(1920, 1080) }' : "");
    const unset = map.filter((n) => !samplers.includes(n) && !(n in u));
    check(`glsl: drawGL sets every map uniform each frame (${mech ? "mechanical" : "standard"})`, !unset.length, unset.join());
  }
  check("glsl: every shader starts with #version 300 es", ["VS", "FS", "OFS", "CVS", "CFS"].every((n) => h.run(n).startsWith("#version 300 es\n")));
  const fsrc = h.run("FS");
  const opens = (fsrc.match(/\{/g) || []).length, closes = (fsrc.match(/\}/g) || []).length;
  check("glsl: FS braces balance", opens === closes, `${opens} vs ${closes}`);
  const parens = [...fsrc].reduce((n, ch) => n + (ch === "(") - (ch === ")"), 0);
  check("glsl: FS parentheses balance", parens === 0, parens);
}

// ---- A1: output dither in FS (not OFS), outside Mechanical mode, from the grain's own hash ------------
function testDither() {
  const h = load("?display=main");
  const body = fsMain(h), fsrc = h.run("FS");
  const hashFn = fsrc.match(/float\s+(\w+)\s*\(\s*vec2\s+\w+\s*\)\s*\{\s*return\s+fract\(sin\(dot\(\w+,\s*vec2\(12\.9898,\s*78\.233\)\)\)\s*\*\s*43758\.5453\);\s*\}/);
  check("A1: the grain hash is one helper in FS", !!hashFn, "no hash helper");
  const name = hashFn ? hashFn[1] : "@@";
  check("A1: Mechanical grain still uses that hash, same weights", new RegExp(`col \\*= 0\\.985 \\+ 0\\.03 \\* ${name}\\(gl_FragCoord\\.xy\\)`).test(body));
  const dith = new RegExp(`if \\(uMech < 0\\.5\\) col \\+= \\(${name}\\(gl_FragCoord\\.xy\\) - 0\\.5\\) / 255\\.0;\\s*outColor = vec4\\(col, 1\\.0\\);`);
  check("A1: dither +-0.5/255 right before outColor, skipped in Mechanical mode", dith.test(body), body.slice(-200));
  check("A1: no dither in the layer shader OFS", !/255\.0/.test(h.run("OFS")));
  check("A1: the raw sin-hash appears once (only inside the helper)", (fsrc.match(/43758\.5453/g) || []).length === 1);
}

// ---- A2: greyline colour and cool night (S.greyline color | neutral, uniform uGrey) ------------------
const SCHEMA = 'JSON.stringify(settingsSchema({ S, SITE: {}, SETS: { default: { set: "a", mode: "b" }, sets: { a: { label: "A", modes: { b: { label: "B" } } } }, zooms: [], overlays: {} }, MAN: null, presets: {}, run: {} }))';
async function testGreyline() {
  let h = load("?display=main");
  check("A2: greyline defaults to colour", h.J("DEFAULTS").greyline === "color" && h.run("S.greyline") === "color", h.J("DEFAULTS").greyline);
  const rows = JSON.parse(h.run(SCHEMA)), i = rows.findIndex((r) => r.key === "greyline"), tw = rows.findIndex((r) => r.key === "twilight");
  const row = rows[i];
  check("A2: schema row 'Twilight colour' with Colour / Neutral", row && row.label === "Twilight colour" && row.type === "choice" && JSON.stringify(row.options) === '[["color","Colour"],["neutral","Neutral"]]', JSON.stringify(row));
  check("A2: the row sits right after the twilight bands row", i === tw + 1, `${i} vs ${tw}`);
  check("A2: the row says Mechanical mode does not use it", /Mechanical/.test((JSON.parse(h.run('S.displayMode = "mechanical"; ' + SCHEMA)).find((r) => r.key === "greyline") || {}).need || ""));
  h.run('S.displayMode = "standard"; S.greyline = "neutral"; saveSettings()');
  check("A2: neutral is stored", JSON.parse(h.store["terracron.settings.v1"]).greyline === "neutral");
  h.run('S.greyline = "color"; loadLocalSettings()');
  check("A2: neutral survives a save / load round trip", h.run("S.greyline") === "neutral", h.run("S.greyline"));
  check("A2: draw path sets uGrey 1 for colour (standard)", frame(load("?display=main")).uGrey === 1);
  check("A2: draw path sets uGrey 0 for neutral", frame(load("?display=main"), 'S.greyline = "neutral"').uGrey === 0);
  check("A2: draw path sets uGrey 0 in Mechanical mode", frame(load("?display=main"), 'S.displayMode = "mechanical"; layout.mech = { g: mechBox(1920, 1080) }').uGrey === 0);
  const body = fsMain(h), fsrc = h.run("FS");
  check("A2: uGrey declared in FS", /uniform float uGrey;/.test(fsrc));
  check("A2: night side: 25% toward luminance, times (0.86, 0.93, 1.08), only when uGrey and not Mechanical",
    /if \(uGrey > 0\.5 && uMech < 0\.5\) dn = mix\(dn, vec3\(luma\(dn\)\), 0\.25\) \* vec3\(0\.86, 0\.93, 1\.08\);/.test(body), body.slice(0, 600));
  check("A2: the night term is weighted by (1 - day): mix(dn, base, day)", /vec3 col = mix\(dn, base, day\);/.test(body));
  check("A2: greyline band follows the Terminator line setting (centre 62.5% along uTw, sigma 37.5% of its width)",
    /float gc = mix\(uTw\.x, uTw\.y, 0\.625\), gs = 0\.375 \* \(uTw\.y - uTw\.x\), gz = czOf\(uv\);/.test(body) && /float gw = exp\(-0\.5 \* pow\(\(gz - gc\) \/ gs, 2\.0\)\)/.test(body));
  check("A2: greyline recolours by luminance (violet to amber across the band) at weight 0.45, and adds no light",
    /vec3 gg = \(0\.06 \+ luma\(col\)\) \* mix\(vec3\(1\.15, 0\.55, 0\.95\), vec3\(1\.55, 0\.95, 0\.45\), gt\);\s*col = mix\(col, gg, 0\.45 \* gw\);/.test(body) && !/col \+= vec3\(1\.0, 0\.56, 0\.26\)/.test(body));
  check("A2: the band is only drawn with uGrey and outside Mechanical mode",
    /if \(uGrey > 0\.5 && uMech < 0\.5\) \{[^}]*col = mix\(col, gg, 0\.45 \* gw\); \}/.test(body));
  check("A2: czOf helper returns cos(zenith) for a uv", /float czOf\(vec2 uv\) \{[^}]*return sin\(lat\) \* sin\(uSun\.x\) \+ cos\(lat\) \* cos\(uSun\.x\) \* cos\(lon - uSun\.y\);\s*\}/.test(fsrc));
  check("A2: dayOf is unchanged", h.run("COMMON").includes(DAYOF));
}
const DAYOF = `float dayOf(vec2 uv) {
  float lat = latOf(uv.y), lon = (fract(uv.x) * 2.0 - 1.0) * PI;
  float cz = sin(lat) * sin(uSun.x) + cos(lat) * cos(uSun.x) * cos(lon - uSun.y);`;

// ---- A3: emissive city lights, S.lightsCurve gentle (gamma 2.2) | classic (1.0) --------------------
function testLights() {
  const h = load("?display=main");
  check("A3: lightsCurve defaults to gentle", h.J("DEFAULTS").lightsCurve === "gentle" && h.run("S.lightsCurve") === "gentle");
  const rows = JSON.parse(h.run(SCHEMA)), i = rows.findIndex((r) => r.key === "lightsCurve"), li = rows.findIndex((r) => r.key === "lights");
  check("A3: schema row with Gentle / Classic, right after the lights opacity row", i === li + 1 && rows[i].type === "choice" && JSON.stringify(rows[i].options.map((o) => o[0])) === '["gentle","classic"]', JSON.stringify(rows[i]));
  check("A3: gentle sets uLightsGamma 2.2", frame(load("?display=main")).uLightsGamma === 2.2);
  check("A3: classic sets uLightsGamma 1.0", frame(load("?display=main"), 'S.lightsCurve = "classic"').uLightsGamma === 1);
  const body = fsMain(h);
  check("A3: uLightsGamma declared in FS", /uniform float uLightsGamma;/.test(h.run("FS")));
  check("A3: outside Mechanical mode the lights are emitted: add = L.rgb * L.a * uLightsOp * 1.65 * pow(1 - day, gamma) (gain 1.65 keeps the count of bright lights near the old replace level)",
    /vec3 add = L\.rgb \* L\.a \* uLightsOp \* 1\.65 \* pow\(max\(1\.0 - day, 0\.0\), uLightsGamma\);/.test(body), body.match(/[^\n]*L\.rgb[^\n]*/g));
  check("A3: ... and soft-clipped: col + (1 - col) * (1 - exp(-add))", /col = col \+ \(1\.0 - col\) \* \(1\.0 - exp\(-add\)\);/.test(body));
  check("A3: Mechanical mode keeps its alpha-replace line unchanged",
    /if \(uMech > 0\.5\) col = mix\(col, L\.rgb, L\.a \* uLightsOp \* \(1\.0 - day\) \* \(1\.0 - onRoll\)\);/.test(body));
  check("A3: the emission branch is the else of the Mechanical line", /\(1\.0 - onRoll\)\);\s*else \{\s*vec3 add/.test(body));
}

// ---- A4: fixed stroke widths scale with the screen height (one helper) --------------------------------
function testStrokes() {
  const h = load("?display=main");
  const has = h.run("typeof strokeW") === "function";
  check("A4: strokeW helper exists", has);
  if (has) {
    check("A4: vh 2160 doubles the width", h.run("layout.vh = 2160; strokeW(3)") === 6, h.run("strokeW(3)"));
    check("A4: vh 1080 leaves it", h.run("layout.vh = 1080; strokeW(1.5)") === 1.5);
    check("A4: vh 720 leaves it (never thinner)", h.run("layout.vh = 720; strokeW(3)") === 3, h.run("strokeW(3)"));
  }
  const src = (f) => fs.readFileSync(path.join(WEB, f), "utf8");
  for (const f of ["sky.js", "layers.js"]) {
    const fixed = (src(f).match(/lineWidth = (?:\d|Math\.max\(\d)[^;]*;/g) || []).filter((m) => !m.includes("s.width"));   // drawShape's line widths are map strokes already scaled by zoom, not markers
    check(`A4: no fixed lineWidth left in ${f}`, !fixed.length, fixed.join(" | "));
  }
  check("A4: drawTrack's casing (+2 px) scales", /c\.lineWidth = width \+ strokeW\(2\);/.test(src("sky.js")));
  check("A4: header cell separators set their width through strokeW", /c\.strokeStyle = "rgba\(255,255,255,0\.10\)"; c\.lineWidth = strokeW\(1\);/.test(src("app.js")));
}

// ---- A5: night mode Auto turns on when the sun's upper limb is on the horizon (-0.833 deg) ------------
function testNightAuto() {
  const h = load("?display=main");
  for (const [name, home, day] of [["home site (40N 96W), June", { lat: 40, lon: -96 }, "2026-06-21"], ["home site (40N 96W), December", { lat: 40, lon: -96 }, "2026-12-21"],
                                   ["New York, March", { lat: 40.71, lon: -74.01 }, "2026-03-20"]]) {
    h.run(`SITE = { home: ${JSON.stringify(home)} }; S.nightMode = "auto"; S.nightStrength = 50`);
    const sunset = h.run(`(() => {            // bisect the evening for altitude -0.833 deg (top of the sun on the horizon)
      const la = SITE.home.lat * DEG, lo = SITE.home.lon * DEG;
      const alt = (ms) => { const s = sunPosition(new Date(ms)); return Math.asin(Math.sin(la) * Math.sin(s.lat) + Math.cos(la) * Math.cos(s.lat) * Math.cos(lo - s.lon)) / DEG; };
      let a = Date.parse("${day}T12:00:00Z") - SITE.home.lon / 15 * 3600e3, b = a + 12 * 3600e3;      // local solar noon .. midnight
      for (let i = 0; i < 60; i++) { const m = (a + b) / 2; if (alt(m) > -0.833) a = m; else b = m; }
      return a; })()`);
    const at = (dmin) => { h.run(`{ const t = new Date(${sunset} + ${dmin} * 60000); nightDim(sunPosition(t), t); }`); return h.els.dim.style.opacity; };
    check(`A5: ${name}: Auto is on 10 min after sunset`, at(10) === "0.50", at(10));
    check(`A5: ${name}: Auto is off 10 min before sunset`, at(-10) === "0", at(-10));
  }
  check("A5: the threshold is -0.0145 (sin -0.833 deg)", /< -0\.0145;/.test(h.run("nightDim.toString()")));
}

// ---- A6: the demo autocycle shows other maps without saving them ---------------------------------
function testAutocycle() {
  for (const kind of ["cycle", "zoom"]) {
    const h = load("?display=main");
    h.run(`SETS = { default: { set: "a", mode: "b" }, sets: { a: { modes: { b: {}, c: {}, d: {} } } }, zooms: [{ id: "eu", name: "Europe" }], overlays: {} };
      S.set = "a"; S.mode = "b"; S.zoom = "world"; S.autocycle = "${kind}"; S.autocycleSec = 60;
      computeView = computeLayout = syncLayers = resetAnimations = requestDraw = () => {}; ensureTextures = () => Promise.resolve();
      scheduleTimers()`);
    const tick = h.intervals.filter((i) => i.ms === 60000).pop();
    tick.fn();
    const shown = h.J("[S.mode, S.zoom]");
    check(`A6 (${kind}): one tick changes what is shown`, kind === "cycle" ? shown[0] === "c" : shown[1] === "eu", shown.join());
    const p = h.J("persistable()");
    check(`A6 (${kind}): persistable() still has the saved mode and zoom`, p.mode === "b" && p.zoom === "world", `${p.mode} ${p.zoom}`);
    h.run('S.dark = 40; saveSettings()');
    const st = JSON.parse(h.store["terracron.settings.v1"]);
    check(`A6 (${kind}): a save after the tick stores the saved map (and the real edit)`, st.mode === "b" && st.zoom === "world" && st.dark === 40, `${st.mode} ${st.zoom} ${st.dark}`);
    tick.fn();
    const p2 = h.J("persistable()");
    check(`A6 (${kind}): ... still after a second tick`, p2.mode === "b" && p2.zoom === "world" && h.J(kind === "cycle" ? "S.mode" : "S.zoom") === (kind === "cycle" ? "d" : "world"), `${p2.mode} ${p2.zoom}`);
  }
}

// ---- A7: the ISS picture-in-picture only loads https sources, without a referrer --------------------
function testPip() {
  const h = load("?display=main");
  const v = { dataset: {}, removeAttribute(k) { delete this[k]; } }, f = { firstChild: v, style: {}, offsetHeight: 0, remove() {} };
  h.els.pip = f; h.v = v;
  const show = (src) => { h.run(`MAN = { layers: { [LID.issCameras]: { embed: ${JSON.stringify(src)} } } }; S.layers = { [LID.issCameras]: 80 }; updatePip()`); return { src: v.src, hidden: f.style.display === "none" }; };
  let r = show("https://example.org/e");
  check("A7: an https embed is loaded", r.src === "https://example.org/e" && !r.hidden, JSON.stringify(r));
  check("A7: the embed keeps the browser's default referrer (the video host refuses an embed with none)", !v.referrerPolicy, v.referrerPolicy);
  check("A7: no sandbox attribute is added", !("sandbox" in v));
  for (const bad of ["javascript:alert(1)", "http://x/", "not a url"]) {      // (an empty embed removes the box: the layer has nothing to show)
    r = show(bad);
    check(`A7: ${JSON.stringify(bad)} leaves the iframe without a source and hides the box`, r.src === undefined && r.hidden, JSON.stringify(r));
  }
  r = show("https://example.org/e");
  check("A7: a good source afterwards shows the box again", r.src === "https://example.org/e" && !r.hidden, JSON.stringify(r));
}

// ---- A8: the particle trails get a full clear now and then (the 0.92 fade never reaches zero on 8 bits) ----
function testTrailFloor() {
  const h = load("?display=main");
  const has = h.run("typeof trailClear") === "function";
  check("A8: trailClear(frame, active) exists", has);
  if (!has) return;
  const every = h.run("TRAIL_CLEAR_EVERY");
  check("A8: the period is about 120 frames", every >= 100 && every <= 150, every);
  const on = [];
  for (let f = 1; f <= 3 * every; f++) if (h.run(`trailClear(${f}, true)`)) on.push(f);
  check("A8: with an animated layer it clears once per period", on.length === 3 && on.every((f, i) => f === (i + 1) * every), on.join());
  check("A8: with no animated layer it clears every frame", [1, 2, 7, every - 1].every((f) => h.run(`trailClear(${f}, false)`) === true));
  const src = h.run("stepAnimations.toString()");
  check("A8: stepAnimations counts frames and clears the canvas when trailClear says so",
    /trailFrame = \(trailFrame \+ 1\) % TRAIL_CLEAR_EVERY;/.test(src) && /const cleared = trailClear\(trailFrame, act\.length > 0\);\s*if \(cleared\) actx\.clearRect\(0, 0, animCanvas\.width, animCanvas\.height\);/.test(src), src.slice(0, 400));
  check("A8: the clear comes before the no-layer early return", src.indexOf("trailClear(") >= 0 && src.indexOf("trailClear(") < src.indexOf("if (!act.length)"));
}

// ---- A9: lighter chrome: clock weight 500, one soft glow, FAST / PAUSED words instead of emoji -------------
function testChrome() {
  const app = fs.readFileSync(path.join(WEB, "app.js"), "utf8"), css = fs.readFileSync(path.join(WEB, "style.css"), "utf8");
  check("A9: no U+23E9 / U+23F8 left in app.js", !/[\u23E9\u23F8]/.test(app), (app.match(/[^\n]*[\u23E9\u23F8][^\n]*/g) || []).join(" | "));
  const h = load("?display=main"), T = {};
  for (const id of ["t-local", "t-utc", "d-local", "d-utc", "clock-left", "clock-right"]) h.els[id] = T[id] = { offsetHeight: 0, style: {} };
  h.run("document.documentElement = { style: { setProperty() {} } }");
  const flag = (mode) => { h.run(`S.timeMode = "${mode}"; drawClocks(new Date("2026-06-01T12:00:00Z"))`); return T["t-local"].textContent; };
  check("A9: fast forward reads FAST after the time", / FAST$/.test(flag("fast")), flag("fast"));
  check("A9: manual time reads PAUSED after the time", / PAUSED$/.test(flag("manual")), flag("manual"));
  check("A9: live time has no flag", !/FAST|PAUSED/.test(flag("live")), flag("live"));
  check("A9: main clock weight 500, size unchanged", /\.clock \.big \{ font-size: 3\.1vw; font-weight: 500;/.test(css));
  check("A9: UTC clock weight 500, size unchanged", /\.clock \.small \{ font-size: 2\.3vw; font-weight: 500;/.test(css));
  check("A9: the clock's fallback shadow is the original one (per-element styles set the real shadow inline)", /\.clock \{[^}]*text-shadow: 0 0 6px #000, 0 0 2px #000;/.test(css), (css.match(/\.clock \{[^}]*\}/) || [""])[0]);
}

(async () => {
  testGLSLConsistency();
  testDither();
  await testGreyline();
  testLights();
  testStrokes();
  testNightAuto();
  testAutocycle();
  testPip();
  testTrailFloor();
  testChrome();
  console.log(bad ? `FAIL (${bad} checks)` : "PASS");
  process.exit(bad ? 1 : 0);
})().catch((e) => { console.log("FAIL (test crashed): " + e.stack); process.exit(1); });
