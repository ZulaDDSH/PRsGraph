/* Settings: a full page made of sections. Each entry of SETTINGS_SECTIONS is { id, title, intro, when, render }: render(draft, ui) returns the
   section's fields, and when() (optional) hides the section when the server does not support it. A new feature adds its own entry here. */
const SEV3 = ["low", "medium", "high"];
const sv = k => (S.settings && Object.hasOwn(S.settings, k) ? S.settings[k] : undefined);
const hasSetting = k => !!S.settings && Object.hasOwn(S.settings, k);
const listOr = (v, d) => (Array.isArray(v) && v.length ? v : d);
const checkersList = () => listOr(sv("checkers"), ["sonnet", "opus"]).filter(m => typeof m === "string");
const strictList = () => listOr(sv("strictness_options"), ["strict", "lenient"]).filter(m => typeof m === "string");
const strictLabel = v => ({ strict: "Strict", lenient: "Lenient" })[v] || v;
const auditList = () => listOr(sv("audit_every_options"), [0, 5, 10, 20]).filter(n => Number.isInteger(n) && n >= 0);
const capList = () => listOr(sv("claude_caps"), [0, 25000, 50000, 100000, 250000]).filter(n => Number.isInteger(n) && n >= 0);
const pick = (v, list, d) => (list.includes(v) ? v : d);
const curSettings = () => {
  const out = {
    default_effort: defaultEffort(), auto_post: !!sv("auto_post"), verify: sv("verify") !== false, auto_review: !!sv("auto_review"),
    enforce_draft: !!sv("enforce_draft"), inline_suggestions: sv("inline_suggestions") !== false, followup_min_severity: pick(sv("followup_min_severity"), SEV3, "medium"),
  };
  // Only settings this server knows: an older server would refuse the newer keys.
  if (hasSetting("default_reviewer")) {
    const oc = opencodeModels(), mt = metaModels(), cl = claudeModels();
    const cur = sv("default_reviewer");
    out.default_reviewer = cur === "opencode" && oc.length ? "opencode" : cur === "meta" && mt.length ? "meta" : "claude";
    out.opencode_model = pick(sv("opencode_model"), [...oc, ""], oc[0] || "");
    if (hasSetting("meta_model")) out.meta_model = pick(sv("meta_model"), [...mt, ""], mt[0] || "");
    out.claude_model = pick(sv("claude_model"), cl, "sonnet");
  } else out.default_model = defaultModel();
  if (hasSetting("edit_comment_in_place")) out.edit_comment_in_place = sv("edit_comment_in_place") === true;
  if (hasSetting("comment_style")) out.comment_style = pick(sv("comment_style"), COMMENT_STYLES, "board");
  if (hasSetting("opencode_checker")) out.opencode_checker = pick(sv("opencode_checker"), checkersList(), "sonnet");
  if (hasSetting("check_min_severity")) out.check_min_severity = pick(sv("check_min_severity"), SEV3, "medium");
  if (hasSetting("check_strictness")) out.check_strictness = pick(sv("check_strictness"), strictList(), "strict");
  if (hasSetting("audit_every")) out.audit_every = pick(sv("audit_every"), auditList(), 0);
  if (hasSetting("claude_cap")) out.claude_cap = pick(sv("claude_cap"), capList(), 50000);
  if (hasSetting("skip_draft_auto_review")) out.skip_draft_auto_review = sv("skip_draft_auto_review") === true;
  if (hasSetting("auto_review_merged")) out.auto_review_merged = sv("auto_review_merged") === true;
  if (hasSetting("high_risk_claude")) out.high_risk_claude = sv("high_risk_claude") === true;
  if (hasSetting("auto_commit_suggestions")) out.auto_commit_suggestions = sv("auto_commit_suggestions") === true;
  if (hasSetting("ready_status")) out.ready_status = sv("ready_status") !== false;
  if (hasSetting("ready_allows")) out.ready_allows = pick(sv("ready_allows"), READY_ALLOWS, "none");
  return out;
};
const tok = n => (Number.isFinite(Number(n)) ? Math.round(Number(n)).toLocaleString("en-US") : "0");
const kTok = n => (n >= 1000 ? Math.round(n / 1000) + "k" : String(n));
const capLabel = n => (n ? kTok(n) + " tokens" : "No cap");
const auditLabel = n => (n ? `1 in ${n}` : "Off");
const sevLabel = v => ({ high: "Only high", medium: "Medium and high", low: "All" })[v] || v;
// The server says whether this person may change Settings (SETTINGS_OWNERS); it refuses changes from anyone else either way.
const settingsReadOnly = () => !!S.settings && S.settings.can_edit === false;
// Only the dashboard owner sees Settings at all: its button, its pages and the links to it. The server refuses everyone else its settings too.
const canSeeSettings = () => !!S.settings && S.settings.can_edit === true;
// After each load: show or hide the Settings button, open Settings if its address waited for the first load, or leave it if this person may not see it.
function syncSettingsAccess() {
  ST.btn.hidden = !canSeeSettings();
  const flowNavBtn = $("#flowBtn");
  if (flowNavBtn) flowNavBtn.hidden = !canSeeSettings();
  UP.btn.hidden = !canSeeSettings();
  if (UP.btn.hidden) toggleUsage(false);
  if (route().page !== "settings") return;
  if (canSeeSettings()) { if (ST.root.hidden) applyRoute(); return; }
  ST.draft = null;
  history.replaceState(null, "", location.pathname + location.search);
  applyRoute();
}
const OWNER_ONLY = "Only the dashboard owner can change settings. You can look at them here.";
function settingsEdits(base, draft, current) {
  const payload = {}, expected = {}, conflicts = [];
  for (const key of Object.keys(base || {})) {
    if (!draft || !Object.hasOwn(current, key) || draft[key] === base[key] || draft[key] === current[key]) continue;
    if (current[key] !== base[key]) conflicts.push(key);
    else { payload[key] = draft[key]; expected[key] = base[key]; }
  }
  return { payload, expected, conflicts };
}
const settingsDirty = () => !!ST.draft && Object.keys(ST.base || {}).some(k => ST.draft[k] !== ST.base[k]);
const noteDirty = () => !!ST.notes && ST.noteText !== noteOf();

