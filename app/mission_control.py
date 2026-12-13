"""Mission Control backend: audit trail, soft-delete trash bin, collision radar, and standup digest.

Stdlib-only, thread-safe, atomic JSON persistence with path-safe identifiers.
"""
from __future__ import annotations

import copy
import json
import math
import os
import re
import tempfile
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

MAX_AUDIT_ENTRIES = 500
TRASH_RETENTION_DAYS = 30
TRASH_RETENTION_SECONDS = TRASH_RETENTION_DAYS * 86400
COLLISION_AUDIT_WINDOW_SECONDS = 6 * 3600

VALID_AUDIT_SOURCES = ("mcp", "dashboard")
VALID_TRASH_KINDS = ("doc", "goal", "codegraph", "task")
SAFE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{3,64}$")
PATH_TOKEN_RE = re.compile(
    r"(?<![A-Za-z0-9_:/.-])([A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)+)(?![A-Za-z0-9_.-])"
)
COMMON_ROOTS = frozenset({"src", "app", "packages", "libs", "modules", "crates", "tests"})
FILE_EXT_RE = re.compile(r"\.[A-Za-z0-9]{1,8}$")

# Optional explicit overrides (primarily for testing); when None, resolved from DATA_DIR / WORK_DIR.
AUDIT_FILE: Path | None = None
TRASH_FILE: Path | None = None

_AUDIT_LOCK = threading.Lock()
_TRASH_LOCK = threading.Lock()
PURGE_INTERVAL = 3600
_LAST_PURGE: dict[str, float] = {}


def _data_dir() -> Path:
    raw = os.environ.get("DATA_DIR") or os.environ.get("WORK_DIR") or "/work"
    return Path(raw)


def _audit_path() -> Path:
    if AUDIT_FILE is not None:
        return Path(AUDIT_FILE)
    return _data_dir() / "audit_trail.json"


def _trash_path() -> Path:
    if TRASH_FILE is not None:
        return Path(TRASH_FILE)
    return _data_dir() / "trash.json"


def _trash_blobs_dir() -> Path:
    return _trash_path().parent / "trash_blobs"


def _validate_safe_id(value: str) -> str:
    if not isinstance(value, str) or not SAFE_ID_RE.match(value):
        raise ValueError(f"Invalid identifier: {value!r}")
    return value


def _atomic_write_bytes(target: Path, data: bytes) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            try:
                os.fsync(handle.fileno())
            except OSError:
                pass
        os.replace(tmp_path, target)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _atomic_write_json(target: Path, payload: Any) -> None:
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    _atomic_write_bytes(target, raw)


def _read_json_list(target: Path, key: str) -> list[dict[str, Any]]:
    try:
        raw = target.read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    except OSError:
        return []
    try:
        parsed = json.loads(raw)
    except ValueError:
        return []
    if isinstance(parsed, dict) and isinstance(parsed.get(key), list):
        return [item for item in parsed[key] if isinstance(item, dict)]
    if isinstance(parsed, list):
        return [item for item in parsed if isinstance(item, dict)]
    return []


# ---------------------------------------------------------------------------
# 1. MCP & Dashboard Audit Trail
# ---------------------------------------------------------------------------

def record_audit(
    actor: str = "",
    source: str = "mcp",
    action: str = "",
    target: str = "",
    summary: str = "",
    refused: bool = False,
    *,
    kind: str = "",
    ts: float | None = None,
) -> dict[str, Any]:
    """Append an entry to the persistent 500-entry JSON audit ring buffer."""
    clean_source = str(source or "mcp").strip().lower()
    if clean_source not in VALID_AUDIT_SOURCES:
        clean_source = "mcp"
    entry: dict[str, Any] = {
        "id": f"aud_{uuid.uuid4().hex[:12]}",
        "ts": float(time.time() if ts is None else ts),
        "actor": str(actor or "").strip()[:120],
        "source": clean_source,
        "action": str(action or "").strip()[:120],
        "target": str(target or "").strip()[:300],
        "summary": str(summary or "").strip()[:500],
        "refused": bool(refused),
    }
    clean_kind = str(kind or "").strip().lower()[:40]
    if clean_kind:
        entry["kind"] = clean_kind

    with _AUDIT_LOCK:
        path = _audit_path()
        entries = _read_json_list(path, "entries")
        entries.append(entry)
        if len(entries) > MAX_AUDIT_ENTRIES:
            entries = entries[-MAX_AUDIT_ENTRIES:]
        _atomic_write_json(path, {"entries": entries})
    return copy.deepcopy(entry)


