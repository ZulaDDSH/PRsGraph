const $ = (s, r = document) => r.querySelector(s);
const DEMO = new URLSearchParams(location.search).get("demo") === "1";
const PREFS_KEY = "prr.prefs.v1";

function loadPrefs() { try { const v = JSON.parse(localStorage.getItem(PREFS_KEY)); return v && typeof v === "object" ? v : {}; } catch { return {}; } }
function savePrefs() { try { localStorage.setItem(PREFS_KEY, JSON.stringify(prefs)); } catch {} }
const prefs = loadPrefs();

const STATUSES = ["all", "need", "progress", "findings", "done", "ready_to_merge", "done_not_ready", "blocked", "ci_failed", "ci_running", "incomplete", "failed"];
const REVIEWED_KEYS = ["all", "hour", "day", "week", "older", "never"];
const SORTKEYS = ["updated", "oldest", "number", "size", "status"];
const S = {
  prs: [], view: [], configured: { github: true, claude: true }, settings: null, models: ["sonnet", "opus", "haiku"], efforts: ["low", "medium", "high"],
  error: "", loadError: "", limit: null, fetchedAt: 0, loaded: false, selected: new Set(), cursor: "", q: "", batchPending: false,
  repo: typeof prefs.repo === "string" ? prefs.repo : "all",
  status: STATUSES.includes(prefs.status) ? prefs.status : "all",
  hideDrafts: !!prefs.hideDrafts,
  reviewed: REVIEWED_KEYS.includes(prefs.reviewed) ? prefs.reviewed : "all",
  author: typeof prefs.author === "string" ? prefs.author : "all",
  sort: SORTKEYS.includes(prefs.sort) ? prefs.sort : "updated",
  rowModel: new Map(), rowEffort: new Map(), batch: { model: "", effort: "" },
  posting: new Set(), drawer: null,
};
const byKey = new Map();
const prevState = new Map();
const running = new Set();
const pendingRuns = new Set();
let timer = null, reqId = 0, lastSig = "";

const NS = "http://www.w3.org/2000/svg";
const ICONS = {
  refresh: "M13.5 8a5.5 5.5 0 1 1-1.7-4M13.5 2.5v3.2h-3.2",
  theme: "M8 2.5a5.5 5.5 0 1 0 0 11a5.5 5.5 0 0 0 0-11zM8 2.5v11M8 5.5h2M8 8h2.6M8 10.5h2",
  close: "M3.5 3.5l9 9M12.5 3.5l-9 9",
  ext: "M9.5 2.5h4v4M13.5 2.5L7.5 8.5M11.5 9v3.5a1 1 0 0 1-1 1h-7a1 1 0 0 1-1-1v-7a1 1 0 0 1 1-1H7",
  ok: "M2.5 8.5l3.5 3.5l7.5-8",
  clock: "M8 2.5a5.5 5.5 0 1 0 0 11a5.5 5.5 0 0 0 0-11zM8 5v3.2l2 1.3",
  search: "M7 2.5a4.5 4.5 0 1 0 0 9a4.5 4.5 0 0 0 0-9zM10.5 10.5L14 14",
  post: "M2.5 3.5h11v7.5h-6l-3 2.5V11h-2z",
  dots: "M3.5 8h.01M8 8h.01M12.5 8h.01",
  sliders: "M2.5 4.5h11M2.5 8h11M2.5 11.5h11M5.5 3v3M10.5 6.5v3M7 10v3",
  down: "M4 6.5l4 4l4-4",
};
function icon(name, small) {
  const svg = document.createElementNS(NS, "svg");
  svg.setAttribute("viewBox", "0 0 16 16");
  svg.setAttribute("aria-hidden", "true");
  svg.setAttribute("focusable", "false");
  svg.setAttribute("class", small ? "ico sm" : "ico");
  const p = document.createElementNS(NS, "path");
  p.setAttribute("d", ICONS[name]);
  svg.append(p);
  return svg;
}

