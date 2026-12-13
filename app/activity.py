"""Who last changed a pull request: the developer's newest commit, kept apart from our reviewer's comments.

GitHub's updated_at also moves when the reviewer posts, so the dashboard cannot tell a push from a review by it. The head commit's
committer date and login only change when a developer adds, amends or rebases commits. The answer for a commit never changes, so it is
fetched once per head commit and kept.

pr_review sets PR to itself when it is loaded (it runs as __main__, so this module cannot import it).
"""
import json
import time

import errorlog

PR = None
HEADS = {}
FAILED = {}
RETRY_SECONDS = 300


def head_commit(repo, sha):
    """{"pushed": ISO time of the head commit, "pushed_by": GitHub login or name} for one commit, or {} when GitHub did not answer."""
    key = (repo, sha)
    if key not in HEADS:
        try:
            data = json.loads(PR.gh(f"/repos/{repo}/commits/{sha}"))
            commit = data.get("commit") or {}
            when = (commit.get("committer") or {}).get("date") or (commit.get("author") or {}).get("date")
            who = (data.get("author") or {}).get("login") or (commit.get("author") or {}).get("name")
        except Exception as exc:
            FAILED[key] = time.time()
            PR.trim(FAILED)
            errorlog.report("github", "Loading the newest commit failed", exc, repo=repo, sha=sha)
            return {}
        if not when:
            FAILED[key] = time.time()
            PR.trim(FAILED)
            return {}
        HEADS[key] = {"pushed": when, "pushed_by": who}
        PR.trim(HEADS)
    return HEADS[key]


def fetch(pr):
    head_commit(pr["repo"], pr["sha"])


def missing(pr):
    """Not known yet, and not tried in the last few minutes: a commit GitHub could not return is not asked for on every refresh."""
    key = (pr["repo"], pr["sha"])
    return key not in HEADS and time.time() - FAILED.get(key, 0) >= RETRY_SECONDS


def fields(pr):
    return HEADS.get((pr["repo"], pr["sha"]), {})
