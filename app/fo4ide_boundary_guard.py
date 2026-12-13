"""Blocking FO4IDE Frontend-vs-Radicle Boundary Guard (`pr-review/fo4ide-boundary-guard`). pr_review sets PR."""
import json
import os
import re
import time
import urllib.error
import urllib.parse
from pathlib import Path

import diffplan

PR = None
STATUS = "pr-review/fo4ide-boundary-guard"
REPOS = ()
CONFIG_PATH = ".pr-review/fo4ide-boundary.json"
MAX_VIOLATIONS = 50
MAX_CONFIG_BYTES = 128 * 1024
PUBLISHED = {}
CATEGORIES = (
    "raw-subrecord-bytes",
    "direct-fo4-binary-io",
    "hardcoded-bethesda-list",
    "fo4-bitflags-in-web",
    "web-domain-engine",
    "radicle-host-leak",
)

UNSAFE_PATH = re.compile(r"[\r\n\t\x00-\x1f]")
CTRL = re.compile(r"[\r\n\t\x00-\x1f]+")
TEST_PATH = re.compile(r"(^|/)(tests?|__tests__|fixtures|screenshots|target)/|\.(?:test|spec)\.[jt]sx?$|Tests?\.(?:cpp|hpp|h)$|_tests?\.rs$", re.I)
COMMENT_ONLY = re.compile(r"^\s*(//|/\*|\*)")

NATIVE_SCOPE = re.compile(r"^PluginEditTool/native/(?:apps/fo4ide|include/fo4ide|src)/.*\.(?:cpp|hpp|h)$", re.I)
TAURI_RUST_SCOPE = re.compile(
    r"^(?:PluginEditTool/rust-host/(?:crates/(?:fo4ide-desktop|fo4ide-host)|src)/|(?:[^/]+/)*src-tauri/src/).*\.rs$",
    re.I,
)
WEB_SCOPE = re.compile(r"^PluginEditTool/(?:web|rust-host/frontend)/src/.*\.(?:ts|tsx)$", re.I)
RADICLE_SCOPE = re.compile(r"^Radicle/.*\.(?:cpp|hpp|h|rs)$", re.I)
HOST_PLUMBING_PATH = re.compile(
    r"(^|/)(?:Settings[^/]*|AssistantService|ServiceTargets|WebView[^/]*|Mcp[^/]*|Http[^/]*|Rpc[^/]*|Updater[^/]*|AutoUpdate[^/]*|FileDialog[^/]*|AppSettings[^/]*)\.(?:cpp|hpp|h|rs)$",
    re.I,
)

RAW_SUBRECORD_RE = re.compile(r"\b(?:subrecord\.data|subrecords\.push_back|read_u(?:16|32|64)|read_f32|write_u(?:16|32|64)|write_f32|FourCC)\b")
RUST_RAW_SUBRECORD_RE = re.compile(r"\b(?:subrecord\.data|subrecords\.push|from_le_bytes|to_le_bytes|read_u(?:16|32|64)|read_f32|write_u(?:16|32|64)|write_f32|FourCC)\b")
FO4_EXT_IO_RE = re.compile(
    r"\b(?:std::(?:i|o)?fstream|fopen)\b[^\n]*\.(?:esm|esp|esl|ba2|nif|dds|bgsm|bgem|hkx|pex|fuz|lip|tri)\b",
    re.I,
)
DIRECT_BIN_IO_RE = re.compile(
    r"\bstd::(?:i|o)?fstream\b[^\n]*\bbinary\b|\bbinary\b[^\n]*\bstd::(?:i|o)?fstream\b"
    r"|\b(?:std::(?:i|o)?fstream|fopen)\b[^\n]*\.(?:esm|esp|esl|ba2|nif|dds|bgsm|bgem|hkx|pex|fuz|lip|tri)\b",
    re.I,
)
RUST_DIRECT_BIN_IO_RE = re.compile(
    r"\b(?:File::open|File::create|OpenOptions|fs::read|fs::write|BufReader|BufWriter)\b[^\n]*\.(?:esm|esp|esl|ba2|nif|dds|bgsm|bgem|hkx|pex|fuz|lip|tri)\b"
    r"|\bmemmap2::Mmap\b",
    re.I,
)
RADICLE_HOST_LEAK_RE = re.compile(
    r"\b(?:ICoreWebView2\w*|WebView2\w*|tauri::|wry::|tao::|IFileOpenDialog|SHBrowseForFolder|SettingsOpenCode|AssistantService|ServiceTargets)\b"
    r'|["\']settings\.json["\']',
    re.I,
)
BETHESDA_LIST_RE = re.compile(
    r'"(?:fallout4|dlcrobot|dlccoast|dlcworkshop01|dlcworkshop02|dlcworkshop03|dlcnukaworld|dlcultrahighresolution)(?:\.esm|\.ba2)?"',
    re.I,
)
WEB_BITFLAGS_RE = re.compile(r"\{\s*bit\s*:\s*(?:0x[0-9a-fA-F]+|\d+)\s*,\s*label\s*:")
WEB_BINARY_RE = re.compile(r"\bnew\s+DataView\b|\bgetUint(?:16|32)\b|\bgetFloat32\b")
WEB_ENGINE_RE = re.compile(r"\bnew\s+Worker\b|\bWORKER_SOURCE\s*=")
FINDING_RE = re.compile(r"fo4ide boundary|subrecord|radicle|bitflag|binary|bethesda|web-domain-engine|radicle-host-leak", re.I)

