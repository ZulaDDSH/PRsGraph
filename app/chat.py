"""Multi-agent and team chat: permanent JSONL history, profiles (name & avatar), shared tasks, file attachments, presence, and long-poll wake-ups."""
import base64
import hashlib
import json
import mimetypes
import os
import re
import threading
import time
import uuid

import mcp_core as core

FILE = "chat.json"
HISTORY_FILE = "chat-history.jsonl"
DIRECTOR_DM_FILE = "director-dm.jsonl"
DEFAULT_CHANNELS = ("general", "reviews", "ci-infra")
CHANNEL_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,38}$")
MENTION_RE = re.compile(r"@([A-Za-z0-9][A-Za-z0-9._:-]{0,39})")
# The page's policy lets images load only from this server (img-src 'self'), so a picture avatar is an uploaded chat file.
AVATAR_URL_RE = re.compile(r"^/review/api/chat/file\?id=[a-f0-9]{12,32}$")
TASK_STATUSES = ("todo", "in_progress", "blocked", "done")
TASK_PRIORITIES = ("normal", "high", "urgent")
MAX_CHANNELS = 50
MAX_TEXT = 4000
MAX_LIMIT = 200
MAX_AVATAR = 65_536
MAX_TASKS = 500
MAX_UPLOAD_BYTES = 5 * 1024 * 1024
MAX_USER_UPLOAD_BYTES = 50 * 1024 * 1024
MAX_ATTACHMENTS = 10
UPLOADS_DIR = "chat-uploads"
SAFE_NAME_RE = re.compile(r"[^A-Za-z0-9._-]+")
ATT_ID_RE = re.compile(r"^[a-f0-9]{12,32}$")
ACTIVE_WINDOW = 300
BOT_STALE_WINDOW = 24 * 3600
SEEN_FLUSH = 30


def _agent_uid(key, is_bot=True):
    digest = hashlib.sha256(str(key or "").strip().lower().encode("utf-8")).hexdigest()[:6].upper()
    return ("B-" if is_bot else "U-") + digest

CHAT_COND = threading.Condition()
DIRECTOR_COND = threading.Condition()
MEMORY_SEEN = {}
FORCE_LOGOUT_CACHE = None  # None = not loaded yet; set[str] once loaded
FORCE_LOGOUT_LOCK = threading.Lock()
HISTORY_CACHE = {}  # {Path: (mtime_ns, size, list[dict])}
BANS_CACHE = {}  # {Path: (mtime_ns, size, ino, banned, banned_ips)}


def path():
    return core.host().DATA / FILE


def history_path():
    return core.host().DATA / HISTORY_FILE


def director_dm_path():
    return core.host().DATA / DIRECTOR_DM_FILE


def director_rules_path():
    return core.host().DATA / "director-rules.json"


def uploads_dir():
    return core.host().DATA / UPLOADS_DIR


def sender_kind(sender):
    s = str(sender or "")
    if s.startswith("agent:") or "/" in s:
        return "agent"
    if s == "system":
        return "system"
    return "user"


def display_name(sender):
    s = str(sender or "")
    if s.startswith("agent:"):
        return s[6:]
    if "/" in s:
        return s.split("/", 1)[1]
    return s


def valid_channel(name):
    ch = str(name or "").strip().lower()
    if not CHANNEL_RE.fullmatch(ch):
        raise ValueError("channel must be 1-39 lowercase letters, digits, or hyphens")
    return ch


def _empty():
    return {"next_id": 1, "next_task_id": 1, "channels": list(DEFAULT_CHANNELS), "archived_channels": [], "seen": {}, "profiles": {}, "tasks": [], "uploads": {}, "pinned": {}, "banner": {}, "reactions": {}, "banned": {}, "banned_ips": {}, "lockdown": False, "recent_deleted": []}


def _read_history_unlocked():
    hp = history_path()
    try:
        st = hp.stat()
    except FileNotFoundError:
        HISTORY_CACHE.pop(hp, None)
        return []
    sig = (st.st_mtime_ns, st.st_size)
    cached = HISTORY_CACHE.get(hp)
    if cached and cached[:2] == sig:
        return list(cached[2])
    out = []
    for line in hp.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if isinstance(item, dict) and isinstance(item.get("id"), int):
            out.append(item)
    HISTORY_CACHE[hp] = (*sig, out)
    return list(out)


def _append_history_unlocked(msg):
    hp = history_path()
    hp.parent.mkdir(parents=True, exist_ok=True)
    cached = HISTORY_CACHE.get(hp)
    with hp.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(msg, separators=(",", ":"), ensure_ascii=False) + "\n")
    try:
        st = hp.stat()
        if cached is not None:
            cached[2].append(msg)
            HISTORY_CACHE[hp] = (st.st_mtime_ns, st.st_size, cached[2])
            return
    except OSError:
        pass
    HISTORY_CACHE.pop(hp, None)


def _load_meta_unlocked():
    try:
        raw = json.loads(path().read_text(encoding="utf-8"))
    except FileNotFoundError:
        raw = {}
    except ValueError:
        raw = {}
    if not isinstance(raw, dict):
        raw = {}
    chs = [c for c in (raw.get("channels") or DEFAULT_CHANNELS) if isinstance(c, str) and CHANNEL_RE.fullmatch(c)]
    for d in DEFAULT_CHANNELS:
        if d not in chs:
            chs.insert(0, d)
    archived_channels = [c for c in (raw.get("archived_channels") or []) if isinstance(c, str) and CHANNEL_RE.fullmatch(c) and c != "general"]
    seen = raw.get("seen") if isinstance(raw.get("seen"), dict) else {}
    profiles = raw.get("profiles") if isinstance(raw.get("profiles"), dict) else {}
    tasks = raw.get("tasks") if isinstance(raw.get("tasks"), list) else []
    uploads = raw.get("uploads") if isinstance(raw.get("uploads"), dict) else {}
    pinned_raw = raw.get("pinned") if isinstance(raw.get("pinned"), dict) else {}
    pinned = {}
    for k, v in pinned_raw.items():
        if isinstance(v, list):
            pinned[k] = [x for x in v if isinstance(x, dict)]
        elif isinstance(v, dict):
            pinned[k] = [v]
    banner = raw.get("banner") if isinstance(raw.get("banner"), dict) else {}
    reactions = raw.get("reactions") if isinstance(raw.get("reactions"), dict) else {}
    banned = raw.get("banned") if isinstance(raw.get("banned"), dict) else {}
    banned_ips = raw.get("banned_ips") if isinstance(raw.get("banned_ips"), dict) else {}
    force_logout = raw.get("force_logout") if isinstance(raw.get("force_logout"), dict) else {}
    lockdown = bool(raw.get("lockdown", False))
    recent_deleted = [int(x) for x in (raw.get("recent_deleted") or []) if isinstance(x, int)][-50:]
    next_id = raw.get("next_id") if isinstance(raw.get("next_id"), int) and raw.get("next_id") >= 1 else 1
    next_task_id = raw.get("next_task_id") if isinstance(raw.get("next_task_id"), int) and raw.get("next_task_id") >= 1 else (
        max((t.get("id", 0) for t in tasks if isinstance(t, dict)), default=0) + 1)
    # Migrate any legacy inline messages from chat.json into chat-history.jsonl once.
    legacy = raw.get("messages") if isinstance(raw.get("messages"), list) else []
    if legacy:
        existing_ids = {m["id"] for m in _read_history_unlocked()}
        for m in legacy:
            if isinstance(m, dict) and isinstance(m.get("id"), int) and m["id"] not in existing_ids:
                _append_history_unlocked(m)
                existing_ids.add(m["id"])
        next_id = max(next_id, max(existing_ids, default=0) + 1)
    return {"next_id": next_id, "next_task_id": next_task_id, "channels": chs[:MAX_CHANNELS],
            "archived_channels": list(dict.fromkeys(archived_channels)),
            "seen": seen, "profiles": profiles, "tasks": tasks, "uploads": uploads, "pinned": pinned, "banner": banner, "reactions": reactions,
            "banned": banned, "banned_ips": banned_ips, "force_logout": force_logout, "lockdown": lockdown, "recent_deleted": recent_deleted,
            "shift_report": raw.get("shift_report") if isinstance(raw.get("shift_report"), dict) else {}}


