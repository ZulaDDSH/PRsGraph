/* Demo progress: a scripted review played against the clock from when the demo review started. A finished review shows the whole script,
   a failed one stops at the review stage, and a review from days ago predates stage recording. */
const DEMO_PATHS = { 398: ["src/esm/loader.cpp", "src/esm/loader.h", "src/cache/mmap_cache.cpp", "tests/esm/loader_test.cpp"],
  1034: ["src/audio/ring_buffer.cpp", "src/audio/device.cpp", "src/audio/ring_buffer.h", "tests/audio/ring_buffer_test.cpp"],
  412: ["src/archive/decoder.cpp", "src/archive/header.cpp", "src/archive/pool.cpp", "tests/archive/decoder_test.cpp"] };
function demoScript(p, e) {
  const files = DEMO_PATHS[p.number] || ["src/core/module.cpp", "src/core/module.h", "src/core/registry.cpp", "tests/core/module_test.cpp"];
  const checker = e.model.startsWith("oc_") ? demoSettings.opencode_checker : "sonnet", earlier = p.reviews.some(r => r !== e && r.state === "done");
  const ci = { success: "3 checks, none failing", failure: "3 checks, 1 failing", pending: "2 checks, 1 still running" }[p.checks] || "no CI results visible to the server";
  const steps = [
    { name: "Reading the pull request", detail: `#${p.number} ${s(p.title).slice(0, 60)} at commit ${p.sha.slice(0, 7)}`, len: 1.5 },
    { name: "Fetching the diff", detail: `${p.changed_files || 4} files`, len: 2 },
    { name: "Reading CI results", detail: ci, len: 1 },
    { name: "Reading earlier findings and comments", detail: earlier ? "2 open findings from the last review, with the replies on earlier comments" : "first review of this pull request", len: 1.5 },
    { name: "Loading learned lessons", detail: "", len: 1 },
    { name: "Checking out the code", detail: "read-only copy of the PR head ready", len: 3 },
    { name: "Review by " + modelName(e.model), detail: `${e.effort} effort, reading the code`, who: e.model, len: 60, tokens: e.model === "opus" ? 141000 : 96000, review: true, events: [
      [1, "thinking", "The change swaps the loader's own buffers for views into the shared cache. First thing to check is who owns a view once the cache evicts its entry."],
      [6, "tool", "Reading " + files[0], files[0]], [9, "tool", "Reading " + files[1], files[1]],
      [12, "tool", 'Searching for "release(" in src (*.cpp)'], [15, "tool", `Reading ${files[2]}, lines 80 to 240`, files[2]],
      [19, "thinking", "release() drops the entry before the last reader is done with it, unless the caller holds the pool lock. The tests never evict mid-read."],
      [26, "tool", "Reading " + files[3], files[3]], [29, "tool", "Listing files matching **/*_test.cpp in tests"],
      [33, "output", demoText(e.model), null, 26]] },
    { name: "Second check by " + modelName(checker), detail: "4 new findings, checked at medium severity and up", after: "3 confirmed, 1 dropped, 0 not verified", who: checker, len: 20, tokens: 31000, events: [
      [1, "tool", `Reading ${files[0]}, lines 130 to 160`, files[0]],
      [5, "output", "Finding 1 holds: the loop leaves on a short read and the tail is lost.\nFinding 2 holds: the count goes to reserve() unchecked.\nFinding 3 does not hold: release() takes the pool lock before it touches the buffer.\nFinding 4 holds.", null, 12]] },
    { name: "Saving findings", detail: "3 new findings tracked", len: 1 },
  ];
  let at = 0;
  for (const st of steps) { st.at = at; at += st.len; }
  return { steps, total: at };
}
function demoRunTrace(p, e) {
  const { steps, total } = demoScript(p, e), live = e.state === "running", failed = e.state === "failed";
  const now = Date.now() / 1000, started = live ? (e.t0 || now) : (e.finished || nowS()) - total;
  const t = live ? Math.min(now - started, total - 0.5) : total;
  const out = { model: e.model, effort: e.effort, state: live ? "running" : e.state, started, finished: live ? null : started + total, error: failed ? s(e.error) || "claude failed" : null,
    ver: Math.floor(t * 10), dropped: 0, steps: [], events: [], stats: { tokens: 0, calls: 0, tool_calls: 0, files: 0, thinking_tokens: 0 } };
  const files = new Set();
  let seq = 0;
  for (const st of steps) {
    if (st.at > t) break;
    const stop = failed && st.review, done = !live || t >= st.at + st.len;
    out.steps.push({ name: st.name, detail: done && st.after ? st.after : st.detail, who: st.who || null, started: started + st.at, finished: done ? started + st.at + st.len : null,
      state: stop ? "failed" : done ? "done" : "running", tokens: done && !stop ? st.tokens || 0 : 0 });
    out.events.push({ seq: ++seq, v: seq, at: started + st.at, kind: "step", text: st.name, who: st.who || null });
    for (const [dt, kind, text, path, len] of st.events || []) {
      if (st.at + dt > t || (stop && kind === "output")) break;
      const part = len && live && st.at + dt + len > t ? text.slice(0, Math.max(1, Math.floor(text.length * (t - st.at - dt) / len))) : text;
      out.events.push({ seq: ++seq, v: seq, at: started + st.at + dt, kind, text: part, path: path || null });
      if (kind === "tool") { out.stats.tool_calls++; if (path) files.add(path); }
    }
    if (done && !stop && st.tokens) { out.stats.tokens += st.tokens; out.stats.calls++; }
    if (stop) { out.events.push({ seq: ++seq, v: seq, at: started + st.at + 30, kind: "warn", text: "The review stopped: " + out.error }); break; }
  }
  out.stats.files = files.size;
  out.files = [...files].sort();
  return out;
}
function demoLive(p, e) {
  const tr = demoRunTrace(p, e), cur = tr.steps[tr.steps.length - 1], last = [...tr.events].reverse().find(x => ["tool", "output", "thinking"].includes(x.kind));
  return cur ? { step: cur.name, detail: cur.detail, since: cur.started, started: tr.started, doing: !last ? "" : last.kind === "tool" ? last.text : last.kind === "output" ? "Writing" : "Thinking",
    tokens: tr.stats.tokens, files: tr.stats.files } : { step: "Starting", detail: "", since: tr.started, started: tr.started };
}
const demoQueued = () => demoPrs.flatMap(x => x.reviews.filter(r => r.state === "queued").map(r => ({ x, r }))).sort((a, b) => (a.r.position || 0) - (b.r.position || 0));
function demoProgress(q) {
  const p = demoFind(q.repo, q.number), e = p && p.sha === q.sha ? p.reviews.find(r => r.model === q.model) : null;
  const ok = body => ({ ok: true, status: 200, body: Object.assign(body, { now: Date.now() / 1000 }) });
  if (!e || !["queued", "running", "done", "failed"].includes(e.state)) return { ok: false, status: 404, body: { error: "no review for that commit and model" } };
  if (e.state === "queued") {
    const all = demoQueued(), pos = num(e.position) || 1;
    return ok({ live: true, state: "queued", model: e.model, effort: e.effort, position: pos, total: all.length,
      running: demoPrs.flatMap(x => x.reviews.filter(r => r.state === "running").map(r => ({ repo: x.repo, number: x.number, model: r.model }))),
      ahead: all.filter(z => (z.r.position || 0) < pos).map(z => ({ repo: z.x.repo, number: z.x.number, model: z.r.model })), queued_at: e.qAt || nowS() - 95 });
  }
  if (e.state === "done" && e.finished < nowS() - 86400)
    return ok({ live: false, state: "done", model: e.model, effort: e.effort, started: null, finished: e.finished, error: null, steps: [], events: [], missing: true });
  return ok(Object.assign(demoRunTrace(p, e), { live: e.state === "running" }));
}
function demoRun(payload) {
  const items = payload.items || [{ repo: payload.repo, number: payload.number }];
  const model = payload.model || demoSettings.default_model, effort = payload.effort || demoSettings.default_effort;
  const queued = [], skipped = [];
  for (const it of items) {
    const p = demoFind(it.repo, it.number);
    if (!p) skipped.push({ repo: it.repo, number: it.number, reason: "not open" });
    else if (p.reviews.some(r => r.model === model && (r.state === "queued" || r.state === "running"))) skipped.push({ repo: it.repo, number: it.number, reason: "already running", effort: p.reviews.find(r => r.model === model && (r.state === "queued" || r.state === "running")).effort });
    else { demoEnqueue(p, model, effort); queued.push({ repo: p.repo, number: p.number, sha: p.sha }); }
  }
  if (payload.items) return { queued, skipped };
  return queued.length ? { queued: true, sha: queued[0].sha } : { queued: false, sha: "", reason: skipped[0].reason, effort: skipped[0].effort };
}
async function demoPost(payload) {
  await new Promise(r => setTimeout(r, 700));
  const p = demoFind(payload.repo, payload.number);
  const e = p && p.reviews.find(r => r.model === payload.model);
  if (!e || e.state !== "done") throw new Error("That review is not finished yet.");
  if (e.failPost) { e.failPost = false; e.post_error = "GitHub returned 403: the token cannot comment on this repository. Give it write access to pull requests, then post again."; throw new Error(e.post_error); }
  demoPostNow(p, e);
  return { url: e.posted.url };
}
function demoSave(payload) {
  if (typeof payload.default_model === "string" && demoSettings.models.includes(payload.default_model)) {
    const kind = demoSettings.opencode_models.includes(payload.default_model) ? "opencode" : demoSettings.meta_models.includes(payload.default_model) ? "meta" : "claude";
    demoSettings.default_reviewer = kind; demoSettings[kind + "_model"] = payload.default_model;
  }
  if (["opencode", "meta", "claude"].includes(payload.default_reviewer)) demoSettings.default_reviewer = payload.default_reviewer;
  if (demoSettings.opencode_models.includes(payload.opencode_model)) demoSettings.opencode_model = payload.opencode_model;
  if (demoSettings.meta_models.includes(payload.meta_model)) demoSettings.meta_model = payload.meta_model;
  if (demoSettings.claude_models.includes(payload.claude_model)) demoSettings.claude_model = payload.claude_model;
  demoSettings.default_model = demoSettings.default_reviewer === "opencode" ? demoSettings.opencode_model : demoSettings.default_reviewer === "meta" ? demoSettings.meta_model : demoSettings.claude_model;
  if (typeof payload.default_effort === "string" && demoSettings.efforts.includes(payload.default_effort)) demoSettings.default_effort = payload.default_effort;
  if (typeof payload.auto_post === "boolean") demoSettings.auto_post = payload.auto_post;
  if (typeof payload.verify === "boolean") demoSettings.verify = payload.verify;
  if (typeof payload.auto_review === "boolean") demoSettings.auto_review = payload.auto_review;
  if (typeof payload.auto_review_merged === "boolean") demoSettings.auto_review_merged = payload.auto_review_merged;
  if (typeof payload.enforce_draft === "boolean") demoSettings.enforce_draft = payload.enforce_draft;
  if (typeof payload.skip_draft_auto_review === "boolean") demoSettings.skip_draft_auto_review = payload.skip_draft_auto_review;
  if (typeof payload.auto_commit_suggestions === "boolean") demoSettings.auto_commit_suggestions = payload.auto_commit_suggestions;
  if (typeof payload.high_risk_claude === "boolean") demoSettings.high_risk_claude = payload.high_risk_claude;
  if (typeof payload.inline_suggestions === "boolean") demoSettings.inline_suggestions = payload.inline_suggestions;
  if (typeof payload.edit_comment_in_place === "boolean") demoSettings.edit_comment_in_place = payload.edit_comment_in_place;
  if (["board", "separate"].includes(payload.comment_style)) demoSettings.comment_style = payload.comment_style;
  if (["low", "medium", "high"].includes(payload.followup_min_severity)) demoSettings.followup_min_severity = payload.followup_min_severity;
  if (demoSettings.checkers.includes(payload.opencode_checker)) demoSettings.opencode_checker = payload.opencode_checker;
  if (["low", "medium", "high"].includes(payload.check_min_severity)) demoSettings.check_min_severity = payload.check_min_severity;
  if (demoSettings.strictness_options.includes(payload.check_strictness)) demoSettings.check_strictness = payload.check_strictness;
  if (demoSettings.audit_every_options.includes(payload.audit_every)) demoSettings.audit_every = payload.audit_every;
  if (demoSettings.claude_caps.includes(payload.claude_cap)) demoSettings.claude_cap = payload.claude_cap;
  if (typeof payload.ready_status === "boolean") demoSettings.ready_status = payload.ready_status;
  if (["none", "low", "medium"].includes(payload.ready_allows)) demoSettings.ready_allows = payload.ready_allows;
  return JSON.parse(JSON.stringify(demoSettings));
}

