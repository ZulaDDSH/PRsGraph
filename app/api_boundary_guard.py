"""Blocking API Boundary Guard for example-org/example-repo (`pr-review/api-boundary-guard`)."""
import fnmatch
import json
import os
import re
import time
import urllib.error
import urllib.parse
from pathlib import Path

import diffplan
import errorlog
import radicle_guard
from comment_format import UNSAFE_PATH
from goals import clean_path
from one_off_scan import split_line

PR = None
STATUS = "pr-review/api-boundary-guard"
CONFIG_PATH = ".pr-review/api-boundaries.json"
TARGET_REPOS = ()
WRAPPER_REPOS = ()
CATEGORIES = ("native-pinvoke-bypass", "direct-host-api", "radicle-gateway-bypass", "custom-boundary", "unwrapped-radicle-native")
PUBLISHED = {}
MAX_VIOLATIONS = 50

PINVOKE_RE = re.compile(r"\[DllImport\b|\[LibraryImport\b|\bNativeLibrary\s*\.\s*(?:Load|TryLoad)\b|\bRadicleNative\s*\.")
HOST_API_RE = re.compile(r"\bGodot\s*\.\s*FileAccess\b|\bFileAccess\s*\.\s*Open\b|\bGodot\s*\.\s*DirAccess\b|\bDirAccess\s*\.\s*Open\b|\bOS\s*\.\s*(?:Execute|ShellOpen)\b|\bProcess\s*\.\s*Start\b|\bnew\s+ProcessStartInfo\b|\bnew\s+HttpClient\b")
GATEWAY_RE = re.compile(r"\busing\s+Radicle\s*\.\s*Interop\s*;|\bRadicleEnvironment\s*\.|\bRadicleNative\s*\.|\bRadicleHandle\b")
BOUNDARY_FINDING_RE = re.compile(r"\b(?:api[ -]?boundary|native-pinvoke-bypass|direct-host-api|radicle-gateway-bypass|custom-boundary|unwrapped-radicle-native)\b", re.I)
HOST_PREFIXES = ("opencw/opencw.combat/", "opencw/opencw.simulation/", "opencw/opencw.dialogue/", "opencw/opencw.papyrus/", "opencw/opencw.ui/")
GATEWAY_PREFIXES = ("opencw/opencw.ui/", "opencw/opencw.combat/", "opencw/scripts/", "scripts/")
NATIVE_DECL_RE = re.compile(r"\bpublic\s+static\s+(?:unsafe\s+)?(?:partial|extern)\s+[\w<>?*,\s]+\s+([A-Z][A-Za-z0-9_]*)\s*\(")
LIFECYCLE_SKIP_RE = re.compile(r"^(?:Abi\w*|LastError\w*|Free\w*|.*(?:Free|Destroy|Dispose|Release))$")


def applies(repo, config=None):
    """True when the API Boundary Guard applies to `repo` or `config` has rules."""
    wanted = {r.lower() for r in TARGET_REPOS} | {r.lower() for r in WRAPPER_REPOS}
    wanted |= {r.strip().lower() for r in os.environ.get("API_BOUNDARY_GUARD_REPOS", "").split(",") if r.strip()}
    if str(repo or "").strip().lower() in wanted:
        return True
    return bool(config and isinstance(config, dict) and (config.get("rules") or ()))


def _clean(p):
    return clean_path(str(p or "").replace("\\", "/"))


def _plain(value, limit=200):
    return " ".join(str(value).replace("<", "").replace(">", "").split())[:limit]


def _strings(value):
    return [x for x in (value or ()) if isinstance(x, str) and x] if isinstance(value, (list, tuple)) else []


def _glob_match(path, pattern):
    """True when `path` matches one glob `pattern` in repo-relative form."""
    p = _clean(path)
    pat = str(pattern or "").replace("\\", "/").strip()
    if not pat:
        return False
    if fnmatch.fnmatchcase(p, pat) or fnmatch.fnmatchcase(p, "*/" + pat) or fnmatch.fnmatchcase(p, "/" + pat):
        return True
    if fnmatch.fnmatchcase(p.rsplit("/", 1)[-1], pat):
        return True
    bare = pat.rstrip("/")
    return p == bare or p.startswith(bare + "/") or ("/" + bare + "/") in ("/" + p)


