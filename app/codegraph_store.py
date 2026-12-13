import collections
import contextlib
import hashlib
import json
import os
import posixpath
import re
import shutil
import sqlite3
import tempfile
import threading
import time
import urllib.parse
import xml.etree.ElementTree as ET
from pathlib import Path

from goals import clean_path

PR = None
LOCK = threading.Lock()
CACHE_LOCK = threading.Lock()
READ = threading.BoundedSemaphore(4)
OVERVIEW_CACHE = collections.OrderedDict()
OVERVIEW_CACHE_MAX = 64
FILE_GRAPH_CACHE = collections.OrderedDict()
FILE_GRAPH_CACHE_MAX = 4
ORIGIN_CACHE = collections.OrderedDict()
OUTSIDE_ROLLUP_THRESHOLD = 40
MAX_BYTES = 1_000_000_000
TOTAL_BYTES = 6_000_000_000
STAGING = re.compile(r"graph-staging-[a-z0-9_]{8}\.db(?:-journal|-wal|-shm)?\Z")
SAVED_BYTES = 8_000_000_000
ID = re.compile(r"[0-9a-f]{32}\Z")


def filename(pr, repo):
    return pr.DATA / "codegraphs" / (hashlib.sha256(repo.lower().encode()).hexdigest() + ".db")


def saved_folder(pr):
    return pr.DATA / "savedgraphs"


def saved_file(pr, graph):
    return saved_folder(pr) / (graph + ".db")


def seed_folder(pr):
    return pr.DATA / "graph-seeds"


def seed_file(pr, repo):
    return seed_folder(pr) / (hashlib.sha256(repo.lower().encode()).hexdigest() + ".db")


def open_graph(file):
    return sqlite3.connect(file.resolve().as_uri() + "?mode=ro&immutable=1", uri=True, timeout=2)


def cleanup_staging(folder, now):
    for item in folder.iterdir():
        try:
            if STAGING.fullmatch(item.name) and not item.is_symlink() and item.is_file() and item.stat().st_mtime < now - 3600:
                item.unlink()
        except OSError:
            pass


def publish(pr, repo, number, sha, started, work):
    source = Path(work) / ".codegraph" / "codegraph.db"
    if not source.is_file() or not LOCK.acquire(timeout=10):
        return False
    temp = None
    try:
        target = filename(pr, repo)
        target.parent.mkdir(parents=True, exist_ok=True)
        cleanup_staging(target.parent, time.time())
        if target.exists():
            with contextlib.closing(open_graph(target)) as old:
                row = old.execute("SELECT started FROM pr_graph_origin LIMIT 1").fetchone()
                if row and row[0] > started:
                    return False
        temp = staged(pr, source, target.parent, TOTAL_BYTES, "pr_graph_origin", "repo TEXT, number INTEGER, sha TEXT, started REAL", (repo, number, sha, started), work=work)
        os.replace(temp, target)
        temp = None
        return True
    except (OSError, sqlite3.Error, RuntimeError):
        return False
    finally:
        if temp:
            try: os.unlink(temp)
            except OSError: pass
        LOCK.release()


def scan_csproj_boundaries(work):
    """Parse all *.csproj files under `work` to build transitive <ProjectReference> reachability."""
    if not work:
        return {}
    root = Path(work)
    if not root.is_dir():
        return {}
    skip_dirs = {".git", "bin", "obj", "node_modules", ".codegraph"}
    csproj_files = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in skip_dirs]
        for fn in filenames:
            if fn.lower().endswith(".csproj"):
                csproj_files.append(Path(dirpath) / fn)
    if len(csproj_files) < 2:
        return {}
    proj_by_file = {}
    proj_dirs = {}
    for p in csproj_files:
        try:
            rel_file = p.relative_to(root).as_posix()
        except ValueError:
            continue
        pdir = posixpath.dirname(rel_file)
        key = rel_file.lower()
        proj_by_file[key] = pdir
        proj_dirs[pdir] = set()
    for p in csproj_files:
        try:
            rel_file = p.relative_to(root).as_posix()
        except ValueError:
            continue
        src_dir = posixpath.dirname(rel_file)
        try:
            tree = ET.parse(p)
        except (ET.ParseError, OSError):
            continue
        for elem in tree.iter():
            tag = elem.tag.rsplit("}", 1)[-1]
            if tag != "ProjectReference":
                continue
            inc = (elem.attrib.get("Include") or "").strip().replace("\\", "/")
            if not inc:
                continue
            target_rel = clean_path(posixpath.normpath(posixpath.join(src_dir, inc)))
            tgt_dir = proj_by_file.get(target_rel.lower())
            if tgt_dir is None:
                tgt_dir = posixpath.dirname(target_rel)
                if tgt_dir not in proj_dirs:
                    continue
            proj_dirs[src_dir].add(tgt_dir)
    # Transitive closure: allowed[a] = {a} U all projects reachable from a
    allowed = {}
    for start in proj_dirs:
        seen = {start}
        stack = [start]
        while stack:
            cur = stack.pop()
            for nxt in proj_dirs.get(cur, ()):
                if nxt not in seen:
                    seen.add(nxt)
                    stack.append(nxt)
        allowed[start] = sorted(seen)
    return {"projects": sorted(proj_dirs.keys(), key=lambda s: (-len(s), s)), "allowed": allowed}


def _project_for_file(fp, projects):
    norm = clean_path(fp)
    for pdir in projects:
        if not pdir:
            return ""
        if norm == pdir or norm.startswith(pdir + "/"):
            return pdir
    return None


def edge_allowed_by_projects(sf, tf, project_rules):
    if not project_rules or not project_rules.get("projects"):
        return True
    projects = project_rules["projects"]
    allowed = project_rules.get("allowed") or {}
    pa = _project_for_file(sf, projects)
    pb = _project_for_file(tf, projects)
    if pa is None or pb is None or pa == pb:
        return True
    return pb in (allowed.get(pa) or ())


