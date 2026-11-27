#!/usr/bin/env node
// Self-test for wave 2 lane D2 (run: node tools/test_wave2_d2.js): layer arrival fades (layers.js, anim.js),
// the active-layers readout, the analemma figure and its scale, the ISS picture's dead-stream handling (sky.js).
// Same approach as test_wave1_a.js: the scripts load unchanged into a vm with browser stubs and a small fake DOM;
// a fake clock (fadeNow / pipNow) drives the time-based parts. Nothing here sees real pixels.
"use strict";
process.env.TZ = "UTC";
const vm = require("vm"), fs = require("fs"), path = require("path");
const WEB = path.join(__dirname, "..", "web");

class Elem {                                           // just enough DOM: children, classes, text, style, events
  constructor(tag) {
    this.tag = tag; this.children = []; this.style = {}; this.dataset = {}; this.handlers = {}; this._cls = new Set(); this.hidden = false; this.attrs = {};
    const me = this;
    this.classList = {
      add: (...c) => c.forEach((x) => me._cls.add(x)), remove: (...c) => c.forEach((x) => me._cls.delete(x)),
      toggle: (c, on) => { if (on === undefined ? !me._cls.has(c) : on) me._cls.add(c); else me._cls.delete(c); }, contains: (c) => me._cls.has(c),
    };
  }
  get className() { return [...this._cls].join(" "); }
  set className(v) { this._cls = new Set(String(v).split(/\s+/).filter(Boolean)); }
  set textContent(v) { this._text = String(v); this._drop(); }
  get textContent() { return this.children.length ? this.children.map((c) => c.textContent).join("") : this._text || ""; }
  set innerHTML(v) { this._drop(); this._text = ""; }
  // as a real DOM: emptying a parent takes its children out of the document (getElementById no longer finds them)
  _drop() { for (const c of this.children) { c.parentNode = null; c._out(true); } this.children = []; }
  _out(on) { this.detached = on; for (const c of this.children) c._out(on); }
  appendChild(c) { if (c.parentNode) c.parentNode.children = c.parentNode.children.filter((x) => x !== c); this.children.push(c); c.parentNode = this; c._out(false); return c; }
  insertBefore(c) { return this.appendChild(c); }
  append(...k) { for (const c of k) this.appendChild(typeof c === "string" ? Object.assign(new Elem("#text"), { _text: c }) : c); }
  remove() { if (this.parentNode) this.parentNode.children = this.parentNode.children.filter((c) => c !== this); this.removed = true; }
  get firstChild() { return this.children[0] || null; }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  removeAttribute(k) { delete this.attrs[k]; if (k === "src") delete this.src; }
  addEventListener(ev, f) { (this.handlers[ev] = this.handlers[ev] || []).push(f); }
  fire(ev, e) { for (const f of this.handlers[ev] || []) f(e || {}); if (this["on" + ev]) this["on" + ev](e || {}); }
  getBoundingClientRect() { return this.rect || { left: 0, top: 0, right: 0, bottom: 0, width: 0, height: 0 }; }
  get offsetHeight() { return 0; }
  getContext() { return null; }
}

function recGL() {
  const impl = { getUniformLocation: (p, n) => ({ n }), getShaderParameter: () => true, getProgramParameter: () => true };
  return new Proxy({}, { get: (t, k) => (k in impl ? impl[k] : typeof k === "string" && /^[A-Z_0-9]+$/.test(k) ? k : () => ({})) });
}

