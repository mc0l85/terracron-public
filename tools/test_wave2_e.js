#!/usr/bin/env node
// Self-test for wave 2 lane E (control writes and authentication) in web/control.js, web/live.js and
// web/menu.js (run: node tools/test_wave2_e.js). control.js: the functions under test are cut out by
// brace matching and run against fakes (as test_control_site.js); live.js loads unchanged with the
// display scripts into a vm (as test_web_settings.js). fetch is a fake that answers what each check plans.
"use strict";
process.env.TZ = "UTC";
const vm = require("vm"), fs = require("fs"), path = require("path");
const WEB = path.join(__dirname, "..", "web");
const CSRC = fs.readFileSync(path.join(WEB, "control.js"), "utf8");

let bad = 0;
function check(name, ok, detail) {
  if (!ok) bad++;
  console.log((ok ? "ok   " : "FAIL ") + name + (!ok && detail !== undefined ? ` (${detail})` : ""));
}
const tick = async () => { for (let i = 0; i < 8; i++) await new Promise((r) => setImmediate(r)); };

function fnOf(src, name) {                            // source of a top-level function, by brace matching
  let i = src.indexOf("function " + name + "(");
  if (i < 0) throw new Error("function not found: " + name);
  if (src.slice(i - 6, i) === "async ") i -= 6;
  let depth = 0;
  for (let k = src.indexOf("{", i); k < src.length; k++) {
    if (src[k] === "{") depth++;
    else if (src[k] === "}" && --depth === 0) return src.slice(i, k + 1);
  }
  throw new Error("unbalanced: " + name);
}
function topConst(src, name) {                        // a one-line top-level const/let declaration
  const m = new RegExp("^(?:const|let) " + name + "\\b.*$", "m").exec(src);
  if (!m) throw new Error("declaration not found: " + name);
  return m[0];
}
// a fetch Response stand-in
function resp(status, body, headers) {
  const h = {};
  for (const [k, v] of Object.entries(headers || {})) h[k.toLowerCase()] = v;
  return { ok: status >= 200 && status < 300, status, headers: { get: (k) => (k.toLowerCase() in h ? h[k.toLowerCase()] : null) },
    json: async () => body };
}

// ---------------------------------------------------------------- control.js
function control(plan, opts) {
  const o = opts || {};
  const h = { calls: [], msgs: [], renders: 0, store: Object.assign({}, o.store || {}), asks: 0, answers: (o.answers || []).slice(), replaced: [] };
  const ctx = vm.createContext({
    console, JSON, Object, Promise, Error, URLSearchParams, encodeURIComponent, decodeURIComponent,
    DISPLAY: "main", DEFAULTS: { theme: "x" },
    S: { theme: "mine" }, SITE: { callsign: "MINE1" }, PRESETS: { Mine: { layers: {} } },
    mergeSettings: (d, s) => Object.assign({}, d, s), canonSettings: (s) => s, canonPresets: (p) => p, clone: (x) => JSON.parse(JSON.stringify(x)),
    render: () => { h.renders++; },
    status: (m, kind, retry) => { h.msgs.push({ m, kind, retry: !!retry }); },
    fetch: async (url, init) => {
      h.calls.push({ url, method: (init && init.method) || "GET", headers: Object.assign({}, (init && init.headers) || {}), body: init && init.body });
      const p = plan.shift();
      if (!p) return resp(200, {}, {});
      return typeof p === "function" ? p(url, init) : p;
    },
    localStorage: { getItem: (k) => (k in h.store ? h.store[k] : null), setItem: (k, v) => { h.store[k] = String(v); }, removeItem: (k) => { delete h.store[k]; } },
    location: { hash: o.hash || "", pathname: "/control.html", search: "?display=main" },
    history: { replaceState: (a, b, u) => { h.replaced.push(u); } },
  });
  ctx.askToken = async () => { h.asks++; return h.answers.length ? h.answers.shift() : null; };
  // later fixes add helpers (FX-E2 apiSend / WRITING, FX-E3 rebaseSettings / SBASE): taken when the file has them
  const has = (n) => CSRC.includes("function " + n + "("), hasDecl = (n) => new RegExp("^(?:const|let) " + n + "\\b", "m").test(CSRC);
  const names = ["api", "adoptServer", "putSettings", "saveSite", "saveNow", "putPresets", "tokenGet", "tokenSet", "tokenFromHash"]
    .concat(["apiSend", "rebaseSettings"].filter(has));
  const decls = ["REV", "CHANGED_ELSEWHERE", "TOKEN_KEY"].concat(["WRITING", "SBASE", "MERGE_KEYS"].filter(hasDecl));
  vm.runInContext(decls.map((d) => topConst(CSRC, d)).join("\n") + "\n" + names.map((n) => fnOf(CSRC, n)).join("\n")
    + "\n" + names.map((n) => `this.${n} = ${n};`).join(" ") + "\nthis.REV = REV;", ctx);
  h.ctx = ctx;
  h.get = (code) => vm.runInContext(code, ctx);
  return h;
}

