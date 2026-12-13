"""OAuth 2.1 + PKCE + RFC 9728/8414 metadata for POST /review/mcp (Gemini Web & remote MCP clients)."""
import base64
import collections
import hashlib
import hmac
import html
import json
import os
import secrets
import threading
import time
import urllib.parse

import mcp_core as core

FILE = "mcp_oauth.json"
ACCESS_PREFIX = "prro_"
REFRESH_PREFIX = "prrr_"
CODE_TTL = 300
ACCESS_TTL = 86400
REFRESH_TTL = 30 * 86400
CHAIN_TTL = 90 * 86400
CSRF_TTL = 600
MAX_CLIENTS = 100
MAX_CODES = 200
MAX_TOKENS = 500
REG_LIMIT = 30
TOKEN_LIMIT = 60
RATE_WINDOW = 60
_RATE_LOCK = threading.Lock()
_REG_TIMES = collections.deque()
_TOK_TIMES = collections.deque()
LOOPBACK_HOSTS = ("localhost", "127.0.0.1", "::1")
KNOWN_CLIENT_HOSTS = ("claude.ai", "claude.com", "gemini.google.com")


def _rate_ok(queue, limit):
    now = time.monotonic()
    with _RATE_LOCK:
        while queue and now - queue[0] > RATE_WINDOW:
            queue.popleft()
        if len(queue) >= limit:
            return False
        queue.append(now)
        return True


def _now():
    return int(time.time())


def _digest(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _path():
    return core.host().DATA / FILE


def _empty():
    return {"clients": {}, "codes": {}, "tokens": {}, "refresh": {}, "csrf": {}}


def _load_unlocked():
    p = _path()
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return _empty()
    except (OSError, ValueError):
        return _empty()
    out = _empty()
    for k in out:
        if isinstance(data.get(k), dict):
            out[k] = data[k]
    return out


def _prune(data, now):
    for k in [k for k, v in data["codes"].items() if not isinstance(v, dict) or v.get("exp", 0) <= now]:
        del data["codes"][k]
    for k in [k for k, v in data["tokens"].items() if not isinstance(v, dict) or v.get("exp", 0) <= now]:
        del data["tokens"][k]
    for k in [k for k, v in data["refresh"].items() if not isinstance(v, dict) or v.get("exp", 0) <= now]:
        del data["refresh"][k]
    for k in [k for k, v in data["csrf"].items() if not isinstance(v, dict) or v.get("exp", 0) <= now]:
        del data["csrf"][k]


def _save_unlocked(data):
    p = _path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, separators=(",", ":")), encoding="utf-8")
    os.replace(tmp, p)


def _valid_redirect_uri(uri):
    if not isinstance(uri, str) or len(uri) > 1024 or any(c.isspace() for c in uri):
        return False
    try:
        parts = urllib.parse.urlsplit(uri)
        host = parts.hostname
    except ValueError:
        return False
    if not host or "%" in host or "@" in parts.netloc or parts.fragment:
        return False
    return parts.scheme == "https" or (parts.scheme == "http" and host in LOOPBACK_HOSTS)


def origin_from_headers(headers):
    host = (headers.get("X-Forwarded-Host") or headers.get("Host") or "").split(",")[0].strip()
    if not host:
        return "https://review.example.com"
    proto = (headers.get("X-Forwarded-Proto") or "").split(",")[0].strip().lower()
    if proto not in ("http", "https"):
        hostname = host.partition(":")[0].lower()
        proto = "http" if hostname in ("127.0.0.1", "localhost", "::1") else "https"
    return f"{proto}://{host}"


def protected_resource_metadata(headers):
    origin = origin_from_headers(headers)
    return {
        "resource": f"{origin}/review/mcp",
        "authorization_servers": [origin],
        "bearer_methods_supported": ["header"],
        "scopes_supported": ["mcp"],
    }


def authorization_server_metadata(headers):
    origin = origin_from_headers(headers)
    return {
        "issuer": origin,
        "authorization_endpoint": f"{origin}/review/oauth/authorize",
        "token_endpoint": f"{origin}/review/oauth/token",
        "registration_endpoint": f"{origin}/review/oauth/register",
        "response_types_supported": ["code"],
        "grant_types_supported": ["authorization_code", "refresh_token"],
        "code_challenge_methods_supported": ["S256"],
        "token_endpoint_auth_methods_supported": ["client_secret_post", "client_secret_basic", "none"],
        "scopes_supported": ["mcp"],
    }


