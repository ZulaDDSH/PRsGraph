"""Blocking Feature-Complete Guard (`pr-review/feature-complete`): unfinished stubs, placeholder UI, and unwired commands."""
import json
import os
import re
import time
import urllib.error
from pathlib import Path

import diffplan
import errorlog
import findings
from comment_format import UNSAFE_PATH
from goals import clean_path
from one_off_scan import split_line

PR = None
STATUS = "pr-review/feature-complete"
CATEGORIES = ("unfinished-stub", "placeholder-ui", "unwired-code")
PUBLISHED = {}
MAX_VIOLATIONS = 50
EXTENSIONS = (".cs", ".rs", ".cpp", ".cc", ".cxx", ".h", ".hpp", ".ts", ".tsx", ".js", ".jsx", ".py", ".gd")
SKIP_SEGMENTS = {
    "tests", "test", "__tests__", "fixtures", "fixture", "mocks", "mock",
    "generated", "vendor", "third_party", "thirdparty", "node_modules", "bin", "obj", "dist", "target",
}
SKIP_NAME_RE = re.compile(
    r"(?:Tests?|Spec)\.[^.]+$|(?:^|/)test_[^/]*$|_tests?\.rs$|\.(?:test|spec)\.[jt]sx?$"
    r"|[^/]*\.(?:g\.cs|designer\.[^.]+|min\.[^.]+)$",
    re.I,
)
FINDING_RE = re.compile(r"\b(?:feature[- ]complete|unfinished-stub|placeholder-ui|unwired-code|not implemented|placeholder)\b", re.I)

RUST_STUB_RE = re.compile(r"\b(?:todo|unimplemented)!\s*\(")
CS_STUB_RE = re.compile(
    r"\bthrow\s+new\s+NotImplementedException\s*\("
    r"""|\bthrow\s+new\s+NotSupportedException\s*\(\s*["'][^"']{0,60}\b(?:not\s+implemented|unimplemented|todo)\b"""
    r"""|\bGD\s*\.\s*(?:PushWarning|PushError|Print|PrintErr)\s*\(\s*["'][^"']{0,60}\b(?:not\s+implemented|unimplemented|coming\s+soon|todo)\b""",
    re.I,
)
CPP_STUB_RE = re.compile(
    r"\breturn\s+[A-Z0-9_]*?(?:NOT_IMPLEMENTED|UNIMPLEMENTED)\b"
    r"""|\bassert\s*\(\s*false\s*(?:&&\s*["'][^"']*(?:not\s+implemented|unimplemented|todo)[^"']*["'])?\s*\)""",
    re.I,
)
PY_STUB_RE = re.compile(r"\braise\s+NotImplementedError\b")
GENERIC_STUB_RE = re.compile(
    r"""\bthrow\s+(?:new\s+)?(?:Error|std::logic_error|std::runtime_error)\s*\(\s*["'`][^"'`]{0,60}\b(?:not\s+implemented|unimplemented|todo)\b""",
    re.I,
)
PLACEHOLDER_TEXT_RE = re.compile(
    r"\b(?:coming\s+soon|not\s+implemented\s+yet|placeholder\s+(?:ui|screen|panel|view|page|widget|dialog|window)|wip\s+placeholder)\b",
    re.I,
)
DEAD_HANDLER_RE = re.compile(
    r"""\bonClick\s*=\s*\{\s*\(\s*\)\s*=>\s*\{\s*(?://\s*TODO[^\n}]*|console\.(?:log|warn)\s*\(\s*["'`][^"'`]*\b(?:todo|not\s+implemented)\b[^"'`]*["'`]\s*\)\s*;?)\s*\}\s*\}""",
    re.I,
)
TAURI_CMD_ATTR_RE = re.compile(r"#\s*\[\s*tauri::command\b")
BARE_CMD_ATTR_RE = re.compile(r"#\s*\[\s*command\s*\]")
TAURI_CMD_IMPORT_RE = re.compile(r"\buse\s+tauri::(?:\{[^}]*\bcommand\b|command\b)")
RUST_FN_NAME_RE = re.compile(r"\bfn\s+([A-Za-z_]\w*)\b")
GEN_HANDLER_RE = re.compile(r"generate_handler!\s*\[([^\]]*)\]", re.S)
NEW_FILE_RE = re.compile(r"(?m)^(?:new file mode |--- /dev/null)")
DECL_TYPE_RE = re.compile(r"\b(?:class|struct|enum|interface|record)\s+([A-Za-z_]\w{2,})\b")
AUTO_LOADED_RE = re.compile(
    r"\[\s*(?:ModuleInitializer|RuntimeInitializeOnLoadMethod|Tool|GlobalClass)\b"
    r"|:\s*(?:[A-Za-z0-9_.,\s]*,\s*)?(?:EditorPlugin|I[A-Z]\w*Tool|I[A-Z]\w*Plugin|IHostedService)\b",
)
ENTRYPOINT_STEM_RE = re.compile(r"^(?:main|program|app|assemblyinfo|globalusings)$|(?:Main|Host|Program|Entry|Startup|Bootstrap|Plugin|Module)$", re.I)


