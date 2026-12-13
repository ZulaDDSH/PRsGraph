"""When is a new review needed? Compare the commit a pull request was last reviewed at with its head now, and mark review comments that no longer match.

pr_review sets PR to itself when it is loaded (it runs as __main__, so this module cannot import it).
"""
import json
import re
import time
import urllib.error

import history

PR = None
COMPARE = {}
GONE = {"commits": None, "files": None, "rewritten": False}
MISSING = {}
MISSING_SECONDS = 3600
OUTDATED_NOTE = "> **Outdated:** commits were pushed after this review, so it may no longer match the code. Run a new review for current findings."
STATUS = "pr-review/reviewed"


def usable(review):
    return review.get("state") == "done" and not review.get("superseded") and not review.get("external")


def reviewed_before(repo, number, sha):
    """Finished reviews of this pull request at other commits: [(sha12, model, data)], newest first."""
    folder = PR.repos.folder(PR.DATA / "reviews", repo)
    out = []
    for path in PR.repos.glob(folder, f"{number}-*.json") if folder.is_dir() else []:
        match, data = history.NAME_RE["reviews"].match(path.name), PR.read_json(path)
        if match and data and data.get("state") == "done" and not data.get("external") and match.group(2) != sha[:12]:
            out.append((match.group(2), data.get("model") or match.group(3) or "sonnet", data))
    return sorted(out, key=lambda r: r[2].get("finished") or 0, reverse=True)


def overtake(repo, number, sha, began):
    """Reviews of other commits begun before `began`, when findings changed on the evidence of `sha`, stop standing for their commit."""
    for old, model, data in reviewed_before(repo, number, sha):
        if not data.get("superseded") and (data.get("started") or 0) < began:
            PR.update_review(repo, number, old, model, superseded=True)


def overtaken(repo, number, sha, began):
    """Whether any reviewer's findings changed for another commit after `began`, when a review of `sha` started."""
    for model in PR.findings.stored_models(repo, number):
        try:
            store = PR.findings.load(repo, number, model)
        except PR.findings.Unreadable:
            continue
        changes = [(r.get("sha"), r.get("began") or r.get("at")) for r in store["rounds"]]
        changes += [(f["fixed"].get("sha"), f["fixed"].get("at")) for f in store["findings"] if f.get("fixed")]
        if any((other or "")[:12] != sha[:12] and (at or 0) > began for other, at in changes):
            return True
    return False


def compare(repo, old, new):
    """Commits and files changed between the reviewed commit and the head. Cached: the answer for a pair of commits never changes."""
    key = (repo, old, new)
    if key not in COMPARE:
        try:
            data = json.loads(PR.gh(f"/repos/{repo}/compare/{old}...{new}"))
            files = data.get("files")
            if not isinstance(files, list) or any(not isinstance(file, dict) for file in files):
                return GONE
            COMPARE[key] = {"commits": data.get("ahead_by"), "files": len(files), "files_partial": len(files) >= 300, "rewritten": data.get("status") in ("diverged", "behind")}
            PR.trim(COMPARE)
        except Exception:
            return GONE
    return COMPARE[key]


def matches_base(row, review):
    return not row.get("base_sha") or (review.get("base") == row.get("base") and review.get("base_sha") == row["base_sha"])


def stands(row, review):
    """Whether a finished review of the head still counts as its review: same base. A review started while CI ran counts too."""
    return matches_base(row, review)


def replaced(reviews, complete):
    """The reviews to judge a commit by: an incomplete review is left out when a complete review of the same commit finished strictly after it."""
    last = max((r.get("finished") or 0 for r in reviews if complete(r)), default=None)
    return [r for r in reviews if complete(r) or last is None or (r.get("finished") or 0) >= last]


def head_reviews(row):
    return [d for _, d in PR.stored_files(row["repo"], row["number"], row["sha"]).values() if usable(d)]


def lookup(row):
    """(state, earlier reviews) of the head from the stored reviews only, with no GitHub call."""
    current = head_reviews(row)
    if any(stands(row, d) for d in current):
        return "current", []
    if current:
        return "stale", []
    earlier = reviewed_before(row["repo"], row["number"], row["sha"])
    before = [r for r in earlier if usable(r[2])] or earlier
    dropped = any(d.get("state") == "done" and not d.get("external") for _, d in PR.stored_files(row["repo"], row["number"], row["sha"]).values())
    return ("stale" if before or dropped else "never"), before


