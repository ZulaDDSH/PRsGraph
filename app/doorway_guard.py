"""Blocking Doorway Guard for example-repo: enforces routing through IRecordReader, PlayRecordAccess, asset/session doorways, and IEngineServices. pr_review sets PR."""
import json
import os
import re
import time
import urllib.error
import urllib.parse
from pathlib import Path

import diffplan

PR = None
STATUS = "pr-review/doorway-guard"
REPOS = ()
CONFIG_PATH = ".pr-review/doorways.json"
MAX_VIOLATIONS = 40
MAX_CONFIG_BYTES = 128 * 1024
MAX_RULES = 50
PUBLISHED = {}
CATEGORIES = (
    "direct-radicle-env",
    "unlocked-gameloader-read",
    "manual-gameloader-lock",
    "direct-asset-doorway-bypass",
    "core-service-bypass",
    "custom-doorway",
)

UNSAFE_PATH = re.compile(r"[\r\n\t\x00-\x1f]")
CTRL = re.compile(r"[\r\n\t\x00-\x1f]+")
TEST_PATH = re.compile(r"(^|/)(tests?|opencw/tests|tools/GameDataGuard|probes|benchmarks)/|Tests?\.cs$", re.I)
COMMENT_ONLY = re.compile(r"^\s*(//|/\*|\*)")

RECORD_ADAPTER_PATH = re.compile(
    r"^opencw/(Services/Assets/Records/|OpenCw\.Simulation/Records/|Build/|OpenCw\.Editor/EditorRadicleGateway\.cs$"
    r"|Services/Gameplay/Interaction/PlayRecordAccess\.cs$)"
    r"|(^|/)Radicle\.Interop(\.Tests)?/",
    re.I,
)
GAMELOADER_ADAPTER_PATH = re.compile(
    r"^opencw/(Services/Assets/Records/|Services/Core/Startup/|Services/Gameplay/Interaction/PlayRecordAccess\.cs$|Build/|OpenCw\.Editor/)",
    re.I,
)
ASSET_ALLOW = {
    "ba2": re.compile(r"^opencw/Services/Assets/AssetLibrary/Ba2ExtractorService\.cs$|(^|/)Radicle\.Interop(\.Tests)?/", re.I),
    "env_open": re.compile(r"^opencw/(Services/Assets/Records/GameLoader\.cs$|Services/Core/Startup/Mo2ProfileLoader\.cs$|OpenCw\.Editor/EditorRadicleGateway\.cs$|tools/|probes/)", re.I),
    "native_lib": re.compile(r"^opencw/Services/Assets/Records/RadicleNativePath\.cs$|(^|/)Radicle\.Interop(\.Tests)?/", re.I),
}
CORE_ASSEMBLIES = re.compile(r"^opencw/(OpenCw\.Core|OpenCw\.Simulation|OpenCw\.Ui)/", re.I)
CORE_ALLOW = re.compile(r"^opencw/OpenCw\.Core/Abstractions/", re.I)

DIRECT_ENV_RE = re.compile(r"\b(?:_?\w+\.)?Environment\.(?:Winner|WinnersOf|FindEditorId|Info|TryScalar|TryText|TryListSize|TryFormLink|RecordKeywords|FurnitureKeywords|NpcVisual|RaceSubgraphs|Idle|Conditions|TryGetGameSetting|GameSetting|Global)\s*\(|\bRadicleEnvironment\b")
RADICLE_ADAPTER_CLASS_RE = re.compile(r"\bclass\s+(?:Radicle\w+|\w+RecordReader|\w+RecordSource|\w+RecordQueries)\b[^;{]*:\s*I[A-Z]\w*")
GAMELOADER_RECORDS_RE = re.compile(r"\bGameLoader\.Records\b")
GAMELOADER_LOCK_RE = re.compile(r"\bGameLoader\.EnvLifetime\.(?:TryEnterReadLock|EnterReadLock|ExitReadLock|EnterWriteLock|ExitWriteLock)\b")
GAMELOADER_BYPASS_RE = re.compile(r"\bGameLoader\.(?:Records|EnvLifetime\.(?:TryEnterReadLock|EnterReadLock|ExitReadLock|EnterWriteLock|ExitWriteLock))\b")
BA2_OPEN_RE = re.compile(r"\bBa2Archive\.Open\s*\(")
BA2_SCAN_RE = re.compile(r"(?i)\b(?:GetFiles|EnumerateFiles)\s*\([^)]*\.ba2")
BA2_NAME_RE = re.compile(r'"[^"]*(?:Fallout4|DLC[A-Za-z0-9]+)\s*-\s*[A-Za-z0-9 *]+\.ba2"')
ENV_OPEN_RE = re.compile(r"\bRadicleEnvironment\.(?:Load|Open)\s*\(")
NATIVE_LIB_RE = re.compile(r'(?i)(?:DllImport|LibraryImport|NativeLibrary\.\w+)[^\n]*radicle|"(?:lib)?radicle\.(?:dll|so)"')
CORE_BYPASS_RE = re.compile(r"^\s*using\s+Godot\b|\bGodot\.(?:GD|Node|ResourceLoader|FileAccess|DirAccess|OS)\b|\bGameLoader\.")
DOORWAY_FINDING_RE = re.compile(r"doorway|IRecordReader|PlayRecordAccess|GameLoader|RadicleEnvironment|IEngineServices", re.I)

