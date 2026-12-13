"""Target Code Projection & Code Proof verification for Goals (#goals).

Compares a Goal's Target Blueprint (expected files, required wiring edges, required
deletions/cuts, and test-coverage expectation) against a live saved CodeGraph summary
to produce:
  - per-contract pass/fail/missing/isolated status,
  - Code Proof % vs Milestone Checkbox % mismatch warnings,
  - Confidence tier (PR-Backed + Blueprint / Pinned Scope / Auto-Detected), and
  - a Projection Graph (solid green verified, dashed ghost missing, red strikethrough
    still-present removals) for visual Current-vs-Completed inspection.
"""
import re

import doc_freshness
import goals

MAX_ITEMS = 30
_TEST_FILE_RE = re.compile(r"(?:^|/)(?:tests?|specs?|__tests__)/|(?:tests?|spec)\.[a-z0-9]+$|^test_[^/]+\.py$", re.IGNORECASE)
_REMOVE_LINE_RE = re.compile(r"\b(?:remove|delete|drop|cut|prune|deprecate|eliminate|retire|archive)\b", re.IGNORECASE)
_CONNECT_RE = re.compile(
    r"([A-Za-z0-9_./-]+\.[A-Za-z0-9]{1,8})\s*(?:->|→|=>)\s*([A-Za-z0-9_./-]+\.[A-Za-z0-9]{1,8})"
)
_FOLDER_RE = re.compile(r"(?<![A-Za-z0-9_./:-])([A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)+)/?")


def _norm_path(raw):
    s = goals.clean_path(raw)
    if not s or len(s) > 240 or ".." in s.split("/"):
        return ""
    return s


def clean_blueprint(raw):
    """Validate and normalize a Goal Target Blueprint dict (or return None if empty)."""
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ValueError("blueprint must be an object")

    def _clean_list(val):
        if val is None:
            return []
        if isinstance(val, str):
            val = [x.strip() for x in re.split(r"[\n,]+", val) if x.strip()]
        if not isinstance(val, list):
            raise ValueError("blueprint path list must be an array")
        out, seen = [], set()
        for item in val[:MAX_ITEMS]:
            p = _norm_path(item)
            if p and p.lower() not in seen:
                seen.add(p.lower())
                out.append(p)
        return out

    must_exist = _clean_list(raw.get("must_exist"))
    must_remove = _clean_list(raw.get("must_remove"))

    raw_conn = raw.get("must_connect")
    if raw_conn is None:
        raw_conn = []
    if isinstance(raw_conn, str):
        parsed = []
        for line in raw_conn.splitlines():
            m = _CONNECT_RE.search(line)
            if m:
                parsed.append({"from": m.group(1), "to": m.group(2)})
        raw_conn = parsed
    if not isinstance(raw_conn, list):
        raise ValueError("blueprint.must_connect must be an array")
    must_connect, seen_c = [], set()
    for item in raw_conn[:MAX_ITEMS]:
        if isinstance(item, str):
            m = _CONNECT_RE.search(item)
            if not m:
                continue
            src, dst = _norm_path(m.group(1)), _norm_path(m.group(2))
        elif isinstance(item, dict):
            src, dst = _norm_path(item.get("from")), _norm_path(item.get("to"))
        else:
            continue
        if not src or not dst or src.lower() == dst.lower():
            continue
        key = (src.lower(), dst.lower())
        if key not in seen_c:
            seen_c.add(key)
            must_connect.append({"from": src, "to": dst})

    require_tests = bool(raw.get("require_tests", False))
    if not must_exist and not must_connect and not must_remove and not require_tests:
        return None
    return {
        "must_exist": must_exist,
        "must_connect": must_connect,
        "must_remove": must_remove,
        "require_tests": require_tests,
    }


