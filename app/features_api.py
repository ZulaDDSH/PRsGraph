"""HTTP API routes wiring Mission Control, CodeGraph Health/Blast-Radius, Doc Freshness, and Goal-PR Links."""
import concurrent.futures
import contextlib
import json
import sqlite3
import threading
import time
import urllib.parse

import chat
import codegraph_builds
import codegraph_health
import codegraph_store
import doc_freshness
import goal_links
import goal_projection
import goals
import mission_control

PR = None
_PR_FILES_CACHE = {}  # (repo, number) -> (ts, [filenames])
_PR_FILES_LOCK = threading.Lock()
_PR_FILES_REFRESHING = threading.Lock()
_PR_FILES_TTL = 300.0
_KNOWN_FILES_CACHE = {"ts": 0.0, "files": set()}
_KNOWN_FILES_LOCK = threading.Lock()
_KNOWN_FILES_REFRESHING = threading.Lock()
_KNOWN_FILES_TTL = 300.0


def _params(query):
    return {k: v[0] for k, v in urllib.parse.parse_qs(query or "", keep_blank_values=True).items()}


def _open_prs(include_files=False):
    with PR.PRS_CONFIG_LOCK:
        rows = list(PR.PRS.get("data") or ())
    out = []
    need_fetch = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        item = dict(r)
        repo, num = item.get("repo"), item.get("number")
        if repo and num:
            with _PR_FILES_LOCK:
                cached = _PR_FILES_CACHE.get((repo, int(num)))
            if cached and (time.time() - cached[0]) < _PR_FILES_TTL:
                item["files"] = list(cached[1])
            elif include_files and len(need_fetch) < 25:
                need_fetch.append((item, repo, int(num)))
        out.append(item)
    if need_fetch and _PR_FILES_REFRESHING.acquire(blocking=False):
        batch = list(need_fetch)
        def _bg_fetch():
            try:
                def _fetch_one(pair):
                    _it, rp, nm = pair
                    _pr_files(rp, nm)
                with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
                    list(pool.map(_fetch_one, batch))
            finally:
                _PR_FILES_REFRESHING.release()
        threading.Thread(target=_bg_fetch, daemon=True, name="pr-files-warm").start()
    return out


def _pr_files(repo, number):
    key = (str(repo), int(number))
    now = time.time()
    with _PR_FILES_LOCK:
        cached = _PR_FILES_CACHE.get(key)
        if cached and (now - cached[0]) < _PR_FILES_TTL:
            return list(cached[1])
    files = []
    try:
        raw = PR.api(f"/repos/{repo}/pulls/{int(number)}/files?per_page=100", "application/vnd.github+json", repo=repo)
        items = json.loads(raw) if isinstance(raw, (str, bytes)) else (raw or [])
        if isinstance(items, list):
            files = [str(it.get("filename") or "") for it in items if isinstance(it, dict) and it.get("filename")]
    except Exception:
        files = []
    with _PR_FILES_LOCK:
        _PR_FILES_CACHE[key] = (now, list(files))
    return files


def _latest_graph_for_repo(repo="", graph_id=""):
    saved = []
    with contextlib.suppress(Exception):
        saved = codegraph_builds.saved()
    if graph_id:
        for g in saved:
            if g.get("id") == graph_id:
                return g
    if repo:
        low = repo.strip().lower()
        tail = low.split("/")[-1]
        for g in saved:
            if g.get("source") == "repository" and str(g.get("name") or "").lower() == low:
                return g
        for g in saved:
            if tail and tail in str(g.get("name") or "").lower():
                return g
    return saved[0] if saved else None


def _load_summary(graph_id):
    path = codegraph_store.saved_file(PR, graph_id)
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        return codegraph_store.load_file_summary(conn)
    finally:
        conn.close()


def _graph_file_paths(graph_id):
    path = codegraph_store.saved_file(PR, graph_id)
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        try:
            row = conn.execute("SELECT summary FROM pr_graph_summary LIMIT 1").fetchone()
            if row and row[0]:
                data = json.loads(row[0])
                files = data.get("files") if isinstance(data, dict) else None
                if isinstance(files, list) and files:
                    return [f for f in files if isinstance(f, str) and f]
        except Exception:
            pass
        rows = conn.execute("SELECT DISTINCT file_path FROM nodes WHERE file_path IS NOT NULL AND file_path != ''").fetchall()
        return [r[0] for r in rows if r and isinstance(r[0], str)]
    finally:
        conn.close()


