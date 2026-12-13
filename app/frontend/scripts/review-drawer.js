/* Drawer */
function setBody(node) { put(D.body, node); D.body.scrollTop = 0; }
function pendingPanel(pr, entry) {
  const wrap = el("div", { class: "pending" });
  const st = entry ? rstate(entry) : stateOf(pr);
  const watch = text => el("a", { class: "btn primary", href: liveHash(pr.repo, pr.number, entry.model), text });
  const copy = el("div", { class: "pending-copy" });
  const acts = el("div", { class: "pending-acts" });
  if (entry && st === "queued") {
    copy.append(
      el("p", { class: "pending-title", text: num(entry.position) !== null ? `${modelName(entry.model)} review is queued (position ${entry.position})` : `${modelName(entry.model)} review is queued` }),
      el("p", { class: "dash", text: "This panel updates automatically when the review finishes." }));
    acts.append(watch("See the queue"));
    wrap.append(el("div", { class: "pending-main" }, el("div", { class: "spinner" }), copy), acts);
  } else if (entry && st === "running") {
    const step = entry.live && s(entry.live.step) ? s(entry.live.step) : "Running review";
    copy.append(
      el("p", { class: "pending-title", text: `${modelName(entry.model)} is reviewing this pull request` }),
      el("p", { class: "dash", text: `Current step: ${step}. Updates automatically when ready.` }));
    acts.append(watch("Watch it live"));
    wrap.append(el("div", { class: "pending-main" }, el("div", { class: "spinner" }), copy), acts);
  } else {
    copy.append(el("p", { class: "pending-title", text: st === "stale" ? "New commits were pushed since the last review." : "This pull request has not been reviewed yet." }));
    if (st === "stale" && freshText(pr)) copy.append(el("p", { class: "hint", text: freshText(pr) }));
    acts.append(el("button", { class: "btn primary", type: "button", disabled: !canReview(modelFor(pr)), text: "Review with " + modelName(modelFor(pr)), on: { click: () => runOne(pr, modelFor(pr), effortFor(pr)) } }));
    wrap.append(el("div", { class: "pending-main" }, copy), acts);
  }
  if (waitingText(pr)) copy.append(el("p", { class: "hint q-waiting", text: waitingText(pr) }));
  return wrap;
}
function drawerPr() { return S.drawer ? byKey.get(S.drawer.key) : null; }
function renderDrawerHead(pr, entry, data) {
  const d = S.drawer, list = reviewsOf(pr);
  const info = Object.assign({}, entry || {}, data || {});
  D.title.textContent = s(pr.title) || "(untitled)";
  const url = safeUrl(pr.url);
  put(D.sub, 
    url ? el("a", { class: "ext", href: url, target: "_blank", rel: "noopener noreferrer" }, `${pr.repo} #${pr.number}`, icon("ext")) : el("span", { text: `${pr.repo} #${pr.number}` }),
    el("span", { class: "br", text: s(pr.branch) || "—" }), el("span", { class: "into", text: "into" }), el("span", { class: "br", text: s(pr.base) || "—" }));

  const viewable = list.filter(canViewR);
  const hasAllTab = viewable.length >= 2;
  D.tabs.hidden = list.length < 2;
  put(D.tabs, ...(list.length < 2 ? [] : [
    ...(hasAllTab ? [el("button", { class: "tab " + (num(pr.review_outcome?.open) > 0 ? "bad" : "ok"), type: "button", role: "tab", "aria-selected": String(d.model === "__all__"), tabIndex: d.model === "__all__" ? 0 : -1, dataset: { model: "__all__" }, title: "Combined findings across all reviewers" }, "All reviewers")] : []),
    ...list.map(r => {
      const on = r.model === d.model, st = rstate(r);
      return el("button", { class: "tab " + STATE[st].cls, type: "button", role: "tab", "aria-selected": String(on), tabIndex: on ? 0 : -1, dataset: { model: r.model }, title: `${modelName(r.model)}: ${STATE[st].label}` }, glyph(r), modelName(r.model), postedOf(r) ? icon("post", true) : null);
    })
  ]));

  const facts = [];
  if (info.model) facts.push(["Model", el("span", { text: modelName(info.model) + (MODEL_ID[info.model] ? " (" + MODEL_ID[info.model] + ")" : "") })]);
  if (info.effort) facts.push(["Depth", el("span", { text: effLabel(info.effort) })]);
  if (data && data.state === "done") {
    const access = Array.isArray(data.repo_access_parts) ? data.repo_access_parts : [];
    const read = access.filter(Boolean).length;
    const accessText = read && read < access.length ? `Repository access for ${read} of ${access.length} parts; the rest used the diff`
      : data.repo_access ? "Read the full repository" : data.related_code ? "Diff and related code excerpts" : "Diff only";
    facts.push(["Code access", el("span", { text: accessText })]);
    const g = data.grade, part = g && g.mode === "check" ? `Partly checked: ${(g.confirmed || 0) + (g.dropped || 0)} settled, ${g.unverified || 0} not settled, ${g.unchecked || 0} not checked${g.checkout === false ? ", from the diff only" : ""}`
      : g && g.unaudited_parts ? `Audit covered only part of the review (${g.unaudited_parts} part(s) not audited)` : "";
    const heldNote = g && g.failed ? `Did not answer: ${Number(g.held) || 0} finding(s) held back, run again to retry` : "";
    facts.push(["Second check", el("span", { text: heldNote || (data.verified ? "Findings re-checked against the code" : part || "Not run") })]);
  }
  const st0 = toMs(info.started), fin = toMs(info.finished);
  if (Number.isFinite(st0) && Number.isFinite(fin) && dur((fin - st0) / 1000)) facts.push(["Took", el("span", { text: dur((fin - st0) / 1000) })]);
  if (Number.isFinite(fin)) facts.push(["Finished", el("time", { title: full(fin), text: rel(fin), dataset: { ms: String(fin) } })]);
  if (entry && canViewR(entry)) facts.push(["Stages", el("a", { href: liveHash(pr.repo, pr.number, entry.model), text: "Stages and model output" })]);
  if (entry && rstate(entry) === "done") {
    const p = postedOf(info), purl = p ? safeUrl(p.url) : "";
    facts.push(["GitHub", p ? (purl ? el("a", { href: purl, target: "_blank", rel: "noopener noreferrer" }, "Posted to GitHub") : el("span", { text: "Posted to GitHub" })) : el("span", { text: "Not posted" })]);
  }
  put(D.facts, ...facts.map(([k, v]) => el("div", null, el("dt", { text: k }), el("dd", null, v))));

  const done = !!entry && rstate(entry) === "done", posted = !!postedOf(info);
  const pk = keyOf(pr) + "|" + d.model, posting = S.posting.has(pk);
  const other = list.find(r => r.model !== d.model && postedOf(r));
  const allMode = d.model === "__all__";
  const extMode = isExternalModel(d.model);
  D.post.hidden = !entry || allMode || extMode;
  D.post.textContent = posting ? "Posting…" : posted && S.settings && (S.settings.comment_style === "board" || S.settings.edit_comment_in_place) ? "Update GitHub comment" : posted ? "Post another GitHub comment" : "Post to GitHub";
  D.post.disabled = !done || posting || !S.configured.github;
  D.post.title = other && !posted ? "Posts a separate comment. Comments from other reviewers stay." : "";
  const eb = !!entry && entryBusy(entry);
  D.run.hidden = allMode;
  D.run.textContent = extMode ? "Sync CodeRabbit" : eb ? "Running…" : entry ? "Run again" : "Review";
  D.run.disabled = extMode ? !S.configured.github : (eb || !canReview(d.model));
}
const sigOf = (pr, entry) => [pr.sha, entry ? [entry.state, entry.finished, entry.effort, (postedOf(entry) || {}).url, entry.post_error, entry.position].join("/") : stateOf(pr)].join("|");

