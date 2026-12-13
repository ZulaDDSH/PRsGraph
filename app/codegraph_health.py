"""Architecture Health Trendline & PR Blast-Radius Analyzer for CodeGraph.

Stdlib-only, thread-safe module with atomic JSON persistence for tracking
per-repository CodeGraph health snapshots over time and analyzing PR blast
radius against a saved CodeGraph file summary.
"""
import contextlib
import json
import os
import tempfile
import threading
import time
from collections import deque
from pathlib import Path

import codegraph_store

HEALTH_FILE = Path(os.environ.get("WORK_DIR", "/work")) / "codegraph-health.json"
MAX_SNAPSHOTS_PER_REPO = 120
_LOCK = threading.Lock()

_COUNT_KEYS = (
    "files",
    "edges",
    "cycles",
    "spaghetti_clusters",
    "bidirectional_pairs",
    "hotspots",
    "god_files",
    "orphans",
)

_DELTA_KEYS = (
    "hotspots",
    "cycles",
    "spaghetti_clusters",
    "bidirectional_pairs",
    "god_files",
    "orphans",
)


def _int_val(mapping, *keys, default=0):
    if not isinstance(mapping, dict):
        return default
    for k in keys:
        if k in mapping and mapping[k] is not None:
            v = mapping[k]
            if isinstance(v, (list, tuple, set)):
                return len(v)
            try:
                return int(v)
            except (TypeError, ValueError):
                continue
    return default


def _extract_counts(audit_dict):
    """Extract normalized health counts from codegraph_store.audit_from_summary output."""
    if not isinstance(audit_dict, dict):
        return {k: 0 for k in _COUNT_KEYS}
    summary = audit_dict.get("summary")
    src = summary if isinstance(summary, dict) else audit_dict

    spaghetti_clusters = _int_val(
        src,
        "cycle_clusters",
        "spaghetti_clusters",
        default=_int_val(audit_dict, "spaghetti_clusters", default=0),
    )
    bidirectional_pairs = _int_val(
        src,
        "bidirectional_pairs",
        "file_cycles",
        default=_int_val(audit_dict, "file_cycles", default=0),
    )
    cycles = _int_val(
        src,
        "cycles",
        "files_in_cycles",
        "cycle_clusters",
        default=spaghetti_clusters,
    )
    hotspots = _int_val(
        src,
        "spaghetti_hotspots",
        "hotspots",
        default=_int_val(audit_dict, "spaghetti_hotspots", default=0),
    )
    god_files = _int_val(
        src,
        "god_files",
        default=_int_val(audit_dict, "god_files", default=0),
    )
    orphans = _int_val(
        src,
        "orphan_files",
        "orphans",
        default=_int_val(audit_dict, "orphan_files", default=0),
    )
    files = _int_val(
        src,
        "files",
        default=_int_val(audit_dict, "files", default=0),
    )
    edges = _int_val(
        src,
        "edges",
        default=_int_val(audit_dict, "edges", "file_edges", default=0),
    )
    return {
        "files": files,
        "edges": edges,
        "cycles": cycles,
        "spaghetti_clusters": spaghetti_clusters,
        "bidirectional_pairs": bidirectional_pairs,
        "hotspots": hotspots,
        "god_files": god_files,
        "orphans": orphans,
    }


def _read_store_unlocked():
    path = Path(HEALTH_FILE)
    if not path.is_file():
        return {"repos": {}}
    try:
        raw = path.read_text(encoding="utf-8")
        data = json.loads(raw)
        if isinstance(data, dict) and isinstance(data.get("repos"), dict):
            return data
    except (OSError, ValueError, TypeError):
        pass
    return {"repos": {}}


