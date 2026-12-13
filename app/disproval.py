"""Disprove, dismiss or mark fixed one finding, from the buttons on the dashboard's review page, the MCP server or POST /review/api/disprove, and the
scoped learnings a disproval leaves behind. Each finding on the GitHub summary comment links to its place on that page (review_link). The learnings reach the reviewer twice: as guidance in the prompt (learning.guidance) and as a filter that holds back new
findings matching a learning before they are posted (screen, called by reviewer.job)."""
import base64
import os
import json
import re
import time
import urllib.parse

import errorlog
import findings
import learning

PR = None
ACTIONS = ("dismiss", "teach", "resolve")
SCOPES = ("pr", "repo", "org")
DEFAULT_SCOPE = "repo"
REASON_MIN = 8
REASON_MAX = 600
SNIPPET_CONTEXT = 3
SNIPPET_MAX = 1500
FILE_MAX = 400_000
TITLE_MAX = 120
AGENT_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,60}$")
NEEDS_OWNER = "Only the dashboard owner can approve this learning: it applies to every repository, an agent made it, or it hides a security, correctness, high severity or one-off fix finding."
AGENT_APPROVAL = "An agent token cannot approve a learning that waits for the owner; the owner approves it on the Learning page."


def owner(user):
    return PR.can_change_settings(user)


def clean_reason(value):
    reason = " ".join(str(value or "").split())
    if len(reason) < REASON_MIN:
        raise ValueError(f"a disproval needs a reason of at least {REASON_MIN} characters")
    if len(reason) > REASON_MAX:
        raise ValueError(f"a disproval reason is at most {REASON_MAX} characters")
    if PR.leaks_secret(reason):
        raise ValueError("the reason looks like it holds a secret, so it was not saved")
    return reason


def default_glob(path):
    path = str(path or "").strip().lstrip("/")
    if not path:
        return ""
    folder = path.rsplit("/", 1)[0] if "/" in path else ""
    return f"{folder}/**" if folder else path


def clean_glob(value, path):
    glob = default_glob(path) if value is None else str(value).strip()
    if glob in ("", "**", "*"):
        return []
    return learning.clean_paths([glob])


def finding_of(repo, number, model, fid):
    found = next((f for f in findings.load(repo, number, model)["findings"] if f["id"] == fid), None)
    if found is None:
        raise ValueError("no such finding")
    return found


def tag(model, fid):
    import blocking
    return blocking.tag(model, fid)


def check_request(body):
    """The checked request: (repo, number, model, fid, action, user, agent). Agents may only teach; a person must be allowed to explain findings on
    the repository (blocking.authorized)."""
    import blocking
    repo, number, model, fid, action = (body.get(k) for k in ("repo", "number", "model", "id", "action"))
    if (repo not in PR.REPOS or not isinstance(number, int) or isinstance(number, bool) or number < 1 or not findings.ID_RE.match(str(fid))
            or action not in ACTIONS or not (model in PR.MODELS or model in findings.stored_models(repo, number))):
        raise ValueError("bad request: needs a reviewed repository, a pull request number, the reviewer, a finding id such as F1 and an action "
                         "(dismiss, teach or resolve)")
    user = str(body.get("_user") or "").strip().lower()[:80]
    agent = body.get("agent")
    if agent is not None:
        if not isinstance(agent, str) or not AGENT_RE.fullmatch(agent):
            raise ValueError("bad agent name")
        if action not in ("teach", "resolve"):
            raise ValueError("agents may only disprove with a reason or request a server-side fix check (resolve); a person dismisses findings")
    elif not blocking.LOGIN_RE.fullmatch(user) or not (owner(user) or blocking.authorized(repo, user)):
        raise ValueError("only people who may explain findings on this repository (write access, or a dashboard user) can do this")
    return repo, number, model, fid, action, user, agent


