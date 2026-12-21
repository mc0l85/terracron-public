#!/usr/bin/env node
// Self-test for how the display page recovers on its own (run: node tools/test_page_recovery.js).
// The real web scripts load unchanged into a vm with browser stubs: a fake Image (each url loads or fails as the
// test says), a fake fetch, and a timer list the test fires by hand. Nothing runs by itself: every retry is a
// timer the test can see (its delay) and fire.
//   1. the image cache lets go of a layer image when its texture is released (shared / still-wanted ones stay)
//   2. a base map that failed to download is retried later (backed off), the old map stays, a late result of an
//      older choice changes nothing
//   3. an error while the page starts is retried with a growing delay (capped), and the wiring is done once
//   4. the on-screen menu's Reload goes through reloadPage() (closes the ISS video first)
"use strict";
process.env.TZ = "UTC";
const vm = require("vm"), fs = require("fs"), path = require("path");
const WEB = path.join(__dirname, "..", "web");

function load(files, opts = {}) {
  const h = { store: {}, timers: [], raf: 0, listeners: {}, imgBad: new Set(), imgPending: {}, loads: [], reloads: 0, fetchOk: true, pipSrc: "x", pipRemoved: false };
  const el = () => new Proxy(function () {}, {
    get: (t, k) => (k === "then" ? undefined : k === "textContent" ? "" : k === "style" || k === "classList" ? new Proxy({}, { get: () => () => {}, set: () => true })
      : k === Symbol.toPrimitive ? () => 1 : k === "width" || k === "height" ? 100 : () => el()),
    set: () => true,
  });
  const errBox = { hidden: true, textContent: "" };
  h.errBox = errBox;
  class FakeImage {
    set src(u) {
      h.loads.push(u);
      const done = () => (h.imgBad.has(u) ? this.onerror() : this.onload());
      if (h.imgPending[u]) h.imgPending[u].push(done); else Promise.resolve().then(done);
    }
    get naturalWidth() { return 10; }
    get naturalHeight() { return 10; }
  }
  const ctx = vm.createContext({
    console: { log() {}, error() {}, warn() {} }, URLSearchParams, URL, AbortController, Intl, Image: FakeImage, HTMLCanvasElement: class {},
    fetch: async (u) => {
      if (!h.fetchOk) throw new Error("network down");
      if (/sets\.json/.test(u)) return { ok: true, status: 200, json: async () => h.sets };
      return { ok: false, status: 404, json: async () => ({}) };
    },
    location: { search: "?display=main", origin: "http://test", reload() { h.reloads++; } },
    localStorage: { getItem: (k) => (k in h.store ? h.store[k] : null), setItem: (k, v) => { h.store[k] = String(v); } },
    document: {
      getElementById: (id) => (id === "error" ? errBox : id === "pip" ? { querySelector: () => ({ set src(v) { h.pipSrc = v; } }), remove() { h.pipRemoved = true; } } : el()),
      createElement: () => el(), body: el(), documentElement: el(), addEventListener() {}, fonts: null,
    },
    window: { addEventListener(n) { h.listeners[n] = (h.listeners[n] || 0) + 1; }, innerWidth: 1920, innerHeight: 1080, devicePixelRatio: 1 },
    getComputedStyle: () => ({ getPropertyValue: () => "" }), matchMedia: () => ({ matches: false }),
    navigator: {}, EventSource: function () { return el(); },
    setInterval() { return 1; }, clearInterval() {},
    setTimeout(fn, ms) { const t = { fn, ms, live: true }; h.timers.push(t); return t; }, clearTimeout(t) { if (t) t.live = false; },
    requestAnimationFrame(fn) { if (fn && fn.name === "loop") h.raf++; return 1; },
    performance: { now: () => 0 },
  });
  for (const f of files) vm.runInContext(fs.readFileSync(path.join(WEB, f), "utf8"), ctx, { filename: f });
  h.run = (code) => vm.runInContext(code, ctx);
  h.pending = () => h.timers.filter((t) => t.live);
  h.fire = async (t) => { t.live = false; t.fn(); for (let i = 0; i < 40; i++) await Promise.resolve(); };    // let the awaited chain settle
  h.settle = async () => { for (let i = 0; i < 60; i++) await Promise.resolve(); };
  return h;
}
const APP = ["ids.js", "styles.js", "schema.js", "common.js", "app.js", "layers.js", "sky.js", "anim.js", "live.js"];
const SETS = { default: { set: "a", mode: "m" }, sets: { a: { label: "A", lights: "l.png", modes: { m: { label: "M", url: "m1.png" }, n: { label: "N", url: "m2.png" }, o: { label: "O", url: "m3.png" } } } } };

