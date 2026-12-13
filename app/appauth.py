"""GitHub App authentication: the server calls GitHub as an installed GitHub App instead of with the owner's personal token.

On when secrets/github-app-id and secrets/github-app-key (the PEM private key) exist; without them api() uses secrets/github-token exactly as
before. secrets/github-app-installation-id is optional: when absent, the installation is found per repository owner with
GET /repos/{owner}/{repo}/installation (signed with the app's JWT) and remembered.

The JWT is signed in pure Python (RSA PKCS#1 v1.5 with SHA-256 through pow()), so no crypto library and no openssl process is needed and the key is never
written anywhere. pr_review sets PR to itself when it is loaded (it runs as __main__, so this module cannot import it).
"""
import base64
import calendar
import hashlib
import json
import re
import threading
import time
import urllib.error
import urllib.request

PR = None
API = "https://api.github.com"
LOCK = threading.RLock()
TOKENS = {}
INSTALLS = {}
APP = {}
SKEW = 300
JWT_BACK, JWT_LIFE = 60, 480
INSTALLED_SECONDS = 3600
NOT_INSTALLED_SECONDS = 600
SHA256_PREFIX = bytes.fromhex("3031300d060960864801650304020105000420")


class AppAuthError(OSError):
    """The app could not get a token. The message never holds the key, the JWT or a token."""


def enabled():
    return bool(PR.read_secret("github-app-id") and PR.read_secret("github-app-key"))


def identity():
    """A short non-secret label for the credentials in use: app:<id>, token or none."""
    if enabled():
        return "app:" + PR.read_secret("github-app-id")
    return "token" if PR.read_secret("github-token") else "none"


