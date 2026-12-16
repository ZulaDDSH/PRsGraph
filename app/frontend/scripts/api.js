/* API */
async function call(path, opt = { signal: AbortSignal.timeout(120000) }) {
  const r = await fetch(path, opt);
  const body = await r.json().catch(e => { if (opt.signal?.aborted) throw e; return {}; });
  return { ok: r.ok, status: r.status, body: body && typeof body === "object" ? body : {} };
}
async function postJson(path, payload, signal) {
  const r = await call(path, { method: "POST", headers: { "Content-Type": "application/json", "X-Requested-With": "pr-review" }, body: JSON.stringify(payload), signal });
  if (!r.ok) throw new Error(s(r.body.error) || "HTTP " + r.status);
  return r.body;
}
async function apiState(force) {
  if (DEMO) return demoState();
  const r = await call("/review/api/state" + (force ? "?refresh=1" : ""), S.fetchedAt ? undefined : {});
  if (!r.ok || !Array.isArray(r.body.prs)) throw new Error(r.body.error || (r.ok ? "The server's answer was incomplete" : "HTTP " + r.status));
  return r.body;
}
async function apiReview(pr, model) {
  if (DEMO) return demoReview(pr, model);
  return call(`/review/api/review?repo=${encodeURIComponent(pr.repo)}&n=${encodeURIComponent(pr.number)}&sha=${encodeURIComponent(pr.sha)}` + (model ? `&model=${encodeURIComponent(model)}` : ""));
}
async function apiRun(payload) { return DEMO ? demoRun(payload) : postJson("/review/api/run", payload); }
function demoCancel(payload) {
  const p = demoFind(payload.repo, payload.number);
  const live = r => r.model === payload.model && (r.state === "queued" || r.state === "running");
  const n = p ? p.reviews.filter(live).length : 0;
  if (p) { p.reviews = p.reviews.filter(r => !live(r)); for (let i = demoQueue.length - 1; i >= 0; i--) if (demoQueue[i].p === p && demoQueue[i].e.model === payload.model) demoQueue.splice(i, 1); }
  return { cancelled: n };
}
async function apiCancel(payload) { return DEMO ? demoCancel(payload) : postJson("/review/api/cancel", payload); }
async function apiPost(payload) { return DEMO ? demoPost(payload) : postJson("/review/api/post", payload); }
async function apiApplySuggestions(payload) { return DEMO ? { committed: false, count: 0, files: [] } : postJson("/review/api/autofix/apply", payload); }
async function apiSyncCodeRabbit(payload) { return DEMO ? { synced: true, count: 0, changed: false } : postJson("/review/api/coderabbit/sync", payload || {}); }
const demoNotes = { global: "", scope: "all", max: 12000 };
const demoMetrics = (raised, fixed, dismissed, closed, open) => ({ raised, fixed, partial: 0, dismissed, open, open_at_close: closed, fix_rate: fixed + dismissed + closed ? +(fixed / (fixed + dismissed + closed)).toFixed(3) : null });
const demoLesson = (id, text, extra) => Object.assign({ id, text, paths: [], source: "learned", status: "active", votes: 3, ignored: 0, dismissed: 0, explained: 0, fixed: 0, fix_rate: 0,
  example_prs: [], evidence: [], created_by: "auto", approved_by: "auto", used: 0, finding_kind: "style", protected: false }, extra);
