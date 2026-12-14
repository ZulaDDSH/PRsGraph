"""Plain-code scan of the lines a pull request adds for values that single out one case (see docs/code-notes/pr-review.md)."""
import fnmatch
import json
import re
import urllib.error
import urllib.parse

import diffplan
import findings
from comment_format import UNSAFE_PATH
from prompts import ONE_OFF_RE, ONE_OFF_TITLE, SCANNED_RE, is_one_off

PR = None
CONFIG_PATH = ".pr-review/one-off.json"
MAX_HITS = 30
MAX_LINE = 2000

CODE_RE = re.compile(r"\.(?:c|cc|cpp|cxx|h|hh|hpp|inl|cs|java|kt|py|pyw|js|jsx|mjs|cjs|ts|tsx|rs|go|lua|gd|psc|swift|rb|php|hlsl|glsl|fx|sh|ps1)$", re.I)
SKIP_RE = re.compile(r"(?:^|/)(?:tests?|__tests__|testdata|test_data|fixtures?|mocks?|vendor|third_party|extern|external|node_modules|dist|generated|target)/"
                     r"|(?:^|/)[^/]*\.tests?/|(?:^|/)(?:test_|conftest\.)[^/]*$|[._](?:test|tests|spec)\.\w+$|\.(?:config|generated|designer|min|g)\.\w+$", re.I)
SKIP_NAME_RE = re.compile(r"(?:Tests?|Spec)\.\w+$")
NEW_NAME_RE = re.compile(r"(?m)^(?:--- /dev/null|rename to |new file mode )")

STRING = r"\"(?:[^\"\\]|\\.)*\"|'(?:[^'\\]|\\.)*'|`(?:[^`\\]|\\.)*`"
HOLE = r"\{(?:[^{}\"]|\"(?:[^\"\\]|\\.)*\")*\}"
CS_STRING = (rf"(?:(?<=\$@)|(?<=@\$))\"(?:[^\"{{]|\"\"|\{{\{{|{HOLE})*\"|(?<=@)\"(?:[^\"]|\"\")*\""
             rf"|(?<=\$)\"(?:[^\"\\{{]|\\.|\{{\{{|{HOLE})*\"")
HOLE_RE = re.compile(HOLE)
QUOTED_RE = re.compile(r"\"((?:[^\"\\]|\\.)*)\"")
RUST_CHAR = r"'(?:[^'\\]|\\(?:.|x[0-9a-fA-F]{2}|u\{[0-9a-fA-F_]+\}))'"
RUST_RAW = r"b?r(?P<rh>#*)\".*?\"(?P=rh)"
RUST_STRING = rf'{RUST_RAW}|b?"(?:[^"\\]|\\.)*"|{RUST_CHAR}'
C_STYLE = re.compile(rf"({STRING})|(//.*|/\*.*?(?:\*/|$))")
CS_STYLE = re.compile(rf"({CS_STRING}|{STRING})|(//.*|/\*.*?(?:\*/|$))")
RUST_STYLE = re.compile(rf"({RUST_STRING})|(//.*|/\*.*?(?:\*/|$))")
HASH_STYLE = re.compile(rf"({STRING})|(#.*)")
DASH_STYLE = re.compile(rf"({STRING})|(--.*)")
HASH_FILES = (".py", ".pyw", ".sh", ".ps1", ".rb", ".gd")
BLOCK_COMMENT_LINE = re.compile(r"^\s*(?://|\*(?:\s|/|$))")
POINTER_FILES = (".c", ".cc", ".cpp", ".cxx", ".h", ".hh", ".hpp", ".inl", ".rs", ".go", ".cs")
POINTER_WRITE = re.compile(r"^\s*\*\s*[A-Za-z_][\w.\[\]>-]*\s*=(?!=)[^;]*;")
LONG_STRING_RE = re.compile(r"/\*.*?(?:\*/|$)|([\"'`])((?:[^\\\"'`]+|\\.|(?!\1)[\"'`])*)(?:(\1)|\\?$)")

