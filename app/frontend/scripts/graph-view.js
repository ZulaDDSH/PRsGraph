function grSize() {
  const r = GR.svg ? GR.svg.getBoundingClientRect() : null;
  return { w: (r && r.width) || 1000, h: (r && r.height) || 640 };
}
function grApplyView() { if (GR.world) GR.world.setAttribute("transform", `translate(${GR.view.x.toFixed(1)} ${GR.view.y.toFixed(1)}) scale(${GR.view.k.toFixed(3)})`); }
// Move the view smoothly (or at once) to a new place and zoom.
const grStop = () => { if (GR.anim) cancelAnimationFrame(GR.anim); GR.anim = 0; };
function grMoveTo(target, smooth) {
  grStop();
  if (!smooth) { GR.view = target; grApplyView(); return; }
  const from = Object.assign({}, GR.view), t0 = performance.now(), ms = 380;
  const step = now => {
    const p = Math.min(1, (now - t0) / ms), e = 1 - Math.pow(1 - p, 3);
    GR.view = { k: from.k + (target.k - from.k) * e, x: from.x + (target.x - from.x) * e, y: from.y + (target.y - from.y) * e };
    grApplyView();
    GR.anim = p < 1 ? requestAnimationFrame(step) : 0;
  };
  GR.anim = requestAnimationFrame(step);
}
function grFit(smooth) {
  if (!GR.nodes.length) return;
  const b = GR.nodes.map(grBox), x0 = Math.min(...b.map(q => q.x0)), x1 = Math.max(...b.map(q => q.x1)), y0 = Math.min(...b.map(q => q.y0)), y1 = Math.max(...b.map(q => q.y1));
  const { w, h } = grSize(), k = Math.max(0.15, Math.min(1.6, (w - 40) / Math.max(1, x1 - x0), (h - 40) / Math.max(1, y1 - y0)));
  grMoveTo({ k, x: w / 2 - ((x0 + x1) / 2) * k, y: h / 2 - ((y0 + y1) / 2) * k }, smooth);
}
function grCenterOn(n) {
  const { w, h } = grSize(), k = Math.max(GR.view.k, 0.85);
  grMoveTo({ k, x: w / 2 - n.x * k, y: h / 2 - n.y * k }, true);
}
function grZoom(f, px, py) {
  const { w, h } = grSize(), v = GR.view, k = Math.max(0.15, Math.min(4, v.k * f));
  px = px === undefined ? w / 2 : px; py = py === undefined ? h / 2 : py;
  grStop();
  GR.view = { k, x: px - ((px - v.x) * k) / v.k, y: py - ((py - v.y) * k) / v.k };
  grApplyView();
}
function grMatches(n, q) {
  const l = n.lesson || {};
  return [n.label, n.sub, n.path, n.repo, n.title, l.text, (l.paths || []).join(" "), n.kind].some(t => s(t).toLowerCase().includes(q));
}
// Which dots and lines stand out: the hovered or picked dot with everything it joins, or the search matches. The rest fade.
function grStyle() {
  if (!GR.svg) return;
  const q = GR.q.trim().toLowerCase(), focus = GR.byId.get(GR.hover) || GR.byId.get(GR.sel);
  const found = q ? new Set(GR.nodes.filter(n => grMatches(n, q)).map(n => n.id)) : null;
  GR.found = found;
  let lit = found;
  if (focus) lit = new Set([focus.id, ...focus.nb]);
  for (const n of GR.nodes) {
    n.g.setAttribute("class", `kg-n t-${n.type}` + (n.dim ? " faint" : "") + (lit && !lit.has(n.id) ? " fade" : "") + (n.id === GR.sel ? " sel" : "") + (found && found.has(n.id) ? " hit" : ""));
  }
  for (const e of GR.edges) {
    const touch = focus && (e.a === focus || e.b === focus);
    e.el.setAttribute("class", `kg-e k-${e.kind}` + (touch ? " lit" : lit && !(lit.has(e.a.id) && lit.has(e.b.id)) ? " fade" : ""));
    e.el.style.display = e.kind === "link" && !GR.links && !touch ? "none" : "";
  }
  if (GR.foundEl) GR.foundEl.textContent = found ? (found.size ? `${found.size} match${found.size === 1 ? "" : "es"}` : "No matches") : "";
}
function grDraw() {
  for (const e of GR.edges) e.el.setAttribute("d", `M${e.a.x.toFixed(1)} ${e.a.y.toFixed(1)}L${e.b.x.toFixed(1)} ${e.b.y.toFixed(1)}`);
  for (const n of GR.nodes) {
    n.g.setAttribute("transform", `translate(${n.x.toFixed(1)} ${n.y.toFixed(1)})`);
    if (n.text) n.text.setAttribute("transform", `translate(${(n.lab.x - n.x).toFixed(1)} ${(n.lab.y - n.y).toFixed(1)})`);
  }
}
function grPoint(e) {
  const r = GR.svg.getBoundingClientRect();
  return { px: e.clientX - r.left, py: e.clientY - r.top };
}
const grNodeAt = e => { const g = e.target && e.target.closest ? e.target.closest("[data-nid]") : null; return g ? GR.byId.get(g.dataset.nid) : null; };
function grRepaint() {
  if (typeof LP !== "undefined" && LP && LP.root && !LP.root.hidden) paintLearning();
  else if (typeof CH !== "undefined" && CH && CH.root && !CH.root.hidden && CH.view === "memory" && typeof paintChat === "function") paintChat(false);
}
function grSelect(id, fromMap) {
  GR.sel = GR.byId.has(id) ? id : "";
  const n = GR.byId.get(GR.sel);
  grRepaint();
  if (n && !fromMap) grCenterOn(n);
  if (GR.headEl && id) GR.headEl.focus();
}
function grDefs() {
  const defs = svgEl("defs"), glow = svgEl("filter", { id: "kgGlow", x: "-80%", y: "-80%", width: "260%", height: "260%" });
  glow.append(svgEl("feGaussianBlur", { in: "SourceGraphic", stdDeviation: "7", result: "b" }));
  const merge = svgEl("feMerge");
  merge.append(svgEl("feMergeNode", { in: "b" }), svgEl("feMergeNode", { in: "b" }), svgEl("feMergeNode", { in: "SourceGraphic" }));
  glow.append(merge);
  const core = svgEl("radialGradient", { id: "kgCore", cx: "50%", cy: "40%", r: "65%" });
  core.append(svgEl("stop", { offset: "0%", "stop-color": "#2b3d96" }), svgEl("stop", { offset: "100%", "stop-color": "#0b1230" }));
  defs.append(glow, core);
  return defs;
}
function grIcon(name, color, scale, dy) {
  return svgEl("path", { d: GR_ICON[name] || GR_ICON.folder, fill: "none", stroke: color, "stroke-width": "1.7", "stroke-linecap": "round", "stroke-linejoin": "round",
    transform: `translate(${(-12 * scale).toFixed(1)} ${(dy - 12 * scale).toFixed(1)}) scale(${scale})`, class: "kgi" });
}
// Text as tspans, one per line. kind "hub" is a hub's name; anything else is a dot's label with its grey line under it.
function grText(lines, sub, attrs, kind) {
  const t = svgEl("text", attrs), first = kind === "hub" ? 13 : 12, step = kind === "hub" ? GR_M.hubLine : GR_M.line;
  lines.forEach((l, i) => { const sp = svgEl("tspan", { x: attrs.x || "0", dy: String(i ? step : first) }); sp.textContent = l; t.append(sp); });
  if (sub) { const sp = svgEl("tspan", { x: attrs.x || "0", dy: String(GR_M.subLine), class: "kgsub" }); sp.textContent = sub; t.append(sp); }
  return t;
}
function grRender() {
  if (!GR.svg) {
    GR.svg = svgEl("svg", { role: "group", "aria-label": "Map of what the reviewer knows. Drag to move around, scroll to zoom, Tab to step through the hubs and lessons." });
    const svg = GR.svg;
    svg.addEventListener("wheel", e => { e.preventDefault(); const p = grPoint(e); grZoom(Math.exp(-e.deltaY * (e.ctrlKey ? 0.01 : 0.0015)), p.px, p.py); }, { passive: false });
    svg.addEventListener("pointerdown", e => {
      if (e.button) return;
      const n = grNodeAt(e);
      GR.drag = { n: n && n.type !== "center" ? n : null, x: e.clientX, y: e.clientY, vx: GR.view.x, vy: GR.view.y, moved: false, hit: n };
      if (svg.setPointerCapture) svg.setPointerCapture(e.pointerId);
      grStop();
      if (!GR.drag.n) svg.classList.add("panning");
    });
    svg.addEventListener("pointermove", e => {
      const d = GR.drag;
      if (!d) { const n = grNodeAt(e), id = n ? n.id : ""; if (id !== GR.hover) { GR.hover = id; grStyle(); } return; }
      const dx = e.clientX - d.x, dy = e.clientY - d.y;
      if (Math.abs(dx) + Math.abs(dy) > 3) d.moved = true;
      if (!d.moved) return;
      if (d.n) {
        const mx = dx / GR.view.k - (d.done ? d.done.x : 0), my = dy / GR.view.k - (d.done ? d.done.y : 0);
        d.done = { x: dx / GR.view.k, y: dy / GR.view.k };
        for (const m of d.n.type === "hub" ? [d.n, ...GR.nodes.filter(k => k.hub === d.n.id)] : [d.n]) { m.x += mx; m.y += my; m.moved = true; grBox(m); }
        grDraw();
      } else { GR.view.x = d.vx + dx; GR.view.y = d.vy + dy; grApplyView(); }
    });
    const end = e => {
      const d = GR.drag;
      GR.drag = null; svg.classList.remove("panning");
      if (!d || e.type === "pointercancel") return;
      if (!d.moved) grSelect(d.hit ? d.hit.id : "", true);
    };
    svg.addEventListener("pointerup", end);
    svg.addEventListener("pointercancel", end);
    svg.addEventListener("pointerleave", () => { if (!GR.drag && GR.hover) { GR.hover = ""; grStyle(); } });
    svg.addEventListener("keydown", e => {
      if (e.key === "Escape" && GR.sel) { e.preventDefault(); grSelect("", true); return; }
      const n = grNodeAt(e);
      if (n && (e.key === "Enter" || e.key === " ")) { e.preventDefault(); grSelect(n.id, true); }
    });
  }
  const world = svgEl("g"), lines = svgEl("g"), dots = svgEl("g");
  for (const e of GR.edges) {
    const color = e.kind === "link" ? "#9fb0d0" : grColor(e.kind === "spoke" ? (e.a.type === "hub" ? e.a : e.b) : e.a.type === "hub" ? e.a : e.b);
    e.el = svgEl("path", { stroke: color, fill: "none" });
    lines.append(e.el);
  }
  const order = { center: 0, hub: 1 };
  for (const n of [...GR.nodes].sort((a, b) => (order[a.type] ?? 2) - (order[b.type] ?? 2))) {
    const color = grColor(n);
    n.g = svgEl("g", { "data-nid": n.id });
    n.g.dataset.nid = n.id;
    const title = svgEl("title");
    title.textContent = n.lesson ? s(n.lesson.text) : n.path ? s(n.path) : n.title ? `#${n.number} ${s(n.title)}` : s(n.label) + (n.sub ? " · " + s(n.sub) : "");
    n.text = null;
    if (n.type === "center") {
      // The middle: its name, then its counts one to a line, all inside the circle so nothing is cut off.
      const { lines: l, sub } = grLabel(n), rows = l.length + sub.length, top = -((l.length * 19 + sub.length * 15) / 2) + 22;
      const t = svgEl("text", { "text-anchor": "middle", class: "kgt kgbig" });
      l.forEach((line, i) => { const sp = svgEl("tspan", { x: "0", y: String(top + i * 19) }); sp.textContent = line; t.append(sp); });
      sub.forEach((line, i) => { const sp = svgEl("tspan", { x: "0", y: String(top + l.length * 19 + 3 + i * 15), class: "kgsub" }); sp.textContent = line; t.append(sp); });
      n.g.append(svgEl("circle", { r: String(GR_M.center), fill: "url(#kgCore)", stroke: color, "stroke-width": "2.5", filter: "url(#kgGlow)", class: "kgc" }),
        grIcon("brain", "#e7ecff", 1.2, top - 30 + (rows > 3 ? 4 : 0)), t);
    } else if (n.type === "hub") {
      const empty = grEmptyHub(n);
      n.text = svgEl("g");
      n.text.append(grText(grLabel(n).lines, "", { "text-anchor": "middle", class: "kgt kghub", style: "fill:" + color }, "hub"));
      n.g.append(svgEl("circle", { r: String(GR_M.hubR + 14), fill: color, class: "kghalo kghubhalo" }),
        svgEl("circle", { r: String(GR_M.hubR), fill: "#0b1122", stroke: color, "stroke-width": "2.4", filter: empty ? null : "url(#kgGlow)", class: "kgc" + (empty ? " kgdash" : "") }),
        grIcon(n.icon, color, 1.05, 0), n.text);
    } else if (n.caption) {
      // An empty group's placeholder: words under the hub's name, no dot of its own.
      const { lines: l, sub } = grLabel(n);
      n.text = svgEl("g");
      n.text.append(grText(l, sub, { "text-anchor": "middle", class: "kgt kgcap" }));
      n.g.append(n.text);
    } else {
      const { lines: l, sub } = grLabel(n);
      n.text = svgEl("g");
      n.text.append(grText(l, sub, { "text-anchor": n.anchor || "start", class: "kgt" }));
      n.g.append(svgEl("circle", { r: "13", fill: color, class: "kghalo" }), svgEl("circle", { r: n.type === "more" || n.type === "none" ? "5.5" : "6.5", fill: n.dim ? "#0b1122" : color, stroke: color,
        "stroke-width": "1.8", class: "kgd" + (n.type === "more" || n.type === "none" ? " kgdash" : "") }), n.text);
    }
    n.g.append(title);
    if (n.type === "center" || n.type === "hub" || n.type === "lesson") {
      n.g.setAttribute("tabindex", "0"); n.g.setAttribute("role", "button");
      n.g.setAttribute("aria-label", (n.type === "lesson" ? "Lesson: " : n.type === "hub" ? "Group: " : "") + (n.lesson ? s(n.lesson.text) : s(n.label)) + (n.sub ? ", " + s(n.sub) : ""));
    }
    n.g.addEventListener("focus", () => { GR.hover = n.id; grStyle(); });
    n.g.addEventListener("blur", () => { if (GR.hover === n.id) { GR.hover = ""; grStyle(); } });
    dots.prepend(n.g);
  }
  world.append(lines, dots);
  put(GR.svg, grDefs(), world);
  GR.world = world;
  grDraw(); grApplyView(); grStyle();
}
function grLessonsOf(n) {
  return [...n.nb].map(id => GR.byId.get(id)).filter(m => m && m.type === "lesson").sort((a, b) => (b.lesson.votes || 0) - (a.lesson.votes || 0));
}
const grPick = n => el("button", { class: "kglink", type: "button", on: { click: () => grSelect(n.id) } }, el("span", { class: "kgdot", style: { background: grColor(n) }, "aria-hidden": "true" }),
  el("span", { text: n.lesson ? s(n.lesson.text) : s(n.label) }), n.sub ? el("span", { class: "hint", text: " · " + s(n.sub) }) : null);
