/* Live CI inspector drawer: polls /review/api/ci through the server's GitHub App,
 * showing running jobs/test steps, step progress & durations, runner labels,
 * parsed failing tests/errors, and scrubbed error logs. */

const CI = {
  root: $("#ciDrawer"),
  title: $("#ciTitle"),
  sub: $("#ciSub"),
  body: $("#ciBody"),
  close: $("#ciClose"),
  refresh: $("#ciRefresh"),
  open: false,
  pr: null,
  trigger: null,
  timer: null,
  seq: 0,
  data: null,
  fullLogs: new Map(),
  openState: new Map(),
  scroll: new Map(),
};
const CI_POLL_MS = 10500;

function ciStopPoll() {
  if (CI.timer) { clearTimeout(CI.timer); CI.timer = null; }
}

function ciSchedulePoll() {
  if (!CI.data || !CI.data.running || document.hidden) return;
  CI.timer = setTimeout(() => { CI.timer = null; if (!document.hidden) loadCiDrawer(false); }, CI_POLL_MS);
}

function ciDur(sec) {
  if (sec === null || sec === undefined || !Number.isFinite(Number(sec))) return "";
  const n = Math.max(0, Math.round(Number(sec)));
  if (n < 60) return `${n}s`;
  const m = Math.floor(n / 60), r = n % 60;
  if (m < 60) return r ? `${m}m ${r}s` : `${m}m`;
  const h = Math.floor(m / 60), rm = m % 60;
  return `${h}h ${rm}m`;
}

function ciStateCls(status, conclusion) {
  if (conclusion === "failure" || conclusion === "timed_out" || conclusion === "action_required" || conclusion === "error") return "bad";
  if (conclusion === "success" || conclusion === "neutral" || conclusion === "skipped") return "ok";
  if (status === "in_progress" || status === "queued" || status === "waiting" || status === "pending") return "warn";
  return "neu";
}

function ciStateLabel(status, conclusion) {
  if (conclusion) return conclusion.replace(/_/g, " ");
  if (status === "in_progress") return "running";
  return (status || "unknown").replace(/_/g, " ");
}

function closeCiDrawer() {
  if (!CI.open) return;
  ciStopPoll();
  CI.open = false;
  CI.pr = null;
  CI.root.classList.remove("open");
  CI.root.setAttribute("aria-hidden", "true");
  if (!S.drawer && !H.open) D.scrim.classList.remove("open");
  if (CI.trigger && CI.trigger.isConnected) CI.trigger.focus({ preventScroll: true });
  CI.trigger = null;
}

function openCiDrawer(pr, trigger) {
  if (!pr) return;
  if (S.drawer) closeDrawer();
  if (H.open) closeHist();
  ciStopPoll();
  CI.open = true;
  CI.pr = pr;
  CI.trigger = trigger || null;
  CI.data = null;
  CI.fullLogs.clear();
  CI.openState.clear();
  CI.scroll.clear();
  CI.title.textContent = `CI — ${shortRepo(pr.repo)} #${pr.number}`;
  CI.sub.textContent = `${s(pr.title) || "(untitled)"} · ${(pr.sha || "").slice(0, 7)}`;
  put(CI.body, el("div", { class: "ci-loading", text: "Loading live CI jobs, steps, and error logs from GitHub App…" }));
  CI.root.classList.add("open");
  CI.root.setAttribute("aria-hidden", "false");
  D.scrim.classList.add("open");
  CI.body.focus({ preventScroll: true });
  loadCiDrawer(true);
}

async function ciGetJson(path) {
  const r = await call(path);
  if (!r.ok) throw new Error(s(r.body?.error) || "HTTP " + r.status);
  return r.body;
}

async function loadCiDrawer(force) {
  if (!CI.open || !CI.pr) return;
  ciStopPoll();
  const pr = CI.pr;
  const seq = ++CI.seq;
  if (CI.refresh) CI.refresh.disabled = true;
  try {
    const qs = new URLSearchParams({
      repo: pr.repo,
      number: String(pr.number),
      logs: "1",
      ...(pr.sha ? { sha: pr.sha } : {}),
      ...(force ? { refresh: "1" } : {}),
    });
    const data = await ciGetJson(`/review/api/ci?${qs.toString()}`);
    if (!CI.open || seq !== CI.seq) return;
    CI.data = data;
    renderCiDrawer(data);
    ciSchedulePoll();
  } catch (err) {
    if (!CI.open || seq !== CI.seq) return;
    put(CI.body, el("div", { class: "ci-err-box", text: "Could not load live CI status: " + (err?.message || String(err)) }));
    ciSchedulePoll();
  } finally {
    if (CI.refresh) CI.refresh.disabled = false;
  }
}

