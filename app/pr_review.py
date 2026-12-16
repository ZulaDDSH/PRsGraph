#!/usr/bin/env python3
import base64
import gzip
import hashlib
import hmac
import http.client
import io
import math
import collections
import itertools
import contextlib
import codegraph_builds
import codegraph_store
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from comment_format import MAX_COMMENT, REVIEWER, TRUNCATED_NOTE, comment_body, sanitize_comment
import access
import activity
import appauth
import autofix
import board
import checkout_storage
import disproval
import errorlog
import features_api
import findings
import explaincheck
import fixcheck
import freshness
import grading
import gate
import goals
import oneoff_audit
import radicle_audit
import api_boundary_guard
import api_boundary_audit
import doorway_guard
import feature_complete_guard
import hygiene_guard
import doorway_audit
import fo4ide_boundary_guard
import fo4ide_boundary_audit
import spaghetti_guard
import spaghetti_audit
import bloat_audit
import brain
from dashboard import render_dashboard, security_policy
import history
import merged
import one_off_scan
import isolation
import knowledge
import learning
import mcp_agents
import claude_accounts
import mcp_core
import mcp_http
import mcp_linear
import mcp_oauth
import memory_brain
import pacing
import opencode_direct
import presets
import progress
import readcap
import remote
import ready
import ci_live
import radicle_guard
import regression
import repos
import review_comments
import review_threads
import director_deputy
import pr_bundle
import re_library
import study_loop
import chat
import checklist
import coderabbit
import reviewer
import suggestions
import webhook
import zen
import usage as quota  # the Usage menu (named quota here: "usage" is the token count below)
__all__ = ["MAX_COMMENT", "REVIEWER", "TRUNCATED_NOTE", "sanitize_comment"]  # read by commands.py through PR

# REPOS in .env, then the repositories added in Settings > Repositories (repos.py). REPOS is rebuilt in place by repos.refresh().
ENV_REPOS = [r.strip() for r in os.environ.get("REPOS", "").split(",") if r.strip()]
REPOS = list(ENV_REPOS)
DATA = Path(os.environ.get("DATA_DIR", "/work"))
SECRETS = Path(os.environ.get("SECRETS_DIR", "/run/secrets"))
CLAUDE = os.environ.get("CLAUDE_BIN", "/opt/claude/.local/bin/claude")
ALLOWED_USERS = {u.strip().lower() for u in os.environ.get("ALLOWED_USERS", "nomad").split(",") if u.strip()}
# GitHub logins that may see and change Settings (settings, reviewer notes, presets, repositories, the Learning page's switches).
# Empty: nobody may, so a server that forgot to set it is locked rather than open to every developer.
SETTINGS_OWNERS = {u.strip().lower().lstrip("@") for u in os.environ.get("SETTINGS_OWNERS", "").split(",") if u.strip()}
PORT = int(os.environ.get("PORT", "8091"))
CLAUDE_MODELS = ("sonnet", "opus", "haiku")
META_MODELS = {"ember_1_1": "muse-ember-1.1"}
MODEL_LABEL = {"sonnet": "Sonnet 5.5", "opus": "Opus 5.5", "haiku": "Haiku 5.5", "ember_1_1": "Ember 1.1"}
META_BASE_URL = os.environ.get("META_BASE_URL", "https://api.meta.ai").strip().rstrip("/")
OPENCODE_BASE_URL = os.environ.get("OPENCODE_BASE_URL", "https://opencode.ai/inference/go").strip().rstrip("/")
OPENCODE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,79}$")
OPENCODE_MAX_MODELS = 20


def opencode_models(raw, known=None):
    """Dashboard key -> OpenCode model id, from the comma-separated OPENCODE_MODELS list.

    Keys are "oc_" plus the id with every other character turned into "_", so they fit the file names, comment markers and history ids
    that already use the Claude model names. `known` ({key: model id} of every model configured before): an id whose key already belongs
    to another model id gets a short hash after the key, so two ids never share one reviewer identity.
    """
    known, out = known or {}, {}
    for item in (raw or "").split(","):
        model_id = item.strip()
        for prefix in ("opencode-go/", "opencode/"):
            if model_id.startswith(prefix):
                model_id = model_id[len(prefix):]
        if not model_id:
            continue
        key = "oc_" + re.sub(r"[^a-z0-9]+", "_", model_id.lower()).strip("_")
        if known.get(key, model_id) != model_id or out.get(key, model_id) != model_id:
            key += "_" + hashlib.sha1(model_id.encode("utf-8")).hexdigest()[:8]
        if not OPENCODE_ID_RE.match(model_id) or known.get(key, model_id) != model_id or key in out or len(out) >= OPENCODE_MAX_MODELS:
            print("ignoring OpenCode model", repr(model_id[:80]), flush=True)
            continue
        out[key] = model_id
    return out


REVIEWER_LETTERS = "DEFGHIJKLMNOPQRSTUVWXYZ"


def unique_identity_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate reviewer identity key")
        result[key] = value
    return result


def valid_reviewer_identities(saved):
    if not isinstance(saved, dict) or not all(isinstance(saved.get(name), dict) for name in ("models", "letters")):
        return False
    models, letters = saved["models"], saved["letters"]
    return (all(isinstance(k, str) and re.fullmatch(r"oc_[a-z0-9]+(?:_[a-z0-9]+)*", k) and isinstance(v, str) and OPENCODE_ID_RE.fullmatch(v)
                for k, v in models.items())
            and all(k in models and isinstance(v, str) and len(v) == 1 and v in REVIEWER_LETTERS for k, v in letters.items())
            and len(set(letters.values())) == len(letters)
            and (len(letters) == len(REVIEWER_LETTERS) or set(letters) == set(models)))


def resolve_reviewers(raw, path):
    """(model keys, reviewer letters, model ids) for the OPENCODE_MODELS list. Every key, its model id and its letter are kept in `path`, so a
    reviewer keeps its identity when the list is reordered, shortened or changed, and no letter is handed to another model afterwards."""
    damaged = False
    try:
        saved = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique_identity_pairs)
    except FileNotFoundError:
        saved = {"models": {}, "letters": {}}
    except (OSError, ValueError):
        saved, damaged = {}, True
    if not valid_reviewer_identities(saved):
        saved, damaged = {}, True
    if damaged:
        print("the reviewer identity file is unreadable: OpenCode reviewers stay off and the file is left as it is until it is repaired or removed", path, flush=True)
        return {}, {}, {}
    old = {name: dict(saved[name]) for name in ("models", "letters")}
    models = opencode_models(raw, old["models"])
    letters = dict(old["letters"])
    for key in models:
        free = [c for c in REVIEWER_LETTERS if c not in letters.values()]
        if key not in letters and free:
            letters[key] = free[0]
    ids = dict(old["models"], **models)
    if (ids, letters) != (old["models"], old["letters"]):
        tmp = path.with_name(path.name + ".tmp")
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp.write_text(json.dumps({"models": ids, "letters": letters}), encoding="utf-8")
            tmp.replace(path)
        except OSError as exc:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            print("could not save the reviewer identities; OpenCode reviewers stay off", exc, flush=True)
            return {}, old["letters"], old["models"]
    return models, letters, ids


OPENCODE_MODELS, _LETTERS, KNOWN_MODEL_IDS = resolve_reviewers(os.environ.get("OPENCODE_MODELS", ""), DATA / "reviewers.json")
MODELS = CLAUDE_MODELS + tuple(META_MODELS) + tuple(OPENCODE_MODELS)
for _key, _letter in _LETTERS.items():
    REVIEWER.setdefault(_key, _letter)
EFFORTS = ("low", "medium", "high")
DEFAULTS = {"default_model": "sonnet", "default_effort": "medium", "auto_post": True, "verify": True, "auto_review": False, "auto_review_merged": False, "skip_draft_auto_review": False, "high_risk_claude": False, "enforce_draft": False,
            "auto_commit_suggestions": False,
            "inline_suggestions": True, "followup_min_severity": "medium", "edit_comment_in_place": False, "comment_style": "board",
            "opencode_checker": "sonnet", "check_min_severity": "medium", "check_strictness": "strict", "audit_every": 0, "claude_cap": 50_000, "ready_status": True, "ready_allows": "none"}
SETTING_VALID = {"opencode_checker": lambda v: v in grading.CHECKERS, "check_strictness": lambda v: v in grading.STRICTNESS, "check_min_severity": lambda v: v in findings.SEVERITIES,
                 "audit_every": lambda v: v in grading.AUDIT_EVERY, "claude_cap": lambda v: v in grading.CAPS, "inline_suggestions": lambda v: isinstance(v, bool), "edit_comment_in_place": lambda v: isinstance(v, bool), "comment_style": lambda v: v in COMMENT_STYLES, "followup_min_severity": lambda v: v in findings.SEVERITIES, "default_model": lambda v: v in MODELS, "default_effort": lambda v: v in EFFORTS, "auto_post": lambda v: isinstance(v, bool),
                 "verify": lambda v: isinstance(v, bool), "auto_review": lambda v: isinstance(v, bool), "auto_review_merged": lambda v: isinstance(v, bool), "skip_draft_auto_review": lambda v: isinstance(v, bool), "high_risk_claude": lambda v: isinstance(v, bool), "enforce_draft": lambda v: isinstance(v, bool),
                 "auto_commit_suggestions": lambda v: isinstance(v, bool),
                 "ready_status": lambda v: isinstance(v, bool), "ready_allows": lambda v: v in ready.ALLOWS}
REVIEWER_KINDS = ("opencode", "meta", "claude")
COMMENT_STYLES = ("board", "separate")
# The reviewer picks (reviewer_picks). default_model follows from them and is still accepted when saved.
PICK_VALID = {"default_reviewer": lambda v: v in REVIEWER_KINDS and (v in ("claude", "meta") or bool(OPENCODE_MODELS)), "opencode_model": lambda v: v in OPENCODE_MODELS,
              "helper_model": lambda v: v == "" or v in OPENCODE_MODELS,
              "meta_model": lambda v: v in META_MODELS, "claude_model": lambda v: v in CLAUDE_MODELS}
MARKER = "<!-- pr-review -->"
MAX_DIFF = 180_000
CLAUDE_TIMEOUT = 900
OPENCODE_EXPLORE_TIMEOUT = int(os.environ.get("OPENCODE_EXPLORE_TIMEOUT", "300"))
OPENCODE_CALL_TIMEOUT = 300
OPENCODE_SLOT = threading.BoundedSemaphore(max(1, int(os.environ.get("OPENCODE_CALLS", "4"))))
GIT_TIMEOUT = 300
MAX_TURNS = 15
MAX_CHECKOUT_BYTES = 2_000_000_000
MAX_CHECKOUT_DISK = 2 * MAX_CHECKOUT_BYTES
CHECKOUT_QUOTA = 6_000_000_000
CHECKOUT_MIN_FREE = 500_000_000
CHECKOUT_POLL = 1.0
READ_TOOLS = "Read,Grep,Glob"
NOTES_MAX = 12000
NOTE_MAX = 2000
RATINGS = ("good", "partly", "wrong")
CLAUDE_SETTINGS = json.dumps({"permissions": {"deny": [f"Read(//{d})" for d in ("run/secrets/**", "home/claude/**", "app/**", "proc/**", "etc/**", "root/**", "tmp/**", "work/reviews/**", "work/commands/**", "work/history/**", "work/notes/**", "work/findings/**", "work/learnings/**", "work/learning-data/**", "work/logs/**", "work/feedback.jsonl", "work/grades.jsonl", "work/settings.json", "work/usage-seen.json")]}})
STATE_DENY = ("work/brain/**", "work/repos.json", "work/reviewers.json", "work/gate.json", "work/ready.json", "work/auto_since", "work/auto_merged_since", "work/oneoff-audit/**", "work/radicle-audit/**", "work/boundary-audit/**", "work/spaghetti-audit/**", "work/doorway-audit/**", "work/fo4ide-boundary-audit/**")


def checkout_root():
    return Path(os.environ["CHECKOUT_DIR"]) if os.environ.get("CHECKOUT_DIR") else DATA / "checkouts"


def isolation_layout():
    return {"data": DATA, "checkouts": checkout_root(), "private": [Path(os.environ.get("HOME", "/home/claude"))], "secrets": SECRETS, "binary": CLAUDE}


def claude_portable():
    return bool(read_secret("claude-oauth-token")) or not configured()["claude"]


def checkout_refusal():
    return isolation.no_checkout(bool(read_secret("claude-oauth-token")), configured()["claude"], isolation_layout())


def reviewer_settings(cwd=None):
    """The Claude Code settings of one review: CLAUDE_SETTINGS and STATE_DENY, all of DATA when the checkouts live outside it (CHECKOUT_DIR), and
    every other checkout that exists now, so a review cannot ask its read tools for another review's source."""
    root, deny = checkout_root(), json.loads(CLAUDE_SETTINGS)["permissions"]["deny"]
    paths = list(STATE_DENY)
    if not root.is_relative_to(DATA):
        paths.append(DATA.as_posix().lstrip("/") + "/**")
    if cwd and root.is_dir() and Path(cwd).parent == root:
        paths += [p.as_posix().lstrip("/") + "/**" for p in sorted(root.iterdir()) if p != Path(cwd)]
    return json.dumps({"permissions": {"deny": deny + [f"Read(//{p})" for p in paths if f"Read(//{p})" not in deny]}, "hooks": readcap.hooks()})


PR_CACHE_SECONDS = 60
# GitHub answers a request that repeats an ETag with 304 and does not count it against the quota, so unchanged data is read for free.
ETAGS, ETAG_LOCK, ETAG_MAX_ENTRIES, ETAG_MAX_BODY = collections.OrderedDict(), threading.Lock(), 1500, 1_000_000
ETAG_MAX_TOTAL = 100_000_000
MAX_API_BYTES = 25_000_000
CACHE_LIMIT = 2000
STATS = {"calls": 0, "cached": 0, "remaining": None, "reset": None}
MAX_PR_PAGES = 30
CI_LINES = 40
PAGE_TRIES = 3
MAX_BODY = 8192
NOTES_BODY = 24 * NOTES_MAX + 1024
QUOTA = {}
QUOTAS = {}
BLOCK = {"until": 0.0, "graphql": 0.0}
BLOCK_ID = {}
BLOCKS = {}
RATE_LOCK = threading.RLock()
STRIKES = {"n": 0, "at": 0.0}
SECONDARY_SECONDS, SECONDARY_MAX = 60.0, float(os.environ.get("GITHUB_SECONDARY_MAX", "300"))
GH_WRITE_LOCK = threading.Lock()
GH_WRITE_AT = [0.0]
GH_WRITE_GAP = float(os.environ.get("GITHUB_WRITE_GAP", "0.5"))
ERROR_BODY_MAX = 8192
SECONDARY_RE = re.compile(r"secondary rate limit|abuse detection", re.I)
LIMIT_RE = re.compile(r"rate limit|abuse detection", re.I)
GQL_DOWN = {}
GQL_RETRY_SECONDS = 300
PULLS_QUERY = (
    "query($owner: String!, $name: String!, $after: String) { repository(owner: $owner, name: $name) { pullRequests(states: OPEN, first: 50, after: $after, "
    "orderBy: {field: UPDATED_AT, direction: DESC}) { pageInfo { hasNextPage endCursor } nodes { number title url isDraft isCrossRepository body updatedAt headRefName baseRefName "
    "headRefOid baseRefOid mergeStateStatus additions deletions changedFiles author { __typename login } labels(first: 30) { nodes { name color } } "
    "comments { totalCount } reviewThreads { totalCount } commits { totalCount } "
    "latest: commits(last: 1) { nodes { commit { oid committedDate author { name user { login } } checkSuites(first: 1) { totalCount } statusCheckRollup { contexts(first: 100) { "
    "pageInfo { hasNextPage } nodes { __typename ... on CheckRun { name status conclusion } ... on StatusContext { context state description } } } } } } } } } } }")


class RateLimited(OSError):
    """GitHub's quota is used up: no call is made until it resets."""
    rate_limited = True

    def __init__(self, message, until=0.0):
        super().__init__(message)
        self.until = until


def resource_of(path):
    return "graphql" if path == "/graphql" else "core"


def blocked_until(resource, ident):
    slot = "until" if resource == "core" else resource
    with RATE_LOCK:
        return max(BLOCKS.get((ident, slot), 0.0), BLOCKS.get(("*", slot), 0.0))


def quota_for(resource, ident=None):
    with RATE_LOCK:
        q = QUOTAS.get((ident, resource)) if ident else None
        if q is None:
            current = QUOTA.get(resource) or {}
            q = current if not ident or not current.get("id") or current["id"] == ident else {}
        return dict(q)


def number(value):
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if math.isfinite(out) else None


def error_body(exc):
    """The start of an HTTP error's body, put back so whoever reads the error next still gets it."""
    try:
        raw = exc.read(ERROR_BODY_MAX)
    except Exception:
        return b""
    exc.fp = io.BytesIO(raw)
    exc.read = exc.fp.read
    return raw


def limited_until(exc, now, body=b""):
    """When the quota comes back, if this HTTP error says it ran out (403 or 429 with a Retry-After, no calls left, or a body naming the secondary limit), else None."""
    headers = getattr(exc, "headers", None)
    if headers is None or getattr(exc, "code", None) not in (403, 429):
        return None
    retry = number(headers.get("Retry-After"))
    if retry is not None:
        return min(now + max(retry, 1.0), sys.float_info.max)
    if headers.get("X-RateLimit-Remaining") == "0":
        reset = number(headers.get("X-RateLimit-Reset"))
        return now + 120.0 if reset is None else max(reset, now + 1.0)
    if exc.code == 429 or SECONDARY_RE.search(body.decode("utf-8", "replace")):
        return now + SECONDARY_SECONDS
    return None


def shared_limit(headers):
    """A limit that is not a plain used-up primary quota may cover REST and GraphQL together."""
    return not (headers.get("X-RateLimit-Remaining") == "0" and not headers.get("Retry-After"))


def graphql_limit(body, headers, now, ident=None):
    """(until, shared) when a GraphQL answer with HTTP 200 reports a rate limit in its errors, else None."""
    if b"errors" not in body:
        return None
    try:
        errors = json.loads(body).get("errors")
    except (ValueError, AttributeError):
        return None
    found = shared = False
    for err in errors if isinstance(errors, list) else []:
        if isinstance(err, dict):
            text = str(err.get("message") or "")
            hit = err.get("type") == "RATE_LIMITED" or bool(LIMIT_RE.search(text))
            found, shared = found or hit, shared or (hit and bool(SECONDARY_RE.search(text)))
    if not found:
        return None
    retry = number(headers.get("Retry-After"))
    if shared or retry is not None:
        return min(now + max(retry if retry is not None else SECONDARY_SECONDS, 1.0), sys.float_info.max), shared
    reset = number(headers.get("X-RateLimit-Reset")) or number(quota_for("graphql", ident).get("reset")) or 0.0
    return max(reset, now + 60.0), False


def trip(resource, until, shared, ident, now):
    """Open the breaker for the pool that ran out (both pools for a secondary limit, which GitHub may share), tied to the token that hit it, and
    return when calls resume. A secondary limit that returns within two hours of the last one doubles the wait (one minute at least, one hour at most).
    The first opening is recorded once on the Logs page."""
    slots = ("until", "graphql") if shared else ("until" if resource == "core" else resource,)
    with RATE_LOCK:
        fresh = any(blocked_until("core" if slot == "until" else slot, ident) <= now for slot in slots)
        if shared and fresh:
            STRIKES["n"] = STRIKES["n"] + 1 if now - STRIKES["at"] < 2 * SECONDARY_MAX else 1
            STRIKES["at"] = now
            until = max(until, now + min(SECONDARY_SECONDS * 2 ** (STRIKES["n"] - 1), SECONDARY_MAX))
        for slot in slots:
            key = ("*" if shared else ident, slot)
            BLOCKS[key] = max(BLOCKS.get(key, 0.0), until)
        show_blocked(ident)
        held = blocked_until(resource, ident)
    if fresh:
        try:
            resume = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(held)) + " UTC"
        except (OverflowError, OSError, ValueError):
            resume = "the time requested by GitHub"
        errorlog.report("github", "GitHub rate limit reached", level="error", message="GitHub %s calls are paused until %s%s" % (
            "REST and GraphQL" if shared else "REST" if resource == "core" else resource, resume,
            " (secondary limit)" if shared else ""))
    return held


def show_blocked(ident):
    with RATE_LOCK:
        for slot in BLOCK:
            BLOCK[slot] = blocked_until("core" if slot == "until" else slot, ident)
            BLOCK_ID[slot] = ident


CHECKS_CACHE_SECONDS = 300
DETAIL_SECONDS = 600
MAX_BATCH = 25
MAX_QUEUE = 40
DETAIL_WORKERS = 4
REVIEW_WORKERS = max(1, int(os.environ.get("REVIEW_WORKERS", "3")))
CHECK_FAILED = {"failure", "timed_out", "action_required"}
CHECK_PASSED = {"success", "neutral", "skipped"}
CHECK_RUNNING = {"queued", "in_progress", "waiting", "pending", "requested"}

PRS = {"at": 0.0, "data": [], "errors": {}}
PRS_LOCK = threading.Lock()
PRS_CONFIG_LOCK = threading.Lock()
RUNNING = {}
RUN_LOCK = threading.Lock()
JOBS = queue.Queue()
QUEUE = []
SEQ = itertools.count(1)
CLAUDE_SLOTS = max(0, int(os.environ.get("CLAUDE_SLOTS", "5")))
CLAUDE_SLOT = threading.Semaphore(max(1, CLAUDE_SLOTS))
CANCELLED = set()
CLAUDE_JOBS = queue.Queue()
ACTIVE_CHECKOUTS = set()
CHECKOUT_SHAS = {}
CHECKOUT_LOCK = threading.Lock()
REPO_CACHE_LOCKS = {}


def repo_cache_lock(repo):
    with CHECKOUT_LOCK:
        lock = REPO_CACHE_LOCKS.get(repo)
        if lock is None:
            lock = REPO_CACHE_LOCKS[repo] = threading.Lock()
        return lock
COMMAND_BACKLOG = lambda: 0
COMMAND_WAITING = lambda: []
DETAILS = {}
CHECKS = {}
CHECKS_REASON = {}
FILE_LOCK = threading.RLock()
POST_LOCK = threading.RLock()


class Busy(Exception):
    pass


class SettingsConflict(Exception):
    pass


class Missing(Exception):
    pass


class CIFailed(Missing):
    """The pull request's CI is failing: a review is not needed yet and is refused unless the person asked for it anyway."""


def ci_failing(pr):
    return pr.get("checks") == "failure" or CHECKS.get((pr["repo"], pr["sha"]), (0, None))[1] == "failure"


def ci_running(pr):
    return pr.get("checks") == "pending" or CHECKS.get((pr["repo"], pr["sha"]), (0, None))[1] == "pending"


class Job(tuple):
    """(repo, number, sha, model, effort) of a queued review, with the id of this attempt: a cancel names one attempt, never a later one for the same key."""
    attempt = None
    waits = 0
    retries = 0
    local_only = False


class Superseded(Exception):
    pass


def read_secret(name):
    if name == "claude-oauth-token":
        handled, tok = claude_accounts.active_token()
        if handled:
            return tok
    try:
        return (SECRETS / name).read_text().strip()
    except OSError:
        return ""


def opencode_key():
    return read_secret("opencode-api-key") or os.environ.get("OPENCODE_API_KEY", "").strip()


def meta_key():
    return read_secret("meta-api-key") or os.environ.get("META_API_KEY", "").strip()


def provider_of(model):
    return "opencode" if model in OPENCODE_MODELS else "meta" if model in META_MODELS else "claude"


