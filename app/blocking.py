"""Merge block for serious findings: a commit status, pr-review/blocking-findings, that fails while a finding at or above the chosen severity is
still open on the pull request and nobody has fixed it or said why it can stay. Everything below that severity never blocks and is learned from
on its own (outcomes.py).

A finding stops blocking when:
- a later review sees it fixed (status "resolved"), or someone dismisses it on the dashboard, or
- someone who may write to the repository (`authorized`), other than the reviewer's own account (for a security finding also not the pull request's author, access.py), replies on the pull request (a conversation
  comment or a reply in a review thread) with the finding's tag and a reason of at least REASON_MIN characters, for example "A-F2: the input is
  validated in the caller". The tag is shown next to every blocking finding in the review comment. With one reviewer on the pull request, "F2: ..."
  is enough. Tags inside quotes, code fences and inline code are examples, not decisions.

The reason is kept with the finding and, when the pull request merges with the finding unfixed, becomes an "explained" signal: it counts double
toward a lesson about that kind of finding and is shown to later reviews as the team's reason, but it never becomes the text of a lesson
(learning.record_signal). A later review that keeps the finding open, or a person reopening it, withdraws the reason and the reply that gave it.

The status only blocks merging when the repository makes it a required check (README: Merge block). This module never changes branch protection.
Not read: whether a review thread was resolved (the REST API does not expose it), so resolving a thread clears a finding only with a tagged reply.
A re-review can also accept a reply that explains a finding (review_threads, findings.apply), which sets the same "explained" field.
"""
import json
import hashlib
import re
import threading
import time
import urllib.error
import urllib.parse

import access
import findings
import learning
from comment_format import REVIEWER
import errorlog

STATUS = "pr-review/blocking-findings"
INTERVAL = 120
REASON_MIN = 8
TRUST_SECONDS = 300
WRITE_ROLES = ("admin", "maintain", "write")
TRUSTED = {}
LOOKUP = threading.local()
RANK = {s: n for n, s in enumerate(findings.SEVERITIES)}
TAG_RE = re.compile(r"(?<![\w-])(?:([A-Za-z][\w.]{0,30})[-\s])?(F" + findings.ID_DIGITS + r")\b[ \t]*[:\-–—][ \t]*(\S[^\n]*)", re.I)
SINGLE_TAG_RE = re.compile(r"(?<![\w-])(?:([A-Za-z][\w.]{0,30})[-\s])?(F" + findings.ID_DIGITS + r")\b", re.I)
RANGE_TAG_RE = re.compile(r"(?<![\w-])(?:([A-Za-z][\w.]{0,30})[-\s])?F(\d+)\s*[–—-]\s*(?:([A-Za-z][\w.]{0,30})[-\s])?F(\d+)\b", re.I)
TABLE_ROW_RE = re.compile(r"^\s*\|([^|\n]+)\|([^|\n]+)\|(?:\s*([^|\n]+)\|)?")
HEAD_SEP_RE = re.compile(r"^(\s*(?:\*{1,2}|[-*]\s+)*(?:[A-Za-z][\w.]{0,30}[-\s])?F" + findings.ID_DIGITS + r"\b.+?)\*{0,2}(?:[ \t]*:[ \t]*|[ \t]+[-–—][ \t]+)(\S.*)$", re.I)
NEGATED_RE = re.compile(r"(?:(?:\bnot|\bnever|\bcannot|n't)(?:[\s*_-]+(?:yet|be|been))*[\s*_-]+|\bun)disproved$", re.I)
PUBLISHED = {}
FENCE_RE = re.compile(r"^\s*(```|~~~)")
CODE_RE = re.compile(r"`+[^`\n]*`+")
LOGIN_RE = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,38})")
DISPROVAL_RE = re.compile(r"<!-- pr-review-disproval by=([a-z0-9][a-z0-9-]{0,38}) -->")


def pr():
    return learning.PR


