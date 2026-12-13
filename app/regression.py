"""PR regression analyzer and commit status gate (`pr-review/regression`).

Detects deterministic regression signals from a pull request's diff and (when available)
its repository's saved CodeGraph blast radius:
  - Deleted test files or deleted/skipped test cases
  - Weakened test assertions
  - Removed or signature-changed public APIs/symbols (cross-referenced with live CodeGraph callers)
  - High-fan-in / cycle-member blast radius from CodeGraph

Provides:
  - `analyze_pr(repo, diff, plan=None)`: structured regression report
  - `format_prompt_block(report)`: compact `<regression_signals>` block for the reviewer prompt
  - `save(...)` / `load(...)`: per-PR persistence under `PR.DATA / "regression"`
  - `status_for(report)` / `publish(...)`: `pr-review/regression` GitHub commit status
"""
import contextlib
import json
import os
import re
import time
import urllib.error
import urllib.parse

import codegraph_health
import codegraph_store
import errorlog
from goals import clean_path

PR = None
STATUS = "pr-review/regression"
PUBLISHED = {}
PROMPT_MAX_CHARS = 1800
PRUNE_DAYS = 60
PRUNE_INTERVAL = 86400
_LAST_PRUNE = 0.0

TEST_FILE_RE = re.compile(
    r"(^|/)(tests?|__tests__|specs?|unit)/|(\.|_)tests?\.[^/]+$|Tests?\.cs$|(^|/)test_[^/]+\.py$",
    re.I,
)
DOCS_OR_ASSET_RE = re.compile(
    r"\.(md|mdx|rst|txt|json|yml|yaml|toml|lock|uid|import|png|jpg|svg|css|scss|html)$",
    re.I,
)

# Test case definitions across Python, C++, C#, JS/TS
TEST_DEF_PATTERNS = (
    re.compile(r"^\s*(?:async\s+)?def\s+(test_[A-Za-z0-9_]+)\s*\("),
    re.compile(r"^\s*(?:TEST_CASE|SCENARIO|TEST|TEST_F|TEST_P)\s*\(\s*\"([^\"]+)\""),
    re.compile(r"^\s*(?:public\s+)?(?:static\s+)?(?:async\s+)?(?:void|Task(?:<[^>]+>)?)\s+([A-Za-z0-9_]*Test[A-Za-z0-9_]*)\s*\("),
    re.compile(r"^\s*(?:it|test)\s*\(\s*['\"`]([^'\"`]+)['\"`]"),
)

# Newly added skip / disable markers in test files
TEST_SKIP_RE = re.compile(
    r"@unittest\.skip|@pytest\.mark\.skip|pytest\.skip\(|\bSkip\s*=\s*[\"']|\[Ignore\b|\[Skip\b|"
    r"\b(?:it|test|describe)\.skip\s*\(|\bx(?:it|test|describe)\s*\(|\bDISABLED_[A-Za-z0-9_]+",
)

ASSERT_RE = re.compile(
    r"\b(?:assert\w*|Assert\.[A-Za-z]+|REQUIRE|CHECK|EXPECT_[A-Z]+|ASSERT_[A-Z]+|expect\s*\()",
)

# Public / exported symbol declarations across Python, C#, JS/TS, C/C++
PUBLIC_SYM_PATTERNS = (
    # Python top-level def/class (not leading underscore)
    re.compile(r"^(?:async\s+)?def\s+([A-Za-z][A-Za-z0-9_]*)\s*(\([^)]*\))"),
    re.compile(r"^class\s+([A-Za-z][A-Za-z0-9_]*)\b([^\n:]*)"),
    # C# public/protected/internal types & methods
    re.compile(
        r"^\s*public\s+(?:(?:static|virtual|override|abstract|sealed|readonly|partial|async|extern|new)\s+)*"
        r"(?:class|struct|interface|enum|record|[A-Za-z_][A-Za-z0-9_<>,?.\[\]]*)\s+"
        r"([A-Za-z_][A-Za-z0-9_]*)\s*(\([^)]*\))?"
    ),
    # JS/TS export function/class/const
    re.compile(r"^\s*export\s+(?:default\s+)?(?:async\s+)?(?:function|class|interface|type)\s+([A-Za-z_][A-Za-z0-9_]*)\s*(\([^)]*\))?"),
    # C/C++ header declarations (simple function signatures)
    re.compile(r"^\s*(?:virtual\s+|static\s+|inline\s+|extern\s+)*(?:const\s+)?[A-Za-z_][A-Za-z0-9_:<>]*[\s*&]+([A-Za-z_][A-Za-z0-9_]*)\s*(\([^;{}]*\))\s*(?:const\s*)?;"),
)