HEX_RE = re.compile(r"(?<![0-9A-Za-z_])0[xX]([0-9A-Fa-f]{6,8})[uUlL]{0,3}(?![0-9A-Za-z_])")
PLUGIN_RE = re.compile(r"(?<![0-9A-Za-z_])([0-9A-Fa-f]{6,8}):[^\"':|/\\`<>\x00-\x1f\x7f]{1,60}?\.es[mpl](?![0-9A-Za-z_])", re.I)
FORM_RE = re.compile(r"(?<![0-9A-Za-z_#-])((?:0[0-9A-Fa-f]{7})|(?:FE[0-9A-F]{6}))(?![0-9A-Za-z_-])")

TITLE_ID_RE = re.compile(r"(?<![0-9A-Za-z_])(?:0[xX]([0-9A-Fa-f]{3,8})|((?=[A-Fa-f]*[0-9])[0-9A-Fa-f]{6,8}))(?=[uUlL]{0,3}(?![0-9A-Za-z_]))")

WORD_RE = re.compile(r"[A-Za-z_]\w*")
PART_RE = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+")

NUMBER = r"(-?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)[fFdD]?"
THREE = rf"{NUMBER}\s*,\s*{NUMBER}\s*,\s*{NUMBER}"
POSITION_RE = re.compile(rf"position \(\s*{THREE}\s*\)", re.I)
VECTOR_RE = re.compile(rf"(?:vec(?:tor)?3\w*|point3\w*|float3|position|location)(?:\s+\w+)?(?:\.set)?\s*=?\s*(?:new\s*)?[({{\[]\s*{THREE}\s*[)}}\]]", re.I)
XYZ_RE = re.compile(rf"\bx\s*[:=]\s*{NUMBER}\s*,\s*y\s*[:=]\s*{NUMBER}\s*,\s*z\s*[:=]\s*{NUMBER}", re.I)
TRIVIAL = {0.0, 0.5, 1.0, 2.0}
NOT_A_PLACE_RE = re.compile(r"aabb|bounds|extent|size|scale|colou?r|rgb|rotation|euler|direction|dimension", re.I)
BITS_BEFORE_RE = re.compile(r"(?:(?<!&)&|(?<!\|)\||\^|<<|>>|\*)[\s(]*$")
BITS_AFTER_RE = re.compile(r"^[\s)]*(?:&(?!&)|\|(?!\|)|\^|<<|>>|\*)")


def parse_config(raw):
    data = json.loads(raw)
    return {key: [x for x in data.get(key) or [] if isinstance(x, str)] for key in ("terms", "allowIds", "skipPaths")}


def load_config(repo, ref):
    """(config, note for the review) from the repository's one-off.json at the base commit: {} when it has none, None when it cannot be read."""
    try:
        raw = PR.gh(f"/repos/{repo}/contents/{CONFIG_PATH}?ref={urllib.parse.quote(str(ref), safe='')}", accept="application/vnd.github.raw")
        return parse_config(raw), ""
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return {}, ""
        why = f"GitHub answered {exc.code}"
    except Exception as exc:
        why = type(exc).__name__
    return None, f"{CONFIG_PATH} could not be read ({why}), so the one-off scan was skipped."


def product(path, skip=()):
    if not CODE_RE.search(path) or SKIP_RE.search(path) or SKIP_NAME_RE.search(path):
        return False
    return not any(fnmatch.fnmatchcase(path, p) or path.startswith(p.rstrip("/") + "/") for p in skip)