function load(search, opts) {
  opts = opts || {};
  const store = {}, intervals = [], timeouts = [], els = {}, posted = [];
  const h = { store, intervals, timeouts, els, posted };
  const byId = (id) => {
    if (id === "map") return { getContext: () => recGL() };
    if (id === "pip") return (byId("stage").children.find((c) => c.id === "pip")) || null;     // only once the script has put it on the stage
    const e = els[id] || (els[id] = Object.assign(new Elem("div"), { id }));
    return e.detached ? null : e;
  };
  const json = (o) => ({ ok: true, status: 200, json: async () => o });
  h.msg = [];
  const win = { addEventListener(ev, f) { if (ev === "message") h.msg.push(f); }, innerHeight: opts.vh || 2160, innerWidth: opts.vw || 3840 };
  const ctx = vm.createContext({
    console, URLSearchParams, URL, AbortController,
    fetch: async (url) => (String(url).startsWith("assets/sets.json") ? json({ default: { set: "a", mode: "b" }, sets: { a: { modes: { b: {} } } }, zooms: [] }) : json({})),
    location: { search: search || "", origin: "http://test" },
    localStorage: { getItem: (k) => (k in store ? store[k] : null), setItem: (k, v) => { store[k] = String(v); } },
    document: { getElementById: byId, createElement: (t) => Object.assign(new Elem(t), t === "iframe" ? { contentWindow: { sent: [], postMessage(m, o) { this.sent.push([m, o]); } } } : {}), body: new Elem("body"), documentElement: Object.assign(new Elem("html"), { style: { setProperty() {} } }), addEventListener() {}, fonts: null },
    window: win, navigator: {}, EventSource: function () {},
    matchMedia: opts.reduced ? (q) => ({ matches: /reduce/.test(q) }) : undefined,
    setInterval(fn, ms) { intervals.push({ fn, ms }); return intervals.length; }, clearInterval() {}, requestAnimationFrame() {},
    setTimeout(fn, ms) { timeouts.push({ fn, ms }); return timeouts.length; }, clearTimeout(id) { if (id > 0) timeouts[id - 1] = null; },
    performance: { now: () => Date.now() },
  });
  if (!opts.reduced) delete ctx.matchMedia;
  for (const f of ["ids.js", "styles.js", "schema.js", "common.js", "app.js", "layers.js", "sky.js", "anim.js", "live.js"].concat(opts.extra || [])) {
    vm.runInContext(fs.readFileSync(path.join(WEB, f), "utf8"), ctx, { filename: f });
  }
  h.run = (code) => vm.runInContext(code, ctx);
  h.J = (code) => JSON.parse(h.run(`JSON.stringify(${code})`));
  h.tick = async () => { for (let i = 0; i < 6; i++) await new Promise((r) => setImmediate(r)); };
  h.ctx = ctx;
  return h;
}

let bad = 0;
function check(name, ok, detail) {
  if (!ok) bad++;
  console.log((ok ? "ok   " : "FAIL ") + name + (!ok && detail !== undefined ? ` (${detail})` : ""));
}
const monotonic = (a, up) => a.every((v, i) => i === 0 || (up ? v >= a[i - 1] - 1e-9 : v <= a[i - 1] + 1e-9));

// ---- D2-1: a layer eases in when its picture arrives, out when switched off; a refresh does neither ----
const FADE_SETUP = `
  globalThis.__T = 1000000; fadeNow = () => __T;
  MAN = { layers: { foo: { id: "foo", name: "Foo", order: 5, image: "a.webp", cadence: 600, status: {} } } };
  S.layers = { foo: 80 };
  globalThis.__passes = () => layerTexturePasses(new Date()).map((p) => ({ op: p.op, tex: p.tex.name }));`;
