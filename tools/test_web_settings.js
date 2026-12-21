#!/usr/bin/env node
// Self-test for the settings code in web/app.js and web/live.js (run: node tools/test_web_settings.js).
// The scripts are loaded unchanged into a vm with just enough browser stubs (no DOM, no WebGL);
// fetch, timers and storage are fakes the test controls.
"use strict";
process.env.TZ = "UTC";                                // the "browser zone" for the time-zone checks
const vm = require("vm"), fs = require("fs"), path = require("path");
const WEB = path.join(__dirname, "..", "web");

function load(search) {
  const store = {}, puts = [], timers = [], intervals = [];
  const h = { store, puts, putPlan: [], intervals };
  const el = () => new Proxy(function () {}, {
    get: (t, k) => (k === "style" || k === "classList" ? new Proxy({}, { get: () => () => {}, set: () => true }) : () => el()),
    set: () => true,
  });
  const json = (o) => ({ ok: true, status: 200, json: async () => o });
  const fetch = async (url, opts) => {
    if (opts && opts.method === "PUT") {
      const plan = h.putPlan.length ? h.putPlan.shift() : "ok";
      puts.push({ url, body: opts.body, plan });
      if (plan === "net") throw new TypeError("network down");
      return plan === "ok" ? json({}) : { ok: false, status: plan, json: async () => ({}) };
    }
    if (url.startsWith("assets/sets.json")) return json({ default: { set: "a", mode: "b" }, sets: { a: { modes: { b: {} } } }, zooms: [] });
    if (url.startsWith("api/presets")) return json(h.presets || {});
    if (url.startsWith("layers/manifest.json")) return json(h.manifest || {});
    return json({});                                  // api/settings/<d>, api/site
  };
  const ctx = vm.createContext({
    console, URLSearchParams, AbortController, fetch,
    location: { search, origin: "http://test" },
    localStorage: { getItem: (k) => (k in store ? store[k] : null), setItem: (k, v) => { store[k] = String(v); } },
    document: { getElementById: () => el(), createElement: () => el(), body: el(), addEventListener() {} },
    window: { addEventListener() {} }, navigator: {}, EventSource: function () {},
    setInterval(fn, ms) { intervals.push({ fn, ms }); return intervals.length; }, clearInterval() {}, requestAnimationFrame() {},
    setTimeout(fn) { timers.push(fn); return timers.length; },
    clearTimeout(id) { if (id > 0) timers[id - 1] = null; },
  });
  for (const f of ["ids.js", "styles.js", "schema.js", "common.js", "app.js", "layers.js", "sky.js", "live.js"]) {
    vm.runInContext(fs.readFileSync(path.join(WEB, f), "utf8"), ctx, { filename: f });
  }
  h.run = (code) => vm.runInContext(code, ctx);
  h.tick = async () => { for (let i = 0; i < 6; i++) await new Promise((r) => setImmediate(r)); };
  h.flush = async () => {                              // run every pending timer, a bounded number of rounds
    for (let round = 0; round < 12; round++) {
      const due = timers.splice(0).filter(Boolean);
      if (!due.length) break;
      for (const fn of due) fn();
      await h.tick();
    }
  };
  return h;
}

let bad = 0;
function check(name, ok, detail) {
  if (!ok) bad++;
  console.log((ok ? "ok   " : "FAIL ") + name + (!ok && detail !== undefined ? ` (${detail})` : ""));
}

// ---- #11: a failed settings save is retried, and only a 2xx counts as saved --------------
async function testSave() {
  let h = load("?display=main");
  h.run("serverOK = true");
  h.putPlan = [500, "net", "ok"];
  h.run('serverSaveSettings({ a: 1 })');
  await h.tick();
  check("save: HTTP 500 does not mark the body as saved", h.run("lastPut") === "", h.run("lastPut"));
  await h.flush();
  check("save: retried after the failure(s) until it succeeded", h.puts.length === 3 && h.puts[2].plan === "ok", h.puts.map((p) => p.plan).join(","));
  check("save: every attempt sent the same body", h.puts.every((p) => p.body === '{"a":1}'));
  check("save: marked saved after the 2xx", h.run("lastPut") === '{"a":1}', h.run("lastPut"));
  const n = h.puts.length;
  h.run('serverSaveSettings({ a: 1 })');
  await h.flush();
  check("save: an unchanged body is not sent again", h.puts.length === n, h.puts.length);

  h = load("?display=main");
  h.run("serverOK = true");
  h.putPlan = [413, "ok", "ok"];
  h.run('serverSaveSettings({ a: 1 })');
  await h.tick();
  h.run('serverSaveSettings({ a: 2 })');               // a newer change while the first one is failing
  await h.flush();
  const last = h.puts[h.puts.length - 1];
  check("save: the newest body wins after a failure", last && last.body === '{"a":2}' && last.plan === "ok", JSON.stringify(h.puts));
  check("save: lastPut is the newest saved body", h.run("lastPut") === '{"a":2}', h.run("lastPut"));
}

// ---- #15: 0 is a valid notification setting --------------------------------------------
async function testZero() {
  const h = load("?display=main");
  h.run(`
    var banners = [];
    banner = (id) => { banners.push(id); };
    layerOn = () => true;
    SITE = { home: { lat: 40, lon: -96 }, notify: { radius_mi: 0, nws: true, quakes_min_mag: 0, lightning: true } };
    LIVE["nws-alerts"] = new Map([["a", { id: "a", lat: 40.05, lon: -96, event: "Test" }]]);        // ~3.5 mi from home
    MAN = { layers: { "earthquakes": { points: "q" }, "lightning-loop": { anim: { points: "l" } } } };
    var nowS = Date.now() / 1000;
    LDATA["q"] = [{ lat: 40.5, lon: -96, t: nowS - 60, mag: 2 }];                             // ~35 mi, M2
    LDATA["l"] = [{ lat: 40.05, lon: -96, t: nowS - 60 }];
  `);
  h.run("checkNwsNotifications()");
  check("radius_mi 0: an alert 3 mi away is outside it", h.run("banners.length") === 0, h.run("banners.join()"));
  h.run("banners.length = 0; checkLightningNotifications()");
  check("radius_mi 0: a strike 3 mi away is outside it", h.run("banners.length") === 0, h.run("banners.join()"));
  h.run("banners.length = 0; SITE.notify.radius_mi = 50; checkQuakeNotifications()");
  check("quakes_min_mag 0: an M2 quake inside the radius is reported", h.run("banners.length") === 1, h.run("banners.join()"));
  h.run("banners.length = 0; SITE.notify = { nws: true, lightning: true }; checkNwsNotifications()");
  check("unset radius_mi still defaults to 100 mi", h.run("banners.length") === 1, h.run("banners.join()"));
}

// ---- #12: URL one-off overrides are never saved ------------------------------------------
async function testOverlay() {
  const h = load("?display=main&time=2026-12-21T12:00&zoom=eu&moon=0&layers=1190,1201");
  h.presets = { p: { layers: { "precip-radar": 50 } } };
  h.run(`settingsChanged = () => {}; initGL = () => true; computeView = () => {}; computeLayout = () => {};
         applyTextStyles = () => {}; ensureTextures = async () => {}; draw = () => {}; fetchManifest = async () => {};
         syncLayers = async () => {}; scheduleTimers = () => {}; liveConnect = () => {};
         waitForLayerTextures = async () => {}; layerDefault = () => 80;`);
  h.run("serverOK = true");
  await h.run("main()");
  await h.tick();
  const eff = JSON.parse(h.run("JSON.stringify(S)"));
  check("overlay: the page itself runs with the overrides",
        eff.timeMode === "manual" && eff.manualTime === "2026-12-21T12:00" && eff.zoom === "eu" && eff.moon === false && "precip-radar" in eff.layers && "temperature" in eff.layers,
        JSON.stringify([eff.timeMode, eff.zoom, eff.moon, Object.keys(eff.layers)]));
  const def = JSON.parse(h.run("JSON.stringify(DEFAULTS)"));

  h.puts.length = 0;
  h.run('applyPreset("p")');                            // what profile rotation does every few minutes
  await h.flush();
  const put = h.puts.length ? JSON.parse(h.puts[h.puts.length - 1].body) : null;
  check("overlay: rotation saved to the server", put !== null);
  if (put) {
    check("overlay: ?time= is not saved", put.timeMode === def.timeMode && put.manualTime === def.manualTime, `${put.timeMode} ${put.manualTime}`);
    check("overlay: ?zoom= and ?moon= are not saved", put.zoom === def.zoom && put.moon === def.moon, `${put.zoom} ${put.moon}`);
    check("overlay: the rotation itself is saved (profile and its layers)", put.profile === "p" && JSON.stringify(put.layers) === '{"precip-radar":50}', `${put.profile} ${JSON.stringify(put.layers)}`);
  }
  const local = h.store["terracron.settings.v1"] || "";
  check("overlay: not in local storage either", !local.includes("2026-12-21") && !local.includes('"eu"'), local.slice(0, 80));

  // a real edit of an overridden setting is saved (the override stops applying to it)
  h.puts.length = 0;
  h.run('S.zoom = "na"; saveSettings()');
  await h.flush();
  const put2 = h.puts.length ? JSON.parse(h.puts[h.puts.length - 1].body) : null;
  check("overlay: a deliberate change to an overridden setting is saved", put2 && put2.zoom === "na", put2 && put2.zoom);
  check("overlay: the others stay out of the save", put2 && put2.timeMode === def.timeMode, put2 && put2.timeMode);
}


