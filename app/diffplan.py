"""Plan how a pull request diff is reviewed when it is too big for one prompt. Pure functions, no server state."""
import re

NOISE = re.compile(
    r"(^|/)(package-lock\.json|yarn\.lock|pnpm-lock\.yaml|Cargo\.lock|poetry\.lock|composer\.lock|go\.sum|Pipfile\.lock)$"
    r"|\.(min\.js|min\.css|map|lock|svg|png|jpe?g|gif|ico|dds|nif|pdb|dll|exe|so|dylib|lib|bin|zip|7z|nupkg|snupkg|ogg|wav|mp3|ttf|otf|uid|import)$"
    r"|\.(g|generated|designer)\.cs$|\.pb\.go$|(^|/)(dist|node_modules)/", re.I)
BINARY_ASSET = re.compile(r"\.(svg|png|jpe?g|gif|ico|dds|nif|ogg|wav|mp3|ttf|otf|nupkg|snupkg|dll|pdb|exe|so|dylib|lib|bin|zip|7z|wasm|pck|ba2|esm|esp|esl|hkx|tri|lip|fuz|xwm|swf)$", re.I)
GENERATED_CODE = re.compile(r"\.(g|generated|designer)\.cs$|\.pb\.go$|\.(uid|import)$", re.I)
LOCK_FILE = re.compile(r"(^|/)(package-lock\.json|yarn\.lock|pnpm-lock\.yaml|Cargo\.lock|poetry\.lock|composer\.lock|go\.sum|Pipfile\.lock)$", re.I)
DOCS_FILE = re.compile(r"(^|/)(docs?|documentation|wiki)/|\.(md|mdx|rst|txt|adoc)$", re.I)
MAX_LISTED = 25
NOPATCH = "[GitHub gave no patch for this file: it is too large or binary]"
UNREADABLE = "(unreadable file header)"
BINARY = re.compile(r"(?m)^(Binary files .* differ|GIT binary patch)$")
REMOVED = re.compile(r"(?m)^(deleted file mode \d+|\+\+\+ /dev/null|Binary files .* and /dev/null differ)$")


HEADER = re.compile(r'diff --git (?:"a/(?:[^"\\]|\\.)*"|a/.*?) (?:"b/((?:[^"\\]|\\.)*)"|b/(.*))')
ESCAPES = {"n": 10, "t": 9, "a": 7, "b": 8, "f": 12, "r": 13, "v": 11, '"': 34, "\\": 92}


def quote(path):
    data = path.encode("utf-8")
    if all(32 < byte < 127 and byte not in (34, 92) for byte in data):
        return path
    return '"' + "".join(chr(byte) if 32 <= byte < 127 and byte not in (34, 92) else f"\\{byte:03o}" for byte in data) + '"'


def unquote(text):
    """A path from inside the double quotes git puts around unusual names: backslash escapes and octal bytes (non-ASCII is written as UTF-8 bytes)."""
    raw, i = bytearray(), 0
    while i < len(text):
        c = text[i]
        if c == "\\" and i + 1 < len(text):
            octal = re.match(r"[0-3][0-7]{2}", text[i + 1:i + 4])
            if octal:
                raw.append(int(octal.group(), 8))
                i += 4
                continue
            raw.append(ESCAPES.get(text[i + 1], ord(text[i + 1]) & 0x7f))
            i += 2
            continue
        raw += c.encode("utf-8")
        i += 1
    return raw.decode("utf-8", "replace")


def split_files(diff):
    """[(path, text)] in diff order. Text before the first 'diff --git' is dropped. Quoted headers (names with unusual characters) are read too;
    a header that cannot be read at all is listed as "(unreadable file header)" rather than dropped."""
    out = []
    for chunk in re.split(r"(?m)^(?=diff --git )", diff):
        if not chunk.startswith("diff --git "):
            continue
        head = HEADER.match(chunk)
        out.append(((unquote(head.group(1)) if head.group(1) is not None else head.group(2).strip()) if head else UNREADABLE, chunk))
    return out


def removed(text):
    """True when one file's diff deletes the file: a `deleted file mode` line, `+++ /dev/null` or a binary marker against /dev/null before the
    first hunk. A deletion leaves no content to inspect, so a deleted file without a readable patch (binary, or too large) still counts as reviewed."""
    head = re.split(r"(?m)^@@ ", text, maxsplit=1)[0]
    return bool(REMOVED.search(head))