DEFAULT_CONFIG = {"enabled": False, "rules": [], "skipPaths": [], "allowAdapters": []}


def _clean(path):
    return str(path or "").replace("\\", "/").lstrip("./")


def _plain(text, limit=300):
    return CTRL.sub(" ", str(text or "")).strip()[:limit]


def _default_repo(repo):
    wanted = {r.lower() for r in REPOS}
    wanted |= {r.strip().lower() for r in os.environ.get("DOORWAY_GUARD_REPOS", "").split(",") if r.strip()}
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
    rules = []
    for item in (data.get("rules") or ())[:MAX_RULES]:
        if not isinstance(item, dict):
            continue
        pattern = str(item.get("pattern") or "").strip()
        if not pattern:
            continue
        try:
            compiled = re.compile(pattern)
        except re.error:
            continue
        rules.append({
            "id": _plain(item.get("id") or "custom-doorway", limit=60),
            "pattern": compiled,
            "explanation": _plain(item.get("explanation") or "Bypasses a sanctioned doorway", limit=240),
            "replacement": _plain(item.get("replacement") or "Route through the sanctioned doorway interface", limit=240),
            "targetPaths": [str(p) for p in (item.get("targetPaths") or ()) if isinstance(p, str)],
            "allowedPaths": [str(p) for p in (item.get("allowedPaths") or ()) if isinstance(p, str)],
        })
    skip = [str(p) for p in (data.get("skipPaths") or ()) if isinstance(p, str)]
    allow = [str(p) for p in (data.get("allowAdapters") or ()) if isinstance(p, str)]
    return {"enabled": bool(data.get("enabled", True)), "rules": rules, "skipPaths": skip, "allowAdapters": allow}, None


def load_local_config(root):
    """Loads `.pr-review/doorways.json` from a local checkout when present."""
    file = Path(root) / CONFIG_PATH
    try:
        if not file.is_file():
            return dict(DEFAULT_CONFIG)
        cfg, _ = _parse_config(file.read_text(encoding="utf-8", errors="replace"))
        return cfg
    except OSError:
        return dict(DEFAULT_CONFIG)


def load_config(repo, ref=None):
    """Loads `.pr-review/doorways.json` from GitHub when configured, else returns DEFAULT_CONFIG."""
    if not PR or not repo or not ref:
        return dict(DEFAULT_CONFIG), None
    try:
        raw = PR.gh(f"/repos/{repo}/contents/{CONFIG_PATH}?ref={urllib.parse.quote(str(ref), safe='')}", accept="application/vnd.github.raw")
    except (OSError, RuntimeError, urllib.error.URLError, ValueError):
        return dict(DEFAULT_CONFIG), None
    return _parse_config(raw)


def applies(repo, config=None):
    """True when the Doorway Guard applies to `repo`."""
    if _default_repo(repo):
        return True
    return bool(config and config.get("enabled") and config.get("rules"))


def product(path, skip=()):
    """True for tracked production C# files under `opencw/` (excluding tests and skipPaths)."""
    cleaned = _clean(path)
    if not cleaned.lower().endswith(".cs"):
        return False
    if not cleaned.lower().startswith("opencw/"):
        return False
    if TEST_PATH.search(cleaned):
        return False
    if _match_any(cleaned, skip):
        return False
    return True


def _strip_comments(text):
    return re.sub(r"//.*$", "", text)


