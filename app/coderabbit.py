import calendar
import re
import threading
import time

import errorlog
import findings
import pacing
import review_threads

PR = None
MODEL = "coderabbit"
BOT_LOGINS = {"coderabbitai[bot]", "coderabbitai"}
TTL = 300
_LOCK = threading.Lock()
_PR_LOCKS = {}
_SYNCED = {}
_IN_FLIGHT = set()
_CURSOR = {"pos": 0}

CR_COMMENT_RE = re.compile(r"<!--\s*cr-comment:v1:([a-f0-9]+)\s*-->", re.I)
CR_SEV_COMMENT_RE = re.compile(r"<!--\s*cr-review-severities:v1:([a-z_]+)\s*-->", re.I)
CR_IND_RE = re.compile(r"<!--\s*cr-indicator-types:([a-z_,]+)\s*-->", re.I)
PICTURE_SEV_RE = re.compile(r"\*\*\s*<picture>.*?</picture>\s*([A-Za-z]+)\s*\*\*(.*)", re.S)
ICON_SEV_RE = re.compile(r"/([a-z]+)-16\.svg", re.I)
LEGACY_SEV_RE = re.compile(r"(?:🔴|🟠|🟡|🔵)?\s*\b(Critical|Blocker|Major|Minor|Trivial|Nitpick)\b", re.I)
BOLD_LINE_RE = re.compile(r"^\*\*(.+?)\*\*\s*$")
HTML_COMMENT_RE = re.compile(r"<!--.*?-->", re.S)
PROMPT_BLOCK_RE = re.compile(r"<!--\s*ai-agent-prompt:start\s*-->.*?<!--\s*ai-agent-prompt:end\s*-->", re.S | re.I)
DETAILS_PROMPT_RE = re.compile(r"<details>\s*<summary>.*?Prompt to fix issue.*?</details>", re.S | re.I)
ADDRESSED_RE = re.compile(r"(?m)^\s*(?:[✅☑]\s*)?Addressed in commit\s+[0-9a-f]{7,40}\b", re.I)
SEV_HEADER_LINE_RE = re.compile(r"^\s*\*{0,2}(?:🔴|🟠|🟡|🔵)?\s*(?:Critical|Blocker|Major|Minor|Trivial|Nitpick)\*{0,2}(?:\s*[·|]\s*|$)", re.I)

SEV_MAP = {
    "critical": "high",
    "blocker": "high",
    "high": "high",
    "major": "medium",
    "medium": "medium",
    "minor": "low",
    "trivial": "low",
    "nitpick": "low",
    "info": "low",
    "low": "low",
    "amber": "low",
    "neutral": "low",
}

KIND_RULES = (
    ("security", "security"),
    ("performance", "performance"),
    ("correctness", "correctness"),
    ("bug", "correctness"),
    ("reliability", "reliability"),
    ("concurrency", "reliability"),
    ("error handling", "reliability"),
    ("test", "tests"),
    ("maintainability", "maintainability"),
    ("code quality", "maintainability"),
    ("refactor", "maintainability"),
    ("style", "style"),
    ("formatting", "style"),
    ("doc", "docs"),
)


def is_bot(login):
    return str(login or "").strip().lower() in BOT_LOGINS


def _parse_iso(ts):
    if not ts or not isinstance(ts, str):
        return int(time.time())
    try:
        return int(calendar.timegm(time.strptime(ts[:19], "%Y-%m-%dT%H:%M:%S")))
    except ValueError:
        return int(time.time())


def _extract_severity(body):
    m = CR_SEV_COMMENT_RE.search(body)
    if m and m.group(1).lower() in SEV_MAP:
        return SEV_MAP[m.group(1).lower()], m.group(1).lower()
    pic = PICTURE_SEV_RE.search(body)
    if pic and pic.group(1).lower() in SEV_MAP:
        raw = pic.group(1).lower()
        return SEV_MAP[raw], raw
    icon = ICON_SEV_RE.search(body)
    if icon and icon.group(1).lower() in SEV_MAP:
        raw = icon.group(1).lower()
        return SEV_MAP[raw], raw
    ind = CR_IND_RE.search(body)
    if ind and "nitpick" in ind.group(1).lower():
        return "low", "nitpick"
    leg = LEGACY_SEV_RE.search(body[:300])
    if leg and leg.group(1).lower() in SEV_MAP:
        raw = leg.group(1).lower()
        return SEV_MAP[raw], raw
    if ind and "potential_issue" in ind.group(1).lower():
        return "medium", "major"
    return "low", "minor"


def _extract_kind(body):
    head = body[:400].lower()
    for needle, kind in KIND_RULES:
        if needle in head:
            return kind
    ind = CR_IND_RE.search(body)
    if ind:
        val = ind.group(1).lower()
        if "potential_issue" in val:
            return "correctness"
        if "refactor" in val:
            return "maintainability"
        if "nitpick" in val:
            return "style"
    return "other"