def _matches_any(path, patterns):
    return any(_glob_match(path, pat) for pat in (patterns or ()))


def parse_config(raw):
    """Parses the api-boundaries JSON object or rule list, skipping invalid entries safely."""
    try:
        data = raw if isinstance(raw, (dict, list)) else json.loads(raw)
    except (ValueError, TypeError):
        return {}
    if isinstance(data, list):
        data = {"rules": data}
    if not isinstance(data, dict):
        return {}
    rules = []
    for entry in data.get("rules") or ():
        if not isinstance(entry, dict):
            continue
        rid = entry.get("id")
        pattern = entry.get("pattern")
        if not isinstance(rid, str) or not rid.strip() or not isinstance(pattern, str) or not pattern or len(pattern) > 300:
            continue
        try:
            re.compile(pattern)
        except re.error:
            continue
        category = entry.get("category") if entry.get("category") in CATEGORIES else "custom-boundary"
        rules.append({"id": rid, "pattern": pattern, "category": category,
                      "allowedPaths": _strings(entry.get("allowedPaths")),
                      "targetPaths": _strings(entry.get("targetPaths")),
                      "explanation": entry.get("explanation") if isinstance(entry.get("explanation"), str) else "",
                      "replacement": entry.get("replacement") if isinstance(entry.get("replacement"), str) else ""})
    return {"rules": rules, "skipPaths": _strings(data.get("skipPaths"))}


def load_config(repo, ref):
    """(config, note for the review) from api-boundaries.json at `ref`: {} on 404, None on error."""
    try:
        raw = PR.gh(f"/repos/{repo}/contents/{CONFIG_PATH}?ref={urllib.parse.quote(str(ref), safe='')}", accept="application/vnd.github.raw")
        return parse_config(raw), ""
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return {}, ""
        why = f"GitHub answered {exc.code}"
    except Exception as exc:
        why = type(exc).__name__
    return None, f"{CONFIG_PATH} could not be read ({why}), so the API boundary scan was skipped."


def load_local_config(root):
    """The local api-boundaries config under `root`, or {} when missing, a symlink or invalid."""
    target = Path(root) / CONFIG_PATH
    if target.is_symlink() or not target.is_file():
        return {}
    try:
        return parse_config(target.read_text(encoding="utf-8", errors="replace"))
    except OSError:
        return {}


def product(path, skip=()):
    """True for a Radicle product C# file that also matches none of the `skip` globs."""
    if not radicle_guard.product(path):
        return False
    return not _matches_any(path, skip)


def _violation(path, line, category, explanation, replacement):
    return {"path": path, "line": int(line), "category": category,
            "explanation": _plain(explanation) or category, "replacement": _plain(replacement) or "Use the sanctioned wrapper service for this API."}


def _native_allowed(low):
    base = low.rsplit("/", 1)[-1]
    return bool(low.startswith("native/") or "/native/" in low or "radicle.interop/" in low or low.startswith("radicle.interop/")
                or "/radicle.interop/" in low or base == "childguard.cs")


def _gateway_allowed(low):
    return "radicle" in low or "gateway" in low or "/records/" in low


