"""The Code graphs page: a graph built from uploaded files or from a configured repository, saved on the server and shown by codegraph_store."""
import contextlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import tempfile
import threading
import time
import uuid
from pathlib import Path

import codegraph_context
import codegraph_store

PR = None
MAX_FILES = 500
MAX_TEXT = 5_000_000
MAX_FILE = 1_000_000
BODY = 12_000_000
MAX_SAVED = 40
MAX_NAME = 120
BUILD_SECONDS = 600
SKIPPED_SHOWN = 20
UNSAFE = re.compile(r"[\x00-\x1f\x7f\\:]")
BUSY = "Another graph is being built. Try again when it finishes."
UPLOADING = "Another upload is being received. Try again in a moment."
FULL = f"There are already {MAX_SAVED} saved graphs. Delete one first."
GONE = "That graph was already deleted."
NO_TOOL = "CodeGraph is not installed on this server."
NO_ISOLATION = "The server cannot build graphs because reviewer isolation is not active. See Logs."
NOTHING = "CodeGraph found no code it can read. GDScript and plain text are not supported."
FAILED = "The graph could not be built. See Logs."
NOT_DELETED = "The graph could not be deleted. See Logs."
LOCK = threading.Lock()
UPLOADS = threading.BoundedSemaphore(1)  # held while one large request body is read, parsed and checked
JOB = {}  # the build that is running, or the last one that ended
AUTO_SYNC_INTERVAL = int(os.environ.get("CODEGRAPH_AUTO_SYNC_SECONDS", "1800"))
AUTO_SYNC_STARTED = False


def read_origin(file, sql):
    try:
        with contextlib.closing(codegraph_store.open_graph(file)) as db:
            return db.execute(sql).fetchone()
    except (OSError, sqlite3.Error) as exc:
        PR.errorlog.warn("server", "A saved code graph cannot be read", message=f"{file.name}: {exc}")
        return None


def saved():
    folder, out = codegraph_store.saved_folder(PR), []
    for file in folder.glob("*.db") if folder.is_dir() else ():
        if not codegraph_store.ID.fullmatch(file.stem):
            continue
        row = read_origin(file, "SELECT meta FROM saved_graph_origin")
        if row:
            out.append(dict(json.loads(row[0]), id=file.stem))
    return sorted(out, key=lambda graph: graph["created"], reverse=True)


def reviewed():
    out = []
    for repo in sorted(PR.REPOS):
        file = codegraph_store.filename(PR, repo)
        row = read_origin(file, "SELECT number,sha FROM pr_graph_origin LIMIT 1") if file.is_file() else None
        if row:
            out.append({"repo": repo, "number": row[0], "sha": row[1]})
    return out


def get_route(_query):
    with LOCK:
        job = dict(JOB) or None
    return 200, {"graphs": saved(), "reviewed": reviewed(), "repos": sorted(PR.REPOS), "job": job}


def clean(files):
    """The uploaded files as {path parts: bytes}; ValueError unless every one is a plain relative path inside the upload."""
    if not isinstance(files, list) or not 1 <= len(files) <= MAX_FILES:
        raise ValueError(f"Choose between 1 and {MAX_FILES} files.")
    out, total = {}, 0
    for item in files:
        path, text = (item.get("path"), item.get("text")) if isinstance(item, dict) else (None, None)
        if not isinstance(path, str) or not isinstance(text, str):
            raise ValueError("Each file needs a path and its text.")
        parts = tuple(path.split("/"))
        if len(path) > 300 or any(not part or part.startswith(".") or len(part) > 100 or len(part.encode()) > 255 or UNSAFE.search(part) for part in parts):
            raise ValueError("This file path is not allowed: " + ascii(path[:100]))
        path.encode()
        if parts in out:
            raise ValueError("The same file is listed twice.")
        out[parts] = text.encode()
        if len(out[parts]) > MAX_FILE:
            raise ValueError(f"A file is too large, at most {MAX_FILE // 1_000_000} MB each: " + ascii(path[:100]))
        total += len(out[parts])
        if total > MAX_TEXT:
            raise ValueError(f"The files are too large: at most {MAX_TEXT // 1_000_000} MB of code.")
    if any(parts[:end] in out for parts in out for end in range(1, len(parts))):
        raise ValueError("A path is used both as a file and as a folder.")
    return out


def release(work):
    PR.isolation.remove_tree(work)
    PR.ACTIVE_CHECKOUTS.discard(work)