def missing_files(count):
    """A placeholder for `count` files the listing did not return: it carries no patch, so the review is reported as incomplete."""
    name = f"{count} more file{'' if count == 1 else 's'} GitHub did not list"
    return f"diff --git a/{name} b/{name}\n--- a/{name}\n+++ b/{name}\n{NOPATCH}\n"


def changed_lines(text):
    """[(marker, line without it)] for each added ('+') and removed ('-') line inside the hunks of one file's diff. The '--- a/x' and '+++ b/x'
    lines before the first '@@' are file headers; after it, such a line is a changed line whose text starts with '--' or '++'."""
    out, in_hunk = [], False
    for line in text.splitlines():
        if line.startswith("diff --git "):
            in_hunk = False
        elif line.startswith("@@ "):
            in_hunk = True
        elif in_hunk and line[:1] in ("+", "-"):
            out.append((line[0], line[1:]))
    return out


def added_lines(text):
    """[(line number in the new file, text)] for each added line of one file's diff."""
    out, number = [], None
    for line in text.split("\n"):
        line = line.removesuffix("\r")
        head = HUNK_HEAD.match(line)
        if head:
            number = int(head.group(2))
        elif number is not None and not line.startswith(("-", "\\")):
            if line.startswith("+"):
                out.append((number, line[1:]))
            number += 1
    return out


def count_lines(text):
    lines = changed_lines(text)
    return sum(1 for m, _ in lines if m == "+"), sum(1 for m, _ in lines if m == "-")


HUNK_HEAD = re.compile(r"^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@(.*)$")


def cut_hunk(hunk, size):
    """One hunk as several smaller hunks of at most `size` characters, each with a correct `@@ -a,b +c,d @@` header so line numbers stay right.
    A hunk whose header cannot be read stays whole."""
    first, *lines = hunk.rstrip("\n").split("\n")
    match = HUNK_HEAD.match(first)
    if not match:
        return [hunk]
    old_next, new_next, tail = int(match.group(1)), int(match.group(2)), match.group(3)
    out, current, used, old_start, new_start, old_count, new_count = [], [], 0, old_next, new_next, 0, 0

    def flush():
        out.append(f"@@ -{old_start},{old_count} +{new_start},{new_count} @@{tail}\n" + "\n".join(current) + "\n")
    for line in lines:
        if current and used + len(line) + 1 > size:
            flush()
            current, used, old_start, new_start, old_count, new_count = [], 0, old_next, new_next, 0, 0
        current.append(line)
        used += len(line) + 1
        if line.startswith("\\"):
            continue
        if not line.startswith("+"):
            old_count += 1
            old_next += 1
        if not line.startswith("-"):
            new_count += 1
            new_next += 1
    if current:
        flush()
    return out


def split_hunks(text, limit):
    """One file's diff as pieces of at most `limit` characters, cut between hunks and each starting with the file's header lines. A hunk bigger
    than the limit is cut into smaller hunks first (`cut_hunk`)."""
    head, *hunks = re.split(r"(?m)^(?=@@ )", text)
    hunks = [piece for hunk in hunks for piece in (cut_hunk(hunk, limit - len(head) - 100) if len(head) + len(hunk) > limit else [hunk])]
    pieces, current = [], ""
    for hunk in hunks:
        if current and len(head) + len(current) + len(hunk) > limit:
            pieces.append(head + current)
            current = ""
        current += hunk
    if current:
        pieces.append(head + current)
    return pieces or [text]


def hunk_ranges(diff):
    """{path: [(first, last)]}: head lines actually present in each readable hunk of `diff`, per file."""
    out = {}
    for path, text in split_files(diff):
        ranges = out.setdefault(path, [])
        first = length = seen = 0
        for line in text.splitlines():
            head = HUNK_HEAD.match(line)
            if head:
                first, count = int(head.group(2)), re.search(r"\+\d+(?:,(\d+))?", line).group(1)
                length, seen = int(count) if count is not None else 1, 0
            elif line.startswith(("+", " ")) and seen < length:
                seen += 1
                if seen == 1:
                    ranges.append((first, first))
                else:
                    ranges[-1] = (first, first + seen - 1)
            elif line and not line.startswith(("-", "\\")):
                length = 0
    return out


