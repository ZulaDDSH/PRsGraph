/* Live review: #run/<owner>/<repo>/<number>/<model> follows one review of the pull request's current commit. While it runs the page asks the server
   every 1.5 seconds for what changed since the version it last got (`after`); once it finishes the server sends the stages stored with the review,
   so the page still works afterwards. Stages come from reviewer.job, the feed from the model's own stream (progress.py): the files it reads, the
   searches it runs, its thinking and the text it writes. The server removes keys and tokens from every line before it sends it. */
const LV = { root: $("#live"), key: "", repo: "", number: 0, model: "", sha: "", data: null, events: new Map(), rows: new Map(), ver: 0, trimmed: 0, error: "", none: false, gone: false,
  timer: 0, seq: 0, watch: "", filter: "all", prevHist: false, top: null, summary: null, stages: null, feedSec: null, feedHead: null, feedBar: null, feedButtons: null, feedDrop: null, feedNone: null, feed: null };
const LV_MAX = 1500;  // feed lines the page keeps; the oldest go first
const LV_FILTERS = [["all", "Everything"], ["model", "Model output"], ["tools", "Files and searches"]];
const LV_SHOW = { all: null, model: ["step", "output", "thinking", "warn"], tools: ["step", "tool", "note", "warn"] };
const LV_KIND = { step: "Stage", output: "Model", thinking: "Thinking", tool: "Tool", note: "Note", warn: "Warning" };
const liveHash = (repo, number, model) => `#run/${repo}/${number}/${model}`;
// Times on this page are the server's (seconds since 1970). S.skew is how far this computer's clock is ahead of the server's, from the server's `now`.
const srvNow = () => (Date.now() - (S.skew || 0)) / 1000;
function takeClock(now) { if (typeof now === "number" && Number.isFinite(now)) S.skew = Date.now() - now * 1000; }
function clock(sec) {
  sec = Number.isFinite(sec) && sec > 0 ? Math.floor(sec) : 0;
  const h = Math.floor(sec / 3600), m = Math.floor(sec / 60) % 60, x = String(sec % 60).padStart(2, "0");
  return h ? `${h}:${String(m).padStart(2, "0")}:${x}` : `${m}:${x}`;
}
async function apiProgress(p) {
  if (DEMO) return demoProgress(p);
  const q = new URLSearchParams({ repo: p.repo, n: String(p.number), sha: p.sha, model: p.model, after: String(p.after || 0) });
  return call("/review/api/progress?" + q.toString());
}
const lvRunning = () => !!LV.data && LV.data.live === true && LV.data.state !== "queued";
function resetFeed() {
  LV.events.clear(); LV.rows.clear(); LV.ver = 0; LV.trimmed = 0;
  if (LV.feed) put(LV.feed);
}
// One answer from the server. While the review runs it holds only the lines that changed since `after`, so they are merged by their number;
// anything else (the first answer, the queue, the stored stages of a finished review) replaces what the page had.
function takeProgress(b) {
  takeClock(b.now);
  const merge = b.live === true && b.state !== "queued" && lvRunning() && b.started === LV.data.started && Number.isFinite(b.ver) && b.ver >= LV.ver;
  if (!merge) resetFeed();
  for (const e of Array.isArray(b.events) ? b.events : []) if (e && typeof e === "object" && Number.isFinite(e.seq)) LV.events.set(e.seq, e);
  if (LV.events.size > LV_MAX) {
    const drop = [...LV.events.keys()].slice(0, LV.events.size - LV_MAX);
    for (const k of drop) { LV.events.delete(k); const r = LV.rows.get(k); if (r) { r.row.remove(); LV.rows.delete(k); } }
    LV.trimmed += drop.length;
  }
  LV.ver = Number.isFinite(b.ver) ? b.ver : 0;
  LV.data = b;
}
function liveWatch() {
  const pr = byKey.get(LV.key);
  const entry = pr && reviewsOf(pr).find(r => r.model === LV.model);
  return JSON.stringify(pr ? [pr.sha, entry && rstate(entry), entry && entry.started, entry && entry.finished] : []);
}
function liveAfter(ms) { if (!document.hidden) LV.timer = setTimeout(pollLive, ms); }
async function pollLive() {
  clearTimeout(LV.timer);
  if (LV.root.hidden) return;
  const seq = ++LV.seq, pr = byKey.get(LV.key);
  LV.watch = liveWatch();
  if (!pr) {
    // The list has not loaded yet; or the pull request is closed, or not in a repository this server reviews.
    if (!S.loaded || S.loadError) { liveAfter(S.loaded ? 5000 : 500); return; }
    LV.gone = true; LV.data = null; resetFeed(); paintLive();
    liveAfter(5000);
    return;
  }
  LV.gone = false;
  if (s(pr.sha) !== LV.sha) { LV.sha = s(pr.sha); LV.data = null; LV.none = false; resetFeed(); paintLive(); }  // new commits: the review of the new head
  let next = 5000;
  try {
    const r = await apiProgress({ repo: LV.repo, number: LV.number, sha: LV.sha, model: LV.model, after: lvRunning() ? LV.ver : 0 });
    if (seq !== LV.seq || LV.root.hidden) return;
    LV.error = "";
    if (r.status === 404) { LV.none = true; LV.data = null; resetFeed(); next = 20000; }
    else if (!r.ok || !r.body.state) throw new Error(s(r.body.error) || (r.ok ? "the answer was incomplete" : "HTTP " + r.status));
    else {
      const was = lvRunning() || (LV.data && LV.data.state === "queued");
      LV.none = false;
      takeProgress(r.body);
      next = r.body.live === true ? (r.body.state === "queued" ? 3000 : 1500) : 20000;
      if (was && r.body.live !== true) load(false);  // it just finished: refresh the list behind this page
    }
  } catch (e) {
    if (seq !== LV.seq || LV.root.hidden) return;
    LV.error = "Could not load the progress: " + plain(e.message) + ". Trying again.";
  }
  paintLive();
  if (next) liveAfter(next);
}
function buildLive() {
  LV.top = el("div", { class: "sptop" });
  LV.summary = el("div");
  LV.stages = el("section", { class: "lvsec", "aria-labelledby": "lv-sh" });
  LV.feedHead = el("div", { class: "spsh" });
  LV.feedButtons = new Map();
  const filters = el("div", { class: "seg", role: "group", "aria-label": "Show" }, ...LV_FILTERS.map(([id, label]) => {
    const count = id === "all" ? null : el("span", { class: "c" });
    const button = el("button", { type: "button", dataset: { fid: "lvf-" + id },
      on: { click: () => { LV.filter = id; paintFeed(LV.data); } } }, label, count);
    LV.feedButtons.set(id, { button, count });
    return button;
  }));
  LV.feedDrop = el("span", { class: "hint", hidden: true });
  LV.feedBar = el("div", { class: "lvfbar" }, filters, LV.feedDrop);
  LV.feedNone = el("p", { class: "hint lvnone", hidden: true });
  LV.feed = el("div", { class: "lvfeed", role: "log", "aria-live": "off", "aria-labelledby": "lv-fh", tabindex: "0" });
  LV.feedSec = el("section", { class: "lvsec", "aria-labelledby": "lv-fh" }, LV.feedHead, LV.feedBar, LV.feedNone, LV.feed);
  put(LV.root, LV.top, el("div", { class: "spc" }, LV.summary, LV.stages, LV.feedSec));
}
function stateChip(d) {
  if (LV.gone || LV.none || !d) return null;
  const st = d.state === "queued" ? ["Queued", "info"] : lvRunning() ? ["Running", "info"] : d.state === "failed" ? ["Failed", "bad"] : ["Finished", "ok"];
  return el("span", { class: "badge " + st[1] }, st[0] === "Running" ? el("i", { class: "dot pulse" }) : null, st[0]);
}
async function cancelFromLive(btn) {
  btn.disabled = true;
  const giveBack = setTimeout(() => { btn.disabled = false; }, 30000);
  try {
    const r = await apiCancel({ repo: LV.repo, number: LV.number, model: LV.model });
    cancelToast(r, "Review cancelled.");
    load(false);
    await pollLive();
  } catch (e) { toast("Could not cancel: " + plain(e.message) + ".", "bad"); }
  clearTimeout(giveBack);
  btn.disabled = false;
}
function openReviewFromLive() {
  const pr = byKey.get(LV.key), model = LV.model;
  leavePage();
  if (pr) openDrawer(pr, null, model);
}
const prName = x => `${shortRepo(x.repo)} #${x.number} (${modelName(x.model)})`;
function paintLive() {
  if (LV.root.hidden || !LV.top) return;
  const pr = byKey.get(LV.key), d = LV.data, url = pr ? safeUrl(pr.url) : "";
  const finished = !!d && d.live !== true && (d.state === "done" || d.state === "failed");
  const chip = stateChip(d), canOpen = finished && !!pr, canCancel = !!d && d.live === true && (d.state === "queued" || d.state === "running");
  const sub = `${LV.repo} #${LV.number}${pr && s(pr.title) ? ": " + s(pr.title) : ""}. ${modelName(LV.model)} review${LV.sha ? " of commit " + LV.sha.slice(0, 7) : ""}.`;
  const key = JSON.stringify([chip && chip.textContent, canOpen, canCancel, url, sub]);
  if (LV.top.dataset.key !== key) {
    const held = LV.top.contains(document.activeElement) ? document.activeElement.dataset.fid : "";
    LV.top.dataset.key = key;
    put(LV.top, el("div", { class: "sphead" },
      el("button", { class: "btn", type: "button", dataset: { fid: "back" }, text: "← Back", on: { click: () => leavePage() } }),
      el("h2", { id: "lvTitle", tabindex: "-1", dataset: { fid: "title" }, text: "Review progress" }), chip,
      el("span", { class: "spacer" }),
      canOpen ? el("button", { class: "btn", type: "button", dataset: { fid: "open" }, text: "Open review", on: { click: openReviewFromLive } }) : null,
      canCancel ? el("button", { class: "btn", type: "button", dataset: { fid: "cancel" }, text: "Cancel review", on: { click: ev => cancelFromLive(ev.currentTarget) } }) : null,
      url ? el("a", { class: "btn", href: url, target: "_blank", rel: "noopener noreferrer", dataset: { fid: "github" } }, "Open on GitHub", icon("ext")) : null),
    el("p", { class: "lvsub", text: sub }));
    if (held) (LV.top.querySelector(`[data-fid="${held}"]`) || LV.top.querySelector("h2")).focus({ preventScroll: true });
  }
  paintSummary(pr, d);
  paintStages(d);
  paintFeed(d);
}
function paintSummary(pr, d) {
  const out = [];
  if (LV.error) out.push(el("div", { class: "callout warn", text: LV.error }));
  if (LV.gone) out.push(el("div", { class: "callout" }, el("strong", { text: "This pull request is not in the open list. " }),
    "It may be closed or merged, or in a repository the server does not review. Progress is shown for open pull requests only."));
  else if (LV.none) out.push(el("div", { class: "callout" }, el("strong", { text: `No ${modelName(LV.model)} review of the latest commit yet. ` }),
    "Start one from the pull request list. This page follows it as soon as it is queued."));
  else if (!d) out.push(LV.error ? null : el("p", { class: "hint", text: "Loading…" }));
  else if (d.state === "queued") {
    const pos = num(d.position), total = num(d.total), qa = num(d.queued_at);
    const running = Array.isArray(d.running) ? d.running.filter(x => x && x.repo) : [], ahead = Array.isArray(d.ahead) ? d.ahead.filter(x => x && x.repo) : [];
    out.push(statsRow([["Status", "Queued"], ["Place in queue", pos !== null ? `${pos}${total ? " of " + total : ""}` : "—"], ["Model", modelName(d.model || LV.model)],
      ["Depth", d.effort ? effLabel(d.effort) : "—"], ["Waiting", qa !== null ? el("span", { dataset: { since: String(qa) }, text: clock(srvNow() - qa) }) : "—"]]));
    out.push(el("div", { class: "callout" }, el("strong", { text: "Waiting in the queue. " }),
      "The server only runs a few reviews at once, so this one starts when a slot frees up. Its stages and output appear here as soon as it starts.",
      running.length ? el("p", { class: "hint", text: "Running now: " + running.map(prName).join(", ") + "." }) : null,
      ahead.length ? el("div", null, el("p", { class: "hint", text: "Ahead of it in the queue:" }), el("ol", { class: "lvq" }, ...ahead.map(x => el("li", { text: prName(x) })))) : null));
  } else {
    const st = d.stats && typeof d.stats === "object" ? d.stats : {}, t0 = num(d.started), t1 = num(d.finished);
    const n = v => (num(v) ? fmt(v) : "—");
    out.push(statsRow([
      ["Model", modelName(d.model || LV.model)], ["Depth", d.effort ? effLabel(d.effort) : "—"],
      lvRunning() ? ["Elapsed", t0 !== null ? el("span", { dataset: { since: String(t0) }, text: clock(srvNow() - t0) }) : "—"] : ["Took", t0 !== null && t1 !== null ? clock(t1 - t0) : "—"],
      ["Tokens", n(st.tokens)], ["Files read", n(st.files)], ["Tool calls", n(st.tool_calls)]]));
    if (d.state === "failed" && s(d.error)) out.push(el("div", { class: "callout bad" }, el("strong", { text: "The review failed. " }), s(d.error)));
    if (d.missing) out.push(el("div", { class: "callout" }, el("strong", { text: "No stages for this review. " }),
      "It ran before the server recorded progress. Reviews from now on keep their stages and output."));
  }
  put(LV.summary, ...out);
}
function statsRow(items) {
  return el("dl", { class: "lvstats" }, ...items.map(([k, v]) => el("div", null, el("dt", { text: k }), el("dd", null, v))));
}
function paintStages(d) {
  const steps = d && Array.isArray(d.steps) ? d.steps.filter(x => x && typeof x === "object" && x.name) : [];
  LV.stages.hidden = !steps.length;
  if (!steps.length) { put(LV.stages); return; }
  if (!LV.stages.querySelector("tbody")) put(LV.stages,
    el("div", { class: "spsh" }, el("h3", { id: "lv-sh", text: "Stages" }), el("p")),
    el("div", { class: "lvbar", role: "img", "aria-label": "Time spent in each stage" }),
    el("div", { class: "lgwrap" }, el("table", { class: "lvtbl", "aria-label": "Review stages" },
      el("thead", null, el("tr", null, el("th", { class: "n", scope: "col", text: "#" }), el("th", { scope: "col", text: "Stage" }), el("th", { class: "who", scope: "col", text: "Done by" }),
        el("th", { class: "at", scope: "col", text: "Started" }), el("th", { class: "took", scope: "col", text: "Took" }), el("th", { class: "tok", scope: "col", text: "Tokens" }))),
      el("tbody"))));
  const t0 = num(d.started), now = srvNow();
  const took = x => { const a = num(x.started), b = num(x.finished); return a === null ? 0 : Math.max(0, (b !== null ? b : now) - a); };
  const total = steps.reduce((a, x) => a + took(x), 0) || 1;
  const stOf = x => (x.state === "failed" ? "failed" : x.finished === null || x.finished === undefined ? (lvRunning() ? "running" : "done") : "done");
  const row = (x, i) => {
    const st = stOf(x), a = num(x.started), tokens = num(x.tokens);
    return el("tr", { class: st === "running" ? "run" : null },
      el("td", { class: "n", text: String(i + 1) }),
      el("td", null, el("div", { class: "sn" }, st === "running" ? el("i", { class: "dot pulse", style: { display: "inline-block", marginRight: "6px", color: "var(--signal)" } }) : st === "failed" ? icon("close", true) : null, s(x.name)),
        s(x.detail) ? el("div", { class: "sd", text: s(x.detail) }) : null),
      el("td", { class: "who", text: x.who ? modelName(x.who) : "Server" }),
      el("td", { class: "at", text: a !== null && t0 !== null ? "+" + clock(a - t0) : "—" }),
      el("td", { class: "took" }, st === "running" && a !== null ? el("span", { dataset: { since: String(a) }, text: clock(now - a) }) : clock(took(x))),
      el("td", { class: "tok", text: tokens ? fmt(tokens) : "—" }));
  };
  const note = LV.stages.querySelector(".spsh p"), words = lvRunning() ? "Each stage of the review so far. The highlighted one is running now." : "Each stage of the review, in order, with how long it took.";
  if (note.textContent !== words) note.textContent = words;
  const bar = LV.stages.querySelector(".lvbar"), rows = LV.stages.querySelector("tbody");
  steps.forEach((x, i) => {
    const span = bar.children[i] || bar.appendChild(el("span"));
    span.className = stOf(x);
    span.title = `${s(x.name)}: ${clock(took(x))}`;
    span.style.flex = `${Math.max(took(x) / total, 0.004)} 1 0`;
    const ticking = stOf(x) === "running" && num(x.started) !== null, old = rows.children[i];
    const key = JSON.stringify([stOf(x), t0, x.name, x.detail, x.who ? modelName(x.who) : "", x.started, x.tokens, ticking ? "" : clock(took(x))]);
    if (old && old.dataset.key === key) return;
    const tr = row(x, i);
    tr.dataset.key = key;
    if (old) old.replaceWith(tr); else rows.append(tr);
  });
  for (const list of [bar, rows]) while (list.children.length > steps.length) list.children[steps.length].remove();
}
function feedRow(e, t0) {
  const kind = Object.hasOwn(LV_KIND, e.kind) ? e.kind : "note", at = num(e.at);
  const label = kind === "step" && e.who ? s(e.text) + " · " + modelName(e.who) : s(e.text);
  const x = el("span", { class: "lvx", text: label });
  const row = el("div", { class: "lvl k-" + kind, dataset: { seq: String(e.seq) } },
    el("span", { class: "lvt", text: at !== null && t0 !== null ? "+" + clock(at - t0) : "" }), el("span", { class: "lvk", text: LV_KIND[kind] }), x);
  return { row, x, kind, label };
}
function paintFeed(d) {
  const show = !!d && !LV.gone && !LV.none && d.state !== "queued" && !d.missing;
  LV.feedSec.hidden = !show;
  if (!show) return;
  const counts = { all: 0, model: 0, tools: 0 };
  for (const e of LV.events.values()) {
    counts.all++;
    if (LV_SHOW.model.includes(e.kind) && e.kind !== "step") counts.model++;
    if (LV_SHOW.tools.includes(e.kind) && e.kind !== "step") counts.tools++;
  }
  put(LV.feedHead, el("h3", { id: "lv-fh" }, lvRunning() ? el("i", { class: "dot pulse", style: { color: "var(--signal)" } }) : null, lvRunning() ? "Live output" : "Output"),
    el("p", { text: "What the model read, searched for, thought and wrote, as it happened. Keys and tokens are removed on the server before anything is sent." }));
  const dropped = (num(d.dropped) || 0) + LV.trimmed;
  for (const [id, { button, count }] of LV.feedButtons) {
    button.setAttribute("aria-pressed", String(LV.filter === id));
    if (count) count.textContent = String(counts[id]);
  }
  LV.feedDrop.hidden = !dropped;
  LV.feedDrop.textContent = dropped ? `The first ${fmt(dropped)} line${dropped === 1 ? " is" : "s are"} not shown.` : "";
  const f = LV.feed, only = LV_SHOW[LV.filter];
  const atEnd = !(f.scrollHeight > 0) || f.scrollHeight - f.scrollTop - f.clientHeight < 48;
  const t0 = num(d.started);
  let shown = 0;
  for (const [seq, e] of LV.events) {
    let r = LV.rows.get(seq);
    const label = e.kind === "step" && e.who ? s(e.text) + " · " + modelName(e.who) : s(e.text);
    if (!r) { r = feedRow(e, t0); LV.rows.set(seq, r); f.append(r.row); }
    else if (r.label !== label) { r.x.textContent = label; r.label = label; }
    r.row.hidden = !!only && !only.includes(r.kind);
    if (!r.row.hidden && r.kind !== "step") shown++;
  }
  LV.feedNone.hidden = shown > 0;
  LV.feedNone.textContent = lvRunning() ? (LV.filter === "tools" ? "The model has not opened a file yet." : "Nothing yet. Lines appear here as the model works.")
    : LV.filter === "all" ? "This review left no output." : "Nothing of this kind in this review.";
  f.hidden = !LV.rows.size;
  if (atEnd && lvRunning()) f.scrollTop = f.scrollHeight;
}
function hideLivePage() {
  LV.root.hidden = true; LV.seq++; clearTimeout(LV.timer);
  if (route().page === "run") history.replaceState(null, "", location.pathname + location.search);
}
function openLive(r) {
  const key = r.repo + "#" + r.number;
  if (!LV.root.hidden && LV.key === key && LV.model === r.model) return;
  const first = LV.root.hidden;
  Object.assign(LV, { key, repo: r.repo, number: r.number, model: r.model, sha: "", data: null, error: "", none: false, gone: false, filter: "all" });
  resetFeed();
  if (first) {
    closeEffortMenu(false);
    if (S.drawer) closeDrawer();
    LV.prevHist = H.on;
    if (H.on) { closeHist(); H.bar.hidden = H.wrap.hidden = true; }
    for (const id of ["notices", "stats"]) { const n = document.getElementById(id); if (n) n.hidden = true; }
    document.querySelector(".toolbar:not(#histbar)").hidden = true;
    $("#tablewrap").hidden = true;
    LV.root.hidden = false;
  }
  buildLive();
  paintLive();
  pollLive();
  LV.root.scrollTop = 0;
  const h = LV.root.querySelector("h2");
  if (h) h.focus();
}
function closeLive(refocus) {
  if (LV.root.hidden) return;
  const key = LV.key, model = LV.model;
  hideLivePage();
  showHistory(LV.prevHist);
  if (refocus && !LV.prevHist) focusRow(key, "live", model);
}

