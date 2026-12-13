/* Settings > Presets. The server says what each preset sets on this server and which of those settings it would change (GET /review/api/presets),
   so the preview shows exactly what applying it saves. Applying saves the main and learning settings together (POST /review/api/presets) and every
   setting stays editable on its own tab. Nothing here holds or shows a key: presets are not settings for keys. */
const PS = { data: null, basis: "", loading: false, error: "", open: "", busy: false };
const presetBasis = () => JSON.stringify([S.settings, LP.data && LP.data.settings]);
const onOff = v => (v ? "On" : "Off");
// Each setting a preset can touch: [where it is set, its name there, how its value reads].
const PRESET_FIELDS = {
  default_model: ["Reviewers", "Default model", modelName], default_reviewer: ["Reviewers", "Default reviewer", v => REVIEWER_LABEL[v] || cap(s(v))],
  claude_model: ["Reviewers", "Claude model", modelName], meta_model: ["Reviewers", "Meta model", modelName], opencode_model: ["Reviewers", "OpenCode model", modelName], default_effort: ["Reviewers", "Review depth", effLabel],
  verify: ["Second check", "Second check on every review", onOff], opencode_checker: ["Second check", "Checks OpenCode reviews", modelName],
  check_min_severity: ["Second check", "Findings to check", sevLabel], check_strictness: ["Second check", "When the check cannot confirm", strictLabel], audit_every: ["Second check", "Full audit", auditLabel], claude_cap: ["Second check", "Claude tokens per review", capLabel],
  auto_post: ["Posting to GitHub", "Post reviews to GitHub automatically", onOff], inline_suggestions: ["Posting to GitHub", "Post code suggestions on the changed lines", onOff],
  edit_comment_in_place: ["Posting to GitHub", "Update one comment per reviewer", onOff], comment_style: ["Posting to GitHub", "Where reviews are posted", styleLabel], followup_min_severity: ["Follow-up reviews", "New findings after the first review", sevLabel],
  auto_review: ["Automation", "Review new pull requests automatically", onOff], auto_review_merged: ["Automation", "Review unreviewed merged pull requests automatically", onOff], enforce_draft: ["Automation", "Move pull requests back to draft if marked ready too early", onOff],
  skip_draft_auto_review: ["Automation", "Skip automatic reviews on Draft pull requests", onOff], high_risk_claude: ["Automation", "Escalate high-risk PRs to Claude when OpenCode is default", onOff],
  auto_commit_suggestions: ["Automation", "Auto-commit safe review suggestions to the PR branch", onOff],
  approval: ["Learning, How it learns", "Ask before a learned lesson switches on", onOff], votes: ["Learning, How it learns", "Pull requests needed", n => `${n} pull requests`],
  block: ["Learning, Merge block", "Block merging on open serious findings", onOff], block_severity: ["Learning, Merge block", "Findings that block", v => (v === "high" ? "Only high" : "Medium and high")],
  publish: ["Learning, Learning data", "Commit the learning data to each repository", onOff], local_filter: ["Learning, Local model", "Use the local model in the second check", onOff],
  share_learning: ["Learning, How it learns", "Use what one repository taught in the others", onOff],
  ready_status: ["Ready to merge", "Mark ready pull requests on GitHub", onOff], ready_allows: ["Ready to merge", "Open findings that still allow it", allowsLabel],
};
const presetField = k => PRESET_FIELDS[k] || ["", s(k), s];
const presetValue = (k, v) => (v === undefined || v === null ? "Not set" : s(presetField(k)[2](v)));
async function loadPresets() {
  PS.loading = true; PS.basis = presetBasis();
  try {
    const d = await apiPresets();
    if (!d || !Array.isArray(d.presets)) throw new Error("the server sent no presets");
    PS.data = d; PS.error = "";
  } catch (e) { PS.error = "Could not load the presets: " + plain(e.message) + "."; }
  PS.loading = false;
  paintSettings();
}
// Settings > Repositories: the repositories from REPOS in the server's .env (changed only there) and the ones added here (owner only).
const RP = { text: "", busy: "", error: "" };
const strList = v => (Array.isArray(v) ? v.filter(x => typeof x === "string") : []);
function repoRows(ui) {
  const r = sv("repos");
  if (!r || typeof r !== "object") return [];
  const server = strList(r.server), added = strList(r.added), errors = r.errors && typeof r.errors === "object" ? r.errors : {}, open = r.open && typeof r.open === "object" ? r.open : {};
  const lock = settingsReadOnly() || !!RP.busy, full = Number.isInteger(r.max) && added.length >= r.max;
  const state = name => (typeof errors[name] === "string" ? `Its pull requests could not be loaded: ${plain(errors[name])}. The server's GitHub token may not include it.`
    : Number.isInteger(open[name]) ? `${open[name]} open pull request${open[name] === 1 ? "" : "s"}.` : "");
  const chip = name => (typeof errors[name] === "string" ? el("span", { class: "chip warn", text: "Cannot load" }) : null);
  const out = [setRow("Add a repository", [
    ui.hint("Type owner/name or paste the repository's GitHub link. The server checks that its GitHub token can read the repository's pull requests before adding it."),
    ui.hint("To post reviews there too, the token needs write access to that repository on GitHub (Pull requests, Issues and Commit statuses)."),
    full ? ui.hint(`The most that can be added here is ${r.max}. Remove one first.`) : null,
    RP.error ? el("p", { class: "hint", role: "alert", text: RP.error }) : null,
    typeof r.error === "string" && r.error ? el("p", { class: "hint", role: "alert", text: r.error }) : null], [
    el("div", { class: "strow" },
      el("input", { class: "stin", type: "text", value: RP.text, placeholder: "owner/name", autocomplete: "off", spellcheck: false, "aria-label": "Repository to add", disabled: lock || full, dataset: { fid: "repo-new" },
        on: { input: e => { RP.text = s(e.target.value); }, keydown: e => { if (e.key === "Enter") addRepo(); } } }),
      el("button", { class: "btn primary", type: "button", disabled: lock || full, dataset: { fid: "repo-add" }, text: RP.busy === "add" ? "Checking…" : "Add", on: { click: addRepo } }))])];
  for (const name of added) out.push(setRow(name, [ui.hint(state(name)), ui.hint("Added here.")], [chip(name),
    el("button", { class: "btn", type: "button", disabled: lock, dataset: { fid: "repo-rm-" + name }, "aria-label": "Remove " + name, text: RP.busy === name ? "Removing…" : "Remove", on: { click: () => removeRepo(name) } })]));
  for (const name of server) out.push(setRow(name, [ui.hint(state(name)), ui.hint("Listed in REPOS in the server's .env. Change it there, then restart the server.")],
    [chip(name), el("span", { class: "chip", text: "Server config" })]));
  if (!added.length && !server.length) out.push(ui.hint("No repositories yet. Add one above."));
  return out;
}
async function changeRepos(action, name) {
  if (RP.busy || settingsReadOnly()) return;
  RP.busy = action === "add" ? "add" : name; RP.error = ""; paintSettings();
  try {
    const r = await apiRepos({ action, repo: name });
    S.settings = Object.assign({}, S.settings, { repos: r }); lastSig = "";
    if (action === "add") RP.text = "";
    const a = r.activity || {}, finishing = (Number(a.finishing_reviews) || 0), running = (Number(a.running_commands) || 0), queued = (Number(a.queued_commands) || 0);
    const activity = [finishing ? `${finishing} review(s) already saving will finish` : "", running ? `${running} running command(s) will finish` : "", queued ? `${queued} queued command(s) will be skipped unless already starting` : ""].filter(Boolean).join("; ");
    toast(action === "add" ? `${s(r.changed)} added. Its open pull requests are in the list now.` : `${s(r.changed)} removed. Its earlier reviews are kept.${activity ? " " + activity + "." : ""}`, activity ? "warn" : "ok");
    if (!DEMO) load(true);
  } catch (e) {
    RP.error = (action === "add" ? "Could not add it: " : "Could not remove it: ") + plain(e.message) + ".";
  }
  RP.busy = "";
  paintSettings();
}
function addRepo() {
  const name = RP.text.trim();
  if (!name) { RP.error = "Type a repository as owner/name first."; paintSettings(); return; }
  return changeRepos("add", name);
}
function removeRepo(name) { return changeRepos("remove", name); }

