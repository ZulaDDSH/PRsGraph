// Dashboard state that must survive a delayed response or a second action: the Ask button, posted markers, finding forms, feedback confirmation and the Usage menu.
// Called by page_render.js with its stand-in browser, so every check goes through the page's own handlers and its own request functions.
"use strict";
module.exports = async function run({ sandbox, doc, S, byKey, keyOf, failures, tick, settle, text, GT, api }) {
  const reply = (status, body) => ({ ok: status < 400, status, json: async () => body });
  api.setDemo(false);
  const configured = { claude: S.configured.claude, opencode: S.configured.opencode, github: S.configured.github };
  S.configured.github = true; S.configured.claude = true;
  const fake = (n, reviews = []) => ({ repo: GT, number: 9100 + n, sha: "s" + n, reviews });
  const buttonOf = (root, label) => root.querySelectorAll("button").find(b => text(b) === label);
  {
    sandbox.fetch = async () => reply(200, { state: "done", text: "x" });
    const pr = fake(0);
    S.drawer = { key: keyOf(pr), model: S.models[0] };
    const box = api.toolsBox(pr);
    doc.body.append(box);
    buttonOf(box, "Ask a question").click();
    S.configured.claude = false; S.configured.opencode = false;
    const question = box.querySelector("textarea");
    question.value = "Does this work?";
    question.dispatchEvent({ type: "input", target: question });
    if (!buttonOf(box, "Ask").disabled) failures.push("Ask: typing a question enabled the button while no reviewer is available");
    S.configured.claude = true;
    question.dispatchEvent({ type: "input", target: question });
    if (buttonOf(box, "Ask").disabled) failures.push("Ask: the button stays off with a question and a reviewer available");
    box.remove(); S.drawer = null;
  }
  {
    const url = name => `https://github.com/${GT}/pull/9101#issuecomment-${name}`;
    const pr = fake(1, ["sonnet", "opus", "oc_kimi_k3"].map(model => ({ model, state: "done", finished: 1, posted: model === "oc_kimi_k3" ? null : { url: url(model), at: 5 } })));
    pr.review = { model: "sonnet", state: "done", posted: { url: url("sonnet"), at: 5 } };
    byKey.set(keyOf(pr), pr);
    sandbox.fetch = async (path, opt) => (opt && opt.method === "POST" && path.endsWith("/review/api/post") ? reply(200, { url: url("new") }) : reply(502, { error: "no state in this check" }));
    await api.postReview(pr, "oc_kimi_k3"); await settle();
    const posted = model => (pr.reviews.find(r => r.model === model) || {}).posted;
    if (!posted("oc_kimi_k3") || posted("oc_kimi_k3").url !== url("new")) failures.push("Posting: the posted review has no posted marker");
    if (!posted("sonnet") || posted("sonnet").url !== url("sonnet") || !posted("opus") || posted("opus").url !== url("opus"))
      failures.push("Posting one review cleared the posted markers of the other reviewers' existing comments");
    if (!pr.review.posted || pr.review.posted.url !== url("sonnet")) failures.push("Posting another reviewer's review cleared the posted marker of the summary review");
    byKey.delete(keyOf(pr));
  }
  {
    const item = (id, status) => ({ id, path: id + ".py", line: 3, severity: "low", kind: "other", title: "Missing null check " + id, status, history: [] });
    const gates = [];
    sandbox.fetch = async (path, opt) => {
      const body = JSON.parse(opt.body);
      const done = () => reply(200, { findings: ["F1", "F2", "F3"].map(id => item(id, id === body.id ? "dismissed" : "open")), also: 0, failed: 0 });
      return body.id === "F3" ? new Promise(release => gates.push(() => release(done()))) : done();
    };
    const box = api.findingsBox({ repo: GT, number: 9102 }, "sonnet", [item("F1", "open"), item("F2", "open"), item("F3", "open")], null, true);
    doc.body.append(box);
    const row = id => box.querySelectorAll("li").find(li => text(li).includes(id));
    buttonOf(row("F3"), "Dismiss").click();
    buttonOf(box.querySelector(".fr"), "Dismiss").click();
    buttonOf(row("F1"), "Dismiss").click();
    if (!buttonOf(row("F3"), "Dismiss").disabled) failures.push("Findings box: an in-flight finding can be submitted again after switching forms");
    let reason = box.querySelector(".fr input.inp");
    reason.value = "internal tool"; reason.dispatchEvent({ type: "input", target: reason });
    const same = box.querySelectorAll("input").find(i => i.type === "checkbox");
    same.checked = true; same.dispatchEvent({ type: "change", target: same });
    buttonOf(row("F2"), "Dismiss").click();
    buttonOf(row("F1"), "Dismiss").click();
    reason = row("F1").querySelector(".fr input.inp");
    if (!reason || reason.value !== "internal tool" || !row("F1").querySelectorAll("input").find(i => i.type === "checkbox").checked)
      failures.push("Findings box: switching findings lost the reason or bulk choice");
    if (reason) reason.focus();
    gates.forEach(release => release());
    for (let i = 0; i < 10; i++) await tick();
    const mine = row("F1").querySelector(".fr input.inp");
    if (!/Dismissed/.test(text(row("F3")))) failures.push("Findings box: the first response was not shown");
    if (!mine) failures.push("Findings box: a response for one finding closed the form the user opened for another");
    else if (mine.value !== "internal tool" || !row("F1").querySelectorAll("input").find(i => i.type === "checkbox").checked) failures.push("Findings box: the typed reason or tick was lost when another response arrived");
    else if (doc.activeElement !== mine) failures.push("Findings box: the reason field lost focus when another response arrived");
    reason = box.querySelector(".fr input.inp");
    if (reason) { reason.value = "still here"; reason.dispatchEvent({ type: "input", target: reason }); buttonOf(box.querySelector(".fr"), "Cancel").click(); }
    if (box.querySelector(".fr")) failures.push("Findings box: Cancel did not close the form");
    box.remove();
  }
  {
    let releasePreview;
    sandbox.fetch = async () => new Promise(resolve => { releasePreview = () => resolve(reply(200, { candidates: [{ id: "F2", model: "sonnet", path: "b.py" }] })); });
    const item = id => ({ id, path: id + ".py", line: 3, severity: "low", title: id, status: "open", history: [] });
    const box = api.findingsBox({ repo: GT, number: 9103 }, "sonnet", [item("F1"), item("F2")], null, true);
    doc.body.append(box);
    buttonOf(box.querySelectorAll("li")[0], "Dismiss").click();
    const checkbox = box.querySelectorAll("input").find(i => i.type === "checkbox");
    checkbox.checked = true; checkbox.dispatchEvent({ type: "change", target: checkbox });
    buttonOf(box.querySelector(".fr"), "Dismiss").click();
    buttonOf(box.querySelector(".fr"), "Cancel").click();
    releasePreview(); await settle();
    if (box.querySelector(".fr")) failures.push("Findings box: a late preview reopened a cancelled form");
    box.remove();
  }
  {
    const sent = [];
    let release = null;
    sandbox.fetch = async (path, opt) => {
      sent.push(JSON.parse(opt.body));
      return new Promise(done => { release = () => done(reply(200, { saved: true })); });
    };
    const box = api.feedbackBox(fake(3), "sonnet", {});
    doc.body.append(box);
    const area = () => box.querySelector("textarea"), tick_ = () => box.querySelector("input");
    buttonOf(box, "Good").click();
    area().value = "A note"; area().dispatchEvent({ type: "input", target: area() });
    buttonOf(box, "Send feedback").click();
    if (!area().disabled || !tick_().disabled || !buttonOf(box, "Good").disabled) failures.push("Feedback: the note, lesson box and rating stay editable while the request is pending");
    tick_().checked = true; tick_().dispatchEvent({ type: "change", target: tick_() });
    release(); await settle();
    if (sent.length !== 1 || sent[0].teach !== false || sent[0].note !== "A note") failures.push("Feedback: unexpected request " + JSON.stringify(sent));
    if (/lesson/.test(text(box)) || !/Recorded for the team/.test(text(box))) failures.push("Feedback: a lesson box ticked during a feedback-only request is confirmed as a lesson: " + text(box));
    box.remove();
    sent.length = 0;
    const taught = api.feedbackBox(fake(4), "sonnet", {});
    doc.body.append(taught);
    buttonOf(taught, "Good").click();
    const ta = taught.querySelector("textarea"); ta.value = "A fact"; ta.dispatchEvent({ type: "input", target: ta });
    const chk = taught.querySelector("input"); chk.checked = true; chk.dispatchEvent({ type: "change", target: chk });
    buttonOf(taught, "Send feedback").click();
    release(); await settle();
    if (sent.length !== 1 || sent[0].teach !== true || !/The note is now a lesson/.test(text(taught))) failures.push("Feedback: a taught note is not confirmed as a lesson: " + text(taught));
    taught.remove();
    sent.length = 0;
    const empty = api.feedbackBox(fake(5), "sonnet", {});
    doc.body.append(empty);
    buttonOf(empty, "Good").click();
    const blank = empty.querySelector("textarea"), choice = empty.querySelector("input");
    blank.value = "   "; blank.dispatchEvent({ type: "input", target: blank });
    choice.checked = true; choice.dispatchEvent({ type: "change", target: choice });
    buttonOf(empty, "Send feedback").click();
    const pendingNote = empty.querySelector("textarea");
    if (!pendingNote.disabled) failures.push("Feedback: an empty submitted note remains editable while saving");
    pendingNote.value = "Added while saving"; pendingNote.dispatchEvent({ type: "input", target: pendingNote });
    release(); await settle();
    if (sent.length !== 1 || sent[0].note !== "" || sent[0].teach !== false || /lesson/.test(text(empty))) failures.push("Feedback: whitespace-only feedback was confirmed as a lesson");
    empty.remove();
  }
  {
    const usagePop = doc.getElementById("usagePop"), usageBtn = doc.getElementById("usageBtn");
    const calls = [];
    const now = Math.floor(Date.now() / 1000);
    const win = (id, label, seen) => ({ id, label, used_percent: 40, resets_at: now + 5000, seen_at: seen });
    sandbox.fetch = async path => {
      if (path.startsWith("/review/api/usage")) calls.push(path);
      return reply(200, { cache_seconds: 300, providers: [{ name: "Claude", configured: true, ok: true, source: "runs", seen_at: now - 30, windows: [win("five_hour", "5-hour window", now - 30), win("seven_day", "This week, all models", now - 7200)] }] });
    };
    if (!usagePop.hidden) usageBtn.click();
    usageBtn.click(); await settle();
    const hints = () => usagePop.querySelectorAll(".um .hint").map(text);
    if (calls.length !== 1) failures.push("Usage: opening the menu did not read the usage: " + JSON.stringify(calls));
    if (hints().length !== 2 || !/Reported just now/.test(hints()[0]) || !/Reported 2 h ago/.test(hints()[1])) failures.push("Usage: each bar does not say when its own reading was taken: " + JSON.stringify(hints()));
    usageBtn.click(); await settle();
    usageBtn.click(); await settle();
    if (calls.length !== 2 || calls.some(c => c.includes("refresh"))) failures.push("Usage: reopening the menu did not ask the server for a current reading: " + JSON.stringify(calls));
    usageBtn.click();
  }
  S.configured.claude = configured.claude; S.configured.opencode = configured.opencode; S.configured.github = configured.github;
  api.setDemo(true);
};
