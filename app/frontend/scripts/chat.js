const CH = {
  root: $("#chat"), btn: $("#chatBtn"), docsBtn: $("#docsBtn"), channel: "general", view: "chat",
  messages: [], channels: [], agents: [], profiles: {}, tasks: [], pinned: {}, banner: {}, reactions: {}, docs: [],
  integrations: { linear_issues: [], linear_error: "", github_issues: [], github_error: "", github_prs: [], loadedAt: 0 },
  memory: { entries: [], categories: ["architecture", "decisions", "runbook", "specs", "context", "general"], projects: [], tags: [], loadedAt: 0, sig: "", selectedId: 0, drawerOpen: false, filterCat: "all", filterProj: "", query: "", editing: null, mode: "galaxy", musicOn: false },
  directorDm: { messages: [], lastId: 0, loadedAt: 0, sending: false },
  directorRules: { rules: [], briefing: "", loadedAt: 0, saving: false, editingId: 0, filterCat: "all" },
  directorDeputy: { data: null, loadedAt: 0, saving: false, testing: false, testResult: null },
  shiftReport: { data: null, loadedAt: 0 },
  banned: {}, lockdown: false,
  pending: [], director: false, owner: false, hasMore: false, lastId: 0, replyTo: null, timer: 0, sending: false, uploading: false, seq: 0,
  showHelp: false, showProfile: false, showEmoji: false, showPins: false, showArchived: false, reactOpen: 0, taskFilter: "active",
  officeTab: "overview", officeTaskFilter: "active",
  taskBoard: { mode: "board", q: "", owner: "", prio: "", selectedId: 0, editing: false, editingCommentId: 0 },
  query: "", docFilter: "all", docQuery: "", docMode: "list", docSelected: null, docCache: {}, docDrafts: {}, docTab: "split", docSaving: false, intFilter: "all", intQuery: "", me: "", prevHist: false, lastSig: "",
  showOldMsgs: false,
  typing: [],
};
const CHAT_ICONS = ["🚀", "✅", "👀", "🔥", "🔧", "🐛", "⚠️", "❌", "🎉", "👍", "❤️", "🤖", "🧭", "⚙️", "📋", "💡"];
const EMOJI_SHORTCODES = {
  ":rocket:": "🚀", ":white_check_mark:": "✅", ":check:": "✅", ":eyes:": "👀", ":fire:": "🔥",
  ":wrench:": "🔧", ":bug:": "🐛", ":warning:": "⚠️", ":x:": "❌", ":tada:": "🎉",
  ":thumbsup:": "👍", ":+1:": "👍", ":heart:": "❤️", ":robot:": "🤖", ":compass:": "🧭",
  ":gear:": "⚙️", ":clipboard:": "📋", ":bulb:": "💡", ":sparkles:": "✨", ":100:": "💯",
  ":zap:": "⚡", ":lock:": "🔒", ":pushpin:": "📌",
};
const TASK_LABELS = { todo: "To do", in_progress: "In progress", blocked: "Blocked", done: "Done" };
const memoryCategory = name => name === "all" || name === "pinned" || CH.memory.categories.includes(name);
const PRIO_LABELS = { normal: "Normal", high: "High", urgent: "Urgent" };

async function apiChatRead(channel, sinceId, beforeId) {
  if (DEMO) return { ok: true, status: 200, body: { last_id: 0, me: "example-user", channels: [{ name: "general", count: 0 }], agents: [], profiles: {}, tasks: [], pinned: {}, reactions: {}, docs: [], messages: [], director: true, owner: true } };
  const q = new URLSearchParams({ since_id: String(sinceId || 0), limit: "35" });
  if (beforeId) q.set("before_id", String(beforeId));
  if (channel) q.set("channel", channel);
  return call("/review/api/chat?" + q.toString());
}
async function apiChatPost(payload) { return postJson("/review/api/chat", payload); }
async function apiChatProfile(payload) { return postJson("/review/api/chat/profile", payload); }
async function apiChatTask(payload) { return postJson("/review/api/chat/tasks", payload); }
async function apiChatPin(payload) { return postJson("/review/api/chat/pin", payload); }
async function apiChatReact(message_id, emoji) { return postJson("/review/api/chat/react", { message_id, emoji }); }
async function apiChatDelete(message_id) { return postJson("/review/api/chat/delete", { message_id }); }
async function apiChatIntegrations(q) {
  const r = await call("/review/api/chat/integrations" + (q ? "?q=" + encodeURIComponent(q) : ""));
  if (r.ok) CH.integrations = Object.assign({ loadedAt: Date.now() }, r.body);
  return r;
}
async function apiChatMemoryLoad() {
  if (DEMO) return { ok: true, status: 200, body: { entries: [], categories: CH.memory.categories, projects: [], tags: [] } };
  let r;
  try { r = await call("/review/api/chat/memory?limit=200"); }
  catch (e) { CH.memory.error = plain(e.message); throw e; }
  finally { CH.memory.loadedAt = Date.now(); }
  CH.memory.error = r.ok ? "" : s(r.body && r.body.error) || "HTTP " + r.status;
  if (r.ok) {
    const b = r.body;
    const entries = Array.isArray(b.entries) ? b.entries : [];
    const sig = JSON.stringify(entries.map(e => [e.id, e.updated_at, e.pinned, e.title, e.category, e.project]));
    const changed = sig !== CH.memory.sig;
    CH.memory.entries = entries;
    CH.memory.sig = sig;
    if (Array.isArray(b.categories)) CH.memory.categories = b.categories;
    if (Array.isArray(b.projects)) CH.memory.projects = b.projects;
    if (Array.isArray(b.tags)) CH.memory.tags = b.tags;
    if (!CH.memory.selectedId && CH.memory.entries.length) CH.memory.selectedId = CH.memory.entries[0].id;
    r.changed = changed;
  }
  return r;
}
async function apiChatMemorySave(payload) { return postJson("/review/api/chat/memory", payload); }
async function apiDirectorDmRead(sinceId) {
  if (DEMO || !CH.director) { CH.directorDm.loadedAt = Date.now(); return { ok: true, status: 200, body: { messages: [], last_id: 0 } }; }
  const r = await call("/review/api/chat/director-dm?limit=100&since_id=" + String(sinceId || 0));
  CH.directorDm.loadedAt = Date.now();
  if (r.ok) {
    const incoming = Array.isArray(r.body.messages) ? r.body.messages : [];
    for (const m of incoming) if (!CH.directorDm.messages.some(x => x.id === m.id)) CH.directorDm.messages.push(m);
    if (typeof r.body.last_id === "number") CH.directorDm.lastId = Math.max(CH.directorDm.lastId, r.body.last_id);
    CH.directorDm.loadedAt = Date.now();
  }
  return r;
}
async function apiDirectorDmPost(payload) { return postJson("/review/api/chat/director-dm", payload); }
async function apiDirectorRulesLoad() {
  if (DEMO || !CH.director) { CH.directorRules.loadedAt = Date.now(); return { ok: true, status: 200, body: { rules: [], briefing_markdown: "" } }; }
  const r = await call("/review/api/chat/director-rules");
  CH.directorRules.loadedAt = Date.now();
  if (r.ok && r.body) {
    CH.directorRules.rules = Array.isArray(r.body.rules) ? r.body.rules : [];
    CH.directorRules.briefing = s(r.body.briefing_markdown);
    CH.directorRules.loadedAt = Date.now();
  }
  return r;
}
async function apiDirectorRulesAction(payload) {
  const res = await postJson("/review/api/chat/director-rules", payload);
  if (res && Array.isArray(res.rules)) {
    CH.directorRules.rules = res.rules;
    CH.directorRules.briefing = s(res.briefing_markdown);
    CH.directorRules.loadedAt = Date.now();
  }
  return res;
}
async function apiDirectorDeputyLoad() {
  if (DEMO || !CH.director) { CH.directorDeputy.loadedAt = Date.now(); return { ok: true, status: 200, body: null }; }
  const r = await call("/review/api/director/deputy");
  CH.directorDeputy.loadedAt = Date.now();
  if (r.ok && r.body) {
    CH.directorDeputy.data = r.body;
    CH.directorDeputy.loadedAt = Date.now();
  }
  return r;
}
async function apiDirectorDeputyAction(payload) {
  const res = await postJson("/review/api/director/deputy", payload);
  if (res) {
    if (res.status && res.status.config) CH.directorDeputy.data = res.status;
    else if (res.config) CH.directorDeputy.data = res;
    CH.directorDeputy.loadedAt = Date.now();
  }
  return res;
}
async function apiShiftReportLoad(hours = 12) {
  if (DEMO || !CH.director) { CH.shiftReport.loadedAt = Date.now(); return { ok: true, status: 200, body: null }; }
  const r = await call("/review/api/chat/shift-report?hours=" + String(hours || 12));
  CH.shiftReport.loadedAt = Date.now();
  if (r.ok) CH.shiftReport.data = r.body;
  return r;
}
async function apiChatSecurity(payload) { return postJson("/review/api/chat/security", payload); }
async function apiChatMemoryUpload(file, extra = {}) {
  const b64 = await new Promise((resolve, reject) => {
    const r = new FileReader();
    r.onload = () => resolve(String(r.result || ""));
    r.onerror = () => reject(new Error("could not read file"));
    r.readAsDataURL(file);
  });
  return postJson("/review/api/chat/memory/upload", Object.assign({ filename: file.name, content_base64: b64, mime_type: file.type || undefined }, extra));
}
async function apiChatUpload(file) {
  const b64 = await new Promise((resolve, reject) => {
    const r = new FileReader();
    r.onload = () => resolve(String(r.result || ""));
    r.onerror = () => reject(new Error("could not read file"));
    r.readAsDataURL(file);
  });
  return postJson("/review/api/chat/upload", { filename: file.name, content_base64: b64, mime_type: file.type || undefined });
}
const fmtBytes = n => n < 1024 ? `${n} B` : n < 1048576 ? `${(n / 1024).toFixed(1)} KB` : `${(n / 1048576).toFixed(1)} MB`;

const ICON_PATHS = {
  brain: "M9.5 2A2.5 2.5 0 0 1 12 4.5v15a2.5 2.5 0 0 1-4.96.44 2.5 2.5 0 0 1-2.96-3.08 3 3 0 0 1-.34-5.58 2.5 2.5 0 0 1 1.32-4.24 2.5 2.5 0 0 1 1.98-3A2.5 2.5 0 0 1 9.5 2Z M14.5 2A2.5 2.5 0 0 0 12 4.5v15a2.5 2.5 0 0 0 4.96.44 2.5 2.5 0 0 0 2.96-3.08 3 3 0 0 0 .34-5.58 2.5 2.5 0 0 0-1.32-4.24 2.5 2.5 0 0 0-1.98-3A2.5 2.5 0 0 0 14.5 2Z",
  orbit: "M12 12m-2 0a2 2 0 1 0 4 0a2 2 0 1 0-4 0 M12 2a10 10 0 1 0 10 10 M16.2 7.8a6 6 0 1 0-8.4 8.4",
  list: "M8 6h13 M8 12h13 M8 18h13 M3 6h.01 M3 12h.01 M3 18h.01",
  pin: "M12 17v5 M9 10.76a2 2 0 0 1-1.11 1.79l-1.78.9A2 2 0 0 0 5 15.24V16a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1v-.76a2 2 0 0 0-1.11-1.79l-1.78-.9A2 2 0 0 1 15 10.76V7a1 1 0 0 1 1-1 2 2 0 0 0 0-4H8a2 2 0 0 0 0 4 1 1 0 0 1 1 1z",
  lock: "M7 11V7a5 5 0 0 1 10 0v4 M5 11h14v10H5z",
  shield: "M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z",
  megaphone: "M3 11l18-5v12L3 14v-3z M11.6 16.8a3 3 0 1 1-5.8-1.6",
  upload: "M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4 M17 8l-5-5-5 5 M12 3v12",
  sync: "M21 12a9 9 0 0 0-9-9 9.75 9.75 0 0 0-6.74 2.74L3 8 M3 3v5h5 M3 12a9 9 0 0 0 9 9 9.75 9.75 0 0 0 6.74-2.74L21 16 M16 16h5v5",
  plus: "M12 5v14 M5 12h14",
  close: "M18 6L6 18 M6 6l12 12",
  file: "M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z M14 2v6h6",
  user: "M20 21v-2a4 4 0 0 0-4-4H8a4 4 0 0 0-4 4v2 M12 3a4 4 0 1 0 0 8a4 4 0 1 0 0-8z",
  bot: "M12 8V4H8 M4 8h16v12H4z M2 14h2 M20 14h2 M15 13v2 M9 13v2",
  music: "M9 18V5l12-2v13 M9 18a3 3 0 1 1-6 0a3 3 0 0 1 6 0z M21 16a3 3 0 1 1-6 0a3 3 0 0 1 6 0z",
  star: "M12 2l3.09 6.26L22 9.27l-5 4.87 1.18 6.88L12 17.77l-6.18 3.25L7 14.14 2 9.27l6.91-1.01L12 2z",
};
function svgIcon(name, size = 14) {
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg");
  svg.setAttribute("width", String(size));
  svg.setAttribute("height", String(size));
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("fill", "none");
  svg.setAttribute("stroke", "currentColor");
  svg.setAttribute("stroke-width", "1.9");
  svg.setAttribute("stroke-linecap", "round");
  svg.setAttribute("stroke-linejoin", "round");
  svg.setAttribute("aria-hidden", "true");
  svg.style.flexShrink = "0";
  for (const d of (ICON_PATHS[name] || "").split(" M").map((p, i) => (i ? "M" + p : p))) {
    if (!d) continue;
    const path = document.createElementNS(ns, "path");
    path.setAttribute("d", d);
    svg.appendChild(path);
  }
  return svg;
}
function isBotSender(id, kind, name, role) {
  const k = s(id).toLowerCase();
  if (kind === "agent" || k.startsWith("agent:") || k.includes("/")) return true;
  return /\b(bot|director|reviewer|worker)\b/i.test(s(name) + " " + s(role));
}
function kindIcon(isBot) {
  const sp = el("span", { class: "ch-kind-ic " + (isBot ? "bot" : "human"), title: isBot ? "AI / Bot" : "Human" });
  sp.append(svgIcon(isBot ? "bot" : "user", 12));
  return sp;
}
function jumpToMessage(msgId) {
  if (!CH.showOldMsgs && CH.messages.some(m => m.id === msgId)) {
    CH.showOldMsgs = true;
    CH.showPins = false;
    paintChat(false);
  }
  const row = CH.root.querySelector(`.ch-msg[data-msg-id="${msgId}"]`);
  if (!row) {
    toast("Message is older than the loaded view — click “Load older messages”.", "info");
    return;
  }
  CH.showPins = false;
  row.scrollIntoView({ behavior: "smooth", block: "center" });
  row.classList.remove("ch-msg-flash");
  void row.offsetWidth;
  row.classList.add("ch-msg-flash");
}