const AT = { list: null, loading: false, busy: "", error: "", name: "", role: "read", days: 90, created: null };
async function loadAgentTokens() {
  if (AT.loading) return;
  AT.loading = true; AT.error = "";
  try {
    const r = await apiAgentTokens({ action: "list" });
    AT.list = Array.isArray(r && r.agents) ? r.agents : [];
  } catch (e) {
    AT.list = [];
    AT.error = "Could not load agent tokens: " + plain(e.message) + ".";
  }
  AT.loading = false;
  paintSettings();
}
async function createAgentToken() {
  if (AT.busy || settingsReadOnly()) return;
  const name = AT.name.trim().toLowerCase();
  if (!/^[a-z0-9][a-z0-9-]{1,38}$/.test(name)) {
    AT.error = "Use 2-39 lowercase letters, numbers, or hyphens (e.g. example-repo-ci-roslyn).";
    paintSettings();
    return;
  }
  const days = Math.max(1, Math.min(365, parseInt(AT.days, 10) || 90));
  AT.busy = "create"; AT.error = ""; AT.created = null; paintSettings();
  try {
    const r = await apiAgentTokens({ action: "create", name, role: AT.role === "owner" ? "owner" : "read", days });
    AT.created = r;
    AT.name = "";
    toast(`Token created for ${s(r.name)}. Copy it now — it is only shown once.`, "ok");
    AT.list = null;
    await loadAgentTokens();
  } catch (e) {
    AT.error = "Could not create token: " + plain(e.message) + ".";
  }
  AT.busy = "";
  paintSettings();
}
async function revokeAgentToken(name) {
  if (AT.busy || settingsReadOnly()) return;
  AT.busy = name; AT.error = ""; paintSettings();
  try {
    await apiAgentTokens({ action: "revoke", name });
    if (AT.created && AT.created.name === name) AT.created = null;
    toast(`Revoked token ${s(name)}.`, "ok");
    AT.list = null;
    await loadAgentTokens();
  } catch (e) {
    AT.error = "Could not revoke token: " + plain(e.message) + ".";
  }
  AT.busy = "";
  paintSettings();
}
function agentTokenRows(ui) {
  if (AT.list === null && !AT.loading) loadAgentTokens();
  const lock = settingsReadOnly() || !!AT.busy;
  const out = [];
  if (AT.created && AT.created.token) {
    const tok = s(AT.created.token);
    out.push(el("div", { class: "callout info", role: "status" },
      el("p", { text: `New token for ${s(AT.created.name)} (${s(AT.created.role)}). Copy it now — it will not be shown again:` }),
      el("div", { class: "strow" },
        el("input", { class: "stin", type: "text", value: tok, readonly: true, spellcheck: false, "aria-label": "New agent token", on: { focus: e => e.target.select() } }),
        el("button", { class: "btn primary", type: "button", text: "Copy Token", on: { click: () => { if (navigator.clipboard) navigator.clipboard.writeText(tok).then(() => toast("Token copied to clipboard.", "ok")).catch(() => {}); } } }),
        el("button", { class: "btn", type: "button", text: "Dismiss", on: { click: () => { AT.created = null; paintSettings(); } } }))));
  }
  out.push(setRow("Create an agent token", [
    ui.hint("Lowercase name (2-39 chars, letters/numbers/hyphens), e.g. example-repo-ci-roslyn. Use role 'read' for CI and member agents (includes CodeGraph compiler-edge uploads and Flow updates), or 'owner' for full admin tools."),
    AT.error ? el("p", { class: "hint", role: "alert", text: AT.error }) : null], [
    el("div", { class: "strow" },
      el("input", { class: "stin", type: "text", value: AT.name, placeholder: "example-repo-ci-roslyn", autocomplete: "off", spellcheck: false, "aria-label": "Token name", disabled: lock, dataset: { fid: "at-name" },
        on: { input: e => { AT.name = s(e.target.value); }, keydown: e => { if (e.key === "Enter") createAgentToken(); } } }),
      el("select", { class: "stsel", "aria-label": "Token role", disabled: lock, dataset: { fid: "at-role" },
        on: { change: e => { AT.role = s(e.target.value); } } },
        el("option", { value: "read", selected: AT.role !== "owner", text: "read (Member / CI)" }),
        el("option", { value: "owner", selected: AT.role === "owner", text: "owner (Full admin)" })),
      el("input", { class: "stin", type: "number", min: "1", max: "365", value: String(AT.days), style: "max-width:90px", "aria-label": "Expiry days", title: "Days until expiry (1-365)", disabled: lock, dataset: { fid: "at-days" },
        on: { input: e => { AT.days = s(e.target.value); } } }),
      el("button", { class: "btn primary", type: "button", disabled: lock, dataset: { fid: "at-create" }, text: AT.busy === "create" ? "Creating…" : "Create Token", on: { click: createAgentToken } }))]));
  if (AT.loading && AT.list === null) {
    out.push(ui.hint("Loading issued tokens…"));
  } else if (Array.isArray(AT.list) && AT.list.length) {
    const fmtDate = ts => (ts ? new Date(ts * 1000).toISOString().slice(0, 10) : "—");
    for (const a of AT.list) {
      const nm = s(a.name), role = s(a.role || "read");
      out.push(setRow(nm, [
        ui.hint(`Issued ${fmtDate(a.created)} by ${s(a.by || "owner")} · Expires ${fmtDate(a.expires)}`)], [
        el("span", { class: "chip " + (role === "owner" ? "warn" : "ok"), text: role }),
        el("button", { class: "btn", type: "button", disabled: lock, dataset: { fid: "at-rev-" + nm }, text: AT.busy === nm ? "Revoking…" : "Revoke", on: { click: () => revokeAgentToken(nm) } })]));
    }
  } else {
    out.push(ui.hint("No agent tokens issued yet."));
  }
  return out;
}

