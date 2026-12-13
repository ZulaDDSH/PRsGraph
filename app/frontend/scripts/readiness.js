/* Ready to merge: #ready lists the open pull requests whose latest commit was reviewed and nothing wrong was found (ready.py on the server),
   newest mark first, then the open ones that are not ready yet and why. The server checks again every two minutes and right after each review.
   Nothing here merges anything: merging stays on GitHub. */
const RD = { root: $("#ready"), btn: $("#readyBtn"), data: null, loadedAt: 0, heads: "", error: "", loading: false, prevHist: false, seq: 0, view: "all", repo: "all", q: "", blocker: "all", ui: null };
const readyHeads = () => JSON.stringify(S.prs.map(p => [keyOf(p), p.sha, !!p.draft,
  reviewsOf(p).map(r => [r.model, rstate(r), r.finished || 0]).sort()]).sort());
const READY_ALLOWS = ["none", "low", "medium"];
const COMMENT_STYLES = ["board", "separate"];
const styleLabel = v => ({ board: "One summary comment", separate: "A comment per review" })[v] || s(v);
const allowsLabel = v => ({ none: "None", low: "Low", medium: "Low and medium" })[v] || s(v);
function demoReady() {
  const at = nowS(), pr = n => demoPrs.find(p => p.number === n) || {};
  const row = (n, extra) => Object.assign({ repo: pr(n).repo, number: n, title: pr(n).title, url: pr(n).url, author: pr(n).author, sha: pr(n).sha }, extra);
  const on = demoSettings.ready_status !== false, allows = demoSettings.ready_allows || "none";
  const ready = [row(412, { reviewers: ["opus", "sonnet"], reviewed_at: at - 1500, marked_at: at - 1500, left_open: 0, rechecking: false }),
    row(1030, { reviewers: ["sonnet"], reviewed_at: at - 240000, marked_at: at - 240000, left_open: allows === "none" ? 0 : 1, rechecking: false })];
  const others = [row(1043, { why: "2 open findings (A-F1, B-F2)" }), row(409, { why: "1 open finding (C-F3)" }), row(398, { why: "a review of the latest commit is running" }),
    row(405, { why: "the latest commit has not been reviewed yet" }), row(1041, { why: "the latest commit has not been reviewed yet" })];
  const candidates = others.filter(r => [405, 1041].includes(r.number));
  for (const r of candidates) {
    const review = pr(r.number).reviews.find(e => e.state === "done");
    if (review && !pr(r.number).draft && !pr(r.number).reviews.some(entryBusy)) {
      ready.push(Object.assign(r, { why: "", reviewers: [review.model], reviewed_at: review.finished, marked_at: review.finished, left_open: 0 }));
      others.splice(others.indexOf(r), 1);
    }
  }
  const draft_items = demoPrs.filter(p => p.draft).map(p => row(p.number, { draft_wip: p.number === 401, draft_reasons: p.number === 1036 ? ["CI was failing"] : [] }));
  return { ready, others, drafts: draft_items.length, draft_items, status_on: on, allows, github: true, errors: "", checked_at: at };
}
async function apiReady() { return DEMO ? { ok: true, status: 200, body: demoReady() } : call("/review/api/ready"); }
async function loadReady(quiet) {
  const seq = ++RD.seq;
  RD.heads = readyHeads();
  RD.loading = true;
  if (!quiet) { RD.error = ""; paintReady(); }
  try {
    const r = await apiReady();
    if (seq !== RD.seq) return;
    if (!r.ok || !Array.isArray(r.body.ready)) throw new Error(r.status === 404 ? "this server does not mark pull requests ready to merge yet, update it" : s(r.body.error) || "HTTP " + r.status);
    const previouslyBlocked = new Map((RD.data?.others || []).map(row => [keyOf(row), row.sha]));
    const promoted = r.body.ready.filter(row => !row.rechecking && previouslyBlocked.get(keyOf(row)) === row.sha);
    RD.data = r.body; RD.error = "";
    if (promoted.length === 1) toast(`${shortRepo(promoted[0].repo)} #${promoted[0].number} moved to Ready.`, "ok");
    else if (promoted.length) toast(`${promoted.length} pull requests moved to Ready.`, "ok");
    RD.loadedAt = Date.now();
  } catch (e) {
    if (seq !== RD.seq) return;
    RD.error = "Could not load the pull requests that are ready to merge: " + plain(e.message) + "." + (RD.data ? " The list below may be out of date." : "");
  }
  RD.loading = false;
  paintReady();
}
const RD_BLOCKERS = [
  ["all", "Any reason"], ["findings", "Open findings"], ["running", "Review in progress"],
  ["unreviewed", "Needs review"], ["coverage", "Incomplete review"], ["other", "Other"]
];
function rdBlocker(row) {
  const reason = s(row.why).toLowerCase();
  if (/open findings?\b|not yet confirmed fixed/.test(reason)) return "findings";
  if (/\b(?:running|queued|in progress)\b/.test(reason)) return "running";
  if (/has not been reviewed|not yet reviewed|no (?:completed )?review|waiting for (?:ci|review)/.test(reason)) return "unreviewed";
  if (/part of the diff|did not list its findings|legacy review|coverage|could not review/.test(reason)) return "coverage";
  return "other";
}
function rdTime(v) {
  const ms = toMs(v);
  return Number.isFinite(ms) ? el("time", { dateTime: new Date(ms).toISOString(), title: full(ms), dataset: { ms: String(ms) }, text: rel(ms) }) : null;
}
function rdRunState(pr) {
  if (!pr) return "";
  if ([...running].some(k => k.startsWith(keyOf(pr) + "|"))) return "Queueing review";
  const reviews = reviewsOf(pr);
  if (reviews.some(r => rstate(r) === "running")) return "Review running";
  if (reviews.some(r => rstate(r) === "queued")) return "Review queued";
  if (stateOf(pr) === "failed") return "Review failed";
  return "";
}
function rdDraftReason(row) {
  const reasons = Array.isArray(row.draft_reasons) ? row.draft_reasons.filter(Boolean) : [];
  if (reasons.length) return "Last moved to draft by the readiness gate: " + reasons.join("; ") + ".";
  if (row.draft_wip) return "The title or branch says work is in progress. GitHub does not give a draft reason.";
  return "GitHub does not give a reason for this draft.";
}
const rdLegacyOpen = row => (Array.isArray(row.legacy_models) ? row.legacy_models : []).filter(m => !(Array.isArray(row.legacy_retired) ? row.legacy_retired : []).includes(m));
async function rdDismissLegacy(row, button) {
  button.setAttribute("aria-disabled", "true");
  try {
    for (const model of rdLegacyOpen(row)) await postJson("/review/api/legacy-dismiss", { repo: row.repo, number: row.number, sha: row.sha, model });
    toast("Legacy review dismissed. It stays on record as not re-reviewed.", "ok");
    loadReady(true);
  } catch (e) { toast("Could not dismiss the legacy review: " + plain(e.message) + ".", "bad"); button.removeAttribute("aria-disabled"); }
}
function rdEntry(row, lane) {
  const ready = lane === "ready";
  const repo = s(row.repo), number = s(row.number), title = s(row.title) || "Pull request";
  const url = /^https:\/\/github\.com\/[\w.-]+\/[\w.-]+\/pull\/\d+\/?$/i.test(s(row.url)) ? row.url :
    repoOk(repo) && /^\d+$/.test(number) ? "https://github.com/" + repo + "/pull/" + number : "";
  const reviewers = (Array.isArray(row.reviewers) ? row.reviewers : []).map(modelName);
  const short = s(row.sha).slice(0, 7);
  const reason = s(row.why).trim();
  const label = RD_BLOCKERS.find(([key]) => key === rdBlocker(row))[1];
  const marked = rdTime(row.marked_at);
  const pr = byKey.get(keyOf(row));
  const current = pr && !pr.draft && pr.sha === row.sha ? pr : null;
  const progress = rdRunState(current);
  const pending = progress && progress !== "Review failed";
  const models = S.models.filter(canReview), effort = defaultEffort();
  const preferred = S.rowModel.get(keyOf(row)) || defaultModel();
  let model = models.includes(preferred) ? preferred : models[0];
  const chooseModel = current && lane !== "drafts" && models.length ? el("select", {
    class: "rd-model", "aria-label": "Review model for " + repo + " #" + number, disabled: !!pending,
    on: { change: e => {
      model = e.target.value;
      S.rowModel.set(keyOf(row), model);
      action.title = modelName(model) + " · " + effLabel(effort);
    } },
  }) : null;
  if (chooseModel) fillSelect(chooseModel, models, modelName, model);
  const actionLabel = reviewsOf(current || {}).length || reviewers.length || ready ? "Re-review" : "Review";
  const action = current && lane !== "drafts" ? el("button", {
    class: "btn sm rd-run", type: "button", disabled: !model, "aria-disabled": String(!!pending || !model),
    "aria-label": actionLabel + " " + repo + " #" + number, title: modelName(model) + " · " + effLabel(effort),
    on: { click: () => {
      const latest = byKey.get(keyOf(row));
      if (!model || pending || !latest || latest.draft || latest.sha !== row.sha || anyBusy(latest) || rdRunState(latest) === "Queueing review") return;
      runOne(latest, model, effort);
    } },
  }, actionLabel) : null;
  const legacy = !ready && lane !== "drafts" && !DEMO && S.configured.github && row.sha && rdLegacyOpen(row).length ? el("button", {
    class: "btn sm rd-legacy", type: "button", title: "Stop this review from before findings were listed blocking the pull request. It is kept as legacy, not re-reviewed.",
    on: { click: e => rdDismissLegacy(row, e.currentTarget) } }, "Dismiss legacy review") : null;
  const identity = el("div", { class: "rd-ident" },
    el("span", { class: "rd-prtitle", text: title }),
    el("div", { class: "rd-subline" },
      el("span", { title: repo, text: shortRepo(repo) + " #" + number }),
      row.author ? el("span", { text: "by " + s(row.author) }) : null,
      short && ready ? el("code", { class: "mono", title: s(row.sha), text: short }) : null));
  const context = ready ? el("div", { class: "rd-context" },
    el("span", { class: "chip " + (row.rechecking ? "warn" : "ok"), text: row.rechecking ? "Re-review running" : "Review criteria met" }),
    Number(row.left_open) > 0 ? el("span", { class: "chip", text: row.left_open + " allowed finding" + (row.left_open === 1 ? "" : "s") + " open" }) : null,
    Array.isArray(row.legacy_retired) && row.legacy_retired.length ? el("span", { class: "chip", title: row.legacy_retired.map(modelName).join(", "), text: "Legacy, not re-reviewed" }) : null,
    el("div", { class: "rd-review-meta" },
      reviewers.length ? el("span", { text: reviewers.join(", ") }) : null,
      marked ? el("span", null, "Marked ", marked) : null))
  : lane === "drafts" ? el("div", { class: "rd-context" },
    el("span", { class: "chip", text: "Draft" }),
    el("p", { class: "rd-draft-reason", text: rdDraftReason(row) }),
    row.updated ? el("div", { class: "rd-review-meta" }, "Updated ", rdTime(row.updated)) : null)
  : el("div", { class: "rd-context rd-reason" },
    el("span", { class: "chip " + (label === "Open findings" ? "bad" : "warn"), text: label }),
    reason ? el("p", { text: cap(reason) + (/[.!?]$/.test(reason) ? "" : ".") }) : null);
  if (progress && !(ready && row.rechecking && progress === "Review running")) context.append(el("span", {
    class: "chip rd-run-state " + (pending ? "warn" : "bad"), text: progress
  }));
  return el("li", { class: "rd-entry", dataset: { key: keyOf(row) } }, identity, context,
    el("div", { class: "rd-actions" }, chooseModel, action,
      action && !model ? el("span", { text: S.configured.github ? "No reviewer is configured. Ask the server owner to connect one." : "GitHub is not connected. Ask the server owner to connect it." }) : null,
      legacy, url ? el("a", { class: "btn sm rd-link", href: url, target: "_blank", rel: "noopener noreferrer", "aria-label": "Open " + repo + " #" + number + " on GitHub" }, "GitHub", icon("ext", true)) : null));
}
function rdLane(title, id, rows, lane) {
  return el("section", { class: "rd-lane", id, "aria-labelledby": id + "-heading" },
    el("h3", { id: id + "-heading" }, title, el("span", { class: "count", text: String(rows.length) })),
    el("ul", { class: "rd-list" }, ...rows.map(row => rdEntry(row, lane))));
}
function buildReady() {
  const root = RD.ui = {};
  const back = el("button", { class: "btn", type: "button", dataset: { fid: "back" }, text: "← Back", on: { click: leavePage } });
  root.refresh = el("button", { class: "btn", type: "button", dataset: { fid: "rdrefresh" }, on: { click: () => {
    if (RD.loading) return;
    if (RD.view === "drafts") load(true);
    loadReady();
  } } }, icon("refresh"), "Refresh");
  root.stamp = el("span", { class: "rd-freshness", role: "status" });
  const metric = (key, label, subtext) => {
    const count = el("span", { class: "n", text: "—" });
    const node = el("button", { class: "rd-metric is-" + key, type: "button",
      dataset: { view: key }, on: { click: () => {
        RD.view = RD.view === key ? "all" : key; RD.blocker = "all"; paintReady();
      } } }, el("span", { class: "label", text: label }), count, el("span", { class: "subtext", text: subtext }));
    root[key] = { node, count };
    return node;
  };
  root.notice = el("div", { class: "rd-notices" });
  root.search = el("input", { id: "rdq", type: "search", placeholder: "Search PRs, authors or #number", autocomplete: "off",
    value: RD.q, on: { input: e => { RD.q = e.target.value; paintReady(); } } });
  root.repo = el("select", { class: "rd-repo-filter", "aria-label": "Readiness repository",
    on: { change: e => { RD.repo = e.target.value; paintReady(); } } });
  root.blocker = el("select", { dataset: { fid: "rdblocker" }, "aria-label": "Blocker category", on: { change: e => {
    RD.blocker = e.target.value; if (RD.blocker !== "all") RD.view = "attention"; paintReady();
  } } }, ...RD_BLOCKERS.map(([value, text]) => el("option", { value, text })));
  root.clear = el("button", { class: "btn", type: "button", text: "Clear filters", on: { click: () => {
    Object.assign(RD, { q: "", view: "all", repo: "all", blocker: "all" });
    root.search.value = ""; paintReady(); root.search.focus();
  } } });
  root.count = el("span", { class: "rd-result-count", role: "status" });
  root.body = el("div");
  const panel = el("div", { class: "rd-shell" },
    el("header", { class: "rd-hero" },
      el("div", null, el("h2", { id: "rdTitle", tabindex: "-1", text: "Ready to merge" }),
        el("p", { text: "Review readiness for the latest commit. You still merge on GitHub." })),
      el("div", { class: "rd-top-actions" }, root.stamp, root.refresh, back)),
    el("div", { class: "rd-metrics", role: "group", "aria-label": "Filter by readiness" },
      metric("ready", "Ready", "Meets the review rules"), metric("attention", "Needs attention", "See what is holding each PR"), metric("drafts", "Drafts", "Open draft pull requests")),
    root.notice,
    el("div", { class: "rd-filterbar", role: "group", "aria-label": "Readiness filters" },
      el("div", { class: "search" }, icon("search"), el("label", { class: "sr", for: "rdq", text: "Search readiness results" }), root.search),
      root.repo, root.blocker, root.clear),
    el("div", { class: "rd-results-line" }, root.count,
      el("details", { class: "rd-policy" }, el("summary", { text: "How readiness works" }),
        el("p", { text: "Readiness uses reviews for the latest commit and the team's rules for open findings. It does not merge the PR or replace GitHub's merge requirements." }))),
    root.body);
  put(RD.root, panel);
}
function paintReady() {
  if (RD.root.hidden) return;
  if (!RD.ui) buildReady();
  const ui = RD.ui, d = RD.data, previous = document.activeElement;
  const focusedKey = ui.body.contains(previous) && previous.closest(".rd-entry")?.dataset.key;
  const focusedClass = focusedKey && previous.classList.contains("rd-run") ? ".rd-run" : ".rd-link";
  const isCurrent = i => {
    const pr = byKey.get(keyOf(i));
    return !!pr ? !pr.draft && s(pr.sha) === s(i.sha) : !S.loaded || !!(S.loadError || S.error);
  };
  const allReady = d ? d.ready.filter(isCurrent) : [];
  const allOther = d && Array.isArray(d.others) ? d.others.filter(isCurrent) : [];
  const draftDetails = new Map((Array.isArray(d?.draft_items) ? d.draft_items : []).map(row => [keyOf(row), row]));
  const allDrafts = S.prs.filter(pr => pr.draft).map(pr => {
    const details = draftDetails.get(keyOf(pr));
    return details?.sha === pr.sha ? Object.assign({}, pr, details) : pr;
  }).sort((a, b) => (toMs(b.updated) || 0) - (toMs(a.updated) || 0));
  const draftView = RD.view === "drafts";
  const draftsLoaded = !!S.fetchedAt && !!S.configured.github;
  const inRepo = row => RD.repo === "all" || row.repo === RD.repo;
  const words = RD.q.trim().toLowerCase().split(/\s+/).filter(Boolean);
  const match = row => {
    const by = Array.isArray(row.reviewers) ? row.reviewers.map(modelName) : [];
    const hay = [row.title, row.repo, row.author, row.why, ...(row.draft ? [rdDraftReason(row)] : []), "#" + row.number, ...by].map(s).join("\n").toLowerCase();
    return words.every(w => /^#\d+$/.test(w) ? w === "#" + row.number : hay.includes(w));
  };
  const ready = allReady.filter(r => inRepo(r) && match(r)), others = allOther.filter(r => inRepo(r) && match(r));
  const filtered = others.filter(r => RD.blocker === "all" || rdBlocker(r) === RD.blocker);
  const drafts = allDrafts.filter(r => inRepo(r) && match(r));
  const shownReady = RD.view === "all" || RD.view === "ready" ? ready : [];
  const shownOther = RD.view === "all" || RD.view === "attention" ? filtered : [];
  const repos = [...new Set([...allReady, ...allOther, ...allDrafts].map(row => row.repo).concat(RD.repo === "all" ? [] : [RD.repo]))].sort();
  fillSelect(ui.repo, ["all", ...repos], r => r === "all" ? "All repositories" : r, RD.repo);
  ui.blocker.value = RD.blocker;
  ui.blocker.disabled = RD.view === "ready" || draftView;
  ui.clear.hidden = !(RD.q || RD.repo !== "all" || RD.view !== "all" || RD.blocker !== "all");
  ui.ready.count.textContent = d ? String(ready.length) : "—"; ui.attention.count.textContent = d ? String(others.length) : "—";
  ui.drafts.count.textContent = draftsLoaded ? String(drafts.length) : "—";
  for (const key of ["ready", "attention", "drafts"]) ui[key].node.setAttribute("aria-pressed", String(key === RD.view));
  const n = shownReady.length + shownOther.length;
  const countText = draftView ? draftsLoaded ? drafts.length + " of " + allDrafts.length + " draft PRs shown" :
    S.loaded ? "Drafts unavailable" : "Loading draft pull requests." : d ? n + " of " + (allReady.length + allOther.length) + " non-draft PRs shown" : RD.loading ? "Loading pull requests…" : "Readiness unavailable";
  if (ui.count.textContent !== countText) ui.count.textContent = countText;
  ui.refresh.setAttribute("aria-disabled", String(RD.loading));
  ui.refresh.classList.toggle("loading", RD.loading);
  const stale = !!(S.loadError || S.error || (!draftView && (RD.error || (d && d.errors))));
  const loadedAt = draftView ? S.fetchedAt : RD.loadedAt;
  ui.stamp.classList.toggle("warn", stale);
  const freshness = loadedAt ? (stale ? "Last snapshot · " : "Snapshot loaded at ") + new Date(loadedAt).toLocaleTimeString() +
    (RD.loading ? " · Refreshing…" : "") : RD.loading ? "Refreshing…" : "";
  if (ui.stamp.textContent !== freshness) ui.stamp.textContent = freshness;
  const notices = [];
  const notice = (message, kind) => notices.push(el("p", { class: "rd-notice callout " + kind, text: message }));
  if (!draftView && RD.error) notice(RD.error + (d ? " Showing the last loaded snapshot." : ""), "warn");
  if (!draftView && d && d.errors) notice(s(d.errors), "warn");
  if (!draftView && d && d.ready.length !== allReady.length) notice("Some ready entries changed, closed, or returned to draft since this snapshot. They are hidden until refreshed.", "warn");
  if (draftView && (S.loadError || S.error)) notice("Could not load every draft pull request. The list may be incomplete. " + (S.loadError || S.error), "warn");
  if (draftView && S.loaded && !S.configured.github && !S.loadError) notice("Connect GitHub to see draft pull requests.", "warn");
  if (!draftView && d && d.github === false) notice("GitHub is not connected. Readiness cannot be published.", "warn");
  else if (!draftView && d && d.status_on === false) notice("Publishing readiness to GitHub is switched off.", "info");
  if (!draftView && d && d.allows && d.allows !== "none") notice("The rules allow open " + (d.allows === "low" ? "low" : "low and medium") +
    " findings. Security findings always block readiness.", "info");
  put(ui.notice, ...notices);
  if (draftView) {
    if (!draftsLoaded) put(ui.body);
    else if (drafts.length) put(ui.body, rdLane("Drafts", "rd-drafts", drafts, "drafts"));
    else put(ui.body, el("p", { class: "rd-empty", text: RD.q.trim() || RD.repo !== "all" ?
      "No draft pull requests match these filters." : S.loadError || S.error ? "No drafts in the available data." : "No open draft pull requests." }));
  } else if (!d) put(ui.body);
  else if (!n) {
    const noReady = RD.view === "ready" && !RD.q.trim() && RD.repo === "all";
    put(ui.body, el("div", { class: "rd-empty" },
      el("strong", { text: noReady ? "Nothing is ready yet." : ui.clear.hidden ? "No non-draft pull requests to show." : "No pull requests match these filters." }),
      noReady ? " Select Needs attention to see what is in the way." : ui.clear.hidden ? null : " Try clearing filters to see the full list."));
  }
  else put(ui.body,
    shownReady.length ? rdLane("Ready", "rd-ready", shownReady, "ready") : null,
    RD.view === "all" && !ready.length && RD.repo === "all" && !RD.q ? el("p", { class: "rd-empty", text: "Nothing is ready yet. Check what each pull request needs below." }) : null,
    shownOther.length ? rdLane("Needs attention", "rd-attention", shownOther, "attention") : null);
  if (focusedKey) {
    const row = [...ui.body.querySelectorAll(".rd-entry")].find(r => r.dataset.key === focusedKey);
    (row?.querySelector(focusedClass) || ui.search).focus({ preventScroll: true });
  }
}
function hideReadyPage() {
  RD.seq++; RD.ui = null;
  RD.root.hidden = true; if (RD.btn) RD.btn.setAttribute("aria-pressed", "false");
  if (route().page === "ready") history.replaceState(null, "", location.pathname + location.search);
}
function openReady() {
  if (!RD.root.hidden) return paintReady();
  closeEffortMenu(false);
  if (S.drawer) closeDrawer();
  RD.prevHist = H.on;
  if (H.on) { closeHist(); H.bar.hidden = H.wrap.hidden = true; }
  for (const id of ["notices", "stats"]) { const n = document.getElementById(id); if (n) n.hidden = true; }
  document.querySelector(".toolbar:not(#histbar)").hidden = true;
  $("#tablewrap").hidden = true;
  RD.root.hidden = false;
  if (RD.btn) RD.btn.setAttribute("aria-pressed", "true");
  RD.data = null; RD.loadedAt = 0;
  loadReady();
  RD.root.scrollTop = 0;
  const h = RD.root.querySelector("h2");
  if (h) h.focus();
}
function closeReady(refocus) {
  if (RD.root.hidden) return;
  hideReadyPage();
  showHistory(RD.prevHist);
  if (refocus && RD.btn) RD.btn.focus();
}