REGRESSION_FINDING_RE = re.compile(
    r"\b(regress\w*|broken caller|breaks? caller|breaking change|backwards? compat|deleted test|removed test|signature mismatch)\b",
    re.I,
)


def _norm_path(p):
    return clean_path(p)


def _extract_test_name(line):
    for pat in TEST_DEF_PATTERNS:
        m = pat.search(line)
        if m:
            return m.group(1).strip()
    return None


def _extract_public_sym(path, line):
    low = path.lower()
    if low.endswith(".py"):
        pats = PUBLIC_SYM_PATTERNS[:2]
    elif low.endswith(".cs"):
        pats = (PUBLIC_SYM_PATTERNS[2],)
    elif low.endswith((".js", ".ts", ".jsx", ".tsx", ".mjs")):
        pats = (PUBLIC_SYM_PATTERNS[3],)
    elif low.endswith((".h", ".hpp", ".hh", ".hxx")):
        pats = (PUBLIC_SYM_PATTERNS[4],)
    else:
        return None
    for pat in pats:
        m = pat.match(line)
        if m:
            name = m.group(1)
            sig = (m.group(2) or "").strip() if m.lastindex and m.lastindex >= 2 else ""
            if name and len(name) >= 3 and name not in ("if", "for", "while", "switch", "return", "catch", "using", "new"):
                return name, re.sub(r"\s+", " ", sig)
    return None