async function controlChecks() {
  // E-1: a GET's ETag is sent back as If-Match; a 409 adopts the server's document and says so.
  // FX-E3 allows one rebased retry for display settings, so the server here conflicts twice.
  {
    const h = control([
      resp(200, { theme: "server-1" }, { ETag: '"r1"' }),
      resp(409, { error: "changed elsewhere", doc: { theme: "server-1", profile: "P2" }, rev: "r2" }, { ETag: '"r2"' }),   // another key changed: rebased
      resp(409, { error: "changed elsewhere", doc: { theme: "server-1", profile: "P3" }, rev: "r3" }, { ETag: '"r3"' }),
    ]);
    await h.ctx.api("api/settings/main");
    h.ctx.S = { theme: "mine" };
    await h.ctx.putSettings();
    await tick();
    const put = h.calls[1];
    check("control: the settings PUT carries the revision the page read (If-Match)", put && put.method === "PUT" && put.headers["If-Match"] === '"r1"', JSON.stringify(put));
    check("control: the one retry carries the 409's revision and the user's value", h.calls[2] && h.calls[2].headers["If-Match"] === '"r2"' && JSON.parse(h.calls[2].body).theme === "mine", JSON.stringify(h.calls[2]));
    check("control: on the second 409 the page re-renders from the server's document", h.get("S.theme") === "server-1" && h.get("S.profile") === "P3" && h.renders >= 1, h.get("JSON.stringify(S)") + " renders=" + h.renders);
    const last = h.msgs[h.msgs.length - 1] || {};
    check("control: then the status pill says the display was changed elsewhere and the change was not applied",
      /changed elsewhere/i.test(last.m) && /not applied/i.test(last.m) && last.kind === "bad", JSON.stringify(last));
    check("control: no Retry button and no third PUT (no silent retry loop)", !last.retry && h.calls.length === 3, JSON.stringify(h.calls.map((c) => c.method)));
    check("control: after a 409 the next save is based on the server's new revision", h.get("REV['api/settings/main']") === '"r3"', h.get("JSON.stringify(REV)"));
    await h.ctx.putSettings();
    check("control: ... and carries it", h.calls[3] && h.calls[3].headers["If-Match"] === '"r3"', JSON.stringify(h.calls[3]));
  }
  {
    const h = control([
      resp(200, { callsign: "A1A" }, { ETag: '"s1"' }),
      resp(409, { error: "changed elsewhere", doc: { callsign: "B2B" }, rev: "s2" }, {}),
      resp(200, { P: { layers: {} } }, { ETag: '"p1"' }),
      resp(409, { error: "changed elsewhere", doc: { Theirs: { layers: {} } }, rev: "p2" }, {}),
    ]);
    await h.ctx.api("api/site");
    await h.ctx.saveSite();
    check("control: site — a 409 adopts the server's site document, with the message", h.get("SITE.callsign") === "B2B" && /changed elsewhere/i.test(h.msgs[h.msgs.length - 1].m), h.get("JSON.stringify(SITE)"));
    check("control: site — the rev in a 409 body becomes the next If-Match", h.get("REV['api/site']") === '"s2"', h.get("JSON.stringify(REV)"));
    await h.ctx.api("api/presets");
    const ok = await h.ctx.putPresets({ Mine: { layers: {} }, New: { layers: {} } }, "Saved");
    check("control: presets — a 409 keeps the server's presets (not ours) and reports failure", ok === false && h.get("JSON.stringify(Object.keys(PRESETS))") === '["Theirs"]', h.get("JSON.stringify(PRESETS)"));
    check("control: presets PUT carried If-Match", h.calls[3].headers["If-Match"] === '"p1"', JSON.stringify(h.calls[3]));
  }
  {
    const h = control([resp(200, { theme: "a" }, {}), resp(200, { theme: "b" }, {})]);
    await h.ctx.api("api/settings/main");
    await h.ctx.putSettings();
    check("control: no revision known (old server) -> PUT without If-Match, as before", !("If-Match" in h.calls[1].headers), JSON.stringify(h.calls[1]));
  }

  // E-2: the write token — asked for on a 401, kept in localStorage, sent on later writes, asked again on the next 401
  {
    const h = control([
      resp(401, { error: "write token required" }, {}),
      (url, init) => resp(200, { theme: "ok" }, { ETag: '"t1"' }),
      resp(200, { callsign: "A1A" }, {}),
      resp(401, { error: "write token required" }, {}),
      resp(200, { callsign: "B1B" }, {}),
    ], { answers: ["first-token-0123456789"] });
    await h.ctx.putSettings();
    check("control: a 401 on a write asks for the token once", h.asks === 1, "asks=" + h.asks);
    check("control: the write is sent again with Authorization: Bearer <token>", h.calls.length === 2 && h.calls[1].headers.Authorization === "Bearer " + "first-token-" + "0123456789", JSON.stringify(h.calls.map((c) => c.headers)));
    check("control: the token is kept in localStorage", Object.values(h.store).includes("first-token-0123456789"), JSON.stringify(h.store));
    check("control: the first try carried no token", !("Authorization" in h.calls[0].headers), JSON.stringify(h.calls[0].headers));
    check("control: the token is never put in the URL", h.calls.every((c) => !c.url.includes("first-token")), JSON.stringify(h.calls.map((c) => c.url)));
    await h.ctx.saveSite();
    check("control: a later write sends the stored token without asking", h.asks === 1 && h.calls[2].headers.Authorization === "Bearer " + "first-token-" + "0123456789", JSON.stringify(h.calls[2]));
    let threw = null;
    try { await h.ctx.api("api/site", "PUT", { callsign: "B1B" }); } catch (e) { threw = e.message; }
    check("control: the next 401 clears the stored token and asks again", h.asks === 2 && !Object.values(h.store).includes("first-token-0123456789"), "asks=" + h.asks + " " + JSON.stringify(h.store));
    check("control: ... and with no token typed, the write fails with a 401 message (no loop)", /401/.test(threw || "") && h.calls.length === 4, threw + " calls=" + h.calls.length);
  }
  {
    const h = control([resp(401, { error: "write token required" }, {}), resp(401, { error: "write token required" }, {})], { answers: [] });
    await h.ctx.putSettings();
    const last = h.msgs[h.msgs.length - 1] || {};
    check("control: cancelling the token prompt stops there (one request, no loop) and says so", h.calls.length === 1 && h.asks === 1 && last.kind === "bad" && /401|token/i.test(last.m), JSON.stringify({ calls: h.calls.length, asks: h.asks, last }));
  }
  {
    const h = control([resp(200, {}, {})], { store: {} });
    h.store[h.get("TOKEN_KEY")] = "stored-token-0123456789";
    await h.ctx.api("api/site");
    check("control: reads (GET) do not send the token", !("Authorization" in h.calls[0].headers), JSON.stringify(h.calls[0].headers));
  }
  {
    const h = control([], { hash: "#t=frag%2Btoken-0123456789" });
    h.ctx.tokenFromHash();
    check("control: #t=<token> in the address is stored", h.get("tokenGet()") === "frag+token-0123456789", JSON.stringify(h.store));
    check("control: ... and removed from the address bar", h.replaced.length === 1 && !String(h.replaced[0]).includes("#") && !String(h.replaced[0]).includes("token"), JSON.stringify(h.replaced));
    const k = control([], { hash: "#sec-map" });
    k.ctx.tokenFromHash();
    check("control: another #fragment (a section link) is left alone", k.replaced.length === 0 && k.get("tokenGet()") === null, JSON.stringify(k.replaced));
  }
}