def act(body):
    """One action on one finding. Returns a dict with a note for the person or agent who asked."""
    repo, number, model, fid, action, user, agent = check_request(body)
    via = str(body.get("via") or "api")[:20]
    found = finding_of(repo, number, model, fid)
    name = tag(model, fid)
    if action == "dismiss":
        return dismiss(repo, number, model, fid, found, name, user, body.get("reason"))
    if action == "resolve":
        return resolve(repo, number, model, fid, found, name, user)
    return teach(repo, number, model, found, name, user, agent, via, body)


def dismiss(repo, number, model, fid, found, name, user, reason):
    if found.get("status") == "dismissed":
        return {"action": "dismiss", "finding": name, "status": "dismissed", "note": f"{name} was already dismissed."}
    reason = " ".join(str(reason or "").split())[:300] or "False positive (one-off)"
    request = {"repo": repo, "number": number, "model": model, "id": fid, "status": "dismissed", "reason": reason, "one_off": True, "_user": user}
    refused = PR.access.refusal("/review/api/finding", request)
    if refused:
        raise ValueError(refused)
    PR.handle_finding(request)
    return {"action": "dismiss", "finding": name, "status": "dismissed",
            "note": f"{name} is dismissed on this pull request only. Nothing was learned; disprove it with a reason to teach the reviewer."}


def resolve(repo, number, model, fid, found, name, user):
    """A person says the finding is fixed. Text never closes a finding (findings.apply), so this asks the fix check to confirm it at the head
    commit; it ticks the finding only when the code shows the fix."""
    import fixcheck
    if found.get("status") in ("resolved", "dismissed") and not PR.ready.unfixed(found) or findings.settled(found):
        return {"action": "resolve", "finding": name, "status": found.get("status"), "note": f"{name} is already {found.get('status')}."}
    if not fixcheck.active():
        raise ValueError("the fix check runs only with the board comment style and GitHub set up; push the fix and run a review instead")
    head = fixcheck.current_head(repo, number)
    if not head:
        raise ValueError("GitHub did not say which commit the pull request points at")
    now = int(time.time())
    with PR.FILE_LOCK:
        store = findings.load(repo, number, model)
        f = next((x for x in store["findings"] if x["id"] == fid), None)
        if f is not None:
            f["resolve_requested"] = head
            f["history"] = (f.get("history") or [])[-19:] + [{"sha": head, "status": f["status"], "at": now,
                                                             "note": f"{user} says this is fixed; the fix check confirms it against the code"}]
            findings.save(repo, number, model, store)
    prior = fixcheck.state(repo, number)
    if found.get("status") != "resolved" and prior.get("sha") == head and not (prior.get("failures") or {}).get(head):
        note = (f"The fix check already looked at commit {head[:7]} and did not confirm a fix for {name}. Push the fix, and the check runs on the "
                "new commit.")
        return {"action": "resolve", "finding": name, "status": found.get("status"), "note": note, "checked": head}
    started = fixcheck.soon(repo, number, head)
    note = (f"Checking {name} against commit {head[:7]} on the server now; it is ticked only when the code shows the fix." if started
            else f"A fix check is already running on this pull request; it covers {name}.")
    return {"action": "resolve", "finding": name, "status": found.get("status"), "note": note, "checking": head}


def snippet(repo, path, line, sha):
    """A few lines of the file around the finding at `sha`, for the learning record. Best effort: None when GitHub does not give it."""
    if not path or not isinstance(line, int) or not sha:
        return None
    try:
        data = json.loads(PR.gh(f"/repos/{repo}/contents/{urllib.parse.quote(path)}?ref={urllib.parse.quote(sha)}"))
        if not isinstance(data, dict) or data.get("encoding") != "base64" or int(data.get("size") or 0) > FILE_MAX:
            return None
        lines = base64.b64decode(data.get("content") or "").decode("utf-8", "replace").splitlines()
    except Exception as exc:
        errorlog.warn("github", "Reading the code around a disproved finding failed", exc, repo=repo)
        return None
    start = max(1, line - SNIPPET_CONTEXT)
    text = "\n".join(lines[start - 1:line + SNIPPET_CONTEXT])[:SNIPPET_MAX]
    if not text.strip() or PR.leaks_secret(text):
        return None
    return {"start": start, "text": errorlog.scrub(text)}


