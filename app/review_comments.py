"""Where a finished review goes on the pull request. Every review gets a comment of its own, so earlier reviews stay exactly as they were
posted; a review of a newer commit says which review it follows and links to it. Updating one comment per reviewer is an opt-in setting."""
import json
import re

from comment_format import slot_marker
from prose import HELD_LINE

PR = None
DISPROVAL = "<!-- pr-review-disproval"
COMMIT_RE = re.compile(r"_Commit `([0-9a-f]{7,40})`")
URL_RE = re.compile(r"https://[A-Za-z0-9.-]+/[A-Za-z0-9._~/-]+(?:#[A-Za-z0-9_-]+)?")


def bot_comments(repo, number):
    """Every conversation comment of this server (the app's bot, or the personal account it replaced), oldest first, as {"id", "login", "url", "body", "sha", "at"} (sha is the 7+ character commit in
    the heading, or "" when it has none; at is GitHub's created_at). Disproval comments and what the personal account wrote without a server marker are a person's, not the server's."""
    out = []
    for item in PR.gh_pages(f"/repos/{repo}/issues/{number}/comments"):
        login = ((item.get("user") or {}).get("login") or "").lower()
        if not PR.is_mine(login):
            continue
        body = item.get("body") or ""
        if body.startswith(DISPROVAL) or (login == PR.legacy_login() and not body.startswith("<!-- pr-review")):
            continue
        found = COMMIT_RE.search(body)
        out.append({"id": item["id"], "login": login, "url": item.get("html_url") or "", "body": body, "sha": found.group(1) if found else "", "at": item.get("created_at") or ""})
    return out


def own_comments(repo, number, model):
    """The token account's review comments for this reviewer, oldest first, as {"id", "url", "body", "sha"} (sha is the 7+ character commit in
    the heading, or "" when it has none). Comments from before reviewers had their own marker count for every reviewer when it has none."""
    rows = bot_comments(repo, number)
    return [c for c in rows if c["body"].startswith(slot_marker(model))] or [c for c in rows if c["body"].startswith(PR.MARKER)]


def same_commit(a, b):
    return bool(a and b) and (a.startswith(b) or b.startswith(a))


def previous(comments, sha, since=None):
    """The posted review this one follows: the newest comment on `since` when the review is a follow-up of that commit, otherwise the newest
    comment on any other commit. None when there is none."""
    others = [c for c in comments if c["sha"] and not same_commit(c["sha"], sha)]
    if since:
        others = [c for c in others if same_commit(c["sha"], since)]
    return others[-1] if others else None


def link(url):
    """A comment link GitHub returned, or "" when it does not look like one (it goes into the comment unsanitized)."""
    return url if URL_RE.fullmatch(url or "") else ""


def context(sha, followup, prev):
    """What the heading says about earlier reviews: {"followup": bool, "since": short sha or "", "url": link or ""}, or None for a first review."""
    since = (followup or {}).get("since") or ""
    if not since and not prev:
        return None
    base = since or prev["sha"]
    return {"followup": bool(since), "since": base[:7], "url": link(prev["url"]) if prev else ""}


def push(repo, number, sha, model, build, followup=None):
    """Post the review comment and return its URL. `build(context)` returns the body. By default this always adds a new comment and never
    edits an earlier one; a retry whose body is the same as the newest comment's reuses that comment instead of posting it twice. With the
    edit_comment_in_place setting on, the reviewer's newest comment is updated instead, and so is a held-review notice of the same commit."""
    comments = own_comments(repo, number, model)
    notice = bool(comments) and same_commit(comments[-1]["sha"], sha) and HELD_LINE in comments[-1]["body"]
    in_place = bool(comments) and (notice or PR.load_settings()["edit_comment_in_place"])
    prev = previous(comments[:-1] if in_place else comments, sha, (followup or {}).get("since"))
    head = context(sha, followup, prev)
    body = build(dict(head, replaced=True) if in_place and head else head)
    if in_place:
        return json.loads(PR.gh_write("PATCH", f"/repos/{repo}/issues/comments/{comments[-1]['id']}", {"body": body}, **PR.legacy_kw(comments[-1].get("login"))))["html_url"]
    if comments and comments[-1]["body"].strip() == body.strip():
        return comments[-1]["url"]
    return json.loads(PR.gh_write("POST", f"/repos/{repo}/issues/{number}/comments", {"body": body}))["html_url"]
