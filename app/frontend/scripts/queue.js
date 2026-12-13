/* Elements */
const rowsEl = $("#rows"), tbl = $("#tbl"), emptyEl = $("#empty"), selAll = $("#selAll"), qEl = $("#q");
const authorEl = $("#author"), statusEl = $("#status"), sortEl = $("#sort"), reviewedEl = $("#reviewed"), hideEl = $("#hideDrafts");
const reposEl = $("#repos"), statsEl = $("#queueMetrics"), noticesEl = $("#notices"), updatedEl = $("#updated");
const refreshEl = $("#refresh"), themeEl = $("#theme"), reviewSelEl = $("#reviewSelected"), selCountEl = $("#selCount"), reviewAllEl = $("#reviewAll"), allCountEl = $("#allCount");
const batchEl = $("#batch"), batchModelEl = $("#batchModel"), batchEffortEl = $("#batchEffort");
const dashboardEl = $("#dashboard"), queueBtn = $("#queueBtn"), queueCountEl = $("#queueCount"), resetFiltersEl = $("#resetFilters");
const clearSelectionEl = $("#clearSelection"), hiddenSelectionEl = $("#hiddenSelection");
const D = { root: $("#drawer"), scrim: $("#scrim"), title: $("#dTitle"), sub: $("#dSub"), tabs: $("#dTabs"), facts: $("#dFacts"), body: $("#dBody"), run: $("#dRun"), post: $("#dPost"), close: $("#dClose") };
const ST = { root: $("#settings"), btn: $("#settingsBtn"), draft: null, saving: false, notes: null, noteText: "", noteSaving: false, grades: null, prevHist: false, sub: "", base: null };
const EM = { root: $("#runMenu"), key: "", trigger: null };
const statEls = {};
const LEDGER = [["total", "All statuses", "all"], ["need", "Need review", "need"], ["progress", "In progress", "progress"], ["ci_running", "CI running", "ci_running"], ["done", "No open findings", "done"], ["blocked", "Open findings and blocked", "blocked"]];
const DONE_TABS = [["done", "All"], ["ready_to_merge", "Ready to merge"], ["done_not_ready", "Not ready yet"]];
const inDone = status => DONE_TABS.some(([k]) => k === status);
const BLOCKED_TABS = [["blocked", "All"], ["findings", "Open findings"], ["ci_failed", "CI failing"], ["incomplete", "Review incomplete"], ["failed", "Review failed"]];
const inBlocked = status => BLOCKED_TABS.some(([k]) => k === status);

/* Toasts */
function toast(msg, kind, ms, link) {
  const box = $("#toasts");
  const t = el("div", { class: "toast " + (kind || "info") },
    el("span", { class: "tmsg" }, msg, link || null),
    el("button", { class: "tx", type: "button", "aria-label": "Dismiss", on: { click: () => t.remove() } }, icon("close")));
  box.append(t);
  while (box.children.length > 4) box.firstChild.remove();
  setTimeout(() => t.remove(), ms || (kind === "bad" ? 9000 : 5000));
}