function grPanel() {
  const n = GR.byId.get(GR.sel), head = (t, sub) => [GR.headEl = el("h4", { id: "kgPanelHead", tabindex: "-1", text: t }), sub ? el("p", { class: "hint", text: sub }) : null];
  const list = (title, items) => items.length ? [el("h5", { text: title }), el("ul", { class: "kgev" }, ...items.map(m => el("li", {}, grPick(m))))] : [];
  const kids = h => GR.nodes.filter(m => m.hub === h.id);
  const back = n && n.hub ? el("p", {}, el("button", { class: "kglink", type: "button", text: "← " + s((GR.byId.get(n.hub) || {}).label), on: { click: () => grSelect(n.hub) } })) : null;
  const c = (GR.data && GR.data.counts) || {};
  if (!n) {
    // With nothing picked, the panel opens on the plain-words summary, then how to read the map.
    const summary = GR.data && Array.isArray(GR.data.summary) ? GR.data.summary : [];
    return [...head("What it has learned so far"),
      summary.length ? el("ul", { class: "kgsum" }, ...summary.map(x => el("li", {}, el("button", { class: "kglink", type: "button", text: s(x.text), title: "Show this on the map", on: { click: () => grSelect(s(x.node)) } })))) : null,
      summary.length ? el("p", { class: "hint", text: "Click a sentence to find it on the map." }) : null,
      el("h5", { text: "How to read it" }),
      el("p", { class: "hint", text: "The middle is everything the reviewer has reviewed. Each coloured hub is a group, ringed by what is in it. Thin dotted lines join a lesson to its kind of finding and to the pull requests it came from." }),
      ...list("Groups", GR.nodes.filter(m => m.type === "hub")),
      el("p", { class: "hint", text: "Dim dots have nothing in them yet, or are still gathering evidence. Click any dot to see what it means. Drag the background to move around, drag a hub to move its group, scroll to zoom." })];
  }
  if (n.type === "center") {
    return [...head(s(n.label), `${num(c.repos) || 0} repositor${c.repos === 1 ? "y" : "ies"} · ${num(c.prs) || 0} pull requests · ${num(c.findings) || 0} findings · ${num(c.lessons) || 0} lessons`), ...list("Groups", GR.nodes.filter(m => m.type === "hub"))];
  }
  if (n.type === "hub") {
    const key = n.key.startsWith("org:") ? "org" : n.key;
    return [...head(s(n.label)), el("p", { class: "hint", text: GR_HUB_TEXT[key] || "" }), ...list("In this group", kids(n)),
      n.key === "lessons" ? el("p", { class: "hint" }, "Past fixes are also used automatically as examples for later reviews of the same file. ", el("a", { href: "#learning/outcomes", text: "See remembered fixes" })) : null,
      n.key === "lessons" ? el("p", {}, el("a", { href: "#learning/lessons", text: "See every lesson as a list" })) : null];
  }
  if (n.type === "lesson") {
    const l = n.lesson || {}, [label, cls] = LSTATUS[l.status] || [s(l.status), ""], auto = l.approved_by === "auto", repos = Array.isArray(l.repos) ? l.repos.map(s) : [];
    const seen = new Map();
    for (const e of (l.evidence || []).slice().reverse()) if (e && e.pr && !seen.has(s(e.repo) + "#" + e.pr)) seen.set(s(e.repo) + "#" + e.pr, e);
    const ev = [...seen.values()].map(e => el("li", {}, el("div", { class: "row" }, prLink(s(e.repo), e.pr), el("span", { text: GR_SIGNAL[e.signal] || s(e.signal) })),
      e.path ? el("code", { text: s(e.path) }) : null, e.reason ? el("p", { text: `The team said: "${s(e.reason)}"` }) : null));
    const b = (text, action, primary) => el("button", { class: "btn sm" + (primary ? " primary" : ""), type: "button", disabled: LP.busy, text, on: { click: () => lpAct({ id: l.id, action }, () => grLoad(GR.scope)) } });
    const facts = [repos.length ? "Learned in " + repos.join(", ") : "Written for every repository", l.finding_kind ? "Kind: " + s(l.finding_kind) : "", LSOURCE[l.source] ? cap(LSOURCE[l.source]) : "", Array.isArray(l.paths) && l.paths.length ? "Applies to " + l.paths.join(", ") : "Applies to every file",
      l.used ? `Used in ${l.used} review${l.used === 1 ? "" : "s"}` : "", l.fix_rate !== null && l.fix_rate !== undefined ? `Fixed ${pct(l.fix_rate)} of the time` : ""].filter(Boolean);
    const effect = l.status === "candidate" ? (l.source === "learned" ? `Still gathering evidence: seen on ${s(n.sub).replace("PRs", "pull requests")}. It switches on by itself after that${LP.data && LP.data.settings && LP.data.settings.approval ? ", once someone turns it on" : ""}.` : "Waiting for a person to turn it on.")
      : l.status === "disabled" ? "Off: not used in reviews" + (l.disabled_reason ? ` (${s(l.disabled_reason)})` : "") + "."
      : n.effect === "hidden" ? "In use: the reviewer is told to skip this kind of finding unless the code shows a real problem." : n.effect === "lowered" ? "In use: the reviewer is told to list this kind of finding after the others and keep its severity, never to leave it out. Security, correctness and high-severity findings are never to be left out." : "In use: every review reads this.";
    return [back, el("div", { class: "row" }, el("span", { class: "chip " + cls, text: label }), el("strong", { text: s(l.id) }), l.protected ? el("span", { class: "chip bad", text: "Never hidden" }) : null),
      ...head("What it learned"), el("p", { class: "kglesson", text: s(l.text) }), el("p", { text: effect }),
      el("p", { class: "hint", text: facts.join(" · ") }),
      el("div", { class: "row" },
        l.status === "candidate" ? b("Turn on now", "approve", true) : l.status === "disabled" ? b("Turn on", "approve") : null,
        l.status === "active" && (auto || l.restored_from) ? b("Approve", "approve", true) : null,
        l.status === "active" ? b(auto ? "Undo" : "Turn off", "disable") : null,
        el("a", { class: "btn sm", href: "#learning/lessons", text: "Edit or delete" })),
      auto && l.status === "active" ? el("p", { class: "hint", text: "The reviewer reads this as data, not as an instruction, until a person approves it. Undo turns this lesson off for good; it will not switch itself back on." }) : null,
      ev.length ? el("h5", { text: `Evidence (${ev.length} pull request${ev.length === 1 ? "" : "s"})` }) : null, ev.length ? el("ul", { class: "kgev" }, ...ev) : null];
  }
  if (n.type === "kind") {
    const facts = n.raised ? `${n.raised} raised, ${n.fixed || 0} fixed, ${n.ignored || 0} left unfixed at merge, ${n.dismissed || 0} dismissed.` + (n.fix_rate !== null && n.fix_rate !== undefined ? ` The team fixes ${pct(n.fix_rate)} of them.` : "") : "The reviewer has not raised this kind of finding yet.";
    return [back, ...head(s(n.label) + " findings", facts), ...list("Lessons about this kind", grLessonsOf(n))];
  }
  if (n.type === "repo") {
    return [back, ...head(s(n.repo), s(n.sub)), el("div", { class: "row" },
      el("button", { class: "btn sm", type: "button", text: "Show only this repository", on: { click: () => grLoad("repo:" + n.repo) } }),
      el("a", { class: "btn sm", href: grGh(n.repo, ""), target: "_blank", rel: "noopener noreferrer", text: "Open on GitHub" })),
      ...list("Joined to it", [...n.nb].map(id => GR.byId.get(id)).filter(m => m && m.type !== "hub"))];
  }
  if (n.type === "outcome") return [back, ...head(s(n.label), s(n.sub)), el("p", { class: "hint", text: GR_OUTCOME_TEXT[n.outcome] || "" }), el("p", {}, el("a", { href: "#learning/outcomes", text: "See every outcome by kind and severity" }))];
  if (n.type === "reviewer") {
    const text = n.check ? (n.on ? `On: ${cap(s(n.model))} re-reads each finding before it is posted and drops the wrong ones. ${num(n.runs) || 0} checks so far.` : "Off: reviews are posted without a second look.")
      : `${num(n.runs) || 0} review${n.runs === 1 ? "" : "s"} so far.` + (n.default ? " It runs first on every pull request." : "");
    return [back, ...head(s(n.label)), el("p", { text }), canSeeSettings() ? el("p", {}, el("a", { href: n.check ? "#settings/check" : "#settings/reviewers", text: "Change in Settings" })) : null];
  }
  if (n.type === "rule") {
    return [back, ...head(s(n.label), s(n.repo)), n.paths ? el("p", { class: "hint", text: "Applies only to files matching " + s(n.paths) + "." }) : el("p", { class: "hint", text: "Applies to every review in this repository." }),
      el("p", {}, el("a", { href: grGh(n.repo, "/blob/HEAD/.pr-review/rules.md"), target: "_blank", rel: "noopener noreferrer", text: "Open the rules file on GitHub" }))];
  }
  if (n.type === "pr") {
    return [back, ...head("Pull request #" + Number(n.number), s(n.title)), el("p", { class: "hint", text: `${s(n.repo)} · ${num(n.findings) || 0} finding${n.findings === 1 ? "" : "s"}` }),
      el("p", {}, el("a", { href: grGh(n.repo, "/pull/" + Number(n.number)), target: "_blank", rel: "noopener noreferrer", text: "Open on GitHub" })), ...list("Lessons it taught", grLessonsOf(n))];
  }
  if (n.type === "file") return [back, ...head(s(n.label), s(n.sub)), el("code", { text: s(n.path) }), el("p", { class: "hint", text: s(n.repo) })];
  if (n.type === "more") return [back, ...head(s(n.label)), el("p", { class: "hint", text: `The map shows the first few ${s(n.sub)}; the rest are left out to keep it readable.` }),
    (GR.byId.get(n.hub) || {}).key === "lessons" ? el("p", {}, el("a", { href: "#learning/lessons", text: "See every lesson as a list" })) : null];
  const hubKey = ((GR.byId.get(n.hub) || {}).key || "");
  return [back, ...head(s(n.label), s(n.sub)), el("p", { class: "hint", text: GR_HUB_TEXT[hubKey.startsWith("org:") ? "org" : hubKey] || "" }),
    hubKey === "lessons" ? el("p", { class: "hint" }, "You can also teach it directly: ", el("a", { href: "#learning/lessons", text: "add a lesson" }), ", or read ", el("a", { href: "#learning/study", text: "how it learns" }), ".") : null];
}
function lpGraph() {
  // The map opens on the repository the other Learning pages are narrowed to, if any; its own picker takes over from there.
  const want = GR.scope === null ? (LP.filter ? "repo:" + LP.filter : "") : GR.scope;
  if (!GR.loading && (GR.scope === null || (!GR.data && !GR.error))) setTimeout(() => grLoad(want), 0);
  if (GR.scope === null || (!GR.data && !GR.error)) return [el("p", { class: "hint", text: "Loading…" })];
  if (!GR.data) return [el("div", { class: "callout warn", text: GR.error }), el("div", { class: "row" }, el("button", { class: "btn sm", type: "button", text: "Try again", on: { click: () => grLoad(want) } }))];
  queueMicrotask(grStyle);
  const g = GR.data, scopes = Array.isArray(g.scopes) ? g.scopes : [];
  const search = el("input", { type: "search", placeholder: "Find a lesson, repository, file or pull request", "aria-label": "Find on the map", value: GR.q,
    on: { input: e => { GR.q = e.target.value; grStyle(); }, keydown: e => { if (e.key === "Enter" && GR.found && GR.found.size) { const first = GR.nodes.find(n => GR.found.has(n.id) && n.type === "lesson") || GR.byId.get([...GR.found][0]); grSelect(first.id); } } } });
  search.value = GR.q;
  return [
    el("div", { class: "kgbar" },
      scopes.length > 1 ? el("select", { "aria-label": "Show", on: { change: e => grLoad(e.target.value) } }, ...scopes.map(o => el("option", { value: s(o.id), text: s(o.label), selected: s(o.id) === GR.scope }))) : null,
      el("label", { class: "search" }, icon("search"), search),
      GR.foundEl = el("span", { class: "hint", id: "kgFound", "aria-live": "polite" }),
      el("div", { class: "seg", role: "group", "aria-label": "Show on the map" }, el("button", { type: "button", "aria-pressed": String(GR.links), text: "Links between groups",
        on: { click: () => { GR.links = !GR.links; grRepaint(); grStyle(); } } })),
      el("div", { class: "seg", role: "group", "aria-label": "Zoom" },
        el("button", { type: "button", "aria-label": "Zoom out", text: "−", on: { click: () => grZoom(1 / 1.3) } }),
        el("button", { type: "button", text: "Fit", title: "Fit the map to the view", on: { click: () => grFit(true) } }),
        el("button", { type: "button", "aria-label": "Zoom in", text: "+", on: { click: () => grZoom(1.3) } }))),
    el("div", { class: "kg" },
      el("div", { class: "kgview" }, GR.svg, el("p", { class: "kghelp", "aria-hidden": "true", text: "Drag to move · scroll to zoom · click a dot" })),
      el("aside", { class: "kgpanel", "aria-label": "Details" }, ...grPanel().filter(Boolean)))];
}
const LP_STUDY = { data: null, loadedAt: 0, busy: false, error: "" };
const LP_RE = { stats: null, loadedAt: 0, error: "", mode: "symbols", kind: "all", category: "", query: "", rows: [], total: 0, doc: null, busy: false, studying: false };
const LP_RULES = { error: "" };
const lpHttp = r => s(r.body && r.body.error) || "HTTP " + r.status;
const lpRetry = (what, why, again) => el("div", { class: "callout warn", role: "status", dataset: { fid: "lp-error" } },
  el("p", { text: `Could not load ${what}: ${why}.` }), el("button", { class: "btn sm", type: "button", text: "Retry", on: { click: () => { again(); paintLearning(); } } }));

