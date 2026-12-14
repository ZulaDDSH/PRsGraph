const AU = {
  root: $("#audits"), btn: $("#auditsBtn"), parts: null, timer: 0, seq: 0, prevHist: false,
  tab: "radicle", repo: "", scope: "", cat: "all", q: "", limit: 150, repos: [], reports: {}, errors: {}, loading: {},
};

const AUDIT_TABS = [
  { id: "radicle", title: "Radicle real data", endpoint: "/review/api/radicle-audit", fast: true,
    desc: "Scans C# product code for direct Fallout 4 file reads, hardcoded Fallout 4 gameplay rules, string-matched game data, and unwired parity systems that bypass Radicle.Interop.",
    fixLabel: "Replace with", tone: "" },
  { id: "doorways", title: "Doorways", endpoint: "/review/api/doorway-audit", fast: true,
    desc: "Enforces example-repo doorways: IRecordReader / RadicleRecordReader for record queries, PlayRecordAccess for locked runtime reads, Ba2ExtractorService / TextureService for archives, and IEngineServices for Core/Simulation/Ui.",
    fixLabel: "Route through", tone: "" },
  { id: "fo4ide", title: "FO4IDE Boundary", endpoint: "/review/api/fo4ide-boundary-audit", fast: true,
    desc: "Enforces that FO4IDE (PluginEditTool/web/src and PluginEditTool/native) stays a thin frontend layer and all real Fallout 4 binary, subrecord, schema, and domain logic lives in Radicle.",
    fixLabel: "Move to Radicle", tone: "" },
  { id: "boundaries", title: "Wrapper / API boundaries", endpoint: "/review/api/boundary-audit", fast: true,
    desc: "Checks for native P/Invoke bypasses, direct host OS/IO/HTTP calls outside service wrappers, direct Radicle FFI bypasses, custom .pr-review/api-boundaries.json rules, and unwrapped RadicleNative exports in example-tools.",
    fixLabel: "Use instead", tone: "" },
  { id: "spaghetti", title: "Spaghetti & coupling", endpoint: "/review/api/spaghetti-audit", fast: true,
    desc: "Finds deeply nested blocks (5+ levels), giant or overly complex functions, god files, and tangled circular coupling across production code.",
    fixLabel: "Refactor", tone: "warn" },
  { id: "bloat", title: "Dead code & bloat", endpoint: "/review/api/bloat-audit", fast: true,
    desc: "Finds orphan unreferenced files, large commented-out code blocks, dead-code suppressions, duplicated code blocks, leftover stubs, and trivial files.",
    fixLabel: "Clean up", tone: "warn" },
  { id: "oneoff", title: "One-off fixes", endpoint: "/review/api/oneoff-audit", fast: false,
    desc: "Uses Claude to find code hard-coded to one character, item, quest, or record ID where every case should work. Takes several minutes and uses the configured Claude plan.",
    fixLabel: "Guidance", tone: "info" },
];
const AUDIT_BY_ID = Object.fromEntries(AUDIT_TABS.map(t => [t.id, t]));
const AUDIT_PRESETS = [
  ["Whole repository", ""],
  ["opencw/scripts", "opencw/scripts"],
  ["opencw/OpenCw.Simulation", "opencw/OpenCw.Simulation"],
  ["opencw/OpenCw.Ui", "opencw/OpenCw.Ui"],
  ["opencw/Services", "opencw/Services"],
  ["PluginEditTool/native", "PluginEditTool/native"],
  ["PluginEditTool/rust-host", "PluginEditTool/rust-host"],
  ["PluginEditTool/web/src", "PluginEditTool/web/src"],
  ["Radicle", "Radicle"],
];

function auditRepos() {
  const fromCg = Array.isArray(CG.data?.repos) ? CG.data.repos : [];
  if (fromCg.length) return fromCg;
  const r = S.settings?.repos;
  if (r && typeof r === "object") {
    const all = [...(Array.isArray(r.server) ? r.server : []), ...(Array.isArray(r.added) ? r.added : [])];
    if (all.length) return [...new Set(all)];
  }
  return [...new Set((S.prs || []).map(p => p.repo).filter(Boolean))];
}

