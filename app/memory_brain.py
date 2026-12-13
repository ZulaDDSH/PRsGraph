"""Shared Second Brain / Memory context system: persistent Markdown notes, tags, project scopes, and doc ingestion."""
import base64
import contextlib
import json
import os
import re
import time

import chat
import mcp_core as core

FILE = "chat-memory.json"
CATEGORIES = ("architecture", "decisions", "runbook", "specs", "context", "general")
MAX_ENTRIES = 1000
STUDY_AUTHOR = "agent:deepseek-study"  # same as study_loop.STUDY_AUTHOR
MAX_TITLE = 160
MAX_CONTENT = 32_000
MAX_TAGS = 12
TEXT_EXTS = {
    ".md", ".markdown", ".txt", ".json", ".yaml", ".yml", ".toml", ".ini", ".cfg",
    ".py", ".js", ".ts", ".css", ".html", ".cpp", ".hpp", ".c", ".h", ".cs",
    ".sh", ".ps1", ".sql", ".csv", ".log",
}
TAG_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,31}$")


def path():
    return core.host().DATA / FILE


@contextlib.contextmanager
def _locked():
    """The chat-memory.json lock, shared with the review server and the MCP server (they are separate processes)."""
    try:
        with core.file_lock(path(), shared=True):
            yield
    except core.ToolError as exc:
        raise ValueError(str(exc)) from None


def _empty():
    return {"next_id": 1, "entries": []}


def _load_unlocked():
    try:
        raw = json.loads(path().read_text(encoding="utf-8"))
    except FileNotFoundError:
        raw = {}
    except ValueError:
        raw = {}
    if not isinstance(raw, dict):
        raw = {}
    entries = raw.get("entries") if isinstance(raw.get("entries"), list) else []
    next_id = raw.get("next_id") if isinstance(raw.get("next_id"), int) and raw["next_id"] > 0 else 1
    if entries:
        next_id = max(next_id, max((int(e.get("id") or 0) for e in entries if isinstance(e, dict)), default=0) + 1)
    return {"next_id": next_id, "entries": [e for e in entries if isinstance(e, dict)]}


def _save_unlocked(data):
    p = path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, separators=(",", ":"), ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, p)


def _norm_category(val):
    c = str(val or "general").strip().lower()
    c = re.sub(r"[^a-z0-9_-]+", "-", c).strip("-")[:32]
    return c or "general"


def _norm_tags(tags):
    if tags is None:
        return []
    if isinstance(tags, str):
        parts = [p.strip().lower() for p in re.split(r"[,\s]+", tags) if p.strip()]
    elif isinstance(tags, list):
        parts = [str(p).strip().lower() for p in tags if str(p).strip()]
    else:
        raise ValueError("tags must be a list or comma-separated string")
    out = []
    for p in parts:
        cleaned = re.sub(r"[^a-z0-9._-]+", "-", p).strip("-._")[:32]
        if cleaned and TAG_RE.fullmatch(cleaned) and cleaned not in out:
            out.append(cleaned)
        if len(out) >= MAX_TAGS:
            break
    return out


def _norm_doc_ids(doc_ids):
    if doc_ids is None:
        return []
    if not isinstance(doc_ids, list):
        raise ValueError("doc_ids must be a list")
    out = []
    for raw in doc_ids:
        did = str(raw or "").strip().lower()
        if not did:
            continue
        if not chat.ATT_ID_RE.fullmatch(did):
            raise ValueError("invalid doc_id")
        if did not in out:
            out.append(did)
    return out[:10]


def _docs_map():
    with chat.CHAT_COND:
        data = chat._load_meta_unlocked()
        return {d["id"]: d for d in chat._docs_list(data)}


def _decorate(entry, docs_by_id=None, include_content=True):
    dmap = docs_by_id if docs_by_id is not None else _docs_map()
    doc_ids = [did for did in (entry.get("doc_ids") or []) if did in dmap]
    out = {
        "id": entry["id"],
        "title": entry.get("title") or "",
        "category": entry.get("category") or "general",
        "project": entry.get("project") or "",
        "tags": list(entry.get("tags") or []),
        "pinned": bool(entry.get("pinned")),
        "doc_ids": doc_ids,
        "docs": [dmap[did] for did in doc_ids],
        "created_by": entry.get("created_by") or "",
        "updated_by": entry.get("updated_by") or "",
        "created_at": int(entry.get("created_at") or 0),
        "updated_at": int(entry.get("updated_at") or 0),
        "version": int(entry.get("version") or 1),
        "char_count": len(entry.get("content") or ""),
    }
    if include_content:
        out["content"] = entry.get("content") or ""
    else:
        content = entry.get("content") or ""
        out["excerpt"] = content[:220] + ("…" if len(content) > 220 else "")
    return out