def _clean_body(body):
    text = PROMPT_BLOCK_RE.sub("", body or "")
    text = DETAILS_PROMPT_RE.sub("", text)
    text = HTML_COMMENT_RE.sub("", text)
    lines = []
    for raw in text.splitlines():
        stripped = raw.strip()
        if not stripped:
            if lines and lines[-1] != "":
                lines.append("")
            continue
        if "<picture>" in stripped and ("review-comment-icons" in stripped or "review-finding-badges" in stripped):
            continue
        if stripped.startswith("_Source:") and stripped.endswith("_"):
            continue
        if stripped.startswith("_⚠️") or stripped.startswith("_🛠️") or stripped.startswith("_🧹"):
            continue
        lines.append(raw.rstrip())
    while lines and lines[-1] == "":
        lines.pop()
    return "\n".join(lines).strip()


def _extract_title(cleaned):
    for line in cleaned.splitlines():
        s = line.strip()
        if not s or SEV_HEADER_LINE_RE.match(s):
            continue
        m = BOLD_LINE_RE.match(s)
        title = m.group(1) if m else s
        title = re.sub(r"[`*_]", "", title).strip()
        if title:
            return title[:140]
    return "CodeRabbit review comment"


def parse_comment(comment):
    if not isinstance(comment, dict):
        return None
    if comment.get("in_reply_to_id") is not None:
        return None
    login = ((comment.get("user") or {}).get("login") or "").strip().lower()
    if login not in BOT_LOGINS:
        return None
    body = str(comment.get("body") or "")
    if not body.strip():
        return None
    path = str(comment.get("path") or "").strip()
    if not path:
        return None
    line = comment.get("line") or comment.get("original_line")
    if not isinstance(line, int) or isinstance(line, bool) or line <= 0:
        line = None
    cr_match = CR_COMMENT_RE.search(body)
    cr_id = f"cr:{cr_match.group(1)}" if cr_match else f"gh:{comment.get('id')}"
    severity, raw_sev = _extract_severity(body)
    kind = _extract_kind(body)
    cleaned = _clean_body(body)
    title = _extract_title(cleaned)
    addressed = bool(ADDRESSED_RE.search(cleaned))
    return {
        "cr_id": cr_id,
        "github_id": comment.get("id"),
        "path": path,
        "line": line,
        "severity": severity,
        "raw_severity": raw_sev,
        "kind": kind,
        "title": title,
        "detail": cleaned[:1600],
        "addressed": addressed,
        "url": str(comment.get("html_url") or ""),
        "sha": str(comment.get("original_commit_id") or comment.get("commit_id") or ""),
        "created_at": _parse_iso(comment.get("created_at")),
        "at": _parse_iso(comment.get("updated_at") or comment.get("created_at")),
    }


def _render_markdown(items, review_url):
    if not items:
        return "Ship. CodeRabbit reported no actionable inline comments."
    open_blocking = [x for x in items if not (x.get("resolved") or x.get("addressed")) and x["severity"] in ("high", "medium")]
    verdict = "Fix first." if open_blocking else "Ship."
    head = f"{verdict} Imported {len(items)} CodeRabbit inline comment{'s' if len(items) != 1 else ''} from GitHub."
    if review_url:
        head += f" ([View CodeRabbit review]({review_url}))"
    parts = [head]
    for idx, item in enumerate(items, 1):
        loc = f"{item['path']}:{item['line']}" if item.get("line") else item["path"]
        status = " · Addressed" if item.get("addressed") else (" · Resolved" if item.get("resolved") else "")
        link = f" · [GitHub comment]({item['url']})" if item.get("url") else ""
        parts.append(f"### {idx}. [{item['severity'].upper()} / {item['raw_severity']}] `{loc}` — {item['title']}{status}{link}\n\n{item['detail']}")
    return "\n\n".join(parts)


def _thread_resolved_map(repo, number):
    try:
        return review_threads.node_ids(repo, int(number)) or {}
    except Exception as exc:
        errorlog.warn("github", "Reading CodeRabbit thread resolution state failed", exc, repo=repo, number=number)
        return {}


def _pr_lock(key):
    with _LOCK:
        lock = _PR_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _PR_LOCKS[key] = lock
        return lock


def sync_pr(repo, number, sha="", base="", base_sha="", force=False):
    if not PR or repo not in PR.REPOS:
        return {"synced": False, "count": 0, "changed": False}
    key = (repo, int(number))
    with _pr_lock(key):
        return _sync_pr_locked(repo, number, sha=sha, base=base, base_sha=base_sha, force=force)