const demoPrRefs = (repo, ...ns) => ns.map(number => ({ repo, number }));
// One set of lessons for every repository, as the server keeps it; each piece of evidence names the repository it came from.
const demoLearning = { scope: "all", repos: [GT, GE], activate_votes: 3, max_fix_rate: 0.34, expire_days: 90,
  settings: { approval: false, votes: 3, block: false, block_severity: "high", publish: false, local_filter: false, share_learning: false },
  local_model: { set: false, reachable: null, model: null, has_model: null },
  rules: { [GT]: { path: ".pr-review/rules.md", chars: 0 }, [GE]: { path: ".pr-review/rules.md", chars: 412 } },
  metrics: { total: demoMetrics(52, 27, 11, 6, 8), by_repo: { [GT]: demoMetrics(41, 22, 9, 4, 6), [GE]: demoMetrics(11, 5, 2, 2, 2) },
    by_model: { opus: demoMetrics(22, 14, 3, 2, 3), sonnet: demoMetrics(30, 13, 8, 4, 5) },
    by_severity: { high: demoMetrics(11, 9, 0, 1, 1), medium: demoMetrics(26, 14, 5, 3, 4), low: demoMetrics(15, 4, 6, 2, 3) },
    by_kind: { security: demoMetrics(8, 7, 0, 1, 0), correctness: demoMetrics(11, 8, 1, 1, 1), maintainability: demoMetrics(13, 6, 3, 1, 3), style: demoMetrics(12, 3, 5, 3, 1), docs: demoMetrics(8, 3, 2, 0, 3) },
    rounds: 38, silent_rounds: 14, ratings: { good: 8, partly: 3, wrong: 1 }, reactions: { up: 11, down: 2 } },
  lessons: [
    demoLesson("L4", 'Do not report findings like "Missing docstring on public function" unless the code shows a real bug: the team usually leaves this kind of finding unfixed.', { ignored: 4, repos: [GT, GE], example_prs: [...demoPrRefs(GT, 1012, 1019, 1040), ...demoPrRefs(GE, 877)], used: 5, finding_kind: "docs", demo_path: "src/loader/index.ts" }),
    demoLesson("L3", 'Findings like "Token compared without constant time" were often left unfixed: still report them, after the findings you are surer of, and keep their severity as the code warrants.', { status: "candidate", approved_by: null, votes: 2, explained: 1, finding_kind: "security", protected: true, repos: [GT], example_prs: demoPrRefs(GT, 1031), evidence: [{ signal: "explained", repo: GT, pr: 1031, path: "src/admin/auth.ts", reason: "internal admin tool behind the VPN" }, { signal: "ignored", repo: GT, pr: 1027, path: "src/admin/auth.ts" }] }),
    demoLesson("L2", "Retries in the uploader are deliberate; do not flag them as duplicate requests.", { paths: ["src/upload/**"], source: "teach", votes: 0, approved_by: "nomad", used: 6, finding_kind: null, repos: [GT], evidence: [{ signal: "teach", repo: GT, pr: 1019 }] }),
    demoLesson("L1", 'Do not report findings like "Magic number in timeout" unless the code shows a real bug: the team usually leaves this kind of finding unfixed.', { status: "disabled", ignored: 3, fixed: 2, fix_rate: 0.4, disabled_reason: "the team started fixing these again", finding_kind: "maintainability", repos: [GT, GE], example_prs: [...demoPrRefs(GT, 1008), ...demoPrRefs(GE, 880)], demo_path: "src/loader/retry.ts" })] };