/* Filtering and sorting */
// Every state a pull request is in for the status filter and the counts. Open findings, a failed latest review and incomplete coverage are
// independent, so a row can be in several of them: open findings from an earlier review never hide that the latest review failed or was partial.
const SETTLE_MS = 600e3;
function commitSettled(pr) { const t = devTime(pr); return Number.isFinite(t) && Date.now() - t >= SETTLE_MS; }
function queueStates(pr) {
  const st = stateOf(pr), result = pr.review_outcome, out = [];
  const ci = pr.checks === "failure" ? "ci_failed" : pr.checks === "pending" ? "ci_running" : "", ciBaseState = pr.checks === "unknown" && (pr.checks_reason === "base_conflict" || pr.checks_reason === "waiting_base"), ciIncomplete = pr.checks === "unknown" && !ciBaseState, unreviewed = !!pr.fresh && pr.fresh.state === "stale";
  const hasBlockingReg = !!(pr.regression && (pr.regression.risk === "high" || (Array.isArray(pr.regression.blocking_reasons) && pr.regression.blocking_reasons.length > 0) || (Array.isArray(pr.regression.blocking) && pr.regression.blocking.length > 0)));
  if (anyBusy(pr)) return ["progress"];
  if (st === "none" || st === "stale") {
    const hasOpen = st === "stale" && result?.open > 0 && !(num(pr.waiting_findings) > 0);
    if (hasOpen || hasBlockingReg) {
      const blockedOut = ["blocked"];
      if (hasOpen) blockedOut.unshift("findings");
      if (ci === "ci_failed") blockedOut.push(ci);
      return [...new Set(blockedOut)];
    }
    const baseOut = ci === "ci_failed" ? ["blocked", ci] : ci === "ci_running" ? [commitSettled(pr) ? "need" : ci] : ciIncomplete ? ["blocked"] : ["need"];
    return [...new Set(baseOut)];
  }
  if (result?.open > 0) { if (num(pr.waiting_findings) > 0) { if (!ci) out.push("need"); } else out.push("findings", "blocked"); }
  if (hasBlockingReg) out.push("blocked");
  if (st === "failed") out.push("failed", "blocked");
  else if (st === "done" && result?.complete !== true) out.push("incomplete", "blocked");
  else if (st === "done" && result.open === 0 && !hasBlockingReg && !ci && !ciIncomplete) {
    if (unreviewed) out.push("need");
    else {
      out.push("done");
      const hasNotReady = Array.isArray(pr.not_ready) && pr.not_ready.length > 0;
      out.push(!pr.draft && !hasNotReady && pr.checks === "success" ? "ready_to_merge" : "done_not_ready");
    }
  }
  if (ci === "ci_failed") out.push("blocked", ci);
  else if (ci === "ci_running" && !out.includes("blocked")) out.push(ci);
  else if (ciIncomplete) out.push("blocked");
  return [...new Set(out)];
}
function statusMatch(pr) { return S.status === "all" || queueStates(pr).includes(S.status); }
// Who last changed a pull request. A developer's side is the newest commit (the server sends pushed and pushed_by); the reviewer's side is the
// newest review this server finished or posted. GitHub's own updated time also moves when the reviewer comments, so it is only a fallback.
function devTime(pr) { const t = toMs(pr.pushed); return Number.isFinite(t) ? t : toMs(pr.updated); }
function lastReview(pr) {
  let best = { ms: NaN, model: "" };
  const take = (v, model) => { const t = toMs(v); if (Number.isFinite(t) && !(t <= best.ms)) best = { ms: t, model: s(model) }; };
  for (const r of reviewsOf(pr)) { take(r.finished, r.model); take(r.posted && r.posted.at, r.model); }
  if (pr.fresh && typeof pr.fresh === "object") take(pr.fresh.reviewed_at, pr.fresh.model);
  return best;
}
const ts = pr => { const t = devTime(pr); return Number.isFinite(t) ? t : 0; };
const sizeOf = pr => { const a = num(pr.additions), d = num(pr.deletions); return a === null && d === null ? -1 : (a || 0) + (d || 0); };
const ORDER = { failed: 0, none: 1, stale: 2, running: 3, queued: 4, done: 5 };
const SORTS = {
  updated: (a, b) => ts(b) - ts(a),
  oldest: (a, b) => ts(a) - ts(b),
  number: (a, b) => b.number - a.number,
  size: (a, b) => sizeOf(b) - sizeOf(a),
  status: (a, b) => ORDER[stateOf(a)] - ORDER[stateOf(b)] || ts(b) - ts(a),
};
// Last review activity: when this server last finished or posted a review of the pull request (any model).
const REVIEWED_WITHIN = { hour: 3600e3, day: 86400e3, week: 7 * 86400e3 };
function reviewedMatch(pr) {
  const f = S.reviewed;
  if (f === "all") return true;
  const ms = lastReview(pr).ms, known = Number.isFinite(ms);
  if (f === "never") return !known;
  if (f === "older") return known && Date.now() - ms > REVIEWED_WITHIN.week;
  return known && Date.now() - ms <= REVIEWED_WITHIN[f];
}
function queueScope() {
  const words = S.q.trim().toLowerCase().split(/\s+/).filter(Boolean);
  return S.prs.filter(pr => {
    if (S.repo !== "all" && pr.repo !== S.repo) return false;
    if (S.author !== "all" && s(pr.author) !== S.author) return false;
    if (S.hideDrafts && pr.draft) return false;
    if (!reviewedMatch(pr)) return false;
    const labels = Array.isArray(pr.labels) ? pr.labels.map(l => s(l && l.name)) : [];
    const hay = [pr.title, pr.author, pr.branch, pr.base, pr.repo, "#" + pr.number, ...labels].map(s).join("\n").toLowerCase();
    return words.every(word => /^#\d+$/.test(word) ? word === "#" + pr.number : hay.includes(word));
  });
}
const isRunning = pr => rstate(rv(pr)) === "running" || reviewsOf(pr).some(r => rstate(r) === "running");
function visible(scope = queueScope()) {
  const base = SORTS[S.sort] || SORTS.updated;
  const cmp = S.status === "progress" ? (a, b) => (isRunning(b) ? 1 : 0) - (isRunning(a) ? 1 : 0) || base(a, b) : base;
  return scope.filter(statusMatch).sort(cmp);
}
function persist() {
  prefs.repo = S.repo; prefs.author = S.author; prefs.status = S.status; prefs.hideDrafts = S.hideDrafts; prefs.sort = S.sort; prefs.reviewed = S.reviewed;
  savePrefs();
}

/* Rendering */
function waitingText(pr) {
  const n = num(pr.waiting_findings);
  if (!(n > 0)) return "";
  return `Waiting for review of the latest commit: ${fmt(n)} finding${n === 1 ? "" : "s"} from the previous review will be re-checked. They are not counted as open until then.`;
}
function freshText(pr) {
  const f = pr.fresh;
  if (!f || f.state !== "stale") return "";
  if (f.superseded) return "The review of this commit was overtaken by newer findings and does not count.";
  if (f.base_changed) return "The base branch changed since this commit was reviewed.";
  const n = x => (Number.isFinite(Number(x)) && x !== null && x !== "" ? Number(x) : null), bits = [];
  if (n(f.commits)) bits.push(`${f.commits} new commit${f.commits === 1 ? "" : "s"}`);
  if (n(f.files)) bits.push(`${f.files_partial ? "at least " : ""}${f.files} file${f.files === 1 ? "" : "s"} changed`);
  const at = toMs(f.reviewed_at);
  const last = f.reviewed_sha ? `Last reviewed${Number.isFinite(at) ? " " + rel(at) : ""} at commit ${s(f.reviewed_sha)}` + (bits.length ? `. Since then: ${bits.join(", ")}.` : ".") : "";
  return (last + (f.rewritten ? " The branch history was rewritten (force push)." : "")).trim();
}
function statusBadge(pr) {
  const st = stateOf(pr), info = STATE[st];
  return el("span", { class: "badge " + info.cls, title: (st === "stale" && freshText(pr)) || info.label }, el("i", { class: "dot" + (st === "running" ? " pulse" : "") }), info.label);
}
function dash() { return el("span", { class: "dash", "aria-label": "Not available", text: "—" }); }
// The Last activity cell: the developer's newest commit on top, the reviewer's newest review under it, each with its time and who made it,
// all shown on the row (the tooltip only adds the exact date and time).
function activityCell(pr) {
  const line = (cls, label, ms, who) => el("div", { class: "upl " + cls, title: full(ms) },
    el("b", { text: label }), " ", el("time", { dateTime: new Date(ms).toISOString(), text: rel(ms), dataset: { ms: String(ms) } }),
    who ? el("span", { class: "who", text: who }) : null);
  const pushed = toMs(pr.pushed), updated = toMs(pr.updated), author = s(pr.pushed_by), rev = lastReview(pr);
  const dev = Number.isFinite(pushed) ? line("dev", "Commit", pushed, author ? "by " + author : "")
    : Number.isFinite(updated) ? line("dev", "Updated", updated, "on GitHub, comments included") : null;
  const review = Number.isFinite(rev.ms) ? line("rev", "Review", rev.ms, rev.model ? "by " + modelName(rev.model) : "") : null;
  return el("td", { class: "c-upd" }, dev, review, dev || review ? null : dash());
}
const CHECKS = { success: ["ok", "ok", "Checks passed"], failure: ["close", "bad", "Checks failed"], pending: ["clock", "warn", "Checks running"],
  unknown: ["clock", "warn", "CI ran but is incomplete: public CI waits for a merge of the base branch, or its results could not be read"] };

function glyph(r) {
  const st = rstate(r);
  if (st === "done") return el("i", { class: "dot" });
  if (st === "failed") return icon("close", true);
  if (st === "queued") return icon("clock", true);
  return el("i", { class: "dot pulse" });
}
function chipFor(pr, r) {
  const st = rstate(r), info = STATE[st], posted = postedOf(r);
  const open = !!S.drawer && S.drawer.key === keyOf(pr) && S.drawer.model === r.model;
  const count = num(pr.review_outcome?.by_model?.[r.model]);
  const label = st === "queued" && num(r.position) !== null ? `Queued, position ${r.position}` : info.label;
  const tip = `${modelName(r.model)}${r.effort ? " (" + effLabel(r.effort).toLowerCase() + ")" : ""}: ${label}${count > 0 ? `, ${fmt(count)} open finding${count === 1 ? "" : "s"}` : ""}${posted ? ", posted to GitHub" : ""}`;
  const mp = modelParts(r.model);
  return el("button", { class: "rchip " + info.cls + (count > 0 ? " has-fnd" : ""), type: "button", dataset: { act: "open", model: r.model }, title: tip, "aria-label": "Open review, " + tip, "aria-pressed": String(open) },
    glyph(r), el("span", { class: "rn", text: mp.name }), mp.via ? el("span", { class: "rv", text: mp.via }) : null, count > 0 ? el("span", { class: "rc", text: fmt(count) }) : null, posted ? icon("post", true) : null);
}

function queueOutcome(pr, reviews) {
  const result = pr.review_outcome, states = queueStates(pr), badges = [], extra = [], waiting = num(pr.waiting_findings);
  if (pr.draft && S.settings?.skip_draft_auto_review && !reviews.some(entryBusy) && stateOf(pr) !== "done") {
    badges.push(el("span", { class: "badge neu q-outcome", text: "Draft · Auto-review skipped",
      title: "Draft pull requests are skipped by auto-review until marked ready. Click Review to run manually." }));
  }
  if (waiting > 0) badges.push(el("span", { class: "badge warn q-outcome q-waiting", text: `${fmt(waiting)} finding${waiting === 1 ? "" : "s"} waiting for re-review`,
    title: "Findings from the previous review. The latest commit is not reviewed yet: they are re-checked then and are not counted as open." }));
  if (states.includes("findings")) {
    const label = `${fmt(result.open)} open finding${result.open === 1 ? "" : "s"}`;
    const entry = reviews.find(r => rstate(r) === "done" && result.by_model?.[r.model] > 0);
    const attrs = { class: "badge bad q-outcome", title: "Individual open or partly fixed findings across reviewers. The GitHub summary can group matching reports." };
    badges.push(entry ? el("button", { ...attrs, type: "button", dataset: { act: "open", model: entry.model },
      "aria-label": label + ", open review by " + modelName(entry.model) }, label) : el("span", attrs, label));
    const earlier = Object.entries(result.by_model || {}).filter(([model]) => !reviews.some(r => r.model === model && rstate(r) === "done"));
    if (earlier.length) extra.push(el("div", { class: "hint" }, "Earlier: ", ...earlier.flatMap(([model, count], i) => [i ? ", " : "",
      el("span", {}, `${modelName(model)} (${fmt(count)}) `, el("button", { class: "linkbtn", type: "button", text: "History", on: { click: () => {
        H.q.value = String(pr.number); H.repo.value = H.model.value = H.type.value = "all"; H.replaced.checked = true; showHistory(true);
      } } }))])));
  }
  if (num(result?.disproved) > 0) badges.push(el("span", { class: "badge ok q-outcome q-disproved", text: `${fmt(result.disproved)} disproved`,
    title: "Findings someone disproved in a reply (A-F1: DISPROVED — reason). They no longer count as open; security findings still block readiness." }));
  if (num(result?.checking) > 0) badges.push(el("span", { class: "badge warn q-outcome q-checking", text: `${fmt(result.checking)} explanation${result.checking === 1 ? "" : "s"} being checked`,
    title: "Replies that disprove or explain a finding are checked against the code by a model first. Until then the finding still counts as open." }));
  if (states.includes("failed")) badges.push(el("span", { class: "badge bad q-outcome", text: "Latest review failed",
    title: "The newest review failed. Any findings shown come from an earlier completed review. Run it again to retry." }));
  if (states.includes("ready_to_merge")) {
    badges.push(el("span", { class: "badge ok q-outcome", text: "Ready to merge",
      title: "CI passed, 0 open findings, and no merge blockers" }));
    badges.push(el("span", { class: "q-why muted", text: "CI passed, 0 open findings, no blockers" }));
  } else if (states.includes("done")) {
    const why = [];
    if (pr.draft) why.push("still in Draft");
    const isStacked = pr.base && !["main", "master", "nomad/dev"].includes(String(pr.base).toLowerCase());
    if (pr.checks !== "success") why.push(isStacked ? `stacked on ${pr.base} (merge parent PR first)` : "CI has not passed yet");
    if (Array.isArray(pr.not_ready) && pr.not_ready.length) why.push(...pr.not_ready);
    badges.push(el("span", { class: "badge neu q-outcome", text: "No open findings",
      title: "The completed reviews have no tracked findings open. This is not a merge approval." }));
    if (why.length) badges.push(el("span", { class: "q-why muted", text: "Not ready: " + why.join(" · "), title: why.join("; ") }));
  }
  const reg = pr.regression;
  if (reg && (reg.risk === "high" || reg.risk === "medium" || (reg.blocking_reasons && reg.blocking_reasons.length))) {
    const isHigh = reg.risk === "high" || (reg.blocking_reasons && reg.blocking_reasons.length > 0);
    const label = isHigh ? "Regression risk" : "Regression advisory";
    const flagsText = (reg.blocking_reasons && reg.blocking_reasons.length ? reg.blocking_reasons : reg.flags || []).join("; ");
    const tip = `${label} (${reg.risk}): ${flagsText || "Diff or CodeGraph regression signals detected"}`;
    const entry = reviews.find(r => rstate(r) === "done") || reviews[0];
    const cls = `badge ${isHigh ? "bad" : "warn"} q-outcome q-regression`;
    badges.push(entry
      ? el("button", { class: cls, type: "button", title: tip, dataset: { act: "open", model: entry.model }, "aria-label": tip }, label)
      : el("span", { class: cls, title: tip }, label));
  }
  if (result?.unavailable) badges.push(el("span", { class: "badge bad q-outcome", text: "Findings unavailable", title: "The saved findings could not be read. Check the server logs." }));
  if (states.includes("incomplete") && !result?.unavailable) badges.push(result.held > 0 ? el("span", { class: "badge warn q-outcome", text: `${fmt(result.held)} finding${result.held === 1 ? "" : "s"} held back`,
    title: "The second check did not answer, so these findings were not confirmed and are not shown as open. Re-review to retry." })
    : el("span", { class: "badge warn q-outcome", text: "Review incomplete",
    title: "The review did not cover the full diff or did not report findings in a readable format." }));
  return [badges.length ? el("div", { class: "q-badges" }, ...badges) : null, ...extra].filter(Boolean);
}

function rowSpine(pr) {
  const st = stateOf(pr), states = queueStates(pr);
  if (isRunning(pr)) return "running";
  if (anyBusy(pr)) return "queued";
  if (pr.checks === "failure" || states.includes("findings") || states.includes("failed")) return "failed";
  if (pr.checks === "pending" || pr.checks === "unknown" || st === "stale" || states.includes("incomplete")) return "stale";
  if (st === "done" && states.includes("done")) return "done";
  return st;
}
function rowFor(pr) {
  const k = keyOf(pr), sel = S.selected.has(k);
  const name = `${shortRepo(pr.repo)} #${pr.number}`;
  const url = safeUrl(pr.url);
  const tr = el("tr", { class: `pr s-${rowSpine(pr)}` + (sel ? " sel" : "") + (S.cursor === k ? " cur" : ""), dataset: { key: k } });

  tr.append(el("td", { class: "c-sel" }, el("input", { type: "checkbox", checked: sel, "aria-label": "Select " + name, dataset: { act: "sel" } })));
  const title = s(pr.title) || "(untitled)";
  const tl = url ? el("a", { class: "tl", href: url, target: "_blank", rel: "noopener noreferrer", title, text: title, dataset: { act: "title" } }) : el("span", { class: "tl", title, text: title });
  const meta = el("div", { class: "pr-meta" },
    el("span", { class: "pr-ref", title: s(pr.repo), text: name }),
    pr.author ? el("span", { text: s(pr.author) }) : null);
  const adds = num(pr.additions), dels = num(pr.deletions), files = num(pr.changed_files), commits = num(pr.commits);
  if (files !== null || commits !== null) meta.append(el("span", { text: [
    files === null ? "" : fmt(files) + (files === 1 ? " file" : " files"),
    commits === null ? "" : fmt(commits) + (commits === 1 ? " commit" : " commits")
  ].filter(Boolean).join(", ") }));
  if (adds !== null || dels !== null) meta.append(el("span", {},
    adds !== null ? el("span", { class: "add", text: "+" + fmt(adds) }) : null,
    adds !== null && dels !== null ? " " : null,
    dels !== null ? el("span", { class: "del", text: "−" + fmt(dels) }) : null));
  const labels = Array.isArray(pr.labels) ? pr.labels.filter(l => l && l.name) : [];
  const more = el("div", { class: "pr-more" },
    pr.branch ? el("span", { class: "br", title: s(pr.branch), text: s(pr.branch) }) : null,
    pr.branch && pr.base ? el("span", { text: "→" }) : null,
    pr.base ? el("span", { class: "br", title: s(pr.base), text: s(pr.base) }) : null,
    ...labels.slice(0, 2).map(l => el("span", { class: "lab", title: s(l.name), text: s(l.name) })),
    labels.length > 2 ? el("span", { class: "lab", title: labels.slice(2).map(l => s(l.name)).join(", "), text: "+" + (labels.length - 2) }) : null);
  tr.append(el("td", { class: "c-title" },
    el("div", { class: "t" },
      pr.draft ? el("span", { class: "chip draft-badge", text: "Draft", title: S.settings?.skip_draft_auto_review ? "Draft PR — skipped by auto-review until marked ready" : "Draft PR" }) : null,
      tl,
      !pr.draft && Array.isArray(pr.not_ready) && pr.not_ready.length ?
        el("span", { class: "chip warn", text: "Not ready for review", title: pr.not_ready.join("; ") }) : null),
    meta, more.children.length ? more : null));
  const ck = CHECKS[pr.checks];
  const isStackedNoCi = !ck && pr.base && !["main", "master", "nomad/dev"].includes(String(pr.base).toLowerCase());
  const isBaseConflict = pr.checks === "unknown" && (pr.checks_reason === "base_conflict" || pr.conflicts);
  const ciText = isBaseConflict ? "Conflict" : ({ success: "Passed", failure: "Failed", pending: "Running", unknown: "Incomplete" })[pr.checks] || (isStackedNoCi ? "Stacked (no CI)" : "No checks");
  const ciTip = (isBaseConflict ? "Merge conflict with base branch — PR can still be reviewed" : ck ? ck[2] : isStackedNoCi ? `Stacked PR targeting ${pr.base}; public CI runs once retargeted to main` : "No CI checks reported yet") + " — click to inspect live CI jobs, running tests, and errors";
  tr.append(el("td", { class: "c-checks" },
    el("button", { class: "pr-ci pr-ci-btn " + (ck ? "chk " + ck[1] : "dash"), type: "button", dataset: { act: "ci" }, "aria-label": ciTip, title: ciTip },
      ck ? icon(ck[0]) : null, ciText)));

  tr.append(activityCell(pr));

  const list = reviewsOf(pr);
  tr.append(el("td", { class: "c-rev" }, ...queueOutcome(pr, list),
    list.length ? el("div", { class: "rchips" }, ...list.map(r => chipFor(pr, r))) : num(pr.waiting_findings) > 0 && stateOf(pr) === "stale" ? null : statusBadge(pr)));

  tr.append(el("td", { class: "c-act" }, runCell(pr, list, name)));
  return tr;
}

// The Run cell: one button that reviews with the row's model and depth, and a menu beside it to pick another model or depth for this row.
// The model and depth come from the server defaults unless overridden for this pull request.
function runCell(pr, list, name) {
  const k = keyOf(pr), model = modelFor(pr), effort = effortFor(pr), mine = list.find(r => r.model === model), isBusy = !!mine && entryBusy(mine);
  if (!isBusy && pr.checks === "failure") return ciCell(pr, name);
  const returning = list.length || stateOf(pr) === "stale";
  const label = returning ? "Re-review" : "Review", primary = returning ? "" : " primary";
  const go = isBusy ? liveButton(pr, mine, name) : el("button", {
    class: "btn sm go" + primary, type: "button", dataset: { act: "run" }, disabled: !canReview(model),
    "aria-label": `${label} ${name} with ${modelName(model)}, ${effLabel(effort).toLowerCase()} depth`, text: label,
  });
  const more = isBusy ? el("button", {
    class: "btn sm more cancel", type: "button", dataset: { act: "cancel", model: mine.model },
    "aria-label": `Cancel the ${modelName(mine.model)} review of ${name}`, text: "Cancel",
  }) : el("button", {
    class: "btn sm more" + (isBusy ? "" : primary), type: "button", dataset: { act: "options" }, "aria-haspopup": "menu", "aria-expanded": String(EM.key === k && !EM.root.hidden),
    "aria-label": `Model and depth for ${name}: ${modelName(model)}, ${effLabel(effort)}`, disabled: !canReview(),
  }, icon("down"));
  const own = S.rowModel.has(k) && model !== baseModel(), deep = S.rowEffort.has(k) && effort !== baseEffort();
  const pick = !isBusy && (own || deep) ? el("div", { class: "pick" }, own ? "With " : null, own ? el("b", { text: modelName(model) }) : null,
    own && deep ? ", " : null, deep ? el("span", { text: (own ? effLabel(effort).toLowerCase() : effLabel(effort)) + " depth" }) : null) : null;
  return el("div", { class: "act" }, el("div", { class: "split" }, go, more), pick);
}

// The Actions cell of a pull request whose CI is failing: it says what is needed instead of offering a review. A review can still be started on
// purpose (the person is asked first, see runOne).
function ciCell(pr, name) {
  return el("div", { class: "act ci-wait" },
    el("span", { class: "ci-status bad", title: "CI is failing, so a review is not needed yet. Fix CI first." }, icon("close", true), "CI fix required"),
    el("button", { class: "btn sm", type: "button", dataset: { act: "run" }, disabled: !canReview(modelFor(pr)), "aria-label": `Review ${name} anyway`, text: "Review anyway" }));
}

// The Run cell of a running or queued review: the stage it is in and how long it has been there, then what the model is doing right now
// (the server sends both with the list as `live`). It opens the live page for that review.
function liveButton(pr, r, name) {
  const queued = rstate(r) === "queued", lv = r.live && typeof r.live === "object" ? r.live : null;
  const pos = num(r.position), total = num(r.queue_total);
  const top = queued ? (pos !== null ? `Queued, ${pos}${total ? " of " + total : ""}` : "Queued") : s(lv && lv.step) || "Starting";
  const sub = queued ? (pos === null ? "Waiting for the server" : pos > 1 ? `${pos - 1} ahead in the queue` : "Next in line") : lv ? s(lv.doing) || s(lv.detail) : "";
  const since = !queued && lv ? num(lv.since) : null;
  return el("button", {
    class: "btn sm go live", type: "button", dataset: { act: "live", model: r.model }, title: [top, sub].filter(Boolean).join(": "),
    "aria-label": `${modelName(r.model)} review ${queued ? "queued" : "running"}: ${top}${sub ? ", " + sub : ""}. Open its live progress, ${name}`,
  }, el("span", { class: "l1" }, queued ? icon("clock", true) : el("i", { class: "dot pulse" }), el("span", { class: "w", text: top }),
    since !== null ? el("span", { class: "e", dataset: { since: String(since) }, text: clock(srvNow() - since) }) : null),
  sub ? el("span", { class: "l2", text: sub }) : null);
}

function renderSkeleton() {
  put(rowsEl);
  for (let i = 0; i < 8; i++) rowsEl.append(el("tr", { class: "sk" }, el("td", { colSpan: 6 }, el("div", { class: "bar", style: { width: 40 + ((i * 17) % 50) + "%" } }))));
}

function showEmpty() {
  const filtered = S.prs.length > 0;
  let h, p, btn = null;
  if (filtered) {
    h = "No pull requests match these filters"; p = "Try a different search term, or clear the filters to see all open pull requests.";
    btn = el("button", { class: "btn", type: "button", text: "Clear filters", on: { click: clearFilters } });
  } else if (S.limit) {
    h = "GitHub quota used up"; p = limitText(S.limit);
  } else if (S.loadError) {
    h = "Could not load pull requests"; p = S.loadError + ". Check your connection, then select Retry.";
    btn = el("button", { class: "btn", type: "button", text: "Retry", on: { click: () => load(true) } });
  } else if (!S.configured.github) {
    h = "GitHub is not connected"; p = "Add the GitHub token on the server, then refresh to list pull requests.";
  } else if (S.error) {
    h = "Pull requests are unavailable"; p = S.error;
    btn = el("button", { class: "btn", type: "button", text: "Refresh", on: { click: () => load(true) } });
  } else {
    h = "No open pull requests"; p = "Nothing is waiting for review. New pull requests appear here as soon as they are opened.";
    btn = el("button", { class: "btn", type: "button", text: "Refresh", on: { click: () => load(true) } });
  }
  put(emptyEl, ...[icon("search"), el("h2", { text: h }), el("p", { text: p }), btn].filter(Boolean));
  emptyEl.hidden = false;
}

function captureFocus() {
  const a = document.activeElement;
  if (!a || !rowsEl.contains(a)) return null;
  const tr = a.closest("tr[data-key]");
  return tr && a.dataset.act ? { k: tr.dataset.key, act: a.dataset.act, model: a.dataset.model } : null;
}
function focusRow(k, act, model) {
  const tr = [...rowsEl.rows].find(r => r.dataset.key === k);
  if (!tr) return;
  const t = [...tr.querySelectorAll(`[data-act="${act}"]`)].find(x => !model || x.dataset.model === model);
  if (!t || t.disabled) return false;
  t.focus({ preventScroll: true });
  return document.activeElement === t;
}

function renderTable() {
  const keep = captureFocus();
  const scope = S.loaded ? queueScope() : [];
  S.view = visible(scope);
  renderStats(scope);
  put(rowsEl);
  const hasFilters = !!S.q.trim() || S.repo !== "all" || S.author !== "all" || S.status !== "all" || S.reviewed !== "all" || S.hideDrafts;
  resetFiltersEl.hidden = !hasFilters;
  const count = S.loaded ? (S.loadError && !S.fetchedAt ? "Unavailable" : `${S.view.length} of ${S.prs.length} open`) : "Loading…";
  if (queueCountEl.textContent !== count) queueCountEl.textContent = count;
  emptyEl.hidden = true;
  tbl.hidden = false;
  if (!S.loaded) renderSkeleton();
  else if (!S.view.length) { tbl.hidden = true; showEmpty(); }
  else for (const pr of S.view) rowsEl.append(rowFor(pr));
  if (keep) focusRow(keep.k, keep.act, keep.model);
  updateSelectionUi();
}
function replaceRow(k) {
  const pr = byKey.get(k), old = [...rowsEl.rows].find(r => r.dataset.key === k);
  if (!pr || !old) return;
  const keep = captureFocus();
  old.replaceWith(rowFor(pr));
  if (keep) focusRow(keep.k, keep.act, keep.model);
}

function renderStats(scope = queueScope()) {
  const c = Object.fromEntries([...LEDGER, ...DONE_TABS, ...BLOCKED_TABS].map(([k]) => [k, 0]));
  c.total = scope.length;
  for (const pr of scope) for (const k of queueStates(pr)) c[k]++;
  for (const [k, , f] of LEDGER) {
    statEls[k].n.textContent = S.loaded ? String(c[k]) : "–";
    statEls[k].b.setAttribute("aria-pressed", String(f === "blocked" ? inBlocked(S.status) : f === "done" ? inDone(S.status) : S.status === f));
  }
  const tabs = $("#queueSubTabs");
  const activeGroup = inBlocked(S.status) ? BLOCKED_TABS : inDone(S.status) ? DONE_TABS : null;
  tabs.hidden = !activeGroup;
  if (tabs.hidden) return;
  put(tabs, ...activeGroup.map(([k, label]) => el("button", { class: "btn sm", type: "button", dataset: { k }, "aria-pressed": String(S.status === k),
    on: { click: () => { S.status = k; statusEl.value = k; persist(); renderTable(); } } }, `${label} `, el("span", { class: "n", text: S.loaded ? String(c[k]) : "–" }))));
}

function renderRepos() {
  const counts = new Map();
  for (const pr of S.prs) counts.set(pr.repo, (counts.get(pr.repo) || 0) + 1);
  if (S.repo !== "all" && !counts.has(S.repo)) counts.set(S.repo, 0);
  const repos = [...counts].sort(([a], [b]) => a.localeCompare(b));
  const names = new Map();
  for (const [repo] of repos) names.set(shortRepo(repo), (names.get(shortRepo(repo)) || 0) + 1);
  fillSelect(reposEl, ["all", ...repos.map(([repo]) => repo)], repo => repo === "all" ? "All repositories" :
    `${names.get(shortRepo(repo)) > 1 ? repo : shortRepo(repo)} (${counts.get(repo)})`, S.repo, JSON.stringify(repos));
}

function renderAuthors() {
  const names = [...new Set(S.prs.map(p => s(p.author)).filter(Boolean))].sort((a, b) => a.localeCompare(b));
  if (S.author !== "all" && !names.includes(S.author)) names.push(S.author);
  const counts = new Map();
  for (const pr of S.prs) counts.set(s(pr.author), (counts.get(s(pr.author)) || 0) + 1);
  fillSelect(authorEl, ["all", ...names], name => name === "all" ? "All authors" : `${name} (${counts.get(name) || 0})`,
    S.author, JSON.stringify(names.map(name => [name, counts.get(name) || 0])));
}

function limitText(l) {
  const date = new Date(Number(l.until) * 1000);
  const at = Number.isNaN(date.getTime()) ? "the time requested by GitHub" : Number(l.until) - Date.now() / 1000 >= 86400 ? date.toLocaleString() : date.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  return l.reserved ? `GitHub quota is almost used up. Background checks are paused until ${at} so your own actions still work.` : `GitHub quota used up, resumes at ${at}. Showing the last data.`;
}

function renderNotices() {
  put(noticesEl);
  const add = (text, cls, action) => noticesEl.append(el("div", { class: "notice " + (cls || "") }, el("span", { text }), action));
  if (DEMO) add("Demo mode: you are looking at sample data. Nothing is sent to the server.");
  if (S.loaded && !S.configured.github) add("The GitHub token is not on the server yet, so pull requests cannot be listed.", "warn");
  if (S.loaded && S.settings && S.settings.owner_set === false) add("Settings are locked: the server has no SETTINGS_OWNERS set. Add the owner's GitHub login to SETTINGS_OWNERS in the server's .env and restart it.", "warn");
  if (S.loaded && !S.configured.claude && !S.configured.opencode && !S.configured.meta) add("No reviewer is set up on the server yet (Claude sign-in, Meta API key or OpenCode API key), so reviews cannot run.", "warn");
  if (S.limit) add(limitText(S.limit), "warn");
  if (S.error && S.configured.github) add(S.error, "bad");
  if (S.loadError) add((S.fetchedAt ? "Refresh failed. Showing the last loaded pull requests. " : "Could not load pull requests. ") + S.loadError, "bad", el("button", { class: "btn sm", type: "button", text: "Retry", on: { click: () => load(true) } }));
}

function renderUpdated() {
  const stale = S.loadError || S.error || S.limit;
  updatedEl.dataset.state = stale ? (S.fetchedAt ? "stale" : "error") : "ok";
  if (!S.fetchedAt) { updatedEl.textContent = stale ? "Refresh failed" : "Loading…"; updatedEl.removeAttribute("title"); return; }
  updatedEl.textContent = (stale ? "Last data " : "Updated ") + new Date(S.fetchedAt).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }) + (DEMO ? " (demo)" : "");
  updatedEl.title = full(S.fetchedAt);
}

