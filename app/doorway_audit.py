"""Whole-repository Doorway audit and shared-checkout fast-audit batch runner. pr_review sets PR."""
import json
import re
import sys
import threading
import time
import urllib.parse
from pathlib import Path

import api_boundary_audit
import codegraph_builds
import doorway_guard
import errorlog
import fo4ide_boundary_audit
import oneoff_audit
import radicle_audit
import spaghetti_audit
from goals import clean_path

PR = None
MAX_FILE_BYTES = 1_000_000
MAX_VIOLATIONS = 500
BUSY = "Another doorway audit is running. Try again when it finishes."
BATCH_BUSY = "A fast-audit batch is already running. Try again when it finishes."
STOPPED = "The doorway audit stopped before it finished. Run it again."
NOTHING_FOUND = "No C# product files were found there, so nothing was checked."
SKIP_FOLDERS = re.compile(r"(^|/)(\.[^/]*|thirdparty|bin|obj)/", re.I)
LOCK = threading.Lock()
RUNNING = set()
BATCH_LOCK = threading.Lock()
BATCH_RUNNING = set()


class NothingToAudit(ValueError):
    """The chosen folder cannot be audited; the message is shown to the user."""


def audit(root, report, save):
    """Scans every C# product file under the report scope for doorway bypasses and saves the report."""
    root = Path(root).resolve()
    base = (root / (report.get("scope") or "")).resolve()
    if base != root and root not in base.parents or not base.exists():
        raise NothingToAudit("That folder is not in the repository.")
    config = doorway_guard.load_local_config(root)
    skip = config.get("skipPaths") or ()
    big_files = 0
    scanned = []
    for file in sorted(base.rglob("*")) if base.is_dir() else [base]:
        try:
            path = file.relative_to(root).as_posix()
        except ValueError:
            continue
        if SKIP_FOLDERS.search(path) or not doorway_guard.product(path, skip=skip) or file.is_symlink() or not file.is_file():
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
        for violation in doorway_guard.scan_lines(path, numbered, config=config, full_text=body):
            key = (violation["path"], violation["line"], violation["category"])
            if key in seen:
                continue
            seen.add(key)
            if len(findings) >= MAX_VIOLATIONS:
                truncated = True
                continue
            findings.append(violation)
    findings.sort(key=lambda v: (v["path"], v["line"], v["category"]))
    report.update(files_scanned=len(scanned), bigFiles=big_files,
                  by_category={cat: sum(1 for v in findings if v["category"] == cat) for cat in doorway_guard.CATEGORIES},
                  findings=findings, truncated=bool(truncated or len(findings) >= MAX_VIOLATIONS))
    save(report)


def report_file(repo):
    """The per-repository doorway report path under PR.DATA."""
    return PR.DATA / "doorway-audit" / (repo.replace("/", "__") + ".json")


def load(repo):
    """The saved doorway report for `repo`, or None; a dead running report reads as failed."""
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
    """Writes `report` to its per-repository file."""
    file = report_file(report["repo"])
    file.parent.mkdir(parents=True, exist_ok=True)
    PR.write_json(file, report)


def run(report):
    """Checks out the repository, runs the doorway audit, and cleans up."""
    work = None
    try:
        work = codegraph_builds.check_out(report["repo"])
        report["sha"] = PR.CHECKOUT_SHAS.get(work, "")
        audit(Path(work), report, save)
        report["status"] = "done"
    except NothingToAudit as exc:
        report.update(status="failed", error=str(exc))
    except Exception as exc:
        errorlog.report("server", "The doorway audit failed", exc, repo=report["repo"])
        report.update(status="failed", error="The doorway audit failed. See Logs.")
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
    """Starts one background doorway audit for `repo`."""
    why = PR.checkout_refusal()
    if why:
        errorlog.warn("server", "Reviewer isolation unavailable; no doorway audit was run", message=why)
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


