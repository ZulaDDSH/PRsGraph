"""The board comment: one living comment per pull request for every reviewer, rebuilt from stored data and edited in place.

Notes for this module are in docs/code-notes/pr-review.md (Board comment). pr_review sets PR to itself when it is loaded.
"""
import calendar
import collections
import datetime
import json
import re
import threading
import time
import zoneinfo

import checklist
import errorlog
import findings
import grading
import history
import review_comments
import review_threads
from comment_format import MAX_COMMENT, REVIEWER, fit_extra, sanitize_comment
from comment_format import fit as cut

PR = None
MARKER = "<!-- pr-review:board -->"
ARCHIVE_PREFIX = "<!-- pr-review:board-archive:"
ARCHIVE_LOG = "<!-- pr-review:board-archive-log -->"
ARCHIVE_RE = re.compile(r"<!-- pr-review:board-archive:([^:\s]+):([^:\s]*):(\d+) -->")
LEGACY_RE = re.compile(r"<!-- pr-review(?::([A-Z?]))? -->")
TICKED_RE = re.compile(r"<!-- board-ticked:([^>]*)-->")
RESOLVED_RE = re.compile(r"(?s)<!-- board:resolved -->(.*?)<!-- /board:resolved -->")
UNTICKED_RE = re.compile(r"^- \[ \] \*\*([A-Z?]-F" + findings.ID_DIGITS + r")\*\*", re.M)
CHECKLIST_RE = re.compile(r"(?ms)^" + re.escape(checklist.HEADING) + r"\n.*?(?=\n\n|\Z)")
NUMBERED_RE = re.compile(r"(?m)^(?:#{1,4} +)?(?:\*\*)?\d{1,3}[.)](?:\*\*)? ")
STUB = "Superseded: see the review summary comment "
STUB_OPEN = "<details><summary>Original review</summary>\n\n"
STUB_CLOSE = "\n\n</details>"
URL_PLACEHOLDER = "https://github.com/owner/repo/pull/0#issuecomment-0000000000"
LIMIT = MAX_COMMENT
FOLD_MAX = MAX_COMMENT - 1000
EXPLAIN_MAX = 1500
VERDICT_MAX = 80
SEVERITY = {"high": 0, "medium": 1, "low": 2}
LOCK = threading.RLock()
SHIP_RE = re.compile(r"(?i)^(?:verdict:?\s*)?ship\b")
FIX_RE = re.compile(r"(?i)^(?:verdict:?\s*)?fix first\b")
PART_RE = re.compile(r"^#{1,6}\s*Part \d+ of \d+\s*$")
SECOND_BY_RE = re.compile(r"(?im)^(#{1,6} +(?:Second check|Audit))[ \t]+by\b.*$")
MODELS = r"claude|sonnet|opus|haiku|gpt|qwen|glm|kimi|deepseek|minimax|llama|mistral|gemini"
REVIEW_BY_RE = re.compile(r"(?im)^(#{1,6} +Review)[ \t]+by[ \t]+(?!reviewer\b)(?=[^\n]*\b(?:" + MODELS + r")).*$")
TOKENS_RE = re.compile(r"[ \t]*\(Claude tokens: \d+\)")


def when(ts):
    if not ts:
        return "unknown"
    t = datetime.datetime.fromtimestamp(ts, zoneinfo.ZoneInfo("America/New_York"))
    return f"{t:%b} {t.day}, {t.hour % 12 or 12}:{t:%M} {'AM' if t.hour < 12 else 'PM'} ET"


def scrub(text):
    """`text` without the model names the board never shows: the "by <model>" of second check, audit and review headings, and the Claude token note."""
    return TOKENS_RE.sub("", REVIEW_BY_RE.sub(r"\1", SECOND_BY_RE.sub(r"\1", text)))


def epoch(iso):
    try:
        return calendar.timegm(time.strptime(iso, "%Y-%m-%dT%H:%M:%SZ"))
    except (TypeError, ValueError):
        return 0


def letter(model):
    return REVIEWER.get(model) or model


def order(model, f):
    return letter(model), int(f["id"][1:])


def ticked(f):
    """A finding's box is ticked only when it is resolved and the server recorded the confirmed check (fixcheck) that fixed it."""
    return f.get("status") == "resolved" and bool(f.get("fixed"))


def awaiting(f):
    return not ticked(f) and f.get("status") != "dismissed" and (bool(f.get("proposed")) or f.get("status") == "resolved")


TICKED_BOX_RE = re.compile(r"^\s*-\s*\[[xX]\]\s+\*\*([A-Za-z0-9_-]+-F\d+)\*\*(.*)$", re.MULTILINE)
ALSO_TAG_RE = re.compile(r"\*\*([A-Za-z0-9_-]+-F\d+)\*\*")