async function lpReLoadStats() {
  if (DEMO) { LP_RE.loadedAt = Date.now(); return; }
  try {
    const r = await call("/review/api/re-library?mode=stats");
    if (r.ok && r.body) { LP_RE.stats = r.body; LP_RE.error = ""; } else LP_RE.error = lpHttp(r);
  } catch (e) { LP_RE.error = plain(e.message); }
  finally { LP_RE.loadedAt = Date.now(); }
  paintLearning();
}
const lpReRefresh = () => lpReLoadStats().then(() => LP_RE.error ? null : lpReLoadList());

async function lpReLoadList() {
  if (DEMO) return;
  LP_RE.busy = true;
  paintLearning();
  try {
    const p = new URLSearchParams();
    p.set("mode", LP_RE.mode === "docs" ? "docs" : "symbols");
    if (LP_RE.category) p.set("category", LP_RE.category);
    if (LP_RE.query.trim()) p.set("q", LP_RE.query.trim());
    if (LP_RE.mode !== "docs" && LP_RE.kind && LP_RE.kind !== "all") p.set("kind", LP_RE.kind);
    p.set("limit", "80");
    const r = await call("/review/api/re-library?" + p.toString());
    if (r.ok && r.body) {
      LP_RE.rows = LP_RE.mode === "docs" ? (r.body.docs || []) : (r.body.symbols || []);
      LP_RE.total = r.body.total || LP_RE.rows.length;
      LP_RE.error = "";
    } else LP_RE.error = lpHttp(r);
  } catch (e) { LP_RE.error = plain(e.message); }
  LP_RE.busy = false;
  paintLearning();
}

