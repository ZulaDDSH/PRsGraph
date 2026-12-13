"""Code suggestions: the red/green "suggested change" blocks GitHub shows on review comments. Pure functions, no server state.

The reviewer ends its Markdown with one fenced block tagged `pr-review-suggestions` holding a JSON list of
{"finding": n, "path": "...", "start_line": a, "end_line": b, "replacement": "...", "note": "..."}, where the lines are in the PR head
version of the file. `extract` takes that block out of the text, `anchor` checks every item against the diff (GitHub only accepts review
comments on lines that are part of the diff), `review_comment` builds an inline review comment with a ```suggestion block, and
`fallback_markdown` renders the items that cannot be anchored as ```diff blocks for the summary comment.
"""
import json
import re
import unicodedata

from comment_format import unsafe_path

TAG = "pr-review-suggestions"
MAX_ITEMS = 20
MAX_SPAN = 60
MAX_REPLACEMENT = 6000
MAX_NOTE = 400
BLOCK_RE = re.compile(r"(?ms)^[ \t]*```+[ \t]*" + re.escape(TAG) + r"[ \t]*\n(.*?)^[ \t]*```+[ \t]*$\n?")
HUNK_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")
BOM = "\ufeff"
JOINERS = "\u200c\u200d"
UNSEEN_RE = re.compile("[\u034f\u115f\u1160\u17b4\u17b5\u180b-\u180f\u2065\u3164\ufe00-\ufe0f\uffa0\ufff0-\ufff8\U00016fe4\U000e0000-\U000e0fff]")

INSTRUCTIONS = (
    " When a finding has a small, concrete code fix, add it as a code suggestion: after the review, output exactly one fenced code block "
    "whose info string is " + TAG + " and whose content is a JSON list. Each item is {\"finding\": <finding number>, \"path\": <file path as in the diff>, "
    "\"start_line\": <first line>, \"end_line\": <last line>, \"replacement\": <the exact new code for those lines>, \"note\": <one sentence>}. "
    "Lines are numbered in the PR head version of the file, so read the file to get exact numbers; the replacement replaces lines start_line to end_line "
    "completely, keeps the file's indentation, and is an empty string to delete them. Only suggest changes to lines the pull request added or changed, "
    "at most " + str(MAX_SPAN) + " lines each and " + str(MAX_ITEMS) + " in total. Leave the block out when there is no such fix. Never put the suggestion "
    "JSON anywhere else in the review."
)
VERIFY_INSTRUCTIONS = (
    " If the draft ends with a fenced " + TAG + " block, output it again at the end of the rewritten review, unchanged except that items for "
    "WRONG findings are removed, items whose lines or replacement the code shows to be wrong are removed, and finding numbers follow the rewritten review."
)


def plural(n, word):
    return f"{n} {word}{'' if n == 1 else 's'}"


def read(text):
    """(text without suggestion blocks, valid items, notes). Malformed blocks and items and items beyond MAX_ITEMS are dropped, and each kind of
    loss is described in `notes` so the review can say that some suggestions are missing."""
    items, blocks, invalid, over = [], 0, 0, 0
    for match in BLOCK_RE.finditer(text or ""):
        try:
            raw = json.loads(match.group(1))
        except ValueError:
            blocks += 1
            continue
        if not isinstance(raw, list):
            blocks += 1
            continue
        for item in raw:
            clean = validate(item)
            if not clean:
                invalid += 1
            elif len(items) < MAX_ITEMS:
                items.append(clean)
            else:
                over += 1
    notes = ([f"Not used: {plural(blocks, 'code suggestion block')} that could not be read."] if blocks else []) + (
        [f"Not used: {plural(invalid, 'code suggestion')} with a path, line range or replacement that cannot be used."] if invalid else []) + (
        [f"Not used: {plural(over, 'code suggestion')} beyond the limit of {MAX_ITEMS}."] if over else [])
    return BLOCK_RE.sub("", text or "").rstrip(), items, notes


def extract(text):
    """(text without suggestion blocks, valid items). Malformed blocks and items are dropped (`read` also says what was lost)."""
    clean, items, _ = read(text)
    return clean, items


def invisible(c):
    return unicodedata.category(c) in ("Cc", "Cf", "Cs", "Zl", "Zp") or bool(UNSEEN_RE.match(c))


def hidden(text):
    """True when `text` holds a character a reader cannot see, apart from joiners and the emoji selector inside non-ASCII text."""
    for i, c in enumerate(text):
        if c in "\t\n" or not invisible(c):
            continue
        before, after = text[i - 1:i], text[i + 1:i + 2]
        if c in JOINERS and all(n > "\x7f" and n not in JOINERS for n in (before, after)):
            continue
        if c in "\ufe0e\ufe0f" and (before > "\x7f" and not invisible(before) or after == "\u20e3"):
            continue
        return True
    return False