DEFAULT_CONFIG = {"enabled": False, "skipPaths": []}


def _clean(path):
    return str(path or "").replace("\\", "/").lstrip("./")


def _plain(text, limit=300):
    return CTRL.sub(" ", str(text or "")).strip()[:limit]


def _default_repo(repo):
    wanted = {r.lower() for r in REPOS}
    wanted |= {r.strip().lower() for r in os.environ.get("FO4IDE_BOUNDARY_REPOS", "").split(",") if r.strip()}
    return str(repo or "").strip().lower() in wanted


def _match_any(path, patterns):
    for pat in patterns or ():
        try:
            if re.search(pat, path, re.I):
                return True
        except re.error:
            continue
    return False


def _parse_config(raw):
    if not raw or len(raw) > MAX_CONFIG_BYTES:
        return dict(DEFAULT_CONFIG), None
    try:
        data = json.loads(raw)
    except ValueError as exc:
        return dict(DEFAULT_CONFIG), f"Invalid {CONFIG_PATH}: {exc}"
    if not isinstance(data, dict):
        return dict(DEFAULT_CONFIG), f"Invalid {CONFIG_PATH}: expected a JSON object"
    skip = [str(p) for p in (data.get("skipPaths") or ()) if isinstance(p, str)]
    return {"enabled": data.get("enabled") is True, "skipPaths": skip}, None


def load_local_config(root):
    p = Path(root) / CONFIG_PATH
    if not p.is_file():
        return dict(DEFAULT_CONFIG)
    try:
        cfg, _ = _parse_config(p.read_text(encoding="utf-8", errors="replace"))
        return cfg
    except OSError:
        return dict(DEFAULT_CONFIG)


def load_config(repo, ref=None):
    if not PR or not repo:
        return dict(DEFAULT_CONFIG), None
    q = f"?ref={urllib.parse.quote(ref, safe='')}" if ref else ""
    try:
        raw = PR.gh(f"/repos/{repo}/contents/{CONFIG_PATH}{q}", accept="application/vnd.github.raw")
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return dict(DEFAULT_CONFIG), None
        return dict(DEFAULT_CONFIG), f"Could not read {CONFIG_PATH}: HTTP {exc.code}"
    except Exception as exc:
        return dict(DEFAULT_CONFIG), f"Could not read {CONFIG_PATH}: {exc}"
    text = raw.decode("utf-8", errors="replace") if isinstance(raw, (bytes, bytearray)) else str(raw or "")
    return _parse_config(text)


def applies(repo, config=None):
    if _default_repo(repo):
        return True
    return bool((config or {}).get("enabled"))


def product(path, skip=()):
    p = _clean(path)
    if not p or TEST_PATH.search(p):
        return False
    if _match_any(p, skip):
        return False
    return bool(NATIVE_SCOPE.search(p) or TAURI_RUST_SCOPE.search(p) or WEB_SCOPE.search(p) or RADICLE_SCOPE.search(p))


def _hit(path, line_no, category, explanation, replacement):
    return {"path": path, "line": int(line_no), "category": category, "explanation": explanation, "replacement": replacement}


