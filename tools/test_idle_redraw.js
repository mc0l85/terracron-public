#!/usr/bin/env node
// Self-test for the idle redraw pace of loop() in web/app.js (run: node tools/test_idle_redraw.js).
// The scripts load unchanged into a vm with browser stubs, a simulated clock (Date, performance.now and the
// animation-frame timestamps move together at 60 frames a second) and a recording drawGL(): the real loop(),
// draw() and requestDraw() run, and every map draw is counted with the simulated time it happened at.
// Nothing animated: the map may be drawn as rarely as a visible pixel can change (about every 10 s on the world
// map with no seconds shown), at once when the displayed minute turns, and as often as before for everything
// that shows seconds, moves or arrives.
"use strict";
process.env.TZ = "UTC";
const vm = require("vm"), fs = require("fs"), path = require("path");
const WEB = path.join(__dirname, "..", "web");
const FRAME = 1000 / 60;

function load() {
  const h = { sim: Date.UTC(2026, 5, 21, 12, 0, 30), draws: [], raf: [], store: {} };
  const el = () => new Proxy(function () {}, {
    get: (t, k) => (k === "style" || k === "classList" ? new Proxy({}, { get: () => () => {}, set: () => true })
      : k === Symbol.toPrimitive ? () => 1 : k === "width" || k === "height" ? 100 : () => el()),
    set: () => true,
  });
  class FakeDate extends Date {
    constructor(...a) { if (a.length) super(...a); else super(h.sim); }
    static now() { return h.sim; }
  }
  const ctx = vm.createContext({
    console, URLSearchParams, URL, AbortController, Intl, Date: FakeDate,
    fetch: async () => ({ ok: true, status: 200, json: async () => ({}) }),
    location: { search: "?display=main", origin: "http://test", reload() {} },
    localStorage: { getItem: (k) => (k in h.store ? h.store[k] : null), setItem: (k, v) => { h.store[k] = String(v); } },
    document: { getElementById: () => el(), createElement: () => el(), body: el(), documentElement: el(), addEventListener() {}, fonts: null },
    window: { addEventListener() {}, innerWidth: 1920, innerHeight: 1080, devicePixelRatio: 1 }, navigator: {}, EventSource: function () {},
    setInterval() { return 1; }, clearInterval() {}, setTimeout() { return 1; }, clearTimeout() {},
    requestAnimationFrame(fn) { h.raf.push(fn); return h.raf.length; },
    performance: { now: () => h.sim - h.t0 },
  });
  h.t0 = h.sim;
  for (const f of ["ids.js", "styles.js", "schema.js", "common.js", "app.js", "layers.js", "sky.js", "anim.js", "live.js"]) {
    vm.runInContext(fs.readFileSync(path.join(WEB, f), "utf8"), ctx, { filename: f });
  }
  h.run = (code) => vm.runInContext(code, ctx);
  h.J = (code) => JSON.parse(h.run(`JSON.stringify(${code})`));
  // a drawable page: the textures exist, the map is 1920x1080 on the world, drawGL only records
  h.run(`texBase = {}; texLights = {}; layout.vw = 1920; layout.vh = 1080; layout.dpr = 1; layout.header = 60;
         layout.mapX = 0; layout.mapY = 60; layout.mapW = 1920; layout.mapH = 1020; layout.mech = null;
         S.seconds = false; S.timeMode = "live"; S.utc = true; computeView();
         drawGL = () => { __rec(); };`);
  ctx.__rec = () => { h.draws.push(h.sim - h.t0); };
  h.setup = (code) => h.run(code);
  // run `ms` of simulated time at 60 frames a second; `at` = [[ms, fn]] events fired when their time comes
  h.go = (ms, at = []) => {
    const end = h.sim + ms, ev = at.map(([d, fn]) => [h.sim + d, fn]);
    while (h.sim < end) {
      h.sim += FRAME;
      for (const e of ev) if (e[1] && h.sim >= e[0]) { const fn = e[1]; e[1] = null; fn(); }
      const q = h.raf.splice(0);
      for (const fn of q) fn(h.sim - h.t0);
    }
  };
  h.start = () => { h.raf.length = 0; h.run("requestAnimationFrame(loop)"); h.go(3 * FRAME); };    // the first frame draws (nothing drawn yet)
  h.afterDraw = () => { const n = h.draws.length; while (h.draws.length === n) h.go(FRAME); h.go(200); };   // just past a draw: the next idle one is ~10 s away
  h.count = (from, to) => h.draws.filter((d) => d >= from && d < to).length;
  h.gaps = (from) => { const d = h.draws.filter((x) => x >= from); return d.slice(1).map((x, i) => x - d[i]); };
  return h;
}

let bad = 0;
function check(name, ok, detail) {
  if (!ok) bad++;
  console.log((ok ? "ok   " : "FAIL ") + name + (!ok && detail !== undefined ? ` (${detail})` : ""));
}
const mx = (a) => (a.length ? Math.max(...a) : 0);
const sec = (n) => Math.round(n / 100) / 10;