def _refresh_known_graph_files():
    try:
        known = set()
        saved = []
        with contextlib.suppress(Exception):
            saved = codegraph_builds.saved()
        seen_repos = set()
        picked = []
        for g in saved:
            rname = str(g.get("name") or g.get("id") or "").lower()
            if rname not in seen_repos:
                seen_repos.add(rname)
                picked.append(g)
            if len(picked) >= 4:
                break
        for g in picked:
            with contextlib.suppress(Exception):
                for f in _graph_file_paths(g["id"]):
                    known.add(f)
        with _KNOWN_FILES_LOCK:
            _KNOWN_FILES_CACHE["ts"] = time.time()
            _KNOWN_FILES_CACHE["files"] = set(known)
        return known
    finally:
        _KNOWN_FILES_REFRESHING.release()


def _known_graph_files():
    now = time.time()
    with _KNOWN_FILES_LOCK:
        cached = set(_KNOWN_FILES_CACHE["files"])
        fresh = cached and (now - _KNOWN_FILES_CACHE["ts"]) < _KNOWN_FILES_TTL
    if fresh:
        return cached
    if cached:
        if _KNOWN_FILES_REFRESHING.acquire(blocking=False):
            threading.Thread(target=_refresh_known_graph_files, daemon=True, name="known-files-warm").start()
        return cached
    if _KNOWN_FILES_REFRESHING.acquire(blocking=False):
        return _refresh_known_graph_files()
    return cached


def get_mission(query):
    p = _params(query)
    tab = (p.get("tab") or "all").strip().lower()
    try:
        hours = max(1, min(720, int(p.get("hours") or 24)))
    except ValueError:
        hours = 24
    out = {}
    audit_entries = mission_control.list_audit(limit=200)
    if tab in ("all", "activity"):
        out["audit"] = audit_entries
    if tab in ("all", "trash"):
        out["trash"] = mission_control.list_trash()
    if tab in ("all", "radar", "digest"):
        prs = _open_prs(include_files=(tab in ("all", "radar")))
        goals_list = []
        with contextlib.suppress(Exception):
            goals_list = goals.load()
        if tab in ("all", "radar"):
            out["radar"] = mission_control.collision_radar(prs, goals_list, audit_entries)
        if tab in ("all", "digest"):
            docs = []
            with contextlib.suppress(Exception):
                docs = chat.list_docs().get("docs", [])
            health_summary = {}
            with contextlib.suppress(Exception):
                g = _latest_graph_for_repo()
                if g:
                    health_summary = codegraph_health.get_history(repo=g.get("name") or "", graph_id=g.get("id") or "", limit=10)
            shift = None
            with contextlib.suppress(Exception):
                shift = chat.shift_report(hours=min(hours, 72))
            out["digest"] = mission_control.build_digest(prs, goals_list, health_summary, docs, audit_entries, hours=hours, shift=shift)
    return 200, out


def post_mission_trash(body):
    action = (body.get("action") or "").strip().lower()
    tid = (body.get("id") or "").strip()
    user = (body.get("_user") or "").strip()
    if not tid:
        return 400, {"error": "trash id required"}
    item = mission_control.get_trash_item(tid)
    if not item:
        return 404, {"error": "trash item not found"}
    if action == "purge":
        if not PR.can_change_settings(user):
            return 403, {"error": PR.owner_refusal()}
        mission_control.remove_trash_item(tid)
        mission_control.record_audit(actor=user, source="dashboard", action="trash_purge", target=item.get("item_id", ""), summary=f"Purged {item.get('kind')} {item.get('title', '')}")
        return 200, {"ok": True, "purged": tid, "trash": mission_control.list_trash()}
    if action == "restore":
        kind = item.get("kind")
        payload = item.get("payload") or {}
        try:
            if kind == "doc":
                blob = mission_control.get_trash_blob(tid)
                chat.restore_upload_from_trash(payload, blob)
            elif kind == "goal":
                goals.restore_goal_from_trash(payload)
            elif kind == "task":
                chat.restore_task_from_trash(payload)
            else:
                return 400, {"error": f"cannot automatically restore {kind}; rebuild it from Code graphs"}
        except Exception as exc:
            return 400, {"error": str(exc)}
        mission_control.remove_trash_item(tid)
        mission_control.record_audit(actor=user, source="dashboard", action="trash_restore", target=item.get("item_id", ""), summary=f"Restored {kind} {item.get('title', '')}")
        return 200, {"ok": True, "restored": item.get("item_id"), "kind": kind, "trash": mission_control.list_trash()}
    return 400, {"error": "unknown trash action"}