def analyze_diff(diff):
    """Parse a unified git diff and extract deterministic regression signals."""
    removed_tests = []
    skipped_tests = []
    weakened_tests = []
    changed_apis = []
    changed_files = []
    file_net_lines = {}

    if not diff:
        return {
            "changed_files": changed_files,
            "removed_tests": removed_tests,
            "skipped_tests": skipped_tests,
            "weakened_tests": weakened_tests,
            "changed_apis": changed_apis,
            "file_net_lines": file_net_lines,
        }

    # Split diff by file header
    file_blocks = re.split(r"(?m)^(?=diff --git )", str(diff))
    all_added_test_names = set()
    all_added_syms = set()
    pending_removed_tests = []
    pending_removed_apis = []

    for block in file_blocks:
        if not block.startswith("diff --git "):
            continue
        lines = block.splitlines()
        m = re.match(r"^diff --git a/(.+?) b/(.+)$", lines[0])
        if not m:
            continue
        old_path, new_path = _norm_path(m.group(1)), _norm_path(m.group(2))
        path = new_path if new_path != "/dev/null" else old_path
        is_deleted_file = any(l.startswith("deleted file mode ") or l == "+++ /dev/null" for l in lines[:8])
        changed_files.append(path)

        if DOCS_OR_ASSET_RE.search(path):
            continue

        is_test = bool(TEST_FILE_RE.search(path))
        if is_test and is_deleted_file:
            removed_tests.append({"file": path, "symbol": "(entire test file)", "kind": "deleted_file"})
            continue

        rem_tests_in_file = []
        add_tests_in_file = set()
        active_add_tests_in_file = set()
        prev_plus_skipped = False
        rem_asserts = 0
        add_asserts = 0
        rem_syms = {}
        add_syms = {}
        added_code_lines = 0
        removed_code_lines = 0

        for raw in lines[1:]:
            if raw.startswith("+++ ") or raw.startswith("--- ") or raw.startswith("@@"):
                prev_plus_skipped = False
                continue
            if raw.startswith("-"):
                prev_plus_skipped = False
                removed_code_lines += 1
                body = raw[1:]
                if is_test:
                    tn = _extract_test_name(body)
                    if tn:
                        rem_tests_in_file.append(tn)
                    if ASSERT_RE.search(body):
                        rem_asserts += 1
                else:
                    sym = _extract_public_sym(path, body)
                    if sym:
                        rem_syms.setdefault(sym[0], sym[1])
            elif raw.startswith("+"):
                added_code_lines += 1
                body = raw[1:]
                if is_test:
                    is_skip_line = bool(TEST_SKIP_RE.search(body) and not body.lstrip().startswith(("//", "#", "*")))
                    if is_skip_line:
                        skipped_tests.append({"file": path, "line": body.strip()[:120]})
                    tn = _extract_test_name(body)
                    if tn:
                        add_tests_in_file.add(tn)
                        all_added_test_names.add(tn)
                        if not prev_plus_skipped and not is_skip_line:
                            active_add_tests_in_file.add(tn)
                        prev_plus_skipped = False
                    elif is_skip_line:
                        prev_plus_skipped = True
                    elif body.strip() and not body.lstrip().startswith(("@", "[")):
                        prev_plus_skipped = False
                    if ASSERT_RE.search(body):
                        add_asserts += 1
                else:
                    sym = _extract_public_sym(path, body)
                    if sym:
                        add_syms.setdefault(sym[0], sym[1])
                        all_added_syms.add(sym[0])
            else:
                prev_plus_skipped = False

        if not is_test:
            file_net_lines[path] = added_code_lines - removed_code_lines
        if is_test:
            unmatched_removed = [tn for tn in rem_tests_in_file if tn not in add_tests_in_file]
            unmatched_added = [tn for tn in active_add_tests_in_file if tn not in rem_tests_in_file]
            # If tests were renamed or replaced in-place by active (non-skipped) tests in the same file,
            # do not flag them as deleted without replacement; only flag the net deficit.
            net_deficit = max(0, len(unmatched_removed) - len(unmatched_added))
            for tn in unmatched_removed[:net_deficit]:
                pending_removed_tests.append({"file": path, "symbol": tn, "kind": "deleted_test"})
            if rem_asserts >= 3 and add_asserts * 2 < rem_asserts:
                weakened_tests.append({"file": path, "removed": rem_asserts, "added": add_asserts})
        else:
            for name, old_sig in rem_syms.items():
                if name not in add_syms:
                    pending_removed_apis.append({"file": path, "symbol": name, "kind": "removed", "old_sig": old_sig[:100]})
                elif old_sig and add_syms[name] and old_sig != add_syms[name]:
                    changed_apis.append({
                        "file": path,
                        "symbol": name,
                        "kind": "signature_changed",
                        "old_sig": old_sig[:100],
                        "new_sig": add_syms[name][:100],
                    })

    # Exclude tests and public APIs that were simply moved/extracted to another file in the same PR
    for item in pending_removed_tests:
        if item["symbol"] not in all_added_test_names:
            removed_tests.append(item)
    for item in pending_removed_apis:
        if item["symbol"] not in all_added_syms:
            changed_apis.append(item)

    return {
        "changed_files": changed_files,
        "removed_tests": removed_tests[:30],
        "skipped_tests": skipped_tests[:20],
        "weakened_tests": weakened_tests[:20],
        "changed_apis": changed_apis[:40],
        "file_net_lines": file_net_lines,
    }