def sync_github_ticks(repo, number, comment_body, user, now=None):
    """When a human ticks `- [x] **TAG**` on a GitHub PR comment, record it as confirmed fixed so it stops blocking readiness."""
    body = str(comment_body or "")
    actor = str(user or "").strip().lstrip("@")[:80]
    if not actor or not body:
        return []
    ticked_tags = set()
    for m in TICKED_BOX_RE.finditer(body):
        ticked_tags.add(m.group(1))
        for extra in ALSO_TAG_RE.findall(m.group(2) or ""):
            ticked_tags.add(extra)
    if not ticked_tags:
        return []
    ts = int(time.time() if now is None else now)
    confirmed = []
    with PR.FILE_LOCK:
        try:
            stores = findings.load_all(repo, number)
        except findings.Unreadable:
            return []
        for model, store in stores.items():
            changed = False
            for f in store["findings"]:
                tag = checklist.tag(model, f)
                if tag in ticked_tags and f.get("status") != "dismissed" and PR.ready.unfixed(f):
                    f["status"] = "resolved"
                    f["fixed"] = {
                        "sha": f.get("raised") or "",
                        "by": actor,
                        "confirmed": actor,
                        "reason": f"Ticked on GitHub by @{actor}",
                        "at": ts,
                    }
                    f.pop("proposed", None)
                    f.pop("unsure", None)
                    f["history"] = (f.get("history") or [])[-19:] + [
                        {"sha": None, "status": "resolved", "note": f"ticked on GitHub by @{actor}", "at": ts}
                    ]
                    changed = True
                    confirmed.append(tag)
            if changed:
                findings.save(repo, number, model, store)
    if confirmed:
        PR.ready.soon(repo, number)
    return confirmed


def stubbed(body):
    lines = body.split("\n", 2)
    return len(lines) > 1 and lines[1].startswith(STUB)


def original(body):
    """The review comment as it was posted: `body` itself, or what a stub of it holds."""
    if not stubbed(body):
        return body
    _, found, rest = body.partition(STUB_OPEN)
    if not found:
        return body
    return rest[:-len(STUB_CLOSE)] if rest.endswith(STUB_CLOSE) else rest


def kind_of(body):
    """What an old comment of this server is once the board replaces it: "gate" (the old back-to-draft notice), "stub" (a review comment turned
    into a stub earlier) or "review" (an old review comment); None for the board, its archive and everything else."""
    if body.startswith(PR.gate.MARKER):
        return "gate"
    if LEGACY_RE.match(body):
        return "stub" if stubbed(body) else "review"
    return None


def folded_path(repo, number):
    return PR.repos.folder(PR.DATA / "folded", repo) / f"{number}.json"


def folded(repo, number):
    """{key: record} of the review comments earlier publishes put on the board and then removed from the pull request."""
    return PR.read_json(folded_path(repo, number)) or {}


def folding(comments):
    """{key: record} for the review comments of `comments`: the text the board takes over from them, without a stub's wrapper."""
    out = {}
    for c in comments:
        found = LEGACY_RE.match(c["body"])
        if found:
            who = found.group(1) or "?"
            out[f"{who}:{c['sha'][:7]}:{c['id']}"] = {"letter": who, "sha": c["sha"][:7], "at": epoch(c["at"]), "url": c["url"], "body": scrub(original(c["body"]))}
    return out


def parse_archive(c):
    """(key, record) for a per-review archive comment of an earlier version, in the shape of `folding`: the review text it holds. None when it has none."""
    found = ARCHIVE_RE.match(c["body"])
    _, opened, text = c["body"].partition(STUB_OPEN)
    if not found or not opened:
        return None
    who, sha, stamp = found.groups()
    at = int(stamp) if int(stamp) > 10 ** 9 else epoch(c["at"])
    return f"{who}:{sha}:{stamp}", {"letter": who, "sha": sha, "at": at, "url": c["url"], "body": text[:-len(STUB_CLOSE)] if text.endswith(STUB_CLOSE) else text}


def tracked(repo, number):
    """[(model, findings store)] for every reviewer that has findings on the pull request, without the findings the second check held back."""
    folder = findings.path_for(repo, 0, "x").parent
    out = []
    for path in sorted(folder.glob(f"{number}-*.json")) if folder.is_dir() else []:
        num, _, name = path.stem.partition("-")
        if num == str(number) and name:
            store = findings.load(repo, number, name)
            out.append((name, dict(store, findings=[f for f in store["findings"] if not findings.unposted(f)])))
    return out


def reopen(store, fid, now):
    f = next((x for x in store["findings"] if x["id"] == fid), None)
    if f and ticked(f):
        f["status"] = "open"
        f.pop("fixed", None)
        f["history"] = (f.get("history") or [])[-19:] + [{"sha": None, "status": "open", "note": "Unticked on the review summary by a person.", "at": now}]
        return True
    return False


