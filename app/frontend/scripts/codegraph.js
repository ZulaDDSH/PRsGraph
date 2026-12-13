// Interactive Code Graph viewer (Canvas2D + Inspector): used on #codegraphs and in the PR review drawer.
const RG_FAMILIES = [
  ["folder", "Folders"],
  ["file", "Files"],
  ["type", "Classes & types"],
  ["func", "Functions & methods"],
  ["value", "Values & imports"],
  ["outside", "Outside scope"],
];
const RG_TYPES = new Map([
  ["file", "file"],
  ...["class", "struct", "interface", "trait", "protocol", "enum", "type_alias", "namespace", "module", "union", "component"].map(k => [k, "type"]),
  ...["function", "method", "route"].map(k => [k, "func"]),
]);
const rgFamily = n => (n.kind === "symbol" ? RG_TYPES.get(n.type) || "value" : n.kind);

const RG_LINKS = [
  ["inherits", "Inherits", ["extends", "implements", "overrides"]],
  ["calls", "Calls", ["calls", "calls_unique", "instantiates"]],
  ["imports", "Imports", ["imports", "exports", "compiler_ref"]],
  ["uses", "Uses", []],
  ["contains", "Contains", ["contains"]],
];
const RG_DENSE = 120;

function rgFmt(n) {
  const v = Number(n) || 0;
  if (v >= 1000000) return (v / 1000000).toFixed(1).replace(/\.0$/, "") + "M";
  if (v >= 1000) return (v / 1000).toFixed(v >= 10000 ? 0 : 1).replace(/\.0$/, "") + "k";
  return String(v);
}

function rgAbout(n) {
  if (n.kind === "outside") return n.outsideKind === "folder" ? "External module" : "External file";
  if (n.kind === "symbol") return s(n.type || "symbol").replace(/_/g, " ");
  const parts = [];
  if (n.files) parts.push(`${rgFmt(n.files)} ${n.files === 1 ? "file" : "files"}`);
  if (n.symbols) parts.push(`${rgFmt(n.symbols)} symbols`);
  if (!parts.length && n.internal) parts.push(`${rgFmt(n.internal)} internal`);
  return parts.join(" · ") || n.kind;
}

const RG_BADGE_LABEL = {
  folder: "MODULE",
  file: "FILE",
  type: "CLASS",
  func: "FUNC",
  value: "VALUE",
  outside: "EXTERNAL",
};

const RG_EDGE_VERB = {
  calls: "calls",
  calls_unique: "calls",
  imports: "imports",
  compiler_ref: "imports",
  inherits: "inherits",
  uses: "uses",
  contains: "contains",
};

const RG_AUDIT_DEFS = {
  flat: {
    label: "Flat folders",
    what: "A folder with 15+ files sitting directly inside it with no sub-folders. Makes navigation messy and bloats diffs.",
    fix: "De-flatten by grouping related files into domain sub-folders.",
  },
  cycles: {
    label: "Cycles / Loopbacks",
    what: "Two folders or files with structural import/inheritance or high-confidence unique symbol calls in both directions (A → B and B → A). Filters ambiguous generic method names (Load, Update, Build, Init), C++ src/include pairs, and tests.",
    fix: "Extract shared types or interfaces into a lower-level module so dependencies flow one way.",
  },
  god: {
    label: "God files",
    what: "A non-generated file with 80+ symbols or 20+ outbound dependencies (measured by what it depends on, so core shared types with high fan-in are not flagged).",
    fix: "Split by responsibility into smaller, single-purpose files.",
  },
  tangled: {
    label: "Cross-module tangles",
    what: "A non-generated file reaching outward into 4+ different folders across the repo (outbound boundary sprawl, excluding high-fan-in core types).",
    fix: "Route cross-module calls through a single interface or facade.",
  },
  orphans: {
    label: "Isolated files",
    what: "A non-generated source file with 0 inbound and 0 outbound cross-file links inside this repo (excludes .inc shards, tests, tools, scripts, and CLI/worker entrypoints).",
    fix: "Verify external consumers (e.g. sibling repos like probes) or runtime/build entrypoints before deleting.",
  },
};

function rgBuildAuditMarkdown(d, title, scopeStr) {
  const sum = d.summary || {};
  const today = new Date().toISOString().slice(0, 10);
  const lines = [
    `# Code Health Audit — ${title}`,
    "",
    `- **Generated:** ${today}`,
    `- **Scope:** \`${scopeStr || "(entire repository)"}\``,
    `- **Indexed:** ${sum.files || 0} files · ${sum.symbols || 0} symbols`,
    "",
    "## Summary & Definitions",
    "",
    "| Category | Count | What it means | Recommended fix |",
    "| :--- | ---: | :--- | :--- |",
    `| **Files in cycles / Clusters** | ${sum.files_in_cycles || 0} / ${sum.cycle_clusters || 0} | Files participating in multi-file circular dependency loops (Tarjan SCC). | Break the cycle by extracting shared interfaces/DTOs into a lower leaf layer. |`,
    `| **Cycles (Folder / File pairs)** | ${sum.folder_cycles || 0} / ${sum.file_cycles || 0} | ${RG_AUDIT_DEFS.cycles.what} | ${RG_AUDIT_DEFS.cycles.fix} |`,
    `| **God files** | ${sum.god_files || 0} | ${RG_AUDIT_DEFS.god.what} | ${RG_AUDIT_DEFS.god.fix} |`,
    `| **Cross-module tangles** | ${sum.tangled_files || 0} | ${RG_AUDIT_DEFS.tangled.what} | ${RG_AUDIT_DEFS.tangled.fix} |`,
    `| **Flat folders** | ${sum.flat_folders || 0} | ${RG_AUDIT_DEFS.flat.what} | ${RG_AUDIT_DEFS.flat.fix} |`,
    `| **Isolated files** | ${sum.orphan_files || 0} | ${RG_AUDIT_DEFS.orphans.what} | ${RG_AUDIT_DEFS.orphans.fix} |`,
    "",
  ];
  const addSec = (heading, items, fmt) => {
    lines.push(`## ${heading}`, "");
    if (!items || !items.length) { lines.push("_None found in this scope._", ""); return; }
    items.forEach((item, idx) => lines.push(`${idx + 1}. ${fmt(item)}`));
    lines.push("");
  };
  addSec("Ranked Spaghetti Hotspots (Worst Offenders)", d.spaghetti_hotspots, h => `\`${h.path}\` — **score ${h.score}** (${(h.reasons || []).join(", ")}; ${h.symbols} symbols, ${h.peers} connected files)`);
  addSec("Multi-File Cycle Clusters (Tarjan SCC)", d.spaghetti_clusters, c => `**${c.size} files, ${c.edges} cycle edges**: ${(c.files || []).map(x => "`" + x + "`").join(", ")}${c.total_files > (c.files || []).length ? ` (+${c.total_files - c.files.length} more)` : ""}`);
  addSec("Folder-Level Circular Dependencies (Loopbacks)", d.folder_cycles, c => `\`${c.a}\` ⇄ \`${c.b}\` — **${c.a_to_b}** forward / **${c.b_to_a}** reverse`);
  addSec("Top File-Level Circular Dependencies", d.file_cycles, c => `\`${c.a}\` ⇄ \`${c.b}\` — **${c.a_to_b}** / **${c.b_to_a}**`);
  addSec("Top God Files (Split Candidates)", d.god_files, f => `\`${f.path}\` — **${f.symbols} symbols**, **${f.peers} connected files** (${f.outbound} out / ${f.inbound} in)`);
  addSec("Top Cross-Module Tangled Files", d.tangled_files, f => `\`${f.path}\` — touches **${f.folders} folders** (${f.peers} files): ${(f.top_folders || []).map(x => "`" + x + "`").join(", ")}`);
  addSec("Isolated / Potentially Dead Files", d.orphan_files, f => `\`${f.path}\` — ${f.symbols} symbols, 0 cross-file links`);
  return lines.join("\n");
}

function rgTheme() {
  const cs = getComputedStyle(document.documentElement);
  const dark = document.documentElement.dataset.theme === "dark" ||
    (document.documentElement.dataset.theme !== "light" && matchMedia("(prefers-color-scheme: dark)").matches);
  const v = (name, fb) => (cs.getPropertyValue(name) || "").trim() || fb;
  const pal = {
    folder: v("--brass", dark ? "#fbbf24" : "#b45309"),
    file: v("--signal", dark ? "#60a5fa" : "#2563eb"),
    type: dark ? "#a78bfa" : "#7c3aed",
    func: v("--moss", dark ? "#4ade80" : "#15803d"),
    value: dark ? "#2dd4bf" : "#0f766e",
    outside: v("--neu", dark ? "#94a3b8" : "#475569"),
  };
  const edgePal = {
    inherits: pal.type,
    calls: pal.func,
    imports: pal.folder,
    uses: pal.file,
    contains: pal.outside,
  };
  return {
    dark,
    bg: dark ? "#090d16" : "#f8fafc",
    grid: dark ? "rgba(148,163,184,0.11)" : "rgba(15,23,42,0.08)",
    card: dark ? "#121a2a" : "#ffffff",
    cardHover: dark ? "#192438" : "#f1f5f9",
    cardSel: dark ? "#1a2847" : "#eff6ff",
    border: dark ? "#263349" : "#cbd5e1",
    ink: v("--ink", dark ? "#f1f5f9" : "#0f172a"),
    mute: v("--mute", dark ? "#94a3b8" : "#475569"),
    accent: pal.file,
    pillBg: dark ? "#0d1422" : "#ffffff",
    headBg: dark ? "#182338" : "#f1f5f9",
    rowLine: dark ? "rgba(148,163,184,0.12)" : "rgba(15,23,42,0.09)",
    loopColor: dark ? "#f87171" : "#dc2626",
    colHeadBg: dark ? "rgba(24,35,56,0.82)" : "rgba(241,245,249,0.92)",
    colHeadBorder: dark ? "rgba(148,163,184,0.2)" : "rgba(15,23,42,0.12)",
    pal,
    edgePal,
  };
}

function rgLinkFamily(kind) {
  for (const [fam, , kinds] of RG_LINKS) if (kinds.includes(kind)) return fam;
  return "uses";
}

// Aggregate raw links into directed pair edges with per-family breakdown.
function rgBuildEdges(rawLinks, activeEdgeFams) {
  const pairs = new Map();
  for (const link of rawLinks || []) {
    if (!link || link.source === link.target) continue;
    const fam = rgLinkFamily(link.kind);
    if (activeEdgeFams && !activeEdgeFams.has(fam)) continue;
    const key = link.source + "\n" + link.target;
    let entry = pairs.get(key);
    if (!entry) {
      entry = { source: link.source, target: link.target, count: 0, byFam: new Map(), kinds: [] };
      pairs.set(key, entry);
    }
    const c = Number(link.count) || 1;
    entry.count += c;
    entry.byFam.set(fam, (entry.byFam.get(fam) || 0) + c);
    entry.kinds.push({ kind: link.kind, family: fam, count: c });
  }
  const famOrder = new Map(RG_LINKS.map(([f], i) => [f, i]));
  const out = [];
  for (const e of pairs.values()) {
    let bestFam = "uses", bestCount = -1, bestRank = 999;
    for (const [fam, cnt] of e.byFam.entries()) {
      const rank = famOrder.get(fam) ?? 999;
      if (cnt > bestCount || (cnt === bestCount && rank < bestRank)) { bestCount = cnt; bestFam = fam; bestRank = rank; }
    }
    const revEntry = pairs.get(e.target + "\n" + e.source);
    const rev = !!revEntry;
    // Only the weaker reverse direction of a bidirectional pair is a true "loopback" edge;
    // the dominant direction stays a primary forward flow edge.
    const isMinorReverse = rev && (e.count < revEntry.count || (e.count === revEntry.count && e.source > e.target));
    e.kinds.sort((a, b) => b.count - a.count);
    out.push({
      id: e.source + "->" + e.target,
      source: e.source,
      target: e.target,
      count: e.count,
      family: bestFam,
      kinds: e.kinds,
      bidirectional: rev,
      isMinorReverse,
      curveDir: rev ? (e.source < e.target ? 1 : -1) : 0,
    });
  }
  out.sort((a, b) => b.count - a.count);
  return out;
}

// Build per-table input/output rows and port offsets so wires plug directly into named rows on each card.
function rgBuildTableRows(nodes, edges) {
  const byId = new Map(nodes.map(n => [n.id, n]));
  const compact = nodes.length > 45;
  const maxRows = compact ? 0 : (nodes.length <= 12 ? 5 : 3);
  const headH = compact ? 42 : 48;
  const rowH = 22;
  const footH = 22;

  for (const n of nodes) {
    n._compact = compact;
    n._headH = headH;
    n._rowH = rowH;
    n._inRows = [];
    n._outRows = [];
    n._inMore = 0;
    n._outMore = 0;
    n._inPorts = new Map();
    n._outPorts = new Map();
    n._hasFooter = false;

    if (compact) {
      n.w = 176;
      n.h = headH;
      continue;
    }

    const ins = edges.filter(e => e.target === n.id).sort((a, b) => b.count - a.count);
    const outs = edges.filter(e => e.source === n.id).sort((a, b) => b.count - a.count);
    n._inRows = ins.slice(0, maxRows).map(e => ({
      edgeId: e.id,
      peerId: e.source,
      peerName: (byId.get(e.source)?.name) || e.source,
      count: e.count,
      family: e.family,
      loopback: e.isMinorReverse,
    }));
    n._inMore = Math.max(0, ins.length - n._inRows.length);

    n._outRows = outs.slice(0, maxRows).map(e => ({
      edgeId: e.id,
      peerId: e.target,
      peerName: (byId.get(e.target)?.name) || e.target,
      count: e.count,
      family: e.family,
      loopback: e.isMinorReverse,
    }));
    n._outMore = Math.max(0, outs.length - n._outRows.length);

    const hasChildren = Array.isArray(n.children) && n.children.length > 0;
    n._hasFooter = hasChildren;

    const totalRows = n._inRows.length + (n._inMore ? 1 : 0) + n._outRows.length + (n._outMore ? 1 : 0);
    const bodyH = totalRows > 0 ? totalRows * rowH + 6 : 22;
    n.w = 248;
    n.h = headH + bodyH + (n._hasFooter ? footH : 4);

    // Record exact Y offset (relative to card top) for each edge's port dot
    let curY = headH + 3;
    for (const r of n._inRows) {
      r.y = curY + rowH / 2;
      n._inPorts.set(r.edgeId, r.y);
      curY += rowH;
    }
    if (n._inMore) {
      const moreY = curY + rowH / 2;
      for (const e of ins.slice(maxRows)) n._inPorts.set(e.id, moreY);
      curY += rowH;
    }
    for (const r of n._outRows) {
      r.y = curY + rowH / 2;
      n._outPorts.set(r.edgeId, r.y);
      curY += rowH;
    }
    if (n._outMore) {
      const moreY = curY + rowH / 2;
      for (const e of outs.slice(maxRows)) n._outPorts.set(e.id, moreY);
      curY += rowH;
    }
  }
}

// Tarjan strongly connected components: finds true dependency cycles (SCC size >= 2).
function rgTarjanSCC(nodeIds, edges) {
  const adj = new Map();
  for (const id of nodeIds) adj.set(id, []);
  for (const e of edges) {
    if (adj.has(e.source) && adj.has(e.target) && e.source !== e.target) adj.get(e.source).push(e.target);
  }
  let idx = 0;
  const index = new Map(), low = new Map(), onStack = new Set(), stack = [], sccs = [];
  const visit = v => {
    index.set(v, idx); low.set(v, idx); idx++;
    stack.push(v); onStack.add(v);
    for (const w of adj.get(v) || []) {
      if (!index.has(w)) { visit(w); low.set(v, Math.min(low.get(v), low.get(w))); }
      else if (onStack.has(w)) low.set(v, Math.min(low.get(v), index.get(w)));
    }
    if (low.get(v) === index.get(v)) {
      const comp = [];
      let w;
      do { w = stack.pop(); onStack.delete(w); comp.push(w); } while (w !== v);
      sccs.push(comp);
    }
  };
  for (const id of nodeIds) if (!index.has(id)) visit(id);
  const compOf = new Map();
  const cycleSet = new Set();
  sccs.forEach((comp, ci) => {
    for (const id of comp) {
      compOf.set(id, ci);
      if (comp.length >= 2) cycleSet.add(id);
    }
  });
  return { sccs, compOf, cycleSet };
}