def draft_blueprint(goal, linked_docs_text=None, pr_files=None):
    """Auto-draft a starter Target Blueprint from Goal text, linked Docs, and linked PR files."""
    lines = [str(goal.get("title") or ""), str(goal.get("description") or "")]
    for seg in (goal.get("segments") or ()):
        if isinstance(seg, dict):
            lines.append(str(seg.get("title") or ""))
            for ms in (seg.get("milestones") or ()):
                if isinstance(ms, dict):
                    lines.append(str(ms.get("title") or ""))
    for txt in (linked_docs_text or ()):
        if isinstance(txt, str) and txt.strip():
            lines.extend(txt.splitlines()[:250])

    must_exist, exist_seen = [], set()
    must_remove, rem_seen = [], set()
    must_connect, conn_seen = [], set()

    def _add_path(target_list, seen_set, p):
        np = _norm_path(p)
        if np and np.lower() not in seen_set and len(target_list) < MAX_ITEMS:
            seen_set.add(np.lower())
            target_list.append(np)

    for line in lines:
        if not line or not line.strip():
            continue
        for m in _CONNECT_RE.finditer(line):
            src, dst = _norm_path(m.group(1)), _norm_path(m.group(2))
            if src and dst and src.lower() != dst.lower():
                key = (src.lower(), dst.lower())
                if key not in conn_seen and len(must_connect) < MAX_ITEMS:
                    conn_seen.add(key)
                    must_connect.append({"from": src, "to": dst})
        refs = doc_freshness.extract_code_refs(line)
        for fm in _FOLDER_RE.finditer(line):
            tok = _norm_path(fm.group(1))
            if tok and not tok.startswith(("http", "https")) and "/" in tok and tok not in refs:
                refs.append(tok)
        if not refs:
            continue
        is_removal = bool(_REMOVE_LINE_RE.search(line))
        for r in refs:
            if is_removal:
                _add_path(must_remove, rem_seen, r)
            else:
                _add_path(must_exist, exist_seen, r)

    for pf in (pr_files or ()):
        np = _norm_path(pf)
        if np and np.lower() not in rem_seen:
            _add_path(must_exist, exist_seen, np)

    # Also include existing explicit code_scope paths if any
    cs = goal.get("code_scope") if isinstance(goal.get("code_scope"), dict) else {}
    for sp in (cs.get("paths") or ()):
        np = _norm_path(sp)
        if np and np.lower() not in rem_seen:
            _add_path(must_exist, exist_seen, np)

    return {
        "must_exist": must_exist[:MAX_ITEMS],
        "must_connect": must_connect[:MAX_ITEMS],
        "must_remove": must_remove[:MAX_ITEMS],
        "require_tests": bool(must_exist or must_connect),
    }


def _match_pattern(all_files, low_files, pat):
    p = _norm_path(pat)
    if not p:
        return []
    pl = p.lower()
    out = []
    for f, fl in zip(all_files, low_files):
        if fl == pl or fl.startswith(pl + "/") or fl.endswith("/" + pl) or ("/" not in pl and fl.rsplit("/", 1)[-1] == pl):
            out.append(f)
    return out


def _short_label(path):
    p = str(path or "").strip()
    if "/" not in p:
        return p
    parts = p.split("/")
    return "/".join(parts[-2:]) if len(parts) >= 2 else parts[-1]


def _milestone_pct(goal):
    total = done = 0
    for seg in (goal.get("segments") or ()):
        if not isinstance(seg, dict):
            continue
        for ms in (seg.get("milestones") or ()):
            if isinstance(ms, dict):
                total += 1
                if ms.get("done"):
                    done += 1
    return (int(100 * done / total) if total else 0), done, total