def unticks(body, stores, now):
    """Reopen, in `stores`, the findings whose ticked box on the board comment a person unticked since the server wrote it. Returns [(model, id)].
    The server records the tags it ticked in a hidden line, so a box it has not written yet is never taken for a person's untick."""
    marked, section = TICKED_RE.search(body), RESOLVED_RE.search(body)
    if not marked or not section:
        return []
    wrote, now_open, out = set(marked.group(1).split()), set(UNTICKED_RE.findall(section.group(1))), []
    for model, store in stores:
        for f in list(store["findings"]):
            tag = checklist.tag(model, f)
            if tag in wrote and tag in now_open and reopen(store, f["id"], now):
                out.append((model, f["id"]))
    return out


def stored(repo, number, newly):
    """The finished reviews saved on the server, current and replaced, that were posted (or are being posted now: newly = (sha12, model))."""
    out = []
    for kind in ("reviews", "history"):
        folder = PR.repos.folder(PR.DATA / kind, repo)
        for path in sorted(folder.glob(f"{number}-*.json")) if folder.is_dir() else []:
            found = history.NAME_RE[kind].match(path.name)
            data = PR.read_json(path) if found and int(found.group(1)) == number else None
            if not data or data.get("state") != "done" or not data.get("text"):
                continue
            model = found.group(3) or data.get("model") or "sonnet"
            posted = data.get("posted") if isinstance(data.get("posted"), dict) else None
            if posted is None and (kind != "reviews" or (found.group(2), model) != tuple(newly or ())):
                continue
            out.append({"model": model, "sha": found.group(2)[:7], "at": int(data.get("finished") or 0), "text": data["text"],
                        "extra": data.get("board_extra") or "", "url": (posted or {}).get("url") or "",
                        "held": grading.held_count(data.get("grade"))})
    return out


def review_body(r):
    body = f"### Review by reviewer {letter(r['model'])}\n_Commit `{r['sha']}`_\n\n" + sanitize_comment(r["text"])
    return scrub(body + "\n\n" + r["extra"] if r["extra"] else body)


def verdict_of(body):
    """The review's verdict line; for a review in parts, the first line of each part, and the first "Fix first" among them when there is one."""
    found, want = [], True
    for raw in body.splitlines():
        text = raw.strip()
        if PART_RE.match(text):
            want = True
            continue
        if not want or not text or text.startswith(("<!--", "###", "_Commit")):
            continue
        text = re.sub(r"[*_`#>]+", "", text).strip()
        if text:
            found.append(text)
            want = False
    text = next((t for t in found if FIX_RE.match(t)), found[0] if found else "")
    return sanitize_comment(text if len(text) <= VERDICT_MAX else text[:VERDICT_MAX - 1] + "…") if text else ""


def entries(records, reviews):
    """Every review the board and its archive comment show, oldest first: the saved reviews that were not posted as a comment of their own and the
    review comments in `records` (folding: still on the pull request, or already removed from it), except a record with the key of a saved review."""
    out, urls = [], {r["url"] for r in records.values()}
    for r in reviews:
        if r["url"] in urls:
            continue
        body = review_body(r)
        out.append({"key": f"{letter(r['model'])}:{r['sha']}:{r['at']}", "letter": letter(r["model"]), "sha": r["sha"], "at": r["at"], "body": body,
                    "shown": body, "held": r.get("held", 0)})
    have = {e["key"] for e in out}
    out += [{"key": key, "letter": r["letter"], "sha": r["sha"], "at": r["at"], "body": r["body"], "shown": shown(r["body"]), "held": 0}
            for key, r in records.items() if key not in have]
    for e in out:
        e["verdict"] = verdict_of(e["body"])
        e["label"] = f"Reviewer {e['letter']} · {e['sha'] or 'unknown'} · {when(e['at'])}"
    return sorted(out, key=lambda e: (e["at"], e["key"]))


def shown(body):
    """An old review comment as the latest-review block shows it: without its own findings checklist, which the open findings list replaces."""
    return CHECKLIST_RE.sub("_The checklist of this review is replaced by the open findings above_", body)


def numbered(body):
    starts = [m.start() for m in NUMBERED_RE.finditer(body)]
    out = []
    for i, start in enumerate(starts):
        chunk = body[start:starts[i + 1] if i + 1 < len(starts) else len(body)]
        for h in re.finditer(r"(?m)^#{1,6} ", chunk):
            if h.start() > 0:
                chunk = chunk[:h.start()]
                break
        out.append(chunk)
    return out


def explanation(body, f):
    """The numbered finding of the review text that is about finding `f` (same file, most of the title's words), cut to EXPLAIN_MAX, or ""."""
    best, score, words = "", 0.0, findings.words(f.get("title") or "")
    for chunk in numbered(body):
        if f.get("path") and f["path"] in chunk and words:
            found = len(words & findings.words(chunk[:400])) / len(words)
            if found >= 0.3 and found > score:
                best, score = chunk, found
    return sanitize_comment(best.strip()[:EXPLAIN_MAX])


