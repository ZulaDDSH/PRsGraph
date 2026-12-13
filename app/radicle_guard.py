"""Blocking Radicle Data Guard for example-org/example-repo (`pr-review/radicle-data-guard`)."""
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
STATUS = "pr-review/radicle-data-guard"
TARGET_REPOS = ()
CATEGORIES = ("direct-file-read", "hardcoded-fo4-rules", "string-matched-data", "unwired-parity")
PUBLISHED = {}
MAX_VIOLATIONS = 50

SKIP_DIR_RE = re.compile(r"(?:^|/)(?:tests?|__tests__|testdata|test_data|fixtures?|mocks?|vendor|third_party|extern|external|node_modules|dist|generated|obj|bin|launcher|tools|OpenCw\.Generators|Build)/"
                         r"|(?:^|/)[^/]*\.tests?/", re.I)
RENDERING_PATH_RE = re.compile(r"(?:^|/)Services/Rendering/", re.I)
SKIP_NAME_RE = re.compile(r"(?:Tests|Test|Spec)\.cs$")
GENERATED_RE = re.compile(r"\.(?:g|generated|designer|min)\.cs$", re.I)
FO4_EXT_RE = re.compile(r"\.(?:esm|esp|esl|ba2|nif|hkx|bgsm|bgem|fuz|lip|pex|tri)\b", re.I)
NONFO4_RE = re.compile(r"\.(?:json|tscn|tres|gdshader|log|xml|csv|png|jpe?g|gif|wav|ogg|mp3|ttf|otf|svg)\b"
                       r"|\bsettings?\b|savegame|save[_-]?file|savepath|save[_-]?path|logfile|\blog\b|userconfig|configpath", re.I)
FO4_HINT_RE = re.compile(r"fallout|\bfo4\b|\besm\b|\besp\b|\besl\b|\bba2\b|pluginfile|gamefile|meshpath|texturepath|archivepath", re.I)
DIRECT_API_RE = re.compile(r"\bFile\s*\.\s*(?:Open|OpenRead|ReadAllBytes|ReadAllText|ReadAllLines)\b"
                           r"|\bFileStream\b|\bBinaryReader\b|\bStreamReader\b"
                           r"|\bMemoryMappedFile\s*\.\s*(?:CreateFromFile|OpenExisting)\b")
RADICLE_LOADER_RE = re.compile(r"\bRadicle(?:\.Interop)?\b|TryGetGameSetting|GetGameSetting|TryGetGlobal|GetGlobal|\bGetRecord\b"
                               r"|\bGMST\b|\bGLOB\b|\bKYWD\b", re.I)
FALLBACK_RE = re.compile(r"fallback|default|headless|no[_ ]?esm|esm[_ ]?not[_ ]?mounted|when[_ ]?(?:the[_ ]?)?(?:esm|record|data)[^;]{0,30}(?:missing|unavailable|absent|not mounted)", re.I)

GAMEPLAY_TERM_RE = re.compile(r"hunger|thirst|fatigue|illness|survival|drain|stealth|detection|stagger|limb(?![a-z])|chem|addiction"
                              r"|radiation|barter|crafting|experience|\bxp\b|carryweight|statpenalty|penalty"
                              r"|damagemultiplier|multiplier|apregen|healthregen|radregen", re.I)
NUMBER_RE = re.compile(r"(?<![\w.])(-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)[fFdD]?(?![\w])")
PLACEHOLDER_RE = re.compile(r"placeholder[^*\n]{0,60}\b(?:fo4|fallout)\b|\bfo4 feel\b|fallout 4 feel|judged against[^*\n]{0,40}feel"
                            r"|tuned to (?:fo4|fallout|feel)[^*\n]{0,30}|\bvanilla feel\b", re.I)
