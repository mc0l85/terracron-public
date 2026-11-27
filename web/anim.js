// Animations, all drawn client-side from engine assets:
//  timelapse — frame textures cycled in the WebGL pass (precip-radar-loop)
//  flow      — particles advected through a u/v field on the #anim canvas (wind-streamlines, ocean-currents)
//  strikes   — lightning flashes replayed from recent strike points (lightning-loop)
//  ripples   — expanding rings around recent quakes (quake-ripples, uses earthquakes' points)
"use strict";

const animCanvas = $("anim");
const actx = animCanvas.getContext("2d");
const FIELDS = {};              // field url -> {w, h, u: Float32Array, v, ok: Uint8Array} | "loading"
let particles = {};             // layer id -> [{x, y, age}]
let flashes = [];               // [{x, y, t0}]
let lastReplay = {};            // layer id -> replay time (unix s)
const REPLAY_MS = 20000;        // a strike window is replayed over 20 s

function animOf(l) { return l.anim || null; }
function animUrls(l) {
  const a = animOf(l), out = [];
  if (a && a.type === "timelapse") for (const f of a.frames) out.push(f.image);
  if (a && a.type === "strikes" && a.points) out.push(a.points);
  if (a && a.type === "flow" && a.field) loadField(a.field);
  if (l.id === LID.quakeRipples && MAN && MAN.layers[LID.earthquakes] && MAN.layers[LID.earthquakes].points) out.push(MAN.layers[LID.earthquakes].points);
  return out;
}
function animFrameUrl(l) {
  const a = animOf(l);
  if (!a || a.type !== "timelapse" || !a.frames.length) return null;
  const loaded = a.frames.filter((f) => LTEX[f.image]);
  if (loaded.length < a.frames.length) return loaded.length ? loaded[loaded.length - 1].image : null;
  const cycle = a.frames.length * a.frame_ms + (a.hold_ms || 0);
  const idx = Math.min(a.frames.length - 1, Math.floor((Date.now() % cycle) / a.frame_ms));
  return a.frames[idx].image;
}
function animActive() {
  if (fadesRunning()) return true;                         // layers.js: a layer easing in or out wants full frame rate
  return activeLayers().some((l) => (l.anim && ["timelapse", "flow", "strikes"].includes(l.anim.type)) || l.id === LID.quakeRipples);
}
function resetAnimations() {
  particles = {}; flashes = [];
  actx.setTransform(1, 0, 0, 1, 0, 0);
  actx.clearRect(0, 0, animCanvas.width, animCanvas.height);
}