function el(tag, attrs, ...kids) {
  const e = document.createElement(tag);
  if (attrs) for (const [k, v] of Object.entries(attrs)) {
    if (v === undefined || v === null) continue;
    if (k === "class") e.className = v;
    else if (k === "text") e.textContent = v;
    // A string is a whole declaration; Object.assign would copy it letter by letter, which a real CSSStyleDeclaration refuses.
    else if (k === "style") { if (typeof v === "string") e.style.cssText = v; else Object.assign(e.style, v); }
    else if (k === "dataset") Object.assign(e.dataset, v);
    else if (k === "on") for (const [n, f] of Object.entries(v)) e.addEventListener(n, f);
    else if (k in e) e[k] = v;
    else e.setAttribute(k, v);
  }
  for (const kid of kids) if (kid !== null && kid !== undefined && kid !== false) e.append(kid);
  return e;
}
// Replace a node's children. Use this instead of replaceChildren, which would show a skipped (null) child as the text "null".
function put(node, ...kids) {
  node.replaceChildren(...kids.filter(kid => kid !== null && kid !== undefined && kid !== false));
  return node;
}
// One setting as a full-width row: its name and description on the left, its control on the right.
function setRow(label, hints, controls, labelId) {
  return el("div", { class: "field" },
    el("div", { class: "fmeta" }, el("div", { class: "fl", id: labelId, text: label }), ...hints.filter(Boolean)),
    el("div", { class: "fctl" }, ...controls.filter(Boolean)));
}
const isHint = k => !!k && /\bhint\b/.test(k.className || "");

const s = v => (v === null || v === undefined ? "" : String(v));
const num = v => (typeof v === "number" && Number.isFinite(v) ? v : null);
const fmt = n => n.toLocaleString();
const shortRepo = r => s(r).split("/").pop() || "—";
const keyOf = pr => pr.repo + "#" + pr.number;
const cap = t => t.charAt(0).toUpperCase() + t.slice(1);
const nowS = () => Math.floor(Date.now() / 1000);
function safeUrl(u) { try { const x = new URL(s(u)); return x.protocol === "https:" || x.protocol === "http:" ? x.href : ""; } catch { return ""; } }
function toMs(v) { if (v === null || v === undefined || v === "") return NaN; const t = typeof v === "number" ? v * 1000 : Date.parse(v); return Number.isFinite(t) ? t : NaN; }
function rel(ms) {
  if (!Number.isFinite(ms)) return "—";
  const sec = Math.max(0, (Date.now() - ms) / 1000);
  if (sec < 45) return "just now";
  if (sec < 3600) return Math.max(1, Math.floor(sec / 60)) + " min ago";
  if (sec < 86400) return Math.floor(sec / 3600) + " h ago";
  if (sec < 30 * 86400) return Math.floor(sec / 86400) + " d ago";
  return Math.floor(sec / (30 * 86400)) + " mo ago";
}
const full = ms => (Number.isFinite(ms) ? new Date(ms).toLocaleString() : "");
function dur(sec) {
  if (!Number.isFinite(sec) || sec < 0) return "";
  if (sec < 60) return Math.round(sec) + " s";
  const m = Math.floor(sec / 60);
  return m + " min " + Math.round(sec - m * 60) + " s";
}
const plain = m => s(m).replace(/[.\s]+$/, "") || "request failed";
function debounce(fn, ms) { let t = 0; return () => { clearTimeout(t); t = setTimeout(fn, ms); }; }
const validList = a => Array.isArray(a) && a.length > 0 && a.every(x => typeof x === "string");