def _write_store_unlocked(data):
    path = Path(HEALTH_FILE)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(data, separators=(",", ":"), sort_keys=False)
    fd, tmp_name = tempfile.mkstemp(prefix=".codegraph-health-", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(payload)
            fh.flush()
            with contextlib.suppress(OSError):
                os.fsync(fh.fileno())
        os.replace(tmp_name, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp_name)
        raise


def _same_counts(a, b):
    return all(int(a.get(k, 0)) == int(b.get(k, 0)) for k in _COUNT_KEYS)


def record_snapshot(graph_id, repo, name, audit_dict, commit_sha="", ts=None):
    """Record a CodeGraph health snapshot for a repository.

    Appends to per-repo history (capped at 120 snapshots per repo). Skips
    recording if the latest snapshot for that repo has an identical commit_sha
    and identical counts.
    """
    counts = _extract_counts(audit_dict)
    snap_ts = int(ts) if ts is not None else int(time.time())
    repo_str = str(repo or "").strip()
    name_str = str(name or "").strip()
    gid_str = str(graph_id or "").strip()
    sha_str = str(commit_sha or "").strip()
    repo_key = repo_str or name_str or gid_str or "default"

    snapshot = {
        "ts": snap_ts,
        "graph_id": gid_str,
        "repo": repo_str or repo_key,
        "name": name_str,
        "commit_sha": sha_str,
        **counts,
    }

    with _LOCK:
        store = _read_store_unlocked()
        repos = store.setdefault("repos", {})
        snaps = repos.get(repo_key)
        if not isinstance(snaps, list):
            snaps = []
            repos[repo_key] = snaps

        if snaps:
            latest = snaps[-1]
            if (
                isinstance(latest, dict)
                and str(latest.get("commit_sha", "")) == sha_str
                and _same_counts(latest, snapshot)
            ):
                return dict(latest)

        snaps.append(snapshot)
        if len(snaps) > MAX_SNAPSHOTS_PER_REPO:
            repos[repo_key] = snaps[-MAX_SNAPSHOTS_PER_REPO:]
        _write_store_unlocked(store)
        return dict(snapshot)


def _compute_delta(snaps):
    if len(snaps) < 2:
        return {k: 0 for k in _DELTA_KEYS}
    prev, curr = snaps[-2], snaps[-1]
    return {k: int(curr.get(k, 0)) - int(prev.get(k, 0)) for k in _DELTA_KEYS}


def get_history(repo="", graph_id="", limit=40):
    """Return health snapshot history and latest-vs-previous deltas."""
    try:
        lim = max(1, min(MAX_SNAPSHOTS_PER_REPO, int(limit)))
    except (TypeError, ValueError):
        lim = 40

    repo_q = str(repo or "").strip()
    gid_q = str(graph_id or "").strip()

    with _LOCK:
        store = _read_store_unlocked()
        repos = store.get("repos", {})

    resolved_repo = repo_q
    snaps = None

    if repo_q:
        if repo_q in repos and isinstance(repos[repo_q], list):
            snaps = repos[repo_q]
        else:
            low = repo_q.lower()
            for k, v in repos.items():
                if k.lower() == low and isinstance(v, list):
                    resolved_repo = k
                    snaps = v
                    break

    if snaps is None and gid_q:
        for k, v in repos.items():
            if not isinstance(v, list):
                continue
            if any(isinstance(item, dict) and item.get("graph_id") == gid_q for item in v):
                resolved_repo = k
                snaps = v
                break

    if not snaps:
        return {
            "repo": resolved_repo,
            "snapshots": [],
            "delta": {k: 0 for k in _DELTA_KEYS},
        }

    clean_snaps = [dict(s) for s in snaps if isinstance(s, dict)]
    sliced = clean_snaps[-lim:]
    return {
        "repo": resolved_repo,
        "snapshots": sliced,
        "delta": _compute_delta(sliced),
    }


def _norm_path(raw):
    p = str(raw or "").strip().replace("\\", "/")
    while p.startswith("./"):
        p = p[2:]
    p = p.lstrip("/")
    while "//" in p:
        p = p.replace("//", "/")
    return p


def _strip_node_prefix(raw):
    text = str(raw or "")
    for prefix in ("file:", "outside:", "folder:"):
        if text.startswith(prefix):
            return text[len(prefix):]
    return text


def _module_of(fp):
    parts = [seg for seg in fp.split("/") if seg]
    if len(parts) >= 3:
        return "/".join(parts[:2])
    if len(parts) == 2:
        return parts[0]
    return "(root)"


def _extract_graph(graph_data):
    """Normalize either a codegraph_store file summary or nodes/links dict."""
    files_set = set()
    file_symbols = {}
    file_internal = {}
    edges = []  # list of (src, dst, kind, weight)

    if not isinstance(graph_data, dict):
        return [], {}, {}, []

    if "file_edges" in graph_data or "files" in graph_data:
        for fp in graph_data.get("files") or ():
            np = _norm_path(fp)
            if np:
                files_set.add(np)
        for fp, cnt in (graph_data.get("file_symbols") or {}).items():
            np = _norm_path(fp)
            if np:
                files_set.add(np)
                file_symbols[np] = int(cnt or 0)
        for fp, cnt in (graph_data.get("file_internal") or {}).items():
            np = _norm_path(fp)
            if np:
                file_internal[np] = int(cnt or 0)
        for edge in graph_data.get("file_edges") or ():
            if isinstance(edge, (list, tuple)) and len(edge) >= 2:
                sf = _norm_path(edge[0])
                tf = _norm_path(edge[1])
                kind = str(edge[2]) if len(edge) >= 3 and edge[2] else "imports"
                cnt = int(edge[3]) if len(edge) >= 4 and edge[3] is not None else 1
                if sf and tf:
                    files_set.add(sf)
                    files_set.add(tf)
                    edges.append((sf, tf, kind, cnt))
    elif "nodes" in graph_data:
        id_to_path = {}
        for node in graph_data.get("nodes") or ():
            if not isinstance(node, dict):
                continue
            kind = str(node.get("kind") or "")
            raw_path = node.get("path") or _strip_node_prefix(node.get("id", ""))
            np = _norm_path(raw_path)
            nid = str(node.get("id") or np)
            if kind == "folder":
                continue
            if np:
                id_to_path[nid] = np
                id_to_path[np] = np
                files_set.add(np)
                if "symbols" in node:
                    file_symbols[np] = int(node.get("symbols") or 0)
                if "internal" in node:
                    file_internal[np] = int(node.get("internal") or 0)
        raw_links = graph_data.get("links") or graph_data.get("edges") or ()
        for link in raw_links:
            if not isinstance(link, dict):
                continue
            s_raw = link.get("source", link.get("from", ""))
            t_raw = link.get("target", link.get("to", ""))
            sf = id_to_path.get(str(s_raw)) or _norm_path(_strip_node_prefix(s_raw))
            tf = id_to_path.get(str(t_raw)) or _norm_path(_strip_node_prefix(t_raw))
            kind = str(link.get("kind") or "imports")
            cnt = int(link.get("count", link.get("weight", 1)) or 1)
            if sf and tf:
                files_set.add(sf)
                files_set.add(tf)
                edges.append((sf, tf, kind, cnt))

    return sorted(files_set), file_symbols, file_internal, edges


def _match_changed_files(all_files, changed_files):
    exact = set(all_files)
    lower_map = {}
    for fp in all_files:
        lower_map.setdefault(fp.lower(), fp)

    matched = []
    seen = set()
    unmatched_count = 0

    for raw in changed_files or ():
        cand = _norm_path(raw)
        if not cand:
            continue
        hit = None
        if cand in exact:
            hit = cand
        elif cand.lower() in lower_map:
            hit = lower_map[cand.lower()]
        else:
            cand_low = cand.lower()
            suffix_slash = "/" + cand_low
            # 1) Graph file ends with /cand (changed file is relative suffix of graph path)
            hits = [fp for fp in all_files if fp.lower().endswith(suffix_slash)]
            if not hits:
                # 2) Changed file ends with /graph_file (changed file has extra repo prefix)
                hits = [fp for fp in all_files if cand_low.endswith("/" + fp.lower())]
            if hits:
                # Prefer longest graph path match (most specific)
                hits.sort(key=lambda p: (-len(p), p))
                hit = hits[0]

        if hit is not None:
            if hit not in seen:
                seen.add(hit)
                matched.append(hit)
        else:
            unmatched_count += 1

    return matched, unmatched_count


def _build_audit_if_needed(all_files, file_symbols, file_internal, edges, audit_dict):
    if isinstance(audit_dict, dict):
        return audit_dict
    summary = {
        "files": all_files,
        "file_symbols": file_symbols,
        "file_internal": file_internal,
        "file_edges": edges,
    }
    audit_fn = getattr(codegraph_store, "audit_graph", None) or codegraph_store.audit_from_summary
    try:
        return audit_fn(summary, scope="", limit=200)
    except TypeError:
        return audit_fn(summary)


def analyze_pr_blast_radius(graph_data, changed_files, audit_dict=None):
    """Analyze the architectural blast radius of a PR's changed files against a CodeGraph."""
    all_files, file_symbols, file_internal, edges = _extract_graph(graph_data)
    matched_files, unmatched_count = _match_changed_files(all_files, changed_files)
    matched_set = set(matched_files)

    # Build directed adjacency:
    # forward[src] -> set of dst (src depends on dst; dst is callee of src)
    # reverse[dst] -> set of src (src depends on dst; src is caller of dst)
    forward = {}
    reverse = {}
    for sf, tf, _kind, _cnt in edges:
        if sf == tf:
            continue
        forward.setdefault(sf, set()).add(tf)
        reverse.setdefault(tf, set()).add(sf)

    # 1-hop direct callers (upstream dependents of matched files)
    direct_callers_set = set()
    for mf in matched_files:
        for caller in reverse.get(mf, ()):
            if caller not in matched_set:
                direct_callers_set.add(caller)

    # 2-hop upstream dependents (callers of direct callers, excluding matched and 1-hop)
    two_hop_set = set()
    queue = deque(direct_callers_set)
    while queue:
        cur = queue.popleft()
        for caller in reverse.get(cur, ()):
            if caller not in matched_set and caller not in direct_callers_set:
                two_hop_set.add(caller)

    # Direct callees (downstream dependencies of matched files)
    direct_callees_set = set()
    for mf in matched_files:
        for callee in forward.get(mf, ()):
            if callee not in matched_set:
                direct_callees_set.add(callee)

    direct_callers = sorted(direct_callers_set)
    two_hop_callers = sorted(two_hop_set)
    direct_callees = sorted(direct_callees_set)
    two_hop_count = len(two_hop_callers)

    # Affected modules/directories ranked by number of impacted files
    mod_counts = {}
    for fp in (*matched_files, *direct_callers, *two_hop_callers):
        m = _module_of(fp)
        mod_counts[m] = mod_counts.get(m, 0) + 1
    affected_modules = [
        m for m, _cnt in sorted(mod_counts.items(), key=lambda kv: (-kv[1], kv[0]))
    ]

    # Cross-reference audit findings for cycle membership and hotspot status
    audit = _build_audit_if_needed(all_files, file_symbols, file_internal, edges, audit_dict) if matched_files else {}
    cycle_files = set()
    for cl in audit.get("spaghetti_clusters") or ():
        if isinstance(cl, dict):
            for fp in cl.get("files") or ():
                cycle_files.add(_norm_path(fp))
    for fc in audit.get("file_cycles") or ():
        if isinstance(fc, dict):
            if fc.get("a"):
                cycle_files.add(_norm_path(fc["a"]))
            if fc.get("b"):
                cycle_files.add(_norm_path(fc["b"]))
    for pair in audit.get("bidirectional_pairs") or ():
        if isinstance(pair, dict):
            if pair.get("a"):
                cycle_files.add(_norm_path(pair["a"]))
            if pair.get("b"):
                cycle_files.add(_norm_path(pair["b"]))
        elif isinstance(pair, (list, tuple)) and len(pair) >= 2:
            cycle_files.add(_norm_path(pair[0]))
            cycle_files.add(_norm_path(pair[1]))

    hotspot_scores = {}
    for hs in audit.get("spaghetti_hotspots") or ():
        if isinstance(hs, dict) and hs.get("path"):
            hotspot_scores[_norm_path(hs["path"])] = int(hs.get("score", 0) or 0)

    in_cycles = [fp for fp in matched_files if fp in cycle_files]
    in_hotspots = sorted(
        [fp for fp in matched_files if fp in hotspot_scores],
        key=lambda fp: (-hotspot_scores[fp], fp),
    )

    # Compute risk score (0-100) and risk tier
    if not matched_files:
        score = 0
        risk = "low"
        summary_text = "No changed files matched the saved CodeGraph index."
    else:
        raw_score = (
            min(15, len(matched_files) * 2)
            + min(30, len(direct_callers) * 4)
            + min(20, two_hop_count * 2)
            + min(20, len(in_cycles) * 12)
            + min(20, len(in_hotspots) * 10)
            + min(10, max(0, len(affected_modules) - 1) * 3)
        )
        score = max(0, min(100, int(raw_score)))
        if score >= 75:
            risk = "critical"
        elif score >= 50:
            risk = "high"
        elif score >= 25:
            risk = "medium"
        else:
            risk = "low"

        parts = [
            f"{len(matched_files)} matched {'file' if len(matched_files) == 1 else 'files'}",
            f"{len(direct_callers)} direct {'caller' if len(direct_callers) == 1 else 'callers'}",
            f"{two_hop_count} 2-hop {'dependent' if two_hop_count == 1 else 'dependents'}",
            f"across {len(affected_modules)} {'module' if len(affected_modules) == 1 else 'modules'}",
        ]
        flags = []
        if in_cycles:
            flags.append(f"{len(in_cycles)} in cycle {'cluster' if len(in_cycles) == 1 else 'clusters'}")
        if in_hotspots:
            flags.append(f"{len(in_hotspots)} {'hotspot' if len(in_hotspots) == 1 else 'hotspots'}")
        flag_tail = ("; " + ", ".join(flags)) if flags else ""
        summary_text = f"{risk.capitalize()} blast radius (score {score}): " + ", ".join(parts) + flag_tail + "."

    focus_files = list(dict.fromkeys([*matched_files, *direct_callers]))[:50]

    return {
        "matched_files": matched_files,
        "unmatched_count": unmatched_count,
        "direct_callers": direct_callers,
        "direct_callees": direct_callees,
        "two_hop_count": two_hop_count,
        "affected_modules": affected_modules,
        "in_cycles": in_cycles,
        "in_hotspots": in_hotspots,
        "risk": risk,
        "score": score,
        "summary": summary_text,
        "focus_files": focus_files,
    }