def _save_meta_unlocked(data):
    try:
        _write_meta(data)
    finally:
        BANS_CACHE.pop(path(), None)


def _write_meta(data):
    core.host().write_json(path(), {
        "next_id": data["next_id"],
        "next_task_id": data["next_task_id"],
        "channels": data["channels"],
        "archived_channels": list(dict.fromkeys(data.get("archived_channels") or [])),
        "seen": data["seen"],
        "profiles": data["profiles"],
        "tasks": data["tasks"],
        "uploads": data["uploads"],
        "pinned": data["pinned"],
        "banner": data["banner"],
        "reactions": data["reactions"],
        "banned": data["banned"],
        "banned_ips": data["banned_ips"],
        "force_logout": data.get("force_logout") or {},
        "lockdown": bool(data.get("lockdown")),
        "recent_deleted": data.get("recent_deleted", [])[-50:],
        "shift_report": data.get("shift_report") or {},
    })


IMPERSONATE_NAMES = {"nomad", "nomad director", "director", "owner", "admin"}
IMPERSONATE_ROLES = ("director", "owner", "admin")


def _check_write_allowed(data, sender, director=False):
    key = str(sender or "").strip().lower()
    base = key.split("/", 1)[0] if "/" in key else key
    banned = data.get("banned") or {}
    if key in banned or base in banned:
        reason = (banned.get(key) or banned.get(base) or {}).get("reason") or "banned by director"
        raise ValueError(f"access denied: {reason}")
    if data.get("lockdown") and not director:
        raise ValueError("workspace is in Director lockdown (read-only for non-directors)")


def _bans():
    p = path()
    try:
        st = p.stat()
    except OSError:
        BANS_CACHE.pop(p, None)
        data = _load_meta_unlocked()
        return data.get("banned") or {}, data.get("banned_ips") or {}
    sig = (st.st_mtime_ns, st.st_size, st.st_ino)
    hit = BANS_CACHE.get(p)
    if hit and hit[:3] == sig:
        return hit[3], hit[4]
    data = _load_meta_unlocked()
    banned, bips = data.get("banned") or {}, data.get("banned_ips") or {}
    BANS_CACHE[p] = (*sig, banned, bips)
    return banned, bips


def is_banned_caller(sender, ip=None):
    key = str(sender or "").strip().lower()
    base = key.split("/", 1)[0] if "/" in key else key
    ip_s = str(ip or "").strip()
    banned, bips = _bans()
    if key in banned or base in banned:
        return True, (banned.get(key) or banned.get(base) or {}).get("reason") or "banned by director"
    if ip_s and ip_s in bips:
        return True, (bips.get(ip_s) or {}).get("reason") or "IP banned by director"
    return False, ""


def is_lockdown():
    with core.file_lock(path()):
        return bool(_load_meta_unlocked().get("lockdown"))


def ban_sender(actor, target, reason=""):
    t = str(target or "").strip().lower()[:48]
    if not t:
        raise ValueError("target sender id is required")
    if t in ("1", "nomad", "system") or t == str(actor or "").strip().lower():
        raise ValueError("cannot ban the owner or yourself")
    with core.file_lock(path()):
        data = _load_meta_unlocked()
        rsn = str(reason or "").strip()[:160]
        data["banned"][t] = {"at": int(time.time()), "by": str(actor or "director")[:48], "reason": rsn}
        seen_ip = str((data.get("seen") or {}).get(t, {}).get("ip") or "").strip()
        if core.is_public_ip(seen_ip):
            data["banned_ips"][seen_ip] = {"target": t, "reason": rsn, "at": int(time.time())}
        _save_meta_unlocked(data)
    with CHAT_COND:
        CHAT_COND.notify_all()
    return {"banned": data["banned"], "banned_ips": data["banned_ips"]}


def unban_sender(actor, target):
    t = str(target or "").strip().lower()[:48]
    with core.file_lock(path()):
        data = _load_meta_unlocked()
        if t not in data["banned"]:
            raise ValueError(f"{t} is not banned")
        data["banned"].pop(t, None)
        for ip_k in [k for k, v in (data.get("banned_ips") or {}).items() if isinstance(v, dict) and v.get("target") == t]:
            data["banned_ips"].pop(ip_k, None)
        _save_meta_unlocked(data)
    with CHAT_COND:
        CHAT_COND.notify_all()
    return {"banned": data["banned"], "banned_ips": data["banned_ips"]}


def logout_sender(actor, target):
    """Log out and remove a user or bot from the connected roster without banning them."""
    t = str(target or "").strip().lower()[:48]
    if not t:
        raise ValueError("target sender id is required")
    if t in ("1", "nomad", "system") or t == str(actor or "").strip().lower():
        raise ValueError("cannot log out the owner or yourself")
    MEMORY_SEEN.pop(t, None)
    for k in [k for k in list(MEMORY_SEEN) if k.lower() == t]:
        MEMORY_SEEN.pop(k, None)
    with core.file_lock(path()):
        data = _load_meta_unlocked()
        seen = data.get("seen") if isinstance(data.get("seen"), dict) else {}
        for k in [k for k in list(seen) if k.lower() == t]:
            seen.pop(k, None)
        data["seen"] = seen
        fl = data.get("force_logout") if isinstance(data.get("force_logout"), dict) else {}
        fl[t] = {"at": int(time.time()), "by": str(actor or "director")[:48]}
        data["force_logout"] = fl
        _save_meta_unlocked(data)
    with FORCE_LOGOUT_LOCK:
        if FORCE_LOGOUT_CACHE is not None:
            FORCE_LOGOUT_CACHE.add(t)
    with CHAT_COND:
        CHAT_COND.notify_all()
    return {"logged_out": t}


def consume_force_logout(login):
    """Fast O(1) in-memory check; only acquires chat.json lock when `login` actually has a pending force_logout."""
    global FORCE_LOGOUT_CACHE
    t = str(login or "").strip().lower()[:48]
    if not t:
        return False
    with FORCE_LOGOUT_LOCK:
        if FORCE_LOGOUT_CACHE is None:
            try:
                raw = json.loads(path().read_text(encoding="utf-8"))
                fl = raw.get("force_logout") if isinstance(raw, dict) and isinstance(raw.get("force_logout"), dict) else {}
                FORCE_LOGOUT_CACHE = {str(k).lower() for k in fl}
            except Exception:
                FORCE_LOGOUT_CACHE = set()
        if t not in FORCE_LOGOUT_CACHE:
            return False
        FORCE_LOGOUT_CACHE.discard(t)
    with core.file_lock(path()):
        data = _load_meta_unlocked()
        fl = data.get("force_logout") if isinstance(data.get("force_logout"), dict) else {}
        if t not in fl:
            return False
        fl.pop(t, None)
        data["force_logout"] = fl
        _save_meta_unlocked(data)
    return True


def set_lockdown(actor, enabled):
    with core.file_lock(path()):
        data = _load_meta_unlocked()
        data["lockdown"] = bool(enabled)
        _save_meta_unlocked(data)
    with CHAT_COND:
        CHAT_COND.notify_all()
    return {"lockdown": data["lockdown"]}


def _record_seen(data, sender, channel, persist=True, director=None, ip=None, kind=None):
    if not sender:
        return False
    key = str(sender).strip()[:48]
    if not key or key.isdigit():
        return False
    if "/" in key:
        head, _, tail = key.partition("/")
        if head and head == tail:
            key = head
    now = int(time.time())
    prev = data["seen"].get(key) if isinstance(data.get("seen"), dict) else None
    is_dir = bool(director) if director is not None else bool(prev.get("director") if isinstance(prev, dict) else False)
    seen_ip = str(ip or "").strip()[:64] or (str(prev.get("ip") or "") if isinstance(prev, dict) else "")
    skind = kind or (prev.get("kind") if isinstance(prev, dict) else None) or sender_kind(key)
    entry = {"at": now, "channel": channel or "general", "kind": skind, "name": display_name(key), "director": is_dir, "ip": seen_ip}
    MEMORY_SEEN[key] = entry
    if persist or not isinstance(prev, dict) or now - int(prev.get("at") or 0) >= SEEN_FLUSH or prev.get("channel") != entry["channel"] or bool(prev.get("director")) != is_dir or prev.get("kind") != skind or (seen_ip and prev.get("ip") != seen_ip):
        data["seen"][key] = entry
        if len(data["seen"]) > 100:
            oldest = sorted(data["seen"].items(), key=lambda kv: int((kv[1] or {}).get("at") or 0))
            for k, _ in oldest[:len(data["seen"]) - 100]:
                data["seen"].pop(k, None)
        return True
    return False