function fillSelect(sel, values, labelFn, current, key = values.join(",")) {
  if (sel.dataset.v !== key) { sel.dataset.v = key; put(sel, ...values.map(v => el("option", { value: v, text: labelFn(v) }))); }
  sel.value = values.includes(current) ? current : values[0];
}
function syncBatch() {
  fillSelect(batchModelEl, S.models, modelName, S.batch.model || defaultModel());
  fillSelect(batchEffortEl, S.efforts, effLabel, S.batch.effort || defaultEffort());
}

function updateSelectionUi() {
  const n = S.view.filter(p => S.selected.has(keyOf(p))).length;
  selAll.checked = S.view.length > 0 && n === S.view.length;
  selAll.indeterminate = n > 0 && n < S.view.length;
  selAll.disabled = !S.view.length;
  const hidden = S.selected.size - n;
  const hiddenText = hidden ? `${hidden} selected outside filters` : "";
  if (hiddenSelectionEl.textContent !== hiddenText) hiddenSelectionEl.textContent = hiddenText;
  hiddenSelectionEl.hidden = !hidden;
  clearSelectionEl.hidden = !S.selected.size;
  batchEl.hidden = !n && !S.batchPending;
  selCountEl.textContent = String(n);
  batchModelEl.disabled = batchEffortEl.disabled = S.batchPending || !n || !canReview();
  reviewSelEl.disabled = S.batchPending || !n || !canReview(batchModelEl.value);
  reviewSelEl.setAttribute("aria-busy", String(S.batchPending));
  if (reviewAllEl && allCountEl) {
    allCountEl.textContent = String(S.view.length);
    reviewAllEl.hidden = !S.view.length;
    reviewAllEl.disabled = S.batchPending || !S.view.length || !canReview(batchModelEl.value || defaultModel());
    reviewAllEl.setAttribute("aria-busy", String(S.batchPending));
  }
}

