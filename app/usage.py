"""How much usage the server has left on its OpenCode key and its Claude plan, for the Usage menu.

The server reads each provider with the key it already holds; keys and tokens never reach the page or the readings. The same reads as
ZulaDDSH/deepseek-harness (packages/api/quota-controller and llm-pi-ai/src/claude-quota.ts):

- OpenCode Go: GET https://opencode.ai/zen/go/v1/usage with the OpenCode key gives the rolling (5 hour), weekly and monthly windows as a
  percent used and a reset time. OpenCode does not document this endpoint, so it may change.
- Claude: GET https://api.anthropic.com/api/oauth/usage with the server's Claude sign-in gives the 5 hour and weekly windows (all models,
  Opus, Sonnet) and extra usage. Anthropic does not document it either. When it cannot be read (a long-lived token from `claude setup-token`
  may not be allowed to), the windows Claude Code reported on the server's own Claude runs (its rate_limit_event lines) are shown instead.

Readings are kept for CACHE_SECONDS so opening Settings does not call the providers each time, and a Refresh reads again at most once every
REFRESH_SECONDS. Concurrent reads of one provider share one request.
"""
import hashlib
import json
import os
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import errorlog

PR = None  # pr_review, set when it imports this module

OPENCODE_USAGE_URL = os.environ.get("OPENCODE_USAGE_URL", "").strip() or "https://opencode.ai/zen/go/v1/usage"
CLAUDE_USAGE_URL = "https://api.anthropic.com/api/oauth/usage"
CACHE_SECONDS = 300
REFRESH_SECONDS = 30
NO_RESET_FRESH_SECONDS = 3600
TIMEOUT = 15
RENEW_SECONDS = 600
RENEW_TIMEOUT = 90
SAME_RESET_SECONDS = 600

OPENCODE_WINDOWS = (("rolling", "5-hour window"), ("weekly", "This week"), ("monthly", "This month"))
CLAUDE_WINDOWS = (("five_hour", "5-hour window"), ("seven_day", "This week, all models"), ("seven_day_opus", "This week, Opus"),
                  ("seven_day_sonnet", "This week, Sonnet"))
CLAUDE_LABELS = dict(CLAUDE_WINDOWS, overage="Extra usage", extra_usage="Extra usage")

CACHE = {}  # provider -> {"at": time, "result": dict}
LOCKS = {"opencode": threading.Lock(), "claude": threading.Lock()}
SEEN_LOCK = threading.Lock()
SEEN = {"windows": None}  # rateLimitType -> {"used_percent", "resets_at", "status", "at"}, loaded from DATA/usage-seen.json
RENEWED = {"at": 0}


class ReadFailed(Exception):
    """A provider read that failed, with a message safe to show (never a key or a response body)."""


def percent(value, fraction=False):
    """A whole-number percent from 0 to 100, or None. fraction=True reads 0.42 as 42."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value != value:
        return None
    value = value * 100 if fraction else value
    return round(min(100.0, max(0.0, float(value))), 1)


def instant(value):
    """Epoch seconds from an ISO 8601 time or a number of seconds or milliseconds, or None."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return int(value / 1000) if value > 1e12 else int(value) if value > 1e9 else None
    if isinstance(value, str) and value.strip():
        from datetime import datetime
        try:
            return int(datetime.fromisoformat(value.strip().replace("Z", "+00:00")).timestamp())
        except ValueError:
            return None
    return None


def get_json(url, headers):
    req = urllib.request.Request(url, headers=dict({"User-Agent": "pr-review-dashboard"}, **headers, Accept="application/json"), method="GET")
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            return json.loads(resp.read(256 * 1024))
    except urllib.error.HTTPError as exc:
        raise ReadFailed(f"HTTP {exc.code}") from None
    except (urllib.error.URLError, OSError) as exc:
        raise ReadFailed("could not reach it (" + type(getattr(exc, "reason", exc)).__name__ + ")") from None
    except ValueError:
        raise ReadFailed("it sent something that is not JSON") from None


def window(wid, label, used, resets_at, status=None):
    out = {"id": wid, "label": label, "used_percent": used, "resets_at": resets_at}
    if isinstance(status, str) and status.strip():
        out["status"] = status.strip()[:40]
    return out


# OpenCode ------------------------------------------------------------------------------------------------------------------------------