// ---- F5-16: a stale or hand-edited settings doc cannot thrash the kiosk -----------------
async function testClamp() {
  const h = load("?display=main");
  const n0 = h.intervals.length;
  h.run(`PRESETS = { a: { layers: {} }, b: { layers: {} } };
         S.autocycle = "cycle"; S.autocycleSec = 0; S.profileRotate = 0.001; scheduleTimers();`);
  const mine = h.intervals.slice(n0).map((i) => i.ms);
  check("scheduleTimers armed the cycle and the rotation", mine.length === 2, mine.join());
  check("autocycleSec 0 waits at least 30 s", mine[0] >= 30000, mine[0]);
  check("profileRotate 0.001 min waits at least a minute", mine[1] >= 60000, mine[1]);
  const h2 = load("?display=main");
  const m0 = h2.intervals.length;
  h2.run(`S.autocycle = "cycle"; S.autocycleSec = "abc"; S.profileRotate = 0; scheduleTimers();`);
  const bad2 = h2.intervals.slice(m0).map((i) => i.ms);
  check("a non-numeric autocycleSec falls back to a safe period", bad2.length === 1 && Number.isFinite(bad2[0]) && bad2[0] >= 30000, bad2.join());
}

// ---- F5-17 / F5-18: the site zone, not the browser zone, decides local times -------------
function fakeDate(h, iso) {
  h.run(`(function () { const R = Date, at = R.parse(${JSON.stringify(iso)});
    Date = function (...a) { return a.length ? new R(...a) : new R(at); };
    Date.now = () => at; Date.parse = R.parse; Date.UTC = R.UTC; Date.prototype = R.prototype; })()`);
}
async function testReload() {
  const h = load("?display=main");
  h.run('S.dailyReload = true; var reloads = 0; location.reload = () => { reloads++; };');
  const tick = h.intervals.find((i) => i.ms === 30000);
  check("the daily-reload timer exists", !!tick, h.intervals.map((i) => i.ms).join());
  if (!tick) return;
  h.run('SITE = { timezone: "America/New_York" }');
  fakeDate(h, "2037-12-21T03:00:30Z");                  // 03:00 in the browser (UTC), 22:00 in New York
  tick.fn(); await h.flush();                          // the reload waits for the ISS video to close
  check("03:00 browser time is not 03:00 at the site", h.run("reloads") === 0, h.run("reloads"));
  fakeDate(h, "2037-12-21T08:00:30Z");                  // 03:00 in New York (EST)
  tick.fn(); await h.flush();                          // the reload waits for the ISS video to close
  check("03:00 at the site reloads", h.run("reloads") === 1, h.run("reloads"));
  h.run('SITE = {}; reloads = 0; RELOADING = false');
  fakeDate(h, "2037-12-21T03:00:30Z");
  tick.fn(); await h.flush();                          // the reload waits for the ISS video to close
  check("with no site zone the browser's own 03:00 still reloads", h.run("reloads") === 1, h.run("reloads"));
}
async function testManualTime() {
  const h = load("?display=main");
  h.run('SITE = { timezone: "America/New_York" }; S.timeMode = "manual"; S.manualTime = "2026-12-21T12:00"; resetClock();');
  const base = h.run("clockBase.sim");
  check("manualTime is read in the site zone (12:00 New York = 17:00Z)", base === Date.UTC(2026, 11, 21, 17, 0), new Date(base).toISOString());
  h.run('S.manualTime = "2026-07-01T12:00"; resetClock();');
  check("summer time uses the zone's DST offset (12:00 EDT = 16:00Z)", h.run("clockBase.sim") === Date.UTC(2026, 6, 1, 16, 0), new Date(h.run("clockBase.sim")).toISOString());
  h.run('S.manualTime = "2026-12-21T12:00:00Z"; resetClock();');
  check("an explicit Z is respected", h.run("clockBase.sim") === Date.UTC(2026, 11, 21, 12, 0));
  h.run('SITE = {}; S.manualTime = "2026-12-21T12:00"; resetClock();');
  check("with no site zone the browser zone applies", h.run("clockBase.sim") === Date.UTC(2026, 11, 21, 12, 0));
  h.run('S.manualTime = "garbage"; resetClock();');
  check("an unparsable time falls back to now", Math.abs(h.run("clockBase.sim") - Date.now()) < 5000);
}

// ---- F5-01: settings, presets, URLs and a manifest saved under the old catalog numbers still work ---
async function testLegacyIds() {
  const h = load("?display=main");
  h.store["terracron.settings.v1"] = JSON.stringify({ layers: { "1190": 50, "1201": 60, "temperature": 70 }, layerSets: { "71": "cloudcover" } });
  h.run("loadLocalSettings()");
  const S = JSON.parse(h.run("JSON.stringify(S)"));
  check("legacy: numeric layer keys in saved settings become slugs",
        S.layers["precip-radar"] === 50 && !("1190" in S.layers) && !("1201" in S.layers), JSON.stringify(S.layers));
  check("legacy: when both spellings are saved the slug's value wins", S.layers.temperature === 70, JSON.stringify(S.layers));
  check("legacy: layerSets keys too", S.layerSets["forecast-fields"] === "cloudcover" && !("71" in S.layerSets), JSON.stringify(S.layerSets));
  const pre = JSON.parse(h.run('JSON.stringify(canonPresets({ p: { layers: { "183": 90 }, sets: { "71": "wind" } } }))'));
  check("legacy: presets", pre.p.layers.earthquakes === 90 && pre.p.sets["forecast-fields"] === "wind", JSON.stringify(pre));
  const man = JSON.parse(h.run(`JSON.stringify(canonManifest({ layers: { "1044": { id: "1044", uses: ["183"] }, "183": { id: "183" } } }))`));
  check("legacy: a manifest still keyed by numbers is re-keyed",
        man.layers["quake-ripples"].id === "quake-ripples" && man.layers["quake-ripples"].uses[0] === "earthquakes" && man.layers.earthquakes, JSON.stringify(man));
  h.manifest = { layers: { "1190": { id: "1190" } } };      // an engine that has not been redeployed yet
  h.run("syncLayers = async () => {}");
  await h.run("fetchManifest()");
  check("legacy: fetchManifest re-keys a manifest published under numbers", h.run('Object.keys(MAN.layers).join() + "|" + MAN.layers["precip-radar"].id') === "precip-radar|precip-radar");
  check("legacy: a slug and an unknown id pass through", h.run('canonLayerId("precip-radar") + "|" + canonLayerId("nope") + "|" + canonLayerId("constructor")') === "precip-radar|nope|constructor");
}

// ---- ISS live view: the two NASA streams in turn ------------------------------------------
function testIssSwap() {
  const src = fs.readFileSync(path.join(WEB, "sky.js"), "utf8");
  const code = src.slice(src.indexOf("const PIP_SWAP_MIN"), src.indexOf("function updatePip()"));
  const ctx = vm.createContext({});
  vm.runInContext(code + "; this.pipFeed = pipFeed; this.MIN = PIP_SWAP_MIN;", ctx);
  const both = { hd: { embed: "a" }, live: { embed: "b" } }, step = ctx.MIN * 60000, t0 = 1000 * step;
  check("ISS swap: the stream changes at each interval and comes back", ctx.pipFeed(both, "swap", t0) === "hd" && ctx.pipFeed(both, "swap", t0 + step - 1) === "hd"
    && ctx.pipFeed(both, "swap", t0 + step) === "live" && ctx.pipFeed(both, "swap", t0 + 2 * step) === "hd");
  check("ISS swap: a fixed choice never changes", ctx.pipFeed(both, "live", t0) === "live" && ctx.pipFeed(both, "live", t0 + step) === "live" && ctx.pipFeed(both, "hd", t0 + step) === "hd");
  check("ISS swap: with one stream listed, that one plays", ctx.pipFeed({ live: {} }, "swap", t0) === "live" && ctx.pipFeed({ live: {} }, "hd", t0) === "live" && ctx.pipFeed({ hd: {} }, "swap", t0 + step) === "hd");
  check("ISS swap: no stream listed gives none", ctx.pipFeed({}, "swap", t0) === undefined);
  check("ISS swap: the stall watchdog is gone", !/enablejsapi|stallMs|pipWatch/.test(src));
  const h = load("?display=main");
  check("ISS live view defaults to swapping", JSON.parse(h.run("JSON.stringify(DEFAULTS)")).pipStream === "swap");
}

