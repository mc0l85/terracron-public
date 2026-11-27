#!/usr/bin/env node
// Self-test for wave 1 lane B (run: node tools/test_wave1_b.js): phone CSS in web/control.html,
// hash navigation / public URL / undo in web/control.js, the QR address in web/menu.js.
// Only the code under test is cut out of each file and run against a tiny fake DOM.
"use strict";
const vm = require("vm"), fs = require("fs"), path = require("path");
const WEB = path.join(__dirname, "..", "web");
const read = (f) => fs.readFileSync(path.join(WEB, f), "utf8");

function block(src, i) {                              // from index i to its matching close brace
  let depth = 0, j = src.indexOf("{", i);
  for (let k = j; k < src.length; k++) {
    if (src[k] === "{") depth++;
    else if (src[k] === "}" && --depth === 0) return src.slice(i, k + 1);
  }
  throw new Error("unbalanced at " + i);
}
function fn(src, name) {                              // source of a top-level function, by brace matching
  let i = src.indexOf("function " + name + "(");
  if (i < 0) throw new Error("function not found: " + name);
  if (src.slice(i - 6, i) === "async ") i -= 6;
  return block(src, i);
}

let bad = 0;
function check(name, ok, detail) {
  if (!ok) bad++;
  console.log((ok ? "ok   " : "FAIL ") + name + (!ok && detail !== undefined ? ` (${detail})` : ""));
}