async function testFade() {
  const h = load("?display=main");
  h.run(FADE_SETUP);
  check("fade: before the texture arrives nothing is drawn", h.J("__passes()").length === 0);
  h.run(`LTEX["a.webp"] = { tex: { name: "a" } }`);
  const up = [];
  const act = {};
  for (let ms = 0; ms <= 1000; ms += 50) { h.run(`__T = 1000000 + 5000 + ${ms}`); up.push(h.J("__passes()")[0].op); if (ms === 400 || ms === 900) act[ms] = h.run("animActive()"); }
  check("fade: on its arrival frame the layer is drawn at alpha 0", up[0] === 0, up[0]);
  check("fade: alpha rises monotonically", monotonic(up, true), up.map((v) => v.toFixed(3)).join(","));
  check("fade: alpha reaches its target (0.80) at 0.8 s, not before", Math.abs(up[16] - 0.8) < 1e-9 && up[15] < 0.8 && up[8] > 0 && up[8] < 0.8, [up[8], up[15], up[16]].join());
  check("fade: alpha stays at target after 0.8 s", up.slice(16).every((v) => Math.abs(v - 0.8) < 1e-9));
  check("fade: the frame loop runs at full pace while fading, then rests", act[400] === true && act[900] === false, JSON.stringify(act));

  // a data refresh: new (content-addressed) url; the old picture stays up until the new one is in, alpha never moves
  h.run(`MAN = { layers: { foo: { ...MAN.layers.foo, image: "b.webp" } } }`);
  const ref = [];
  await h.run("syncLayers()"); await h.tick();
  for (let ms = 0; ms <= 1000; ms += 50) {
    h.run(`__T = 1000000 + 10000 + ${ms}`);
    if (ms === 500) h.run(`LTEX["b.webp"] = { tex: { name: "b" } }`);
    const p = h.J("__passes()");
    ref.push(p.length ? p[0] : null);
  }
  check("fade: a refresh never drops a frame (old picture held until the new one arrives)", ref.every(Boolean), ref.findIndex((x) => !x));
  check("fade: a refresh keeps alpha at target on every frame", ref.every((p) => p && Math.abs(p.op - 0.8) < 1e-9), ref.map((p) => p && p.op).join(","));
  check("fade: ... showing the held picture, then the new one", ref[0] && ref[20] && ref[0].tex === "a" && ref[20].tex === "b", JSON.stringify([ref[0], ref[20]]));
  await h.run("syncLayers()"); await h.tick();
  check("fade: the held picture is released once the new one is drawn", h.J("Object.keys(LTEX)").join() === "b.webp", h.J("Object.keys(LTEX)").join());

  // switch-off: eased out over 0.4 s, then released as before
  h.run("S.layers = { foo: 0 }");
  await h.run("syncLayers()"); await h.tick();
  check("fade: switching off keeps the texture while it fades", "b.webp" in h.J("LTEX"));
  const down = [];
  for (let ms = 0; ms <= 600; ms += 50) { h.run(`__T = 1000000 + 20000 + ${ms}`); const p = h.J("__passes()"); down.push(p.length ? p[0].op : null); }
  check("fade: switch-off eases alpha down to 0 over 0.4 s", down[0] === 0.8 && monotonic(down.slice(0, 8).map((v) => (v === null ? 0 : v)), false) && down[4] > 0 && down[4] < 0.8, down.join(","));
  check("fade: after 0.4 s the layer is gone and its texture released", down.slice(9).every((v) => v === null) && !("b.webp" in h.J("LTEX")), down.join(",") + " " + h.J("Object.keys(LTEX)").join());

  // switch back on with the data cached (a points layer): eases in from 0 again
  const h2 = load("?display=main");
  h2.run(FADE_SETUP);
  h2.run(`MAN.layers.foo = { id: "foo", name: "Foo", order: 5, points: "p.json", cadence: 600, status: {} }; LDATA["p.json"] = [{ lat: 10, lon: 10, r: 4, color: "#ff0000" }];
    globalThis.__alpha = []; const c = { save() {}, restore() {}, beginPath() {}, arc() {}, closePath() {}, moveTo() {}, lineTo() {}, stroke() {}, fillText() {}, strokeText() {}, measureText: () => ({ width: 10 }),
      fill() { __alpha.push(this.globalAlpha); } }; globalThis.__vec = () => { __alpha = []; drawLayerVectors(c, new Date()); return __alpha.length ? Math.max(...__alpha) : null; };
    layout.mapX = 0; layout.mapY = 0; layout.mapW = 3840; layout.mapH = 2000; layout.vw = 3840; layout.vh = 2160; computeView && computeView();`);
  const pts = [];
  for (let ms = 0; ms <= 900; ms += 100) { h2.run(`__T = 2000000 + ${ms}`); pts.push(h2.J("__vec()")); }
  check("fade: a points layer's drawn alpha rises from 0 to its target in 0.8 s", pts[0] === 0 && monotonic(pts, true) && Math.abs(pts[8] - 0.88 * 0.8) < 1e-9, pts.join(","));

  // FX-D1: the wall clock stepping back (time sync after boot, VM resume) or forward, or a throttled background tab
  const jump = (pre) => { const j = load("?display=main"); j.run(FADE_SETUP); j.run(`LTEX["a.webp"] = { tex: { name: "a" } }; __T = 3000000; __passes()`);
    for (const ms of pre) j.run(`__T = 3000000 + ${ms}; __passes()`); return j; };
  let j = jump([200, 400, 600, 800, 1000]);
  j.run("__T -= 3600000");
  const back = [];
  for (let ms = 0; ms <= 300; ms += 50) { j.run(`__T += ${ms ? 50 : 0}`); back.push(j.J("__passes()")[0].op); }
  check("fade: a completed fade-in survives a 1 h backward clock step (alpha stays at target)", back.every((v) => Math.abs(v - 0.8) < 1e-9), back.join(","));
  check("fade: ... and the frame loop rests (fadesRunning false)", j.run("fadesRunning()") === false && j.run("animActive()") === false);
  j = jump([200, 400]);
  const mid = j.J("__passes()")[0].op;
  j.run("__T -= 3600000");
  const mb = [];
  for (let ms = 0; ms <= 1000; ms += 50) { j.run(`__T += ${ms ? 50 : 0}`); mb.push(j.J("__passes()")[0].op); }
  check("fade: a mid-fade backward step never drops alpha below where it was", mid > 0 && mid < 0.8 && mb.every((v) => v >= mid - 1e-9) && monotonic(mb, true), mid + " | " + mb.join(","));
  check("fade: ... and the fade still lands on target within its duration", Math.abs(mb[16] - 0.8) < 1e-9 && j.run("fadesRunning()") === false, mb.join(","));
  j = jump([200, 400]);
  j.run("__T += 3600000");
  check("fade: a forward clock jump mid-fade lands on target at once", Math.abs(j.J("__passes()")[0].op - 0.8) < 1e-9 && j.run("fadesRunning()") === false);
  j = jump([200]);
  j.run("__T += 60000");                 // background tab: no frames for a minute, then the tab comes back
  check("fade: a fade interrupted by a hidden tab is complete when the tab comes back", Math.abs(j.J("__passes()")[0].op - 0.8) < 1e-9 && j.run("fadesRunning()") === false);
  j = jump([1000]);
  j.run("S.layers = { foo: 0 }; __T += 100; __passes(); __T -= 3600000");
  const ob = [];
  for (let ms = 0; ms <= 600; ms += 50) { j.run(`__T += ${ms ? 50 : 0}`); const p = j.J("__passes()"); ob.push(p.length ? p[0].op : null); }
  check("fade: a backward step mid fade-out still removes the layer within the fade-out time", ob.slice(9).every((v) => v === null) && j.run("fadesRunning()") === false, ob.join(","));
  // the default clock is the monotonic one: a Date.now() step alone does not move a fade
  const m = load("?display=main");
  m.run(FADE_SETUP.replace("fadeNow = () => __T;", "performance.now = () => __T;"));
  m.run(`LTEX["a.webp"] = { tex: { name: "a" } }; __T = 4000000; __passes(); __T += 1000; __passes()`);
  m.run("globalThis.__rn = Date.now; Date.now = () => __rn() - 3600000");
  const mo = m.J("__passes()")[0].op; m.run("Date.now = __rn");
  check("fade: fadeNow() is the monotonic clock (performance.now), not Date.now()", Math.abs(mo - 0.8) < 1e-9 && m.run("fadeNow()") === 4001000, mo + " " + m.run("fadeNow()"));

  // prefers-reduced-motion: no fade either way
  const h3 = load("?display=main", { reduced: true });
  h3.run(FADE_SETUP);
  h3.run(`LTEX["a.webp"] = { tex: { name: "a" } }`);
  check("fade: reduced motion draws the arrival frame at full opacity", h3.J("__passes()")[0].op === 0.8, h3.J("__passes()")[0].op);
  h3.run("S.layers = { foo: 0 }");
  check("fade: reduced motion drops a switched-off layer on the same frame", h3.J("__passes()").length === 0);
}