def list_audit(
    limit: int = 100,
    actor: str = "",
    source: str = "",
    kind: str = "",
) -> list[dict[str, Any]]:
    """Return audit entries newest-first, filtered by actor, source, and/or kind."""
    try:
        max_items = max(1, min(int(limit), MAX_AUDIT_ENTRIES))
    except (TypeError, ValueError):
        max_items = 100
    actor_f = str(actor or "").strip().lower()
    source_f = str(source or "").strip().lower()
    kind_f = str(kind or "").strip().lower()

    with _AUDIT_LOCK:
        entries = _read_json_list(_audit_path(), "entries")

    out: list[dict[str, Any]] = []
    for entry in reversed(entries):
        if actor_f and str(entry.get("actor", "")).strip().lower() != actor_f:
            continue
        if source_f and str(entry.get("source", "")).strip().lower() != source_f:
            continue
        if kind_f:
            e_kind = str(entry.get("kind", "")).strip().lower()
            e_action = str(entry.get("action", "")).strip().lower()
            e_target = str(entry.get("target", "")).strip().lower()
            if e_kind != kind_f and kind_f not in e_action and not e_target.startswith(f"{kind_f}:"):
                continue
        out.append(copy.deepcopy(entry))
        if len(out) >= max_items:
            break
    return out


# ---------------------------------------------------------------------------
# 2. Soft-Delete Trash Bin (30-day retention)
# ---------------------------------------------------------------------------

def _blob_path_for(trash_id: str) -> Path:
    safe_id = _validate_safe_id(trash_id)
    return _trash_blobs_dir() / f"{safe_id}.blob"


def _delete_blob_quietly(trash_id: str) -> None:
    try:
        _blob_path_for(trash_id).unlink(missing_ok=True)
    except (OSError, ValueError):
        pass


def trash_item(
    kind: str,
    item_id: str,
    title: str,
    payload: Any,
    deleted_by: str = "",
    blob_bytes: bytes | str | None = None,
    *,
    now: float | None = None,
) -> dict[str, Any]:
    """Soft-delete an item into the 30-day trash bin with optional blob backup."""
    clean_kind = str(kind or "").strip().lower()
    if clean_kind not in VALID_TRASH_KINDS:
        raise ValueError(f"Unsupported trash kind: {kind!r}. Must be one of {VALID_TRASH_KINDS}.")
    clean_item_id = str(item_id or "").strip()[:120]
    if not clean_item_id:
        raise ValueError("item_id is required")
    clean_title = str(title or clean_item_id).strip()[:240]
    deleted_at = float(time.time() if now is None else now)
    expires_at = deleted_at + TRASH_RETENTION_SECONDS
    trash_id = f"tr_{uuid.uuid4().hex[:12]}"

    raw_blob: bytes | None = None
    if blob_bytes is not None:
        if isinstance(blob_bytes, str):
            raw_blob = blob_bytes.encode("utf-8")
        elif isinstance(blob_bytes, (bytes, bytearray)):
            raw_blob = bytes(blob_bytes)
        else:
            raise TypeError("blob_bytes must be bytes, str, or None")

    entry: dict[str, Any] = {
        "id": trash_id,
        "kind": clean_kind,
        "item_id": clean_item_id,
        "title": clean_title,
        "deleted_by": str(deleted_by or "").strip()[:120],
        "deleted_at": deleted_at,
        "expires_at": expires_at,
        "payload": copy.deepcopy(payload),
    }
    if raw_blob is not None:
        entry["has_blob"] = True
        entry["blob_size"] = len(raw_blob)

    with _TRASH_LOCK:
        if raw_blob is not None:
            _atomic_write_bytes(_blob_path_for(trash_id), raw_blob)
        path = _trash_path()
        items = _read_json_list(path, "items")
        items.append(entry)
        try:
            _atomic_write_json(path, {"items": items})
        except Exception:
            if raw_blob is not None:
                _delete_blob_quietly(trash_id)
            raise
    return copy.deepcopy(entry)


def _purge_if_due(current: float) -> None:
    key = str(_trash_path())
    if current - _LAST_PURGE.get(key, 0.0) < PURGE_INTERVAL:
        return
    _LAST_PURGE[key] = current
    try:
        purge_expired(current)
    except OSError:
        pass