def thread_links(repo, number, stores):
    try:
        rows, out = review_threads.threads(repo, number), {}
        for model, store in stores:
            for fid, thread in review_threads.match(store, model, rows).items():
                url = review_comments.link(thread.get("url"))
                if url:
                    out[(model, fid)] = url
        return out
    except Exception as exc:
        errorlog.warn("github", "Reading the inline threads for the review summary failed", exc, repo=repo, number=number)
        return {}


def groups(rows, repeated=None):
    """The open findings of every reviewer, one group per issue (findings.issue_key), most severe first. A repeat of another reviewer's earlier
    finding (`repeated`, findings.repeats) joins the group of that finding when it is open, and is left out when it is not."""
    by_issue, later = {}, []
    for model, f in rows:
        if f.get("status") != "dismissed" and not ticked(f):
            if (model, f["id"]) in (repeated or {}):
                later.append((model, f))
                continue
            key = (findings.issue_key(f), model, f["id"]) if f.get("possible_duplicate_of") else findings.issue_key(f)
            by_issue.setdefault(key, []).append((model, f))
    out = [sorted(g, key=lambda x: (SEVERITY.get(x[1].get("severity"), 1), order(*x))) for g in by_issue.values()]
    for model, f in later:
        group = next((g for g in out if any((m, x["id"]) == repeated[(model, f["id"])] for m, x in g)), None)
        if group:
            group.append((model, f))
    return sorted(out, key=lambda g: (SEVERITY.get(g[0][1].get("severity"), 1), order(*g[0])))


def head_waiting(repo, number, newly):
    """"review" while the head has no standing review but an earlier one exists, else "ci" while the head's CI runs, else "". Never "review" for a
    review posted now of a commit that is not the listed head."""
    row = next((r for r in PR.PRS.get("data") or [] if r["repo"] == repo and r["number"] == number and not r.get("stale")), None)
    if row is None or (newly and row["sha"][:12] != newly[0]):
        return ""
    return "review" if PR.freshness.lookup(row)[0] == "stale" else "ci" if PR.ci_running(row) else ""


def gather(repo, number, newly=None):
    comments = review_comments.bot_comments(repo, number)
    boards = [c for c in comments if c["body"].startswith(MARKER)]
    board = min(boards, key=lambda c: c["id"]) if boards else None
    stores, now = tracked(repo, number), int(time.time())
    reopened = unticks(board["body"], stores, now) if board else []
    rows = [(model, f) for model, store in stores for f in store["findings"]]
    live, draft = folding(comments), PR.gate.draft_note(repo, number)
    parsed = [(c, parse_archive(c)) for c in comments if c["body"].startswith(ARCHIVE_PREFIX)]
    legacy, old = [c for c, p in parsed if p], dict(p for _, p in parsed if p)
    logs = [c for c in comments if c["body"].startswith(ARCHIVE_LOG)]
    ents = entries({**old, **folded(repo, number), **live}, stored(repo, number, newly))
    latest = {}
    for e in ents:
        latest[e["letter"]] = e
    fix = PR.fixcheck.state(repo, number)
    latest_sha = max(ents, key=lambda e: (e["at"], e["key"]), default={}).get("sha")
    reg = PR.regression.load(repo, number, sha=latest_sha) if getattr(PR, "regression", None) else None
    times = [e["at"] for e in ents] + [fix.get("at") or 0, (draft or {}).get("at") or 0]
    for model, store in stores:
        times += [r.get("at") or 0 for r in store["rounds"] if r.get("new") or not r.get("held")]
        for f in store["findings"]:
            times += [h.get("at") or 0 for h in f.get("history") or []] + [(f.get("fixed") or {}).get("at") or 0]
    return {"repo": repo, "number": number, "board": board, "comments": comments, "live": live, "draft": draft,
            "tidy": [(c, kind_of(c["body"])) for c in comments if kind_of(c["body"])],
            "held": {k: e["held"] for k, e in latest.items() if e["held"]},
            "archive": min(logs, key=lambda c: c["id"]) if logs else None, "legacy": legacy, "old": old,
            "stores": stores, "rows": rows, "entries": ents, "latest": latest, "reopened": reopened, "now": now, "fix": fix,
            "regression": reg,
            "open": groups(rows, findings.repeats(dict(stores))), "waiting": head_waiting(repo, number, newly), "links": thread_links(repo, number, stores) if rows else {}, "updated": max(times, default=0)}


def archive_url(ctx):
    return (ctx["archive"] or {}).get("url") or URL_PLACEHOLDER


def where(f):
    return f"`{f['path']}" + (f":{f['line']}" if f.get("line") else "") + "`"