document.addEventListener("visibilitychange", () => {
  if (document.hidden || !CI.open || !CI.data || !CI.data.running) return;
  loadCiDrawer(false);
});

function ciJobKey(job) { return `${job.repo}:${job.id}`; }

function ciSaveView() {
  CI.scroll.set("body", CI.body.scrollTop);
  for (const pre of CI.body.querySelectorAll("pre[data-key]")) CI.scroll.set(pre.dataset.key, pre.scrollTop);
}

function ciRestoreView() {
  for (const pre of CI.body.querySelectorAll("pre[data-key]")) pre.scrollTop = CI.scroll.get(pre.dataset.key) || 0;
  CI.body.scrollTop = CI.scroll.get("body") || 0;
}

function ciDetails(key, openByDefault, ...kids) {
  const d = el("details", { class: "ci-steps-wrap", open: CI.openState.has(key) ? CI.openState.get(key) : openByDefault }, ...kids);
  d.addEventListener("toggle", () => { if (d.open === openByDefault) CI.openState.delete(key); else CI.openState.set(key, d.open); });
  return d;
}

async function loadFullJobLog(repo, jobId, pre, btn) {
  if (!repo || !jobId) return;
  btn.disabled = true;
  btn.textContent = "Loading log…";
  try {
    const qs = new URLSearchParams({ repo, job_id: String(jobId) });
    const data = await ciGetJson(`/review/api/ci/log?${qs.toString()}`);
    pre.textContent = data.log || "(empty log)";
    CI.fullLogs.set(`${repo}:${jobId}`, pre.textContent);
    btn.textContent = "Full log loaded";
    if (!pre.isConnected && CI.open && CI.data) renderCiDrawer(CI.data);
  } catch (err) {
    btn.disabled = false;
    btn.textContent = "Retry full log";
    toast("Could not load job log: " + (err?.message || String(err)), "bad");
  }
}

