"""Errors the server ran into, kept on disk for the dashboard's Logs page.

Every place that catches an error calls report(source, what, exc, repo=..., number=...). The entry is scrubbed of anything that looks like a
key, token or password before it is printed or stored, so the page can be shown to every developer who uses the dashboard.

Storage: DATA/logs/errors.jsonl, one JSON object per line, appended. The newest MAX_ENTRIES entries from the last MAX_DAYS days are kept; the
file is compacted once it grows past that. The same error repeating within REPEAT_WINDOW seconds (a background loop failing every minute while
GitHub is down) is counted on the first entry instead of filling the log.

Each entry is an error or a warning (a step that failed while the review still went on, such as the second check). Any developer can mark a
kind of error resolved: DATA/logs/resolved.json maps the error's fingerprint (source, what, message, repository, pull request, model) to who
resolved it and when, so every entry of that kind, repeats included, counts as resolved. If it happens again after that, it is open again and
marked as having come back.
"""
import base64
import hashlib
import json
import os
import re
import sys
import threading
import time
import traceback
import urllib.error
import uuid
from pathlib import Path

PR = None  # pr_review sets this; only DATA and secret_values() are read from it

# Shown as tabs on the Logs page, in this order.
SOURCES = {
    "review": "Reviews",
    "check": "Second check",
    "local": "Local model PC",
    "github": "GitHub",
    "learning": "Learning",
    "automation": "Automation",
    "server": "Server",
}
LEVELS = ("error", "warning")
STATUSES = ("open", "resolved", "all")
MAX_ENTRIES = 2000
POST_MAX_BYTES = MAX_ENTRIES * 80 + 1024
MAX_DAYS = 30
SLACK = 500  # lines appended past MAX_ENTRIES before the file is compacted
REPEAT_WINDOW = 600
MESSAGE_MAX = 2000
TRACE_MAX = 8000
FIELD_MAX = 200
PAGE_MAX = 500
REMOVED = "[removed]"

LOCK = threading.Lock()
STATE = {"lines": None}
LAST = {}  # dedupe key -> (entry id, first time)

# Token shapes (GitHub, Anthropic, OpenCode, OpenAI-style, AWS, Slack, JWT, private keys), credentials in URLs and headers, and
# name=value pairs whose name says it is a secret. Order matters: headers and URLs first (so "Authorization: token ghp_..." goes as one), then
# token shapes, then the looser name=value patterns, which skip a value already removed.
PATTERNS = [
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)", re.S), REMOVED),
    (re.compile(r"(?i)(authorization\s*[:=]\s*)(?:(?:bearer|basic|token)\s+)?(?!\[removed\])[^\s,;\"']+"), r"\1" + REMOVED),
    (re.compile(r"(?i)(\b(?:bearer|basic)\s+)(?=[A-Za-z0-9+/=._~-]*[0-9+/=_~-])[A-Za-z0-9+/=._~-]{8,}"), r"\1" + REMOVED),
    (re.compile(r"(?i)\bx-access-token:[^\s@\"']+"), "x-access-token:" + REMOVED),
    (re.compile(r"(?i)([a-z][a-z0-9+.-]*://)[^\s/@:\"']+:[^\s/@\"']*@"), r"\1" + REMOVED + "@"),
    (re.compile(r"github_pat_[A-Za-z0-9_]{10,}|gh[pousr]_[A-Za-z0-9]{10,}"), REMOVED),
    (re.compile(r"sk-ant-[A-Za-z0-9_-]{8,}|oc_sk_[A-Za-z0-9_-]{8,}|lin_(?:api|oauth)_[A-Za-z0-9_-]{8,}|prr_[A-Za-z0-9_-]{43}|\bsk-[A-Za-z0-9_-]{16,}"), REMOVED),
    (re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"), REMOVED),
    (re.compile(r"\bxox[abposr]-[A-Za-z0-9-]{10,}"), REMOVED),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"), REMOVED),
    (re.compile(r"(?i)([?&](?:access_token|token|key|api_key|apikey|secret|password|passwd|auth|sig|signature|code)=)(?!\[removed\])[^&\s\"'#]+"), r"\1" + REMOVED),
    (re.compile(r"(?i)([\"']?\b[\w.-]*(?:token|secret|passw(?:or)?d|api[_-]?key|private[_-]?key|credentials?|auth)(?:[_.-][\w.-]*)?[\"']?\s*[:=]\s*)"
                r"(?!\[removed\])(?:\"[^\"\n]*\"|'[^'\n]*'|[^\s,;})\]]+)"), r"\1" + REMOVED),
]
# A value of a name=value pair that is only a word such as "not set" or "None" is not a secret, but the pattern above cannot tell. That is
# fine: removing a harmless value costs less than keeping a real one.