const CA = { data: null, loading: false, busy: "", error: "", name: "", token: "", oauth: null, code: "" };
async function loadClaudeAccounts() {
  if (CA.loading) return;
  CA.loading = true; CA.error = "";
  try {
    CA.data = await apiClaudeAccounts({ action: "list" });
  } catch (e) {
    CA.data = { accounts: [], active: "", disabled: false };
    CA.error = "Could not load Claude accounts: " + plain(e.message) + ".";
  }
  CA.loading = false;
  paintSettings();
}
async function startClaudeOAuth() {
  if (CA.busy || settingsReadOnly()) return;
  CA.busy = "oauth-start"; CA.error = ""; CA.oauth = null; CA.code = ""; paintSettings();
  try {
    CA.oauth = await apiClaudeAccounts({ action: "start_oauth", name: CA.name.trim() });
  } catch (e) {
    CA.error = plain(e.message);
  }
  CA.busy = "";
  paintSettings();
}
async function finishClaudeOAuth() {
  if (CA.busy || settingsReadOnly() || !CA.oauth) return;
  const code = CA.code.trim();
  if (!code) { CA.error = "Paste the sign-in code from Claude first."; paintSettings(); return; }
  CA.busy = "oauth-finish"; CA.error = ""; CA.code = ""; paintSettings();
  try {
    CA.data = await apiClaudeAccounts({ action: "finish_oauth", session_id: CA.oauth.session_id, code, name: CA.name.trim() });
    const activeName = s((CA.data && CA.data.active) || CA.name || "new account");
    CA.oauth = null; CA.name = "";
    toast(`Signed in and activated Claude account: ${activeName}.`, "ok");
    if (!DEMO) load(true);
  } catch (e) {
    CA.error = plain(e.message);
  }
  CA.busy = "";
  paintSettings();
}
async function addClaudeAccount() {
  if (CA.busy || settingsReadOnly()) return;
  const name = CA.name.trim(), token = CA.token.trim();
  if (!name || !token) { CA.error = "Enter an account label and paste a Claude token (sk-ant-...)."; paintSettings(); return; }
  CA.busy = "add"; CA.error = ""; CA.token = ""; paintSettings();
  try {
    CA.data = await apiClaudeAccounts({ action: "add", name, token });
    CA.name = "";
    toast(`Switched Claude to ${s(name)}. Token verified and active now.`, "ok");
    if (!DEMO) load(true);
  } catch (e) {
    CA.error = plain(e.message);
  }
  CA.busy = "";
  paintSettings();
}
async function switchClaudeAccount(name) {
  if (CA.busy || settingsReadOnly()) return;
  CA.busy = "sw:" + name; CA.error = ""; paintSettings();
  try {
    CA.data = await apiClaudeAccounts({ action: "switch", name });
    toast(`Switched active Claude account to ${s(name)}.`, "ok");
    if (!DEMO) load(true);
  } catch (e) {
    CA.error = plain(e.message);
  }
  CA.busy = "";
  paintSettings();
}
async function disableClaudeAccount() {
  if (CA.busy || settingsReadOnly()) return;
  CA.busy = "disable"; CA.error = ""; paintSettings();
  try {
    CA.data = await apiClaudeAccounts({ action: "disable" });
    toast("Claude account paused (saved accounts kept).", "ok");
    if (!DEMO) load(true);
  } catch (e) {
    CA.error = plain(e.message);
  }
  CA.busy = "";
  paintSettings();
}
async function removeClaudeAccount(name) {
  if (CA.busy || settingsReadOnly()) return;
  CA.busy = "rm:" + name; CA.error = ""; paintSettings();
  try {
    CA.data = await apiClaudeAccounts({ action: "remove", name });
    toast(`Removed Claude account ${s(name)}.`, "ok");
    if (!DEMO) load(true);
  } catch (e) {
    CA.error = plain(e.message);
  }
  CA.busy = "";
  paintSettings();
}
function claudeAccountRows(ui) {
  if (CA.data === null && !CA.loading) loadClaudeAccounts();
  const lock = settingsReadOnly() || !!CA.busy;
  const d = CA.data || { accounts: [], active: "", disabled: false };
  const out = [];
  if (CA.oauth && CA.oauth.auth_url) {
    out.push(el("div", { class: "callout info", role: "status" },
      el("p", { text: "1) Open the Claude sign-in page signed into your account, approve it, then 2) paste the code below:" }),
      el("div", { class: "strow" },
        el("a", { class: "btn primary", href: CA.oauth.auth_url, target: "_blank", rel: "noopener noreferrer", text: "Open Claude Sign-In →" }),
        el("input", { class: "stin", type: "password", value: CA.code, placeholder: "Paste code from Claude here…", autocomplete: "new-password", spellcheck: false, "aria-label": "Claude OAuth code", disabled: lock, dataset: { fid: "ca-code" },
          on: { input: e => { CA.code = s(e.target.value); }, keydown: e => { if (e.key === "Enter") finishClaudeOAuth(); } } }),
        el("button", { class: "btn primary", type: "button", disabled: lock, dataset: { fid: "ca-finish" }, text: CA.busy === "oauth-finish" ? "Activating…" : "Finish Sign-In", on: { click: finishClaudeOAuth } }),
        el("button", { class: "btn", type: "button", disabled: lock, text: "Cancel", on: { click: () => { CA.oauth = null; CA.code = ""; paintSettings(); } } }))));
  }
  out.push(setRow("Sign in or switch Claude account", [
    ui.hint("Give the account a label and click 'Generate Sign-in Link' to sign in directly in your browser (or paste an existing sk-ant-oat01-... token). Tokens are verified with Haiku, stored 0600 on disk, and never sent back to the browser."),
    CA.error ? el("p", { class: "hint", role: "alert", text: CA.error }) : null], [
    el("div", { class: "strow" },
      el("input", { class: "stin", type: "text", value: CA.name, placeholder: "Account label (e.g. primary-max, backup-pro)", autocomplete: "off", spellcheck: false, "aria-label": "Claude account label", disabled: lock, dataset: { fid: "ca-name" },
        on: { input: e => { CA.name = s(e.target.value); } } }),
      el("button", { class: "btn primary", type: "button", disabled: lock, dataset: { fid: "ca-oauth" }, text: CA.busy === "oauth-start" ? "Generating…" : "Generate Sign-in Link", on: { click: startClaudeOAuth } }),
      d.active ? el("button", { class: "btn", type: "button", disabled: lock, dataset: { fid: "ca-off" }, text: CA.busy === "disable" ? "Pausing…" : "Pause Claude", on: { click: disableClaudeAccount } }) : null),
    el("div", { class: "strow" },
      el("input", { class: "stin", type: "password", value: CA.token, placeholder: "Or paste existing sk-ant-oat01-... token", autocomplete: "new-password", spellcheck: false, "aria-label": "Claude OAuth token", disabled: lock, dataset: { fid: "ca-tok" },
        on: { input: e => { CA.token = s(e.target.value); }, keydown: e => { if (e.key === "Enter") addClaudeAccount(); } } }),
      el("button", { class: "btn", type: "button", disabled: lock, dataset: { fid: "ca-add" }, text: CA.busy === "add" ? "Testing…" : "Test & Activate Token", on: { click: addClaudeAccount } }))]));
  const accts = Array.isArray(d.accounts) ? d.accounts : [];
  const fmtDate = ts => (ts ? new Date(ts * 1000).toISOString().slice(0, 10) : "—");
  for (const a of accts) {
    const nm = s(a.name);
    out.push(setRow("Claude: " + nm, [
      ui.hint(`Saved ${fmtDate(a.added_at)} by ${s(a.by || "owner")}.`)], [
      a.active ? el("span", { class: "chip ok", text: "Active" }) : el("button", { class: "btn primary", type: "button", disabled: lock, dataset: { fid: "ca-use-" + nm }, text: CA.busy === "sw:" + nm ? "Switching…" : "Use", on: { click: () => switchClaudeAccount(nm) } }),
      el("button", { class: "btn", type: "button", disabled: lock, dataset: { fid: "ca-rm-" + nm }, text: CA.busy === "rm:" + nm ? "Removing…" : "Remove", on: { click: () => removeClaudeAccount(nm) } })]));
  }
  return out;
}

