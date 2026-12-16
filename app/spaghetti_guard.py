"""Blocking Spaghetti Guard (`pr-review/spaghetti-guard`): deep nesting, giant functions, god files and tangled coupling."""
import json
import os
import re
import time
import urllib.error
from pathlib import Path

import diffplan
import errorlog
from comment_format import UNSAFE_PATH
from goals import clean_path
from one_off_scan import split_line

PR = None
STATUS = "pr-review/spaghetti-guard"
CATEGORIES = ("deep-nesting", "giant-function", "god-file", "tangled-coupling")
PUBLISHED = {}
MAX_VIOLATIONS = 50
MAX_NESTING = 5
MAX_FUNC_LINES = 120
MAX_BRANCHES = 20
MAX_FILE_LINES = 800
MAX_IMPORTS = 20
MAX_PARAMS = 8
GOD_FILE_NET_ADD = 25
EXTENSIONS = (".cs", ".py", ".js", ".ts", ".jsx", ".tsx", ".go", ".rs", ".cpp", ".c", ".h", ".gd")
SKIP_SEGMENTS = {"tests", "test", "fixtures", "fixture", "mocks", "mock", "generated", "vendor", "third_party", "node_modules", "bin", "obj", "dist", "target"}
SKIP_NAME_RE = re.compile(r"(?:Tests?|Spec)\.[^.]+$|test_[^/]*$|[^/]*\.(?:g\.cs|designer\.[^.]+|min\.[^.]+)$", re.I)
SPAGHETTI_FINDING_RE = re.compile(r"\b(?:spaghetti|deep-nesting|giant-function|god-file|tangled-coupling)\b", re.I)
CONTROL_RE = re.compile(r"\b(?:if|else\s+if|elif|for|foreach|while|loop|switch|match|try|catch|using|lock|fixed)\b")
BRANCH_RE = re.compile(r"\b(?:if|elif|for|foreach|while|match|catch|and|or)\b|&&|\|\||(?<=\s)\?(?=\s)")
RUST_ARM_RE = re.compile(r"=>")
IMPORT_RE = re.compile(r"^\s*(?:using\s+[\w.]+|import\s+|from\s+[\w.]+\s+import\b|#\s*include\s*[<\"']|const\s+.*=\s*require\s*\(|require\s*\(|(?:pub(?:\([^)]*\))?\s+)?use\s+[\w:]+)")
IMPORT_ANY_RE = re.compile(r"\b(?:import|using|require)\b|#include\b|^\s*(?:pub(?:\([^)]*\))?\s+)?(?:use|mod)\s+[\w:]+")
CFG_TEST_RE = re.compile(r"#\s*\[\s*cfg\s*\(\s*(?:test|all\s*\(\s*test\b)")
DEF_RE = re.compile(r"^(\s*)(?:async\s+)?(?:def|func|function|fn)\s+([A-Za-z_]\w*)\s*\(([^)]*)\)")
CONTROL_START_RE = re.compile(r"^\s*(?:if|elif|else\b|for|foreach|while|try|except|catch|with|switch|match)\b")


def applies(repo):
    """True for any non-empty repository name."""
    return bool(str(repo or "").strip())


def _clean(p):
    """Repo-relative path with forward slashes."""
    return clean_path(str(p or "").replace("\\", "/"))


def _plain(value, limit=200):
    """Flattened one-line text capped at `limit` characters."""
    return " ".join(str(value).replace("<", "").replace(">", "").split())[:limit]


def product(path):
    """True for a production source file outside tests, fixtures and generated/vendor trees."""
    cleaned = _clean(path)
    low = cleaned.lower()
    if not low.endswith(EXTENSIONS):
        return False
    if any(part in SKIP_SEGMENTS for part in low.split("/")):
        return False
    base = low.rsplit("/", 1)[-1]
    if SKIP_NAME_RE.search(base) or "/test_" in low or base.startswith("test_"):
        return False
    if ".g.cs" in low or ".designer." in low or ".min." in low:
        return False
    return True


def _violation(path, line, category, explanation, replacement):
    """One violation record with flattened explanation and replacement text."""
    cleaned = _clean(UNSAFE_PATH.sub("_", str(path or ""))[:400])
    return {"path": cleaned, "line": int(line), "category": category,
            "explanation": _plain(explanation) or category, "replacement": _plain(replacement) or "Simplify this code."}


