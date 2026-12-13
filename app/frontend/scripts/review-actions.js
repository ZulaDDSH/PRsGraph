/* Actions */
async function runOne(pr, model, effort) {
  if (!pr || !canReview(model)) return;
  const k = keyOf(pr), rk = k + "|" + model;
  const mine = reviewsOf(pr).find(r => r.model === model);
  if ((mine && entryBusy(mine)) || running.has(rk)) return;
  const ciFailed = pr.checks === "failure";
  if (ciFailed && !confirm(`CI is failing on ${shortRepo(pr.repo)} #${pr.number}, so a review is not needed yet. Run a review anyway?`)) return;
  running.add(rk);
  const mark = markPending(pr, model, effort);
  renderAll();
  try {
    const receipt = await apiRun({ repo: pr.repo, number: pr.number, model, effort, confirm_ci_failed: ciFailed });
    endPending(mark);
    if (receipt && receipt.queued === false) toast(`${modelName(model)} review for ${shortRepo(pr.repo)} #${pr.number} was not queued: ${s(receipt.reason) || "it is already running"}${receipt.effort ? ` at ${effLabel(receipt.effort)} depth` : ""}.`, "warn");
    else {
      const current = byKey.get(k);
      if (current && receipt.sha === current.sha) markQueued(current, model, effort);
      toast(`Queued ${modelName(model)} review for ${shortRepo(pr.repo)} #${pr.number}.`, "ok");
    }
  } catch (e) { toast(`Could not queue the review: ${plain(e.message)}. Try again in a moment.`, "bad"); }
  endPending(mark);
  running.delete(rk);
  renderAll();
  load();
}
const BATCH_MAX = 25;
async function runSelected() {
  return runBatchList(S.view.filter(p => S.selected.has(keyOf(p))));
}
async function runAllVisible() {
  return runBatchList([...S.view]);
}
async function runBatchList(list) {
  const model = batchModelEl.value || defaultModel(), effort = batchEffortEl.value || defaultEffort();
  if (S.batchPending || !list.length || !canReview(model)) return;
  const failing = list.filter(p => p.checks === "failure").length;
  const confirmed = failing > 0 && confirm(`CI is failing on ${failing} of the ${list.length} pull requests, so reviews are not needed yet. Review those too? Choose Cancel to review only the others.`);
  S.batchPending = true;
  const marks = new Map();
  for (const p of list) {
    const mine = reviewsOf(p).find(r => r.model === model);
    if ((p.checks === "failure" && !confirmed) || (mine && entryBusy(mine))) continue;
    marks.set(keyOf(p), markPending(p, model, effort));
    S.selected.delete(keyOf(p));
  }
  const unmark = prs => {
    for (const p of prs) {
      const k = keyOf(p), m = marks.get(k);
      if (!m) continue;
      marks.delete(k);
      endPending(m);
      if (byKey.has(k)) S.selected.add(k);
    }
  };
  renderAll();
  try {
    const queued = [], skipped = [];
    let unsent = 0, why = "";
    for (let i = 0; i < list.length; i += BATCH_MAX) {
      const chunk = list.slice(i, i + BATCH_MAX);
      let b;
      try { b = await apiRun({ items: chunk.map(p => ({ repo: p.repo, number: p.number })), model, effort, confirm_ci_failed: confirmed }); }
      catch (e) { unsent = list.length - i; why = plain(e.message); break; }
      const got = Array.isArray(b.queued) ? b.queued : [];
      queued.push(...got);
      if (Array.isArray(b.skipped)) skipped.push(...b.skipped);
      unmark(chunk);
      for (const q of got) {
        const pr = byKey.get(q.repo + "#" + q.number);
        if (pr && q.sha === pr.sha) {
          markQueued(pr, model, effort);
          S.selected.delete(keyOf(pr));
        }
      }
      renderAll();
    }
    if (queued.length) toast(`Queued ${queued.length} ${modelName(model)} review${queued.length === 1 ? "" : "s"}.`, "ok");
    if (skipped.length) toast(`Skipped ${skipped.length}: ` + skipped.slice(0, 3).map(x => `${shortRepo(x.repo)} #${x.number} (${s(x.reason) || "skipped"})`).join(", ") + (skipped.length > 3 ? ", and more" : ""), "warn");
    if (unsent) toast(`Could not queue ${unsent} of the ${list.length} selected pull requests: ${why}. They are still selected; try again in a moment.`, "bad");
    else if (!queued.length && !skipped.length) toast("Nothing was queued. Select pull requests and try again.", "warn");
  } catch (e) { toast(`Could not queue the reviews: ${plain(e.message)}. Try again in a moment.`, "bad"); }
  finally { unmark(list); S.batchPending = false; }
  renderAll();
  load();
}
function cancelToast(r, done) {
  const late = r.committing ? "The review is already saving its result and can no longer be cancelled." : "";
  if (r.cancelled) toast(late ? done + " " + late : done, late ? "warn" : "ok");
  else toast(late || "Nothing to cancel: it already finished.", late ? "warn" : "info");
}
async function cancelOne(pr, model) {
  const unsent = [...pendingRuns].some(m => m.key === keyOf(pr) && m.model === model);
  try {
    const r = await apiCancel({ repo: pr.repo, number: pr.number, model });
    if (unsent && !r.cancelled && !r.committing) toast("The server has not queued this review yet. Cancel it again in a moment.", "warn");
    else cancelToast(r, `Cancelled the ${modelName(model)} review for ${shortRepo(pr.repo)} #${pr.number}.`);
  } catch (e) { toast("Could not cancel: " + plain(e.message) + ".", "bad"); }
  renderAll();
  load(false);
}
async function postReview(pr, model) {
  const pk = keyOf(pr) + "|" + model;
  if (S.posting.has(pk)) return;
  S.posting.add(pk);
  syncDrawer();
  try {
    const b = await apiPost({ repo: pr.repo, number: pr.number, sha: pr.sha, model });
    const url = safeUrl(b.url), at = { url: url || s(b.url), at: nowS() };
    for (const r of reviewsOf(pr)) if (r.model === model) { r.posted = at; r.post_error = undefined; }
    const sm = rv(pr);
    if (sm.model === model) sm.posted = at;
    toast("Posted the " + modelName(model) + " review to GitHub. ", "ok", 9000, url ? el("a", { href: url, target: "_blank", rel: "noopener noreferrer", text: "Open comment" }) : null);
  } catch (e) { toast("Could not post to GitHub: " + plain(e.message) + ".", "bad"); }
  S.posting.delete(pk);
  renderAll();
  load(true);
}

