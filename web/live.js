// Live bus client (docs/LIVE-API.md): Server-Sent Events for spots/alerts,
// per-display settings stored on the server (so the phone control page and the
// on-screen menu stay in sync), site settings (home, callsign), presets, and
// on-screen notifications (nws-alerts, quake-alerts, lightning-alerts).
"use strict";

const LIVE = {};                // layer id -> Map(item id -> item)
const LIVE_WINDOW_S = 30 * 60;
let es = null, esLayers = "";
let serverOK = false;

// band and severity colours come from styles.js (settings page: each card's Look section)
const BAND_ORDER = ["2200m", "630m", "160m", "80m", "60m", "40m", "30m", "20m", "17m", "15m", "12m", "10m", "6m", "4m", "2m", "70cm"];
function bandColor(b) { const d = styleDef("ham.bands"); return b && d.defs["b" + b] ? sty("ham.bands", "b" + b) : null; }
function severityColor(sev) { const k = String(sev || "unknown").toLowerCase(); return sty("nws.colors", styleDef("nws.colors").defs[k] ? k : "unknown"); }

// TAGS: url -> the ETag (revision) of the last GET of it. settingsRev: the revision of the settings
// this display holds (from a GET, its own PUT's reply, a settings event's id, or a 409); its saves
// send it as If-Match, so a display that missed a change cannot write over it (docs/LIVE-API.md).
const TAGS = {};
let settingsRev = null;
// The write token, only when the server has TERRACRON_WRITE_TOKEN set. The display knows it from its own
// localStorage (this origin's; the settings page stores it there too) or from a #t=<token> on its own
// URL (read once, stored, taken off the address), never from the server. Its saves send it; the
// menu's QR offers it in the fragment (menu.js). A 401 forgets it.
const TOKEN_KEY = "terracron.writeToken";
function writeToken() { return lsGet(TOKEN_KEY) || ""; }
function forgetToken() { try { localStorage.removeItem(TOKEN_KEY); } catch (e) { /* storage unavailable */ } }
{
  const m = /^#t=([^&]*)$/.exec(location.hash || "");
  if (m) {
    try { lsSet(TOKEN_KEY, decodeURIComponent(m[1])); } catch (e) { /* bad %-escape: ignore it */ }
    try { history.replaceState(null, "", location.pathname + location.search); } catch (e) { /* keep it, it is only the fragment */ }
  }
}
async function fetchJSON(url, opts, ms = 3000) {
  const ctl = new AbortController();
  const timer = setTimeout(() => ctl.abort(), ms);
  try {
    const r = await fetch(url, { ...(opts || {}), signal: ctl.signal, cache: "no-cache" });
    if (!r.ok) throw new Error("HTTP " + r.status);
    TAGS[url] = (r.headers && r.headers.get("ETag")) || null;
    return await r.json();
  } finally { clearTimeout(timer); }
}
async function serverLoad() {
  try {
    const [st, site, presets] = await Promise.all([
      fetchJSON("api/settings/" + DISPLAY), fetchJSON("api/site"), fetchJSON("api/presets")]);
    serverOK = true;
    settingsRev = TAGS["api/settings/" + DISPLAY];
    if (st && Object.keys(st).length) S = mergeSettings(DEFAULTS, canonSettings(st));
    else serverSaveSettings(S);                      // first boot of this display: seed from local
    SITE = site || {}; lsSet("terracron.site", JSON.stringify(SITE));
    PRESETS = canonPresets(presets) || {};
  } catch (e) { serverOK = false; }                  // no live server: local settings only
}
// lastPut = the body the server is known to hold (our last 2xx PUT, or what it sent us).
// A save that fails (HTTP error, network blip) stays pending and is retried with backoff
// (2 s doubling to 60 s); a newer change replaces the pending body.
let lastPut = "", inflightPut = null, pendingPut = null, putRetry = 0, putTimer = null;
function serverSaveSettings(s) {
  if (!serverOK) return;
  const body = JSON.stringify(s);
  if (body === lastPut && inflightPut === null) { pendingPut = null; return; }
  pendingPut = body;
  flushPut();
}
async function flushPut() {
  if (inflightPut !== null || pendingPut === null) return;
  clearTimeout(putTimer); putTimer = null;
  const body = pendingPut;
  if (body === lastPut) { pendingPut = null; return; }
  inflightPut = body;
  const ctl = new AbortController();
  const timer = setTimeout(() => ctl.abort(), 10000);
  let ok = false, theirs = null;
  try {
    const headers = { "Content-Type": "application/json" };
    if (settingsRev) headers["If-Match"] = settingsRev;
    if (writeToken()) headers.Authorization = "Bearer " + writeToken();
    const r = await fetch("api/settings/" + DISPLAY, { method: "PUT", headers, body, signal: ctl.signal });
    ok = r.ok;
    if (ok) settingsRev = (r.headers && r.headers.get("ETag")) || settingsRev;
    else if (r.status === 401) {                     // no (or a wrong) token: a kiosk cannot ask, so stop here
      forgetToken(); pendingPut = null;
      console.warn("settings not saved on the server: it needs the write token (open this display with #t=<token>)");
    } else if (r.status === 409) {                     // changed elsewhere since we last saw it: the server's copy wins
      try { theirs = await r.json(); } catch (e) { theirs = {}; }
      console.warn("settings changed elsewhere; this display's change was not applied");
    } else console.warn("settings save failed: HTTP " + r.status);
  } catch (e) { console.warn("settings save failed: " + e.message); }
  clearTimeout(timer);
  inflightPut = null;
  if (theirs) {                                      // adopt it and drop what was waiting: no retry
    if (typeof theirs.rev === "string") settingsRev = '"' + theirs.rev + '"';
    pendingPut = null;
    if (theirs.doc && typeof theirs.doc === "object") { lastPut = JSON.stringify(theirs.doc); applySettings(theirs.doc, true); }
    return;
  }
  if (ok) {
    lastPut = body; putRetry = 0;
    if (pendingPut === body) pendingPut = null;
    flushPut();                                      // a newer change queued while this one was in flight
  } else if (pendingPut !== null) {
    putTimer = setTimeout(flushPut, Math.min(60000, 2000 * 2 ** putRetry++));
  }
}

