/* Wiring */
function init() {
  for (const [k, label, f] of LEDGER) {
    const n = el("span", { class: "n", text: "–" });
    const b = el("button", { class: "cell", type: "button", dataset: { k }, "aria-pressed": "false", on: { click: () => { S.status = (f === "blocked" ? inBlocked(S.status) : f === "done" ? inDone(S.status) : S.status === f) ? "all" : f; statusEl.value = S.status; persist(); renderStats(); renderTable(); } } }, n, el("span", { class: "l", text: label }));
    statEls[k] = { n, b };
    statsEl.append(b);
  }
  $("#queueSearch").append(icon("search"));
  put(refreshEl, icon("refresh"), "Refresh");
  put(ST.btn, icon("sliders"), "Settings");
  put(D.close, icon("close"));
  paintThemeBtn();
  syncBatch();
  statusEl.value = S.status; sortEl.value = S.sort; reviewedEl.value = S.reviewed; hideEl.checked = S.hideDrafts;

  refreshEl.addEventListener("click", () => load(true));
  queueBtn.addEventListener("click", () => {
    if (!ST.root.hidden && settingsDirty()) { toast("You have unsaved settings. Save or discard them first.", "warn"); return; }
    if (route().page) leavePage();
    if (H.on) showHistory(false);
    qEl.focus();
  });
  resetFiltersEl.addEventListener("click", clearFilters);
  clearSelectionEl.addEventListener("click", () => {
    S.selected.clear();
    renderTable();
    if (!selAll.disabled) selAll.focus();
    else qEl.focus();
  });
  for (const page of PAGES) {
    const btn = page.btn && page.btn();
    if (btn) btn.addEventListener("click", () => (page.toggle ? page.toggle() : togglePage(page)));
  }
  window.addEventListener("hashchange", applyRoute);
  document.addEventListener("visibilitychange", () => {
    clearTimeout(timer); clearTimeout(LV.timer); clearTimeout(CG.timer); clearTimeout(AU.timer);
    if (document.hidden) return;
    load(false);
    pollLive();
    if (!CG.root.hidden) loadGraphs();
    if (!AU.root.hidden) loadAllAudits();
  });
  window.addEventListener("beforeunload", e => {
    if (!settingsDirty() && !noteDirty()) return;
    e.preventDefault();
    e.returnValue = "";
  });
  UP.btn.addEventListener("click", () => toggleUsage());
  themeEl.addEventListener("click", () => {
    const next = effectiveTheme() === "dark" ? "light" : "dark";
    document.documentElement.setAttribute("data-theme", next);
    prefs.theme = next; savePrefs(); paintThemeBtn();
  });
  batchModelEl.addEventListener("change", () => { S.batch.model = batchModelEl.value; updateSelectionUi(); });
  batchEffortEl.addEventListener("change", () => { S.batch.effort = batchEffortEl.value; });
  const searchQueue = debounce(renderTable, 150);
  qEl.addEventListener("input", () => { S.q = qEl.value; searchQueue(); });
  authorEl.addEventListener("change", () => { S.author = authorEl.value; persist(); renderTable(); });
  statusEl.addEventListener("change", () => { S.status = statusEl.value; persist(); renderStats(); renderTable(); });
  reviewedEl.addEventListener("change", () => { S.reviewed = reviewedEl.value; persist(); renderStats(); renderTable(); });
  sortEl.addEventListener("change", () => { S.sort = sortEl.value; persist(); renderTable(); });
  hideEl.addEventListener("change", () => { S.hideDrafts = hideEl.checked; persist(); renderTable(); });
  reposEl.addEventListener("change", () => {
    S.repo = reposEl.value; persist(); renderTable();
  });
  selAll.addEventListener("change", () => {
    for (const p of S.view) { if (selAll.checked) S.selected.add(keyOf(p)); else S.selected.delete(keyOf(p)); }
    renderTable();
  });
  reviewSelEl.addEventListener("click", runSelected);
  if (reviewAllEl) reviewAllEl.addEventListener("click", runAllVisible);
  rowsEl.addEventListener("click", e => {
    const tr = e.target.closest("tr[data-key]");
    if (!tr) return;
    const pr = byKey.get(tr.dataset.key);
    if (!pr) return;
    const b = e.target.closest("[data-act]");
    if (!b) { if (!e.target.closest("a,button,input,select")) setCursor(tr.dataset.key, false); return; }
    if (b.disabled) return;
    const act = b.dataset.act;
    if (act === "open") toggleChip(pr, b.dataset.model, b);
    else if (act === "ci") openCiDrawer(pr, b);
    else if (act === "run") runOne(pr, modelFor(pr), effortFor(pr));
    else if (act === "live") go(liveHash(pr.repo, pr.number, b.dataset.model || modelFor(pr)));
    else if (act === "cancel") cancelOne(pr, b.dataset.model || modelFor(pr));
    else if (act === "options") openRunMenu(pr, b);
  });
  rowsEl.addEventListener("change", e => {
    const cb = e.target.closest('input[data-act="sel"]');
    if (cb) { toggleSel(cb.closest("tr").dataset.key, cb.checked); return; }
  });
  $("#tablewrap").addEventListener("scroll", () => closeEffortMenu(false), { passive: true });
  window.addEventListener("resize", () => { closeEffortMenu(false); if (!UP.root.hidden) positionUsage(); });
  EM.root.addEventListener("keydown", e => {
    if (e.key === "Tab") { closeEffortMenu(true); return; }
    if (!["ArrowUp", "ArrowDown", "Home", "End"].includes(e.key)) return;
    const items = [...EM.root.querySelectorAll("button")], n = items.length;
    if (!n) return;
    const i = items.indexOf(document.activeElement);
    const next = e.key === "Home" ? 0 : e.key === "End" ? n - 1 :
      i < 0 ? 0 : (i + (e.key === "ArrowUp" ? n - 1 : 1)) % n;
    e.preventDefault();
    items[next].focus();
  });
  document.addEventListener("pointerdown", e => {
    if (!EM.root.hidden && !EM.root.contains(e.target) && !(EM.trigger && EM.trigger.contains(e.target))) closeEffortMenu(false);
    if (!UP.root.hidden && !UP.root.contains(e.target) && !UP.btn.contains(e.target)) toggleUsage(false);
  });
  D.close.addEventListener("click", closeDrawer);
  D.scrim.addEventListener("click", () => { closeDrawer(); closeHist(); closeCiDrawer(); });
  H.close.addEventListener("click", closeHist);
  if (CI.close) { put(CI.close, icon("close")); CI.close.addEventListener("click", closeCiDrawer); }
  if (CI.refresh) CI.refresh.addEventListener("click", () => loadCiDrawer(true));
  H.btn.addEventListener("click", () => {
    if (!ST.root.hidden && settingsDirty()) { toast("You have unsaved settings. Save or discard them first.", "warn"); return; }
    showHistory(!H.on);
  });
  H.q.addEventListener("input", debounce(renderHistory, 150));
  for (const x of [H.repo, H.type, H.model, H.replaced]) x.addEventListener("change", renderHistory);
  D.run.addEventListener("click", async () => {
    const pr = drawerPr();
    if (!pr) return;
    if (isExternalModel(S.drawer.model)) {
      const originDrawer = S.drawer, originModel = S.drawer.model;
      D.run.disabled = true;
      D.run.textContent = "Syncing…";
      try {
        const res = await apiSyncCodeRabbit({ repo: pr.repo, number: pr.number });
        toast(`CodeRabbit synced: ${num(res.count) || 0} inline comment${res.count === 1 ? "" : "s"}.`, "ok");
        await load();
        if (S.drawer === originDrawer && S.drawer.model === originModel) loadDrawer(drawerPr() || pr);
      } catch (e) { toast("Could not sync CodeRabbit: " + plain(e.message) + ".", "bad"); }
      if (S.drawer === originDrawer) {
        const curPr = drawerPr() || pr;
        const curEntry = reviewsOf(curPr).find(r => r.model === S.drawer.model) || null;
        renderDrawerHead(curPr, curEntry, S.drawer.data);
      }
      return;
    }
    const entry = reviewsOf(pr).find(r => r.model === S.drawer.model);
    runOne(pr, entry ? entry.model : modelFor(pr), (entry && entry.effort) || effortFor(pr));
  });
  D.post.addEventListener("click", () => { const pr = drawerPr(); if (pr && S.drawer.model) postReview(pr, S.drawer.model); });
  D.tabs.addEventListener("click", e => {
    const b = e.target.closest("button[data-model]"), pr = drawerPr();
    if (!b || !pr || b.dataset.model === S.drawer.model) return;
    S.drawer.model = b.dataset.model;
    loadDrawer(pr);
    const nb = D.tabs.querySelector(`[aria-selected="true"]`);
    if (nb) nb.focus();
  });
  D.tabs.addEventListener("keydown", e => {
    if (e.key !== "ArrowRight" && e.key !== "ArrowLeft") return;
    const tabs = [...D.tabs.querySelectorAll("button[data-model]")], i = tabs.indexOf(document.activeElement);
    if (i < 0) return;
    e.preventDefault();
    tabs[(i + (e.key === "ArrowRight" ? 1 : tabs.length - 1)) % tabs.length].click();
  });
  document.addEventListener("keydown", e => {
    const modal = H.open ? H.drawer : S.drawer ? D.root : null;
    if (modal && e.key === "Tab") {
      const items = [...modal.querySelectorAll('a[href], button, input, select, textarea, [tabindex]')]
        .filter(x => !x.disabled && x.tabIndex >= 0 && x.getClientRects().length);
      const first = items[0], last = items[items.length - 1], active = document.activeElement;
      if (!first || !items.includes(active) || active === (e.shiftKey ? first : last)) {
        e.preventDefault();
        (e.shiftKey ? last || (H.open ? H.close : D.close) : first || (H.open ? H.close : D.close)).focus();
      }
      return;
    }
    if (e.ctrlKey || e.metaKey || e.altKey) return;
    const t = e.target instanceof Element ? e.target : document.body;
    if (!EM.root.hidden && EM.root.contains(t) && (e.key === "ArrowDown" || e.key === "ArrowUp" || e.key === "Home" || e.key === "End")) {
      const items = [...EM.root.querySelectorAll("button")], i = items.indexOf(t), n = items.length;
      if (!n) return;
      e.preventDefault();
      const j = e.key === "Home" ? 0 : e.key === "End" ? n - 1 : (i + (e.key === "ArrowDown" ? 1 : n - 1)) % n;
      items[j].focus();
      return;
    }
    if (e.key === "Tab" && !EM.root.hidden && EM.root.contains(t)) { closeEffortMenu(false); return; }
    if (e.key === "Escape") {
      if (!UP.root.hidden) { e.preventDefault(); toggleUsage(false); UP.btn.focus(); return; }
      if (!EM.root.hidden) { e.preventDefault(); closeEffortMenu(true); }
      else if (!ST.root.hidden) { if (!t.closest("textarea,select")) { e.preventDefault(); tryCloseSettings(); } }
      else if (!LG.root.hidden) { if (!t.closest("input,textarea,select")) { e.preventDefault(); logsBack(); } }
      else if (!RD.root.hidden) { if (!t.closest("input,textarea,select")) { e.preventDefault(); leavePage(); } }
      else if (!CG.root.hidden) { if (!t.closest("input,textarea,select")) { e.preventDefault(); leavePage(); } }
      else if (!GL.root.hidden) { if (t.type === "checkbox" || !t.closest("input,textarea,select")) { e.preventDefault(); leavePage(); } }
      else if (CI.open) { e.preventDefault(); closeCiDrawer(); }
      else if (H.open) { e.preventDefault(); closeHist(); }
      else if (S.drawer) { e.preventDefault(); closeDrawer(); }
      else if (t === qEl) { if (qEl.value) { qEl.value = ""; S.q = ""; renderTable(); } else qEl.blur(); }
      return;
    }
    if ($("#tablewrap").hidden || S.drawer || H.open || e.repeat || t.closest('input:not([type="checkbox"]),textarea,select,[contenteditable],[role="menu"],[role="dialog"]')) return;
    if (e.key === "/") { e.preventDefault(); qEl.focus(); qEl.select(); }
    else if (e.key === "j" || e.key === "k") { e.preventDefault(); moveCursor(e.key === "j" ? 1 : -1); }
    else if (e.key === "Enter") {
      if (t.closest("button,a,input,select,textarea")) return;
      const pr = S.view.find(p => keyOf(p) === S.cursor);
      if (pr) { e.preventDefault(); openDrawer(pr, null, pickModel(pr)); }
    } else if (e.key === "x" && S.view.some(p => keyOf(p) === S.cursor)) toggleSel(S.cursor, !S.selected.has(S.cursor));
  });
  setInterval(() => {
    for (const t of document.querySelectorAll("time[data-ms]")) t.textContent = rel(Number(t.dataset.ms));
  }, 30000);
  // Running clocks: the Run cell of a running review, and the elapsed time and current stage on the live page.
  setInterval(() => { for (const t of document.querySelectorAll("[data-since]")) t.textContent = clock(srvNow() - Number(t.dataset.since)); }, 1000);

  if (!hydrateCachedState()) renderAll();
  load(false);
  applyRoute();
}
init();
