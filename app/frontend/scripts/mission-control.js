/* Mission Control (#mission): Activity Feed, Trash Bin, Collision Radar, and Standup Digest. */
const MC_TABS = [
  { id: "activity", title: "Activity Feed" },
  { id: "trash", title: "Trash Bin" },
  { id: "radar", title: "Collision Radar" },
  { id: "digest", title: "Standup Digest" },
];
const MC_TRASH_KINDS = [
  { id: "all", label: "All" },
  { id: "doc", label: "Docs" },
  { id: "goal", label: "Goals" },
  { id: "codegraph", label: "Code Graphs" },
  { id: "task", label: "Tasks" },
];
const MC_HOURS = [
  { h: 24, label: "24h" },
  { h: 72, label: "72h" },
  { h: 168, label: "7d" },
];
function mcTabs() {
  return (typeof CH !== "undefined" && CH.director) ? [...MC_TABS, { id: "director", title: "Director Office" }] : MC_TABS;
}
const MC = {
  root: $("#mission"),
  btn: $("#missionBtn"),
  open: false,
  sub: "activity",
  data: null,
  error: "",
  loading: false,
  hours: 24,
  q: "",
  actor: "all",
  source: "all",
  trashKind: "all",
  rawMd: false,
  busy: new Set(),
  seq: 0,
  prevHist: false,
};

function mcValidSub(sub) {
  return mcTabs().some(t => t.id === sub) ? sub : "activity";
}

function mcIsOwner() {
  return typeof canSeeSettings === "function" ? !!canSeeSettings() : !!(S.settings && S.settings.can_edit === true);
}

function mcDemoData(hours) {
  const now = nowS();
  return {
    audit: [
      { id: "aud_d1", ts: now - 420, actor: "ci-worker", source: "mcp", action: "doc.update", target: "docs/architecture.md", summary: "Updated rendering pipeline notes", refused: false },
      { id: "aud_d2", ts: now - 1800, actor: "example-user", source: "dashboard", action: "goal.check", target: "goal:g1", summary: "Completed Server API milestone", refused: false },
      { id: "aud_d3", ts: now - 3900, actor: "ci-bot", source: "mcp", action: "trash.purge", target: "tr_d1", summary: "Owner permission required", refused: true },
    ],
    trash: [
      { id: "tr_d1", kind: "doc", item_id: "doc_old", title: "Legacy Setup Notes", deleted_by: "example-user", deleted_at: now - 3 * 86400, expires_at: now + 27 * 86400, days_remaining: 27, payload: {} },
      { id: "tr_d2", kind: "goal", item_id: "g_old", title: "Prototype Exporter", deleted_by: "alice", deleted_at: now - 26 * 86400, expires_at: now + 4 * 86400, days_remaining: 4, payload: {} },
    ],
    radar: {
      collisions: [
        {
          severity: "high",
          kind: "file",
          path: "src/OpenCw.Core/Rendering/Camera.cs",
          actors: ["alice", "bob"],
          items: [
            { type: "pr", label: "example-repo #101: Camera shake", url: "https://github.com/demo/example-repo/pull/101" },
            { type: "pr", label: "example-repo #102: HDR lighting", url: "https://github.com/demo/example-repo/pull/102" },
          ],
        },
        {
          severity: "medium",
          kind: "subsystem",
          path: "src/OpenCw.Core/Rendering",
          actors: ["alice", "bob"],
          items: [
            { type: "pr", label: "example-repo #101: Camera shake", url: "https://github.com/demo/example-repo/pull/101" },
            { type: "pr", label: "example-repo #102: HDR lighting", url: "https://github.com/demo/example-repo/pull/102" },
          ],
        },
      ],
      hot_areas: [
        { area: "src/OpenCw.Core/Rendering", count: 3, actors: ["alice", "bob"] },
        { area: "app/frontend/scripts", count: 2, actors: ["example-user"] },
      ],
      summary: { total: 2, high: 1, medium: 1, file: 1, subsystem: 1, agent: 0, open_prs: 2, active_goals: 2, recent_audit: 2 },
    },
    digest: {
      hours,
      generated_at: now,
      stats: { open_prs: 2, ready_prs: 1, active_goals: 2, done_goals: 1, recent_docs: 1, audit_events: 3 },
      shift: {
        overnight_summary: "Merged #101 and #102 review runs; cleared the red CI on main.",
        day_plan: "1. Ship the standup digest\n2. Triage the collision radar\n3. Close the Director Office shift card",
        shift_hours: hours,
        updated_by: "example-user",
        updated_at: Math.floor(now / 1000) - 3600,
        message_count: 14,
      },
      markdown: [
        `## Standup & Handoff Digest (Last ${hours}h)`,
        "",
        "| Metric | Count |",
        "| --- | ---: |",
        "| Open PRs | 2 (1 ready) |",
        "| Active Goals | 2 (1 completed) |",
        "| Docs Updated | 1 |",
        "| Audit Events | 3 |",
        "",
        "### Shift Report",
        "",
        "Merged #101 and #102 review runs; cleared the red CI on main.",
        "",
        "#### Workday plan",
        "1. Ship the standup digest",
        "2. Triage the collision radar",
        "3. Close the Director Office shift card",
        "",
        "### Pull Requests",
        "- **example-repo #101** (READY) -- Camera shake (`@alice`)",
        "- **example-repo #102** (OPEN) -- HDR lighting (`@bob`)",
      ].join("\n"),
    },
  };
}