const STATE = {
  none: { label: "Not reviewed", cls: "neu" },
  queued: { label: "Queued", cls: "info" },
  running: { label: "Running", cls: "info" },
  done: { label: "Review finished", cls: "neu" },
  failed: { label: "Failed", cls: "bad" },
  stale: { label: "Needs re-review", cls: "warn" },
};
const EFFORT_LABEL = { low: "Quick", medium: "Standard", high: "Thorough" };
const effLabel = e => EFFORT_LABEL[e] || cap(s(e));
const MODEL_NAME = { sonnet: "Sonnet 5.5", opus: "Opus 5.5", haiku: "Haiku 5.5", ember_1_1: "Ember 1.1", coderabbit: "CodeRabbit" };
const MODEL_ID = { sonnet: "claude-sonnet-5-5", opus: "claude-opus-5-5", haiku: "claude-haiku-5-5", ember_1_1: "muse-ember-1.1" };
const MODEL_NOTE = { sonnet: "balanced: good quality at a moderate speed", opus: "strongest: deepest analysis, slowest", haiku: "fastest: lighter, surface-level checks", ember_1_1: "Meta Muse Ember 1.1: direct API reviewer via api.meta.ai", coderabbit: "CodeRabbit GitHub inline reviews imported automatically" };
const isExternalModel = m => m === "coderabbit";
const modelName = m => MODEL_NAME[m] || (S.settings && S.settings.model_names && typeof S.settings.model_names[m] === "string" ? S.settings.model_names[m] : cap(s(m)));
const modelProvider = m => (isExternalModel(m) ? "external" : s(m).startsWith("oc_") ? "opencode" : (S.settings && Array.isArray(S.settings.meta_models) ? S.settings.meta_models : ["ember_1_1"]).includes(m) ? "meta" : "claude");
const canReview = model => !!(S.configured.github && !isExternalModel(model) && (model ? S.configured[modelProvider(model)] : (S.configured.claude || S.configured.opencode || S.configured.meta)));
const EFFORT_NOTE = {
  low: "Fast pass. Looks for obvious bugs and risky changes. Usually under a minute.",
  medium: "Balanced review. Reads the change carefully and checks edge cases. A minute or two.",
  high: "Deep review. Reasons through every changed path before answering. Takes the longest.",
};
const rv = pr => (pr.review && typeof pr.review === "object" ? pr.review : { state: "none" });
const rstate = r => (r && Object.hasOwn(STATE, r.state) ? r.state : "none");
const stateOf = pr => rstate(rv(pr));
const entryBusy = r => rstate(r) === "queued" || rstate(r) === "running";
const canViewR = r => rstate(r) === "done" || rstate(r) === "failed";
const postedOf = r => (r && r.posted && typeof r.posted === "object" ? r.posted : null);
function reviewsOf(pr) {
  if (Array.isArray(pr.reviews)) return pr.reviews.filter(r => r && typeof r === "object" && r.model);
  const r = rv(pr);
  return r.model && ["queued", "running", "done", "failed"].includes(r.state) ? [r] : [];
}
const anyBusy = pr => entryBusy(rv(pr)) || reviewsOf(pr).some(entryBusy);
function pickModel(pr) { const l = reviewsOf(pr); return (l.find(canViewR) || l[0] || {}).model || ""; }
function defaultModel() { const st = S.settings; return st && S.models.includes(st.default_model) ? st.default_model : S.models[0]; }
function defaultEffort() { const st = S.settings; return st && S.efforts.includes(st.default_effort) ? st.default_effort : (S.efforts.includes("medium") ? "medium" : S.efforts[0]); }
const baseModel = () => defaultModel();
const baseEffort = () => defaultEffort();
const modelFor = pr => S.rowModel.get(keyOf(pr)) || baseModel();
const effortFor = pr => S.rowEffort.get(keyOf(pr)) || baseEffort();
// A model's own name and where it runs, kept apart so the row can show both without one long label: "kimi-k3 (OpenCode)" is kimi-k3 on OpenCode.
function modelParts(m) {
  const full = modelName(m), hit = /^(.*\S)\s*\(([^()]+)\)$/.exec(full);
  return hit ? { name: hit[1], via: hit[2] } : { name: full, via: isExternalModel(m) ? "GitHub" : modelProvider(m) === "meta" ? "Meta" : Object.hasOwn(MODEL_NAME, m) ? "Claude" : "" };
}
function markQueued(pr, model, effort) {
  pr.reviews = [{ model, effort, state: "queued" }, ...reviewsOf(pr).filter(r => r.model !== model)];
  pr.review = { state: "queued", model, effort };
}
function showPending(m) {
  const pr = byKey.get(m.key);
  if (!pr || pr.sha !== m.sha || reviewsOf(pr).some(r => r.model === m.model && entryBusy(r))) return;
  m.marked = pr;
  m.before = { reviews: pr.reviews, review: pr.review };
  markQueued(pr, m.model, m.effort);
}
function markPending(pr, model, effort) {
  const m = { key: keyOf(pr), sha: pr.sha, model, effort };
  pendingRuns.add(m);
  showPending(m);
  return m;
}
// Puts the row back to what the server last said; clearing lastSig makes the next poll apply even an unchanged body.
function endPending(m) {
  if (!pendingRuns.delete(m)) return;
  lastSig = "";
  if (m.marked) Object.assign(m.marked, m.before);
  for (const other of pendingRuns) if (other.key === m.key) showPending(other);
}

function avatarColor(name) { let h = 0; for (const ch of s(name)) h = (h * 31 + ch.charCodeAt(0)) % 360; return `hsl(${h},45%,30%)`; }

