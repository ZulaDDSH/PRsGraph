/* The Usage menu beside the theme button. Read when the menu is opened and kept by the server for a few minutes, so opening it does not call the
   providers each time. Refresh asks the server to read again (it does at most once every 30 seconds). Each reading says when it was taken. */
const UG = { data: null, loading: false, error: "" };
const UP = { root: $("#usagePop"), btn: $("#usageBtn") };
async function loadUsage(refresh) {
  if (UG.loading) return;
  UG.loading = true; UG.error = "";
  paintUsagePop();
  try { UG.data = await apiUsage(refresh); } catch (e) { UG.error = plain(e.message); }
  UG.loading = false;
  paintUsagePop();
}
function toggleUsage(open) {
  const want = open === undefined ? UP.root.hidden : open;
  if (!want) { UP.root.hidden = true; UP.btn.setAttribute("aria-expanded", "false"); return; }
  closeEffortMenu(false);
  paintUsagePop();
  UP.root.hidden = false; UP.btn.setAttribute("aria-expanded", "true");
  positionUsage();
  UP.root.focus();
  if (!UG.loading) loadUsage(false);
}
function positionUsage() {
  const r = UP.btn.getBoundingClientRect(), w = Number(UP.root.offsetWidth) || Math.min(340, innerWidth - 16), h = Number(UP.root.offsetHeight) || 0;
  UP.root.style.top = Math.max(8, Math.min(r.bottom + 4, innerHeight - h - 8)) + "px";
  UP.root.style.left = Math.max(8, Math.min(r.right - w, innerWidth - w - 8)) + "px";
}
function untilText(sec) {
  if (!Number.isFinite(sec)) return "";
  if (sec <= 60) return "in under a minute";
  const m = Math.round(sec / 60), h = Math.floor(m / 60), d = Math.floor(h / 24);
  return d >= 2 ? `in ${d} days` : h >= 1 ? `in ${h} h${m % 60 ? " " + (m % 60) + " min" : ""}` : `in ${m} min`;
}
function usageMeter(w) {
  const used = num(w.used_percent), left = used === null ? null : Math.max(0, Math.round(100 - used));
  const limited = /reject|limit reached|exhaust/i.test(s(w.status)) || used === 100;
  const tone = limited || (used !== null && used >= 90) ? "bad" : used !== null && used >= 75 ? "warn" : "ok";
  const reset = num(w.resets_at), seen = num(w.seen_at);
  const resetText = reset ? `Resets ${untilText(reset - nowS())}, ${full(reset * 1000)}` : "";
  return el("div", { class: "um" },
    el("div", { class: "umh" }, el("span", { class: "uml", text: s(w.label) }),
      el("span", { class: "umv " + tone, text: limited ? "Limit reached" : left === null ? "Not reported" : `${left}% left` })),
    el("div", { class: "umbar", role: "meter", "aria-label": s(w.label) + " used", "aria-valuemin": "0", "aria-valuemax": "100", "aria-valuenow": String(used === null ? 0 : Math.round(used)),
      "aria-valuetext": used === null ? "Not reported" : `${Math.round(used)}% used` },
      el("span", { class: "umfill " + tone, style: { width: (used === null ? 0 : used) + "%" } })),
    el("p", { class: "hint", text: [used === null ? "" : `${Math.round(used)}% used`, resetText, seen ? `Reported ${rel(seen * 1000)}` : ""].filter(Boolean).join(". ") }));
}
function usageProvider(p) {
  const windows = (Array.isArray(p.windows) ? p.windows : []).filter(w => w && typeof w === "object");
  const read = num(p.read_at), seen = num(p.seen_at);
  const chip = !p.configured ? ["warn", "Not set up"] : p.ok ? ["ok", p.source === "runs" ? "From recent runs" : "Read from " + s(p.name)] : ["bad", "Could not read"];
  const when = p.source === "runs" && seen ? `Reported by Claude Code on the server's Claude runs, the newest ${rel(seen * 1000)}. Each bar says when its own reading was taken.`
    : read ? `Read ${rel(read * 1000)} (${full(read * 1000)}).` : "";
  const hints = [
    when ? el("p", { class: "hint", text: when }) : null,
    p.note ? el("p", { class: "hint", text: s(p.note) }) : null,
    !p.ok && p.error ? el("p", { class: "hint", text: s(p.error) }) : null];
  return el("div", { class: "upc" }, el("div", { class: "uph" }, el("strong", { text: s(p.name) || "Provider" }), el("span", { class: "chip " + chip[0], text: chip[1] })),
    ...(windows.length ? [el("div", { class: "ums" }, ...windows.map(usageMeter))] : []), ...hints);
}
const GH_POOLS = { core: "GitHub REST calls", graphql: "GitHub GraphQL calls" };
const GH_LEVELS = { normal: ["ok", "Normal pace"], saving: ["warn", "Saving quota"], critical: ["bad", "Only forced work"] };
function githubCard(g) {
  const pools = Object.entries(g.pools && typeof g.pools === "object" ? g.pools : {}).filter(([, q]) => q && num(q.limit) && num(q.remaining) !== null);
  const meters = pools.map(([name, q]) => usageMeter({ label: GH_POOLS[name] || name, used_percent: 100 - 100 * q.remaining / q.limit, resets_at: q.reset }));
  const families = (Array.isArray(g.families) ? g.families : []).filter(f => f && typeof f === "object").slice(0, 12);
  const level = num(g.blocked_until) ? ["bad", "Quota used up"] : GH_LEVELS[g.level] || GH_LEVELS.normal;
  const slow = g.level === "saving" || g.level === "critical";
  return el("div", { class: "upc", dataset: { fid: "usage-github" } },
    el("div", { class: "uph" }, el("strong", { text: "GitHub" }), el("span", { class: "chip " + level[0], text: level[1] })),
    ...(meters.length ? [el("div", { class: "ums" }, ...meters)] : [el("p", { class: "hint", text: "GitHub has not reported the quota yet." })]),
    el("p", { class: "hint", text: `${num(g.calls) || 0} calls this hour, ${num(g.free) || 0} more answered not-modified (free).` + (slow ? ` Background checks run slower and stop at ${num(g.reserve_percent) || 10}% left, so your own actions keep working.` : "") }),
    ...(families.length ? [el("div", { class: "ugf", role: "list", "aria-label": "GitHub calls this hour by endpoint" }, ...families.map(f =>
      el("div", { class: "ugr", role: "listitem" }, el("span", { text: s(f.family) }), el("span", { text: String(num(f.calls) || 0) + (num(f.free) ? ` + ${num(f.free)} free` : "") }))))] : []));
}
function paintUsagePop() {
  const focused = UP.root.contains(document.activeElement) && document.activeElement !== UP.root;
  const d = UG.data, providers = d && Array.isArray(d.providers) ? d.providers.filter(p => p && typeof p === "object") : [];
  const refresh = el("div", { class: "ugtop" },
    el("button", { class: "btn", type: "button", disabled: UG.loading, dataset: { fid: "usage-refresh" }, text: UG.loading ? "Reading…" : "Refresh", on: { click: () => loadUsage(true) } }),
    el("span", { class: "hint", text: `Kept ${Math.round((num(d && d.cache_seconds) || 300) / 60)} minutes by the server.` }));
  put(UP.root, refresh,
    !d ? el("p", { class: "hint", text: UG.error ? `Could not load usage: ${UG.error}.` : "Reading usage on the server…" }) : null,
    d && UG.error ? el("div", { class: "callout warn", text: `Could not refresh: ${UG.error}. Showing the last reading.` }) : null,
    ...providers.map(usageProvider), d && d.github && typeof d.github === "object" ? githubCard(d.github) : null);
  if (!UP.root.hidden) positionUsage();
  if (focused) UP.root.focus();
}

