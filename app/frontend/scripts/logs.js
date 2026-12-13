/* Logs: errors and warnings the server ran into, newest first. #logs shows every source, #logs/<source> one source. The server removes keys
   and tokens from every entry before it stores it, so nothing secret reaches this page. Any developer can mark an entry resolved: the server
   keeps that for everyone, hides every entry of the same kind from the Open list, and lists it as open again if it happens again. */
const LG = { root: $("#logs"), btn: $("#logsBtn"), data: null, queryKey: "", error: "", loading: false, sub: "", q: "", since: 86400, status: "open", busy: "", from: "", prevHist: false, seq: 0, timer: 0, bulkKey: null, selected: new Set() };
const LOG_STATUSES = [["open", "Open"], ["resolved", "Resolved"], ["all", "All"]];
const LOG_SOURCES = [{ id: "", title: "All" }, { id: "review", title: "Reviews" }, { id: "check", title: "Second check" }, { id: "local", title: "Local model PC" },
  { id: "github", title: "GitHub" }, { id: "learning", title: "Learning" }, { id: "automation", title: "Automation" }, { id: "server", title: "Server" }];
const LOG_WINDOWS = [[3600, "Last hour"], [86400, "Last 24 hours"], [604800, "Last 7 days"], [2592000, "Last 30 days"]];
const logSource = id => LOG_SOURCES.find(x => x.id === id) || LOG_SOURCES[0];
const demoTrace = 'Traceback (most recent call last):\n  File "/app/pr_review.py", line 703, in process_job\n    run_job(repo, number, sha, model, effort, moved)\n  File "/app/pr_review.py", line 586, in run_claude\n    raise RuntimeError((out.stderr or out.stdout or "claude failed")[-400:])\nRuntimeError: API Error: 429 rate limited (key [removed])\n';
const demoLogs = [
  { id: "d1", at: nowS() - 240, source: "review", what: "Review failed", message: "API Error: 429 rate limited (key [removed])", repo: GT, number: 1043, sha: "9f3c2a1b4d5e6f70", model: "opus", trace: demoTrace },
  { id: "d2", at: nowS() - 1500, source: "github", what: "Posting the merge-block status failed", message: "HTTP Error 403: Forbidden (Resource not accessible by integration)", repo: GE, number: 880, sha: "1a2b3c4d5e6f7081", model: null, trace: "", repeats: 14, last_at: nowS() - 120 },
  { id: "d3", at: nowS() - 5400, source: "check", level: "warning", what: "Second check failed", message: "claude returned an empty result", repo: GT, number: null, sha: null, model: null, trace: "Traceback (most recent call last):\n  File \"/app/grading.py\", line 170, in check\nRuntimeError: claude returned an empty result\n" },
  { id: "d4", at: nowS() - 9000, source: "local", what: "Local model filter failed", message: "URLError: <urlopen error [Errno 111] Connection refused>", repo: GT, number: null, sha: null, model: null, trace: "" },
  { id: "d5", at: nowS() - 30000, source: "learning", what: "Learning data export failed", message: "HTTP Error 422: Unprocessable Entity (Reference already exists)", repo: GE, number: null, sha: null, model: null, trace: "" },
  { id: "d6", at: nowS() - 70000, source: "server", what: "GET /review/api/history failed", message: "KeyError: 'finished'", repo: null, number: null, sha: null, model: null, trace: "Traceback (most recent call last):\n  File \"/app/history.py\", line 40, in route\nKeyError: 'finished'\n" },
  { id: "d7", at: nowS() - 20000, source: "github", what: "Loading open pull requests failed", message: "HTTP Error 502: Bad Gateway", repo: GT, number: null, sha: null, model: null, trace: "" },
  { id: "d8", at: nowS() - 3000, source: "learning", what: "Committing the learning data failed", message: "HTTP Error 409: Conflict", repo: GT, number: null, sha: null, model: null, trace: "" },
];
// Resolved kinds of error in demo mode, keyed like the server's fingerprint: d7 stays resolved, d8 came back after it was resolved.
const demoLogKey = e => JSON.stringify([e.level || "error", e.source, e.what, s(e.message).slice(0, 300), e.repo, e.number, e.model]);
const demoLogMarks = new Map([[demoLogKey(demoLogs[6]), { at: nowS() - 15000, by: "example-user" }], [demoLogKey(demoLogs[7]), { at: nowS() - 8000, by: "example-user" }]]);
function demoLogStatus(e) {
  const m = demoLogMarks.get(demoLogKey(e)), out = Object.assign({}, e, { level: e.level || "error", status: "open", reopened: false });
  if (m) Object.assign(out, { resolved_by: m.by, resolved_at: m.at }, (e.last_at || e.at) <= m.at ? { status: "resolved" } : { reopened: true });
  return out;
}
function demoLogResolve(p) {
  if (p.action === "resolve_batch") {
    const ids = [...new Set(p.ids)], matched = demoLogs.filter(e => ids.includes(e.id));
    const keys = new Set(matched.filter(e => demoLogStatus(e).status === "open").map(demoLogKey));
    for (const k of keys) demoLogMarks.set(k, { at: nowS(), by: "example-user" });
    return { ok: true, status: 200, body: { resolved: keys.size, missing: ids.length - matched.length,
      unchanged: matched.filter(e => !keys.has(demoLogKey(e))).length } };
  }
  const e = demoLogs.find(x => x.id === p.id);
  if (!e) return { ok: false, status: 404, body: { error: "That entry is no longer in the log." } };
  const k = demoLogKey(e);
  if (p.action === "reopen") demoLogMarks.delete(k); else demoLogMarks.set(k, { at: nowS(), by: "example-user" });
  return { ok: true, status: 200, body: { status: p.action === "reopen" ? "open" : "resolved", entries: demoLogs.filter(x => demoLogKey(x) === k).length } };
}
const logLatest = e => e.last_at || e.at;
function demoLogRead(p) {
  const words = s(p.q).toLowerCase().split(/\s+/).filter(Boolean);
  let items = demoLogs.filter(e => (e.last_at || e.at) >= nowS() - p.since && words.every(w => [e.what, e.message, e.repo, e.model, e.trace].some(f => s(f).toLowerCase().includes(w)) || w.replace(/^#/, "") === s(e.number))).map(demoLogStatus);
  const inSrc = items.filter(e => !p.source || e.source === p.source);
  const status_counts = { open: inSrc.filter(e => e.status === "open").length, resolved: inSrc.filter(e => e.status === "resolved").length, all: inSrc.length };
  if (p.status !== "all") items = items.filter(e => e.status === p.status);
  items.sort((a, b) => logLatest(b) - logLatest(a));
  const counts = Object.fromEntries(LOG_SOURCES.filter(x => x.id).map(x => [x.id, items.filter(e => e.source === x.id).length]));
  if (p.source) items = items.filter(e => e.source === p.source);
  return { entries: items, more: false, counts, total: Object.values(counts).reduce((a, b) => a + b, 0), status: p.status, status_counts, retention: { max_entries: 2000, max_days: 30 } };
}
async function apiLogs(p) {
  if (DEMO) return { ok: true, status: 200, body: demoLogRead(p) };
  const q = new URLSearchParams({ since: String(Math.floor(Date.now() / 1000) - p.since), limit: "50", status: p.status });
  if (p.source) q.set("source", p.source);
  if (p.q) q.set("q", p.q);
  if (p.before) q.set("before", String(p.before));
  if (p.before && p.beforeId) q.set("before_id", String(p.beforeId));
  return call("/review/api/logs?" + q.toString());
}
async function apiLogMark(p) { return DEMO ? demoLogResolve(p) : call("/review/api/logs", { method: "POST", headers: { "Content-Type": "application/json", "X-Requested-With": "pr-review" }, body: JSON.stringify(p) }); }
// Resolve marks every entry of this kind resolved for everyone; Reopen undoes it. The list reloads, so a resolved entry leaves the Open list.
async function markLog(e, action) {
  if (LG.busy) return;
  LG.busy = s(e.id); paintLogs();
  try {
    const r = await apiLogMark({ action, id: s(e.id) });
    if (!r.ok) throw new Error(s(r.body.error) || "HTTP " + r.status);
    const n = Number.isInteger(r.body.entries) ? r.body.entries : 1, kind = e.level === "warning" ? "warning" : "error";
    toast(action === "reopen" ? `Marked the ${kind} open again.`
      : `Marked resolved for everyone${n > 1 ? `, with ${n - 1} more like it` : ""}. It shows as open again if it happens again.`, "ok");
  } catch (err) {
    toast("Could not change the entry: " + plain(err.message) + ".", "bad");
  }
  LG.busy = "";
  await loadLogs(false);
}
const logQueryKey = () => JSON.stringify([LG.sub, LG.q.trim(), LG.since, LG.status]);
const logIssueKey = e => DEMO ? demoLogKey(e) : s(e.fingerprint) || s(e.id);
function openLogIssues(entries) {
  const issues = new Map();
  for (const e of entries) if (e.status !== "resolved" && e.id && !issues.has(logIssueKey(e))) issues.set(logIssueKey(e), e.id);
  return issues;
}
function resetLogBulk() { LG.bulkKey = null; LG.selected.clear(); }
async function resolveLogSelection() {
  if (LG.busy || LG.loading || LG.bulkKey !== logQueryKey() || LG.queryKey !== LG.bulkKey) return;
  const ids = [...openLogIssues(LG.data.entries)].filter(([key]) => LG.selected.has(key)).map(([, id]) => id);
  if (!ids.length) return;
  LG.busy = "bulk"; paintLogs();
  try {
    const r = await apiLogMark({ action: "resolve_batch", ids });
    if (!r.ok || !Number.isInteger(r.body.resolved)) throw new Error(s(r.body.error) || "Unexpected server response");
    resetLogBulk();
    const { resolved, missing, unchanged } = r.body;
    toast(`Resolved ${resolved} issue${resolved === 1 ? "" : "s"} for everyone.`
      + (missing ? ` ${missing} no longer in the log.` : "")
      + (unchanged ? ` ${unchanged} already resolved.` : ""), "ok");
    if (!LG.root.hidden) await loadLogs(false);
  } catch (err) {
    toast("Could not resolve the selected issues: " + plain(err.message) + ".", "bad");
  } finally {
    LG.busy = ""; paintLogs();
  }
}
async function loadLogs(older) {
  clearTimeout(LG.timer);
  const seq = ++LG.seq, queryKey = logQueryKey();
  const tail = older && LG.queryKey === queryKey && LG.data && LG.data.entries.length ? LG.data.entries[LG.data.entries.length - 1] : null, last = tail ? logLatest(tail) : null;
  if (LG.bulkKey !== queryKey) resetLogBulk();
  LG.loading = true; LG.error = ""; paintLogs();
  try {
    const r = await apiLogs({ source: LG.sub, q: LG.q, since: LG.since, status: LG.status, before: last, beforeId: tail ? tail.id : "" });
    if (seq !== LG.seq || queryKey !== logQueryKey()) return;
    if (!r.ok || !Array.isArray(r.body.entries)) throw new Error(r.status === 404 ? "this server does not keep a log yet" : s(r.body.error) || "HTTP " + r.status);
    LG.data = last !== null && LG.data ? Object.assign({}, r.body, { entries: LG.data.entries.concat(r.body.entries) }) : r.body;
    LG.queryKey = queryKey;
    if (LG.bulkKey === queryKey) {
      const visible = openLogIssues(LG.data.entries);
      for (const key of LG.selected) if (!visible.has(key)) LG.selected.delete(key);
    }
  } catch (e) {
    if (seq !== LG.seq || queryKey !== logQueryKey()) return;
    LG.error = "Could not load the log: " + plain(e.message) + ".";
  }
  LG.loading = false;
  paintLogs();
}
const repoOk = r => /^[\w.-]+\/[\w.-]+$/.test(s(r));
function logRow(e, bulk, traceOpen) {
  const ms = toMs(logLatest(e)), src = logSource(e.source);
  const pr = repoOk(e.repo) && Number.isInteger(e.number)
    ? el("a", { href: `https://github.com/${e.repo}/pull/${e.number}`, target: "_blank", rel: "noopener noreferrer", text: `${shortRepo(e.repo)} #${e.number}` })
    : e.repo ? el("span", { text: shortRepo(e.repo) }) : el("span", { class: "hint", text: "—" });
  const rep = Number.isInteger(e.repeats) && e.repeats > 0 ? el("p", { class: "lgrep", text: `Happened ${e.repeats} more time${e.repeats === 1 ? "" : "s"}, last ${rel(toMs(e.last_at))}.` }) : null;
  const trace = s(e.trace) ? el("details", { class: "lgtrace", open: traceOpen }, el("summary", { text: "Stack trace" }), el("pre", { text: s(e.trace) })) : null;
  const done = e.status === "resolved", by = s(e.resolved_by) || "someone", when = rel(toMs(e.resolved_at));
  const res = done ? el("p", { class: "lgres", text: `Resolved by ${by}, ${when}.` })
    : e.reopened ? el("p", { class: "lgres back", text: `Came back after ${by} resolved it ${when}.` }) : null;
  const warnChip = e.level === "warning" ? el("span", { class: "chip warn", text: "Warning" }) : null;
  const backChip = e.reopened && !done ? el("span", { class: "chip bad", text: "Came back" }) : null;
  const busy = LG.busy === s(e.id);
  const act = el("button", { class: "btn" + (busy ? " loading" : ""), type: "button", disabled: !!LG.busy || bulk, dataset: { fid: done ? "lgreopen" : "lgresolve" },
    title: done ? "List it as open again" : "Mark this and every entry like it resolved, for everyone. It shows again if it happens again.",
    on: { click: () => markLog(e, done ? "reopen" : "resolve") } }, done ? null : icon("ok", true), done ? "Reopen" : "Resolve");
  const key = logIssueKey(e);
  const selected = bulk && !done && LG.selected.has(key);
  return el("tr", { class: done ? "done" : selected ? "lgselected" : null, dataset: { id: s(e.id), status: done ? "resolved" : e.reopened ? "reopened" : "open" } },
    bulk ? el("td", { class: "lg-pick" }, !done && e.id ? el("input", { type: "checkbox", checked: selected,
      disabled: !!LG.busy || LG.loading, "aria-label": "Select " + (s(e.what) || "log issue"),
      dataset: { fid: "lgpick-" + e.id }, on: { change: ev => {
        if (ev.target.checked) LG.selected.add(key); else LG.selected.delete(key);
        paintLogs();
      } } }) : null) : null,
    el("td", { class: "lg-when" }, el("time", { dateTime: Number.isFinite(ms) ? new Date(ms).toISOString() : "", title: full(ms), dataset: { ms: String(ms) }, text: rel(ms) })),
    el("td", { class: "lg-src" }, el("span", { class: "chip" + (e.source === "server" || e.source === "review" ? " bad" : e.source === "github" ? " warn" : ""), text: src.id ? src.title : cap(s(e.source) || "server") })),
    el("td", { class: "lg-msg" }, el("div", { class: "lgwhat" }, warnChip, backChip, s(e.what) || (e.level === "warning" ? "Warning" : "Error")),
      s(e.message) ? el("div", { class: "lgtext", text: s(e.message) }) : null, rep, res, trace),
    el("td", { class: "lg-pr" }, pr, e.sha ? el("div", { class: "hint mono", text: s(e.sha).slice(0, 7) }) : null),
    el("td", { class: "lg-model" }, e.model ? el("span", { text: modelName(e.model) }) : el("span", { class: "hint", text: "—" })),
    el("td", { class: "lg-act" }, act));
}
function paintLogs() {
  if (LG.root.hidden) return;
  const d = LG.queryKey === logQueryKey() ? LG.data : null, counts = (d && d.counts) || {}, src = logSource(LG.sub);
  const total = d ? (Number.isInteger(d.total) ? d.total : 0) : null;
  const tabs = el("nav", { class: "sptabs", "aria-label": "Log sources" },
    ...LOG_SOURCES.map(x => el("a", { href: x.id ? "#logs/" + x.id : "#logs", "aria-current": x.id === LG.sub ? "page" : null, dataset: { fid: "tab-" + (x.id || "all") } },
      x.title, d ? el("span", { class: "c", text: String(x.id ? counts[x.id] || 0 : total) }) : null)));
  const openTraces = new Set([...LG.root.querySelectorAll("details")].filter(x => x.open).map(x => x.closest("tr").dataset.id));
  const ae = document.activeElement, keepSearch = ae && ae.dataset && ae.dataset.fid === "lgq";
  const searchSelection = keepSearch && Number.isInteger(ae.selectionStart) ? [ae.selectionStart, ae.selectionEnd, ae.selectionDirection] : null;
  const search = el("div", { class: "search" }, icon("search"), el("label", { class: "sr", for: "lgq", text: "Search the log" }),
    el("input", { id: "lgq", type: "search", placeholder: "Search message, repository, model or #number", autocomplete: "off", value: LG.q, dataset: { fid: "lgq" },
      on: { input: ev => {
        LG.q = ev.target.value; if (LG.bulkKey !== logQueryKey()) resetLogBulk(); LG.seq++; LG.loading = true; LG.error = "";
        clearTimeout(LG.timer);
        if (!ev.isComposing) LG.timer = setTimeout(() => loadLogs(false), 250);
      } } }));
  const windowSel = el("select", { "aria-label": "Time range", dataset: { fid: "lgsince" }, on: { change: ev => { LG.since = Number(ev.target.value); loadLogs(false); } } },
    ...LOG_WINDOWS.map(([v, label]) => el("option", { value: String(v), text: label, selected: v === LG.since })));
  const sc = (d && d.status_counts) || {};
  const statusSeg = el("div", { class: "seg lgmetrics", role: "group", "aria-label": "Filter by log status", dataset: { fid: "lgstatus" } },
    ...LOG_STATUSES.map(([v, label]) => el("button", { type: "button", "aria-pressed": String(LG.status === v), dataset: { fid: "lgstatus-" + v },
      on: { click: () => { if (LG.status !== v) { LG.status = v; loadLogs(false); } } } }, el("span", { class: "lgmetric-label", text: label }), d && Number.isInteger(sc[v]) ? el("span", { class: "c", text: fmt(sc[v]) }) : null)));
  const entries = d ? d.entries : [], issues = openLogIssues(entries), bulk = LG.bulkKey === logQueryKey();
  const n = [...issues.keys()].filter(key => LG.selected.has(key)).length, locked = !!LG.busy || LG.loading;
  const controls = bulk ? el("div", { class: "lgbulk", role: "group", "aria-label": "Bulk resolve" },
    el("label", null, el("input", { type: "checkbox", checked: n > 0 && n === issues.size,
      indeterminate: n > 0 && n < issues.size, disabled: locked || !issues.size, dataset: { fid: "lgselect-all" },
      on: { change: ev => { LG.selected = new Set(ev.target.checked ? issues.keys() : []); paintLogs(); } } }), "Select all shown"),
    el("span", { class: "hint", role: "status", text: `${fmt(n)} of ${fmt(issues.size)} open issues selected` }),
    el("button", { class: "btn" + (LG.busy === "bulk" ? " loading" : ""), type: "button", dataset: { fid: "lgapply" },
      disabled: locked || !n, on: { click: resolveLogSelection } }, icon("ok", true), `Resolve selected (${fmt(n)})`),
    el("button", { class: "btn", type: "button", text: "Cancel", disabled: !!LG.busy, dataset: { fid: "lgcancel" },
      on: { click: () => { resetLogBulk(); paintLogs(); } } }))
    : issues.size ? el("div", { class: "lgbulk" }, el("button", { class: "btn", type: "button", text: "Bulk resolve",
      disabled: locked, dataset: { fid: "lgbulk" }, on: { click: () => {
        LG.bulkKey = logQueryKey(); LG.selected = new Set(issues.keys()); paintLogs();
        LG.root.querySelector('[data-fid="lgselect-all"]')?.focus();
      } } })) : null;
  const winLabel = (LOG_WINDOWS.find(w => w[0] === LG.since) || LOG_WINDOWS[1])[1].toLowerCase();
  const where = (src.id ? "in " + src.title + " " : "") + "in the " + winLabel;
  const empty = LG.q ? ["Nothing matches your search", "Try other words, a wider time range or another source."]
    : LG.status === "resolved" ? ["Nothing resolved", `Nothing was marked resolved ${where}.`]
    : LG.status === "open" && sc.resolved ? ["Nothing open", `Everything ${where} is resolved. Resolved shows it.`]
    : ["No errors", `Nothing went wrong ${where}.`];
  let body;
  if (!d) body = LG.error ? null : el("p", { class: "hint", text: "Loading…" });
  else if (!entries.length) body = el("div", { class: "lgempty" }, el("h4", { text: empty[0] }), el("p", { class: "hint", text: empty[1] }));
  else body = el("div", { class: "lgwrap" }, el("table", { class: "lgtbl" + (bulk ? " lgtbl-bulk" : ""), "aria-label": "Errors and warnings, newest first" },
    el("thead", null, el("tr", null, bulk ? el("th", { class: "lg-pick", scope: "col" }, el("span", { class: "sr", text: "Selected" })) : null,
      el("th", { class: "lg-when", scope: "col", text: "When" }), el("th", { class: "lg-src", scope: "col", text: "Source" }),
      el("th", { scope: "col", text: "What happened" }), el("th", { class: "lg-pr", scope: "col", text: "Pull request" }), el("th", { class: "lg-model", scope: "col", text: "Model" }),
      el("th", { class: "lg-act", scope: "col" }, el("span", { class: "sr", text: "Action" })))),
    el("tbody", null, ...entries.map(e => logRow(e, bulk, openTraces.has(s(e.id)))))));
  const top = LG.root.scrollTop;
  const tabOffset = LG.root.querySelector(".sptabs")?.scrollLeft;
  put(LG.root, el("div", { class: "sptop" },
    workspaceHeading("Logs", "lgTitle", "Track errors and warnings across reviews, GitHub, learning, and the server.",
      el("button", { class: "btn", type: "button", dataset: { fid: "back" }, text: "← Back", on: { click: () => logsBack() } })),
    tabs),
    el("div", { class: "spc", id: "lg-sec", role: "region", "aria-labelledby": "lg-h" },
      el("div", { class: "spsh" }, el("h3", { id: "lg-h", text: src.id ? src.title : "All errors and warnings" }),
        el("p", { text: (d && d.retention ? `Newest first. The server keeps the last ${fmt(d.retention.max_entries)} entries from the past ${d.retention.max_days} days, across restarts.` : "Newest first.")
          + " Resolve marks an entry and every one like it fixed for everyone; if it happens again it shows as open. Keys and tokens are removed before entries are saved." })),
      el("div", { class: "lgbar" }, statusSeg, el("div", { class: "lgfilters" }, search, windowSel,
        el("button", { class: "btn" + (LG.loading ? " loading" : ""), type: "button", dataset: { fid: "lgrefresh" }, disabled: LG.loading, on: { click: () => loadLogs(false) } }, icon("refresh"), "Refresh"),
        el("span", { class: "hint lgcount", role: "status", text: d ? `${fmt(entries.length)}${d.more ? "+" : ""} entries shown` : "" }))),
      LG.error ? el("div", { class: "callout warn", role: "status" },
        el("p", { text: LG.error + (d ? " Showing the last loaded results for these filters." : "") }),
        el("button", { class: "btn sm", type: "button", text: "Retry", on: { click: () => loadLogs(false) } })) : null,
      controls, body,
      d && d.more ? el("div", { class: "lgmore" }, el("button", { class: "btn", type: "button", disabled: LG.loading, text: "Load older entries", on: { click: () => loadLogs(true) } })) : null));
  LG.root.scrollTop = top;
  keepWorkspaceTabVisible(LG.root, tabOffset);
  if (!keepSearch && bulk && ae?.dataset?.fid?.startsWith("lg") && ae.type === "checkbox") {
    const next = [...LG.root.querySelectorAll("input[type=checkbox]")].find(i => i.dataset.fid === ae.dataset.fid);
    next?.focus({ preventScroll: true });
  }
  if (keepSearch) {
    const i = LG.root.querySelector("#lgq");
    if (i) {
      i.focus({ preventScroll: true });
      if (searchSelection) i.setSelectionRange(...searchSelection);
    }
  }
}
function hideLogsPage() {
  resetLogBulk(); LG.seq++; clearTimeout(LG.timer);
  LG.root.hidden = true; LG.btn.setAttribute("aria-pressed", "false");
  if (route().page === "logs") history.replaceState(null, "", location.pathname + location.search);
}
function openLogs(sub) {
  const first = LG.root.hidden;
  const next = LOG_SOURCES.some(x => x.id && x.id === sub) ? sub : "";
  const changed = next !== LG.sub;
  LG.sub = next;
  if (first) {
    closeEffortMenu(false);
    if (S.drawer) closeDrawer();
    LG.prevHist = H.on;
    LG.from = /^#(settings|learning)\b/.test(lastHash) ? lastHash : "";
    if (H.on) { closeHist(); H.bar.hidden = H.wrap.hidden = true; }
    for (const id of ["notices", "stats"]) { const n = document.getElementById(id); if (n) n.hidden = true; }
    document.querySelector(".toolbar:not(#histbar)").hidden = true;
    $("#tablewrap").hidden = true;
    LG.root.hidden = false;
    LG.btn.setAttribute("aria-pressed", "true");
    LG.data = null;
    loadLogs(false);
    LG.root.scrollTop = 0;
    const h = LG.root.querySelector("h2");
    if (h) h.focus();
  } else if (changed) loadLogs(false);
  else paintLogs();
}
function closeLogs(refocus) {
  if (LG.root.hidden) return;
  hideLogsPage();
  showHistory(LG.prevHist);
  if (refocus) LG.btn.focus();
}
// Back returns to the Settings or Learning page you came from, otherwise to the pull request list (or History, if that was open).
function logsBack() {
  const from = LG.from;
  LG.from = "";
  if (from) go(from); else leavePage();
}