function renderCiJobCard(job) {
  const cls = ciStateCls(job.status, job.conclusion);
  const label = ciStateLabel(job.status, job.conclusion);
  const dur = ciDur(job.duration_sec);
  const prog = job.step_progress && job.step_progress.total
    ? `Step ${job.step_progress.done}/${job.step_progress.total}` : "";

  const metaBits = [
    job.workflow ? el("span", { class: "ci-meta-tag", text: job.workflow }) : null,
    job.runner ? el("span", { class: "ci-meta-tag", text: job.runner }) : null,
    prog ? el("span", { class: "ci-meta-tag", text: prog }) : null,
    dur ? el("span", { class: "ci-meta-tag", text: job.status === "in_progress" ? `elapsed ${dur}` : dur }) : null,
  ].filter(Boolean);

  const head = el("div", { class: "ci-job-head" },
    el("span", { class: `badge ${cls}`, text: label }),
    el("strong", { class: "ci-job-name", text: job.name }),
    job.html_url ? el("a", { class: "ci-link", href: safeUrl(job.html_url), target: "_blank", rel: "noopener noreferrer", text: "Open on GitHub" }) : null
  );
  const metaRow = metaBits.length ? el("div", { class: "ci-job-meta" }, ...metaBits) : null;

  let barEl = null;
  if (job.step_progress && job.step_progress.total > 0 && job.status === "in_progress") {
    const pct = Math.min(100, Math.round((job.step_progress.done / job.step_progress.total) * 100));
    barEl = el("div", { class: "ci-prog-bar" }, el("div", { class: "ci-prog-fill", style: `width:${Math.max(6, pct)}%` }));
  }

  const active = job.current_step
    ? el("div", { class: "ci-active-step" }, el("span", { class: "ci-pulse" }), el("span", { text: "Running: " + job.current_step }))
    : null;
  const failed = job.failed_steps && job.failed_steps.length
    ? el("div", { class: "ci-failed-step", text: "Failed step: " + job.failed_steps.join(", ") })
    : null;

  let failedTestsEl = null;
  if (job.failed_tests && job.failed_tests.length) {
    failedTestsEl = el("div", { class: "ci-tests-box" },
      el("div", { class: "ci-tests-h", text: `Failing tests & errors (${job.failed_tests.length})` }),
      el("ul", { class: "ci-tests-list" }, ...job.failed_tests.map(t => el("li", { text: t }))));
  }

  let stepsEl = null;
  if (job.steps && job.steps.length) {
    const openByDefault = job.status === "in_progress" || cls === "bad";
    const list = el("ul", { class: "ci-steps" }, ...job.steps.map(st => {
      const scls = ciStateCls(st.status, st.conclusion);
      const sdur = ciDur(st.duration_sec);
      return el("li", { class: "ci-step is-" + scls },
        el("span", { class: "ci-step-dot" }),
        el("span", { class: "ci-step-name", text: st.name }),
        el("span", { class: "ci-step-st", text: (sdur ? sdur + " · " : "") + ciStateLabel(st.status, st.conclusion) }));
    }));
    stepsEl = ciDetails("steps:" + ciJobKey(job), openByDefault,
      el("summary", { text: `Step timeline (${job.steps.length})` }), list);
  }

  let logEl = null;
  if (job.error_tail) {
    const loaded = CI.fullLogs.get(ciJobKey(job));
    const pre = el("pre", { class: "ci-log", text: loaded === undefined ? job.error_tail : loaded, dataset: { key: "log:" + ciJobKey(job) } });
    const fullBtn = job.id && job.repo ? el("button", {
      class: "btn sm", type: "button", text: loaded === undefined ? "Load full log" : "Full log loaded", disabled: loaded !== undefined,
      on: { click: () => loadFullJobLog(job.repo, job.id, pre, fullBtn) }
    }) : null;
    logEl = el("div", { class: "ci-log-wrap" },
      el("div", { class: "ci-log-bar" }, el("span", { text: "Error log excerpt" }), fullBtn),
      pre);
  }

  return el("div", { class: `ci-job is-${cls}` }, head, metaRow, barEl, active, failed, failedTestsEl, stepsEl, logEl);
}

