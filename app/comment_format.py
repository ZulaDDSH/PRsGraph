"""Formatting of the comment posted to GitHub: neutral reviewer labels, hidden slot markers, sanitizing."""
import bisect
import collections
import re

import errorlog

REVIEWER = {"sonnet": "A", "opus": "B", "haiku": "C", "ember_1_1": "M1", "coderabbit": "CR"}
UNSAFE_PATH = re.compile(r"[`<>\x00-\x1f\x7f]")


def unsafe_path(path):
    """True for a path a reviewer cannot cite: a character that would break out of a Markdown code span or a tag, or a control character.
    Spaces are fine: git paths hold them."""
    return bool(UNSAFE_PATH.search(path))


def slot_marker(model):
    return f"<!-- pr-review:{REVIEWER.get(model, '?')} -->"


MAX_COMMENT = 60000
MAX_INPUT = 70000
SCAN_MAX = 200000
TRUNCATED_NOTE = "\n\n_(review truncated)_"
OMITTED_NOTE = "\n\n_(suggested changes left out: the comment is too long)_"


FENCE = re.compile(r"^( *)(`{3,}|~{3,})(.*)$")
RUN = re.compile(r"(?<!\\)(\\*)(`+)")
TABLE = re.compile(r"(?m)^(?=[ \t>|:]*-)[ \t>|:-]*$")
SLOT = re.compile("\ue000(\\d+)\ue001")
MARKER = re.compile(r"<!--(?=\s*pr-review)", re.I)
URL_RUN = re.compile(r"(?:://|www\.)[^ \t]*", re.I)


def fence_end(lines, start, spare):
    """(index after the block, closer to add or None) for a fence at `start` that GitHub is sure to show as code; None otherwise.
    `spare` ([lines left]) is charged for every scan that finds no block."""
    found = FENCE.match(lines[start])
    if spare[0] <= 0 or len(lines) == 1 or not found or (found[2][0] == "`" and "`" in found[3]):
        return None
    indent, marker = len(found[1]), found[2]
    if indent >= 4 and start and lines[start - 1].strip(" \t"):
        return None
    closer = re.compile(r"[ \t]*" + marker[0] + "{" + str(len(marker)) + r",}[ \t]*")
    for end in range(start + 1, len(lines)):
        line = lines[end]
        spaces = len(line) - len(line.lstrip(" "))
        if closer.fullmatch(line):
            if indent <= spaces <= max(indent, 3) and line[spaces] == marker[0]:
                return end + 1, None
            break
        if line.strip(" \t") and spaces < indent:
            break
    else:
        return len(lines), found[1] + marker
    spare[0] -= end - start
    return None


def keep_spans(line, keep, table):
    """`line` with each inline code span that starts and ends on it swapped for a placeholder."""
    runs = list(RUN.finditer(line))
    lengths = {}
    for i, run in enumerate(runs):
        lengths.setdefault(len(run[2]), []).append(i)
    glued = {at for url in URL_RUN.finditer(line) for at in range(*url.span())}
    out, done, i = [], 0, 0
    while i < len(runs):
        escaped = len(runs[i][1]) % 2
        start, length = runs[i].start(2) + escaped, len(runs[i][2]) - escaped
        later = lengths.get(length, [])
        at = bisect.bisect_right(later, i)
        end = runs[later[at]].end() if at < len(later) else None
        if end is None or start in glued or (table and "|" in line[start:end]):
            i += 1
            continue
        out += [line[done:start], keep(line[start:end])]
        done, i = end, later[at] + 1
    return "".join(out) + line[done:]


def keep_code(text, stash):
    """`text` with each fenced block and inline code span swapped for a placeholder whose original goes in `stash`. A fence left open is closed."""
    def keep(code):
        stash.append(code)
        return f"\ue000{len(stash) - 1}\ue001"
    lines, table, out, i, spare = text.split("\n"), bool(TABLE.search(text)), [], 0, [SCAN_MAX]
    while i < len(lines):
        block = fence_end(lines, i, spare)
        if block:
            end, closer = block
            out.append(keep("\n".join(lines[i:end] + ([closer] if closer else []))))
            i = end
        else:
            out.append(keep_spans(lines[i], keep, table))
            i += 1
    return "\n".join(out)


