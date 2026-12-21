// Data layers published by the engine (layers/manifest.json): textures, sets,
// legends, panels, points and shapes. Animations: anim.js; live feeds: live.js.
"use strict";

const LTEX = {};                // image url -> { tex } (layers, sets, animation frames)
const LOADING = {};             // image url -> promise
const LDATA = {};               // json asset url -> parsed (points / shapes / panels / tle)
const JLOADING = {};

function layerList() {
  if (!MAN) return [];
  return Object.values(MAN.layers).sort((a, b) => a.order - b.order);
}
function activeLayers() { return layerList().filter((l) => opacityOf(l.id) > 0); }

// ---------- arrival fades ----------
// A layer eases in (0 -> its opacity over FADE_IN_MS) from the first frame anything of it is drawn, and
// out over FADE_OUT_MS when switched off (it stays drawn, textures kept, until then; then released as
// before). The state is per layer id, not per url, so a data refresh (a new content-addressed url) neither
// re-fades nor blinks: the last drawn picture / points stay up (HELD) until the new ones have arrived.
// prefers-reduced-motion: no fade either way.
const FADE_IN_MS = 800, FADE_OUT_MS = 400;
const FADE = {};                // layer id -> { k (progress 0..1), last (clock at the last step), from, to (1 in, 0 out), op (0..1, the set opacity), l }
const HELD = {};                // "id|set|kind" -> url last drawn for that part
// monotonic, not the wall clock (a time sync stepping Date.now() back must not stall a fade) nor the display clock
// (fast-forward must not speed one); the same clock as the base-map fade (rollNow)
function fadeNow() { return typeof performance !== "undefined" ? performance.now() : Date.now(); }
function reducedMotion() { return typeof matchMedia === "function" && !!matchMedia("(prefers-reduced-motion: reduce)").matches; }
// A fade keeps its own progress k, advanced by the clock's forward steps only: a step back (any clock) is a
// pause, never a rewind, so the drawn alpha cannot fall; a big step forward (a throttled background tab coming
// back, a resumed machine) simply completes it; once k = 1 the value no longer depends on time at all.
function fadeStep(st, t) {
  if (st.k < 1) st.k = Math.min(1, st.k + Math.max(0, t - st.last) / (st.to ? FADE_IN_MS : FADE_OUT_MS));
  st.last = t;
  return st;
}
function fadeVal(st, t) {
  const k = fadeStep(st, t).k;
  return st.from + (st.to - st.from) * (1 - Math.pow(1 - k, 3));       // ease-out: monotonic, lands softly
}
// the opacity (0..1) to draw a layer at this frame; called only when something of it is about to be drawn,
// so the first call is the arrival frame
function drawnOp(l) {
  const on = opacityOf(l.id) > 0, rm = reducedMotion(), t = fadeNow();
  let st = FADE[l.id];
  if (!st) {
    if (!on) return 0;
    st = FADE[l.id] = { k: rm ? 1 : 0, last: t, from: 0, to: 1 };
  }
  if (on) st.op = opacityOf(l.id) / 100;
  st.l = l;
  if (rm) return on ? st.op : 0;
  return st.op * fadeVal(st, t);
}
function fadesRunning() {
  const t = fadeNow();
  return Object.values(FADE).some((st) => st.to === 0 || fadeStep(st, t).k < 1);
}
// the layers to draw: the active ones plus those still fading out, in draw order
function drawnLayers() {
  const act = activeLayers();
  if (reducedMotion()) return act;
  const ids = new Set(act.map((l) => l.id));
  const out = Object.keys(FADE).filter((id) => !ids.has(id)).map((id) => (MAN && MAN.layers[id]) || FADE[id].l).filter(Boolean);
  return out.length ? act.concat(out).sort((a, b) => a.order - b.order) : act;
}
// once per frame (from layerTexturePasses): start fade-outs for layers switched off, finish those done
function fadeSweep() {
  const t = fadeNow(), on = new Set(activeLayers().map((l) => l.id)), rm = reducedMotion();
  let gone = false;
  for (const id of Object.keys(FADE)) {
    const st = FADE[id];
    if (on.has(id)) {
      if (st.to === 0) FADE[id] = { ...st, k: 0, last: t, from: fadeVal(st, t), to: 1 };       // switched back on mid fade-out
    } else if (rm || (st.to === 0 && fadeStep(st, t).k >= 1)) { delete FADE[id]; gone = true; }
    else if (st.to === 1) FADE[id] = { ...st, k: 0, last: t, from: fadeVal(st, t), to: 0 };
  }
  if (gone) releaseUnwanted(wantedUrls());
}
function heldKey(l, p, kind) { return l.id + "|" + (p.set || "") + "|" + kind; }
// the url to draw for a part: its own once loaded, else the one drawn last (a refresh still loading)
function heldUrl(l, p, kind, store) {
  const k = heldKey(l, p, kind), u = kind === "anim" ? p.url : p[kind];
  if (u && store[u]) { HELD[k] = u; return u; }
  const h = HELD[k];
  return h && store[h] ? h : null;
}
function ageOf(l) { const t = l.status && l.status.data_time; return t ? Date.now() / 1000 - t : null; }
function budgetOf(l) { return l.budget || 2 * l.cadence + (l.latency || 0); }      // seconds; the engine's own limit (Layer.budget())
// the layer's own fetch is failing (an error, or the engine marks it stale: a failing part, no check)
function fetchFailing(l) {
  const st = l.status || {};
  return !!st.error || st.fresh === "error" || st.fresh === "stale";
}
function isStale(l) {
  if (l.kind === "client") return false;
  const a = ageOf(l);
  // an erroring fetch counts once it has cost an update (cadence + latency); one failed poll is not a warning
  if (l.status && l.status.fresh === "error" && a > l.cadence + (l.latency || 0)) return true;
  return a === null || a > budgetOf(l);
}
function fmtAge(s) {
  if (s === null) return "no data yet";
  if (s < -90) return "valid in " + Math.round(-s / 60) + " min";
  s = Math.max(0, s);
  if (s < 90) return "just now";
  if (s < 5400) return Math.round(s / 60) + " min ago";
  if (s < 172800) return Math.round(s / 3600) + " h ago";
  return Math.round(s / 86400) + " days ago";
}