def get_codegraph_health(query):
    p = _params(query)
    repo = (p.get("repo") or "").strip()
    graph_id = (p.get("graph_id") or "").strip()
    try:
        limit = max(1, min(120, int(p.get("limit") or 40)))
    except ValueError:
        limit = 40
    hist = codegraph_health.get_history(repo=repo, graph_id=graph_id, limit=limit)
    if not hist.get("snapshots"):
        g = _latest_graph_for_repo(repo=repo, graph_id=graph_id)
        if g:
            with contextlib.suppress(Exception):
                summary = _load_summary(g["id"])
                audit = codegraph_store.audit_from_summary(summary)
                codegraph_health.record_snapshot(
                    graph_id=g["id"],
                    repo=g.get("name") or repo or g["id"],
                    name=g.get("name") or g["id"],
                    audit_dict=audit,
                    commit_sha=g.get("sha") or "",
                )
                hist = codegraph_health.get_history(repo=g.get("name") or repo, graph_id=g["id"], limit=limit)
    return 200, hist


def get_pr_blast_radius(query):
    p = _params(query)
    repo = (p.get("repo") or "").strip()
    try:
        number = int(p.get("number") or 0)
    except ValueError:
        number = 0
    if not repo or number <= 0:
        return 400, {"error": "repo and number are required"}
    g = _latest_graph_for_repo(repo=repo)
    if not g:
        return 200, {"available": False, "reason": f"No saved CodeGraph found for {repo}"}
    changed = _pr_files(repo, number)
    try:
        summary = _load_summary(g["id"])
        res = codegraph_health.analyze_pr_blast_radius(summary, changed)
    except Exception as exc:
        return 200, {"available": False, "reason": str(exc)[:200]}
    return 200, dict(res, available=True, repo=repo, number=number, graph_id=g["id"], graph_name=g.get("name") or g["id"])


def get_docs_freshness(_query):
    docs_list = []
    with contextlib.suppress(Exception):
        docs_list = chat.list_docs().get("docs", [])
    docs_with_text = []
    for d in docs_list:
        if d.get("archived") or str(d.get("mime") or "").startswith("image/"):
            continue
        text = ""
        with contextlib.suppress(Exception):
            _mime, raw, _name = chat.read_upload(d["id"])
            text = raw.decode("utf-8", errors="replace")
        docs_with_text.append({"id": d["id"], "name": d.get("name", ""), "text": text})
    known = _known_graph_files()
    recent_pr_files = {}
    with _PR_FILES_LOCK:
        for (repo, num), (_ts, flist) in _PR_FILES_CACHE.items():
            label = f"{repo}#{num}"
            for f in flist:
                recent_pr_files.setdefault(f, []).append(label)
    return 200, doc_freshness.scan_all_docs(docs_with_text, known, recent_pr_files)


def get_goals_links(_query):
    goals_list = []
    with contextlib.suppress(Exception):
        goals_list = goals.load()
    prs = _open_prs()
    return 200, goal_links.match_prs_to_goals(goals_list, prs)


def _goal_inferred_paths(goal):
    blob_parts = [str(goal.get("title") or ""), str(goal.get("description") or "")]
    for seg in (goal.get("segments") or ()):
        if isinstance(seg, dict):
            blob_parts.append(str(seg.get("title") or ""))
            for ms in (seg.get("milestones") or ()):
                if isinstance(ms, dict):
                    blob_parts.append(str(ms.get("title") or ""))
    refs = doc_freshness.extract_code_refs("\n".join(blob_parts))
    # Also pick up explicit folder tokens like `opencw/probes/` or `Services/Papyrus`
    import re as _re
    for m in _re.finditer(r"(?<![A-Za-z0-9_./:-])([A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)+)/?", "\n".join(blob_parts)):
        tok = m.group(1).strip("/")
        if tok and not tok.startswith(("http", "https")) and "/" in tok and tok not in refs:
            refs.append(tok)
    return refs[:20]