// ---------- flow fields ----------
function loadField(url) {
  if (FIELDS[url]) return;
  FIELDS[url] = "loading";
  const img = new Image();
  img.onload = () => {
    const cv = document.createElement("canvas"); cv.width = img.width; cv.height = img.height;
    const cx = cv.getContext("2d", { willReadFrequently: true });
    cx.drawImage(img, 0, 0);
    const d = cx.getImageData(0, 0, img.width, img.height).data;
    const n = img.width * img.height, u = new Float32Array(n), v = new Float32Array(n), ok = new Uint8Array(n);
    for (let i = 0; i < n; i++) {
      u[i] = (d[i * 4] - 127.5) / 127.5; v[i] = (d[i * 4 + 1] - 127.5) / 127.5; ok[i] = d[i * 4 + 2] > 127 ? 1 : 0;
    }
    FIELDS[url] = { w: img.width, h: img.height, u, v, ok };
  };
  img.onerror = () => { delete FIELDS[url]; };
  img.src = url;
}
function sampleField(f, x, y) {               // screen px -> (u, v) in field units (-1..1) or null
  const wu = view.u0 + ((x - layout.mapX) / layout.mapW) * view.du;
  const wv = view.v0 + ((y - layout.mapY) / layout.mapH) * view.dv;
  const gx = mod(wu, 1) * f.w, gy = ((wv - V_TOP) / V_SPAN) * f.h;
  if (gy < 0 || gy >= f.h - 1) return null;
  const i = Math.floor(gy) * f.w + Math.floor(gx) % f.w;
  return f.ok[i] ? [f.u[i], f.v[i]] : null;
}
function stepFlow(l, a, dt) {
  const f = FIELDS[a.field];
  if (!f || f === "loading") return;
  const { mapX, mapY, mapW, mapH, dpr } = layout;
  const st = l.id === LID.windStreamlines ? "anim.wind" : "anim.currents";         // styles.js
  const want = Math.round((mapW * mapH) / (l.id === LID.windStreamlines ? 450 : 700) * sty(st, "density") / 100);
  let ps = particles[l.id] || (particles[l.id] = []);
  const spawn = () => ({ x: mapX + Math.random() * mapW, y: mapY + Math.random() * mapH, age: Math.random() * 80 });
  while (ps.length < want) ps.push(spawn());
  if (ps.length > want) ps.length = want;               // density turned down
  const k = (a.scale || 40) * gridScale() * 0.045 * dt;   // screen px per frame per (m/s) at 30 fps
  if (!(sty(st, "width") > 0)) return;
  actx.lineWidth = Math.max(1, dpr * sty(st, "width"));
  actx.strokeStyle = styA(st, "color", "opacity");
  actx.globalAlpha = drawnOp(l);                          // layers.js: eased in on arrival, out on switch-off
  actx.beginPath();
  for (let i = 0; i < ps.length; i++) {
    const p = ps[i];
    const s = sampleField(f, p.x, p.y);
    if (!s || p.age > 90) { ps[i] = spawn(); continue; }
    const nx = p.x + s[0] * k, ny = p.y - s[1] * k;
    actx.moveTo(p.x * dpr, p.y * dpr); actx.lineTo(nx * dpr, ny * dpr);
    p.x = nx; p.y = ny; p.age++;
    if (nx < mapX || nx > mapX + mapW || ny < mapY || ny > mapY + mapH) ps[i] = spawn();
  }
  actx.stroke();
  actx.globalAlpha = 1;
}

// ---------- lightning replay ----------
function stepStrikes(l, a, tNow) {
  const pts = LDATA[a.points];
  if (!Array.isArray(pts) || !pts.length) return;
  const { dpr } = layout;
  const win = a.window_s || 900;
  const end = Math.max(...pts.slice(-50).map((p) => p.t));
  const start = end - win;
  const replay = start + ((Date.now() % REPLAY_MS) / REPLAY_MS) * win;
  const prev = lastReplay[l.id] || replay;
  lastReplay[l.id] = replay;
  const op = drawnOp(l);
  actx.globalAlpha = 0.35 * op;
  actx.fillStyle = sty("anim.lightning", "fill");
  for (const p of pts) {
    const x = lonToX(p.lon), y = latToY(p.lat * DEG);
    actx.fillRect(x * dpr - dpr, y * dpr - dpr, 2 * dpr, 2 * dpr);
    if ((replay >= prev && p.t > prev && p.t <= replay) || (replay < prev && (p.t > prev || p.t <= replay))) flashes.push({ x, y, t0: performance.now() });
  }
  actx.globalAlpha = 1;
  if (flashes.length > 1500) flashes = flashes.slice(-1500);
}
function drawFlashes(op) {
  const nowp = performance.now(), { dpr } = layout;
  flashes = flashes.filter((f) => nowp - f.t0 < 600);
  for (const f of flashes) {
    const k = (nowp - f.t0) / 600;
    actx.globalAlpha = (1 - k) * op;
    actx.fillStyle = k < 0.25 ? "#ffffff" : sty("anim.lightning", "color");
    actx.beginPath(); actx.arc(f.x * dpr, f.y * dpr, (2 + k * (sty("anim.lightning", "size") - 2)) * dpr, 0, 2 * Math.PI); actx.fill();
  }
  actx.globalAlpha = 1;
}