function buildAuditsPage() {
  const repoSel = el("select", { id: "auRepo", "aria-label": "Repository to audit", on: { change: () => { AU.repo = repoSel.value; AU.cat = "all"; AU.q = ""; AU.limit = 150; AU.parts.searchIn.value = ""; loadAllAudits(); } } });
  const scopeIn = el("input", { id: "auScope", type: "text", maxLength: 300, placeholder: "Whole repository (e.g. opencw/scripts)", "aria-label": "Optional folder to audit", on: { input: () => { AU.scope = scopeIn.value; } } });
  const runBtn = el("button", { class: "btn primary", type: "button", text: "Run audit", on: { click: () => runAuditTab(AU.tab) } });
  const runAllBtn = el("button", { class: "btn", type: "button", text: "Run all fast audits", title: "Run Radicle, Doorways, Wrapper/API boundaries, and Spaghetti audits in one shared checkout", on: { click: runAllFastAudits } });
  const exportAllLink = el("a", { class: "btn", href: "#", download: "", text: "Export all (.md)", title: "Download all five audit reports combined as Markdown", hidden: true });
  const tabsHost = el("nav", { class: "au-tabs", "aria-label": "Audit tools" });
  const presets = el("div", { class: "au-presets" }, ...AUDIT_PRESETS.map(([label, path]) =>
    el("button", { class: "au-preset", type: "button", text: label, on: { click: () => { AU.scope = path; scopeIn.value = path; runAuditTab(AU.tab); } } })));
  const headBox = el("div");
  const kpiBox = el("div");
  const pillsBox = el("div", { class: "au-pills" });
  const searchIn = el("input", { class: "au-search", type: "search", placeholder: "Filter by file, rule, or message…", "aria-label": "Filter audit findings",
    on: { input: e => { AU.q = e.target.value; AU.limit = 150; paintAuditResults(); } } });
  const copyBtn = el("button", { class: "btn sm", type: "button", text: "Copy list", on: { click: copyCurrentAudit } });
  const exportLink = el("a", { class: "btn sm", href: "#", download: "", text: "Download .md", title: "Download this audit report as Markdown" });
  const toolbar = el("div", { class: "au-toolbar", hidden: true }, pillsBox, el("div", { class: "au-toolbar-right" }, searchIn, copyBtn, exportLink));
  const resultsBox = el("div");
  AU.parts = { repoSel, scopeIn, runBtn, runAllBtn, exportAllLink, tabsHost, headBox, kpiBox, pillsBox, searchIn, copyBtn, exportLink, toolbar, resultsBox };
  put(AU.root, el("div", { class: "au-shell" },
    el("header", { class: "au-topbar" },
      el("div", { class: "au-topbar-title" },
        el("h2", { id: "auTitle", tabIndex: -1, text: "Audits" }),
        el("p", { text: "Whole-repository checks for Radicle data, doorways, API boundaries, spaghetti code, and one-off fixes." })),
      el("div", { class: "au-controls" },
        el("div", { class: "au-field au-field-repo" }, el("label", { htmlFor: "auRepo", text: "Repository" }), repoSel),
        el("div", { class: "au-field au-field-scope" }, el("label", { htmlFor: "auScope", text: "Folder (optional)" }), scopeIn),
        el("div", { class: "au-actions" }, runBtn, runAllBtn, exportAllLink,
          el("a", { class: "btn", href: "#codegraphs", text: "Code graphs →" }),
          el("button", { class: "btn", type: "button", text: "← Back", on: { click: leavePage } })))),
    el("div", { class: "au-workspace" },
      el("aside", { class: "au-sidebar" },
        el("div", { class: "au-side-card" }, el("div", { class: "au-side-label", text: "Audit suites" }), tabsHost),
        el("div", { class: "au-side-card" }, el("div", { class: "au-side-label", text: "Quick folder scopes" }), presets)),
      el("main", { class: "au-main" },
        el("section", { class: "au-panel", "aria-live": "polite" }, headBox, kpiBox, toolbar, resultsBox)))));
}