def list_trash(kind: str = "", *, now: float | None = None) -> list[dict[str, Any]]:
    """List non-expired trash items newest-first, optionally filtered by kind."""
    kind_f = str(kind or "").strip().lower()
    if kind_f and kind_f not in VALID_TRASH_KINDS:
        return []
    current = float(time.time() if now is None else now)
    if now is None:
        _purge_if_due(current)

    with _TRASH_LOCK:
        items = _read_json_list(_trash_path(), "items")

    out: list[dict[str, Any]] = []
    for item in items:
        if kind_f and str(item.get("kind", "")).strip().lower() != kind_f:
            continue
        expires_at = float(item.get("expires_at") or 0)
        if expires_at <= current:
            continue
        rec = copy.deepcopy(item)
        rec["days_remaining"] = max(0, math.ceil((expires_at - current) / 86400))
        out.append(rec)
    out.sort(key=lambda x: float(x.get("deleted_at") or 0), reverse=True)
    return out


def get_trash_item(trash_id: str) -> dict[str, Any] | None:
    """Return a single trash entry by its path-safe ID, or None."""
    try:
        safe_id = _validate_safe_id(trash_id)
    except ValueError:
        return None
    with _TRASH_LOCK:
        items = _read_json_list(_trash_path(), "items")
    for item in items:
        if item.get("id") == safe_id:
            return copy.deepcopy(item)
    return None


def get_trash_blob(trash_id: str) -> bytes | None:
    """Return the saved blob bytes for a trash item, or None if absent."""
    try:
        blob = _blob_path_for(trash_id)
    except ValueError:
        return None
    with _TRASH_LOCK:
        try:
            return blob.read_bytes()
        except OSError:
            return None


def remove_trash_item(trash_id: str) -> dict[str, Any] | None:
    """Remove an item (and any blob backup) from the trash bin, returning it or None."""
    try:
        safe_id = _validate_safe_id(trash_id)
    except ValueError:
        return None
    with _TRASH_LOCK:
        path = _trash_path()
        items = _read_json_list(path, "items")
        removed: dict[str, Any] | None = None
        kept: list[dict[str, Any]] = []
        for item in items:
            if removed is None and item.get("id") == safe_id:
                removed = item
            else:
                kept.append(item)
        if removed is None:
            return None
        _atomic_write_json(path, {"items": kept})
        _delete_blob_quietly(safe_id)
    return copy.deepcopy(removed)


def purge_expired(now: float | None = None) -> int:
    """Delete all expired trash items and their blobs; return the number purged."""
    current = float(time.time() if now is None else now)
    with _TRASH_LOCK:
        path = _trash_path()
        items = _read_json_list(path, "items")
        kept: list[dict[str, Any]] = []
        expired_ids: list[str] = []
        for item in items:
            expires_at = float(item.get("expires_at") or 0)
            if expires_at <= current:
                tid = item.get("id")
                if isinstance(tid, str):
                    expired_ids.append(tid)
            else:
                kept.append(item)
        if not expired_ids:
            return 0
        _atomic_write_json(path, {"items": kept})
        for tid in expired_ids:
            _delete_blob_quietly(tid)
    return len(expired_ids)


# ---------------------------------------------------------------------------
# 3. Multi-Agent Collision Radar
# ---------------------------------------------------------------------------

def _normalize_path(raw: str) -> str:
    text = str(raw or "").strip().replace("\\", "/")
    if not text or "://" in text:
        return ""
    while text.startswith("./"):
        text = text[2:]
    text = text.lstrip("/").rstrip("/")
    parts = [p for p in text.split("/") if p and p != "."]
    if not parts or ".." in parts:
        return ""
    return "/".join(parts)


def _is_probable_file(norm_path: str) -> bool:
    if not norm_path:
        return False
    leaf = norm_path.rsplit("/", 1)[-1]
    return bool(FILE_EXT_RE.search(leaf))


def _subsystem_prefix(norm_path: str) -> str:
    """Return a 2-level (or 3-level under common source roots like src/) directory prefix."""
    if not norm_path:
        return ""
    parts = norm_path.split("/")
    dir_parts = parts[:-1] if _is_probable_file(norm_path) else parts
    if not dir_parts:
        return ""
    depth = 3 if dir_parts[0].lower() in COMMON_ROOTS and len(dir_parts) >= 3 else 2
    return "/".join(dir_parts[:depth])


def _extract_pr_files(pr: dict[str, Any]) -> list[str]:
    raw_files = pr.get("files") if pr.get("files") is not None else pr.get("changed_files")
    if not isinstance(raw_files, list):
        return []
    out: list[str] = []
    seen: set[str] = set()
    for entry in raw_files:
        if isinstance(entry, str):
            norm = _normalize_path(entry)
        elif isinstance(entry, dict):
            norm = _normalize_path(entry.get("filename") or entry.get("path") or "")
        else:
            norm = ""
        if norm and norm not in seen:
            seen.add(norm)
            out.append(norm)
    return out


