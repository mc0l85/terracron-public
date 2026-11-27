// Settings page: every setting for one display, laid out for a desktop
// browser (section sidebar, search, text boxes next to every slider) and still
// usable on a phone. Display settings are PUT to /api/settings/<display> and the
// display applies them within a second; site settings (home, callsign, time
// zone, notifications), profiles and custom pins are edited here too. The
// on-screen menu (menu.js) is only the short remote-control list.
"use strict";

const DISPLAY_RE = /^[a-z0-9-]{1,32}$/;
const params = new URLSearchParams(location.search);
let DISPLAY = (params.get("display") || "main").toLowerCase().replace(/[^a-z0-9-]/g, "").slice(0, 32) || "main";
let S = null, SITE = {}, PRESETS = {}, SETS = null, MAN = null, DISPLAYS = [];

// REV: each stored document's revision (its ETag) as this page last read or wrote it. A PUT sends it
// back as If-Match, so a tab left open cannot write over a newer change: the server answers 409 with
// what it holds now, the page shows that instead and says the change was not applied.
const REV = {};
const CHANGED_ELSEWHERE = "Not applied: the display was changed elsewhere (another tab or the display itself) — your change was not applied; now showing the current settings";
// The write token (only when the server has TERRACRON_WRITE_TOKEN set): asked for once when a write
// answers 401, kept in this origin's localStorage, sent as "Authorization: Bearer" on writes only;
// the next 401 clears it and asks again. Never put in a URL: a #t=<token> link (the display's QR)
// is read once, stored, and taken off the address bar.
const TOKEN_KEY = "terracron.writeToken";
function tokenGet() { try { return localStorage.getItem(TOKEN_KEY); } catch (e) { return null; } }
function tokenSet(t) { try { if (t) localStorage.setItem(TOKEN_KEY, t); else localStorage.removeItem(TOKEN_KEY); } catch (e) { /* no storage */ } }
function tokenFromHash() {
  const m = /^#t=([^&]*)$/.exec(location.hash || "");
  if (!m) return;
  try { tokenSet(decodeURIComponent(m[1])); } catch (e) { /* bad %-escape: ignore it */ }
  try { history.replaceState(null, "", location.pathname + location.search); } catch (e) { location.hash = ""; }
}
tokenFromHash();                                   // at once: before load() reads the hash for a #section, and before any write
let tokenAsk = null;                               // one prompt at a time, however many writes got a 401
function askToken() {
  if (tokenAsk) return tokenAsk;
  tokenAsk = new Promise((done) => {
    const inp = el("input", { type: "password", autocomplete: "current-password", placeholder: "write token", "aria-label": "Write token" });
    const close = (v) => { box.remove(); tokenAsk = null; done(v); };
    const form = el("form", { onsubmit: (e) => { e.preventDefault(); close(inp.value.trim() || null); } },
      el("p", null, "This TerraCron server needs its write token to save changes (TERRACRON_WRITE_TOKEN). It is kept in this browser."),
      inp, el("button", { type: "submit" }, "Save"), el("button", { type: "button", onclick: () => close(null) }, "Cancel"));
    const box = el("div", { id: "tokenbox", role: "dialog", "aria-modal": "true" }, form);
    document.body.append(box);
    inp.focus();
  });
  return tokenAsk;
}
// Writes go out one at a time per path: a save made while an earlier PUT of the same document is on
// its way waits for that reply, then sends the document as it is THEN (body may be a function, read at
// send time) with the revision the reply brought. Without this, two quick saves carry the same
// If-Match and the second gets a 409 the page caused itself.
const WRITING = {};                                // path -> the last queued write (a promise)
function api(path, method = "GET", body) {
  if (method === "GET") return apiSend(path, method, body);
  const run = (WRITING[path] || Promise.resolve()).catch(() => {}).then(() => apiSend(path, method, body));
  WRITING[path] = run;
  const done = () => { if (WRITING[path] === run) delete WRITING[path]; };
  run.then(done, done);
  return run;
}
// SBASE: this display's settings as the server last held them (merged with DEFAULTS, as JSON). On a 409
// for them (the display itself saved meanwhile: profile rotation does every N minutes), the keys this
// page changed since SBASE are put on top of the server's document and sent once more; a second 409
// stops and shows the message. Site and presets are whole-document edits (a profile rename or delete
// is not a set of keys to merge): their 409 is shown at once.
// A key both sides changed is never overwritten: the rebase is refused and the 409 is shown. For the
// plain-object keys in MERGE_KEYS the same rule applies one level down (per layer id, per style...), so a
// stale tab sends only the entries it changed. Arrays (customPins) and other keys are compared whole.
let SBASE = null;
const MERGE_KEYS = new Set(["layers", "layerSets", "styles", "baseParts"]);
function rebaseSettings(doc) {
  if (!SBASE) return false;
  const base = JSON.parse(SBASE), srv = mergeSettings(DEFAULTS, canonSettings(doc)), out = JSON.parse(JSON.stringify(srv));
  const same = (a, b) => JSON.stringify(a) === JSON.stringify(b), cp = (v) => (v === undefined ? v : JSON.parse(JSON.stringify(v)));
  const obj = (v) => v !== null && typeof v === "object" && !Array.isArray(v);
  let mine = 0;
  for (const k of Object.keys(S)) {
    if (same(S[k], base[k])) continue;                 // this tab did not change it
    mine++;
    if (same(srv[k], base[k])) { out[k] = cp(S[k]); continue; }   // only this tab changed it
    if (!MERGE_KEYS.has(k) || !obj(S[k]) || !obj(base[k]) || !obj(srv[k])) return false;   // both changed it
    for (const e of new Set([...Object.keys(S[k]), ...Object.keys(base[k])])) {
      if (same(S[k][e], base[k][e])) continue;
      if (!same(srv[k][e], base[k][e])) return false;  // both changed this entry
      if (S[k][e] === undefined) delete out[k][e]; else out[k][e] = cp(S[k][e]);
    }
  }
  if (!mine) return false;
  S = out;
  render();
  return true;
}
async function apiSend(path, method, body, retried) {
  if (typeof body === "function") body = body();
  const headers = body ? { "Content-Type": "application/json" } : {};
  if (method !== "GET" && REV[path]) headers["If-Match"] = REV[path];
  const tok = method !== "GET" && tokenGet();
  if (tok) headers.Authorization = "Bearer " + tok;
  const r = await fetch(path, { method, cache: "no-cache", headers, body: body ? JSON.stringify(body) : undefined });
  if (r.status === 401 && method !== "GET") {      // wrong or no token: forget it, ask, and send again once it is typed
    tokenSet(null);
    const t = await askToken();
    if (!t) throw new Error(`${method} ${path}: HTTP 401 — this server needs its write token to save`);
    tokenSet(t);
    return apiSend(path, method, body);             // not api(): this write already holds the path's turn
  }
  const tag = r.headers && r.headers.get("ETag");
  if (tag && path.startsWith("api/")) REV[path] = tag;
  if (r.status === 409 && method !== "GET") {
    let cur = null; try { cur = await r.json(); } catch (e) { /* not JSON */ }
    if (cur && typeof cur.rev === "string") REV[path] = '"' + cur.rev + '"';
    const own = path === "api/settings/" + DISPLAY;
    if (own && !retried && cur && cur.doc && typeof cur.doc === "object" && rebaseSettings(cur.doc)) {
      SBASE = JSON.stringify(mergeSettings(DEFAULTS, canonSettings(cur.doc)));
      return apiSend(path, method, () => S, true);   // once: the user's keys on top of the server's document
    }
    if (cur && cur.doc && typeof cur.doc === "object") adoptServer(path, cur.doc);
    const e = new Error(CHANGED_ELSEWHERE); e.conflict = true;
    throw e;
  }
  if (!r.ok) {
    let why = ""; try { why = (await r.json()).error || ""; } catch (e) { /* not JSON */ }
    throw new Error(`${method} ${path}: HTTP ${r.status}${why ? " — " + why : ""}`);
  }
  const out = r.status === 204 ? null : await r.json();
  if (path === "api/settings/" + DISPLAY && out && typeof out === "object") SBASE = JSON.stringify(mergeSettings(DEFAULTS, canonSettings(out)));
  return out;
}
// A 409's document replaces this page's copy of it (S, SITE or PRESETS) and the page re-renders.
function adoptServer(path, doc) {
  if (path === "api/site") SITE = doc;
  else if (path === "api/presets") PRESETS = canonPresets(doc) || {};
  else if (path === "api/settings/" + DISPLAY) { S = mergeSettings(DEFAULTS, canonSettings(doc)); SBASE = JSON.stringify(S); }
  else return;
  render();
}
// The state pill in the header (a toast on a phone): what just happened, with the
// display's name; a failed save carries a Retry button.
let quietTimer = null;
function status(msg, kind, retry) {
  const s = $("status"), bad = kind === true || kind === "bad";
  s.className = bad ? "bad" : kind || "";
  s.textContent = msg;
  s.title = msg;
  if (retry) s.append(el("button", { onclick: retry }, "Retry"));
  clearTimeout(quietTimer);                        // on a phone the pill is a toast: it steps aside, failures stay
  if (!bad) quietTimer = setTimeout(() => s.classList.add("quiet"), 4000);
}
// A destructive tap is done at once and saved; the pill offers Undo for 5 s instead of asking first.
function undoable(msg, undo) {
  status(msg + " · ", "ok");
  const s = $("status"), b = el("button", { onclick: () => { clearTimeout(quietTimer); s.textContent = ""; undo(); } }, "Undo");
  s.append(b);
  clearTimeout(quietTimer);
  quietTimer = setTimeout(() => { b.remove(); s.classList.add("quiet"); }, 5000);
}