def tag(model, fid):
    return f"{REVIEWER.get(model) or model}-{fid}"


def threshold():
    cfg = learning.settings()
    return cfg["block_severity"] if cfg["block"] else None


def blocks(finding, level):
    return (level is not None and finding.get("status") in ("open", "partial") and not findings.settled(finding) and not findings.advisory(finding)
            and RANK.get(finding.get("severity"), 1) >= RANK[level])


def blocking(repo, number, level):
    """[(model, finding)] that block merging the pull request, for every reviewer that tracks it."""
    stores = findings.load_all(repo, number)
    repeated = findings.repeats(stores)
    return [(model, f) for model, store in stores.items() for f in store["findings"] if blocks(f, level) and (model, f["id"]) not in repeated]


def comment_section(store, model, level=None, repeats=()):
    """The "Blocks merging" part of the review comment: each blocking finding with the tag to reply with, not the repeats of another reviewer's
    finding (`repeats`, findings.repeats). Empty when nothing blocks."""
    level = threshold() if level is None else level
    items = [f for f in store["findings"] if blocks(f, level) and (model, f["id"]) not in repeats]
    if not items:
        return ""
    rows = [f"- `{tag(model, f['id'])}` {pr().sanitize_comment(f.get('title') or '')} (`{f.get('path')}" + (f":{f['line']}" if f.get("line") else "") + "`)"
            for f in items]
    return ("### Blocks merging\n" + "\n".join(rows) + "\n\nFix it, or reply on this pull request with the tag and a one-line reason, for example "
            f"`{tag(model, items[0]['id'])}: the caller already checks this`.")


def authorized(repo, login):
    """Whether this account may explain a finding away: a dashboard user or owner, or a collaborator with write access to the repository. A
    permission lookup that fails counts as no, and is not remembered."""
    login = login.lower()
    if login in pr().ALLOWED_USERS or login in pr().SETTINGS_OWNERS:
        return True
    key, now = (repo, login), time.time()
    hit = TRUSTED.get(key)
    if hit and now < hit[0]:
        return hit[1]
    try:
        data = json.loads(pr().gh(f"/repos/{repo}/collaborators/{urllib.parse.quote(login, safe='')}/permission"))
        if not isinstance(data, dict) or not isinstance(data.get("permission"), str):
            raise ValueError("GitHub returned an unreadable collaborator permission")
        allowed = data.get("permission") in ("admin", "write") or data.get("role_name") in WRITE_ROLES
    except urllib.error.HTTPError as exc:
        if exc.code != 404:
            errorlog.report("github", "Checking a commenter's permission failed", exc, repo=repo)
            LOOKUP.failed = True
            return False
        allowed = False
    except Exception as exc:
        errorlog.report("github", "Checking a commenter's permission failed", exc, repo=repo)
        LOOKUP.failed = True
        return False
    TRUSTED[key] = (now + TRUST_SECONDS, allowed)
    return allowed


def comments(repo, number):
    """Comments by people who may explain a finding on the pull request: conversation comments and review-thread comments, all pages (pr_review.gh_pages
    raises Incomplete when there are too many to read). The reviewer's own account, bots and accounts without write access are left out."""
    out = []
    legacy = pr().legacy_login()
    conversation = f"/repos/{repo}/issues/{number}/comments"
    for path in (conversation, f"/repos/{repo}/pulls/{number}/comments"):
        for c in pr().gh_pages(path):
            login = ((c.get("user") or {}).get("login") or "").lower() if isinstance(c, dict) else ""
            body = str(c.get("body") or "") if isinstance(c, dict) else ""
            if login and login == legacy and "<!-- pr-review" not in DISPROVAL_RE.sub("", body.lstrip(), count=1) and authorized(repo, login):
                out.append({"user": login, "body": body, "url": c.get("html_url"), "at": c.get("created_at")})
            elif login and not body.lstrip().startswith("<!-- pr-review") and not pr().is_mine(login) and not login.endswith("[bot]") and authorized(repo, login):
                out.append({"user": login, "body": body, "url": c.get("html_url"), "at": c.get("created_at")})
            elif path == conversation and login and pr().is_mine(login) and (asked := DISPROVAL_RE.match(body.lstrip())) and authorized(repo, asked.group(1)):
                out.append({"user": asked.group(1), "body": body, "url": c.get("html_url"), "at": c.get("created_at")})
    return out