// ---- clock & date position, white date line at night -------------------------------------
async function testClockAndDateLine() {
  let h = load("?display=main");
  const def = JSON.parse(h.run("JSON.stringify(DEFAULTS)"));
  check("clockPos defaults to bottom (existing installs unchanged)", def.clockPos === "bottom" && h.run("S.clockPos") === "bottom", def.clockPos);
  check("idlWhite defaults to on", def.idlWhite === true && h.run("S.idlWhite") === true, def.idlWhite);

  // the rows: label, options, section
  const rowsOf = (setup) => JSON.parse(h.run(`${setup || ""}; JSON.stringify(settingsSchema({ S, SITE: {}, SETS, MAN: null, presets: {}, run: {} }))`));
  const OPEN = `SETS = { default: { set: "open", mode: "oceanic" }, zooms: [{ id: "eu", name: "Europe" }], overlays: {},
    sets: { open: { label: "Open", modes: { oceanic: { label: "Oceanic", parts: [{ id: "relief" }, { id: "idl", url: "idl.webp" }] }, relief: { label: "Relief", url: "r.webp" } } } } }`;
  let rows = rowsOf(OPEN);
  const secOf = (key) => { let sec = ""; for (const r of rows) { if (r.section) sec = r.section; else if (r.key === key) return sec; } return null; };
  const clock = rows.find((r) => r.key === "clockPos");
  check("clockPos row: label and Top / Middle / Bottom", clock && clock.label === "Clock & date position" && JSON.stringify(clock.options) === '[["top","Top"],["middle","Middle"],["bottom","Bottom"]]', JSON.stringify(clock));
  check("clockPos row is in the Time section", secOf("clockPos") === "Time", secOf("clockPos"));
  let idl = rows.find((r) => r.key === "idlWhite");
  check("idlWhite row: label, toggle, in the Map section", idl && idl.label === "White date line at night" && idl.type === "toggle" && secOf("idlWhite") === "Map", JSON.stringify(idl));
  check("idlWhite has no 'need' on a map with a date line", idl && !idl.need, idl && idl.need);
  rows = rowsOf('S.mode = "relief"');
  check("idlWhite is flagged inert on a map without a date line part", rows.find((r) => r.key === "idlWhite").need === "this map has no date line");
  rows = rowsOf('S.mode = "oceanic"; S.baseParts = { "open/oceanic": { idl: false } }');
  check("idlWhite is flagged inert when the date line part is turned off", /date line/.test(rows.find((r) => r.key === "idlWhite").need || ""));
  rows = rowsOf('S.baseParts = {}; S.zoom = "eu"');
  check("idlWhite is flagged inert on a zoomed map", rows.find((r) => r.key === "idlWhite").need === "world map only");

  // which map the page loads: the white copy only exists with the toggle on AND an idl part in use
  h.run(OPEN + "; S.set = 'open'; S.mode = 'oceanic'; S.zoom = 'world'; S.baseParts = {}; S.idlWhite = true;");
  const choice = () => JSON.parse(h.run("JSON.stringify(baseChoice())"));
  check("baseChoice: the white copy comes from the idl part", choice().idl === "idl.webp", choice().idl);
  h.run("S.idlWhite = false");
  check("baseChoice: toggle off, no white copy", choice().idl === "", choice().idl);
  h.run("S.idlWhite = true; S.baseParts = { 'open/oceanic': { idl: false } }");
  check("baseChoice: part turned off, no white copy", choice().idl === "", choice().idl);
  h.run("S.baseParts = {}; S.mode = 'relief'");
  check("baseChoice: a map with no idl part leaves the toggle inert (no error, no white copy)", !choice().idl && choice().url === "r.webp", JSON.stringify(choice()));

  // persistence: stored and server-saved with the rest, read back, absent key -> default
  h = load("?display=main");
  h.run("serverOK = true");
  h.run('S.clockPos = "top"; S.idlWhite = false; saveSettings()');
  const stored = JSON.parse(h.store["terracron.settings.v1"] || "{}");
  check("persistence: saved to local storage", stored.clockPos === "top" && stored.idlWhite === false, JSON.stringify([stored.clockPos, stored.idlWhite]));
  await h.flush();
  const put = h.puts.length ? JSON.parse(h.puts[h.puts.length - 1].body) : null;
  check("persistence: sent to the server", put && put.clockPos === "top" && put.idlWhite === false, put && JSON.stringify([put.clockPos, put.idlWhite]));
  h.run("loadLocalSettings()");
  check("persistence: read back after a reload", h.run("S.clockPos") === "top" && h.run("S.idlWhite") === false);
  h.store["terracron.settings.v1"] = JSON.stringify({ dark: 40 });
  h.run("loadLocalSettings()");
  check("persistence: an older saved document gets bottom / on", h.run("S.clockPos") === "bottom" && h.run("S.idlWhite") === true && h.run("S.dark") === 40);
  h.run('settingsChanged = () => {}; applySettings({ clockPos: "middle" }, true)');
  check("a server push sets the position", h.run("S.clockPos") === "middle", h.run("S.clockPos"));
}

// ---- profiles (presets) and the removed weather bundles ------------------------------------
async function testPresetsAndRemovedBundles() {
  let h = load("?display=main");
  h.run("serverOK = true; settingsChanged = () => {};");
  // apply: layers, opacities and sets of the preset; the profile name; saved
  h.run(`PRESETS = { "Wind & sea": { layers: { "wind-streamlines": 90, "wave-height": 80 }, sets: { "power-plants": "gas" } } };
         S.layers = { ft8: 50 }; applyPreset("Wind & sea")`);
  const S1 = JSON.parse(h.run("JSON.stringify(S)"));
  check("apply: the preset's layers replace the current ones", JSON.stringify(S1.layers) === '{"wind-streamlines":90,"wave-height":80}', JSON.stringify(S1.layers));
  check("apply: its sets are taken and the profile is named", S1.layerSets["power-plants"] === "gas" && S1.profile === "Wind & sea", JSON.stringify([S1.layerSets, S1.profile]));
  await h.flush();
  const put = h.puts.length ? JSON.parse(h.puts[h.puts.length - 1].body) : null;
  check("apply: saved to the server with the display's settings", put && put.profile === "Wind & sea" && put.layers["wave-height"] === 80, put && put.profile);
  h.run('applyPreset("no such profile")');
  check("apply: an unknown profile changes nothing", h.run("S.profile") === "Wind & sea" && h.run("Object.keys(S.layers).length") === 2);

  // the removed bundles: ids dropped from settings, presets and the URL; the layers picked one by one stay
  const ids = (code) => JSON.parse(h.run(`JSON.stringify(${code})`));
  const gone = ["1217", "1218", "1219", "1220", "1221", "1591", "radar-storms-lightning", "winds-jet-ir", "fire-weather-hotspots"];
  const dirty = Object.fromEntries([...gone.map((g) => [g, 50]), ["precip-radar", 85], ["1201", 60]]);
  check("removed bundles: canonSettings keeps the real layers only",
        JSON.stringify(ids(`canonSettings({ layers: ${JSON.stringify(dirty)}, profile: "Mine" })`)) === '{"layers":{"precip-radar":85,"temperature":60},"profile":"Mine"}');
  check("removed bundles: canonPresets too",
        JSON.stringify(ids(`canonPresets({ p: { layers: ${JSON.stringify(dirty)} } })`)) === '{"p":{"layers":{"precip-radar":85,"temperature":60}}}');
  check("removed bundles: every id in the engine's list is in the client's list",
        ids("[...REMOVED_LAYER_IDS].sort()").join() === ["1217", "1218", "1219", "1220", "1221", "1591", "fire-weather-hotspots", "radar-storms-lightning",
          "satellite-clouds-radar", "storms-clouds-wind", "temp-radar-wind", "winds-jet-ir"].sort().join());
  h.store["terracron.settings.v1"] = JSON.stringify({ layers: dirty, layerSets: { "power-plants": "lng" } });
  h.run("loadLocalSettings()");
  check("removed bundles: saved local settings load without them and without error",
        JSON.stringify(ids("S.layers")) === '{"precip-radar":85,"temperature":60}', JSON.stringify(ids("S.layers")));
  check("power plants: a saved 'lng' set is read as 'gas'", h.run('S.layerSets["power-plants"]') === "gas", h.run('S.layerSets["power-plants"]'));
  check("power plants: aliasing leaves other layers' sets, lists and 'gas' alone",
        JSON.stringify(ids('canonLayerSets({ "power-plants": "gas", "forecast-fields": "lng", "amateur-satellites": ["iss", "lng"] })')) === '{"power-plants":"gas","forecast-fields":"lng","amateur-satellites":["iss","lng"]}');
  check("power plants: a preset's 'lng' set too", ids('canonPresets({ g: { layers: {}, sets: { "power-plants": "lng" } } })').g.sets["power-plants"] === "gas");

  // ?layers= naming a removed bundle: ignored, the others applied
  h = load("?display=main&layers=1217,precip-radar,fire-weather-hotspots,temperature");
  h.run(`settingsChanged = () => {}; initGL = () => true; computeView = () => {}; computeLayout = () => {};
         applyTextStyles = () => {}; ensureTextures = async () => {}; draw = () => {}; fetchManifest = async () => {};
         syncLayers = async () => {}; scheduleTimers = () => {}; liveConnect = () => {};
         waitForLayerTextures = async () => {}; layerDefault = () => 80;`);
  h.run("serverOK = true");
  await h.run("main()");
  await h.tick();
  check("?layers= naming removed bundles: they are skipped, the real layers stay",
        JSON.stringify(Object.keys(JSON.parse(h.run("JSON.stringify(S.layers)")))) === '["precip-radar","temperature"]', h.run("JSON.stringify(S.layers)"));
}

