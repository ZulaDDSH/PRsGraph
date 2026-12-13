/* Changelog (#changelog) & Features/MCP Tools Directory (#changelog/features) with top-bar dropdown. */
const CL = {
  root: $("#changelog"),
  btn: $("#changelogBtn"),
  items: [],
  loaded: false,
  error: "",
  q: "",
  cat: "all",
  allExpanded: false,
  mode: "changelog",
  features: null,
  featLoaded: false,
  featError: "",
  featQ: "",
  featTab: "platform",
  featAccess: "all",
  featGroup: "all",
  prevHist: false,
  menu: null,
};

const CL_LABELS = { feature: "Feature", security: "Security", performance: "Performance", fix: "Fix" };
const CL_COLORS = { feature: "#58a6ff", security: "#f0b429", performance: "#34d399", fix: "#c084fc" };
const CL_ACCESS = {
  read: { label: "Read-only", cls: "is-read" },
  member: { label: "Member Write", cls: "is-member" },
  director: { label: "Director / Owner", cls: "is-dir" },
  owner: { label: "Owner Only", cls: "is-owner" },
};

function closeChangelogMenu() {
  if (CL.menu) {
    CL.menu.hidden = true;
    if (CL.btn) CL.btn.setAttribute("aria-expanded", "false");
  }
}

function ensureChangelogMenu() {
  if (CL.menu) return CL.menu;
  const menu = el("div", { class: "cl-menu", role: "menu", hidden: true },
    el("button", {
      class: "cl-menu-item",
      type: "button",
      role: "menuitem",
      on: { click: () => { closeChangelogMenu(); go("#changelog"); } },
    }, el("strong", { text: "Changelog" }), el("span", { class: "cl-menu-sub", text: "Recent updates, fixes & releases" })),
    el("button", {
      class: "cl-menu-item",
      type: "button",
      role: "menuitem",
      on: { click: () => { closeChangelogMenu(); go("#changelog/features"); } },
    }, el("strong", { text: "Features & MCP Tools" }), el("span", { class: "cl-menu-sub", text: "Every website feature & live MCP tools" })));
  document.body.append(menu);
  document.addEventListener("pointerdown", e => {
    if (!menu.hidden && !menu.contains(e.target) && !(CL.btn && CL.btn.contains(e.target))) closeChangelogMenu();
  });
  document.addEventListener("keydown", e => {
    if (e.key === "Escape" && !menu.hidden) closeChangelogMenu();
  });
  CL.menu = menu;
  return menu;
}

function toggleChangelogMenu() {
  const menu = ensureChangelogMenu();
  if (!menu.hidden) { closeChangelogMenu(); return; }
  const rect = CL.btn.getBoundingClientRect();
  menu.style.top = Math.round(rect.bottom + 6) + "px";
  menu.style.left = Math.max(8, Math.min(window.innerWidth - 260, Math.round(rect.left))) + "px";
  menu.hidden = false;
  CL.btn.setAttribute("aria-expanded", "true");
}

async function loadChangelog() {
  try {
    const r = DEMO
      ? { ok: true, body: { items: [{ sha: "demo001", date: new Date().toISOString(), author: "Nomad", subject: "Add Changelog & Features view", pr: 306, category: "feature" }] } }
      : await call("/review/api/changelog");
    if (!r.ok) throw new Error(s(r.body && r.body.error) || ("HTTP " + r.status));
    CL.items = Array.isArray(r.body.items) ? r.body.items : [];
    CL.error = "";
    CL.loaded = true;
  } catch (e) {
    CL.error = "Could not load changelog: " + plain(e.message) + ".";
  }
  paintChangelog();
}

async function loadFeaturesCatalog() {
  try {
    const r = DEMO
      ? { ok: true, body: { platform_features: [{ id: "demo", title: "Demo Features", summary: "Demo mode catalog", items: ["PR Reviews", "Goals", "Code Graphs", "Mission Control"] }], mcp_tools: [{ name: "review_list_prs", group: "PR Reviews", access: "read", description: "List open pull requests.", params: [] }], total_mcp_tools: 1 } }
      : await call("/review/api/features");
    if (!r.ok) throw new Error(s(r.body && r.body.error) || ("HTTP " + r.status));
    CL.features = r.body;
    CL.featError = "";
    CL.featLoaded = true;
  } catch (e) {
    CL.featError = "Could not load features catalog: " + plain(e.message) + ".";
  }
  paintChangelog();
}