def _match_goal_files(all_files, patterns):
    matched = []
    seen = set()
    low_map = [(f, f.lower()) for f in all_files]
    for pat in patterns:
        p = goals.clean_path(pat)
        if not p:
            continue
        pl = p.lower()
        for f, fl in low_map:
            if f in seen:
                continue
            if fl == pl or fl.startswith(pl + "/") or fl.endswith("/" + pl) or ("/" not in pl and fl.rsplit("/", 1)[-1] == pl):
                seen.add(f)
                matched.append(f)
    return matched


def _common_dir_prefix(paths):
    if not paths:
        return ""
    split = [p.split("/")[:-1] for p in paths if "/" in p]
    if not split:
        return ""
    common = list(split[0])
    for parts in split[1:]:
        i = 0
        while i < len(common) and i < len(parts) and common[i] == parts[i]:
            i += 1
        common = common[:i]
        if not common:
            break
    return "/".join(common)


def get_goal_code(query):
    p = _params(query)
    goal_id = (p.get("goal") or "").strip()
    req_graph = (p.get("graph") or "").strip()
    if not goal_id:
        return 400, {"error": "goal id required"}
    goals_list = []
    with contextlib.suppress(Exception):
        goals_list = goals.load()
    goal = next((g for g in goals_list if g.get("id") == goal_id), None)
    if not goal:
        return 404, {"error": "goal not found"}

    saved = []
    with contextlib.suppress(Exception):
        saved = codegraph_builds.saved()
    graphs_meta = [{"id": g["id"], "name": g.get("name") or g["id"], "source": g.get("source") or "", "files": g.get("files") or 0} for g in saved]
    if not saved:
        return 200, {"available": False, "reason": "No saved CodeGraphs on the server yet.", "graphs": [], "goal_id": goal_id}

    cs = goal.get("code_scope") if isinstance(goal.get("code_scope"), dict) else {}
    explicit_paths = list(cs.get("paths") or ())
    pr_files = []
    with contextlib.suppress(Exception):
        linked = goal_links.match_prs_to_goals([goal], _open_prs(include_files=False)).get("by_goal", {}).get(goal_id, [])
        for pr_item in linked[:6]:
            rp, nm = pr_item.get("repo"), pr_item.get("number")
            if rp and nm:
                for pf in _pr_files(rp, nm):
                    if pf not in pr_files:
                        pr_files.append(pf)
    inferred_paths = [] if (explicit_paths or pr_files) else _goal_inferred_paths(goal)
    active_paths = list(dict.fromkeys([*explicit_paths, *pr_files, *inferred_paths]))

    # Pick graph: explicit query > saved code_scope.graph > repo name mentioned in title > first repo graph
    chosen = None
    want = req_graph or str(cs.get("graph") or "").strip()
    if want:
        chosen = _latest_graph_for_repo(repo=want, graph_id=want)
    if not chosen:
        title_low = str(goal.get("title") or "").lower()
        for g in saved:
            gname = str(g.get("name") or "").lower()
            tail = gname.rsplit("/", 1)[-1]
            if tail and tail in title_low:
                chosen = g
                break
    if not chosen:
        chosen = saved[0]

    try:
        summary = _load_summary(chosen["id"])
        audit = codegraph_store.audit_from_summary(summary)
    except Exception as exc:
        return 200, {"available": False, "reason": str(exc)[:200], "graphs": graphs_meta, "goal_id": goal_id}

    all_files = list(summary.get("files") or ())
    matched = _match_goal_files(all_files, active_paths) if active_paths else []
    matched_set = set(matched)
    file_syms = summary.get("file_symbols") or {}
    file_edges = summary.get("file_edges") or []

    # Build caller/callee maps from file_edges
    callers_of = {f: set() for f in matched}
    callees_of = {f: set() for f in matched}
    external_callers = set()
    external_callees = set()
    for edge in file_edges:
        if not isinstance(edge, (list, tuple)) or len(edge) < 2:
            continue
        src, dst = edge[0], edge[1]
        if dst in matched_set and src != dst:
            callers_of[dst].add(src)
            if src not in matched_set:
                external_callers.add(src)
        if src in matched_set and dst != src:
            callees_of[src].add(dst)
            if dst not in matched_set:
                external_callees.add(dst)

    # Identify files participating in cycles from audit
    cycle_files = set()
    for cl in (audit.get("spaghetti_clusters") or ()):
        if isinstance(cl, dict):
            for f in (cl.get("files") or ()):
                if isinstance(f, str):
                    cycle_files.add(f)
    for pair in (audit.get("file_cycles") or ()):
        if isinstance(pair, dict):
            if pair.get("a"):
                cycle_files.add(pair["a"])
            if pair.get("b"):
                cycle_files.add(pair["b"])

    file_rows = []
    wired_count = 0
    isolated_count = 0
    cycle_count = 0
    for f in matched[:80]:
        in_c = len(callers_of.get(f, ()))
        ext_in = sum(1 for x in callers_of.get(f, ()) if x not in matched_set)
        out_c = len(callees_of.get(f, ()))
        in_cyc = f in cycle_files
        if in_cyc:
            status = "cycle"
            cycle_count += 1
        elif in_c == 0 and out_c == 0:
            status = "isolated"
            isolated_count += 1
        else:
            status = "wired"
            wired_count += 1
        file_rows.append({
            "path": f,
            "symbols": int(file_syms.get(f) or 0),
            "callers": in_c,
            "external_callers": ext_in,
            "callees": out_c,
            "in_cycle": in_cyc,
            "status": status,
        })
    file_rows.sort(key=lambda r: (0 if r["status"] == "cycle" else (1 if r["status"] == "isolated" else 2), -r["callers"], r["path"]))

    if not matched:
        verdict, verdict_label = "unmatched", "No code files matched — set paths below to link this goal to code"
    elif cycle_count:
        verdict, verdict_label = "has_cycles", f"Wired with {cycle_count} file(s) in dependency cycles"
    elif isolated_count:
        verdict, verdict_label = "partially_wired", f"{isolated_count} of {len(matched)} file(s) have no callers or dependencies yet"
    elif not external_callers and len(matched) < len(all_files):
        verdict, verdict_label = "partially_wired", "Files connect internally, but 0 external callers wire into this feature yet"
    else:
        verdict, verdict_label = "wired_clean", f"Feature wired & clean ({len(matched)} files, {len(external_callers)} external callers, 0 cycles)"

    projection = goal_projection.evaluate_projection(
        goal,
        summary,
        audit=audit,
        pr_files=pr_files,
        explicit_paths=explicit_paths,
    )

    scope_prefix = _common_dir_prefix(matched)
    scope_folders = []
    seen_sf = set()
    for p_item in (explicit_paths or ()):
        clean_p = goals.clean_path(p_item)
        if not clean_p:
            continue
        # If it looks like a file, use its parent folder; otherwise use the folder itself
        folder = clean_p.rsplit("/", 1)[0] if ("." in clean_p.rsplit("/", 1)[-1] and "/" in clean_p) else clean_p
        if folder and folder.lower() not in seen_sf and any(f.lower() == folder.lower() or f.lower().startswith(folder.lower() + "/") for f in matched):
            seen_sf.add(folder.lower())
            scope_folders.append(folder)
    if not scope_folders and matched:
        for f in matched:
            folder = f.rsplit("/", 1)[0] if "/" in f else ""
            if folder and folder.lower() not in seen_sf:
                seen_sf.add(folder.lower())
                scope_folders.append(folder)
                if len(scope_folders) >= 6:
                    break
    default_scope = scope_prefix or (scope_folders[0] if scope_folders else "")

    return 200, {
        "available": True,
        "goal_id": goal_id,
        "graph_id": chosen["id"],
        "graph_name": chosen.get("name") or chosen["id"],
        "graphs": graphs_meta,
        "explicit_paths": explicit_paths,
        "pr_files": pr_files[:40],
        "inferred_paths": inferred_paths,
        "active_paths": active_paths,
        "scope_prefix": scope_prefix,
        "scope_folders": scope_folders,
        "default_scope": default_scope,
        "matched_count": len(matched),
        "wired_count": wired_count,
        "isolated_count": isolated_count,
        "cycle_count": cycle_count,
        "external_callers_count": len(external_callers),
        "external_callees_count": len(external_callees),
        "external_caller_files": sorted(external_callers)[:15],
        "verdict": verdict,
        "verdict_label": verdict_label,
        "files": file_rows,
        "projection": projection,
    }