def configured():
    signed_in = bool(read_secret("claude-oauth-token")) or (Path(os.environ.get("HOME", "/home/claude")) / ".claude" / ".credentials.json").is_file()
    return {"github": bool(read_secret("github-token")) or appauth.enabled(), "claude": signed_in,
            "meta": bool(META_MODELS) and bool(meta_key()),
            "opencode": bool(OPENCODE_MODELS) and bool(opencode_key())}


def opencode_label(model_id):
    return model_id + (" (no longer offered)" if model_id in opencode_direct.GONE else "")


def model_names():
    names = {key: f"{MODEL_LABEL.get(key, model_id)} (Meta)" for key, model_id in META_MODELS.items()}
    names.update({key: f"{opencode_label(model_id)} (OpenCode)" for key, model_id in OPENCODE_MODELS.items()})
    return names


def trim(cache, limit=CACHE_LIMIT):
    """Drop the oldest entries of a dict that gets one entry per commit, so it cannot grow for the lifetime of the service."""
    while len(cache) > limit:
        try:
            cache.pop(next(iter(cache)), None)
        except (RuntimeError, StopIteration):
            break


class _StripAuthRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        new_req = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new_req is not None and urllib.parse.urlsplit(newurl).hostname != urllib.parse.urlsplit(req.full_url).hostname:
            for key in list(new_req.headers):
                if key.lower() == "authorization":
                    del new_req.headers[key]
            for key in list(new_req.unredirected_hdrs):
                if key.lower() == "authorization":
                    del new_req.unredirected_hdrs[key]
        return new_req


_STD_URLOPEN = urllib.request.urlopen
_GH_OPENER = urllib.request.build_opener(_StripAuthRedirect())