def open_line(group, repo=None, number=None):
    model, f = group[0]
    out = checklist.line(model, f, sanitize_comment, " ")
    link = action_link(repo, number, model, f)
    if link:
        out += f" · [Dismiss, disprove or mark fixed]({link})"
    if len(group) > 1:
        out += " _(also " + ", ".join(f"**{checklist.tag(*g)}**" for g in group[1:]) + ")_"
    notes = [sanitize_comment(g[1]["unsure"].get("reason") or "") for g in group if g[1].get("unsure")]
    if notes:
        out += " _Could not be verified" + (f": {notes[0]}" if notes[0] else "") + "._"
    if any(awaiting(g[1]) for g in group):
        out += " _Awaiting confirmation._"
    return out


def action_link(repo, number, model, f):
    """The finding's place on the dashboard's review page, where its Dismiss, Disprove and I fixed it buttons are (DASHBOARD_URL), or ""."""
    if not repo or not isinstance(number, int):
        return ""
    import disproval
    return disproval.review_link(repo, number, model, f["id"])


ACTIONS_HINT = ("_Wrong finding? Open it on the review page to dismiss it once, disprove it with a reason the reviewer learns from, or say it is fixed "
                "so the bot checks the code._")


def detail(ctx, group):
    model, f = group[0]
    texts = [e for e in ctx["entries"] if e["letter"] == letter(model) and f.get("raised", "").startswith(e["sha"]) and e["sha"]]
    parts = [explanation(texts[-1]["body"], f)] if texts else []
    link = ctx["links"].get((model, f["id"]))
    if link:
        parts.append(f"Inline suggestion: [thread]({link})")
    if not parts:
        return ""
    return f"<details><summary>Details for {checklist.tag(model, f)}</summary>\n\n" + "\n\n".join(p for p in parts if p) + "\n\n</details>"


def headline(ctx):
    if ctx["draft"]:
        return "Moved back to draft"
    n = len(ctx["open"])
    if n and ctx["waiting"] == "review":
        return f"Waiting for review of the latest commit: {n} finding{'' if n == 1 else 's'} from the previous review will be re-checked"
    if ctx["waiting"] == "review":
        return "Waiting for review of the latest commit"
    if n:
        return f"{n} open finding{'' if n == 1 else 's'} to fix"
    if ctx["waiting"] == "ci":
        return "Waiting for CI to finish"
    if not ctx["latest"]:
        return "No review yet"
    if ctx["held"]:
        return "Review held: run it again"
    return "Ready to merge" if all(SHIP_RE.match(v["verdict"]) for v in ctx["latest"].values()) else "No open findings"


def status_line(ctx):
    latest = max(ctx["entries"], key=lambda e: (e["at"], e["key"]), default=None)
    sha = latest["sha"] if latest else "none"
    resolved = sum(1 for _, f in ctx["rows"] if ticked(f))
    dismissed = sum(1 for _, f in ctx["rows"] if f.get("status") == "dismissed")
    out = [f"### Latest review (`{sha}`): {headline(ctx)}" if latest else f"### Current status: {headline(ctx)}"]
    if ctx["draft"]:
        out.append("Moved back to draft: " + sanitize_comment("; ".join(ctx["draft"]["reasons"])) + ". Fix these and mark it ready again.")
    out += [f"**Commit** `{sha}` · **Updated** {when(ctx['updated'])}",
            f"**Findings** {len(ctx['open'])} {'waiting for re-review' if ctx['waiting'] == 'review' else 'open'}, {resolved} resolved, {dismissed} dismissed"]
    again = sum(1 for _, f in ctx["rows"] if f.get("status") == "dismissed" and f.get("suppressed"))
    if again:
        out[-1] += f" ({again} reported again)"
    records = sum(len(group) for group in ctx["open"])
    if records != len(ctx["open"]):
        out.append(f"{'Waiting' if ctx['waiting'] == 'review' else 'Open'} findings group matching reviewer reports: {records} individual reports.")
    for who, v in sorted(ctx["latest"].items()):
        out.append(f"- **Reviewer {who}**" + (f" (on `{v['sha']}`)" if v["sha"] != sha else "") + f": {re.split(r'(?<=[.!?])\s', v['verdict'], 1)[0] or 'no verdict'}")
    fix = ctx["fix"]
    if fix.get("note"):
        note = re.sub(r"\bClaude\b", "the checker", re.sub(r"\bClaude confirmation", "confirmation", scrub(fix["note"])))
        out.append(f"**Fix check** `{(fix.get('sha') or '')[:7]}`: {sanitize_comment(note)}")
    reg = ctx.get("regression")
    if isinstance(reg, dict) and (reg.get("risk") in ("medium", "high") or reg.get("blocking_reasons") or reg.get("flags")):
        reg_items = reg.get("blocking_reasons") or reg.get("flags") or []
        label = "Regression risk" if (reg.get("risk") == "high" or reg.get("blocking_reasons")) else "Regression advisory"
        out.append(f"**{label}** ({reg.get('risk') or 'medium'}): " + sanitize_comment("; ".join(reg_items[:4])))
    return "\n".join(out)