def _count_params(raw):
    """Number of top-level comma-separated parameters in a parameter list body."""
    text = str(raw or "").strip().rstrip(",").strip()
    if not text:
        return 0
    depth = 0
    count = 1
    for ch in text:
        if ch in "([{<":
            depth += 1
        elif ch in ")]}>":
            depth = max(0, depth - 1)
        elif ch == "," and depth == 0:
            count += 1
    return count


def _is_indent(path):
    """True for indentation-based languages."""
    return str(path or "").lower().endswith((".py", ".gd"))


def _lines_of(path, text):
    """(line number, raw line, code-with-strings, bare line) for each line of `text`."""
    out = []
    for number, raw in enumerate(str(text or "").splitlines(), 1):
        code, _strings, bare = split_line(raw, path)
        out.append((number, raw, code, bare))
    return out


def _branch_count(code, is_rust=False):
    """Decision-branch tokens in one bare code line."""
    return len(BRANCH_RE.findall(code)) + (len(RUST_ARM_RE.findall(code)) if is_rust else 0)


def _rust_signature(header):
    """(name, param_count) for a Rust fn header, else None."""
    text = " ".join(str(header or "").split())
    match = re.search(r"\bfn\s+([A-Za-z_]\w*)\b", text)
    if not match:
        return None
    i = match.end()
    while i < len(text) and text[i].isspace():
        i += 1
    if i < len(text) and text[i] == "<":
        depth = 0
        while i < len(text):
            if text[i] == "<":
                depth += 1
            elif text[i] == ">":
                depth -= 1
                if depth == 0:
                    i += 1
                    break
            i += 1
        while i < len(text) and text[i].isspace():
            i += 1
    if i >= len(text) or text[i] != "(":
        return None
    start = i + 1
    depth = 0
    end = -1
    while i < len(text):
        if text[i] == "(":
            depth += 1
        elif text[i] == ")":
            depth -= 1
            if depth == 0:
                end = i
                break
        i += 1
    if end == -1:
        return None
    return match.group(1), _count_params(text[start:end])


def _strip_rust_cfg_test(rows):
    """Drops inline #[cfg(test)] item blocks from Rust rows so unit tests do not trigger production rules."""
    out = []
    in_cfg = False
    depth = 0
    opened = False
    for row in rows:
        _number, _raw, code, bare = row
        if not in_cfg and CFG_TEST_RE.search(code):
            in_cfg = True
            depth = 0
            opened = False
        if in_cfg:
            for ch in bare:
                if ch == "{":
                    depth += 1
                    opened = True
                elif ch == "}":
                    depth = max(0, depth - 1)
                    if opened and depth == 0:
                        in_cfg = False
                        break
                elif ch == ";" and not opened:
                    in_cfg = False
                    break
            continue
        out.append(row)
    return out


def _signature_params(header):
    """Parameter count for a C-like method/constructor header, else None."""
    text = " ".join(str(header or "").split())
    match = re.search(r"\b([A-Za-z_]\w*)\s*\(([^()]*)\)\s*(?:where\b.*)?$", text)
    if not match or match.group(1) in ("if", "for", "foreach", "while", "switch", "catch", "using", "lock", "return", "new"):
        return None
    before = text[:match.start(1)].strip()
    if "=" in before and ("(" in before or before.startswith(("var ", "let ", "const "))):
        return None
    if not before and re.search(r"\b(?:if|for|while|switch|catch)\s*$", text):
        return None
    if before and not re.search(r"[A-Za-z_][\w<>\[\],?.]*\s*[A-Za-z_]\w*$|[A-Za-z_]\w*$", before) and not re.match(r"^(?:public|private|protected|internal)\b", before):
        return None
    if re.search(r"\b(?:if|for|foreach|while|switch|catch|using|lock)\s*\([^()]*\)\s*(?:\{.*)?$", text) and match.group(1) in ("if", "for", "foreach", "while", "switch", "catch", "using", "lock"):
        return None
    return _count_params(match.group(2))


