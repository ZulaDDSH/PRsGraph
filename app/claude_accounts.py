"""Owner-only Claude account vault (/work/claude-accounts.json) for 1-click switching in #settings/providers.

Tokens are stored 0600 on disk and NEVER returned to the browser.
"""
import json
import os
import re
import secrets
import select
import struct
import subprocess
import tempfile
import threading
import time
from pathlib import Path

try:
    import fcntl
    import pty
    import termios
except ImportError:
    fcntl = pty = termios = None

PR = None
_LOCK = threading.Lock()
_OAUTH_LOCK = threading.Lock()
_OAUTH_SESSIONS = {}
DATA_FILE = None  # optional override for tests
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 _.-]{0,39}$")
MAX_ACCOUNTS = 12
ANSI_RE = re.compile(rb"\x1b\[[0-9;?]*[A-Za-z]|\x1b\][^\x07]*\x07")
URL_RE = re.compile(r"https://claude\.com/cai/oauth/authorize\?[^\s\"'<>]+")
TOK_RE = re.compile(r"sk-ant-oat[0-9A-Za-z_-]{60,}")


def _path():
    if DATA_FILE is not None:
        return Path(DATA_FILE)
    base = PR.DATA if (PR is not None and hasattr(PR, "DATA")) else Path(os.environ.get("DATA_DIR") or "/work")
    return base / "claude-accounts.json"


def _load_unlocked():
    p = _path()
    try:
        raw = json.loads(p.read_text(encoding="utf-8")) if p.is_file() else {}
    except (OSError, ValueError):
        raw = {}
    if not isinstance(raw, dict):
        raw = {}
    accts = raw.get("accounts") if isinstance(raw.get("accounts"), dict) else {}
    clean = {}
    for k, v in accts.items():
        if isinstance(v, dict) and str(v.get("token") or "").strip():
            clean[str(k)] = {
                "token": str(v["token"]).strip(),
                "added_at": int(v.get("added_at") or 0),
                "by": str(v.get("by") or "")[:40],
            }
    active = str(raw.get("active") or "")
    if active and active not in clean:
        active = ""
    return {"active": active, "disabled": bool(raw.get("disabled")), "accounts": clean}


def _save_unlocked(data):
    p = _path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".json.tmp")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, (json.dumps(data, indent=2) + "\n").encode("utf-8"))
    finally:
        os.close(fd)
    os.replace(tmp, p)
    try:
        os.chmod(p, 0o600)
    except OSError:
        pass


def active_token():
    """Return (handled: bool, token: str). If handled=True, overrides secrets/claude-oauth-token."""
    with _LOCK:
        d = _load_unlocked()
    if d["disabled"]:
        return True, ""
    if d["active"] and d["active"] in d["accounts"]:
        return True, d["accounts"][d["active"]]["token"]
    return False, ""


def all_tokens():
    """Return all stored tokens so errorlog can scrub them from any log output."""
    with _LOCK:
        d = _load_unlocked()
    return [v["token"] for v in d["accounts"].values() if v.get("token")]


def list_accounts():
    """Safe metadata-only listing for the owner UI (never includes raw tokens)."""
    with _LOCK:
        d = _load_unlocked()
    items = []
    for name, rec in sorted(d["accounts"].items(), key=lambda kv: (kv[0] != d["active"], kv[0].lower())):
        items.append({
            "name": name,
            "added_at": rec["added_at"],
            "by": rec["by"],
            "active": (not d["disabled"]) and (name == d["active"]),
        })
    return {"accounts": items, "active": "" if d["disabled"] else d["active"], "disabled": d["disabled"]}


