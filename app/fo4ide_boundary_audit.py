"""Whole-repository FO4IDE Frontend-vs-Radicle Boundary audit. pr_review sets PR."""
import json
import re
import threading
import time
import urllib.parse
from pathlib import Path

import codegraph_builds
import errorlog
import fo4ide_boundary_guard
from goals import clean_path

PR = None
MAX_FILE_BYTES = 1_000_000
MAX_VIOLATIONS = 500
BUSY = "Another FO4IDE boundary audit is running. Try again when it finishes."
STOPPED = "The FO4IDE boundary audit stopped before it finished. Run it again."
NOTHING_FOUND = "No FO4IDE/Radicle files (PluginEditTool/native, PluginEditTool/rust-host, src-tauri/src, PluginEditTool/web/src, or Radicle) were found there, so nothing was checked."
SKIP_FOLDERS = re.compile(r"(^|/)(\.[^/]*|node_modules|dist|build|thirdparty|bin|obj|target)/", re.I)
LOCK = threading.Lock()
RUNNING = set()


class NothingToAudit(ValueError):
    """The chosen folder cannot be audited; the message is shown to the user."""


def audit(root, report, save):
    root = Path(root).resolve()
    base = (root / (report.get("scope") or "")).resolve()
    if base != root and root not in base.parents or not base.exists():
        raise NothingToAudit("That folder is not in the repository.")
    config = fo4ide_boundary_guard.load_local_config(root)
    skip = config.get("skipPaths") or ()
    big_files = 0
    scanned = []
    for file in sorted(base.rglob("*")) if base.is_dir() else [base]:
        try:
            path = file.relative_to(root).as_posix()
        except ValueError:
            continue
        if SKIP_FOLDERS.search(path) or not fo4ide_boundary_guard.product(path, skip=skip) or file.is_symlink() or not file.is_file():
            continue
        try:
            if file.stat().st_size > MAX_FILE_BYTES:
                big_files += 1
                continue
            text = file.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        scanned.append((path, text))
    if not scanned:
        skipped = f" Skipped {big_files} files that are too large to read." if big_files else ""
        raise NothingToAudit(NOTHING_FOUND + skipped)
    findings = []
    seen = set()
    truncated = False
    for path, body in scanned:
        numbered = list(enumerate(body.splitlines(), 1))
        for violation in fo4ide_boundary_guard.scan_lines(path, numbered, config=config):
            key = (violation["path"], violation["line"], violation["category"])
            if key in seen:
                continue
            seen.add(key)
            if len(findings) >= MAX_VIOLATIONS:
                truncated = True
                continue
            findings.append(violation)
    findings.sort(key=lambda v: (v["path"], v["line"], v["category"]))
    report.update(
        files_scanned=len(scanned),
        bigFiles=big_files,
        by_category={cat: sum(1 for v in findings if v["category"] == cat) for cat in fo4ide_boundary_guard.CATEGORIES},
        findings=findings,
        truncated=bool(truncated or len(findings) >= MAX_VIOLATIONS),
    )
    save(report)


def report_file(repo):
    return PR.DATA / "fo4ide-boundary-audit" / (repo.replace("/", "__") + ".json")


def load(repo):
    with LOCK:
        running = repo in RUNNING
        try:
            report = json.loads(report_file(repo).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
    if report.get("status") == "running" and not running:
        report.update(status="failed", error=STOPPED)
    return report


def save(report):
    file = report_file(report["repo"])
    file.parent.mkdir(parents=True, exist_ok=True)
    PR.write_json(file, report)


def run(report):
    work = None
    try:
        work = codegraph_builds.check_out(report["repo"])
        report["sha"] = PR.CHECKOUT_SHAS.get(work, "")
        audit(Path(work), report, save)
        report["status"] = "done"
    except NothingToAudit as exc:
        report.update(status="failed", error=str(exc))
    except Exception as exc:
        errorlog.report("server", "The FO4IDE boundary audit failed", exc, repo=report["repo"])
        report.update(status="failed", error="The FO4IDE boundary audit failed. See Logs.")
    finally:
        if work is not None:
            codegraph_builds.release(work)
        report["finished"] = int(time.time())
        try:
            save(report)
        finally:
            with LOCK:
                RUNNING.clear()


def start(repo, scope, user):
    why = PR.checkout_refusal()
    if why:
        errorlog.warn("server", "Reviewer isolation unavailable; no FO4IDE boundary audit was run", message=why)
        raise PR.Missing(codegraph_builds.NO_ISOLATION)
    with LOCK:
        if RUNNING:
            raise PR.Busy(BUSY)
        RUNNING.add(repo)
    report = {"repo": repo, "scope": scope, "user": user, "status": "running", "error": "", "sha": "", "started": int(time.time()), "findings": []}
    try:
        save(report)
        threading.Thread(target=run, args=(report,), daemon=True).start()
    except (OSError, RuntimeError):
        with LOCK:
            RUNNING.clear()
        raise


def configured_repo(value):
    if value not in PR.REPOS:
        raise ValueError("Choose a configured repository.")
    return value


def get_route(query):
    params = urllib.parse.parse_qs(query)
    try:
        repo = configured_repo((params.get("repo") or [""])[0])
    except ValueError as exc:
        return 400, {"error": str(exc)}
    return 200, {"report": load(repo)}


def post_route(body):
    repo, scope = configured_repo(body.get("repo") or ""), body.get("scope") or ""
    if not isinstance(scope, str) or len(scope) > 300:
        raise ValueError("The folder must be a path in the repository.")
    scope = clean_path(scope) if scope.strip() else ""
    if scope.strip() and not scope:
        raise ValueError("The folder must be a path in the repository.")
    start(repo, scope, body.get("_user") or "")
    return 202, {"report": load(repo)}


ROUTES = {"/review/api/fo4ide-boundary-audit": get_route}
POST_ROUTES = {"/review/api/fo4ide-boundary-audit": post_route}