def replace_files(diff, replacement_diff):
    """Replace NOPATCH entries in `diff` with the matching file blocks from `replacement_diff` (e.g. from local `git diff -M`)."""
    repl = dict(split_files(replacement_diff))
    if not repl:
        return diff
    out = []
    for path, chunk in split_files(diff):
        if NOPATCH in chunk and path in repl:
            out.append(repl[path])
        else:
            out.append(chunk)
    return "".join(out)


def _compact_pair(old_line, new_line, ctx_chars=35):
    """O(n) common prefix/suffix trim inside a paired (-/+) prose line, keeping every edit and `ctx_chars` around it."""
    if max(len(old_line), len(new_line)) <= 140:
        return old_line, new_line
    lo, ln = len(old_line), len(new_line)
    m = min(lo, ln)
    p = 0
    while p < m and old_line[p] == new_line[p]:
        p += 1
    s = 0
    rem = m - p
    while s < rem and old_line[lo - 1 - s] == new_line[ln - 1 - s]:
        s += 1
    o_start = max(0, p - ctx_chars) if p > ctx_chars + 10 else 0
    o_end = lo - max(0, s - ctx_chars) if s > ctx_chars + 10 else lo
    n_end = ln - max(0, s - ctx_chars) if s > ctx_chars + 10 else ln
    pre = "…" if o_start > 0 else ""
    suf = "…" if o_end < lo else ""
    return pre + old_line[o_start:o_end] + suf, pre + new_line[o_start:n_end] + suf


def compact_doc_diff(text, ctx_chars=35):
    """Trim long unchanged prose runs in an oversized markdown/doc diff while preserving every edit and exact `@@` line numbers."""
    lines = text.splitlines(keepends=True)
    out, i, n = [], 0, len(lines)
    in_hunk = False
    while i < n:
        line = lines[i]
        if line.startswith("diff --git "):
            in_hunk = False
            out.append(line)
            i += 1
        elif line.startswith("@@ "):
            in_hunk = True
            out.append(line)
            i += 1
        elif not in_hunk:
            out.append(line)
            i += 1
        elif line.startswith(" "):
            body = line[1:].rstrip("\r\n")
            eol = line[len(line.rstrip("\r\n")):]
            if len(body) > 40:
                out.append(" " + body[:32] + "…" + eol)
            else:
                out.append(line)
            i += 1
        elif line.startswith("-"):
            j = i
            while j < n and lines[j].startswith("-"):
                j += 1
            k = j
            while k < n and lines[k].startswith("+"):
                k += 1
            rem_count, add_count = j - i, k - j
            if rem_count == add_count and rem_count > 0:
                new_rem, new_add = [], []
                for r_line, a_line in zip(lines[i:j], lines[j:k]):
                    r_eol = r_line[len(r_line.rstrip("\r\n")):]
                    a_eol = a_line[len(a_line.rstrip("\r\n")):]
                    rc, ac = _compact_pair(r_line[1:].rstrip("\r\n"), a_line[1:].rstrip("\r\n"), ctx_chars)
                    new_rem.append("-" + rc + r_eol)
                    new_add.append("+" + ac + a_eol)
                out.extend(new_rem)
                out.extend(new_add)
                i = k
            else:
                out.extend(lines[i:k])
                i = k
        else:
            out.append(line)
            i += 1
    return "".join(out)


