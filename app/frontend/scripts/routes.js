/* Page addresses. #goals the Goals page, #codegraphs the Code graphs page, #settings opens the first Settings section, #settings/<section> one section, #learning/<section> one part of the Learning page,
   #run/<owner>/<repo>/<number>/<model> the live progress of one review,
   #review/<owner>/<repo>/<number>/<model>[/<finding>] one review with that finding in view (the GitHub summary comment links each finding here). Each has its own address, so it can be linked, survives a reload and works with the browser's Back button. */
const PAGES = [
  { id: "settings", root: () => ST.root, btn: () => ST.btn, open: r => openSettings(r.sub), close: closeSettings,
    usable: () => canSeeSettings(),
    leave: () => {
      if (!settingsDirty()) return true;
      toast("You have unsaved settings. Save or discard them first.", "warn");
      history.replaceState(null, "", subHash("settings", ST.sub));
      return false;
    },
    toggle: () => (pageIsOpen(PAGE_BY_ID.settings) ? (PAGE_BY_ID.settings.leave() ? leavePage() : undefined) : go("#settings")) },
  { id: "learning", root: () => LP.root, btn: () => LP.btn, open: r => openLearning(r.sub), close: closeLearning,
    enter: () => { if (LP.root.hidden && (ROUTED.once || !ST.root.hidden)) learningBack(!ST.root.hidden ? subHash("settings", ST.sub) : ""); } },
  { id: "logs", root: () => LG.root, btn: () => LG.btn, open: r => openLogs(r.sub), close: closeLogs, back: logsBack },
  { id: "chat", group: "chat", root: () => CH.root, btn: () => CH.btn, open: r => openChat(r.sub), close: closeChat,
    active: () => !CH.root.hidden && CH.view !== "docs" && CH.view !== "memory" },
  { id: "docs", group: "chat", root: () => CH.root, btn: () => CH.docsBtn, open: r => openDocs(r.sub),
    active: () => !CH.root.hidden && CH.view === "docs" },
  { id: "brain", group: "chat", root: () => CH.root, nav: false, open: r => openBrain(r.sub),
    active: () => !CH.root.hidden && CH.view === "memory" },
  { id: "doc", group: "chat", special: true, root: () => CH.root, open: r => openDocById(r.docId) },
  { id: "ready", nav: false, root: () => RD.root, btn: () => RD.btn, open: () => openReady(), close: closeReady },
  { id: "goals", root: () => GL.root, btn: () => GL.btn, open: r => openGoals(r.sub, r.detailTab), close: closeGoals },
  { id: "codegraphs", root: () => CG.root, btn: () => CG.btn, open: () => openGraphs(), close: closeGraphs },
  { id: "audits", root: () => AU.root, btn: () => AU.btn, open: r => openAudits(r.sub), close: closeAudits },
  { id: "changelog", root: () => CL.root, btn: () => CL.btn, open: r => openChangelog(r.sub), close: closeChangelog },
  { id: "mission", root: () => MC.root, btn: () => MC.btn, open: r => openMission(r.sub), close: closeMission },
  { id: "run", special: true, root: () => LV.root, open: r => openLive(r), close: closeLive },
];
const PAGE_BY_ID = Object.fromEntries(PAGES.map(p => [p.id, p]));
const PAGE_ADDRESS = new RegExp("^#(" + PAGES.filter(p => !p.special).map(p => p.id).join("|") + ")(?:/([a-z0-9-]+))?$");

function pageVisible(p) {
  const root = p.root();
  return !!root && !root.hidden;
}
function pageIsOpen(p) { return p.active ? p.active() : pageVisible(p); }
function togglePage(p) { return pageIsOpen(p) ? (p.back ? p.back() : leavePage()) : go("#" + p.id); }