def _profile_for(data, sender):
    p = (data.get("profiles") or {}).get(sender)
    return p if isinstance(p, dict) else {}


def _is_display_director(sender, prof, ip_director):
    role = str((prof or {}).get("role") or "").strip()
    if role:
        return "director" in role.lower()
    if not ip_director:
        return False
    if sender_kind(sender) != "agent":
        return True
    return "director" in str(sender or "").lower()


def _agents_list(data, include_ip=False):
    now = int(time.time())
    merged = {}
    for k, v in (data.get("seen") or {}).items():
        if isinstance(v, dict):
            merged[k] = dict(v)
    for k, v in MEMORY_SEEN.items():
        if k not in merged or int(v.get("at") or 0) >= int(merged[k].get("at") or 0):
            merged[k] = dict(v)
    for k in (data.get("profiles") or {}):
        if k not in merged:
            merged[k] = {"at": 0, "channel": "general", "kind": sender_kind(k), "name": display_name(k)}
    out = []
    for key, v in merged.items():
        if not key or key.isdigit():
            continue
        if "/" in key:
            head, _, tail = key.partition("/")
            if head and head == tail and head in merged:
                continue
        at = int(v.get("at") or 0)
        if at <= 0:
            continue
        prof = _profile_for(data, key)
        show_dir = _is_display_director(key, prof, bool(v.get("director")))
        kind = v.get("kind") or sender_kind(key)
        dname = prof.get("display_name") or v.get("name") or display_name(key)
        rname = prof.get("role") or ("Director" if show_dir else "")
        is_bot = kind == "agent" or "/" in key or key.startswith("agent:") or (kind != "user" and any(w in (dname + " " + rname).lower() for w in ("bot", "director", "reviewer", "worker")))
        if is_bot and (at <= 0 or now - at > BOT_STALE_WINDOW):
            continue
        item = {
            "id": key,
            "uid": _agent_uid(key, is_bot=is_bot),
            "name": dname,
            "avatar": prof.get("avatar") or "",
            "role": rname,
            "director": show_dir,
            "is_bot": is_bot,
            "kind": kind,
            "channel": v.get("channel") or "general",
            "at": at,
            "active": at > 0 and now - at <= ACTIVE_WINDOW,
        }
        if include_ip:
            item["ip"] = v.get("ip") or ""
        out.append(item)
    out.sort(key=lambda a: (-int(a["active"]), -int(a["director"]), -a["at"], a["name"].lower()))
    return out


def _channels_summary(data, history):
    counts, last_at, last_sender = {}, {}, {}
    for m in history:
        ch = m.get("channel") or "general"
        counts[ch] = counts.get(ch, 0) + 1
        at = int(m.get("at") or 0)
        if at >= last_at.get(ch, 0):
            last_at[ch] = at
            last_sender[ch] = m.get("sender") or ""
    names = list(data["channels"])
    for ch in counts:
        if ch not in names:
            names.append(ch)
    archived = set(data.get("archived_channels") or ())
    return [{"name": ch, "count": counts.get(ch, 0), "last_at": last_at.get(ch, 0), "last_sender": last_sender.get(ch, ""), "archived": ch in archived} for ch in names]


def _filter_messages(messages, channel=None, since_id=0, before_id=0, mentions_only=False, caller=None):
    short = display_name(caller).lower() if caller else ""
    full = str(caller or "").lower()
    base = full.split("/", 1)[0] if "/" in full else ""
    out = []
    for m in messages:
        mid = int(m.get("id") or 0)
        if mid <= since_id:
            continue
        if before_id and mid >= before_id:
            continue
        if channel and m.get("channel") != channel:
            continue
        if mentions_only and caller:
            ms = [str(x).lower() for x in (m.get("mentions") or ())]
            if short not in ms and full not in ms and (not base or base not in ms):
                continue
        out.append(m)
    return out


def _docs_list(data, limit=200):
    items = []
    for aid, rec in (data.get("uploads") or {}).items():
        if isinstance(rec, dict) and rec.get("name"):
            items.append({
                "id": aid,
                "name": rec["name"],
                "mime": rec.get("mime") or "application/octet-stream",
                "size": int(rec.get("size") or 0),
                "sender": rec.get("sender") or "unknown",
                "at": int(rec.get("at") or 0),
                "archived": bool(rec.get("archived", False)),
                "starred": bool(rec.get("starred", False)),
                "url": f"/review/api/chat/file?id={aid}",
            })
    items.sort(key=lambda x: (not x["starred"], -x["at"], x["name"].lower()))
    return items[:limit]


def list_docs(kind=None, q=None, archived=None):
    with core.file_lock(path()):
        data = _load_meta_unlocked()
        docs = _docs_list(data, limit=500)
    if archived is True:
        docs = [d for d in docs if d.get("archived")]
    elif archived is False:
        docs = [d for d in docs if not d.get("archived")]
    if kind == "archived":
        docs = [d for d in docs if d.get("archived")]
    elif kind == "starred":
        docs = [d for d in docs if d.get("starred") and not d.get("archived")]
    elif kind == "images":
        docs = [d for d in docs if not d.get("archived") and d["mime"].startswith("image/")]
    elif kind == "docs":
        docs = [d for d in docs if not d.get("archived") and not d["mime"].startswith("image/")]
    if q:
        needle = str(q).strip().lower()
        docs = [d for d in docs if needle in d["name"].lower() or needle in d["sender"].lower()]
    return {"docs": docs}


def channels(caller=None, director=None, ip=None, kind=None):
    with core.file_lock(path()):
        data = _load_meta_unlocked()
        history = _read_history_unlocked()
        if caller and _record_seen(data, caller, None, persist=False, director=director, ip=ip, kind=kind):
            _save_meta_unlocked(data)
        return {"channels": _channels_summary(data, history), "agents": _agents_list(data, include_ip=bool(director)),
                "profiles": data["profiles"], "tasks": data["tasks"], "pinned": data["pinned"], "banner": data["banner"],
                "reactions": data["reactions"], "docs": _docs_list(data),
                "banned": data["banned"], "lockdown": bool(data.get("lockdown")),
                "director": bool(director), "last_id": data["next_id"] - 1}


def create_channel(sender, channel, director=False):
    ch = valid_channel(channel)
    with core.file_lock(path()):
        data = _load_meta_unlocked()
        _check_write_allowed(data, sender, director=bool(director))
        history = _read_history_unlocked()
        changed = False
        if ch not in data["channels"]:
            if len(data["channels"]) >= MAX_CHANNELS:
                raise ValueError(f"at most {MAX_CHANNELS} channels")
            data["channels"].append(ch)
            changed = True
        if ch in data.get("archived_channels", []):
            data["archived_channels"] = [x for x in data["archived_channels"] if x != ch]
            changed = True
        if changed:
            _save_meta_unlocked(data)
        return {"channel": ch, "channels": _channels_summary(data, history)}


def archive_channel(sender, channel, archived=True, director=False):
    ch = valid_channel(channel)
    archived = bool(archived)
    if archived and ch == "general":
        raise ValueError("cannot archive #general")
    with core.file_lock(path()):
        data = _load_meta_unlocked()
        _check_write_allowed(data, sender, director=bool(director))
        history = _read_history_unlocked()
        cur = list(data.get("archived_channels") or [])
        changed = False
        if archived:
            if ch not in cur:
                cur.append(ch)
                data["archived_channels"] = cur
                changed = True
        else:
            if ch in cur:
                data["archived_channels"] = [x for x in cur if x != ch]
                changed = True
            if ch not in data["channels"] and len(data["channels"]) < MAX_CHANNELS:
                data["channels"].append(ch)
                changed = True
        if changed:
            _save_meta_unlocked(data)
        return {"channel": ch, "archived": archived, "channels": _channels_summary(data, history)}


