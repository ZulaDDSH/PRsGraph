/* Goals (#goals): Master-Detail workspace — clean scannable Goals Index + dedicated full-page Goal Workspace (Milestones | Target Projection | Live CodeGraph). */
const GL = {
  root: $("#goals"), btn: $("#goalsBtn"), data: null, error: "", tab: "active", view: "list",
  addOpen: false, status: "all", sort: "manual", owner: "", q: "", docsLoaded: false,
  selectedId: "", detailTab: "milestones", filesOpen: false,
  codeScope: new Map(), codeCache: new Map(), codeLoading: new Set(), codeViewers: new Map(),
  drafts: new Map(), descDrafts: new Map(), ticks: new Map(), prevHist: false, seq: 0, queue: Promise.resolve(),
};
const GL_PRIO_RANK = { p0: 0, p1: 1, p2: 2, "": 3 };
const GL_PRIO_LABEL = { p0: "P0", p1: "P1", p2: "P2" };
const GL_CHILDREN = ["segments", "milestones"];
const demoStep = (id, title, done) => ({ id, title, done });
const demoGoals = [
  { id: "g1", title: "Ship version 1.0", segments: [
    { id: "s1", title: "Design", milestones: [demoStep("m1", "Agree the scope", true), demoStep("m2", "Sketch the screens", true)] },
    { id: "s2", title: "Build", milestones: [demoStep("m3", "Server API", true), demoStep("m4", "Dashboard page", false), demoStep("m5", "Import old data", false)] },
    { id: "s3", title: "Release", milestones: [demoStep("m6", "Invite testers", false), demoStep("m7", "Write the notes", false)] }] },
  { id: "g2", title: "Faster reviews", segments: [{ id: "s4", title: "Measure", milestones: [demoStep("m8", "Record how long a review takes", false)] }] },
];
let demoGoalId = 0;
const demoGoalList = () => ({ goals: JSON.parse(JSON.stringify(demoGoals)) });

function demoGoalChange({ action, goal, segment, milestone, title, description, owner, priority, links, code_scope, blueprint, direction, depends_on, done }) {
  const ids = [goal, segment, milestone].filter(Boolean);
  let list = demoGoals, node = null;
  ids.forEach((id, level) => { if (level) list = node[GL_CHILDREN[level - 1]]; node = list.find(x => x.id === id); });
  const now = Math.floor(Date.now() / 1000);
  if (action === "add") {
    const item = Object.assign({ id: "demo" + ++demoGoalId, title }, [{ segments: [], updated_at: now }, { milestones: [] }, { done: false }][ids.length]);
    const who = s(owner).trim().replace(/^@+/, "").trim();
    if (!ids.length && who) item.owner = who;
    if (!ids.length && priority) item.priority = priority;
    (node ? node[GL_CHILDREN[ids.length - 1]] : demoGoals).push(item);
  } else if (action === "rename") node.title = title;
  else if (action === "delete") {
    list.splice(list.indexOf(node), 1);
    if (ids.length === 1) for (const g of demoGoals) if (Array.isArray(g.depends_on)) g.depends_on = g.depends_on.filter(x => x !== goal);
  } else if (action === "archive") { node.archived = true; node.archived_at = now; }
  else if (action === "unarchive") { node.archived = false; delete node.archived_at; }
  else if (action === "describe") { const t = s(description).trim(); if (t) node.description = t; else delete node.description; node.updated_at = now; }
  else if (action === "assign") { const who = s(owner).trim().replace(/^@+/, "").trim(); if (who) node.owner = who; else delete node.owner; node.updated_at = now; }
  else if (action === "priority") { if (priority) node.priority = priority; else delete node.priority; node.updated_at = now; }
  else if (action === "link") { if (Array.isArray(links) && links.length) node.links = links; else delete node.links; node.updated_at = now; }
  else if (action === "code_scope") { if (code_scope) node.code_scope = code_scope; else delete node.code_scope; node.updated_at = now; }
  else if (action === "blueprint") { if (blueprint) node.blueprint = blueprint; else delete node.blueprint; node.updated_at = now; }
  else if (action === "move") {
    const idx = demoGoals.indexOf(node);
    const swap = direction === "up" ? idx - 1 : idx + 1;
    if (swap >= 0 && swap < demoGoals.length) [demoGoals[idx], demoGoals[swap]] = [demoGoals[swap], demoGoals[idx]];
  } else if (action === "depend") { if (Array.isArray(depends_on) && depends_on.length) node.depends_on = [...depends_on]; else delete node.depends_on; node.updated_at = now; }
  else node.done = done;
  return demoGoalList();
}

async function apiGoals() { return DEMO ? { ok: true, status: 200, body: demoGoalList() } : call("/review/api/goals"); }
async function apiGoalChange(payload) { return DEMO ? demoGoalChange(payload) : postJson("/review/api/goals", payload, AbortSignal.timeout(30000)); }

async function loadGoals() {
  const seq = ++GL.seq;
  GL.loading = true;
  try {
    const r = await apiGoals();
    if (seq !== GL.seq) return;
    if (!r.ok || !Array.isArray(r.body.goals)) throw new Error(r.status === 404 ? "this server has no Goals page yet, update it" : s(r.body.error) || "HTTP " + r.status);
    GL.data = r.body.goals; GL.error = "";
    if (!DEMO) {
      call("/review/api/goals/links").then(lr => {
        if (lr.ok && lr.body) { GL.linksData = lr.body; if (!GL.root.hidden) paintGoals(); }
      }).catch(() => {});
    }
  } catch (e) {
    if (seq !== GL.seq) return;
    GL.error = "Could not load the goals: " + plain(e.message).replace(/\.$/, "") + ".";
  } finally {
    if (seq === GL.seq) GL.loading = false;
  }
  paintGoals();
}

function changeGoals(payload, restore) {
  const tick = payload.action === "check" ? payload.milestone : "";
  if (tick) GL.ticks.set(tick, payload);
  const settled = () => { if (GL.ticks.get(tick) === payload) GL.ticks.delete(tick); };
  GL.queue = GL.queue.then(async () => {
    try {
      const body = await apiGoalChange(payload);
      if (!Array.isArray(body.goals)) throw new Error("the server's answer was incomplete");
      settled();
      GL.seq++; GL.data = body.goals; GL.error = "";
      if (payload.action === "add" && !payload.goal) {
        GL.addOpen = false;
        GL.selectedId = body.goals[body.goals.length - 1].id;
        GL.detailTab = "milestones";
        syncGoalHash(GL.selectedId, GL.detailTab);
      }
      if (payload.action === "delete" && !payload.segment && payload.goal === GL.selectedId) { GL.selectedId = ""; syncGoalHash(""); }
      if (payload.action === "archive" || payload.action === "unarchive") {
        if (payload.goal === GL.selectedId) { GL.selectedId = ""; syncGoalHash(""); }
      }
      if (payload.action === "describe") { GL.descDrafts.delete(payload.goal); toast("Description saved.", "ok"); }
      paintGoals();
    } catch (e) {
      settled();
      const why = e.name === "TimeoutError" ? "the server did not answer in time" : plain(e.message).replace(/\.$/, "");
      toast("Could not save: " + why + ".", "bad");
      if (restore) restore();
      paintGoals();
      loadGoals();
    }
  });
  return GL.queue;
}