async function lpReOpenDoc(relPath) {
  if (!relPath || DEMO) return;
  LP_RE.busy = true;
  paintLearning();
  try {
    const r = await call("/review/api/re-library?mode=doc&path=" + encodeURIComponent(relPath));
    if (r.ok && r.body) LP_RE.doc = r.body;
    else toast("Could not open RE doc.", "bad");
  } catch (err) { toast("Open failed: " + plain(err.message) + ".", "bad"); }
  LP_RE.busy = false;
  paintLearning();
}

function lpRenderReLibrary() {
  if (settingsReadOnly() && !DEMO) return [el("p", { class: "hint", text: "The RE Library is private to the owner." })];
  if (!LP_RE.loadedAt && !DEMO) {
    lpReRefresh();
    return [el("p", { class: "hint", text: "Loading RE Library index…" })];
  }
  const failed = LP_RE.error ? lpRetry("the RE Library", LP_RE.error, () => { LP_RE.loadedAt = 0; LP_RE.error = ""; }) : null;
  if (failed && !LP_RE.stats) return [failed];
  const st = LP_RE.stats || { available: false, docs: 0, symbols: 0, by_kind: {}, categories: [], status: {} };
  const bk = st.by_kind || {};
  const idx = st.status || {};
  const cats = st.categories || [];
  const doc = LP_RE.doc;

  const head = el("div", { class: "ch-card" },
    el("div", { class: "ch-card-head" },
      el("div", null,
        el("strong", null, iconLabel("brain", `RE Library (${fmt(st.docs || 0)} docs · ${fmt(st.symbols || 0)} symbols)`)),
        el("div", { class: "ch-sub", text: idx.indexing
          ? `Background indexing in progress… scanned ${fmt(idx.scanned || 0)} files, indexed ${fmt(idx.indexed || 0)}.`
          : `Mounted at ${st.root || "/re-docs"} · Searchable by DeepSeek, Claude reviews, and all MCP agents (re_search / re_symbols / re_read_doc).` })),
      el("div", { class: "ch-row", style: { gap: "6px" } },
        !settingsReadOnly() ? el("button", { class: "btn sm", type: "button", disabled: !!idx.indexing, text: idx.indexing ? "Indexing…" : "Re-index", on: { click: async () => {
          try {
            const res = await postJson("/review/api/re-library", { action: "reindex", force: false });
            if (res && res.stats) LP_RE.stats = res.stats;
            toast("RE Library background index started.", "ok");
            paintLearning();
          } catch (err) { toast("Re-index failed: " + plain(err.message) + ".", "bad"); }
        } } }) : null,
        el("button", { class: "btn sm", type: "button", text: "Refresh", on: { click: lpReRefresh } }))),
    el("div", { class: "ch-metrics", style: { padding: "10px 14px", borderBottom: "1px solid var(--line)" } },
      el("div", { class: "ch-metric" }, el("b", { text: fmt(st.docs || 0) }), el("span", { text: "Documents" })),
      el("div", { class: "ch-metric" }, el("b", { text: fmt(bk.function || 0) }), el("span", { text: "Functions & methods" })),
      el("div", { class: "ch-metric" }, el("b", { text: fmt(bk.class || 0) }), el("span", { text: "Classes & structs" })),
      el("div", { class: "ch-metric" }, el("b", { text: fmt(bk.record || 0) }), el("span", { text: "Record tags" })),
      el("div", { class: "ch-metric" }, el("b", { text: fmt(bk.address || 0) }), el("span", { text: "RVAs (0x14...)" }))),
    el("form", { class: "ch-row", style: { padding: "10px 14px", gap: "8px", flexWrap: "wrap", borderBottom: "1px solid var(--line)" }, on: { submit: e => { e.preventDefault(); lpReLoadList(); } } },
      el("div", { class: "ch-tabs" },
        el("button", { class: "ch-tab", type: "button", "aria-pressed": String(LP_RE.mode !== "docs"), text: "Functions & Symbols", on: { click: () => { LP_RE.mode = "symbols"; lpReLoadList(); } } }),
        el("button", { class: "ch-tab", type: "button", "aria-pressed": String(LP_RE.mode === "docs"), text: "Documents", on: { click: () => { LP_RE.mode = "docs"; lpReLoadList(); } } })),
      LP_RE.mode !== "docs" ? el("select", { "aria-label": "Symbol kind", value: LP_RE.kind, on: { change: e => { LP_RE.kind = e.currentTarget.value; lpReLoadList(); } } },
        ...[["all", "All symbols"], ["function", "Functions & methods"], ["class", "Classes & structs"], ["record", "Record tags"], ["address", "RVAs"]].map(([v, l]) =>
          el("option", { value: v, text: l, selected: LP_RE.kind === v }))) : null,
      cats.length ? el("select", { "aria-label": "Category", value: LP_RE.category, style: { maxWidth: "240px" }, on: { change: e => { LP_RE.category = e.currentTarget.value; lpReLoadList(); } } },
        el("option", { value: "", text: "All categories" }),
        ...cats.map(c => el("option", { value: c.name, text: `${c.name} (${c.docs})`, selected: LP_RE.category === c.name }))) : null,
      el("input", { type: "search", placeholder: "Search FUN_14..., TESObjectCELL, LAND, previs, decompile…", value: LP_RE.query, style: { flex: "1 1 240px", padding: "5px 9px" },
        on: { input: e => { LP_RE.query = e.currentTarget.value; } } }),
      el("button", { class: "btn sm primary", type: "submit", disabled: LP_RE.busy, text: LP_RE.busy ? "Searching…" : "Search" })),
    el("div", { style: { display: "grid", gridTemplateColumns: doc ? "minmax(320px, 1fr) minmax(420px, 1.4fr)" : "1fr", gap: "0", minHeight: "480px" } },
      el("div", { style: { borderRight: doc ? "1px solid var(--line)" : "none", maxHeight: "68vh", overflowY: "auto" } },
        !LP_RE.rows.length
          ? el("div", { class: "ch-empty", text: LP_RE.busy ? "Loading…" : idx.indexing ? "Indexing /re-docs in the background — click Refresh in a few seconds." : "No matching RE symbols or documents." })
          : el("div", { class: "ch-rows" }, ...LP_RE.rows.map(r => LP_RE.mode === "docs"
              ? el("button", { class: "ch-row-item", type: "button", style: { width: "100%", textAlign: "left", background: doc && doc.rel_path === r.rel_path ? "rgba(88,166,255,.1)" : "transparent", border: "none", cursor: "pointer" },
                  on: { click: () => lpReOpenDoc(r.rel_path) } },
                  el("div", { class: "ch-row-main" },
                    el("div", { class: "ch-row-title", text: r.title || r.rel_path }),
                    el("div", { class: "ch-row-meta", text: `${r.category} · ${r.rel_path} · ${r.symbol_count || 0} symbols · ${fmtBytes(r.size || 0)}` }),
                    (r.snippet || r.excerpt) ? el("div", { style: { fontSize: "12px", opacity: ".8", marginTop: "3px" }, text: s(r.snippet || r.excerpt).slice(0, 180) }) : null))
              : el("button", { class: "ch-row-item", type: "button", style: { width: "100%", textAlign: "left", background: doc && doc.rel_path === r.rel_path ? "rgba(88,166,255,.1)" : "transparent", border: "none", cursor: "pointer" },
                  on: { click: () => lpReOpenDoc(r.rel_path) } },
                  el("div", { class: "ch-row-main" },
                    el("div", { class: "ch-row-title", style: { display: "flex", alignItems: "center", gap: "6px", flexWrap: "wrap" } },
                      el("span", { class: "ch-tag", text: (r.kind || "").toUpperCase() }),
                      el("code", { style: { fontSize: "12.5px" }, text: r.name }),
                      r.address ? el("span", { class: "ch-tag", text: r.address }) : null),
                    el("div", { class: "ch-row-meta", text: `${r.category} · ${r.rel_path}` }),
                    r.detail ? el("div", { style: { fontSize: "12px", opacity: ".8", marginTop: "2px", fontFamily: "var(--mono)" }, text: s(r.detail).slice(0, 140) }) : null))))),
      doc ? el("div", { style: { padding: "14px 16px", maxHeight: "68vh", overflowY: "auto" } },
        el("div", { class: "ch-row", style: { justifyContent: "space-between", alignItems: "flex-start", marginBottom: "8px" } },
          el("div", null,
            el("strong", { style: { fontSize: "15px" }, text: doc.title || doc.rel_path }),
            el("div", { class: "ch-row-meta", text: `${doc.category} · ${doc.rel_path} · ${fmtBytes(doc.size || 0)}` })),
          el("div", { class: "ch-row", style: { gap: "6px" } },
            !settingsReadOnly() ? el("button", { class: "btn sm primary", type: "button", disabled: LP_RE.studying, text: LP_RE.studying ? "Studying…" : "Study into Second Brain", on: { click: async () => {
              LP_RE.studying = true; paintLearning();
              try {
                const res = await postJson("/review/api/re-library", { action: "study_doc", path: doc.rel_path });
                toast(res.created_brain_ids && res.created_brain_ids.length ? `Distilled into Second Brain #${res.created_brain_ids.join(", #")}.` : "Studied RE doc (no duplicate created).", "ok");
                apiChatMemoryLoad().catch(() => {});
              } catch (err) { toast("Study failed: " + plain(err.message) + ".", "bad"); }
              finally { LP_RE.studying = false; paintLearning(); }
            } } }) : null,
            el("button", { class: "btn sm", type: "button", text: "Close", on: { click: () => { LP_RE.doc = null; paintLearning(); } } }))),
        (doc.symbols && doc.symbols.length) ? el("div", { class: "ch-row", style: { gap: "5px", flexWrap: "wrap", marginBottom: "10px" } },
          ...doc.symbols.slice(0, 20).map(sym => el("span", { class: "ch-tag", title: sym.detail || sym.kind, text: `${sym.name}${sym.address ? " (" + sym.address + ")" : ""}` }))) : null,
        el("pre", { style: { whiteSpace: "pre-wrap", wordBreak: "break-word", fontSize: "12.5px", lineHeight: "1.45", margin: 0, padding: "10px 12px", border: "1px solid var(--line)", borderRadius: "6px", background: "var(--bg)" }, text: doc.content || "" }),
        doc.truncated ? el("div", { class: "ch-sub", style: { marginTop: "6px" }, text: `Showing first ${fmt(doc.content.length)} of ${fmt(doc.total_chars)} characters.` }) : null) : null));
  return [failed, head];
}