COMMIT_FIX_RE = re.compile(r"^\s*(?:fixed|addressed|resolved|confirmed)\s+in\s+(?:pushed\s+)?commit\b", re.I)


def lesson_text(title, reason, paths, guarded):
    where = f" in {', '.join(paths)}" if paths else ""
    title = re.sub(r'[<>"`]', "'", " ".join(str(title or "").split()))[:TITLE_MAX]
    reason = re.sub(r"[<>]", "", reason)
    if len(reason) > 180:
        reason = reason[:180].rsplit(" ", 1)[0].rstrip(" ,;:") + "…"
    if guarded:
        return (f'A developer disproved a finding like "{title}"{where}: {reason} If the code still shows the problem, '
                f"{learning.GUARDED_TAIL}")[:learning.TEXT_MAX]
    return f'A developer disproved findings like "{title}"{where}: {reason} Do not raise this again there unless the code shows a real bug.'[:learning.TEXT_MAX]


def initial_status(scope, guarded, user, agent):
    """Active at once for a person with write access teaching about one pull request or repository; waiting for the owner when it would reach
    every repository, when an agent made it, or when it would hide a security, correctness or high severity finding."""
    if agent is not None:
        return "candidate"
    if owner(user):
        return "active"
    return "candidate" if scope == "org" or guarded else "active"


def teach(repo, number, model, found, name, user, agent, via, body):
    reason = clean_reason(body.get("reason"))
    scope = body.get("scope") or DEFAULT_SCOPE
    if scope not in SCOPES:
        raise ValueError("scope must be pr, repo or org")
    if COMMIT_FIX_RE.search(reason) and not body.get("scope"):
        scope = "pr"
    paths = clean_glob(body.get("glob"), found.get("path"))
    guarded = learning.protected(found)
    comment = None
    if agent is None and found.get("status") in ("open", "partial") and PR.configured().get("github"):
        _, comment = PR.handle_disproval_comment({"repo": repo, "number": number, "tag": name, "summary": reason, "_user": user})
    status = initial_status(scope, guarded, user, agent)
    who = f"agent:{agent}" if agent else user
    record = {"scope": scope, "repo": repo, "pr": number, "model": model, "finding": found["id"], "title": learning.clean_text(found.get("title"))[:300],
              "severity": found.get("severity"), "kind": found.get("kind") or "other", "path": found.get("path"), "line": found.get("line"),
              "snippet": snippet(repo, found.get("path"), found.get("line"), found.get("raised")), "bot_comment": tag(model, found["id"]),
              "reason": reason, "by": who, "agent": agent, "via": via, "at": int(time.time()), "comment_url": (comment or {}).get("url") or None}
    with PR.FILE_LOCK:
        store = learning.load()
        item = next((i for i in store["items"] if i["source"] == "disproval" and isinstance(i.get("disproval"), dict)
                     and (i["disproval"].get("repo"), i["disproval"].get("pr"), i["disproval"].get("model"), i["disproval"].get("finding"))
                     == (repo, number, model, found["id"])), None)
        if item is None:
            if len(store["items"]) >= learning.MAX_LESSONS and not any(learning.evictable(i) for i in store["items"]):
                raise ValueError(f"the lesson store is full ({learning.MAX_LESSONS}): delete or disable a lesson first")
            item = learning.new_item(store, "", "disproval", status, who, paths, repo=repo)
        item.update(text=lesson_text(found.get("title"), reason, paths, guarded), paths=paths, status=status, finding_kind=found.get("kind") or "other",
                    protected=guarded, disproval=record, approved_by=who if status == "active" else None,
                    approved_at=int(time.time()) if status == "active" else None, disabled_reason=None)
        item["evidence"] = learning.trim_evidence([e for e in item["evidence"] if e.get("signal") != "disproval"] + [
            {"signal": "disproval", "repo": repo, "pr": number, "model": model, "finding": found["id"], "title": record["title"],
             "path": found.get("path"), "user": who, "reason": reason, "at": record["at"]}])
        learning.save(store)
        saved = dict(item)
    waits = "It waits for the owner to approve it on the Learning page." if status == "candidate" else "It is on now."
    posted = " The disproval was posted on the pull request, and the explanation check confirms it against the code." if comment else ""
    return {"action": "teach", "finding": name, "lesson": saved["id"], "lesson_status": status, "scope": scope, "paths": paths,
            "comment_url": record["comment_url"], "note": f"Learning {saved['id']} saved for {scope_words(scope, repo, number)}. {waits}{posted}"}