// Compute deterministic, overlap-free node positions for "auto" (topological dependency layers), "layered", or "radial" layouts.
function rgComputeLayout(nodes, edges, mode, focusId, visSet) {
  nodes._columns = [];
  const active = visSet ? nodes.filter(n => visSet.has(n.id)) : nodes;
  const N = active.length;
  if (!N) return;
  rgBuildTableRows(nodes, edges);

  const byId = new Map(active.map(n => [n.id, n]));
  const maxW = Math.max(...active.map(n => n.w));
  const maxH = Math.max(...active.map(n => n.h));
  for (const n of nodes) { n._col = 0; n._scc = -1; n._inCycle = false; }

  if (mode === "radial") {
    const sorted = [...active].sort((a, b) => (b.inCount + b.outCount + b.symbols * 0.01) - (a.inCount + a.outCount + a.symbols * 0.01));
    const center = (focusId && byId.get(focusId)) || sorted[0];
    center.x = 0; center.y = 0;
    const ring1 = [], ring2 = [];
    const direct = new Set();
    for (const e of edges) {
      if (e.source === center.id) direct.add(e.target);
      else if (e.target === center.id) direct.add(e.source);
    }
    for (const n of sorted) {
      if (n === center) continue;
      if (direct.has(n.id)) ring1.push(n);
      else ring2.push(n);
    }
    const placeRing = (list, minR) => {
      if (!list.length) return minR;
      const circumference = list.length * (maxW + 52);
      const r = Math.max(minR, circumference / (2 * Math.PI));
      const rx = r * 1.18, ry = r * 0.92;
      list.forEach((n, i) => {
        const a = -Math.PI / 2 + (2 * Math.PI * i) / list.length;
        n.x = Math.cos(a) * rx;
        n.y = Math.sin(a) * ry;
      });
      return r;
    };
    const r1 = placeRing(ring1, Math.max(300, maxW + 130));
    if (ring2.length) {
      const perRing = Math.max(10, Math.floor((2 * Math.PI * (r1 + 260)) / (maxW + 44)));
      for (let i = 0; i < ring2.length; i += perRing) {
        placeRing(ring2.slice(i, i + perRing), r1 + 260 + Math.floor(i / perRing) * 230);
      }
    }
    rgSeparateOverlaps(active, 30, 24);
    return;
  }

  if (mode === "layered") {
    const famRank = new Map(RG_FAMILIES.map(([f], i) => [f, i]));
    const presentFams = new Set(active.map(n => n.family));
    const layers = new Map();
    if (presentFams.size >= 2) {
      for (const n of active) {
        const l = famRank.get(n.family) ?? 0;
        if (!layers.has(l)) layers.set(l, []);
        layers.get(l).push(n);
      }
    } else {
      const sorted = [...active].sort((a, b) => (b.outCount - b.inCount) - (a.outCount - a.inCount) || s(a.name).localeCompare(s(b.name)));
      const cols = Math.min(5, Math.max(2, Math.ceil(Math.sqrt(N))));
      sorted.forEach((n, i) => {
        const col = Math.floor((i * cols) / N);
        if (!layers.has(col)) layers.set(col, []);
        layers.get(col).push(n);
      });
    }
    const keys = [...layers.keys()].sort((a, b) => a - b);
    const colGap = maxW + 180;
    const totalW = (keys.length - 1) * colGap;
    keys.forEach((k, ci) => {
      const col = layers.get(k);
      col.sort((a, b) => (b.inCount + b.outCount) - (a.inCount + a.outCount) || s(a.name).localeCompare(s(b.name)));
      const colH = col.reduce((acc, n) => acc + n.h, 0) + Math.max(0, col.length - 1) * 38;
      let curY = -colH / 2;
      col.forEach(n => {
        n._col = ci;
        n.x = ci * colGap - totalW / 2;
        n.y = curY + n.h / 2;
        curY += n.h + 38;
      });
    });
    return;
  }

  // Default "auto" layout: True Topological Dependency Layers (External Callers -> Layer 1 Entrypoints -> ... -> Leaf/Data -> External Deps -> Isolated)
  if (N === 1) {
    active[0].x = 0; active[0].y = 0; active[0]._col = 0;
    return;
  }

  const visEdges = edges.filter(e => byId.has(e.source) && byId.has(e.target));
  const internal = active.filter(n => n.family !== "outside");
  const outside = active.filter(n => n.family === "outside");
  const internalIds = new Set(internal.map(n => n.id));

  // Classify external nodes into Callers (left) vs Dependencies (right)
  const extCallers = [], extDeps = [];
  for (const n of outside) {
    const callsInternal = visEdges.some(e => e.source === n.id && internalIds.has(e.target));
    const calledByInternal = visEdges.some(e => e.target === n.id && internalIds.has(e.source));
    if (callsInternal && !calledByInternal) extCallers.push(n);
    else extDeps.push(n);
  }

  // Separate isolated internal nodes (0 visible edges at all) so they don't clutter the architecture flow
  const hasAnyEdge = new Set();
  for (const e of visEdges) { hasAnyEdge.add(e.source); hasAnyEdge.add(e.target); }
  const connectedInt = internal.filter(n => hasAnyEdge.has(n.id));
  const isolatedInt = internal.filter(n => !hasAnyEdge.has(n.id));

  // Compute SCCs across all visible nodes so cycles (internal or cross-boundary) are flagged accurately
  const allScc = rgTarjanSCC(active.map(n => n.id), visEdges);
  for (const n of active) {
    n._scc = allScc.compOf.get(n.id) ?? -1;
    n._inCycle = allScc.cycleSet.has(n.id);
  }

  // Topological longest-path layering on internal SCC condensation DAG
  const intEdges = visEdges.filter(e => internalIds.has(e.source) && internalIds.has(e.target));
  const intScc = rgTarjanSCC(connectedInt.map(n => n.id), intEdges);
  const compCount = intScc.sccs.length;
  const dagOut = Array.from({ length: compCount }, () => new Set());
  const dagInDeg = new Array(compCount).fill(0);
  for (const e of intEdges) {
    const ca = intScc.compOf.get(e.source), cb = intScc.compOf.get(e.target);
    if (ca !== undefined && cb !== undefined && ca !== cb && !dagOut[ca].has(cb)) {
      dagOut[ca].add(cb);
      dagInDeg[cb]++;
    }
  }
  const compLayer = new Array(compCount).fill(0);
  const q = [];
  for (let i = 0; i < compCount; i++) if (dagInDeg[i] === 0) q.push(i);
  let head = 0;
  while (head < q.length) {
    const u = q[head++];
    for (const v of dagOut[u]) {
      if (compLayer[u] + 1 > compLayer[v]) compLayer[v] = compLayer[u] + 1;
      dagInDeg[v]--;
      if (dagInDeg[v] === 0) q.push(v);
    }
  }
  // Cap to max 6 internal layers so ultra-deep chains stay compact on screen
  const maxRawLayer = compLayer.reduce((m, v) => Math.max(m, v), 0);
  const intBuckets = new Map();
  for (const n of connectedInt) {
    const rawL = compLayer[intScc.compOf.get(n.id) ?? 0] || 0;
    const l = maxRawLayer > 5 ? Math.round((rawL * 5) / maxRawLayer) : rawL;
    if (!intBuckets.has(l)) intBuckets.set(l, []);
    intBuckets.get(l).push(n);
  }
  const intKeys = [...intBuckets.keys()].sort((a, b) => a - b);

  // Assemble final ordered columns with descriptive architectural headers
  const columns = [];
  if (extCallers.length) columns.push({ label: "External Callers", sub: "Calls into this scope", kind: "outside", items: extCallers });
  intKeys.forEach((k, idx) => {
    const totalInt = intKeys.length;
    const role = totalInt === 1 ? "Internal"
      : idx === 0 ? "Entrypoints"
      : idx === totalInt - 1 ? "Leaf / Data"
      : "Core";
    columns.push({ label: `Layer ${idx + 1} · ${role}`, sub: "Internal flow", kind: "internal", items: intBuckets.get(k) });
  });
  if (extDeps.length) columns.push({ label: "External Deps", sub: "Used outside scope", kind: "outside", items: extDeps });
  if (isolatedInt.length) columns.push({ label: "Isolated", sub: "No visible links", kind: "isolated", items: isolatedInt });

  // Initial sort within each column: cycle nodes grouped cleanly near top, then by degree/name
  columns.forEach((col, ci) => {
    col.items.sort((a, b) => Number(b._inCycle) - Number(a._inCycle) || (b.inCount + b.outCount) - (a.inCount + a.outCount) || s(a.name).localeCompare(s(b.name)));
    col.items.forEach((n, idx) => { n._col = ci; n._ord = idx; });
  });

  // Barycenter crossing-minimization (3 sweeps L->R and R->L) so connected cards align horizontally
  const nbrs = new Map(active.map(n => [n.id, []]));
  for (const e of visEdges) {
    if (nbrs.has(e.source) && nbrs.has(e.target)) {
      nbrs.get(e.source).push(e.target);
      nbrs.get(e.target).push(e.source);
    }
  }
  const reorderCol = (ci, dir) => {
    const col = columns[ci];
    if (!col || col.items.length < 2) return;
    const scores = new Map();
    for (const n of col.items) {
      let sum = 0, cnt = 0;
      for (const pid of nbrs.get(n.id) || []) {
        const peer = byId.get(pid);
        if (!peer) continue;
        if ((dir > 0 && peer._col < ci) || (dir < 0 && peer._col > ci)) { sum += peer._ord; cnt++; }
      }
      scores.set(n.id, cnt ? sum / cnt : n._ord);
    }
    col.items.sort((a, b) => scores.get(a.id) - scores.get(b.id) || s(a.name).localeCompare(s(b.name)));
    col.items.forEach((n, idx) => { n._ord = idx; });
  };
  for (let pass = 0; pass < 3; pass++) {
    for (let ci = 1; ci < columns.length; ci++) reorderCol(ci, 1);
    for (let ci = columns.length - 2; ci >= 0; ci--) reorderCol(ci, -1);
  }

  // Place columns with generous horizontal gutters; wrap tall columns (>10 items) into neat sub-columns so text stays readable on Fit
  const gutterX = N > 35 ? 140 : 175;
  const subGapX = 24;
  const gapY = N > 40 ? 20 : 30;
  const colBlocks = columns.map(col => {
    const nItems = col.items.length;
    const wrapAt = col.kind === "outside" ? 22 : 12;
    const subCols = nItems > wrapAt ? Math.min(3, Math.ceil(nItems / 10)) : 1;
    const perSub = Math.ceil(nItems / subCols);
    const blockW = subCols * maxW + (subCols - 1) * subGapX;
    let blockH = 0;
    for (let sc = 0; sc < subCols; sc++) {
      const slice = col.items.slice(sc * perSub, (sc + 1) * perSub);
      const h = slice.reduce((acc, n) => acc + n.h, 0) + Math.max(0, slice.length - 1) * gapY;
      if (h > blockH) blockH = h;
    }
    return { col, subCols, perSub, blockW, blockH };
  });
  const totalW = colBlocks.reduce((acc, b) => acc + b.blockW, 0) + Math.max(0, colBlocks.length - 1) * gutterX;
  let curX = -totalW / 2;
  const colMeta = [];
  colBlocks.forEach(({ col, subCols, perSub, blockW, blockH }) => {
    const centerX = curX + blockW / 2;
    for (let sc = 0; sc < subCols; sc++) {
      const slice = col.items.slice(sc * perSub, (sc + 1) * perSub);
      const colH = slice.reduce((acc, n) => acc + n.h, 0) + Math.max(0, slice.length - 1) * gapY;
      const sx = curX + sc * (maxW + subGapX) + maxW / 2;
      let curY = -colH / 2;
      slice.forEach(n => {
        n.x = sx;
        n.y = curY + n.h / 2;
        curY += n.h + gapY;
      });
    }
    colMeta.push({
      x: centerX,
      topY: -blockH / 2,
      w: blockW,
      label: col.label,
      count: col.items.length,
      kind: col.kind,
      hasCycles: col.items.some(n => n._inCycle),
    });
    curX += blockW + gutterX;
  });
  nodes._columns = colMeta;
}

function rgSeparateOverlaps(nodes, pad, iters) {
  const N = nodes.length;
  if (N < 2 || N > 600) return;
  for (let it = 0; it < iters; it++) {
    let moved = false;
    for (let i = 0; i < N; i++) {
      const a = nodes[i];
      for (let j = i + 1; j < N; j++) {
        const b = nodes[j];
        const dx = b.x - a.x, dy = b.y - a.y;
        const ox = (a.w + b.w) / 2 + pad - Math.abs(dx);
        const oy = (a.h + b.h) / 2 + pad - Math.abs(dy);
        if (ox > 0 && oy > 0) {
          moved = true;
          if (ox < oy) {
            const sx = (dx >= 0 ? 1 : -1) * (ox / 2 + 0.5);
            a.x -= sx; b.x += sx;
          } else {
            const sy = (dy >= 0 ? 1 : -1) * (oy / 2 + 0.5);
            a.y -= sy; b.y += sy;
          }
        }
      }
    }
    if (!moved) break;
  }
}

function rgSampleBezier(x0, y0, cx1, cy1, cx2, cy2, x1, y1, steps = 8) {
  const pts = [];
  for (let i = 0; i <= steps; i++) {
    const t = i / steps, mt = 1 - t;
    const x = mt * mt * mt * x0 + 3 * mt * mt * t * cx1 + 3 * mt * t * t * cx2 + t * t * t * x1;
    const y = mt * mt * mt * y0 + 3 * mt * mt * t * cy1 + 3 * mt * t * t * cy2 + t * t * t * y1;
    pts.push([x, y]);
  }
  return pts;
}

// Route edges as smooth cubic Bezier curves (clean Left->Right forward flow) and elevated crimson arcs for real spaghetti/back-edges.
function rgRouteEdges(nodes, edges, visSet) {
  const byId = new Map(nodes.map(n => [n.id, n]));
  let minY = Infinity, maxY = -Infinity;
  for (const n of nodes) {
    if (!visSet.has(n.id)) continue;
    minY = Math.min(minY, n.y - n.h / 2);
    maxY = Math.max(maxY, n.y + n.h / 2);
  }
  if (!Number.isFinite(minY)) { minY = 0; maxY = 0; }

  let topArcSlot = 0;
  for (const e of edges) {
    const a = byId.get(e.source), b = byId.get(e.target);
    if (!a || !b || !visSet.has(a.id) || !visSet.has(b.id)) { e._geom = null; e._spaghetti = false; continue; }

    const aLeft = a.x - a.w / 2, aTop = a.y - a.h / 2;
    const bLeft = b.x - b.w / 2, bTop = b.y - b.h / 2;
    const x0 = aLeft + a.w + 2;
    const y0 = aTop + (a._outPorts?.get(e.id) ?? a.h / 2);
    const x1 = bLeft - 2;
    const y1 = bTop + (b._inPorts?.get(e.id) ?? b.h / 2);
    const sameCol = Math.abs(a.x - b.x) < a.w * 0.6;
    const isBackward = !sameCol && (a._col > b._col || x1 < x0 - 10);
    const inSameCycle = a._scc >= 0 && a._scc === b._scc && a._inCycle && b._inCycle;
    const isSpaghetti = Boolean(e.bidirectional || inSameCycle || isBackward);
    e._spaghetti = isSpaghetti;

    let bezier, pts, lx, ly, ang;
    if (isSpaghetti && !sameCol) {
      // Elevated top arc so real cycles / back-edges stand out immediately above the clean flow
      const slot = topArcSlot++;
      const arcY = minY - 56 - (slot % 10) * 22;
      const sx = a.x, sy = aTop - 2;
      const tx = b.x, ty = bTop - 2;
      bezier = [sx, sy, sx, arcY, tx, arcY, tx, ty];
      pts = rgSampleBezier(...bezier, 10);
      lx = (sx + tx) / 2;
      ly = arcY * 0.75 + ((sy + ty) / 2) * 0.25;
      ang = Math.PI / 2;
      e._geom = { bezier, pts, x0: sx, y0: sy, x1: tx, y1: ty, lx, ly, ang, isLoop: true, spaghetti: true };
    } else if (sameCol) {
      // Neat right-side loop between cards in the same column
      const sx = aLeft + a.w + 2, tx = bLeft + b.w + 2;
      const bend = Math.max(54, Math.min(130, Math.abs(y1 - y0) * 0.35 + 42)) + (isSpaghetti ? 22 : 0);
      bezier = [sx, y0, sx + bend, y0, tx + bend, y1, tx, y1];
      pts = rgSampleBezier(...bezier, 8);
      lx = sx + bend * 0.78;
      ly = (y0 + y1) / 2;
      ang = Math.PI;
      e._geom = { bezier, pts, x0: sx, y0, x1: tx, y1, lx, ly, ang, isLoop: isSpaghetti, spaghetti: isSpaghetti };
    } else {
      // Clean Left -> Right forward dependency Bezier curve
      const dx = Math.max(40, x1 - x0);
      const ctrl = Math.min(dx * 0.48, 220);
      bezier = [x0, y0, x0 + ctrl, y0, x1 - ctrl, y1, x1, y1];
      pts = rgSampleBezier(...bezier, 8);
      lx = (x0 + x1) / 2;
      ly = (y0 + y1) / 2;
      ang = 0;
      e._geom = { bezier, pts, x0, y0, x1, y1, lx, ly, ang, isLoop: false, spaghetti: false };
    }
  }
}

function rgStrokeRoundedPoly(ctx, pts, radius) {
  if (!pts || pts.length < 2) return;
  ctx.beginPath();
  ctx.moveTo(pts[0][0], pts[0][1]);
  for (let i = 1; i < pts.length - 1; i++) {
    const [x0, y0] = pts[i - 1], [x1, y1] = pts[i], [x2, y2] = pts[i + 1];
    const d1 = Math.hypot(x1 - x0, y1 - y0), d2 = Math.hypot(x2 - x1, y2 - y1);
    const r = Math.min(radius, d1 / 2, d2 / 2);
    if (r < 1) { ctx.lineTo(x1, y1); continue; }
    ctx.arcTo(x1, y1, x2, y2, r);
  }
  ctx.lineTo(pts[pts.length - 1][0], pts[pts.length - 1][1]);
  ctx.stroke();
}

function rgRoundRect(ctx, x, y, w, h, r) {
  const rr = Math.min(r, w / 2, h / 2);
  ctx.beginPath();
  ctx.moveTo(x + rr, y);
  ctx.arcTo(x + w, y, x + w, y + h, rr);
  ctx.arcTo(x + w, y + h, x, y + h, rr);
  ctx.arcTo(x, y + h, x, y, rr);
  ctx.arcTo(x, y, x + w, y, rr);
  ctx.closePath();
}

function rgTrunc(ctx, text, maxW) {
  if (ctx.measureText(text).width <= maxW) return text;
  let lo = 0, hi = text.length;
  while (lo < hi) {
    const mid = (lo + hi + 1) >> 1;
    if (ctx.measureText(text.slice(0, mid) + "…").width <= maxW) lo = mid;
    else hi = mid - 1;
  }
  return text.slice(0, Math.max(1, lo)) + "…";
}

function rgPointToQuadDist(px, py, g) {
  const pts = g && g.pts;
  if (!pts || pts.length < 2) return Infinity;
  let best = Infinity;
  for (let i = 0; i < pts.length - 1; i++) {
    const [ax, ay] = pts[i], [bx, by] = pts[i + 1];
    const vx = bx - ax, vy = by - ay;
    const len2 = vx * vx + vy * vy || 1;
    const t = Math.max(0, Math.min(1, ((px - ax) * vx + (py - ay) * vy) / len2));
    const d = Math.hypot(px - (ax + vx * t), py - (ay + vy * t));
    if (d < best) best = d;
  }
  return best;
}