def post_goal_blueprint_draft(body):
    goal_id = str((body or {}).get("goal") or "").strip()
    if not goal_id:
        return 400, {"error": "goal id required"}
    goals_list = []
    with contextlib.suppress(Exception):
        goals_list = goals.load()
    goal = next((g for g in goals_list if g.get("id") == goal_id), None)
    if not goal:
        return 404, {"error": "goal not found"}
    doc_texts = []
    for lnk in (goal.get("links") or ()):
        if isinstance(lnk, dict) and lnk.get("kind") == "doc" and lnk.get("id"):
            with contextlib.suppress(Exception):
                _mime, raw, _name = chat.read_upload(lnk["id"])
                doc_texts.append(raw.decode("utf-8", errors="replace"))
    pr_files = []
    with contextlib.suppress(Exception):
        linked = goal_links.match_prs_to_goals([goal], _open_prs(include_files=False)).get("by_goal", {}).get(goal_id, [])
        for pr_item in linked[:6]:
            rp, nm = pr_item.get("repo"), pr_item.get("number")
            if rp and nm:
                for pf in _pr_files(rp, nm):
                    if pf not in pr_files:
                        pr_files.append(pf)
    draft = goal_projection.draft_blueprint(goal, linked_docs_text=doc_texts, pr_files=pr_files)
    return 200, {"ok": True, "goal_id": goal_id, "draft": draft}