def _run_all_worker(repo, scope, user, reports):
    work = None
    modules = [
        ("radicle", radicle_audit),
        ("doorways", sys.modules[__name__]),
        ("fo4ide", fo4ide_boundary_audit),
        ("boundaries", api_boundary_audit),
        ("spaghetti", spaghetti_audit),
    ]
    try:
        work = codegraph_builds.check_out(repo)
        sha = PR.CHECKOUT_SHAS.get(work, "")
        for key, mod in modules:
            rep = reports[key]
            rep["sha"] = sha
            try:
                mod.audit(Path(work), rep, mod.save)
                rep["status"] = "done"
            except mod.NothingToAudit as exc:
                rep.update(status="failed", error=str(exc))
            except Exception as exc:
                errorlog.report("server", f"Batch {key} audit failed", exc, repo=repo)
                rep.update(status="failed", error=f"The {key} audit failed. See Logs.")
            finally:
                rep["finished"] = int(time.time())
                mod.save(rep)
                with mod.LOCK:
                    mod.RUNNING.discard(repo)
    except Exception as exc:
        errorlog.report("server", "Batch fast-audit checkout failed", exc, repo=repo)
        for key, mod in modules:
            rep = reports[key]
            if rep.get("status") == "running":
                rep.update(status="failed", error="Could not check out the repository. See Logs.", finished=int(time.time()))
                mod.save(rep)
            with mod.LOCK:
                mod.RUNNING.discard(repo)
    finally:
        if work is not None:
            codegraph_builds.release(work)
        with BATCH_LOCK:
            BATCH_RUNNING.clear()


def start_all_fast(repo, scope, user):
    """Runs all four fast audits on a single shared repository checkout."""
    why = PR.checkout_refusal()
    if why:
        raise PR.Missing(codegraph_builds.NO_ISOLATION)
    modules = [
        ("radicle", radicle_audit),
        ("doorways", sys.modules[__name__]),
        ("fo4ide", fo4ide_boundary_audit),
        ("boundaries", api_boundary_audit),
        ("spaghetti", spaghetti_audit),
    ]
    with BATCH_LOCK:
        if BATCH_RUNNING:
            raise PR.Busy(BATCH_BUSY)
        for _, mod in modules:
            with mod.LOCK:
                if mod.RUNNING:
                    raise PR.Busy(BATCH_BUSY)
        BATCH_RUNNING.add(repo)
        now = int(time.time())
        reports = {}
        for key, mod in modules:
            with mod.LOCK:
                mod.RUNNING.add(repo)
            rep = {"repo": repo, "scope": scope, "user": user, "status": "running", "error": "", "sha": "", "started": now, "findings": []}
            mod.save(rep)
            reports[key] = rep
    threading.Thread(target=_run_all_worker, args=(repo, scope, user, reports), daemon=True).start()
    return reports


def configured_repo(value):
    """Returns `value` when it names a configured repository, else raises ValueError."""
    if value not in PR.REPOS:
        raise ValueError("Choose a configured repository.")
    return value


def get_route(query):
    """GET /review/api/doorway-audit?repo=..."""
    params = urllib.parse.parse_qs(query)
    try:
        repo = configured_repo((params.get("repo") or [""])[0])
    except ValueError as exc:
        return 400, {"error": str(exc)}
    return 200, {"report": load(repo)}


def post_route(body):
    """Starts a doorway audit for the requested repository and folder and returns its running report."""
    repo, scope = configured_repo(body.get("repo") or ""), body.get("scope") or ""
    if not isinstance(scope, str) or len(scope) > 300:
        raise ValueError("The folder must be a path in the repository.")
    start(repo, clean_path(scope.strip()).strip("/") if scope.strip() else "", body.get("_user") or "")
    return 200, {"report": load(repo)}


def run_all_route(body):
    """Starts all four fast audits on one shared checkout and returns their running reports."""
    repo, scope = configured_repo(body.get("repo") or ""), body.get("scope") or ""
    if not isinstance(scope, str) or len(scope) > 300:
        raise ValueError("The folder must be a path in the repository.")
    reports = start_all_fast(repo, clean_path(scope.strip()).strip("/") if scope.strip() else "", body.get("_user") or "")
    return 200, {"reports": reports}


def _md_cell(text):
    return str(text or "").replace("\r", " ").replace("\n", " ").replace("|", "\\|").strip()


def _audit_suites():
    return (
        ("radicle", "Radicle real data", radicle_audit, "Replace with"),
        ("doorways", "Doorways", sys.modules[__name__], "Route through"),
        ("fo4ide", "FO4IDE Boundary", fo4ide_boundary_audit, "Move to Radicle"),
        ("boundaries", "Wrapper / API boundaries", api_boundary_audit, "Use instead"),
        ("spaghetti", "Spaghetti & coupling", spaghetti_audit, "Refactor"),
        ("oneoff", "One-off fixes", oneoff_audit, "Guidance"),
    )