// ---- 1. idle world map, no seconds: ~every 10 s, plus one draw when the minute turns ---------------------------------
{
  const h = load();
  h.start();
  const t0 = h.sim - h.t0;                          // 12:00:30.05 on the simulated clock
  h.go(120000);
  const n = h.count(t0, t0 + 120000);
  check("1: idle world map, no seconds: at most 15 draws in 120 s (the old loop drew 120)", n <= 15, n);
  check("1: ... but it is not frozen: at least 11 (every 10 s at the slowest)", n >= 11, n);
  check("1: ... no gap between draws over 10.1 s", mx(h.gaps(t0)) <= 10100, sec(mx(h.gaps(t0))) + " s");
  // the minute turns at 12:01:00 (sim +29.95 s) and 12:02:00 (+89.95 s): a draw within 0.1 s after each
  for (const m of [60, 120]) {
    const edge = m * 1000 - 30000 + t0 - 50;        // the clock reaches hh:mm:00 here
    const first = h.draws.find((d) => d >= edge - 100);
    check(`1: a draw within 0.1 s after the clock turns to 12:0${m / 60}`, first !== undefined && first - edge <= 100 && first - edge >= -100, first === undefined ? "none" : sec(first - edge) + " s");
  }
}

// ---- 2. seconds on the clock: once a second as before --------------------------------------------------------------
{
  const h = load(); h.run("S.seconds = true"); h.start();
  const t0 = h.sim - h.t0; h.go(60000);
  const n = h.count(t0, t0 + 60000), g = mx(h.gaps(t0));
  check("2: seconds shown: about one draw a second (58..62 in 60 s), no gap over 1.1 s", n >= 58 && n <= 62 && g <= 1100, `${n} draws, max gap ${sec(g)} s`);
}

// ---- 3. Mechanical mode: once a second at least -------------------------------------------------------------------
{
  const h = load();
  h.run(`S.displayMode = "mechanical"; S.seconds = false; layout.mech = { g: { radius: 10 } };
         drawWell = drawFilm = drawRollers = drawDeck = () => {}`);   // (the film's own painting and its instruments' canvas are not under test: loop()'s pace is)
  h.start();
  const t0 = h.sim - h.t0; h.go(60000);
  const n = h.count(t0, t0 + 60000), g = mx(h.gaps(t0));
  check("3: Mechanical mode: no gap over 1.1 s, 58+ draws in 60 s", n >= 58 && g <= 1100, `${n} draws, max gap ${sec(g)} s`);
}

// ---- 4. fast time, a satellite layer, and a layer easing in: full pace (30 a second) -------------------------------------
for (const [name, setup] of [
  ["fast time", `S.timeMode = "fast"; resetClock()`],
  ["an orbit layer", `MAN = { layers: { iss: { id: "iss", order: 1, tle: "x" } } }; S.layers = { iss: { on: true, opacity: 80 } }; opacityOf = (id) => 80`],
  ["an animated layer", `MAN = { layers: { rip: { id: "rip", order: 1, anim: { type: "strikes" } } } }; opacityOf = (id) => 80`],
]) {
  const h = load(); h.run(setup); h.start();
  const t0 = h.sim - h.t0; h.go(10000);
  const n = h.count(t0, t0 + 10000), g = mx(h.gaps(t0));
  check(`4: ${name}: about 30 draws a second (280+ in 10 s), no gap over 0.1 s`, n >= 280 && g <= 100, `${n} draws, max gap ${sec(g)} s`);
}
{   // ... and the frame after an animation ends is still drawn (the last picture without it)
  const h = load();
  h.run(`MAN = { layers: { rip: { id: "rip", order: 1, anim: { type: "strikes" } } } }; opacityOf = (id) => 80`);
  h.start(); h.go(2000);
  let off = 0;
  h.go(5000, [[1000, () => { h.run(`MAN = { layers: {} }`); off = h.sim - h.t0; }]]);
  const after = h.draws.filter((d) => d >= off);
  check("4: when the animation ends a frame is drawn at once, then the pace drops", after.length >= 1 && after[0] - off <= 40 && h.count(off + 1000, off + 3000) <= 2, `first ${after.length ? sec(after[0] - off) : "none"} s, then ${h.count(off + 1000, off + 3000)} in 2 s`);
}

// ---- 5. manual time runs at the same idle pace (it passes at the real rate) --------------------------------------------
{
  const h = load(); h.run(`S.timeMode = "manual"; S.manualTime = "2026-03-20T12:00"; resetClock()`); h.start();
  const t0 = h.sim - h.t0; h.go(60000);
  const n = h.count(t0, t0 + 60000);
  check("5: manual time, no seconds: idle pace (4..9 draws in 60 s)", n >= 4 && n <= 9, n);
}