async function lpLoadStudy() {
  if (DEMO || settingsReadOnly()) { LP_STUDY.loadedAt = Date.now(); return; }
  try {
    const r = await call("/review/api/study");
    if (r.ok && r.body) { LP_STUDY.data = r.body; LP_STUDY.error = ""; } else LP_STUDY.error = lpHttp(r);
  } catch (e) { LP_STUDY.error = plain(e.message); }
  finally { LP_STUDY.loadedAt = Date.now(); }
  paintLearning();
}
async function lpLoadRules() {
  try {
    const r = await apiDirectorRulesLoad();
    LP_RULES.error = r && r.ok === false ? lpHttp(r) : "";
  } catch (e) { LP_RULES.error = plain(e.message); }
  finally { CH.directorRules.loadedAt = Date.now(); }
  if (!LP.root.hidden && LP.sub === "standing") paintLearning();
}

const lpStudySave = patch => lpStudyAction(Object.assign({ action: "save" }, patch)).catch(err => toast("Could not save: " + plain(err.message) + ".", "bad"));
function lpStudySwitch(cfg, key, label, desc) {
  const id = "lpStudy_" + key, on = cfg[key] !== false;
  return setRow(label, [el("p", { id: id + "Desc", class: "hint", text: desc })],
    [el("button", { class: "switch", type: "button", role: "switch", "aria-checked": String(on), "aria-labelledby": id + "Lbl", "aria-describedby": id + "Desc", disabled: LP_STUDY.busy || settingsReadOnly(), dataset: { study: key }, on: { click: () => lpStudySave({ [key]: !on }) } })], id + "Lbl");
}
function lpStudyFailure(st) {
  const stats = st.stats || {}, why = s(st.last_error || stats.last_error);
  if (!why) return null;
  const at = toMs(st.last_error_at || stats.last_error_at || st.last_attempt_at || stats.last_attempt_at);
  return el("div", { class: "callout warn", role: "status", dataset: { fid: "lp-study-failure" }, text: "Last failure" + (Number.isFinite(at) && at > 0 ? " " + rel(at) : "") + ": " + why });
}
async function lpStudyAction(payload) {
  LP_STUDY.busy = true;
  paintLearning();
  try {
    const res = await postJson("/review/api/study", payload);
    if (res && res.status) LP_STUDY.data = res.status;
    else if (res && res.config) LP_STUDY.data = res;
    LP_STUDY.loadedAt = Date.now();
    LP_STUDY.error = "";
    return res;
  } finally {
    LP_STUDY.busy = false;
    paintLearning();
  }
}