// ---------------------------------------------------------------- live.js (display page)
function display(o) {
  o = o || {};
  const store = Object.assign({}, o.store || {}), puts = [], timers = [], es = [];
  const h = { store, puts, putPlan: [], es, getTag: "getTag" in o ? o.getTag : '"g1"', settings: o.settings || { theme: "server-0" }, replaced: [] };
  const el = () => new Proxy(function () {}, {
    get: (t, k) => (k === "style" || k === "classList" ? new Proxy({}, { get: () => () => {}, set: () => true }) : () => el()),
    set: () => true,
  });
  const fetch = async (url, init) => {
    if (init && init.method === "PUT") {
      const p = h.putPlan.length ? h.putPlan.shift() : resp(200, {}, { ETag: '"put-ok"' });
      puts.push({ url, body: init.body, headers: Object.assign({}, init.headers || {}) });
      return typeof p === "function" ? p(url, init) : p;
    }
    if (url.startsWith("assets/sets.json")) return resp(200, { default: { set: "a", mode: "b" }, sets: { a: { modes: { b: {} } } }, zooms: [] });
    if (url.startsWith("api/settings/")) return resp(200, h.settings, h.getTag ? { ETag: h.getTag } : {});
    return resp(200, {}, {});
  };
  function ES(u) { this.u = u; this.l = {}; this.readyState = 1; es.push(this); }
  ES.prototype.addEventListener = function (k, f) { this.l[k] = f; };
  ES.prototype.close = function () {};
  ES.CLOSED = 2;
  const ctx = vm.createContext({
    console: { log() {}, warn() {}, error() {} }, URLSearchParams, URL, AbortController, fetch,
    location: { search: o.search || "", hash: o.hash || "", pathname: "/", origin: "http://test", hostname: "test", reload() { h.reloaded = true; } },
    history: { replaceState: (a, b, u) => { h.replaced.push(u); } },
    localStorage: { getItem: (k) => (k in store ? store[k] : null), setItem: (k, v) => { store[k] = String(v); }, removeItem: (k) => { delete store[k]; } },
    document: { getElementById: () => el(), createElement: () => el(), body: el(), addEventListener() {} },
    window: { addEventListener() {} }, navigator: {}, EventSource: ES,
    setInterval() { return 1; }, clearInterval() {}, requestAnimationFrame() {},
    setTimeout(fn, ms) { timers.push({ fn, ms }); return timers.length; },
    clearTimeout(id) { if (id > 0 && timers[id - 1]) timers[id - 1].fn = null; },
  });
  h.qr = [];
  ctx.qrcode = () => ({ addData: (u) => h.qr.push(u), make() {}, createSvgTag: () => "<svg/>" });
  for (const f of ["ids.js", "styles.js", "schema.js", "common.js", "app.js", "layers.js", "sky.js", "live.js", "menu.js"]) {
    vm.runInContext(fs.readFileSync(path.join(WEB, f), "utf8"), ctx, { filename: f });
  }
  h.run = (code) => vm.runInContext(code, ctx);
  h.run("settingsChanged = () => {}; requestDraw = () => {};");   // no canvas or layout here
  h.timers = timers;
  h.pending = () => timers.filter((t) => t.fn).length;
  h.flush = async () => {                              // run every pending timer, a bounded number of rounds
    for (let round = 0; round < 12; round++) {
      const due = timers.filter((t) => t.fn);
      if (!due.length) break;
      for (const t of due) { const f = t.fn; t.fn = null; f(); }
      await tick();
    }
  };
  return h;
}