def applies(repo):
    return bool(str(repo or "").strip())


def _clean(p):
    return clean_path(str(p or "").replace("\\", "/"))


def _plain(value, limit=200):
    return " ".join(str(value).replace("<", "").replace(">", "").split())[:limit]


def product(path):
    cleaned = _clean(path)
    low = cleaned.lower()
    if not low.endswith(EXTENSIONS):
        return False
    if any(part in SKIP_SEGMENTS for part in low.split("/")):
        return False
    base = low.rsplit("/", 1)[-1]
    if SKIP_NAME_RE.search(low) or base.startswith("test_"):
        return False
    return True


def _violation(path, line, category, explanation, replacement):
    cleaned = _clean(UNSAFE_PATH.sub("_", str(path or ""))[:400])
    return {
        "path": cleaned,
        "line": int(line),
        "category": category,
        "explanation": _plain(explanation) or category,
        "replacement": _plain(replacement) or "Finish wiring this feature before merging.",
    }


def _scan_lines(path, numbered_lines):
    cleaned = _clean(path)
    low = cleaned.lower()
    is_rust = low.endswith(".rs")
    is_cs = low.endswith(".cs")
    is_py = low.endswith(".py")
    is_js_cpp = low.endswith((".ts", ".tsx", ".js", ".jsx", ".cpp", ".cc", ".cxx", ".h", ".hpp"))
    out = []
    seen = set()
    in_cfg_test = False
    cfg_depth = 0
    cfg_opened = False
    pending_tauri_cmd = False

    def add(line_no, cat, exp, rep):
        key = (cleaned, int(line_no), cat)
        if key not in seen:
            seen.add(key)
            out.append(_violation(cleaned, line_no, cat, exp, rep))

    tauri_cmds = []
    has_tauri_cmd_import = is_rust and any(TAURI_CMD_IMPORT_RE.search(str(raw or "")) for _, raw in numbered_lines)
    for line_no, raw in numbered_lines:
        line = str(raw or "")
        code, strings, bare = split_line(line, cleaned)
        if is_rust:
            if not in_cfg_test and re.search(r"#\s*\[\s*cfg\s*\(\s*(?:test|all\s*\(\s*test\b)", code):
                in_cfg_test = True
                cfg_depth = 0
                cfg_opened = False
            if in_cfg_test:
                for ch in bare:
                    if ch == "{":
                        cfg_depth += 1
                        cfg_opened = True
                    elif ch == "}":
                        cfg_depth = max(0, cfg_depth - 1)
                        if cfg_opened and cfg_depth == 0:
                            in_cfg_test = False
                            break
                    elif ch == ";" and not cfg_opened:
                        in_cfg_test = False
                        break
                continue
            if TAURI_CMD_ATTR_RE.search(code) or (has_tauri_cmd_import and BARE_CMD_ATTR_RE.search(code)):
                pending_tauri_cmd = True
            if pending_tauri_cmd:
                m_fn = RUST_FN_NAME_RE.search(bare)
                if m_fn:
                    tauri_cmds.append((cleaned, int(line_no), m_fn.group(1)))
                    pending_tauri_cmd = False
            if RUST_STUB_RE.search(bare):
                add(line_no, "unfinished-stub", "Unfinished Rust stub (`todo!()` / `unimplemented!()`) in production code",
                    "Implement the real behavior instead of leaving a panicking stub")
        if is_cs and CS_STUB_RE.search(code):
            add(line_no, "unfinished-stub", "Unfinished C# stub (`NotImplementedException` / `NotSupportedException` / `GD.PushWarning` stub) in production code",
                "Implement the real behavior or remove the unfinished entry point")
        if low.endswith((".cpp", ".cc", ".cxx", ".h", ".hpp")) and CPP_STUB_RE.search(code):
            add(line_no, "unfinished-stub", "Unfinished C++ stub (`*_NOT_IMPLEMENTED` return or `assert(false)`) in production code",
                "Implement the real behavior instead of returning an unimplemented stub")
        if is_py and PY_STUB_RE.search(bare):
            add(line_no, "unfinished-stub", "Unfinished Python stub (`raise NotImplementedError`) in production code",
                "Implement the real behavior instead of leaving a stub")
        if is_js_cpp and GENERIC_STUB_RE.search(code):
            add(line_no, "unfinished-stub", "Throws a 'not implemented' / 'TODO' error in production code",
                "Implement the real behavior before merging")
        if DEAD_HANDLER_RE.search(line):
            add(line_no, "placeholder-ui", "UI click handler is a dead TODO stub",
                "Wire the handler to the real action or remove the unfinished control")
        if not any(v["line"] == int(line_no) and v["category"] == "unfinished-stub" for v in out):
            for s in strings:
                m_ph = PLACEHOLDER_TEXT_RE.search(s)
                if m_ph:
                    add(line_no, "placeholder-ui", f"Placeholder UI text ('{m_ph.group(0)}') left in production code",
                        "Wire the real UI/feature instead of shipping placeholder copy")
                    break
    return out, tauri_cmds