def parse_opencode(payload):
    usage = payload.get("usage") if isinstance(payload, dict) else None
    if not isinstance(usage, dict):
        return []
    out = []
    for key, label in OPENCODE_WINDOWS:
        entry = usage.get(key)
        if not isinstance(entry, dict):
            continue
        used, reset, status = percent(entry.get("percent")), instant(entry.get("resetsAt")), entry.get("status")
        if used is None and reset is None and not isinstance(status, str):
            continue
        out.append(window(key, label, used, reset, status))
    return out


def read_opencode():
    base = {"name": "OpenCode", "configured": False, "ok": False, "windows": [], "source": None}
    key = PR.opencode_key()
    if not key:
        return dict(base, error="No OpenCode key on the server (secrets/opencode-api-key or OPENCODE_API_KEY).")
    base["configured"] = True
    try:
        payload = get_json(OPENCODE_USAGE_URL, {"Authorization": "Bearer " + key, "x-opencode-session": "pr-review-usage"})
    except ReadFailed as exc:
        why = str(exc)
        note = " OpenCode refused the server's key for usage." if why in ("HTTP 401", "HTTP 403") else \
            " Usage can be read for OpenCode Go plans; this key may be on another plan." if why == "HTTP 404" else ""
        return dict(base, error=f"Could not read OpenCode usage: {why}.{note}")
    windows = parse_opencode(payload)
    if not windows:
        return dict(base, error="OpenCode answered, but without usage windows the server understands.")
    return dict(base, ok=True, windows=windows, source="api")


# Claude --------------------------------------------------------------------------------------------------------------------------------

def claude_credentials():
    """(token, kind, problem) for the sign-in the reviewer uses: the long-lived token in secrets/claude-oauth-token when set (claude_env
    passes it to the CLI, so it is the account reviews run on), else the `claude login` file. problem says why it cannot be used now."""
    token = PR.read_secret("claude-oauth-token")
    if token:
        return token, "token", None
    return login_credentials()


def login_credentials():
    """The same triple for the `claude login` file alone."""
    path = Path(os.environ.get("HOME", "/home/claude")) / ".claude" / ".credentials.json"
    try:
        oauth = json.loads(path.read_text()).get("claudeAiOauth") or {}
    except (OSError, ValueError, AttributeError):
        return None, None, None
    token = oauth.get("accessToken") if isinstance(oauth, dict) else None
    if not isinstance(token, str) or not token:
        return None, None, None
    expires = instant(oauth.get("expiresAt"))
    if expires is not None and expires <= time.time():
        return None, "login", "The server's Claude sign-in is due to renew. Claude Code renews it on the next Claude run."
    scopes = oauth.get("scopes")
    if isinstance(scopes, list) and scopes and "user:profile" not in scopes:
        return None, "login", "The server's Claude sign-in is not allowed to read plan usage."
    return token, "login", None


def renew_login():
    """Run the CLI once on the `claude login` (never the token) so it renews that sign-in, at most once every RENEW_SECONDS."""
    if time.time() - RENEWED["at"] < RENEW_SECONDS:
        return
    RENEWED["at"] = time.time()
    env = PR.claude_env()
    env.pop("CLAUDE_CODE_OAUTH_TOKEN", None)
    cmd = [PR.CLAUDE, "-p", "--model", "haiku", "--max-turns", "1", "--tools", "", "--no-session-persistence", "--setting-sources", "user",
           "--strict-mcp-config"]
    try:
        with tempfile.TemporaryDirectory() as empty:
            subprocess.run(PR.isolation.uncapped(cmd), input="Reply ok", env=env, cwd=empty, capture_output=True, text=True, timeout=RENEW_TIMEOUT)
    except (OSError, subprocess.SubprocessError) as exc:
        errorlog.report("server", "Renewing the Claude login for usage failed", exc)