def validate(item):
    if not isinstance(item, dict):
        return None
    path, start, end, replacement = item.get("path"), item.get("start_line"), item.get("end_line", item.get("start_line")), item.get("replacement")
    if not isinstance(path, str) or not path or path.startswith("/") or ".." in path.split("/") or len(path) > 400 or unsafe_path(path):
        return None
    if not all(isinstance(v, int) and not isinstance(v, bool) for v in (start, end)) or start < 1 or end < start or end - start >= MAX_SPAN:
        return None
    if not isinstance(replacement, str) or len(replacement) > MAX_REPLACEMENT or "```" in replacement:
        return None
    replacement = replacement.replace("\r\n", "\n")
    if hidden(replacement.removeprefix(BOM) if start == 1 else replacement):
        return None
    note = item.get("note") if isinstance(item.get("note"), str) else ""
    finding = item.get("finding") if isinstance(item.get("finding"), int) and not isinstance(item.get("finding"), bool) else None
    if replacement.endswith("\n") and replacement.strip("\n"):
        replacement = replacement[:-1]
    return {"path": path, "start_line": start, "end_line": end, "replacement": replacement, "note": " ".join(note.split())[:MAX_NOTE],
            "finding": finding}


def right_lines(diff):
    """{path: {line number in the head version: (hunk index, text)}} for every context or added line in the diff."""
    out, path, line, hunk = {}, None, None, 0
    for raw in (diff or "").splitlines():
        if raw.startswith("diff --git "):
            path, line = None, None
            continue
        if line is None and raw.startswith("+++ "):
            target = raw[4:].strip()
            path = target[2:] if target.startswith("b/") else None
            continue
        head = HUNK_RE.match(raw)
        if head:
            line, hunk = int(head.group(1)), hunk + 1
            continue
        if path is None or line is None:
            continue
        if raw.startswith("+") or raw.startswith(" ") or raw == "":
            out.setdefault(path, {})[line] = (hunk, raw[1:])
            line += 1
        elif raw.startswith("\\"):
            continue
    return out


def anchor(items, diff):
    """Each item with "anchored" (all its lines are in one hunk of the diff, so GitHub accepts an inline comment) and "original" (the current
    text of those lines when the diff shows all of them, else None)."""
    lines = right_lines(diff)
    out = []
    for item in items:
        known = lines.get(item["path"], {})
        span = [known.get(n) for n in range(item["start_line"], item["end_line"] + 1)]
        whole = all(span)
        original = "\n".join(t for _, t in span) if whole else None
        replacement = item["replacement"] if (original or "").startswith(BOM) else item["replacement"].removeprefix(BOM)
        out.append(dict(item, replacement=replacement, anchored=whole and len({h for h, _ in span}) == 1, original=original))
    return out


FIXED_OPEN, FIXED_DONE = "- [ ] Fixed (the review bot ticks this once it has checked the fix in the code)", "- [x] Fixed (checked by the review bot)"


def replacement_lines(text):
    return text.split("\n") if text.strip("\n") else [""] * len(text)


def review_comment(item, sanitize):
    """Payload for one comment of a pull request review: the note and a ```suggestion block on the head side of the diff."""
    note = sanitize(item.get("note") or "Suggested change.")
    body = f"{note}\n\n```suggestion\n" + "".join(line + "\n" for line in replacement_lines(item["replacement"])) + "```\n\n" + FIXED_OPEN
    comment = {"path": item["path"], "line": item["end_line"], "side": "RIGHT", "body": body}
    if item["start_line"] != item["end_line"]:
        comment.update(start_line=item["start_line"], start_side="RIGHT")
    return comment


def fence(*texts):
    longest = max([len(run) for t in texts for run in re.findall(r"`+", t or "")] + [2])
    return "`" * (longest + 1)


def fallback_markdown(items, sanitize):
    """A 'Suggested changes' section with one ```diff block per item, for items that are not posted inline."""
    if not items:
        return ""
    parts = ["### Suggested changes"]
    for item in items:
        where = f"`{item['path']}` line {item['start_line']}" + (f"-{item['end_line']}" if item["end_line"] != item["start_line"] else "")
        note = sanitize(item.get("note") or "")
        old = item.get("original")
        removed = [] if old is None else ["-" + l for l in old.split("\n")]
        added = ["+" + l for l in replacement_lines(item["replacement"])]
        body = "\n".join(removed + added) or "(delete these lines)"
        mark = fence(body)
        parts.append(f"{where}" + (f": {note}" if note else "") + f"\n{mark}diff\n{body}\n{mark}")
    return "\n\n".join(parts)