def split_line(line, path):
    """(the line without comments, the contents of its string literals, the line without comments and strings)."""
    low = path.lower()
    style = HASH_STYLE if low.endswith(HASH_FILES) else DASH_STYLE if low.endswith(".lua") else CS_STYLE if low.endswith(".cs") else RUST_STYLE if low.endswith(".rs") else C_STYLE
    if style in (C_STYLE, CS_STYLE, RUST_STYLE) and BLOCK_COMMENT_LINE.match(line) and not (low.endswith(POINTER_FILES) and POINTER_WRITE.match(line)):
        if line.lstrip().startswith("//") or "*/" not in line:
            return "", [], ""
        line = line.split("*/", 1)[1]
    found = [m for m in style.finditer(line) if m.group(1)]
    strings = [m.group(1)[1:-1] for m in found]
    if style is CS_STYLE:
        strings += [text for m in found if line.endswith(("$", "$@"), 0, m.start()) for hole in HOLE_RE.findall(m.group(1))
                    for text in QUOTED_RE.findall(hole)]
    return style.sub(lambda m: m.group(1) or " ", line), strings, style.sub(" ", line)


def long_strings(line):
    """The closed string literals of a line over MAX_LINE, in linear time."""
    return [m[2] for m in LONG_STRING_RE.finditer(line) if m[3]]


def short_id(digits):
    return digits.upper().lstrip("0")


STANDARD_HEX_CONSTANTS = {
    "10FFFF", "7FFFFFFF", "FFFFFF", "FFFFFFFF", "FFFF", "FFFD", "FEFF", "D800", "DBFF", "DC00", "DFFF",
}


def mask(digits):
    """True for a bit mask, flag, Unicode sentinel or limit, which no record ID looks like."""
    digits = digits.upper()
    stripped = digits.lstrip("0")
    return (len(digits.replace("0", "")) <= 1 or set(digits) <= {"0", "F"} or len(set(digits)) == 1
            or digits in STANDARD_HEX_CONSTANTS or stripped in STANDARD_HEX_CONSTANTS)


def in_range(digits):
    """A record ID starts with a load order byte (00 to 07) or FE for a light plugin; hashes, colors and magic numbers rarely do."""
    return int(digits, 16) < 0x08000000 or len(digits) == 8 and digits[:2].upper() == "FE"


def record_ids(code, strings):
    """[(value as written, its hex digits)]"""
    out = [(m.group(0), m.group(1)) for m in HEX_RE.finditer(code)
           if in_range(m.group(1)) and not BITS_BEFORE_RE.search(code[max(0, m.start() - 20):m.start()])
           and not BITS_AFTER_RE.match(code[m.end():m.end() + 20])]
    for text in strings:
        out += [(m.group(0), m.group(1)) for m in PLUGIN_RE.finditer(text)]
        rest = PLUGIN_RE.sub(" ", text)
        out += [(m.group(1), m.group(1)) for m in FORM_RE.finditer(rest) if not rest.endswith("0x", 0, m.start(1))]
    return [(value, digits) for value, digits in out if not mask(digits)]


def parts(text):
    return tuple(p.lower() for p in PART_RE.findall(text))


def term_index(terms):
    """{first word: {words: the term as written}}, with each term also listed as one run-together word."""
    index = {}
    for term in terms:
        words = parts(term)
        if len("".join(words)) < 3:
            continue
        for form in (words, ("".join(words),)):
            index.setdefault(form[0], {})[form] = term
    return index


def terms_in(text, index):
    words, found, i = parts(text), [], 0
    while i < len(words):
        forms = index.get(words[i], {})
        best = max((f for f in forms if words[i:i + len(f)] == f), key=len, default=None)
        if best:
            found.append(forms[best])
        i += len(best) if best else 1
    return found


def positions(code):
    out = []
    for pattern in (VECTOR_RE, XYZ_RE):
        for m in pattern.finditer(code):
            sizes = [abs(float(n)) for n in m.groups()]
            if not TRIVIAL.intersection(sizes) and max(sizes) >= 10 and len(set(m.groups())) > 1 and not NOT_A_PLACE_RE.search(code[:m.start(1)]):
                out.append("position (" + ", ".join(m.groups()) + ")")
    return list(dict.fromkeys(out))