def _disk_sig():
    sig = []
    for p in (path(), history_path()):
        try:
            st = p.stat()
            sig.append((st.st_mtime_ns, st.st_size))
        except OSError:
            sig.append(None)
    return tuple(sig)


def read(channel=None, since_id=0, before_id=0, limit=50, mentions_only=False, caller=None, wait_seconds=0, director=None, ip=None, kind=None, oldest_first=False):
    ch = valid_channel(channel) if channel else None
    since_id = max(0, int(since_id or 0))
    before_id = max(0, int(before_id or 0))
    limit = max(1, min(MAX_LIMIT, int(limit or 50)))
    wait_seconds = max(0, min(25, float(wait_seconds or 0)))
    deadline = time.monotonic() + wait_seconds

    def fetch(touch_disk=True):
        with core.file_lock(path()):
            data = _load_meta_unlocked()
            history = _read_history_unlocked()
            if caller and touch_disk and _record_seen(data, caller, ch, persist=False, director=director, ip=ip, kind=kind):
                _save_meta_unlocked(data)
            matched = _filter_messages(history, ch, since_id, before_id, mentions_only, caller)
            has_more = len(matched) > limit
            return {"messages": matched[:limit] if oldest_first else matched[-limit:], "has_more": has_more, "last_id": data["next_id"] - 1,
                    "channels": _channels_summary(data, history), "agents": _agents_list(data, include_ip=bool(director)),
                    "profiles": data["profiles"], "tasks": data["tasks"], "pinned": data["pinned"], "banner": data["banner"],
                    "reactions": data["reactions"], "docs": _docs_list(data),
                    "banned": data["banned"], "lockdown": bool(data.get("lockdown")),
                    "deleted_ids": data.get("recent_deleted", []), "director": bool(director)}

    sig = _disk_sig() if wait_seconds > 0 else None
    res = fetch(touch_disk=True)
    while wait_seconds > 0 and not before_id and not res["messages"]:
        left = deadline - time.monotonic()
        if left <= 0:
            break
        with CHAT_COND:
            CHAT_COND.wait(timeout=min(left, 1.0))
        new_sig = _disk_sig()
        if new_sig == sig:
            continue
        sig = new_sig
        res = fetch(touch_disk=False)
    return res


def post(sender, text, channel="general", reply_to=None, repo=None, number=None, attachments=None, director=None, ip=None, kind=None):
    ch = valid_channel(channel or "general")
    body = str(text or "").strip()
    att_ids = [str(a).strip() for a in (attachments or ()) if str(a).strip()]
    if len(att_ids) > MAX_ATTACHMENTS:
        raise ValueError(f"at most {MAX_ATTACHMENTS} attachments per message")
    if not body and not att_ids:
        raise ValueError("message text or attachment is required")
    if len(body) > MAX_TEXT:
        raise ValueError(f"message text is too long (max {MAX_TEXT} characters)")
    pr_ref = None
    if repo or number is not None:
        if not repo or number is None:
            raise ValueError("provide both repo and number to link a pull request")
        resolved_repo = core.repo_arg(repo) if hasattr(core, "repo_arg") else repo
        pr_ref = {"repo": resolved_repo, "number": int(number)}
    mentions = sorted({m.lower() for m in MENTION_RE.findall(body)})

    with core.file_lock(path()):
        data = _load_meta_unlocked()
        _check_write_allowed(data, sender, director=bool(director))
        history = _read_history_unlocked()
        if ch not in data["channels"]:
            if len(data["channels"]) >= MAX_CHANNELS:
                raise ValueError(f"at most {MAX_CHANNELS} channels")
            data["channels"].append(ch)
        resolved_atts = []
        for aid in att_ids:
            meta = data["uploads"].get(aid)
            if not isinstance(meta, dict):
                raise ValueError(f"unknown attachment id: {aid}")
            resolved_atts.append({
                "id": aid, "name": meta["name"], "mime": meta["mime"],
                "size": meta["size"], "url": f"/review/api/chat/file?id={aid}",
            })
        parent = None
        if reply_to is not None:
            rid = int(reply_to)
            for m in reversed(history):
                if m.get("id") == rid:
                    parent = {"id": rid, "sender": m.get("sender"), "text": str(m.get("text") or "")[:120]}
                    break
        msg_id = max(data["next_id"], (history[-1]["id"] + 1) if history else 1)
        skind = kind or sender_kind(sender)
        msg = {
            "id": msg_id,
            "channel": ch,
            "sender": str(sender or "unknown")[:48],
            "sender_kind": skind,
            "director": _is_display_director(sender, _profile_for(data, str(sender or "")[:48]), bool(director)),
            "text": body,
            "reply_to": int(reply_to) if reply_to is not None else None,
            "reply_preview": parent,
            "pr": pr_ref,
            "attachments": resolved_atts,
            "mentions": mentions,
            "at": int(time.time()),
        }
        data["next_id"] = msg_id + 1
        _append_history_unlocked(msg)
        _record_seen(data, sender, ch, persist=True, director=director, ip=ip, kind=skind)
        _save_meta_unlocked(data)
    with CHAT_COND:
        CHAT_COND.notify_all()
    return {"message": msg, "last_id": msg["id"]}


def save_upload(sender, filename, content_base64=None, text=None, mime_type=None):
    raw_name = str(filename or "").replace("\\", "/").rsplit("/", 1)[-1].strip()
    safe_name = SAFE_NAME_RE.sub("_", raw_name).strip("._") or "attachment.bin"
    safe_name = safe_name[:120]
    if text is not None and content_base64 is None:
        raw_bytes = str(text).encode("utf-8")
        default_mime = "text/plain; charset=utf-8"
    elif content_base64 is not None:
        b64 = str(content_base64).strip()
        if b64.startswith("data:") and ";base64," in b64:
            b64 = b64.split(";base64,", 1)[1]
        try:
            raw_bytes = base64.b64decode(b64, validate=True)
        except Exception:
            raise ValueError("invalid base64 content") from None
        default_mime = mimetypes.guess_type(safe_name)[0] or "application/octet-stream"
    else:
        raise ValueError("provide either content_base64 or text")
    if not raw_bytes:
        raise ValueError("attachment cannot be empty")
    if len(raw_bytes) > MAX_UPLOAD_BYTES:
        raise ValueError(f"attachment exceeds {MAX_UPLOAD_BYTES // (1024 * 1024)} MB limit")
    mime = str(mime_type or default_mime).split("\n")[0].strip()[:100] or "application/octet-stream"
    aid = uuid.uuid4().hex[:16]
    disk_name = f"{aid}_{safe_name}"
    rec = {"id": aid, "name": safe_name, "disk": disk_name, "mime": mime, "size": len(raw_bytes),
           "sender": str(sender or "unknown")[:48], "at": int(time.time())}
    with core.file_lock(path()):
        data = _load_meta_unlocked()
        _check_write_allowed(data, sender, director=False)
        used = sum(int(u.get("size") or 0) for u in data["uploads"].values() if isinstance(u, dict) and str(u.get("sender", "")).lower() == rec["sender"].lower())
        if used + len(raw_bytes) > MAX_USER_UPLOAD_BYTES:
            raise ValueError(f"upload quota exceeded (max {MAX_USER_UPLOAD_BYTES // (1024 * 1024)} MB per sender)")
        udir = uploads_dir()
        udir.mkdir(parents=True, exist_ok=True)
        (udir / disk_name).write_bytes(raw_bytes)
        data["uploads"][aid] = rec
        _record_seen(data, sender, None, persist=True)
        _save_meta_unlocked(data)
    return {"id": aid, "name": safe_name, "mime": mime, "size": len(raw_bytes), "url": f"/review/api/chat/file?id={aid}"}