def scan_lines(path, numbered_lines, config=None, builtin=True):
    """Blocking violations for `(line_no, line)` pairs in one file under the built-in and custom rules."""
    cleaned = _clean(UNSAFE_PATH.sub("_", str(path or ""))[:400])
    low = cleaned.lower()
    rules = []
    for rule in (config or {}).get("rules") or () if isinstance(config, dict) else ():
        if isinstance(rule, dict) and isinstance(rule.get("pattern"), str):
            try:
                rules.append((rule, re.compile(rule["pattern"])))
            except re.error:
                continue
    in_host = low.startswith(HOST_PREFIXES) and "/services/" not in low and not low.startswith("opencw/services/")
    in_gateway = low.startswith(GATEWAY_PREFIXES)
    out = []
    seen = set()

    def add(line_no, category, explanation, replacement):
        key = (line_no, category)
        if key not in seen:
            seen.add(key)
            out.append(_violation(cleaned, line_no, category, explanation, replacement))

    for line_no, line in numbered_lines or ():
        code = split_line(str(line), cleaned)[0]
        if not code.strip():
            continue
        if builtin:
            m = PINVOKE_RE.search(code)
            if m and not _native_allowed(low):
                add(line_no, "native-pinvoke-bypass",
                    f"native P/Invoke bypass via {m.group(0)} outside the sanctioned native interop layer",
                    "Radicle.Interop / the sanctioned native wrapper in Radicle.Interop (or native/ChildGuard.cs) instead of a direct P/Invoke or native load")
            m = HOST_API_RE.search(code)
            if m and in_host:
                add(line_no, "direct-host-api",
                    f"direct host API call via {m.group(0)} in gameplay/UI code instead of an OpenCw service wrapper",
                    "the OpenCw service wrapper (Services layer) for host OS, IO and HTTP calls instead of a direct Godot/OS/Process/HttpClient call")
            m = GATEWAY_RE.search(code)
            if m and in_gateway and not _gateway_allowed(low):
                add(line_no, "radicle-gateway-bypass",
                    f"direct Radicle FFI use via {m.group(0)} outside the sanctioned gateway/reader adapters",
                    "the sanctioned Radicle gateway/reader adapter (a Radicle/Gateway file or Records reader) instead of calling Radicle.Interop FFI directly")
        for rule, compiled in rules:
            if rule.get("targetPaths") and not _matches_any(cleaned, rule["targetPaths"]):
                continue
            if _matches_any(cleaned, rule.get("allowedPaths")):
                continue
            if compiled.search(code):
                add(line_no, rule.get("category") if rule.get("category") in CATEGORIES else "custom-boundary",
                    rule.get("explanation") or f"custom API boundary rule {rule.get('id') or ''} matched this call".strip(),
                    rule.get("replacement") or "Use the sanctioned wrapper service named by this boundary rule instead of calling this API directly.")
    out.sort(key=lambda v: (v["path"], v["line"], v["category"]))
    return out


def _is_radicle_native(path):
    """True when `path` names a RadicleNative.g.cs file."""
    cleaned = _clean(UNSAFE_PATH.sub("_", str(path or ""))[:400])
    return cleaned.rsplit("/", 1)[-1].lower() == "radiclenative.g.cs"


def _parent_dir(path):
    """The repo-relative parent directory of `path`, or an empty string at the root."""
    cleaned = _clean(UNSAFE_PATH.sub("_", str(path or ""))[:400])
    return cleaned.rsplit("/", 1)[0] if "/" in cleaned else ""


def _is_radicle_wrapper(path):
    """True when `path` is a non-test C# file that can hold a Radicle.Interop wrapper."""
    cleaned = _clean(UNSAFE_PATH.sub("_", str(path or ""))[:400])
    low = cleaned.lower()
    base = low.rsplit("/", 1)[-1]
    parts = set(low.split("/"))
    return bool(low.endswith(".cs") and base != "radiclenative.g.cs" and not base.endswith("tests.cs")
                and not parts & {"obj", "bin", "tests"})


def _native_methods(numbered_lines):
    """`(line_no, name)` for every non-lifecycle native declaration among numbered lines."""
    out = []
    for line_no, line in numbered_lines or ():
        match = NATIVE_DECL_RE.search(str(line))
        if match and not LIFECYCLE_SKIP_RE.match(match.group(1)):
            out.append((int(line_no), match.group(1)))
    return out


def _diff_items(diff_files):
    """Normalizes diff files given as a diff string, a mapping, pairs, or plain paths to `(path, text)` pairs."""
    if isinstance(diff_files, str):
        return list(diffplan.split_files(diff_files))
    if isinstance(diff_files, dict):
        return [(str(path), str(text or "")) for path, text in diff_files.items()]
    items = []
    for entry in diff_files or ():
        if isinstance(entry, (list, tuple)) and entry:
            items.append((str(entry[0]), str(entry[1] or "") if len(entry) > 1 else ""))
        elif isinstance(entry, str):
            items.append((entry, ""))
    return items