function demoLearningSave(p) {
  if (p.action === "settings") { Object.assign(demoLearning.settings, p); delete demoLearning.settings.action; return { settings: Object.assign({}, demoLearning.settings) }; }
  if (p.action === "publish") return { state: "written", url: null };
  const list = demoLearning.lessons;
  if (p.action === "propose") return { added: [], lessons: list };
  if (p.action === "add") list.unshift({ id: "L" + (list.length + 9), text: p.text, paths: p.paths || [], source: "manual", status: "active", votes: 0, created_by: "you", approved_by: "you", used: 0, evidence: [], repos: [] });
  const i = list.findIndex(x => x.id === p.id);
  if (i >= 0 && p.action === "delete") list.splice(i, 1);
  else if (i >= 0 && p.action === "approve") Object.assign(list[i], { status: "active", approved_by: "you" });
  else if (i >= 0 && p.action === "disable") Object.assign(list[i], { status: "disabled", disabled_reason: "by you" });
  else if (i >= 0 && p.action === "edit") Object.assign(list[i], p.text !== undefined ? { text: p.text } : {}, p.paths ? { paths: p.paths } : {});
  return { lessons: JSON.parse(JSON.stringify(list)) };
}
async function apiNotes() {
  if (DEMO) return JSON.parse(JSON.stringify(demoNotes));
  const r = await call("/review/api/notes");
  if (!r.ok || typeof r.body.global !== "string") throw new Error(s(r.body.error) || "Could not read reviewer notes");
  return r.body;
}
async function apiNotesSave(text, expected) {
  if (!DEMO) return postJson("/review/api/notes", { text, _expected: expected });
  if (demoNotes.global !== expected) throw new Error("Reviewer notes changed. Reload and compare your draft before saving again");
  demoNotes.global = text;
  return { saved: text };
}
const demoHist = [
  { id: "reviews/d/1", type: "review", repo: GT, number: 1043, sha: "9f3c2a1b4d5e", title: "Add the loader", model: "opus", effort: "high", state: "done", finished: nowS() - 3600, posted_url: "https://github.com/demo", replaced: false, complete: false },
  { id: "history/d/1", type: "review", repo: GT, number: 1043, sha: "9f3c2a1b4d5e", title: "Add the loader", model: "opus", effort: "high", state: "done", finished: nowS() - 86400, posted_url: "", replaced: true, complete: true },
  { id: "commands/d/2", type: "ask", repo: GE, number: 880, sha: "1a2b3c4d5e6f", title: "Fix spawn", model: "sonnet", effort: "medium", state: "done", finished: nowS() - 172800, posted_url: "", replaced: false, complete: true },
];
async function apiHistory() { return DEMO ? { ok: true, status: 200, body: { items: demoHist, repos: [GT, GE] } } : call("/review/api/history"); }
async function apiHistoryItem(id) { return DEMO ? { ok: true, status: 200, body: Object.assign({}, demoHist.find(i => i.id === id), { text: demoText("opus") }) } : call("/review/api/history/item?id=" + encodeURIComponent(id)); }
async function apiLowFindings() { return DEMO ? { ok: true, status: 200, body: { items: [], counts: { open: 0, resolved: 0, dismissed: 0 }, repos: [GT, GE] } } : call("/review/api/low-findings"); }
const demoCmds = new Map();
async function apiCmdRun(payload) {
  if (!DEMO) return postJson("/review/api/command", payload);
  demoCmds.set(payload.kind, { at: Date.now(), kind: payload.kind, model: payload.model, question: payload.question });
  return { queued: true };
}
async function apiCmdGet(pr, kind, model, sha) {
  if (DEMO) {
    const c = demoCmds.get(kind);
    if (!c) return { ok: false, status: 404, body: {} };
    if (Date.now() - c.at < 1800) return { ok: true, status: 200, body: { state: "running" } };
    const text = kind === "describe" ? "Title: Add the demo feature\n\n### Summary\nAdds a demo feature.\n\n### Walkthrough\n- `src/demo.cs`: new feature." : kind === "ask" ? "The demo answer, citing `src/demo.cs:12`." : "1. **Guard null** (`src/demo.cs:12`) [verified]\n\n```cs\nif (x == null) return;\n```";
    return { ok: true, status: 200, body: { state: "done", kind, text, posted: c.posted || null } };
  }
  return call(`/review/api/command?repo=${encodeURIComponent(pr.repo)}&n=${encodeURIComponent(pr.number)}&sha=${encodeURIComponent(sha || pr.sha)}&kind=${encodeURIComponent(kind)}&model=${encodeURIComponent(model)}`);
}
async function apiCmdPost(payload) {
  if (!DEMO) return postJson("/review/api/command/post", payload);
  const c = demoCmds.get(payload.kind);
  if (c) c.posted = { url: "https://github.com/demo", mode: payload.mode };
  return { url: "https://github.com/demo" };
}
// the Usage menu: what the server read from OpenCode and Claude (GET /review/api/usage). The demo makes up a reading.
function demoUsage() {
  const now = nowS(), w = (id, label, used, inH) => ({ id, label, used_percent: used, resets_at: inH === null ? null : now + Math.round(inH * 3600) });
  const github = { level: "normal", reserve_percent: 10, calls: 1350, free: 880, window_seconds: 3600, blocked_until: null,
    pools: { core: { limit: 5000, remaining: 3650, reset: now + 2400 }, graphql: { limit: 5000, remaining: 4980, reset: now + 3000 } },
    families: [{ family: "GET /repos/:o/:r/pulls/:n/comments", resource: "core", calls: 410, free: 120 }, { family: "GET /repos/:o/:r/commits/:sha/status", resource: "core", calls: 300, free: 410 },
      { family: "POST /graphql", resource: "graphql", calls: 20, free: 0 }] };
  return { cache_seconds: 300, refresh_seconds: 30, now, github, providers: [
    { name: "OpenCode", configured: true, ok: true, source: "api", read_at: now - 70, windows: [w("rolling", "5-hour window", 38, 2.6), w("weekly", "This week", 61, 77), w("monthly", "This month", 24, 400)] },
    { name: "Claude", configured: true, ok: true, source: "api", read_at: now - 70, windows: [w("five_hour", "5-hour window", 12, 3.9), w("seven_day", "This week, all models", 47, 52), w("seven_day_opus", "This week, Opus", 93, 52), w("seven_day_sonnet", "This week, Sonnet", 30, 52)] }] };
}
async function apiUsage(refresh) {
  if (DEMO) return demoUsage();
  const r = await call("/review/api/usage" + (refresh ? "?refresh=1" : ""));
  if (!r.ok) throw new Error(r.body.error || "HTTP " + r.status);
  return r.body;
}
async function apiGrades() { return DEMO ? JSON.parse(JSON.stringify(demoGrades)) : (await call("/review/api/grades")).body; }
async function apiFinding(payload) { return DEMO ? { findings: null } : postJson("/review/api/finding", payload); }
async function apiDisprove(payload) { return DEMO ? { note: "Saved (demo).", findings: null } : postJson("/review/api/disprove", payload); }
async function apiFeedback(payload) { return DEMO ? { saved: true } : postJson("/review/api/feedback", payload); }
async function apiLearning() { return DEMO ? JSON.parse(JSON.stringify(demoLearning)) : (await call("/review/api/learning")).body; }
async function apiLearningSave(payload) { return DEMO ? demoLearningSave(payload) : postJson("/review/api/learning", payload); }
async function apiSettingsSave(payload, expected) {
  if (DEMO) return { ok: true, body: demoSave(payload) };
  return call("/review/api/settings", { method: "POST",
    headers: { "Content-Type": "application/json", "X-Requested-With": "pr-review" },
    body: JSON.stringify({ ...payload, _expected: expected }) });
}