def prose(text):
    """The lines of a comment with quotes, fenced code and inline code blanked out (same length), so tags in them are not read as decisions."""
    out, fenced = [], None
    for line in text.splitlines():
        mark = FENCE_RE.match(line)
        if fenced:
            fenced = None if mark and mark.group(1) == fenced else fenced
            out.append("")
        elif mark:
            fenced = mark.group(1)
            out.append("")
        else:
            out.append("" if line.lstrip().startswith(">") else CODE_RE.sub(lambda m: "_" * len(m.group()), line))
    return out


def _expand_tags(spec):
    """[(prefix or None, fid)] from a tag cell or header like 'F1-F4' or '**A-F3 / sonnet F3**'."""
    out, seen = [], set()
    cleaned = re.sub(r"\*+", "", spec)
    for m in RANGE_TAG_RE.finditer(cleaned):
        p1, start, p2, end = m.group(1), int(m.group(2)), m.group(3), int(m.group(4))
        if (p2 is None or p2 == p1) and 0 < start <= end and end - start <= 50:
            for n in range(start, end + 1):
                item = (p1, f"F{n}")
                if item not in seen:
                    seen.add(item)
                    out.append(item)
    cleaned_no_ranges = RANGE_TAG_RE.sub(" ", cleaned)
    for m in SINGLE_TAG_RE.finditer(cleaned_no_ranges):
        item = (m.group(1), m.group(2).upper())
        if item not in seen:
            seen.add(item)
            out.append(item)
    return out


def negated(text):
    first = re.search(r"disproved\b", text, re.I)
    return bool(first and NEGATED_RE.search(text[:first.end()]))


def reasons(text):
    """[(prefix or None, finding id, reason)] for every tagged reason in a comment. Quoted lines, fenced code and inline code are skipped."""
    out = []
    for line, seen in zip(text.splitlines(), prose(text)):
        t_match = TABLE_ROW_RE.match(seen)
        if t_match:
            tags = _expand_tags(t_match.group(1))
            if tags:
                raw_cols = TABLE_ROW_RE.match(line)
                verdict = re.sub(r"\*+", "", (raw_cols.group(2) or "")).strip()
                evidence = re.sub(r"^\*+|\*+$", "", (raw_cols.group(3) or "")).strip().strip("`").strip()
                if verdict and evidence and not evidence.lower().startswith(verdict.lower()):
                    reason = f"{verdict} — {evidence}"
                else:
                    reason = evidence or verdict
                if len(reason) >= REASON_MIN:
                    out.extend((prefix, fid, reason) for prefix, fid in tags)
                continue
        matches = list(TAG_RE.finditer(seen))
        if matches:
            # Check if the line starts with multi-alias tags before the matched separator (e.g. '**A-F3 / sonnet F3:** ...').
            first_start = matches[0].start()
            prefix_part = line[:matches[0].start(3)]
            multi = _expand_tags(prefix_part) if "/" in prefix_part[:first_start + 20] else []
            reason = line[matches[0].start(3):matches[0].end(3)].strip().lstrip("*").strip().strip("`").strip()
            if multi and len(matches) == 1 and len(reason) >= REASON_MIN:
                out.extend((p, fid, reason) for p, fid in multi)
                continue
            for m in matches:
                r = line[m.start(3):m.end(3)].strip().lstrip("*").strip().strip("`").strip()
                if len(r) >= REASON_MIN:
                    out.append((m.group(1), m.group(2).upper(), r))
            continue
        h_match = HEAD_SEP_RE.match(seen)
        if (h_match and not negated(h_match.group(1)) and SINGLE_TAG_RE.search(h_match.group(1))
                and re.search(r"/\s*(?:[A-Za-z][\w.]{0,30}[-\s])?F\d|\b(?:DISPROVED|FIXED)\b", h_match.group(1), re.I)):
            tags = _expand_tags(h_match.group(1))
            reason = re.sub(r"\*{2,}", "", line[h_match.start(2):h_match.end(2)]).strip().strip("`").strip()
            if re.search(r"\bDISPROVED\b", h_match.group(1), re.I) and not re.match(r"^\s*\*{0,2}DISPROVED\b", reason, re.I):
                reason = f"DISPROVED — {reason}"
            if tags and len(reason) >= REASON_MIN:
                out.extend((p, fid, reason) for p, fid in tags)
    return [r for r in out if not negated(r[2])]


