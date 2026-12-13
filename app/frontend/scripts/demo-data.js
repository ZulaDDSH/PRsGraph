/* Demo data */
const GT = "example-org/example-tools", GE = "example-org/example-repo";
const DEMO_LINES = [
  "**Verdict: Fix first.** The streaming decoder is a sound direction and the memory profile is much better, but one change can silently corrupt data on short reads and two more are likely to cause trouble in production.",
  "",
  "## Findings",
  "",
  "1. **Short read drops the final block** (`src/archive/decoder.cpp:142`). `read_block` returns the number of bytes actually read, but the loop only tests for zero. When the stream returns fewer bytes than requested the tail is discarded without an error. Failing case: a 4097-byte archive with a 4096-byte block size loses its last byte. Smallest fix: flush the partial block before leaving the loop.",
  "2. **Unbounded allocation from an untrusted header** (`src/archive/header.cpp:58`). `entry_count` is passed straight to `reserve()`, so a crafted file with `0xFFFFFFFF` entries aborts the process. Cap it against the remaining file size.",
  "3. **Thread safety of the shared scratch buffer** (`src/archive/pool.cpp:31`). The pool hands the same buffer to two workers when `acquire()` races with `release()`. This only shows up under load, which is why the tests pass.",
  "",
  "```cpp",
  "while (auto n = stream.read(buf, kBlock)) {",
  "    if (n < kBlock) {",
  "        pending.append(buf, n);   // keep the partial block",
  "        break;",
  "    }",
  "    out.write(decode(buf, n));",
  "}",
  "flush(pending);",
  "```",
  "",
  "Things worth confirming before merge:",
  "",
  "- The new `--stream` flag is not covered by the CLI tests; the default path still uses the old loader.",
  "- The benchmark in the description compares against a debug build of the old loader, so the 4x figure is probably overstated.",
  "  - Re-run both in Release and update the numbers.",
  "- *Not blocking:* error messages from `open_archive` no longer include the file name.",
  "",
  "I could not see the generated test fixtures because the diff was cut, so those are unreviewed. Background on the block layout is in the [BA2 format notes](https://example.com/docs/ba2-format) if you need to double-check the padding rules.",
];
function demoText(model) {
  const verdict = {
    opus: DEMO_LINES[0],
    sonnet: "**Verdict: Fix first.** Good direction and a clear speedup. The short-read handling needs a fix before this can ship, and the new flag needs a test.",
    haiku: "**Verdict: Needs a closer look.** I found one likely data-loss bug in the decoder loop and one unchecked allocation.",
  }[model] || DEMO_LINES[0];
  const rest = model === "haiku" ? DEMO_LINES.slice(1, 6).concat(["", "Smaller models skim the diff, so treat this as a first pass."]) : DEMO_LINES.slice(1);
  return [verdict, ...rest].join("\n");
}

