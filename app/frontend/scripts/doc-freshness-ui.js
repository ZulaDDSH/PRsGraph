/* Feature #6 (Docs Vault Freshness) + Feature #3 (Goal <-> PR Auto-Linker & Dev Velocity) UI helpers.
 * Runs inside page.html's shared IIFE where el(), put(), api(), toast() are available.
 */
const DF_UI = (() => {
  const STATUS_LABEL = { fresh: "Fresh", drifted: "Drifted", stale: "Stale" };

  function safeHttpUrl(raw) {
    const u = String(raw || "").trim();
    return /^https?:\/\//i.test(u) ? u : "";
  }

  function shortRepoName(repo) {
    const r = String(repo || "").trim();
    if (!r) return "";
    const parts = r.split("/");
    return parts[parts.length - 1] || r;
  }

  function buildFreshnessTooltip(info) {
    const status = String(info.status || "").toLowerCase();
    const refs = Array.isArray(info.refs_found) ? info.refs_found : [];
    const missing = Array.isArray(info.missing_refs) ? info.missing_refs : [];
    const drifted = Array.isArray(info.drifted_refs) ? info.drifted_refs : [];
    const prs = Array.isArray(info.touched_by_prs) ? info.touched_by_prs : [];
    const lines = [];
    if (status === "stale") {
      lines.push("Missing from CodeGraph (" + missing.length + "): " + missing.slice(0, 8).join(", "));
      if (missing.length > 8) lines.push("...and " + (missing.length - 8) + " more");
    } else if (status === "drifted") {
      lines.push("Recently touched files (" + drifted.length + "): " + drifted.slice(0, 8).join(", "));
      if (prs.length) lines.push("PRs: " + prs.slice(0, 6).join(", "));
    } else if (status === "fresh") {
      lines.push("All " + refs.length + " code reference" + (refs.length === 1 ? "" : "s") + " verified in CodeGraph.");
    }
    return lines.join("\n");
  }

  /**
   * Renders a crisp Fresh / Drifted / Stale badge with tooltip listing missing or drifted files.
   * Returns null for untracked or empty info so callers can pass it directly to el()/put().
   */
  function renderFreshnessBadge(info) {
    if (!info || typeof info !== "object") return null;
    const status = String(info.status || "").toLowerCase();
    const label = STATUS_LABEL[status];
    if (!label) return null;
    const tip = buildFreshnessTooltip(info);
    return el("span", {
      class: "df-badge is-" + status,
      title: tip,
      "aria-label": label + (tip ? ": " + tip.replace(/\n/g, "; ") : ""),
    },
      el("span", { class: "df-dot", "aria-hidden": "true" }),
      el("span", { text: label })
    );
  }

  /**
   * Renders linked PR chips for a goal card plus an interactive suggestion banner
   * when a merged PR matches an incomplete goal.
   */
  function renderGoalPrStrip(prs, suggestion, onMarkDone) {
    const list = Array.isArray(prs) ? prs.filter(Boolean) : [];
    const hasSuggestion = Boolean(suggestion && suggestion.next_milestone_id);
    if (!list.length && !hasSuggestion) return null;

    const wrap = el("div", { class: "df-pr-strip" });

    if (list.length) {
      const chips = el("div", { class: "df-pr-chips" },
        el("span", { class: "df-pr-lbl", text: "Linked PRs" })
      );
      for (const pr of list) {
        const state = pr.merged ? "merged" : String(pr.state || "open").toLowerCase();
        const repoShort = shortRepoName(pr.repo);
        const tagText = (repoShort ? repoShort + "#" : "#") + (pr.number !== undefined && pr.number !== null ? pr.number : "?");
        const tip = [tagText, pr.title || "", "(" + state + ")"].filter(Boolean).join(" — ");
        const href = safeHttpUrl(pr.url);
        const chipKids = [
          el("span", { class: "df-pr-dot is-" + state, "aria-hidden": "true" }),
          el("span", { class: "df-pr-ref", text: tagText }),
          el("span", { class: "df-pr-state", text: state }),
        ];
        if (href) {
          chips.append(el("a", {
            class: "df-pr-chip is-" + state,
            href,
            target: "_blank",
            rel: "noopener noreferrer",
            title: tip,
          }, ...chipKids));
        } else {
          chips.append(el("span", {
            class: "df-pr-chip is-" + state,
            title: tip,
          }, ...chipKids));
        }
      }
      wrap.append(chips);
    }

    if (hasSuggestion) {
      const prNum = suggestion.pr_number !== undefined && suggestion.pr_number !== null ? "#" + suggestion.pr_number : "PR";
      const msText = String(suggestion.next_milestone_text || "next milestone");
      const msgText = "Merged PR " + prNum + " — mark '" + msText + "' done?";
      const banner = el("div", { class: "df-suggest", role: "status" });

      const actBtn = el("button", {
        type: "button",
        class: "df-suggest-btn",
        text: "Mark done",
        on: {
          click: async () => {
            if (typeof onMarkDone !== "function") return;
            actBtn.disabled = true;
            actBtn.textContent = "Saving...";
            try {
              await onMarkDone(suggestion);
              banner.remove();
            } catch (err) {
              actBtn.disabled = false;
              actBtn.textContent = "Mark done";
              if (typeof toast === "function") {
                toast("Could not mark milestone done.", "bad");
              }
            }
          },
        },
      });

      const dismissBtn = el("button", {
        type: "button",
        class: "df-suggest-x",
        "aria-label": "Dismiss suggestion",
        title: "Dismiss",
        text: "x",
        on: { click: () => banner.remove() },
      });

      put(banner,
        el("span", { class: "df-suggest-txt", text: msgText }),
        el("span", { class: "df-suggest-acts" }, actBtn, dismissBtn)
      );
      wrap.append(banner);
    }

    return wrap;
  }

  /**
   * Renders compact per-developer progress and PR velocity pills.
   */
  function renderVelocityStrip(velocity) {
    if (!velocity || typeof velocity !== "object") return null;
    const entries = Object.entries(velocity).filter(([, v]) => v && typeof v === "object");
    if (!entries.length) return null;

    entries.sort(([a], [b]) => {
      if (a === "unassigned" && b !== "unassigned") return 1;
      if (b === "unassigned" && a !== "unassigned") return -1;
      return a.toLowerCase().localeCompare(b.toLowerCase());
    });

    const strip = el("div", { class: "df-vel-strip", "aria-label": "Developer velocity" });
    for (const [owner, stats] of entries) {
      const pct = Math.max(0, Math.min(100, Number(stats.pct) || 0));
      const doneM = Number(stats.done_milestones) || 0;
      const totalM = Number(stats.total_milestones) || 0;
      const mergedPrs = Number(stats.linked_merged_prs) || 0;
      const openPrs = Number(stats.linked_open_prs) || 0;
      const activeG = Number(stats.active_goals) || 0;
      const doneG = Number(stats.done_goals) || 0;

      const tip = owner + ": " + doneG + " done / " + activeG + " active goals, "
        + doneM + "/" + totalM + " milestones (" + pct + "%), "
        + mergedPrs + " merged PRs, " + openPrs + " open PRs";

      const bar = el("span", { class: "df-vel-bar", "aria-hidden": "true" },
        el("span", { style: { width: pct + "%" } })
      );

      const pill = el("div", { class: "df-vel-pill", title: tip },
        el("strong", { class: "df-vel-who", text: owner }),
        bar,
        el("span", { class: "df-vel-pct", text: pct + "%" }),
        el("span", { class: "df-vel-meta", text: doneM + "/" + totalM + " ms" }),
        (mergedPrs || openPrs)
          ? el("span", { class: "df-vel-prs", text: mergedPrs + "m / " + openPrs + "o PR" })
          : null
      );
      strip.append(pill);
    }
    return strip;
  }

  return {
    renderFreshnessBadge,
    renderGoalPrStrip,
    renderVelocityStrip,
  };
})();

if (typeof window !== "undefined") {
  window.DF_UI = DF_UI;
}