// The search box and interactive Canvas2D map of one saved graph.
function graphViewer(source, sha, opts = {}) {
  const area = el("div", { class: "rg-body" });
  const input = el("input", { type: "search", maxLength: 200, placeholder: "Symbol name…", "aria-label": "Find a code symbol" });
  const everything = source.graph ? "Whole graph" : "Entire repository";
  const form = el("form", { class: "rg-location", on: { submit: e => { e.preventDefault(); if (input.value.trim()) search(input.value.trim()); } } },
    el("label", { text: "Find a symbol" }, input),
    el("button", { class: "btn sm primary", type: "submit", text: "Search" }),
    el("button", { class: "btn sm", type: "button", text: everything, on: { click: () => load() } }));

  let scope = "", file = "", symbol = "", sequence = 0;
  let activeInstance = null;

  const fetchGraph = params => (DEMO && source.graph
    ? Promise.resolve(demoCodeGraph(params))
    : call("/review/api/codegraph?" + new URLSearchParams({ ...source, ...params })));

  const origin = data => (data.name ? `Graph of ${data.name}` : `Graph from ${data.repo} PR #${data.number}`)
    + (data.sha ? ` · commit ${s(data.sha).slice(0, 12)}` : "")
    + (sha && data.sha !== sha ? " (not this PR's current commit)" : "");

  async function search(query, offset = 0) {
    const token = ++sequence;
    activeInstance = null;
    put(area, el("p", { class: "hint", text: "Searching graph…" }));
    try {
      const response = await fetchGraph({ search: query, offset });
      if (token !== sequence || !area.isConnected) return;
      if (!response.ok) throw new Error(s(response.body.error) || "Could not search the graph");
      const data = response.body;
      const groups = RG_FAMILIES.map(([family, label]) => ({
        family,
        label,
        items: (data.results || [])
          .map(n => ({ id: n.id, name: n.name, kind: "symbol", type: n.kind, file: n.file, line: n.line }))
          .filter(n => rgFamily(n) === family)
          .sort((a, b) => s(a.name).localeCompare(s(b.name))),
      })).filter(c => c.items.length);

      const hit = n => el("button", {
        class: "rg-node",
        type: "button",
        dataset: { family: rgFamily(n) },
        on: { click: () => load("", n.file, n.id) },
      }, el("b", { text: n.name || "(unnamed)" }), el("span", { text: `${rgAbout(n)} · ${n.file}:${n.line}` }));

      put(area,
        el("div", { class: "rg-search-head" }, form, el("p", { class: "hint", text: `${origin(data)} · search "${query}"` })),
        ...(groups.length
          ? [el("div", { class: "rg-results" }, ...groups.map(c => el("div", { class: "rg-col", dataset: { family: c.family } },
              el("h4", { text: `${c.label} (${c.items.length})` }), ...c.items.map(hit))))]
          : [el("p", { class: "hint", text: "No matching symbols." })]),
        el("div", { class: "rg-location", style: "padding:0 12px 12px" },
          el("button", { class: "btn sm", type: "button", text: "Previous", disabled: !offset, on: { click: () => search(query, Math.max(0, offset - 30)) } }),
          el("button", { class: "btn sm", type: "button", text: "Next", disabled: !data.hasMore, on: { click: () => search(query, offset + 30) } })));
    } catch (e) {
      if (token === sequence && area.isConnected) put(area, el("p", { class: "callout warn", text: s(e.message) }));
    }
  }

  async function load(nextScope = "", nextFile = "", nextSymbol = "") {
    const token = ++sequence;
    const hadGraph = !!activeInstance && !!area.querySelector(".rg-stage-wrap");
    if (hadGraph) {
      area.classList.add("is-loading");
      const oldErr = area.querySelector(".rg-inline-err");
      if (oldErr) oldErr.remove();
    } else {
      activeInstance = null;
      put(area, el("p", { class: "hint", text: "Loading graph…" }));
    }
    try {
      const response = await fetchGraph({ scope: nextScope, file: nextFile, symbol: nextSymbol });
      if (token !== sequence || !area.isConnected) return;
      area.classList.remove("is-loading");
      if (!response.ok) throw new Error(s(response.body.error) || "Could not load the graph");
      const data = response.body;
      scope = nextScope; file = nextFile; symbol = nextSymbol;
      mountInteractiveGraph(data);
    } catch (e) {
      if (token !== sequence || !area.isConnected) return;
      area.classList.remove("is-loading");
      if (hadGraph) area.prepend(el("p", { class: "callout warn rg-inline-err", text: s(e.message) }));
      else put(area, el("p", { class: "callout warn", text: s(e.message) }));
    }
  }

  function drillInto(n) {
    if (!n) return;
    if (n.kind === "folder" || (n.kind === "outside" && n.outsideKind === "folder")) load(n.path, "");
    else if (n.kind === "file" || n.kind === "outside") load("", n.path);
    else if (n.kind === "symbol") load(scope, file, n.path);
  }

  function buildBreadcrumbs() {
    const crumbs = [el("button", {
      class: "rg-crumb" + (!scope && !file && !symbol ? " is-cur" : ""),
      type: "button",
      text: everything,
      on: { click: () => load() },
    })];
    const pathStr = file || scope;
    if (pathStr) {
      const parts = pathStr.split("/").filter(Boolean);
      parts.forEach((part, idx) => {
        const sub = parts.slice(0, idx + 1).join("/");
        const isFile = !!file && idx === parts.length - 1;
        crumbs.push(el("span", { class: "rg-crumb-sep", "aria-hidden": "true", text: "/" }));
        crumbs.push(el("button", {
          class: "rg-crumb" + (isFile && !symbol || (!file && idx === parts.length - 1) ? " is-cur" : ""),
          type: "button",
          text: part,
          on: { click: () => (isFile ? load("", sub) : load(sub, "")) },
        }));
      });
    }
    if (symbol) {
      crumbs.push(el("span", { class: "rg-crumb-sep", "aria-hidden": "true", text: "/" }));
      crumbs.push(el("span", { class: "rg-crumb is-cur", text: "Symbol blast radius" }));
    }
    return el("nav", { class: "rg-crumbs", "aria-label": "Graph path" }, ...crumbs);
  }

  function mountInteractiveGraph(data) {
    const rawNodes = Array.isArray(data.nodes) ? data.nodes : [];
    const rawLinks = Array.isArray(data.links) ? data.links : [];

    const nodes = rawNodes.map(n => ({
      ...n,
      family: rgFamily(n),
      x: 0, y: 0, w: 204, h: 58,
      inCount: 0, outCount: 0, inDeg: 0, outDeg: 0,
    }));
    const byId = new Map(nodes.map(n => [n.id, n]));

    // Pre-compute degree metrics across all links
    const totalConnections = rawLinks.reduce((acc, l) => acc + (Number(l.count) || 1), 0);
    const presentEdgeFams = new Set();
    const presentNodeFams = new Set(nodes.map(n => n.family));
    for (const l of rawLinks) {
      if (l.source === l.target) continue;
      const a = byId.get(l.source), b = byId.get(l.target);
      if (!a || !b) continue;
      const c = Number(l.count) || 1;
      a.outCount += c; a.outDeg += 1;
      b.inCount += c; b.inDeg += 1;
      presentEdgeFams.add(rgLinkFamily(l.kind));
    }

    const st = {
      nodes,
      byId,
      edges: [],
      layout: symbol ? "radial" : "auto",
      activeEdgeFams: new Set(presentEdgeFams),
      activeNodeFams: new Set(presentNodeFams),
      filterQ: "",
      showWeights: true,
      showAllEdges: true,
      spaghettiOnly: false,
      hideExternal: Boolean(opts && opts.hideExternal && (scope || file)),
      hideValues: Boolean(file && !symbol && nodes.filter(n => n.family === "value").length > 8 && nodes.some(n => n.family === "type" || n.family === "func")),
      selectedId: symbol ? (nodes.find(n => n.path === symbol)?.id || "") : "",
      hoverId: "",
      hoverRow: null,
      hoverEdge: null,
      inspectorOpen: !!symbol,
      auditMode: false,
      auditTab: "flat",
      auditFilters: { skip_generated: true, skip_tests: true, structural_cycles: true, outbound_only: true, skip_entrypoints: true },
      auditData: null,
      auditLoading: false,
      auditError: "",
      spagReportOpen: false,
      spagReportTab: "hotspots",
      spagReportData: null,
      spagReportLoading: false,
      spagReportError: "",
      controlsOpen: false,
      fullscreen: false,
      view: { x: 0, y: 0, k: 1 },
      drag: null,
      raf: 0,
      theme: rgTheme(),
    };

    function visibleNodes() {
      const q = st.filterQ.trim().toLowerCase();
      return st.nodes.filter(n => st.activeNodeFams.has(n.family) && (!st.hideExternal || n.family !== "outside") && (!st.hideValues || n.family !== "value") && (!q || s(n.name).toLowerCase().includes(q) || s(n.path).toLowerCase().includes(q)));
    }
    function relayoutAndSync(fit) {
      const visSet = new Set(visibleNodes().map(n => n.id));
      rgComputeLayout(st.nodes, st.edges, st.layout, st.selectedId, visSet);
      rgRouteEdges(st.nodes, st.edges, visSet);
      updateHealthBadge();
      if (fit) fitView();
      else scheduleDraw();
    }
    function rebuildEdges() {
      const visibleIds = new Set(visibleNodes().map(n => n.id));
      st.edges = rgBuildEdges(rawLinks, st.activeEdgeFams).filter(e => visibleIds.has(e.source) && visibleIds.has(e.target));
      if (st.edges.length > RG_DENSE && st.showAllEdges === null) st.showAllEdges = false;
      rgBuildTableRows(st.nodes, st.edges);
    }
    st.showAllEdges = true;
    rebuildEdges();
    rgComputeLayout(st.nodes, st.edges, st.layout, st.selectedId, new Set(visibleNodes().map(n => n.id)));
    rgRouteEdges(st.nodes, st.edges, new Set(visibleNodes().map(n => n.id)));

    // Canvas & HUD elements
    const canvas = el("canvas", { class: "rg-canvas", tabindex: "0", "aria-label": "Interactive code graph. Drag to pan, scroll to zoom, click a node to inspect, double-click to open." });
    const tip = el("div", { class: "rg-tip", hidden: true });
    const zoomReadout = el("span", { class: "rg-zoom-val", text: "100%" });
    const inspector = el("aside", { class: "rg-inspector", "aria-label": "Node inspector" });
    const stageWrap = el("div", { class: "rg-stage-wrap" });

    function scheduleDraw() {
      if (st.raf) return;
      st.raf = requestAnimationFrame(() => { st.raf = 0; draw(); });
    }

    function fitView(animate) {
      const list = visibleNodes();
      if (!list.length) return;
      const w = canvas.clientWidth || 720, h = canvas.clientHeight || 480;
      let x0 = Infinity, x1 = -Infinity, y0 = Infinity, y1 = -Infinity;
      for (const n of list) {
        x0 = Math.min(x0, n.x - n.w / 2);
        x1 = Math.max(x1, n.x + n.w / 2);
        y0 = Math.min(y0, n.y - n.h / 2);
        y1 = Math.max(y1, n.y + n.h / 2);
      }
      if ((st.nodes._columns || []).length) y0 -= 48;
      const pad = 56;
      const bw = Math.max(1, x1 - x0), bh = Math.max(1, y1 - y0);
      const k = Math.max(0.18, Math.min(1.25, (w - pad * 2) / bw, (h - pad * 2) / bh));
      st.view = { k, x: w / 2 - ((x0 + x1) / 2) * k, y: h / 2 - ((y0 + y1) / 2) * k };
      zoomReadout.textContent = Math.round(st.view.k * 100) + "%";
      scheduleDraw();
    }

    function focusNode(id) {
      const n = st.byId.get(id);
      if (!n) return;
      st.selectedId = id;
      setInspector(true);
      const w = canvas.clientWidth || 720, h = canvas.clientHeight || 480;
      const k = Math.max(st.view.k, 0.85);
      st.view = { k, x: w / 2 - n.x * k, y: h / 2 - n.y * k };
      zoomReadout.textContent = Math.round(st.view.k * 100) + "%";
      renderInspector();
      scheduleDraw();
    }

    function zoomBy(factor, px, py) {
      const w = canvas.clientWidth || 720, h = canvas.clientHeight || 480;
      const cx = px === undefined ? w / 2 : px;
      const cy = py === undefined ? h / 2 : py;
      const nk = Math.max(0.12, Math.min(3.2, st.view.k * factor));
      st.view.x = cx - ((cx - st.view.x) * nk) / st.view.k;
      st.view.y = cy - ((cy - st.view.y) * nk) / st.view.k;
      st.view.k = nk;
      zoomReadout.textContent = Math.round(st.view.k * 100) + "%";
      scheduleDraw();
    }

    function screenToWorld(clientX, clientY) {
      const r = canvas.getBoundingClientRect();
      const sx = clientX - r.left, sy = clientY - r.top;
      return { sx, sy, wx: (sx - st.view.x) / st.view.k, wy: (sy - st.view.y) / st.view.k };
    }

    function hitNode(wx, wy) {
      const list = visibleNodes();
      for (let i = list.length - 1; i >= 0; i--) {
        const n = list[i];
        if (wx >= n.x - n.w / 2 && wx <= n.x + n.w / 2 && wy >= n.y - n.h / 2 && wy <= n.y + n.h / 2) return n;
      }
      return null;
    }

    function hitEdge(wx, wy) {
      if (st.edges.length > 260 && !st.selectedId && !st.hoverId) return null;
      const tol = 9 / Math.max(0.4, st.view.k);
      let best = null, bestD = tol;
      for (const e of st.edges) {
        if (!e._geom) continue;
        const d = rgPointToQuadDist(wx, wy, e._geom);
        if (d < bestD) { bestD = d; best = e; }
      }
      return best;
    }

    function draw() {
      if (!canvas.isConnected) return;
      const w = canvas.clientWidth, h = canvas.clientHeight;
      if (!w || !h) return;
      const dpr = Math.min(window.devicePixelRatio || 1, 2);
      const cw = Math.round(w * dpr), ch = Math.round(h * dpr);
      if (canvas.width !== cw || canvas.height !== ch) { canvas.width = cw; canvas.height = ch; }
      const ctx = canvas.getContext("2d");
      const th = st.theme = rgTheme();

      ctx.save();
      ctx.scale(dpr, dpr);

      // Flat crisp background
      ctx.fillStyle = th.bg;
      ctx.fillRect(0, 0, w, h);

      // Lightweight dot grid when zoomed reasonably close
      if (st.view.k >= 0.4) {
        const step = 32 * st.view.k;
        const ox = ((st.view.x % step) + step) % step;
        const oy = ((st.view.y % step) + step) % step;
        ctx.fillStyle = th.grid;
        for (let gx = ox; gx < w; gx += step) {
          for (let gy = oy; gy < h; gy += step) ctx.fillRect(gx, gy, 1.5, 1.5);
        }
      }

      const focusId = st.hoverId || st.selectedId;
      const visList = visibleNodes();
      const visSet = new Set(visList.map(n => n.id));
      const nearSet = new Set();
      if (focusId) {
        nearSet.add(focusId);
        for (const e of st.edges) {
          if (e.source === focusId) nearSet.add(e.target);
          else if (e.target === focusId) nearSet.add(e.source);
        }
      }

      ctx.save();
      ctx.translate(st.view.x, st.view.y);
      ctx.scale(st.view.k, st.view.k);

      // Route all visible edges cleanly into forward Bezier curves + top spaghetti arcs
      rgRouteEdges(st.nodes, st.edges, visSet);

      // Draw architectural column headers above each layer column
      const cols = st.nodes._columns || [];
      if (cols.length && st.view.k >= 0.22) {
        ctx.save();
        ctx.font = "700 11px Inter, system-ui, sans-serif";
        ctx.textAlign = "center";
        ctx.textBaseline = "middle";
        for (const col of cols) {
          const text = `${col.label} (${col.count})`;
          const tw = Math.max(col.w, ctx.measureText(text).width + 24);
          const bx = col.x - tw / 2, by = col.topY - 38;
          rgRoundRect(ctx, bx, by, tw, 24, 6);
          ctx.fillStyle = th.colHeadBg;
          ctx.fill();
          ctx.strokeStyle = col.hasCycles ? th.loopColor : th.colHeadBorder;
          ctx.lineWidth = col.hasCycles ? 1.2 : 1;
          ctx.stroke();
          ctx.fillStyle = col.hasCycles ? th.loopColor : (col.kind === "outside" ? th.mute : th.ink);
          ctx.fillText(text, col.x, by + 12.5);
        }
        ctx.restore();
      }

      // Track nodes involved in real spaghetti cycles/back-edges for Spaghetti Only spotlight mode
      const spaghettiNodes = new Set();
      if (st.spaghettiOnly) {
        for (const e of st.edges) {
          if (e._spaghetti && e._geom) { spaghettiNodes.add(e.source); spaghettiNodes.add(e.target); }
        }
      }

      // Draw edges: forward flow stays calm & subtle; real spaghetti / cycles jump out in crimson
      const denseHide = !st.showAllEdges && st.edges.length > RG_DENSE;
      const activeEdgeId = st.hoverRow?.edgeId || st.hoverEdge?.id || "";
      const drawBadges = [];
      const drawOrder = [...st.edges].sort((a, b) => Number(!!a._spaghetti) - Number(!!b._spaghetti));
      for (const e of drawOrder) {
        const g = e._geom;
        if (!g) continue;
        const isExact = activeEdgeId && activeEdgeId === e.id;
        const touched = !activeEdgeId && focusId && (e.source === focusId || e.target === focusId);
        if (denseHide && !touched && !isExact && !g.spaghetti) continue;

        const isWhatIfCut = typeof CG_WHATIF !== "undefined" && CG_WHATIF.active && CG_WHATIF.isCut(e.source, e.target);
        const color = isWhatIfCut ? th.mute : (g.spaghetti ? th.loopColor : (th.edgePal[e.family] || th.mute));
        const baseW = Math.min(3.4, 1.15 + Math.log10(e.count + 1) * 0.55);
        const width = isWhatIfCut ? 1.2 : (g.spaghetti ? Math.max(2.1, baseW + 0.5) : baseW);
        let alpha;
        if (isWhatIfCut) alpha = 0.25;
        else if (isExact) alpha = 1;
        else if (touched) alpha = 0.94;
        else if (activeEdgeId || focusId) alpha = g.spaghetti ? 0.14 : 0.04;
        else if (st.spaghettiOnly) alpha = g.spaghetti ? 0.92 : 0.03;
        else alpha = g.spaghetti ? 0.82 : (e.family === "contains" ? 0.14 : (st.edges.length > 40 ? 0.18 : 0.32));

        ctx.save();
        ctx.globalAlpha = alpha;
        ctx.strokeStyle = color;
        ctx.lineWidth = isExact ? width + 1.4 : touched ? width + 0.6 : width;
        if (isWhatIfCut) ctx.setLineDash([4, 6]);
        else if (g.spaghetti) ctx.setLineDash([7, 4]);
        else if (e.family === "imports") ctx.setLineDash([6, 4]);
        else if (e.family === "uses") ctx.setLineDash([5, 3, 2, 3]);
        else if (e.family === "contains") ctx.setLineDash([2, 4]);
        if (g.bezier) {
          const [x0, y0, cx1, cy1, cx2, cy2, x1, y1] = g.bezier;
          ctx.beginPath();
          ctx.moveTo(x0, y0);
          ctx.bezierCurveTo(cx1, cy1, cx2, cy2, x1, y1);
          ctx.stroke();
        } else {
          rgStrokeRoundedPoly(ctx, g.pts, 12);
        }
        ctx.setLineDash([]);

        // Arrowhead aligned with the final tangent into target
        const alen = Math.max(7, Math.min(10, 6 + width));
        const ang = g.ang ?? 0;
        ctx.fillStyle = color;
        ctx.beginPath();
        ctx.moveTo(g.x1, g.y1);
        ctx.lineTo(g.x1 - alen * Math.cos(ang - 0.38), g.y1 - alen * Math.sin(ang - 0.38));
        ctx.lineTo(g.x1 - alen * Math.cos(ang + 0.38), g.y1 - alen * Math.sin(ang + 0.38));
        ctx.closePath();
        ctx.fill();
        ctx.restore();

        // Only draw floating pills on focused/hovered wires (capped at 12 so dense hubs stay readable)
        if (st.showWeights && st.view.k >= 0.42 && (isExact || touched) && drawBadges.length < 12) {
          const verb = RG_EDGE_VERB[e.family] || e.family;
          const label = (g.spaghetti ? "CYCLE · " : "") + rgFmt(e.count) + " " + verb;
          drawBadges.push({ g, text: label, color, active: true });
        }
      }

      // Draw edge weight pills above lines
      if (drawBadges.length) {
        ctx.font = "600 10px ui-monospace, SFMono-Regular, Menlo, Consolas, monospace";
        ctx.textAlign = "center";
        ctx.textBaseline = "middle";
        for (const b of drawBadges) {
          const tw = ctx.measureText(b.text).width + 12;
          const bh = 18;
          ctx.save();
          ctx.globalAlpha = b.active ? 1 : 0.92;
          rgRoundRect(ctx, b.g.lx - tw / 2, b.g.ly - bh / 2, tw, bh, 9);
          ctx.fillStyle = th.pillBg;
          ctx.fill();
          ctx.strokeStyle = b.color;
          ctx.lineWidth = b.active ? 1.5 : 1;
          ctx.stroke();
          ctx.fillStyle = th.ink;
          ctx.fillText(b.text, b.g.lx, b.g.ly + 0.5);
          ctx.restore();
        }
      }

      // Draw canvas table cards
      for (const n of visList) {
        const isSel = n.id === st.selectedId;
        const isHover = n.id === st.hoverId;
        const faded = (focusId && !nearSet.has(n.id)) || (!focusId && st.spaghettiOnly && !spaghettiNodes.has(n.id));
        const col = n._inCycle ? th.loopColor : (th.pal[n.family] || th.mute);
        const x = n.x - n.w / 2, y = n.y - n.h / 2;

        ctx.save();
        if (faded) ctx.globalAlpha = 0.2;

        // Card container
        rgRoundRect(ctx, x, y, n.w, n.h, 9);
        ctx.fillStyle = isSel ? th.cardSel : isHover ? th.cardHover : th.card;
        ctx.fill();
        ctx.strokeStyle = isSel || isHover || n._inCycle ? col : th.border;
        ctx.lineWidth = isSel ? 2.2 : (isHover || n._inCycle) ? 1.6 : 1;
        if (n.family === "outside") ctx.setLineDash([4, 3]);
        ctx.stroke();
        ctx.setLineDash([]);

        // Header bar clipped to card top
        ctx.save();
        rgRoundRect(ctx, x, y, n.w, n.h, 9);
        ctx.clip();
        ctx.fillStyle = th.headBg;
        ctx.fillRect(x, y, n.w, n._headH);
        ctx.fillStyle = col;
        ctx.fillRect(x, y, n.w, 3);
        ctx.restore();

        // Header divider line
        ctx.strokeStyle = th.rowLine;
        ctx.lineWidth = 1;
        ctx.beginPath();
        ctx.moveTo(x, y + n._headH);
        ctx.lineTo(x + n.w, y + n._headH);
        ctx.stroke();

        // Header text & type pill
        if (st.view.k >= 0.24) {
          const padL = 11, padR = 10;
          const badgeTxt = RG_BADGE_LABEL[n.family] || "NODE";
          ctx.font = "700 9px Inter, system-ui, sans-serif";
          const badgeW = ctx.measureText(badgeTxt).width + 10;
          const bx = x + n.w - padR - badgeW, by = y + 10;
          rgRoundRect(ctx, bx, by, badgeW, 15, 4);
          ctx.fillStyle = th.dark ? "rgba(255,255,255,0.07)" : "rgba(15,23,42,0.07)";
          ctx.fill();
          ctx.fillStyle = col;
          ctx.textAlign = "center";
          ctx.textBaseline = "middle";
          ctx.fillText(badgeTxt, bx + badgeW / 2, by + 8);

          ctx.textAlign = "left";
          ctx.fillStyle = th.ink;
          ctx.font = "700 13px Inter, system-ui, sans-serif";
          ctx.fillText(rgTrunc(ctx, n.name || "(unnamed)", n.w - padL - badgeW - 18), x + padL, y + 18);

          ctx.fillStyle = th.mute;
          ctx.font = "500 10.5px Inter, system-ui, sans-serif";
          ctx.fillText(rgTrunc(ctx, rgAbout(n), n.w - padL - padR), x + padL, y + 35);
        }

        // Structured table rows (Inputs on left with ● port, Outputs on right with ● port)
        if (!n._compact && st.view.k >= 0.34) {
          const rowH = n._rowH;
          let curY = y + n._headH + 3;
          ctx.textBaseline = "middle";

          const drawPort = (px, py, pcol, filled) => {
            ctx.beginPath();
            ctx.arc(px, py, 4, 0, Math.PI * 2);
            ctx.fillStyle = filled ? pcol : th.card;
            ctx.fill();
            ctx.strokeStyle = pcol;
            ctx.lineWidth = 1.6;
            ctx.stroke();
          };

          const totalRows = n._inRows.length + (n._inMore ? 1 : 0) + n._outRows.length + (n._outMore ? 1 : 0);
          if (!totalRows) {
            ctx.fillStyle = th.mute;
            ctx.font = "italic 10.5px Inter, system-ui, sans-serif";
            ctx.textAlign = "left";
            ctx.fillText("No external connections", x + 11, curY + 10);
          }

          // Input rows (LEFT ports)
          for (const r of n._inRows) {
            const cy = y + r.y;
            const rcol = r.loopback ? th.loopColor : (th.edgePal[r.family] || th.mute);
            if (st.hoverRow && st.hoverRow.edgeId === r.edgeId) {
              ctx.fillStyle = th.dark ? "rgba(96,165,250,0.16)" : "rgba(37,99,235,0.12)";
              ctx.fillRect(x + 2, curY, n.w - 4, rowH);
            }
            drawPort(x, cy, rcol, true);
            ctx.font = "500 11px Inter, system-ui, sans-serif";
            ctx.textAlign = "left";
            ctx.fillStyle = th.ink;
            const cntStr = rgFmt(r.count);
            ctx.fillText(rgTrunc(ctx, `← ${r.peerName}`, n.w - 64), x + 10, cy);
            ctx.textAlign = "right";
            ctx.font = "600 10px ui-monospace, SFMono-Regular, Menlo, Consolas, monospace";
            ctx.fillStyle = rcol;
            ctx.fillText((r.loopback ? "↺ " : "") + cntStr, x + n.w - 10, cy);
            curY += rowH;
            ctx.strokeStyle = th.rowLine;
            ctx.beginPath(); ctx.moveTo(x + 8, curY); ctx.lineTo(x + n.w - 8, curY); ctx.stroke();
          }
          if (n._inMore) {
            drawPort(x, curY + rowH / 2, th.mute, false);
            ctx.textAlign = "left";
            ctx.font = "500 10px Inter, system-ui, sans-serif";
            ctx.fillStyle = th.mute;
            ctx.fillText(`← +${n._inMore} more inputs`, x + 10, curY + rowH / 2);
            curY += rowH;
            ctx.strokeStyle = th.rowLine;
            ctx.beginPath(); ctx.moveTo(x + 8, curY); ctx.lineTo(x + n.w - 8, curY); ctx.stroke();
          }

          // Output rows (RIGHT ports)
          for (const r of n._outRows) {
            const cy = y + r.y;
            const rcol = r.loopback ? th.loopColor : (th.edgePal[r.family] || th.mute);
            if (st.hoverRow && st.hoverRow.edgeId === r.edgeId) {
              ctx.fillStyle = th.dark ? "rgba(96,165,250,0.16)" : "rgba(37,99,235,0.12)";
              ctx.fillRect(x + 2, curY, n.w - 4, rowH);
            }
            drawPort(x + n.w, cy, rcol, true);
            ctx.font = "600 10px ui-monospace, SFMono-Regular, Menlo, Consolas, monospace";
            ctx.textAlign = "left";
            ctx.fillStyle = rcol;
            ctx.fillText((r.loopback ? "↺ " : "") + rgFmt(r.count), x + 10, cy);
            ctx.textAlign = "right";
            ctx.font = "500 11px Inter, system-ui, sans-serif";
            ctx.fillStyle = th.ink;
            ctx.fillText(rgTrunc(ctx, `${r.peerName} →`, n.w - 64), x + n.w - 10, cy);
            curY += rowH;
            ctx.strokeStyle = th.rowLine;
            ctx.beginPath(); ctx.moveTo(x + 8, curY); ctx.lineTo(x + n.w - 8, curY); ctx.stroke();
          }
          if (n._outMore) {
            drawPort(x + n.w, curY + rowH / 2, th.mute, false);
            ctx.textAlign = "right";
            ctx.font = "500 10px Inter, system-ui, sans-serif";
            ctx.fillStyle = th.mute;
            ctx.fillText(`+${n._outMore} more outputs →`, x + n.w - 10, curY + rowH / 2);
            curY += rowH;
          }

          // Children summary footer (for folders)
          if (n._hasFooter) {
            const fy = y + n.h - 11;
            const names = n.children.slice(0, 4).map(c => c.name).join(", ");
            ctx.textAlign = "left";
            ctx.font = "500 10px Inter, system-ui, sans-serif";
            ctx.fillStyle = th.mute;
            ctx.fillText(rgTrunc(ctx, "Inside: " + names, n.w - 20), x + 10, fy);
          }
        }

        ctx.restore();
      }

      ctx.restore();

      // Compact on-canvas legend (bottom-right, left of minimap when shown)
      if (w >= 480) {
        const hasMinimap = visList.length > 6 || st.view.k > 1.15;
        const legText = "● Left: Inputs   Right: Outputs ●   ━ Calls   ┅ Imports   ↺ Amber: Loopback   Double-click table to drill in";
        ctx.save();
        ctx.font = "500 11px Inter, system-ui, sans-serif";
        const lw = Math.min(w - (hasMinimap ? 180 : 32), ctx.measureText(legText).width + 20);
        const lx = w - lw - (hasMinimap ? 156 : 12), ly = h - 34;
        if (lx > 130) {
          rgRoundRect(ctx, lx, ly, lw, 24, 6);
          ctx.fillStyle = th.dark ? "rgba(11,15,23,0.84)" : "rgba(255,255,255,0.88)";
          ctx.fill();
          ctx.strokeStyle = th.border;
          ctx.lineWidth = 1;
          ctx.stroke();
          ctx.fillStyle = th.mute;
          ctx.textAlign = "left";
          ctx.textBaseline = "middle";
          ctx.fillText(rgTrunc(ctx, legText, lw - 16), lx + 10, ly + 12.5);
        }
        ctx.restore();
      }

      // Minimap (when > 6 nodes or zoomed in)
      if (visList.length > 6 || st.view.k > 1.15) {
        const mw = 136, mh = 86, mp = 10;
        const mx = w - mw - mp, my = h - mh - mp;
        let x0 = Infinity, x1 = -Infinity, y0 = Infinity, y1 = -Infinity;
        for (const n of visList) {
          x0 = Math.min(x0, n.x - n.w / 2); x1 = Math.max(x1, n.x + n.w / 2);
          y0 = Math.min(y0, n.y - n.h / 2); y1 = Math.max(y1, n.y + n.h / 2);
        }
        const bw = Math.max(1, x1 - x0), bh = Math.max(1, y1 - y0);
        const mk = Math.min((mw - 12) / bw, (mh - 12) / bh);
        const mox = mx + mw / 2 - ((x0 + x1) / 2) * mk;
        const moy = my + mh / 2 - ((y0 + y1) / 2) * mk;

        ctx.save();
        rgRoundRect(ctx, mx, my, mw, mh, 6);
        ctx.fillStyle = th.dark ? "rgba(11,15,23,0.88)" : "rgba(255,255,255,0.9)";
        ctx.fill();
        ctx.strokeStyle = th.border;
        ctx.lineWidth = 1;
        ctx.stroke();

        for (const n of visList) {
          ctx.fillStyle = th.pal[n.family] || th.mute;
          ctx.fillRect(mox + (n.x - n.w / 2) * mk, moy + (n.y - n.h / 2) * mk, Math.max(3, n.w * mk), Math.max(2, n.h * mk));
        }
        // Current viewport rectangle
        const vx0 = (-st.view.x / st.view.k) * mk + mox;
        const vy0 = (-st.view.y / st.view.k) * mk + moy;
        const vw = (w / st.view.k) * mk;
        const vh = (h / st.view.k) * mk;
        ctx.strokeStyle = th.accent;
        ctx.lineWidth = 1.2;
        ctx.strokeRect(
          Math.max(mx + 2, vx0),
          Math.max(my + 2, vy0),
          Math.min(mw - 4, vw),
          Math.min(mh - 4, vh)
        );
        ctx.restore();
      }

      ctx.restore();
    }

    async function loadAudit(force = false) {
      if ((st.auditData && !force) || st.auditLoading) return;
      st.auditLoading = true;
      st.auditError = "";
      renderInspector();
      try {
        const params = { audit: "1", scope };
        for (const [k, v] of Object.entries(st.auditFilters)) params[k] = v ? "1" : "0";
        const res = await fetchGraph(params);
        if (!res.ok) throw new Error(s(res.body.error) || "Could not run code health audit");
        st.auditData = res.body;
      } catch (e) {
        st.auditError = s(e.message);
      } finally {
        st.auditLoading = false;
        renderInspector();
      }
    }

    function renderAuditPanel() {
      const head = el("div", { class: "rg-ins-head" },
        el("strong", { text: "Code Health Audit" }),
        el("button", { class: "btn sm", type: "button", text: "Inspector", on: { click: () => { st.auditMode = false; auditToggle.setAttribute("aria-pressed", "false"); renderInspector(); } } }));
      if (st.auditLoading) {
        put(inspector, head, el("p", { class: "rg-ins-hint", text: "Scanning graph for messy or unorganized code…" }));
        return;
      }
      if (st.auditError) {
        put(inspector, head, el("p", { class: "callout warn", text: st.auditError }),
          el("button", { class: "btn sm", type: "button", text: "Try again", on: { click: () => { st.auditData = null; loadAudit(); } } }));
        return;
      }
      const d = st.auditData;
      if (!d) return;
      const sum = d.summary || {};
      const tabs = [
        ["flat", `Flat (${sum.flat_folders || 0})`],
        ["cycles", `Cycles (${(sum.folder_cycles || 0) + (sum.file_cycles || 0)})`],
        ["god", `God (${sum.god_files || 0})`],
        ["tangled", `Tangled (${sum.tangled_files || 0})`],
        ["orphans", `Isolated (${sum.orphan_files || 0})`],
      ];
      const tabBar = el("div", { class: "rg-key", style: "margin:4px 0 8px" }, ...tabs.map(([id, label]) =>
        el("button", {
          type: "button",
          class: "rg-chip",
          "aria-pressed": String(st.auditTab === id),
          text: label,
          on: { click: () => { st.auditTab = id; renderInspector(); } },
        })));

      const openFolder = p => { if (p && p !== "(root)") load(p, ""); else load("", ""); };
      const openFile = p => { if (p) load("", p); };
      const rows = [];
      let desc = "";

      if (st.auditTab === "flat") {
        desc = "Folders with 15+ files directly inside (de-flatten candidates):";
        for (const f of d.flat_folders || []) {
          rows.push(el("li", {}, el("button", { type: "button", class: "rg-ins-row", title: `${f.path}: ${f.direct_files} direct files, ${f.symbols} symbols`,
            on: { click: () => openFolder(f.path) } },
            el("span", { class: "rg-dot", dataset: { family: "folder" } }),
            el("span", { class: "rg-ins-name", text: f.path }),
            el("span", { class: "rg-ins-cnt", text: `${f.direct_files} files` }))));
        }
      } else if (st.auditTab === "cycles") {
        desc = "Circular dependencies / loopbacks (A ⇄ B):";
        for (const c of d.folder_cycles || []) {
          rows.push(el("li", {}, el("button", { type: "button", class: "rg-ins-row", title: `${c.a} → ${c.b}: ${c.a_to_b} | ${c.b} → ${c.a}: ${c.b_to_a}`,
            on: { click: () => openFolder(c.a) } },
            el("span", { class: "rg-dot", dataset: { family: "folder" } }),
            el("span", { class: "rg-ins-name", text: `${c.a} ⇄ ${c.b}` }),
            el("span", { class: "rg-ins-cnt", text: `${rgFmt(c.a_to_b)}/${rgFmt(c.b_to_a)}` }))));
        }
        for (const c of (d.file_cycles || []).slice(0, 15)) {
          rows.push(el("li", {}, el("button", { type: "button", class: "rg-ins-row", title: `${c.a} ⇄ ${c.b}`,
            on: { click: () => openFile(c.a) } },
            el("span", { class: "rg-dot", dataset: { family: "file" } }),
            el("span", { class: "rg-ins-name", text: `${c.a.split("/").pop()} ⇄ ${c.b.split("/").pop()}` }),
            el("span", { class: "rg-ins-cnt", text: `${c.a_to_b}/${c.b_to_a}` }))));
        }
      } else if (st.auditTab === "god") {
        desc = "Oversized files (60+ symbols or 20+ connected files):";
        for (const f of d.god_files || []) {
          rows.push(el("li", {}, el("button", { type: "button", class: "rg-ins-row", title: `${f.path}: ${f.symbols} symbols, ${f.peers} connected files`,
            on: { click: () => openFile(f.path) } },
            el("span", { class: "rg-dot", dataset: { family: "type" } }),
            el("span", { class: "rg-ins-name", text: f.path }),
            el("span", { class: "rg-ins-cnt", text: `${f.symbols}s·${f.peers}p` }))));
        }
      } else if (st.auditTab === "tangled") {
        desc = "Files coupled across 4+ different folders (boundary sprawl):";
        for (const f of d.tangled_files || []) {
          rows.push(el("li", {}, el("button", { type: "button", class: "rg-ins-row", title: `${f.path} touches: ${(f.top_folders || []).join(", ")}`,
            on: { click: () => openFile(f.path) } },
            el("span", { class: "rg-dot", dataset: { family: "func" } }),
            el("span", { class: "rg-ins-name", text: f.path }),
            el("span", { class: "rg-ins-cnt", text: `${f.folders} dirs` }))));
        }
      } else if (st.auditTab === "orphans") {
        desc = "Files with 0 inbound and 0 outbound cross-file links:";
        for (const f of d.orphan_files || []) {
          rows.push(el("li", {}, el("button", { type: "button", class: "rg-ins-row", title: `${f.path}: ${f.symbols} symbols, 0 links`,
            on: { click: () => openFile(f.path) } },
            el("span", { class: "rg-dot", dataset: { family: "outside" } }),
            el("span", { class: "rg-ins-name", text: f.path }),
            el("span", { class: "rg-ins-cnt", text: `${f.symbols} sym` }))));
        }
      }

      const def = RG_AUDIT_DEFS[st.auditTab] || RG_AUDIT_DEFS.flat;
      const reportTitle = data.name || data.repo || "Code Graph";
      const safeSlug = s(reportTitle).replace(/[^a-z0-9]+/gi, "-").replace(/^-+|-+$/g, "") || "codegraph";
      const reportFile = `CODE_HEALTH_AUDIT_${safeSlug}_${new Date().toISOString().slice(0, 10)}.md`;

      const copyBtn = el("button", { class: "btn sm", type: "button", text: "Copy report",
        on: { click: async () => {
          const md = rgBuildAuditMarkdown(d, reportTitle, scope);
          try { await navigator.clipboard.writeText(md); toast("Copied Markdown audit report."); }
          catch { toast("Clipboard blocked — use Save to Docs instead.", "warn"); }
        } } });
      const saveDocBtn = el("button", { class: "btn sm primary", type: "button", text: "Save to Docs",
        on: { click: async () => {
          saveDocBtn.disabled = true;
          saveDocBtn.textContent = "Saving…";
          try {
            const md = rgBuildAuditMarkdown(d, reportTitle, scope);
            await postJson("/review/api/chat/upload", { filename: reportFile, text: md, mime_type: "text/markdown" });
            toast(`Saved ${reportFile} to Docs Vault.`);
          } catch (err) {
            toast("Could not save report: " + plain(err.message) + ".", "bad");
          } finally {
            saveDocBtn.disabled = false;
            saveDocBtn.textContent = "Save to Docs";
          }
        } } });

      const filterDefs = [
        ["skip_generated", "Hide generated", "Exclude .g.cs, .generated.cs, .inc, and generated/ folders"],
        ["skip_tests", "Hide src/inc & tests", "Ignore C++ src/include pairs and test folders in cycle checks"],
        ["structural_cycles", "Structural cycles", "Only count import/inheritance edges for cycles (ignore fuzzy call matches)"],
        ["outbound_only", "Outbound only", "Score God/Tangled files by outbound dependencies, not inbound fan-in"],
        ["skip_entrypoints", "Hide entrypoints", "Exclude tools/, scripts/, tests/, and CLI/worker entrypoints from Isolated"],
      ];
      const filterBarAudit = el("div", { class: "rg-key", style: "margin:2px 0 6px" }, ...filterDefs.map(([key, label, title]) =>
        el("button", {
          type: "button",
          class: "rg-chip",
          title,
          "aria-pressed": String(!!st.auditFilters[key]),
          text: label,
          on: { click: () => { st.auditFilters[key] = !st.auditFilters[key]; loadAudit(true); } },
        })));

      put(inspector,
        head,
        el("div", { class: "rg-ins-stats" },
          el("div", { title: RG_AUDIT_DEFS.flat.what }, el("b", { text: rgFmt(sum.flat_folders || 0) }), el("span", { text: "Flat dirs" })),
          el("div", { title: RG_AUDIT_DEFS.cycles.what }, el("b", { text: rgFmt((sum.folder_cycles || 0) + (sum.file_cycles || 0)) }), el("span", { text: "Cycles" })),
          el("div", { title: RG_AUDIT_DEFS.god.what }, el("b", { text: rgFmt(sum.god_files || 0) }), el("span", { text: "God files" })),
          el("div", { title: RG_AUDIT_DEFS.tangled.what }, el("b", { text: rgFmt(sum.tangled_files || 0) }), el("span", { text: "Tangled" }))),
        el("div", { class: "rg-ins-actions" }, saveDocBtn, copyBtn),
        el("h5", { class: "rg-ins-sec", text: "Noise filters" }),
        filterBarAudit,
        tabBar,
        el("div", { class: "rg-audit-def" },
          el("strong", { text: def.label }),
          el("p", { text: def.what }),
          el("p", { class: "rg-audit-fix", text: "Fix: " + def.fix })),
        rows.length ? el("ul", { class: "rg-ins-list" }, ...rows) : el("p", { class: "rg-ins-hint", text: "None found in this scope." }));
    }

    function renderInspector() {
      if (st.auditMode) return renderAuditPanel();
      const n = st.byId.get(st.selectedId);
      if (!n) {
        const topHubs = [...st.nodes]
          .sort((a, b) => (b.inCount + b.outCount) - (a.inCount + a.outCount) || b.symbols - a.symbols)
          .slice(0, 8);
        const topEdges = st.edges.slice(0, 8);
        put(inspector,
          el("div", { class: "rg-ins-head" }, el("strong", { text: "Graph overview" }), el("span", { class: "rg-ins-badge", text: `${st.nodes.length} nodes` })),
          el("div", { class: "rg-ins-stats" },
            el("div", {}, el("b", { text: rgFmt(st.nodes.length) }), el("span", { text: "Items" })),
            el("div", {}, el("b", { text: rgFmt(totalConnections) }), el("span", { text: "Connections" })),
            el("div", {}, el("b", { text: rgFmt(st.edges.length) }), el("span", { text: "Directed links" })),
            el("div", {}, el("b", { text: rgFmt(st.nodes.reduce((a, x) => a + (x.symbols || 0), 0)) }), el("span", { text: "Symbols" }))),
          topHubs.length ? el("h5", { class: "rg-ins-sec", text: "Top connected items" }) : null,
          topHubs.length ? el("ul", { class: "rg-ins-list" }, ...topHubs.map(item =>
            el("li", {}, el("button", { type: "button", class: "rg-ins-row", on: { click: () => focusNode(item.id) } },
              el("span", { class: "rg-dot", dataset: { family: item.family } }),
              el("span", { class: "rg-ins-name", text: item.name || "(unnamed)" }),
              el("span", { class: "rg-ins-cnt", text: rgFmt(item.inCount + item.outCount) }))))) : null,
          topEdges.length ? el("h5", { class: "rg-ins-sec", text: "Heaviest dependencies" }) : null,
          topEdges.length ? el("ul", { class: "rg-ins-list" }, ...topEdges.map(e => {
            const a = st.byId.get(e.source), b = st.byId.get(e.target);
            return el("li", {}, el("button", { type: "button", class: "rg-ins-row", on: { click: () => focusNode(e.source) } },
              el("span", { class: "rg-dot", dataset: { link: e.family } }),
              el("span", { class: "rg-ins-name", text: `${a ? a.name : e.source} → ${b ? b.name : e.target}` }),
              el("span", { class: "rg-ins-cnt", text: rgFmt(e.count) })));
          })) : null,
          el("p", { class: "rg-ins-hint", text: "Click any node to inspect its dependencies, or double-click to drill down." }));
        return;
      }

      const outEdges = st.edges.filter(e => e.source === n.id).sort((a, b) => b.count - a.count);
      const inEdges = st.edges.filter(e => e.target === n.id).sort((a, b) => b.count - a.count);
      const drillLabel = (n.kind === "folder" || (n.kind === "outside" && n.outsideKind === "folder")) ? "Open folder" : n.kind === "symbol" ? "Inspect blast radius" : "Open file";

      const edgeRows = (list, targetKey) => list.slice(0, 24).map(e => {
        const peer = st.byId.get(e[targetKey]);
        const detail = e.kinds.slice(0, 2).map(k => `${k.kind}: ${rgFmt(k.count)}`).join(", ");
        return el("li", {}, el("button", {
          type: "button",
          class: "rg-ins-row",
          title: detail,
          on: { click: () => peer && focusNode(peer.id) },
        },
          el("span", { class: "rg-dot", dataset: { link: e.family } }),
          el("span", { class: "rg-ins-name", text: peer ? peer.name : e[targetKey] }),
          el("span", { class: "rg-ins-cnt", text: rgFmt(e.count) })));
      });

      put(inspector,
        el("div", { class: "rg-ins-head" },
          el("span", { class: "rg-dot", dataset: { family: n.family } }),
          el("strong", { class: "rg-ins-title", text: n.name || "(unnamed)" }),
          el("button", { class: "btn sm", type: "button", text: "Overview", on: { click: () => { st.selectedId = ""; renderInspector(); scheduleDraw(); } } })),
        el("div", { class: "rg-ins-path", text: n.path || n.id }),
        el("div", { class: "rg-ins-actions" },
          el("button", { class: "btn sm primary", type: "button", text: drillLabel, on: { click: () => drillInto(n) } }),
          el("button", { class: "btn sm", type: "button", text: "Center", on: { click: () => focusNode(n.id) } })),
        el("div", { class: "rg-ins-stats" },
          el("div", {}, el("b", { text: rgFmt(n.symbols) }), el("span", { text: "Symbols" })),
          el("div", {}, el("b", { text: rgFmt(n.internal) }), el("span", { text: "Internal" })),
          el("div", {}, el("b", { text: rgFmt(n.outCount) }), el("span", { text: "Outbound" })),
          el("div", {}, el("b", { text: rgFmt(n.inCount) }), el("span", { text: "Inbound" }))),
        outEdges.length ? el("h5", { class: "rg-ins-sec", text: `Depends on (${outEdges.length})` }) : null,
        outEdges.length ? el("ul", { class: "rg-ins-list" }, ...edgeRows(outEdges, "target")) : null,
        inEdges.length ? el("h5", { class: "rg-ins-sec", text: `Used by (${inEdges.length})` }) : null,
        inEdges.length ? el("ul", { class: "rg-ins-list" }, ...edgeRows(inEdges, "source")) : null,
        !outEdges.length && !inEdges.length ? el("p", { class: "rg-ins-hint", text: "No visible cross-item connections with current filters." }) : null);
    }

    // Pointer & keyboard interactions
    canvas.addEventListener("wheel", e => {
      e.preventDefault();
      const r = canvas.getBoundingClientRect();
      zoomBy(Math.exp(-e.deltaY * (e.ctrlKey ? 0.01 : 0.0014)), e.clientX - r.left, e.clientY - r.top);
    }, { passive: false });

    canvas.addEventListener("pointerdown", e => {
      if (e.button) return;
      const p = screenToWorld(e.clientX, e.clientY);
      const hit = hitNode(p.wx, p.wy);
      st.drag = {
        node: hit,
        startX: e.clientX, startY: e.clientY,
        vx: st.view.x, vy: st.view.y,
        nx: hit ? hit.x : 0, ny: hit ? hit.y : 0,
        moved: false,
      };
      if (canvas.setPointerCapture) canvas.setPointerCapture(e.pointerId);
      canvas.classList.add("panning");
    });

    canvas.addEventListener("pointermove", e => {
      const p = screenToWorld(e.clientX, e.clientY);
      if (st.drag) {
        const dx = e.clientX - st.drag.startX, dy = e.clientY - st.drag.startY;
        if (Math.abs(dx) + Math.abs(dy) > 3) st.drag.moved = true;
        if (!st.drag.moved) return;
        tip.hidden = true;
        if (st.drag.node) {
          st.drag.node.x = st.drag.nx + dx / st.view.k;
          st.drag.node.y = st.drag.ny + dy / st.view.k;
        } else {
          st.view.x = st.drag.vx + dx;
          st.view.y = st.drag.vy + dy;
        }
        scheduleDraw();
        return;
      }
      const hit = hitNode(p.wx, p.wy);
      let rowHit = null;
      if (hit && !hit._compact) {
        const relY = p.wy - (hit.y - hit.h / 2);
        const half = hit._rowH / 2;
        for (const r of hit._inRows) { if (Math.abs(relY - r.y) <= half) { rowHit = { nodeId: hit.id, edgeId: r.edgeId, dir: "in", row: r }; break; } }
        if (!rowHit) {
          for (const r of hit._outRows) { if (Math.abs(relY - r.y) <= half) { rowHit = { nodeId: hit.id, edgeId: r.edgeId, dir: "out", row: r }; break; } }
        }
      }
      const edge = hit ? null : hitEdge(p.wx, p.wy);
      const nextHover = hit ? hit.id : "";
      const rowChanged = (rowHit?.edgeId || "") !== (st.hoverRow?.edgeId || "");
      const edgeChanged = (edge?.id || "") !== (st.hoverEdge?.id || "");
      if (nextHover !== st.hoverId || rowChanged || edgeChanged) {
        st.hoverId = nextHover;
        st.hoverRow = rowHit;
        st.hoverEdge = edge;
        canvas.style.cursor = hit ? "pointer" : edge ? "help" : "grab";
        scheduleDraw();
      }
      if (rowHit) {
        tip.hidden = false;
        const r = rowHit.row;
        const dirText = rowHit.dir === "in" ? `${r.peerName} → ${hit.name}` : `${hit.name} → ${r.peerName}`;
        put(tip, el("strong", { text: `${dirText} (${rgFmt(r.count)} ${RG_EDGE_VERB[r.family] || r.family})` }),
          el("span", { text: r.loopback ? "Loopback / reverse dependency" : "Click table to inspect · double-click to drill in" }));
        tip.style.transform = `translate3d(${Math.min(canvas.clientWidth - 260, Math.max(8, p.sx + 14))}px, ${Math.min(canvas.clientHeight - 56, Math.max(8, p.sy + 14))}px, 0)`;
      } else if (hit) {
        tip.hidden = false;
        put(tip, el("strong", { text: hit.name || "(unnamed)" }), el("span", { text: `${hit.path || hit.kind} · ${rgAbout(hit)}` }));
        tip.style.transform = `translate3d(${Math.min(canvas.clientWidth - 220, Math.max(8, p.sx + 14))}px, ${Math.min(canvas.clientHeight - 56, Math.max(8, p.sy + 14))}px, 0)`;
      } else if (edge) {
        const a = st.byId.get(edge.source), b = st.byId.get(edge.target);
        tip.hidden = false;
        put(tip,
          el("strong", { text: `${a ? a.name : edge.source} → ${b ? b.name : edge.target} (${rgFmt(edge.count)})` }),
          el("span", { text: edge.kinds.slice(0, 4).map(k => `${k.kind}: ${rgFmt(k.count)}`).join(" · ") }));
        tip.style.transform = `translate3d(${Math.min(canvas.clientWidth - 250, Math.max(8, p.sx + 14))}px, ${Math.min(canvas.clientHeight - 56, Math.max(8, p.sy + 14))}px, 0)`;
      } else {
        tip.hidden = true;
      }
    });

    const endDrag = e => {
      const d = st.drag;
      st.drag = null;
      canvas.classList.remove("panning");
      if (!d || e.type === "pointercancel") return;
      if (!d.moved) {
        if (!d.node && typeof CG_WHATIF !== "undefined" && CG_WHATIF.active) {
          const wp = screenToWorld(e.clientX, e.clientY);
          const hitE = hitEdge(wp.wx, wp.wy);
          if (hitE) {
            CG_WHATIF.toggleEdge(hitE.source, hitE.target);
            if (typeof syncWhatIfBar === "function") syncWhatIfBar();
            scheduleDraw();
            return;
          }
        }
        st.selectedId = d.node ? d.node.id : "";
        if (d.node) { st.auditMode = false; auditToggle.setAttribute("aria-pressed", "false"); setInspector(true); }
        renderInspector();
        scheduleDraw();
      }
    };
    canvas.addEventListener("pointerup", endDrag);
    canvas.addEventListener("pointercancel", endDrag);
    canvas.addEventListener("pointerleave", () => {
      if (!st.drag && (st.hoverId || st.hoverEdge)) {
        st.hoverId = ""; st.hoverEdge = null; tip.hidden = true; scheduleDraw();
      }
    });
    canvas.addEventListener("dblclick", e => {
      const p = screenToWorld(e.clientX, e.clientY);
      const hit = hitNode(p.wx, p.wy);
      if (hit) drillInto(hit);
    });
    canvas.addEventListener("keydown", e => {
      if (e.key === "Escape" && st.selectedId) { st.selectedId = ""; renderInspector(); scheduleDraw(); }
      else if (e.key === "Enter" && st.selectedId) drillInto(st.byId.get(st.selectedId));
      else if (e.key === "+" || e.key === "=") zoomBy(1.25);
      else if (e.key === "-") zoomBy(1 / 1.25);
      else if (e.key === "0" || e.key === "f") fitView();
    });

    // Toolbar controls
    const up = el("button", {
      class: "btn sm",
      type: "button",
      disabled: !scope && !file && !symbol,
      text: "Up",
      on: { click: () => (symbol ? load(scope, file) : load(file ? file.split("/").slice(0, -1).join("/") : scope.split("/").slice(0, -1).join("/"), "")) },
    });

    const layoutBtns = [["auto", "Architecture"], ["layered", "Layered"], ["radial", "Radial"]].map(([id, label]) => {
      const btn = el("button", {
        type: "button",
        "aria-pressed": String(st.layout === id),
        text: label,
        on: {
          click: () => {
            st.layout = id;
            layoutBtns.forEach(([bid, b]) => b.setAttribute("aria-pressed", String(bid === id)));
            relayoutAndSync(true);
          },
        },
      });
      return [id, btn];
    });

    const filterIn = el("input", {
      type: "search",
      class: "rg-filter-in",
      placeholder: "Filter view…",
      "aria-label": "Filter visible nodes",
      on: { input: e => { st.filterQ = e.target.value; scheduleDraw(); } },
    });

    const weightsBtn = el("button", {
      class: "btn sm",
      type: "button",
      "aria-pressed": String(st.showWeights),
      text: "Weights",
      on: { click: () => { st.showWeights = !st.showWeights; weightsBtn.setAttribute("aria-pressed", String(st.showWeights)); scheduleDraw(); } },
    });

    const allEdgesBtn = st.edges.length > RG_DENSE ? el("button", {
      class: "btn sm",
      type: "button",
      "aria-pressed": String(st.showAllEdges),
      text: "All edges",
      on: { click: () => { st.showAllEdges = !st.showAllEdges; allEdgesBtn.setAttribute("aria-pressed", String(st.showAllEdges)); scheduleDraw(); } },
    }) : null;

    const insToggle = el("button", {
      class: "btn sm",
      type: "button",
      "aria-pressed": String(st.inspectorOpen && !st.auditMode),
      text: "Inspector",
      on: {
        click: () => {
          if (st.inspectorOpen && !st.auditMode) setInspector(false);
          else { st.auditMode = false; setInspector(true); renderInspector(); }
        },
      },
    });

    const auditToggle = el("button", {
      class: "btn sm",
      type: "button",
      "aria-pressed": "false",
      title: "Find flat folders, circular dependencies, god files, tangled hubs, and isolated files",
      text: "Audit",
      on: {
        click: () => {
          if (st.inspectorOpen && st.auditMode) setInspector(false);
          else { st.auditMode = true; setInspector(true); renderInspector(); loadAudit(); }
        },
      },
    });

    function setControls(open) {
      st.controlsOpen = !!open;
      controlsToggle.setAttribute("aria-expanded", String(st.controlsOpen));
      controlsToggle.setAttribute("aria-pressed", String(st.controlsOpen));
      controlsPop.classList.toggle("is-open", st.controlsOpen);
      if (st.controlsOpen && st.inspectorOpen) setInspector(false);
    }

    function setInspector(open) {
      st.inspectorOpen = !!open;
      insToggle.setAttribute("aria-pressed", String(st.inspectorOpen && !st.auditMode));
      auditToggle.setAttribute("aria-pressed", String(st.inspectorOpen && st.auditMode));
      stageWrap.classList.toggle("no-inspector", !st.inspectorOpen);
      if (st.inspectorOpen && st.controlsOpen) setControls(false);
      requestAnimationFrame(() => scheduleDraw());
    }

    const controlsPop = el("div", { class: "rg-pop", "aria-label": "Graph controls" });
    const controlsToggle = el("button", {
      class: "btn sm",
      type: "button",
      "aria-expanded": "false",
      "aria-pressed": "false",
      text: "Controls",
      on: { click: () => setControls(!st.controlsOpen) },
    });

    const fullBtn = el("button", {
      class: "btn sm",
      type: "button",
      "aria-pressed": "false",
      text: "Fullscreen",
      on: {
        click: () => {
          st.fullscreen = !st.fullscreen;
          fullBtn.setAttribute("aria-pressed", String(st.fullscreen));
          fullBtn.textContent = st.fullscreen ? "Exit full" : "Fullscreen";
          const panel = area.closest(".rg-panel");
          if (panel) panel.classList.toggle("is-fullscreen", st.fullscreen);
          requestAnimationFrame(() => fitView());
        },
      },
    });

    // Interactive filter chips for node families & edge types
    const nodeChips = RG_FAMILIES.filter(([f]) => presentNodeFams.has(f)).map(([fam, label]) => {
      const cnt = st.nodes.filter(n => n.family === fam).length;
      const chip = el("button", {
        type: "button",
        class: "rg-chip",
        dataset: { family: fam },
        "aria-pressed": "true",
        on: {
          click: () => {
            if (st.activeNodeFams.has(fam)) { if (st.activeNodeFams.size > 1) st.activeNodeFams.delete(fam); }
            else st.activeNodeFams.add(fam);
            chip.setAttribute("aria-pressed", String(st.activeNodeFams.has(fam)));
            rebuildEdges();
            renderInspector();
            scheduleDraw();
          },
        },
      }, el("span", { class: "rg-dot", dataset: { family: fam } }), `${label} (${cnt})`);
      return chip;
    });

    const edgeChips = RG_LINKS.filter(([f]) => presentEdgeFams.has(f)).map(([fam, label]) => {
      const chip = el("button", {
        type: "button",
        class: "rg-chip",
        dataset: { link: fam },
        "aria-pressed": "true",
        on: {
          click: () => {
            if (st.activeEdgeFams.has(fam)) st.activeEdgeFams.delete(fam);
            else st.activeEdgeFams.add(fam);
            chip.setAttribute("aria-pressed", String(st.activeEdgeFams.has(fam)));
            rebuildEdges();
            renderInspector();
            scheduleDraw();
          },
        },
      }, el("span", { class: "rg-line-sw", dataset: { link: fam } }), label);
      return chip;
    });

    const zoomDock = el("div", { class: "rg-zoom-dock" },
      el("div", { class: "seg", role: "group", "aria-label": "Zoom controls" },
        el("button", { type: "button", "aria-label": "Zoom out", text: "−", on: { click: () => zoomBy(1 / 1.25) } }),
        el("button", { type: "button", title: "Fit graph to view", on: { click: () => fitView() } }, zoomReadout),
        el("button", { type: "button", "aria-label": "Zoom in", text: "+", on: { click: () => zoomBy(1.25) } }),
        el("button", { type: "button", text: "Fit", on: { click: () => fitView() } })));

    const topBar = el("div", { class: "rg-toolbar rg-float-tl" },
      up,
      buildBreadcrumbs(),
      el("span", { class: "rg-counts", text: `${rgFmt(st.nodes.length)} items · ${rgFmt(totalConnections)} links` }));

    const filterBar = el("div", { class: "rg-key" },
      ...nodeChips,
      edgeChips.length ? el("span", { class: "rg-key-sep", "aria-hidden": "true" }) : null,
      ...edgeChips);

    put(controlsPop,
      el("div", { class: "rg-pop-sec" }, el("span", { class: "rg-pop-lbl", text: "Search & filter" }), form, filterIn),
      el("div", { class: "rg-pop-sec" }, el("span", { class: "rg-pop-lbl", text: "Layout & display" }),
        el("div", { class: "rg-pop-row" },
          el("div", { class: "seg", role: "group", "aria-label": "Graph layout" }, ...layoutBtns.map(([, b]) => b)),
          weightsBtn,
          allEdgesBtn)),
      el("div", { class: "rg-pop-sec" }, el("span", { class: "rg-pop-lbl", text: "Filter nodes & edges" }), filterBar),
      el("div", { class: "rg-pop-meta", text: origin(data) }));

    const spaghettiBtn = el("button", {
      class: "btn sm rg-health-btn",
      type: "button",
      "aria-pressed": "false",
      title: "Highlight only true circular dependencies and back-edges (real spaghetti) while dimming clean one-way flow",
      on: {
        click: () => {
          st.spaghettiOnly = !st.spaghettiOnly;
          spaghettiBtn.setAttribute("aria-pressed", String(st.spaghettiOnly));
          scheduleDraw();
        },
      },
    });
    function updateHealthBadge() {
      const spagEdges = st.edges.filter(e => e._spaghetti && e._geom);
      const cycleCards = visibleNodes().filter(n => n._inCycle).length;
      const scopeTag = file ? "File" : scope ? "Scope" : "Whole repo";
      spaghettiBtn.classList.toggle("is-clean", spagEdges.length === 0);
      spaghettiBtn.classList.toggle("is-spaghetti", spagEdges.length > 0);
      spaghettiBtn.textContent = spagEdges.length === 0
        ? `${scopeTag}: Clean DAG`
        : `${scopeTag} Spaghetti: ${spagEdges.length} (${cycleCards})`;
      spaghettiBtn.title = scope
        ? `Cycles inside folder "${scope}" only. Click to highlight spaghetti.`
        : file
          ? `Cycles involving "${file}". Click to highlight spaghetti.`
          : "Whole-repo top-level cycles (includes CI/docs/other modules). Drill into a folder to isolate a subsystem.";
    }
    updateHealthBadge();

    const hideExtBtn = presentNodeFams.has("outside") ? el("button", {
      class: "btn sm",
      type: "button",
      "aria-pressed": String(st.hideExternal),
      title: "Hide external files outside this folder so you can inspect internal architecture cleanly",
      text: st.hideExternal ? "Show external" : "Hide external",
      on: {
        click: () => {
          st.hideExternal = !st.hideExternal;
          hideExtBtn.setAttribute("aria-pressed", String(st.hideExternal));
          hideExtBtn.textContent = st.hideExternal ? "Show external" : "Hide external";
          rebuildEdges();
          relayoutAndSync(true);
          renderInspector();
        },
      },
    }) : null;

    const valueCount = st.nodes.filter(n => n.family === "value").length;
    const hideValBtn = (file && !symbol && valueCount > 0) ? el("button", {
      class: "btn sm",
      type: "button",
      "aria-pressed": String(!st.hideValues),
      title: "Show or hide individual properties, fields, and imports inside this file",
      text: st.hideValues ? `Show fields (${valueCount})` : `Hide fields (${valueCount})`,
      on: {
        click: () => {
          st.hideValues = !st.hideValues;
          hideValBtn.setAttribute("aria-pressed", String(!st.hideValues));
          hideValBtn.textContent = st.hideValues ? `Show fields (${valueCount})` : `Hide fields (${valueCount})`;
          rebuildEdges();
          relayoutAndSync(true);
          renderInspector();
        },
      },
    }) : null;

    const spagOverlay = el("div", { class: "rg-spag-overlay", hidden: true, role: "dialog", "aria-label": "Whole-repo spaghetti report" });

    async function loadSpaghettiReport(force = false) {
      if ((st.spagReportData && !force) || st.spagReportLoading) return;
      st.spagReportLoading = true;
      st.spagReportError = "";
      renderSpaghettiReport();
      try {
        const params = { audit: "1", scope: "", limit: "100" };
        for (const [k, v] of Object.entries(st.auditFilters)) params[k] = v ? "1" : "0";
        const res = await fetchGraph(params);
        if (!res.ok) throw new Error(s(res.body.error) || "Could not scan repository");
        st.spagReportData = res.body;
      } catch (e) {
        st.spagReportError = s(e.message);
      } finally {
        st.spagReportLoading = false;
        renderSpaghettiReport();
      }
    }

    function setSpaghettiReport(open) {
      st.spagReportOpen = !!open;
      spagOverlay.hidden = !st.spagReportOpen;
      spagReportBtn.setAttribute("aria-pressed", String(st.spagReportOpen));
      if (st.spagReportOpen) {
        renderSpaghettiReport();
        loadSpaghettiReport(false);
      }
    }

    function renderSpaghettiReport() {
      if (!st.spagReportOpen) return;
      const reportTitle = data.name || data.repo || "Repository";
      const closeBtn = el("button", { class: "btn sm", type: "button", text: "Close", on: { click: () => setSpaghettiReport(false) } });
      const header = el("div", { class: "rg-spag-head" },
        el("div", null,
          el("h3", { text: `Whole-Repo Spaghetti Readout — ${reportTitle}` }),
          el("span", { class: "rg-spag-sub", text: "Scans every file in the entire graph for cycle clusters, bidirectional coupling, god files, and cross-module tangles." })),
        el("div", { class: "rg-spag-acts" }, closeBtn));

      if (st.spagReportLoading) {
        put(spagOverlay, el("div", { class: "rg-spag-card" }, header, el("p", { class: "rg-ins-hint", text: "Scanning entire repository for spaghetti hotspots…" })));
        return;
      }
      if (st.spagReportError) {
        put(spagOverlay, el("div", { class: "rg-spag-card" }, header,
          el("p", { class: "callout warn", text: st.spagReportError }),
          el("button", { class: "btn sm", type: "button", text: "Try again", on: { click: () => loadSpaghettiReport(true) } })));
        return;
      }
      const d = st.spagReportData;
      if (!d) return;
      const sum = d.summary || {};
      const md = rgBuildAuditMarkdown(d, reportTitle, "");
      const safeSlug = s(reportTitle).replace(/[^a-z0-9]+/gi, "-").replace(/^-+|-+$/g, "") || "repo";
      const reportFile = `SPAGHETTI_REPORT_${safeSlug}_${new Date().toISOString().slice(0, 10)}.md`;

      const copyBtn = el("button", { class: "btn sm", type: "button", text: "Copy Markdown", on: { click: async () => {
        try { await navigator.clipboard.writeText(md); toast("Copied whole-repo spaghetti report."); }
        catch { toast("Clipboard blocked — use Raw Markdown tab or Save to Docs.", "warn"); }
      } } });
      const saveDocBtn = el("button", { class: "btn sm primary", type: "button", text: "Save to Docs", on: { click: async () => {
        saveDocBtn.disabled = true; saveDocBtn.textContent = "Saving…";
        try {
          await postJson("/review/api/chat/upload", { filename: reportFile, text: md, mime_type: "text/markdown" });
          toast(`Saved ${reportFile} to Docs Vault.`);
        } catch (err) { toast("Could not save report: " + plain(err.message) + ".", "bad"); }
        finally { saveDocBtn.disabled = false; saveDocBtn.textContent = "Save to Docs"; }
      } } });

      const headerWithActs = el("div", { class: "rg-spag-head" },
        el("div", null,
          el("h3", { text: `Whole-Repo Spaghetti Readout — ${reportTitle}` }),
          el("span", { class: "rg-spag-sub", text: `${rgFmt(sum.files || 0)} files · ${rgFmt(sum.symbols || 0)} symbols scanned across the entire repository` })),
        el("div", { class: "rg-spag-acts" }, saveDocBtn, copyBtn, closeBtn));

      const stats = el("div", { class: "rg-spag-stats" },
        el("div", { class: (sum.files_in_cycles || 0) > 0 ? "is-bad" : "is-ok" }, el("b", { text: rgFmt(sum.files_in_cycles || 0) }), el("span", { text: "Files in cycles" })),
        el("div", { class: (sum.cycle_clusters || 0) > 0 ? "is-bad" : "is-ok" }, el("b", { text: rgFmt(sum.cycle_clusters || 0) }), el("span", { text: "Cycle clusters" })),
        el("div", null, el("b", { text: rgFmt((sum.folder_cycles || 0) + (sum.file_cycles || 0)) }), el("span", { text: "Bidirectional pairs" })),
        el("div", null, el("b", { text: rgFmt(sum.god_files || 0) }), el("span", { text: "God files" })),
        el("div", null, el("b", { text: rgFmt(sum.tangled_files || 0) }), el("span", { text: "Tangled files" })),
        el("div", null, el("b", { text: rgFmt(sum.flat_folders || 0) }), el("span", { text: "Flat folders" })));

      const filterDefs = [
        ["skip_generated", "Hide generated"],
        ["skip_tests", "Hide src/inc & tests"],
        ["structural_cycles", "Structural cycles only"],
        ["outbound_only", "Outbound only"],
      ];
      const filters = el("div", { class: "rg-key" }, ...filterDefs.map(([key, label]) =>
        el("button", { type: "button", class: "rg-chip", "aria-pressed": String(!!st.auditFilters[key]), text: label,
          on: { click: () => { st.auditFilters[key] = !st.auditFilters[key]; loadSpaghettiReport(true); } } })));

      const tabs = [
        ["hotspots", `Worst hotspots (${(d.spaghetti_hotspots || []).length})`],
        ["clusters", `Cycle clusters (${(d.spaghetti_clusters || []).length})`],
        ["pairs", `Bidirectional pairs (${(d.folder_cycles || []).length + (d.file_cycles || []).length})`],
        ["markdown", "Raw Markdown"],
      ];
      const tabBar = el("div", { class: "rg-key" }, ...tabs.map(([id, label]) =>
        el("button", { type: "button", class: "rg-chip", "aria-pressed": String(st.spagReportTab === id), text: label,
          on: { click: () => { st.spagReportTab = id; renderSpaghettiReport(); } } })));

      const jumpFile = p => { setSpaghettiReport(false); if (p) load("", p); };
      const jumpFolder = p => { setSpaghettiReport(false); if (p && p !== "(root)") load(p, ""); else load("", ""); };

      let body;
      if (st.spagReportTab === "hotspots") {
        const list = d.spaghetti_hotspots || [];
        body = !list.length
          ? el("p", { class: "rg-ins-hint", text: "No spaghetti hotspots found — this repository is a clean DAG under the current filters." })
          : el("div", { class: "rg-spag-tbl-wrap" }, el("table", { class: "rg-spag-tbl" },
              el("thead", null, el("tr", null, el("th", { text: "#" }), el("th", { text: "File" }), el("th", { text: "Score" }), el("th", { text: "Why it's spaghetti" }), el("th", { text: "Symbols" }), el("th", { text: "Peers" }))),
              el("tbody", null, ...list.map((h, i) => el("tr", null,
                el("td", { class: "rg-num", text: String(i + 1) }),
                el("td", null, el("button", { class: "linkbtn", type: "button", text: h.path, on: { click: () => jumpFile(h.path) } })),
                el("td", { class: "rg-num rg-score", text: String(h.score) }),
                el("td", { text: (h.reasons || []).join(" · ") }),
                el("td", { class: "rg-num", text: rgFmt(h.symbols) }),
                el("td", { class: "rg-num", text: rgFmt(h.peers) }))))));
      } else if (st.spagReportTab === "clusters") {
        const list = d.spaghetti_clusters || [];
        body = !list.length
          ? el("p", { class: "rg-ins-hint", text: "Zero multi-file cycle clusters found." })
          : el("div", { class: "rg-spag-clusters" }, ...list.map((c, i) => el("div", { class: "rg-spag-cluster" },
              el("div", { class: "rg-spag-clhead" },
                el("strong", { text: `Cluster #${i + 1} — ${c.size} files` }),
                el("span", { class: "rg-spag-sub", text: `${rgFmt(c.edges)} internal cycle edges` })),
              el("div", { class: "rg-spag-clfiles" },
                ...(c.files || []).map(f => el("button", { class: "rg-chip", type: "button", text: f, on: { click: () => jumpFile(f) } })),
                c.total_files > (c.files || []).length ? el("span", { class: "rg-spag-sub", text: `+${c.total_files - c.files.length} more` }) : null))));
      } else if (st.spagReportTab === "pairs") {
        const fcs = d.folder_cycles || [], fls = d.file_cycles || [];
        body = (!fcs.length && !fls.length)
          ? el("p", { class: "rg-ins-hint", text: "No bidirectional folder or file pairs found." })
          : el("div", { class: "rg-spag-tbl-wrap" }, el("table", { class: "rg-spag-tbl" },
              el("thead", null, el("tr", null, el("th", { text: "Level" }), el("th", { text: "A ⇄ B" }), el("th", { text: "A → B" }), el("th", { text: "B → A" }))),
              el("tbody", null,
                ...fcs.map(c => el("tr", null,
                  el("td", { text: "Folder" }),
                  el("td", null, el("button", { class: "linkbtn", type: "button", text: `${c.a} ⇄ ${c.b}`, on: { click: () => jumpFolder(c.a) } })),
                  el("td", { class: "rg-num", text: rgFmt(c.a_to_b) }),
                  el("td", { class: "rg-num", text: rgFmt(c.b_to_a) }))),
                ...fls.map(c => el("tr", null,
                  el("td", { text: "File" }),
                  el("td", null, el("button", { class: "linkbtn", type: "button", text: `${c.a} ⇄ ${c.b}`, on: { click: () => jumpFile(c.a) } })),
                  el("td", { class: "rg-num", text: rgFmt(c.a_to_b) }),
                  el("td", { class: "rg-num", text: rgFmt(c.b_to_a) }))))));
      } else {
        body = el("textarea", { class: "rg-spag-md", readOnly: true, value: md, "aria-label": "Whole-repo spaghetti report Markdown" });
      }

      put(spagOverlay, el("div", { class: "rg-spag-card" }, headerWithActs, stats, filters, tabBar, body));
    }

    const spagReportBtn = el("button", {
      class: "btn sm",
      type: "button",
      "aria-pressed": "false",
      title: "Generate a full-repo readout of every cycle cluster, bidirectional pair, god file, and ranked spaghetti hotspot",
      text: "Repo spaghetti",
      on: { click: () => setSpaghettiReport(!st.spagReportOpen) },
    });

    const whatIfHost = el("div", { class: "cg-whatif-host", hidden: true });
    function syncWhatIfBar() {
      if (typeof CG_WHATIF === "undefined") return;
      whatIfBtn.setAttribute("aria-pressed", String(CG_WHATIF.active));
      canvas.classList.toggle("cg-whatif-mode", CG_WHATIF.active);
      whatIfHost.hidden = !CG_WHATIF.active;
      if (CG_WHATIF.active) {
        CG_WHATIF.renderBar(whatIfHost, source?.repo || source?.graph || "CodeGraph", st.nodes, st.edges, () => {
          syncWhatIfBar();
          scheduleDraw();
        });
      }
    }
    const whatIfBtn = el("button", {
      class: "btn sm",
      type: "button",
      "aria-pressed": "false",
      title: "Simulate cutting edges in-memory to see which cycles collapse before refactoring",
      text: "What-If",
      on: { click: () => { if (typeof CG_WHATIF === "undefined") return; CG_WHATIF.toggle(); syncWhatIfBar(); scheduleDraw(); } },
    });

    const trendHost = el("div", { class: "cg-trend-host", hidden: true });
    const trendBtn = el("button", {
      class: "btn sm",
      type: "button",
      "aria-pressed": "false",
      title: "View architecture health trendline (cycles, hotspots, god files over time)",
      text: "Health trend",
      on: { click: () => {
        if (typeof CG_INSIGHTS === "undefined") return;
        const open = trendHost.hidden;
        trendHost.hidden = !open;
        trendBtn.setAttribute("aria-pressed", String(open));
        if (open) CG_INSIGHTS.renderTrendPanel(trendHost, source?.repo || "", source?.graph || "");
      } },
    });

    const rightBar = el("div", { class: "rg-float-tr" }, spaghettiBtn, spagReportBtn, whatIfBtn, trendBtn, hideValBtn, hideExtBtn, auditToggle, controlsToggle, insToggle, fullBtn);

    const canvasBox = el("div", { class: "rg-canvas-box" },
      spagOverlay,
      trendHost,
      whatIfHost,
      canvas,
      tip,
      topBar,
      rightBar,
      controlsPop,
      zoomDock);

    stageWrap.classList.toggle("no-inspector", !st.inspectorOpen);
    put(stageWrap, canvasBox, inspector);

    put(area, stageWrap);

    activeInstance = { draw, fitView, state: st, focusNode, drillInto };
    area._rgInstance = activeInstance;
    if (opts && typeof opts.onScopeChange === "function") opts.onScopeChange(scope, file);
    renderInspector();
    requestAnimationFrame(() => fitView());
  }

  return { form, area, load };
}