function presetRows(dr, ui) {
  if (!S.settings) return [];
  if (!PS.loading && PS.basis !== presetBasis()) loadPresets();
  const d = PS.data;
  if (!d) return [PS.error ? el("div", { class: "callout warn", text: PS.error }) : ui.hint("Loading presets…")];
  const list = d.presets.filter(p => p && typeof p.id === "string" && Array.isArray(p.changes));
  const now = list.find(p => p.matches);
  const out = [el("div", { class: "callout info", role: "status", text: now ? `The current settings match ${s(now.title)}.` : "The current settings match none of the presets. Applying one replaces them, and any of them can be changed again afterwards." })];
  if (PS.error) out.push(el("div", { class: "callout warn", text: PS.error }));
  for (const p of list) {
    const open = PS.open === p.id && !p.matches, n = p.changes.length;
    out.push(setRow(s(p.title), [ui.hint(s(p.summary)), ui.hint(p.matches ? "Matches the current settings." : `Changes ${n} setting${n === 1 ? "" : "s"}.`)], [p.matches
      ? el("span", { class: "chip ok", text: "Current" })
      : el("button", { class: "btn", type: "button", "aria-expanded": String(open), "aria-controls": "ps-pv-" + p.id, disabled: PS.busy, dataset: { fid: "ps-prev-" + p.id },
        text: open ? "Hide changes" : "Preview changes", on: { click: () => { PS.open = open ? "" : p.id; paintSettings(); } } })]));
    if (open) out.push(presetPreview(p, d));
  }
  return out;
}
function presetPreview(p, d) {
  const cur = d.current || {}, curMain = cur.settings || {}, curLearn = cur.learning || {};
  const after = k => (Object.hasOwn(p.settings || {}, k) ? p.settings[k] : (p.learning || {})[k]);
  const before = k => (Object.hasOwn(p.settings || {}, k) ? curMain[k] : curLearn[k]);
  const n = p.changes.length, dirty = settingsDirty();
  const rows = p.changes.map(k => {
    const [tab, label] = presetField(k);
    return el("tr", {}, el("td", {}, label, tab ? el("span", { class: "pstab", text: tab }) : null), el("td", { text: presetValue(k, before(k)) }), el("td", { class: "psnew", text: presetValue(k, after(k)) }));
  });
  const prov = (S.settings && S.settings.providers) || {}, st = p.settings || {};
  const usesClaude = st.default_reviewer ? st.default_reviewer === "claude" : modelProvider(st.default_model) === "claude";
  const usesOc = st.default_reviewer ? st.default_reviewer === "opencode" : modelProvider(st.default_model) === "opencode";
  const usesMeta = st.default_reviewer ? st.default_reviewer === "meta" : modelProvider(st.default_model) === "meta";
  const warns = [];
  if ((usesClaude || st.verify) && prov.claude && prov.claude.signed_in === false) warns.push("Claude is not signed in on the server, so Claude reviews and the second check will not run until it is (see Providers and keys).");
  if (usesMeta && prov.meta && prov.meta.key_set === false) warns.push("Meta has no key on the server, so Meta reviews will not run until it has one (see Providers and keys).");
  if (usesOc && prov.opencode && prov.opencode.key_set === false) warns.push("OpenCode has no key on the server, so OpenCode reviews will not run until it has one (see Providers and keys).");
  const keep = (Array.isArray(d.keep) ? d.keep : []).filter(x => x && typeof x.key === "string");
  return el("div", { class: "pspv", id: "ps-pv-" + p.id, role: "region", "aria-labelledby": "ps-pvh-" + p.id },
    el("h4", { id: "ps-pvh-" + p.id, text: `Applying ${s(p.title)} changes ${n} setting${n === 1 ? "" : "s"}` }),
    el("table", { class: "pstbl" }, el("thead", {}, el("tr", {}, el("th", { scope: "col", text: "Setting" }), el("th", { scope: "col", text: "Now" }), el("th", { scope: "col", text: "After" }))), el("tbody", {}, ...rows)),
    ...warns.map(t => el("div", { class: "callout warn", text: t })),
    ...(Array.isArray(p.notes) ? p.notes : []).filter(t => typeof t === "string").map(t => el("div", { class: "callout", text: t })),
    keep.length ? el("p", { class: "hint", text: "Every preset leaves these as they are: " + keep.map(x => `${presetField(x.key)[1]}, now ${presetValue(x.key, x.value)} (${s(x.why)})`).join("; ") + ". Keys and reviewer notes are never touched." }) : null,
    dirty ? el("div", { class: "callout warn", text: "You have unsaved changes on another tab. Save or discard them before applying a preset." }) : null,
    el("div", { class: "row" },
      el("button", { class: "btn primary", type: "button", disabled: dirty || PS.busy || ST.saving || settingsReadOnly(), dataset: { fid: "ps-apply-" + p.id }, text: PS.busy ? "Applying…" : `Apply ${s(p.title)}`, on: { click: () => applyPreset(p) } }),
      el("button", { class: "btn", type: "button", disabled: PS.busy, dataset: { fid: "ps-cancel-" + p.id }, text: "Cancel", on: { click: () => { PS.open = ""; paintSettings(); } } })));
}
async function applyPreset(p) {
  if (PS.busy || ST.saving || settingsDirty() || settingsReadOnly()) return;
  PS.busy = true; paintSettings();
  try {
    const r = await apiPresetApply(p.id);
    if (!r || !Array.isArray(r.presets)) throw new Error("the server sent no presets back");
    if (r.settings_view && typeof r.settings_view === "object") {
      S.settings = Object.assign({}, S.settings, r.settings_view); lastSig = "";
      if (validList(S.settings.models)) S.models = S.settings.models;
      if (validList(S.settings.efforts)) S.efforts = S.settings.efforts;
    }
    if (LP.data && r.current && r.current.learning && typeof r.current.learning === "object") LP.data.settings = Object.assign({}, LP.data.settings, r.current.learning);
    PS.data = r; PS.basis = presetBasis(); PS.open = ""; PS.error = "";
    ST.draft = curSettings(); ST.base = curSettings();
    toast(`${s(p.title)} applied. Every setting can still be changed on its own tab.`, "ok");
  } catch (e) { toast("Could not apply the preset: " + plain(e.message) + ".", "bad"); }
  PS.busy = false;
  paintSettings();
  renderAll();
}

