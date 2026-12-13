"""POST /review/mcp: the MCP server over HTTPS, signed in with the caller's own GitHub token or with an agent token issued by an owner (checked here, not by oauth2-proxy)."""
import collections
import hashlib
import hmac
import ipaddress
import json
import os
import re
import threading
import time
import urllib.parse
import urllib.request

import intake
import mcp_agents
import mcp_core as core
import mcp_oauth
import mcp_server as server

ROUTE = "/review/mcp"
MAX_BODY = 8 * 1024 * 1024
TIMEOUT = 10
POSITIVE_TTL = 60
NEGATIVE_TTL = 30
CACHE_MAX = 1000
RATE_CALLS = max(120, int(os.environ.get("MCP_RATE_CALLS") or 1200))
RATE_WINDOW = max(60, int(os.environ.get("MCP_RATE_WINDOW") or 600))
VALIDATIONS = 60
VALIDATION_WINDOW = 60
CLIENT_VALIDATIONS = 10
CHALLENGE = {"WWW-Authenticate": 'Bearer realm="pr-review"'}
BEARER_RE = re.compile(r"(?i)bearer +([A-Za-z0-9_.-]{20,255})")
TOKEN_RE = re.compile(r"(?:gh[a-z]_|github_pat_)[A-Za-z0-9_.-]{20,}|[0-9a-f]{40}|pr(?:r|ro)_[A-Za-z0-9_-]{43}")
LOGIN_RE = re.compile(r"[A-Za-z0-9-]{1,39}")
AGENT_ID_RE = re.compile(r"[a-z0-9][a-z0-9._-]{0,31}")
ORG_RE = re.compile(r"[A-Za-z0-9_.-]{1,100}")
NOW = time.monotonic
LOCK = threading.Lock()
CACHE = collections.OrderedDict()
RATE = {}
CHECKS = collections.deque()
RECHECKS = collections.deque()
AGENT_CHECKS = collections.deque()
CLIENTS = {}
KNOWN = collections.OrderedDict()


class Reject(Exception):
    def __init__(self, status, message, headers=None):
        super().__init__(message)
        self.status, self.headers = status, headers or {}


def proxy_ok(headers):
    secret = core.host().read_secret("proxy-secret")
    return bool(secret) and hmac.compare_digest(headers.get("X-Review-Proxy", "").encode(), secret.encode())


