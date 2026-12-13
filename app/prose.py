"""The posted text of a strict-checked OpenCode review, rebuilt from what the second check confirmed. Pure functions, no server state.

A reviewer writes a verdict line and numbered entries, and lists the same findings in the pr-review-findings block. `entries` reads the numbered
entries (numbers 1, 2, 3 in order; an entry runs to the next entry, a heading, a rule or the end), `assign` ties each entry to the finding it is
about (the finding's file and title words), and `rebuild` writes the body: a verdict line from the confirmed findings only, the entries that
belong to a confirmed finding (renumbered, the reviewer's own [verified] tags replaced by [confirmed]), and a generated line for a confirmed
finding with no readable entry. Every entry that belongs to a wrong or held finding, or to none, and every other prose is left out.
"""
import re

import findings

ENTRY_RE = re.compile(r"^ {0,3}(?:#{1,6}[ \t]*)?(?:\*\*|__)?(?:Finding[ \t]*|F)?#?(\d{1,3})(?:[.):]|[ \t]+[-–—])(?:\*\*|__)?[ \t]+\S")
STOP_RE = re.compile(r"^ {0,3}(?:#{1,6}[ \t]|[-*_]{3,}[ \t]*$)")
TAG_RE = re.compile(r"\[(?:verified|inferred|unverified)\]", re.I)
HELD_LINE = "**Review held**: the second check did not answer, so no finding was confirmed."
HELD_RETRY = "No finding of this review is shown or tracked as open. Run the review again on this commit to retry the second check."
MIN_OVERLAP = 0.5
MARGIN = 0.25
NEAR = 8
VERDICT_RE = re.compile(r"^(?:ship|fix first|review|fine|looks good(?:, nothing to fix)?|no (?:(?:new|actionable|confirmed) )?(?:issues|findings|problems)(?: found)?)[.!]?$", re.I)
VERDICT_START_RE = re.compile(r"(?:ship|fix first)[.!:,]", re.I)


def entries(text):
    lines, starts = (text or "").splitlines(), []
    fenced = False
    for i, line in enumerate(lines):
        if line.lstrip().startswith("```"):
            fenced = not fenced
            continue
        if fenced:
            continue
        match = ENTRY_RE.match(line)
        if match:
            starts.append((i, match.start(1), match.end(1)))
    out = []
    for k, (i, a, b) in enumerate(starts):
        end, fenced = len(lines), False
        for j in range(i + 1, len(lines)):
            if lines[j].lstrip().startswith("```"):
                fenced = not fenced
            if not fenced and (STOP_RE.match(lines[j]) or (k + 1 < len(starts) and j == starts[k + 1][0])):
                end = j
                break
        out.append({"n": k + 1, "lines": lines[i:end], "span": (a, b), "start": i, "end": end})
    return out


def score(entry, item):
    """How well a numbered entry matches a finding: 0 when too few of the finding's title words are in it, else 1 plus a bonus for the file, line, and matching number."""
    body = "\n".join(entry["lines"]).lower()
    title = findings.words(item["title"])
    seen = len(title & findings.words(body)) / len(title) if title else 0
    path = item["path"].lower()
    path_hit = path in body or path.rsplit("/", 1)[-1] in body
    line = item.get("line")
    line_hit = bool(line and re.search(rf"(?<!\d){line}(?!\d)", body))
    num_hit = item.get("n") == entry.get("n")
    if seen < MIN_OVERLAP and not (num_hit and (path_hit or seen >= 0.25)) and not (path_hit and line_hit and line > 1):
        return 0
    bonus = 0.5 if path in body else 0.3 if path_hit else 0
    return seen + bonus + (0.2 if line_hit else 0) + (0.4 if num_hit else 0)


def assign(parts, owners, items):
    """{item index: (part, entry index)}: one entry per finding, the best match first. `owners[i]` is the part whose text finding i came from."""
    pairs = [(score(e, items[i]), i, owners[i], k) for i in range(len(items)) for k, e in enumerate(parts[owners[i]])]
    out, used = {}, set()
    for got, i, p, k in sorted(pairs, key=lambda t: -t[0]):
        if got and i not in out and (p, k) not in used:
            out[i] = (p, k)
            used.add((p, k))
    return out


def evidence(texts, owners, items):
    """The reviewer's own entry text for each finding ("" when no entry is readable), trimmed: what the check shows next to the code."""
    parts = [entries(t) for t in texts]
    found = assign(parts, owners, items)
    return ["\n".join(parts[found[i][0]][found[i][1]]["lines"]).strip() if i in found else "" for i in range(len(items))]


def outside(text):
    covered = {n for entry in entries(text) for n in range(entry["start"], entry["end"])}
    lines = [line.strip() for i, line in enumerate((text or "").splitlines()) if i not in covered and line.strip()]
    return [line for line in lines if not re.fullmatch(r"#{1,6}\s*(?:review|findings|summary)\s*", line, re.I)]