const mins = m => new Date(Date.now() - m * 60000).toISOString();
const post = (repo, n) => ({ url: `https://github.com/${repo}/pull/${n}#issuecomment-${n}0042`, at: nowS() - 900 });
function ent(model, effort, state, m, o) {
  const r = { model, effort, state, posted: null };
  if (state === "done" || state === "failed") r.finished = nowS() - m * 60;
  return Object.assign(r, o);
}
function mk(repo, number, title, author, ago, reviews, extra) {
  return Object.assign({
    repo, number, title, author, draft: false, url: `https://github.com/${repo}/pull/${number}`,
    sha: ("a" + number + "c0ffee1234567890abcdef1234567890abcdef").slice(0, 40), branch: "feature/pr-" + number, base: "main",
    updated: mins(reviews.some(r => r.posted) ? Math.min(ago, 15) : ago), pushed: mins(ago), pushed_by: author, reviews,
  }, extra);
}
const demoPrs = [
  mk(GT, 412, "Add streaming decoder for BA2 archives", "mira-k", 38, [ent("opus", "high", "done", 25, { posted: post(GT, 412) }), ent("sonnet", "medium", "done", 40)], { branch: "feat/ba2-stream", additions: 482, deletions: 61, changed_files: 9, commits: 6, checks: "success", labels: [{ name: "enhancement", color: "a2eeef" }, { name: "performance", color: "fbca04" }] }),
  mk(GT, 409, "Fix crash when the plugin list contains duplicate masters", "dev-ines", 190, [ent("opus", "medium", "failed", 60, { error: "claude exited with code 1: rate limit reached, try again later" }), ent("haiku", "low", "done", 120, { post_error: "GitHub returned 403: the token cannot comment on this repository. Give it write access to pull requests, then post again." })], { branch: "fix/dup-masters", additions: 38, deletions: 4, changed_files: 3, commits: 2, checks: "failure", labels: [{ name: "bug", color: "d73a4a" }] }),
  mk(GT, 405, "Bump zstd to 1.5.7", "renovate-bot", 560, [], { branch: "deps/zstd-1.5.7", additions: 12, deletions: 12, changed_files: 2, commits: 1, checks: "success", labels: [{ name: "dependencies", color: "0366d6" }] }),
  mk(GT, 401, "WIP: new record diff viewer", "tomas-h", 1500, [], { draft: true, branch: "wip/diff-viewer", additions: 1204, deletions: 310, changed_files: 27, commits: 14, checks: "pending", labels: [{ name: "ui", color: "5319e7" }] }),
  mk(GT, 398, "Refactor ESM loader to use the shared mmap cache", "lena-o", 75, [ent("opus", "high", "running", 0, { t0: Date.now() / 1000 - 48 }), ent("sonnet", "medium", "done", 300)], { branch: "refactor/esm-mmap", additions: 355, deletions: 402, changed_files: 11, commits: 5, checks: "pending", labels: [{ name: "refactor", color: "c5def5" }, { name: "performance", color: "fbca04" }, { name: "needs-benchmark", color: "ededed" }, { name: "core", color: "0e8a16" }] }),
  mk(GT, 395, "Document the fixture layout and how to regenerate the real-data tests so contributors no longer need to ask in chat which files are private and which are safe to commit", "mira-k", 2900, [ent("sonnet", "medium", "queued", 0, { position: 1 })], { branch: "docs/fixtures", additions: 140, deletions: 22, changed_files: 4, commits: 3, checks: "none", labels: [{ name: "documentation", color: "0075ca" }] }),
  mk(GT, 390, "Handle empty string tables in SCOL export", "lena-o", 4300, [], { stale: true, branch: "fix/scol-empty", additions: 91, deletions: 7, changed_files: 5, commits: 4, checks: "success", labels: [{ name: "bug", color: "d73a4a" }] }),
  mk(GE, 1043, "Vulkan: batch descriptor updates per frame", "ravi-s", 22, [ent("sonnet", "medium", "done", 8, { posted: post(GE, 1043) }), ent("opus", "high", "done", 22, { failPost: true }), ent("haiku", "low", "done", 30)], { branch: "gfx/batch-descriptors", additions: 640, deletions: 233, changed_files: 14, commits: 9, checks: "failure", labels: [{ name: "rendering", color: "5319e7" }] }),
  mk(GE, 1041, "Scene: fix transform propagation for reparented nodes", "aiko-t", 130, [], { branch: "fix/reparent-transform", additions: 77, deletions: 19, changed_files: 3, commits: 2, checks: "success", labels: [{ name: "bug", color: "d73a4a" }, { name: "scene", color: "1d76db" }] }),
  mk(GE, 1039, "Add Papyrus-style script hot reload", "nomad-dev", 12, [ent("sonnet", "medium", "queued", 0, { position: 2 })], { branch: "feat/script-hot-reload", additions: 912, deletions: 48, changed_files: 18, commits: 11, checks: "pending", labels: [{ name: "enhancement", color: "a2eeef" }, { name: "scripting", color: "bfdadc" }] }),
  mk(GE, 1036, "WIP: terrain streaming", "aiko-t", 6000, [], { draft: true, branch: "wip/terrain-stream", additions: 2310, deletions: 0, changed_files: 41, commits: 23, checks: "none", labels: [{ name: "terrain", color: "0e8a16" }] }),
  mk(GE, 1034, "Audio: ring buffer underrun on device change", "ravi-s", 45, [ent("sonnet", "medium", "running", 0, { t0: Date.now() / 1000 - 21 })], { branch: "fix/audio-underrun", additions: 63, deletions: 21, changed_files: 4, commits: 3, checks: "pending", labels: [{ name: "audio", color: "fef2c0" }] }),
  mk(GE, 1030, "Docs: engine architecture overview", "mira-k", 8000, [ent("sonnet", "medium", "done", 4000)], { branch: "docs/architecture", additions: 260, deletions: 0, changed_files: 2, commits: 2, checks: "success", labels: [{ name: "documentation", color: "0075ca" }] }),
  mk(GE, 1027, "Input: remap gamepad dead zones", "lena-o", 20000, [], { stale: true }),
];
const demoSettings = { can_edit: true, owner_only: true, owner_set: true, default_model: "oc_kimi_k3", default_reviewer: "opencode", opencode_model: "oc_kimi_k3", meta_model: "ember_1_1", claude_model: "sonnet", default_effort: "medium", auto_post: false, verify: true, auto_review: false, auto_review_merged: false, skip_draft_auto_review: false, high_risk_claude: false, enforce_draft: false, auto_commit_suggestions: false, inline_suggestions: true, followup_min_severity: "medium", edit_comment_in_place: false, comment_style: "board",
  opencode_checker: "sonnet", check_min_severity: "medium", check_strictness: "strict", audit_every: 0, claude_cap: 50000, ready_status: true, ready_allows: "none", models: ["sonnet", "opus", "haiku", "ember_1_1", "oc_kimi_k3", "oc_glm_5", "oc_qwen3_coder"], efforts: ["low", "medium", "high"],
  claude_models: ["sonnet", "opus", "haiku"], meta_models: ["ember_1_1"], opencode_models: ["oc_kimi_k3", "oc_glm_5", "oc_qwen3_coder"],
  model_names: { ember_1_1: "Ember 1.1 (Meta)", oc_kimi_k3: "kimi-k3 (OpenCode)", oc_glm_5: "glm-5 (OpenCode)", oc_qwen3_coder: "qwen3-coder (OpenCode)" }, checkers: ["sonnet", "opus"], strictness_options: ["strict", "lenient"], audit_every_options: [0, 5, 10, 20], claude_caps: [0, 25000, 50000, 100000, 250000],
  providers: { github: { token_set: true }, claude: { signed_in: true, models: ["sonnet", "opus", "haiku"] }, meta: { key_set: true, endpoint: "api.meta.ai", models: { ember_1_1: "muse-ember-1.1" } }, opencode: { key_set: true, endpoint: "opencode.ai", models: { oc_kimi_k3: "kimi-k3", oc_glm_5: "glm-5", oc_qwen3_coder: "qwen3-coder" } } },
  repos: { server: ["example-org/example-tools", "example-org/example-repo"], added: ["example-org/example-engine"], max: 50, errors: {}, open: { "example-org/example-tools": 6, "example-org/example-repo": 4, "example-org/example-engine": 3 } } };