// ---- the Human and Ham radio styles in the style picker -----------------------------------
function testOpenDataStyles() {
  const h = load("?display=main");
  const part = (id, blend) => ({ id, label: id, blend: blend || "normal", url: id + ".webp" });
  h.run(`SETS = { default: { set: "open", mode: "oceanic" }, overlays: {},
    zooms: [{ id: "EU", name: "Europe", extent: [0, 1, 0, 1], maps: { open: {
      oceanic: { url: "EU-oceanic.webp", extent: [0, 1, 0, 1] }, human: { url: "EU-human.webp", extent: [0.5, 0.2, 0.3, 0.1] }, ham: { url: "EU-ham.webp", extent: [0.5, 0.2, 0.3, 0.1] } } } }],
    sets: { open: { label: "Earth View", lights: "l.webp", credit: "NASA", modes: {
      oceanic: { label: "Oceanic", parts: [${JSON.stringify(part("relief"))}] },
      human: { label: "Human", credit: "GPW-CREDIT", parts: [${JSON.stringify(part("relief"))}, ${JSON.stringify(part("density", "multiply"))}, ${JSON.stringify(part("cities"))}] },
      ham: { label: "Ham radio", credit: "HAM-CREDIT", parts: [${JSON.stringify(part("relief"))}, ${JSON.stringify(part("cq"))}] } } } } }; S.set = "open"; S.baseParts = {}; S.zoom = "world"`);
  const rows = JSON.parse(h.run("JSON.stringify(settingsSchema({ S, SITE: {}, SETS, MAN: null, presets: {}, run: {} }))"));
  const style = rows.find((r) => r.key === "mode");
  check("style picker offers Oceanic, Human and Ham radio", style && JSON.stringify(style.options.map((o) => o[1])) === '["Oceanic","Human","Ham radio"]', style && JSON.stringify(style.options));
  const choice = (mode, zoom) => JSON.parse(h.run(`S.mode = ${JSON.stringify(mode)}; S.zoom = ${JSON.stringify(zoom)}; view.zoom = SETS.zooms.find((z) => z.id === S.zoom) || null; JSON.stringify(baseChoice())`));
  let c = choice("human", "world");
  check("Human world map: its parts in order, multiply part kept", c.world && c.url === "relief.webp+density.webp+cities.webp" && c.parts[1].blend === "multiply", c.url);
  h.run('S.baseParts = { "open/human": { density: false } }');
  c = choice("human", "world");
  check("Human world map: a part turned off is left out", c.url === "relief.webp+cities.webp", c.url);
  h.run("S.baseParts = {}");
  c = choice("ham", "EU");
  check("Ham zoom map: the region's own Ham radio picture, placed by its own extent", !c.world && c.url === "EU-ham.webp" && c.ext[0] === 0.5, JSON.stringify(c));
  c = choice("human", "EU");
  check("Human zoom map: the region's Human picture", c.url === "EU-human.webp", c.url);
  h.run('SETS.zooms[0].maps.open.ham = undefined; delete SETS.zooms[0].maps.open.ham');
  c = choice("ham", "EU");
  check("a style with no drawn zoom map falls back to another map of the region, not a blank", c.url === "EU-oceanic.webp", c.url);
}

// ---- Mechanical display mode: the option, the map it draws (the chosen one), and the instrument's geometry ---------
async function testMechanicalMode() {
  let h = load("?display=main");
  const def = JSON.parse(h.run("JSON.stringify(DEFAULTS)"));
  check("displayMode defaults to standard (existing installs unchanged)", def.displayMode === "standard" && h.run("S.displayMode") === "standard", def.displayMode);
  const SETUP = `SETS = { default: { set: "private", mode: "human" }, zooms: [], overlays: {},
    sets: { private: { label: "Private", lights: "g-lights.webp", modes: { human: { label: "Human", url: "g-human.webp" }, oceanic: { label: "Oceanic", url: "g-oceanic.webp" } } },
            open: { label: "Open", lights: "o-lights.webp", modes: { bluemarble: { label: "Blue", url: "o-blue.webp" },
              oceanic: { label: "Oceanic", parts: [{ id: "relief", url: "o-relief.webp" }, { id: "idl", url: "o-idl.webp" }] } } } } };
    S.set = "private"; S.mode = "human"; S.zoom = "world"; S.baseParts = {}; S.idlWhite = true; S.displayMode = "standard"; view.zoom = null;`;
  h.run(SETUP);
  const choice = () => JSON.parse(h.run("JSON.stringify(baseChoice())"));
  check("standard: the display's own set and style are drawn", choice().url === "g-human.webp" && choice().lights === "g-lights.webp", JSON.stringify(choice()));
  h.run('S.displayMode = "mechanical"');
  let c = choice();
  check("mechanical: the display's own set and style are drawn, as in standard", c.url === "g-human.webp" && c.lights === "g-lights.webp", JSON.stringify(c));
  check("mechanical: the saved set and style are left untouched", h.run('S.set + "/" + S.mode') === "private/human", h.run('S.set + "/" + S.mode'));
  h.run('S.set = "open"; S.mode = "bluemarble"');
  check("mechanical: open/bluemarble is drawn when chosen", choice().url === "o-blue.webp" && choice().lights === "o-lights.webp", JSON.stringify(choice()));
  h.run('S.mode = "oceanic"');
  c = choice();
  check("mechanical: open/oceanic is drawn when chosen, with its date line part", c.url.startsWith("o-relief.webp") && c.idl === "o-idl.webp", JSON.stringify(c));
  h.run('S.baseParts = { "open/oceanic": { idl: false } }');
  c = choice();
  check("mechanical: baseParts of the chosen map apply", !c.url.includes("o-idl.webp") && c.idl === "", JSON.stringify(c));
  h.run('S.baseParts = {}; S.displayMode = "standard"');
  check("standard and mechanical draw the same map", choice().url.startsWith("o-relief.webp"), choice().url);
  // zoomed maps: the chosen set's zoom map in both modes
  h.run(`S.set = "private"; S.mode = "human"; S.displayMode = "mechanical";
    view.zoom = { maps: { private: { "*": { url: "gz.webp", extent: [0, 1, 0, 1] } }, open: { oceanic: { url: "oz.webp", extent: [0, 1, 0, 1] }, "*": { url: "oz-any.webp", extent: [0, 1, 0, 1] } } } };`);
  check("mechanical: a zoom draws the chosen set's zoom map", choice().url === "gz.webp", choice().url);
  h.run('S.displayMode = "standard"');
  check("standard: a zoom draws the chosen set's zoom map", choice().url === "gz.webp", choice().url);
  h.run("view.zoom = null");
  check("mapChoice: the chosen map in mechanical mode, whatever sets exist",
        h.run('JSON.stringify(mapChoice({ displayMode: "mechanical", set: "x", mode: "y" }, { sets: { x: {} } }))') === '{"set":"x","mode":"y"}');

  // the settings page rows
  const rows = (mode) => JSON.parse(h.run(`${SETUP}; S.displayMode = "${mode}"; JSON.stringify(settingsSchema({ S, SITE: {}, SETS, MAN: null, presets: {}, run: {} }))`));
  let r = rows("standard");
  const row = (key) => r.find((x) => x.key === key);
  check("displayMode row: Standard / Mechanical, in the Display section", row("displayMode") && row("displayMode").options.map((o) => o[0]).join() === "standard,mechanical", JSON.stringify(row("displayMode")));
  check("standard: Art set and Map style carry no note", !row("set").need && !row("mode").need);
  r = rows("mechanical");
  check("mechanical: Art set and Map style can be changed (no note)", !row("set").need && !row("mode").need, JSON.stringify([row("set").need, row("mode").need]));
  check("mechanical: the chosen set lists its own styles", row("mode").options.map((o) => o[0]).join() === "human,oceanic", JSON.stringify(row("mode").options));
  check("mechanical: Map motion says it always scrolls", /always scrolls/.test(row("scroll").need), row("scroll").need);
  const quick = JSON.parse(h.run('JSON.stringify(quickSchema({ S, SITE: {}, SETS, MAN: null, presets: {}, run: {}, settingsUrl: "x" }).filter((x) => x.key).map((x) => x.key))'));
  check("the on-screen menu offers the display mode", quick.includes("displayMode"), quick.join());

  // motion: a belt, whatever Map motion says
  h.run('SETS = SETS; S.scroll = "fixed"; S.centerHome = true; S.displayMode = "standard"');
  check("standard: fixed / centre-on-home hold the map still", h.run("scrollClassic()") === false);
  h.run('S.displayMode = "mechanical"');
  check("mechanical: the map always scrolls with noon at the centre", h.run("scrollClassic()") === true);

  // geometry: the film strip's parts add up to the screen height and the film fits the width
  for (const [w, hh] of [[1920, 1080], [3840, 2160], [1366, 768], [1280, 1024]]) {
    const g = JSON.parse(h.run(`JSON.stringify(mechBox(${w}, ${hh}))`));
    check(`geometry ${w}x${hh}: hour columns + perforations + map + margin fit the height`, g.rectH > hh * 0.5 && g.header + 2 * g.perf + g.rectH + g.margin === hh, JSON.stringify(g));
    check(`geometry ${w}x${hh}: the film fits the width`, g.rectW > 0 && g.rectW + 2 * g.side === w);
  }
  // persistence and the URL override
  h = load("?display=main");
  h.run("serverOK = true");
  h.run('S.displayMode = "mechanical"; saveSettings()');
  const stored = JSON.parse(h.store["terracron.settings.v1"] || "{}");
  check("persistence: displayMode is saved with the rest", stored.displayMode === "mechanical", stored.displayMode);
  await h.flush();
  const put = h.puts.length ? JSON.parse(h.puts[h.puts.length - 1].body) : null;
  check("persistence: sent to the server", put && put.displayMode === "mechanical");
  h.run("loadLocalSettings()");
  check("persistence: read back", h.run("S.displayMode") === "mechanical");
  h.store["terracron.settings.v1"] = JSON.stringify({ dark: 40 });
  h.run("loadLocalSettings()");
  check("persistence: an older saved document gets standard", h.run("S.displayMode") === "standard");
}