def allowed_ids(config):
    return {short_id(re.sub(r"^0[xX]", "", x.split(":")[0].strip())) for x in config.get("allowIds") or ()}


def scan(diff, config=None):
    """[{"path", "line", "value"}] for the added lines of product code, one per value in each file."""
    config = config or {}
    allowed = allowed_ids(config)
    index = term_index(config.get("terms") or ())
    found = {}

    def add(path, line, value):
        path, value = UNSAFE_PATH.sub("_", path)[:400], UNSAFE_PATH.sub("_", value)
        found.setdefault((path, value.lower()), {"path": path, "line": line, "value": value})
    for path, text in diffplan.split_files(diff):
        if not product(path, config.get("skipPaths") or ()):
            continue
        if index and NEW_NAME_RE.search(text.split("\n@@ ", 1)[0]):
            for term in terms_in(path.rsplit("/", 1)[-1].rsplit(".", 1)[0], index):
                add(path, 1, term)
        for number, line in diffplan.added_lines(text):
            long = len(line) > MAX_LINE
            code, strings, bare = (line, long_strings(line), "") if long else split_line(line, path)
            for value, digits in record_ids(code, strings):
                if short_id(digits) not in allowed:
                    add(path, number, value)
            if long:
                continue
            if index:
                for token in WORD_RE.findall(bare) + strings:
                    for term in terms_in(token, index):
                        add(path, number, term)
            for value in positions(bare) if config else ():
                add(path, number, value)
    return list(found.values())


def long_lines(diff, config):
    """How many added lines of product code are too long for every rule but the record ID one."""
    return sum(len(line) > MAX_LINE for path, text in diffplan.split_files(diff) if product(path, config.get("skipPaths") or ())
               for _, line in diffplan.added_lines(text))


def plain(value):
    return " ".join(str(value).replace("<", "").replace(">", "").split())[:200]


def hints(hits):
    if not hits:
        return ""
    return "\n<one_off_hits>\n" + "".join(f"- {plain(h['path'])}:{h['line']} {plain(h['value'])}\n" for h in hits[:MAX_HITS]) + "</one_off_hits>\n"


def finding(hit):
    title = f"{ONE_OFF_TITLE} {hit['value']} named in {hit['path'].rsplit('/', 1)[-1]}"
    return {"path": hit["path"], "line": hit["line"], "severity": "medium", "kind": "maintainability", "title": title[:160]}


def scanned(finding):
    """The value in the title of a finding this scan wrote, else None."""
    found = SCANNED_RE.match(finding["title"])
    if found and finding["path"].rsplit("/", 1)[-1].startswith(finding["title"][found.end(1):].removeprefix(" named in ")):
        return found[1]
    return None


def key(value):
    """One value in the form it is compared in: a record ID without prefix or leading zeros, a position as its three numbers, a name as its
    joined words."""
    place = POSITION_RE.fullmatch(value)
    if place:
        return tuple(map(float, place.groups()))
    found = TITLE_ID_RE.match(value)
    return short_id(found[1] or found[2]) if found else "".join(parts(value))


def named(finding, terms=None):
    """The values a one-off title names, its file name and stem left out: the scan's own value, or the record IDs, positions and repository
    words (`terms`, from term_index) in a reviewer's wording."""
    written = scanned(finding)
    if written:
        return {key(written)}
    title = ONE_OFF_RE.sub("", finding["title"])
    base = finding["path"].rsplit("/", 1)[-1]
    for name in filter(None, (finding["path"], base)):
        title = re.sub(re.escape(name), " ", title, flags=re.I)
    places = {tuple(map(float, numbers)) for numbers in POSITION_RE.findall(title)}
    title = POSITION_RE.sub(" ", title)
    stem = base.rsplit(".", 1)[0]
    words = parts(stem)
    index = terms or {}
    in_a_term = words and (words in index.get(words[0], {}) or len(words) == 1 and any(words[0] in form for forms in index.values() for form in forms))
    if stem and not in_a_term:
        title = re.sub(rf"(?<!\w){re.escape(stem)}(?!\w)", " ", title, flags=re.I)
    return (places | {short_id(prefixed or bare) for prefixed, bare in TITLE_ID_RE.findall(title)}
            | {key(term) for term in terms_in(PLUGIN_RE.sub(" ", title), terms or {})})