def _sync_pr_locked(repo, number, sha="", base="", base_sha="", force=False):
    now = time.time()
    key = (repo, int(number))
    if not force:
        with _LOCK:
            hit = _SYNCED.get(key)
            if hit and now - hit[0] < TTL and (not sha or hit[1] == sha):
                return {"synced": False, "cached": True, "count": hit[2], "changed": False}
    raw_comments = [c for c in PR.gh_pages(f"/repos/{repo}/pulls/{number}/comments") if isinstance(c, dict)]
    items = [p for c in raw_comments if (p := parse_comment(c)) is not None]
    raw_reviews = [r for r in PR.gh_pages(f"/repos/{repo}/pulls/{number}/reviews") if isinstance(r, dict)]
    cr_reviews = [r for r in raw_reviews if is_bot((r.get("user") or {}).get("login"))]
    latest_review = cr_reviews[-1] if cr_reviews else None
    if not items and latest_review is None:
        with _LOCK:
            _SYNCED[key] = (time.time(), sha, 0)
        return {"synced": True, "count": 0, "changed": False}

    effective_sha = sha or (latest_review.get("commit_id") if latest_review else "") or (items[-1]["sha"] if items else "")
    if effective_sha and not (effective_sha.isascii() and effective_sha.isalnum()):
        effective_sha = ""
    review_url = str((latest_review or {}).get("html_url") or (items[0]["url"] if items else ""))
    finished = max([_parse_iso((latest_review or {}).get("submitted_at"))] + [i["at"] for i in items]) if items or latest_review else int(now)

    resolved_map = _thread_resolved_map(repo, int(number)) if items else {}
    for item in items:
        gh_resolved = bool((resolved_map.get(item.get("github_id")) or (None, False))[1])
        item["resolved"] = bool(item["addressed"] or gh_resolved)
        item["resolved_note"] = "Addressed in commit (CodeRabbit)" if item["addressed"] else "Resolved on GitHub (CodeRabbit)"

    changed = False
    with PR.FILE_LOCK:
        store = findings.load(repo, number, MODEL)
        by_cr = {f.get("cr_id"): f for f in store["findings"] if f.get("cr_id")}
        for item in items:
            existing = by_cr.get(item["cr_id"])
            if existing is not None:
                for field in ("line", "url", "detail", "severity", "kind", "title"):
                    if item.get(field) and existing.get(field) != item[field]:
                        existing[field] = item[field]
                        changed = True
                if item["resolved"] and existing.get("status") in ("open", "partial"):
                    existing["status"] = "resolved"
                    existing["note"] = item["resolved_note"]
                    existing["fixed"] = {"sha": effective_sha, "at": item["at"], "by": MODEL}
                    existing.setdefault("history", []).append({"status": "resolved", "sha": effective_sha, "at": item["at"]})
                    changed = True
                elif (not item["resolved"] and item.get("github_id") in resolved_map
                      and existing.get("status") == "resolved"
                      and (existing.get("fixed") or {}).get("by") == MODEL
                      and existing.get("note") == "Resolved on GitHub (CodeRabbit)"):
                    existing["status"] = "open"
                    existing.pop("fixed", None)
                    existing.pop("note", None)
                    existing.setdefault("history", []).append({"status": "open", "sha": effective_sha, "at": int(now)})
                    changed = True
            else:
                fid = f"F{store['next']}"
                store["next"] += 1
                hist = [{"status": "open", "sha": item["sha"] or effective_sha, "at": item.get("created_at") or item["at"]}]
                rec = {
                    "id": fid,
                    "path": item["path"],
                    "line": item["line"],
                    "severity": item["severity"],
                    "kind": item["kind"],
                    "title": item["title"],
                    "status": "resolved" if item["resolved"] else "open",
                    "raised": item["sha"] or effective_sha,
                    "history": hist,
                    "cr_id": item["cr_id"],
                    "url": item["url"],
                    "detail": item["detail"],
                    "source": MODEL,
                }
                if item["resolved"]:
                    rec["note"] = item["resolved_note"]
                    rec["fixed"] = {"sha": effective_sha, "at": item["at"], "by": MODEL}
                    hist.append({"status": "resolved", "sha": effective_sha, "at": item["at"]})
                store["findings"].append(rec)
                by_cr[item["cr_id"]] = rec
                changed = True

        if changed or (items and not findings.path_for(repo, number, MODEL).exists()):
            if not store["rounds"] or store["rounds"][-1].get("sha") != effective_sha:
                store["rounds"].append({"sha": effective_sha, "at": finished, "external": True})
            findings.save(repo, number, MODEL, store)
            changed = True

        snapshot = findings.snapshot_in(repo, number, MODEL, store)

    if effective_sha:
        text = _render_markdown(items, review_url)
        prev = PR.load_review(repo, number, effective_sha, MODEL)
        if not prev or prev.get("text") != text or prev.get("findings") != snapshot or changed:
            payload = {
                "repo": repo,
                "number": int(number),
                "sha": effective_sha,
                "model": MODEL,
                "external": True,
                "state": "done",
                "started": finished,
                "finished": finished,
                "text": text,
                "findings": snapshot,
                "findings_listed": True,
                "truncated": False,
                "repo_access": True,
                "base": base,
                "base_sha": base_sha,
            }
            if review_url:
                payload["posted"] = {"url": review_url, "at": finished}
            PR.save_review(repo, number, effective_sha, MODEL, payload)
            changed = True

    with _LOCK:
        _SYNCED[key] = (time.time(), effective_sha, len(items))
    return {"synced": True, "count": len(items), "changed": changed, "sha": effective_sha}