def _matches(entry, q=None, category=None, project=None, tag=None, pinned_only=False):
    if pinned_only and not entry.get("pinned"):
        return False
    if category and category != "all" and _norm_category(entry.get("category")) != _norm_category(category):
        return False
    if project and str(entry.get("project") or "").strip().lower() != str(project).strip().lower():
        return False
    if tag and str(tag).strip().lower() not in [t.lower() for t in (entry.get("tags") or [])]:
        return False
    if q:
        ql = str(q).strip().lower()
        hay = "\n".join([
            str(entry.get("title") or ""),
            str(entry.get("content") or ""),
            str(entry.get("category") or ""),
            str(entry.get("project") or ""),
            " ".join(entry.get("tags") or []),
        ]).lower()
        if ql not in hay:
            return False
    return True


def list_entries(q=None, category=None, project=None, tag=None, pinned_only=False, limit=100, include_content=True, hidden=None):
    lim = max(1, min(int(limit or 100), 300))
    dmap = _docs_map()
    with _locked():
        data = _load_unlocked()
        all_entries = [e for e in data["entries"] if not (hidden and hidden(e))]
        cats = sorted({e.get("category") or "general" for e in all_entries} | set(CATEGORIES))
        projs = sorted({str(e.get("project") or "").strip() for e in all_entries if str(e.get("project") or "").strip()})
        tags = sorted({t for e in all_entries for t in (e.get("tags") or [])})
        matched = [e for e in all_entries if _matches(e, q=q, category=category, project=project, tag=tag, pinned_only=pinned_only)]
        matched.sort(key=lambda e: (-int(bool(e.get("pinned"))), -int(e.get("updated_at") or 0), -int(e.get("id") or 0)))
        items = [_decorate(e, dmap, include_content=include_content) for e in matched[:lim]]
    return {"entries": items, "count": len(matched), "categories": cats, "projects": projs, "tags": tags}


def read_entry(entry_id):
    eid = int(entry_id)
    dmap = _docs_map()
    with _locked():
        data = _load_unlocked()
        for e in data["entries"]:
            if int(e.get("id") or 0) == eid:
                return {"entry": _decorate(e, dmap, include_content=True)}
    raise ValueError(f"memory entry #{eid} not found")


def search_entries(q, limit=25, hidden=None):
    ql = str(q or "").strip()
    if not ql:
        return list_entries(limit=limit, include_content=False, hidden=hidden)
    res = list_entries(q=ql, limit=limit, include_content=True, hidden=hidden)
    needle = ql.lower()
    out = []
    for e in res["entries"]:
        body = e.get("content") or ""
        idx = body.lower().find(needle)
        if idx >= 0:
            start = max(0, idx - 80)
            end = min(len(body), idx + len(needle) + 140)
            snippet = ("…" if start > 0 else "") + body[start:end] + ("…" if end < len(body) else "")
        else:
            snippet = body[:220] + ("…" if len(body) > 220 else "")
        item = dict(e)
        item["snippet"] = snippet
        out.append(item)
    return {"entries": out, "count": res["count"], "query": ql}


def write_entry(author, title=None, content=None, category=None, tags=None, project=None, pinned=None, doc_ids=None, entry_id=None, director=False):
    who = str(author or "").strip()[:48] or "system"
    banned, reason = chat.is_banned_caller(who)
    if banned:
        raise ValueError(f"access denied: {reason}")
    if chat.is_lockdown() and not director:
        raise ValueError("workspace is in Director lockdown (read-only for non-directors)")
    now = int(time.time())
    with _locked():
        data = _load_unlocked()
        if entry_id is not None:
            eid = int(entry_id)
            target = next((e for e in data["entries"] if int(e.get("id") or 0) == eid), None)
            if not target:
                raise ValueError(f"memory entry #{eid} not found")
            if target.get("pinned") and not director and target.get("created_by") != who:
                raise ValueError("only a Director or the author can modify a pinned memory")
            if title is not None:
                t = str(title).strip()
                if not t or len(t) > MAX_TITLE:
                    raise ValueError(f"title must be 1-{MAX_TITLE} characters")
                target["title"] = t
            if content is not None:
                c = str(content)
                if len(c) > MAX_CONTENT:
                    raise ValueError(f"content max {MAX_CONTENT} characters")
                target["content"] = c
            if category is not None:
                target["category"] = _norm_category(category)
            if tags is not None:
                target["tags"] = _norm_tags(tags)
            if project is not None:
                target["project"] = str(project).strip()[:60]
            if pinned is not None:
                target["pinned"] = bool(pinned)
            if doc_ids is not None:
                target["doc_ids"] = _norm_doc_ids(doc_ids)
            target["updated_by"] = who
            target["updated_at"] = now
            target["version"] = int(target.get("version") or 1) + 1
            entry = target
        else:
            t = str(title or "").strip()
            if not t or len(t) > MAX_TITLE:
                raise ValueError(f"title must be 1-{MAX_TITLE} characters")
            c = str(content or "")
            if len(c) > MAX_CONTENT:
                raise ValueError(f"content max {MAX_CONTENT} characters")
            eid = data["next_id"]
            data["next_id"] = eid + 1
            entry = {
                "id": eid,
                "title": t,
                "content": c,
                "category": _norm_category(category),
                "project": str(project or "").strip()[:60],
                "tags": _norm_tags(tags),
                "pinned": bool(pinned),
                "doc_ids": _norm_doc_ids(doc_ids),
                "created_by": who,
                "updated_by": who,
                "created_at": now,
                "updated_at": now,
                "version": 1,
            }
            data["entries"].append(entry)
            if len(data["entries"]) > MAX_ENTRIES:
                unpinned = [e for e in data["entries"] if not e.get("pinned")]
                unpinned = [e for e in unpinned if e.get("created_by") == STUDY_AUTHOR] or unpinned
                if unpinned:
                    oldest = min(unpinned, key=lambda e: int(e.get("updated_at") or 0))
                    data["entries"].remove(oldest)
        _save_unlocked(data)
    return {"entry": _decorate(entry, include_content=True)}


