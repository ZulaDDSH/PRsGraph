"use strict";
module.exports = async function run({ sandbox, doc, winListeners, failures, tick, text, GT, api }) {
  const { S, ST, load, demoSettings } = api;
  const settle = async () => { for (let i = 0; i < 4; i++) await tick(); };
  const wait = ms => new Promise(r => setTimeout(r, ms));
  const reply = (status, body) => ({ ok: status < 400, status, json: async () => body });
  const copy = x => JSON.parse(JSON.stringify(x));
  const RealDate = sandbox.Date, realFetch = sandbox.fetch;
  let ahead = 0;
  sandbox.Date = class extends RealDate {
    constructor(...a) { if (a.length) super(...a); else super(RealDate.now() + ahead); }
    static now() { return RealDate.now() + ahead; }
  };
  const nowS = () => Math.floor(sandbox.Date.now() / 1000);
  const iso = secondsAgo => new RealDate((nowS() - secondsAgo) * 1000).toISOString();
  const pull = (number, extra) => Object.assign({ repo: GT, number, sha: "perf" + number, title: "Perf check " + number, author: "someone", url: "", reviews: [], checks: "success", pushed: iso(7200), listed_at: nowS(), detail_at: nowS() }, extra);
  const server = prs => ({ configured: { github: true, claude: true, opencode: true }, models: demoSettings.models, settings: copy(demoSettings), fetched_at: nowS() - 600, now: nowS(), prs });
  const rows = doc.getElementById("rows");
  const row = number => rows.rows.find(r => text(r).includes("Perf check " + number));
  api.setDemo(false);
  S.q = ""; S.repo = "all"; S.author = "all"; S.status = "all"; S.reviewed = "all"; S.hideDrafts = false; S.selected.clear();

  {
    const body = server([pull(9201), pull(9202)]);
    sandbox.fetch = async () => reply(200, copy(body));
    await load(); await settle();
    const first = row(9201), updated = doc.getElementById("updated");
    if (!first) failures.push("Refresh: the test pull requests were not listed");
    body.fetched_at += 300; body.now += 300; body.refreshing = true;
    body.prs.forEach(p => { p.listed_at += 300; p.detail_at += 300; });
    await load(); await settle();
    if (row(9201) !== first) failures.push("Refresh: an answer that differs only in its listing times rebuilt the table");
    if (updated.title !== new RealDate(body.fetched_at * 1000).toLocaleString()) failures.push("Refresh: the Updated time did not follow a new listing time");
    body.prs[0].title = "Perf check 9201 renamed";
    await load(); await settle();
    if (!row(9201) || !text(row(9201)).includes("renamed")) failures.push("Refresh: a changed title did not reach the table");
  }
  {
    const body = server([pull(9203, { checks: "pending", pushed: iso(590) })]);
    sandbox.fetch = async () => reply(200, copy(body));
    await load(); await settle();
    const before = row(9203);
    ahead += 60e3;
    await load(); await settle();
    if (!before || row(9203) === before) failures.push("Refresh: a commit that settled while the answer stayed the same was not redrawn");
  }
  {
    const body = server([pull(9204, { review: { state: "stale" }, fresh: { state: "stale", reviewed_sha: "abc1234", reviewed_at: nowS() - 120, commits: 1 } })]);
    sandbox.fetch = async () => reply(200, copy(body));
    await load(); await settle();
    const badge = () => (row(9204).querySelectorAll(".badge").find(b => /Last reviewed/.test(b.title)) || { title: "" }).title;
    const before = badge();
    ahead += 3 * 3600e3;
    await load(); await settle();
    if (!before || badge() === before || !badge().includes("3 h ago")) failures.push(`Refresh: the last-reviewed age froze: "${before}" then "${badge()}"`);
  }
  {
    const body = server([pull(9205, { reviews: [{ model: "sonnet", state: "done", finished: nowS() - 3540 }] })]);
    sandbox.fetch = async () => reply(200, copy(body));
    S.reviewed = "hour";
    await load(); await settle();
    const before = !!row(9205);
    ahead += 120e3;
    await load(); await settle();
    if (!before || row(9205)) failures.push("Refresh: the Reviewed in the last hour filter kept a pull request that had aged out");
    S.reviewed = "all";
  }
  {
    const body = server([pull(9206)]);
    let posted = 0;
    sandbox.fetch = async (path, opt) => {
      if (opt && opt.method === "POST") { posted++; return reply(502, { error: "refused in this check" }); }
      return reply(200, copy(body));
    };
    await load(); await settle();
    await api.runOne(api.byKey.get(api.keyOf(body.prs[0])), "sonnet", "medium"); await settle();
    if (!posted) failures.push("Refresh: the test review was never sent");
    if (api.byKey.get(api.keyOf(body.prs[0])).reviews.length) failures.push("Refresh: a refused review left its optimistic queued row");
    sandbox.fetch = async (path, opt) => (opt && opt.method === "POST" ? reply(200, { queued: true, sha: "perf9206" }) : reply(200, copy(body)));
    await api.runOne(api.byKey.get(api.keyOf(body.prs[0])), "sonnet", "medium"); await settle();
    body.prs[0].listed_at += 300;
    await load(); await settle();
    if (api.byKey.get(api.keyOf(body.prs[0])).reviews.length) failures.push("Refresh: the optimistic queued row outlived the answer that does not have it");
  }
  {
    const body = server([pull(9207)]);
    Object.assign(body.settings, { default_effort: "low", auto_post: false, can_edit: true });
    const saved = copy(body.settings);
    sandbox.fetch = async (path, opt) => (opt && opt.method === "POST" ? reply(409, { settings: Object.assign(copy(saved), { default_effort: "high" }) }) : reply(200, copy(body)));
    await load(); await settle();
    ST.base = copy(saved); ST.draft = Object.assign(copy(saved), { auto_post: true }); ST.saving = false;
    await api.saveSettings(); await settle();
    if (S.settings.default_effort !== "high") failures.push("Refresh: the settings conflict answer was not applied");
    body.prs[0].listed_at += 300;
    await load(); await settle();
    if (S.settings.default_effort !== "low") failures.push("Refresh: settings written on the page were never replaced by the next server answer");
    ST.draft = null; ST.base = null;
  }
  {
    const body = server([pull(9211)]);
    Object.assign(body.settings, { default_effort: "low", auto_post: false, can_edit: true, repos: { server: [], added: [] } });
    const listing = async () => reply(200, copy(body));
    const posting = answer => async (path, opt) => (opt && opt.method === "POST" ? reply(200, answer) : listing());
    const again = async () => { sandbox.fetch = listing; await load(); await settle(); };
    await again();
    ST.base = copy(body.settings); ST.draft = Object.assign(copy(body.settings), { auto_post: true }); ST.saving = false;
    sandbox.fetch = posting(Object.assign(copy(body.settings), { default_effort: "high" }));
    await api.saveSettings(); await settle();
    const saved = S.settings.default_effort;
    await again();
    if (saved !== "high" || S.settings.default_effort !== "low") failures.push("Refresh: saved settings were never replaced by the next server answer");
    ST.draft = null; ST.base = null;
    sandbox.fetch = posting({ presets: [], settings_view: { default_effort: "high" } });
    await api.applyPreset({ id: "perf", title: "Perf preset" }); await settle();
    const applied = S.settings.default_effort;
    await again();
    if (applied !== "high" || S.settings.default_effort !== "low") failures.push("Refresh: an applied preset was never replaced by the next server answer");
    ST.draft = null; ST.base = null;
    const late = [], post = posting({ server: [], added: ["someone/perf"], changed: "someone/perf" });
    sandbox.fetch = (path, opt) => (String(path).includes("refresh=1") ? new Promise(done => late.push(done)) : post(path, opt));
    await api.changeRepos("add", "someone/perf"); await settle();
    const added = S.settings.repos.added.length;
    await again();
    if (added !== 1 || !late.length || S.settings.repos.added.length) failures.push("Refresh: a changed repository list was never replaced by the next server answer");
    late.forEach(done => done(reply(200, copy(body))));
    await settle();
  }
  {
    const body = server([pull(9212)]);
    body.rate_limit = { until: nowS() + 25 * 3600 };
    sandbox.fetch = async () => reply(200, copy(body));
    await load(); await settle();
    const before = text(api.noticesEl);
    ahead += 2 * 3600e3;
    await load(); await settle();
    if (!before.includes("quota") || text(api.noticesEl) === before) failures.push("Refresh: the rate limit reset time kept its old wording after it came within a day");
  }
  {
    const body = server([pull(9213)]);
    const listing = async () => reply(200, copy(body));
    for (const [what, json] of [["cut off in its body", async () => { throw new SyntaxError("cut off"); }], ["with no list", async () => ({})]]) {
      sandbox.fetch = listing; await load(); await settle();
      sandbox.fetch = async () => ({ ok: true, status: 200, json });
      await load(); await settle();
      if (!row(9213) || !S.loadError) failures.push(`Refresh: a state answer ${what} was taken as an empty list`);
    }
    sandbox.fetch = listing; await load(); await settle();
    if (!row(9213) || S.loadError) failures.push("Refresh: the list did not recover after an incomplete state answer");
  }
  {
    const pr = pull(9208, { reviews: [{ model: "sonnet", state: "done", finished: nowS() - 100 }] });
    api.byKey.set(api.keyOf(pr), pr);
    S.drawer = { key: api.keyOf(pr), model: "sonnet" };
    api.renderDrawerHead(pr, pr.reviews[0], null);
    const facts = api.D.facts.querySelectorAll("time[data-ms]");
    if (!facts.length || Number(facts[0].dataset.ms) !== pr.reviews[0].finished * 1000) failures.push("Drawer: the Finished age is not a time the page keeps current");
    S.drawer = null;
  }
  {
    const pr = pull(9209, { review: { state: "done" }, review_outcome: { open: 2, complete: true }, reviews: ["sonnet", "opus"].map(model => ({ model, state: "done", finished: nowS() - 100 })) });
    api.byKey.set(api.keyOf(pr), pr);
    let answer = "refused";
    sandbox.fetch = async path => {
      const model = new URL(path, "http://127.0.0.1").searchParams.get("model");
      if (model === "opus" && answer === "refused") return reply(500, { error: "perf boom" });
      if (model === "opus" && answer === "cut") return { ok: true, status: 200, json: async () => { throw new SyntaxError("cut off"); } };
      if (model === "opus" && answer === "none") return reply(404, { error: "no review yet" });
      return reply(200, { state: "done", model, text: "Perf summary " + model, findings: [{ id: "f-" + model, status: "resolved", severity: "low", path: model, title: "Perf finding " + model }] });
    };
    const D = api.D, alert = () => D.body.querySelectorAll('[role="alert"]').find(a => text(a).startsWith("Could not load")), retry = () => D.body.querySelectorAll("button").find(b => b.textContent === "Retry");
    const open = async () => { api.openDrawer(pr, null, "__all__"); await settle(); };
    await open();
    if (!alert() || !/opus/i.test(text(alert())) || !text(alert()).includes("perf boom") || !retry()) failures.push("All reviewers: a review that could not be loaded was dropped without a word or a Retry button");
    if (text(D.body).includes("Ready for merge checks")) failures.push("All reviewers: the verdict was worked out from only the reviews that loaded");
    if (!text(D.body).includes("Perf summary sonnet")) failures.push("All reviewers: one failed review hid the ones that loaded");
    answer = "";
    if (retry()) { retry().focus(); retry().click(); await settle(); }
    if (alert() || !text(D.body).includes("Perf summary opus") || doc.activeElement !== D.close) failures.push("All reviewers: Retry did not load the missing review and keep focus in the drawer");
    answer = "cut"; await open();
    if (!alert() || !retry()) failures.push("All reviewers: a review answer cut off in its body was dropped without a word");
    answer = "none"; await open();
    if (alert()) failures.push("All reviewers: a review the server does not have was shown as a failed load");
    const one = async () => { api.openDrawer(pr, null, "opus"); await settle(); };
    answer = "cut"; await one();
    if (!alert() || !text(alert()).includes("the answer was incomplete") || !retry() || text(D.body).includes("The review is empty")) failures.push("One reviewer: a review answer cut off in its body was shown as an empty review");
    answer = "";
    if (retry()) { retry().focus(); retry().click(); await settle(); }
    if (alert() || !text(D.body).includes("Perf summary opus")) failures.push("One reviewer: Retry did not load the review");
    answer = "none"; await one();
    if (alert()) failures.push("One reviewer: a review the server does not have was shown as a failed load");
    D.close.click(); await settle();
  }

  {
    const pr = pull(9301, { reviews: [{ model: "sonnet", state: "running", started: nowS() - 60 }] });
    const list = server([pr]);
    const progress = { state: "running", live: true, started: nowS() - 60, ver: 1, events: [], stats: {}, steps: [
      { name: "Read the diff", detail: "done reading", who: "", started: nowS() - 60, finished: nowS() - 50, state: "done" },
      { name: "Review the code", detail: "reading files", who: "sonnet", started: nowS() - 50, finished: null, state: "running", tokens: 100 }] };
    let cancels = 0;
    sandbox.fetch = async (path, opt) => {
      if (opt && opt.method === "POST") { cancels++; return reply(200, { cancelled: 0 }); }
      return reply(200, path.includes("/review/api/progress") ? Object.assign(copy(progress), { now: nowS() }) : copy(list));
    };
    await load(); await settle();
    sandbox.location.hash = `#run/${GT}/9301/sonnet`; await settle();
    const LV = api.LV, find = fid => LV.root.querySelector(`[data-fid="${fid}"]`), lines = () => LV.stages.querySelectorAll("tbody tr");
    const focusedOn = fid => LV.root.contains(doc.activeElement) && doc.activeElement.dataset.fid === fid;
    await api.pollLive();
    const back = find("back"), heading = LV.top.querySelector("h2"), done = lines()[0], running = lines()[1], segment = LV.stages.querySelector(".lvbar span");
    if (!back || !find("cancel") || !done || !running) failures.push("Live page: the running review did not show its header and stages");
    back.focus();
    ahead += 1500;
    await api.pollLive();
    if (find("back") !== back || LV.top.querySelector("h2") !== heading || !focusedOn("back")) failures.push("Live page: a poll with no change rebuilt the header and lost the focused Back button");
    if (lines()[0] !== done || lines()[1] !== running || LV.stages.querySelector(".lvbar span") !== segment) failures.push("Live page: a poll with no change rebuilt the stages");
    progress.steps[1].tokens = 4321; progress.steps[1].detail = "writing the review";
    await api.pollLive();
    if (lines()[0] !== done) failures.push("Live page: a change in the running stage rebuilt the finished one");
    if (!text(lines()[1]).includes("writing the review") || !text(lines()[1]).includes("4,321")) failures.push("Live page: the running stage went stale: " + text(lines()[1]));
    {
      const answering = sandbox.fetch, set = sandbox.setTimeout, waits = [];
      sandbox.setTimeout = (g, ms) => { if (g.name === "pollLive") waits.push(ms); return set(g, ms); };
      sandbox.fetch = async path => (String(path).includes("/review/api/progress") ? { ok: true, status: 200, json: async () => { throw new SyntaxError("cut off"); } } : answering(path));
      await api.pollLive();
      if (!find("cancel") || !LV.data || LV.data.state !== "running" || text(LV.top).includes("Finished") || !text(LV.root).includes("the answer was incomplete") || waits.at(-1) !== 5000)
        failures.push(`Live page: a progress answer cut off in its body was shown as the review, with the next read in ${waits.at(-1)} ms`);
      sandbox.fetch = answering; sandbox.setTimeout = set;
      await api.pollLive();
      if (text(LV.root).includes("the answer was incomplete")) failures.push("Live page: the incomplete answer warning stayed after a whole answer");
    }
    const width = LV.stages.querySelectorAll(".lvbar span")[1].style.flex;
    ahead += 600e3;
    await api.pollLive();
    if (LV.stages.querySelectorAll(".lvbar span")[1].style.flex === width) failures.push("Live page: the running stage's bar stopped growing");
    list.prs[0].title = "Perf check 9301 renamed";
    await load(); await settle(); await api.pollLive();
    if (!text(LV.top).includes("renamed")) failures.push("Live page: a new title did not reach the header");
    if (!focusedOn("back")) failures.push("Live page: a header redraw did not keep focus on Back");
    find("cancel").click(); await settle();
    if (!cancels || !find("cancel") || find("cancel").disabled) failures.push("Live page: Cancel stayed off after a cancel that stopped nothing");
    {
      const set = sandbox.setTimeout, clear = sandbox.clearTimeout, answering = sandbox.fetch, held = new Map();
      let made = 0;
      sandbox.setTimeout = (f, ms) => { if (!(ms >= 10000)) return set(f, ms); const id = "held" + ++made; held.set(id, f); return id; };
      sandbox.clearTimeout = id => { if (!held.delete(id)) clear(id); };
      sandbox.fetch = (path, opt) => (opt && opt.method === "POST" ? new Promise(() => {}) : answering(path, opt));
      const button = find("cancel");
      button.click();
      const waits = [...held.values()];
      const off = button.disabled;
      await settle(); waits.forEach(f => f());
      if (!off || button.disabled) failures.push("Live page: Cancel stayed off while its request never answered");
      held.clear(); button.disabled = false; sandbox.fetch = answering;
      button.click();
      const mine = [...held.keys()];
      await settle();
      if (mine.some(id => held.has(id))) failures.push("Live page: an answered cancel left its wait running");
      sandbox.setTimeout = set; sandbox.clearTimeout = clear;
    }
    find("cancel").focus();
    Object.assign(progress, { state: "done", live: false, finished: nowS() });
    Object.assign(progress.steps[1], { finished: nowS(), state: "done" });
    await api.pollLive();
    if (find("cancel") || !find("open") || !text(LV.top).includes("Finished")) failures.push("Live page: the header did not follow the finished review");
    if (!LV.root.contains(doc.activeElement) || doc.activeElement.id !== "lvTitle") failures.push("Live page: focus was lost when the Cancel button went away");
    if (lines()[1].classList.contains("run") || !/in order/.test(text(LV.stages))) failures.push("Live page: the stages still show the review as running");
    progress.steps.pop();
    await api.pollLive();
    if (lines().length !== 1 || LV.stages.querySelectorAll(".lvbar span").length !== 1) failures.push("Live page: a removed stage stayed on the page");
    sandbox.location.hash = ""; await settle();
  }

  {
    api.setDemo(true);
    S.settings = Object.assign(copy(demoSettings), { can_edit: true });
    sandbox.location.hash = "#settings/notes"; await settle();
    const notes = () => ST.root.querySelector("textarea");
    if (!notes()) failures.push("Settings: the reviewer notes box did not open");
    else {
      notes().scrollTop = 900;
      api.paintSettings();
      if (notes().scrollTop !== 900) failures.push("Settings: a repaint scrolled the notes box back to the top");
      notes().focus(); notes().setSelectionRange(100, 120, "backward"); notes().scrollTop = 700;
      api.paintSettings();
      const now = notes();
      if (doc.activeElement !== now || now.scrollTop !== 700 || now.selectionStart !== 100 || now.selectionEnd !== 120 || now.selectionDirection !== "backward")
        failures.push("Settings: a repaint lost the place in the focused notes box");
    }
    sandbox.location.hash = "#settings/repos"; await settle();
    const repo = () => ST.root.querySelector('[data-fid="repo-new"]');
    if (!repo()) failures.push("Settings: the repository input did not open");
    else {
      repo().focus(); repo().setSelectionRange(3, 7, "forward");
      api.paintSettings();
      if (doc.activeElement !== repo() || repo().selectionStart !== 3 || repo().selectionEnd !== 7) failures.push("Settings: a repaint moved the caret in the repository input");
    }
    api.closeSettings(true); sandbox.location.hash = ""; await settle();
    api.setDemo(false);
  }

  {
    const body = server([pull(9501), pull(9502)]);
    sandbox.fetch = async () => reply(200, copy(body));
    await load(); await settle();
    const q = doc.getElementById("q"), put = rows.replaceChildren;
    let renders = 0;
    rows.replaceChildren = (...kids) => { renders++; put.apply(rows, kids); };
    for (const value of ["9", "95", "9502"]) { q.value = value; q.dispatchEvent({ type: "input", target: q }); }
    if (renders || S.q !== "9502") failures.push(`Search: typing rebuilt the table ${renders} times before a pause`);
    await wait(250);
    if (renders !== 1 || rows.rows.length !== 1 || !row(9502)) failures.push(`Search: after a pause the table was built ${renders} times with ${rows.rows.length} rows`);
    rows.replaceChildren = put;
    q.value = ""; q.dispatchEvent({ type: "input", target: q }); await wait(250);
  }
  {
    const H = api.H, shown = () => text(doc.getElementById("histShown"));
    H.items = [1, 2].map(n => ({ repo: GT, number: 9500 + n, title: "Perf history " + n, type: "review", model: "sonnet", state: "done", at: nowS() }));
    H.q.value = ""; H.repo.value = H.type.value = H.model.value = "all"; H.replaced.checked = true;
    api.renderHistory();
    H.q.value = "9501"; H.q.dispatchEvent({ type: "input", target: H.q });
    if (shown() !== "2") failures.push("History search: typing rebuilt the list before a pause");
    await wait(250);
    if (shown() !== "1") failures.push("History search: the list did not follow the search after a pause: " + shown());
    H.q.value = ""; H.repo.value = "someone/else"; H.repo.dispatchEvent({ type: "change", target: H.repo });
    if (shown() !== "0") failures.push("History search: choosing a repository no longer filters at once");
    H.repo.value = "all"; H.items = null; api.renderHistory();
  }

  {
    const entry = n => ({ id: "perf" + n, at: nowS() - n, source: "server", what: "Perf log " + n, message: "x", repo: GT, number: null, status: "open", trace: "Traceback " + n });
    const asked = [];
    sandbox.fetch = async path => {
      asked.push(String(path));
      return reply(200, String(path).includes("/review/api/logs") ? { entries: [entry(1), entry(2)], more: true, counts: {}, total: 2, status_counts: { open: 2, resolved: 0, all: 2 } } : copy(server([])));
    };
    sandbox.location.hash = "#logs"; await settle();
    const LG = api.LG, traces = () => LG.root.querySelectorAll("details"), logs = () => asked.filter(p => p.includes("/review/api/logs"));
    if (traces().length !== 2) failures.push("Logs: the test entries were not listed");
    else {
      if (!logs()[0].includes("limit=50")) failures.push("Logs: the first page did not ask for 50 entries: " + logs()[0]);
      traces()[1].open = true;
      api.paintLogs();
      if (!traces()[1].open || traces()[0].open) failures.push("Logs: a repaint closed an open stack trace");
      traces()[1].open = false;
      api.paintLogs();
      if (traces()[1].open) failures.push("Logs: a repaint reopened a closed stack trace");
      const input = LG.root.querySelector('[data-fid="lgq"]'), put = LG.root.replaceChildren, before = logs().length;
      let renders = 0;
      LG.root.replaceChildren = (...kids) => { renders++; put.apply(LG.root, kids); };
      for (const value of ["P", "Pe", "Per"]) { input.value = value; input.dispatchEvent({ type: "input", target: input }); }
      if (renders || logs().length !== before) failures.push(`Logs search: typing rebuilt the page ${renders} times before a pause`);
      await wait(400);
      if (logs().length !== before + 1 || !logs().at(-1).includes("q=Per") || !renders) failures.push("Logs search: the log was not read once after a pause");
      LG.root.replaceChildren = put;
      const search = LG.root.querySelector('[data-fid="lgq"]');
      search.value = ""; search.dispatchEvent({ type: "input", target: search }); await wait(400);
    }
    sandbox.location.hash = ""; await settle();
  }

  {
    const GR = api.GR, saved = { nodes: GR.nodes, byId: GR.byId, svg: GR.svg, laidFor: GR.laidFor };
    let width = 900, worked = 0;
    const node = (id, type, hub, label) => ({ id, type, hub, label, sub: "", key: "kinds", nb: new Set() });
    GR.nodes = [node("center", "center", undefined, "Perf"), node("hub:perf", "hub", undefined, "Kinds"), node("perf1", "kind", "hub:perf", "one"), node("perf2", "kind", "hub:perf", "two")];
    GR.byId = new Map(GR.nodes.map(n => [n.id, n]));
    GR.svg = { getBoundingClientRect: () => ({ width, height: 600 }) };
    const restore = api.watchCluster(() => { worked++; });
    const places = () => JSON.stringify(GR.nodes.map(n => [n.x, n.y, n.ang]));
    api.grLayout();
    const wide = places(), first = worked;
    width = 500; api.grLayout();
    const second = worked;
    width = 900; api.grLayout();
    if (!first || second === first) failures.push("Map: the test layouts did no work");
    if (worked !== second) failures.push("Map: going back to an earlier size worked the layout out again");
    if (places() !== wide) failures.push("Map: a remembered layout did not put the dots back");
    for (let i = 0; i < 30; i++) { width = 1000 + i; api.grLayout(); }
    const full = worked;
    width = 900; api.grLayout();
    if (worked === full) failures.push("Map: remembered layouts are never let go");
    restore();
    Object.assign(GR, saved);
  }

  {
    let reads = 0, draws = 0;
    sandbox.fetch = async () => { reads++; return reply(200, { repo: GT, number: 1, sha: "perf", nodes: [{ id: "folder:src", kind: "folder", path: "src", name: "src", symbols: 2, internal: 1 }], links: [] }); };
    const host = doc.getElementById("perfGraphHost"), panel = api.codeGraphBox({ repo: GT, sha: "perf" });
    host.append(panel);
    const show = async open => { panel.open = open; panel.dispatchEvent({ type: "toggle" }); await settle(); };
    const resize = async () => { for (let i = 0; i < 10; i++) winListeners.resize.forEach(f => f({ type: "resize" })); const early = draws; await wait(250); return early; };
    await show(true);
    const map = panel.querySelector(".rg-body");
    if (!map || !map._rgInstance) failures.push("Code graph: the test graph did not open");
    else {
      const realDraw = map._rgInstance.draw;
      map._rgInstance.draw = () => { draws++; return realDraw(); };
      const early = await resize();
      if (early || draws !== 1) failures.push(`Code graph: ten resize events drew the graph ${early} times at once and ${draws} times in all`);
      await show(false);
      draws = 0; await resize();
      if (draws) failures.push("Code graph: a closed panel was still redrawn on resize");
      await show(true);
      if (draws !== 1 || reads !== 1) failures.push(`Code graph: reopening drew ${draws} times and read the server ${reads} times`);
    }
    panel.remove();
  }

  const realSet = sandbox.setTimeout, realClear = sandbox.clearTimeout, idle = sandbox.__scheduleLoad;
  const waiting = new Map();
  let timers = 0;
  const hold = kind => { const id = kind + ++timers; waiting.set(id, kind); return id; };
  const pollers = () => ["state", "live"].map(kind => [...waiting.values()].filter(x => x === kind).length).join("/");
  sandbox.setTimeout = (f, ms) => (f.name === "pollLive" ? hold("live") : realSet(f, ms));
  sandbox.clearTimeout = id => { if (!waiting.delete(id)) realClear(id); };
  sandbox.__scheduleLoad = () => hold("state");
  {
    const list = server([pull(9601, { reviews: [{ model: "sonnet", state: "running", started: nowS() - 60 }] })]);
    const asked = { state: 0, progress: 0 };
    let down = false;
    sandbox.fetch = async path => {
      const live = String(path).includes("/review/api/progress");
      asked[live ? "progress" : "state"]++;
      if (down) throw new Error("offline");
      return reply(200, live ? { state: "running", live: true, started: nowS() - 60, ver: 1, events: [], steps: [], now: nowS() } : copy(list));
    };
    const see = async hidden => { doc.hidden = hidden; (doc.listeners.visibilitychange || []).forEach(f => f({ type: "visibilitychange" })); await settle(); };
    await load(); await settle();
    sandbox.location.hash = `#run/${GT}/9601/sonnet`; await settle();
    if (pollers() !== "1/1") failures.push("Hidden tab: the visible page does not have one poll waiting for each poller: " + pollers());
    const before = JSON.stringify(asked);
    await see(true);
    if (pollers() !== "0/0" || JSON.stringify(asked) !== before) failures.push("Hidden tab: hiding the page left polls waiting: " + pollers());
    await load(); await api.pollLive(); await settle();
    down = true; await load(); await api.pollLive(); await settle(); down = false;
    api.LV.key = GT + "#1"; await api.pollLive();
    api.S.loaded = false; await api.pollLive(); api.S.loaded = true;
    api.LV.key = GT + "#9601";
    if (pollers() !== "0/0") failures.push("Hidden tab: an answer that arrived while hidden scheduled another poll: " + pollers());
    const quiet = Object.assign({}, asked);
    await see(false);
    if (asked.state <= quiet.state || asked.progress <= quiet.progress) failures.push("Hidden tab: showing the page did not poll at once");
    if (pollers() !== "1/1") failures.push("Hidden tab: after showing the page the pollers waiting are " + pollers());
    const answering = sandbox.fetch, gate = [];
    await see(true);
    sandbox.fetch = path => new Promise(done => gate.push(() => done(answering(path))));
    await see(false); await see(true); await see(false);
    const flying = gate.length;
    gate.forEach(release => release()); await settle();
    sandbox.fetch = answering;
    if (flying !== 4 || pollers() !== "1/1") failures.push(`Hidden tab: showing the page again with ${flying} reads in flight left these polls waiting: ${pollers()}`);
    sandbox.location.hash = ""; await settle();
  }
  {
    const realSignal = sandbox.AbortSignal, limits = [], sent = [];
    sandbox.AbortSignal = { timeout: ms => { const c = new AbortController(); limits.push({ ms, end: () => c.abort(new Error("signal timed out")) }); return c.signal; } };
    const list = server([pull(9701, { reviews: [{ model: "sonnet", state: "running", started: nowS() - 60 }] })]);
    let hang = "";
    sandbox.fetch = (path, opt = {}) => {
      sent.push(opt);
      const never = () => new Promise((_, no) => { if (opt.signal) opt.signal.addEventListener("abort", () => no(opt.signal.reason)); });
      if (hang === "answer") return never();
      if (hang === "body") return Promise.resolve({ ok: true, status: 200, json: never });
      return Promise.resolve(reply(200, String(path).includes("/review/api/progress") ? { state: "running", live: true, started: nowS() - 60, ver: 1, events: [], steps: [], now: nowS() } : copy(list)));
    };
    const expire = async job => {
      await settle();
      if (limits.some(l => l.ms < 60000)) failures.push("Timeout: a read is cut off in under a minute");
      limits.splice(0).forEach(l => l.end());
      return Promise.race([job.then(() => true), wait(50).then(() => false)]);
    };
    api.S.fetchedAt = 0;
    await load(); await settle();
    if (!sent.length || sent[0].signal) failures.push("Timeout: the first listing was given a time limit");
    sent.length = 0; await api.postJson("/review/api/cancel", {});
    if (sent[0].signal) failures.push("Timeout: a POST was given a time limit");
    hang = "answer"; waiting.clear();
    if (!await expire(load()) || pollers() !== "1/0" || !row(9701)) failures.push("Timeout: a state request that never answers did not give way to the next poll");
    hang = "body"; waiting.clear();
    if (!await expire(load()) || pollers() !== "1/0" || !row(9701)) failures.push("Timeout: a state answer cut off in its body emptied the list or stopped the polls");
    hang = ""; await load();
    sandbox.location.hash = `#run/${GT}/9701/sonnet`; await settle();
    hang = "answer"; limits.length = 0; waiting.clear();
    if (!await expire(api.pollLive()) || pollers() !== "0/1") failures.push("Timeout: a progress request that never answers did not give way to the next poll");
    hang = "body"; waiting.clear();
    if (!await expire(api.pollLive()) || pollers() !== "0/1" || !api.LV.data || api.LV.data.state !== "running") failures.push("Timeout: a progress answer cut off in its body replaced the review on screen");
    let refused = false;
    if (!await expire(api.call("/review/api/logs").catch(() => { refused = true; })) || !refused) failures.push("Timeout: a read cut off by its time limit was answered as an empty body");
    hang = ""; sandbox.location.hash = ""; await settle();
    await load(); await settle();
    sandbox.AbortSignal = realSignal;
  }
  sandbox.setTimeout = realSet; sandbox.clearTimeout = realClear; sandbox.__scheduleLoad = idle;

  ahead = 0; sandbox.Date = RealDate; sandbox.fetch = realFetch;
  api.setDemo(true);
};