def owner(prefix, fid, models):
    """The reviewer a tag means: its letter or model name, or the only reviewer with that finding."""
    if prefix:
        p = prefix.lower()
        return next((m for m in models if p in ((REVIEWER.get(m) or "").lower(), m.lower())), None)
    return models[0] if len(models) == 1 else None


def source_digest(body):
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def explanation_state(repo, number):
    return {(m, f["id"]): f["explained"] for m in findings.stored_models(repo, number)
            for f in findings.load(repo, number, m)["findings"] if (f.get("explained") or {}).get("url")}


def reconcile(repo, number, verified=None, head=None):
    """With `head`, an explanation checked at another commit, or upheld with no proof, loses its standing first."""
    with pr().FILE_LOCK:
        stores = {m: findings.load(repo, number, m) for m in findings.stored_models(repo, number)}
        for model, store in stores.items() if head else ():
            old = []
            for f in store["findings"]:
                check = (f.get("explained") or {}).get("check") or {}
                if f.get("status") in ("open", "partial") and (check.get("sha", head)[:12] != head[:12] or check.get("proof") == ""):
                    old.append(f)
            for f in old:
                findings.unsettle(f)
            if old:
                findings.save(repo, number, model, store)
        targets = [(m, f) for m, s in stores.items() for f in s["findings"] if (f.get("explained") or {}).get("url")]
    if not targets:
        return True
    LOOKUP.failed = False
    try:
        replies = comments(repo, number)
        if LOOKUP.failed:
            return False
    except Exception as exc:
        errorlog.report("github", "Checking explanation sources failed", exc, repo=repo, number=number)
        return False
    sources = {c["url"]: c for c in replies if c.get("url")}
    complete = True
    with pr().FILE_LOCK:
        for model, before in targets:
            store = findings.load(repo, number, model)
            f = next((f for f in store["findings"] if f["id"] == before["id"]), None)
            if f != before:
                complete = False
                continue
            old = f["explained"]
            c = sources.get(old["url"])
            valid = bool(c and c["user"].lower() == old.get("by", "").lower() and old["url"] not in (f.get("revoked") or []))
            if valid and old.get("source"):
                valid = old["source"] == source_digest(c["body"])
            elif valid:
                holders = [m for m, s in stores.items() if any(item["id"] == f["id"] for item in s["findings"])]
                valid = ((old.get("accepted") and old.get("reason") == findings.clean_text(c["body"], 300)) or
                         any(fid == f["id"] and owner(prefix, fid, holders) == model and findings.clean_text(reason, 300) == old.get("reason")
                             for prefix, fid, reason in reasons(c["body"])))
            if valid:
                if not old.get("source"):
                    old["source"] = source_digest(c["body"])
                    findings.save(repo, number, model, store)
                continue
            findings.revoke(f)
            f["history"] = (f.get("history") or [])[-19:] + [{"sha": None, "status": f["status"], "at": int(time.time()),
                "note": "Explanation source was edited, removed, or is no longer authorized", "withdrawn_explanation": old}]
            if store.get("closed"):
                closed = store["closed"]
                closed["explanations_withdrawn"] = sorted(set(closed.get("explanations_withdrawn") or []) | {f["id"]})
                closed["signals"] = "pending"
            findings.save(repo, number, model, store)
        current = explanation_state(repo, number)
        checked = {(m, f["id"]) for m, f in targets}
        complete = complete and not (current.keys() - checked)
        if complete and verified is not None:
            verified.update(current)
        return complete