def open_section(ctx, st):
    lines = []
    for group in ctx["open"]:
        lines.append(open_line(group, ctx["repo"], ctx["number"]))
        text = detail(ctx, group) if st["details"] else ""
        if text:
            lines += ["", text, ""]
    held = [f"_Review held for reviewer {who}: the second check did not answer. Findings held back and not listed: {n}. Run the review again to retry._"
            for who, n in sorted(ctx["held"].items())]
    hint = [ACTIONS_HINT, ""] if lines and any(action_link(ctx["repo"], ctx["number"], *g[0]) for g in ctx["open"]) else []
    body = "\n".join(held + hint + lines) if held or lines else "_No open findings._"
    if ctx["waiting"] == "review" and lines:
        return f"<!-- board:waiting -->\n<details><summary>Waiting for re-review ({len(ctx['open'])})</summary>\n\n{body}\n\n</details>\n<!-- /board:waiting -->"
    return f"<!-- board:open -->\n### Open findings\n{body}\n<!-- /board:open -->"


def latest_section(ctx, st):
    blocks = []
    for who, e in sorted(ctx["latest"].items()):
        if e["key"] in st["latest"]:
            blocks.append(f"- [{e['label']}]({archive_url(ctx)}) (the full review is in the archive comment)")
        else:
            blocks.append(f"<details><summary>{e['label']} · {e['verdict'] or 'no verdict'}</summary>\n\n{e['shown']}\n\n</details>")
    return f"<details><summary>Latest reviews ({len(blocks)})</summary>\n\n" + "\n\n".join(blocks) + "\n\n</details>" if blocks else ""


def dismissal(f):
    last = next((h for h in reversed(f.get("history") or []) if h.get("status") == "dismissed"), {})
    return sanitize_comment(last.get("reason") or "")


def resolved_section(ctx, st):
    done = sorted(((m, f) for m, f in ctx["rows"] if ticked(f)), key=lambda x: order(*x))
    gone = sorted(((m, f) for m, f in ctx["rows"] if f.get("status") == "dismissed"), key=lambda x: order(*x))
    if not done and not gone:
        return ""
    lines = []
    if st["rd"] == 2:
        lines = [f"{name}: " + ", ".join(checklist.tag(*x) for x in rows) for name, rows in (("Resolved", done), ("Dismissed", gone)) if rows]
    else:
        for m, f in done:
            fixed = f.get("fixed") or {}
            lines.append(checklist.line(m, f, sanitize_comment, "x") + (f" - fixed in `{(fixed.get('sha') or '')[:7]}`: {sanitize_comment(fixed.get('reason') or '')}"
                                                                         if st["rd"] == 0 else ""))
        for m, f in gone:
            reason = dismissal(f)
            again = "".join(f" - reported again in `{s['sha'][:7]}`: {sanitize_comment(s['title'])} ({where(s)})" for s in f.get("suppressed") or [])
            lines.append(f"- **{checklist.tag(m, f)}** ({f.get('severity') or 'medium'}) {sanitize_comment(f['title'])} ({where(f)})"
                         + (f" - dismissed: {reason}" if st["rd"] == 0 and reason else " - dismissed" if st["rd"] == 0 else "")
                         + (again if st["rd"] == 0 else ""))
    return (f"<!-- board:resolved -->\n<details><summary>Resolved ({len(done)} fixed, {len(gone)} dismissed)</summary>\n\n" + "\n".join(lines)
            + "\n\n</details>\n<!-- /board:resolved -->")


def archived(ctx, st):
    """The reviews the archive comment holds, newest first: every review but the latest of each reviewer, and the latest ones the board links
    instead of showing."""
    keep = {e["key"] for e in ctx["latest"].values()} - set(st["latest"])
    return [e for e in reversed(ctx["entries"]) if e["key"] not in keep]


def archive_section(ctx, st):
    return f"Earlier reviews: [archive]({archive_url(ctx)})" if ctx["archive"] or archived(ctx, st) else ""


def render(ctx, st):
    tags = " ".join(checklist.tag(m, f) for m, f in ctx["rows"] if ticked(f))
    parts = [f"{MARKER}\n<!-- board-ticked: {tags} -->", status_line(ctx), open_section(ctx, st), latest_section(ctx, st), resolved_section(ctx, st), archive_section(ctx, st)]
    return "\n\n".join(p for p in parts if p)


def fit(ctx, st=None):
    """(body, plan) under LIMIT. Nothing is dropped to fit: resolved and dismissed lines get shorter, then the per-finding details go, then the
    latest reviews become links to the archive comment. The status line and the open list always stay."""
    st = st or {"rd": 0, "details": True, "latest": []}
    while True:
        body = render(ctx, st)
        if len(body) <= LIMIT:
            return body, st
        spare = [e["key"] for e in ctx["latest"].values() if e["key"] not in st["latest"]]
        if st["rd"] == 0:
            st["rd"] = 1
        elif st["rd"] == 1:
            st["rd"] = 2
        elif st["details"]:
            st["details"] = False
        elif spare:
            st["latest"].append(spare[0])
        else:
            return fit_extra(body, LIMIT), st