let saveTimer = null;
function save() {
  clearTimeout(saveTimer);
  status(`Saving “${DISPLAY}”…`);
  saveTimer = setTimeout(putSettings, 250);
}
async function putSettings() {
  try { await api("api/settings/" + DISPLAY, "PUT", () => S); status(`✓ Saved · “${DISPLAY}” updates within a second`, "ok"); }
  catch (e) { if (e.conflict) status(e.message, "bad"); else status(`Save failed · “${DISPLAY}”: ${e.message}`, "bad", putSettings); }
}
async function saveSite() {
  try { await api("api/site", "PUT", () => SITE); status("✓ Site settings saved (every display)", "ok"); }
  catch (e) { if (e.conflict) status(e.message, "bad"); else status("Site settings not saved: " + e.message, "bad", saveSite); }
}

function el(tag, attrs, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (k.startsWith("on")) e.addEventListener(k.slice(2), v); else if (k === "class") e.className = v; else e.setAttribute(k, v);
  }
  for (const k of kids) if (k !== null && k !== undefined && k !== false) e.append(k);
  return e;
}
function sw(on, onclick) { return el("button", { class: "switch" + (on ? " on" : ""), "aria-pressed": String(!!on), onclick }); }
function isStale(l) {
  const st = l.status || {};
  if (l.kind === "client" || !st.data_time) return false;
  const age = Date.now() / 1000 - st.data_time;
  // an erroring fetch counts once it has cost an update (cadence + latency); one failed poll is not a warning
  return age > (l.budget || 2 * l.cadence + (l.latency || 0)) || (st.fresh === "error" && age > l.cadence + (l.latency || 0));
}

// colour picker + hex box + reset; `set(hex, final)` receives "#rrggbb" only, or
// null for an `optional` colour the user cleared (the drawing then uses its own)
const HEX_RE = /^#[0-9a-f]{6}$/i;
function colorCtl(value, def, label, set, opts = {}) {
  const has = HEX_RE.test(value || "");
  const v = has ? value.toLowerCase() : def;
  const hex = el("input", { type: "text", class: "num", value: v || "", maxlength: 7, placeholder: opts.optional ? "auto" : "", "aria-label": label + " (hex)" });
  const pick = el("input", { type: "color", value: v || "#ffffff", "aria-label": label });
  const apply = (x, final) => {
    x = (x || "").trim();
    if (!x && opts.optional) { hex.value = ""; set(null, final); return; }
    if (!x.startsWith("#")) x = "#" + x;
    if (!HEX_RE.test(x)) { hex.value = v ? pick.value : ""; return; }
    x = x.toLowerCase(); pick.value = x; hex.value = x; set(x, final);
  };
  pick.addEventListener("input", () => apply(pick.value, false));
  pick.addEventListener("change", () => apply(pick.value, true));
  hex.addEventListener("change", () => apply(hex.value, true));
  return el("span", { class: "ctl" }, pick, hex,
    opts.noDefault ? null : el("button", { onclick: () => apply(def, true) }, "Default"),
    opts.optional && has ? el("button", { onclick: () => apply("", true), title: "use the layer's own colours" }, "Clear") : null);
}

// slider + number box + unit for every numeric setting. fmt(v) is the full reading
// ("45 min", used as is by the on-screen menu); beside the box only its unit shows.
// noBox: slider + reading only (layer opacity in steps of 10).
function numRange(v, it, set, opts = {}) {
  const unit = (x) => {
    const t = it.fmt(x), n = String(x);
    return opts.noBox || !t.startsWith(n) ? t : t.slice(n.length).trim();
  };
  const out = it.fmt ? el("span", { class: "unit" }, unit(v)) : null;
  const num = opts.noBox ? null : el("input", { type: "number", class: "num", min: it.min, max: it.max, step: "any", value: v, "aria-label": it.label });
  const r = el("input", { type: "range", min: it.min, max: it.max, step: it.step, value: v, "aria-label": it.label });
  const apply = (x, final) => {
    x = +x; if (!isFinite(x)) return;
    x = clamp(x, it.min, it.max);
    r.value = x; if (num) num.value = x; if (out) out.textContent = unit(x);
    set(x); save();
    if (final) render();
  };
  r.addEventListener("input", () => apply(r.value, false));
  r.addEventListener("change", () => apply(r.value, true));
  if (num) num.addEventListener("change", () => apply(num.value, true));
  return el("span", { class: "ctl" }, r, num, out);
}