VANILLA_REWRITE_RE = re.compile(r"(?:re-?implement\w*|recreat\w+|port\w*)[^*\n]{0,50}(?:vanilla|hc[_ ]?manager|survival mode|fo4 (?:quest|script|system))"
                                r"|\bvanilla\s+fo4\s+(?:quest|script|system)\b", re.I)
SURVIVAL_CLASS_RE = re.compile(r"\bclass\s+\w*(?:SurvivalMode|Hardcore\w*|HCManager|HardcoreManager)\w*\b")
STRING_METHOD_RE = re.compile(r"\.(?:Contains|Equals|StartsWith|EndsWith|IndexOf)\s*\(")
QUOTED_RE = re.compile(r"\"((?:[^\"\\]|\\.)*)\"")
RECORD_VAR_RE = re.compile(r"\b\w*(?:item|actor|npc|spell|effect|quest|perk|weapon|armor|editorid|formid|record|race|faction|chem|consumable|headpart|morph|dialogue|topic)\w*\b", re.I)
NON_RECORD_VAR_RE = re.compile(r"\b\w*(?:file|dir|path|folder|type|method|member|symbol|node|mesh|prop|property|key|field|class|namespace|assembly|module|process|app|window|shader|texture|scene|cache|log|config|setting)name\b", re.I)
NAME_EQ_RE = re.compile(r"(\w*(?:name|editorid|questid|item|actor|spell)\w*)\s*(?:==|!=|equals\s*\()\s*\"([^\"]+)\"", re.I)
NAME_EQ_REV_RE = re.compile(r"\"([^\"]+)\"\s*(?:==|!=)\s*(\w*(?:name|editorid|questid|item|actor|spell)\w*)", re.I)
QUEST_ID_RE = re.compile(r"^[A-Z]{2,5}\d{2,4}$")
QUEST_CONTEXT_RE = re.compile(r"quest|stage|editor|\bid\b|form", re.I)
SET_STAGE_RE = re.compile(r"\bSetStage\s*\(\s*-?\d+|\.\s*Stage\s*(?:==|!=|>=|<=)\s*-?\d+", re.I)
FORMID_HEX_RE = re.compile(r"0[xX][0-9A-Fa-f]{6,8}")
CLASS_DECL_RE = re.compile(r"\b(?:class|record|struct)\s+([A-Z][A-Za-z0-9_]*)\b")
TYPE_DECL_RE = re.compile(r"\b(?:class|record|struct|enum)\s+([A-Z][A-Za-z0-9_]*)\b")
UI_VISUAL_TYPE_RE = re.compile(r"(?:^|[a-z0-9_])(?:Icon|Frame|Sprite|Glyph|Swf|Atlas|KeyCode|Button|Slot|Tab|Page|Column|Row)s?$|^(?:Icon|Frame|Sprite|Glyph|Swf|Atlas|KeyCode|Button|Slot|Tab|Page|Column|Row)s?$", 0)
SYSTEM_NAME_RE = re.compile(r"(?:Manager|Service|System|Controller|Mode)$")
PARITY_RE = re.compile(r"fallout|\bfo4\b|vanilla|parity|gameplay", re.I)
NAMESPACE_AREA_RE = re.compile(r"namespace\s+OpenCw\.(Combat|Ui|Simulation)\b", re.I)
RADICLE_FINDING_RE = re.compile(r"\b(?:radicle|direct-file-read|hardcoded-fo4|string-match\w*|unwired-parity)\b", re.I)

KNOWN_NAMES = {
    "antibiotic", "dirtywater", "dirty water", "stimpak", "radaway", "purifiedwater", "purified water",
    "nukacola", "nuka cola", "quantum", "jet", "psycho", "buffout", "mentats", "medx", "med-x", "xcell",
    "whiskey", "vodka", "moonshine", "beer", "alcohol", "daytripper", "doctor's bag", "doctors bag", "bloodpack",
    "preston", "garvey", "piper", "wright", "valentine", "nick", "curie", "codsworth", "dogmeat", "strong", "danse",
    "hancock", "maccready", "cait", "deacon", "desdemona", "eldermaxson", "father", "kellogg", "virgil", "sturges",
    "dirty water", "purified water", "nuka cola", "quantum", "mq101", "mq102", "mq103", "mq104", "mq105", "mq107",
}