// ---------- quake ripples (quake-ripples) ----------
function stepRipples(l, tNow) {
  const q = MAN && MAN.layers[LID.earthquakes];
  const pts = q && q.points && LDATA[q.points];
  if (!Array.isArray(pts)) return;
  const nowS = tNow.getTime() / 1000;
  const big = pts.filter((p) => p.mag >= 6 && nowS - p.t < 48 * 3600).sort((a, b) => b.t - a.t).slice(0, 5);
  const mid = pts.filter((p) => p.mag >= 4 && p.mag < 6).sort((a, b) => b.t - a.t).slice(0, 5);
  const { dpr } = layout, s = gridScale();
  const phase = (Date.now() % 3000) / 3000;
  if (!(sty("anim.ripples", "width") > 0)) return;
  actx.globalAlpha = drawnOp(l);
  for (const p of [...mid, ...big]) {
    const x = lonToX(p.lon), y = latToY(p.lat * DEG);
    const R = (40 + (p.mag - 4) * 45) * s * 2 * sty("anim.ripples", "scale") / 100;
    const col = sty("anim.ripples", p.mag >= 6 ? "color" : "fill");
    for (let i = 0; i < 3; i++) {
      const k = (phase + i / 3) % 1;
      actx.strokeStyle = tint(col, 0, (1 - k) * (p.mag >= 6 ? 0.9 : 0.8));
      actx.lineWidth = Math.max(1, sty("anim.ripples", "width") * dpr * (1 - k));
      actx.beginPath(); actx.arc(x * dpr, y * dpr, Math.max(1, k * R * dpr), 0, 2 * Math.PI); actx.stroke();
    }
  }
  actx.globalAlpha = 1;
}

// ---------- per-frame ----------
let lastStep = 0;
// The trail fade (destination-in at 0.92) never reaches zero on an 8-bit canvas: a faint ghost of every old trail
// stays for good. So the canvas is cleared outright every TRAIL_CLEAR_EVERY frames, and on every frame with nothing animated.
const TRAIL_CLEAR_EVERY = 120;
let trailFrame = 0;
function trailClear(frame, active) { return !active || frame % TRAIL_CLEAR_EVERY === 0; }
function stepAnimations(t, ts) {
  const dt = lastStep ? clamp((ts - lastStep) / (1000 / 30), 0.2, 3) : 1;
  lastStep = ts;
  const act = drawnLayers().filter((l) => (l.anim && ["flow", "strikes"].includes(l.anim.type)) || l.id === LID.quakeRipples);
  actx.setTransform(1, 0, 0, 1, 0, 0);
  trailFrame = (trailFrame + 1) % TRAIL_CLEAR_EVERY;
  const cleared = trailClear(trailFrame, act.length > 0);
  if (cleared) actx.clearRect(0, 0, animCanvas.width, animCanvas.height);
  if (!act.length) { if (flashes.length || Object.keys(particles).length) resetAnimations(); return; }
  if (!cleared) {              // fade trails: keep 92% of the previous frame
    actx.globalCompositeOperation = "destination-in";
    actx.fillStyle = "rgba(0,0,0,0.92)";
    actx.fillRect(0, 0, animCanvas.width, animCanvas.height);
    actx.globalCompositeOperation = "source-over";
  }
  actx.save();
  actx.beginPath();
  actx.rect(layout.mapX * layout.dpr, layout.mapY * layout.dpr, layout.mapW * layout.dpr, layout.mapH * layout.dpr);
  actx.clip();
  let strikeOp = 0;
  for (const l of act) {
    if (l.id === LID.quakeRipples) { stepRipples(l, t); continue; }
    if (l.anim.type === "flow") stepFlow(l, l.anim, dt);
    if (l.anim.type === "strikes") { stepStrikes(l, l.anim, t); strikeOp = Math.max(strikeOp, drawnOp(l)); }
  }
  if (strikeOp) drawFlashes(strikeOp);
  actx.restore();
}