function goalOwner(goal) {
  const explicit = s(goal?.owner).trim().replace(/^@+/, "").trim();
  if (explicit) return explicit;
  const m = /\[owner:\s*@?([^\]]+)\]/i.exec(s(goal?.title));
  return m ? m[1].trim().replace(/^@+/, "").trim() : "";
}
function goalCleanTitle(goal) {
  const owner = goalOwner(goal);
  return (owner ? s(goal.title).replace(/\s*\[owner:\s*@?[^\]]+\]\s*/gi, " ").trim() : s(goal.title)) || s(goal.title);
}
function knownGoalDevs(extra) {
  const seen = new Map();
  const add = raw => {
    const clean = s(raw).trim().replace(/^@+/, "").trim();
    if (!clean || /\[bot\]$/i.test(clean) || clean.includes("/") || clean.startsWith("agent:")) return;
    const k = clean.toLowerCase();
    if (!seen.has(k)) seen.set(k, clean);
  };
  add(extra);
  for (const g of (GL.data || [])) add(goalOwner(g));
  for (const p of (S.prs || [])) { add(p.author); add(p.pushed_by); }
  if (typeof CH !== "undefined") {
    add(CH.me);
    for (const a of (CH.agents || [])) if (!a.is_bot && a.kind !== "agent") add(a.id);
  }
  return [...seen.values()].sort((a, b) => a.toLowerCase().localeCompare(b.toLowerCase()));
}
function goalOwnerSelect(current, label, fid, onPick, cls) {
  const cur = s(current).trim().replace(/^@+/, "").trim();
  const devs = knownGoalDevs(cur);
  const sel = el("select", { class: cls || "gl-owner-sel", "aria-label": label, dataset: { fid },
    on: { change: e => {
      const val = e.target.value;
      if (val === "__other__") {
        const entered = prompt("Enter dev handle:", cur);
        if (entered === null) { e.target.value = cur; return; }
        onPick(s(entered).trim().replace(/^@+/, "").trim());
        return;
      }
      onPick(val);
    } } },
    el("option", { value: "", text: "Unassigned" }),
    ...devs.map(d => el("option", { value: d, text: "@" + d })),
    el("option", { value: "__other__", text: "+ Other dev…" }));
  sel.value = cur;
  return sel;
}
function goalMatchesQuery(goal, q) {
  if (!q) return true;
  if (s(goal.title).toLowerCase().includes(q) || goalOwner(goal).toLowerCase().includes(q) || s(goal.description).toLowerCase().includes(q)) return true;
  return (goal.segments || []).some(seg => s(seg.title).toLowerCase().includes(q) || (seg.milestones || []).some(m => s(m.title).toLowerCase().includes(q)));
}
function goalIsComplete(goal) {
  if (!goal) return false;
  if (goal.archived) return true;
  const ms = (goal.segments || []).flatMap(x => x.milestones || []);
  return ms.length > 0 && ms.every(m => m.done);
}
function goalDepsOf(goal, byId) {
  return (Array.isArray(goal?.depends_on) ? goal.depends_on : []).filter(id => byId.has(id) && id !== goal.id);
}
function goalStages(goals, byId) {
  const visSet = new Set(goals.map(g => g.id));
  const memo = new Map();
  const depthOf = (id, trail) => {
    if (memo.has(id)) return memo.get(id);
    if (trail.has(id)) return 0;
    const deps = goalDepsOf(byId.get(id), byId).filter(d => visSet.has(d));
    if (!deps.length) { memo.set(id, 0); return 0; }
    trail.add(id);
    const d = 1 + Math.max(...deps.map(pid => depthOf(pid, trail)));
    trail.delete(id);
    memo.set(id, d);
    return d;
  };
  const stages = [];
  for (const g of goals) {
    const st = depthOf(g.id, new Set());
    while (stages.length <= st) stages.push([]);
    stages[st].push(g);
  }
  return stages;
}
function goalShareHash(id, tab) {
  if (!id) return GL.tab === "archived" ? "#goals/archived" : "#goals";
  return "#goals/" + encodeURIComponent(id) + (tab && tab !== "milestones" ? "/" + tab : "");
}
function syncGoalHash(id, tab) {
  if (GL.root.hidden) return;
  const target = goalShareHash(id, tab);
  if (location.hash !== target) history.replaceState(null, "", target);
}
function openGoalDetail(id, tab) {
  const g = (GL.data || []).find(x => x.id === id);
  if (!g) return;
  GL.selectedId = id;
  GL.pendingId = "";
  if (tab) GL.detailTab = tab;
  else if (!["milestones", "projection", "graph"].includes(GL.detailTab)) GL.detailTab = "milestones";
  GL.filesOpen = false;
  syncGoalHash(id, GL.detailTab);
  paintGoals();
  GL.root.scrollTop = 0;
}
function goalStatusKey(goal, byId) {
  if (goalIsComplete(goal)) return "done";
  const deps = goalDepsOf(goal, byId);
  const pending = deps.filter(id => !goalIsComplete(byId.get(id)));
  if (pending.length) return "waiting";
  if (deps.length) return "ready";
  return "active";
}
function goalIsStale(goal) {
  if (!goal || goal.archived || goalIsComplete(goal) || !goal.updated_at) return false;
  return (Date.now() / 1000 - Number(goal.updated_at)) > 7 * 86400;
}
function goalOpenLink(lnk) {
  if (!lnk) return;
  if (lnk.kind === "doc") { go("#doc/" + encodeURIComponent(lnk.id)); return; }
  if (lnk.kind === "pr") {
    const m = /^([^#]+)#(\d+)$/.exec(lnk.id);
    if (m) {
      const prObj = (S.prs || []).find(p => p.repo === m[1] && String(p.number) === m[2]);
      window.open((prObj && prObj.url) || `https://github.com/${m[1]}/pull/${m[2]}`, "_blank", "noopener");
      return;
    }
  }
  if (/^https?:\/\//i.test(lnk.id)) window.open(lnk.id, "_blank", "noopener");
}
function goalLinkPicker(goal, existing) {
  const seen = new Set(existing.map(x => `${x.kind}:${x.id}`));
  const docOpts = (typeof CH !== "undefined" && Array.isArray(CH.docs) ? CH.docs : [])
    .filter(d => !d.archived && !seen.has(`doc:${d.id}`)).slice(0, 40)
    .map(d => el("option", { value: `doc|${d.id}|${d.name}`, text: "Doc: " + (d.name.length > 44 ? d.name.slice(0, 43) + "…" : d.name) }));
  const prOpts = (Array.isArray(S.prs) ? S.prs : [])
    .filter(p => !seen.has(`pr:${p.repo}#${p.number}`)).slice(0, 30)
    .map(p => el("option", { value: `pr|${p.repo}#${p.number}|${p.repo.split("/").pop()} #${p.number}`, text: `PR: ${p.repo.split("/").pop()} #${p.number} — ${s(p.title).slice(0, 34)}` }));
  return el("select", { class: "gl-dep-sel", "aria-label": "Attach a doc or PR to " + goal.title, dataset: { fid: "LinkAdd-" + goal.id },
    on: { change: e => {
      const val = e.target.value; e.target.value = "";
      if (!val) return;
      if (val === "__url__") {
        const url = s(prompt("Paste URL (https://...):")).trim();
        if (!/^https?:\/\//i.test(url)) return;
        const lbl = s(prompt("Short label:", url.replace(/^https?:\/\//i, "").slice(0, 40))).trim() || url;
        changeGoals({ action: "link", goal: goal.id, links: [...existing, { kind: "url", id: url, label: lbl }] });
        return;
      }
      const [kind, id, ...rest] = val.split("|");
      changeGoals({ action: "link", goal: goal.id, links: [...existing, { kind, id, label: rest.join("|") || id }] });
    } } },
    el("option", { value: "", text: "+ Link doc / PR…" }),
    docOpts.length ? el("optgroup", { label: "Docs Vault" }, ...docOpts) : null,
    prOpts.length ? el("optgroup", { label: "Open PRs" }, ...prOpts) : null,
    el("option", { value: "__url__", text: "+ Custom URL…" }));
}
function goalPrioSelect(current, label, fid, onPick, cls) {
  const cur = s(current).toLowerCase();
  const sel = el("select", { class: (cls || "gl-prio-sel") + (cur ? " is-" + cur : ""), "aria-label": label, dataset: { fid },
    on: { change: e => onPick(e.target.value) } },
    el("option", { value: "", text: "Priority" }),
    el("option", { value: "p0", text: "P0 · Urgent" }),
    el("option", { value: "p1", text: "P1 · High" }),
    el("option", { value: "p2", text: "P2 · Normal" }));
  sel.value = cur;
  return sel;
}
function goalProgress(milestones) {
  const total = milestones.length, done = milestones.filter(m => m.done).length;
  const percent = total ? Math.floor(100 * done / total) : 0;
  return { total, done, percent, text: total ? `${done} of ${total} milestone${total === 1 ? "" : "s"} · ${percent}%` : "No milestones yet" };
}
function goalProgressBar(goal) {
  const parts = goal.segments.length ? goal.segments : [{ title: "No segments yet", milestones: [] }];
  return el("div", { class: "gl-pill", "aria-hidden": "true" },
    ...parts.map(part => {
      const p = goalProgress(part.milestones);
      return el("span", { class: "gl-seg", title: part.title + ": " + p.text, style: "flex-grow:" + Math.max(1, p.total) },
        el("span", { class: "gl-fill", style: "width:" + p.percent + "%" }));
    }));
}
function goalTools(ids, noun, name) {
  const button = (verb, run) => el("button", { class: "linkbtn", type: "button", "aria-label": verb + " " + noun + " " + name,
    dataset: { fid: verb + "-" + Object.values(ids).join("-") }, on: { click: run } }, noun === "goal" ? verb + " goal" : verb);
  return el("span", { class: "gl-tools" },
    button("Rename", () => {
      const title = s(prompt("New name for this " + noun, name)).trim();
      if (title && title !== name) changeGoals({ action: "rename", ...ids, title });
    }),
    button("Delete", () => {
      if (confirm(`Delete the ${noun} "${name}"` + (noun === "milestone" ? "?" : " and everything in it?"))) changeGoals({ action: "delete", ...ids });
    }));
}
function goalAdd(ids, noun, under) {
  const key = [noun, ...Object.values(ids)].join("-");
  const isGoal = noun === "goal";
  const ownerKey = "owner-" + key, prioKey = "prio-" + key;
  const defaultOwner = isGoal && GL.owner && GL.owner !== "__unassigned__" ? GL.owner : "";
  const currentOwner = isGoal ? (GL.drafts.has(ownerKey) ? GL.drafts.get(ownerKey) : defaultOwner) : "";
  const currentPrio = isGoal ? (GL.drafts.get(prioKey) || "") : "";
  const submit = () => {
    const title = input.value.trim();
    if (!title) return input.focus();
    const payload = { action: "add", ...ids, title };
    const who = ownerSelect ? s(ownerSelect.value).trim().replace(/^@+/, "").trim() : "";
    if (isGoal && who && who !== "__other__") payload.owner = who;
    if (isGoal && prioSelect && prioSelect.value) payload.priority = prioSelect.value;
    GL.drafts.delete(key); input.value = "";
    if (ownerSelect) { GL.drafts.delete(ownerKey); ownerSelect.value = defaultOwner; }
    if (prioSelect) { GL.drafts.delete(prioKey); prioSelect.value = ""; }
    changeGoals(payload, () => { if (!GL.drafts.get(key)) GL.drafts.set(key, title); });
  };
  const input = el("input", { type: "text", maxLength: 200, autocomplete: "off", placeholder: "New " + noun + "…",
    "aria-label": "New " + noun + (under ? " in " + under : ""), value: GL.drafts.get(key) || "", dataset: { fid: "add-" + key },
    on: { input: e => GL.drafts.set(key, e.target.value), keydown: e => { if (e.key === "Enter" && !e.isComposing) { e.preventDefault(); submit(); } } } });
  const ownerSelect = isGoal ? goalOwnerSelect(currentOwner, "Dev owner for new goal", "add-" + ownerKey, val => { GL.drafts.set(ownerKey, val); paintGoals(); }, "gl-owner-sel gl-owner-in") : null;
  const prioSelect = isGoal ? goalPrioSelect(currentPrio, "Priority for new goal", "add-" + prioKey, val => { GL.drafts.set(prioKey, val); paintGoals(); }, "gl-prio-sel gl-prio-in") : null;
  return el("div", { class: "gl-add" }, input, ownerSelect, prioSelect, el("button", { class: "btn sm primary", type: "button", dataset: { fid: "addbtn-" + key }, on: { click: submit } }, "Add " + noun));
}
function goalSegment(goal, segment) {
  const ids = { goal: goal.id, segment: segment.id };
  const p = goalProgress(segment.milestones);
  return el("section", { class: "gl-seg-card", "aria-label": segment.title },
    el("div", { class: "gl-segtop" },
      el("h4", { text: segment.title }),
      el("span", { class: "gl-count", text: `${p.done}/${p.total} · ${p.percent}%` }),
      goalTools(ids, "segment", segment.title)),
    el("ul", { class: "gl-list" }, ...segment.milestones.map(m => el("li", null,
      el("label", null,
        el("input", { type: "checkbox", checked: !!(GL.ticks.get(m.id) || m).done, dataset: { fid: "check-" + m.id },
          on: { change: e => changeGoals({ action: "check", ...ids, milestone: m.id, done: e.target.checked }) } }),
        el("span", { text: m.title })),
      goalTools({ ...ids, milestone: m.id }, "milestone", m.title)))),
    goalAdd(ids, "milestone", segment.title));
}
function loadGoalCode(goalId, graphId = "") {
  if (DEMO) return;
  GL.codeLoading.add(goalId);
  const qs = new URLSearchParams({ goal: goalId });
  if (graphId) qs.set("graph", graphId);
  call("/review/api/goals/code?" + qs.toString()).then(r => {
    GL.codeLoading.delete(goalId);
    if (r.ok && r.body) {
      GL.codeCache.set(goalId, r.body);
      GL.codeViewers.delete(goalId);
    } else {
      GL.codeCache.set(goalId, { available: false, reason: s(r.body?.error) || "Could not load code impact" });
    }
    if (!GL.root.hidden) paintGoals();
  }).catch(e => {
    GL.codeLoading.delete(goalId);
    GL.codeCache.set(goalId, { available: false, reason: plain(e.message) });
    if (!GL.root.hidden) paintGoals();
  });
}

/* ---------- Screen 1: Clean Minimal Index Card ---------- */
function goalIndexCard(goal, byId) {
  const all = goalProgress(goal.segments.flatMap(x => x.milestones));
  const owner = goalOwner(goal), prio = s(goal.priority).toLowerCase(), archived = !!goal.archived;
  const deps = goalDepsOf(goal, byId);
  const pendingDeps = deps.filter(id => !goalIsComplete(byId.get(id)));
  const complete = goalIsComplete(goal), stale = goalIsStale(goal);
  const linksCount = Array.isArray(goal.links) ? goal.links.length : 0;
  const hasScope = Boolean(goal.code_scope && Array.isArray(goal.code_scope.paths) && goal.code_scope.paths.length);
  const hasBp = Boolean(goal.blueprint);

  const prioPill = prio ? el("span", { class: "gl-prio-pill is-" + prio, text: GL_PRIO_LABEL[prio] || prio.toUpperCase() }) : null;
  const stateBadge = complete
    ? el("span", { class: "gl-cstate is-done", text: "Complete" })
    : pendingDeps.length
      ? el("span", { class: "gl-cstate is-wait", text: `Waiting on ${pendingDeps.length}` })
      : deps.length
        ? el("span", { class: "gl-cstate is-ready", text: "Ready next" })
        : null;
  const staleBadge = stale ? el("span", { class: "gl-cstate is-stale", text: "Stale" }) : null;

  const metaParts = [];
  if (owner) metaParts.push("@" + owner);
  if (deps.length) metaParts.push(`${deps.length} dep${deps.length === 1 ? "" : "s"}`);
  if (linksCount) metaParts.push(`${linksCount} link${linksCount === 1 ? "" : "s"}`);
  if (hasBp) metaParts.push("Blueprint");
  else if (hasScope) metaParts.push("Code scoped");
  if (goal.updated_at) metaParts.push(rel(toMs(goal.updated_at)));

  return el("button", {
    class: "gl-card" + (archived ? " is-archived" : "") + (pendingDeps.length ? " is-waiting" : "") + (complete ? " is-done" : ""),
    type: "button",
    dataset: { goalId: goal.id, fid: "card-" + goal.id },
    on: { click: () => openGoalDetail(goal.id, "milestones") },
  },
    el("div", { class: "gl-card-top" },
      el("div", { class: "gl-card-title-row" }, prioPill, el("span", { class: "gl-card-title", text: goalCleanTitle(goal) })),
      el("div", { class: "gl-card-badges" }, stateBadge, staleBadge, el("span", { class: "gl-card-pct", text: `${all.percent}%` }))),
    goalProgressBar(goal),
    el("div", { class: "gl-card-foot" },
      el("span", { class: "gl-count", text: `${all.done}/${all.total} milestones` }),
      el("span", { class: "gl-card-meta", text: metaParts.join(" · ") })));
}

/* ---------- Screen 2: Dedicated Full-Page Goal Workspace ---------- */
function renderGoalDetail(goal, byId, unlocksMap) {
  const all = goalProgress(goal.segments.flatMap(x => x.milestones));
  const owner = goalOwner(goal), prio = s(goal.priority).toLowerCase(), archived = !!goal.archived;
  const deps = goalDepsOf(goal, byId);
  const pendingDeps = deps.filter(id => !goalIsComplete(byId.get(id)));
  const unlocks = (unlocksMap && unlocksMap.get(goal.id)) || [];
  const complete = goalIsComplete(goal);
  const links = Array.isArray(goal.links) ? goal.links : [];
  const activeTab = GL.detailTab || "milestones";

  // Top bar: Back to index + clean metadata controls
  const prioSel = !archived ? goalPrioSelect(prio, "Priority for " + goal.title, "Prio-" + goal.id, next => {
    if (next !== prio) changeGoals({ action: "priority", goal: goal.id, priority: next });
  }) : null;
  const assignSel = goalOwnerSelect(owner, "Assign dev for " + goal.title, "Assign-" + goal.id, clean => {
    if (clean !== s(goal.owner).trim().replace(/^@+/, "").trim()) changeGoals({ action: "assign", goal: goal.id, owner: clean });
  });
  const archiveBtn = el("button", {
    class: "btn sm" + (!archived && complete ? " primary" : ""),
    type: "button",
    text: archived ? "Restore Goal" : (complete ? "Archive Done" : "Archive"),
    on: { click: () => changeGoals({ action: archived ? "unarchive" : "archive", goal: goal.id }) },
  });

  const copyLinkBtn = el("button", {
    class: "btn sm",
    type: "button",
    text: "Copy link",
    title: "Copy a direct shareable URL for this goal",
    on: { click: async () => {
      const shareUrl = location.origin + location.pathname + location.search + goalShareHash(goal.id, activeTab);
      try { await navigator.clipboard.writeText(shareUrl); toast("Goal link copied.", "ok"); }
      catch { toast("Clipboard blocked.", "warn"); }
    } },
  });

  const navBar = el("div", { class: "gld-nav" },
    el("button", { class: "btn sm", type: "button", dataset: { fid: "gld-back" }, text: "← All Goals",
      on: { click: () => { GL.selectedId = ""; GL.pendingId = ""; syncGoalHash(""); paintGoals(); } } }),
    el("div", { class: "gld-nav-acts" },
      copyLinkBtn,
      el("a", { class: "btn sm", href: `/review/api/report/html?goal=${encodeURIComponent(goal.id)}`, target: "_blank", rel: "noopener noreferrer", text: "Code Audit HTML" }),
      prioSel, assignSel, archiveBtn));

  // Hero header
  const stateBadge = complete
    ? el("span", { class: "gl-cstate is-done", text: "Complete" })
    : pendingDeps.length
      ? el("span", { class: "gl-cstate is-wait", text: `Waiting on ${pendingDeps.length}` })
      : deps.length ? el("span", { class: "gl-cstate is-ready", text: "Ready next" }) : null;

  const hero = el("div", { class: "gld-hero" },
    el("div", { class: "gld-hero-top" },
      el("h2", { id: "glTitle", tabIndex: -1, text: goalCleanTitle(goal) }),
      stateBadge,
      el("span", { class: "gl-count", text: all.text + (goal.updated_at ? ` · Updated ${rel(toMs(goal.updated_at))}` : "") })),
    goalProgressBar(goal),
    (typeof DF_UI !== "undefined" && GL.linksData) ? DF_UI.renderGoalPrStrip(
      GL.linksData.by_goal?.[goal.id] || [],
      (GL.linksData.suggestions || []).find(sg => sg.goal_id === goal.id) || null,
      sug => changeGoals({ action: "check", goal: goal.id, segment: sug.segment_id, milestone: sug.next_milestone_id, done: true })
    ) : null);

  // 3 clean workspace tabs
  const cachedCode = GL.codeCache.get(goal.id);
  const proofBadge = cachedCode?.projection?.code_proof_pct !== null && cachedCode?.projection?.code_proof_pct !== undefined
    ? ` (${cachedCode.projection.code_proof_pct}%)` : "";

  const tabs = el("div", { class: "gld-tabs", role: "tablist", "aria-label": "Goal workspace views" },
    el("button", { class: "gld-tab", type: "button", role: "tab", "aria-selected": String(activeTab === "milestones"),
      text: `Milestones (${all.done}/${all.total})`,
      on: { click: () => { GL.detailTab = "milestones"; syncGoalHash(goal.id, GL.detailTab); paintGoals(); } } }),
    el("button", { class: "gld-tab", type: "button", role: "tab", "aria-selected": String(activeTab === "projection"),
      text: "Target Projection" + proofBadge,
      on: { click: () => { GL.detailTab = "projection"; syncGoalHash(goal.id, GL.detailTab); if (!GL.codeCache.has(goal.id) && !GL.codeLoading.has(goal.id)) loadGoalCode(goal.id); paintGoals(); } } }),
    el("button", { class: "gld-tab", type: "button", role: "tab", "aria-selected": String(activeTab === "graph"),
      text: "Live CodeGraph",
      on: { click: () => { GL.detailTab = "graph"; syncGoalHash(goal.id, GL.detailTab); if (!GL.codeCache.has(goal.id) && !GL.codeLoading.has(goal.id)) loadGoalCode(goal.id); paintGoals(); } } }));

  let body;
  if (activeTab === "milestones") {
    // Clean 2-column Milestones + Details Sidebar
    const savedDesc = s(goal.description);
    const curDesc = GL.descDrafts.has(goal.id) ? GL.descDrafts.get(goal.id) : savedDesc;
    const descTa = el("textarea", { class: "gl-desc-input", rows: 5, maxLength: 10000,
      placeholder: "Add notes, architecture summary, or closeout details…", value: curDesc,
      on: { input: e => GL.descDrafts.set(goal.id, e.target.value) } });
    const saveDesc = () => {
      const t = descTa.value.trim();
      if (t !== savedDesc) changeGoals({ action: "describe", goal: goal.id, description: t });
    };

    const candidates = (GL.data || []).filter(other => other.id !== goal.id && !deps.includes(other.id));
    const addDepSel = !archived && candidates.length ? el("select", { class: "gl-dep-sel", "aria-label": "Add prerequisite",
      on: { change: e => { const pid = e.target.value; e.target.value = ""; if (pid) changeGoals({ action: "depend", goal: goal.id, depends_on: [...deps, pid] }); } } },
      el("option", { value: "", text: "+ Comes after…" }),
      ...candidates.map(other => el("option", { value: other.id, text: goalCleanTitle(other).slice(0, 48) }))) : null;

    const sidebar = el("aside", { class: "gld-side" },
      el("div", { class: "gld-side-card" },
        el("h4", { text: "Description & Notes" }),
        descTa,
        el("div", { class: "gld-side-foot" },
          el("button", { class: "btn sm", type: "button", text: "Save description", on: { click: saveDesc } }))),
      el("div", { class: "gld-side-card" },
        el("h4", { text: "Dependencies" }),
        deps.length ? el("div", { class: "gld-chip-list" }, ...deps.map(pid => {
          const pg = byId.get(pid);
          const done = goalIsComplete(pg);
          return el("span", { class: "gl-cchip" + (done ? " is-done" : " is-wait") },
            el("button", { class: "gl-cchip-go", type: "button", text: (done ? "✓ " : "○ ") + goalCleanTitle(pg).slice(0, 34), on: { click: () => openGoalDetail(pid, "milestones") } }),
            !archived ? el("button", { class: "gl-cchip-x", type: "button", text: "×", on: { click: () => changeGoals({ action: "depend", goal: goal.id, depends_on: deps.filter(x => x !== pid) }) } }) : null);
        })) : el("p", { class: "gl-empty", text: "No prerequisites." }),
        addDepSel,
        unlocks.length ? el("div", { class: "gld-unlocks" },
          el("span", { class: "gl-chain-lbl", text: "Unlocks:" }),
          ...unlocks.map(ug => el("button", { class: "gl-cchip gl-cchip-go", type: "button", text: "→ " + goalCleanTitle(ug).slice(0, 34), on: { click: () => openGoalDetail(ug.id, "milestones") } }))) : null),
      el("div", { class: "gld-side-card" },
        el("h4", { text: "Linked Docs & PRs" }),
        links.length ? el("div", { class: "gld-chip-list" }, ...links.map((lnk, idx) => el("span", { class: "gl-cchip is-link" },
          el("button", { class: "gl-cchip-go", type: "button", text: `${lnk.kind.toUpperCase()}: ${lnk.label.slice(0, 30)}`, on: { click: () => goalOpenLink(lnk) } }),
          !archived ? el("button", { class: "gl-cchip-x", type: "button", text: "×", on: { click: () => changeGoals({ action: "link", goal: goal.id, links: links.filter((_, i) => i !== idx) }) } }) : null)))
          : el("p", { class: "gl-empty", text: "No linked docs or PRs." }),
        !archived ? goalLinkPicker(goal, links) : null),
      el("div", { class: "gld-side-card gld-danger-row" }, goalTools({ goal: goal.id }, "goal", goal.title)));

    const mainCol = el("div", { class: "gld-main-col" },
      ...(goal.segments.length ? goal.segments.map(seg => goalSegment(goal, seg)) : [el("p", { class: "gl-empty", text: "No segments yet — add the first segment below." })]),
      archived ? null : el("div", { class: "gl-seg-card" }, goalAdd({ goal: goal.id }, "segment", goal.title)));

    body = el("div", { class: "gld-split" }, mainCol, sidebar);
  } else {
    // Shared Scope Picker + either Target Projection OR Full-Viewport Live CodeGraph
    const loading = GL.codeLoading.has(goal.id);
    if (!cachedCode && !loading) {
      loadGoalCode(goal.id);
      body = el("div", { class: "gld-stage" }, el("p", { class: "gl-empty", text: "Analyzing affected code & CodeGraph…" }));
    } else if (loading && !cachedCode) {
      body = el("div", { class: "gld-stage" }, el("p", { class: "gl-empty", text: "Analyzing affected code & CodeGraph…" }));
    } else {
      const d = cachedCode || {};
      const graphs = Array.isArray(d.graphs) ? d.graphs : [];
      const cs = (goal.code_scope && typeof goal.code_scope === "object") ? goal.code_scope : {};
      const curPaths = Array.isArray(cs.paths) && cs.paths.length ? cs.paths : (Array.isArray(d.active_paths) ? d.active_paths : []);
      const graphSel = el("select", { class: "gl-owner-sel", "aria-label": "CodeGraph" },
        ...graphs.map(g => el("option", { value: g.id, text: `${g.name} (${g.files || 0} files)`, selected: g.id === d.graph_id })));
      if (d.graph_id) graphSel.value = d.graph_id;
      graphSel.addEventListener("change", () => loadGoalCode(goal.id, graphSel.value));

      const pathIn = el("input", { class: "gl-code-in", type: "text", value: curPaths.join(", "), placeholder: "Affected folders or files (e.g. Radicle/src/nif, PlayHost.cs)" });
      const scopeBar = el("form", { class: "gld-scope-form", on: { submit: async e => {
        e.preventDefault();
        const paths = pathIn.value.split(/[\n,]+/).map(x => x.trim()).filter(Boolean);
        await changeGoals({ action: "code_scope", goal: goal.id, code_scope: { graph: graphSel.value || "", paths } });
        GL.codeCache.delete(goal.id);
        GL.codeViewers.delete(goal.id);
        GL.codeScope.delete(goal.id);
        loadGoalCode(goal.id, graphSel.value || "");
        toast("Goal code scope saved.", "ok");
      } } },
        graphs.length ? graphSel : null,
        pathIn,
        el("button", { class: "btn sm primary", type: "submit", text: "Save Scope" }),
        el("button", { class: "btn sm", type: "button", disabled: loading, text: loading ? "Checking…" : "Refresh", on: { click: () => loadGoalCode(goal.id, graphSel.value || "") } }));

      if (!d.available) {
        body = el("div", { class: "gld-stage" }, scopeBar, el("p", { class: "gl-empty", text: s(d.reason) || "No CodeGraph available." }));
      } else if (activeTab === "projection") {
        const projPanel = typeof GP_UI !== "undefined"
          ? GP_UI.renderProjectionPanel(goal, d, {
              onRepaint: () => paintGoals(),
              onFocusFile: fpath => {
                GL.detailTab = "graph";
                paintGoals();
                const ve = GL.codeViewers.get(goal.id);
                if (ve) ve.view.load("", fpath);
              },
              onSaveBlueprint: async nextBp => {
                await changeGoals({ action: "blueprint", goal: goal.id, blueprint: nextBp });
                GL.codeCache.delete(goal.id);
                loadGoalCode(goal.id, graphSel.value || "");
                toast(nextBp ? "Target Blueprint saved." : "Target Blueprint cleared.", "ok");
              },
            })
          : el("p", { class: "gl-empty", text: "Projection UI unavailable." });
        body = el("div", { class: "gld-stage" }, scopeBar, projPanel);
      } else {
        // Full-viewport Live CodeGraph tab (NO vertical squishing!)
        let viewerEntry = GL.codeViewers.get(goal.id);
        if (!viewerEntry || viewerEntry.graphId !== d.graph_id) {
          const view = graphViewer({ graph: d.graph_id }, "", {
            hideExternal: true,
            onScopeChange: nextScope => {
              if (GL.codeScope.get(goal.id) !== nextScope) {
                GL.codeScope.set(goal.id, nextScope);
                if (!GL.root.hidden) paintGoals();
              }
            },
          });
          viewerEntry = { graphId: d.graph_id, view, loaded: false };
          GL.codeViewers.set(goal.id, viewerEntry);
        }
        const view = viewerEntry.view;
        const scopeFolders = Array.isArray(d.scope_folders) ? d.scope_folders : [];
        const defaultScope = s(d.default_scope || d.scope_prefix);
        if (!GL.codeScope.has(goal.id)) GL.codeScope.set(goal.id, defaultScope);
        const activeScope = GL.codeScope.get(goal.id) ?? defaultScope;
        if (!viewerEntry.loaded) {
          viewerEntry.loaded = true;
          const initFile = d.matched_count === 1 && d.files?.[0]?.path ? d.files[0].path : "";
          view.load(initFile ? "" : activeScope, initFile);
        }
        const isWhole = !activeScope;
        const switchScope = next => { GL.codeScope.set(goal.id, next); view.load(next, ""); paintGoals(); };
        const files = Array.isArray(d.files) ? d.files : [];

        const ctxBar = el("div", { class: "gl-scope-ctx" + (isWhole ? " is-whole" : " is-scoped") },
          el("span", { class: "gl-scope-badge", text: isWhole ? `Whole Repo: ${d.graph_name}` : `Goal Scope: ${activeScope}` }),
          isWhole ? el("span", { class: "gl-scope-note", text: "Includes outside folders" }) : null,
          el("div", { class: "gl-scope-pills" },
            ...scopeFolders.map(sf => el("button", { class: "gl-fpill", type: "button", "aria-pressed": String(activeScope === sf), text: sf, on: { click: () => switchScope(sf) } })),
            el("button", { class: "gl-fpill", type: "button", "aria-pressed": String(isWhole), text: "Whole repo", on: { click: () => switchScope("") } }),
            files.length ? el("button", { class: "btn sm", type: "button", "aria-pressed": String(GL.filesOpen),
              text: GL.filesOpen ? "Hide Files" : `Files (${d.matched_count})`,
              on: { click: () => { GL.filesOpen = !GL.filesOpen; paintGoals(); } } }) : null));

        const filesDrawer = GL.filesOpen && files.length
          ? el("div", { class: "gl-code-flist gld-files-drawer" }, ...files.slice(0, 30).map(f => el("button", {
              class: "gl-code-frow", type: "button",
              on: { click: () => { GL.filesOpen = false; view.load("", f.path); paintGoals(); } },
            },
              el("span", { class: "gl-code-st is-" + f.status, text: f.status === "cycle" ? "Cycle" : f.status === "isolated" ? "Isolated" : "Wired" }),
              el("code", { class: "gl-code-path", text: f.path }),
              el("span", { class: "gl-count", text: `${f.callers} callers · ${f.callees} deps` }))))
          : null;

        body = el("div", { class: "gld-stage" },
          ctxBar,
          filesDrawer,
          el("div", { class: "gld-graph-full" }, view.form, view.area));
      }
    }
  }

  return el("div", { class: "gl-shell gld-shell" }, navBar, hero, tabs, body);
}

/* ---------- Swimlanes View ---------- */
function renderSwimlanes(goals, byId) {
  const stages = goalStages(goals, byId);
  const stageOf = new Map();
  stages.forEach((list, si) => list.forEach(g => stageOf.set(g.id, si)));
  const numStages = Math.max(1, stages.length);
  const laneMap = new Map();
  for (const g of goals) {
    const dev = goalOwner(g) || "Unassigned";
    const key = dev.toLowerCase();
    if (!laneMap.has(key)) laneMap.set(key, { dev, goals: [] });
    laneMap.get(key).goals.push(g);
  }
  const lanes = [...laneMap.values()].sort((a, b) => (a.dev === "Unassigned" ? 1 : b.dev === "Unassigned" ? -1 : b.goals.length - a.goals.length || a.dev.localeCompare(b.dev)));
  const board = el("div", { class: "gl-swim-board" });
  const svgNs = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(svgNs, "svg");
  svg.setAttribute("class", "gl-swim-svg");
  svg.setAttribute("aria-hidden", "true");
  board.append(svg);

  for (const lane of lanes) {
    const cols = Array.from({ length: numStages }, () => []);
    for (const g of lane.goals) cols[stageOf.get(g.id) ?? 0].push(g);
    board.append(el("div", { class: "gl-swim-lane" },
      el("div", { class: "gl-swim-who" },
        el("strong", { text: lane.dev === "Unassigned" ? "Unassigned" : "@" + lane.dev }),
        el("span", { class: "gl-count", text: `${lane.goals.length} goal${lane.goals.length === 1 ? "" : "s"}` })),
      el("div", { class: "gl-swim-cols", style: `grid-template-columns:repeat(${numStages},minmax(220px,1fr))` },
        ...cols.map((colGoals, ci) => el("div", { class: "gl-swim-col" },
          el("div", { class: "gl-swim-col-lbl", text: ci === 0 ? "Stage 1 · Start" : `Stage ${ci + 1}` }),
          ...colGoals.map(g => {
            const p = goalProgress(g.segments.flatMap(x => x.milestones));
            const st = goalStatusKey(g, byId);
            const prio = s(g.priority).toLowerCase();
            return el("button", { class: "gl-swim-node is-" + st, type: "button", dataset: { swimId: g.id },
              on: { click: () => openGoalDetail(g.id, "milestones") } },
              el("div", { class: "gl-swim-ntop" },
                prio ? el("span", { class: "gl-prio-pill is-" + prio, text: GL_PRIO_LABEL[prio] }) : null,
                el("span", { class: "gl-swim-ntitle", text: goalCleanTitle(g) })),
              el("div", { class: "gl-swim-nmeta" },
                el("span", { text: `${p.percent}%` }),
                el("span", { text: st === "done" ? "Done" : st === "waiting" ? "Waiting" : st === "ready" ? "Ready" : "Active" })));
          }))))));
  }

  requestAnimationFrame(() => {
    if (!board.isConnected) return;
    const br = board.getBoundingClientRect();
    svg.setAttribute("viewBox", `0 0 ${Math.max(1, br.width)} ${Math.max(1, br.height)}`);
    svg.setAttribute("width", String(Math.max(1, br.width)));
    svg.setAttribute("height", String(Math.max(1, br.height)));
    const defs = document.createElementNS(svgNs, "defs");
    const marker = document.createElementNS(svgNs, "marker");
    marker.setAttribute("id", "glArrow"); marker.setAttribute("viewBox", "0 0 10 10");
    marker.setAttribute("refX", "8"); marker.setAttribute("refY", "5");
    marker.setAttribute("markerWidth", "6"); marker.setAttribute("markerHeight", "6");
    marker.setAttribute("orient", "auto-start-reverse");
    const mp = document.createElementNS(svgNs, "path");
    mp.setAttribute("d", "M 0 1.5 L 8.5 5 L 0 8.5 z"); mp.setAttribute("fill", "currentColor");
    marker.append(mp); defs.append(marker);
    const nodes = new Map();
    for (const elNode of board.querySelectorAll("[data-swim-id]")) {
      const r = elNode.getBoundingClientRect();
      nodes.set(elNode.dataset.swimId, { x1: r.right - br.left, x0: r.left - br.left, y: r.top - br.top + r.height / 2 });
    }
    const paths = [defs];
    for (const g of goals) {
      const dst = nodes.get(g.id);
      if (!dst) continue;
      for (const pid of goalDepsOf(g, byId)) {
        const src = nodes.get(pid);
        if (!src) continue;
        const done = goalIsComplete(byId.get(pid));
        const dx = Math.max(24, Math.abs(dst.x0 - src.x1) * 0.45);
        const path = document.createElementNS(svgNs, "path");
        path.setAttribute("d", `M ${src.x1} ${src.y} C ${src.x1 + dx} ${src.y}, ${dst.x0 - dx} ${dst.y}, ${dst.x0} ${dst.y}`);
        path.setAttribute("class", "gl-swim-edge" + (done ? " is-done" : ""));
        path.setAttribute("marker-end", "url(#glArrow)");
        paths.push(path);
      }
    }
    put(svg, ...paths);
  });
  return el("div", { class: "gl-swim-wrap" }, board);
}

/* ---------- Main Paint ---------- */
function paintGoals() {
  if (GL.root.hidden) return;
  const allGoals = GL.data || [];
  const byId = new Map(allGoals.map(g => [g.id, g]));
  const unlocksMap = new Map();
  for (const g of allGoals) {
    for (const pid of goalDepsOf(g, byId)) {
      if (!unlocksMap.has(pid)) unlocksMap.set(pid, []);
      unlocksMap.get(pid).push(g);
    }
  }

  if (GL.selectedId && byId.has(GL.selectedId)) {
    GL.pendingId = "";
    put(GL.root, renderGoalDetail(byId.get(GL.selectedId), byId, unlocksMap));
    return;
  }
  if (GL.selectedId && (!GL.data || GL.loading)) {
    put(GL.root, el("p", { class: "gl-empty", text: "Loading goal…" }));
    return;
  }
  if (GL.pendingId && GL.data && !GL.loading) {
    GL.pendingId = "";
    toast("Goal not found.", "warn");
    syncGoalHash("");
  }
  GL.selectedId = "";

  // Screen 1: Clean Goals Index
  const active = allGoals.filter(g => !g.archived);
  const archived = allGoals.filter(g => !!g.archived);
  const isArchived = GL.tab === "archived";
  const tabGoals = isArchived ? archived : active;

  const ownerCounts = new Map();
  let unassignedCount = 0;
  for (const g of tabGoals) {
    const who = goalOwner(g);
    if (!who) { unassignedCount++; continue; }
    const k = who.toLowerCase();
    if (!ownerCounts.has(k)) ownerCounts.set(k, { name: who, count: 0 });
    ownerCounts.get(k).count++;
  }
  const ownerList = [...ownerCounts.values()].sort((a, b) => b.count - a.count || a.name.toLowerCase().localeCompare(b.name.toLowerCase()));
  if (GL.owner && GL.owner !== "__unassigned__" && !ownerCounts.has(GL.owner.toLowerCase())) GL.owner = "";
  if (GL.owner === "__unassigned__" && !unassignedCount) GL.owner = "";

  const statusCounts = { all: tabGoals.length, ready: 0, active: 0, waiting: 0, done: 0 };
  let totalMs = 0, doneMs = 0;
  const devPct = new Map();
  for (const g of tabGoals) {
    statusCounts[goalStatusKey(g, byId)]++;
    const who = goalOwner(g).toLowerCase();
    const dp = who ? (devPct.get(who) || (devPct.set(who, { done: 0, total: 0 }), devPct.get(who))) : null;
    for (const seg of (g.segments || [])) for (const m of (seg.milestones || [])) {
      totalMs++; if (m.done) doneMs++;
      if (dp) { dp.total++; if (m.done) dp.done++; }
    }
  }
  const overallPct = totalMs ? Math.floor((100 * doneMs) / totalMs) : 0;

  const q = GL.q.trim().toLowerCase();
  const goals = tabGoals.filter(g => {
    const who = goalOwner(g);
    if (GL.owner === "__unassigned__" && who) return false;
    if (GL.owner && GL.owner !== "__unassigned__" && who.toLowerCase() !== GL.owner.toLowerCase()) return false;
    if (!isArchived && GL.status !== "all" && goalStatusKey(g, byId) !== GL.status) return false;
    return goalMatchesQuery(g, q);
  });
  if (GL.sort === "priority") goals.sort((a, b) => (GL_PRIO_RANK[s(a.priority).toLowerCase()] ?? 3) - (GL_PRIO_RANK[s(b.priority).toLowerCase()] ?? 3));
  else if (GL.sort === "progress") goals.sort((a, b) => goalProgress(b.segments.flatMap(x => x.milestones)).percent - goalProgress(a.segments.flatMap(x => x.milestones)).percent);
  else if (GL.sort === "updated") goals.sort((a, b) => (b.updated_at || 0) - (a.updated_at || 0));

  const tabs = tabStrip("Goals views", [
    { id: "active", title: "Active" + (GL.data ? ` (${active.length})` : "") },
    { id: "archived", title: "Archived" + (GL.data ? ` (${archived.length})` : "") },
  ], GL.tab, x => x.id === "archived" ? "#goals/archived" : "#goals");

  const viewSwitch = el("div", { class: "gl-view-seg", role: "group", "aria-label": "Goals layout" },
    el("button", { class: "gl-fpill", type: "button", "aria-pressed": String(GL.view === "list"), text: "Cards", on: { click: () => { GL.view = "list"; paintGoals(); } } }),
    el("button", { class: "gl-fpill", type: "button", "aria-pressed": String(GL.view === "chain"), text: "Chain flow", on: { click: () => { GL.view = "chain"; paintGoals(); } } }),
    el("button", { class: "gl-fpill", type: "button", "aria-pressed": String(GL.view === "swim"), text: "Swimlanes", on: { click: () => { GL.view = "swim"; paintGoals(); } } }),
    !isArchived && GL.data ? el("button", { class: "btn sm primary", type: "button", text: GL.addOpen ? "Close" : "+ New goal", on: { click: () => { GL.addOpen = !GL.addOpen; paintGoals(); } } }) : null);

  const filterPill = (val, label) => el("button", {
    class: "gl-fpill", type: "button", "aria-pressed": String(GL.owner.toLowerCase() === val.toLowerCase()), text: label,
    on: { click: () => { GL.owner = (val && GL.owner.toLowerCase() === val.toLowerCase()) ? "" : val; paintGoals(); } },
  });
  const statusSel = !isArchived ? el("select", { class: "gl-owner-sel", "aria-label": "Filter by status", on: { change: e => { GL.status = e.target.value; paintGoals(); } } },
    el("option", { value: "all", text: `All statuses (${statusCounts.all})` }),
    el("option", { value: "ready", text: `Ready next (${statusCounts.ready})` }),
    el("option", { value: "active", text: `In progress (${statusCounts.active})` }),
    el("option", { value: "waiting", text: `Waiting (${statusCounts.waiting})` }),
    el("option", { value: "done", text: `Done (${statusCounts.done})` })) : null;
  if (statusSel) statusSel.value = GL.status;
  const sortSel = el("select", { class: "gl-owner-sel", "aria-label": "Sort goals", on: { change: e => { GL.sort = e.target.value; paintGoals(); } } },
    el("option", { value: "manual", text: "Manual order" }),
    el("option", { value: "priority", text: "Priority (P0 first)" }),
    el("option", { value: "progress", text: "Progress %" }),
    el("option", { value: "updated", text: "Recently updated" }));
  sortSel.value = GL.sort;

  const filterBar = GL.data && tabGoals.length ? el("div", { class: "gl-unified-bar" },
    !isArchived ? el("div", { class: "gl-sum-prog" },
      el("strong", { text: `${overallPct}%` }),
      el("span", { class: "gl-mini-bar" }, el("span", { style: "width:" + overallPct + "%" })),
      el("span", { class: "gl-count", text: `${doneMs}/${totalMs}` })) : null,
    el("div", { class: "gl-fpills" },
      filterPill("", `All (${tabGoals.length})`),
      ...ownerList.map(o => {
        const dp = devPct.get(o.name.toLowerCase());
        const pct = dp && dp.total ? ` · ${Math.floor((100 * dp.done) / dp.total)}%` : "";
        return filterPill(o.name, `@${o.name} (${o.count}${pct})`);
      }),
      unassignedCount ? filterPill("__unassigned__", `Unassigned (${unassignedCount})`) : null),
    el("div", { class: "gl-filter-right" },
      statusSel, sortSel,
      el("input", { class: "gl-search", type: "search", placeholder: "Search goals…", value: GL.q,
        on: { input: e => { GL.q = e.target.value; paintGoals(); } } }))) : null;

  const body = !goals.length ? []
    : GL.view === "swim"
      ? [renderSwimlanes(goals, byId)]
    : GL.view === "chain"
      ? (() => {
          const stages = goalStages(goals, byId);
          const out = [];
          stages.forEach((stageGoals, idx) => {
            if (idx > 0) out.push(el("div", { class: "gl-stage-arrow", "aria-hidden": "true" }, el("span", { text: "↓ unlocks next" })));
            out.push(el("div", { class: "gl-stage" },
              el("div", { class: "gl-stage-head" }, el("strong", { text: idx === 0 ? `Stage 1 · Start here (${stageGoals.length})` : `Stage ${idx + 1} (${stageGoals.length})` })),
              el("div", { class: "gl-grid" }, ...stageGoals.map(g => goalIndexCard(g, byId)))));
          });
          return out;
        })()
      : [el("div", { class: "gl-grid" }, ...goals.map(g => goalIndexCard(g, byId)))];

  const reportUrl = () => "/review/api/report/html" + (GL.owner && GL.owner !== "__unassigned__" ? "?owner=" + encodeURIComponent(GL.owner) : "");
  put(GL.root, el("div", { class: "gl-shell" },
    workspaceHeading("Goals", "glTitle", isArchived ? "Archived goals." : "Click any goal to open its Milestones, Target Code Projection, and Live CodeGraph.",
      el("div", { class: "gl-view-seg" },
        el("a", { class: "btn", href: reportUrl(), target: "_blank", rel: "noopener noreferrer", text: "Code Audit Report" }),
        el("a", { class: "btn", href: reportUrl() + (reportUrl().includes("?") ? "&download=1" : "?download=1"), text: "Download HTML" }),
        el("button", { class: "btn", type: "button", text: "← Back", on: { click: leavePage } }))),
    el("div", { class: "gl-tabs-row" }, tabs, viewSwitch),
    filterBar,
    GL.error ? el("div", { class: "callout warn", role: "alert" }, GL.error + " ", el("button", { class: "btn sm", type: "button", text: "Try again", on: { click: loadGoals } })) : null,
    !isArchived && GL.data && GL.addOpen ? el("div", { class: "gl-add-card" }, goalAdd({}, "goal")) : !GL.data && !GL.error ? el("p", { class: "gl-empty", text: "Loading goals…" }) : null,
    GL.data && !goals.length ? el("p", { class: "gl-empty", text: (GL.owner || q || GL.status !== "all") ? "No goals match the current filter." : (isArchived ? "No archived goals yet." : "No goals yet. Click + New goal to add one.") }) : null,
    ...body));
}

function hideGoalsPage() {
  GL.root.hidden = true; GL.btn.setAttribute("aria-pressed", "false");
  if (route().page === "goals") history.replaceState(null, "", location.pathname + location.search);
}
function openGoals(sub, detailTab) {
  const isTabSub = !sub || sub === "active" || sub === "archived";
  if (isTabSub) {
    const nextTab = sub === "archived" ? "archived" : "active";
    if (nextTab !== GL.tab || !sub) GL.selectedId = "";
    GL.pendingId = "";
    GL.tab = nextTab;
  } else {
    GL.pendingId = sub;
    GL.selectedId = sub;
    if (detailTab && ["milestones", "projection", "graph"].includes(detailTab)) GL.detailTab = detailTab;
    else GL.detailTab = "milestones";
  }
  if (!GL.root.hidden) {
    if (GL.selectedId && (GL.detailTab === "projection" || GL.detailTab === "graph") && !GL.codeCache.has(GL.selectedId) && !GL.codeLoading.has(GL.selectedId)) loadGoalCode(GL.selectedId);
    return paintGoals();
  }
  closeEffortMenu(false);
  if (S.drawer) closeDrawer();
  GL.prevHist = H.on;
  if (H.on) { closeHist(); H.bar.hidden = H.wrap.hidden = true; }
  for (const id of ["notices", "stats"]) { const n = document.getElementById(id); if (n) n.hidden = true; }
  document.querySelector(".toolbar:not(#histbar)").hidden = true;
  $("#tablewrap").hidden = true;
  GL.root.hidden = false;
  GL.btn.setAttribute("aria-pressed", "true");
  GL.loading = true;
  paintGoals();
  loadGoals();
  if (!GL.docsLoaded && !DEMO && typeof CH !== "undefined" && (!CH.docs || !CH.docs.length)) {
    GL.docsLoaded = true;
    call("/review/api/chat?limit=1").then(r => {
      if (r.ok && Array.isArray(r.body?.docs)) { CH.docs = r.body.docs; if (!GL.root.hidden) paintGoals(); }
    }).catch(() => {});
  }
  GL.root.scrollTop = 0;
  const h = GL.root.querySelector("h2");
  if (h) h.focus();
}
function closeGoals(refocus) {
  if (GL.root.hidden) return;
  hideGoalsPage();
  showHistory(GL.prevHist);
  if (refocus) GL.btn.focus();
}