// Rough Claude tokens the second check adds to one OpenCode review with the draft settings, for the hint under the controls.
function usageEstimate(dr) {
  if (!dr.verify) return "The second check is off: OpenCode reviews use no Claude tokens.";
  const per = dr.opencode_checker === "opus" ? "Opus 5.5" : "Sonnet 5.5";
  const cap = dr.claude_cap ? `, never more than ${tok(dr.claude_cap)}` : "";
  const audit = dr.audit_every ? ` About 1 in ${dr.audit_every} commits also gets a full audit, roughly the cost of a Claude review (often 100,000 tokens or more on a large change).` : "";
  return `Expected use: one ${per} call per OpenCode review, usually 5,000 to 15,000 Claude tokens${cap}. A full Claude review is often 100,000 tokens or more.${audit}`;
}

function qualityRows() {
  if (ST.grades === null) return [el("p", { class: "hint", text: "Loading scores…" })];
  if (ST.grades === false) return [el("p", { class: "hint", text: "Could not load the scores. They show again the next time you open Settings." })];
  const models = Object.entries(ST.grades).filter(([, m]) => m && typeof m === "object");
  if (!models.length) return [el("p", { class: "hint", text: "No graded reviews yet. Scores show here after the first OpenCode review with the second check on." })];
  const rows = models.map(([model, m]) => {
    const pct = num(m.precision) !== null ? Math.round(m.precision * 100) + "%" : "–";
    const recent = (Array.isArray(m.recent) ? m.recent : []).filter(r => r && num(r.score) !== null).slice(-20);
    const stat = (label, value) => el("div", { class: "qs" }, el("span", { class: "ql", text: label }), el("span", { class: "qv", text: value }));
    return el("div", { class: "qrow" },
      el("div", { class: "pn" }, el("strong", { text: modelName(model) }), el("span", { class: "hint", text: `${num(m.count) || 0} reviews, ${num(m.audits) || 0} audits` })),
      el("div", { class: "qstats" },
        stat("Score", num(m.avg) !== null ? `${m.avg} / 10` : "–"),
        stat("Held up, of the findings settled", pct + (num(m.settled) !== null ? ` of ${m.settled}` : "")),
        stat("Not settled · not checked", `${num(m.unsettled) || 0} · ${num(m.unchecked) || 0}`),
        stat("Wrong per review", num(m.dropped_per_review) !== null ? String(m.dropped_per_review) : "–"),
        stat("Held back per review", num(m.held_per_review) !== null ? String(m.held_per_review) : "–"),
        stat("Missed per audit", num(m.missed_per_audit) !== null ? String(m.missed_per_audit) : "–"),
        stat("Tokens per review", `OpenCode ${tok(m.opencode_tokens_per_review)} · Claude ${tok(m.claude_tokens_per_review)}`)),
      recent.length ? el("div", { class: "qbars", role: "img", "aria-label": "Recent scores: " + recent.map(r => r.score).join(", ") },
        ...recent.map(r => el("span", { class: "qb" + (r.score < 5 ? " low" : r.score < 7.5 ? " mid" : ""), title: `${s(r.repo)}#${num(r.number) || ""}: ${r.score} / 10${r.mode === "audit" ? " (audit)" : ""}`, style: { height: Math.max(8, r.score * 10) + "%" } }))) : null);
  });
  return ST.gradeCut ? [...rows, el("p", { class: "hint", text: "These figures cover only the most recent grade records; older reviews are left out." })] : rows;
}