function control(it) {
  const redraw = () => { save(); render(); };
  switch (it.type) {
    case "toggle": return sw(S[it.key], () => { S[it.key] = !S[it.key]; redraw(); });
    case "choice": {
      const sel = el("select", { "aria-label": it.label, onchange: (e) => { S[it.key] = e.target.value; if (it.key === "set") S.mode = Object.keys(SETS.sets[S.set].modes)[0]; redraw(); } });
      for (const [v, label] of it.options) { const o = el("option", { value: v }, label); if (v === S[it.key]) o.selected = true; sel.append(o); }
      return sel;
    }
    case "range": return numRange(S[it.key], it, (v) => { S[it.key] = v; });
    case "text": {
      const attrs = it.key === "manualTime"
        ? { type: "datetime-local", value: S[it.key] || "" }
        : { type: "text", value: S[it.key] || "", placeholder: it.placeholder || "" };
      return el("input", { ...attrs, "aria-label": it.label, onchange: (e) => { S[it.key] = e.target.value.trim(); redraw(); } });
    }
    case "action": return el("button", { onclick: it.run, class: it.danger ? "danger" : "" }, it.button || "Go");
    case "color": return colorCtl(S[it.key], DEFAULTS[it.key] || "#ffffff", it.label, (x, final) => { S[it.key] = x; save(); if (final) render(); });
    case "layer": {      // off: the switch and "off"; on: switch + opacity slider
      const on = opacityOf(it.id) > 0;
      const s = sw(on, () => { if (on) delete S.layers[it.id]; else S.layers[it.id] = it.def; redraw(); });
      if (!on) return el("span", { class: "ctl" }, s, el("span", { class: "unit" }, "off"));
      const ctl = numRange(opacityOf(it.id), { label: it.label, min: 0, max: 100, step: 10, fmt: (v) => (v ? v + "%" : "off") },
        (v) => { if (v) S.layers[it.id] = v; else delete S.layers[it.id]; }, { noBox: true });
      ctl.prepend(s);
      return ctl;
    }
    case "combo": {
      const on = it.members.every((m) => opacityOf(m) > 0);
      return sw(on, () => { for (const m of it.members) { if (on) delete S.layers[m]; else S.layers[m] = layerDefault(m); } redraw(); });
    }
    case "set": {
      const sel = el("select", { "aria-label": it.label, onchange: (e) => { S.layerSets[it.id] = e.target.value; redraw(); } });
      const cur = S.layerSets[it.id] || it.options[0][0];
      for (const [v, label] of it.options) { const o = el("option", { value: v }, label); if (v === cur) o.selected = true; sel.append(o); }
      return sel;
    }
    case "setmany": {
      const cur = S.layerSets[it.id];
      const on = !Array.isArray(cur) || cur.includes(it.name);
      return sw(on, () => {
        const all = Object.keys(MAN.layers[it.id].sets);
        let c = Array.isArray(cur) ? cur : all.slice();
        c = on ? c.filter((n) => n !== it.name) : [...c, it.name];
        S.layerSets[it.id] = c; redraw();
      });
    }
    case "band": return sw((S.hamBands || {})[it.band] !== false, () => { S.hamBands = S.hamBands || {}; S.hamBands[it.band] = S.hamBands[it.band] === false; redraw(); });
    case "sat": return sw((S.sats[it.sat] || {})[it.field], () => { S.sats[it.sat][it.field] = !S.sats[it.sat][it.field]; redraw(); });
    case "satrange": return numRange((S.sats[it.sat] || {})[it.field] || 0, it, (v) => { S.sats[it.sat][it.field] = v; });
  }
  return null;
}

// A dependency hint names, in words, the setting that makes this row do nothing;
// these patterns find that setting's row so the hint can jump there.
const NEED_LINKS = [
  [/Callsign on map/, "callsign"], [/set your callsign/, "site.callsign"], [/Moon terminator/, "moon"], [/set Home|until Home is set/, "site.home"],
  [/Cycle maps/, "autocycle"], [/Map motion: Fixed map/, "scroll"], [/Center on home/, "centerHome"], [/turn on Night mode/, "nightMode"],
  [/turn on Show UTC/, "utc"], [/only with Clock/, "timeMode"], [/ISS camera streams/, "layer." + LID.issCameras], [/a ham layer|FT8, WSPR or DX/, "layer." + LID.ft8],
  [/add a pin/, "site.addpin"], [/Weather alerts/, "layer." + LID.nwsAlerts], [/Earthquake alerts/, "layer." + LID.quakeAlerts], [/Lightning alerts/, "layer." + LID.lightningAlerts],
  [/the ISS layer/, "sat.iss"], [/the HST/, "sat.hst"], [/the CSS/, "sat.css"], [/AMSAT/, "sat.fm"],
];
function needTarget(text) { const m = NEED_LINKS.find(([re]) => re.test(text)); return m ? m[1] : null; }
function jumpTo(key) {
  const r = document.querySelector(`.row[data-key="${CSS.escape(key)}"]`);
  if (!r) return;
  if ($("search").value) { $("search").value = ""; applyFilter(); }
  const d = r.closest("details"); if (d && !d.open) d.open = true;
  r.scrollIntoView({ block: "center", behavior: "smooth" });
  r.classList.remove("flash"); void r.offsetWidth; r.classList.add("flash");
  const f = r.querySelector("button, input, select"); if (f) f.focus({ preventScroll: true });
}
let rowSeq = 0;
function row(label, ctl, opts = {}) {
  const needKey = opts.subClass === "need" ? (opts.needKey || needTarget(opts.sub || "")) : null;
  const hint = opts.sub ? el("span", { class: "sub" + (opts.subClass ? " " + opts.subClass : "") + (needKey ? " link" : "") }, opts.sub) : null;
  if (needKey) hint.addEventListener("click", (e) => { e.preventDefault(); e.stopPropagation(); jumpTo(needKey); });
  const lab = el("label", null, label, hint);
  // a lone switch / select / box: the whole label toggles or focuses it
  if (ctl && ctl.matches && ctl.matches("button.switch, select, input")) { ctl.id = ctl.id || "c" + (++rowSeq); lab.htmlFor = ctl.id; }
  const key = opts.key || "label." + label.toLowerCase().replace(/[^a-z0-9]+/g, "-");
  const r = el("div", { class: "row" + (opts.need ? " need" : "") + (opts.wide ? " wide" : "") + (opts.cls ? " " + opts.cls : ""),
    "data-label": [opts.search || label, opts.sub || ""].join(" ").toLowerCase(), "data-key": key }, lab, ctl);
  return r;
}
function schemaKey(it) {
  if (it.key) return it.key;
  if (it.type === "layer") return "layer." + it.id;
  if (it.type === "set") return "set." + it.id;
  if (it.type === "setmany") return "set." + it.id + "." + it.name;
  if (it.type === "band") return "band." + it.band;
  return null;
}
function schemaRow(it) {
  const c = control(it);
  if (!c) return null;
  let sub = it.need || null, subClass = it.need ? "need" : "";
  if (it.type === "layer" && MAN && MAN.layers[it.id]) {
    const l = MAN.layers[it.id];
    if (!sub && isStale(l)) { sub = "data is stale — see Layer status"; subClass = "stale"; }
    else if (!sub && l.credit) sub = l.credit;
  }
  return row(it.label.trim(), c, { sub, subClass, need: !!it.need, key: schemaKey(it) || undefined });
}