function hideSettingsPage() {
  ST.noteRequest = (ST.noteRequest || 0) + 1;
  ST.noteLoading = false;
  ST.root.hidden = true; ST.draft = ST.base = null; ST.sub = "";
  ST.btn.setAttribute("aria-pressed", "false");
  if (route().page === "settings") history.replaceState(null, "", location.pathname + location.search);
}
function closeSettings(refocus) {
  if (ST.root.hidden) return;
  hideSettingsPage();
  showHistory(ST.prevHist);
  if (refocus) ST.btn.focus();
}
// The settings sections this server supports, in order. Learning has a page of its own, so its card and tab lead there.
const settingsSections = () => SETTINGS_SECTIONS.filter(sec => !sec.when || sec.when());
const settingsHref = sec => sec.href || "#settings/" + sec.id;
function openSettings(sub) {
  const first = ST.root.hidden;
  // Settings opens on its first section; its address says which, so a link or a reload lands on the same page.
  const secs = settingsSections().filter(x => !x.href);
  if (!secs.some(x => x.id === sub)) { sub = secs[0].id; history.replaceState(null, "", location.pathname + location.search + "#settings/" + sub); }
  ST.sub = sub;
  if (first) {
    closeEffortMenu(false);
    if (S.drawer) closeDrawer();
    ST.prevHist = H.on;
    if (H.on) closeHist();
    for (const id of ["notices", "stats"]) { const n = document.getElementById(id); if (n) n.hidden = true; }
    document.querySelector(".toolbar:not(#histbar)").hidden = true;
    $("#tablewrap").hidden = H.bar.hidden = H.wrap.hidden = true;
    ST.draft = curSettings(); ST.base = curSettings();
    ST.root.hidden = false;
    ST.btn.setAttribute("aria-pressed", "true");
    const noteRequest = ST.noteRequest = (ST.noteRequest || 0) + 1;
    apiNotes().then(n => {
      if (ST.root.hidden || noteRequest !== ST.noteRequest || !n || typeof n !== "object" || noteDirty() || ST.noteSaving) return;
      ST.notes = { global: s(n.global), max: Number(n.max) || 12000 };
      ST.noteText = noteOf();
      paintSettings();
    }).catch(() => {});
    if (hasSetting("opencode_checker")) {
      ST.grades = null;
      apiGrades().then(g => { ST.gradeCut = !!(g && g.window && g.window.truncated); ST.grades = g && g.models && typeof g.models === "object" ? g.models : false; paintSettings(); }).catch(() => { ST.grades = false; paintSettings(); });
    }
  }
  paintSettings();
  ST.root.scrollTop = 0;
  const h = ST.root.querySelector("h2");
  if (h) h.focus();
}
// After the page loads its state again: if nothing was changed here, show the server's current settings instead of the ones read on opening.
function syncSettingsDraft() {
  if (!ST.draft || !ST.base || ST.saving) return;
  for (const [key, val] of Object.entries(curSettings())) {
    if (!Object.hasOwn(ST.base, key) || ST.draft[key] === ST.base[key] || ST.draft[key] === val) {
      ST.draft[key] = val;
      ST.base[key] = val;
    }
  }
}
const noteOf = () => (ST.notes ? s(ST.notes.global) : "");
async function saveNotes() {
  if (!ST.notes || ST.noteSaving || settingsReadOnly()) return;
  ST.noteRequest = (ST.noteRequest || 0) + 1;
  ST.noteLoading = false;
  ST.noteSaving = true; paintSettings();
  try {
    const r = await apiNotesSave(ST.noteText, noteOf());
    ST.notes.global = s(r && r.saved);
    ST.noteCompare = null;
    toast("Reviewer notes saved. They apply to the next review.", "ok");
  } catch (e) { toast("Could not save notes: " + plain(e.message) + ".", "bad"); }
  ST.noteSaving = false; paintSettings();
}
async function compareNotes() {
  if (ST.noteSaving || ST.noteLoading || settingsReadOnly()) return;
  const request = ST.noteRequest = (ST.noteRequest || 0) + 1;
  ST.noteLoading = true; paintSettings();
  try {
    const current = await apiNotes();
    if (!ST.root.hidden && request === ST.noteRequest) ST.noteCompare = current.global;
  } catch (e) { toast("Could not compare notes: " + plain(e.message) + ". Your draft is unchanged.", "bad"); }
  if (request === ST.noteRequest) { ST.noteLoading = false; paintSettings(); }
}
function paintSettings() {
  if (ST.root.hidden || !ST.draft) return;
  const ae = document.activeElement;
  const fid = ae && ST.root.contains(ae) ? ae.dataset.fid : "";
  const top = ST.root.scrollTop, notesTop = ST.root.querySelector("textarea")?.scrollTop;
  const tabOffset = ST.root.querySelector(".sptabs")?.scrollLeft;
  const dr = ST.draft, avail = !!S.settings, dirty = settingsDirty();
  const conflicts = settingsEdits(ST.base, dr, curSettings()).conflicts;
  const ro = settingsReadOnly();
  const lock = !avail || ST.saving || ro;
  const ui = {
    hint: text => el("p", { class: "hint", text }),
    field: (label, ...kids) => setRow(label, kids.filter(isHint), kids.filter(k => k && !isHint(k))),
    group: (name, prefix, values, labelFn, key, disabled, offFor) => el("div", { class: "seg", role: "radiogroup", "aria-label": name },
      ...values.map(v => el("button", { type: "button", role: "radio", "aria-checked": String(v === dr[key]), disabled: lock || !!disabled || !!(offFor && offFor(v)), dataset: { fid: prefix + v, key, value: String(v) }, text: labelFn(v), on: { click: () => { dr[key] = v; paintSettings(); } } }))),
    select: (name, fid, values, labelFn, key, disabled) => el("select", { class: "stsel", "aria-label": name, disabled: lock || !!disabled, dataset: { fid, key }, on: { change: e => { dr[key] = e.target.value; paintSettings(); } } },
      ...values.map(v => el("option", { value: v, text: labelFn(v), selected: v === dr[key] }))),
    toggle: (fidName, label, desc, key) => setRow(label, [el("p", { id: "st-" + fidName + "-d", class: "hint", text: desc })],
      [el("button", { class: "switch", type: "button", role: "switch", "aria-checked": String(!!dr[key]), "aria-labelledby": "st-" + fidName + "-l", "aria-describedby": "st-" + fidName + "-d", disabled: lock, dataset: { fid: fidName, key }, on: { click: () => { dr[key] = !dr[key]; paintSettings(); } } })], "st-" + fidName + "-l"),
  };
  const sections = settingsSections();
  const sec = sections.find(x => x.id === ST.sub && !x.href) || sections[0];
  const warn = !avail ? el("div", { class: "callout warn", text: "This server did not send its settings, so they cannot be changed here. Refresh the page after the server is updated." })
    : ro ? el("div", { class: "callout info", role: "status", dataset: { fid: "owner-only" }, text: OWNER_ONLY }) : null;
  const page = [
    el("div", { class: "sptop" },
      workspaceHeading("Settings", "stTitle", "Manage reviewers, repositories, and automation. Changes are shared by everyone who uses this dashboard.",
        el("span", { class: "chip", text: ro ? "Read only" : "Shared settings" }),
        el("button", { class: "btn", type: "button", dataset: { fid: "back" }, text: "← Back", on: { click: () => tryCloseSettings() } })),
      tabStrip("Settings sections", sections, sec.id, settingsHref)),
    el("div", { class: "spc", id: "st-sec-" + sec.id, role: "region", "aria-labelledby": "st-h-" + sec.id },
      el("div", { class: "spsh" }, el("h3", { id: "st-h-" + sec.id, text: sec.title }), el("p", { text: sec.intro })),
      warn,
      conflicts.length ? el("div", { class: "callout warn", role: "status" },
        el("p", { text: "Someone changed these settings while you were editing: " + conflicts.map(k => k.replaceAll("_", " ")).join(", ") + "." }),
        el("button", { class: "btn sm", type: "button", text: "Use latest values for conflicts", on: { click: () => {
          const current = curSettings();
          for (const k of conflicts) ST.draft[k] = ST.base[k] = current[k];
          paintSettings();
        } } })) : null,
      ...sec.render(dr, ui).filter(Boolean)),
  ];
  put(ST.root, ...page, ro ? null :
    el("div", { class: "spbar" + (dirty ? " dirty" : "") },
      el("span", { class: "hint", role: "status", text: ST.saving ? "Saving…" : dirty ? "You have unsaved changes." : "All changes saved." }),
      el("button", { class: "btn", type: "button", disabled: !dirty || ST.saving, dataset: { fid: "discard" }, text: "Discard", on: { click: () => { ST.draft = curSettings(); ST.base = curSettings(); paintSettings(); } } }),
      el("button", { class: "btn primary", type: "button", disabled: lock || !dirty || !!conflicts.length, dataset: { fid: "save" }, text: ST.saving ? "Saving…" : "Save settings", on: { click: saveSettings } })));
  ST.root.scrollTop = top;
  keepWorkspaceTabVisible(ST.root, tabOffset);
  if (fid) {
    const t = [...ST.root.querySelectorAll("[data-fid]")].find(x => x.dataset.fid === fid);
    if (t && !t.disabled) {
      t.focus({ preventScroll: true });
      if (Number.isInteger(ae.selectionStart)) t.setSelectionRange(ae.selectionStart, ae.selectionEnd, ae.selectionDirection);
    }
  }
  const notes = ST.root.querySelector("textarea");
  if (notes && notesTop !== undefined) notes.scrollTop = notesTop;
}
// Leave Settings and go back to where you were. Unsaved changes stop it.
function tryCloseSettings() {
  if (settingsDirty()) { toast("You have unsaved settings. Save or discard them first.", "warn"); return false; }
  leavePage();
  return true;
}
function noteField() {
  const max = ST.notes ? ST.notes.max : 12000;
  const saveBtn = el("button", { class: "btn", type: "button", disabled: !ST.notes || ST.noteSaving || settingsReadOnly() || ST.noteText === noteOf(), text: ST.noteSaving ? "Saving…" : "Save notes", on: { click: saveNotes } });
  const count = el("span", { class: "hint", text: `${ST.noteText.length} / ${max}` });
  const draftStatus = el("span", { class: "hint", role: "status", text: noteDirty() ? "Unsaved draft on this tab" : "" });
  const discard = el("button", { class: "btn", type: "button", text: "Discard note draft", disabled: !noteDirty() || ST.noteSaving || settingsReadOnly(),
    on: { click: () => { ST.noteText = noteOf(); paintSettings(); } } });
  const ta = el("textarea", { class: "ta", "aria-label": "Reviewer notes", maxlength: String(max), disabled: !ST.notes || ST.noteSaving || settingsReadOnly(), dataset: { fid: "notes" },
    on: { input: e => {
      ST.noteText = e.target.value; saveBtn.disabled = discard.disabled = !noteDirty();
      count.textContent = `${ST.noteText.length} / ${max}`;
      draftStatus.textContent = noteDirty() ? "Unsaved draft on this tab" : "";
    } } });
  ta.value = ST.noteText;
  const compare = el("button", { class: "btn", type: "button", text: ST.noteLoading ? "Loading saved notes…" : "Compare with saved notes",
    disabled: ST.noteSaving || ST.noteLoading || settingsReadOnly(), on: { click: compareNotes } });
  const comparison = typeof ST.noteCompare === "string" ? el("section", { class: "callout", "aria-label": "Latest saved reviewer notes" },
    el("p", { text: "Latest saved notes are below. Your draft above is unchanged. Compare and merge both versions, then accept this saved version as your baseline before saving." }),
    el("pre", { text: ST.noteCompare }),
    el("button", { class: "btn", type: "button", text: "Use this saved version as baseline", disabled: ST.noteSaving || ST.noteLoading || settingsReadOnly(),
      on: { click: () => { ST.notes = { ...ST.notes, global: ST.noteCompare, max }; ST.noteCompare = null; paintSettings(); } } })) : null;
  return setRow("Notes", [el("p", { class: "hint", text: "What the reviewer should keep in mind in every repository and organization it reviews. To make a note about one repository, name it in the note. Notes save on their own, apart from the settings." })], [
    ta,
    el("div", { class: "row" }, saveBtn, discard, compare, count, draftStatus), comparison]);
}
async function saveSettings() {
  if (!ST.draft || ST.saving) return;
  const { payload, expected, conflicts } = settingsEdits(ST.base, ST.draft, curSettings());
  if (settingsReadOnly() || conflicts.length || !Object.keys(payload).length) return;
  ST.saving = true;
  paintSettings();
  try {
    const r = await apiSettingsSave(payload, expected);
    if (!r.ok) {
      if (r.status === 409 && r.body.settings) {
        S.settings = Object.assign({}, S.settings, r.body.settings); lastSig = "";
        ST.saving = false; syncSettingsDraft(); paintSettings();
        toast("Settings changed on the server. Review the highlighted conflicts before saving.", "warn");
        return;
      }
      throw new Error(s(r.body.error) || "HTTP " + r.status);
    }
    S.settings = Object.assign({}, S.settings, r.body || payload); lastSig = "";
    if (validList(S.settings.models)) S.models = S.settings.models;
    if (validList(S.settings.efforts)) S.efforts = S.settings.efforts;
    toast("Settings saved.", "ok");
    ST.saving = false;
    ST.draft = curSettings(); ST.base = curSettings();
    paintSettings();
    renderAll();
  } catch (e) {
    ST.saving = false;
    toast("Could not save settings: " + plain(e.message) + ". Check the connection and try again.", "bad");
    paintSettings();
  }
}