def _is_adapter_file(path, full_text="", allow_adapters=()):
    if RECORD_ADAPTER_PATH.search(path) or _match_any(path, allow_adapters):
        return True
    if full_text and RADICLE_ADAPTER_CLASS_RE.search(full_text):
        return True
    return False


def scan_lines(path, numbered_lines, config=None, full_text=""):
    """Scans `(line_number, text)` pairs for one C# file and returns blocking doorway violations."""
    cleaned = _clean(path)
    cfg = config or DEFAULT_CONFIG
    allow_adapters = cfg.get("allowAdapters") or ()
    is_record_adapter = _is_adapter_file(cleaned, full_text=full_text, allow_adapters=allow_adapters)
    is_loader_adapter = bool(GAMELOADER_ADAPTER_PATH.search(cleaned))
    is_core = bool(CORE_ASSEMBLIES.search(cleaned) and not CORE_ALLOW.search(cleaned))
    lock_lines = (full_text.splitlines() if full_text else [raw for _, raw in numbered_lines if raw])
    lock_scope = "\n".join(_strip_comments(l) for l in lock_lines if l and not COMMENT_ONLY.match(l))
    has_manual_lock = bool(GAMELOADER_LOCK_RE.search(lock_scope))
    out = []
    seen = set()

    def add(line_no, cat, exp, rep):
        key = (cleaned, int(line_no), cat)
        if key in seen:
            return
        seen.add(key)
        out.append({"path": cleaned, "line": int(line_no), "category": cat, "explanation": exp, "replacement": rep})

    for line_no, raw in numbered_lines:
        if not raw or COMMENT_ONLY.match(raw):
            continue
        code = _strip_comments(raw)
        if not code.strip():
            continue
        if not ASSET_ALLOW["ba2"].search(cleaned) and BA2_OPEN_RE.search(code):
            add(line_no, "direct-asset-doorway-bypass", "Opens a BA2 archive directly via Ba2Archive.Open",
                "Route through Ba2ExtractorService or TextureService archive lookup (load order)")
        elif BA2_SCAN_RE.search(code):
            add(line_no, "direct-asset-doorway-bypass", "Scans a directory for .ba2 archives, bypassing load order",
                "Use the archive list from GameLoader / Mo2ProfileLoader")
        elif BA2_NAME_RE.search(code):
            add(line_no, "direct-asset-doorway-bypass", "Hardcodes a Fallout 4 or DLC .ba2 archive filename",
                "Resolve archives through the load order via TextureService / Ba2ExtractorService")
        elif not ASSET_ALLOW["env_open"].search(cleaned) and ENV_OPEN_RE.search(code):
            add(line_no, "direct-asset-doorway-bypass", "Opens a standalone RadicleEnvironment outside the session doorway",
                "Use GameLoader.Records / RecordSource (or EditorRadicleGateway for editor sessions)")
        elif not ASSET_ALLOW["native_lib"].search(cleaned) and NATIVE_LIB_RE.search(code):
            add(line_no, "direct-asset-doorway-bypass", "Loads native Radicle library outside RadicleNativePath",
                "Route through RadicleNativePath (opencw/Services/Assets/Records) or Radicle.Interop")

        if not is_loader_adapter:
            if GAMELOADER_LOCK_RE.search(code):
                add(line_no, "manual-gameloader-lock", "Uses manual GameLoader.EnvLifetime lock instead of PlayRecordAccess",
                    "Route through PlayRecordAccess.TryReadRecords(...) or RecordReadScope")
            elif GAMELOADER_RECORDS_RE.search(code):
                if has_manual_lock:
                    add(line_no, "manual-gameloader-lock", "Accesses GameLoader.Records under manual EnvLifetime lock instead of PlayRecordAccess",
                        "Route through PlayRecordAccess.TryReadRecords(...) or RecordReadScope")
                else:
                    add(line_no, "unlocked-gameloader-read", "Accesses GameLoader.Records without PlayRecordAccess or EnvLifetime read lock",
                        "Route through PlayRecordAccess.TryReadRecords(...) or RecordReadScope")

        if not is_record_adapter and DIRECT_ENV_RE.search(code):
            add(line_no, "direct-radicle-env", "Queries RadicleEnvironment directly instead of through the record doorway",
                "Route through IRecordReader (RadicleRecordReader) or a dedicated domain record doorway interface")

        if is_core and CORE_BYPASS_RE.search(code):
            add(line_no, "core-service-bypass", "Core/Simulation/Ui assembly references Godot or GameLoader directly",
                "Inject IEngineServices (OpenCw.Core/Abstractions) or IRecordReader instead")

        for rule in cfg.get("rules") or ():
            if rule["targetPaths"] and not _match_any(cleaned, rule["targetPaths"]):
                continue
            if rule["allowedPaths"] and _match_any(cleaned, rule["allowedPaths"]):
                continue
            if rule["pattern"].search(code):
                add(line_no, "custom-doorway", rule["explanation"], rule["replacement"])
    return out