// ---------- hand-built rows: site settings (shared by every display) ----------
const SHARED = "shared by every display";
function homeRows() {
  const out = [];
  const home = SITE.home || {};
  const results = el("div", { class: "results" });
  const q = el("input", { type: "text", id: "homeq", placeholder: "City, ZIP or “Greenwich, England”", "aria-label": "Search for home" });
  const find = async () => {
    results.innerHTML = "";
    if (!q.value.trim()) return;
    try {
      const r = await api("api/geocode?q=" + encodeURIComponent(q.value.trim()));
      for (const g of r.results || []) {
        const label = [g.name, g.admin1, g.country].filter(Boolean).join(", ");
        results.append(el("button", { onclick: () => { SITE.home = { lat: g.lat, lon: g.lon, name: g.name }; if (g.timezone) SITE.timezone = g.timezone; saveSite(); render(); } },
          label + ` (${(+g.lat).toFixed(2)}, ${(+g.lon).toFixed(2)})`));
      }
      if (!results.children.length) results.append(el("span", { class: "sub" }, "No match"));
    } catch (e) { status(e.message, true); }
  };
  q.addEventListener("keydown", (e) => { if (e.key === "Enter") find(); });
  out.push(row("Home location", el("span", { class: "ctl" }, q, el("button", { onclick: find }, "Find")), {
    sub: home.name ? `${home.name} (${(+home.lat).toFixed(3)}, ${(+home.lon).toFixed(3)}) · ${SHARED}` : "not set — used by the home marker, centre on home, night mode and alerts",
    search: "home location city zip", wide: true, key: "site.home" }));
  out.push(el("div", { class: "row wide", "data-label": "home location city zip" }, results));
  if (SITE.home && isFinite(SITE.home.lat)) {
    out.push(row("Home pin label", el("input", { type: "text", value: SITE.home.name || "", maxlength: 100, placeholder: "Home", "aria-label": "Home pin label",
      onchange: (e) => { SITE.home.name = e.target.value.trim(); saveSite(); render(); } }), { sub: SHARED }));
    out.push(row("Home pin colour", colorCtl(SITE.home.color, "#ffcc55", "Home pin colour", (x, final) => { SITE.home.color = x; if (final) { saveSite(); render(); } }), { sub: SHARED }));
  }
  return out;
}
function tzRow() {
  const tz = el("select", { "aria-label": "Time zone", onchange: (e) => { SITE.timezone = e.target.value; saveSite(); } });
  const here = Intl.DateTimeFormat().resolvedOptions().timeZone;
  const zones = Intl.supportedValuesOf ? Intl.supportedValuesOf("timeZone") : [here];
  // "" = follow the browser's own zone; opening this page must not turn that into the phone's zone
  const own = el("option", { value: "" }, `The browser's own zone (${here})`); if (!SITE.timezone) own.selected = true; tz.append(own);
  for (const z of zones) { const o = el("option", { value: z }, z); if (z === SITE.timezone) o.selected = true; tz.append(o); }
  return row("Time zone", tz, { sub: "the local clock and the time band · " + SHARED, key: "site.timezone" });
}
function callsignRow() {
  const call = el("input", { type: "text", value: SITE.callsign || "", placeholder: "your callsign", "aria-label": "Callsign",
    onchange: (e) => { SITE.callsign = e.target.value.trim().toUpperCase(); saveSite(); render(); } });
  return row("Your callsign", call, { sub: "on the map, and the DX cluster / RBN login · " + SHARED, key: "site.callsign" });
}
// The address phones use for this box: the on-screen menu's link and QR code. Checked here as the server
// checks it, so a typo is refused at once instead of blocking every later site save.
const PUBLIC_URL_RE = /^https?:\/\/[^\s/?#@]+(\/[^\s?#]*)?$/i;
function publicUrlRow() {
  const inp = el("input", { type: "text", inputmode: "url", value: SITE.publicUrl || "", maxlength: 200, placeholder: "http://clock.local/",
    "aria-label": "Public URL", onchange: (e) => {
      const v = e.target.value.trim();
      if (v && (v.length > 200 || !PUBLIC_URL_RE.test(v))) {
        status("Public URL must be an http:// or https:// address like http://clock.local/ (no user:password, ? or #)", true);
        e.target.value = SITE.publicUrl || ""; return;
      }
      SITE.publicUrl = v; saveSite(); render();
    } });
  return row("Public URL", inp, { sub: "the address phones use for this box: the on-screen menu's link and QR code"
    + (SITE.lanUrl ? ` · empty = ${SITE.lanUrl}` : "") + " · " + SHARED, search: "public url qr phone address link", key: "site.publicUrl" });
}
// Alerts: a layer turns each kind on for this display (map areas and the check for
// banners); the banner switches, radius and magnitude are site settings.
function alertRows(L) {
  const n = SITE.notify || (SITE.notify = { radius_mi: 100, nws: true, quakes_min_mag: 4.5, lightning: false });
  const noHome = !(SITE.home && isFinite(SITE.home.lat)) ? "set Home in Home & pins" : null;
  const num = (key, lo, hi, step) => el("input", { type: "number", class: "num", min: lo, max: hi, step, value: n[key],
    onchange: (e) => { const v = +e.target.value; if (isFinite(v)) { n[key] = clamp(v, lo, hi); e.target.value = n[key]; saveSite(); } } });
  const opt = (need) => ({ sub: need || SHARED, subClass: need ? "need" : "", need: !!need });
  const layerNeed = (id, name) => noHome || (opacityOf(id) > 0 ? null : "turn on " + name);
  return [
    row("Alert radius", el("span", { class: "ctl" }, num("radius_mi", 0, 12500, 5), el("span", { class: "unit" }, "mi")), opt(noHome)),
    ...L(LID.nwsAlerts, "Weather alerts (NWS)"),
    row("Weather alert banner near home", sw(n.nws !== false, () => { n.nws = n.nws === false; saveSite(); render(); }), opt(layerNeed(LID.nwsAlerts, "Weather alerts (NWS)"))),
    ...L(LID.quakeAlerts, "Earthquake alerts"),
    row("Earthquake banner from magnitude", num("quakes_min_mag", 0, 10, 0.1), opt(layerNeed(LID.quakeAlerts, "Earthquake alerts"))),
    ...L(LID.lightningAlerts, "Lightning alerts"),
    row("Lightning banner near home", sw(n.lightning === true, () => { n.lightning = n.lightning !== true; saveSite(); render(); }), opt(layerNeed(LID.lightningAlerts, "Lightning alerts"))),
  ];
}
// Profiles (the presets): the layers on, with their opacity and chosen sets, under a name. They are shared
// by every display (PUT api/presets). These helpers return the new presets object and leave the old
// one alone; a name that cannot be used throws an Error saying why.
const PRESET_NAME_MAX = 40;
function presetName(presets, raw, except) {
  const n = String(raw == null ? "" : raw).trim();
  if (!n) throw new Error("Give the profile a name");
  if (n.length > PRESET_NAME_MAX) throw new Error(`A profile name is at most ${PRESET_NAME_MAX} characters`);
  if (/[\u0000-\u001f]/.test(n)) throw new Error("A profile name has no control characters");
  if (n !== except && Object.prototype.hasOwnProperty.call(presets, n)) throw new Error(`There is already a profile “${n}”`);
  return n;
}
function presetSaved(presets, raw, S) {                  // the current layers under a name (an existing name is overwritten)
  const n = presetName(presets, raw, String(raw == null ? "" : raw).trim());
  return Object.assign({}, presets, { [n]: { layers: clone(S.layers || {}), sets: clone(S.layerSets || {}) } });
}
function presetRenamed(presets, from, raw) {            // same preset, new name, same place in the list
  if (!Object.prototype.hasOwnProperty.call(presets, from)) throw new Error(`There is no profile “${from}”`);
  const to = presetName(presets, raw, from), out = {};
  for (const [k, v] of Object.entries(presets)) out[k === from ? to : k] = v;
  return out;
}
function presetDeleted(presets, name) {
  const out = Object.assign({}, presets);
  delete out[name];
  return out;
}
async function putPresets(next, done) {                  // the server copy first; PRESETS changes only once it is stored
  try { await api("api/presets", "PUT", next); PRESETS = next; status(done); return true; } catch (e) { status(e.message, true); return false; }
  finally { render(); }
}
async function deleteProfile(name) {
  if (S.profile === name) return status(`“${name}” is in use on this display — use another profile first`, true);
  if (!confirm(`Delete the profile “${name}” for every display?`)) return;
  const before = PRESETS, p = before[name];
  if (!await putPresets(presetDeleted(before, name), `Deleted “${name}”`)) return;
  undoable(`Removed profile “${name}”`, () => {
    // back in its old place; profiles added or changed since keep their current form
    const next = {};
    for (const k of Object.keys(before)) if (k === name) next[k] = p; else if (k in PRESETS) next[k] = PRESETS[k];
    for (const k of Object.keys(PRESETS)) if (!(k in next)) next[k] = PRESETS[k];
    return putPresets(next, `Restored profile “${name}”`);
  });
}
function profileRows(rotateRow) {
  const out = [];
  for (const [name, p] of Object.entries(PRESETS)) {
    const active = S.profile === name;
    out.push(row(name, el("span", { class: "ctl" },
      active ? el("span", { class: "inuse" }, "In use")
        : el("button", { onclick: () => { S.profile = name; S.layers = clone(p.layers || {}); if (p.sets) S.layerSets = clone(p.sets); save(); render(); } }, "Use"),
      el("button", { onclick: async () => {
        const to = prompt(`Rename the profile “${name}” to:`, name);
        if (to === null || to.trim() === name) return;
        let next;
        try { next = presetRenamed(PRESETS, name, to); } catch (e) { return status(e.message, true); }
        const t = to.trim();
        await putPresets(next, `Renamed “${name}” to “${t}”`);
        if (PRESETS === next && S.profile === name) { S.profile = t; save(); render(); }
      } }, "Rename"),
      el("button", { class: "danger", onclick: () => deleteProfile(name) }, "Delete")), { sub: Object.keys(p.layers || {}).length + " layers", key: "profile." + name }));
  }
  const nm = el("input", { type: "text", placeholder: "new profile name", maxlength: PRESET_NAME_MAX, "aria-label": "New profile name" });
  out.push(row("Save the current layers as a profile", el("span", { class: "ctl" }, nm, el("button", { onclick: async () => {
    let next;
    try { next = presetSaved(PRESETS, nm.value, S); } catch (e) { return status(e.message, true); }
    await putPresets(next, `Saved profile “${nm.value.trim()}”`);
  } }, "Save")), { wide: true }));
  if (rotateRow) out.push(rotateRow);
  return out;
}
const PIN_COLOR = "#6ecbff";
function pinFields(p) {
  const label = el("input", { type: "text", value: p.label || "", placeholder: "label", maxlength: 60, "aria-label": "Pin label" });
  const lat = el("input", { type: "number", class: "num", step: "any", min: -85, max: 85, value: p.lat ?? "", placeholder: "lat", "aria-label": "Latitude" });
  const lon = el("input", { type: "number", class: "num", step: "any", min: -180, max: 180, value: p.lon ?? "", placeholder: "lon", "aria-label": "Longitude" });
  const color = el("input", { type: "color", value: HEX_RE.test(p.color || "") ? p.color : PIN_COLOR, "aria-label": "Pin colour" });
  const read = () => {
    const la = +lat.value, lo = +lon.value;
    if (!label.value.trim() || lat.value === "" || lon.value === "" || !isFinite(la) || !isFinite(lo) || Math.abs(la) > 85 || Math.abs(lo) > 180) {
      status("A pin needs a label, a latitude (−85…85) and a longitude (−180…180)", true); return null;
    }
    return { label: label.value.trim(), lat: la, lon: lo, color: color.value.toLowerCase() };
  };
  return { label, lat, lon, color, read };
}
function removePin(i) {
  const pin = S.customPins[i];
  S.customPins.splice(i, 1); save(); render();
  undoable(`Removed pin “${pin.label || i + 1}”`, () => {
    S.customPins = S.customPins || [];
    S.customPins.splice(Math.min(i, S.customPins.length), 0, pin); save(); render();
  });
}
function pinRows() {
  const out = [];
  (S.customPins || []).forEach((p, i) => {
    const f = pinFields(p);
    const commit = () => { const v = f.read(); if (v) { S.customPins[i] = v; save(); } };
    for (const x of [f.label, f.lat, f.lon, f.color]) x.addEventListener("change", commit);
    out.push(row("Pin " + (i + 1), el("span", { class: "ctl" }, f.label, f.lat, f.lon, f.color,
      el("button", { class: "danger", onclick: () => removePin(i) }, "Remove")), { wide: true, search: "pin " + (p.label || ""), key: "site.pin." + i }));
  });
  const f = pinFields({});
  out.push(row("Add a pin", el("span", { class: "ctl" }, f.label, f.lat, f.lon, f.color, el("button", { class: "primary", onclick: () => {
    const v = f.read(); if (!v) return;
    S.customPins = [...(S.customPins || []), v]; save(); render();
  } }, "Add")), { wide: true, sub: "decimal degrees; south and west are negative", key: "site.addpin" }));
  return out;
}

// ---------- lines & text: colours, widths, sizes, shadows (styles.js) ----------
// Only values that differ from the built-in look are stored, in S.styles[element].
function setStyle(id, prop, v) {
  S.styles = S.styles || {};
  const e = S.styles[id] || (S.styles[id] = {});
  if (v === null || v === undefined || v === styleDef(id).defs[prop]) delete e[prop]; else e[prop] = v;
  if (!Object.keys(e).length) delete S.styles[id];
}
function styleCtl(id, prop) {
  const d = styleDef(id), m = d.meta[prop], cur = sty(id, prop), label = d.name + " " + m.label;
  const done = (final) => { save(); if (final) render(); };
  switch (m.type) {
    case "color": return colorCtl(cur, d.defs[prop], label, (x, final) => { setStyle(id, prop, x); done(final); }, { noDefault: true, optional: !!m.optional });
    case "range": return numRange(cur, { label, min: m.min, max: m.max, step: m.step, fmt: () => m.unit }, (v) => setStyle(id, prop, v));
    case "toggle": return sw(cur, () => { setStyle(id, prop, !cur); done(true); });
    case "choice": {
      const sel = el("select", { "aria-label": label, onchange: (e) => { setStyle(id, prop, e.target.value); done(true); } });
      for (const [v, t] of m.options) { const o = el("option", { value: v }, t); if (v === cur) o.selected = true; sel.append(o); }
      return sel;
    }
  }
  return null;
}
function styleRow(id, title, need, props, needKey) {
  const d = styleDef(id);
  const custom = !!(S.styles && S.styles[id]);
  const chips = (props || d.props).map((p) => el("span", { class: "prop" }, el("span", { class: "plab" }, d.meta[p].label), styleCtl(id, p)));
  const reset = el("button", { onclick: () => { delete S.styles[id]; save(); render(); }, ...(custom ? {} : { disabled: "" }) }, "Default");
  const r = row(title, el("span", { class: "ctl styl" }, ...chips, reset), {
    wide: true, cls: "style", need: !!need, sub: need || (custom ? "changed" : null), subClass: need ? "need" : "", needKey, key: "style." + id,
    search: [d.name, title, ...(props || d.props).map((p) => d.meta[p].label)].join(" ") });
  r.dataset.style = id;
  return r;
}
// layers the map draws lines, markers or labels for (from the layer data), with
// the style settings that apply: lines for shapes, markers for points, text for both
function vectorLayers() {
  if (!MAN) return [];
  const out = [];
  for (const l of Object.values(MAN.layers)) {
    if (l.kind === "client" || l.kind === "live") continue;
    const parts = (l.sets ? Object.values(l.sets) : [l]).filter(Boolean);
    const shapes = parts.some((p) => p.shapes), points = parts.some((p) => p.points);
    if (!shapes && !points) continue;
    const props = [...(shapes ? ["widthScale", "lineColor"] : []), ...(points ? ["markerScale"] : []), "textScale", "labelColor"];
    out.push({ l, props });
  }
  return out.sort((a, b) => (opacityOf(b.l.id) > 0) - (opacityOf(a.l.id) > 0) || a.l.name.localeCompare(b.l.name));
}
// ---------- page: one card per thing on the map ----------
// A thing's behaviour and its look sit in one card; the look (colours, widths,
// sizes, shadows — styles.js) folds into a "Look" section at the foot of the card.
// Three layers are second switches for page settings (callsign,
// centre on home, moon terminator): the page shows one switch that reads either
// and turns both off.
const TWIN = { callsign: LID.callsignOnMap, centerHome: LID.centerOnHome, moon: LID.moonSubpoint };
const TWIN_LAYERS = new Set(Object.values(TWIN));
const PLACED_LAYERS = new Set([LID.lunarPhase, LID.nwsAlerts, LID.quakeAlerts, LID.lightningAlerts, LID.issOrbit, LID.hubbleOrbit, LID.cssOrbit, LID.amateurSatellites, LID.issCameras]);   // shown in a subject card
const SUBJECT_GROUPS = new Set(["Orbits", "Space & ham"]);              // layer groups folded into Satellites / Ham radio
const GROUP_LOOKS = { Weather: ["anim.lightning"], Wind: ["anim.wind"], Oceans: ["anim.currents"], Hazards: ["anim.ripples"] };
let OPEN_LOOKS = new Set();
try { OPEN_LOOKS = new Set(JSON.parse(localStorage.getItem("terracron.openLooks") || "[]")); } catch (e) { /* no storage: all closed */ }
function rememberLooks() { try { localStorage.setItem("terracron.openLooks", JSON.stringify([...OPEN_LOOKS])); } catch (e) { /* no storage */ } }

function twinRow(it) {
  const lid = TWIN[it.key], on = !!S[it.key] || opacityOf(lid) > 0;
  return row(it.label, sw(on, () => { if (on) { S[it.key] = false; delete S.layers[lid]; } else S[it.key] = true; save(); render(); }),
    { sub: it.need || null, subClass: it.need ? "need" : "", need: !!it.need, key: it.key });
}
// One row per satellite: its on/off switch (its orbit layer; the two AMSAT groups
// share layer amateur-satellites and are its sets), what to show, and how much track behind it.
function satOn(k) {
  const id = SAT_LAYER[k], sets = S.layerSets[id];
  return opacityOf(id) > 0 && (id !== LID.amateurSatellites || !Array.isArray(sets) || sets.includes(k));
}
function setSatOn(k, on) {
  const id = SAT_LAYER[k];
  if (id !== LID.amateurSatellites) { if (on) S.layers[id] = layerDefault(id); else delete S.layers[id]; return; }
  const all = Object.keys((MAN && MAN.layers[id] && MAN.layers[id].sets) || { fm: 1, linear: 1 });
  let sets = opacityOf(id) > 0 ? (Array.isArray(S.layerSets[id]) ? S.layerSets[id] : all) : [];
  sets = on ? [...new Set([...sets, k])] : sets.filter((n) => n !== k);
  S.layerSets[id] = sets;
  if (sets.length) S.layers[id] = S.layers[id] || layerDefault(id); else delete S.layers[id];
}
function satRow(k, name, f) {
  const s = S.sats[k] || (S.sats[k] = {}), on = satOn(k);
  const chip = (field, label) => el("label", { class: "chip" }, sw(s[field], () => { s[field] = !s[field]; save(); render(); }), label);
  return row(name, el("span", { class: "ctl" }, sw(on, () => { setSatOn(k, !on); save(); render(); }), el("span", { class: "sep" }),
    chip("name", "name"), chip("info", "height & speed"), chip("future", "path ahead"), chip("footprint", "footprint"),
    el("span", { class: "trail" }, el("span", { class: "plab" }, "track behind"), numRange(s.trail || 0, f.trail, (v) => { s.trail = v; }))),
    { wide: true, cls: "sat", need: !on, sub: on ? null : "off", key: "sat." + k,
      search: name + " satellite layer name height speed path ahead footprint track behind trail" });
}
// Satellite Look: one satellite at a time, with "copy this look to every satellite"
// (each keeps its own colour, marker size and shape).
let SAT_LOOK = "iss";
try { SAT_LOOK = localStorage.getItem("terracron.satLook") || "iss"; } catch (e) { /* no storage */ }
const SAT_PARTS = ["marker", "trail", "future", "footprint", "label"];
const COPY_SKIP = new Set(["color", "size", "shape"]);
function copySatLook(from) {
  for (const k of Object.keys(SAT_KEYS)) {
    if (k === from) continue;
    for (const part of SAT_PARTS) {
      const src = (S.styles || {})[`sat.${from}.${part}`] || {}, id = `sat.${k}.${part}`;
      const keep = Object.fromEntries(Object.entries((S.styles || {})[id] || {}).filter(([p]) => COPY_SKIP.has(p)));
      const next = { ...Object.fromEntries(Object.entries(src).filter(([p]) => !COPY_SKIP.has(p))), ...keep };
      S.styles = S.styles || {};
      if (Object.keys(next).length) S.styles[id] = next; else delete S.styles[id];
    }
  }
}
function satLookRows() {
  if (!SAT_KEYS[SAT_LOOK]) SAT_LOOK = "iss";
  const segs = el("span", { class: "segs", role: "tablist" }, ...Object.entries(SAT_KEYS).map(([k, n]) =>
    el("button", { class: k === SAT_LOOK ? "cur" : "", role: "tab", "aria-selected": String(k === SAT_LOOK),
      onclick: () => { SAT_LOOK = k; try { localStorage.setItem("terracron.satLook", k); } catch (e) { /* no storage */ } render(); } },
      el("span", { class: "dot", style: "background:" + sty(`sat.${k}.marker`, "color") }), n)));
  const copy = el("button", { class: "copy", onclick: () => {
    if (!confirm(`Copy the ${SAT_KEYS[SAT_LOOK]} look (line widths, styles, opacity, labels) to every satellite? Each keeps its own colour, marker size and shape.`)) return;
    copySatLook(SAT_LOOK); save(); render();
  } }, "Copy this look to every satellite…");
  const head = el("div", { class: "row wide satseg", "data-key": "satlook", "data-label": ("satellite look " + Object.values(SAT_KEYS).join(" ")).toLowerCase() },
    el("label", null, "Satellite"), segs, copy);
  return [head, ...SAT_PARTS.map((p) => styleRow(`sat.${SAT_LOOK}.${p}`, styleDef(`sat.${SAT_LOOK}.${p}`).name.split(" · ")[1]))];
}
// ham bands as one row of buttons, each with its band colour
function bandsRow(need) {
  const hb = S.hamBands || {};
  const chips = HAM_BANDS.map((b) => el("button", { class: "band" + (hb[b] !== false ? " on" : ""), "aria-pressed": String(hb[b] !== false),
    onclick: () => { S.hamBands = S.hamBands || {}; S.hamBands[b] = S.hamBands[b] === false; save(); render(); } },
    el("span", { class: "dot", style: "--c:" + sty("ham.bands", "b" + b) }), b));
  return row("Bands", el("span", { class: "ctl" }, ...chips), { wide: true, need: !!need, sub: need || "click a band to hide or show its spots",
    subClass: need ? "need" : "", search: "bands band " + HAM_BANDS.join(" "), key: "bands" });
}
// switches for the parts of a base map made of parts (open data maps)
function mapPartsRow() {
  const fx = SETS ? mapChoice(S, SETS) : { set: S.set, mode: S.mode };         // the map drawn
  const m = SETS && SETS.sets[fx.set] && SETS.sets[fx.set].modes[fx.mode];
  if (!m || !m.parts) return null;
  const key = fx.set + "/" + fx.mode;
  const off = (S.baseParts || {})[key] || {};
  const chips = m.parts.slice(1).map((p) => el("label", { class: "chip" }, sw(off[p.id] !== false, () => {
    S.baseParts = S.baseParts || {};
    const o = S.baseParts[key] = S.baseParts[key] || {};
    if (o[p.id] === false) delete o[p.id]; else o[p.id] = false;
    if (!Object.keys(o).length) delete S.baseParts[key];
    save(); render();
  }), p.label));
  return row("Map details", el("span", { class: "ctl" }, ...chips), { wide: true, cls: "stack", sub: "parts of this map; each can be turned off",
    search: "map details parts " + m.parts.map((p) => p.label).join(" "), key: "mapparts" });
}

function card(c) {
  const s = el("section", { class: "card", id: "sec-" + c.id }, el("h2", null, c.title, c.note ? el("small", null, c.note) : null));
  const box = el("div", { class: "rows" });
  for (const r of c.rows) box.append(r);
  s.append(box);
  if (c.look && c.look.length) {
    const ids = c.lookIds || [...new Set(c.look.map((r) => r.dataset.style).filter(Boolean))];
    const changed = ids.filter((id) => S.styles && S.styles[id]).length;
    const d = el("details", { class: "look", "data-look": c.id });
    d.open = OPEN_LOOKS.has(c.id);
    d.addEventListener("toggle", () => { if (d.dataset.searchOpen) return; if (d.open) OPEN_LOOKS.add(c.id); else OPEN_LOOKS.delete(c.id); rememberLooks(); });
    const restore = el("button", { onclick: (e) => {
      e.preventDefault();
      if (!confirm(`Restore the default look of ${c.title}?`)) return;
      for (const id of ids) if (S.styles) delete S.styles[id];
      save(); render();
    }, ...(changed ? {} : { disabled: "" }) }, "Restore look");
    d.append(el("summary", null, el("span", null, "Look"), el("small", null, "colours, line widths, sizes" + (changed ? ` · ${changed} changed` : "")),
      el("span", { class: "grow" }), restore));
    const lb = el("div", { class: "rows" });
    for (const r of c.look) lb.append(r);
    d.append(lb);
    s.append(d);
  }
  return s;
}
function slug(s) { return s.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, ""); }