def delete_entry(caller, entry_id, director=False):
    who = str(caller or "").strip()[:48]
    banned, reason = chat.is_banned_caller(who)
    if banned:
        raise ValueError(f"access denied: {reason}")
    if chat.is_lockdown() and not director:
        raise ValueError("workspace is in Director lockdown (read-only for non-directors)")
    eid = int(entry_id)
    with _locked():
        data = _load_unlocked()
        idx = next((i for i, e in enumerate(data["entries"]) if int(e.get("id") or 0) == eid), None)
        if idx is None:
            raise ValueError(f"memory entry #{eid} not found")
        if data["entries"][idx].get("pinned") and not director and data["entries"][idx].get("created_by") != who:
            raise ValueError("only a Director or the author can delete a pinned memory")
        removed = data["entries"].pop(idx)
        _save_unlocked(data)
    return {"deleted": eid, "title": removed.get("title") or ""}


def _extract_doc_markdown(filename, raw_bytes, url, text=None):
    ext = os.path.splitext(filename or "")[1].lower()
    if text is not None:
        body = str(text)
    elif ext in TEXT_EXTS:
        body = raw_bytes.decode("utf-8", errors="replace")
    else:
        return f"Uploaded document: [{filename}]({url}) (`{len(raw_bytes)} bytes`)."
    if len(body) > MAX_CONTENT - 200:
        body = body[:MAX_CONTENT - 200] + f"\n\n…*(truncated in preview; full file: [{filename}]({url}))*"
    return body


def upload_doc(caller, filename, content_base64=None, text=None, mime_type=None, title=None, category="specs", project="", tags=None, pinned=False):
    upload = chat.save_upload(caller, filename=filename, content_base64=content_base64, text=text, mime_type=mime_type)
    if text is not None:
        raw_bytes = str(text).encode("utf-8")
    else:
        payload = str(content_base64 or "").strip()
        if payload.startswith("data:") and "," in payload:
            payload = payload.split(",", 1)[1]
        raw_bytes = base64.b64decode(payload, validate=False)
    body = _extract_doc_markdown(upload["name"], raw_bytes, upload["url"], text=text)
    entry_title = str(title or upload["name"]).strip()[:MAX_TITLE]
    created = write_entry(
        caller,
        title=entry_title,
        content=body,
        category=category or "specs",
        tags=tags,
        project=project or "",
        pinned=bool(pinned),
        doc_ids=[upload["id"]],
    )
    return {"entry": created["entry"], "upload": upload}


def promote_doc(caller, doc_id, title=None, category="specs", project="", tags=None, pinned=False):
    did = str(doc_id or "").strip().lower()
    mime, raw_bytes, fname = chat.read_upload(did)
    url = f"/review/api/chat/file?id={did}"
    body = _extract_doc_markdown(fname, raw_bytes, url)
    entry_title = str(title or fname).strip()[:MAX_TITLE]
    created = write_entry(
        caller,
        title=entry_title,
        content=body,
        category=category or "specs",
        tags=tags,
        project=project or "",
        pinned=bool(pinned),
        doc_ids=[did],
    )
    return {"entry": created["entry"]}


def sync_from_docs(caller):
    docs = chat.list_docs().get("docs") or []
    with _locked():
        existing = {did for e in _load_unlocked()["entries"] for did in (e.get("doc_ids") or [])}
    imported = []
    for d in docs:
        did = d.get("id")
        if not did or did in existing:
            continue
        try:
            res = promote_doc(caller, did, category="specs")
            imported.append(res["entry"])
            existing.add(did)
        except Exception:
            continue
    return {"imported": len(imported), "entries": imported}