def _scan_indent(path, rows, only):
    """Violations for an indentation-based file."""
    out = []
    functions = []
    for idx, (number, _raw, code, _bare) in enumerate(rows):
        match = DEF_RE.match(code) if _is_indent(path) else None
        if not match:
            continue
        indent = len(match.group(1).expandtabs(4))
        end = len(rows)
        for j in range(idx + 1, len(rows)):
            nxt_raw = rows[j][1]
            if not nxt_raw.strip():
                continue
            if len(nxt_raw[:len(nxt_raw) - len(nxt_raw.lstrip())].expandtabs(4)) <= indent:
                end = j
                break
        params = _count_params(match.group(3))
        functions.append({"start": number, "end": rows[end - 1][0] if end > idx else number, "params": params, "name": match.group(2)})
    for func in functions:
        start, end = func["start"], func["end"]
        span = rows[start - 1:end]
        branches = sum(_branch_count(bare) for _n, _r, _c, bare in span)
        overlaps = only is None or any(start <= n <= end for n in only)
        if overlaps and (end - start + 1 > MAX_FUNC_LINES or branches >= MAX_BRANCHES):
            out.append(_violation(path, start, "giant-function",
                                   f"function {func['name']} spans {end - start + 1} lines with {branches} decision branches (limits {MAX_FUNC_LINES} lines / {MAX_BRANCHES} branches)",
                                   "split the function into smaller focused helpers"))
        if overlaps and func["params"] >= MAX_PARAMS:
            out.append(_violation(path, start, "tangled-coupling",
                                   f"function {func['name']} takes {func['params']} parameters, coupling it to many callers and values at once",
                                   "introduce a small parameter object or split the function so each part takes only the values it uses"))
        stack = []
        reported = False
        for number, raw, _code, bare in span:
            if not raw.strip():
                continue
            indent = len(raw[:len(raw) - len(raw.lstrip())].expandtabs(4))
            while stack and indent <= stack[-1]:
                stack.pop()
            if CONTROL_START_RE.search(bare.lstrip()):
                stack.append(indent)
                if len(stack) >= MAX_NESTING and not reported:
                    reported = True
                    if only is None or number in only:
                        out.append(_violation(path, number, "deep-nesting",
                                               f"control-flow nesting reaches depth {len(stack)} inside function {func['name']} (limit {MAX_NESTING})",
                                               "flatten the nesting with guard clauses, early returns or extracted helper functions"))
    return out


