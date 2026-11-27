#!/usr/bin/env node
// Self-test for web/status.js (run: node tools/test_status_page.js): an error message that quotes
// response text must reach the page as text, never as markup.
"use strict";
const vm = require("vm"), fs = require("fs"), path = require("path");
const SRC = fs.readFileSync(path.join(__dirname, "..", "web", "status.js"), "utf8");

class TextNode { constructor(t) { this.text = String(t); } }
class Elem {
  constructor(tag) { this.tag = tag; this.children = []; this.className = ""; this._text = ""; this.markup = []; }
  set innerHTML(v) { if (v !== "") this.markup.push(String(v)); this.children = []; }
  get innerHTML() { return ""; }
  set textContent(v) { this._text = String(v); }
  get textContent() { return this._text; }
  appendChild(c) { this.children.push(c); return c; }
}

async function run(message) {
  const els = { sub: new Elem("div"), rows: new Elem("tbody") };
  const ctx = vm.createContext({
    console, Date, Math, Node: TextNode, Elem,
    document: { getElementById: (id) => els[id] || (els[id] = new Elem("div")), createElement: (t) => new Elem(t),
                createTextNode: (t) => new TextNode(t), title: "" },
    window: {}, fetch: async () => { throw new Error(message); },
    setInterval() {},
  });
  vm.runInContext(SRC, ctx, { filename: "status.js" });
  for (let i = 0; i < 5; i++) await new Promise((r) => setImmediate(r));
  return els.sub;
}

let bad = 0;
function check(name, ok, detail) { if (!ok) bad++; console.log((ok ? "ok   " : "FAIL ") + name + (!ok && detail !== undefined ? ` (${detail})` : "")); }

(async () => {
  const evil = '<img src=x onerror=alert(1)>';
  const sub = await run(evil);
  const markup = sub.markup.join("");
  check("an error message is never parsed as markup", !markup.includes("<img"), JSON.stringify(markup));
  const texts = sub.children.map((c) => (c instanceof TextNode ? c.text : (c._text || ""))).join("|");
  check("the message is shown as plain text", texts.includes(evil), texts);
  check("the status pill is still an element saying DOWN", sub.children.some((c) => c instanceof Elem && /DOWN/.test(c.className + c._text)), JSON.stringify(sub.children.map((c) => c.className)));
  console.log(bad ? `FAIL (${bad} checks)` : "PASS");
  process.exit(bad ? 1 : 0);
})().catch((e) => { console.log("FAIL (test crashed): " + e.stack); process.exit(1); });