def apply_replies(repo, number, models, replies, author=None):
    """Record tagged reasons on the findings they name. The first reason for a finding is kept. Returns how many findings were explained."""
    done = 0
    for c in replies:
        for prefix, fid, reason in reasons(c["body"]):
            holders = [m for m in models if any(f["id"] == fid for f in findings.load(repo, number, m)["findings"])]
            model = owner(prefix, fid, holders)
            if model is None:
                continue
            with pr().FILE_LOCK:
                store = findings.load(repo, number, model)
                f = next((f for f in store["findings"] if f["id"] == fid), None)
                if (not f or f.get("explained") or f.get("status") not in ("open", "partial") or findings.reply_key(c.get("url"), findings.clean_text(reason, 300)) in (f.get("revoked") or [])
                        or (c.get("at") and f.get("explain_after") and str(c["at"]) <= f["explain_after"])
                        or (author and access.own_pull(c["user"], author) and access.security(repo, number, {(model, fid)}))):
                    continue
                f["explained"] = {"by": c["user"], "reason": findings.clean_text(reason, 300), "url": c.get("url"), "at": int(time.time()),
                                  "source": source_digest(c["body"])}
                f["history"] = (f.get("history") or [])[-19:] + [{"sha": None, "status": f["status"], "note": f"reason given by {c['user']}",
                                                                   "reason": f["explained"]["reason"], "at": f["explained"]["at"]}]
                findings.save(repo, number, model, store)
                done += 1
    return done


def disproved_count(repo, number):
    return sum(1 for m in findings.stored_models(repo, number) for f in findings.load(repo, number, m)["findings"]
               if f.get("status") in ("open", "partial") and findings.disproved(f) and findings.settled(f))


def state_for(items, disproved=0):
    if not items:
        return "success", "No open findings block merging" + (f"; {disproved} disproved" if disproved else "")
    tags = ", ".join(tag(m, f["id"]) for m, f in items[:4]) + (", ..." if len(items) > 4 else "")
    n = len(items)
    return "failure", f"{n} serious finding{'s' if n != 1 else ''} open ({tags}): fix or reply with the tag and a reason"[:140]


def unexplained(repo, number):
    return any(f.get("status") in ("open", "partial") and not f.get("explained") for m in findings.stored_models(repo, number)
               for f in findings.load(repo, number, m)["findings"])


def check(row, level):
    """The (state, description) for one open pull request, reading replies first while any finding is open and unexplained."""
    state = judge(row, level)
    return ("success", "Merge block is switched off") if level is None else state


def judge(row, level):
    repo, number = row["repo"], row["number"]
    sources = {}
    try:
        verified = reconcile(repo, number, sources, row["sha"])
    except Exception as exc:
        errorlog.report("automation", "Verifying finding explanations failed", exc, repo=repo, number=number)
        verified = False
    if not verified:
        return "pending", "Could not verify the sources of finding explanations"
    with pr().FILE_LOCK:
        if explanation_state(repo, number) != sources:
            return "pending", "Finding explanations changed during verification"
        items, waiting = blocking(repo, number, level), unexplained(repo, number)
    token = pr().pacing.claim("blocking", row) if waiting else None
    if token:
        models = [m for m in findings.stored_models(repo, number) if findings.load(repo, number, m)["findings"]]
        LOOKUP.failed = False
        try:
            replies = comments(repo, number)
        except Exception as exc:
            errorlog.report("github", "Reading the pull request discussion failed", exc, repo=repo, number=number)
            return state_for(items)
        with pr().FILE_LOCK:
            if explanation_state(repo, number) != sources:
                return "pending", "Finding explanations changed during verification"
            explained = apply_replies(repo, number, models, replies, row.get("author"))
            sources = explanation_state(repo, number)
        if not LOOKUP.failed:
            pr().pacing.finish("blocking", row, token)
        if explained:
            pr().explaincheck.soon(repo, number, row["sha"])
            with pr().POST_LOCK:
                if repo in pr().REPOS:
                    pr().board.refresh(repo, number)
            pr().ready.soon(repo, number)
    with pr().FILE_LOCK:
        if explanation_state(repo, number) != sources:
            return "pending", "Finding explanations changed during verification"
        return state_for(blocking(repo, number, level), disproved_count(repo, number))