function syncAuditRepos() {
  if (!AU.parts) return;
  const names = auditRepos();
  if (!names.length) return;
  const sig = names.join("\n");
  if (sig !== AU.repos.join("\n")) {
    AU.repos = names;
    const preferred = names.includes(AU.repo) ? AU.repo : (names.find(n => n.toLowerCase() === "example-org/example-repo") || names[0]);
    AU.repo = preferred;
    put(AU.parts.repoSel, ...names.map(name => el("option", { value: name, text: name })));
    AU.parts.repoSel.value = preferred;
  }
}

async function fetchAuditTab(tabId, seq) {
  const tab = AUDIT_BY_ID[tabId];
  if (!tab || !AU.repo) return;
  if (DEMO) { AU.errors[tabId] = "Demo mode does not run live server audits."; AU.loading[tabId] = false; paintAudits(); return; }
  AU.loading[tabId] = true;
  try {
    const r = await call(tab.endpoint + "?" + new URLSearchParams({ repo: AU.repo }));
    if (seq !== AU.seq) return;
    if (!r.ok) throw new Error(s(r.body?.error) || "HTTP " + r.status);
    AU.reports[tabId] = r.body.report || null;
    AU.errors[tabId] = "";
  } catch (e) {
    if (seq !== AU.seq) return;
    AU.errors[tabId] = "Could not load audit: " + plain(e.message) + ".";
  } finally {
    if (seq === AU.seq) {
      AU.loading[tabId] = false;
      paintAudits();
    }
  }
}

async function loadAllAudits() {
  clearTimeout(AU.timer);
  syncAuditRepos();
  if (!AU.repo && !DEMO) {
    try { const r = await call("/review/api/graphs"); if (r.ok && r.body) { CG.data = r.body; syncAuditRepos(); } } catch {}
  }
  if (!AU.repo) { paintAudits(); return; }
  const seq = ++AU.seq;
  paintAudits();
  const ordered = [AU.tab, ...AUDIT_TABS.map(t => t.id).filter(id => id !== AU.tab)];
  await Promise.all(ordered.map(id => fetchAuditTab(id, seq)));
  if (seq !== AU.seq || AU.root.hidden) return;
  scheduleAuditPoll();
}

async function pollRunningAudits() {
  if (AU.root.hidden || document.hidden || DEMO || !AU.repo) return scheduleAuditPoll();
  const runningIds = AUDIT_TABS.filter(t => AU.reports[t.id]?.status === "running").map(t => t.id);
  if (!runningIds.length) return;
  const seq = AU.seq;
  await Promise.all(runningIds.map(id => fetchAuditTab(id, seq)));
  scheduleAuditPoll();
}

async function runAuditTab(tabId) {
  const tab = AUDIT_BY_ID[tabId];
  if (!tab || !AU.repo) return;
  if (DEMO) { toast("Demo mode does not run live server audits.", "warn"); return; }
  AU.errors[tabId] = "";
  if (AU.parts) AU.parts.runBtn.disabled = true;
  try {
    const r = await postJson(tab.endpoint, { repo: AU.repo, scope: AU.scope.trim() }, AbortSignal.timeout(120000));
    AU.reports[tabId] = r.report || null;
    AU.cat = "all";
    AU.limit = 150;
    toast(`Started ${tab.title} audit on ${AU.repo}.`, "ok");
  } catch (e) {
    AU.errors[tabId] = "Could not start audit: " + plain(e.message) + ".";
  }
  paintAudits();
  scheduleAuditPoll();
}

async function runAllFastAudits() {
  if (!AU.repo) return;
  if (DEMO) { toast("Demo mode does not run live server audits.", "warn"); return; }
  if (AU.parts) AU.parts.runAllBtn.disabled = true;
  try {
    const r = await postJson("/review/api/audits/run-all", { repo: AU.repo, scope: AU.scope.trim() }, AbortSignal.timeout(120000));
    if (r.reports && typeof r.reports === "object") {
      for (const [id, rep] of Object.entries(r.reports)) {
        AU.reports[id] = rep;
        AU.errors[id] = "";
      }
    }
    AU.cat = "all";
    AU.limit = 150;
    toast(`Started all fast audits on ${AU.repo} (single shared checkout).`, "ok");
  } catch (e) {
    toast("Could not start batch audits: " + plain(e.message) + ".", "warn");
  }
  paintAudits();
  scheduleAuditPoll();
}