function renderCiDrawer(data) {
  const sum = data.summary || { total: 0, passed: 0, running: 0, queued: 0, failed: 0 };
  const prMeta = data.pr || {};
  const updated = data.checked_at ? new Date(data.checked_at * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" }) : "";
  const branchInfo = prMeta.branch ? `${prMeta.branch}${prMeta.base ? " -> " + prMeta.base : ""}` : "";
  CI.sub.textContent = [branchInfo, (data.sha || "").slice(0, 7), data.running ? "Live polling" : "Updated " + updated].filter(Boolean).join(" · ");

  const parts = [];
  const overallCls = data.overall === "failure" ? "bad" : data.overall === "success" ? "ok" : data.overall === "pending" ? "warn" : "neu";
  const overallText = ({ success: "All checks passed", failure: "CI failing", pending: "CI running", none: "No CI reported", unknown: "CI incomplete" })[data.overall] || data.overall;
  parts.push(el("div", { class: "ci-overview" },
    el("div", { class: "ci-summary" },
      el("span", { class: `badge ${overallCls}`, text: overallText }),
      el("span", { class: "badge ok", text: `${sum.passed} passed` }),
      el("span", { class: "badge warn", text: `${sum.running} running` }),
      sum.queued ? el("span", { class: "badge neu", text: `${sum.queued} queued` }) : null,
      el("span", { class: sum.failed ? "badge bad" : "badge neu", text: `${sum.failed} failed` }),
      prMeta.url ? el("a", { class: "ci-link", href: safeUrl(prMeta.url), target: "_blank", rel: "noopener noreferrer", text: "Open PR" }) : null
    )));

  if (data.read_errors && data.read_errors.length) {
    parts.push(el("div", { class: "ci-err-box", text: "Partial read warning: " + data.read_errors.join("; ") }));
  }

  const jobs = data.jobs || [];
  const runningJobs = jobs.filter(j => j.status === "in_progress" || j.status === "queued" || j.status === "waiting");
  const failedJobs = jobs.filter(j => ciStateCls(j.status, j.conclusion) === "bad");
  const otherJobs = jobs.filter(j => !runningJobs.includes(j) && !failedJobs.includes(j));

  if (failedJobs.length) {
    parts.push(el("h3", { class: "ci-sec-h bad", text: `Failed jobs (${failedJobs.length})` }));
    for (const j of failedJobs) parts.push(renderCiJobCard(j));
  }

  const extraErrors = (data.errors || []).filter(e => !e.job_id);
  if (extraErrors.length) {
    parts.push(el("h3", { class: "ci-sec-h bad", text: `Check & status errors (${extraErrors.length})` }));
    for (const err of extraErrors) {
      parts.push(el("div", { class: "ci-job is-bad" },
        el("div", { class: "ci-job-head" },
          el("span", { class: "badge bad", text: err.workflow || "error" }),
          el("strong", { class: "ci-job-name", text: err.job }),
          err.html_url ? el("a", { class: "ci-link", href: safeUrl(err.html_url), target: "_blank", rel: "noopener noreferrer", text: "Open on GitHub" }) : null),
        err.excerpt ? el("pre", { class: "ci-log", text: err.excerpt }) : null));
    }
  }

  if (runningJobs.length) {
    parts.push(el("h3", { class: "ci-sec-h warn", text: `Running now (${runningJobs.length})` }));
    for (const j of runningJobs) parts.push(renderCiJobCard(j));
  }

  const wfs = data.workflow_runs || [];
  if (wfs.length && !jobs.length) {
    parts.push(el("h3", { class: "ci-sec-h", text: `Workflow runs (${wfs.length})` }));
    parts.push(el("ul", { class: "ci-status-list" }, ...wfs.map(w => el("li", {},
      el("span", { class: `badge ${ciStateCls(w.status, w.conclusion)}`, text: ciStateLabel(w.status, w.conclusion) }),
      el("strong", { text: w.name }),
      el("span", { class: "ci-st-desc", text: `${w.event || "run"} · attempt #${w.run_attempt || 1}` }),
      w.html_url ? el("a", { class: "ci-link", href: safeUrl(w.html_url), target: "_blank", rel: "noopener noreferrer", text: "Details" }) : null))));
  }

  if (otherJobs.length) {
    parts.push(el("h3", { class: "ci-sec-h", text: `Completed jobs (${otherJobs.length})` }));
    for (const j of otherJobs) parts.push(renderCiJobCard(j));
  }

  if ((data.statuses && data.statuses.length) || (data.check_runs && data.check_runs.length)) {
    const statusList = el("ul", { class: "ci-status-list" },
      ...(data.statuses || []).map(st => el("li", {},
        el("span", { class: `badge ${ciStateCls(st.state, st.state === "pending" ? null : st.state)}`, text: st.state }),
        el("strong", { text: st.context }),
        st.description ? el("span", { class: "ci-st-desc", text: st.description }) : null,
        st.target_url ? el("a", { class: "ci-link", href: safeUrl(st.target_url), target: "_blank", rel: "noopener noreferrer", text: "Details" }) : null)),
      ...(data.check_runs || []).map(cr => el("li", {},
        el("span", { class: `badge ${ciStateCls(cr.status, cr.conclusion)}`, text: ciStateLabel(cr.status, cr.conclusion) }),
        el("strong", { text: cr.name }),
        cr.title ? el("span", { class: "ci-st-desc", text: cr.title }) : null,
        cr.details_url ? el("a", { class: "ci-link", href: safeUrl(cr.details_url), target: "_blank", rel: "noopener noreferrer", text: "Details" }) : null)));
    parts.push(ciDetails("statuses", true,
      el("summary", { text: `Commit statuses & check runs (${(data.statuses || []).length + (data.check_runs || []).length})` }),
      statusList));
  }

  if (!jobs.length && !wfs.length && !(data.statuses || []).length && !(data.check_runs || []).length) {
    parts.push(el("div", { class: "ci-empty", text: "No CI checks, statuses, or workflow runs have reported for this commit yet." }));
  }

  ciSaveView();
  put(CI.body, ...parts);
  ciRestoreView();
}