function renderChangelogBody() {
  const q = CL.q.trim().toLowerCase();
  const filtered = (CL.items || []).filter(it => {
    if (CL.cat !== "all" && it.category !== CL.cat) return false;
    if (q && !(`${it.subject} ${it.author} ${it.sha} ${it.pr || ""}`.toLowerCase().includes(q))) return false;
    return true;
  });

  const groups = new Map();
  for (const it of filtered) {
    const day = s(it.date).slice(0, 10) || "Recent";
    if (!groups.has(day)) groups.set(day, []);
    groups.get(day).push(it);
  }

  const counts = { all: (CL.items || []).length, feature: 0, security: 0, performance: 0, fix: 0 };
  for (const it of (CL.items || [])) if (counts[it.category] !== undefined) counts[it.category]++;

  const header = el("div", { class: "ch-head", style: { marginBottom: "14px" } },
    el("div", null,
      el("h2", { id: "clTitle", tabIndex: -1, text: `Changelog (${filtered.length})` }),
      el("div", { class: "ch-sub", text: "Recent updates, features, security hardening, and fixes grouped by date" })),
    el("div", { class: "ch-row", style: { flexWrap: "wrap", gap: "8px" } },
      el("div", { class: "ch-tabs" },
        el("button", { class: "ch-tab", type: "button", "aria-pressed": "true", text: "Changelog", on: { click: () => go("#changelog") } }),
        el("button", { class: "ch-tab", type: "button", "aria-pressed": "false", text: "Features & MCP Tools", on: { click: () => go("#changelog/features") } })),
      el("button", { class: "btn", type: "button", text: "Refresh", on: { click: loadChangelog } }),
      el("button", { class: "btn", type: "button", text: "Back", on: { click: leavePage } })));

  const filterBar = el("div", { class: "cl-filterbar" },
    el("input", { type: "search", placeholder: "Search changes, PR #, author…", value: CL.q, style: { padding: "5px 9px", width: "240px" },
      on: { input: e => { CL.q = e.currentTarget.value; paintChangelog(); } } }),
    el("div", { class: "ch-tabs" },
      ...[["all", `All (${counts.all})`], ["feature", `Features (${counts.feature})`], ["security", `Security (${counts.security})`], ["performance", `Performance (${counts.performance})`], ["fix", `Fixes (${counts.fix})`]].map(([k, lbl]) =>
        el("button", { class: "ch-tab", type: "button", "aria-pressed": String(CL.cat === k), text: lbl,
          on: { click: () => { CL.cat = k; paintChangelog(); } } }))),
    el("button", { class: "btn sm", type: "button", text: CL.allExpanded ? "Collapse all" : "Expand all",
      on: { click: () => { CL.allExpanded = !CL.allExpanded; paintChangelog(); } } }));

  const dayList = [...groups.entries()];
  const body = CL.error
    ? el("div", { class: "ch-empty", text: CL.error })
    : !filtered.length
      ? el("div", { class: "ch-empty", text: CL.loaded ? "No matching changelog entries." : "Loading changelog…" })
      : el("div", { style: { display: "flex", flexDirection: "column", gap: "10px" } },
          ...dayList.map(([day, rows], idx) => {
            const open = CL.allExpanded || Boolean(q) || CL.cat !== "all" || idx === 0;
            const catSummary = {};
            for (const r of rows) catSummary[r.category] = (catSummary[r.category] || 0) + 1;
            const summaryPills = Object.entries(catSummary).map(([k, n]) => {
              const c = CL_COLORS[k] || "#9c9684";
              return el("span", { class: "ch-tag", style: { borderColor: c, color: c }, text: `${n} ${CL_LABELS[k] || k}` });
            });
            return el("details", { class: "ch-card cl-day", open },
              el("summary", { class: "ch-card-head cl-day-sum" },
                el("strong", { text: day }),
                el("div", { class: "ch-row", style: { gap: "6px", flexWrap: "wrap" } },
                  ...summaryPills,
                  el("span", { class: "ch-tag", text: `${rows.length} total` }))),
              el("div", { class: "ch-rows" }, ...rows.map(it => {
                const c = CL_COLORS[it.category] || "#9c9684";
                return el("div", { class: "ch-row-item" },
                  el("div", { class: "ch-row-main" },
                    el("div", { class: "ch-row-title", style: { display: "flex", alignItems: "center", gap: "8px", flexWrap: "wrap" } },
                      el("span", { class: "ch-tag", style: { borderColor: c, color: c }, text: CL_LABELS[it.category] || it.category }),
                      el("span", { text: it.subject }),
                      it.pr ? el("a", { href: `https://github.com/example-org/PR-Review-System/pull/${it.pr}`, target: "_blank", rel: "noopener", text: `#${it.pr}` }) : null),
                    el("div", { class: "ch-row-meta", text: `${it.sha} · ${it.author} · ${rel(Date.parse(it.date) || Date.now())}` })));
              })));
          }));

  return [header, filterBar, body];
}

