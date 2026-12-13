"""Whole-folder Radicle data audit: scans every product C# file under a folder for raw Fallout 4 file reads, hardcoded Fallout 4 rules, string-matched data and unwired parity systems. pr_review sets PR."""
import json
import re
import threading
import time
import urllib.parse
from pathlib import Path

import codegraph_builds
import errorlog
import radicle_guard
from goals import clean_path

PR = None
MAX_FILE_BYTES = 1_000_000
MAX_VIOLATIONS = 500
BUSY = "Another Radicle data audit is running. Try again when it finishes."
STOPPED = "The Radicle data audit stopped before it finished. Run it again."
NOTHING_FOUND = "No C# product files were found there, so nothing was checked."
SKIP_FOLDERS = re.compile(r"(^|/)(\.[^/]*|thirdparty|bin|obj)/", re.I)
LOCK = threading.Lock()
RUNNING = set()


class NothingToAudit(ValueError):
    """The chosen folder cannot be audited; the message is shown to the user."""


def audit(root, report, save):
    """Fills `report` with the Radicle Data Guard findings for every product C# file under the report scope and saves it."""
    root = Path(root).resolve()
    base = (root / (report.get("scope") or "")).resolve()
    if base != root and root not in base.parents or not base.exists():
        raise NothingToAudit("That folder is not in the repository.")
    big_files = 0
    scanned = []
    for file in sorted(base.rglob("*")) if base.is_dir() else [base]:
        try:
            path = file.relative_to(root).as_posix()
        except ValueError:
            continue
        if SKIP_FOLDERS.search(path) or not radicle_guard.product(path) or file.is_symlink() or not file.is_file():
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
    bodies = {path: text for path, text in scanned}
    findings = []
    seen = set()
    truncated = False

    def add(violation):
        """Adds one deduplicated finding, capping the list at MAX_VIOLATIONS."""
        nonlocal truncated
        key = (violation["path"], violation["line"], violation["category"])
        if key in seen:
            return
        seen.add(key)
        if len(findings) >= MAX_VIOLATIONS:
            truncated = True
            return
        findings.append(violation)

    for path, body in scanned:
        low = path.lower()
        in_opencw = low.startswith("opencw/") or "/opencw/" in low
        file_has_loader = bool(radicle_guard.RADICLE_LOADER_RE.search(body))
        lines = body.splitlines()
        visual_lines = radicle_guard._visual_id_lines(body)
        fo4_vars = set()
        for line in lines:
            m = re.search(r"\b([A-Za-z_]\w*)\s*=\s*(?:\"[^\"]*\"|[^;]*?(?:Fallout|fallout))", line)
            if m and (radicle_guard.FO4_EXT_RE.search(line) or radicle_guard.FO4_HINT_RE.search(line)):
                fo4_vars.add(m.group(1))
        for number, line in enumerate(lines, 1):
            code, _strings, bare = radicle_guard.split_line(line, path)
            if in_opencw:
                api = radicle_guard._direct_hit(code, line, fo4_vars)
                if api:
                    add(radicle_guard._violation(path, number, "direct-file-read",
                                                 f"opens/parses raw Fallout 4 game files directly via {api} instead of reading records through Radicle.Interop",
                                                 "Radicle.Interop (GetRecord/TryGetGameSetting/TryGetGlobal) for every .esm/.esp/.esl/.ba2 record"))
                    continue
            lit = radicle_guard._string_hit(code, line)
            if lit is not None:
                add(radicle_guard._violation(path, number, "string-matched-data",
                                             f"string-matches Fallout 4 data by name/id ({lit!r}) instead of its record fields",
                                             "KYWD keywords, record flags and GMST/GLOB values via Radicle.Interop (KYWD, ALCH, SPEL, MGEF, AVIF, PERK as applicable)"))
                continue
            if radicle_guard.SET_STAGE_RE.search(code) and radicle_guard.QUEST_CONTEXT_RE.search(line):
                add(radicle_guard._violation(path, number, "string-matched-data",
                                             "hardcodes a quest stage shortcut instead of the quest record's real stage/flag data",
                                             "KYWD keywords, record flags and GLOB/GMST values via Radicle.Interop"))
                continue
            if radicle_guard.FORMID_HEX_RE.search(code) and radicle_guard.QUEST_CONTEXT_RE.search(line):
                add(radicle_guard._violation(path, number, "string-matched-data",
                                             "hardcodes a quest-only FormID instead of resolving the record through Radicle",
                                             "Radicle.Interop record lookup by editor id / KYWD keyword (KYWD, GLOB, GMST via Radicle.Interop)"))
                continue
            hit = radicle_guard._hardcoded_hit(code, bare, line, file_has_loader, path=path, in_visual_id_type=(number in visual_lines))
            if hit and not radicle_guard._is_fallback(line, code, file_has_loader):
                add(radicle_guard._violation(path, number, "hardcoded-fo4-rules", hit[0], hit[1]))
        area = radicle_guard._area_of(path, body)
        if area and not file_has_loader:
            decls = [(radicle_guard.CLASS_DECL_RE.search(line).group(1), number) for number, line in enumerate(lines, 1) if radicle_guard.CLASS_DECL_RE.search(line)]
            candidates = [(name, number) for name, number in decls if radicle_guard.SYSTEM_NAME_RE.search(name)]
            claims_gameplay = bool(radicle_guard.PARITY_RE.search(body)) or area in ("combat", "simulation")
            if candidates and claims_gameplay:
                for name, number in candidates:
                    if not radicle_guard._has_live_caller(name, path, list(bodies.items()), work=root):
                        add(radicle_guard._violation(path, number, "unwired-parity",
                                                     f"new {area} system {name} claims Fallout 4/gameplay behaviour but never references Radicle.Interop and has no live caller in opencw/scripts/",
                                                     "Radicle.Interop record access (GMST, GLOB, KYWD, SPEL, MGEF, ALCH, BPTD, PROJ, EXPL, AVIF, PERK, WEAP, ARMO) driven by a live caller in opencw/scripts/"))
    findings.sort(key=lambda v: (v["path"], v["line"], v["category"]))
    report.update(files_scanned=len(scanned), bigFiles=big_files,
                  by_category={cat: sum(1 for v in findings if v["category"] == cat) for cat in radicle_guard.CATEGORIES},
                  findings=findings, truncated=bool(truncated or len(findings) >= MAX_VIOLATIONS))
    save(report)


