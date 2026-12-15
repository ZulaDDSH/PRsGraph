"""Persistent Example Repo Runtime Audit & Fallout 4 Parity Matrix store, live CodeGraph code-proof verifier, and API."""
import contextlib
import html as _html
import json
import os
import re
import threading
import time
from pathlib import Path

import errorlog
import mcp_core as core

PR = None
SEED_PATH = Path(__file__).with_name("runtime_status_seed.json")
VALID_STATUSES = ("live", "partial", "stub", "info")
STATUS_LABELS = {"live": "Working Live", "partial": "Partial / Half-Wired", "stub": "Missing / Stub", "info": "Audit Index"}
VALID_PRIOS = ("P0", "P1", "P2")
VALID_RADICLE = ("Full", "Partial", "Missing", "N/A")
VALID_ENGINE = ("Working Live", "Partial", "Missing")
SLUG_RE = re.compile(r"[^a-z0-9-]+")
CODE_TOKEN_RE = re.compile(r"(?:`([^`\n]{2,120})`|<code>([^<]{2,120})</code>)")
FILE_PATH_RE = re.compile(r"\b(?:opencw|launcher|radicle|src|include|modules|tools|scripts)/[A-Za-z0-9_./-]+\.[A-Za-z0-9]+\b")
PASCAL_RE = re.compile(r"\b[A-Z][a-z0-9]+(?:[A-Z][A-Za-z0-90-9]+)+\b")
PARITY_ID_RE = re.compile(r"\b(d\d{1,2}-\d{1,2})\b", re.I)
PR_SYNC_STOPWORDS = frozenset({
    "with", "from", "into", "that", "this", "when", "then", "than", "also", "only", "over", "under",
    "system", "systems", "engine", "runtime", "support", "full", "mode", "data", "core", "base",
    "game", "world", "file", "files", "load", "loading", "save", "state", "menu", "basic", "real",
    "live", "wire", "wired", "wiring", "work", "working", "check", "test", "tests", "fix", "fixes",
    "add", "added", "update", "updated", "parity", "feature", "features", "fallout", "radicle",
    "godot", "native", "bridge", "host", "manager", "service", "controller", "handler", "provider",
    "record", "records", "object", "objects", "player", "actor", "actors", "effect", "effects",
    "value", "values", "type", "types", "level", "items", "item", "list", "view", "screen", "panel",
})
MAX_MERGED_PRS_PER_ROW = 8
MAX_CHANGELOG = 60
GRAPHS_TTL = 60
_GRAPHS_CACHE = {}


def _pr():
    global PR
    if PR is None:
        import pr_review
        PR = pr_review
    return PR


def bind(pr_module):
    global PR
    PR = pr_module


def store_path():
    return _pr().DATA / "runtime-status.json"


def _now_iso():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _slug(text, fallback="item"):
    s = SLUG_RE.sub("-", str(text or "").strip().lower()).strip("-")
    return s[:64] or fallback


def _load_seed():
    if SEED_PATH.is_file():
        return json.loads(SEED_PATH.read_text(encoding="utf-8"))
    return {
        "version": 1,
        "meta": {
            "title": "Example Repo Runtime Audit",
            "engine_repo": "example-org/example-repo",
            "engine_ref": "main",
            "engine_pr": "",
            "radicle_repo": "example-org/example-tools",
            "radicle_ref": "main",
            "radicle_pr": "",
            "radicle_abi": "",
            "updated_at": _now_iso(),
        },
        "groups": ["Summary", "Core & Platform", "World & Environment", "Rendering & Audio", "Gameplay & UI"],
        "pages": [
            {"id": "overview", "group": "Summary", "title": "Overview Dashboard", "shortTitle": "Overview Dashboard",
             "status": "info", "statusLabel": "Audit Index", "summary": "Runtime subsystem audit overview.", "code_refs": []},
            {"id": "parity", "group": "Summary", "title": "Fallout 4 Runtime Parity Matrix", "shortTitle": "FO4 Parity Matrix",
             "status": "info", "statusLabel": "Dual-Repo Check", "summary": "Fallout 4 parity matrix.", "code_refs": []},
        ],
        "parity_domains": [],
        "active_work": {},
        "changelog": [],
    }


def _html_to_md(text):
    if not isinstance(text, str) or ("<" not in text and "&" not in text):
        return text
    s = re.sub(r"<code>(.*?)</code>", lambda m: "`" + _html.unescape(m.group(1)) + "`", text, flags=re.S)
    s = re.sub(r"<strong>(.*?)</strong>", lambda m: "**" + _html.unescape(m.group(1)) + "**", s, flags=re.S)
    s = re.sub(r"<em>(.*?)</em>", lambda m: "*" + _html.unescape(m.group(1)) + "*", s, flags=re.S)
    return _html.unescape(s) if ("<code>" in text or "<strong>" in text or "<em>" in text) else s


def _normalize(data):
    if not isinstance(data, dict):
        data = _load_seed()
    data.setdefault("version", 1)
    data.setdefault("meta", {})
    data["meta"].setdefault("title", "Example Repo Runtime Audit")
    data["meta"].setdefault("engine_repo", "example-org/example-repo")
    data["meta"].setdefault("engine_ref", "main")
    data["meta"].setdefault("radicle_repo", "example-org/example-tools")
    data["meta"].setdefault("radicle_ref", "main")
    data.setdefault("groups", ["Summary", "Core & Platform", "World & Environment", "Rendering & Audio", "Gameplay & UI"])
    data.setdefault("pages", [])
    for p in data["pages"]:
        if isinstance(p, dict):
            p.setdefault("code_refs", [])
            if "summary" in p:
                p["summary"] = _html_to_md(p["summary"])
            for k in ("live", "partial", "gaps"):
                if isinstance(p.get(k), list):
                    p[k] = [_html_to_md(x) for x in p[k]]
            if isinstance(p.get("table"), dict) and isinstance(p["table"].get("rows"), list):
                p["table"]["rows"] = [[_html_to_md(c) for c in row] for row in p["table"]["rows"]]
    data.setdefault("parity_domains", [])
    for d in data["parity_domains"]:
        if isinstance(d, dict):
            d.setdefault("rows", [])
            for idx, r in enumerate(d["rows"]):
                if isinstance(r, dict):
                    r.setdefault("id", f"{d.get('id', 'dom')}-{idx + 1}")
                    r.setdefault("code_refs", [])
                    r.setdefault("merged_prs", [])
                    if "evidence" in r:
                        r["evidence"] = _html_to_md(r["evidence"])
    data.setdefault("active_work", {})
    data.setdefault("changelog", [])
    return data


def _keep_bad_store(p, exc):
    try:
        os.replace(p, p.with_name(p.name + ".bad"))
    except OSError:
        pass
    errorlog.report("server", "The runtime status store could not be read, so it was replaced by the seed; the old file is kept as .bad", exc)


def _load_unlocked():
    p = store_path()
    if p.is_file():
        try:
            return _normalize(json.loads(p.read_text(encoding="utf-8")))
        except Exception as exc:
            _keep_bad_store(p, exc)
    seed = _normalize(_load_seed())
    _save_unlocked(seed)
    return seed


def _save_unlocked(data):
    p = store_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(f".tmp.{os.getpid()}.{time.time_ns()}")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, p)


def _record(data, actor, action, target, detail=""):
    data["meta"]["updated_at"] = _now_iso()
    data["meta"]["updated_by"] = str(actor or "unknown")[:64]
    log = data.setdefault("changelog", [])
    log.insert(0, {"at": data["meta"]["updated_at"], "by": str(actor or "unknown")[:64], "action": action, "target": str(target)[:120], "detail": str(detail or "")[:240]})
    del log[MAX_CHANGELOG:]


