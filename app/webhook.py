"""GitHub webhook receiver (POST /review/hook), off until secrets/github-webhook-secret exists.

A delivery is accepted only with a valid X-Hub-Signature-256 (HMAC-SHA256 of the body with that secret). It marks the pull requests it names as
changed (pacing.force), reads the list of open pull requests again when a pull_request event arrives, and checks readiness, so the polling loops
can run slower. Nothing in the payload is trusted beyond the repository name (which must be one of REPOS) and the pull request numbers.

pr_review sets PR to itself when it is loaded (it runs as __main__, so this module cannot import it).
"""
import hashlib
import hmac
import json
import re
import threading
import time

import errorlog
import intake
import pacing

PR = None
MAX_BODY = 5_000_000
MIN_SECRET = 8
SIGNATURE_RE = re.compile(r"sha256=[0-9a-f]{64}")
EVENTS = {"pull_request", "issue_comment", "pull_request_review", "pull_request_review_comment", "pull_request_review_thread", "check_suite", "check_run", "status"}
PR_LIST_EVENTS = {"pull_request"}
REFRESH_GAP = 20.0
LAST = {"refresh": 0.0, "reload": False}
PENDING = set()
TIMER = {"pending": None}
LOCK = threading.Lock()


def secret():
    return PR.read_secret("github-webhook-secret")


def enabled():
    return len(secret()) >= MIN_SECRET


def signed(body, header, key):
    expected = "sha256=" + hmac.new(key.encode("utf-8"), body, hashlib.sha256).hexdigest()
    return isinstance(header, str) and hmac.compare_digest(header.encode("utf-8"), expected.encode("utf-8"))


def numbers_in(items):
    return [i["number"] for i in items or [] if isinstance(i, dict) and isinstance(i.get("number"), int)]


def targets(event, payload, rows):
    """The (repo, number) pairs a delivery is about, among the open pull requests in rows."""
    repo = ((payload.get("repository") or {}).get("full_name") or "")
    if repo not in PR.REPOS:
        return set()
    found = []
    if event in ("pull_request", "pull_request_review", "pull_request_review_comment", "pull_request_review_thread"):
        found += numbers_in([payload.get("pull_request")]) + numbers_in([{"number": payload.get("number")}])
    elif event == "issue_comment":
        issue = payload.get("issue") or {}
        found += numbers_in([issue]) if "pull_request" in issue else []
    elif event in ("check_suite", "check_run"):
        if "action" in payload and payload.get("action") != "completed":
            return set()
        item = payload.get(event) or {}
        found += numbers_in(item.get("pull_requests"))
        found += [r["number"] for r in rows if r["repo"] == repo and item.get("head_sha") and r["sha"] == item["head_sha"]]
    elif event == "status":
        if str(payload.get("context") or "").startswith("pr-review/"):
            return set()
        if payload.get("state") == "pending":
            return set()
        found += [r["number"] for r in rows if r["repo"] == repo and payload.get("sha") and r["sha"] == payload["sha"]]
    return {(repo, n) for n in found}


def refresh(pairs=None, reload_prs=True):
    """Coalesce webhook refreshes (at most once every REFRESH_GAP seconds) and check readiness of each pull request."""
    with LOCK:
        if pairs:
            PENDING.update(pairs)
            if reload_prs:
                LAST["reload"] = True
        if not PENDING:
            return
        now = time.time()
        wait = REFRESH_GAP - (now - LAST["refresh"])
        if wait > 0:
            if TIMER["pending"] is None:
                timer = None
                def flush():
                    with LOCK:
                        if TIMER["pending"] is timer:
                            TIMER["pending"] = None
                    refresh()
                timer = threading.Timer(wait, flush)
                timer.daemon = True
                timer.name = "webhook-refresh"
                TIMER["pending"] = timer
                timer.start()
            return
        timer = TIMER["pending"]
        if timer is not None:
            timer.cancel()
            TIMER["pending"] = None
        batch = sorted(PENDING)
        PENDING.clear()
        do_reload = bool(LAST.get("reload"))
        LAST["reload"] = False
        LAST["refresh"] = now
    try:
        started = time.time()
        if do_reload or not (PR.PRS.get("data") or []):
            PR.open_prs(force=True)
        rows = PR.PRS.get("data") or []
        for repo, number in batch:
            for r in rows:
                if r.get("repo") == repo and r.get("number") == number and r.get("sha"):
                    hit = PR.CHECKS.get((repo, r["sha"]))
                    if hit is None or hit[0] < started or hit[1] == "pending":
                        PR.CHECKS.pop((repo, r["sha"]), None)
            PR.ready.refresh(repo, number)
        if batch and hasattr(PR, "gate") and hasattr(PR.gate, "publish_soon"):
            PR.gate.publish_soon()
    except Exception as exc:
        errorlog.report("automation", "Refreshing after a webhook failed", exc)
    pacing.wake()