def b64url(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=")


def der(data, pos):
    tag, size, pos = data[pos], data[pos + 1], pos + 2
    if size & 0x80:
        count = size & 0x7F
        size, pos = int.from_bytes(data[pos:pos + count], "big"), pos + count
    return tag, data[pos:pos + size], pos + size


def der_items(data):
    items, pos = [], 0
    while pos < len(data):
        tag, body, pos = der(data, pos)
        items.append((tag, body))
    return items


def rsa_key(pem):
    """(modulus, private exponent) of an unencrypted PKCS#1 ("RSA PRIVATE KEY") or PKCS#8 ("PRIVATE KEY") PEM."""
    found = re.search(r"-----BEGIN ((?:RSA )?PRIVATE KEY)-----(.+?)-----END", pem, re.S)
    try:
        items = der_items(der_items(base64.b64decode("".join(found.group(2).split())))[0][1])
        if found.group(1) == "PRIVATE KEY":
            items = der_items(der_items(items[2][1])[0][1])
        return int.from_bytes(items[1][1], "big"), int.from_bytes(items[3][1], "big")
    except Exception:
        raise AppAuthError("github-app-key is not an unencrypted RSA private key in PEM form") from None


def jwt(now=None):
    """The app's JWT: RS256, issued 60 seconds in the past against clock drift, valid 8 minutes (GitHub allows at most 10)."""
    now = int(time.time() if now is None else now)
    head = b64url(json.dumps({"alg": "RS256", "typ": "JWT"}, separators=(",", ":")).encode())
    body = b64url(json.dumps({"iat": now - JWT_BACK, "exp": now + JWT_LIFE, "iss": PR.read_secret("github-app-id")}, separators=(",", ":")).encode())
    signing = head + b"." + body
    n, d = rsa_key(PR.read_secret("github-app-key"))
    size = (n.bit_length() + 7) // 8
    digest = SHA256_PREFIX + hashlib.sha256(signing).digest()
    block = b"\x00\x01" + b"\xff" * (size - len(digest) - 3) + b"\x00" + digest
    return (signing + b"." + b64url(pow(int.from_bytes(block, "big"), d, n).to_bytes(size, "big"))).decode()


def request(path, bearer, method="GET", payload=None):
    req = urllib.request.Request(API + path, method=method, data=json.dumps(payload).encode() if payload is not None else None,
                                 headers={"Authorization": "Bearer " + bearer, "Accept": "application/vnd.github+json",
                                          "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "pr-review-dashboard"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read())


def as_app(path, method="GET", payload=None):
    signed = jwt()
    try:
        return request(path, signed, method, payload)
    except urllib.error.HTTPError as exc:
        raise AppAuthError(f"GitHub App request {method} {path.split('?')[0]} failed: HTTP {exc.code}") from None
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise AppAuthError(f"GitHub App request {method} {path.split('?')[0]} failed: {type(exc).__name__}") from None


def target(path, payload):
    """The repository an API call is about (owner/name): from /repos/{owner}/{name}/..., from the GraphQL variables, else the first listed one."""
    found = re.match(r"/repos/([^/?#]+/[^/?#]+)", path)
    if found:
        return found.group(1)
    variables = (payload or {}).get("variables") or {} if isinstance(payload, dict) else {}
    if path == "/graphql" and variables.get("owner") and variables.get("name"):
        return f"{variables['owner']}/{variables['name']}"
    return PR.REPOS[0] if PR.REPOS else ""


def installation_id(repo, app_id=None):
    """The installation to use for the repository, or None when the app is not installed there."""
    app_id = app_id or PR.read_secret("github-app-id")
    if PR.read_secret("github-app-id") != app_id:
        raise AppAuthError("GitHub App configuration changed during the request")
    fixed = PR.read_secret("github-app-installation-id")
    if fixed and (not repo or {r.split("/")[0].lower() for r in PR.REPOS} <= {repo.split("/")[0].lower()}):
        return fixed
    with LOCK:
        cache_key = (app_id, (repo or "").lower())
        hit = INSTALLS.get(cache_key)
        if hit and hit[1] > time.time():
            return hit[0]
        try:
            found = str(as_app(f"/repos/{repo}/installation")["id"]) if repo else None
        except AppAuthError as exc:
            if "HTTP 404" not in str(exc):
                raise
            found = None
        if PR.read_secret("github-app-id") != app_id:
            raise AppAuthError("GitHub App configuration changed during the request")
        INSTALLS[cache_key] = (found, time.time() + (INSTALLED_SECONDS if found else NOT_INSTALLED_SECONDS))
        return found


def expiry(text):
    return calendar.timegm(time.strptime(text, "%Y-%m-%dT%H:%M:%SZ"))


def token(repo, app_id=None, expected_installation=None):
    """An installation token for the repository, cached until 5 minutes before it expires. None: no app configured, or it is not installed
    on the repository's owner, so the caller uses the personal token."""
    if app_id and PR.read_secret("github-app-id") != app_id:
        raise AppAuthError("GitHub App configuration changed during the request")
    if not enabled():
        return None
    app_id = app_id or PR.read_secret("github-app-id")
    iid = installation_id(repo, app_id)
    if expected_installation and iid != expected_installation:
        raise AppAuthError("GitHub App installation changed during the request")
    if not iid:
        return None
    with LOCK:
        cache_key = (app_id, iid)
        hit = TOKENS.get(cache_key)
        if hit and hit[1] - SKEW > time.time():
            return hit[0]
        out = as_app(f"/app/installations/{iid}/access_tokens", "POST", {})
        if PR.read_secret("github-app-id") != app_id:
            raise AppAuthError("GitHub App configuration changed during the request")
        try:
            TOKENS[cache_key] = (out["token"], expiry(out["expires_at"]))
        except (KeyError, TypeError, ValueError):
            raise AppAuthError("GitHub App token answer was not understood") from None
        return TOKENS[cache_key][0]


def read_token(repo):
    """A fresh token that can only read the contents of this one repository, for the remote review worker (never cached, never sent to GitHub by us).
    "" when the app is not in use."""
    iid = installation_id(repo) if enabled() else None
    if not iid:
        return ""
    out = as_app(f"/app/installations/{iid}/access_tokens", "POST", {"repositories": [repo.partition("/")[2]], "permissions": {"contents": "read"}})
    return out.get("token") or ""


def invalidate(value):
    """Forget an installation token GitHub refused. True when it was one of ours, so a retry would mint a new one."""
    with LOCK:
        gone = [k for k, (t, _) in TOKENS.items() if t == value]
        for k in gone:
            del TOKENS[k]
        return bool(gone)


def bot_login():
    """<app slug>[bot], the login that comments and statuses made with an installation token carry. GET /user does not work for those tokens."""
    with LOCK:
        app_id = PR.read_secret("github-app-id")
        if APP.get("id") != app_id or "slug" not in APP:
            slug = str(as_app("/app")["slug"])
            if PR.read_secret("github-app-id") != app_id or not enabled():
                raise AppAuthError("GitHub App configuration changed during the request")
            APP.update(id=app_id, slug=slug)
        return (APP["slug"] + "[bot]").lower()


def secret_values():
    key = PR.read_secret("github-app-key")
    body = "".join(re.sub(r"-----[A-Z ]+-----", "", key).split())
    lines = [line for line in key.splitlines() if len(line) >= 32 and "-----" not in line]
    with LOCK:
        return [key, body, *lines] + [t for t, _ in TOKENS.values()]


def status():
    """What the server authenticates as, for the self-check route and the startup line. Holds no secret."""
    out = {"identity": identity()}
    if not enabled():
        return out
    try:
        out["bot"] = bot_login()
        out["installations"] = {}
        for repo in PR.REPOS:
            owner = repo.partition("/")[0]
            if owner not in out["installations"]:
                out["installations"][owner] = installation_id(repo)
    except AppAuthError as exc:
        out["error"] = str(exc)
    return out


def describe():
    info = status()
    if not enabled():
        return "personal token" if info["identity"] == "token" else "none (no token and no app configured)"
    if "error" in info:
        return f"app {info['identity'][4:]} ({info['error']})"
    ids = sorted({str(i) for i in info["installations"].values() if i})
    missing = sorted(o for o, i in info["installations"].items() if not i)
    return f"app {info['bot'][:-5]} (installation {', '.join(ids) or 'none'})" + (f"; not installed on {', '.join(missing)}, those use the personal token" if missing else "")


def get_route(query):
    return 200, status()


ROUTES = {"/review/api/github-identity": get_route}