// The drawable parts of a layer: itself, or its selected set(s).
function layerParts(l) {
  if (!l.set_mode || !l.sets) return [l];
  const names = Object.keys(l.sets);
  let pick = S.layerSets[l.id];
  if (l.set_mode === "one") {
    if (!names.includes(pick)) pick = names[0];
    return pick ? [{ ...l.sets[pick], set: pick }] : [];
  }
  const chosen = Array.isArray(pick) ? pick.filter((n) => names.includes(n)) : names;
  return chosen.map((n) => ({ ...l.sets[n], set: n }));
}

async function fetchManifest() {
  try {
    const r = await fetch("layers/manifest.json", { cache: "no-cache" });
    if (r.ok) MAN = canonManifest(await r.json());
  } catch (e) { /* engine not reachable: keep showing the last data (with age badges) */ }
  await syncLayers();
}
function getJSON(url) {
  if (LDATA[url] !== undefined) return Promise.resolve(LDATA[url]);
  if (!JLOADING[url]) {
    JLOADING[url] = fetch(url).then((r) => r.json()).then((d) => { LDATA[url] = d; return d; })
      .catch(() => null).finally(() => { delete JLOADING[url]; });
  }
  return JLOADING[url];
}
function getTexture(url) {
  if (LTEX[url]) return Promise.resolve(LTEX[url].tex);
  if (!LOADING[url]) {
    LOADING[url] = loadTexture(url, true).then((t) => { LTEX[url] = { tex: t, used: Date.now() }; requestDraw(); return t; })
      .catch(() => null).finally(() => { delete LOADING[url]; });
  }
  return LOADING[url];
}
function wantedUrls() {
  const img = new Set(), json = new Set(), held = new Set();
  for (const l of drawnLayers()) {                // (a layer fading out keeps its data until it is gone)
    for (const p of layerParts(l)) {
      if (p.image) img.add(p.image);
      for (const k of ["points", "shapes", "panel"]) if (p[k]) json.add(p[k]);
      for (const k of ["image", "points", "shapes"]) held.add(heldKey(l, p, k));
    }
    held.add(heldKey(l, {}, "anim"));
    if (l.panel) json.add(l.panel);
    for (const u of animUrls(l)) (u.endsWith(".json") ? json : img).add(u);   // anim.js
    for (const u of skyUrls(l)) json.add(u);                                  // sky.js (orbits)
  }
  for (const k of Object.keys(HELD)) {            // a held (last drawn) url stays until its part draws the new one
    if (!held.has(k)) delete HELD[k];
    else (k.endsWith("|image") || k.endsWith("|anim") ? img : json).add(HELD[k]);
  }
  return { img, json };
}
function releaseUnwanted({ img, json }) {
  for (const u of Object.keys(LTEX)) if (!img.has(u)) { gl.deleteTexture(LTEX[u].tex); delete LTEX[u]; IMG_CACHE.delete(u); }   // (the decoded image goes with its texture)
  for (const u of Object.keys(LDATA)) if (!json.has(u)) delete LDATA[u];
}
async function syncLayers() {
  const { img, json } = wantedUrls();
  const jobs = [...img].map(getTexture).concat([...json].map(getJSON));
  releaseUnwanted({ img, json });
  renderLegends(); renderCredit(); requestDraw();
  await Promise.all(jobs);
  renderLegends(); requestDraw();
  if (typeof liveResubscribe === "function") liveResubscribe();
}
async function waitForLayerTextures() {
  const { img, json } = wantedUrls();
  await Promise.all([...img].map(getTexture).concat([...json].map(getJSON)));
}
function layerTexturePasses(t) {
  const out = [];
  fadeSweep();
  for (const l of drawnLayers()) {
    for (const p of layerParts(l)) {
      const u = heldUrl(l, p, "image", LTEX);
      if (u) out.push({ tex: LTEX[u].tex, op: drawnOp(l), z: l.z || "over", order: l.order });
    }
    const frame = heldUrl(l, { url: animFrameUrl(l, t) }, "anim", LTEX);   // anim.js (timelapse)
    if (frame) out.push({ tex: LTEX[frame].tex, op: drawnOp(l), z: l.z || "over", order: l.order + 0.5 });
  }
  return out;
}