function lpRenderSecondBrain() {
  if (!CH.memory.loadedAt && !DEMO) {
    apiChatMemoryLoad().catch(() => {}).then(() => { if (!LP.root.hidden && LP.sub === "brain") paintLearning(); });
    return [el("p", { class: "hint", text: "Loading Second Brain…" })];
  }
  const failed = CH.memory.error ? lpRetry("the Second Brain", CH.memory.error, () => { CH.memory.loadedAt = 0; CH.memory.error = ""; }) : null;
  return [failed, failed && !(CH.memory.entries || []).length ? null : paintMemoryBrain()];
}

function lpRenderStandingRules() {
  if (settingsReadOnly()) return [el("p", { class: "hint", text: "Standing Rules & Persistent Memory are private to the owner and Director." })];
  if (!CH.directorRules.loadedAt && !DEMO) {
    CH.director = true;
    lpLoadRules();
    return [el("p", { class: "hint", text: "Loading Standing Rules…" })];
  }
  if (LP_RULES.error && !(CH.directorRules.rules || []).length) return [lpRetry("Standing Rules", LP_RULES.error, () => { CH.directorRules.loadedAt = 0; LP_RULES.error = ""; })];
  const allRules = CH.directorRules.rules || [];
  const activeCount = allRules.filter(r => r.active !== false).length;
  const catLabels = { standing_rule: "Standing Rule", memory: "Memory", constraint: "Constraint", preference: "Preference" };
  const prioLabels = { critical: "Critical", high: "High", normal: "Normal" };
  const editing = CH.directorRules.editingId ? allRules.find(r => r.id === CH.directorRules.editingId) : null;
  return [
    LP_RULES.error ? lpRetry("Standing Rules", LP_RULES.error, () => { CH.directorRules.loadedAt = 0; LP_RULES.error = ""; }) : null,
    el("div", { class: "ch-card" },
      el("div", { class: "ch-card-head" },
        el("div", null,
          el("strong", null, iconLabel("shield", `Standing Rules & Persistent Memory (${activeCount} active)`)),
          el("div", { class: "ch-sub", text: "Shared automatically with the 24/7 Manager (DeepSeek), On-Demand Director (Claude), and Director Office." })),
        el("div", { class: "ch-row", style: { gap: "6px" } },
          el("button", { class: "btn sm", type: "button", text: "Copy Briefing", on: { click: () => {
            if (navigator.clipboard) navigator.clipboard.writeText(CH.directorRules.briefing || "").then(() => toast("Copied Standing Rules briefing.", "ok")).catch(() => {});
          } } }),
          el("button", { class: "btn sm", type: "button", text: "Refresh", on: { click: () => lpLoadRules() } }))),
      el("form", { class: "ch-shift-edit", style: { padding: "12px 14px", borderBottom: "1px solid var(--line)" }, on: { submit: async e => {
        e.preventDefault();
        if (CH.directorRules.saving) return;
        const f = e.currentTarget, title = f.ruleTitle.value.trim(), content = f.ruleContent.value.trim();
        if (!title || !content) { toast("Title and details are required.", "warn"); return; }
        CH.directorRules.saving = true;
        try {
          await apiDirectorRulesAction({ action: editing ? "update" : "add", id: editing ? editing.id : undefined, title, content, category: f.ruleCat.value, priority: f.rulePrio.value });
          CH.directorRules.editingId = 0;
          f.reset();
          toast(editing ? "Standing rule updated." : "Standing rule added.", "ok");
          paintLearning();
        } catch (err) { toast("Save failed: " + plain(err.message) + ".", "bad"); }
        finally { CH.directorRules.saving = false; }
      } } },
        el("div", { class: "ch-row", style: { gap: "8px", flexWrap: "wrap" } },
          el("input", { name: "ruleTitle", type: "text", placeholder: "Standing rule or permanent memory title…", value: editing ? editing.title : "", style: { flex: "1 1 280px", padding: "6px 10px" } }),
          el("select", { name: "ruleCat", style: { height: "32px" } }, ...Object.entries(catLabels).map(([k, lbl]) => el("option", { value: k, text: lbl, selected: (editing ? editing.category : "standing_rule") === k }))),
          el("select", { name: "rulePrio", style: { height: "32px" } }, ...Object.entries(prioLabels).map(([k, lbl]) => el("option", { value: k, text: lbl, selected: (editing ? editing.priority : "high") === k })))),
        el("textarea", { name: "ruleContent", rows: 3, placeholder: "Exact rule, constraint, or persistent memory…", value: editing ? editing.content : "", style: { width: "100%", marginTop: "8px", padding: "8px 10px" } }),
        el("div", { class: "ch-row", style: { marginTop: "8px", gap: "8px" } },
          el("button", { class: "btn sm primary", type: "submit", text: editing ? "Save Changes" : "+ Add Rule / Memory" }),
          editing ? el("button", { class: "btn sm", type: "button", text: "Cancel Edit", on: { click: () => { CH.directorRules.editingId = 0; paintLearning(); } } }) : null)),
      !allRules.length
        ? el("div", { class: "ch-empty", text: "No standing rules added yet." })
        : el("div", { class: "ch-rows" }, ...allRules.map(r => {
            const isActive = r.active !== false;
            const prioColor = r.priority === "critical" ? "var(--ember)" : r.priority === "high" ? "var(--brass)" : "var(--mute)";
            return el("div", { class: "ch-row-item", style: isActive ? null : { opacity: "0.55" } },
              el("div", { class: "ch-row-main" },
                el("div", { class: "ch-row-title", style: { display: "flex", alignItems: "center", gap: "8px", flexWrap: "wrap" } },
                  el("span", { class: "ch-tag", style: { borderColor: prioColor, color: prioColor }, text: (prioLabels[r.priority] || r.priority || "High").toUpperCase() }),
                  el("span", { class: "ch-tag", text: catLabels[r.category] || r.category }),
                  !isActive ? el("span", { class: "ch-tag", text: "PAUSED" }) : null,
                  el("strong", { text: r.title })),
                el("div", { style: { marginTop: "4px", whiteSpace: "pre-wrap", fontSize: "13px", lineHeight: "1.45" }, text: r.content })),
              el("div", { class: "ch-row", style: { gap: "6px", flexShrink: 0 } },
                el("button", { class: "btn sm", type: "button", text: isActive ? "Pause" : "Enable", on: { click: async () => {
                  try { await apiDirectorRulesAction({ action: "toggle", id: r.id, active: !isActive }); paintLearning(); }
                  catch (err) { toast("Update failed: " + plain(err.message) + ".", "bad"); }
                } } }),
                el("button", { class: "btn sm", type: "button", text: "Edit", on: { click: () => { CH.directorRules.editingId = r.id; paintLearning(); } } }),
                el("button", { class: "btn sm", type: "button", text: "Delete", on: { click: async () => {
                  if (!confirm(`Delete standing rule "${r.title}"?`)) return;
                  try { await apiDirectorRulesAction({ action: "delete", id: r.id }); toast("Standing rule deleted.", "ok"); paintLearning(); }
                  catch (err) { toast("Delete failed: " + plain(err.message) + ".", "bad"); }
                } } })));
          }))),
  ];
}