def _pr_item_ref(pr: dict[str, Any]) -> dict[str, str]:
    repo = str(pr.get("repo") or "").strip()
    short_repo = repo.split("/")[-1] if repo else "PR"
    num = pr.get("number")
    title = str(pr.get("title") or "").strip()
    label = f"{short_repo} #{num}" if num is not None else short_repo
    if title:
        label = f"{label}: {title[:60]}"
    url = str(pr.get("url") or pr.get("html_url") or "").strip()
    if not url and repo and num is not None:
        url = f"https://github.com/{repo}/pull/{num}"
    return {"type": "pr", "label": label, "url": url}


def _extract_goal_paths(goal: dict[str, Any], pr_by_key: dict[str, list[str]]) -> list[str]:
    paths: list[str] = []
    seen: set[str] = set()

    def _add(raw: str) -> None:
        norm = _normalize_path(raw)
        if norm and "/" in norm and norm not in seen:
            seen.add(norm)
            paths.append(norm)

    for lnk in goal.get("links") or []:
        if not isinstance(lnk, dict):
            continue
        kind = str(lnk.get("kind") or "").strip().lower()
        ref = str(lnk.get("id") or "").strip()
        if kind == "pr" and ref in pr_by_key:
            for fpath in pr_by_key[ref]:
                _add(fpath)
        elif kind in ("file", "path", "dir", "subsystem"):
            _add(ref)
        elif kind == "doc" and "/" in ref:
            _add(ref)

    for text_field in (goal.get("title"), goal.get("description")):
        if isinstance(text_field, str):
            for match in PATH_TOKEN_RE.findall(text_field):
                if not match.startswith(("http", "https")):
                    _add(match)
    return paths


def _goal_item_ref(goal: dict[str, Any]) -> dict[str, str]:
    gid = str(goal.get("id") or "").strip()
    title = str(goal.get("title") or gid or "Goal").strip()
    return {"type": "goal", "label": f"Goal: {title[:64]}", "url": "#goals"}


def _audit_item_ref(entry: dict[str, Any]) -> dict[str, str]:
    actor = str(entry.get("actor") or "agent").strip()
    action = str(entry.get("action") or "write").strip()
    target = str(entry.get("target") or "").strip()
    label = f"{actor} ({action})" + (f" -> {target[:50]}" if target else "")
    return {"type": "audit", "label": label, "url": "#mission/activity"}


def _dedupe_items(items: list[dict[str, str]]) -> list[dict[str, str]]:
    seen: set[tuple[str, str]] = set()
    out: list[dict[str, str]] = []
    for item in items:
        key = (item.get("type", ""), item.get("label", ""))
        if key not in seen:
            seen.add(key)
            out.append(item)
    return out