def read_with_login(account):
    """(windows, why not) from the `claude login`, for a token that may not read usage. The two sign-ins can belong to different accounts,
    so the login's numbers are shown only when a window resets when the token account's own runs said it does."""
    token, kind, problem = login_credentials()
    if not kind:
        return [], None
    if not token:
        renew_login()
        token, _, problem = login_credentials()
    if not token:
        return [], problem
    try:
        windows = read_api(token)
    except ReadFailed as exc:
        return [], f"The server's `claude login` could not read it either: {exc}."
    ran = {w["id"]: w["resets_at"] for w in claude_from_runs(account=account)[0] if w["resets_at"]}
    same = [abs(w["resets_at"] - ran[w["id"]]) <= SAME_RESET_SECONDS for w in windows if w["resets_at"] and w["id"] in ran]
    if not same:
        return [], "The server's `claude login` will be used once a Claude run confirms it is the same account."
    if not all(same):
        return [], "The server's `claude login` is another account; run `claude auth login` with the account of the token."
    return windows, None


def digest(value):
    return hashlib.sha256(str(value).encode("utf-8")).hexdigest()[:12]


def opencode_account():
    key = PR.opencode_key()
    return "key:" + digest(key) if key else None


def claude_account():
    token, kind, _ = claude_credentials()
    if kind == "token":
        return "token:" + digest(token)
    if kind != "login":
        return None
    try:
        who = json.loads((Path(os.environ.get("HOME", "/home/claude")) / ".claude.json").read_text()).get("oauthAccount", {}).get("accountUuid")
    except (OSError, ValueError, AttributeError):
        who = None
    return "login:" + digest(who) if who else None


def parse_claude(payload):
    if not isinstance(payload, dict):
        return []
    found = []
    for key, label in CLAUDE_WINDOWS:
        entry = payload.get(key)
        if isinstance(entry, dict) and isinstance(entry.get("utilization"), (int, float)) and not isinstance(entry.get("utilization"), bool):
            found.append((key, label, float(entry["utilization"]), instant(entry.get("resets_at"))))
    extra = payload.get("extra_usage")
    if isinstance(extra, dict) and extra.get("is_enabled") is True and isinstance(extra.get("utilization"), (int, float)):
        found.append(("extra_usage", CLAUDE_LABELS["extra_usage"], float(extra["utilization"]), None))
    return [window(k, label, percent(v) if v == 0 or v > 1 else None, reset) for k, label, v, reset in found]


def read_api(token):
    return parse_claude(get_json(CLAUDE_USAGE_URL, {"Authorization": "Bearer " + token, "anthropic-beta": "oauth-2025-04-20"}))


def seen_path():
    return PR.DATA / "usage-seen.json"


def seen_windows():
    with SEEN_LOCK:
        if SEEN["windows"] is None:
            try:
                data = json.loads(seen_path().read_text())
                SEEN["windows"] = data if isinstance(data, dict) else {}
            except (OSError, ValueError):
                SEEN["windows"] = {}
        return dict(SEEN["windows"])


def observe(info, now=None, account=None):
    """Record one rate_limit_info from Claude Code (status, rateLimitType, utilization 0..1, resetsAt, and unifiedWindows). The newest one per window wins."""
    if not account or not isinstance(info, dict):
        return
    ts = int(now or time.time())
    status = str(info.get("status") or "")[:40]
    updates = {}
    unified = info.get("unifiedWindows")
    if isinstance(unified, dict):
        for raw_kind, win in unified.items():
            if not isinstance(raw_kind, str) or not isinstance(win, dict):
                continue
            k = raw_kind.strip()[:40]
            if not k:
                continue
            u = win.get("utilization")
            used = percent(u, fraction=not (isinstance(u, (int, float)) and u > 1))
            updates[k] = {"used_percent": used, "resets_at": instant(win.get("resetsAt")), "status": str(win.get("status") or status)[:40],
                          "at": ts, "account": account}
    if isinstance(info.get("rateLimitType"), str):
        kind = info["rateLimitType"].strip()[:40]
        if kind:
            util = info.get("utilization")
            used = percent(util, fraction=not (isinstance(util, (int, float)) and util > 1))
            if kind not in updates or (used is not None and updates[kind].get("used_percent") is None):
                updates[kind] = {"used_percent": used if used is not None else (updates.get(kind) or {}).get("used_percent"),
                                 "resets_at": instant(info.get("resetsAt")) or (updates.get(kind) or {}).get("resets_at"),
                                 "status": status, "at": ts, "account": account}
    if not updates:
        return
    seen_windows()
    with SEEN_LOCK:
        SEEN["windows"].update(updates)
        try:
            PR.DATA.mkdir(parents=True, exist_ok=True)
            tmp = seen_path().with_suffix(".tmp")
            tmp.write_text(json.dumps(SEEN["windows"]))
            tmp.replace(seen_path())
        except OSError:
            pass