PLATFORM_FEATURES = [
    {
        "id": "reviews",
        "title": "PR Reviews & Queue",
        "summary": "Multi-model automated code review dashboard with live streaming progress, findings drawer, and GitHub posting.",
        "items": [
            "Multi-model PR reviews (Claude, OpenCode/Codex, Gemini) with configurable effort depth and batch run",
            "Live review stage viewer (#run) streaming real-time model progress and diffs",
            "Interactive Findings drawer with Second Check verification, inline code suggestions, and 1-click GitHub posting",
            "PR Blast Radius card inside every PR drawer showing 1-hop/2-hop downstream dependents and cycle risk",
            "Disproval workflow: developers or agents can challenge false-positive findings and teach the reviewer",
            "More Tools drawer actions: Ask a question, Describe PR, Security/Architecture follow-up commands",
        ],
    },
    {
        "id": "history_ready",
        "title": "History & Ready to Merge",
        "summary": "Full audit of past reviews plus an automated merge-readiness gate.",
        "items": [
            "Complete review history across open, closed, and re-run pull requests",
            "Ready to Merge queue highlighting PRs whose latest commit passed review with zero open findings",
            "CI wait indicators, stale-commit detection, and review outcome ledger filters",
        ],
    },
    {
        "id": "goals",
        "title": "Goals, Chain Flow & Swimlanes",
        "summary": "Hierarchical goal tracker with prerequisite chains, dev swimlanes, and PR auto-linking.",
        "items": [
            "3-level hierarchy: Goals -> Segments -> Milestones with live progress bars",
            "Prerequisite Chain Flow (Before / After dependencies) with server-side circular dependency rejection",
            "3 layout views: List, Chain Flow (topological stages), and Dev Swimlanes (with SVG dependency arrows) + Compact mode",
            "Priority levels (P0/P1/P2), owner dropdown assignment, dev & status filters, manual reorder, and Archive/Restore",
            "Linked Docs & PRs on every goal plus Goal <-> PR auto-linker with 1-click milestone completion on merged PRs",
            "Per-dev velocity strip and stale-goal (>7d) indicators",
        ],
    },
    {
        "id": "codegraphs",
        "title": "Code Graphs & Architecture Intelligence",
        "summary": "Interactive dependency visualizer, spaghetti detector, health trendline, and refactor simulator.",
        "items": [
            "Tarjan SCC + topological layered layout (External Callers -> Entrypoints -> Core -> Leaf/Data -> External Deps -> Isolated)",
            "Spaghetti Spotlight mode highlighting real cycles and bidirectional dependencies in crimson",
            "Whole-Repo Spaghetti Readout modal with Worst Hotspots, Cycle Clusters, Bidirectional Pairs, Raw Markdown, Copy & Save to Docs",
            "Interactive What-If Refactor Simulator: click edges to simulate cuts, watch cycles collapse live, and copy an agent-ready refactor plan",
            "Architecture Health Trendline: inline SVG history of hotspots, cycles, bidirectional pairs, and god files across builds",
            "Upload custom graphs, build full or focused path-subset repo graphs, and inspect symbol/file callers & callees",
        ],
    },
    {
        "id": "docs_chat",
        "title": "Docs Vault, Team Chat & Second Brain",
        "summary": "Shared workspace where human devs and AI agents collaborate, store specs, and persist long-term memory.",
        "items": [
            "Dedicated top-bar Docs Vault (#docs / #doc/<id>) with Split Markdown editor, Gallery/Table views, and shareable direct links",
            "Doc Starring (protects critical docs from archive or deletion), Archiving, and owner-only soft deletion",
            "Docs Freshness & Stale Spec Detector: flags docs as Fresh, Drifted, or Stale against live CodeGraphs and open PRs",
            "Multi-channel Team Chat with file/image attachments, threads, reactions, pins, presence, and agent tasks",
            "Second Brain long-term memory store with categories, tags, pinning, search, and 1-click doc promotion",
            "Director Mode: private Director DM, shift reports, caller ban/unban, and channel lockdown",
        ],
    },
    {
        "id": "mission",
        "title": "Mission Control & Safety",
        "summary": "Live observability, undo protection, collision detection, and standup digests for human + agent teams.",
        "items": [
            "Live MCP & Dashboard Activity Feed logging every tool call, actor, target, and refused action",
            "30-Day Soft-Delete Trash Bin for Docs (with file bytes), Goals, and CodeGraphs with 1-click Restore and owner-only Purge",
            "Multi-Agent Collision Radar detecting overlapping file and subsystem edits across open PRs, Goals, and MCP writes",
            "One-Click Standup / Handoff Digest generator (24h / 72h / 7d) in copyable Markdown for Discord or Linear",
        ],
    },
    {
        "id": "learning_admin",
        "title": "Learning, Logs, Settings & MCP Server",
        "summary": "Continuous reviewer improvement, server diagnostics, OAuth/agent tokens, and HTTPS/Stdio MCP.",
        "items": [
            "Learning page with interactive SVG Knowledge Graph showing lessons learned from team feedback and disprovals",
            "Server Logs viewer for errors, warnings, and API diagnostics",
            "Owner-only Settings for presets, AI provider keys, repos, reviewer tuning, automation, and OAuth/MCP agent tokens",
            "Full HTTPS + Stdio JSON-RPC 2.0 MCP Server with role-based access (Read-only, Member Write, Director, Owner)",
        ],
    },
]