def _scan_brace(path, rows, only):
    """Violations for a brace-based file."""
    out = []
    stack = []
    pending = ""
    pending_line = 0
    is_rust = str(path or "").lower().endswith(".rs")
    for number, _raw, _code, bare in rows:
        segment = bare
        while True:
            opens = segment.find("{")
            closes = segment.find("}")
            if opens == -1 and closes == -1:
                pending = (pending + " " + segment.strip()).strip() if segment.strip() else pending
                if segment.strip() and not pending_line:
                    pending_line = number
                break
            if closes != -1 and (opens == -1 or closes < opens):
                piece = segment[:closes]
                if piece.strip():
                    pending = (pending + " " + piece.strip()).strip()
                if stack:
                    frame = stack.pop()
                    if frame["kind"] == "func":
                        start = frame["line"]
                        span = number - start + 1
                        branches = frame["branches"]
                        overlaps = only is None or any(start <= n <= number for n in only)
                        if overlaps and (span > MAX_FUNC_LINES or branches >= MAX_BRANCHES):
                            out.append(_violation(path, start, "giant-function",
                                                   f"function {frame['name']} spans {span} lines with {branches} decision branches (limits {MAX_FUNC_LINES} lines / {MAX_BRANCHES} branches)",
                                                   "split the function into smaller focused helpers"))
                    pending = ""
                    pending_line = 0
                segment = segment[closes + 1:]
                continue
            header = (pending + " " + segment[:opens].strip()).strip()
            header_line = pending_line or number
            rust_sig = _rust_signature(header) if is_rust else None
            is_control = bool(CONTROL_RE.search(header)) and not re.search(r"\b(?:def|func|fn)\b", header) and rust_sig is None
            if rust_sig is not None:
                func_name, params = rust_sig
            else:
                params = None if is_control else _signature_params(header)
                name_match = re.search(r"([A-Za-z_]\w*)\s*\([^()]*\)\s*$", header)
                func_name = name_match.group(1) if name_match else header[:40]
            is_func = params is not None
            frame = {"kind": "func" if is_func else "ctrl" if is_control else "other",
                     "line": header_line, "name": func_name,
                     "branches": 0, "nested_reported": False, "params": params if params is not None else 0}
            stack.append(frame)
            if is_func and frame["params"] >= MAX_PARAMS:
                if only is None or any(frame["line"] <= n <= number for n in only):
                    out.append(_violation(path, frame["line"], "tangled-coupling",
                                           f"function {frame['name']} takes {frame['params']} parameters, coupling it to many callers and values at once",
                                           "introduce a small parameter object or split the function so each part takes only the values it uses"))
            if is_control:
                depth = sum(1 for f in stack if f["kind"] == "ctrl")
                owner = next((f for f in reversed(stack) if f["kind"] == "func"), None)
                if depth >= MAX_NESTING and owner is not None and not owner["nested_reported"]:
                    owner["nested_reported"] = True
                    if only is None or header_line in only:
                        out.append(_violation(path, header_line, "deep-nesting",
                                               f"control-flow nesting reaches depth {depth} inside function {owner['name']} (limit {MAX_NESTING})",
                                               "flatten the nesting with guard clauses, early returns or extracted helper functions"))
            pending = ""
            pending_line = 0
            segment = segment[opens + 1:]
        if stack:
            gained = _branch_count(bare, is_rust=is_rust)
            if gained:
                for frame in stack:
                    if frame["kind"] == "func":
                        frame["branches"] += gained
        if ";" in bare:
            if pending and not any(f["kind"] == "func" for f in stack[-1:]):
                rust_sig = _rust_signature(pending) if is_rust else None
                params = rust_sig[1] if rust_sig is not None else _signature_params(pending)
                if params is not None and params >= MAX_PARAMS and re.search(r"\b(?:static|void|func|fn|[A-Z]\w*)\b", pending):
                    line_no = pending_line or number
                    if only is None or line_no in only or any(line_no <= n <= number for n in only):
                        name_match = re.search(r"([A-Za-z_]\w*)\s*\(", pending)
                        decl_name = rust_sig[0] if rust_sig is not None else (name_match.group(1) if name_match else "declaration")
                        out.append(_violation(path, line_no, "tangled-coupling",
                                               f"function {decl_name} takes {params} parameters, coupling it to many callers and values at once",
                                               "introduce a small parameter object or split the function so each part takes only the values it uses"))
            pending = ""
            pending_line = 0
    return out


def _god_file(path, rows, only, is_new, net_added):
    """The god-file violation for one file, honouring the PR-mode touch gate."""
    total = len(rows)
    imports = {}
    for number, _raw, code, _bare in rows:
        stripped = code.strip()
        if IMPORT_RE.match(stripped):
            imports.setdefault(" ".join(stripped.split()), number)
    line_no = None
    why = ""
    if total > MAX_FILE_LINES:
        line_no = 1
        why = f"file has {total} lines (limit {MAX_FILE_LINES})"
    elif len(imports) >= MAX_IMPORTS:
        line_no = sorted(imports.values())[MAX_IMPORTS - 1]
        why = f"file has {len(imports)} distinct import statements (limit {MAX_IMPORTS})"
    if line_no is None:
        return []
    if only is not None and not (is_new or net_added >= GOD_FILE_NET_ADD):
        return []
    return [_violation(path, line_no, "god-file", f"god file: {why}", "split the file by responsibility into smaller focused files")]


def scan_file(path, text, only_lines=None, is_new=True, net_added=0):
    """All spaghetti violations in one file's text."""
    cleaned = _clean(UNSAFE_PATH.sub("_", str(path or ""))[:400])
    only = set(int(n) for n in only_lines) if only_lines is not None else None
    rows = _lines_of(cleaned, text)
    if cleaned.lower().endswith(".rs"):
        rows = _strip_rust_cfg_test(rows)
    out = _scan_indent(cleaned, rows, only) if _is_indent(cleaned) else _scan_brace(cleaned, rows, only)
    out += _god_file(cleaned, rows, only, bool(is_new), int(net_added or 0))
    out.sort(key=lambda v: (v["path"], v["line"], v["category"]))
    seen = set()
    unique = []
    for hit in out:
        key = (hit["path"], hit["line"], hit["category"])
        if key not in seen:
            seen.add(key)
            unique.append(hit)
    return unique


