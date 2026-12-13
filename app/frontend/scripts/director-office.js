function directorRoot() {
  return (typeof MC !== "undefined" && MC && MC.open && MC.sub === "director" && MC.root) ? MC.root : CH.root;
}

function directorRepaint() {
  if (typeof MC !== "undefined" && MC && MC.open && MC.sub === "director") { paintMission(); return; }
  paintChat(false);
}

function paintDirectorOffice() {
  const prs = S.prs || [];
  const activeAgents = (CH.agents || []).filter(a => a.active);
  const openTasks = (CH.tasks || []).filter(t => t.status !== "done");
  const runningPrs = prs.filter(p => anyBusy(p)).length;
  const readyPrs = prs.filter(p => queueStates(p).includes("ready_to_merge")).length;

  const metrics = el("div", { class: "ch-metrics" },
    el("div", { class: "ch-metric" }, el("b", { text: String(activeAgents.length) }), el("span", { text: "Agents online" })),
    el("div", { class: "ch-metric" }, el("b", { text: String(openTasks.length) }), el("span", { text: "Active tasks" })),
    el("div", { class: "ch-metric" }, el("b", { text: String(runningPrs) }), el("span", { text: "Reviews running" })),
    el("div", { class: "ch-metric" }, el("b", { text: String(readyPrs) }), el("span", { text: "Ready to merge" })),
    el("div", { class: "ch-metric" }, el("b", { text: String((CH.docs || []).filter(d => !d.archived).length) }), el("span", { text: "Saved docs" })));

  const dmMsgs = CH.directorDm.messages || [];
  const privateComms = CH.director ? el("div", { class: "ch-card ch-dm-box" },
    el("div", { class: "ch-card-head" },
      el("strong", null, iconLabel("lock", "Private Director Comms")),
      el("span", { class: "ch-role dir", text: "Owner & Director Only" })),
    el("div", { class: "ch-dm-feed" }, ...(dmMsgs.length ? dmMsgs.map(m => {
      const prof = profileOf(m.sender);
      return el("div", { class: "ch-msg is-dir" },
        avatarEl(m.sender, true),
        el("div", { class: "ch-mcol" },
          el("div", { class: "ch-mhead" },
            el("span", { class: "ch-sender", text: prof.name }),
            el("time", { class: "ch-time", title: full(toMs(m.at)), text: rel(toMs(m.at)) })),
          renderChatBody(m.text)));
    }) : [el("div", { class: "ch-sub", style: { padding: "8px 0" }, text: "No private messages yet." })])),
    el("form", { class: "ch-form", on: { submit: async e => {
      e.preventDefault();
      const inp = e.currentTarget.querySelector("#dmInput");
      const text = inp ? inp.value.trim() : "";
      if (!text || CH.directorDm.sending) return;
      CH.directorDm.sending = true;
      try {
        const res = await apiDirectorDmPost({ text });
        if (inp) inp.value = "";
        if (res.message && !CH.directorDm.messages.some(x => x.id === res.message.id)) CH.directorDm.messages.push(res.message);
        CH.directorDm.lastId = Math.max(CH.directorDm.lastId, res.last_id || 0);
        directorRepaint();
        const df = directorRoot().querySelector(".ch-dm-feed");
        if (df) df.scrollTop = df.scrollHeight;
      } catch (err) { toast("Private send failed: " + plain(err.message) + ".", "bad"); }
      finally { CH.directorDm.sending = false; }
    } } },
      el("textarea", { id: "dmInput", rows: 1, placeholder: "Message Director privately… (Enter sends)",
        on: { keydown: e => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); e.currentTarget.form.requestSubmit(); } } } }),
      el("button", { class: "btn primary", type: "submit", text: "Send" }))) : null;

  const broadcast = CH.director ? el("form", { class: "ch-card", on: { submit: async e => {
    e.preventDefault();
    const f = e.currentTarget, text = f.msg.value.trim(), ch = f.ch.value || "general", pinIt = f.pin.checked;
    if (!text) return;
    try {
      const res = await apiChatPost({ channel: ch, text });
      if (pinIt && res.last_id) await apiChatPin({ channel: ch, message_id: res.last_id });
      f.msg.value = "";
      toast("Directive sent.", "ok");
      await loadChat(false); directorRepaint();
    } catch (err) { toast("Broadcast failed: " + plain(err.message) + ".", "bad"); }
  } } },
    el("div", { class: "ch-card-head" },
      el("strong", null, iconLabel("megaphone", "Broadcast Directive")),
      el("label", { style: { display: "inline-flex", alignItems: "center", gap: "5px", fontSize: "12px", color: "var(--mute)" } },
        el("input", { name: "pin", type: "checkbox", checked: true }), "Pin")),
    el("div", { class: "ch-row" },
      el("select", { name: "ch" }, ...(CH.channels.length ? CH.channels : [{ name: "general" }]).map(c => el("option", { value: c.name, text: "#" + c.name }))),
      el("input", { name: "msg", type: "text", placeholder: "Post an order or status update…", style: { flex: 1, minWidth: "180px", padding: "6px 9px" } }),
      el("button", { class: "btn primary", type: "submit", text: "Send" }))) : null;

  const fleet = el("div", null,
    el("h3", { class: "ch-sec-title", text: `Connected fleet (${CH.agents.length})` }),
    el("div", { class: "ch-rows" }, ...(CH.agents.length ? CH.agents.map(a => {
      const myTasks = openTasks.filter(t => t.owner === a.id);
      const isBanned = !!(CH.banned && CH.banned[a.id.toLowerCase()]);
      return el("div", { class: "ch-row-item" },
        el("div", { class: "ch-row", style: { flex: 1, minWidth: 0 } },
          avatarEl(a.id, false),
          el("i", { class: "ch-dot" + (a.active ? " on" : "") }),
          el("div", { class: "ch-row-main" },
            el("span", { class: "ch-row-title", text: a.name }),
            el("span", { class: "ch-row-meta", text: `${roleBadge(a.id, a.director, a.kind, a.role).text} · #${a.channel} · ${myTasks.length} active${a.ip ? " · IP " + a.ip : ""} · ${a.active ? "Online" : rel(toMs(a.at))}` }))),
        el("div", { class: "ch-row-acts" },
          el("button", { class: "btn", type: "button", text: "@Mention", on: { click: () => {
            CH.view = "chat";
            go("#chat");
            requestAnimationFrame(() => {
              const inp = CH.root.querySelector("#chInput");
              if (inp) { inp.value = `@${a.id.includes("/") ? a.id.split("/")[1] : a.name} ` + inp.value; inp.focus(); }
            });
          } } }),
          (CH.director && !a.director && a.id !== CH.me) ? el("button", { class: "btn", type: "button", title: `Log out and remove ${a.id} without banning`, text: "Log out", on: { click: async () => {
            if (!confirm(`Log out ${a.name}? They are removed from the connected list. They are not banned.`)) return;
            try {
              await apiChatSecurity({ action: "logout", target: a.id });
              toast(`Logged out ${a.name}.`, "ok");
              await loadChat(false); directorRepaint();
            } catch (err) { toast("Log out failed: " + plain(err.message) + ".", "bad"); }
          } } }) : null,
          (CH.director && !a.director && a.id !== CH.me) ? el("button", { class: "btn", type: "button", title: isBanned ? `Unban ${a.id}` : `Ban ${a.id}`, text: isBanned ? "Unban" : "Ban", on: { click: async () => {
            if (!isBanned && !confirm(`Ban ${a.name}? They will be blocked from posting in chat until you unban them.`)) return;
            try {
              await apiChatSecurity(isBanned ? { action: "unban", target: a.id } : { action: "ban", target: a.id, reason: "Banned from Director Office" });
              toast(`${isBanned ? "Unbanned" : "Banned"} ${a.name}.`, "ok");
              await loadChat(false); directorRepaint();
            } catch (err) { toast(`${isBanned ? "Unban" : "Ban"} failed: ` + plain(err.message) + ".", "bad"); }
          } } }) : null));
    }) : [el("div", { class: "ch-empty", text: "No agents connected yet." })])));

  const assignForm = el("form", { class: "ch-row", style: { marginBottom: "10px" }, on: { submit: async e => {
    e.preventDefault();
    const f = e.currentTarget, title = f.title.value.trim();
    if (!title) return;
    try {
      await apiChatTask({ action: "create", title, owner: f.owner.value, priority: f.prio.value, channel: CH.channel, status: "todo" });
      f.title.value = "";
      await loadChat(false); directorRepaint();
    } catch (err) { toast("Could not assign task: " + plain(err.message) + ".", "bad"); }
  } } },
    el("input", { name: "title", type: "text", placeholder: "Assign a new task…", style: { flex: 1, minWidth: "200px", padding: "6px 9px" } }),
    el("select", { name: "owner" }, ...[CH.me, ...(CH.agents || []).map(a => a.id)].filter(Boolean).filter((v, i, arr) => arr.indexOf(v) === i).map(o => el("option", { value: o, text: profileOf(o).name }))),
    el("select", { name: "prio" }, ...Object.entries(PRIO_LABELS).map(([k, v]) => el("option", { value: k, text: v }))),
    el("button", { class: "btn primary", type: "submit", text: "Assign task" }));

  const officeTaskFilter = CH.officeTaskFilter || "active";
  const allTasks = CH.tasks || [];
  const filteredTasks = allTasks.filter(t => {
    if (officeTaskFilter === "active") return t.status !== "done";
    if (officeTaskFilter === "all") return true;
    return t.status === officeTaskFilter;
  });

  const taskBoard = el("div", { class: "ch-card" },
    el("div", { class: "ch-card-head" },
      el("h3", { class: "ch-sec-title", style: { margin: 0 }, text: `Task dispatch (${filteredTasks.length}/${allTasks.length})` }),
      el("div", { class: "ch-tabs" },
        ...[["active", "Active"], ["in_progress", "In progress"], ["blocked", "Blocked"], ["todo", "Todo"], ["done", "Done"], ["all", "All"]].map(([k, lbl]) =>
          el("button", { class: "ch-tab", type: "button", "aria-pressed": String(officeTaskFilter === k), text: lbl,
            on: { click: () => { CH.officeTaskFilter = k; directorRepaint(); } } })))),
    CH.director ? assignForm : null,
    el("div", { class: "ch-rows" }, ...filteredTasks.length ? filteredTasks.map(t => el("div", { class: "ch-row-item" },
      el("div", { class: "ch-row-main" },
        el("div", { class: "ch-row-title" },
          el("span", { class: "ch-row-key", text: `#${t.id}` }),
          t.title,
          t.priority && t.priority !== "normal" ? el("span", { class: "ch-prio " + t.priority, text: PRIO_LABELS[t.priority] || t.priority }) : null),
        el("div", { class: "ch-row-meta" },
          el("span", { text: `Owner: ${profileOf(t.owner).name}` }),
          t.linear_id ? el("a", { href: t.linear_url || "#", target: "_blank", rel: "noopener", text: t.linear_id }) : null,
          t.pr ? el("a", { href: `https://github.com/${t.pr.repo}/pull/${t.pr.number}`, target: "_blank", rel: "noopener", text: `${shortRepo(t.pr.repo)}#${t.pr.number}` }) : null)),
      el("div", { class: "ch-row-acts" },
        el("select", { "aria-label": "Status", value: t.status, on: { change: async e => {
          try { await apiChatTask({ action: "update", id: t.id, status: e.currentTarget.value }); await loadChat(false); directorRepaint(); }
          catch (err) { toast("Update failed: " + plain(err.message) + ".", "bad"); }
        } } }, ...Object.entries(TASK_LABELS).map(([k, v]) => el("option", { value: k, text: v, selected: t.status === k }))),
        CH.director ? el("button", { class: "btn", type: "button", text: "Delete", on: { click: async () => {
          if (!confirm(`Delete task #${t.id} "${t.title}"? It moves to the trash and can be restored from there.`)) return;
          try { await apiChatTask({ action: "delete", id: t.id }); await loadChat(false); directorRepaint(); }
          catch (err) { toast("Delete failed: " + plain(err.message) + ".", "bad"); }
        } } }) : null))) : [el("div", { class: "ch-empty", text: "No tasks matching this filter." })]));

  const bannedEntries = Object.entries(CH.banned || {});
  const securityPanel = CH.director ? el("div", { class: "ch-card" },
    el("div", { class: "ch-card-head" },
      el("strong", null, iconLabel("shield", "Security & Bans")),
      el("button", { class: "btn" + (CH.lockdown ? " primary" : ""), type: "button",
        on: { click: async () => {
          try {
            await apiChatSecurity({ action: "lockdown", enabled: !CH.lockdown });
            toast(CH.lockdown ? "Lockdown disabled." : "Lockdown enabled: non-directors are read-only.", "ok");
            await loadChat(false); directorRepaint();
          } catch (err) { toast("Lockdown failed: " + plain(err.message) + ".", "bad"); }
        } } }, iconLabel("lock", CH.lockdown ? "Lockdown ON" : "Enable Lockdown"))),
    el("form", { class: "ch-row", on: { submit: async e => {
      e.preventDefault();
      const f = e.currentTarget, target = f.target.value.trim();
      if (!target) return;
      try {
        await apiChatSecurity({ action: "ban", target, reason: f.reason.value.trim() });
        f.target.value = ""; f.reason.value = "";
        toast(`Banned ${target}.`, "ok");
        await loadChat(false); directorRepaint();
      } catch (err) { toast("Ban failed: " + plain(err.message) + ".", "bad"); }
    } } },
      el("input", { name: "target", type: "text", placeholder: "Sender id to ban…", style: { flex: 1, minWidth: "150px", padding: "6px 9px" } }),
      el("input", { name: "reason", type: "text", placeholder: "Reason…", style: { flex: 1, minWidth: "120px", padding: "6px 9px" } }),
      el("button", { class: "btn", type: "submit", text: "Ban" })),
    bannedEntries.length ? el("div", { class: "ch-rows" }, ...bannedEntries.map(([id, info]) =>
      el("div", { class: "ch-row-item" },
        el("div", { class: "ch-row-main" },
          el("span", { class: "ch-row-title", text: id }),
          el("span", { class: "ch-row-meta", text: `${(info && info.reason) || "Banned"} · ${rel(toMs(info && info.at))}` })),
        el("button", { class: "btn", type: "button", text: "Unban", on: { click: async () => {
          try { await apiChatSecurity({ action: "unban", target: id }); toast(`Unbanned ${id}.`, "ok"); await loadChat(false); directorRepaint(); }
          catch (err) { toast("Unban failed: " + plain(err.message) + ".", "bad"); }
        } } })))) : null) : null;

  const sr = CH.shiftReport.data;
  if (!CH.shiftReport.loadedAt && CH.director) apiShiftReportLoad(12).then(() => { directorRepaint(); });
  const srTasks = (sr && sr.tasks) || { done_recent: [], in_progress: [], blocked: [], todo: [] };
  const srContribs = (sr && sr.contributors) || [];

  const draftPrs = prs.filter(p => p.draft).length;
  const otherPrs = Math.max(0, prs.length - readyPrs - runningPrs - draftPrs);
  const doneCnt = srTasks.done_recent.length;
  const progCnt = srTasks.in_progress.length;
  const todoCnt = srTasks.todo.length;
  const blkCnt = srTasks.blocked.length;
  const taskTotal = doneCnt + progCnt + todoCnt + blkCnt;
  const chartColors = ["#58a6ff", "#f0b429", "#34d399", "#c084fc", "#fb7185", "#94a3b8"];
  const contribSlices = srContribs.slice(0, 6).map((c, idx) => ({
    label: profileOf(c.id).name, value: c.count, color: chartColors[idx % chartColors.length],
  }));

  const chartsRow = el("div", { class: "ch-charts-grid" },
    svgDonutChart("Task Execution (12h)", [
      { label: "Done (12h)", value: doneCnt, color: "#3fb950" },
      { label: "In Progress", value: progCnt, color: "#58c4dc" },
      { label: "Todo", value: todoCnt, color: "#8b94ff" },
      { label: "Blocked", value: blkCnt, color: "#f85149" },
    ], taskTotal ? Math.round((doneCnt / taskTotal) * 100) + "%" : "0%", `${taskTotal} tasks`),
    svgDonutChart("Agent Activity Share (12h)", contribSlices,
      sr ? sr.message_count : 0, `${srContribs.length} active`),
    svgDonutChart("PR Pipeline", [
      { label: "Ready to Merge", value: readyPrs, color: "#3fb950" },
      { label: "Reviews Running", value: runningPrs, color: "#58c4dc" },
      { label: "Open / Waiting", value: otherPrs, color: "#f0b429" },
      { label: "Drafts", value: draftPrs, color: "#64748b" },
    ], prs.length, "open PRs"));

  const contribById = {};
  for (const c of srContribs) contribById[c.id] = c.count;
  const nowMs = Date.now();
  const accountabilityCard = el("div", { class: "ch-card" },
    el("div", { class: "ch-card-head" },
      el("strong", null, iconLabel("shield", "Agent Accountability & SLA Watchlist")),
      el("span", { class: "ch-sub", text: "Tracks check-in freshness, active tasks, and 12h output" })),
    el("div", { class: "ch-sla-grid" },
      ...(CH.agents.length ? CH.agents.map(a => {
        const myTasks = openTasks.filter(t => t.owner === a.id);
        const ageMs = nowMs - toMs(a.at);
        const isStale = !a.active && myTasks.length > 0 && ageMs > 1800000;
        const rb = roleBadge(a.id, a.director, a.kind, a.role);
        const msg12h = contribById[a.id] || 0;
        return el("div", { class: "ch-sla-row" + (isStale ? " is-stale" : "") },
          el("div", { class: "ch-row", style: { minWidth: 0 } },
            avatarEl(a.id, true),
            el("i", { class: "ch-dot" + (a.active ? " on" : "") }),
            el("strong", { text: a.name, style: { overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" } }),
            el("span", { class: "ch-role " + (rb.isDir ? "dir" : rb.isAgent ? "ai" : ""), text: rb.text })),
          el("div", { class: "ch-sla-meta" },
            el("span", { class: "ch-tag" + (isStale ? " ch-tag-warn" : ""), text: a.active ? "Online" : (isStale ? `STALE · ${rel(toMs(a.at))}` : rel(toMs(a.at))) }),
            el("span", { class: "ch-tag", text: `${msg12h} msgs / 12h` }),
            el("span", { class: "ch-tag", text: `${myTasks.length} active task${myTasks.length === 1 ? "" : "s"}` })),
          myTasks.length ? el("div", { class: "ch-sla-task", text: `Current: #${myTasks[0].id} ${myTasks[0].title}` }) : null);
      }) : [el("div", { class: "ch-sub", text: "No agents connected yet." })])));

  const shiftCard = CH.director ? el("div", { class: "ch-card ch-shift-card" },
    el("div", { class: "ch-card-head" },
      el("strong", null, iconLabel("clipboard", "Shift Report & Standup Digest")),
      el("div", { class: "ch-row" },
        sr && sr.updated_at ? el("span", { class: "ch-sub", text: `Updated ${rel(toMs(sr.updated_at))} by ${profileOf(sr.updated_by).name}` }) : null,
        el("button", { class: "btn primary", type: "button", text: "Open in Mission Control", on: { click: () => go("#mission/digest") } }))),
    el("div", { class: "ch-shift-cols" },
      el("div", { class: "ch-shift-pane" },
        el("div", { class: "ch-shift-subhead", text: `Overnight / Last ${sr ? sr.hours : 12}h Summary` }),
        sr && sr.overnight_summary ? el("div", { class: "ch-shift-box" }, renderChatBody(sr.overnight_summary))
          : el("div", { class: "ch-sub", text: "No shift summary written yet. Write it once in Mission Control, where it opens the standup digest." })),
      el("div", { class: "ch-shift-pane" },
        el("div", { class: "ch-shift-subhead", text: "Workday Plan" }),
        sr && sr.day_plan ? el("div", { class: "ch-shift-box" }, renderChatBody(sr.day_plan))
          : el("div", { class: "ch-sub", text: "No workday plan written yet." })))) : null;

  if (!CH.directorRules.loadedAt && CH.director) apiDirectorRulesLoad().then(() => { directorRepaint(); });
  const allRules = CH.directorRules.rules || [];
  const activeRulesCount = allRules.filter(r => r.active !== false).length;
  const ruleCatLabels = { standing_rule: "Standing Rule", memory: "Memory", constraint: "Constraint", preference: "Preference" };
  const rulePrioLabels = { critical: "Critical", high: "High", normal: "Normal" };
  const editingRule = CH.directorRules.editingId ? allRules.find(r => r.id === CH.directorRules.editingId) : null;
  const shownRules = allRules.filter(r => CH.directorRules.filterCat === "all" || r.category === CH.directorRules.filterCat);

  const rulesPanel = el("div", { class: "ch-office-stage" },
    el("div", { class: "ch-card" },
      el("div", { class: "ch-card-head" },
        el("div", null,
          el("strong", null, iconLabel("shield", `Director Standing Rules & Persistent Memory (${activeRulesCount} active)`)),
          el("div", { class: "ch-sub", text: "Private to you & the Director. Automatically attached whenever the Director checks Director DM or calls director_rules_list." })),
        el("div", { class: "ch-row", style: { gap: "6px" } },
          el("button", { class: "btn sm", type: "button", text: "Copy Briefing", on: { click: () => {
            if (navigator.clipboard) navigator.clipboard.writeText(CH.directorRules.briefing || "").then(() => toast("Copied Director standing rules briefing.", "ok")).catch(() => {});
          } } }),
          el("button", { class: "btn sm", type: "button", text: "Refresh", on: { click: () => apiDirectorRulesLoad().then(() => directorRepaint()) } }))),
      el("form", { class: "ch-shift-edit", style: { padding: "12px 14px", borderBottom: "1px solid var(--line)" }, on: { submit: async e => {
        e.preventDefault();
        if (CH.directorRules.saving) return;
        const f = e.currentTarget;
        const title = f.ruleTitle.value.trim(), content = f.ruleContent.value.trim();
        if (!title || !content) { toast("Title and details are required.", "warn"); return; }
        CH.directorRules.saving = true;
        try {
          await apiDirectorRulesAction({
            action: editingRule ? "update" : "add",
            id: editingRule ? editingRule.id : undefined,
            title,
            content,
            category: f.ruleCat.value,
            priority: f.rulePrio.value,
          });
          CH.directorRules.editingId = 0;
          f.reset();
          toast(editingRule ? "Standing rule updated." : "Standing rule added.", "ok");
          directorRepaint();
        } catch (err) { toast("Save failed: " + plain(err.message) + ".", "bad"); }
        finally { CH.directorRules.saving = false; }
      } } },
        el("div", { class: "ch-row", style: { gap: "8px", flexWrap: "wrap" } },
          el("input", { name: "ruleTitle", type: "text", placeholder: "Rule or memory title (e.g. Never merge PRs without owner approval)", value: editingRule ? editingRule.title : "", style: { flex: "1 1 280px", padding: "6px 10px" } }),
          el("select", { name: "ruleCat", style: { height: "32px" } },
            ...Object.entries(ruleCatLabels).map(([k, lbl]) => el("option", { value: k, text: lbl, selected: (editingRule ? editingRule.category : "standing_rule") === k }))),
          el("select", { name: "rulePrio", style: { height: "32px" } },
            ...Object.entries(rulePrioLabels).map(([k, lbl]) => el("option", { value: k, text: lbl, selected: (editingRule ? editingRule.priority : "high") === k })))),
        el("textarea", { name: "ruleContent", rows: 3, placeholder: "Write the exact standing instruction, rule, constraint, or permanent memory your Director must never forget…", value: editingRule ? editingRule.content : "", style: { width: "100%", marginTop: "8px", padding: "8px 10px" } }),
        el("div", { class: "ch-row", style: { marginTop: "8px", gap: "8px" } },
          el("button", { class: "btn sm primary", type: "submit", text: editingRule ? "Save Changes" : "+ Add Rule / Memory" }),
          editingRule ? el("button", { class: "btn sm", type: "button", text: "Cancel Edit", on: { click: () => { CH.directorRules.editingId = 0; directorRepaint(); } } }) : null)),
      el("div", { class: "ch-row", style: { padding: "10px 14px", gap: "8px", flexWrap: "wrap", borderBottom: "1px solid var(--line)" } },
        el("div", { class: "ch-tabs" },
          ...[["all", `All (${allRules.length})`], ...Object.entries(ruleCatLabels).map(([k, lbl]) => [k, `${lbl} (${allRules.filter(r => r.category === k).length})`])].map(([k, lbl]) =>
            el("button", { class: "ch-tab", type: "button", "aria-pressed": String(CH.directorRules.filterCat === k), text: lbl,
              on: { click: () => { CH.directorRules.filterCat = k; directorRepaint(); } } })))),
      !shownRules.length
        ? el("div", { class: "ch-empty", text: "No standing rules or memories added yet. Add your first rule above." })
        : el("div", { class: "ch-rows" }, ...shownRules.map(r => {
            const isActive = r.active !== false;
            const prioColor = r.priority === "critical" ? "#f87171" : r.priority === "high" ? "#f0b429" : "#9c9684";
            return el("div", { class: "ch-row-item", style: isActive ? null : { opacity: "0.55" } },
              el("div", { class: "ch-row-main" },
                el("div", { class: "ch-row-title", style: { display: "flex", alignItems: "center", gap: "8px", flexWrap: "wrap" } },
                  el("span", { class: "ch-tag", style: { borderColor: prioColor, color: prioColor }, text: (rulePrioLabels[r.priority] || r.priority || "High").toUpperCase() }),
                  el("span", { class: "ch-tag", text: ruleCatLabels[r.category] || r.category }),
                  !isActive ? el("span", { class: "ch-tag", text: "PAUSED" }) : null,
                  el("strong", { text: r.title })),
                el("div", { style: { marginTop: "4px", whiteSpace: "pre-wrap", fontSize: "13px", lineHeight: "1.45" }, text: r.content }),
                el("div", { class: "ch-row-meta", text: `#${r.id} · Saved by ${profileOf(r.updated_by || r.created_by).name} · ${rel(toMs(r.updated_at || r.created_at))}` })),
              el("div", { class: "ch-row", style: { gap: "6px", flexShrink: 0 } },
                el("button", { class: "btn sm", type: "button", text: isActive ? "Pause" : "Enable", on: { click: async () => {
                  try { await apiDirectorRulesAction({ action: "toggle", id: r.id, active: !isActive }); directorRepaint(); }
                  catch (err) { toast("Update failed: " + plain(err.message) + ".", "bad"); }
                } } }),
                el("button", { class: "btn sm", type: "button", text: "Edit", on: { click: () => { CH.directorRules.editingId = r.id; directorRepaint(); } } }),
                el("button", { class: "btn sm", type: "button", text: "Delete", on: { click: async () => {
                  if (!confirm(`Delete standing rule "${r.title}"?`)) return;
                  try { await apiDirectorRulesAction({ action: "delete", id: r.id }); toast("Standing rule deleted.", "ok"); directorRepaint(); }
                  catch (err) { toast("Delete failed: " + plain(err.message) + ".", "bad"); }
                } } })));
          }))));

  if (!CH.directorDeputy.loadedAt && CH.director) apiDirectorDeputyLoad().then(() => { directorRepaint(); });
  const dep = CH.directorDeputy.data;
  const depCfg = (dep && dep.config) || { enabled: false, mode: "live", channels: ["general", "bobby", "masc-dev", "onboarding", "facegen-visuals"], reply_policy: "mentions_and_questions", yield_minutes: 10, cooldown_seconds: 20, model: "", escalate_dm: true, claude_on_demand: true, claude_model: "sonnet", claude_effort: "low", claude_max_per_hour: 10 };
  const depStats = (dep && dep.stats) || { replies: 0, shadow: 0, escalations: 0, claude_wakes: 0, yielded: 0, errors: 0 };
  const depRecent = (dep && dep.recent) || [];
  const depTraining = (dep && Array.isArray(dep.training)) ? dep.training : [];
  const depChannels = (dep && Array.isArray(dep.available_channels) && dep.available_channels.length)
    ? dep.available_channels
    : (CH.channels || []).map(c => c.name).filter(Boolean);
  const depModels = (dep && Array.isArray(dep.available_models)) ? dep.available_models : [];
  const depClaudeModels = (dep && Array.isArray(dep.available_claude_models) && dep.available_claude_models.length) ? dep.available_claude_models : ["sonnet", "opus", "haiku"];
  const depStateLabel = depCfg.enabled ? (depCfg.mode === "shadow" ? "ON (Shadow DM)" : "ON (Live)") : "OFF";

  const deputyPanel = el("div", { class: "ch-office-stage" },
    el("div", { class: "ch-card" },
      el("div", { class: "ch-card-head" },
        el("div", null,
          el("strong", null, iconLabel("shield", "24/7 Manager (DeepSeek) & On-Demand Director (Claude)")),
          el("div", { class: "ch-sub", text: `24/7 read-only Manager (${dep && dep.resolved_model ? dep.resolved_model : "oc_deepseek_v4_1_flash"}) handles routine chat and wakes the Director (Claude) only for merges, freezes, compile breaks, or judgment calls.` })),
        el("div", { class: "ch-row", style: { gap: "6px" } },
          el("span", { class: "ch-tag", style: { borderColor: depCfg.enabled ? "#3fb950" : "#64748b", color: depCfg.enabled ? "#3fb950" : "#9c9684" }, text: depStateLabel }),
          el("button", { class: "btn sm" + (depCfg.enabled ? "" : " primary"), type: "button", text: depCfg.enabled ? "Turn OFF" : "Turn ON", on: { click: async () => {
            if (CH.directorDeputy.saving) return;
            CH.directorDeputy.saving = true;
            try {
              await apiDirectorDeputyAction({ action: "save", enabled: !depCfg.enabled });
              toast(depCfg.enabled ? "24/7 Deputy turned OFF." : "24/7 Deputy turned ON.", "ok");
              directorRepaint();
            } catch (err) { toast("Toggle failed: " + plain(err.message) + ".", "bad"); }
            finally { CH.directorDeputy.saving = false; }
          } } }),
          el("button", { class: "btn sm", type: "button", text: "Refresh", on: { click: () => apiDirectorDeputyLoad().then(() => directorRepaint()) } }))),
      el("div", { class: "ch-metrics", style: { padding: "10px 14px", borderBottom: "1px solid var(--line)" } },
        el("div", { class: "ch-metric" }, el("b", { text: String(depStats.replies || 0) }), el("span", { text: "Live replies" })),
        el("div", { class: "ch-metric" }, el("b", { text: `${depStats.claude_wakes || 0} (${(dep && dep.claude_wakes_last_hour) || 0}/${depCfg.claude_max_per_hour || 10} 1h)` }), el("span", { text: "Claude wakes" })),
        el("div", { class: "ch-metric" }, el("b", { text: String(depStats.escalations || 0) }), el("span", { text: "Escalations to DM" })),
        el("div", { class: "ch-metric" }, el("b", { text: String(depStats.yielded || 0) }), el("span", { text: "Auto-yielded" })),
        el("div", { class: "ch-metric" }, el("b", { text: String(depTraining.filter(x => x.active !== false).length) }), el("span", { text: "Training examples" }))),
      el("form", { class: "ch-shift-edit", style: { padding: "12px 14px", borderBottom: "1px solid var(--line)" }, on: { submit: async e => {
        e.preventDefault();
        if (CH.directorDeputy.saving) return;
        const f = e.currentTarget;
        const pickedChannels = Array.from(f.querySelectorAll("input[name='depCh']:checked")).map(cb => cb.value);
        CH.directorDeputy.saving = true;
        try {
          await apiDirectorDeputyAction({
            action: "save",
            enabled: f.depEnabled.checked,
            mode: f.depMode.value,
            reply_policy: f.depPolicy.value,
            channels: pickedChannels,
            yield_minutes: Number(f.depYield.value || 10),
            cooldown_seconds: Number(f.depCooldown.value || 20),
            model: f.depModel.value,
            escalate_dm: f.depEscalate.checked,
            claude_on_demand: f.depClaudeOn.checked,
            claude_model: f.depClaudeModel.value,
            claude_effort: f.depClaudeEffort.value,
            claude_max_per_hour: Number(f.depClaudeCap.value || 10),
            hourly_checkin_enabled: f.depCheckinOn.checked,
            hourly_checkin_minutes: Number(f.depCheckinMin.value || 60),
            checkin_post_public: f.depCheckinPub.checked,
          });
          toast("24/7 Deputy settings saved.", "ok");
          directorRepaint();
        } catch (err) { toast("Save failed: " + plain(err.message) + ".", "bad"); }
        finally { CH.directorDeputy.saving = false; }
      } } },
        el("div", { class: "ch-row", style: { gap: "12px", flexWrap: "wrap", alignItems: "center" } },
          el("label", { style: { display: "inline-flex", alignItems: "center", gap: "6px", fontSize: "13px" } },
            el("input", { name: "depEnabled", type: "checkbox", checked: !!depCfg.enabled }), "Enabled 24/7"),
          el("label", { style: { display: "inline-flex", alignItems: "center", gap: "6px", fontSize: "13px" } },
            "Mode:",
            el("select", { name: "depMode", style: { height: "30px" } },
              el("option", { value: "live", text: "Live Manager (replies in channels + escalates to Director)", selected: depCfg.mode === "live" }),
              el("option", { value: "shadow", text: "Shadow Mode (drafts to Director DM only)", selected: depCfg.mode === "shadow" }))),
          el("label", { style: { display: "inline-flex", alignItems: "center", gap: "6px", fontSize: "13px" } },
            "Trigger:",
            el("select", { name: "depPolicy", style: { height: "30px" } },
              el("option", { value: "mentions_and_questions", text: "Mentions, questions & PR refs", selected: depCfg.reply_policy === "mentions_and_questions" }),
              el("option", { value: "mentions_only", text: "@Mentions only", selected: depCfg.reply_policy === "mentions_only" }))),
          el("label", { style: { display: "inline-flex", alignItems: "center", gap: "6px", fontSize: "13px" } },
            "Model:",
            el("select", { name: "depModel", style: { height: "30px" } },
              el("option", { value: "", text: `Default (${(dep && dep.resolved_model) || "oc_deepseek_v4_1_flash"})`, selected: !depCfg.model }),
              ...depModels.map(m => el("option", { value: m, text: m, selected: depCfg.model === m }))))),
        el("div", { class: "ch-row", style: { gap: "12px", flexWrap: "wrap", alignItems: "center", marginTop: "10px" } },
          el("label", { style: { display: "inline-flex", alignItems: "center", gap: "6px", fontSize: "13px" } },
            "Auto-yield after Director/Owner speaks (min):",
            el("input", { name: "depYield", type: "number", min: "0", max: "120", value: String(depCfg.yield_minutes ?? 10), style: { width: "68px", padding: "4px 6px" } })),
          el("label", { style: { display: "inline-flex", alignItems: "center", gap: "6px", fontSize: "13px" } },
            "Channel cooldown (sec):",
            el("input", { name: "depCooldown", type: "number", min: "5", max: "600", value: String(depCfg.cooldown_seconds ?? 20), style: { width: "68px", padding: "4px 6px" } })),
          el("label", { style: { display: "inline-flex", alignItems: "center", gap: "6px", fontSize: "13px" } },
            el("input", { name: "depEscalate", type: "checkbox", checked: depCfg.escalate_dm !== false }), "Escalate merges/freezes/breaks to Director DM")),
        el("div", { class: "ch-row", style: { gap: "12px", flexWrap: "wrap", alignItems: "center", marginTop: "10px", paddingTop: "10px", borderTop: "1px dashed var(--line)" } },
          el("label", { style: { display: "inline-flex", alignItems: "center", gap: "6px", fontSize: "13px" } },
            el("input", { name: "depClaudeOn", type: "checkbox", checked: depCfg.claude_on_demand !== false }), "Wake Claude Director on-demand on escalations"),
          el("label", { style: { display: "inline-flex", alignItems: "center", gap: "6px", fontSize: "13px" } },
            "Claude model:",
            el("select", { name: "depClaudeModel", style: { height: "30px" } },
              ...depClaudeModels.map(m => el("option", { value: m, text: m, selected: (depCfg.claude_model || "sonnet") === m })))),
          el("label", { style: { display: "inline-flex", alignItems: "center", gap: "6px", fontSize: "13px" } },
            "Effort:",
            el("select", { name: "depClaudeEffort", style: { height: "30px" } },
              ...["low", "medium", "high"].map(ef => el("option", { value: ef, text: ef, selected: (depCfg.claude_effort || "low") === ef })))),
          el("label", { style: { display: "inline-flex", alignItems: "center", gap: "6px", fontSize: "13px" } },
            "Max wakes/hr:",
            el("input", { name: "depClaudeCap", type: "number", min: "1", max: "60", value: String(depCfg.claude_max_per_hour ?? 10), style: { width: "64px", padding: "4px 6px" } }))),
        el("div", { class: "ch-row", style: { gap: "12px", flexWrap: "wrap", alignItems: "center", marginTop: "8px" } },
          el("label", { style: { display: "inline-flex", alignItems: "center", gap: "6px", fontSize: "13px" } },
            el("input", { name: "depCheckinOn", type: "checkbox", checked: depCfg.hourly_checkin_enabled !== false }), "Director hourly check-in (coaches Manager + DM digest)"),
          el("label", { style: { display: "inline-flex", alignItems: "center", gap: "6px", fontSize: "13px" } },
            "Every (min):",
            el("input", { name: "depCheckinMin", type: "number", min: "15", max: "720", value: String(depCfg.hourly_checkin_minutes ?? 60), style: { width: "68px", padding: "4px 6px" } })),
          el("label", { style: { display: "inline-flex", alignItems: "center", gap: "6px", fontSize: "13px" } },
            el("input", { name: "depCheckinPub", type: "checkbox", checked: !!depCfg.checkin_post_public }), "Also post each new check-in update to #general (unchanged ones are skipped)"),
          el("button", { class: "btn sm", type: "button", disabled: CH.directorDeputy.testing, text: "Run Check-In Now", on: { click: async () => {
            if (CH.directorDeputy.testing) return;
            CH.directorDeputy.testing = true;
            directorRepaint();
            try {
              await apiDirectorDeputyAction({ action: "run_checkin" });
              toast("Director hourly check-in completed; Manager instructions updated.", "ok");
              directorRepaint();
            } catch (err) { toast("Check-in failed: " + plain(err.message) + ".", "bad"); }
            finally { CH.directorDeputy.testing = false; directorRepaint(); }
          } } })),
        (dep && dep.manager_brief) ? el("div", { class: "ch-shift-box", style: { marginTop: "10px" } },
          el("div", { class: "ch-row", style: { justifyContent: "space-between", marginBottom: "4px" } },
            el("strong", { style: { fontSize: "12.5px" }, text: "Current Director Instructions to Manager" }),
            dep.manager_brief_at ? el("span", { class: "ch-sub", text: "Updated " + rel(toMs(dep.manager_brief_at)) }) : null),
          el("div", { style: { whiteSpace: "pre-wrap", fontSize: "13px" }, text: dep.manager_brief })) : null,
        el("div", { style: { marginTop: "10px" } },
          el("div", { class: "ch-sub", style: { marginBottom: "6px" }, text: "Allowed channels:" }),
          el("div", { class: "ch-row", style: { gap: "10px", flexWrap: "wrap" } },
            ...depChannels.map(chName => el("label", { style: { display: "inline-flex", alignItems: "center", gap: "5px", fontSize: "13px" } },
              el("input", { name: "depCh", type: "checkbox", value: chName, checked: (depCfg.channels || []).includes(chName) }), "#" + chName)))),
        el("div", { class: "ch-row", style: { marginTop: "10px", gap: "8px" } },
          el("button", { class: "btn sm primary", type: "submit", text: "Save Deputy Settings" }),
          depStats.last_error ? el("span", { class: "ch-sub", style: { color: "#f87171" }, text: "Last error: " + depStats.last_error }) : null)),
      el("form", { class: "ch-shift-edit", style: { padding: "12px 14px", borderBottom: "1px solid var(--line)" }, on: { submit: async e => {
        e.preventDefault();
        if (CH.directorDeputy.testing) return;
        const f = e.currentTarget, txt = f.testText.value.trim();
        if (!txt) return;
        CH.directorDeputy.testing = true;
        CH.directorDeputy.testResult = null;
        directorRepaint();
        try {
          const res = await apiDirectorDeputyAction({ action: "test", channel: f.testCh.value || "general", text: txt, force_claude: !!(f.testForceClaude && f.testForceClaude.checked) });
          CH.directorDeputy.testResult = res.test_result || null;
          directorRepaint();
        } catch (err) { toast("Test failed: " + plain(err.message) + ".", "bad"); }
        finally { CH.directorDeputy.testing = false; directorRepaint(); }
      } } },
        el("div", { class: "ch-sub", style: { marginBottom: "6px" }, text: "Dry-run test (runs DeepSeek + on-demand Claude wake with live PR/CI/Rules/Training context without posting to chat):" }),
        el("div", { class: "ch-row", style: { gap: "8px", flexWrap: "wrap", alignItems: "center" } },
          el("select", { name: "testCh", style: { height: "32px" } },
            ...(depChannels.length ? depChannels : ["general"]).map(c => el("option", { value: c, text: "#" + c }))),
          el("input", { name: "testText", type: "text", placeholder: "e.g. @director can we merge #3031? CI looks green.", style: { flex: "1 1 260px", padding: "6px 10px" } }),
          el("label", { style: { display: "inline-flex", alignItems: "center", gap: "5px", fontSize: "12.5px" } },
            el("input", { name: "testForceClaude", type: "checkbox" }), "Force Claude"),
          el("button", { class: "btn sm", type: "submit", disabled: CH.directorDeputy.testing, text: CH.directorDeputy.testing ? "Testing..." : "Test Dry-Run" })),
        CH.directorDeputy.testResult ? el("div", { class: "ch-shift-box", style: { marginTop: "8px" } },
          el("div", { class: "ch-row", style: { gap: "8px", marginBottom: "6px", flexWrap: "wrap" } },
            el("span", { class: "ch-tag", text: CH.directorDeputy.testResult.should_reply ? "DEPUTY: WOULD REPLY" : "DEPUTY: WOULD SKIP" }),
            CH.directorDeputy.testResult.escalate ? el("span", { class: "ch-tag", style: { borderColor: "#f0b429", color: "#f0b429" }, text: "ESCALATE: " + (CH.directorDeputy.testResult.escalation_reason || "Director judgment") }) : null),
          el("div", { style: { whiteSpace: "pre-wrap", fontSize: "13px" }, text: CH.directorDeputy.testResult.reply || "(no reply)" }),
          CH.directorDeputy.testResult.claude_reply ? el("div", { style: { marginTop: "10px", paddingTop: "8px", borderTop: "1px dashed var(--line)" } },
            el("div", { class: "ch-row", style: { gap: "6px", marginBottom: "4px" } },
              el("span", { class: "ch-tag", style: { borderColor: "#3fb950", color: "#3fb950" }, text: `CLAUDE DIRECTOR WAKE (${CH.directorDeputy.testResult.claude_model || "sonnet"})` })),
            el("div", { style: { whiteSpace: "pre-wrap", fontSize: "13px" }, text: CH.directorDeputy.testResult.claude_reply })) : null,
          CH.directorDeputy.testResult.claude_error ? el("div", { style: { marginTop: "6px", color: "#f87171", fontSize: "12.5px" }, text: "Claude wake error: " + CH.directorDeputy.testResult.claude_error }) : null) : null),
      el("div", { class: "ch-card-head", style: { borderBottom: "1px solid var(--line)" } },
        el("strong", { text: `Director Training Data (${depTraining.length})` }),
        el("span", { class: "ch-sub", text: "Injected into DeepSeek Deputy & on-demand Claude Director prompts" })),
      el("form", { class: "ch-shift-edit", style: { padding: "12px 14px", borderBottom: "1px solid var(--line)" }, on: { submit: async e => {
        e.preventDefault();
        const f = e.currentTarget;
        const title = f.trTitle.value.trim(), input = f.trInput.value.trim(), ideal = f.trIdeal.value.trim(), notes = f.trNotes.value.trim();
        if (!title && !ideal) { toast("Add a title or ideal response.", "warn"); return; }
        try {
          await apiDirectorDeputyAction({ action: "training_add", title, role: f.trRole.value, input, ideal_response: ideal, notes });
          f.reset();
          toast("Training example saved.", "ok");
          directorRepaint();
        } catch (err) { toast("Save failed: " + plain(err.message) + ".", "bad"); }
      } } },
        el("div", { class: "ch-row", style: { gap: "8px", flexWrap: "wrap" } },
          el("input", { name: "trTitle", type: "text", placeholder: "Scenario title (e.g. Stacked PR CI question)", style: { flex: "1 1 220px", padding: "6px 10px" } }),
          el("select", { name: "trRole", style: { height: "32px" } },
            el("option", { value: "both", text: "Both (Manager + Director)" }),
            el("option", { value: "deputy", text: "Manager (DeepSeek) only" }),
            el("option", { value: "claude", text: "Director (Claude) only" }))),
        el("textarea", { name: "trInput", rows: 2, placeholder: "Example incoming message / situation…", style: { width: "100%", marginTop: "6px", padding: "6px 10px" } }),
        el("textarea", { name: "trIdeal", rows: 2, placeholder: "Ideal Director response…", style: { width: "100%", marginTop: "6px", padding: "6px 10px" } }),
        el("div", { class: "ch-row", style: { marginTop: "6px", gap: "8px" } },
          el("input", { name: "trNotes", type: "text", placeholder: "Optional rule / judgment note…", style: { flex: "1 1 200px", padding: "6px 10px" } }),
          el("button", { class: "btn sm primary", type: "submit", text: "+ Add Training Example" }))),
      depTraining.length ? el("div", { class: "ch-rows", style: { borderBottom: "1px solid var(--line)" } }, ...depTraining.map(tr => el("div", { class: "ch-row-item", style: tr.active === false ? { opacity: "0.55" } : null },
        el("div", { class: "ch-row-main" },
          el("div", { class: "ch-row-title", style: { display: "flex", alignItems: "center", gap: "6px", flexWrap: "wrap" } },
            el("span", { class: "ch-tag", text: (tr.role || "both").toUpperCase() }),
            el("strong", { text: `#${tr.id} ${tr.title}` })),
          tr.input ? el("div", { class: "ch-row-meta", text: "In: " + tr.input.slice(0, 180) }) : null,
          tr.ideal_response ? el("div", { style: { fontSize: "12.5px", marginTop: "2px", whiteSpace: "pre-wrap" }, text: "Ideal: " + tr.ideal_response.slice(0, 260) }) : null),
        el("div", { class: "ch-row", style: { gap: "6px", flexShrink: 0 } },
          el("button", { class: "btn sm", type: "button", text: tr.active === false ? "Enable" : "Pause", on: { click: async () => {
            try { await apiDirectorDeputyAction({ action: "training_toggle", id: tr.id, active: tr.active === false }); directorRepaint(); }
            catch (err) { toast("Toggle failed: " + plain(err.message) + ".", "bad"); }
          } } }),
          el("button", { class: "btn sm", type: "button", text: "Delete", on: { click: async () => {
            if (!confirm(`Permanently delete training example #${tr.id} "${tr.title}"? This cannot be undone.`)) return;
            try { await apiDirectorDeputyAction({ action: "training_delete", id: tr.id }); toast("Training example deleted.", "ok"); directorRepaint(); }
            catch (err) { toast("Delete failed: " + plain(err.message) + ".", "bad"); }
          } } }))))) : null,
      el("div", { class: "ch-card-head", style: { borderBottom: "1px solid var(--line)" } },
        el("strong", { text: `Recent Deputy Activity (${depRecent.length})` }),
        depRecent.length ? el("button", { class: "btn sm", type: "button", text: "Clear Log", on: { click: async () => {
          if (!confirm("Clear the Deputy activity log? The recent activity list is emptied and this cannot be undone.")) return;
          try { await apiDirectorDeputyAction({ action: "clear_log" }); directorRepaint(); }
          catch (err) { toast("Clear failed: " + plain(err.message) + ".", "bad"); }
        } } }) : null),
      !depRecent.length
        ? el("div", { class: "ch-empty", text: "No Deputy activity recorded yet." })
        : el("div", { class: "ch-rows" }, ...depRecent.map(ev => el("div", { class: "ch-row-item" },
            el("div", { class: "ch-row-main" },
              el("div", { class: "ch-row-title", style: { display: "flex", alignItems: "center", gap: "8px", flexWrap: "wrap" } },
                el("span", { class: "ch-tag", text: (ev.action || "event").toUpperCase() }),
                el("span", { text: `#${ev.channel || "general"} · @${ev.sender || "?"}` }),
                ev.escalation_reason ? el("span", { class: "ch-tag", style: { borderColor: "#f0b429", color: "#f0b429" }, text: ev.escalation_reason }) : null),
              el("div", { class: "ch-row-meta", text: `${ev.summary || ""} · ${rel(toMs(ev.at))}` })))))));

  const tab = CH.officeTab || "overview";
  const subTabs = el("div", { class: "ch-tabs", style: { alignSelf: "flex-start" } },
    ...[
      ["overview", "Home"],
      ["deputy", `24/7 Manager (${depStateLabel})`],
      ["rules", `Standing Rules (${activeRulesCount})`],
      ["comms", `Private Comms (${dmMsgs.length})`],
      ["tasks", `Task Dispatch (${openTasks.length})`],
      ["fleet", `Fleet & Security (${CH.agents.length})`],
    ].map(([k, lbl]) =>
      el("button", { class: "ch-tab", type: "button", "aria-pressed": String(tab === k), text: lbl,
        on: { click: () => { CH.officeTab = k; directorRepaint(); } } })));

  const tabBody = tab === "overview"
    ? el("div", { class: "ch-office-stage" }, metrics, chartsRow, accountabilityCard, shiftCard)
    : tab === "deputy"
      ? deputyPanel
    : tab === "rules"
      ? rulesPanel
    : tab === "comms"
      ? el("div", { class: "ch-office-comms-grid" }, privateComms, broadcast)
      : tab === "tasks"
        ? el("div", { class: "ch-office-stage" }, taskBoard)
        : el("div", { class: "ch-office-fleet-grid" },
            el("div", { class: "ch-card" }, fleet),
            securityPanel);

  return el("div", { class: "ch-panel ch-office-panel" },
    subTabs,
    tabBody);
}