def create_client(name="Gemini Web", redirect_uris=None, confidential=True, dynamic=False):
    uris = [u for u in (redirect_uris or []) if _valid_redirect_uri(u)]
    if dynamic and not uris:
        return None, "redirect_uris must contain at least one valid https:// or localhost URI"
    client_id = "prrc_" + secrets.token_urlsafe(18)
    client_secret = ("prrs_" + secrets.token_urlsafe(32)) if confidential else ""
    now = _now()
    with core.file_lock(_path()):
        data = _load_unlocked()
        _prune(data, now)
        if len(data["clients"]) >= MAX_CLIENTS:
            # Drop oldest dynamic client if at cap
            dyn = sorted(((v.get("created", 0), k) for k, v in data["clients"].items() if v.get("dynamic")), key=lambda x: x[0])
            if dyn:
                del data["clients"][dyn[0][1]]
            else:
                return None, "too many OAuth clients"
        data["clients"][client_id] = {
            "name": str(name or "MCP Client")[:80],
            "secret_hash": _digest(client_secret) if client_secret else "",
            "redirect_uris": uris,
            "dynamic": bool(dynamic),
            "created": now,
        }
        _save_unlocked(data)
    out = {
        "client_id": client_id,
        "client_name": str(name or "MCP Client")[:80],
        "redirect_uris": uris,
        "token_endpoint_auth_method": "client_secret_post" if client_secret else "none",
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
        "client_id_issued_at": now,
    }
    if client_secret:
        out["client_secret"] = client_secret
        out["client_secret_expires_at"] = 0
    return out, None


def list_clients():
    with core.file_lock(_path()):
        data = _load_unlocked()
        return [
            {
                "client_id": cid,
                "name": info.get("name", ""),
                "redirect_uris": info.get("redirect_uris", []),
                "dynamic": bool(info.get("dynamic")),
                "created": info.get("created", 0),
            }
            for cid, info in data["clients"].items()
        ]


def delete_client(client_id):
    with core.file_lock(_path()):
        data = _load_unlocked()
        if client_id not in data["clients"]:
            return False
        del data["clients"][client_id]
        for bucket in ("codes", "tokens", "refresh"):
            for k in [k for k, v in data[bucket].items() if isinstance(v, dict) and v.get("client_id") == client_id]:
                del data[bucket][k]
        _save_unlocked(data)
        return True


def register_dynamic(body):
    if not _rate_ok(_REG_TIMES, REG_LIMIT):
        return 429, {"error": "temporarily_unavailable", "error_description": "too many registrations; try again shortly"}
    if not isinstance(body, dict):
        return 400, {"error": "invalid_client_metadata", "error_description": "JSON object expected"}
    uris = body.get("redirect_uris")
    if not isinstance(uris, list) or not uris or not all(_valid_redirect_uri(u) for u in uris):
        return 400, {"error": "invalid_redirect_uri", "error_description": "valid redirect_uris required"}
    method = body.get("token_endpoint_auth_method", "client_secret_post")
    if method not in ("client_secret_post", "client_secret_basic", "none"):
        return 400, {"error": "invalid_client_metadata", "error_description": "unsupported token_endpoint_auth_method"}
    out, err = create_client(
        name=body.get("client_name") or "MCP Client",
        redirect_uris=uris,
        confidential=(method != "none"),
        dynamic=True,
    )
    if err:
        return 400, {"error": "invalid_client_metadata", "error_description": err}
    return 201, out


def _client_allows_redirect(client_info, redirect_uri):
    if not _valid_redirect_uri(redirect_uri):
        return False
    allowed = client_info.get("redirect_uris") or []
    if allowed:
        return redirect_uri in allowed
    # Static owner-created clients with empty redirect_uris allow any valid https/localhost callback.
    return True