def staged(pr, source, folder, cap, table, columns, row, work=None):
    """Copies the index at `source` to a new staging file in `folder`, records its origin there and returns its path."""
    if source.stat().st_size > MAX_BYTES or shutil.disk_usage(folder).free < source.stat().st_size + pr.CHECKOUT_MIN_FREE:
        raise RuntimeError("Graph storage limit exceeded")
    fd, temp = tempfile.mkstemp(prefix="graph-staging-", suffix=".db", dir=folder)
    os.close(fd)
    end = time.monotonic() + 120
    last_tree = 0.0
    def guard(_status, _remaining, _total):
        nonlocal last_tree
        now = time.monotonic()
        if (now > end or os.path.getsize(temp) > MAX_BYTES
                or shutil.disk_usage(folder).free < pr.CHECKOUT_MIN_FREE):
            raise RuntimeError("Graph storage limit exceeded")
        if now - last_tree >= 2.0 or _remaining == 0:
            last_tree = now
            if pr.tree_bytes(folder) > cap:
                raise RuntimeError("Graph storage limit exceeded")
    try:
        project_rules = scan_csproj_boundaries(work) if work else {}
        with contextlib.closing(sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True, timeout=2)) as src, \
                contextlib.closing(sqlite3.connect(temp)) as dst:
            src.backup(dst, pages=2048, progress=guard)
            dst.execute("PRAGMA journal_mode=DELETE")
            dst.execute(f"DROP TABLE IF EXISTS {table}")
            dst.execute(f"CREATE TABLE {table} ({columns})")
            dst.execute(f"INSERT INTO {table} VALUES ({','.join('?' * len(row))})", row)
            if project_rules:
                dst.execute("DROP TABLE IF EXISTS pr_project_boundaries")
                dst.execute("CREATE TABLE pr_project_boundaries (rules TEXT)")
                dst.execute("INSERT INTO pr_project_boundaries VALUES (?)", (json.dumps(project_rules, separators=(",", ":")),))
            summary = build_file_summary(dst, project_rules=project_rules)
            dst.execute("DROP TABLE IF EXISTS pr_graph_summary")
            dst.execute("CREATE TABLE pr_graph_summary (summary TEXT)")
            dst.execute("INSERT INTO pr_graph_summary VALUES (?)", (json.dumps(summary, separators=(",", ":")),))
            dst.commit()
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(temp)
        raise
    return temp


