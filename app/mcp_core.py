"""Shared parts of the MCP server: tool entries, argument checks, secrets, scrubbing and bounded HTTP."""
import contextlib
import contextvars
import ipaddress
import json
import os
import re
import time
import urllib.error
import urllib.request
from pathlib import Path

import errorlog

PR = None
EMBEDDED = False  # True inside the review server, which keeps PR.REPOS current itself
CALLER = contextvars.ContextVar("caller", default=None)
OWNER = contextvars.ContextVar("owner", default=False)
DIRECTOR = contextvars.ContextVar("director", default=False)
CLIENT_IP = contextvars.ContextVar("client_ip", default="")
AUDIT_KEYS = ("repo", "number", "model", "effort", "team", "identifier", "finding_id", "state", "priority", "limit", "name", "role", "path", "channel", "since_id", "reply_to", "id", "agent_id", "graph", "scope", "file", "symbol", "query", "ref", "start_line", "end_line")
MAX_BODY = 2_000_000


def is_public_ip(raw):
    try:
        addr = ipaddress.ip_address(str(raw or "").strip())
    except ValueError:
        return False
    return (getattr(addr, "ipv4_mapped", None) or addr).is_global
OUT_MAX = 60_000
SECRET_SOURCES = (("LINEAR_API_KEY", "linear-api-key"), ("ANTHROPIC_API_KEY", "anthropic-api-key"), ("OPENCODE_API_KEY", "opencode-api-key"),
                  ("META_API_KEY", "meta-api-key"), (None, "proxy-secret"), (None, "github-token"), (None, "claude-oauth-token"))
LINEAR_KEY_RE = re.compile(r"lin_(?:api|oauth)_[A-Za-z0-9_-]{8,}")
REPO_PATTERN = r"^[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}$"
NUMBER = {"type": "integer", "minimum": 1, "maximum": 10_000_000, "description": "Pull request number."}
REPO = {"type": "string", "pattern": REPO_PATTERN, "maxLength": 201, "description": "Repository as owner/name; must be one the server reviews."}


class ToolError(Exception):
    """A failure whose message is safe and useful to show the model."""


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


OPENER = urllib.request.build_opener(NoRedirect)


def host():
    global PR
    if PR is None:
        import pr_review
        PR = pr_review
    return PR


def secret(env, name):
    value = os.environ.get(env, "").strip() if env else ""
    if value:
        return value
    try:
        return (Path(os.environ.get("SECRETS_DIR", "/run/secrets")) / name).read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def secret_values():
    found = [secret(env, name) for env, name in SECRET_SOURCES]
    return sorted({part for value in found for part in [value, *value.split()] if len(part) >= 8}, key=len, reverse=True)


def scrub(text):
    return LINEAR_KEY_RE.sub(errorlog.REMOVED, errorlog.scrub(text, errorlog.secret_values() + secret_values()))


def hide(text):
    for value in secret_values() + errorlog.secret_values():
        text = text.replace(value, errorlog.REMOVED)
    return text


def leaks(text):
    return bool(LINEAR_KEY_RE.search(text)) or any(v in text for v in secret_values()) or host().leaks_secret(text)


def audit(login, tool, args, refused=False):
    """One line in the server's audit format, `audit <login> <route> <fields>`, with the caller's GitHub login and none of the free text."""
    shown = {k: args[k][:200] if isinstance(args[k], str) else args[k] for k in AUDIT_KEYS if isinstance(args, dict) and isinstance(args.get(k), (int, str)) and (isinstance(args[k], str) or len(str(args[k])) <= 80)}
    print("audit refused" if refused else "audit", re.sub(r"[^A-Za-z0-9-]", "?", str(login))[:40], "/review/mcp", tool, scrub(json.dumps(shown))[:400], flush=True)
    try:
        import mission_control
        target = str(shown.get("repo") or shown.get("id") or shown.get("name") or shown.get("path") or shown.get("graph") or "")
        mission_control.record_audit(
            actor=str(login or "unknown"),
            source="mcp",
            action=str(tool or ""),
            target=target[:120],
            summary=scrub(json.dumps(shown))[:240] if shown else str(tool or ""),
            refused=bool(refused),
        )
    except Exception:
        pass


def render(result):
    text = hide(json.dumps(result, separators=(",", ":"), ensure_ascii=False))
    if len(text) > OUT_MAX:
        text = json.dumps({"truncated": True, "partial": text[:OUT_MAX - 100]}, separators=(",", ":"), ensure_ascii=False)
    return text


def http(req, timeout, limit=MAX_BODY, seen=None):
    """(status, body bytes). A redirect is returned, not followed, so a header never goes to another host. seen gets a 2xx reply's headers, lower-cased."""
    try:
        with OPENER.open(req, timeout=timeout) as resp:
            status, raw = resp.status, resp.read(limit + 1)
            if seen is not None:
                seen.update((name.lower(), value) for name, value in resp.headers.items())
    except urllib.error.HTTPError as exc:
        status = exc.code
        try:
            raw = exc.read(limit + 1)
        except OSError:
            raw = b""
    except (urllib.error.URLError, OSError, ValueError) as exc:
        reason = getattr(exc, "reason", exc)
        raise ToolError(f"the request failed: {type(reason).__name__}") from None
    if len(raw) > limit:
        raise ToolError("the response is larger than the size limit")
    return status, raw