def _references(path, text):
    """First import-like line referencing each other stem, keyed by normalised stem."""
    found = {}
    for number, _raw, code, _bare in _lines_of(path, text):
        stripped = code.strip()
        if not (IMPORT_RE.match(stripped) or IMPORT_ANY_RE.search(stripped)):
            continue
        for token in re.findall(r"[A-Za-z_][\w.:-]*", stripped):
            for piece in re.split(r"[/\\]|::", token):
                stem = piece.rsplit(".", 1)[0] if "." in piece else piece
                if stem and stem.lower() not in ("import", "from", "using", "require", "include", "use", "pub", "crate", "super", "self", "mod", "as", "in"):
                    found.setdefault(re.sub(r"[^a-z0-9]", "", stem.lower()), number)
    return found


def detect_cycles(files_map):
    """One tangled-coupling violation per mutual two-file import cycle in `files_map`."""
    items = []
    if isinstance(files_map, dict):
        items = list(files_map.items())
    elif files_map:
        for entry in files_map:
            if isinstance(entry, (list, tuple)) and len(entry) >= 2:
                items.append((entry[0], entry[1]))
    cleaned = {}
    refs = {}
    for path, text in items:
        key = _clean(UNSAFE_PATH.sub("_", str(path or ""))[:400])
        cleaned[key] = text
        refs[key] = _references(key, text)
    stems = {}
    for key in cleaned:
        base = key.rsplit("/", 1)[-1]
        stem = base.rsplit(".", 1)[0] if "." in base else base
        stems[re.sub(r"[^a-z0-9]", "", stem.lower())] = key
    out = []
    done = set()
    for path in sorted(cleaned):
        for norm, line_no in sorted(refs[path].items()):
            other = stems.get(norm)
            if not other or other == path:
                continue
            pair = tuple(sorted((path, other)))
            if pair in done:
                continue
            mine = re.sub(r"[^a-z0-9]", "", other.rsplit("/", 1)[-1].rsplit(".", 1)[0].lower())
            theirs = re.sub(r"[^a-z0-9]", "", path.rsplit("/", 1)[-1].rsplit(".", 1)[0].lower())
            if mine in refs[path] and theirs in refs.get(other, {}):
                done.add(pair)
                out.append(_violation(path, line_no, "tangled-coupling",
                                       f"mutual import cycle between {path} and {other}; each file depends on the other",
                                       "break the cycle by moving the shared types or logic into a third file both sides can import"))
    out.sort(key=lambda v: (v["path"], v["line"], v["category"]))
    return out


def _full_text(path, chunk, work):
    """(full text, added line set, is_new, net_added) for one diff file chunk."""
    added = diffplan.added_lines(chunk)
    added_set = {n for n, _line in added}
    try:
        added_count, removed_count = diffplan.count_lines(chunk)
    except Exception:
        added_count, removed_count = len(added), 0
    is_new = "new file mode" in chunk.split("\n@@", 1)[0] or "/dev/null" in chunk.split("\n@@", 1)[0]
    if work is not None:
        try:
            candidate = Path(work) / path
            if candidate.is_file() and not candidate.is_symlink():
                return candidate.read_text(encoding="utf-8", errors="replace"), added_set, is_new, added_count - removed_count
        except OSError:
            pass
    if not added:
        return "", added_set, is_new, added_count - removed_count
    lines = [""] * max(added_set)
    for number, line in added:
        lines[number - 1] = line
    return "\n".join(lines), added_set, is_new, added_count - removed_count