const REVIEWER_LABEL = { opencode: "OpenCode", meta: "Meta", claude: "Claude" };
const claudeModels = () => listOr(sv("claude_models"), ["sonnet", "opus", "haiku"]).filter(m => typeof m === "string");
const metaModels = () => (Array.isArray(sv("meta_models")) ? sv("meta_models") : ["ember_1_1"]).filter(m => typeof m === "string");
const opencodeModels = () => (Array.isArray(sv("opencode_models")) ? sv("opencode_models") : S.models.filter(m => s(m).startsWith("oc_"))).filter(m => typeof m === "string");
const opencodeId = m => { const p = sv("providers"), ids = p && p.opencode && p.opencode.models; return ids && typeof ids[m] === "string" ? ids[m] : modelName(m); };
const metaId = m => { const p = sv("providers"), ids = p && p.meta && p.meta.models; return ids && typeof ids[m] === "string" ? ids[m] : MODEL_ID[m] || modelName(m); };
const modelHint = m => (modelProvider(m) === "meta" ? `${modelName(m)} (${metaId(m)}): ${MODEL_NOTE[m] || "runs directly through the server's Meta API key"}.`
  : MODEL_ID[m] ? `${modelName(m)} (${MODEL_ID[m]}): ${MODEL_NOTE[m] || ""}.`
  : `${modelName(m)}: runs through the server's OpenCode API key as ${opencodeId(m)}.`);