// Every change re-renders the page from the schema (that keeps the dependency hints
// and twin switches right). It runs on the next task, after a Tab has moved focus,
// and puts the focus back on the same control of the same row.
let renderQueued = false;
function render() {
  if (renderQueued) return;
  renderQueued = true;
  setTimeout(() => { renderQueued = false; renderNow(); }, 0);
}
function focusMark() {
  const a = document.activeElement;
  if (!a || !$("main").contains(a)) return null;
  const r = a.closest("[data-key]");
  if (!r) return null;
  const f = [...r.querySelectorAll("input, select, button, textarea")];
  let sel = null;
  try { if (typeof a.selectionStart === "number") sel = [a.selectionStart, a.selectionEnd]; } catch (e) { /* no selection on this input type */ }
  return { key: r.dataset.key, idx: f.indexOf(a), sel };
}
function focusRestore(m) {
  if (!m) return;
  const r = document.querySelector(`[data-key="${CSS.escape(m.key)}"]`);
  if (!r) return;
  const f = [...r.querySelectorAll("input, select, button, textarea")][m.idx];
  if (!f) return;
  f.focus({ preventScroll: true });
  try { if (m.sel) f.setSelectionRange(m.sel[0], m.sel[1]); } catch (e) { /* not a text box */ }
}
function renderNow() {
  const main = $("main"), nav = $("nav");
  const y = window.scrollY, focus = focusMark();
  rowSeq = 0;
  const ctx = { S, SITE, SETS, MAN, presets: PRESETS, run: {
    applyPreset: () => {}, refresh: () => {}, open: (u) => { window.open(u + "?display=" + DISPLAY, "_blank"); },
    reload: () => { S.reloadNonce = Date.now(); save(); status(`Reload sent to display “${DISPLAY}”`); },
    reset: () => { if (confirm(`Restore every setting of display “${DISPLAY}” to its default?`)) { S = mergeSettings(DEFAULTS, { set: SETS.default.set, mode: SETS.default.mode }); save(); render(); } } } };
  // index the schema rows (by key, per satellite, bands, system actions) and the
  // layer rows (by layer id with their set rows, and by group)
  const byKey = {}, sats = {}, bands = [], sys = [], used = new Set();
  let sec = "";
  for (const r of settingsSchema(ctx)) {
    if (r.section) { sec = r.section; continue; }
    if (sec.startsWith("Layers")) continue;
    if (r.key) byKey[r.key] = r;
    else if (r.type === "sat" || r.type === "satrange") (sats[r.sat] = sats[r.sat] || {})[r.field] = r;
    else if (r.type === "band") bands.push(r);
    else if (sec === "System") sys.push(r);
  }
  const lrows = {}, groups = {};
  let g = "Layers";
  for (const r of layerRows(ctx)) {
    if (r.section) { g = r.section.replace(/^Layers( · )?/, "") || "Layers"; groups[g] = groups[g] || []; continue; }
    if (r.type === "layer") { lrows[r.id] = [r]; groups[g].push(r.id); }
    else if ((r.type === "set" || r.type === "setmany") && lrows[r.id]) lrows[r.id].push(r);
    else groups[g].push(r);                                  // combos, "engine not reachable"
  }
  const K = (key) => { const r = byKey[key]; if (!r) return null; used.add(key); return TWIN[key] ? twinRow(r) : schemaRow(r); };
  const L = (id, label) => (lrows[id] || []).map((r, i) => schemaRow(i === 0 && label ? { ...r, label } : r));
  const groupRows = (name) => (groups[name] || []).filter((x) => typeof x !== "string" || (!TWIN_LAYERS.has(x) && !PLACED_LAYERS.has(x)))
    .flatMap((x) => (typeof x === "string" ? L(x) : [schemaRow(x)]));
  const looks = (ids) => ids.map((id) => styleRow(id, styleDef(id).name));
  const VL = vectorLayers();
  const layerLooks = (name) => VL.filter(({ l }) => l.group === name)
    .map(({ l, props }) => styleRow("layer." + l.id, l.name, opacityOf(l.id) > 0 ? null : "layer is off", props, "layer." + l.id));

  const cards = [];
  const C = (id, title, rows, o = {}) => cards.push({ id, title, rows: rows.flat().filter(Boolean), ...o });
  C("home", "Home & pins", [homeRows(), publicUrlRow(), K("home"), K("pins"), pinRows()], { look: looks(["pin.marker", "pin.label"]) });
  C("callsign", "Callsign", [callsignRow(), K("callsign"), K("callsignSize"), K("callsignColor"), K("callsignSlashZero"), K("callsignPos"), K("callsignX"), K("callsignY")], { look: looks(["callsign"]) });
  C("map", "Map", [K("set"), K("mode"), mapPartsRow(), ...["idlWhite", "zoom", "scroll", "center", "centerHome", "gray", "autocycle", "autocycleSec"].map(K)]);
  C("time", "Time & clocks", [tzRow(), ["h24", "seconds", "utc", "utc12", "dateFmt", "clockPos", "slim", "zoneHighlight", "timeMode", "manualTime", "fastHours"].map(K)],
    { look: looks(["clock.local", "clock.utc", "clock.date", "clock.utcdate", "header"]) });
  C("sky", "Sun, moon & night", [["sun", "analemma", "dark", "line", "twilight", "greyline", "blend", "lights", "lightsCurve", ...Object.keys((SETS && SETS.overlays) || {}),
    "moon", "moonOpacity", "moonFuzz", "moonFill", "moonHue"].map(K), L(LID.lunarPhase, "Moon phase panel")], { look: looks(["sun", "analemma", "moon.glyph"]) });
  C("sats", "Satellites", [groupRows("Orbits"), L(LID.issCameras), K("pipStream"), K("pipSize"), K("pipCorner"), Object.entries(SAT_KEYS).map(([k, n]) => (sats[k] ? satRow(k, n, sats[k]) : null))], {
    look: satLookRows(), lookIds: Object.keys(SAT_KEYS).flatMap((k) => SAT_PARTS.map((p) => `sat.${k}.${p}`)) });
  C("ham", "Ham radio & space weather", [groupRows("Space & ham"), K("hamCall"), K("hamPaths"), bandsRow(bands[0] && bands[0].need)],
    { look: [...looks(["ham.path", "ham.spot", "ham.label", "ham.bands"]), ...layerLooks("Space & ham")] });
  for (const name of Object.keys(groups)) {
    if (SUBJECT_GROUPS.has(name)) continue;
    const rows = groupRows(name);
    if (rows.length) C("layers-" + slug(name), name + " layers", rows, { parent: "layers", nav: name, look: [...looks(GROUP_LOOKS[name] || []), ...layerLooks(name)] });
  }
  C("alerts", "Alerts near home", alertRows(L), { look: looks(["nws", "nws.colors", "banners"]) });
  C("screen", "Screen", ["displayMode", "font", "legends", "activeLayers", "nightMode", "nightStrength"].map(K), { look: looks(["legends", "credit"]) });
  const rotate = byKey.profileRotate; used.add("profileRotate");
  C("profiles", "Profiles", profileRows(rotate && schemaRow(rotate)), { note: SHARED });
  const buttons = { "Layer status page": "Open", "Reload the display": "Reload", "Restore every setting": "Restore…" };
  C("system", "System", [K("dailyReload"),
    row("Open the map", el("button", { onclick: () => window.open("./?display=" + DISPLAY, "_blank") }, "Open"), { key: "sys.map", sub: "this display, in a new tab" }),
    row("Save now", el("button", { onclick: saveNow }, "Save"), { key: "sys.save", sub: "changes already save as you go; this writes everything again" }),
    row("Export settings", el("button", { onclick: exportAll }, "Export"), { key: "sys.export", sub: "this display, the site settings and the profiles, as one JSON file" }),
    sys.map((r) => schemaRow(buttons[r.label] ? { ...r, button: buttons[r.label], danger: r.label === "Restore every setting" } : r))]);
  const left = Object.keys(byKey).filter((k) => !used.has(k));      // anything the layout does not place still gets a row
  if (left.length) C("other", "Other", left.map(K));

  main.innerHTML = ""; nav.innerHTML = "";
  let layersLinked = false;
  for (const c of cards) {
    main.append(card(c));
    if (c.parent === "layers" && !layersLinked) { nav.append(el("a", { href: "#sec-" + c.id, "data-sec": c.id }, "Layers")); layersLinked = true; }
    nav.append(el("a", { href: "#sec-" + c.id, "data-sec": c.id, class: c.parent ? "sub" : "" }, c.nav || c.title));
  }
  applyFilter();
  window.scrollTo(0, y);
  focusRestore(focus);
  spy();
}