def analyze_pr(repo, diff, work=None):
    """Deterministic Spaghetti Guard scan of a pull request diff."""
    if not applies(repo):
        return {"repo": repo, "applies": False, "violations": [], "blocking_reasons": [], "summary": ""}
    violations = []
    seen = set()
    files_map = {}
    for path, text in diffplan.split_files(diff or ""):
        cleaned = _clean(UNSAFE_PATH.sub("_", path)[:400])
        if not product(cleaned):
            continue
        body, added_set, is_new, net_added = _full_text(cleaned, text, work)
        files_map[cleaned] = body
        for hit in scan_file(cleaned, body, only_lines=added_set, is_new=is_new, net_added=net_added):
            key = (hit["path"], hit["line"], hit["category"])
            if key not in seen and len(violations) < MAX_VIOLATIONS:
                seen.add(key)
                violations.append(hit)
    for hit in detect_cycles(files_map):
        key = (hit["path"], hit["line"], hit["category"])
        if key not in seen and len(violations) < MAX_VIOLATIONS:
            seen.add(key)
            violations.append(hit)
    try:
        import codegraph_health
        saved = getattr(codegraph_health, "load", None) or getattr(codegraph_health, "saved_report", None) or getattr(codegraph_health, "load_saved", None)
        if saved is not None:
            saved(repo)
    except Exception:
        pass
    violations.sort(key=lambda v: (v["path"], v["line"], v["category"]))
    counts = ", ".join(f"{c}: {sum(1 for v in violations if v['category'] == c)}" for c in CATEGORIES if any(v["category"] == c for v in violations))
    summary = (f"{len(violations)} blocking Spaghetti Guard violation(s) ({counts}): deeply nested control flow, giant "
               "functions, god files and tangled coupling must be simplified before merge."
               if violations else
               "No Spaghetti Guard violations: no deep nesting, giant functions, god files or tangled coupling found in this diff.")
    return {"repo": repo, "applies": True, "violations": violations,
            "blocking_reasons": [f"{v['path']}:{v['line']} [{v['category']}] {v['explanation']}" for v in violations],
            "summary": summary, "at": time.time()}


def finding(hit):
    """A high-severity blocking finding for one violation, compatible with findings.py/blocking.py."""
    return {"severity": "high", "kind": "correctness", "path": hit["path"], "line": hit["line"],
            "title": f"Spaghetti Guard ({hit['category']}): {hit['explanation']}"[:120],
            "detail": f"`{hit['path']}:{hit['line']}` — `{hit['category']}`: {hit['explanation']} Replace with: {hit['replacement']}"}


def _covers(f, violation):
    """True when finding `f` already reports `violation`."""
    if f.get("path") != violation["path"] or not f.get("line") or f.get("hold"):
        return False
    if f["line"] == violation["line"]:
        return True
    return abs(int(f["line"]) - int(violation["line"])) <= 2 and bool(SPAGHETTI_FINDING_RE.search(str(f.get("title") or "")))


def uncovered(violations, new_findings, prev_findings, stored_findings):
    """Violations not already reported by a finding at the same file:line."""
    standing = [f for f in (stored_findings or ()) if isinstance(f, dict) and f.get("status") in ("open", "partial", "dismissed")]
    known = [f for f in (new_findings or ()) if isinstance(f, dict)] + standing \
        + [f for f in (prev_findings or ()) if isinstance(f, dict) and f.get("path") and f.get("line")]
    return [v for v in (violations or ()) if not any(_covers(f, v) for f in known)]