def applies(repo):
    """True when the Radicle Data Guard applies to `repo`."""
    wanted = {r.lower() for r in TARGET_REPOS}
    wanted |= {r.strip().lower() for r in os.environ.get("RADICLE_GUARD_REPOS", "").split(",") if r.strip()}
    return str(repo or "").strip().lower() in wanted


def _clean(p):
    return clean_path(str(p or "").replace("\\", "/"))


def product(path):
    """True for a C# production file: not a test, fixture/mock, generated or vendored file."""
    p = _clean(path)
    if not p.lower().endswith(".cs") or SKIP_DIR_RE.search(p) or GENERATED_RE.search(p):
        return False
    return not SKIP_NAME_RE.search(p.rsplit("/", 1)[-1])


def _is_new_file(text):
    head = text.split("\n@@ ", 1)[0]
    return bool(re.search(r"(?m)^(?:--- /dev/null|new file mode )", head))


def _body_lines(text):
    """The added and context lines of one file's diff (removed lines and headers left out)."""
    out = []
    for line in text.splitlines():
        if line.startswith(("diff --git ", "--- ", "+++ ", "@@")):
            continue
        if line.startswith("-"):
            continue
        out.append(line[1:] if line.startswith("+") else line)
    return out


def _plain(value, limit=200):
    return " ".join(str(value).replace("<", "").replace(">", "").split())[:limit]


def _known_name(literal):
    text = literal.strip()
    return bool(QUEST_ID_RE.match(text)) or text.lower() in KNOWN_NAMES or text.lower().replace(" ", "") in {n.replace(" ", "") for n in KNOWN_NAMES}


def _numeric(value):
    try:
        return float(value)
    except ValueError:
        return None


def _hardcoded_replacement(term):
    low = term.lower()
    if any(k in low for k in ("hunger", "thirst", "fatigue", "illness", "survival", "drain")):
        return "GMST/GLOB values read through Radicle.Interop and the HC_Manager Papyrus hook"
    if any(k in low for k in ("stealth", "detection")):
        return "GMST stealth/detection settings read through Radicle.Interop (TryGetGameSetting)"
    if "limb" in low:
        return "BPTD body-part records read through Radicle.Interop"
    if any(k in low for k in ("chem", "addiction")):
        return "ALCH, SPEL and MGEF records read through Radicle.Interop"
    if any(k in low for k in ("stagger", "multiplier", "penalty", "damage")):
        return "MGEF, SPEL, PROJ and EXPL records plus GMST/GLOB values read through Radicle.Interop"
    if any(k in low for k in ("barter", "craft", "experience", "xp", "carryweight")):
        return "GMST/GLOB values and the relevant records (WEAP, ARMO, ALCH) read through Radicle.Interop"
    return "GMST/GLOB values and the relevant records read through Radicle.Interop"


def _direct_hit(code, raw, fo4_vars):
    """The API as written when this added line opens raw Fallout 4 files directly, else None."""
    m = DIRECT_API_RE.search(code)
    if not m:
        return None
    if NONFO4_RE.search(raw) and not FO4_EXT_RE.search(raw):
        return None
    if not (FO4_EXT_RE.search(raw) or FO4_HINT_RE.search(raw) or any(re.search(rf"\b{re.escape(v)}\b", code) for v in fo4_vars)):
        return None
    return m.group(0)


def _non_data_literal(literal):
    text = literal.strip()
    if len(text) < 3 or text[0] in "./\\*_-" or text[-1] == "_":
        return True
    if "::" in text or "/" in text or "\\" in text:
        return True
    return sum(ch.isalpha() for ch in text) < 3