def _validate_auth_params(params):
    client_id = (params.get("client_id") or "").strip()
    redirect_uri = (params.get("redirect_uri") or "").strip()
    response_type = (params.get("response_type") or "").strip()
    code_challenge = (params.get("code_challenge") or "").strip()
    code_challenge_method = (params.get("code_challenge_method") or "").strip()
    state = params.get("state") or ""
    scope = (params.get("scope") or "mcp").strip() or "mcp"
    resource = (params.get("resource") or "").strip()
    if response_type != "code":
        return None, "unsupported response_type (expected code)"
    if not code_challenge or code_challenge_method != "S256":
        return None, "PKCE S256 code_challenge is required"
    with core.file_lock(_path()):
        data = _load_unlocked()
        client_info = data["clients"].get(client_id)
    if not client_info:
        return None, "unknown client_id"
    if not _client_allows_redirect(client_info, redirect_uri):
        return None, "invalid redirect_uri for client"
    return {
        "client_id": client_id,
        "client_name": client_info.get("name") or client_id,
        "redirect_uri": redirect_uri,
        "code_challenge": code_challenge,
        "code_challenge_method": code_challenge_method,
        "state": state,
        "scope": scope,
        "resource": resource,
    }, None


def authorize_get(query_str, user):
    params = {k: v[0] for k, v in urllib.parse.parse_qs(query_str, keep_blank_values=True).items() if v}
    parsed, err = _validate_auth_params(params)
    if err:
        return 400, f"<!doctype html><html><body><h2>OAuth Error</h2><p>{html.escape(err)}</p></body></html>"
    csrf = secrets.token_urlsafe(24)
    now = _now()
    with core.file_lock(_path()):
        data = _load_unlocked()
        _prune(data, now)
        data["csrf"][_digest(csrf)] = {"user": user.lower(), "exp": now + CSRF_TTL}
        _save_unlocked(data)
    hidden = "\n".join(
        f'<input type="hidden" name="{html.escape(k)}" value="{html.escape(v)}">'
        for k, v in (
            ("client_id", parsed["client_id"]),
            ("redirect_uri", parsed["redirect_uri"]),
            ("response_type", "code"),
            ("code_challenge", parsed["code_challenge"]),
            ("code_challenge_method", parsed["code_challenge_method"]),
            ("state", parsed["state"]),
            ("scope", parsed["scope"]),
            ("resource", parsed["resource"]),
            ("csrf_token", csrf),
        )
    )
    redirect_host = urllib.parse.urlsplit(parsed["redirect_uri"]).hostname or ""
    known = redirect_host in LOOPBACK_HOSTS or any(redirect_host == h or redirect_host.endswith("." + h) for h in KNOWN_CLIENT_HOSTS)
    warning = "" if known else (f'<p class="warn"><strong>Warning:</strong> <code>{html.escape(redirect_host)}</code> is not a client this server knows. '
                                "The client chose this address and name itself. Continue only if you just started this connection yourself.</p>")
    page = f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Authorize MCP Access</title>