// The browser gives up on an event stream that got an HTTP error (a 502 while the
// live bus restarts) and never retries, which left kiosks deaf to settings and
// reloads. So: on a dead stream (or no server at boot), wait (5 s doubling to
// 60 s), fetch this display's settings (a reload or change sent meanwhile is
// applied), then connect again.
let esRetry = 0, esTimer = null;
function liveRetry() {
  if (esTimer) return;
  const wait = Math.min(60000, 5000 * 2 ** esRetry++);
  esTimer = setTimeout(async () => {
    esTimer = null;
    try {
      const [st, site] = await Promise.all([fetchJSON("api/settings/" + DISPLAY), fetchJSON("api/site")]);
      serverOK = true;
      if (inflightPut === null) settingsRev = TAGS["api/settings/" + DISPLAY];   // an in-flight PUT's reply brings a newer one
      SITE = site || SITE;
      const body = JSON.stringify(st || {});
      if (st && Object.keys(st).length && body !== lastPut && body !== inflightPut) { lastPut = body; pendingPut = null; applySettings(st, true); }
    } catch (e) { liveRetry(); return; }
    es = null; esLayers = "";
    liveConnect();
  }, wait);
}
function liveLayerIds() { return activeLayers().filter((l) => l.kind === "live").map((l) => l.id).sort(); }
function liveConnect() {
  const ids = liveLayerIds().join(",");
  if (es && ids === esLayers) return;
  if (es) es.close();
  esLayers = ids;
  if (!serverOK) { es = null; liveRetry(); return; }
  // always send layers: an empty list means "settings/site events only", not every live layer
  es = new EventSource(`live/stream?display=${encodeURIComponent(DISPLAY)}&layers=${ids}`);
  const take = (ev, replace) => {
    let msg; try { msg = JSON.parse(ev.data); } catch (e) { return; }
    const lid = String(msg.layer);
    if (replace || !LIVE[lid]) LIVE[lid] = new Map();
    for (const it of msg.items || []) LIVE[lid].set(it.id, it);
    if (lid === LID.nwsAlerts) checkNwsNotifications();
    requestDraw();
  };
  es.onopen = () => { esRetry = 0; };
  es.onerror = () => { if (es && es.readyState === EventSource.CLOSED) { es = null; liveRetry(); } };
  es.addEventListener("snapshot", (ev) => take(ev, true));
  es.addEventListener("items", (ev) => take(ev, false));
  es.addEventListener("remove", (ev) => {
    let msg; try { msg = JSON.parse(ev.data); } catch (e) { return; }
    const m = LIVE[String(msg.layer)];
    if (m) { for (const id of msg.ids || []) m.delete(id); requestDraw(); }
  });
  es.addEventListener("presets", (ev) => { try { PRESETS = canonPresets(JSON.parse(ev.data)) || {}; } catch (e) { /* ignore */ } });
  es.addEventListener("settings", (ev) => {
    let msg; try { msg = JSON.parse(ev.data); } catch (e) { return; }
    const next = msg.settings || msg;
    if (ev.lastEventId && inflightPut === null) settingsRev = '"' + ev.lastEventId + '"';   // the event's id is the new revision
    const body = JSON.stringify(next);
    if (body === lastPut || body === inflightPut) return;      // our own write echoing back
    lastPut = body; pendingPut = null;               // the server's copy replaces whatever was waiting to be saved
    applySettings(next, true);
  });
  es.addEventListener("site", (ev) => { try { SITE = JSON.parse(ev.data); lsSet("terracron.site", JSON.stringify(SITE)); requestDraw(); } catch (e) { /* ignore */ } });
}
function liveResubscribe() { liveConnect(); }