def _string_hit(code, raw):
    """The matched literal when this line string-matches Fallout 4 data by name/id, else None."""
    for m in STRING_METHOD_RE.finditer(code):
        lit = QUOTED_RE.search(code[m.end():m.end() + 80])
        before = code[max(0, m.start() - 70):m.start()]
        if not lit or _non_data_literal(lit.group(1)):
            continue
        val = lit.group(1)
        if _known_name(val) or (RECORD_VAR_RE.search(before) and not NON_RECORD_VAR_RE.search(before)):
            return val
    for pattern in (NAME_EQ_RE, NAME_EQ_REV_RE):
        m = pattern.search(code)
        if m:
            var, lit = (m.group(1), m.group(2)) if pattern is NAME_EQ_RE else (m.group(2), m.group(1))
            if _non_data_literal(lit):
                continue
            if _known_name(lit) or (len(lit.strip()) >= 4 and RECORD_VAR_RE.search(var) and not NON_RECORD_VAR_RE.search(var)):
                return lit
    if SET_STAGE_RE.search(code) and ("quest" in raw.lower() or "stage" in raw.lower()):
        return None
    if QUEST_CONTEXT_RE.search(raw):
        for lit in QUOTED_RE.findall(raw):
            if QUEST_ID_RE.match(lit.strip()):
                return lit.strip()
    return None


def _is_fallback(raw, code, file_has_loader):
    if not file_has_loader:
        return False
    if RADICLE_LOADER_RE.search(code):
        return True
    if FALLBACK_RE.search(raw):
        return True
    return "??" in code and bool(RADICLE_LOADER_RE.search(raw))


def _visual_id_lines(text):
    out = set()
    pending_visual = False
    depth = 0
    visual_stack = []
    for idx, raw in enumerate(str(text or "").splitlines(), 1):
        code, _strings, bare = split_line(raw, "a.cs")
        m = TYPE_DECL_RE.search(code)
        if m:
            pending_visual = bool(UI_VISUAL_TYPE_RE.search(m.group(1)))
        opens = bare.count("{")
        closes = bare.count("}")
        if pending_visual and opens > 0:
            visual_stack.append(depth + 1)
            pending_visual = False
        elif pending_visual and ";" in bare:
            pending_visual = False
        depth += opens
        if visual_stack and depth >= visual_stack[-1]:
            out.add(idx)
        depth = max(0, depth - closes)
        while visual_stack and depth < visual_stack[-1]:
            visual_stack.pop()
    return out


def _visual_id_lines_from_diff(diff_text):
    out = set()
    hunk_re = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")
    line_no = 0
    in_hunk = False
    pending_visual = False
    depth = 0
    visual_stack = []
    for raw in str(diff_text or "").splitlines():
        hm = hunk_re.match(raw)
        if hm:
            line_no = int(hm.group(1))
            in_hunk = True
            pending_visual = False
            depth = 0
            visual_stack = []
            continue
        if not in_hunk or raw.startswith(("-", "\\")):
            continue
        content = raw[1:] if raw.startswith(("+", " ")) else raw
        code, _strings, bare = split_line(content, "a.cs")
        m = TYPE_DECL_RE.search(code)
        if m:
            pending_visual = bool(UI_VISUAL_TYPE_RE.search(m.group(1)))
        opens = bare.count("{")
        closes = bare.count("}")
        if pending_visual and opens > 0:
            visual_stack.append(depth + 1)
            pending_visual = False
        elif pending_visual and ";" in bare:
            pending_visual = False
        depth += opens
        if visual_stack and depth >= visual_stack[-1]:
            out.add(line_no)
        depth = max(0, depth - closes)
        while visual_stack and depth < visual_stack[-1]:
            visual_stack.pop()
        line_no += 1
    return out


