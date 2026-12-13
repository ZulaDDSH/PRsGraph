/* Target Code Projection SVG diagram, Code Proof score, and Blueprint editor for Goals (#goals). */
const GP_UI = (() => {
  const SVG_NS = "http://www.w3.org/2000/svg";
  const editOpen = new Set();
  const drafting = new Set();
  const drafts = new Map();

  function svgEl(tag, attrs, text) {
    const node = document.createElementNS(SVG_NS, tag);
    if (attrs) {
      for (const [k, v] of Object.entries(attrs)) {
        if (v !== null && v !== undefined) node.setAttribute(k, String(v));
      }
    }
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function renderProjectionSvg(graph, onFocusFile) {
    const nodes = Array.isArray(graph?.nodes) ? graph.nodes : [];
    const edges = Array.isArray(graph?.edges) ? graph.edges : [];
    if (!nodes.length) {
      return el("div", { class: "gp-empty-svg", text: "No blueprint nodes yet — click Draft Blueprint or Edit Blueprint to project target files, wiring, and removals." });
    }

    const callers = nodes.filter(n => n.role === "caller");
    const targets = nodes.filter(n => n.role !== "caller" && n.role !== "remove");
    const removes = nodes.filter(n => n.role === "remove");
    const cols = [];
    if (callers.length) cols.push({ title: "ENTRYPOINTS / CALLERS", items: callers });
    if (targets.length) cols.push({ title: "TARGET FEATURE CODE", items: targets });
    if (removes.length) cols.push({ title: "SCHEDULED REMOVALS", items: removes });
    if (!cols.length) cols.push({ title: "TARGET CODE", items: nodes });

    const colW = 240, colGap = 90, nodeW = 216, nodeH = 44, rowGap = 14, padX = 24, padTop = 36, padBot = 20;
    const maxRows = Math.max(1, ...cols.map(c => c.items.length));
    const width = padX * 2 + cols.length * colW + (cols.length - 1) * colGap;
    const height = Math.max(150, padTop + maxRows * (nodeH + rowGap) + padBot);

    const pos = new Map();
    const svg = svgEl("svg", {
      class: "gp-svg",
      viewBox: `0 0 ${width} ${height}`,
      role: "img",
      "aria-label": "Target Code Projection diagram",
    });

    cols.forEach((col, ci) => {
      const cx = padX + ci * (colW + colGap);
      svg.append(svgEl("text", { class: "gp-col-title", x: cx + nodeW / 2, y: 18, "text-anchor": "middle" }, col.title));
      col.items.forEach((n, ri) => {
        const x = cx;
        const y = padTop + ri * (nodeH + rowGap);
        pos.set(n.id, { x, y, cx: x + nodeW / 2, cy: y + nodeH / 2, right: x + nodeW, left: x, node: n });
      });
    });

    // Draw edges first
    for (const e of edges) {
      const a = pos.get(e.from), b = pos.get(e.to);
      if (!a || !b) continue;
      const x1 = a.x < b.x ? a.right : a.left;
      const y1 = a.cy;
      const x2 = a.x < b.x ? b.left : b.right;
      const y2 = b.cy;
      const dx = Math.max(36, Math.abs(x2 - x1) * 0.45);
      const d = `M ${x1} ${y1} C ${x1 + (a.x < b.x ? dx : -dx)} ${y1}, ${x2 + (a.x < b.x ? -dx : dx)} ${y2}, ${x2} ${y2}`;
      const cls = e.state === "missing" ? "gp-edge is-missing" : "gp-edge is-verified";
      const path = svgEl("path", { class: cls, d });
      path.append(svgEl("title", null, `${a.node.full_path} -> ${b.node.full_path} (${e.state === "missing" ? "missing edge" : "verified edge"})`));
      svg.append(path);
    }

    // Draw nodes
    for (const [, p] of pos) {
      const n = p.node;
      const st = s(n.state) || "context";
      const g = svgEl("g", { class: `gp-node is-${st}`, transform: `translate(${p.x},${p.y})` });
      g.append(svgEl("rect", { class: "gp-node-box", width: nodeW, height: nodeH, rx: 8, ry: 8 }));
      const lbl = s(n.label);
      const trimLbl = lbl.length > 27 ? "…" + lbl.slice(-26) : lbl;
      g.append(svgEl("text", { class: "gp-node-lbl", x: 12, y: 19 }, trimLbl));
      const sub = st === "missing"
        ? "Missing — not built yet"
        : st === "still_present"
          ? "Still on disk — remove"
          : st === "isolated"
            ? "Isolated — 0 callers"
            : st === "verified"
              ? `Verified · ${n.callers || 0} callers`
              : `Caller · ${n.symbols || 0} sym`;
      g.append(svgEl("text", { class: "gp-node-sub", x: 12, y: 34 }, sub));
      if (st === "still_present") {
        g.append(svgEl("line", { class: "gp-strike", x1: 10, y1: 15, x2: nodeW - 10, y2: 15 }));
      }
      g.append(svgEl("title", null, `${n.full_path} (${st})`));
      if (st !== "missing" && typeof onFocusFile === "function") {
        g.style.cursor = "pointer";
        g.addEventListener("click", () => onFocusFile(n.full_path));
      }
      svg.append(g);
    }

    const legend = el("div", { class: "gp-legend" },
      el("span", { class: "gp-leg-item" }, el("i", { class: "gp-swatch is-verified" }), "Verified & Wired"),
      el("span", { class: "gp-leg-item" }, el("i", { class: "gp-swatch is-isolated" }), "Exists (Isolated)"),
      el("span", { class: "gp-leg-item" }, el("i", { class: "gp-swatch is-missing" }), "Missing (Target Ghost)"),
      el("span", { class: "gp-leg-item" }, el("i", { class: "gp-swatch is-still_present" }), "Still Present (Remove)"));

    return el("div", { class: "gp-svg-wrap" }, svg, legend);
  }

  function renderProjectionPanel(goal, data, opts) {
    const proj = (data && data.projection) ? data.projection : null;
    if (!proj) return el("p", { class: "gl-empty", text: "Projection data unavailable." });

    const isEditing = editOpen.has(goal.id);
    const isDrafting = drafting.has(goal.id);
    const bp = drafts.get(goal.id) || proj.blueprint || { must_exist: [], must_connect: [], must_remove: [], require_tests: false };
    const confCls = proj.confidence === "high" ? "is-high" : proj.confidence === "medium" ? "is-med" : "is-low";

    const proofText = proj.code_proof_pct === null || proj.code_proof_pct === undefined
      ? "No blueprint yet"
      : `${proj.code_proof_pct}% (${proj.passed_contracts}/${proj.total_contracts} contracts)`;

    const header = el("div", { class: "gp-dual-bar" },
      el("div", { class: "gp-dual-meters" },
        el("div", { class: "gp-meter" },
          el("span", { class: "gp-meter-lbl", text: "Milestones" }),
          el("strong", { text: `${proj.milestone_pct ?? 0}%` })),
        el("div", { class: "gp-meter" },
          el("span", { class: "gp-meter-lbl", text: "Code Proof" }),
          el("strong", { class: proj.code_proof_pct === 100 ? "is-ok" : (proj.code_proof_pct !== null && proj.code_proof_pct < 100 ? "is-warn" : ""), text: proofText })),
        el("span", { class: "gp-conf " + confCls, text: s(proj.confidence_label) })),
      el("div", { class: "gp-dual-acts" },
        el("button", {
          class: "btn sm",
          type: "button",
          disabled: isDrafting,
          text: isDrafting ? "Drafting…" : "Draft Blueprint",
          title: "Auto-extract expected files, connections, and removals from this goal, linked docs, and PRs",
          on: { click: async () => {
            drafting.add(goal.id);
            opts.onRepaint();
            try {
              const res = await postJson("/review/api/goals/blueprint/draft", { goal: goal.id });
              if (res && res.draft) {
                drafts.set(goal.id, res.draft);
                editOpen.add(goal.id);
                toast("Drafted Target Blueprint — review and click Save Blueprint.", "ok");
              }
            } catch (err) {
              toast("Could not draft blueprint: " + plain(err.message) + ".", "bad");
            } finally {
              drafting.delete(goal.id);
              opts.onRepaint();
            }
          } },
        }),
        el("button", {
          class: "btn sm" + (isEditing ? " primary" : ""),
          type: "button",
          text: isEditing ? "Close Editor" : (proj.has_blueprint ? "Edit Blueprint" : "+ Set Blueprint"),
          on: { click: () => { if (!editOpen.delete(goal.id)) editOpen.add(goal.id); opts.onRepaint(); } },
        })));

    const mismatch = proj.mismatch_warning
      ? el("div", { class: "gp-mismatch", role: "status" }, el("strong", { text: "Completion Gap: " }), el("span", { text: proj.mismatch_warning }))
      : null;

    const editor = isEditing ? (() => {
      const existIn = el("textarea", {
        class: "gp-ed-ta",
        rows: 2,
        value: (bp.must_exist || []).join("\n"),
        placeholder: "One file or folder per line (e.g. src/OpenCw.Core/Weather/WeatherSystem.cs)",
      });
      const connIn = el("textarea", {
        class: "gp-ed-ta",
        rows: 2,
        value: (bp.must_connect || []).map(c => `${c.from} -> ${c.to}`).join("\n"),
        placeholder: "One required edge per line (e.g. PlayHost.cs -> WeatherSystem.cs)",
      });
      const remIn = el("textarea", {
        class: "gp-ed-ta",
        rows: 2,
        value: (bp.must_remove || []).join("\n"),
        placeholder: "Files/folders that must be deleted (e.g. opencw/probes/, LegacyFallbackUi.cs)",
      });
      const testsChk = el("input", { type: "checkbox", checked: Boolean(bp.require_tests) });

      return el("form", { class: "gp-editor", on: { submit: async e => {
        e.preventDefault();
        const nextBp = {
          must_exist: existIn.value.split(/[\n,]+/).map(x => x.trim()).filter(Boolean),
          must_connect: connIn.value.split("\n").map(x => x.trim()).filter(Boolean),
          must_remove: remIn.value.split(/[\n,]+/).map(x => x.trim()).filter(Boolean),
          require_tests: testsChk.checked,
        };
        await opts.onSaveBlueprint(nextBp);
        drafts.delete(goal.id);
        editOpen.delete(goal.id);
      } } },
        el("div", { class: "gp-ed-grid" },
          el("label", { class: "gp-ed-fld" }, el("span", { text: "Must Exist & Be Wired (files/folders)" }), existIn),
          el("label", { class: "gp-ed-fld" }, el("span", { text: "Required Connections (Caller -> Target)" }), connIn),
          el("label", { class: "gp-ed-fld" }, el("span", { text: "Must Be Removed / Deleted" }), remIn)),
        el("div", { class: "gp-ed-foot" },
          el("label", { class: "gp-ed-chk" }, testsChk, el("span", { text: "Require at least one test file calling into target code" })),
          el("div", { class: "gp-dual-acts" },
            proj.has_blueprint ? el("button", { class: "btn sm", type: "button", text: "Clear Blueprint", on: { click: async () => {
              await opts.onSaveBlueprint(null);
              drafts.delete(goal.id);
              editOpen.delete(goal.id);
            } } }) : null,
            el("button", { class: "btn sm primary", type: "submit", text: "Save Blueprint" }))));
    })() : null;

    const svgBox = renderProjectionSvg(proj.projection_graph, opts.onFocusFile);

    const kindLbl = { must_exist: "EXIST", must_connect: "WIRE", must_remove: "REMOVE", require_tests: "TESTS" };
    const statusLbl = { verified: "Verified", isolated: "Isolated", missing: "Missing", still_present: "Still Present" };
    const contracts = Array.isArray(proj.contracts) ? proj.contracts : [];
    const contractList = contracts.length
      ? el("div", { class: "gp-contracts" },
          ...contracts.map(c => el("div", { class: "gp-crow" },
            el("span", { class: "gp-ckind", text: kindLbl[c.kind] || c.kind }),
            el("span", { class: "gp-cstat is-" + s(c.status), text: statusLbl[c.status] || c.status }),
            el("code", { class: "gp-ctarget", text: s(c.target) }),
            el("span", { class: "gp-cdetail", text: s(c.detail) }))))
      : null;

    return el("div", { class: "gp-panel" }, header, mismatch, editor, svgBox, contractList);
  }

  return { renderProjectionPanel };
})();
window.GP_UI = GP_UI;