const LESSON_MAX = 1000;
const feedbackDrafts = new Map(), questionDrafts = new Map();
const drawerDraftKey = (pr, model) => JSON.stringify([pr.repo, pr.number, pr.sha, model]);
function olderDrafts(store, pr, model) {
  const rows = [];
  for (const [key, draft] of store) {
    const [repo, number, sha, reviewer] = JSON.parse(key);
    if (repo !== pr.repo || number !== pr.number || reviewer !== model || sha === pr.sha || draft.sent || !(draft.q || draft.note || draft.rating)) continue;
    const row = el("div", { class: "callout warn" }, el("p", { text: "Unsent draft for earlier commit " + sha + ". It will not be sent for this commit. Copy any text you want to reuse." }),
      el("pre", { text: draft.q || `${draft.rating || "No rating"}\n${draft.note}\nTeach reviewer: ${draft.teach ? "yes" : "no"}` }),
      el("button", { class: "btn sm", type: "button", text: "Discard earlier draft", disabled: !!draft.busy, on: { click: () => { store.delete(key); row.remove(); } } }));
    rows.push(row);
  }
  return rows;
}
function feedbackBox(pr, model, data) {
  const box = el("section", { class: "fb", "aria-label": "Review feedback" });
  const draftKey = drawerDraftKey(pr, model);
  const st = feedbackDrafts.get(draftKey) || { rating: "", note: "", teach: false, taught: false, sent: false, busy: false };
  feedbackDrafts.set(draftKey, st);
  st.views ||= new Map();
  for (const view of st.views.keys()) if (!view.isConnected) st.views.delete(view);
  const lessonLen = () => st.note.trim().split(/\s+/).join(" ").length;
  const tooLong = () => st.teach && lessonLen() > LESSON_MAX;
  const paint = () => {
    if (st.sent) { put(box, el("h3", { text: "Thanks, feedback saved." }), el("p", { class: "hint", text: st.taught ? "The note is now a lesson the reviewer applies in every repository it reviews. It can be edited or turned off on the Learning page." : "Recorded for the team." })); return; }
    const warn = el("p", { class: "hint", role: "alert", hidden: !tooLong() });
    const sendBtn = el("button", { class: "btn primary", type: "button", disabled: !st.rating || st.busy || tooLong(), text: st.busy ? "Sending…" : "Send feedback", on: { click: send } });
    const sync = () => {
      warn.hidden = !tooLong();
      warn.textContent = tooLong() ? `A lesson is at most ${LESSON_MAX} characters and this note is ${lessonLen()}. Shorten it, or untick the lesson box to save it as feedback only.` : "";
      sendBtn.disabled = !st.rating || st.busy || tooLong();
    };
    sync();
    const ta = el("textarea", { class: "ta", "aria-label": "What was right, wrong or missing", placeholder: "What was wrong or missing? Say it as a fact the reviewer can reuse, e.g. \"The native loader takes a file path only.\"", maxlength: "2000", disabled: st.busy, on: { input: e => { st.note = e.target.value; sync(); } } });
    ta.value = st.note;
    put(box, el("h3", { text: "Was this review right?" }),
      el("div", { class: "row", role: "radiogroup", "aria-label": "Rating" }, ...[["good", "Good"], ["partly", "Partly wrong"], ["wrong", "Mostly wrong"]].map(([v, t]) =>
        el("button", { class: "btn", type: "button", role: "radio", "aria-checked": String(st.rating === v), disabled: st.busy, text: t, on: { click: () => { st.rating = v; paint(); } } }))),
      ta,
      el("label", { class: "chk" }, el("input", { type: "checkbox", checked: st.teach, disabled: st.busy, on: { change: e => { st.teach = e.target.checked; sync(); } } }), "Also teach the reviewer: keep my note as a lesson for every repository this server reviews"),
      el("p", { class: "hint", text: `A lesson is shared: it goes into the reviews of every repository and organization on this server, not only ${shortRepo(pr.repo)}. Leave this unticked for anything private to this repository. Without it the note is only recorded for the team.` }),
      warn,
      el("div", { class: "row" }, sendBtn), ...olderDrafts(feedbackDrafts, pr, model));
  };
  const send = async () => {
    const note = st.note.trim(), teach = st.teach && !!note;
    st.busy = true; paint();
    try { await apiFeedback({ repo: pr.repo, number: pr.number, sha: pr.sha, model, rating: st.rating, note, teach }); st.sent = true; st.taught = teach; feedbackDrafts.delete(draftKey); }
    catch (e) { toast("Could not save feedback: " + plain(e.message) + ".", "bad"); }
    st.busy = false;
    for (const repaint of st.views.values()) repaint();
  };
  st.views.set(box, paint);
  paint();
  return box;
}