def _mcp_tool_group(name):
    n = str(name or "")
    if n.startswith("codegraph_"):
        return "Code Graphs"
    if n.startswith("goals_"):
        return "Goals"
    if n.startswith("memory_"):
        return "Second Brain Memory"
    if n.startswith(("chat_", "director_")):
        return "Chat & Docs Vault"
    if n.startswith("github_"):
        return "GitHub"
    if n.startswith("linear_"):
        return "Linear"
    if n.startswith("learning_"):
        return "Learning"
    if n.startswith("review_"):
        return "PR Reviews"
    if n.startswith("agent_token_"):
        return "Agent Tokens & Admin"
    return "Models & Utilities"


def get_features(_query):
    mcp_tools = []
    try:
        import mcp_server
        for name, tool in sorted(mcp_server.TOOLS.items()):
            read_only = bool((tool.get("annotations") or {}).get("readOnlyHint"))
            audience = tool.get("audience")
            if audience == "director":
                access = "director"
            elif audience == "member":
                access = "read" if read_only else "member"
            else:
                access = "owner"
            props = list(((tool.get("inputSchema") or {}).get("properties") or {}).keys())
            req = set((tool.get("inputSchema") or {}).get("required") or ())
            mcp_tools.append({
                "name": name,
                "group": _mcp_tool_group(name),
                "access": access,
                "description": str(tool.get("description") or ""),
                "params": [{"name": p, "required": p in req} for p in props],
            })
    except Exception:
        mcp_tools = []
    return 200, {"platform_features": PLATFORM_FEATURES, "mcp_tools": mcp_tools, "total_mcp_tools": len(mcp_tools)}


ROUTES = {
    "/review/api/mission": get_mission,
    "/review/api/codegraph/health": get_codegraph_health,
    "/review/api/pr/blast-radius": get_pr_blast_radius,
    "/review/api/chat/docs/freshness": get_docs_freshness,
    "/review/api/goals/links": get_goals_links,
    "/review/api/goals/code": get_goal_code,
    "/review/api/features": get_features,
}
POST_ROUTES = {
    "/review/api/mission/trash": post_mission_trash,
    "/review/api/goals/blueprint/draft": post_goal_blueprint_draft,
}