def _hardcoded_hit(code, bare, raw, file_has_loader, path="", in_visual_id_type=False):
    if PLACEHOLDER_RE.search(raw):
        return ("a placeholder/comment tuned to Fallout 4 feel invents the gameplay instead of reading the real values",
                "GMST/GLOB values read through Radicle.Interop (TryGetGameSetting/TryGetGlobal)")
    if VANILLA_REWRITE_RE.search(raw):
        return ("re-implementing a vanilla Fallout 4 quest/system script in hardcoded C# instead of driving the real Papyrus/record behavior",
                "the real Papyrus hook (for example HC_Manager for survival) and Radicle.Interop record access")
    class_m = SURVIVAL_CLASS_RE.search(code)
    if class_m and not file_has_loader:
        return (f"{class_m.group(0).split()[1]} re-implements vanilla Fallout 4 survival behaviour with invented C# math",
                "GMST/GLOB survival values through Radicle.Interop driven by the HC_Manager Papyrus hook")
    if in_visual_id_type or (path and RENDERING_PATH_RE.search(path)):
        return None
    term = GAMEPLAY_TERM_RE.search(code)
    if not term:
        return None
    if not re.search(r"(?:^|[^\w.])(?:const\s+|var\s+|float\s+|double\s+|int\s+|readonly\s+|\w+\s+)*\w*"
                     + re.escape(term.group(0)) + r"\w*\s*(?:=|\+=|-=|\*=)", code, re.I) \
            and not re.search(r"\breturn\b[^;]*" + re.escape(term.group(0)), code, re.I) \
            and not re.search(r"(?:new\s+(?:\[\]|Dictionary|List|float|double)\b|=\s*(?:new\b|\{))", code):
        return None
    numbers = [n for n in (_numeric(x) for x in NUMBER_RE.findall(bare)) if n is not None and n not in (0.0, 1.0, -1.0)]
    if not numbers:
        return None
    return (f"hardcoded Fallout 4 gameplay rule ({term.group(0)} = {numbers[0]:g}) invented in C# instead of the real record values",
            _hardcoded_replacement(term.group(0)))


def _violation(path, line, category, explanation, replacement):
    return {"path": path, "line": int(line), "category": category,
            "explanation": _plain(explanation), "replacement": _plain(replacement)}


def _area_of(path, body):
    low = _clean(path).lower()
    for seg in ("combat", "ui", "simulation"):
        if low.startswith(seg + "/") or f"/{seg}/" in low or low.endswith("/" + seg):
            return seg
    for line in body.splitlines():
        m = NAMESPACE_AREA_RE.search(line)
        if m:
            return m.group(1).lower()
    return None


def _has_live_caller(name, own_path, other_files, work):
    """True when a file under opencw/scripts/ (in this diff, or in the `work` checkout) uses `name`."""
    word = re.compile(rf"\b{re.escape(name)}\b")
    own = _clean(own_path).lower()
    for path, body in other_files:
        p = _clean(path).lower()
        if p == own or ("opencw/scripts/" not in p and not p.startswith("scripts/")):
            continue
        if word.search(body):
            return True
    if work:
        scripts = Path(work) / "opencw" / "scripts"
        if scripts.is_dir():
            for f in scripts.rglob("*.cs"):
                try:
                    if f.stat().st_size > 2_000_000:
                        continue
                    if word.search(f.read_text(encoding="utf-8", errors="ignore")):
                        return True
                except OSError:
                    continue
    return False