// search: hide rows whose label does not match, and empty cards; open a card's
// Look section while it holds a match
function applyFilter() {
  const q = $("search").value.trim().toLowerCase();
  for (const s of document.querySelectorAll("section.card")) {
    const titleHit = !!q && s.querySelector("h2").textContent.toLowerCase().includes(q);
    let any = false;
    for (const r of s.querySelectorAll(".row")) {
      const hit = !q || titleHit || (r.dataset.label || "").includes(q);
      r.classList.toggle("hidden", !hit); any = any || hit;
    }
    for (const d of s.querySelectorAll("details.look")) {
      if (q && !titleHit) {
        const hits = [...d.querySelectorAll(".row")].some((r) => !r.classList.contains("hidden"));
        d.dataset.searchOpen = "1"; d.open = hits; d.classList.toggle("hidden", !hits);
      } else {
        delete d.dataset.searchOpen; d.open = OPEN_LOOKS.has(d.dataset.look); d.classList.remove("hidden");
      }
    }
    s.classList.toggle("hidden", !any);
    for (const a of document.querySelectorAll(`nav a[data-sec="${s.id.slice(4)}"]`)) a.classList.toggle("empty", !any);
  }
  let empty = $("empty");
  const none = !!q && !document.querySelector("section.card:not(.hidden)");
  if (none && !empty) {
    empty = el("div", { id: "empty" }, el("span"), el("button", { onclick: clearSearch }, "Clear"));
    $("main").prepend(empty);
  }
  if (empty) { empty.hidden = !none; empty.firstChild.textContent = `No setting matches “${$("search").value.trim()}”.`; }
}
function clearSearch() { $("search").value = ""; applyFilter(); $("search").focus(); }
// sidebar: highlight the card at the top of the viewport
let spyObs = null;
function spy() {
  if (spyObs) spyObs.disconnect();
  if (!("IntersectionObserver" in window)) return;
  spyObs = new IntersectionObserver((entries) => {
    for (const e of entries) if (e.isIntersecting) {
      for (const a of document.querySelectorAll("nav a")) a.classList.toggle("cur", a.dataset.sec === e.target.id.slice(4));
    }
  }, { rootMargin: "-100px 0px -70% 0px" });
  for (const s of document.querySelectorAll("section.card")) spyObs.observe(s);
}

