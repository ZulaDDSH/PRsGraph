"""A checkbox for every finding in a posted review comment, ticked by the review bot once the fix is confirmed in the code.

Each review comment ends with a "Findings checklist": one `- [ ] **A-F3** ...` line per finding the reviewer tracks. The box is ticked
(`- [x]`) only when the finding's status in the findings store is resolved, which a review sets after it opened the code and saw the fix. After
every posted review, `sync` rewrites the boxes of all of the reviewer's earlier comments on the pull request to match the store, so an old
comment shows what has been fixed since. Dismissed findings are left out of new lists and keep whatever box they had. The inline suggestion
comments carry their own "Fixed" box (suggestions.FIXED_OPEN), ticked by review_threads.reconcile (and unticked when the finding is reopened).

READ_ALL goes into every review prompt: the reviewer must read every earlier comment and check each issue in the code.

pr_review sets PR to itself when it is loaded.
"""
import re
import threading

import errorlog
import findings
import review_comments
from comment_format import REVIEWER

PR = None
SYNC_LOCKS = {}
SYNC_LOCKS_LOCK = threading.Lock()
LINE_RE = re.compile(r"^- \[[ x]\] \*\*([A-Z?]-F" + findings.ID_DIGITS + r")\*\*", re.M)
HEADING = "### Findings checklist"
READ_ALL = (
    " Read every comment on this pull request before you judge it: the earlier reviews of every reviewer, the inline threads with their replies and the "
    "people's comments, as far as <earlier_discussion> shows them (it names what it leaves out or could not read; never assume that anything missing "
    "from it was checked, and say in the review when you could not see all of the discussion). For every issue any of them raised, open the code and decide whether it is really fixed now. A "
    "reply or a commit message that says it is fixed is not proof: you need to see the fix in the code. Mark an earlier finding of yours resolved only "
    "when you saw the fix, and keep it open or partial otherwise; the app ticks its checkbox only for resolved. When an issue raised by another "
    "reviewer or a person is still not fixed and the code confirms it, include it as a numbered finding and in the findings JSON, unless it is "
    "already one of your earlier findings. Avoid raising the same issue twice in this review."
)


def tag(model, finding):
    return f"{REVIEWER.get(model) or model}-{finding['id']}"


def box(finding):
    return "x" if finding.get("status") == "resolved" and (finding.get("history") or [{}])[-1].get("evidence") != "diff" else " "


def line(model, finding, sanitize, mark=None):
    """The checklist line of one finding; `mark` ("x" or " ") overrides the box the store gives."""
    where = f"`{finding['path']}" + (f":{finding['line']}" if finding.get("line") else "") + "`"
    ex = finding.get("explained") if finding.get("status") in ("open", "partial") and isinstance(finding.get("explained"), dict) else None
    who, said = sanitize(str((ex or {}).get("by") or "the team")), "disproval" if findings.disproved(finding) else "explanation"
    note = "" if not ex else (f" — {'**Disproved**' if said == 'disproval' else 'Explained'} by {who}" if findings.settled(finding)
                              else f" — the check of the {said} by {who} gave no answer" if (ex.get("check") or {}).get("verdict") == "failed"
                              else f" — {said} by {who} waiting for its check")
    return f"- [{mark or box(finding)}] **{tag(model, finding)}** ({finding.get('severity') or 'medium'}) {sanitize(finding['title'])} ({where}){note}"


def section(store, model, sanitize):
    """The checklist for the comment of a review: every finding the reviewer tracks that was not dismissed."""
    rows = [line(model, f, sanitize) for f in store["findings"] if f.get("status") not in ("dismissed", "held")]
    if not rows:
        return ""
    return HEADING + "\n_The review bot ticks a box once it has checked in the code that the problem is fixed._\n" + "\n".join(rows)


def retick(body, model, store):
    """`body` with every checklist box set from the store (resolved: ticked, otherwise empty). Lines of other reviewers or findings that are not in
    the store are left as they are."""
    state = {tag(model, f): box(f) for f in store["findings"]}

    def fix(match):
        mark = state.get(match.group(1))
        return match.group(0) if mark is None else f"- [{mark}] **{match.group(1)}**"

    return LINE_RE.sub(fix, body)


def sync(repo, number, model):
    with PR.POST_LOCK:
        return sync_locked(repo, number, model)


def sync_locked(repo, number, model):
    """Tick the boxes in the reviewer's comments on the pull request that its findings store now shows as fixed. Errors are logged, never raised:
    the review is already posted."""
    try:
        store = findings.load(repo, number, model)
        for comment in review_comments.own_comments(repo, number, model):
            if PR.board.stubbed(comment["body"]):
                continue
            body = retick(comment["body"], model, store)
            if body != comment["body"]:
                PR.gh_write("PATCH", f"/repos/{repo}/issues/comments/{comment['id']}", {"body": body}, **PR.legacy_kw(comment.get("login")))
        if PR.load_settings()["comment_style"] == "board" and PR.configured()["github"]:
            PR.board.publish(repo, number, create=False)
        return True
    except Exception as exc:
        errorlog.report("github", "Updating the findings checklist failed", exc, repo=repo, number=number, model=model)
        return False


def sync_lock(repo, number, model):
    with SYNC_LOCKS_LOCK:
        return SYNC_LOCKS.setdefault((repo, number, model), threading.RLock())


def pending_path(repo, number, model):
    return PR.repos.folder(PR.DATA / "finding-sync-pending", repo) / f"{number}-{model}.json"


def mark_pending(repo, number, model):
    PR.write_json(pending_path(repo, number, model), {"repo": repo, "number": number, "model": model})


def retry_one(repo, number, model):
    import review_threads
    with PR.POST_LOCK, sync_lock(repo, number, model):
        path = pending_path(repo, number, model)
        if not path.exists():
            return True
        if repo not in PR.REPOS:
            return False
        if not sync(repo, number, model):
            return False
        if not review_threads.reconcile(repo, number, model, strict=True):
            return False
        path.unlink(missing_ok=True)
        return True


def retry_pending():
    base = PR.DATA / "finding-sync-pending"
    for path in base.glob("*/*.json") if base.is_dir() else ():
        try:
            entry = PR.read_json(path)
            if (not entry or not isinstance(entry.get("repo"), str) or not isinstance(entry.get("number"), int) or isinstance(entry.get("number"), bool)
                    or not isinstance(entry.get("model"), str) or path != pending_path(entry["repo"], entry["number"], entry["model"])):
                raise ValueError("pending finding synchronization cannot be read")
            if entry["repo"] in PR.REPOS:
                retry_one(entry["repo"], entry["number"], entry["model"])
        except Exception as exc:
            errorlog.report("github", "Retrying finding synchronization failed", exc)
