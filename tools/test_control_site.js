#!/usr/bin/env node
// Self-test for site-setting code in web/control.js (run: node tools/test_control_site.js).
// Only the functions under test are cut out of the file and run against a tiny fake DOM.
"use strict";
const vm = require("vm"), fs = require("fs"), path = require("path");
const SRC = fs.readFileSync(path.join(__dirname, "..", "web", "control.js"), "utf8");

function fn(name) {                                   // source of a top-level function, by brace matching
  let i = SRC.indexOf("function " + name + "(");
  if (i < 0) throw new Error("function not found: " + name);
  if (SRC.slice(i - 6, i) === "async ") i -= 6;
  let depth = 0, j = SRC.indexOf("{", i);
  for (let k = j; k < SRC.length; k++) {
    if (SRC[k] === "{") depth++;
    else if (SRC[k] === "}" && --depth === 0) return SRC.slice(i, k + 1);
  }
  throw new Error("unbalanced: " + name);
}

class Elem {
  constructor(tag) { this.tag = tag; this.children = []; this.attrs = {}; this.handlers = {}; this.className = ""; this.selected = false; }
  setAttribute(k, v) { this.attrs[k] = String(v); if (k === "value") this.value = String(v); }
  addEventListener(ev, f) { this.handlers[ev] = f; }
  append(...k) { this.children.push(...k); }
}

let bad = 0;
function check(name, ok, detail) {
  if (!ok) bad++;
  console.log((ok ? "ok   " : "FAIL ") + name + (!ok && detail !== undefined ? ` (${detail})` : ""));
}

function load(site) {
  const saves = [];
  const ctx = vm.createContext({
    document: { createElement: (t) => new Elem(t) },
    Intl, console, SHARED: "shared",
    SITE: site,
    saveSite: () => { saves.push(JSON.stringify(ctx.SITE)); },
    row: (label, ctl, opts) => ({ label, ctl, opts }),
  });
  vm.runInContext(fn("el") + "\n" + fn("tzRow") + "\nthis.el = el; this.tzRow = tzRow;", ctx);
  return { ctx, saves };
}

// ---- F5-29: opening the settings page must not write the phone's zone into the site doc ----
{
  const { ctx, saves } = load({ timezone: "" });
  const r = ctx.tzRow();
  check("opening the page with timezone \"\" issues no save", saves.length === 0, saves.join(" | "));
  check("the site zone stays the browser's own (empty)", ctx.SITE.timezone === "", JSON.stringify(ctx.SITE.timezone));
  const sel = r.ctl, opts = sel.children;
  const own = opts.find((o) => o.attrs.value === "");
  check("the select offers 'browser's own zone' and shows it selected", !!own && own.selected === true, JSON.stringify(opts.slice(0, 2).map((o) => o.attrs)));
  sel.handlers.change({ target: { value: "Europe/London" } });
  check("choosing a zone saves it", saves.length === 1 && ctx.SITE.timezone === "Europe/London", saves.join(" | "));
  sel.handlers.change({ target: { value: "" } });
  check("choosing 'browser's own zone' saves the empty zone", saves.length === 2 && ctx.SITE.timezone === "", saves.join(" | "));
}
{
  const { ctx, saves } = load({ timezone: "Europe/London" });
  const r = ctx.tzRow();
  check("a stored zone is shown selected and not re-saved", saves.length === 0 && r.ctl.children.some((o) => o.attrs.value === "Europe/London" && o.selected));
}

// ---- profiles (presets): save, rename, delete, and the server copy changes only when the PUT worked ----
{
  const calls = [], msgs = [];
  let failNext = false;
  const ctx = vm.createContext({
    clone: (o) => JSON.parse(JSON.stringify(o)), PRESETS: { A: { layers: { ft8: 90 } }, B: { layers: {} } },
    api: async (path, method, body) => { calls.push([path, method, JSON.stringify(body)]); if (failNext) throw new Error("HTTP 500"); },
    status: (m, bad) => msgs.push([m, !!bad]), render: () => {},
  });
  vm.runInContext("const PRESET_NAME_MAX = 40;\n" + ["presetName", "presetSaved", "presetRenamed", "presetDeleted", "putPresets"].map(fn).join("\n")
    + "\nthis.presetName = presetName; this.presetSaved = presetSaved; this.presetRenamed = presetRenamed; this.presetDeleted = presetDeleted; this.putPresets = putPresets;", ctx);
  const P = ctx.PRESETS, thrown = (f) => { try { f(); return null; } catch (e) { return e.message; } };
  const S = { layers: { "wind-streamlines": 90 }, layerSets: { "power-plants": "gas" } };
  const saved = ctx.presetSaved(P, "  Wind  ", S);
  check("save: the current layers and sets go in under the trimmed name, after the others",
        JSON.stringify(Object.keys(saved)) === '["A","B","Wind"]' && JSON.stringify(saved.Wind) === '{"layers":{"wind-streamlines":90},"sets":{"power-plants":"gas"}}', JSON.stringify(saved));
  S.layers["wind-streamlines"] = 10;
  check("save: a copy, not the live object; the old presets are untouched", saved.Wind.layers["wind-streamlines"] === 90 && !("Wind" in P));
  check("save: an existing name is overwritten", ctx.presetSaved(P, "A", S).A.layers["wind-streamlines"] === 10);
  check("save: an empty name is refused", /name/.test(thrown(() => ctx.presetSaved(P, "   ", S)) || ""));
  check("save: a 41-character name is refused", /40/.test(thrown(() => ctx.presetSaved(P, "x".repeat(41), S)) || ""));
  const ren = ctx.presetRenamed(P, "A", " Alpha ");
  check("rename: new name, same contents, same place", JSON.stringify(Object.keys(ren)) === '["Alpha","B"]' && ren.Alpha.layers.ft8 === 90, JSON.stringify(ren));
  check("rename: the original object is not changed", JSON.stringify(Object.keys(P)) === '["A","B"]');
  check("rename to the same name is allowed", JSON.stringify(Object.keys(ctx.presetRenamed(P, "A", "A"))) === '["A","B"]');
  check("rename onto another profile is refused", /already/.test(thrown(() => ctx.presetRenamed(P, "A", "B")) || ""));
  check("rename to an empty name is refused", !!thrown(() => ctx.presetRenamed(P, "A", " ")));
  check("rename of a profile that is gone is refused", /no profile/.test(thrown(() => ctx.presetRenamed(P, "Z", "Y")) || ""));
  check("delete: removes it, leaves the others and the original", JSON.stringify(Object.keys(ctx.presetDeleted(P, "A"))) === '["B"]' && "A" in P);
  (async () => {
    await ctx.putPresets(ren, "Renamed");
    check("persist: the PUT carries the whole new document", calls.length === 1 && calls[0][0] === "api/presets" && calls[0][1] === "PUT" && calls[0][2] === JSON.stringify(ren), JSON.stringify(calls));
    check("persist: PRESETS becomes the new document once stored", JSON.stringify(Object.keys(ctx.PRESETS)) === '["Alpha","B"]' && msgs[msgs.length - 1][0] === "Renamed");
    failNext = true;
    await ctx.putPresets(ctx.presetDeleted(ctx.PRESETS, "B"), "Deleted");
    check("persist: a failed PUT changes nothing and says so", JSON.stringify(Object.keys(ctx.PRESETS)) === '["Alpha","B"]' && msgs[msgs.length - 1][1] === true, JSON.stringify(msgs[msgs.length - 1]));
    console.log(bad ? `FAIL (${bad} checks)` : "PASS");
    process.exit(bad ? 1 : 0);
  })();
}