function codeGraphBox(pr) {
  const view = graphViewer({ repo: pr.repo }, pr.sha);
  const blastHost = el("div", { class: "cg-pr-blast-host" });
  const panel = el("details", { class: "rg-panel", open: true },
    el("summary", { text: "Blast radius & code graph" }),
    blastHost,
    el("p", { class: "hint", text: "Explore callers, callees, and impacted modules from the latest indexed graph for this repository. GDScript is not indexed." }),
    view.form,
    view.area);
  if (typeof CG_INSIGHTS !== "undefined") {
    CG_INSIGHTS.renderPrBlastRadius(blastHost, pr, () => {
      if (S.drawer) closeDrawer();
      go("#codegraphs");
    });
  }
  let loaded = false;
  const ensureGraph = () => {
    if (loaded) drawReviewGraphs(panel);
    else { loaded = true; view.load(); }
  };
  panel.addEventListener("toggle", () => { if (panel.open) ensureGraph(); });
  return panel;
}

function drawReviewGraph(map) {
  if (map && map._rgInstance) map._rgInstance.draw();
}

function drawReviewGraphs(panel) {
  if (panel.open === false) return;
  panel.querySelectorAll(".rg-body").forEach(drawReviewGraph);
}

addEventListener("resize", debounce(() => document.querySelectorAll(".rg-panel").forEach(drawReviewGraphs), 120));
if (typeof MutationObserver === "function") {
  new MutationObserver(() => document.querySelectorAll(".rg-panel").forEach(drawReviewGraphs))
    .observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
}
const CG = { root: $("#codegraphs"), btn: $("#codegraphsBtn"), data: null, error: "", note: "", busy: "", wanted: "", shown: "", viewer: null, parts: null, drawn: "", prevHist: false, seq: 0, timer: null };
const CG_MAX_FILES = 500, CG_MAX_TEXT = 5000000, CG_MAX_FILE = 1000000;
const CG_UNSAFE = /[\x00-\x1f\x7f\\:]/;
const cgBytes = text => new TextEncoder().encode(text).length;
const CG_RULES = [
  ["Interactive canvas", "Drag the canvas to pan, scroll to zoom, drag any node to arrange it, and press Fit or 0 to re-center."],
  ["Multiple layouts", "Switch between Architecture (spatial constellation), Layered (left-to-right flow), and Radial (hub blast radius)."],
  ["Weighted edges", "Line thickness and midpoint badges reflect real connection volume, with bidirectional arcs separated cleanly."],
  ["Live filters", "Click node or edge chips in the key to toggle visibility, or type in Filter view to isolate items instantly."],
  ["Inspector & drill-down", "Click any node to inspect its symbols, inbound/outbound dependencies, and counts; double-click to open it."],
  ["Breadcrumb navigation", "Jump directly to any parent folder or return to the whole graph from the path bar."],
];
const demoGraphList = () => ({ graphs: [{ id: "demo", name: "sample-project", source: "upload", user: "you", created: nowS() - 3600, sha: "", files: 2, skipped: ["notes.txt"], skippedCount: 1, only: "" }],
  reviewed: [], repos: ["example/app"], job: null });
