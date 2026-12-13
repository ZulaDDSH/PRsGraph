"""Who may decide that a finding or a lesson stands: more than being signed in to the dashboard (Handler.post, blocking.apply_replies)."""
import json

import errorlog
import findings
import learning

MAY_NOT_DISMISS = "Only someone with write access to this repository can dismiss its findings."
MAY_NOT_TEACH = "Lessons reach every repository, so only someone with write access to all of them, or the dashboard owner, can change them."
OWN_PULL = "The author of a pull request cannot dismiss its security findings or its legacy review. Ask a teammate or the dashboard owner."
UNREADABLE = "A findings file for this pull request cannot be read, so this dismissal cannot be checked. Ask a teammate or the dashboard owner."


def pr():
    return learning.PR


def security(repo, number, targets):
    """Whether any of these (model, finding id) is a security finding."""
    return any((model, f["id"]) in targets and f.get("kind") == "security" for model, store in findings.load_all(repo, number).items() for f in store["findings"])


def own_pull(login, author):
    return login.lower() == author.lower() and login.lower() not in pr().SETTINGS_OWNERS


def author(repo, number):
    try:
        return json.loads(pr().gh(f"/repos/{repo}/pulls/{number}"))["user"]["login"].lower()
    except Exception as exc:
        errorlog.report("github", "Reading a pull request's author failed", exc, repo=repo, number=number)
        return None


def refusal(path, body):
    """Why the signed-in body["_user"] may not make this dashboard request, or None. Requests the route rejects anyway get None."""
    import blocking
    user = str(body.get("_user") or "").strip().lower()
    if user in pr().SETTINGS_OWNERS:
        return None
    if path == "/review/api/learning" or (path == "/review/api/feedback" and body.get("teach") is True):
        repos = pr().REPOS
        return None if user and repos and all(blocking.authorized(r, user) for r in repos) else MAY_NOT_TEACH
    dismissal = path == "/review/api/finding" and body.get("status") == "dismissed" and body.get("preview") is not True
    if not (dismissal or path == "/review/api/legacy-dismiss"):
        return None
    repo, number = body.get("repo"), body.get("number")
    if repo not in pr().REPOS or not isinstance(number, int) or isinstance(number, bool):
        return None
    if not user or not blocking.authorized(repo, user):
        return MAY_NOT_DISMISS
    wrote = author(repo, number)
    if wrote is not None and not own_pull(user, wrote):
        return None
    if dismissal:
        similar = body.get("similar") if isinstance(body.get("similar"), list) else []
        targets = {(body.get("model"), body.get("id"))} | {(c.get("model"), c.get("id")) for c in similar if isinstance(c, dict)}
        try:
            if not security(repo, number, targets):
                return None
        except findings.Unreadable:
            return UNREADABLE
    return OWN_PULL