def analyze_pr(repo, diff, work=None):
    """Deterministic Radicle Data Guard scan of a pull request diff."""
    report = {"repo": repo, "applies": applies(repo), "violations": [], "blocking_reasons": [],
              "summary": "", "at": time.time()}
    if not report["applies"]:
        return {"repo": repo, "applies": False, "violations": [], "blocking_reasons": [], "summary": ""}
    files = []
    for path, text in diffplan.split_files(diff or ""):
        files.append((_clean(UNSAFE_PATH.sub("_", path)[:400]), text))
    bodies = {p: "\n".join(_body_lines(t)) for p, t in files}
    violations, seen = [], set()

    def add(v):
        key = (v["path"], v["line"], v["category"])
        if key not in seen and len(violations) < MAX_VIOLATIONS:
            seen.add(key)
            violations.append(v)

    for path, text in files:
        if not product(path):
            continue
        low = path.lower()
        in_opencw = low.startswith("opencw/") or "/opencw/" in low
        body = bodies.get(path, "")
        file_has_loader = bool(RADICLE_LOADER_RE.search(body))
        full_source = ""
        if work:
            candidate = Path(work) / path
            try:
                if candidate.is_file():
                    full_source = candidate.read_text(encoding="utf-8", errors="replace")
            except OSError:
                full_source = ""
        visual_lines = _visual_id_lines(full_source) if full_source else _visual_id_lines_from_diff(text)
        fo4_vars = set()
        for number, line in diffplan.added_lines(text):
            m = re.search(r"\b([A-Za-z_]\w*)\s*=\s*(?:\"[^\"]*\"|[^;]*?(?:Fallout|fallout))", line)
            if m and (FO4_EXT_RE.search(line) or FO4_HINT_RE.search(line)):
                fo4_vars.add(m.group(1))
        added = diffplan.added_lines(text)
        for number, line in added:
            code, _strings, bare = split_line(line, path)
            if in_opencw:
                api = _direct_hit(code, line, fo4_vars)
                if api:
                    add(_violation(path, number, "direct-file-read",
                                   f"opens/parses raw Fallout 4 game files directly via {api} instead of reading records through Radicle.Interop",
                                   "Radicle.Interop (GetRecord/TryGetGameSetting/TryGetGlobal) for every .esm/.esp/.esl/.ba2 record"))
                    continue
            lit = _string_hit(code, line)
            if lit is not None:
                add(_violation(path, number, "string-matched-data",
                               f"string-matches Fallout 4 data by name/id ({lit!r}) instead of its record fields",
                               "KYWD keywords, record flags and GMST/GLOB values via Radicle.Interop (KYWD, ALCH, SPEL, MGEF, AVIF, PERK as applicable)"))
                continue
            if SET_STAGE_RE.search(code) and QUEST_CONTEXT_RE.search(line):
                add(_violation(path, number, "string-matched-data",
                               "hardcodes a quest stage shortcut instead of the quest record's real stage/flag data",
                               "KYWD keywords, record flags and GLOB/GMST values via Radicle.Interop"))
                continue
            if FORMID_HEX_RE.search(code) and QUEST_CONTEXT_RE.search(line):
                add(_violation(path, number, "string-matched-data",
                               "hardcodes a quest-only FormID instead of resolving the record through Radicle",
                               "Radicle.Interop record lookup by editor id / KYWD keyword (KYWD, GLOB, GMST via Radicle.Interop)"))
                continue
            hit = _hardcoded_hit(code, bare, line, file_has_loader, path=path, in_visual_id_type=(number in visual_lines))
            if hit and not _is_fallback(line, code, file_has_loader):
                add(_violation(path, number, "hardcoded-fo4-rules", hit[0], hit[1]))
        area = _area_of(path, body)
        if area and not file_has_loader:
            decls = [(CLASS_DECL_RE.search(line).group(1), number) for number, line in added if CLASS_DECL_RE.search(line)]
            candidates = [(name, number) for name, number in decls if SYSTEM_NAME_RE.search(name)]
            if not candidates and _is_new_file(text):
                stem = path.rsplit("/", 1)[-1][:-3]
                if SYSTEM_NAME_RE.search(stem):
                    candidates = [(stem, added[0][0] if added else 1)]
            claims_gameplay = bool(PARITY_RE.search(body)) or area in ("combat", "simulation")
            if candidates and claims_gameplay:
                for name, number in candidates:
                    if not _has_live_caller(name, path, [(p, bodies.get(p, "")) for p, _t in files], work):
                        add(_violation(path, number, "unwired-parity",
                                       f"new {area} system {name} claims Fallout 4/gameplay behaviour but never references Radicle.Interop and has no live caller in opencw/scripts/",
                                       "Radicle.Interop record access (GMST, GLOB, KYWD, SPEL, MGEF, ALCH, BPTD, PROJ, EXPL, AVIF, PERK, WEAP, ARMO) driven by a live caller in opencw/scripts/"))
    violations.sort(key=lambda v: (v["path"], v["line"], v["category"]))
    report["violations"] = violations
    report["blocking_reasons"] = [f"{v['path']}:{v['line']} [{v['category']}] {v['explanation']}" for v in violations]
    counts = ", ".join(f"{c}: {sum(1 for v in violations if v['category'] == c)}" for c in CATEGORIES if any(v["category"] == c for v in violations))
    report["summary"] = (f"{len(violations)} blocking Radicle Data Guard violation(s) ({counts}): raw Fallout 4 files, "
                         "invented rules, string-matched data or unwired parity must go through Radicle.Interop."
                         if violations else
                         "No Radicle Data Guard violations: no direct Fallout 4 file reads, hardcoded Fallout 4 rules, "
                         "string-matched data or unwired parity systems found.")
    return report