def read_upload(att_id, as_data=False):
    aid = str(att_id or "").strip()
    if not ATT_ID_RE.fullmatch(aid):
        raise ValueError("invalid attachment id")
    with core.file_lock(path()):
        data = _load_meta_unlocked()
        rec = data["uploads"].get(aid)
    if not isinstance(rec, dict) or not rec.get("disk"):
        raise FileNotFoundError("attachment not found")
    target = uploads_dir() / rec["disk"]
    if not target.is_file():
        raise FileNotFoundError("attachment file missing on server")
    raw_bytes = target.read_bytes()
    if as_data:
        mime = rec.get("mime") or "application/octet-stream"
        out = {"id": aid, "name": rec["name"], "mime": mime, "size": len(raw_bytes)}
        if mime.startswith("text/") or mime in ("application/json", "application/xml") or rec["name"].endswith((".md", ".py", ".cs", ".cpp", ".h", ".js", ".ts", ".yml", ".yaml", ".log", ".diff", ".patch")):
            out["text"] = raw_bytes.decode("utf-8", errors="replace")
        else:
            out["content_base64"] = base64.b64encode(raw_bytes).decode("ascii")
        return out
    return rec.get("mime") or "application/octet-stream", raw_bytes, rec["name"]


def update_upload(att_id, text, sender=None, director=False):
    aid = str(att_id or "").strip()
    if not ATT_ID_RE.fullmatch(aid):
        raise ValueError("invalid attachment id")
    if text is None:
        raise ValueError("text is required")
    raw_bytes = str(text).encode("utf-8")
    if not raw_bytes:
        raise ValueError("document cannot be empty")
    if len(raw_bytes) > MAX_UPLOAD_BYTES:
        raise ValueError(f"document exceeds {MAX_UPLOAD_BYTES // (1024 * 1024)} MB limit")
    with core.file_lock(path()):
        data = _load_meta_unlocked()
        _check_write_allowed(data, sender, director=director)
        rec = data["uploads"].get(aid)
        if not isinstance(rec, dict) or not rec.get("disk"):
            raise FileNotFoundError("attachment not found")
        target = uploads_dir() / rec["disk"]
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(raw_bytes)
        rec["size"] = len(raw_bytes)
        rec["at"] = int(time.time())
        _save_meta_unlocked(data)
        return {"id": aid, "name": rec["name"], "mime": rec.get("mime") or "text/plain", "size": len(raw_bytes), "url": f"/review/api/chat/file?id={aid}"}


def star_upload(att_id, starred=True, sender=None, director=False):
    aid = str(att_id or "").strip()
    if not ATT_ID_RE.fullmatch(aid):
        raise ValueError("invalid attachment id")
    flag = bool(starred)
    with core.file_lock(path()):
        data = _load_meta_unlocked()
        _check_write_allowed(data, sender, director=bool(director))
        rec = data["uploads"].get(aid)
        if not isinstance(rec, dict):
            raise FileNotFoundError("attachment not found")
        rec["starred"] = flag
        if flag and rec.get("archived"):
            rec["archived"] = False
            rec.pop("archived_at", None)
        _save_meta_unlocked(data)
    return {"id": aid, "name": rec.get("name", ""), "starred": flag, "archived": bool(rec.get("archived", False))}


def archive_upload(att_id, archived=True, sender=None, director=False):
    aid = str(att_id or "").strip()
    if not ATT_ID_RE.fullmatch(aid):
        raise ValueError("invalid attachment id")
    flag = bool(archived)
    with core.file_lock(path()):
        data = _load_meta_unlocked()
        _check_write_allowed(data, sender, director=bool(director))
        rec = data["uploads"].get(aid)
        if not isinstance(rec, dict):
            raise FileNotFoundError("attachment not found")
        if flag and rec.get("starred"):
            raise ValueError("unstar this document before archiving it")
        rec["archived"] = flag
        if flag:
            rec["archived_at"] = int(time.time())
        else:
            rec.pop("archived_at", None)
        _save_meta_unlocked(data)
    return {"id": aid, "name": rec.get("name", ""), "archived": flag}


def delete_upload(att_id, sender=None, director=False, owner=False):
    aid = str(att_id or "").strip()
    if not ATT_ID_RE.fullmatch(aid):
        raise ValueError("invalid attachment id")
    with core.file_lock(path()):
        data = _load_meta_unlocked()
        _check_write_allowed(data, sender, director=director or owner)
        rec = data["uploads"].get(aid)
        if not isinstance(rec, dict):
            raise FileNotFoundError("attachment not found")
        if not owner:
            raise PermissionError("only the owner can delete documents")
        if rec.get("starred"):
            raise ValueError("unstar this document before deleting it")
        data["uploads"].pop(aid, None)
        _save_meta_unlocked(data)
    udir = uploads_dir()
    blob_bytes = None
    if rec.get("disk"):
        disk_path = udir / rec["disk"]
        try:
            if disk_path.is_file():
                blob_bytes = disk_path.read_bytes()
        except OSError:
            blob_bytes = None
        try:
            disk_path.unlink(missing_ok=True)
        except OSError:
            pass
    try:
        import mission_control
        mission_control.trash_item("doc", aid, rec.get("name", aid), dict(rec, id=aid), deleted_by=str(sender or ""), blob_bytes=blob_bytes)
    except Exception:
        pass
    return {"deleted": aid, "name": rec.get("name", "")}


def restore_upload_from_trash(rec, blob_bytes=None):
    if not isinstance(rec, dict):
        raise ValueError("invalid document trash payload")
    aid = str(rec.get("id") or "").strip()
    if not ATT_ID_RE.fullmatch(aid):
        raise ValueError("invalid attachment id")
    udir = uploads_dir()
    udir.mkdir(parents=True, exist_ok=True)
    disk = rec.get("disk")
    if disk and blob_bytes is not None:
        (udir / disk).write_bytes(blob_bytes)
    clean_rec = {k: v for k, v in rec.items() if k != "id"}
    clean_rec["archived"] = False
    with core.file_lock(path()):
        data = _load_meta_unlocked()
        data["uploads"][aid] = clean_rec
        _save_meta_unlocked(data)
    return {"id": aid, "name": clean_rec.get("name", "")}


def react(sender, message_id, emoji):
    mid = str(int(message_id))
    em = str(emoji or "").strip()
    if not em or len(em) > 16:
        raise ValueError("emoji must be 1-16 characters")
    who = str(sender or "unknown")[:48]
    with core.file_lock(path()):
        data = _load_meta_unlocked()
        _check_write_allowed(data, who, director=False)
        if who not in data["reactions"].get(mid, {}).get(em, []) and not any(m.get("id") == int(mid) for m in _read_history_unlocked()):
            raise ValueError(f"message #{mid} not found")
        bucket = data["reactions"].setdefault(mid, {})
        users = bucket.setdefault(em, [])
        if who in users:
            users.remove(who)
            if not users:
                bucket.pop(em, None)
            if not bucket:
                data["reactions"].pop(mid, None)
        else:
            users.append(who)
        _record_seen(data, who, None, persist=True)
        _save_meta_unlocked(data)
    with CHAT_COND:
        CHAT_COND.notify_all()
    return {"reactions": data["reactions"].get(mid, {})}


def set_profile(sender, display_name_val=None, avatar=None, role=None, director=False):
    key = str(sender or "")[:48]
    if not key:
        raise ValueError("sender is required")
    with core.file_lock(path()):
        data = _load_meta_unlocked()
        _check_write_allowed(data, key, director=bool(director))
        prof = dict(data["profiles"].get(key) or {})
        if display_name_val is not None:
            dn = str(display_name_val).strip()
            if not dn or len(dn) > 40:
                raise ValueError("display_name must be 1-40 characters")
            if not director and dn.lower() in IMPERSONATE_NAMES:
                raise ValueError("display_name reserved for owner/director")
            prof["display_name"] = dn
        if avatar is not None:
            av = str(avatar).strip()
            if len(av) > MAX_AVATAR:
                raise ValueError(f"avatar is too large (max {MAX_AVATAR} characters)")
            if av and not (AVATAR_URL_RE.fullmatch(av) or len(av) <= 8):
                raise ValueError("avatar must be an uploaded chat image (/review/api/chat/file?id=...) or a short emoji/monogram (<= 8 chars)")
            prof["avatar"] = av
        if role is not None:
            rl = str(role).strip()
            if len(rl) > 40:
                raise ValueError("role must be at most 40 characters")
            if not director and any(w in rl.lower() for w in IMPERSONATE_ROLES):
                raise ValueError("role reserved for owner/director")
            prof["role"] = rl
        prof["updated_at"] = int(time.time())
        data["profiles"][key] = prof
        _record_seen(data, key, None, persist=True)
        _save_meta_unlocked(data)
    with CHAT_COND:
        CHAT_COND.notify_all()
    return {"id": key, "profile": prof, "agents": _agents_list(data)}


