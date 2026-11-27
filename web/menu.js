// On-screen menu: "m" opens it; arrows + Enter drive it, so it works
// from a keyboard or a TV remote. It is the short list (schema.js quickSchema):
// profiles, map, layers; the full settings page's address and QR code are at the top.
"use strict";

const menu = $("menu"), list = $("menu-items");
let sel = 0;

// The settings address a phone can open. On a one-box kiosk the page itself is http://localhost, which
// means the phone, not this box: prefer the site's publicUrl, then the server's own LAN address.
const LOOPBACK = new Set(["localhost", "127.0.0.1", "[::1]"]);
function loopbackUrl(u) { try { return LOOPBACK.has(new URL(u).hostname); } catch (e) { return false; } }
function settingsUrl() {
  const base = SITE.publicUrl || (LOOPBACK.has(location.hostname) && SITE.lanUrl) || location.origin;
  return base.replace(/\/+$/, "") + "/control.html?display=" + DISPLAY;
}
function menuCtx() {
  return { S, SITE, SETS, MAN, presets: PRESETS, settingsUrl: settingsUrl(), run: {
    applyPreset, reload: () => location.reload(), refresh: fetchManifest,
    open: (u) => { location.href = u + (u.includes("?") ? "&" : "?") + "display=" + DISPLAY; },
    reset: () => { applySettings({ ...clone(DEFAULTS), set: SETS.default.set, mode: SETS.default.mode }); },
  } };
}
function items() { return quickSchema(menuCtx()); }
let qrFor = "";
function renderQR() {
  const page = settingsUrl(), box = $("menu-qr");
  // the write token, when this display knows one (live.js), rides in the fragment: the phone's settings
  // page stores it and the browser never sends a fragment to the server. ?qrtoken=0 on this display's
  // address keeps it out (anyone who sees the open menu can scan it; SECURITY.md); saves still use it.
  const qrTok = !/[?&]qrtoken=0(?:&|$)/.test((location && location.search) || "");
  const tok = qrTok && typeof writeToken === "function" ? writeToken() : "", url = page + (tok ? "#t=" + encodeURIComponent(tok) : "");
  if (!box || qrFor === url) return;
  if (loopbackUrl(page)) {                         // a QR for localhost would send the phone to itself
    const hint = el("div", null, "Set a Public URL in Settings to use the QR code");
    hint.style.cssText = "color:#111;font-size:0.8vw;line-height:1.3;padding:0.4vw;text-align:center";
    box.innerHTML = ""; box.append(hint); qrFor = url;
    return;
  }
  if (typeof qrcode !== "function") return;
  const q = qrcode(0, "M"); q.addData(url); q.make();
  box.innerHTML = q.createSvgTag({ cellSize: 4, margin: 2, scalable: true });
  qrFor = url;
}
function valueText(it) {
  if (it.type === "layer") { const o = opacityOf(it.id); const l = MAN && MAN.layers[it.id]; return o ? o + "%" + (l && isStale(l) ? " ⚠" : "") : "Off"; }
  if (it.type === "combo") return it.members.every((m) => opacityOf(m) > 0) ? "On" : "Off";
  if (it.type === "set") { const cur = S.layerSets[it.id] || it.options[0][0]; const o = it.options.find((x) => x[0] === cur); return o ? o[1] : cur; }
  if (it.type === "setmany") { const cur = S.layerSets[it.id]; return !Array.isArray(cur) || cur.includes(it.name) ? "On" : "Off"; }
  if (it.type === "band") return (S.hamBands || {})[it.band] === false ? "Off" : "On";
  if (it.type === "sat") return (S.sats[it.sat] || {})[it.field] ? "On" : "Off";
  if (it.type === "satrange") { const v = (S.sats[it.sat] || {})[it.field] || 0; return it.fmt ? it.fmt(v) : String(v); }
  if (it.type === "toggle") return S[it.key] ? "On" : "Off";
  if (it.type === "choice") { const o = it.options.find((x) => x[0] === S[it.key]); return o ? o[1] : String(S[it.key]); }
  if (it.type === "range") return it.fmt ? it.fmt(S[it.key]) : String(S[it.key]);
  if (it.type === "text") return S[it.key] || "—";
  if (it.type === "color") return S[it.key] || "";
  return "";
}
function renderMenu() {
  const its = items();
  if (!movable(its, sel)) sel = its.findIndex((x, i) => movable(its, i));
  list.innerHTML = "";
  its.forEach((it, i) => {
    const li = document.createElement("li");
    if (it.section) { li.className = "section"; li.textContent = it.section; list.appendChild(li); return; }
    if (it.type === "info") { li.className = "info"; li.textContent = it.label; list.appendChild(li); return; }
    if (i === sel) li.className = "sel";
    if (it.need) li.classList.add("need");
    const lab = el("span", null, it.label);
    if (it.need) lab.appendChild(el("small", null, it.need));    // why it has no visible effect right now
    li.appendChild(lab);
    if (it.type !== "action") li.appendChild(el("span", "val", valueText(it)));
    li.addEventListener("click", (e) => { sel = i; change(e.offsetX < li.clientWidth / 2 && it.type !== "action" ? -1 : 1, true); });
    list.appendChild(li);
    if (i === sel) li.scrollIntoView({ block: "nearest" });
  });
  $("menu-foot").textContent = `Display “${DISPLAY}” · settings ${serverOK ? "saved on the server" : "saved in this browser only"}.`;
  renderQR();
}
function movable(its, i) { return i >= 0 && i < its.length && !its[i].section && its[i].type !== "info"; }
function moveSel(d) {
  const its = items(); let i = sel;
  do { i += d; } while (i >= 0 && i < its.length && !movable(its, i));
  if (movable(its, i)) sel = i;
  renderMenu();
}
function cycle(options, cur, d) { const i = options.findIndex((x) => x[0] === cur); return options[mod(i + d, options.length)][0]; }
function change(d, enter) {
  const it = items()[sel]; if (!it || it.section || it.type === "info") return;
  const prevMode = S.timeMode;
  if (it.type === "action") { if (enter) it.run(); return; }
  else if (it.type === "layer") {
    const o = opacityOf(it.id);
    if (enter) S.layers[it.id] = o ? 0 : it.def;
    else S.layers[it.id] = o === 0 && d > 0 ? it.def : clamp(o + d * 10, 0, 100);
    if (!S.layers[it.id]) delete S.layers[it.id];
  } else if (it.type === "combo") {
    const on = !it.members.every((m) => opacityOf(m) > 0);
    for (const m of it.members) { if (on) S.layers[m] = layerDefault(m); else delete S.layers[m]; }
  } else if (it.type === "set") S.layerSets[it.id] = cycle(it.options, S.layerSets[it.id] || it.options[0][0], d);
  else if (it.type === "setmany") {
    const all = Object.keys(MAN.layers[it.id].sets);
    let cur = Array.isArray(S.layerSets[it.id]) ? S.layerSets[it.id] : all.slice();
    cur = cur.includes(it.name) ? cur.filter((n) => n !== it.name) : [...cur, it.name];
    S.layerSets[it.id] = cur;
  } else if (it.type === "band") { S.hamBands = S.hamBands || {}; S.hamBands[it.band] = S.hamBands[it.band] === false; }
  else if (it.type === "sat") { S.sats[it.sat] = S.sats[it.sat] || {}; S.sats[it.sat][it.field] = !S.sats[it.sat][it.field]; }
  else if (it.type === "satrange") {
    const v = (S.sats[it.sat] || {})[it.field] || 0;
    S.sats[it.sat][it.field] = it.min + mod(v - it.min + d * it.step, it.max - it.min + it.step);
  } else if (it.type === "toggle") S[it.key] = !S[it.key];
  else if (it.type === "choice") {
    S[it.key] = cycle(it.options, S[it.key], d);
    if (it.key === "set") S.mode = Object.keys(SETS.sets[S.set].modes)[0];
  } else if (it.type === "range") {
    const span = it.max - it.min + it.step;
    S[it.key] = it.min + mod(S[it.key] - it.min + d * it.step, span);
  } else return;
  if (S.timeMode !== prevMode) resetClock();
  saveSettings(); settingsChanged();
}
function openMenu() { renderMenu(); menu.hidden = false; }
function closeMenu() { menu.hidden = true; }
window.addEventListener("keydown", (e) => {
  const k = e.key;
  if (menu.hidden) {
    if (k === "m" || k === "M" || k === "ContextMenu" || k === "F10") { openMenu(); e.preventDefault(); }
    return;
  }
  if (k === "m" || k === "M" || k === "Escape" || k === "ContextMenu" || k === "Backspace" || k === "F10") closeMenu();
  else if (k === "ArrowUp") moveSel(-1);
  else if (k === "ArrowDown") moveSel(1);
  else if (k === "PageUp") { for (let i = 0; i < 8; i++) moveSel(-1); }
  else if (k === "PageDown") { for (let i = 0; i < 8; i++) moveSel(1); }
  else if (k === "ArrowLeft") change(-1, false);
  else if (k === "ArrowRight") change(1, false);
  else if (k === "Enter" || k === " ") change(1, true);
  else return;
  e.preventDefault();
});