def _load_repo_summary(repo, pr_mod=None):
    pr_obj = pr_mod or PR
    if not pr_obj or not repo:
        return None
    candidates = []
    try:
        rf = codegraph_store.filename(pr_obj, repo)
        if rf.is_file():
            candidates.append(rf)
    except Exception:
        pass
    try:
        sf_dir = codegraph_store.saved_folder(pr_obj)
        if sf_dir.is_dir():
            for p in sorted(sf_dir.glob("*.db"), key=lambda x: x.stat().st_mtime, reverse=True):
                try:
                    with contextlib.closing(codegraph_store.open_graph(p)) as db:
                        row = db.execute("SELECT meta FROM saved_graph_origin LIMIT 1").fetchone()
                        meta = json.loads(row[0]) if row and row[0] else {}
                    if str(meta.get("name") or "").lower() == str(repo).lower():
                        candidates.append(p)
                        break
                except Exception:
                    continue
    except Exception:
        pass
    for db_path in candidates:
        try:
            with contextlib.closing(codegraph_store.open_graph(db_path)) as db:
                return codegraph_store.load_file_summary(db)
        except Exception:
            continue
    return None


def analyze_pr(repo, diff, plan=None, summary=None, pr_mod=None):
    """Run full regression analysis (diff signals + CodeGraph blast radius) for a PR."""
    signals = analyze_diff(diff)
    changed_files = signals["changed_files"]
    if not changed_files and plan and isinstance(plan.get("files"), list):
        changed_files = [_norm_path(f[0]) for f in plan["files"] if f]
    changed_set = set(changed_files)

    if summary is None:
        summary = _load_repo_summary(repo, pr_mod=pr_mod)

    blast = None
    external_callers_by_file = {}
    if summary and changed_files:
        try:
            audit = codegraph_store.audit_from_summary(summary, limit=25)
            blast = codegraph_health.analyze_pr_blast_radius(summary, changed_files, audit_dict=audit)
            for sf, tf, kind, cnt in summary.get("file_edges") or ():
                nsf, ntf = _norm_path(sf), _norm_path(tf)
                if ntf in changed_set and nsf not in changed_set:
                    external_callers_by_file.setdefault(ntf, set()).add(nsf)
        except Exception as exc:
            errorlog.warn("regression", "CodeGraph blast radius analysis failed", exc, repo=repo)
            blast = None

    blocking_reasons = []
    advisory_reasons = []
    flags = []
    score = 0

    if signals["removed_tests"]:
        n = len(signals["removed_tests"])
        sample = ", ".join(f"{os.path.basename(t['file'])}:{t['symbol']}" for t in signals["removed_tests"][:2])
        msg = f"{n} test{'s' if n != 1 else ''} deleted without replacement ({sample})"
        blocking_reasons.append(msg)
        flags.append(msg)
        score += min(45, 25 + n * 5)

    if signals["skipped_tests"]:
        n = len(signals["skipped_tests"])
        sample = ", ".join(f"{os.path.basename(t['file'])} ({t['line'][:40]})" for t in signals["skipped_tests"][:2])
        msg = f"{n} newly skipped/disabled test{'s' if n != 1 else ''}: {sample}"
        blocking_reasons.append(msg)
        flags.append(msg)
        score += min(35, 20 + n * 5)

    if signals["weakened_tests"]:
        n = len(signals["weakened_tests"])
        msg = f"assertions reduced in {n} test file{'s' if n != 1 else ''}"
        advisory_reasons.append(msg)
        flags.append(msg)
        score += min(20, n * 10)

    # Check removed public APIs against live external callers in CodeGraph
    removed_with_callers = []
    sig_changed_with_callers = []
    for api in signals["changed_apis"]:
        callers = sorted(external_callers_by_file.get(api["file"], ()))
        if callers:
            entry = dict(api, external_callers=callers[:6], external_caller_count=len(callers))
            if api["kind"] == "removed":
                removed_with_callers.append(entry)
            else:
                sig_changed_with_callers.append(entry)

    if removed_with_callers:
        sample = ", ".join(f"{a['symbol']} ({a['external_caller_count']} callers)" for a in removed_with_callers[:3])
        msg = f"removed public API in file with unedited external callers: {sample}"
        advisory_reasons.append(msg)
        flags.append(msg)
        score += min(30, 15 + len(removed_with_callers) * 8)
    elif signals["changed_apis"]:
        n = len(signals["changed_apis"])
        msg = f"{n} public API signature{'s' if n != 1 else ''} changed or removed"
        advisory_reasons.append(msg)
        flags.append(msg)
        score += min(15, n * 3)

    if sig_changed_with_callers:
        sample = ", ".join(f"{a['symbol']} ({a['external_caller_count']} callers)" for a in sig_changed_with_callers[:3])
        msg = f"signature changed with unedited callers: {sample}"
        advisory_reasons.append(msg)
        flags.append(msg)
        score += min(20, len(sig_changed_with_callers) * 6)

    blast_summary = None
    if blast and blast.get("matched_files"):
        blast_summary = {
            "risk_level": blast.get("risk_level"),
            "risk_score": blast.get("risk_score", 0),
            "direct_callers": blast.get("direct_callers_count", 0),
            "affected_total": blast.get("affected_total", 0),
            "in_cycles": blast.get("in_cycles") or [],
            "hotspots": blast.get("hotspots") or [],
            "top_callers": [
                {"file": f, "callers": len(cs)}
                for f, cs in sorted(external_callers_by_file.items(), key=lambda kv: -len(kv[1]))[:5]
            ],
        }
        if blast_summary["risk_level"] == "high" or blast_summary["direct_callers"] >= 15:
            msg = f"high blast radius ({blast_summary['direct_callers']} direct callers, {blast_summary['affected_total']} total affected)"
            advisory_reasons.append(msg)
            flags.append(msg)
            score += 15
        if blast_summary["in_cycles"]:
            n = len(blast_summary["in_cycles"])
            msg = f"touches {n} file{'s' if n != 1 else ''} in dependency cycles"
            advisory_reasons.append(msg)
            flags.append(msg)
            score += 10

    # Architecture / anti-spaghetti bloat signals (advisory: warns reviewer & dashboard without falsely blocking CI)
    arch_warnings = []
    file_net = signals.get("file_net_lines") or {}
    cycle_set = {_norm_path(p) for p in (blast_summary.get("in_cycles") or [])} if blast_summary else set()
    hotspot_set = {_norm_path(p) for p in (blast_summary.get("hotspots") or [])} if blast_summary else set()
    for fpath, net in sorted(file_net.items(), key=lambda kv: -kv[1]):
        if net <= 0:
            continue
        callers = len(external_callers_by_file.get(fpath, ()))
        bname = os.path.basename(fpath)
        if (fpath in hotspot_set or callers >= 15) and net >= 60:
            msg = f"grows high-coupling god file {bname} (+{net} net lines, {callers} callers)"
            arch_warnings.append({"file": fpath, "kind": "god_file_growth", "net_lines": net, "callers": callers, "note": msg})
            advisory_reasons.append(msg)
            flags.append(msg)
            score += 10
        elif fpath in cycle_set and net >= 40:
            msg = f"adds +{net} net lines to dependency-cycle file {bname}"
            arch_warnings.append({"file": fpath, "kind": "cycle_growth", "net_lines": net, "callers": callers, "note": msg})
            advisory_reasons.append(msg)
            flags.append(msg)
            score += 8
        elif net >= 400:
            msg = f"large monolith growth in {bname} (+{net} net lines); check cohesion/split"
            arch_warnings.append({"file": fpath, "kind": "monolith_growth", "net_lines": net, "callers": callers, "note": msg})
            advisory_reasons.append(msg)
            flags.append(msg)
            score += 8

    score = min(100, score)
    risk = "high" if (blocking_reasons or score >= 50) else "medium" if (score >= 20 or advisory_reasons) else "low"
    return {
        "risk": risk,
        "score": score,
        "flags": flags,
        "blocking_reasons": blocking_reasons,
        "advisory_reasons": advisory_reasons,
        "removed_tests": signals["removed_tests"],
        "skipped_tests": signals["skipped_tests"],
        "weakened_tests": signals["weakened_tests"],
        "changed_apis": signals["changed_apis"][:20],
        "removed_with_callers": removed_with_callers[:10],
        "sig_changed_with_callers": sig_changed_with_callers[:10],
        "arch_warnings": arch_warnings[:10],
        "blast_radius": blast_summary,
        "at": time.time(),
    }