def scope_words(scope, repo, number):
    return {"pr": f"{repo}#{number} only", "repo": f"every pull request in {repo}", "org": "every repository the server reviews"}[scope]


def reaches_prompt(item, repo):
    """Whether a disproval learning goes into a review's guidance: a pull request learning never does (the filter covers it), a repository one
    only in its repository, an organisation one everywhere."""
    d = item.get("disproval") if isinstance(item.get("disproval"), dict) else {}
    scope = d.get("scope")
    if scope == "org":
        return True
    if scope == "repo":
        return repo is None or str(d.get("repo") or "").lower() == repo.lower()
    return False


def owner_approved(item):
    return str(item.get("approved_by") or "").lower() in PR.SETTINGS_OWNERS


def matches(item, finding, repo, number):
    """Whether a new finding is the one an active disproval learning covers: same scope, path glob, kind and a similar title. A security,
    correctness or high severity finding is held back only by a learning about one, approved by the owner, and only up to the severity it was
    disproved at."""
    d = item.get("disproval")
    if item.get("source") != "disproval" or item.get("status") != "active" or not isinstance(d, dict):
        return False
    same_repo = str(d.get("repo") or "").lower() == str(repo).lower()
    if (d.get("scope") == "pr" and not (same_repo and d.get("pr") == number)) or (d.get("scope") == "repo" and not same_repo) or d.get("scope") not in SCOPES:
        return False
    if item.get("restored_from") and str(item["restored_from"]).lower() != str(repo).lower():
        return False
    if item.get("paths") and not learning.path_matches(item["paths"], [str(finding.get("path") or "")]):
        return False
    if (finding.get("kind") or "other") != (item.get("finding_kind") or "other") or not learning.similar(finding.get("title") or "", d.get("title") or ""):
        return False
    if learning.protected(finding):
        severities = findings.SEVERITIES
        upheld_non_sec = d.get("check") == "upheld" and d.get("scope") in ("pr", "repo") and finding.get("kind") != "security"
        if not item.get("protected") or not (owner_approved(item) or upheld_non_sec):
            return False
        if severities.index(finding.get("severity") or "medium") > severities.index(d.get("severity") if d.get("severity") in severities else "low"):
            return False
    return True


def screen(items, repo, number):
    """{id(item): lesson} for the new findings an active disproval learning covers. Never fails the review: on any error nothing is held back."""
    try:
        with PR.FILE_LOCK:
            lessons = [i for i in learning.load()["items"] if i.get("source") == "disproval" and i.get("status") == "active"]
        if not lessons:
            return {}
        out = {}
        for n in items:
            if n.get("hold"):
                continue
            hit = next((i for i in lessons if matches(i, n, repo, number)), None)
            if hit is not None:
                out[id(n)] = hit
        return out
    except Exception as exc:
        errorlog.warn("learning", "Checking new findings against disproval learnings failed", exc, repo=repo, number=number)
        return {}


def hold_note(lesson):
    reason = (lesson.get("disproval") or {}).get("reason") or ""
    return f"Matches learning {lesson['id']}: {reason}"[:300]