def _read_under(work, rel_path):
    """The text of `rel_path` under `work`, or an empty string when it cannot be read safely."""
    if work is None:
        return ""
    target = Path(work) / _clean(rel_path)
    if target.is_symlink() or not target.is_file():
        return ""
    try:
        return target.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _numbered_for(path, text, work):
    """The numbered lines to inspect for a native file: added diff lines, plain lines, or the file on disk."""
    body = str(text or "")
    if "@@ " in body or body.startswith("diff --git "):
        return diffplan.added_lines(body)
    if body:
        return list(enumerate(body.splitlines(), 1))
    on_disk = _read_under(work, path)
    return list(enumerate(on_disk.splitlines(), 1)) if on_disk else []


def _in_parent_tree(path, parent):
    """True when `path` lives directly in `parent` or any subdirectory under `parent`."""
    p = _parent_dir(path).lower()
    if not parent:
        return True
    return p == parent or p.startswith(parent + "/")


def _wrapper_corpus(native_path, items, work):
    """Wrapper C# text from the same directory tree in the diff and on disk under `work`."""
    parent = _parent_dir(native_path).lower()
    corpus = [text for path, text in items if _is_radicle_wrapper(path) and _in_parent_tree(path, parent) and text]
    if work is not None:
        folder = Path(work) / _parent_dir(native_path) if _parent_dir(native_path) else Path(work)
        if folder.is_dir():
            root = Path(work)
            for candidate in sorted(folder.rglob("*.cs")):
                if candidate.is_symlink() or not candidate.is_file():
                    continue
                try:
                    rel = candidate.relative_to(root).as_posix()
                except ValueError:
                    continue
                if _in_parent_tree(rel, parent) and _is_radicle_wrapper(rel):
                    try:
                        corpus.append(candidate.read_text(encoding="utf-8", errors="replace"))
                    except OSError:
                        continue
    return "\n".join(corpus)


def _unwrapped_violations(native_path, methods, corpus):
    """Blocking violations for native methods with no `RadicleNative.<name>` call in the wrapper corpus."""
    cleaned = _clean(UNSAFE_PATH.sub("_", str(native_path or ""))[:400])
    out = []
    for line_no, name in methods or ():
        if not re.search(rf"\bRadicleNative\s*\.\s*{re.escape(name)}\b", corpus or ""):
            out.append(_violation(cleaned, line_no, "unwrapped-radicle-native",
                                   f"native Radicle export {name} in RadicleNative.g.cs has no public C# wrapper in Radicle.Interop",
                                   f"Add a thin public C# wrapper method in Radicle.Interop (for example GameplayRules.cs or RadicleEnvironment.cs) that calls RadicleNative.{name}(...) with unit tests"))
    return out


def check_unwrapped_natives(diff_files, work=None):
    """Blocking violations for RadicleNative.g.cs exports in `diff_files` with no public wrapper in the same Radicle.Interop directory."""
    items = _diff_items(diff_files)
    out = []
    seen = set()
    for path, text in items:
        if not _is_radicle_native(path):
            continue
        cleaned = _clean(UNSAFE_PATH.sub("_", path)[:400])
        methods = _native_methods(_numbered_for(path, text, work))
        corpus = _wrapper_corpus(cleaned, items, work)
        for hit in _unwrapped_violations(cleaned, methods, corpus):
            key = (hit["path"], hit["line"], hit["category"])
            if key not in seen:
                seen.add(key)
                out.append(hit)
    out.sort(key=lambda v: (v["path"], v["line"], v["category"]))
    return out


def scan_unwrapped_natives_in_repo(root, scope=""):
    """Blocking violations for every declared RadicleNative.g.cs export under `root`/`scope` with no public wrapper on disk."""
    root_path = Path(root)
    base = (root_path / (scope or "")).resolve() if scope else root_path
    if scope and (base != root_path.resolve() and root_path.resolve() not in base.parents or not base.exists()):
        return []
    if not base.exists():
        return []
    out = []
    seen = set()
    candidates = sorted(base.rglob("*")) if base.is_dir() else [base]
    for candidate in candidates:
        if candidate.is_symlink() or not candidate.is_file() or candidate.name.lower() != "radiclenative.g.cs":
            continue
        try:
            rel = candidate.relative_to(root_path).as_posix()
        except ValueError:
            rel = candidate.relative_to(base).as_posix()
        parts = set(_clean(rel).lower().split("/"))
        if parts & {"obj", "bin"}:
            continue
        try:
            if candidate.stat().st_size > 1_000_000:
                continue
            body = candidate.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        methods = _native_methods(list(enumerate(body.splitlines(), 1)))
        corpus = _wrapper_corpus(rel, [], root_path)
        for hit in _unwrapped_violations(rel, methods, corpus):
            key = (hit["path"], hit["line"], hit["category"])
            if key not in seen:
                seen.add(key)
                out.append(hit)
    out.sort(key=lambda v: (v["path"], v["line"], v["category"]))
    return out