def scan_lines(path, numbered_lines, config=None):
    cleaned = _clean(path)
    skip = (config or {}).get("skipPaths") or ()
    if not product(cleaned, skip=skip):
        return []
    is_native = bool(NATIVE_SCOPE.search(cleaned))
    is_tauri_rust = bool(TAURI_RUST_SCOPE.search(cleaned))
    is_web = bool(WEB_SCOPE.search(cleaned))
    is_radicle = bool(RADICLE_SCOPE.search(cleaned))
    is_plumbing = bool(HOST_PLUMBING_PATH.search(cleaned))
    out = []
    seen = set()
    for line_no, raw in numbered_lines:
        line = str(raw or "")
        if not line.strip() or COMMENT_ONLY.match(line):
            continue
        candidates = []
        if is_native:
            if RAW_SUBRECORD_RE.search(line):
                candidates.append((
                    "raw-subrecord-bytes",
                    "Manipulates raw Fallout 4 subrecord bytes directly inside FO4IDE frontend host",
                    "Move the subrecord/binary logic into Radicle (fo4::*) and call a typed Radicle API from FO4IDE",
                ))
            bin_io_re = FO4_EXT_IO_RE if is_plumbing else DIRECT_BIN_IO_RE
            if bin_io_re.search(line):
                candidates.append((
                    "direct-fo4-binary-io",
                    "Performs direct binary file I/O inside FO4IDE instead of Radicle",
                    "Route Fallout 4 plugin and asset file I/O through Radicle (fo4::io / fo4::archive / fo4::*)",
                ))
            if BETHESDA_LIST_RE.search(line):
                candidates.append((
                    "hardcoded-bethesda-list",
                    "Hardcodes official Bethesda/DLC plugin or archive names inside FO4IDE",
                    "Query Radicle's official-plugin/archive policy helper instead of duplicating master lists in FO4IDE",
                ))
        if is_tauri_rust:
            if RUST_RAW_SUBRECORD_RE.search(line):
                candidates.append((
                    "raw-subrecord-bytes",
                    "Manipulates raw Fallout 4 subrecord bytes directly inside Tauri Rust shell",
                    "Move the subrecord/binary logic into Radicle and call a typed Radicle API from src-tauri",
                ))
            if RUST_DIRECT_BIN_IO_RE.search(line):
                candidates.append((
                    "direct-fo4-binary-io",
                    "Performs direct Fallout 4 binary file I/O inside Tauri Rust shell instead of Radicle",
                    "Route Fallout 4 plugin and asset file I/O through Radicle instead of reading game files in src-tauri",
                ))
            if BETHESDA_LIST_RE.search(line):
                candidates.append((
                    "hardcoded-bethesda-list",
                    "Hardcodes official Bethesda/DLC plugin or archive names inside Tauri Rust shell",
                    "Query Radicle's official-plugin/archive policy helper instead of duplicating master lists in src-tauri",
                ))
        if is_web:
            if WEB_BITFLAGS_RE.search(line) or WEB_BINARY_RE.search(line):
                candidates.append((
                    "fo4-bitflags-in-web",
                    "Hardcodes Fallout 4 binary bitflags or binary parsing inside the React frontend",
                    "Expose flag/enum schema metadata from Radicle over RPC instead of duplicating Fallout 4 binary layouts in web/src",
                ))
            if WEB_ENGINE_RE.search(line):
                candidates.append((
                    "web-domain-engine",
                    "Runs a scripting or domain engine inside the web frontend",
                    "Move script execution and domain orchestration into Radicle and keep web/src strictly presentation + RPC",
                ))
        if is_radicle:
            if RADICLE_HOST_LEAK_RE.search(line):
                candidates.append((
                    "radicle-host-leak",
                    "Pulls desktop UI, app settings, or AI CLI host plumbing into Radicle",
                    "Keep Radicle strictly Fallout 4 domain logic; move desktop UI, settings.json, and AI/OpenCode CLI launching to PluginEditTool/native or src-tauri",
                ))
        for cat, exp, rep in candidates:
            key = (cleaned, int(line_no), cat)
            if key not in seen:
                seen.add(key)
                out.append(_hit(cleaned, line_no, cat, exp, rep))
    return out


def analyze_pr(repo, diff, config=None):
    cfg = config or dict(DEFAULT_CONFIG)
    if not applies(repo, cfg):
        return {"repo": repo, "applies": False, "violations": [], "blocking_reasons": [], "summary": ""}
    skip = cfg.get("skipPaths") or ()
    violations = []
    seen = set()
    for path, text in diffplan.split_files(diff or ""):
        cleaned = _clean(UNSAFE_PATH.sub("_", path)[:400])
        if not product(cleaned, skip=skip):
            continue
        for hit in scan_lines(cleaned, diffplan.added_lines(text), config=cfg):
            key = (hit["path"], hit["line"], hit["category"])
            if key not in seen and len(violations) < MAX_VIOLATIONS:
                seen.add(key)
                violations.append(hit)
    violations.sort(key=lambda v: (v["path"], v["line"], v["category"]))
    counts = ", ".join(f"{c}: {sum(1 for v in violations if v['category'] == c)}" for c in CATEGORIES if any(v["category"] == c for v in violations))
    summary = (f"{len(violations)} blocking FO4IDE Boundary violation(s) ({counts}): keep FO4IDE a thin frontend and move real Fallout 4 logic into Radicle."
               if violations else
               "No FO4IDE Boundary violations: all added/changed frontend code delegates domain logic to Radicle.")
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
        "title": f"FO4IDE Boundary ({hit['category']}): {hit['explanation']}"[:120],
        "detail": f"`{hit['path']}:{hit['line']}` — `{hit['category']}`: {hit['explanation']} Replace with: {hit['replacement']}",
    }


