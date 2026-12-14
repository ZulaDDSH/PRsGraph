"""Whole-repository Dead Code & Bloat Audit: orphan files, commented-out code, dead-code suppressions, duplicate blocks, leftover stubs, and trivial files. pr_review sets PR."""
import hashlib
import json
import re
import threading
import time
import urllib.parse
from pathlib import Path

import codegraph_builds
import errorlog
from goals import clean_path
from one_off_scan import split_line

PR = None
MAX_FILE_BYTES = 1_000_000
MAX_VIOLATIONS = 500
BUSY = "Another dead code & bloat audit is running. Try again when it finishes."
STOPPED = "The dead code & bloat audit stopped before it finished. Run it again."
NOTHING_FOUND = "No production source files were found there, so nothing was checked."
CATEGORIES = (
    "orphan-file",
    "commented-out-code",
    "dead-suppression",
    "duplicate-block",
    "unfinished-stub",
    "empty-or-trivial-file",
)
EXTENSIONS = (".cs", ".rs", ".cpp", ".cc", ".cxx", ".h", ".hpp", ".ts", ".tsx", ".js", ".jsx", ".py", ".gd")
REF_EXTENSIONS = EXTENSIONS + (
    ".csproj", ".sln", ".tscn", ".tres", ".godot", ".cfg", ".ini",
    ".ps1", ".sh", ".bat", ".cmd", ".json", ".toml", ".cmake", ".txt", ".yml", ".yaml", ".html",
)
SKIP_FOLDERS = re.compile(
    r"(^|/)(\.[^/]*|tests?|__tests__|fixtures?|mocks?|thirdparty|third_party|vendor|node_modules|bin|obj|dist|build|generated|target|screenshots)/",
    re.I,
)
SKIP_NAME_RE = re.compile(
    r"(?:Tests?|Spec)\.[^.]+$|(?:^|/)test_[^/]*$|_tests?\.rs$|\.(?:test|spec)\.[jt]sx?$"
    r"|[^/]*\.(?:g\.cs|designer\.[^.]+|min\.[^.]+)$",
    re.I,
)
ENTRYPOINT_NAMES = {
    "main", "lib", "mod", "build", "index", "app", "program", "assemblyinfo", "globalusings",
    "__init__", "__main__", "vite.config", "eslint.config", "postcss.config", "tailwind.config",
}
ENTRYPOINT_SUFFIX_RE = re.compile(r"(?:Main|Host|Program|Entry|Startup|Bootstrap|Plugin|Module)$", re.I)

COMMENT_LINE_RE = re.compile(r"^\s*(?://(?!/)|#(?!\[|include|pragma|define|if|else|endif|region|endregion)|--)\s?(.*)$")
CODE_LIKE_RE = re.compile(r"[;{}]|=>|\b(?:if|for|while|return|fn|def|class|struct|pub|public|private|const|let|var|void|match)\b")
DEAD_SUPPRESSION_RE = re.compile(
    r"#\s*\[\s*allow\s*\([^)]*\b(?:dead_code|unused|unused_variables|unused_imports|unused_mut)\b"
    r"|#\s*pragma\s+warning\s+disable\b[^\n]*\b(?:CS0168|CS0169|CS0219|CS0414|IDE0051|IDE0052)\b"
    r"|eslint-disable(?:-next-line)?[^\n]*\bno-unused-vars\b"
    r"|#\s*noqa:\s*F401\b",
    re.I,
)
STUB_RE = re.compile(
    r"\b(?:todo|unimplemented)!\s*\("
    r"|\bthrow\s+new\s+NotImplementedException\s*\("
    r"|\braise\s+NotImplementedError\b",
)
PLACEHOLDER_STR_RE = re.compile(r"\b(?:coming\s+soon|not\s+implemented\s+yet|placeholder\s+(?:ui|screen|panel|view|page|widget))\b", re.I)
DECL_TYPE_RE = re.compile(r"\b(?:class|struct|enum|interface|record|trait)\s+([A-Za-z_]\w{2,})\b")
AUTO_LOADED_RE = re.compile(
    r"\[\s*(?:ModuleInitializer|RuntimeInitializeOnLoadMethod|Tool|GlobalClass)\b"
    r"|:\s*(?:[A-Za-z0-9_.,\s]*,\s*)?(?:EditorPlugin|I[A-Z]\w*Tool|I[A-Z]\w*Plugin|IHostedService)\b",
)

