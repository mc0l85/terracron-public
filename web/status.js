// Layer freshness page: reads the engine's manifest and flags any layer whose
// data is older than its budget (acceptance check 4): update interval + the source's
// usual latency + a grace (engine/terracron_engine/layer.py Layer.budget(); the manifest
// carries it as layers.<id>.budget). The engine says whose fault that is (status.fresh):
// LATE = the source has not published anything newer although the engine checks on
// schedule and nothing failed; STALE = the engine's side failed (an error, a failing
// part, or no check). Only STALE fails the soak.
"use strict";

const ENGINE_SILENT_S = 600;     // manifest not rewritten for this long = engine down

function dur(s) {
  if (s === null || s === undefined) return "—";
  const neg = s < 0; s = Math.abs(s);
  const t = s < 120 ? Math.round(s) + " s" : s < 7200 ? Math.round(s / 60) + " min" : (s / 3600).toFixed(1) + " h";
  return neg ? "in " + t : t;
}
function when(t) {
  return t ? new Date(t * 1000).toLocaleString(undefined, { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" }) : "—";
}
function cell(tr, text, cls) {
  const td = document.createElement("td");
  if (cls) td.className = cls;
  if (text instanceof Node) td.appendChild(text); else td.textContent = text;
  tr.appendChild(td);
  return td;
}

async function refresh() {
  const sub = document.getElementById("sub"), body = document.getElementById("rows");
  let man;
  try {
    const r = await fetch("layers/manifest.json", { cache: "no-cache" });
    if (!r.ok) throw new Error("HTTP " + r.status);
    man = await r.json();
  } catch (e) {
    sub.innerHTML = "";                                // e.message can quote response text: text nodes only
    const down = document.createElement("span");
    down.className = "pill DOWN";
    down.textContent = "DOWN";
    sub.appendChild(down);
    sub.appendChild(document.createTextNode(" manifest not readable: " + e.message));
    return;
  }
  const now = Date.now() / 1000;
  const silent = now - man.generated;
  const eng = man.engine || {};
  sub.innerHTML = "";
  const pill = document.createElement("span");
  pill.className = "pill " + (silent > ENGINE_SILENT_S ? "DOWN" : "OK");
  pill.textContent = silent > ENGINE_SILENT_S ? "ENGINE SILENT" : "ENGINE UP";
  sub.appendChild(pill);
  sub.appendChild(document.createTextNode(
    ` version ${eng.version || "?"} · started ${when(eng.started)} · manifest written ${dur(silent)} ago`));

  const soak = man.soak || { since: now, worst: {}, stale_min: {} };
  const soakH = (now - soak.since) / 3600;
  const sum = (o) => Object.values(o || {}).reduce((a, b) => a + b, 0);
  const breaches = sum(soak.stale_min), lateMin = sum(soak.late_min);
  // a data layer that never delivered is not "fresh"; it fails the soak once 48 h are up
  const never = Object.values(man.layers).filter((l) => l.kind !== "client" && l.kind !== "live" && !(l.status || {}).data_time);
  const verdict = breaches || (soakH >= 48 && never.length) ? "FAIL" : soakH >= 48 ? "PASS" : "RUNNING";
  const sv = document.createElement("div");
  sv.className = "soak";
  const sp = document.createElement("span"); sp.className = "pill " + (verdict === "FAIL" ? "ERROR" : verdict === "PASS" ? "OK" : "STALE");
  sp.textContent = "48 h SOAK " + verdict;
  sv.appendChild(sp);
  sv.appendChild(document.createTextNode(` since ${when(soak.since)} (${soakH.toFixed(1)} h) · stale minutes (engine): ${breaches}` +
    ` · source late: ${lateMin} min` +
    (never.length ? ` · no data yet: ${never.map((l) => l.id).join(", ")}` : "")));
  sub.appendChild(sv);

  const layers = Object.values(man.layers).sort((a, b) => a.group.localeCompare(b.group) || a.order - b.order);
  body.innerHTML = "";
  let bad = 0;
  for (const l of layers) {
    const st = l.status || {};
    const age = st.data_time ? now - st.data_time : null;
    const budget = l.budget || 2 * l.cadence + (l.latency || 0);      // older manifests carry no budget
    // a live feed with no items and no error is waiting on purpose (no callsign set, feed not connected)
    // engine's verdict ("error" = inside the budget but the last fetch failed: shown as ERROR below); older manifests: by age
    const over = st.fresh ? st.fresh === "late" || st.fresh === "stale" : age > budget;
    const problems = Array.isArray(st.problems) ? st.problems : [];
    const state = l.kind === "client" ? "OK" : age === null ? (l.kind === "live" && !st.error ? "IDLE" : "ERROR")
      : over ? (st.fresh === "late" ? "LATE" : "STALE") : st.error ? "ERROR" : problems.length ? "PARTIAL" : "OK";
    if (state === "STALE" || state === "ERROR" || state === "PARTIAL") bad++;
    const tr = document.createElement("tr");
    cell(tr, `${l.name} (${l.id})`);
    const p = document.createElement("span"); p.className = "pill " + state; p.textContent = state;
    cell(tr, p);
    cell(tr, when(st.data_time), "num");
    cell(tr, dur(age), "num");
    cell(tr, dur(budget), "num");
    const w = l.kind === "client" ? undefined : soak.worst[l.id], sm = soak.stale_min[l.id] || 0, lm = (soak.late_min || {})[l.id] || 0;
    const rb = (soak.rebudgeted || {})[l.id];       // its budget (or what its clock means) changed: older figures were converted, late minutes restarted
    cell(tr, w === undefined ? "—" : `${Math.round(w * 100)}%` + (sm ? ` · ${sm} min stale` : "") + (lm ? ` · ${lm} min late` : "") +
         (rb ? ` · retuned ${when(rb)}` : ""), "num");
    cell(tr, st.checked ? dur(now - st.checked) + " ago" : "—", "num");
    cell(tr, st.render_ms !== undefined ? (st.render_ms / 1000).toFixed(1) + " s" : "—", "num");
    const d = cell(tr, "");
    if (st.error) { const e = document.createElement("div"); e.className = "err"; e.textContent = st.error; d.appendChild(e); }
    for (const pr of problems) { const e = document.createElement("div"); e.className = "err"; e.textContent = pr; d.appendChild(e); }
    if (st.note) { const n = document.createElement("div"); n.className = "note"; n.textContent = st.note; d.appendChild(n); }
    if (l.kind === "client") { const n = document.createElement("div"); n.className = "note"; n.textContent = "computed in the browser — no upstream feed"; d.appendChild(n); }
    if (l.kind === "live") { const n = document.createElement("div"); n.className = "note"; n.textContent = "live feed (pushed to displays)"; d.appendChild(n); }
    const c = document.createElement("div"); c.className = "note"; c.textContent = l.credit; d.appendChild(c);
    body.appendChild(tr);
  }
  document.title = (bad ? `(${bad}) ` : "") + "TerraCron Layer Status";
  window.TERRACRON_STATUS = { layers: layers.length, bad, engineSilent: silent > ENGINE_SILENT_S };
}

refresh();
setInterval(refresh, 30000);