def analyze_pr(repo, diff, config=None, work=None):
    """Deterministic API Boundary Guard scan of a pull request diff."""
    if not applies(repo, config):
        return {"repo": repo, "applies": False, "violations": [], "blocking_reasons": [], "summary": ""}
    skip = (config or {}).get("skipPaths") or () if isinstance(config, dict) else ()
    violations = []
    seen = set()
    files = list(diffplan.split_files(diff or ""))
    for path, text in files:
        cleaned = _clean(UNSAFE_PATH.sub("_", path)[:400])
        if not product(cleaned, skip=skip):
            continue
        for hit in scan_lines(cleaned, diffplan.added_lines(text), config=config):
            key = (hit["path"], hit["line"], hit["category"])
            if key not in seen and len(violations) < MAX_VIOLATIONS:
                seen.add(key)
                violations.append(hit)
    trigger = str(repo or "").strip().lower() in {r.lower() for r in WRAPPER_REPOS}
    if not trigger:
        trigger = any(_is_radicle_native(path) for path, _text in files)
    if trigger:
        for hit in check_unwrapped_natives(files, work=work):
            key = (hit["path"], hit["line"], hit["category"])
            if key not in seen and len(violations) < MAX_VIOLATIONS:
                seen.add(key)
                violations.append(hit)
    violations.sort(key=lambda v: (v["path"], v["line"], v["category"]))
    counts = ", ".join(f"{c}: {sum(1 for v in violations if v['category'] == c)}" for c in CATEGORIES if any(v["category"] == c for v in violations))
    summary = (f"{len(violations)} blocking API Boundary Guard violation(s) ({counts}): native P/Invoke, direct host API, "
               "Radicle gateway bypasses and custom boundary rules must go through the sanctioned wrappers."
               if violations else
               "No API Boundary Guard violations: no native P/Invoke bypasses, direct host API calls, Radicle gateway bypasses or custom boundary hits found.")
    return {"repo": repo, "applies": True, "violations": violations,
            "blocking_reasons": [f"{v['path']}:{v['line']} [{v['category']}] {v['explanation']}" for v in violations],
            "summary": summary, "at": time.time()}


def finding(hit):
    """A high-severity blocking finding for one violation, compatible with findings.py/blocking.py."""
    return {"severity": "high", "kind": "correctness", "path": hit["path"], "line": hit["line"],
            "title": f"API Boundary Guard ({hit['category']}): {hit['explanation']}"[:120],
            "detail": f"`{hit['path']}:{hit['line']}` — `{hit['category']}`: {hit['explanation']} Replace with: {hit['replacement']}"}


