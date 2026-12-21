// Sun, moon, analemma, home marker, custom pins, callsign, satellite orbits, and
// the browser-computed catalog layers (lunar-phase, callsign-on-map, center-on-home,
// moon-subpoint).
"use strict";

// ---------- astronomy (low precision: sun ~0.01°, moon ~0.3°) ----------
function jdays(date) { return date.getTime() / 86400000 + 2440587.5 - 2451545.0; }
function gmstRad(n) { return mod(280.46061837 + 360.98564736629 * n, 360) * DEG; }
function sunEcliptic(n) {
  const L = mod(280.460 + 0.9856474 * n, 360);
  const g = mod(357.528 + 0.9856003 * n, 360) * DEG;
  return { L, lambda: (L + 1.915 * Math.sin(g) + 0.020 * Math.sin(2 * g)) * DEG, eps: (23.439 - 0.0000004 * n) * DEG };
}
function sunPosition(date) {
  const n = jdays(date), { L, lambda, eps } = sunEcliptic(n);
  const dec = Math.asin(Math.sin(eps) * Math.sin(lambda));
  const ra = Math.atan2(Math.cos(eps) * Math.sin(lambda), Math.cos(lambda));
  const lon = mod(ra - gmstRad(n) + Math.PI, 2 * Math.PI) - Math.PI;
  return { lat: dec, lon, ra, L };
}
function moonPosition(date) {
  const d = jdays(date);
  const L = 218.316 + 13.176396 * d, M = (134.963 + 13.064993 * d) * DEG, F = (93.272 + 13.229350 * d) * DEG;
  const D = (297.850 + 12.190749 * d) * DEG, Ms = (357.529 + 0.98560028 * d) * DEG;
  const lam = (L + 6.289 * Math.sin(M) + 1.274 * Math.sin(2 * D - M) + 0.658 * Math.sin(2 * D) + 0.214 * Math.sin(2 * M)
    - 0.186 * Math.sin(Ms) - 0.114 * Math.sin(2 * F)) * DEG;
  const bet = (5.128 * Math.sin(F) + 0.281 * Math.sin(M + F) + 0.278 * Math.sin(M - F) + 0.173 * Math.sin(2 * D - F)) * DEG;
  const eps = 23.439 * DEG;
  const ra = Math.atan2(Math.sin(lam) * Math.cos(eps) - Math.tan(bet) * Math.sin(eps), Math.cos(lam));
  const dec = Math.asin(Math.sin(bet) * Math.cos(eps) + Math.cos(bet) * Math.sin(eps) * Math.sin(lam));
  const lon = mod(ra - gmstRad(d) + Math.PI, 2 * Math.PI) - Math.PI;
  const sunLam = sunEcliptic(d).lambda;
  const elong = Math.acos(Math.cos(bet) * Math.cos(lam - sunLam));
  const waxing = mod(lam - sunLam, 2 * Math.PI) < Math.PI;
  return { lat: dec, lon, illum: (1 - Math.cos(elong)) / 2, waxing, age: mod(lam - sunLam, 2 * Math.PI) / (2 * Math.PI) * 29.53 };
}
function phaseName(m) {
  const a = m.age;
  if (a < 1.0 || a > 28.5) return "New moon";
  if (a < 6.4) return "Waxing crescent";
  if (a < 8.4) return "First quarter";
  if (a < 13.8) return "Waxing gibbous";
  if (a < 15.8) return "Full moon";
  if (a < 21.1) return "Waning gibbous";
  if (a < 23.1) return "Last quarter";
  return "Waning crescent";
}
function layerOn(id) { return typeof opacityOf === "function" && opacityOf(id) > 0; }
function moonOn() { return S.moon || layerOn(LID.moonSubpoint); }
function callsignOn() { return (S.callsign || layerOn(LID.callsignOnMap)) && SITE.callsign; }