def neutralize(text):
    """Prose (code already taken out) with images, HTML, off-site links, references, mentions and stray code markers made inert."""
    text = re.sub(r"!\[[^\]]*(\]\([^)]*\))?", lambda m: "" if m[1] else m[0], text)
    text = re.sub(r"</?[A-Za-z!][^>]*>", "", text)
    text = re.sub(r"\[([^\]]*)(\]\((?!https://github\.com/)[^)]*\))?", lambda m: m[1] if m[2] else m[0], text, flags=re.I)
    text = re.sub(r"(?:(?:https?|ftp)://(?!github\.com/)|(?<![A-Za-z0-9])www\.)\S+", "[link removed]", text, flags=re.I)
    text = re.sub(r"(?<!!)!+\[", "[", text)
    text = re.sub(r"\](?=\()(?!\(https://github\.com/[^\s()\ue000]*\))", "]\u200b", text, flags=re.I)
    text = text.replace("]:", "]\u200b:")
    text = re.sub(r"&(?!(?:amp|lt|gt|quot|apos|nbsp);)(?=#?\w+;)", "&amp;", text)
    text = re.sub(r"(?<!\w)((?:(?<![.-])[\w.-]+/[\w.-]+)?)#(?=\d)", lambda m: m.group(1) + "#\u200b", text)
    text = re.sub(r"@(?=\w)", "@\u200b", text)
    text = re.sub(r"<(?=\S)", "&lt;", text)
    text = re.sub(r"(?<!\\)(\\*)`", lambda m: m[1] + ("`" if len(m[1]) % 2 else "\\`"), text)
    text = re.sub(r"(?<![\\~])~{3,}", lambda m: "\\" + m[0], text)
    return re.sub(r"(?<!\\)((?:\\\\)*\\)(?=\ue000)", lambda m: m[1] + "\u200b", text)


RE_SEEN = collections.deque(maxlen=64)
RE_TOKEN = re.compile(r"\b0x14[0-9a-f]{5,8}\b|\b(?:FUN|DAT)_[0-9a-f]{8,16}\b", re.I)  # TODO-verify: pattern only
RE_RUN = 8
RE_NOTICE = "_(line removed: it quoted private reference material)_"


def re_parts(text):
    words = re.findall(r"\w+", text.lower())
    return {t.lower() for t in RE_TOKEN.findall(text)}, {" ".join(words[i:i + RE_RUN]) for i in range(len(words) - RE_RUN + 1)}


def remember_re(private, public=""):
    """Notes the addresses and word runs of `private` (RE text put in a review prompt) that `public` (the diff) does not show, for redact_re."""
    tokens, runs = (a - b for a, b in zip(re_parts(private), re_parts(public)))
    if tokens or runs:
        RE_SEEN.append((tokens, runs))


def redact_re(text):
    """`text` without the lines that quote what remember_re noted; a warning is logged when one is cut."""
    if not RE_SEEN:
        return text
    out, cut = [], 0
    for line in text.split("\n"):
        tokens, runs = re_parts(line)
        if any(tokens & t or runs & r for t, r in list(RE_SEEN)):
            out.append(RE_NOTICE)
            cut += 1
        else:
            out.append(line)
    if cut:
        errorlog.warn("automation", f"{cut} line(s) quoting private RE material were removed from a comment before it was posted")
    return "\n".join(out)


def sanitize_comment(text):
    """Makes images, HTML, off-site links and mentions in `text` inert, except inside Markdown code, which GitHub shows as written. Lines that
    quote RE material put in a review prompt are replaced first (redact_re)."""
    text = redact_re(text)
    if len(text) > MAX_INPUT:
        text = text[:MAX_INPUT] + TRUNCATED_NOTE
    passes = 0
    while (done := sanitize_pass(text, passes < 8)) != text:
        text, passes = done, passes + 1
    return done