def _covers(f, violation):
    if f.get("path") != violation["path"] or not f.get("line") or f.get("hold"):
        return False
    if f["line"] == violation["line"]:
        return True
    return abs(int(f["line"]) - int(violation["line"])) <= 2 and bool(BOUNDARY_FINDING_RE.search(str(f.get("title") or "")))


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
        "<api_boundary_guard>",
        f"API Boundary Guard (blocking commit status `{STATUS}`) applies to {repo}. "
        "Native, host and Radicle FFI APIs must be reached only through the sanctioned wrapper services. Enforce all five rules:",
        "1. native-pinvoke-bypass: no [DllImport, [LibraryImport, NativeLibrary.Load/TryLoad or RadicleNative. outside native/, Radicle.Interop/ or ChildGuard.cs; use Radicle.Interop instead.",
        "2. direct-host-api: no Godot.FileAccess/DirAccess, OS.Execute/ShellOpen, Process.Start, new ProcessStartInfo or new HttpClient in OpenCw.Combat, OpenCw.Simulation, OpenCw.Dialogue, OpenCw.Papyrus or OpenCw.Ui; use the OpenCw service wrappers instead.",
        "3. radicle-gateway-bypass: no using Radicle.Interop;, RadicleEnvironment., RadicleNative. or RadicleHandle in OpenCw.Ui, OpenCw.Combat or opencw/scripts/ outside the sanctioned Radicle/Gateway/Records adapters; use the gateway/reader instead.",
        "4. custom-boundary: obey every rule in .pr-review/api-boundaries.json, respecting targetPaths and allowedPaths.",
        "5. unwrapped-radicle-native: every new RadicleNative.g.cs export must have a public C# wrapper in Radicle.Interop that calls it.",
        "Allowed (do not flag): P/Invoke inside Radicle.Interop/ or native/; host API calls inside Services wrappers; Radicle gateway readers in files or folders named Radicle, Gateway or Records; tests under tests/.",
    ]
    if violations:
        lines.append("Deterministic API Boundary Guard hits in this diff (file:line [category] explanation -> replacement):")
        lines += [f"- {v['path']}:{v['line']} [{v['category']}] {v['explanation']} -> {v['replacement']}" for v in violations[:30]]
    else:
        lines.append("Deterministic scan: no API Boundary Guard hits in this diff; still check the five rules above by eye.")
    lines.append("For every violation you confirm, raise a high-severity correctness finding at the exact file:line whose title/detail name the "
                 "category (native-pinvoke-bypass | direct-host-api | radicle-gateway-bypass | custom-boundary | unwrapped-radicle-native), say in plain English what is bypassed, "
                 "and name the sanctioned wrapper (Radicle.Interop, the Radicle gateway/reader, or the OpenCw Services wrapper) that should replace it.")
    lines.append("</api_boundary_guard>")
    return "\n" + "\n".join(lines) + "\n"


def section(violations, sanitize):
    """Markdown review-comment section listing each blocking violation."""
    if not violations:
        return ""
    def clean(value):
        text = _plain(value, limit=1000)
        return sanitize(text) if sanitize else text
    rows = "\n".join(f"- `{clean(v['path'])}:{v['line']}` [{clean(v['category'])}] {clean(v['explanation'])} "
                     f"Replace with: {clean(v['replacement'])}." for v in violations)
    return ("### API Boundary Guard (blocking)\n" + rows +
            "\n\nEach one blocks this pull request until the code goes through the sanctioned wrapper "
            "(Radicle.Interop, the Radicle gateway/reader, or the OpenCw Services wrapper), or the finding is dismissed with a reason.")


def _path(repo, number):
    slug = str(repo or "").replace("/", "__")
    return PR.DATA / "api-boundary-guard" / slug / f"{int(number)}.json"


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
    """Compute `(state, description)` for the `pr-review/api-boundary-guard` GitHub commit status."""
    if not report:
        return "success", "No API boundary bypasses detected"
    reasons = list(report.get("blocking_reasons") or ())
    if not reasons and report.get("violations"):
        reasons = [f"{len(report['violations'])} API Boundary Guard violation(s)"]
    guard_high = [
        f for f in (open_findings or ())
        if isinstance(f, dict)
        and f.get("status") in ("open", "partial")
        and f.get("severity") == "high"
        and not f.get("explained")
        and BOUNDARY_FINDING_RE.search(f"{f.get('title') or ''} {f.get('detail') or ''} {f.get('kind') or ''}")
    ]
    if guard_high and not reasons:
        reasons.append(f"{len(guard_high)} high-severity API Boundary Guard finding{'s' if len(guard_high) != 1 else ''}")
    if reasons:
        return "failure", ("API Boundary Guard: " + "; ".join(reasons))[:140]
    return "success", "No API boundary bypasses detected"


def publish(repo, number, sha, report, open_findings=()):
    """Post `pr-review/api-boundary-guard` commit status on GitHub for `(repo, sha)`."""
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
        errorlog.report("github", "Posting API Boundary Guard commit status failed", exc, repo=repo, number=number, sha=sha)
        return False
    except Exception as exc:
        errorlog.report("github", "Posting API Boundary Guard commit status failed", exc, repo=repo, number=number, sha=sha)
        return False
    PUBLISHED[key] = (state, desc)
    if isinstance(gate_pub, dict):
        gate_pub[key] = (state, desc)
    PR.trim(PUBLISHED)
    return True