const CMD_INFO = {
  describe: ["Describe", "Writes a title idea, summary, file walkthrough and risks. You can post it as a comment or add it to the PR description (your own text is kept)."],
  improve: ["Suggest improvements", "Concrete code suggestions with file, line and a fixed snippet. Posted as one comment that is updated when you run it again."],
  ask: ["Ask a question", "Ask anything about this pull request. The answer is grounded in the code. Posting it adds a new comment that quotes your question."],
};
function toolsBox(pr) {
  const box = el("section", { class: "fb tools", "aria-label": "More tools" });
  const model = (S.drawer && S.drawer.model) || defaultModel(), effort = defaultEffort();
  const draftKey = drawerDraftKey(pr, model), draft = questionDrafts.get(draftKey) || { q: "" };
  questionDrafts.set(draftKey, draft);
  const st = { kind: draft.q ? "ask" : "", q: draft.q, data: null, busy: false, loaded: false, sha: "" };
  let timer = 0, generation = 0;
  const alive = () => box.isConnected && S.drawer && S.drawer.key === keyOf(pr);
  const current = (kind, token) => alive() && st.kind === kind && generation === token;
  const fetchState = async () => {
    const kind = st.kind, token = ++generation;
    let r;
    try { r = await apiCmdGet(pr, kind, model, st.sha); } catch (e) { r = { ok: false, status: 0, body: { error: e.message } }; }
    if (!current(kind, token)) return;
    st.loaded = true;
    if (r.ok && s(r.body.sha)) st.sha = s(r.body.sha);
    st.data = r.ok ? r.body : r.status === 404 ? null : { state: "failed", error: s(r.body.error) || "request failed" };
    paint();
    clearTimeout(timer);
    if (st.data && (st.data.state === "queued" || st.data.state === "running")) timer = setTimeout(fetchState, 3000);
  };
  const pick = kind => { clearTimeout(timer); generation++; st.kind = kind; st.sha = ""; st.data = null; st.busy = false; st.loaded = false; paint(); if (kind !== "ask") fetchState(); };
  const run = async () => {
    const kind = st.kind, token = ++generation;
    const submitted = st.q;
    if (kind === "ask" && byKey.get(keyOf(pr))?.sha !== pr.sha) { toast("The commit changed. Your question draft is kept with its original commit.", "warn"); return; }
    st.busy = true; paint();
    try {
      const queued = await apiCmdRun({ repo: pr.repo, number: pr.number, kind, model, effort, question: kind === "ask" ? submitted.trim() : undefined, expected_sha: kind === "ask" ? pr.sha : undefined });
      if (kind === "ask" && queued?.queued !== false && (!queued?.sha || queued.sha === pr.sha) && draft.q === submitted) { questionDrafts.delete(draftKey); draft.q = ""; st.q = ""; }
      if (!current(kind, token)) return;
      st.sha = s(queued && queued.sha);
      st.data = { state: "queued" };
      clearTimeout(timer); timer = setTimeout(fetchState, 2000);
    } catch (e) { if (current(kind, token)) toast("Could not start it: " + plain(e.message) + ".", "bad"); }
    if (current(kind, token)) { st.busy = false; paint(); }
  };
  const post = async mode => {
    if (mode === "description" && !confirm("Add this to the pull request description? Your existing text is kept and the block can be replaced later.")) return;
    const kind = st.kind, token = ++generation;
    st.busy = true; paint();
    try {
      const b = await apiCmdPost({ repo: pr.repo, number: pr.number, sha: st.sha || pr.sha, kind, model, mode });
      if (!current(kind, token)) return;
      toast(mode === "description" ? "Added to the PR description." : "Posted to GitHub.", "ok", 7000, safeUrl(b.url) ? el("a", { href: safeUrl(b.url), target: "_blank", rel: "noopener noreferrer", text: "Open" }) : null);
      st.busy = false; await fetchState();
    } catch (e) { if (current(kind, token)) { st.busy = false; toast("Could not post: " + plain(e.message) + ".", "bad"); paint(); } }
  };
  const paint = () => {
    const d = st.data, active = d && (d.state === "queued" || d.state === "running");
    const kids = [el("h3", { text: "More tools" }),
      el("div", { class: "row" }, ...Object.keys(CMD_INFO).map(k => el("button", { class: "btn", type: "button", "aria-pressed": String(st.kind === k), text: CMD_INFO[k][0], on: { click: () => pick(k) } })))];
    if (st.kind) kids.push(el("p", { class: "hint", text: CMD_INFO[st.kind][1] + " Uses " + modelName(model) + "." }));
    if (st.kind === "ask") {
      const askOff = () => !st.q.trim() || st.busy || !!active || !canReview(model);
      const ask = el("button", { class: "btn primary", type: "button", disabled: askOff(), text: "Ask", on: { click: run } });
      const ta = el("textarea", { class: "ta", "aria-label": "Your question", maxlength: "1000", placeholder: "e.g. Does this change break the save format for old files?", on: { input: e => { st.q = draft.q = e.target.value; questionDrafts.set(draftKey, draft); ask.disabled = askOff(); } } });
      ta.value = st.q;
      kids.push(ta, el("div", { class: "row" }, ask));
    }
    if (active) kids.push(el("div", { class: "pending" }, el("div", { class: "spinner" }), el("p", { text: "Working on it. This can take a few minutes." })));
    else if (d && d.state === "skipped") kids.push(el("div", { class: "callout warn", text: "Skipped: " + (s(d.error) || "the pull request changed") + "." }));
    else if (d && d.state === "failed") kids.push(el("div", { class: "callout bad", text: "It failed: " + (s(d.error) || "unknown error") + "." }));
    else if (d && d.state === "done") {
      if (d.post_error) kids.push(el("div", { class: "callout bad", text: "Posting failed: " + s(d.post_error) }));
      if (d.rerun_failure) kids.push(el("div", { class: "callout warn", text: "A later run of this commit failed, so this earlier result is kept: " + s(d.rerun_failure.error) }));
      if (d.coverage && d.coverage.note) kids.push(el("div", { class: "callout warn", text: s(d.coverage.note).replace(/`/g, "") }));
      if (typeof d.repo_access === "boolean") kids.push(el("p", { class: "hint", text: d.repo_access ? "Repository checkout was available." : "No repository checkout was available; the command saw only the supplied diff." }));
      kids.push(renderMarkdown(s(d.text) || "(Empty.)"));
      const sb = suggestionsBox(d.suggestions);
      if (sb) kids.push(sb);
      const link = d.posted && safeUrl(d.posted.url);
      kids.push(el("div", { class: "row" },
        el("button", { class: "btn primary", type: "button", disabled: st.busy || !S.configured.github, text: d.posted ? "Update comment on GitHub" : "Post as comment", on: { click: () => post("comment") } }),
        st.kind === "describe" ? el("button", { class: "btn", type: "button", disabled: st.busy || !S.configured.github, text: "Add to PR description", on: { click: () => post("description") } }) : null,
        st.kind !== "ask" ? el("button", { class: "btn", type: "button", disabled: st.busy || !canReview(model), text: "Run again", on: { click: run } }) : null,
        link ? el("a", { href: link, target: "_blank", rel: "noopener noreferrer", text: "Open on GitHub" }) : null));
    } else if (st.kind && st.kind !== "ask" && st.loaded) kids.push(el("div", { class: "row" }, el("button", { class: "btn primary", type: "button", disabled: st.busy || !canReview(model), text: "Run " + CMD_INFO[st.kind][0].toLowerCase(), on: { click: run } })));
    put(box, ...kids.filter(Boolean), ...olderDrafts(questionDrafts, pr, model));
  };
  paint();
  return box;
}

function applyFixesBox(pr, model, rawSuggestions) {
  const list = Array.isArray(rawSuggestions) ? rawSuggestions.filter(x => x && typeof x === "object" && s(x.path) && x.anchored === true) : [];
  const box = el("section", { class: "fb autofix-box", "aria-label": "Apply Fixes" });
  if (!list.length) {
    box.append(
      el("h3", { text: "Apply Fixes" }),
      el("p", { class: "hint", text: "This review has no anchored code-fix suggestions to apply." })
    );
    return box;
  }
  const items = list.map((x, idx) => ({
    idx,
    checked: true,
    editing: false,
    path: s(x.path),
    start_line: num(x.start_line) || 1,
    end_line: num(x.end_line) || num(x.start_line) || 1,
    note: s(x.note),
    finding: num(x.finding),
    original: s(x.replacement),
    replacement: s(x.replacement),
  }));
  let commitMsg = "";
  let busy = false;
  let result = null;
  let errorMsg = "";

  const paint = () => {
    const selected = items.filter(i => i.checked);
    const applyBtn = el("button", {
      class: "btn primary",
      type: "button",
      disabled: busy || !selected.length || !S.configured.github,
      text: busy ? "Pushing commit…" : `Apply & Push Selected (${selected.length})`,
      on: { click: doApply },
    });
    const toggleAllBtn = el("button", {
      class: "btn sm",
      type: "button",
      disabled: busy,
      text: selected.length === items.length ? "Unselect all" : "Select all",
      on: { click: () => { const next = selected.length !== items.length; items.forEach(i => { i.checked = next; }); paint(); } },
    });
    const msgInput = el("input", {
      type: "text",
      class: "inp",
      placeholder: `Optional commit message (default: fix: apply ${selected.length} review suggestion${selected.length === 1 ? "" : "s"})`,
      maxlength: "300",
      disabled: busy,
      on: { input: e => { commitMsg = e.target.value; } },
    });
    msgInput.value = commitMsg;

    const cards = items.map(it => {
      const range = it.end_line > it.start_line ? `${it.path}:${it.start_line}-${it.end_line}` : `${it.path}:${it.start_line}`;
      const edited = it.replacement !== it.original;
      const head = el("div", { class: "row", style: "justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap" },
        el("label", { class: "chk", style: "font-weight:600" },
          el("input", { type: "checkbox", checked: it.checked, disabled: busy, on: { change: e => { it.checked = e.target.checked; paint(); } } }),
          el("code", { text: range }),
          it.finding ? el("span", { class: "pill neu", text: `F${it.finding}` }) : null,
          edited ? el("span", { class: "pill info", text: "Edited" }) : null
        ),
        el("div", { class: "row", style: "gap:6px" },
          el("button", {
            class: "btn sm",
            type: "button",
            disabled: busy,
            text: it.editing ? "Done" : "Edit",
            on: { click: () => { it.editing = !it.editing; paint(); } },
          }),
          edited ? el("button", {
            class: "btn sm",
            type: "button",
            disabled: busy,
            text: "Reset",
            on: { click: () => { it.replacement = it.original; paint(); } },
          }) : null
        )
      );
      let bodyNode;
      if (it.editing) {
        const ta = el("textarea", {
          class: "ta",
          rows: String(Math.min(18, Math.max(4, it.replacement.split("\n").length + 1))),
          style: "font-family:var(--mono,monospace);font-size:12px",
          disabled: busy,
          on: { input: e => { it.replacement = e.target.value; } },
        });
        ta.value = it.replacement;
        bodyNode = ta;
      } else {
        bodyNode = el("pre", { style: "margin:6px 0 0;max-height:260px;overflow:auto", text: it.replacement || "(deletes lines)" });
      }
      return el("div", { class: "callout", style: "margin:10px 0" },
        head,
        it.note ? el("p", { class: "hint", style: "margin:4px 0 6px", text: it.note }) : null,
        bodyNode
      );
    });

    const out = [
      el("h3", { text: `Apply Fixes (${items.length} suggestion${items.length === 1 ? "" : "s"} from ${modelName(model)})` }),
      el("p", { class: "hint", text: "Review each suggested fix, click Edit to modify any snippet, then push all selected fixes in one batched commit (0 extra AI tokens)." }),
      el("div", { class: "row", style: "gap:8px;align-items:center;flex-wrap:wrap;margin:8px 0" }, toggleAllBtn, applyBtn),
      el("div", { style: "margin:6px 0 10px" }, msgInput),
    ];
    if (errorMsg) out.push(el("div", { class: "callout bad", text: errorMsg }));
    if (result && result.committed) {
      const link = safeUrl(result.url);
      out.push(el("div", { class: "callout ok" },
        `Pushed commit ${s(result.sha).slice(0, 7)} to ${s(result.branch)} (${result.files.length} file${result.files.length === 1 ? "" : "s"}). `,
        link ? el("a", { href: link, target: "_blank", rel: "noopener noreferrer", text: "View commit on GitHub" }) : null
      ));
    }
    out.push(...cards);
    put(box, ...out);
  };

  const doApply = async () => {
    const selected = items.filter(i => i.checked).map(i => ({
      path: i.path,
      start_line: i.start_line,
      end_line: i.end_line,
      replacement: i.replacement,
      note: i.note,
      finding: i.finding,
    }));
    if (!selected.length) return;
    busy = true; errorMsg = ""; result = null; paint();
    try {
      const res = await apiApplySuggestions({
        repo: pr.repo,
        number: pr.number,
        sha: pr.sha,
        items: selected,
        commit_message: commitMsg.trim(),
      });
      result = res;
      if (res.committed) {
        const link = safeUrl(res.url);
        toast(`Applied ${selected.length} fix${selected.length === 1 ? "" : "es"} in commit ${s(res.sha).slice(0, 7)}.`, "ok", 8000,
          link ? el("a", { href: link, target: "_blank", rel: "noopener noreferrer", text: "Open commit" }) : null);
        load();
      } else {
        toast(s(res.reason) || "No file changes to commit.", "warn");
      }
    } catch (e) {
      errorMsg = "Could not apply suggestions: " + plain(e.message) + ".";
      toast(errorMsg, "bad");
    }
    busy = false;
    paint();
  };

  paint();
  return box;
}