def collision_radar(
    prs: list[dict[str, Any]] | None,
    goals: list[dict[str, Any]] | None,
    audit_entries: list[dict[str, Any]] | None,
    *,
    now: float | None = None,
) -> dict[str, Any]:
    """Detect file, subsystem, and recent agent-write collisions across PRs, goals, and audit logs."""
    current = float(time.time() if now is None else now)
    audit_cutoff = current - COLLISION_AUDIT_WINDOW_SECONDS

    pr_list = [p for p in (prs or []) if isinstance(p, dict)]
    active_goals = [g for g in (goals or []) if isinstance(g, dict) and not g.get("archived")]
    recent_audit = [
        e for e in (audit_entries or [])
        if isinstance(e, dict)
        and not e.get("refused")
        and float(e.get("ts") or 0) >= audit_cutoff
    ]

    # Map file -> list of (source_type, actor, item_ref, uid)
    file_touches: dict[str, list[tuple[str, str, dict[str, str], str]]] = {}
    # Map subsystem -> list of (source_type, actor, item_ref, uid, raw_path)
    sub_touches: dict[str, list[tuple[str, str, dict[str, str], str, str]]] = {}
    # Hot area counter
    area_actors: dict[str, set[str]] = {}
    area_uids: dict[str, set[str]] = {}

    pr_files_by_key: dict[str, list[str]] = {}

    for idx, pr in enumerate(pr_list):
        repo = str(pr.get("repo") or "").strip()
        num = pr.get("number")
        pr_key = f"{repo}#{num}" if repo and num is not None else f"pr:{idx}"
        actor = str(pr.get("author") or pr.get("pushed_by") or "unknown").strip() or "unknown"
        ref = _pr_item_ref(pr)
        files = _extract_pr_files(pr)
        pr_files_by_key[pr_key] = files
        for fpath in files:
            file_touches.setdefault(fpath, []).append(("pr", actor, ref, pr_key))
            sub = _subsystem_prefix(fpath)
            if sub:
                sub_touches.setdefault(sub, []).append(("pr", actor, ref, pr_key, fpath))
                area_actors.setdefault(sub, set()).add(actor)
                area_uids.setdefault(sub, set()).add(pr_key)

    for idx, goal in enumerate(active_goals):
        gid = f"goal:{goal.get('id') or idx}"
        actor = str(goal.get("owner") or "unassigned").strip() or "unassigned"
        ref = _goal_item_ref(goal)
        gpaths = _extract_goal_paths(goal, pr_files_by_key)
        seen_subs: set[str] = set()
        for gpath in gpaths:
            if _is_probable_file(gpath):
                file_touches.setdefault(gpath, []).append(("goal", actor, ref, gid))
            sub = _subsystem_prefix(gpath)
            if sub and sub not in seen_subs:
                seen_subs.add(sub)
                sub_touches.setdefault(sub, []).append(("goal", actor, ref, gid, gpath))
                area_actors.setdefault(sub, set()).add(actor)
                area_uids.setdefault(sub, set()).add(gid)

    for idx, entry in enumerate(recent_audit):
        aid = f"audit:{entry.get('id') or idx}"
        actor = str(entry.get("actor") or "agent").strip() or "agent"
        ref = _audit_item_ref(entry)
        target = _normalize_path(str(entry.get("target") or ""))
        if not target or "/" not in target:
            continue
        if _is_probable_file(target):
            file_touches.setdefault(target, []).append(("audit", actor, ref, aid))
        sub = _subsystem_prefix(target)
        if sub:
            sub_touches.setdefault(sub, []).append(("audit", actor, ref, aid, target))
            area_actors.setdefault(sub, set()).add(actor)
            area_uids.setdefault(sub, set()).add(aid)

    collisions: list[dict[str, Any]] = []
    exact_file_pairs_by_sub: dict[str, set[frozenset[str]]] = {}

    # 1. Exact file collisions
    for fpath, touches in file_touches.items():
        by_uid: dict[str, tuple[str, str, dict[str, str]]] = {}
        for src_type, actor, ref, uid in touches:
            by_uid.setdefault(uid, (src_type, actor, ref))
        if len(by_uid) < 2:
            continue
        src_types = {v[0] for v in by_uid.values()}
        pr_count = sum(1 for v in by_uid.values() if v[0] == "pr")
        if pr_count >= 2:
            kind = "file"
            severity = "high"
        elif "audit" in src_types and ("pr" in src_types or "goal" in src_types):
            kind = "agent"
            severity = "high"
        else:
            continue
        actors = sorted({v[1] for v in by_uid.values() if v[1]})
        items = _dedupe_items([dict(v[2], actor=v[1], files=[fpath]) for v in by_uid.values()])
        who_str = " & ".join(f"@{a}" for a in actors) if actors else "Multiple actors"
        reason = (
            f"{who_str} both modify the exact same file ({fpath}) in {len(items)} active items — coordinate merge order to avoid conflicts."
            if kind == "file"
            else f"{who_str} have overlapping PR/goal and recent agent activity on {fpath}."
        )
        collisions.append({
            "severity": severity,
            "kind": kind,
            "path": fpath,
            "actors": actors,
            "items": items,
            "reason": reason,
        })
        sub = _subsystem_prefix(fpath)
        if sub:
            exact_file_pairs_by_sub.setdefault(sub, set()).add(frozenset(by_uid.keys()))

    # 2. Subsystem / directory collisions
    for sub, touches in sub_touches.items():
        by_uid: dict[str, tuple[str, str, dict[str, str]]] = {}
        for src_type, actor, ref, uid, _raw in touches:
            by_uid.setdefault(uid, (src_type, actor, ref))
        if len(by_uid) < 2:
            continue
        uid_set = frozenset(by_uid.keys())
        # Skip if the exact same set of items already collided on an exact file in this subsystem
        # and only touched a single file in total.
        distinct_files = {raw for _st, _ac, _rf, _u, raw in touches}
        if uid_set in exact_file_pairs_by_sub.get(sub, set()) and len(distinct_files) <= 1:
            continue

        src_types = {v[0] for v in by_uid.values()}
        pr_count = sum(1 for v in by_uid.values() if v[0] == "pr")
        if pr_count >= 2:
            kind = "subsystem"
        elif "audit" in src_types and ("pr" in src_types or "goal" in src_types):
            kind = "agent"
        elif pr_count >= 1 and "goal" in src_types:
            kind = "subsystem"
        else:
            continue

        actors = sorted({v[1] for v in by_uid.values() if v[1]})
        files_by_uid: dict[str, list[str]] = {}
        for _st, _ac, _rf, u, raw in touches:
            lst = files_by_uid.setdefault(u, [])
            if raw not in lst and len(lst) < 6:
                lst.append(raw)
        items = _dedupe_items([dict(v[2], actor=v[1], files=files_by_uid.get(uid, [])) for uid, v in by_uid.items()])
        who_str = " & ".join(f"@{a}" for a in actors) if actors else "Multiple actors"
        reason = f"{who_str} are touching overlapping files inside {sub} across {len(items)} active items."
        collisions.append({
            "severity": "medium",
            "kind": kind,
            "path": sub,
            "actors": actors,
            "items": items,
            "reason": reason,
        })

    severity_rank = {"high": 0, "medium": 1}
    collisions.sort(key=lambda c: (severity_rank.get(c["severity"], 9), -len(c["items"]), c["path"]))

    hot_areas = [
        {"area": area, "count": len(uids), "actors": sorted(area_actors.get(area, set()))}
        for area, uids in area_uids.items()
    ]
    hot_areas.sort(key=lambda a: (-a["count"], a["area"]))
    hot_areas = hot_areas[:10]

    summary = {
        "total": len(collisions),
        "high": sum(1 for c in collisions if c["severity"] == "high"),
        "medium": sum(1 for c in collisions if c["severity"] == "medium"),
        "file": sum(1 for c in collisions if c["kind"] == "file"),
        "subsystem": sum(1 for c in collisions if c["kind"] == "subsystem"),
        "agent": sum(1 for c in collisions if c["kind"] == "agent"),
        "open_prs": len(pr_list),
        "active_goals": len(active_goals),
        "recent_audit": len(recent_audit),
    }

    by_actor: dict[str, dict[str, Any]] = {}
    for idx, pr in enumerate(pr_list):
        repo = str(pr.get("repo") or "").strip()
        num = pr.get("number")
        pr_key = f"{repo}#{num}" if repo and num is not None else f"pr:{idx}"
        actor = str(pr.get("author") or pr.get("pushed_by") or "unknown").strip() or "unknown"
        files = pr_files_by_key.get(pr_key, [])
        areas = sorted({a for f in files for a in (_subsystem_prefix(f),) if a})[:5]
        slot = by_actor.setdefault(actor, {"actor": actor, "prs": [], "goals": [], "recent_writes": 0})
        ref = _pr_item_ref(pr)
        slot["prs"].append({"label": ref["label"], "url": ref["url"], "file_count": len(files), "areas": areas})
    for goal in active_goals:
        actor = str(goal.get("owner") or "").strip()
        if not actor:
            continue
        slot = by_actor.setdefault(actor, {"actor": actor, "prs": [], "goals": [], "recent_writes": 0})
        ref = _goal_item_ref(goal)
        slot["goals"].append({"label": ref["label"], "url": ref["url"]})
    for entry in recent_audit:
        actor = str(entry.get("actor") or "").strip()
        if not actor:
            continue
        slot = by_actor.setdefault(actor, {"actor": actor, "prs": [], "goals": [], "recent_writes": 0})
        slot["recent_writes"] += 1
    active_work = sorted(by_actor.values(), key=lambda x: (-(len(x["prs"]) * 3 + len(x["goals"]) + x["recent_writes"]), x["actor"].lower()))

    return {
        "collisions": collisions,
        "hot_areas": hot_areas,
        "active_work": active_work,
        "summary": summary,
    }