// ---- Mechanical display mode: the option, its rows, and the clockwork's arithmetic ---------------
async function testMechanical() {
  let h = load("?display=main");
  const def = JSON.parse(h.run("JSON.stringify(DEFAULTS)"));
  check("displayMode defaults to standard (existing installs unchanged)", def.displayMode === "standard" && h.run("S.displayMode") === "standard" && h.run("isMech()") === false, def.displayMode);
  const rowsOf = (setup) => JSON.parse(h.run(`${setup || ""}; JSON.stringify(settingsSchema({ S, SITE: {}, SETS: { sets: {}, zooms: [], overlays: {} }, MAN: null, presets: {}, run: {} }))`));
  let rows = rowsOf("");
  const mode = rows.find((r) => r.key === "displayMode");
  let sec = ""; let where = null; for (const r of rows) { if (r.section) sec = r.section; else if (r.key === "displayMode") where = sec; }
  check("displayMode row: Standard / Mechanical, in the Display section", mode && mode.type === "choice" && mode.options.map((o) => o[0]).join() === "standard,mechanical" && where === "Display", JSON.stringify([mode, where]));
  check("standard mode: no row is flagged as inert because of it", rows.filter((r) => /Mechanical mode/.test(r.need || "")).length === 0);
  rows = rowsOf('S.displayMode = "mechanical"');
  const inert = rows.filter((r) => /Mechanical mode/.test(r.need || "")).map((r) => r.key).sort().join();
  check("mechanical mode flags the rows it overrides (twilight, line, slim, seconds, clock position, date format, scroll, centre)", ["clockPos", "dateFmt", "line", "scroll", "seconds", "slim", "twilight"].every((k) => inert.split(",").includes(k)), inert);
  check("mechanical mode keeps the Show UTC and UTC 12-hour rows live (it has a UTC drum in the right column)", !rows.find((r) => r.key === "utc").need && !/Mechanical mode/.test(rows.find((r) => r.key === "utc12").need || ""), JSON.stringify([rows.find((r) => r.key === "utc").need, rows.find((r) => r.key === "utc12").need]));
  check("the on-screen menu offers the mode too", JSON.parse(h.run("JSON.stringify(quickSchema({ S, SITE: {}, SETS: { sets: {}, zooms: [], overlays: {} }, MAN: null, presets: {}, run: {} }))")).some((r) => r.key === "displayMode"));
  h = load("?display=main&displayMode=mechanical");
  h.run(`settingsChanged = () => {}; initGL = () => true; computeView = () => {}; computeLayout = () => {}; applyTextStyles = () => {}; ensureTextures = async () => {};
         draw = () => {}; fetchManifest = async () => {}; syncLayers = async () => {}; scheduleTimers = () => {}; liveConnect = () => {}; waitForLayerTextures = async () => {};`);
  h.run("serverOK = true");
  await h.run("main()"); await h.tick();
  check("?displayMode=mechanical switches this page only", h.run("isMech()") === true);
  h.puts.length = 0; h.run('S.zoom = "na"; saveSettings()'); await h.flush();
  const put = h.puts.length ? JSON.parse(h.puts[h.puts.length - 1].body) : null;
  check("... and is not saved to the server (a screenshot link never rewrites the display)", put && put.displayMode === "standard", put && put.displayMode);

  // the belt: one turn a day, in 1-px clicks (rate derived from the map's width)
  h = load("?display=main");
  h.run("layout.mapW = 1000; S.displayMode = 'mechanical'");
  const day = Date.UTC(2026, 5, 21), clicks = (ms) => h.run(`mechClicks(new Date(${day + ms}))`);
  check("belt: the clicks in a UTC day equal the map's width in px (1000)", clicks(86399999).n === 999 && clicks(0).n === 0 && clicks(43200000).n === 500);
  const lon = (ms) => h.run(`mechCenterLon(new Date(${day + ms}))`);
  const per = 86400000 / 1000;                             // one click every 86.4 s on a 1000 px map
  check("belt: between clicks, once settled, it holds still", Math.abs(lon(per * 10 + 5000) - lon(per * 10 + 60000)) < 1e-9, lon(per * 10 + 5000) + " vs " + lon(per * 10 + 60000));
  check("belt: each click moves it exactly 1 px (0.36 deg on a 1000 px world)", Math.abs((lon(per * 11 + 5000) - lon(per * 10 + 5000)) + 0.36) < 1e-9, lon(per * 11 + 5000) - lon(per * 10 + 5000));
  check("belt: just after a click it is still settling (not yet at rest)", Math.abs(lon(per * 10 + 100) - lon(per * 10 + 5000)) > 1e-4);
  check("belt: noon is at the centre of the map at 12:00 UTC (as in classic motion)", Math.abs(((lon(43200000) % 360) + 360) % 360 - 0) < 0.4 || Math.abs(Math.abs(lon(43200000)) - 360) < 0.4, lon(43200000));

  // wheels roll only when their value changes, and take the short way round
  h.run("var w = mkWheel(DIG(10), 24); wheelSet(w, 3, 0, false);");
  check("wheel: the first value is set, not rolled", h.run("w.shown === 3 && w.pos === 3 && wheelValue(w, 5) === 3"));
  h.run("wheelSet(w, 3, 1000, false)");
  check("wheel: the same value does not start a roll", h.run("w.t0 < 0 && wheelValue(w, 1001) === 3"));
  h.run("wheelSet(w, 4, 2000, false)");
  check("wheel: a new value rolls (half-rolled partway), and ends exactly on it", h.run("wheelValue(w, 2000 + MECH_ROLL_MS / 3)") > 3.02 && h.run("wheelValue(w, 2000 + MECH_ROLL_MS / 3)") < 3.98 && h.run("wheelValue(w, 2000 + MECH_ROLL_MS * 2)") === 4);
  h.run("var w2 = mkWheel(DIG(10), 24); wheelSet(w2, 9, 0, false); wheelSet(w2, 0, 10, false)");
  check("wheel: 9 to 0 is one step forward", h.run("w2.pos") === 10);
  h.run("var w3 = mkWheel(DIG(10), 24); wheelSet(w3, 3, 0, false); wheelSet(w3, 0, 10, false)");
  check("wheel: 23:59 to 00:00 turns the units wheel back 3, not on 7", h.run("w3.pos") === 0);

  // the distance odometer: the day/night line moves at the Earth's equatorial surface speed
  const mph = h.run("MILES_EQUATOR / 24");
  check("night-line speed is ~1,038 mph at the equator (24,901.5 mi round / 24 h)", Math.abs(mph - 1037.56) < 0.1, mph);
  // the shape of the line: changes once a day, at local midnight
  h.run("SITE = { timezone: 'Europe/London' }");
  const d = (iso) => h.run(`mechDecl(new Date(${JSON.stringify(iso)}))`);
  check("declination: the same all day, from just after local midnight settles to the evening", Math.abs(d("2026-10-11T23:30:00Z") - d("2026-10-12T20:00:00Z")) < 1e-12, d("2026-10-11T23:30:00Z") + " " + d("2026-10-12T20:00:00Z"));
  check("declination: it steps at local midnight (23:00Z in London, BST)", Math.abs(d("2026-10-11T23:30:00Z") - d("2026-10-11T22:00:00Z")) > 1e-5);
  check("declination: October 12 is about -7 deg", Math.abs(d("2026-10-12T00:00:00Z") * 180 / Math.PI + 7.2) < 0.6, d("2026-10-12T00:00:00Z") * 180 / Math.PI);
  // DST: the site's midnight is its real one on the days that are 23 and 25 hours long
  const mid = (iso) => new Date(h.run(`localMidnightMs(new Date(${JSON.stringify(iso)}))`)).toISOString();
  check("local midnight, ordinary day (BST): 23:00Z the evening before", mid("2026-10-11T20:00:00Z") === "2026-10-10T23:00:00.000Z", mid("2026-10-11T20:00:00Z"));
  check("local midnight on the fall-back day (Oct 25 2026, 25 h): still 23:00Z (the evening before) after the change", mid("2026-10-25T12:00:00Z") === "2026-10-24T23:00:00.000Z" && mid("2026-10-25T00:30:00Z") === "2026-10-24T23:00:00.000Z" && mid("2026-10-25T23:59:59Z") === "2026-10-24T23:00:00.000Z", mid("2026-10-25T12:00:00Z"));
  check("... and the next day starts at 00:00Z (GMT)", mid("2026-10-26T00:00:01Z") === "2026-10-26T00:00:00.000Z", mid("2026-10-26T00:00:01Z"));
  check("local midnight on the spring-forward day (Mar 29 2026, 23 h): 00:00Z, before the change", mid("2026-03-29T12:00:00Z") === "2026-03-29T00:00:00.000Z" && mid("2026-03-29T00:30:00Z") === "2026-03-29T00:00:00.000Z" && mid("2026-03-29T22:59:59Z") === "2026-03-29T00:00:00.000Z", mid("2026-03-29T12:00:00Z"));
  check("declination steps at the real midnight of the fall-back day, not an hour late", Math.abs(d("2026-10-24T23:30:00Z") - d("2026-10-24T22:00:00Z")) > 1e-5 && Math.abs(d("2026-10-24T23:30:00Z") - d("2026-10-25T00:30:00Z")) < 1e-12);
  // perforations: 35mm proportions, big enough to read as film, a whole number to the turn
  h.run("view.classic = true; view.du = 1; layout.mapW = 1653");
  const pf = JSON.parse(h.run("JSON.stringify(mechPerf(mechBox(1920, 1080)))")), gb = JSON.parse(h.run("JSON.stringify(mechBox(1920, 1080))"));
  check("perforations: 16-20 px wide at 1080p, 2.8 : 2.0", pf.pw >= 16 && pf.pw <= 20 && Math.abs(pf.pw / pf.ph - 1.4) < 1e-9, JSON.stringify(pf));
  check("perforations: pitch within 2% of 4.75 : 2.8 of the width, a whole number to the turn of the world", Math.abs(pf.pitch / (pf.pw * 4.75 / 2.8) - 1) < 0.02 && Number.isInteger(pf.n) && Math.abs(pf.n * pf.pitch - 1653) < 1e-9, JSON.stringify(pf));
  check("perforations: the band is about 30 px and holds the holes with room to spare", gb.perf >= 28 && gb.perf - pf.ph >= 12, gb.perf);
  // the roller at each end: the film is flat in the middle and closes up toward the ends
  h.run("layout.vh = 1080; S.displayMode = 'mechanical'");
  const ro = JSON.parse(h.run("JSON.stringify(mechRoll())"));
  check("roller: the curved zone is 40-60 px at 1080p and holds more film than its width", ro.E >= 40 && ro.E <= 60 && ro.over > 5 && ro.over < 20, JSON.stringify(ro));
  check("roller: the middle of the film is flat (x = distance along it)", h.run("rollX(800)") === 800 && h.run("rollX(mechRoll().E)") === ro.E && h.run("rollCos(800)") === 1);
  check("roller: the picture ends exactly at the map's two edges", Math.abs(h.run("rollX(-mechRoll().over)")) < 1e-9 && Math.abs(h.run("rollX(1653 + mechRoll().over)") - 1653) < 1e-9);
  check("roller: equal steps along the film get closer together toward the end (foreshortening)", h.run("rollX(20) - rollX(10)") < 9.5 && h.run("rollX(10) - rollX(0)") < h.run("rollX(20) - rollX(10)") && h.run("rollCos(-mechRoll().over)") < 0.51);
  check("roller: left and right are mirror images", Math.abs(h.run("rollX(7)") + h.run("rollX(1653 - 7)") - 1653) < 1e-9);
  h.run("view.classic = false; view.du = 0.175");
  check("perforations on a zoomed map keep the same size and pitch (they do not scale with the zoom)", Math.abs(h.run("mechPerf(mechBox(1920, 1080)).pitch") - pf.pw * 4.75 / 2.8) < 1e-9);
  h.run("view.classic = true; view.du = 1; S.h24 = false; mw = null");
  check("12-hour time: the tens wheel shows a blank, not a leading zero", h.run("mechWheels().time[0].syms.join('|')") === "|1" && h.run("S.h24 = true, mechWheels().time[0].syms.join('|')") === "0|1|2");
  const ang = (iso) => h.run(`seasonAngle(new Date(${JSON.stringify(iso)}).getTime())`);
  check("season dial: June solstice at the top, December solstice at the bottom", Math.abs(ang("2026-06-21T18:00:00Z")) < 0.03 && Math.abs(Math.abs(ang("2026-12-21T18:00:00Z")) - Math.PI) < 0.05, ang("2026-06-21T18:00:00Z") + " " + ang("2026-12-21T18:00:00Z"));
  // ---- the bottom row: time, date and miles only, between the inside edges of the two drums and clear of them
  h.run("S.displayMode = 'mechanical'; layout.mapW = 1653; layout.mapX = 133; layout.vw = 1920; layout.vh = 1080; S.h24 = true; S.utc12 = false; mw = null");
  const clusters = (utc, vw, vh, h24) => JSON.parse(h.run(`S.utc = ${utc}; S.h24 = ${h24}; mw = null; layout.vw = ${vw}; layout.vh = ${vh}; layout.mech = { g: mechBox(${vw}, ${vh}) };
    layout.mapX = layout.mech.g.side; layout.mapW = ${vw} - 2 * layout.mech.g.side; JSON.stringify({ row: mechRow(), roll: mechRoll(), c: mechClusters(layout.mech.g, ...mechRow()), mapX: layout.mapX, mapW: layout.mapW })`));
  const off = clusters(false, 1920, 1080, true), on = clusters(true, 1920, 1080, true);
  check("bottom row: time, date and miles (no escapement, no season dial, no UTC cluster)", off.c.ids.join() === "time,date,odo" && on.c.ids.join() === "time,date,odo", on.c.ids.join());
  check("bottom row: Show UTC changes nothing in it", JSON.stringify(on.c) === JSON.stringify(off.c));
  const inside = (r) => { const lo = r.mapX + r.roll.E + r.roll.R, hi = r.mapX + r.mapW - r.roll.E - r.roll.R, last = r.c.ids[r.c.ids.length - 1];   // the drums' inside edges
    return r.c.x.time >= lo + 40 * r.roll.E / 58 && r.c.x[last] + r.c.w[last] <= hi - 40 * r.roll.E / 58 + 1e-6 && r.c.gap >= 8 * r.roll.E / 58 - 1e-9; };
  check("bottom row: it stands between the inside edges of the two drums, 40 px clear of each at 1080p", inside(off) && off.c.x.time - (off.mapX + off.roll.E + off.roll.R) >= 40, JSON.stringify(off));
  check("bottom row: 12-hour time is wider by the AM/PM wheel and still fits", (() => { const r = clusters(false, 1920, 1080, false); return r.c.w.time > off.c.w.time + 40 && inside(r); })());
  check("bottom row: still inside the drums on a small 16:9 screen (1366x768) and a 4:3 one (1440x1080), 12-hour", inside(clusters(true, 1366, 768, false)) && inside(clusters(true, 1440, 1080, false)), JSON.stringify(clusters(true, 1440, 1080, false)));
  check("side columns: at least 124 px of deck each side of the opening at 1080p, on any screen shape", [[1920, 1080], [1440, 1080], [2560, 1080]].every(([w, hh]) => { const g = JSON.parse(h.run(`JSON.stringify(mechBox(${w}, ${hh}))`)); return g.side >= 134; }));
  h.run("layout.mapW = 1653; layout.mapX = 133; layout.vw = 1920; layout.vh = 1080; layout.mech = { g: mechBox(1920, 1080) }");
  const cd = (hh, mi, h12) => JSON.stringify(h.run(`clockDigits(${hh}, ${mi}, ${h12})`));
  check("clock digits: 24-hour 03:07 and 23:59", cd(3, 7, false) === '{"d":[0,3,0,7],"pm":false}' && cd(23, 59, false) === '{"d":[2,3,5,9],"pm":true}', cd(3, 7, false));
  check("clock digits: 12-hour 3:07 PM has a blank tens wheel, midnight is 12 AM, noon 12 PM", cd(15, 7, true) === '{"d":[0,3,0,7],"pm":true}' && cd(0, 5, true) === '{"d":[1,2,0,5],"pm":false}' && cd(12, 0, true) === '{"d":[1,2,0,0],"pm":true}', cd(0, 5, true));
  // run the instruments' paint for real against a recording context
  h.run(`globalThis.REC = []; globalThis.mkRec = () => new Proxy({}, { get: (t, k) => (k === "measureText" ? () => ({ width: 10 }) : (...a) => { REC.push([String(k), ...a]); return mkRec(); }), set: () => true, has: () => false });`);
  const paint = (utc, u12, site, h24 = true) => {
    h.run(`S.utc = ${utc}; S.utc12 = ${u12}; S.h24 = ${h24}; mw = null; SITE = ${JSON.stringify(site)}; now = () => new Date("2026-10-12T03:07:00Z");
           for (const k of Object.keys(msw)) delete msw[k]; mside.key = ""; mside.sec = -1; sunDay.key = "";
           layout.dpr = 1; layout.mapY = 62; layout.mapH = 884; layout.mech = { g: mechBox(1920, 1080) }; mctx = mkRec(); mcv = { width: 1920 }; REC.length = 0; mechTick.last = 0; mechTick(1000)`);
    const texts = JSON.parse(h.run("JSON.stringify(REC.filter((r) => r[0] === 'fillText').map((r) => r[1]))"));
    const shown = (key) => h.run(`(msw[${JSON.stringify(key)}] || []).map((w) => w.syms[w.shown]).join('')`);
    return { texts, shown, time: h.run("mechWheels().time.map((w) => w.shown).join('')"), data: JSON.parse(h.run("JSON.stringify(mside.d)")) };
  };
  const LON = { timezone: "Europe/London" }, HNY = { timezone: "America/New_York", home: { lat: 40.71, lon: -74.01 } };
  const mOff = paint(false, false, LON), mOn = paint(true, false, LON);
  check("bottom row painted: TIME, DATE and NIGHT LINE TRAVEL, and no escapement", ["TIME", "DATE", "NIGHT LINE TRAVEL"].every((l) => mOn.texts.includes(l)) && !mOn.texts.includes("ESCAPEMENT"), mOn.texts.join("|"));
  check("left column painted: seconds, moon, sundial and season (sunrise, sunset and daylight need a home)", ["SECONDS", "MOON", "SUNDIAL", "SEASON"].every((l) => mOff.texts.includes(l)) && !mOff.texts.includes("SUNRISE") && mOff.data.sun === null, mOff.texts.join("|"));
  check("right column: the first clock is home's, named for the site's zone (London, 04:07 BST)", mOff.data.clocks[0].home === true && mOff.data.clocks[0].name === "LONDON" && mOff.texts.includes("HOME") && mOff.shown("home24") === "0407" && mOff.time === "0407", JSON.stringify(mOff.data.clocks));
  check("right column: a city that is home is not shown twice", mOff.data.clocks.filter((c) => c.name === "LONDON").length === 1 && mOff.data.clocks.map((c) => c.name).join() === "LONDON,TOKYO,SYDNEY", mOff.data.clocks.map((c) => c.name).join());
  check("right column: Tokyo and Sydney read their own wall clocks (12:07 JST, 14:07 AEDT)", mOff.shown("Asia/Tokyo24") === "1207" && mOff.shown("Australia/Sydney24") === "1407", mOff.shown("Asia/Tokyo24") + " " + mOff.shown("Australia/Sydney24"));
  check("UTC drum: none with Show UTC off", !mOff.texts.includes("UTC") && !mOff.data.clocks.some((c) => c.name === "UTC"), mOff.texts.join("|"));
  check("UTC drum: with Show UTC on it follows home's clock and shows 03:07", mOn.texts.includes("UTC") && mOn.data.clocks[1].name === "UTC" && mOn.shown("utc24") === "0307", JSON.stringify(mOn.data.clocks));
  check("UTC drum follows the UTC 12-hour setting (3:07 AM, blank tens wheel)", (() => { const m = paint(true, true, LON); return m.shown("utc12") === "307" && m.texts.includes("AM"); })());
  const chi = paint(true, false, HNY);                       // 23:07 EDT on October 11
  check("home is named for the detected zone: NEW YORK, with the three cities after UTC", chi.data.clocks.map((c) => c.name).join() === "NEW YORK,UTC,LONDON,TOKYO,SYDNEY" && chi.shown("home24") === "2307", chi.data.clocks.map((c) => c.name).join());
  check("12-hour home clock: 11:07 with HOME · PM under it", (() => { const m = paint(false, false, HNY, false); return m.shown("home12") === "1107" && m.texts.includes("HOME · PM"); })());
  check("sunrise, sunset and daylight at home (New York, October 11: about 07:01, 18:24, 11 h 22 min)", chi.texts.includes("SUNRISE") && chi.texts.includes("SUNSET") && chi.texts.includes("DAYLIGHT") &&
    chi.data.sun.rise[0] === 7 && Math.abs(chi.data.sun.rise[1] - 1) <= 5 && chi.data.sun.set[0] === 18 && Math.abs(chi.data.sun.set[1] - 24) <= 5 && chi.data.sun.len[0] === 11 && Math.abs(chi.data.sun.len[1] - 22) <= 5, JSON.stringify(chi.data.sun));
  check("sundial: in mid October it runs about 13 to 14 minutes fast of the clock", chi.data.eot > 12.5 && chi.data.eot < 14.5, chi.data.eot);
  check("frame counter: the belt's click count for the moment (03:07 UTC on a 1653 px belt = 214)", chi.data.frame === Math.floor((3 * 3600 + 7 * 60) / 86400 * 1653) && chi.shown("frame") === "0214", chi.data.frame + " " + chi.shown("frame"));
  check("space station: no block without its orbit layer (and none of its labels painted)", chi.data.iss === null && !chi.texts.includes("ISS LAT") && !chi.texts.includes("NEXT PASS"));
  h.run("S.timeMode = 'live'; SITE = { timezone: 'Europe/London' }");
  check("next pass: unknown without a home", h.run("mechNextPass({ satnum: '25544' }, new Date())") === null);
  // a site zone far from home's: the sun is up at the site's midnight, and the set that ends the day comes after the site's next midnight
  const sunAt = (site, iso) => JSON.parse(h.run(`SITE = ${JSON.stringify(site)}; sunDay.key = ""; now = () => new Date(${JSON.stringify(iso)}); JSON.stringify(mechSideData(now()).sun)`));
  const den = sunAt({ timezone: "UTC", home: { lat: 39.74, lon: -104.99 } }, "2026-06-21T18:00:00Z");
  check("sunrise/sunset: Denver on a UTC site clock in June is an ordinary 15-hour day (not 24 h with a 00:00 sunset)", den.len[0] === 14 || den.len[0] === 15 ? den.rise[0] === 11 && (den.set[0] === 2 || den.set[0] === 3) : false, JSON.stringify(den));
  const pol = sunAt({ timezone: "UTC", home: { lat: 78.2, lon: 15.6 } }, "2026-06-21T12:00:00Z"), dark = sunAt({ timezone: "UTC", home: { lat: 78.2, lon: 15.6 } }, "2026-12-21T12:00:00Z");
  check("sunrise/sunset: midnight sun is 24 h with no rise or set time; polar night is 0 h with none", pol.rise === null && pol.set === null && pol.len[0] === 24 && dark.rise === null && dark.set === null && dark.len[0] === 0 && dark.len[1] === 0, JSON.stringify([pol, dark]));
  check("sunrise/sunset: a day without them paints no 00:00 drum", (() => { const m = paint(false, false, { timezone: "UTC", home: { lat: 89, lon: 15.6 } }); return m.texts.includes("SUNRISE") && m.texts.includes("NONE TODAY") && m.shown("rise24") === ""; })());
  // the side columns keep painting until a frame was drawn with every wheel at rest, however late the next tick is
  h.run(`SITE = { timezone: "Europe/London" }; globalThis.CLOCK = Date.parse("2026-10-12T03:07:10Z"); now = () => new Date(CLOCK); globalThis.RN = 5000; globalThis.performance = { now: () => RN };
         for (const k of Object.keys(msw)) delete msw[k]; mside.key = ""; mside.sec = -1; mside.settled = false; mechTick.last = 0; mechTick(1000); mechTick.last = 0; RN += 2000; mechTick(2000)`);
  check("side columns: at rest once painted with nothing rolling", h.run("mside.settled") === true);
  h.run("CLOCK = Date.parse('2026-10-12T03:08:00Z'); mechTick.last = 0; RN += 100; mechTick(3000)");
  check("side columns: a new minute starts the home drum rolling and they are not at rest", h.run("mside.settled") === false && h.run("msw.home24[3].shown") === 8);
  h.run("mechTick.last = 0; RN += 5000; REC.length = 0; mechTick(9000)");      // the next tick comes 5 s late (a stall)
  check("side columns: a tick long after the roll still paints the finished wheels, then rests", h.run("mside.settled") === true && h.run("REC.filter((r) => r[0] === 'fillText' && r[1] === 'MOON').length") === 1 && h.run("wheelValue(msw.home24[3], RN)") === 8);
  h.run("mechTick.last = 0; RN += 100; REC.length = 0; mechTick(9100)");
  check("side columns: at rest they are not painted again (only the seconds wheel and the bottom row)", h.run("REC.filter((r) => r[0] === 'fillText' && r[1] === 'MOON').length") === 0 && h.run("REC.filter((r) => r[0] === 'fillText' && r[1] === 'TIME').length") === 1);
  // the frame counter rolls on the click itself, not at the next whole second
  h.run(`layout.mapW = 1653; var day0 = Date.UTC(2026, 9, 12), n0 = mechClicks(now()).n + 1, at = (n) => day0 + Math.ceil(n * 864e5 / 1653);
         while (at(n0) % 1000 < 300 || at(n0) % 1000 > 700) n0++;                  // a click that falls in the middle of a second
         CLOCK = at(n0) - 150; mechTick.last = 0; RN += 100; mechTick(9200)`);
  const before = h.run("mside.d.frame");
  h.run("CLOCK = at(n0) + 1; mechTick.last = 0; RN += 100; mechTick(9300)");
  check("frame counter: it takes the new count in the tick the film clicks, inside the same second", before === h.run("n0 - 1") && h.run("mside.d.frame") === h.run("n0") && h.run("Math.floor((at(n0) - 150) / 1000) === Math.floor((at(n0) + 1) / 1000)") === true, before + " -> " + h.run("mside.d.frame"));
  h.run("delete globalThis.performance; now = () => new Date('2026-10-12T03:07:00Z'); S.timeMode = 'live'; SITE = { timezone: 'Europe/London' }");
  // a screen too narrow for three groups drops the miles and keeps the rest clear of the drums
  const narrow = clusters(false, 1280, 1024, false);
  check("bottom row: a 5:4 screen in 12-hour mode drops the miles odometer and stays inside the drums", narrow.c.ids.join() === "time,date" && inside(narrow), JSON.stringify(narrow.c));
  h.run("layout.mapW = 1653; layout.mapX = 133; layout.vw = 1920; layout.vh = 1080; layout.mech = { g: mechBox(1920, 1080) }; S.h24 = true; mw = null");
  // the drums block the lamp: a perforation on a drum is steel, one on the flat is the lamp
  h.run(`view.classic = true; view.du = 1; view.u0 = 0.37; layout.mapW = 1653; layout.mapX = 133; layout.mapY = 62; layout.mapH = 884;
         globalThis.FILLS = []; var fc = new Proxy({}, { get: (t, k) => (k === "fillStyle" ? t.fs : k === "globalAlpha" ? t.ga : (...a) => { if (k === "roundRect") t.last = a; if (k === "fill" && t.last) FILLS.push([t.last[0] + t.last[2] / 2, t.fs, t.ga === undefined ? 1 : t.ga]); return fc; }),
           set: (t, k, v) => { if (k === "fillStyle") t.fs = v; if (k === "globalAlpha") t.ga = v; return true; }, has: () => false });
         drawFilm(fc)`);
  const fills = JSON.parse(h.run("JSON.stringify(FILLS)")), E = h.run("mechRoll().E"), lampAt = (x0, x1) => fills.filter((f) => f[0] >= x0 && f[0] <= x1 && f[1] === h.run("MECH_HOLE") && f[2] > 0.99).length;
  const steelAt = (x0, x1) => fills.filter((f) => f[0] >= x0 && f[0] <= x1 && f[1] === h.run("MECH_STEEL")).length;
  check("perforations: over the flat every hole is lit by the lamp", lampAt(133 + E + 20, 133 + 1653 - E - 20) >= 90, lampAt(133 + E + 20, 133 + 1653 - E - 20));
  check("perforations: on the drums the holes show steel and no lamp at full strength", steelAt(133, 133 + E - 12) >= 2 && steelAt(133 + 1653 - E + 12, 133 + 1653) >= 2 && lampAt(133, 133 + E - 12) === 0 && lampAt(133 + 1653 - E + 12, 133 + 1653) === 0,
    JSON.stringify(fills.filter((f) => f[0] < 133 + E).slice(0, 8)));
  check("shader: the picture is dimmed and the pinpricks are put out where the film is on a drum", /onRoll/.test(h.run("FS")) && /\(1\.0 - onRoll\)/.test(h.run("FS")) && /col \*= 1\.0 - 0\.42 \* onRoll/.test(h.run("FS")));
  h.run("SITE = { timezone: 'Europe/London' }; S.utc = false; S.h24 = true; mw = null");
  // ---- the hour band follows the film where it wraps over a roller (cell edges go through the same mapping as the picture)
  const band = (slim, mode = "mechanical") => {
    h.run(`S.slim = ${slim}; S.h24 = true; S.displayMode = "${mode}"; SITE = { timezone: "Europe/London" }; now = () => new Date("2026-10-12T03:07:00Z");
           view.classic = true; view.du = 1; view.u0 = 0.37; layout.mapW = 1653; layout.mapX = 133; layout.header = 54; layout.vw = 1920; layout.vh = 1080;
           layout.mech = { g: mechBox(1920, 1080) }; REC.length = 0; drawHeader(mkRec(), now())`);
    return JSON.parse(h.run("JSON.stringify(REC.filter((r) => r[0] === 'fillRect' && r[1] > 0 && r[3] < 1000).map((r) => [r[1], r[2], r[3], r[4]]))"));   // [x, y, w, h] of every cell
  };
  const zw = 1653 / 24, rx = (f) => h.run(`rollX(${f})`), roll = h.run("mechRoll().E");
  const ruler = band(false).filter((r) => r[1] === 0 && r[3] < 40);
  const colsOk = (() => {                                   // every ruler column's edges are the film's, through rollX
    let ok = 0, bad = [];
    for (let k = -13; k <= 13; k++) {
      const f = 1653 / 2 + (k - 0.5) * zw, x0 = 133 + rx(f), w = rx(f + zw) - rx(f);
      if (x0 > 133 + 1653 || x0 + w < 133 || w < 0.75) continue;
      const hit = ruler.find((r) => Math.abs(r[0] - x0) < 1e-6 && Math.abs(r[2] - w) < 1e-6);
      if (hit) ok++; else bad.push([k, x0, w]);
    }
    return { ok, bad };
  })();
  check("hour band (ruler): every column's edges follow the roller mapping, so the ones in the curved zone are foreshortened", colsOk.bad.length === 0 && colsOk.ok >= 24 && ruler.some((r) => r[2] < zw - 5) && ruler.some((r) => Math.abs(r[2] - zw) < 1e-6), JSON.stringify(colsOk));
  const zones = band(true).filter((r) => r[1] === 0 && r[3] === 54);
  check("hour band (zones): the cells at the two ends are narrower than the flat ones, and none runs past the picture", zones.some((r) => r[0] < 133 + roll && r[2] < zw - 5) && zones.some((r) => r[0] + r[2] > 133 + 1653 - roll && r[2] < zw - 5) && zones.every((r) => r[0] + r[2] <= 133 + 1653 + 5 + 1e-6 && r[0] >= 133 - 5 - 1e-6), JSON.stringify(zones.slice(0, 3)));
  const stdBand = band(false, "standard").filter((r) => r[1] === 0 && r[3] < 40 && r[0] > 0);
  check("hour band: in standard mode the columns are the plain ruler (all one width)", stdBand.length > 20 && stdBand.every((r) => Math.abs(r[2] - zw) < 1e-6), JSON.stringify(stdBand.slice(0, 3)));
  // ---- the frozen declination: only the day/night line's shape and the sun marker use it
  h.run(`S.displayMode = "mechanical"; S.nightMode = "off"; SITE = { timezone: "Europe/London" }; now = () => new Date("2026-10-12T22:30:00Z");   // 23:30 BST on October 12, nearly a day after the noon the line is cut for
         texBase = {}; texLights = {}; view.classic = true; layout.mech = { g: mechBox(1920, 1080) }; layout.dpr = 1; layout.mapW = 1653; layout.mapX = 133; layout.vw = 1920; layout.vh = 1080;
         globalThis.CALLS = {}; for (const f of ["drawGL", "drawSky", "nightDim"]) globalThis["_o" + f] = globalThis[f];
         drawGL = (t, sun) => { CALLS.gl = sun; }; drawSky = (c, t, sun) => { CALLS.sky = sun; }; nightDim = (sun) => { CALLS.dim = sun; };
         drawHeader = drawWell = drawFilm = drawLayerVectors = drawCallsign = drawRollers = drawDeck = drawClocks = () => {}; computeView = () => {};
         draw()`);
  const J = (code) => JSON.parse(h.run(`JSON.stringify(${code})`));
  const truth = J('sunPosition(now())'), frozen = J('mechDecl(now())'), calls = J("CALLS");
  check("frozen declination: the test moment is one where the frozen and true values differ by more than 0.05 degree", Math.abs(truth.lat - frozen) * 180 / Math.PI > 0.05, [truth.lat, frozen].join());
  check("frozen declination: the day/night line (drawGL) and the sun marker (drawSky) get the frozen latitude and the true longitude", Math.abs(calls.gl.lat - frozen) < 1e-12 && Math.abs(calls.sky.lat - frozen) < 1e-12 && calls.gl.lon === truth.lon && calls.sky.lon === truth.lon, JSON.stringify(calls));
  check("frozen declination: night-mode dimming is computed from the true sun", calls.dim.lat === truth.lat && calls.dim.lon === truth.lon, JSON.stringify(calls.dim));
  h.run("S.displayMode = 'standard'; CALLS = {}; draw()");
  check("frozen declination: standard mode hands the true sun to all three", J("CALLS.gl.lat") === truth.lat && J("CALLS.sky.lat") === truth.lat && J("CALLS.dim.lat") === truth.lat);
  // ---- credits: the pinprick data (Natural Earth populated places) is credited on screen while the mode is on
  h.run("SETS = { sets: { a: { modes: { b: { credit: 'map credit' } } } }, default: { set: 'a', mode: 'b' }, zooms: [] }; S.set = 'a'; S.mode = 'b'; activeLayers = () => []; pinsOn = true; S.displayMode = 'standard'");
  check("credits: standard mode does not mention the places data", !J("creditParts()").join(" · ").includes("populated places"));
  h.run("S.displayMode = 'mechanical'");
  check("credits: mechanical mode credits Natural Earth populated places", J("creditParts()").join(" · ").includes("Natural Earth populated places"), J("creditParts()").join(" | "));
  h.run("pinsOn = false");
  check("credits: ... but only when the pinpricks are really what is drawn (places file loaded)", !J("creditParts()").join(" · ").includes("populated places"));
  const notice = fs.readFileSync(path.join(__dirname, "..", "NOTICE.md"), "utf8");
  check("NOTICE.md lists Natural Earth populated places for the Mechanical-mode city lights", /populated places/i.test(notice) && /Mechanical/i.test(notice) && /places\.json/.test(notice));
  check("nothing of the mode leaks into the standard layout (header is the band, no mech box)", h.run("document.documentElement = { style: { setProperty() {} } }; S.displayMode = 'standard'; computeLayout(); layout.mech") === null);
}

(async () => {
  await testMechanical();
  await testPresetsAndRemovedBundles();
  await testClockAndDateLine();
  await testMechanicalMode();
  testIssSwap();
  await testLegacyIds();
  await testSave();
  await testZero();
  await testOverlay();
  await testClamp();
  testOpenDataStyles();
  await testReload();
  await testManualTime();
  console.log(bad ? `FAIL (${bad} checks)` : "PASS");
  process.exit(bad ? 1 : 0);
})().catch((e) => { console.log("FAIL (test crashed): " + e.stack); process.exit(1); });
