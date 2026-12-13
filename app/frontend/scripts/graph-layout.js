/* The map on the Learning page (#learning/graph): everything the reviewer knows, across every repository, drawn like a second brain. One dot in the
   middle for everything reviewed, a coloured hub for each group around it, and each hub ringed by its own dots. The server builds the dots
   (knowledge.py); the page lays them out in rings, so labels never sit on top of each other, and lets you pan, zoom, drag, hover and click. */
const GR = { scope: null, data: null, error: "", loading: false, nodes: [], edges: [], byId: new Map(), view: { x: 0, y: 0, k: 1 }, sel: "", hover: "", q: "", links: true,
  svg: null, world: null, drag: null, found: null, foundEl: null, headEl: null, anim: 0 };
const GR_COLOR = { center: "#8fa2ff", org: "#60a5fa", repos: "#60a5fa", kinds: "#2dd4bf", lessons: "#c084fc", outcomes: "#a3e635", reviewers: "#fb923c", rules: "#facc15",
  prs: "#f472b6", files: "#cbd5e1" };
const GR_ICON = {
  brain: "M12 4.5a2 2 0 1 1 0 4a2 2 0 0 1 0-4z M5 15a2 2 0 1 1 0 4a2 2 0 0 1 0-4z M19 15a2 2 0 1 1 0 4a2 2 0 0 1 0-4z M12 8.5V12 M12 12l-5.2 3.4 M12 12l5.2 3.4 M7 17h10",
  folder: "M3 7.5A1.5 1.5 0 0 1 4.5 6H9l2 2h8.5A1.5 1.5 0 0 1 21 9.5v8a1.5 1.5 0 0 1-1.5 1.5h-15A1.5 1.5 0 0 1 3 17.5z",
  org: "M4 20V6l7-3v17 M11 9h8v11 M3 20h18 M7 8v.01 M7 12v.01 M7 16v.01 M15 13v.01 M15 17v.01",
  search: "M10.5 4a6.5 6.5 0 1 1 0 13a6.5 6.5 0 0 1 0-13z M15.5 15.5L20 20",
  bulb: "M9 18h6 M10 21h4 M12 3a6 6 0 0 0-3.6 10.8c.6.5 1.1 1.3 1.1 2.2h5c0-.9.5-1.7 1.1-2.2A6 6 0 0 0 12 3z",
  check: "M12 3a9 9 0 1 1 0 18a9 9 0 0 1 0-18z M8 12.5l2.7 2.7l5.8-5.7",
  bot: "M5 9h14v10H5z M12 5v4 M12 3.6v.01 M9 13.5v1 M15 13.5v1 M3 13v3 M21 13v3",
  book: "M5 4.5A1.5 1.5 0 0 1 6.5 3H19v15H6.5A1.5 1.5 0 0 0 5 19.5z M5 19.5A1.5 1.5 0 0 0 6.5 21H19 M9 7h6 M9 10.5h6",
  pr: "M6 3.5a2 2 0 1 1 0 4a2 2 0 0 1 0-4z M6 16.5a2 2 0 1 1 0 4a2 2 0 0 1 0-4z M18 16.5a2 2 0 1 1 0 4a2 2 0 0 1 0-4z M6 7.5v9 M18 16.5V10a3 3 0 0 0-3-3h-4 M13 5l-2 2l2 2",
  file: "M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8z M14 3v5h5 M9 13h6 M9 17h4",
};
const GR_HUB_TEXT = {
  org: "Repositories the reviewer works on in this organisation. A dim dot has no reviewed pull request yet.",
  repos: "No repositories are set up yet. The server reviews the ones listed in its REPOS setting.",
  kinds: "Every finding has a kind. Each dot shows how often the reviewer raised that kind and how often the team fixed it. Dim dots have not come up yet.",
  lessons: "What the reviewer reads before every review. A lesson forms when the team leaves the same kind of finding unfixed on enough pull requests, or when someone teaches it. Dim dots are still gathering evidence, or turned off.",
  outcomes: "What happened to the reviewer's findings: fixed, left unfixed when the pull request merged, dismissed, merged with a reason given in a reply, or still open.",
  reviewers: "The models that wrote reviews, and the second check that re-reads each finding before it is posted.",
  rules: "Standing rules a team wrote by hand in .pr-review/rules.md, one dot per section. Sections headed with paths apply only to matching files.",
  prs: "The pull requests reviewed most recently.",
  files: "The files with the most findings.",
};
const GR_OUTCOME_TEXT = { fixed: "Findings the team fixed: a later review saw the problem gone.", ignored: "Findings still there when the pull request merged. Left unfixed often enough, a kind of finding becomes a lesson.",
  dismissed: "Findings someone dismissed on the dashboard or in a reply.", explained: "Findings left unfixed with a reason given in a reply. These count double towards a lesson.",
  open: "Findings on pull requests that are still open." };