# ---------------------------------------------------------------------------
# 4. One-Click Standup / Handoff Digest
# ---------------------------------------------------------------------------

def _is_pr_ready(pr: dict[str, Any]) -> bool:
    if pr.get("ready") is True:
        return True
    if pr.get("draft") or pr.get("blocked") or pr.get("ci_failed"):
        return False
    review = pr.get("review")
    if isinstance(review, dict) and review.get("state") == "done":
        return True
    return False


def _goal_progress(goal: dict[str, Any]) -> tuple[int, int, bool]:
    total = 0
    done = 0
    for seg in goal.get("segments") or []:
        if not isinstance(seg, dict):
            continue
        for ms in seg.get("milestones") or []:
            if not isinstance(ms, dict):
                continue
            total += 1
            if ms.get("done"):
                done += 1
    is_done = bool(goal.get("archived")) or (total > 0 and done == total)
    return done, total, is_done


def _item_ts(item: dict[str, Any], *keys: str) -> float:
    for k in keys:
        val = item.get(k)
        if isinstance(val, (int, float)) and not isinstance(val, bool):
            return float(val)
        if isinstance(val, str) and val.strip():
            try:
                return datetime.fromisoformat(val.replace("Z", "+00:00")).timestamp()
            except ValueError:
                pass
    return 0.0