def prompt_block(repo, report):
    """Prompt instructions for the AI reviewer when the guard applies."""
    if not applies(repo):
        return ""
    violations = (report or {}).get("violations") or []
    lines = [
        "<spaghetti_guard>",
        f"Spaghetti Guard (blocking commit status `{STATUS}`) applies to {repo}. Keep code flat, small and loosely coupled. Enforce all four rules:",
        f"1. deep-nesting: no control-flow nesting at depth {MAX_NESTING} or more inside a function; use guard clauses, early returns or extracted helpers.",
        f"2. giant-function: no function over {MAX_FUNC_LINES} lines or with {MAX_BRANCHES} or more decision branches; split it into smaller focused helpers.",
        f"3. god-file: no file over {MAX_FILE_LINES} lines or with {MAX_IMPORTS} or more distinct imports; split the file by responsibility.",
        f"4. tangled-coupling: no function or constructor with {MAX_PARAMS} or more parameters, and no mutual import cycles between two files; use a parameter object or a shared third module.",
        "Allowed (do not flag): clean small functions, tests under tests/, and a small touch to an existing big file that adds fewer than "
        f"{GOD_FILE_NET_ADD} net lines without making it a god file.",
    ]
    if violations:
        lines.append("Deterministic Spaghetti Guard hits in this diff (file:line [category] explanation -> replacement):")
        lines += [f"- {v['path']}:{v['line']} [{v['category']}] {v['explanation']} -> {v['replacement']}" for v in violations[:30]]
        lines.append("For every violation above that you confirm, raise a high-severity correctness finding at the exact file:line whose title/detail name the "
                     "category (deep-nesting | giant-function | god-file | tangled-coupling), say in plain English what is tangled, "
                     "and name the simplification (extract helper, split file/function, parameter object, or break the import cycle) that should replace it.")
    else:
        lines.append("Deterministic scan: 0 Spaghetti Guard hits in this diff. Do NOT hand-count lines, branches, parameters, or imports or raise "
                     "deep-nesting / giant-function / god-file / tangled-coupling findings when the deterministic scan passed.")
    lines.append("</spaghetti_guard>")
    return "\n" + "\n".join(lines) + "\n"


def section(violations, sanitize):
    """Markdown review-comment section listing each blocking violation."""
    if not violations:
        return ""
    def clean(value):
        """Sanitised one-line text for the section."""
        text = _plain(value, limit=1000)
        return sanitize(text) if sanitize else text
    rows = "\n".join(f"- `{clean(v['path'])}:{v['line']}` [{clean(v['category'])}] {clean(v['explanation'])} "
                     f"Replace with: {clean(v['replacement'])}." for v in violations)
    return ("### Spaghetti Guard (blocking)\n" + rows +
            "\n\nEach one blocks this pull request until the code is flattened, split or decoupled as described, or the finding is dismissed with a reason.")


def _path(repo, number):
    """The per-pull-request report path under PR.DATA."""
    slug = str(repo or "").replace("/", "__")
    return PR.DATA / "spaghetti-guard" / slug / f"{int(number)}.json"


def save(repo, number, sha, report):
    """Saves `report` for `(repo, number)` at `sha` and returns the saved payload, or None."""
    if not PR or not report:
        return None
    p = _path(repo, number)
    p.parent.mkdir(parents=True, exist_ok=True)
    payload = dict(report, repo=repo, number=int(number), sha=str(sha or ""))
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, separators=(",", ":")), encoding="utf-8")
    os.replace(tmp, p)
    return payload


def load(repo, number, sha=None):
    """The saved report for `(repo, number)` at `sha` when given, else None."""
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
    """Compute `(state, description)` for the `pr-review/spaghetti-guard` GitHub commit status."""
    if not report:
        return "success", "No spaghetti-code violations detected"
    reasons = list(report.get("blocking_reasons") or ())
    if not reasons and report.get("violations"):
        reasons = [f"{len(report['violations'])} Spaghetti Guard violation(s)"]
    guard_high = [
        f for f in (open_findings or ())
        if isinstance(f, dict)
        and f.get("status") in ("open", "partial")
        and f.get("severity") == "high"
        and not f.get("explained")
        and SPAGHETTI_FINDING_RE.search(f"{f.get('title') or ''} {f.get('detail') or ''} {f.get('kind') or ''}")
    ]
    if guard_high and not reasons:
        reasons.append(f"{len(guard_high)} high-severity Spaghetti Guard finding{'s' if len(guard_high) != 1 else ''}")
    if reasons:
        return "failure", ("Spaghetti Guard: " + "; ".join(reasons))[:140]
    return "success", "No spaghetti-code violations detected"


def publish(repo, number, sha, report, open_findings=()):
    """Post `pr-review/spaghetti-guard` commit status on GitHub for `(repo, sha)`."""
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
        errorlog.report("github", "Posting Spaghetti Guard commit status failed", exc, repo=repo, number=number, sha=sha)
        return False
    except Exception as exc:
        errorlog.report("github", "Posting Spaghetti Guard commit status failed", exc, repo=repo, number=number, sha=sha)
        return False
    PUBLISHED[key] = (state, desc)
    if isinstance(gate_pub, dict):
        gate_pub[key] = (state, desc)
    PR.trim(PUBLISHED)
    return True