function scheduleAuditPoll() {
  clearTimeout(AU.timer);
  const anyRunning = AUDIT_TABS.some(t => AU.reports[t.id]?.status === "running");
  if (!anyRunning || AU.root.hidden) return;
  AU.timer = setTimeout(pollRunningAudits, 1500);
}

function auditStatusClasses(tabId) {
  const rep = AU.reports[tabId];
  if (!rep) return { dot: "", badge: "", text: AU.loading[tabId] ? "…" : "–" };
  if (rep.status === "running") return { dot: "is-run", badge: "is-run", text: "…" };
  if (rep.status === "failed") return { dot: "has-hits", badge: "has-hits", text: "!" };
  const n = (rep.findings || []).length;
  return { dot: n ? "has-hits" : "is-clean", badge: n ? "has-hits" : "is-clean", text: String(n) };
}

function paintAuditTabs() {
  put(AU.parts.tabsHost, ...AUDIT_TABS.map(t => {
    const st = auditStatusClasses(t.id);
    return el("a", {
      class: "au-tab",
      href: subHash("audits", t.id),
      "aria-current": t.id === AU.tab ? "page" : null,
      on: { click: e => { e.preventDefault(); AU.tab = t.id; AU.cat = "all"; AU.q = ""; AU.limit = 150; AU.parts.searchIn.value = ""; history.replaceState(null, "", subHash("audits", t.id)); paintAudits(); } },
    },
    el("span", { class: "au-tab-meta" }, el("span", { class: "au-dot " + st.dot }), el("span", { class: "au-tab-name", text: t.title })),
    el("span", { class: "au-tab-count " + st.badge, text: st.text }));
  }));
}

function findingText(tab, f) {
  if (tab.id === "oneoff") return { cat: "one-off", exp: `${JSON.stringify(f.value)} — ${f.reason || ""}`, fix: "" };
  return { cat: f.category || tab.id, exp: f.explanation || f.reason || "", fix: f.replacement || "" };
}

function filteredFindings(tab, rep) {
  const all = Array.isArray(rep?.findings) ? rep.findings : [];
  const needle = AU.q.trim().toLowerCase();
  return all.filter(f => {
    const t = findingText(tab, f);
    if (AU.cat !== "all" && t.cat !== AU.cat) return false;
    if (!needle) return true;
    return `${f.path}:${f.line} ${t.cat} ${t.exp} ${t.fix}`.toLowerCase().includes(needle);
  });
}

async function copyCurrentAudit() {
  const tab = AUDIT_BY_ID[AU.tab] || AUDIT_TABS[0];
  const rep = AU.reports[tab.id];
  const shown = filteredFindings(tab, rep);
  if (!shown.length) return;
  const lines = shown.map(f => {
    const t = findingText(tab, f);
    return `- ${f.path}:${f.line} [${t.cat}] ${t.exp}` + (t.fix ? ` -> ${t.fix}` : "");
  });
  try {
    await navigator.clipboard.writeText(lines.join("\n"));
    toast(`Copied ${shown.length} finding${shown.length === 1 ? "" : "s"}.`, "ok");
  } catch {
    toast("Clipboard blocked.", "warn");
  }
}