def verify_token(token):
    """Test a Claude OAuth token live with Haiku before activating it."""
    tok = str(token or "").strip()
    if len(tok) < 40 or not tok.startswith("sk-ant-"):
        raise ValueError("Token must be a valid Claude token starting with sk-ant- (from `claude setup-token`).")
    if PR is None or not hasattr(PR, "CLAUDE"):
        return True
    env = dict(os.environ)
    env["CLAUDE_CODE_OAUTH_TOKEN"] = tok
    cmd = [PR.CLAUDE, "-p", "Reply with the single word ok", "--model", "haiku", "--max-turns", "1", "--tools", "", "--no-session-persistence", "--setting-sources", "user", "--strict-mcp-config", "--output-format", "stream-json", "--verbose"]
    try:
        with tempfile.TemporaryDirectory() as tmp:
            env["HOME"] = tmp
            res = subprocess.run(cmd, env=env, cwd=tmp, capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError(f"Could not verify token: {exc}") from None
    if res.returncode == 0 and getattr(PR, "usage", None):
        try:
            PR.usage.observe_stream(res.stdout, account="token:" + PR.usage.digest(tok))
        except Exception:
            pass
    reply = re.sub(r"[^a-z]+", "", (res.stdout or "").lower())
    if res.returncode != 0 or "ok" not in reply:
        detail = ((res.stderr or res.stdout or "").strip())[:220]
        raise ValueError(f"Token check failed: {detail or 'no response from Claude'}")
    return True


def _clear_caches():
    if PR is None:
        return
    try:
        import usage
        usage.CACHE.clear()
    except Exception:
        pass


def add_account(name, token, user="", skip_verify=False):
    nm = str(name or "").strip()
    if not NAME_RE.fullmatch(nm):
        raise ValueError("Account label must be 1-40 letters, numbers, spaces, hyphens, or dots.")
    tok = re.sub(r"\s+", "", str(token or ""))
    if not skip_verify:
        verify_token(tok)
    with _LOCK:
        d = _load_unlocked()
        if nm not in d["accounts"] and len(d["accounts"]) >= MAX_ACCOUNTS:
            raise ValueError(f"At most {MAX_ACCOUNTS} saved accounts; remove one first.")
        d["accounts"][nm] = {"token": tok, "added_at": int(time.time()), "by": str(user or "owner")[:40]}
        d["active"] = nm
        d["disabled"] = False
        _save_unlocked(d)
    _clear_caches()
    return list_accounts()


def switch_account(name):
    nm = str(name or "").strip()
    with _LOCK:
        d = _load_unlocked()
        if nm not in d["accounts"]:
            raise ValueError(f"No saved Claude account named '{nm}'.")
        d["active"] = nm
        d["disabled"] = False
        _save_unlocked(d)
    _clear_caches()
    return list_accounts()


def disable_active():
    with _LOCK:
        d = _load_unlocked()
        d["disabled"] = True
        _save_unlocked(d)
    _clear_caches()
    return list_accounts()


def remove_account(name):
    nm = str(name or "").strip()
    with _LOCK:
        d = _load_unlocked()
        if nm not in d["accounts"]:
            raise ValueError(f"No saved Claude account named '{nm}'.")
        del d["accounts"][nm]
        if d["active"] == nm:
            d["active"] = next(iter(d["accounts"]), "")
        _save_unlocked(d)
    _clear_caches()
    return list_accounts()


def _close_oauth(sid):
    s = _OAUTH_SESSIONS.pop(sid, None)
    if not s:
        return
    try:
        os.close(s["fd"])
    except OSError:
        pass
    try:
        s["proc"].terminate()
    except OSError:
        pass


def _reap_oauth():
    now = time.time()
    stale = [sid for sid, s in list(_OAUTH_SESSIONS.items()) if now - s["created"] > 300]
    for sid in stale:
        _close_oauth(sid)


def start_oauth(name=""):
    """Spawn `claude setup-token` in a wide PTY and return {session_id, auth_url}."""
    if pty is None or PR is None or not hasattr(PR, "CLAUDE"):
        raise ValueError("Interactive Claude sign-in is only supported on the Linux server.")
    master, slave = pty.openpty()
    try:
        if fcntl and termios:
            fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 40, 400, 0, 0))
        env = dict(os.environ)
        env.pop("CLAUDE_CODE_OAUTH_TOKEN", None)
        env["TERM"] = "xterm-256color"
        env["COLUMNS"] = "400"
        proc = subprocess.Popen(
            [PR.CLAUDE, "setup-token"],
            stdin=slave, stdout=slave, stderr=slave,
            cwd="/tmp", env=env, close_fds=True,
        )
    except Exception as exc:
        os.close(master)
        os.close(slave)
        raise ValueError(f"Could not start claude setup-token: {exc}") from None
    os.close(slave)

    buf = b""
    auth_url = ""
    deadline = time.time() + 15.0
    while time.time() < deadline:
        r, _, _ = select.select([master], [], [], 0.3)
        if not r:
            if proc.poll() is not None:
                break
            continue
        try:
            chunk = os.read(master, 8192)
        except OSError:
            break
        if not chunk:
            break
        buf += chunk
        text = ANSI_RE.sub(b"", buf).decode("utf-8", errors="ignore")
        m = URL_RE.search(text)
        if m:
            auth_url = m.group(0)
            if "Paste code" in text or "prompted" in text or len(auth_url) > 180:
                break
    if not auth_url:
        try:
            os.close(master)
        except OSError:
            pass
        try:
            proc.terminate()
        except OSError:
            pass
        raise ValueError("Timed out waiting for Claude sign-in URL.")

    sid = secrets.token_hex(12)
    with _OAUTH_LOCK:
        _reap_oauth()
        _OAUTH_SESSIONS[sid] = {"fd": master, "proc": proc, "name": str(name or "").strip(), "created": time.time()}
    return {"session_id": sid, "auth_url": auth_url}