COMMENT_BLOCK_MIN = 10
DUP_WINDOW = 15
TRIVIAL_MAX_LINES = 3

LOCK = threading.Lock()
RUNNING = set()


class NothingToAudit(ValueError):
    """The chosen folder cannot be audited; the message is shown to the user."""


def _clean(path):
    return clean_path(str(path or "").replace("\\", "/"))


def product(path):
    cleaned = _clean(path)
    low = cleaned.lower()
    if not low.endswith(EXTENSIONS):
        return False
    if SKIP_FOLDERS.search(low):
        return False
    base = low.rsplit("/", 1)[-1]
    if SKIP_NAME_RE.search(low) or base.startswith("test_"):
        return False
    return True


def _hit(path, line, category, explanation, replacement):
    return {
        "path": _clean(path),
        "line": int(line),
        "category": category,
        "explanation": explanation,
        "replacement": replacement,
    }


def _scan_single_file(path, text):
    hits = []
    lines = text.splitlines()
    code_lines = 0
    run_start = 0
    run_code_like = 0
    run_total = 0

    def flush_comment_run():
        nonlocal run_start, run_code_like, run_total
        if run_total >= COMMENT_BLOCK_MIN and run_code_like >= max(5, run_total // 2):
            hits.append(_hit(
                path, run_start, "commented-out-code",
                f"{run_total} consecutive lines of commented-out code",
                "Delete dead commented-out code (git history preserves old implementations)",
            ))
        run_start = run_code_like = run_total = 0

    for idx, raw in enumerate(lines, 1):
        m_com = COMMENT_LINE_RE.match(raw)
        if m_com and not DEAD_SUPPRESSION_RE.search(raw):
            if not run_start:
                run_start = idx
            run_total += 1
            if CODE_LIKE_RE.search(m_com.group(1)):
                run_code_like += 1
        else:
            flush_comment_run()

        if DEAD_SUPPRESSION_RE.search(raw):
            hits.append(_hit(
                path, idx, "dead-suppression",
                "Suppresses dead-code or unused-symbol compiler/linter warnings",
                "Remove the unused code instead of silencing dead-code warnings",
            ))

        code, strings, bare = split_line(raw, path)
        if code.strip():
            code_lines += 1
        if STUB_RE.search(bare):
            hits.append(_hit(
                path, idx, "unfinished-stub",
                "Leftover unfinished stub (`todo!()` / `NotImplementedException` / `NotImplementedError`)",
                "Implement the real behavior or delete the unused stub",
            ))
        else:
            for s in strings:
                m_ph = PLACEHOLDER_STR_RE.search(s)
                if m_ph:
                    hits.append(_hit(
                        path, idx, "unfinished-stub",
                        f"Placeholder UI text ('{m_ph.group(0)}') left in production code",
                        "Replace placeholder copy with the real feature or remove dead UI",
                    ))
                    break
    flush_comment_run()

    stem = path.rsplit("/", 1)[-1].rsplit(".", 1)[0]
    if code_lines <= TRIVIAL_MAX_LINES and stem.lower() not in ENTRYPOINT_NAMES:
        hits.append(_hit(
            path, 1, "empty-or-trivial-file",
            f"Trivial source file with only {code_lines} non-comment code line(s)",
            "Delete this file or merge its contents into a real module",
        ))
    return hits


def _detect_duplicates(scanned):
    buckets = {}
    for path, text in scanned:
        norm = []
        for idx, raw in enumerate(text.splitlines(), 1):
            code, _, _ = split_line(raw, path)
            s = " ".join(code.split())
            if len(s) >= 8 and not s.startswith(("using ", "import ", "from ", "use ", "#include")):
                norm.append((idx, s))
        if len(norm) < DUP_WINDOW:
            continue
        for i in range(0, len(norm) - DUP_WINDOW + 1):
            chunk = "\n".join(x[1] for x in norm[i:i + DUP_WINDOW])
            digest = hashlib.blake2b(chunk.encode("utf-8", errors="ignore"), digest_size=10).hexdigest()
            buckets.setdefault(digest, []).append((path, norm[i][0]))
    hits = []
    reported_pairs = set()
    for locs in buckets.values():
        by_file = {}
        for p, ln in locs:
            by_file.setdefault(p, ln)
        if len(by_file) < 2:
            continue
        files = sorted(by_file.items())
        first_p, first_ln = files[0]
        other_p, other_ln = files[1]
        pair = (first_p, other_p)
        if pair in reported_pairs:
            continue
        reported_pairs.add(pair)
        hits.append(_hit(
            first_p, first_ln, "duplicate-block",
            f"Duplicated {DUP_WINDOW}+ line code block also present in `{other_p}:{other_ln}`",
            f"Extract the shared logic into one helper reused by `{first_p}` and `{other_p}`",
        ))
    return hits


def _detect_orphans(root, scanned):
    if len(scanned) < 2:
        return []
    ref_corpus = []
    for file in sorted(root.rglob("*")):
        if not file.is_file() or file.is_symlink():
            continue
        try:
            rel = file.relative_to(root).as_posix()
        except ValueError:
            continue
        low = rel.lower()
        if not (low.endswith(REF_EXTENSIONS) or low.rsplit("/", 1)[-1] == "cmakelists.txt"):
            continue
        if re.search(r"(^|/)(\.git|\.vs|\.idea|node_modules|bin|obj|dist|build|target|vendor|thirdparty|third_party)/", low):
            continue
        try:
            if file.stat().st_size > MAX_FILE_BYTES:
                continue
            ref_corpus.append((rel, file.read_text(encoding="utf-8", errors="replace")))
        except OSError:
            continue

    token_files = {}
    for rel, body in ref_corpus:
        for tok in set(re.findall(r"[A-Za-z_][A-Za-z0-9_]{2,}", body)):
            token_files.setdefault(tok, set()).add(rel)

    hits = []
    for path, text in scanned:
        base = path.rsplit("/", 1)[-1]
        stem = base.rsplit(".", 1)[0]
        low_stem = stem.lower()
        if len(stem) < 4 or low_stem in ENTRYPOINT_NAMES or ENTRYPOINT_SUFFIX_RE.search(stem):
            continue
        if base.lower().endswith((".h", ".hpp")):
            continue
        if AUTO_LOADED_RE.search(text):
            continue
        symbols = {stem}
        symbols.update(DECL_TYPE_RE.findall(text))
        referenced = False
        for sym in symbols:
            users = token_files.get(sym)
            if users and any(u != path for u in users):
                referenced = True
                break
        if not referenced:
            hits.append(_hit(
                path, 1, "orphan-file",
                f"Production file `{base}` has no references to its name or declared types anywhere else in the repository",
                "Wire it into a live caller or delete it if it is dead/superseded code",
            ))
    return hits


def audit(root, report, save_fn):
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
        if not product(path) or file.is_symlink() or not file.is_file():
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

    raw_findings = []
    for path, body in scanned:
        raw_findings.extend(_scan_single_file(path, body))
    raw_findings.extend(_detect_duplicates(scanned))
    raw_findings.extend(_detect_orphans(root, scanned))

    findings = []
    seen = set()
    truncated = False
    for v in sorted(raw_findings, key=lambda x: (x["path"], x["line"], x["category"])):
        key = (v["path"], v["line"], v["category"])
        if key in seen:
            continue
        seen.add(key)
        if len(findings) >= MAX_VIOLATIONS:
            truncated = True
            continue
        findings.append(v)

    report.update(
        files_scanned=len(scanned),
        bigFiles=big_files,
        by_category={cat: sum(1 for v in findings if v["category"] == cat) for cat in CATEGORIES},
        findings=findings,
        truncated=bool(truncated or len(findings) >= MAX_VIOLATIONS),
    )
    save_fn(report)


def report_file(repo):
    return PR.DATA / "bloat-audit" / (repo.replace("/", "__") + ".json")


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
        errorlog.report("server", "The dead code & bloat audit failed", exc, repo=report["repo"])
        report.update(status="failed", error="The dead code & bloat audit failed. See Logs.")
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
        errorlog.warn("server", "Reviewer isolation unavailable; no dead code & bloat audit was run", message=why)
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
    try:
        repo = configured_repo((urllib.parse.parse_qs(query or "").get("repo") or [""])[0])
    except ValueError as exc:
        return 400, {"error": str(exc)}
    return 200, {"report": load(repo)}


def post_route(body):
    repo, scope = configured_repo(body.get("repo")), body.get("scope") or ""
    if not isinstance(scope, str) or len(scope) > 300:
        raise ValueError("The folder must be a path in the repository.")
    start(repo, clean_path(scope.strip()).strip("/"), body.get("_user") or "")
    return 200, {"report": load(repo)}


ROUTES = {"/review/api/bloat-audit": get_route}
POST_ROUTES = {"/review/api/bloat-audit": post_route}