def sync_pr_async(repo, number, sha="", base="", base_sha="", force=True):
    key = (repo, int(number))
    with _LOCK:
        if key in _IN_FLIGHT:
            return False
        _IN_FLIGHT.add(key)

    def run():
        try:
            res = sync_pr(repo, number, sha=sha, base=base, base_sha=base_sha, force=force)
            if res.get("changed") and PR:
                with PR.ENRICH_DATA_LOCK:
                    PR.ENRICHED["key"] = None
                if hasattr(PR, "ready"):
                    PR.ready.soon(repo, number)
        except Exception as exc:
            errorlog.report("github", "Syncing CodeRabbit comments failed", exc, repo=repo, number=number)
        finally:
            with _LOCK:
                _IN_FLIGHT.discard(key)

    threading.Thread(target=run, daemon=True, name=f"coderabbit-sync-{number}").start()
    return True


def sync_open_prs(rows=None, repo=None, force=False, limit=60):
    if rows is None:
        rows = list(PR.PRS.get("data") or [])
    if repo:
        rows = [r for r in rows if r.get("repo") == repo]
    total = len(rows)
    if not total:
        return {"synced": 0, "updated": 0, "findings": 0, "errors": []}
    with _LOCK:
        start = _CURSOR["pos"] % total
        ordered = rows[start:] + rows[:start]
        _CURSOR["pos"] = (start + min(limit, total)) % total
    synced, updated, total_findings, errors = 0, 0, 0, []
    for r in ordered:
        if synced >= limit:
            break
        try:
            res = sync_pr(r["repo"], r["number"], sha=r.get("sha") or "", base=r.get("base") or "", base_sha=r.get("base_sha") or "", force=force)
            if res.get("synced"):
                synced += 1
            if res.get("changed"):
                updated += 1
                if PR and hasattr(PR, "ready"):
                    PR.ready.soon(r["repo"], r["number"])
            total_findings += int(res.get("count") or 0)
        except Exception as exc:
            errors.append(f"{r.get('repo')}#{r.get('number')}: {errorlog.scrub(str(exc))[:120]}")
    if updated and PR:
        with PR.ENRICH_DATA_LOCK:
            PR.ENRICHED["key"] = None
    return {"synced": synced, "updated": updated, "findings": total_findings, "errors": errors[:10]}


def handle_sync(body):
    repo = body.get("repo")
    number = body.get("number")
    if repo is not None and repo not in PR.REPOS:
        raise ValueError("bad request")
    if number is not None:
        if not repo or not isinstance(number, int) or isinstance(number, bool):
            raise ValueError("bad request")
        raw_sha = body.get("sha")
        if raw_sha is not None and (not isinstance(raw_sha, str) or not (raw_sha.isascii() and raw_sha.isalnum())):
            raise ValueError("bad request")
        rows = [r for r in (PR.PRS.get("data") or []) if r.get("repo") == repo and r.get("number") == number]
        row = rows[0] if rows else {}
        res = sync_pr(repo, number, sha=row.get("sha") or (raw_sha or ""), base=row.get("base") or "", base_sha=row.get("base_sha") or "", force=True)
        if res.get("changed"):
            with PR.ENRICH_DATA_LOCK:
                PR.ENRICHED["key"] = None
            if hasattr(PR, "ready"):
                PR.ready.soon(repo, number)
        return 200, res
    return 200, sync_open_prs(repo=repo, force=bool(body.get("force", True)))


def start():
    def loop():
        time.sleep(20)
        while True:
            try:
                if PR and PR.configured().get("github"):
                    rows = list(PR.PRS.get("data") or [])
                    if rows:
                        with pacing.automated():
                            sync_open_prs(rows=rows, force=False, limit=120)
            except Exception as exc:
                errorlog.report("automation", "Periodic CodeRabbit sync failed", exc)
            time.sleep(TTL)

    threading.Thread(target=loop, daemon=True, name="coderabbit-sync-loop").start()


POST_ROUTES = {"/review/api/coderabbit/sync": handle_sync}