def archive_block(e, body=None):
    head = f"<details><summary>Reviewer {e['letter']} · commit {e['sha'] or 'unknown'} · {when(e['at'])} · {e['verdict'] or 'no verdict'}</summary>"
    return head + ("\n\n_The full review no longer fits in this comment._" if body is None else f"\n\n{body}") + "\n\n</details>"


def archive_body(record, board_url=None):
    """The archive comment: every review of `record` (newest first) as a collapsed entry. The newest entries stay whole; when the comment would pass
    MAX_COMMENT the oldest keep their summary line only, and a newest review longer than the room is cut."""
    status = f"[summary comment]({board_url})" if board_url else "summary comment"
    head = f"{ARCHIVE_LOG}\n_Earlier reviews of this pull request. The current status is in the {status} above._"
    short = [archive_block(e) for e in record]
    out, tail = head, sum(len(s) + 2 for s in short)
    for i, (e, s) in enumerate(zip(record, short)):
        tail -= len(s) + 2
        room = MAX_COMMENT - len(out) - tail - 2
        full = archive_block(e, e["body"])
        if len(full) > room and i == 0:
            full = archive_block(e, cut(e["body"], max(room - len(archive_block(e, "")), 0)))
        out += "\n\n" + (full if len(full) <= room else s)
    return fit_extra(out, MAX_COMMENT)


def put_archive(ctx, record, board_url):
    """Write the one archive comment: post it when there is none, else edit it when its text changed."""
    text, archive = archive_body(record, board_url), ctx["archive"]
    if archive is None:
        made = json.loads(PR.gh_write("POST", f"/repos/{ctx['repo']}/issues/{ctx['number']}/comments", {"body": text}))
        ctx["archive"] = {"id": made["id"], "login": "", "url": made["html_url"], "body": text}
    elif archive["body"] != text:
        PR.gh_write("PATCH", f"/repos/{ctx['repo']}/issues/comments/{archive['id']}", {"body": text}, **PR.legacy_kw(archive["login"]))
        archive["body"] = text


def preview(repo, number):
    """What publishing would do, without writing anything: {"body", "board", "tidy", "archives", "reopened"}. board is the url of the comment that
    would be edited (None: a new one would be posted), tidy the old comments that would be removed once the board holds their text, archives the
    keys of the reviews the archive comment would hold (the earlier ones), reopened the findings a person unticked."""
    with LOCK:
        ctx = gather(repo, number)
        body, st = fit(ctx)
        return {"body": body, "board": ctx["board"]["url"] if ctx["board"] else None,
                "tidy": [{"id": c["id"], "url": c["url"], "kind": kind} for c, kind in ctx["tidy"]],
                "archives": [e["key"] for e in archived(ctx, st)], "reopened": ctx["reopened"]}


def save_reopened(repo, number, reopened, now):
    with PR.FILE_LOCK:
        for model, fid in reopened:
            store = findings.load(repo, number, model)
            if reopen(store, fid, now):
                findings.save(repo, number, model, store)


def keep_folded(ctx):
    """Save the text of the review comments and old archive comments about to be replaced, so it survives their removal. False when it could not be saved."""
    repo, number, old = ctx["repo"], ctx["number"], folded(ctx["repo"], ctx["number"])
    new = {**ctx["old"], **old, **ctx["live"]}
    if new == old:
        return True
    try:
        PR.write_json(folded_path(repo, number), new)
        return True
    except Exception as exc:
        errorlog.report("github", "Saving the old review comments before removing them failed", exc, repo=repo, number=number)
        return False


def tidy(ctx, safe, removed):
    """Remove the comments of this server that the board has replaced: the old gate notice, old review comments and their stubs, and the per-review
    archive comments of earlier versions (kind "archive"). A review comment goes only when `safe` (its text was saved) and fits an archive comment
    whole. Appends the kinds removed to `removed`; a comment that cannot be removed stays and is tried again by the next publish. Returns the ids removed."""
    gone = set()
    for c, kind in ctx["tidy"] + [(c, "archive") for c in ctx["legacy"]]:
        if kind != "gate" and (not safe or kind != "archive" and len(c["body"]) > FOLD_MAX):
            continue
        try:
            PR.gh_write("DELETE", f"/repos/{ctx['repo']}/issues/comments/{c['id']}", None, **PR.legacy_kw(c["login"]))
        except Exception as exc:
            errorlog.report("github", "Removing an old review comment failed", exc, repo=ctx["repo"], number=ctx["number"])
            if getattr(exc, "rate_limited", False):
                break
            continue
        gone.add(c["id"])
        removed.append(kind)
    return gone