// ---- 6. zoomed region: the day/night line moves more pixels, so draws come more often ----------------------------------
{
  const z = load();
  z.run(`S.zoom = "JP"; Object.assign(view, { u0: 0.8222, du: 0.1111, v0: 0.3517, dv: 0.064, zoom: { id: "JP" }, classic: false });
         layout.mapW = 1920; layout.mapH = 1920 * 0.064 / 0.1111; layout.mapH = 1020`);
  z.start();
  const t0 = z.sim - z.t0; z.go(60000);
  const pxPerS = z.J("worldPx() * layout.dpr / 86400"), g = mx(z.gaps(t0));
  check("6: zoom JP (0.11 of the world wide): the sun moves " + pxPerS.toFixed(2) + " px/s; no more than 0.55 px between draws", g / 1000 * pxPerS <= 0.55, `${sec(g)} s gap = ${(g / 1000 * pxPerS).toFixed(2)} px`);
  check("6: ... and not faster than before: at most one draw a second", g >= 900, sec(g) + " s");
  const w = load(); w.start(); const w0 = w.sim - w.t0; w.go(60000);
  const wpx = w.J("worldPx() * layout.dpr / 86400"), wg = mx(w.gaps(w0));
  check("6: world map: the sun moves " + wpx.toFixed(3) + " px/s, so 10 s is " + (10 * wpx).toFixed(2) + " px (under half a pixel)", 10 * wpx <= 0.5, (10 * wpx).toFixed(2));
  // 4K and a 2x display: the physical pixels count
  const k = load(); k.run("layout.vw = 3840; layout.mapW = 3840; layout.dpr = 1"); k.start(); const k0 = k.sim - k.t0; k.go(60000);
  check("6: a 3840 px map: no more than 0.55 physical px between draws", mx(k.gaps(k0)) / 1000 * k.J("worldPx() * layout.dpr / 86400") <= 0.55, sec(mx(k.gaps(k0))) + " s");
}

// ---- 7. things that must still show within a second (the old loop caught them within one) ---------------------------------
{
  const h = load(); h.start(); h.go(35000);                                // idle: the next draw is up to 10 s away
  // (a) a settings change through the sanctioned route: requestDraw()
  let n0 = h.draws.length, tAt = 0;
  h.go(1000, [[300, () => { h.run("S.dark = 20; requestDraw()"); tAt = h.sim - h.t0; }]]);
  const d1 = h.draws.slice(n0).find((d) => d >= tAt);
  check("7: a requestDraw() is drawn on the next frame", d1 !== undefined && d1 - tAt <= 40, d1 === undefined ? "none" : sec(d1 - tAt) + " s");
  // (b) a state change nobody announced: the once-a-second check finds it
  h.afterDraw(); n0 = h.draws.length;
  h.go(2500, [[100, () => { h.run("S.line = 'soft'; S.moonOpacity = 90"); tAt = h.sim - h.t0; }]]);
  const d2 = h.draws.slice(n0).find((d) => d >= tAt);
  check("7: a settings change that forgot requestDraw() shows within 1.1 s", d2 !== undefined && d2 - tAt <= 1100, d2 === undefined ? "none" : sec(d2 - tAt) + " s");
  // (c) a window resize that forgot to ask for a frame
  h.afterDraw(); n0 = h.draws.length;
  h.go(2500, [[100, () => { h.run("layout.vw = 1280; layout.vh = 720; layout.mapW = 1280"); tAt = h.sim - h.t0; }]]);
  const d3 = h.draws.slice(n0).find((d) => d >= tAt);
  check("7: a size change shows within 1.1 s", d3 !== undefined && d3 - tAt <= 1100, d3 === undefined ? "none" : sec(d3 - tAt) + " s");
  // (d) a manual-time change by settings (applySettings -> settingsChanged -> requestDraw)
  h.run("settingsChanged = () => { requestDraw(); }");
  h.afterDraw(); n0 = h.draws.length;
  h.go(500, [[100, () => { h.run(`applySettings({ timeMode: "manual", manualTime: "2026-12-21T06:00" })`); tAt = h.sim - h.t0; }]]);
  const d4 = h.draws.slice(n0).find((d) => d >= tAt);
  check("7: switching to manual time is drawn on the next frame", d4 !== undefined && d4 - tAt <= 40, d4 === undefined ? "none" : sec(d4 - tAt) + " s");
}
{   // live items that age out are dropped by prune() every minute: the map must be redrawn then
  const h = load();
  h.run(`LIVE["x"] = new Map([["a", { id: "a", t: 0, expires: 1 }]]); MAN = { layers: {} }`);
  h.start(); h.go(15000);
  const n0 = h.draws.length; let tAt = 0;
  h.go(500, [[100, () => { h.run("prune()"); tAt = h.sim - h.t0; }]]);
  const d = h.draws.slice(n0).find((x) => x >= tAt);
  check("7: pruning expired live items is drawn on the next frame", h.run('LIVE["x"].size') === 0 && d !== undefined && d - tAt <= 40, d === undefined ? "none" : sec(d - tAt) + " s");
}

console.log(bad ? `\n${bad} FAILED` : "\nall ok");
process.exit(bad ? 1 : 0);