def finding(hit):
    """A high-severity blocking finding for one violation, compatible with findings.py/blocking.py."""
    return {"severity": "high", "kind": "correctness", "path": hit["path"], "line": hit["line"],
            "title": f"Radicle Data Guard ({hit['category']}): {hit['explanation']}"[:120],
            "detail": f"`{hit['path']}:{hit['line']}` — `{hit['category']}`: {hit['explanation']} Replace with: {hit['replacement']}"}


def _covers(f, violation):
    if f.get("path") != violation["path"] or not f.get("line") or f.get("hold"):
        return False
    if f["line"] == violation["line"]:
        return True
    return abs(int(f["line"]) - int(violation["line"])) <= 2 and bool(RADICLE_FINDING_RE.search(str(f.get("title") or "")))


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
        "<radicle_data_guard>",
        f"Radicle Data Guard (blocking commit status `{STATUS}`) applies to {repo}. "
        "Fallout 4 gameplay data and rules must be read from real Fallout 4 records through "
        "Radicle.Interop, never invented or hand-parsed. Enforce all four rules:",
        "1. direct-file-read: no C# in opencw/ may open/parse raw Fallout 4 files (.esm/.esp/.esl/.ba2/.nif/.hkx/.bgsm/.bgem/.fuz/.lip/.pex/.tri) "
        "via File.Open/File.ReadAllBytes/File.ReadAllText/File.OpenRead/FileStream/BinaryReader/StreamReader/MemoryMappedFile; use Radicle.Interop instead.",
        "2. hardcoded-fo4-rules: no invented Fallout 4 formulas, drain rates, stat penalties, stealth/detection rates, damage/limb/stagger/chem "
        "multipliers, crafting/barter/XP tables, or 'placeholder judged against FO4 feel' constants; read GMST/GLOB values via Radicle.Interop and "
        "use the real Papyrus hooks (for example HC_Manager for survival) instead of re-implementing vanilla scripts.",
        "3. string-matched-data: no Contains/Equals/StartsWith matching of item, actor, spell or quest names and no hardcoded quest-only "
        "FormIDs/stage shortcuts; use KYWD keywords, record flags, GMST/GLOB values and Radicle.Interop record fields.",
        "4. unwired-parity: a new system in OpenCw.Combat, OpenCw.Ui or OpenCw.Simulation claiming Fallout 4 parity must reference Radicle.Interop "
        "and have a live caller in opencw/scripts/.",
        "Allowed (do not flag): pure math/geometry/engine helpers; thin fallback defaults only when the same file's production path loads real "
        "values from Radicle (Radicle.Interop, GMST, GLOB, TryGetGameSetting, TryGetGlobal, GetRecord) and the fallback is only for headless tests "
        "with no .esm mounted; test fixtures under tests/ (*Tests.cs/*Spec.cs); reading non-Fallout files such as settings/save JSON, logs or Godot .tscn/.tres/.gdshader assets.",
    ]
    if violations:
        lines.append("Deterministic Radicle Data Guard hits in this diff (file:line [category] explanation -> replacement):")
        lines += [f"- {v['path']}:{v['line']} [{v['category']}] {v['explanation']} -> {v['replacement']}" for v in violations[:30]]
    else:
        lines.append("Deterministic scan: no Radicle Data Guard hits in this diff; still check the four rules above by eye.")
    lines.append("For every violation you confirm, raise a high-severity correctness finding at the exact file:line whose title/detail name the "
                 "category (direct-file-read | hardcoded-fo4-rules | string-matched-data | unwired-parity), say in plain English what is faked or "
                 "bypassed, and name the real Radicle record type(s) (GMST, GLOB, KYWD, SPEL, MGEF, ALCH, BPTD, PROJ, EXPL, NAVM, AVIF, PERK, WEAP, "
                 "ARMO, WTHR, SNDR, Radicle.Interop) or Papyrus hook (HC_Manager, etc.) that should replace it.")
    lines.append("</radicle_data_guard>")
    return "\n" + "\n".join(lines) + "\n"


