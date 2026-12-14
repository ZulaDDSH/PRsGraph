// Renders the dashboard's Settings, Learning, Logs and live review pages in demo mode with a small stand-in for the browser's DOM, then checks each page.
// No browser or npm package is needed. Run: node tools/ci/page_render.js (prints one JSON report; exits 1 when a check fails).
// The stand-in converts a null child to the text "null" exactly as a browser does, so a stray "null" on a page shows up here.
"use strict";
const { execFileSync } = require("node:child_process");
const path = require("path");
const vm = require("vm");

const python = process.argv[2] || (process.platform === "win32" ? "python" : "python3");
const html = execFileSync(python, [path.join(__dirname, "..", "..", "app", "dashboard.py")], { encoding: "utf8", maxBuffer: 1 << 28 });
// Drive dashboard refreshes explicitly so a background timer cannot replace a fixture mid-test.
const stateTimer = "timer = setTimeout(() => load(false), ms);";
if (!html.includes(stateTimer)) throw new Error("the state poll is no longer scheduled as the render check expects");
const script = html.slice(html.lastIndexOf("<script>") + 8, html.lastIndexOf("</script>"))
  .replace(stateTimer, "timer = globalThis.__scheduleLoad();");

class Node_ {
  constructor() { this.parentNode = null; }
  remove() { if (this.parentNode) this.parentNode.removeChild(this); }
  get isConnected() { return !!this.parentNode; }
}
class Text_ extends Node_ {
  constructor(data) { super(); this.data = String(data); this.nodeType = 3; }
  get textContent() { return this.data; }
}
// Like a browser's CSSStyleDeclaration: cssText sets whole declarations, and setting an indexed property throws, so
// Object.assign(el.style, "a:b") fails here as it does in Chrome instead of quietly copying the string letter by letter.
function styleDecl() {
  const props = {};
  return new Proxy(props, {
    set(o, k, v) {
      if (typeof k === "string" && /^\d+$/.test(k)) throw new TypeError(`Failed to set an indexed property [${k}] on 'CSSStyleDeclaration': Indexed property setter is not supported.`);
      if (k === "cssText") {
        for (const key of Object.keys(o)) delete o[key];
        for (const part of String(v).split(";")) {
          const i = part.indexOf(":");
          if (i > 0) o[part.slice(0, i).trim().replace(/-([a-z])/g, (_, c) => c.toUpperCase())] = part.slice(i + 1).trim();
        }
        return true;
      }
      o[k] = v;
      return true;
    },
    get(o, k) { return k === "cssText" ? Object.entries(o).map(([a, b]) => `${a}:${b}`).join(";") : o[k]; },
  });
}
const PROPS = ["id", "title", "type", "href", "value", "checked", "indeterminate", "disabled", "hidden", "selected", "placeholder", "colSpan", "maxLength", "tabIndex", "dateTime",
  "name", "rel", "target", "src", "min", "max", "step", "rows", "open", "htmlFor", "className", "scrollTop", "scrollLeft"];