def _clean_str_list(items, limit=80, max_len=1200):
    if not isinstance(items, list):
        return []
    out = []
    for x in items[:limit]:
        s = str(x or "").strip()
        if s:
            out.append(s[:max_len])
    return out


def _clean_steps(items):
    out = []
    for s in (items or [])[:30]:
        if not isinstance(s, dict):
            continue
        name = str(s.get("name") or "").strip()[:120]
        if not name:
            continue
        status = str(s.get("status") or "partial").strip().lower()
        if status not in ("live", "partial", "stub"):
            status = "partial"
        try:
            pct = max(0, min(100, int(s.get("pct") or 0)))
        except (TypeError, ValueError):
            pct = 0
        step = {"name": name, "status": status, "pct": pct,
                "done": str(s.get("done") or "").strip()[:600],
                "left": str(s.get("left") or "").strip()[:600]}
        who = str(s.get("who") or "").strip()[:40]
        if who:
            step["who"] = who
        prs = _clean_str_list(s.get("prs"), 8, 160)
        if prs:
            step["prs"] = prs
        out.append(step)
    return out


def _clean_code_ref(ref, default_repo="example-org/example-repo"):
    if not isinstance(ref, dict):
        return None
    repo = str(ref.get("repo") or default_repo).strip()[:120]
    path = str(ref.get("path") or "").strip().lstrip("/")[:260]
    symbol = str(ref.get("symbol") or "").strip()[:140]
    if not path and not symbol:
        return None
    line = ref.get("line")
    try:
        line = max(1, int(line)) if line not in (None, "") else None
    except (TypeError, ValueError):
        line = None
    return {
        "repo": repo,
        "path": path,
        "line": line,
        "symbol": symbol,
        "claim": str(ref.get("claim") or "").strip()[:240],
        "note": str(ref.get("note") or "").strip()[:300],
    }


def _clean_code_refs(refs, default_repo="example-org/example-repo"):
    if not isinstance(refs, list):
        return []
    out = []
    for r in refs[:40]:
        c = _clean_code_ref(r, default_repo)
        if c:
            out.append(c)
    return out


def get_state():
    with core.file_lock(store_path()):
        return _load_unlocked()


def _subsystem_matchers(page):
    """Build normalized path prefixes, symbol tokens, and id keywords for matching live PRs/tasks to a subsystem."""
    paths = [str(p).strip().strip("/").lower() for p in (page.get("paths") or []) if str(p).strip()]
    syms = [str(s).strip().lower() for s in (page.get("symbols") or []) if len(str(s).strip()) >= 4]
    words = set()
    sid = str(page.get("id") or "").lower()
    for part in re.split(r"[-_\s/]+", sid):
        if len(part) >= 4 and part not in ("core", "misc", "main", "base", "test", "data"):
            words.add(part)
    for p in paths:
        leaf = p.rsplit("/", 1)[-1]
        if len(leaf) >= 4 and leaf not in ("scripts", "services", "scenes", "runtime", "editor", "assets", "core", "common", "shared"):
            words.add(leaf)
    return paths, syms, words


def _matches_subsystem(text_lower, file_paths_lower, paths, syms, words):
    for fp in file_paths_lower:
        for pref in paths:
            if fp == pref or fp.startswith(pref + "/"):
                return True
    for sym in syms:
        if sym in text_lower:
            return True
    for w in words:
        if re.search(rf"\b{re.escape(w)}\b", text_lower):
            return True
    return False


def live_active_work(data=None):
    """Compute live active work per subsystem from open GitHub PRs, active Chat tasks, and optional manual pins."""
    data = data or get_state()
    subs = [p for p in data.get("pages", []) if p.get("id") not in ("overview", "parity")]
    matchers = {p["id"]: _subsystem_matchers(p) for p in subs}
    out = {}

    def add(sid, entry):
        bucket = out.setdefault(sid, [])
        key = (entry.get("source"), entry.get("who", "").lower(), entry.get("what", ""))
        if not any((x.get("source"), x.get("who", "").lower(), x.get("what", "")) == key for x in bucket):
            bucket.append(entry)

    # 1. Live open PRs from pr_review.PRS
    pr = _pr()
    if pr is not None:
        prs = list((getattr(pr, "PRS", None) or {}).get("data") or [])
        details = getattr(pr, "DETAILS", None) or {}
        for row in prs:
            if not isinstance(row, dict):
                continue
            repo = str(row.get("repo") or "")
            num = row.get("number")
            title = str(row.get("title") or "").strip()
            branch = str(row.get("branch") or row.get("head") or "")
            author = str(row.get("author") or row.get("user") or "unknown").strip()
            sha = str(row.get("sha") or "")
            det = details.get((repo, num, sha)) or {}
            files = [str(f).strip().strip("/").lower() for f in (det.get("files") or []) if isinstance(f, str)]
            hay = f"{title} {branch}".lower()
            url = str(row.get("url") or (f"https://github.com/{repo}/pull/{num}" if repo and num else ""))
            status = "draft" if row.get("draft") else "open"
            short_repo = repo.split("/")[-1] if "/" in repo else repo
            what = f"{short_repo} PR #{num} ({status}): {title}" if short_repo else f"PR #{num} ({status}): {title}"
            for sid, (paths, syms, words) in matchers.items():
                if _matches_subsystem(hay, files, paths, syms, words):
                    add(sid, {"who": author, "source": "pr", "status": status, "what": what, "url": url, "repo": repo, "number": num})

    # 2. Live active tasks from chat.list_tasks()
    try:
        import chat
        tasks = (chat.list_tasks() or {}).get("tasks") or []
    except Exception:
        tasks = []
    for t in tasks:
        if not isinstance(t, dict):
            continue
        st = str(t.get("status") or "").lower()
        if st in ("done", "closed", "cancelled", "archived"):
            continue
        who = str(t.get("owner") or t.get("created_by") or "").strip()
        if who.startswith("agent:"):
            who = who[6:]
        if not who:
            who = "unassigned"
        title = str(t.get("title") or "").strip()
        desc = str(t.get("description") or "").strip()
        hay = f"{title} {desc}".lower()
        what = f"Task #{t.get('id')} ({st or 'open'}): {title}"
        for sid, (paths, syms, words) in matchers.items():
            if _matches_subsystem(hay, (), paths, syms, words):
                add(sid, {"who": who, "source": "task", "status": st or "open", "what": what, "task_id": t.get("id")})

    # 3. Manual pinned items (if any were explicitly set via API/MCP)
    for sid, items in (data.get("active_work") or {}).items():
        if sid not in matchers or not isinstance(items, list):
            continue
        for it in items:
            if isinstance(it, dict) and it.get("who") and it.get("what"):
                add(sid, {"who": str(it["who"]), "source": "pinned", "status": "pinned", "what": str(it["what"])})

    return out