function demoCodeGraph(params) {
  const node = (kind, path, name, symbols) => ({ id: kind + ":" + path, kind, path, name, symbols, internal: 0 });
  if ("search" in params) return { ok: true, status: 200, body: { name: "sample-project", sha: "", results: [], hasMore: false } };
  const inside = !!params.scope || !!params.file;
  return { ok: true, status: 200, body: { name: "sample-project", sha: "", nodes: inside ? [node("file", "src/store.py", "store.py", 3)] : [node("folder", "src", "src", 3), node("file", "main.py", "main.py", 1)],
    links: inside ? [] : [{ source: "file:main.py", target: "folder:src", kind: "calls", count: 1 }] } };
}
async function apiGraphs() { return DEMO ? { ok: true, status: 200, body: demoGraphList() } : call("/review/api/graphs"); }
async function apiGraphChange(payload) {
  if (DEMO) throw new Error("the demo does not build or delete graphs");
  return postJson("/review/api/graphs", payload, AbortSignal.timeout(120000));
}
const graphWhy = e => (e.name === "TimeoutError" ? "the server did not answer in time" : plain(e.message).replace(/\.$/, ""));
async function readUpload(chosen) {
  const folder = s(chosen[0]?.webkitRelativePath).split("/").slice(0, -1)[0] || "";
  const files = [];
  let bytes = 0, left = 0;
  for (const file of chosen) {
    const path = folder ? file.webkitRelativePath.slice(folder.length + 1) : file.name;
    const parts = path.split("/");
    if (parts.some(part => part.startsWith(".") || part === "node_modules")) continue;
    if (file.size > CG_MAX_FILE || path.length > 300 || parts.some(part => part.length > 100 || cgBytes(part) > 255 || CG_UNSAFE.test(part))) { left++; continue; }
    const text = await file.text();
    const size = cgBytes(text);
    if (text.includes("\0") || size > CG_MAX_FILE) { left++; continue; }
    bytes += size;
    files.push({ path, text });
    if (files.length > CG_MAX_FILES || bytes > CG_MAX_TEXT) throw new Error(`that is more than ${CG_MAX_FILES} files or 5 MB of code, choose a smaller folder`);
  }
  if (!files.length) throw new Error("none of the chosen files can be uploaded: hidden files, files over 1 MB and files that are not text are left out");
  const name = folder || files[0].path + (files.length > 1 ? ` and ${files.length - 1} more` : "");
  return { name: name.slice(0, 120), files, left };
}
function takeGraphs(body) {
  if (!Array.isArray(body.graphs)) throw new Error("the server's answer was incomplete");
  CG.data = body; CG.error = "";
  if (CG.shown.startsWith("graph:") && !body.graphs.some(graph => "graph:" + graph.id === CG.shown)) closeGraphView();
  const job = body.job;
  if (!CG.wanted || (job?.id === CG.wanted && job.status === "building")) return;
  const made = body.graphs.find(graph => graph.id === CG.wanted);
  if (!made && job?.id !== CG.wanted) CG.note = "The graph you started did not finish. Start it again.";
  CG.wanted = "";
  if (made && !CG.root.hidden) showGraph(savedEntry(made));
}
function pollGraphs() {
  clearTimeout(CG.timer);
  if (!CG.root.hidden && !document.hidden && (CG.data?.job?.status === "building" || (CG.wanted && CG.error))) CG.timer = setTimeout(loadGraphs, 2000);
}
async function loadGraphs() {
  const seq = ++CG.seq;
  clearTimeout(CG.timer);
  try {
    const r = await apiGraphs();
    if (seq !== CG.seq) return;
    if (!r.ok) throw new Error(r.status === 404 ? "this server has no Code graphs page yet, update it" : s(r.body.error) || "HTTP " + r.status);
    takeGraphs(r.body);
  } catch (e) {
    if (seq !== CG.seq) return;
    CG.error = "Could not load the code graphs: " + graphWhy(e) + ".";
  }
  paintGraphs(); pollGraphs();
}
async function sendGraph(payload, doing) {
  CG.busy = doing; paintGraphs();
  try {
    const body = await apiGraphChange(payload);
    CG.seq++;
    if (payload.action !== "delete") CG.wanted = s(body.job?.id);
    takeGraphs(body);
  } catch (e) {
    toast("Could not " + (payload.action === "delete" ? "delete the graph" : "start the graph") + ": " + graphWhy(e) + ".", "bad");
    loadGraphs();
  }
  CG.busy = ""; paintGraphs(); pollGraphs();
}
async function uploadGraph(chosen) {
  if (!chosen.length) return;
  CG.busy = "Reading the files…"; CG.note = ""; paintGraphs();
  let upload;
  try { upload = await readUpload(chosen); }
  catch (e) { CG.busy = ""; paintGraphs(); return toast("Could not upload: " + graphWhy(e) + ".", "bad"); }
  CG.note = upload.left ? `${upload.left} file${upload.left === 1 ? " was" : "s were"} left out of the upload (over 1 MB, not text, or an unusual name).` : "";
  return sendGraph({ action: "upload", name: upload.name, files: upload.files }, "Uploading…");
}
function savedEntry(graph) {
  const how = graph.source === "upload" ? "Uploaded" : "Built from the repository";
  const parts = [`${how}${graph.user ? " by " + graph.user : ""} ${rel(graph.created * 1000)}`, `${graph.files} file${graph.files === 1 ? "" : "s"}`, graph.sha ? "commit " + graph.sha.slice(0, 12) : ""];
  const more = graph.skippedCount - graph.skipped.length;
  const skipped = graph.skippedCount ? `Not in the graph (CodeGraph cannot read them): ${graph.skipped.join(", ")}${more > 0 ? ` and ${more} more` : ""}.` : "";
  return { key: "graph:" + graph.id, id: graph.id, title: graph.name, detail: parts.filter(Boolean).join(" · "), skipped, source: { graph: graph.id }, only: graph.only, repo: graph.source === "repository" ? graph.name : "" };
}
const reviewedEntry = item => ({ key: "repo:" + item.repo, title: item.repo, detail: `From the review of PR #${item.number} · commit ${s(item.sha).slice(0, 12)}`, source: { repo: item.repo }, only: "" });
function closeGraphView() {
  CG.shown = ""; CG.viewer = null;
  if (CG.root) CG.root.classList.remove("cg-has-view");
  if (CG.parts) put(CG.parts.view);
}
function showGraph(entry) {
  const view = graphViewer(entry.source);
  const title = el("h3", { tabindex: "-1", text: entry.title });
  const repUrl = entry.id ? `/review/api/report/repo?graph=${encodeURIComponent(entry.id)}` : (entry.repo ? `/review/api/report/repo?repo=${encodeURIComponent(entry.repo)}` : "");
  CG.shown = entry.key;
  CG.viewer = el("section", { class: "cg-card rg-panel cg-full-panel", "aria-label": "Graph of " + entry.title },
    el("div", { class: "cg-top cg-full-bar" },
      title,
      el("div", { class: "gl-view-seg" },
        repUrl ? el("a", { class: "btn sm", href: repUrl, target: "_blank", rel: "noopener noreferrer", text: "HTML Report" }) : null,
        repUrl ? el("a", { class: "btn sm", href: repUrl + "&download=1", text: "Download HTML" }) : null,
        el("button", { class: "btn sm", type: "button", text: "Close graph", on: { click: () => { closeGraphView(); paintGraphs(); CG.root.querySelector("h2").focus(); } } }))),
    view.area);
  if (CG.root) CG.root.classList.add("cg-has-view");
  put(CG.parts.view, CG.viewer);
  view.load("", entry.only || "");
  paintGraphs();
  title.focus();
}
function graphRow(entry) {
  const repUrl = entry.id ? `/review/api/report/repo?graph=${encodeURIComponent(entry.id)}` : (entry.repo ? `/review/api/report/repo?repo=${encodeURIComponent(entry.repo)}` : "");
  const isOpen = CG.shown === entry.key;
  const srcLabel = entry.repo ? "Repository" : entry.id ? "Uploaded" : "PR review";
  const srcCls = entry.repo ? "" : entry.id ? " up" : " pr";
  return el("li", { class: "cg-graph-card" + (isOpen ? " is-open" : "") },
    el("div", { class: "cg-graph-meta" },
      el("div", { class: "cg-graph-head" },
        el("h4", { class: "cg-graph-title", text: entry.title }),
        el("span", { class: "cg-source-pill" + srcCls, text: srcLabel })),
      el("span", { class: "cg-detail", text: entry.detail }),
      entry.skipped ? el("span", { class: "cg-detail", text: entry.skipped }) : null),
    el("div", { class: "cg-graph-actions" },
      el("button", { class: "btn sm primary", type: "button", "aria-label": "Open the graph of " + entry.title, "aria-pressed": String(isOpen), dataset: { fid: "open-" + entry.key }, text: isOpen ? "Viewing" : "Open graph", on: { click: () => showGraph(entry) } }),
      repUrl ? el("a", { class: "btn sm", href: repUrl, target: "_blank", rel: "noopener noreferrer", text: "HTML Report" }) : null,
      entry.repo ? el("button", { class: "btn sm", type: "button", "aria-label": "Refresh the graph of " + entry.title, dataset: { fid: "refresh-" + entry.key }, text: "Refresh",
        on: { click: () => { CG.note = ""; sendGraph({ action: "refresh", id: entry.id, repo: entry.repo }, "Starting…"); } } }) : null,
      entry.id ? el("button", { class: "linkbtn", type: "button", "aria-label": "Delete the graph of " + entry.title, dataset: { fid: "delete-" + entry.key }, text: "Delete",
        on: { click: () => { if (confirm(`Delete the graph "${entry.title}"?`)) sendGraph({ action: "delete", id: entry.id }, "Deleting…"); } } }) : null));
}
function paintGraphList() {
  const box = CG.parts.list;
  const entries = CG.data ? [...CG.data.graphs.map(savedEntry), ...CG.data.reviewed.map(reviewedEntry)] : [];
  const q = (CG.filter || "").trim().toLowerCase();
  const visible = q ? entries.filter(e => `${e.title} ${e.detail}`.toLowerCase().includes(q)) : entries;
  if (CG.parts.count) CG.parts.count.textContent = String(entries.length);
  const drawn = JSON.stringify([!!CG.data, CG.shown, q, visible]);
  if (drawn === CG.drawn) return;
  CG.drawn = drawn;
  const had = box.contains(document.activeElement) ? document.activeElement : null;
  put(box, !CG.data ? (CG.error ? null : el("p", { class: "cg-detail", text: "Loading graphs…" }))
    : visible.length ? el("ul", { class: "cg-grid" }, ...visible.map(graphRow))
    : el("div", { class: "cg-empty" },
      el("b", { text: entries.length ? "No graphs match your filter" : "No saved graphs yet" }),
      el("p", { text: entries.length ? "Clear the search filter to see all saved graphs." : "Build a graph from a connected repository or upload local code above." })));
  if (!had) return;
  const same = [...box.querySelectorAll("[data-fid]")].find(node => node.dataset.fid === had.dataset.fid);
  (same || CG.root.querySelector("h2")).focus({ preventScroll: true });
}
function buildGraphsPage() {
  const chooser = (title, sub, folder) => {
    const input = el("input", { type: "file", multiple: true, "aria-label": title, on: { change: () => { const chosen = [...input.files]; input.value = ""; uploadGraph(chosen); } } });
    if (folder) input.setAttribute("webkitdirectory", "");
    return { input, tile: el("label", { class: "cg-upload-tile" }, el("b", { text: title }), el("span", { text: sub }), input) };
  };
  const files = chooser("Choose files", "Select one or more source files", false);
  const folder = chooser("Choose folder", "Upload an entire project directory", true);
  const uploadCard = el("section", { class: "cg-studio-card", "aria-label": "Upload local code",
    on: {
      dragover: e => { e.preventDefault(); uploadCard.classList.add("is-drop"); },
      dragleave: () => uploadCard.classList.remove("is-drop"),
      drop: e => { e.preventDefault(); uploadCard.classList.remove("is-drop"); if (e.dataTransfer?.files?.length) uploadGraph([...e.dataTransfer.files]); },
    } },
    el("div", { class: "cg-studio-head" }, el("h3", { text: "Upload local code" })),
    el("p", { class: "cg-studio-sub", text: "Drop files here or pick a local folder. Source files are deleted once indexed; paths, symbols, signatures, and doc comments are kept." }),
    el("div", { class: "cg-upload-grid" }, files.tile, folder.tile));
  const repo = el("select", { "aria-label": "Repository to build a graph from" });
  const build = el("button", { class: "btn primary", type: "button", text: "Build graph", on: { click: () => { if (repo.value) { CG.note = ""; sendGraph({ action: "build", repo: repo.value }, "Starting…"); } } } });
  const status = el("div", { class: "cg-status", role: "status" });
  const repoCard = el("section", { class: "cg-studio-card", "aria-label": "Build from a repository" },
    el("div", { class: "cg-studio-head" }, el("h3", { text: "Build from a repository" })),
    el("p", { class: "cg-studio-sub", text: "Index a connected repository on the server so everyone signed in can explore its architecture, dependencies, and hotspots." }),
    el("div", { class: "cg-repo-row" }, repo, build),
    status);
  const shortcuts = el("section", { class: "cg-shortcuts", "aria-label": "Graph controls", hidden: true },
    el("div", { class: "cg-shortcuts-head" }, el("h3", { text: "Graph controls & shortcuts" }),
      el("button", { class: "btn sm", type: "button", text: "Hide", on: { click: () => { shortcuts.hidden = true; shortcutsBtn.setAttribute("aria-expanded", "false"); } } })),
    el("ol", { class: "cg-rules" }, ...CG_RULES.map(([name, rule]) => el("li", null, el("b", { text: name }), el("span", { text: rule })))));
  const shortcutsBtn = el("button", { class: "btn", type: "button", "aria-expanded": "false", text: "Shortcuts", on: { click: () => { shortcuts.hidden = !shortcuts.hidden; shortcutsBtn.setAttribute("aria-expanded", String(!shortcuts.hidden)); } } });
  const count = el("span", { class: "cg-count-pill", text: "0" });
  const filter = el("input", { class: "cg-filter", type: "search", placeholder: "Filter saved graphs…", "aria-label": "Filter saved graphs", on: { input: () => { CG.filter = filter.value; paintGraphList(); } } });
  const list = el("div"), view = el("div", { class: "cg-view-host" });
  CG.parts = { files: files.input, folder: folder.input, repo, build, status, list, view, count, repos: "" };
  put(CG.root, el("div", { class: "cg-shell" },
    workspaceHeading("Code graphs", "cgTitle", "Explore how files, symbols, and dependencies fit together across connected repositories.",
      el("a", { class: "btn", href: "#audits", text: "Audits →" }),
      shortcutsBtn,
      el("button", { class: "btn", type: "button", text: "← Back", on: { click: leavePage } })),
    shortcuts,
    el("div", { class: "cg-studio" }, repoCard, uploadCard),
    view,
    el("section", { class: "cg-card", "aria-label": "Saved graphs" },
      el("div", { class: "cg-saved-head" }, el("div", { class: "cg-saved-title" }, el("h3", { text: "Saved graphs" }), count), filter),
      list)));
}
function paintGraphs() {
  if (CG.root.hidden || !CG.parts) return;
  const { files, folder, repo, build, status } = CG.parts;
  const job = CG.data?.job, building = job?.status === "building", off = !CG.data || building || !!CG.busy;
  const repos = (CG.data?.repos || []).join("\n");
  if (repos !== CG.parts.repos) {
    const chosen = repo.value;
    put(repo, ...(CG.data.repos || []).map(name => el("option", { value: name, text: name })));
    if (CG.data.repos.includes(chosen)) repo.value = chosen;
    CG.parts.repos = repos;
    if (typeof syncAuditRepos === "function") syncAuditRepos();
  }
  files.disabled = folder.disabled = off;
  repo.disabled = build.disabled = off || !repos;
  const say = [
    CG.error ? el("div", { class: "callout warn" }, CG.error + " ", el("button", { class: "btn sm", type: "button", text: "Try again", on: { click: loadGraphs } })) : null,
    CG.busy ? el("p", { text: CG.busy }) : null,
    building ? el("p", { text: `Building a graph of ${job.name}… ${job.stage || "A large repository can take several minutes."}` }) : null,
    job?.status === "failed" ? el("div", { class: "callout bad", text: `Could not build a graph of ${job.name}: ${job.error}` }) : null,
    CG.note ? el("p", { class: "cg-detail", text: CG.note }) : null,
  ];
  const said = say.map(node => node?.textContent || "").join("|");
  if (said !== CG.parts.said) { put(status, ...say); CG.parts.said = said; }  // unchanged text is not announced again
  paintGraphList();
}
function hideGraphsPage() {
  clearTimeout(CG.timer);
  CG.root.hidden = true; CG.btn.setAttribute("aria-pressed", "false");
  if (route().page === "codegraphs") history.replaceState(null, "", location.pathname + location.search);
}
function openGraphs() {
  if (!CG.root.hidden) return paintGraphs();
  closeEffortMenu(false);
  if (S.drawer) closeDrawer();
  CG.prevHist = H.on;
  if (H.on) { closeHist(); H.bar.hidden = H.wrap.hidden = true; }
  for (const id of ["notices", "stats"]) { const n = document.getElementById(id); if (n) n.hidden = true; }
  document.querySelector(".toolbar:not(#histbar)").hidden = true;
  $("#tablewrap").hidden = true;
  CG.root.hidden = false;
  CG.btn.setAttribute("aria-pressed", "true");
  if (!CG.parts) buildGraphsPage();
  paintGraphs();
  loadGraphs();
  if (CG.viewer) drawReviewGraphs(CG.viewer);
  CG.root.scrollTop = 0;
  CG.root.querySelector("h2").focus();
}
function closeGraphs(refocus) {
  if (CG.root.hidden) return;
  hideGraphsPage();
  showHistory(CG.prevHist);
  if (refocus) CG.btn.focus();
}
const CG_INSIGHTS = (() => {
  const SVG_NS = "http://www.w3.org/2000/svg";

  const SERIES = [
    { key: "hotspots", label: "Hotspots", short: "hotspots", color: "var(--ember, #f87171)" },
    { key: "spaghetti_clusters", label: "Cycle clusters", short: "cycles", color: "var(--brass, #fbbf24)" },
    { key: "bidirectional_pairs", label: "Bidirectional pairs", short: "bidir", color: "var(--rg-violet, #a78bfa)" },
    { key: "god_files", label: "God files", short: "god files", color: "var(--signal, #60a5fa)" },
  ];

  function makeSvg(tag, attrs, ...kids) {
    const node = document.createElementNS(SVG_NS, tag);
    if (attrs) {
      for (const [k, v] of Object.entries(attrs)) {
        if (v !== undefined && v !== null) node.setAttribute(k, String(v));
      }
    }
    for (const kid of kids) {
      if (kid !== null && kid !== undefined && kid !== false) node.append(kid);
    }
    return node;
  }

  function svgTitle(text) {
    const t = document.createElementNS(SVG_NS, "title");
    t.textContent = String(text || "");
    return t;
  }

  async function fetchJson(url) {
    if (typeof api === "function") {
      const res = await api(url);
      if (res && typeof res === "object" && "ok" in res && "body" in res) {
        if (!res.ok) throw new Error(String((res.body && res.body.error) || ("HTTP " + res.status)));
        return res.body;
      }
      return res;
    }
    const res = await call(url);
    if (!res.ok) throw new Error(String((res.body && res.body.error) || ("HTTP " + res.status)));
    return res.body;
  }

  function fmtDateShort(ts) {
    const n = Number(ts);
    if (!Number.isFinite(n) || n <= 0) return "";
    const d = new Date(n < 1e12 ? n * 1000 : n);
    return d.toLocaleDateString(undefined, { month: "short", day: "numeric" });
  }

  function fmtDateFull(ts) {
    const n = Number(ts);
    if (!Number.isFinite(n) || n <= 0) return "";
    const d = new Date(n < 1e12 ? n * 1000 : n);
    return d.toLocaleString();
  }

  function fmtSha(sha) {
    const t = String(sha || "").trim();
    return t ? t.slice(0, 7) : "";
  }

  function baseName(fp) {
    const t = String(fp || "");
    const idx = t.lastIndexOf("/");
    return idx >= 0 ? t.slice(idx + 1) : t;
  }

  function buildDeltaPill(deltaVal, label) {
    const n = Number(deltaVal) || 0;
    const cls = n < 0 ? "is-good" : n > 0 ? "is-bad" : "is-flat";
    const sign = n > 0 ? "+" : "";
    return el("span", { class: "cgi-delta " + cls, text: `${sign}${n} ${label}` });
  }

  function buildTrendSvg(snapshots) {
    const W = 560;
    const H = 156;
    const padL = 34;
    const padR = 14;
    const padT = 14;
    const padB = 24;
    const plotW = W - padL - padR;
    const plotH = H - padT - padB;

    let maxVal = 1;
    for (const snap of snapshots) {
      for (const s of SERIES) {
        const v = Number(snap[s.key]) || 0;
        if (v > maxVal) maxVal = v;
      }
    }

    const count = snapshots.length;
    const xAt = idx => (count <= 1 ? padL + plotW / 2 : padL + (idx / (count - 1)) * plotW);
    const yAt = val => padT + plotH - ((Number(val) || 0) / maxVal) * plotH;

    const gridGroup = makeSvg("g", { class: "cgi-grid" });
    const ticks = [0, Math.round(maxVal / 2), maxVal];
    const seenTicks = new Set();
    for (const tv of ticks) {
      if (seenTicks.has(tv)) continue;
      seenTicks.add(tv);
      const y = yAt(tv);
      gridGroup.append(
        makeSvg("line", { x1: padL, y1: y.toFixed(1), x2: W - padR, y2: y.toFixed(1), class: "cgi-grid-line" }),
        makeSvg("text", { x: padL - 6, y: (y + 3.5).toFixed(1), "text-anchor": "end", class: "cgi-axis-lbl" }, String(tv))
      );
    }

    const firstLbl = fmtDateShort(snapshots[0].ts);
    const lastLbl = fmtDateShort(snapshots[count - 1].ts);
    if (firstLbl) {
      gridGroup.append(makeSvg("text", { x: padL, y: H - 5, "text-anchor": "start", class: "cgi-axis-lbl" }, firstLbl));
    }
    if (lastLbl && count > 1) {
      gridGroup.append(makeSvg("text", { x: W - padR, y: H - 5, "text-anchor": "end", class: "cgi-axis-lbl" }, lastLbl));
    }

    const linesGroup = makeSvg("g", { class: "cgi-lines" });
    const dotsGroup = makeSvg("g", { class: "cgi-dots" });

    for (const series of SERIES) {
      const pts = snapshots.map((snap, i) => [xAt(i), yAt(snap[series.key])]);
      if (pts.length > 1) {
        const d = pts.map((p, i) => `${i === 0 ? "M" : "L"}${p[0].toFixed(1)} ${p[1].toFixed(1)}`).join(" ");
        linesGroup.append(
          makeSvg("path", {
            d,
            fill: "none",
            stroke: series.color,
            "stroke-width": "2",
            "stroke-linejoin": "round",
            "stroke-linecap": "round",
            class: "cgi-line",
          })
        );
      }

      for (let i = 0; i < snapshots.length; i++) {
        const snap = snapshots[i];
        const val = Number(snap[series.key]) || 0;
        const sha = fmtSha(snap.commit_sha);
        const when = fmtDateFull(snap.ts);
        const tip = [
          `${series.label}: ${val}`,
          sha ? `commit ${sha}` : "",
          when,
        ].filter(Boolean).join(" - ");
        dotsGroup.append(
          makeSvg("circle", {
            cx: pts[i][0].toFixed(1),
            cy: pts[i][1].toFixed(1),
            r: count > 24 ? "2.6" : "3.4",
            fill: series.color,
            class: "cgi-dot",
          }, svgTitle(tip))
        );
      }
    }

    return makeSvg(
      "svg",
      {
        viewBox: `0 0 ${W} ${H}`,
        class: "cgi-trend-svg",
        role: "img",
        "aria-label": "Architecture health trendline chart",
      },
      gridGroup,
      linesGroup,
      dotsGroup
    );
  }

  async function renderTrendPanel(host, repo, graphId) {
    if (!host) return;
    put(host, el("div", { class: "cgi-card cgi-trend is-loading" },
      el("div", { class: "cgi-muted", text: "Loading architecture health trend..." })
    ));

    const qs = new URLSearchParams();
    if (repo) qs.set("repo", String(repo));
    if (graphId) qs.set("graph_id", String(graphId));

    let data;
    try {
      data = await fetchJson("/review/api/codegraph/health?" + qs.toString());
    } catch (err) {
      put(host, el("div", { class: "cgi-card cgi-trend is-error" },
        el("div", { class: "cgi-err", text: "Health trend unavailable: " + (err && err.message ? err.message : "request failed") })
      ));
      return;
    }

    const snaps = Array.isArray(data && data.snapshots) ? data.snapshots : [];
    const delta = (data && data.delta && typeof data.delta === "object") ? data.delta : {};

    if (!snaps.length) {
      put(host, el("div", { class: "cgi-card cgi-trend is-empty" },
        el("div", { class: "cgi-head" },
          el("h4", { class: "cgi-title", text: "Architecture Health Trendline" })
        ),
        el("div", { class: "cgi-muted", text: "No health snapshots recorded yet for this repository." })
      ));
      return;
    }

    const latest = snaps[snaps.length - 1];
    const subParts = [`${snaps.length} ${snaps.length === 1 ? "snapshot" : "snapshots"}`];
    if (latest.files) subParts.push(`${latest.files} files`);
    const latestSha = fmtSha(latest.commit_sha);
    if (latestSha) subParts.push(latestSha);

    const deltaBar = el("div", { class: "cgi-deltas" },
      buildDeltaPill(delta.hotspots, "hotspots"),
      buildDeltaPill(delta.spaghetti_clusters, "cycles"),
      buildDeltaPill(delta.bidirectional_pairs, "bidir"),
      buildDeltaPill(delta.god_files, "god files")
    );

    const legend = el("div", { class: "cgi-legend" },
      ...SERIES.map(s => el("span", { class: "cgi-leg-item" },
        el("span", { class: "cgi-leg-swatch", style: { background: s.color } }),
        el("span", { text: `${s.label}: ${Number(latest[s.key]) || 0}` })
      ))
    );

    const chartWrap = el("div", { class: "cgi-chart-wrap" }, buildTrendSvg(snaps));

    put(host, el("section", { class: "cgi-card cgi-trend" },
      el("div", { class: "cgi-head" },
        el("div", { class: "cgi-head-main" },
          el("h4", { class: "cgi-title", text: "Architecture Health Trendline" }),
          el("span", { class: "cgi-sub", text: subParts.join(" - ") })
        ),
        deltaBar
      ),
      chartWrap,
      legend
    ));
  }

  async function renderPrBlastRadius(host, pr, onOpenGraph) {
    if (!host || !pr || !pr.repo || pr.number === undefined || pr.number === null) return;
    put(host, el("div", { class: "cgi-card cgi-blast is-loading" },
      el("div", { class: "cgi-muted", text: "Calculating PR blast radius..." })
    ));

    const qs = new URLSearchParams({
      repo: String(pr.repo),
      number: String(pr.number),
    });

    let data;
    try {
      data = await fetchJson("/review/api/pr/blast-radius?" + qs.toString());
    } catch (err) {
      put(host, el("div", { class: "cgi-card cgi-blast is-empty" },
        el("div", { class: "cgi-muted", text: "Blast radius unavailable: " + (err && err.message ? err.message : "no CodeGraph index") })
      ));
      return;
    }

    const risk = String((data && data.risk) || "low").toLowerCase();
    const riskCls = ["low", "medium", "high", "critical"].includes(risk) ? "is-" + risk : "is-low";
    const score = Number(data && data.score) || 0;
    const matched = Array.isArray(data && data.matched_files) ? data.matched_files : [];
    const unmatched = Number(data && data.unmatched_count) || 0;
    const directCallers = Array.isArray(data && data.direct_callers) ? data.direct_callers : [];
    const twoHop = Number(data && data.two_hop_count) || 0;
    const modules = Array.isArray(data && data.affected_modules) ? data.affected_modules : [];
    const inCycles = Array.isArray(data && data.in_cycles) ? data.in_cycles : [];
    const inHotspots = Array.isArray(data && data.in_hotspots) ? data.in_hotspots : [];
    const summaryText = String((data && data.summary) || "");

    const stats = el("div", { class: "cgi-stats" },
      el("div", { class: "cgi-stat" },
        el("b", { text: String(matched.length) }),
        el("span", { text: unmatched > 0 ? `Matched (+${unmatched} unindexed)` : "Matched files" })
      ),
      el("div", { class: "cgi-stat" },
        el("b", { text: String(directCallers.length) }),
        el("span", { text: "1-hop callers" })
      ),
      el("div", { class: "cgi-stat" },
        el("b", { text: String(twoHop) }),
        el("span", { text: "2-hop dependents" })
      ),
      el("div", { class: "cgi-stat" },
        el("b", { text: String(modules.length) }),
        el("span", { text: "Affected modules" })
      )
    );

    const warnNodes = [];
    if (inCycles.length) {
      const preview = inCycles.slice(0, 3).map(baseName).join(", ") + (inCycles.length > 3 ? ` +${inCycles.length - 3}` : "");
      warnNodes.push(
        el("div", { class: "cgi-warn is-cycle" },
          el("strong", { text: `Cycle cluster (${inCycles.length}): ` }),
          el("span", { text: preview })
        )
      );
    }
    if (inHotspots.length) {
      const preview = inHotspots.slice(0, 3).map(baseName).join(", ") + (inHotspots.length > 3 ? ` +${inHotspots.length - 3}` : "");
      warnNodes.push(
        el("div", { class: "cgi-warn is-hotspot" },
          el("strong", { text: `Spaghetti hotspot (${inHotspots.length}): ` }),
          el("span", { text: preview })
        )
      );
    }

    const modWrap = modules.length
      ? el("div", { class: "cgi-mods" },
          el("span", { class: "cgi-mods-lbl", text: "Modules:" }),
          ...modules.slice(0, 6).map(m => el("span", { class: "cgi-chip", text: String(m) })),
          modules.length > 6 ? el("span", { class: "cgi-chip is-more", text: `+${modules.length - 6}` }) : null
        )
      : null;

    const openBtn = typeof onOpenGraph === "function"
      ? el("button", {
          type: "button",
          class: "btn sm cgi-open-btn",
          text: "View PR in CodeGraph",
          on: { click: () => onOpenGraph(data) },
        })
      : null;

    put(host, el("section", { class: "cgi-card cgi-blast " + riskCls },
      el("div", { class: "cgi-head" },
        el("div", { class: "cgi-head-main" },
          el("h4", { class: "cgi-title", text: "Blast Radius" }),
          el("span", { class: "cgi-risk " + riskCls, text: `${risk.toUpperCase()} (${score}/100)` })
        ),
        openBtn
      ),
      summaryText ? el("p", { class: "cgi-summary", text: summaryText }) : null,
      stats,
      warnNodes.length ? el("div", { class: "cgi-warns" }, ...warnNodes) : null,
      modWrap
    ));
  }

  return {
    renderTrendPanel,
    renderPrBlastRadius,
  };
})();