// Items dropped by the server's per-layer cap are not announced, so age spots out
// here too; NWS alerts (window_s null) stay until `remove` or their `expires`.
function prune() {
  let gone = false;
  const nowS = Date.now() / 1000;
  for (const [lid, m] of Object.entries(LIVE)) {
    const l = MAN && MAN.layers[lid];
    const win = l && l.config && "window_s" in l.config ? l.config.window_s : LIVE_WINDOW_S;
    for (const [id, it] of m) {
      if ((it.expires && it.expires < nowS) || (win !== null && it.t < nowS - win)) { m.delete(id); gone = true; }
    }
  }
  if (gone) requestDraw();                          // the map is not redrawn every second when idle: ask for the frame that drops them
}
setInterval(prune, 60000);

// ---------- drawing ----------
function gcPoints(lat1, lon1, lat2, lon2, n = 32) {        // great-circle arc, degrees in/out
  const p1 = lat1 * DEG, l1 = lon1 * DEG, p2 = lat2 * DEG, l2 = lon2 * DEG;
  const d = 2 * Math.asin(Math.sqrt(Math.sin((p2 - p1) / 2) ** 2 + Math.cos(p1) * Math.cos(p2) * Math.sin((l2 - l1) / 2) ** 2));
  if (!(d > 1e-6)) return [[lon1, lat1], [lon2, lat2]];
  const out = [];
  for (let i = 0; i <= n; i++) {
    const f = i / n, A = Math.sin((1 - f) * d) / Math.sin(d), B = Math.sin(f * d) / Math.sin(d);
    const x = A * Math.cos(p1) * Math.cos(l1) + B * Math.cos(p2) * Math.cos(l2);
    const y = A * Math.cos(p1) * Math.sin(l1) + B * Math.cos(p2) * Math.sin(l2);
    const z = A * Math.sin(p1) + B * Math.sin(p2);
    out.push([Math.atan2(y, x) / DEG, Math.atan2(z, Math.hypot(x, y)) / DEG]);
  }
  return out;
}
function hamFilter(it) {
  if (S.hamCall) {
    const c = S.hamCall.toUpperCase();
    if (!((it.call || "").toUpperCase().includes(c) || (it.call2 || "").toUpperCase().includes(c))) return false;
  }
  if (it.band && (S.hamBands || {})[it.band] === false) return false;
  return true;
}
function liveDraw(c, t) {
  const nowS = t.getTime() / 1000;
  for (const l of activeLayers().filter((x) => x.kind === "live")) {
    const m = LIVE[l.id];
    if (!m) continue;
    const op = opacityOf(l.id) / 100;
    const items = [...m.values()];
    if (l.id === LID.nwsAlerts) {
      for (const it of items) {
        const col = severityColor(it.severity);
        const fa = Math.round(sty("nws", "fillOpacity") * 2.55).toString(16).padStart(2, "0");
        for (const ring of it.polygon || []) drawShape(c, { type: "poly", coords: ring, fill: col + fa, stroke: sty("nws", "width") > 0 ? col : null, width: sty("nws", "width") }, op);
      }
      continue;
    }
    const spots = items.filter(hamFilter);
    const paths = S.hamPaths !== false;
    if (paths) {
      for (const it of spots) {
        if (!isFinite(it.lat2) || !isFinite(it.lon2)) continue;
        const age = sty("ham.path", "fade") ? clamp((nowS - it.t) / LIVE_WINDOW_S, 0, 1) : 0;
        if (sty("ham.path", "width") > 0)
          drawShape(c, { type: "line", coords: gcPoints(it.lat, it.lon, it.lat2, it.lon2), stroke: bandColor(it.band) || sty("ham.bands", "other"),
                         width: sty("ham.path", "width"), alpha: sty("ham.path", "opacity") / 100 * (1 - age * 0.7) }, op);
      }
    }
    const pts = [];
    for (const it of spots) {
      const col = bandColor(it.band) || (l.id === LID.pota ? "#4ade80" : l.id === LID.sota ? "#f59e0b" : sty("ham.bands", "other"));
      const labels = l.id === LID.pota || l.id === LID.sota;
      const r = labels ? 6 * sty("ham.spot", "scale") / 100 : sty("ham.spot", "size");
      if (r > 0) pts.push({ lat: it.lat, lon: it.lon, r, color: col, icon: labels ? (l.id === LID.sota ? "triangle" : "circle") : "circle",
                 text: labels && sty("ham.label", "textSize") > 0 ? (it.call + (it.park ? " " + it.park : "")) : undefined,
                 size: sty("ham.label", "textSize"), textColor: sty("ham.label", "textColor"), outline: sty("ham.label", "outline") });
      if (isFinite(it.lat2) && !labels && r > 0) pts.push({ lat: it.lat2, lon: it.lon2, r: r * 2 / 3, color: col, alpha: 0.8 });
    }
    drawPoints(c, pts, op);
  }
}
function liveLegends(left, right) {
  const spotLayers = activeLayers().filter((l) => [LID.ft8, LID.wspr, LID.dxSpots].includes(l.id));
  if (!spotLayers.length || !S.legends) return;
  const bands = new Set();
  for (const l of spotLayers) for (const it of (LIVE[l.id] || new Map()).values()) if (it.band) bands.add(it.band);
  const items = BAND_ORDER.filter((b) => bands.has(b)).map((b) => [b, bandColor(b)]);
  if (!items.length) return;
  const box = el("div", "legend");
  box.appendChild(el("div", "lg-title", "Bands"));
  for (const [label, color] of items) {
    const row = el("div", "lg-swatch"); const dot = el("span", "dot"); dot.style.background = color;
    row.appendChild(dot); row.appendChild(el("span", null, label)); box.appendChild(row);
  }
  right.appendChild(box);
}