def section(violations, sanitize):
    """Markdown review-comment section listing each blocking violation."""
    if not violations:
        return ""
    def clean(value):
        text = _plain(value)
        return sanitize(text) if sanitize else text
    rows = "\n".join(f"- `{clean(v['path'])}:{v['line']}` [{clean(v['category'])}] {clean(v['explanation'])} "
                     f"Replace with: {clean(v['replacement'])}." for v in violations)
    return ("### Radicle Data Guard (blocking)\n" + rows +
            "\n\nEach one blocks this pull request until the code reads the real Fallout 4 records through "
            "Radicle.Interop (or the finding is dismissed with a reason).")


def _path(repo, number):
    slug = str(repo or "").replace("/", "__")
    return PR.DATA / "radicle-guard" / slug / f"{int(number)}.json"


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


def status_for(report, open_findings=()):
    """Compute `(state, description)` for the `pr-review/radicle-data-guard` GitHub commit status."""
    if not report:
        return "success", "No Radicle data bypasses or fake FO4 rules detected"
    reasons = list(report.get("blocking_reasons") or ())
    if not reasons and report.get("violations"):
        reasons = [f"{len(report['violations'])} Radicle Data Guard violation(s)"]
    guard_high = [
        f for f in (open_findings or ())
        if isinstance(f, dict)
        and f.get("status") in ("open", "partial")
        and f.get("severity") == "high"
        and not f.get("explained")
        and RADICLE_FINDING_RE.search(f"{f.get('title') or ''} {f.get('detail') or ''} {f.get('kind') or ''}")
    ]
    if guard_high and not reasons:
        reasons.append(f"{len(guard_high)} high-severity Radicle Data Guard finding{'s' if len(guard_high) != 1 else ''}")
    if reasons:
        return "failure", ("Radicle Data Guard: " + "; ".join(reasons))[:140]
    return "success", "No Radicle data bypasses or fake FO4 rules detected"


def publish(repo, number, sha, report, open_findings=()):
    """Post `pr-review/radicle-data-guard` commit status on GitHub for `(repo, sha)`."""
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
        errorlog.report("github", "Posting Radicle Data Guard commit status failed", exc, repo=repo, number=number, sha=sha)
        return False
    except Exception as exc:
        errorlog.report("github", "Posting Radicle Data Guard commit status failed", exc, repo=repo, number=number, sha=sha)
        return False
    PUBLISHED[key] = (state, desc)
    if isinstance(gate_pub, dict):
        gate_pub[key] = (state, desc)
    PR.trim(PUBLISHED)
    return True