def _format_finding(suite_id, f):
    if suite_id == "oneoff":
        return "one-off", f"{json.dumps(f.get('value'))} — {f.get('reason') or ''}".strip(" —"), ""
    return str(f.get("category") or suite_id), str(f.get("explanation") or f.get("reason") or ""), str(f.get("replacement") or "")


def render_markdown(repo, suite="all", cat="all", q=""):
    """Renders one audit suite or all five suites for `repo` as GitHub-Flavored Markdown."""
    suites = _audit_suites()
    by_id = {sid: item for sid, *item in suites}
    chosen = suites if suite == "all" else ([(suite, *by_id[suite])] if suite in by_id else None)
    if not chosen:
        raise ValueError("Unknown audit suite.")
    needle = str(q or "").strip().lower()
    cat_filter = str(cat or "all").strip()
    heading = f"# Repository Audit Report — {repo}" if suite == "all" else f"# {chosen[0][1]} Audit — {repo}"
    lines = [heading, "", f"- **Repository:** `{repo}`"]
    if cat_filter and cat_filter != "all":
        lines.append(f"- **Category filter:** `{cat_filter}`")
    if needle:
        lines.append(f"- **Search filter:** `{needle}`")
    lines.append("")
    for sid, title, mod, fix_label in chosen:
        rep = mod.load(repo)
        if suite == "all":
            lines.append(f"## {title}")
            lines.append("")
        if not rep:
            lines.append(f"_No {title.lower()} report saved yet for `{repo}`._")
            lines.append("")
            continue
        all_findings = list(rep.get("findings") or ())
        shown = []
        cats = {}
        for f in all_findings:
            c, exp, fix = _format_finding(sid, f)
            cats[c] = cats.get(c, 0) + 1
            if cat_filter and cat_filter != "all" and c != cat_filter:
                continue
            hay = f"{f.get('path')}:{f.get('line')} {c} {exp} {fix}".lower()
            if needle and needle not in hay:
                continue
            shown.append((f, c, exp, fix))
        sha = str(rep.get("sha") or "")[:12] or "—"
        scope = rep.get("scope") or "Whole repository"
        scanned = rep.get("files_scanned") if rep.get("files_scanned") is not None else (f"{rep.get('read')}/{rep.get('literals')}" if rep.get("read") is not None else "—")
        lines.append(f"- **Status:** {rep.get('status') or 'unknown'} | **Findings:** {len(shown)} (of {len(all_findings)}) | **Scanned:** {scanned} | **Scope:** `{scope}` | **Commit:** `{sha}`")
        if rep.get("error"):
            lines.append(f"- **Error:** {rep['error']}")
        lines.append("")
        if cats:
            lines.append("| Category | Count |")
            lines.append("| :--- | ---: |")
            for cname, count in sorted(cats.items(), key=lambda kv: (-kv[1], kv[0])):
                lines.append(f"| `{_md_cell(cname)}` | {count} |")
            lines.append("")
        if not shown:
            lines.append("_No matching findings._")
            lines.append("")
            continue
        lines.append(f"| Location | Category | Finding | {_md_cell(fix_label)} |")
        lines.append("| :--- | :--- | :--- | :--- |")
        for f, c, exp, fix in shown:
            loc = f"`{_md_cell(f.get('path'))}:{f.get('line')}`"
            lines.append(f"| {loc} | `{_md_cell(c)}` | {_md_cell(exp)} | {_md_cell(fix or '—')} |")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def export_route(query):
    """GET /review/api/audits/export?repo=...&suite=..."""
    params = {k: v[0] for k, v in urllib.parse.parse_qs(query or "", keep_blank_values=True).items()}
    try:
        repo = configured_repo((params.get("repo") or "").strip())
        suite = (params.get("suite") or "all").strip().lower()
        md = render_markdown(repo, suite=suite, cat=params.get("cat") or "all", q=params.get("q") or "")
    except ValueError as exc:
        return 400, {"error": str(exc)}
    return 200, {"markdown": md, "repo": repo, "suite": suite}


ROUTES = {"/review/api/doorway-audit": get_route, "/review/api/audits/export": export_route}
POST_ROUTES = {"/review/api/doorway-audit": post_route, "/review/api/audits/run-all": run_all_route}