// ---------- notifications (F7) ----------
const shown = new Set();
function miles(lat1, lon1, lat2, lon2) {
  const p1 = lat1 * DEG, p2 = lat2 * DEG, dl = (lon2 - lon1) * DEG;
  return 3958.8 * Math.acos(clamp(Math.sin(p1) * Math.sin(p2) + Math.cos(p1) * Math.cos(p2) * Math.cos(dl), -1, 1));
}
function banner(id, title, body, color) {
  if (shown.has(id)) return;
  shown.add(id);
  const b = el("div", "banner");
  b.style.borderLeftColor = color || "#ffcc55";
  b.appendChild(el("div", "b-title", title));
  if (body) b.appendChild(el("div", "b-body", body));
  $("banners").appendChild(b);
  setTimeout(() => b.classList.add("gone"), 55000);
  setTimeout(() => b.remove(), 60000);
}
function notifyCfg() { return SITE.notify || { radius_mi: 100, nws: true, quakes_min_mag: 4.5, lightning: false }; }
function homeOK() { return SITE.home && isFinite(SITE.home.lat) && isFinite(SITE.home.lon); }
function checkNwsNotifications() {
  if (!layerOn(LID.nwsAlerts) || !homeOK() || notifyCfg().nws === false) return;
  for (const it of (LIVE[LID.nwsAlerts] || new Map()).values()) {
    if (miles(SITE.home.lat, SITE.home.lon, it.lat, it.lon) <= (notifyCfg().radius_mi ?? 100))
      banner("nws:" + it.id, it.event || "Weather alert", it.headline || "", severityColor(it.severity));
  }
}
function checkQuakeNotifications() {
  if (!layerOn(LID.quakeAlerts) || !homeOK()) return;
  const q = MAN && MAN.layers[LID.earthquakes], pts = q && q.points && LDATA[q.points];
  if (!Array.isArray(pts)) return;
  const cfg = notifyCfg(), nowS = Date.now() / 1000;
  for (const p of pts) {
    if (nowS - p.t > 3600 || p.mag < (cfg.quakes_min_mag ?? 4.5)) continue;
    const d = miles(SITE.home.lat, SITE.home.lon, p.lat, p.lon);
    if (d <= (cfg.radius_mi ?? 100) * 5 || p.mag >= 7)
      banner(`eq:${p.lat},${p.lon},${p.t}`, `M${p.mag.toFixed(1)} earthquake`, `${Math.round(d)} mi from home`, "#ff8c1a");
  }
}
function checkLightningNotifications() {
  if (!layerOn(LID.lightningAlerts) || !homeOK() || notifyCfg().lightning !== true) return;
  const l = MAN && MAN.layers[LID.lightningLoop], pts = l && l.anim && l.anim.points && LDATA[l.anim.points];
  if (!Array.isArray(pts)) return;
  const nowS = Date.now() / 1000, r = notifyCfg().radius_mi ?? 100;
  const near = pts.filter((p) => nowS - p.t < 900 && miles(SITE.home.lat, SITE.home.lon, p.lat, p.lon) <= r);
  if (near.length) {
    const nearest = Math.min(...near.map((p) => miles(SITE.home.lat, SITE.home.lon, p.lat, p.lon)));
    banner("lt:" + Math.floor(nowS / 1800), "Lightning nearby", `${near.length} strikes within ${r} mi in 15 min · nearest ${Math.round(nearest)} mi`, "#fff36b");
  }
}
setInterval(() => { checkNwsNotifications(); checkQuakeNotifications(); checkLightningNotifications(); }, 30000);