function paintAuditResults() {
  if (!AU.parts || AU.root.hidden) return;
  const tab = AUDIT_BY_ID[AU.tab] || AUDIT_TABS[0];
  const rep = AU.reports[tab.id] || null;
  if (!AU.repo || !rep || rep.status === "running") {
    AU.parts.toolbar.hidden = true;
    return;
  }
  const allFindings = Array.isArray(rep.findings) ? rep.findings : [];
  const cats = {};
  for (const f of allFindings) {
    const c = findingText(tab, f).cat;
    cats[c] = (cats[c] || 0) + 1;
  }
  if (AU.cat !== "all" && !cats[AU.cat]) AU.cat = "all";
  const shown = filteredFindings(tab, rep);
  const catEntries = Object.entries(cats).sort((a, b) => b[1] - a[1]);
  const pill = (id, label, count) => el("button", { class: "au-pill", type: "button", "aria-pressed": String(AU.cat === id),
    on: { click: () => { AU.cat = id; AU.limit = 150; paintAuditResults(); } } }, label, el("span", { class: "n", text: String(count) }));
  put(AU.parts.pillsBox, pill("all", "All", allFindings.length), ...catEntries.map(([c, n]) => pill(c, c, n)));
  AU.parts.copyBtn.hidden = !shown.length;
  AU.parts.copyBtn.textContent = `Copy list (${shown.length})`;
  const exportParams = new URLSearchParams({ repo: AU.repo, suite: tab.id, cat: AU.cat || "all" });
  if (AU.q.trim()) exportParams.set("q", AU.q.trim());
  AU.parts.exportLink.href = "/review/api/audits/export?" + exportParams;
  AU.parts.exportLink.hidden = DEMO;
  AU.parts.toolbar.hidden = false;

  if (!shown.length) {
    put(AU.parts.resultsBox, el("div", { class: "au-empty" },
      el("b", { text: allFindings.length ? "No findings match your filter" : "All clear — zero findings" }),
      el("p", { text: allFindings.length ? "Clear the search or category pill to see all findings." : `No ${tab.title.toLowerCase()} issues were detected in ${rep.scope || "this repository"}.` })));
    return;
  }
  const slice = shown.slice(0, AU.limit);
  const more = shown.length > slice.length
    ? el("div", { class: "au-more" },
      el("span", { text: `Showing ${slice.length} of ${shown.length} matching findings` }),
      el("button", { class: "btn sm", type: "button", text: "Show all", on: { click: () => { AU.limit = shown.length; paintAuditResults(); } } }))
    : null;
  put(AU.parts.resultsBox, el("div", { class: "au-table-wrap" },
    el("table", { class: "au-table" },
      el("thead", null, el("tr", null,
        el("th", { class: "au-col-loc", text: "Location" }),
        el("th", { class: "au-col-cat", text: "Category" }),
        el("th", { class: "au-col-exp", text: "Finding" }),
        el("th", { class: "au-col-fix", text: tab.fixLabel }))),
      el("tbody", null, ...slice.map(f => {
        const t = findingText(tab, f);
        return el("tr", null,
          el("td", { class: "au-col-loc" }, el("code", { class: "au-loc", text: `${f.path}:${f.line}` })),
          el("td", { class: "au-col-cat" }, el("span", { class: "au-cat " + tab.tone, text: t.cat })),
          el("td", { class: "au-col-exp", text: t.exp }),
          el("td", { class: "au-col-fix", text: t.fix || "—" }));
      }))),
    more));
}