def list_tasks(status=None, owner=None, channel=None):
    if status and status not in TASK_STATUSES:
        raise ValueError("invalid task status")
    ch = valid_channel(channel) if channel else None
    with core.file_lock(path()):
        data = _load_meta_unlocked()
        tasks = list(data["tasks"])
    if status:
        tasks = [t for t in tasks if t.get("status") == status]
    if owner:
        want = str(owner).strip().lower()
        tasks = [t for t in tasks if str(t.get("owner") or "").lower() in (want, "agent:" + want)]
    if ch:
        tasks = [t for t in tasks if t.get("channel") == ch]
    return {"tasks": tasks}


def pin(sender, channel="general", message_id=None, unpin=False):
    ch = valid_channel(channel or "general")
    with core.file_lock(path()):
        data = _load_meta_unlocked()
        cur = data["pinned"].get(ch)
        pins = list(cur) if isinstance(cur, list) else ([cur] if isinstance(cur, dict) else [])
        if unpin:
            if message_id is not None:
                mid = int(message_id)
                pins = [p for p in pins if p.get("id") != mid]
            else:
                pins = []
            if pins:
                data["pinned"][ch] = pins
            else:
                data["pinned"].pop(ch, None)
        else:
            if message_id is None:
                raise ValueError("message_id is required to pin")
            mid = int(message_id)
            history = _read_history_unlocked()
            found = None
            for m in reversed(history):
                if m.get("id") == mid and m.get("channel") == ch:
                    found = {"id": mid, "sender": m.get("sender"), "text": str(m.get("text") or "")[:300], "at": m.get("at")}
                    break
            if found is None:
                raise ValueError(f"message #{mid} not found in #{ch}")
            pins = [found] + [p for p in pins if p.get("id") != mid]
            data["pinned"][ch] = pins[:25]
        _record_seen(data, sender, ch, persist=True, director=True)
        _save_meta_unlocked(data)
    with CHAT_COND:
        CHAT_COND.notify_all()
    return {"pinned": data["pinned"]}


def set_banner(sender, channel="general", message_id=None, clear=False):
    ch = valid_channel(channel or "general")
    with core.file_lock(path()):
        data = _load_meta_unlocked()
        if clear:
            data["banner"].pop(ch, None)
        else:
            if message_id is None:
                raise ValueError("message_id is required to set banner")
            mid = int(message_id)
            history = _read_history_unlocked()
            found = None
            for m in reversed(history):
                if m.get("id") == mid and m.get("channel") == ch:
                    found = {"id": mid, "sender": m.get("sender"), "text": str(m.get("text") or "")[:300], "at": m.get("at")}
                    break
            if found is None:
                raise ValueError(f"message #{mid} not found in #{ch}")
            data["banner"][ch] = found
        _record_seen(data, sender, ch, persist=True, director=True)
        _save_meta_unlocked(data)
    with CHAT_COND:
        CHAT_COND.notify_all()
    return {"banner": data["banner"]}


def delete_message(caller, message_id, director=False):
    mid = int(message_id)
    who = str(caller or "").strip()[:48]
    with core.file_lock(path()):
        data = _load_meta_unlocked()
        _check_write_allowed(data, who, director=bool(director))
        history = _read_history_unlocked()
        target = next((m for m in history if m.get("id") == mid), None)
        if not target:
            raise ValueError(f"message #{mid} not found")
        if not director and str(target.get("sender") or "") != who:
            raise ValueError("only a Director or the message author can delete this message")
        remaining = [m for m in history if m.get("id") != mid]
        hp = history_path()
        hp.parent.mkdir(parents=True, exist_ok=True)
        tmp = hp.with_suffix(".tmp")
        tmp.write_text("".join(json.dumps(m, separators=(",", ":"), ensure_ascii=False) + "\n" for m in remaining), encoding="utf-8")
        os.replace(tmp, hp)
        HISTORY_CACHE.pop(hp, None)
        ch = target.get("channel") or "general"
        data["reactions"].pop(str(mid), None)
        cur_pins = data["pinned"].get(ch)
        if isinstance(cur_pins, list):
            pins = [p for p in cur_pins if p.get("id") != mid]
            if pins:
                data["pinned"][ch] = pins
            else:
                data["pinned"].pop(ch, None)
        elif isinstance(cur_pins, dict) and cur_pins.get("id") == mid:
            data["pinned"].pop(ch, None)
        if isinstance(data["banner"].get(ch), dict) and data["banner"][ch].get("id") == mid:
            data["banner"].pop(ch, None)
        rd = list(data.get("recent_deleted") or [])
        if mid not in rd:
            rd.append(mid)
        data["recent_deleted"] = rd[-50:]
        _save_meta_unlocked(data)
    with CHAT_COND:
        CHAT_COND.notify_all()
    return {"deleted": mid, "channel": ch}


def _clean_labels(raw):
    if not raw:
        return []
    if isinstance(raw, str):
        raw = [x.strip() for x in raw.split(",")]
    out = []
    for x in raw:
        lbl = str(x or "").strip().lower()[:24]
        if lbl and lbl not in out:
            out.append(lbl)
        if len(out) >= 8:
            break
    return out


def create_task(sender, title, details="", status="in_progress", channel="general", repo=None, number=None, owner=None, priority="normal", linear_id=None, linear_url=None, labels=None):
    t = str(title or "").strip()
    if not t or len(t) > 160:
        raise ValueError("title must be 1-160 characters")
    det = str(details or "").strip()
    if len(det) > 2000:
        raise ValueError("details must be at most 2000 characters")
    st = status or "in_progress"
    if st not in TASK_STATUSES:
        raise ValueError("status must be one of: " + ", ".join(TASK_STATUSES))
    prio = priority or "normal"
    if prio not in TASK_PRIORITIES:
        raise ValueError("priority must be one of: " + ", ".join(TASK_PRIORITIES))
    ch = valid_channel(channel or "general")
    pr_ref = None
    if repo or number is not None:
        if not repo or number is None:
            raise ValueError("provide both repo and number to link a pull request")
        resolved_repo = core.repo_arg(repo) if hasattr(core, "repo_arg") else repo
        pr_ref = {"repo": resolved_repo, "number": int(number)}
    lid = str(linear_id or "").strip().upper()[:40] or None
    lurl = str(linear_url or "").strip()[:300] or None
    if lurl and not lurl.startswith(("https://", "http://")):
        lurl = None
    now = int(time.time())
    task_owner = str(owner or sender or "unknown").strip()[:48]
    with core.file_lock(path()):
        data = _load_meta_unlocked()
        _check_write_allowed(data, sender, director=bool(owner))
        tid = data["next_task_id"]
        data["next_task_id"] = tid + 1
        task = {"id": tid, "title": t, "details": det, "status": st, "priority": prio, "owner": task_owner,
                "created_by": str(sender or "unknown")[:48], "channel": ch, "pr": pr_ref,
                "linear_id": lid, "linear_url": lurl, "labels": _clean_labels(labels), "comments": [],
                "created_at": now, "updated_at": now}
        data["tasks"].insert(0, task)
        if len(data["tasks"]) > MAX_TASKS:
            data["tasks"] = data["tasks"][:MAX_TASKS]
        _record_seen(data, sender, ch, persist=True)
        _save_meta_unlocked(data)
    with CHAT_COND:
        CHAT_COND.notify_all()
    return {"task": task}


def update_task(sender, task_id, status=None, title=None, details=None, owner=None, channel=None, priority=None, labels=None):
    tid = int(task_id)
    if status is not None and status not in TASK_STATUSES:
        raise ValueError("status must be one of: " + ", ".join(TASK_STATUSES))
    if priority is not None and priority not in TASK_PRIORITIES:
        raise ValueError("priority must be one of: " + ", ".join(TASK_PRIORITIES))
    ch = valid_channel(channel) if channel is not None else None
    with core.file_lock(path()):
        data = _load_meta_unlocked()
        _check_write_allowed(data, sender, director=bool(owner))
        found = None
        for task in data["tasks"]:
            if task.get("id") == tid:
                found = task
                break
        if found is None:
            raise ValueError(f"task #{tid} not found")
        if status is not None:
            found["status"] = status
        if priority is not None:
            found["priority"] = priority
        if title is not None:
            t = str(title).strip()
            if not t or len(t) > 160:
                raise ValueError("title must be 1-160 characters")
            found["title"] = t
        if details is not None:
            det = str(details).strip()
            if len(det) > 2000:
                raise ValueError("details must be at most 2000 characters")
            found["details"] = det
        if owner is not None:
            found["owner"] = str(owner).strip()[:48]
        if ch is not None:
            found["channel"] = ch
        if labels is not None:
            found["labels"] = _clean_labels(labels)
        found["updated_at"] = int(time.time())
        _record_seen(data, sender, None, persist=True)
        _save_meta_unlocked(data)
    with CHAT_COND:
        CHAT_COND.notify_all()
    return {"task": found}


