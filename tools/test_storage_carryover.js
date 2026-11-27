// node tools/test_storage_carryover.js: ids.js copies pre-rename storage keys once, never overwrites.
"use strict";
const fs = require("fs"), vm = require("vm"), path = require("path");
const OLD = "geo" + "vm.";
function store(init) {
  const m = new Map(Object.entries(init));
  return { get length() { return m.size; }, key: i => [...m.keys()][i] ?? null,
    getItem: k => (m.has(k) ? m.get(k) : null), setItem: (k, v) => m.set(k, String(v)), _m: m };
}
const src = fs.readFileSync(path.join(__dirname, "..", "web", "ids.js"), "utf8");
const fails = [];
function run(init) { const ls = store(init); vm.runInNewContext(src, { localStorage: ls, console }); return ls; }
let ls = run({ [OLD + "settings.v1"]: "A", [OLD + "satLook"]: "iss", other: "x" });
if (ls.getItem("terracron.settings.v1") !== "A") fails.push("settings.v1 not carried");
if (ls.getItem("terracron.satLook") !== "iss") fails.push("satLook not carried");
if (ls.getItem(OLD + "settings.v1") !== "A") fails.push("old key removed");
if (ls.getItem("terracron.other") !== null) fails.push("unrelated key touched");
ls = run({ [OLD + "satLook"]: "iss", "terracron.satLook": "moon" });
if (ls.getItem("terracron.satLook") !== "moon") fails.push("existing new key overwritten");
try { vm.runInNewContext(src, { localStorage: { get length() { throw new Error("denied"); } }, console }); }
catch (e) { fails.push("throws when storage unavailable: " + e.message); }
console.log(fails.length ? "FAIL\n" + fails.join("\n") : "PASS");
process.exit(fails.length ? 1 : 0);
