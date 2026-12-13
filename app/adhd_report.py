"""On-demand full-width HTML Code Audit Reports for Whole Repos and Goals.

Shows real structural code issues (not a recap of milestone titles):
- Cycle clusters, bidirectional loops, ranked spaghetti hotspots, god files,
  overcrowded flat folders, isolated/orphan files, and blueprint wiring gaps.
- Always 100% full viewport width (max-width: none) with responsive multi-column grids.
- Self-contained HTML with instant search, Warm Paper / Dark toggle, and Print/PDF.
"""
import datetime
import html
import time


def _esc(val):
    return html.escape(str(val or ""), quote=True)


def _safe_href(url):
    u = str(url or "").strip()
    if u.startswith(("https://", "http://", "#")):
        return _esc(u)
    return ""


def _fmt_time(ts=None):
    t = float(time.time() if ts is None else ts)
    return datetime.datetime.fromtimestamp(t, tz=datetime.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


_BASE_CSS = """
:root{--bg:#0e121a;--surf:#151b26;--surf2:#1b2332;--line:#283347;--ink:#e6dfc8;--ink2:#cbc4ae;--mute:#9a9483;--ok:#4ade80;--ok-bg:rgba(21,128,61,.18);--warn:#fbbf24;--warn-bg:rgba(180,83,9,.2);--bad:#f87171;--bad-bg:rgba(185,28,28,.2);--sig:#60a5fa;--sig-bg:rgba(37,99,235,.18);--font:Inter,system-ui,-apple-system,Segoe UI,sans-serif;--mono:ui-monospace,Cascadia Code,Consolas,monospace}
[data-theme="light"]{--bg:#faf7ef;--surf:#ffffff;--surf2:#f4efe2;--line:#dfd8c5;--ink:#1f1d18;--ink2:#443f35;--mute:#6e6759;--ok:#15803d;--ok-bg:#eafaf0;--warn:#b45309;--warn-bg:#fef6e0;--bad:#b91c1c;--bad-bg:#fdecec;--sig:#1d4ed8;--sig-bg:#eaf2ff}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);font:14.5px/1.5 var(--font);padding:20px clamp(16px,2vw,32px) 56px}
a{color:var(--sig);text-decoration:none}a:hover{text-decoration:underline}
.wrap{width:100%;max-width:none;display:flex;flex-direction:column;gap:18px}
.head{display:flex;flex-wrap:wrap;align-items:flex-end;justify-content:space-between;gap:12px;padding-bottom:14px;border-bottom:1px solid var(--line)}
.eyebrow{font-size:11px;font-weight:700;letter-spacing:.08em;color:var(--mute);text-transform:uppercase}
h1{margin:4px 0 0;font-size:24px;line-height:1.2;letter-spacing:-.02em}
.sub{margin:4px 0 0;font-size:13px;color:var(--mute)}
.acts{display:flex;gap:8px;flex-wrap:wrap;align-items:center}
.btn{height:34px;padding:0 13px;border-radius:8px;border:1px solid var(--line);background:var(--surf);color:var(--ink);font:600 13px/1 var(--font);cursor:pointer}
.btn:hover{border-color:var(--sig)}
.search{height:34px;width:280px;padding:0 11px;border-radius:8px;border:1px solid var(--line);background:var(--surf);color:var(--ink);font:inherit;font-size:13px}
.kpis{display:grid;grid-template-columns:repeat(6,minmax(0,1fr));gap:12px}
@media(max-width:1020px){.kpis{grid-template-columns:repeat(3,minmax(0,1fr))}}
@media(max-width:560px){.kpis{grid-template-columns:repeat(2,minmax(0,1fr))}}
.kpi{padding:14px 16px;border-radius:11px;background:var(--surf);border:1px solid var(--line);display:flex;flex-direction:column;gap:4px}
.kpi span{font-size:11px;font-weight:700;color:var(--mute);text-transform:uppercase;letter-spacing:.05em}
.kpi strong{font-size:26px;line-height:1.1;font-variant-numeric:tabular-nums}
.kpi.is-bad strong{color:var(--bad)}.kpi.is-ok strong{color:var(--ok)}.kpi.is-sig strong{color:var(--sig)}.kpi.is-warn strong{color:var(--warn)}
details.sec{border-radius:12px;background:var(--surf);border:1px solid var(--line);overflow:hidden}
details.sec summary{list-style:none;cursor:pointer;padding:14px 18px;display:flex;align-items:center;justify-content:space-between;gap:10px;font:700 15px/1.2 var(--font);background:var(--surf2)}
details.sec summary::-webkit-details-marker{display:none}
.sec-body{padding:16px 18px;display:flex;flex-direction:column;gap:12px}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(380px,1fr));gap:12px}
@media(max-width:520px){.grid{grid-template-columns:minmax(0,1fr)}}
.card{padding:13px 15px;border-radius:10px;background:var(--surf2);border:1px solid var(--line);border-left:3px solid var(--line);display:flex;flex-direction:column;gap:7px}
.card.is-ok{border-left-color:var(--ok)}.card.is-bad{border-left-color:var(--bad)}.card.is-warn{border-left-color:var(--warn)}.card.is-sig{border-left-color:var(--sig)}
.c-top{display:flex;align-items:flex-start;justify-content:space-between;gap:8px}
.c-title{font-weight:650;font-size:13.5px;overflow-wrap:anywhere;display:flex;align-items:center;gap:6px;flex-wrap:wrap}
.c-meta{display:flex;justify-content:space-between;gap:10px;flex-wrap:wrap;font-size:12px;color:var(--mute)}
.chips{display:flex;gap:5px;flex-wrap:wrap}
.tag{display:inline-block;padding:2px 8px;border-radius:999px;font:700 11px/1.3 var(--font);border:1px solid var(--line);color:var(--ink2);white-space:nowrap}
.tag.is-ok{color:var(--ok);border-color:var(--ok);background:var(--ok-bg)}
.tag.is-warn{color:var(--warn);border-color:var(--warn);background:var(--warn-bg)}
.tag.is-bad{color:var(--bad);border-color:var(--bad);background:var(--bad-bg)}
.tag.is-sig{color:var(--sig);border-color:var(--sig);background:var(--sig-bg)}
.flist{margin:0;padding-left:18px;display:flex;flex-direction:column;gap:3px;font-size:12px;color:var(--ink2)}
.empty{margin:0;color:var(--mute);font-size:13px}
code{font-family:var(--mono);font-size:12px}
.is-hidden{display:none!important}
@media print{.acts{display:none!important}body{padding:10px}details.sec{break-inside:avoid}}
"""

_BASE_JS = """
(() => {
  const root = document.documentElement;
  document.getElementById("themeToggle").addEventListener("click", () => {
    root.setAttribute("data-theme", root.getAttribute("data-theme") === "dark" ? "light" : "dark");
  });
  document.getElementById("printBtn").addEventListener("click", () => window.print());
  const inp = document.getElementById("qFilter");
  if (inp) {
    const items = [...document.querySelectorAll("[data-q]")];
    inp.addEventListener("input", () => {
      const q = inp.value.trim().toLowerCase();
      items.forEach(n => n.classList.toggle("is-hidden", !!q && !n.getAttribute("data-q").includes(q)));
    });
  }
})();
"""


def _audit_cards_sections(audit, prefix_label=""):
    """Build reusable collapsible HTML sections for a structural CodeGraph audit dict."""
    a = audit if isinstance(audit, dict) else {}
    clusters = list(a.get("spaghetti_clusters") or ())
    folder_cycles = list(a.get("folder_cycles") or ())
    file_cycles = list(a.get("file_cycles") or ())
    hotspots = list(a.get("spaghetti_hotspots") or ())
    god_files = list(a.get("god_files") or ())
    flat_folders = list(a.get("flat_folders") or ())
    orphans = list(a.get("orphan_files") or ())

    n_clusters = len(clusters)
    n_bidir = len(folder_cycles) + len(file_cycles)
    n_hot = len(hotspots)
    n_god = len(god_files)
    n_flat = len(flat_folders)
    n_orph = len(orphans)

    def _cluster_card(cl, idx):
        fls = list(cl.get("files") or ())
        items = "".join(f'<li><code>{_esc(f)}</code></li>' for f in fls[:16])
        more = f'<li class="empty">+{len(fls) - 16} more files</li>' if len(fls) > 16 else ""
        return (
            f'<article class="card is-bad" data-q="{_esc((prefix_label + " " + " ".join(fls)).lower())}">'
            f'<div class="c-top"><div class="c-title">Cycle Cluster #{idx + 1}</div>'
            f'<span class="tag is-bad">{len(fls)} files · {int(cl.get("edges") or 0)} edges</span></div>'
            f'<ul class="flist">{items}{more}</ul></article>'
        )

    def _bidir_card(c, kind_lbl):
        an, bn = str(c.get("a") or ""), str(c.get("b") or "")
        return (
            f'<article class="card is-bad" data-q="{_esc((prefix_label + " " + an + " " + bn).lower())}">'
            f'<div class="c-top"><div class="c-title"><code>{_esc(an)}</code> ⇄ <code>{_esc(bn)}</code></div>'
            f'<span class="tag is-bad">{_esc(kind_lbl)}</span></div>'
            f'<div class="c-meta"><span>A → B: {int(c.get("a_to_b") or 0)}</span><span>B → A: {int(c.get("b_to_a") or 0)}</span></div></article>'
        )

    def _hotspot_card(h):
        fp = str(h.get("file") or h.get("path") or "")
        tone = "bad" if h.get("in_cycle") else "warn"
        cyc_tag = '<span class="tag is-bad">IN CYCLE</span>' if h.get("in_cycle") else ""
        return (
            f'<article class="card is-{tone}" data-q="{_esc((prefix_label + " " + fp).lower())}">'
            f'<div class="c-top"><div class="c-title"><code>{_esc(fp)}</code></div>'
            f'<div class="chips">{cyc_tag}<span class="tag is-{tone}">Score {int(h.get("score") or 0)}</span></div></div>'
            f'<div class="c-meta"><span>{int(h.get("in_files", h.get("callers", 0)))} callers · {int(h.get("out_files", h.get("callees", 0)))} deps</span>'
            f'<span>{int(h.get("symbols") or 0)} symbols</span></div></article>'
        )

    def _god_card(g):
        fp = str(g.get("file") or g.get("path") or "")
        return (
            f'<article class="card is-warn" data-q="{_esc((prefix_label + " " + fp).lower())}">'
            f'<div class="c-top"><div class="c-title"><code>{_esc(fp)}</code></div>'
            f'<span class="tag is-warn">{int(g.get("symbols") or 0)} symbols</span></div>'
            f'<div class="c-meta"><span>{int(g.get("in_files", g.get("callers", 0)))} callers · {int(g.get("out_files", g.get("callees", 0)))} deps</span>'
            f'<span>{int(g.get("out_folders") or 0)} folders reached</span></div></article>'
        )

    def _flat_card(ff):
        fp = str(ff.get("folder") or ff.get("path") or "")
        return (
            f'<article class="card is-sig" data-q="{_esc((prefix_label + " " + fp).lower())}">'
            f'<div class="c-top"><div class="c-title"><code>{_esc(fp)}</code></div>'
            f'<span class="tag is-sig">{int(ff.get("files", ff.get("count", 0)))} files</span></div>'
            f'<div class="c-meta"><span>Overcrowded flat folder</span><span>Split into domain subfolders</span></div></article>'
        )

    def _orphan_card(o):
        fp = str(o.get("file") or o.get("path") or o) if isinstance(o, dict) else str(o)
        syms = int(o.get("symbols") or 0) if isinstance(o, dict) else 0
        return (
            f'<article class="card" data-q="{_esc((prefix_label + " " + fp).lower())}">'
            f'<div class="c-top"><div class="c-title"><code>{_esc(fp)}</code></div>'
            f'<span class="tag">{syms} sym</span></div>'
            f'<div class="c-meta"><span>0 callers in this repo</span><span>Check sibling repos / entrypoints before deleting</span></div></article>'
        )

    clusters_html = "".join(_cluster_card(c, i) for i, c in enumerate(clusters[:25])) or '<p class="empty">Zero multi-file circular dependency clusters.</p>'
    bidir_html = "".join(_bidir_card(c, "Folder Loop") for c in folder_cycles[:25]) + "".join(_bidir_card(c, "File Loop") for c in file_cycles[:25]) or '<p class="empty">Zero bidirectional dependency pairs.</p>'
    hotspots_html = "".join(_hotspot_card(h) for h in hotspots[:48]) or '<p class="empty">No ranked spaghetti hotspots.</p>'
    god_html = "".join(_god_card(g) for g in god_files[:36]) or '<p class="empty">No god files flagged.</p>'
    flat_html = "".join(_flat_card(ff) for ff in flat_folders[:36]) or '<p class="empty">No overcrowded flat folders flagged.</p>'
    orphans_html = "".join(_orphan_card(o) for o in orphans[:48]) or '<p class="empty">No isolated/orphan files flagged.</p>'

    html_parts = (
        f'<details class="sec" {"open" if n_clusters else ""}>'
        f'<summary><span>Multi-File Cycle Clusters ({n_clusters})</span><span class="tag {"is-bad" if n_clusters else "is-ok"}">{n_clusters}</span></summary>'
        f'<div class="sec-body"><div class="grid">{clusters_html}</div></div></details>'

        f'<details class="sec" {"open" if n_bidir else ""}>'
        f'<summary><span>Bidirectional Loops ({n_bidir})</span><span class="tag {"is-bad" if n_bidir else "is-ok"}">{n_bidir}</span></summary>'
        f'<div class="sec-body"><div class="grid">{bidir_html}</div></div></details>'

        f'<details class="sec" {"open" if n_hot else ""}>'
        f'<summary><span>Worst Spaghetti Hotspots ({n_hot} total · top {min(48, n_hot)})</span><span class="tag {"is-warn" if n_hot else "is-ok"}">{n_hot}</span></summary>'
        f'<div class="sec-body"><div class="grid">{hotspots_html}</div></div></details>'

        f'<details class="sec">'
        f'<summary><span>God Files ({n_god})</span><span class="tag {"is-warn" if n_god else "is-ok"}">{n_god}</span></summary>'
        f'<div class="sec-body"><div class="grid">{god_html}</div></div></details>'

        f'<details class="sec">'
        f'<summary><span>Overcrowded Flat Folders ({n_flat})</span><span class="tag {"is-sig" if n_flat else "is-ok"}">{n_flat}</span></summary>'
        f'<div class="sec-body"><div class="grid">{flat_html}</div></div></details>'

        f'<details class="sec">'
        f'<summary><span>Isolated / Orphan Files ({n_orph})</span><span class="tag">{n_orph}</span></summary>'
        f'<div class="sec-body"><div class="grid">{orphans_html}</div></div></details>'
    )
    counts = {"clusters": n_clusters, "bidir": n_bidir, "hotspots": n_hot, "god": n_god, "flat": n_flat, "orphans": n_orph}
    return html_parts, counts


def render_repo_html(graph_name, sha, summary, audit, health=None, filtered=True, now=None):
    """Render a full-width Whole-Repo Code Audit HTML report."""
    gen_at = _fmt_time(now)
    files_list = list((summary or {}).get("files") or ())
    edges_list = list((summary or {}).get("file_edges") or ())
    sections_html, c = _audit_cards_sections(audit, prefix_label=graph_name)
    mode_note = "Structural imports only · Tests &amp; generated files excluded" if filtered else "Raw unfiltered scan"
    sha_note = f" · commit {sha[:12]}" if sha else ""

    return f"""<!doctype html>
<html lang="en" data-theme="dark">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Code Audit Report — {_esc(graph_name)}</title>
<style>{_BASE_CSS}</style>
</head>
<body>
<div class="wrap">
  <header class="head">
    <div>
      <div class="eyebrow">WHOLE-REPO CODE AUDIT REPORT</div>
      <h1>{_esc(graph_name)}</h1>
      <p class="sub">{len(files_list)} files · {len(edges_list)} file edges{_esc(sha_note)} · {mode_note} · Generated {_esc(gen_at)}</p>
    </div>
    <div class="acts">
      <input class="search" type="search" id="qFilter" placeholder="Filter by folder or file…">
      <button class="btn" type="button" id="themeToggle">Warm Paper / Dark</button>
      <button class="btn" type="button" id="printBtn">Print / Save PDF</button>
    </div>
  </header>

  <section class="kpis" aria-label="Repo code audit summary">
    <div class="kpi {'is-bad' if c['clusters'] else 'is-ok'}"><span>Cycle Clusters</span><strong>{c['clusters']}</strong></div>
    <div class="kpi {'is-bad' if c['bidir'] else 'is-ok'}"><span>Bidir Loops</span><strong>{c['bidir']}</strong></div>
    <div class="kpi {'is-warn' if c['hotspots'] else 'is-ok'}"><span>Hotspots</span><strong>{c['hotspots']}</strong></div>
    <div class="kpi {'is-warn' if c['god'] else 'is-ok'}"><span>God Files</span><strong>{c['god']}</strong></div>
    <div class="kpi {'is-sig' if c['flat'] else 'is-ok'}"><span>Flat Folders</span><strong>{c['flat']}</strong></div>
    <div class="kpi {'is-warn' if c['orphans'] else 'is-ok'}"><span>Isolated Files</span><strong>{c['orphans']}</strong></div>
  </section>

  {sections_html}
</div>
<script>{_BASE_JS}</script>
</body>
</html>
"""


def render_code_audit_html(goal_audits=None, repo_audits=None, pr_issues=None, collisions=None, title="Code & Goal Audit Report", subtitle="", now=None):
    """Render a full-width Code Audit HTML Report across Goals, Repos, PR Review Findings, and Collisions."""
    gen_at = _fmt_time(now)
    g_list = list(goal_audits or ())
    r_list = list(repo_audits or ())
    p_list = list(pr_issues or ())
    col_list = list(collisions or ())

    tot_cycles = sum(int(r.get("counts", {}).get("clusters", 0)) + int(r.get("counts", {}).get("bidir", 0)) for r in r_list)
    if not r_list:
        tot_cycles = sum(int(g.get("cycle_count") or 0) for g in g_list)
    tot_hotspots = sum(int(r.get("counts", {}).get("hotspots", 0)) for r in r_list)
    tot_isolated = sum(int(g.get("isolated_count") or 0) for g in g_list) if g_list else sum(int(r.get("counts", {}).get("orphans", 0)) for r in r_list)
    tot_bp_gaps = sum(int(g.get("blueprint_gaps") or 0) for g in g_list)
    tot_pr_findings = sum(int(p.get("open_findings") or 0) for p in p_list)

    def _goal_audit_card(ga):
        verdict = str(ga.get("verdict") or "unmatched")
        tone = "bad" if (ga.get("cycle_count") or ga.get("blueprint_gaps")) else ("warn" if ga.get("isolated_count") or verdict == "partially_wired" else ("ok" if verdict == "wired_clean" else "sig"))
        issues_ul = []
        for f in (ga.get("problem_files") or ())[:12]:
            st = str(f.get("status") or "").upper()
            issues_ul.append(f'<li><span class="tag {"is-bad" if st == "CYCLE" else "is-warn"}">{_esc(st)}</span> <code>{_esc(f.get("path"))}</code> ({int(f.get("callers") or 0)} callers, {int(f.get("callees") or 0)} deps)</li>')
        for gap in (ga.get("gap_contracts") or ())[:8]:
            issues_ul.append(f'<li><span class="tag is-bad">GAP</span> <code>{_esc(gap.get("target"))}</code> — {_esc(gap.get("detail"))}</li>')
        body_html = f'<ul class="flist">{"".join(issues_ul)}</ul>' if issues_ul else f'<p class="empty">{_esc(ga.get("verdict_label") or "No code issues detected in scoped files.")}</p>'
        proof = ga.get("code_proof_pct")
        proof_tag = f'<span class="tag {"is-ok" if proof == 100 else "is-warn"}">Code Proof {proof}%</span>' if proof is not None else ""
        return (
            f'<article class="card is-{tone}" data-q="{_esc((str(ga.get("title") or "") + " " + str(ga.get("graph_name") or "") + " " + " ".join(str(x.get("path") or "") for x in (ga.get("problem_files") or ()))).lower())}">'
            f'<div class="c-top"><div class="c-title"><span>{_esc(ga.get("title"))}</span></div>'
            f'<div class="chips">{proof_tag}<span class="tag is-{tone}">{_esc(verdict.replace("_", " ").title())}</span></div></div>'
            f'<div class="c-meta"><span>Graph: {_esc(ga.get("graph_name") or "none")} · {int(ga.get("matched_count") or 0)} files</span>'
            f'<span>{int(ga.get("cycle_count") or 0)} cycles · {int(ga.get("isolated_count") or 0)} isolated · {int(ga.get("external_callers_count") or 0)} ext callers</span></div>'
            f'{body_html}</article>'
        )

    def _pr_card(p):
        href = _safe_href(p.get("url"))
        repo_short = str(p.get("repo") or "").rsplit("/", 1)[-1]
        t = f'{repo_short} #{p.get("number")} — {p.get("title")}'
        t_html = f'<a href="{href}" target="_blank" rel="noopener noreferrer">{_esc(t)}</a>' if href else _esc(t)
        chips = "".join(f'<span class="tag is-bad">{_esc(r)}</span>' for r in (p.get("reasons") or ()))
        return (
            f'<article class="card is-bad" data-q="{_esc((t + " " + str(p.get("author") or "")).lower())}">'
            f'<div class="c-top"><div class="c-title">{t_html}</div><div class="chips">{chips}</div></div>'
            f'<div class="c-meta"><span>@{_esc(p.get("author") or "unknown")}</span><span>CI: {_esc(p.get("checks") or "unknown")}</span></div></article>'
        )

    def _col_card(c):
        sev = "bad" if c.get("severity") == "high" else "warn"
        actors = ", ".join("@" + str(a) for a in (c.get("actors") or ()))
        return (
            f'<article class="card is-{sev}" data-q="{_esc((str(c.get("path") or "") + " " + actors).lower())}">'
            f'<div class="c-top"><div class="c-title"><code>{_esc(c.get("path"))}</code></div>'
            f'<span class="tag is-{sev}">{_esc(str(c.get("severity") or "medium").upper())}</span></div>'
            f'<div class="c-meta"><span>{_esc(actors)}</span><span>{_esc(c.get("reason") or "")}</span></div></article>'
        )

    goals_block = ""
    if g_list:
        cards = "".join(_goal_audit_card(g) for g in g_list)
        goals_block = (
            f'<details class="sec" open>'
            f'<summary><span>Goal Code Audits ({len(g_list)} goal{"s" if len(g_list) != 1 else ""})</span>'
            f'<span class="tag {"is-bad" if tot_bp_gaps else "is-sig"}">{tot_bp_gaps} blueprint gaps · {tot_isolated} isolated</span></summary>'
            f'<div class="sec-body"><div class="grid">{cards}</div></div></details>'
        )

    pr_block = ""
    if p_list:
        pr_cards = "".join(_pr_card(p) for p in p_list)
        pr_block = (
            f'<details class="sec" open>'
            f'<summary><span>Open PR Code Issues &amp; Review Findings ({len(p_list)} PRs · {tot_pr_findings} findings)</span>'
            f'<span class="tag is-bad">{len(p_list)}</span></summary>'
            f'<div class="sec-body"><div class="grid">{pr_cards}</div></div></details>'
        )

    col_block = ""
    if col_list:
        col_cards = "".join(_col_card(c) for c in col_list)
        col_block = (
            f'<details class="sec" open>'
            f'<summary><span>Multi-Agent File &amp; Subsystem Collisions ({len(col_list)})</span><span class="tag is-bad">{len(col_list)}</span></summary>'
            f'<div class="sec-body"><div class="grid">{col_cards}</div></div></details>'
        )

    repo_blocks = []
    for ra in r_list:
        sec_html, rc = _audit_cards_sections(ra.get("audit"), prefix_label=str(ra.get("name") or ""))
        repo_blocks.append(
            f'<details class="sec" open>'
            f'<summary><span>Repository Structural Audit: {_esc(ra.get("name"))} ({int(ra.get("files") or 0)} files)</span>'
            f'<div class="chips">'
            f'<span class="tag {"is-bad" if rc["clusters"] else "is-ok"}">{rc["clusters"]} cycle clusters</span>'
            f'<span class="tag {"is-bad" if rc["bidir"] else "is-ok"}">{rc["bidir"]} bidir loops</span>'
            f'<span class="tag {"is-warn" if rc["hotspots"] else "is-ok"}">{rc["hotspots"]} hotspots</span>'
            f'<span class="tag {"is-warn" if rc["god"] else "is-ok"}">{rc["god"]} god files</span>'
            f'</div></summary>'
            f'<div class="sec-body">{sec_html}</div></details>'
        )

    sub_text = subtitle or f"Structural code issues across {len(r_list)} repo(s) and {len(g_list)} goal(s) · Tests & generated noise excluded · Generated {gen_at}"

    return f"""<!doctype html>
<html lang="en" data-theme="dark">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{_esc(title)}</title>
<style>{_BASE_CSS}</style>
</head>
<body>
<div class="wrap">
  <header class="head">
    <div>
      <div class="eyebrow">CODE &amp; GOAL AUDIT REPORT</div>
      <h1>{_esc(title)}</h1>
      <p class="sub">{_esc(sub_text)}</p>
    </div>
    <div class="acts">
      <input class="search" type="search" id="qFilter" placeholder="Filter by file, folder, repo, or goal…">
      <button class="btn" type="button" id="themeToggle">Warm Paper / Dark</button>
      <button class="btn" type="button" id="printBtn">Print / Save PDF</button>
    </div>
  </header>

  <section class="kpis" aria-label="Code audit summary">
    <div class="kpi {'is-bad' if tot_cycles else 'is-ok'}"><span>Cycles &amp; Loops</span><strong>{tot_cycles}</strong></div>
    <div class="kpi {'is-warn' if tot_hotspots else 'is-ok'}"><span>Hotspots</span><strong>{tot_hotspots}</strong></div>
    <div class="kpi {'is-warn' if tot_isolated else 'is-ok'}"><span>Isolated Files</span><strong>{tot_isolated}</strong></div>
    <div class="kpi {'is-bad' if tot_bp_gaps else 'is-ok'}"><span>Blueprint Gaps</span><strong>{tot_bp_gaps}</strong></div>
    <div class="kpi {'is-bad' if tot_pr_findings else 'is-ok'}"><span>PR Findings</span><strong>{tot_pr_findings}</strong></div>
    <div class="kpi {'is-bad' if col_list else 'is-ok'}"><span>Collisions</span><strong>{len(col_list)}</strong></div>
  </section>

  {goals_block}
  {pr_block}
  {col_block}
  {"".join(repo_blocks)}
</div>
<script>{_BASE_JS}</script>
</body>
</html>
"""