def sanitize_pass(text, code=True):
    text = re.sub(r"\r\n?", "\n", re.sub("[\ue000\ue001]", "", text))
    text = re.sub("[\x0b\x0c\x1c-\x1e\x85\u2028\u2029]", " ", text)
    stash = []
    text = neutralize(keep_code(text, stash) if code else text)
    return MARKER.sub("<!\u200b--", SLOT.sub(lambda m: stash[int(m[1])], text))


def heading(sha, model, context=None):
    """The marker and heading. `context` ({"followup", "since", "url"}, built by review_comments) names the earlier review this one follows."""
    label = REVIEWER.get(model, '?')
    if not context:
        return f"{slot_marker(model)}\n### Automated review (reviewer {label})\n_Commit `{sha[:7]}`_\n\n"
    prev = f"[previous review]({context['url']})" if context.get("url") else "previous review"
    if context.get("replaced"):
        kept = f" The {prev} is kept." if context.get("url") else ""
        what = f"changes since `{context['since']}`" if context.get("followup") else f"the earlier review was of `{context['since']}`"
        return (f"{slot_marker(model)}\n### {'Follow-up' if context.get('followup') else 'Automated'} review (reviewer {label})\n"
                f"_Commit `{sha[:7]}`: {what}. This comment is edited in place and replaces the earlier review.{kept}_\n\n")
    if context.get("followup"):
        return (f"{slot_marker(model)}\n### Follow-up review (reviewer {label})\n_Commit `{sha[:7]}`: changes since `{context['since']}`, "
                f"see the {prev}. Earlier reviews are kept as posted._\n\n")
    return f"{slot_marker(model)}\n### Automated review (reviewer {label})\n_Commit `{sha[:7]}`. The {prev} was of `{context['since']}`._\n\n"


def fit(text, room):
    """Sanitized model `text` cut to `room` characters, ending with TRUNCATED_NOTE. The cut text is sanitized again, since a cut can turn code back
    into prose."""
    if len(text) <= room:
        return text
    size = keep = max(room - len(TRUNCATED_NOTE), 0)
    step = 1
    while len(cut := sanitize_comment(text[:size])) > keep and size:
        size, step = min(size * keep // len(cut), size - min(step, size // 16 + 1)), step * 2
    return (cut + TRUNCATED_NOTE)[:room]


def fit_extra(text, room):
    """fit() for Markdown this app built, which must not be sanitized: a code block or half a code span the cut leaves open is dropped."""
    if len(text) <= room:
        return text
    cut = text[:max(room - len(TRUNCATED_NOTE), 0)]
    if cut.count("```") % 2:
        cut = cut[:cut.rfind("```")]
    line = cut.rfind("\n") + 1
    if "`" in cut[line:] and text[len(cut):len(cut) + 1] != "\n":
        cut = cut[:line]
    return (cut + TRUNCATED_NOTE)[:room]


def comment_body(sha, text, model, extra="", context=None, optional=""):
    """The posted comment. `extra` is Markdown this app built itself (the findings checklist, statuses and blocking tags) and `optional` is more of it
    (code suggestions in fenced blocks); both are appended without sanitizing, so code inside is not altered. When all of it does not fit, the review
    text is cut (with a note) to keep `extra`, and `optional` is replaced by a note."""
    head, text = heading(sha, model, context), sanitize_comment(text)
    must, nice = ("\n\n" + extra if extra else ""), ("\n\n" + optional if optional else "")
    if len(head) + len(text) + len(must) + len(nice) <= MAX_COMMENT:
        return head + text + must + nice
    tail = fit_extra(must + (OMITTED_NOTE if nice else ""), MAX_COMMENT - len(head))
    return head + fit(text, MAX_COMMENT - len(head) - len(tail)) + tail