def _registered_tauri_commands(diff, work=None):
    found = set()
    for m in GEN_HANDLER_RE.finditer(diff or ""):
        found.update(re.findall(r"[A-Za-z_]\w*", m.group(1)))
    if work is not None:
        root = Path(work)
        if root.is_dir():
            for rs in root.rglob("*.rs"):
                parts = {p.lower() for p in rs.parts}
                if parts & SKIP_SEGMENTS:
                    continue
                try:
                    text = rs.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    continue
                if "generate_handler!" not in text:
                    continue
                for m in GEN_HANDLER_RE.finditer(text):
                    found.update(re.findall(r"[A-Za-z_]\w*", m.group(1)))
    return found


def _is_test_or_skip(path):
    low = _clean(path).lower()
    if any(part in SKIP_SEGMENTS for part in low.split("/")):
        return True
    base = low.rsplit("/", 1)[-1]
    return bool(SKIP_NAME_RE.search(low) or base.startswith("test_"))


def _unwired_new_files(split_items, work=None):
    new_candidates = []
    other_diff_tokens = set()
    for path, text in split_items:
        cleaned = _clean(UNSAFE_PATH.sub("_", path)[:400])
        if _is_test_or_skip(cleaned):
            continue
        head = text.split("\n@@", 1)[0]
        is_new = bool(NEW_FILE_RE.search(head))
        added_text = "\n".join(line for _, line in diffplan.added_lines(text))
        if is_new and cleaned.lower().endswith((".cs", ".cpp", ".cc", ".cxx")):
            base = cleaned.rsplit("/", 1)[-1]
            stem = base.rsplit(".", 1)[0]
            declared = set(DECL_TYPE_RE.findall(added_text))
            if len(stem) >= 4 and not ENTRYPOINT_STEM_RE.search(stem) and not AUTO_LOADED_RE.search(added_text):
                if cleaned.lower().endswith(".cs") and not declared:
                    continue
                syms = {stem} | declared
                new_candidates.append((cleaned, base, syms))
                continue
        other_diff_tokens.update(re.findall(r"[A-Za-z_][A-Za-z0-9_]{2,}", added_text))
    if not new_candidates:
        return []
    work_tokens = None
    if work is not None and Path(work).is_dir():
        work_tokens = {}
        root = Path(work)
        new_paths = {c[0] for c in new_candidates}
        for f in root.rglob("*"):
            if not f.is_file() or f.is_symlink():
                continue
            try:
                rel = f.relative_to(root).as_posix()
            except ValueError:
                continue
            if rel in new_paths or _is_test_or_skip(rel):
                continue
            if not (rel.lower().endswith(EXTENSIONS + (".tscn", ".tres", ".godot", ".csproj", ".cmake", ".json")) or rel.lower().endswith("cmakelists.txt")):
                continue
            try:
                if f.stat().st_size > 1_000_000:
                    continue
                for tok in set(re.findall(r"[A-Za-z_][A-Za-z0-9_]{2,}", f.read_text(encoding="utf-8", errors="replace"))):
                    work_tokens[tok] = True
            except OSError:
                continue
    out = []
    for idx, (cleaned, base, syms) in enumerate(new_candidates):
        sibling_tokens = set()
        for j, (other_path, other_text) in enumerate(split_items):
            oc = _clean(UNSAFE_PATH.sub("_", other_path)[:400])
            if oc == cleaned or _is_test_or_skip(oc):
                continue
            sibling_tokens.update(re.findall(r"[A-Za-z_][A-Za-z0-9_]{2,}", other_text))
        if any(s in other_diff_tokens or s in sibling_tokens or (work_tokens and s in work_tokens) for s in syms):
            continue
        out.append(_violation(
            cleaned, 1, "unwired-code",
            f"New production file `{base}` is not referenced by any live caller outside tests",
            f"Wire `{base}` into a live caller/scene/registration or dismiss with a reason if this is an intentional multi-PR rollout",
        ))
    return out