def upload_folder(files):
    root = PR.checkout_root()
    PR.verify_checkout_storage(root)
    root.mkdir(parents=True, exist_ok=True)
    if PR.tree_bytes(root) > PR.CHECKOUT_QUOTA or shutil.disk_usage(root).free < PR.CHECKOUT_MIN_FREE:
        raise OSError("the checkout volume is full")
    with PR.CHECKOUT_LOCK:
        work = Path(tempfile.mkdtemp(prefix="graph-upload-", dir=root))
        PR.ACTIVE_CHECKOUTS.add(work)
    try:
        for parts, data in files.items():
            target = work.joinpath(*parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
    except BaseException:
        release(work)
        raise
    return work


def clean_paths(paths):
    """Validate optional repo subfolder/file prefixes for a focused repository graph."""
    if not isinstance(paths, list) or not 1 <= len(paths) <= 50:
        raise ValueError("Pass between 1 and 50 path prefixes.")
    out = []
    for raw in paths:
        if not isinstance(raw, str):
            raise ValueError("Each path prefix must be a string.")
        p = raw.strip().strip("/")
        parts = tuple(p.split("/")) if p else ()
        if not parts or len(p) > 300 or any(not part or part in (".", "..") or UNSAFE.search(part) for part in parts):
            raise ValueError("This path prefix is not allowed: " + ascii(str(raw)[:100]))
        out.append("/".join(parts))
    return list(dict.fromkeys(out))


def check_out_subset(repo, prefixes):
    """Check out `repo` and copy only files matching `prefixes` into an isolated temp directory."""
    src_work = check_out(repo)
    sha = PR.CHECKOUT_SHAS.get(src_work, "")
    root = PR.checkout_root()
    with PR.CHECKOUT_LOCK:
        dst_work = Path(tempfile.mkdtemp(prefix="graph-subset-", dir=root))
        PR.ACTIVE_CHECKOUTS.add(dst_work)
    copied = 0
    try:
        for pref in prefixes:
            candidate = src_work / pref
            if not candidate.exists():
                continue
            if candidate.is_file():
                target = dst_work / pref
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(candidate, target)
                copied += 1
            elif candidate.is_dir():
                for item in candidate.rglob("*"):
                    if item.is_file():
                        rel = item.relative_to(src_work)
                        if any(part == ".git" for part in rel.parts):
                            continue
                        target = dst_work / rel
                        target.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(item, target)
                        copied += 1
        if not copied:
            raise RuntimeError(NOTHING)
        if sha:
            PR.CHECKOUT_SHAS[dst_work] = sha
        return dst_work
    except BaseException:
        release(dst_work)
        raise
    finally:
        release(src_work)


def check_out(repo):
    work = PR.checkout(repo, None)
    if work is None:
        raise RuntimeError("the repository could not be checked out")
    return work


def set_stage(stage):
    with LOCK:
        if JOB.get("status") == "building":
            JOB["stage"] = stage


def seed_for_repo(repo):
    """Return (Path, sha) for the newest existing graph of `repo` to accelerate rebuilds via incremental sync."""
    for graph in saved():
        if graph.get("source") == "repository" and graph.get("name") == repo:
            candidate = codegraph_store.saved_file(PR, graph["id"])
            if candidate.is_file():
                return candidate, str(graph.get("sha") or "")
    hidden = codegraph_store.seed_file(PR, repo)
    if hidden.is_file():
        row = read_origin(hidden, "SELECT meta FROM saved_graph_origin")
        if row:
            try:
                return hidden, str(json.loads(row[0]).get("sha") or "")
            except (ValueError, TypeError):
                return hidden, ""
        return hidden, ""
    rev = codegraph_store.filename(PR, repo)
    if rev.is_file():
        row = read_origin(rev, "SELECT sha FROM pr_graph_origin LIMIT 1")
        if row:
            return rev, str(row[0] or "")
    return None, ""


def run(job, prepare, meta, uploaded):
    work, error = None, FAILED
    try:
        set_stage("Checking out repository…" if meta.get("source") == "repository" else "Preparing uploaded files…")
        work = prepare()
        sha = PR.CHECKOUT_SHAS.get(work, "")
        if meta.get("source") == "repository":
            seed_path, seed_sha = seed_for_repo(meta["name"])
            if seed_path and sha and seed_sha == sha and not (Path(work) / ".codegraph").exists():
                set_stage("Reusing cached commit graph…")
                cg_dir = Path(work) / ".codegraph"
                cg_dir.mkdir(exist_ok=True)
                shutil.copyfile(seed_path, cg_dir / "codegraph.db")
            elif seed_path:
                set_stage("Syncing code graph (incremental)…")
                codegraph_context.build(PR, work, BUILD_SECONDS, seed=seed_path)
            else:
                set_stage("Indexing code graph (full build)…")
                codegraph_context.build(PR, work, BUILD_SECONDS)
        else:
            set_stage("Indexing uploaded files…")
            codegraph_context.build(PR, work, BUILD_SECONDS)
        set_stage("Saving & precomputing summary…")
        found = codegraph_store.indexed(work)
        if not found:
            raise RuntimeError(NOTHING)
        skipped = sorted(set(uploaded) - set(found))
        meta = dict(meta, sha=sha, created=int(time.time()), files=len(found), skipped=skipped[:SKIPPED_SHOWN], skippedCount=len(skipped),
                    only=found[0] if len(found) == 1 else "")
        codegraph_store.save(PR, job, work, meta)
        try:
            import codegraph_health
            _conn = sqlite3.connect(f"file:{codegraph_store.saved_file(PR, job)}?mode=ro", uri=True)
            try:
                summary = codegraph_store.load_file_summary(_conn)
            finally:
                _conn.close()
            audit = codegraph_store.audit_from_summary(summary)
            codegraph_health.record_snapshot(
                graph_id=job,
                repo=meta.get("name") or job,
                name=meta.get("name") or job,
                audit_dict=audit,
                commit_sha=sha or "",
            )
        except Exception:
            pass
        if meta.get("source") == "repository":
            with contextlib.suppress(OSError):
                codegraph_store.seed_file(PR, meta["name"]).unlink(missing_ok=True)
        error = ""
    except Exception as exc:  # the thread has no caller to raise to: every failure ends the job
        if str(exc).startswith("CodeGraph "):
            error = str(exc)
        if error != NOTHING:
            PR.errorlog.report("server", "Building a code graph failed", exc)
    finally:
        if work is not None:
            release(work)
        with LOCK:
            JOB.pop("stage", None)
            JOB.update(status="failed" if error else "done", error=error)


def start(name, user, source, prepare, uploaded=(), replace_id=None):
    if not shutil.which("codegraph"):
        raise PR.Missing(NO_TOOL)
    why = PR.checkout_refusal()
    if why:
        PR.errorlog.warn("server", "Reviewer isolation unavailable; no code graph was built", message=why)
        raise PR.Missing(NO_ISOLATION)
    with LOCK:
        if JOB.get("status") == "building":
            raise PR.Busy(BUSY)
        if not replace_id and len(saved()) >= MAX_SAVED:
            raise PR.Missing(FULL)
        job = replace_id if (replace_id and codegraph_store.ID.fullmatch(replace_id)) else uuid.uuid4().hex
        JOB.clear()
        JOB.update(id=job, name=name, status="building", error="")
    meta = {"name": name, "source": source, "user": user}
    try:
        threading.Thread(target=run, args=(job, prepare, meta, uploaded), daemon=True).start()
    except RuntimeError as exc:
        with LOCK:
            JOB.update(status="failed", error=FAILED)
        PR.errorlog.report("server", "Building a code graph failed", exc)
        raise PR.Missing(FAILED)


def delete(graph):
    if not isinstance(graph, str) or not codegraph_store.ID.fullmatch(graph):
        raise ValueError("Say which graph to delete.")
    target = codegraph_store.saved_file(PR, graph)
    if not target.is_file():
        raise PR.Missing(GONE)
    repo_to_seed = ""
    row = read_origin(target, "SELECT meta FROM saved_graph_origin")
    if row:
        try:
            meta = json.loads(row[0])
            try:
                import mission_control
                mission_control.trash_item("codegraph", graph, meta.get("name", graph), dict(meta, id=graph), deleted_by=str(meta.get("user") or ""))
            except Exception:
                pass
            if meta.get("source") == "repository" and meta.get("name") in PR.REPOS:
                others = [g for g in saved() if g["id"] != graph and g.get("source") == "repository" and g.get("name") == meta["name"]]
                if not others:
                    repo_to_seed = meta["name"]
        except (ValueError, TypeError):
            pass
    try:
        if repo_to_seed:
            seed_dir = codegraph_store.seed_folder(PR)
            seed_dir.mkdir(parents=True, exist_ok=True)
            os.replace(target, codegraph_store.seed_file(PR, repo_to_seed))
        else:
            target.unlink()
    except FileNotFoundError:
        raise PR.Missing(GONE)
    except OSError as exc:
        PR.errorlog.report("server", "A code graph could not be deleted", exc)
        raise PR.Missing(NOT_DELETED)


def remote_head_sha(repo):
    """Cheaply read the remote default-branch HEAD commit SHA via `git ls-remote` (~0.3s, 0 payload)."""
    token = PR.appauth.token(repo) or PR.read_secret("github-token")
    if not token:
        return ""
    basic = PR.base64.b64encode(f"x-access-token:{token}".encode()).decode()
    env = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": os.environ.get("HOME", "/home/claude"),
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": "http.https://github.com/.extraheader",
        "GIT_CONFIG_VALUE_0": "Authorization: basic " + basic,
    }
    try:
        proc = subprocess.run(
            ["git", "ls-remote", f"https://github.com/{repo}.git", "HEAD"],
            env=env, capture_output=True, text=True, timeout=15,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            sha = proc.stdout.strip().split()[0]
            if re.fullmatch(r"[0-9a-f]{40,64}", sha):
                return sha
    except (OSError, subprocess.SubprocessError):
        pass
    return ""


def auto_sync_once():
    """Incrementally refresh saved repository graphs whose remote HEAD has advanced."""
    if not shutil.which("codegraph") or PR.checkout_refusal():
        return 0
    seen = {}
    for g in saved():
        if g.get("source") == "repository" and g.get("name") in PR.REPOS and g["name"] not in seen:
            seen[g["name"]] = g
    synced = 0
    for repo, g in seen.items():
        with LOCK:
            if JOB.get("status") == "building":
                break
        head = remote_head_sha(repo)
        if not head or head == g.get("sha"):
            continue
        try:
            start(repo, g.get("user") or "auto-sync", "repository", lambda r=repo: check_out(r), replace_id=g["id"])
            synced += 1
        except (PR.Busy, PR.Missing):
            break
        # Wait for this background sync to finish before moving to the next repo.
        deadline = time.monotonic() + BUILD_SECONDS + 30
        while time.monotonic() < deadline:
            with LOCK:
                if JOB.get("status") != "building":
                    break
            time.sleep(2)
    return synced


def start_auto_sync():
    global AUTO_SYNC_STARTED
    if AUTO_SYNC_STARTED or AUTO_SYNC_INTERVAL <= 0:
        return
    AUTO_SYNC_STARTED = True
    def loop():
        time.sleep(min(120, AUTO_SYNC_INTERVAL))
        while True:
            try:
                auto_sync_once()
            except Exception as exc:
                PR.errorlog.report("server", "Background code graph auto-sync failed", exc)
            time.sleep(AUTO_SYNC_INTERVAL)
    threading.Thread(target=loop, name="graph-auto-sync", daemon=True).start()


def post_route(body):
    action, user = body.get("action"), str(body.get("_user") or "")
    if action == "delete":
        delete(body.get("id"))
    elif action == "upload":
        name = body.get("name")
        name = name.strip() if isinstance(name, str) else ""
        if not 1 <= len(name) <= MAX_NAME:
            raise ValueError(f"Give the graph a name of at most {MAX_NAME} characters.")
        replace_id = body.get("replace_id")
        if replace_id is not None:
            if not isinstance(replace_id, str) or not codegraph_store.ID.fullmatch(replace_id):
                raise ValueError("Invalid replace_id.")
        files = clean(body.get("files"))
        start(name, user, "upload", lambda: upload_folder(files), ["/".join(parts) for parts in files], replace_id=replace_id)
    elif action == "build":
        repo = body.get("repo")
        if repo not in PR.REPOS:
            raise ValueError("Choose a configured repository.")
        raw_paths = body.get("paths")
        replace_id = body.get("replace_id")
        if replace_id is not None and (not isinstance(replace_id, str) or not codegraph_store.ID.fullmatch(replace_id)):
            raise ValueError("Invalid replace_id.")
        if raw_paths:
            prefixes = clean_paths(raw_paths)
            raw_name = body.get("name")
            name = raw_name.strip() if isinstance(raw_name, str) and raw_name.strip() else f"{repo} ({', '.join(prefixes[:2])})"
            name = name[:MAX_NAME]
            start(name, user, "subset", lambda r=repo, p=prefixes: check_out_subset(r, p), replace_id=replace_id)
        else:
            start(repo, user, "repository", lambda: check_out(repo), replace_id=replace_id)
    elif action == "refresh":
        repo = body.get("repo")
        graph_id = body.get("id")
        if repo not in PR.REPOS or not isinstance(graph_id, str) or not codegraph_store.ID.fullmatch(graph_id):
            raise ValueError("Choose a saved repository graph to refresh.")
        if not codegraph_store.saved_file(PR, graph_id).is_file():
            raise PR.Missing(GONE)
        start(repo, user, "repository", lambda: check_out(repo), replace_id=graph_id)
    elif action == "compiler_edges":
        return 200, codegraph_store.save_compiler_edges(
            PR, body.get("repo") or "", body.get("sha") or "", body.get("edges"), graph_id=body.get("graph_id") or body.get("id")
        )
    else:
        raise ValueError("Unknown action.")
    return get_route("")


def compiler_edges_route(body):
    return 200, codegraph_store.save_compiler_edges(
        PR, body.get("repo") or "", body.get("sha") or "", body.get("edges"), graph_id=body.get("graph_id") or body.get("id")
    )


ROUTES = {"/review/api/graphs": get_route}
POST_ROUTES = {"/review/api/graphs": post_route, "/review/api/graphs/compiler-edges": compiler_edges_route}