async function displayChecks() {
  {
    const h = display();
    await h.run("serverLoad()");
    await tick();
    h.run("serverSaveSettings(Object.assign({}, S, { theme: 'local-1' }))");
    await tick();
    check("display: its own save carries the revision it loaded (If-Match)", h.puts.length === 1 && h.puts[0].headers["If-Match"] === '"g1"', JSON.stringify(h.puts.map((p) => p.headers)));
    h.putPlan.push(resp(409, { error: "changed elsewhere", doc: { theme: "elsewhere" }, rev: "r9" }, { ETag: '"r9"' }));
    h.run("serverSaveSettings(Object.assign({}, S, { theme: 'local-2' }))");
    await tick();
    check("display: the next save uses the revision of its last successful PUT", h.puts[1] && h.puts[1].headers["If-Match"] === '"put-ok"', JSON.stringify(h.puts[1] && h.puts[1].headers));
    check("display: on 409 it adopts the server's document", h.run("S.theme") === "elsewhere", h.run("S.theme"));
    await h.flush();
    check("display: on 409 it does not retry its own change", h.puts.length === 2, h.puts.length);
    h.run("serverSaveSettings(Object.assign({}, S, { theme: 'local-3' }))");
    await tick();
    check("display: after a 409 its next save is based on the server's revision", h.puts[2] && h.puts[2].headers["If-Match"] === '"r9"', JSON.stringify(h.puts[2] && h.puts[2].headers));
    // a settings event: its SSE id is the new revision
    h.run("liveConnect()");
    const src = h.es[h.es.length - 1];
    src.l.settings({ data: JSON.stringify({ display: "main", settings: { theme: "from-phone" } }), lastEventId: "e5" });
    check("display: a settings event is applied", h.run("S.theme") === "from-phone", h.run("S.theme"));
    h.run("serverSaveSettings(Object.assign({}, S, { theme: 'local-4' }))");
    await tick();
    const last = h.puts[h.puts.length - 1];
    check("display: ... If-Match is the event's revision", last && last.headers["If-Match"] === '"e5"', JSON.stringify(last && last.headers));
  }
  {
    const h = display({ getTag: null });
    await h.run("serverLoad()");
    await tick();
    h.run("serverSaveSettings(Object.assign({}, S, { theme: 'x' }))");
    await tick();
    check("display: no revision from the server (old engine) -> PUT without If-Match", h.puts.length === 1 && !("If-Match" in h.puts[0].headers), JSON.stringify(h.puts.map((p) => p.headers)));
  }

  // E-2 on the display page: its writes carry the token it knows (its own localStorage or a #t= on its
  // own URL, never the server); the menu QR carries it in the fragment only then
  {
    const h = display({ hash: "#t=disp-token-0123456789" });
    await h.run("serverLoad()");
    await tick();
    check("display: #t= on its own URL is stored", Object.values(h.store).includes("disp-token-0123456789"), JSON.stringify(h.store));
    check("display: ... and stripped from its address", h.replaced.length === 1 && !String(h.replaced[0]).includes("disp-token"), JSON.stringify(h.replaced));
    h.run("serverSaveSettings(Object.assign({}, S, { theme: 'tok' }))");
    await tick();
    check("display: its own save sends Authorization: Bearer <token>", h.puts[0] && h.puts[0].headers.Authorization === "Bearer " + "disp-token-" + "0123456789", JSON.stringify(h.puts.map((p) => p.headers)));
    h.run("SITE = { publicUrl: 'http://clock.example/' }; qrFor = ''; renderQR()");
    const u = h.qr[h.qr.length - 1] || "";
    check("display: the menu QR carries the token in the URL fragment (#t=), never the query", /^http:\/\/clock\.example\/control\.html\?display=main#t=disp-token-0123456789$/.test(u), u);
    check("display: the settings address shown as text has no token", !h.run("settingsUrl()").includes("disp-token"), h.run("settingsUrl()"));
    h.putPlan.push(resp(401, { error: "write token required" }, { "WWW-Authenticate": "Bearer" }));
    h.run("serverSaveSettings(Object.assign({}, S, { theme: 'tok-2' }))");
    await tick();
    await h.flush();
    check("display: a 401 is not retried in a loop", h.puts.length === 2, h.puts.length);
    check("display: a 401 forgets the stored token (so the QR stops offering it)", !Object.values(h.store).includes("disp-token-0123456789"), JSON.stringify(h.store));
  }
  {
    const h = display();
    await h.run("serverLoad()");
    await tick();
    h.run("serverSaveSettings(Object.assign({}, S, { theme: 'none' }))");
    await tick();
    check("display: no token known -> no Authorization header", h.puts[0] && !("Authorization" in h.puts[0].headers), JSON.stringify(h.puts.map((p) => p.headers)));
    h.run("SITE = { publicUrl: 'http://clock.example/' }; qrFor = ''; renderQR()");
    const u = h.qr[h.qr.length - 1] || "";
    check("display: without a token the QR is exactly as before", u === "http://clock.example/control.html?display=main", u);
  }
  // FX-E4: ?qrtoken=0 on the display's own address keeps the token out of the menu QR (it still saves with it)
  {
    const h = display({ search: "?display=main&qrtoken=0", hash: "#t=" + "flag-token-" + "0123456789" });
    await h.run("serverLoad()");
    await tick();
    h.run("serverSaveSettings(Object.assign({}, S, { theme: 'flag' }))");
    await tick();
    check("display ?qrtoken=0: its own saves still carry the token", h.puts[0] && h.puts[0].headers.Authorization === "Bearer " + "flag-token-" + "0123456789", JSON.stringify(h.puts.map((p) => p.headers)));
    h.run("SITE = { publicUrl: 'http://clock.example/' }; qrFor = ''; renderQR()");
    const u = h.qr[h.qr.length - 1] || "";
    check("display ?qrtoken=0: the menu QR is the plain address, no #t=", u === "http://clock.example/control.html?display=main", u);
  }
}

// ---------------------------------------------------------------- FX-E2 / FX-E3: a fake server with real revisions
function fakeServer(docs) {                         // path -> { doc, rev }; If-Match must name the current rev, else 409
  const srv = { docs: {}, puts: [], hold: null, beforePut: null };
  for (const [p, d] of Object.entries(docs)) srv.docs[p] = { doc: d, rev: 1 };
  srv.fetch = async (url, init) => {
    const m = (init && init.method) || "GET";
    if (!srv.docs[url]) return resp(404, { error: "not found" }, {});
    if (m === "GET") { const g = srv.docs[url]; return resp(200, JSON.parse(JSON.stringify(g.doc)), { ETag: '"' + g.rev + '"' }); }
    const body = JSON.parse(init.body), im = (init.headers || {})["If-Match"];
    if (srv.beforePut) srv.beforePut(url, srv);      // e.g. the display rotates its profile just before this PUT lands
    const st = srv.docs[url];
    const rec = { url, ifMatch: im, body, status: 0 };
    srv.puts.push(rec);
    let out;
    if (im && im !== '"' + st.rev + '"') { rec.status = 409; out = resp(409, { error: "changed elsewhere", doc: st.doc, rev: String(st.rev) }, { ETag: '"' + st.rev + '"' }); }
    else { st.rev++; st.doc = body; rec.status = 200; out = resp(200, body, { ETag: '"' + st.rev + '"' }); }
    if (srv.hold) { const h = srv.hold; srv.hold = null; await h; }   // the reply (not the write) is delayed
    return out;
  };
  return srv;
}
function controlOn(srv) {
  const h = control([]);
  h.ctx.fetch = (url, init) => { h.calls.push({ url, method: (init && init.method) || "GET", headers: Object.assign({}, (init && init.headers) || {}) }); return srv.fetch(url, init); };
  return h;
}
const changedMsg = (h) => h.msgs.some((x) => /changed elsewhere/i.test(x.m));

async function overlapChecks() {
  // FX-E2: two saves to the same path less than one round trip apart
  for (const [label, path, setup, edit1, edit2, call, value] of [
    ["settings", "api/settings/main", { theme: "a", dark: 10 }, (c) => { c.S.dark = 40; }, (c) => { c.S.dark = 70; }, (c) => c.putSettings(), (d) => d.dark === 70],
    ["site", "api/site", { callsign: "A1A", units: "us" }, (c) => { c.SITE.callsign = "B2B"; }, (c) => { c.SITE.units = "metric"; }, (c) => c.saveSite(),
      (d) => d.callsign === "B2B" && d.units === "metric"],
  ]) {
    const srv = fakeServer({ [path]: setup }), h = controlOn(srv);
    const doc = await h.ctx.api(path);
    if (label === "settings") h.ctx.S = Object.assign({}, doc); else h.ctx.SITE = Object.assign({}, doc);
    let release; srv.hold = new Promise((r) => { release = r; });
    edit1(h.ctx); const p1 = call(h.ctx);
    await tick();
    edit2(h.ctx); const p2 = call(h.ctx);             // made while the first reply is still on its way
    await tick();
    release(); await p1; await p2; await tick();
    const st = srv.puts.map((x) => x.status);
    check(`FX-E2 ${label}: overlapping saves -> no 409`, !st.includes(409), JSON.stringify(srv.puts.map((x) => [x.ifMatch, x.status])));
    check(`FX-E2 ${label}: at most two PUTs, the second based on the first's revision`, st.length >= 1 && st.length <= 2 && (st.length === 1 || srv.puts[1].ifMatch === '"2"'),
      JSON.stringify(srv.puts.map((x) => [x.ifMatch, x.status])));
    check(`FX-E2 ${label}: both edits reach the server`, value(srv.docs[path].doc), JSON.stringify(srv.docs[path].doc));
    check(`FX-E2 ${label}: no "changed elsewhere" message`, !changedMsg(h), JSON.stringify(h.msgs));
  }
  {
    const srv = fakeServer({ "api/presets": { A: { layers: {} } } }), h = controlOn(srv);
    h.ctx.PRESETS = await h.ctx.api("api/presets");
    let release; srv.hold = new Promise((r) => { release = r; });
    const p1 = h.ctx.putPresets({ A: { layers: {} }, B: { layers: {} } }, "Saved B");
    await tick();
    const p2 = h.ctx.putPresets({ A: { layers: {} }, B: { layers: {} }, C: { layers: {} } }, "Saved C");
    await tick();
    release(); const r1 = await p1, r2 = await p2; await tick();
    check("FX-E2 presets: overlapping profile saves -> both stored, no 409, no message",
      r1 === true && r2 === true && !srv.puts.some((x) => x.status === 409) && JSON.stringify(Object.keys(srv.docs["api/presets"].doc)) === '["A","B","C"]' && !changedMsg(h),
      JSON.stringify({ puts: srv.puts.map((x) => [x.ifMatch, x.status]), msgs: h.msgs }));
  }
}

async function rebaseChecks() {
  // FX-E3: the display rotated its profile in between -> the user's one change lands on top, after one retry
  {
    const srv = fakeServer({ "api/settings/main": { theme: "a", profile: "P1", layers: { ft8: 90 } } }), h = controlOn(srv);
    h.ctx.S = Object.assign({}, await h.ctx.api("api/settings/main"));
    srv.docs["api/settings/main"] = { doc: { theme: "a", profile: "P2", layers: { wspr: 50 } }, rev: 2 };   // rotation
    h.ctx.S.theme = "b";
    await h.ctx.putSettings(); await tick();
    const d = srv.docs["api/settings/main"].doc;
    check("FX-E3 rotation: the user's edit lands on top of the rotated document", d.theme === "b" && d.profile === "P2" && JSON.stringify(d.layers) === '{"wspr":50}', JSON.stringify(d));
    check("FX-E3 rotation: exactly one retry (409 then 200), based on the server's revision",
      JSON.stringify(srv.puts.map((x) => x.status)) === "[409,200]" && srv.puts[1].ifMatch === '"2"', JSON.stringify(srv.puts.map((x) => [x.ifMatch, x.status])));
    check("FX-E3 rotation: the page shows the merged document and no conflict message", h.get("S.theme") === "b" && h.get("S.profile") === "P2" && !changedMsg(h), JSON.stringify(h.msgs));
  }
  {
    const srv = fakeServer({ "api/settings/main": { theme: "a", profile: "P1" } }), h = controlOn(srv);
    h.ctx.S = Object.assign({}, await h.ctx.api("api/settings/main"));
    let n = 0;
    srv.beforePut = (url, s) => { n++; s.docs[url] = { doc: { theme: "a", profile: "P" + (n + 1) }, rev: s.docs[url].rev + 1 }; };   // it rotates before every PUT
    h.ctx.S.theme = "b";
    await h.ctx.putSettings(); await tick();
    check("FX-E3 a second conflict stops: two PUTs, never a third", JSON.stringify(srv.puts.map((x) => x.status)) === "[409,409]", JSON.stringify(srv.puts.map((x) => [x.ifMatch, x.status])));
    check("FX-E3 ... shows the message and adopts the server's document", changedMsg(h) && h.get("S.profile") === srv.docs["api/settings/main"].doc.profile && h.get("S.theme") === "a",
      JSON.stringify({ S: h.get("JSON.stringify(S)"), msgs: h.msgs }));
  }
  // N1 (second review): object keys merge one level deep, and a key both sides changed is never overwritten
  const stale = async (base, other, edit) => {        // tab loads base; someone saves `other`; the tab then makes `edit` and saves
    const srv = fakeServer({ "api/settings/main": base }), h = controlOn(srv);
    h.ctx.S = JSON.parse(JSON.stringify(await h.ctx.api("api/settings/main")));
    srv.docs["api/settings/main"] = { doc: other, rev: 2 };
    edit(h.ctx.S);
    await h.ctx.putSettings(); await tick();
    return { srv, h, doc: srv.docs["api/settings/main"].doc, st: srv.puts.map((x) => x.status) };
  };
  {
    // the reviewer's scenario (b): tab 2 turns temperature on, the stale tab 1 then turns clouds on
    const r = await stale({ layers: { "precip-radar": 80 } }, { layers: { "precip-radar": 80, temperature: 60 } }, (S) => { S.layers.clouds = 50; });
    check("N1 (b) a stale tab's layer toggle keeps the other tab's layer (one level deep merge)",
      JSON.stringify(r.doc.layers) === '{"precip-radar":80,"temperature":60,"clouds":50}', JSON.stringify(r.doc));
    check("N1 (b) ... one retry, no conflict message", JSON.stringify(r.st) === "[409,200]" && !changedMsg(r.h), JSON.stringify({ st: r.st, msgs: r.h.msgs }));
  }
  {
    const r = await stale({ layers: { a: 80, b: 50 } }, { layers: { a: 80 } }, (S) => { S.layers.a = 30; });
    check("N1 an entry only the other side removed stays removed; the tab's own entry change lands",
      JSON.stringify(r.doc.layers) === '{"a":30}' && JSON.stringify(r.st) === "[409,200]", JSON.stringify({ doc: r.doc, st: r.st }));
  }
  for (const [label, base, other, edit, keep] of [
    ["the same layer entry", { layers: { t: 10 } }, { layers: { t: 60 } }, (S) => { S.layers.t = 30; }, (d) => d.layers.t === 60],
    ["the same scalar key", { dark: 10 }, { dark: 20 }, (S) => { S.dark = 30; }, (d) => d.dark === 20],
    ["customPins (an array: never merged)", { customPins: [{ n: "a" }] }, { customPins: [{ n: "a" }, { n: "b" }] }, (S) => { S.customPins.push({ n: "c" }); },
      (d) => JSON.stringify(d.customPins) === '[{"n":"a"},{"n":"b"}]'],
    ["sats (an object key not in the merge list)", { sats: { iss: { trail: 10 } } }, { sats: { iss: { trail: 20 } } }, (S) => { S.sats.css = { trail: 5 }; },
      (d) => JSON.stringify(d.sats) === '{"iss":{"trail":20}}'],
  ]) {
    const r = await stale(base, other, edit);
    check(`N1 both sides changed ${label}: no rebase, the other side's value stays, the message is shown`,
      JSON.stringify(r.st) === "[409]" && keep(r.doc) && changedMsg(r.h), JSON.stringify({ doc: r.doc, st: r.st, msgs: r.h.msgs.length }));
  }
  {
    const r = await stale({ customPins: [{ n: "a" }], dark: 10 }, { customPins: [{ n: "a" }], dark: 20 }, (S) => { S.customPins.push({ n: "c" }); });
    check("N1 customPins changed only by the tab still lands (the server changed only dark)",
      JSON.stringify(r.st) === "[409,200]" && r.doc.dark === 20 && r.doc.customPins.length === 2, JSON.stringify({ doc: r.doc, st: r.st }));
  }
  for (const [label, path, act] of [["site", "api/site", (c) => { c.SITE.callsign = "B2B"; return c.saveSite(); }],
                                    ["presets", "api/presets", (c) => c.putPresets({ X: { layers: {} } }, "Saved")]]) {
    const srv = fakeServer({ [path]: label === "site" ? { callsign: "A1A" } : { A: { layers: {} } } }), h = controlOn(srv);
    const d = await h.ctx.api(path);
    if (label === "site") h.ctx.SITE = Object.assign({}, d); else h.ctx.PRESETS = d;
    srv.docs[path].rev++;                              // someone else saved
    await act(h.ctx); await tick();
    check(`FX-E3 ${label}: a 409 is not merged or retried (whole document), it shows the message`, srv.puts.length === 1 && changedMsg(h), JSON.stringify(srv.puts.map((x) => x.status)));
  }
}

(async () => {
  await controlChecks();
  await overlapChecks();
  await rebaseChecks();
  await displayChecks();
  console.log(bad ? `FAIL (${bad} checks)` : "PASS");
  process.exit(bad ? 1 : 0);
})().catch((e) => { console.log("FAIL (threw) " + (e && e.stack || e)); process.exit(1); });