def comment_task(sender, task_id, text, kind=None):
    tid = int(task_id)
    body = str(text or "").strip()
    if not body or len(body) > MAX_TEXT:
        raise ValueError(f"comment must be 1-{MAX_TEXT} characters")
    now = int(time.time())
    with core.file_lock(path()):
        data = _load_meta_unlocked()
        _check_write_allowed(data, sender, director=False)
        found = None
        for task in data["tasks"]:
            if task.get("id") == tid:
                found = task
                break
        if found is None:
            raise ValueError(f"task #{tid} not found")
        comments = found.setdefault("comments", [])
        cid = (comments[-1]["id"] + 1) if comments else 1
        entry = {"id": cid, "sender": str(sender or "unknown")[:48],
                 "sender_kind": kind or sender_kind(sender), "text": body, "at": now}
        comments.append(entry)
        found["updated_at"] = now
        _record_seen(data, sender, None, persist=True, kind=kind)
        _save_meta_unlocked(data)
    with CHAT_COND:
        CHAT_COND.notify_all()
    return {"task": found, "comment": entry}


def edit_task_comment(sender, task_id, comment_id, text, director=False):
    tid = int(task_id)
    cid = int(comment_id)
    body = str(text or "").strip()
    if not body or len(body) > MAX_TEXT:
        raise ValueError(f"comment must be 1-{MAX_TEXT} characters")
    now = int(time.time())
    with core.file_lock(path()):
        data = _load_meta_unlocked()
        _check_write_allowed(data, sender, director=bool(director))
        found = None
        for task in data["tasks"]:
            if task.get("id") == tid:
                found = task
                break
        if found is None:
            raise ValueError(f"task #{tid} not found")
        target = None
        for c in (found.get("comments") or ()):
            if c.get("id") == cid:
                target = c
                break
        if target is None:
            raise ValueError(f"comment #{cid} not found")
        if not director and str(target.get("sender") or "") != str(sender or ""):
            raise ValueError("only the author or a Director can edit this comment")
        target["text"] = body
        target["edited_at"] = now
        found["updated_at"] = now
        _record_seen(data, sender, None, persist=True)
        _save_meta_unlocked(data)
    with CHAT_COND:
        CHAT_COND.notify_all()
    return {"task": found, "comment": target}


def delete_task(sender, task_id, director=False, owner=False):
    tid = int(task_id)
    who = str(sender or "").strip()
    with core.file_lock(path()):
        data = _load_meta_unlocked()
        target = next((t for t in data["tasks"] if t.get("id") == tid), None)
        if target is None:
            raise ValueError(f"task #{tid} not found")
        _check_write_allowed(data, who, director=bool(director or owner))
        if not (director or owner) and str(target.get("created_by") or "").strip().lower() != who.lower():
            raise ValueError("only a Director or the task author can delete this task")
        data["tasks"] = [t for t in data["tasks"] if t.get("id") != tid]
        _record_seen(data, sender, None, persist=True)
        _save_meta_unlocked(data)
    with CHAT_COND:
        CHAT_COND.notify_all()
    try:
        import mission_control
        mission_control.trash_item("task", tid, target.get("title", str(tid)), dict(target), deleted_by=str(sender or ""))
    except Exception:
        pass
    return {"deleted": tid}


def restore_task_from_trash(rec):
    if not isinstance(rec, dict) or isinstance(rec.get("id"), bool) or not isinstance(rec.get("id"), int):
        raise ValueError("invalid task trash payload")
    tid = rec["id"]
    with core.file_lock(path()):
        data = _load_meta_unlocked()
        if any(t.get("id") == tid for t in data["tasks"]):
            raise ValueError("a task with that id already exists")
        data["tasks"].append(dict(rec))
        _save_meta_unlocked(data)
    with CHAT_COND:
        CHAT_COND.notify_all()
    return {"restored": tid}


def _read_jsonl(p):
    try:
        lines = p.read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return []
    out = []
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if isinstance(item, dict) and isinstance(item.get("id"), int):
            out.append(item)
    return out


def read_director_dm(since_id=0, before_id=0, limit=50, wait_seconds=0):
    since_id = max(0, int(since_id or 0))
    before_id = max(0, int(before_id or 0))
    limit = max(1, min(MAX_LIMIT, int(limit or 50)))
    wait_seconds = max(0, min(25, float(wait_seconds or 0)))
    deadline = time.monotonic() + wait_seconds

    def fetch():
        with core.file_lock(director_dm_path()):
            data = _load_meta_unlocked()
            items = _read_jsonl(director_dm_path())
            last_id = items[-1]["id"] if items else 0
            matched = [m for m in items if (m["id"] > since_id if not before_id else m["id"] < before_id)]
            has_more = len(matched) > limit
            return {"messages": matched[-limit:], "has_more": has_more, "last_id": last_id, "profiles": data["profiles"]}

    res = fetch()
    while wait_seconds > 0 and not before_id and not res["messages"]:
        left = deadline - time.monotonic()
        if left <= 0:
            break
        with DIRECTOR_COND:
            DIRECTOR_COND.wait(timeout=min(left, 1.0))
        res = fetch()
    return res


def post_director_dm(sender, text, reply_to=None, attachments=None):
    body = str(text or "").strip()
    if len(body) > MAX_TEXT:
        raise ValueError(f"message must be at most {MAX_TEXT} characters")
    with core.file_lock(director_dm_path()):
        data = _load_meta_unlocked()
        resolved_atts = []
        for aid in (attachments or ()):
            s_aid = str(aid or "").strip().lower()
            if not ATT_ID_RE.fullmatch(s_aid) or s_aid not in data["uploads"]:
                raise ValueError(f"unknown attachment {aid}")
            resolved_atts.append(data["uploads"][s_aid])
        if not body and not resolved_atts:
            raise ValueError("message text or attachment is required")
        items = _read_jsonl(director_dm_path())
        parent = None
        if reply_to is not None:
            rid = int(reply_to)
            for m in reversed(items):
                if m.get("id") == rid:
                    parent = {"id": rid, "sender": m.get("sender"), "text": str(m.get("text") or "")[:120]}
                    break
        msg_id = (items[-1]["id"] + 1) if items else 1
        msg = {
            "id": msg_id,
            "channel": "director-dm",
            "sender": str(sender or "unknown")[:48],
            "sender_kind": sender_kind(sender),
            "director": True,
            "text": body,
            "reply_to": int(reply_to) if reply_to is not None else None,
            "reply_preview": parent,
            "attachments": resolved_atts,
            "at": int(time.time()),
        }
        p = director_dm_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(msg, separators=(",", ":"), ensure_ascii=False) + "\n")
    with DIRECTOR_COND:
        DIRECTOR_COND.notify_all()
    return {"message": msg, "last_id": msg["id"]}