def format_prompt_block(report):
    """Format a compact `<regression_signals>` block for the reviewer prompt, or empty string if none."""
    if not report or not report.get("flags"):
        return ""
    lines = [f"Regression risk: {report.get('risk', 'low')} (score {report.get('score', 0)}/100)"]
    for item in (report.get("removed_tests") or [])[:5]:
        lines.append(f"- Deleted test: `{item['file']}` -> `{item['symbol']}` (verify coverage was not silently lost)")
    for item in (report.get("skipped_tests") or [])[:5]:
        lines.append(f"- Skipped test: `{item['file']}` -> `{item['line']}`")
    for item in (report.get("weakened_tests") or [])[:3]:
        lines.append(f"- Reduced assertions: `{item['file']}` (-{item['removed']} / +{item['added']})")
    for item in (report.get("removed_with_callers") or [])[:5]:
        callers = ", ".join(f"`{c}`" for c in item["external_callers"][:3])
        lines.append(f"- Removed API with external callers: `{item['file']}` `{item['symbol']}` ({item['external_caller_count']} callers, e.g. {callers})")
    for item in (report.get("sig_changed_with_callers") or [])[:5]:
        callers = ", ".join(f"`{c}`" for c in item["external_callers"][:3])
        lines.append(f"- Changed signature with external callers: `{item['file']}` `{item['symbol']}` ({item['external_caller_count']} callers, e.g. {callers})")
    for item in (report.get("arch_warnings") or [])[:5]:
        lines.append(f"- Architecture / spaghetti risk: `{item['file']}` — {item['note']}")
    br = report.get("blast_radius")
    if br and (br.get("direct_callers", 0) >= 8 or br.get("in_cycles")):
        lines.append(f"- CodeGraph blast radius: {br['direct_callers']} direct callers, {br['affected_total']} total affected"
                     + (f", {len(br['in_cycles'])} in cycles" if br.get("in_cycles") else ""))
        for tc in (br.get("top_callers") or [])[:3]:
            lines.append(f"  - High fan-in file: `{tc['file']}` ({tc['callers']} external callers)")
    body = "\n".join(lines)
    if len(body) > PROMPT_MAX_CHARS:
        body = body[:PROMPT_MAX_CHARS - 20].rsplit("\n", 1)[0] + "\n- (truncated)"
    return f"\n<regression_signals>\n{body}\n</regression_signals>\n"