def analyze_pr(repo, diff, work=None):
    if not applies(repo):
        return {"repo": repo, "applies": False, "violations": [], "blocking_reasons": [], "summary": ""}
    violations = []
    seen = set()
    tauri_cmds = []
    split_items = list(diffplan.split_files(diff or ""))
    for path, text in split_items:
        cleaned = _clean(UNSAFE_PATH.sub("_", path)[:400])
        if not product(cleaned):
            continue
        hits, cmds = _scan_lines(cleaned, diffplan.added_lines(text))
        tauri_cmds.extend(cmds)
        for hit in hits:
            key = (hit["path"], hit["line"], hit["category"])
            if key not in seen and len(violations) < MAX_VIOLATIONS:
                seen.add(key)
                violations.append(hit)
    for hit in _unwired_new_files(split_items, work=work):
        key = (hit["path"], hit["line"], hit["category"])
        if key not in seen and len(violations) < MAX_VIOLATIONS:
            seen.add(key)
            violations.append(hit)
    if tauri_cmds and (work is not None or "generate_handler!" in (diff or "")):
        registered = _registered_tauri_commands(diff, work=work)
        for path, line_no, fn_name in tauri_cmds:
            if fn_name not in registered:
                key = (path, line_no, "unwired-code")
                if key not in seen and len(violations) < MAX_VIOLATIONS:
                    seen.add(key)
                    violations.append(_violation(
                        path, line_no, "unwired-code",
                        f"Tauri command `{fn_name}` is defined with #[tauri::command] but never registered in generate_handler![]",
                        f"Register `{fn_name}` in `tauri::generate_handler![...]` or remove the dead command",
                    ))
    violations.sort(key=lambda v: (v["path"], v["line"], v["category"]))
    counts = ", ".join(f"{c}: {sum(1 for v in violations if v['category'] == c)}" for c in CATEGORIES if any(v["category"] == c for v in violations))
    summary = (f"{len(violations)} blocking Feature-Complete violation(s) ({counts}): finish stubs, placeholder UI, and unwired commands before merge."
               if violations else
               "No Feature-Complete violations: no unfinished stubs, placeholder UI, or unwired Tauri commands found in this diff.")
    return {
        "repo": repo,
        "applies": True,
        "violations": violations,
        "blocking_reasons": [f"{v['path']}:{v['line']} [{v['category']}] {v['explanation']}" for v in violations],
        "summary": summary,
        "at": time.time(),
    }


def finding(hit):
    return {
        "severity": "high",
        "kind": "correctness",
        "path": hit["path"],
        "line": hit["line"],
        "title": f"Feature Complete ({hit['category']}): {hit['explanation']}"[:120],
        "detail": f"`{hit['path']}:{hit['line']}` — `{hit['category']}`: {hit['explanation']}. Replace with: {hit['replacement']}",
    }


def _covers(f, violation):
    if _clean(f.get("path")) != _clean(violation.get("path")) or not f.get("line") or f.get("hold"):
        return False
    if int(f["line"]) == int(violation["line"]):
        return True
    return abs(int(f["line"]) - int(violation["line"])) <= 2 and bool(FINDING_RE.search(str(f.get("title") or "")))


def _is_dismissed_or_cleared(f):
    return f.get("status") == "dismissed" or findings.cleared(f)


def uncovered(violations, new_findings, prev_findings, stored_findings):
    standing = [f for f in (stored_findings or ()) if isinstance(f, dict) and (f.get("status") in ("open", "partial", "dismissed") or findings.cleared(f))]
    known = [f for f in (new_findings or ()) if isinstance(f, dict)] + standing \
        + [f for f in (prev_findings or ()) if isinstance(f, dict) and f.get("path") and f.get("line")]
    return [v for v in (violations or ()) if not any(_covers(f, v) for f in known)]