const GR_SIGNAL = { ignored: "left unfixed at merge", dismissal: "dismissed", explained: "merged with a reason given", fixed: "fixed", teach: "taught from feedback", manual: "added by a person" };
const svgEl = (tag, attrs) => { const e = document.createElementNS(NS, tag); for (const [k, v] of Object.entries(attrs || {})) if (v !== null && v !== undefined) e.setAttribute(k, v); return e; };
const grShort = (t, n) => (s(t).length > n ? s(t).slice(0, n - 1).trimEnd() + "…" : s(t));
function grColor(n) {
  if (n.type === "center") return GR_COLOR.center;
  const h = n.type === "hub" ? n : GR.byId.get(n.hub);
  return (h && GR_COLOR[s(h.key).startsWith("org:") ? "org" : h.key]) || "#cbd5e1";
}
const grGh = (repo, path) => `https://github.com/${String(repo).split("/").map(encodeURIComponent).join("/")}${path}`;

// Break a label into lines of about `width` characters at spaces (and after a slash), at most `max` lines. Only text past the last line is
// cut, with an ellipsis; the dot's tooltip and the side panel always show it whole.
function grWrap(text, width, max) {
  const words = s(text).replace(/\//g, "/ ").split(/\s+/).filter(Boolean).flatMap(w => (w.length > width + 4 ? w.match(new RegExp(`.{1,${width}}`, "g")) : [w]));
  const lines = [];
  let cur = "";
  for (const w of words) {
    const join = cur && !cur.endsWith("/") ? cur + " " + w : cur + w;
    if (cur && join.length > width) { lines.push(cur); cur = w; } else cur = join;
  }
  if (cur) lines.push(cur);
  if (lines.length > max) { lines.length = max; lines[max - 1] = grShort(lines[max - 1] + " …", width + 1).replace(/ …$/, "…"); if (!lines[max - 1].endsWith("…")) lines[max - 1] += "…"; }
  return lines;
}
// A dot's label as lines, then its small grey line (counts or status). Hubs get their name in up to two lines; the middle, its name and its counts.
function grLabel(n) {
  if (n.lb) return n.lb;
  if (n.type === "center") n.lb = { lines: grWrap(n.label, 13, 2), sub: s(n.sub).split(" · ").filter(Boolean).slice(0, 3) };
  else if (n.type === "hub") n.lb = { lines: grWrap(n.label, 18, 2), sub: "" };
  else n.lb = { lines: grWrap(n.label, 22, 3), sub: grShort(n.sub, 34) };
  return n.lb;
}
// Sizes the boxes are measured with: roughly the width of a character at each text size, and the height of a line.
// How much a line through a label counts against a layout: a spoke most, a line to a dot less.
const GR_XW = { spoke: 4, leaf: 0.5, pen: 0.04 };
const GR_M = { leaf: 6.8, sub: 5.9, hub: 8.1, line: 15, subLine: 13, hubLine: 17, center: 78, hubR: 30 };
// A group that has nothing yet is drawn as a dashed hub with its placeholder written under its name, not as a lone dot.
const grEmptyHub = h => !!h.kids && h.kids.length > 0 && h.kids.every(k => k.type === "none");
// Where a hub's name goes: under the hub, or over it when the hub's dots fan out downwards.
function grHubText(h) {
  // An empty group has no dots, so its name and placeholder go on the outer side, clear of its spoke.
  const { lines } = grLabel(h), up = grEmptyHub(h) ? Math.sin(h.ang || 0) < -0.2 : Math.sin(h.ang || 0) > 0.55, hh = lines.length * GR_M.hubLine, w = Math.max(...lines.map(l => l.length * GR_M.hub)) + 6;
  const y = up ? h.y - GR_M.hubR - 8 - hh : h.y + GR_M.hubR + 8;
  return { up, x0: h.x - w / 2, x1: h.x + w / 2, y0: y, y1: y + hh };
}
// The box a dot and its label take up, for keeping labels apart. It also decides where each label sits.
function grBox(n) {
  if (n.type === "center") { const r = GR_M.center + 4; return { x0: n.x - r, x1: n.x + r, y0: n.y - r, y1: n.y + r }; }
  if (n.type === "hub") {
    const t = grHubText(n), r = GR_M.hubR + 4;
    n.lab = { x: n.x, y: t.y0 };
    return { x0: Math.min(n.x - r, t.x0), x1: Math.max(n.x + r, t.x1), y0: Math.min(n.y - r, t.y0), y1: Math.max(n.y + r, t.y1) };
  }
  const lb = grLabel(n);
  if (lb.w === undefined) { lb.w = Math.max(...lb.lines.map(l => l.length * GR_M.leaf), lb.sub.length * GR_M.sub, 10) + 4; lb.h = lb.lines.length * GR_M.line + (lb.sub ? GR_M.subLine : 0) + 2; }
  const { w, h } = lb;
  const hub = n.type === "none" ? GR.byId.get(n.hub) : null;
  if (hub && grEmptyHub(hub)) {
    // Written under (or over) the hub's name.
    const t = grHubText(hub), y = t.up ? t.y0 - 4 - h : t.y1 + 4;
    n.anchor = "middle"; n.x = hub.x; n.y = hub.y; n.caption = true;
    n.lab = { x: hub.x, y, h };
    return { x0: hub.x - w / 2, x1: hub.x + w / 2, y0: y, y1: y + h };
  }
  n.caption = false;
  const c = Math.cos(n.ang), sn = Math.sin(n.ang);
  let lx, ly;
  if (c > 0.38) { lx = n.x + 13; ly = n.y - h / 2; n.anchor = "start"; }
  else if (c < -0.38) { lx = n.x - 13 - w; ly = n.y - h / 2; n.anchor = "end"; }
  else { lx = n.x - w / 2; ly = sn < 0 ? n.y - 14 - h : n.y + 14; n.anchor = "middle"; }
  n.lab = { x: n.anchor === "start" ? n.x + 13 : n.anchor === "end" ? n.x - 13 : n.x, y: ly, h };
  return { x0: Math.min(lx, n.x - 9), x1: Math.max(lx + w, n.x + 9), y0: Math.min(ly, n.y - 9), y1: Math.max(ly + h, n.y + 9) };
}
const grHit = (a, b) => a.x0 < b.x1 && b.x0 < a.x1 && a.y0 < b.y1 && b.y0 < a.y1;
const grPad = (b, p) => ({ x0: b.x0 - p, x1: b.x1 + p, y0: b.y0 - p, y1: b.y1 + p });
// One hub's dots, fanned out on the side facing away from the middle (two staggered rings when there are many), as tight as their labels allow.
// Laid out around the hub at 0,0; the boxes it returns are relative to the hub.
function grCluster(h, ang) {
  const L = h.kids.length, save = [h.x, h.y];
  h.x = 0; h.y = 0; h.ang = ang;
  let best = null;
  if (grEmptyHub(h)) {
    best = { span: 0, lr: 0, rings: 1 };
  } else {
    const spans = L === 1 ? [0] : L <= 3 ? [Math.PI * 0.5, Math.PI * 0.8] : [Math.PI * 0.9, Math.PI * 1.2, Math.PI * 1.5];
    for (const span of spans) for (const rings of L > 12 ? [2, 3] : L > 6 ? [1, 2] : [1]) {
      let lr = 58;
      for (let tries = 0; tries < 30; tries++) {
        grPlaceKids(h, span, lr, rings);
        const boxes = [h, ...h.kids].map(n => grPad(grBox(n), 2));
        let clash = false;
        for (let i = 0; i < boxes.length && !clash; i++) for (let j = i + 1; j < boxes.length; j++) if (grHit(boxes[i], boxes[j])) { clash = true; break; }
        if (!clash) break;
        lr *= 1.08;
      }
      grPlaceKids(h, span, lr, rings);
      const u = grUnion([h, ...h.kids].map(grBox)), area = (u.x1 - u.x0) * (u.y1 - u.y0);
      if (!best || area < best.area) best = { span, lr, rings, area };
    }
  }
  grPlaceKids(h, best.span, best.lr, best.rings);
  const local = [h, ...h.kids].map(n => [n, n.x, n.y, grBox(n), n.ang]);
  h.x = save[0]; h.y = save[1];
  return Object.assign(best, { local });
}
function grPlaceKids(h, span, lr, rings) {
  const L = h.kids.length;
  h.kids.forEach((k, j) => {
    k.ang = L === 1 ? h.ang : h.ang - span / 2 + (span * (j + 0.5)) / L;
    const r = lr * (1 + (j % rings) * (rings === 3 ? 0.45 : 0.55));
    k.x = h.x + Math.cos(k.ang) * r; k.y = h.y + Math.sin(k.ang) * r;
  });
}
const grUnion = boxes => ({ x0: Math.min(...boxes.map(b => b.x0)), x1: Math.max(...boxes.map(b => b.x1)), y0: Math.min(...boxes.map(b => b.y0)), y1: Math.max(...boxes.map(b => b.y1)) });
// Does the line from a to b cross box r?
function grCrosses(ax, ay, bx, by, r) {
  let t0 = 0, t1 = 1;
  const dx = bx - ax, dy = by - ay;
  for (const [p, q] of [[-dx, ax - r.x0], [dx, r.x1 - ax], [-dy, ay - r.y0], [dy, r.y1 - ay]]) {
    if (p === 0) { if (q < 0) return false; continue; }
    const t = q / p;
    if (p < 0) { if (t > t1) return false; if (t > t0) t0 = t; } else { if (t < t0) return false; if (t < t1) t1 = t; }
  }
  return true;
}
// The map: the middle, then each group's hub around it with its dots fanned outwards. The groups start evenly round an oval shaped like
// the view, biggest on the roomy left and right; then each one in turn is turned a little and pulled in as close as its labels allow,
// keeping whatever makes the whole map smallest for the view. So the map fills the view and its labels read at their normal size.
function grLayout() {
  const center = GR.byId.get("center"), hubs = GR.nodes.filter(n => n.type === "hub");
  for (const n of GR.nodes) { n.x = n.y = n.ang = 0; }
  for (const h of hubs) h.kids = GR.nodes.filter(n => n.hub === h.id);
  // The layout fits the map's own shape, so it waits until the map is on the page and has a size.
  const r = GR.svg ? GR.svg.getBoundingClientRect() : null;
  if (!center || !hubs.length || !r || !r.width || !r.height) { GR.laidFor = ""; GR.nodes.forEach(grBox); return; }
  const w = r.width, vh = r.height, W = Math.max(200, w - 40), H = Math.max(200, vh - 40), N = hubs.length, STEPS = 48;
  GR.laidFor = w + "x" + vh;
  // The same dots at the same size get the same picture, without working it out again.
  const key = GR.laidFor + "|" + GR.nodes.map(n => [n.id, n.type, n.label, n.sub, n.hub].join("\u0001")).join("\u0002");
  const memo = GR.memo || (GR.memo = new Map()), saved = memo.get(key);
  if (saved) {
    memo.delete(key); memo.set(key, saved);
    for (const n of GR.nodes) { const p = saved.get(n.id); if (p) [n.x, n.y, n.ang] = p; }
    GR.nodes.forEach(grBox);
    return;
  }
  const cbox = grPad(grBox(center), 34), near = GR_M.center + GR_M.hubR + 44;
  const size = h => (grEmptyHub(h) ? 0 : h.kids.reduce((a, k) => a + 1 + grLabel(k).lines.length * 0.3, 1));
  const cache = hubs.map(() => new Map());
  const cluster = (i, q) => { q = ((q % STEPS) + STEPS) % STEPS; if (!cache[i].has(q)) cache[i].set(q, grCluster(hubs[i], (q * 2 * Math.PI) / STEPS)); return cache[i].get(q); };
  const boxesOf = (i, q, d) => { const a = (q * 2 * Math.PI) / STEPS, x = Math.cos(a) * d, y = Math.sin(a) * d; return cluster(i, q).local.map(([, , , b]) => grPad({ x0: b.x0 + x, x1: b.x1 + x, y0: b.y0 + y, y1: b.y1 + y }, 7)); };
  const hubAt = (q, d) => { const a = (q * 2 * Math.PI) / STEPS; return [Math.cos(a) * d, Math.sin(a) * d]; };
  const big = hubs.map((h, i) => [size(h), i]).sort((a, b) => b[0] - a[0] || a[1] - b[1]).map(x => x[1]);
  const st = hubs.map(() => ({ q: 0, d: 0, boxes: [] }));
  const overlaps = (i, boxes) => {
    for (const b of boxes) if (grHit(b, cbox)) return true;
    for (let j = 0; j < N; j++) if (j !== i) for (const o of st[j].boxes) for (const b of boxes) if (grHit(b, o)) return true;
    return false;
  };
  // A group's lines: its spoke from the middle, then one to each of its dots.
  const linesOf = (i, q, d) => {
    const [hx, hy] = hubAt(q, d), c = cluster(i, q), key = hx + "," + hy;
    if (c.lineKey !== key) { c.lineKey = key; c.lines = [[0, 0, hx, hy], ...c.local.slice(1).map(([, x, y]) => [hx, hy, x + hx, y + hy])]; }
    return c.lines;
  };
  // How many labels a group's lines run through, and how many other groups' lines run through its labels.
  // The spoke counts double: it is the line that says which group a hub belongs to.
  const crossings = (i, boxes, q, d) => {
    const mine = linesOf(i, q, d);
    let n = 0;
    for (let j = 0; j < N; j++) {
      if (j === i || !st[j].boxes.length) continue;
      const theirs = linesOf(j, st[j].q, st[j].d);
      for (const [k, [ax, ay, bx, by]] of mine.entries()) for (const o of st[j].boxes) if (grCrosses(ax, ay, bx, by, o)) n += k ? GR_XW.leaf : GR_XW.spoke;
      for (const [k, [ax, ay, bx, by]] of theirs.entries()) for (const b of boxes) if (grCrosses(ax, ay, bx, by, b)) n += k ? GR_XW.leaf : GR_XW.spoke;
    }
    return n;
  };
  // The closest a group can sit in one direction without touching another label.
  const closest = (i, q, upTo) => {
    let d = near, step = 20;
    while (d <= upTo && overlaps(i, boxesOf(i, q, d))) d += step;
    if (d > upTo) return null;
    let lo = Math.max(near, d - step), hi = d;
    for (let it = 0; it < 5 && lo < hi - 1; it++) { const mid = (lo + hi) / 2; if (!overlaps(i, boxesOf(i, q, mid))) hi = mid; else lo = mid; }
    return hi;
  };
  const cost = () => {
    const u = grUnion([cbox, ...st.flatMap(s => s.boxes)]), a = (u.x1 - u.x0) / W, b = (u.y1 - u.y0) / H;
    return Math.max(a, b) + 0.15 * (a + b);
  };
  // A small map is good; a spoke through a label costs about as much as growing the map by a fifth.
  const score = (i, q, d) => { const boxes = boxesOf(i, q, d), was = st[i].boxes; st[i].boxes = boxes; const c = cost() + GR_XW.pen * crossings(i, boxes, q, d); st[i].boxes = was; return c; };
  // The best place for a group in one direction: as close as it fits, or a little further out if that keeps its spoke clear.
  const best = (i, q, upTo) => {
    const d0 = closest(i, q, upTo);
    if (d0 === null) return null;
    let b = { q, d: d0, c: score(i, q, d0) };
    if (b.c - cost() > 0.05) for (const k of [1.15, 1.35, 1.6]) { const d = closest(i, q, Math.min(upTo, d0 * k)); if (d === null) break; const dd = Math.max(d, d0 * k); if (overlaps(i, boxesOf(i, q, dd))) continue; const c = score(i, q, dd); if (c < b.c) b = { q, d: dd, c }; }
    return b;
  };
  const reach = Math.max(W, H) * 1.2;
  // Place every group, biggest first, in whichever direction keeps the map smallest.
  for (const i of big) {
    let b = null;
    for (let q = 0; q < STEPS; q += 2) { const c = best(i, q, reach); if (c && (!b || c.c < b.c)) b = c; }
    if (!b) b = { q: st[i].q, d: closest(i, st[i].q, 8000) || 8000 };
    Object.assign(st[i], { q: b.q, d: b.d, boxes: boxesOf(i, b.q, b.d) });
  }
  // Then turn and pull in one group at a time while that makes the map better.
  const total = () => cost() + GR_XW.pen * 0.5 * st.reduce((a, s, i) => a + crossings(i, s.boxes, s.q, s.d), 0);
  for (let round = 0; round < 5; round++) {
    let moved = false;
    for (const i of big) {
      const was = { q: st[i].q, d: st[i].d, boxes: st[i].boxes };
      let b = { c: total(), q: was.q, d: was.d };
      for (const dq of [-4, -3, -2, -1, 0, 1, 2, 3, 4]) {
        const q = (was.q + dq + STEPS) % STEPS;
        st[i].boxes = [];
        const p = best(i, q, reach);
        if (!p) continue;
        Object.assign(st[i], { q, d: p.d, boxes: boxesOf(i, q, p.d) });
        const c = total();
        if (c < b.c - 1e-4) b = { c, q, d: p.d };
      }
      if (b.q !== was.q || Math.abs(b.d - was.d) > 1) moved = true;
      Object.assign(st[i], { q: b.q, d: b.d, boxes: boxesOf(i, b.q, b.d) });
    }
    if (!moved) break;
  }
  hubs.forEach((h, i) => {
    const { q, d } = st[i], [hx, hy] = hubAt(q, d), c = cluster(i, q);
    for (const [n, x, y, , ang] of c.local) { n.x = x + hx; n.y = y + hy; n.ang = ang; }
    h.ang = (q * 2 * Math.PI) / STEPS;
    for (const n of [h, ...h.kids]) grBox(n);
  });
  for (const n of GR.nodes) if (!Number.isFinite(n.x)) { n.x = 0; n.y = 0; n.ang = 0; grBox(n); }
  memo.set(key, new Map(GR.nodes.map(n => [n.id, [n.x, n.y, n.ang]])));
  if (memo.size > 12) memo.delete(memo.keys().next().value);
}
// The label boxes that still overlap after layout (the page checks this in CI).
function grOverlaps() {
  const all = GR.nodes, boxes = all.map(grBox), out = [];
  for (let i = 0; i < all.length; i++) for (let j = i + 1; j < all.length; j++) if (grHit(boxes[i], boxes[j])) out.push([all[i].id, all[j].id]);
  return out;
}

// Demo mode builds the same shape the server sends, from the demo lessons and a few made-up reviews.
function demoGraph(scope) {
  const repos = demoLearning.repos.filter(r => !scope || scope === "org:" + r.split("/")[0] || scope === "repo:" + r);
  const m = demoLearning.metrics || {}, byRepo = m.by_repo || {}, reviewed = repos.filter(r => byRepo[r]);
  const nodes = new Map(), edges = new Map(), votes = demoLearning.settings.votes;
  const node = (id, f) => { if (!nodes.has(id)) nodes.set(id, Object.assign({ id, label: "", sub: "", dim: false, weight: 0 }, f)); return nodes.get(id); };
  const link = (a, b, kind) => { const k = a < b ? a + "|" + b : b + "|" + a; if (nodes.has(a) && nodes.has(b) && !edges.has(k)) edges.set(k, { source: a, target: b, kind }); };
  const hub = (key, label, icon) => { node("hub:" + key, { type: "hub", key, label, icon }); link("center", "hub:" + key, "spoke"); };
  const leaf = (key, id, f) => { const n = node(id, Object.assign({ hub: "hub:" + key }, f)); link("hub:" + key, id, "leaf"); return n; };
  const prs = { [GT]: [[1040, "Retry the loader on timeouts", 6], [1031, "Admin sign-in page", 4], [1027, "Upload progress bar", 3], [1019, "Uploader retries", 2], [1012, "Loader docs", 1], [1008, "Retry timeout", 1]] };
  const files = { [GT]: [["src/admin/auth.ts", 5], ["src/loader/index.ts", 4], ["src/loader/retry.ts", 3], ["src/upload/queue.ts", 2]] };
  const rules = { [GE]: [["Team rules", ""], ["Only src/engine/**", "src/engine/**"]] };
  const plural = (n, w) => `${n} ${w}${n === 1 ? "" : "s"}`;
  const nPrs = reviewed.reduce((a, r) => a + (prs[r] || []).length, 0), kinds = {};
  // The demo keeps finding kinds for every repository together; share them out by each repository's part of all findings.
  const part = (m.total || {}).raised ? reviewed.reduce((a, r) => a + byRepo[r].raised, 0) / m.total.raised : 0;
  for (const [k, b] of Object.entries(m.by_kind || {})) {
    const t = kinds[k] = { raised: Math.round(b.raised * part), fixed: Math.round(b.fixed * part), dismissed: Math.round(b.dismissed * part), ignored: Math.round((b.open_at_close || 0) * part) };
    if (!t.raised) delete kinds[k];
  }
  const raised = Object.values(kinds).reduce((a, b) => a + b.raised, 0);
  node("center", { type: "center", label: scope ? scope.split(":").slice(1).join(":") : "Everything reviewed", sub: `${plural(nPrs, "pull request")} · ${plural(raised, "finding")}`, scope });
  const orgs = {};
  for (const r of repos) (orgs[r.split("/")[0]] = orgs[r.split("/")[0]] || []).push(r);
  for (const [o, list] of Object.entries(orgs)) {
    hub("org:" + o, grShort(o, 24), "org");
    for (const r of list) { const p = byRepo[r] ? (prs[r] || []).length : 0, l = demoLearning.lessons.filter(x => (x.repos || []).includes(r)).length; leaf("org:" + o, "repo:" + r, { type: "repo", label: r.split("/")[1], repo: r, prs: p, lessons: l, dim: !p, sub: p || l ? `${plural(p, "PR")} · ${plural(l, "lesson")}` : "not reviewed yet" }); }
  }
  hub("kinds", "What it looks for", "search");
  for (const k of ["security", "correctness", "performance", "reliability", "tests", "maintainability", "style", "docs", "other"]) {
    const b = kinds[k] || { raised: 0, fixed: 0, dismissed: 0, ignored: 0 }, decided = b.fixed + b.dismissed + b.ignored, rate = decided ? b.fixed / decided : null;
    leaf("kinds", "kind:" + k, Object.assign({ type: "kind", label: cap(k), kind: k, dim: !b.raised, fix_rate: rate, sub: b.raised ? `${b.raised} raised` + (rate === null ? "" : ` · ${Math.round(rate * 100)}% fixed`) : "none yet" }, b));
  }
  hub("lessons", "Lessons", "bulb");
  const lessons = [];
  // Lessons are shared by every repository; a scope keeps those learned there and those written for every repository.
  for (const l of demoLearning.lessons) if (!scope || !(l.repos || []).length || (l.repos || []).some(r => repos.includes(r))) lessons.push([(l.repos || []).find(r => repos.includes(r)) || "", l]);
  lessons.sort((a, b) => ({ active: 0, candidate: 1, disabled: 2 }[a[1].status] - { active: 0, candidate: 1, disabled: 2 }[b[1].status]) || (b[1].votes - a[1].votes));
  for (const [r, l] of lessons) {
    const m = /^(?:Do not report findings like|Findings like) "(.+?)"/.exec(l.text), eff = l.status !== "active" ? null : l.source !== "learned" ? "guides" : l.protected ? "lowered" : "hidden";
    const ev = (l.evidence || []).concat((l.example_prs || []).map(x => ({ signal: "ignored", repo: x.repo, pr: x.number, path: l.demo_path || null })));
    const sub = l.status === "candidate" ? (l.source === "learned" ? `${Math.min(l.votes, votes)} of ${votes} PRs` : "waiting for a person") : { hidden: "in use · asks to skip", lowered: "in use · asks to list last", guides: "in use · taught" }[eff] || "turned off";
    const n = leaf("lessons", `lesson:${l.id}`, { type: "lesson", label: grShort(m ? m[1] : l.text, 60), sub, dim: l.status !== "active", effect: eff, repo: r, lesson: Object.assign({}, l, { evidence: ev }) });
    if (l.finding_kind) link(n.id, "kind:" + l.finding_kind, "link");
  }
  if (!lessons.length) leaf("lessons", "none:lessons", { type: "none", label: "None yet", sub: `forms after ${votes} PRs`, dim: true });
  hub("outcomes", "What the team did", "check");
  const t = reviewed.reduce((a, r) => { for (const k of ["fixed", "dismissed", "open", "open_at_close"]) a[k] += byRepo[r][k] || 0; return a; }, { fixed: 0, dismissed: 0, open: 0, open_at_close: 0 });
  for (const [k, label, c] of [["fixed", "Fixed", t.fixed], ["ignored", "Left unfixed at merge", t.open_at_close], ["dismissed", "Dismissed", t.dismissed], ["explained", "Merged with a reason", lessons.length ? 1 : 0], ["open", "Still open", t.open]])
    leaf("outcomes", "outcome:" + k, { type: "outcome", label, outcome: k, count: c, dim: !c, sub: c ? plural(c, "finding") : "none yet" });
  hub("reviewers", "Reviewers", "bot");
  leaf("reviewers", "reviewer:glm", { type: "reviewer", label: "glm-4.6 (OpenCode)", model: "glm", runs: nPrs ? 14 : 0, default: true, dim: !nPrs, sub: `first pass · ${plural(nPrs ? 14 : 0, "review")}` });
  leaf("reviewers", "reviewer:sonnet", { type: "reviewer", label: "Sonnet (Claude)", model: "sonnet", runs: nPrs ? 5 : 0, dim: !nPrs, sub: `reviewer · ${plural(nPrs ? 5 : 0, "review")}` });
  leaf("reviewers", "reviewer:check", { type: "reviewer", label: "Second check", model: "sonnet", check: true, on: true, runs: nPrs ? 12 : 0, sub: `Sonnet · ${plural(nPrs ? 12 : 0, "check")}` });
  hub("rules", "Rules files", "book");
  for (const r of repos) for (const [title, paths] of ((demoLearning.rules || {})[r] || {}).chars ? rules[r] || [] : []) link(leaf("rules", `rule:${r}:${title}`, { type: "rule", label: title, repo: r, paths, sub: r.split("/")[1] }).id, "repo:" + r, "link");
  if (![...nodes.values()].some(n => n.type === "rule")) leaf("rules", "none:rules", { type: "none", label: "None yet", sub: ".pr-review/rules.md", dim: true });
  hub("prs", "Pull requests", "pr");
  for (const r of reviewed) for (const [n, title, f] of prs[r] || []) link(leaf("prs", `pr:${r}#${n}`, { type: "pr", label: `#${n} ${grShort(title, 22)}`, repo: r, number: n, title, findings: f, sub: `${r.split("/")[1]} · ${plural(f, "finding")}` }).id, "repo:" + r, "link");
  if (!nPrs) leaf("prs", "none:prs", { type: "none", label: "None yet", sub: "reviews show up here", dim: true });
  hub("files", "Files", "file");
  for (const r of reviewed) for (const [p, c] of files[r] || []) link(leaf("files", `file:${r}:${p}`, { type: "file", label: p.split("/").pop(), repo: r, path: p, count: c, sub: plural(c, "finding") }).id, "repo:" + r, "link");
  if (!reviewed.some(r => files[r])) leaf("files", "none:files", { type: "none", label: "None yet", sub: "files with findings", dim: true });
  for (const [, l] of lessons) for (const e of l.evidence || []) link(`lesson:${l.id}`, `pr:${e.repo}#${e.pr}`, "link");
  for (const [, l] of lessons) for (const x of l.example_prs || []) link(`lesson:${l.id}`, `pr:${x.repo}#${x.number}`, "link");
  const ls = lessons.map(x => x[1]), by = st => ls.filter(l => l.status === st).length, list = [...nodes.values()].filter(n => n.type === "lesson");
  const summary = [nPrs ? { text: `It has reviewed ${plural(nPrs, "pull request")} across ${repos.length === 1 ? "the repository" : repos.length + " repositories"} and raised ${plural(raised, "finding")}.`, node: "center" }
    : { text: `Nothing reviewed yet across ${repos.length === 1 ? "the repository" : repos.length + " repositories"}. Each review adds its pull request, findings and files to this map.`, node: "center" }];
  if (t.fixed + t.dismissed + t.open_at_close) summary.push({ text: `The team fixed ${Math.round((t.fixed / (t.fixed + t.dismissed + t.open_at_close)) * 100)}% of the findings it acted on: ${t.fixed} fixed, ${t.open_at_close} left unfixed at merge and ${t.dismissed} dismissed.`, node: "outcome:fixed" });
  summary.push(ls.length ? { text: `It has ${plural(ls.length, "lesson")}: ${by("active")} in use, ${by("candidate")} still gathering evidence or waiting for a person, ${by("disabled")} turned off.`, node: "hub:lessons" }
    : { text: `No lessons yet. One forms when the team leaves the same kind of finding unfixed on ${votes} pull requests, or when someone teaches it.`, node: "hub:lessons" });
  const hid = list.filter(n => n.effect === "hidden"), low = list.filter(n => n.effect === "lowered"), wait = list.filter(n => n.lesson.status === "candidate" && n.lesson.source === "learned");
  if (hid.length) summary.push({ text: `${plural(hid.length, "learned lesson")} ${hid.length === 1 ? "asks" : "ask"} the reviewer to skip a kind of finding the team keeps leaving unfixed, most often "${hid[0].label}". This is guidance given to the reviewer, not a measured drop in findings.`, node: hid[0].id });
  if (low.length) summary.push({ text: `${plural(low.length, "learned lesson")} ${low.length === 1 ? "asks" : "ask"} the reviewer to list security, correctness, high-severity or one-off fix findings like "${low[0].label}" after the others, keeping their severity and never leaving them out. This is guidance, not a measured effect.`, node: low[0].id });
  if (wait.length) summary.push({ text: `Closest to becoming a lesson: "${wait[0].label}"${wait[0].repo ? " in " + wait[0].repo : ""}, ${wait[0].sub.replace("PRs", "pull requests")} so far.`, node: wait[0].id });
  const scopes = [{ id: "", label: "All repositories" }].concat(Object.entries(demoLearning.repos.reduce((a, r) => { (a[r.split("/")[0]] = a[r.split("/")[0]] || []).push(r); return a; }, {}))
    .filter(([, l]) => l.length > 1).map(([o, l]) => ({ id: "org:" + o, label: `${o} (all ${l.length})` })), demoLearning.repos.map(r => ({ id: "repo:" + r, label: r })));
  return { scope, scopes, votes, nodes: [...nodes.values()], edges: [...edges.values()], summary,
    counts: { repos: repos.length, prs: nPrs, findings: raised, lessons: ls.length, active: by("active"), waiting: by("candidate"), off: by("disabled"), dots: nodes.size } };
}
async function grLoad(scope) {
  if (GR.loading) return;
  const again = scope === GR.scope && !!GR.data;
  GR.loading = true; GR.error = "";
  try {
    const r = DEMO ? { ok: true, body: demoGraph(scope) } : await call("/review/api/learning/graph" + (scope ? "?scope=" + encodeURIComponent(scope) : ""));
    if (!r.ok || !r.body || !Array.isArray(r.body.nodes)) throw new Error(s(r.body && r.body.error) || "HTTP " + r.status);
    if (!again) { GR.sel = ""; GR.hover = ""; }
    GR.scope = scope; GR.data = r.body;
    grBuild(r.body, again);
  } catch (e) { GR.error = "Could not load the map: " + plain(e.message) + "."; GR.scope = scope; GR.data = null; }
  GR.loading = false;
  if (typeof grRepaint === "function") grRepaint();
  else paintLearning();
  if (!GR.data) return;
  // The first layout can run before the map has its real size; lay it out again for the size it has now.
  const { w, h } = grSize();
  if (GR.laidFor !== w + "x" + h && !GR.nodes.some(n => n.moved)) { grLayout(); grRender(); if (again) grFit(false); }
  if (!again) grFit(false);
}
// Turn the server's dots and lines into the picture. A reload of the same scope keeps where each dot was, so Undo does not reshuffle the map.
function grBuild(data, keep) {
  const old = keep ? GR.byId : new Map();
  GR.byId = new Map();
  const was = new Map(GR.nodes.map((n, i) => [n.id, i]));
  GR.nodes = data.nodes.filter(n => n && typeof n.id === "string").map(n => { const m = Object.assign({}, n, { nb: new Set() }); GR.byId.set(n.id, m); return m; });
  if (keep) GR.nodes = GR.nodes.map((n, i) => [was.has(n.id) ? was.get(n.id) : 1e6 + i, n]).sort((a, b) => a[0] - b[0]).map(x => x[1]);
  GR.edges = (Array.isArray(data.edges) ? data.edges : []).map(e => Object.assign({}, e, { a: GR.byId.get(e.source), b: GR.byId.get(e.target) })).filter(e => e.a && e.b && e.a !== e.b);
  for (const e of GR.edges) { e.a.nb.add(e.b.id); e.b.nb.add(e.a.id); }
  grLayout();
  for (const n of GR.nodes) { const o = old.get(n.id); if (o && o.moved) { n.x = o.x; n.y = o.y; n.moved = true; grBox(n); } }
  grRender();
}