async function apiMission(tab, hours) {
  const h = Number(hours) || 24;
  if (typeof DEMO !== "undefined" && DEMO) {
    return { ok: true, status: 200, body: mcDemoData(h) };
  }
  const q = `?tab=${encodeURIComponent(tab || "all")}&hours=${encodeURIComponent(h)}`;
  return call("/review/api/mission" + q);
}

async function apiMissionTrash(payload) {
  if (typeof DEMO !== "undefined" && DEMO) {
    if (MC.data && Array.isArray(MC.data.trash)) {
      MC.data.trash = MC.data.trash.filter(x => x.id !== payload.id);
    }
    return { ok: true, id: payload.id, action: payload.action };
  }
  return postJson("/review/api/mission/trash", payload, AbortSignal.timeout(30000));
}

async function mcWhoami() {
  if (DEMO) { CH.director = true; CH.owner = true; CH.me = "example-user"; CH.whoamiLoaded = true; return; }
  const r = await call("/review/api/chat?status=1");
  if (r.ok && r.body) {
    if (typeof r.body.director === "boolean") CH.director = r.body.director;
    if (typeof r.body.owner === "boolean") CH.owner = r.body.owner;
    if (r.body.me) CH.me = r.body.me;
  }
  CH.whoamiLoaded = true;
}

async function loadDirector() {
  if (!(typeof CH !== "undefined" && CH.director)) return;
  const seq = ++MC.seq;
  MC.loading = true;
  MC.error = "";
  paintMission();
  try {
    await Promise.all([apiDirectorDmRead(CH.directorDm.lastId), apiDirectorRulesLoad(), apiShiftReportLoad(12)]);
  } catch (e) {
    if (seq !== MC.seq) return;
    MC.error = "Could not load the Director Office: " + plain(e.message) + ".";
  } finally {
    if (seq === MC.seq) {
      MC.loading = false;
      paintMission();
    }
  }
}

async function loadMission(tab) {
  if ((tab || MC.sub) === "director") return loadDirector();
  const seq = ++MC.seq;
  MC.loading = true;
  MC.error = "";
  paintMission();
  try {
    const r = await apiMission(tab || MC.sub || "all", MC.hours);
    if (seq !== MC.seq) return;
    if (!r.ok || !r.body || typeof r.body !== "object") {
      throw new Error(r.status === 404 ? "this server does not expose /review/api/mission yet" : s(r.body && r.body.error) || "HTTP " + r.status);
    }
    MC.data = Object.assign({}, MC.data || {}, r.body);
    MC.error = "";
  } catch (e) {
    if (seq !== MC.seq) return;
    MC.error = "Could not load Mission Control: " + plain(e.message) + ".";
  } finally {
    if (seq === MC.seq) {
      MC.loading = false;
      paintMission();
    }
  }
}

async function mcTrashAction(action, id, title) {
  if (MC.busy.has(id)) return;
  if (action === "purge") {
    if (!mcIsOwner()) {
      toast("Only the server owner can permanently purge trash items.", "warn");
      return;
    }
    if (!confirm(`Permanently purge "${title || id}"? This cannot be undone.`)) return;
  }
  MC.busy.add(id);
  paintMission();
  try {
    await apiMissionTrash({ action, id });
    toast(action === "restore" ? `Restored "${title || id}".` : `Purged "${title || id}".`, "ok");
    await loadMission("trash");
  } catch (e) {
    toast(`Could not ${action}: ${plain(e.message)}.`, "bad");
  } finally {
    MC.busy.delete(id);
    paintMission();
  }
}