def indexed(work):
    """The files CodeGraph read into the index of `work`."""
    source = Path(work) / ".codegraph" / "codegraph.db"
    if not source.is_file():
        raise RuntimeError("CodeGraph made no index.")
    with contextlib.closing(sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
        return [path for (path,) in db.execute("SELECT path FROM files ORDER BY path")]


def _prune_old_repo_graphs(folder, meta, keep_per_repo=2):
    """When saving a new full-repository graph, keep at most `keep_per_repo` older snapshots for the same repo so storage never fills up."""
    if not isinstance(meta, dict) or meta.get("source") != "repository" or not meta.get("name"):
        return
    want = str(meta["name"]).strip().lower()
    matches = []
    for f in folder.glob("*.db"):
        if STAGING.fullmatch(f.name):
            continue
        try:
            with contextlib.closing(open_graph(f)) as db:
                row = db.execute("SELECT meta FROM saved_graph_origin LIMIT 1").fetchone()
                if not row:
                    continue
                m = json.loads(row[0])
                if m.get("source") == "repository" and str(m.get("name") or "").strip().lower() == want:
                    matches.append((f.stat().st_mtime, f))
        except Exception:
            continue
    matches.sort(key=lambda x: x[0], reverse=True)
    for _, old_file in matches[keep_per_repo:]:
        with contextlib.suppress(OSError):
            old_file.unlink()


def save(pr, graph, work, meta):
    folder = saved_folder(pr)
    folder.mkdir(parents=True, exist_ok=True)
    cleanup_staging(folder, time.time())
    _prune_old_repo_graphs(folder, meta, keep_per_repo=1)
    temp = staged(pr, Path(work) / ".codegraph" / "codegraph.db", folder, SAVED_BYTES, "saved_graph_origin", "meta TEXT", (json.dumps(meta),), work=work)
    os.replace(temp, saved_file(pr, graph))


SUMMARY_VERSION = 4
COMMON_NOISY_CALLS = frozenset({
    "load", "update", "build", "init", "initialize", "start", "stop", "run",
    "reset", "clear", "dispose", "close", "open", "get", "set", "add", "remove",
    "delete", "find", "create", "save", "read", "write", "parse", "format",
    "render", "draw", "tick", "step", "apply", "validate", "check", "test",
    "clone", "copy", "equals", "tostring", "gethashcode", "compareto",
    "contains", "count", "size", "length", "empty", "isvalid", "tryget",
    "onready", "_ready", "_process", "_physics_process", "_exit_tree", "main",
})


def _load_project_rules(db):
    try:
        row = db.execute("SELECT rules FROM pr_project_boundaries LIMIT 1").fetchone()
        if row and row[0]:
            data = json.loads(row[0])
            if isinstance(data, dict) and data.get("projects"):
                return data
    except (sqlite3.Error, ValueError, TypeError):
        pass
    return {}


def _load_compiler_edges(db):
    try:
        rows = db.execute("SELECT source_file, target_file, kind, count FROM pr_compiler_edges").fetchall()
        return [(str(sf), str(tf), str(k or "compiler_ref"), int(c or 1)) for sf, tf, k, c in rows if sf and tf and sf != tf]
    except sqlite3.Error:
        return []


def save_compiler_edges(pr, repo, sha, edges, graph_id=None):
    """Attach Roslyn/compiler-verified file-to-file edges to the repo's saved CodeGraph DB(s)."""
    cleaned = []
    for item in (edges or ()):
        if isinstance(item, dict):
            sf = clean_path(item.get("from") or item.get("source"))
            tf = clean_path(item.get("to") or item.get("target"))
            kind = str(item.get("kind") or "compiler_ref").strip() or "compiler_ref"
            cnt = max(1, int(item.get("count") or 1))
        elif isinstance(item, (list, tuple)) and len(item) >= 2:
            sf = clean_path(item[0])
            tf = clean_path(item[1])
            cnt = max(1, int(item[2])) if len(item) >= 3 else 1
            kind = str(item[3]) if len(item) >= 4 else "compiler_ref"
        else:
            continue
        if sf and tf and sf != tf:
            cleaned.append((sf, tf, kind, cnt))
        if len(cleaned) >= 200_000:
            break
    if not cleaned:
        raise ValueError("edges must contain at least one valid [from, to] pair")

    targets = []
    if graph_id:
        if not isinstance(graph_id, str) or not ID.fullmatch(graph_id):
            raise ValueError("invalid graph id")
        f = saved_file(pr, graph_id)
        if not f.is_file():
            raise ValueError("graph not found")
        targets.append(f)
    else:
        if repo:
            rf = filename(pr, repo)
            if rf.is_file():
                targets.append(rf)
            sf_dir = saved_folder(pr)
            if sf_dir.is_dir():
                for p in sorted(sf_dir.glob("*.db"), key=lambda x: x.stat().st_mtime, reverse=True):
                    try:
                        with contextlib.closing(open_graph(p)) as db:
                            row = db.execute("SELECT meta FROM saved_graph_origin LIMIT 1").fetchone()
                            meta = json.loads(row[0]) if row and row[0] else {}
                        if str(meta.get("name") or "").lower() == str(repo).lower():
                            targets.append(p)
                            break
                    except (OSError, sqlite3.Error, ValueError):
                        continue
    if not targets:
        raise ValueError(f"no saved CodeGraph found for repo '{repo}'")

    now = time.time()
    updated = []
    with LOCK:
        for db_path in targets:
            with contextlib.closing(sqlite3.connect(str(db_path), timeout=5)) as db:
                db.execute("DROP TABLE IF EXISTS pr_compiler_edges")
                db.execute("CREATE TABLE pr_compiler_edges (source_file TEXT, target_file TEXT, kind TEXT, count INTEGER)")
                db.executemany("INSERT INTO pr_compiler_edges VALUES (?, ?, ?, ?)", cleaned)
                db.execute("DROP TABLE IF EXISTS pr_compiler_origin")
                db.execute("CREATE TABLE pr_compiler_origin (repo TEXT, sha TEXT, updated_at REAL, edge_count INTEGER)")
                db.execute("INSERT INTO pr_compiler_origin VALUES (?, ?, ?, ?)", (str(repo or ""), str(sha or ""), now, len(cleaned)))
                summary = build_file_summary(db)
                db.execute("DROP TABLE IF EXISTS pr_graph_summary")
                db.execute("CREATE TABLE pr_graph_summary (summary TEXT)")
                db.execute("INSERT INTO pr_graph_summary VALUES (?)", (json.dumps(summary, separators=(",", ":")),))
                db.commit()
            updated.append(db_path.name)
    with CACHE_LOCK:
        OVERVIEW_CACHE.clear()
        FILE_GRAPH_CACHE.clear()
    return {"ok": True, "updated_dbs": updated, "edges": len(cleaned), "repo": str(repo or ""), "sha": str(sha or "")}


def build_file_summary(db, project_rules=None):
    if project_rules is None:
        project_rules = _load_project_rules(db)
    compiler_edges = _load_compiler_edges(db)
    compiler_verified = bool(compiler_edges)

    node_file = {}
    node_name = {}
    node_kind = {}
    node_qname = {}
    name_files = {}
    file_symbols = {}
    cols = {r[1].lower() for r in db.execute("PRAGMA table_info(nodes)").fetchall()}
    has_name = "name" in cols
    has_kind = "kind" in cols
    has_qname = "qualified_name" in cols
    select_cols = ["id", "file_path"]
    if has_name:
        select_cols.append("name")
    if has_kind:
        select_cols.append("kind")
    if has_qname:
        select_cols.append("qualified_name")
    for row in db.execute(f"SELECT {', '.join(select_cols)} FROM nodes"):
        idx = 2
        nid, fp = row[0], row[1]
        node_file[nid] = fp
        file_symbols[fp] = file_symbols.get(fp, 0) + 1
        if has_name:
            nm = str(row[idx] or "").strip()
            node_name[nid] = nm
            if nm:
                name_files.setdefault(nm.lower(), set()).add(fp)
            idx += 1
        if has_kind:
            node_kind[nid] = str(row[idx] or "").strip().lower()
            idx += 1
        if has_qname:
            node_qname[nid] = str(row[idx] or "").strip()
            idx += 1

    # Pre-scan containment, inheritance, and direct type-coupling edges so we can
    # filter polymorphic interface/override calls attributed to implementer files.
    parent_of = {}
    container_methods = {}
    direct_bases = {}
    direct_type_pairs = set()
    for sid, tid, kind in db.execute("SELECT source, target, kind FROM edges"):
        if kind == "contains":
            parent_of[tid] = sid
            if node_kind.get(tid) in ("method", "property", "function"):
                pq = node_qname.get(sid) or sid
                cn = node_name.get(tid, "").lower()
                if cn:
                    container_methods.setdefault(pq, set()).add(cn)
        elif kind in ("implements", "extends"):
            sq = node_qname.get(sid) or sid
            tq = node_qname.get(tid) or tid
            direct_bases.setdefault(sq, set()).add(tq)
        if kind in ("references", "instantiates", "extends", "implements"):
            sf = node_file.get(sid)
            tf = node_file.get(tid)
            if sf and tf and sf != tf:
                direct_type_pairs.add((sf, tf))

    # Transitive closure of implements/extends (handles multi-level inheritance & partial shards)
    all_bases = {}
    for sq in direct_bases:
        seen = set()
        stack = list(direct_bases[sq])
        while stack:
            cur = stack.pop()
            if cur not in seen:
                seen.add(cur)
                for nxt in direct_bases.get(cur, ()):
                    if nxt not in seen:
                        stack.append(nxt)
        all_bases[sq] = seen

    files = [p for (p,) in db.execute("SELECT path FROM files")]
    file_internal = {}
    edge_counts = {}
    pruned_by_csproj = 0
    pruned_iface_calls = 0
    pruned_namespace_imports = 0
    for sid, tid, kind in db.execute("SELECT source, target, kind FROM edges"):
        sf = node_file.get(sid)
        tf = node_file.get(tid)
        if not sf or not tf:
            continue
        if sf == tf:
            file_internal[sf] = file_internal.get(sf, 0) + 1
        else:
            # When Roslyn compiler edges are present, replace static C# <-> C# edges with compiler facts
            if compiler_verified and sf.lower().endswith(".cs") and tf.lower().endswith(".cs"):
                continue
            if not edge_allowed_by_projects(sf, tf, project_rules):
                pruned_by_csproj += 1
                continue
            # C# `using Namespace;` edges target an arbitrary file declaring that namespace, not a real file import
            if kind == "imports" and node_kind.get(tid) == "namespace":
                pruned_namespace_imports += 1
                continue
            # Polymorphic dispatch: if caller `sf` has no direct type coupling to `tf` and calls a
            # method whose containing type implements/extends a base declaring that method, drop the
            # false call-back edge to the implementer/subclass.
            if kind == "calls" and (sf, tf) not in direct_type_pairs:
                tparent = parent_of.get(tid)
                tlow = node_name.get(tid, "").lower()
                if tparent and tlow:
                    tpq = node_qname.get(tparent) or tparent
                    bases = all_bases.get(tpq)
                    if bases and any(tlow in container_methods.get(b, ()) for b in bases):
                        pruned_iface_calls += 1
                        continue
            eff_kind = kind
            if kind == "calls":
                tname = node_name.get(tid, "")
                tlow = tname.lower()
                if len(tname) >= 4 and tlow not in COMMON_NOISY_CALLS and len(name_files.get(tlow, ())) <= 2:
                    eff_kind = "calls_unique"
            k = (sf, tf, eff_kind)
            edge_counts[k] = edge_counts.get(k, 0) + 1
    for sf, tf, kind, cnt in compiler_edges:
        k = (sf, tf, kind)
        edge_counts[k] = edge_counts.get(k, 0) + cnt
    return {
        "v": SUMMARY_VERSION,
        "files": files,
        "file_symbols": file_symbols,
        "file_internal": file_internal,
        "file_edges": [(sf, tf, kind, cnt) for (sf, tf, kind), cnt in edge_counts.items()],
        "pruned_by_csproj": pruned_by_csproj,
        "pruned_iface_calls": pruned_iface_calls,
        "pruned_namespace_imports": pruned_namespace_imports,
        "compiler_verified": compiler_verified,
        "compiler_edges_count": len(compiler_edges),
    }


def load_file_summary(db):
    try:
        row = db.execute("SELECT summary FROM pr_graph_summary LIMIT 1").fetchone()
        if row and row[0]:
            data = json.loads(row[0])
            if isinstance(data, dict) and data.get("v") == SUMMARY_VERSION and "files" in data and "file_edges" in data:
                data["file_edges"] = [tuple(e) for e in data["file_edges"]]
                return data
    except (sqlite3.Error, ValueError, TypeError):
        pass
    return build_file_summary(db)


def overview_from_summary(summary, scope):
    groups, links = {}, {}
    prefix = scope.rstrip("/") + "/" if scope else ""
    file_symbols = summary["file_symbols"]
    file_internal = summary["file_internal"]

    def inside(p):
        return not scope or p.startswith(prefix)

    # Check if external files touching this scope exceed OUTSIDE_ROLLUP_THRESHOLD; if so, roll them up by top-level folder.
    rollup_outside = False
    if scope:
        ext_files = set()
        for sf, tf, _kind, _cnt in summary["file_edges"]:
            si, ti = sf.startswith(prefix), tf.startswith(prefix)
            if si and not ti:
                ext_files.add(tf)
            elif ti and not si:
                ext_files.add(sf)
            if len(ext_files) > OUTSIDE_ROLLUP_THRESHOLD:
                rollup_outside = True
                break

    def group(p):
        if scope and not p.startswith(prefix):
            if rollup_outside and "/" in p:
                return "outside:" + p.split("/", 1)[0], True
            return "outside:" + p, False
        tail = p[len(prefix):]
        return ("folder:" + prefix + tail.split("/", 1)[0] if "/" in tail else "file:" + p), False

    def ensure(key, outside_folder=False):
        if key not in groups:
            if len(groups) >= 1000:
                raise RuntimeError("This area is too large to display. Search for a symbol or open a smaller folder.")
            kind, p = key.split(":", 1)
            entry = {"id": key, "path": p, "name": p.rsplit("/", 1)[-1], "kind": kind, "symbols": 0, "internal": 0, "files": 0}
            if outside_folder:
                entry["outsideKind"] = "folder"
            groups[key] = entry
        return groups[key]

    seen_files = set()
    sub_counts = {}
    for fp, sym_cnt in file_symbols.items():
        if not inside(fp):
            continue
        seen_files.add(fp)
        gk, _ = group(fp)
        entry = ensure(gk)
        entry["symbols"] += sym_cnt
        entry["internal"] += file_internal.get(fp, 0)
        entry["files"] += 1
        if gk.startswith("folder:"):
            sub_prefix = entry["path"].rstrip("/") + "/"
            if fp.startswith(sub_prefix):
                child = fp[len(sub_prefix):].split("/", 1)[0]
                sc = sub_counts.setdefault(gk, {})
                sc[child] = sc.get(child, 0) + max(1, sym_cnt)

    for fp in summary["files"]:
        if fp not in seen_files and inside(fp):
            gk, _ = group(fp)
            entry = ensure(gk)
            entry["files"] += 1

    for gk, sc in sub_counts.items():
        top = sorted(sc.items(), key=lambda kv: (-kv[1], kv[0]))[:6]
        groups[gk]["children"] = [{"name": name, "symbols": cnt} for name, cnt in top]

    for sf, tf, kind, cnt in summary["file_edges"]:
        si, ti = inside(sf), inside(tf)
        if not si and not ti:
            continue
        a, af = group(sf)
        b, bf = group(tf)
        ensure(a, af)
        ensure(b, bf)
        if a == b:
            groups[a]["internal"] += cnt
        else:
            key = (a, b, kind)
            if key not in links and len(links) >= 10000:
                raise RuntimeError("This area has too many connections to display. Search for a symbol or open a smaller folder.")
            links[key] = links.get(key, 0) + cnt

    return {"scope": scope, "file": "", "nodes": list(groups.values()),
            "links": [{"source": a, "target": b, "kind": k, "count": n} for (a, b, k), n in links.items()]}


AUDIT_GENERATED = re.compile(r"\.(g|generated|designer)\.cs$|\.pb\.go$|\.inc$|(^|/)generated/", re.I)
AUDIT_TEST_OR_CI = re.compile(r"(^|/)(tests?|__tests__|specs?|probes|bench|benchmarks|\.github)/|(\.|_)tests?\.[^/]+$|Tests?\.cs$", re.I)
AUDIT_ENTRYPOINT = re.compile(r"(^|/)(tools|scripts|apps|tests|probes|bench|benchmarks|\.github)/|(_codegen|_worker|_cli|_tool)\.[^/]+$|(^|/)(main|Program|index|app)\.[^/]+$", re.I)
STRUCTURAL_EDGES = {"imports", "exports", "extends", "implements", "calls_unique", "compiler_ref"}


AUDIT_FILTER_KEYS = ("skip_generated", "skip_tests", "structural_cycles", "outbound_only", "skip_entrypoints")


def _tarjan_scc_iter(nodes, adj):
    """Iterative Tarjan SCC returning strongly connected components of size >= 2."""
    index = {}
    low = {}
    on_stack = set()
    stack = []
    next_idx = 0
    sccs = []
    for start in nodes:
        if start in index:
            continue
        call_stack = [(start, iter(adj.get(start, ())))]
        index[start] = low[start] = next_idx
        next_idx += 1
        stack.append(start)
        on_stack.add(start)
        while call_stack:
            v, it = call_stack[-1]
            try:
                w = next(it)
            except StopIteration:
                call_stack.pop()
                if low[v] == index[v]:
                    comp = []
                    while True:
                        u = stack.pop()
                        on_stack.discard(u)
                        comp.append(u)
                        if u == v:
                            break
                    if len(comp) >= 2:
                        sccs.append(comp)
                if call_stack:
                    parent = call_stack[-1][0]
                    if low[v] < low[parent]:
                        low[parent] = low[v]
                continue
            if w not in index:
                index[w] = low[w] = next_idx
                next_idx += 1
                stack.append(w)
                on_stack.add(w)
                call_stack.append((w, iter(adj.get(w, ()))))
            elif w in on_stack:
                if index[w] < low[v]:
                    low[v] = index[w]
    return sccs


def audit_from_summary(summary, scope="", limit=25, filters=None):
    """Analyze the cached file-level graph summary for structural code-health smells with toggleable noise filters."""
    flt = {k: bool((filters or {}).get(k, True)) for k in AUDIT_FILTER_KEYS}
    skip_gen = flt["skip_generated"]
    skip_tests = flt["skip_tests"]
    struct_only = flt["structural_cycles"]
    outbound_only = flt["outbound_only"]
    skip_entry = flt["skip_entrypoints"]

    prefix = scope.rstrip("/") + "/" if scope else ""
    files = [f for f in summary["files"] if not prefix or f.startswith(prefix)]
    file_set = set(files)
    file_symbols = summary["file_symbols"]
    file_internal = summary["file_internal"]

    # 1. Flat / overcrowded folders (too many direct files in one directory)
    direct_counts = {}
    total_counts = {}
    folder_syms = {}
    for fp in files:
        if skip_gen and AUDIT_GENERATED.search(fp):
            continue
        parent = fp.rsplit("/", 1)[0] if "/" in fp else "(root)"
        direct_counts[parent] = direct_counts.get(parent, 0) + 1
        sym = file_symbols.get(fp, 0)
        parts = fp.split("/")[:-1]
        for i in range(1, len(parts) + 1):
            anc = "/".join(parts[:i])
            total_counts[anc] = total_counts.get(anc, 0) + 1
            folder_syms[anc] = folder_syms.get(anc, 0) + sym
        if not parts:
            total_counts["(root)"] = total_counts.get("(root)", 0) + 1
            folder_syms["(root)"] = folder_syms.get("(root)", 0) + sym

    flat_folders = [
        {"path": d, "direct_files": cnt, "total_files": total_counts.get(d, cnt), "symbols": folder_syms.get(d, 0)}
        for d, cnt in direct_counts.items() if cnt >= 15
    ]
    flat_folders.sort(key=lambda x: (-x["direct_files"], -x["symbols"], x["path"]))

    # Per-file and per-folder edge aggregation
    out_cnt, in_cnt = {}, {}
    out_peer_files, all_peer_files = {}, {}
    out_peer_folders, all_peer_folders = {}, {}
    file_pairs_cycle, folder_pairs_cycle = {}, {}
    has_structural = any(k in STRUCTURAL_EDGES for _sf, _tf, k, _cnt in summary["file_edges"])

    def mod_of(fp):
        rel = fp[len(prefix):] if prefix and fp.startswith(prefix) else fp
        segs = rel.split("/")
        if len(segs) >= 3:
            return (prefix + "/".join(segs[:2])) if prefix else "/".join(segs[:2])
        if len(segs) == 2:
            return (prefix + segs[0]) if prefix else segs[0]
        return prefix.rstrip("/") or "(root)"

    def is_ignorable_cycle_pair(a, b):
        if not skip_tests:
            return False
        al, bl = a.lower(), b.lower()
        if (("include" in al.split("/") and "src" in bl.split("/")) or
                ("include" in bl.split("/") and "src" in al.split("/"))):
            return True
        if any(seg in ("tests", "test") for seg in al.split("/") + bl.split("/")):
            return True
        return False

    for sf, tf, kind, cnt in summary["file_edges"]:
        if sf == tf:
            continue
        if prefix and sf not in file_set and tf not in file_set:
            continue
        if sf in file_set:
            out_cnt[sf] = out_cnt.get(sf, 0) + cnt
            out_peer_files.setdefault(sf, set()).add(tf)
            all_peer_files.setdefault(sf, set()).add(tf)
            tdir = tf.rsplit("/", 1)[0] if "/" in tf else "(root)"
            out_peer_folders.setdefault(sf, set()).add(tdir)
            all_peer_folders.setdefault(sf, set()).add(tdir)
        if tf in file_set:
            in_cnt[tf] = in_cnt.get(tf, 0) + cnt
            all_peer_files.setdefault(tf, set()).add(sf)
            sdir = sf.rsplit("/", 1)[0] if "/" in sf else "(root)"
            all_peer_folders.setdefault(tf, set()).add(sdir)
        if sf in file_set and tf in file_set and (not struct_only or not has_structural or kind in STRUCTURAL_EDGES):
            if not (skip_gen and (AUDIT_GENERATED.search(sf) or AUDIT_GENERATED.search(tf))) and not (skip_tests and (AUDIT_TEST_OR_CI.search(sf) or AUDIT_TEST_OR_CI.search(tf))):
                file_pairs_cycle[(sf, tf)] = file_pairs_cycle.get((sf, tf), 0) + cnt
                ms, mt = mod_of(sf), mod_of(tf)
                if ms != mt and not is_ignorable_cycle_pair(ms, mt):
                    folder_pairs_cycle[(ms, mt)] = folder_pairs_cycle.get((ms, mt), 0) + cnt

    # 2. Folder-level circular dependencies (loopbacks)
    folder_cycles = []
    seen_fc = set()
    for (a, b), ab in folder_pairs_cycle.items():
        if (b, a) in folder_pairs_cycle and (b, a) not in seen_fc:
            seen_fc.add((a, b))
            ba = folder_pairs_cycle[(b, a)]
            if ba > ab:
                a, b, ab, ba = b, a, ba, ab
            folder_cycles.append({"a": a, "b": b, "a_to_b": ab, "b_to_a": ba, "total": ab + ba})
    folder_cycles.sort(key=lambda x: (-min(x["a_to_b"], x["b_to_a"]), -x["total"], x["a"]))

    # 3. File-level circular dependencies (loopbacks)
    file_cycles = []
    seen_fl = set()
    for (a, b), ab in file_pairs_cycle.items():
        if (b, a) in file_pairs_cycle and (b, a) not in seen_fl:
            seen_fl.add((a, b))
            ba = file_pairs_cycle[(b, a)]
            if ba > ab:
                a, b, ab, ba = b, a, ba, ab
            file_cycles.append({"a": a, "b": b, "a_to_b": ab, "b_to_a": ba, "total": ab + ba})
    file_cycles.sort(key=lambda x: (-min(x["a_to_b"], x["b_to_a"]), -x["total"], x["a"]))

    # Detect C# partial class shards (e.g. Foo.Bar.cs alongside Foo.cs or multiple Foo.*.cs in the same folder)
    cs_base_counts = {}
    cs_exact = set()
    for fp in files:
        if fp.lower().endswith(".cs"):
            folder, name = (fp.rsplit("/", 1) if "/" in fp else ("", fp))
            base = name.split(".", 1)[0].lower()
            cs_base_counts[(folder, base)] = cs_base_counts.get((folder, base), 0) + 1
            if name.count(".") == 1:
                cs_exact.add((folder, base))

    def is_partial_shard(fp):
        if not fp.lower().endswith(".cs"):
            return False
        folder, name = (fp.rsplit("/", 1) if "/" in fp else ("", fp))
        if name.count(".") < 2:
            return False
        base = name.split(".", 1)[0].lower()
        return (folder, base) in cs_exact or cs_base_counts.get((folder, base), 0) >= 2

    # 4. God files, tangled files, and isolated files
    god_files = []
    tangled_files = []
    orphan_files = []
    peer_map = out_peer_files if outbound_only else all_peer_files
    folder_map = out_peer_folders if outbound_only else all_peer_folders
    sym_thresh = 80 if outbound_only else 60
    for fp in files:
        if skip_gen and AUDIT_GENERATED.search(fp):
            continue
        if skip_tests and AUDIT_TEST_OR_CI.search(fp):
            continue
        syms = file_symbols.get(fp, 0)
        peers = len(peer_map.get(fp, ()))
        oc, ic = out_cnt.get(fp, 0), in_cnt.get(fp, 0)
        own_dir = fp.rsplit("/", 1)[0] if "/" in fp else "(root)"
        ext_dirs = sorted(d for d in folder_map.get(fp, ()) if d != own_dir)
        if syms >= sym_thresh or peers >= 20:
            god_files.append({"path": fp, "symbols": syms, "peers": peers, "outbound": oc, "inbound": ic, "internal": file_internal.get(fp, 0)})
        if len(ext_dirs) >= 4:
            tangled_files.append({"path": fp, "folders": len(ext_dirs), "peers": peers, "outbound": oc, "inbound": ic, "top_folders": ext_dirs[:5]})
        if oc == 0 and ic == 0 and syms > 0 and not is_partial_shard(fp) and not (skip_entry and AUDIT_ENTRYPOINT.search(fp)):
            orphan_files.append({"path": fp, "symbols": syms})

    god_files.sort(key=lambda x: (-(x["symbols"] + x["peers"] * 5), x["path"]))
    tangled_files.sort(key=lambda x: (-x["folders"], -x["peers"], x["path"]))
    orphan_files.sort(key=lambda x: (-x["symbols"], x["path"]))

    # 5. Multi-file cycle clusters (Tarjan SCC) & ranked whole-repo spaghetti hotspots
    cycle_adj = {}
    cycle_nodes = set()
    for (a, b), cnt in file_pairs_cycle.items():
        if a != b and cnt > 0:
            cycle_adj.setdefault(a, []).append(b)
            cycle_nodes.add(a)
            cycle_nodes.add(b)
    raw_sccs = _tarjan_scc_iter(sorted(cycle_nodes), cycle_adj)
    spaghetti_clusters = []
    file_cluster_size = {}
    for comp in raw_sccs:
        comp_set = set(comp)
        comp_edges = 0
        deg = {f: 0 for f in comp}
        for f in comp:
            for nb in cycle_adj.get(f, ()):
                if nb in comp_set:
                    w = file_pairs_cycle.get((f, nb), 1)
                    comp_edges += w
                    deg[f] += w
                    deg[nb] += w
        ordered = sorted(comp, key=lambda f: (-deg[f], -file_symbols.get(f, 0), f))
        for f in comp:
            file_cluster_size[f] = max(file_cluster_size.get(f, 0), len(comp))
        spaghetti_clusters.append({
            "size": len(comp),
            "edges": comp_edges,
            "files": ordered[:20],
            "total_files": len(comp),
        })
    spaghetti_clusters.sort(key=lambda c: (-c["size"], -c["edges"], c["files"][0]))

    bidir_count = {}
    for c in file_cycles:
        bidir_count[c["a"]] = bidir_count.get(c["a"], 0) + 1
        bidir_count[c["b"]] = bidir_count.get(c["b"], 0) + 1
    god_set = {g["path"] for g in god_files}
    tangled_map = {t["path"]: t["folders"] for t in tangled_files}

    spaghetti_hotspots = []
    for fp in files:
        if skip_gen and AUDIT_GENERATED.search(fp):
            continue
        if skip_tests and AUDIT_TEST_OR_CI.search(fp):
            continue
        csize = file_cluster_size.get(fp, 0)
        bpeers = bidir_count.get(fp, 0)
        is_god = fp in god_set
        tf = tangled_map.get(fp, 0)
        if not (csize or bpeers or is_god or tf):
            continue
        syms = file_symbols.get(fp, 0)
        peers = len(peer_map.get(fp, ()))
        oc, ic = out_cnt.get(fp, 0), in_cnt.get(fp, 0)
        reasons = []
        if csize >= 2:
            reasons.append(f"in {csize}-file cycle")
        if bpeers:
            reasons.append(f"bidirectional x{bpeers}")
        if is_god:
            reasons.append(f"god file ({syms} sym)")
        if tf:
            reasons.append(f"tangled ({tf} dirs)")
        score = bpeers * 25 + (min(csize, 25) * 4 if csize >= 2 else 0) + tf * 8 + (syms // 8) + peers * 2
        spaghetti_hotspots.append({
            "path": fp,
            "score": score,
            "cluster_size": csize,
            "bidir_peers": bpeers,
            "symbols": syms,
            "folders": tf,
            "peers": peers,
            "outbound": oc,
            "inbound": ic,
            "reasons": reasons,
        })
    spaghetti_hotspots.sort(key=lambda x: (-x["score"], -x["bidir_peers"], -x["symbols"], x["path"]))

    return {
        "scope": scope,
        "filters": flt,
        "summary": {
            "files": len(files),
            "symbols": sum(file_symbols.get(f, 0) for f in files),
            "flat_folders": len(flat_folders),
            "folder_cycles": len(folder_cycles),
            "file_cycles": len(file_cycles),
            "cycle_clusters": len(spaghetti_clusters),
            "files_in_cycles": len(file_cluster_size),
            "spaghetti_hotspots": len(spaghetti_hotspots),
            "god_files": len(god_files),
            "tangled_files": len(tangled_files),
            "orphan_files": len(orphan_files),
        },
        "spaghetti_hotspots": spaghetti_hotspots[:limit],
        "spaghetti_clusters": spaghetti_clusters[:limit],
        "flat_folders": flat_folders[:limit],
        "folder_cycles": folder_cycles[:limit],
        "file_cycles": file_cycles[:limit],
        "god_files": god_files[:limit],
        "tangled_files": tangled_files[:limit],
        "orphan_files": orphan_files[:limit],
    }


def overview(db, scope, file):
    if not file:
        return overview_from_summary(load_file_summary(db), scope)
    groups, links = {}, {}
    def inside(p): return p == file
    base = "SELECT a.id,a.file_path,a.name,b.id,b.file_path,b.name,b.kind,e.kind FROM edges e JOIN nodes a ON a.id=e.source JOIN nodes b ON b.id=e.target"
    sql, args = base + " WHERE a.file_path = ? UNION ALL " + base + " WHERE b.file_path = ? AND a.file_path != ?", (file, file, file)
    rows = [
        (aid, ap, an, bid, bp, bn, kind)
        for aid, ap, an, bid, bp, bn, bkind, kind in db.execute(sql, args).fetchall()
        if not (kind == "imports" and str(bkind or "").lower() == "namespace" and ap != bp)
    ]
    ext_files = {p for _aid, ap, _an, _bid, bp, _bn, _k in rows for p in (ap, bp) if p != file}
    rollup = len(ext_files) > OUTSIDE_ROLLUP_THRESHOLD

    def group(p, node):
        if p == file:
            return "symbol:" + node, False
        if rollup and "/" in p:
            segs = p.split("/")
            folder = "/".join(segs[:2]) if len(segs) >= 3 else segs[0]
            return "outside:" + folder, True
        return "outside:" + p, False

    def ensure(key, name, outside_folder=False):
        if key not in groups:
            if len(groups) >= 1000:
                raise RuntimeError("This area is too large to display. Search for a symbol or open a smaller folder.")
            kind, p = key.split(":", 1)
            entry = {"id": key, "path": p, "name": name if kind == "symbol" else (p if outside_folder else p.rsplit("/", 1)[-1]), "kind": kind, "symbols": 0, "internal": 0}
            if outside_folder:
                entry["outsideKind"] = "folder"
            groups[key] = entry
        return groups[key]

    for node, name, p, kind in db.execute("SELECT id,name,file_path,kind FROM nodes WHERE file_path = ?", (file,)):
        gk, _ = group(p, node)
        found = ensure(gk, name)
        found["symbols"] += 1
        if found["kind"] == "symbol":
            found["type"] = kind
    for aid, ap, an, bid, bp, bn, kind in rows:
        if not inside(ap) and not inside(bp):
            continue
        (a, af), (b, bf) = group(ap, aid), group(bp, bid)
        ensure(a, an, af)
        ensure(b, bn, bf)
        if a == b:
            groups[a]["internal"] += 1
        else:
            key = (a, b, kind)
            if key not in links and len(links) >= 10000:
                raise RuntimeError("This area has too many connections to display. Search for a symbol or open a smaller folder.")
            links[key] = links.get(key, 0) + 1
    return {"scope": scope, "file": file, "nodes": list(groups.values()),
            "links": [{"source": a, "target": b, "kind": k, "count": n} for (a, b, k), n in links.items()]}


def get_route(query):
    args = urllib.parse.parse_qs(query)
    repo, scope, file, search, offset, symbol = (args.get(k, [""])[0] for k in ("repo", "scope", "file", "search", "offset", "symbol"))
    graph = args.get("graph", [""])[0]
    want_audit = args.get("audit", [""])[0] in ("1", "true")
    raw_limit = args.get("limit", [""])[0]
    audit_limit = max(1, min(200, int(raw_limit))) if (want_audit and raw_limit.isdigit()) else 25
    audit_filters = {k: args.get(k, ["1"])[0] not in ("0", "false") for k in AUDIT_FILTER_KEYS} if want_audit else None
    if (not ID.fullmatch(graph) if graph else repo not in PR.REPOS) or len(scope) > 1000 or len(file) > 1000 or len(search) > 200 or len(symbol) > 500 or (offset and (not offset.isascii() or not offset.isdigit() or len(offset) > 8)):
        return 400, {"error": "Choose a configured repository and a valid graph path."}
    target = saved_file(PR, graph) if graph else filename(PR, repo)
    if not target.is_file():
        return 404, {"error": "That graph was deleted." if graph else "No graph is saved for this repository yet. Run a review with CodeGraph enabled."}
    st = target.stat()
    db_key = (str(target), st.st_mtime_ns, st.st_size)
    filter_sig = tuple(audit_filters[k] for k in AUDIT_FILTER_KEYS) if audit_filters else None
    cache_key = (*db_key, "__audit__" if want_audit else scope, (scope, filter_sig, audit_limit) if want_audit else file) if not search and not symbol else None
    if cache_key:
        with CACHE_LOCK:
            if cache_key in OVERVIEW_CACHE:
                OVERVIEW_CACHE.move_to_end(cache_key)
                return 200, OVERVIEW_CACHE[cache_key]
            if (want_audit or not file) and db_key in FILE_GRAPH_CACHE and db_key in ORIGIN_CACHE:
                FILE_GRAPH_CACHE.move_to_end(db_key)
                ORIGIN_CACHE.move_to_end(db_key)
                cached_summary = FILE_GRAPH_CACHE[db_key]
                cached_origin = ORIGIN_CACHE[db_key]
                if graph or cached_origin.get("repo", "").lower() == repo.lower():
                    res = dict(audit_from_summary(cached_summary, scope, limit=audit_limit, filters=audit_filters) if want_audit else overview_from_summary(cached_summary, scope), **cached_origin)
                    OVERVIEW_CACHE[cache_key] = res
                    while len(OVERVIEW_CACHE) > OVERVIEW_CACHE_MAX:
                        OVERVIEW_CACHE.popitem(last=False)
                    return 200, res
    if not READ.acquire(blocking=False):
        return 429, {"error": "A graph is loading. Please try again."}
    deadline = time.monotonic() + 60
    try:
        if cache_key:
            with CACHE_LOCK:
                if cache_key in OVERVIEW_CACHE:
                    OVERVIEW_CACHE.move_to_end(cache_key)
                    return 200, OVERVIEW_CACHE[cache_key]
        with contextlib.closing(open_graph(target)) as db:
            db.set_progress_handler(lambda: int(time.monotonic() > deadline), 50000)
            if graph:
                meta = json.loads(db.execute("SELECT meta FROM saved_graph_origin").fetchone()[0])
                origin = {key: meta[key] for key in ("name", "source", "sha")}
            else:
                row = db.execute("SELECT repo,number,sha FROM pr_graph_origin LIMIT 1").fetchone()
                if not row or row[0].lower() != repo.lower():
                    return 400, {"error": "The saved graph does not match this repository."}
                origin = {"repo": row[0], "number": row[1], "sha": row[2]}
            if search:
                rows = db.execute("SELECT id,name,kind,file_path,start_line FROM nodes WHERE instr(lower(name),lower(?)) > 0 ORDER BY name,id LIMIT 31 OFFSET ?", (search, int(offset or 0))).fetchall()
                results = [{"id": x[0], "name": x[1], "kind": x[2], "file": x[3], "line": x[4]} for x in rows[:30]]
                return 200, dict(origin, results=results, hasMore=len(rows) > 30)
            if symbol:
                center = db.execute("SELECT id,name,kind FROM nodes WHERE id=?", (symbol,)).fetchone()
                if not center: return 404, {"error": "That symbol is no longer in this graph."}
                nodes = {center[0]: {"id": "symbol:" + center[0], "path": center[0], "name": center[1], "kind": "symbol", "type": center[2], "symbols": 1, "internal": 0}}
                links = {}
                base = "SELECT a.id,a.name,a.kind,b.id,b.name,b.kind,e.kind FROM edges e JOIN nodes a ON a.id=e.source JOIN nodes b ON b.id=e.target"
                for aid, an, at, bid, bn, bt, kind in db.execute(base + " WHERE e.source=? UNION ALL " + base + " WHERE e.target=? AND e.source!=?", (symbol, symbol, symbol)):
                    for key, name, of in ((aid, an, at), (bid, bn, bt)):
                        if key not in nodes and len(nodes) >= 1000: raise RuntimeError("This symbol has too many connections to display.")
                        nodes.setdefault(key, {"id": "symbol:" + key, "path": key, "name": name, "kind": "symbol", "type": of, "symbols": 1, "internal": 0})
                    if aid == bid: nodes[aid]["internal"] += 1
                    else:
                        key = ("symbol:" + aid, "symbol:" + bid, kind)
                        if key not in links and len(links) >= 10000: raise RuntimeError("This symbol has too many connections to display.")
                        links[key] = links.get(key, 0) + 1
                return 200, dict(origin, nodes=list(nodes.values()), links=[{"source": a, "target": b, "kind": k, "count": n} for (a, b, k), n in links.items()])
            if want_audit or not file:
                with CACHE_LOCK:
                    summary = FILE_GRAPH_CACHE.get(db_key)
                    if summary is not None:
                        FILE_GRAPH_CACHE.move_to_end(db_key)
                if summary is None:
                    summary = load_file_summary(db)
                    with CACHE_LOCK:
                        FILE_GRAPH_CACHE[db_key] = summary
                        ORIGIN_CACHE[db_key] = origin
                        while len(FILE_GRAPH_CACHE) > FILE_GRAPH_CACHE_MAX:
                            FILE_GRAPH_CACHE.popitem(last=False)
                        while len(ORIGIN_CACHE) > FILE_GRAPH_CACHE_MAX:
                            ORIGIN_CACHE.popitem(last=False)
                res = dict(audit_from_summary(summary, scope, limit=audit_limit, filters=audit_filters) if want_audit else overview_from_summary(summary, scope), **origin)
            else:
                res = dict(overview(db, scope, file), **origin)
            if cache_key:
                with CACHE_LOCK:
                    OVERVIEW_CACHE[cache_key] = res
                    while len(OVERVIEW_CACHE) > OVERVIEW_CACHE_MAX:
                        OVERVIEW_CACHE.popitem(last=False)
            return 200, res
    except RuntimeError as exc:
        return 413, {"error": str(exc)}
    except sqlite3.OperationalError:
        return 503, {"error": "This area took too long to load. Open a smaller folder or search for a symbol."}
    except (OSError, sqlite3.Error, ValueError):
        return 500, {"error": "The saved graph could not be read."}
    finally:
        READ.release()


ROUTES = {"/review/api/codegraph": get_route}