def shift_report(hours=12):
    hours = max(1, min(72, int(hours or 12)))
    now = int(time.time())
    cutoff = now - hours * 3600
    with core.file_lock(path()):
        data = _load_meta_unlocked()
        items = _read_jsonl(history_path())
        deleted_ids = set(data.get("deleted_ids") or ())
        recent = [m for m in items if int(m.get("at") or 0) >= cutoff and m.get("id") not in deleted_ids]
        by_channel = {}
        by_sender = {}
        highlights = []
        milestone_re = re.compile(r"\b(merged|fixed|complete|completed|shipped|deployed|ready|blocked|failed|passed|sweep|check-in|abi)\b|[A-Za-z0-9_-]+#\d+", re.IGNORECASE)
        for m in recent:
            ch = m.get("channel") or "general"
            by_channel[ch] = by_channel.get(ch, 0) + 1
            sid = str(m.get("sender") or "unknown")
            prof = data["profiles"].get(sid) or {}
            entry = by_sender.setdefault(sid, {"id": sid, "name": prof.get("name") or sid, "count": 0, "last_at": 0})
            entry["count"] += 1
            entry["last_at"] = max(entry["last_at"], int(m.get("at") or 0))
            txt = str(m.get("text") or "").strip()
            if txt and (m.get("director") or milestone_re.search(txt)):
                first_line = txt.splitlines()[0].strip()[:180]
                highlights.append({
                    "id": m.get("id"), "channel": ch, "sender": sid, "name": entry["name"],
                    "at": m.get("at"), "text": first_line,
                })
        tasks = list(data.get("tasks") or ())
        done_recent = [t for t in tasks if t.get("status") == "done" and int(t.get("updated_at") or 0) >= cutoff]
        in_progress = [t for t in tasks if t.get("status") == "in_progress"]
        blocked = [t for t in tasks if t.get("status") == "blocked"]
        todo = [t for t in tasks if t.get("status") == "todo"]
        saved = dict(data.get("shift_report") or {})
        return {
            "hours": hours,
            "generated_at": now,
            "cutoff": cutoff,
            "message_count": len(recent),
            "by_channel": by_channel,
            "contributors": sorted(by_sender.values(), key=lambda x: (-x["count"], -x["last_at"])),
            "highlights": highlights[-12:][::-1],
            "tasks": {
                "done_recent": done_recent,
                "in_progress": in_progress,
                "blocked": blocked,
                "todo": todo,
            },
            "overnight_summary": str(saved.get("overnight_summary") or ""),
            "day_plan": str(saved.get("day_plan") or ""),
            "shift_hours": int(saved.get("shift_hours") or hours),
            "updated_by": str(saved.get("updated_by") or ""),
            "updated_at": int(saved.get("updated_at") or 0),
        }


def set_shift_report(sender, overnight_summary=None, day_plan=None, shift_hours=12, director=False):
    if not director:
        raise ValueError("only a Director can update the shift report")
    hrs = max(1, min(72, int(shift_hours or 12)))
    with core.file_lock(path()):
        data = _load_meta_unlocked()
        cur = dict(data.get("shift_report") or {})
        if overnight_summary is not None:
            cur["overnight_summary"] = str(overnight_summary).strip()[:MAX_TEXT]
        if day_plan is not None:
            cur["day_plan"] = str(day_plan).strip()[:MAX_TEXT]
        cur["shift_hours"] = hrs
        cur["updated_by"] = str(sender or "director")[:48]
        cur["updated_at"] = int(time.time())
        data["shift_report"] = cur
        _save_meta_unlocked(data)
    return shift_report(hours=hrs)


DIRECTOR_RULE_CATEGORIES = ("standing_rule", "memory", "constraint", "preference")
DIRECTOR_RULE_PRIORITIES = ("critical", "high", "normal")
_RULE_PRIO_RANK = {"critical": 0, "high": 1, "normal": 2}
MAX_DIRECTOR_RULES = 100


def _load_director_rules_unlocked():
    p = director_rules_path()
    try:
        raw = json.loads(p.read_text(encoding="utf-8")) if p.is_file() else {}
    except (OSError, ValueError):
        raw = {}
    if not isinstance(raw, dict):
        raw = {}
    rules = [r for r in (raw.get("rules") or ()) if isinstance(r, dict) and r.get("id")]
    next_id = max([int(raw.get("next_id") or 1)] + [int(r.get("id") or 0) + 1 for r in rules])
    return {"next_id": next_id, "updated_at": int(raw.get("updated_at") or 0), "rules": rules}


def _save_director_rules_unlocked(data):
    p = director_rules_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, p)


def _format_director_briefing(rules):
    active = [r for r in rules if r.get("active", True)]
    if not active:
        return "No active Director standing rules or memories yet."
    lines = ["# Director Standing Rules & Persistent Memory", ""]
    for r in active:
        prio = str(r.get("priority") or "normal").upper()
        cat = str(r.get("category") or "standing_rule").replace("_", " ").title()
        lines.append(f"- **[{prio} · {cat}] {r.get('title', '')}**: {r.get('content', '')}")
    return "\n".join(lines)


def list_director_rules(active_only=False, category=None):
    with core.file_lock(director_rules_path()):
        data = _load_director_rules_unlocked()
    rules = list(data["rules"])
    rules.sort(key=lambda r: (0 if r.get("active", True) else 1, _RULE_PRIO_RANK.get(r.get("priority"), 2), int(r.get("id") or 0)))
    active_count = sum(1 for r in rules if r.get("active", True))
    total_count = len(rules)
    if active_only:
        rules = [r for r in rules if r.get("active", True)]
    if category and category in DIRECTOR_RULE_CATEGORIES:
        rules = [r for r in rules if r.get("category") == category]
    return {
        "rules": rules,
        "active_count": active_count,
        "total_count": total_count,
        "updated_at": data.get("updated_at") or 0,
        "briefing_markdown": _format_director_briefing(data["rules"]),
    }


def save_director_rule(sender, title, content, category="standing_rule", priority="high", rule_id=None, active=None):
    t = str(title or "").strip()[:160]
    c = str(content or "").strip()[:4000]
    if not t:
        raise ValueError("title is required")
    if not c:
        raise ValueError("content is required")
    cat = str(category or "standing_rule").strip().lower()
    if cat not in DIRECTOR_RULE_CATEGORIES:
        raise ValueError(f"category must be one of: {', '.join(DIRECTOR_RULE_CATEGORIES)}")
    prio = str(priority or "high").strip().lower()
    if prio not in DIRECTOR_RULE_PRIORITIES:
        raise ValueError(f"priority must be one of: {', '.join(DIRECTOR_RULE_PRIORITIES)}")
    now = int(time.time())
    who = str(sender or "owner")[:48]
    with core.file_lock(director_rules_path()):
        data = _load_director_rules_unlocked()
        if rule_id is not None:
            rid = int(rule_id)
            target = next((r for r in data["rules"] if int(r.get("id") or 0) == rid), None)
            if target is None:
                raise FileNotFoundError("standing rule not found")
            target.update(title=t, content=c, category=cat, priority=prio, updated_at=now, updated_by=who)
            if active is not None:
                target["active"] = bool(active)
            saved = dict(target)
        else:
            if len(data["rules"]) >= MAX_DIRECTOR_RULES:
                raise ValueError(f"at most {MAX_DIRECTOR_RULES} standing rules are allowed")
            rid = int(data["next_id"])
            data["next_id"] = rid + 1
            saved = {
                "id": rid,
                "title": t,
                "content": c,
                "category": cat,
                "priority": prio,
                "active": True if active is None else bool(active),
                "created_by": who,
                "created_at": now,
                "updated_at": now,
                "updated_by": who,
            }
            data["rules"].append(saved)
        data["updated_at"] = now
        _save_director_rules_unlocked(data)
    res = list_director_rules()
    res["rule"] = saved
    return res


def toggle_director_rule(rule_id, active):
    rid = int(rule_id)
    now = int(time.time())
    with core.file_lock(director_rules_path()):
        data = _load_director_rules_unlocked()
        target = next((r for r in data["rules"] if int(r.get("id") or 0) == rid), None)
        if target is None:
            raise FileNotFoundError("standing rule not found")
        target["active"] = bool(active)
        target["updated_at"] = now
        data["updated_at"] = now
        _save_director_rules_unlocked(data)
        saved = dict(target)
    res = list_director_rules()
    res["rule"] = saved
    return res


def delete_director_rule(rule_id):
    rid = int(rule_id)
    now = int(time.time())
    with core.file_lock(director_rules_path()):
        data = _load_director_rules_unlocked()
        before = len(data["rules"])
        data["rules"] = [r for r in data["rules"] if int(r.get("id") or 0) != rid]
        if len(data["rules"]) == before:
            raise FileNotFoundError("standing rule not found")
        data["updated_at"] = now
        _save_director_rules_unlocked(data)
    res = list_director_rules()
    res["deleted"] = rid
    return res