def deliver(headers, rfile, length, connection):
    """(status, JSON, close the connection) for one request; the body is read only when it could be accepted."""
    wanted = 0 < length <= MAX_BODY and enabled() and (length <= intake.CHUNK or SIGNATURE_RE.fullmatch(headers.get("X-Hub-Signature-256") or ""))
    if not wanted:
        return (*receive(headers, b"", length), length > 0)
    slots = intake.HOOK_SLOTS if length > intake.CHUNK else None
    if slots and not slots.acquire(timeout=intake.SLOT_WAIT):
        return 503, {"error": "too many deliveries at once"}, True
    try:
        connection.settimeout(min(PR.Handler.timeout, intake.STALL))
        return (*receive(headers, intake.read(rfile, length), length), False)
    except intake.Slow:
        return 408, {"error": "the body did not arrive in time"}, True
    finally:
        connection.settimeout(PR.Handler.timeout)
        if slots:
            slots.release()


def ticks_allowed(repo, comment, login):
    """Whether an edit of `comment` by `login` may tick findings: the board comment of this server, edited by someone who may explain findings."""
    import blocking
    try:
        return (str(comment.get("body") or "").startswith(PR.board.MARKER) and PR.is_mine((comment.get("user") or {}).get("login"))
                and blocking.authorized(repo, login))
    except Exception as exc:
        errorlog.report("automation", "Checking who ticked a board box failed", exc)
        return False


def receive(headers, body, length):
    """(status, JSON) for one delivery. 404 while the receiver is off, 401 for a bad signature, 202 when the event is not one we use."""
    key = secret()
    if not key:
        return 404, {"error": "not found"}
    if len(key) < MIN_SECRET:
        return 503, {"error": "Webhooks disabled: set secrets/github-webhook-secret to at least 8 characters and update the GitHub webhook secret to match."}
    if length > MAX_BODY:
        return 413, {"error": "payload too large"}
    if not signed(body, headers.get("X-Hub-Signature-256"), key):
        return 401, {"error": "bad signature"}
    event = headers.get("X-GitHub-Event") or ""
    pacing.HOOK["at"] = time.time()
    if event == "ping":
        return 200, {"ok": True}
    if event not in EVENTS:
        return 202, {"ignored": event[:40]}
    try:
        payload = json.loads(body)
        pairs = targets(event, payload, PR.PRS.get("data") or []) if isinstance(payload, dict) else set()
    except ValueError:
        return 400, {"error": "bad payload"}
    for repo, number in pairs:
        pacing.force(repo, number)
    if event == "issue_comment" and payload.get("action") == "edited":
        comment = payload.get("comment") or {}
        sender = payload.get("sender") or {}
        s_login = str(sender.get("login") or "").strip()
        s_type = str(sender.get("type") or "").strip()
        c_body = str(comment.get("body") or "")
        if s_login and s_type != "Bot" and c_body:
            for repo, number in pairs:
                if ticks_allowed(repo, comment, s_login):
                    PR.board.sync_github_ticks(repo, number, c_body, s_login)
    if pairs and event in ("status", "check_run", "check_suite"):
        repo_name = ((payload.get("repository") or {}).get("full_name") or "")
        ev_sha = payload.get("sha") if event == "status" else (payload.get(event) or {}).get("head_sha")
        if repo_name and ev_sha:
            PR.CHECKS.pop((repo_name, ev_sha), None)
    if pairs and hasattr(PR, "coderabbit"):
        sender_login = ((payload.get("sender") or {}).get("login") or "").lower()
        cr_check = event == "check_run" and "coderabbit" in str(((payload.get("check_run") or {}).get("name") or "")).lower()
        cr_thread = event == "pull_request_review_thread" and payload.get("action") in ("resolved", "unresolved")
        cr_sync_push = event == "pull_request" and payload.get("action") == "synchronize"
        if (event in ("pull_request_review", "pull_request_review_comment") and PR.coderabbit.is_bot(sender_login)) or cr_check or cr_thread or cr_sync_push:
            pr_obj = payload.get("pull_request") or {}
            ev_sha = str((pr_obj.get("head") or {}).get("sha") or (payload.get("check_run") or {}).get("head_sha") or "")
            ev_base = str((pr_obj.get("base") or {}).get("ref") or "")
            ev_base_sha = str((pr_obj.get("base") or {}).get("sha") or "")
            for repo, number in pairs:
                PR.coderabbit.sync_pr_async(repo, number, sha=ev_sha, base=ev_base, base_sha=ev_base_sha, force=True)
    if event == "pull_request" and payload.get("action") == "closed":
        pr_obj = payload.get("pull_request") or {}
        repo_name = ((payload.get("repository") or {}).get("full_name") or "")
        if repo_name and pr_obj.get("merged"):
            try:
                import runtime_status
                runtime_status.on_pr_merged_async(repo_name, pr_obj)
            except Exception as exc:
                errorlog.report("automation", "Triggering runtime status merge sync failed", exc)
    if pairs:
        reload_prs = event in PR_LIST_EVENTS
        threading.Thread(target=refresh, args=(pairs, reload_prs), daemon=True, name="webhook-refresh").start()
    return 202, {"marked": len(pairs)}