// ---- D2-2: the active-layers readout ----
function testReadout() {
  const h = load("?display=main");
  h.run(`SETS = { default: { set: "a", mode: "b" }, sets: { a: { label: "Open", modes: { b: { label: "Oceanic" } } } }, zooms: [], overlays: {} };
    S.set = "a"; S.mode = "b"; S.legends = true;
    const tnow = Date.now() / 1000;
    MAN = { layers: {
      foo: { id: "foo", name: "Foo layer", order: 5, cadence: 600, status: { data_time: tnow - 60 } },
      bar: { id: "bar", name: "Bar layer", order: 3, cadence: 600, status: { data_time: tnow - 60 } },
      baz: { id: "baz", name: "Baz layer", order: 4, cadence: 600, status: { data_time: tnow - 60 } } } };
    S.layers = { foo: 80, bar: 60 };
    globalThis.__ro = () => { const e = $("active-layers"); if (!e) return { missing: true, hidden: true, rows: [] }; return { hidden: !!e.hidden, parent: e.parentNode && e.parentNode.id,
      rows: e.children.map((c) => ({ t: c.textContent, stale: c.classList.contains("stale") })) }; };`);
  h.run(`S.activeLayers = "corner"; renderLegends()`);
  let r = h.J("__ro()");
  check("readout: on, two layers -> shown", !r.hidden, JSON.stringify(r));
  check("readout: lists the base style first, then the two layers in draw order", JSON.stringify(r.rows.map((x) => x.t)) === JSON.stringify(["Oceanic", "Bar layer", "Foo layer"]), JSON.stringify(r.rows));
  check("readout: sits in the right-hand legend column (bottom-right, above the clock)", r.parent === "legends-right", r.parent);
  check("readout: fresh layers carry no stale class", r.rows.every((x) => !x.stale));
  h.run(`S.legends = false; renderLegends()`);
  r = h.J("__ro()");
  check("readout: shown with legends off too", !r.hidden && r.rows.length === 3, JSON.stringify(r));
  h.run(`S.layers = { foo: 80, bar: 60, baz: 50 }; MAN.layers.bar.status = { data_time: Date.now() / 1000 - 60, error: "HTTP 500" }; MAN.layers.baz.status = {}; renderLegends()`);
  r = h.J("__ro()");
  check("readout: updates when a layer is switched on", r.rows.length === 4, JSON.stringify(r.rows));
  check("readout: an errored layer carries the stale class", (r.rows.find((x) => x.t.includes("Bar layer")) || {}).stale, JSON.stringify(r.rows));
  check("readout: a layer with no data yet carries the stale class", (r.rows.find((x) => x.t.includes("Baz layer")) || {}).stale, JSON.stringify(r.rows));
  check("readout: the base style row is never marked", r.rows[0] && !r.rows[0].stale);
  // FX-D3: renderLegends empties the column (innerHTML = "") each time; the readout must survive repeated redraws
  h.run(`S.legends = true; MAN.layers.bar.status = { data_time: Date.now() / 1000 - 60 }; MAN.layers.baz.status = { data_time: Date.now() / 1000 - 60 }; renderLegends(); renderLegends(); renderLegends()`);
  let ok3 = false; try { r = h.J("__ro()"); ok3 = true; } catch (e) { r = String(e.message); }
  check("readout: still in the document and correct after three renderLegends() calls", ok3 && !r.hidden && r.parent === "legends-right" &&
    JSON.stringify(r.rows.map((x) => x.t)) === JSON.stringify(["Oceanic", "Bar layer", "Baz layer", "Foo layer"]) && h.J(`$("legends-right").children.filter((c) => c.id === "active-layers").length`) === 1, JSON.stringify(r));
  h.run(`S.activeLayers = "off"; renderLegends()`);
  check("readout: off -> hidden", h.J("__ro()").hidden);
  check("readout: DEFAULTS.activeLayers is \"off\", the last key", h.run("DEFAULTS.activeLayers") === "off" && h.J("Object.keys(DEFAULTS)").slice(-1)[0] === "activeLayers");
  const rows = h.J(`settingsSchema({ S, SITE: {}, SETS, MAN, presets: {}, run: {} }).map((r) => ({ label: r.label, key: r.key, section: r.section, options: r.options }))`);
  let sec = null; const at = {};
  for (const x of rows) { if (x.section) sec = x.section; else if (x.key) at[x.key] = { sec, x }; }
  const ro = at.activeLayers;
  check("readout: schema row \"Active layers list\" in the same section as Legends", ro && ro.x.label === "Active layers list" && at.legends && ro.sec === at.legends.sec, JSON.stringify(ro));
  check("readout: schema options off / corner", ro && JSON.stringify(ro.x.options.map((o) => o[0])) === '["off","corner"]', ro && JSON.stringify(ro.x.options));
  const ctl = fs.readFileSync(path.join(WEB, "control.js"), "utf8");
  check("readout: control card lists activeLayers next to legends", /C\("screen"[^\n]*"legends", "activeLayers"/.test(ctl));
  const st = fs.readFileSync(path.join(__dirname, "..", "engine", "terracron_engine", "live", "state.py"), "utf8");
  check("readout: engine settings spec accepts activeLayers off / corner", /"activeLayers": _pick\("activeLayers", "off", "corner"\)/.test(st));
  const py = require("child_process").spawnSync("python3", ["-c", "from terracron_engine.live.state import validate_settings as v\nprint(v({'activeLayers': 'corner'})['activeLayers'])\ntry:\n v({'activeLayers': 'x'}); print('accepted')\nexcept Exception: print('rejected')"],
    { cwd: path.join(__dirname, "..", "engine"), encoding: "utf8" });
  check("readout: the engine validates activeLayers (corner kept, junk rejected)", /^corner\nrejected$/.test((py.stdout || "").trim()), (py.stdout || "") + (py.stderr || "").slice(-200));
  const css = fs.readFileSync(path.join(WEB, "style.css"), "utf8");
  const rule = (css.match(/#active-layers\s*\{([^}]*)\}/) || [])[1] || "";
  check("readout: css has no box border, the credit line's shadow, a vw/vh size", rule && !/border\s*:/.test(rule) && /text-shadow:\s*0 0 4px #000/.test(rule) && /font-size:[^;]*v[wh]/.test(rule), rule);
  check("readout: css marks stale rows amber like the legends", /#active-layers\s+\.stale\s*\{[^}]*#ff9a6a/.test(css));
  check("readout: index.html has the element, hidden until used", /<div id="active-layers"[^>]*hidden/.test(fs.readFileSync(path.join(WEB, "index.html"), "utf8")));
}

// ---- D2-3: the analemma as one closed stroked figure with month ticks and a ring at today; its sizes keyed off viewport height (the sun marker's are not: FX-D2) ----
function recCtx() {                                    // a 2D context that records what is drawn
  const log = [];
  const c = { log, globalAlpha: 1, lineWidth: 1 };
  for (const m of ["beginPath", "moveTo", "lineTo", "closePath", "save", "restore", "fillText", "strokeText", "setLineDash", "ellipse"]) c[m] = (...a) => log.push([m, ...a]);
  c.arc = (...a) => log.push(["arc", ...a]);
  c.fill = () => log.push(["fill", c.fillStyle]);
  c.stroke = () => log.push(["stroke", c.lineWidth, c.strokeStyle]);
  c.measureText = () => ({ width: 10 });
  c.createRadialGradient = (...a) => { log.push(["grad", ...a]); return { addColorStop() {} }; };
  return c;
}
function sky(w, hh, mech) {
  const h = load("?display=main", { vw: w, vh: hh });
  h.run(`SETS = { default: { set: "open", mode: "oceanic" }, sets: { open: { modes: { oceanic: {} } } }, zooms: [], overlays: {} };
    S.set = "open"; S.mode = "oceanic"; ${mech ? 'S.displayMode = "mechanical";' : ""} computeView(); computeLayout(); S.analemma = true; S.sun = true;
    globalThis.__T = new Date(Date.UTC(2026, 5, 10, 15, 30));
    globalThis.__draw = (f) => { const c = __rec(); f(c); return c.log; };`);
  h.ctx.__rec = recCtx;
  return h;
}
function testAnalemma() {
  const K = 2160, REF = { scale: 3840 / 1920, sunR: 3840 / 260 };        // today's values on a 3840 x 2160 screen (map 3840 px wide)
  const sizes = (h) => {
    const sun = h.J("__draw((c) => drawSunMarker(c, sunPosition(__T)))").find((x) => x[0] === "grad");
    const ana = h.J("__draw((c) => drawAnalemma(c, __T))");
    const ticks = ana.filter((x) => x[0] === "arc");
    return { sunR: sun[6] / 2.6, tick: ticks.length ? Math.min(...ticks.map((x) => x[3])) : null, ana };
  };
  const dot = 1.3;
  // FX-D2: the sun marker (on by default) stays on master's formula exactly; only the analemma (off by default)
  // keys off viewport height. Master's own drawSunMarker is loaded beside today's and both are measured.
  const git = require("child_process").spawnSync("git", ["show", "master:web/sky.js"], { cwd: path.join(__dirname, ".."), encoding: "utf8" });
  const mfn = git.status === 0 && (git.stdout.match(/\nfunction drawSunMarker\(c, sun\) \{[\s\S]*?\n\}\n/) || [])[0];
  const masterR = (h) => { if (!mfn) return null; h.run(mfn.replace("function drawSunMarker(", "globalThis.__masterSun = function (")); 
    return h.J("__draw((c) => __masterSun(c, sunPosition(__T)))").find((x) => x[0] === "grad")[6] / 2.6; };
  check("analemma: master's sun marker code was found to compare against", !!mfn, git.stderr);
  for (const [w, hh, mech] of [[3840, 2160], [1920, 1200], [2560, 1440], [3840, 2160, true], [1920, 1200, true]]) {
    const h = sky(w, hh, mech), s = sizes(h), want = masterR(h), f = h.run("Math.max(6, layout.mapW / 260)");
    check(`sun marker: at ${w}x${hh}${mech ? " Mechanical" : ""} the radius equals master's (${want && want.toFixed(3)})`, want !== null && Math.abs(s.sunR - want) < 1e-9 && Math.abs(s.sunR - f) < 1e-9, s.sunR + " vs " + want);
  }
  const s4k = sizes(sky(3840, 2160));
  check("analemma: at 3840x2160 the sun marker radius equals today's (mapW/260)", Math.abs(s4k.sunR - REF.sunR) < 1e-9, s4k.sunR);
  check("analemma: at 3840x2160 a month tick equals today's month dot (2 x size x mapW/1920)", Math.abs(s4k.tick - 2 * dot * REF.scale) < 1e-9, s4k.tick);
  for (const [w, hh] of [[2560, 1440], [3440, 1440]]) {
    const s = sizes(sky(w, hh)), k = hh / K;
    check(`analemma: at ${w}x${hh} the month ticks scale by ${hh}/2160`, Math.abs(s.tick - 2 * dot * REF.scale * k) < 1e-9, s.tick + " vs " + 2 * dot * REF.scale * k);
  }
  const sm = sizes(sky(3840, 2160, true));
  check("analemma: Mechanical mode at 3840x2160 keys the analemma off height too (same ticks as standard)", Math.abs(sm.tick - 2 * dot * REF.scale) < 1e-9, sm.tick);

  const h = sky(3840, 2160);
  const log = s4k.ana, n = Math.max(1, log.filter((x) => x[0] === "moveTo").length);   // world copies drawn
  const strokes = log.filter((x) => x[0] === "stroke"), closes = log.filter((x) => x[0] === "closePath");
  const moves = log.filter((x) => x[0] === "moveTo"), lines = log.filter((x) => x[0] === "lineTo");
  check("analemma: one stroked closed figure plus one ring (two strokes)", strokes.length === 2, strokes.length);
  check("analemma: the figure is one closed path per world copy, through every day of the year", closes.length === n && moves.length === n && lines.length === 364 * n, [closes.length, moves.length, lines.length, n].join());
  check("analemma: the figure's stroke width goes through strokeW()", strokes.length && Math.abs(strokes[0][1] - h.run(`strokeW(1.5 * ${dot})`)) < 1e-9, strokes[0][1]);
  const ticks = log.filter((x) => x[0] === "arc");
  const ring = ticks[ticks.length - 1], sp = h.J("(() => { const s = sunPosition(__T); return [lonToX(s.lon / DEG), latToY(s.lat)]; })()");
  check("analemma: the dots are kept as 12 month ticks (per world copy), filled", ticks.length - 1 === 12 * n && log.filter((x) => x[0] === "fill").length === 12 * n, ticks.length);
  check("analemma: the ring's centre is today's sun position", ring && Math.abs(ring[1] - sp[0]) < 0.5 && Math.abs(ring[2] - sp[1]) < 0.5, JSON.stringify([ring && ring.slice(1, 4), sp]));
  check("analemma: the ring is stroked last, larger than a month tick", log[log.length - 1][0] === "stroke" && ring && ring[3] > s4k.tick, ring && ring[3]);
}

// ---- D2-4: the ISS picture is hidden, or moves to the next stream, when its stream is down or its page never loads ----
function pipPage(search, status) {
  const h = load(search);
  h.run(`MAN = { layers: { "iss-cameras": { id: "iss-cameras", name: "ISS camera streams", kind: "client", order: 80, opacity: 1, cadence: 1800,
      config: { feature: "iss_video", embed: "https://www.youtube.com/embed/live_stream?channel=X&autoplay=1&mute=1" },
      embed: "https://www.youtube.com/embed/HDHDHDHDHD1?autoplay=1&mute=1",
      streams: { hd: { title: "HD", embed: "https://www.youtube.com/embed/HDHDHDHDHD1?autoplay=1&mute=1" },
                 live: { title: "Live", embed: "https://www.youtube.com/embed/LVLVLVLVLV2?autoplay=1&mute=1" } },
      status: ${JSON.stringify(status || { data_time: Date.now() / 1000 - 60 })} } } };
    S.layers = { "iss-cameras": 100 }; S.pipStream = "hd"; S.clockPos = "bottom";
    globalThis.__T = 5000000; pipNow = () => __T;
    globalThis.__pip = () => { updatePip(); const f = $("pip"), v = f && !f.removed && f.firstChild;
      return { shown: !!(v && f.style.display !== "none" && v.src), src: v ? v.src || "" : "" }; };`);
  return h;
}
function testPip() {
  const down = { data_time: Date.now() / 1000 - 4000, error: "no ISS stream on NASA's Live tab (0 live streams)", fresh: "error" };
  let h = pipPage("?display=main&pipcheck=1", down);
  let r = h.J("__pip()");
  check("pip: a manifest that marks the stream down shows no iframe", !r.shown, JSON.stringify(r));
  h = pipPage("?display=main", down);
  check("pip: off by default (no ?pipcheck=1): unchanged, the stored stream is still shown", h.J("__pip()").shown);
  h = pipPage("?display=main");
  for (let i = 0; i < 5; i++) { h.run("__T += 60000"); r = h.J("__pip()"); }
  check("pip: off by default: a stream that never loads stays as before", r.shown && /HDHDHDHDHD1/.test(r.src), r.src);

  h = pipPage("?display=main&pipcheck=1");
  r = h.J("__pip()");
  check("pip: a live stream is shown (url unchanged: no player API)", r.shown && r.src === "https://www.youtube.com/embed/HDHDHDHDHD1?autoplay=1&mute=1", r.src);
  h.run("__T += 20000"); r = h.J("__pip()");
  check("pip: still waiting inside the timeout", r.shown && /HDHDHDHDHD1/.test(r.src), r.src);
  h.run("__T += 15000"); r = h.J("__pip()");
  check("pip: a stream that never signals ready (no load) within the timeout gives way to the next stream", r.shown && /LVLVLVLVLV2/.test(r.src), r.src);
  h.run("__T += 35000"); r = h.J("__pip()");
  check("pip: with every stream past the timeout the frame is hidden", !r.shown, JSON.stringify(r));
  h.run("__T += 11 * 60000"); r = h.J("__pip()");
  check("pip: ... and retried later", r.shown && /HDHDHDHDHD1/.test(r.src), JSON.stringify(r));

  h = pipPage("?display=main&pipcheck=1");
  h.J("__pip()");
  h.run(`$("pip").firstChild.fire("load")`);
  for (let i = 0; i < 10; i++) { h.run("__T += 60000"); r = h.J("__pip()"); }
  check("pip: a stream whose page loaded stays up", r.shown && /HDHDHDHDHD1/.test(r.src), r.src);
  const src = fs.readFileSync(path.join(WEB, "sky.js"), "utf8");
  // FX-D4: an iframe fires no "error" for a network or HTTP failure, so no listener pretends to catch one;
  // the comment says the load timeout alone does the work
  h = pipPage("?display=main&pipcheck=1");
  h.J("__pip()");
  const nerr = h.run(`($("pip").firstChild.handlers.error || []).length`);
  check("pip: no dead iframe error listener", nerr === 0, nerr);
  const note = (src.match(/\/\/ Down-stream check[\s\S]*?\nconst PIP_LOAD_MS/) || [""])[0];
  check("pip: the check's comment says only the load timeout does the work", /only the load timeout/i.test(note) && !/load \/ error events/.test(note), note.slice(0, 80));
  check("pip: the player's postMessage API stays unused (the earlier watchdog stays gone)", !/enablejsapi|postMessage|addEventListener\("message"/.test(src));
}

if (require.main === module) (async () => {
  await testFade();
  testReadout();
  testAnalemma();
  testPip();
  console.log(bad ? `\n${bad} FAILED` : "\nall ok");
  process.exit(bad ? 1 : 0);
})().catch((e) => { console.error(e); process.exit(1); });
module.exports = { load };