def observe_stream(stdout, account=None):
    """Pick the rate_limit_event lines out of a Claude Code stream-json run and record them."""
    for line in (stdout or "").splitlines():
        if '"rate_limit_event"' not in line:
            continue
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict) and event.get("type") == "rate_limit_event":
            observe(event.get("rate_limit_info"), account=account)


def claude_from_runs(now=None, account=None):
    """(windows, newest observation time) from what Claude Code reported on the server's runs for this account. Each window carries its own seen_at. Windows that have reset
    since are left out, and so is one with no reset time that was reported more than NO_RESET_FRESH_SECONDS ago (nothing says when it stops being true)."""
    now = now or time.time()
    out, newest = [], None
    for kind, e in seen_windows().items():
        if not isinstance(e, dict) or (e.get("resets_at") and e["resets_at"] <= now) or not account or e.get("account") != account:
            continue
        seen = e.get("at") if isinstance(e.get("at"), (int, float)) and not isinstance(e.get("at"), bool) else 0
        if not e.get("resets_at") and now - seen > NO_RESET_FRESH_SECONDS:
            continue
        out.append(dict(window(kind, CLAUDE_LABELS.get(kind, kind.replace("_", " ").capitalize()), e.get("used_percent"), e.get("resets_at"),
                               "limit reached" if e.get("status") == "rejected" else None), seen_at=int(seen) or None))
        newest = max(newest or 0, seen) or None
    order = [k for k, _ in CLAUDE_WINDOWS] + ["overage"]
    out.sort(key=lambda w: order.index(w["id"]) if w["id"] in order else len(order))
    return out, newest


PROBED = {}
PROBE_SECONDS = 600


def probe_cli_limits(token, account):
    """Run one lightweight Haiku stream-json probe when /api/oauth/usage returns 403 on a setup-token and no run has reported limits yet."""
    if not token or not account or not PR or not getattr(PR, "CLAUDE", None):
        return
    now = time.time()
    if now - PROBED.get(account, 0.0) < PROBE_SECONDS:
        return
    PROBED[account] = now
    env = PR.claude_env()
    env["CLAUDE_CODE_OAUTH_TOKEN"] = token
    cmd = [PR.CLAUDE, "-p", "ok", "--model", "haiku", "--max-turns", "1", "--tools", "", "--no-session-persistence",
           "--setting-sources", "user", "--strict-mcp-config", "--output-format", "stream-json", "--verbose"]
    try:
        with tempfile.TemporaryDirectory() as empty:
            env["HOME"] = empty
            res = subprocess.run(PR.isolation.uncapped(cmd), env=env, cwd=empty, capture_output=True, text=True, timeout=RENEW_TIMEOUT)
        observe_stream(res.stdout, account=account)
    except (OSError, subprocess.SubprocessError) as exc:
        errorlog.report("server", "Probing Claude CLI limits failed", exc)


def read_claude():
    base = {"name": "Claude", "configured": False, "ok": False, "windows": [], "source": None}
    token, kind, problem = claude_credentials()
    if not token and not kind:
        return dict(base, error="Claude is not signed in on the server.")
    base["configured"] = True
    account = claude_account()
    if token:
        try:
            windows = read_api(token)
            if windows:
                return dict(base, ok=True, windows=windows, source="api")
            problem = "Claude answered, but without usage windows the server understands."
        except ReadFailed as exc:
            problem = f"Could not read the Claude plan's usage: {exc}."
            if str(exc) in ("HTTP 401", "HTTP 403") and kind == "token":
                windows, why = read_with_login(account)
                if windows:
                    return dict(base, ok=True, windows=windows, source="api")
                problem += " " + (why or "The long-lived token in secrets/claude-oauth-token may not be allowed to read usage; a `claude login` on the server can.")
    windows, at = claude_from_runs(account=account)
    if not windows and token and kind == "token":
        probe_cli_limits(token, account)
        windows, at = claude_from_runs(account=account)
    if windows:
        return dict(base, ok=True, windows=windows, source="runs", seen_at=at, note=problem)
    return dict(base, error=" ".join(filter(None, [problem, "No Claude run on the server has reported its limits yet either."])))


# Cache and route -----------------------------------------------------------------------------------------------------------------------

