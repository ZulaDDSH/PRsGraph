/* Loading */
function applyState(body) {
  S.configured = body.configured && typeof body.configured === "object" ? body.configured : {};
  S.settings = body.settings && typeof body.settings === "object" ? body.settings : null;
  if (S.settings && validList(S.settings.models)) S.models = S.settings.models;
  else if (validList(body.models)) S.models = body.models;
  if (S.settings && validList(S.settings.efforts)) S.efforts = S.settings.efforts;
  S.error = body.error ? s(body.error) : "";
  S.limit = body.rate_limit && typeof body.rate_limit === "object" && Number.isFinite(Number(body.rate_limit.until)) ? body.rate_limit : null;
  S.prs = Array.isArray(body.prs) ? body.prs.filter(p => p && typeof p === "object" && p.repo && p.number !== undefined) : [];
  const fa = toMs(body.fetched_at);
  S.fetchedAt = Number.isFinite(fa) ? fa : Date.now();
  byKey.clear();
  for (const p of S.prs) byKey.set(keyOf(p), p);
  for (const k of [...S.selected]) if (!byKey.has(k)) S.selected.delete(k);
  if (S.cursor && !byKey.has(S.cursor)) S.cursor = "";
  const now = new Map();
  for (const p of S.prs) for (const r of reviewsOf(p)) now.set(keyOf(p) + "|" + r.model, rstate(r));
  if (S.loaded) {
    for (const [pk, st] of now) {
      const was = prevState.get(pk);
      if (was !== "queued" && was !== "running") continue;
      const [k, model] = pk.split("|"), p = byKey.get(k);
      if (st === "done") {
        const n = p.review_outcome?.open, w = num(p.waiting_findings) > 0, outcome = p.review_outcome?.unavailable ? " Findings unavailable; check the server logs."
          : w ? " Its findings wait for the review of the latest commit, after CI finishes if it is still running."
          : n > 0 ? ` ${n} tracked finding${n === 1 ? " is" : "s are"} open.`
          : p.review_outcome?.held > 0 ? ` Review held: ${p.review_outcome.held} finding${p.review_outcome.held === 1 ? "" : "s"} not confirmed because the second check did not answer.`
          : p.review_outcome?.complete === true && n === 0 ? " No open findings." : " Findings not confirmed.";
        toast(`${modelName(model)} review finished: ${shortRepo(p.repo)} #${p.number}.${outcome}`, p.review_outcome?.unavailable || (n > 0 && !w) ? "warn" : "info");
      }
      else if (st === "failed") toast(`${modelName(model)} review failed: ${shortRepo(p.repo)} #${p.number}. Open it to read the error.`, "bad");
    }
  }
  prevState.clear();
  for (const [pk, st] of now) prevState.set(pk, st);
  for (const m of pendingRuns) showPending(m);
  S.loaded = true;
  if (route().page === "review") applyRoute();
}
function stateSig(body) {
  const { now, fetched_at, refreshing, prs, ...rest } = body;
  const list = (Array.isArray(prs) ? prs : []).filter(p => p && typeof p === "object");
  return JSON.stringify([rest, rest.rate_limit && limitText(rest.rate_limit), list.map(p => [Object.assign({}, p, { listed_at: 0, detail_at: 0 }), commitSettled(p), reviewedMatch(p), freshText(p)])]);
}
function schedule(ms) { clearTimeout(timer); if (!document.hidden) timer = setTimeout(() => load(false), ms); }
const STATE_CACHE_KEY = "pr_review_last_state_v1";
function hydrateCachedState() {
  if (DEMO) return false;
  try {
    const raw = sessionStorage.getItem(STATE_CACHE_KEY);
    if (!raw) return false;
    const body = JSON.parse(raw);
    if (!body || !Array.isArray(body.prs) || !body.prs.length) return false;
    takeClock(body.now);
    lastSig = stateSig(body);
    applyState(body);
    renderAll();
    syncSettingsDraft();
    paintSettings();
    syncSettingsAccess();
    return true;
  } catch { return false; }
}
function saveCachedState(body) {
  if (DEMO || !body || !Array.isArray(body.prs)) return;
  try { sessionStorage.setItem(STATE_CACHE_KEY, JSON.stringify(body)); } catch {}
}
async function load(force) {
  const id = ++reqId;
  refreshEl.classList.add("loading");
  let body = null, err = "";
  try { body = await apiState(!!force); } catch (e) { err = e.message || String(e); }
  if (id !== reqId) return;
  refreshEl.classList.remove("loading");
  if (body) {
    if (body.force_logout) {
      clearTimeout(timer);
      try { sessionStorage.removeItem(STATE_CACHE_KEY); } catch {}
      location.href = "/oauth2/sign_out?rd=" + encodeURIComponent("/review/");
      return;
    }
    saveCachedState(body);
    const recovering = !!S.loadError;
    S.loadError = "";
    takeClock(body.now);
    const sig = stateSig(body), listed = toMs(body.fetched_at);
    if (force || recovering || sig !== lastSig || !S.loaded) { lastSig = sig; applyState(body); renderAll(); syncSettingsDraft(); paintSettings(); syncSettingsAccess(); }
    else if (Number.isFinite(listed)) { S.fetchedAt = listed; renderUpdated(); }
    if (!LV.root.hidden && LV.watch !== liveWatch()) pollLive();
    schedule(body.refreshing ? 3000 : S.prs.some(anyBusy) ? 15000 : 60000);
  } else {
    S.loadError = err;
    S.loaded = true;
    renderAll();
    schedule(30000);
  }
  if (!RD.root.hidden && !RD.loading) loadReady(true);
}

/* Theme */
function effectiveTheme() {
  const t = document.documentElement.getAttribute("data-theme");
  if (t === "light" || t === "dark") return t;
  return window.matchMedia && matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
}
function paintThemeBtn() {
  const next = effectiveTheme() === "dark" ? "light" : "dark";
  themeEl.setAttribute("aria-label", `Switch to ${next} theme`);
  themeEl.title = `Switch to ${next} theme`;
  put(themeEl, icon("theme"));
}