// Save: write this display's settings and the site settings now (changes also
// save as you go). Export: download everything shown here as one JSON file.
async function saveNow() {
  clearTimeout(saveTimer);
  try {
    await api("api/settings/" + DISPLAY, "PUT", () => S);
    await api("api/site", "PUT", () => SITE);
    status(`✓ Saved “${DISPLAY}” and the site settings at ${new Date().toLocaleTimeString()}`, "ok");
  } catch (e) { if (e.conflict) status(e.message, "bad"); else status(`Save failed · “${DISPLAY}”: ${e.message}`, "bad", saveNow); }
}
function exportAll() {
  const doc = { terracron_settings: 1, exported: new Date().toISOString(), server: location.origin, display: DISPLAY,
    settings: S, site: SITE, presets: PRESETS };
  const a = el("a", { href: URL.createObjectURL(new Blob([JSON.stringify(doc, null, 1)], { type: "application/json" })),
    download: `terracron-${DISPLAY}-${new Date().toISOString().slice(0, 10)}.json` });
  document.body.append(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(a.href), 10000);
  status(`Exported display “${DISPLAY}”, site settings and ${Object.keys(PRESETS).length} profiles`);
}

async function load() {
  $("search").addEventListener("input", applyFilter);
  $("search").addEventListener("keydown", (e) => { if (e.key === "Escape") clearSearch(); });
  document.addEventListener("keydown", (e) => {
    if (e.key === "/" && !/^(INPUT|SELECT|TEXTAREA)$/.test((document.activeElement || {}).tagName)) { e.preventDefault(); $("search").focus(); }
  });
  $("export").addEventListener("click", exportAll);
  // phone: the section strip sticks just under the header, whatever its height
  const hdr = () => document.documentElement.style.setProperty("--hdr", document.querySelector("header").offsetHeight + "px");
  window.addEventListener("resize", hdr); hdr();
  try {
    [SETS, MAN] = await Promise.all([api("assets/sets.json"), api("layers/manifest.json").then(canonManifest).catch(() => null)]);
    DEFAULTS.set = SETS.default.set; DEFAULTS.mode = SETS.default.mode;
    const [st, site, presets, ds] = await Promise.all([api("api/settings/" + DISPLAY), api("api/site"), api("api/presets"),
      api("api/displays").catch(() => ({ displays: [] }))]);
    S = mergeSettings(DEFAULTS, canonSettings(st || {})); SITE = site || {}; PRESETS = canonPresets(presets) || {}; DISPLAYS = ds.displays || [];
    status(`Editing “${DISPLAY}” · changes apply within a second`);
  } catch (e) {
    status("The TerraCron server is not reachable (" + e.message + ") — settings cannot be saved from here.", "bad", () => location.reload());
    S = S || clone(DEFAULTS);
  }
  const sel = $("display"); sel.innerHTML = "";
  for (const d of [...new Set([DISPLAY, ...DISPLAYS, "main"])].sort()) sel.append(el("option", { value: d }, d));
  sel.append(el("option", { value: "+" }, "New display…"));
  sel.value = DISPLAY;
  sel.onchange = () => {
    let d = sel.value;
    if (d === "+") {
      d = (prompt("Name for the new display (letters, digits, dashes):") || "").trim().toLowerCase();
      if (!DISPLAY_RE.test(d)) { sel.value = DISPLAY; if (d) status("Display names use a–z, 0–9 and dashes (up to 32)", true); return; }
    }
    location.search = "?display=" + d;
  };
  $("maplink").href = "./?display=" + DISPLAY;
  renderNow();
  if (location.hash) {                             // an id, not a selector: "#a b[" or a %-escape must not throw out of load()
    try { const t = document.getElementById(decodeURIComponent(location.hash.slice(1))); if (t) t.scrollIntoView(); } catch (e) { /* bad %-escape: stay at the top */ }
  }
}
load();