const CL_SECTION_HASH = {
  reviews: "",
  history_ready: "#history",
  goals: "#goals",
  codegraphs: "#codegraphs",
  docs_chat: "#docs",
  mission: "#mission",
  learning_admin: "#learning",
};

function clCleanDesc(desc) {
  return s(desc).replace(/^WRITE\s*\([^)]*\)\s*:\s*/i, "").replace(/^READ\s*\([^)]*\)\s*:\s*/i, "").trim();
}

function clCopyText(text, label) {
  if (!navigator.clipboard) return;
  navigator.clipboard.writeText(text).then(() => toast(`Copied ${label}.`, "ok")).catch(() => {});
}

function renderFeaturesBody() {
  const data = CL.features || {};
  const sections = Array.isArray(data.platform_features) ? data.platform_features : [];
  const tools = Array.isArray(data.mcp_tools) ? data.mcp_tools : [];
  const q = CL.featQ.trim().toLowerCase();
  const mcpUrl = `${location.origin}/review/mcp`;

  const topbar = el("div", { class: "ref-head" },
    el("div", { class: "ref-head-left" },
      el("div", { class: "ref-eyebrow", text: "PLATFORM & API REFERENCE" }),
      el("h2", { id: "clTitle", tabIndex: -1, text: CL.featTab === "mcp" ? "MCP Tool Reference" : "Platform Capabilities" }),
      el("p", { class: "ref-sub", text: CL.featTab === "mcp"
        ? "Live JSON-RPC 2.0 tool schema exposed by this server over HTTPS and Stdio."
        : "Every module across PR Reviews, Goals, Code Graphs, Docs Vault, Chat, and Mission Control." })),
    el("div", { class: "ref-head-right" },
      el("button", { class: "ref-endpoint", type: "button", title: "Copy MCP endpoint URL",
        on: { click: () => clCopyText(mcpUrl, "MCP endpoint URL") } },
        el("span", { class: "ref-ep-dot", "aria-hidden": "true" }),
        el("code", { text: "/review/mcp" }),
        el("span", { class: "ref-ep-copy", text: "Copy" })),
      el("button", { class: "btn sm", type: "button", text: "Changelog", on: { click: () => go("#changelog") } }),
      el("button", { class: "btn sm", type: "button", text: "← Back", on: { click: leavePage } })));

  const toolbar = el("div", { class: "ref-bar" },
    el("div", { class: "ref-seg", role: "tablist", "aria-label": "Reference view" },
      el("button", { class: "ref-seg-btn", type: "button", role: "tab", "aria-selected": String(CL.featTab === "platform"),
        text: `Platform (${sections.reduce((a, x) => a + (x.items || []).length, 0)})`,
        on: { click: () => { CL.featTab = "platform"; CL.featGroup = "all"; paintChangelog(); } } }),
      el("button", { class: "ref-seg-btn", type: "button", role: "tab", "aria-selected": String(CL.featTab === "mcp"),
        text: `MCP Tools (${tools.length})`,
        on: { click: () => { CL.featTab = "mcp"; CL.featGroup = "all"; paintChangelog(); } } })),
    CL.featTab === "mcp" ? el("div", { class: "ref-access-pills" },
      ...[["all", "All"], ["read", "Read"], ["member", "Member Write"], ["admin", "Owner / Director"]].map(([k, lbl]) =>
        el("button", { class: "gl-fpill", type: "button", "aria-pressed": String(CL.featAccess === k), text: lbl,
          on: { click: () => { CL.featAccess = k; paintChangelog(); } } }))) : null,
    el("input", { class: "ref-search", type: "search",
      placeholder: CL.featTab === "mcp" ? "Filter tools or parameters…" : "Filter capabilities…",
      value: CL.featQ,
      on: { input: e => { CL.featQ = e.currentTarget.value; paintChangelog(); } } }));

  if (CL.featError) return [el("div", { class: "ref-shell" }, topbar, toolbar, el("div", { class: "ch-empty", text: CL.featError }))];
  if (!CL.featLoaded) return [el("div", { class: "ref-shell" }, topbar, toolbar, el("div", { class: "ch-empty", text: "Loading platform reference…" }))];

  if (CL.featTab === "platform") {
    const filteredSecs = sections.map(sec => {
      const items = (sec.items || []).filter(it => !q || `${sec.title} ${sec.summary} ${it}`.toLowerCase().includes(q));
      return { ...sec, items };
    }).filter(sec => sec.items.length);

    const rail = el("aside", { class: "ref-rail", "aria-label": "Platform sections" },
      el("div", { class: "ref-rail-lbl", text: "Modules" }),
      el("button", { class: "ref-rail-btn" + (CL.featGroup === "all" ? " is-on" : ""), type: "button",
        on: { click: () => { CL.featGroup = "all"; paintChangelog(); } } },
        el("span", { text: "All modules" }), el("span", { class: "ref-rail-n", text: String(filteredSecs.length) })),
      ...filteredSecs.map(sec => el("button", {
        class: "ref-rail-btn" + (CL.featGroup === sec.id ? " is-on" : ""),
        type: "button",
        on: { click: () => { CL.featGroup = sec.id; paintChangelog(); } },
      }, el("span", { text: sec.title }), el("span", { class: "ref-rail-n", text: String(sec.items.length) }))));

    const shownSecs = CL.featGroup === "all" ? filteredSecs : filteredSecs.filter(sec => sec.id === CL.featGroup);
    const main = el("div", { class: "ref-main" },
      !shownSecs.length
        ? el("div", { class: "ch-empty", text: "No capabilities match your search." })
        : el("div", { class: "ref-sec-stack" }, ...shownSecs.map((sec, i) => {
            const idxNum = String(sections.findIndex(x => x.id === sec.id) + 1).padStart(2, "0");
            const hash = CL_SECTION_HASH[sec.id];
            return el("section", { class: "ref-section" },
              el("div", { class: "ref-sec-head" },
                el("div", null,
                  el("div", { class: "ref-sec-kicker", text: `${idxNum} · ${sec.title.toUpperCase()}` }),
                  el("p", { class: "ref-sec-desc", text: sec.summary })),
                hash !== undefined ? el("button", { class: "btn sm", type: "button", text: "Open →",
                  on: { click: () => (hash ? go(hash) : leavePage()) } }) : null),
              el("div", { class: "ref-cap-grid" }, ...sec.items.map(raw => {
                const colon = raw.indexOf(":");
                const hasLead = colon > 0 && colon < 44;
                const lead = hasLead ? raw.slice(0, colon) : "";
                const rest = hasLead ? raw.slice(colon + 1).trim() : raw;
                return el("div", { class: "ref-cap-row" },
                  el("span", { class: "ref-cap-dot", "aria-hidden": "true" }),
                  el("div", { class: "ref-cap-txt" },
                    lead ? el("strong", { text: lead + " — " }) : null,
                    el("span", { text: rest })));
              })));
          })));

    return [el("div", { class: "ref-shell" }, topbar, toolbar, el("div", { class: "ref-layout" }, rail, main))];
  }

  // MCP Tools API Reference tab
  const matched = tools.filter(t => {
    if (CL.featAccess === "read" && t.access !== "read") return false;
    if (CL.featAccess === "member" && t.access !== "member") return false;
    if (CL.featAccess === "admin" && t.access !== "owner" && t.access !== "director") return false;
    if (q && !`${t.name} ${t.group} ${t.description} ${(t.params || []).map(p => p.name).join(" ")}`.toLowerCase().includes(q)) return false;
    return true;
  });

  const groups = new Map();
  for (const t of matched) {
    if (!groups.has(t.group)) groups.set(t.group, []);
    groups.get(t.group).push(t);
  }
  const groupList = [...groups.entries()];
  if (CL.featGroup !== "all" && !groups.has(CL.featGroup)) CL.featGroup = "all";

  const rail = el("aside", { class: "ref-rail", "aria-label": "MCP tool namespaces" },
    el("div", { class: "ref-rail-lbl", text: "Namespaces" }),
    el("button", { class: "ref-rail-btn" + (CL.featGroup === "all" ? " is-on" : ""), type: "button",
      on: { click: () => { CL.featGroup = "all"; paintChangelog(); } } },
      el("span", { text: "All tools" }), el("span", { class: "ref-rail-n", text: String(matched.length) })),
    ...groupList.map(([grp, list]) => el("button", {
      class: "ref-rail-btn" + (CL.featGroup === grp ? " is-on" : ""),
      type: "button",
      on: { click: () => { CL.featGroup = grp; paintChangelog(); } },
    }, el("span", { text: grp }), el("span", { class: "ref-rail-n", text: String(list.length) }))));

  const shownGroups = CL.featGroup === "all" ? groupList : groupList.filter(([g]) => g === CL.featGroup);
  const main = el("div", { class: "ref-main" },
    !shownGroups.length
      ? el("div", { class: "ch-empty", text: "No MCP tools match your filter." })
      : el("div", { class: "ref-sec-stack" }, ...shownGroups.map(([grp, list]) =>
          el("section", { class: "ref-section" },
            el("div", { class: "ref-sec-head" },
              el("div", { class: "ref-sec-kicker", text: `${grp.toUpperCase()} (${list.length})` })),
            el("div", { class: "ref-table-wrap" },
              el("table", { class: "ref-table" },
                el("thead", null, el("tr", null,
                  el("th", { text: "Tool" }),
                  el("th", { text: "Access" }),
                  el("th", { text: "Description" }),
                  el("th", { text: "Parameters" }))),
                el("tbody", null, ...list.map(t => {
                  const acc = CL_ACCESS[t.access] || CL_ACCESS.read;
                  const params = Array.isArray(t.params) ? t.params : [];
                  return el("tr", null,
                    el("td", { class: "ref-td-tool" },
                      el("button", { class: "ref-tool-copy", type: "button", title: "Copy tool name",
                        on: { click: () => clCopyText(t.name, t.name) } },
                        el("code", { text: t.name }))),
                    el("td", { class: "ref-td-acc" },
                      el("span", { class: "ref-acc " + acc.cls },
                        el("span", { class: "ref-acc-dot", "aria-hidden": "true" }),
                        el("span", { text: acc.label }))),
                    el("td", { class: "ref-td-desc", text: clCleanDesc(t.description) }),
                    el("td", { class: "ref-td-params" },
                      params.length
                        ? el("div", { class: "ref-param-list" }, ...params.map(p =>
                            el("code", { class: "ref-param" + (p.required ? " is-req" : ""), text: p.required ? `${p.name}*` : p.name })))
                        : el("span", { class: "ref-none", text: "—" })));
                }))))))));

  return [el("div", { class: "ref-shell" }, topbar, toolbar, el("div", { class: "ref-layout" }, rail, main))];
}

