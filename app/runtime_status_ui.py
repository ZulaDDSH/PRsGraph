"""Interactive HTML/CSS/JS UI for the Example Repo Runtime Audit & FO4 Parity Matrix (/review/runtime)."""
from pathlib import Path

_MD_PATH = Path(__file__).resolve().parent / "frontend" / "scripts" / "markdown.js"


def _shared_markdown_js():
    src = _MD_PATH.read_text(encoding="utf-8")
    cut = src.find("// Findings")
    return src[:cut] if cut > 0 else src


def render_html(can_edit=True):
    html = r"""<!doctype html>
<html lang="en" data-theme="dark">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>Example Repo Runtime Audit</title>
<style>
  :root {
    --bg: #0f1012;
    --surface: #16171a;
    --surface-2: #1e2025;
    --surface-3: #262930;
    --line: #2a2d35;
    --line-strong: #3d424e;
    --ink: #e4dec8;
    --ink-bright: #f4f1e6;
    --muted: #a8adb8;
    --dim: #767c8a;
    --green: #2eb872;
    --green-bg: rgba(46, 184, 114, 0.14);
    --amber: #e6951d;
    --amber-bg: rgba(230, 149, 29, 0.15);
    --red: #e05252;
    --red-bg: rgba(224, 82, 82, 0.14);
    --blue: #5294eb;
    --blue-bg: rgba(82, 148, 235, 0.15);
    --sans: 'Inter', -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif;
    --mono: 'JetBrains Mono', ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  }
  *, *::before, *::after { box-sizing: border-box; }
  html, body { margin: 0; padding: 0; background: var(--bg); color: var(--ink); font-family: var(--sans); font-size: 15px; line-height: 1.55; }
  code { font-family: var(--mono); font-size: 0.84em; background: var(--surface-2); border: 1px solid var(--line); padding: 1px 5px; border-radius: 3px; color: var(--ink-bright); }
  a { color: var(--blue); text-decoration: none; }
  a:hover { text-decoration: underline; }

  .app { display: grid; grid-template-columns: 310px minmax(0, 1fr); min-height: 100vh; width: 100%; max-width: none; }
  .sidebar { position: sticky; top: 0; height: 100vh; background: var(--surface); border-right: 1px solid var(--line); display: flex; flex-direction: column; overflow: hidden; }
  .sidebar-head { padding: 14px 16px 12px; border-bottom: 1px solid var(--line); }
  .brand-row { display: flex; align-items: center; justify-content: space-between; gap: 8px; margin-bottom: 6px; }
  .brand-title { font-size: 0.88rem; font-weight: 800; letter-spacing: 0.04em; text-transform: uppercase; margin: 0; color: var(--ink-bright); }
  .back-link { font-size: 0.76rem; color: var(--muted); background: var(--surface-2); border: 1px solid var(--line); padding: 3px 8px; border-radius: 4px; }
  .back-link:hover { color: var(--ink-bright); border-color: var(--line-strong); text-decoration: none; }
  .meta-line { font-size: 0.74rem; color: var(--dim); font-family: var(--mono); margin-bottom: 10px; }
  .search-input { width: 100%; background: var(--bg); border: 1px solid var(--line); color: var(--ink); padding: 7px 10px; border-radius: 5px; font-size: 0.84rem; outline: none; }
  .search-input:focus { border-color: var(--blue); }
  .filter-row { display: flex; flex-wrap: wrap; gap: 5px; margin-top: 8px; }
  .f-pill { background: var(--surface-2); color: var(--muted); border: 1px solid var(--line); border-radius: 4px; padding: 3px 8px; font-size: 0.73rem; cursor: pointer; }
  .f-pill.active { background: var(--blue-bg); color: var(--blue); border-color: var(--blue); font-weight: 600; }
  .side-actions { display: flex; gap: 6px; margin-top: 9px; }

  .toc-nav { flex: 1; overflow-y: auto; padding: 10px 10px 20px; }
  .toc-group { margin-bottom: 14px; }
  .toc-group-label { font-size: 0.7rem; font-weight: 700; text-transform: uppercase; letter-spacing: 0.07em; color: var(--dim); padding: 4px 8px; }
  .toc-item { width: 100%; display: flex; align-items: center; justify-content: space-between; gap: 6px; padding: 7px 9px; border-radius: 5px; border: 1px solid transparent; background: transparent; color: var(--ink); font-size: 0.84rem; text-align: left; cursor: pointer; }
  .toc-item:hover { background: var(--surface-2); }
  .toc-item.active { background: var(--surface-3); border-color: var(--line-strong); color: var(--ink-bright); font-weight: 600; }
  .toc-item-name { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .toc-right { display: flex; align-items: center; gap: 6px; flex-shrink: 0; }

  .dot { width: 8px; height: 8px; border-radius: 50%; display: inline-block; flex-shrink: 0; }
  .dot.live { background: var(--green); }
  .dot.partial { background: var(--amber); }
  .dot.stub { background: var(--red); }
  .dot.info { background: var(--blue); }

  .owner-pill { font-size: 0.68rem; font-weight: 700; padding: 1px 6px; border-radius: 3px; border: 1px solid var(--line-strong); background: var(--surface-2); color: var(--ink); }
  .owner-pill.c0 { color: #8ad8b0; border-color: rgba(46,184,114,0.45); background: rgba(46,184,114,0.12); }
  .owner-pill.c1 { color: #8fbdf7; border-color: rgba(82,148,235,0.45); background: rgba(82,148,235,0.12); }
  .owner-pill.c2 { color: #f0b868; border-color: rgba(230,149,29,0.45); background: rgba(230,149,29,0.12); }
  .owner-pill.c3 { color: #d6b4fc; border-color: rgba(190,140,255,0.45); background: rgba(190,140,255,0.12); }
  .owner-pill.c4 { color: #7cd4e0; border-color: rgba(80,196,214,0.45); background: rgba(80,196,214,0.12); }
  .owner-pill.c5 { color: #f4a4b8; border-color: rgba(235,120,150,0.45); background: rgba(235,120,150,0.12); }
  .owner-pill.multi { color: var(--ink-bright); }
  .src-tag { font-family: var(--mono); font-size: 0.66rem; text-transform: uppercase; padding: 1px 5px; border-radius: 3px; border: 1px solid var(--line-strong); color: var(--muted); background: var(--surface-2); }

  .main { padding: 24px 30px 60px; width: 100%; max-width: none; min-width: 0; }
  .topbar { display: flex; align-items: center; justify-content: space-between; gap: 12px; margin-bottom: 18px; flex-wrap: wrap; }
  .btn { background: var(--surface-2); color: var(--ink); border: 1px solid var(--line-strong); border-radius: 5px; padding: 6px 12px; font-size: 0.82rem; font-weight: 600; cursor: pointer; }
  .btn:hover { background: var(--surface-3); color: var(--ink-bright); }
  .btn-primary { background: var(--blue-bg); color: var(--blue); border-color: var(--blue); }
  .btn-primary:hover { background: rgba(82,148,235,0.25); }
  .btn-danger { background: var(--red-bg); color: var(--red); border-color: rgba(224,82,82,0.5); }
  .btn-sm { padding: 3px 8px; font-size: 0.76rem; }

  .page-header { display: flex; align-items: flex-start; justify-content: space-between; gap: 16px; margin-bottom: 18px; border-bottom: 1px solid var(--line); padding-bottom: 16px; flex-wrap: wrap; }
  .page-header > div:first-child { flex: 1 1 380px; min-width: 0; }
  .eyebrow { font-size: 0.74rem; text-transform: uppercase; letter-spacing: 0.06em; color: var(--dim); font-family: var(--mono); margin-bottom: 4px; }
  .page-title { margin: 0 0 8px; font-size: 1.55rem; color: var(--ink-bright); }
  .page-summary { margin: 0; color: var(--muted); max-width: 96ch; }
  .header-right { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; flex-shrink: 0; }

  .bullet-list { margin: 0; padding-left: 18px; color: var(--ink); }
  .bullet-list li { margin-bottom: 10px; }
  .item-acts { display: inline-flex; gap: 4px; margin-left: 6px; vertical-align: middle; opacity: 0.72; }
  .bullet-list li:hover .item-acts { opacity: 1; }
  .mini-btn { background: var(--surface-2); color: var(--muted); border: 1px solid var(--line); border-radius: 3px; padding: 1px 5px; font-size: 0.68rem; font-family: var(--mono); cursor: pointer; }
  .mini-btn:hover { color: var(--ink-bright); border-color: var(--blue); }
  .mini-btn.del:hover { color: var(--red); border-color: var(--red); }
  .meta-chip { display: inline-flex; align-items: center; gap: 5px; background: var(--surface); border: 1px solid var(--line); border-radius: 5px; padding: 4px 10px; font-size: 0.8rem; color: var(--muted); font-family: var(--mono); }
  .chip-x { background: none; border: none; color: var(--dim); cursor: pointer; padding: 0 2px; font-size: 0.82rem; line-height: 1; }
  .chip-x:hover { color: var(--red); }
  .ed { cursor: pointer; border-radius: 4px; transition: background 0.12s; }
  .ed:hover { background: rgba(82,148,235,0.12); outline: 1px dashed rgba(82,148,235,0.5); }
  .toc-group-head { display: flex; align-items: center; justify-content: space-between; padding: 4px 8px; }
  .toc-group-head .toc-group-label { padding: 0; }

  .badge { display: inline-flex; align-items: center; gap: 6px; font-size: 0.76rem; font-weight: 700; padding: 4px 10px; border-radius: 4px; border: 1px solid transparent; white-space: nowrap; }
  .badge.live { background: var(--green-bg); color: var(--green); border-color: rgba(46,184,114,0.35); }
  .badge.partial { background: var(--amber-bg); color: var(--amber); border-color: rgba(230,149,29,0.35); }
  .badge.stub { background: var(--red-bg); color: var(--red); border-color: rgba(224,82,82,0.35); }
  .badge.info { background: var(--blue-bg); color: var(--blue); border-color: rgba(82,148,235,0.35); }

  .progress-strip { display: grid; grid-template-columns: repeat(auto-fit, minmax(300px, 1fr)); gap: 14px; margin-bottom: 20px; }
  .prog-block { background: var(--surface); border: 1px solid var(--line); border-radius: 8px; padding: 14px 16px; cursor: pointer; }
  .prog-block:hover { border-color: var(--line-strong); }
  .prog-head { display: flex; justify-content: space-between; align-items: baseline; gap: 10px; margin-bottom: 8px; }
  .prog-label { font-size: 0.84rem; font-weight: 700; color: var(--ink-bright); }
  .prog-pct { font-size: 0.8rem; font-family: var(--mono); color: var(--muted); }
  .pill-track { display: flex; height: 10px; border-radius: 5px; overflow: hidden; background: var(--surface-3); margin-bottom: 8px; }
  .pill-seg.live { background: var(--green); }
  .pill-seg.partial { background: var(--amber); }
  .pill-seg.missing { background: var(--red); }
  .prog-legend { display: flex; gap: 14px; font-size: 0.78rem; color: var(--muted); flex-wrap: wrap; }

  .kpi-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(190px, 1fr)); gap: 12px; margin-bottom: 20px; }
  .kpi-card { background: var(--surface); border: 1px solid var(--line); border-radius: 8px; padding: 14px 16px; }
  .kpi-label { font-size: 0.75rem; text-transform: uppercase; letter-spacing: 0.05em; color: var(--dim); font-weight: 700; }
  .kpi-value { font-size: 1.55rem; font-weight: 800; color: var(--ink-bright); margin: 4px 0 2px; font-family: var(--mono); }
  .kpi-sub { font-size: 0.78rem; color: var(--muted); }

  .panel { background: var(--surface); border: 1px solid var(--line); border-radius: 8px; padding: 16px 18px; margin-bottom: 16px; }
  .panel.accent-live { border-top: 3px solid var(--green); }
  .panel.accent-partial { border-top: 3px solid var(--amber); }
  .panel.accent-gap { border-top: 3px solid var(--red); }
  .panel.accent-info { border-top: 3px solid var(--blue); }
  .panel-head { display: flex; align-items: center; justify-content: space-between; gap: 10px; margin-bottom: 10px; flex-wrap: wrap; }
  .panel-title { margin: 0 0 10px; font-size: 0.94rem; font-weight: 700; color: var(--ink-bright); display: flex; align-items: center; gap: 8px; }
  .panel-head .panel-title { margin-bottom: 0; }

  .cols-3 { display: grid; grid-template-columns: repeat(auto-fit, minmax(290px, 1fr)); gap: 14px; margin-bottom: 16px; }
  .meta-strip { display: flex; flex-wrap: wrap; gap: 8px; margin-bottom: 16px; align-items: center; }
  .meta-chip strong { color: var(--ink-bright); font-family: var(--sans); }

  .active-banner { background: rgba(82,148,235,0.08); border: 1px solid rgba(82,148,235,0.35); border-radius: 8px; padding: 12px 16px; margin-bottom: 16px; }
  .active-banner-title { font-size: 0.78rem; text-transform: uppercase; letter-spacing: 0.06em; color: var(--blue); font-weight: 700; margin-bottom: 6px; }
  .active-row { display: flex; align-items: baseline; gap: 8px; margin-bottom: 4px; font-size: 0.86rem; }

  .table-wrap { overflow-x: auto; border: 1px solid var(--line); border-radius: 8px; background: var(--surface); margin-bottom: 16px; }
  table { width: 100%; border-collapse: collapse; font-size: 0.86rem; }
  th { text-align: left; padding: 10px 12px; background: var(--surface-2); color: var(--muted); font-size: 0.75rem; text-transform: uppercase; letter-spacing: 0.05em; border-bottom: 1px solid var(--line); }
  td { padding: 10px 12px; border-bottom: 1px solid var(--line); vertical-align: top; }
  tr:last-child td { border-bottom: none; }
  tr.click-row { cursor: pointer; }
  tr.click-row:hover td { background: var(--surface-2); }

  .tab-bar { display: flex; flex-wrap: wrap; gap: 6px; margin-bottom: 10px; }
  .tab-btn { background: var(--surface-2); color: var(--muted); border: 1px solid var(--line); border-radius: 5px; padding: 5px 10px; font-size: 0.8rem; cursor: pointer; }
  .tab-btn:hover { color: var(--ink-bright); border-color: var(--line-strong); }
  .tab-btn.active { background: var(--blue-bg); color: var(--blue); border-color: var(--blue); font-weight: 700; }

  .prio-pill { font-family: var(--mono); font-size: 0.74rem; font-weight: 700; padding: 2px 6px; border-radius: 3px; }
  .prio-pill.P0 { background: var(--red-bg); color: var(--red); }
  .prio-pill.P1 { background: var(--amber-bg); color: var(--amber); }
  .prio-pill.P2 { background: var(--surface-3); color: var(--muted); }

  /* Code Proof Cards */
  .proof-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(300px, 1fr)); gap: 10px; margin-top: 10px; }
  .proof-card { background: var(--surface-2); border: 1px solid var(--line); border-radius: 6px; padding: 10px 12px; font-size: 0.82rem; }
  .proof-card.ok { border-left: 3px solid var(--green); }
  .proof-card.miss { border-left: 3px solid var(--amber); }
  .proof-top { display: flex; justify-content: space-between; align-items: center; gap: 8px; margin-bottom: 4px; }
  .proof-sym { font-family: var(--mono); font-weight: 700; color: var(--ink-bright); }
  .proof-loc { font-family: var(--mono); font-size: 0.76rem; color: var(--muted); word-break: break-all; }
  .proof-meta { font-size: 0.75rem; color: var(--dim); margin-top: 4px; display: flex; gap: 10px; flex-wrap: wrap; align-items: center; }

  .proof-expand td { background: #12141a; padding: 12px 16px; }
  .page-nav { display: flex; justify-content: space-between; gap: 12px; margin-top: 20px; }
  .nav-btn { background: var(--surface); border: 1px solid var(--line); color: var(--ink); border-radius: 6px; padding: 10px 14px; cursor: pointer; text-align: left; }
  .nav-btn span { display: block; font-size: 0.72rem; color: var(--dim); text-transform: uppercase; }
  .nav-btn:hover { border-color: var(--line-strong); background: var(--surface-2); }

  /* Modal */
  .modal-back { position: fixed; inset: 0; background: rgba(0,0,0,0.72); display: none; align-items: center; justify-content: center; z-index: 1000; padding: 20px; }
  .modal-back.open { display: flex; }
  .modal { background: var(--surface); border: 1px solid var(--line-strong); border-radius: 10px; width: min(820px, 100%); max-height: 90vh; overflow-y: auto; padding: 20px 22px; }
  .modal h3 { margin: 0 0 14px; color: var(--ink-bright); font-size: 1.1rem; }
  .form-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 12px; }
  .form-row { display: flex; flex-direction: column; gap: 4px; margin-bottom: 10px; }
  .form-row.full { grid-column: 1 / -1; }
  .form-row label { font-size: 0.76rem; font-weight: 700; color: var(--muted); text-transform: uppercase; letter-spacing: 0.04em; }
  .form-row input, .form-row select, .form-row textarea { background: var(--bg); color: var(--ink-bright); border: 1px solid var(--line-strong); border-radius: 5px; padding: 7px 10px; font-family: var(--sans); font-size: 0.86rem; }
  .form-row textarea { font-family: var(--mono); font-size: 0.8rem; min-height: 82px; resize: vertical; }
  .modal-actions { display: flex; justify-content: flex-end; gap: 8px; margin-top: 14px; padding-top: 12px; border-top: 1px solid var(--line); }

  .toast { position: fixed; bottom: 18px; right: 18px; background: var(--surface-3); color: var(--ink-bright); border: 1px solid var(--blue); border-radius: 6px; padding: 10px 14px; font-size: 0.84rem; z-index: 1100; display: none; }
  .toast.show { display: block; }
  @media (max-width: 900px) { .app { grid-template-columns: 1fr; } .sidebar { position: static; height: auto; } .form-grid { grid-template-columns: 1fr; } }
</style>
</head>
<body>
<div class="app">
  <aside class="sidebar">
    <div class="sidebar-head">
      <div class="brand-row">
        <h1 class="brand-title">Runtime Audit</h1>
        <a class="back-link" href="/review/">Back to PR Review</a>
      </div>
      <div class="meta-line" id="sidebarMeta">Loading...</div>
      <input id="searchInput" class="search-input" type="search" placeholder="Filter subsystems, symbols, paths..." />
      <div class="filter-row" id="filterRow">
        <button class="f-pill active" data-filter="all" type="button">All</button>
        <button class="f-pill" data-filter="live" type="button">Live</button>
        <button class="f-pill" data-filter="partial" type="button">Partial</button>
        <button class="f-pill" data-filter="stub" type="button">Stub</button>
        <button class="f-pill" data-filter="active" type="button">Active</button>
      </div>
      <div class="side-actions" id="sideActions">
        <button class="btn btn-primary btn-sm" id="syncLiveBtn" type="button" title="Sync merged PRs and verify all rows against live CodeGraphs">Sync Live</button>
        <button class="btn btn-primary btn-sm" id="addSubBtn" type="button">+ Sub</button>
        <button class="btn btn-sm" id="addGrpBtn" type="button">+ Group</button>
        <button class="btn btn-sm" id="editMetaBtn" type="button">Meta</button>
        <button class="btn btn-sm" id="changelogBtn" type="button">Edits</button>
      </div>
    </div>
    <nav class="toc-nav" id="tocNav"></nav>
  </aside>
  <main class="main">
    <div id="pageRoot">Loading runtime audit...</div>
  </main>
</div>

<div class="modal-back" id="modalBack">
  <div class="modal" id="modalBox"></div>
</div>
<div class="toast" id="toast"></div>

<script>
const CAN_EDIT = __CAN_EDIT__;

function el(tag, attrs, ...children) {
  const n = document.createElement(tag);
  if (attrs) {
    for (const [k, v] of Object.entries(attrs)) {
      if (v == null) continue;
      if (k === 'text') n.textContent = String(v);
      else if (k === 'class') n.className = String(v);
      else n.setAttribute(k, String(v));
    }
  }
  for (const c of children) { if (c != null) n.append(c); }
  return n;
}
function safeUrl(u) {
  try {
    const parsed = new URL(String(u), window.location.origin);
    return (parsed.protocol === 'https:' || parsed.protocol === 'http:') ? parsed.href : '';
  } catch (_) { return ''; }
}
__SHARED_MARKDOWN_JS__

let STATE = null;
let currentPageId = 'overview';
let activeFilter = 'all';
let searchTerm = '';
let parityQuick = 'domain';
let parityDomain = '';
let stepFilter = 'all';
let proofCache = {};
let expandedParityProof = {};

function esc(s) {
  return String(s == null ? '' : s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;');
}

function mdHtml(mdText) {
  const meta = (STATE && STATE.meta) || {};
  const engRepo = meta.engine_repo || 'example-org/example-repo';
  const radRepo = meta.radicle_repo || 'example-org/example-tools';
  const raw = String(mdText == null ? '' : mdText);
  const withPrLinks = raw.replace(/\bPR\s*#(\d+)\b/g, (m, num) => {
    const n = parseInt(num, 10);
    const repo = n < 2200 ? radRepo : engRepo;
    return `[${m}](https://github.com/${repo}/pull/${n})`;
  });
  const wrap = document.createElement('span');
  inline(withPrLinks, wrap);
  return wrap.innerHTML;
}

function showToast(msg) {
  const el = document.getElementById('toast');
  el.textContent = msg;
  el.classList.add('show');
  clearTimeout(el._t);
  el._t = setTimeout(() => el.classList.remove('show'), 2800);
}

async function apiGet(url) {
  const r = await fetch(url, { credentials: 'same-origin' });
  const data = await r.json();
  if (!r.ok) throw new Error(data.error || `HTTP ${r.status}`);
  return data;
}

async function apiPost(payload) {
  const r = await fetch('/review/api/runtime', {
    method: 'POST',
    credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'pr-review' },
    body: JSON.stringify(payload)
  });
  const data = await r.json();
  if (!r.ok) throw new Error(data.error || `HTTP ${r.status}`);
  STATE = data;
  proofCache = {};
  renderAll();
  return data;
}

function getSubsystems() {
  return (STATE.pages || []).filter(p => p.id !== 'overview' && p.id !== 'parity' && !(p.steps || []).length);
}

function getSummaryProgressPages() {
  return (STATE.pages || []).filter(p => (p.steps || []).length > 0 || (p.group === 'Summary' && p.id !== 'overview' && p.id !== 'parity'));
}

function computePageProgress(page) {
  const steps = page.steps || [];
  if (steps.length) {
    const total = steps.length;
    const live = steps.filter(s => s.status === 'live').length;
    const partial = steps.filter(s => s.status === 'partial').length;
    const missing = steps.filter(s => s.status === 'stub').length;
    const active = steps.filter(s => s.who).length;
    const pct = Math.round(steps.reduce((a, s) => a + Math.max(0, Math.min(100, Number(s.pct) || 0)), 0) / total);
    return { unit: 'Steps', total, live, partial, missing, active, pct, hasSteps: true };
  }
  const live = (page.live || []).length;
  const partial = (page.partial || []).length;
  const missing = (page.gaps || []).length;
  const total = live + partial + missing;
  const active = getWorkItems(page.id).length;
  const pct = total ? Math.round(((live + partial * 0.5) / total) * 100) : 0;
  return { unit: 'Items', total, live, partial, missing, active, pct, hasSteps: false };
}

function badgeColorClass(name) {
  let h = 0;
  const s = String(name || '');
  for (let i = 0; i < s.length; i++) h = ((h << 5) - h + s.charCodeAt(i)) | 0;
  return 'c' + (Math.abs(h) % 6);
}

function getWorkItems(pageId) {
  const map = (STATE && (STATE.live_active_work || STATE.active_work)) || {};
  return map[pageId] || [];
}

function getOwnerBadge(pageId) {
  const items = getWorkItems(pageId);
  if (!items.length) return null;
  const names = [...new Set(items.map(i => i.who).filter(Boolean))];
  if (names.length > 1) return { label: `${names.length} active`, cls: 'multi' };
  const who = names[0] || 'active';
  return { label: who, cls: badgeColorClass(who) };
}

function matchesSearch(page) {
  if (page.id === 'overview' || page.id === 'parity') return true;
  if (activeFilter === 'active' && !getWorkItems(page.id).length) return false;
  if (activeFilter !== 'all' && activeFilter !== 'active' && page.status !== activeFilter) return false;
  if (!searchTerm) return true;
  const hay = [
    page.title, page.shortTitle, page.group, page.summary,
    ...(page.paths || []), ...(page.symbols || []), ...(page.live || []), ...(page.partial || []), ...(page.gaps || []),
    ...(getWorkItems(page.id).map(w => `${w.who} ${w.what}`))
  ].join(' ').toLowerCase();
  return hay.includes(searchTerm);
}

function renderSidebar() {
  const meta = STATE.meta || {};
  document.getElementById('sidebarMeta').textContent = `Engine ${meta.engine_pr || meta.engine_ref || ''} | Radicle ${meta.radicle_pr || meta.radicle_abi || ''}`;
  document.getElementById('sideActions').style.display = CAN_EDIT ? 'flex' : 'none';
  const nav = document.getElementById('tocNav');
  let html = '';
  for (const group of (STATE.groups || [])) {
    const items = (STATE.pages || []).filter(p => p.group === group && matchesSearch(p));
    if (!items.length && !CAN_EDIT) continue;
    const grpActs = (CAN_EDIT && group !== 'Summary') ? `<span style="display:inline-flex;gap:3px;"><button class="mini-btn" data-rengrp="${esc(group)}" title="Rename group" type="button">Edit</button><button class="mini-btn del" data-delgrp="${esc(group)}" title="Delete group" type="button">x</button></span>` : '';
    html += `<div class="toc-group"><div class="toc-group-head"><div class="toc-group-label">${esc(group)}</div>${grpActs}</div>`;
    for (const p of items) {
      const active = p.id === currentPageId ? ' active' : '';
      const owner = getOwnerBadge(p.id);
      const pill = owner ? `<span class="owner-pill ${esc(owner.cls)}">${esc(owner.label)}</span>` : '';
      html += `<button class="toc-item${active}" data-page="${esc(p.id)}" type="button">
        <span class="toc-item-name">${esc(p.shortTitle || p.title)}</span>
        <span class="toc-right">${pill}<span class="dot ${esc(p.status || 'info')}"></span></span>
      </button>`;
    }
    html += '</div>';
  }
  nav.innerHTML = html;
  nav.querySelectorAll('.toc-item').forEach(btn => {
    btn.addEventListener('click', () => navigate(btn.dataset.page));
  });
  nav.querySelectorAll('[data-rengrp]').forEach(btn => btn.addEventListener('click', async e => {
    e.stopPropagation();
    const oldName = btn.dataset.rengrp;
    const next = prompt('Rename sidebar group:', oldName);
    if (!next || !next.trim() || next.trim() === oldName) return;
    try { await apiPost({ action: 'manage_group', op: 'rename', name: oldName, new_name: next.trim() }); showToast('Group renamed'); } catch (err) { showToast(err.message); }
  }));
  nav.querySelectorAll('[data-delgrp]').forEach(btn => btn.addEventListener('click', async e => {
    e.stopPropagation();
    const name = btn.dataset.delgrp;
    if (!confirm(`Delete group "${name}"? Any subsystems inside will move to another group.`)) return;
    try { await apiPost({ action: 'manage_group', op: 'delete', name }); showToast('Group deleted'); } catch (err) { showToast(err.message); }
  }));
}

function statusBadgeHtml(label) {
  const l = String(label || '').toLowerCase();
  if (l === 'full' || l === 'working live') return `<span class="badge live">${esc(label)}</span>`;
  if (l === 'partial') return `<span class="badge partial">${esc(label)}</span>`;
  if (l === 'missing') return `<span class="badge stub">${esc(label)}</span>`;
  return `<span class="badge info">${esc(label)}</span>`;
}

function renderProgressBarHtml() {
  const allRows = (STATE.parity_domains || []).flatMap(d => d.rows || []);
  const total = allRows.length || 1;
  const engLive = allRows.filter(r => r.engine === 'Working Live').length;
  const engPartial = allRows.filter(r => r.engine === 'Partial').length;
  const engMissing = allRows.filter(r => r.engine === 'Missing').length;
  const engScore = Math.round(((engLive + engPartial * 0.5) / total) * 100);

  const radRows = allRows.filter(r => r.radicle !== 'N/A');
  const radTotal = radRows.length || 1;
  const radFull = radRows.filter(r => r.radicle === 'Full').length;
  const radPartial = radRows.filter(r => r.radicle === 'Partial').length;
  const radMissing = radRows.filter(r => r.radicle === 'Missing').length;
  const radScore = Math.round(((radFull + radPartial * 0.5) / radTotal) * 100);

  const demoBlocks = getSummaryProgressPages().map(p => {
    const s = computePageProgress(p);
    const denom = s.total || 1;
    return `
      <div class="prog-block" data-nav="${esc(p.id)}" title="Click to open ${esc(p.shortTitle || p.title)}">
        <div class="prog-head">
          <span class="prog-label">${esc(p.shortTitle || p.title)} (${s.total} ${s.unit})</span>
          <span class="prog-pct">${s.pct}% done (${Math.round((s.live / denom) * 100)}% working)</span>
        </div>
        <div class="pill-track">
          <div class="pill-seg live" style="width:${((s.live / denom) * 100).toFixed(1)}%"></div>
          <div class="pill-seg partial" style="width:${((s.partial / denom) * 100).toFixed(1)}%"></div>
          <div class="pill-seg missing" style="width:${((s.missing / denom) * 100).toFixed(1)}%"></div>
        </div>
        <div class="prog-legend">
          <span><i class="dot live"></i> ${s.live} Working</span>
          <span><i class="dot partial"></i> ${s.partial} Partial</span>
          <span><i class="dot stub"></i> ${s.missing} Missing</span>
        </div>
      </div>`;
  }).join('');

  return `
    <div class="progress-strip">
      <div class="prog-block" data-progjump="engonly" title="Click to inspect example-repo gaps">
        <div class="prog-head">
          <span class="prog-label">example-repo Overall Progress (${allRows.length} FO4 Features)</span>
          <span class="prog-pct">${engScore}% overall (${Math.round((engLive/total)*100)}% live)</span>
        </div>
        <div class="pill-track">
          <div class="pill-seg live" style="width:${((engLive/total)*100).toFixed(1)}%"></div>
          <div class="pill-seg partial" style="width:${((engPartial/total)*100).toFixed(1)}%"></div>
          <div class="pill-seg missing" style="width:${((engMissing/total)*100).toFixed(1)}%"></div>
        </div>
        <div class="prog-legend">
          <span><i class="dot live"></i> ${engLive} Working Live</span>
          <span><i class="dot partial"></i> ${engPartial} Partial</span>
          <span><i class="dot stub"></i> ${engMissing} Missing</span>
        </div>
      </div>
      <div class="prog-block" data-progjump="radonly" title="Click to inspect Radicle gaps">
        <div class="prog-head">
          <span class="prog-label">Radicle Format Parity (${radRows.length} Applicable)</span>
          <span class="prog-pct">${radScore}% overall (${Math.round((radFull/radTotal)*100)}% full)</span>
        </div>
        <div class="pill-track">
          <div class="pill-seg live" style="width:${((radFull/radTotal)*100).toFixed(1)}%"></div>
          <div class="pill-seg partial" style="width:${((radPartial/radTotal)*100).toFixed(1)}%"></div>
          <div class="pill-seg missing" style="width:${((radMissing/radTotal)*100).toFixed(1)}%"></div>
        </div>
        <div class="prog-legend">
          <span><i class="dot live"></i> ${radFull} Full</span>
          <span><i class="dot partial"></i> ${radPartial} Partial</span>
          <span><i class="dot stub"></i> ${radMissing} Missing</span>
        </div>
      </div>
      ${demoBlocks}
    </div>`;
}

function renderOverview() {
  const subs = getSubsystems();
  const liveCount = subs.filter(p => p.status === 'live').length;
  const partialCount = subs.filter(p => p.status === 'partial').length;
  const stubCount = subs.filter(p => p.status === 'stub').length;
  const activeCount = subs.filter(p => getWorkItems(p.id).length > 0).length;
  const meta = STATE.meta || {};
  const graphs = STATE.graphs_available || {};

  const rows = subs.map(p => {
    const owner = getOwnerBadge(p.id);
    const pill = owner ? `<span class="owner-pill ${esc(owner.cls)}">${esc(owner.label)}</span>` : '<span style="color:var(--dim);">Idle</span>';
    const refCount = (p.code_refs || []).length + (p.symbols || []).length;
    return `<tr class="click-row" data-nav="${esc(p.id)}">
      <td><strong>${esc(p.title)}</strong><div style="font-size:0.75rem;color:var(--dim);">${esc(p.group)}</div></td>
      <td><span class="badge ${esc(p.status)}">${esc(p.statusLabel)}</span></td>
      <td>${pill}</td>
      <td style="font-family:var(--mono);font-size:0.78rem;color:var(--muted);">${refCount} symbols/refs</td>
      <td style="color:var(--muted);">${esc(p.summary)}</td>
    </tr>`;
  }).join('');

  const ovPage = (STATE.pages || []).find(p => p.id === 'overview') || {};
  const edCls = CAN_EDIT ? ' ed' : '';
  return `
    <div class="page-header">
      <div>
        <div class="eyebrow${edCls}"${CAN_EDIT ? ' data-editmeta="1" title="Click to edit repo/commit metadata"' : ''}>${esc(meta.engine_repo)} (${esc(meta.engine_pr || meta.engine_ref)}) | ${esc(meta.radicle_repo)} (${esc(meta.radicle_pr || meta.radicle_ref)})</div>
        <h2 class="page-title${edCls}"${CAN_EDIT ? ' data-editmeta-title="1" title="Click to edit title"' : ''}>${esc(meta.title || 'Example Repo Runtime Audit')} (${subs.length} Subsystems)</h2>
        <p class="page-summary${edCls}"${CAN_EDIT ? ' data-edit-field="overview:summary" title="Click to edit overview summary"' : ''}>${mdHtml(ovPage.summary || 'Live editable audit backed by server storage and wired to MCP agents + live CodeGraph verification.')}</p>
      </div>
      <div class="header-right">
        <span class="badge ${graphs.engine && graphs.engine.indexed ? 'live' : 'partial'}">Engine CodeGraph: ${graphs.engine && graphs.engine.indexed ? 'Indexed' : 'Not Indexed'}</span>
        <span class="badge ${graphs.radicle && graphs.radicle.indexed ? 'live' : 'partial'}">Radicle CodeGraph: ${graphs.radicle && graphs.radicle.indexed ? 'Indexed' : 'Not Indexed'}</span>
      </div>
    </div>
    ${renderProgressBarHtml()}
    <div class="kpi-grid">
      <div class="kpi-card"><div class="kpi-label">Working Live</div><div class="kpi-value" style="color:var(--green);">${liveCount}</div><div class="kpi-sub">End-to-end live subsystems</div></div>
      <div class="kpi-card"><div class="kpi-label">Partial / Half-Wired</div><div class="kpi-value" style="color:var(--amber);">${partialCount}</div><div class="kpi-sub">Foundation live, wiring left</div></div>
      <div class="kpi-card"><div class="kpi-label">Missing / Stub</div><div class="kpi-value" style="color:var(--red);">${stubCount}</div><div class="kpi-sub">Not wired end-to-end yet</div></div>
      <div class="kpi-card"><div class="kpi-label">Active Right Now</div><div class="kpi-value" style="color:var(--blue);">${activeCount}</div><div class="kpi-sub">Subsystems with live workers</div></div>
    </div>
    <div class="table-wrap">
      <table>
        <thead><tr><th style="width:24%;">Subsystem</th><th style="width:14%;">Status</th><th style="width:10%;">Active</th><th style="width:13%;">Code Proof</th><th>Summary</th></tr></thead>
        <tbody>${rows}</tbody>
      </table>
    </div>`;
}

function renderProofBlock(proof, targetType, targetId) {
  if (!proof) return '<div style="color:var(--dim);font-size:0.84rem;">Checking live CodeGraph...</div>';
  const summaryBadge = `<span class="badge ${proof.verified_count > 0 ? 'live' : 'partial'}">${proof.verified_count} / ${proof.total_checked} verified in live CodeGraph</span>`;
  const pathCards = (proof.paths || []).map(p => `
    <div class="proof-card ${p.found ? 'ok' : 'miss'}">
      <div class="proof-top">
        <span class="proof-sym">${esc(p.path)}</span>
        <span class="badge ${p.found ? 'live' : 'partial'}">${p.found ? `${p.file_count} files` : 'Not indexed'}</span>
      </div>
      <div class="proof-meta">
        <a href="${esc(p.github_url)}" target="_blank" rel="noopener">View on GitHub</a>
        <a href="/review/#codegraphs" target="_blank" rel="noopener">Open CodeGraph</a>
      </div>
    </div>`).join('');

  const symCards = (proof.symbols || []).map(s => `
    <div class="proof-card ${s.found ? 'ok' : 'miss'}">
      <div class="proof-top">
        <span class="proof-sym">${esc(s.symbol)}</span>
        <span class="badge ${s.found ? 'live' : 'partial'}">${s.found ? `${esc(s.kind || 'symbol')} · ${s.callers} callers` : (s.no_graph ? 'No graph' : 'Not found')}</span>
      </div>
      ${s.found ? `<div class="proof-loc">${esc(s.file)}:${s.line || 1}</div>` : `<div class="proof-loc">Not found in latest indexed ${esc(s.repo)} graph</div>`}
      <div class="proof-meta">
        ${s.github_url ? `<a href="${esc(s.github_url)}" target="_blank" rel="noopener">Jump to source (${esc(String(s.sha || 'main').slice(0,8))})</a>` : ''}
        <a href="/review/#codegraphs" target="_blank" rel="noopener">CodeGraph</a>
        ${CAN_EDIT && targetType === 'subsystem' ? `<button class="mini-btn del" data-delsym="${esc(s.symbol)}" type="button">Remove</button>` : ''}
      </div>
    </div>`).join('');

  const refCards = (proof.code_refs || []).map((r, idx) => `
    <div class="proof-card ${r.found ? 'ok' : 'miss'}">
      <div class="proof-top">
        <span class="proof-sym">${esc(r.symbol || r.path)}</span>
        <span class="badge ${r.found ? 'live' : 'partial'}">${r.found ? 'Verified Proof' : 'Unverified Ref'}</span>
      </div>
      ${r.claim ? `<div style="margin:3px 0;color:var(--ink);">${esc(r.claim)}</div>` : ''}
      <div class="proof-loc">${esc(r.repo)} · ${esc(r.resolved_path || r.path)}${r.resolved_line ? ':' + r.resolved_line : ''}</div>
      ${r.note ? `<div style="font-size:0.78rem;color:var(--muted);margin-top:3px;">${esc(r.note)}</div>` : ''}
      <div class="proof-meta">
        ${r.github_url ? `<a href="${esc(r.github_url)}" target="_blank" rel="noopener">View exact code</a>` : ''}
        ${CAN_EDIT ? `<button class="btn btn-sm btn-danger" data-delref="${idx}" data-rtype="${esc(targetType)}" data-rid="${esc(targetId)}" type="button">Remove</button>` : ''}
      </div>
    </div>`).join('');

  return `
    <div class="panel-head">
      <div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap;">
        <strong style="color:var(--ink-bright);">Code Proof &amp; CodeGraph Verification</strong>
        ${summaryBadge}
      </div>
      <div style="display:flex;gap:6px;flex-wrap:wrap;">
        ${CAN_EDIT && targetType === 'subsystem' ? `<button class="btn btn-sm" data-addsym="${esc(targetId)}" type="button">+ Symbol</button>` : ''}
        ${CAN_EDIT ? `<button class="btn btn-sm btn-primary" data-addref-type="${esc(targetType)}" data-addref-id="${esc(targetId)}" type="button">+ Add Code Proof</button>` : ''}
        <button class="btn btn-sm" data-reverify-type="${esc(targetType)}" data-reverify-id="${esc(targetId)}" type="button">Re-verify</button>
      </div>
    </div>
    ${refCards ? `<div style="font-size:0.76rem;color:var(--dim);text-transform:uppercase;margin-top:8px;">Explicit Claim Proofs</div><div class="proof-grid">${refCards}</div>` : ''}
    ${pathCards ? `<div style="font-size:0.76rem;color:var(--dim);text-transform:uppercase;margin-top:10px;">Claimed Directories / Files</div><div class="proof-grid">${pathCards}</div>` : ''}
    ${symCards ? `<div style="font-size:0.76rem;color:var(--dim);text-transform:uppercase;margin-top:10px;">Claimed Classes &amp; Symbols</div><div class="proof-grid">${symCards}</div>` : ''}
    ${(!refCards && !pathCards && !symCards) ? '<div style="color:var(--dim);font-size:0.84rem;margin-top:6px;">No paths, symbols, or explicit code proofs listed yet. Click "+ Add Code Proof" to attach exact file:line evidence.</div>' : ''}
  `;
}

function renderSubsystemPage(page) {
  const subs = STATE.pages || [];
  const idx = subs.findIndex(p => p.id === page.id);
  const prev = idx > 0 ? subs[idx - 1] : null;
  const next = idx < subs.length - 1 ? subs[idx + 1] : null;
  const work = getWorkItems(page.id);
  const proof = proofCache['sub:' + page.id] || null;
  const engRepo = (STATE.meta && STATE.meta.engine_repo) || 'example-org/example-repo';
  const engRef = (STATE.meta && STATE.meta.engine_ref) || 'main';

  const pathsHtml = (page.paths || []).map((p, i) => `
    <span class="meta-chip">
      <a href="https://github.com/${esc(engRepo)}/tree/${esc(engRef)}/${esc(p)}" target="_blank" rel="noopener"><strong>Dir:</strong> ${esc(p)}</a>
      ${CAN_EDIT ? `<button class="chip-x" data-delpath="${i}" title="Remove directory" type="button">x</button>` : ''}
    </span>`).join('');
  const activeHtml = work.length ? `
    <div class="active-banner">
      <div class="active-banner-title">Live Active Work (Synced from Open PRs &amp; Tasks)</div>
      ${work.map(w => {
        const src = w.source === 'pr' ? 'Live PR' : (w.source === 'task' ? 'Live Task' : 'Pinned');
        const body = w.url ? `<a href="${esc(w.url)}" target="_blank" rel="noopener">${esc(w.what)}</a>` : mdHtml(w.what);
        return `<div class="active-row"><span class="src-tag">${src}</span><span class="owner-pill ${badgeColorClass(w.who)}">${esc(w.who)}</span><span>${body}</span></div>`;
      }).join('')}
    </div>` : '';

  const renderListItems = (key) => {
    const arr = page[key] || [];
    if (!arr.length) return '<li style="color:var(--dim);">None listed</li>';
    return arr.map((x, i) => {
      const moves = [];
      if (key !== 'live') moves.push(`<button class="mini-btn" data-move="${key}:${i}:live" title="Move to Working Live" type="button">-&gt; Live</button>`);
      if (key !== 'partial') moves.push(`<button class="mini-btn" data-move="${key}:${i}:partial" title="Move to Partial" type="button">-&gt; Partial</button>`);
      if (key !== 'gaps') moves.push(`<button class="mini-btn" data-move="${key}:${i}:gaps" title="Move to Gaps" type="button">-&gt; Gap</button>`);
      const acts = CAN_EDIT ? `<span class="item-acts"><button class="mini-btn" data-edititem="${key}:${i}" type="button">Edit</button>${moves.join('')}<button class="mini-btn del" data-delitem="${key}:${i}" title="Delete item" type="button">x</button></span>` : '';
      return `<li>${mdHtml(x)}${acts}</li>`;
    }).join('');
  };

  const tableHtml = page.table ? `
    <div class="panel accent-info">
      <div class="panel-head">
        <h3 class="panel-title">${esc(page.table.title)}</h3>
        ${CAN_EDIT ? `<div style="display:flex;gap:6px;"><button class="btn btn-sm" id="addTblRowBtn" type="button">+ Row</button><button class="btn btn-sm" id="editTableBtn" type="button">Edit Table</button><button class="btn btn-sm btn-danger" id="delTableBtn" type="button">Remove Table</button></div>` : ''}
      </div>
      <div class="table-wrap" style="border:none;margin:0;">
        <table>
          <thead><tr>${(page.table.headers || []).map(h => `<th>${esc(h)}</th>`).join('')}${CAN_EDIT ? '<th style="width:40px;"></th>' : ''}</tr></thead>
          <tbody>${(page.table.rows || []).map((r, ri) => `<tr>${r.map(c => `<td>${mdHtml(c)}</td>`).join('')}${CAN_EDIT ? `<td><button class="mini-btn del" data-deltblrow="${ri}" title="Delete row" type="button">x</button></td>` : ''}</tr>`).join('')}</tbody>
        </table>
      </div>
    </div>` : '';

  const steps = page.steps || [];
  const stepPct = s => Math.max(0, Math.min(100, Number(s.pct) || 0));
  const stepLabel = { live: 'Working', partial: 'Partial', stub: 'Missing' };
  const isSummaryProgress = steps.length > 0 || (page.group === 'Summary' && page.id !== 'overview' && page.id !== 'parity');
  const prog = isSummaryProgress ? computePageProgress(page) : null;
  const progDenom = prog ? (prog.total || 1) : 1;
  let visibleSteps = steps;
  if (steps.length) {
    if (stepFilter === 'live' || stepFilter === 'partial' || stepFilter === 'stub') visibleSteps = steps.filter(s => s.status === stepFilter);
    else if (stepFilter === 'active') visibleSteps = steps.filter(s => s.who);
    if (searchTerm) visibleSteps = visibleSteps.filter(s => `${s.name} ${s.who || ''} ${s.done || ''} ${s.left || ''}`.toLowerCase().includes(searchTerm));
  }
  const stepsOverviewHtml = isSummaryProgress ? `
    <div class="kpi-grid">
      <div class="kpi-card"><div class="kpi-label">Working</div><div class="kpi-value" style="color:var(--green);">${prog.live} / ${prog.total}</div><div class="kpi-sub">${prog.hasSteps ? 'Steps done end to end' : 'Items working live'}</div></div>
      <div class="kpi-card"><div class="kpi-label">Partial</div><div class="kpi-value" style="color:var(--amber);">${prog.partial} / ${prog.total}</div><div class="kpi-sub">${prog.hasSteps ? 'Started, work left' : 'In progress / half-wired'}</div></div>
      <div class="kpi-card"><div class="kpi-label">Missing</div><div class="kpi-value" style="color:var(--red);">${prog.missing} / ${prog.total}</div><div class="kpi-sub">${prog.hasSteps ? 'Not working yet' : 'Open gaps remaining'}</div></div>
      <div class="kpi-card"><div class="kpi-label">Active Right Now</div><div class="kpi-value" style="color:var(--blue);">${prog.active}</div><div class="kpi-sub">${prog.hasSteps ? 'Steps someone is on' : 'Open PRs / live workers'}</div></div>
    </div>
    <div class="progress-strip">
      <div class="prog-block">
        <div class="prog-head">
          <span class="prog-label">Overall Progress (${prog.total} ${prog.unit})</span>
          <span class="prog-pct">${prog.pct}% done (${Math.round((prog.live / progDenom) * 100)}% working)</span>
        </div>
        <div class="pill-track">
          <div class="pill-seg live" style="width:${((prog.live / progDenom) * 100).toFixed(1)}%"></div>
          <div class="pill-seg partial" style="width:${((prog.partial / progDenom) * 100).toFixed(1)}%"></div>
          <div class="pill-seg missing" style="width:${((prog.missing / progDenom) * 100).toFixed(1)}%"></div>
        </div>
        <div class="prog-legend">
          <span><i class="dot live"></i> ${prog.live} Working</span>
          <span><i class="dot partial"></i> ${prog.partial} Partial</span>
          <span><i class="dot stub"></i> ${prog.missing} Missing</span>
        </div>
      </div>
    </div>` : '';
  const stepsHtml = steps.length ? `
    <div class="panel">
      <div class="panel-title">Quick Filter Views</div>
      <div class="tab-bar">
        <button class="tab-btn${stepFilter === 'all' ? ' active' : ''}" data-stepfilter="all" type="button">All (${steps.length})</button>
        <button class="tab-btn${stepFilter === 'live' ? ' active' : ''}" data-stepfilter="live" type="button">Working (${prog.live})</button>
        <button class="tab-btn${stepFilter === 'partial' ? ' active' : ''}" data-stepfilter="partial" type="button">Partial (${prog.partial})</button>
        <button class="tab-btn${stepFilter === 'stub' ? ' active' : ''}" data-stepfilter="stub" type="button">Missing (${prog.missing})</button>
        <button class="tab-btn${stepFilter === 'active' ? ' active' : ''}" data-stepfilter="active" type="button">Active (${prog.active})</button>
      </div>
    </div>
    <div class="table-wrap">
      <table>
        <thead><tr><th style="width:20%;">Step</th><th style="width:14%;">Status</th><th style="width:10%;">Active</th><th style="width:12%;">Proof</th><th>Summary</th></tr></thead>
        <tbody>${visibleSteps.map(s => `<tr>
          <td><strong>${esc(s.name)}</strong></td>
          <td><span class="badge ${esc(s.status)}">${esc(stepLabel[s.status] || s.status)}</span><div class="pill-track" style="margin:6px 0 2px;"><div class="pill-seg ${s.status === 'stub' ? 'missing' : esc(s.status)}" style="width:${stepPct(s)}%"></div></div><span class="prog-pct">${stepPct(s)}%</span></td>
          <td>${s.who ? `<span class="owner-pill ${badgeColorClass(s.who)}">${esc(s.who)}</span>` : '<span style="color:var(--dim);">Idle</span>'}</td>
          <td style="font-family:var(--mono);font-size:0.78rem;">${(s.prs || []).map(u => { const h = safeUrl(u); const m = /^https?:\/\/github\.com\/[^/]+\/([^/]+)\/pull\/(\d+)/.exec(h); return h && m ? `<a href="${esc(h)}" target="_blank" rel="noopener">${esc(m[1])} #${esc(m[2])}</a>` : esc(u); }).join('<br>') || '<span style="color:var(--dim);">None</span>'}</td>
          <td>${mdHtml(s.done || '')}${s.left ? `<div style="color:var(--muted);margin-top:4px;"><strong>Left:</strong> ${mdHtml(s.left)}</div>` : ''}</td>
        </tr>`).join('') || '<tr><td colspan="5" style="color:var(--dim);">No steps match this filter.</td></tr>'}</tbody>
      </table>
    </div>` : '';

  const lbls = page.labels || {};
  const ed = CAN_EDIT ? ' ed' : '';
  return `
    <div class="page-header">
      <div>
        <div class="eyebrow${ed}"${CAN_EDIT ? ` data-edit-field="${esc(page.id)}:group" title="Click to change group"` : ''}>${esc(page.group)} | ID: ${esc(page.id)}</div>
        <h2 class="page-title${ed}"${CAN_EDIT ? ` data-edit-field="${esc(page.id)}:title" title="Click to edit title"` : ''}>${esc(page.title)}</h2>
        <p class="page-summary${ed}"${CAN_EDIT ? ` data-edit-field="${esc(page.id)}:summary" title="Click to edit summary"` : ''}>${mdHtml(page.summary)}</p>
      </div>
      <div class="header-right">
        <span class="badge ${esc(page.status)}"${CAN_EDIT ? ' id="statusBadgeClick" style="cursor:pointer;" title="Click to edit status & label"' : ''}>${esc(page.statusLabel)}</span>
        ${CAN_EDIT ? `<button class="btn btn-primary btn-sm" id="editSubBtn" type="button">Edit All</button>` : ''}
        ${CAN_EDIT ? `<button class="btn btn-sm" id="editWorkBtn" type="button">Pins</button>` : ''}
        ${CAN_EDIT && !page.table ? `<button class="btn btn-sm" id="addTableBtn" type="button">+ Table</button>` : ''}
        ${CAN_EDIT ? `<button class="btn btn-danger btn-sm" id="delSubBtn" type="button">Delete</button>` : ''}
      </div>
    </div>
    ${stepsOverviewHtml}
    ${activeHtml}
    ${stepsHtml}
    <div class="meta-strip">
      <span class="meta-chip"${CAN_EDIT ? ' id="editFilesChip" style="cursor:pointer;" title="Click to edit file count"' : ''}><strong>Files:</strong> ${esc(page.fileCount || 'Click to set')}</span>
      ${pathsHtml}
      ${CAN_EDIT ? `<button class="btn btn-sm" id="addPathBtn" type="button">+ Dir</button>` : ''}
    </div>
    <div class="cols-3">
      <section class="panel accent-live">
        <div class="panel-head"><h3 class="panel-title${ed}"${CAN_EDIT ? ` data-edit-label="${esc(page.id)}:live" title="Click to rename section"` : ''}>${esc(lbls.live || 'What Works Live Today')} <span class="dot live"></span></h3>${CAN_EDIT ? `<button class="btn btn-sm" data-additem="live" type="button">+ Add</button>` : ''}</div>
        <ul class="bullet-list">${renderListItems('live')}</ul>
      </section>
      <section class="panel accent-partial">
        <div class="panel-head"><h3 class="panel-title${ed}"${CAN_EDIT ? ` data-edit-label="${esc(page.id)}:partial" title="Click to rename section"` : ''}>${esc(lbls.partial || 'Partial / Half-Wired')} <span class="dot partial"></span></h3>${CAN_EDIT ? `<button class="btn btn-sm" data-additem="partial" type="button">+ Add</button>` : ''}</div>
        <ul class="bullet-list">${renderListItems('partial')}</ul>
      </section>
      <section class="panel accent-gap">
        <div class="panel-head"><h3 class="panel-title${ed}"${CAN_EDIT ? ` data-edit-label="${esc(page.id)}:gaps" title="Click to rename section"` : ''}>${esc(lbls.gaps || 'Missing / Next Gaps')} <span class="dot stub"></span></h3>${CAN_EDIT ? `<button class="btn btn-sm" data-additem="gaps" type="button">+ Add</button>` : ''}</div>
        <ul class="bullet-list">${renderListItems('gaps')}</ul>
      </section>
    </div>
    ${tableHtml}
    <section class="panel accent-info" id="subProofPanel">
      ${renderProofBlock(proof, 'subsystem', page.id)}
    </section>
    <div class="page-nav">
      ${prev ? `<button class="nav-btn" data-nav="${esc(prev.id)}" type="button"><span>Previous</span>${esc(prev.shortTitle || prev.title)}</button>` : '<span></span>'}
      ${next ? `<button class="nav-btn" data-nav="${esc(next.id)}" type="button"><span>Next</span>${esc(next.shortTitle || next.title)}</button>` : ''}
    </div>`;
}

function liveCheckBadgeHtml(lc) {
  if (!lc || !lc.state) return '';
  const st = lc.state;
  const tip = esc(lc.summary || '');
  if (st === 'stale_missing') return `<span class="badge partial" style="margin-left:6px;" title="${tip}">Stale — Merged (${lc.merged_pr_count || 0} PR)</span>`;
  if (st === 'verified_live') return `<span class="badge live" style="margin-left:6px;" title="${tip}">Verified (${lc.total_callers || 0} callers)</span>`;
  if (st === 'unwired') return `<span class="badge partial" style="margin-left:6px;" title="${tip}">Unwired (0 callers)</span>`;
  if (st === 'merged_unverified') return `<span class="badge info" style="margin-left:6px;" title="${tip}">Merged (${lc.merged_pr_count || 0} PR)</span>`;
  if (st === 'missing_proof') return `<span class="badge stub" style="margin-left:6px;" title="${tip}">Missing Proof</span>`;
  return '';
}

function mergedPrLinksHtml(prs) {
  if (!Array.isArray(prs) || !prs.length) return '';
  const items = prs.slice(0, 4).map(p => {
    const num = esc(String(p.number || ''));
    const url = esc(p.url || '#');
    const title = esc(p.title || '');
    return `<a href="${url}" target="_blank" rel="noopener" class="badge info" style="text-decoration:none;margin-right:4px;" title="${title}">#${num}</a>`;
  }).join('');
  return `<div style="margin-top:4px;">${items}</div>`;
}

function renderParityPage() {
  const domains = STATE.parity_domains || [];
  if (!parityDomain && domains.length) parityDomain = domains[0].id;
  const allRows = domains.flatMap(d => (d.rows || []).map(r => ({ ...r, domain: d.name, domainId: d.id })));
  const total = allRows.length;
  const radFull = allRows.filter(r => r.radicle === 'Full').length;
  const radApplicable = allRows.filter(r => r.radicle !== 'N/A').length;
  const engLive = allRows.filter(r => r.engine === 'Working Live').length;
  const engPartial = allRows.filter(r => r.engine === 'Partial').length;
  const engMissing = allRows.filter(r => r.engine === 'Missing').length;
  const radReadyEngMissing = allRows.filter(r => r.radicle === 'Full' && r.engine === 'Missing').length;
  const verifiedLiveCount = allRows.filter(r => (r.live_check || {}).state === 'verified_live').length;
  const unwiredOrMissingProof = allRows.filter(r => ['unwired', 'missing_proof', 'stale_missing'].includes((r.live_check || {}).state)).length;

  let visible = allRows;
  if (parityQuick === 'domain') visible = allRows.filter(r => r.domainId === parityDomain);
  else if (parityQuick === 'radonly') visible = allRows.filter(r => r.radicle === 'Partial' || r.radicle === 'Missing');
  else if (parityQuick === 'engonly') visible = allRows.filter(r => r.engine === 'Partial' || r.engine === 'Missing');
  else if (parityQuick === 'p0gaps') visible = allRows.filter(r => r.prio === 'P0' && r.engine !== 'Working Live');
  else if (parityQuick === 'radready') visible = allRows.filter(r => r.radicle === 'Full' && r.engine === 'Missing');
  else if (parityQuick === 'bothmissing') visible = allRows.filter(r => r.radicle === 'Missing' && r.engine === 'Missing');
  else if (parityQuick === 'needsproof') visible = allRows.filter(r => ['unwired', 'missing_proof', 'stale_missing'].includes((r.live_check || {}).state));
  if (searchTerm) {
    visible = visible.filter(r => `${r.feature} ${r.domain} ${r.evidence}`.toLowerCase().includes(searchTerm));
  }

  const tabsHtml = domains.map(d => {
    const active = parityQuick === 'domain' && parityDomain === d.id ? ' active' : '';
    return `<button class="tab-btn${active}" data-pdomain="${esc(d.id)}" type="button">${esc(d.name)} (${(d.rows || []).length})</button>`;
  }).join('');

  const rowsHtml = visible.map(r => {
    const exp = !!expandedParityProof[r.id];
    const proof = proofCache['par:' + r.id] || null;
    const refBadge = (r.code_refs || []).length ? `<span class="badge info" style="margin-left:6px;">${r.code_refs.length} ref</span>` : '';
    const liveBadge = liveCheckBadgeHtml(r.live_check);
    const prLinks = mergedPrLinksHtml(r.merged_prs);
    return `
      <tr>
        <td><strong>${esc(r.feature)}</strong>${refBadge}${liveBadge}${prLinks}${parityQuick !== 'domain' ? `<div style="font-size:0.74rem;color:var(--dim);margin-top:2px;">${esc(r.domain)}</div>` : ''}</td>
        <td><span class="prio-pill ${esc(r.prio)}">${esc(r.prio)}</span></td>
        <td><span${CAN_EDIT ? ` data-cycle-rad="${esc(r.domainId)}::${esc(r.id)}" style="cursor:pointer;" title="Click to cycle Radicle status"` : ''}>${statusBadgeHtml(r.radicle)}</span></td>
        <td><span${CAN_EDIT ? ` data-cycle-eng="${esc(r.domainId)}::${esc(r.id)}" style="cursor:pointer;" title="Click to cycle Engine status"` : ''}>${statusBadgeHtml(r.engine)}</span></td>
        <td style="color:var(--muted);">${mdHtml(r.evidence)}</td>
        <td style="white-space:nowrap;">
          <button class="btn btn-sm" data-verify-parity="${esc(r.id)}" type="button">${exp ? 'Hide Proof' : 'Verify'}</button>
          ${CAN_EDIT ? `<button class="btn btn-sm btn-primary" data-edit-parity="${esc(r.domainId)}::${esc(r.id)}" type="button">Edit</button><button class="btn btn-sm btn-danger" data-del-parity="${esc(r.domainId)}::${esc(r.id)}" title="Delete feature" type="button">x</button>` : ''}
        </td>
      </tr>
      ${exp ? `<tr class="proof-expand"><td colspan="6">${renderProofBlock(proof, 'parity', r.id)}</td></tr>` : ''}`;
  }).join('');

  const parPage = (STATE.pages || []).find(p => p.id === 'parity') || {};
  const edP = CAN_EDIT ? ' ed' : '';
  const lastSync = (STATE.meta || {}).last_sync_at ? ` | Synced ${esc((STATE.meta || {}).last_sync_at.slice(0, 16).replace('T', ' '))} UTC` : '';
  return `
    <div class="page-header">
      <div>
        <div class="eyebrow${edP}"${CAN_EDIT ? ' data-editmeta="1" title="Click to edit repo/commit metadata"' : ''}>Dual-Repo Parity Check | ${esc((STATE.meta||{}).engine_pr || '')} + Radicle ${esc((STATE.meta||{}).radicle_abi || '')}${lastSync}</div>
        <h2 class="page-title${edP}"${CAN_EDIT ? ' data-edit-field="parity:title" title="Click to edit title"' : ''}>${esc(parPage.title || `Fallout 4 Runtime Parity Matrix (${total} Features)`)}</h2>
        <p class="page-summary${edP}"${CAN_EDIT ? ' data-edit-field="parity:summary" title="Click to edit summary"' : ''}>${mdHtml(parPage.summary || 'Click Verify on any row to check claimed symbols/paths against live CodeGraphs, or click Sync & Verify Live to pull merged PRs.')}</p>
      </div>
      <div class="header-right">
        ${CAN_EDIT ? `<button class="btn btn-primary btn-sm" id="syncParityBtn" type="button">Sync & Verify Live</button><button class="btn btn-primary btn-sm" id="addParityBtn" type="button">+ Feature</button><button class="btn btn-sm" id="addDomBtn" type="button">+ Domain</button>` : ''}
        ${CAN_EDIT && parityQuick === 'domain' && parityDomain ? `<button class="btn btn-sm" id="renDomBtn" type="button">Rename Domain</button><button class="btn btn-danger btn-sm" id="delDomBtn" type="button">Delete Domain</button>` : ''}
      </div>
    </div>
    <div class="kpi-grid">
      <div class="kpi-card"><div class="kpi-label">Radicle Native Full</div><div class="kpi-value" style="color:var(--green);">${radFull} / ${radApplicable}</div><div class="kpi-sub">Format decoders built</div></div>
      <div class="kpi-card"><div class="kpi-label">Engine Working Live</div><div class="kpi-value" style="color:var(--green);">${engLive} / ${total}</div><div class="kpi-sub">${verifiedLiveCount} verified in CodeGraph</div></div>
      <div class="kpi-card"><div class="kpi-label">Engine Partial</div><div class="kpi-value" style="color:var(--amber);">${engPartial} / ${total}</div><div class="kpi-sub">${unwiredOrMissingProof} unwired / missing proof</div></div>
      <div class="kpi-card"><div class="kpi-label">Engine Missing</div><div class="kpi-value" style="color:var(--red);">${engMissing} / ${total}</div><div class="kpi-sub">${radReadyEngMissing} already Full in Radicle</div></div>
    </div>
    <div class="panel">
      <div class="panel-title">Quick Gap Views</div>
      <div class="tab-bar">
        <button class="tab-btn${parityQuick === 'all' ? ' active' : ''}" data-pquick="all" type="button">All (${total})</button>
        <button class="tab-btn${parityQuick === 'radonly' ? ' active' : ''}" data-pquick="radonly" type="button">Radicle Gaps (${allRows.filter(r => r.radicle === 'Partial' || r.radicle === 'Missing').length})</button>
        <button class="tab-btn${parityQuick === 'engonly' ? ' active' : ''}" data-pquick="engonly" type="button">Engine Gaps (${allRows.filter(r => r.engine === 'Partial' || r.engine === 'Missing').length})</button>
        <button class="tab-btn${parityQuick === 'p0gaps' ? ' active' : ''}" data-pquick="p0gaps" type="button">P0 Engine Gaps (${allRows.filter(r => r.prio === 'P0' && r.engine !== 'Working Live').length})</button>
        <button class="tab-btn${parityQuick === 'radready' ? ' active' : ''}" data-pquick="radready" type="button">Radicle Full, Engine Missing (${radReadyEngMissing})</button>
        <button class="tab-btn${parityQuick === 'bothmissing' ? ' active' : ''}" data-pquick="bothmissing" type="button">Missing in Both (${allRows.filter(r => r.radicle === 'Missing' && r.engine === 'Missing').length})</button>
        <button class="tab-btn${parityQuick === 'needsproof' ? ' active' : ''}" data-pquick="needsproof" type="button">Unwired / Missing Proof (${unwiredOrMissingProof})</button>
      </div>
      <div class="panel-title" style="margin-top:8px;">Fallout 4 Runtime Domains</div>
      <div class="tab-bar">${tabsHtml}</div>
    </div>
    <div class="table-wrap">
      <table>
        <thead><tr><th style="width:20%;">Fallout 4 Feature</th><th style="width:6%;">Prio</th><th style="width:11%;">Radicle</th><th style="width:13%;">example-repo</th><th>Evidence &amp; Claims</th><th style="width:15%;">Actions</th></tr></thead>
        <tbody>${rowsHtml}</tbody>
      </table>
    </div>`;
}

async function loadProof(type, id, force) {
  const key = (type === 'subsystem' ? 'sub:' : 'par:') + id;
  if (!force && proofCache[key]) return proofCache[key];
  const qs = type === 'subsystem' ? `subsystem=${encodeURIComponent(id)}` : `parity_id=${encodeURIComponent(id)}`;
  try {
    const res = await apiGet(`/review/api/runtime/verify?${qs}`);
    proofCache[key] = res;
    renderPage();
  } catch (e) {
    showToast('Verify failed: ' + e.message);
  }
}

function openModal(html) {
  const box = document.getElementById('modalBox');
  box.innerHTML = html;
  document.getElementById('modalBack').classList.add('open');
  box.querySelectorAll('[data-close]').forEach(b => b.addEventListener('click', closeModal));
}
function closeModal() {
  document.getElementById('modalBack').classList.remove('open');
}

function openMetaModal() {
  const m = STATE.meta || {};
  openModal(`
    <h3>Edit Audit Metadata</h3>
    <form id="metaForm" class="form-grid">
      <div class="form-row full"><label>Title</label><input name="title" value="${esc(m.title || '')}" /></div>
      <div class="form-row"><label>Engine Repo</label><input name="engine_repo" value="${esc(m.engine_repo || '')}" /></div>
      <div class="form-row"><label>Engine Commit / Ref</label><input name="engine_ref" value="${esc(m.engine_ref || '')}" /></div>
      <div class="form-row"><label>Engine PR</label><input name="engine_pr" value="${esc(m.engine_pr || '')}" /></div>
      <div class="form-row"><label>Radicle Repo</label><input name="radicle_repo" value="${esc(m.radicle_repo || '')}" /></div>
      <div class="form-row"><label>Radicle Commit / Ref</label><input name="radicle_ref" value="${esc(m.radicle_ref || '')}" /></div>
      <div class="form-row"><label>Radicle PR</label><input name="radicle_pr" value="${esc(m.radicle_pr || '')}" /></div>
      <div class="form-row"><label>Radicle ABI</label><input name="radicle_abi" value="${esc(m.radicle_abi || '')}" /></div>
      <div class="modal-actions full"><button class="btn" type="button" data-close="1">Cancel</button><button class="btn btn-primary" type="submit">Save Metadata</button></div>
    </form>`);
  document.getElementById('metaForm').addEventListener('submit', async e => {
    e.preventDefault();
    const fd = Object.fromEntries(new FormData(e.target).entries());
    try { await apiPost({ action: 'update_meta', ...fd }); closeModal(); showToast('Audit metadata saved'); } catch (err) { showToast(err.message); }
  });
}

function openSubsystemModal(page) {
  const isNew = !page;
  const p = page || { id: '', group: 'Core & Platform', title: '', shortTitle: '', status: 'partial', statusLabel: 'Partial / Half-Wired', fileCount: '', summary: '', paths: [], symbols: [], live: [], partial: [], gaps: [] };
  openModal(`
    <h3>${isNew ? 'Add New Subsystem' : 'Edit Subsystem: ' + esc(p.title)}</h3>
    <form id="subForm" class="form-grid">
      <div class="form-row"><label>ID (slug)</label><input name="id" value="${esc(p.id)}" ${isNew ? '' : 'readonly'} placeholder="e.g. physics" /></div>
      <div class="form-row"><label>Group</label><input name="group" value="${esc(p.group)}" /></div>
      <div class="form-row"><label>Full Title</label><input name="title" value="${esc(p.title)}" required /></div>
      <div class="form-row"><label>Sidebar Short Title</label><input name="shortTitle" value="${esc(p.shortTitle)}" /></div>
      <div class="form-row"><label>Status Color</label>
        <select name="status">
          <option value="live"${p.status==='live'?' selected':''}>Live (Green)</option>
          <option value="partial"${p.status==='partial'?' selected':''}>Partial (Amber)</option>
          <option value="stub"${p.status==='stub'?' selected':''}>Missing / Stub (Red)</option>
        </select>
      </div>
      <div class="form-row"><label>Status Badge Label</label><input name="statusLabel" value="${esc(p.statusLabel || '')}" placeholder="e.g. Working Live or Eyes Live / Hair Reference-Only" /></div>
      <div class="form-row full"><label>File Count Label</label><input name="fileCount" value="${esc(p.fileCount || '')}" /></div>
      <div class="form-row full"><label>Summary</label><textarea name="summary">${esc(p.summary || '')}</textarea></div>
      <div class="form-row"><label>Directories / Paths (one per line)</label><textarea name="paths">${esc((p.paths || []).join('\n'))}</textarea></div>
      <div class="form-row"><label>Key Classes &amp; Symbols (one per line)</label><textarea name="symbols">${esc((p.symbols || []).join('\n'))}</textarea></div>
      <div class="form-row full"><label>What Works Live Today (one item per line)</label><textarea name="live">${esc((p.live || []).join('\n'))}</textarea></div>
      <div class="form-row full"><label>Partial / Half-Wired (one item per line)</label><textarea name="partial">${esc((p.partial || []).join('\n'))}</textarea></div>
      <div class="form-row full"><label>Missing / Next Gaps (one item per line)</label><textarea name="gaps">${esc((p.gaps || []).join('\n'))}</textarea></div>
      <div class="modal-actions full"><button class="btn" type="button" data-close="1">Cancel</button><button class="btn btn-primary" type="submit">Save Subsystem</button></div>
    </form>`);
  document.getElementById('subForm').addEventListener('submit', async e => {
    e.preventDefault();
    const fd = Object.fromEntries(new FormData(e.target).entries());
    const lines = s => String(s || '').split(/\r?\n/).map(x => x.trim()).filter(Boolean);
    const payload = {
      action: 'upsert_subsystem',
      id: fd.id, group: fd.group, title: fd.title, shortTitle: fd.shortTitle || fd.title,
      status: fd.status, statusLabel: fd.statusLabel || undefined, fileCount: fd.fileCount, summary: fd.summary,
      paths: lines(fd.paths), symbols: lines(fd.symbols),
      live: lines(fd.live), partial: lines(fd.partial), gaps: lines(fd.gaps)
    };
    try {
      await apiPost(payload);
      closeModal();
      showToast('Subsystem saved');
      if (isNew) {
        const added = STATE.pages[STATE.pages.length - 1];
        if (added) navigate(added.id);
      } else {
        loadProof('subsystem', p.id, true);
      }
    } catch (err) { showToast(err.message); }
  });
}

function openActiveWorkModal(page) {
  const items = (STATE.active_work || {})[page.id] || [];
  const text = items.map(w => `${w.who} | ${w.what}`).join('\n');
  openModal(`
    <h3>Pinned Notes on ${esc(page.shortTitle)}</h3>
    <p style="font-size:0.82rem;color:var(--muted);margin:0 0 10px;">Open GitHub PRs and active Chat tasks sync automatically. Add optional manual pins below (leave empty to show live synced work only).</p>
    <form id="workForm">
      <div class="form-row"><label>One pinned note per line: Owner/Agent | Description</label>
      <textarea name="lines" style="min-height:110px;">${esc(text)}</textarea></div>
      <div class="modal-actions"><button class="btn" type="button" data-close="1">Cancel</button><button class="btn btn-primary" type="submit">Save Pins</button></div>
    </form>`);
  document.getElementById('workForm').addEventListener('submit', async e => {
    e.preventDefault();
    const raw = new FormData(e.target).get('lines') || '';
    const parsed = String(raw).split(/\r?\n/).map(l => l.trim()).filter(Boolean).map(l => {
      const parts = l.split('|').map(x => x.trim());
      if (parts.length >= 2) return { who: parts[0], what: parts.slice(1).join(' | ') };
      return { who: 'Pinned', what: parts[0] };
    });
    try { await apiPost({ action: 'set_active_work', id: page.id, items: parsed }); closeModal(); showToast('Pinned work updated'); } catch (err) { showToast(err.message); }
  });
}

function openParityModal(domainId, row) {
  const isNew = !row;
  const r = row || { id: '', feature: '', prio: 'P1', radicle: 'Missing', engine: 'Missing', evidence: '' };
  const domOpts = (STATE.parity_domains || []).map(d => `<option value="${esc(d.id)}"${d.id===domainId?' selected':''}>${esc(d.name)}</option>`).join('');
  openModal(`
    <h3>${isNew ? 'Add Fallout 4 Parity Feature' : 'Edit Feature: ' + esc(r.feature)}</h3>
    <form id="parForm" class="form-grid">
      <div class="form-row full"><label>Domain</label><select name="domain_id" ${isNew ? '' : 'disabled'}>${domOpts}</select></div>
      <div class="form-row full"><label>Feature Name</label><input name="feature" value="${esc(r.feature)}" required /></div>
      <div class="form-row"><label>Priority</label>
        <select name="prio"><option${r.prio==='P0'?' selected':''}>P0</option><option${r.prio==='P1'?' selected':''}>P1</option><option${r.prio==='P2'?' selected':''}>P2</option></select>
      </div>
      <div class="form-row"><label>Radicle Status</label>
        <select name="radicle"><option${r.radicle==='Full'?' selected':''}>Full</option><option${r.radicle==='Partial'?' selected':''}>Partial</option><option${r.radicle==='Missing'?' selected':''}>Missing</option><option${r.radicle==='N/A'?' selected':''}>N/A</option></select>
      </div>
      <div class="form-row full"><label>example-repo Status</label>
        <select name="engine"><option${r.engine==='Working Live'?' selected':''}>Working Live</option><option${r.engine==='Partial'?' selected':''}>Partial</option><option${r.engine==='Missing'?' selected':''}>Missing</option></select>
      </div>
      <div class="form-row full"><label>Evidence &amp; Missing Notes (mention class names or file paths for auto CodeGraph verification)</label><textarea name="evidence">${esc(r.evidence || '')}</textarea></div>
      <div class="modal-actions full">
        ${!isNew ? `<button class="btn btn-danger" id="delParBtn" type="button" style="margin-right:auto;">Delete</button>` : ''}
        <button class="btn" type="button" data-close="1">Cancel</button>
        <button class="btn btn-primary" type="submit">Save Feature</button>
      </div>
    </form>`);
  document.getElementById('parForm').addEventListener('submit', async e => {
    e.preventDefault();
    const fd = Object.fromEntries(new FormData(e.target).entries());
    try {
      await apiPost({ action: 'upsert_parity_row', domain_id: isNew ? fd.domain_id : domainId, row_id: r.id, feature: fd.feature, prio: fd.prio, radicle: fd.radicle, engine: fd.engine, evidence: fd.evidence });
      closeModal();
      showToast('Parity feature saved');
    } catch (err) { showToast(err.message); }
  });
  const delBtn = document.getElementById('delParBtn');
  if (delBtn) delBtn.addEventListener('click', async () => {
    if (!confirm(`Delete "${r.feature}"?`)) return;
    try { await apiPost({ action: 'delete_parity_row', domain_id: domainId, row_id: r.id }); closeModal(); showToast('Feature deleted'); } catch (err) { showToast(err.message); }
  });
}

function openAddCodeRefModal(targetType, targetId) {
  const m = STATE.meta || {};
  openModal(`
    <h3>Attach Code Proof</h3>
    <form id="refForm" class="form-grid">
      <div class="form-row"><label>Repository</label>
        <select name="repo"><option value="${esc(m.engine_repo || 'example-org/example-repo')}">${esc(m.engine_repo || 'example-org/example-repo')}</option><option value="${esc(m.radicle_repo || 'example-org/example-tools')}">${esc(m.radicle_repo || 'example-org/example-tools')}</option></select>
      </div>
      <div class="form-row"><label>Symbol / Class Name</label><input name="symbol" placeholder="e.g. GameSaveService" /></div>
      <div class="form-row"><label>File Path</label><input name="path" placeholder="e.g. opencw/Services/Save/GameSaveService.cs" /></div>
      <div class="form-row"><label>Line Number (optional)</label><input name="line" type="number" min="1" placeholder="142" /></div>
      <div class="form-row full"><label>What Claim This Proves</label><input name="claim" placeholder="e.g. Full save/load round-trip serialization" /></div>
      <div class="form-row full"><label>Note (optional)</label><input name="note" placeholder="PR #2784" /></div>
      <div class="modal-actions full"><button class="btn" type="button" data-close="1">Cancel</button><button class="btn btn-primary" type="submit">Attach Proof</button></div>
    </form>`);
  document.getElementById('refForm').addEventListener('submit', async e => {
    e.preventDefault();
    const fd = Object.fromEntries(new FormData(e.target).entries());
    try {
      await apiPost({ action: 'add_code_ref', target_type: targetType, target_id: targetId, ref: fd });
      closeModal();
      showToast('Code proof attached');
      loadProof(targetType, targetId, true);
    } catch (err) { showToast(err.message); }
  });
}

function openBulletModal(page, listKey, idx) {
  const isNew = idx == null;
  const labels = { live: 'What Works Live Today', partial: 'Partial / Half-Wired', gaps: 'Missing / Next Gaps' };
  const current = isNew ? '' : ((page[listKey] || [])[idx] || '');
  openModal(`
    <h3>${isNew ? 'Add Item to' : 'Edit Item in'} ${labels[listKey] || listKey}</h3>
    <form id="bulletForm">
      <div class="form-row"><label>Markdown text (supports &#96;code&#96;, **bold**, *italic*, [links](url), PR #1234)</label>
      <textarea name="text" required style="min-height:110px;">${esc(current)}</textarea></div>
      <div class="modal-actions"><button class="btn" type="button" data-close="1">Cancel</button><button class="btn btn-primary" type="submit">Save Item</button></div>
    </form>`);
  document.getElementById('bulletForm').addEventListener('submit', async e => {
    e.preventDefault();
    const val = String(new FormData(e.target).get('text') || '').trim();
    if (!val) return;
    const arr = [...(page[listKey] || [])];
    if (isNew) arr.push(val); else arr[idx] = val;
    try { await apiPost({ action: 'upsert_subsystem', id: page.id, [listKey]: arr }); closeModal(); showToast('Item saved'); } catch (err) { showToast(err.message); }
  });
}

function openTableModal(page) {
  const t = page.table || { title: 'Breakdown Table', headers: ['Item', 'Status', 'Notes'], rows: [['Example', 'Live', 'Details']] };
  const headersStr = (t.headers || []).join(' | ');
  const rowsStr = (t.rows || []).map(r => r.join(' | ')).join('\n');
  openModal(`
    <h3>Edit Breakdown Table</h3>
    <form id="tblForm">
      <div class="form-row"><label>Table Title</label><input name="title" value="${esc(t.title || '')}" required /></div>
      <div class="form-row"><label>Columns (pipe-separated: Col 1 | Col 2 | Col 3)</label><input name="headers" value="${esc(headersStr)}" required /></div>
      <div class="form-row"><label>Rows (one row per line, pipe-separated)</label><textarea name="rows" style="min-height:160px;">${esc(rowsStr)}</textarea></div>
      <div class="modal-actions"><button class="btn" type="button" data-close="1">Cancel</button><button class="btn btn-primary" type="submit">Save Table</button></div>
    </form>`);
  document.getElementById('tblForm').addEventListener('submit', async e => {
    e.preventDefault();
    const fd = Object.fromEntries(new FormData(e.target).entries());
    const headers = String(fd.headers || '').split('|').map(x => x.trim()).filter(Boolean);
    const rows = String(fd.rows || '').split(/\r?\n/).map(l => l.trim()).filter(Boolean).map(l => l.split('|').map(x => x.trim()));
    try { await apiPost({ action: 'upsert_subsystem', id: page.id, table: { title: fd.title, headers, rows } }); closeModal(); showToast('Table saved'); } catch (err) { showToast(err.message); }
  });
}

function openChangelogModal() {
  const rows = (STATE.changelog || []).map(c => `<tr><td style="font-family:var(--mono);font-size:0.76rem;">${esc(c.at)}</td><td><strong>${esc(c.by)}</strong></td><td><code>${esc(c.action)}</code></td><td>${esc(c.target)}</td><td style="color:var(--muted);">${esc(c.detail)}</td></tr>`).join('');
  openModal(`
    <h3>Recent Audit Edits (Human &amp; MCP Agents)</h3>
    <div class="table-wrap"><table><thead><tr><th>Time</th><th>Actor</th><th>Action</th><th>Target</th><th>Detail</th></tr></thead><tbody>${rows || '<tr><td colspan="5" style="color:var(--dim);">No edits yet</td></tr>'}</tbody></table></div>
    <div class="modal-actions"><button class="btn" type="button" data-close="1">Close</button></div>`);
}

function renderPage() {
  const root = document.getElementById('pageRoot');
  const page = (STATE.pages || []).find(p => p.id === currentPageId) || (STATE.pages || [])[0];
  if (!page) { root.innerHTML = 'No pages found.'; return; }
  if (page.id === 'overview') root.innerHTML = renderOverview();
  else if (page.id === 'parity') root.innerHTML = renderParityPage();
  else {
    root.innerHTML = renderSubsystemPage(page);
    if (!proofCache['sub:' + page.id]) loadProof('subsystem', page.id, false);
  }

  root.querySelectorAll('[data-nav]').forEach(el => el.addEventListener('click', () => navigate(el.dataset.nav)));
  root.querySelectorAll('[data-progjump]').forEach(el => el.addEventListener('click', () => { parityQuick = el.dataset.progjump; navigate('parity'); }));
  root.querySelectorAll('[data-pquick]').forEach(el => el.addEventListener('click', () => { parityQuick = el.dataset.pquick; renderPage(); }));
  root.querySelectorAll('[data-pdomain]').forEach(el => el.addEventListener('click', () => { parityQuick = 'domain'; parityDomain = el.dataset.pdomain; renderPage(); }));
  root.querySelectorAll('[data-stepfilter]').forEach(el => el.addEventListener('click', () => { stepFilter = el.dataset.stepfilter; renderPage(); }));

  root.querySelectorAll('[data-verify-parity]').forEach(el => el.addEventListener('click', () => {
    const id = el.dataset.verifyParity;
    expandedParityProof[id] = !expandedParityProof[id];
    renderPage();
    if (expandedParityProof[id] && !proofCache['par:' + id]) loadProof('parity', id, false);
  }));
  root.querySelectorAll('[data-edit-parity]').forEach(el => el.addEventListener('click', () => {
    const [domId, rowId] = el.dataset.editParity.split('::');
    const dom = (STATE.parity_domains || []).find(d => d.id === domId);
    const row = dom && (dom.rows || []).find(r => r.id === rowId);
    if (row) openParityModal(domId, row);
  }));
  root.querySelectorAll('[data-addref-type]').forEach(el => el.addEventListener('click', () => openAddCodeRefModal(el.dataset.addrefType, el.dataset.addrefId)));
  root.querySelectorAll('[data-reverify-type]').forEach(el => el.addEventListener('click', () => loadProof(el.dataset.reverifyType, el.dataset.reverifyId, true)));
  root.querySelectorAll('[data-delref]').forEach(el => el.addEventListener('click', async () => {
    try {
      await apiPost({ action: 'remove_code_ref', target_type: el.dataset.rtype, target_id: el.dataset.rid, index: parseInt(el.dataset.delref, 10) });
      showToast('Code proof removed');
      loadProof(el.dataset.rtype, el.dataset.rid, true);
    } catch (err) { showToast(err.message); }
  }));

  const editSub = document.getElementById('editSubBtn');
  if (editSub) editSub.addEventListener('click', () => openSubsystemModal(page));
  const statusClick = document.getElementById('statusBadgeClick');
  if (statusClick) statusClick.addEventListener('click', () => openSubsystemModal(page));
  const editWork = document.getElementById('editWorkBtn');
  if (editWork) editWork.addEventListener('click', () => openActiveWorkModal(page));
  const addTbl = document.getElementById('addTableBtn');
  if (addTbl) addTbl.addEventListener('click', () => openTableModal(page));
  const editTbl = document.getElementById('editTableBtn');
  if (editTbl) editTbl.addEventListener('click', () => openTableModal(page));
  const delTbl = document.getElementById('delTableBtn');
  if (delTbl) delTbl.addEventListener('click', async () => {
    if (!confirm('Remove this breakdown table?')) return;
    try { await apiPost({ action: 'upsert_subsystem', id: page.id, table: null }); showToast('Table removed'); } catch (err) { showToast(err.message); }
  });
  const editFiles = document.getElementById('editFilesChip');
  if (editFiles) editFiles.addEventListener('click', async () => {
    const next = prompt('Edit file count label:', page.fileCount || '');
    if (next === null) return;
    try { await apiPost({ action: 'upsert_subsystem', id: page.id, fileCount: next.trim() }); showToast('File count saved'); } catch (err) { showToast(err.message); }
  });
  const addPath = document.getElementById('addPathBtn');
  if (addPath) addPath.addEventListener('click', async () => {
    const p = prompt('Add directory or file path (e.g. opencw/Services/Rendering/Hair):');
    if (!p || !p.trim()) return;
    try { await apiPost({ action: 'upsert_subsystem', id: page.id, paths: [...(page.paths || []), p.trim()] }); showToast('Directory added'); loadProof('subsystem', page.id, true); } catch (err) { showToast(err.message); }
  });
  root.querySelectorAll('[data-delpath]').forEach(el => el.addEventListener('click', async () => {
    const idx = parseInt(el.dataset.delpath, 10);
    const arr = [...(page.paths || [])];
    arr.splice(idx, 1);
    try { await apiPost({ action: 'upsert_subsystem', id: page.id, paths: arr }); showToast('Directory removed'); loadProof('subsystem', page.id, true); } catch (err) { showToast(err.message); }
  }));
  root.querySelectorAll('[data-addsym]').forEach(el => el.addEventListener('click', async () => {
    const sym = prompt('Add class or symbol name to verify in CodeGraph (e.g. PlayHost):');
    if (!sym || !sym.trim()) return;
    try { await apiPost({ action: 'upsert_subsystem', id: page.id, symbols: [...(page.symbols || []), sym.trim()] }); showToast('Symbol added'); loadProof('subsystem', page.id, true); } catch (err) { showToast(err.message); }
  }));
  root.querySelectorAll('[data-additem]').forEach(el => el.addEventListener('click', () => openBulletModal(page, el.dataset.additem, null)));
  root.querySelectorAll('[data-edititem]').forEach(el => el.addEventListener('click', () => {
    const [k, idx] = el.dataset.edititem.split(':');
    openBulletModal(page, k, parseInt(idx, 10));
  }));
  root.querySelectorAll('[data-delitem]').forEach(el => el.addEventListener('click', async () => {
    const [k, idx] = el.dataset.delitem.split(':');
    const arr = [...(page[k] || [])];
    arr.splice(parseInt(idx, 10), 1);
    try { await apiPost({ action: 'upsert_subsystem', id: page.id, [k]: arr }); showToast('Item deleted'); } catch (err) { showToast(err.message); }
  }));
  root.querySelectorAll('[data-move]').forEach(el => el.addEventListener('click', async () => {
    const [fromK, idxStr, toK] = el.dataset.move.split(':');
    const fromArr = [...(page[fromK] || [])];
    const [moved] = fromArr.splice(parseInt(idxStr, 10), 1);
    if (!moved) return;
    const toArr = [...(page[toK] || []), moved];
    try { await apiPost({ action: 'upsert_subsystem', id: page.id, [fromK]: fromArr, [toK]: toArr }); showToast(`Moved item to ${toK}`); } catch (err) { showToast(err.message); }
  }));
  const delSub = document.getElementById('delSubBtn');
  if (delSub) delSub.addEventListener('click', async () => {
    if (!confirm(`Delete subsystem "${page.title}"?`)) return;
    try { await apiPost({ action: 'delete_subsystem', id: page.id }); showToast('Subsystem deleted'); navigate('overview'); } catch (err) { showToast(err.message); }
  });
  const addPar = document.getElementById('addParityBtn');
  if (addPar) addPar.addEventListener('click', () => openParityModal(parityDomain || ((STATE.parity_domains[0] || {}).id || ''), null));
  const addDom = document.getElementById('addDomBtn');
  if (addDom) addDom.addEventListener('click', async () => {
    const name = prompt('New Parity Domain name:');
    if (!name || !name.trim()) return;
    try { await apiPost({ action: 'add_parity_domain', name: name.trim() }); showToast('Domain added'); } catch (err) { showToast(err.message); }
  });
  const renDom = document.getElementById('renDomBtn');
  if (renDom) renDom.addEventListener('click', async () => {
    const cur = (STATE.parity_domains || []).find(d => d.id === parityDomain);
    if (!cur) return;
    const name = prompt('Rename domain:', cur.name);
    if (!name || !name.trim()) return;
    try { await apiPost({ action: 'rename_parity_domain', domain_id: cur.id, name: name.trim() }); showToast('Domain renamed'); } catch (err) { showToast(err.message); }
  });
  const delDom = document.getElementById('delDomBtn');
  if (delDom) delDom.addEventListener('click', async () => {
    const cur = (STATE.parity_domains || []).find(d => d.id === parityDomain);
    if (!cur || !confirm(`Delete domain "${cur.name}" and all its rows?`)) return;
    try { await apiPost({ action: 'delete_parity_domain', domain_id: cur.id }); parityDomain = ''; showToast('Domain deleted'); } catch (err) { showToast(err.message); }
  });

  const syncPar = document.getElementById('syncParityBtn');
  if (syncPar) syncPar.addEventListener('click', () => runLiveSync(syncPar));
  root.querySelectorAll('[data-editmeta]').forEach(el => el.addEventListener('click', openMetaModal));
  root.querySelectorAll('[data-editmeta-title]').forEach(el => el.addEventListener('click', async () => {
    const next = prompt('Edit Audit Title:', (STATE.meta && STATE.meta.title) || '');
    if (next === null || !next.trim()) return;
    try { await apiPost({ action: 'update_meta', title: next.trim() }); showToast('Title updated'); } catch (err) { showToast(err.message); }
  }));
  root.querySelectorAll('[data-edit-field]').forEach(el => el.addEventListener('click', async () => {
    const [pid, field] = el.dataset.editField.split(':');
    const target = (STATE.pages || []).find(p => p.id === pid);
    if (!target) return;
    const next = prompt(`Edit ${field}:`, target[field] || '');
    if (next === null) return;
    try { await apiPost({ action: 'upsert_subsystem', id: pid, [field]: next.trim() }); showToast(`${field} updated`); } catch (err) { showToast(err.message); }
  }));
  root.querySelectorAll('[data-edit-label]').forEach(el => el.addEventListener('click', async () => {
    const [pid, lk] = el.dataset.editLabel.split(':');
    const target = (STATE.pages || []).find(p => p.id === pid);
    if (!target) return;
    const defaults = { live: 'What Works Live Today', partial: 'Partial / Half-Wired', gaps: 'Missing / Next Gaps' };
    const next = prompt('Rename section heading:', (target.labels && target.labels[lk]) || defaults[lk] || lk);
    if (!next || !next.trim()) return;
    try { await apiPost({ action: 'upsert_subsystem', id: pid, labels: { [lk]: next.trim() } }); showToast('Heading updated'); } catch (err) { showToast(err.message); }
  }));
  root.querySelectorAll('[data-delsym]').forEach(el => el.addEventListener('click', async () => {
    const sym = el.dataset.delsym;
    const arr = (page.symbols || []).filter(s => s !== sym);
    try { await apiPost({ action: 'upsert_subsystem', id: page.id, symbols: arr }); showToast('Symbol removed'); loadProof('subsystem', page.id, true); } catch (err) { showToast(err.message); }
  }));
  const addTblRow = document.getElementById('addTblRowBtn');
  if (addTblRow && page.table) addTblRow.addEventListener('click', async () => {
    const cols = (page.table.headers || []).length || 3;
    const line = prompt(`Add row (${cols} pipe-separated columns: ${(page.table.headers || []).join(' | ')}):`);
    if (!line || !line.trim()) return;
    const row = line.split('|').map(x => x.trim());
    while (row.length < cols) row.push('');
    const tbl = { ...page.table, rows: [...(page.table.rows || []), row.slice(0, cols)] };
    try { await apiPost({ action: 'upsert_subsystem', id: page.id, table: tbl }); showToast('Row added'); } catch (err) { showToast(err.message); }
  });
  root.querySelectorAll('[data-deltblrow]').forEach(el => el.addEventListener('click', async () => {
    if (!page.table) return;
    const ri = parseInt(el.dataset.deltblrow, 10);
    const rows = [...(page.table.rows || [])];
    rows.splice(ri, 1);
    try { await apiPost({ action: 'upsert_subsystem', id: page.id, table: { ...page.table, rows } }); showToast('Row deleted'); } catch (err) { showToast(err.message); }
  }));
  root.querySelectorAll('[data-del-parity]').forEach(el => el.addEventListener('click', async () => {
    const [domId, rowId] = el.dataset.delParity.split('::');
    if (!confirm('Delete this parity feature?')) return;
    try { await apiPost({ action: 'delete_parity_row', domain_id: domId, row_id: rowId }); showToast('Feature deleted'); } catch (err) { showToast(err.message); }
  }));
  root.querySelectorAll('[data-cycle-eng]').forEach(el => el.addEventListener('click', async () => {
    const [domId, rowId] = el.dataset.cycleEng.split('::');
    const dom = (STATE.parity_domains || []).find(d => d.id === domId);
    const row = dom && (dom.rows || []).find(r => r.id === rowId);
    if (!row) return;
    const order = ['Missing', 'Partial', 'Working Live'];
    const next = order[(order.indexOf(row.engine) + 1) % order.length];
    try { await apiPost({ action: 'upsert_parity_row', domain_id: domId, row_id: rowId, engine: next }); showToast(`Engine -> ${next}`); } catch (err) { showToast(err.message); }
  }));
  root.querySelectorAll('[data-cycle-rad]').forEach(el => el.addEventListener('click', async () => {
    const [domId, rowId] = el.dataset.cycleRad.split('::');
    const dom = (STATE.parity_domains || []).find(d => d.id === domId);
    const row = dom && (dom.rows || []).find(r => r.id === rowId);
    if (!row) return;
    const order = ['Missing', 'Partial', 'Full', 'N/A'];
    const next = order[(order.indexOf(row.radicle) + 1) % order.length];
    try { await apiPost({ action: 'upsert_parity_row', domain_id: domId, row_id: rowId, radicle: next }); showToast(`Radicle -> ${next}`); } catch (err) { showToast(err.message); }
  }));
}

function renderAll() { renderSidebar(); renderPage(); }

function navigate(pageId) {
  currentPageId = pageId;
  stepFilter = 'all';
  if (window.location.hash !== '#' + pageId) window.location.hash = pageId;
  renderAll();
  window.scrollTo({ top: 0, behavior: 'instant' });
}

document.getElementById('searchInput').addEventListener('input', e => {
  searchTerm = e.target.value.trim().toLowerCase();
  renderAll();
});
document.getElementById('filterRow').querySelectorAll('.f-pill').forEach(btn => {
  btn.addEventListener('click', () => {
    activeFilter = btn.dataset.filter;
    document.getElementById('filterRow').querySelectorAll('.f-pill').forEach(b => b.classList.toggle('active', b === btn));
    renderSidebar();
  });
});
async function runLiveSync(btn) {
  const orig = btn ? btn.textContent : '';
  if (btn) { btn.disabled = true; btn.textContent = 'Syncing...'; }
  try {
    const res = await apiPost({ action: 'sync_live', max_prs: 200, auto_promote: false });
    const rep = (res && res.sync_report) || {};
    showToast(`Synced ${(rep.fetched_prs && (rep.fetched_prs.engine + rep.fetched_prs.radicle)) || 0} PRs (+${rep.links_added || 0} links, ${(rep.live_check_counts && rep.live_check_counts.verified_live) || 0} verified in CodeGraph)`);
  } catch (err) {
    showToast(err.message);
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = orig; }
  }
}

document.getElementById('syncLiveBtn').addEventListener('click', e => runLiveSync(e.currentTarget));
document.getElementById('addSubBtn').addEventListener('click', () => openSubsystemModal(null));
document.getElementById('addGrpBtn').addEventListener('click', async () => {
  const name = prompt('New sidebar group name:');
  if (!name || !name.trim()) return;
  try { await apiPost({ action: 'manage_group', op: 'add', name: name.trim() }); showToast('Group added'); } catch (err) { showToast(err.message); }
});
document.getElementById('editMetaBtn').addEventListener('click', openMetaModal);
document.getElementById('changelogBtn').addEventListener('click', openChangelogModal);
document.getElementById('modalBack').addEventListener('click', e => { if (e.target.id === 'modalBack') closeModal(); });
window.addEventListener('hashchange', () => {
  const h = (window.location.hash || '').replace(/^#/, '').trim();
  if (STATE && (STATE.pages || []).some(p => p.id === h)) { currentPageId = h; stepFilter = 'all'; renderAll(); }
});

(async function init() {
  try {
    STATE = await apiGet('/review/api/runtime');
    const h = (window.location.hash || '').replace(/^#/, '').trim();
    if (h && (STATE.pages || []).some(p => p.id === h)) currentPageId = h;
    renderAll();
    setInterval(async () => {
      if (document.hidden || document.getElementById('modalBack').classList.contains('open')) return;
      try {
        const fresh = await apiGet('/review/api/runtime');
        const oldAt = (STATE && STATE.meta && STATE.meta.updated_at) || '';
        const newAt = (fresh && fresh.meta && fresh.meta.updated_at) || '';
        if (newAt && newAt !== oldAt) {
          STATE = fresh;
          renderAll();
        }
      } catch (_e) {}
    }, 30000);
  } catch (err) {
    document.getElementById('pageRoot').innerHTML = `<div class="panel accent-gap">Failed to load runtime audit: ${esc(err.message)}</div>`;
  }
})();
</script>
</body>
</html>
"""
    return html.replace("__CAN_EDIT__", "true" if can_edit else "false").replace("__SHARED_MARKDOWN_JS__", _shared_markdown_js())