def report_file(repo):
    """The per-repository report file path under PR.DATA."""
    return PR.DATA / "radicle-audit" / (repo.replace("/", "__") + ".json")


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
        errorlog.report("server", "The Radicle data audit failed", exc, repo=report["repo"])
        report.update(status="failed", error="The Radicle data audit failed. See Logs.")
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
    """Starts one background Radicle data audit for `repo`, refusing a second concurrent run."""
    why = PR.checkout_refusal()
    if why:
        errorlog.warn("server", "Reviewer isolation unavailable; no Radicle data audit was run", message=why)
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
    """The last Radicle data audit report for the requested repository."""
    try:
        repo = configured_repo((urllib.parse.parse_qs(query or "").get("repo") or [""])[0])
    except ValueError as exc:
        return 400, {"error": str(exc)}
    return 200, {"report": load(repo)}


def post_route(body):
    """Starts a Radicle data audit for the requested repository and folder and returns its running report."""
    repo, scope = configured_repo(body.get("repo")), body.get("scope") or ""
    if not isinstance(scope, str) or len(scope) > 300:
        raise ValueError("The folder must be a path in the repository.")
    start(repo, clean_path(scope.strip()).strip("/"), body.get("_user") or "")
    return 200, {"report": load(repo)}


ROUTES = {"/review/api/radicle-audit": get_route}
POST_ROUTES = {"/review/api/radicle-audit": post_route}