function route() {
  const run = /^#run\/([\w.-]+\/[\w.-]+)\/(\d{1,9})\/(\w+)$/.exec(location.hash);
  if (run) return { page: "run", sub: "", repo: run[1], number: Number(run[2]), model: run[3] };
  const rev = /^#review\/([\w.-]+\/[\w.-]+)\/(\d{1,9})\/(\w+)(?:\/(F\d{1,9}))?$/.exec(location.hash);
  if (rev) return { page: "review", sub: "", repo: rev[1], number: Number(rev[2]), model: rev[3], finding: rev[4] || "" };
  const doc = /^#doc\/([a-zA-Z0-9_-]{4,64})$/.exec(location.hash);
  if (doc) return { page: "doc", sub: "", docId: doc[1] };
  const goal = /^#goals\/([a-zA-Z0-9_-]{1,64})(?:\/(milestones|projection|graph))?$/.exec(location.hash);
  if (goal) return { page: "goals", sub: goal[1], detailTab: goal[2] || "" };
  const hist = /^#history(?:\/(attention|failing-ci|merged|reviews))?$/.exec(location.hash);
  if (hist) return { page: "history", sub: hist[1] || "" };
  const m = PAGE_ADDRESS.exec(location.hash);
  return m ? { page: m[1], sub: m[2] || "" } : { page: "", sub: "" };
}
const subHash = (page, sub) => "#" + page + (sub ? "/" + sub : "");
let lastHash = "";  // the address before the current one, so the Logs page's Back can return to Settings or Learning
function go(hash) { if (location.hash === hash) applyRoute(); else location.hash = hash; }
function leavePage() {
  if (!route().page) return applyRoute();
  history.pushState(null, "", location.pathname + location.search);
  applyRoute();
}
const ROUTED = { once: false };
function applyRoute() {
  const r = route();
  const current = PAGE_BY_ID[r.page] || null;
  // Learning opened from Settings (its tab there) goes back to that Settings section; opened from the pull request list, back to the list.
  // A reload straight onto Learning keeps what was remembered for this tab.
  if (current && current.usable && !current.usable()) {
    // Settings is the owner's alone. Before the first load nobody is known yet, so the address waits for it (syncSettingsAccess).
    if (!S.loaded) return;
    history.replaceState(null, "", location.pathname + location.search);
    return applyRoute();
  }
  if (current && current.enter) current.enter(r);
  ROUTED.once = true;
  if (r.page && r.page !== "history" && H.on) showHistory(false);
  const currentKey = current ? current.group || current.id : "";
  for (const p of PAGES) {
    if (!p.close || (p.group || p.id) === currentKey || !pageVisible(p)) continue;
    if (p.leave && !p.leave()) return;
    p.close(r.page === "");
  }
  if (current) current.open(r);
  else if (r.page === "history") showHistory(true, r.sub);
  else if (r.page === "review") return openReviewRoute(r);
  queueBtn.setAttribute("aria-pressed", String(!r.page && !H.on));
  lastHash = location.hash;
}
// A row of tabs across the top of a page, one per section. Each is a link to that section's own address.
function tabStrip(label, sections, current, hrefOf) {
  return el("nav", { class: "sptabs", "aria-label": label },
    ...sections.map(x => el("a", { href: hrefOf(x), "aria-current": x.id === current ? "page" : null, dataset: { fid: "tab-" + x.id }, text: x.title })));
}

// A review link opens the pull request list with that review in the drawer. The address is cleared at once: the drawer is not a page of its own,
// so Back and a reload go to the list. Before the first list has loaded the link waits for it (state-refresh.js calls applyRoute again).
function openReviewRoute(r) {
  const pr = byKey.get(r.repo + "#" + r.number);
  if (!pr && !S.loaded) return;
  history.replaceState(null, "", location.pathname + location.search);
  lastHash = "";
  queueBtn.setAttribute("aria-pressed", String(!H.on));
  if (!pr) { toast(`${r.repo} #${r.number} is not in the list of open pull requests.`, "warn"); return; }
  S.focusFinding = r.finding ? { model: r.model, id: r.finding } : null;
  openDrawer(pr, null, r.model);
}