def shift_lines(shift: dict[str, Any] | None) -> list[str]:
    """The shift report section of the standup digest: the Director's saved summary and plan, then the activity behind them."""
    data = shift if isinstance(shift, dict) else {}
    lines = ["### Shift Report", ""]
    summary = str(data.get("overnight_summary") or "").strip()
    plan = str(data.get("day_plan") or "").strip()
    lines.append(summary if summary else "- No overnight summary written yet.")
    lines.append("")
    lines.append("#### Workday plan")
    lines.append(plan if plan else "- No workday plan written yet.")
    lines.append("")
    highlights = [h for h in (data.get("highlights") or []) if isinstance(h, dict)][:8]
    lines.append("#### Milestone check-ins")
    if not highlights:
        lines.append("- No milestone check-ins recorded.")
    for item in highlights:
        who = str(item.get("name") or item.get("sender") or "unknown")
        where = str(item.get("channel") or "general")
        text = str(item.get("text") or "").strip()
        lines.append(f"- **{who}** (#{where}): {text}")
    lines.append("")
    contributors = [c for c in (data.get("contributors") or []) if isinstance(c, dict)][:8]
    lines.append("#### Contributors")
    if not contributors:
        lines.append("- Nobody posted in the window.")
    for person in contributors:
        who = str(person.get("name") or person.get("id") or "unknown")
        lines.append(f"- **{who}**: {int(person.get('count') or 0)} message(s)")
    lines.append("")
    tasks = data.get("tasks") if isinstance(data.get("tasks"), dict) else {}
    open_tasks = [t for t in (list(tasks.get("blocked") or []) + list(tasks.get("in_progress") or []) + list(tasks.get("todo") or [])) if isinstance(t, dict)]
    lines.append("#### Tasks")
    lines.append(
        f"- Done in the window: {len(tasks.get('done_recent') or [])} · In progress: {len(tasks.get('in_progress') or [])}"
        f" · Blocked: {len(tasks.get('blocked') or [])} · To do: {len(tasks.get('todo') or [])}"
    )
    for task in open_tasks[:8]:
        status = str(task.get("status") or "todo").replace("_", " ")
        lines.append(f"- `{status.upper()}` {str(task.get('title') or 'Untitled').strip()}")
    lines.append("")
    return lines