def guard(ctx, gone):
    """Log a warning when more of this server's conversation comments remain than the board, its one archive comment, and oversized reviews tidy() intentionally kept."""
    left = collections.Counter(kind_of(c["body"]) or ("board" if c["body"].startswith(MARKER) else "archive" if c["body"].startswith((ARCHIVE_PREFIX, ARCHIVE_LOG))
                                                      else "command" if c["body"].startswith("<!-- pr-review:") else "unmarked")
                               for c in ctx["comments"]
                               if c["id"] not in gone and c is not ctx["board"] and c is not ctx["archive"]
                               and not (kind_of(c["body"]) not in (None, "gate", "archive") and len(c["body"]) > FOLD_MAX))
    left.pop("command", None)
    if left:
        errorlog.warn("github", "Comments of the review server remain next to the review summary comment", repo=ctx["repo"], number=ctx["number"],
                      message="remaining: " + ", ".join(f"{kind} x{n}" if n > 1 else kind for kind, n in sorted(left.items())))


def publish(repo, number, newly=None, create=True, tidied=None):
    """Write the board comment: edit it in place, or post it when there is none (and `create`). Every review but the latest of each reviewer goes into
    the one archive comment (posted once, then edited in place), which the board links. Then, only once the board and the archive hold their text,
    remove the old gate notice, review comments and per-review archive comments (tidy; not in the separate comment style, where review comments are
    meant to stay). `tidied`, when given, gets the kind of every comment removed. Returns the board's url, or None when nothing was written because there is no board to update."""
    with LOCK:
        ctx = gather(repo, number, newly)
        if (ctx["board"] is None and not create) or not (ctx["entries"] or ctx["rows"] or ctx["draft"]):
            return None
        save_reopened(repo, number, ctx["reopened"], ctx["now"])
        body, st = fit(ctx)
        record, board = archived(ctx, st), ctx["board"]
        if record or ctx["archive"]:
            put_archive(ctx, record, board and board["url"])
            body, st = fit(ctx, st)
        if board is None:
            url = json.loads(PR.gh_write("POST", f"/repos/{repo}/issues/{number}/comments", {"body": body}))["html_url"]
            if record or ctx["archive"]:
                put_archive(ctx, record, url)
        else:
            url = board["url"]
            if board["body"] != body:
                PR.gh_write("PATCH", f"/repos/{repo}/issues/comments/{board['id']}", {"body": body}, **PR.legacy_kw(board["login"]))
        if PR.load_settings()["comment_style"] == "board":
            guard(ctx, tidy(ctx, keep_folded(ctx), [] if tidied is None else tidied))
        return url


def refresh(repo, number, create=False):
    """Rebuild the board comment of a pull request that has one (or, with `create`, make it). Errors are logged, never raised."""
    try:
        return publish(repo, number, create=create)
    except Exception as exc:
        errorlog.report("github", "Updating the review summary comment failed", exc, repo=repo, number=number)
        return None


def migrate_all(prs):
    """Build the board of every pull request in `prs` whose token account already has review comments, a gate notice or a board, fold the old
    comments into it and remove them (tidy) without waiting for the next review. Returns {"migrated", "skipped", "failed", "tidied", "stopped"}:
    lists of {"repo", "number"} (migrated with the board's "url", failed with an "error", tidied with the number of comments removed per kind:
    "gate", "review", "stub"), and the rate-limit message that ended the run early (or None). Running it again changes nothing."""
    out = {"migrated": [], "skipped": [], "failed": [], "tidied": [], "stopped": None}
    for p in prs:
        ref, removed = {"repo": p["repo"], "number": p["number"]}, []
        try:
            comments = review_comments.bot_comments(p["repo"], p["number"])
            url = publish(p["repo"], p["number"], tidied=removed) if any(c["body"].startswith(MARKER) or kind_of(c["body"]) for c in comments) else None
        except Exception as exc:
            if getattr(exc, "rate_limited", False):
                out["stopped"] = errorlog.scrub(str(exc))[:200]
                break
            errorlog.report("github", "Building the review summary comment failed", exc, repo=p["repo"], number=p["number"])
            out["failed"].append(dict(ref, error=errorlog.scrub(str(exc))[:200]))
            continue
        if removed:
            out["tidied"].append(dict(ref, **{kind: removed.count(kind) for kind in ("gate", "review", "stub")}))
        if url:
            out["migrated"].append(dict(ref, url=url))
        else:
            out["skipped"].append(ref)
    return out


def post(repo, number, sha, model, extra=""):
    """Put a finished review on the board and return the board's url. `extra` is the Markdown the app built for the review (code suggestions)."""
    PR.update_review(repo, number, sha, model, board_extra=extra)
    return publish(repo, number, newly=(sha[:12], model))