function paintChangelog() {
  if (CL.root.hidden) return;
  const content = CL.mode === "features" ? renderFeaturesBody() : renderChangelogBody();
  put(CL.root, el("div", { class: "ch-shell ch-shell-wide" }, ...content));
}

function openChangelog(sub) {
  CL.mode = sub === "features" ? "features" : "changelog";
  closeChangelogMenu();
  const first = CL.root.hidden;
  if (first) {
    closeEffortMenu(false);
    if (S.drawer) closeDrawer();
    CL.prevHist = H.on;
    if (H.on) { closeHist(); H.bar.hidden = H.wrap.hidden = true; }
    for (const id of ["notices", "stats"]) { const n = document.getElementById(id); if (n) n.hidden = true; }
    document.querySelector(".toolbar:not(#histbar)").hidden = true;
    $("#tablewrap").hidden = true;
    CL.root.hidden = false;
    CL.btn.setAttribute("aria-pressed", "true");
  }
  paintChangelog();
  if (CL.mode === "features") {
    if (!CL.featLoaded) loadFeaturesCatalog();
  } else {
    if (!CL.loaded) loadChangelog();
  }
}

function closeChangelog(refocus) {
  closeChangelogMenu();
  if (CL.root.hidden) return;
  CL.root.hidden = true;
  CL.btn.setAttribute("aria-pressed", "false");
  showHistory(CL.prevHist);
  if (refocus) CL.btn.focus();
}

if (CL.btn) {
  CL.btn.setAttribute("aria-haspopup", "menu");
  CL.btn.setAttribute("aria-expanded", "false");
  CL.btn.onclick = () => toggleChangelogMenu();
}