// ---------- legends and panels ----------
function el(tag, cls, text) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text !== undefined) e.textContent = text;
  return e;
}
function asOf(t) {                     // "as of 8:49 PM" in the display's time zone
  try { return new Date(t * 1000).toLocaleTimeString("en-US", { hour: "numeric", minute: "2-digit", hour12: !S.h24, timeZone: localTZ() || undefined }); }
  catch (e) { return new Date(t * 1000).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" }); }
}
function blockHead(l, title) {
  const h = el("div", "lg-head");
  h.appendChild(el("span", "lg-title", title || l.name));
  if (l.kind === "client") return h;
  const st = l.status || {};
  // late = the source has not published anything newer (the engine says so); stale = our side failed
  if (st.fresh === "late" && st.data_time) h.appendChild(el("span", "lg-age late", "as of " + asOf(st.data_time) + " · source late"));
  else if (l.vintage) {   // a fixed dataset: its own vintage is the age (the engine's cache time says nothing about the data)
    const bad = st.error || st.fresh === "stale" || st.fresh === "error";
    h.appendChild(el("span", "lg-age" + (bad ? " stale" : ""), bad ? "⚠ " + l.vintage + " · update failing" : l.vintage));
  } else h.appendChild(el("span", "lg-age" + (isStale(l) ? " stale" : ""), (isStale(l) ? "⚠ " : "") + fmtAge(ageOf(l))));
  return h;
}
function gradientLegend(l, lg) {
  const box = el("div", "legend");
  box.appendChild(blockHead(l, lg.title));
  const vals = lg.stops.map((s) => s[0]), n = vals.length - 1;
  const asc = vals[n] >= vals[0], sv = asc ? vals : [...vals].reverse();
  const lo = sv[0], hi = sv[n];
  const pct = (v) => {
    if (!lg.even) return ((v - lo) / (hi - lo || 1)) * 100;
    let i = 0;
    while (i < n - 1 && v > sv[i + 1]) i++;
    return ((i + clamp((v - sv[i]) / (sv[i + 1] - sv[i] || 1), 0, 1)) / n) * 100;
  };
  const body = el("div", "lg-body");
  const bar = el("div", "lg-bar");
  bar.style.background = "linear-gradient(to top, " + lg.stops.map(([v, c]) => `${c.slice(0, 7)} ${pct(v).toFixed(1)}%`).join(", ") + ")";
  body.appendChild(bar);
  const ticks = el("div", "lg-ticks");
  const labels = lg.labels || {};
  const values = lg.ticks || (Object.keys(labels).length ? Object.keys(labels).map(Number) : vals);
  for (const v of values) {
    const tk = el("span", null, labels[String(v)] || String(v));
    tk.style.bottom = pct(v) + "%";
    ticks.appendChild(tk);
  }
  body.appendChild(ticks);
  box.appendChild(body);
  if (lg.unit) box.appendChild(el("div", "lg-unit", lg.unit));
  if (lg.note) box.appendChild(el("div", "lg-unit", lg.note));
  return box;
}
function swatchLegend(l, lg) {
  const box = el("div", "legend");
  box.appendChild(blockHead(l, lg.title));
  for (const [label, color, size] of lg.items) {
    const row = el("div", "lg-swatch");
    const dot = el("span", "dot"); dot.style.background = color;
    if (size) { const d = clamp(size, 4, 22) + "px"; dot.style.width = d; dot.style.height = d; }   // item radius -> dot size
    row.appendChild(dot); row.appendChild(el("span", null, label));
    box.appendChild(row);
  }
  if (lg.note) box.appendChild(el("div", "lg-unit", lg.note));
  return box;
}
function panelBlock(l, p) {
  const box = el("div", "legend panel");
  box.appendChild(blockHead(l, p.title));
  if (p.kind === "table") {
    const tb = el("table");
    for (const [k, v] of p.rows) {
      const tr = el("tr"); tr.appendChild(el("td", null, k)); tr.appendChild(el("td", "v", v === null ? "—" : String(v)));
      tb.appendChild(tr);
    }
    box.appendChild(tb);
    const imgs = ["aurora_north", "aurora_south"].filter((k) => l.files && l.files[k]);
    if (imgs.length) {
      const row = el("div", "aurora");
      for (const k of imgs) { const im = el("img"); im.src = l.files[k]; im.alt = k.replace("_", " "); row.appendChild(im); }
      box.appendChild(row);
    }
  } else if (p.kind === "list") {
    for (const r of p.rows) {
      const row = el("div", "qrow");
      row.appendChild(el("span", "qmag", String(r.value !== undefined ? r.value : r.mag !== undefined ? r.mag : "")));
      const txt = el("span", "qtxt");
      txt.appendChild(el("span", "qplace", r.title || r.place || ""));
      const sub = r.t ? new Date(r.t * 1000).toLocaleString(undefined,
        { month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit", hour12: !S.h24 }) : r.subtitle;
      if (sub) txt.appendChild(el("span", "qtime", sub));
      row.appendChild(txt);
      box.appendChild(row);
    }
  }
  return box;
}
// A small marker per shown layer whose fetch is failing while its data is past one update interval + latency:
// drawn whether or not legends are on and whether or not the layer has a legend box (volcanoes has none),
// so a wall display never shows old data as if it were current.
function ageWords(s) {
  if (s < 5400) return Math.max(1, Math.round(s / 60)) + " min";
  if (s < 172800) return Math.round(s / 3600) + " h";
  return Math.round(s / 86400) + " days";
}
function renderStaleMarks() {
  const box = $("stale-marks");
  if (!box) return;
  box.innerHTML = "";
  for (const l of activeLayers()) {
    const a = ageOf(l);
    if (l.kind === "client" || a === null || !fetchFailing(l) || a <= l.cadence + (l.latency || 0)) continue;
    box.appendChild(el("span", "stale-mark", "⚠ " + l.name + " · " + ageWords(a) + " old · update failing"));
  }
}
function renderLegends() {
  const left = $("legends-left"), right = $("legends-right");
  left.innerHTML = ""; right.innerHTML = "";
  renderStaleMarks();
  if (!S.legends) return renderActiveLayers(right);
  for (const l of activeLayers()) {
    const parts = layerParts(l);
    const legs = parts.map((p) => p.legend).filter(Boolean);
    if (!legs.length && l.legend && !l.set_mode) legs.push(l.legend);
    for (const lg of legs.length ? [legs[0]] : []) {
      const box = lg.kind === "swatches" ? swatchLegend(l, lg) : gradientLegend(l, lg);
      (lg.position === "right" ? right : left).appendChild(box);
    }
    const panels = [l.panel, ...parts.map((p) => p.panel)].filter(Boolean).map((u) => LDATA[u]).filter(Boolean);
    for (const p of [...new Set(panels)]) (p.position === "right" ? right : left).appendChild(panelBlock(l, p));
  }
  if (typeof liveLegends === "function") liveLegends(left, right);
  skyLegends(left, right);
  renderActiveLayers(right);
}
// The active-layers readout (S.activeLayers "corner"): the base style, then each shown layer's own name in draw
// order. It is the last item of the right-hand legend column (style.css pushes it to the column's foot), so it
// sits bottom-right just above the clock, follows the clock position and Mechanical mode as the legends do, and
// never overlaps a legend. Always kept in the column (hidden when off) so getElementById still finds it.
// A layer with no data yet or a failing fetch gets the legends' amber (⚠, class stale).
let alBox = null;                 // kept by reference: renderLegends empties the column (innerHTML = ""), which takes the box out of the document, and getElementById cannot find it again
function renderActiveLayers(right) {
  const box = alBox || (alBox = $("active-layers"));
  if (!box) return;
  box.innerHTML = "";
  box.hidden = S.activeLayers !== "corner";
  right.appendChild(box);
  if (box.hidden) return;
  const fx = SETS && mapChoice(S, SETS), set = fx && SETS.sets && SETS.sets[fx.set], mode = set && set.modes && set.modes[fx.mode];
  if (mode) box.appendChild(el("div", "al-base", mode.label || fx.mode));
  for (const l of activeLayers()) {
    const bad = l.kind !== "client" && (isStale(l) || fetchFailing(l));
    box.appendChild(el("div", bad ? "stale" : null, (bad ? "⚠ " : "") + l.name));
  }
}

// ---------- vectors: shapes and points ----------
function textColorFor(hex) {
  const n = parseInt((hex || "#000000").slice(1, 7), 16);
  const lum = 0.299 * (n >> 16) + 0.587 * ((n >> 8) & 255) + 0.114 * (n & 255);
  return lum > 150 ? "#111" : "#fff";
}
function hexA(hex, a) {
  if (!hex) return `rgba(255,255,255,${a})`;
  const n = parseInt(hex.slice(1, 7), 16);
  const aa = hex.length >= 9 ? parseInt(hex.slice(7, 9), 16) / 255 : 1;
  return `rgba(${n >> 16},${(n >> 8) & 255},${n & 255},${(aa * a).toFixed(3)})`;
}
function wrapOffsets() { return view.du >= 1 ? [-worldPx(), 0, worldPx()] : [0, -worldPx(), worldPx()]; }
function ringToScreen(coords) {           // unwrap longitudes so a ring/line stays continuous
  const out = [];
  let prev = null, shift = 0;
  const x0 = lonToX(coords[0][0]);
  for (const [lon, lat] of coords) {
    if (prev !== null) {
      const d = lon - prev;
      if (d > 180) shift -= 360; else if (d < -180) shift += 360;
    }
    prev = lon;
    out.push([x0 + ((lon + shift - coords[0][0]) / 360) * worldPx(), latToY(lat * DEG)]);
  }
  return out;
}
// `ls` = the layer's style element ("layer.<id>", styles.js): line width / text /
// marker scale and optional line / text colour overrides from the settings page.
function layerStyle(ls) {
  if (!ls) return { w: 1, t: 1, m: 1, line: null, text: null };
  return { w: sty(ls, "widthScale") / 100, t: sty(ls, "textScale") / 100, m: sty(ls, "markerScale") / 100,
           line: sty(ls, "lineColor"), text: sty(ls, "labelColor") };
}
function drawShape(c, s, op, ls) {
  const rings = s.type === "poly" && Array.isArray(s.coords[0][0]) ? s.coords : [s.coords];
  const k = gridScale(), L = layerStyle(ls);
  for (const off of wrapOffsets()) {
    c.beginPath();
    for (const ring of rings) {
      const pts = ringToScreen(ring);
      pts.forEach(([x, y], i) => (i ? c.lineTo(x + off, y) : c.moveTo(x + off, y)));
      if (s.type === "poly") c.closePath();
    }
    const a = (s.alpha === undefined ? 1 : s.alpha) * op;
    if (s.type === "poly" && s.fill) { c.fillStyle = hexA(s.fill, a); c.fill("evenodd"); }
    if (s.stroke && L.w > 0) {
      c.strokeStyle = hexA(L.line || s.stroke, a);
      c.lineWidth = Math.max(0.5, Math.max(1, (s.width || 2) * k) * L.w);
      c.setLineDash((s.dash || []).map((d) => Math.max(1, d * k)));
      c.stroke();
      c.setLineDash([]);
    }
  }
  if (s.label && s.label.text && L.t > 0) {
    c.globalAlpha = op;
    c.font = `600 ${Math.max(10, 13 * k * 2) * L.t}px ${fontCSS()}`;
    c.fillStyle = L.text || "#fff"; c.strokeStyle = "rgba(0,0,0,0.7)"; c.lineWidth = strokeW(3);
    const x = lonToX(s.label.lon), y = latToY(s.label.lat * DEG);
    c.strokeText(s.label.text, x, y); c.fillText(s.label.text, x, y);
    c.globalAlpha = 1;
  }
}
function iconPath(c, icon, x, y, r, rot) {
  c.beginPath();
  if (icon === "triangle") { c.moveTo(x, y - r); c.lineTo(x + r * 0.9, y + r * 0.7); c.lineTo(x - r * 0.9, y + r * 0.7); c.closePath(); return; }
  if (icon === "square") { c.rect(x - r * 0.8, y - r * 0.8, r * 1.6, r * 1.6); return; }
  if (icon === "diamond") { c.moveTo(x, y - r); c.lineTo(x + r, y); c.lineTo(x, y + r); c.lineTo(x - r, y); c.closePath(); return; }
  if (icon === "star") {
    for (let i = 0; i < 10; i++) {
      const a = -Math.PI / 2 + (i * Math.PI) / 5, rr = i % 2 ? r * 0.45 : r;
      const px = x + Math.cos(a) * rr, py = y + Math.sin(a) * rr;
      i ? c.lineTo(px, py) : c.moveTo(px, py);
    }
    c.closePath(); return;
  }
  if (icon === "plane" || icon === "arrow") {
    const a = ((rot || 0) - 90) * DEG, ca = Math.cos(a), sa = Math.sin(a);
    const P = icon === "plane"
      ? [[1, 0], [0.2, 0.12], [0.1, 0.8], [-0.1, 0.8], [-0.2, 0.12], [-0.7, 0.1], [-0.9, 0.35], [-1, 0.35], [-0.85, 0], [-1, -0.35], [-0.9, -0.35], [-0.7, -0.1], [-0.2, -0.12], [-0.1, -0.8], [0.1, -0.8], [0.2, -0.12]]
      : [[1, 0], [0.1, 0.45], [0.1, 0.15], [-1, 0.15], [-1, -0.15], [0.1, -0.15], [0.1, -0.45]];
    P.forEach(([px, py], i) => {
      const X = x + (px * ca - py * sa) * r, Y = y + (px * sa + py * ca) * r;
      i ? c.lineTo(X, Y) : c.moveTo(X, Y);
    });
    c.closePath(); return;
  }
  c.arc(x, y, r, 0, 2 * Math.PI);
}
// Point labels go first come, first served: a label that would overlap one already
// drawn this frame (or the clocks) is skipped, so dense layers stay readable.
let LABEL_BOXES = [];
function resetLabels() {
  LABEL_BOXES = [];
  for (const id of ["clock-left", "clock-right"]) {
    const e = $(id), r = e && e.getBoundingClientRect();
    if (r && r.width) LABEL_BOXES.push([r.left, r.top, r.right, r.bottom]);
  }
}
function placeLabel(x, y, w, h) {
  const b = [x, y - h / 2, x + w, y + h / 2];
  for (const o of LABEL_BOXES) if (b[0] < o[2] && b[2] > o[0] && b[1] < o[3] && b[3] > o[1]) return false;
  LABEL_BOXES.push(b);
  return true;
}
function drawPoints(c, pts, op, ls) {
  const k = gridScale(), L = layerStyle(ls);
  c.textBaseline = "middle";
  for (const p of pts) {
    const y = latToY(p.lat * DEG);
    const x0 = lonToX(p.lon);
    if (p.r === 0) {                                  // label-only point (zone numbers, grid squares): no marker
      if (!p.label || L.t <= 0) continue;
      const fs = Math.round(Math.max(10, (p.size || 12) * clamp(k * 1.9, 0.8, 1.5)) * L.t);
      c.font = `700 ${fs}px ${fontCSS()}`; c.textAlign = "center";
      const w = c.measureText(p.label).width;
      for (const off of wrapOffsets()) {
        const x = x0 + off;
        if (x < layout.mapX - 40 || x > layout.mapX + layout.mapW + 40 || !placeLabel(x - w / 2, y, w, fs)) continue;
        c.globalAlpha = (p.alpha === undefined ? 1 : p.alpha) * op;
        c.lineWidth = strokeW(3); c.strokeStyle = "rgba(0,0,0,0.7)"; c.strokeText(p.label, x, y);
        c.fillStyle = L.text || p.color || "#fff"; c.fillText(p.label, x, y);
      }
      continue;
    }
    if (L.m <= 0) continue;
    const r = Math.max(p.icon === "plane" || p.icon === "arrow" ? 3 : 2, p.r * k) * L.m;
    for (const off of wrapOffsets()) {
      const x = x0 + off;
      if (x < layout.mapX - 40 || x > layout.mapX + layout.mapW + 40) continue;
      const a = (p.alpha === undefined ? 1 : p.alpha) * op;
      iconPath(c, p.icon, x, y, r, p.rot);
      c.globalAlpha = 0.88 * a; c.fillStyle = p.color || "#ffd23f"; c.fill();
      if (p.icon !== "arrow" && !(p.icon === "plane" && r < 7)) { c.globalAlpha = a; c.lineWidth = Math.max(strokeW(1), r * 0.14); c.strokeStyle = p.stroke || "rgba(0,0,0,0.55)"; c.stroke(); }
      if (p.label && r >= 5.5) {
        c.globalAlpha = a; c.textAlign = "center";
        c.fillStyle = textColorFor(p.color);
        c.font = `700 ${Math.round(r * 1.05)}px ${fontCSS()}`;
        c.fillText(p.label, x, y + 0.5);
      }
      if (p.text && L.t > 0) {
        const fs = Math.round(Math.max(10, (p.size || 11) * clamp(k * 1.9, 0.8, 1.5)) * L.t);   // grows with zoom, but only so far
        c.font = `600 ${fs}px ${fontCSS()}`;
        if (placeLabel(x + r + 3, y, c.measureText(p.text).width, fs)) {
          c.globalAlpha = a; c.textAlign = "left";
          if (p.outline !== false) { c.lineWidth = strokeW(3); c.strokeStyle = "rgba(0,0,0,0.75)"; c.strokeText(p.text, x + r + 3, y); }
          c.fillStyle = L.text || p.textColor || "#fff"; c.fillText(p.text, x + r + 3, y);
        }
      }
    }
  }
  c.globalAlpha = 1;
}
function drawLayerVectors(c, t) {
  resetLabels();
  for (const l of drawnLayers()) {
    for (const p of layerParts(l)) {
      const su = heldUrl(l, p, "shapes", LDATA), shapes = su && LDATA[su];
      if (shapes) { const op = drawnOp(l); for (const s of shapes) drawShape(c, s, op, "layer." + l.id); }
      const pu = heldUrl(l, p, "points", LDATA), pts = pu && LDATA[pu];
      if (pts) drawPoints(c, pts, drawnOp(l), "layer." + l.id);
    }
  }
  if (typeof liveDraw === "function") liveDraw(c, t);
}
