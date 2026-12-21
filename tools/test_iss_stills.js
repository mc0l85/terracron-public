#!/usr/bin/env node
// Self-test for the ISS "frames" player in web/sky.js (run: node tools/test_iss_stills.js). The real functions
// (pipHead, pipStale, pipShow, pipFrame) are cut out of sky.js and run against a fake DOM, fake XMLHttpRequest, Image,
// clock and timers. The context holds NOTHING else: a call into the map code (redraw, render) would be a ReferenceError
// and fail the test. Checks: one picture per change; a cross-fade between two stacked images, the old one dropped
// after; no fade to an identical picture; an unreadable picture keeps the old one; a feed change fetches at once and
// ignores a late answer for the old feed; the "no new picture" label; the check costs one HEAD request.
"use strict";
const vm = require("vm"), fs = require("fs"), path = require("path");
const src = fs.readFileSync(process.env.ISS_SKY || path.join(__dirname, "..", "web", "sky.js"), "utf8");
const a = src.indexOf('// The "frames" player'), b = src.indexOf("setInterval(pipFrame");
let bad = 0;
function check(name, ok, detail) { if (!ok) bad++; console.log((ok ? "ok   " : "FAIL ") + name + (!ok && detail !== undefined ? ` (${detail})` : "")); }

class El {
  constructor(tag) { this.tagName = tag.toUpperCase(); this.children = []; this.parentNode = null; this.dataset = {}; this.className = ""; this.hidden = false; this.textContent = ""; this.alt = ""; this.src = ""; this.offsetWidth = 10; }
  get firstChild() { return this.children[0] || null; }
  get isConnected() { let n = this; while (n.parentNode) n = n.parentNode; return n.root === true; }
  get nextSibling() { const c = this.parentNode && this.parentNode.children; return c ? c[c.indexOf(this) + 1] || null : null; }
  append(...c) { for (const x of c) { x.parentNode = this; this.children.push(x); } }
  insertBefore(n, ref) { n.parentNode = this; const i = ref ? this.children.indexOf(ref) : this.children.length; this.children.splice(i, 0, n); }
  removeChild(n) { this.children.splice(this.children.indexOf(n), 1); n.parentNode = null; }
  addEventListener(k, fn) { (this.on = this.on || {})[k] = fn; }
  fire(k) { if (this.on && this.on[k]) this.on[k]({ target: this }); }
  querySelector(sel) { const cls = sel.slice(1); return this.children.find((c) => c.className.split(" ").includes(cls)) || null; }
}
function world(opts) {
  const w = { clock: 1e12, timers: [], intervals: [], xhr: [], images: [], files: {}, heads: 0 };
  const root = new El("div"); root.root = true;
  const f = new El("div"); f.id = "pip";
  const img = new El("img"); img.dataset.feed = "hd";
  const note = new El("div"); note.className = "pip-note";
  const night = new El("div"); night.className = "pip-night"; night.hidden = true;
  const stale = new El("div"); stale.className = "pip-stale"; stale.hidden = true;
  f.append(img, note, night, stale); root.append(f);
  w.f = f; w.img = img; w.night = night; w.stale = stale; w.note = note;
  class XHR {
    open(m, u) { this.m = m; this.u = u; } setRequestHeader() {}
    getResponseHeader(k) { return this.h ? (this.h[k] === undefined ? null : this.h[k]) : null; }
    send() { w.heads++; w.xhr.push(this); }
  }
  class Image extends El { constructor() { super("img"); w.images.push(this); } }
  w.ctx = vm.createContext({
    $: (id) => (id === "pip" ? w.f : null), XMLHttpRequest: XHR, Image, encodeURIComponent, isNaN,
    Date: { now: () => w.clock, parse: Date.parse },
    setTimeout: (fn, ms) => { w.timers.push({ fn, at: w.clock + ms, id: w.timers.length + 1 }); return w.timers.length; },
    clearTimeout: (id) => { const t = w.timers.find((x) => x.id === id); if (t) t.fn = null; },
  });
  vm.runInContext(src.slice(a, b) + "; this.pipFrame = pipFrame; this.PIPF = PIPF; this.PIP_CHECK_MS = PIP_CHECK_MS; this.PIP_FADE_MS = PIP_FADE_MS; this.PIP_STALE_MS = PIP_STALE_MS;", w.ctx);
  w.advance = (ms) => { w.clock += ms; for (const t of w.timers) if (t.fn && t.at <= w.clock) { const fn = t.fn; t.fn = null; fn(); } };
  // the server: files[feed] = { lm: Date ms, len }; answer every pending HEAD, then return how many were answered
  w.answer = () => { const q = w.xhr.splice(0); for (const x of q) {
    const feed = /\/isscam\/(\w+)\.jpg/.exec(x.u)[1], fl = w.files[feed];
    if (!fl || fl.fail) { x.status = fl && fl.fail === 404 ? 404 : 0; fl && fl.fail === 404 ? x.onload() : x.onerror(); continue; }
    x.status = 200; x.h = { "Last-Modified": new Date(fl.lm).toUTCString(), "Content-Length": String(fl.len), Date: new Date(w.clock).toUTCString() }; x.onload();
  } return q.length; };
  w.loadImages = () => { for (const im of w.images.filter((i) => !i.done)) { im.done = true; im.onload(); } };
  w.check = () => { w.ctx.pipFrame(); w.answer(); };
  return w;
}
function t(name, fn) { try { fn(); } catch (e) { check(name, false, "threw " + e.message); } }
const imgs = (w) => w.f.children.filter((c) => c.tagName === "IMG");