READERS = {"opencode": lambda: read_opencode(), "claude": lambda: read_claude()}
ACCOUNTS = {"opencode": lambda: opencode_account(), "claude": lambda: claude_account()}


def reading(provider, refresh=False, now=None):
    """The cached reading of one provider, read again when older than CACHE_SECONDS (or REFRESH_SECONDS when refresh is asked)."""
    with LOCKS[provider]:
        now = now or time.time()
        cached, account = CACHE.get(provider), ACCOUNTS[provider]()
        if provider == "claude" and account is None:
            token, kind, _ = claude_credentials()
            account = "login-token:" + digest(token) if kind == "login" and token else None
        max_age = REFRESH_SECONDS if refresh else CACHE_SECONDS
        if cached is None or (provider == "claude" and account is None) or cached.get("account") != account or now - cached["at"] >= max_age:
            try:
                result = READERS[provider]()
            except Exception as exc:  # a bug here must not take the Settings page down
                errorlog.report("server", f"Reading {provider} usage failed", exc)
                result = {"name": provider.capitalize(), "configured": True, "ok": False, "windows": [], "source": None,
                          "error": "Reading usage failed on the server. It is recorded on the Logs page."}
            cached = CACHE[provider] = {"at": now, "result": result, "account": account}
        return dict(cached["result"], read_at=int(cached["at"]))


def get_route(query):
    refresh = "refresh=1" in query.split("&")
    with ThreadPoolExecutor(2) as pool:  # both providers at once, so a slow one does not add to the other
        providers = list(pool.map(lambda p: reading(p, refresh), ("opencode", "claude")))
    return 200, {"providers": providers, "cache_seconds": CACHE_SECONDS, "github": PR.pacing.summary(),
                 "refresh_seconds": REFRESH_SECONDS, "now": int(time.time())}


def cause_of(step):
    name = step.get("name") or ""
    for prefix, cause in (("Second check", "second check"), ("Audit", "audit"), ("Review by", "review"), ("Claude confirms", "fix check"),
                          ("Merging", "merge"), ("Reading earlier", "other"), ("Listing", "other")):
        if name.startswith(prefix):
            return cause
    return "other"


def causes_route(query):
    """Claude tokens of the last `days` days (default 7) from the stored reviews, by cause, model and kind of run (first review of a pull request, review of a new commit, rerun of one commit)."""
    try:
        days = min(60, max(1, int(dict(p.split("=", 1) for p in query.split("&") if "=" in p).get("days", 7))))
    except ValueError:
        days = 7
    since, rows = time.time() - days * 86400, []
    for folder in ("reviews", "history"):
        for path in (PR.DATA / folder).glob("*/*.json"):
            data = PR.read_json(path)
            if isinstance(data, dict) and (data.get("started") or 0) >= since and data.get("model") not in PR.OPENCODE_MODELS:
                used = []
                for step in (data.get("progress") or {}).get("steps") or []:
                    tokens = step.get("tokens") if step.get("who") and step.get("who") not in PR.OPENCODE_MODELS else 0
                    if isinstance(tokens, int) and tokens > 0:
                        used.append((cause_of(step), tokens))
                rows.append((data["started"], path.parent.name, path.name.split("-")[0], path.name.split("-")[1], data.get("model"), used))
    rows.sort(key=lambda r: r[0])
    seen, by_cause, by_model, by_kind, total = {}, {}, {}, {}, 0
    for _, repo, number, sha, model, used in rows:
        earlier = seen.setdefault((repo, number), set())
        kind = "first review" if not earlier else "rerun of a commit" if sha in earlier else "review of a new commit"
        earlier.add(sha)
        tokens = 0
        for cause, count in used:
            by_cause[cause] = by_cause.get(cause, 0) + count
            tokens += count
        by_model[model] = by_model.get(model, 0) + tokens
        by_kind[kind] = by_kind.get(kind, 0) + tokens
        total += tokens
    return 200, {"days": days, "reviews": len(rows), "claude_tokens": total, "by_cause": by_cause, "by_model": by_model, "by_kind": by_kind,
                 "note": "tokens counted as the CLI reports them, cache reads included; fix-check and command tokens outside review runs are not in this list"}


ROUTES = {"/review/api/usage": get_route, "/review/api/usage/causes": causes_route}