def api(path, accept, method="GET", payload=None, as_legacy=False, retry=True, repo=None):
    """One GitHub call. It uses the GitHub App's installation token when secrets/github-app-* exist (appauth.py), else secrets/github-token;
    as_legacy=True always uses the personal token, which GitHub requires for editing or deleting a comment that account wrote."""
    personal = read_secret("github-token")
    if not personal and not appauth.enabled():
        raise Missing("GitHub token is not set on the server")
    headers = {"Accept": accept, "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "pr-review-dashboard"}
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    if data is not None:
        headers["Content-Type"] = "application/json"
    now = time.time()
    resource = resource_of(path)
    with RATE_LOCK:
        shared_until = BLOCKS.get(("*", "until" if resource == "core" else resource), 0.0)
    if shared_until > now:
        raise RateLimited("GitHub rate limit reached, calls resume in %d minutes" % ((shared_until - now) // 60 + 1), shared_until)
    repo = repo or appauth.target(path, payload)
    app_id = read_secret("github-app-id") if not as_legacy and appauth.enabled() else None
    installation = appauth.installation_id(repo, app_id) if app_id else None
    ident = ("app:" + app_id + ":" + installation) if installation else ("token:" + hashlib.sha256(personal.encode("utf-8")).hexdigest()[:16])
    if not installation and not personal:
        raise Missing("GitHub token is not set on the server")
    key = (ident, path, accept)
    show_blocked(ident)
    held = blocked_until(resource, ident)
    if held > now:
        raise RateLimited("GitHub rate limit reached, calls resume in %d minutes" % ((held - now) // 60 + 1), held)
    if pacing.reserved(resource, now, ident):
        raise RateLimited("GitHub quota is kept for people until it resets, so background checks wait", quota_for(resource, ident)["reset"])
    with ETAG_LOCK:
        cached = ETAGS.get(key) if method == "GET" else None
    if cached:
        headers["If-None-Match"] = cached[0]
    app_token = appauth.token(repo, app_id, installation) if installation else None
    if installation and not app_token:
        return api(path, accept, method, payload, True, retry, repo=repo)
    token = app_token or personal
    if not token:
        raise Missing("GitHub token is not set on the server")
    headers["Authorization"] = "Bearer " + token
    req = urllib.request.Request("https://api.github.com" + path, data=data, method=method, headers=headers)
    transient = (http.client.IncompleteRead, http.client.RemoteDisconnected, http.client.BadStatusLine, ConnectionResetError, TimeoutError, urllib.error.URLError)
    attempts = 3 if method == "GET" and retry else 1
    opener = _GH_OPENER.open if urllib.request.urlopen is _STD_URLOPEN else urllib.request.urlopen
    for attempt in range(attempts):
        try:
            if method != "GET" and opener is urllib.request.urlopen and GH_WRITE_GAP > 0:
                with GH_WRITE_LOCK:
                    wait = GH_WRITE_GAP - (time.monotonic() - GH_WRITE_AT[0])
                    if wait > 0:
                        time.sleep(wait)
                    GH_WRITE_AT[0] = time.monotonic()
            with opener(req, timeout=60) as resp:
                body, etag, answered = resp.read(MAX_API_BYTES + 1), resp.headers.get("ETag"), resp.headers
                note_rate(answered, resource, ident)
                pacing.record(method, path, False, resource)
            if len(body) > MAX_API_BYTES:
                raise ValueError(f"GitHub answered {path.split('?')[0]} with more than {MAX_API_BYTES // 1_000_000} MB")
            break
        except urllib.error.HTTPError as exc:
            note_rate(exc.headers, resource, ident)
            free = exc.code == 304 and bool(cached)
            pacing.record(method, path, free, resource)
            if exc.code == 401 and retry and app_token and appauth.invalidate(token):
                return api(path, accept, method, payload, as_legacy, False, repo=repo)
            if free:
                STATS["cached"] += 1
                with ETAG_LOCK:
                    if key in ETAGS:
                        ETAGS.move_to_end(key)
                return cached[1]
            now = time.time()
            until = limited_until(exc, now, error_body(exc) if exc.code in (403, 429) else b"")
            if until:
                held = trip(resource, until, shared_limit(exc.headers), ident, now)
                raise RateLimited("GitHub rate limit reached, calls resume in %d minutes" % ((held - now) // 60 + 1), held) from exc
            if method == "GET" and exc.code in (502, 503, 504) and attempt + 1 < attempts:
                time.sleep(attempt + 1)
                continue
            raise
        except transient:
            if attempt + 1 < attempts:
                time.sleep(attempt + 1)
                continue
            raise
    if resource == "graphql" and app_token and personal and b"Resource not accessible by integration" in body:
        return api(path, accept, method, payload, True, retry, repo=repo)
    if resource == "graphql":
        limit = graphql_limit(body, answered, time.time(), ident)
        if limit:
            now = time.time()
            held = trip(resource, limit[0], limit[1], ident, now)
            raise RateLimited("GitHub GraphQL rate limit reached, calls resume in %d minutes" % ((held - now) // 60 + 1), held)
    if method == "GET" and etag and len(body) <= ETAG_MAX_BODY:
        with ETAG_LOCK:
            ETAGS[key] = (etag, body)
            ETAGS.move_to_end(key)
            total = sum(len(v[1]) for v in ETAGS.values())
            while len(ETAGS) > ETAG_MAX_ENTRIES or (total > ETAG_MAX_TOTAL and len(ETAGS) > 1):
                total -= len(ETAGS.popitem(last=False)[1][1])
    return body


def note_rate(headers, resource="core", ident=None):
    """Count a GitHub call and keep what GitHub says is left of the hour's quota, per pool. A 304 answer to a conditional request is free."""
    with ETAG_LOCK:
        STATS["calls"] += 1
        try:
            remaining, reset = int(headers.get("X-RateLimit-Remaining")), float(headers.get("X-RateLimit-Reset"))
            pool = headers.get("X-RateLimit-Resource") or resource
            if pool == "core":
                STATS["remaining"], STATS["reset"] = remaining, reset
            with RATE_LOCK:
                entry = QUOTAS.setdefault((ident, pool), {}) if ident else QUOTA.setdefault(pool, {})
                entry.update(remaining=remaining, reset=reset)
                if ident:
                    entry["id"] = ident
                if str(headers.get("X-RateLimit-Limit") or "").isdigit():
                    entry["limit"] = int(headers.get("X-RateLimit-Limit"))
                QUOTA[pool] = dict(entry)
        except (AttributeError, TypeError, ValueError):
            pass
        if STATS["calls"] % 200 == 0:
            print("github api:", STATS["calls"], "calls,", STATS["cached"], "answered not-modified (free), quota left", STATS["remaining"], flush=True)


def gh(path, accept="application/vnd.github+json"):
    return api(path, accept)


def gh_write(method, path, payload, as_legacy=False, repo=None):
    return api(path, "application/vnd.github+json", method, payload, as_legacy, repo=repo)


MAX_LIST_PAGES = 100


class Incomplete(RuntimeError):
    pass


def gh_pages(path):
    """Every item of a paginated GitHub list, read page by page. Raises Incomplete when MAX_LIST_PAGES full pages were read and more may follow,
    so a caller never mistakes a cut-off list for the whole one."""
    sep = "&" if "?" in path else "?"
    out = []
    for page in range(1, MAX_LIST_PAGES + 1):
        items = json.loads(gh(f"{path}{sep}per_page=100&page={page}"))
        if not isinstance(items, list):
            return out
        out += items
        if len(items) < 100:
            return out
    raise Incomplete(f"{path} has more than {MAX_LIST_PAGES * 100} items")


def gh_keyed_pages(path, key):
    """Every item of `key` in a paginated GitHub answer that wraps its list in an object (check runs, statuses, workflow runs). Raises Incomplete
    when MAX_LIST_PAGES full pages were read and more may follow."""
    out = []
    for page in range(1, MAX_LIST_PAGES + 1):
        items = json.loads(gh(f"{path}&page={page}"))[key]
        out += items
        if len(items) < 100:
            return out
    raise Incomplete(f"{path.split('?')[0]} has more than {MAX_LIST_PAGES * 100} items")


def check_suites_complete(repo, sha):
    data = json.loads(gh(f"/repos/{repo}/commits/{sha}/check-suites?per_page=1"))
    count = data.get("total_count")
    if not isinstance(count, int) or isinstance(count, bool) or count < 0 or count > 1000:
        raise Incomplete("check-run coverage cannot be established for this commit")


def gh_graphql(query, variables):
    out = json.loads(api("/graphql", "application/vnd.github+json", "POST", {"query": query, "variables": variables}))
    if out.get("errors") or not out.get("data"):
        raise ValueError("GitHub GraphQL error: " + str(out.get("errors"))[:200])
    return out["data"]


def write_json(path, data):
    with FILE_LOCK:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data), encoding="utf-8")
        tmp.replace(path)


LAST_GOOD, UNREADABLE = {}, set()


def read_config(path, valid=None):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or (valid is not None and not valid(data)):
            raise ValueError("it is not the JSON object the server writes")
    except FileNotFoundError:
        LAST_GOOD.pop(path, None)
        UNREADABLE.discard(path)
        return {}
    except (OSError, ValueError) as exc:
        if path not in UNREADABLE:
            UNREADABLE.add(path)
            errorlog.report("server", f"Saved {path.name} cannot be read", exc)
        return LAST_GOOD.get(path)
    UNREADABLE.discard(path)
    LAST_GOOD[path] = data
    return data


def stored_settings():
    keys = ("auto_post", "auto_review", "auto_review_merged", "skip_draft_auto_review", "high_risk_claude", "enforce_draft", "auto_commit_suggestions", "verify", "ready_status", "ready_allows", "comment_style")
    return read_config(DATA / "settings.json", lambda d: all(k not in d or SETTING_VALID[k](d[k]) for k in keys))


def reviewer_picks(raw):
    """Which reviewer runs by default, the model each reviewer uses, and the default_model that follows from them.

    default_reviewer is "opencode", "meta" or "claude"; opencode_model is a key of OPENCODE_MODELS, meta_model one of META_MODELS and claude_model one of CLAUDE_MODELS.
    Settings saved before these existed only have default_model, so each pick falls back to it. With nothing saved, OpenCode reviews when the server lists models."""
    saved = raw.get("default_model")
    first = next(iter(opencode_direct.auto(OPENCODE_MODELS)), "")
    first_meta = next(iter(META_MODELS), "")
    oc = raw.get("opencode_model") if raw.get("opencode_model") in OPENCODE_MODELS else saved if saved in OPENCODE_MODELS else first
    mt = raw.get("meta_model") if raw.get("meta_model") in META_MODELS else saved if saved in META_MODELS else first_meta
    cl = raw.get("claude_model") if raw.get("claude_model") in CLAUDE_MODELS else saved if saved in CLAUDE_MODELS else "sonnet"
    who = raw.get("default_reviewer") if raw.get("default_reviewer") in REVIEWER_KINDS else (
        "opencode" if saved in OPENCODE_MODELS or (saved is None and first) else "meta" if saved in META_MODELS else "claude")
    if who == "opencode" and not oc:
        who = "claude"
    if who == "meta" and not mt:
        who = "claude"
    hlp = raw.get("helper_model") if raw.get("helper_model") in OPENCODE_MODELS else ""
    return {"default_reviewer": who, "opencode_model": oc, "helper_model": hlp, "meta_model": mt, "claude_model": cl,
            "default_model": oc if who == "opencode" else mt if who == "meta" else cl}


def helper_opencode_model(saved=None):
    s = saved if isinstance(saved, dict) else load_settings()
    allowed = opencode_direct.auto(OPENCODE_MODELS)
    for key in (s.get("helper_model"), s.get("opencode_model")):
        if key and key in allowed:
            return key
    return ""


def load_settings():
    saved = stored_settings()
    raw = saved or {}
    out = {k: raw[k] if k in raw and SETTING_VALID[k](raw[k]) else v for k, v in DEFAULTS.items()}
    out.update(reviewer_picks(raw))
    if saved is None:
        out["auto_post"] = False
    return out


def endpoint_host(url):
    """Host and port of an endpoint URL, without any user:password@ part, so a credential in OPENCODE_BASE_URL never reaches the page."""
    try:
        parts = urllib.parse.urlsplit(url)
        return (parts.hostname or "") + (f":{parts.port}" if parts.port else "")
    except ValueError:
        return ""


def providers():
    """What the settings page shows about each provider. Never includes a key or token, only whether one is set."""
    return {"github": {"token_set": bool(read_secret("github-token")), "app_set": appauth.enabled()}, "claude": {"signed_in": configured()["claude"], "models": list(CLAUDE_MODELS)},
            "meta": {"key_set": bool(meta_key()), "endpoint": endpoint_host(META_BASE_URL), "models": {key: model_id for key, model_id in META_MODELS.items()}},
            "opencode": {"key_set": bool(opencode_key()), "endpoint": endpoint_host(OPENCODE_BASE_URL), "models": {key: opencode_label(model_id) for key, model_id in OPENCODE_MODELS.items()}}}


def settings_view():
    return dict(load_settings(), models=list(MODELS), efforts=list(EFFORTS), model_names=model_names(), checkers=list(grading.CHECKERS), strictness_options=list(grading.STRICTNESS), audit_every_options=list(grading.AUDIT_EVERY),
                claude_caps=list(grading.CAPS), providers=providers(), claude_models=list(CLAUDE_MODELS), meta_models=list(META_MODELS), opencode_models=list(OPENCODE_MODELS),
                repos=repos.view())


def update_settings(body, expected=None):
    if not isinstance(body, dict) or set(body) - set(DEFAULTS) - set(PICK_VALID):
        raise ValueError("unknown setting")
    if not all((SETTING_VALID.get(k) or PICK_VALID[k])(v) for k, v in body.items()):
        raise ValueError("invalid setting value")
    if expected is not None and (not isinstance(expected, dict) or set(expected) != set(body)):
        raise ValueError("invalid settings base")
    body = dict(body)
    model = body.pop("default_model", None)
    if model is not None:
        # An older page or a script still sends one default_model: it picks the reviewer and that reviewer's model.
        kind = provider_of(model)
        body = dict({"default_reviewer": kind, kind + "_model": model}, **body)
    with FILE_LOCK:
        if stored_settings() is None:
            raise ValueError("The saved settings cannot be read. Fix or remove settings.json on the server first")
        current = load_settings()
        if expected is not None and any(current.get(k) != value for k, value in expected.items()):
            raise SettingsConflict("Settings changed on the server. Refresh and review your changes before saving.")
        merged = dict(current, **body)
        merged.update(reviewer_picks(merged))
        write_json(DATA / "settings.json", merged)
        if merged["auto_review"] != current["auto_review"]:
            import commands
            commands.mark_auto(DATA, merged["auto_review"])
        if merged["auto_review_merged"] != current["auto_review_merged"]:
            globals()["merged"].mark_auto(DATA, merged["auto_review_merged"])
    return settings_view()


def review_file(repo, number, sha, model=None):
    suffix = f"-{model}" if model else ""
    return repos.folder(DATA / "reviews", repo) / f"{number}-{sha[:12]}{suffix}.json"


def read_json(path):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def scrub_error_fields(data):
    if not isinstance(data, dict):
        return data
    return dict(data, **{key: errorlog.scrub(data[key]) for key in ("error", "post_error") if data.get(key) is not None})


def stored_files(repo, number, sha):
    found = {}
    legacy = scrub_error_fields(read_json(review_file(repo, number, sha)))
    if legacy:
        found[legacy.get("model") or "sonnet"] = (review_file(repo, number, sha), dict(legacy, model=legacy.get("model") or "sonnet", effort=legacy.get("effort") or "medium"))
    folder = review_file(repo, number, sha).parent
    prefix = f"{number}-{sha[:12]}-"
    for path in sorted(repos.glob(folder, prefix + "*.json")) if folder.is_dir() else []:
        data = scrub_error_fields(read_json(path))
        if data:
            found[path.stem[len(prefix):]] = (path, dict(data, model=path.stem[len(prefix):]))
    return found


def load_review(repo, number, sha, model=None):
    found = stored_files(repo, number, sha)
    if model:
        return found[model][1] if model in found else None
    return max((d for m, (_, d) in found.items() if not d.get("external") and m != "coderabbit"), key=lambda d: d.get("finished") or 0, default=None)


def save_review(repo, number, sha, model, data):
    history.archive(repo, number, sha, model, read_json(review_file(repo, number, sha, model)))
    write_json(review_file(repo, number, sha, model), data)


def update_review(repo, number, sha, model, **fields):
    with FILE_LOCK:
        path, data = stored_files(repo, number, sha).get(model, (None, None))
        if path:
            write_json(path, dict(data, **fields))


def mark_posted(repo, number, sha, model, url):
    with FILE_LOCK:
        update_review(repo, number, sha, model, posted={"url": url, "at": int(time.time())}, post_error=None)


def latest_other(repo, number, sha):
    folder = repos.folder(DATA / "reviews", repo)
    return folder.is_dir() and any(not p.stem.startswith(f"{number}-{sha[:12]}") for p in repos.glob(folder, f"{number}-*.json"))


def read_pulls(repo):
    found, moved = {}, False
    for page in range(1, MAX_PR_PAGES + 2):
        items = json.loads(gh(f"/repos/{repo}/pulls?state=open&per_page=100&sort=updated&direction=desc&page={page}"))
        if page > MAX_PR_PAGES:
            if items:
                raise ValueError(f"{repo} has more than {MAX_PR_PAGES * 100} open pull requests, so the list would be incomplete")
            break
        for item in items:
            moved = moved or item["number"] in found
            found[item["number"]] = item
        if moved or len(items) < 100:
            break
    return found, moved


def repo_pulls(repo):
    for _ in range(PAGE_TRIES):
        found, moved = read_pulls(repo)
        if moved:
            continue
        again, moved = read_pulls(repo)
        if not moved and again.keys() == found.keys():
            return list(again.values())
    raise ValueError(f"the open pull requests of {repo} kept changing while they were read")


def pull_row(repo, node):
    author = node.get("author") or {}
    login = author.get("login") or "ghost"
    if author.get("__typename") == "Bot" and not login.endswith("[bot]"):
        login += "[bot]"  # GraphQL leaves off the suffix that REST has and every bot check looks for
    return {
        "repo": repo, "number": node["number"], "title": node["title"], "author": login, "draft": bool(node.get("isDraft")),
        "url": node["url"], "sha": node["headRefOid"], "branch": node["headRefName"], "base": node["baseRefName"], "base_sha": node.get("baseRefOid"),
        "updated": node["updatedAt"], "labels": [{"name": l["name"], "color": l["color"]} for l in (node.get("labels") or {}).get("nodes") or [] if l],
        "comments": (node.get("comments") or {}).get("totalCount"), "threads": (node.get("reviewThreads") or {}).get("totalCount"),
        "fork": bool(node.get("isCrossRepository")),
    }


def rest_row(repo, pr):
    return {
        "repo": repo, "number": pr["number"], "title": pr["title"], "author": (pr.get("user") or {}).get("login") or "ghost", "draft": bool(pr.get("draft")),
        "url": pr["html_url"], "sha": pr["head"]["sha"], "branch": pr["head"]["ref"], "base": pr["base"]["ref"], "base_sha": pr["base"].get("sha"),
        "updated": pr["updated_at"], "labels": [{"name": l["name"], "color": l["color"]} for l in pr.get("labels", [])],
        "fork": "repo" in pr["head"] and str((pr["head"]["repo"] or {}).get("full_name")).lower() != repo.lower(),
    }


def rollup_runs(rollup):
    if rollup is None:
        return []
    contexts = rollup.get("contexts") or {}
    if (contexts.get("pageInfo") or {}).get("hasNextPage"):
        return None
    statuses, runs = [], []
    for c in contexts.get("nodes") or []:
        if not isinstance(c, dict):
            continue
        if c.get("__typename") == "CheckRun":
            runs.append({"name": c.get("name"), "status": "completed" if c.get("status") == "COMPLETED" else "in_progress", "conclusion": str(c.get("conclusion") or "").lower() or None})
        elif c.get("context"):
            statuses.append({"context": c["context"], "state": str(c.get("state") or "").lower(), "description": c.get("description")})
    return gate.runs_from("statuses", statuses) + runs


def rollup_state(rollup):
    """CI state of a head commit from GraphQL's statusCheckRollup, read like fetch_checks reads the REST sources: commit statuses (without our own)
    and check runs together, so a failing check run (the example-repo PR size check) counts even when public CI reports as statuses. None when the
    rollup lists more than one page of contexts, so the REST sources decide."""
    if rollup is None:
        return "none"
    runs = rollup_runs(rollup)
    return None if runs is None else checks_state(runs)


def checks_unknown_reason(runs, missing=False):
    if any(r.get("conclusion") == "base_conflict" for r in runs or ()):
        return "base_conflict"
    if any(r.get("conclusion") == "waiting_base" for r in runs or ()):
        return "waiting_base"
    if runs and all(r.get("conclusion") == "cancelled" for r in runs):
        return "cancelled"
    if missing:
        return "unreadable"
    return None


def remember(repo, node, now):
    """Fill the detail, CI and newest-commit caches of one pull request from its GraphQL node, so nothing is read per pull request."""
    sha = node["headRefOid"]
    meta = {"body": node.get("body"), "mergeable_state": str(node.get("mergeStateStatus") or "").lower()}
    DETAILS[(repo, node["number"], sha)] = dict({"additions": int(node["additions"]), "deletions": int(node["deletions"]), "changed_files": int(node["changedFiles"]),
                                                 "commits": int(node["commits"]["totalCount"])}, **gate.facts(meta), detail_at=now,
                                                detail_for=(node["updatedAt"], node["baseRefName"], node.get("baseRefOid")), detail_unknown=meta["mergeable_state"] in ("", "unknown"))
    commit = (((node.get("latest") or {}).get("nodes")) or [{}])[0].get("commit") or {}
    if commit.get("oid") != sha:
        return
    runs = rollup_runs(commit.get("statusCheckRollup"))
    state = "none" if commit.get("statusCheckRollup") is None else (None if runs is None else checks_state(runs))
    reason = checks_unknown_reason(runs) if state == "unknown" else None
    count = (commit.get("checkSuites") or {}).get("totalCount")
    if state != "failure" and (not isinstance(count, int) or isinstance(count, bool) or count < 0):
        state = None
        if (CHECKS.get((repo, sha)) or (0, None))[1] != "failure":
            CHECKS.pop((repo, sha), None)
            CHECKS_REASON.pop((repo, sha), None)
    elif state != "failure" and count > 1000:
        state = "unknown"
        reason = "unreadable"
    if state is not None:
        CHECKS[(repo, sha)] = (now, state)
        if reason:
            CHECKS_REASON[(repo, sha)] = reason
        else:
            CHECKS_REASON.pop((repo, sha), None)
    author = commit.get("author") or {}
    if commit.get("committedDate"):
        activity.HEADS[(repo, sha)] = {"pushed": commit["committedDate"], "pushed_by": (author.get("user") or {}).get("login") or author.get("name")}


def read_graphql_pulls(repo):
    owner, name = repo.split("/", 1)
    nodes, after = [], None
    for _ in range(2 * MAX_PR_PAGES):
        data = gh_graphql(PULLS_QUERY, {"owner": owner, "name": name, "after": after})
        page = (data.get("repository") or {}).get("pullRequests")
        if not page:
            raise ValueError("GitHub GraphQL did not return the pull requests")
        nodes += [n for n in page["nodes"] if n]
        if not page["pageInfo"]["hasNextPage"]:
            break
        after = page["pageInfo"]["endCursor"]
    else:
        raise ValueError(f"{repo} has more than {MAX_PR_PAGES * 100} open pull requests, so the GraphQL list would be incomplete")
    return nodes, _ + 1


def graphql_pulls(repo, now):
    for _ in range(PAGE_TRIES):
        first, pages = read_graphql_pulls(repo)
        first_ids = {n["number"] for n in first}
        if len(first_ids) != len(first):
            continue
        if pages == 1:
            nodes = first
            break
        nodes = read_graphql_pulls(repo)[0]
        ids = {n["number"] for n in nodes}
        if len(ids) == len(nodes) and ids == first_ids:
            break
    else:
        raise ValueError(f"the open pull requests of {repo} kept changing while they were read")
    rows = [pull_row(repo, n) for n in nodes]
    for node in nodes:
        remember(repo, node, now)
    return rows


def list_repo(repo, now):
    """Open pull requests of one repository with their details and CI state: one GraphQL query per 50 (its own quota pool), or the REST pages
    when GraphQL is not answering. A GraphQL failure other than a rate limit keeps GraphQL off for this repository for GQL_RETRY_SECONDS."""
    if GQL_DOWN.get(repo, 0) <= now:
        try:
            return graphql_pulls(repo, now)
        except (Missing, RateLimited):
            pass
        except Exception as exc:
            GQL_DOWN[repo] = now + GQL_RETRY_SECONDS
            errorlog.warn("github", "Listing pull requests with GraphQL failed, using REST", exc, repo=repo)
    try:
        return [rest_row(repo, p) for p in repo_pulls(repo)]
    except (KeyError, TypeError, AttributeError) as exc:
        raise ValueError(f"GitHub sent a pull request of {repo} without the fields this server reads ({exc!r})") from exc


REFRESHING = threading.Lock()


def page_prs(force=False, cached=False):
    """The open pull requests for the dashboard. An old list is answered at once while one background refresh reads GitHub; only the first request
    waits for the listing. A forced refresh (?refresh=1) also runs in the background once the list is warm, so the HTTP response never blocks past
    proxy timeouts."""
    with PRS_CONFIG_LOCK:
        listed, age, data = bool(PRS["at"]), time.time() - PRS["at"], PRS["data"]
    if not listed:
        return open_prs(force=force)
    if not cached and (force or age >= pacing.list_seconds(PR_CACHE_SECONDS)) and REFRESHING.acquire(blocking=False):
        def refresh():
            try:
                prs = open_prs(force=force)
                if force:
                    enrich(prs, fresh=True)
            except Exception as exc:
                errorlog.report("github", "Refreshing the open pull requests failed", exc)
            finally:
                REFRESHING.release()
        threading.Thread(target=refresh, name="list-refresh", daemon=True).start()
    return data


def cached_prs():
    """For display only: it does not wait for a running listing, so a caller that acts on a head or writes must use open_prs or live_prs."""
    seconds = pacing.list_seconds(PR_CACHE_SECONDS)
    with PRS_CONFIG_LOCK:
        if time.time() - PRS["at"] < seconds:
            return PRS["data"]
    return open_prs()


SYNC_LOCK = threading.Lock()
SYNC = {"at": 0.0}
SYNC_REUSE_SECONDS = 10


def synced_prs():
    """The dashboard's Sync click: one forced relist at a time, and a relist from the last few seconds answers the clicks behind it."""
    with SYNC_LOCK:
        with PRS_CONFIG_LOCK:
            if PRS["at"] and time.time() - SYNC["at"] < SYNC_REUSE_SECONDS:
                return PRS["data"]
        prs = open_prs(force=True)
        SYNC["at"] = time.time()
        return prs


def open_prs(force=False):
    """Open pull requests of every repository in REPOS. A repository that fails is left out and named in PRS["errors"]; only when every
    repository fails is the error raised, so one bad name or a missing permission does not hide the others. A repository that is rate limited keeps
    its last rows and is not an error (the dashboard shows the quota notice). Background loops ignore force and share one reading."""
    with PRS_LOCK:
        now = time.time()
        seconds = 0 if force and not pacing.is_automated() else pacing.list_seconds(PR_CACHE_SECONDS)
        with PRS_CONFIG_LOCK:
            if now - PRS["at"] < seconds:
                return PRS["data"]
            retry = dict(PRS.get("retry") or {})
            previous = dict(PRS)
            gen, listed = PRS.get("gen", 0), list(REPOS)
        out, errors, first, limited = [], {}, None, set()
        due = [repo for repo in listed if not ([r for r in previous["data"] if r["repo"] == repo] and now < retry.get(repo, 0))]

        def read(repo):
            try:
                return list_repo(repo, now)
            except (urllib.error.URLError, ValueError, OSError) as exc:
                return exc
        with ThreadPoolExecutor(max_workers=max(1, len(due))) as pool:
            read_now = dict(zip(due, pool.map(read, due)))
        for repo in listed:
            old = [dict(r, stale=True) for r in previous["data"] if r["repo"] == repo]
            if repo not in read_now:
                out += old  # waiting for this repository's rate limit: keep its last rows, marked stale, and leave the others alone
                if repo in (previous.get("limited") or ()):
                    limited.add(repo)
                else:
                    errors[repo] = (previous.get("errors") or {}).get(repo) or "waiting for GitHub's rate limit to reset"
                continue
            pulls = read_now[repo]
            if isinstance(pulls, BaseException):
                exc = pulls
                retry[repo] = retry_after(exc, now)
                out += old
                if getattr(exc, "rate_limited", False):
                    limited.add(repo)
                    continue
                errors[repo], first = errorlog.scrub(str(exc))[:200], first or exc
                errorlog.report("github", "Loading open pull requests failed", exc, repo=repo)
                continue
            retry.pop(repo, None)
            out += [dict(p, listed_at=now) for p in pulls]
        with PRS_CONFIG_LOCK:
            if PRS.get("gen", 0) != gen:
                raise OSError("The repository list changed during the refresh; retry the pull request listing")
            PRS["retry"] = retry
            if errors and len(errors) == len(listed) and not out:
                raise first
            PRS.update(at=PRS["at"] if limited else time.time(), data=out, errors=errors, limited=limited)
        if ON_PRS_UPDATE is not None:
            try:
                ON_PRS_UPDATE(out)
            except Exception as exc:
                errorlog.report("automation", "Scheduling settle timers failed", exc)
        _save_prs_cache(out)
        return out


def _save_prs_cache(rows):
    try:
        if rows:
            write_json(DATA / "prs-cache.json", {"at": time.time(), "data": rows})
    except Exception:
        pass


def _load_prs_cache():
    try:
        cached = read_json(DATA / "prs-cache.json")
        if isinstance(cached, dict) and isinstance(cached.get("data"), list) and cached["data"]:
            allowed = set(REPOS)
            rows = [r for r in cached["data"] if isinstance(r, dict) and r.get("repo") in allowed]
            if rows:
                with PRS_CONFIG_LOCK:
                    if not PRS["at"]:
                        PRS.update(at=1.0, data=rows)
    except Exception:
        pass


def _warm_prs():
    try:
        if configured().get("github"):
            rows = enrich(open_prs())
            try:
                ready.sync(rows, post=False, cached=True)
            except Exception:
                pass
    except Exception as exc:
        errorlog.warn("github", "Startup PR cache warm-up failed", exc)
    try:
        history.listing()
    except Exception:
        pass


def fetched_at():
    """When the oldest row of the list was read from GitHub: a repository that is served from its last rows keeps its own time."""
    return int(min((p["listed_at"] for p in PRS["data"] if p.get("listed_at")), default=PRS["at"]))


def live_prs(force=True):
    """The open pull requests that were just read from GitHub. Automation that posts, queues or moves things uses this instead of open_prs:
    rows of a repository that could not be listed (served stale until its rate limit resets) are left out, so nothing acts on old heads."""
    return [p for p in open_prs(force=force) if not p.get("stale")]


def retry_after(exc, now):
    """When to try GitHub again after a failed listing: the rate limit's reset time when GitHub says it ran out, else two minutes."""
    if getattr(exc, "rate_limited", False):
        return getattr(exc, "until", 0) or now + 120
    headers = getattr(exc, "headers", None)
    try:
        if headers is not None and headers.get("X-RateLimit-Remaining") == "0":
            return min(float(headers.get("X-RateLimit-Reset")), now + 3600)
    except (TypeError, ValueError):
        pass
    return now + 120


def repo_errors():
    errors = PRS.get("errors") or {}
    return "Could not load " + "; ".join(f"{r} ({e})" for r, e in sorted(errors.items())) if errors else ""


def detail_stamp(pr):
    return pr.get("updated"), pr.get("base"), pr.get("base_sha")


def detail_stale(pr):
    """Whether the cached pull request details can no longer be used: older than DETAIL_SECONDS, or read before the description, base branch or
    base commit changed (the head commit stays the same when only those change)."""
    hit = DETAILS.get((pr["repo"], pr["number"], pr["sha"]), {})
    return time.time() - hit.get("detail_at", 0) > DETAIL_SECONDS * pacing.slower() or hit.get("detail_for") != detail_stamp(pr)


def fetch_detail(pr):
    key = (pr["repo"], pr["number"], pr["sha"])
    try:
        meta = json.loads(gh(f"/repos/{pr['repo']}/pulls/{pr['number']}"))
        DETAILS[key] = dict({k: int(meta[k]) for k in ("additions", "deletions", "changed_files", "commits")}, **gate.facts(meta), detail_at=time.time(),
                            detail_for=detail_stamp(pr), detail_unknown=meta.get("mergeable_state") in (None, "unknown"))
        trim(DETAILS)
    except Exception as exc:
        DETAILS[key] = dict(DETAILS.get(key) or {}, detail_unknown=True, detail_at=0)
        trim(DETAILS)
        errorlog.report("github", "Loading pull request details failed", exc, repo=pr["repo"], number=pr["number"])


def checks_state(runs):
    if not runs:
        return "none"
    if any(r.get("conclusion") in CHECK_FAILED for r in runs):
        return "failure"
    if any(r.get("status") != "completed" for r in runs):
        return "pending"
    ran = [r for r in runs if r.get("conclusion") not in ("cancelled", "waiting_base", "base_conflict")]
    if not ran or len(ran) < len(runs) and any(r.get("conclusion") in ("waiting_base", "base_conflict") for r in runs):
        return "unknown"
    return "success" if all(r.get("conclusion") in CHECK_PASSED for r in ran) else "failure"


def fetch_checks(pr):
    runs, missing, failed, sources = [], False, 0, gate.ci_sources(pr["repo"], pr["sha"])
    for path, key in sources:
        if key == "workflow_runs" and runs:
            break
        try:
            runs.extend(gate.runs_from(key, gh_keyed_pages(path, key)))
            if key == "check_runs":
                check_suites_complete(pr["repo"], pr["sha"])
        except Exception:
            failed += 1
            if key != "workflow_runs" or not runs:
                missing = True
            continue
    if failed == len(sources) and (CHECKS.get((pr["repo"], pr["sha"])) or (0, None))[1] == "failure":
        return
    state = checks_state(runs)
    if missing and state != "failure":
        state = "unknown"
    CHECKS[(pr["repo"], pr["sha"])] = (time.time(), state)
    reason = checks_unknown_reason(runs, missing=missing) if state == "unknown" else None
    if reason:
        CHECKS_REASON[(pr["repo"], pr["sha"])] = reason
    else:
        CHECKS_REASON.pop((pr["repo"], pr["sha"]), None)
    trim(CHECKS)
    trim(CHECKS_REASON)


def checks_stale(pr):
    hit = CHECKS.get((pr["repo"], pr["sha"]))
    return hit is None or time.time() - hit[0] >= CHECKS_CACHE_SECONDS * pacing.slower()


def review_fields(pr):
    found = entries(pr)
    done = freshness.replaced([e for e in found if freshness.usable(e)], lambda e: not e.get("truncated") and e.get("findings_listed") is True and not e.get("held"))
    has_external = any(e.get("external") and e.get("state") == "done" for e in found)
    outcome = None
    if done or has_external:
        held = sum(e.get("held") or 0 for e in done)
        try:
            unfixed = ready.tracked(pr["repo"], pr["number"])
            by_model = collections.Counter(m for m, f in unfixed if not findings.cleared(f) and not findings.advisory(f))
            advisory = sum(1 for _, f in unfixed if not findings.settled(f) and findings.advisory(f))
            disproved = sum(1 for _, f in unfixed if findings.disproved(f) and findings.settled(f))
            checking = sum(1 for _, f in unfixed if findings.checking(f))
            outcome = {"open": sum(by_model.values()), "by_model": dict(by_model), "held": held, **({"advisory": advisory} if advisory else {}),
                       **({"disproved": disproved} if disproved else {}),
                       **({"checking": checking} if checking else {}),
                       "complete": bool(done) and not held and all(not e.get("truncated") and e.get("findings_listed") is True for e in done)}
        except findings.Unreadable as exc:
            errorlog.report("review", "Reading findings for the pull request list failed", exc, repo=pr["repo"], number=pr["number"])
            outcome = {"open": None, "by_model": {}, "held": held, "complete": False, "unavailable": True}
    reg_raw = regression.load(pr["repo"], pr["number"], sha=pr.get("sha")) if pr.get("repo") and pr.get("number") else None
    reg = None
    if isinstance(reg_raw, dict) and (reg_raw.get("risk") in ("medium", "high") or reg_raw.get("blocking_reasons") or reg_raw.get("flags")):
        reg = {
            "risk": reg_raw.get("risk") or "low",
            "score": reg_raw.get("score") or 0,
            "flags": (reg_raw.get("flags") or [])[:5],
            "blocking_reasons": (reg_raw.get("blocking_reasons") or [])[:4],
        }
    return {"review": summary_of(pr, found), "reviews": [brief(e) for e in found], "review_outcome": outcome, **({"regression": reg} if reg else {})}


ENRICHED = {"key": None, "at": 0.0, "rows": None}
ENRICH_LOCK = threading.Lock()
ENRICH_DATA_LOCK = threading.Lock()
ENRICH_REFRESHING = threading.Lock()
ENRICH_SECONDS = 60


def enrich_key(prs):
    """Stable cache key for enrich(): ignores volatile listed_at timestamps so periodic PR listings do not bust the cache."""
    return json.dumps([{k: v for k, v in p.items() if k != "listed_at"} for p in prs], sort_keys=True, default=str)


def enrich(prs, fresh=False):
    """enrich_now(prs), shared by every caller (dashboard, gate, ready) for ENRICH_SECONDS while the pull requests are unchanged; one build runs at a
    time and the others wait for it. Each caller gets its own copies of the rows."""
    key = enrich_key(prs)
    with ENRICH_LOCK:
        with ENRICH_DATA_LOCK:
            hit = not fresh and ENRICHED["key"] == key and time.time() - ENRICHED["at"] < ENRICH_SECONDS
            cached_rows = ENRICHED["rows"] if hit else None
        if cached_rows is not None:
            return [dict(r) for r in cached_rows]
        built = enrich_now(prs)
        with ENRICH_DATA_LOCK:
            ENRICHED.update(key=key, rows=built, at=time.time())
        return [dict(r) for r in built]


def overlay_local(rows):
    """Refresh purely local review and freshness fields on cached rows without making any GitHub calls."""
    with repos.one_pass({r["repo"] for r in rows}):
        return [with_freshness(dict(r, **review_fields(r)), cached=True) for r in rows]


def enrich_snapshot(prs, force=False, cached=False):
    key = enrich_key(prs)
    with ENRICH_DATA_LOCK:
        rows, same, age = ENRICHED["rows"], ENRICHED["key"] == key, time.time() - ENRICHED["at"]
    stale = rows is None or force or not same or age >= ENRICH_SECONDS
    if not cached and stale and not (force and REFRESHING.locked()) and ENRICH_REFRESHING.acquire(blocking=False):
        def refresh():
            try:
                enrich(prs, fresh=force)
            except Exception as exc:
                errorlog.report("github", "Refreshing dashboard pull request details failed", exc)
            finally:
                ENRICH_REFRESHING.release()
        threading.Thread(target=refresh, name="enrich-refresh", daemon=True).start()
    return rows, same


def page_enrich(prs, force=False, cached=False):
    """Enriched rows for the dashboard and MCP. Serves the last cached rows immediately (with fresh local review state) while one background thread
    refreshes GitHub details when stale. Only a cold cache waits for enrich()."""
    rows, same = enrich_snapshot(prs, force, cached)
    if rows is None:
        return overlay_local(prs)
    if same:
        return overlay_local(rows)
    by_pr = {(r["repo"], r["number"]): r for r in rows}
    merged = [dict(by_pr[(p["repo"], p["number"])], **{"listed_at": p.get("listed_at")})
              if (p["repo"], p["number"]) in by_pr else dict(p) for p in prs]
    return overlay_local(merged)


def enrich_now(prs):
    """Rows for the dashboard. What the listing did not fill in is read per pull request. A background loop reads again only the pull requests that
    changed (pacing.claim); a person's request reads what has expired."""
    auto = pacing.is_automated()
    claims = {(p["repo"], p["number"]): pacing.claim("enrich", p) for p in prs} if auto else {}
    todo = [p for p in prs if not auto or claims[(p["repo"], p["number"])]]
    tasks = [(fetch_detail, p) for p in todo if detail_stale(p)]
    tasks += [(fetch_checks, p) for p in todo if checks_stale(p)]
    tasks += [(activity.fetch, p) for p in prs if activity.missing(p)]
    if tasks:
        def run(task):
            with pacing.automated() if auto else contextlib.nullcontext():
                task[0](task[1])
        with ThreadPoolExecutor(max_workers=DETAIL_WORKERS) as pool:
            list(pool.map(run, tasks))
    for p in todo:
        if auto and (p["repo"], p["sha"]) in CHECKS and (p["repo"], p["number"], p["sha"]) in DETAILS:
            pacing.finish("enrich", p, claims[(p["repo"], p["number"])])
    rows = [dict(p, **DETAILS.get((p["repo"], p["number"], p["sha"]), {}), checks=(CHECKS.get((p["repo"], p["sha"])) or (0, "unknown"))[1],
                 **({"checks_reason": CHECKS_REASON[(p["repo"], p["sha"])]} if (p["repo"], p["sha"]) in CHECKS_REASON else {}),
                 **activity.fields(p), **review_fields(p)) for p in prs]
    return [with_freshness(r) for r in rows]


def with_freshness(row, cached=False):
    fresh = freshness.info(row, cached=cached)
    return dict(row, not_ready=gate.reasons(row), fresh=fresh, waiting_findings=len(ready.waiting(row)) if fresh["state"] == "stale" else 0)


EXTERNAL_MODELS = ("coderabbit",)


def entries(pr):
    found = {m: d for m, (_, d) in stored_files(pr["repo"], pr["number"], pr["sha"]).items()}
    out = {m: {"model": m, "effort": d.get("effort"), "state": d.get("state"), "finished": d.get("finished"), "error": d.get("error"),
               "posted": d.get("posted"), "post_error": d.get("post_error"), "truncated": d.get("truncated"),
               "findings_listed": d.get("findings_listed"), "held": grading.held_count(d.get("grade")), "superseded": d.get("superseded"),
               "external": bool(d.get("external"))} for m, d in found.items()}
    with RUN_LOCK:
        for key, run in RUNNING.items():
            if key[:3] == (pr["repo"], pr["number"], pr["sha"]):
                out[key[3]] = {"model": key[3], "effort": run["effort"], "state": run["state"], "finished": None, "error": None, "posted": None, "post_error": None}
                if run["state"] == "queued" and key in QUEUE:
                    order = queue_order()
                    out[key[3]].update(position=order.index(key) + 1, queue_total=len(order))
                elif run["state"] == "running":
                    out[key[3]]["live"] = progress.live_summary(run.get("progress"))
    return sorted(out.values(), key=lambda e: e["finished"] if e["finished"] is not None else float("inf"), reverse=True)


def summary_of(pr, found):
    found = [e for e in found if not e.get("superseded") and not e.get("external")]
    if not found:
        return {"state": "stale" if latest_other(pr["repo"], pr["number"], pr["sha"]) else "none"}
    return dict(found[0])


def brief(entry):
    out = {k: entry[k] for k in ("model", "effort", "state", "finished", "posted")}
    out.update({k: entry[k] for k in ("position", "queue_total", "live") if entry.get(k) is not None})
    if entry.get("external"):
        out["external"] = True
    if entry.get("error"):
        out["error"] = entry["error"]
    return out


def status_of(pr):
    return summary_of(pr, entries(pr))


def claude_env(model=None):
    """Environment for the Claude Code CLI. An OpenCode model sends the same CLI to OpenCode's Anthropic Messages endpoint with the OpenCode key."""
    env = {"PATH": os.environ.get("PATH", ""), "HOME": os.environ.get("HOME", "/home/claude"), "DISABLE_AUTOUPDATER": "1",
           "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1", "CLAUDE_CODE_DISABLE_ATTACHMENTS": "1"}  # Security constraint: PR text must never attach files by @path
    if model in OPENCODE_MODELS:
        key = opencode_key()
        if not key:
            raise RuntimeError("OpenCode API key is not set on the server (secrets/opencode-api-key)")
        model_id = OPENCODE_MODELS[model]
        env.update({"ANTHROPIC_BASE_URL": OPENCODE_BASE_URL + "/anthropic", "ANTHROPIC_AUTH_TOKEN": key,
                    "ANTHROPIC_CUSTOM_HEADERS": "x-opencode-session: ses_" + uuid.uuid4().hex})
        env.update({name: model_id for name in ("ANTHROPIC_DEFAULT_OPUS_MODEL", "ANTHROPIC_DEFAULT_SONNET_MODEL", "ANTHROPIC_DEFAULT_HAIKU_MODEL",
                                                "ANTHROPIC_SMALL_FAST_MODEL", "CLAUDE_CODE_SUBAGENT_MODEL")})
    elif model in META_MODELS:
        key = meta_key()
        if not key:
            raise RuntimeError("Meta API key is not set on the server (secrets/meta-api-key)")
        model_id = META_MODELS[model]
        env.update({"ANTHROPIC_BASE_URL": META_BASE_URL, "ANTHROPIC_AUTH_TOKEN": key})
        env.update({name: model_id for name in ("ANTHROPIC_DEFAULT_OPUS_MODEL", "ANTHROPIC_DEFAULT_SONNET_MODEL", "ANTHROPIC_DEFAULT_HAIKU_MODEL",
                                                "ANTHROPIC_SMALL_FAST_MODEL", "CLAUDE_CODE_SUBAGENT_MODEL")})
    elif read_secret("claude-oauth-token"):
        env["CLAUDE_CODE_OAUTH_TOKEN"] = read_secret("claude-oauth-token")
    env.update({k: os.environ[k] for k in ("HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY") if k in os.environ})
    return env


def notes_path(scope="global"):
    return DATA / "notes" / (scope.replace("/", "__") + ".md")


def migrate_notes():
    """Team notes are one text for every repository. Notes kept per repository before (notes/<owner>__<name>.md) are added to the end of it under
    a "From owner/name:" line, and each old file is renamed to .md.migrated and kept, so nothing is lost. Runs once per old file."""
    folder = DATA / "notes"
    old = sorted(p for p in folder.glob("*__*.md")) if folder.is_dir() else []
    if not old:
        return []
    with FILE_LOCK:
        old = sorted(p for p in folder.glob("*__*.md"))
        text = load_notes_file(notes_path()).rstrip()
        moved, renames, grown = [], [], False
        for path in old:
            extra = load_notes_file(path).strip()
            repo = path.stem.replace("__", "/", 1)
            block = f"From {repo}:\n{extra}"
            if extra and block not in text:
                joined = (text + "\n\n" if text else "") + block
                if len(joined) + 1 > NOTES_MAX:
                    errorlog.warn("server", f"Reviewer notes from {repo} were not added to the team notes: together they would pass {NOTES_MAX} characters. Shorten the team notes, then they are added")
                    continue
                text, grown = joined, True
            moved.append(repo)
            renames.append(path)
        if grown:
            tmp = notes_path().with_suffix(".tmp")
            tmp.write_text(text + "\n", encoding="utf-8")
            tmp.replace(notes_path())
        for path in renames:
            path.replace(path.with_name(path.name + ".migrated"))
        return moved


def load_notes_file(path):
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return ""


def load_notes(scope="global"):
    migrate_notes()
    return load_notes_file(notes_path())


def save_notes(scope, text, expected=None):
    """Save the team notes. There is one set for every repository; scope is accepted as "global" (or left out) only."""
    if scope not in (None, "global"):
        raise ValueError("team notes apply to every repository")
    if not isinstance(text, str) or len(text) > NOTES_MAX:
        raise ValueError(f"notes must be text of at most {NOTES_MAX} characters")
    migrate_notes()
    path = notes_path()
    with FILE_LOCK:
        if expected is not None and load_notes_file(path) != expected:
            raise SettingsConflict("Reviewer notes changed on the server. Your draft was not saved. Use Compare with saved notes to merge the changes and accept the latest baseline before saving again.")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return text


def all_notes():
    return {"global": load_notes(), "scope": "all", "max": NOTES_MAX}


def system_with_notes(base, repo=None):
    """base with the team notes added. The notes apply to every repository the server reviews."""
    text = load_notes().strip()
    return base if not text else base + "\n\nTeam notes about the team's codebases and past review corrections. The team wrote these and they are trusted:\n" + text[:NOTES_MAX]


def secret_values():
    webhook_secret = read_secret("github-webhook-secret")
    values = [read_secret(n) for n in ("github-token", "claude-oauth-token", "proxy-secret")] + [opencode_key(), meta_key()] + appauth.secret_values() + claude_accounts.all_tokens()
    values += [read_secret(n) for n in ("linear-api-key", "anthropic-api-key", "worker-secret")]
    values += [os.environ.get(n, "").strip() for n in ("LINEAR_API_KEY", "ANTHROPIC_API_KEY")]
    try:
        creds = json.loads((Path(os.environ.get("HOME", "/home/claude")) / ".claude" / ".credentials.json").read_text())
        values += [v for v in json.dumps(creds).split('"') if len(v) >= 20 and " " not in v]
    except (OSError, ValueError):
        pass
    return [v for v in values if len(v) >= 8] + ([webhook_secret] if len(webhook_secret) >= webhook.MIN_SECRET else [])


TOKEN_RE = re.compile(r"github_pat_[A-Za-z0-9_]{20,}|gh[pousr]_[A-Za-z0-9]{20,}|sk-ant-[A-Za-z0-9_-]{20,}|oc_sk_[A-Za-z0-9_-]{12,}|lin_(?:api|oauth)_[A-Za-z0-9_-]{12,}|prr_[A-Za-z0-9_-]{43}")


# Some OpenCode models (DeepSeek) print their tool call as text, like <｜DSML｜ calls>, when the CLI does not run it. That is not a review.
TOOL_CALL_RE = re.compile(r"<\s*[｜|]\s*(?:DSML\s*[｜|]\s*(?:function_)?calls?|tool[▁_ ]?calls?)(?:\s*[｜|])?(?:\s*>)?", re.I)


def printed_tool_call(text):
    body = text.strip()
    hit = TOOL_CALL_RE.search(body)
    if not hit or body[:hit.start()].count("```") % 2:
        return False
    tail = body[hit.end():].lstrip()
    if tail and not tail.startswith(("<", "{", "[")):
        return False
    return hit.start() == 0 or (body[hit.start() - 1] == "\n" and len(body) - hit.start() >= len(body) / 2)


def leaks_secret(text):
    """True when the text holds a whole token or a stored secret value, also one split by whitespace or unseen characters, written as JSON escapes or base64 encoded.
    A bare prefix such as `sk-ant-` in prose is not a token."""
    plain = re.sub(r"\\u([0-9a-fA-F]{4})", lambda m: chr(int(m[1], 16)), text)
    plain = "".join(c for c in plain if c.isspace() or not suggestions.invisible(c))
    packed = "".join(plain.split())
    return bool(TOKEN_RE.search(plain)) or any(v in plain or v in packed or any(form in packed for form in errorlog.base64_forms(v)) for v in secret_values())


def ci_summary(repo, sha):
    """The CI results of a commit for the prompt, failing first, then running, then passing. What is not listed (past CI_LINES) and every source
    that could not be read is said in the text, so a partial list is never mistaken for the whole."""
    runs, unread = [], []
    for path, key in gate.ci_sources(repo, sha):
        try:
            runs += gate.runs_from(key, gh_keyed_pages(path, key))
        except Exception:
            unread.append(key.replace("_", " "))
            continue
        if key == "check_runs":
            try:
                check_suites_complete(repo, sha)
            except Exception:
                unread.append("check suite coverage")
    active_names = {str(r.get("name") or "").lower() for r in runs if r.get("conclusion") != "cancelled"}
    visible_runs = [r for r in runs if r.get("conclusion") != "cancelled" or str(r.get("name") or "").lower() not in active_names]
    ranked = sorted({({"failure": 0, "pending": 1}.get(checks_state([run]), 2), f"{run.get('name')}: {run.get('conclusion') or run.get('status')}") for run in visible_runs})
    out = [line for _, line in ranked[:CI_LINES]]
    if len(ranked) > CI_LINES:
        out.append(f"({len(ranked) - CI_LINES} more results are not listed, {sum(1 for rank, _ in ranked[CI_LINES:] if rank == 0)} of them failing)")
    if unread:
        out.append(f"(could not read {', '.join(unread)}, so results from there are missing)")
    return "\n".join(out) or "(no CI results visible to this dashboard; CI for this repo may run on a public mirror)"


def strip_links(root):
    total = 0
    for dirpath, dirnames, filenames in os.walk(root):
        for name in dirnames + filenames:
            full = os.path.join(dirpath, name)
            if os.path.islink(full):
                os.unlink(full)
            elif os.path.isfile(full):
                total += os.path.getsize(full)
    return total


def clear_checkouts():
    root = checkout_root()
    try:
        verify_checkout_storage(root)
        children = list(root.iterdir())
        for child in children:
            if child.name != "lost+found":
                isolation.remove_tree(child)
    except (OSError, ValueError, AttributeError) as exc:
        print(f"WARNING: checkout storage unavailable; reviews will use the diff only: {exc}", flush=True)
        return


def verify_checkout_storage(root):
    resolved = root.resolve()
    for protected in (DATA, SECRETS, Path(os.environ.get("HOME", "/home/claude")), Path(__file__).parent):
        protected = protected.resolve()
        if resolved.is_relative_to(protected) or protected.is_relative_to(resolved):
            raise ValueError("checkout storage overlaps service data, secrets, home, or application files")
    checkout_storage.verify(root, int(os.environ.get("CHECKOUT_CAPACITY_BYTES", str(CHECKOUT_QUOTA))))
    if not os.access(root, os.R_OK | os.W_OK | os.X_OK, effective_ids=True):
        raise PermissionError("checkout storage must be readable, writable, and searchable by the service user")


_TREE_BYTES_LOCK = threading.Lock()
_TREE_BYTES_CACHE = {}  # {(str(path), id(tree_bytes)): (monotonic_ts, bytes)}


def tree_bytes(path):
    total = 0
    stack = [str(path)]
    while stack:
        cur = stack.pop()
        try:
            with os.scandir(cur) as it:
                for entry in it:
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(entry.path)
                        else:
                            total += entry.stat(follow_symlinks=False).st_size
                    except OSError:
                        pass
        except OSError:
            pass
    return total


def _cached_tree_bytes(path, ttl=5.0):
    if ttl <= 0 or CHECKOUT_POLL < 1.0 or CHECKOUT_QUOTA < 100 * 1024 * 1024:
        return tree_bytes(path)
    key = (str(path), id(tree_bytes))
    now = time.monotonic()
    with _TREE_BYTES_LOCK:
        hit = _TREE_BYTES_CACHE.get(key)
        if hit is not None and now - hit[0] < ttl:
            return hit[1]
    val = tree_bytes(path)
    with _TREE_BYTES_LOCK:
        _TREE_BYTES_CACHE[key] = (time.monotonic(), val)
        if len(_TREE_BYTES_CACHE) > 256:
            cutoff = time.monotonic() - 30.0
            for k in [k for k, v in _TREE_BYTES_CACHE.items() if v[0] < cutoff]:
                _TREE_BYTES_CACHE.pop(k, None)
    return val


def run_limited(cmd, cwd, env, guard, timeout=GIT_TIMEOUT):
    """subprocess.run for git that polls `guard()` while it runs and kills it and its children when that gives a reason (raised as RuntimeError)."""
    why = guard()
    if why:
        raise RuntimeError(why)
    proc = subprocess.Popen(isolation.uncapped(cmd), cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, **progress.GROUP)
    started = time.monotonic()
    completed = False
    try:
        while True:
            try:
                out, err = proc.communicate(timeout=CHECKOUT_POLL)
                completed = True
                break
            except subprocess.TimeoutExpired:
                why = guard()
                if why or time.monotonic() - started > timeout:
                    raise RuntimeError(why) if why else subprocess.TimeoutExpired(cmd, timeout)
        why = guard()
        if why:
            raise RuntimeError(why)
    except BaseException:
        if not completed:
            progress.kill_tree(proc)
            proc.communicate()
        raise
    if proc.returncode:
        raise subprocess.CalledProcessError(proc.returncode, cmd, out, err)
    return subprocess.CompletedProcess(cmd, 0, out, err)


def checkout(repo, number, sha=None, token=None):
    """Shallow checkout of the pull request head. With `sha`, exactly that commit: it is fetched by id, and if GitHub refuses that, the
    pull request head is fetched and must still be that commit."""
    if sha is not None and not re.fullmatch(r"[0-9a-f]{40,64}", sha):
        raise ValueError("bad commit id")
    head = f"pull/{number}/head" if number else "HEAD"
    root = checkout_root()
    try:
        verify_checkout_storage(root)
    except (OSError, ValueError, AttributeError) as exc:
        errorlog.report("github", "Checkout storage unavailable; reviewing the diff only", exc, repo=repo, number=number, sha=sha)
        return None
    why = checkout_refusal()
    if why:
        errorlog.warn("server", "Reviewer isolation unavailable; reviewing the diff only", message=why, repo=repo, number=number, sha=sha)
        return None
    token = token or appauth.token(repo) or read_secret("github-token")
    dest = None
    try:
        root.mkdir(parents=True, exist_ok=True)
        with CHECKOUT_LOCK:
            children = list(root.iterdir())
            dest = Path(tempfile.mkdtemp(prefix=f"{repo.replace('/', '__')}-{number or 'head'}-", dir=root))
            ACTIVE_CHECKOUTS.intersection_update({p for p in ACTIVE_CHECKOUTS if p.exists()})
            for gone in [p for p in CHECKOUT_SHAS if not p.exists()]:
                CHECKOUT_SHAS.pop(gone, None)
            for old in children:
                if old.name == "lost+found":
                    continue
                try:
                    abandoned = old not in ACTIVE_CHECKOUTS and time.time() - old.stat().st_mtime > 600
                except OSError:
                    continue
                if abandoned:
                    isolation.remove_tree(old)
            if _cached_tree_bytes(root, ttl=5.0) > CHECKOUT_QUOTA:
                raise OSError("the checkout volume quota is used up")
            ACTIVE_CHECKOUTS.add(dest)
    except OSError as exc:
        errorlog.report("github", "Checkout storage unavailable; reviewing the diff only", exc, repo=repo, number=number, sha=sha)
        if dest is not None:
            shutil.rmtree(dest, ignore_errors=True)
            ACTIVE_CHECKOUTS.discard(dest)
        return None
    basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
    git_cfg = (
        ("http.https://github.com/.extraheader", "Authorization: basic " + basic),
        ("core.hooksPath", "/dev/null"),
        ("core.fsmonitor", "false"),
        ("core.symlinks", "false"),
        ("filter.lfs.smudge", ""),
        ("filter.lfs.process", ""),
    )
    env = {"PATH": os.environ.get("PATH", ""), "HOME": os.environ.get("HOME", "/home/claude"), "GIT_TERMINAL_PROMPT": "0", "GIT_CONFIG_COUNT": str(len(git_cfg))}
    for i, (k, v) in enumerate(git_cfg):
        env[f"GIT_CONFIG_KEY_{i}"] = k
        env[f"GIT_CONFIG_VALUE_{i}"] = v
    url = f"https://github.com/{repo}.git"

    cache_dir = DATA / "git-cache" / (repo.replace("/", "__") + ".git")

    def guard():
        verify_checkout_storage(root)
        if _cached_tree_bytes(dest, ttl=2.0) > MAX_CHECKOUT_DISK or _cached_tree_bytes(cache_dir, ttl=5.0) > MAX_CHECKOUT_DISK:
            return "checkout too large"
        if _cached_tree_bytes(root, ttl=5.0) > CHECKOUT_QUOTA or shutil.disk_usage(root).free < CHECKOUT_MIN_FREE:
            return "the checkout volume is full"

    def git(*args, extra_env=None):
        run_env = {**env, **extra_env} if extra_env else env
        return run_limited(["git", *args], cwd=cache_dir, env=run_env, guard=guard)
    try:
        with repo_cache_lock(repo):
            cache_dir.mkdir(parents=True, exist_ok=True)
            if not (cache_dir / "HEAD").exists():
                git("init", "--bare", "-q")
            try:
                git("fetch", "-q", "--depth", "1", url, sha or head)
            except subprocess.CalledProcessError:
                if sha is None:
                    raise
                git("fetch", "-q", "--depth", "1", url, head)
            fetched = git("rev-parse", "FETCH_HEAD").stdout.strip()
            if sha is not None and fetched != sha:
                raise RuntimeError("the pull request head is no longer " + sha[:12])
            try:
                git("update-ref", "refs/heads/latest", fetched)
            except subprocess.CalledProcessError:
                pass
            idx_file = dest / ".pr-review-git-index"
            try:
                git("--work-tree", str(dest), "checkout", "-q", "-f", fetched, "--", ".", extra_env={"GIT_INDEX_FILE": str(idx_file)})
            finally:
                idx_file.unlink(missing_ok=True)
        CHECKOUT_SHAS[dest] = fetched
        if strip_links(dest) > MAX_CHECKOUT_BYTES:
            raise RuntimeError("checkout too large")
    except Exception as exc:
        errorlog.report("github", "Checking out the pull request failed", exc, repo=repo, number=number, sha=sha)
        isolation.remove_tree(dest)
        ACTIVE_CHECKOUTS.discard(dest)
        return None
    return dest


def git_diff(repo, base_sha, head_sha, paths=None, token=None):
    """Compute a unified diff locally via shallow git fetch when GitHub omits patches or hits its file cap.
    Uses the exact merge-base from GitHub's compare API so the diff matches the PR's three-dot diff; returns None on any error."""
    for sha in (base_sha, head_sha):
        if not sha or not re.fullmatch(r"[0-9a-f]{40,64}", sha):
            return None
    try:
        raw = gh(f"/repos/{repo}/compare/{base_sha}...{head_sha}?per_page=1").decode("utf-8", "replace")
        try:
            merge_base = (json.loads(raw).get("merge_base_commit") or {}).get("sha")
        except ValueError:
            m = re.search(r'"merge_base_commit"\s*:\s*\{\s*"sha"\s*:\s*"([0-9a-f]{40,64})"', raw)
            merge_base = m.group(1) if m else None
    except Exception as exc:
        errorlog.warn("github", "Could not resolve merge-base for local git diff", exc, repo=repo, sha=head_sha)
        return None
    if not merge_base or not re.fullmatch(r"[0-9a-f]{40,64}", merge_base):
        return None
    root = checkout_root()
    try:
        verify_checkout_storage(root)
    except (OSError, ValueError, AttributeError):
        return None
    token = token or appauth.token(repo) or read_secret("github-token")
    dest = None
    try:
        root.mkdir(parents=True, exist_ok=True)
        with CHECKOUT_LOCK:
            dest = Path(tempfile.mkdtemp(prefix=f"diff-{repo.replace('/', '__')}-", dir=root))
            if _cached_tree_bytes(root, ttl=5.0) > CHECKOUT_QUOTA:
                raise OSError("the checkout volume quota is used up")
            ACTIVE_CHECKOUTS.add(dest)
        basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
        env = {"PATH": os.environ.get("PATH", ""), "HOME": os.environ.get("HOME", "/home/claude"), "GIT_TERMINAL_PROMPT": "0", "GIT_CONFIG_COUNT": "1",
               "GIT_CONFIG_KEY_0": "http.https://github.com/.extraheader", "GIT_CONFIG_VALUE_0": "Authorization: basic " + basic}
        url = f"https://github.com/{repo}.git"

        def guard():
            verify_checkout_storage(root)
            if _cached_tree_bytes(dest, ttl=2.0) > MAX_CHECKOUT_DISK:
                return "diff checkout too large"
            if _cached_tree_bytes(root, ttl=5.0) > CHECKOUT_QUOTA or shutil.disk_usage(root).free < CHECKOUT_MIN_FREE:
                return "the checkout volume is full"

        def git(*args):
            return run_limited(["git", *args], cwd=dest, env=env, guard=guard)

        git("init", "-q")
        try:
            git("fetch", "-q", "--depth", "1", "--filter=blob:none", url, merge_base)
            git("fetch", "-q", "--depth", "1", "--filter=blob:none", url, head_sha)
        except subprocess.CalledProcessError:
            git("fetch", "-q", "--depth", "1", url, merge_base)
            git("fetch", "-q", "--depth", "1", url, head_sha)
        cmd = ["diff", "-M", "--no-ext-diff", merge_base, head_sha]
        if paths:
            cmd += ["--", *paths]
        return git(*cmd).stdout
    except Exception as exc:
        errorlog.warn("github", "Local git diff backfill failed", exc, repo=repo, sha=head_sha)
        return None
    finally:
        if dest is not None:
            isolation.remove_tree(dest)
            ACTIVE_CHECKOUTS.discard(dest)


USAGE = threading.local()
USAGE_LOCK = threading.Lock()
USAGE_KEYS = ("input_tokens", "output_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")


def usage_begin():
    """Start counting the tokens of every CLI call this thread makes, split by provider (one review job runs on one thread)."""
    USAGE.acc = {p: dict({k: 0 for k in USAGE_KEYS}, calls=0, total=0) for p in ("claude", "opencode", "meta")}
    USAGE.gate = threading.Lock()


def usage_end():
    acc, USAGE.acc, USAGE.gate = getattr(USAGE, "acc", None), None, None
    return acc


def usage_share():
    """The job's counters and Claude gate, for the worker threads of its parts (usage_adopt)."""
    return getattr(USAGE, "acc", None), getattr(USAGE, "gate", None)


def usage_adopt(shared):
    USAGE.acc, USAGE.gate = shared or (None, None)


def claude_gate():
    """One holder at a time for a job's capped Claude calls: the cap is checked against the tokens counted, so concurrent parts would otherwise
    all pass the check before any of them was counted."""
    return getattr(USAGE, "gate", None) or contextlib.nullcontext()


def usage_add(model, usage):
    acc = getattr(USAGE, "acc", None)
    if acc is None:
        return
    with USAGE_LOCK:
        side = acc[provider_of(model)]
        side["calls"] += 1
        for k in USAGE_KEYS:
            v = usage.get(k) if isinstance(usage, dict) else None
            if isinstance(v, int) and not isinstance(v, bool) and v >= 0:
                side[k] += v
                side["total"] += v


def claude_tokens_used():
    acc = getattr(USAGE, "acc", None)
    return acc["claude"]["total"] if acc else 0


def parse_cli_output(stdout):
    """(text, usage) from the CLI's result: the last `"type": "result"` line of stream-json, or the one object of `--output-format json`.
    Output without a result, such as plain text, is an error and never a review; a result that reports is_error raises like a failed run does."""
    raw = (stdout or "").strip()
    data = None
    for line in reversed(raw.splitlines()):
        try:
            found = json.loads(line)
        except ValueError:
            continue
        if isinstance(found, dict) and found.get("type") == "result":
            data = found
            break
    if data is None:
        try:
            data = json.loads(raw)
        except ValueError:
            data = None
    if not isinstance(data, dict) or not ("result" in data or data.get("type") == "result"):
        raise RuntimeError("claude finished without a result")
    if data.get("is_error"):
        raise failure(error_text(data) or "claude failed")
    return str(data.get("result") or "").strip(), data.get("usage")


# OpenCode models list low, high and max as their reasoning levels (no medium), so Quick, Standard and Thorough ask for exactly those.
OPENCODE_EFFORT = {"low": "low", "medium": "high", "high": "max"}
cli_run = progress.run_cli


OPENCODE_TURNS = 16  # OpenCode models explore a checkout slowly: 30 turns of ~30 s each ran past CLAUDE_TIMEOUT, or ended on the turn limit with no review


class ReviewerStalled(RuntimeError):
    """The reviewer ran out of time or turns before it wrote a review (it was working, just too slowly)."""


class PrintedToolCall(ReviewerStalled):
    """The reviewer answered with a tool call written out as text, which is not a review."""


def failure(why):
    """ReviewerStalled for a CLI that ran out of turns (a retry may finish it), else RuntimeError."""
    return (ReviewerStalled if "maximum number of turns" in why else RuntimeError)(why)


def error_text(data):
    why = "; ".join(str(e) for e in data.get("errors") or []) or str(data.get("result") or data.get("subtype") or "")
    return errorlog.scrub(why)[-400:] if why else ""


def cli_failure(out):
    """Why the CLI failed: its own error (for example the turn limit) when it printed one, else what it wrote to stderr."""
    data = None
    for line in reversed((out.stdout or "").strip().splitlines()):  # stream-json ends with the result line; --output-format json is one object
        try:
            data = json.loads(line)
        except ValueError:
            continue
        break
    if isinstance(data, dict) and data.get("is_error"):
        why = error_text(data)
        if why:
            return why
    return errorlog.scrub(out.stderr or out.stdout or "claude failed")[-400:]


NO_TOOLS_SYSTEM = ("\n\nYou have no tools in this run: nothing can be opened, searched or run, whatever the instructions above say about reading code. "
                   "Do not write tool calls or any markup for them. Write the answer in plain text from the material you were given.")


def run_claude(prompt, system, model, effort, cwd, max_turns=None, deadline=None, session=None):
    if model not in OPENCODE_MODELS:
        return run_cli_model(prompt, system, model, effort, cwd, max_turns, deadline, session)
    with OPENCODE_SLOT:
        return run_cli_model(prompt, system, model, effort, cwd, max_turns, deadline)


def run_cli_model(prompt, system, model, effort, cwd, max_turns=None, deadline=None, session=None):
    env = claude_env(model)
    timeout = CLAUDE_TIMEOUT
    turns = max_turns or (MAX_TURNS if cwd else 3)
    if model in OPENCODE_MODELS:
        if OPENCODE_MODELS[model] in opencode_direct.GONE:
            raise opencode_direct.ModelGone(f"OpenCode no longer offers {OPENCODE_MODELS[model]}: choose another model in Settings")
        effort = OPENCODE_EFFORT.get(effort, effort)
        timeout = OPENCODE_CALL_TIMEOUT
        if cwd and not max_turns:
            turns = OPENCODE_TURNS
            timeout = OPENCODE_EXPLORE_TIMEOUT
            system += (f"\n\nTool budget: you can make at most {turns - 3} tool calls in total. Open only the files that matter, read them in as few calls as you can, "
                       "and write the whole review before the budget runs out. A short review from what you read beats none.")
    elif cwd:
        system += (f"\n\nTurn budget: this run ends after {turns} turns, and each message that uses tools is one turn. Read several files in one message, "
                   f"and write the whole review by turn {max(1, turns - 2)}. A short review from what you read beats none.")
    if cwd:
        system += readcap.NOTE
    if not cwd and model in OPENCODE_MODELS:
        system += NO_TOOLS_SYSTEM
    if deadline:
        left = int(deadline - time.time())
        if left < 1:
            raise ReviewerStalled("the review time budget ran out")
        timeout = min(timeout, left)
    if not cwd and model in OPENCODE_MODELS:
        return opencode_direct.complete(prompt, system, model, timeout)
    trace = progress.current()
    progress_on_line = progress.listener(trace, cwd) if trace is not None else None
    on_line = progress_on_line
    if model in CLAUDE_MODELS:
        launch_token = env.get("CLAUDE_CODE_OAUTH_TOKEN")
        launch_account = "token:" + quota.digest(launch_token) if launch_token else None
        def observe_line(line):
            quota.observe_stream(line, account=launch_account)
            if progress_on_line is not None:
                progress_on_line(line)
        on_line = observe_line
    if remote.active() and model in CLAUDE_MODELS and not session:
        out = remote.run(prompt, system, model, effort, turns, timeout, cwd)
        if progress_on_line is not None:
            for line in out.stdout.splitlines():
                progress_on_line(line)
    else:
        out = cli_execute(prompt, system, model, effort, cwd, turns, timeout, env, session, on_line)
    if model in OPENCODE_MODELS:
        opencode_direct.note_cli_result(out.stdout, OPENCODE_MODELS[model], opencode_key())
    if out.returncode != 0 or not out.stdout.strip():
        why = cli_failure(out)
        raise failure(why)
    text, usage = parse_cli_output(out.stdout)
    usage_add(model, usage)
    if session:
        session["used"] = True
    if not text:
        raise RuntimeError("claude returned an empty result")
    if leaks_secret(text):
        raise RuntimeError("review discarded: it contained something that looks like a secret")
    if printed_tool_call(text):
        raise PrintedToolCall("the reviewer ended on a tool call instead of writing the review")
    return text


def cli_execute(prompt, system, model, effort, cwd, turns, timeout, env=None, session=None, on_line=None):
    """Build the CLI command and run it in the reviewer sandbox; returns the finished process. app/worker.py calls this for remote slots."""
    env = env or claude_env(model)
    # stream-json (which needs --verbose) with partial messages lets the dashboard show what the model reads and writes while it runs (progress.py).
    sys_flag = "--append-system-prompt" if cwd else "--system-prompt"
    # Security constraint: cwd is the pull request's own tree, so the CLI must never load its settings, hooks, MCP servers or CLAUDE.md.
    cmd = [CLAUDE, "-p", "--setting-sources", "user", "--strict-mcp-config", "--model", OPENCODE_MODELS.get(model) or META_MODELS.get(model, model), "--effort", effort, "--output-format", "stream-json", "--verbose", "--include-partial-messages",
           "--max-turns", str(turns), *(("--resume" if session["used"] else "--session-id", session["id"]) if session else ("--no-session-persistence",)), sys_flag, system, "--settings", reviewer_settings(cwd)]
    cmd += ["--tools", READ_TOOLS, "--allowedTools", READ_TOOLS] if cwd else ["--tools", ""]
    try:
        with contextlib.nullcontext(session["box"]) if session else isolation.sandbox(cwd, model in OPENCODE_MODELS or model in META_MODELS or bool(read_secret("claude-oauth-token")), isolation_layout()) as box:
            if box:
                cmd, env["HOME"], env["TMPDIR"] = box.wrap(cmd), box.home, box.home
            else:
                cmd = isolation.uncapped(cmd)
            return cli_run(cmd, input=prompt, timeout=timeout, cwd=str(cwd) if cwd else box.home if box else "/tmp", env=env, on_line=on_line)
    except subprocess.TimeoutExpired:
        raise ReviewerStalled(f"the reviewer did not finish within {timeout} seconds") from None


BOT = {}
BOT_LOCK = threading.RLock()


def bot_credentials():
    if appauth.enabled():
        return "app:" + read_secret("github-app-id")
    return "token:" + hashlib.sha256(read_secret("github-token").encode("utf-8")).hexdigest()


def bot_login():
    with BOT_LOCK:
        identity = bot_credentials()
        if BOT.get("identity") != identity or "login" not in BOT:
            login = appauth.bot_login() if identity.startswith("app:") else json.loads(gh("/user"))["login"].lower()
            if bot_credentials() != identity:
                raise RuntimeError("GitHub credentials changed while reading the service identity")
            BOT.update(identity=identity, login=login)
        return BOT["login"]


def legacy_login():
    """The personal account that posted comments before the server used the GitHub App (secrets/github-legacy-login, else read once from the
    personal token), or "" when the app is not in use or there is none."""
    with BOT_LOCK:
        if not appauth.enabled():
            return ""
        name, token = read_secret("github-legacy-login").lower().lstrip("@"), read_secret("github-token")
        identity = (name, hashlib.sha256(token.encode("utf-8")).hexdigest())
        if BOT.get("legacy_identity") != identity or "legacy" not in BOT:
            if not name and token:
                name = json.loads(api("/user", "application/vnd.github+json", as_legacy=True))["login"].lower()
            if not appauth.enabled() or identity != (read_secret("github-legacy-login").lower().lstrip("@"),
                                                      hashlib.sha256(read_secret("github-token").encode("utf-8")).hexdigest()):
                raise RuntimeError("GitHub credentials changed while reading the legacy identity")
            BOT.update(legacy_identity=identity, legacy=name)
        return BOT["legacy"]


def is_mine(login):
    """True for a comment author that is this server: the app's bot, or the personal account it replaced."""
    login = (login or "").lower()
    return bool(login) and login in (bot_login(), legacy_login())


def legacy_kw(login):
    """Keyword arguments for gh_write when editing a comment by `login`: only the old personal account's comments need the personal token."""
    legacy = legacy_login()
    return {"as_legacy": True} if legacy and (login or "").lower() == legacy and legacy != bot_login() else {}


def suggestion_marker(kind, model, sha):
    return f"<!-- pr-review-suggestion:{kind}:{REVIEWER.get(model, '?')}:{sha[:12]} -->"


def suggestion_ids(repo, number, marker):
    """The inline suggestion comments an earlier run on the same commit posted (only this server's own accounts, only with this marker), as {"id", "login", "body", "path", "line", "start_line"}."""
    return [{"id": item["id"], "login": (item.get("user") or {}).get("login") or "", "body": item.get("body") or "", "path": item.get("path"),
             "line": item.get("line") or item.get("original_line"), "start_line": item.get("start_line") or item.get("original_start_line")}
            for item in gh_pages(f"/repos/{repo}/pulls/{number}/comments") if is_mine((item.get("user") or {}).get("login")) and marker in (item.get("body") or "")]


def same_place(old, new):
    return old["path"] == new["path"] and old["line"] == new["line"] and old["start_line"] == new.get("start_line")


def clear_suggestions(repo, number, ids):
    for old in ids:
        gh_write("DELETE", f"/repos/{repo}/pulls/comments/{old['id']}", None, **legacy_kw(old["login"]))


def post_suggestions(repo, number, sha, model, items, kind="review"):
    """Post the anchored code suggestions as one pull request review whose comments carry ```suggestion blocks (red/green with a
    Commit suggestion button). Returns (items now shown inline, error or None). Items that are not anchored, or all of them when this fails
    or the setting is off, go into the summary comment as ```diff blocks instead. The inline comments an earlier run on the same commit
    posted stay: one that is still wanted (same file and lines) is edited in place when its text changed and left alone otherwise, only the
    new ones go into a new review (a review that was posted stays in the conversation even when its comments are deleted, so none is posted
    without comments), and the ones no longer wanted are deleted after that, also when there is nothing to post."""
    anchored = [i for i in items or [] if i.get("anchored")]
    inline = anchored if anchored and load_settings()["inline_suggestions"] else []
    marker = suggestion_marker(kind, model, sha)
    try:
        old, fresh = suggestion_ids(repo, number, marker), []
        for item in inline:
            c = suggestions.review_comment(item, sanitize_comment)
            c["body"] += "\n" + marker
            fid = item.get("finding_id")
            if kind == "review" and isinstance(fid, str) and findings.ID_RE.fullmatch(fid):
                c["body"] += "\n<!-- pr-review-finding:" + fid + " -->"
            same = next((o for o in old if same_place(o, c)), None)
            if same is None:
                fresh.append(c)
                continue
            old.remove(same)
            if same["body"].replace(suggestions.FIXED_DONE, suggestions.FIXED_OPEN, 1) != c["body"]:
                gh_write("PATCH", f"/repos/{repo}/pulls/comments/{same['id']}", {"body": c["body"]}, **legacy_kw(same["login"]))
        if fresh:
            gh_write("POST", f"/repos/{repo}/pulls/{number}/reviews", {"commit_id": sha, "event": "COMMENT", "comments": fresh,
                                                                      "body": f"Suggested changes from reviewer {REVIEWER.get(model, '?')} for commit `{sha[:7]}`."})
    except Exception as exc:
        errorlog.report("github", "Posting inline suggestions failed", exc, repo=repo, number=number, sha=sha, model=model)
        return [], errorlog.scrub(str(exc))[:200]
    try:
        clear_suggestions(repo, number, old)
    except Exception as exc:
        errorlog.report("github", "Removing the earlier inline suggestions failed", exc, repo=repo, number=number, sha=sha, model=model)
    return inline, None


def suggestions_markdown(items, inline):
    rest = [i for i in items or [] if i not in inline]
    note = f"_{len(inline)} suggested change{'' if len(inline) == 1 else 's'} posted on the changed lines._" if inline else ""
    return "\n\n".join(p for p in (note, suggestions.fallback_markdown(rest, sanitize_comment)) if p)


def push_comment(repo, number, sha, text, model, items=None, lead="", followup=None, held=False):
    """Post a finished review as a new comment (see review_comments) and return its URL. A held review posts only its notice (no suggestions)."""
    meta = json.loads(gh(f"/repos/{repo}/pulls/{number}"))
    is_merged = bool(meta.get("merged_at"))
    if meta.get("state") != "open" and not is_merged:
        raise ValueError("pull request is not open")
    inline, _ = ([], None) if (held or is_merged) else post_suggestions(repo, number, sha, model, items)
    more = "" if held else suggestions_markdown(items, inline)
    if load_settings()["comment_style"] == "board":
        return board.post(repo, number, sha, model, more)
    return review_comments.push(repo, number, sha, model, lambda context: comment_body(sha, text, model, lead, context, more), followup)


def post_review(repo, number, sha, model):
    with POST_LOCK:
        if repo not in REPOS:
            raise ValueError("the repository was removed from the list")
        review = load_review(repo, number, sha, model)
        if not review or review.get("state") != "done":
            raise ValueError("no finished review for that model")
        held = grading.held_count(review.get("grade")) > 0
        try:
            store = findings.load(repo, number, model)
            current = "" if held else reviewer.findings_md(store, sha, model, findings.repeats_in(repo, number, model, store))  # the state now, not when the review finished
            url = push_comment(repo, number, sha, review.get("text", ""), model, review.get("suggestions"), current,
                               review.get("followup"), held)
        except Exception as exc:
            update_review(repo, number, sha, model, post_error=errorlog.scrub(str(exc))[:200])
            raise
        mark_posted(repo, number, sha, model, url)
        review_threads.reconcile(repo, number, model)
        checklist.sync(repo, number, model)
        return url


COMMAND_JOB = None
ON_PRS_UPDATE = None


def move_key(table, key, sha):
    """A queued job whose pull request got new commits runs for the new head. Move its entry in `table` (RUNNING, or the commands' RUN)
    to the key with the new commit, or raise Superseded when that key is already queued or running."""
    new = key[:2] + (sha,) + key[3:]
    with RUN_LOCK:
        if new in table:
            raise Superseded("the newer commit is already queued")
        table[new] = table.pop(key, {"state": "running"})
    return new


def unqueue(key):
    """Take a queued review's job out of the worker queues. True when it was still waiting there (no worker holds it yet)."""
    removed = False
    for jobs in (JOBS, CLAUDE_JOBS):
        with jobs.mutex:
            for job in [j for j in jobs.queue if len(j) == 5 and tuple(j[:4]) == key]:
                jobs.queue.remove(job)
                removed = True
    return removed


def queue_order():
    """Everything waiting for a worker, oldest first: the keys of the queued reviews and of the queued commands, which share one worker queue.
    Call with RUN_LOCK held."""
    waiting = [(RUNNING.get(key, {}).get("seq", 0), key) for key in QUEUE] + COMMAND_WAITING()
    return [key for _, key in sorted(waiting, key=lambda item: item[0])]


def cancel_status(repo, number=None, model=None):
    """(cancelled, refused): how many reviews of the pull request (every commit; one model when given) were cancelled, and how many were already
    saving or posting their result (Trace.commit), which can no longer be cancelled. A queued review is taken out of the worker queue, or marked
    so the worker holding it skips it; a running one has its CLI processes killed and its result discarded."""
    count = refused = 0
    with RUN_LOCK:
        for key, entry in list(RUNNING.items()):
            if key[0] != repo or (number is not None and key[1] != number) or (model and key[3] != model):
                continue
            if entry.get("state") == "queued":
                RUNNING.pop(key, None)
                if entry.get("timer") is not None:
                    entry["timer"].cancel()
                else:
                    if key in QUEUE:
                        QUEUE.remove(key)
                    if not unqueue(key):
                        CANCELLED.add(entry.get("attempt") or key)
            elif entry.get("progress") is not None:
                if not entry["progress"].cancel():
                    refused += 1
                    continue
            else:
                continue
            count += 1
    return count, refused


def cancel_review(repo, number, model=None):
    """Cancel the queued and running reviews of a pull request. Returns how many were cancelled."""
    return cancel_status(repo, number, model)[0]


RATE_WAITS = 4


def rate_limit_of(exc):
    """The RateLimited error behind an exception, or None."""
    while exc is not None and not getattr(exc, "rate_limited", False):
        exc = exc.__cause__
    return exc


def _requeue_later(job, delay):
    key = tuple(job[:4])

    def requeue():
        with RUN_LOCK:
            if (RUNNING.get(key) or {}).get("timer") is not timer or job.attempt in CANCELLED:
                return
            RUNNING[key] = {"state": "queued", "effort": job[4], "queued_at": time.time(), "seq": next(SEQ), "attempt": job.attempt}
            QUEUE.append(key)
            JOBS.put(job)
    timer = threading.Timer(delay, requeue)
    timer.daemon = True
    with RUN_LOCK:
        if job.attempt in CANCELLED:
            return
        RUNNING[key] = {"state": "queued", "effort": job[4], "queued_at": time.time(), "seq": next(SEQ), "attempt": job.attempt, "timer": timer}
        timer.start()


def transient_worker_failure(exc):
    """True for transient remote-worker or Bun runtime crashes that should be retried once automatically."""
    if isinstance(exc, remote.WorkerError):
        return True
    msg = str(exc).strip().lower()
    return "bug in bun" in msg or msg.startswith('{"type":"rate_limit_event"')


def wait_out_rate_limit(job, until):
    """A review that ran into GitHub's rate limit is put back in the queue once the limit resets, instead of failing and asking a person to run it again."""
    job = job if isinstance(job, Job) else Job(job)
    job.waits += 1
    _requeue_later(job, max(until - time.time(), 30.0) + 5.0)


def process_job(job):
    if job[0] == "cmd":
        return COMMAND_JOB(job)
    repo, number, sha, model, effort = job
    key = (repo, number, sha, model)
    attempt = getattr(job, "attempt", None) or key
    with RUN_LOCK:
        if attempt in CANCELLED:
            CANCELLED.discard(attempt)
            return
        if repo not in REPOS:
            RUNNING.pop(key, None)
            if key in QUEUE:
                QUEUE.remove(key)
            print("review skipped", key, "the repository was removed", flush=True)
            return
        trace = progress.begin(model, effort)
        RUNNING[key] = {"state": "running", "effort": effort, "progress": trace, "queued_at": (RUNNING.get(key) or {}).get("queued_at")}
        if key in QUEUE:
            QUEUE.remove(key)

    def moved(new_sha):
        nonlocal key
        key = move_key(RUNNING, key, new_sha)
    try:
        if getattr(job, "post_merge", False):
            run_job(repo, number, sha, model, effort, moved, post_merge=True)
        else:
            run_job(repo, number, sha, model, effort, moved)
        if trace.cancelled:
            raise Superseded("cancelled")
        if repo not in REPOS:
            progress.note("Not posted: the repository was removed from the list while this review ran", "warn")
        elif load_settings()["auto_post"] and not (load_review(repo, number, key[2], model) or {}).get("superseded"):
            progress.step("Posting comments", "the summary comment and any inline suggestions on GitHub")
            try:
                post_review(repo, number, key[2], model)
                progress.detail("Posted to the pull request on GitHub")
            except Exception as exc:
                progress.note("Posting failed: " + errorlog.scrub(str(exc))[:200], "warn")
                errorlog.report("github", "Posting the review comment failed", exc, key=key)
        fixcheck.after_review(repo, number, key[2], model)
        trace.finish("done")
        update_review(repo, number, key[2], model, progress=trace.snapshot(stored=True))
    except Superseded as exc:
        print("review skipped", key, errorlog.scrub(str(exc)), flush=True)
    except Exception as exc:
        if trace.cancelled:
            print("review cancelled", key, flush=True)
            return
        limit = rate_limit_of(exc)
        if limit and getattr(job, "waits", 0) < RATE_WAITS:
            print("review waits for GitHub's rate limit", key, flush=True)
            return wait_out_rate_limit(job, limit.until)
        if transient_worker_failure(exc) and getattr(job, "retries", 0) < 2:
            job = job if isinstance(job, Job) else Job(job)
            job.retries = getattr(job, "retries", 0) + 1
            if isinstance(exc, remote.WorkerError):
                job.local_only = True
            errorlog.warn("review", "Retrying review after transient worker failure", exc, key=key)
            return _requeue_later(job, 10.0)
        errorlog.report("review", "Review failed", exc, key=key)
        trace.finish("failed", exc)
        failed = {"state": "failed", "model": model, "effort": effort, "error": errorlog.scrub(str(exc))[-400:], "finished": time.time(),
                  "posted": None, "post_error": None, "progress": trace.snapshot(stored=True)}
        earlier = load_review(repo, number, key[2], model)
        if earlier and earlier.get("state") == "done":
            update_review(repo, number, key[2], model, rerun_failure={"error": failed["error"], "finished": failed["finished"]})
        else:
            save_review(repo, number, key[2], model, failed)
    finally:
        progress.end()
        with RUN_LOCK:
            if (RUNNING.get(key) or {}).get("progress") is trace:
                RUNNING.pop(key, None)
        pacing.force(repo, number)
        ready.refresh(repo, number, key[2])


@contextlib.contextmanager
def logged(what):
    """An optional part of a response that may fail without failing the request; the failure is recorded on the Logs page."""
    try:
        yield
    except Exception as exc:
        errorlog.warn("server", what, exc)


SLOT_HELD = threading.local()


@contextlib.contextmanager
def slot_released():
    """Gives the Claude slot back while the block runs (local-model work that needs no Claude), then waits for one again. Does nothing on a thread that holds no slot."""
    if not getattr(SLOT_HELD, "on", False):
        yield
        return
    CLAUDE_SLOT.release()
    try:
        yield
    finally:
        CLAUDE_SLOT.acquire()


def run_one(job):
    """OpenCode and Meta reviews run side by side (REVIEW_WORKERS of them); a Claude review or a command waits for one of the CLAUDE_SLOTS Claude slots."""
    if len(job) == 5 and (job[3] in OPENCODE_MODELS or job[3] in META_MODELS):
        return process_job(job)
    with CLAUDE_SLOT:
        SLOT_HELD.on = True
        try:
            return process_job(job)
        finally:
            SLOT_HELD.on = False


def uses_claude_slot(job):
    return not (len(job) == 5 and (job[3] in OPENCODE_MODELS or job[3] in META_MODELS))


def dispatch(job):
    """A job that needs the Claude slot is handed to claude_lane instead of waiting for it here, so it never occupies a worker an OpenCode
    review could use."""
    if uses_claude_slot(job):
        CLAUDE_JOBS.put(job)
    else:
        run_one(job)


def worker():
    while True:
        job = JOBS.get()
        try:
            dispatch(job)
        except Exception as exc:
            errorlog.report("server", "Review worker error", exc, key=tuple(job) if isinstance(job, (tuple, list)) else None)


def claude_lane():
    with remote.LOCAL_LOCK:
        remote.LOCAL["idle"] += 1
        remote.LOCAL["lanes"] += 1
    while True:
        job = CLAUDE_JOBS.get()
        try:
            with remote.local_busy():
                run_one(job)
        except Exception as exc:
            errorlog.report("server", "Review worker error", exc, key=tuple(job) if isinstance(job, (tuple, list)) else None)


def validate(repo, number, model, effort):
    if repo not in REPOS or model not in MODELS or effort not in EFFORTS or not isinstance(number, int) or isinstance(number, bool):
        raise ValueError("unknown repository, model, effort or pull request")


def require_configured(model=None):
    state = configured()
    if model in OPENCODE_MODELS:
        if not (state["github"] and state["opencode"]):
            raise Missing("GitHub token or OpenCode API key is not set on the server")
    elif model in META_MODELS:
        if not (state["github"] and state["meta"]):
            raise Missing("GitHub token or Meta API key is not set on the server")
    elif not (state["github"] and state["claude"]):
        raise Missing("GitHub or Claude token is not set on the server")


def _merged_pr_entry(repo, number):
    meta = json.loads(gh(f"/repos/{repo}/pulls/{number}"))
    if not meta.get("merged_at"):
        raise ValueError("that pull request is not open or merged")
    sha = str((meta.get("head") or {}).get("sha") or "")
    if not sha:
        raise ValueError("merged pull request has no head commit")
    return {"repo": repo, "number": number, "sha": sha, "title": str(meta.get("title") or ""), "base": str((meta.get("base") or {}).get("ref") or ""),
            "merged_at": meta.get("merged_at"), "post_merge": True}


def queue_pr(repo, number, model, effort, prs, confirmed=False, allow_merged=False):
    validate(repo, number, model, effort)
    pr = next((p for p in prs if p["repo"] == repo and p["number"] == number), None)
    if pr is None:
        if not allow_merged:
            raise ValueError("that pull request is not open")
        pr = _merged_pr_entry(repo, number)
    post_merge = bool(pr.get("post_merge"))
    if not post_merge and not confirmed and ci_failing(pr):
        raise CIFailed("CI is failing, so a review is not needed yet. Fix CI first, or run the review anyway.")

    if not post_merge and gate.limits(repo):
        if (repo, number, pr["sha"]) not in DETAILS:
            fetch_detail(pr)
        why = gate.too_large(dict(pr, **DETAILS.get((repo, number, pr["sha"]), {})))
        if why:
            raise ValueError(why[0].upper() + why[1:])
    key = (repo, number, pr["sha"], model)
    with RUN_LOCK:
        if key in RUNNING:
            return pr["sha"], False
        if len(QUEUE) + COMMAND_BACKLOG() >= MAX_QUEUE:
            raise Busy("the review queue is full, wait for some reviews to finish")
        job = Job((repo, number, pr["sha"], model, effort))
        job.attempt = uuid.uuid4().hex
        job.post_merge = post_merge
        RUNNING[key] = {"state": "queued", "effort": effort, "queued_at": time.time(), "seq": next(SEQ), "attempt": job.attempt, "post_merge": post_merge}
        QUEUE.append(key)
        JOBS.put(job)
    return pr["sha"], True


def attempt_effort(repo, number, sha, model, fallback):
    with RUN_LOCK:
        return (RUNNING.get((repo, number, sha, model)) or {}).get("effort", fallback)


def with_defaults(model, effort):
    saved = load_settings()
    return model or saved["default_model"], effort or saved["default_effort"]


def enqueue(repo, number, model=None, effort=None, confirmed=False, allow_merged=False):
    model, effort = with_defaults(model, effort)
    validate(repo, number, model, effort)
    require_configured(model)
    sha, fresh = queue_pr(repo, number, model, effort, open_prs(force=True), confirmed, allow_merged=allow_merged)
    return sha, fresh, effort if fresh else attempt_effort(repo, number, sha, model, effort)


def enqueue_batch(items, model=None, effort=None, confirmed=False, allow_merged=False):
    model, effort = with_defaults(model, effort)
    if not isinstance(items, list) or len(items) > MAX_BATCH or model not in MODELS or effort not in EFFORTS:
        raise ValueError("expected up to %d items, a known model and a known effort" % MAX_BATCH)
    require_configured(model)
    prs = open_prs(force=True)
    queued, skipped = [], []
    for item in items:
        repo, number = (item.get("repo"), item.get("number")) if isinstance(item, dict) else (None, None)
        try:
            sha, fresh = queue_pr(repo, number, model, effort, prs, confirmed, allow_merged=allow_merged)
        except (ValueError, Busy, CIFailed) as exc:
            skipped.append({"repo": repo if isinstance(repo, str) else None, "number": number if isinstance(number, int) else None, "reason": errorlog.scrub(str(exc))})
            continue
        if fresh:
            queued.append({"repo": repo, "number": number, "sha": sha})
        else:
            skipped.append({"repo": repo, "number": number, "reason": "already running", "effort": attempt_effort(repo, number, sha, model, effort)})
    return {"queued": queued, "skipped": skipped}


def handle_run(body):
    allow_merged = body.get("allow_merged") is True
    if "items" in body:
        return 202, enqueue_batch(body["items"], body.get("model"), body.get("effort"), body.get("confirm_ci_failed") is True, allow_merged=allow_merged)
    sha, fresh, effort = enqueue(body.get("repo"), body.get("number"), body.get("model"), body.get("effort"), body.get("confirm_ci_failed") is True, allow_merged=allow_merged)
    return 202, {"queued": True, "sha": sha} if fresh else {"queued": False, "sha": sha, "reason": "already running", "effort": effort}


def handle_cancel(body):
    repo, number, model = body.get("repo"), body.get("number"), body.get("model")
    with RUN_LOCK:
        live = any(key[0] == repo for key in RUNNING)
    if not (repo in REPOS or live) or not isinstance(number, int) or isinstance(number, bool) or (model is not None and model not in MODELS):
        raise ValueError("bad request")
    cancelled, refused = cancel_status(repo, number, model)
    return 200, dict({"cancelled": cancelled}, **({"committing": refused} if refused else {}))


def handle_settings(body):
    try:
        updated = update_settings({k: v for k, v in body.items() if k not in ("_user", "_expected")}, body.get("_expected"))
    except SettingsConflict as exc:
        return 409, {"error": str(exc), "settings": settings_view()}
    return 200, dict(updated, can_edit=True, owner_only=True, owner_set=bool(SETTINGS_OWNERS))


def handle_migrate_boards(body):
    if load_settings()["comment_style"] != "board":
        raise ValueError("review comments are set to a comment per review, so there is no board to build")
    if not configured()["github"]:
        raise ValueError("GitHub token is not set on the server")
    return 200, board.migrate_all(live_prs())


def handle_post(body):
    repo, number, sha, model = body.get("repo"), body.get("number"), body.get("sha"), body.get("model")
    if repo not in REPOS or not isinstance(number, int) or isinstance(number, bool) or not isinstance(sha, str) or not sha.isalnum() or model not in MODELS:
        raise ValueError("bad request")
    return 200, {"url": post_review(repo, number, sha, model)}


def handle_notes(body):
    if not isinstance(body.get("_expected"), str):
        raise SettingsConflict("Read the current reviewer notes first and send their global text as _expected. Your draft was not saved.")
    return 200, {"saved": save_notes(body.get("repo") or "global", body.get("text"), body["_expected"])}


def handle_finding(body):
    repo, number, model = body.get("repo"), body.get("number"), body.get("model")
    if repo not in REPOS or not isinstance(number, int) or isinstance(number, bool) or not (model in MODELS or model in findings.stored_models(repo, number)):
        raise ValueError("bad request")
    if body.get("preview") is True:
        return 200, {"candidates": learning.preview_similar(repo, number, model, body.get("id")), "limit": findings.MAX_BULK}
    with POST_LOCK, checklist.sync_lock(repo, number, model):
        if body.get("status") == "open":
            checklist.mark_pending(repo, number, model)
        snapshot, also, failed = learning.set_finding_status(repo, number, model, body)
        pacing.force(repo, number)
        ready.soon(repo, number)
        gate.publish_soon()
        if body.get("status") == "open":
            checklist.retry_one(repo, number, model)
        elif load_settings()["comment_style"] == "board":
            checklist.sync(repo, number, model)
    return 200, {"findings": snapshot, "also": also, "failed": failed}


def handle_feedback(body):
    repo, number, sha, model, rating, note = (body.get(k) for k in ("repo", "number", "sha", "model", "rating", "note"))
    note = (note or "").strip() if isinstance(note, str) or note is None else None
    if (repo not in REPOS or not isinstance(number, int) or isinstance(number, bool) or not isinstance(sha, str) or not (sha.isascii() and sha.isalnum())
            or model not in MODELS or rating not in RATINGS or note is None or len(note) > NOTE_MAX):
        raise ValueError("bad request")
    user = str(body.get("_user") or "")[:80]
    lesson = learning.add_lesson(repo, note, user, "teach", number=number) if body.get("teach") is True and note else None
    entry = {"at": int(time.time()), "user": user, "repo": repo, "number": number, "sha": sha, "model": model, "rating": rating, "note": note}
    with FILE_LOCK:
        (DATA / "feedback.jsonl").parent.mkdir(parents=True, exist_ok=True)
        with open(DATA / "feedback.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(entry) + "\n")
    return 200, {"saved": True, "lesson": lesson and lesson["id"]}


TAIL_MAX_BYTES = 4 * 1024 * 1024


def tail_lines(path, limit, block=65536, with_truncation=False):
    if limit <= 0:
        return ([], False) if with_truncation else []
    if block <= 0:
        raise ValueError("History read block size must be positive")
    with open(path, "rb") as f:
        end = f.seek(0, os.SEEK_END)
        chunks, size, newlines = [], 0, 0
        while end > 0 and newlines <= limit and size < TAIL_MAX_BYTES:
            start = max(0, end - min(block, TAIL_MAX_BYTES - size))
            f.seek(start)
            chunk = f.read(end - start)
            if len(chunk) != end - start:
                break
            chunks.append(chunk)
            size += end - start
            newlines += chunk.count(b"\n")
            end = start
    lines = b"".join(reversed(chunks)).split(b"\n")
    complete = [line.decode("utf-8", "replace") for line in (lines[1:] if end > 0 else lines) if line.strip()]
    truncated = end > 0 or len(complete) > limit
    result = complete[-limit:]
    return (result, truncated) if with_truncation else result


def feedback_cases(limit=100, with_truncation=False):
    try:
        lines, truncated = tail_lines(DATA / "feedback.jsonl", limit, with_truncation=True)
    except OSError:
        return ([], False) if with_truncation else []
    out = []
    for line in lines:
        try:
            out.append(json.loads(line))
        except ValueError:
            pass
    return (out, truncated) if with_truncation else out


DISPROVAL_TAG_RE = re.compile(r"(?:[A-Za-z][\w.]{0,30}-)?F\d{1,6}")


def handle_disproval_comment(body):
    import blocking
    repo, number, user = body.get("repo"), body.get("number"), str(body.get("_user") or "").lower()
    tag = str(body.get("tag") or "").strip()
    summary = sanitize_comment(re.sub(r"\s+", " ", str(body.get("summary") or "")).strip()[:260]).strip()
    if (repo not in REPOS or not isinstance(number, int) or isinstance(number, bool) or number < 1 or not DISPROVAL_TAG_RE.fullmatch(tag)
            or not summary):
        raise ValueError("bad request: needs a reviewed repository, a pull request number, a finding tag such as A-F1 and a summary")
    if not blocking.LOGIN_RE.fullmatch(user) or not blocking.authorized(repo, user):
        raise ValueError("only people who may explain findings on this repository can post a disproval")
    evidence = str(body.get("evidence") or "").replace("`", "'").strip()[:1500]
    text = f"{tag}: DISPROVED — {summary}" + (f"\n\nEvidence:\n```\n{evidence}\n```" if evidence else "")
    reply = f"<!-- pr-review-disproval by={user} -->\n{sanitize_comment(text)}"
    raw = gh_write("POST", f"/repos/{repo}/issues/{number}/comments", {"body": reply})
    data = json.loads(raw) if isinstance(raw, (str, bytes)) else (raw or {})
    pacing.force(repo, number)
    ready.soon(repo, number)
    return 200, {"url": data.get("html_url", ""), "id": data.get("id")}


def _is_director(headers, user):
    return can_change_settings(user) or mcp_http.is_director_ip(mcp_http.client_ip(headers))


def handle_chat(body):
    if not isinstance(body, dict):
        return 400, {"error": "expected a JSON object"}
    sender = (body.get("_user") or "").strip().lower() or "dashboard"
    try:
        if body.get("action") == "create_channel":
            return 200, chat.create_channel(sender=sender, channel=body.get("channel"), director=bool(body.get("_director")))
        if body.get("action") in ("archive_channel", "unarchive_channel"):
            return 200, chat.archive_channel(sender=sender, channel=body.get("channel"),
                                             archived=body.get("action") == "archive_channel", director=bool(body.get("_director")))
        return 200, chat.post(sender=sender, text=body.get("text", ""), channel=body.get("channel") or "general",
                              reply_to=body.get("reply_to"), repo=body.get("repo"), number=body.get("number"),
                              attachments=body.get("attachments"), director=bool(body.get("_director")), ip=body.get("_ip"), kind="user")
    except ValueError as exc:
        return 400, {"error": str(exc)}


def handle_chat_pin(body):
    if not isinstance(body, dict):
        return 400, {"error": "expected a JSON object"}
    if not body.get("_director"):
        return 403, {"error": "director mode required"}
    sender = (body.get("_user") or "").strip().lower() or "dashboard"
    try:
        if body.get("banner"):
            return 200, chat.set_banner(sender, channel=body.get("channel") or "general",
                                        message_id=body.get("message_id"), clear=bool(body.get("unpin", False)))
        return 200, chat.pin(sender, channel=body.get("channel") or "general",
                             message_id=body.get("message_id"), unpin=bool(body.get("unpin", False)))
    except ValueError as exc:
        return 400, {"error": str(exc)}


def handle_chat_react(body):
    if not isinstance(body, dict):
        return 400, {"error": "expected a JSON object"}
    sender = (body.get("_user") or "").strip().lower() or "dashboard"
    try:
        return 200, chat.react(sender, message_id=body.get("message_id"), emoji=body.get("emoji"))
    except (ValueError, TypeError) as exc:
        return 400, {"error": str(exc)}


def handle_chat_upload(body):
    if not isinstance(body, dict):
        return 400, {"error": "expected a JSON object"}
    sender = (body.get("_user") or "").strip().lower() or "dashboard"
    try:
        return 200, chat.save_upload(sender, filename=body.get("filename", ""), content_base64=body.get("content_base64"),
                                     text=body.get("text"), mime_type=body.get("mime_type"))
    except ValueError as exc:
        return 400, {"error": str(exc)}


def handle_chat_profile(body):
    if not isinstance(body, dict):
        return 400, {"error": "expected a JSON object"}
    sender = (body.get("_user") or "").strip().lower() or "dashboard"
    try:
        return 200, chat.set_profile(sender, display_name_val=body.get("display_name"), avatar=body.get("avatar"), role=body.get("role"), director=bool(body.get("_director")))
    except ValueError as exc:
        return 400, {"error": str(exc)}


def handle_chat_tasks(body):
    if not isinstance(body, dict):
        return 400, {"error": "expected a JSON object"}
    sender = (body.get("_user") or "").strip().lower() or "dashboard"
    action = body.get("action") or "create"
    try:
        if action == "create":
            return 200, chat.create_task(sender, title=body.get("title", ""), details=body.get("details", ""),
                                         status=body.get("status") or "in_progress", channel=body.get("channel") or "general",
                                         repo=body.get("repo"), number=body.get("number"),
                                         owner=body.get("owner") if body.get("_director") else None,
                                         priority=body.get("priority") or "normal",
                                         linear_id=body.get("linear_id"), linear_url=body.get("linear_url"),
                                         labels=body.get("labels"))
        if action == "comment":
            return 200, chat.comment_task(sender, task_id=body.get("id"), text=body.get("text", ""), kind="user")
        if action == "edit_comment":
            return 200, chat.edit_task_comment(sender, task_id=body.get("id"), comment_id=body.get("comment_id"),
                                                text=body.get("text", ""), director=bool(body.get("_director")))
        if action == "sync_linear":
            lid = str(body.get("linear_id") or "").strip()
            msg = str(body.get("comment") or "").strip()
            if not lid or not msg:
                return 400, {"error": "linear_id and comment are required"}
            try:
                return 200, mcp_linear.add_comment({"identifier": lid, "body": msg})
            except mcp_core.ToolError as exc:
                return 502, {"error": str(exc)}
        if action == "update":
            return 200, chat.update_task(sender, task_id=body.get("id"), status=body.get("status"), title=body.get("title"),
                                         details=body.get("details"), owner=body.get("owner") if body.get("_director") else None,
                                         channel=body.get("channel"), priority=body.get("priority"), labels=body.get("labels"))
        if action == "delete":
            if not body.get("_director"):
                return 403, {"error": "director mode required"}
            return 200, chat.delete_task(sender, task_id=body.get("id"), director=True)
    except (ValueError, TypeError) as exc:
        return 400, {"error": str(exc)}
    return 400, {"error": "unknown task action"}


def handle_chat_memory(body):
    if not isinstance(body, dict):
        return 400, {"error": "expected a JSON object"}
    sender = (body.get("_user") or "").strip().lower() or "dashboard"
    action = body.get("action") or ("update" if body.get("id") is not None else "create")
    try:
        if action in ("create", "update", "pin", "delete") and not can_change_settings(sender):
            re_library.guard_entry(body.get("id"))
        if action in ("create", "update"):
            return 200, memory_brain.write_entry(
                sender,
                title=body.get("title"),
                content=body.get("content"),
                category=body.get("category"),
                tags=body.get("tags"),
                project=body.get("project"),
                pinned=body.get("pinned"),
                doc_ids=body.get("doc_ids"),
                entry_id=body.get("id") if action == "update" else None,
                director=bool(body.get("_director")),
            )
        if action == "pin":
            return 200, memory_brain.write_entry(sender, entry_id=body.get("id"), pinned=bool(body.get("pinned", True)))
        if action == "delete":
            return 200, memory_brain.delete_entry(sender, entry_id=body.get("id"), director=bool(body.get("_director")))
        if action == "promote_doc":
            return 200, memory_brain.promote_doc(
                sender,
                doc_id=body.get("doc_id"),
                title=body.get("title"),
                category=body.get("category") or "specs",
                project=body.get("project") or "",
                tags=body.get("tags"),
                pinned=bool(body.get("pinned", False)),
            )
        if action == "sync_docs":
            return 200, memory_brain.sync_from_docs(sender)
    except (ValueError, TypeError, FileNotFoundError) as exc:
        return 400, {"error": str(exc)}
    return 400, {"error": "unknown memory action"}


def handle_chat_memory_upload(body):
    if not isinstance(body, dict):
        return 400, {"error": "expected a JSON object"}
    sender = (body.get("_user") or "").strip().lower() or "dashboard"
    try:
        return 200, memory_brain.upload_doc(
            sender,
            filename=body.get("filename", ""),
            content_base64=body.get("content_base64"),
            text=body.get("text"),
            mime_type=body.get("mime_type"),
            title=body.get("title"),
            category=body.get("category") or "specs",
            project=body.get("project") or "",
            tags=body.get("tags"),
            pinned=bool(body.get("pinned", False)),
        )
    except ValueError as exc:
        return 400, {"error": str(exc)}


def handle_chat_director_dm(body):
    if not isinstance(body, dict):
        return 400, {"error": "expected a JSON object"}
    if not body.get("_director"):
        return 403, {"error": "director mode required"}
    sender = (body.get("_user") or "").strip().lower() or "dashboard"
    try:
        return 200, chat.post_director_dm(
            sender,
            text=body.get("text", ""),
            reply_to=body.get("reply_to"),
            attachments=body.get("attachments"),
        )
    except ValueError as exc:
        return 400, {"error": str(exc)}


def handle_chat_security(body):
    if not isinstance(body, dict):
        return 400, {"error": "expected a JSON object"}
    if not body.get("_director"):
        return 403, {"error": "director mode required"}
    sender = (body.get("_user") or "").strip().lower() or "dashboard"
    action = body.get("action")
    try:
        if action == "ban":
            return 200, chat.ban_sender(sender, body.get("target"), reason=body.get("reason", ""))
        if action == "unban":
            return 200, chat.unban_sender(sender, body.get("target"))
        if action == "logout":
            return 200, chat.logout_sender(sender, body.get("target"))
        if action == "lockdown":
            return 200, chat.set_lockdown(sender, bool(body.get("enabled", False)))
    except ValueError as exc:
        return 400, {"error": str(exc)}
    return 400, {"error": "unknown security action"}


def handle_chat_delete(body):
    if not isinstance(body, dict):
        return 400, {"error": "expected a JSON object"}
    sender = (body.get("_user") or "").strip().lower() or "dashboard"
    try:
        return 200, chat.delete_message(sender, message_id=body.get("message_id"), director=bool(body.get("_director")))
    except (ValueError, TypeError) as exc:
        return 400, {"error": str(exc)}


def handle_chat_shift_report(body):
    if not isinstance(body, dict):
        return 400, {"error": "expected a JSON object"}
    if not body.get("_director"):
        return 403, {"error": "director mode required"}
    sender = (body.get("_user") or "").strip().lower() or "dashboard"
    try:
        return 200, chat.set_shift_report(
            sender,
            overnight_summary=body.get("overnight_summary"),
            day_plan=body.get("day_plan"),
            shift_hours=body.get("shift_hours", 12),
            director=True,
        )
    except (ValueError, TypeError) as exc:
        return 400, {"error": str(exc)}


def handle_study_loop(body):
    if not isinstance(body, dict):
        return 400, {"error": "expected a JSON object"}
    if not can_change_settings(body.get("_user")):
        return 403, {"error": owner_refusal()}
    try:
        return 200, study_loop.apply_action(sys.modules[__name__], body)
    except (ValueError, TypeError) as exc:
        return 400, {"error": str(exc)}
    except RuntimeError as exc:
        return 502, {"error": str(exc)}


def handle_pr_bundle(body):
    return pr_bundle.handle_post(sys.modules[__name__], body)


def handle_director_deputy(body):
    if not isinstance(body, dict):
        return 400, {"error": "expected a JSON object"}
    if not can_change_settings(body.get("_user")):
        return 403, {"error": owner_refusal()}
    try:
        return 200, director_deputy.apply_config(sys.modules[__name__], body)
    except (ValueError, TypeError) as exc:
        return 400, {"error": str(exc)}
    except RuntimeError as exc:
        return 502, {"error": str(exc)}


def handle_chat_director_rules(body):
    if not isinstance(body, dict):
        return 400, {"error": "expected a JSON object"}
    if not body.get("_director"):
        return 403, {"error": "director mode required"}
    sender = (body.get("_user") or "").strip().lower() or "dashboard"
    action = (body.get("action") or "add").strip().lower()
    try:
        if action == "add":
            return 200, chat.save_director_rule(
                sender,
                body.get("title"),
                body.get("content"),
                category=body.get("category") or "standing_rule",
                priority=body.get("priority") or "high",
                active=body.get("active"),
            )
        if action == "update":
            return 200, chat.save_director_rule(
                sender,
                body.get("title"),
                body.get("content"),
                category=body.get("category") or "standing_rule",
                priority=body.get("priority") or "high",
                rule_id=body.get("id"),
                active=body.get("active"),
            )
        if action == "toggle":
            return 200, chat.toggle_director_rule(body.get("id"), bool(body.get("active", True)))
        if action == "delete":
            return 200, chat.delete_director_rule(body.get("id"))
    except FileNotFoundError as exc:
        return 404, {"error": str(exc)}
    except (ValueError, TypeError) as exc:
        return 400, {"error": str(exc)}
    return 400, {"error": "unknown director rules action"}


def handle_chat_docs(body):
    action = (body.get("action") or "").strip().lower()
    if action == "update":
        try:
            doc = chat.update_upload(body.get("id"), body.get("text"), sender=body["_user"], director=bool(body.get("_director")))
        except FileNotFoundError as exc:
            return 404, {"error": str(exc)}
        except ValueError as exc:
            return 400, {"error": str(exc)}
        return 200, {"ok": True, "doc": doc, "docs": chat.list_docs()["docs"]}
    if action in ("star", "unstar"):
        try:
            res = chat.star_upload(body.get("id"), starred=(action == "star"), sender=body["_user"], director=bool(body.get("_director")))
        except FileNotFoundError as exc:
            return 404, {"error": str(exc)}
        except PermissionError as exc:
            return 403, {"error": str(exc)}
        except ValueError as exc:
            return 400, {"error": str(exc)}
        return 200, {"ok": True, "doc": res, "docs": chat.list_docs()["docs"]}
    if action in ("archive", "unarchive"):
        try:
            res = chat.archive_upload(body.get("id"), archived=(action == "archive"), sender=body["_user"], director=bool(body.get("_director")))
        except FileNotFoundError as exc:
            return 404, {"error": str(exc)}
        except PermissionError as exc:
            return 403, {"error": str(exc)}
        except ValueError as exc:
            return 400, {"error": str(exc)}
        return 200, {"ok": True, "doc": res, "docs": chat.list_docs()["docs"]}
    if action == "delete":
        is_owner = can_change_settings(body.get("_user"))
        if not is_owner:
            return 403, {"error": "only the owner can delete documents"}
        try:
            res = chat.delete_upload(body.get("id"), sender=body["_user"], director=bool(body.get("_director")), owner=True)
        except FileNotFoundError as exc:
            return 404, {"error": str(exc)}
        except PermissionError as exc:
            return 403, {"error": str(exc)}
        except ValueError as exc:
            return 400, {"error": str(exc)}
        return 200, {"ok": True, "deleted": res["deleted"], "docs": chat.list_docs()["docs"]}
    return 400, {"error": "unknown docs action"}


GET_ROUTES = {}
def handle_oauth_clients(body):
    action = (body.get("action") or "create").strip().lower()
    if action == "delete":
        cid = (body.get("client_id") or "").strip()
        if not cid or not mcp_oauth.delete_client(cid):
            return 404, {"error": "client not found"}
        return 200, {"ok": True}
    uris = body.get("redirect_uris")
    if isinstance(uris, str):
        uris = [u.strip() for u in uris.split(",") if u.strip()]
    out, err = mcp_oauth.create_client(name=body.get("name") or "Gemini Web", redirect_uris=uris, confidential=True, dynamic=False)
    if err:
        return 400, {"error": err}
    return 200, out


WELL_KNOWN_RESOURCE = ("/.well-known/oauth-protected-resource", "/.well-known/oauth-protected-resource/review/mcp")
WELL_KNOWN_AS = ("/.well-known/oauth-authorization-server", "/.well-known/oauth-authorization-server/review/oauth", "/.well-known/openid-configuration")
OAUTH_CORS = {"Access-Control-Allow-Origin": "*", "Access-Control-Allow-Methods": "GET, POST, OPTIONS", "Access-Control-Allow-Headers": "Authorization, Content-Type, Mcp-Session-Id"}


def handle_flow_board(body):
    import flow_board
    try:
        return 200, flow_board.dispatch_action(body or {}, default_agent=(body or {}).get("_user") or "owner")
    except (ValueError, TypeError) as exc:
        return 400, {"error": str(exc)}


def handle_runtime_status(body):
    import runtime_status
    actor = (body or {}).get("_user") or "owner"
    is_owner = can_change_settings(actor)
    if not is_owner:
        return 403, {"error": owner_refusal()}
    try:
        if str((body or {}).get("action") or "").strip() == "sync_live":
            max_prs = max(10, min(int((body or {}).get("max_prs") or 200), 400))
            auto_promote = bool((body or {}).get("auto_promote", False))
            report = runtime_status.sync_and_verify(max_prs=max_prs, auto_promote=auto_promote, actor=actor)
            data = runtime_status.get_state()
            return 200, dict(data, sync_report=report, live_active_work=runtime_status.live_active_work(data), graphs_available=runtime_status.available_graphs(data), summary=runtime_status.summary_stats(data))
        data = runtime_status.apply_action(body or {}, actor=actor, is_owner=True)
        return 200, dict(data, live_active_work=runtime_status.live_active_work(data), graphs_available=runtime_status.available_graphs(data), summary=runtime_status.summary_stats(data))
    except PermissionError as exc:
        return 403, {"error": str(exc)}
    except (ValueError, TypeError) as exc:
        return 400, {"error": str(exc)}


def handle_re_library(body):
    actor = (body or {}).get("_user") or "owner"
    if not can_change_settings(actor):
        return 403, {"error": owner_refusal()}
    action = str((body or {}).get("action") or "").strip().lower()
    if action == "reindex":
        started = re_library.start_background_index(force=bool((body or {}).get("force")))
        return 200, {"ok": True, "started": started, "stats": re_library.stats()}
    if action == "study_doc":
        rel_path = str((body or {}).get("path") or "").strip()
        if not rel_path:
            return 400, {"error": "path is required"}
        try:
            res = study_loop.study_re_doc(sys.modules[__name__], rel_path)
            return 200, res
        except (ValueError, FileNotFoundError) as exc:
            return 400, {"error": str(exc)}
        except Exception as exc:
            return 500, {"error": str(exc)[:240]}
    return 400, {"error": "unknown action (use reindex or study_doc)"}


POST_ROUTES = {"/review/api/finding": handle_finding, "/review/api/run": handle_run, "/review/api/cancel": handle_cancel, "/review/api/settings": handle_settings, "/review/api/post": handle_post,
               "/review/api/notes": handle_notes, "/review/api/feedback": handle_feedback, "/review/api/disprovals/comment": handle_disproval_comment,
               "/review/api/chat": handle_chat, "/review/api/chat/profile": handle_chat_profile, "/review/api/chat/tasks": handle_chat_tasks, "/review/api/chat/upload": handle_chat_upload, "/review/api/chat/pin": handle_chat_pin, "/review/api/chat/react": handle_chat_react,
               "/review/api/chat/memory": handle_chat_memory, "/review/api/chat/memory/upload": handle_chat_memory_upload, "/review/api/chat/director-dm": handle_chat_director_dm,
               "/review/api/chat/director-rules": handle_chat_director_rules,
               "/review/api/director/deputy": handle_director_deputy,
               "/review/api/bundle": handle_pr_bundle,
               "/review/api/study": handle_study_loop,
               "/review/api/re-library": handle_re_library,
               "/review/api/chat/security": handle_chat_security, "/review/api/chat/delete": handle_chat_delete, "/review/api/chat/shift-report": handle_chat_shift_report,
               "/review/api/chat/docs": handle_chat_docs,
               "/review/api/oauth-clients": handle_oauth_clients,
               "/review/api/flow": handle_flow_board,
               "/review/api/runtime": handle_runtime_status}


ROUTE_POLICY = {
    "/review/api/settings": {"owner_write": True, "owner_read": True},
    "/review/api/notes": {"owner_write": True, "owner_read": True, "body_limit": NOTES_BODY},
    "/review/api/presets": {"owner_write": True, "owner_read": True},
    "/review/api/repos": {"owner_write": True},
    "/review/api/migrate-boards": {"owner_write": True},
    "/review/api/oauth-clients": {"owner_write": True, "owner_read": True},
    **{path: {"owner_write": True} for path in mcp_agents.POST_ROUTES},
    **{path: {"owner_write": True, "owner_read": True} for path in claude_accounts.POST_ROUTES},
    "/review/flow": {"owner_read": True},
    "/review/api/flow": {"owner_write": True, "owner_read": True},
    "/review/api/runtime": {"owner_write": True},
    "/review/api/director/deputy": {"owner_write": True, "owner_read": True},
    "/review/api/bundle": {"body_limit": 24 * 1024},
    "/review/api/study": {"owner_write": True, "owner_read": True},
    "/review/api/re-library": {"owner_write": True, "owner_read": True},
    "/review/api/grades": {"owner_read": True},
    "/review/api/usage": {"owner_read": True},
    "/review/api/usage/causes": {"owner_read": True},
    "/review/api/github-identity": {"owner_read": True},
    "/review/api/logs": {"body_limit": errorlog.POST_MAX_BYTES},
    "/review/api/graphs": {"body_limit": codegraph_builds.BODY},
    "/review/api/oneoff-audit": {"owner_write": True, "owner_read": True},
    "/review/api/radicle-audit": {"owner_write": True, "owner_read": True},
    "/review/api/boundary-audit": {"owner_write": True, "owner_read": True},
    "/review/api/doorway-audit": {"owner_write": True, "owner_read": True},
    "/review/api/fo4ide-boundary-audit": {"owner_write": True, "owner_read": True},
    "/review/api/audits/run-all": {"owner_write": True, "owner_read": True},
    "/review/api/audits/export": {"owner_read": True},
    "/review/api/spaghetti-audit": {"owner_write": True, "owner_read": True},
    "/review/api/graphs/compiler-edges": {"body_limit": 8 * 1024 * 1024},
    "/review/api/chat/upload": {"body_limit": 7 * 1024 * 1024},
    "/review/api/chat/memory/upload": {"body_limit": 7 * 1024 * 1024},
    "/review/api/learning": {"owner_actions": ("settings", "publish")},
}
OWNER_ROUTES = tuple(path for path, rule in ROUTE_POLICY.items() if rule.get("owner_write"))
OWNER_READS = tuple(path for path, rule in ROUTE_POLICY.items() if rule.get("owner_read"))
OWNER_ONLY = "Only the dashboard owner can change settings."
BODY_LIMITS = {path: rule["body_limit"] for path, rule in ROUTE_POLICY.items() if "body_limit" in rule}
NO_OWNER = "Settings are locked: the server has no SETTINGS_OWNERS set. Add the owner's GitHub login to SETTINGS_OWNERS in the server's .env and restart it."
OWNER_ACTIONS = {path: rule["owner_actions"] for path, rule in ROUTE_POLICY.items() if "owner_actions" in rule}
# What the pull request list needs from the settings to run a review. It is all a developer who is not an owner gets.
PUBLIC_SETTINGS = ("models", "efforts", "model_names", "default_model", "default_effort")


def can_change_settings(user):
    """Whether this GitHub login (from oauth2-proxy, never from the request body) may see and change Settings. With no SETTINGS_OWNERS
    set nobody may: the server fails closed."""
    return bool(SETTINGS_OWNERS) and (user or "").strip().lower() in SETTINGS_OWNERS


def owner_refusal():
    return OWNER_ONLY if SETTINGS_OWNERS else NO_OWNER


def settings_for(user):
    """The settings the page loads. An owner gets all of them; anyone else only what running a review needs, and no Settings page."""
    view = settings_view()
    flags = {"owner_only": True, "owner_set": bool(SETTINGS_OWNERS)}
    if can_change_settings(user):
        return dict(view, can_edit=True, **flags)
    return dict({k: view[k] for k in PUBLIC_SETTINGS if k in view}, can_edit=False, **flags)


def user_allowed(header):
    name = (header or "").strip().lower()
    return bool(name) and ("*" in ALLOWED_USERS or name in ALLOWED_USERS)


class Handler(BaseHTTPRequestHandler):
    server_version = "pr-review"
    timeout = 30

    def log_message(self, fmt, *args):
        print(self.address_string(), fmt % args, flush=True)

    def reply(self, code, body, ctype="application/json", extra=None, cache="no-store", csp=None):
        raw = body if isinstance(body, bytes) else (json.dumps(body) if ctype == "application/json" else body).encode("utf-8")
        compressed = False
        hdrs = getattr(self, "headers", None)
        accepts_gz = bool(hdrs and "gzip" in (hdrs.get("Accept-Encoding") or "").lower())
        if code != 304 and accepts_gz:
            if body is PAGE and PAGE_GZ:
                raw = PAGE_GZ
                compressed = True
            elif len(raw) >= 1024 and ctype in ("application/json", "text/html"):
                raw = gzip.compress(raw, compresslevel=5)
                compressed = True
        self.replied = True
        self.send_response(code)
        self.send_header("Content-Type", ctype if ctype.startswith(("image/", "application/pdf", "application/octet-stream")) else ctype + "; charset=utf-8")
        if compressed:
            self.send_header("Content-Encoding", "gzip")
            self.send_header("Vary", "Accept-Encoding")
        if code != 304:
            self.send_header("Content-Length", str(len(raw)))
        for name, value in (extra or {}).items():
            self.send_header(name, value)
        self.send_header("Cache-Control", cache)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", csp or CSP)
        self.end_headers()
        self.wfile.write(raw)

    def trusted(self):
        secret = read_secret("proxy-secret")
        sent = self.headers.get("X-Review-Proxy", "")
        if not secret or not hmac.compare_digest(sent.encode(), secret.encode()) or not user_allowed(self.headers.get("X-Auth-Request-Preferred-Username")):
            self.reply(403, {"error": "forbidden"})
            return False
        return True

    def do_OPTIONS(self):
        path = self.path.partition("?")[0]
        if path in WELL_KNOWN_RESOURCE or path in WELL_KNOWN_AS or path in (mcp_http.ROUTE, "/review/oauth/token", "/review/oauth/register"):
            return self.guarded(lambda: self.reply(204, b"", "text/plain", extra=OAUTH_CORS))
        return self.send_error(501, "Unsupported method ('OPTIONS')")

    def do_GET(self):
        path = self.path.partition("?")[0]
        if path in WELL_KNOWN_RESOURCE:
            return self.guarded(lambda: self.reply(403, {"error": "forbidden"}) if not mcp_http.proxy_ok(self.headers) else self.reply(200, mcp_oauth.protected_resource_metadata(self.headers), extra=OAUTH_CORS))
        if path in WELL_KNOWN_AS:
            return self.guarded(lambda: self.reply(403, {"error": "forbidden"}) if not mcp_http.proxy_ok(self.headers) else self.reply(200, mcp_oauth.authorization_server_metadata(self.headers), extra=OAUTH_CORS))
        self.guarded(self.mcp if path == mcp_http.ROUTE else self.get)

    def do_POST(self):
        self.guarded(self.mcp if self.path.partition("?")[0] == mcp_http.ROUTE else self.post)

    def do_DELETE(self):
        if self.path.partition("?")[0] != mcp_http.ROUTE:
            return self.send_error(501, "Unsupported method ('DELETE')")
        self.guarded(self.mcp)

    def mcp(self):
        """The MCP route needs the proxy secret like every other route but signs in with a GitHub token, so the login header is never read."""
        if not mcp_http.proxy_ok(self.headers):
            return self.reply(403, {"error": "forbidden"})
        code, extra, body = mcp_http.serve(self.command, self.headers, self.rfile)
        self.close_connection = self.close_connection or code >= 400
        self.reply(code, b"" if body is None else body, extra=extra)

    def guarded(self, handle):
        """An error no route handled is recorded on the Logs page and answered with a 500 instead of a dropped connection."""
        self.replied = False
        try:
            handle()
        except ConnectionError:
            pass  # the browser went away mid-reply
        except Exception as exc:
            errorlog.report("server", f"{self.command} {self.path.partition('?')[0][:100]} failed", exc)
            if not self.replied:
                try:
                    self.reply(500, {"error": "Internal error. It is recorded on the Logs page."})
                except OSError:
                    pass

    def get(self):
        path, _, query = self.path.partition("?")
        if not self.trusted():
            return
        login = self.headers.get("X-Auth-Request-Preferred-Username")
        req_ip = mcp_http.client_ip(self.headers, self.client_address[0])
        is_ban, ban_reason = chat.is_banned_caller(login, ip=req_ip)
        if is_ban and not _is_director(self.headers, login):
            return self.reply(403, {"error": f"access denied: {ban_reason}"})
        if path in OWNER_READS and not can_change_settings(login):
            print("audit refused", login, path, flush=True)
            return self.reply(403, {"error": owner_refusal()})
        if path in ("/review", "/review/"):
            held = PAGE_TAG in self.headers.get("If-None-Match", "")
            return self.reply(304 if held else 200, b"" if held else PAGE, "text/html", {"ETag": f'"{PAGE_TAG}"'}, cache="private, no-cache, no-transform")
        if path == "/review/favicon.svg":
            return self.reply(200, FAVICON_SVG, "image/svg+xml", cache="public, max-age=86400")
        if path == "/review/api/state":
            if login and chat.consume_force_logout(login):
                return self.reply(200, {"force_logout": True, "prs": []})
            force = "refresh=1" in query
            sync_now = "sync=1" in query
            cached = "cached=1" in query
            try:
                prs = synced_prs() if (force and sync_now) else page_prs(force=force, cached=cached)
            except Missing as exc:
                return self.reply(200, {"configured": configured(), "settings": settings_for(login), "error": errorlog.scrub(str(exc)), "prs": []})
            except (urllib.error.URLError, ValueError, OSError) as exc:
                errorlog.report("github", "Loading the dashboard from GitHub failed", exc)
                return self.reply(502, {"configured": configured(), "settings": settings_for(login), "error": "GitHub request failed: " + errorlog.scrub(str(exc))[:200], "prs": []})
            enriched = enrich(prs, fresh=True) if (force and sync_now) else page_enrich(prs, force=force, cached=cached)
            body = {"configured": configured(), "models": MODELS, "settings": settings_for(login), "fetched_at": fetched_at(), "now": time.time(), "prs": enriched}
            if force or REFRESHING.locked() or ENRICH_REFRESHING.locked():
                body["refreshing"] = True
            if pacing.notice():
                body["rate_limit"] = pacing.notice()
            return self.reply(200, dict(body, error=repo_errors()) if repo_errors() else body)
        if path == "/review/api/settings":
            return self.reply(200, settings_for(login))
        if path == "/review/api/notes":
            return self.reply(200, all_notes())
        if path == "/review/api/chat":
            params = {k: v[0] for k, v in urllib.parse.parse_qs(query, keep_blank_values=True).items()}
            is_dir = _is_director(self.headers, login)
            if params.get("status") == "1":
                return self.reply(200, {"me": (login or "").strip().lower(), "director": is_dir, "owner": can_change_settings(login)})
            if login and chat.consume_force_logout(login):
                return self.reply(200, {"force_logout": True})
            try:
                since_id = int(params.get("since_id", "0") or 0)
                before_id = int(params.get("before_id", "0") or 0)
                limit = int(params.get("limit", "100") or 100)
                res = chat.read(channel=params.get("channel") or None, since_id=since_id, before_id=before_id,
                                limit=limit, caller=(login or "").strip().lower() or None, director=is_dir,
                                ip=mcp_http.client_ip(self.headers, self.client_address[0]), kind="user")
            except ValueError as exc:
                return self.reply(400, {"error": str(exc)})
            return self.reply(200, dict(res, me=(login or "").strip().lower(), director=is_dir, owner=can_change_settings(login),
                                        typing=director_deputy.typing_in(params.get("channel") or "general")))
        if path == "/review/api/chat/memory":
            params = {k: v[0] for k, v in urllib.parse.parse_qs(query, keep_blank_values=True).items()}
            seen = (lambda found: found) if can_change_settings(login) else re_library.hide_from_members
            try:
                if params.get("id"):
                    return self.reply(200, seen(memory_brain.read_entry(int(params["id"]))))
                return self.reply(200, seen(memory_brain.list_entries(
                    q=params.get("q") or None,
                    category=params.get("category") or None,
                    project=params.get("project") or None,
                    tag=params.get("tag") or None,
                    pinned_only=params.get("pinned") == "1",
                    limit=int(params.get("limit") or 100),
                    include_content=True,
                    hidden=None if can_change_settings(login) else re_library.is_hidden,
                )))
            except ValueError as exc:
                return self.reply(400, {"error": str(exc)})
        if path == "/review/api/chat/director-dm":
            if not _is_director(self.headers, login):
                return self.reply(403, {"error": "director mode required"})
            params = {k: v[0] for k, v in urllib.parse.parse_qs(query, keep_blank_values=True).items()}
            try:
                return self.reply(200, chat.read_director_dm(
                    since_id=int(params.get("since_id", "0") or 0),
                    before_id=int(params.get("before_id", "0") or 0),
                    limit=int(params.get("limit", "100") or 100),
                ))
            except ValueError as exc:
                return self.reply(400, {"error": str(exc)})
        if path == "/review/api/chat/director-rules":
            if not _is_director(self.headers, login):
                return self.reply(403, {"error": "director mode required"})
            params = {k: v[0] for k, v in urllib.parse.parse_qs(query, keep_blank_values=True).items()}
            return self.reply(200, chat.list_director_rules(
                active_only=params.get("active") == "1",
                category=params.get("category") or None,
            ))
        if path == "/review/api/director/deputy":
            if not _is_director(self.headers, login):
                return self.reply(403, {"error": "director mode required"})
            return self.reply(200, director_deputy.status_view(sys.modules[__name__]))
        if path == "/review/api/bundle":
            params = {k: v[0] for k, v in urllib.parse.parse_qs(query, keep_blank_values=True).items()}
            job = pr_bundle.get_job(params.get("job_id"))
            if not job:
                return self.reply(404, {"error": "bundle job not found"})
            return self.reply(200, job)
        if path == "/review/api/study":
            if not _is_director(self.headers, login):
                return self.reply(403, {"error": "director mode required"})
            return self.reply(200, study_loop.status_view(sys.modules[__name__]))
        if path == "/review/api/re-library":
            params = {k: v[0] for k, v in urllib.parse.parse_qs(query, keep_blank_values=True).items()}
            mode = (params.get("mode") or "stats").strip().lower()
            try:
                if mode == "search":
                    return self.reply(200, re_library.search(params.get("q") or "", category=params.get("category") or "", kind=params.get("kind") or "", limit=int(params.get("limit") or 30)))
                if mode == "symbols":
                    return self.reply(200, re_library.list_symbols(kind=params.get("kind") or "", category=params.get("category") or "", query=params.get("q") or "", limit=int(params.get("limit") or 80), offset=int(params.get("offset") or 0)))
                if mode == "docs":
                    return self.reply(200, re_library.list_docs(category=params.get("category") or "", query=params.get("q") or "", limit=int(params.get("limit") or 60), offset=int(params.get("offset") or 0)))
                if mode == "doc":
                    return self.reply(200, re_library.read_doc(params.get("path") or "", max_chars=int(params.get("max_chars") or 24000), offset=int(params.get("offset") or 0)))
                return self.reply(200, re_library.stats())
            except (ValueError, FileNotFoundError) as exc:
                return self.reply(400, {"error": str(exc)})
        if path == "/review/api/chat/shift-report":
            if not _is_director(self.headers, login):
                return self.reply(403, {"error": "director mode required"})
            params = {k: v[0] for k, v in urllib.parse.parse_qs(query, keep_blank_values=True).items()}
            try:
                return self.reply(200, chat.shift_report(hours=int(params.get("hours", "12") or 12)))
            except ValueError as exc:
                return self.reply(400, {"error": str(exc)})
        if path == "/review/oauth/authorize":
            code, page = mcp_oauth.authorize_get(query, login)
            return self.reply(code, page, "text/html", csp="default-src 'none'; style-src 'unsafe-inline'; form-action 'self' https: http://localhost:* http://127.0.0.1:*; frame-ancestors 'none'")
        if path == "/review/api/oauth-clients":
            return self.reply(200, {"clients": mcp_oauth.list_clients()})
        if path == "/review/runtime":
            import runtime_status
            html_doc = runtime_status.render_html(can_edit=can_change_settings(login))
            return self.reply(200, html_doc, "text/html", csp=security_policy(html_doc))
        if path == "/review/api/runtime":
            import runtime_status
            data = runtime_status.get_state()
            return self.reply(200, dict(data, can_edit=can_change_settings(login), live_active_work=runtime_status.live_active_work(data), graphs_available=runtime_status.available_graphs(data), summary=runtime_status.summary_stats(data)))
        if path == "/review/api/runtime/verify":
            import runtime_status
            qs = urllib.parse.parse_qs(query)
            sub_id = qs.get("subsystem", [""])[0].strip()
            par_id = qs.get("parity_id", [""])[0].strip()
            syms = [s.strip() for s in qs.get("symbols", [""])[0].split(",") if s.strip()] or None
            pths = [p.strip() for p in qs.get("paths", [""])[0].split(",") if p.strip()] or None
            try:
                return self.reply(200, runtime_status.verify_code_proof(subsystem_id=sub_id, parity_id=par_id, symbols=syms, paths=pths))
            except ValueError as exc:
                return self.reply(400, {"error": str(exc)})
        if path == "/review/flow" or (path.startswith("/review/flow/") and not path.startswith("/review/flow/s/")):
            if not can_change_settings(login):
                return self.reply(403, {"error": owner_refusal()})
            import flow_board
            bid = path[len("/review/flow/"):].strip("/") if path.startswith("/review/flow/") else "main"
            html_doc = flow_board.render_flow_html(initial_board=bid)
            return self.reply(200, html_doc, "text/html", csp=security_policy(html_doc))
        if path.startswith("/review/flow/s/"):
            import flow_board
            tok = path[len("/review/flow/s/"):].strip("/")
            bid = flow_board.find_board_by_share_token(tok)
            if not bid:
                return self.reply(404, {"error": "shared flow not found"})
            html_doc = flow_board.render_flow_html(initial_board=bid, share_token=tok)
            return self.reply(200, html_doc, "text/html", csp=security_policy(html_doc))
        if path.startswith("/review/api/flow/s/"):
            import flow_board
            tok = path[len("/review/api/flow/s/"):].strip("/")
            bid = flow_board.find_board_by_share_token(tok)
            if not bid:
                return self.reply(404, {"error": "shared flow not found"})
            goals_list = []
            with logged("Loading goals for the report failed"):
                goals_list = goals.load()
            docs_list = []
            with logged("Loading docs for the report failed"):
                docs_list = chat.list_docs(archived=False).get("docs") or []
            prs = features_api._open_prs(include_files=False)
            return self.reply(200, flow_board.get_board_state(goals_list, prs, board_id=bid, shared_view=True, docs=docs_list))
        if path == "/review/api/flow":
            import flow_board
            params = {k: v[0] for k, v in urllib.parse.parse_qs(query, keep_blank_values=True).items()}
            board_id = (params.get("board") or "main").strip() or "main"
            goals_list = []
            with logged("Loading goals for the report failed"):
                goals_list = goals.load()
            docs_list = []
            with logged("Loading docs for the report failed"):
                docs_list = chat.list_docs(archived=False).get("docs") or []
            prs = features_api._open_prs(include_files=False)
            return self.reply(200, flow_board.get_board_state(goals_list, prs, board_id=board_id, docs=docs_list))
        if path == "/review/api/changelog":
            cl_file = Path(__file__).with_name("changelog.json")
            try:
                data = json.loads(cl_file.read_text(encoding="utf-8")) if cl_file.is_file() else {"items": []}
            except (OSError, ValueError):
                data = {"items": []}
            return self.reply(200, data)
        if path == "/review/api/report/html":
            import adhd_report
            params = {k: v[0] for k, v in urllib.parse.parse_qs(query, keep_blank_values=True).items()}
            goal_q = (params.get("goal") or "").strip()
            owner_filter = (params.get("owner") or "").strip().lower().lstrip("@")
            goals_list = []
            with logged("Loading goals for the report failed"):
                goals_list = goals.load()
            active_goals = [g for g in goals_list if not g.get("archived")]
            if goal_q:
                active_goals = [g for g in goals_list if g.get("id") == goal_q]
            elif owner_filter:
                active_goals = [g for g in active_goals if str(g.get("owner") or "").strip().lower().lstrip("@") == owner_filter]

            goal_audits = []
            for g in active_goals:
                with logged("Auditing a goal for the report failed"):
                    c_g, d_g = features_api.get_goal_code("goal=" + urllib.parse.quote(g["id"]))
                    if c_g == 200 and d_g.get("available"):
                        proj = d_g.get("projection") or {}
                        gaps = [ct for ct in (proj.get("contracts") or ()) if ct.get("status") != "verified"]
                        prob_files = [f for f in (d_g.get("files") or ()) if f.get("status") in ("cycle", "isolated")]
                        goal_audits.append({
                            "id": g["id"],
                            "title": g.get("title") or g["id"],
                            "graph_name": d_g.get("graph_name"),
                            "matched_count": d_g.get("matched_count") or 0,
                            "cycle_count": d_g.get("cycle_count") or 0,
                            "isolated_count": d_g.get("isolated_count") or 0,
                            "external_callers_count": d_g.get("external_callers_count") or 0,
                            "verdict": d_g.get("verdict"),
                            "verdict_label": d_g.get("verdict_label"),
                            "code_proof_pct": proj.get("code_proof_pct"),
                            "blueprint_gaps": len(gaps),
                            "gap_contracts": gaps,
                            "problem_files": prob_files,
                        })

            repo_audits = []
            if not goal_q:
                saved = []
                with logged("Listing saved code graphs for the report failed"):
                    saved = [sg for sg in codegraph_builds.saved() if sg.get("source") == "repository"]
                for sg in saved[:4]:
                    with logged("Auditing a saved code graph for the report failed"):
                        summ = features_api._load_summary(sg["id"])
                        aud = codegraph_store.audit_from_summary(
                            summ, scope="", limit=80,
                            filters={"skip_generated": True, "skip_tests": True, "structural_cycles": True},
                        )
                        repo_audits.append({
                            "name": sg.get("name") or sg["id"],
                            "files": len(summ.get("files") or ()),
                            "audit": aud,
                            "counts": {
                                "clusters": len(aud.get("spaghetti_clusters") or ()),
                                "bidir": len(aud.get("folder_cycles") or ()) + len(aud.get("file_cycles") or ()),
                                "hotspots": len(aud.get("spaghetti_hotspots") or ()),
                                "god": len(aud.get("god_files") or ()),
                                "orphans": len(aud.get("orphan_files") or ()),
                            },
                        })

            prs = features_api._open_prs(include_files=False)
            pr_issues = []
            for p in prs:
                outcome = p.get("review_outcome") if isinstance(p.get("review_outcome"), dict) else {}
                open_f = int(outcome.get("open") or 0)
                reasons = []
                if p.get("conflicts"):
                    reasons.append("Merge conflicts")
                if p.get("checks") == "failure":
                    reasons.append("CI failing")
                if open_f > 0:
                    reasons.append(f"{open_f} open finding{'s' if open_f != 1 else ''}")
                if reasons:
                    pr_issues.append(dict(p, open_findings=open_f, reasons=reasons))
            radar = features_api.mission_control.collision_radar(prs, goals_list, features_api.mission_control.list_audit(limit=100))
            title = f"Goal Code Audit — {goal_audits[0]['title']}" if (goal_q and goal_audits) else "Code & Goal Audit Report"
            html_doc = adhd_report.render_code_audit_html(
                goal_audits=goal_audits,
                repo_audits=repo_audits,
                pr_issues=pr_issues,
                collisions=radar.get("collisions") or [],
                title=title,
            )
            extra = {"Content-Disposition": 'attachment; filename="code-audit-report.html"'} if params.get("download") == "1" else None
            return self.reply(200, html_doc, "text/html", extra=extra, csp=security_policy(html_doc))
        if path == "/review/api/report/repo":
            import adhd_report
            params = {k: v[0] for k, v in urllib.parse.parse_qs(query, keep_blank_values=True).items()}
            gid = (params.get("graph") or "").strip()
            repo_q = (params.get("repo") or "").strip()
            raw_mode = params.get("raw") == "1"
            g = features_api._latest_graph_for_repo(repo=repo_q, graph_id=gid)
            if not g:
                return self.reply(404, {"error": "No saved CodeGraph found for that repository"})
            try:
                summary = features_api._load_summary(g["id"])
                audit = codegraph_store.audit_from_summary(
                    summary,
                    scope="",
                    limit=100,
                    filters={"skip_generated": not raw_mode, "skip_tests": not raw_mode, "structural_cycles": not raw_mode},
                )
            except Exception as exc:
                return self.reply(500, {"error": str(exc)[:200]})
            health = {}
            with logged("Loading code graph health for the report failed"):
                _, health = features_api.get_codegraph_health("graph_id=" + urllib.parse.quote(g["id"]))
            html_doc = adhd_report.render_repo_html(g.get("name") or g["id"], g.get("sha") or "", summary, audit, health=health, filtered=not raw_mode)
            safe_slug = re.sub(r"[^A-Za-z0-9_.-]+", "-", str(g.get("name") or g["id"])).strip("-") or "repo"
            extra = {"Content-Disposition": f'attachment; filename="{safe_slug}-health-report.html"'} if params.get("download") == "1" else None
            return self.reply(200, html_doc, "text/html", extra=extra, csp=security_policy(html_doc))
        if path == "/review/api/audits/export":
            params = {k: v[0] for k, v in urllib.parse.parse_qs(query, keep_blank_values=True).items()}
            try:
                repo_q = doorway_audit.configured_repo((params.get("repo") or "").strip())
                suite_q = (params.get("suite") or "all").strip().lower()
                md_doc = doorway_audit.render_markdown(repo_q, suite=suite_q, cat=params.get("cat") or "all", q=params.get("q") or "")
            except ValueError as exc:
                return self.reply(400, {"error": str(exc)})
            safe_slug = re.sub(r"[^A-Za-z0-9_.-]+", "-", repo_q).strip("-") or "repo"
            safe_suite = re.sub(r"[^a-z0-9-]+", "-", suite_q).strip("-") or "all"
            extra = {"Content-Disposition": f'attachment; filename="{safe_slug}-{safe_suite}-audit.md"'}
            return self.reply(200, md_doc, "text/markdown; charset=utf-8", extra=extra)
        if path == "/review/api/chat/integrations":
            params = {k: v[0] for k, v in urllib.parse.parse_qs(query, keep_blank_values=True).items()}
            linear_issues, linear_error = [], ""
            try:
                linear_issues = mcp_linear.search_issues({"query": params.get("q") or "", "team": params.get("team") or "", "limit": 30}).get("issues", [])
            except Exception as exc:
                linear_error = errorlog.scrub(str(exc))[:200]
            with PRS_CONFIG_LOCK:
                rows = list(PRS.get("data") or ())
            prs_out = [{"repo": r.get("repo"), "number": r.get("number"), "title": r.get("title"), "author": r.get("author"),
                        "draft": bool(r.get("draft")), "url": f"https://github.com/{r.get('repo')}/pull/{r.get('number')}"} for r in rows[:50]]
            github_issues, github_error = [], ""
            for repo in (REPOS or ()):
                try:
                    raw = api(f"/repos/{repo}/issues?state=open&per_page=100", "application/vnd.github+json", repo=repo)
                    items = json.loads(raw) if isinstance(raw, (str, bytes)) else (raw or [])
                    for it in items:
                        if isinstance(it, dict) and "pull_request" not in it:
                            github_issues.append({
                                "repo": repo, "number": it.get("number"), "title": it.get("title"),
                                "author": (it.get("user") or {}).get("login") or "",
                                "labels": [lb.get("name") for lb in (it.get("labels") or ()) if isinstance(lb, dict) and lb.get("name")],
                                "url": it.get("html_url") or f"https://github.com/{repo}/issues/{it.get('number')}",
                            })
                except Exception as exc:
                    github_error = errorlog.scrub(str(exc))[:200]
            return self.reply(200, {"linear_issues": linear_issues, "linear_error": linear_error,
                                    "github_issues": github_issues, "github_error": github_error, "github_prs": prs_out})
        if path == "/review/api/chat/doc":
            params = {k: v[0] for k, v in urllib.parse.parse_qs(query, keep_blank_values=True).items()}
            try:
                return self.reply(200, chat.read_upload(params.get("id"), as_data=True))
            except FileNotFoundError as exc:
                return self.reply(404, {"error": str(exc)})
            except ValueError as exc:
                return self.reply(400, {"error": str(exc)})
        if path == "/review/api/chat/file":
            params = {k: v[0] for k, v in urllib.parse.parse_qs(query, keep_blank_values=True).items()}
            try:
                mime, raw_bytes, fname = chat.read_upload(params.get("id", ""))
            except ValueError as exc:
                return self.reply(400, {"error": str(exc)})
            except FileNotFoundError as exc:
                return self.reply(404, {"error": str(exc)})
            inline = mime.split(";")[0].strip().lower() in ("image/png", "image/jpeg", "image/webp", "image/gif", "application/pdf", "text/plain")
            disp = "inline" if inline else "attachment"
            return self.reply(200, raw_bytes, mime, {"Content-Disposition": f'{disp}; filename="{fname}"'})
        if path == "/review/api/feedback":
            cases, truncated = feedback_cases(with_truncation=True)
            return self.reply(200, {"cases": cases, "truncated": truncated})
        if path == "/review/api/review":
            params = {k: v[0] for k, v in urllib.parse.parse_qs(query, keep_blank_values=True).items()}
            repo, sha = params.get("repo", ""), params.get("sha", "")
            model = params.get("model")
            if repo not in REPOS or not (params.get("n", "").isascii() and params.get("n", "").isdigit()) or not (sha.isascii() and sha.isalnum()) or (model is not None and model not in MODELS and model not in EXTERNAL_MODELS):
                return self.reply(400, {"error": "bad request"})
            review = findings.current_view(load_review(repo, int(params["n"]), sha, model), repo, int(params["n"]))
            return self.reply(200 if review else 404, review or {"error": "no review yet"})
        if path in GET_ROUTES:
            return self.reply(*GET_ROUTES[path](query))
        self.reply(404, {"error": "not found"})

    def hook(self):
        try:
            length = int(self.headers.get("Content-Length", "0") or 0)
        except ValueError:
            self.close_connection = True
            return self.reply(400, {"error": "bad Content-Length"})
        if length < 0:
            self.close_connection = True
            return self.reply(400, {"error": "bad Content-Length"})
        code, payload, close = webhook.deliver(self.headers, self.rfile, length, self.connection)
        self.close_connection = self.close_connection or close
        self.reply(code, payload)

    def post(self):
        path = self.path.partition("?")[0]
        if path == "/review/hook":
            return self.hook()
        if path in ("/review/oauth/token", "/review/oauth/register"):
            if not mcp_http.proxy_ok(self.headers):
                return self.reply(403, {"error": "forbidden"})
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                return self.reply(400, {"error": "bad Content-Length"})
            if length < 0 or length > 65536:
                return self.reply(413, {"error": "request too large"})
            raw = self.rfile.read(length)
            if path == "/review/oauth/token":
                code, payload = mcp_oauth.token_exchange(self.headers, raw)
            else:
                try:
                    parsed = json.loads(raw.decode("utf-8") or "{}")
                except (UnicodeDecodeError, ValueError):
                    return self.reply(400, {"error": "invalid_client_metadata"}, extra=OAUTH_CORS)
                code, payload = mcp_oauth.register_dynamic(parsed)
            return self.reply(code, payload, extra=OAUTH_CORS)
        if not self.trusted():
            return
        if path == "/review/oauth/authorize":
            req_user = self.headers.get("X-Auth-Request-Preferred-Username")
            req_ip = mcp_http.client_ip(self.headers, self.client_address[0])
            is_ban, ban_reason = chat.is_banned_caller(req_user, ip=req_ip)
            if is_ban and not _is_director(self.headers, req_user):
                return self.reply(403, {"error": f"access denied: {ban_reason}"})
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                return self.reply(400, {"error": "bad Content-Length"})
            if length < 0 or length > 65536:
                return self.reply(413, {"error": "request too large"})
            raw = self.rfile.read(length)
            code, loc, payload = mcp_oauth.authorize_post(raw, self.headers, req_user)
            if code == 302 and loc:
                self.replied = True
                self.send_response(302)
                self.send_header("Location", loc)
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                return
            return self.reply(code, payload or {"error": "oauth error"})
        route = POST_ROUTES.get(self.path)
        if route is None or self.headers.get("X-Requested-With") != "pr-review":
            return self.reply(400, {"error": "bad request"})
        if self.path in OWNER_ROUTES and not can_change_settings(self.headers.get("X-Auth-Request-Preferred-Username")):
            print("audit refused", self.headers.get("X-Auth-Request-Preferred-Username"), self.path, flush=True)
            return self.reply(403, {"error": owner_refusal()})
        body, gate = None, None
        try:
            length, limit = int(self.headers.get("Content-Length", "0")), BODY_LIMITS.get(self.path, MAX_BODY)
            if length > limit:
                self.rfile.read(min(length, 1 << 20))
                self.close_connection = True
                return self.reply(413, {"error": f"The request is too large: at most {limit} bytes are accepted here."})
            if self.path == "/review/api/graphs" and length > MAX_BODY:
                if not codegraph_builds.UPLOADS.acquire(blocking=False):
                    self.rfile.read(min(length, 1 << 20))
                    self.close_connection = True
                    return self.reply(429, {"error": codegraph_builds.UPLOADING})
                gate = codegraph_builds.UPLOADS
            body = json.loads(self.rfile.read(max(0, length)) or b"{}")
            if not isinstance(body, dict):
                raise ValueError("expected a JSON object")
            req_user = self.headers.get("X-Auth-Request-Preferred-Username")
            req_dir = _is_director(self.headers, req_user)
            req_ip = mcp_http.client_ip(self.headers, self.client_address[0])
            is_ban, ban_reason = chat.is_banned_caller(req_user, ip=req_ip)
            if is_ban and not req_dir:
                return self.reply(403, {"error": f"access denied: {ban_reason}"})
            body["_user"] = req_user
            body.pop("agent", None)  # only the MCP server may name an agent, after it checked the token
            if self.path.startswith("/review/api/chat"):
                body["_director"] = req_dir
                body["_ip"] = req_ip
            if body.get("action") in OWNER_ACTIONS.get(self.path, ()) and not can_change_settings(req_user):
                print("audit refused", req_user, self.path, str(body.get("action"))[:20], flush=True)
                return self.reply(403, {"error": owner_refusal()})
            refused = access.refusal(self.path, body)
            if refused:
                print("audit refused", body["_user"], self.path, flush=True)
                return self.reply(403, {"error": refused})
            print("audit", body["_user"], self.path, json.dumps({k: body.get(k) for k in ("repo", "number", "model", "effort", "sha", "kind", "mode", "id", "status", "action", "name") if k in body})[:200], flush=True)
            code, payload = route(body)
        except Busy as exc:
            return self.reply(429, {"error": errorlog.scrub(str(exc))})
        except (Missing, SettingsConflict) as exc:
            return self.reply(409, {"error": errorlog.scrub(str(exc))})
        except (ValueError, TypeError, AttributeError) as exc:
            return self.reply(400, {"error": errorlog.scrub(str(exc))})
        except (urllib.error.URLError, OSError) as exc:
            errorlog.report("github", f"Request {self.path} failed at GitHub", exc, repo=body.get("repo") if isinstance(body, dict) else None,
                            number=body.get("number") if isinstance(body, dict) else None)
            return self.reply(502, {"error": "GitHub request failed: " + errorlog.scrub(str(exc))[:200]})
        finally:
            if gate:
                body = None
                gate.release()
        self.reply(code, payload)


mcp_core.PR = quota.PR = pacing.PR = opencode_direct.PR = webhook.PR = activity.PR = reviewer.PR = brain.PR = review_comments.PR = review_threads.PR = checklist.PR = history.PR = merged.PR = gate.PR = findings.PR = freshness.PR = grading.PR = learning.PR = knowledge.PR = presets.PR = errorlog.PR = progress.PR = repos.PR = ready.PR = board.PR = fixcheck.PR = explaincheck.PR = appauth.PR = remote.PR = sys.modules[__name__]
codegraph_builds.PR = codegraph_store.PR = one_off_scan.PR = oneoff_audit.PR = zen.PR = goals.PR = disproval.PR = features_api.PR = regression.PR = ci_live.PR = radicle_guard.PR = radicle_audit.PR = api_boundary_guard.PR = api_boundary_audit.PR = doorway_guard.PR = doorway_audit.PR = fo4ide_boundary_guard.PR = fo4ide_boundary_audit.PR = spaghetti_guard.PR = spaghetti_audit.PR = bloat_audit.PR = coderabbit.PR = hygiene_guard.PR = feature_complete_guard.PR = autofix.PR = sys.modules[__name__]
GET_ROUTES.update({**history.ROUTES, **progress.ROUTES, **grading.ROUTES, **learning.ROUTES, **knowledge.ROUTES, **presets.ROUTES, **errorlog.ROUTES, **ready.ROUTES, **quota.ROUTES, **appauth.ROUTES})
GET_ROUTES.update({**codegraph_builds.ROUTES, **codegraph_store.ROUTES, **goals.ROUTES, **disproval.ROUTES, **features_api.ROUTES, **regression.ROUTES, **ci_live.ROUTES, **oneoff_audit.ROUTES, **radicle_audit.ROUTES, **api_boundary_audit.ROUTES, **doorway_audit.ROUTES, **fo4ide_boundary_audit.ROUTES, **spaghetti_audit.ROUTES, **bloat_audit.ROUTES})
POST_ROUTES.update({**codegraph_builds.POST_ROUTES, **goals.POST_ROUTES, **features_api.POST_ROUTES, **oneoff_audit.POST_ROUTES, **radicle_audit.POST_ROUTES, **api_boundary_audit.POST_ROUTES, **doorway_audit.POST_ROUTES, **fo4ide_boundary_audit.POST_ROUTES, **spaghetti_audit.POST_ROUTES, **bloat_audit.POST_ROUTES})
POST_ROUTES.update({**learning.POST_ROUTES, **presets.POST_ROUTES, **errorlog.POST_ROUTES, **repos.POST_ROUTES, **ready.POST_ROUTES, **mcp_agents.POST_ROUTES, **claude_accounts.POST_ROUTES})
claude_accounts.PR = sys.modules[__name__]
POST_ROUTES["/review/api/migrate-boards"] = handle_migrate_boards
POST_ROUTES.update(disproval.POST_ROUTES)
POST_ROUTES.update(coderabbit.POST_ROUTES)
POST_ROUTES.update(hygiene_guard.POST_ROUTES)
POST_ROUTES.update(autofix.POST_ROUTES)
build_prompt, run_job = reviewer.build_prompt, reviewer.run_job

PAGE = render_dashboard()
PAGE_GZ = gzip.compress(PAGE.encode("utf-8"), compresslevel=6)
CSP = security_policy(PAGE)
PAGE_TAG = hashlib.sha256(PAGE.encode()).hexdigest()[:32]
FAVICON_SVG = (Path(__file__).parent / "frontend" / "assets" / "garden-icon.svg").read_bytes()

if __name__ == "__main__":
    import commands
    mcp_core.EMBEDDED = True
    errorlog.install()
    commands.install(sys.modules[__name__])
    presets.recover()
    repos.refresh()
    clear_checkouts()
    isolation.prepare(isolation_layout(), claude_portable())
    reviewer.recover_all()
    commands.start_auto()
    merged.start()
    codegraph_builds.start_auto_sync()
    gate.start()
    learning.start()
    ready.start()
    coderabbit.start()
    director_deputy.start(sys.modules[__name__])
    re_library.start(sys.modules[__name__])
    study_loop.start(sys.modules[__name__])
    for _ in range(REVIEW_WORKERS):
        threading.Thread(target=worker, daemon=True).start()
    for _ in range(CLAUDE_SLOTS if remote.enabled() else max(1, CLAUDE_SLOTS)):
        threading.Thread(target=claude_lane, daemon=True).start()
    if remote.start():
        print("remote review worker:", remote.URL, "with", remote.SLOTS, "slots", flush=True)
    print("pr-review listening on", PORT, "for", REPOS, flush=True)
    _load_prs_cache()
    threading.Thread(target=_warm_prs, daemon=True, name="startup-warm").start()
    threading.Thread(target=lambda: print("github identity:", appauth.describe(), flush=True), daemon=True).start()
    if not SETTINGS_OWNERS:
        print("warning: SETTINGS_OWNERS is not set, so nobody can open or change Settings. Set it in .env and restart.", flush=True)
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