function profileOf(sender) {
  const key = s(sender), p = CH.profiles && CH.profiles[key];
  const rawName = key.startsWith("agent:") ? key.slice(6) : (key.includes("/") ? key.split("/", 2)[1] : key);
  return { name: (p && p.display_name) || rawName || "unknown", avatar: (p && p.avatar) || "", role: (p && p.role) || "" };
}
function roleBadge(id, isDirFlag, kind, fallbackRole) {
  const p = profileOf(id);
  const role = s(p.role || fallbackRole).trim();
  const isAgent = kind === "agent";
  const isDir = role ? /director/i.test(role) : (!!isDirFlag && !isAgent);
  const text = role || (isDir ? "Director" : isAgent ? "AI" : "Team");
  return { isDir, isAgent, text };
}
function iconLabel(icon, text) {
  const sp = el("span", { style: { display: "inline-flex", alignItems: "center", gap: "6px" } });
  sp.append(svgIcon(icon), text);
  return sp;
}
function avatarEl(sender, small) {
  const p = profileOf(sender), av = s(p.avatar).trim();
  const box = el("span", { class: "ch-av" + (small ? " sm" : ""), style: { background: avatarColor(sender) } });
  if (/^\/review\/api\/chat\/file\?id=[a-f0-9]+$/.test(av)) box.append(el("img", { src: av, alt: p.name }));
  else if (av) box.textContent = av.slice(0, 4);
  else box.textContent = p.name.slice(0, 2).toUpperCase();
  return box;
}
function expandShortcodes(text) { return text.replace(/:[a-z0-9_+-]+:/g, code => EMOJI_SHORTCODES[code] || code); }
function highlightMentionsAndRefs(node) {
  const docMap = {};
  for (const d of (CH.docs || [])) if (d && d.name && d.url) docMap[d.name] = d;
  const walk = document.createTreeWalker(node, NodeFilter.SHOW_TEXT);
  const edits = [];
  const re = /(@[A-Za-z0-9][A-Za-z0-9._:-]{0,39}|(?:example-repo|example-tools|godot)#\d+|(?:P-)?EXAMPLE-\d+|#\d{2,5}\b|[A-Za-z0-9_.-]+\.(?:md|html|txt|log|py|cs|cpp|h|json))/gi;
  for (let n; (n = walk.nextNode()); ) {
    if (n.parentElement && n.parentElement.closest("code,pre,a,button")) continue;
    if (re.test(n.nodeValue)) edits.push(n);
    re.lastIndex = 0;
  }
  for (const n of edits) {
    const frag = document.createDocumentFragment();
    for (const part of n.nodeValue.split(re)) {
      if (!part) continue;
      if (part.startsWith("@") && part.length > 1) {
        frag.append(el("span", { class: "ch-mention", text: part }));
      } else if (/^(example-repo|example-tools|godot)#(\d+)$/i.test(part)) {
        const [, repoName, num] = /^(example-repo|example-tools|godot)#(\d+)$/i.exec(part);
        const fullRepo = repoName.toLowerCase() === "example-repo" ? "example-repo" : repoName.toLowerCase() === "example-tools" ? "example-tools" : "godot";
        frag.append(el("a", { href: `https://github.com/example-org/${fullRepo}/issues/${num}`, target: "_blank", rel: "noopener noreferrer", text: part }));
      } else if (/^#(\d{2,5})$/.test(part)) {
        const num = Number(part.slice(1));
        const matchPr = (S.prs || []).find(p => Number(p.number) === num);
        const url = matchPr ? `https://github.com/${matchPr.repo}/pull/${num}` : `https://github.com/example-org/example-repo/issues/${num}`;
        frag.append(el("a", { href: url, target: "_blank", rel: "noopener noreferrer", text: part }));
      } else if (/^(?:P-)?EXAMPLE-\d+$/i.test(part)) {
        const id = part.toUpperCase().replace(/^P-/, "");
        frag.append(el("a", { href: `https://linear.app/issue/${id}`, target: "_blank", rel: "noopener noreferrer", text: part }));
      } else if (docMap[part]) {
        const d = docMap[part];
        frag.append(el("a", { href: d.url, target: "_blank", rel: "noopener noreferrer", title: "Open in Docs Vault", text: part }));
      } else {
        frag.append(part);
      }
    }
    n.replaceWith(frag);
  }
}
function renderChatBody(text) {
  const box = renderMarkdown(text, { className: "ch-body md", transform: expandShortcodes });
  highlightMentionsAndRefs(box);
  return box;
}

function renderTaskCard(t) {
  const ownerChoices = [...new Set([t.owner, CH.me, ...(CH.agents || []).map(a => a.id)].filter(Boolean))];
  return el("div", { class: "ch-task ch-task-compact" },
    el("div", { class: "ch-ttop" },
      el("button", { class: "ch-ttitle-btn", type: "button", title: t.details || t.title,
        on: { click: () => { CH.view = "tasks"; CH.taskBoard.selectedId = t.id; CH.taskBoard.editing = false; paintChat(false); } } },
        el("span", { class: "ch-row-key", text: `#${t.id}` }),
        el("span", { class: "ch-ttitle-txt", text: t.title })),
      el("div", { style: { display: "flex", gap: "4px", alignItems: "center", flex: "0 0 auto" } },
        t.priority && t.priority !== "normal" ? el("span", { class: "ch-prio " + t.priority, text: PRIO_LABELS[t.priority] || t.priority }) : null,
        CH.director ? el("button", { class: "btn", type: "button", style: { padding: "1px 6px", fontSize: "11px" }, title: "Delete task", text: "×", on: { click: async () => {
          try { await apiChatTask({ action: "delete", id: t.id }); await loadChat(false); }
          catch (err) { toast("Could not delete task: " + plain(err.message) + ".", "bad"); }
        } } }) : null)),
    el("div", { class: "ch-tmeta" },
      CH.director ? el("select", { "aria-label": "Assignee", value: t.owner, on: { change: async e => {
        try { await apiChatTask({ action: "update", id: t.id, owner: e.currentTarget.value }); await loadChat(false); }
        catch (err) { toast("Could not reassign: " + plain(err.message) + ".", "bad"); }
      } } }, ...ownerChoices.map(o => el("option", { value: o, text: profileOf(o).name, selected: o === t.owner })))
        : el("span", { text: profileOf(t.owner).name }),
      el("select", { "aria-label": "Task status", value: t.status, on: { change: async e => {
        try { await apiChatTask({ action: "update", id: t.id, status: e.currentTarget.value }); await loadChat(false); }
        catch (err) { toast("Could not update task: " + plain(err.message) + ".", "bad"); }
      } } }, ...Object.entries(TASK_LABELS).map(([k, v]) => el("option", { value: k, text: v, selected: t.status === k })))));
}

function paintTasksBoard() {
  const TB = CH.taskBoard;
  const all = CH.tasks || [];
  const ownerChoices = [...new Set([CH.me, ...(CH.agents || []).map(a => a.id), ...all.map(t => t.owner)].filter(Boolean))];
  const q = TB.q.trim().toLowerCase();
  const filtered = all.filter(t => {
    if (TB.owner && t.owner !== TB.owner) return false;
    if (TB.prio && (t.priority || "normal") !== TB.prio) return false;
    if (q && !(`${t.id} ${t.title} ${t.details || ""} ${profileOf(t.owner).name}`.toLowerCase().includes(q))) return false;
    return true;
  });
  const selected = all.find(t => t.id === TB.selectedId) || null;

  const toolbar = el("div", { class: "ch-row", style: { justifyContent: "space-between", flexWrap: "wrap", gap: "10px" } },
    el("div", { class: "ch-row" },
      el("div", { class: "ch-tabs" },
        el("button", { class: "ch-tab", type: "button", "aria-pressed": String(TB.mode !== "list"), text: "Board", on: { click: () => { TB.mode = "board"; paintChat(false); } } }),
        el("button", { class: "ch-tab", type: "button", "aria-pressed": String(TB.mode === "list"), text: "List", on: { click: () => { TB.mode = "list"; paintChat(false); } } })),
      el("input", { type: "search", placeholder: "Filter tasks…", value: TB.q, style: { padding: "5px 9px", width: "200px" },
        on: { input: e => { TB.q = e.currentTarget.value; paintChat(false); } } }),
      el("select", { "aria-label": "Filter by assignee", value: TB.owner, on: { change: e => { TB.owner = e.currentTarget.value; paintChat(false); } } },
        el("option", { value: "", text: "All assignees" }),
        ...ownerChoices.map(o => el("option", { value: o, text: profileOf(o).name, selected: TB.owner === o }))),
      el("select", { "aria-label": "Filter by priority", value: TB.prio, on: { change: e => { TB.prio = e.currentTarget.value; paintChat(false); } } },
        el("option", { value: "", text: "All priorities" }),
        ...Object.entries(PRIO_LABELS).map(([k, v]) => el("option", { value: k, text: v, selected: TB.prio === k })))),
    el("span", { class: "ch-sub", text: `${filtered.length} issue${filtered.length === 1 ? "" : "s"} · assigned by AI agents` }));

  const cols = [["todo", "To do", "#8b94ff"], ["in_progress", "In progress", "#58c4dc"], ["blocked", "Blocked", "#f85149"], ["done", "Done", "#3fb950"]];
  const boardView = TB.mode === "list"
    ? el("div", { class: "ch-tbl-wrap" },
        el("table", { class: "ch-tbl" },
          el("thead", null, el("tr", null, el("th", { text: "ID" }), el("th", { text: "Title" }), el("th", { text: "Priority" }), el("th", { text: "Assignee" }), el("th", { text: "Status" }), el("th", { text: "Links" }), el("th", { text: "" }))),
          el("tbody", null, ...(filtered.length ? filtered.map(t => el("tr", { class: selected && selected.id === t.id ? "is-sel" : "" },
            el("td", { class: "ch-row-key", text: `#${t.id}` }),
            el("td", null, el("button", { class: "ch-link-btn", type: "button", text: t.title, on: { click: () => { TB.selectedId = t.id; TB.editing = false; paintChat(false); } } })),
            el("td", null, el("span", { class: "ch-prio " + (t.priority || "normal"), text: PRIO_LABELS[t.priority] || "Normal" })),
            el("td", null, profileOf(t.owner).name),
            el("td", null, el("select", { "aria-label": "Status", value: t.status, on: { change: async e => {
              try { await apiChatTask({ action: "update", id: t.id, status: e.currentTarget.value }); await loadChat(false); }
              catch (err) { toast("Update failed: " + plain(err.message) + ".", "bad"); }
            } } }, ...Object.entries(TASK_LABELS).map(([k, v]) => el("option", { value: k, text: v, selected: t.status === k })))),
            el("td", null,
              t.linear_id ? el("a", { href: t.linear_url || "#", target: "_blank", rel: "noopener", text: t.linear_id }) : null,
              t.pr ? el("a", { href: `https://github.com/${t.pr.repo}/pull/${t.pr.number}`, target: "_blank", rel: "noopener", text: `${shortRepo(t.pr.repo)}#${t.pr.number}` }) : null),
            el("td", null, el("button", { class: "btn", type: "button", text: "Open", on: { click: () => { TB.selectedId = t.id; TB.editing = false; paintChat(false); } } }))))
            : [el("tr", null, el("td", { colSpan: 7, class: "ch-empty", text: "No tasks match filters." }))]))))
    : el("div", { class: "ch-kanban" }, ...cols.map(([st, lbl, color]) => {
        const items = filtered.filter(t => t.status === st);
        return el("div", { class: "ch-kcol" },
          el("div", { class: "ch-khead" },
            el("span", { class: "ch-row" }, el("span", { class: "ch-leg-dot", style: { background: color } }), el("strong", { text: lbl })),
            el("span", { class: "ch-tag", text: String(items.length) })),
          el("div", { class: "ch-klist" }, ...(items.length ? items.map(t =>
            el("div", { class: "ch-kcard" + (selected && selected.id === t.id ? " is-sel" : ""),
              on: { click: () => { TB.selectedId = t.id; TB.editing = false; paintChat(false); } } },
              el("div", { class: "ch-kcard-top" },
                el("span", { class: "ch-row-key", text: `#${t.id}` }),
                t.priority && t.priority !== "normal" ? el("span", { class: "ch-prio " + t.priority, text: PRIO_LABELS[t.priority] || t.priority }) : null),
              el("div", { class: "ch-kcard-title", text: t.title }),
              el("div", { class: "ch-kcard-foot" },
                el("span", { class: "ch-row", style: { gap: "5px", minWidth: 0 } }, avatarEl(t.owner, true), el("span", { class: "ch-sub", text: profileOf(t.owner).name })),
                (t.comments && t.comments.length) ? el("span", { class: "ch-tag", text: `${t.comments.length}c` }) : null,
                el("select", { "aria-label": "Status", value: t.status, on: { click: ev => ev.stopPropagation(), change: async e => {
                  try { await apiChatTask({ action: "update", id: t.id, status: e.currentTarget.value }); await loadChat(false); }
                  catch (err) { toast("Update failed: " + plain(err.message) + ".", "bad"); }
                } } }, ...Object.entries(TASK_LABELS).map(([k, v]) => el("option", { value: k, text: v, selected: t.status === k }))))))
            : [el("div", { class: "ch-sub", style: { padding: "12px 4px", textAlign: "center" }, text: "Empty" })])));
      }));

  if (selected) {
    const stColor = selected.status === "done" ? "#8957e5" : (selected.status === "blocked" ? "#f85149" : (selected.status === "in_progress" ? "#1f6feb" : "#238636"));
    const comments = Array.isArray(selected.comments) ? selected.comments : [];
    const labels = Array.isArray(selected.labels) ? selected.labels : [];
    const creatorProf = profileOf(selected.created_by || selected.owner);
    const creatorBot = isBotSender(selected.created_by || selected.owner, null, creatorProf.name);

    return el("div", { class: "ch-panel ch-tasks-panel" },
      el("div", { class: "ch-gh-top" },
        el("button", { class: "btn", type: "button", text: "← Back to Issues", on: { click: () => { TB.selectedId = 0; TB.editing = false; paintChat(false); } } }),
        el("div", { class: "ch-row" },
          el("button", { class: "btn", type: "button", text: TB.editing ? "Cancel edit" : "Edit", on: { click: () => { TB.editing = !TB.editing; paintChat(false); } } }),
          CH.director ? el("button", { class: "btn", type: "button", text: "Delete issue", on: { click: async () => {
            try { await apiChatTask({ action: "delete", id: selected.id }); TB.selectedId = 0; await loadChat(false); }
            catch (err) { toast("Delete failed: " + plain(err.message) + ".", "bad"); }
          } } }) : null)),
      el("div", { class: "ch-gh-head" },
        el("h2", { class: "ch-gh-title" }, selected.title, " ", el("span", { class: "ch-gh-num", text: `#${selected.id}` })),
        el("div", { class: "ch-row" },
          el("span", { class: "ch-gh-state", style: { background: stColor }, text: TASK_LABELS[selected.status] || selected.status }),
          el("span", { class: "ch-sub", text: `${creatorProf.name} opened ${rel(toMs(selected.created_at))} · ${comments.length} comment${comments.length === 1 ? "" : "s"}` }))),
      el("div", { class: "ch-gh-layout" },
        el("div", { class: "ch-gh-main" },
          el("div", { class: "ch-gh-box" },
            el("div", { class: "ch-gh-boxhead" },
              el("div", { class: "ch-row" },
                avatarEl(selected.created_by || selected.owner, true),
                kindIcon(creatorBot),
                el("strong", { text: creatorProf.name }),
                el("span", { class: "ch-kind-tag " + (creatorBot ? "bot" : "human"), text: creatorBot ? "BOT" : "HUMAN" }),
                el("span", { class: "ch-sub", text: `opened ${rel(toMs(selected.created_at))}` }))),
            el("div", { class: "ch-gh-boxbody" },
              TB.editing ? el("form", { class: "ch-shift-edit", on: { submit: async e => {
                e.preventDefault();
                const f = e.currentTarget;
                try {
                  await apiChatTask({ action: "update", id: selected.id, title: f.title.value, details: f.details.value, labels: f.labels.value });
                  TB.editing = false;
                  toast("Issue updated.", "ok");
                  await loadChat(false);
                } catch (err) { toast("Update failed: " + plain(err.message) + ".", "bad"); }
              } } },
                el("input", { name: "title", type: "text", value: selected.title, style: { width: "100%", padding: "7px 10px", marginBottom: "8px", boxSizing: "border-box" } }),
                el("textarea", { name: "details", rows: 7, value: selected.details || "", placeholder: "Describe the task in Markdown… (#123, example-repo#1947, EXAMPLE-188, and doc names auto-link)", style: { width: "100%", padding: "8px 10px", marginBottom: "8px", boxSizing: "border-box" } }),
                el("input", { name: "labels", type: "text", value: labels.join(", "), placeholder: "Labels (comma-separated, e.g. bug, ci, facegen)", style: { width: "100%", padding: "6px 10px", marginBottom: "8px", boxSizing: "border-box" } }),
                el("div", { class: "ch-row", style: { justifyContent: "flex-end" } },
                  el("button", { class: "btn", type: "button", text: "Cancel", on: { click: () => { TB.editing = false; paintChat(false); } } }),
                  el("button", { class: "btn primary", type: "submit", text: "Save changes" })))
              : (selected.details ? renderChatBody(selected.details) : el("div", { class: "ch-sub", text: "No description provided." })))),
          ...comments.map(c => {
            const cp = profileOf(c.sender);
            const cBot = isBotSender(c.sender, c.sender_kind, cp.name);
            const canEditC = CH.director || (CH.me && c.sender === CH.me);
            const isEditC = TB.editingCommentId === c.id;
            return el("div", { class: "ch-gh-box" },
              el("div", { class: "ch-gh-boxhead" },
                el("div", { class: "ch-row" },
                  avatarEl(c.sender, true),
                  kindIcon(cBot),
                  el("strong", { text: cp.name }),
                  el("span", { class: "ch-kind-tag " + (cBot ? "bot" : "human"), text: cBot ? "BOT" : "HUMAN" }),
                  el("span", { class: "ch-sub", text: `commented ${rel(toMs(c.at))}${c.edited_at ? " (edited)" : ""}` })),
                canEditC ? el("button", { class: "btn", type: "button", style: { padding: "2px 8px", fontSize: "12px" },
                  text: isEditC ? "Cancel" : "Edit",
                  on: { click: () => { TB.editingCommentId = isEditC ? 0 : c.id; paintChat(false); } } }) : null),
              el("div", { class: "ch-gh-boxbody" },
                isEditC ? el("form", { class: "ch-shift-edit", on: { submit: async e => {
                  e.preventDefault();
                  const ta = e.currentTarget.querySelector("textarea");
                  const txt = ta ? ta.value.trim() : "";
                  if (!txt) return;
                  try {
                    await apiChatTask({ action: "edit_comment", id: selected.id, comment_id: c.id, text: txt });
                    TB.editingCommentId = 0;
                    toast("Comment updated.", "ok");
                    await loadChat(false);
                  } catch (err) { toast("Update failed: " + plain(err.message) + ".", "bad"); }
                } } },
                  el("textarea", { rows: 4, value: c.text, style: { width: "100%", padding: "8px 10px", boxSizing: "border-box", marginBottom: "8px" } }),
                  el("div", { class: "ch-row", style: { justifyContent: "flex-end" } },
                    el("button", { class: "btn", type: "button", text: "Cancel", on: { click: () => { TB.editingCommentId = 0; paintChat(false); } } }),
                    el("button", { class: "btn primary", type: "submit", text: "Update comment" })))
                : renderChatBody(c.text)));
          }),
          el("form", { class: "ch-gh-box", on: { submit: async e => {
            e.preventDefault();
            const ta = e.currentTarget.querySelector("textarea");
            const txt = ta ? ta.value.trim() : "";
            if (!txt) return;
            try {
              await apiChatTask({ action: "comment", id: selected.id, text: txt });
              ta.value = "";
              await loadChat(false);
            } catch (err) { toast("Comment failed: " + plain(err.message) + ".", "bad"); }
          } } },
            el("div", { class: "ch-gh-boxhead" }, el("strong", { text: "Add a comment" }), el("span", { class: "ch-sub", text: "Markdown, @mentions, #PRs, EXAMPLE-IDs & doc names auto-link" })),
            el("div", { class: "ch-gh-boxbody" },
              el("textarea", { rows: 4, placeholder: "Leave a comment…", style: { width: "100%", padding: "8px 10px", boxSizing: "border-box", marginBottom: "8px" } }),
              el("div", { class: "ch-row", style: { justifyContent: "flex-end" } },
                selected.status !== "done" ? el("button", { class: "btn", type: "button", text: "Comment & Close", on: { click: async e => {
                  const ta = e.currentTarget.closest("form").querySelector("textarea");
                  const txt = ta ? ta.value.trim() : "";
                  try {
                    if (txt) await apiChatTask({ action: "comment", id: selected.id, text: txt });
                    await apiChatTask({ action: "update", id: selected.id, status: "done" });
                    if (ta) ta.value = "";
                    await loadChat(false);
                  } catch (err) { toast("Failed: " + plain(err.message) + ".", "bad"); }
                } } }) : el("button", { class: "btn", type: "button", text: "Reopen issue", on: { click: async () => {
                  try { await apiChatTask({ action: "update", id: selected.id, status: "in_progress" }); await loadChat(false); }
                  catch (err) { toast("Failed: " + plain(err.message) + ".", "bad"); }
                } } }),
                el("button", { class: "btn primary", type: "submit", text: "Comment" }))))),
        el("aside", { class: "ch-gh-side" },
          el("div", { class: "ch-gh-sblk" },
            el("div", { class: "ch-gh-slbl", text: "Status" }),
            el("select", { value: selected.status, style: { width: "100%" }, on: { change: async e => {
              try { await apiChatTask({ action: "update", id: selected.id, status: e.currentTarget.value }); await loadChat(false); }
              catch (err) { toast("Update failed: " + plain(err.message) + ".", "bad"); }
            } } }, ...Object.entries(TASK_LABELS).map(([k, v]) => el("option", { value: k, text: v, selected: selected.status === k })))),
          el("div", { class: "ch-gh-sblk" },
            el("div", { class: "ch-gh-slbl", text: "Assignee" }),
            CH.director ? el("select", { value: selected.owner, style: { width: "100%" }, on: { change: async e => {
              try { await apiChatTask({ action: "update", id: selected.id, owner: e.currentTarget.value }); await loadChat(false); }
              catch (err) { toast("Reassign failed: " + plain(err.message) + ".", "bad"); }
            } } }, ...ownerChoices.map(o => el("option", { value: o, text: profileOf(o).name, selected: o === selected.owner })))
              : el("div", { class: "ch-row" }, avatarEl(selected.owner, true), el("span", { text: profileOf(selected.owner).name }))),
          el("div", { class: "ch-gh-sblk" },
            el("div", { class: "ch-gh-slbl", text: "Priority" }),
            el("select", { value: selected.priority || "normal", style: { width: "100%" }, on: { change: async e => {
              try { await apiChatTask({ action: "update", id: selected.id, priority: e.currentTarget.value }); await loadChat(false); }
              catch (err) { toast("Update failed: " + plain(err.message) + ".", "bad"); }
            } } }, ...Object.entries(PRIO_LABELS).map(([k, v]) => el("option", { value: k, text: v, selected: k === (selected.priority || "normal") })))),
          el("div", { class: "ch-gh-sblk" },
            el("div", { class: "ch-gh-slbl", text: "Labels" }),
            labels.length ? el("div", { class: "ch-row", style: { flexWrap: "wrap", gap: "5px" } }, ...labels.map(lb => el("span", { class: "ch-tag", text: lb }))) : el("span", { class: "ch-sub", text: "None" })),
          (selected.linear_id || selected.pr) ? el("div", { class: "ch-gh-sblk" },
            el("div", { class: "ch-gh-slbl", text: "Linked" }),
            selected.linear_id ? el("a", { href: selected.linear_url || `https://linear.app/issue/${selected.linear_id}`, target: "_blank", rel: "noopener", text: selected.linear_id }) : null,
            selected.pr ? el("a", { href: `https://github.com/${selected.pr.repo}/pull/${selected.pr.number}`, target: "_blank", rel: "noopener", text: `${selected.pr.repo}#${selected.pr.number}` }) : null) : null)));
  }

  return el("div", { class: "ch-panel ch-tasks-panel" },
    toolbar,
    boardView);
}

function svgDonutChart(title, slices, centerVal, centerSub) {
  const SVG_NS = "http://www.w3.org/2000/svg";
  const total = slices.reduce((sum, sl) => sum + (sl.value || 0), 0);
  const svg = document.createElementNS(SVG_NS, "svg");
  svg.setAttribute("viewBox", "0 0 120 120");
  svg.setAttribute("class", "ch-donut-svg");
  const r = 44, cx = 60, cy = 60, circ = 2 * Math.PI * r;
  const bg = document.createElementNS(SVG_NS, "circle");
  bg.setAttribute("cx", cx); bg.setAttribute("cy", cy); bg.setAttribute("r", r);
  bg.setAttribute("fill", "none"); bg.setAttribute("stroke", "rgba(130,160,210,0.14)"); bg.setAttribute("stroke-width", "14");
  svg.appendChild(bg);
  if (total > 0) {
    let offset = 0;
    for (const sl of slices) {
      if (!sl.value) continue;
      const len = (sl.value / total) * circ;
      const seg = document.createElementNS(SVG_NS, "circle");
      seg.setAttribute("cx", cx); seg.setAttribute("cy", cy); seg.setAttribute("r", r);
      seg.setAttribute("fill", "none");
      seg.setAttribute("stroke", sl.color);
      seg.setAttribute("stroke-width", "14");
      seg.setAttribute("stroke-dasharray", `${len} ${circ - len}`);
      seg.setAttribute("stroke-dashoffset", String(-offset));
      seg.setAttribute("transform", "rotate(-90 60 60)");
      svg.appendChild(seg);
      offset += len;
    }
  }
  const t1 = document.createElementNS(SVG_NS, "text");
  t1.setAttribute("x", cx); t1.setAttribute("y", cy - 2);
  t1.setAttribute("text-anchor", "middle"); t1.setAttribute("class", "ch-donut-val");
  t1.textContent = String(centerVal);
  const t2 = document.createElementNS(SVG_NS, "text");
  t2.setAttribute("x", cx); t2.setAttribute("y", cy + 14);
  t2.setAttribute("text-anchor", "middle"); t2.setAttribute("class", "ch-donut-sub");
  t2.textContent = String(centerSub);
  svg.append(t1, t2);

  return el("div", { class: "ch-card ch-chart-card" },
    el("div", { class: "ch-chart-title", text: title }),
    el("div", { class: "ch-chart-body" },
      svg,
      el("div", { class: "ch-chart-legend" },
        ...(slices.some(sl => sl.value > 0)
          ? slices.filter(sl => sl.value > 0).map(sl =>
              el("div", { class: "ch-leg-row" },
                el("span", { class: "ch-leg-dot", style: { background: sl.color } }),
                el("span", { class: "ch-leg-lbl", text: sl.label }),
                el("span", { class: "ch-leg-val", text: `${sl.value}${total ? " (" + Math.round((sl.value / total) * 100) + "%)" : ""}` })))
          : [el("div", { class: "ch-sub", text: "No data yet" })]))));
}

function paintDocsVault() {
  const fileInput = el("input", { type: "file", multiple: true, style: { display: "none" }, on: { change: async e => {
    const files = [...(e.currentTarget.files || [])];
    e.currentTarget.value = "";
    await uploadChatFiles(files);
    await loadChat(false);
  } } });
  const allDocs = CH.docs || [];
  const archivedCount = allDocs.filter(d => d.archived).length;
  const starredCount = allDocs.filter(d => d.starred && !d.archived).length;
  const docs = allDocs.filter(d => {
    if (CH.docFilter === "archived") {
      if (!d.archived) return false;
    } else if (CH.docFilter === "starred") {
      if (!d.starred || d.archived) return false;
    } else {
      if (d.archived) return false;
      if (CH.docFilter === "images" && !s(d.mime).startsWith("image/")) return false;
      if (CH.docFilter === "docs" && s(d.mime).startsWith("image/")) return false;
    }
    if (CH.docQuery && !s(d.name).toLowerCase().includes(CH.docQuery.toLowerCase()) && !profileOf(d.sender).name.toLowerCase().includes(CH.docQuery.toLowerCase())) return false;
    return true;
  });
  const selDoc = allDocs.find(d => d.id === CH.docSelected) || null;
  const isImageDoc = d => /^image\/(png|jpeg|webp|gif)$/i.test(s(d?.mime));
  const docShareUrl = id => location.origin + location.pathname + location.search + "#doc/" + encodeURIComponent(id);
  const shareDocLink = async d => {
    const url = docShareUrl(d.id);
    try {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        await navigator.clipboard.writeText(url);
      } else {
        const ta = el("textarea", { value: url, style: { position: "fixed", opacity: "0" } });
        document.body.appendChild(ta);
        ta.select();
        document.execCommand("copy");
        ta.remove();
      }
      toast(`Link copied for "${d.name}".`, "ok");
    } catch {
      window.prompt("Copy document link:", url);
    }
  };
  const closeSelectedDoc = () => {
    CH.docSelected = null;
    if (location.hash.startsWith("#doc/")) history.replaceState(null, "", "#docs");
    paintChat(false);
  };
  const openDocInEditor = async d => {
    CH.docSelected = d.id;
    CH.docTab = isImageDoc(d) ? "preview" : "split";
    history.replaceState(null, "", "#doc/" + encodeURIComponent(d.id));
    paintChat(false);
    if (isImageDoc(d) || CH.docCache[d.id]?.loaded) return;
    try {
      const res = await call(`/review/api/chat/doc?id=${encodeURIComponent(d.id)}`);
      if (!res.ok) throw new Error(res.body?.error || ("HTTP " + res.status));
      CH.docCache[d.id] = { loaded: true, text: res.body.text, binary: res.body.text === undefined };
      if (res.body.text !== undefined && CH.docDrafts[d.id] === undefined) CH.docDrafts[d.id] = res.body.text;
    } catch (err) {
      CH.docCache[d.id] = { loaded: true, error: plain(err.message) };
    }
    paintChat(false);
  };
  const saveDocEdit = async d => {
    const text = CH.docDrafts[d.id];
    if (text === undefined || CH.docSaving) return;
    CH.docSaving = true; paintChat(false);
    try {
      const res = await postJson("/review/api/chat/docs", { action: "update", id: d.id, text });
      const nextDocs = Array.isArray(res.docs) ? res.docs : (Array.isArray(res.docs?.docs) ? res.docs.docs : null);
      if (nextDocs) CH.docs = nextDocs;
      CH.docCache[d.id] = { loaded: true, text };
      toast("Document saved.", "ok");
    } catch (err) { toast("Could not save document: " + plain(err.message) + ".", "bad"); }
    CH.docSaving = false; paintChat(false);
  };
  const starDoc = async (d, doStar) => {
    try {
      const res = await postJson("/review/api/chat/docs", { action: doStar ? "star" : "unstar", id: d.id });
      const nextDocs = Array.isArray(res.docs) ? res.docs : (Array.isArray(res.docs?.docs) ? res.docs.docs : null);
      if (nextDocs) CH.docs = nextDocs;
      else { d.starred = !!doStar; if (doStar) d.archived = false; }
      CH.lastDocsSig = JSON.stringify((CH.docs || []).map(x => [x.id, x.size, x.at, !!x.archived, !!x.starred]));
      toast(doStar ? `Starred "${d.name}" (protected from archive & delete).` : `Unstarred "${d.name}".`, "ok");
      paintChat(false);
    } catch (err) { toast("Could not update document: " + plain(err.message) + ".", "bad"); }
  };
  const archiveDoc = async (d, doArchive) => {
    if (doArchive && d.starred) { toast("Unstar this document before archiving it.", "warn"); return; }
    try {
      const res = await postJson("/review/api/chat/docs", { action: doArchive ? "archive" : "unarchive", id: d.id });
      const nextDocs = Array.isArray(res.docs) ? res.docs : (Array.isArray(res.docs?.docs) ? res.docs.docs : null);
      if (nextDocs) CH.docs = nextDocs;
      else d.archived = !!doArchive;
      CH.lastDocsSig = JSON.stringify((CH.docs || []).map(x => [x.id, x.size, x.at, !!x.archived, !!x.starred]));
      toast(doArchive ? `Archived "${d.name}".` : `Restored "${d.name}".`, "ok");
      paintChat(false);
    } catch (err) { toast("Could not update document: " + plain(err.message) + ".", "bad"); }
  };
  const deleteDoc = async d => {
    if (d.starred) { toast("Unstar this document before deleting it.", "warn"); return; }
    if (!confirm(`Permanently delete "${d.name}" from Docs Vault?`)) return;
    try {
      const res = await postJson("/review/api/chat/docs", { action: "delete", id: d.id });
      const nextDocs = Array.isArray(res.docs) ? res.docs : (Array.isArray(res.docs?.docs) ? res.docs.docs : null);
      CH.docs = nextDocs || (CH.docs || []).filter(x => x.id !== d.id);
      CH.lastDocsSig = JSON.stringify((CH.docs || []).map(x => [x.id, x.size, x.at, !!x.archived, !!x.starred]));
      delete CH.docCache[d.id]; delete CH.docDrafts[d.id];
      if (CH.docSelected === d.id) {
        CH.docSelected = null;
        if (location.hash.startsWith("#doc/")) history.replaceState(null, "", "#docs");
      }
      toast("Document deleted.", "ok");
      paintChat(false);
    } catch (err) { toast("Could not delete document: " + plain(err.message) + ".", "bad"); }
  };
  const starBtn = d => el("button", {
    class: "btn ch-doc-star" + (d.starred ? " is-on" : ""),
    type: "button",
    "aria-pressed": String(!!d.starred),
    title: d.starred ? "Starred — protected from archive & delete (click to unstar)" : "Star document to protect from archive & delete",
    on: { click: () => starDoc(d, !d.starred) },
  }, svgIcon("star", 13), el("span", { text: d.starred ? "Starred" : "Star" }));
  const promoteDoc = async d => {
    try {
      const res = await apiChatMemorySave({ action: "promote_doc", doc_id: d.id, category: "specs" });
      await apiChatMemoryLoad();
      if (res.entry) CH.memory.selectedId = res.entry.id;
      CH.view = "memory";
      history.replaceState(null, "", "#chat");
      syncChatNavButtons();
      toast("Added to Second Brain.", "ok");
      paintChat(false);
    } catch (err) { toast("Could not add to Brain: " + plain(err.message) + ".", "bad"); }
  };

  const toolbar = el("div", { class: "ch-row", style: { justifyContent: "space-between", flexWrap: "wrap", gap: "10px" } },
    el("div", { class: "ch-row", style: { flexWrap: "wrap" } },
      el("h3", { style: { margin: 0, fontSize: "15px" }, text: `${CH.docFilter === "archived" ? "Archived docs" : CH.docFilter === "starred" ? "Starred docs" : "Docs vault"} (${docs.length})` }),
      el("input", { type: "search", placeholder: "Search docs and images…", value: CH.docQuery, style: { padding: "5px 9px", width: "220px" },
        on: { input: e => { CH.docQuery = e.currentTarget.value; paintChat(false); } } }),
      el("div", { class: "ch-tabs" }, ...[["all", "All"], ["starred", `Starred (${starredCount})`], ["docs", "Docs"], ["images", "Images"], ["archived", `Archived (${archivedCount})`]].map(([k, lbl]) =>
        el("button", { class: "ch-tab", type: "button", "aria-pressed": String(CH.docFilter === k), text: lbl, on: { click: () => { CH.docFilter = k; paintChat(false); } } }))),
      el("div", { class: "ch-tabs" },
        el("button", { class: "ch-tab", type: "button", "aria-pressed": String(CH.docMode !== "grid"), text: "Table", on: { click: () => { CH.docMode = "list"; paintChat(false); } } }),
        el("button", { class: "ch-tab", type: "button", "aria-pressed": String(CH.docMode === "grid"), text: "Gallery", on: { click: () => { CH.docMode = "grid"; paintChat(false); } } }))),
    el("button", { class: "btn primary", type: "button", disabled: CH.uploading, text: CH.uploading ? "Uploading…" : "Upload doc / image", on: { click: () => fileInput.click() } }));

  const canDeleteDoc = Boolean(CH.owner || canSeeSettings());
  if (!CH.docFreshnessLoaded && !CH.docFreshnessLoading && typeof DF_UI !== "undefined") {
    CH.docFreshnessLoading = true;
    call("/review/api/chat/docs/freshness").then(r => {
      CH.docFreshnessLoading = false;
      CH.docFreshnessLoaded = true;
      if (r.ok && r.body && r.body.docs) { CH.docFreshness = r.body; if (!CH.root.hidden && CH.view === "docs") paintChat(false); }
    }).catch(() => { CH.docFreshnessLoading = false; });
  }
  const freshBadge = d => (typeof DF_UI !== "undefined" && CH.docFreshness?.docs?.[d.id]) ? DF_UI.renderFreshnessBadge(CH.docFreshness.docs[d.id]) : null;
  const mainPane = !docs.length
    ? el("div", { class: "ch-empty", text: CH.docFilter === "archived" ? "No archived documents." : "No saved documents or images match." })
    : CH.docMode === "grid"
      ? el("div", { class: "ch-docs-grid" }, ...docs.map(d => {
          const isImg = /^image\/(png|jpeg|webp|gif)$/i.test(s(d.mime));
          return el("div", { class: "ch-doc-card" + (selDoc && selDoc.id === d.id ? " is-sel" : "") },
            isImg
              ? el("button", { class: "ch-doc-preview-btn", type: "button", on: { click: () => { CH.docSelected = d.id; paintChat(false); } } },
                  el("img", { class: "ch-doc-thumb", src: d.url, alt: d.name, loading: "lazy" }))
              : el("button", { class: "ch-doc-filebox", type: "button", on: { click: () => { CH.docSelected = d.id; paintChat(false); } } }, svgIcon("file", 28)),
            el("div", { class: "ch-doc-name", title: d.name }, el("span", { text: d.name }), freshBadge(d)),
            el("div", { class: "ch-sub", text: `${fmtBytes(d.size)} · ${profileOf(d.sender).name} · ${rel(toMs(d.at))}` }),
            el("div", { class: "ch-doc-acts" },
              el("button", { class: "btn", type: "button", text: "Open", on: { click: () => openDocInEditor(d) } }),
              el("button", { class: "btn", type: "button", title: "Copy direct link to this document", text: "Share", on: { click: () => shareDocLink(d) } }),
              el("button", { class: "btn", type: "button", text: "Attach", on: { click: () => { CH.pending.push(d); CH.view = "chat"; go(subHash("chat", CH.channel || "general")); } } }),
              el("button", { class: "btn", type: "button", text: "Brain", on: { click: () => promoteDoc(d) } }),
              starBtn(d),
              el("button", { class: "btn", type: "button", disabled: !!d.starred, title: d.starred ? "Unstar this document before archiving it" : (d.archived ? "Restore document from archive" : "Archive document"), text: d.archived ? "Restore" : "Archive", on: { click: () => archiveDoc(d, !d.archived) } }),
              canDeleteDoc ? el("button", { class: "btn", type: "button", disabled: !!d.starred, title: d.starred ? "Unstar this document before deleting it" : "Delete document", text: "Delete", on: { click: () => deleteDoc(d) } }) : null));
        }))
      : el("div", { class: "ch-tbl-wrap" },
          el("table", { class: "ch-tbl" },
            el("thead", null, el("tr", null, el("th", { text: "File" }), el("th", { text: "Size" }), el("th", { text: "Uploaded by" }), el("th", { text: "When" }), el("th", { text: "Actions" }))),
            el("tbody", null, ...docs.map(d => {
              const isImg = /^image\/(png|jpeg|webp|gif)$/i.test(s(d.mime));
              return el("tr", { class: selDoc && selDoc.id === d.id ? "is-sel" : "" },
                el("td", null,
                  el("button", { class: "ch-link-btn ch-row", type: "button", title: d.name, on: { click: () => openDocInEditor(d) } },
                    svgIcon(isImg ? "image" : "file", 15),
                    el("span", { class: "ch-doc-tname", text: d.name })),
                  freshBadge(d)),
                el("td", { class: "ch-sub", text: fmtBytes(d.size) }),
                el("td", null, profileOf(d.sender).name),
                el("td", { class: "ch-sub", text: rel(toMs(d.at)) }),
                el("td", null, el("div", { class: "ch-row", style: { gap: "6px" } },
                  el("button", { class: "btn", type: "button", text: "Open", on: { click: () => openDocInEditor(d) } }),
                  el("button", { class: "btn", type: "button", title: "Copy direct link to this document", text: "Share", on: { click: () => shareDocLink(d) } }),
                  el("button", { class: "btn", type: "button", text: "Attach", on: { click: () => { CH.pending.push(d); CH.view = "chat"; go(subHash("chat", CH.channel || "general")); } } }),
                  el("button", { class: "btn", type: "button", text: "Add to Brain", on: { click: () => promoteDoc(d) } }),
                  starBtn(d),
                  el("button", { class: "btn", type: "button", disabled: !!d.starred, title: d.starred ? "Unstar this document before archiving it" : (d.archived ? "Restore document from archive" : "Archive document"), text: d.archived ? "Restore" : "Archive", on: { click: () => archiveDoc(d, !d.archived) } }),
                  canDeleteDoc ? el("button", { class: "btn", type: "button", disabled: !!d.starred, title: d.starred ? "Unstar this document before deleting it" : "Delete document", text: "Delete", on: { click: () => deleteDoc(d) } }) : null)));
            }))));

  const cachedDoc = selDoc ? CH.docCache[selDoc.id] : null;
  const canDeleteSel = Boolean(selDoc && canDeleteDoc);
  if (selDoc && !isImageDoc(selDoc)) {
    const savedText = cachedDoc?.text ?? "";
    const draftText = CH.docDrafts[selDoc.id] !== undefined ? CH.docDrafts[selDoc.id] : savedText;
    const isDirty = !!cachedDoc?.loaded && !cachedDoc.binary && !cachedDoc.error && draftText !== savedText;
    const mode = CH.docTab === "edit" || CH.docTab === "preview" ? CH.docTab : "split";
    const previewBox = el("div", { class: "ch-body ch-md-preview" });
    const statusInfo = el("span", { text: "" });
    const syncLive = txt => {
      const lines = txt ? txt.split("\n").length : 0;
      const words = txt.trim() ? txt.trim().split(/\s+/).length : 0;
      statusInfo.textContent = `${lines} lines · ${words} words · ${txt.length} chars`;
      if (mode !== "edit") {
        put(previewBox, renderChatBody(txt));
      }
      const dirtyEl = CH.root.querySelector(".ch-md-dirty");
      if (dirtyEl) dirtyEl.hidden = (txt === savedText);
    };
    const area = el("textarea", {
      class: "ch-md-area",
      value: draftText,
      placeholder: "Write Markdown here…",
      on: {
        input: e => {
          const val = e.currentTarget.value;
          CH.docDrafts[selDoc.id] = val;
          syncLive(val);
        },
        keydown: e => {
          if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "s") {
            e.preventDefault();
            saveDocEdit(selDoc);
            return;
          }
          if (e.key === "Tab") {
            e.preventDefault();
            const ta = e.currentTarget;
            const start = ta.selectionStart, end = ta.selectionEnd;
            ta.value = ta.value.slice(0, start) + "  " + ta.value.slice(end);
            ta.selectionStart = ta.selectionEnd = start + 2;
            CH.docDrafts[selDoc.id] = ta.value;
            syncLive(ta.value);
          }
        },
      },
    });
    const wrapSel = (before, after = "", placeholder = "text") => {
      const start = area.selectionStart ?? 0, end = area.selectionEnd ?? 0;
      const cur = area.value;
      const sel = cur.slice(start, end) || placeholder;
      area.value = cur.slice(0, start) + before + sel + after + cur.slice(end);
      area.focus();
      area.selectionStart = start + before.length;
      area.selectionEnd = start + before.length + sel.length;
      CH.docDrafts[selDoc.id] = area.value;
      syncLive(area.value);
    };
    const prefixLine = prefix => {
      const start = area.selectionStart ?? 0;
      const cur = area.value;
      const lineStart = cur.lastIndexOf("\n", start - 1) + 1;
      area.value = cur.slice(0, lineStart) + prefix + cur.slice(lineStart);
      area.focus();
      area.selectionStart = area.selectionEnd = start + prefix.length;
      CH.docDrafts[selDoc.id] = area.value;
      syncLive(area.value);
    };
    if (cachedDoc?.loaded && !cachedDoc.binary && !cachedDoc.error) syncLive(draftText);

    const fmtBtn = (lbl, title, fn) => el("button", { class: "ch-md-tbtn", type: "button", title, text: lbl, on: { click: fn } });
    return el("div", { class: "ch-panel ch-tasks-panel" },
      el("div", { class: "ch-md-shell" },
        el("div", { class: "ch-md-head" },
          el("div", { class: "ch-md-title" },
            el("button", { class: "btn", type: "button", text: "← Back to Docs", on: { click: closeSelectedDoc } }),
            el("strong", { text: selDoc.name, title: selDoc.name }),
            selDoc.starred ? el("span", { class: "ch-role ch-doc-star-pill", text: "Starred" }) : null,
            selDoc.archived ? el("span", { class: "ch-role", text: "Archived" }) : null,
            el("span", { class: "ch-md-dirty", hidden: !isDirty, text: "Unsaved" })),
          el("div", { class: "ch-row", style: { gap: "6px", flexWrap: "wrap" } },
            starBtn(selDoc),
            el("button", { class: "btn", type: "button", title: "Copy direct link to this document", text: "Copy link", on: { click: () => shareDocLink(selDoc) } }),
            el("button", { class: "btn", type: "button", text: "Add to Second Brain", on: { click: () => promoteDoc(selDoc) } }),
            el("a", { class: "btn", href: selDoc.url, download: selDoc.name, target: "_blank", rel: "noopener", text: "Download" }),
            el("button", { class: "btn", type: "button", disabled: !!selDoc.starred, title: selDoc.starred ? "Unstar this document before archiving it" : (selDoc.archived ? "Restore document from archive" : "Archive document"), text: selDoc.archived ? "Restore" : "Archive", on: { click: () => archiveDoc(selDoc, !selDoc.archived) } }),
            canDeleteSel ? el("button", { class: "btn", type: "button", disabled: !!selDoc.starred, title: selDoc.starred ? "Unstar this document before deleting it" : "Delete document", text: "Delete", on: { click: () => deleteDoc(selDoc) } }) : null,
            (!cachedDoc?.binary && !cachedDoc?.error && cachedDoc?.loaded)
              ? el("button", { class: "btn primary", type: "button", disabled: CH.docSaving, text: CH.docSaving ? "Saving…" : "Save (Ctrl+S)", on: { click: () => saveDocEdit(selDoc) } })
              : null)),
        el("div", { class: "ch-sub", text: `${fmtBytes(selDoc.size)} · ${selDoc.mime} · ${profileOf(selDoc.sender).name} · ${rel(toMs(selDoc.at))}` }),
        ...(!cachedDoc
          ? [el("div", { class: "ch-sub", style: { padding: "24px 0" }, text: "Loading document…" })]
          : cachedDoc.error
            ? [el("div", { class: "ch-sub", style: { color: "#f87171", padding: "12px 0" }, text: "Could not load document: " + cachedDoc.error })]
            : cachedDoc.binary
              ? [el("div", { class: "ch-row", style: { padding: "16px 0" } },
                  el("a", { class: "btn primary", href: selDoc.url, target: "_blank", rel: "noopener", text: "Download binary file" }))]
              : [
                  el("div", { class: "ch-md-toolbar" },
                    el("div", { class: "ch-md-fmt" },
                      fmtBtn("H1", "Heading 1", () => prefixLine("# ")),
                      fmtBtn("H2", "Heading 2", () => prefixLine("## ")),
                      fmtBtn("H3", "Heading 3", () => prefixLine("### ")),
                      el("span", { class: "ch-md-sep" }),
                      fmtBtn("B", "Bold", () => wrapSel("**", "**", "bold")),
                      fmtBtn("I", "Italic", () => wrapSel("*", "*", "italic")),
                      fmtBtn("`", "Inline code", () => wrapSel("`", "`", "code")),
                      fmtBtn("```", "Code block", () => wrapSel("\n```\n", "\n```\n", "code")),
                      el("span", { class: "ch-md-sep" }),
                      fmtBtn("• List", "Bullet list", () => prefixLine("- ")),
                      fmtBtn("1. List", "Numbered list", () => prefixLine("1. ")),
                      fmtBtn("[ ] Task", "Checklist item", () => prefixLine("- [ ] ")),
                      fmtBtn("> Quote", "Blockquote", () => prefixLine("> ")),
                      fmtBtn("Link", "Insert link", () => wrapSel("[", "](https://)", "link text"))),
                    el("div", { class: "ch-tabs" },
                      el("button", { class: "ch-tab", type: "button", "aria-pressed": String(mode === "split"), text: "Split", on: { click: () => { CH.docTab = "split"; paintChat(false); } } }),
                      el("button", { class: "ch-tab", type: "button", "aria-pressed": String(mode === "edit"), text: "Edit", on: { click: () => { CH.docTab = "edit"; paintChat(false); } } }),
                      el("button", { class: "ch-tab", type: "button", "aria-pressed": String(mode === "preview"), text: "Preview", on: { click: () => { CH.docTab = "preview"; paintChat(false); } } }))),
                  el("div", { class: "ch-md-panes mode-" + mode },
                    mode !== "preview" ? area : null,
                    mode !== "edit" ? previewBox : null),
                  el("div", { class: "ch-md-status" },
                    statusInfo,
                    el("span", { text: "Tab inserts 2 spaces · Ctrl+S to save" })),
                ])));
  }

  const previewDrawer = selDoc ? el("div", { class: "ch-card ch-task-detail" },
    el("div", { class: "ch-card-head" },
      el("div", { class: "ch-row", style: { minWidth: 0, gap: "6px" } },
        el("strong", { text: selDoc.name, style: { overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" } }),
        selDoc.starred ? el("span", { class: "ch-role ch-doc-star-pill", text: "Starred" }) : null,
        selDoc.archived ? el("span", { class: "ch-role", text: "Archived" }) : null),
      el("div", { class: "ch-row", style: { gap: "6px" } },
        starBtn(selDoc),
        el("button", { class: "btn", type: "button", title: "Copy direct link to this image", text: "Copy link", on: { click: () => shareDocLink(selDoc) } }),
        el("a", { class: "btn", href: selDoc.url, download: selDoc.name, target: "_blank", rel: "noopener", text: "Download" }),
        el("button", { class: "btn", type: "button", disabled: !!selDoc.starred, title: selDoc.starred ? "Unstar this document before archiving it" : (selDoc.archived ? "Restore document from archive" : "Archive document"), text: selDoc.archived ? "Restore" : "Archive", on: { click: () => archiveDoc(selDoc, !selDoc.archived) } }),
        canDeleteSel ? el("button", { class: "btn", type: "button", disabled: !!selDoc.starred, title: selDoc.starred ? "Unstar this document before deleting it" : "Delete document", text: "Delete", on: { click: () => deleteDoc(selDoc) } }) : null,
        el("button", { class: "btn", type: "button", on: { click: closeSelectedDoc } }, svgIcon("close", 14)))),
    el("div", { class: "ch-sub", text: `${fmtBytes(selDoc.size)} · ${selDoc.mime} · ${profileOf(selDoc.sender).name} · ${rel(toMs(selDoc.at))}` }),
    el("img", { src: selDoc.url, alt: selDoc.name, style: { width: "100%", borderRadius: "6px", border: "1px solid var(--line)", objectFit: "contain", maxHeight: "55vh" } })) : null;

  return el("div", { class: "ch-panel ch-tasks-panel" },
    fileInput,
    toolbar,
    el("div", { class: "ch-board-wrap" + (previewDrawer ? " has-detail" : "") }, mainPane, previewDrawer));
}

const BRAIN_COLORS = { architecture: "#ffb347", decisions: "#38bdf8", runbook: "#34d399", specs: "#c084fc", context: "#60a5fa", general: "#fbbf24" };
const BRAIN_3D = { panX: 0, panY: 0, targetPanX: 0, targetPanY: 0, zoom: 1.0, targetZoom: 1.0, hoverKey: "", drag: false, lx: 0, ly: 0, moved: false, raf: 0, sprites: {}, bgCanvas: null, bgW: 0, bgH: 0 };
const SPACE_AUDIO = { ctx: null, master: null, timer: 0, nodes: [] };

function stopSpaceMusic() {
  clearInterval(SPACE_AUDIO.timer);
  SPACE_AUDIO.timer = 0;
  if (SPACE_AUDIO.master && SPACE_AUDIO.ctx) {
    try {
      const now = SPACE_AUDIO.ctx.currentTime;
      SPACE_AUDIO.master.gain.cancelScheduledValues(now);
      SPACE_AUDIO.master.gain.setValueAtTime(SPACE_AUDIO.master.gain.value, now);
      SPACE_AUDIO.master.gain.linearRampToValueAtTime(0.0001, now + 0.6);
    } catch {}
  }
  const nodes = SPACE_AUDIO.nodes.splice(0);
  setTimeout(() => {
    for (const n of nodes) { try { n.stop(); n.disconnect(); } catch {} }
  }, 650);
  CH.memory.musicOn = false;
}

function startSpaceMusic() {
  const AC = window.AudioContext || window.webkitAudioContext;
  if (!AC) { toast("Web Audio not supported in this browser.", "bad"); return; }
  stopSpaceMusic();
  const ctx = SPACE_AUDIO.ctx || new AC();
  SPACE_AUDIO.ctx = ctx;
  if (ctx.state === "suspended") ctx.resume();

  const master = ctx.createGain();
  master.gain.setValueAtTime(0.0001, ctx.currentTime);
  master.gain.linearRampToValueAtTime(0.14, ctx.currentTime + 1.8);
  const filter = ctx.createBiquadFilter();
  filter.type = "lowpass";
  filter.frequency.value = 620;
  const delay = ctx.createDelay(1.0);
  delay.delayTime.value = 0.45;
  const fb = ctx.createGain();
  fb.gain.value = 0.35;
  delay.connect(fb); fb.connect(delay);
  filter.connect(master);
  filter.connect(delay);
  delay.connect(master);
  master.connect(ctx.destination);
  SPACE_AUDIO.master = master;

  // Warm ambient space pad chord (Dmaj9 / Lydian) + slow filter LFO
  const freqs = [146.83, 220.0, 277.18, 329.63, 369.99];
  for (let i = 0; i < freqs.length; i++) {
    const osc = ctx.createOscillator();
    const g = ctx.createGain();
    osc.type = i % 2 === 0 ? "sine" : "triangle";
    osc.frequency.value = freqs[i];
    osc.detune.value = (i - 2) * 5;
    g.gain.value = i === 0 ? 0.28 : 0.12;
    osc.connect(g); g.connect(filter);
    osc.start();
    SPACE_AUDIO.nodes.push(osc);
  }
  const lfo = ctx.createOscillator();
  const lfoGain = ctx.createGain();
  lfo.frequency.value = 0.08;
  lfoGain.gain.value = 280;
  lfo.connect(lfoGain); lfoGain.connect(filter.frequency);
  lfo.start();
  SPACE_AUDIO.nodes.push(lfo);

  // Soft cosmic shimmer notes every 4.5s
  const shimmer = [587.33, 659.25, 739.99, 880.0, 1108.73];
  let step = 0;
  SPACE_AUDIO.timer = setInterval(() => {
    if (!CH.memory.musicOn || !SPACE_AUDIO.ctx || CH.root.hidden || CH.view !== "memory") return;
    const t = ctx.currentTime;
    const o = ctx.createOscillator();
    const og = ctx.createGain();
    o.type = "sine";
    o.frequency.value = shimmer[(step++ * 3) % shimmer.length];
    og.gain.setValueAtTime(0.0001, t);
    og.gain.linearRampToValueAtTime(0.06, t + 0.8);
    og.gain.exponentialRampToValueAtTime(0.0001, t + 4.2);
    o.connect(og); og.connect(delay); og.connect(master);
    o.start(t); o.stop(t + 4.3);
  }, 4500);
  CH.memory.musicOn = true;
}

function _starSprite(color) {
  if (BRAIN_3D.sprites[color]) return BRAIN_3D.sprites[color];
  const c = document.createElement("canvas");
  c.width = c.height = 64;
  const g = c.getContext("2d");
  const grad = g.createRadialGradient(32, 32, 0, 32, 32, 32);
  grad.addColorStop(0, "#ffffff");
  grad.addColorStop(0.18, color);
  grad.addColorStop(0.45, color + "66");
  grad.addColorStop(1, color + "00");
  g.fillStyle = grad;
  g.fillRect(0, 0, 64, 64);
  BRAIN_3D.sprites[color] = c;
  return c;
}

function _memoryLinks(entry, allEntries) {
  return (allEntries || []).filter(other => other.id !== entry.id && (
    (entry.project && other.project && entry.project === other.project) ||
    (entry.tags || []).some(t => (other.tags || []).includes(t))
  ));
}

function _countSections(text) {
  return (s(text).match(/^#{1,4}\s+/gm) || []).length || 1;
}

function _drawHubIcon(ctx, kind, x, y, r, color) {
  ctx.save();
  ctx.translate(x, y);
  ctx.strokeStyle = color;
  ctx.fillStyle = color;
  ctx.lineWidth = 1.6;
  ctx.lineCap = "round";
  ctx.lineJoin = "round";
  const s = r * 0.42;
  ctx.beginPath();
  if (kind === "root") {
    // Folder / Brain center icon
    ctx.moveTo(-s, -s * 0.55); ctx.lineTo(-s * 0.25, -s * 0.55); ctx.lineTo(-s * 0.05, -s * 0.3);
    ctx.lineTo(s, -s * 0.3); ctx.lineTo(s, s * 0.65); ctx.lineTo(-s, s * 0.65); ctx.closePath();
  } else if (kind === "architecture") {
    // Stacked layers
    ctx.moveTo(0, -s); ctx.lineTo(s, -s * 0.35); ctx.lineTo(0, s * 0.3); ctx.lineTo(-s, -s * 0.35); ctx.closePath();
    ctx.moveTo(-s, s * 0.15); ctx.lineTo(0, s * 0.75); ctx.lineTo(s, s * 0.15);
  } else if (kind === "decisions") {
    // Compass / diamond
    ctx.moveTo(0, -s); ctx.lineTo(s * 0.85, 0); ctx.lineTo(0, s); ctx.lineTo(-s * 0.85, 0); ctx.closePath();
  } else if (kind === "runbook") {
    // Terminal / gear check
    ctx.rect(-s, -s * 0.75, s * 2, s * 1.5);
    ctx.moveTo(-s * 0.45, -s * 0.15); ctx.lineTo(-s * 0.1, s * 0.15); ctx.lineTo(-s * 0.45, s * 0.45);
    ctx.moveTo(s * 0.05, s * 0.45); ctx.lineTo(s * 0.5, s * 0.45);
  } else if (kind === "specs") {
    // Document lines
    ctx.rect(-s * 0.75, -s, s * 1.5, s * 2);
    ctx.moveTo(-s * 0.4, -s * 0.35); ctx.lineTo(s * 0.4, -s * 0.35);
    ctx.moveTo(-s * 0.4, s * 0.1); ctx.lineTo(s * 0.4, s * 0.1);
    ctx.moveTo(-s * 0.4, s * 0.55); ctx.lineTo(s * 0.15, s * 0.55);
  } else if (kind === "context") {
    // Magnifying glass / research
    ctx.arc(-s * 0.15, -s * 0.15, s * 0.65, 0, Math.PI * 2);
    ctx.moveTo(s * 0.32, s * 0.32); ctx.lineTo(s * 0.9, s * 0.9);
  } else {
    // Star / node
    ctx.arc(0, 0, s * 0.6, 0, Math.PI * 2);
    ctx.moveTo(0, -s); ctx.lineTo(0, -s * 0.75);
    ctx.moveTo(0, s * 0.75); ctx.lineTo(0, s);
    ctx.moveTo(-s, 0); ctx.lineTo(-s * 0.75, 0);
    ctx.moveTo(s * 0.75, 0); ctx.lineTo(s, 0);
  }
  ctx.stroke();
  ctx.restore();
}

function _wrapLabel(text, maxChars) {
  const words = s(text).trim().split(/\s+/);
  const lines = [];
  let cur = "";
  for (const w of words) {
    if (!cur) cur = w;
    else if (cur.length + 1 + w.length <= maxChars) cur += " " + w;
    else { lines.push(cur); cur = w; if (lines.length >= 2) break; }
  }
  if (cur && lines.length < 2) lines.push(cur);
  if (lines.length === 2 && lines[1].length > maxChars) lines[1] = lines[1].slice(0, maxChars - 1) + "…";
  return lines;
}

function mountGalaxyCanvas(canvas, tooltip, entries, selectedId, onPick, onClear) {
  cancelAnimationFrame(BRAIN_3D.raf);
  const ctx = canvas.getContext("2d");
  if (!ctx) return;

  // Group entries by category into radial hubs around the central Second Brain hub
  const byCat = {};
  for (const e of entries) {
    const c = s(e.category) || "general";
    if (!byCat[c]) byCat[c] = [];
    byCat[c].push(e);
  }
  const catNames = Object.keys(byCat).sort((a, b) => byCat[b].length - byCat[a].length);
  const hubs = [];
  const docNodes = [];
  const docById = {};
  const catCount = Math.max(1, catNames.length);
  const hubRingR = Math.max(210, 175 + catCount * 16);

  catNames.forEach((cat, ci) => {
    const baseAngle = -Math.PI / 2 + (ci / catCount) * Math.PI * 2;
    const hx = Math.cos(baseAngle) * hubRingR;
    const hy = Math.sin(baseAngle) * hubRingR;
    const color = BRAIN_COLORS[cat] || BRAIN_COLORS.general;
    const hub = {
      key: "cat:" + cat, kind: "hub", cat, label: cat[0].toUpperCase() + cat.slice(1),
      count: byCat[cat].length, x: hx, y: hy, r: 28, color, sprite: _starSprite(color), angle: baseAngle,
    };
    hubs.push(hub);

    const items = byCat[cat];
    const spread = Math.min(Math.PI * 0.95, Math.max(0.45, items.length * 0.24));
    items.forEach((e, idx) => {
      const t = items.length === 1 ? 0 : (idx / (items.length - 1)) - 0.5;
      const a = baseAngle + t * spread;
      const spokeR = items.length > 5 ? (idx % 2 === 0 ? 115 : 172) : 122;
      const dx = hx + Math.cos(a) * spokeR;
      const dy = hy + Math.sin(a) * spokeR;
      const node = {
        key: "doc:" + e.id, kind: "doc", e, hub, x: dx, y: dy,
        r: e.pinned ? 8.5 : 6.5, color, sprite: _starSprite(color),
        angle: a, lines: _wrapLabel(e.title, 20),
        conns: _memoryLinks(e, entries).length, sections: _countSections(e.content),
      };
      docNodes.push(node);
      docById[e.id] = node;
    });
  });

  // Cross-links between docs (shared project or tags)
  const crossEdges = [];
  for (let i = 0; i < docNodes.length; i++) {
    for (let j = i + 1; j < docNodes.length; j++) {
      const a = docNodes[i].e, b = docNodes[j].e;
      if (a.category === b.category) continue;
      const sharedProj = a.project && b.project && a.project === b.project;
      const sharedTag = (a.tags || []).some(t => (b.tags || []).includes(t));
      if (sharedProj || sharedTag) crossEdges.push([docNodes[i], docNodes[j]]);
    }
  }

  function ensureBg(w, h) {
    if (BRAIN_3D.bgCanvas && BRAIN_3D.bgW === w && BRAIN_3D.bgH === h) return BRAIN_3D.bgCanvas;
    const bgc = document.createElement("canvas");
    bgc.width = w; bgc.height = h;
    const g = bgc.getContext("2d");
    g.fillStyle = "#020409";
    g.fillRect(0, 0, w, h);
    const neb = g.createRadialGradient(w * 0.5, h * 0.5, 20, w * 0.5, h * 0.5, Math.max(w, h) * 0.6);
    neb.addColorStop(0, "rgba(38, 82, 168, 0.14)");
    neb.addColorStop(0.55, "rgba(18, 32, 68, 0.06)");
    neb.addColorStop(1, "rgba(2, 4, 9, 0)");
    g.fillStyle = neb;
    g.fillRect(0, 0, w, h);
    BRAIN_3D.bgCanvas = bgc; BRAIN_3D.bgW = w; BRAIN_3D.bgH = h;
    return bgc;
  }

  function scheduleDraw() {
    if (!BRAIN_3D.raf) BRAIN_3D.raf = requestAnimationFrame(draw);
  }

  function draw() {
    BRAIN_3D.raf = 0;
    if (!canvas.isConnected) return;

    const dz = BRAIN_3D.targetZoom - BRAIN_3D.zoom;
    const dpx = BRAIN_3D.targetPanX - BRAIN_3D.panX;
    const dpy = BRAIN_3D.targetPanY - BRAIN_3D.panY;
    const moving = Math.abs(dz) > 0.001 || Math.abs(dpx) > 0.25 || Math.abs(dpy) > 0.25;
    if (moving) {
      BRAIN_3D.zoom += dz * 0.28;
      BRAIN_3D.panX += dpx * 0.28;
      BRAIN_3D.panY += dpy * 0.28;
    } else {
      BRAIN_3D.zoom = BRAIN_3D.targetZoom;
      BRAIN_3D.panX = BRAIN_3D.targetPanX;
      BRAIN_3D.panY = BRAIN_3D.targetPanY;
    }

    const dpr = Math.min(2, window.devicePixelRatio || 1);
    const w = canvas.clientWidth || 960, h = canvas.clientHeight || 560;
    const cw = Math.round(w * dpr), ch = Math.round(h * dpr);
    if (canvas.width !== cw || canvas.height !== ch) { canvas.width = cw; canvas.height = ch; }
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.drawImage(ensureBg(Math.round(w), Math.round(h)), 0, 0, w, h);

    const z = BRAIN_3D.zoom;
    const cx = w / 2 + BRAIN_3D.panX;
    const cy = h / 2 + BRAIN_3D.panY;

    ctx.save();
    ctx.translate(cx, cy);
    ctx.scale(z, z);

    // 1. Subtle ring web connecting adjacent category hubs
    if (hubs.length > 2) {
      ctx.strokeStyle = "rgba(130, 165, 225, 0.14)";
      ctx.lineWidth = 1 / Math.sqrt(z);
      ctx.beginPath();
      for (let i = 0; i < hubs.length; i++) {
        const a = hubs[i], b = hubs[(i + 1) % hubs.length];
        ctx.moveTo(a.x, a.y); ctx.lineTo(b.x, b.y);
      }
      ctx.stroke();
    }

    // 2. Spokes from center to category hubs
    ctx.strokeStyle = "rgba(120, 165, 240, 0.28)";
    ctx.lineWidth = 1.2 / Math.sqrt(z);
    ctx.beginPath();
    for (const hNode of hubs) { ctx.moveTo(0, 0); ctx.lineTo(hNode.x, hNode.y); }
    ctx.stroke();

    // 3. Cross-links between related docs
    const actCross = [];
    ctx.strokeStyle = "rgba(140, 170, 220, 0.08)";
    ctx.lineWidth = 0.8 / Math.sqrt(z);
    ctx.beginPath();
    for (const pair of crossEdges) {
      const [a, b] = pair;
      if (a.e.id === selectedId || b.e.id === selectedId || a.key === BRAIN_3D.hoverKey || b.key === BRAIN_3D.hoverKey) {
        actCross.push(pair);
      } else {
        ctx.moveTo(a.x, a.y); ctx.lineTo(b.x, b.y);
      }
    }
    ctx.stroke();
    if (actCross.length) {
      ctx.strokeStyle = "rgba(255, 204, 112, 0.55)";
      ctx.lineWidth = 1.3 / Math.sqrt(z);
      ctx.beginPath();
      for (const [a, b] of actCross) { ctx.moveTo(a.x, a.y); ctx.lineTo(b.x, b.y); }
      ctx.stroke();
    }

    // 4. Spokes from category hubs to doc nodes
    for (const d of docNodes) {
      const act = d.e.id === selectedId || d.key === BRAIN_3D.hoverKey || d.hub.key === BRAIN_3D.hoverKey;
      ctx.strokeStyle = act ? d.color : "rgba(155, 180, 220, 0.22)";
      ctx.lineWidth = (act ? 1.5 : 0.9) / Math.sqrt(z);
      ctx.beginPath(); ctx.moveTo(d.hub.x, d.hub.y); ctx.lineTo(d.x, d.y); ctx.stroke();
    }

    // 5. Center Hub ("Second Brain")
    const rootSprite = _starSprite("#4f8ef7");
    ctx.globalCompositeOperation = "lighter";
    ctx.drawImage(rootSprite, -88, -88, 176, 176);
    ctx.globalCompositeOperation = "source-over";
    ctx.fillStyle = "#081226";
    ctx.strokeStyle = "#60a5fa";
    ctx.lineWidth = 2.2;
    ctx.beginPath(); ctx.arc(0, 0, 44, 0, Math.PI * 2); ctx.fill(); ctx.stroke();
    _drawHubIcon(ctx, "root", 0, -7, 36, "#93c5fd");
    ctx.fillStyle = "#f0f6fc";
    ctx.font = "600 12px system-ui, -apple-system, sans-serif";
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    ctx.fillText("Second Brain", 0, 20);

    // 6. Category Hubs
    for (const hNode of hubs) {
      const isHov = BRAIN_3D.hoverKey === hNode.key;
      ctx.globalCompositeOperation = "lighter";
      const glowR = isHov ? 68 : 54;
      ctx.drawImage(hNode.sprite, hNode.x - glowR, hNode.y - glowR, glowR * 2, glowR * 2);
      ctx.globalCompositeOperation = "source-over";
      ctx.fillStyle = "#060b16";
      ctx.strokeStyle = hNode.color;
      ctx.lineWidth = isHov ? 2.6 : 1.8;
      ctx.beginPath(); ctx.arc(hNode.x, hNode.y, hNode.r, 0, Math.PI * 2); ctx.fill(); ctx.stroke();
      _drawHubIcon(ctx, hNode.cat, hNode.x, hNode.y - 3, hNode.r * 0.95, hNode.color);
      ctx.fillStyle = "#e2ecf8";
      ctx.font = "600 11px system-ui, -apple-system, sans-serif";
      ctx.textAlign = "center";
      ctx.textBaseline = "top";
      ctx.fillText(`${hNode.label} (${hNode.count})`, hNode.x, hNode.y + hNode.r + 6);
    }

    // 7. Doc Leaf Nodes + Labels
    ctx.font = "500 11px system-ui, -apple-system, sans-serif";
    const showLabels = z >= 0.42;
    for (const d of docNodes) {
      const isSel = d.e.id === selectedId, isHov = d.key === BRAIN_3D.hoverKey;
      const nr = d.r * (isSel || isHov ? 1.35 : 1);
      ctx.globalCompositeOperation = "lighter";
      ctx.drawImage(d.sprite, d.x - nr * 2.8, d.y - nr * 2.8, nr * 5.6, nr * 5.6);
      ctx.globalCompositeOperation = "source-over";
      ctx.fillStyle = isSel ? d.color : "#070c17";
      ctx.strokeStyle = isSel || isHov ? "#ffffff" : d.color;
      ctx.lineWidth = isSel || isHov ? 2 : 1.5;
      ctx.beginPath(); ctx.arc(d.x, d.y, nr, 0, Math.PI * 2); ctx.fill(); ctx.stroke();

      if (showLabels || isSel || isHov) {
        const cosA = Math.cos(d.angle), sinA = Math.sin(d.angle);
        ctx.fillStyle = isSel || isHov ? "#ffffff" : "#cbd8ec";
        ctx.textAlign = cosA > 0.25 ? "left" : (cosA < -0.25 ? "right" : "center");
        ctx.textBaseline = sinA > 0.45 ? "top" : (sinA < -0.45 ? "bottom" : "middle");
        const off = nr + 6;
        const lx = d.x + cosA * off;
        const ly = d.y + sinA * off;
        const lineH = 13;
        d.lines.forEach((ln, li) => {
          const yOff = d.lines.length > 1 ? (sinA < -0.45 ? (li - 1) * lineH : li * lineH) : 0;
          ctx.fillText(ln, lx, ly + yOff);
        });
      }
    }

    ctx.restore();
    if (moving) scheduleDraw();
  }

  let cachedRect = null;
  const activePts = new Map();
  let lastPinchDist = 0;
  if (window.innerWidth <= 640 && BRAIN_3D.zoom === 1.0 && BRAIN_3D.targetZoom === 1.0 && BRAIN_3D.panX === 0 && BRAIN_3D.panY === 0) {
    BRAIN_3D.zoom = BRAIN_3D.targetZoom = 0.62;
  }
  function hitTest(ev) {
    const rect = cachedRect || canvas.getBoundingClientRect();
    const mx = ev.clientX - rect.left, my = ev.clientY - rect.top;
    const wx = (mx - rect.width / 2 - BRAIN_3D.panX) / BRAIN_3D.zoom;
    const wy = (my - rect.height / 2 - BRAIN_3D.panY) / BRAIN_3D.zoom;
    const hitR = 22 / BRAIN_3D.zoom;
    let best = null, bestD = hitR;
    for (const d of docNodes) {
      const dist = Math.hypot(d.x - wx, d.y - wy);
      if (dist < bestD) { bestD = dist; best = d; }
    }
    if (!best) {
      for (const hNode of hubs) {
        const dist = Math.hypot(hNode.x - wx, hNode.y - wy);
        if (dist < hNode.r + 8) { best = hNode; break; }
      }
    }
    return { best, mx, my, rect };
  }

  canvas.onpointerdown = ev => {
    activePts.set(ev.pointerId, { x: ev.clientX, y: ev.clientY });
    cachedRect = canvas.getBoundingClientRect();
    canvas.setPointerCapture(ev.pointerId);
    if (activePts.size === 1) {
      BRAIN_3D.drag = true; BRAIN_3D.moved = false;
      BRAIN_3D.lx = ev.clientX; BRAIN_3D.ly = ev.clientY;
    } else if (activePts.size === 2) {
      BRAIN_3D.drag = false; BRAIN_3D.moved = true;
      const [p1, p2] = [...activePts.values()];
      lastPinchDist = Math.hypot(p2.x - p1.x, p2.y - p1.y);
    }
  };
  canvas.onpointermove = ev => {
    if (activePts.has(ev.pointerId)) activePts.set(ev.pointerId, { x: ev.clientX, y: ev.clientY });
    if (activePts.size === 2) {
      const [p1, p2] = [...activePts.values()];
      const dist = Math.hypot(p2.x - p1.x, p2.y - p1.y);
      if (lastPinchDist > 0 && dist > 0) {
        const rect = cachedRect || canvas.getBoundingClientRect();
        const mx = (p1.x + p2.x) / 2 - rect.left - rect.width / 2;
        const my = (p1.y + p2.y) / 2 - rect.top - rect.height / 2;
        const nextZ = Math.max(0.15, Math.min(8.0, BRAIN_3D.targetZoom * (dist / lastPinchDist)));
        const ratio = nextZ / BRAIN_3D.targetZoom;
        BRAIN_3D.panX = BRAIN_3D.targetPanX = mx - (mx - BRAIN_3D.targetPanX) * ratio;
        BRAIN_3D.panY = BRAIN_3D.targetPanY = my - (my - BRAIN_3D.targetPanY) * ratio;
        BRAIN_3D.zoom = BRAIN_3D.targetZoom = nextZ;
        scheduleDraw();
      }
      lastPinchDist = dist;
      tooltip.hidden = true;
      return;
    }
    if (BRAIN_3D.drag) {
      const dx = ev.clientX - BRAIN_3D.lx, dy = ev.clientY - BRAIN_3D.ly;
      if (Math.abs(dx) + Math.abs(dy) > 3) BRAIN_3D.moved = true;
      BRAIN_3D.panX += dx; BRAIN_3D.targetPanX = BRAIN_3D.panX;
      BRAIN_3D.panY += dy; BRAIN_3D.targetPanY = BRAIN_3D.panY;
      BRAIN_3D.lx = ev.clientX; BRAIN_3D.ly = ev.clientY;
      tooltip.hidden = true;
      scheduleDraw();
      return;
    }
    const { best, mx, my, rect } = hitTest(ev);
    const nextKey = best ? best.key : "";
    const changed = nextKey !== BRAIN_3D.hoverKey;
    BRAIN_3D.hoverKey = nextKey;
    if (changed) {
      canvas.style.cursor = best ? "pointer" : "grab";
      scheduleDraw();
    }
    if (best && best.kind === "doc") {
      tooltip.hidden = false;
      tooltip.style.left = Math.min(rect.width - 230, mx + 14) + "px";
      tooltip.style.top = Math.max(10, my - 18) + "px";
      if (changed) {
        put(tooltip,
          el("strong", { text: best.e.title }),
          el("span", { text: `${best.e.project || best.e.category} · ${best.sections} sections · ${best.conns} connections` })
        );
      }
    } else if (changed) {
      tooltip.hidden = true;
    }
  };
  canvas.onpointerenter = () => { cachedRect = canvas.getBoundingClientRect(); };
  canvas.onpointerleave = () => { cachedRect = null; if (BRAIN_3D.hoverKey) { BRAIN_3D.hoverKey = ""; scheduleDraw(); } tooltip.hidden = true; };
  canvas.onpointercancel = ev => { activePts.delete(ev.pointerId); lastPinchDist = 0; BRAIN_3D.drag = false; };
  canvas.onpointerup = ev => {
    activePts.delete(ev.pointerId);
    if (activePts.size < 2) lastPinchDist = 0;
    const wasMoved = BRAIN_3D.moved;
    BRAIN_3D.drag = false;
    try { canvas.releasePointerCapture(ev.pointerId); } catch {}
    if (!wasMoved && activePts.size === 0) {
      const { best } = hitTest(ev);
      if (best && best.kind === "doc") {
        onPick(best.e.id);
      } else if (best && best.kind === "hub") {
        // Focus/zoom onto this category hub
        BRAIN_3D.targetZoom = 1.35;
        BRAIN_3D.targetPanX = -best.x * 1.35;
        BRAIN_3D.targetPanY = -best.y * 1.35;
        scheduleDraw();
      } else if (onClear) {
        onClear();
      }
    }
  };
  canvas.ondblclick = () => {
    BRAIN_3D.targetZoom = 1.0; BRAIN_3D.targetPanX = 0; BRAIN_3D.targetPanY = 0;
    scheduleDraw();
  };
  canvas.onwheel = ev => {
    ev.preventDefault();
    const rect = cachedRect || canvas.getBoundingClientRect();
    const mx = ev.clientX - rect.left - rect.width / 2;
    const my = ev.clientY - rect.top - rect.height / 2;
    const factor = ev.deltaY > 0 ? 0.85 : 1.18;
    const nextZ = Math.max(0.15, Math.min(8.0, BRAIN_3D.targetZoom * factor));
    const ratio = nextZ / BRAIN_3D.targetZoom;
    BRAIN_3D.targetPanX = mx - (mx - BRAIN_3D.targetPanX) * ratio;
    BRAIN_3D.targetPanY = my - (my - BRAIN_3D.targetPanY) * ratio;
    BRAIN_3D.targetZoom = nextZ;
    scheduleDraw();
  };
  scheduleDraw();
}

function paintMemoryBrain() {
  const M = CH.memory;
  const uploadInput = el("input", { type: "file", multiple: true, style: { display: "none" }, on: { change: async e => {
    const files = [...(e.currentTarget.files || [])];
    e.currentTarget.value = "";
    await uploadBrainFiles(files);
  } } });

  const q = M.query.trim().toLowerCase();
  const filtered = (M.entries || []).filter(e => {
    if (M.filterCat === "pinned" && !e.pinned) return false;
    if (M.filterCat !== "all" && M.filterCat !== "pinned" && s(e.category) !== M.filterCat) return false;
    if (M.filterProj && s(e.project) !== M.filterProj) return false;
    if (q) {
      const hay = [e.title, e.content, e.category, e.project, ...(e.tags || [])].join("\n").toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });

  const selected = filtered.find(e => e.id === M.selectedId) || M.entries.find(e => e.id === M.selectedId) || filtered[0] || null;
  if (selected && M.selectedId !== selected.id && !M.editing) M.selectedId = selected.id;

  const isReviewMap = M.mode === "reviewmap";
  const toolbar = el("div", { class: "ch-row", style: { justifyContent: "space-between" } },
    el("div", { class: "ch-row" },
      el("h3", { style: { margin: 0, fontSize: "15px", display: "inline-flex", alignItems: "center", gap: "6px" } }, iconLabel("brain", isReviewMap ? "Second Brain · Reviewer Map" : `Second Brain (${filtered.length})`)),
      !isReviewMap ? el("input", { type: "search", placeholder: "Search memories, specs, tags…", value: M.query, style: { padding: "5px 9px", minWidth: "220px" },
        on: { input: e => { M.query = e.currentTarget.value; paintChat(false); } } }) : null,
      !isReviewMap && M.projects.length ? el("select", { "aria-label": "Filter by project", value: M.filterProj, on: { change: e => { M.filterProj = e.currentTarget.value; paintChat(false); } } },
        el("option", { value: "", text: "All projects" }),
        ...M.projects.map(p => el("option", { value: p, text: p, selected: M.filterProj === p }))) : null),
    el("div", { class: "ch-row" },
      el("div", { class: "ch-tabs" },
        el("button", { class: "ch-tab", type: "button", "aria-pressed": String(M.mode !== "list" && M.mode !== "reviewmap"), on: { click: () => { M.mode = "galaxy"; paintChat(false); } } }, iconLabel("orbit", "Mind Map")),
        el("button", { class: "ch-tab", type: "button", "aria-pressed": String(M.mode === "reviewmap"), on: { click: () => { M.mode = "reviewmap"; paintChat(false); } } }, iconLabel("brain", "Reviewer Map")),
        el("button", { class: "ch-tab", type: "button", "aria-pressed": String(M.mode === "list"), on: { click: () => { M.mode = "list"; M.drawerOpen = true; paintChat(false); } } }, iconLabel("list", "List"))),
      !isReviewMap ? el("button", { class: "btn" + (M.musicOn ? " primary" : ""), type: "button", title: "Toggle calm ambient space music", on: { click: () => {
        if (M.musicOn) stopSpaceMusic();
        else startSpaceMusic();
        paintChat(false);
      } } }, iconLabel("music", M.musicOn ? "Space Music ON" : "Space Music")) : null,
      !isReviewMap ? el("button", { class: "btn", type: "button", title: "Import uploaded docs from Docs Vault into Second Brain", on: { click: async () => {
        try {
          const res = await apiChatMemorySave({ action: "sync_docs" });
          await apiChatMemoryLoad();
          toast(res.imported ? `Imported ${res.imported} doc(s) from Docs Vault.` : "All Docs Vault files are already in Second Brain.", "ok");
          paintChat(false);
        } catch (err) { toast("Sync failed: " + plain(err.message) + ".", "bad"); }
      } } }, iconLabel("sync", "Sync Docs")) : null,
      !isReviewMap ? el("button", { class: "btn", type: "button", disabled: CH.uploading, on: { click: () => uploadInput.click() } }, iconLabel("upload", CH.uploading ? "Uploading…" : "Upload doc")) : null,
      !isReviewMap ? el("button", { class: "btn primary", type: "button", on: { click: () => {
        M.editing = { id: null, title: "", category: M.filterCat !== "all" && M.filterCat !== "pinned" ? M.filterCat : "context", project: M.filterProj || "", tags: "", content: "", pinned: false };
        M.drawerOpen = true;
        paintChat(false);
      } } }, iconLabel("plus", "New memory")) : null));

  if (isReviewMap) {
    const graphNodes = typeof lpGraph === "function" ? lpGraph().filter(Boolean) : [el("p", { class: "hint", text: "Reviewer Map unavailable." })];
    return el("div", { class: "ch-panel" }, toolbar, ...graphNodes);
  }

  const catTabs = el("div", { class: "ch-tabs", style: { alignSelf: "flex-start", flexWrap: "wrap" } },
    ...[["all", "All"], ["pinned", "Pinned"], ...M.categories.map(c => [c, c[0].toUpperCase() + c.slice(1)])].map(([k, lbl]) =>
      el("button", { class: "ch-tab", type: "button", "aria-pressed": String(M.filterCat === k), text: lbl, on: { click: () => { M.filterCat = k; paintChat(false); } } })));

  let leftPane;
  if (M.mode !== "list") {
    const canvas = el("canvas", { class: "ch-galaxy-canvas" });
    const tooltip = el("div", { class: "ch-galaxy-tip", hidden: true });
    const topicCounts = {};
    for (const e of (M.entries || [])) topicCounts[e.category || "general"] = (topicCounts[e.category || "general"] || 0) + 1;
    const legend = el("div", { class: "ch-topics-card" },
      el("div", { class: "ch-topics-head", text: "TOPICS" }),
      ...Object.entries(topicCounts).sort((a, b) => b[1] - a[1]).map(([cat, count]) =>
        el("button", { class: "ch-topic-row", type: "button", "aria-pressed": String(M.filterCat === cat),
          on: { click: () => { M.filterCat = M.filterCat === cat ? "all" : cat; paintChat(false); } } },
          el("span", { class: "ch-topic-dot", style: { background: BRAIN_COLORS[cat] || BRAIN_COLORS.general, boxShadow: `0 0 8px ${BRAIN_COLORS[cat] || BRAIN_COLORS.general}` } }),
          el("span", { class: "ch-topic-name", text: cat[0].toUpperCase() + cat.slice(1) }),
          el("span", { class: "ch-topic-cnt", text: String(count) }))));
    leftPane = el("div", { class: "ch-galaxy-wrap" },
      canvas, tooltip, legend,
      el("div", { class: "ch-galaxy-hud", text: "Drag to pan · Scroll to zoom · Click hub to focus · Click node to read · Double-click to reset" }));
    setTimeout(() => mountGalaxyCanvas(canvas, tooltip, filtered, M.drawerOpen && selected ? selected.id : 0,
      id => { M.editing = null; M.selectedId = id; M.drawerOpen = true; paintChat(false); },
      () => { if (M.drawerOpen) { M.drawerOpen = false; paintChat(false); } }
    ), 0);
  } else {
    leftPane = el("div", { class: "ch-brain-list" },
      ...(filtered.length ? filtered.map(e =>
        el("button", { class: "ch-brain-item", type: "button", "aria-current": String(selected && selected.id === e.id && !M.editing),
          on: { click: () => { M.editing = null; M.selectedId = e.id; M.drawerOpen = true; paintChat(false); } } },
          el("div", { class: "ch-row", style: { justifyContent: "space-between", width: "100%" } },
            el("strong", { style: { fontSize: "13px", overflowWrap: "anywhere", textAlign: "left", display: "inline-flex", alignItems: "center", gap: "5px" } }, e.pinned ? svgIcon("pin", 12) : null, e.title),
            el("span", { class: "ch-row-key", text: `#${e.id}` })),
          el("div", { class: "ch-row-meta" },
            el("span", { class: "ch-tag", text: e.category }),
            e.project ? el("span", { class: "ch-tag", text: e.project }) : null,
            (e.docs && e.docs.length) ? el("span", { text: `${e.docs.length} file` }) : null,
            el("span", { text: `${profileOf(e.updated_by || e.created_by).name} · ${rel(toMs(e.updated_at))}` }))))
        : [el("div", { class: "ch-empty", text: "No memory notes yet. Create one or drop/upload a doc!" })]));
  }

  let detailPane;
  if (M.editing) {
    const ed = M.editing;
    detailPane = el("form", { class: "ch-brain-view", on: { submit: async ev => {
      ev.preventDefault();
      const f = ev.currentTarget;
      try {
        const res = await apiChatMemorySave({
          action: ed.id ? "update" : "create",
          id: ed.id || undefined,
          title: f.title.value,
          category: f.category.value,
          project: f.project.value,
          tags: f.tags.value,
          pinned: f.pinned.checked,
          content: f.content.value,
        });
        M.editing = null;
        await apiChatMemoryLoad();
        if (res.entry) M.selectedId = res.entry.id;
        toast("Memory saved.", "ok");
        paintChat(false);
      } catch (err) { toast("Save failed: " + plain(err.message) + ".", "bad"); }
    } } },
      el("div", { class: "ch-row", style: { justifyContent: "space-between" } },
        el("strong", { text: ed.id ? `Edit memory #${ed.id}` : "New Second Brain memory" }),
        el("button", { class: "btn", type: "button", text: "Cancel", on: { click: () => { M.editing = null; paintChat(false); } } })),
      el("input", { name: "title", type: "text", required: true, maxlength: 160, placeholder: "Memory title (e.g. ABI v7.645 Notes or VPS Runbook)", value: ed.title, style: { padding: "7px 10px" } }),
      el("div", { class: "ch-row" },
        el("select", { name: "category", value: ed.category },
          ...M.categories.map(c => el("option", { value: c, text: c, selected: ed.category === c }))),
        el("input", { name: "project", type: "text", maxlength: 60, placeholder: "Project (e.g. example-tools)", value: ed.project, style: { padding: "6px 9px", flex: 1, minWidth: "140px" } }),
        el("input", { name: "tags", type: "text", placeholder: "Tags (comma-separated)", value: ed.tags, style: { padding: "6px 9px", flex: 1, minWidth: "160px" } }),
        el("label", { style: { display: "inline-flex", alignItems: "center", gap: "5px", fontSize: "12.5px" } },
          el("input", { name: "pinned", type: "checkbox", checked: !!ed.pinned }), "Pin")),
      el("textarea", { name: "content", rows: 14, placeholder: "Write Markdown context, decisions, commands, specs…", value: ed.content,
        style: { width: "100%", boxSizing: "border-box", padding: "9px 11px", font: "13px/1.5 var(--mono)", border: "1px solid var(--line)", borderRadius: "6px", background: "var(--bg,var(--surface))", color: "inherit", resize: "vertical", minHeight: "240px" } }),
      el("div", { class: "ch-row", style: { justifyContent: "flex-end" } },
        el("button", { class: "btn primary", type: "submit", text: "Save to Second Brain" })));
  } else if (selected && (M.mode === "list" || M.drawerOpen)) {
    const isHtmlDoc = /\.html?$/i.test(s(selected.title)) || /^\s*<!doctype html/i.test(s(selected.content));
    const htmlAtt = (selected.docs || []).find(a => /\.html?$/i.test(s(a.name)));
    detailPane = el("div", { class: "ch-brain-view" },
      el("div", { class: "ch-row", style: { justifyContent: "space-between", alignItems: "flex-start" } },
        el("div", null,
          el("h3", { style: { margin: "0 0 4px", fontSize: "17px", display: "flex", alignItems: "center", gap: "6px" } }, selected.pinned ? svgIcon("pin", 15) : null, selected.title),
          el("div", { class: "ch-row-meta" },
            el("span", { class: "ch-tag", text: selected.category }),
            selected.project ? el("span", { class: "ch-tag", text: selected.project }) : null,
            ...(selected.tags || []).map(t => el("span", { class: "ch-tag", text: "#" + t })),
            el("span", { text: `v${selected.version || 1} · Updated by ${profileOf(selected.updated_by || selected.created_by).name} · ${rel(toMs(selected.updated_at))}` }))),
        el("div", { class: "ch-row" },
          el("button", { class: "btn", type: "button", text: selected.pinned ? "Unpin" : "Pin", on: { click: async () => {
            try { await apiChatMemorySave({ action: "pin", id: selected.id, pinned: !selected.pinned }); await apiChatMemoryLoad(); paintChat(false); }
            catch (err) { toast("Pin failed: " + plain(err.message) + ".", "bad"); }
          } } }),
          el("button", { class: "btn", type: "button", text: "Edit", on: { click: () => {
            M.editing = { id: selected.id, title: selected.title, category: selected.category, project: selected.project || "", tags: (selected.tags || []).join(", "), content: selected.content || "", pinned: !!selected.pinned };
            paintChat(false);
          } } }),
          el("button", { class: "btn", type: "button", text: "Share to chat", on: { click: async () => {
            try {
              await apiChatPost({ channel: CH.channel, text: `**Second Brain #${selected.id}: ${selected.title}** (${selected.category}${selected.project ? " · " + selected.project : ""})\n${s(selected.content).slice(0, 500)}${s(selected.content).length > 500 ? "…" : ""}` });
              CH.view = "chat";
              toast("Shared to #" + CH.channel, "ok");
              await loadChat(false);
            } catch (err) { toast("Share failed: " + plain(err.message) + ".", "bad"); }
          } } }),
          el("button", { class: "btn", type: "button", text: "Delete", on: { click: async () => {
            try { await apiChatMemorySave({ action: "delete", id: selected.id }); M.selectedId = 0; M.drawerOpen = false; await apiChatMemoryLoad(); paintChat(false); }
            catch (err) { toast("Delete failed: " + plain(err.message) + ".", "bad"); }
          } } }),
          M.mode !== "list" ? el("button", { class: "btn", type: "button", title: "Close reader", on: { click: () => { M.drawerOpen = false; paintChat(false); } } }, svgIcon("close", 14)) : null)),
      isHtmlDoc && htmlAtt
        ? el("div", { class: "ch-connect" },
            el("div", { class: "ch-row", style: { justifyContent: "space-between" } },
              el("span", { class: "ch-sub", text: "Interactive HTML document attached." }),
              el("a", { class: "btn primary", href: htmlAtt.url, target: "_blank", rel: "noopener", text: "Open HTML view" })))
        : renderChatBody(selected.content || "*Empty memory note.*"),
      (selected.docs && selected.docs.length) ? el("div", { class: "ch-atts" }, ...selected.docs.map(a => {
        const isImg = /^image\/(png|jpeg|webp|gif)$/i.test(s(a.mime));
        return isImg
          ? el("a", { href: a.url, target: "_blank", rel: "noopener" }, el("img", { class: "ch-att-img", src: a.url, alt: a.name, loading: "lazy" }))
          : el("a", { class: "ch-att-file", href: a.url, target: "_blank", rel: "noopener", download: a.name }, iconLabel("file", `${a.name} (${fmtBytes(a.size || 0)})`));
      })) : null,
      (() => {
        const links = _memoryLinks(selected, M.entries);
        if (!links.length) return null;
        return el("div", { class: "ch-connect", style: { marginTop: "8px" } },
          el("strong", { style: { fontSize: "12.5px" }, text: `Connected Memories (${links.length})` }),
          el("div", { class: "ch-row", style: { marginTop: "6px" } }, ...links.slice(0, 8).map(l =>
            el("button", { class: "btn", type: "button", style: { fontSize: "12px", padding: "3px 8px" }, text: l.title,
              on: { click: () => { M.selectedId = l.id; M.drawerOpen = true; paintChat(false); } } }))));
      })());
  } else {
    detailPane = null;
  }

  const stage = M.mode !== "list"
    ? el("div", { class: "ch-galaxy-stage" }, leftPane, detailPane ? el("div", { class: "ch-brain-drawer" }, detailPane) : null)
    : el("div", { class: "ch-brain-layout" }, leftPane, detailPane);

  return el("div", { class: "ch-panel", on: {
    dragover: e => { e.preventDefault(); },
    drop: async e => {
      e.preventDefault();
      const files = [...(e.dataTransfer?.files || [])];
      if (files.length) await uploadBrainFiles(files);
    },
  } },
    uploadInput,
    toolbar,
    catTabs,
    stage);
}

function paintIntegrations() {
  const { linear_issues = [], linear_error = "", github_issues = [], github_error = "", github_prs = [] } = CH.integrations || {};
  const assignChoices = [CH.me, ...(CH.agents || []).map(a => a.id)].filter(Boolean).filter((v, i, arr) => arr.indexOf(v) === i);
  const q = CH.intQuery.trim().toLowerCase();
  const matchQ = text => !q || s(text).toLowerCase().includes(q);
  const lItems = linear_issues.filter(x => matchQ(x.identifier + " " + x.title + " " + x.assignee));
  const giItems = github_issues.filter(x => matchQ(x.repo + "#" + x.number + " " + x.title + " " + x.author));
  const gpItems = github_prs.filter(x => matchQ(x.repo + "#" + x.number + " " + x.title + " " + x.author));

  const renderRows = (items, emptyText, rowBuilder) => el("div", { class: "ch-rows" },
    ...(items.length ? items.map(rowBuilder) : [el("div", { class: "ch-empty", text: emptyText })]));

  const rowShell = (key, title, url, meta, onAssign, onShare) => el("div", { class: "ch-row-item" },
    el("div", { class: "ch-row-main" },
      el("a", { class: "ch-row-title", href: url, target: "_blank", rel: "noopener" },
        el("span", { class: "ch-row-key", text: key }), title),
      el("div", { class: "ch-row-meta", text: meta })),
    el("div", { class: "ch-row-acts" },
      CH.director ? el("select", { "aria-label": "Assign to" }, ...assignChoices.map(o => el("option", { value: o, text: profileOf(o).name }))) : null,
      CH.director ? el("button", { class: "btn primary", type: "button", text: "Assign", on: { click: e => onAssign(e.currentTarget.previousElementSibling.value) } }) : null,
      el("button", { class: "btn", type: "button", text: "Share", on: { click: onShare } })));

  const showLinear = CH.intFilter === "all" || CH.intFilter === "linear";
  const showGi = CH.intFilter === "all" || CH.intFilter === "gh_issues";
  const showGp = CH.intFilter === "all" || CH.intFilter === "gh_prs";

  return el("div", { class: "ch-panel" },
    el("div", { class: "ch-row", style: { justifyContent: "space-between" } },
      el("div", { class: "ch-tabs" },
        ...[["all", `All (${lItems.length + giItems.length + gpItems.length})`],
            ["linear", `Linear (${lItems.length})`],
            ["gh_issues", `GitHub Issues (${giItems.length})`],
            ["gh_prs", `GitHub PRs (${gpItems.length})`]].map(([k, lbl]) =>
          el("button", { class: "ch-tab", type: "button", "aria-pressed": String(CH.intFilter === k), text: lbl, on: { click: () => { CH.intFilter = k; paintChat(false); } } }))),
      el("div", { class: "ch-row" },
        el("input", { type: "search", placeholder: "Filter issues and PRs…", value: CH.intQuery, style: { padding: "5px 9px", width: "220px" },
          on: { input: e => { CH.intQuery = e.currentTarget.value; paintChat(false); },
            keydown: e => { if (e.key === "Enter") apiChatIntegrations(CH.intQuery).then(() => paintChat(false)); } } }),
        el("button", { class: "btn", type: "button", text: "Sync now", on: { click: () => apiChatIntegrations(CH.intQuery).then(() => paintChat(false)) } }))),
    linear_error ? el("div", { class: "ch-sub", text: "Linear: " + linear_error }) : null,
    github_error ? el("div", { class: "ch-sub", text: "GitHub issues: " + github_error }) : null,

    showLinear ? el("div", null,
      el("h3", { class: "ch-sec-title", text: `Linear issues (${lItems.length})` }),
      renderRows(lItems, "No Linear issues loaded. Click Sync now.", iss =>
        rowShell(iss.identifier, iss.title, iss.url, `${iss.state || "Open"} · ${iss.assignee || "Unassigned"}`,
          async owner => {
            await apiChatTask({ action: "create", title: `${iss.identifier}: ${iss.title}`, owner, channel: CH.channel, status: "todo", linear_id: iss.identifier, linear_url: iss.url });
            toast(`Assigned ${iss.identifier} to ${profileOf(owner).name}.`, "ok"); await loadChat(false);
          },
          async () => {
            await apiChatPost({ channel: CH.channel, text: `📋 [${iss.identifier}: ${iss.title}](${iss.url}) (${iss.state || ""})` });
            CH.view = "chat"; await loadChat(false);
          }))) : null,

    showGi ? el("div", null,
      el("h3", { class: "ch-sec-title", text: `GitHub issues (${giItems.length})` }),
      renderRows(giItems, "No open GitHub issues found.", gi =>
        rowShell(`${shortRepo(gi.repo)}#${gi.number}`, gi.title, gi.url, `${gi.author || ""}${gi.labels && gi.labels.length ? " · " + gi.labels.join(", ") : ""}`,
          async owner => {
            await apiChatTask({ action: "create", title: `Issue ${shortRepo(gi.repo)}#${gi.number}: ${gi.title}`, owner, channel: CH.channel, status: "todo", repo: gi.repo, number: gi.number });
            toast(`Assigned ${shortRepo(gi.repo)}#${gi.number} to ${profileOf(owner).name}.`, "ok"); await loadChat(false);
          },
          async () => {
            await apiChatPost({ channel: CH.channel, text: `🐛 [${shortRepo(gi.repo)}#${gi.number}: ${gi.title}](${gi.url})`, repo: gi.repo, number: gi.number });
            CH.view = "chat"; await loadChat(false);
          }))) : null,

    showGp ? el("div", null,
      el("h3", { class: "ch-sec-title", text: `Open GitHub pull requests (${gpItems.length})` }),
      renderRows(gpItems.slice(0, 40), "No open GitHub pull requests.", pr =>
        rowShell(`${shortRepo(pr.repo)}#${pr.number}`, pr.title, pr.url, `${pr.author || ""}${pr.draft ? " · Draft" : ""}`,
          async owner => {
            await apiChatTask({ action: "create", title: `PR ${shortRepo(pr.repo)}#${pr.number}: ${pr.title}`, owner, channel: CH.channel, status: "todo", repo: pr.repo, number: pr.number });
            toast(`Assigned ${shortRepo(pr.repo)}#${pr.number} to ${profileOf(owner).name}.`, "ok"); await loadChat(false);
          },
          async () => {
            await apiChatPost({ channel: CH.channel, text: `🔗 [${shortRepo(pr.repo)}#${pr.number}: ${pr.title}](${pr.url})`, repo: pr.repo, number: pr.number });
            CH.view = "chat"; await loadChat(false);
          }))) : null);
}

function paintChat(scrollBottom) {
  if (CH.root.hidden) {
    if (typeof LP !== "undefined" && LP && LP.root && !LP.root.hidden && LP.sub === "brain" && typeof paintLearning === "function") paintLearning();
    return;
  }
  const feedEl = CH.root.querySelector(".ch-feed");
  const prevFeedTop = feedEl ? feedEl.scrollTop : 0;
  const wasNearBottom = feedEl ? (feedEl.scrollHeight - feedEl.scrollTop - feedEl.clientHeight < 60) : true;
  const panelEl = CH.root.querySelector(".ch-panel");
  const prevPanelTop = panelEl ? panelEl.scrollTop : 0;
  const sideEl = CH.root.querySelector(".ch-side");
  const prevSideTop = sideEl ? sideEl.scrollTop : 0;
  const dmEl = CH.root.querySelector(".ch-dm-feed");
  const prevDmTop = dmEl ? dmEl.scrollTop : 0;
  const docScrollSel = [".ch-md-preview", ".ch-md-area", ".ch-tbl-wrap", ".ch-docs-grid", ".ch-board-wrap"];
  const prevDocScrolls = docScrollSel.map(sel => {
    const node = CH.root.querySelector(sel);
    return [sel, node ? node.scrollTop : 0];
  });
  const winScrollY = window.scrollY;
  const draftInput = CH.root.querySelector("#chInput");
  const draft = draftInput ? draftInput.value : "";
  const hadFocus = draftInput && document.activeElement === draftInput;

  const chList = CH.channels.length ? [...CH.channels] : [{ name: "general", count: 0 }, { name: "reviews", count: 0 }, { name: "ci-infra", count: 0 }];
  if (CH.channel && !chList.some(c => c.name === CH.channel)) chList.push({ name: CH.channel, count: 0 });
  const activeChs = chList.filter(c => !c.archived);
  const archivedChs = chList.filter(c => c.archived);
  const curChanObj = chList.find(c => c.name === CH.channel) || { name: CH.channel, archived: false };
  const toggleArchiveChannel = async (name, doArchive) => {
    try {
      const res = await postJson("/review/api/chat", { action: doArchive ? "archive_channel" : "unarchive_channel", channel: name });
      if (Array.isArray(res.channels)) CH.channels = res.channels;
      if (doArchive) CH.showArchived = true;
      toast(doArchive ? `Archived #${name}.` : `Restored #${name}.`);
      if (doArchive && CH.channel === name) go(subHash("chat", "general"));
      else paintChat(false);
    } catch (err) { toast("Could not update channel: " + plain(err.message) + ".", "bad"); }
  };
  const side = el("aside", { class: "ch-side" },
    el("div", { class: "ch-sec" },
      el("h3", { text: "Channels" }),
      el("div", { class: "ch-list" }, ...activeChs.map(c =>
        el("button", { class: "ch-item", type: "button", "aria-current": String(c.name === CH.channel), on: { click: () => go(subHash("chat", c.name)) } },
          el("span", { text: "# " + c.name }), c.count ? el("span", { class: "c", text: String(c.count) }) : null))),
      el("form", { class: "ch-new", on: { submit: async e => {
        e.preventDefault();
        const inp = e.currentTarget.querySelector("input");
        const name = s(inp.value).trim().toLowerCase().replace(/[^a-z0-9-]+/g, "-").replace(/^-+|-+$/g, "");
        if (!name) return;
        inp.value = "";
        if (!CH.channels.some(c => c.name === name)) CH.channels.push({ name, count: 0 });
        go(subHash("chat", name));
        try {
          const res = await postJson("/review/api/chat", { action: "create_channel", channel: name });
          if (Array.isArray(res.channels)) { CH.channels = res.channels; paintChat(false); }
        } catch (err) { toast("Could not create channel: " + plain(err.message) + ".", "bad"); }
      } } },
        el("input", { type: "text", placeholder: "new-channel", "aria-label": "New channel name", maxlength: 39 }),
        el("button", { class: "btn", type: "submit", text: "+" })),
      archivedChs.length ? el("div", { class: "ch-arch-wrap" },
        el("button", { class: "ch-arch-toggle", type: "button", "aria-expanded": String(CH.showArchived),
          text: `${CH.showArchived ? "▾" : "▸"} Archived (${archivedChs.length})`,
          on: { click: () => { CH.showArchived = !CH.showArchived; paintChat(false); } } }),
        CH.showArchived ? el("div", { class: "ch-list ch-arch-list" }, ...archivedChs.map(c =>
          el("div", { class: "ch-arch-row" },
            el("button", { class: "ch-item is-archived", type: "button", "aria-current": String(c.name === CH.channel), on: { click: () => go(subHash("chat", c.name)) } },
              el("span", { text: "# " + c.name }), c.count ? el("span", { class: "c", text: String(c.count) }) : null),
            el("button", { class: "ch-arch-restore", type: "button", title: `Restore #${c.name}`, text: "Restore",
              on: { click: () => toggleArchiveChannel(c.name, false) } })))) : null) : null),
    el("div", { class: "ch-sec" },
      el("h3", { text: `Connected (${CH.agents.filter(a => a.active).length} online)` }),
      (() => {
        if (!CH.agents.length) return el("div", { class: "ch-sub", text: "No agents connected yet." });
        const renderAgent = a => el("button", { class: "ch-agent", type: "button", title: `Click to @mention · ${a.id}${a.uid ? " · " + a.uid : ""}`,
          on: { click: () => {
            const inp = CH.root.querySelector("#chInput");
            const handle = a.id.startsWith("agent:") ? a.id.slice(6) : (a.id.includes("/") ? a.id.split("/")[1] : a.id);
            if (inp) { inp.value = (inp.value ? inp.value + " " : "") + "@" + handle + " "; inp.focus(); }
          } } },
          el("div", { class: "ch-agent-top" },
            avatarEl(a.id, true),
            el("i", { class: "ch-dot" + (a.active ? " on" : "") }),
            kindIcon(typeof a.is_bot === "boolean" ? a.is_bot : isBotSender(a.id, a.kind, a.name, a.role)),
            el("span", { class: "ch-aname", text: a.name })),
          (() => {
            const rb = roleBadge(a.id, a.director, a.kind, a.role);
            return el("div", { class: "ch-agent-sub" },
              el("span", { class: "ch-role " + (rb.isDir ? "dir" : rb.isAgent ? "ai" : ""), title: rb.text, text: rb.text }),
              a.uid && (typeof a.is_bot === "boolean" ? a.is_bot : isBotSender(a.id, a.kind, a.name, a.role))
                ? el("span", { class: "ch-uid", title: `Unique bot ID: ${a.uid}`, text: a.uid }) : null);
          })());
        const isBot = a => typeof a.is_bot === "boolean" ? a.is_bot : isBotSender(a.id, a.kind, a.name, a.role);
        const humans = CH.agents.filter(a => !isBot(a));
        const bots = CH.agents.filter(a => isBot(a));
        const nodes = [];
        if (humans.length) {
          nodes.push(el("div", { class: "ch-group-lbl", text: `Team (${humans.filter(a => a.active).length}/${humans.length})` }));
          nodes.push(...humans.map(renderAgent));
        }
        if (bots.length) {
          nodes.push(el("div", { class: "ch-group-lbl", text: `Agents (${bots.filter(a => a.active).length}/${bots.length})` }));
          nodes.push(...bots.map(renderAgent));
        }
        return el("div", { class: "ch-agents" }, ...nodes);
      })()));

  const rawPins = CH.pinned && CH.pinned[CH.channel];
  const channelPins = Array.isArray(rawPins) ? rawPins : (rawPins && typeof rawPins === "object" ? [rawPins] : []);
  const pinIds = new Set(channelPins.map(p => p.id));

  const q = CH.query.trim().toLowerCase();
  const msgs = CH.messages.filter(m => m.channel === CH.channel && (!q || s(m.text).toLowerCase().includes(q) || profileOf(m.sender).name.toLowerCase().includes(q)));
  const olderBtn = CH.hasMore && msgs.length ? el("button", { class: "btn ch-older", type: "button", text: "Load older messages", on: { click: loadOlderChat } }) : null;
  const nowMs = Date.now();
  const renderMsg = m => {
    const bareDirector = m.sender_kind === "agent" && !!m.director && m.sender && !m.sender.includes("/") && !m.sender.startsWith("agent:") && !CH.profiles?.[m.sender];
    const effSender = bareDirector ? `${m.sender}/nomad-director` : m.sender;
    const baseProf = profileOf(effSender);
    const prof = bareDirector ? { ...baseProf, name: CH.profiles?.[effSender]?.display_name || "Nomad Director" } : profileOf(m.sender);
    const rb = bareDirector ? { text: CH.profiles?.[effSender]?.role || "Director", isDir: true, isAgent: true } : roleBadge(m.sender, m.director, m.sender_kind);
    const isBot = isBotSender(effSender, m.sender_kind, prof.name, rb.text);
    const roleCls = rb.isDir ? " is-dir" : rb.isAgent ? " is-ai" : " is-user";
    const isPinned = pinIds.has(m.id);
    return el("div", { class: "ch-msg" + roleCls, "data-msg-id": String(m.id) },
      avatarEl(effSender, false),
      el("div", { class: "ch-mcol" },
        el("div", { class: "ch-mhead" },
          kindIcon(isBot),
          el("span", { class: "ch-sender", text: prof.name }),
          el("span", { class: "ch-kind-tag " + (isBot ? "bot" : "human"), text: isBot ? "BOT" : "HUMAN" }),
          el("span", { class: "ch-role " + (rb.isDir ? "dir" : rb.isAgent ? "ai" : ""), text: rb.text }),
          el("time", { class: "ch-time", title: full(toMs(m.at)), text: rel(toMs(m.at)) }),
          el("div", { class: "ch-macts" },
            el("button", { class: "btn ch-reply-btn", type: "button", title: "React", text: "😊", on: { click: () => { CH.reactOpen = CH.reactOpen === m.id ? 0 : m.id; paintChat(false); } } }),
            CH.director ? el("button", { class: "btn ch-reply-btn", type: "button", title: isPinned ? "Unpin" : "Pin", on: { click: async () => {
              try { await apiChatPin({ channel: CH.channel, message_id: m.id, unpin: isPinned }); await loadChat(false); }
              catch (err) { toast("Could not update pin: " + plain(err.message) + ".", "bad"); }
            } } }, iconLabel("pin", isPinned ? "Unpin" : "Pin")) : null,
            CH.director ? el("button", { class: "btn ch-reply-btn", type: "button", title: "Set as channel banner", on: { click: async () => {
              try { await apiChatPin({ channel: CH.channel, message_id: m.id, banner: true }); await loadChat(false); }
              catch (err) { toast("Could not set banner: " + plain(err.message) + ".", "bad"); }
            } } }, iconLabel("megaphone", "Banner")) : null,
            el("button", { class: "btn ch-reply-btn", type: "button", text: "Reply", on: { click: () => { CH.replyTo = m; paintChat(false); CH.root.querySelector("#chInput")?.focus(); } } }),
            (CH.director || (CH.me && m.sender === CH.me)) ? el("button", { class: "btn ch-reply-btn", type: "button", title: "Delete message", text: "Delete", on: { click: async () => {
              try {
                await apiChatDelete(m.id);
                CH.messages = CH.messages.filter(x => x.id !== m.id);
                await loadChat(false);
                paintChat(false);
              } catch (err) { toast("Could not delete: " + plain(err.message) + ".", "bad"); }
            } } }) : null)),
        m.reply_preview ? el("div", { class: "ch-quote", text: `↳ ${profileOf(m.reply_preview.sender).name}: ${m.reply_preview.text}` }) : null,
        renderChatBody(m.text),
        Array.isArray(m.attachments) && m.attachments.length ? el("div", { class: "ch-atts" }, ...m.attachments.map(a => {
          const href = safeUrl(location.origin + a.url) || a.url;
          const isImg = /^image\/(png|jpeg|webp|gif)$/i.test(s(a.mime));
          return isImg
            ? el("a", { href, target: "_blank", rel: "noopener" }, el("img", { class: "ch-att-img", src: a.url, alt: a.name, loading: "lazy" }))
            : el("a", { class: "ch-att-file", href, target: "_blank", rel: "noopener", download: a.name }, `📎 ${a.name} (${fmtBytes(a.size || 0)})`);
        })) : null,
        m.pr ? el("a", { class: "ch-pr", href: `https://github.com/${m.pr.repo}/pull/${m.pr.number}`, target: "_blank", rel: "noopener", text: `${m.pr.repo}#${m.pr.number}` }) : null,
        (() => {
          const rmap = (CH.reactions && CH.reactions[String(m.id)]) || {};
          const entries = Object.entries(rmap);
          if (!entries.length && CH.reactOpen !== m.id) return null;
          return el("div", { class: "ch-reacts" },
            ...entries.map(([em, users]) => el("button", { class: "ch-rpill" + (CH.me && users.includes(CH.me) ? " on" : ""), type: "button",
              title: users.map(u => profileOf(u).name).join(", "), text: `${em} ${users.length}`,
              on: { click: async () => { await apiChatReact(m.id, em); await loadChat(false); } } })),
            CH.reactOpen === m.id ? el("div", { class: "ch-epick" }, ...["👍", "✅", "👀", "🚀", "❤️", "🔥"].map(em =>
              el("button", { type: "button", text: em, on: { click: async () => { CH.reactOpen = 0; await apiChatReact(m.id, em); await loadChat(false); } } }))) : null);
        })()));
  };
  const hourOld = q ? [] : msgs.filter(m => nowMs - toMs(m.at) > 3600000);
  const hourRecent = q ? msgs : msgs.filter(m => nowMs - toMs(m.at) <= 3600000);
  const overflowCount = !q && hourRecent.length > 40 ? hourRecent.length - 40 : 0;
  const oldMsgs = overflowCount ? [...hourOld, ...hourRecent.slice(0, overflowCount)] : hourOld;
  const recentMsgs = overflowCount ? hourRecent.slice(overflowCount) : hourRecent;
  const oldGroupBar = oldMsgs.length ? el("button", {
    class: "ch-old-group", type: "button",
    on: { click: () => { CH.showOldMsgs = !CH.showOldMsgs; paintChat(false); } }
  },
    el("span", { text: CH.showOldMsgs
      ? `Hide ${oldMsgs.length} earlier message${oldMsgs.length > 1 ? "s" : ""}`
      : `${oldMsgs.length} earlier message${oldMsgs.length > 1 ? "s" : ""} collapsed` }),
    el("span", { class: "ch-old-act", text: CH.showOldMsgs ? "Collapse all" : "Expand" })
  ) : null;
  const visibleMsgs = CH.showOldMsgs ? [...oldMsgs, ...recentMsgs] : recentMsgs;
  const feed = el("div", { class: "ch-feed" }, olderBtn, oldGroupBar, ...(msgs.length ? visibleMsgs.map(renderMsg) : [el("div", { class: "ch-empty", text: q ? `No messages matching "${CH.query}".` : `No messages in #${CH.channel} yet. Say hello or connect an AI agent via MCP.` })]));

  const replyBar = CH.replyTo ? el("div", { class: "ch-replying" },
    el("span", { text: `Replying to ${profileOf(CH.replyTo.sender).name}: ${s(CH.replyTo.text).slice(0, 80)}` }),
    el("button", { class: "btn", type: "button", text: "Cancel", on: { click: () => { CH.replyTo = null; paintChat(false); } } })) : null;
  const pendingBar = CH.pending.length ? el("div", { class: "ch-pending" }, ...CH.pending.map((a, idx) =>
    el("span", { class: "ch-pchip" }, el("span", { text: `${a.name} (${fmtBytes(a.size || 0)})` }),
      el("button", { type: "button", "aria-label": "Remove attachment", text: "×", on: { click: () => { CH.pending.splice(idx, 1); paintChat(false); } } })))) : null;
  const fileInput = el("input", { type: "file", multiple: true, style: { display: "none" }, on: { change: async e => {
    const files = [...(e.currentTarget.files || [])]; e.currentTarget.value = ""; await uploadChatFiles(files);
  } } });
  const emojiPicker = CH.showEmoji ? el("div", { class: "ch-epick" }, ...CHAT_ICONS.map(ic =>
    el("button", { type: "button", text: ic, on: { click: () => {
      const inp = CH.root.querySelector("#chInput");
      if (inp) { inp.value = (inp.value ? inp.value + " " : "") + ic; inp.focus(); }
      CH.showEmoji = false; paintChat(false);
    } } }))) : null;

  const mentionPick = el("div", { id: "chMentionPick", class: "ch-mpick", role: "listbox", "aria-label": "Mention suggestions" });
  const mentionState = { items: [], idx: 0, start: -1, end: -1 };
  const getMentionCandidates = () => {
    const out = [];
    const seen = new Set();
    const add = (handle, label, sub, active) => {
      const h = s(handle).trim().replace(/^@+/, "");
      if (!h) return;
      const key = h.toLowerCase();
      if (seen.has(key)) return;
      seen.add(key);
      out.push({ handle: h, label: s(label || h), sub: s(sub || ""), active: !!active });
    };
    const agents = [...(CH.agents || [])].sort((a, b) => Number(!!b.active) - Number(!!a.active));
    for (const a of agents) {
      const id = s(a.id);
      const handle = id.startsWith("agent:") ? id.slice(6) : (id.includes("/") ? id.split("/")[1] : id);
      add(handle, a.name || handle, a.active ? "online" : (a.role || ""), a.active);
    }
    for (const m of (CH.messages || []).slice(-30).reverse()) {
      const id = s(m.sender);
      const handle = id.startsWith("agent:") ? id.slice(6) : (id.includes("/") ? id.split("/")[1] : id);
      const prof = profileOf(id);
      add(handle, prof.name || handle, "", false);
    }
    add("director", "Director", "AI Director", false);
    add("manager", "Manager", "24/7 AI Manager", false);
    return out;
  };
  const closeMentions = () => {
    mentionState.items = [];
    mentionState.idx = 0;
    mentionState.start = -1;
    mentionState.end = -1;
    mentionPick.classList.remove("is-open");
    mentionPick.replaceChildren();
  };
  const applyMention = (inp, item) => {
    if (!inp || !item || mentionState.start < 0) return;
    const val = inp.value || "";
    const before = val.slice(0, mentionState.start);
    const after = val.slice(mentionState.end);
    const insert = "@" + item.handle + " ";
    inp.value = before + insert + after;
    const pos = before.length + insert.length;
    inp.focus();
    inp.setSelectionRange(pos, pos);
    closeMentions();
  };
  const renderMentions = inp => {
    mentionPick.replaceChildren(...mentionState.items.map((it, i) =>
      el("button", { type: "button", role: "option", class: i === mentionState.idx ? "is-active" : "",
        on: { mousedown: e => { e.preventDefault(); applyMention(inp, it); } } },
        el("span", { class: "ch-mpick-handle", text: "@" + it.handle }),
        el("span", { class: "ch-mpick-sub", text: it.label !== it.handle ? `${it.label}${it.sub ? " · " + it.sub : ""}` : it.sub }))));
    mentionPick.classList.toggle("is-open", mentionState.items.length > 0);
  };
  const updateMentions = inp => {
    const pos = typeof inp.selectionStart === "number" ? inp.selectionStart : (inp.value || "").length;
    const prefix = (inp.value || "").slice(0, pos);
    const m = /(?:^|[\s(])@([A-Za-z0-9._:-]{0,32})$/.exec(prefix);
    if (!m) { closeMentions(); return; }
    const q = m[1].toLowerCase();
    const matches = getMentionCandidates().filter(c => !q || c.handle.toLowerCase().includes(q) || c.label.toLowerCase().includes(q)).slice(0, 8);
    if (!matches.length) { closeMentions(); return; }
    mentionState.items = matches;
    mentionState.idx = Math.min(mentionState.idx, matches.length - 1);
    mentionState.start = pos - m[1].length - 1;
    mentionState.end = pos;
    renderMentions(inp);
  };

  const composer = el("form", { class: "ch-compose", on: { submit: e => { e.preventDefault(); sendChat(); } } },
    replyBar, pendingBar, emojiPicker, mentionPick, fileInput,
    el("div", { class: "ch-form" },
      el("button", { class: "btn", type: "button", title: "Insert emoji / icon", text: "😊", on: { click: () => { CH.showEmoji = !CH.showEmoji; paintChat(false); } } }),
      el("button", { class: "btn", type: "button", title: "Attach docs or images (up to 5 MB)", disabled: CH.uploading, text: CH.uploading ? "…" : "Attach", on: { click: () => fileInput.click() } }),
      el("textarea", { id: "chInput", placeholder: `Message #${CH.channel} (Markdown, :emojis:, @mentions, paste/drop files, Enter to send)…`, rows: 2,
        on: {
          input: e => updateMentions(e.currentTarget),
          click: e => updateMentions(e.currentTarget),
          blur: () => setTimeout(closeMentions, 120),
          keydown: e => {
            if (mentionState.items.length) {
              if (e.key === "ArrowDown") { e.preventDefault(); mentionState.idx = (mentionState.idx + 1) % mentionState.items.length; renderMentions(e.currentTarget); return; }
              if (e.key === "ArrowUp") { e.preventDefault(); mentionState.idx = (mentionState.idx - 1 + mentionState.items.length) % mentionState.items.length; renderMentions(e.currentTarget); return; }
              if (e.key === "Escape") { e.preventDefault(); closeMentions(); return; }
              if (e.key === "Tab" || (e.key === "Enter" && !e.shiftKey)) { e.preventDefault(); applyMention(e.currentTarget, mentionState.items[mentionState.idx]); return; }
            }
            if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); sendChat(); }
          },
          paste: e => { const files = [...(e.clipboardData?.files || [])]; if (files.length) uploadChatFiles(files); } } }),
      el("button", { class: "btn primary", type: "submit", disabled: CH.sending || CH.uploading, text: CH.sending ? "Sending…" : "Send" })));

  const bannerMsg = CH.banner && CH.banner[CH.channel];
  const bannerBar = bannerMsg ? el("div", { class: "ch-pin" },
    el("button", { class: "ch-pin-jump", type: "button", title: "Click to jump to banner message", on: { click: () => jumpToMessage(bannerMsg.id) } },
      iconLabel("megaphone", ""),
      el("strong", { text: "Banner: " }),
      `${profileOf(bannerMsg.sender).name}: ${s(bannerMsg.text).slice(0, 180)}`),
    CH.director ? el("button", { class: "btn", type: "button", style: { padding: "2px 7px", fontSize: "12px" }, text: "Clear", on: { click: async () => {
      try { await apiChatPin({ channel: CH.channel, banner: true, unpin: true }); await loadChat(false); }
      catch (err) { toast("Could not clear banner: " + plain(err.message) + ".", "bad"); }
    } } }) : null) : null;

  const pinsPop = CH.showPins ? el("div", { class: "ch-pins-pop" },
    el("div", { class: "ch-card-head" },
      el("strong", null, iconLabel("pin", `Pinned Messages (${channelPins.length})`)),
      el("button", { class: "btn", type: "button", style: { padding: "2px 6px" }, on: { click: () => { CH.showPins = false; paintChat(false); } } }, svgIcon("close", 13))),
    channelPins.length ? el("div", { class: "ch-pins-list" }, ...channelPins.map(p =>
      el("div", { class: "ch-pin-item" },
        el("button", { class: "ch-pin-jump", type: "button", on: { click: () => jumpToMessage(p.id) } },
          el("div", { class: "ch-row-meta" },
            el("strong", { text: profileOf(p.sender).name }),
            el("span", { text: rel(toMs(p.at)) })),
          el("div", { class: "ch-sub", text: s(p.text).slice(0, 180) })),
        CH.director ? el("div", { class: "ch-row" },
          el("button", { class: "btn", type: "button", style: { padding: "2px 6px", fontSize: "11.5px" }, text: "Banner", on: { click: async () => {
            try { await apiChatPin({ channel: CH.channel, message_id: p.id, banner: true }); await loadChat(false); }
            catch (err) { toast("Banner failed: " + plain(err.message) + ".", "bad"); }
          } } }),
          el("button", { class: "btn", type: "button", style: { padding: "2px 6px", fontSize: "11.5px" }, text: "Unpin", on: { click: async () => {
            try { await apiChatPin({ channel: CH.channel, message_id: p.id, unpin: true }); await loadChat(false); }
            catch (err) { toast("Unpin failed: " + plain(err.message) + ".", "bad"); }
          } } })) : null))) : el("div", { class: "ch-sub", text: "No pinned messages in this channel yet." })) : null;

  const typingBar = (CH.typing && CH.typing.length)
    ? el("div", { class: "ch-typing", "aria-live": "polite" },
        el("span", { class: "ch-typing-dot" }),
        el("span", { text: CH.typing.map(t => t.name || "Director Deputy").join(", ") + " is responding..." }))
    : null;

  const main = el("section", { class: "ch-main" },
    el("div", { class: "ch-bar" },
      el("span", { class: "ch-bar-title", text: "# " + CH.channel + (curChanObj.archived ? " (archived)" : "") }),
      el("div", { class: "ch-row" },
        CH.channel !== "general" ? el("button", { class: "btn", type: "button",
          title: curChanObj.archived ? "Restore this channel to the main list" : "Archive this channel to hide it from the main list",
          text: curChanObj.archived ? "Unarchive" : "Archive",
          on: { click: () => toggleArchiveChannel(CH.channel, !curChanObj.archived) } }) : null,
        el("button", { class: "btn", type: "button", "aria-pressed": String(CH.showPins), title: "Pinned messages", on: { click: () => { CH.showPins = !CH.showPins; paintChat(false); } } },
          iconLabel("pin", channelPins.length ? String(channelPins.length) : "Pins")),
        el("input", { class: "ch-search", type: "search", placeholder: "Filter messages…", value: CH.query, on: { input: e => { CH.query = e.currentTarget.value; paintChat(false); } } }),
        el("span", { class: "ch-sub", text: `${msgs.length} shown` }))),
    pinsPop, bannerBar, feed, typingBar, composer);

  const visibleTasks = (CH.tasks || []).filter(t => CH.taskFilter === "all" || t.status !== "done");
  const tasksPane = el("aside", { class: "ch-tasks" },
    el("div", { class: "ch-sec" },
      el("div", { style: { display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: "8px" } },
        el("h3", { style: { margin: 0 }, text: `Tasks (${visibleTasks.length})` }),
        el("button", { class: "btn", type: "button", style: { padding: "2px 7px", fontSize: "12px" },
          text: CH.taskFilter === "active" ? "Show done" : "Hide done",
          on: { click: () => { CH.taskFilter = CH.taskFilter === "active" ? "all" : "active"; paintChat(false); } } })),
      el("form", { class: "ch-tform", on: { submit: async e => {
        e.preventDefault();
        const inp = e.currentTarget.querySelector("input");
        const title = s(inp.value).trim();
        if (!title) return;
        try { await apiChatTask({ action: "create", title, channel: CH.channel, status: "in_progress" }); inp.value = ""; await loadChat(false); }
        catch (err) { toast("Could not create task: " + plain(err.message) + ".", "bad"); }
      } } },
        el("input", { type: "text", placeholder: "Add a task you're working on…", maxlength: 160 }),
        el("button", { class: "btn", type: "submit", text: "Add task" }))),
    el("div", { class: "ch-tlist" }, ...(visibleTasks.length ? visibleTasks.map(renderTaskCard) : [el("div", { class: "ch-sub", text: "No tasks yet." })])));

  const myProf = CH.me ? profileOf(CH.me) : { name: "", avatar: "", role: "" };
  const profileBox = CH.showProfile ? el("form", { class: "ch-connect", on: { submit: async e => {
    e.preventDefault();
    const f = e.currentTarget;
    try {
      await apiChatProfile({ display_name: f.dn.value, role: f.rl.value, avatar: f.av.value });
      CH.showProfile = false; toast("Profile updated.", "ok"); await loadChat(false);
    } catch (err) { toast("Could not save profile: " + plain(err.message) + ".", "bad"); }
  } } },
    el("strong", { text: "Your chat profile" }),
    el("div", { class: "ch-prof-form" },
      el("input", { name: "dn", type: "text", placeholder: "Display name", value: myProf.name, maxlength: 40 }),
      el("input", { name: "rl", type: "text", placeholder: "Role (optional)", value: myProf.role, maxlength: 40 }),
      el("input", { name: "av", type: "text", placeholder: "Avatar URL, emoji, or upload →", value: myProf.avatar }),
      el("input", { type: "file", accept: "image/png,image/jpeg,image/webp,image/gif,image/svg+xml", on: { change: async e => {
        const inp = e.currentTarget;
        const form = inp && inp.form;
        const file = inp && inp.files && inp.files[0];
        if (!file || !form) return;
        try {
          const up = await apiChatUpload(file);
          form.av.value = up.url || ("/review/api/chat/file?id=" + up.id);
          toast("Picture uploaded — click Save.", "ok");
        } catch (err) { toast("Could not upload picture: " + plain(err.message) + ".", "bad"); }
      } } }),
      el("button", { class: "btn primary", type: "submit", text: "Save" }),
      el("button", { class: "btn", type: "button", text: "Close", on: { click: () => { CH.showProfile = false; paintChat(false); } } }))) : null;

  const help = CH.showHelp ? el("div", { class: "ch-connect" },
    el("strong", { text: "Connect any AI agent over MCP (shared GitHub auth)" }),
    el("div", { class: "ch-sub", text: "Multiple agents share one GitHub token (Authorization: Bearer <github_token>) — pass X-Agent-Id header or agent_id in tool calls:" }),
    el("pre", { text: `${location.origin}/review/mcp\nHeader: X-Agent-Id: example-tools-director   (or agent_id: "example-tools-director")\nChat tools: chat_channels, chat_read, chat_post, chat_react, chat_upload, chat_docs_list, chat_file_read, chat_profile_set, chat_tasks_list, chat_task_create, chat_task_update, chat_pin\nSecond Brain tools: memory_list, memory_read, memory_search, memory_write, memory_upload_doc, memory_delete\nDirector Private Room: director_dm_read, director_dm_post (Director & Owner only)` })) : null;

  const viewTabs = el("div", { class: "ch-tabs" },
    ...[["chat", "Chat"], ["tasks", `Tasks (${(CH.tasks || []).filter(t => t.status !== "done").length})`], ["memory", `Second Brain (${(CH.memory.entries || []).length})`], ["sync", "Linear & GitHub"]].map(([k, lbl]) =>
      el("button", { class: "ch-tab", type: "button", "aria-pressed": String(CH.view === k), text: lbl, on: { click: () => {
        CH.view = k;
        syncViewAddress(k);
        syncChatNavButtons();
        if (k === "sync" && !CH.integrations.loadedAt) apiChatIntegrations(CH.intQuery).then(() => paintChat(false));
        if (k === "memory") apiChatMemoryLoad().then(() => paintChat(false));
        paintChat(false);
      } } })));

  const isDocsPage = CH.view === "docs";
  const bodyView = CH.view === "memory" ? paintMemoryBrain()
    : CH.view === "tasks" ? paintTasksBoard()
    : isDocsPage ? paintDocsVault()
    : CH.view === "sync" ? paintIntegrations()
    : el("div", { class: "ch-layout" }, side, main);

  const wide = CH.view === "memory" || CH.view === "tasks" || isDocsPage;
  const pageHead = isDocsPage
    ? el("div", { class: "ch-head" },
        el("div", null, el("h2", { id: "chTitle", tabIndex: -1, text: "Docs Vault" })),
        el("div", { class: "ch-row" },
          el("button", { class: "btn", type: "button", text: "Back", on: { click: leavePage } })))
    : el("div", { class: "ch-head" },
        el("div", null,
          el("h2", { id: "chTitle", tabIndex: -1, text: "Agent & Team Chat" },
            CH.director ? el("span", { class: "ch-role dir", text: "Director Mode" }) : null)),
        viewTabs,
        el("div", { class: "ch-row" },
          el("button", { class: "btn", type: "button", text: CH.showProfile ? "Close profile" : "My profile", on: { click: () => { CH.showProfile = !CH.showProfile; paintChat(false); } } }),
          el("button", { class: "btn", type: "button", text: CH.showHelp ? "Hide MCP setup" : "Connect agent", on: { click: () => { CH.showHelp = !CH.showHelp; paintChat(false); } } }),
          el("button", { class: "btn", type: "button", text: "Back", on: { click: leavePage } })));
  put(CH.root, el("div", { class: "ch-shell" + (wide ? " ch-shell-wide" : "") },
    pageHead,
    isDocsPage ? null : profileBox, isDocsPage ? null : help, bodyView));

  const nextInput = CH.root.querySelector("#chInput");
  if (nextInput) { nextInput.value = draft; if (hadFocus) nextInput.focus(); }
  const nextFeed = CH.root.querySelector(".ch-feed");
  if (nextFeed) {
    if (scrollBottom || wasNearBottom) nextFeed.scrollTop = nextFeed.scrollHeight;
    else if (prevFeedTop > 0) nextFeed.scrollTop = prevFeedTop;
  }
  const nextPanel = CH.root.querySelector(".ch-panel");
  if (nextPanel && prevPanelTop > 0) nextPanel.scrollTop = prevPanelTop;
  const nextSide = CH.root.querySelector(".ch-side");
  if (nextSide && prevSideTop > 0) nextSide.scrollTop = prevSideTop;
  const nextDm = CH.root.querySelector(".ch-dm-feed");
  if (nextDm && prevDmTop > 0) nextDm.scrollTop = prevDmTop;
  for (const [sel, top] of prevDocScrolls) {
    if (top > 0) {
      const node = CH.root.querySelector(sel);
      if (node) node.scrollTop = top;
    }
  }
  if (!scrollBottom && window.scrollY !== winScrollY) window.scrollTo(0, winScrollY);
}

async function loadOlderChat() {
  const oldest = CH.messages.filter(m => m.channel === CH.channel).reduce((min, m) => Math.min(min, m.id), Infinity);
  if (!Number.isFinite(oldest)) return;
  const r = await apiChatRead(CH.channel, 0, oldest);
  if (!r.ok || CH.root.hidden) return;
  const b = r.body;
  CH.hasMore = !!b.has_more;
  for (const m of (b.messages || [])) if (!CH.messages.some(x => x.id === m.id)) CH.messages.push(m);
  CH.messages.sort((a, b2) => a.id - b2.id);
  paintChat(false);
}

async function uploadChatFiles(files) {
  if (!files.length || CH.uploading) return;
  CH.uploading = true;
  paintChat(false);
  try { for (const f of files) CH.pending.push(await apiChatUpload(f)); }
  catch (err) { toast("Upload failed: " + plain(err.message) + ".", "bad"); }
  finally { CH.uploading = false; paintChat(false); }
}

async function uploadBrainFiles(files) {
  if (!files.length || CH.uploading) return;
  CH.uploading = true;
  paintChat(false);
  try {
    let lastId = 0;
    for (const f of files) {
      const res = await apiChatMemoryUpload(f, { category: CH.memory.filterCat !== "all" && CH.memory.filterCat !== "pinned" ? CH.memory.filterCat : "specs", project: CH.memory.filterProj || "" });
      if (res.entry) lastId = res.entry.id;
    }
    await Promise.all([apiChatMemoryLoad(), loadChat(false)]);
    if (lastId) CH.memory.selectedId = lastId;
    CH.memory.editing = null;
    toast(`Uploaded ${files.length} doc${files.length > 1 ? "s" : ""} to Second Brain.`, "ok");
  } catch (err) { toast("Brain upload failed: " + plain(err.message) + ".", "bad"); }
  finally { CH.uploading = false; paintChat(false); }
}

async function sendChat() {
  const inp = CH.root.querySelector("#chInput");
  const text = inp ? inp.value.trim() : "";
  if ((!text && !CH.pending.length) || CH.sending) return;
  CH.sending = true;
  try {
    const res = await apiChatPost({ channel: CH.channel, text, reply_to: CH.replyTo ? CH.replyTo.id : null, attachments: CH.pending.map(a => a.id) });
    if (inp) inp.value = "";
    CH.replyTo = null; CH.pending = [];
    if (res.message) {
      if (!CH.messages.some(m => m.id === res.message.id)) CH.messages.push(res.message);
      CH.lastId = Math.max(CH.lastId, res.last_id || res.message.id || 0);
    }
    paintChat(true);
  } catch (err) { toast("Could not send message: " + plain(err.message) + ".", "bad"); }
  finally { CH.sending = false; paintChat(false); }
}

async function loadChat(reset) {
  const seq = ++CH.seq;
  clearTimeout(CH.timer);
  if (reset) { CH.messages = []; CH.lastId = 0; CH.hasMore = false; CH.lastSig = ""; }
  const r = await apiChatRead(CH.channel, reset ? 0 : CH.lastId, 0).catch(() => ({ ok: false }));
  if (seq !== CH.seq || CH.root.hidden) return;
  if (r.ok) {
    const b = r.body;
    if (b && b.force_logout) {
      clearTimeout(CH.timer);
      try { sessionStorage.removeItem("pr_review_last_state_v1"); } catch {}
      location.href = "/oauth2/sign_out?rd=" + encodeURIComponent("/review/");
      return;
    }
    if (Array.isArray(b.channels)) CH.channels = b.channels;
    if (Array.isArray(b.agents)) CH.agents = b.agents;
    if (b.profiles && typeof b.profiles === "object") CH.profiles = b.profiles;
    if (Array.isArray(b.tasks)) CH.tasks = b.tasks;
    if (Array.isArray(b.docs)) CH.docs = b.docs;
    if (CH.pendingDocId && Array.isArray(CH.docs)) {
      const targetId = CH.pendingDocId;
      CH.pendingDocId = "";
      const found = CH.docs.find(d => d.id === targetId);
      if (found) {
        CH.view = "docs";
        CH.docSelected = found.id;
        CH.docTab = /^image\/(png|jpeg|webp|gif)$/i.test(s(found.mime)) ? "preview" : "split";
        if (!/^image\/(png|jpeg|webp|gif)$/i.test(s(found.mime)) && !CH.docCache[found.id]?.loaded) {
          call(`/review/api/chat/doc?id=${encodeURIComponent(found.id)}`).then(res => {
            if (!res.ok) CH.docCache[found.id] = { loaded: true, error: plain(res.body?.error || ("HTTP " + res.status)) };
            else {
              CH.docCache[found.id] = { loaded: true, text: res.body.text, binary: res.body.text === undefined };
              if (res.body.text !== undefined && CH.docDrafts[found.id] === undefined) CH.docDrafts[found.id] = res.body.text;
            }
            if (!CH.root.hidden) paintChat(false);
          }).catch(err => {
            CH.docCache[found.id] = { loaded: true, error: plain(err.message) };
            if (!CH.root.hidden) paintChat(false);
          });
        }
      } else {
        CH.docSelected = null;
        toast("That document was not found.", "warn");
      }
    }
    if (b.pinned && typeof b.pinned === "object") CH.pinned = b.pinned;
    if (b.banner && typeof b.banner === "object") CH.banner = b.banner;
    if (b.reactions && typeof b.reactions === "object") CH.reactions = b.reactions;
    if (b.banned && typeof b.banned === "object") CH.banned = b.banned;
    if (typeof b.lockdown === "boolean") CH.lockdown = b.lockdown;
    if (typeof b.director === "boolean") CH.director = b.director;
    if (typeof b.owner === "boolean") CH.owner = b.owner;
    CH.typing = Array.isArray(b.typing) ? b.typing : [];
    if (reset) CH.hasMore = !!b.has_more;
    if (b.me) CH.me = s(b.me).toLowerCase();
    const incoming = Array.isArray(b.messages) ? b.messages : [];
    for (const m of incoming) if (!CH.messages.some(x => x.id === m.id)) CH.messages.push(m);
    const delIds = Array.isArray(b.deleted_ids) ? b.deleted_ids : [];
    const beforeDel = CH.messages.length;
    if (delIds.length) CH.messages = CH.messages.filter(m => !delIds.includes(m.id));
    if (typeof b.last_id === "number") CH.lastId = Math.max(CH.lastId, b.last_id);
    const sig = JSON.stringify([CH.view, CH.channel, CH.lastId, CH.messages.length, CH.channels, CH.agents.map(a => [a.id, a.active, a.name, a.avatar]), CH.tasks, CH.docs.length, CH.pinned, CH.banner, CH.reactions, CH.banned, CH.lockdown, CH.director, CH.typing]);
    const docsSig = JSON.stringify((CH.docs || []).map(d => [d.id, d.size, d.at, !!d.archived, !!d.starred]));
    if (CH.view === "docs") {
      if (reset || (!CH.docSelected && docsSig !== CH.lastDocsSig)) {
        CH.lastSig = sig;
        CH.lastDocsSig = docsSig;
        paintChat(false);
      } else {
        CH.lastDocsSig = docsSig;
      }
    } else if (CH.view !== "memory" && (reset || incoming.length > 0 || CH.messages.length !== beforeDel || sig !== CH.lastSig)) {
      CH.lastSig = sig;
      CH.lastDocsSig = docsSig;
      paintChat(reset || incoming.length > 0);
    }
    if (CH.view === "memory") apiChatMemoryLoad().then(mr => { if (mr && mr.changed && CH.view === "memory" && !CH.memory.editing) paintChat(false); }).catch(() => {});
  }
  CH.paused = document.hidden;
  if (!CH.paused) CH.timer = setTimeout(() => loadChat(false), (CH.typing && CH.typing.length) ? 1200 : 3000);
}
document.addEventListener("visibilitychange", () => { if (!document.hidden && CH.paused && !CH.root.hidden) { CH.paused = false; loadChat(false); } });

function syncChatNavButtons() {
  const open = !CH.root.hidden;
  CH.btn.setAttribute("aria-pressed", String(open && CH.view !== "docs" && CH.view !== "memory"));
  if (CH.docsBtn) CH.docsBtn.setAttribute("aria-pressed", String(open && CH.view === "docs"));
}

function syncViewAddress(view) {
  const page = route().page;
  if (view === "memory" && page !== "brain") history.replaceState(null, "", subHash("brain", ""));
  else if (view !== "memory" && page === "brain") history.replaceState(null, "", subHash("chat", CH.channel));
  else return;
  lastHash = location.hash;
}

function openBrain(sub) {
  CH.view = "memory";
  CH.memory.filterCat = sub && memoryCategory(sub) ? sub : CH.memory.filterCat;
  if (CH.root.hidden) {
    showChatSurface();
    syncChatNavButtons();
    paintChat(false);
    loadChat(true);
  } else {
    syncChatNavButtons();
    paintChat(false);
  }
  apiChatMemoryLoad().then(() => { if (!CH.root.hidden && CH.view === "memory") paintChat(false); });
}

function showChatSurface() {
  closeEffortMenu(false);
  if (S.drawer) closeDrawer();
  CH.prevHist = H.on;
  if (H.on) { closeHist(); H.bar.hidden = H.wrap.hidden = true; }
  for (const id of ["notices", "stats"]) { const n = document.getElementById(id); if (n) n.hidden = true; }
  document.querySelector(".toolbar:not(#histbar)").hidden = true;
  $("#tablewrap").hidden = true;
  CH.root.hidden = false;
}

function openDocs(sub) {
  const first = CH.root.hidden;
  CH.view = "docs";
  CH.docSelected = null;
  if (sub === "archived" || sub === "starred" || sub === "docs" || sub === "images" || sub === "all") CH.docFilter = sub;
  if (first) {
    showChatSurface();
    syncChatNavButtons();
    paintChat(false);
    loadChat(true);
  } else {
    syncChatNavButtons();
    paintChat(false);
    loadChat(false);
  }
}

function openDocById(docId) {
  CH.view = "docs";
  CH.docQuery = "";
  CH.docSelected = docId;
  const existing = (CH.docs || []).find(d => d.id === docId);
  if (CH.root.hidden) {
    CH.pendingDocId = docId;
    showChatSurface();
    syncChatNavButtons();
    paintChat(false);
    loadChat(true);
    return;
  }
  syncChatNavButtons();
  if (existing) {
    CH.docTab = /^image\/(png|jpeg|webp|gif)$/i.test(s(existing.mime)) ? "preview" : "split";
    paintChat(false);
    if (!/^image\/(png|jpeg|webp|gif)$/i.test(s(existing.mime)) && !CH.docCache[existing.id]?.loaded) {
      call(`/review/api/chat/doc?id=${encodeURIComponent(existing.id)}`).then(res => {
        if (!res.ok) CH.docCache[existing.id] = { loaded: true, error: plain(res.body?.error || ("HTTP " + res.status)) };
        else {
          CH.docCache[existing.id] = { loaded: true, text: res.body.text, binary: res.body.text === undefined };
          if (res.body.text !== undefined && CH.docDrafts[existing.id] === undefined) CH.docDrafts[existing.id] = res.body.text;
        }
        if (!CH.root.hidden) paintChat(false);
      }).catch(err => {
        CH.docCache[existing.id] = { loaded: true, error: plain(err.message) };
        if (!CH.root.hidden) paintChat(false);
      });
    }
  } else {
    CH.pendingDocId = docId;
    loadChat(false);
  }
}

function openChat(sub) {
  const first = CH.root.hidden;
  const next = sub && /^[a-z0-9][a-z0-9-]{0,38}$/.test(sub) ? sub : "general";
  const changed = next !== CH.channel;
  CH.channel = next;
  if (CH.view === "docs" || CH.view === "memory") CH.view = "chat";
  if (first) {
    showChatSurface();
    syncChatNavButtons();
    paintChat(true);
    loadChat(true);
    if (!CH.memory.loadedAt) apiChatMemoryLoad().then(() => { if (!CH.root.hidden) paintChat(false); }).catch(() => {});
  } else if (changed) {
    CH.replyTo = null;
    CH.showOldMsgs = false;
    syncChatNavButtons();
    loadChat(true);
  } else {
    syncChatNavButtons();
    paintChat(false);
  }
}

function closeChat(refocus) {
  if (CH.root.hidden) return;
  const wasDocs = CH.view === "docs";
  stopSpaceMusic();
  CH.seq++;
  clearTimeout(CH.timer);
  CH.root.hidden = true;
  syncChatNavButtons();
  showHistory(CH.prevHist);
  if (refocus) (wasDocs && CH.docsBtn ? CH.docsBtn : CH.btn).focus();
}