const effortRow = ui => ui.field("Review depth", ui.group("Review depth", "e-", S.efforts, effLabel, "default_effort"), ...S.efforts.map(e => ui.hint(`${effLabel(e)}: ${EFFORT_NOTE[e] || ""}`)));
const SETTINGS_SECTIONS = [
  { id: "presets", title: "Presets", intro: "Start from a preset, then fine-tune any setting on its own tab. Applying one saves it at once for everyone who uses this dashboard. Presets never touch keys or reviewer notes.",
    render: (dr, ui) => presetRows(dr, ui) },
  { id: "providers", title: "Providers and keys", intro: "Where reviews run. Keys live in the server's secrets folder and are never sent to this page.",
    render: (dr, ui) => {
      const p = sv("providers") && typeof sv("providers") === "object" ? sv("providers") : null;
      if (!p) return [el("p", { class: "hint", text: "This server does not report its providers yet." })];
      const gh = p.github || {}, cl = p.claude || {}, mt = p.meta || {}, oc = p.opencode || {};
      const mtModels = mt.models && typeof mt.models === "object" ? Object.values(mt.models).filter(v => typeof v === "string") : [];
      const ocModels = oc.models && typeof oc.models === "object" ? Object.values(oc.models).filter(v => typeof v === "string") : [];
      const row = (name, ok, okText, badText, detail) => setRow(name, [detail ? el("p", { class: "hint", text: detail }) : null], [el("span", { class: "chip " + (ok ? "ok" : "warn"), text: ok ? okText : badText })]);
      return [
        row("GitHub", !!gh.token_set, "Token set", "No token", gh.token_set ? "Used to read pull requests and post reviews." : "Put a GitHub token in secrets/github-token on the server, then restart it."),
        row("Claude", !!cl.signed_in, "Signed in", "Not signed in", cl.signed_in ? "Sonnet 5.5, Opus 5.5 and Haiku 5.5 review with the server's active Claude account." : "Add or activate a Claude account below to enable Claude reviews."),
        ...claudeAccountRows(ui),
        row("Meta", !!mt.key_set, "Key set", "No key", mt.key_set
          ? `Endpoint ${s(mt.endpoint) || "api.meta.ai"}. ` + (mtModels.length ? `Models: ${mtModels.join(", ")}.` : "")
          : "Put your Meta API key in secrets/meta-api-key on the server (or META_API_KEY in .env), then restart the server."),
        row("OpenCode", !!oc.key_set, "Key set", "No key", oc.key_set
          ? `Endpoint ${s(oc.endpoint) || "default"}. ` + (ocModels.length ? `Models: ${ocModels.join(", ")}.` : "No models listed yet: add their ids to OPENCODE_MODELS in .env.")
          : "Put the OpenCode API key in secrets/opencode-api-key on the server and list the model ids in OPENCODE_MODELS in the server's .env, then restart the server."),
      ];
    } },
  { id: "tokens", title: "Agent tokens", intro: "Issue per-agent or CI Bearer tokens for /review/mcp without sharing a GitHub login. Tokens are shown once and stored only as SHA-256 hashes.",
    render: (dr, ui) => agentTokenRows(ui) },
  { id: "repos", title: "Repositories", intro: "Which repositories the dashboard lists and reviews. A repository added here shows up at once for everyone who uses this dashboard, with no restart.",
    when: () => hasSetting("repos"), render: (dr, ui) => repoRows(ui) },
  { id: "reviewers", title: "Reviewers", intro: "Which reviewer runs when you press Review, start a batch or a pull request is reviewed automatically, and the model each reviewer uses.",
    render: (dr, ui) => {
      if (!hasSetting("default_reviewer")) return [  // an older server: one list of every model
        ui.field("Default model", ui.group("Default model", "m-", S.models, modelName, "default_model"), ...S.models.map(m => ui.hint(modelHint(m)))),
        effortRow(ui)];
      const oc = opencodeModels(), mt = metaModels(), off = !oc.length, mtOff = !mt.length;
      return [
        ui.field("Reviewer", ui.group("Reviewer", "rv-", ["opencode", "meta", "claude"], v => REVIEWER_LABEL[v], "default_reviewer", false, v => (v === "opencode" && off) || (v === "meta" && mtOff)),
          ui.hint(off ? "Pick Meta to run reviews directly with your Meta API key (Ember 1.1), or Claude to use the server's Claude account. OpenCode enables once OPENCODE_MODELS is listed."
            : "OpenCode reviews first (with Claude re-checking on the Second check tab). Pick Meta to run reviews directly with your Meta API key (Ember 1.1), or Claude to have Claude write reviews itself."),
          ui.hint("You can still pick any model for one pull request from the model menu on its row.")),
        ui.field("OpenCode model", ui.select("OpenCode model", "ocm", off ? [""] : sv("opencode_model") === "" ? ["", ...oc] : oc, v => (v ? opencodeId(v) : off ? "No OpenCode models listed" : "Choose a model"), "opencode_model", off),
          ui.hint(off ? "The server lists no OpenCode models. Add their ids, comma separated, to OPENCODE_MODELS in the server's .env (for example OPENCODE_MODELS=kimi-k3,glm-5), then rebuild with docker compose up -d --build."
            : `The model the OpenCode reviewer uses, from the ${oc.length} listed in OPENCODE_MODELS in the server's .env. Runs through the OpenCode API key on the server.`)),
        ...(hasSetting("meta_model") ? [ui.field("Meta model", ui.group("Meta model", "mm-", mt, modelName, "meta_model", mtOff),
          ui.hint("The model Meta reviews use when Meta is the reviewer. Runs directly through the server's Meta API key (secrets/meta-api-key) without using Claude."),
          ...mt.map(m => ui.hint(modelHint(m))))] : []),
        ui.field("Claude model", ui.group("Claude model", "cm-", claudeModels(), modelName, "claude_model"),
          ui.hint("The model Claude reviews use when Claude is the reviewer. The Claude model that checks OpenCode reviews is set on the Second check tab."),
          ...claudeModels().map(m => ui.hint(modelHint(m)))),
        effortRow(ui)];
    } },
  { id: "check", title: "Second check", intro: "A second pass that re-opens the code behind each finding, so wrong findings are dropped before anyone reads them.",
    render: (dr, ui) => {
      const graded = hasSetting("opencode_checker");
      const out = [ui.toggle("verify", "Second check on every review", graded
        ? "Claude reviews are re-checked by the same model. OpenCode and Meta (Ember 1.1) reviews are checked by the Claude model below, which also grades how well the reviewer performed."
        : "A skeptical second pass re-opens the code behind each finding. Findings the code contradicts are dropped, and ones it cannot settle are marked unverified. Takes longer and uses more of the server's Claude plan.", "verify")];
      if (!graded) return out;
      const off = !dr.verify;
      out.push(
        ui.field("Checks OpenCode reviews", ui.group("Checks OpenCode reviews", "ck-", checkersList(), modelName, "opencode_checker", off),
          ui.hint("Sonnet 5.5 is plenty for checking findings. Opus 5.5 is stricter and uses more of the server's plan per check.")),
        ...(hasSetting("check_strictness") ? [ui.field("When the check cannot confirm", ui.group("When the check cannot confirm", "st-", strictList(), strictLabel, "check_strictness", off),
          ui.hint("Strict: an OpenCode finding is posted only when the second check confirmed it in the code. Findings it could not confirm, could not check, or that the reviewer retracted on re-reading its own code are held back: they stay on the dashboard with the reason and never go on the pull request. Strict checks every finding in one call, whatever the setting below says. Lenient posts findings the check could not settle, as before."))] : []),
        ui.field("Findings to check", ui.group("Findings to check", "cs-", ["high", "medium", "low"], sevLabel, "check_min_severity", off),
          ui.hint("The check reads only each finding's lines and the matching part of the diff, all findings in one call. Findings below this level are left as the reviewer wrote them.")),
        ui.field("Full audit", ui.group("Full audit", "au-", auditList(), auditLabel, "audit_every", off),
          ui.hint("Now and then, the checker re-reads the whole change with the review to look for problems the OpenCode model missed. This costs about as much as a Claude review, so it runs only on a sample of commits.")),
        ui.field("Claude tokens per review", ui.group("Claude tokens per review", "cap-", capList(), capLabel, "claude_cap", off),
          ui.hint("The most Claude tokens the check and audit may use on one OpenCode review. Findings that do not fit are left unchecked, and an audit is skipped once the cap is reached. Claude's own reviews are not limited by this.")),
        el("div", { class: "callout info", text: usageEstimate(dr) }));
      return out;
    } },
  { id: "quality", title: "Reviewer quality", intro: "How well each OpenCode model reviews, graded by the second check. Scores update after each checked review.",
    when: () => hasSetting("opencode_checker"), render: () => qualityRows() },
  { id: "posting", title: "Posting to GitHub", intro: "What goes on the pull request when a review finishes.",
    render: (dr, ui) => [
      ui.toggle("auto", "Post reviews to GitHub automatically", "When on, each finished review is posted as a comment on its pull request by the server, from the GitHub account its token belongs to. A review of a newer commit is posted as a new follow-up comment that links to the earlier review, and earlier reviews are never changed.", "auto_post"),
      ui.toggle("suggest", "Post code suggestions on the changed lines", "When on, fixes the reviewer can write as code are posted as suggested changes on the lines they fix, shown in red and green with a Commit suggestion button. Fixes for lines the pull request did not change, and all of them when this is off, are shown as red and green diff blocks in the review comment instead.", "inline_suggestions"),
      ...(hasSetting("comment_style") ? [ui.field("Where reviews are posted", ui.group("Where reviews are posted", "cs-", COMMENT_STYLES, styleLabel, "comment_style"),
        ui.hint("One summary comment: a single comment on the pull request, for every reviewer, is edited in place. It lists the open findings once, the latest review of each reviewer and, collapsed, the earlier reviews, so nothing is lost. Earlier review comments and the draft gate's notice are folded into it and removed, so the pull request keeps one comment. A comment per review: every review is a new comment, as before."))] : []),
      ...(hasSetting("edit_comment_in_place") ? [ui.toggle("inplace", "Update one comment per reviewer instead of adding follow-ups", "Only used with a comment per review. Off by default. When on, each new review replaces the text of that reviewer's newest comment, so earlier reviews are no longer visible on the pull request. Leave this off to keep every review as it was posted.", "edit_comment_in_place")] : []),
    ] },
  { id: "followup", title: "Follow-up reviews", intro: "When a pull request gets new commits, each reviewer re-checks what it raised before (fixed, partly fixed or still there) and only looks for new problems in the code that changed.",
    render: (dr, ui) => [ui.field("New findings after the first review", ui.group("New findings after the first review", "fs-", ["high", "medium", "low"], sevLabel, "followup_min_severity"),
      ui.hint("Which new problems a follow-up review still reports."))] },
  { id: "automation", title: "Automation", intro: "Work the server does on its own, every few minutes.",
    render: (dr, ui) => [
      ui.toggle("autorev", "Review pull requests automatically", "When on, open pull requests needing a review get one with the default model and depth about every 5 minutes (at most 3 per cycle). Drafts move to ready for review when the current review is complete, findings are clear, CI passes and readiness checks pass.", "auto_review"),
      ...(hasSetting("auto_review_merged") ? [ui.toggle("automerged", "Review unreviewed merged pull requests automatically", "When on, pull requests merged without a review after this toggle is enabled are queued for a post-merge review (at most 3 per sweep) so real bugs can be caught and fixed after the fact.", "auto_review_merged")] : []),
      ...(hasSetting("skip_draft_auto_review") ? [ui.toggle("skipdraft", "Skip automatic reviews on Draft pull requests", "Saves ~50-60% of tokens by waiting until a pull request is marked Ready for review (you can still click Review manually on any draft).", "skip_draft_auto_review")] : []),
      ...(hasSetting("high_risk_claude") ? [ui.toggle("riskclaude", "Escalate high-risk PRs to Claude when OpenCode is default", "When OpenCode is the default reviewer, automatically routes large (800+ lines) or security/auth/CI pull requests directly to Claude Sonnet.", "high_risk_claude")] : []),
      ...(hasSetting("auto_commit_suggestions") ? [ui.toggle("autocommit", "Auto-commit review suggestions to the PR branch", "When on, anchored code-fix suggestions from a finished review are automatically applied in one batched commit on same-org PR branches (0 extra AI tokens; never force-pushes or touches forks). Leave off to review and edit suggestions first in the Apply Fixes subtab.", "auto_commit_suggestions")] : []),
      ui.toggle("enforce", "Move pull requests back to draft if they are marked ready too early", "When on, a pull request that is newly marked ready for review while CI is failing, tasks in its description are unticked, it has merge conflicts, an empty description or WIP in the title or branch is moved back to draft, with a comment saying why. A draft is marked ready for review once its CI passes and its review has nothing left to fix, low findings included, unless someone made it a draft again. Checked every few minutes, once per commit, never for bots, and pull requests that were already ready when you switch this on are left alone. The same checks are also posted to GitHub as a pr-review/ready status on every pull request, which branch protection can require. Without the toggle, the Not ready badge and that status still show.", "enforce_draft"),
    ] },
  { id: "ready", title: "Ready to merge", intro: "When the review of a pull request's latest commit finds nothing wrong, the server marks it ready to merge. It never merges anything itself.",
    when: () => hasSetting("ready_status"), render: (dr, ui) => [
      ui.toggle("readystatus", "Mark ready pull requests on GitHub", "When on, the server sets the commit status pr-review/ready-to-merge to success when the latest commit is ready, failure when it is not ready, and pending while a review is running. Branch protection can require this status. The Ready to merge page lists these pull requests either way. Switching this off turns every status it posted to success, so a required check never stays stuck.", "ready_status"),
      ...(hasSetting("ready_allows") ? [ui.field("Open findings that still allow it", ui.group("Open findings that still allow it", "ra-", READY_ALLOWS, allowsLabel, "ready_allows"),
        ui.hint("Low and documentation findings never stop a pull request being marked ready, so None and Low behave the same; Low and medium also lets medium findings stay open. A security finding stops it unless a confirmed reply disproved it. Fixed or dismissed findings never do."),
        ui.hint("Ready also needs every review of the latest commit to have finished and covered the whole change."))] : []),
    ] },
  { id: "learning", title: "Learning", intro: "Lessons learned from what happens to findings, the merge block for serious findings, the learning data folder and the optional local model have their own page.",
    href: "#learning", when: () => !!LP.root, render: () => [] },
  { id: "notes", title: "Reviewer notes", intro: "Facts the reviewer should know about the team's code, or mistakes it made before. Every review in every repository reads these. Keep them short and true.",
    render: () => [noteField()] },
];