def info(row, cached=False):
    """Is the newest commit of this pull request reviewed? state is current, stale (reviewed at an older commit) or never."""
    state, before = lookup(row)
    if state != "stale":
        return {"state": state}
    if not before:
        gone = {"state": "stale", "commits": None, "files": None}
        return dict(gone, rewritten=False, **{"base_changed" if head_reviews(row) else "superseded": True})
    old, model, data = before[0]
    cmp_data = COMPARE.get((row["repo"], old, row["sha"]), GONE) if cached else compare(row["repo"], old, row["sha"])
    return dict(cmp_data, state="stale", reviewed_sha=old[:7], reviewed_at=data.get("finished"), model=model)


def status_for(row):
    """(state, description) of the pr-review/reviewed commit status."""
    fresh = row.get("fresh") or {}
    if fresh.get("state") == "current":
        return "success", "Reviewed at this commit"
    if fresh.get("state") == "stale":
        if fresh.get("superseded"):
            return "pending", "Needs a new review: the review of this commit was overtaken by newer findings"
        if fresh.get("base_changed"):
            return "pending", "Needs a new review: the base branch changed since the review of this commit"
        n = fresh.get("commits")
        return "pending", "Needs a new review: " + (f"{n} new commit{'s' if n != 1 else ''} since the last review" if n else "the branch changed since the last review")
    return "pending", "Not reviewed yet"


def commit_line(body, sha):
    """The line of a posted review that names its commit: _Commit `abc1234`_ in a first review, and the longer form of a follow-up or of a review
    that links an earlier one (_Commit `abc1234`: changes since ..._). The line, with its newline, or None when the comment has none."""
    found = re.search(r"^_Commit `" + re.escape(sha[:7]) + r"`(?:[:.][^\n]*)?_\n", body, re.M)
    return found.group(0) if found else None


def archived_before(repo, number, sha):
    folder = PR.repos.folder(PR.DATA / "history", repo)
    out = []
    for path in folder.glob(f"{number}-*.json") if folder.is_dir() else []:
        match, data = history.NAME_RE["history"].match(path.name), PR.read_json(path)
        if match and data and data.get("state") == "done" and not data.get("external") and match.group(2) != sha[:12]:
            out.append((match.group(2), data.get("model") or match.group(3), data, path))
    return out


def mark_archived(path, url):
    with PR.FILE_LOCK:
        data = PR.read_json(path)
        if data and (data.get("posted") or {}).get("url") == url:
            PR.write_json(path, dict(data, outdated=True))


def mark_outdated(row):
    with PR.POST_LOCK:
        return mark_outdated_locked(row)


def mark_outdated_locked(row):
    """Add a note to our own posted review comments that still show an older commit. Each old review is handled once.
    Skipped while a review of this pull request is queued or running: its post edits the same comment."""
    with PR.RUN_LOCK:
        if any(key[:2] == (row["repo"], row["number"]) for key in PR.RUNNING):
            return
    seen = set()
    reviews = [(old, model, data, None) for old, model, data in reviewed_before(row["repo"], row["number"], row["sha"])]
    reviews += archived_before(row["repo"], row["number"], row["sha"])
    for old, model, data, archived in reviews:
        url = (data.get("posted") or {}).get("url") or ""
        found = re.search(r"issuecomment-(\d+)", (data.get("posted") or {}).get("url") or "")
        if data.get("outdated") or not found:
            continue
        path = f"/repos/{row['repo']}/issues/comments/{found.group(1)}"
        if url in seen:
            if archived:
                mark_archived(archived, url)
            else:
                PR.update_review(row["repo"], row["number"], old, model, outdated=True)
            continue
        if time.time() - MISSING.get(path, 0) < MISSING_SECONDS:
            continue
        try:
            comment = json.loads(PR.gh(path))
        except urllib.error.HTTPError as exc:
            if exc.code != 404:
                raise
            MISSING[path] = time.time()
            PR.trim(MISSING)
            continue
        body, login = comment.get("body") or "", (comment.get("user") or {}).get("login", "")
        mine = PR.is_mine(login)
        line = commit_line(body, old)
        if mine and OUTDATED_NOTE not in body and line is None and not re.search(r"^_Commit `[0-9a-f]{7,40}`", body, re.M):
            continue
        if mine and OUTDATED_NOTE not in body and line is not None:
            PR.gh_write("PATCH", path, {"body": body.replace(line, line + "\n" + OUTDATED_NOTE + "\n", 1)}, **PR.legacy_kw(login))
        seen.add(url)
        if archived:
            mark_archived(archived, url)
        else:
            PR.update_review(row["repo"], row["number"], old, model, outdated=True)