// ---- B1: phone ergonomics live inside the max-width: 860px media query ----
{
  const html = read("control.html");
  const at = html.indexOf("@media (max-width: 860px)");
  const media = at < 0 ? "" : block(html, at);
  const rules = [...media.matchAll(/([^{}]+)\{([^{}]*)\}/g)].map((m) => ({ sel: m[1].trim(), body: m[2] }));
  const covers = (r, tag) => r.sel.split(",").some((s) => new RegExp("(^|\\s)" + tag + "(\\b|$)").test(s.trim()));
  const font16 = rules.filter((r) => /font-size:\s*16px/.test(r.body));
  check("the 860px media query has a 16px font-size rule covering input", font16.some((r) => covers(r, "input")), font16.map((r) => r.sel).join(" | "));
  check("... and covering select", font16.some((r) => covers(r, "select")));
  check("... and covering textarea", font16.some((r) => covers(r, "textarea")));
  const tall = rules.filter((r) => /min-height:\s*44px/.test(r.body));
  check("the 860px media query has a 44px min-height rule covering button", tall.some((r) => covers(r, "button")), tall.map((r) => r.sel).join(" | "));
  check("... and covering input and select", tall.some((r) => covers(r, "input")) && tall.some((r) => covers(r, "select")));
  const outside = html.slice(0, at);
  check("desktop rules carry no 44px min-height / 16px input font (desktop unchanged)", !/min-height:\s*44px/.test(outside.replace(/\/\*[^]*?\*\//g, "")));
}


// ---- B2: a hash that is not a valid CSS selector must not throw out of load() ----
const CTL = () => read("control.js");
class Elem {
  constructor(tag) { this.tag = tag; this.children = []; this.attrs = {}; this.handlers = {}; this.className = ""; this.style = { setProperty() {} };
    this.classList = { add() {}, remove() {}, toggle() {} }; this.innerHTML = ""; this.value = ""; this.offsetHeight = 50; }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  set textContent(v) { this._text = v; this.children = []; }          // as in a browser: text replaces the children
  get textContent() { return this._text; }
  addEventListener(ev, f) { this.handlers[ev] = f; }
  append(...k) { this.children.push(...k); }
  scrollIntoView() { this.scrolled = true; }
}
async function runLoad(hash, ids) {
  const els = {};
  const doc = {
    createElement: (t) => new Elem(t), addEventListener() {}, documentElement: new Elem("html"),
    querySelector: (q) => {
      if (q === "header") return new Elem("header");
      if (!/^#[A-Za-z][\w-]*$/.test(q)) throw new SyntaxError(`'${q}' is not a valid selector`);   // as a browser does
      return ids[q.slice(1)] || null;
    },
    getElementById: (id) => ids[id] || null,
  };
  const ctx = vm.createContext({
    document: doc, window: { addEventListener() {} }, location: { hash, search: "" }, console, Promise,
    $: (id) => els[id] || (els[id] = new Elem("x")), status: () => {}, el: (t) => new Elem(t), clone: (x) => JSON.parse(JSON.stringify(x)),
    api: () => { const p = Promise.reject(new Error("offline")); p.catch(() => {}); return p; }, canonManifest: (x) => x, DEFAULTS: {}, DISPLAY: "main", DISPLAYS: [], DISPLAY_RE: /^[a-z0-9-]{1,32}$/,
    renderNow: () => {}, exportAll: () => {}, applyFilter: () => {}, clearSearch: () => {}, S: null,
  });
  vm.runInContext(fn(CTL(), "load") + "\nthis.load = load;", ctx);
  await ctx.load();
}
async function b2() {
  let err = null;
  try { await runLoad("#a b[", {}); } catch (e) { err = e; }
  check("load() with the hash \"#a b[\" does not throw", err === null, err && err.message);
  const target = new Elem("section");
  err = null;
  try { await runLoad("#sec-" + encodeURIComponent("home pins"), { "sec-home pins": target }); } catch (e) { err = e; }
  check("a percent-encoded hash still scrolls to its element", err === null && target.scrolled === true, err && err.message);
}

// ---- B3: the menu's QR / link points somewhere a phone can reach ----
function menuCtx(site, href) {
  const u = new URL(href), box = new Elem("div"), qrs = [];
  const ctx = vm.createContext({
    SITE: site, DISPLAY: "main", location: { origin: u.origin, hostname: u.hostname }, URL, console,
    $: (id) => (id === "menu-qr" ? box : null),
    el: (tag, cls, text) => { const e = new Elem(tag); e.className = cls || ""; e.textContent = text; return e; },
    qrcode: () => ({ addData: (d) => qrs.push(d), make() {}, createSvgTag: () => "<svg/>" }),
  });
  const src = read("menu.js");
  const names = ["settingsUrl", "renderQR"].concat(src.includes("function loopbackUrl(") ? ["loopbackUrl"] : []);
  const consts = (src.match(/^const LOOPBACK = .*$/m) || [""])[0];      // module-level helper the functions use
  vm.runInContext("let qrFor = '';\n" + consts + "\n" + names.map((n) => fn(src, n)).join("\n") + "\nthis.settingsUrl = settingsUrl; this.renderQR = renderQR;", ctx);
  return { ctx, box, qrs };
}
{
  const HINT = "Set a Public URL in Settings to use the QR code";
  let m = menuCtx({ publicUrl: "https://clock.example/", lanUrl: "http://192.0.2.5" }, "http://localhost/index.html");
  check("publicUrl set: the link uses it", m.ctx.settingsUrl() === "https://clock.example/control.html?display=main", m.ctx.settingsUrl());
  m.ctx.renderQR();
  check("... and the QR encodes it", m.qrs[0] === "https://clock.example/control.html?display=main" && m.box.innerHTML === "<svg/>", JSON.stringify(m.qrs));
  m = menuCtx({ lanUrl: "http://192.0.2.5" }, "http://127.0.0.1:8080/");
  check("loopback page with lanUrl: the link uses lanUrl", m.ctx.settingsUrl() === "http://192.0.2.5/control.html?display=main", m.ctx.settingsUrl());
  m.ctx.renderQR();
  check("... and the QR encodes it", m.qrs[0] === "http://192.0.2.5/control.html?display=main", JSON.stringify(m.qrs));
  for (const href of ["http://localhost/", "http://[::1]/"]) {
    m = menuCtx({}, href);
    m.ctx.renderQR();
    const txt = m.box.children.map((c) => c.textContent).join("") + (m.box.textContent || "");
    check(`loopback page (${href}) with neither: the hint and no QR`, m.qrs.length === 0 && txt.includes(HINT) && !m.box.innerHTML.includes("svg"), txt + " | " + m.box.innerHTML);
  }
  m = menuCtx({}, "http://clock.lan:8080/");
  check("an ordinary origin: the link uses the page's own origin", m.ctx.settingsUrl() === "http://clock.lan:8080/control.html?display=main", m.ctx.settingsUrl());
  m.ctx.renderQR();
  check("... and the QR encodes it", m.qrs[0] === "http://clock.lan:8080/control.html?display=main", JSON.stringify(m.qrs));
}

// ---- B3: the Public URL field on the settings page saves through saveSite ----
{
  const saves = [], stat = [];
  const ctx = vm.createContext({
    document: { createElement: (t) => new Elem(t) }, console, SHARED: "shared", SITE: { publicUrl: "" },
    saveSite: () => { saves.push(JSON.stringify(ctx.SITE)); }, status: (m, k) => stat.push([m, k]),
    row: (label, ctl, opts) => ({ label, ctl, opts }), render: () => {},
  });
  const src = CTL();
  let r = null;
  try {
    vm.runInContext((src.match(/^const PUBLIC_URL_RE = .*$/m) || [""])[0] + "\n" + fn(src, "el") + "\n" + fn(src, "publicUrlRow") + "\nthis.publicUrlRow = publicUrlRow;", ctx);
    r = ctx.publicUrlRow();
  } catch (e) { check("control.js has publicUrlRow()", false, e.message); }
  if (r) {
    check("the row is labelled Public URL", r.label === "Public URL", r.label);
    const home = src.slice(src.indexOf('C("home"'), src.indexOf("\n", src.indexOf('C("home"')));
    check("it sits in the Home & pins card with the other site rows", home.includes("publicUrlRow()"), home);
    r.ctl.handlers.change({ target: { value: " https://clock.example/ " } });
    check("a valid address is saved through saveSite", saves.length === 1 && ctx.SITE.publicUrl === "https://clock.example/", saves.join(" | "));
    r.ctl.handlers.change({ target: { value: "javascript:x" } });
    check("a bad address is not saved and says why", saves.length === 1 && ctx.SITE.publicUrl === "https://clock.example/" && stat.some((s) => s[1] === true), JSON.stringify(stat));
    r.ctl.handlers.change({ target: { value: "" } });
    check("an empty field clears it", saves.length === 2 && ctx.SITE.publicUrl === "", saves.join(" | "));
  }
}

// ---- B4: removing a pin / deleting a profile offers Undo in the status pill for 5 s ----
function undoCtx(extra) {
  const pill = new Elem("span"), timers = [], saves = [], puts = [];
  pill.remove = () => {};
  const ctx = vm.createContext(Object.assign({
    document: { createElement: (t) => new Elem(t) }, console, $: (id) => (id === "status" ? pill : new Elem("x")),
    clone: (o) => JSON.parse(JSON.stringify(o)), render: () => {}, save: () => saves.push(JSON.stringify(ctx.S.customPins)),
    setTimeout: (f, ms) => { timers.push({ f, ms }); return timers.length; }, clearTimeout: () => {},
    confirm: () => true, api: async (path, method, body) => { puts.push([path, method, JSON.stringify(body)]); },
  }, extra));
  const src = CTL();
  const names = ["el", "status", "undoable", "removePin", "presetDeleted", "putPresets", "deleteProfile"];
  vm.runInContext("let quietTimer = null;\n" + names.map((n) => fn(src, n)).join("\n") + "\n" + names.map((n) => `this.${n} = ${n};`).join(" "), ctx);
  const undoBtn = () => pill.children.find((c) => c instanceof Elem && c.tag === "button" && c.children.join("") === "Undo");
  const text = () => pill.textContent + pill.children.map((c) => (typeof c === "string" ? c : c.children.join(""))).join("");
  return { ctx, pill, timers, saves, puts, undoBtn, text };
}
async function b4() {
  let t;
  try { t = undoCtx({ S: { customPins: [{ label: "A", lat: 1, lon: 2 }, { label: "B", lat: 3, lon: 4 }, { label: "C", lat: 5, lon: 6 }] } }); }
  catch (e) { check("control.js has undoable / removePin / deleteProfile", false, e.message); return; }
  const orig = JSON.stringify(t.ctx.S.customPins);
  t.ctx.removePin(1);
  check("remove a pin: it is gone and saved", t.ctx.S.customPins.length === 2 && t.saves.length === 1, JSON.stringify(t.ctx.S.customPins));
  check("... the pill says Removed · Undo", /Removed/.test(t.text()) && !!t.undoBtn(), t.text());
  check("... for 5 seconds", t.timers.some((x) => x.ms === 5000), JSON.stringify(t.timers.map((x) => x.ms)));
  t.undoBtn().handlers.click();
  check("undo: the pin list equals the original", JSON.stringify(t.ctx.S.customPins) === orig, JSON.stringify(t.ctx.S.customPins));
  check("undo: a save was issued", t.saves.length === 2 && t.saves[1] === orig, t.saves.join(" | "));

  t = undoCtx({ S: { profile: "A" }, PRESETS: { A: { layers: { ft8: 90 } }, B: { layers: { wspr: 80 } }, C: { layers: {} } } });
  const origP = JSON.stringify(t.ctx.PRESETS);
  await t.ctx.deleteProfile("B");
  check("delete a profile: it is gone and the PUT went out", !("B" in t.ctx.PRESETS) && t.puts.length === 1, JSON.stringify(t.puts));
  check("... the pill says Removed · Undo", /Removed/.test(t.text()) && !!t.undoBtn(), t.text());
  check("... for 5 seconds", t.timers.some((x) => x.ms === 5000), JSON.stringify(t.timers.map((x) => x.ms)));
  await t.undoBtn().handlers.click();
  await new Promise((r) => setImmediate(r));
  check("undo: the profiles equal the original, in order", JSON.stringify(t.ctx.PRESETS) === origP, JSON.stringify(t.ctx.PRESETS));
  check("undo: a save was issued", t.puts.length === 2 && t.puts[1][2] === origP, JSON.stringify(t.puts));
  await t.ctx.deleteProfile("A");
  check("the profile in use is still refused", "A" in t.ctx.PRESETS && t.puts.length === 2);
}

(async () => {
  await b2();
  await b4();
  console.log(bad ? `FAIL (${bad})` : "PASS");
  process.exit(bad ? 1 : 0);
})();