def _covers(f, violation):
    if f.get("path") != violation["path"] or not f.get("line") or f.get("hold"):
        return False
    if f["line"] == violation["line"]:
        return True
    return abs(int(f["line"]) - int(violation["line"])) <= 2 and bool(FINDING_RE.search(str(f.get("title") or "")))


def uncovered(violations, new_findings, prev_findings, stored_findings):
    standing = [f for f in (stored_findings or ()) if isinstance(f, dict) and f.get("status") in ("open", "partial", "dismissed")]
    known = [f for f in (new_findings or ()) if isinstance(f, dict)] + standing \
        + [f for f in (prev_findings or ()) if isinstance(f, dict) and f.get("path") and f.get("line")]
    return [v for v in (violations or ()) if not any(_covers(f, v) for f in known)]


def prompt_block(repo, report, config=None):
    if not applies(repo, config):
        return ""
    violations = (report or {}).get("violations") or []
    lines = [
        "<fo4ide_boundary_guard>",
        f"FO4IDE Boundary Guard (blocking commit status `{STATUS}`) applies to {repo}. "
        "FO4IDE (`PluginEditTool/web/src` and `PluginEditTool/native`) must stay a thin frontend layer; all real Fallout 4 logic belongs in Radicle:",
        "1. raw-subrecord-bytes: no direct subrecord byte manipulation (`subrecord.data`, `subrecords.push_back`, `read_u32`/`FourCC`) inside FO4IDE.",
        "2. direct-fo4-binary-io: no direct binary `std::ifstream`/`std::ofstream`/`fopen` on Fallout 4 plugins or assets inside FO4IDE.",
        "3. hardcoded-bethesda-list: no duplicated official Bethesda/DLC master or BA2 lists inside FO4IDE.",
        "4. fo4-bitflags-in-web: no hardcoded Fallout 4 binary bitflag masks or binary parsing inside `PluginEditTool/web/src`.",
        "5. web-domain-engine: no WebWorker scripting runtimes or non-UI domain engines inside `PluginEditTool/web/src`.",
    ]
    if violations:
        lines.append("Deterministic FO4IDE Boundary hits in this diff (file:line [category] explanation -> replacement):")
        lines += [f"- {v['path']}:{v['line']} [{v['category']}] {v['explanation']} -> {v['replacement']}" for v in violations[:30]]
    else:
        lines.append("Deterministic scan: no FO4IDE Boundary hits in this diff; still flag any new non-UI Fallout 4 logic added to PluginEditTool instead of Radicle.")
    lines.append("</fo4ide_boundary_guard>")
    return "\n" + "\n".join(lines) + "\n"


def section(violations, sanitize):
    if not violations:
        return ""
    def clean(value):
        text = _plain(value, limit=1000)
        return sanitize(text) if sanitize else text
    rows = "\n".join(f"- `{clean(v['path'])}:{v['line']}` [{clean(v['category'])}] {clean(v['explanation'])} "
                     f"Replace with: {clean(v['replacement'])}." for v in violations)
    return ("### FO4IDE Boundary Guard (blocking)\n" + rows +
            "\n\nEach one blocks this pull request until the logic is moved into Radicle (or the finding is dismissed with a reason).")


def _path(repo, number):
    slug = str(repo or "").replace("/", "__")
    return PR.DATA / "fo4ide-boundary-guard" / slug / f"{int(number)}.json"


def save(repo, number, sha, report):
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


def _dismissed(violation, open_findings):
    if not open_findings:
        return False
    for f in open_findings:
        if not isinstance(f, dict) or f.get("status") != "dismissed":
            continue
        if f.get("path") == violation["path"] and f.get("line") == violation["line"]:
            return True
    return False


def status_for(report, open_findings=None):
    if not report or not report.get("applies"):
        return None
    violations = [v for v in (report.get("violations") or ()) if not _dismissed(v, open_findings)]
    if not violations:
        return "success", "FO4IDE boundary: clean (logic stays in Radicle)"
    counts = ", ".join(f"{c}: {sum(1 for v in violations if v['category'] == c)}" for c in CATEGORIES if any(v["category"] == c for v in violations))
    return "failure", f"FO4IDE boundary: {len(violations)} violation(s) ({counts})"[:140]


def publish(repo, number, sha, report, open_findings=None):
    if not PR or not repo or not sha or not report or not report.get("applies"):
        return False
    st = status_for(report, open_findings=open_findings)
    if not st:
        return False
    state, desc = st
    key = (repo, sha, STATUS)
    if PUBLISHED.get(key) == (state, desc):
        return True
    body = {"state": state, "context": STATUS, "description": desc[:140]}
    PR.gh_write("POST", f"/repos/{repo}/statuses/{sha}", body, repo=repo)
    PUBLISHED[key] = (state, desc)
    return True