// ---------- satellites (SGP4 via vendor/satellite.min.js) ----------
const SAT_LAYERS = { [LID.issOrbit]: "iss", [LID.cssOrbit]: "css", [LID.hubbleOrbit]: "hst" };
const satrecs = {};             // "name|line1" -> satrec
function satList() {
  const out = [];
  if (typeof satellite === "undefined") return out;
  for (const l of drawnLayers()) {                // layers.js: eased in on arrival, out on switch-off
    const groups = [];
    if (SAT_LAYERS[l.id] && l.tle) groups.push([SAT_LAYERS[l.id], l.tle]);
    if (l.tle_sets) for (const p of layerParts(l)) if (l.tle_sets[p.set]) groups.push([p.set, l.tle_sets[p.set]]);
    for (const [key, url] of groups) {
      const tles = LDATA[url];
      if (!Array.isArray(tles)) continue;
      for (const t of tles) {
        const id = t.name + "|" + t.line1;
        if (!satrecs[id]) { try { satrecs[id] = satellite.twoline2satrec(t.line1, t.line2); } catch (e) { continue; } }
        out.push({ key, name: t.name, rec: satrecs[id], op: drawnOp(l) });
      }
    }
  }
  return out;
}
function skyUrls(l) {
  const urls = [];
  if (l.tle) urls.push(l.tle);
  if (l.tle_sets) for (const u of Object.values(l.tle_sets)) urls.push(u);
  return urls;
}
function orbitsActive() { return activeLayers().some((l) => l.tle || l.tle_sets); }
function satAt(rec, date) {
  const pv = satellite.propagate(rec, date);
  if (!pv || !pv.position) return null;
  const g = satellite.eciToGeodetic(pv.position, satellite.gstime(date));
  const v = pv.velocity ? Math.hypot(pv.velocity.x, pv.velocity.y, pv.velocity.z) : 0;
  return { lat: g.latitude, lon: g.longitude / DEG, h: g.height, v };
}
// A track as one unbroken screen path: longitudes are unwrapped (no jump where the
// map wraps), and the path is drawn once per world copy that reaches the screen.
function unwrapTrack(pts) {
  const w = worldPx(), xy = [];
  let shift = 0, prev = null;
  for (const p of pts) {
    let x = lonToX(p.lon) + shift;
    if (prev !== null) { while (x - prev > w / 2) { x -= w; shift -= w; } while (prev - x > w / 2) { x += w; shift += w; } }
    xy.push([x, latToY(p.lat)]); prev = x;
  }
  let lo = Infinity, hi = -Infinity;
  for (const [x] of xy) { lo = Math.min(lo, x); hi = Math.max(hi, x); }
  const offs = [];
  for (let k = Math.floor((layout.mapX - hi) / w); k <= Math.ceil((layout.mapX + layout.mapW - lo) / w); k++) offs.push(k * w);
  return { xy, offs };
}
function tracePath(c, xy, off) { c.beginPath(); xy.forEach(([x, y], i) => (i ? c.lineTo(x + off, y) : c.moveTo(x + off, y))); }
// casing: opacity (0..1) of a dark edge under the line, so it stays readable over
// light map colours; 0 = none
function drawTrack(c, pts, color, width, dash, casing) {
  if (pts.length < 2) return;
  const { xy, offs } = unwrapTrack(pts);
  dash = dash || [];
  const dots = dash.length === 2 && dash[0] === 0;          // round dots: zero-length dashes with round caps
  if (dots) { width = Math.max(3, width * 1.8); dash = [0, width * 2.2]; }
  c.lineJoin = "round"; c.lineCap = dash.length && !dots ? "butt" : "round"; c.setLineDash(dash);
  if (casing > 0) {
    c.strokeStyle = `rgba(0,0,0,${casing})`; c.lineWidth = width + strokeW(2);
    for (const off of offs) { tracePath(c, xy, off); c.stroke(); }
  }
  c.strokeStyle = color; c.lineWidth = width;
  for (const off of offs) { tracePath(c, xy, off); c.stroke(); }
  c.setLineDash([]); c.lineJoin = "miter"; c.lineCap = "butt";
}
const casingOf = (id) => (sty(id, "casing") ? 0.6 * sty(id, "opacity") / 100 : 0);
// Footprint: the ground from which the satellite is above `minElev` degrees of
// elevation (0 = the full horizon circle; higher = the smaller, usable circle).
function drawFootprint(c, p, sid, scale) {
  const R = 6371, e = sty(sid, "minElev") * DEG;
  const ang = Math.acos((R / (R + p.h)) * Math.cos(e)) - e;
  if (!(ang > 0)) return;
  const pts = [];
  for (let i = 0; i <= 72; i++) {
    const b = (i / 72) * 2 * Math.PI;
    const lat = Math.asin(Math.sin(p.lat) * Math.cos(ang) + Math.cos(p.lat) * Math.sin(ang) * Math.cos(b));
    const lon = p.lon * DEG + Math.atan2(Math.sin(b) * Math.sin(ang) * Math.cos(p.lat), Math.cos(ang) - Math.sin(p.lat) * Math.sin(lat));
    pts.push({ lat, lon: mod(lon / DEG + 180, 360) - 180 });
  }
  if (sty(sid, "fillOpacity") > 0) {
    c.fillStyle = styA(sid, "color", "fillOpacity");
    const { xy, offs } = unwrapTrack(pts);
    for (const off of offs) { tracePath(c, xy, off); c.closePath(); c.fill(); }
  }
  if (sty(sid, "width") > 0) drawTrack(c, pts, styA(sid, "color", "opacity"), sty(sid, "width") * scale, styDash(sid), casingOf(sid));
}
const trackCache = {};          // per satellite: minute-aligned positions, recomputed once a minute
function track(s, t, fromMin, toMin) {
  const minute = Math.floor(t.getTime() / 60000);
  const key = s.name + "|" + s.rec.satnum;
  let tc = trackCache[key];
  if (!tc || tc.minute !== minute) {
    tc = trackCache[key] = { minute, pts: {} };
    for (let m = -600; m <= 95; m++) { const q = satAt(s.rec, new Date((minute + m) * 60000)); if (q) tc.pts[m] = q; }
  }
  const out = [];
  for (let m = fromMin; m <= toMin; m++) if (tc.pts[m]) out.push(tc.pts[m]);
  return out;
}
function drawSatellites(c, t) {
  const sats = satList();
  const scale = Math.max(0.8, layout.mapW / 1920);
  for (const s of sats) {
    const cfg = S.sats[s.key] || {};
    const p = satAt(s.rec, t);
    if (!p) continue;
    c.globalAlpha = s.op;
    const st = (part) => "sat." + s.key + "." + part;          // styles.js elements
    if (cfg.trail > 0 && sty(st("trail"), "width") > 0)
      drawTrack(c, [...track(s, t, -cfg.trail, 0), p], styA(st("trail"), "color", "opacity"), sty(st("trail"), "width") * scale, styDash(st("trail")), casingOf(st("trail")));
    if (cfg.future && sty(st("future"), "width") > 0)
      drawTrack(c, [p, ...track(s, t, 1, 95)], styA(st("future"), "color", "opacity"), sty(st("future"), "width") * scale, styDash(st("future")), casingOf(st("future")));
    if (cfg.footprint) drawFootprint(c, p, st("footprint"), scale);
    const x = lonToX(p.lon), y = latToY(p.lat), r = sty(st("marker"), "size") * scale;
    if (r > 0) {
      c.beginPath(); iconPath(c, sty(st("marker"), "shape"), x, y, r, 0);
      c.fillStyle = sty(st("marker"), "color"); c.fill(); c.lineWidth = strokeW(1.5); c.strokeStyle = "#111"; c.stroke();
    }
    c.textAlign = "left"; c.textBaseline = "middle";
    let label = cfg.name ? s.name.replace(/\s*\(.*\)$/, "") : "";
    if (cfg.info) label += (label ? "  " : "") + Math.round(p.h * 0.621371) + " mi · " + Math.round(p.v * 2236.94).toLocaleString() + " mph";
    const ts = sty(st("label"), "textSize");
    if (label && ts > 0) {
      c.font = `600 ${Math.round(ts * scale)}px ${fontCSS()}`;
      if (sty(st("label"), "outline")) { c.lineWidth = strokeW(3); c.strokeStyle = "rgba(0,0,0,0.75)"; c.strokeText(label, x + r + 4, y); }
      c.fillStyle = sty(st("label"), "textColor"); c.fillText(label, x + r + 4, y);
    }
    c.globalAlpha = 1;
  }
}

