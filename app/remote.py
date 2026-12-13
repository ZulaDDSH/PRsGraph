"""Remote review slots: extra Claude review jobs run their CLI calls on a worker on another machine (app/worker.py) when every local slot is busy.

Notes for this module are in docs/code-notes/pr-review.md (Remote review worker). pr_review sets PR to itself when it is loaded.
"""
import contextlib
import json
import os
import threading
import time
import types
import urllib.error
import urllib.request

import errorlog

PR = None
URL = os.environ.get("REMOTE_WORKER_URL", "").rstrip("/")
SLOTS = max(0, int(os.environ.get("REMOTE_SLOTS", "0") or 0))
HEALTH_SECONDS = 15
POLL_SECONDS = 3
CURRENT = threading.local()
HEALTH = {"at": 0.0, "ok": False}
HEALTH_LOCK = threading.Lock()
LOCAL = {"idle": 0, "lanes": 0}
LOCAL_LOCK = threading.Lock()


class WorkerError(RuntimeError):
    pass


def secret():
    return PR.read_secret("worker-secret")


def enabled():
    return bool(URL) and SLOTS > 0 and bool(secret())


def call(path, payload=None, timeout=20):
    req = urllib.request.Request(URL + path, method="POST" if payload is not None else "GET", data=json.dumps(payload).encode() if payload is not None else None,
                                 headers={"X-Worker-Secret": secret(), "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read())


def healthy():
    """Whether the worker answers, checked at most every HEALTH_SECONDS."""
    if not enabled():
        return False
    with HEALTH_LOCK:
        if time.time() - HEALTH["at"] < HEALTH_SECONDS:
            return HEALTH["ok"]
    try:
        got = call("/health", timeout=5)
        why = "" if got.get("ok") is True else str(got.get("why") or "it gave no reason")[:300]
    except (urllib.error.URLError, OSError, ValueError) as exc:
        why = f"it could not be reached: {type(exc).__name__}"
    with HEALTH_LOCK:
        before = HEALTH.get("why", "")
        HEALTH.update(at=time.time(), ok=not why, why=why)
    if why and why != before:
        errorlog.warn("server", "The remote review worker takes no jobs", message=why)
    elif before and not why:
        print("remote review worker is healthy again", flush=True)
    return not why


def active():
    """(repo, number, sha) of the review job this thread runs on the worker, or None."""
    return getattr(CURRENT, "job", None)


def adopt(job):
    CURRENT.job = job


@contextlib.contextmanager
def running(job):
    CURRENT.job = job
    try:
        yield
    finally:
        CURRENT.job = None


@contextlib.contextmanager
def slot(repo, number, sha):
    """Where a background check runs: on the worker when it answers (no local Claude slot is taken), else on a local Claude slot."""
    if healthy():
        with running((repo, number, sha)):
            yield
    else:
        with PR.CLAUDE_SLOT:
            yield


def run(prompt, system, model, effort, turns, timeout, cwd):
    """Run one CLI call on the worker; returns an object with returncode, stdout and stderr like subprocess.run. With `cwd` (a checkout this server
    made) the worker checks out the same commit itself, with a read-only token for that one repository."""
    repo, number, sha = active()
    if cwd is not None:
        sha = PR.CHECKOUT_SHAS.get(PR.Path(cwd))
        if not sha:
            raise WorkerError("the review worker can only mirror a checkout this server made")
    handled, active_tok = PR.claude_accounts.active_token() if hasattr(PR, "claude_accounts") else (False, "")
    payload = {"repo": repo, "number": number, "sha": sha, "checkout": cwd is not None, "token": PR.appauth.read_token(repo) if cwd is not None else "",
               **({"claude_token": active_tok} if handled and active_tok else {}),
               "prompt": prompt, "system": system, "model": model, "effort": effort, "turns": turns, "timeout": timeout}
    try:
        out = call("/run", payload, timeout=timeout + 300)
    except urllib.error.HTTPError as exc:
        with HEALTH_LOCK:
            HEALTH["at"] = 0.0
        raise WorkerError(f"the review worker refused the call: HTTP {exc.code}") from None
    except (urllib.error.URLError, OSError, ValueError) as exc:
        with HEALTH_LOCK:
            HEALTH.update(at=time.time(), ok=False)
        raise WorkerError(f"the review worker could not be reached: {type(exc).__name__}") from None
    return types.SimpleNamespace(returncode=int(out.get("returncode", 1)), stdout=str(out.get("stdout") or ""), stderr=str(out.get("stderr") or ""))


@contextlib.contextmanager
def local_busy():
    """Marks a local Claude lane busy while a job runs on it (local lanes go first; remote lanes take a job only when none is idle)."""
    with LOCAL_LOCK:
        LOCAL["idle"] -= 1
    try:
        yield
    finally:
        with LOCAL_LOCK:
            LOCAL["idle"] += 1


def take():
    """The next queued Claude job for the worker, or None: only when no local lane is idle and the worker answers, skipping local-only or
    command-only items at the front of the queue so they do not stall the remote lanes."""
    with LOCAL_LOCK:
        if LOCAL["idle"] > 0:
            return None
        has_local = bool(LOCAL["lanes"])
    with PR.CLAUDE_JOBS.mutex:
        has_eligible = any(not getattr(item, "local_only", False) and (len(item) == 5 or not has_local) for item in PR.CLAUDE_JOBS.queue)
    if not has_eligible or not healthy():
        return None
    with PR.CLAUDE_JOBS.mutex:
        for idx, item in enumerate(PR.CLAUDE_JOBS.queue):
            if getattr(item, "local_only", False) or (len(item) != 5 and has_local):
                continue
            del PR.CLAUDE_JOBS.queue[idx]
            PR.CLAUDE_JOBS.unfinished_tasks = max(0, PR.CLAUDE_JOBS.unfinished_tasks - 1)
            return item
    return None


def lane():
    while True:
        time.sleep(POLL_SECONDS)
        job = take()
        if job is None:
            continue
        try:
            if len(job) == 5:
                with running(tuple(job[:3])):
                    PR.process_job(job)
            else:
                PR.run_one(job)
        except Exception as exc:
            errorlog.report("server", "Remote review worker error", exc, key=tuple(job) if isinstance(job, (tuple, list)) else None)


def start():
    if not enabled():
        return 0
    for _ in range(SLOTS):
        threading.Thread(target=lane, daemon=True, name="remote-lane").start()
    return SLOTS