<style>
  body {{ font-family: system-ui, -apple-system, sans-serif; background: #0d1117; color: #e6edf3; display: flex; align-items: center; justify-content: center; min-height: 100vh; margin: 0; }}
  .card {{ background: #161b22; border: 1px solid #30363d; border-radius: 12px; padding: 28px; max-width: 440px; width: 92%; }}
  h1 {{ font-size: 1.25rem; margin: 0 0 12px; }}
  p {{ color: #8b949e; line-height: 1.5; margin: 0 0 16px; }}
  code {{ background: #0d1117; padding: 2px 6px; border-radius: 4px; color: #79c0ff; }}
  .warn {{ background: #3d1f1f; border: 1px solid #f85149; color: #ffa198; padding: 10px; border-radius: 8px; }}
  .actions {{ display: flex; gap: 10px; margin-top: 20px; }}
  button {{ flex: 1; padding: 10px 16px; border-radius: 8px; border: 0; font-size: 0.95rem; font-weight: 600; cursor: pointer; }}
  .allow {{ background: #238636; color: #fff; }}
  .deny {{ background: #21262d; color: #c9d1d9; border: 1px solid #30363d; }}
</style>
</head>
<body>
  <div class="card">
    <h1>Authorize MCP Access</h1>
    <p>Signed in as <code>{html.escape(user)}</code>.</p>
    <p><strong>{html.escape(parsed["client_name"])}</strong> is requesting MCP access to PR-Review-System.</p>
    <p>After you authorize, the sign-in code is sent to <code>{html.escape(redirect_host)}</code>.</p>
    {warning}
    <form method="POST" action="/review/oauth/authorize">
      {hidden}
      <div class="actions">
        <button type="submit" name="decision" value="deny" class="deny">Deny</button>
        <button type="submit" name="decision" value="allow" class="allow">Authorize &amp; Connect</button>
      </div>
    </form>
  </div>
</body>
</html>"""
    return 200, page


def authorize_post(raw_body, headers, user):
    try:
        form = urllib.parse.parse_qs(raw_body.decode("utf-8"), keep_blank_values=True)
    except UnicodeDecodeError:
        return 400, None, {"error": "invalid form body"}
    params = {k: v[0] for k, v in form.items() if v}
    parsed, err = _validate_auth_params(params)
    if err:
        return 400, None, {"error": err}
    csrf = params.get("csrf_token") or ""
    now = _now()
    with core.file_lock(_path()):
        data = _load_unlocked()
        _prune(data, now)
        csrf_rec = data["csrf"].get(_digest(csrf))
        if not csrf_rec or csrf_rec.get("user") != user.lower():
            _save_unlocked(data)
            return 403, None, {"error": "invalid or expired CSRF token"}
        if params.get("decision") == "deny":
            _save_unlocked(data)
            qs = urllib.parse.urlencode({k: v for k, v in (("error", "access_denied"), ("state", parsed["state"])) if v})
            sep = "&" if "?" in parsed["redirect_uri"] else "?"
            return 302, f"{parsed['redirect_uri']}{sep}{qs}", None
        code = "prrcd_" + secrets.token_urlsafe(32)
        if len(data["codes"]) >= MAX_CODES:
            oldest = min(data["codes"], key=lambda k: data["codes"][k].get("exp", 0))
            del data["codes"][oldest]
        pr = core.host()
        data["codes"][_digest(code)] = {
            "client_id": parsed["client_id"],
            "redirect_uri": parsed["redirect_uri"],
            "code_challenge": parsed["code_challenge"],
            "login": user.lower(),
            "owner": user.lower() in pr.SETTINGS_OWNERS,
            "scope": parsed["scope"],
            "exp": now + CODE_TTL,
        }
        _save_unlocked(data)
    q_items = [("code", code)]
    if parsed["state"]:
        q_items.append(("state", parsed["state"]))
    q_items.append(("iss", origin_from_headers(headers)))
    sep = "&" if "?" in parsed["redirect_uri"] else "?"
    return 302, f"{parsed['redirect_uri']}{sep}{urllib.parse.urlencode(q_items)}", None


def _extract_client_creds(headers, params):
    auth = headers.get("Authorization") or ""
    if auth.lower().startswith("basic "):
        try:
            raw = base64.b64decode(auth[6:].strip()).decode("utf-8")
            cid, _, csec = raw.partition(":")
            return urllib.parse.unquote_plus(cid), urllib.parse.unquote_plus(csec)
        except Exception:
            return "", ""
    return (params.get("client_id") or "").strip(), (params.get("client_secret") or "").strip()


def _pkce_ok(verifier, challenge):
    if not verifier or not challenge:
        return False
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    computed = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return hmac.compare_digest(computed, challenge)


def current_access(login):
    """(may still sign in, owner) for `login` from the allow-list and the settings owners as they are now."""
    pr = core.host()
    return pr.user_allowed(login), (login or "").lower() in pr.SETTINGS_OWNERS


def _issue_tokens_unlocked(data, client_id, login, owner, scope, now, born=None):
    access = ACCESS_PREFIX + secrets.token_urlsafe(32)
    refresh = REFRESH_PREFIX + secrets.token_urlsafe(32)
    while len(data["tokens"]) >= MAX_TOKENS:
        oldest = min(data["tokens"], key=lambda k: data["tokens"][k].get("exp", 0))
        del data["tokens"][oldest]
    while len(data["refresh"]) >= MAX_TOKENS:
        oldest = min(data["refresh"], key=lambda k: data["refresh"][k].get("exp", 0))
        del data["refresh"][oldest]
    data["tokens"][_digest(access)] = {
        "client_id": client_id,
        "login": login,
        "owner": bool(owner),
        "scope": scope,
        "born": born or now,
        "exp": now + ACCESS_TTL,
    }
    data["refresh"][_digest(refresh)] = {
        "client_id": client_id,
        "login": login,
        "owner": bool(owner),
        "scope": scope,
        "born": born or now,
        "exp": now + REFRESH_TTL,
    }
    return {
        "access_token": access,
        "token_type": "Bearer",
        "expires_in": ACCESS_TTL,
        "refresh_token": refresh,
        "scope": scope,
    }


def token_exchange(headers, raw_body):
    if not _rate_ok(_TOK_TIMES, TOKEN_LIMIT):
        return 429, {"error": "temporarily_unavailable", "error_description": "too many token requests; try again shortly"}
    ctype = (headers.get("Content-Type") or "").split(";")[0].strip().lower()
    try:
        text = raw_body.decode("utf-8")
    except UnicodeDecodeError:
        return 400, {"error": "invalid_request"}
    if ctype == "application/json":
        try:
            params = json.loads(text)
            if not isinstance(params, dict):
                return 400, {"error": "invalid_request"}
        except ValueError:
            return 400, {"error": "invalid_request"}
    else:
        params = {k: v[0] for k, v in urllib.parse.parse_qs(text, keep_blank_values=True).items() if v}
    grant_type = (params.get("grant_type") or "").strip()
    cid, csec = _extract_client_creds(headers, params)
    now = _now()
    with core.file_lock(_path()):
        data = _load_unlocked()
        _prune(data, now)
        client_info = data["clients"].get(cid)
        if not client_info:
            _save_unlocked(data)
            return 401, {"error": "invalid_client"}
        expected_hash = client_info.get("secret_hash") or ""
        if expected_hash and not hmac.compare_digest(_digest(csec), expected_hash):
            _save_unlocked(data)
            return 401, {"error": "invalid_client"}
        if grant_type == "authorization_code":
            code = (params.get("code") or "").strip()
            redirect_uri = (params.get("redirect_uri") or "").strip()
            verifier = (params.get("code_verifier") or "").strip()
            rec = data["codes"].pop(_digest(code), None)
            if not rec or rec.get("client_id") != cid or rec.get("redirect_uri") != redirect_uri:
                _save_unlocked(data)
                return 400, {"error": "invalid_grant"}
            if not _pkce_ok(verifier, rec.get("code_challenge")):
                _save_unlocked(data)
                return 400, {"error": "invalid_grant", "error_description": "PKCE verification failed"}
            payload = _issue_tokens_unlocked(data, cid, rec["login"], rec["owner"], rec.get("scope", "mcp"), now)
            _save_unlocked(data)
            return 200, payload
        if grant_type == "refresh_token":
            rtok = (params.get("refresh_token") or "").strip()
            rec = data["refresh"].pop(_digest(rtok), None)
            if not rec or rec.get("client_id") != cid:
                _save_unlocked(data)
                return 400, {"error": "invalid_grant"}
            born = rec.get("born") or rec["exp"] - REFRESH_TTL
            allowed, owner = current_access(rec["login"])
            if not allowed or now - born > CHAIN_TTL:
                _save_unlocked(data)
                return 400, {"error": "invalid_grant"}
            payload = _issue_tokens_unlocked(data, cid, rec["login"], owner, rec.get("scope", "mcp"), now, born)
            _save_unlocked(data)
            return 200, payload
        _save_unlocked(data)
        return 400, {"error": "unsupported_grant_type"}


def lookup_access_token(token):
    if not isinstance(token, str) or not token.startswith(ACCESS_PREFIX):
        return None
    now = _now()
    with core.file_lock(_path()):
        data = _load_unlocked()
        rec = data["tokens"].get(_digest(token))
        if not rec or rec.get("exp", 0) <= now:
            return None
        allowed, owner = current_access(rec["login"])
        return (rec["login"], owner) if allowed else None
