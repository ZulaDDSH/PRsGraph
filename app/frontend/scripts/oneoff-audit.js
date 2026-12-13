const OA = { timer: 0, seq: 0, parts: null, report: null };

function oneOffCard() {
  const repo = el("select", { "aria-label": "Repository to audit", on: { change: loadOneOffAudit } });
  const scope = el("input", { type: "text", maxLength: 300, placeholder: "Whole repository", "aria-label": "Folder to audit" });
  const run = el("button", { class: "btn", type: "button", text: "Run audit", on: { click: runOneOffAudit } });
  const out = el("div", { role: "status" });
  const card = el("details", { class: "cg-card", "aria-label": "One-off fixes", on: { toggle: () => { if (card.open) loadOneOffAudit(); } } },
    el("summary", { text: "Find one-off fixes" }),
    el("p", { class: "cg-detail", text: "Lists code that is hard-coded to one ID or name, such as one character or one object, where every case should work. It reads the code with Claude, so it takes several minutes and uses your plan." }),
    el("div", { class: "cg-new" },
      el("label", { class: "cg-pick" }, el("span", { text: "Repository" }), repo),
      el("label", { class: "cg-pick" }, el("span", { text: "Folder (optional)" }), scope),
      run),
    out);
  OA.parts = { card, repo, scope, run, out };
  return card;
}

function setOneOffRepos(names) {
  const { card, repo } = OA.parts, chosen = repo.value;
  put(repo, ...names.map(name => el("option", { value: name, text: name })));
  if (names.includes(chosen)) repo.value = chosen;
  if (card.open) loadOneOffAudit();
}

async function loadOneOffAudit() {
  await askOneOffAudit("Could not load the audit", async repo => {
    const r = await call("/review/api/oneoff-audit?" + new URLSearchParams({ repo }));
    if (!r.ok) throw new Error(s(r.body.error) || "HTTP " + r.status);
    return r.body;
  });
}

async function runOneOffAudit() {
  OA.parts.run.disabled = true;
  await askOneOffAudit("Could not start the audit", repo => postJson("/review/api/oneoff-audit", { repo, scope: OA.parts.scope.value }, AbortSignal.timeout(120000)));
}

async function askOneOffAudit(failed, ask) {
  const { repo, run, out } = OA.parts, seq = ++OA.seq;
  clearTimeout(OA.timer);
  if (!repo.value) return;
  try {
    if (DEMO) throw new Error("the demo does not run audits");
    const body = await ask(repo.value);
    if (seq === OA.seq) paintOneOffAudit(body.report);
  } catch (e) {
    if (seq !== OA.seq) return;
    run.disabled = false;
    if (OA.report?.repo === repo.value) paintOneOffAudit(OA.report);
    else put(out);
    out.prepend(el("p", { class: "callout warn", text: `${failed}: ${graphWhy(e)}.` }));
  }
}

function waitOneOffAudit() {
  OA.timer = setTimeout(() => (CG.root.hidden || document.hidden ? waitOneOffAudit() : loadOneOffAudit()), 5000);
}

function oneOffSummary(r) {
  const where = (r.scope || "the whole repository") + (r.sha ? " at commit " + s(r.sha).slice(0, 12) : "");
  const state = r.status === "running" ? "Auditing" : r.status === "failed" ? "Stopped while auditing" : "Audited";
  if (r.literals === undefined) return `${state} ${where}.`;
  const unsure = r.unverified || 0, missed = r.unanswered || 0, unread = r.bigFiles || r.longLines;
  const limited = r.read < r.literals || r.checked + unsure + missed < r.places;
  const short = r.status === "done" && (limited || unsure || missed || unread || r.failed);
  const why = r.failed ? " Run it again." : limited ? " Only a few places are checked for each value, and one run has a size limit. A smaller folder covers more." : "";
  return `${state} ${where}. Read ${r.read} of ${r.literals} text values, checked ${r.checked} of ${r.places} suspect places, found ${r.findings.length}.`
    + (r.failed ? ` ${r.failed} calls to Claude failed (see Logs).` : "")
    + (unsure ? ` Claude could not judge ${unsure} places.` : "")
    + (missed ? ` Claude did not answer for ${missed} places.` : "")
    + (unread ? ` Skipped ${r.bigFiles || 0} files and ${r.longLines || 0} lines that are too large to read.` : "")
    + (short ? " Not everything was checked, so this list is not complete." + why : "");
}

function paintOneOffAudit(report) {
  const { run, out } = OA.parts, running = report?.status === "running";
  run.disabled = running;
  OA.report = report;
  if (!report) return put(out, el("p", { class: "cg-detail", text: "This repository has not been audited yet." }));
  const found = report.findings || [];
  const lines = found.map(f => `- ${f.path}:${f.line} ${JSON.stringify(f.value)}: ${f.reason}`);
  put(out,
    el("p", { text: oneOffSummary(report) }),
    report.error ? el("div", { class: "callout bad", text: report.error }) : null,
    found.length ? el("button", { class: "btn sm", type: "button", text: "Copy list", on: { click: async () => {
      try { await navigator.clipboard.writeText(lines.join("\n")); toast("Copied the list."); }
      catch { toast("Clipboard blocked.", "warn"); }
    } } }) : null,
    el("ul", null, ...found.map(f => el("li", null,
      el("code", { text: `${f.path}:${f.line}` }), " ", el("b", { text: JSON.stringify(f.value) }),
      el("p", { class: "cg-detail", text: f.reason })))));
  if (running) waitOneOffAudit();
}