def github(path, token, seen=None):
    headers = {"Authorization": "Bearer " + token, "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "pr-review-mcp/1"}
    status, raw = core.http(urllib.request.Request("https://api.github.com" + path, headers=headers), TIMEOUT, 100_000, **({} if seen is None else {"seen": seen}))
    try:
        return status, json.loads(raw)
    except ValueError:
        return status, None


def window(queue, now, span, limit, what, cost=1):
    while queue and now - queue[0] > span:
        queue.popleft()
    if len(queue) + cost > limit:
        wait = str(int(span - (now - queue[0] if queue else 0)) + 1)
        raise Reject(429, f"too many {what}; try again in {wait} seconds", {"Retry-After": wait})
    queue.extend([now] * cost)


def organisation(pr):
    org = os.environ.get("MCP_ORG", "").strip() or str(next(iter(pr.REPOS or ()), "")).split("/")[0]
    return org if ORG_RE.fullmatch(org) else ""


def client(headers):
    name = os.environ.get("MCP_CLIENT_HEADER", "").strip()
    try:
        address = ipaddress.ip_address(headers.get(name, "").strip() if name else "")
    except ValueError:
        return ""
    address = getattr(address, "ipv4_mapped", None) or address
    return str(ipaddress.ip_network((address, 64), strict=False)) if address.version == 6 else str(address)


def spend(key, who):
    """Charges one GitHub sign-in check; requires LOCK."""
    now = NOW()
    if key in KNOWN:
        return window(RECHECKS, now, VALIDATION_WINDOW, VALIDATIONS, "sign-in checks")
    if not who:
        return window(CHECKS, now, VALIDATION_WINDOW, VALIDATIONS, "sign-in checks")
    queue = CLIENTS.get(who) or collections.deque()
    window(queue, now, VALIDATION_WINDOW, CLIENT_VALIDATIONS, "sign-in checks from this address")
    window(CHECKS, now, VALIDATION_WINDOW, VALIDATIONS, "sign-in checks")
    for name in [n for n, q in CLIENTS.items() if not q or now - q[-1] > VALIDATION_WINDOW]:
        del CLIENTS[name]
    CLIENTS[who] = queue


def active(path, token, what):
    status, member = github(path, token)
    if status not in (200, 403, 404):
        raise Reject(502, f"GitHub could not check the {what} membership (HTTP {status})")
    return status == 200 and isinstance(member, dict) and member.get("state") == "active"


def may_write(scopes):
    granted = {scope.strip() for scope in scopes.split(",")}
    return "repo" in granted and bool(granted & {"read:org", "write:org", "admin:org"})


def resolve(token):
    """(verdict, ttl): ("ok", login, owner), ("denied", login) or ("invalid",). A GitHub failure raises Reject and is not remembered."""
    pr = core.host()
    try:
        seen = {}
        status, user = github("/user", token, seen)
        if status == 401:
            return ("invalid",), NEGATIVE_TTL
        login = user.get("login") if status == 200 and isinstance(user, dict) else None
        if not isinstance(login, str) or not LOGIN_RE.fullmatch(login):
            raise Reject(502, f"GitHub did not identify this token (HTTP {status})")
        login = login.lower()
        if login in pr.SETTINGS_OWNERS and may_write(seen.get("x-oauth-scopes", "")):
            return ("ok", login, True), POSITIVE_TTL
        org, team = organisation(pr), os.environ.get("MCP_TEAM", "").strip()
        if org and pr.user_allowed(login) and active(f"/user/memberships/orgs/{urllib.parse.quote(org)}", token, "organisation") \
                and (not team or active(f"/orgs/{urllib.parse.quote(org)}/teams/{urllib.parse.quote(team, safe='')}/memberships/{login}", token, "team")):
            return ("ok", login, False), POSITIVE_TTL
        return ("denied", login), NEGATIVE_TTL
    except core.ToolError:
        raise Reject(502, "could not reach GitHub to check the token") from None


def verdict(token, who=""):
    key = hashlib.sha256(token.encode()).hexdigest()
    with LOCK:
        hit = CACHE.get(key)
        if hit and hit[0] > NOW():
            return hit[1]
        CACHE.pop(key, None)
        spend(key, who)
    found, ttl = resolve(token)
    with LOCK:
        if found[0] == "ok":
            KNOWN[key] = True
            while len(KNOWN) > CACHE_MAX:
                KNOWN.popitem(last=False)
        else:
            KNOWN.pop(key, None)
        CACHE[key] = (NOW() + ttl, found)
        while len(CACHE) > CACHE_MAX:
            CACHE.popitem(last=False)
    return found


def same_host(origin, host):
    try:
        return urllib.parse.urlsplit(origin).netloc.lower() == host.lower()
    except ValueError:
        return False


def client_ip(headers, remote_addr=None):
    name = os.environ.get("MCP_CLIENT_HEADER", "").strip()
    for raw, trusted in (((headers.get(name) or "") if name else "", True), (remote_addr or "", False)):
        try:
            addr = str(ipaddress.ip_address(str(raw).strip()))
        except ValueError:
            continue
        if trusted or core.is_public_ip(addr):
            return addr
    return ""


def is_director_ip(ip_str):
    if not ip_str:
        return False
    raw = os.environ.get("DIRECTOR_IPS", "")
    if not raw:
        return False
    try:
        addr = ipaddress.ip_address(ip_str)
    except ValueError:
        return False
    for entry in raw.split(","):
        item = entry.strip()
        if not item:
            continue
        try:
            if "/" in item:
                if addr in ipaddress.ip_network(item, strict=False):
                    return True
            elif addr == ipaddress.ip_address(item):
                return True
        except ValueError:
            continue
    return False


def drain(headers, rfile, cap, slots=None):
    """Read (a bounded part of) a body that was refused, so the client still gets the answer instead of a reset connection."""
    try:
        length = int(headers.get("Content-Length") or 0)
    except ValueError:
        return
    intake.discard(rfile, min(length, cap), slots)


def charge(login, cost):
    with LOCK:
        window(RATE.setdefault(login, collections.deque()), NOW(), RATE_WINDOW, RATE_CALLS, "requests", cost)
        if len(RATE) > CACHE_MAX:
            for name in [n for n, q in RATE.items() if not q or NOW() - q[-1] > RATE_WINDOW]:
                del RATE[name]


def challenge(headers):
    host = (headers.get("X-Forwarded-Host") or headers.get("Host") or "").split(",")[0].strip()
    proto = (headers.get("X-Forwarded-Proto") or "").split(",")[0].strip().lower()
    hostname = host.partition(":")[0].lower()
    if proto == "https" or (host and hostname not in ("127.0.0.1", "localhost", "::1")):
        meta = f"{mcp_oauth.origin_from_headers(headers)}/.well-known/oauth-protected-resource/review/mcp"
        return {"WWW-Authenticate": f'Bearer realm="pr-review", resource_metadata="{meta}"'}
    return CHALLENGE


def authenticate(headers):
    origin = headers.get("Origin")
    if origin is not None and not same_host(origin, headers.get("Host") or ""):
        raise Reject(403, "the Origin does not match the Host")
    match = BEARER_RE.fullmatch(headers.get("Authorization") or "")
    if not match or not TOKEN_RE.fullmatch(match.group(1)):
        raise Reject(401, "send your GitHub token as Authorization: Bearer <token>", challenge(headers))
    token = match.group(1)
    if token.startswith(mcp_agents.PREFIX):
        agent = mcp_agents.lookup(token)
        if agent is None:
            with LOCK:
                window(AGENT_CHECKS, NOW(), VALIDATION_WINDOW, VALIDATIONS, "wrong agent tokens")
            raise Reject(401, "this agent token is not valid (it may have been revoked or have expired)", challenge(headers))
        found = ("ok", "agent:" + agent[0], agent[1] == "owner")
    elif token.startswith(mcp_oauth.ACCESS_PREFIX):
        oauth_user = mcp_oauth.lookup_access_token(token)
        if oauth_user is None:
            raise Reject(401, "this OAuth access token is not valid or has expired", challenge(headers))
        found = ("ok", oauth_user[0], oauth_user[1])
    else:
        found = verdict(token, client(headers))
    if found[0] == "invalid":
        raise Reject(401, "GitHub did not accept this token", challenge(headers))
    if found[0] == "denied":
        raise Reject(403, "not allowed: this GitHub account is neither a dashboard owner nor an active member of the organisation (and of the MCP_TEAM team when one is set; the token needs the read:org scope)")
    raw_agent = (headers.get("X-Agent-Id") or headers.get("X-Agent-Name") or "").strip().lower()
    login = found[1]
    if raw_agent and AGENT_ID_RE.fullmatch(raw_agent) and not login.startswith("agent:"):
        login = f"{login}/{raw_agent}"
    charge(login, 1)
    linear_ok = token.startswith((mcp_agents.PREFIX, mcp_oauth.ACCESS_PREFIX)) or bool(os.environ.get("MCP_TEAM", "").strip())
    return server.Context(login, found[2], linear_ok, is_director_ip(client_ip(headers)))


def respond(ctx, headers, rfile):
    try:
        length = int(headers.get("Content-Length") or 0)
    except ValueError:
        raise Reject(400, "bad Content-Length") from None
    if length < 0:
        raise Reject(400, "bad Content-Length")
    if length > MAX_BODY:
        raise Reject(413, f"The request is too large: at most {MAX_BODY} bytes are accepted here.")
    try:
        message = json.loads(intake.read(rfile, length).decode("utf-8"))
    except intake.Slow:
        return 408, {}, {"error": "the body did not arrive in time"}
    except ValueError:
        return 400, {}, server.error(None, -32700, "parse error")
    if isinstance(message, list) and len(message) > 1:
        try:
            charge(ctx.login, min(len(message), server.MAX_BATCH) - 1)
        except Reject as exc:
            return exc.status, exc.headers, {"error": str(exc)}
    tok = core.CLIENT_IP.set(client_ip(headers))
    try:
        answer = server.dispatch(message, ctx)
    finally:
        core.CLIENT_IP.reset(tok)
    return (202, {}, None) if answer is None else (200, {}, answer)


def serve(command, headers, rfile):
    """(status, extra headers, JSON body or None) for one request that already carried the proxy secret."""
    if command != "POST":
        return 405, {"Allow": "POST"}, {"error": "use POST"}
    ctx = None
    try:
        ctx = authenticate(headers)
        return respond(ctx, headers, rfile)
    except Reject as exc:
        if ctx is None:
            drain(headers, rfile, MAX_BODY, intake.DRAIN_SLOTS)
        else:
            drain(headers, rfile, 1 << 20)
        return exc.status, exc.headers, {"error": str(exc)}