if (typeof window !== "undefined") window.CG_INSIGHTS = CG_INSIGHTS;

const CG_WHATIF = (() => {
  const KEY_SEP = "\t";

  function edgeKey(src, dst) {
    return String(src) + KEY_SEP + String(dst);
  }

  function edgeEndpoints(e) {
    if (!e) return null;
    const src = e.source !== undefined ? e.source : e.src;
    const dst = e.target !== undefined ? e.target : e.dst;
    if (src === undefined || src === null || dst === undefined || dst === null) return null;
    return { src: String(src), dst: String(dst) };
  }

  function buildNodeIndex(nodes, edges) {
    const byId = new Map();
    if (Array.isArray(nodes) && nodes.length > 0) {
      for (const n of nodes) {
        if (typeof n === "string") {
          byId.set(n, { id: n, name: n, path: n });
        } else if (n && n.id !== undefined && n.id !== null) {
          byId.set(String(n.id), n);
        }
      }
    } else if (Array.isArray(edges)) {
      for (const e of edges) {
        const ep = edgeEndpoints(e);
        if (!ep) continue;
        if (!byId.has(ep.src)) byId.set(ep.src, { id: ep.src, name: ep.src, path: ep.src });
        if (!byId.has(ep.dst)) byId.set(ep.dst, { id: ep.dst, name: ep.dst, path: ep.dst });
      }
    }
    return byId;
  }

  function nodeLabel(byId, id) {
    const n = byId.get(id);
    if (!n) return id;
    return String(n.name || n.label || n.path || id);
  }

  function nodePath(byId, id) {
    const n = byId.get(id);
    if (!n) return id;
    return String(n.path || n.name || id);
  }

  function evaluateGraph(byId, edges, cutSet) {
    const adj = new Map();
    for (const id of byId.keys()) adj.set(id, []);

    const dirEdges = new Set();
    for (const e of edges || []) {
      const ep = edgeEndpoints(e);
      if (!ep || ep.src === ep.dst) continue;
      if (!adj.has(ep.src) || !adj.has(ep.dst)) continue;
      const k = edgeKey(ep.src, ep.dst);
      if (cutSet && cutSet.has(k)) continue;
      if (dirEdges.has(k)) continue;
      dirEdges.add(k);
      adj.get(ep.src).push(ep.dst);
    }

    let bidir = 0;
    for (const k of dirEdges) {
      const sep = k.indexOf(KEY_SEP);
      const src = k.slice(0, sep);
      const dst = k.slice(sep + 1);
      if (src < dst && dirEdges.has(edgeKey(dst, src))) bidir++;
    }

    let nextIdx = 0;
    const index = new Map();
    const low = new Map();
    const onStack = new Set();
    const tarjanStack = [];
    const sccs = [];

    for (const start of adj.keys()) {
      if (index.has(start)) continue;
      const callStack = [{ v: start, neighbors: adj.get(start), ni: 0 }];
      index.set(start, nextIdx);
      low.set(start, nextIdx);
      nextIdx++;
      tarjanStack.push(start);
      onStack.add(start);

      while (callStack.length > 0) {
        const frame = callStack[callStack.length - 1];
        const v = frame.v;
        if (frame.ni < frame.neighbors.length) {
          const w = frame.neighbors[frame.ni++];
          if (!index.has(w)) {
            index.set(w, nextIdx);
            low.set(w, nextIdx);
            nextIdx++;
            tarjanStack.push(w);
            onStack.add(w);
            callStack.push({ v: w, neighbors: adj.get(w), ni: 0 });
          } else if (onStack.has(w)) {
            const lv = low.get(v);
            const iw = index.get(w);
            if (iw < lv) low.set(v, iw);
          }
        } else {
          callStack.pop();
          if (callStack.length > 0) {
            const parent = callStack[callStack.length - 1].v;
            const lp = low.get(parent);
            const lv = low.get(v);
            if (lv < lp) low.set(parent, lv);
          }
          if (low.get(v) === index.get(v)) {
            const comp = [];
            let w;
            do {
              w = tarjanStack.pop();
              onStack.delete(w);
              comp.push(w);
            } while (w !== v);
            sccs.push(comp);
          }
        }
      }
    }

    const cycleComps = sccs.filter(c => c.length >= 2);
    const compOf = new Map();
    let cycleNodes = 0;
    cycleComps.forEach((comp, ci) => {
      cycleNodes += comp.length;
      for (const id of comp) compOf.set(id, ci);
    });

    return {
      metrics: {
        cycles: cycleComps.length,
        cycleNodes,
        bidir,
        edges: dirEdges.size,
      },
      cycleComps,
      compOf,
    };
  }

  function formatDelta(d) {
    if (d > 0) return "+" + d;
    return String(d);
  }

  function notify(msg) {
    if (typeof toast === "function") toast(msg);
  }

  const api = {
    active: false,
    cuts: new Set(),

    toggle() {
      api.active = !api.active;
      return api.active;
    },

    isCut(src, dst) {
      return api.cuts.has(edgeKey(src, dst));
    },

    toggleEdge(src, dst) {
      const k = edgeKey(src, dst);
      if (api.cuts.has(k)) {
        api.cuts.delete(k);
        return false;
      }
      api.cuts.add(k);
      return true;
    },

    reset() {
      api.cuts.clear();
    },

    analyze(nodes, edges) {
      const byId = buildNodeIndex(nodes, edges);
      const beforeEval = evaluateGraph(byId, edges, null);
      const afterEval = evaluateGraph(byId, edges, api.cuts);

      const brokenCycles = [];
      for (const comp of beforeEval.cycleComps) {
        const groupCounts = new Map();
        let remainingInCycle = 0;
        for (const id of comp) {
          if (afterEval.compOf.has(id)) {
            remainingInCycle++;
            const ci = afterEval.compOf.get(id);
            groupCounts.set(ci, (groupCounts.get(ci) || 0) + 1);
          }
        }
        let maxSameComp = 0;
        for (const cnt of groupCounts.values()) {
          if (cnt > maxSameComp) maxSameComp = cnt;
        }
        if (maxSameComp < comp.length) {
          brokenCycles.push({
            nodes: comp.slice(),
            labels: comp.map(id => nodeLabel(byId, id)),
            size: comp.length,
            remainingInCycle,
            fullyBroken: remainingInCycle === 0,
          });
        }
      }

      const cutList = [];
      for (const k of api.cuts) {
        const sep = k.indexOf(KEY_SEP);
        if (sep < 0) continue;
        const src = k.slice(0, sep);
        const dst = k.slice(sep + 1);
        cutList.push({
          src,
          dst,
          srcLabel: nodeLabel(byId, src),
          dstLabel: nodeLabel(byId, dst),
        });
      }

      return {
        before: beforeEval.metrics,
        after: afterEval.metrics,
        delta: {
          cycles: afterEval.metrics.cycles - beforeEval.metrics.cycles,
          cycleNodes: afterEval.metrics.cycleNodes - beforeEval.metrics.cycleNodes,
          bidir: afterEval.metrics.bidir - beforeEval.metrics.bidir,
          cutCount: cutList.length,
        },
        brokenCycles,
        cutList,
      };
    },

    buildPlanMarkdown(graphName, nodes, edges) {
      const byId = buildNodeIndex(nodes, edges);
      const edgeMeta = new Map();
      for (const e of edges || []) {
        const ep = edgeEndpoints(e);
        if (!ep) continue;
        const k = edgeKey(ep.src, ep.dst);
        if (!edgeMeta.has(k)) edgeMeta.set(k, e);
      }

      const res = api.analyze(nodes, edges);
      const title = graphName ? String(graphName) : "CodeGraph";
      const today = new Date().toISOString().slice(0, 10);

      const lines = [
        `# What-If Refactor Plan — ${title}`,
        "",
        `- **Generated:** ${today}`,
        `- **Simulated cuts:** ${res.delta.cutCount}`,
        "",
        "## Projected Coupling Reduction",
        "",
        "| Metric | Before | After | Delta |",
        "| :--- | ---: | ---: | ---: |",
        `| **Dependency cycles (SCCs)** | ${res.before.cycles} | ${res.after.cycles} | ${formatDelta(res.delta.cycles)} |`,
        `| **Nodes in cycles** | ${res.before.cycleNodes} | ${res.after.cycleNodes} | ${formatDelta(res.delta.cycleNodes)} |`,
        `| **Bidirectional pairs** | ${res.before.bidir} | ${res.after.bidir} | ${formatDelta(res.delta.bidir)} |`,
        `| **Directed edges** | ${res.before.edges} | ${res.after.edges} | ${formatDelta(res.after.edges - res.before.edges)} |`,
        "",
        "## Edges to Sever / Interfaces to Extract",
        "",
      ];

      if (res.cutList.length === 0) {
        lines.push("_No edges currently cut in simulation._", "");
      } else {
        res.cutList.forEach((c, idx) => {
          const meta = edgeMeta.get(edgeKey(c.src, c.dst));
          const detailParts = [];
          if (meta && meta.family) detailParts.push(String(meta.family));
          if (meta && Number(meta.count) > 0) detailParts.push(`${Number(meta.count)} refs`);
          const detail = detailParts.length ? ` (${detailParts.join(", ")})` : "";
          const srcP = nodePath(byId, c.src);
          const dstP = nodePath(byId, c.dst);
          const srcText = srcP !== c.srcLabel ? `\`${c.srcLabel}\` (\`${srcP}\`)` : `\`${c.srcLabel}\``;
          const dstText = dstP !== c.dstLabel ? `\`${c.dstLabel}\` (\`${dstP}\`)` : `\`${c.dstLabel}\``;
          lines.push(`${idx + 1}. Sever ${srcText} -> ${dstText}${detail}`);
          lines.push("   - Extract shared types/interfaces into a lower-level module or invert the dependency via dependency injection/callbacks.");
        });
        lines.push("");
      }

      if (res.brokenCycles.length > 0) {
        lines.push("## Cycles Broken by This Plan", "");
        res.brokenCycles.forEach((bc, idx) => {
          const status = bc.fullyBroken ? "fully eliminated" : `reduced (${bc.size} -> ${bc.remainingInCycle} nodes)`;
          const members = bc.labels.map(l => `\`${l}\``).join(", ");
          lines.push(`${idx + 1}. **${bc.size}-node cycle** (${status}): ${members}`);
        });
        lines.push("");
      }

      lines.push(
        "## Verification Checklist",
        "",
        `- [ ] Remove or invert each listed dependency edge (${res.delta.cutCount} total).`,
        "- [ ] Run build and test suite to confirm no behavioral regressions.",
        `- [ ] Re-index CodeGraph and confirm cycles drop from ${res.before.cycles} to ${res.after.cycles} and bidirectional pairs from ${res.before.bidir} to ${res.after.bidir}.`,
        ""
      );

      return lines.join("\n");
    },

    renderBar(host, graphName, nodes, edges, onChange) {
      if (!host) return null;
      if (!api.active) {
        put(host);
        return null;
      }

      const res = api.analyze(nodes, edges);
      const notifyChange = (reason, payload) => {
        if (typeof onChange === "function") onChange(reason, payload);
      };

      const makeMetric = (label, beforeVal, afterVal, deltaVal) => {
        const improved = deltaVal < 0;
        const deltaCls = improved ? "cg-whatif-delta is-improved" : "cg-whatif-delta is-neutral";
        return el("div", { class: "cg-whatif-metric" },
          el("span", { class: "cg-whatif-metric-lbl", text: label + ":" }),
          el("span", { class: "cg-whatif-metric-val", text: `${beforeVal} → ${afterVal}` }),
          deltaVal !== 0 ? el("span", { class: deltaCls, text: `(${formatDelta(deltaVal)})` }) : null
        );
      };

      const copyBtn = el("button", {
        type: "button",
        class: "btn primary cg-whatif-btn-copy",
        text: "Copy Refactor Plan",
        disabled: res.cutList.length === 0,
        on: {
          click: async () => {
            const md = api.buildPlanMarkdown(graphName, nodes, edges);
            try {
              if (navigator.clipboard && navigator.clipboard.writeText) {
                await navigator.clipboard.writeText(md);
                notify("Copied What-If refactor plan.");
              } else {
                notify("Clipboard unavailable in this context.");
              }
            } catch {
              notify("Failed to copy refactor plan.");
            }
          },
        },
      });

      const resetBtn = el("button", {
        type: "button",
        class: "btn cg-whatif-btn-reset",
        text: "Reset cuts",
        disabled: res.cutList.length === 0,
        on: {
          click: () => {
            api.reset();
            api.renderBar(host, graphName, nodes, edges, onChange);
            notifyChange("reset", null);
          },
        },
      });

      const exitBtn = el("button", {
        type: "button",
        class: "btn cg-whatif-btn-exit",
        text: "Exit What-If",
        on: {
          click: () => {
            api.active = false;
            put(host);
            notifyChange("exit", null);
          },
        },
      });

      const header = el("div", { class: "cg-whatif-head" },
        el("div", { class: "cg-whatif-title" },
          el("span", { class: "cg-whatif-badge", text: "What-If" }),
          el("span", { class: "cg-whatif-hint", text: "Click any edge to simulate cutting it" })
        ),
        el("div", { class: "cg-whatif-actions" }, copyBtn, resetBtn, exitBtn)
      );

      const metrics = el("div", { class: "cg-whatif-metrics" },
        makeMetric("Cycles", res.before.cycles, res.after.cycles, res.delta.cycles),
        makeMetric("Bidirectional", res.before.bidir, res.after.bidir, res.delta.bidir),
        (res.before.cycleNodes > 0 || res.after.cycleNodes > 0)
          ? makeMetric("Cycle nodes", res.before.cycleNodes, res.after.cycleNodes, res.delta.cycleNodes)
          : null,
        el("div", { class: "cg-whatif-metric cg-whatif-cuts-count" },
          el("span", { class: "cg-whatif-metric-lbl", text: "Cuts:" }),
          el("span", { class: "cg-whatif-metric-val", text: String(res.delta.cutCount) })
        )
      );

      let chipsWrap = null;
      if (res.cutList.length > 0) {
        const chipEls = res.cutList.map(c =>
          el("span", { class: "cg-whatif-chip", title: `${c.srcLabel} -> ${c.dstLabel}` },
            el("span", { class: "cg-whatif-chip-text", text: `${c.srcLabel} → ${c.dstLabel}` }),
            el("button", {
              type: "button",
              class: "cg-whatif-chip-rm",
              "aria-label": `Restore edge ${c.srcLabel} to ${c.dstLabel}`,
              text: "×",
              on: {
                click: () => {
                  api.toggleEdge(c.src, c.dst);
                  api.renderBar(host, graphName, nodes, edges, onChange);
                  notifyChange("uncut", c);
                },
              },
            })
          )
        );
        chipsWrap = el("div", { class: "cg-whatif-chips", "aria-label": "Simulated edge cuts" }, ...chipEls);
      }

      const bar = el("section", { class: "cg-whatif-bar", "aria-label": "What-If Refactor Simulator" },
        header,
        metrics,
        chipsWrap
      );

      put(host, bar);
      return bar;
    },
  };

  return api;
})();

if (typeof globalThis !== "undefined") globalThis.CG_WHATIF = CG_WHATIF;