def secret_values():
    """The secrets the server holds (GitHub token, Claude token, OpenCode key, proxy secret, Claude login), to remove by exact value."""
    try:
        return [v for v in PR.secret_values() if isinstance(v, str) and len(v) >= 8] if PR else []
    except Exception:
        return []


def scrub(text, values=None):
    """`text` with every known secret value and every token-shaped string replaced by [removed]."""
    if text is None:
        return None
    text = str(text)
    for value in sorted(secret_values() if values is None else values, key=len, reverse=True):
        if value:
            text = text.replace(value, REMOVED)
    for pattern, repl in PATTERNS:
        text = pattern.sub(repl, text)
    return text


def base64_forms(value):
    """The base64 characters `value` alone decides, at each of the three byte offsets it can have inside a longer encoded text."""
    raw = value.encode()
    for encode in (base64.b64encode, base64.urlsafe_b64encode):
        for offset in range(3):
            yield encode(bytes(offset) + raw)[(offset * 8 + 5) // 6:(offset + len(raw)) * 8 // 6].decode()


def path():
    data = getattr(PR, "DATA", None) if PR else None
    return Path(data if data is not None else os.environ.get("DATA_DIR", "/work")) / "logs" / "errors.jsonl"


def http_detail(exc):
    """GitHub's own explanation from an HTTP error body ("Resource not accessible by integration"), if it can still be read."""
    if not isinstance(exc, urllib.error.HTTPError):
        return ""
    try:
        raw = exc.read(4000) if exc.fp else b""
    except Exception:
        return ""
    try:
        body = json.loads(raw.decode("utf-8", "replace"))
        msg = body.get("message") if isinstance(body, dict) else None
        return str(msg)[:300] if msg else ""
    except ValueError:
        return raw.decode("utf-8", "replace").strip()[:300]


def describe(exc):
    if exc is None:
        return ""
    text = str(exc).strip() or type(exc).__name__
    if not isinstance(exc, (RuntimeError, ValueError, urllib.error.URLError)) and type(exc).__name__ not in text:
        text = f"{type(exc).__name__}: {text}"
    detail = http_detail(exc)
    return f"{text} ({detail})" if detail and detail not in text else text


def trace_of(exc):
    if exc is None or exc.__traceback__ is None:
        return ""
    return "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))


def clip(text, limit):
    text = text or ""
    return text if len(text) <= limit else text[:limit - 1] + "…"


def context(key, repo, number, sha, model):
    """Repository, pull request, commit and model from the explicit arguments or from a job key such as (repo, number, sha, model)."""
    if isinstance(key, tuple):
        if repo is None and len(key) > 0 and isinstance(key[0], str) and "/" in key[0]:
            repo = key[0]
        if number is None and len(key) > 1 and isinstance(key[1], int) and not isinstance(key[1], bool):
            number = key[1]
        if sha is None and len(key) > 2 and isinstance(key[2], str):
            sha = key[2]
        if model is None and len(key) > 3:
            model = "/".join(str(k) for k in key[3:])
    return repo, number, sha, model


def report(source, what, exc=None, *, key=None, repo=None, number=None, sha=None, model=None, message=None, trace=None, level="error"):
    """Print and store one error. Never raises: logging must not break the code that hit the error."""
    if getattr(exc, "rate_limited", False):
        return
    try:
        record(source, what, exc, key=key, repo=repo, number=number, sha=sha, model=model, message=message, trace=trace, level=level)
    except Exception as inner:  # the log itself failed (disk full, read-only): keep the line in the container log at least
        try:
            print("error log failed", type(inner).__name__, scrub(str(inner))[:200], flush=True)
        except Exception:
            pass


def warn(source, what, exc=None, **kw):
    """Like report, for a step that failed while the work went on (the review was still posted, with less checking)."""
    report(source, what, exc, level="warning", **kw)


def record(source, what, exc=None, *, key=None, repo=None, number=None, sha=None, model=None, message=None, trace=None, level="error"):
    repo, number, sha, model = context(key, repo, number, sha, model)
    values = secret_values()
    msg = clip(scrub(message if message is not None else describe(exc), values), MESSAGE_MAX)
    entry = {
        "id": uuid.uuid4().hex[:12], "source": source if source in SOURCES else "server",
        "level": level if level in LEVELS else "error",
        "what": clip(scrub(what, values), FIELD_MAX), "message": msg,
        "repo": clip(scrub(repo, values), FIELD_MAX) if isinstance(repo, str) else None,
        "number": number if isinstance(number, int) and not isinstance(number, bool) else None,
        "sha": clip(str(sha), 64) if isinstance(sha, str) and re.fullmatch(r"[0-9a-fA-F]{7,64}", sha) else None,
        "model": clip(scrub(model, values), 80) if isinstance(model, str) else None,
        "trace": clip(scrub(trace if trace is not None else trace_of(exc), values), TRACE_MAX),
    }
    where = f" {entry['repo']}#{entry['number']}" if entry["repo"] and entry["number"] else (f" {entry['repo']}" if entry["repo"] else "")
    print(entry["level"], entry["source"], entry["what"] + where + (" " + entry["model"] if entry["model"] else ""), "-", msg[:300], flush=True)
    dedupe = (str(path()), entry["level"], entry["source"], entry["what"], msg, entry["repo"], entry["number"], entry["model"])
    with LOCK:
        entry["at"] = after_resolution(entry, round(time.time(), 3))
        hit = LAST.get(dedupe)
        if hit and entry["at"] - hit[1] < REPEAT_WINDOW:
            append({"repeat_of": hit[0], "at": entry["at"]})
            return hit[0]
        LAST.pop(dedupe, None)
        LAST[dedupe] = (entry["id"], entry["at"])
        while len(LAST) > MAX_ENTRIES:
            LAST.pop(next(iter(LAST)))
        append(entry)
    return entry["id"]


def append(line):
    """Append one line (LOCK held) and compact the file when it has grown past the cap."""
    file = path()
    file.parent.mkdir(parents=True, exist_ok=True)
    if STATE["lines"] is None or STATE.get("file") != file:
        STATE.update(file=file, lines=count_lines(file))
    with open(file, "a", encoding="utf-8") as f:
        f.write(json.dumps(line) + "\n")
    STATE["lines"] += 1
    if STATE["lines"] > MAX_ENTRIES + SLACK:
        compact(file)


def count_lines(file):
    try:
        with open(file, "rb") as f:
            return sum(1 for _ in f)
    except OSError:
        return 0


def load(file=None):
    """Every stored entry, oldest first, with repeats folded in (repeats: how many more times it happened; last_at: when it last did)."""
    file = file or path()
    entries, order = {}, []
    try:
        with open(file, encoding="utf-8") as f:
            lines = f.readlines()
    except OSError:
        return []
    for raw in lines:
        try:
            item = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(item, dict):
            continue
        if "repeat_of" in item:
            hit = entries.get(item["repeat_of"])
            if hit is not None:
                hit["repeats"] = hit.get("repeats", 0) + int(item.get("n", 1) or 1)
                hit["last_at"] = max(hit.get("last_at") or 0, item.get("at") or 0)
            continue
        if isinstance(item.get("id"), str) and isinstance(item.get("at"), (int, float)):
            entries[item["id"]] = item
            order.append(item["id"])
    return [entries[i] for i in order]


def compact(file):
    """Rewrite the file with repeats folded in, keeping the newest MAX_ENTRIES entries of the last MAX_DAYS days (LOCK held)."""
    cutoff = time.time() - MAX_DAYS * 86400
    keep = [e for e in load(file) if (e.get("last_at") or e["at"]) >= cutoff][-MAX_ENTRIES:]
    tmp = file.with_suffix(".tmp")
    tmp.write_text("".join(json.dumps(e) + "\n" for e in keep), encoding="utf-8")
    tmp.replace(file)
    STATE.update(file=file, lines=len(keep))
    ids = {e["id"] for e in keep}
    for k in [k for k, v in LAST.items() if k[0] == str(file) and v[0] not in ids]:
        LAST.pop(k, None)
    marks = load_marks()
    kept = {fingerprint(e) for e in keep}
    if any(fp not in kept for fp in marks):
        save_marks({fp: m for fp, m in marks.items() if fp in kept})


def after_resolution(e, at):
    """`at`, moved one millisecond past the resolution of this kind of error if that is not earlier, so a tie never leaves it resolved (LOCK held)."""
    mark = load_marks().get(fingerprint(e))
    return max(at, round(mark["at"] + 0.001, 3)) if mark else at


def newest_by_kind(items):
    newest = {}
    for e in items:
        fp = fingerprint(e)
        newest[fp] = max(newest.get(fp, 0), latest(e))
    return newest


def resolution_time(newest):
    """When a resolution happens: after the newest occurrence it covers, even when both fall in the same millisecond (LOCK held)."""
    return max(round(time.time(), 3), round(newest + 0.001, 3))


def fingerprint(e):
    """What makes two entries the same kind of error: resolving one resolves them all."""
    key = [e.get("level") or "error", e.get("source"), e.get("what"), str(e.get("message") or ""), e.get("repo"), e.get("number"), e.get("model")]
    return hashlib.sha1(json.dumps(key).encode("utf-8")).hexdigest()[:16]


def marks_path():
    return path().with_name("resolved.json")


def load_marks():
    """fingerprint -> {"at": when it was resolved, "by": GitHub login}. A missing or broken file means nothing is resolved."""
    try:
        data = json.loads(marks_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {k: v for k, v in data.items() if isinstance(k, str) and isinstance(v, dict) and isinstance(v.get("at"), (int, float))}


def save_marks(marks):
    file = marks_path()
    file.parent.mkdir(parents=True, exist_ok=True)
    tmp = file.with_suffix(".tmp")
    tmp.write_text(json.dumps(marks, sort_keys=True), encoding="utf-8")
    tmp.replace(file)


def with_status(e, marks):
    """The entry with its level, fingerprint and status. Resolved: nothing of this kind happened after it was resolved. Came back
    (reopened): it was resolved, then happened again, so it is open."""
    fp = fingerprint(e)
    mark = marks.get(fp)
    out = dict(e, level=e.get("level") if e.get("level") in LEVELS else "error", fingerprint=fp, status="open", reopened=False)
    if mark:
        out.update(resolved_by=mark.get("by"), resolved_at=mark["at"])
        if (e.get("last_at") or e["at"]) <= mark["at"]:
            out["status"] = "resolved"
        else:
            out["reopened"] = True
    return out


def resolve(entry_id, user, reopen=False):
    """Mark the kind of error `entry_id` is resolved (or open again), for everyone. How many entries in the log are of that kind comes back."""
    with LOCK:
        items = load()
        hit = next((e for e in items if e["id"] == entry_id), None)
        if hit is None:
            return None
        fp = fingerprint(hit)
        marks = load_marks()
        if reopen:
            marks.pop(fp, None)
        else:
            marks[fp] = {"at": resolution_time(newest_by_kind(items)[fp]), "by": clip(scrub(str(user or "").strip()) or "someone", 80)}
        save_marks(marks)
        same = sum(1 for e in items if fingerprint(e) == fp)
    print("log", "reopened" if reopen else "resolved", fp, "by", clip(scrub(str(user or "")), 80), flush=True)
    return {"fingerprint": fp, "status": "open" if reopen else "resolved", "entries": same}


def latest(e):
    return e.get("last_at") or e["at"]


def read(source=None, since=None, q=None, limit=200, before=None, status="open", before_id=None):
    """Newest first, filtered. `counts` is per source for the same time window, search and status, so the tabs can show them;
    `status_counts` is open, resolved and all for the same window, search and source."""
    with LOCK:
        items, marks = load(), load_marks()
    cutoff = time.time() - MAX_DAYS * 86400
    items = [e for e in items if (e.get("last_at") or e["at"]) >= cutoff]
    if since:
        items = [e for e in items if (e.get("last_at") or e["at"]) >= since]
    if q:
        words = q.lower().split()
        fields = ("what", "message", "repo", "model", "sha", "trace")
        items = [e for e in items if all(any(w in str(e.get(f) or "").lower() for f in fields) or w.lstrip("#") == str(e.get("number")) for w in words)]
    items = [with_status(e, marks) for e in items]
    in_source = [e for e in items if not source or e.get("source") == source]
    status_counts = {"open": sum(e["status"] == "open" for e in in_source), "resolved": sum(e["status"] == "resolved" for e in in_source), "all": len(in_source)}
    if status in ("open", "resolved"):
        items = [e for e in items if e["status"] == status]
    counts = {s: 0 for s in SOURCES}
    for e in items:
        counts[e.get("source") if e.get("source") in counts else "server"] += 1
    if source:
        items = [e for e in items if e.get("source") == source]
    items.reverse()  # the file is in the order things happened, so this keeps errors from the same millisecond newest first
    items.sort(key=latest, reverse=True)
    if before:
        cut = next((i for i, e in enumerate(items) if e["id"] == before_id), None) if before_id else None
        items = items[cut + 1:] if cut is not None else [e for e in items if latest(e) < before]
    page = items[:limit]
    return {"entries": page, "more": len(items) > len(page), "counts": counts, "total": sum(counts.values()), "sources": SOURCES,
            "status": status if status in STATUSES else "open", "status_counts": status_counts, "retention": {"max_entries": MAX_ENTRIES, "max_days": MAX_DAYS}}


def number_arg(params, name, cast=float):
    raw = params.get(name, "")
    if not raw:
        return None
    try:
        value = cast(raw)
    except ValueError:
        raise ValueError(f"bad {name}")
    if value != value or value < 0:  # NaN or negative
        raise ValueError(f"bad {name}")
    return value


def get_route(query):
    import urllib.parse
    params = {k: v[-1] for k, v in urllib.parse.parse_qs(query, keep_blank_values=True).items()}
    source = params.get("source") or None
    if source is not None and source not in SOURCES:
        return 400, {"error": "unknown source"}
    try:
        since, before = number_arg(params, "since"), number_arg(params, "before")
        limit = number_arg(params, "limit", int) or 200
    except ValueError as exc:
        return 400, {"error": scrub(str(exc))}
    status = params.get("status") or "open"
    if status not in STATUSES:
        return 400, {"error": "unknown status"}
    before_id = params.get("before_id") or None
    if before_id is not None and not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", before_id):
        return 400, {"error": "bad before_id"}
    q = params.get("q", "")[:200].strip() or None
    return 200, read(source, since, q, max(1, min(limit, PAGE_MAX)), before, status, before_id)


def resolve_batch(entry_ids, user):
    with LOCK:
        items = {e["id"]: e for e in load()}
        marks = load_marks()
        matched = [items[i] for i in entry_ids if i in items]
        fingerprints = {fingerprint(e) for e in matched if with_status(e, marks)["status"] == "open"}
        newest = newest_by_kind(items.values())
        actor = clip(scrub(str(user or "").strip()) or "someone", 80)
        if fingerprints:
            marks.update({fp: {"at": resolution_time(newest[fp]), "by": actor} for fp in fingerprints})
            save_marks(marks)
    print("log bulk resolved", len(fingerprints), "by", actor, flush=True)
    return {"resolved": len(fingerprints), "missing": len(entry_ids) - len(matched),
            "unchanged": sum(fingerprint(e) not in fingerprints for e in matched)}


def valid_id(entry_id):
    return isinstance(entry_id, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,64}", entry_id)


def post_route(body):
    """Change one log issue or resolve selected issues in a batch. The actor comes from sign-in."""
    action, entry_id = body.get("action"), body.get("id")
    if action == "resolve_batch":
        ids = body.get("ids")
        if not isinstance(ids, list) or not 1 <= len(ids) <= MAX_ENTRIES or not all(valid_id(i) for i in ids):
            raise ValueError("bad ids")
        return 200, resolve_batch(dict.fromkeys(ids), body.get("_user"))
    if action not in ("resolve", "reopen"):
        raise ValueError("action must be resolve, reopen or resolve_batch")
    if not valid_id(entry_id):
        raise ValueError("bad id")
    out = resolve(entry_id, body.get("_user"), reopen=action == "reopen")
    return (200, out) if out else (404, {"error": "That entry is no longer in the log."})


def print_scrubbed(kind, exc, tb):
    """Write the traceback to stderr with secrets removed, in place of the default hooks, which would print the raw exception text."""
    try:
        sys.stderr.write(scrub("".join(traceback.format_exception(kind, exc, tb))))
        sys.stderr.flush()
    except Exception:
        pass


def install():
    """Record errors nothing else caught: the main thread's (sys.excepthook) and every background thread's (threading.excepthook).
    The previous hooks are kept only for KeyboardInterrupt and SystemExit; any other error is printed scrubbed, once."""
    old_sys, old_thread = sys.excepthook, threading.excepthook

    def on_main(kind, exc, tb):
        if issubclass(kind, KeyboardInterrupt):
            return old_sys(kind, exc, tb)
        report("server", "Unhandled error", exc.with_traceback(tb) if exc is not None else None)
        print_scrubbed(kind, exc, tb)

    def on_thread(args):
        if issubclass(args.exc_type, SystemExit):
            return old_thread(args)
        name = args.thread.name if args.thread else "a background thread"
        report("server", f"Unhandled error in {name}", args.exc_value)
        print_scrubbed(args.exc_type, args.exc_value, args.exc_traceback)
    sys.excepthook, threading.excepthook = on_main, on_thread


ROUTES = {"/review/api/logs": get_route}
POST_ROUTES = {"/review/api/logs": post_route}