_PUBLISHED_LOADED = None


def _load_published_once():
    global _PUBLISHED_LOADED
    p = pr()
    if not p or not getattr(p, "DATA", None):
        return
    data_dir = str(p.DATA)
    if _PUBLISHED_LOADED == data_dir:
        return
    _PUBLISHED_LOADED = data_dir
    if PUBLISHED:
        return
    raw = p.read_json(p.DATA / "published-statuses.json")
    if isinstance(raw, dict):
        for k, v in list(raw.items())[-1000:]:
            parts = str(k).split("|", 2)
            if len(parts) == 3 and parts[2] == STATUS and isinstance(v, list) and len(v) == 2:
                PUBLISHED[(parts[0], parts[1])] = (str(v[0]), str(v[1]))


def post(row, state, text):
    _load_published_once()
    key = (row["repo"], row["sha"])
    if PUBLISHED.get(key) == (state, text):
        return False
    pr().gh_write("POST", f"/repos/{row['repo']}/statuses/{row['sha']}", {"state": pr().gate.shown(state), "context": STATUS, "description": text})
    PUBLISHED[key] = (state, text)
    pr().trim(PUBLISHED)
    gate_mod = getattr(pr(), "gate", None)
    if gate_mod is not None and isinstance(getattr(gate_mod, "PUBLISHED", None), dict):
        gate_mod.PUBLISHED[(row["repo"], row["sha"], STATUS)] = (state, text)
        if hasattr(gate_mod, "_save_published"):
            gate_mod._save_published()
    return True


def cycle():
    """Post the status on every open pull request head. Switched off, it turns any failing status it posted back to success, so a required
    check never stays stuck. Returns how many statuses were posted."""
    if not pr().configured()["github"]:
        return 0
    if learning.stored_settings() is None:
        raise RuntimeError("the saved learning settings cannot be read, so the merge-block statuses are left as they are")
    level, sent = threshold(), 0
    groups = {}
    for row in pr().live_prs():
        groups.setdefault((row["repo"], row["sha"]), []).append(row)
    for rows in groups.values():
        row = rows[0]
        try:
            results = []
            for item in rows:
                try:
                    results.append(check(item, level))
                except pr().RateLimited:
                    raise
                except Exception as exc:
                    errorlog.report("github", "Checking merge-block findings failed", exc, repo=item["repo"], number=item["number"], sha=item.get("sha"))
                    results.append(("pending", "Could not check all pull requests for this commit"))
            state, text = next((result for result in results if result[0] == "failure"),
                               next((result for result in results if result[0] == "pending"), results[0]))
            sent += post(row, state, text)
        except pr().RateLimited:
            return sent
        except Exception as exc:
            errorlog.report("github", "Posting the merge-block status failed", exc, repo=row["repo"], number=row["number"], sha=row.get("sha"))
    return sent


def loop():
    while True:
        time.sleep(pr().pacing.paced(INTERVAL))
        try:
            with pr().pacing.automated():
                cycle()
        except Exception as exc:
            errorlog.report("automation", "Merge-block check failed", exc)


def start():
    threading.Thread(target=loop, daemon=True, name="blocking").start()