def build_digest(
    prs: list[dict[str, Any]] | None,
    goals: list[dict[str, Any]] | None,
    health_summary: dict[str, Any] | None,
    docs: list[dict[str, Any]] | None,
    audit_entries: list[dict[str, Any]] | None,
    hours: int = 24,
    *,
    now: float | None = None,
    shift: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build a GitHub-flavored Markdown standup/handoff digest and stats summary."""
    try:
        win_hours = max(1, min(int(hours), 720))
    except (TypeError, ValueError):
        win_hours = 24
    current = float(time.time() if now is None else now)
    cutoff = current - win_hours * 3600

    pr_list = [p for p in (prs or []) if isinstance(p, dict)]
    ready_prs = [p for p in pr_list if _is_pr_ready(p)]

    goal_list = [g for g in (goals or []) if isinstance(g, dict)]
    active_goals: list[tuple[dict[str, Any], int, int]] = []
    done_goals: list[dict[str, Any]] = []
    for g in goal_list:
        done_c, total_c, is_done = _goal_progress(g)
        if is_done:
            done_goals.append(g)
        else:
            active_goals.append((g, done_c, total_c))

    doc_list = [d for d in (docs or []) if isinstance(d, dict) and not d.get("archived")]
    recent_docs = [
        d for d in doc_list
        if _item_ts(d, "updated_at", "created_at", "ts") >= cutoff
    ]

    audit_list = [
        e for e in (audit_entries or [])
        if isinstance(e, dict) and _item_ts(e, "ts") >= cutoff
    ]

    stats = {
        "open_prs": len(pr_list),
        "ready_prs": len(ready_prs),
        "active_goals": len(active_goals),
        "done_goals": len(done_goals),
        "recent_docs": len(recent_docs),
        "audit_events": len(audit_list),
    }

    stamp = datetime.fromtimestamp(current, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    lines: list[str] = [
        f"## Standup & Handoff Digest (Last {win_hours}h)",
        f"_Generated {stamp}_",
        "",
        "| Metric | Count |",
        "| --- | ---: |",
        f"| Open PRs | {stats['open_prs']} ({stats['ready_prs']} ready) |",
        f"| Active Goals | {stats['active_goals']} ({stats['done_goals']} completed) |",
        f"| Docs Updated | {stats['recent_docs']} |",
        f"| Audit Events | {stats['audit_events']} |",
        "",
    ]
    if shift is not None:
        lines.extend(shift_lines(shift))

    # Pull Requests section
    lines.append("### Pull Requests")
    if not pr_list:
        lines.append("- No open pull requests.")
    else:
        for pr in pr_list[:15]:
            repo = str(pr.get("repo") or "").split("/")[-1] or "repo"
            num = pr.get("number", "?")
            title = str(pr.get("title") or "Untitled").strip()
            author = str(pr.get("author") or "unknown").strip()
            tag = "READY" if _is_pr_ready(pr) else str((pr.get("review") or {}).get("state") or "open").upper()
            lines.append(f"- **{repo} #{num}** ({tag}) — {title} (`@{author}`)")
        if len(pr_list) > 15:
            lines.append(f"- _...and {len(pr_list) - 15} more open PRs_")
    lines.append("")

    # Goals section
    lines.append("### Goals")
    if not active_goals and not done_goals:
        lines.append("- No tracked goals.")
    else:
        for g, done_c, total_c in active_goals[:12]:
            title = str(g.get("title") or "Untitled").strip()
            owner = str(g.get("owner") or "unassigned").strip()
            pct = int(round((done_c / total_c) * 100)) if total_c else 0
            lines.append(f"- **Active**: {title} — {done_c}/{total_c} ({pct}%) (`@{owner}`)")
        for g in done_goals[:8]:
            title = str(g.get("title") or "Untitled").strip()
            lines.append(f"- **Done**: {title}")
    lines.append("")

    # Health summary section
    if isinstance(health_summary, dict) and health_summary:
        lines.append("### System Health")
        for k, v in health_summary.items():
            lines.append(f"- **{k}**: {v}")
        lines.append("")

    # Recent Docs section
    lines.append("### Recent Docs")
    if not recent_docs:
        lines.append(f"- No docs updated in the last {win_hours}h.")
    else:
        for doc in recent_docs[:10]:
            name = str(doc.get("name") or doc.get("title") or doc.get("id") or "Untitled").strip()
            author = str(doc.get("updated_by") or doc.get("author") or "").strip()
            suffix = f" (`@{author}`)" if author else ""
            lines.append(f"- {name}{suffix}")
    lines.append("")

    # Recent Audit Activity section
    lines.append("### Recent Activity")
    if not audit_list:
        lines.append(f"- No audit events recorded in the last {win_hours}h.")
    else:
        refused_count = sum(1 for e in audit_list if e.get("refused"))
        if refused_count:
            lines.append(f"- **Refused actions**: {refused_count}")
        sorted_audit = sorted(audit_list, key=lambda e: _item_ts(e, "ts"), reverse=True)
        for ev in sorted_audit[:10]:
            actor = str(ev.get("actor") or "unknown").strip()
            src = str(ev.get("source") or "mcp").strip().upper()
            action = str(ev.get("action") or "action").strip()
            target = str(ev.get("target") or "").strip()
            summary = str(ev.get("summary") or "").strip()
            refused_tag = " [REFUSED]" if ev.get("refused") else ""
            detail = f" — {summary}" if summary else ""
            tgt = f" `{target}`" if target else ""
            lines.append(f"- `[{src}]` **{actor}** `{action}`{tgt}{refused_tag}{detail}")

    out = {
        "markdown": "\n".join(lines).strip() + "\n",
        "hours": win_hours,
        "generated_at": current,
        "stats": stats,
    }
    if shift is not None:
        out["shift"] = {
            "overnight_summary": str(shift.get("overnight_summary") or ""),
            "day_plan": str(shift.get("day_plan") or ""),
            "shift_hours": int(shift.get("shift_hours") or win_hours),
            "updated_by": str(shift.get("updated_by") or ""),
            "updated_at": int(shift.get("updated_at") or 0),
            "message_count": int(shift.get("message_count") or 0),
        }
    return out