def prompt_block(repo, report):
    if not applies(repo):
        return ""
    violations = (report or {}).get("violations") or []
    lines = [
        "<feature_complete_guard>",
        f"Feature-Complete Guard (blocking commit status `{STATUS}`) applies to {repo}. Every feature shipped in a PR must be finished and wired end-to-end:",
        "1. unfinished-stub: no `todo!()`, `unimplemented!()`, `NotImplementedException`, `NotImplementedError`, or 'not implemented' throws in production code.",
        "2. placeholder-ui: no 'Coming soon', 'Not implemented yet', placeholder screens/panels, or dead TODO click handlers in production UI.",
        "3. unwired-code: every new service, screen, handler, or `#[tauri::command]` must be wired to a real live caller (not unit-test-only or hidden behind a placeholder).",
    ]
    if violations:
        lines.append("Deterministic Feature-Complete hits in this diff:")
        lines += [f"- {v['path']}:{v['line']} [{v['category']}] {v['explanation']} -> {v['replacement']}" for v in violations[:30]]
    else:
        lines.append("Deterministic scan: no stub/placeholder hits found; still verify by eye that new features are wired into live callers.")
    lines.append("</feature_complete_guard>")
    return "\n" + "\n".join(lines) + "\n"


def section(violations, sanitize=None):
    if not violations:
        return ""
    clean = sanitize or _plain
    rows = "\n".join(
        f"- `{clean(v['path'])}:{v['line']}` [{clean(v['category'])}] {clean(v['explanation'])}. Replace with: {clean(v['replacement'])}."
        for v in violations
    )
    return (
        "### Feature-Complete Guard (blocking)\n" + rows
        + "\n\nFinish and wire each item before merge, or dismiss the finding with a reason if this is an intentional multi-PR rollout."
    )


def _path(repo, number):
    slug = str(repo or "").replace("/", "__")
    return PR.DATA / "feature-complete-guard" / slug / f"{int(number)}.json"


def save(repo, number, sha, report):
    if not PR or not report:
        return None
    p = _path(repo, number)
    p.parent.mkdir(parents=True, exist_ok=True)
    payload = dict(report, repo=repo, number=int(number), sha=str(sha or ""))
    tmp = p.with_name(f"{p.name}.{os.getpid()}.{time.time_ns()}.tmp")
    tmp.write_text(json.dumps(payload, separators=(",", ":")), encoding="utf-8")
    os.replace(tmp, p)
    return payload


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


def unresolved_violations(report, open_findings=None):
    violations = (report or {}).get("violations") or []
    if not violations:
        return []
    tracked = list(open_findings or ())
    out = []
    for v in violations:
        matched = [f for f in tracked if isinstance(f, dict) and _covers(f, v) and f.get("status") != "resolved"]
        if matched and all(_is_dismissed_or_cleared(f) for f in matched):
            continue
        out.append(v)
    return out


def status_for(report, open_findings=()):
    if not report or not report.get("applies"):
        return "success", "Feature-Complete Guard: clean"
    violations = report.get("violations") or []
    if not violations:
        return "success", "Feature complete: no unfinished stubs or placeholder UI"
    remaining = unresolved_violations(report, open_findings=open_findings)
    if not remaining:
        return "success", "Feature complete: all findings dismissed with reason"
    counts = ", ".join(f"{c}: {sum(1 for v in remaining if v['category'] == c)}" for c in CATEGORIES if any(v["category"] == c for v in remaining))
    return "failure", f"Feature complete: {len(remaining)} issue(s) ({counts})"[:140]


def publish(repo, number, sha, report, open_findings=()):
    if not PR or not sha or not PR.configured().get("github"):
        return False
    state, desc = status_for(report, open_findings=open_findings)
    key = (repo, sha, STATUS)
    gate_pub = getattr(getattr(PR, "gate", None), "PUBLISHED", None)
    if PUBLISHED.get(key) == (state, desc) or (isinstance(gate_pub, dict) and gate_pub.get(key) == (state, desc)):
        PUBLISHED[key] = (state, desc)
        return False
    try:
        payload = {"state": state, "context": STATUS, "description": desc}
        pub = getattr(PR, "PUBLIC_URL", "") or ""
        if pub:
            payload["target_url"] = pub.rstrip("/") + "/review"
        PR.gh_write("POST", f"/repos/{repo}/statuses/{sha}", payload)
    except PR.RateLimited:
        return False
    except urllib.error.HTTPError as exc:
        errorlog.report("github", "Posting Feature-Complete Guard commit status failed", exc, repo=repo, number=number, sha=sha)
        return False
    except Exception as exc:
        errorlog.report("github", "Posting Feature-Complete Guard commit status failed", exc, repo=repo, number=number, sha=sha)
        return False
    PUBLISHED[key] = (state, desc)
    if isinstance(gate_pub, dict):
        gate_pub[key] = (state, desc)
    PR.trim(PUBLISHED)
    return True