t("first picture: shown at once, no fade, never empty", () => {
  const w = world(); w.files.hd = { lm: w.clock - 20000, len: 50000 };
  w.check(); const urls = w.images.map((i) => i.src);
  check("  one download, after the HEAD", urls.length === 1 && /\/isscam\/hd\.jpg\?v=/.test(urls[0]), urls.join());
  w.loadImages();
  check("  the picture is the box's image and there is no overlay", imgs(w).length === 1 && w.img.src === urls[0] && w.img.src !== "", imgs(w).length);
});
t("the same picture is never fetched or faded again", () => {
  const w = world(); w.files.hd = { lm: w.clock - 20000, len: 50000 };
  w.check(); w.loadImages();
  for (let i = 0; i < 10; i++) { w.advance(15000); w.check(); }
  check("  10 checks, still one download, one image, no timers pending", w.images.length === 1 && imgs(w).length === 1 && !w.timers.some((x) => x.fn), w.images.length);
  check("  each check was one HEAD (11 in all)", w.heads === 11, w.heads);
});
t("a new picture cross-fades over two stacked images, then the old one is dropped", () => {
  const w = world(); w.files.hd = { lm: w.clock - 20000, len: 50000 };
  w.check(); w.loadImages(); const first = w.img.src;
  w.advance(60000); w.files.hd = { lm: w.clock - 5000, len: 51000 };
  w.check(); w.loadImages();
  const fade = imgs(w);
  check("  two images, the old one underneath unchanged", fade.length === 2 && fade[0] === w.img && w.img.src === first, fade.length);
  check("  the new one is stacked above it and fading in", fade.length === 2 && /pip-fade/.test(fade[1].className) && /pip-in/.test(fade[1].className) && fade[1].src !== first);
  check("  the labels stay above both pictures",  w.f.children.indexOf(fade[1]) < w.f.children.indexOf(w.note));
  const dur = Number(w.ctx.PIP_FADE_MS);
  w.advance(dur - 500);
  check("  mid-fade both are still there", imgs(w).length === 2);
  w.advance(1000);
  check("  a slow screen has not drawn the fade yet: the old picture stays until it has", imgs(w).length === 2);
  fade[1].fire("transitionend");
  const after = imgs(w);
  check("  after the fade only the new picture is left, as the box's first image", after.length === 1 && after[0] === fade[1] && w.f.firstChild === fade[1] && after[0].className === "", after.length);
  check("  the fade lasts about 2 s", dur === 2000, dur);
});
t("a picture that cannot be read changes nothing", () => {
  const w = world(); w.files.hd = { lm: w.clock - 20000, len: 50000 };
  w.check(); w.loadImages(); const first = w.img.src;
  w.advance(15000); w.files.hd = { fail: 404 }; w.check();
  w.advance(15000); w.files.hd = { fail: 1 }; w.check();
  check("  still the old picture, nothing downloaded", w.img.src === first && w.images.length === 1 && imgs(w).length === 1);
});
t("a failed download keeps the old picture and is tried again", () => {
  const w = world(); w.files.hd = { lm: w.clock - 20000, len: 50000 };
  w.check(); w.loadImages(); const first = w.img.src;
  w.advance(60000); w.files.hd = { lm: w.clock - 5000, len: 51000 };
  w.check(); w.images[1].onerror();
  check("  old picture kept", w.img.src === first && imgs(w).length === 1);
  w.advance(15000); w.check();
  check("  the next check downloads it again", w.images.length === 3, w.images.length);
});
t("a feed change fetches the new feed at once; a late answer for the old feed is ignored", () => {
  const w = world(); w.files.hd = { lm: w.clock - 20000, len: 50000 }; w.files.live = { lm: w.clock - 10000, len: 40000 };
  w.check(); w.loadImages();
  w.advance(15000); w.ctx.pipFrame();                       // an hd check is in flight ...
  w.img.dataset.feed = "live"; w.ctx.PIPF.key = null; w.ctx.pipFrame();   // ... and the feed changes (what updatePip does)
  check("  a HEAD for the new feed is sent at once", w.xhr.some((x) => /live\.jpg/.test(x.u)), w.xhr.map((x) => x.u).join());
  w.files.hd = { lm: w.clock - 1000, len: 99 }; w.answer(); w.loadImages();
  const live = w.images.filter((i) => /live\.jpg/.test(i.src)), hdNew = w.images.filter((i) => /hd\.jpg/.test(i.src)).length;
  check("  the live picture is downloaded, the old feed's late answer is not", live.length === 1 && hdNew === 1, hdNew);
  check("  and it fades in over the old picture", imgs(w).length === 2 && imgs(w)[1].dataset.feed === "live", imgs(w).length);
});
t("the box going away mid-download is harmless", () => {
  const w = world(); w.files.hd = { lm: w.clock - 20000, len: 50000 };
  w.ctx.pipFrame(); w.answer(); const f = w.f; w.f = null;
  w.loadImages(); check("  no error, nothing shown", w.images.length === 1 && f.firstChild.src === "");
});
t("a second picture during a fade ends the first fade at once", () => {
  const w = world(); w.files.hd = { lm: w.clock - 20000, len: 50000 };
  w.check(); w.loadImages();
  w.advance(15000); w.files.hd = { lm: w.clock, len: 1 }; w.check(); w.loadImages();
  w.advance(500); w.files.hd = { lm: w.clock, len: 2 }; w.check(); w.loadImages();
  check("  never more than two images, the labels still last", imgs(w).length === 2 && w.f.children[w.f.children.length - 1] === w.stale, imgs(w).length);
  w.advance(12000); check("  settles on one image, even if the browser never reports the end of the fade", imgs(w).length === 1 && w.f.firstChild.className === "");
});
t("a stale picture says so; a fresh one does not", () => {
  const w = world(); w.files.hd = { lm: w.clock - 20000, len: 50000 };
  w.check(); check("  20 s old: no label", w.stale.hidden === true);
  w.advance(60000); w.files.hd = { lm: w.clock - 120000, len: 50000 }; w.check(); w.loadImages();
  check("  2 min old: no label", w.stale.hidden === true);
  w.advance(15000); w.files.hd = { lm: w.clock - 600000, len: 50000 }; w.check(); w.loadImages();
  check("  10 min old: labelled", w.stale.hidden === false && /^No new picture for 10 min$/.test(w.stale.textContent), w.stale.textContent);
  w.files.hd = { lm: w.clock - 5000, len: 50001 }; w.advance(15000); w.check(); w.loadImages();
  check("  a new picture clears the label", w.stale.hidden === true);
  w.files.hd = { fail: 1 }; w.advance(300000); w.check();
  check("  an unreadable picture for 5 min is labelled too (age from the last new one)", w.stale.hidden === false, w.stale.textContent);
  check("  the orbital-night label is left alone", w.night.hidden === true && w.night.textContent === "");
});
t("the check is cheap: HEAD only, every 15 s or so, one download per new picture", () => {
  check("  check interval 10-30 s", w0().ctx.PIP_CHECK_MS >= 10000 && w0().ctx.PIP_CHECK_MS <= 30000);
  check("  stale after 3-5 min", w0().ctx.PIP_STALE_MS >= 180000 && w0().ctx.PIP_STALE_MS <= 300000);
  const w = world(); w.files.hd = { lm: w.clock - 1000, len: 50000 }; const methods = new Set();
  for (let i = 0; i < 20; i++) { w.advance(15000); if (i % 4 === 0) w.files.hd = { lm: w.clock, len: 50000 + i }; w.ctx.pipFrame(); w.xhr.forEach((x) => methods.add(x.m)); w.answer(); w.loadImages(); }
  check("  20 checks over 5 min with 5 new pictures: 5 downloads, HEAD only", w.images.length === 5 && [...methods].join() === "HEAD", w.images.length + " " + [...methods]);
});
function w0() { return world(); }
console.log(bad ? bad + " FAILED" : "ALL OK");
process.exit(bad ? 1 : 0);
