"""A pre-read of a pull request by a larger local model (a 14B model on the local model PC), so the reviewer starts from a summary of every file
and a list of where to look first. Optional like the rest of the local model: any failure or timeout gives "" and the review runs as before.
"""
import os
import re
import time

import diffplan
import local_model
import zen

MAX_BATCH_CHARS = 14000
MAX_FILE_CHARS = 6000
MIN_CALL = 10
SYSTEM = ("You pre-read a pull request for a code reviewer. For every file in the diff write exactly one line: "
          "`path | risk | what changed | what to check` where risk is 0 (docs, formatting, generated), 1 (low), 2 (medium: logic, state, error handling) "
          "or 3 (high: security, data loss, concurrency, public interfaces). \"what changed\" names the classes or functions touched. \"what to check\" must name one concrete thing to verify, " 
          "for example a function, a boundary value, a caller or a test gap; never write generic advice such as \"check error handling\". Keep each line under 200 characters. Write nothing else.")
LINE = re.compile(r"^\s*`?([^|`\n]+?)`?\s*\|\s*([0-3])\s*\|\s*([^|\n]*?)\s*\|\s*(.*)$")


def model():
    return os.environ.get("LOCAL_TRIAGE_MODEL", "review-triage").strip() or "review-triage"


def file_blocks(diff, cut=None):
    """[(path, its diff text)] in diff order, each cut to MAX_FILE_CHARS. The paths of the files that were cut are added to `cut` (a list)."""
    out = []
    for path, block in diffplan.split_files(diff):
        if cut is not None and len(block) > MAX_FILE_CHARS:
            cut.append(path)
        out.append((path, block[:MAX_FILE_CHARS]))
    return out


def batches(blocks):
    group, size = [], 0
    for path, text in blocks:
        if group and size + len(text) > MAX_BATCH_CHARS:
            yield group
            group, size = [], 0
        group.append((path, text))
        size += len(text)
    if group:
        yield group


def parse(answer, known):
    """{path: (risk, what changed, what to check)} from the model's lines, keeping only paths that are in the diff."""
    out = {}
    for line in str(answer).splitlines():
        m = LINE.match(line)
        if m and m.group(1).strip() in known:
            out[m.group(1).strip()] = (int(m.group(2)), m.group(3).strip(), m.group(4).strip())
    return out


def run(diff, budget=150):
    """The <pre_read> prompt section, or "" when neither OpenCode Zen nor the local model answered in time."""
    zen_name = zen.triage_model() if zen.api_key() else ""
    _, local_name = local_model.endpoint()
    cut = []
    blocks = file_blocks(diff, cut)
    if (not zen_name and not local_name) or not blocks:
        return ""
    started, rows, groups, read = time.time(), {}, list(batches(blocks)), 0
    left = lambda: int(budget - (time.time() - started))
    for group in groups:
        if left() < MIN_CALL:
            break
        read += 1
        prompt = "\n\n".join(f"### {path}\n{text}" for path, text in group)
        content = ""
        if zen_name:
            content = zen.complete(SYSTEM, prompt, model=zen_name, max_tokens=900, temperature=0.1, timeout=left())
            fb = zen.fallback_model() if not content else ""
            if fb and left() >= MIN_CALL:
                content = zen.go_complete(SYSTEM, prompt, model=fb, max_tokens=900, timeout=left())
        if not content and local_name and left() >= MIN_CALL:
            out = local_model.call("/chat/completions", {"model": model(), "temperature": 0.1, "max_tokens": 900, "messages": [
                {"role": "system", "content": SYSTEM}, {"role": "user", "content": prompt}]}, timeout=left())
            content = ((out.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
        rows.update(parse(content, {p for p, _ in group}))
    if not rows:
        return ""
    ranked = sorted(rows.items(), key=lambda kv: -kv[1][0])
    look = [f"- {p}: {check or what}" for p, (risk, what, check) in ranked if risk >= 2][:12]
    lines = [f"- {p} (risk {risk}): {what}" for p, (risk, what, _) in ranked][:80]
    gaps = []
    if read < len(groups):
        gaps.append(f"{len(groups) - read} of {len(groups)} batches of files were not read before the time ran out")
    if cut:
        gaps.append(f"{len(cut)} file diffs were cut to their first {MAX_FILE_CHARS:,} characters, so later hunks were not read")
    if len(rows) < len(blocks):
        gaps.append(f"{len(blocks) - len(rows)} of {len(blocks)} files have no line below")
    if len(rows) > 80:
        gaps.append(f"{len(rows) - 80} more files are not listed below")
    scope = ("A local model pre-read only part of this diff (" + "; ".join(gaps) + "). Files it did not cover were not pre-read." if gaps
             else "A local model read the whole diff first.")
    return (f"<pre_read>\n{scope} It can be wrong; check what it says against the diff.\n"
            + ("Look first at:\n" + "\n".join(look) + "\n\n" if look else "") + ("Files read:" if gaps else "Every file:") + "\n" + "\n".join(lines) + "\n</pre_read>\n")