let bad = 0;
function check(name, ok, detail) {
  if (!ok) bad++;
  console.log((ok ? "ok   " : "FAIL ") + name + (!ok && detail !== undefined ? ` (${detail})` : ""));
}
const has = (h, u) => h.run(`IMG_CACHE.has(${JSON.stringify(u)})`);

process.on("exit", (c) => { if (!c) console.log("(exited before finishing: a promise never resolved)"); });
(async () => {
  // ---- 1. image cache --------------------------------------------------------------------------------------------
  {
    const h = load(APP);
    for (const u of ["layer1.png", "layer2.png", "shared.png"]) await h.run(`getTexture(${JSON.stringify(u)})`);
    await h.run(`loadImage("part.png")`);                              // a base-map part: no layer texture, reused on every toggle
    check("1 images are cached while their texture is held", has(h, "layer1.png") && has(h, "layer2.png") && has(h, "part.png"));
    h.run(`releaseUnwanted({ img: new Set(["layer2.png", "shared.png"]), json: new Set() })`);
    check("1 a released layer image leaves the image cache", !has(h, "layer1.png"), "layer1.png still cached");
    check("1 a texture still wanted (another layer, a timelapse frame) keeps its image", has(h, "layer2.png") && has(h, "shared.png"));
    check("1 a base-map part is untouched", has(h, "part.png"));
    check("1 the texture of a wanted image is kept", h.run(`!!LTEX["layer2.png"] && !LTEX["layer1.png"]`));
  }

  // ---- 2. base map download ---------------------------------------------------------------------------------------
  {
    const h = load(APP);
    h.sets = SETS;
    h.run(`SETS = ${JSON.stringify(SETS)}; S.set = "a"; S.mode = "m";`);
    h.imgBad.add("m1.png");
    let threw = null;
    try { await h.run("ensureTextures()"); } catch (e) { threw = e; }
    check("2 a failed first download does not throw out of ensureTextures", !threw, threw && threw.message);
    const retry = h.pending();
    check("2 a retry is scheduled, not immediate", retry.length === 1 && retry[0].ms >= 1000, JSON.stringify(retry.map((t) => t.ms)));
    h.imgBad.clear();
    if (retry.length) await h.fire(retry[0]);
    check("2 the retry loads the map once the network is back", h.run("!!texBase && baseUrl === 'm1.png'"), h.run("String(baseUrl)"));
    check("2 no retry stays queued after success", h.pending().length === 0);

    // a failure keeps the map on screen and backs off
    const shown = h.run("texBase");
    h.imgBad.add("m2.png"); h.run(`S.mode = "n"`);
    h.timers.length = 0;
    try { await h.run("ensureTextures()"); } catch (e) { /* RED: thrown */ }
    check("2 the old map stays while the new one cannot download", h.run("texBase") === shown && h.run("baseUrl") === "m1.png");
    const d1 = h.pending().map((t) => t.ms);
    if (h.pending().length) await h.fire(h.pending()[0]);
    const d2 = h.pending().map((t) => t.ms);
    check("2 a second failure waits longer (no tight loop)", d1.length === 1 && d2.length === 1 && d2[0] > d1[0], JSON.stringify([d1, d2]));
    let last = d2[0] || 0;
    for (let i = 0; i < 12 && h.pending().length; i++) { await h.fire(h.pending()[0]); if (h.pending().length) last = h.pending()[0].ms; }
    check("2 the wait is capped (between 1 min and 10 min)", last >= 60000 && last <= 600000, last);
    h.imgBad.clear();
    if (h.pending().length) await h.fire(h.pending()[0]);
    check("2 it recovers when the download works again", h.run("baseUrl") === "m2.png");

    // a late result of an older choice changes nothing
    const g = load(APP);
    g.run(`SETS = ${JSON.stringify(SETS)}; S.set = "a"; S.mode = "m";`);
    g.imgPending["m1.png"] = []; g.imgBad.add("m1.png");
    const first = g.run("ensureTextures()").catch(() => {});             // m1 is slow, and will fail
    await g.settle();
    g.run(`S.mode = "o"`);
    await g.run("ensureTextures()");                                      // the newer choice loads fine
    g.timers.length = 0;
    g.imgPending["m1.png"].forEach((f) => f());
    await first; await g.settle();
    check("2 a late failure of an older choice schedules nothing and keeps the newer map", g.pending().length === 0 && g.run("baseUrl") === "m3.png" && g.run("texKey").startsWith("m3.png"),
      g.run("texKey") + " / " + g.pending().length);
  }

  // ---- 3. page start ----------------------------------------------------------------------------------------------
  {
    const h = load(APP);
    h.sets = SETS; h.fetchOk = false;
    await h.run("main()"); await h.settle();
    const first = h.pending();
    check("3 an error at start shows the message", h.errBox.hidden === false && /failed to start/.test(h.errBox.textContent), h.errBox.textContent);
    check("3 and schedules a retry that is not immediate", first.length === 1 && first[0].ms >= 1000, JSON.stringify(first.map((t) => t.ms)));
    const delays = first.map((t) => t.ms);
    for (let i = 0; i < 12 && h.pending().length; i++) { await h.fire(h.pending()[0]); await h.settle(); delays.push(...h.pending().map((t) => t.ms)); }
    check("3 a permanent error backs off to between 1 and 10 minutes", delays.length > 3 && delays[delays.length - 1] >= 60000 && delays[delays.length - 1] <= 600000 && delays.every((d, i) => i === 0 || d >= delays[i - 1]), JSON.stringify(delays));
    h.fetchOk = true;
    if (h.pending().length) await h.fire(h.pending()[0]);
    await h.settle();
    check("3 it starts by itself when the server is back", h.run("window.TERRACRON_READY") === true && h.errBox.hidden === true, h.errBox.textContent);

    // a failure late in the start (after the one-time wiring) must not wire twice on the retry
    const g = load(APP);
    g.sets = SETS;
    g.run(`let __n = 0; const __live = liveConnect; liveConnect = () => { if (!__n++) throw new Error("late failure"); return __live(); };`);
    await g.run("main()"); await g.settle();
    const t = g.pending().filter((x) => x.ms >= 1000);
    check("3 a late failure is retried too", t.length >= 1, g.errBox.textContent);
    if (t.length) await g.fire(t[0]);
    await g.settle();
    check("3 started after the retry", g.run("window.TERRACRON_READY") === true);
    check("3 the one-time wiring ran once (resize listener, frame loop) and the step after the failure still ran", g.listeners.resize === 1 && g.raf === 1, `resize ${g.listeners.resize} loop ${g.raf}`);
  }

  // ---- 4. the menu's Reload ---------------------------------------------------------------------------------------
  {
    const h = load([...APP, "menu.js"]);
    h.run("menuCtx().run.reload()");
    check("4 menu Reload closes the ISS video first (reloadPage)", h.pipSrc === "about:blank" && h.pipRemoved, h.pipSrc);
    check("4 and does not reload the page at once", h.reloads === 0);
    check("4 and reloads after the pause", h.pending().some((t) => t.ms >= 1000), JSON.stringify(h.pending().map((t) => t.ms)));
  }

  console.log(bad ? `${bad} FAILED` : "all ok");
  process.exit(bad ? 1 : 0);
})().catch((e) => { console.log("FAIL " + (e && e.stack || e)); process.exit(1); });