def analyze_pr(repo, diff, config=None, work=None):
    """Analyzes a pull request diff for Doorway Guard violations."""
    cfg = config or DEFAULT_CONFIG
    if not applies(repo, cfg):
        return {"repo": repo, "applies": False, "violations": [], "blocking_reasons": [], "summary": "Doorway Guard does not apply.", "at": time.time()}
    skip = cfg.get("skipPaths") or ()
    violations = []
    seen = set()
    for path, text in diffplan.split_files(diff or ""):
        cleaned = _clean(UNSAFE_PATH.sub("_", path)[:400])
        if not product(cleaned, skip=skip):
            continue
        full_text = ""
        if work:
            candidate = Path(work) / cleaned
            try:
                if candidate.is_file():
                    full_text = candidate.read_text(encoding="utf-8", errors="replace")
            except OSError:
                full_text = ""
        diff_ctx = "\n".join(ln[1:] if ln.startswith(("+", " ")) else ln for ln in text.splitlines() if not ln.startswith(("-", "diff --git ", "--- ", "+++ ", "@@", "\\")))
        for hit in scan_lines(cleaned, diffplan.added_lines(text), config=cfg, full_text=full_text or diff_ctx):
            key = (hit["path"], hit["line"], hit["category"])
            if key not in seen and len(violations) < MAX_VIOLATIONS:
                seen.add(key)
                violations.append(hit)
    violations.sort(key=lambda v: (v["path"], v["line"], v["category"]))
    counts = ", ".join(f"{c}: {sum(1 for v in violations if v['category'] == c)}" for c in CATEGORIES if any(v["category"] == c for v in violations))
    summary = (f"{len(violations)} blocking Doorway Guard violation(s) ({counts}): route record queries, session reads, asset lookups and core services through their doorways."
               if violations else
               "No Doorway Guard violations: all added/changed code routes through sanctioned doorways.")
    return {"repo": repo, "applies": True, "violations": violations,
            "blocking_reasons": [f"{v['path']}:{v['line']} [{v['category']}] {v['explanation']}" for v in violations],
            "summary": summary, "at": time.time()}


def finding(hit):
    """A high-severity blocking finding for one doorway violation."""
    return {"severity": "high", "kind": "correctness", "path": hit["path"], "line": hit["line"],
            "title": f"Doorway Guard ({hit['category']}): {hit['explanation']}"[:120],
            "detail": f"`{hit['path']}:{hit['line']}` — `{hit['category']}`: {hit['explanation']} Replace with: {hit['replacement']}"}


def _covers(f, violation):
    if f.get("path") != violation["path"] or not f.get("line") or f.get("hold"):
        return False
    if f["line"] == violation["line"]:
        return True
    return abs(int(f["line"]) - int(violation["line"])) <= 2 and bool(DOORWAY_FINDING_RE.search(str(f.get("title") or "")))


def uncovered(violations, new_findings, prev_findings, stored_findings):
    """Violations not already covered by an existing finding at the same file:line."""
    standing = [f for f in (stored_findings or ()) if isinstance(f, dict) and f.get("status") in ("open", "partial", "dismissed")]
    known = [f for f in (new_findings or ()) if isinstance(f, dict)] + standing \
        + [f for f in (prev_findings or ()) if isinstance(f, dict) and f.get("path") and f.get("line")]
    return [v for v in (violations or ()) if not any(_covers(f, v) for f in known)]


