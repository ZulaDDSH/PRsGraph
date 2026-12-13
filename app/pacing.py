"""Keeps the server inside GitHub's hourly quota: counts calls by endpoint family, slows the background loops as the quota drains, and lets them
skip a pull request that has not changed since they last looked at it.

pr_review sets PR to itself when it is loaded (it runs as __main__, so this module cannot import it).
"""
import collections
import contextlib
import itertools
import re
import threading
import time

PR = None
WINDOW = 3600
SAVING = 0.30
RESERVE = 0.10
SLOWER = {"normal": 1, "saving": 2, "critical": 4}
RECHECK = {"normal": 600, "saving": 1800}
AUTO_LIST_SECONDS = 60
WEBHOOK_SLOWER = 3
CALLS = collections.deque()
LOCK = threading.Lock()
LOCAL = threading.local()
SEEN, FORCED = {}, {}
TICKS = itertools.count(1)
HOOK = {"at": 0.0}
AUTO_WAKE = threading.Event()


def family(method, path):
    """The endpoint family of a call: the method and the path with the repository, numbers, commits and file paths replaced."""
    path = path.partition("?")[0]
    path = re.sub(r"^/repos/[^/]+/[^/]+", "/repos/:o/:r", path)
    path = re.sub(r"/compare/[^/]+", "/compare/:range", path)
    path = re.sub(r"/contents/.*$", "/contents/:path", path)
    path = re.sub(r"/heads/.*$", "/heads/:branch", path)
    path = re.sub(r"/\d+(?=/|$)", "/:n", path)
    path = re.sub(r"/(?=[0-9a-f]*[a-f])[0-9a-f]{7,40}(?=/|$)", "/:sha", path)
    return f"{method} {path}"


def record(method, path, free, resource):
    """Remember one GitHub call (free: answered 304, which GitHub does not count) for the hourly table."""
    now = time.time()
    with LOCK:
        CALLS.append((now, family(method, path), free, resource))
        while CALLS and CALLS[0][0] < now - WINDOW:
            CALLS.popleft()


def calls_by_family(now=None):
    now = now or time.time()
    with LOCK:
        rows = [c for c in CALLS if c[0] >= now - WINDOW]
    out = {}
    for _, name, free, resource in rows:
        entry = out.setdefault(name, {"family": name, "resource": resource, "calls": 0, "free": 0})
        entry["free" if free else "calls"] += 1
    return sorted(out.values(), key=lambda e: (-e["calls"], -e["free"], e["family"]))


def fraction(now=None):
    """The smallest share of any quota pool that is left, or None when GitHub has not said (or the hour has reset since)."""
    now = now or time.time()
    left = [q["remaining"] / q["limit"] for q in list(PR.QUOTA.values()) if q.get("limit") and q.get("remaining") is not None and q.get("reset", 0) > now]
    return min(left) if left else None


def level(now=None):
    share = fraction(now)
    return "normal" if share is None or share > SAVING else "saving" if share > RESERVE else "critical"


def webhook_live(now=None):
    return (now or time.time()) - HOOK["at"] < 900


def slower(now=None):
    return SLOWER[level(now)] * (WEBHOOK_SLOWER if webhook_live(now) else 1)


def wake():
    """Ask the automatic review loop to look at the open pull requests now instead of when its wait ends (a review finished, a webhook arrived)."""
    AUTO_WAKE.set()


def paced(seconds):
    """A loop's wait: longer as the quota drains, and longer while webhooks tell the server what changed."""
    return seconds * slower()


def list_seconds(base):
    """How old the list of open pull requests may be before it is read again. Background loops share one reading."""
    return (AUTO_LIST_SECONDS if is_automated() else base) * slower()


@contextlib.contextmanager
def automated():
    """Marks calls made by the background loops, which may not use the share of the quota kept for people (RESERVE)."""
    before = getattr(LOCAL, "auto", False)
    LOCAL.auto = True
    try:
        yield
    finally:
        LOCAL.auto = before


def is_automated():
    return getattr(LOCAL, "auto", False)


def reserved(resource, now=None, ident=None):
    """True when a background call must wait: the quota left is the share kept for people. A reading taken with another token says nothing about this one."""
    now = now or time.time()
    q = PR.quota_for(resource, ident)
    if ident and q.get("id") and q["id"] != ident:
        return False
    return bool(is_automated() and q.get("limit") and q.get("remaining") is not None and q.get("reset", 0) > now and q["remaining"] / q["limit"] <= RESERVE)


def signature(row):
    check = (PR.CHECKS.get((row["repo"], row["sha"])) or (0, None))[1]
    return (row.get("sha"), row.get("base_sha"), row.get("updated"), row.get("comments"), row.get("threads"), check)


def force(repo, number):
    """The next claim of this pull request by any loop goes ahead, whatever changed (a review ended, a finding was dismissed, a webhook came)."""
    with LOCK:
        FORCED[(repo, number)] = next(TICKS)
    wake()


def claim(loop, row):
    """A token when this loop must look at the pull request again, else None. Needed when its head or base commit, update time, comment or
    thread count or CI state changed since the last finish(), or it was forced, or the safety-net recheck is due. Below SAVING only the first
    three count; below RESERVE only forced work."""
    now, mode = time.time(), level()
    key, sig = (loop, row["repo"], row["number"]), signature(row)
    with LOCK:
        seen, forced = SEEN.get(key), FORCED.get((row["repo"], row["number"]), 0)
        token = (sig, next(TICKS))
        if seen is None or forced > seen[1]:
            return token
        if mode == "critical":
            return None
        if sig != seen[0] or (mode in RECHECK and now - seen[2] >= RECHECK[mode]):
            return token
    return None


def finish(loop, row, token):
    """Remember that the loop read the pull request as it was when claim() gave this token."""
    with LOCK:
        SEEN[(loop, row["repo"], row["number"])] = (token[0], token[1], time.time())


def notice(now=None):
    """What the dashboard says when GitHub's quota is used up or held back for people: {"until", "resource", "reserved"} or None."""
    now = now or time.time()
    held = [(until, name) for name, until in (("core", PR.BLOCK["until"]), ("graphql", PR.BLOCK.get("graphql", 0.0))) if until > now]
    if held:
        until, name = max(held)
        return {"until": until, "resource": name, "reserved": False}
    share = fraction(now)
    if share is not None and share <= RESERVE:
        pool = min((q for q in PR.QUOTA.values() if q.get("limit") and q.get("reset", 0) > now), key=lambda q: q["remaining"] / q["limit"])
        return {"until": pool["reset"], "resource": "core", "reserved": True}
    return None


def summary(now=None):
    """What the Usage menu shows about GitHub: the quota pools, the pace, and this hour's calls by endpoint family."""
    now = now or time.time()
    rows = calls_by_family(now)
    pools = {name: {"limit": q.get("limit"), "remaining": q.get("remaining"), "reset": q.get("reset")} for name, q in list(PR.QUOTA.items())}
    held = notice(now)
    return {"level": level(now), "pools": pools, "blocked_until": held["until"] if held and not held["reserved"] else None, "reserve_percent": int(RESERVE * 100),
            "calls": sum(r["calls"] for r in rows), "free": sum(r["free"] for r in rows), "families": rows[:40], "window_seconds": WINDOW}