def _path(repo, number):
    slug = str(repo or "").replace("/", "__")
    return PR.DATA / "regression" / slug / f"{int(number)}.json"


def save(repo, number, sha, report):
    if not PR or not report:
        return None
    p = _path(repo, number)
    p.parent.mkdir(parents=True, exist_ok=True)
    payload = dict(report, repo=repo, number=int(number), sha=str(sha or ""))
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, separators=(",", ":")), encoding="utf-8")
    os.replace(tmp, p)
    try:
        prune()
    except Exception as exc:
        errorlog.report("server", "Pruning old regression reports failed", exc)
    return payload


def prune(now=None):
    """Delete saved reports of pull requests that are no longer open and have not been reviewed for PRUNE_DAYS; at most once a day."""
    global _LAST_PRUNE
    now = time.time() if now is None else now
    if not PR or now - _LAST_PRUNE < PRUNE_INTERVAL or not PR.PRS.get("at") or PR.PRS.get("errors") or PR.PRS.get("limited"):
        return 0
    _LAST_PRUNE = now
    open_now = {(str(p.get("repo")).replace("/", "__"), p.get("number")) for p in PR.PRS.get("data") or [] if isinstance(p, dict)}
    removed = 0
    try:
        for f in (PR.DATA / "regression").glob("*/*.json"):
            try:
                if f.stem.isdigit() and (f.parent.name, int(f.stem)) not in open_now and now - f.stat().st_mtime > PRUNE_DAYS * 86400:
                    f.unlink()
                    removed += 1
            except OSError:
                continue
    except OSError:
        pass
    return removed