def summary_stats(data):
    subs = [p for p in data.get("pages", []) if p.get("id") not in ("overview", "parity") and not p.get("steps")]
    rows = [r for d in data.get("parity_domains", []) for r in d.get("rows", [])]
    eng_live = sum(1 for r in rows if r.get("engine") == "Working Live")
    eng_partial = sum(1 for r in rows if r.get("engine") == "Partial")
    eng_missing = sum(1 for r in rows if r.get("engine") == "Missing")
    rad_app = [r for r in rows if r.get("radicle") != "N/A"]
    rad_full = sum(1 for r in rad_app if r.get("radicle") == "Full")
    rad_partial = sum(1 for r in rad_app if r.get("radicle") == "Partial")
    rad_missing = sum(1 for r in rad_app if r.get("radicle") == "Missing")
    verified_live = sum(1 for r in rows if (r.get("live_check") or {}).get("state") == "verified_live")
    unwired = sum(1 for r in rows if (r.get("live_check") or {}).get("state") == "unwired")
    missing_proof = sum(1 for r in rows if (r.get("live_check") or {}).get("state") == "missing_proof")
    merged_linked = sum(1 for r in rows if r.get("merged_prs"))
    return {
        "subsystems_total": len(subs),
        "subsystems_live": sum(1 for s in subs if s.get("status") == "live"),
        "subsystems_partial": sum(1 for s in subs if s.get("status") == "partial"),
        "subsystems_stub": sum(1 for s in subs if s.get("status") == "stub"),
        "parity_total": len(rows),
        "engine_live": eng_live,
        "engine_partial": eng_partial,
        "engine_missing": eng_missing,
        "engine_score_pct": round(((eng_live + eng_partial * 0.5) / len(rows)) * 100) if rows else 0,
        "radicle_applicable": len(rad_app),
        "radicle_full": rad_full,
        "radicle_partial": rad_partial,
        "radicle_missing": rad_missing,
        "radicle_score_pct": round(((rad_full + rad_partial * 0.5) / len(rad_app)) * 100) if rad_app else 0,
        "verified_live": verified_live,
        "unwired": unwired,
        "missing_proof": missing_proof,
        "merged_linked": merged_linked,
    }


def _find_graph_for_repo(repo):
    """Locate the latest CodeGraph SQLite DB for `repo` (checks repo graph first, then saved graphs)."""
    pr = _pr()
    if pr is None:
        return None, None
    try:
        import codegraph_store as cgs
    except Exception:
        return None, None
    # 1. Direct per-repo graph
    try:
        cand = cgs.filename(pr, repo)
        if cand.is_file():
            with contextlib.closing(cgs.open_graph(cand)) as db:
                row = db.execute("SELECT repo, sha FROM pr_graph_origin LIMIT 1").fetchone()
                sha = row[1] if row else "main"
            return cand, sha
    except Exception:
        pass
    # 2. Newest saved graph whose source/name matches repo
    try:
        folder = cgs.saved_folder(pr)
        if folder.is_dir():
            short = repo.split("/")[-1].lower()
            matches = []
            for f in folder.glob("*.db"):
                try:
                    with contextlib.closing(cgs.open_graph(f)) as db:
                        row = db.execute("SELECT meta FROM saved_graph_origin LIMIT 1").fetchone()
                        if not row:
                            continue
                        meta = json.loads(row[0])
                        src = str(meta.get("source") or "").lower()
                        name = str(meta.get("name") or "").lower()
                        if repo.lower() in src or short in src or short in name:
                            matches.append((f.stat().st_mtime, f, meta.get("sha") or "main"))
                except Exception:
                    continue
            if matches:
                matches.sort(key=lambda x: x[0], reverse=True)
                return matches[0][1], matches[0][2]
    except Exception:
        pass
    return None, None


def _mtime(path):
    try:
        return path.stat().st_mtime_ns
    except OSError:
        return 0


def _find_graph_cached(repo):
    import codegraph_store as cgs
    pr = _pr()
    stamp = (str(pr.DATA), _mtime(cgs.saved_folder(pr)), _mtime(cgs.filename(pr, repo)))
    hit = _GRAPHS_CACHE.get(repo)
    if hit and hit[0] == stamp and time.monotonic() - hit[1] < GRAPHS_TTL:
        return hit[2]
    found = _find_graph_for_repo(repo)
    _GRAPHS_CACHE[repo] = (stamp, time.monotonic(), found)
    return found


def available_graphs(data=None):
    data = data or get_state()
    meta = data.get("meta") or {}
    out = {}
    for key, default_repo in (("engine", "example-org/example-repo"), ("radicle", "example-org/example-tools")):
        repo = meta.get(f"{key}_repo") or default_repo
        path, sha = _find_graph_cached(repo)
        out[key] = {"repo": repo, "indexed": bool(path), "sha": sha or meta.get(f"{key}_ref") or "main"}
    return out


def _extract_tokens(text):
    """Extract candidate code symbols and file paths from HTML/plain evidence strings."""
    raw = str(text or "")
    syms, paths = [], []
    seen_s, seen_p = set(), set()
    for m_tok in CODE_TOKEN_RE.findall(raw):
        t = (m_tok[0] or m_tok[1] or "").strip()
        if "/" in t and not t.startswith("--"):
            p = t.lstrip("/")
            if p not in seen_p:
                seen_p.add(p)
                paths.append(p)
        elif re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.:]{2,80}", t):
            base = t.split(".")[0].split("::")[0]
            if len(base) >= 3 and base not in seen_s and base[0].isupper():
                seen_s.add(base)
                syms.append(base)
    for fp in FILE_PATH_RE.findall(raw):
        if fp not in seen_p:
            seen_p.add(fp)
            paths.append(fp)
    if not syms:
        for m in PASCAL_RE.findall(re.sub(r"<[^>]+>", " ", raw)):
            if m not in seen_s and m not in ("Working", "Partial", "Missing", "Radicle", "Fallout", "Creation", "Engine", "Godot"):
                seen_s.add(m)
                syms.append(m)
    return syms[:24], paths[:16]


def _query_graph(db_path, repo, sha, symbols, paths, code_refs):
    """Verify symbols, directory/file paths, and explicit code_refs against one SQLite CodeGraph."""
    import codegraph_store as cgs
    ref_sha = sha or "main"
    sym_results = []
    path_results = []
    ref_results = []
    with contextlib.closing(cgs.open_graph(db_path)) as db:
        for sym in symbols:
            rows = db.execute(
                "SELECT id, name, kind, file_path, start_line FROM nodes WHERE lower(name)=lower(?) ORDER BY CASE kind WHEN 'class' THEN 0 WHEN 'struct' THEN 1 WHEN 'interface' THEN 2 ELSE 3 END, start_line LIMIT 5",
                (sym,),
            ).fetchall()
            if not rows:
                rows = db.execute(
                    "SELECT id, name, kind, file_path, start_line FROM nodes WHERE instr(lower(name), lower(?)) > 0 ORDER BY length(name), start_line LIMIT 3",
                    (sym,),
                ).fetchall()
            if rows:
                nid, name, kind, fpath, line = rows[0]
                callers = db.execute("SELECT COUNT(*) FROM edges WHERE target=?", (nid,)).fetchone()[0]
                clean_fp = str(fpath or "").lstrip("/")
                gh_url = f"https://github.com/{repo}/blob/{ref_sha}/{clean_fp}" + (f"#L{line}" if line else "")
                sym_results.append({
                    "symbol": sym, "found": True, "matched": name, "kind": kind,
                    "repo": repo, "sha": ref_sha, "file": clean_fp, "line": line, "callers": callers,
                    "github_url": gh_url, "matches": len(rows),
                })
            else:
                sym_results.append({"symbol": sym, "found": False, "repo": repo, "sha": ref_sha})

        for p in paths:
            clean_p = str(p or "").strip().strip("/")
            if not clean_p:
                continue
            like_prefix = clean_p.lower() + "/%"
            match = "FROM nodes WHERE lower(ltrim(file_path, '/'))=lower(?) OR lower(ltrim(file_path, '/')) LIKE ?"
            cnt = db.execute(f"SELECT COUNT(DISTINCT ltrim(file_path, '/')) {match}", (clean_p, like_prefix)).fetchone()[0]
            sample = [r[0] for r in db.execute(f"SELECT DISTINCT ltrim(file_path, '/') AS fp {match} ORDER BY fp LIMIT 6", (clean_p, like_prefix)).fetchall()]
            is_file = "." in clean_p.rsplit("/", 1)[-1]
            gh_kind = "blob" if is_file else "tree"
            path_results.append({
                "path": clean_p, "found": cnt > 0, "file_count": cnt, "sample_files": sample,
                "repo": repo, "sha": ref_sha,
                "github_url": f"https://github.com/{repo}/{gh_kind}/{ref_sha}/{clean_p}",
            })

        for ref in code_refs:
            r_repo = ref.get("repo") or repo
            if r_repo.lower() != repo.lower():
                continue
            r_path = str(ref.get("path") or "").lstrip("/")
            r_sym = str(ref.get("symbol") or "").strip()
            r_line = ref.get("line")
            found = False
            matched_line = r_line
            callers = 0
            if r_path:
                row = db.execute("SELECT id, start_line FROM nodes WHERE lower(file_path)=lower(?) LIMIT 1", (r_path,)).fetchone()
                if row:
                    found = True
                    if not matched_line:
                        matched_line = row[1]
            if r_sym:
                row = db.execute("SELECT id, file_path, start_line FROM nodes WHERE lower(name)=lower(?) LIMIT 1", (r_sym,)).fetchone()
                if row:
                    found = True
                    if not r_path:
                        r_path = str(row[1] or "").lstrip("/")
                    if not matched_line:
                        matched_line = row[2]
                    callers = db.execute("SELECT COUNT(*) FROM edges WHERE target=?", (row[0],)).fetchone()[0]
            gh_url = f"https://github.com/{r_repo}/blob/{ref_sha}/{r_path}" + (f"#L{matched_line}" if matched_line else "") if r_path else ""
            ref_results.append(dict(ref, found=found, resolved_path=r_path, resolved_line=matched_line, callers=callers, sha=ref_sha, github_url=gh_url))

    return sym_results, path_results, ref_results


