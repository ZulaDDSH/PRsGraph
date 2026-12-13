/* Learning page: everything the reviewer has learned, across every repository and organization the server reviews. Lessons, settings and the
   learning data are one set shared by all of them; each piece of evidence names its repository, and LP.filter ("" for all) only narrows what is
   shown. Self-contained: its own state, root element and API calls. Settings here save at once through /review/api/learning, apart from the main
   Settings page. */
const LP = { root: $("#learning"), btn: $("#learningBtn"), data: null, filter: "", busy: false, error: "", editing: null, addText: "", addPaths: "", prevHist: false, sub: "",
  back: "" };
// Where Back on the Learning page goes: the Settings section it was opened from (kept for this tab, so a reload keeps it), or the pull request list.
const LP_BACK_KEY = "pr-review-learning-back";
function learningBack(hash) {
  if (hash !== undefined) { LP.back = hash; try { if (hash) sessionStorage.setItem(LP_BACK_KEY, hash); else sessionStorage.removeItem(LP_BACK_KEY); } catch {} }
  if (!LP.back) { try { LP.back = s(sessionStorage.getItem(LP_BACK_KEY)); } catch {} }
  return /^#settings\/[a-z]+$/.test(LP.back) ? LP.back : "";
}
const pct = v => (v === null || v === undefined ? "n/a" : Math.round(Number(v) * 100) + "%");
const LSTATUS = { candidate: ["Waiting", "warn"], active: ["Active", "ok"], disabled: ["Off", ""] };
const LSOURCE = { learned: "learned from outcomes", teach: "taught from feedback", manual: "added by a person", proposed: "proposed from past outcomes", disproval: "a developer or agent disproved a finding" };
const LSCOPE = { pr: "that pull request only", repo: "every pull request in its repository", org: "every repository" };
// A pull request link named with its repository (loader#12), since lessons and evidence come from every repository.
const prLink = (repo, n) => s(repo) ? el("a", { href: `https://github.com/${s(repo)}/pull/${Number(n)}`, target: "_blank", rel: "noopener noreferrer", title: `${s(repo)} #${Number(n)}`, text: `${shortRepo(repo)}#${Number(n)}` })
  : el("span", { text: "#" + Number(n) });