def load(repo, number, sha=None):
    if not PR:
        return None
    p = _path(repo, number)
    if not p.is_file():
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return None
        if sha and data.get("sha") != sha:
            return None
        return data
    except (OSError, ValueError):
        return None


def status_for(report, open_findings=()):
    """Compute `(state, description)` for the `pr-review/regression` GitHub commit status."""
    if not report:
        return "success", "No regressions detected"
    reasons = list(report.get("blocking_reasons") or ())
    reg_high = [
        f for f in (open_findings or ())
        if isinstance(f, dict)
        and f.get("status") in ("open", "partial")
        and f.get("severity") == "high"
        and not f.get("explained")
        and REGRESSION_FINDING_RE.search(f"{f.get('title') or ''} {f.get('kind') or ''}")
    ]
    if reg_high:
        reasons.append(f"{len(reg_high)} high-severity regression finding{'s' if len(reg_high) != 1 else ''}")
    if reasons:
        return "failure", ("Regression risk: " + "; ".join(reasons))[:140]
    advisory = report.get("advisory_reasons") or []
    if advisory:
        return "success", ("Passed with advisory: " + "; ".join(advisory))[:140]
    return "success", "No regressions detected"


def publish(repo, number, sha, report, open_findings=()):
    """Post `pr-review/regression` commit status on GitHub for `(repo, sha)`."""
    if not PR or not sha or not PR.configured().get("github"):
        return False
    state, desc = status_for(report, open_findings=open_findings)
    key = (repo, sha, STATUS)
    gate_pub = getattr(getattr(PR, "gate", None), "PUBLISHED", None)
    if PUBLISHED.get(key) == (state, desc) or (isinstance(gate_pub, dict) and gate_pub.get(key) == (state, desc)):
        PUBLISHED[key] = (state, desc)
        return False
    try:
        payload = {
            "state": state,
            "context": STATUS,
            "description": desc,
        }
        pub = getattr(PR, "PUBLIC_URL", "") or ""
        if pub:
            payload["target_url"] = pub.rstrip("/") + "/review"
        PR.gh_write("POST", f"/repos/{repo}/statuses/{sha}", payload)
    except PR.RateLimited:
        return False
    except urllib.error.HTTPError as exc:
        errorlog.report("github", "Posting regression commit status failed", exc, repo=repo, number=number, sha=sha)
        return False
    except Exception as exc:
        errorlog.report("github", "Posting regression commit status failed", exc, repo=repo, number=number, sha=sha)
        return False
    PUBLISHED[key] = (state, desc)
    if isinstance(gate_pub, dict):
        gate_pub[key] = (state, desc)
    PR.trim(PUBLISHED)
    return True


def get_route(query):
    """GET /review/api/regression?repo=owner/name&number=123[&sha=...]"""
    args = urllib.parse.parse_qs(query or "")
    repo = (args.get("repo") or [""])[0].strip()
    raw_num = (args.get("number") or [""])[0].strip()
    sha = (args.get("sha") or [""])[0].strip() or None
    if not repo or repo not in PR.REPOS or not raw_num.isdigit():
        return 400, {"error": "Provide a configured repo and numeric PR number."}
    report = load(repo, int(raw_num), sha=sha)
    if not report:
        return 404, {"error": "No regression report saved for this pull request yet."}
    state, desc = status_for(report)
    return 200, dict(report, status=state, status_description=desc)


ROUTES = {"/review/api/regression": get_route}