class Element_ extends Node_ {
  constructor(tag) {
    super();
    this.nodeType = 1; this.tagName = tag.toUpperCase(); this.childNodes = []; this.attributes = {}; this.listeners = {};
    for (const p of PROPS) this[p] = p === "hidden" || p === "disabled" || p === "checked" || p === "selected" || p === "open" ? false : p === "scrollTop" || p === "scrollLeft" ? 0 : "";
    this.dataset = {}; this.style = styleDecl();
    const cls = () => this.className.split(/\s+/).filter(Boolean);
    this.classList = {
      add: (...c) => { this.className = [...new Set([...cls(), ...c])].join(" "); },
      remove: (...c) => { this.className = cls().filter(x => !c.includes(x)).join(" "); },
      toggle: (c, on) => { const has = cls().includes(c); const want = on === undefined ? !has : !!on; if (want) this.classList.add(c); else this.classList.remove(c); return want; },
      contains: c => cls().includes(c),
    };
  }
  get children() { return this.childNodes.filter(n => n.nodeType === 1); }
  get options() { return this.children.filter(n => n.tagName === "OPTION"); }
  get firstChild() { return this.childNodes[0] || null; }
  get textContent() { return this.childNodes.map(n => n.textContent).join(""); }
  set textContent(v) { this.replaceChildren(String(v)); }
  set innerHTML(v) { this.replaceChildren(String(v)); }
  get innerHTML() { return this.textContent; }
  // Like the DOM: anything that is not a node becomes text, so null becomes "null".
  _adopt(kids) { return kids.map(k => (k instanceof Node_ ? k : new Text_(k))); }
  append(...kids) { for (const k of this._adopt(kids)) { k.remove(); k.parentNode = this; this.childNodes.push(k); } }
  appendChild(k) { this.append(k); return k; }
  prepend(...kids) { const list = this._adopt(kids); for (const k of list) { k.remove(); k.parentNode = this; } this.childNodes.unshift(...list); }
  insertBefore(k, ref) { k.remove(); k.parentNode = this; const i = this.childNodes.indexOf(ref); if (i < 0) this.childNodes.push(k); else this.childNodes.splice(i, 0, k); return k; }
  replaceChildren(...kids) { for (const k of this.childNodes) k.parentNode = null; this.childNodes = []; this.append(...kids); }
  removeChild(k) { this.childNodes = this.childNodes.filter(x => x !== k); k.parentNode = null; return k; }
  replaceWith(...kids) { const p = this.parentNode; if (!p) return; const i = p.childNodes.indexOf(this); this.remove(); const list = p._adopt(kids); for (const k of list) k.parentNode = p; p.childNodes.splice(i, 0, ...list); }
  setAttribute(k, v) { this.attributes[k] = String(v); if (k === "id") this.id = String(v); if (k === "class") this.className = String(v); }
  getAttribute(k) { return k === "id" ? this.id || null : Object.hasOwn(this.attributes, k) ? this.attributes[k] : null; }
  hasAttribute(k) { return this.getAttribute(k) !== null; }
  removeAttribute(k) { delete this.attributes[k]; }
  toggleAttribute(k, on) { if (on === false || (on === undefined && this.hasAttribute(k))) this.removeAttribute(k); else this.setAttribute(k, ""); }
  addEventListener(n, f) { (this.listeners[n] = this.listeners[n] || []).push(f); }
  removeEventListener(n, f) { this.listeners[n] = (this.listeners[n] || []).filter(x => x !== f); }
  dispatchEvent(e) { for (const f of this.listeners[e.type] || []) f(e); return true; }
  click() { if (!this.disabled) this.dispatchEvent({ type: "click", target: this, currentTarget: this, preventDefault() {}, stopPropagation() {} }); }
  focus() { doc.activeElement = this; }
  blur() { if (doc.activeElement === this) doc.activeElement = doc.body; }
  select() {}
  getContext() { return null; }
  setSelectionRange(start, end, direction) { Object.assign(this, { selectionStart: start, selectionEnd: end, selectionDirection: direction }); }
  scrollIntoView() {}
  showModal() { this.open = true; }
  close() { this.open = false; }
  // The map's svg gets a desktop-sized box, so the layout runs as it does in a browser; nothing else is measured.
  getBoundingClientRect() { return this.tagName === "SVG" ? { top: 0, left: 0, right: 1600, bottom: 740, width: 1600, height: 740 } : { top: 0, left: 0, right: 0, bottom: 0, width: 0, height: 0 }; }
  contains(n) { for (let x = n; x; x = x.parentNode) if (x === this) return true; return false; }
  closest(sel) { for (let x = this; x && x.nodeType === 1; x = x.parentNode) if (matches(x, sel)) return x; return null; }
  matches(sel) { return matches(this, sel); }
  *walk() { for (const k of this.children) { yield k; yield* k.walk(); } }
  querySelectorAll(sel) { return [...this.walk()].filter(e => matches(e, sel)); }
  querySelector(sel) { for (const e of this.walk()) if (matches(e, sel)) return e; return null; }
}
// Enough of CSS selectors for this page: lists, descendants, tag, #id, .class, [attr] and [attr="v"].
function matches(e, sel) {
  return sel.split(",").some(part => {
    const steps = part.trim().split(/\s+/);
    if (!simple(e, steps[steps.length - 1])) return false;
    let x = e.parentNode;
    for (let i = steps.length - 2; i >= 0; i--) { while (x && x.nodeType === 1 && !simple(x, steps[i])) x = x.parentNode; if (!x || x.nodeType !== 1) return false; x = x.parentNode; }
    return true;
  });
}
function simple(e, sel) {
  const not = /:not\(([^)]*)\)/.exec(sel);
  if (not) { if (simple(e, not[1])) return false; sel = sel.replace(not[0], ""); }
  // [attr], [attr="v"] or [attr='v'], and [attr^="v"] for a value that starts with v.
  const re = /([#.]?[\w-]+)|\[([\w-]+)(?:(\^?)=(?:"([^"]*)"|'([^']*)'))?\]/g;
  let m;
  while ((m = re.exec(sel))) {
    if (m[2]) {
      const v = m[2].startsWith("data-") ? e.dataset[m[2].slice(5).replace(/-(\w)/g, (_, c) => c.toUpperCase())] : e.getAttribute(m[2]), want = m[4] !== undefined ? m[4] : m[5];
      if (v === undefined || v === null || (want !== undefined && (m[3] ? !String(v).startsWith(want) : String(v) !== want))) return false;
      continue;
    }
    const t = m[1];
    if (t[0] === "#") { if (e.id !== t.slice(1)) return false; }
    else if (t[0] === ".") { if (!e.classList.contains(t.slice(1))) return false; }
    else if (e.tagName !== t.toUpperCase()) return false;
  }
  return true;
}

// Elements the page looks up by id or class are made on first use, so the page's own markup is not needed.
const byId = new Map(), loose = new Map();
const doc = {
  body: new Element_("body"), documentElement: new Element_("html"), activeElement: null, listeners: {},
  createElement: t => new Element_(t),
  createElementNS: (_, t) => new Element_(t),
  createTextNode: t => new Text_(t),
  createDocumentFragment: () => new Element_("fragment"),
  getElementById: id => {
    if (!byId.has(id)) {
      const e = new Element_("div"); e.id = id; byId.set(id, e);
      // The pull request table's body: like a browser's tbody, its rows list is its row elements, so a single row can be redrawn in place.
      if (id === "rows") Object.defineProperty(e, "rows", { get() { return this.childNodes.filter(n => n.nodeType === 1); } });
    }
    return byId.get(id);
  },
  querySelector(sel) {
    const hit = doc.body.querySelector(sel) || [...byId.values()].find(e => matches(e, sel) || e.querySelector(sel));
    if (hit) return matches(hit, sel) ? hit : hit.querySelector(sel);
    const id = /^#([\w-]+)$/.exec(sel);
    if (id) return doc.getElementById(id[1]);
    if (!loose.has(sel)) loose.set(sel, new Element_("div"));
    return loose.get(sel);
  },
  querySelectorAll: sel => [...byId.values()].flatMap(e => (matches(e, sel) ? [e] : []).concat(e.querySelectorAll(sel))),
  addEventListener(n, f) { (this.listeners[n] = this.listeners[n] || []).push(f); },
  removeEventListener() {},
};
doc.activeElement = doc.body;
for (const id of ["settings", "learning", "logs", "ready", "goals", "codegraphs", "live", "usagePop"]) doc.getElementById(id).hidden = true;

const winListeners = {};
const loc = { search: "?demo=1", pathname: "/review/", _hash: "" };
Object.defineProperty(loc, "hash", {
  get() { return this._hash; },
  set(v) { const h = v ? (String(v).startsWith("#") ? String(v) : "#" + v) : ""; if (h === this._hash) return; this._hash = h; setTimeout(() => (winListeners.hashchange || []).forEach(f => f({ type: "hashchange" })), 0); },
});
const setUrl = url => { const i = String(url).indexOf("#"); loc._hash = i < 0 ? "" : String(url).slice(i); };
const sandbox = {
  document: doc, location: loc, console,
  history: { pushState: (_, __, u) => setUrl(u), replaceState: (_, __, u) => setUrl(u), back() {} },
  localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
  sessionStorage: { getItem: () => null, setItem() {}, removeItem() {} },
  matchMedia: () => ({ matches: false, addEventListener() {}, addListener() {} }),
  fetch: () => Promise.reject(new Error("no network in the render check")),
  setTimeout, clearTimeout, __scheduleLoad: () => null, setInterval: () => 0, clearInterval() {}, requestAnimationFrame: f => setTimeout(f, 0), cancelAnimationFrame: clearTimeout, queueMicrotask,
  innerWidth: 1600, innerHeight: 1000, navigator: { clipboard: { writeText: () => Promise.resolve() }, userAgent: "render-check" },
  URL, URLSearchParams, TextEncoder, Blob: class {}, Intl, Date, Math, JSON, Promise, Element: Element_, HTMLElement: Element_, Node: Node_, Event: class { constructor(t) { this.type = t; } },
  getComputedStyle: () => ({ getPropertyValue: () => "" }), performance: { now: () => Date.now() }, AbortController, AbortSignal,
  addEventListener: (n, f) => { (winListeners[n] = winListeners[n] || []).push(f); }, removeEventListener() {}, scrollTo() {},
};
sandbox.window = sandbox; sandbox.globalThis = sandbox; sandbox.self = sandbox;
vm.createContext(sandbox);
// The page's script is one function; reach its state by adding a line just before that function ends.
const end = script.lastIndexOf("})();");
if (end < 0) throw new Error("page script no longer ends with })();");
vm.runInContext(script.slice(0, end).replace('const DEMO =', 'let DEMO =') + "globalThis.__api = { loadChat, UG, CG, ST, LP, LEARN_SECTIONS, S, demoSettings, demoLearning, demoPrs, LG, LOG_SOURCES, RD, GR, grOverlaps, LV, renderTable, keyOf, byKey, demoFind, load, paintReady, settingsEdits, renderHistory, H, liveWatch, renderNotices, noticesEl, applyState, codeGraphBox, toolsBox, findingsBox, pendingPanel, rdBlocker, rdEntry, waitingText, gradeBox, runSelected, runOne, cancelOne, feedbackBox, postReview, canReview, runCell, renderDrawerHead, openDrawer, D, renderMarkdown, openSettings, closeSettings, saveNotes, saveSettings, changeRepos, applyPreset, pollLive, call, postJson, paintSettings, paintLogs, grLayout, graphViewer, drawReviewGraph, watchCluster: seen => { const real = grCluster; grCluster = (...a) => { seen(); return real(...a); }; return () => { grCluster = real; }; }, setDemo: value => { DEMO = value; } };\n" + script.slice(end), sandbox, { filename: "page.html" });
const { ST, LP, LEARN_SECTIONS, S, demoSettings, demoLearning, demoPrs, LG, LOG_SOURCES, RD, GR, grOverlaps, LV, renderTable, keyOf, byKey, demoFind, load, paintReady, settingsEdits, renderHistory, H, liveWatch, renderNotices, noticesEl, applyState, findingsBox, pendingPanel, rdBlocker, waitingText } = sandbox.__api;

const tick = () => new Promise(r => setTimeout(r, 5));
const failures = [], pages = {};
const text = e => e.textContent.replace(/\s+/g, " ").trim();
function nulls(root) {
  const out = [];
  const visit = n => { if (n.nodeType === 3) { if (/\b(null|undefined|NaN|\[object Object\])\b/.test(n.data)) out.push(n.data.trim().slice(0, 80)); } else n.childNodes.forEach(visit); };
  visit(root);
  return out;
}
async function visit(hash, root, check) {
  loc.hash = hash;
  for (let i = 0; i < 20; i++) await tick();
  const bad = nulls(root);
  const tabs = root.querySelectorAll(".sptabs a").map(a => a.textContent);
  const current = root.querySelectorAll('.sptabs a[aria-current="page"]').map(a => a.textContent);
  const title = (root.querySelector("h2") || { textContent: "" }).textContent;
  const section = (root.querySelector(".spsh h3") || { textContent: "" }).textContent;
  const rows = root.querySelectorAll(".spc .field").map(f => ({ left: !!f.querySelector(".fmeta .fl"), right: !!f.querySelector(".fctl") }));
  const labels = root.querySelectorAll(".spc .field .fmeta .fl").map(e => e.textContent);
  const selects = root.querySelectorAll(".spc .field select").map(e => ({ label: e.getAttribute("aria-label"), options: e.children.map(o => o.textContent), disabled: !!e.disabled }));
  if (["Settings", "Learning", "Logs"].includes(title) && !root.querySelector(".ws-hero")) failures.push(`${hash}: missing workspace heading`);
  pages[hash] = { address: loc.hash, title, section, hidden: root.hidden, tabs, current, rows: rows.length, labels, selects, cards: root.querySelectorAll(".spcard, .spgrid, .spsec").length, text: text(root).slice(0, 300) };
  if (rows.some(r => !r.left || !r.right)) failures.push(`${hash}: a setting row is missing its label or its control`);
  if (pages[hash].cards) failures.push(`${hash}: still shows boxed cards`);
  if (root.hidden) failures.push(`${hash}: page is hidden`);
  if (/did not send its settings/.test(text(root))) failures.push(`${hash}: says the server sent no settings`);
  if (bad.length) failures.push(`${hash}: shows ${JSON.stringify(bad)}`);
  if (root.querySelector(".spnav")) failures.push(`${hash}: still has the old vertical menu`);
  if (check) check(pages[hash]);
}


// Every option of every setting on a page: pick it (or flip it), save, and check that the saved settings hold it and that the page shows it again
// after it redraws from what was saved. Options come first, then each switch is flipped, then options a switch had turned off are tried again,
// then each switch is flipped back. Every option tried is recorded in `options`.
const options = [];
async function everyOption(where, root, saved, save) {
  const all = () => root.querySelectorAll("[data-key]").filter(e => e.closest(".spc") || root === LP.root);
  const find = (key, value) => all().find(e => e.dataset.key === key && (value === undefined ? !e.dataset.value && e.tagName !== "SELECT" : e.dataset.value === value));
  const shown = (key, value) => { const e = find(key, value); return !!e && (e.getAttribute("aria-checked") === "true" || e.getAttribute("aria-pressed") === "true"); };
  const record = (key, value, ok, why) => { options.push({ page: where, key, value, ok }); if (!ok) failures.push(`${where}: ${key} = ${value}: ${why}`); };
  const choices = [], toggles = [], selects = [];
  for (const e of all()) {
    if (e.tagName === "SELECT") selects.push({ key: e.dataset.key, values: e.children.map(o => o.value).filter(Boolean) });
    else if (e.dataset.value !== undefined && e.dataset.value !== "") choices.push({ key: e.dataset.key, value: e.dataset.value });
    else toggles.push(e.dataset.key);
  }
  const pick = async (key, value) => {
    const e = find(key, value);
    if (!e || e.disabled) return false;
    if (shown(key, value)) { record(key, value, String(saved()[key]) === value, "shown as picked but not saved"); return true; }
    e.click(); for (let i = 0; i < 20; i++) await tick();
    if (save) await save();
    record(key, value, String(saved()[key]) === value && shown(key, value), `saved ${JSON.stringify(saved()[key])}, shown ${shown(key, value)}`);
    return true;
  };
  const flip = async key => {
    const before = !!saved()[key], e = find(key);
    if (!e || e.disabled) { record(key, String(!before), false, "the switch is off"); return; }
    e.click(); for (let i = 0; i < 20; i++) await tick();
    if (save) await save();
    const again = find(key);
    record(key, String(!before), saved()[key] === !before && !!again && again.getAttribute("aria-checked") === String(!before), `saved ${JSON.stringify(saved()[key])}`);
  };
  const later = [];
  for (const c of choices) if (!(await pick(c.key, c.value))) later.push(c);
  for (const sel of selects) for (const v of sel.values) {
    const e = all().find(x => x.tagName === "SELECT" && x.dataset.key === sel.key);
    if (!e || e.disabled) { record(sel.key, v, false, "the dropdown is off"); continue; }
    e.dispatchEvent({ type: "change", target: { value: v } }); for (let i = 0; i < 20; i++) await tick();
    if (save) await save();
    const again = all().find(x => x.tagName === "SELECT" && x.dataset.key === sel.key), chosen = again && again.children.find(o => o.selected);
    record(sel.key, v, saved()[sel.key] === v && !!chosen && chosen.value === v, `saved ${JSON.stringify(saved()[sel.key])}`);
  }
  for (const t of toggles) await flip(t);
  for (const c of later) if (!(await pick(c.key, c.value))) record(c.key, c.value, false, "the option stays off");
  for (const t of toggles) await flip(t);
}
async function saveSettingsNow() {
  const btn = ST.root.querySelector('[data-fid="save"]');
  if (btn && !btn.disabled) { btn.click(); for (let i = 0; i < 20; i++) await tick(); }
}

(async () => {
  // Wait for the demo state, settings included, as a real visitor would.
  for (let i = 0; i < 600 && !S.settings; i++) await tick();
  if (!S.settings) failures.push("the demo state never loaded its settings");
  await visit("#settings", ST.root, p => {
    if (p.title !== "Settings") failures.push("#settings: title is " + JSON.stringify(p.title));
    if (p.address !== "#settings/presets") failures.push("#settings: should land on #settings/presets, got " + JSON.stringify(p.address));
    if (p.current.length !== 1) failures.push("#settings: expected one current tab, got " + JSON.stringify(p.current));
  });
  const subs = ST.root.querySelectorAll(".sptabs a").map(a => a.href).filter(h => h.startsWith("#settings/"));
  if (subs.length < 6) failures.push("expected a Settings tab per section, got " + subs.length);
  for (const h of subs) {
    await visit(h, ST.root, p => {
      if (p.current.length !== 1 || p.current[0] !== p.section) failures.push(`${h}: the current tab should be "${p.section}", got ${JSON.stringify(p.current)}`);
      if (ST.root.querySelectorAll(".spc").length !== 1) failures.push(`${h}: should show one section, got ${ST.root.querySelectorAll(".spc").length}`);
    });
  }
  // Usage: a button beside the theme button opens a small menu with a bar per usage window saying what is left and when it resets, and a Refresh
  // button. Settings no longer has a Usage tab. No key is shown.
  const usageBtn = doc.getElementById("usageBtn"), usagePop = doc.getElementById("usagePop");
  pages.usage = { tab: ST.root.querySelectorAll(".sptabs a").some(a => a.textContent === "Usage"), shownBefore: !usagePop.hidden };
  usageBtn.click(); for (let i = 0; i < 20; i++) await tick();
  Object.assign(pages.usage, {
    opened: !usagePop.hidden, expanded: usageBtn.getAttribute("aria-expanded"),
    meters: usagePop.querySelectorAll(".umbar").length, left: usagePop.querySelectorAll(".um .umv").map(e => e.textContent),
    refresh: !!usagePop.querySelector('[data-fid="usage-refresh"]'), resets: /Resets in/.test(text(usagePop)), cards: usagePop.querySelectorAll(".upc").length,
  });
  if (pages.usage.tab) failures.push("Settings still has a Usage tab");
  if (pages.usage.shownBefore || !pages.usage.opened) failures.push("the Usage button should open the menu, and the menu should start closed");
  if (doc.activeElement !== usagePop) failures.push("usage menu: opening did not move focus into the dialog");
  usagePop.querySelector('[data-fid="usage-refresh"]').focus();
  usagePop.querySelector('[data-fid="usage-refresh"]').click();
  if (doc.activeElement !== usagePop) failures.push("usage menu: refreshing lost keyboard focus");
  sandbox.innerWidth = 280;
  (winListeners.resize || []).forEach(f => f({ type: "resize" }));
  if (Number.parseFloat(usagePop.style.left) < 8 || Number.parseFloat(usagePop.style.left) > 272) failures.push("usage menu: resize placed it outside the viewport");
  sandbox.innerWidth = 1600;
  if (pages.usage.meters !== 9) failures.push("usage menu: expected 9 usage bars (7 plan windows and 2 GitHub pools) from the demo reading, got " + pages.usage.meters);
  const ghCard = usagePop.querySelector('[data-fid="usage-github"]');
  if (!ghCard || ghCard.querySelectorAll(".ugr").length !== 3 || !/GET \/repos\/:o\/:r\/pulls\/:n\/comments/.test(text(ghCard)) || !/1350 calls this hour/.test(text(ghCard))) failures.push("usage menu: no GitHub card with calls by endpoint family");
  if (!pages.usage.refresh || !pages.usage.resets) failures.push("usage menu: no Refresh button or no reset times");
  if (nulls(usagePop).length) failures.push("usage menu: shows a stray null");
  if (/oc_sk_|sk-ant-|Bearer/.test(text(usagePop))) failures.push("usage menu: shows something that looks like a key");
  usageBtn.click(); pages.usage.closedAgain = usagePop.hidden;
  if (!pages.usage.closedAgain) failures.push("the Usage button should close the menu again");
  {
    const { canReview, runCell, renderDrawerHead, rdEntry, D } = sandbox.__api, configured = S.configured, settings = S.settings, drawer = S.drawer;
    const pr = demoPrs[0], model = "oc_kimi_k3";
    S.configured = { github: true, claude: true, opencode: false };
    if (canReview(model) || !canReview("sonnet")) failures.push("review availability ignored the selected provider");
    S.rowModel.set(keyOf(pr), model);
    const cell = runCell(pr, [], "test PR");
    if (!cell.querySelector('[data-act="run"]').disabled || cell.querySelector('[data-act="options"]').disabled) failures.push("queue did not disable the unavailable model while allowing another selection");
    S.configured.github = false;
    if (canReview("sonnet")) failures.push("review availability ignored GitHub configuration");
    S.configured.github = true;
    S.settings = { ...settings, default_model: model };
    if (rdEntry(pr, "ready").querySelector(".rd-model").value !== "sonnet") failures.push("Ready did not offer a configured provider when the default was unavailable");
    S.settings.default_model = "sonnet";
    if (!rdEntry(pr, "ready").querySelector(".rd-run")) failures.push("Ready hid review with an available default provider");
    S.drawer = { key: keyOf(pr), model: "sonnet" };
    const entry = { model: "sonnet", state: "done", posted: { url: "https://github.com/o/a/pull/1" } };
    S.settings = { ...settings, comment_style: "separate", edit_comment_in_place: false };
    renderDrawerHead(pr, entry, entry);
    if (D.post.textContent !== "Post another GitHub comment") failures.push("drawer mislabeled append-mode posting");
    S.settings.edit_comment_in_place = true;
    renderDrawerHead(pr, entry, entry);
    if (D.post.textContent !== "Update GitHub comment") failures.push("drawer mislabeled in-place posting");
    S.rowModel.delete(keyOf(pr)); S.configured = configured; S.settings = settings; S.drawer = drawer;
  }
  // GitHub quota used up: a notice says when calls resume and nothing says "Could not load".
  {
    const render = sandbox.__api.renderMarkdown;
    const code = "target:\n\tprintf '" + "x".repeat(3000) + "'\t\n\t<script>alert(1)</script>";
    const fenced = render("```make\n" + code + "\n```");
    if (fenced.querySelector("pre code").textContent !== code || fenced.querySelector("script")) failures.push("Markdown altered a long fenced Makefile line, tabs, or interpreted HTML");
    const indented = render("    target:\n    \tcommand\targument");
    if (indented.querySelector("pre code").textContent !== "target:\n\tcommand\targument") failures.push("Markdown altered indented preformatted tabs");
    const prose = "word ".repeat(500) + "END";
    if (render(prose).textContent !== prose) failures.push("Markdown silently trimmed a long prose line");
    const original = "```make\r\ntarget:\r\n\t" + "x".repeat(61000) + "\tEND\r\n```\r\n<script>hostile</script>";
    const large = render(original), button = large.querySelector("button");
    if (!/Preview truncated/.test(text(large)) || !button || /END/.test(text(large))) failures.push("Markdown large-body preview is not bounded and visibly marked");
    button.click();
    if (large.querySelector("pre code").textContent !== original || large.querySelector("script")) failures.push("Markdown complete original is not exact safe text");
  }
  const heldUntil = Date.now() / 1000 + 1800;
  S.limit = { until: heldUntil, resource: "core", reserved: false }; renderNotices();
  const limited = text(noticesEl), clock = new Date(heldUntil * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  if (!limited.includes("GitHub quota used up, resumes at " + clock) || /Could not load/.test(limited)) failures.push("quota notice: expected 'GitHub quota used up, resumes at " + clock + "', got " + JSON.stringify(limited));
  S.limit = { until: Date.now() / 1000 + 40 * 86400, resource: "core", reserved: false }; renderNotices();
  if (!text(noticesEl).includes(new Date(S.limit.until * 1000).toLocaleString())) failures.push("quota notice: a long wait does not show its date");
  S.limit = { until: 1e300, resource: "core", reserved: false }; renderNotices();
  if (!text(noticesEl).includes("the time requested by GitHub")) failures.push("quota notice: an unrepresentable deadline is not explained");
  S.limit = { until: heldUntil, resource: "core", reserved: true }; renderNotices();
  if (!/almost used up/.test(text(noticesEl))) failures.push("quota notice: no 'almost used up' text for the reserve");
  const kept = S.prs, body = { configured: S.configured, settings: S.settings, prs: kept };
  applyState(Object.assign({ rate_limit: { until: heldUntil, resource: "core", reserved: false } }, body));
  if (!S.limit || S.limit.until !== heldUntil) failures.push("quota notice: applyState did not keep rate_limit from the state answer");
  applyState(body);
  if (S.limit) failures.push("quota notice: applyState kept the limit after the answer dropped it");
  renderNotices();
  if (/GitHub quota/.test(text(noticesEl))) failures.push("quota notice: still shown after the limit cleared");
  // Reviewers: the OpenCode model is a dropdown of every listed model, and picking one and saving makes it the model reviews run with.
  await visit("#settings/reviewers", ST.root);
  const ocSel = ST.root.querySelector('select[data-fid="ocm"]');
  if (!ocSel || ocSel.children.length !== demoSettings.opencode_models.length) failures.push("#settings/reviewers: no OpenCode model dropdown with every listed model");
  else {
    ocSel.dispatchEvent({ type: "change", target: { value: "oc_glm_5" } });
    const save = ST.root.querySelector('[data-fid="save"]');
    if (!save || save.disabled) failures.push("#settings/reviewers: picking an OpenCode model did not enable Save");
    else {
      save.click();
      for (let i = 0; i < 20; i++) await tick();
      if (demoSettings.opencode_model !== "oc_glm_5" || S.settings.default_model !== "oc_glm_5") failures.push("#settings/reviewers: the picked OpenCode model was not saved as the model reviews use");
      const again = ST.root.querySelector('select[data-fid="ocm"]');
      const chosen = again && again.children.find(o => o.selected);
      if (!chosen || chosen.value !== "oc_glm_5") failures.push("#settings/reviewers: the dropdown does not show the saved model");
    }
  }
  // A server that lists no OpenCode models: the dropdown is off and says how to add them, and the OpenCode reviewer cannot be picked.
  const keep = { models: demoSettings.opencode_models, reviewer: demoSettings.default_reviewer, page: pages["#settings/reviewers"] };
  S.settings.opencode_models = demoSettings.opencode_models = [];
  S.settings.default_reviewer = demoSettings.default_reviewer = "claude";
  loc.hash = "#settings/providers"; for (let i = 0; i < 20; i++) await tick();
  await visit("#settings/reviewers", ST.root, p => {
    const sel = p.selects.find(x => x.label === "OpenCode model");
    if (!sel || !sel.disabled || !/OPENCODE_MODELS/.test(text(ST.root))) failures.push("#settings/reviewers without OpenCode models: the dropdown should be off and say how to list models");
    const ocBtn = ST.root.querySelector('[data-fid="rv-opencode"]');
    if (!ocBtn || !ocBtn.disabled) failures.push("#settings/reviewers without OpenCode models: OpenCode should not be pickable as the reviewer");
  });
  pages["#settings/reviewers (no OpenCode models)"] = pages["#settings/reviewers"];
  S.settings.opencode_models = demoSettings.opencode_models = keep.models;
  S.settings.default_reviewer = demoSettings.default_reviewer = keep.reviewer;
  const picked = demoSettings.opencode_model;
  S.settings.opencode_model = demoSettings.opencode_model = "";
  loc.hash = "#ready"; for (let i = 0; i < 20; i++) await tick();
  await visit("#settings/reviewers", ST.root);
  const unset = ST.root.querySelector('select[data-fid="ocm"]');
  const unsetPick = unset && unset.children.find(o => o.selected);
  if (!unsetPick || unsetPick.value !== "" || unset.children.length !== keep.models.length + 1) failures.push("#settings/reviewers with no OpenCode model picked: the dropdown should ask for one, so that picking any model is a change");
  S.settings.opencode_model = demoSettings.opencode_model = picked;
  pages["#settings/reviewers"] = keep.page;
  loc.hash = "#ready"; for (let i = 0; i < 20; i++) await tick();
  // Every option of every setting on every Settings tab, and on the Learning page, saves and shows again.
  for (const h of subs) {
    await visit(h, ST.root);
    await everyOption(h, ST.root, () => demoSettings, saveSettingsNow);
  }
  demoLearning.local_model.set = true;
  for (const sec of LEARN_SECTIONS) {
    await visit("#learning/" + sec.id, LP.root);
    await everyOption("#learning/" + sec.id, LP.root, () => demoLearning.settings);
  }
  loc.hash = ""; for (let i = 0; i < 20; i++) await tick();
  pages.options = options;
  // Learning opened from a Settings tab: its Back button returns to that Settings section, not to the pull request list.
  await visit("#settings/automation", ST.root);
  await visit("#learning", LP.root);
  const lpBack = LP.root.querySelector('[data-fid="lp-back"]');
  if (!lpBack || lpBack.textContent !== "← Settings") failures.push("#learning from Settings: Back should say it goes to Settings, got " + JSON.stringify(lpBack && lpBack.textContent));
  if (lpBack) lpBack.click();
  for (let i = 0; i < 20; i++) await tick();
  pages["learning-back-from-settings"] = { address: loc.hash, settings_open: !ST.root.hidden, learning_open: !LP.root.hidden };
  if (loc.hash !== "#settings/automation" || ST.root.hidden || !LP.root.hidden) failures.push("Back on Learning opened from Settings went to " + JSON.stringify(loc.hash) + " instead of #settings/automation");
  // Leaving Settings goes back to the pull request list and clears the address.
  loc.hash = "";
  for (let i = 0; i < 20; i++) await tick();
  if (!ST.root.hidden) failures.push("leaving #settings did not close Settings");
  // Settings > Presets: a preset shows what it changes before anything is saved, unsaved changes on another tab stop it, and applying one saves the
  // main and learning settings together while every setting stays editable on its own tab.
  const settle = async () => { for (let i = 0; i < 20; i++) await tick(); };
  const fid = id => ST.root.querySelector(`[data-fid="${id}"]`);
  const repaint = async () => { for (let i = 0; i < 2; i++) { fid("ps-prev-strict").click(); await settle(); } };
  loc.hash = "#settings/presets";
  await settle();
  if (ST.root.querySelectorAll(".spc .field").length !== 4) failures.push("presets: expected a row for each of the 4 presets");
  if (!fid("ps-prev-strict")) failures.push("presets: Strict has no Preview changes button");
  else {
    const before = JSON.stringify(S.settings);
    fid("ps-prev-strict").click();
    await settle();
    const pv = ST.root.querySelector("#ps-pv-strict");
    if (!pv) failures.push("presets: Preview changes did not show what Strict changes");
    else {
      if (fid("ps-prev-strict").getAttribute("aria-expanded") !== "true") failures.push("presets: the preview button does not say it is expanded");
      const rows = pv.querySelectorAll(".pstbl tbody tr"), said = /changes (\d+) setting/.exec(text(pv));
      if (!rows.length || !said || Number(said[1]) !== rows.length) failures.push("presets: the Strict preview's count does not match its rows: " + text(pv).slice(0, 200));
      for (const r of rows) {
        const cells = r.querySelectorAll("td").map(text);
        if (cells.length !== 3 || !cells[1] || cells[1] === cells[2]) failures.push("presets: a preview row does not show a change: " + JSON.stringify(cells));
      }
      if (JSON.stringify(S.settings) !== before) failures.push("presets: previewing saved the preset");
      const bad = nulls(pv);
      if (bad.length) failures.push("presets: the preview shows " + JSON.stringify(bad));
    }
    ST.draft.verify = !ST.draft.verify;
    await repaint();
    if (!fid("ps-apply-strict") || !fid("ps-apply-strict").disabled || !/unsaved changes on another tab/.test(text(ST.root))) failures.push("presets: Apply is not stopped by unsaved changes on another tab");
    ST.draft.verify = !ST.draft.verify;
    await repaint();
    const apply = fid("ps-apply-strict");
    if (!apply || apply.disabled) failures.push("presets: Apply Strict is missing or disabled");
    else {
      apply.click();
      await settle();
      const st = S.settings, picks = Object.hasOwn(st, "default_reviewer");
      if (picks ? st.default_reviewer !== "claude" || st.claude_model !== "opus" : st.default_model !== "opus") failures.push("presets: applying Strict did not make Claude Opus the reviewer");
      if (st.default_effort !== "high" || st.audit_every !== 5 || st.claude_cap !== 250000 || st.enforce_draft !== true || st.auto_review !== true) failures.push("presets: applying Strict did not save its settings");
      if (!/match Strict/.test(text(ST.root))) failures.push("presets: after applying Strict the page does not say the settings match it");
      if (!/All changes saved/.test(text(ST.root))) failures.push("presets: applying Strict left the settings looking unsaved");
      loc.hash = "#settings/check";
      await settle();
      const au = fid("au-5");
      if (!au || au.getAttribute("aria-checked") !== "true" || au.disabled) failures.push("presets: the Second check tab does not show Strict's full audit as an editable choice");
      loc.hash = "#learning/outcomes";
      await settle();
      const ls = (LP.data && LP.data.settings) || {};
      if (ls.approval !== true || ls.votes !== 5 || ls.block !== true || ls.block_severity !== "medium") failures.push("presets: applying Strict did not save the learning settings: " + JSON.stringify(ls));
    }
  }
  loc.hash = "";
  await settle();
  for (const sec of LEARN_SECTIONS) {
    await visit("#learning/" + sec.id, LP.root, p => {
      if (p.current.length !== 1 || p.current[0] !== sec.title) failures.push(`#learning/${sec.id}: the current tab should be "${sec.title}", got ${JSON.stringify(p.current)}`);
    });
  }
  // A lesson path with a comma or a space survives Edit: the editor lists one path per line and saves the same paths back.
  {
    const l2 = demoLearning.lessons.find(l => l.id === "L2"), original = l2.paths, tricky = ["src/a,b.cs", "assets/My Folder/**"];
    loc.hash = "";
    await settle();
    l2.paths = tricky;
    await visit("#learning/lessons", LP.root);
    const row = () => LP.root.querySelectorAll("li").find(li => li.querySelectorAll("strong").some(s => s.textContent === "L2"));
    const press = (li, label) => li.querySelectorAll("button").find(b => b.textContent === label).click();
    press(row(), "Edit");
    for (let i = 0; i < 20; i++) await tick();
    const box = LP.root.querySelectorAll("textarea").find(e => e.getAttribute("aria-label") === "Paths the lesson applies to");
    if (!box || box.value !== tricky.join("\n")) failures.push("lesson editor: paths shown as " + JSON.stringify(box && box.value) + " instead of one per line");
    if (box) press(box.closest("li"), "Save");
    for (let i = 0; i < 20; i++) await tick();
    if (JSON.stringify(l2.paths) !== JSON.stringify(tricky)) failures.push("lesson editor: Save changed the paths to " + JSON.stringify(l2.paths));
    l2.paths = original;
    loc.hash = "";
    await settle();
  }
  {
    const realFetch = sandbox.fetch, asked = {}, posts = [];
    let offline = true;
    const refuse = { "/review/api/chat/memory": [401, { error: "sign in" }], "/review/api/study": [500, { error: "disk" }] };
    let study = null;
    const reply = (status, body) => ({ ok: status < 400, status, json: async () => body });
    sandbox.__api.setDemo(false);
    sandbox.fetch = async (path, opt) => {
      const k = path.split("?")[0];
      asked[k] = (asked[k] || 0) + 1;
      if (k === "/review/api/learning") return reply(200, sandbox.__api.demoLearning);
      if (k === "/review/api/re-library") { if (offline) throw new Error("offline"); return reply(200, { available: true, docs: 0, symbols: 0, by_kind: {}, categories: [], status: {} }); }
      if (k === "/review/api/study" && opt && opt.method === "POST") { const b = JSON.parse(opt.body); posts.push(b.action + " " + Object.keys(b).filter(x => x !== "action").map(x => x + "=" + b[x]).join()); return reply(200, Object.assign({}, study, { config: Object.assign({}, study.config, b) })); }
      if (k === "/review/api/study" && study) return reply(200, study);
      if (k === "/review/api/chat/memory" && !refuse[k]) return reply(200, { entries: [] });
      return refuse[k] ? reply(refuse[k][0], refuse[k][1]) : reply(500, {});
    };
    const settle20 = async () => { for (let i = 0; i < 20; i++) await tick(); };
    const retry = () => LP.root.querySelectorAll("button").find(b => b.textContent === "Retry");
    const expect = (what, got, want) => { if (got !== want) failures.push(`#learning load errors: ${what}: got ${JSON.stringify(got)}, wanted ${JSON.stringify(want)}`); };
    await visit("#learning/brain", LP.root); await settle20();
    expect("Second Brain asked once", asked["/review/api/chat/memory"], 1);
    expect("Second Brain says why", /Could not load the Second Brain: sign in\./.test(text(LP.root)), true);
    retry().click(); await settle20();
    expect("Retry asks again once", asked["/review/api/chat/memory"], 2);
    await visit("#learning/re", LP.root); await settle20();
    expect("RE Library asked once when offline", asked["/review/api/re-library"], 1);
    expect("RE Library says why", /Could not load the RE Library: offline\./.test(text(LP.root)), true);
    expect("RE Library does not show an empty library", /0 docs/.test(text(LP.root)), false);
    await visit("#learning/study", LP.root); await settle20();
    expect("Auto-Study asked once", asked["/review/api/study"], 1);
    expect("Auto-Study says why", /Could not load the Auto-Study status: disk\./.test(text(LP.root)), true);
    expect("Auto-Study shows no switches after a failed load", LP.root.querySelectorAll(".switch").length, 0);
    study = { config: { enabled: true, curate_enabled: true, hourly_study_enabled: true, daily_critique_enabled: true }, stats: { last_error: "study: boom" }, latest_critique: {}, study_runs: [] };
    retry().click(); await settle20();
    expect("Auto-Study shows the four switches", LP.root.querySelectorAll(".switch").length, 4);
    expect("Auto-Study shows the last failure", /Last failure: study: boom/.test(text(LP.root)), true);
    LP.root.querySelectorAll(".switch").find(b => b.dataset.study === "daily_critique_enabled").click(); await settle20();
    expect("a switch saves with the save action", posts.join("|"), "save daily_critique_enabled=false");
    expect("the switch shows the saved state", LP.root.querySelectorAll(".switch").find(b => b.dataset.study === "daily_critique_enabled").getAttribute("aria-checked"), "false");
    for (const [old, now] of [["rules", "Standing Rules"], ["suppressed", "Automated Lessons"], ["overview", "Outcomes & Rules"], ["block", "Outcomes & Rules"]]) {
      await visit("#learning/" + old, LP.root);
      expect("old address #learning/" + old, LP.root.querySelectorAll('.sptabs a[aria-current="page"]').map(a => a.textContent).join(), now);
    }
    offline = false; delete refuse["/review/api/chat/memory"];
    for (const sub of ["brain", "re", "study"]) { await visit("#learning/" + sub, LP.root); retry()?.click(); await settle20(); }
    loc.hash = ""; await settle20();
    const delays = [], chatReads = () => asked["/review/api/chat"] || 0;
    const chat = { last_id: 0, me: "x", channels: [{ name: "general", count: 0 }], agents: [], profiles: {}, tasks: [], pinned: {}, reactions: {}, docs: [], messages: [] };
    const answering = sandbox.fetch, realTimeout = sandbox.setTimeout;
    sandbox.fetch = async (path, opt) => path.split("?")[0] === "/review/api/chat" ? (asked["/review/api/chat"] = chatReads() + 1, reply(200, chat)) : answering(path, opt);
    sandbox.setTimeout = (f, ms) => { if (ms >= 1000) { delays.push(ms); return 0; } return realTimeout(f, ms); };
    doc.hidden = true;
    loc.hash = "#chat"; await settle20();
    expect("a hidden tab reads the chat once and sets no poll timer", [chatReads(), delays.length].join(), "1,0");
    sandbox.__api.setDemo(true);
    doc.hidden = false; (doc.listeners.visibilitychange || []).forEach(f => f({ type: "visibilitychange" })); await settle20();
    expect("showing the tab polls again at once", delays.join(), "3000");
    sandbox.__api.setDemo(false); delays.length = 0;
    sandbox.fetch = async (path, opt) => path.split("?")[0] === "/review/api/chat" ? Promise.reject(new Error("offline")) : answering(path, opt);
    await sandbox.__api.loadChat(false).catch(e => expect("a failed chat read does not throw", e.message, "")); await settle20();
    expect("a failed chat read still sets the next poll", delays.join(), "3000");
    sandbox.__api.setDemo(true);
    loc.hash = ""; await settle20();
    sandbox.setTimeout = realTimeout; sandbox.fetch = realFetch;
  }
  // The map: never empty, every group as a hub with its dots, labels that do not overlap, a plain summary, a side panel that explains a dot and
  // can undo a lesson, a scope picker, search and the links toggle.
  {
    const settle20 = async () => { for (let i = 0; i < 20; i++) await tick(); };
    LP.filter = "";
    await visit("#learning/graph", LP.root);
    await settle20();
    const g = {};
    const dots = () => GR.svg ? GR.svg.querySelectorAll("[data-nid]") : [];
    const panelHead = () => (LP.root.querySelector("#kgPanelHead") || { textContent: "" }).textContent;
    const buttons = () => LP.root.querySelectorAll(".kgpanel button").map(b => b.textContent);
    const node = id => dots().find(d => d.dataset.nid === id);
    const cls = id => (node(id) || { getAttribute: () => "" }).getAttribute("class") || "";
    g.dots = dots().length;
    g.types = [...new Set(GR.nodes.map(n => n.type))].sort();
    g.hubs = GR.nodes.filter(n => n.type === "hub").length;
    g.empty_hubs = GR.nodes.filter(n => n.type === "hub" && !GR.nodes.some(m => m.hub === n.id)).map(n => n.id);
    g.overlaps = grOverlaps();
    g.page_select = !!LP.root.querySelector(".sphead select");
    g.summary = LP.root.querySelectorAll(".kgsum li").map(li => li.textContent);
    g.panel_empty = panelHead();
    g.panel_read = LP.root.querySelectorAll(".kgpanel h5").some(h => h.textContent === "How to read it") && !!LP.root.querySelector(".kgpanel .kgsum li");
    // The side panel's pick list: one coloured dot per group, the way a browser draws it.
    const panelDots = () => LP.root.querySelectorAll(".kgpanel .kgdot").map(d => d.style.background || "");
    g.panel_groups = { items: LP.root.querySelectorAll(".kgpanel .kgev li").length, colours: panelDots() };
    // Labels are written out in full (wrapped, never cut short by the page), and the map opens big enough to read.
    const words = d => d.querySelectorAll("tspan").filter(x => !/kgsub/.test(String(x.getAttribute("class") || x.className || ""))).map(x => x.textContent).join(" ");
    g.cut = dots().filter(d => { const n = GR.byId.get(d.dataset.nid); return n && /…/.test(words(d)) && !/…/.test(String(n.label)); }).map(d => d.dataset.nid);
    g.fit = Math.round(GR.view.k * 100) / 100;
    g.hub_names = dots().filter(d => (GR.byId.get(d.dataset.nid) || {}).type === "hub").map(d => words(d).replace(/\s+/g, " ") === String(GR.byId.get(d.dataset.nid).label).replace(/\s+/g, " "));
    g.bad_positions = dots().filter(d => !/^translate\(-?\d+(\.\d+)? -?\d+(\.\d+)?\)$/.test(String(d.getAttribute("transform") || ""))).length;
    g.glow = !!GR.svg.querySelector("filter") && GR.nodes.filter(n => n.type === "hub").every(n => n.g.querySelector("path"));
    // A summary sentence picks its dot and opens the lesson in the side panel.
    const hiddenLine = LP.root.querySelectorAll(".kgsum li button").find(b => /asks? the reviewer to skip/.test(b.textContent));
    if (hiddenLine) hiddenLine.click();
    await settle20();
    g.picked = GR.sel; g.panel_lesson = panelHead(); g.lesson_buttons = buttons();
    g.lesson_text = (LP.root.querySelector(".kglesson") || { textContent: "" }).textContent;
    g.evidence = LP.root.querySelectorAll(".kgpanel .kgev li").length;
    g.selected_class = cls(GR.sel);
    // Undo turns the auto lesson off; the map reloads, keeps its layout and shows it dim, and Turn on brings it back.
    const before = GR.byId.get(GR.sel), at = before && [before.x, before.y];
    const undo = LP.root.querySelectorAll(".kgpanel button").find(b => b.textContent === "Undo");
    if (undo) undo.click();
    await settle20();
    const l4 = demoLearning.lessons.find(l => l.id === "L4"), id4 = "lesson:L4", after = GR.byId.get(id4);
    g.after_undo = { status: l4 && l4.status, cls: cls(id4), buttons: buttons(), kept: !!after && after.x === at[0] && after.y === at[1] };
    const on = LP.root.querySelectorAll(".kgpanel button").find(b => b.textContent === "Turn on");
    if (on) on.click();
    await settle20();
    g.after_turn_on = l4 && l4.status;
    // Keyboard: Enter on a dot picks it; Escape clears.
    GR.svg.dispatchEvent({ type: "keydown", key: "Enter", target: node("kind:security"), preventDefault() {} });
    await settle20();
    g.keyboard = { picked: GR.sel, head: panelHead() };
    GR.svg.dispatchEvent({ type: "keydown", key: "Escape", target: GR.svg, preventDefault() {} });
    await settle20();
    g.escape = GR.sel;
    // A hub lists what is in it.
    GR.svg.dispatchEvent({ type: "keydown", key: "Enter", target: node("hub:lessons"), preventDefault() {} });
    await settle20();
    g.hub = { head: panelHead(), items: LP.root.querySelectorAll(".kgpanel .kgev li").length, colours: panelDots() };
    GR.svg.dispatchEvent({ type: "keydown", key: "Escape", target: GR.svg, preventDefault() {} });
    // Hiding the links between groups hides the dotted lines.
    const links = LP.root.querySelectorAll(".kgbar button").find(b => b.textContent === "Links between groups");
    if (links) links.click();
    await settle20();
    g.links_hidden = GR.edges.filter(e => e.kind === "link").every(e => e.el.style.display === "none") && GR.edges.some(e => e.kind === "link");
    const links2 = LP.root.querySelectorAll(".kgbar button").find(b => b.textContent === "Links between groups");
    if (links2) links2.click();
    await settle20();
    const input = LP.root.querySelector(".kgbar input");
    input.value = "uploader"; input.dispatchEvent({ type: "input", target: input });
    await settle20();
    g.search = (LP.root.querySelector("#kgFound") || { textContent: "" }).textContent;
    g.faded = dots().filter(d => /\bfade\b/.test(String(d.getAttribute("class") || ""))).length;
    input.value = ""; input.dispatchEvent({ type: "input", target: input });
    // A repository picked on the map narrows it to what was learned there; lessons stay shared, so one learned in both repositories stays.
    const pick = async value => { const sel = LP.root.querySelector(".kgbar select"); sel.value = value; sel.dispatchEvent({ type: "change", target: sel }); await settle20(); await visit("#learning/graph", LP.root); };
    const scope = LP.root.querySelector(".kgbar select");
    g.scopes = scope ? scope.querySelectorAll("option").map(o => o.value) : [];
    await pick("repo:" + demoLearning.repos[1]);
    g.one = { scope: GR.scope, l4: !!GR.byId.get("lesson:L4"), l2: !!GR.byId.get("lesson:L2"), overlaps: grOverlaps() };
    // Nothing reviewed or learned anywhere yet still draws every group, with dim dots that say what will appear.
    const keep = { lessons: demoLearning.lessons, metrics: demoLearning.metrics };
    demoLearning.lessons = []; demoLearning.metrics = { total: {}, by_repo: {}, by_kind: {} };
    await pick("");
    g.empty = { scope: GR.scope, dots: GR.nodes.length, hubs: GR.nodes.filter(n => n.type === "hub").length, none: GR.nodes.filter(n => n.type === "none").map(n => n.id).sort(),
      overlaps: grOverlaps(), first: (LP.root.querySelector(".kgsum li") || { textContent: "" }).textContent, canvas: !!LP.root.querySelector(".kg svg") };
    Object.assign(demoLearning, keep);
    await pick("repo:" + demoLearning.repos[0]);
    await pick("");
    pages.graph = g;
    const want = [[g.dots >= 40, "fewer than 40 dots"], [["center", "file", "hub", "kind", "lesson", "outcome", "pr", "repo", "reviewer", "rule"].every(t => g.types.includes(t)), "missing dot types " + g.types],
      [g.hubs >= 8 && !g.empty_hubs.length, "hubs " + g.hubs + " empty " + g.empty_hubs], [!g.overlaps.length, "labels overlap " + JSON.stringify(g.overlaps.slice(0, 5))],
      [!g.page_select, "the page-wide repository picker shows on the map"], [g.summary.length >= 3, "no summary"], [g.glow, "hubs without glow or icons"],
      [g.panel_empty === "What it has learned so far" && g.panel_read, "panel does not open on the summary and how to read the map"], [!g.bad_positions, "dots without a position"], [/^lesson:/.test(g.picked), "summary did not pick a lesson"],
      [g.panel_lesson === "What it learned", "lesson panel heading"], [g.lesson_buttons.includes("Undo"), "no Undo"], [g.evidence > 0, "no evidence"], [/\bsel\b/.test(g.selected_class), "picked dot not marked"],
      [g.after_undo.status === "disabled" && /\bfaint\b/.test(g.after_undo.cls) && g.after_undo.buttons.includes("Turn on") && g.after_undo.kept, "Undo did not turn the lesson off in place " + JSON.stringify(g.after_undo)],
      [g.after_turn_on === "active", "Turn on did not work"], [g.keyboard.picked === "kind:security" && g.keyboard.head === "Security findings", "keyboard pick " + JSON.stringify(g.keyboard)],
      [g.escape === "", "Escape did not clear"], [g.hub.head === "Lessons" && g.hub.items >= 4, "hub panel " + JSON.stringify(g.hub)], [g.links_hidden, "links toggle"],
      [/match/.test(g.search) && g.faded > 0, "search " + g.search], [g.scopes.length >= 3 && g.scopes[0] === "", "scope picker " + g.scopes], [g.one.scope === "repo:" + demoLearning.repos[1] && g.one.l4 && !g.one.l2 && !g.one.overlaps.length, "repository scope " + JSON.stringify(g.one)],
      [g.empty.canvas && g.empty.hubs >= 8 && g.empty.dots >= 25 && ["none:files", "none:lessons", "none:prs"].every(x => g.empty.none.includes(x)) && !g.empty.overlaps.length && /^Nothing reviewed yet/.test(g.empty.first),
        "empty map " + JSON.stringify(g.empty)]];
    for (const [ok, why] of want) if (!ok) failures.push("#learning/graph: " + why);
  }
  // Learning opened from the pull request list: Back returns to the list.
  loc.hash = "";
  for (let i = 0; i < 20; i++) await tick();
  await visit("#learning", LP.root);
  const listBack = LP.root.querySelector('[data-fid="lp-back"]');
  if (listBack) listBack.click();
  for (let i = 0; i < 20; i++) await tick();
  pages["learning-back-from-list"] = { address: loc.hash, settings_open: !ST.root.hidden, learning_open: !LP.root.hidden };
  if (loc.hash !== "" || !ST.root.hidden || !LP.root.hidden) failures.push("Back on Learning opened from the list went to " + JSON.stringify(loc.hash));
  // Logs: one tab and address per source, newest first, every stack trace collapsed until opened.
  for (const src of LOG_SOURCES) {
    const h = src.id ? "#logs/" + src.id : "#logs";
    await visit(h, LG.root, p => {
      if (p.title !== "Logs") failures.push(`${h}: title is ${JSON.stringify(p.title)}`);
      if (p.current.length !== 1 || !p.current[0].startsWith(src.title)) failures.push(`${h}: the current tab should be "${src.title}", got ${JSON.stringify(p.current)}`);
    });
    const rows = LG.root.querySelectorAll(".lgtbl tbody tr"), traces = LG.root.querySelectorAll("details.lgtrace");
    Object.assign(pages[h], { entries: rows.length, traces: traces.length, open_traces: traces.filter(d => d.open).length,
      sources: rows.map(r => r.querySelector(".lg-src").textContent), times: LG.data ? LG.data.entries.map(e => e.last_at || e.at) : [] });
    if (traces.some(d => d.open)) failures.push(`${h}: a stack trace is open by default`);
    if (/oc_sk_|sk-ant-|github_pat_|ghp_/.test(text(LG.root))) failures.push(`${h}: shows something that looks like a key`);
  }
  // Ready to merge: the top-bar button opens #ready, which lists the ready pull requests (newest mark first) and the open ones that are not,
  // each with why. Nothing on the page merges. The settings it mentions change what it shows, and Back returns to the pull request list.
  loc.hash = ""; await settle();
  loc.hash = "#ready"; await settle();
  const rdRead = () => ({
    address: loc.hash, shown: !RD.root.hidden, pressed: RD.btn ? RD.btn.getAttribute("aria-pressed") : String(!RD.root.hidden),
    title: RD.root.querySelector("h2")?.textContent,
    ready: RD.root.querySelectorAll("#rd-ready .rd-entry").map(r => r.dataset.key),
    others: RD.root.querySelectorAll("#rd-attention .rd-entry").map(r => r.dataset.key),
    drafts: RD.root.querySelectorAll("#rd-drafts .rd-entry").map(r => r.dataset.key),
    commits: RD.root.querySelectorAll("#rd-ready code").map(text),
    marked: RD.root.querySelectorAll("#rd-ready time").length,
    reasons: RD.root.querySelectorAll(".rd-reason p").map(text),
    chips: RD.root.querySelectorAll("#rd-ready .rd-context .chip").map(text),
    notices: RD.root.querySelectorAll(".rd-notice").map(text),
    merge_buttons: RD.root.querySelectorAll("button").filter(b => /merge/i.test(b.textContent)).length
  });
  const rd = { opened: rdRead() };
  await visit("#ready", RD.root, p => { if (p.title !== "Ready to merge") failures.push("#ready: wrong title"); });
  rd.page = rdRead();
  if (rd.opened.address !== "#ready" || !rd.page.shown || rd.page.pressed !== "true" ||
      rd.page.ready.length < 1 || rd.page.others.length < 3 || rd.page.marked !== rd.page.ready.length ||
      !rd.page.commits.every(c => /^[0-9a-f]{7}$/.test(c)) || !rd.page.reasons.every(r => /\.$/.test(r)) || rd.page.merge_buttons)
    failures.push("#ready: readiness lanes or evidence incorrect " + JSON.stringify(rd.page));
  const rdFilter = selector => RD.root.querySelector(selector);
  rdFilter('[data-view="ready"]').click();
  if (!rdRead().ready.length || rdRead().others.length) failures.push("#ready: Ready metric did not filter");
  rdFilter('[data-view="attention"]').click();
  const rdBlockerSelect = rdFilter('[data-fid="rdblocker"]');
  rdBlockerSelect.value = "findings";
  rdBlockerSelect.dispatchEvent({ type: "change", target: rdBlockerSelect });
  if (rdRead().others.length !== 2 || !rdRead().reasons.every(r => /open finding/.test(r))) failures.push("#ready: blocker category did not filter");
  const rdSearch = rdFilter("#rdq");
  rdSearch.value = "example-tools #409";
  rdSearch.dispatchEvent({ type: "input", target: rdSearch });
  if (rdRead().others.join() !== "example-org/example-tools#409" || rdSearch !== rdFilter("#rdq")) failures.push("#ready: combined search or stable input failed");
  rdFilter(".rd-filterbar button").click();
  if (rdRead().ready.length !== rd.page.ready.length || rdRead().others.length !== rd.page.others.length) failures.push("#ready: clearing filters did not restore both lanes");
  const staleOther = RD.data.others.find(row => byKey.has(keyOf(row)) && row.sha);
  if (!staleOther) failures.push("#ready: missing attention fixture for stale snapshot checks");
  else {
    const staleKey = keyOf(staleOther), current = byKey.get(staleKey), savedError = RD.error;
    RD.error = "offline";
    byKey.delete(staleKey); paintReady();
    if (rdRead().others.includes(staleKey)) failures.push("#ready: a closed PR remained in the attention lane after a failed refresh");
    byKey.set(staleKey, Object.assign({}, current, { sha: "new-head" })); paintReady();
    if (rdRead().others.includes(staleKey)) failures.push("#ready: an old-head reason remained in the attention lane after a failed refresh");
    byKey.set(staleKey, current); RD.error = savedError; paintReady();
  }
  const draftsButton = rdFilter('[data-view="drafts"]');
  if (rdRead().drafts.length) failures.push("#ready: drafts appeared in the default readiness list");
  draftsButton.click();
  if (rdRead().drafts.sort().join() !== "example-org/example-repo#1036,example-org/example-tools#401" ||
      rdRead().ready.length || rdRead().others.length || !rdBlockerSelect.disabled ||
      draftsButton.getAttribute("aria-pressed") !== "true")
    failures.push("#ready: Drafts did not isolate open draft pull requests " + JSON.stringify(rdRead()));
  rdSearch.value = "#401";
  rdSearch.dispatchEvent({ type: "input", target: rdSearch });
  if (rdRead().drafts.join() !== "example-org/example-tools#401") failures.push("#ready: draft search did not filter");
  rdSearch.value = "#412";
  rdSearch.dispatchEvent({ type: "input", target: rdSearch });
  if (rdRead().drafts.length || !/No draft pull requests match/.test(text(RD.root))) failures.push("#ready: draft empty state");
  rdFilter(".rd-filterbar button").click();
  const moved = demoPrs.find(pr => pr.repo === "example-org/example-tools" && pr.number === 412);
  moved.draft = true;
  await load(true); await settle();
  if (rdRead().ready.includes("example-org/example-tools#412"))
    failures.push("#ready: a same-commit draft transition left a stale Ready row");
  draftsButton.click();
  if (!rdRead().drafts.includes("example-org/example-tools#412")) failures.push("#ready: moved PR missing from Drafts");
  moved.draft = false;
  rdFilter('[data-fid="rdrefresh"]').click(); await settle();
  if (rdRead().drafts.includes("example-org/example-tools#412")) failures.push("#ready: non-draft persisted in Drafts");
  draftsButton.click();
  const savedReady = RD.data.ready;
  RD.data.ready = [];
  rdFilter('[data-view="attention"]').click();
  rdFilter('[data-view="attention"]').click();
  if (rdRead().ready.length || !rdRead().others.length || !/Nothing is ready yet/.test(text(RD.root)))
    failures.push("#ready: zero-ready screen does not prioritize blockers");
  RD.data.ready = savedReady;
  demoSettings.ready_allows = "low"; demoSettings.ready_status = false;
  RD.root.querySelector('[data-fid="rdrefresh"]').click(); await settle();
  rd.allows_low = rdRead();
  const rdText = text(RD.root);
  if (!/allowed finding/.test(rdText) || !rd.allows_low.notices.some(c => /switched off/.test(c)) || !rd.allows_low.notices.some(c => /Security findings always block/.test(c)))
    failures.push("#ready: wrong policy notices or finding exception " + JSON.stringify(rd.allows_low));
  demoSettings.ready_allows = "none"; demoSettings.ready_status = true;
  rdFilter('[data-view="drafts"]').click();
  if (!/title or branch says work is in progress/.test(text(RD.root)) || !/CI was failing/.test(text(RD.root)) ||
      RD.root.querySelectorAll("#rd-drafts .rd-run").length)
    failures.push("#ready: Drafts did not show known reasons or offered a review");
  rdFilter('[data-view="drafts"]').click();
  const reviewDemo = demoPrs.find(p => p.number === 1041), savedReviews = reviewDemo.reviews;
  const findReviewRow = () => RD.root.querySelectorAll(".rd-entry").find(el => el.dataset.key === "example-org/example-repo#1041");
  const goReview = findReviewRow()?.querySelector(".rd-run");
  if (!goReview) failures.push("#ready: missing Review button");
  else {
    goReview.click();
    const inFlight = findReviewRow()?.querySelector(".rd-run");
    inFlight?.click();
    if (inFlight?.getAttribute("aria-disabled") !== "true" || !/Queueing review/.test(text(findReviewRow())))
      failures.push("#ready: review was not locked during the request");
    await settle();
    const queued = reviewDemo.reviews.find(r => r.state === "queued" || r.state === "running");
    if (!queued || !/Review (queued|running)/.test(text(findReviewRow()))) failures.push("#ready: review never appeared in the queue");
    if (queued) {
      queued.state = "running";
      await load(true); await settle();
      if (!/Review running/.test(text(findReviewRow()))) failures.push("#ready: running state did not appear on the row");
      queued.state = "done"; queued.finished = Math.floor(Date.now() / 1000);
      await load(true); await settle();
      if (!rdRead().ready.includes("example-org/example-repo#1041") || rdRead().others.includes("example-org/example-repo#1041"))
        failures.push("#ready: completed clean review did not move to Ready");
    }
    reviewDemo.reviews = savedReviews;
    await load(true); await settle();
  }
  if (/oc_sk_|sk-ant-|github_pat_|ghp_/.test(text(RD.root))) failures.push("#ready: shows something that looks like a key");
  RD.root.querySelector('[data-fid="back"]').click(); await settle();
  rd.back = { address: loc.hash, page_hidden: RD.root.hidden, pressed: RD.btn.getAttribute("aria-pressed"), list_shown: !doc.getElementById("tablewrap").hidden };
  if (rd.back.address !== "" || !rd.back.page_hidden || rd.back.pressed !== "false" || !rd.back.list_shown) failures.push("Back from #ready: " + JSON.stringify(rd.back));
  pages.ready = rd;
  {
    const root = doc.getElementById("goals");
    const field = fid => root.querySelector(`[data-fid="${fid}"]`);
    const cards = () => root.querySelectorAll(".gl-card");
    const names = () => cards().map(c => text(c.querySelector(".gl-card-title")));
    const card = name => cards().find(c => text(c.querySelector(".gl-card-title")) === name);
    const bar = node => node.querySelectorAll(".gl-seg").map(x => x.style.flexGrow + ":" + x.querySelector(".gl-fill").style.width).join(" ");
    const boxes = () => root.querySelectorAll(".gl-seg-card .gl-list input");
    const progress = () => text(root.querySelector(".gld-hero .gl-count")).split(" · Updated")[0];
    const title = () => text(root.querySelector("#glTitle"));
    const tabs = () => root.querySelectorAll(".gld-tab").map(text);
    const button = label => [...root.querySelectorAll("button")].find(b => text(b) === label);
    const open = async name => { card(name).click(); await settle(); };
    const back = async () => { field("gld-back").click(); await settle(); };
    const ensureAdd = async () => { if (!field("add-goal")) { button("+ New goal").click(); await settle(); } };
    const type = (fid, value) => { const box = field(fid); box.value = value; box.dispatchEvent({ type: "input", target: box }); return box; };
    const add = async (fid, value) => { type(fid, value).dispatchEvent({ type: "keydown", key: "Enter", preventDefault() {} }); await settle(); };
    const tickBox = async i => { const box = boxes()[i]; box.checked = !box.checked; box.dispatchEvent({ type: "change", target: box }); await settle(); };
    const expect = (what, got, want) => { if (got !== want) failures.push(`#goals: ${what}: got ${JSON.stringify(got)}, wanted ${JSON.stringify(want)}`); };
    loc.hash = ""; await settle();
    doc.getElementById("goalsBtn").click(); await settle();
    expect("its heading", text(root.querySelector("h2")), "Goals");
    expect("the pull request list is hidden", doc.getElementById("tablewrap").hidden, true);
    await visit("#goals", root, p => { if (p.title !== "Goals") failures.push("#goals: wrong title"); });
    expect("button", doc.getElementById("goalsBtn").getAttribute("aria-pressed"), "true");
    expect("goals", names().join(), "Ship version 1.0,Faster reviews");
    expect("a card's progress", text(card("Ship version 1.0").querySelector(".gl-count")), "3/7 milestones");
    expect("segments in the bar", bar(card("Ship version 1.0")), "2:100% 3:33% 2:0%");
    await open("Ship version 1.0");
    expect("the workspace", [title(), boxes().length].join(), "Ship version 1.0,7");
    expect("the workspace tabs", tabs().join(), "Milestones (3/7),Target Projection,Live CodeGraph");
    expect("its progress", progress(), "3 of 7 milestones · 42%");
    await tickBox(3);
    expect("progress after a tick", progress(), "4 of 7 milestones · 57%");
    await back();
    expect("back to the index", [names().length, !!card("Ship version 1.0")].join(), "2,true");
    await ensureAdd();
    type("add-goal", "half typed");
    doc.getElementById("goalsBtn").click(); await settle();
    doc.getElementById("goalsBtn").click(); await settle();
    await ensureAdd();
    expect("typed text after a repaint", field("add-goal").value, "half typed");
    await add("add-goal", "Docs");
    expect("a new goal opens", [title(), progress()].join(), "Docs,No milestones yet");
    expect("its box is closed again", field("add-goal") === null, true);
    await add("add-segment-demo1", "Guides");
    await add("add-milestone-demo1-demo2", "Install");
    type("add-milestone-demo1-demo2", "Upgrade"); field("addbtn-milestone-demo1-demo2").click(); await settle();
    await tickBox(0);
    expect("the new goal's progress", progress() + " | " + bar(root.querySelector(".gld-hero")), "1 of 2 milestones · 50% | 2:50%");
    field("Delete-demo1-demo2-demo3").focus(); sandbox.confirm = () => true; field("Delete-demo1-demo2-demo3").click(); await settle();
    expect("milestone deleted", boxes().length, 1);
    sandbox.prompt = () => "Handbook"; field("Rename-demo1").click(); await settle();
    expect("rename", title(), "Handbook");
    await back();
    expect("the renamed goal is in the index", names().join(), "Ship version 1.0,Faster reviews,Handbook");
    sandbox.confirm = () => false; await open("Handbook"); field("Delete-demo1").click(); await settle(); await back();
    expect("delete refused", names().join(), "Ship version 1.0,Faster reviews,Handbook");
    sandbox.confirm = () => true; await open("Handbook"); field("Delete-demo1").click(); await settle();
    expect("delete", names().join(), "Ship version 1.0,Faster reviews");
    const realFetch = sandbox.fetch, sent = [];
    sandbox.__api.setDemo(false);
    sandbox.fetch = async (path, opt) => {
      if (path !== "/review/api/goals") throw new Error("offline");
      const post = !!opt && opt.method === "POST";
      if (post) sent.push([opt.headers["X-Requested-With"], opt.body].join(" "));
      return { ok: !post, status: post ? 400 : 200, json: async () => (post ? { error: "At most 50 goals fit here." } : { goals: [] }) };
    };
    await ensureAdd();
    field("add-goal").focus(); field("add-goal").setSelectionRange(0, 0);
    await add("add-goal", "One too many");
    expect("request", sent.join(), 'pr-review {"action":"add","title":"One too many"}');
    expect("refused save is explained", /Could not save: At most 50 goals fit here\./.test(text(doc.getElementById("toasts"))), true);
    expect("typed text after a refused save", field("add-goal").value, "One too many");
    expect("the list is read again", /No goals yet/.test(text(root)), true);
    const held = [];
    sandbox.fetch = (path, opt) => path !== "/review/api/goals" ? Promise.reject(new Error("offline")) : new Promise(done => held.push({
      post: !!opt && opt.method === "POST", signal: opt && opt.signal, answer: async (status, body) => { done({ ok: status < 400, status, json: async () => body }); await settle(); },
      timeOut: async () => { done(Promise.reject(Object.assign(new Error("signal timed out"), { name: "TimeoutError" }))); await settle(); } }));
    const goal = (id, title, ...ticked) => ({ id, title, segments: [{ id: id + "s", title: "Only", milestones: ticked.map((done, i) => ({ id: id + "m" + i, title: "Step " + i, done })) }] });
    const reopen = async () => { doc.getElementById("goalsBtn").click(); await settle(); doc.getElementById("goalsBtn").click(); await settle(); if (field("gld-back")) await back(); await ensureAdd(); };
    await reopen();
    await held.shift().answer(500, { error: "disk" });
    expect("failed load is explained", /Could not load the goals: disk\./.test(text(root)), true);
    button("Try again").click(); await settle();
    await held.shift().answer(200, { goals: [goal("a", "Alpha", false, false)] });
    expect("Try again", [names().join(), /Could not load/.test(text(root))].join(), "Alpha,false");
    await reopen();
    const slow = held.shift();
    await add("add-goal", "Beta");
    const saved = held.shift();
    expect("a save is given up in time", !!saved.signal, true);
    await saved.answer(200, { goals: [goal("a", "Alpha", false, false), goal("b", "Beta")] });
    await slow.answer(200, { goals: [goal("a", "Alpha", false, false)] });
    if (field("gld-back")) await back();
    expect("a late load does not undo a save", names().join(), "Alpha,Beta");
    await open("Alpha");
    await tickBox(0); await tickBox(1);
    expect("saves go one at a time", held.length, 1);
    await held.shift().answer(200, { goals: [goal("a", "Alpha", true, false)] });
    expect("the waiting tick stays ticked", boxes().map(x => !!x.checked).join(), "true,true");
    await held.shift().answer(200, { goals: [goal("a", "Alpha", true, true)] });
    expect("both ticks saved", progress(), "2 of 2 milestones · 100%");
    const ticked = () => boxes().map(x => !!x.checked).join();
    await reopen(); await open("Alpha");
    await held.shift().answer(200, { goals: [goal("a", "Alpha", false, true)] });
    expect("a saved tick follows the server afterwards", ticked(), "false,true");
    await tickBox(0); await tickBox(0);
    await held.shift().answer(200, { goals: [goal("a", "Alpha", true, true)] });
    expect("the newest tick of one box wins", ticked(), "false,true");
    await held.shift().answer(200, { goals: [goal("a", "Alpha", true, true)] });
    await tickBox(0); await tickBox(1);
    await held.shift().timeOut();
    expect("a timed-out save is explained", /Could not save: the server did not answer in time\./.test(text(doc.getElementById("toasts"))), true);
    expect("its tick goes back at once", ticked(), "true,false");
    expect("a hung reload does not hold the next save", held.map(h => h.post).join(), "false,true");
    const hung = held.shift();
    await held.shift().answer(200, { goals: [goal("a", "Alpha", true, false)] });
    await hung.answer(200, { goals: [goal("a", "Alpha", true, true)] });
    await reopen(); await open("Alpha");
    await held.shift().answer(200, { goals: [goal("a", "Alpha", true, true)] });
    await tickBox(1);
    await held.shift().answer(400, { error: "no" });
    await held.shift().answer(200, { goals: [goal("a", "Alpha", true, true)] });
    expect("a refused tick goes back", boxes().map(x => !!x.checked).join(), "true,true");
    await tickBox(0);
    await held.shift().answer(200, {});
    expect("an incomplete answer is explained", /Could not save: the server's answer was incomplete\./.test(text(doc.getElementById("toasts"))), true);
    await held.shift()?.answer(200, { goals: [goal("a", "Alpha", true, true)] });
    expect("an incomplete answer keeps the list", title(), "Alpha");
    sandbox.__api.setDemo(true); sandbox.fetch = realFetch;
    if (field("gld-back")) await back();
    loc.hash = ""; await settle();
    loc.hash = "#goals/g2"; await settle();
    expect("direct goal url opens that goal", [loc.hash, title()].join(), "#goals/g2,Faster reviews");
    loc.hash = "#goals/g1/graph"; await settle();
    expect("direct goal url with tab opens that goal", [loc.hash, title()].join(), "#goals/g1/graph,Ship version 1.0");
    await back();
    expect("all goals resets hash", loc.hash, "#goals");
    button("← Back").click(); await settle();
    expect("Back", [loc.hash, root.hidden, doc.getElementById("goalsBtn").getAttribute("aria-pressed"), doc.getElementById("tablewrap").hidden].join(), ",true,false,false");
  }
  // Code graphs: the top-bar button opens #codegraphs; files and repositories are sent to be built, a build is watched until it ends, and saved
  // graphs open in the same viewer as the review drawer.
  {
    const root = doc.getElementById("codegraphs"), button = doc.getElementById("codegraphsBtn"), CG = sandbox.__api.CG;
    const expect = (what, got, want) => { if (got !== want) failures.push(`#codegraphs: ${what}: got ${JSON.stringify(got)}, wanted ${JSON.stringify(want)}`); };
    const says = pattern => pattern.test(text(root));
    const toasts = () => text(doc.getElementById("toasts"));
    const entries = () => root.querySelectorAll(".cg-grid li .cg-graph-title").map(text);
    const press = fid => root.querySelector(`[data-fid="${fid}"]`).click();
    const named = label => root.querySelectorAll("button").find(b => b.textContent === label);
    const view = () => root.querySelector(".cg-card.rg-panel");
    const escape = async target => { (doc.listeners.keydown || []).forEach(f => f({ type: "keydown", key: "Escape", target, preventDefault() {} })); await settle(); };
    const pick = async (input, chosen) => { input.files = chosen; input.dispatchEvent({ type: "change", target: input }); await settle(); };
    const file = (path, body, size) => ({ name: path.split("/").pop(), webkitRelativePath: path.includes("/") ? path : "", size: size === undefined ? body.length : size, text: async () => body });
    loc.hash = ""; await settle();
    button.click(); await settle();
    await visit("#codegraphs", root, p => { if (p.title !== "Code graphs") failures.push("#codegraphs: wrong title"); });
    expect("shown", [root.hidden, button.getAttribute("aria-pressed"), doc.getElementById("tablewrap").hidden].join(), "false,true,true");
    expect("saved graphs", entries().join(), "sample-project");
    const studio = root.querySelectorAll(".cg-studio-card").map(c => c.getAttribute("aria-label"));
    expect("the studio cards are shown", studio.join(), "Build from a repository,Upload local code");
    expect("shortcuts drawer exists", root.querySelector(".cg-shortcuts").getAttribute("aria-label"), "Graph controls");
    expect("every rule", root.querySelectorAll(".cg-rules li b").map(text).join(), "Interactive canvas,Multiple layouts,Weighted edges,Live filters,Inspector & drill-down,Breadcrumb navigation");
    expect("files that are not in the graph", says(/Not in the graph \(CodeGraph cannot read them\): notes\.txt\./), true);
    const { files, folder, repo, build } = CG.parts;
    expect("folder picker", folder.getAttribute("webkitdirectory"), "");
    press("open-graph:demo"); await settle();
    expect("graph opens", [!!view(), says(/Graph of sample-project/), !!view()?.querySelector(".rg-canvas"), !!view()?.querySelector(".rg-inspector")].join(), "true,true,true,true");
    expect("focus on the graph", doc.activeElement.tagName + " " + doc.activeElement.textContent, "H3 sample-project");
    // Select src in the inspector, then click Open folder to drill in.
    const srcRow = view().querySelectorAll(".rg-ins-row").find(b => text(b).includes("src"));
    srcRow.click(); await settle();
    const openBtn = view().querySelectorAll(".rg-ins-actions button").find(b => text(b) === "Open folder");
    openBtn.click(); await settle();
    expect("a folder opens", says(/1 items/), true);
    named("Close graph").click(); await settle();
    expect("graph closes", !!view(), false);
    repo.value = "example/app"; build.click(); await settle();
    expect("the demo builds nothing", /Could not start the graph: the demo does not build or delete graphs\./.test(toasts()), true);
    // Against the server.
    const realFetch = sandbox.fetch, sent = [], asked = [];
    let listing = null, refusal = null;
    const graph = (id, name, extra) => Object.assign({ id, name, source: "upload", user: "dev", created: 1700000000, sha: "", files: 1, skipped: [], skippedCount: 0, only: "" }, extra);
    const state = (graphs, job) => ({ graphs, reviewed: [{ repo: "o/reviewed", number: 7, sha: "f".repeat(40) }], repos: ["o/a", "o/b"], job: job || null });
    const answer = (status, body) => ({ ok: status < 400, status, json: async () => body });
    sandbox.__api.setDemo(false);
    sandbox.fetch = async (path, opt) => {
      if (path.startsWith("/review/api/codegraph?")) { asked.push(path); return answer(200, { name: "proj", sha: "", nodes: [{ id: "file:src/a.py", kind: "file", path: "src/a.py", name: "a.py", symbols: 1, internal: 0 }], links: [] }); }
      if (path !== "/review/api/graphs") throw new Error("offline");
      if (!opt || opt.method !== "POST") return listing ? answer(200, listing) : answer(500, { error: "disk" });
      const body = JSON.parse(opt.body);
      sent.push(Object.assign({ header: opt.headers["X-Requested-With"], signal: !!opt.signal }, body));
      if (refusal) return answer(429, { error: refusal });
      if (body.action === "delete") listing = state(listing.graphs.filter(g => g.id !== body.id));
      else listing = state(listing.graphs, { id: "n".repeat(32), name: body.name || body.repo, status: "building", error: "" });
      return answer(200, listing);
    };
    const reopen = async () => { named("← Back").click(); await settle(); button.click(); await settle(); };
    const poll = async () => { await new Promise(r => setTimeout(r, 2100)); await settle(); };
    const query = key => new URL(asked.at(-1), "http://x").searchParams.get(key);
    await reopen();
    expect("failed load is explained", says(/Could not load the code graphs: disk\./), true);
    listing = state([graph("a".repeat(32), "old")]);
    named("Try again").click(); await settle();
    expect("Try again", [says(/Could not load/), entries().join()].join(), "false,old,o/reviewed");
    expect("a review's graph", says(/From the review of PR #7 · commit ffffffffffff/), true);
    expect("repositories", repo.options.map(o => o.value).join(), "o/a,o/b");
    await pick(folder, [file("proj/src/a.py", "def a(): pass"), file("proj/.git/config", "x"), file("proj/node_modules/x.js", "x"), file("proj/big.py", "x", 2000000), file("proj/blob.dat", "a\u0000b"), file("proj/a:b.py", "x")]);
    const upload = sent.at(-1);
    expect("upload request", [upload.header, upload.signal, upload.action, upload.name, JSON.stringify(upload.files)].join(), 'pr-review,true,upload,proj,[{"path":"src/a.py","text":"def a(): pass"}]');
    expect("left out files are counted", says(/3 files were left out of the upload/), true);
    expect("building", [says(/Building a graph of proj…/), files.disabled, folder.disabled, build.disabled].join(), "true,true,true,true");
    press("open-graph:" + "a".repeat(32)); await settle();
    const open = view();
    await poll();
    expect("a poll keeps the open graph", view() === open, true);
    listing = state([graph("n".repeat(32), "proj", { only: "src/a.py", skippedCount: 25, skipped: ["x.txt"] }), listing.graphs[0]], { id: "n".repeat(32), name: "proj", status: "done", error: "" });
    await poll();
    expect("the finished graph opens", doc.activeElement.tagName + " " + doc.activeElement.textContent, "H3 proj");
    expect("a single file opens at that file", query("file") + " " + query("graph"), "src/a.py " + "n".repeat(32));
    expect("more left out", says(/x\.txt and 24 more\./), true);
    expect("controls come back", [files.disabled, build.disabled, says(/Building a graph/)].join(), "false,false,false");
    const count = asked.length;
    await reopen();
    expect("the open graph is kept and not fetched again", [view().querySelector("h3").textContent, asked.length === count].join(), "proj,true");
    sandbox.confirm = () => false; press("delete-graph:" + "n".repeat(32)); await settle();
    expect("delete refused", sent.length, 1);
    sandbox.confirm = () => true; press("delete-graph:" + "n".repeat(32)); await settle();
    expect("delete", [sent.at(-1).action, sent.at(-1).id === "n".repeat(32), !!view(), entries().join()].join(), "delete,true,false,old,o/reviewed");
    press("open-repo:o/reviewed"); await settle();
    expect("a review's graph opens by repository", query("repo"), "o/reviewed");
    repo.value = "o/b"; refusal = "Another graph is being built. Try again when it finishes."; build.click(); await settle();
    expect("a refused build is explained", /Could not start the graph: Another graph is being built\./.test(toasts()), true);
    expect("after a refusal", [sent.at(-1).action, sent.at(-1).repo, build.disabled].join(), "build,o/b,false");
    refusal = null; build.click(); await settle();
    listing = state(listing.graphs, { id: "n".repeat(32), name: "o/b", status: "failed", error: "CodeGraph resource limit exceeded" });
    await poll();
    expect("a failed build is explained", says(/Could not build a graph of o\/b: CodeGraph resource limit exceeded/), true);
    const requests = sent.length;
    await pick(files, Array.from({ length: 501 }, (_, i) => file(`f${i}.py`, "x")));
    expect("too many files are not sent", [sent.length === requests, /more than 500 files/.test(toasts()), files.disabled].join(), "true,true,false");
    await pick(files, [file(".env", "x")]);
    expect("nothing to send", [sent.length === requests, /none of the chosen files can be uploaded/.test(toasts())].join(), "true,true");
    const wide = String.fromCharCode(0x4e00);
    await pick(files, [file(wide.repeat(86) + ".py", "x"), file("big-text.py", wide.repeat(333334), 10), file("kept.py", wide.repeat(90))]);
    expect("sizes and names are counted in UTF-8", [sent.at(-1).files.map(f => f.path).join(), says(/2 files were left out of the upload/)].join(), "kept.py,true");
    const before = sent.length;
    await pick(files, Array.from({ length: 6 }, (_, i) => file(`w${i}.py`, wide.repeat(333333), 10)));
    expect("the 5 MB total is counted in UTF-8", [sent.length === before, /more than 500 files or 5 MB/.test(toasts())].join(), "true,true");
    listing = state(listing.graphs); await poll();
    expect("a build the server no longer knows is reported", [says(/The graph you started did not finish\. Start it again\./), files.disabled].join(), "true,false");
    refusal = null; repo.value = "o/b"; build.click(); await settle();
    expect("a new build clears the report", says(/did not finish/), false);
    let polls = 0;
    const answering = sandbox.fetch;
    const see = async hidden => { doc.hidden = hidden; (doc.listeners.visibilitychange || []).forEach(f => f({ type: "visibilitychange" })); await settle(); };
    let held = true, answerHeld;
    sandbox.fetch = async (path, opt) => {
      if (path === "/review/api/graphs" && !opt?.method) { polls++; if (held) await new Promise(r => { answerHeld = r; }); }
      return answering(path, opt);
    };
    await poll();  // one request is on its way when the tab goes to the background
    await see(true); polls = 0; held = false; answerHeld(); await settle(); await poll();
    expect("a background tab does not poll", polls, 0);
    await see(false); polls = 0; await poll();
    expect("polling goes on in a visible tab", polls > 0, true);
    await see(true); polls = 0; await poll();
    expect("a waiting poll is dropped in the background", polls, 0);
    listing = state([graph("n".repeat(32), "o/b", { source: "repo" }), ...listing.graphs.filter(g => g.id !== "n".repeat(32))], { id: "n".repeat(32), name: "o/b", status: "done", error: "" });
    await see(false);
    expect("coming back reads the list and opens the finished graph", [polls, view()?.querySelector("h3").textContent].join(), "1,o/b");
    named("Close graph").click(); await settle();
    sandbox.fetch = answering;
    await pick(files, [file("one.py", "x"), file("two.py", "y")]);
    expect("loose files are named", sent.at(-1).name, "one.py and 1 more");
    await escape(repo);
    expect("Escape on the repository list stays", root.hidden, false);
    // The page is left while a build is being started: the answer arrives on a hidden page, which must not start polling.
    let release, reads = 0;
    const server = sandbox.fetch;
    sandbox.fetch = async (path, opt) => {
      if (path !== "/review/api/graphs") return server(path, opt);
      if (opt && opt.method === "POST") await new Promise(r => { release = r; });
      else reads++;
      return server(path, opt);
    };
    listing = state(listing.graphs); await poll();  // the build before has ended, so the button works again
    repo.value = "o/a"; reads = 0; build.click(); await settle();
    await escape(root.querySelector("h2"));
    expect("Escape leaves", [loc.hash, root.hidden, button.getAttribute("aria-pressed"), doc.getElementById("tablewrap").hidden].join(), ",true,false,false");
    release(); await settle(); await poll();
    expect("a hidden page does not poll", reads, 0);
    listing = state(listing.graphs);
    button.click(); await settle();
    doc.getElementById("histBtn").click(); await settle();
    expect("History closes it", [loc.hash, root.hidden, button.getAttribute("aria-pressed")].join(), "#history,true,false");
    doc.getElementById("histBtn").click(); await settle();
    button.click(); await settle();
    loc.hash = "#goals"; await settle();
    expect("Goals replaces it", [root.hidden, doc.getElementById("goals").hidden].join(), "true,false");
    loc.hash = ""; await settle();
    {
    // Interactive Canvas2D code graph: layouts, bundled weighted edges, filters, inspector, breadcrumbs, and search.
    const node = (id, name, kind, extra) => Object.assign({ id, name, path: id, kind, symbols: 2, internal: 0 }, extra);
    const link = (source, target, kind, count) => ({ source, target, kind, count });
    const data = { name: "proj", sha: "", nodes: [node("outside:o", "o.py", "outside"), node("symbol:v", "LIMIT", "symbol", { type: "enum_member" }), node("symbol:f", "total", "symbol", { type: "function", internal: 1 }),
      node("symbol:c", "Cart", "symbol", { type: "class" }), node("file:b", "b.py", "file"), node("file:a", "a.py", "file"), node("folder:lib", "lib", "folder", { symbols: 1, internal: 3 })],
      links: [link("folder:lib", "symbol:f", "imports", 2), link("folder:lib", "symbol:f", "calls", 1), link("folder:lib", "symbol:f", "instantiates", 4), link("symbol:f", "folder:lib", "contains", 1), link("file:a", "file:b", "references", 1), link("file:a", "file:b", "extends", 1), link("symbol:c", "symbol:c", "calls", 1)] };
    let answered = data;
    sandbox.fetch = async () => answer(200, answered);
    const mapOf = async symbol => { const made = sandbox.__api.graphViewer({ graph: "x" }, ""); doc.body.append(made.area); await made.load("", "x.py", symbol); await settle(); return made.area; };
    const drawn = await mapOf("symbol:f"), inst = drawn._rgInstance;
    expect("canvas and inspector mount", [!!drawn.querySelector(".rg-canvas"), !!drawn.querySelector(".rg-inspector"), !!inst].join(), "true,true,true");
    expect("selected symbol starts focused in radial mode", [inst.state.selectedId, inst.state.layout].join(), "symbol:f,radial");
    expect("self-loop excluded and directed pairs bundled", inst.state.edges.map(e => `${e.source}>${e.target}:${e.count}:${e.family}`).join(),
      "folder:lib>symbol:f:7:calls,file:a>file:b:2:inherits,symbol:f>folder:lib:1:contains");
    expect("bidirectional pair curves apart", inst.state.edges.filter(e => e.bidirectional).map(e => e.curveDir).sort().join(), "-1,1");
    expect("filter chips present for node and edge families", [drawn.querySelectorAll(".rg-key .rg-chip[data-family]").length, drawn.querySelectorAll(".rg-key .rg-chip[data-link]").length].join(), "6,5");
    // All 3 layout modes produce finite, non-overlapping coordinates.
    for (const mode of ["Architecture", "Layered", "Radial"]) {
      const btn = drawn.querySelectorAll(".rg-pop .seg button").find(b => text(b) === mode);
      btn.click(); await settle();
      const ns = inst.state.nodes;
      const finite = ns.every(n => Number.isFinite(n.x) && Number.isFinite(n.y));
      let overlaps = 0;
      for (let i = 0; i < ns.length; i++) for (let j = i + 1; j < ns.length; j++) {
        if (Math.abs(ns[i].x - ns[j].x) < (ns[i].w + ns[j].w) / 2 && Math.abs(ns[i].y - ns[j].y) < (ns[i].h + ns[j].h) / 2) overlaps++;
      }
      expect(`layout ${mode} has finite non-overlapping nodes`, [finite, overlaps].join(), "true,0");
    }
    // Toggling an edge chip filters those edges live.
    const callsChip = drawn.querySelector('.rg-key .rg-chip[data-link="calls"]');
    callsChip.click(); await settle();
    expect("calls edge chip toggles off", [callsChip.getAttribute("aria-pressed"), inst.state.edges.find(e => e.source === "folder:lib" && e.target === "symbol:f")?.count].join(), "false,2");
    callsChip.click(); await settle();
    expect("calls edge chip toggles back on", [callsChip.getAttribute("aria-pressed"), inst.state.edges.find(e => e.source === "folder:lib" && e.target === "symbol:f")?.count].join(), "true,7");
    const many = Array.from({ length: 125 }, (_, i) => node(`file:${i}`, `f${i}.py`, "file"));
    answered = { name: "proj", sha: "", nodes: many, links: many.slice(1).map(n => link("file:0", n.id, "calls", 1)) };
    const full = await mapOf(""), all = full.querySelectorAll(".rg-pop button").find(b => text(b) === "All edges");
    expect("dense map has All edges toggle on initially", [!!all, all?.getAttribute("aria-pressed")].join(), "true,true");
    all?.click(); await settle();
    expect("All edges toggles off", all?.getAttribute("aria-pressed"), "false");
    all?.click(); await settle();
    expect("All edges toggles on", all?.getAttribute("aria-pressed"), "true");
    // Search results: columns by family, headings with counts, sorted.
    answered = { name: "proj", sha: "", results: [{ id: "s:2", name: "total", kind: "function", file: "src/a.py", line: 9 }, { id: "s:1", name: "Cart", kind: "class", file: "src/a.py", line: 1 },
      { id: "s:3", name: "add", kind: "method", file: "src/a.py", line: 3 }], hasMore: false };
    const searched = sandbox.__api.graphViewer({ graph: "x" }, "");
    doc.body.append(searched.area);
    searched.form.querySelector("input").value = "a";
    searched.form.dispatchEvent({ type: "submit", preventDefault() {} }); await settle();
    const found = searched.area;
    expect("search columns", found.querySelectorAll(".rg-col h4").map(text).join(), "Classes & types (1),Functions & methods (2)");
    expect("search results by column and name", found.querySelectorAll(".rg-node").map(b => `${text(b.querySelector("b"))}=${b.dataset.family}=${text(b.querySelector("span"))}`).join("|"),
      "Cart=type=class · src/a.py:1|add=func=method · src/a.py:3|total=func=function · src/a.py:9");
    answered = { name: "proj", sha: "", results: [], hasMore: false };
    searched.form.dispatchEvent({ type: "submit", preventDefault() {} }); await settle();
    expect("no matches", /No matching symbols\./.test(text(found)), true);
    // Every family of box, and every group of lines, has a color of its own in the page's styles.
    const colors = new Map();
    for (const [, selectors, color] of html.matchAll(/([^{}]*)\{--k:var\((--[\w-]+)\)\}/g)) for (const [, kind, family] of selectors.matchAll(/\[data-(family|link)="(\w+)"\]/g)) colors.set(`${kind}:${family}`, color);
    for (const [kind, families] of [["family", ["folder", "file", "type", "func", "value", "outside"]], ["link", ["inherits", "calls", "imports", "uses", "contains"]]]) {
      const used = families.map(family => colors.get(`${kind}:${family}`));
      expect(`a color for each ${kind}`, [used.every(Boolean), new Set(used).size].join(), `true,${families.length}`);
    }
    for (const made of [drawn, full, found]) made.remove();
    }
    sandbox.__api.setDemo(true); sandbox.fetch = realFetch;
  }
  {
    const root = doc.getElementById("audits"), button = doc.getElementById("auditsBtn");
    const expect = (what, got, want) => { if (got !== want) failures.push(`#audits: ${what}: got ${JSON.stringify(got)}, wanted ${JSON.stringify(want)}`); };
    loc.hash = ""; await settle();
    button.click(); await settle();
    await visit("#audits", root, p => { if (p.title !== "Audits") failures.push("#audits: wrong title"); });
    expect("shown", [root.hidden, button.getAttribute("aria-pressed"), doc.getElementById("tablewrap").hidden].join(), "false,true,true");
    const tabs = root.querySelectorAll(".au-tab").map(a => a.href);
    expect("seven audit tabs", tabs.join(), "#audits/radicle,#audits/doorways,#audits/fo4ide,#audits/boundaries,#audits/spaghetti,#audits/bloat,#audits/oneoff");
    doc.getElementById("histBtn").click(); await settle();
    expect("history hides audits", [root.hidden, loc.hash].join(), "true,#history");
    loc.hash = "#history/failing-ci"; await settle();
    expect("history failing-ci url", [doc.getElementById("htype").value, doc.getElementById("histwrap").hidden].join(), "merged_failing_ci,false");
    loc.hash = "#audits"; await settle();
    root.querySelectorAll("button").find(b => b.textContent === "← Back").click(); await settle();
    expect("back closes audits", [loc.hash, root.hidden, button.getAttribute("aria-pressed")].join(), ",true,false");
  }
  // Resolving: Open (the default) leaves out resolved entries and marks one that came back; Resolve moves an entry to Resolved, Reopen brings it
  // back, and the Open / Resolved / All counts follow.
  {
    const rows = () => LG.root.querySelectorAll(".lgtbl tbody tr").map(r => ({ id: r.dataset.id, status: r.dataset.status, text: text(r),
      button: (r.querySelector(".lg-act button") || { textContent: "" }).textContent }));
    const seg = () => LG.root.querySelectorAll('.lgbar .seg button').map(b => ({ label: text(b), on: b.getAttribute("aria-pressed") === "true" }));
    const show = async v => { LG.root.querySelector(`[data-fid="lgstatus-${v}"]`).click(); for (let i = 0; i < 20; i++) await tick(); };
    loc.hash = "#logs"; for (let i = 0; i < 20; i++) await tick();
    const lr = { status: LG.status, seg: seg(), open: rows() };
    const order = lr.open.map(r => r.id);
    if (!order.includes("d2") || order.indexOf("d2") > order.indexOf("d1")) failures.push("#logs: a repeated error is not listed by its latest occurrence");
    if (Date.now() - Number(LG.root.querySelector('tr[data-id="d2"] time').dataset.ms) > 600000) failures.push("#logs: a repeated error shows its first time, not its latest");
    const first = lr.open.find(r => r.status === "open");
    LG.root.querySelector(`tr[data-id="${first.id}"] .lg-act button`).click();
    for (let i = 0; i < 20; i++) await tick();
    lr.resolved_id = first.id;
    lr.open_after = rows();
    lr.seg_after = seg();
    await show("resolved");
    lr.resolved = rows();
    LG.root.querySelector(`tr[data-id="${first.id}"] .lg-act button`).click();
    for (let i = 0; i < 20; i++) await tick();
    lr.resolved_after_reopen = rows();
    await show("all");
    lr.all = rows();
    await show("open");
    lr.open_end = rows();
    lr.warnings = LG.root.querySelectorAll(".lgwhat .chip.warn").length;
    const bulk = () => LG.root.querySelector('[data-fid="lgbulk"]');
    const master = () => LG.root.querySelector('[data-fid="lgselect-all"]');
    const apply = () => LG.root.querySelector('[data-fid="lgapply"]');
    const pick = id => LG.root.querySelector(`[data-fid="lgpick-${id}"]`);
    await show("all");
    const openBefore = rows().filter(r => r.status !== "resolved").map(r => r.id);
    bulk().click();
    if (!master().checked || !openBefore.every(id => pick(id)?.checked) || pick("d7"))
      failures.push("#logs: bulk mode did not preselect exactly the open rows");
    const except = openBefore[0];
    pick(except).checked = false;
    pick(except).dispatchEvent({ type: "change", target: pick(except) });
    if (!master().indeterminate || pick(except).checked) failures.push("#logs: uncheck did not update bulk selection");
    await show("open");
    if (master()) failures.push("#logs: bulk selection leaked into another filter");
    bulk().click();
    master().checked = false;
    master().dispatchEvent({ type: "change", target: master() });
    if (!apply().disabled || openBefore.some(id => pick(id)?.checked)) failures.push("#logs: select-all did not clear the visible selection");
    master().checked = true;
    master().dispatchEvent({ type: "change", target: master() });
    pick(except).checked = false;
    pick(except).dispatchEvent({ type: "change", target: pick(except) });
    apply().click(); for (let i = 0; i < 20; i++) await tick();
    if (rows().length !== 1 || rows()[0].id !== except || master()) failures.push("#logs: bulk resolve did not leave exactly the unchecked row");
    await show("resolved");
    if (openBefore.filter(id => id !== except).some(id => !rows().some(r => r.id === id)) || rows().some(r => r.id === except))
      failures.push("#logs: Resolved does not reflect the submitted selection");
    if (nulls(LG.root).length) failures.push("#logs after resolving shows " + JSON.stringify(nulls(LG.root)));
    pages.logs_resolve = lr;
  }
  // Live review page: one address per review (#run/<repo>/<number>/<model>). A running review shows its stages so far with the current one
  // highlighted, and the model's output; a finished one its stored stages; a queued one its place in the queue; no stage table or feed otherwise.
  const GT = "example-org/example-tools", GE = "example-org/example-repo";
  const live = {};
  const lvRead = () => ({ stages: LV.root.querySelectorAll(".lvtbl tbody tr .sn").map(text),
    running: LV.root.querySelectorAll(".lvtbl tbody tr.run").length, bar: LV.root.querySelectorAll(".lvbar span").length,
    stats: LV.root.querySelectorAll(".lvstats dt").map(e => e.textContent), feed: LV.root.querySelectorAll(".lvfeed .lvl").filter(r => !r.hidden).map(r => r.className.split(" ")[1]),
    stages_shown: !LV.stages.hidden, feed_shown: !LV.feedSec.hidden, callouts: LV.root.querySelectorAll(".callout").map(text), chip: (LV.root.querySelector(".sphead .badge") || { textContent: "" }).textContent,
    open_review: !!LV.root.querySelector('[data-fid="open"]') });
  const cases = [
    ["running", `#run/${GT}/398/opus`, p => p.stages.length >= 7 && p.running === 1 && p.bar === p.stages.length && p.feed.includes("k-tool") && p.feed.includes("k-thinking") && p.stats.includes("Elapsed") && p.chip === "Running" && !p.open_review],
    ["finished", `#run/${GT}/412/opus`, p => p.stages.length === 9 && !p.running && p.stats.includes("Took") && p.feed.includes("k-output") && p.chip === "Finished" && p.open_review],
    ["failed", `#run/${GT}/409/opus`, p => p.chip === "Failed" && p.callouts.some(c => /The review failed\. .*rate limit/.test(c)) && p.feed.includes("k-warn") && /^Review by/.test(p.stages[p.stages.length - 1])],
    ["queued", `#run/${GT}/395/sonnet`, p => p.chip === "Queued" && p.stats.includes("Place in queue") && !p.stages_shown && !p.feed_shown && p.callouts.some(c => /Waiting in the queue/.test(c))],
    ["before stages were recorded", `#run/${GE}/1030/sonnet`, p => p.chip === "Finished" && !p.stages_shown && !p.feed_shown && p.callouts.some(c => /No stages for this review/.test(c))],
    ["never reviewed", `#run/${GT}/405/opus`, p => !p.chip && !p.stages_shown && p.callouts.some(c => /No Opus 5\.5 review of the latest commit yet/.test(c))],
    ["closed", `#run/${GT}/9999/opus`, p => !p.chip && p.callouts.some(c => /not in the open list/.test(c))],
  ];
  // The demo's running review (#398, Opus) started 48 s before the page loaded and its stages move on in real time, so on a slow runner these
  // checks could come after its review stage ended. Restart its clock and reload the rows, so they always see it 48 s into the review.
  const restart398 = async () => { demoFind(GT, 398).reviews.find(r => r.model === "opus").t0 = Date.now() / 1000 - 48; await load(true); await settle(); };
  await restart398();
  for (const [name, h, ok] of cases) {
    await visit(h, LV.root, p => { if (p.title !== "Review progress") failures.push(`${h}: title is ${JSON.stringify(p.title)}`); });
    live[name] = Object.assign(lvRead(), { address: loc.hash });
    if (!ok(live[name])) failures.push(`live page, ${name}: ${JSON.stringify(live[name]).slice(0, 600)}`);
    if (/oc_sk_|sk-ant-|github_pat_|ghp_/.test(text(LV.root))) failures.push(`${h}: shows something that looks like a key`);
  }
  // The feed filter keeps the stage markers and shows only lines of its kind.
  await visit(`#run/${GT}/412/opus`, LV.root);
  LV.root.querySelector('[data-fid="lvf-tools"]').click(); await settle();
  live.filter_tools = lvRead().feed;
  if (!live.filter_tools.length || live.filter_tools.some(k => !["k-step", "k-tool", "k-note", "k-warn"].includes(k))) failures.push("live page: the Files and searches filter shows " + JSON.stringify(live.filter_tools));
  LV.root.querySelector('[data-fid="lvf-model"]').click(); await settle();
  live.filter_model = lvRead().feed;
  if (!live.filter_model.includes("k-output") || live.filter_model.includes("k-tool")) failures.push("live page: the Model output filter shows " + JSON.stringify(live.filter_model));
  // Run cell: a running review shows its stage and how long it has run, and opens its live page; Back returns to the list.
  loc.hash = ""; await settle();
  await restart398();
  S.rowModel.set(GT + "#398", "opus"); S.rowModel.set(GT + "#395", "sonnet");
  renderTable();
  const btns = doc.querySelectorAll('[data-act="live"]');
  const cell = b => ({ model: b.dataset.model, text: text(b), clock: !!b.querySelector("[data-since]"), key: b.closest("tr").dataset.key });
  live.run_cells = btns.map(cell);
  const run398 = btns.find(b => b.closest("tr").dataset.key === GT + "#398"), q395 = btns.find(b => b.closest("tr").dataset.key === GT + "#395");
  if (!run398 || !run398.querySelector("[data-since]") || !/Review by Opus 5\.5|Second check|Saving findings/.test(text(run398))) failures.push("Run cell of a running review: " + JSON.stringify(run398 && cell(run398)));
  if (!q395 || !/^Queued, 1 of \d/.test(text(q395))) failures.push("Run cell of a queued review: " + JSON.stringify(q395 && cell(q395)));
  if (doc.querySelectorAll('[data-act="run"]').some(b => /Running…/.test(b.textContent))) failures.push("Run cell still says Running…");
  doc.getElementById("rows").dispatchEvent({ type: "click", target: run398, preventDefault() {}, stopPropagation() {} }); await settle();
  live.from_run_cell = { address: loc.hash, page_shown: !LV.root.hidden };
  if (loc.hash !== `#run/${GT}/398/opus` || LV.root.hidden) failures.push("Run cell click opened " + JSON.stringify(live.from_run_cell));
  LV.root.querySelector('[data-fid="back"]').click(); await settle();
  live.back = { address: loc.hash, page_hidden: LV.root.hidden, list_shown: !doc.getElementById("tablewrap").hidden };
  if (loc.hash !== "" || !LV.root.hidden || doc.getElementById("tablewrap").hidden) failures.push("Back from the live page: " + JSON.stringify(live.back));
  S.rowModel.clear(); renderTable();
  pages.live = live;
  // Settings > Repositories: a row to add one, a row per repository (Remove only on the ones added here), and adding or removing changes the list.
  {
    const rp = { before: demoSettings.repos.added.slice() };
    loc.hash = "#settings/repos"; await settle();
    const rowsNow = () => ST.root.querySelectorAll(".spc .field").map(f => f.querySelector(".fmeta .fl").textContent);
    const input = () => ST.root.querySelector('[data-fid="repo-new"]'), addBtn = () => ST.root.querySelector('[data-fid="repo-add"]');
    rp.rows = rowsNow();
    const want = ["Add a repository"].concat(demoSettings.repos.added, demoSettings.repos.server);
    if (JSON.stringify(rp.rows) !== JSON.stringify(want)) failures.push("#settings/repos: rows are " + JSON.stringify(rp.rows) + ", expected " + JSON.stringify(want));
    rp.remove_buttons = ST.root.querySelectorAll("[data-fid^='repo-rm-']").length;
    if (rp.remove_buttons !== demoSettings.repos.added.length) failures.push("#settings/repos: only repositories added here can be removed");
    if (!/Server config/.test(text(ST.root)) || !/REPOS in the server's \.env/.test(text(ST.root))) failures.push("#settings/repos: repositories from .env do not say where they are set");
    // A name that is not owner/name is refused and says why; nothing is added.
    input().dispatchEvent({ type: "input", target: { value: "not a repo" } }); addBtn().click(); await settle();
    rp.bad_name_error = /Could not add it: expected owner\/name/.test(text(ST.root));
    if (!rp.bad_name_error || demoSettings.repos.added.length !== rp.before.length) failures.push("#settings/repos: a bad name was not refused with a reason");
    // A GitHub link is added as owner/name and gets its own row with Remove.
    input().dispatchEvent({ type: "input", target: { value: "https://github.com/example-org/example-engine-ci" } }); addBtn().click(); await settle();
    rp.after_add = rowsNow();
    if (!demoSettings.repos.added.includes("example-org/example-engine-ci") || !rp.after_add.includes("example-org/example-engine-ci") || !ST.root.querySelector('[data-fid="repo-rm-example-org/example-engine-ci"]'))
      failures.push("#settings/repos: adding a repository did not list it: " + JSON.stringify(rp.after_add));
    if (input().value !== "") failures.push("#settings/repos: the name stays in the box after it was added");
    ST.root.querySelector('[data-fid="repo-rm-example-org/example-engine-ci"]').click(); await settle();
    rp.after_remove = rowsNow();
    if (rp.after_remove.includes("example-org/example-engine-ci") || JSON.stringify(demoSettings.repos.added) !== JSON.stringify(rp.before)) failures.push("#settings/repos: Remove did not take it off the list");
    const bad = nulls(ST.root);
    if (bad.length) failures.push("#settings/repos: shows " + JSON.stringify(bad));
    pages.repos_flow = rp;
  }
  // Someone who is not the dashboard owner (the server sends can_edit: false) does not see Settings at all: no button, and its addresses
  // land on the pull request list.
  loc.hash = ""; await settle();
  // The dashboard reloads its state on a timer, and a reload replaces S.settings; keep can_edit false on every copy, as the server would send it
  // to someone who is not the owner, so the check does not depend on how long the run has taken.
  let roSettings = S.settings;
  Object.defineProperty(S, "settings", { configurable: true, enumerable: true, get: () => roSettings, set: v => { roSettings = v && typeof v === "object" ? Object.assign(v, { can_edit: false }) : v; } });
  S.settings = roSettings;
  await load(true); await settle();
  const ro = { button_hidden: ST.btn.hidden, pages: {} };
  if (!ro.button_hidden) failures.push("not the owner: the Settings button still shows");
  for (const sub of ["", "presets", "repos", "reviewers", "posting", "automation", "notes"]) {
    loc.hash = "#settings" + (sub ? "/" + sub : ""); await settle();
    ro.pages[sub || "settings"] = { address: loc.hash, hidden: ST.root.hidden, list_shown: !doc.getElementById("tablewrap").hidden };
    if (loc.hash || !ST.root.hidden) failures.push(`#settings/${sub} for someone who is not the owner: the page opened`);
  }
  pages.settings_hidden = ro;
  // The Learning page's switches (approval, votes, merge block, publishing, local model, Commit now) are settings too.
  const lro = {};
  for (const sub of ["outcomes"]) {
    await visit("#learning/" + sub, LP.root);
    const live = LP.root.querySelectorAll(".switch, .seg button").filter(e => !e.disabled)
      .concat(LP.root.querySelectorAll("button").filter(b => b.textContent === "Commit now" && !b.disabled));
    lro[sub] = { says_owner_only: /Only the dashboard owner can change these switches/.test(text(LP.root)), live_controls: live.length };
    if (!lro[sub].says_owner_only) failures.push(`#learning/${sub} read only: does not say only the owner can change it`);
    if (live.length) failures.push(`#learning/${sub} read only: ${live.length} switch(es) can still be used`);
  }
  pages.learning_read_only = lro;
  delete S.settings;
  S.settings = roSettings;
  S.settings.can_edit = true;
  await load(true); await settle();
  pages.settings_hidden.button_back_for_owner = !ST.btn.hidden;
  if (ST.btn.hidden) failures.push("the owner: the Settings button does not show");
  loc.hash = ""; await settle();
  // Back returns to where you came from: a Settings section, or the pull request list.
  loc.hash = "#settings/posting"; await settle();
  loc.hash = "#logs"; await settle();
  LG.root.querySelector('[data-fid="back"]').click(); await settle();
  pages.back_from_logs = { to_settings: loc.hash, logs_hidden_after_settings: LG.root.hidden };
  loc.hash = ""; await settle();
  loc.hash = "#logs/github"; await settle();
  LG.root.querySelector('[data-fid="back"]').click(); await settle();
  Object.assign(pages.back_from_logs, { to_list: loc.hash, logs_hidden_after_list: LG.root.hidden, list_shown: !doc.getElementById("tablewrap").hidden });
  // The Last activity cell keeps a developer's newest commit apart from the reviewer's newest review, so a posted review never reads as a push.
  loc.hash = ""; await settle(); renderTable();
  const rowOf = n => doc.getElementById("rows").childNodes.find(r => r.dataset && r.dataset.key === `${GT}#${n}`);
  const actCell = n => { const c = rowOf(n) && rowOf(n).querySelector(".c-upd"); return c ? { text: text(c), lines: c.querySelectorAll(".upl").map(l => ({ cls: l.className, title: l.title })) } : null; };
  const act = { reviewed: actCell(412), never: actCell(405) };
  {
    const metric = name => doc.getElementById("queueMetrics").querySelector(`[data-k="${name}"]`) || doc.getElementById("queueSubTabs").querySelector(`[data-k="${name}"]`);
    const queueRows = doc.getElementById("rows");
    const shown = () => queueRows.querySelectorAll("tr.pr").map(r => r.dataset.key);
    const shownNumber = n => shown().some(k => k.endsWith("#" + n));
    const outcomes = n => queueRows.querySelectorAll("tr.pr").find(r => r.dataset.key.endsWith("#" + n))?.querySelectorAll(".q-outcome").map(text) || [];
    const outcome = n => text(queueRows.querySelectorAll("tr.pr").find(r => r.dataset.key.endsWith("#" + n))?.querySelector(".q-outcome") || { textContent: "" });
    metric("blocked").click(); metric("findings").click();
    if (!shownNumber(1043) || !shownNumber(409) || shownNumber(412) || outcome(1043) !== "2 open findings" || outcome(409) !== "1 open finding")
      failures.push("Queue: findings filter mixes outcomes: " + JSON.stringify(shown()));
    const row1043 = queueRows.querySelectorAll("tr.pr").find(r => r.dataset.key.endsWith("#1043"));
    const chips1043 = row1043?.querySelectorAll('.rchips button[data-act="open"]') || [];
    const chipMap = Object.fromEntries(chips1043.map(b => [b.dataset.model, text(b.querySelector(".rc") || { textContent: "" })]));
    if (chipMap.sonnet !== "1" || chipMap.opus !== "1" || !row1043?.querySelector(".q-outcome")?.title?.includes("GitHub summary can group matching reports"))
      failures.push("Queue: reviewer counts must appear on reviewer chips and explain GitHub grouping");
    for (const button of chips1043.filter(b => b.dataset.model === "sonnet" || b.dataset.model === "opus")) {
      queueRows.dispatchEvent({ type: "click", target: button, preventDefault() {}, stopPropagation() {} });
      await settle();
      if (S.drawer?.model !== button.dataset.model) failures.push("Queue: reviewer count opened the wrong review");
      sandbox.__api.D.close.click();
    }
    const oldPr = S.prs.find(pr => pr.number === 1043), oldReviews = oldPr.reviews;
    oldPr.reviews = oldReviews.filter(r => r.model !== "opus"); renderTable();
    const historyLink = queueRows.querySelectorAll("tr.pr").find(r => r.dataset.key.endsWith("#1043"))?.querySelectorAll(".hint button").find(b => text(b) === "History");
    if (!historyLink) failures.push("Queue: reviewer without a current review has no History link");
    else { historyLink.click(); await settle(); if (!H.on || H.q.value !== "1043") failures.push("Queue: earlier reviewer History link did not open the pull request search"); H.btn.click(); }
    oldPr.reviews = oldReviews; H.q.value = ""; renderTable();
    metric("done").click();
    if (!shownNumber(412) || shownNumber(1043) || shownNumber(1030) || outcome(412) !== "Ready to merge")
      failures.push("Queue: no open findings includes a PR without a clean report: " + JSON.stringify(shown()));
    const reviewed = S.prs.find(pr => pr.repo === GT && pr.number === 412), originalChecks = reviewed.checks;
    const statusMarkup = /<select\b[^>]*\bid="status"[^>]*>([\s\S]*?)<\/select>/.exec(html);
    const runningOption = statusMarkup && /<option\b[^>]*\bvalue="ci_running"[^>]*>([^<]*)<\/option>/.exec(statusMarkup[1]);
    if (!runningOption || runningOption[1] !== "CI running") failures.push("Queue: rendered status filter is missing or incorrectly named for CI running");
    for (const [checks, tab] of [["failure", "ci_failed"], ["pending", "ci_running"], ["unknown", "blocked"]]) {
      reviewed.checks = checks; renderTable();
      if (shownNumber(412)) failures.push("Queue: no open findings includes " + checks + " CI");
      if (tab === "ci_running") {
        metric("blocked").click();
        if (shownNumber(412)) failures.push("Queue: pending CI should not appear under Blocked");
        metric("ci_running").click();
      } else {
        metric("blocked").click();
        if (tab !== "blocked") metric(tab).click();
      }
      if (S.status !== tab) failures.push("Queue: CI regression did not select the intended " + tab + " filter");
      if (!shownNumber(412) || outcomes(412).includes("No open findings")) failures.push("Queue: " + checks + " CI is not grouped under " + tab);
      if (checks === "unknown") {
        metric("ci_running").click();
        if (shownNumber(412)) failures.push("Queue: incomplete CI was incorrectly listed as running");
      }
      metric("done").click();
    }
    reviewed.checks = originalChecks; renderTable();
    if (!shownNumber(412)) failures.push("Queue: a completed review with passing CI is missing");
    {
      const draft = reviewed.draft;
      reviewed.draft = true; renderTable();
      metric("done_not_ready").click();
      const row = queueRows.querySelectorAll("tr.pr").find(r => r.dataset.key.endsWith("#412"));
      if (!row || !text(row).includes("Not ready: still in Draft")) failures.push("Queue: a clean draft does not say why it is not ready to merge: " + JSON.stringify(shown()));
      metric("ready_to_merge").click();
      if (shownNumber(412)) failures.push("Queue: a draft is listed as ready to merge");
      reviewed.draft = draft; metric("total").click(); metric("done").click();
    }
    {
      const saved = reviewed.review_outcome;
      reviewed.review_outcome = { open: null, by_model: {}, held: 0, complete: false, unavailable: true };
      renderTable();
      if (shownNumber(412)) failures.push("Queue: unreadable findings were shown as no open findings");
      metric("blocked").click(); metric("incomplete").click();
      if (!shownNumber(412) || outcome(412) !== "Findings unavailable") failures.push("Queue: unreadable findings do not show an unavailable state");
      reviewed.review_outcome = saved; metric("done").click();
    }
    {
      const kept = { waiting_findings: reviewed.waiting_findings, review_outcome: reviewed.review_outcome, fresh: reviewed.fresh };
      Object.assign(reviewed, { checks: "pending", waiting_findings: 2, review_outcome: { open: 2, by_model: { opus: 2 }, held: 0, complete: true }, fresh: { state: "stale" } });
      metric("total").click();
      const row = outcomes(412).join("|"), rowText = text(queueRows.querySelectorAll("tr.pr").find(r => r.dataset.key.endsWith("#412")));
      if (row !== "2 findings waiting for re-review" || /open finding/i.test(rowText))
        failures.push("Queue: findings of an earlier review are not shown as waiting: " + JSON.stringify(outcomes(412)));
      if (!waitingText(reviewed).startsWith("Waiting for review of the latest commit: 2 findings"))
        failures.push("Queue: the detail does not say the findings wait for a review: " + waitingText(reviewed));
      const box = text(findingsBox(Object.assign({}, reviewed), "opus", [{ id: "F1", path: "a.py", line: 3, severity: "low", kind: "other", title: "T", status: "open", history: [] }], null, true));
      if (!box.includes("1 waiting for re-review of 1") || !box.includes("Waiting for re-review") || /open of/.test(box))
        failures.push("Queue: the findings list of the detail calls waiting findings open: " + box);
      metric("blocked").click(); metric("findings").click();
      if (shownNumber(412)) failures.push("Queue: findings that wait for CI are listed under Open findings");
      Object.assign(reviewed, kept, { checks: originalChecks }); renderTable();
    }
    metric("blocked").click();
    metric("incomplete").click();
    if (!shownNumber(1030) || shownNumber(412) || outcome(1030) !== "3 findings held back")
      failures.push("Queue: missing review evidence was not flagged: " + JSON.stringify(shown()));
    if (!shownNumber(1043) || shownNumber(409) || outcomes(1043).join("|") !== "2 open findings|Review incomplete")
      failures.push("Queue: open findings hide that the review is incomplete: " + JSON.stringify(shown()) + JSON.stringify(outcomes(1043)));
    metric("failed").click();
    if (!shownNumber(409) || shownNumber(412) || outcomes(409).join("|") !== "1 open finding|Latest review failed")
      failures.push("Queue: a failed review after one with open findings is not in the Failed filter: " + JSON.stringify(shown()) + JSON.stringify(outcomes(409)));
    const counts = k => metric(k).querySelector(".n").textContent;
    if (counts("findings") !== "2" || counts("failed") !== "1" || counts("incomplete") !== "2")
      failures.push("Queue: counts do not follow the filters: " + JSON.stringify(["findings", "failed", "incomplete"].map(counts)));
    metric("need").click();
    if (!shownNumber(401) || shownNumber(409)) failures.push("Queue: settled pending-CI PR should need review and failing-CI PR should not: " + JSON.stringify(shown()));
    if (!shownNumber(390) || outcomes(390).join("|") !== "2 findings waiting for re-review")
      failures.push("Queue: findings of an older review are not shown as waiting for re-review: " + JSON.stringify(outcomes(390)));
    if (queueRows.querySelectorAll("tr.pr").find(r => r.dataset.key.endsWith("#390"))?.querySelectorAll(".c-rev .badge").length !== 1)
      failures.push("Queue: findings waiting for re-review are shown with a second Needs re-review badge");
    if (!text(pendingPanel(S.prs.find(pr => pr.repo === GT && pr.number === 390), null)).includes("Waiting for review of the latest commit: 2 findings"))
      failures.push("Queue: the pull request detail does not say its findings wait for a re-review");
    if (rdBlocker({ why: "waiting for review of the latest commit: 2 findings from the previous review will be re-checked" }) !== "unreviewed")
      failures.push("#ready: waiting for a review is not listed under Needs review");
    if (rdBlocker({ why: "1 finding not yet confirmed fixed (A-F2)" }) !== "findings")
      failures.push("#ready: a finding waiting for the fix check is not listed under Open findings");
    metric("ci_running").click();
    if (shownNumber(401) || shownNumber(412)) failures.push("Queue: a settled unreviewed PR with pending CI should be under Need review, not CI running: " + JSON.stringify(shown()));
    {
      const pendingPr = S.prs.find(pr => pr.repo === GT && pr.number === 401), oldPushed = pendingPr.pushed;
      pendingPr.pushed = new Date(Date.now() - 2 * 60000).toISOString(); renderTable();
      if (!shownNumber(401)) failures.push("Queue: a fresh (<10m) unreviewed PR with pending CI is not listed under CI running: " + JSON.stringify(shown()));
      metric("need").click();
      if (shownNumber(401)) failures.push("Queue: a fresh (<10m) unreviewed PR with pending CI should not be listed under Need review: " + JSON.stringify(shown()));
      pendingPr.pushed = oldPushed; renderTable();
    }
    metric("blocked").click(); metric("ci_failed").click();
    if (!shownNumber(409) || shownNumber(401)) failures.push("Queue: the CI failing tab is wrong: " + JSON.stringify(shown()));
    metric("total").click();
  }
  {
    const f = (id, o) => Object.assign({ id, path: "a.py", line: 3, severity: "medium", kind: "other", title: "T" + id, status: "open", history: [] }, o);
    const why = { by: "lee", reason: "internal tool", url: "https://github.com/o/a/pull/1#c", check: { verdict: "upheld" } };
    const list = [f("F1"), f("F2", { explained: why }), f("F3", { kind: "security", explained: why }), f("F4", { status: "dismissed", explained: why })];
    const box = current => findingsBox({ repo: GT, number: 1 }, "sonnet", list, null, current);
    const now = box(true), nowText = text(now), frozen = box(false), frozenText = text(frozen);
    const chips = now.querySelectorAll(".chip").map(text), countOf = (t, w) => t.split(w).length - 1;
    if (chips.join("|") !== "Open|Open, explained|Open, explained|Dismissed" || countOf(nowText, "Explained by lee: internal tool.") !== 2
      || countOf(nowText, "An explained finding no longer blocks readiness.") !== 1 || countOf(nowText, "Security findings still block readiness when explained.") !== 1
      || now.querySelectorAll("a").length !== 2 || now.querySelectorAll("button").map(text).join("|") !== "I fixed it|Disprove|Dismiss|I fixed it|Disprove|Dismiss|I fixed it|Disprove|Dismiss|Reopen")
      failures.push("Findings box: explained findings or actions: " + JSON.stringify([chips, nowText]));
    {
      // Disprove opens a form for the reason, where it applies and the files; the other buttons of that finding step aside meanwhile.
      const teach = box(true);
      teach.querySelectorAll("button").find(b => text(b) === "Disprove").click();
      const form = teach.querySelector(".fr-teach");
      const scopes = form ? form.querySelectorAll("option").map(o => o.value).join("|") : "";
      if (!form || !form.querySelector("textarea") || scopes !== "pr|repo|org" || !form.querySelectorAll("button").map(text).includes("Save learning")
        || teach.querySelectorAll("button").map(text).filter(t => t === "Disprove").length !== 2 || !teach.querySelector("#finding-sonnet-F1"))
        failures.push("Findings box: the Disprove form: " + text(teach));
    }
    const waiting = findingsBox({ repo: GT, number: 1 }, "sonnet", [f("F5", { explained: { by: "lee", reason: "DISPROVED — x" } })], null, true);
    if (waiting.querySelectorAll(".chip").map(text).join("|") !== "Explanation being checked" || !text(waiting).includes("still counts as open until a model has checked it"))
      failures.push("Findings box: an explanation waiting for its check is not shown as being checked: " + text(waiting));
    if (frozen.querySelectorAll("button").length || !/could not be loaded, so they are shown as they were when this review was made/.test(frozenText))
      failures.push("Findings box: a list that is not current still has actions or does not say so: " + frozenText);
    const pending = findingsBox({ repo: GT, number: 1 }, "sonnet", [f("F1", { status: "resolved", counts_open: true, awaiting_confirmation: true }),
      f("F2", { status: "resolved", counts_open: false, awaiting_confirmation: false })], null, true);
    if (!text(pending).includes("1 open of 2") || pending.querySelectorAll(".chip").map(text).join("|") !== "Awaiting fix confirmation|Fixed")
      failures.push("Findings box: confirmation state is not reflected in the count and labels: " + text(pending));
    const stale = findingsBox({ repo: GT, number: 1 }, "sonnet", [f("F1", { status: "resolved" })], null, false);
    if (!text(stale).includes("Reported fixed; current status unavailable")) failures.push("Findings box: stale fixed state looks current: " + text(stale));
  }
  pages.activity = act;
  // Who made each change is on the row itself, not only in a tooltip.
  if (!act.reviewed || !/^Commit \d+ min ago ?by mira-k ?Review \d+ min ago ?by Opus/.test(act.reviewed.text)) failures.push("Last activity of a reviewed pull request: " + JSON.stringify(act.reviewed));
  if (!act.never || act.never.text.replace(/ /g, "") !== "Commit9hagobyrenovate-bot" || act.never.lines.length !== 1) failures.push("Last activity of a pull request with no review: " + JSON.stringify(act.never));
  // Reviews and Run cells: each review shows the model's own name and where it runs as two parts, and the Run cell is one button with a menu
  // for the row's model and depth (no model list squeezed into the row). A row set to something other than the default says so under the button.
  {
    const rc = {};
    const chips = doc.querySelectorAll("#rows .rchip");
    rc.chips = chips.map(c => ({ name: text(c.querySelector(".rn") || { textContent: "" }), via: c.querySelector(".rv") ? text(c.querySelector(".rv")) : "" }));
    if (!chips.length || rc.chips.some(c => !c.name || /[()]/.test(c.name) || !["Claude", "OpenCode"].includes(c.via))) failures.push("Review chips: " + JSON.stringify(rc.chips.slice(0, 6)));
    if (doc.querySelectorAll("#rows .c-act select").length) failures.push("Run cell still has a model list in the row");
    const cellOf = n => rowOf(n) && rowOf(n).querySelector(".c-act");
    const c405 = cellOf(405), c412 = cellOf(412);
    rc.labels = { never: c405 && text(c405.querySelector('[data-act="run"]')), reviewed: c412 && text(c412.querySelector('[data-act="run"]')) };
    if (rc.labels.never !== "Review" || rc.labels.reviewed !== "Re-review") failures.push("Run button labels: " + JSON.stringify(rc.labels));
    if (c405.querySelector(".pick")) failures.push("Run cell shows a model line though the row follows the default");
    // What the default (or the server's default) says, which earlier checks may have changed; pick something else for this one row.
    const base = S.settings.default_model, other = ["opus", "sonnet"].find(m => m !== base);
    const baseE = S.settings.default_effort, otherE = ["high", "low"].find(e => e !== baseE);
    const NAMES = { opus: "Opus 5.5", sonnet: "Sonnet 5.5" }, DEPTH = { low: "Quick", medium: "Standard", high: "Thorough" };
    doc.getElementById("rows").dispatchEvent({ type: "click", target: c405.querySelector('[data-act="options"]'), preventDefault() {}, stopPropagation() {} }); await settle();
    const menu = doc.getElementById("runMenu");
    const picks = () => menu.querySelectorAll("[data-pick]").map(b => ({ key: b.dataset.pick, on: b.getAttribute("aria-checked") === "true" }));
    rc.menu = { shown: !menu.hidden, picks: picks() };
    if (menu.hidden || rc.menu.picks.filter(p => p.key.startsWith("m:")).length !== S.models.length || rc.menu.picks.filter(p => p.key.startsWith("e:")).length !== S.efforts.length
      || !rc.menu.picks.some(p => p.key === "m:" + base && p.on)) failures.push("Run menu: " + JSON.stringify(rc.menu));
    const kimi = menu.querySelectorAll("[data-pick]").find(b => b.dataset.pick === "m:oc_kimi_k3");
    rc.menu.kimi = kimi ? kimi.querySelectorAll(".mi span").map(text) : null;
    if (JSON.stringify(rc.menu.kimi) !== JSON.stringify(["kimi-k3", "OpenCode"])) failures.push("Run menu: an OpenCode model is not shown as its name and OpenCode: " + JSON.stringify(rc.menu.kimi));
    const pickBtn = key => menu.querySelectorAll("[data-pick]").find(b => b.dataset.pick === key);
    pickBtn("m:" + other).click(); await settle();
    pickBtn("e:" + otherE).click(); await settle();
    const pickText = () => { const c = cellOf(405), p = c && c.querySelector(".pick"); return p ? text(p) : ""; };
    rc.after_both = { menu_open: !menu.hidden, pick: pickText(), checked: picks().filter(p => p.on).map(p => p.key) };
    if (!rc.after_both.menu_open || rc.after_both.pick !== `With ${NAMES[other]}, ${DEPTH[otherE].toLowerCase()} depth`
      || JSON.stringify(rc.after_both.checked) !== JSON.stringify(["m:" + other, "e:" + otherE])) failures.push("Run menu after picking a model and depth: " + JSON.stringify(rc.after_both));
    pickBtn("m:" + base).click(); await settle();
    rc.back_to_toolbar_model = pickText();
    if (rc.back_to_toolbar_model !== DEPTH[otherE] + " depth" || S.rowModel.has(GT + "#405")) failures.push("Picking the default's model again: " + JSON.stringify(rc.back_to_toolbar_model));
    if (!new RegExp(`Review .+ with ${NAMES[base] || ".+"}, ${DEPTH[otherE].toLowerCase()} depth`).test(cellOf(405).querySelector('[data-act="run"]').getAttribute("aria-label"))) failures.push("Run button does not say what it runs with");
    for (const f of doc.listeners.keydown || []) f({ type: "keydown", key: "Escape", target: menu.querySelector("button"), preventDefault() {} });
    await settle();
    if (!menu.hidden) failures.push("Escape does not close the Run menu");
    S.rowEffort.clear(); S.rowModel.clear(); renderTable();
    pages.run_cells = rc;
  }
  const queue = id => doc.getElementById(id);
  const change = (id, value) => {
    const node = queue(id);
    node.value = value;
    node.dispatchEvent({ type: "change", target: node });
  };
  const edits = settingsEdits({ a: 1, b: 1 }, { a: 2, b: 1 }, { a: 1, b: 3 });
  if (JSON.stringify(edits.payload) !== '{"a":2}' || JSON.stringify(edits.expected) !== '{"a":1}')
    failures.push("settings: saving an edit includes an unrelated remote change");
  if (settingsEdits({ a: 1 }, { a: 2 }, { a: 3 }).conflicts[0] !== "a")
    failures.push("settings: concurrent edit was not detected");
  const total = S.prs.length;
  const firstQueueRow = queue("rows").querySelector(".pr");
  if (!firstQueueRow || firstQueueRow.children.length !== 6 || !firstQueueRow.querySelector(".c-title .pr-ref") || !firstQueueRow.querySelector(".pr-ci"))
    failures.push("queue: PR identity and labeled CI are not grouped in the new layout");
  S.q = "example-tools #412"; renderTable();
  if (S.view.length !== 1 || S.view[0].number !== 412) failures.push("queue: repo plus exact PR number does not match");
  S.q = "#41"; renderTable();
  if (S.view.some(p => p.number === 412)) failures.push("queue: PR number matching is partial");
  S.q = ""; renderTable();
  if (!queue("batch").hidden) failures.push("queue: batch controls take space with no selection");
  if (text(queue("queueCount")) !== `${total} of ${total} open`) failures.push("queue: incorrect unfiltered result count");
  queue("selAll").checked = true;
  queue("selAll").dispatchEvent({ type: "change", target: queue("selAll") });
  change("repos", GT);
  const shown = S.prs.filter(pr => pr.repo === GT).length;
  if (text(queue("queueMetrics").querySelector(".n")) !== String(shown)) failures.push("queue: summary does not reflect the repo filter");
  const rowKey = keyOf(S.view[0]);
  S.rowModel.set(rowKey, "sonnet");
  S.rowEffort.set(rowKey, "high");
  change("batchModel", "opus");
  change("batchEffort", "low");
  if (queue("batch").hidden || S.rowModel.get(rowKey) !== "sonnet" || S.rowEffort.get(rowKey) !== "high")
    failures.push("queue: batch choices overwrite individual PR choices");
  if (text(queue("queueCount")) !== `${shown} of ${total} open` || queue("resetFilters").hidden ||
      text(queue("hiddenSelection")) !== `${total - shown} selected outside filters` || queue("hiddenSelection").hidden ||
      text(queue("selCount")) !== String(shown)) failures.push("queue: filtering does not distinguish visible and hidden selections");
  S.batchPending = true; renderTable();
  if (!queue("reviewSelected").disabled || !queue("batchModel").disabled || queue("reviewSelected").getAttribute("aria-busy") !== "true")
    failures.push("queue: redraw re-enabled pending batch action");
  S.batchPending = false; renderTable();
  queue("resetFilters").click();
  if (!queue("resetFilters").hidden || !queue("hiddenSelection").hidden || text(queue("selCount")) !== String(total))
    failures.push("queue: clearing filters lost selections");
  queue("clearSelection").click();
  if (S.selected.size || !queue("reviewSelected").disabled || queue("selAll").checked) failures.push("queue: clear selection left selected pull requests");
  queue("histBtn").click();
  if (queue("histwrap").hidden || queue("queueBtn").getAttribute("aria-pressed") !== "false") failures.push("queue: History did not activate");
  for (let i = 0; i < 20; i++) await tick();
  if (!html.includes('<h2 id="histTitle">History</h2>')) failures.push("History: missing workspace heading");
  const histSearch = doc.getElementById("hq"), histClear = doc.getElementById("histClear");
  histSearch.value = "no such review title";
  histSearch.dispatchEvent({ type: "input", target: histSearch });
  await new Promise(r => setTimeout(r, 250));
  if (histClear.hidden || text(doc.getElementById("histShown")) !== "0")
    failures.push("History: filter summary did not update");
  histClear.click();
  if (!histClear.hidden || histSearch.value || Number(text(doc.getElementById("histShown"))) < 1)
    failures.push("History: clearing filters did not restore the list");
  H.repo.value = H.type.value = H.model.value = "all"; H.replaced.checked = true;
  H.error = "offline"; renderHistory();
  if (queue("histNotice").hidden || !H.rows.children.length || !/last loaded results/.test(text(queue("histNotice"))))
    failures.push("history: cached rows hide the refresh failure");
  H.error = "";
  loc.hash = "#settings/notes"; await settle();
  const originalNote = ST.noteText;
  const notes = ST.root.querySelector('[data-fid="notes"]');
  notes.dispatchEvent({ type: "input", target: { value: originalNote + " keep this draft" } });
  queue("queueBtn").click(); await settle();
  loc.hash = "#settings/notes"; await settle();
  if (ST.noteText !== originalNote + " keep this draft") failures.push("settings: navigating away loses unsaved notes");
  ST.noteText = originalNote;
  queue("queueBtn").click(); await settle();
  if (loc.hash || queue("tablewrap").hidden || !queue("histwrap").hidden || !ST.root.hidden ||
      queue("queueBtn").getAttribute("aria-pressed") !== "true") failures.push("queue: home navigation did not return to pull requests");
  {
    const { openSettings, closeSettings, saveNotes } = sandbox.__api;
    const savedNotes = ST.notes, savedText = ST.noteText, savedSettings = S.settings;
    const pendingNotes = [], posts = [];
    sandbox.__api.setDemo(false);
    S.settings = { ...S.settings, can_edit: true };
    sandbox.fetch = async (url, opt) => {
      const reply = (status, body) => ({ ok: status < 400, status, json: async () => body });
      if (url.endsWith("/review/api/notes")) {
        if (opt && opt.method === "POST") {
          posts.push(JSON.parse(opt.body));
          if (posts[posts.length - 1]._expected === "another owner's edit") return reply(200, { saved: posts[posts.length - 1].text });
          return reply(409, { error: "Reviewer notes changed on the server. Your draft was not saved." });
        }
        return new Promise(resolve => pendingNotes.push((body, status = 200) => resolve(reply(status, body))));
      }
      return reply(502, { error: "unavailable in this check" });
    };
    ST.notes = null; ST.noteText = "";
    openSettings("notes"); closeSettings(false); openSettings("notes");
    pendingNotes[1]({ global: "newer saved notes", max: 12000 }); await settle();
    pendingNotes[0]({ global: "old response", max: 12000 }); await settle();
    if (ST.noteText !== "newer saved notes" || ST.notes.global !== "newer saved notes") failures.push("Reversed notes responses replaced the newer drawer session");
    closeSettings(false); openSettings("notes");
    ST.noteText = "my unsaved notes draft";
    await saveNotes();
    pendingNotes[2]({ global: "another owner's edit", max: 12000 }); await settle();
    if (posts.length !== 1 || posts[0]._expected !== "newer saved notes" || posts[0].text !== "my unsaved notes draft") failures.push("Notes save did not submit its loaded baseline and draft");
    if (ST.noteText !== "my unsaved notes draft" || ST.notes.global !== "newer saved notes" || ST.noteSaving) failures.push("Notes conflict or stale fetch destroyed the draft or advanced its baseline");
    ST.root.querySelectorAll("button").find(b => text(b) === "Compare with saved notes").click();
    pendingNotes[3]({ global: "another owner's edit", max: 12000 }); await settle();
    if (ST.noteText !== "my unsaved notes draft" || ST.notes.global !== "newer saved notes" || !text(ST.root).includes("another owner's edit")) failures.push("Comparing saved notes lost the draft or silently changed its baseline");
    ST.root.querySelectorAll("button").find(b => text(b) === "Use this saved version as baseline").click();
    if (ST.noteText !== "my unsaved notes draft" || ST.notes.global !== "another owner's edit") failures.push("Accepting a notes baseline did not retain the draft");
    ST.root.querySelector('[data-fid="notes"]').dispatchEvent({ type: "input", target: { value: "another owner's edit plus my draft" } });
    await saveNotes();
    if (posts.length !== 2 || posts[1]._expected !== "another owner's edit" || ST.notes.global !== "another owner's edit plus my draft" || ST.noteText !== ST.notes.global) failures.push("Notes conflict could not be merged and saved using the accepted baseline");
    ST.noteText = "draft while notes are unreadable";
    ST.root.querySelectorAll("button").find(b => text(b) === "Compare with saved notes").click();
    pendingNotes[4]({ error: "Notes cannot be read" }, 500); await settle();
    if (ST.noteText !== "draft while notes are unreadable" || ST.notes.global !== "another owner's edit plus my draft" || ST.noteCompare !== null) failures.push("Failed notes read replaced the draft or supplied an empty comparison baseline");
    closeSettings(false); ST.notes = savedNotes; ST.noteText = savedText; S.settings = savedSettings;
    sandbox.__api.setDemo(true);
  }
  {
    sandbox.__api.setDemo(false);
    const pr = S.prs[0], key = keyOf(pr), savedPrs = S.prs.slice();
    S.selected.add(key);
    sandbox.fetch = async () => ({ ok: false, status: 502, json: async () => ({ error: "GitHub unavailable", prs: [] }) });
    await load(true);
    if (S.prs.length !== savedPrs.length || !S.selected.has(key) || !S.loadError.includes("GitHub unavailable")) failures.push("A 502 state response cleared the list or selection");
    const pending = {}, posts = [];
    sandbox.fetch = (url, opt) => {
      if (opt && opt.method === "POST") {
        posts.push(JSON.parse(opt.body));
        const operation = url.endsWith("/post") ? "post" : "run";
        return new Promise(resolve => { pending[operation] = () => resolve({ ok: true, status: 200, json: async () => ({ url: "https://github.com/example" }) }); });
      }
      const kind = new URL(url, "https://example.test").searchParams.get("kind");
      return new Promise(resolve => { pending[kind] = value => resolve({ ok: true, status: 200, json: async () => ({ state: "done", text: value }) }); });
    };
    S.drawer = { key, model: S.models[0] };
    S.configured.github = true; S.configured.claude = true;
    const box = sandbox.__api.toolsBox(pr);
    doc.body.append(box);
    const button = label => box.querySelectorAll("button").find(b => text(b) === label);
    button("Describe").click();
    button("Suggest improvements").click();
    pending.improve("Improve result"); await tick(); await tick();
    pending.describe("Describe result"); await tick(); await tick();
    if (!text(box).includes("Improve result") || text(box).includes("Describe result")) failures.push("A delayed command response replaced the selected command");
    const post = button("Post as comment");
    if (!post) failures.push("The selected command has no post button");
    else {
      post.click(); await tick();
      if (!posts.length || posts[0].kind !== "improve") failures.push("Posting used a different command from the displayed result");
      button("Describe").click(); pending.describe("Current description"); await tick();
      pending.post(); await tick(); await tick();
      if (!text(box).includes("Current description")) failures.push("A delayed post response changed the selected command");
    }
    button("Ask a question").click();
    const question = box.querySelector("textarea"); question.value = "Does this work?";
    question.dispatchEvent({ type: "input", target: question });
    button("Ask").click(); await tick();
    button("Describe").click(); pending.describe("Description after run"); await tick();
    if (!pending.run) failures.push("The question was not submitted");
    else { pending.run(); await tick(); await tick(); }
    if (!text(box).includes("Description after run") || text(box).includes("Working on it")) failures.push("A delayed run response changed the selected command");
    box.remove(); S.drawer = null;
    {
      const realTimeout = sandbox.setTimeout, newSha = "b".repeat(40), polled = [], posted = [];
      sandbox.setTimeout = f => realTimeout(f, 0);
      sandbox.fetch = async (url, opt) => {
        const reply = body => ({ ok: true, status: 200, json: async () => body });
        if (opt && opt.method === "POST") { posted.push(JSON.parse(opt.body)); return reply(url.endsWith("/post") ? { url: "https://github.com/example" } : { queued: true, sha: newSha }); }
        const sha = new URL(url, "https://example.test").searchParams.get("sha");
        polled.push(sha);
        return sha === newSha ? reply({ state: "done", text: "Result for the new head", sha }) : { ok: false, status: 404, json: async () => ({ error: "no result yet" }) };
      };
      S.drawer = { key, model: S.models[0] };
      const moved = sandbox.__api.toolsBox(pr);
      doc.body.append(moved);
      const press = label => moved.querySelectorAll("button").find(b => text(b) === label);
      press("Describe").click(); await tick(); await tick();
      press("Run describe").click(); for (let i = 0; i < 6; i++) await tick();
      if (polled[0] !== pr.sha || polled[polled.length - 1] !== newSha || !text(moved).includes("Result for the new head")) failures.push("Polling did not follow the commit the server queued the command for: " + polled.join(","));
      const again = press("Post as comment");
      if (!again) failures.push("The moved command result has no post button");
      else { again.click(); await tick(); await tick(); if (posted.length < 2 || posted[posted.length - 1].sha !== newSha) failures.push("Posting used the old commit instead of the one the command ran for"); }
      moved.remove(); S.drawer = null; sandbox.setTimeout = realTimeout;
    }
    const held = sandbox.__api.findingsBox({ repo: "o/a", number: 1 }, "oc_kimi_k3", [
      { id: "F1", path: "a.py", line: 3, severity: "high", title: "Null deref", status: "open", history: [] },
      { id: "F2", path: "a.py", line: 9, severity: "medium", title: "Off by one", status: "held", hold: "Unverified by the second check: the code does not settle it", history: [] }], null);
    doc.body.append(held);
    if (!/1 open of 1, 1 held back/.test(text(held)) || !/Held back: not confirmed/.test(text(held)) || !/the code does not settle it/.test(text(held))) failures.push("Held finding not shown with its reason: " + text(held).slice(0, 300));
    held.remove();
    const failed = sandbox.__api.gradeBox({ mode: "check", checker: "sonnet", score: null, confirmed: 0, dropped: 0, unverified: 0, unchecked: 2, held: 2, failed: true, missed: [], summary: "The check failed, so no finding was checked." }, null);
    if (!/did not answer/.test(text(failed)) || !/2 held back/.test(text(failed))) failures.push("Failed strict check not shown: " + text(failed).slice(0, 300));
    sandbox.__api.setDemo(true);
  }
  {
    sandbox.__api.setDemo(false);
    const sent = [], gates = [];
    let doneF3 = false;
    const item = (id, path) => ({ id, path, line: 3, severity: "low", kind: "other", title: "Missing null check", status: "open", history: [] });
    const dismissed = ids => ["F1", "F2", "F3"].map(id => Object.assign(item(id, id + ".py"), { status: ids.includes(id) ? "dismissed" : "open" }));
    sandbox.fetch = async (url, opt) => {
      const body = JSON.parse(opt.body);
      sent.push(body);
      const reply = payload => ({ ok: true, status: 200, json: async () => payload });
      if (body.preview) return reply({ candidates: [{ number: 1, model: "sonnet", id: "F2", path: "F2.py", line: 3, severity: "low", title: "Missing null check" }] });
      if (body.id === "F3") return new Promise(done => gates.push(() => { doneF3 = true; done(reply({ findings: dismissed(["F3"]), also: 0, failed: 0 })); }));
      return reply({ findings: dismissed(body.similar && body.similar.length ? ["F1", "F2", "F3"] : doneF3 ? ["F1", "F3"] : ["F1"]), also: (body.similar || []).length, failed: 0 });
    };
    const list = [item("F1", "F1.py"), item("F2", "F2.py"), item("F3", "F3.py")];
    const box = findingsBox({ repo: "o/a", number: 1 }, "sonnet", list, null, true);
    doc.body.append(box);
    box.querySelectorAll("button").find(b => text(b) === "Dismiss").click();
    box.querySelectorAll("input").find(i => i.type === "checkbox").checked = true;
    box.querySelector(".fr").querySelectorAll("button").find(b => text(b) === "Dismiss").click();
    for (let i = 0; i < 10; i++) await tick();
    const preview = text(box);
    if (sent.length !== 1 || !sent[0].preview || sent[0].status !== undefined) failures.push("Bulk dismiss: the first request must only preview: " + JSON.stringify(sent));
    if (!/These 1 finding on this pull request state the same issue\. Only the ones listed will be dismissed\./.test(preview) || !/F2.*F2\.py:3/.test(preview) || !/Dismiss this and 1 more/.test(preview))
      failures.push("Bulk dismiss: the preview does not list the exact finding: " + preview.slice(0, 400));
    if (box.querySelectorAll("li").some(li => /Dismissed/.test(text(li)))) failures.push("Bulk dismiss: something was dismissed before the confirmation");
    box.querySelectorAll("button").find(b => text(b) === "Dismiss this and 1 more").click();
    for (let i = 0; i < 10; i++) await tick();
    const last = sent[sent.length - 1];
    if (last.status !== "dismissed" || JSON.stringify(last.similar) !== JSON.stringify([{ model: "sonnet", id: "F2" }])) failures.push("Bulk dismiss: the confirmation did not send exactly the listed findings: " + JSON.stringify(last));
    if (box.querySelectorAll(".chip").map(text).join("|") !== "Dismissed|Dismissed|Dismissed") failures.push("Bulk dismiss: the returned snapshot was not shown: " + box.querySelectorAll(".chip").map(text).join("|"));
    box.remove();
    const again = findingsBox({ repo: "o/a", number: 1 }, "sonnet", [item("F1", "F1.py"), item("F2", "F2.py"), item("F3", "F3.py")], null, true);
    doc.body.append(again);
    const open = id => again.querySelectorAll("li").find(li => text(li).includes(id)).querySelectorAll("button").find(b => text(b) === "Dismiss");
    const dismissIn = id => {
      open(id).click();
      again.querySelector(".fr").querySelectorAll("button").find(b => text(b) === "Dismiss").click();
    };
    dismissIn("F3");
    open("F1").click();
    if (!again.querySelector(".fr").querySelectorAll("button").find(b => text(b) === "Dismiss").disabled)
      failures.push("Findings box: another update was enabled while the first was pending");
    gates.forEach(release => release());
    for (let i = 0; i < 10; i++) await tick();
    again.querySelector(".fr").querySelectorAll("button").find(b => text(b) === "Dismiss").click();
    for (let i = 0; i < 10; i++) await tick();
    const chips = again.querySelectorAll(".chip").map(text).join("|");
    if (chips !== "Open|Dismissed|Dismissed") failures.push("Findings box: serialized updates did not retain both changes: " + chips);
    again.remove();
    const draftBox = findingsBox({ repo: "o/a", number: 1 }, "sonnet", [item("F1", "F1.py"), item("F2", "F2.py")], null, true);
    doc.body.append(draftBox);
    const openDraft = id => draftBox.querySelectorAll("li").find(li => text(li).includes(id)).querySelectorAll("button").find(b => text(b) === "Dismiss");
    openDraft("F1").click();
    const inp1 = draftBox.querySelector(".fr input.inp");
    inp1.value = "Needs a real fix";
    inp1.dispatchEvent({ type: "input" });
    const chk1 = draftBox.querySelectorAll("input").find(i => i.type === "checkbox");
    chk1.checked = true;
    chk1.dispatchEvent({ type: "change" });
    openDraft("F2").click();
    if (draftBox.querySelector(".fr input.inp").value !== "" || draftBox.querySelectorAll("input").find(i => i.type === "checkbox").checked)
      failures.push("Findings box: switching findings leaked draft into the second finding");
    openDraft("F1").click();
    if (draftBox.querySelector(".fr input.inp").value !== "Needs a real fix" || !draftBox.querySelectorAll("input").find(i => i.type === "checkbox").checked)
      failures.push("Findings box: switching back lost the saved dismissal reason or bulk choice");
    draftBox.remove();
    sandbox.__api.setDemo(true);
  }
  {
    sandbox.__api.setDemo(false);
    S.configured.github = true; S.configured.claude = true;
    const toasts = doc.getElementById("toasts"), toastText = () => text(toasts);
    const runs = [], feedback = [];
    let failRun = 0, failFeedback = false, runReply = null, waitRun = null;
    sandbox.fetch = async (url, opt) => {
      const reply = (status, body) => ({ ok: status < 400, status, json: async () => body });
      if (opt && opt.method === "POST" && url.endsWith("/review/api/run")) {
        const body = JSON.parse(opt.body);
        runs.push(body);
        if (waitRun) await waitRun();
        if (failRun && runs.length === failRun) return reply(500, { error: "the server is busy" });
        if (runReply) return reply(202, runReply);
        return reply(202, { queued: body.items.map(i => ({ repo: i.repo, number: i.number, sha: byKey.get(keyOf(i)).sha })), skipped: [] });
      }
      if (opt && opt.method === "POST" && url.endsWith("/review/api/feedback")) {
        feedback.push(JSON.parse(opt.body));
        return failFeedback ? reply(400, { error: "bad request" }) : reply(200, { saved: true });
      }
      if (opt && opt.method === "POST" && url.endsWith("/review/api/cancel")) return reply(200, { cancelled: 0 });
      return reply(502, { error: "no state in this check" });
    };
    const savedSelected = new Set(S.selected), savedView = S.view;
    const fake = n => ({ repo: GT, number: 9000 + n, sha: "f" + n, reviews: [] });
    const pick = n => {
      const prs = Array.from({ length: n }, (_, i) => fake(i));
      for (const p of prs) byKey.set(keyOf(p), p);
      S.view = prs; S.selected = new Set(prs.map(keyOf));
      return prs;
    };
    const drop = prs => { for (const p of prs) { byKey.delete(keyOf(p)); S.selected.delete(keyOf(p)); } S.selected = new Set(savedSelected); };
    for (const n of [25, 26, 60]) {
      runs.length = 0;
      const prs = pick(n);
      await sandbox.__api.runSelected(); await settle();
      const sizes = runs.map(r => r.items.length);
      if (JSON.stringify(sizes) !== JSON.stringify(Array.from({ length: Math.ceil(n / 25) }, (_, i) => Math.min(25, n - 25 * i)))) failures.push(`Selecting ${n} pull requests sent batches of ${JSON.stringify(sizes)}`);
      if (new Set(runs.flatMap(r => r.items.map(i => i.number))).size !== n) failures.push(`Selecting ${n} pull requests did not send each one exactly once`);
      if (!toastText().includes(`Queued ${n} `)) failures.push(`Selecting ${n} pull requests: the toast does not say ${n} were queued: ${toastText()}`);
      drop(prs); toasts.replaceChildren();
    }
    {
      runs.length = 0; failRun = 2;
      const prs = pick(26);
      await sandbox.__api.runSelected(); await settle();
      const left = S.selected.size;
      if (!toastText().includes("Could not queue 1 of the 26") || !toastText().includes("the server is busy")) failures.push("A failed second batch is not reported with its count and reason: " + toastText());
      if (!toastText().includes("Queued 25 ")) failures.push("The first batch of a partly failed selection is not reported as queued: " + toastText());
      failRun = 0;
      drop(prs); toasts.replaceChildren();
      if (left !== 1) failures.push("After a failed second batch the unsent pull request should stay selected, but " + left + " did");
    }
    {
      runs.length = 0;
      const prs = pick(2);
      runReply = { queued: prs.map(p => ({ repo: p.repo, number: p.number, sha: p.sha })), skipped: [] };
      let release;
      waitRun = () => new Promise(resolve => { release = resolve; });
      const pending = sandbox.__api.runSelected();
      await tick();
      const newer = { ...prs[0], sha: "newer-head", reviews: [] };
      byKey.set(keyOf(newer), newer); S.view = [newer, prs[1]];
      release(); await pending; await settle();
      if (newer.reviews.length) failures.push("A delayed batch receipt marked a different PR head queued after refresh failed");
      if (!S.selected.has(keyOf(newer))) failures.push("A delayed batch receipt cleared selection for an unmatched newer PR head");
      if (!prs[1].reviews.some(r => r.state === "queued") || S.selected.has(keyOf(prs[1]))) failures.push("A matching batch receipt did not mark queued and clear selection");
      waitRun = null; runReply = null; drop(prs); toasts.replaceChildren();
    }
    {
      // Review selected moves the rows at the click, not when the server answers, and a refresh in between does not move them back.
      runs.length = 0;
      const prs = pick(2), savedPrs = S.prs;
      runReply = { queued: [{ repo: GT, number: prs[0].number, sha: prs[0].sha }], skipped: [{ repo: GT, number: prs[1].number, reason: "that pull request is not open" }] };
      let release;
      waitRun = () => new Promise(resolve => { release = resolve; });
      const queued = p => !!p.review && p.review.state === "queued";
      const pending = sandbox.__api.runSelected();
      await tick();
      if (!prs.every(queued)) failures.push("Selected pull requests are not shown as queued until the server answers");
      const fresh = prs.map((p, i) => fake(i));
      sandbox.__api.applyState({ configured: S.configured, settings: S.settings, models: S.models, prs: fresh });
      if (!fresh.every(queued)) failures.push("A refresh before the server answers moves the selected pull requests out of the queue");
      release(); await pending; await settle();
      if (!queued(fresh[0])) failures.push("An accepted review left the queue when the server answered");
      if (queued(fresh[1]) || fresh[1].reviews.length || !S.selected.has(keyOf(fresh[1]))) failures.push("A skipped pull request is still shown as queued, or lost its selection");
      const later = fake(1);
      sandbox.__api.applyState({ configured: S.configured, settings: S.settings, models: S.models, prs: [later] });
      if (queued(later)) failures.push("A finished request still marks pull requests queued on the next refresh");
      S.prs = savedPrs; byKey.clear(); for (const p of savedPrs) byKey.set(keyOf(p), p);
      waitRun = null; runReply = null; drop(prs); toasts.replaceChildren();
    }
    {
      runs.length = 0;
      const prs = pick(2), asked = sandbox.confirm;
      prs[1].checks = "failure"; sandbox.confirm = () => false;
      runReply = { queued: [], skipped: [] };
      let release;
      waitRun = () => new Promise(resolve => { release = resolve; });
      const pending = sandbox.__api.runSelected();
      await tick();
      if (prs[1].reviews.length || !S.selected.has(keyOf(prs[1]))) failures.push("A CI-failing pull request that was not confirmed is shown as queued");
      release(); await pending; await settle();
      sandbox.confirm = asked; waitRun = null; runReply = null; drop(prs); toasts.replaceChildren();
    }
    {
      runs.length = 0; runReply = { queued: false, sha: "f0", reason: "already running", effort: "low" };
      const pr = fake(0); byKey.set(keyOf(pr), pr);
      let release;
      waitRun = () => new Promise(resolve => { release = resolve; });
      const pending = sandbox.__api.runOne(pr, "sonnet", "high");
      await tick();
      if (!pr.review || pr.review.state !== "queued") failures.push("A single review is not shown as queued until the server answers");
      toasts.replaceChildren();
      await sandbox.__api.cancelOne(pr, "sonnet"); await tick();
      if (!toastText().includes("not queued this review yet")) failures.push("Cancelling before the server queued the review does not say so: " + toastText());
      release(); await pending; await settle();
      if ((pr.review && pr.review.state === "queued") || pr.reviews.length) failures.push("A single review the server refused is still shown as queued");
      waitRun = null; runReply = null; byKey.delete(keyOf(pr)); toasts.replaceChildren();
    }
    {
      runs.length = 0; runReply = { queued: false, sha: "sha", reason: "already running", effort: "low" };
      const pr = fake(0); byKey.set(keyOf(pr), pr);
      await sandbox.__api.runOne(pr, "sonnet", "high"); await settle();
      if (!toastText().includes("was not queued: already running at Quick depth")) failures.push("A single review that was not queued is announced as queued: " + toastText());
      if (pr.reviews.length) failures.push("A single review that was not queued was marked queued on the row");
      runReply = { queued: true, sha: "sha" }; toasts.replaceChildren();
      await sandbox.__api.runOne(pr, "sonnet", "high"); await settle();
      if (!toastText().includes("Queued ")) failures.push("A queued single review is not announced as queued: " + toastText());
      runReply = null; byKey.delete(keyOf(pr)); toasts.replaceChildren();
    }
    {
      const configured = S.configured, settings = S.settings, models = S.models;
      S.models = ["sonnet", "opus", "oc_kimi_k3"];
      for (const can_edit of [true, false]) for (const claude of [true, false]) {
        runs.length = 0;
        S.configured = { github: true, claude, opencode: !claude };
        const savedDefault = claude ? "oc_kimi_k3" : "sonnet", chosen = claude ? "opus" : "oc_kimi_k3";
        S.settings = { ...settings, can_edit, default_model: savedDefault };
        const pr = fake(0); byKey.set(keyOf(pr), pr); S.rowModel.delete(keyOf(pr));
        const entry = sandbox.__api.rdEntry(pr, "ready"), select = entry.querySelector(".rd-model"), button = entry.querySelector(".rd-run");
        if (!select || button.disabled || select.querySelectorAll("option").some(o => o.value.startsWith("oc_") === claude)) failures.push("Ready model selection includes unavailable providers or blocks a non-owner");
        select.value = chosen; select.dispatchEvent({ type: "change", target: select });
        runReply = { queued: true, sha: pr.sha };
        button.click(); await settle();
        if (runs.length !== 1 || runs[0].model !== chosen || S.settings.default_model !== savedDefault) failures.push("Ready did not submit the selected available model without changing owner settings");
        byKey.delete(keyOf(pr)); S.rowModel.delete(keyOf(pr)); toasts.replaceChildren();
      }
      for (const github of [true, false]) {
        S.configured = { github, claude: false, opencode: false };
        const pr = fake(0); byKey.set(keyOf(pr), pr);
        const entry = sandbox.__api.rdEntry(pr, "ready");
        if (!entry.querySelector(".rd-run").disabled || entry.querySelector(".rd-model") || !/Ask the server owner/.test(text(entry))) failures.push("Ready lacks an actionable disabled explanation when no reviewer can run");
        byKey.delete(keyOf(pr));
      }
      runReply = null; S.configured = configured; S.settings = settings; S.models = models;
    }
    {
      const pr = { ...fake(800), sha: "draft-head" }, newer = { ...pr, sha: "new-head" };
      const button = (box, label) => box.querySelectorAll("button").find(b => text(b) === label);
      let box = sandbox.__api.feedbackBox(pr, "sonnet", {});
      button(box, "Partly wrong").click();
      box.querySelector("textarea").dispatchEvent({ type: "input", target: { value: "feedback draft" } });
      box.querySelector("input").dispatchEvent({ type: "change", target: { checked: true } });
      box = sandbox.__api.feedbackBox({ ...pr }, "sonnet", {});
      if (box.querySelector("textarea").value !== "feedback draft" || !box.querySelector("input").checked || button(box, "Partly wrong").getAttribute("aria-checked") !== "true") failures.push("Same-head drawer refresh lost feedback fields");
      const otherModel = sandbox.__api.feedbackBox(pr, "opus", {}), moved = sandbox.__api.feedbackBox(newer, "sonnet", {});
      if (otherModel.querySelector("textarea").value || moved.querySelector("textarea").value || !text(moved).includes("feedback draft")) failures.push("Feedback draft crossed model/head boundaries or earlier draft disappeared");
      button(box, "Send feedback").click(); await settle();
      if (sandbox.__api.feedbackBox(pr, "sonnet", {}).querySelector("textarea").value) failures.push("Successfully submitted feedback draft survived refresh");
      const oldFetch = sandbox.fetch, oldDrawer = S.drawer;
      const asked = [];
      sandbox.fetch = async (url, opt) => {
        if (opt && opt.method === "POST") { asked.push(JSON.parse(opt.body)); return { ok: true, status: 202, json: async () => ({ queued: true, sha: pr.sha }) }; }
        return { ok: false, status: 404, json: async () => ({}) };
      };
      byKey.set(keyOf(pr), pr); S.drawer = { key: keyOf(pr), model: "sonnet" };
      let tools = sandbox.__api.toolsBox(pr); doc.body.append(tools);
      button(tools, "Ask a question").click();
      tools.querySelector("textarea").dispatchEvent({ type: "input", target: { value: "unsent question" } });
      tools.remove(); tools = sandbox.__api.toolsBox({ ...pr }); doc.body.append(tools);
      if (tools.querySelector("textarea").value !== "unsent question") failures.push("Same-head refresh lost the question draft");
      const newerTools = sandbox.__api.toolsBox(newer);
      button(newerTools, "Ask a question").click();
      if (newerTools.querySelector("textarea").value || !text(newerTools).includes("unsent question")) failures.push("Question draft crossed heads or earlier draft disappeared");
      byKey.set(keyOf(pr), newer); button(tools, "Ask").click(); await settle();
      if (asked.length) failures.push("Stale drawer submitted a question for a different current head");
      byKey.set(keyOf(pr), pr); button(tools, "Ask").click(); await settle();
      if (asked.length !== 1 || asked[0].expected_sha !== pr.sha || asked[0].question !== "unsent question") failures.push("Question submission did not pin its draft head");
      tools.remove(); const cleared = sandbox.__api.toolsBox(pr); button(cleared, "Ask a question").click();
      if (cleared.querySelector("textarea").value) failures.push("Successfully queued question draft survived refresh");
      let finish;
      sandbox.fetch = async (url, opt) => {
        if (opt && opt.method === "POST") { asked.push(JSON.parse(opt.body)); return new Promise(resolve => { finish = (ok, body) => resolve({ ok, status: ok ? 200 : 500, json: async () => body }); }); }
        return { ok: false, status: 404, json: async () => ({}) };
      };
      doc.body.append(cleared);
      cleared.querySelector("textarea").dispatchEvent({ type: "input", target: { value: "Question one" } });
      button(cleared, "Ask").click();
      cleared.querySelector("textarea").dispatchEvent({ type: "input", target: { value: "Question two" } });
      finish(true, { queued: true, sha: pr.sha }); await settle();
      cleared.remove();
      const laterQuestion = sandbox.__api.toolsBox(pr);
      if (asked[asked.length - 1].question !== "Question one" || laterQuestion.querySelector("textarea").value !== "Question two") failures.push("Delayed question receipt cleared newer unsent text");
      for (const success of [false, true]) {
        let feedbackView = sandbox.__api.feedbackBox(pr, "sonnet", {}); doc.body.append(feedbackView);
        button(feedbackView, "Good").click();
        feedbackView.querySelector("textarea").dispatchEvent({ type: "input", target: { value: "pending feedback" } });
        button(feedbackView, "Send feedback").click();
        feedbackView.remove(); feedbackView = sandbox.__api.feedbackBox({ ...pr }, "sonnet", {}); doc.body.append(feedbackView);
        if (!feedbackView.querySelector("textarea").disabled) failures.push("Rebuilt feedback form allowed editing an in-flight submission");
        finish(success, success ? { saved: true } : { error: "try later" }); await settle();
        if (success ? !text(feedbackView).includes("Thanks, feedback saved") : feedbackView.querySelector("textarea").disabled || button(feedbackView, "Send feedback").disabled || feedbackView.querySelector("textarea").value !== "pending feedback") failures.push("Delayed feedback completion left the rebuilt form stale or disabled");
        feedbackView.remove();
      }
      sandbox.fetch = oldFetch; S.drawer = oldDrawer; byKey.delete(keyOf(pr)); toasts.replaceChildren();
    }
    {
      const box = sandbox.__api.feedbackBox(fake(0), "sonnet", {});
      doc.body.append(box);
      const check = () => box.querySelector("input"), area = () => box.querySelector("textarea");
      const send = () => box.querySelectorAll("button").find(b => text(b) === "Send feedback");
      const warn = () => box.querySelectorAll("p").find(e => /^A lesson is at most/.test(text(e)));
      const type = v => { area().value = v; area().dispatchEvent({ type: "input", target: area() }); };
      const teach = on => { const c = check(); c.checked = on; c.dispatchEvent({ type: "change", target: c }); };
      if (check().checked) failures.push("Teaching the reviewer must be an explicit choice, but the box starts ticked");
      if (!/every repository and organization/.test(text(box))) failures.push("The feedback form does not say that a lesson is shared by every repository before submitting: " + text(box));
      box.querySelectorAll("button").find(b => text(b) === "Good").click();
      type("x".repeat(1500));
      if (send().disabled) failures.push("A 1500 character note cannot be saved as feedback only");
      teach(true);
      if (!send().disabled || !warn() || warn().hidden) failures.push("A 1500 character note with teaching on is not stopped before sending with the reason shown");
      if (area().value.length !== 1500) failures.push("Ticking the lesson box lost the note");
      type("x".repeat(1000));
      if (send().disabled || (warn() && !warn().hidden)) failures.push("A 1000 character lesson is refused");
      type("x".repeat(1001));
      if (!send().disabled) failures.push("A 1001 character lesson is not refused");
      type("x ".repeat(400) + "y");
      if (send().disabled) failures.push("The lesson limit is applied to the raw note instead of the whitespace-normalised text the server checks");
      type("y".repeat(1500)); teach(false);
      if (send().disabled) failures.push("Unticking the lesson box does not allow the long note to be saved as feedback");
      failFeedback = true;
      send().click(); await settle();
      if (area().value !== "y".repeat(1500)) failures.push("The note was lost after the feedback failed to save");
      failFeedback = false;
      send().click(); await settle();
      const last = feedback[feedback.length - 1];
      if (!last || last.teach !== false || last.note.length !== 1500) failures.push("Long feedback without teaching was sent as " + JSON.stringify(last && { teach: last.teach, len: last.note.length }));
      box.remove(); toasts.replaceChildren();
    }
    S.view = savedView; S.selected = savedSelected;
    sandbox.__api.setDemo(true);
  }
  {
    const prior = sandbox.fetch, requests = [];
    sandbox.fetch = async url => { requests.push(String(url)); return { ok: true, status: 200, json: async () => ({ repo: GT, number: 1, sha: "123456789abcdef", nodes: [{ id: "folder:src", kind: "folder", path: "src", name: "src", symbols: 2, internal: 1 }], links: [] }) }; };
    const panel = sandbox.__api.codeGraphBox({ repo: GT, sha: "123456789abcdef" });
    doc.body.append(panel); panel.open = true; panel.dispatchEvent({ type: "toggle" }); await settle();
    if (!text(panel).includes("123456789abc") || !text(panel).includes("src")) failures.push("Code graph did not show the commit and indexed folder");
    else {
      panel.querySelector(".rg-ins-row").click(); await settle();
      panel.querySelector(".rg-ins-actions .btn.primary").click(); await settle();
      if (!requests.at(-1).includes("scope=src")) failures.push("Code graph did not open the selected folder");
    }
    panel.remove(); sandbox.fetch = prior;
  }
  await require("./page_render_state.js")({ sandbox, doc, S, byKey, keyOf, failures, tick, settle, text, GT, api: sandbox.__api });
  {
    loc.hash = "#ready"; await settle();
    if (RD.root.hidden || !RD.data) failures.push("#ready: the page did not load its list");
    const before = RD.data && RD.data.allows, saved = demoSettings.ready_allows;
    demoSettings.ready_allows = before === "low" ? "none" : "low";
    await load(); await settle();
    if (!RD.data || RD.data.allows !== demoSettings.ready_allows) failures.push("#ready: a readiness change made elsewhere did not reach the open page without pressing Refresh");
    sandbox.__api.setDemo(false);
    sandbox.fetch = async () => { throw new Error("offline"); };
    const shown = RD.data;
    await load(); await settle();
    if (RD.data !== shown || !/may be out of date/.test(text(RD.root))) failures.push("#ready: a failed refresh does not keep the last list and say it may be out of date");
    sandbox.__api.setDemo(true);
    demoSettings.ready_allows = saved;
    await load(); await settle();
    if (RD.data.allows !== saved || /may be out of date/.test(text(RD.root))) failures.push("#ready: the page did not recover when the server answered again");
    loc.hash = ""; await settle();
  }
  await require("./page_render_perf.js")({ sandbox, doc, winListeners, failures, tick, text, GT, api: sandbox.__api });
  process.stdout.write(JSON.stringify({ ok: !failures.length, failures, pages }, null, 1) + "\n", () => process.exit(failures.length ? 1 : 0));
})().catch(e => { process.stdout.write(JSON.stringify({ ok: false, failures: ["render check crashed: " + (e && e.stack || e)] }) + "\n", () => process.exit(1)); });