def finish_oauth(session_id, code, name="", user=""):
    """Submit the pasted OAuth code to the live PTY, capture sk-ant-oat token, verify, and activate."""
    sid = str(session_id or "").strip()
    cd = re.sub(r"\s+", "", str(code or ""))
    if not sid or not cd:
        raise ValueError("session_id and code are required.")
    with _OAUTH_LOCK:
        sess = _OAUTH_SESSIONS.get(sid)
    if not sess:
        raise ValueError("Sign-in session expired. Click 'Sign in with Claude' to generate a fresh link.")
    nm = str(name or sess.get("name") or "").strip() or ("claude-" + time.strftime("%m%d-%H%M"))
    if not NAME_RE.fullmatch(nm):
        raise ValueError("Account label must be 1-40 letters, numbers, spaces, hyphens, or dots.")

    fd = sess["fd"]
    proc = sess["proc"]
    try:
        # Send code first, pause briefly so Ink exits paste mode, then send Enter (\r)
        os.write(fd, cd.encode("utf-8"))
        time.sleep(0.35)
        os.write(fd, b"\r")
        buf = b""
        tok = ""
        deadline = time.time() + 25.0
        while time.time() < deadline:
            r, _, _ = select.select([fd], [], [], 0.3)
            if not r:
                if proc.poll() is not None:
                    break
                continue
            try:
                chunk = os.read(fd, 8192)
            except OSError:
                break
            if not chunk:
                break
            buf += chunk
            clean = ANSI_RE.sub(b"", buf).decode("utf-8", errors="ignore")
            m = TOK_RE.search(clean)
            if m:
                tok = m.group(0)
                break
            if "error" in clean.lower() and ("invalid" in clean.lower() or "expired" in clean.lower()):
                break
    finally:
        with _OAUTH_LOCK:
            _close_oauth(sid)

    if not tok:
        raise ValueError("Could not capture Claude token from that code (it may have expired). Click 'Sign in with Claude' to try a fresh link.")
    return add_account(nm, tok, user=user, skip_verify=False)


def post_route(body):
    action = str((body or {}).get("action") or "list").strip().lower()
    user = str((body or {}).get("_user") or "owner")
    if action == "list":
        return 200, list_accounts()
    if action == "start_oauth":
        return 200, start_oauth(name=body.get("name") or "")
    if action == "finish_oauth":
        return 200, finish_oauth(body.get("session_id"), body.get("code"), name=body.get("name") or "", user=user)
    if action == "add":
        return 200, add_account(body.get("name"), body.get("token"), user=user, skip_verify=bool(body.get("skip_verify")))
    if action == "switch":
        return 200, switch_account(body.get("name"))
    if action == "disable":
        return 200, disable_active()
    if action == "remove":
        return 200, remove_account(body.get("name"))
    raise ValueError("action must be list, add, switch, disable, or remove")


POST_ROUTES = {"/review/api/claude-accounts": post_route}