def plan(diff, limit, max_parts, split_big=False):
    """Split the diff into parts of at most `limit` characters. Generated and binary files are skipped, one file bigger than the limit is cut
    (and listed as partial) or, with `split_big`, divided between hunks over several parts, and files that do not fit in `max_parts` parts are
    listed as uncovered. The plan is incomplete when any file was skipped, cut, left uncovered or came without a readable patch (`nopatch`: the
    file-list fallback marker or a 'Binary files differ' line), because nobody inspected those changes. A deleted file without a readable patch
    is neither skipped nor `nopatch` (`removed`): its few header lines stay in the prompt and it counts as reviewed."""
    files = split_files(diff)
    listing = [(p,) + count_lines(t) for p, t in files]
    blind = [p for p, t in files if p == UNREADABLE or ((NOPATCH in t or BINARY.search(t)) and not removed(t))]
    if len(diff) <= limit or not files:
        return {"parts": [diff], "files": listing, "skipped": [], "partial": [], "uncovered": [], "nopatch": blind, "total_chars": len(diff), "complete": not blind}
    skipped = [p for p, t in files if NOISE.search(p) and not (removed(t) and (NOPATCH in t or BINARY.search(t)))]
    nopatch = [p for p in blind if p not in skipped]
    parts, current, size = [], [], 0
    partial, uncovered = [], []
    kept = [(path, compact_doc_diff(text) if DOCS_FILE.search(path) and len(text) > 12_000 else text) for path, text in files if path not in skipped]
    if sum(len(text) for _, text in kept) > limit * max_parts:
        kept.sort(key=lambda pair: 1 if DOCS_FILE.search(pair[0]) else 0)
    entries = [(path, piece) for path, text in kept for piece in (split_hunks(text, limit - 200) if split_big and len(text) > limit else [text])]
    for path, text in entries:
        if len(text) > limit:
            text = text[:limit - 200].rpartition("\n")[0] + "\n[... this file's diff was cut here ...]\n"
            partial.append(path)
        if size + len(text) > limit and current:
            parts.append("".join(current))
            current, size = [], 0
        if len(parts) >= max_parts:
            if path not in uncovered:
                uncovered.append(path)
            continue
        current.append(text)
        size += len(text)
    if current:
        parts.append("".join(current))
    return {"parts": parts or [""], "files": listing, "skipped": skipped, "partial": partial, "uncovered": uncovered, "nopatch": nopatch,
            "total_chars": len(diff), "complete": not skipped and not partial and not uncovered and not nopatch}


def listed(paths):
    shown = ", ".join(f"`{p}`" for p in paths[:MAX_LISTED])
    return shown + (f" and {len(paths) - MAX_LISTED} more" if len(paths) > MAX_LISTED else "")


def coverage_note(cov, shown=None):
    """Facts for the reviewer prompt and the posted review. Empty when the whole diff was shown.

    `shown` is the index of the only part a prompt includes (commands see one part); None means every part is reviewed."""
    lines = []
    hidden = ([p for i, part in enumerate(cov["parts"]) if i != shown for p, _ in split_files(part)] + cov["uncovered"]) if shown is not None else []
    if len(cov["parts"]) > 1 and shown is None:
        lines.append(f"The diff is large ({cov['total_chars']:,} characters), so it was reviewed in {len(cov['parts'])} parts and the results were merged.")
    elif hidden:
        lines.append(f"The diff is large ({cov['total_chars']:,} characters), so only part of it is shown here. These changed files are not in the diff below: "
                     f"{listed(hidden)}. If the checkout is available, open the ones that matter there, and say which files you could not look at.")
    if cov["skipped"]:
        lines.append(f"Generated or binary files skipped, so not reviewed: {listed(cov['skipped'])}.")
    if cov["partial"]:
        lines.append(f"Only the start of each of these diffs was reviewed: {listed(cov['partial'])}.")
    if cov["nopatch"]:
        lines.append(f"GitHub gave no diff for these files (too large or binary): {listed(cov['nopatch'])}. They were only reviewed if the reviewer opened them in the checkout.")
    if cov["uncovered"] and shown is None:
        lines.append(f"Not reviewed (the pull request is too large): {listed(cov['uncovered'])}. Split the pull request or ask about these files.")
    return "\n".join(lines)


def only_binary_assets(cov):
    """True when the only unreviewed files in an otherwise complete plan are non-text binary media assets (images, audio, models, fonts)."""
    return (not cov["partial"] and not cov["uncovered"]
            and all(BINARY_ASSET.search(p) for p in cov["skipped"] + cov["nopatch"]))


def only_ignorable(cov):
    """True when the only unreviewed files in an otherwise complete plan are binary media assets, lockfiles, or machine-generated code bindings."""
    return (not cov["partial"] and not cov["uncovered"]
            and all(BINARY_ASSET.search(p) or GENERATED_CODE.search(p) or LOCK_FILE.search(p) for p in cov["skipped"])
            and all(BINARY_ASSET.search(p) or LOCK_FILE.search(p) for p in cov["nopatch"]))


def summary(cov):
    """What is stored with the review and shown in the dashboard."""
    return {"parts": len(cov["parts"]), "files": len(cov["files"]), "total_chars": cov["total_chars"], "complete": cov["complete"], "note": coverage_note(cov),
            "skipped": cov["skipped"][:MAX_LISTED], "partial": cov["partial"][:MAX_LISTED], "uncovered": cov["uncovered"][:MAX_LISTED], "nopatch": cov["nopatch"][:MAX_LISTED],
            "uncovered_count": len(cov["uncovered"])}