function renderAll() {
  renderNotices(); renderStats(); renderRepos(); renderAuthors(); renderTable(); renderUpdated(); syncBatch(); syncDrawer();
  if (!RD.root.hidden) paintReady();
}

/* Cursor and selection */
function setCursor(k, scroll) {
  S.cursor = k;
  for (const tr of rowsEl.rows) {
    const on = tr.dataset.key === k;
    tr.classList.toggle("cur", on);
    if (on && scroll) tr.scrollIntoView({ block: "nearest" });
  }
}
function moveCursor(dir) {
  if (!S.view.length) return;
  const idx = S.view.findIndex(p => keyOf(p) === S.cursor);
  const next = idx < 0 ? (dir > 0 ? 0 : S.view.length - 1) : Math.min(S.view.length - 1, Math.max(0, idx + dir));
  setCursor(keyOf(S.view[next]), true);
}
function toggleSel(k, on) {
  if (on) S.selected.add(k); else S.selected.delete(k);
  const tr = [...rowsEl.rows].find(r => r.dataset.key === k);
  if (tr) { tr.classList.toggle("sel", on); const cb = tr.querySelector('input[data-act="sel"]'); if (cb) cb.checked = on; }
  updateSelectionUi();
}
function clearFilters() {
  S.q = ""; qEl.value = ""; S.repo = "all"; S.author = "all"; authorEl.value = "all"; S.status = "all"; S.hideDrafts = false; S.reviewed = "all";
  statusEl.value = "all"; reviewedEl.value = "all"; hideEl.checked = false;
  persist(); renderStats(); renderRepos(); renderAuthors(); renderTable();
  qEl.focus({ preventScroll: true });
}