def verify_code_proof(subsystem_id="", parity_id="", symbols=None, paths=None):
    """Verify claimed symbols, paths, and code_refs against live saved CodeGraphs."""
    data = get_state()
    meta = data.get("meta") or {}
    eng_repo = meta.get("engine_repo") or "example-org/example-repo"
    rad_repo = meta.get("radicle_repo") or "example-org/example-tools"

    syms = list(symbols or [])
    pths = list(paths or [])
    refs = []
    target_title = ""

    if subsystem_id:
        page = next((p for p in data.get("pages", []) if p.get("id") == subsystem_id), None)
        if not page:
            raise ValueError(f"subsystem '{subsystem_id}' not found")
        target_title = page.get("title") or subsystem_id
        syms = list(page.get("symbols") or [])
        pths = list(page.get("paths") or [])
        refs = list(page.get("code_refs") or [])
    elif parity_id:
        found_row = None
        for d in data.get("parity_domains", []):
            for r in d.get("rows", []):
                if r.get("id") == parity_id:
                    found_row = r
                    break
            if found_row:
                break
        if not found_row:
            raise ValueError(f"parity feature '{parity_id}' not found")
        target_title = found_row.get("feature") or parity_id
        ext_syms, ext_paths = _extract_tokens(found_row.get("evidence") or "")
        syms = ext_syms
        pths = ext_paths
        refs = list(found_row.get("code_refs") or [])

    eng_db, eng_sha = _find_graph_for_repo(eng_repo)
    rad_db, rad_sha = _find_graph_for_repo(rad_repo)

    sym_map = {}
    path_map = {}
    verified_refs = []

    if eng_db:
        s_res, p_res, r_res = _query_graph(eng_db, eng_repo, eng_sha, syms, pths, refs)
        for item in s_res:
            sym_map[item["symbol"]] = item
        for item in p_res:
            path_map[item["path"]] = item
        verified_refs.extend(r_res)

    if rad_db:
        missing_syms = [s for s in syms if not sym_map.get(s, {}).get("found")]
        missing_paths = [p for p in pths if not path_map.get(p, {}).get("found")]
        s_res, p_res, r_res = _query_graph(rad_db, rad_repo, rad_sha, missing_syms, missing_paths, refs)
        for item in s_res:
            if item.get("found") or item["symbol"] not in sym_map:
                sym_map[item["symbol"]] = item
        for item in p_res:
            if item.get("found") or item["path"] not in path_map:
                path_map[item["path"]] = item
        verified_refs.extend(r_res)

    # Fallback GitHub links even if no CodeGraph is indexed yet
    for s in syms:
        if s not in sym_map:
            sym_map[s] = {"symbol": s, "found": False, "repo": eng_repo, "sha": eng_sha or meta.get("engine_ref") or "main", "no_graph": not eng_db}
    for p in pths:
        cp = str(p or "").strip().strip("/")
        if cp and cp not in path_map:
            is_file = "." in cp.rsplit("/", 1)[-1]
            ref_s = eng_sha or meta.get("engine_ref") or "main"
            path_map[cp] = {
                "path": cp, "found": False, "file_count": 0, "sample_files": [],
                "repo": eng_repo, "sha": ref_s, "no_graph": not eng_db,
                "github_url": f"https://github.com/{eng_repo}/{'blob' if is_file else 'tree'}/{ref_s}/{cp}",
            }
    if not verified_refs and refs:
        for ref in refs:
            r_repo = ref.get("repo") or eng_repo
            r_path = str(ref.get("path") or "").lstrip("/")
            r_line = ref.get("line")
            r_sha = (rad_sha if r_repo.lower() == rad_repo.lower() else eng_sha) or "main"
            gh_url = f"https://github.com/{r_repo}/blob/{r_sha}/{r_path}" + (f"#L{r_line}" if r_line else "") if r_path else ""
            verified_refs.append(dict(ref, found=False, no_graph=True, resolved_path=r_path, resolved_line=r_line, sha=r_sha, github_url=gh_url))

    sym_list = [sym_map[s] for s in syms if s in sym_map]
    path_list = [path_map[str(p).strip().strip("/")] for p in pths if str(p).strip().strip("/") in path_map]
    verified_count = sum(1 for x in sym_list if x.get("found")) + sum(1 for x in path_list if x.get("found")) + sum(1 for x in verified_refs if x.get("found"))
    total_checked = len(sym_list) + len(path_list) + len(verified_refs)
    return {
        "target": target_title,
        "graphs": {
            "engine": {"repo": eng_repo, "indexed": bool(eng_db), "sha": eng_sha or meta.get("engine_ref") or "main"},
            "radicle": {"repo": rad_repo, "indexed": bool(rad_db), "sha": rad_sha or meta.get("radicle_ref") or "main"},
        },
        "verified_count": verified_count,
        "total_checked": total_checked,
        "symbols": sym_list,
        "paths": path_list,
        "code_refs": verified_refs,
    }


def _row_keywords(row):
    words = []
    seen = set()
    for raw in re.findall(r"[A-Za-z0-9]{4,}", str(row.get("feature") or "")):
        w = raw.lower()
        if w not in PR_SYNC_STOPWORDS and w not in seen:
            seen.add(w)
            words.append(w)
    syms = []
    seen_s = set()
    for s in PASCAL_RE.findall(str(row.get("evidence") or "")):
        if len(s) >= 6 and s.lower() not in seen_s:
            seen_s.add(s.lower())
            syms.append(s.lower())
    for ref in row.get("code_refs") or []:
        s = str((ref or {}).get("symbol") or "").strip()
        if len(s) >= 6 and s.lower() not in seen_s:
            seen_s.add(s.lower())
            syms.append(s.lower())
    return words, syms