def prompt_block(repo, report, config=None):
    """Prompt instructions for the AI reviewer when Doorway Guard applies."""
    if not applies(repo, config):
        return ""
    violations = (report or {}).get("violations") or []
    lines = [
        "<doorway_guard>",
        f"Doorway Guard (blocking commit status `{STATUS}`) applies to {repo}. "
        "Record queries, session locks, asset access, and Core/Simulation/Ui dependencies must route through example-repo's doorways:",
        "1. direct-radicle-env: route record queries through IRecordReader (RadicleRecordReader) or a dedicated domain record doorway interface (e.g. IFurnitureRecords), not direct .Environment.* / RadicleEnvironment calls.",
        "2. unlocked-gameloader-read: route runtime record reads through PlayRecordAccess.TryReadRecords / RecordReadScope, not direct GameLoader.Records or GameLoader.EnvLifetime locks.",
        "3. direct-asset-doorway-bypass: route BA2/archive lookups through Ba2ExtractorService / TextureService, session opening through GameLoader / EditorRadicleGateway, and native library loading through RadicleNativePath.",
        "4. core-service-bypass: keep OpenCw.Core, OpenCw.Simulation, and OpenCw.Ui decoupled from Godot.* and GameLoader by injecting IEngineServices / IRecordReader.",
    ]
    if violations:
        lines.append("Deterministic Doorway Guard hits in this diff (file:line [category] explanation -> replacement):")
        lines += [f"- {v['path']}:{v['line']} [{v['category']}] {v['explanation']} -> {v['replacement']}" for v in violations[:30]]
    else:
        lines.append("Deterministic scan: no Doorway Guard hits in this diff; still check the doorway rules above by eye.")
    lines.append("</doorway_guard>")
    return "\n" + "\n".join(lines) + "\n"


def section(violations, sanitize):
    """Markdown review-comment section listing each blocking doorway violation."""
    if not violations:
        return ""
    def clean(value):
        text = _plain(value, limit=1000)
        return sanitize(text) if sanitize else text
    rows = "\n".join(f"- `{clean(v['path'])}:{v['line']}` [{clean(v['category'])}] {clean(v['explanation'])} "
                     f"Replace with: {clean(v['replacement'])}." for v in violations)
    return ("### Doorway Guard (blocking)\n" + rows +
            "\n\nEach one blocks this pull request until the code routes through the sanctioned doorway "
            "(IRecordReader, PlayRecordAccess, Ba2ExtractorService / TextureService, or IEngineServices), or the finding is dismissed with a reason.")


def _path(repo, number):
    slug = str(repo or "").replace("/", "__")
    return PR.DATA / "doorway-guard" / slug / f"{int(number)}.json"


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
    """The saved doorway report for `(repo, number)` at `sha` when given, else None."""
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
    """Compute `(state, description)` for the `pr-review/doorway-guard` GitHub commit status."""
    if not report:
        return "success", "No doorway bypasses detected"
    reasons = list(report.get("blocking_reasons") or ())
    if not reasons and report.get("violations"):
        reasons = [f"{len(report['violations'])} Doorway Guard violation(s)"]
    guard_high = [
        f for f in (open_findings or ())
        if isinstance(f, dict) and f.get("status") in (None, "open", "partial")
        and f.get("severity") == "high"
        and DOORWAY_FINDING_RE.search(str(f.get("title") or "") + " " + str(f.get("detail") or ""))
    ]
    if reasons or guard_high:
        total = max(len(reasons), len(guard_high))
        first = _plain(reasons[0] if reasons else guard_high[0].get("title") or "", limit=105)
        return "failure", f"Blocked: {total} doorway violation(s) — {first}"[:140]
    return "success", "No doorway bypasses detected"


def publish(repo, number, sha, report, open_findings=()):
    """Publishes `pr-review/doorway-guard` commit status to GitHub when PR is wired."""
    if not PR or not repo or not sha or not report or not report.get("applies"):
        return None
    if not PR.configured().get("github"):
        return None
    state, desc = status_for(report, open_findings=open_findings)
    key = (repo, sha, STATUS)
    gate_pub = getattr(getattr(PR, "gate", None), "PUBLISHED", None)
    if PUBLISHED.get(key) == (state, desc) or (isinstance(gate_pub, dict) and gate_pub.get(key) == (state, desc)):
        PUBLISHED[key] = (state, desc)
        return state, desc
    payload = {"state": state, "context": STATUS, "description": desc}
    pub = getattr(PR, "PUBLIC_URL", "") or ""
    if pub:
        payload["target_url"] = pub.rstrip("/") + "/review"
    try:
        PR.gh_write("POST", f"/repos/{repo}/statuses/{sha}", payload)
        PUBLISHED[key] = (state, desc)
        if isinstance(gate_pub, dict):
            gate_pub[key] = (state, desc)
        if hasattr(PR, "trim"):
            PR.trim(PUBLISHED)
    except (OSError, RuntimeError, urllib.error.URLError):
        pass
    return state, desc
