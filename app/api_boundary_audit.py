"""Whole-folder API boundary audit: scans every product C# file under a folder for native P/Invoke bypasses, direct host API calls, Radicle gateway bypasses and custom boundary rules. pr_review sets PR."""
import json
import re
import threading
import time
import urllib.parse
from pathlib import Path

import api_boundary_guard
import codegraph_builds
import errorlog
from goals import clean_path

PR = None
MAX_FILE_BYTES = 1_000_000
MAX_VIOLATIONS = 500
BUSY = "Another API boundary audit is running. Try again when it finishes."
STOPPED = "The API boundary audit stopped before it finished. Run it again."
NOTHING_FOUND = "No C# product files were found there, so nothing was checked."
SKIP_FOLDERS = re.compile(r"(^|/)(\.[^/]*|thirdparty|bin|obj)/", re.I)
LOCK = threading.Lock()
RUNNING = set()


class NothingToAudit(ValueError):
    """The chosen folder cannot be audited; the message is shown to the user."""


def audit(root, report, save):
    """Fills `report` with the API Boundary Guard findings for every product C# file under the report scope and saves it."""
    root = Path(root).resolve()
    base = (root / (report.get("scope") or "")).resolve()
    if base != root and root not in base.parents or not base.exists():
        raise NothingToAudit("That folder is not in the repository.")
    config = api_boundary_guard.load_local_config(root)
    skip = config.get("skipPaths") or ()
    big_files = 0
    scanned = []
    for file in sorted(base.rglob("*")) if base.is_dir() else [base]:
        try:
            path = file.relative_to(root).as_posix()
        except ValueError:
            continue
        if SKIP_FOLDERS.search(path) or not api_boundary_guard.product(path, skip=skip) or file.is_symlink() or not file.is_file():
            continue
        try:
            if file.stat().st_size > MAX_FILE_BYTES:
                big_files += 1
                continue
            text = file.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        scanned.append((path, text))
    native_files = [f for f in (sorted(base.rglob("*")) if base.is_dir() else [base]) if f.is_file() and not f.is_symlink() and f.name.lower() == "radiclenative.g.cs"]
    native_violations = api_boundary_guard.scan_unwrapped_natives_in_repo(root, report.get("scope") or "") if native_files else []
    if not scanned and not native_files:
        skipped = f" Skipped {big_files} files that are too large to read." if big_files else ""
        raise NothingToAudit(NOTHING_FOUND + skipped)
    findings = []
    seen = set()
    truncated = False
    for path, body in scanned:
        numbered = list(enumerate(body.splitlines(), 1))
        for violation in api_boundary_guard.scan_lines(path, numbered, config=config):
            key = (violation["path"], violation["line"], violation["category"])
            if key in seen:
                continue
            seen.add(key)
            if len(findings) >= MAX_VIOLATIONS:
                truncated = True
                continue
            findings.append(violation)
    for violation in native_violations:
        key = (violation["path"], violation["line"], violation["category"])
        if key in seen:
            continue
        seen.add(key)
        if len(findings) >= MAX_VIOLATIONS:
            truncated = True
            continue
        findings.append(violation)
    findings.sort(key=lambda v: (v["path"], v["line"], v["category"]))
    report.update(files_scanned=len(scanned) + len(native_files), bigFiles=big_files,
                  by_category={cat: sum(1 for v in findings if v["category"] == cat) for cat in api_boundary_guard.CATEGORIES},
                  findings=findings, truncated=bool(truncated or len(findings) >= MAX_VIOLATIONS))
    save(report)


def report_file(repo):
    """The per-repository report file path under PR.DATA."""
    return PR.DATA / "boundary-audit" / (repo.replace("/", "__") + ".json")


def load(repo):
    """The saved report for `repo`, or None; a running report left by a dead run reads as failed."""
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
    """Writes `report` to its per-repository file, creating the folder first."""
    file = report_file(report["repo"])
    file.parent.mkdir(parents=True, exist_ok=True)
    PR.write_json(file, report)


def run(report):
    """Checks out the repository, audits it, and always releases the checkout and clears the running set."""
    work = None
    try:
        work = codegraph_builds.check_out(report["repo"])
        report["sha"] = PR.CHECKOUT_SHAS.get(work, "")
        audit(Path(work), report, save)
        report["status"] = "done"
    except NothingToAudit as exc:
        report.update(status="failed", error=str(exc))
    except Exception as exc:
        errorlog.report("server", "The API boundary audit failed", exc, repo=report["repo"])
        report.update(status="failed", error="The API boundary audit failed. See Logs.")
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
    """Starts one background API boundary audit for `repo`, refusing a second concurrent run."""
    why = PR.checkout_refusal()
    if why:
        errorlog.warn("server", "Reviewer isolation unavailable; no API boundary audit was run", message=why)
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
    """Returns `value` when it names a configured repository, else raises ValueError."""
    if value not in PR.REPOS:
        raise ValueError("Choose a configured repository.")
    return value


def get_route(query):
    """The last API boundary audit report for the requested repository."""
    try:
        repo = configured_repo((urllib.parse.parse_qs(query or "").get("repo") or [""])[0])
    except ValueError as exc:
        return 400, {"error": str(exc)}
    return 200, {"report": load(repo)}


def post_route(body):
    """Starts an API boundary audit for the requested repository and folder and returns its running report."""
    repo, scope = configured_repo(body.get("repo")), body.get("scope") or ""
    if not isinstance(scope, str) or len(scope) > 300:
        raise ValueError("The folder must be a path in the repository.")
    start(repo, clean_path(scope.strip()).strip("/"), body.get("_user") or "")
    return 200, {"report": load(repo)}


ROUTES = {"/review/api/boundary-audit": get_route}
POST_ROUTES = {"/review/api/boundary-audit": post_route}