/* Presets (Settings > Presets). The server keeps them in app/presets.py, works out what each one sets on that server and saves them; the demo
   has a copy of them in JSON (app/test_presets.py checks that it matches) and works out the same thing against the demo settings. */
const DEMO_PRESETS = [
  {"id": "balanced", "title": "Balanced", "summary": "The recommended starting point, close to the settings a new server starts with. OpenCode reviews when the server lists OpenCode models (Claude Sonnet otherwise) at Standard depth, a second check looks at medium and high findings, and reviews are posted with code suggestions. Nothing runs on its own and nothing blocks merging.", "reviewer": "opencode", "claude_model": "sonnet", "settings": {"default_effort": "medium", "verify": true, "opencode_checker": "sonnet", "check_min_severity": "medium", "check_strictness": "strict", "audit_every": 0, "claude_cap": 50000, "auto_post": true, "inline_suggestions": true, "edit_comment_in_place": false, "comment_style": "board", "followup_min_severity": "medium", "auto_review": false, "auto_review_merged": false, "enforce_draft": false, "ready_status": true, "ready_allows": "none", "skip_draft_auto_review": false, "high_risk_claude": false}, "learning": {"approval": false, "votes": 3, "block": false, "block_severity": "high"}},
  {"id": "strict", "title": "Strict", "summary": "For code that must not ship with bugs. Claude Opus reviews at Thorough depth, Opus re-checks every finding (the 1 in 5 full audit is set too, but only OpenCode reviews run it), every new pull request is reviewed and ones marked ready too early go back to draft. Learned lessons wait for a person, and open medium and high findings block merging. Uses the most of the server's Claude plan.", "reviewer": "claude", "claude_model": "opus", "settings": {"default_effort": "high", "verify": true, "opencode_checker": "opus", "check_min_severity": "low", "check_strictness": "strict", "audit_every": 5, "claude_cap": 250000, "auto_post": true, "inline_suggestions": true, "edit_comment_in_place": false, "comment_style": "board", "followup_min_severity": "low", "auto_review": true, "auto_review_merged": false, "enforce_draft": true, "ready_status": true, "ready_allows": "none", "skip_draft_auto_review": false, "high_risk_claude": true}, "learning": {"approval": true, "votes": 5, "block": true, "block_severity": "medium"}},
  {"id": "fast", "title": "Fast and light", "summary": "Quick reviews that use the least of the server's Claude plan. OpenCode reviews when the server lists OpenCode models (Claude Haiku otherwise) at Quick depth with no second check, and follow-up reviews only report new high findings. Nothing runs on its own, nothing blocks merging, and open low findings do not stop a pull request being marked ready to merge.", "reviewer": "opencode", "claude_model": "haiku", "settings": {"default_effort": "low", "verify": false, "opencode_checker": "sonnet", "check_min_severity": "high", "check_strictness": "strict", "audit_every": 0, "claude_cap": 25000, "auto_post": true, "inline_suggestions": true, "edit_comment_in_place": false, "comment_style": "board", "followup_min_severity": "high", "auto_review": false, "auto_review_merged": false, "enforce_draft": false, "ready_status": true, "ready_allows": "low", "skip_draft_auto_review": true, "high_risk_claude": false}, "learning": {"approval": false, "votes": 3, "block": false, "block_severity": "high"}},
  {"id": "handsoff", "title": "Hands-off", "summary": "The server does the routine work. Every new pull request is reviewed and posted on its own, ones marked ready too early go back to draft, lessons switch on by themselves, and only open high findings block merging. OpenCode reviews when the server lists OpenCode models (Claude Sonnet otherwise), with a second check and, on OpenCode reviews, a full audit on 1 in 20 commits. Open low findings do not stop a pull request being marked ready to merge.", "reviewer": "opencode", "claude_model": "sonnet", "settings": {"default_effort": "medium", "verify": true, "opencode_checker": "sonnet", "check_min_severity": "medium", "check_strictness": "strict", "audit_every": 20, "claude_cap": 50000, "auto_post": true, "inline_suggestions": true, "edit_comment_in_place": false, "comment_style": "board", "followup_min_severity": "medium", "auto_review": true, "auto_review_merged": false, "enforce_draft": true, "ready_status": true, "ready_allows": "low", "skip_draft_auto_review": false, "high_risk_claude": true}, "learning": {"approval": false, "votes": 3, "block": true, "block_severity": "high"}}
];
const DEMO_PRESET_KEEP = {"opencode_model": "which OpenCode model runs depends on the models this server lists", "helper_model": "which OpenCode helper model runs depends on the models this server lists", "meta_model": "which Meta model runs stays a separate choice", "publish": "it commits files to the team's repositories, so it stays a separate choice", "local_filter": "it needs the local model set up on the server first", "share_learning": "who may see what one repository's pull requests taught is a separate choice", "auto_commit_suggestions": "it commits code fixes to pull request branches, so it stays a separate choice"};
function demoPresetsView() {
  const st = demoSettings, now = demoLearning.settings, picks = Object.hasOwn(st, "default_reviewer");
  const oc = (Array.isArray(st.opencode_models) ? st.opencode_models : st.models.filter(m => m.startsWith("oc_")));
  const keys = new Set(), list = DEMO_PRESETS.map(p => {
    const main = Object.assign({}, p.settings), useOc = p.reviewer === "opencode" && oc.length > 0;
    if (picks) Object.assign(main, { default_reviewer: useOc ? "opencode" : "claude", claude_model: p.claude_model });
    else main.default_model = useOc ? (oc.includes(st.default_model) ? st.default_model : oc[0]) : p.claude_model;
    Object.keys(main).forEach(k => keys.add(k));
    const changes = Object.keys(main).filter(k => main[k] !== st[k]).concat(Object.keys(p.learning).filter(k => p.learning[k] !== now[k]));
    return { id: p.id, title: p.title, summary: p.summary, settings: main, learning: Object.assign({}, p.learning), changes, matches: !changes.length };
  });
  const both = Object.assign({}, now, st), keep = Object.keys(DEMO_PRESET_KEEP).filter(k => both[k] !== undefined && both[k] !== null && both[k] !== "");
  keep.filter(k => Object.hasOwn(st, k)).forEach(k => keys.add(k));
  const current = { settings: Object.fromEntries([...keys].sort().map(k => [k, st[k]])), learning: Object.assign({}, now) };
  return JSON.parse(JSON.stringify({ presets: list, current, keep: keep.map(k => ({ key: k, why: DEMO_PRESET_KEEP[k], value: both[k] })) }));
}
function demoPresetApply(id) {
  const p = demoPresetsView().presets.find(x => x.id === id);
  if (!p) throw new Error("unknown preset");
  demoSave(p.settings);
  Object.assign(demoLearning.settings, p.learning);
  return Object.assign(demoPresetsView(), { applied: id, settings_view: JSON.parse(JSON.stringify(demoSettings)) });
}
async function apiPresets() {
  if (DEMO) return demoPresetsView();
  const r = await call("/review/api/presets");
  if (!r.ok) throw new Error(r.status === 404 ? "this server does not have presets yet" : s(r.body.error) || "HTTP " + r.status);
  return r.body;
}
async function apiPresetApply(id) { return DEMO ? demoPresetApply(id) : postJson("/review/api/presets", { id }); }
// Settings > Repositories. The demo checks only the name; the server also checks that its GitHub token can read the repository.
function demoRepos(payload) {
  const r = demoSettings.repos, all = () => r.server.concat(r.added), name = s(payload.repo).trim().replace(/^(https?:\/\/)?(www\.)?github\.com\//i, "").split(/[/?#]/).slice(0, 2).join("/").replace(/\.git$/, "");
  const has = x => all().some(y => y.toLowerCase() === x.toLowerCase());
  if (!/^[A-Za-z0-9][A-Za-z0-9-]{0,38}\/[A-Za-z0-9._-]{1,100}$/.test(name) || /\/\.\.?$/.test(name)) throw new Error("expected owner/name, or a github.com link to the repository");
  if (payload.action === "add") { if (has(name)) throw new Error(name + " is already reviewed"); r.added.push(name); }
  else { const i = r.added.findIndex(y => y.toLowerCase() === name.toLowerCase()); if (i < 0) throw new Error(name + " is not in the list"); r.added.splice(i, 1); }
  return Object.assign(JSON.parse(JSON.stringify(r)), { changed: name });
}
async function apiRepos(payload) { return DEMO ? demoRepos(payload) : postJson("/review/api/repos", payload); }
async function apiAgentTokens(payload) { return DEMO ? { agents: [] } : postJson("/review/api/agent-tokens", payload); }
async function apiClaudeAccounts(payload) { return DEMO ? { accounts: [], active: "", disabled: false } : postJson("/review/api/claude-accounts", payload); }