const prRef = x => (x && typeof x === "object" ? prLink(x.repo, x.number) : prLink("", x));
const lpRepos = () => (LP.data && Array.isArray(LP.data.repos) ? LP.data.repos.map(s) : []);
// What the filter shows: lessons learned in that repository (and those written for every repository), and its outcome counts.
function lpView(d) {
  if (!LP.filter) return d;
  const m = d.metrics || {}, own = (m.by_repo || {})[LP.filter];
  return Object.assign({}, d, { lessons: (d.lessons || []).filter(l => !(l.repos || []).length || (l.repos || []).includes(LP.filter)),
    fixed_examples: (d.fixed_examples || []).filter(e => s(e.repo).toLowerCase() === LP.filter.toLowerCase()),
    metrics: { total: own || {}, by_repo: own ? { [LP.filter]: own } : {}, filtered: true } });
}
async function lpAct(payload, done) {
  if (LP.busy) return;
  LP.busy = true; paintLearning();
  try {
    const r = await apiLearningSave(payload);
    if (r && Array.isArray(r.lessons)) LP.data.lessons = r.lessons;
    if (r && r.settings) LP.data.settings = r.settings;
    if (r && r.state) toast(r.state === "updated" ? "Learning data committed to the repositories that changed. " : r.state === "same" ? "Every repository already has this learning data."
      : r.state === "mixed" ? "Learning data committed where it changed. The Logs page lists any repository that failed. " : r.state === "failed" ? "Could not commit the learning data. The Logs page has the reason."
      : "Learning data written on the server.", r.state === "failed" ? "bad" : "ok", 9000,
      safeUrl(r.url) ? el("a", { href: safeUrl(r.url), target: "_blank", rel: "noopener noreferrer", text: "Open the pull request" }) : null);
    if (done) done(r);
  } catch (e) { toast("Could not save: " + plain(e.message) + ".", "bad"); }
  LP.busy = false; paintLearning();
}
const lpSet = patch => (settingsReadOnly() ? undefined : lpAct(Object.assign({ action: "settings" }, patch)));
// Learning sections with switches only the dashboard owner may change (the server refuses anyone else).
const LP_OWNER = ["outcomes"];
const LP_OWNER_ONLY = "Only the dashboard owner can change these switches. You can look at them here.";
function lpToggle(id, label, desc, on, patch, disabled) {
  return setRow(label, [el("p", { id: id + "Desc", class: "hint", text: desc })],
    [el("button", { class: "switch", type: "button", role: "switch", "aria-checked": String(!!on), "aria-labelledby": id + "Lbl", "aria-describedby": id + "Desc", disabled: LP.busy || !!disabled || settingsReadOnly(), dataset: { key: Object.keys(patch(true))[0] }, on: { click: () => lpSet(patch(!on)) } })], id + "Lbl");
}
function lpChoice(label, values, cur, fmt, onPick, disabled, key) {
  return setRow(label, [], [el("div", { class: "seg", role: "group", "aria-label": label }, ...values.map(v => el("button", { type: "button", "aria-pressed": String(v === cur), disabled: LP.busy || !!disabled || settingsReadOnly(), dataset: { key, value: String(v) }, text: fmt(v), on: { click: () => v !== cur && onPick(v) } })))]);
}
function lpOverview(d) {
  const m = d.metrics || {}, t = m.total || {};
  const fixes = Array.isArray(d.fixed_examples) ? d.fixed_examples : [];
  const stat = (label, value) => el("div", { class: "qs" }, el("span", { class: "ql", text: label }), el("span", { class: "qv", text: s(value) }));
  const by = (o, name) => Object.entries(o || {}).map(([k, b]) => `${name(k)} ${pct(b.fix_rate)} of ${b.raised}`).join(" · ");
  const bars = (title, o, name) => {
    const entries = Object.entries(o || {});
    if (!entries.length) return null;
    return el("div", { class: "lp-bars" }, el("h4", { text: title }), ...entries.map(([k, b]) => {
      const rate = b.fix_rate === null || b.fix_rate === undefined ? 0 : Math.round(Number(b.fix_rate) * 100);
      const tone = rate >= 60 ? "ok" : rate >= 30 ? "warn" : "bad";
      return el("div", { class: "um" },
        el("div", { class: "umh" }, el("span", { class: "uml", text: name(k) }), el("span", { class: "umv " + tone, text: `${pct(b.fix_rate)} fixed (${b.fixed || 0}/${b.raised || 0})` })),
        el("span", { class: "umbar" }, el("span", { class: "umfill " + tone, style: { width: rate + "%" } })));
    }));
  };
  const r = m.ratings || {}, re = m.reactions || {};
  return [
    el("div", { class: "qstats" }, stat("Fix rate", pct(t.fix_rate)), stat("Findings raised", t.raised || 0), stat("Fixed", t.fixed || 0),
      stat("Left unfixed at merge", t.ignored || 0), stat("Reason given", t.explained || 0), stat("Dismissed", t.dismissed || 0), stat("Code changed, not re-checked", t.changed || 0),
      stat("Still open", (t.open || 0) + (t.partial || 0))),
    el("p", { class: "hint", text: "Fix rate: findings a later commit fixed, out of those that were fixed, dismissed or left unfixed when the pull request merged. Nobody has to mark anything: outcomes are read from GitHub when each pull request closes." }),
    bars("Precision by reviewer", m.by_model, modelName),
    bars("Precision by severity", m.by_severity, x => x),
    bars("Precision by kind", m.by_kind, x => x),
    !m.filtered && Object.keys(m.by_repo || {}).length > 1 ? bars("Precision by repository", m.by_repo, shortRepo) : null,
    el("h4", { text: "Automatically remembered fixes" }),
    el("p", { class: "hint", text: "When an earlier review marked a finding fixed and its pull request merged, later reviews of that file can use it as an example. The reviewer still checks the current code. Examples stay within their repository." }),
    fixes.length ? el("ul", { class: "lrn" }, ...fixes.slice(0, 15).map(f => el("li", {}, el("strong", { text: s(f.title) }), el("p", { class: "hint" }, s(f.path) + " · ", prLink(f.repo, f.pr)), f.note ? el("p", { class: "hint", text: "Earlier review: " + s(f.note) }) : null))) : el("p", { class: "hint", text: "No merged fixes recorded yet." }),
    m.filtered ? el("p", { class: "hint", text: `Showing ${LP.filter} only. Pick All repositories above for the breakdown by reviewer, severity and kind.` }) : null,
    m.rounds ? el("p", { class: "hint", text: `${m.silent_rounds} of ${m.rounds} reviews raised nothing new. Reactions on review comments: ${re.up || 0} thumbs up, ${re.down || 0} thumbs down.` }) : null,
    !m.filtered && m.rating_window ? el("p", { class: "hint", text: `Ratings (latest ${m.rating_window} feedback records across all repositories): ${r.good || 0} good, ${r.partly || 0} partly right, ${r.wrong || 0} wrong.`
      + (m.rating_truncated ? " Older records were left out of this history window." : "") }) : null];
}
function lpEvidence(l) {
  const parts = [l.ignored ? `left unfixed on ${l.ignored}` : "", l.explained ? `reason given on ${l.explained}` : "", l.dismissed ? `dismissed on ${l.dismissed}` : "",
    l.fixed ? `fixed on ${l.fixed}` : ""].filter(Boolean);
  const reasons = (l.evidence || []).filter(e => e && e.reason).slice(-2).map(e => `"${s(e.reason)}"`);
  return el("p", { class: "hint" }, parts.length ? `Pull requests: ${parts.join(", ")}` + (l.fix_rate !== null && l.fix_rate !== undefined ? ` (fixed ${pct(l.fix_rate)} of the time)` : "") + ". " : "",
    ...(Array.isArray(l.example_prs) && l.example_prs.length ? ["Examples: ", ...l.example_prs.flatMap((x, i) => [i ? ", " : "", prRef(x)]), ". "] : []),
    reasons.length ? "The team said: " + reasons.join("; ") + "." : "");
}
// What a disproval learning came from: the finding, who disproved it and where, its scope, and the code at the time.
function lpDisproval(l) {
  const d = l.disproval && typeof l.disproval === "object" ? l.disproval : {};
  return el("div", {}, el("p", { class: "hint" }, `Disproved ${d.bot_comment ? s(d.bot_comment) + " " : ""}on `, d.repo ? prLink(d.repo, d.pr) : "a pull request",
    ` by ${s(d.by) || "someone"}${d.via ? " (" + s(d.via) + ")" : ""}. Applies to ${LSCOPE[d.scope] || s(d.scope)}.` + (d.check === "upheld" ? " The explanation check confirmed it against the code." : "")
    + (l.status === "candidate" ? " It waits for the owner to approve it." : "")),
    d.snippet && d.snippet.text ? el("details", {}, el("summary", { text: "Code when it was disproved" }), el("pre", { text: s(d.snippet.text) })) : null);
}
function lpLesson(l) {
  const [label, cls] = LSTATUS[l.status] || [s(l.status), ""];
  const auto = l.approved_by === "auto", pol = l.polarity === "negative" ? "stop or lower: the team passes this over" : l.polarity === "positive" ? "keep checking: the team fixes this" : "";
  const meta = [pol, Array.isArray(l.paths) && l.paths.length ? "Applies to " + l.paths.join(", ") : "", LSOURCE[l.source] || "", l.finding_kind ? "kind: " + s(l.finding_kind) : "",
    l.protected ? (l.source === "disproval" ? "security, correctness or high severity: held back only once the owner approves, and never above the severity it was disproved at" : "security, correctness or high severity: listed lower, never hidden, severity unchanged") : "", auto ? "switched on by itself, shown to the reviewer as data until a person approves it" : l.approved_by ? "approved by " + s(l.approved_by) : "",
    l.used ? `used in ${l.used} review${l.used === 1 ? "" : "s"}` : "", l.disabled_reason ? "off: " + s(l.disabled_reason) : "",
    Array.isArray(l.repos) && l.repos.length ? "learned in " + l.repos.map(shortRepo).join(", ") : ""].filter(Boolean).join(" · ");
  if (LP.editing && LP.editing.id === l.id) {
    const ta = el("textarea", { class: "ta", maxLength: 1000, "aria-label": "Lesson text", on: { input: e => { LP.editing.text = e.target.value; } } });
    ta.value = LP.editing.text;
    const paths = el("textarea", { class: "ta", rows: 2, placeholder: "One path per line (empty for every file)", "aria-label": "Paths the lesson applies to", on: { input: e => { LP.editing.paths = e.target.value; } } });
    paths.value = LP.editing.paths;
    return el("li", {}, ta, paths, el("div", { class: "row" },
      el("button", { class: "btn sm primary", type: "button", disabled: LP.busy, text: "Save", on: { click: () => lpAct({ id: l.id, action: "edit", text: LP.editing.text, paths: globsOf(LP.editing.paths) }, () => { LP.editing = null; }) } }),
      el("button", { class: "btn sm", type: "button", text: "Cancel", on: { click: () => { LP.editing = null; paintLearning(); } } })));
  }
  const b = (text, action, primary) => el("button", { class: "btn sm" + (primary ? " primary" : ""), type: "button", disabled: LP.busy, text, on: { click: () => lpAct({ id: l.id, action }) } });
  return el("li", {}, el("div", { class: "row" }, el("span", { class: "chip " + cls, text: label }), el("strong", { text: s(l.id) })),
    el("p", { text: s(l.text) }), meta ? el("p", { class: "hint", text: meta }) : null, l.source === "learned" || l.source === "proposed" ? lpEvidence(l) : l.source === "disproval" ? lpDisproval(l) : null,
    Array.isArray(l.identity_conflicts) && l.identity_conflicts.length ? el("details", {}, el("summary", { text: "Review conflicting versions" }),
      el("p", { class: "hint", text: "Choose wording to edit and save. The lesson stays off until you turn it on." }),
      ...l.identity_conflicts.map(choice => el("div", {}, el("p", { text: s(choice.text) }),
        el("p", { class: "hint", text: Array.isArray(choice.paths) && choice.paths.length ? "Applies to " + choice.paths.join(", ") : "Applies to every file" }),
        el("button", { class: "btn sm", type: "button", disabled: LP.busy, text: "Edit this version", on: { click: () => {
          LP.editing = { id: l.id, text: s(choice.text), paths: (choice.paths || []).join("\n") }; paintLearning();
        } } })))) : null,
    el("div", { class: "row" },
      l.status === "candidate" ? b(l.source === "proposed" ? "Accept" : l.source === "disproval" ? "Approve" : "Turn on now", "approve", true) : null,
      l.status === "candidate" && (l.source === "proposed" || l.source === "disproval") ? b("Reject", "disable") : null,
      l.status === "disabled" ? b("Turn on", "approve") : null,
      l.status === "active" && (auto || l.restored_from) ? b("Approve", "approve", true) : null,
      l.status === "active" ? b(auto ? "Undo" : "Turn off", "disable") : null,
      el("button", { class: "btn sm", type: "button", disabled: LP.busy, text: "Edit", on: { click: () => { LP.editing = { id: l.id, text: s(l.text), paths: (l.paths || []).join("\n") }; paintLearning(); } } }),
      b("Delete", "delete")));
}
const globsOf = t => s(t).split(/\r?\n/).map(x => x.trim()).filter(Boolean);
function lpLessons(lessons, cfg) {
  const order = { active: 0, candidate: 1, disabled: 2 };
  const add = el("textarea", { class: "ta", maxLength: 1000, placeholder: "Add a lesson, for example: Retries in the uploader are deliberate.", "aria-label": "New lesson", on: { input: e => { LP.addText = e.target.value; addBtn.disabled = LP.busy || !LP.addText.trim(); } } });
  add.value = LP.addText;
  const addPaths = el("textarea", { class: "ta", rows: 2, placeholder: "One path per line (empty for every file)", "aria-label": "Paths the new lesson applies to", on: { input: e => { LP.addPaths = e.target.value; } } });
  addPaths.value = LP.addPaths;
  const addBtn = el("button", { class: "btn sm", type: "button", disabled: LP.busy || !LP.addText.trim(), text: "Add lesson",
    on: { click: () => lpAct({ action: "add", text: LP.addText.trim(), paths: globsOf(LP.addPaths) }, () => { LP.addText = ""; LP.addPaths = ""; }) } });
  return [
    el("p", { class: "hint", text: cfg.share_learning ? "Every lesson applies to every repository the server reviews, whichever repository it was learned in." : "A learned or proposed lesson applies to the repositories it was learned in. Lessons you write apply to every repository." }),
    el("p", { class: "hint", text: `A kind of finding the team leaves unfixed on ${cfg.votes} pull requests (a reason given counts twice), and fixes at most ${pct(LP.data.max_fix_rate)} of the time, becomes a lesson. ` +
      (cfg.approval ? "It waits for someone to turn it on." : "It switches on by itself; Undo turns it off for good.") + ` It turns off again when the team starts fixing that kind, or after ${Number(LP.data.expire_days) || 90} days without use.` }),
    lessons.length ? el("ul", { class: "lrn" }, ...[...lessons].sort((a, c) => (order[a.status] ?? 3) - (order[c.status] ?? 3)).map(lpLesson)) : el("p", { class: "hint", text: "No lessons yet. They appear as pull requests merge." }),
    el("div", { class: "row" }, el("button", { class: "btn sm", type: "button", disabled: LP.busy, text: "Find lessons in past reviews",
      on: { click: () => lpAct({ action: "propose" }, r => toast(r && r.added && r.added.length ? `${r.added.length} proposed lesson${r.added.length === 1 ? "" : "s"} added below, waiting for you to accept, edit or reject.` : "Nothing new to propose from the past outcomes.")) } }),
      el("span", { class: "hint", text: "Looks through every stored review for kinds of finding the team keeps passing over (stop or lower them) or keeps fixing (keep checking). Proposals never switch on by themselves." })),
    add, addPaths, el("div", { class: "row" }, addBtn)];
}
