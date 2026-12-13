/* Markdown */
const LIST_RE = /^( *)([-*+]|\d{1,9}[.)])\s+(.*)$/;
const FENCE_RE = /^ *(`{3,}|~{3,})\s*([^`\s]*)/;
const HEAD_RE = /^ {0,3}(#{1,6})\s+(.*?)(?:\s+#+)?\s*$/;
const HR_RE = /^ {0,3}([-*_])(?:\s*\1){2,}\s*$/;
const QUOTE_RE = /^ {0,3}>/;
const INDENT_CODE_RE = /^(?: {4}|\t)/;
const INLINE_RE = /`([^`\n]+)`|\*\*(.+?)\*\*|\*([^*\s](?:[^*]*[^*\s])?)\*|\[([^\]\n]+)\]\(([^)\s]+)(?:\s+"[^"]*")?\)|(https?:\/\/[^\s<>]*[^\s<>.,;:!?)\]'"])/g;
const indentOf = l => l.length - l.trimStart().length;
const startsBlock = l => FENCE_RE.test(l) || HEAD_RE.test(l) || HR_RE.test(l) || LIST_RE.test(l) || QUOTE_RE.test(l) || INDENT_CODE_RE.test(l);

function inline(text, parent) {
  if (text.length > 2000) { parent.append(text); return; }
  let last = 0;
  for (const m of text.matchAll(INLINE_RE)) {
    if (m.index > last) parent.append(text.slice(last, m.index));
    if (m[1] !== undefined) parent.append(el("code", { text: m[1] }));
    else if (m[2] !== undefined) inline(m[2], parent.appendChild(el("strong")));
    else if (m[3] !== undefined) inline(m[3], parent.appendChild(el("em")));
    else if (m[4] !== undefined) {
      const href = safeUrl(m[5]);
      if (href) { const a = el("a", { href, target: "_blank", rel: "noopener noreferrer" }); inline(m[4], a); parent.append(a); } else parent.append(m[0]);
    } else {
      const href = safeUrl(m[6]);
      if (href) parent.append(el("a", { href, target: "_blank", rel: "noopener noreferrer", text: m[6] })); else parent.append(m[0]);
    }
    last = m.index + m[0].length;
  }
  if (last < text.length) parent.append(text.slice(last));
}

function parseList(lines, i, parent) {
  const first = LIST_RE.exec(lines[i]), base = first[1].length, ordered = /\d/.test(first[2][0]);
  const list = el(ordered ? "ol" : "ul");
  const start = parseInt(first[2], 10);
  if (ordered && start !== 1) list.start = start;
  while (i < lines.length) {
    const im = LIST_RE.exec(lines[i]);
    if (!im || HR_RE.test(lines[i]) || im[1].length > base || /\d/.test(im[2][0]) !== ordered) break;
    const cIndent = im[1].length + im[2].length + 1, body = [im[3]];
    i++;
    while (i < lines.length) {
      const l = lines[i];
      if (!l.trim()) {
        let j = i;
        while (j < lines.length && !lines[j].trim()) j++;
        if (j < lines.length && indentOf(lines[j]) > base) { while (i < j) { body.push(""); i++; } continue; }
        const nm = j < lines.length ? LIST_RE.exec(lines[j]) : null;
        if (nm && nm[1].length <= base) i = j;
        break;
      }
      if (indentOf(l) > base) { body.push(l.slice(Math.min(/^ */.exec(l)[0].length, cIndent))); i++; continue; }
      if (body[body.length - 1].trim() && !startsBlock(l)) { body.push(l.trim()); i++; continue; }
      break;
    }
    const li = el("li");
    parseBlocks(body, li);
    list.append(li);
  }
  parent.append(list);
  return i;
}

function parseBlocks(lines, parent) {
  let i = 0, m;
  while (i < lines.length) {
    const line = lines[i];
    if (!line.trim()) { i++; continue; }
    if ((m = FENCE_RE.exec(line))) {
      const ch = m[1][0], n = m[1].length, buf = [];
      i++;
      while (i < lines.length) {
        const t = lines[i].trim();
        if (t.length >= n && t[0] === ch && t === ch.repeat(t.length)) break;
        buf.push(lines[i]); i++;
      }
      i++;
      parent.append(el("pre", null, el("code", { text: buf.join("\n") })));
      continue;
    }
    if (INDENT_CODE_RE.test(line)) {
      const buf = [];
      while (i < lines.length && (INDENT_CODE_RE.test(lines[i]) || !lines[i].trim())) {
        buf.push(lines[i].replace(INDENT_CODE_RE, "")); i++;
      }
      parent.append(el("pre", null, el("code", { text: buf.join("\n") })));
      continue;
    }
    if ((m = HEAD_RE.exec(line))) { const h = el("h" + Math.min(m[1].length + 2, 6)); inline(m[2], h); parent.append(h); i++; continue; }
    if (HR_RE.test(line)) { parent.append(el("hr")); i++; continue; }
    if (QUOTE_RE.test(line)) {
      const buf = [];
      while (i < lines.length && QUOTE_RE.test(lines[i])) { buf.push(lines[i].replace(/^ {0,3}> ?/, "")); i++; }
      const q = el("blockquote");
      parseBlocks(buf, q);
      parent.append(q);
      continue;
    }
    if (LIST_RE.test(line)) { i = parseList(lines, i, parent); continue; }
    const buf = [line.trim()];
    i++;
    while (i < lines.length && lines[i].trim() && !startsBlock(lines[i])) { buf.push(lines[i].trim()); i++; }
    const p = el("p");
    inline(buf.join(" "), p);
    parent.append(p);
  }
}

// Findings this reviewer tracks on the pull request across commits, with what each round found. The team can dismiss one so it is never raised again.
const F_LABEL = { open: ["Open", "bad"], partial: ["Partly fixed", "warn"], resolved: ["Fixed", "ok"], dismissed: ["Dismissed", ""], held: ["Held back: not confirmed", "warn"] };
const SEV_RANK = { critical: 4, high: 3, medium: 2, low: 1 };
const repeatLabel = f => {
  const t = s(f.repeat_of), i = t.lastIndexOf(":");
  return i < 0 ? "Repeat of another finding" : `Repeat of ${modelName(t.slice(0, i))} ${t.slice(i + 1)}`;
};
function isBlockingFinding(f) {
  if (!f || f.counts_open === false || (f.status !== "open" && f.status !== "partial" && !f.awaiting_confirmation)) return false;
  const ex = f.explained && typeof f.explained === "object" ? f.explained : null;
  const isDisproved = !!(ex && /^\s*DISPROVED\b/i.test(s(ex.reason)));
  const exSettled = !!(ex && (ex.accepted || (ex.check && ex.check.verdict === "upheld")));
  if (isDisproved && exSettled) return false;
  if (f.kind === "security") return true;
  if (s(f.severity).toLowerCase() === "low" || f.kind === "docs") return false;
  if (ex) return false;
  const allows = (typeof S !== "undefined" && S.settings && S.settings.ready_allows) || "none";
  const sev = s(f.severity).toLowerCase();
  if (allows === "low" && sev === "low") return false;
  if (allows === "medium" && (sev === "low" || sev === "medium")) return false;
  return true;
}
function verdictCard(pr, list, findings) {
  const result = pr.review_outcome || {}, states = queueStates(pr);
  const ciFail = pr.checks === "failure", ciWait = pr.checks === "pending" || pr.checks === "unknown";
  const openCount = Array.isArray(findings)
    ? findings.filter(f => f.counts_open ?? (f.status === "open" || f.status === "partial")).length
    : (num(result.open) || 0);
  const blockingCount = Array.isArray(findings)
    ? findings.filter(isBlockingFinding).length
    : (states.includes("findings") ? openCount : 0);
  const advisoryCount = Math.max(0, openCount - blockingCount);
  const resolvedCount = Array.isArray(findings) ? findings.filter(f => !f.repeat_of && (f.status === "resolved" || f.status === "dismissed")).length : 0;
  const waiting = num(pr.waiting_findings) || 0;
  let cls = "ok", verdict = "Ready for merge checks", detail = advisoryCount > 0 ? `No blocking findings (${fmt(advisoryCount)} non-blocking advisory note${advisoryCount === 1 ? "" : "s"} logged to the advisory board at merge).` : "No blocking findings and CI checks are clear.";
  if (ciFail || states.includes("failed") || blockingCount > 0) {
    cls = "bad";
    const parts = [];
    if (blockingCount > 0) parts.push(`${fmt(blockingCount)} blocking finding${blockingCount === 1 ? "" : "s"}`);
    if (ciFail) parts.push("CI failing");
    if (states.includes("failed")) parts.push("latest review failed");
    verdict = "Blocked from merge";
    detail = parts.join(" · ") + ".";
  } else if (ciWait || waiting > 0 || states.includes("incomplete") || stateOf(pr) === "stale" || stateOf(pr) === "none") {
    cls = "warn";
    const parts = [];
    if (waiting > 0) parts.push(`${fmt(waiting)} waiting for re-review`);
    if (ciWait) parts.push(pr.checks === "pending" ? "CI running" : "CI incomplete");
    if (states.includes("incomplete")) parts.push("review incomplete");
    if (stateOf(pr) === "stale") parts.push("new commits pushed");
    if (stateOf(pr) === "none") parts.push("not reviewed yet");
    verdict = "Needs attention";
    detail = parts.join(" · ") + ".";
  }
  const ciText = ({ success: "Passed", failure: "Failed", pending: "Running", unknown: "Incomplete" })[pr.checks] || "None";
  const jump = openCount > 0 ? el("button", { class: "btn sm", type: "button", text: "Jump to findings", on: { click: () => {
    const tab = D.body.querySelector('.dsubtab[data-dtab="findings"]');
    if (tab) tab.click();
    const target = D.body.querySelector(".fnd");
    if (target) target.scrollIntoView({ behavior: "smooth", block: "start" });
  } } }) : null;
  return el("section", { class: "vrd " + cls, "aria-label": "Pull request verdict" },
    el("div", { class: "vrd-head" },
      el("div", { class: "vrd-title" }, el("span", { class: "badge " + cls }, el("i", { class: "dot" }), verdict), el("p", { class: "vrd-sub", text: detail })),
      jump),
    el("dl", { class: "vrd-stats" },
      el("div", null, el("dt", { text: "Blocking" }), el("dd", { class: blockingCount > 0 ? "is-bad" : "", text: fmt(blockingCount) })),
      el("div", null, el("dt", { text: "Advisory" }), el("dd", { text: fmt(advisoryCount) })),
      el("div", null, el("dt", { text: "Resolved" }), el("dd", { text: fmt(resolvedCount) })),
      el("div", null, el("dt", { text: "CI" }), el("dd", { text: ciText }))));
}
const REGRESSION_TEXT_RE = /\b(regress\w*|broken caller|breaks? caller|breaking change|backwards? compat|deleted test|removed test|skipped test|signature mismatch|reintroduc\w*)\b/i;

function regressionBadgeFor(f, reg) {
  if (!f || typeof f !== "object") return null;
  if (f.regression_risk || REGRESSION_TEXT_RE.test(`${s(f.title)} ${s(f.kind)}`)) {
    return { cls: "bad", tip: "This finding flags a potential regression, broken caller, or removed test" };
  }
  if (!reg || typeof reg !== "object") return null;
  const fp = s(f.path).replace(/\\/g, "/").replace(/^\.\//, "");
  if (!fp) return null;
  const blockFiles = Array.isArray(reg.blocking_files) ? reg.blocking_files : [];
  if (blockFiles.includes(fp)) {
    const why = Array.isArray(reg.blocking) && reg.blocking.length ? reg.blocking.slice(0, 2).join("; ") : "high regression risk";
    return { cls: "bad", tip: `PR regression check flagged this file: ${why}` };
  }
  const flagFiles = Array.isArray(reg.flagged_files) ? reg.flagged_files : [];
  if (flagFiles.includes(fp)) {
    const why = Array.isArray(reg.flags) && reg.flags.length ? reg.flags.slice(0, 2).join("; ") : "regression / blast-radius signal";
    return { cls: "warn", tip: `PR regression check noted this file: ${why}` };
  }
  return null;
}

function findingsBox(pr, model, list, followup, current = true, reg = null) {
  const items = Array.isArray(list) ? list.filter(f => f && typeof f === "object" && typeof f.id === "string") : [];
  if (!items.length) return null;
  const box = el("section", { class: "fnd", "aria-label": "Tracked findings" });
  let asking = null, teaching = null, preview = null, sent = 0, version = 0, draft = { reason: "", same: false };
  const drafts = new Map(), teachDrafts = new Map(), pending = new Set();
  const paint = () => {
    const typing = document.activeElement && box.contains(document.activeElement) && document.activeElement.classList.contains("inp");
    draw();
    const field = typing && box.querySelector(".fr input.inp");
    if (field) field.focus();
  };
  const renderItem = f => {
      const live = f.status === "open" || f.status === "partial", ex = f.explained && typeof f.explained === "object" && live ? f.explained : null;
      const isDisproved = !!(ex && /^DISPROVED\b/i.test(s(ex.reason)));
      const exCheck = ex && ex.check && typeof ex.check === "object" ? ex.check : null, exSettled = !!(ex && (ex.accepted || exCheck?.verdict === "upheld"));
      const [label, cls] = num(pr.waiting_findings) > 0 && live ? ["Waiting for re-review", "warn"] : f.awaiting_confirmation ? ["Awaiting fix confirmation", "warn"] : !current && f.status === "resolved" ? ["Reported fixed; current status unavailable", "warn"] : ex && !exSettled ? [exCheck?.verdict === "failed" ? "Explanation check gave no answer" : "Explanation being checked", "warn"] : ex ? [isDisproved ? "Disproved" : "Open, explained", isDisproved ? "ok" : "warn"] : F_LABEL[f.status] || [s(f.status), ""];
      const exUrl = ex && safeUrl(ex.url);
      const exNote = ex ? el("p", { class: "fh" }, `${isDisproved ? "Disproved" : "Explained"}${ex.by ? " by " + s(ex.by) : ""}${ex.reason ? ": " + s(ex.reason) : ""}. `,
        exUrl ? el("a", { href: exUrl, target: "_blank", rel: "noopener noreferrer", text: "See the reply" }) : null,
        !exSettled ? " It still counts as open until a model has checked it against the code." + (exCheck?.verdict === "failed" ? " The check gave no answer; dismiss the finding by hand if the explanation is right." : "")
          : (exCheck?.reason ? ` Confirmed by the check: ${s(exCheck.reason)}.` : "") + (f.kind === "security" && !isDisproved ? " Security findings still block readiness when explained." : isDisproved ? " A disproved finding no longer blocks readiness." : " An explained finding no longer blocks readiness.")) : null;
      const hist = (Array.isArray(f.history) ? f.history : []).map(h => `${(F_LABEL[h.status] || [s(h.status)])[0]}${h.sha ? " in " + s(h.sha).slice(0, 7) : ""}${h.note ? ": " + s(h.note) : ""}`).join(" · ");
      const next = f.status === "dismissed" ? "open" : "dismissed";
      const send = async (btn, reason, similar) => {
        const targets = [f.id, ...(similar || []).filter(c => c.model === model).map(c => c.id)];
        if (pending.size) return;
        targets.forEach(id => pending.add(id)); btn.disabled = true;
        const mine = ++sent, formVersion = version;
        try { const r = await apiFinding({ repo: pr.repo, number: pr.number, model, id: f.id, status: next, reason, similar: (similar || []).map(c => ({ model: c.model, id: c.id })), ...(next === "dismissed" && !(similar || []).length ? { one_off: true } : {}) }); if (Array.isArray(r.findings) && mine === sent) { items.splice(0, items.length, ...r.findings); } targets.forEach(id => pending.delete(id)); if (version === formVersion) { if (asking === f.id) asking = null; if (preview && preview.id === f.id) preview = null; drafts.delete(f.id); } paint();
          if (num(r.also)) toast(`Also dismissed ${r.also} more finding${r.also === 1 ? "" : "s"} that state the same issue.`, "ok");
          if (num(r.failed)) toast(`${r.failed} matching finding${r.failed === 1 ? "" : "s"} could not be dismissed. Try again.`, "bad"); }
        catch (e) { targets.forEach(id => pending.delete(id)); toast("Could not update the finding: " + plain(e.message) + ".", "bad"); paint(); }
      };
      const btn = el("button", { class: "btn sm", type: "button", disabled: pending.has(f.id) || (next === "open" && pending.size > 0), text: next === "dismissed" ? "Dismiss" : "Reopen", title: next === "dismissed" ? "A false positive here: stop tracking it on this pull request. Nothing is learned; use Disprove to teach the reviewer." : "Track this finding again",
        on: { click: () => { if (next === "dismissed") { asking = f.id; teaching = null; version++; preview = null; draft = drafts.get(f.id) || { reason: "", same: false }; drafts.set(f.id, draft); paint(); const i = box.querySelector(".fr input"); if (i) i.focus(); } else send(btn, ""); } } });
      const disprove = async (b, payload, verb) => {
        if (pending.size) return;
        pending.add(f.id); b.disabled = true;
        try {
          const r = await apiDisprove(Object.assign({ repo: pr.repo, number: pr.number, model, id: f.id }, payload));
          if (Array.isArray(r.findings)) items.splice(0, items.length, ...r.findings);
          pending.delete(f.id);
          if (payload.action === "teach") { if (teaching === f.id) teaching = null; teachDrafts.delete(f.id); }
          paint();
          toast(s(r.note) || "Done.", r.lesson_status === "candidate" ? "info" : "ok");
        } catch (e) { pending.delete(f.id); toast(`Could not ${verb}: ` + plain(e.message) + ".", "bad"); paint(); }
      };
      const open = (f.status === "open" || f.status === "partial") && !f.repeat_of;
      const fixBtn = open ? el("button", { class: "btn sm", type: "button", disabled: pending.size > 0, text: "I fixed it", title: "Ask the bot to check the code at the latest commit now. It is ticked only when the code shows the fix.",
        on: { click: e => disprove(e.currentTarget, { action: "resolve" }, "start the fix check") } }) : null;
      const teachBtn = open ? el("button", { class: "btn sm", type: "button", disabled: pending.size > 0, text: "Disprove", title: "Say why it is wrong. The reviewer learns from it and stops raising the same thing.",
        on: { click: () => { teaching = f.id; asking = null; preview = null; version++; if (!teachDrafts.has(f.id)) teachDrafts.set(f.id, { reason: "", scope: "repo", glob: "" }); paint(); const t = box.querySelector(".fr-teach textarea"); if (t) t.focus(); } } }) : null;
      let form = null;
      if (asking === f.id) {
        const reason = el("input", { class: "inp", type: "text", maxLength: 300, placeholder: "Why? Optional, and it teaches the reviewer", "aria-label": "Why dismiss this finding (optional)" });
        reason.value = draft.reason;
        reason.addEventListener("input", () => { draft.reason = reason.value; });
        const same = el("input", { type: "checkbox", "aria-label": "Also dismiss findings that state the same issue on this pull request" });
        same.checked = draft.same;
        same.addEventListener("change", () => { draft.same = same.checked; });
        const ok = el("button", { class: "btn sm primary", type: "button", disabled: pending.size > 0, text: "Dismiss", on: { click: async () => {
          if (!same.checked) return send(ok, reason.value.trim(), []);
          ok.disabled = true;
          const formVersion = version;
          try {
            const r = await apiFinding({ repo: pr.repo, number: pr.number, model, id: f.id, preview: true });
            if (version !== formVersion || asking !== f.id) return;
            const list = Array.isArray(r.candidates) ? r.candidates : [];
            if (!list.length) return send(ok, reason.value.trim(), []);
            preview = { id: f.id, reason: reason.value.trim(), list }; paint();
          } catch (e) { toast("Could not list the matching findings: " + plain(e.message) + ".", "bad"); ok.disabled = false; }
        } } });
        reason.addEventListener("keydown", e => { if (e.key === "Enter") ok.click(); if (e.key === "Escape") { asking = null; version++; drafts.delete(f.id); paint(); } });
        form = el("div", { class: "fr" }, reason, el("label", { class: "hint", title: "Same kind and title, open or partly fixed, on this pull request only. You see the list before anything changes." }, same, " Also dismiss the same issue on this pull request"), ok, el("button", { class: "btn sm", type: "button", text: "Cancel", on: { click: () => { asking = null; version++; drafts.delete(f.id); paint(); } } }));
      }
      if (preview && preview.id === f.id) {
        const go = el("button", { class: "btn sm primary", type: "button", text: `Dismiss this and ${preview.list.length} more`, on: { click: () => send(go, preview.reason, preview.list) } });
        form = el("div", { class: "fr" }, el("p", { class: "hint", text: `These ${preview.list.length} finding${preview.list.length === 1 ? "" : "s"} on this pull request state the same issue. Only the ones listed will be dismissed.` }),
          el("ul", {}, ...preview.list.map(c => el("li", {}, el("strong", { text: s(c.id) }), el("span", { class: "hint", text: ` ${modelName(c.model)} · ${s(c.path)}${c.line ? ":" + Number(c.line) : ""} · ${s(c.severity)} · ` }), el("span", { text: s(c.title) })))),
          go, el("button", { class: "btn sm", type: "button", text: "Dismiss only this one", on: { click: () => send(go, preview.reason, []) } }), el("button", { class: "btn sm", type: "button", text: "Cancel", on: { click: () => { asking = null; version++; preview = null; drafts.delete(f.id); paint(); } } }));
      }
      if (teaching === f.id) {
        const t = teachDrafts.get(f.id) || { reason: "", scope: "repo", glob: "" };
        const folder = s(f.path).includes("/") ? s(f.path).replace(/\/[^/]*$/, "/**") : s(f.path);
        const reason = el("textarea", { class: "inp", rows: 3, maxLength: 600, placeholder: "Why is it wrong? Say it as a fact the reviewer can reuse, e.g. \"Errors here are retried by the caller, so a bare return is fine.\"", "aria-label": "Why the finding is wrong" });
        reason.value = t.reason;
        reason.addEventListener("input", () => { t.reason = reason.value; });
        const scope = el("select", { class: "inp", "aria-label": "Where the learning applies" },
          ...[["pr", "This pull request"], ["repo", "This repository"], ["org", "Every repository (owner approves)"]].map(([v, label]) => el("option", { value: v, text: label, selected: t.scope === v })));
        scope.addEventListener("change", () => { t.scope = scope.value; });
        const glob = el("input", { class: "inp", type: "text", maxLength: 200, placeholder: folder ? `Files: ${folder}` : "Files: any", "aria-label": "Files the learning covers (glob)" });
        glob.value = t.glob;
        glob.addEventListener("input", () => { t.glob = glob.value; });
        const cancel = () => { teaching = null; version++; teachDrafts.delete(f.id); paint(); };
        const ok = el("button", { class: "btn sm primary", type: "button", disabled: pending.size > 0, text: "Save learning", on: { click: () => {
          if (reason.value.trim().length < 8) { toast("Say why the finding is wrong in a sentence (8 characters or more).", "warn"); reason.focus(); return; }
          disprove(ok, { action: "teach", reason: reason.value.trim(), scope: scope.value, glob: glob.value.trim() }, "save the learning");
        } } });
        reason.addEventListener("keydown", e => { if (e.key === "Escape") cancel(); if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) ok.click(); });
        const guarded = f.kind === "security" || f.kind === "correctness" || s(f.severity) === "high" || s(f.severity) === "critical";
        form = el("div", { class: "fr fr-teach" }, reason, scope, glob, ok, el("button", { class: "btn sm", type: "button", text: "Cancel", on: { click: cancel } }),
          el("p", { class: "hint", text: guarded ? "This is a security, correctness or high severity finding, so the learning waits for the owner's approval before it hides anything."
            : "The learning is on at once for this pull request or repository. Every repository needs the owner's approval. The reason is also posted on the pull request and checked against the code." }));
      }
      const hreason = (Array.isArray(f.history) ? f.history : []).filter(h => h && h.reason).map(h => s(h.reason)).pop();
      const hold = f.status === "held" && s(f.hold) ? s(f.hold) : "";
      const sev = s(f.severity);
      const regHit = regressionBadgeFor(f, reg);
      const acts = asking === f.id || teaching === f.id || !current ? null : el("span", { class: "fnd-acts" }, fixBtn, teachBtn, btn);
      return el("li", { class: isBlockingFinding(f) ? "is-blocking" : "", id: `finding-${model}-${s(f.id)}`, dataset: { fid: `finding-${model}-${s(f.id)}` } }, el("div", { class: "ft" }, el("span", { class: "chip " + (f.repeat_of ? "" : cls), text: label }),
        f.repeat_of ? el("span", { class: "chip", title: "Another reviewer raised this first, so it is not counted as open or blocking", text: repeatLabel(f) }) : null,
        sev ? el("span", { class: "fnd-sev " + (sev === "high" || sev === "critical" ? "bad" : sev === "medium" ? "warn" : ""), text: sev }) : null,
        regHit ? el("span", { class: "fnd-reg " + regHit.cls, title: regHit.tip, text: "Regression risk" }) : null,
        el("strong", { text: s(f.id) }), el("span", { text: s(f.title) }),
        el("span", { class: "hint", text: `${s(f.path)}${f.line ? ":" + Number(f.line) : ""}` }), acts), exNote, hold ? el("p", { class: "fh", text: "Held back. " + hold }) : (hist ? el("p", { class: "fh", text: hist + (f.status === "dismissed" && hreason ? ` · Why: ${hreason}` : "") }) : null), form);
  };
  const draw = () => {
    const blocking = items.filter(isBlockingFinding);
    const held = items.filter(f => !f.repeat_of && f.status === "held");
    const advisory = items.filter(f => !f.repeat_of && !isBlockingFinding(f) && (f.status === "open" || f.status === "partial" || f.awaiting_confirmation));
    const resolved = items.filter(f => !f.repeat_of && (f.status === "resolved" || f.status === "dismissed") && !f.awaiting_confirmation);
    const repeats = items.filter(f => f.repeat_of);
    const openTotal = items.filter(f => f.counts_open ?? (f.status === "open" || f.status === "partial")).length;
    const heldTotal = held.length;
    const groups = [];
    if (blocking.length) groups.push(el("div", { class: "fnd-grp" }, el("h5", { class: "fnd-gh bad", text: `Blocking (${blocking.length})` }), el("ul", {}, ...blocking.map(renderItem))));
    if (held.length) groups.push(el("div", { class: "fnd-grp" }, el("h5", { class: "fnd-gh warn", text: `Held back — unconfirmed (${held.length})` }), el("ul", {}, ...held.map(renderItem))));
    if (advisory.length) groups.push(el("details", { class: "fnd-resolved" },
      el("summary", { text: `Advisory — non-blocking, logged to advisory board at merge (${advisory.length})` }), el("ul", {}, ...advisory.map(renderItem))));
    if (resolved.length) groups.push(el("details", { class: "fnd-resolved", open: !blocking.length && !held.length && !advisory.length },
      el("summary", { text: `Resolved & dismissed (${resolved.length})` }), el("ul", {}, ...resolved.map(renderItem))));
    if (repeats.length) groups.push(el("details", { class: "fnd-resolved" },
      el("summary", { text: `Repeats of another reviewer's findings, not counted (${repeats.length})` }), el("ul", {}, ...repeats.map(renderItem))));
    const summaryText = num(pr.waiting_findings) > 0
      ? `Tracked findings: ${openTotal} waiting for re-review of ${items.length - heldTotal}` + (heldTotal ? `, ${heldTotal} held back` : "")
      : `Tracked findings: ${blocking.length} open of ${items.length - heldTotal}` + (advisory.length ? `, ${advisory.length} advisory` : "") + (heldTotal ? `, ${heldTotal} held back` : "");
    const regBanner = reg && reg.risk && reg.risk !== "low" && Array.isArray(reg.flags) && reg.flags.length
      ? el("div", { class: "fnd-reg-banner " + (reg.risk === "high" ? "bad" : "warn") },
          el("span", { class: "fnd-reg " + (reg.risk === "high" ? "bad" : "warn"), text: `Regression risk: ${s(reg.risk)}` }),
          el("span", { text: reg.flags.slice(0, 3).join(" · ") }))
      : null;
    put(box,
      el("h4", { text: summaryText }),
      regBanner,
      el("p", { class: "hint", text: "These findings belong to this reviewer. The pull request list totals findings across all reviewers." }),
      heldTotal ? el("p", { class: "hint", text: "Held-back findings were not confirmed by the second check. They are not on the pull request and do not block merging." }) : null,
      current ? null : el("p", { class: "hint", text: "The current state of these findings could not be loaded, so they are shown as they were when this review was made and cannot be changed here." }),
      followup && followup.since ? el("p", { class: "hint", text: `Re-checked the earlier findings and looked for new problems only in the changes since commit ${s(followup.since).slice(0, 7)}.` }) : null,
      ...groups);
  };
  paint();
  return box;
}
// The second check's grade of an OpenCode review and the tokens the review used, split by provider.
const REASONING_LABEL = { strong: "strong", adequate: "adequate", weak: "weak" };
function gradeBox(grade, usage) {
  const g = grade && typeof grade === "object" && grade.checker ? grade : null;
  const u = usage && typeof usage === "object" ? usage : null;
  const total = side => (u && u[side] && num(u[side].total) !== null ? u[side].total : 0);
  if (!g && !u) return null;
  const kids = [];
  if (g) {
    const audit = g.mode === "audit";
    kids.push(el("h4", { text: `${audit ? "Audit" : "Second check"} by ${modelName(g.checker)}: ` + (num(g.score) !== null ? `${g.score} / 10` : "not scored") }));
    const parts = [`${num(g.confirmed) || 0} confirmed`, `${num(g.dropped) || 0} wrong (removed)`];
    if (num(g.unverified)) parts.push(`${g.unverified} not settled`);
    if (num(g.held)) parts.push(`${g.held} held back`);
    if (num(g.unchecked)) parts.push(`${g.unchecked} not checked`);
    if (audit && Array.isArray(g.missed)) parts.push(`${g.missed.length} missed`);
    if (g.failed) kids.push(el("div", { class: "callout bad", role: "alert", text: "The second check did not answer, so every finding of this review is held back and nothing was posted. Run the review again." }));
    kids.push(el("p", { text: parts.join(" · ") + (audit && REASONING_LABEL[g.reasoning] ? `. Reasoning: ${REASONING_LABEL[g.reasoning]}.` : ".") }));
    if (s(g.summary)) kids.push(el("p", { class: "hint", text: s(g.summary) }));
    const missed = Array.isArray(g.missed) ? g.missed.filter(m => m && typeof m === "object" && typeof m.title === "string") : [];
    if (missed.length) kids.push(el("ul", {}, ...missed.map(m => el("li", { text: `${s(m.path)}${m.line ? ":" + Number(m.line) : ""}: ${s(m.title)}` }))));
  }
  if (u) {
    const parts = [`OpenCode ${tok(total("opencode"))}`, `Claude ${tok(total("claude"))}`];
    if (total("meta")) parts.push(`Meta ${tok(total("meta"))}`);
    kids.push(el("p", { class: "hint", text: `Tokens for this review: ${parts.join(" · ")}` }));
  }
  return el("section", { class: "grd", "aria-label": "Second check and usage" }, ...kids);
}
function copyText(text, btn, idle) {
  if (!navigator.clipboard || !navigator.clipboard.writeText) { toast("Clipboard is unavailable in this browser.", "warn"); return; }
  navigator.clipboard.writeText(text).then(() => {
    btn.textContent = "Copied";
    setTimeout(() => { if (btn.isConnected) btn.textContent = idle; }, 1600);
  }).catch(() => toast("Could not copy to clipboard.", "bad"));
}
function suggestionsBox(list) {
  const items = Array.isArray(list) ? list.filter(x => x && typeof x === "object" && typeof x.path === "string") : [];
  if (!items.length) return null;
  const copyAll = items.length > 1 ? el("button", { class: "btn sm", type: "button", text: "Copy all patches", on: { click: e => {
    const patch = items.map(x => `// ${x.path}:${Number(x.start_line)}\n${s(x.replacement)}`).join("\n\n");
    copyText(patch, e.currentTarget, "Copy all patches");
  } } }) : null;
  return el("div", { class: "sugg" },
    el("div", { class: "sugg-head" }, el("h4", { text: `Suggested changes (${items.length})` }), copyAll),
    ...items.map(x => {
      const range = Number(x.end_line) !== Number(x.start_line) ? `${Number(x.start_line)}-${Number(x.end_line)}` : String(Number(x.start_line));
      const old = typeof x.original === "string" ? x.original.split("\n").map(l => el("span", { class: "sm", text: "- " + l })) : [];
      const replacement = s(x.replacement), lines = /[^\n]/.test(replacement) ? replacement.split("\n") : Array(replacement.length).fill("");
      const add = lines.length ? lines.map(l => el("span", { class: "sp", text: "+ " + l })) : [el("span", { class: "sm", text: "(delete these lines)" })];
      const copyBtn = el("button", { class: "btn sm", type: "button", text: "Copy patch", on: { click: e => copyText(replacement, e.currentTarget, "Copy patch") } });
      return el("div", { class: "si" },
        el("div", { class: "si-head" },
          el("p", { class: "sh", text: `${x.path}:${range}${x.anchored ? "" : " (not on a changed line)"}${s(x.note) ? " · " + s(x.note) : ""}` }),
          copyBtn),
        el("pre", {}, ...old, ...add));
    }));
}
function renderMarkdown(text, options) {
  const opts = options || {};
  const root = el("div", { class: opts.className || "md" });
  const original = s(text);
  let raw = original.slice(0, 60000);
  if (opts.transform) raw = s(opts.transform(raw));
  try {
    parseBlocks(raw.replace(/\r\n?/g, "\n").split("\n"), root);
  } catch (e) {
    put(root, el("pre", {}, raw));
  }
  if (original.length > raw.length) root.prepend(el("div", { class: "callout warn" },
    "Preview truncated after 60,000 characters. ",
    el("button", { class: "btn sm", type: "button", text: "Show complete original text", on: {
      click: () => put(root, el("pre", null, el("code", { text: original }))),
    } })));
  return root;
}