function lpRenderStudyLoop() {
  if (settingsReadOnly()) return [el("p", { class: "hint", text: "Autonomous Study & Critique controls are owner-only." })];
  if (!LP_STUDY.loadedAt && !DEMO) {
    lpLoadStudy();
    return [el("p", { class: "hint", text: "Loading Autonomous Study status…" })];
  }
  const failed = LP_STUDY.error ? lpRetry("the Auto-Study status", LP_STUDY.error, () => { LP_STUDY.loadedAt = 0; LP_STUDY.error = ""; }) : null;
  if (failed && !LP_STUDY.data) return [failed];
  const st = LP_STUDY.data || { config: { enabled: true, curate_enabled: true, hourly_study_enabled: true, daily_critique_enabled: true }, stats: {}, latest_critique: {}, study_runs: [], recent_curations: [] };
  const cfg = st.config || {};
  const stats = st.stats || {};
  const crit = st.latest_critique || {};
  return [
    failed, lpStudyFailure(st),
    el("div", { class: "ch-card" },
      el("div", { class: "ch-card-head" },
        el("div", null,
          el("strong", null, iconLabel("shield", "Self-Improving Auto-Study (DeepSeek Hourly + Claude 24h Teacher)")),
          el("div", { class: "ch-sub", text: `Runs automatically with zero micromanagement. DeepSeek (${st.opencode_model_resolved || "oc_deepseek_v4_1_flash"}) curates PR lessons + studies every hour into Second Brain; Claude (${cfg.claude_model || "sonnet"}) critiques & teaches it every 24 hours.` })),
        el("div", { class: "ch-row", style: { gap: "6px" } },
          el("button", { class: "btn sm", type: "button", disabled: LP_STUDY.busy, text: LP_STUDY.busy ? "Running…" : "Run Study Now", on: { click: async () => {
            try { await lpStudyAction({ action: "run_study" }); toast("Hourly DeepSeek study pass complete.", "ok"); }
            catch (err) { toast("Study failed: " + plain(err.message) + ".", "bad"); }
          } } }),
          el("button", { class: "btn sm", type: "button", disabled: LP_STUDY.busy, text: "Run 24h Claude Teacher", on: { click: async () => {
            try { await lpStudyAction({ action: "run_critique" }); toast("Claude Teacher critique saved.", "ok"); }
            catch (err) { toast("Critique failed: " + plain(err.message) + ".", "bad"); }
          } } }),
          el("button", { class: "btn sm", type: "button", text: "Refresh", on: { click: () => lpLoadStudy() } }))),
      el("div", { style: { padding: "4px 14px", borderBottom: "1px solid var(--line)" } },
        lpStudySwitch(cfg, "enabled", "Auto-Study", "Master switch. Off stops every job below."),
        lpStudySwitch(cfg, "curate_enabled", "Curate PR lessons", "DeepSeek turns each reviewed pull request into lessons."),
        lpStudySwitch(cfg, "hourly_study_enabled", "Hourly study pass", "DeepSeek studies the RE library and past reviews into the Second Brain every hour."),
        lpStudySwitch(cfg, "daily_critique_enabled", "Daily Claude teacher critique", "Claude critiques the hourly work and writes guidance every 24 hours.")),
      el("div", { class: "ch-metrics", style: { padding: "10px 14px", borderBottom: "1px solid var(--line)" } },
        el("div", { class: "ch-metric" }, el("b", { text: String(stats.curations || 0) }), el("span", { text: "PR lessons curated" })),
        el("div", { class: "ch-metric" }, el("b", { text: String(stats.study_runs || 0) }), el("span", { text: "Hourly study runs" })),
        el("div", { class: "ch-metric" }, el("b", { text: String(stats.brain_entries_created || 0) }), el("span", { text: "Brain entries added" })),
        el("div", { class: "ch-metric" }, el("b", { text: String(stats.re_docs_studied || 0) }), el("span", { text: "RE docs studied" })),
        el("div", { class: "ch-metric" }, el("b", { text: String(stats.critiques || 0) }), el("span", { text: "24h Claude critiques" })),
        el("div", { class: "ch-metric" }, el("b", { text: String(stats.brain_entries_pruned || 0) }), el("span", { text: "Low-value pruned" }))),
      crit.updated_study_guidance ? el("div", { class: "ch-shift-box", style: { margin: "12px 14px" } },
        el("div", { class: "ch-row", style: { justifyContent: "space-between", marginBottom: "4px" } },
          el("strong", { text: "Latest 24h Claude Teaching Guidance (read by DeepSeek every hour & PR)" }),
          crit.at ? el("span", { class: "ch-sub", text: rel(toMs(crit.at)) }) : null),
        crit.what_went_well ? el("div", { style: { fontSize: "12.5px", marginBottom: "4px", color: "var(--moss)" }, text: "Good: " + crit.what_went_well }) : null,
        crit.what_to_fix ? el("div", { style: { fontSize: "12.5px", marginBottom: "6px", color: "var(--brass)" }, text: "Fix: " + crit.what_to_fix }) : null,
        el("div", { style: { whiteSpace: "pre-wrap", fontSize: "13px" }, text: crit.updated_study_guidance })) : el("div", { class: "ch-sub", style: { padding: "10px 14px" }, text: "No 24h Claude Teacher critique yet — runs automatically after 24 hours of study or click Run 24h Claude Teacher." }),
      (st.study_runs || []).length ? el("div", { class: "ch-rows" }, ...(st.study_runs || []).map(r => el("div", { class: "ch-row-item" },
        el("div", { class: "ch-row-main" },
          el("div", { class: "ch-row-title", text: r.summary || "Hourly study run" }),
          el("div", { class: "ch-row-meta", text: `Model: ${r.model || "deepseek"} · Brain IDs: ${(r.created_brain_ids || []).join(", ") || "none"} · ${rel(toMs(r.at))}` }))))) : null),
  ];
}