def parse_json(raw, what):
    try:
        data = json.loads(raw)
    except ValueError:
        raise ToolError(f"{what} sent a reply that is not JSON") from None
    return data


def one(name, spec, value):
    kind = spec["type"]
    ok = {"string": isinstance(value, str), "integer": isinstance(value, int) and not isinstance(value, bool), "number": isinstance(value, (int, float)) and not isinstance(value, bool), "boolean": isinstance(value, bool), "array": isinstance(value, list), "object": isinstance(value, dict)}[kind]
    if not ok:
        raise ToolError(f"{name} must be a {kind}")
    if kind == "string":
        if not spec.get("minLength", 0) <= len(value) <= spec.get("maxLength", 1 << 30):
            raise ToolError(f"{name} must be {spec.get('minLength', 0)} to {spec.get('maxLength', 'any number of')} characters")
        if "enum" in spec and value not in spec["enum"]:
            raise ToolError(f"{name} must be one of: " + ", ".join(spec["enum"]))
        if "pattern" in spec and not re.fullmatch(spec["pattern"], value):
            raise ToolError(f"{name} has the wrong format")
    elif kind in ("integer", "number"):
        if not spec.get("minimum", -(1 << 62)) <= value <= spec.get("maximum", 1 << 62):
            raise ToolError(f"{name} must be between {spec.get('minimum')} and {spec.get('maximum')}")
    elif kind == "array":
        if len(value) > spec.get("maxItems", 1 << 30):
            raise ToolError(f"{name} has more than {spec['maxItems']} items")
        for item in value:
            one(name + "[]", spec["items"], item)
    elif kind == "object":
        props = spec.get("properties") or {}
        missing = [k for k in spec.get("required", ()) if k not in value]
        if missing:
            raise ToolError(f"{name} missing field(s): " + ", ".join(missing))
        for k, v in value.items():
            if k in props:
                one(f"{name}.{k}", props[k], v)


def check(schema, args):
    args = {} if args is None else args
    if not isinstance(args, dict):
        raise ToolError("arguments must be an object")
    props = schema["properties"]
    extra = sorted(str(k)[:40] for k in set(args) - set(props))
    if extra:
        raise ToolError("unknown argument(s): " + ", ".join(extra[:5]))
    missing = [k for k in schema.get("required", ()) if k not in args]
    if missing:
        raise ToolError("missing argument(s): " + ", ".join(missing))
    for name, value in args.items():
        one(name, props[name], value)
    return args


def tool(name, description, props, required, fn, write=False, destructive=False, idempotent=False, open_world=True, feedback=False, audience=None):
    """feedback: a write any signed-in caller may make, because the review server checks it itself (disproval.check_request)."""
    hints = {"readOnlyHint": not write, "destructiveHint": destructive, "idempotentHint": idempotent or not write, "openWorldHint": open_world}
    schema = {"type": "object", "properties": props, "required": list(required), "additionalProperties": False}
    entry = {"name": name, "description": description, "inputSchema": schema, "annotations": hints, "fn": fn, "audience": audience}
    if feedback:
        entry["feedback"] = True
    return entry


def repo_arg(value):
    pr = host()
    if not EMBEDDED:
        pr.repos.refresh()
    for name in pr.REPOS:
        if name.lower() == value.lower():
            return name
    raise ToolError("unknown repository; the server reviews: " + (", ".join(pr.REPOS) or "(none configured)"))


import threading

_MEM_LOCKS = {}
_MEM_LOCKS_GUARD = threading.Lock()


def _mem_lock(path):
    key = str(path.resolve()) if hasattr(path, "resolve") else str(path)
    with _MEM_LOCKS_GUARD:
        lk = _MEM_LOCKS.get(key)
        if lk is None:
            lk = _MEM_LOCKS[key] = threading.RLock()
        return lk


@contextlib.contextmanager
def file_lock(path, wait=30, stale=15, shared=False):
    """Per-path lock: uses an in-process RLock when embedded in the review server (no busy-wait or stale lock files),
    and adds a cross-process lock file only when running as a standalone MCP process."""
    ml = _mem_lock(path)
    if not ml.acquire(timeout=wait):
        raise ToolError("another call is writing the same file; try again in a moment")
    if EMBEDDED and not shared:
        try:
            yield
        finally:
            ml.release()
        return
    lock = path.with_suffix(".lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    end = time.monotonic() + wait
    try:
        while True:
            try:
                os.close(os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
                break
            except FileExistsError:
                try:
                    if time.time() - lock.stat().st_mtime > stale:
                        lock.unlink()
                        continue
                except OSError:
                    pass
                if time.monotonic() > end:
                    raise ToolError("another call is writing the same file; try again in a moment") from None
                time.sleep(0.05)
        try:
            yield
        finally:
            with contextlib.suppress(OSError):
                lock.unlink()
    finally:
        ml.release()