function mcCopyMarkdown(text, btn) {
  if (!navigator.clipboard || !navigator.clipboard.writeText) {
    toast("Clipboard is unavailable in this browser.", "warn");
    return;
  }
  navigator.clipboard.writeText(text).then(() => {
    const prev = btn.textContent;
    btn.textContent = "Copied";
    toast("Standup digest copied to clipboard.", "ok");
    setTimeout(() => { if (btn.isConnected) btn.textContent = prev; }, 1600);
  }).catch(() => toast("Could not copy to clipboard.", "bad"));
}

function mcActorBadge(name) {
  const clean = s(name).trim() || "unknown";
  return el("span", { class: "mc-actor" },
    el("span", { class: "mc-av", style: { background: avatarColor(clean) }, text: clean.slice(0, 1).toUpperCase(), "aria-hidden": "true" }),
    el("span", { class: "mc-actor-name", text: clean }));
}

function mcKindLabel(kind) {
  if (kind === "doc") return "Doc";
  if (kind === "goal") return "Goal";
  if (kind === "codegraph") return "Code Graph";
  return cap(s(kind) || "Item");
}

function renderMissionActivity() {
  const raw = Array.isArray(MC.data && MC.data.audit) ? MC.data.audit : [];
  const actors = [...new Set(raw.map(e => s(e.actor).trim()).filter(Boolean))].sort((a, b) => a.toLowerCase().localeCompare(b.toLowerCase()));
  const q = s(MC.q).trim().toLowerCase();

  const filtered = raw.filter(e => {
    if (MC.actor !== "all" && s(e.actor).trim() !== MC.actor) return false;
    if (MC.source !== "all" && s(e.source).toLowerCase() !== MC.source) return false;
    if (q) {
      const hay = `${s(e.actor)} ${s(e.action)} ${s(e.target)} ${s(e.summary)} ${s(e.source)}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });

  const actorSel = el("select", {
    class: "mc-sel",
    "aria-label": "Filter by actor",
    dataset: { fid: "mc-act-actor" },
    on: { change: e => { MC.actor = e.target.value; paintMission(); } },
  },
    el("option", { value: "all", text: "All actors" }),
    ...actors.map(a => el("option", { value: a, text: a })));
  actorSel.value = actors.includes(MC.actor) ? MC.actor : "all";

  const srcSel = el("select", {
    class: "mc-sel",
    "aria-label": "Filter by source",
    dataset: { fid: "mc-act-source" },
    on: { change: e => { MC.source = e.target.value; paintMission(); } },
  },
    el("option", { value: "all", text: "All sources" }),
    el("option", { value: "mcp", text: "MCP" }),
    el("option", { value: "dashboard", text: "Dashboard" }));
  srcSel.value = MC.source;

  const searchIn = el("input", {
    class: "mc-search",
    type: "search",
    value: MC.q,
    placeholder: "Search action, target, summary...",
    "aria-label": "Search activity feed",
    dataset: { fid: "mc-act-q" },
    on: { input: e => { MC.q = e.target.value; paintMission(); } },
  });

  const filters = el("div", { class: "mc-filters" },
    searchIn,
    actorSel,
    srcSel,
    el("span", { class: "mc-count", text: `${filtered.length} of ${raw.length} events` }));

  if (!filtered.length) {
    return el("div", { class: "mc-section" },
      filters,
      el("div", { class: "mc-empty", text: raw.length ? "No activity entries match the current filters." : "No audit activity recorded yet." }));
  }

  const rows = filtered.map(ev => {
    const ms = toMs(ev.ts);
    const src = s(ev.source).toLowerCase() === "dashboard" ? "dashboard" : "mcp";
    return el("article", { class: "mc-row" + (ev.refused ? " is-refused" : "") },
      el("div", { class: "mc-row-head" },
        mcActorBadge(ev.actor),
        el("span", { class: "mc-pill is-" + src, text: src === "mcp" ? "MCP" : "Dashboard" }),
        el("code", { class: "mc-action", text: s(ev.action) || "action" }),
        ev.refused ? el("span", { class: "mc-pill is-refused", text: "Refused" }) : null,
        el("time", { class: "mc-time", title: full(ms), text: rel(ms) })),
      el("div", { class: "mc-row-body" },
        ev.target ? el("code", { class: "mc-target", text: s(ev.target) }) : null,
        ev.summary ? el("span", { class: "mc-summary", text: s(ev.summary) }) : null));
  });

  return el("div", { class: "mc-section" }, filters, el("div", { class: "mc-list" }, ...rows));
}

function renderMissionTrash() {
  const raw = Array.isArray(MC.data && MC.data.trash) ? MC.data.trash : [];
  const owner = mcIsOwner();
  const filtered = MC.trashKind === "all" ? raw : raw.filter(x => s(x.kind).toLowerCase() === MC.trashKind);

  const kindBar = el("div", { class: "mc-filters" },
    el("div", { class: "mc-fpills", role: "group", "aria-label": "Filter trash by type" },
      ...MC_TRASH_KINDS.map(k => el("button", {
        class: "mc-fpill",
        type: "button",
        "aria-pressed": String(MC.trashKind === k.id),
        dataset: { fid: "mc-tr-kind-" + k.id },
        text: k.label,
        on: { click: () => { MC.trashKind = k.id; paintMission(); } },
      }))),
    el("span", { class: "mc-count", text: `${filtered.length} item${filtered.length === 1 ? "" : "s"} (30-day retention)` }));

  if (!filtered.length) {
    return el("div", { class: "mc-section" },
      kindBar,
      el("div", { class: "mc-empty", text: raw.length ? "No deleted items of this type." : "Trash bin is empty." }));
  }

  const cards = filtered.map(item => {
    const busy = MC.busy.has(item.id);
    const delMs = toMs(item.deleted_at);
    const days = typeof item.days_remaining === "number"
      ? item.days_remaining
      : Math.max(0, Math.ceil((toMs(item.expires_at) - Date.now()) / 86400000));
    const urgent = days <= 5;
    return el("article", { class: "mc-card mc-trash-card" },
      el("div", { class: "mc-trash-main" },
        el("div", { class: "mc-trash-top" },
          el("span", { class: "mc-pill is-kind", text: mcKindLabel(item.kind) }),
          el("strong", { class: "mc-trash-title", text: s(item.title) || s(item.item_id) }),
          el("span", { class: "mc-pill " + (urgent ? "is-warn" : "is-neu"), text: `${days}d left` })),
        el("div", { class: "mc-trash-meta" },
          el("code", { class: "mc-target", text: s(item.item_id) }),
          item.deleted_by ? el("span", { text: "Deleted by " + s(item.deleted_by) }) : null,
          el("span", { title: full(delMs), text: "Deleted " + rel(delMs) }))),
      el("div", { class: "mc-trash-actions" },
        el("button", {
          class: "btn sm primary",
          type: "button",
          disabled: busy,
          dataset: { fid: "mc-restore-" + item.id },
          text: busy ? "Working..." : "Restore",
          on: { click: () => mcTrashAction("restore", item.id, item.title) },
        }),
        owner ? el("button", {
          class: "btn sm mc-danger",
          type: "button",
          disabled: busy,
          dataset: { fid: "mc-purge-" + item.id },
          text: "Purge",
          on: { click: () => mcTrashAction("purge", item.id, item.title) },
        }) : null));
  });

  return el("div", { class: "mc-section" }, kindBar, el("div", { class: "mc-list" }, ...cards));
}

function renderMissionRadar() {
  const radar = (MC.data && MC.data.radar && typeof MC.data.radar === "object") ? MC.data.radar : {};
  const collisions = Array.isArray(radar.collisions) ? radar.collisions : [];
  const hotAreas = Array.isArray(radar.hot_areas) ? radar.hot_areas : [];
  const sum = radar.summary && typeof radar.summary === "object" ? radar.summary : {};

  const metrics = el("div", { class: "mc-metrics" },
    el("div", { class: "ws-metric" + ((sum.total || collisions.length) ? " is-bad" : " is-ok") },
      el("span", { text: "Total Collisions" }),
      el("span", { class: "ws-value", text: String(sum.total ?? collisions.length) })),
    el("div", { class: "ws-metric" + (sum.high ? " is-bad" : "") },
      el("span", { text: "High Severity" }),
      el("span", { class: "ws-value", text: String(sum.high ?? collisions.filter(c => c.severity === "high").length) })),
    el("div", { class: "ws-metric" },
      el("span", { text: "Medium Severity" }),
      el("span", { class: "ws-value", text: String(sum.medium ?? collisions.filter(c => c.severity === "medium").length) })),
    el("div", { class: "ws-metric" },
      el("span", { text: "Hot Areas" }),
      el("span", { class: "ws-value", text: String(hotAreas.length) })));

  const maxCount = Math.max(1, ...hotAreas.map(h => Number(h.count) || 0));
  const hotBar = hotAreas.length
    ? el("section", { class: "mc-card mc-hot-card", "aria-label": "Hot areas" },
        el("div", { class: "mc-card-head" },
          el("h3", { text: "Hot Areas" }),
          el("span", { class: "mc-count", text: "Most active subsystems across open PRs, goals, and recent writes" })),
        el("div", { class: "mc-hot-list" },
          ...hotAreas.map(h => {
            const pct = Math.max(8, Math.round(((Number(h.count) || 0) / maxCount) * 100));
            return el("div", { class: "mc-hot-row" },
              el("div", { class: "mc-hot-top" },
                el("code", { class: "mc-path", text: s(h.area) }),
                el("span", { class: "mc-hot-meta", text: `${h.count} touch${h.count === 1 ? "" : "es"}` + (Array.isArray(h.actors) && h.actors.length ? " -- " + h.actors.join(", ") : "") })),
              el("div", { class: "mc-hot-track", "aria-hidden": "true" },
                el("span", { class: "mc-hot-fill", style: { width: pct + "%" } })));
          })))
    : null;

  const colList = !collisions.length
    ? el("div", { class: "mc-empty", text: "No overlapping files or subsystems detected across open PRs, active goals, and recent agent writes." })
    : el("div", { class: "mc-list" },
        ...collisions.map(c => {
          const sev = s(c.severity).toLowerCase() === "high" ? "high" : "medium";
          const kind = c.kind === "file" ? "Same File" : c.kind === "agent" ? "Agent Overlap" : "Same Subsystem";
          const actors = Array.isArray(c.actors) ? c.actors : [];
          const items = Array.isArray(c.items) ? c.items : [];
          const whoHeadline = actors.length >= 2 ? actors.map(a => "@" + a).join(" vs ") : actors.length === 1 ? "@" + actors[0] + " (self-overlap)" : "Multiple items";
          return el("article", { class: "mc-card mc-col-card is-" + sev },
            el("div", { class: "mc-col-top" },
              el("span", { class: "mc-pill is-sev-" + sev, text: sev === "high" ? "High Risk" : "Medium Risk" }),
              el("span", { class: "mc-pill is-neu", text: kind }),
              el("strong", { class: "mc-col-who", text: whoHeadline }),
              el("span", { class: "mc-lbl", text: "in" }),
              el("code", { class: "mc-path", text: s(c.path) })),
            c.reason ? el("p", { class: "mc-col-reason", text: s(c.reason) }) : null,
            items.length ? el("div", { class: "mc-col-rows" },
              ...items.map(it => {
                const href = s(it.url);
                const typeLbl = s(it.type || "pr").toUpperCase();
                const who = s(it.actor);
                const files = Array.isArray(it.files) ? it.files : [];
                const linkEl = href.startsWith("#")
                  ? el("a", { class: "mc-col-link", href, text: s(it.label) })
                  : safeUrl(href)
                    ? el("a", { class: "mc-col-link", href: safeUrl(href), target: "_blank", rel: "noopener noreferrer", text: s(it.label) })
                    : el("span", { class: "mc-col-link", text: s(it.label) });
                return el("div", { class: "mc-col-row" },
                  el("span", { class: "mc-chip is-type-" + s(it.type || "pr").toLowerCase(), text: typeLbl }),
                  who ? mcActorBadge(who) : null,
                  linkEl,
                  files.length ? el("span", { class: "mc-col-files", text: files.slice(0, 3).join(", ") + (files.length > 3 ? ` (+${files.length - 3})` : "") }) : null);
              })) : null);
        }));

  const activeWork = Array.isArray(radar.active_work) ? radar.active_work : [];
  const workSection = activeWork.length
    ? el("section", { class: "mc-card mc-work-card", "aria-label": "Who is touching what" },
        el("div", { class: "mc-card-head" },
          el("h3", { text: "Who's Touching What Right Now" }),
          el("span", { class: "mc-count", text: `${activeWork.length} active dev/agent${activeWork.length === 1 ? "" : "s"}` })),
        el("div", { class: "mc-work-grid" },
          ...activeWork.map(w => el("div", { class: "mc-work-item" },
            el("div", { class: "mc-work-head" },
              mcActorBadge(w.actor),
              el("span", { class: "mc-count", text: `${(w.prs || []).length} PRs · ${(w.goals || []).length} goals` + (w.recent_writes ? ` · ${w.recent_writes} MCP writes` : "") })),
            ...(w.prs || []).slice(0, 5).map(p => el("div", { class: "mc-work-pr" },
              safeUrl(p.url)
                ? el("a", { href: safeUrl(p.url), target: "_blank", rel: "noopener noreferrer", text: s(p.label) })
                : el("span", { text: s(p.label) }),
              el("span", { class: "mc-count", text: p.file_count ? `${p.file_count} files` + ((p.areas || []).length ? " · " + p.areas.slice(0, 2).join(", ") : "") : "0 files" }))),
            ...(w.goals || []).slice(0, 3).map(g => el("div", { class: "mc-work-goal" },
              el("a", { href: s(g.url) || "#goals", text: "Goal: " + s(g.label) })))))))
    : null;

  return el("div", { class: "mc-section" }, metrics, colList, hotBar, workSection);
}

function renderMissionDigest() {
  const dig = (MC.data && MC.data.digest && typeof MC.data.digest === "object") ? MC.data.digest : {};
  const stats = (dig.stats && typeof dig.stats === "object") ? dig.stats : {};
  const md = s(dig.markdown);

  const controls = el("div", { class: "mc-filters" },
    el("div", { class: "mc-fpills", role: "group", "aria-label": "Digest timeframe" },
      ...MC_HOURS.map(opt => el("button", {
        class: "mc-fpill",
        type: "button",
        "aria-pressed": String(MC.hours === opt.h),
        dataset: { fid: "mc-dig-h-" + opt.h },
        text: opt.label,
        on: { click: () => { if (MC.hours !== opt.h) { MC.hours = opt.h; loadMission("digest"); } } },
      }))),
    el("div", { class: "mc-dig-actions" },
      el("a", { class: "btn sm", href: "/review/api/report/html", target: "_blank", rel: "noopener noreferrer", text: "Open Focus Report" }),
      el("a", { class: "btn sm", href: "/review/api/report/html?download=1", text: "Download HTML" }),
      el("button", {
        class: "btn sm",
        type: "button",
        dataset: { fid: "mc-dig-raw" },
        text: MC.rawMd ? "Rendered Preview" : "Raw Markdown",
        on: { click: () => { MC.rawMd = !MC.rawMd; paintMission(); } },
      }),
      el("button", {
        class: "btn sm primary",
        type: "button",
        disabled: !md,
        dataset: { fid: "mc-dig-copy" },
        text: "Copy Markdown",
        on: { click: e => mcCopyMarkdown(md, e.currentTarget) },
      })));

  const statRow = el("div", { class: "mc-metrics mc-metrics-6" },
    el("div", { class: "ws-metric" }, el("span", { text: "Open PRs" }), el("span", { class: "ws-value", text: String(stats.open_prs ?? 0) })),
    el("div", { class: "ws-metric is-ok" }, el("span", { text: "Ready PRs" }), el("span", { class: "ws-value", text: String(stats.ready_prs ?? 0) })),
    el("div", { class: "ws-metric" }, el("span", { text: "Active Goals" }), el("span", { class: "ws-value", text: String(stats.active_goals ?? 0) })),
    el("div", { class: "ws-metric is-ok" }, el("span", { text: "Done Goals" }), el("span", { class: "ws-value", text: String(stats.done_goals ?? 0) })),
    el("div", { class: "ws-metric" }, el("span", { text: "Recent Docs" }), el("span", { class: "ws-value", text: String(stats.recent_docs ?? 0) })),
    el("div", { class: "ws-metric" }, el("span", { text: "Audit Events" }), el("span", { class: "ws-value", text: String(stats.audit_events ?? 0) })));

  const shift = (dig.shift && typeof dig.shift === "object") ? dig.shift : null;
  const canEditShift = !!(shift && typeof CH !== "undefined" && CH.director);
  const shiftForm = canEditShift ? el("form", { class: "mc-card mc-shift", on: { submit: async e => {
    e.preventDefault();
    const f = e.currentTarget;
    const save = button => { if (button) { button.disabled = true; button.textContent = "Saving…"; } };
    save(f.querySelector("button[type=submit]"));
    if (typeof DEMO !== "undefined" && DEMO) {
      const cur = (MC.data.digest && MC.data.digest.shift) || {};
      Object.assign(cur, {
        overnight_summary: f.overnight.value,
        day_plan: f.plan.value,
        shift_hours: Number(f.hours.value || 12),
        updated_by: CH.me || "director",
        updated_at: Math.floor(Date.now() / 1000),
      });
      MC.data.digest.shift = cur;
      toast("Shift report saved.", "ok");
      paintMission();
      return;
    }
    try {
      await postJson("/review/api/chat/shift-report", {
        overnight_summary: f.overnight.value,
        day_plan: f.plan.value,
        shift_hours: Number(f.hours.value || 12),
      }, AbortSignal.timeout(30000));
      toast("Shift report saved.", "ok");
      await loadMission("digest");
    } catch (err) {
      toast("Could not save the shift report: " + plain(err.message) + ".", "bad");
      paintMission();
    }
  } } },
    el("div", { class: "mc-shift-head" },
      el("strong", { text: "Shift Report" }),
      el("span", { class: "mc-sub", text: `${shift.updated_at ? `Updated ${rel(toMs(shift.updated_at))} by ${shift.updated_by || "the director"}` : "Not written yet"} · this is the report at the top of the digest below` })),
    el("div", { class: "mc-shift-cols" },
      el("label", { class: "mc-shift-field" },
        el("span", { text: "Overnight work summary (Markdown)" }),
        el("textarea", { name: "overnight", rows: 6, placeholder: "What was worked on overnight, PRs merged, blockers resolved…", value: shift.overnight_summary || "" })),
      el("label", { class: "mc-shift-field" },
        el("span", { text: "Workday plan (Markdown)" }),
        el("textarea", { name: "plan", rows: 6, placeholder: "Hour-by-hour or priority plan for the shift…", value: shift.day_plan || "" }))),
    el("div", { class: "mc-shift-foot" },
      el("label", null, "Window (hours):",
        el("input", { name: "hours", type: "number", min: 1, max: 72, value: String(shift.shift_hours || MC.hours) })),
      el("button", { class: "btn sm primary", type: "submit", text: "Save shift report" }))) : null;

  let preview;
  if (!md) {
    preview = el("div", { class: "mc-empty", text: MC.loading ? "Generating standup digest..." : "No digest content available." });
  } else if (MC.rawMd) {
    preview = el("pre", { class: "mc-raw-md" }, el("code", { text: md }));
  } else if (typeof renderMarkdown === "function") {
    preview = el("div", { class: "mc-card mc-md-preview" }, renderMarkdown(md));
  } else {
    preview = el("pre", { class: "mc-raw-md" }, el("code", { text: md }));
  }

  return el("div", { class: "mc-section" }, controls, statRow, shiftForm, preview);
}

function paintMission() {
  MC.root = MC.root || $("#mission");
  if (!MC.root || MC.root.hidden) return;
  const had = document.activeElement && MC.root.contains(document.activeElement) ? document.activeElement : null;

  const tabs = typeof tabStrip === "function"
    ? tabStrip("Mission Control sections", mcTabs(), MC.sub, x => subHash("mission", x.id))
    : el("nav", { class: "sptabs", "aria-label": "Mission Control sections" },
        ...mcTabs().map(x => el("a", {
          href: subHash("mission", x.id),
          "aria-current": x.id === MC.sub ? "page" : null,
          dataset: { fid: "tab-" + x.id },
          text: x.title,
        })));

  // Ensure clicking a tab works even before hash routing is wired externally.
  for (const a of tabs.querySelectorAll("a")) {
    a.addEventListener("click", e => {
      const targetSub = a.dataset.fid ? a.dataset.fid.replace(/^tab-/, "") : "";
      if (targetSub && mcValidSub(targetSub) !== MC.sub) {
        MC.sub = mcValidSub(targetSub);
        loadMission(MC.sub);
      }
    });
  }

  const body = MC.loading && !MC.data
    ? el("p", { class: "mc-empty", text: "Loading Mission Control..." })
    : MC.sub === "director"
      ? paintDirectorOffice()
      : MC.sub === "trash"
        ? renderMissionTrash()
      : MC.sub === "radar"
        ? renderMissionRadar()
        : MC.sub === "digest"
          ? renderMissionDigest()
          : renderMissionActivity();

  const heading = typeof workspaceHeading === "function"
    ? workspaceHeading(
        "Mission Control",
        "mcTitle",
        "Director Office, audit trail, soft-delete trash bin, multi-agent collision radar, and standup digest.",
        el("button", { class: "btn", type: "button", disabled: MC.loading, dataset: { fid: "mcrefresh" }, text: MC.loading ? "Refreshing..." : "Refresh", on: { click: () => loadMission(MC.sub) } }),
        el("button", { class: "btn", type: "button", dataset: { fid: "mcback" }, text: "Back", on: { click: leavePage } }))
    : el("div", { class: "ws-hero" },
        el("div", { class: "ws-intro" }, el("h2", { id: "mcTitle", tabindex: -1, text: "Mission Control" })),
        el("div", { class: "ws-actions" },
          el("button", { class: "btn", type: "button", disabled: MC.loading, dataset: { fid: "mcrefresh" }, text: MC.loading ? "Refreshing..." : "Refresh", on: { click: () => loadMission(MC.sub) } }),
          el("button", { class: "btn", type: "button", dataset: { fid: "mcback" }, text: "Back", on: { click: leavePage } })));

  put(MC.root, el("div", { class: "mc-shell" },
    heading,
    el("div", { class: "mc-tabs-row" }, tabs),
    MC.error ? el("div", { class: "callout warn", role: "alert" },
      MC.error + " ",
      el("button", { class: "btn sm", type: "button", dataset: { fid: "mcretry" }, text: "Try again", on: { click: () => loadMission(MC.sub) } })) : null,
    body));

  if (had && had.dataset && had.dataset.fid) {
    const same = MC.root.querySelector(`[data-fid="${CSS.escape(had.dataset.fid)}"]`);
    if (same) {
      same.focus({ preventScroll: true });
      if (typeof had.selectionStart === "number" && same.value === had.value) {
        same.setSelectionRange(had.selectionStart, had.selectionEnd);
      }
    }
  }
}

function hideMissionPage() {
  MC.root = MC.root || $("#mission");
  MC.btn = MC.btn || $("#missionBtn");
  if (MC.root) MC.root.hidden = true;
  if (MC.btn) MC.btn.setAttribute("aria-pressed", "false");
  MC.open = false;
  if (typeof route === "function" && route().page === "mission") {
    history.replaceState(null, "", location.pathname + location.search);
  }
}

function openMission(sub) {
  MC.root = MC.root || $("#mission");
  MC.btn = MC.btn || $("#missionBtn");
  if (!MC.root) return;
  const nextSub = mcValidSub(sub);
  const alreadyOpen = !MC.root.hidden && MC.open;
  MC.sub = nextSub;
  if (alreadyOpen) {
    paintMission();
    loadMission(nextSub);
    return;
  }
  if (typeof closeEffortMenu === "function") closeEffortMenu(false);
  if (S.drawer && typeof closeDrawer === "function") closeDrawer();
  MC.prevHist = typeof H !== "undefined" ? !!H.on : false;
  if (typeof H !== "undefined" && H.on) {
    if (typeof closeHist === "function") closeHist();
    if (H.bar) H.bar.hidden = true;
    if (H.wrap) H.wrap.hidden = true;
  }
  for (const id of ["notices", "stats"]) {
    const n = document.getElementById(id);
    if (n) n.hidden = true;
  }
  const tb = document.querySelector(".toolbar:not(#histbar)");
  if (tb) tb.hidden = true;
  const tw = $("#tablewrap");
  if (tw) tw.hidden = true;
  MC.root.hidden = false;
  MC.open = true;
  if (MC.btn) MC.btn.setAttribute("aria-pressed", "true");
  paintMission();
  loadMission(nextSub);
  if (!CH.whoamiLoaded) mcWhoami().then(() => {
    paintMission();
    if (typeof route === "function" && route().sub === "director") openMission("director");
  });
  MC.root.scrollTop = 0;
  const h = MC.root.querySelector("h2");
  if (h) h.focus();
}

function closeMission(restore) {
  MC.root = MC.root || $("#mission");
  MC.btn = MC.btn || $("#missionBtn");
  if (!MC.root || MC.root.hidden) return;
  hideMissionPage();
  if (typeof showHistory === "function") showHistory(MC.prevHist);
  if (restore && MC.btn) MC.btn.focus();
}