def evaluate_projection(goal, summary, audit=None, pr_files=None, explicit_paths=None):
    """Evaluate a Goal's Target Blueprint against a live CodeGraph file summary."""
    all_files = list((summary or {}).get("files") or ())
    low_files = [f.lower() for f in all_files]
    file_edges = list((summary or {}).get("file_edges") or ())
    file_syms = (summary or {}).get("file_symbols") or {}

    adj_out = {}
    adj_in = {}
    for edge in file_edges:
        if not isinstance(edge, (list, tuple)) or len(edge) < 2:
            continue
        src, dst = edge[0], edge[1]
        if src == dst:
            continue
        adj_out.setdefault(src, set()).add(dst)
        adj_in.setdefault(dst, set()).add(src)

    cycle_files = set()
    if isinstance(audit, dict):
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

    bp = clean_blueprint(goal.get("blueprint")) if isinstance(goal.get("blueprint"), dict) else None
    has_blueprint = bp is not None
    bp = bp or {"must_exist": [], "must_connect": [], "must_remove": [], "require_tests": False}

    # Confidence level
    has_pr = bool(pr_files)
    has_explicit = bool(explicit_paths)
    if has_blueprint and (has_pr or has_explicit):
        confidence, confidence_label = "high", "High — Blueprint + " + ("PR-Backed Commits" if has_pr else "Pinned Scope")
    elif has_blueprint:
        confidence, confidence_label = "high", "High — Target Blueprint Contract"
    elif has_pr:
        confidence, confidence_label = "medium", "Medium — PR-Backed Commits (add Blueprint for full proof)"
    elif has_explicit:
        confidence, confidence_label = "medium", "Medium — Pinned Code Scope (add Blueprint for target proof)"
    else:
        confidence, confidence_label = "low", "Low — Auto-Detected Only (pin paths or draft a Blueprint)"

    contracts = []
    nodes_map = {}  # id -> {id, label, full_path, state, role, callers, callees, symbols}
    edges_out = []  # {from, to, state}

    def _add_node(nid, label, full_path, state, role="target"):
        rank = {"still_present": 0, "missing": 1, "isolated": 2, "verified": 3, "context": 4}
        cur = nodes_map.get(nid)
        if cur is None or rank.get(state, 9) < rank.get(cur["state"], 9):
            nodes_map[nid] = {
                "id": nid,
                "label": label,
                "full_path": full_path,
                "state": state,
                "role": role,
                "callers": len(adj_in.get(full_path, ())),
                "callees": len(adj_out.get(full_path, ())),
                "symbols": int(file_syms.get(full_path) or 0),
                "in_cycle": full_path in cycle_files,
            }

    verified_target_files = set()

    # 1. must_exist contracts
    for pat in bp["must_exist"]:
        hits = _match_pattern(all_files, low_files, pat)
        if not hits:
            contracts.append({
                "kind": "must_exist",
                "target": pat,
                "status": "missing",
                "detail": "Not found in the latest CodeGraph yet",
                "matched": [],
            })
            _add_node("ghost:" + pat, _short_label(pat), pat, "missing", "target")
        else:
            wired_hits = [h for h in hits if adj_in.get(h) or adj_out.get(h)]
            verified_target_files.update(hits)
            if wired_hits:
                status = "verified"
                detail = f"Found {len(hits)} file(s), wired ({sum(len(adj_in.get(h, ())) for h in hits)} callers)"
            else:
                status = "isolated"
                detail = f"Found {len(hits)} file(s) on disk, but 0 callers and 0 dependencies yet"
            contracts.append({
                "kind": "must_exist",
                "target": pat,
                "status": status,
                "detail": detail,
                "matched": hits[:10],
            })
            rep = hits[0]
            _add_node(rep, _short_label(rep), rep, status, "target")
            # Add up to 2 external callers for context
            for caller in sorted(adj_in.get(rep, ()))[:2]:
                if caller not in verified_target_files:
                    _add_node(caller, _short_label(caller), caller, "context", "caller")
                    edges_out.append({"from": caller, "to": rep, "state": "verified"})

    # 2. must_connect contracts
    for conn in bp["must_connect"]:
        src_pat, dst_pat = conn["from"], conn["to"]
        src_hits = _match_pattern(all_files, low_files, src_pat)
        dst_hits = _match_pattern(all_files, low_files, dst_pat)
        connected_pair = None
        for sf in src_hits:
            outs = adj_out.get(sf, set())
            for df in dst_hits:
                if df in outs:
                    connected_pair = (sf, df)
                    break
            if connected_pair:
                break
        if connected_pair:
            sf, df = connected_pair
            verified_target_files.update((sf, df))
            contracts.append({
                "kind": "must_connect",
                "target": f"{src_pat} -> {dst_pat}",
                "status": "verified",
                "detail": f"Verified edge {sf} -> {df}",
                "matched": [sf, df],
            })
            _add_node(sf, _short_label(sf), sf, "verified", "caller")
            _add_node(df, _short_label(df), df, "verified", "target")
            edges_out.append({"from": sf, "to": df, "state": "verified"})
        else:
            src_id = src_hits[0] if src_hits else ("ghost:" + src_pat)
            dst_id = dst_hits[0] if dst_hits else ("ghost:" + dst_pat)
            _add_node(src_id, _short_label(src_hits[0] if src_hits else src_pat), src_hits[0] if src_hits else src_pat, "context" if src_hits else "missing", "caller")
            _add_node(dst_id, _short_label(dst_hits[0] if dst_hits else dst_pat), dst_hits[0] if dst_hits else dst_pat, "isolated" if dst_hits else "missing", "target")
            edges_out.append({"from": src_id, "to": dst_id, "state": "missing"})
            why = "Both files exist, but no dependency edge connects them yet" if (src_hits and dst_hits) else (
                f"Missing source {src_pat}" if not src_hits else f"Missing target {dst_pat}"
            )
            contracts.append({
                "kind": "must_connect",
                "target": f"{src_pat} -> {dst_pat}",
                "status": "missing",
                "detail": why,
                "matched": [],
            })

    # 3. must_remove contracts
    for pat in bp["must_remove"]:
        hits = _match_pattern(all_files, low_files, pat)
        if not hits:
            contracts.append({
                "kind": "must_remove",
                "target": pat,
                "status": "verified",
                "detail": "Confirmed removed from the latest CodeGraph",
                "matched": [],
            })
        else:
            contracts.append({
                "kind": "must_remove",
                "target": pat,
                "status": "still_present",
                "detail": f"{len(hits)} matching file(s) still present in the codebase",
                "matched": hits[:10],
            })
            rep = hits[0]
            _add_node(rep, _short_label(rep) + (f" (+{len(hits) - 1})" if len(hits) > 1 else ""), rep, "still_present", "remove")

    # 4. require_tests contract
    if bp["require_tests"]:
        test_callers = set()
        for f in verified_target_files:
            if _TEST_FILE_RE.search(f):
                test_callers.add(f)
            for caller in adj_in.get(f, ()):
                if _TEST_FILE_RE.search(caller):
                    test_callers.add(caller)
        if test_callers:
            contracts.append({
                "kind": "require_tests",
                "target": "Test coverage",
                "status": "verified",
                "detail": f"Covered by {len(test_callers)} test file(s)",
                "matched": sorted(test_callers)[:6],
            })
        else:
            contracts.append({
                "kind": "require_tests",
                "target": "Test coverage",
                "status": "missing",
                "detail": "No test file currently references the Goal's target files",
                "matched": [],
            })

    total_contracts = len(contracts)
    passed_contracts = sum(1 for c in contracts if c["status"] == "verified")
    code_proof_pct = int(round(100 * passed_contracts / total_contracts)) if total_contracts else None

    ms_pct, ms_done, ms_total = _milestone_pct(goal)
    mismatch_warning = ""
    if code_proof_pct is not None and ms_pct >= 80 and code_proof_pct < 100:
        remaining = total_contracts - passed_contracts
        mismatch_warning = f"Milestones are {ms_pct}% checked ({ms_done}/{ms_total}), but Code Proof is {code_proof_pct}% — {remaining} contract(s) still unverified in live code."

    # Dedupe edges
    seen_e, dedup_edges = set(), []
    for e in edges_out:
        k = (e["from"], e["to"], e["state"])
        if k not in seen_e:
            seen_e.add(k)
            dedup_edges.append(e)

    return {
        "has_blueprint": has_blueprint,
        "blueprint": bp,
        "confidence": confidence,
        "confidence_label": confidence_label,
        "milestone_pct": ms_pct,
        "code_proof_pct": code_proof_pct,
        "passed_contracts": passed_contracts,
        "total_contracts": total_contracts,
        "mismatch_warning": mismatch_warning,
        "contracts": contracts,
        "projection_graph": {
            "nodes": list(nodes_map.values())[:40],
            "edges": dedup_edges[:60],
        },
    }