def same_value(a, b, terms=None):
    """Whether two one-off findings are about the same value; None when neither is the scan's and their wording has to decide."""
    mine, theirs = named(a, terms), named(b, terms)
    if mine and theirs:
        return bool(mine & theirs)
    return False if scanned(a) or scanned(b) else None


def covers(finding, values, hit):
    """Whether a one-off finding that names `values` (see named) reports this hit."""
    if finding["path"] != hit["path"]:
        return False
    if values:
        return key(hit["value"]) in values
    reach = findings.NEAR if finding.get("status") == "dismissed" else 0
    return bool(finding.get("line")) and abs(finding["line"] - hit["line"]) <= reach


def uncovered(hits, new, previous, tracked, terms=None):
    """The hits that neither a new finding of this review nor a standing tracked one already reports. A finding whose title names values covers
    only those; one that names none covers its own line, or the lines near it once dismissed. A reviewer's one-off finding that covers a hit is
    raised to medium, so it still holds the pull request. One that repeats a tracked scan finding is removed from `new` unless it is high or
    about security."""
    resolved = {p["id"] for p in previous if p["status"] == "resolved"}
    standing = [f for f in tracked if f["status"] in ("open", "partial", "dismissed") and f["id"] not in resolved]
    values = {id(f): named(f, terms) for f in standing + new if is_one_off(f)}
    known = {(f["path"], key(scanned(f))) for f in standing if scanned(f)}
    new[:] = [n for n in new if n["severity"] == "high" or n.get("kind") == "security"
              or not any((n["path"], value) in known for value in values.get(id(n), ()))]
    dismissed = [f for f in standing if f["status"] == "dismissed"]
    out = []
    for hit in hits:
        def same(f):
            return is_one_off(f) and covers(f, values[id(f)], hit)
        reported = [f for f in new if not f.get("hold") and same(f)]
        for f in reported:
            if f["severity"] == "low":
                f["severity"] = "medium"
            if f.get("kind") == "docs":
                f["kind"] = "maintainability"
        kept = [f for f in reported if not any(findings.duplicate(f, d, terms) and not findings.escalated(f, d) for d in dismissed)]
        if not kept and not any(same(f) for f in standing):
            out.append(hit)
    return out


def capped(hits, tracked, previous, terms=None):
    """The hits to raise now: every one whose finding this review marked resolved, then others while fewer than MAX_HITS scan findings still
    hold the pull request."""
    resolved = {p["id"] for p in previous if p["status"] == "resolved"}
    unfixed = [f for f in tracked if f["status"] in ("open", "partial")]
    marked = [(f, named(f, terms)) for f in unfixed if f["id"] in resolved and is_one_off(f)]
    back = [h for h in hits if any(covers(f, values, h) for f, values in marked)]
    taken = len(back) + sum(1 for f in unfixed if f["id"] not in resolved and scanned(f) and not findings.cleared(f))
    return back + [h for h in hits if h not in back][:max(0, MAX_HITS - taken)]


def section(hits, sanitize):
    rows = "\n".join(f"- `{sanitize(plain(h['path']))}:{h['line']}` names `{sanitize(plain(h['value']))}`" for h in hits)
    return ("### One-off fixes found by the code scan\n" + rows +
            "\n\nEach one holds this pull request until the code handles every case of that kind from its data, or the finding is dismissed.")