def _normalize_pr_entry(repo, raw):
    num = raw.get("number")
    if not num:
        return None
    title = str(raw.get("title") or "").strip()[:200]
    body = str(raw.get("body") or "").strip()[:800]
    merged_at = str(raw.get("merged_at") or "").strip()
    sha = str(raw.get("merge_commit_sha") or ((raw.get("head") or {}).get("sha")) or "").strip()[:40]
    url = str(raw.get("html_url") or f"https://github.com/{repo}/pull/{num}").strip()
    return {"number": int(num), "title": title, "body": body, "sha": sha, "merged_at": merged_at, "url": url, "repo": repo}


def _fetch_merged_prs(repo, max_prs=150):
    pr = _pr()
    if pr is None or not repo or "/" not in repo:
        return []
    merged = []
    max_pages = max(1, min(6, (int(max_prs) + 99) // 100 + 1))
    for page in range(1, max_pages + 1):
        try:
            raw_res = pr.gh(f"/repos/{repo}/pulls?state=closed&sort=updated&direction=desc&per_page=100&page={page}")
            items = json.loads(raw_res) if isinstance(raw_res, (bytes, bytearray, str)) else raw_res
        except Exception as exc:
            errorlog.report("server", f"Failed to fetch merged PRs for {repo}", exc)
            break
        if not isinstance(items, list) or not items:
            break
        for raw in items:
            if not isinstance(raw, dict) or not raw.get("merged_at"):
                continue
            entry = _normalize_pr_entry(repo, raw)
            if entry:
                merged.append(entry)
                if len(merged) >= max_prs:
                    return merged
        if len(items) < 100:
            break
    return merged


def _match_pr_to_rows(pr_item, rows_with_kw):
    title = str(pr_item.get("title") or "")
    body = str(pr_item.get("body") or "")
    title_ids = {m.lower() for m in PARITY_ID_RE.findall(title)}
    body_ids = {m.lower() for m in PARITY_ID_RE.findall(body)}
    explicit_ids = title_ids | body_ids
    matched = []
    if explicit_ids:
        for row, _kw, _syms in rows_with_kw:
            if str(row.get("id") or "").lower() in explicit_ids:
                matched.append((row, "id"))
        if matched:
            return matched
    title_lower = title.lower()
    title_words = set(re.findall(r"[a-z0-9]{4,}", title_lower))
    for row, words, syms in rows_with_kw:
        if any(s in title_lower for s in syms):
            matched.append((row, "symbol"))
            continue
        if len(words) >= 2:
            hits = sum(1 for w in words if w in title_words)
            needed = 2 if len(words) >= 2 else 1
            if hits >= needed:
                matched.append((row, "keyword"))
        elif len(words) == 1 and len(words[0]) >= 6 and words[0] in title_words:
            matched.append((row, "keyword"))
    return matched


def _attach_merged_pr(row, pr_item, matched_by):
    prs = row.setdefault("merged_prs", [])
    compact = {
        "number": pr_item["number"],
        "title": pr_item["title"],
        "sha": pr_item["sha"],
        "merged_at": pr_item["merged_at"],
        "url": pr_item["url"],
        "repo": pr_item["repo"],
        "matched_by": matched_by,
    }
    for idx, existing in enumerate(prs):
        if existing.get("number") == compact["number"] and str(existing.get("repo") or "").lower() == compact["repo"].lower():
            if matched_by == "id" and existing.get("matched_by") != "id":
                prs[idx] = compact
                return True
            return False
    prs.insert(0, compact)
    prs.sort(key=lambda x: str(x.get("merged_at") or ""), reverse=True)
    del prs[MAX_MERGED_PRS_PER_ROW:]
    return True


def _query_one_row_on_db(db, syms, pths, refs):
    v_syms = 0
    v_paths = 0
    callers = 0
    seen_nodes = set()
    for sym in syms:
        row = db.execute(
            "SELECT id FROM nodes WHERE lower(name)=lower(?) ORDER BY CASE kind WHEN 'class' THEN 0 WHEN 'struct' THEN 1 WHEN 'interface' THEN 2 ELSE 3 END, start_line LIMIT 1",
            (sym,),
        ).fetchone()
        if not row:
            row = db.execute(
                "SELECT id FROM nodes WHERE instr(lower(name), lower(?)) > 0 ORDER BY length(name), start_line LIMIT 1",
                (sym,),
            ).fetchone()
        if row:
            v_syms += 1
            if row[0] not in seen_nodes:
                seen_nodes.add(row[0])
                callers += db.execute("SELECT COUNT(*) FROM edges WHERE target=?", (row[0],)).fetchone()[0]
    for p in pths:
        cp = str(p or "").strip().strip("/")
        if not cp:
            continue
        cnt = db.execute(
            "SELECT 1 FROM nodes WHERE lower(ltrim(file_path, '/'))=lower(?) OR lower(ltrim(file_path, '/')) LIKE ? LIMIT 1",
            (cp, cp.lower() + "/%"),
        ).fetchone()
        if cnt:
            v_paths += 1
    for ref in refs:
        r_sym = str((ref or {}).get("symbol") or "").strip()
        r_path = str((ref or {}).get("path") or "").lstrip("/")
        if r_sym:
            row = db.execute("SELECT id FROM nodes WHERE lower(name)=lower(?) LIMIT 1", (r_sym,)).fetchone()
            if row:
                v_syms += 1
                if row[0] not in seen_nodes:
                    seen_nodes.add(row[0])
                    callers += db.execute("SELECT COUNT(*) FROM edges WHERE target=?", (row[0],)).fetchone()[0]
        elif r_path:
            row = db.execute("SELECT id FROM nodes WHERE lower(file_path)=lower(?) LIMIT 1", (r_path,)).fetchone()
            if row:
                v_paths += 1
    return v_syms, v_paths, callers


def _verify_rows_against_graphs(data, target_rows=None):
    import codegraph_store as cgs
    meta = data.get("meta") or {}
    eng_repo = meta.get("engine_repo") or "example-org/example-repo"
    rad_repo = meta.get("radicle_repo") or "example-org/example-tools"
    eng_db_path, eng_sha = _find_graph_for_repo(eng_repo)
    rad_db_path, rad_sha = _find_graph_for_repo(rad_repo)
    rows = target_rows if target_rows is not None else [r for d in data.get("parity_domains", []) for r in d.get("rows", [])]
    now = _now_iso()
    stats = {"verified_live": 0, "unwired": 0, "merged_unverified": 0, "missing_proof": 0, "unverified": 0}
    eng_db = cgs.open_graph(eng_db_path) if eng_db_path else None
    rad_db = cgs.open_graph(rad_db_path) if rad_db_path else None
    try:
        for row in rows:
            ext_syms, ext_paths = _extract_tokens(row.get("evidence") or "")
            for pr_item in row.get("merged_prs") or []:
                for tok in PASCAL_RE.findall(str(pr_item.get("title") or "")):
                    if tok not in ext_syms:
                        ext_syms.append(tok)
            refs = list(row.get("code_refs") or [])
            v_syms, v_paths, callers = 0, 0, 0
            if eng_db is not None:
                v_syms, v_paths, callers = _query_one_row_on_db(eng_db, ext_syms, ext_paths, refs)
            if rad_db is not None and v_syms == 0 and v_paths == 0:
                rv_syms, rv_paths, r_callers = _query_one_row_on_db(rad_db, ext_syms, ext_paths, refs)
                v_syms += rv_syms
                v_paths += rv_paths
                callers += r_callers
            pr_cnt = len(row.get("merged_prs") or [])
            if v_syms > 0 and callers > 0:
                state = "verified_live"
                summary = f"Verified live ({v_syms} symbol(s), {callers} caller(s))"
            elif (v_syms > 0 or v_paths > 0) and callers == 0:
                state = "unwired"
                summary = f"Code present ({v_syms} symbol(s), {v_paths} path(s)) but 0 live callers"
            elif pr_cnt > 0:
                state = "merged_unverified"
                summary = f"{pr_cnt} merged PR(s) linked; add symbol/code_ref for caller proof"
            elif row.get("engine") == "Working Live":
                state = "missing_proof"
                summary = "Marked Working Live without CodeGraph symbol/path proof"
            else:
                state = "unverified"
                summary = "Not yet verified in CodeGraph"
            row["live_check"] = {
                "checked_at": now,
                "state": state,
                "verified_symbols": v_syms,
                "verified_paths": v_paths,
                "total_callers": callers,
                "merged_pr_count": pr_cnt,
                "summary": summary,
            }
            stats[state] = stats.get(state, 0) + 1
    finally:
        if eng_db is not None:
            eng_db.close()
        if rad_db is not None:
            rad_db.close()
    return stats, {"engine_sha": eng_sha, "radicle_sha": rad_sha}


def _auto_promote_rows(rows):
    promoted_live = []
    promoted_partial = []
    for row in rows:
        prs = row.get("merged_prs") or []
        if not prs:
            continue
        lc = row.get("live_check") or {}
        cur = row.get("engine") or "Missing"
        top_pr = prs[0]
        pr_tag = f"#{top_pr['number']}"
        has_id_match = any(p.get("matched_by") == "id" for p in prs)
        if cur == "Missing":
            if lc.get("state") == "verified_live":
                row["engine"] = "Working Live"
                promoted_live.append(f"{row.get('id')} ({pr_tag})")
            else:
                row["engine"] = "Partial"
                promoted_partial.append(f"{row.get('id')} ({pr_tag})")
            ev = str(row.get("evidence") or "").strip()
            if pr_tag not in ev:
                note = f"Merged PR {pr_tag}: {top_pr.get('title', '')[:90]}."
                row["evidence"] = (f"{ev} {note}".strip() if ev else note)[:1500]
        elif cur == "Partial" and has_id_match and lc.get("state") == "verified_live" and int(lc.get("total_callers") or 0) >= 2:
            row["engine"] = "Working Live"
            promoted_live.append(f"{row.get('id')} ({pr_tag})")
            ev = str(row.get("evidence") or "").strip()
            if pr_tag not in ev:
                note = f"Merged PR {pr_tag}: {top_pr.get('title', '')[:90]}."
                row["evidence"] = (f"{ev} {note}".strip() if ev else note)[:1500]
    return promoted_live, promoted_partial


def sync_and_verify(max_prs=150, auto_promote=True, actor="auto-sync"):
    """Sync merged PRs from configured repos and verify all parity rows against live CodeGraphs."""
    data_snap = get_state()
    meta_snap = data_snap.get("meta") or {}
    eng_repo = str(meta_snap.get("engine_repo") or "").strip()
    rad_repo = str(meta_snap.get("radicle_repo") or "").strip()
    eng_prs = _fetch_merged_prs(eng_repo, max_prs=max_prs) if eng_repo else []
    rad_prs = _fetch_merged_prs(rad_repo, max_prs=min(max_prs, 100)) if rad_repo and rad_repo.lower() != eng_repo.lower() else []

    with core.file_lock(store_path()):
        data = _load_unlocked()
        all_rows = [r for d in data.get("parity_domains", []) for r in d.get("rows", [])]
        rows_with_kw = [(r, *_row_keywords(r)) for r in all_rows]
        links_added = 0
        matched_row_ids = set()
        for pr_item in eng_prs + rad_prs:
            for row, mby in _match_pr_to_rows(pr_item, rows_with_kw):
                if _attach_merged_pr(row, pr_item, mby):
                    links_added += 1
                matched_row_ids.add(row.get("id"))
        if eng_prs:
            data["meta"]["engine_pr"] = f"#{eng_prs[0]['number']}"
            if eng_prs[0].get("sha"):
                data["meta"]["engine_ref"] = eng_prs[0]["sha"][:12]
        if rad_prs:
            data["meta"]["radicle_pr"] = f"#{rad_prs[0]['number']}"
            if rad_prs[0].get("sha"):
                data["meta"]["radicle_ref"] = rad_prs[0]["sha"][:12]
        verify_stats, graph_shas = _verify_rows_against_graphs(data)
        if graph_shas.get("engine_sha") and not eng_prs:
            data["meta"]["engine_ref"] = str(graph_shas["engine_sha"])[:12]
        if graph_shas.get("radicle_sha") and not rad_prs:
            data["meta"]["radicle_ref"] = str(graph_shas["radicle_sha"])[:12]
        promoted_live, promoted_partial = _auto_promote_rows(all_rows) if auto_promote else ([], [])
        data["meta"]["last_sync_at"] = _now_iso()
        detail = f"synced {len(eng_prs) + len(rad_prs)} merged PR(s), +{links_added} link(s), promoted {len(promoted_live)} live / {len(promoted_partial)} partial"
        _record(data, actor, "sync_live", "all", detail)
        _save_unlocked(data)
        return {
            "ok": True,
            "fetched_prs": {"engine": len(eng_prs), "radicle": len(rad_prs)},
            "links_added": links_added,
            "matched_rows": len(matched_row_ids),
            "promoted_live": promoted_live,
            "promoted_partial": promoted_partial,
            "live_check_counts": verify_stats,
            "summary": summary_stats(data),
            "meta": data.get("meta"),
        }


def on_pr_merged(repo, pr_obj, actor="github-webhook"):
    """Update affected parity rows in real time when a tracked repository merges a pull request."""
    if not repo or not isinstance(pr_obj, dict) or not pr_obj.get("merged"):
        return None
    entry = _normalize_pr_entry(repo, pr_obj)
    if not entry:
        return None
    with core.file_lock(store_path()):
        data = _load_unlocked()
        meta = data.get("meta") or {}
        eng_repo = str(meta.get("engine_repo") or "").lower()
        rad_repo = str(meta.get("radicle_repo") or "").lower()
        repo_low = str(repo).lower()
        if repo_low not in (eng_repo, rad_repo):
            return None
        if repo_low == eng_repo:
            meta["engine_pr"] = f"#{entry['number']}"
            if entry.get("sha"):
                meta["engine_ref"] = entry["sha"][:12]
        if repo_low == rad_repo:
            meta["radicle_pr"] = f"#{entry['number']}"
            if entry.get("sha"):
                meta["radicle_ref"] = entry["sha"][:12]
        all_rows = [r for d in data.get("parity_domains", []) for r in d.get("rows", [])]
        rows_with_kw = [(r, *_row_keywords(r)) for r in all_rows]
        matched = _match_pr_to_rows(entry, rows_with_kw)
        touched_rows = []
        for row, mby in matched:
            _attach_merged_pr(row, entry, mby)
            touched_rows.append(row)
        if touched_rows:
            _verify_rows_against_graphs(data, target_rows=touched_rows)
            promoted_live, promoted_partial = _auto_promote_rows(touched_rows)
        else:
            promoted_live, promoted_partial = [], []
        meta["last_sync_at"] = _now_iso()
        _record(data, actor, "pr_merged_sync", f"#{entry['number']}", f"{entry['title'][:100]} ({len(touched_rows)} row(s) matched)")
        _save_unlocked(data)
        return {"matched_rows": [r.get("id") for r in touched_rows], "promoted_live": promoted_live, "promoted_partial": promoted_partial}


def on_pr_merged_async(repo, pr_obj):
    """Run on_pr_merged in a background thread so webhook delivery never blocks."""
    def _run():
        try:
            on_pr_merged(repo, pr_obj)
        except Exception as exc:
            errorlog.report("automation", f"Runtime status merge sync failed for {repo}", exc)
    threading.Thread(target=_run, daemon=True, name="runtime-status-merge-sync").start()


def apply_action(body, actor="owner", is_owner=True):
    """Apply a structured mutation to runtime-status.json and return the updated state."""
    if not isinstance(body, dict):
        raise ValueError("request body must be a JSON object")
    action = str(body.get("action") or "").strip()
    if not action:
        raise ValueError("missing action")

    with core.file_lock(store_path()):
        data = _load_unlocked()

        if action == "update_meta":
            meta = data["meta"]
            for key in ("title", "engine_repo", "engine_ref", "engine_pr", "radicle_repo", "radicle_ref", "radicle_pr", "radicle_abi"):
                if key in body and body[key] is not None:
                    meta[key] = str(body[key]).strip()[:160]
            _record(data, actor, "update_meta", "meta", f"Engine {meta.get('engine_pr', '')} / Radicle {meta.get('radicle_pr', '')}")

        elif action == "upsert_subsystem":
            sid = _slug(body.get("id") or body.get("shortTitle") or body.get("title"), "subsystem")
            existing = next((p for p in data["pages"] if p.get("id") == sid), None)
            if existing is None:
                title = str(body.get("title") or "").strip()[:160]
                if not title:
                    raise ValueError("title is required when creating a subsystem")
                status = str(body.get("status") or "partial").strip().lower()
                if status not in VALID_STATUSES:
                    raise ValueError(f"invalid status '{status}'")
                group = str(body.get("group") or "Core & Platform").strip()[:80]
                if group not in data["groups"]:
                    data["groups"].append(group)
                entry = {
                    "id": sid,
                    "group": group,
                    "title": title,
                    "shortTitle": str(body.get("shortTitle") or title).strip()[:80],
                    "status": status,
                    "statusLabel": str(body.get("statusLabel") or STATUS_LABELS.get(status, status)).strip()[:60],
                    "fileCount": str(body.get("fileCount") or "").strip()[:160],
                    "paths": _clean_str_list(body.get("paths"), 30, 220),
                    "summary": str(body.get("summary") or "").strip()[:1200],
                    "live": _clean_str_list(body.get("live"), 40, 1200),
                    "partial": _clean_str_list(body.get("partial"), 40, 1200),
                    "gaps": _clean_str_list(body.get("gaps"), 40, 1200),
                    "symbols": _clean_str_list(body.get("symbols"), 60, 120),
                    "code_refs": _clean_code_refs(body.get("code_refs"), data["meta"].get("engine_repo")),
                }
                if isinstance(body.get("table"), dict):
                    entry["table"] = body["table"]
                if isinstance(body.get("steps"), list):
                    entry["steps"] = _clean_steps(body["steps"])
                data["pages"].append(entry)
                _record(data, actor, "create_subsystem", sid, title)
            else:
                if "group" in body and body["group"] is not None:
                    grp = str(body["group"]).strip()[:80]
                    if grp:
                        existing["group"] = grp
                        if grp not in data["groups"]:
                            data["groups"].append(grp)
                for k, lim in (("title", 160), ("shortTitle", 80), ("statusLabel", 60), ("fileCount", 160), ("summary", 1200)):
                    if k in body and body[k] is not None:
                        existing[k] = str(body[k]).strip()[:lim]
                if "status" in body and body["status"] is not None:
                    st = str(body["status"]).strip().lower()
                    if st not in VALID_STATUSES:
                        raise ValueError(f"invalid status '{st}'")
                    existing["status"] = st
                    if "statusLabel" not in body:
                        existing["statusLabel"] = STATUS_LABELS.get(st, st)
                for k, lim, mlen in (("paths", 30, 220), ("live", 40, 1200), ("partial", 40, 1200), ("gaps", 40, 1200), ("symbols", 60, 120)):
                    if k in body and isinstance(body[k], list):
                        existing[k] = _clean_str_list(body[k], lim, mlen)
                if "code_refs" in body and isinstance(body["code_refs"], list):
                    existing["code_refs"] = _clean_code_refs(body["code_refs"], data["meta"].get("engine_repo"))
                if "table" in body:
                    if body["table"] is None:
                        existing.pop("table", None)
                    elif isinstance(body["table"], dict):
                        existing["table"] = body["table"]
                if "steps" in body:
                    if body["steps"] is None:
                        existing.pop("steps", None)
                    elif isinstance(body["steps"], list):
                        existing["steps"] = _clean_steps(body["steps"])
                if "labels" in body and isinstance(body["labels"], dict):
                    lbls = existing.setdefault("labels", {})
                    for lk in ("live", "partial", "gaps", "proof"):
                        if lk in body["labels"] and body["labels"][lk] is not None:
                            lbls[lk] = str(body["labels"][lk]).strip()[:80]
                _record(data, actor, "update_subsystem", sid, existing.get("title", sid))

        elif action == "delete_subsystem":
            if not is_owner:
                raise PermissionError("only the owner can delete subsystems")
            sid = str(body.get("id") or "").strip()
            if sid in ("", "overview", "parity"):
                raise ValueError("cannot delete overview or parity pages")
            before = len(data["pages"])
            data["pages"] = [p for p in data["pages"] if p.get("id") != sid]
            if len(data["pages"]) == before:
                raise ValueError(f"subsystem '{sid}' not found")
            data["active_work"].pop(sid, None)
            _record(data, actor, "delete_subsystem", sid, "deleted subsystem")

        elif action == "set_active_work":
            sid = str(body.get("id") or "").strip()
            if not any(p.get("id") == sid for p in data["pages"]):
                raise ValueError(f"subsystem '{sid}' not found")
            items = body.get("items")
            if not isinstance(items, list):
                raise ValueError("items must be a list of {who, cls, what}")
            cleaned = []
            for it in items[:12]:
                if not isinstance(it, dict):
                    continue
                who = str(it.get("who") or "").strip()[:40]
                what = str(it.get("what") or "").strip()[:400]
                if who and what:
                    cleaned.append({"who": who, "what": what})
            if cleaned:
                data["active_work"][sid] = cleaned
            else:
                data["active_work"].pop(sid, None)
            _record(data, actor, "set_active_work", sid, f"{len(cleaned)} active worker(s)")

        elif action == "upsert_parity_row":
            dom_id = str(body.get("domain_id") or "").strip()
            dom = next((d for d in data["parity_domains"] if d.get("id") == dom_id), None)
            if dom is None:
                raise ValueError(f"parity domain '{dom_id}' not found")
            row_id = str(body.get("row_id") or "").strip()
            existing = next((r for r in dom["rows"] if r.get("id") == row_id), None) if row_id else None
            if existing is None:
                feature = str(body.get("feature") or "").strip()[:160]
                if not feature:
                    raise ValueError("feature name is required")
                prio = str(body.get("prio") or "P1").strip().upper()
                if prio not in VALID_PRIOS:
                    raise ValueError(f"prio must be one of {VALID_PRIOS}")
                radicle = str(body.get("radicle") or "Missing").strip()
                if radicle not in VALID_RADICLE:
                    raise ValueError(f"radicle must be one of {VALID_RADICLE}")
                engine = str(body.get("engine") or "Missing").strip()
                if engine not in VALID_ENGINE:
                    raise ValueError(f"engine must be one of {VALID_ENGINE}")
                new_id = row_id or f"{dom_id}-{len(dom['rows']) + 1}-{int(time.time()) % 10000}"
                row = {
                    "id": new_id,
                    "feature": feature,
                    "prio": prio,
                    "radicle": radicle,
                    "engine": engine,
                    "evidence": str(body.get("evidence") or "").strip()[:1500],
                    "code_refs": _clean_code_refs(body.get("code_refs"), data["meta"].get("engine_repo")),
                }
                dom["rows"].append(row)
                _record(data, actor, "create_parity_row", new_id, f"{feature} ({engine})")
            else:
                if "feature" in body and body["feature"] is not None:
                    existing["feature"] = str(body["feature"]).strip()[:160]
                if "prio" in body and body["prio"] is not None:
                    prio = str(body["prio"]).strip().upper()
                    if prio not in VALID_PRIOS:
                        raise ValueError(f"prio must be one of {VALID_PRIOS}")
                    existing["prio"] = prio
                if "radicle" in body and body["radicle"] is not None:
                    rad = str(body["radicle"]).strip()
                    if rad not in VALID_RADICLE:
                        raise ValueError(f"radicle must be one of {VALID_RADICLE}")
                    existing["radicle"] = rad
                if "engine" in body and body["engine"] is not None:
                    eng = str(body["engine"]).strip()
                    if eng not in VALID_ENGINE:
                        raise ValueError(f"engine must be one of {VALID_ENGINE}")
                    existing["engine"] = eng
                if "evidence" in body and body["evidence"] is not None:
                    existing["evidence"] = str(body["evidence"]).strip()[:1500]
                if "code_refs" in body and isinstance(body["code_refs"], list):
                    existing["code_refs"] = _clean_code_refs(body["code_refs"], data["meta"].get("engine_repo"))
                _record(data, actor, "update_parity_row", row_id, f"{existing.get('feature')} -> {existing.get('engine')}")

        elif action == "delete_parity_row":
            if not is_owner:
                raise PermissionError("only the owner can delete parity features")
            dom_id = str(body.get("domain_id") or "").strip()
            row_id = str(body.get("row_id") or "").strip()
            dom = next((d for d in data["parity_domains"] if d.get("id") == dom_id), None)
            if dom is None:
                raise ValueError(f"parity domain '{dom_id}' not found")
            before = len(dom["rows"])
            dom["rows"] = [r for r in dom["rows"] if r.get("id") != row_id]
            if len(dom["rows"]) == before:
                raise ValueError(f"parity row '{row_id}' not found")
            _record(data, actor, "delete_parity_row", row_id, f"deleted from {dom_id}")

        elif action == "add_parity_domain":
            name = str(body.get("name") or "").strip()[:120]
            if not name:
                raise ValueError("domain name is required")
            did = _slug(body.get("id") or name, "domain")
            if any(d.get("id") == did for d in data["parity_domains"]):
                raise ValueError(f"domain '{did}' already exists")
            data["parity_domains"].append({"id": did, "name": name, "rows": []})
            _record(data, actor, "add_parity_domain", did, name)

        elif action == "rename_parity_domain":
            dom_id = str(body.get("domain_id") or body.get("id") or "").strip()
            name = str(body.get("name") or "").strip()[:120]
            if not name:
                raise ValueError("new domain name is required")
            dom = next((d for d in data["parity_domains"] if d.get("id") == dom_id), None)
            if dom is None:
                raise ValueError(f"parity domain '{dom_id}' not found")
            dom["name"] = name
            _record(data, actor, "rename_parity_domain", dom_id, name)

        elif action == "delete_parity_domain":
            if not is_owner:
                raise PermissionError("only the owner can delete parity domains")
            dom_id = str(body.get("domain_id") or body.get("id") or "").strip()
            before = len(data["parity_domains"])
            data["parity_domains"] = [d for d in data["parity_domains"] if d.get("id") != dom_id]
            if len(data["parity_domains"]) == before:
                raise ValueError(f"parity domain '{dom_id}' not found")
            _record(data, actor, "delete_parity_domain", dom_id, "deleted domain")

        elif action == "manage_group":
            op = str(body.get("op") or "").strip().lower()
            name = str(body.get("name") or "").strip()[:80]
            new_name = str(body.get("new_name") or "").strip()[:80]
            if op == "add":
                if not name:
                    raise ValueError("group name is required")
                if name not in data["groups"]:
                    data["groups"].append(name)
                _record(data, actor, "add_group", name, "added sidebar group")
            elif op == "rename":
                if not name or not new_name or name not in data["groups"]:
                    raise ValueError("valid existing group name and new_name are required")
                if name == "Summary":
                    raise ValueError("cannot rename Summary group")
                data["groups"] = [new_name if g == name else g for g in data["groups"]]
                for p in data["pages"]:
                    if p.get("group") == name:
                        p["group"] = new_name
                _record(data, actor, "rename_group", name, f"-> {new_name}")
            elif op == "delete":
                if not is_owner:
                    raise PermissionError("only the owner can delete groups")
                if name == "Summary" or name not in data["groups"]:
                    raise ValueError("cannot delete that group")
                data["groups"] = [g for g in data["groups"] if g != name]
                fallback = next((g for g in data["groups"] if g != "Summary"), "Summary")
                for p in data["pages"]:
                    if p.get("group") == name:
                        p["group"] = fallback
                _record(data, actor, "delete_group", name, f"moved items to {fallback}")
            else:
                raise ValueError("op must be add, rename, or delete")

        elif action == "add_code_ref":
            target_type = str(body.get("target_type") or "subsystem").strip()
            target_id = str(body.get("target_id") or "").strip()
            ref = _clean_code_ref(body.get("ref") or body, data["meta"].get("engine_repo"))
            if not ref:
                raise ValueError("path or symbol is required for a code_ref")
            if target_type == "subsystem":
                target = next((p for p in data["pages"] if p.get("id") == target_id), None)
            elif target_type == "parity":
                target = next((r for d in data["parity_domains"] for r in d["rows"] if r.get("id") == target_id), None)
            else:
                raise ValueError("target_type must be 'subsystem' or 'parity'")
            if not target:
                raise ValueError(f"{target_type} '{target_id}' not found")
            target.setdefault("code_refs", []).append(ref)
            _record(data, actor, "add_code_ref", target_id, f"{ref.get('path') or ref.get('symbol')}")

        elif action == "remove_code_ref":
            target_type = str(body.get("target_type") or "subsystem").strip()
            target_id = str(body.get("target_id") or "").strip()
            index = body.get("index")
            if target_type == "subsystem":
                target = next((p for p in data["pages"] if p.get("id") == target_id), None)
            elif target_type == "parity":
                target = next((r for d in data["parity_domains"] for r in d["rows"] if r.get("id") == target_id), None)
            else:
                raise ValueError("target_type must be 'subsystem' or 'parity'")
            if not target:
                raise ValueError(f"{target_type} '{target_id}' not found")
            refs = target.setdefault("code_refs", [])
            if not isinstance(index, int) or not 0 <= index < len(refs):
                raise ValueError("invalid code_ref index")
            removed = refs.pop(index)
            _record(data, actor, "remove_code_ref", target_id, f"removed {removed.get('path') or removed.get('symbol')}")

        elif action == "reset_seed":
            if not is_owner:
                raise PermissionError("only the owner can reset to seed")
            data = _normalize(_load_seed())
            _record(data, actor, "reset_seed", "all", "reset runtime audit to seed")

        else:
            raise ValueError(f"unknown action '{action}'")

        _save_unlocked(data)
        return data


def render_html(can_edit=True):
    import runtime_status_ui
    return runtime_status_ui.render_html(can_edit=can_edit)