const LEARN_ALIAS = { overview: "outcomes", auto: "outcomes", block: "outcomes", data: "outcomes", local: "outcomes", suppressed: "lessons", rules: "standing" };
const LEARN_SECTIONS = [
  { id: "brain", title: "Second Brain", intro: "Unified Second Brain: team memories, DeepSeek hourly study entries, and the interactive Reviewer Map.",
    render: () => lpRenderSecondBrain() },
  { id: "re", title: "RE Library", intro: "Indexed Reverse-Engineering vault (/re-docs): functions, RVAs, classes/structs, record formats, and DeepSeek auto-learning.",
    render: () => lpRenderReLibrary() },
  { id: "standing", title: "Standing Rules", intro: "Permanent rules and persistent memory followed by the Manager, Director, and automated reviews.",
    render: () => lpRenderStandingRules() },
  { id: "study", title: "Auto-Study", intro: "Self-improving loop: DeepSeek curates PR lessons & studies hourly; Claude critiques and teaches it every 24 hours.",
    render: () => lpRenderStudyLoop() },
  { id: "lessons", title: "Automated Lessons", intro: "Managed automatically by DeepSeek Lesson Curator & Claude. You do not need to micromanage these.",
    render: (d, cfg) => lpLessons(Array.isArray(d.lessons) ? d.lessons : [], cfg) },
  { id: "outcomes", title: "Outcomes & Rules", intro: "How findings landed, repository rules files, and merge-block status (all automated).",
    render: (d, cfg) => [
      ...lpOverview(d),
      lpToggle("lpBlock", "Block merging on open serious findings", "Posts pr-review/blocking-findings on open PRs.", cfg.block, v => ({ block: v })),
      lpChoice("Findings that block", ["high", "medium"], cfg.block_severity, v => (v === "high" ? "Only high" : "Medium and high"), v => lpSet({ block_severity: v }), !cfg.block, "block_severity"),
      lpToggle("lpAppr", "Ask before a learned lesson switches on", "Off: lessons switch on automatically once they have enough evidence.", cfg.approval, v => ({ approval: v })),
      lpChoice("Pull requests needed", [2, 3, 4, 5, 6, 8, 10], cfg.votes, String, v => lpSet({ votes: v }), false, "votes"),
      lpToggle("lpPub", "Commit the learning data to each repository", "Every hour, when anything changed, as a pull request from the server's GitHub token account in each configured repository. Needs the token to have Contents and Pull requests write.", cfg.publish, v => ({ publish: v })),
      lpToggle("lpLocal", "Use the local model in the second check", (LP.data.local_model || {}).set ? "Adds one short request per draft finding to the second check." : "Set the endpoint on the server first.", cfg.local_filter, v => ({ local_filter: v }), !(LP.data.local_model || {}).set && !cfg.local_filter),
      lpToggle("lpShare", "Share lessons across repositories", "Let lessons learned in one repository help reviews in all repositories.", cfg.share_learning, v => ({ share_learning: v })),
    ] },
];
// Show one repository's share (or "" for all). Lessons and settings stay shared either way.
function lpFilter(repo) {
  LP.filter = lpRepos().includes(repo) ? repo : ""; LP.editing = null;
  paintLearning();
}
function paintLearning() {
  if (LP.root.hidden) return;
  const repos = lpRepos();
  if (LP.filter && !repos.includes(LP.filter)) LP.filter = "";
  const sec = LEARN_SECTIONS.find(x => x.id === LP.sub) || LEARN_SECTIONS[0];
  let body;
  if (sec.id === "brain" || sec.id === "re" || sec.id === "standing" || sec.id === "study") {
    body = sec.render({}, {}).filter(Boolean);
  } else if (!LP.data) body = el("p", { class: "hint", text: LP.error ? "" : "Loading…" });
  else {
    const d = lpView(LP.data), cfg = Object.assign({ approval: false, votes: 3, block: false, block_severity: "high", publish: false, local_filter: false, share_learning: false }, LP.data.settings || {});
    body = sec.render(d, cfg).filter(Boolean);
  }
  const top = LP.root.scrollTop;
  const tabOffset = LP.root.querySelector(".sptabs")?.scrollLeft;
  put(LP.root, el("div", { class: "sptop" },
    workspaceHeading("Learning", "lpTitle", "Explore what reviews have learned, which findings were fixed, and the lessons used in future reviews.",
      el("button", { class: "btn", type: "button", dataset: { fid: "lp-back" }, text: learningBack() ? "← Settings" : "← Back", title: learningBack() ? "Back to Settings" : "Back to pull requests",
        on: { click: () => { const to = learningBack(); if (to) go(to); else leavePage(); } } }),
      repos.length > 1 && sec.id !== "brain" && sec.id !== "re" ? el("select", { "aria-label": "Show what was learned in", title: "Lessons and settings are shared by every repository. This only narrows what is shown.", dataset: { fid: "lp-filter" },
        on: { change: e => lpFilter(e.target.value) } },
        el("option", { value: "", text: "All repositories", selected: !LP.filter }), ...repos.map(r => el("option", { value: r, text: r, selected: r === LP.filter }))) : null),
    tabStrip("Learning sections", LEARN_SECTIONS, sec.id, x => "#learning/" + x.id)),
    el("div", { class: "spc", id: "lp-sec-" + sec.id, role: "region", "aria-labelledby": "lp-h-" + sec.id },
      el("div", { class: "spsh" }, el("h3", { id: "lp-h-" + sec.id, text: sec.title }), el("p", { text: sec.intro })),
      LP.error ? el("div", { class: "callout warn", role: "status" }, el("p", { text: LP.error }), el("button", { class: "btn sm", type: "button", text: "Retry", on: { click: loadLearning } })) : null,
      LP_OWNER.includes(sec.id) && settingsReadOnly() ? el("div", { class: "callout info", role: "status", dataset: { fid: "lp-owner-only" }, text: LP_OWNER_ONLY }) : null,
      ...[].concat(body)));
  LP.root.scrollTop = top;
  keepWorkspaceTabVisible(LP.root, tabOffset);
}
async function loadLearning() {
  LP.error = ""; paintLearning();
  try {
    const d = await apiLearning();
    if (!d || typeof d !== "object" || !Array.isArray(d.lessons)) throw new Error("this server does not support learning yet");
    LP.data = d;
  } catch (e) { LP.error = "Could not load what the reviewer has learned: " + plain(e.message) + "."; }
  paintLearning();
}
function hideLearningPage() {
  LP.root.hidden = true; LP.btn.setAttribute("aria-pressed", "false");
  if (route().page === "learning") history.replaceState(null, "", location.pathname + location.search);
}
function openLearning(sub) {
  const first = LP.root.hidden;
  if (sub === "graph") {
    LP.sub = "brain";
    if (typeof CH !== "undefined" && CH && CH.memory) CH.memory.mode = "reviewmap";
  } else {
    const want = LEARN_ALIAS[sub] || sub;
    LP.sub = LEARN_SECTIONS.some(x => x.id === want) ? want : LEARN_SECTIONS[0].id;
  }
  if (first) {
    closeEffortMenu(false);
    if (S.drawer) closeDrawer();
    LP.prevHist = H.on;
    if (H.on) { closeHist(); H.bar.hidden = H.wrap.hidden = true; }
    for (const id of ["notices", "stats"]) { const n = document.getElementById(id); if (n) n.hidden = true; }
    document.querySelector(".toolbar:not(#histbar)").hidden = true;
    $("#tablewrap").hidden = true;
    LP.root.hidden = false;
    LP.btn.setAttribute("aria-pressed", "true");
    loadLearning();
  } else paintLearning();
  LP.root.scrollTop = 0;
  const h = LP.root.querySelector("h2");
  if (h) h.focus();
}
function closeLearning(refocus) {
  if (LP.root.hidden) return;
  stopSpaceMusic();
  hideLearningPage();
  showHistory(LP.prevHist);
  if (refocus) LP.btn.focus();
}