def plain(line):
    return re.sub(r"^verdict\s*:\s*", "", re.sub(r"[*_`]", "", line).strip(), flags=re.I)


def has_prose(text):
    lines = outside(text)
    return bool(lines) and not (len(lines) == 1 and VERDICT_RE.fullmatch(plain(lines[0])))


def restates(entry, finding):
    body, fid = "\n".join(entry["lines"]).lower(), str(finding.get("id") or "").lower()
    if finding["path"].rsplit("/", 1)[-1].lower() not in body:
        return False
    return bool(score(entry, finding)) or bool(fid) and re.search(rf"(?<![a-z0-9]){re.escape(fid)}(?![a-z0-9])", body) is not None


def drop_restated(text, items, earlier):
    found = entries(text)
    used = {k for _, k in assign([found], [0] * len(items), items).values()}
    gone = {n for k, e in enumerate(found) if k not in used and any(restates(e, f) for f in earlier) for n in range(e["start"], e["end"])}
    return "\n".join(line for i, line in enumerate((text or "").splitlines()) if i not in gone) if gone else text


def unlisted(text, items, earlier=()):
    stripped = drop_restated(text, items, earlier)
    restated = stripped != text
    text = stripped
    parts = [entries(text)]
    missing = max(len(parts[0]), len(items)) - len(assign(parts, [0] * len(items), items))
    lines = outside(text)
    first = plain(lines[0]) if lines else ""
    if parts[0] or items:
        ok = any(VERDICT_RE.fullmatch(plain(line)) or VERDICT_START_RE.match(plain(line)) for line in lines)
    else:
        ok = bool(VERDICT_RE.fullmatch(first) or VERDICT_START_RE.match(first))
    if not ok:
        missing += 1
    has_open_earlier = any(f.get("status") in ("open", "partial") for f in earlier)
    if not items and not restated and not has_open_earlier and len(lines) == 1 and re.fullmatch(r"fix first[.!]?", first, re.I):
        missing += 1
    return missing


def verdict_line(confirmed, checked=True):
    word = "confirmed " if checked else ""
    if not confirmed:
        return f"**No {word}issues.**"
    if any(i["severity"] in ("high", "medium") for i in confirmed):
        return f"**Fix first**: {len(confirmed)} {word}finding{'' if len(confirmed) == 1 else 's'}."
    return f"**Ship**, with {len(confirmed)} {word}minor note{'' if len(confirmed) == 1 else 's'}."


def kept(entry, number, checked=True):
    first = entry["lines"][0]
    a, b = entry["span"]
    lines = [first[:a] + str(number) + first[b:]] + entry["lines"][1:]
    text = "\n".join(lines)
    return (TAG_RE.sub("[confirmed]", text) if checked else text).rstrip()


def rebuild(texts, owners, items, confirmed, sanitize=lambda t: t, failed=False, checked=True):
    """The posted review: `texts` are the parts' review texts (findings and suggestion blocks already taken out), `items` every finding the
    reviewer listed, `owners[i]` its part, `confirmed[i]` True when the finding stays (the second check confirmed it; with `checked` False it
    only did not drop it, so nothing is called confirmed). `failed`: the check gave no answer at all."""
    if failed:
        return HELD_LINE + "\n\n" + HELD_RETRY
    parts = [entries(t) for t in texts]
    found = assign(parts, owners, items)
    sure = [i for i in range(len(items)) if confirmed[i]]
    blocks, number = [], 0
    for i in sure:
        number += 1
        if i in found and not rival(parts[found[i][0]][found[i][1]], owners, items, confirmed, i):
            blocks.append(kept(parts[found[i][0]][found[i][1]], number, checked))
        else:
            item = items[i]
            where = item["path"] + (f":{item['line']}" if item.get("line") else "")
            blocks.append(f"{number}. **{sanitize(item['title'])}** (`{where}`, {item['severity']}, {item.get('kind') or 'other'})."
                          + (" Confirmed by the second check." if checked else ""))
    return "\n\n".join([verdict_line([items[i] for i in sure], checked)] + blocks)


def rival(entry, owners, items, confirmed, i):
    """True when an unconfirmed finding of the same part matches `entry` nearly as well as confirmed finding `i` does."""
    mine = score(entry, items[i])
    return any(not confirmed[j] and owners[j] == owners[i] and score(entry, items[j]) >= mine - MARGIN for j in range(len(items)) if j != i)


def keep_suggestions(suggestions, confirmed_items):
    """The code suggestions that sit on a confirmed finding: the same file and within NEAR lines of its line (any line when it has none)."""
    return [s for s in suggestions if any(i["path"] == s["path"] and (not i.get("line") or s["start_line"] - NEAR <= i["line"] <= s["end_line"] + NEAR)
                                           for i in confirmed_items)]