def after_check(results):
    """The explanation check ruled on disprovals (explaincheck.run): [(comment url, verdict)]. A rejected one turns its learning off, since the
    code showed the finding was real; an upheld one is marked confirmed."""
    results = [(url, verdict) for url, verdict in results if url]
    if not results:
        return 0
    changed = 0
    with PR.FILE_LOCK:
        store = learning.load()
        for item in store["items"]:
            d = item.get("disproval")
            if item.get("source") != "disproval" or not isinstance(d, dict) or not d.get("comment_url"):
                continue
            for url, verdict in results:
                if url != d["comment_url"]:
                    continue
                if verdict == "rejected" and item["status"] != "disabled":
                    item.update(status="disabled", disabled_reason="the explanation check found the finding real", disabled_at=int(time.time()))
                    changed += 1
                elif verdict == "upheld" and (d.get("check") != "upheld" or item["status"] == "candidate"):
                    d["check"] = "upheld"
                    # Auto-activate model-upheld non-org, non-security disproval learnings so PRs do not stall waiting for owner approval.
                    if item["status"] == "candidate" and d.get("scope") in ("pr", "repo") and (d.get("kind") != "security" or d.get("scope") == "pr"):
                        item["status"] = "active"
                        item["approved_by"] = "explaincheck"
                        item["approved_at"] = int(time.time())
                    changed += 1
        if changed:
            learning.save(store)
    return changed


def approval_refusal(lid, user, agent=None):
    """Why this person may not approve lesson `lid`, or None. Disproval learnings that reach every repository, came from an agent or hide a
    protected finding need the owner, and a person (not an agent token)."""
    with PR.FILE_LOCK:
        item = next((i for i in learning.load()["items"] if i["id"] == lid), None)
    if item is None or item.get("source") != "disproval":
        return None
    d = item.get("disproval") if isinstance(item.get("disproval"), dict) else {}
    needs_owner = d.get("scope") == "org" or d.get("agent") or item.get("protected")
    if not needs_owner:
        return None
    if agent is not None:
        return AGENT_APPROVAL
    return None if owner(user) else NEEDS_OWNER


def route(body):
    """POST /review/api/disprove. The answer also carries the reviewer's findings as the review page shows them, so it can redraw at once."""
    out = act(body)
    repo, number, model = body["repo"], body["number"], body["model"]
    try:
        out["findings"] = findings.snapshot_in(repo, number, model, findings.load(repo, number, model))
    except Exception as exc:
        errorlog.warn("findings", "Reading the findings after a disproval failed", exc, repo=repo)
    return 200, out


URL_RE = re.compile(r"https://[A-Za-z0-9.-]+(?::\d{1,5})?(?:/[A-Za-z0-9._~/-]*)?")


def dashboard_url():
    """DASHBOARD_URL from the environment (the address people open the dashboard at, such as https://review.example.com/review/), or "" when it
    is unset or not a plain https address."""
    value = os.environ.get("DASHBOARD_URL", "").strip()
    return value if URL_RE.fullmatch(value) else ""


def review_link(repo, number, model, fid):
    """The review page of one finding (routes.js: #review/<owner>/<name>/<number>/<model>/<finding>), or "" without DASHBOARD_URL."""
    base = dashboard_url()
    if not base or not re.fullmatch(r"[\w.-]+/[\w.-]+", str(repo)) or not re.fullmatch(r"\w+", str(model)) or not findings.ID_RE.match(str(fid)):
        return ""
    return f"{base}#review/{repo}/{int(number)}/{model}/{fid}"


def learnings(query=""):
    """GET /review/api/disprove: the disproval learnings, newest first, for the MCP server."""
    params = {k: v[0] for k, v in urllib.parse.parse_qs(query or "").items()}
    status, repo = params.get("status"), params.get("repo")
    with PR.FILE_LOCK:
        items = [i for i in reversed(learning.load()["items"]) if i.get("source") == "disproval"]
    if status in learning.STATUSES:
        items = [i for i in items if i["status"] == status]
    if repo:
        items = [i for i in items if str((i.get("disproval") or {}).get("repo") or "").lower() == repo.lower()]
    return 200, {"learnings": [learning.lesson_view(i) for i in items[:100]], "total": len(items)}


ROUTES = {"/review/api/disprove": learnings}
POST_ROUTES = {"/review/api/disprove": route}