const demoGrades = { window: { limit: 5000, truncated: false }, models: { oc_kimi_k3: { count: 14, avg: 7.4, precision: 0.81, settled: 21, unsettled: 3, unchecked: 4, dropped_per_review: 0.9, audits: 2, missed_per_audit: 1.5, claude_tokens_per_review: 8400, opencode_tokens_per_review: 61200,
  recent: [6.5, 8, 7, 9, 5.5, 8.5, 7.5, 4, 8, 9, 7, 8.5, 6, 9].map((score, i) => ({ score, repo: i % 2 ? GT : GE, number: 1000 + i, mode: i === 7 ? "audit" : "check" })) } } };
const demoQueue = [];
let demoBusy = false, demoFirst = true;
function demoFind(repo, number) { return demoPrs.find(x => x.repo === repo && x.number === number); }
function demoPostNow(p, e) {
  e.posted = { url: `https://github.com/${p.repo}/pull/${p.number}#issuecomment-${p.number}0042`, at: nowS() };
  e.post_error = undefined;
}
function demoPositions() { demoQueue.forEach((j, i) => { j.e.position = i + 1; }); }
function demoPump() {
  if (demoBusy || !demoQueue.length) return;
  demoBusy = true;
  const job = demoQueue.shift();
  demoPositions();
  setTimeout(() => {
    job.e.state = "running"; job.e.position = undefined; job.e.t0 = Date.now() / 1000;
    setTimeout(() => {
      job.e.state = "done"; job.e.finished = nowS();
      if (demoSettings.auto_post) demoPostNow(job.p, job.e);
      demoBusy = false;
      demoPump();
    }, 3000);
  }, 1200);
}
function demoEnqueue(p, model, effort) {
  const e = { model, effort, state: "queued", posted: null, qAt: nowS() };
  p.reviews = [e, ...p.reviews.filter(r => r.model !== model)];
  p.stale = false;
  demoQueue.push({ p, e });
  demoPositions();
  demoPump();
}
function summarize(p) {
  const r = p.reviews[0];
  if (!r) return { state: p.stale ? "stale" : "none" };
  return { state: r.state, model: r.model, effort: r.effort, finished: r.finished, error: r.error, posted: r.posted || null, post_error: r.post_error, position: r.position };
}
async function demoState() {
  if (demoFirst) { demoFirst = false; await new Promise(r => setTimeout(r, 700)); }
  const prs = demoPrs.map(p => {
    const c = JSON.parse(JSON.stringify(p));
    c.review = summarize(p);
    if (p.reviews.some(r => r.state === "done")) {
      const by_model = p.number === 1043 ? { sonnet: 1, opus: 1 } : p.number === 409 ? { haiku: 1 } : {};
      c.review_outcome = { open: Object.values(by_model).reduce((a, b) => a + b, 0),
        by_model, held: p.number === 1030 ? 3 : 0, complete: p.number !== 1043 && p.number !== 1030 };
    }
    c.waiting_findings = p.number === 390 && !p.reviews.some(r => r.state === "done") ? 2 : 0;
    delete c.stale;
    for (const r of c.reviews) {
      const live = p.reviews.find(x => x.model === r.model);
      if (r.state === "running") r.live = demoLive(p, live);
      if (r.state === "queued") r.queue_total = demoQueued().length;
      delete r.failPost; delete r.t0; delete r.qAt;
    }
    return c;
  });
  return { configured: { github: true, claude: true, meta: true, opencode: true }, models: demoSettings.models, settings: JSON.parse(JSON.stringify(demoSettings)), fetched_at: nowS(), prs };
}
function demoReview(pr, model) {
  const p = demoFind(pr.repo, pr.number);
  const e = p && (model ? p.reviews.find(r => r.model === model) : p.reviews.find(r => r.state === "done" || r.state === "failed"));
  if (!e || (e.state !== "done" && e.state !== "failed")) return { ok: false, status: 404, body: { error: "no review yet" } };
  if (e.state === "failed") return { ok: true, status: 200, body: { state: "failed", model: e.model, effort: e.effort, error: e.error || "claude failed" } };
  const fin = e.finished * 1000;
  const demoFindings = pr.number === 1043 ? (
    e.model === "sonnet" ? [{ id: "A-F1", status: "open", severity: "high", kind: "bug", path: "src/vulkan/descriptors.cpp", line: 84, title: "Descriptor pool reset races with in-flight command buffer" }]
      : e.model === "opus" ? [{ id: "B-F1", status: "open", severity: "high", kind: "bug", path: "src/vulkan/descriptors.cpp", line: 84, title: "Descriptor pool reset races with in-flight command buffer" }] : []
  ) : pr.number === 409 && e.model === "haiku" ? [{ id: "H-F1", status: "open", severity: "medium", kind: "bug", path: "src/plugins/loader.cpp", line: 112, title: "Duplicate master check misses case-insensitive paths" }] : undefined;
  const demoSuggestions = pr.number === 412 && e.model === "opus" ? [{ path: "src/archive/decoder.cpp", start_line: 142, end_line: 145, anchored: true, note: "Flush partial tail block", original: "while (auto n = stream.read(buf, kBlock)) {\n    out.write(decode(buf, n));\n}", replacement: "while (auto n = stream.read(buf, kBlock)) {\n    if (n < kBlock) { pending.append(buf, n); break; }\n    out.write(decode(buf, n));\n}\nflush(pending);" }] : undefined;
  return { ok: true, status: 200, body: { state: "done", model: e.model, effort: e.effort, text: demoText(e.model), started: (fin - 134000) / 1000, finished: e.finished, truncated: pr.number === 1043, title: pr.title, posted: e.posted || null, post_error: e.post_error, findings: demoFindings, suggestions: demoSuggestions,
    usage: e.model.startsWith("oc_") ? { opencode: { total: 58300 }, claude: { total: 7900 } } : { claude: { total: e.model === "opus" ? 182000 : 121000 }, opencode: { total: 0 } },
    grade: e.model.startsWith("oc_") ? { mode: "check", checker: demoSettings.opencode_checker, score: 7.5, confirmed: 3, dropped: 1, unverified: 0, unchecked: 2, missed: [], summary: "" } : null } };
}