function paintAudits() {
  if (!AU.parts || AU.root.hidden) return;
  syncAuditRepos();
  paintAuditTabs();
  const tab = AUDIT_BY_ID[AU.tab] || AUDIT_TABS[0];
  const rep = AU.reports[tab.id] || null;
  const err = AU.errors[tab.id] || "";
  const isRunning = rep?.status === "running";
  AU.parts.runBtn.disabled = !AU.repo || isRunning;
  AU.parts.runBtn.textContent = isRunning ? "Running…" : `Run ${tab.title.toLowerCase()}`;
  AU.parts.runAllBtn.disabled = !AU.repo || AUDIT_TABS.filter(t => t.fast).some(t => AU.reports[t.id]?.status === "running");
  AU.parts.exportAllLink.hidden = DEMO || !AU.repo;
  if (AU.repo) AU.parts.exportAllLink.href = "/review/api/audits/export?" + new URLSearchParams({ repo: AU.repo, suite: "all" });

  put(AU.parts.headBox,
    el("div", { class: "au-panel-head" },
      el("div", null, el("h3", { class: "au-panel-title", text: tab.title }), el("p", { class: "au-panel-desc", text: tab.desc }))),
    err ? el("div", { class: "callout warn", text: err }) : null,
    rep?.error ? el("div", { class: "callout bad", text: rep.error }) : null);

  if (!AU.repo) {
    put(AU.parts.kpiBox);
    AU.parts.toolbar.hidden = true;
    put(AU.parts.resultsBox, el("div", { class: "au-empty" }, el("b", { text: "No repositories configured yet" }), el("p", { text: "Add a repository in Settings → Repositories to run audits." })));
    return;
  }
  if (!rep) {
    put(AU.parts.kpiBox);
    AU.parts.toolbar.hidden = true;
    put(AU.parts.resultsBox, el("div", { class: "au-empty" },
      el("b", { text: AU.loading[tab.id] ? `Loading ${tab.title.toLowerCase()}…` : `No ${tab.title.toLowerCase()} report yet for ${AU.repo}` }),
      el("p", { text: AU.loading[tab.id] ? "Reading the latest saved audit from the server." : "Click Run audit above or pick a folder scope on the left." })));
    return;
  }

  const allFindings = Array.isArray(rep.findings) ? rep.findings : [];
  const statusCls = rep.status === "running" ? "warn" : rep.status === "failed" ? "bad" : allFindings.length ? "bad" : "ok";
  const statusLabel = rep.status === "running" ? "Running…" : rep.status === "failed" ? "Failed" : allFindings.length ? `${allFindings.length} finding${allFindings.length === 1 ? "" : "s"}` : "Clean";
  const scannedVal = rep.files_scanned !== undefined ? String(rep.files_scanned) : (rep.read !== undefined ? `${rep.read}/${rep.literals}` : "–");
  const scannedLabel = rep.files_scanned !== undefined ? "Files scanned" : "Literals read";

  put(AU.parts.kpiBox, el("div", { class: "au-kpis" },
    el("div", { class: "au-kpi" }, el("span", { class: "au-kpi-label", text: "Status" }), el("span", { class: "au-kpi-val " + statusCls, text: statusLabel })),
    el("div", { class: "au-kpi" }, el("span", { class: "au-kpi-label", text: scannedLabel }), el("span", { class: "au-kpi-val", text: scannedVal })),
    el("div", { class: "au-kpi" }, el("span", { class: "au-kpi-label", text: "Scope" }), el("span", { class: "au-kpi-val mono", text: rep.scope || "Whole repository" })),
    el("div", { class: "au-kpi" }, el("span", { class: "au-kpi-label", text: "Commit" }), el("span", { class: "au-kpi-val mono", text: rep.sha ? s(rep.sha).slice(0, 12) : "—" }))));

  if (rep.status === "running") {
    AU.parts.toolbar.hidden = true;
    put(AU.parts.resultsBox, el("div", { class: "au-empty" },
      el("b", { text: `Scanning ${AU.repo}…` }),
      el("p", { text: "Checking out the repository and scanning files. Results appear automatically as each suite finishes." })));
    return;
  }
  paintAuditResults();
}

function openAudits(sub) {
  if (sub && AUDIT_BY_ID[sub]) AU.tab = sub;
  if (!AU.root.hidden) { paintAudits(); return; }
  closeEffortMenu(false);
  if (S.drawer) closeDrawer();
  AU.prevHist = H.on;
  if (H.on) { closeHist(); H.bar.hidden = H.wrap.hidden = true; }
  for (const id of ["notices", "stats"]) { const n = document.getElementById(id); if (n) n.hidden = true; }
  document.querySelector(".toolbar:not(#histbar)").hidden = true;
  $("#tablewrap").hidden = true;
  AU.root.hidden = false;
  AU.btn.setAttribute("aria-pressed", "true");
  if (!AU.parts) buildAuditsPage();
  syncAuditRepos();
  paintAudits();
  loadAllAudits();
  AU.root.scrollTop = 0;
  AU.root.querySelector("h2").focus();
}

function closeAudits(refocus) {
  if (AU.root.hidden) return;
  clearTimeout(AU.timer);
  AU.root.hidden = true;
  AU.btn.setAttribute("aria-pressed", "false");
  if (route().page === "audits") history.replaceState(null, "", location.pathname + location.search);
  showHistory(AU.prevHist);
  if (refocus) AU.btn.focus();
}