// ---------- analemma, markers ----------
// The analemma's sizes key off the viewport height against a 2160 px reference (not the map's width), so it is
// the same physical size on any 4K 16:9 screen as before (identical at 3840 x 2160, where the map was 3840 px
// wide) and stays proportionate on other aspect ratios and in Mechanical mode. The sun marker (on by default)
// keeps its signed-off mapW / 260 size.
const SKY_REF_H = 2160;
function skyScale() { return Math.max(0.8, 2 * layout.vh / SKY_REF_H); }       // was mapW / 1920 (= 2 at 3840 wide)
// The sun's place at this time of day on every day of the year: one closed stroked figure-eight (drawn once per
// world copy, longitudes unwrapped), the first of each month as a tick, and a ring on today's position.
function drawAnalemma(c, t) {
  const y0 = t.getUTCFullYear(), days = Math.round((Date.UTC(y0 + 1, 0, 1) - Date.UTC(y0, 0, 1)) / 86400000);
  const base = Date.UTC(y0, 0, 1, t.getUTCHours(), t.getUTCMinutes());
  const scale = skyScale(), dot = sty("analemma", "size"), col = styA("analemma", "color", "opacity");
  const pts = [], month = [];
  for (let d = 0; d < days; d++) {
    const at = new Date(base + d * 86400000), s = sunPosition(at);
    pts.push({ lat: s.lat, lon: s.lon / DEG });
    if (at.getUTCDate() === 1) month.push(d);
  }
  const { xy, offs } = unwrapTrack(pts);
  c.strokeStyle = col; c.fillStyle = col; c.lineWidth = strokeW(1.5 * dot);
  c.beginPath();
  for (const off of offs) { xy.forEach(([x, y], i) => (i ? c.lineTo(x + off, y) : c.moveTo(x + off, y))); c.closePath(); }
  c.stroke();
  for (const off of offs) for (const d of month) { c.beginPath(); c.arc(xy[d][0] + off, xy[d][1], 2 * dot * scale, 0, 2 * Math.PI); c.fill(); }
  const now = sunPosition(t);                                      // today, on the figure: a ring the sun marker sits in
  c.beginPath(); c.arc(lonToX(now.lon / DEG), latToY(now.lat), 4 * dot * scale, 0, 2 * Math.PI);
  c.lineWidth = strokeW(dot); c.stroke();
}
function drawSunMarker(c, sun) {
  const x = lonToX(sun.lon / DEG), y = latToY(sun.lat), r = Math.max(6, layout.mapW / 260) * sty("sun", "scale") / 100;
  const h = sty("sun", "color"), mix = (f, a) => tint(h, f, a);
  const grd = c.createRadialGradient(x, y, 0, x, y, r * 2.6);
  grd.addColorStop(0, mix(0.6, 1)); grd.addColorStop(0.35, mix(0, 0.9)); grd.addColorStop(1, mix(0, 0));
  c.fillStyle = grd; c.beginPath(); c.arc(x, y, r * 2.6, 0, 2 * Math.PI); c.fill();
}
function drawMoonGlyph(c, x, y, r, m) {
  c.save();
  c.beginPath(); c.arc(x, y, r, 0, 2 * Math.PI); c.fillStyle = "#1b2233"; c.fill();
  // lit part: half disc + terminator ellipse
  const k = 1 - 2 * m.illum;                       // +1 new ... -1 full
  c.beginPath();
  const right = m.waxing;                          // northern-hemisphere view
  c.arc(x, y, r, -Math.PI / 2, Math.PI / 2, !right);
  c.ellipse(x, y, Math.abs(k) * r, r, 0, Math.PI / 2, -Math.PI / 2, (k > 0) === right);
  c.fillStyle = "#f2efe2"; c.fill();
  c.beginPath(); c.arc(x, y, r, 0, 2 * Math.PI); c.strokeStyle = "rgba(255,255,255,0.35)"; c.lineWidth = strokeW(1); c.stroke();
  c.restore();
}
function drawPin(c, lat, lon, label, color) {
  const x = lonToX(lon), y = latToY(lat * DEG), base = Math.max(0.8, layout.mapW / 1920), s = base * sty("pin.marker", "scale") / 100;
  c.beginPath(); c.moveTo(x, y); c.arc(x, y - 11 * s, 6 * s, Math.PI * 0.8, Math.PI * 0.2); c.closePath();
  c.fillStyle = color; c.fill(); c.lineWidth = strokeW(1.2); c.strokeStyle = "#111"; c.stroke();
  c.beginPath(); c.arc(x, y - 11 * s, 2.2 * s, 0, 2 * Math.PI); c.fillStyle = "#111"; c.fill();
  const ts = sty("pin.label", "textSize");
  if (label && ts > 0) {
    c.font = `600 ${Math.round(ts * base)}px ${fontCSS()}`;
    c.textAlign = "left"; c.textBaseline = "middle";
    if (sty("pin.label", "outline")) { c.lineWidth = strokeW(3); c.strokeStyle = "rgba(0,0,0,0.75)"; c.strokeText(label, x + 8 * s, y - 11 * s); }
    c.fillStyle = sty("pin.label", "textColor"); c.fillText(label, x + 8 * s, y - 11 * s);
  }
}
function drawSky(c, t, sun, moon) {
  if (S.analemma) drawAnalemma(c, t);
  if (moonOn()) {
    const r = Math.max(7, layout.mapW / 220) * sty("moon.glyph", "scale") / 100;
    drawMoonGlyph(c, lonToX(moon.lon / DEG), latToY(moon.lat), r, moon);
  }
  if (S.sun) drawSunMarker(c, sun);
  drawSatellites(c, t);
  const hex = (v, d) => (/^#[0-9a-f]{6}$/i.test(v || "") ? v : d);      // colours come from settings: check them
  if (S.home && SITE.home && isFinite(SITE.home.lat)) drawPin(c, +SITE.home.lat, +SITE.home.lon, SITE.home.name || "Home", hex(SITE.home.color, "#ffcc55"));
  if (S.pins) for (const p of S.customPins || []) if (isFinite(p.lat) && isFinite(p.lon)) drawPin(c, +p.lat, +p.lon, p.label, hex(p.color, "#6ecbff"));
}

// drawn after the map clip is lifted, so it can sit beside the clocks over the side bars
function drawCallsign(c) {
  if (!callsignOn()) return;
  const s = Math.max(0.8, layout.mapW / 1920) * (0.6 + S.callsignSize * 0.35);
  const px = Math.round(34 * s);
  c.font = `600 ${px}px ${fontCSS()}`;
  const { x, y, align, base } = callsignSpot();
  c.textAlign = align; c.textBaseline = base;
  const text = S.callsignSlashZero ? SITE.callsign.replace(/0/g, "Ø") : SITE.callsign;    // ham style: Ø for zero
  c.save(); styShadowCanvas(c, "callsign", s);
  if (sty("callsign", "outline")) { c.lineWidth = Math.max(strokeW(3), px * 0.1); c.strokeStyle = "rgba(0,0,0,0.45)"; c.strokeText(text, x, y); c.shadowColor = "transparent"; }
  c.fillStyle = /^#[0-9a-f]{6}$/i.test(S.callsignColor || "") ? S.callsignColor : "#ffffff"; c.fillText(text, x, y);
  c.restore();
}

// Callsign placement: a screen edge or corner (S.callsignPos) plus a fine offset in
// pixels of a 1920 x 1080 screen (S.callsignX right, S.callsignY down). Bottom centre,
// the default, puts its baseline on the clocks' bottom line, so the callsign and the
// clock / date text end at the same height; the bottom corners stack it just above
// that side's clock, the top ones just below the time band. With the clocks moved to the
// top (S.clockPos) the top corners sit below them, and with the clocks at the top or middle
// the bottom corners and bottom centre keep the place the clocks would have at the bottom.
const CALL_POS = { tl: ["left", "top"], tc: ["center", "top"], tr: ["right", "top"],
                   bl: ["left", "bottom"], bc: ["center", "bottom"], br: ["right", "bottom"] };
let callBase = { key: "", d: null };
// y of the baseline of the left clock's last text line, where the clocks stand at the bottom
// (the measure is its distance from the block's bottom edge, which does not depend on where
// the block is; the block's bottom edge at the bottom is 1.4vh up from the screen's)
function clockBaseline() {
  const key = [layout.vw, layout.vh, S.utc, JSON.stringify([S.styles["clock.local"], S.styles["clock.utc"]])].join("|");
  const atBottom = layout.vh * (1 - 0.014);
  if (callBase.key === key && callBase.d !== null) return atBottom + callBase.d;
  const lines = [...$("clock-left").children].filter((e) => e.textContent);
  if (!lines.length) return null;                       // clocks not drawn yet
  const probe = document.createElement("span");
  probe.style.cssText = "display:inline-block;width:0;height:0;vertical-align:baseline";
  lines[lines.length - 1].appendChild(probe);
  const d = probe.getBoundingClientRect().top - $("clock-left").getBoundingClientRect().bottom;
  probe.remove();
  callBase = { key, d };
  return atBottom + d;
}
// Mechanical mode: the edges are the map's (the film margin below holds the instruments)
function mechCallsignSpot(h, v) {
  const mg = layout.vw * 0.012 + mechRoll().E, vm = layout.vh * 0.026;      // clear of the ends of the film where it curves away, and of the perforations beyond the gate's edge
  const x = h === "left" ? layout.mapX + mg : h === "right" ? layout.mapX + layout.mapW - mg : layout.mapX + layout.mapW / 2;
  let y, base;
  if (v === "top") { y = layout.mapY + vm; base = "top"; }
  else { y = layout.mapY + layout.mapH - vm; base = "alphabetic"; }
  return { x: x + (+S.callsignX || 0) * layout.vw / 1920, y: y + (+S.callsignY || 0) * layout.vh / 1080, align: h, base };
}
function callsignSpot() {
  const [h, v] = CALL_POS[S.callsignPos] || CALL_POS.bc;
  if (isMech() && layout.mech) return mechCallsignSpot(h, v);
  const margin = layout.vw * 0.012;                     // the clocks' own side margin (1.2vw)
  let x = h === "left" ? margin : h === "right" ? layout.vw - margin : layout.vw / 2, y, base;
  const clockAt = S.clockPos === "top" || S.clockPos === "middle" ? S.clockPos : "bottom";
  const side = $(h === "left" ? "clock-left" : "clock-right");
  if (v === "top") {
    y = layout.header + layout.vh * 0.012; base = "top";
    if (h !== "center" && clockAt === "top") y = side.getBoundingClientRect().bottom + layout.vh * 0.008;
  }
  else if (h === "center" || clockAt !== "bottom") { y = clockBaseline() ?? layout.vh * 0.975; base = "alphabetic"; }
  else { y = side.getBoundingClientRect().top - layout.vh * 0.008; base = "alphabetic"; }
  x += (+S.callsignX || 0) * layout.vw / 1920;
  y += (+S.callsignY || 0) * layout.vh / 1080;
  return { x, y, align: h, base };
}

// moon phase panel (layer lunar-phase)
function skyLegends(left, right) {
  if (!layerOn(LID.lunarPhase) || !S.legends) return;
  const m = moonPosition(now());
  const box = el("div", "legend moonbox");
  box.appendChild(el("div", "lg-title", "Moon"));
  const cv = el("canvas"); cv.width = 96; cv.height = 96;
  drawMoonGlyph(cv.getContext("2d"), 48, 48, 44, m);
  box.appendChild(cv);
  box.appendChild(el("div", "lg-unit", phaseName(m) + " · " + Math.round(m.illum * 100) + "% lit"));
  left.prepend(box);
}

// ISS camera streams (layer iss-cameras): picture-in-picture video in a corner. The engine
// finds NASA's current ISS streams (l.streams: hd, live); S.pipStream picks one, or both in turn.
const PIP_CORNER = { br: ["right", "bottom"], bl: ["left", "bottom"], tr: ["right", "top"], tl: ["left", "top"] };
// With S.pipStream "swap" the picture changes stream every PIP_SWAP_MIN minutes of wall-clock
// time, so one stream sitting on NASA's loss-of-signal card (or frozen) is never on screen
// for long, and every display swaps at the same moment. Nothing looks at the picture itself.
const PIP_SWAP_MIN = 10;
function pipFeed(streams, choice, ms) {
  const have = ["hd", "live"].filter((k) => streams[k]);
  if (choice === "swap" && have.length === 2) return have[Math.floor(ms / (PIP_SWAP_MIN * 60000)) % 2];
  return streams[choice] ? choice : have[0];
}
function updatePip() {
  const l = MAN && MAN.layers[LID.issCameras];
  const want = layerOn(LID.issCameras) && l && (l.embed || (l.config && l.config.embed));
  let f = $("pip");
  if (!want) { if (f) f.remove(); PIPH.src = null; return; }
  const st = l.streams || {}, feedKey = pipFeed(st, S.pipStream, Date.now()), feed = st[feedKey];
  const frames = S.pipPlayer === "frames";    // stills from the server instead of the video player (pipFrame)
  if (f && (f.firstChild && f.firstChild.tagName === "IMG") !== frames) { f.remove(); f = null; }
  if (!f) {                                   // the video over a small caption tab
    f = el("div", "pip");
    f.id = "pip";
    const v = document.createElement(frames ? "img" : "iframe");
    if (frames) v.alt = "Live view from the International Space Station";
    else {
      v.allow = "autoplay; encrypted-media"; v.title = "Live view from the International Space Station";
      v.addEventListener("load", () => { if (PIPH.src && v.dataset.src === PIPH.src) PIPH.loaded = true; });
    }
    f.append(v, el("div", "pip-note", "ISS live · NASA"));          // the NASA credit, as a small label on the picture's corner
    const night = el("div", "pip-night"); night.hidden = true; f.append(night);   // orbital night label (pipNight)
    if (frames) { const stale = el("div", "pip-stale"); stale.hidden = true; f.append(stale); }   // "No new picture for N min" (pipStale)
    $("stage").appendChild(f);
    PIPH.src = null;                           // a new frame: the check starts over
  }
  const v = f.firstChild;
  if (frames) {
    if (!feed) { f.style.display = "none"; return; }
    f.style.display = "";
    if (v.dataset.feed !== feedKey) { v.dataset.feed = feedKey; PIPF.key = null; PIPF.at = Date.now(); pipFrame(); }   // a new feed: fetch its picture now
  } else {
  const src = pipHealthOn() ? pipPick(l, st) : (feed && feed.embed) || l.embed || l.config.embed;
  // the source comes from the manifest: only an https page is loaded (never javascript:, data: or plain http); anything else leaves the box empty and hidden
  let safe = false;
  try { safe = new URL(src).protocol === "https:"; } catch (e) { /* not a URL */ }
  if (!safe) { v.removeAttribute("src"); delete v.dataset.src; f.style.display = "none"; return; }
  f.style.display = "";
  // no referrerPolicy here: the video host refuses an embed that sends no referrer (player error 153)
  if (v.dataset.src !== src) { v.src = src; v.dataset.src = src; }
  }
  f.style.opacity = (opacityOf(LID.issCameras) / 100).toFixed(2);
  const w = Math.min(60, Math.max(10, +S.pipSize || 26)), [x, y] = PIP_CORNER[S.pipCorner] || PIP_CORNER.br;
  Object.assign(f.style, { width: w + "vw", left: "", right: "", top: "", bottom: "" });
  const inMech = isMech() && layout.mech;
  f.style[x] = inMech ? (x === "left" ? layout.mapX : layout.vw - layout.mapX - layout.mapW) + 12 + mechRoll().E + "px" : "1vw";   // Mechanical mode: inside the map
  // The free span (lo..hi, px from the top) on this side: under the time band, over the
  // credits line, and clear of this side's clock wherever the clocks are. A top corner starts
  // just below the band (or the clock), a bottom corner ends just above the clock (or the credits).
  const vh = window.innerHeight, gap = 0.008 * vh, ck = $(x === "left" ? "clock-left" : "clock-right").getBoundingClientRect();
  const at = S.clockPos === "top" || S.clockPos === "middle" ? S.clockPos : "bottom";
  let lo = layout.header + 12, hi = texCredit && creditBox ? creditBox[1] - gap : vh * (1 - 0.014);
  if (inMech) { lo = layout.mapY + 12; hi = layout.mapY + layout.mapH - 12; }
  else if (at === "bottom") { if (y === "bottom") hi = ck.top - gap; }
  else if (at === "top") lo = Math.max(lo, ck.bottom + gap);
  else if (y === "top") hi = Math.min(hi, ck.top - gap);              // clocks in the middle: the top corner ends above them,
  else lo = Math.max(lo, ck.bottom + gap);                            // the bottom corner starts below them
  const ro = $("active-layers"), rr = ro && !ro.hidden && ro.getBoundingClientRect();    // the active-layers readout (layers.js) sits
  if (rr && rr.height && x === "right" && y === "bottom") hi = Math.min(hi, rr.top - gap);  // bottom-right: the picture stays above it
  if (y === "top") { f.style.top = Math.round(lo) + "px"; f.style.bottom = "auto"; }   // (the stylesheet's bottom would stretch the box)
  else f.style.bottom = Math.round(vh - hi) + "px";
  for (let i = 0, ww = w; i < 4 && ww > 10; i++) {                    // too tall for the span: shrink it (not below 10% of the width)
    const h = f.offsetHeight;
    if (h <= hi - lo || h <= 0) break;
    f.style.width = (ww = Math.max(10, ww * (hi - lo) / h - 0.1)).toFixed(1) + "vw";
  }
  pipNight();
}

// The "frames" player (S.pipPlayer): a still of the chosen NASA stream from this server (deploy/isscam keeps
// /isscam/hd.jpg and live.jpg, a new one about every 60 s: roughly one "view bubble", the stretch of Earth the
// station can see at once). The picture is checked cheaply every PIP_CHECK_MS (a HEAD request: Last-Modified
// and Content-Length); only when it really changed is the new picture downloaded, off-screen, and then
// cross-faded in over PIP_FADE_MS with a plain opacity transition between two stacked images. The old one is
// dropped after the fade. Nothing here touches the map. For screens whose browser downloads the video but
// draws it as a solid black box (a UC Cast's Android WebView): no video decoder is used.
const PIP_CHECK_MS = 15000, PIP_FADE_MS = 2000, PIP_STALE_MS = 240000;   // check, fade, "no new picture" after 4 min
const PIPF = { key: null, at: 0, fade: null, loading: null };         // key: the picture on screen (Last-Modified + length)
function pipHead(url, done) {                 // done({ key, mod, date }) or done(null) when the picture cannot be read
  const x = new XMLHttpRequest();
  x.open("HEAD", url);
  x.setRequestHeader("Cache-Control", "no-cache");
  x.timeout = 10000;
  x.onload = () => {
    const lm = x.getResponseHeader("Last-Modified"), mod = Date.parse(lm), date = Date.parse(x.getResponseHeader("Date"));
    done(x.status === 200 && lm ? { key: lm + "|" + (x.getResponseHeader("Content-Length") || ""), mod: isNaN(mod) ? null : mod, date: isNaN(date) ? null : date } : null);
  };
  x.onerror = x.ontimeout = () => done(null);
  x.send();
}
function pipStale(f, ageMs) {                 // the picture is older than a few intervals: say so, in the corner
  const n = f.querySelector(".pip-stale");
  if (!n) return;
  if (ageMs > PIP_STALE_MS) { n.textContent = "No new picture for " + Math.round(ageMs / 60000) + " min"; n.hidden = false; }
  else n.hidden = true;
}
function pipShow(f, n) {                      // n: a loaded Image; the first picture appears at once, later ones fade in
  if (PIPF.fade) PIPF.fade();                  // a fade still running ends at once
  const old = f.firstChild;
  n.alt = old.alt; n.dataset.feed = old.dataset.feed;
  if (!old.src) { old.src = n.src; return; }
  n.className = "pip-fade";
  f.insertBefore(n, old.nextSibling);
  void n.offsetWidth;                          // lay the faded-out picture out before it is faded in
  n.className = "pip-fade pip-in";
  let timer = 0;
  const end = () => {
    clearTimeout(timer); PIPF.fade = null;
    n.className = "";
    if (old.parentNode === f) f.removeChild(old);
  };
  PIPF.fade = end;
  n.addEventListener("transitionend", end);    // not a 2 s timer: a slow screen starts the fade late, and the box would go blank
  timer = setTimeout(end, PIP_FADE_MS + 8000);  // (the browser never said so: finish anyway)
}
function pipFrame() {
  const f = $("pip"), v = f && f.firstChild;
  if (!v || v.tagName !== "IMG" || !v.dataset.feed) return;
  const feed = v.dataset.feed, url = "/isscam/" + feed + ".jpg";
  if (PIPF.loading && PIPF.loading.feed === feed && Date.now() - PIPF.loading.t < 60000) return;   // a download is still running
  pipHead(url, (h) => {
    const cur = $("pip"), cv = cur && cur.firstChild;
    if (!cv || !cv.dataset || cv.dataset.feed !== feed) return;            // the feed changed or the box went away meanwhile
    const now = Date.now();
    pipStale(cur, h && h.mod !== null ? (h.date || now) - h.mod : now - PIPF.at);
    if (!h || h.key === PIPF.key) return;                                  // unreadable, or the picture already shown
    const n = new Image();
    PIPF.loading = { feed, t: now };
    n.onerror = () => { PIPF.loading = null; };
    n.onload = () => {
      PIPF.loading = null;
      const c = $("pip"), fv = c && c.firstChild;
      if (!fv || !fv.dataset || fv.dataset.feed !== feed) return;
      PIPF.key = h.key; PIPF.at = Date.now();
      pipShow(c, n);
    };
    n.src = url + "?v=" + encodeURIComponent(h.key);
  });
}
setInterval(pipFrame, PIP_CHECK_MS);

// Orbital night: for about 35 of every 92 minutes the ISS is in Earth's shadow and both NASA cameras send a
// near-black picture, which on a wall display looks like a broken player. The box then says so, with the
// minutes to orbital sunrise. Shadow test: the station is behind the Earth (away from the sun) and within one
// Earth radius of the Earth-sun line (cylindrical shadow; the penumbra is under a minute wide).
const EARTH_R_KM = 6371;
function issRec() {
  const s = satList().find((x) => x.key === "iss" || /^ISS\b|ZARYA/.test(x.name));
  return s ? s.rec : null;
}
function issInShadow(rec, date) {
  const pv = satellite.propagate(rec, date);
  if (!pv || !pv.position) return null;
  const p = pv.position, sp = sunPosition(date);                 // sp.lat = declination, sp.ra (radians)
  const s = { x: Math.cos(sp.lat) * Math.cos(sp.ra), y: Math.cos(sp.lat) * Math.sin(sp.ra), z: Math.sin(sp.lat) };
  const d = p.x * s.x + p.y * s.y + p.z * s.z;                   // km along the sun direction (both in the equatorial frame)
  if (d > 0) return false;
  return Math.hypot(p.x - d * s.x, p.y - d * s.y, p.z - d * s.z) < EARTH_R_KM;
}
function issNight(date) {                     // null = unknown (no orbit data), else { dark, sunriseMin }
  let rec = null;
  try { rec = typeof satellite !== "undefined" ? issRec() : null; } catch (e) { /* no orbit data yet */ }
  if (!rec) return null;
  const t = date.getTime(), dark = issInShadow(rec, date);
  if (dark === null) return null;
  if (!dark) return { dark: false };
  for (let m = 0.5; m <= 60; m += 0.5) if (issInShadow(rec, new Date(t + m * 60000)) === false) return { dark: true, sunriseMin: Math.ceil(m) };
  return { dark: true, sunriseMin: null };
}
function pipNight() {
  const f = $("pip"), n = f && f.querySelector && f.querySelector(".pip-night");
  if (!n) return;
  const st = issNight(new Date());
  if (!st || !st.dark) { n.hidden = true; return; }
  n.textContent = "Orbital night: the ISS is in Earth's shadow" + (st.sunriseMin ? "\nDaylight in " + st.sunriseMin + " min" : "");
  n.hidden = false;
}
setInterval(pipNight, 20000);
// Down-stream check (URL ?pipcheck=1; off by default, so the picture behaves exactly as before until the owner turns
// it on). The page cannot look inside the cross-origin video, and the player's own state-message API is not used
// (an earlier stall watchdog built on it was removed on purpose: test_web_settings checks it stays gone). What is
// left: the engine's verdict (the layer's fetch failing = NASA lists no ISS stream live: nothing is shown), and
// the iframe's load event. Only the load timeout does the work: a stream whose page has not loaded within
// PIP_LOAD_MS is skipped for PIP_RETRY_MS and the manifest's next stream shown; with none left the frame is hidden
// until a retry is due. An iframe fires no "error" event for a network or HTTP failure (an error page still fires
// "load"), so no error listener is kept. A page that loads but shows the player's error card, an HTTP error
// page, or a frozen picture is NOT caught (no signal for it).
const PIP_LOAD_MS = 30000, PIP_RETRY_MS = 10 * 60000;
const PIPH = { src: null, t0: 0, loaded: false, bad: {} };           // bad: stream url -> retry time
function pipNow() { return Date.now(); }
function pipHealthOn() { return PARAMS.get("pipcheck") === "1"; }
function pipDrop() { if (PIPH.src) PIPH.bad[PIPH.src] = pipNow() + PIP_RETRY_MS; PIPH.src = null; }
function pipPick(l, st) {                     // the stream url to show now, or null for nothing
  const t = pipNow();
  if (fetchFailing(l)) { PIPH.src = null; return null; }
  if (PIPH.src && !PIPH.loaded && t - PIPH.t0 > PIP_LOAD_MS) pipDrop();
  for (const [u, at] of Object.entries(PIPH.bad)) if (t >= at) delete PIPH.bad[u];
  const first = pipFeed(st, S.pipStream, Date.now());
  const urls = [first, ...["hd", "live"].filter((k) => k !== first)].filter((k) => st[k] && st[k].embed).map((k) => st[k].embed);
  if (!urls.length) urls.push(l.embed || l.config.embed);
  const want = urls.find((u) => !PIPH.bad[u]) || null;
  if (want !== PIPH.src) Object.assign(PIPH, { src: want, t0: t, loaded: false });
  return want;
}
setInterval(updatePip, 3000);
