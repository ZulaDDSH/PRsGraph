/* History */
const H = { items: null, lowItems: null, lowCounts: null, more: false, error: "", on: false, bar: $("#histbar"), wrap: $("#histwrap"), btn: $("#histBtn"), rows: $("#hrows"), empty: $("#hempty"), count: $("#hcount"),
  drawer: $("#hdrawer"), title: $("#hdTitle"), sub: $("#hdSub"), body: $("#hdBody"), close: $("#hdClose"), q: $("#hq"), repo: $("#hrepo"), type: $("#htype"), model: $("#hmodel"), replaced: $("#hreplaced"), open: false, token: 0, opener: null, loading: false, seq: 0, notice: $("#histNotice") };
$("#histSearchWrap").append(icon("search"));
const historyRefresh = $("#histRefresh"), historyClear = $("#histClear"), historyReviewMerged = $("#histReviewMerged"), historyExportLow = $("#histExportLow");
const historyTabs = [...document.querySelectorAll("#histTabs .hist-tab")], historyAttentionN = $("#histAttentionN"), historyFailingCiN = $("#histFailingCiN"), historyLowN = $("#histLowN");
const historyMetrics = ["histShown", "histDone", "histFailed", "histReplaced"].map(id => document.getElementById(id));
const HIST_SUB_TO_TYPE = { "": "all", attention: "merged_attention", "failing-ci": "merged_failing_ci", merged: "merged", reviews: "review", "low-issues": "low_issues" };
const HIST_TYPE_TO_SUB = { all: "", merged_attention: "attention", merged_failing_ci: "failing-ci", merged: "merged", review: "reviews", low_issues: "low-issues" };
function syncHistoryHash() {
  if (!H.on) return;
  const sub = HIST_TYPE_TO_SUB[H.type.value] || "";
  const target = sub ? "#history/" + sub : "#history";
  if (location.hash !== target) history.replaceState(null, "", target);
}
historyRefresh.addEventListener("click", () => { if (!H.loading) loadHistory(); });
historyClear.addEventListener("click", () => {
  H.q.value = ""; H.repo.value = H.type.value = H.model.value = "all"; H.replaced.checked = true;
  syncHistoryHash(); renderHistory(); H.q.focus();
});
historyTabs.forEach(tab => tab.addEventListener("click", e => {
  e.preventDefault();
  const k = tab.dataset.htab;
  H.type.value = HIST_SUB_TO_TYPE[k] || "all";
  syncHistoryHash();
  renderHistory();
}));
H.type.addEventListener("change", () => syncHistoryHash());
function mergedFailingCi(i) { return !!i && i.type === "merged" && i.ci === "failing"; }
function mergedNeedsAttention(i) {
  if (!i || i.type !== "merged") return false;
  const by = Array.isArray(i.reviewers) ? i.reviewers : [];
  return !by.length || (Number(i.open_findings) || 0) > 0 || i.ci === "failing";
}
async function reviewMergedPr(repo, number, btn) {
  if (DEMO) { toast("Demo mode does not queue live reviews.", "warn"); return; }
  if (btn) { btn.disabled = true; btn.textContent = "Queuing…"; }
  try {
    const r = await postJson("/review/api/run", { repo, number, allow_merged: true });
    toast(r.queued ? `Queued post-merge review for ${shortRepo(repo)} #${number}.` : `${shortRepo(repo)} #${number} is already queued.`, "ok");
    if (btn) btn.textContent = "Queued";
  } catch (e) {
    toast("Could not queue post-merge review: " + plain(e.message) + ".", "warn");
    if (btn) { btn.disabled = false; btn.textContent = "Review"; }
  }
}
async function reviewUnreviewedMergedBatch() {
  if (DEMO) { toast("Demo mode does not queue live reviews.", "warn"); return; }
  const targets = (H.unreviewed || []).slice(0, 10).map(i => ({ repo: i.repo, number: i.number }));
  if (!targets.length) return;
  historyReviewMerged.disabled = true;
  try {
    const r = await postJson("/review/api/run", { items: targets, allow_merged: true });
    const q = (r.queued || []).length, sk = (r.skipped || []).length;
    toast(`Queued ${q} unreviewed merged PR${q === 1 ? "" : "s"}${sk ? ` (${sk} skipped)` : ""}.`, q ? "ok" : "warn");
  } catch (e) {
    toast("Could not queue merged PRs: " + plain(e.message) + ".", "warn");
  }
  historyReviewMerged.disabled = false;
}
if (historyReviewMerged) historyReviewMerged.addEventListener("click", reviewUnreviewedMergedBatch);
async function updateLowFindingStatus(item, status, btn) {
  if (DEMO) { toast("Demo mode does not update findings.", "warn"); return; }
  if (btn) btn.disabled = true;
  try {
    await postJson("/review/api/finding", { repo: item.repo, number: item.number, model: item.model, id: item.id, status });
    H.lowItems = (H.lowItems || []).filter(x => !(x.repo === item.repo && x.number === item.number && x.model === item.model && x.id === item.id));
    toast(`Marked ${item.id} on #${item.number} as ${status}.`, "ok");
    renderHistory();
  } catch (e) {
    toast("Could not update finding: " + plain(e.message) + ".", "warn");
    if (btn) btn.disabled = false;
  }
}
function exportLowFindingsMd() {
  const list = H.visibleLow || [];
  const lines = ["# Low Issue Board", "", `Total open low findings: ${list.length}`, ""];
  for (const x of list) {
    const loc = x.path ? (x.line ? `${x.path}:${x.line}` : x.path) : "(no file)";
    lines.push(`- [ ] **${shortRepo(x.repo)} #${x.number}** (${x.pr_state}) \`${loc}\` [${x.kind}] — ${x.title} (${x.id}, ${modelName(x.model)})`);
  }
  const blob = new Blob([lines.join("\n") + "\n"], { type: "text/markdown;charset=utf-8" });
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = "low-issue-board.md";
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(a.href), 1000);
}
if (historyExportLow) historyExportLow.addEventListener("click", exportLowFindingsMd);
const HTYPE = { merged: "Merged", review: "Review", describe: "Description", improve: "Suggestions", ask: "Question" };
function showHistory(on, sub) {
  if (S.drawer) closeDrawer();
  for (const p of PAGES) {
    if (p.close && pageVisible(p)) p.close(false);
  }
  if (!AU.root.hidden) { AU.root.hidden = true; AU.btn.setAttribute("aria-pressed", "false"); clearTimeout(AU.timer); }
  if (on && typeof sub === "string" && Object.prototype.hasOwnProperty.call(HIST_SUB_TO_TYPE, sub)) {
    H.type.value = HIST_SUB_TO_TYPE[sub];
  }
  H.on = on;
  for (const id of ["notices", "stats"]) { const n = document.getElementById(id); if (n) n.hidden = on; }
  document.querySelector(".toolbar:not(#histbar)").hidden = on;
  $("#tablewrap").hidden = on;
  H.bar.hidden = H.wrap.hidden = !on;
  H.btn.setAttribute("aria-pressed", String(on));
  queueBtn.setAttribute("aria-pressed", String(!on));
  if (!on) {
    closeHist();
    if (route().page === "history") history.replaceState(null, "", location.pathname + location.search);
  } else {
    syncHistoryHash();
    loadHistory();
  }
}
async function loadHistory() {
  const seq = ++H.seq;
  H.loading = true; H.error = ""; renderHistory();
  try {
    const [r, lr] = await Promise.all([apiHistory(), apiLowFindings().catch(() => ({ ok: false, body: {} }))]);
    if (seq !== H.seq) return;
    if (!r.ok) throw new Error(s(r.body.error) || "HTTP " + r.status);
    H.items = Array.isArray(r.body.items) ? r.body.items : [];
    H.lowItems = lr && lr.ok && Array.isArray(lr.body.items) ? lr.body.items : (H.lowItems || []);
    H.lowCounts = lr && lr.ok && lr.body.counts ? lr.body.counts : H.lowCounts;
    H.more = r.body.truncated === true;
    const keep = H.repo.value;
    put(H.repo, el("option", { value: "all", text: "All repositories" }), ...(r.body.repos || []).map(x => el("option", { value: x, text: shortRepo(x) })));
    H.repo.value = [...H.repo.options].some(o => o.value === keep) ? keep : "all";
    const models = [...new Set(H.items.map(i => i.model).filter(Boolean))], mk = H.model.value;
    put(H.model, el("option", { value: "all", text: "All models" }), ...models.map(m => el("option", { value: m, text: modelName(m) })));
    H.model.value = models.includes(mk) ? mk : "all";
  } catch (e) {
    if (seq !== H.seq) return;
    H.error = plain(e.message);
  }
  H.loading = false;
  renderHistory();
}
function renderHistory() {
  const q = H.q.value.trim().toLowerCase();
  const typeVal = H.type.value;
  const activeTab = HIST_TYPE_TO_SUB[typeVal] || "";
  historyTabs.forEach(t => t.setAttribute("aria-selected", String(t.dataset.htab === activeTab)));
  const totalAttention = (H.items || []).filter(i => (H.repo.value === "all" || i.repo === H.repo.value) && mergedNeedsAttention(i)).length;
  if (historyAttentionN) {
    historyAttentionN.textContent = String(totalAttention);
    historyAttentionN.className = "hist-tab-n" + (totalAttention ? " has-hits" : "");
  }
  const totalFailingCi = (H.items || []).filter(i => (H.repo.value === "all" || i.repo === H.repo.value) && mergedFailingCi(i)).length;
  if (historyFailingCiN) {
    historyFailingCiN.textContent = String(totalFailingCi);
    historyFailingCiN.className = "hist-tab-n" + (totalFailingCi ? " has-hits" : "");
  }
  const lowBase = (H.lowItems || []).filter(x => H.repo.value === "all" || x.repo === H.repo.value);
  if (historyLowN) {
    historyLowN.textContent = String(lowBase.length);
    historyLowN.className = "hist-tab-n" + (lowBase.length ? " has-hits" : "");
  }
  if (typeVal === "low_issues") {
    const lowList = lowBase.filter(x => (H.model.value === "all" || x.model === H.model.value)
      && (!q || s(x.title).toLowerCase().includes(q) || s(x.path).toLowerCase().includes(q) || s(x.pr_title).toLowerCase().includes(q) || ("#" + x.number).includes(q) || String(x.number) === q.replace(/^#/, "")));
    H.visibleLow = lowList;
    if (historyReviewMerged) historyReviewMerged.hidden = true;
    if (historyExportLow) historyExportLow.hidden = !lowList.length;
    const lc = H.lowCounts || { open: lowBase.length, resolved: 0, dismissed: 0 };
    const counts = [lowList.length, Number(lc.resolved) || 0, 0, Number(lc.dismissed) || 0];
    historyMetrics.forEach((node, idx) => { node.textContent = H.lowItems ? String(counts[idx]) : "–"; });
    historyClear.hidden = !q && H.repo.value === "all" && H.model.value === "all";
    historyRefresh.disabled = H.loading;
    H.count.textContent = H.lowItems ? `${lowList.length} open low finding${lowList.length === 1 ? "" : "s"} logged` : H.loading ? "Loading low issue board…" : "";
    put(H.rows, ...lowList.map(x => {
      const ms = toMs(x.at), url = safeUrl(x.pr_url);
      const loc = x.path ? (x.line ? `${x.path}:${x.line}` : x.path) : "";
      const fixBtn = !DEMO ? el("button", { class: "btn sm", type: "button", text: "Mark fixed", on: { click: e => updateLowFindingStatus(x, "resolved", e.currentTarget) } }) : null;
      const disBtn = !DEMO ? el("button", { class: "btn sm", type: "button", text: "Dismiss", on: { click: e => updateLowFindingStatus(x, "dismissed", e.currentTarget) } }) : null;
      const ghLink = url ? el("a", { class: "btn sm", href: url, target: "_blank", rel: "noopener noreferrer", text: "PR ↗" }) : null;
      return el("tr", { class: "hist-row" },
        el("td", { class: "hist-title" },
          el("div", { class: "hist-low-title", text: s(x.title) || "(untitled)" }),
          el("div", { class: "hist-meta" },
            el("span", { title: x.repo, text: shortRepo(x.repo) + " #" + x.number }),
            el("span", { class: "chip", text: x.pr_state || "open" }),
            el("span", { class: "chip", text: x.kind || "other" }),
            loc ? el("code", { text: loc }) : null)),
        el("td", { class: "hist-when" }, Number.isFinite(ms) && ms > 0 ? el("time", { dataset: { ms: String(ms) }, title: new Date(ms).toLocaleString(), text: rel(ms) }) : "—"),
        el("td", { class: "hist-model", text: modelName(x.model) + " · " + s(x.id) }),
        el("td", { class: "hist-result" }, el("div", { class: "hist-badges" }, el("span", { class: "badge neu", text: "Low" }))),
        el("td", { class: "hist-link" }, el("div", { class: "hist-acts" }, fixBtn, disBtn, ghLink)));
    }));
    H.notice.hidden = !H.error;
    H.empty.hidden = lowList.length > 0 || !!H.error;
    H.empty.textContent = H.loading ? "Loading low issue board…" : lowBase.length ? "No low findings match these filters." : "No open low findings logged yet.";
    return;
  }
  if (historyExportLow) historyExportLow.hidden = true;
  const list = (H.items || []).filter(i => (H.repo.value === "all" || i.repo === H.repo.value)
    && (typeVal === "all" || (typeVal === "merged_attention" ? mergedNeedsAttention(i) : typeVal === "merged_failing_ci" ? mergedFailingCi(i) : i.type === typeVal))
    && (H.model.value === "all" || i.model === H.model.value)
    && (H.replaced.checked || !i.replaced) && (!q || (s(i.title).toLowerCase().includes(q) || ("#" + i.number).includes(q) || String(i.number) === q.replace(/^#/, ""))));
  H.unreviewed = list.filter(mergedNeedsAttention);
  if (historyReviewMerged) {
    historyReviewMerged.hidden = DEMO || !H.unreviewed.length;
    historyReviewMerged.textContent = `Review needing attention (${Math.min(H.unreviewed.length, 10)}${H.unreviewed.length > 10 ? " of " + H.unreviewed.length : ""})`;
  }
  const counts = [list.length, list.filter(i => i.state !== "failed" && i.state !== "skipped").length, list.filter(i => i.state === "failed").length, list.filter(i => i.replaced).length];
  historyMetrics.forEach((node, i) => { node.textContent = H.items ? String(counts[i]) : "–"; });
  historyClear.hidden = !q && H.repo.value === "all" && H.type.value === "all" && H.model.value === "all" && H.replaced.checked;
  historyRefresh.disabled = H.loading;
  H.count.textContent = H.items ? `${list.length} of ${H.items.length} entries${H.more ? " (older entries are not listed)" : ""}` : H.loading ? "Loading history…" : "";
  put(H.rows, ...list.map(i => {
    const ms = toMs(i.finished), url = safeUrl(i.posted_url);
    const merged = i.type === "merged", by = Array.isArray(i.reviewers) ? i.reviewers : [], openN = Number(i.open_findings) || 0, ciBad = merged && i.ci === "failing";
    const ciNames = Array.isArray(i.ci_failed) && i.ci_failed.length ? "Failed checks: " + i.ci_failed.join(", ") : "Merged with failing CI";
    const needsAttn = merged && (!by.length || openN > 0 || ciBad);
    const result = el("div", { class: "hist-badges" }, el("span", { class: "badge " + (i.state === "failed" ? "bad" : i.state === "skipped" ? "neu" : "ok"), text: merged ? "Merged" : i.state === "failed" ? "Failed" : i.state === "skipped" ? "Skipped" : "Completed" }),
      ciBad ? el("span", { class: "badge bad", text: "CI failed", title: ciNames }) : null,
      merged && !by.length ? el("span", { class: "badge warn", text: "Not reviewed", title: "Merged without a review" }) : null,
      merged && openN > 0 ? el("span", { class: "badge bad", text: `${openN} unfixed`, title: "Merged while review findings were still open" }) : null,
      i.post_merge ? el("span", { class: "badge neu", text: "Post-merge", title: "Reviewed after merging" }) : null,
      i.post_merge && openN > 0 ? el("span", { class: "badge bad", text: `${openN} to fix` }) : null,
      i.replaced ? el("span", { class: "badge neu", text: "Replaced", title: "A later run of the same reviewer replaced this one" }) : null,
      i.complete === false ? el("span", { class: "badge warn", text: "Partial", title: "Not every file was covered" }) : null);
    const revItem = merged && i.review_id ? (H.items || []).find(x => x.id === i.review_id) : null;
    const viewBtn = revItem && openN > 0 ? el("button", { class: "btn sm", type: "button", text: "View issues", on: { click: e => openHist(revItem, e.currentTarget) } }) : null;
    const revBtn = needsAttn && !DEMO ? el("button", { class: "btn sm", type: "button", text: by.length ? "Re-review" : "Review", title: by.length ? "Run a post-merge review to re-check unfixed issues" : "Run a post-merge review on this unreviewed PR", on: { click: e => reviewMergedPr(i.repo, i.number, e.currentTarget) } }) : null;
    const ghLink = url ? el("a", { class: "btn sm", href: url, target: "_blank", rel: "noopener noreferrer", text: merged ? "PR ↗" : "Comment ↗" }) : el("span", { class: "hint", text: "Not posted" });
    return el("tr", { class: "hist-row" },
      el("td", { class: "hist-title" },
        merged && url ? el("a", { class: "linkbtn", href: url, target: "_blank", rel: "noopener noreferrer", text: s(i.title) || "(title not stored)" }) :
          el("button", { class: "linkbtn", type: "button", dataset: { historyId: s(i.id) }, text: s(i.title) || "(title not stored)", on: { click: e => openHist(i, e.currentTarget || e.target) } }),
        el("div", { class: "hist-meta" }, el("span", { title: i.repo, text: shortRepo(i.repo) + " #" + i.number }),
          el("span", { class: "chip", text: HTYPE[i.type] || s(i.type) }))),
      el("td", { class: "hist-when" }, Number.isFinite(ms) ? el("time", { dataset: { ms: String(ms) }, title: new Date(ms).toLocaleString(), text: rel(ms) }) : "—"),
      el("td", { class: "hist-model", text: merged ? (by.length ? by.map(modelName).join(", ") : "Not reviewed") + (i.author ? " · by " + s(i.author) : "") : modelName(i.model) + (i.effort ? " · " + effLabel(i.effort) : "") }),
      el("td", { class: "hist-result" }, result),
      el("td", { class: "hist-link" }, el("div", { class: "hist-acts" }, viewBtn, revBtn, ghLink)));
  }));
  H.notice.hidden = !H.error;
  put(H.notice, H.error ? el("span", { text: "Could not refresh History: " + H.error + (H.items ? ". Showing the last loaded results." : ".") }) : null,
    H.error ? el("button", { class: "btn sm", type: "button", text: "Retry", on: { click: loadHistory } }) : null);
  H.empty.hidden = list.length > 0 || !!H.error;
  H.empty.textContent = H.loading ? "Loading history…" : H.items?.length ? "No entries match these filters." : "No history yet. Reviews appear here as soon as they finish.";
}
async function openHist(i, opener) {
  const my = ++H.token;
  H.title.textContent = `${shortRepo(i.repo)} #${i.number}: ${s(i.title) || "(title not stored)"}`;
  H.sub.textContent = `${HTYPE[i.type] || i.type} · ${modelName(i.model)}${i.effort ? " · " + effLabel(i.effort) : ""} · commit ${s(i.sha).slice(0, 7)} · ${Number.isFinite(toMs(i.finished)) ? new Date(toMs(i.finished)).toLocaleString() : ""}`;
  put(H.body, el("div", { class: "pending" }, el("div", { class: "spinner" }), el("p", { text: "Loading…" })));
  H.opener = { node: opener, id: s(i.id) };
  H.drawer.classList.add("open"); D.scrim.classList.add("open"); H.drawer.setAttribute("aria-hidden", "false"); H.open = true;
  dashboardEl.inert = true;
  H.close.focus({ preventScroll: true });
  let r;
  try { r = await apiHistoryItem(i.id); } catch (e) { r = { ok: false, status: 0, body: { error: e.message } }; }
  if (my !== H.token || !H.open) return;
  const b = r.body || {}, wrap = el("div");
  if (!r.ok) wrap.append(el("div", { class: "callout bad", text: "Could not load it: " + (s(b.error) || "HTTP " + r.status) + "." }));
  else {
    if (i.replaced) wrap.append(el("div", { class: "callout", text: "A later run by the same reviewer on this commit replaced this one. It is kept here for the record." }));
    if (b.state === "skipped") wrap.append(el("div", { class: "callout warn", text: "Skipped: " + (s(b.error) || "the pull request changed") }));
    if (b.state === "failed") wrap.append(el("div", { class: "callout bad", text: "It failed: " + (s(b.error) || "unknown error") }));
    if (b.coverage && b.coverage.note) wrap.append(el("div", { class: "callout " + (b.coverage.complete ? "" : "warn"), text: s(b.coverage.note).replace(/`/g, "") }));
    if (typeof b.repo_access === "boolean") wrap.append(el("p", { class: "hint", text: b.repo_access ? "Repository checkout was available." : "No repository checkout was available; the command saw only the supplied diff." }));
    if (b.question) wrap.append(el("div", { class: "callout", text: "Question: " + s(b.question) }));
    wrap.append(renderMarkdown(s(b.text) || "(Empty.)"));
    const sb = suggestionsBox(b.suggestions);
    if (sb) wrap.append(sb);
    wrap.append(el("p", { class: "hint" }, el("a", { href: `https://github.com/${s(i.repo)}/pull/${Number(i.number)}`, target: "_blank", rel: "noopener noreferrer", text: "Open the pull request on GitHub" })));
  }
  put(H.body, wrap);
  H.body.scrollTop = 0;
}
function closeHist() {
  if (!H.open) return;
  H.open = false; H.token++;
  if (!S.drawer) {
    dashboardEl.inert = false;
    D.scrim.classList.remove("open");
    const opener = H.opener;
    const target = !H.wrap.hidden && opener && (opener.node && opener.node.isConnected ? opener.node :
      [...H.rows.querySelectorAll("button[data-history-id]")].find(b => b.dataset.historyId === opener.id));
    (target || H.btn).focus({ preventScroll: true });
  }
  H.opener = null;
  H.drawer.classList.remove("open"); H.drawer.setAttribute("aria-hidden", "true");
}

function loadFailed(pr, what) {
  return [el("div", { class: "callout bad", role: "alert", text: "Could not load " + what + ". Check your connection and try again." }),
    el("button", { class: "btn", type: "button", text: "Retry", on: { click: () => { D.close.focus({ preventScroll: true }); loadDrawer(pr); } } })];
}
async function loadAllDrawer(pr, d, my, viewable) {
  setBody(el("div", { class: "pending" }, el("div", { class: "spinner" }), el("p", { text: "Combining reviews across models…" })));
  D.body.setAttribute("aria-busy", "true");
  const results = await Promise.all(viewable.map(r => apiReview(pr, r.model).then(res => ({ model: r.model, res })).catch(e => ({ model: r.model, res: { ok: false, status: 0, body: { error: e.message } } }))));
  if (S.drawer !== d || d.token !== my) return;
  D.body.removeAttribute("aria-busy");
  const doneBodies = results.filter(x => x.res.ok && x.res.body && x.res.body.state === "done").map(x => ({ model: x.model, body: x.res.body }));
  const allFindings = doneBodies.flatMap(x => (Array.isArray(x.body.findings) ? x.body.findings : []).map(f => ({ ...f, _model: x.model }))).sort((a, b) => Number(!!a.repeat_of) - Number(!!b.repeat_of));
  const titleWords = t => new Set(s(t).toLowerCase().match(/[a-z0-9_]+/g) || []);
  const sameIssue = (a, b) => {
    if (s(a.path).toLowerCase() !== s(b.path).toLowerCase()) return false;
    if (a.line && b.line && Math.abs(Number(a.line) - Number(b.line)) > 8) return false;
    const wa = titleWords(a.title), wb = titleWords(b.title);
    if (!wa.size || !wb.size) return s(a.title).toLowerCase() === s(b.title).toLowerCase();
    let hit = 0;
    for (const w of wa) if (wb.has(w)) hit++;
    return hit / Math.min(wa.size, wb.size) >= 0.5;
  };
  const clusters = [];
  for (const f of allFindings) {
    const prev = clusters.find(c => sameIssue(c.rep, f));
    if (prev) {
      prev.models.add(f._model);
      prev.items.push(f);
      if (!f.repeat_of && (SEV_RANK[s(f.severity).toLowerCase()] || 0) > (SEV_RANK[s(prev.rep.severity).toLowerCase()] || 0)) prev.rep = f;
    } else {
      clusters.push({ rep: f, models: new Set([f._model]), items: [f] });
    }
  }
  const wrap = el("div");
  const failed = results.filter(x => (x.res.ok ? !x.res.body?.state : x.res.status !== 404));
  wrap.append(verdictCard(pr, viewable, !failed.length && allFindings.length ? allFindings : null));
  if (failed.length) wrap.append(...loadFailed(pr, failed.map(x => `the ${modelName(x.model)} review: ${s(x.res.body?.error) || (x.res.ok ? "the answer was incomplete" : "HTTP " + x.res.status)}`).join("; ")));
  if (clusters.length) {
    const bestReg = doneBodies.map(x => x.body && x.body.regression).find(r => r && typeof r === "object") || null;
    const list = clusters.sort((a, b) => (b.models.size - a.models.size) || Number(isBlockingFinding(b.rep)) - Number(isBlockingFinding(a.rep)) || (SEV_RANK[s(b.rep.severity).toLowerCase()] || 0) - (SEV_RANK[s(a.rep.severity).toLowerCase()] || 0));
    wrap.append(el("section", { class: "fnd fnd-consensus", "aria-label": "Consensus findings" },
      el("h4", { text: `All reviewer findings (${list.length} unique across ${doneBodies.length} models)` }),
      el("ul", {}, ...list.map(c => {
        const f = c.rep, sev = s(f.severity), [label, cls] = F_LABEL[f.status] || [s(f.status), ""];
        const regHit = regressionBadgeFor(f, bestReg);
        const names = [...c.models].map(modelName);
        return el("li", { class: isBlockingFinding(f) ? "is-blocking" : "" },
          el("div", { class: "ft" },
            el("span", { class: "chip " + cls, text: label }),
            sev ? el("span", { class: "chip fnd-sev " + (sev === "high" || sev === "critical" ? "bad" : sev === "medium" ? "warn" : ""), text: sev }) : null,
            regHit ? el("span", { class: "fnd-reg " + regHit.cls, title: regHit.tip, text: "Regression risk" }) : null,
            c.models.size > 1 ? el("span", { class: "chip ok", text: `Consensus · ${c.models.size} models` }) : null,
            el("strong", { text: s(f.title) }),
            el("span", { class: "hint", text: `${s(f.path)}${f.line ? ":" + Number(f.line) : ""}` })),
          el("p", { class: "fh" }, `Flagged by: ${names.join(", ")} `,
            ...names.map((nm, i) => el("button", { class: "linkbtn", type: "button", text: i ? `· Open ${nm}` : `Open ${nm}`, on: { click: () => { d.model = [...c.models][i]; loadDrawer(pr); } } }))));
      }))));
  }
  for (const { model, body } of doneBodies) {
    wrap.append(el("details", { class: "fnd-resolved" },
      el("summary", { text: `${modelName(model)} review summary` }),
      renderMarkdown(s(body.text) || "(The review is empty.)")));
  }
  setBody(wrap);
}

function mountDrawerTabs(wrap, d, panels, defaultTab) {
  const activeTab = panels.some(p => p.id === d.subtab) ? d.subtab : defaultTab;
  d.subtab = activeTab;
  const tabBar = el("div", { class: "dsubtabs", role: "tablist", "aria-label": "Review sections" });
  const activate = id => {
    d.subtab = id;
    for (const p of panels) p.node.hidden = p.id !== id;
    for (const btn of tabBar.querySelectorAll(".dsubtab")) btn.setAttribute("aria-selected", String(btn.dataset.dtab === id));
  };
  for (const p of panels) {
    p.node.hidden = p.id !== activeTab;
    const cntEl = p.count !== undefined ? el("span", { class: "cnt", text: String(p.count) }) : null;
    tabBar.append(el("button", { class: "dsubtab" + (p.bad ? " is-bad" : ""), type: "button", role: "tab", "aria-selected": String(p.id === activeTab), dataset: { dtab: p.id }, on: { click: () => activate(p.id) } }, p.label, cntEl));
  }
  wrap.append(tabBar, ...panels.map(p => p.node));
}

async function loadDrawer(pr) {
  const d = S.drawer, my = ++d.token, list = reviewsOf(pr);
  const viewable = list.filter(canViewR);
  if (d.model === "__all__" && viewable.length >= 2) {
    d.sig = "__all__|" + list.map(r => r.model + ":" + rstate(r)).join(",");
    d.data = null;
    renderDrawerHead(pr, null, null);
    markChips();
    return loadAllDrawer(pr, d, my, viewable);
  }
  if (!d.model || !list.some(r => r.model === d.model)) d.model = pickModel(pr);
  const entry = list.find(r => r.model === d.model) || null;
  d.sig = sigOf(pr, entry);
  d.data = null;
  renderDrawerHead(pr, entry, null);
  markChips();
  if (!entry || !canViewR(entry)) {
    D.body.removeAttribute("aria-busy");
    const wrap = el("div", {}, verdictCard(pr, list, null));
    const cg = codeGraphBox(pr);
    const panels = [
      { id: "status", label: "Review Status", node: el("div", { class: "dpanel", dataset: { dtab: "status" } }, pendingPanel(pr, entry)) },
      ...(cg ? [{ id: "codegraph", label: "Code Graph", node: el("div", { class: "dpanel", dataset: { dtab: "codegraph" } }, cg) }] : []),
      { id: "tools", label: "More Tools", node: el("div", { class: "dpanel", dataset: { dtab: "tools" } }, toolsBox(pr)) },
    ];
    mountDrawerTabs(wrap, d, panels, "status");
    setBody(wrap);
    return;
  }
  setBody(el("div", { class: "pending" }, el("div", { class: "spinner" }), el("p", { text: "Loading review…" })));
  D.body.setAttribute("aria-busy", "true");
  let r;
  try { r = await apiReview(pr, entry.model); } catch (e) { r = { ok: false, status: 0, body: { error: e.message || "Network error" } }; }
  if (S.drawer !== d || d.token !== my) return;
  D.body.removeAttribute("aria-busy");
  const b = r.body || {};
  const wrap = el("div");
  if (!r.ok && r.status === 404) wrap.append(verdictCard(pr, list, null), pendingPanel(pr, entry));
  else if (!r.ok || !b.state) wrap.append(...loadFailed(pr, "the review: " + (s(b.error) || (r.ok ? "the answer was incomplete" : "HTTP " + r.status))));
  else {
    d.data = b;
    renderDrawerHead(pr, entry, b);
    if (b.state === "failed") wrap.append(verdictCard(pr, list, null), el("div", { class: "callout bad", text: "Review failed: " + (s(b.error) || "unknown error") + ". Run it again to retry." }));
    else {
      wrap.append(verdictCard(pr, list, b.findings));
      if (b.post_error) wrap.append(el("div", { class: "callout bad", text: "Posting to GitHub failed: " + s(b.post_error) }));
      if (b.rerun_failure) wrap.append(el("div", { class: "callout warn", text: "A later run of this commit failed, so this earlier result is kept: " + s(b.rerun_failure.error) }));
      if (waitingText(pr)) wrap.append(el("div", { class: "callout warn q-waiting", text: waitingText(pr) }));
      const cv = b.coverage;
      if (cv && cv.note) wrap.append(el("div", { class: "callout " + (cv.complete ? "info" : "warn"), text: (cv.complete ? "Large diff: " : "Not every file was reviewed. ") + s(cv.note).replace(/`/g, "") }));
      else if (b.truncated) wrap.append(el("div", { class: "callout warn", text: "This review was made before large diffs were split into parts, so the diff was cut at 120,000 characters and it may not cover every file. Run it again to review all of it." }));

      const fb = findingsBox(pr, entry.model, b.findings, b.followup, b.findings_current !== false, b.regression);
      const sb = suggestionsBox(b.suggestions);
      const gb = gradeBox(b.grade, b.usage);
      const cg = codeGraphBox(pr);
      const openCnt = Array.isArray(b.findings) ? b.findings.filter(f => f && (f.counts_open ?? (f.status === "open" || f.status === "partial"))).length : 0;
      const totalCnt = Array.isArray(b.findings) ? b.findings.filter(f => f && typeof f === "object" && typeof f.id === "string").length : 0;
      const suggCnt = Array.isArray(b.suggestions) ? b.suggestions.length : 0;

      const panels = [];
      if (fb) panels.push({ id: "findings", label: "Findings", count: totalCnt, bad: openCnt > 0, node: el("div", { class: "dpanel", dataset: { dtab: "findings" } }, fb) });
      panels.push({ id: "review", label: "Full Review", node: el("div", { class: "dpanel", dataset: { dtab: "review" } }, renderMarkdown(s(b.text) || "(The review is empty.)"), gb) });
      panels.push({ id: "apply", label: "Apply Fixes", count: suggCnt, node: el("div", { class: "dpanel", dataset: { dtab: "apply" } }, applyFixesBox(pr, entry.model, b.suggestions)) });
      if (sb) panels.push({ id: "suggestions", label: "Suggestions", count: suggCnt, node: el("div", { class: "dpanel", dataset: { dtab: "suggestions" } }, sb) });
      if (cg) panels.push({ id: "codegraph", label: "Code Graph", node: el("div", { class: "dpanel", dataset: { dtab: "codegraph" } }, cg) });
      if (!isExternalModel(entry.model)) panels.push({ id: "tools", label: "Tools & Feedback", node: el("div", { class: "dpanel", dataset: { dtab: "tools" } }, feedbackBox(pr, entry.model, b), toolsBox(pr)) });

      const defaultTab = (S.focusFinding && fb) ? "findings" : (fb && openCnt > 0) ? "findings" : (fb ? "findings" : "review");
      mountDrawerTabs(wrap, d, panels, defaultTab);
    }
  }
  if (!d.data || d.data.state === "failed") wrap.append(toolsBox(pr));
  setBody(wrap);
  showWantedFinding(d.model);
}
// A link from the GitHub summary comment (#review/.../<finding>) opens the review and points at that finding, once.
function showWantedFinding(model) {
  const want = S.focusFinding;
  if (!want || want.model !== model) return;
  S.focusFinding = null;
  const fTab = D.body.querySelector('.dsubtab[data-dtab="findings"]');
  if (fTab) fTab.click();
  const li = document.getElementById(`finding-${want.model}-${want.id}`);
  if (!li) { toast(`${want.id} is not among this reviewer's findings any more.`, "warn"); return; }
  const fold = li.closest("details");
  if (fold) fold.open = true;
  li.scrollIntoView({ block: "center" });
  li.classList.add("is-target");
  setTimeout(() => li.classList.remove("is-target"), 2400);
  const first = li.querySelector(".fnd-acts button");
  if (first) first.focus({ preventScroll: true });
}

function openDrawer(pr, opener, model) {
  if (H.open) closeHist();
  closeEffortMenu(false);
  S.drawer = { key: keyOf(pr), model: model || pickModel(pr), sig: "", token: 0, opener, data: null };
  D.root.classList.add("open"); D.scrim.classList.add("open"); D.root.setAttribute("aria-hidden", "false");
  dashboardEl.inert = true;
  loadDrawer(pr);
  D.close.focus({ preventScroll: true });
}
function closeDrawer() {
  const d = S.drawer;
  if (!d) return;
  S.drawer = null;
  dashboardEl.inert = H.open;
  if (!H.open) {
    D.scrim.classList.remove("open");
    if (!d.opener || !focusRow(d.opener.key, d.opener.act, d.opener.model)) {
      ($("#tablewrap").hidden ? queueBtn : qEl).focus({ preventScroll: true });
    }
  }
  D.root.classList.remove("open"); D.root.setAttribute("aria-hidden", "true");
  markChips();
}
function toggleChip(pr, model, btn) {
  const k = keyOf(pr), d = S.drawer;
  if (d && d.key === k && d.model === model) closeDrawer();
  else if (d && d.key === k) { d.model = model; loadDrawer(pr); }
  else openDrawer(pr, { key: k, act: "open", model }, model);
  if (btn) markChips();
}
function markChips() {
  const d = S.drawer;
  for (const b of rowsEl.querySelectorAll('[data-act="open"]')) b.setAttribute("aria-pressed", String(!!d && b.closest("tr").dataset.key === d.key && b.dataset.model === d.model));
}
function syncDrawer() {
  const d = S.drawer;
  if (!d) return;
  const pr = byKey.get(d.key);
  if (!pr) { closeDrawer(); toast("That pull request is no longer open.", "warn"); return; }
  const entry = reviewsOf(pr).find(r => r.model === d.model) || null;
  if (sigOf(pr, entry) !== d.sig) loadDrawer(pr);
  else renderDrawerHead(pr, entry, d.data);
}

