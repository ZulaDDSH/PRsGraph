"""Owner-only live visual Progress Flow & Dev Hive board (/review/flow) with MCP agent controls.

Supports multiple graphs/boards (the default live Goals+PRs board plus custom graphs),
editable descriptions on any node (Goal or Custom), full UI + MCP node/edge CRUD,
and an interactive infinite pannable/zoomable graph-grid canvas.
"""
import hmac
import json
import os
import re
import secrets
import threading
import time
import uuid
from pathlib import Path

from goals import clean_path

_LOCK = threading.Lock()
DATA_FILE = None  # optional override for tests
PULSE_TTL = 4 * 3600  # 4 hours
MAX_BOARDS = 24
MAX_NODES = 80
MAX_EDGES = 160
MAX_PULSES = 60
DEFAULT_BOARD = "main"
VALID_STATUSES = ("working", "done", "blocked", "waiting", "idle")
VALID_EDGE_KINDS = ("active", "done", "waiting")


def _path():
    if DATA_FILE is not None:
        return Path(DATA_FILE)
    base = Path(os.environ.get("DATA_DIR") or os.environ.get("WORK_DIR") or "/work")
    return base / "flow-board.json"


def _clean_id(val):
    return re.sub(r"[^A-Za-z0-9_.-]+", "-", str(val or "").strip())[:64].strip("-")


def _blank_board(bid, name, include_goals=False, updated_at=0):
    return {
        "id": bid,
        "name": str(name or bid).strip()[:80] or bid,
        "include_goals": bool(include_goals),
        "archived": False,
        "share_token": "",
        "nodes": [],
        "edges": [],
        "hidden": [],
        "notes": {},
        "node_docs": {},
        "node_folders": {},
        "positions": {},
        "pulses": [],
        "updated_at": float(updated_at or 0),
    }


def _normalize_board(bid, raw):
    if not isinstance(raw, dict):
        raw = {}
    default_name = "Live Progress (Goals & PRs)" if bid == DEFAULT_BOARD else bid
    default_inc = bid == DEFAULT_BOARD
    notes_raw = raw.get("notes") if isinstance(raw.get("notes"), dict) else {}
    notes = {str(k)[:64]: str(v)[:2000] for k, v in notes_raw.items() if str(k).strip() and str(v or "").strip()}
    pos_raw = raw.get("positions") if isinstance(raw.get("positions"), dict) else {}
    positions = {}
    for k, v in pos_raw.items():
        if str(k).strip() and isinstance(v, dict) and "x" in v and "y" in v:
            try:
                positions[str(k)[:64]] = {"x": round(float(v["x"]), 1), "y": round(float(v["y"]), 1)}
            except (TypeError, ValueError):
                pass
    nd_raw = raw.get("node_docs") if isinstance(raw.get("node_docs"), dict) else {}
    node_docs = {
        str(k)[:64]: [str(x).strip()[:64] for x in v if str(x).strip()][:16]
        for k, v in nd_raw.items() if str(k).strip() and isinstance(v, list)
    }
    nf_raw = raw.get("node_folders") if isinstance(raw.get("node_folders"), dict) else {}
    node_folders = {
        str(k)[:64]: [str(x).strip().replace("\\", "/").strip("/")[:140] for x in v if str(x).strip()][:8]
        for k, v in nf_raw.items() if str(k).strip() and isinstance(v, list)
    }
    return {
        "id": bid,
        "name": str(raw.get("name") or default_name).strip()[:80] or default_name,
        "include_goals": bool(raw.get("include_goals", default_inc)),
        "archived": False if bid == DEFAULT_BOARD else bool(raw.get("archived", False)),
        "share_token": str(raw.get("share_token") or "").strip()[:64],
        "nodes": [n for n in (raw.get("nodes") or ()) if isinstance(n, dict) and n.get("id")],
        "edges": [e for e in (raw.get("edges") or ()) if isinstance(e, dict) and e.get("from") and e.get("to")],
        "hidden": [str(x) for x in (raw.get("hidden") or ()) if str(x).strip()],
        "notes": notes,
        "node_docs": node_docs,
        "node_folders": node_folders,
        "positions": positions,
        "pulses": [x for x in (raw.get("pulses") or ()) if isinstance(x, dict) and x.get("agent")],
        "updated_at": float(raw.get("updated_at") or 0),
    }


def _load_store_unlocked():
    p = _path()
    try:
        raw = json.loads(p.read_text(encoding="utf-8")) if p.is_file() else {}
    except (OSError, ValueError):
        raw = {}
    if not isinstance(raw, dict):
        raw = {}
    boards = {}
    if isinstance(raw.get("boards"), dict):
        for bid, bdata in raw["boards"].items():
            cid = _clean_id(bid)
            if cid:
                boards[cid] = _normalize_board(cid, bdata)
    elif any(k in raw for k in ("nodes", "edges", "hidden", "pulses", "notes")):
        # Migrate legacy single-board file into "main"
        boards[DEFAULT_BOARD] = _normalize_board(DEFAULT_BOARD, raw)
    if DEFAULT_BOARD not in boards:
        boards[DEFAULT_BOARD] = _blank_board(DEFAULT_BOARD, "Live Progress (Goals & PRs)", include_goals=True)
    return {"boards": boards}


def _save_store_unlocked(store):
    p = _path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(store, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, p)


def _get_board_unlocked(store, board_id=DEFAULT_BOARD):
    bid = _clean_id(board_id) or DEFAULT_BOARD
    b = store["boards"].get(bid)
    if b is None:
        raise ValueError(f"graph '{bid}' not found")
    return b


def list_boards(include_archived=True):
    with _LOCK:
        store = _load_store_unlocked()
    items = []
    for bid, b in store["boards"].items():
        if not include_archived and b.get("archived"):
            continue
        items.append({
            "id": bid,
            "name": b["name"],
            "include_goals": b["include_goals"],
            "archived": bool(b.get("archived", False)),
            "node_count": len(b["nodes"]),
            "edge_count": len(b["edges"]),
            "updated_at": b["updated_at"],
        })
    items.sort(key=lambda x: (x["id"] != DEFAULT_BOARD, x["archived"], x["name"].lower()))
    return items


def create_board(name, board_id=None, include_goals=False, now=None):
    title = str(name or "").strip()[:80]
    if not title:
        raise ValueError("graph name is required")
    slug = _clean_id(board_id) if board_id else (_clean_id(title.lower()) or ("graph-" + uuid.uuid4().hex[:6]))
    if not slug or slug == DEFAULT_BOARD:
        slug = "graph-" + uuid.uuid4().hex[:6]
    ts = float(time.time() if now is None else now)
    with _LOCK:
        store = _load_store_unlocked()
        if len(store["boards"]) >= MAX_BOARDS:
            raise ValueError(f"maximum {MAX_BOARDS} graphs reached")
        if slug in store["boards"]:
            slug = f"{slug[:52]}-{uuid.uuid4().hex[:4]}"
        b = _blank_board(slug, title, include_goals=bool(include_goals), updated_at=ts)
        store["boards"][slug] = b
        _save_store_unlocked(store)
    return {"id": b["id"], "name": b["name"], "include_goals": b["include_goals"], "updated_at": ts}


def archive_board(board_id, archived=True):
    bid = _clean_id(board_id)
    if not bid or bid == DEFAULT_BOARD:
        raise ValueError("cannot archive the default main graph")
    with _LOCK:
        store = _load_store_unlocked()
        b = store["boards"].get(bid)
        if b is None:
            raise ValueError(f"graph '{bid}' not found")
        b["archived"] = bool(archived)
        b["updated_at"] = time.time()
        _save_store_unlocked(store)
    return {"id": bid, "archived": bool(archived)}


def share_board(board_id, enable=True):
    bid = _clean_id(board_id) or DEFAULT_BOARD
    with _LOCK:
        store = _load_store_unlocked()
        b = _get_board_unlocked(store, bid)
        if enable:
            if not b.get("share_token"):
                b["share_token"] = secrets.token_urlsafe(18)
        else:
            b["share_token"] = ""
        b["updated_at"] = time.time()
        tok = b["share_token"]
        _save_store_unlocked(store)
    return {"id": bid, "share_token": tok, "share_path": f"/review/flow/s/{tok}" if tok else ""}


def find_board_by_share_token(token):
    tok = str(token or "").strip()
    if len(tok) < 12:
        return None
    with _LOCK:
        store = _load_store_unlocked()
    for bid, b in store["boards"].items():
        st = str(b.get("share_token") or "")
        if st and hmac.compare_digest(st, tok):
            return bid
    return None


def move_node(node_id, x, y, board_id=DEFAULT_BOARD):
    nid = str(node_id or "").strip()[:64]
    if not nid:
        raise ValueError("id is required")
    px = round(float(x), 1)
    py = round(float(y), 1)
    with _LOCK:
        store = _load_store_unlocked()
        b = _get_board_unlocked(store, board_id)
        b["positions"][nid] = {"x": px, "y": py}
        b["updated_at"] = time.time()
        _save_store_unlocked(store)
    return {"id": nid, "x": px, "y": py}


def set_positions(positions, board_id=DEFAULT_BOARD):
    if not isinstance(positions, dict):
        raise ValueError("positions must be an object mapping node id to {x, y}")
    cleaned = {}
    for k, v in positions.items():
        if str(k).strip() and isinstance(v, dict) and "x" in v and "y" in v:
            cleaned[str(k)[:64]] = {"x": round(float(v["x"]), 1), "y": round(float(v["y"]), 1)}
    with _LOCK:
        store = _load_store_unlocked()
        b = _get_board_unlocked(store, board_id)
        b["positions"] = cleaned
        b["updated_at"] = time.time()
        _save_store_unlocked(store)
    return cleaned


def reset_layout(board_id=DEFAULT_BOARD):
    with _LOCK:
        store = _load_store_unlocked()
        b = _get_board_unlocked(store, board_id)
        b["positions"] = {}
        b["updated_at"] = time.time()
        _save_store_unlocked(store)
    return True


def delete_board(board_id):
    bid = _clean_id(board_id)
    if not bid or bid == DEFAULT_BOARD:
        raise ValueError("cannot delete the default main graph")
    with _LOCK:
        store = _load_store_unlocked()
        if bid not in store["boards"]:
            return False
        del store["boards"][bid]
        _save_store_unlocked(store)
    return True


def record_pulse(agent, dev="", goal_id="", status="working", note="", target_id="", board_id=DEFAULT_BOARD, now=None):
    ag = str(agent or "").strip()[:64]
    if not ag:
        raise ValueError("agent is required")
    st = str(status or "working").strip().lower()
    if st not in VALID_STATUSES:
        raise ValueError(f"status must be one of: {', '.join(VALID_STATUSES)}")
    ts = float(time.time() if now is None else now)
    entry = {
        "agent": ag,
        "dev": str(dev or "").strip().lstrip("@")[:64],
        "goal_id": str(goal_id or "").strip()[:64],
        "target_id": str(target_id or "").strip()[:64],
        "status": st,
        "note": str(note or "").strip()[:400],
        "ts": ts,
    }
    with _LOCK:
        store = _load_store_unlocked()
        b = _get_board_unlocked(store, board_id)
        cutoff = ts - PULSE_TTL
        pulses = [x for x in b["pulses"] if float(x.get("ts") or 0) >= cutoff and x.get("agent", "").lower() != ag.lower()]
        pulses.insert(0, entry)
        b["pulses"] = pulses[:MAX_PULSES]
        b["updated_at"] = ts
        _save_store_unlocked(store)
    return entry


def _extract_folders(raw_folders=None, note="", code_scope=None, blueprint=None):
    """Collect deduplicated repo folder paths from explicit folders, goal code_scope, blueprint, and note text."""
    seen = set()
    out = []

    def _add(path_str):
        p = str(path_str or "").strip().replace("\\", "/").lstrip("`\"'()[],;:").rstrip("`\"'()[].,;:")
        p = clean_path(re.sub(r":\d+$", "", p))
        if not p or "://" in p or len(p) > 140:
            return
        # If it looks like a file path with an extension, take its parent folder
        if "/" in p and re.search(r"\.[A-Za-z0-9]{1,8}$", p):
            p = p.rsplit("/", 1)[0]
        if not p or p.lower() in seen:
            return
        seen.add(p.lower())
        out.append(p)

    for f in (raw_folders or ()):
        _add(f)
    if isinstance(code_scope, dict):
        for f in (code_scope.get("paths") or ()):
            _add(f)
    elif isinstance(code_scope, (list, tuple)):
        for f in code_scope:
            _add(f)
    if isinstance(blueprint, dict):
        for key in ("must_exist", "must_remove"):
            for f in (blueprint.get(key) or ()):
                _add(f)
        for pair in (blueprint.get("must_connect") or ()):
            if isinstance(pair, (list, tuple)):
                for f in pair[:2]:
                    _add(f)
            elif isinstance(pair, dict):
                _add(pair.get("from"))
                _add(pair.get("to"))
    if note:
        for m in re.finditer(r"`([A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)+(?:\.[A-Za-z0-9]{1,8})?)`|(?<![\w.-])([A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)+\.[A-Za-z0-9]{1,8})\b", str(note)):
            _add(m.group(1) or m.group(2))
    return out[:8]


def upsert_node(node_id, title, dev="", stage=0, progress=0, status="working", note="", depends_on=None, priority="", folders=None, docs=None, board_id=DEFAULT_BOARD, now=None):
    nid = _clean_id(node_id) or ("node-" + uuid.uuid4().hex[:8])
    t = str(title or "").strip()[:160]
    if not t:
        raise ValueError("title is required")
    st = str(status or "working").strip().lower()
    if st not in VALID_STATUSES:
        st = "working"
    pct = max(0, min(100, int(progress or 0)))
    stg = max(0, min(8, int(stage or 0)))
    deps = [str(x).strip()[:64] for x in (depends_on or ()) if str(x).strip()][:12]
    flds = [str(x).strip().replace("\\", "/").strip("/")[:140] for x in (folders or ()) if str(x).strip()][:8]
    doc_ids = [str(x).strip()[:64] for x in (docs or ()) if str(x).strip()][:16]
    prio = str(priority or "").strip().lower()[:16]
    ts = float(time.time() if now is None else now)
    node = {
        "id": nid,
        "title": t,
        "dev": str(dev or "").strip().lstrip("@")[:64] or "Unassigned",
        "stage": stg,
        "progress": pct,
        "status": st,
        "priority": prio,
        "note": _clean_note(note),
        "folders": flds,
        "docs": doc_ids,
        "depends_on": deps,
        "custom": True,
        "updated_at": ts,
    }
    with _LOCK:
        store = _load_store_unlocked()
        b = _get_board_unlocked(store, board_id)
        nodes = [n for n in b["nodes"] if n.get("id") != nid]
        nodes.append(node)
        b["nodes"] = nodes[:MAX_NODES]
        b["updated_at"] = ts
        _save_store_unlocked(store)
    return node


def create_node(title, node_id=None, dev="", stage=0, progress=0, status="working", note="", depends_on=None, priority="", folders=None, docs=None, board_id=DEFAULT_BOARD, now=None):
    nid = _clean_id(node_id) if node_id else ("node-" + uuid.uuid4().hex[:8])
    if not nid:
        raise ValueError("invalid node id")
    with _LOCK:
        store = _load_store_unlocked()
        b = _get_board_unlocked(store, board_id)
        if any(n.get("id") == nid for n in b["nodes"]):
            raise ValueError(f"node '{nid}' already exists; use update_node or upsert")
    return upsert_node(nid, title, dev=dev, stage=stage, progress=progress, status=status, note=note, depends_on=depends_on, priority=priority, folders=folders, docs=docs, board_id=board_id, now=now)


def update_node(node_id, title=None, dev=None, stage=None, progress=None, status=None, note=None, depends_on=None, priority=None, folders=None, docs=None, board_id=DEFAULT_BOARD, now=None):
    nid = _clean_id(node_id)
    if not nid:
        raise ValueError("id is required")
    ts = float(time.time() if now is None else now)
    with _LOCK:
        store = _load_store_unlocked()
        b = _get_board_unlocked(store, board_id)
        target = next((n for n in b["nodes"] if n.get("id") == nid), None)
        if target is None:
            raise ValueError(f"custom node '{nid}' not found")
        if title is not None:
            t = str(title).strip()[:160]
            if not t:
                raise ValueError("title cannot be empty")
            target["title"] = t
        if dev is not None:
            target["dev"] = str(dev).strip().lstrip("@")[:64] or "Unassigned"
        if stage is not None:
            target["stage"] = max(0, min(8, int(stage)))
        if progress is not None:
            target["progress"] = max(0, min(100, int(progress)))
        if status is not None:
            st = str(status).strip().lower()
            if st not in VALID_STATUSES:
                raise ValueError(f"status must be one of: {', '.join(VALID_STATUSES)}")
            target["status"] = st
        if note is not None:
            target["note"] = str(note).strip()[:1000]
        if depends_on is not None:
            target["depends_on"] = [str(x).strip()[:64] for x in depends_on if str(x).strip()][:12]
        if priority is not None:
            target["priority"] = str(priority).strip().lower()[:16]
        if folders is not None:
            target["folders"] = [str(x).strip().replace("\\", "/").strip("/")[:140] for x in folders if str(x).strip()][:8]
        if docs is not None:
            target["docs"] = [str(x).strip()[:64] for x in docs if str(x).strip()][:16]
        target["updated_at"] = ts
        b["updated_at"] = ts
        _save_store_unlocked(store)
        return dict(target)


def _clean_note(val):
    s = str(val or "").replace("\\r\\n", "\n").replace("\\n", "\n").replace("\r\n", "\n")
    return s.strip()[:2000]


def set_node_note(node_id, note, board_id=DEFAULT_BOARD, now=None):
    """Save or clear a description/note on ANY node (custom node or auto-imported Goal node)."""
    nid = str(node_id or "").strip()[:64]
    if not nid:
        raise ValueError("id is required")
    text = _clean_note(note)
    ts = float(time.time() if now is None else now)
    with _LOCK:
        store = _load_store_unlocked()
        b = _get_board_unlocked(store, board_id)
        custom = next((n for n in b["nodes"] if n.get("id") == nid), None)
        if custom is not None:
            custom["note"] = text
            custom["updated_at"] = ts
        else:
            if text:
                b["notes"][nid] = text
            else:
                b["notes"].pop(nid, None)
        b["updated_at"] = ts
        _save_store_unlocked(store)
    return {"id": nid, "note": text}


def attach_doc(node_id, doc_id, board_id=DEFAULT_BOARD):
    nid = str(node_id or "").strip()[:64]
    did = str(doc_id or "").strip()[:64]
    if not nid or not did:
        raise ValueError("id and doc_id are required")
    with _LOCK:
        store = _load_store_unlocked()
        b = _get_board_unlocked(store, board_id)
        cur = list(b["node_docs"].get(nid) or [])
        if did not in cur:
            cur.append(did)
        b["node_docs"][nid] = cur[:16]
        b["updated_at"] = time.time()
        _save_store_unlocked(store)
    return {"id": nid, "docs": b["node_docs"][nid]}


def detach_doc(node_id, doc_id, board_id=DEFAULT_BOARD):
    nid = str(node_id or "").strip()[:64]
    did = str(doc_id or "").strip()[:64]
    if not nid or not did:
        return False
    with _LOCK:
        store = _load_store_unlocked()
        b = _get_board_unlocked(store, board_id)
        changed = False
        if nid in b["node_docs"] and did in b["node_docs"][nid]:
            b["node_docs"][nid] = [x for x in b["node_docs"][nid] if x != did]
            if not b["node_docs"][nid]:
                b["node_docs"].pop(nid, None)
            changed = True
        for n in b["nodes"]:
            if n.get("id") == nid and isinstance(n.get("docs"), list) and did in n["docs"]:
                n["docs"] = [x for x in n["docs"] if x != did]
                changed = True
        if changed:
            b["updated_at"] = time.time()
            _save_store_unlocked(store)
    return changed


def add_folder(node_id, folder, board_id=DEFAULT_BOARD):
    nid = str(node_id or "").strip()[:64]
    fp = clean_path(folder)[:140]
    if not nid or not fp.strip("./"):
        raise ValueError("id and folder are required")
    with _LOCK:
        store = _load_store_unlocked()
        b = _get_board_unlocked(store, board_id)
        custom = next((n for n in b["nodes"] if n.get("id") == nid), None)
        if custom is not None:
            cur = list(custom.get("folders") or [])
            if fp not in cur:
                cur.append(fp)
            custom["folders"] = cur[:8]
            res = custom["folders"]
        else:
            cur = list(b["node_folders"].get(nid) or [])
            if fp not in cur:
                cur.append(fp)
            b["node_folders"][nid] = cur[:8]
            res = b["node_folders"][nid]
        b["updated_at"] = time.time()
        _save_store_unlocked(store)
    return {"id": nid, "folders": res}


def remove_folder(node_id, folder, board_id=DEFAULT_BOARD):
    nid = str(node_id or "").strip()[:64]
    fp = clean_path(folder)[:140]
    if not nid or not fp:
        return False
    with _LOCK:
        store = _load_store_unlocked()
        b = _get_board_unlocked(store, board_id)
        changed = False
        if nid in b["node_folders"] and fp in b["node_folders"][nid]:
            b["node_folders"][nid] = [x for x in b["node_folders"][nid] if x != fp]
            if not b["node_folders"][nid]:
                b["node_folders"].pop(nid, None)
            changed = True
        for n in b["nodes"]:
            if n.get("id") == nid and isinstance(n.get("folders"), list) and fp in n["folders"]:
                n["folders"] = [x for x in n["folders"] if x != fp]
                changed = True
        if changed:
            b["updated_at"] = time.time()
            _save_store_unlocked(store)
    return changed


def remove_node(node_id, board_id=DEFAULT_BOARD):
    nid = _clean_id(node_id)
    if not nid:
        return False
    with _LOCK:
        store = _load_store_unlocked()
        b = _get_board_unlocked(store, board_id)
        before = len(b["nodes"])
        b["nodes"] = [n for n in b["nodes"] if n.get("id") != nid]
        if len(b["nodes"]) == before:
            return False
        for n in b["nodes"]:
            if isinstance(n.get("depends_on"), list):
                n["depends_on"] = [d for d in n["depends_on"] if d != nid]
        b["edges"] = [e for e in b["edges"] if e.get("from") != nid and e.get("to") != nid]
        b["updated_at"] = time.time()
        _save_store_unlocked(store)
    return True


def add_edge(src, dst, kind="active", label="", board_id=DEFAULT_BOARD, now=None):
    a = str(src or "").strip()[:64]
    b_id = str(dst or "").strip()[:64]
    if not a or not b_id or a == b_id:
        raise ValueError("distinct 'from' and 'to' node ids are required")
    k = str(kind or "active").strip().lower()
    if k not in VALID_EDGE_KINDS:
        raise ValueError(f"kind must be one of: {', '.join(VALID_EDGE_KINDS)}")
    ts = float(time.time() if now is None else now)
    edge = {"from": a, "to": b_id, "kind": k, "label": str(label or "").strip()[:80], "updated_at": ts}
    with _LOCK:
        store = _load_store_unlocked()
        bd = _get_board_unlocked(store, board_id)
        edges = [e for e in bd["edges"] if not (e.get("from") == a and e.get("to") == b_id)]
        edges.append(edge)
        bd["edges"] = edges[:MAX_EDGES]
        bd["updated_at"] = ts
        _save_store_unlocked(store)
    return edge


def remove_edge(src, dst, board_id=DEFAULT_BOARD):
    a = str(src or "").strip()[:64]
    b_id = str(dst or "").strip()[:64]
    with _LOCK:
        store = _load_store_unlocked()
        bd = _get_board_unlocked(store, board_id)
        before = len(bd["edges"])
        bd["edges"] = [e for e in bd["edges"] if not (e.get("from") == a and e.get("to") == b_id)]
        if len(bd["edges"]) == before:
            return False
        bd["updated_at"] = time.time()
        _save_store_unlocked(store)
    return True


def hide_node(node_id, board_id=DEFAULT_BOARD):
    nid = str(node_id or "").strip()[:64]
    if not nid:
        raise ValueError("id is required")
    with _LOCK:
        store = _load_store_unlocked()
        bd = _get_board_unlocked(store, board_id)
        if nid not in bd["hidden"]:
            bd["hidden"].append(nid)
            bd["updated_at"] = time.time()
            _save_store_unlocked(store)
    return True


def unhide_node(node_id, board_id=DEFAULT_BOARD):
    nid = str(node_id or "").strip()[:64]
    with _LOCK:
        store = _load_store_unlocked()
        bd = _get_board_unlocked(store, board_id)
        if nid == "*":
            if not bd["hidden"]:
                return False
            bd["hidden"] = []
            bd["updated_at"] = time.time()
            _save_store_unlocked(store)
            return True
        if nid not in bd["hidden"]:
            return False
        bd["hidden"] = [x for x in bd["hidden"] if x != nid]
        bd["updated_at"] = time.time()
        _save_store_unlocked(store)
    return True


def remove_pulse(agent, board_id=DEFAULT_BOARD):
    ag = str(agent or "").strip().lower()
    if not ag:
        return False
    with _LOCK:
        store = _load_store_unlocked()
        bd = _get_board_unlocked(store, board_id)
        before = len(bd["pulses"])
        bd["pulses"] = [p for p in bd["pulses"] if str(p.get("agent") or "").lower() != ag]
        if len(bd["pulses"]) == before:
            return False
        bd["updated_at"] = time.time()
        _save_store_unlocked(store)
    return True


def clear_nodes(board_id=DEFAULT_BOARD):
    with _LOCK:
        store = _load_store_unlocked()
        bd = _get_board_unlocked(store, board_id)
        bd["nodes"] = []
        bd["edges"] = []
        bd["updated_at"] = time.time()
        _save_store_unlocked(store)
    return True


def clear_pulses(board_id=DEFAULT_BOARD):
    with _LOCK:
        store = _load_store_unlocked()
        bd = _get_board_unlocked(store, board_id)
        bd["pulses"] = []
        bd["updated_at"] = time.time()
        _save_store_unlocked(store)
    return True


def dispatch_action(body, default_agent="owner"):
    """Unified action router used by both POST /review/api/flow (UI) and MCP tools."""
    args = body if isinstance(body, dict) else {}
    action = str(args.get("action") or "pulse").strip().lower()
    board_id = str(args.get("board") or DEFAULT_BOARD).strip() or DEFAULT_BOARD
    if action == "create_board":
        return {"ok": True, "board": create_board(args.get("name") or args.get("title"), board_id=args.get("id"), include_goals=bool(args.get("include_goals")))}
    if action == "archive_board":
        return {"ok": True, **archive_board(args.get("id") or board_id, archived=True)}
    if action == "unarchive_board":
        return {"ok": True, **archive_board(args.get("id") or board_id, archived=False)}
    if action == "share_board":
        return {"ok": True, **share_board(args.get("id") or board_id, enable=True)}
    if action == "unshare_board":
        return {"ok": True, **share_board(args.get("id") or board_id, enable=False)}
    if action == "move_node":
        return {"ok": True, "position": move_node(args.get("id"), args.get("x"), args.get("y"), board_id=board_id)}
    if action == "set_positions":
        return {"ok": True, "positions": set_positions(args.get("positions"), board_id=board_id)}
    if action == "reset_layout":
        return {"ok": reset_layout(board_id=board_id)}
    if action == "delete_board":
        return {"ok": delete_board(args.get("id") or board_id)}
    if action == "list_boards":
        return {"ok": True, "boards": list_boards()}
    if action == "pulse":
        return {"ok": True, "pulse": record_pulse(
            args.get("agent") or default_agent,
            dev=args.get("dev") or "",
            goal_id=args.get("goal_id") or "",
            status=args.get("status") or "working",
            note=args.get("note") or "",
            target_id=args.get("target_id") or "",
            board_id=board_id,
        )}
    if action == "remove_pulse":
        return {"ok": remove_pulse(args.get("agent") or default_agent, board_id=board_id)}
    if action == "create_node":
        return {"ok": True, "node": create_node(
            args.get("title"),
            node_id=args.get("id"),
            dev=args.get("dev") or "",
            stage=args.get("stage", 0),
            progress=args.get("progress", 0),
            status=args.get("status") or "working",
            note=args.get("note") or "",
            depends_on=args.get("depends_on"),
            priority=args.get("priority") or "",
            folders=args.get("folders"),
            docs=args.get("docs"),
            board_id=board_id,
        )}
    if action == "node":
        return {"ok": True, "node": upsert_node(
            args.get("id"), args.get("title"),
            dev=args.get("dev") or "",
            stage=args.get("stage", 0),
            progress=args.get("progress", 0),
            status=args.get("status") or "working",
            note=args.get("note") or "",
            depends_on=args.get("depends_on"),
            priority=args.get("priority") or "",
            folders=args.get("folders"),
            docs=args.get("docs"),
            board_id=board_id,
        )}
    if action == "update_node":
        return {"ok": True, "node": update_node(
            args.get("id"),
            title=args.get("title"),
            dev=args.get("dev"),
            stage=args.get("stage"),
            progress=args.get("progress"),
            status=args.get("status"),
            note=args.get("note"),
            depends_on=args.get("depends_on"),
            priority=args.get("priority"),
            folders=args.get("folders"),
            docs=args.get("docs"),
            board_id=board_id,
        )}
    if action == "attach_doc":
        return {"ok": True, **attach_doc(args.get("id"), args.get("doc_id"), board_id=board_id)}
    if action == "detach_doc":
        return {"ok": detach_doc(args.get("id"), args.get("doc_id"), board_id=board_id)}
    if action == "add_folder":
        return {"ok": True, **add_folder(args.get("id"), args.get("folder"), board_id=board_id)}
    if action == "remove_folder":
        return {"ok": remove_folder(args.get("id"), args.get("folder"), board_id=board_id)}
    if action == "set_note":
        return {"ok": True, **set_node_note(args.get("id"), args.get("note") or "", board_id=board_id)}
    if action in ("remove_node", "delete_node"):
        return {"ok": remove_node(args.get("id"), board_id=board_id)}
    if action in ("connect", "add_edge"):
        return {"ok": True, "edge": add_edge(
            args.get("from") or args.get("goal_id"),
            args.get("to") or args.get("target_id"),
            kind=args.get("kind") or "active",
            label=args.get("label") or "",
            board_id=board_id,
        )}
    if action in ("disconnect", "remove_edge"):
        return {"ok": remove_edge(
            args.get("from") or args.get("goal_id"),
            args.get("to") or args.get("target_id"),
            board_id=board_id,
        )}
    if action == "hide_node":
        return {"ok": hide_node(args.get("id") or args.get("goal_id"), board_id=board_id)}
    if action == "unhide_node":
        return {"ok": unhide_node(args.get("id") or args.get("goal_id"), board_id=board_id)}
    if action == "clear_nodes":
        return {"ok": clear_nodes(board_id=board_id)}
    if action == "clear_pulses":
        return {"ok": clear_pulses(board_id=board_id)}
    raise ValueError("unknown flow action")


def _goal_owner(g):
    explicit = str(g.get("owner") or "").strip().lstrip("@").strip()
    if explicit:
        return explicit
    m = re.search(r"\[owner:\s*@?([^\]]+)\]", str(g.get("title") or ""), re.IGNORECASE)
    return m.group(1).strip().lstrip("@").strip() if m else "Unassigned"


def _clean_title(g):
    own = _goal_owner(g)
    t = str(g.get("title") or "")
    if own and own != "Unassigned":
        t = re.sub(r"\s*\[owner:\s*@?[^\]]+\]\s*", " ", t, flags=re.IGNORECASE).strip()
    return t or str(g.get("title") or "(untitled)")


def get_board_state(goals, prs, board_id=DEFAULT_BOARD, now=None, shared_view=False, docs=None):
    """Build the unified live Progress Flow graph for the requested board."""
    ts = float(time.time() if now is None else now)
    bid = _clean_id(board_id) or DEFAULT_BOARD
    with _LOCK:
        store = _load_store_unlocked()
        if bid not in store["boards"]:
            bid = DEFAULT_BOARD
        saved = store["boards"][bid]
        boards_meta = [
            {"id": k, "name": v["name"], "include_goals": v["include_goals"], "archived": bool(v.get("archived", False)), "node_count": len(v["nodes"]), "edge_count": len(v["edges"])}
            for k, v in store["boards"].items()
        ]
    boards_meta.sort(key=lambda x: (x["id"] != DEFAULT_BOARD, x["archived"], x["name"].lower()))

    cutoff = ts - PULSE_TTL
    pulses = [p for p in saved["pulses"] if float(p.get("ts") or 0) >= cutoff]
    custom_nodes = list(saved["nodes"])
    custom_edges = list(saved["edges"])
    hidden_ids = set(saved["hidden"])
    node_notes = dict(saved["notes"])
    node_docs_map = dict(saved.get("node_docs") or {})
    node_folders_map = dict(saved.get("node_folders") or {})
    vault_docs = []
    doc_by_id = {}
    for d in (docs or ()):
        if not isinstance(d, dict) or not d.get("id"):
            continue
        item = {
            "id": str(d["id"]),
            "name": str(d.get("name") or d["id"])[:120],
            "channel": str(d.get("channel") or ""),
            "sender": str(d.get("sender") or ""),
            "url": str(d.get("url") or f"/review/api/chat/file/{d['id']}"),
        }
        doc_by_id[item["id"]] = item
        vault_docs.append(item)

    def _resolve_docs(nid, extra_ids=None):
        seen_d = set()
        out_d = []
        for did in list(node_docs_map.get(nid) or ()) + list(extra_ids or ()):
            s_id = str(did or "").strip()
            if not s_id or s_id in seen_d:
                continue
            seen_d.add(s_id)
            out_d.append(doc_by_id.get(s_id) or {"id": s_id, "name": s_id, "channel": "", "sender": "", "url": f"/review/api/chat/file/{s_id}"})
        return out_d

    include_goals = bool(saved["include_goals"])

    active_goals = (
        [g for g in (goals or ()) if isinstance(g, dict) and not g.get("archived") and str(g.get("id") or "") not in hidden_ids]
        if include_goals else []
    )
    by_id = {g.get("id"): g for g in (goals or ()) if isinstance(g, dict) and g.get("id")} if include_goals else {}

    def _ms_stats(g):
        tot = dn = 0
        next_step = ""
        for seg in (g.get("segments") or ()):
            if not isinstance(seg, dict):
                continue
            for m in (seg.get("milestones") or ()):
                if isinstance(m, dict):
                    tot += 1
                    if m.get("done"):
                        dn += 1
                    elif not next_step:
                        next_step = str(m.get("title") or "")
        pct = int(100 * dn / tot) if tot else 0
        return tot, dn, pct, next_step

    def _is_done(g):
        if not g:
            return False
        if g.get("archived"):
            return True
        tot, dn, _, _ = _ms_stats(g)
        return tot > 0 and dn == tot

    vis = {g["id"] for g in active_goals if g.get("id")}
    memo = {}

    def _depth(gid, trail):
        if gid in memo:
            return memo[gid]
        if gid in trail:
            return 0
        g = by_id.get(gid) or {}
        deps = [d for d in (g.get("depends_on") or ()) if d in vis and d != gid]
        if not deps:
            memo[gid] = 0
            return 0
        trail.add(gid)
        d = 1 + max(_depth(x, trail) for x in deps)
        trail.remove(gid)
        memo[gid] = d
        return d

    nodes = []
    edges = []
    dev_map = {}

    def _touch_dev(name):
        key = name.lower()
        if key not in dev_map:
            dev_map[key] = {"dev": name, "goals": 0, "done_goals": 0, "done_ms": 0, "total_ms": 0, "open_prs": 0, "active_agents": []}
        return dev_map[key]

    for g in active_goals:
        gid = str(g.get("id") or "")
        if not gid:
            continue
        dev = _goal_owner(g)
        tot, dn, pct, next_step = _ms_stats(g)
        deps = [d for d in (g.get("depends_on") or ()) if d in by_id and d != gid]
        pending = [d for d in deps if not _is_done(by_id.get(d))]
        complete = tot > 0 and dn == tot
        status = "done" if complete else ("waiting" if pending else ("working" if pct > 0 else "idle"))
        stage = _depth(gid, set())

        dm = _touch_dev(dev)
        dm["goals"] += 1
        if complete:
            dm["done_goals"] += 1
        dm["done_ms"] += dn
        dm["total_ms"] += tot

        note_txt = node_notes.get(gid, "")
        nodes.append({
            "id": gid,
            "kind": "goal",
            "title": _clean_title(g),
            "dev": dev,
            "stage": stage,
            "progress": pct,
            "done": dn,
            "total": tot,
            "priority": str(g.get("priority") or "").lower(),
            "status": status,
            "next_step": next_step,
            "note": note_txt,
            "repo": str(g.get("repo") or (g.get("code_scope") or {}).get("repo") if isinstance(g.get("code_scope"), dict) else ""),
            "folders": _extract_folders(raw_folders=node_folders_map.get(gid), note=note_txt, code_scope=g.get("code_scope"), blueprint=g.get("blueprint")),
            "docs": _resolve_docs(gid),
            "depends_on": deps,
            "updated_at": g.get("updated_at") or 0,
        })
        for pid in deps:
            if pid in vis:
                edges.append({
                    "from": pid,
                    "to": gid,
                    "kind": "done" if _is_done(by_id.get(pid)) else "waiting",
                })

    for cn in custom_nodes:
        dev = cn.get("dev") or "Unassigned"
        dm = _touch_dev(dev)
        dm["goals"] += 1
        if cn.get("status") == "done" or int(cn.get("progress") or 0) == 100:
            dm["done_goals"] += 1
        nodes.append(dict(cn, kind="custom", folders=_extract_folders(raw_folders=list(cn.get("folders") or ()) + list(node_folders_map.get(cn["id"]) or ()), note=cn.get("note", "")), docs=_resolve_docs(cn["id"], cn.get("docs"))))
        for pid in (cn.get("depends_on") or ()):
            edges.append({"from": pid, "to": cn["id"], "kind": "done" if cn.get("status") == "done" else ("active" if cn.get("status") == "working" else "waiting")})

    edge_map = {(e["from"], e["to"]): e for e in edges}
    for ce in custom_edges:
        edge_map[(ce["from"], ce["to"])] = {"from": ce["from"], "to": ce["to"], "kind": ce.get("kind") or "active", "label": ce.get("label") or "", "custom": True}
    edges = list(edge_map.values())

    pr_rows = []
    if include_goals:
        for p in (prs or ()):
            if not isinstance(p, dict):
                continue
            author = str(p.get("author") or "unknown").strip() or "unknown"
            dm = _touch_dev(author)
            dm["open_prs"] += 1
            outcome = p.get("review_outcome") if isinstance(p.get("review_outcome"), dict) else {}
            pr_rows.append({
                "repo": str(p.get("repo") or ""),
                "number": p.get("number"),
                "title": str(p.get("title") or ""),
                "author": author,
                "checks": str(p.get("checks") or ""),
                "open_findings": int(outcome.get("open") or 0),
                "url": str(p.get("url") or ""),
            })

    for pu in pulses:
        dev = pu.get("dev") or ""
        if dev:
            dm = _touch_dev(dev)
            dm["active_agents"].append({"agent": pu["agent"], "status": pu["status"], "note": pu.get("note", "")})
        if pu.get("goal_id") and pu.get("target_id"):
            edges.append({"from": pu["goal_id"], "to": pu["target_id"], "kind": "active"})

    devs = sorted(dev_map.values(), key=lambda x: (x["dev"] == "Unassigned", -x["goals"], x["dev"].lower()))
    for d in devs:
        if d["total_ms"]:
            d["pct"] = int(100 * d["done_ms"] / d["total_ms"])
        elif d["goals"]:
            dev_nodes = [n for n in nodes if n["dev"].lower() == d["dev"].lower()]
            d["pct"] = int(sum(int(n.get("progress") or 0) for n in dev_nodes) / len(dev_nodes)) if dev_nodes else 0
        else:
            d["pct"] = 0

    total_ms = sum(d["total_ms"] for d in devs)
    done_ms = sum(d["done_ms"] for d in devs)
    if total_ms:
        overall_pct = int(100 * done_ms / total_ms)
    elif nodes:
        overall_pct = int(sum(int(n.get("progress") or 0) for n in nodes) / len(nodes))
    else:
        overall_pct = 0

    board_meta = {"id": bid, "name": saved["name"], "include_goals": include_goals, "archived": bool(saved.get("archived", False))}
    if not shared_view:
        board_meta["share_token"] = str(saved.get("share_token") or "")
    return {
        "updated_at": ts,
        "shared_view": bool(shared_view),
        "board": board_meta,
        "boards": [board_meta] if shared_view else boards_meta,
        "positions": dict(saved.get("positions") or {}),
        "summary": {
            "total_nodes": len(nodes),
            "done_nodes": sum(1 for n in nodes if n["status"] == "done"),
            "working_nodes": sum(1 for n in nodes if n["status"] == "working"),
            "waiting_nodes": sum(1 for n in nodes if n["status"] in ("waiting", "blocked")),
            "overall_pct": overall_pct,
            "done_ms": done_ms,
            "total_ms": total_ms,
            "open_prs": len(pr_rows),
            "live_pulses": len(pulses),
        },
        "devs": devs,
        "nodes": nodes,
        "edges": edges,
        "custom_edges": custom_edges,
        "hidden_ids": sorted(hidden_ids),
        "pulses": pulses,
        "prs": pr_rows[:40],
        "vault_docs": [] if shared_view else vault_docs[:100],
    }


def render_flow_html(initial_board="main", share_token=""):
    """Render the full-width interactive animated Flowchart & Dev Hive HTML page."""
    init_b = _clean_id(initial_board) or DEFAULT_BOARD
    tok = re.sub(r"[^A-Za-z0-9_-]+", "", str(share_token or ""))[:64]
    doc = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Progress Flow — Owner Command Board</title>
<style>
:root{
  --bg:#090c12;--surf:#111622;--surf2:#171e2e;--line:#253046;--line-hi:#3b4d6e;
  --ink:#e6dfc8;--ink2:#c7c0aa;--mute:#8d8878;
  --ok:#4ade80;--ok-glow:rgba(74,222,128,.35);
  --sig:#60a5fa;--sig-glow:rgba(96,165,250,.4);
  --warn:#fbbf24;--warn-glow:rgba(251,191,36,.35);
  --bad:#f87171;--bad-glow:rgba(248,113,113,.35);
  --font:Inter,system-ui,-apple-system,Segoe UI,sans-serif;
  --mono:ui-monospace,Cascadia Code,Consolas,monospace;
}
*{box-sizing:border-box}
html,body{height:100%;margin:0;background:var(--bg);color:var(--ink);font:14px/1.45 var(--font);overflow:hidden}
a{color:var(--sig);text-decoration:none}a:hover{text-decoration:underline}
.app{display:flex;flex-direction:column;height:100vh;width:100%;max-width:none;overflow:hidden}
.topbar{flex:none;z-index:20;display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:10px;padding:10px 18px;background:rgba(17,22,34,.94);backdrop-filter:blur(10px);border-bottom:1px solid var(--line)}
.brand-wrap{display:flex;flex-wrap:wrap;align-items:center;gap:10px}
.live-dot{width:10px;height:10px;border-radius:999px;background:var(--ok);box-shadow:0 0 10px var(--ok);animation:pulseDot 2s ease-in-out infinite}
@keyframes pulseDot{0%,100%{opacity:1;transform:scale(1)}50%{opacity:.45;transform:scale(.85)}}
.brand{margin:0;font-size:16px;font-weight:750;letter-spacing:-.02em}
.owner-pill{font-size:10.5px;font-weight:700;letter-spacing:.06em;text-transform:uppercase;padding:3px 8px;border-radius:999px;border:1px solid rgba(251,191,36,.45);color:var(--warn);background:rgba(180,83,9,.18)}
.board-sel{height:30px;padding:0 10px;border-radius:8px;border:1px solid var(--line-hi);background:var(--surf2);color:var(--ink);font:600 12.5px/1 var(--font);max-width:240px}
.controls{display:flex;flex-wrap:wrap;align-items:center;gap:6px}
.seg{display:inline-flex;padding:2px;border-radius:8px;background:var(--bg);border:1px solid var(--line);gap:2px}
.seg button{height:26px;padding:0 11px;border:0;border-radius:6px;background:transparent;color:var(--mute);font:600 12px/1 var(--font);cursor:pointer}
.seg button[aria-pressed="true"]{background:var(--surf2);color:var(--ink);box-shadow:inset 0 0 0 1px var(--line-hi)}
.btn{height:30px;padding:0 11px;border-radius:8px;border:1px solid var(--line);background:var(--surf2);color:var(--ink);font:600 12px/1 var(--font);cursor:pointer;display:inline-flex;align-items:center;gap:5px;white-space:nowrap}
.btn:hover{border-color:var(--sig)}
.btn.primary{background:#1d4ed8;border-color:#2563eb;color:#f4efdd}
.btn.primary:hover{background:#2563eb}
.btn.danger{border-color:rgba(248,113,113,.45);color:var(--bad)}
.btn.danger:hover{background:rgba(248,113,113,.12);border-color:var(--bad)}
.btn[hidden]{display:none}
.hud{flex:none;display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:10px;padding:9px 18px;border-bottom:1px solid var(--line);background:var(--surf)}
.kpis{display:flex;flex-wrap:wrap;gap:8px}
.kpi{display:flex;align-items:baseline;gap:7px;padding:5px 11px;border-radius:8px;background:var(--surf2);border:1px solid var(--line)}
.kpi span{font-size:10.5px;font-weight:700;text-transform:uppercase;letter-spacing:.05em;color:var(--mute)}
.kpi strong{font-size:15px;font-variant-numeric:tabular-nums}
.kpi.is-ok strong{color:var(--ok)}.kpi.is-sig strong{color:var(--sig)}.kpi.is-warn strong{color:var(--warn)}
.dev-pills{display:flex;flex-wrap:wrap;align-items:center;gap:6px}
.pill{padding:4px 10px;border-radius:999px;border:1px solid var(--line);background:transparent;color:var(--mute);font:600 12px/1.2 var(--font);cursor:pointer}
.pill:hover{color:var(--ink);border-color:var(--line-hi)}
.pill[aria-pressed="true"]{background:rgba(96,165,250,.16);color:var(--ink);border-color:var(--sig)}
.stage-wrap{position:relative;flex:1 1 0;min-height:0;width:100%;overflow:hidden;cursor:grab;user-select:none;touch-action:none;background-color:var(--bg);background-image:radial-gradient(circle at 50% 40%,rgba(37,99,235,.08),transparent 65%),linear-gradient(rgba(148,163,184,.085) 1px,transparent 1px),linear-gradient(90deg,rgba(148,163,184,.085) 1px,transparent 1px),linear-gradient(rgba(148,163,184,.035) 1px,transparent 1px),linear-gradient(90deg,rgba(148,163,184,.035) 1px,transparent 1px);background-size:100% 100%,120px 120px,120px 120px,24px 24px,24px 24px}
.stage-wrap.is-panning{cursor:grabbing}
.flow-svg{position:absolute;inset:0;display:block;width:100%;height:100%;overflow:visible}
.edge-done{fill:none;stroke:var(--ok);stroke-width:2.2;opacity:.85;filter:drop-shadow(0 0 4px var(--ok-glow))}
.edge-active{fill:none;stroke:var(--sig);stroke-width:2.4;opacity:.9;filter:drop-shadow(0 0 5px var(--sig-glow))}
.edge-wait{fill:none;stroke:var(--warn);stroke-width:1.9;stroke-dasharray:7 5;opacity:.78;animation:march 1.4s linear infinite}
@keyframes march{to{stroke-dashoffset:-24}}
.orb-done{fill:var(--ok);filter:drop-shadow(0 0 6px var(--ok))}
.orb-active{fill:var(--sig);filter:drop-shadow(0 0 7px var(--sig))}
.orb-wait{fill:var(--warn);filter:drop-shadow(0 0 6px var(--warn))}
.sat-edge{fill:none;stroke:#2dd4bf;stroke-width:1.8;stroke-dasharray:5 4;opacity:.9;animation:march 1.2s linear infinite}
.sat-orb{fill:#2dd4bf;filter:drop-shadow(0 0 5px rgba(45,212,191,.85))}
.sat-node{cursor:pointer}
.sat-bg{fill:#0e1b26;stroke:#2dd4bf;stroke-width:1.3;filter:drop-shadow(0 4px 12px rgba(0,0,0,.45))}
.sat-node:hover .sat-bg{fill:#132737;stroke:#5eead4;stroke-width:1.7}
.sat-tag{fill:#2dd4bf;font:800 9.5px/1 var(--mono);letter-spacing:.06em}
.sat-path{fill:var(--ink);font:600 11.5px/1 var(--mono)}
.dir-pill{fill:rgba(45,212,191,.15);stroke:rgba(45,212,191,.45);stroke-width:1}
.dir-pill-txt{fill:#5eead4;font:700 9.5px/1 var(--mono)}
.node-g{cursor:grab}
.node-g.is-dragging{cursor:grabbing}
.node-g:hover .node-bg{stroke:var(--sig);stroke-width:2}
.node-bg{fill:var(--surf);stroke:var(--line-hi);stroke-width:1.4;transition:stroke .15s ease}
.node-bg.is-done{stroke:var(--ok)}
.node-bg.is-working{stroke:var(--sig)}
.node-bg.is-waiting,.node-bg.is-blocked{stroke:var(--warn)}
.node-title{fill:var(--ink);font:650 13px/1.2 var(--font)}
.node-sub{fill:var(--mute);font:500 11.5px/1 var(--font)}
.node-pct{fill:var(--ink2);font:700 12px/1 var(--mono)}
.note-dot{fill:var(--sig)}
.col-lbl{fill:var(--mute);font:700 11px/1 var(--font);letter-spacing:.08em}
.hex-bg{fill:var(--surf);stroke:var(--line);stroke-width:2}
.hex-prog{fill:none;stroke:var(--ok);stroke-width:3.2;stroke-linecap:round;filter:drop-shadow(0 0 6px var(--ok-glow))}
.hex-title{fill:var(--ink);font:700 14px/1.2 var(--font)}
.hex-sub{fill:var(--mute);font:600 11.5px/1 var(--font)}
.legend{flex:none;display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:12px;padding:8px 18px;background:rgba(17,22,34,.94);border-top:1px solid var(--line);font-size:12px;color:var(--mute)}
.leg-items{display:flex;flex-wrap:wrap;gap:14px}
.leg-item{display:inline-flex;align-items:center;gap:6px}
.leg-line{width:20px;height:3px;border-radius:99px;display:inline-block}
.leg-line.is-ok{background:var(--ok);box-shadow:0 0 6px var(--ok)}
.leg-line.is-sig{background:var(--sig);box-shadow:0 0 6px var(--sig)}
.leg-line.is-warn{background:repeating-linear-gradient(90deg,var(--warn) 0 6px,transparent 6px 10px)}
.drawer{position:fixed;top:52px;right:0;bottom:0;width:min(480px,94vw);background:var(--surf);border-left:1px solid var(--line-hi);padding:18px 20px;overflow-y:auto;z-index:40;display:flex;flex-direction:column;gap:14px;box-shadow:-12px 0 36px rgba(0,0,0,.58)}
.drawer[hidden]{display:none}
.dr-head{display:flex;align-items:flex-start;justify-content:space-between;gap:12px}
.dr-head h3{margin:2px 0 0;font-size:17px;line-height:1.3;font-weight:700}
.dr-meta{display:flex;flex-wrap:wrap;align-items:center;gap:8px;margin-top:6px;font-size:12px;color:var(--mute)}
.dr-badge{padding:2px 8px;border-radius:999px;font:700 11px/1.3 var(--mono);border:1px solid var(--line-hi);color:var(--ink2);background:var(--surf2)}
.dr-badge.is-done{border-color:var(--ok);color:var(--ok)}
.dr-badge.is-working{border-color:var(--sig);color:var(--sig)}
.dr-badge.is-waiting,.dr-badge.is-blocked{border-color:var(--warn);color:var(--warn)}
.dr-tabs{display:flex;gap:4px;padding:3px;border-radius:9px;background:var(--bg);border:1px solid var(--line)}
.dr-tab{flex:1;height:30px;border:0;border-radius:6px;background:transparent;color:var(--mute);font:600 12.5px/1 var(--font);cursor:pointer}
.dr-tab:hover{color:var(--ink)}
.dr-tab[aria-selected="true"]{background:var(--surf2);color:var(--ink);box-shadow:inset 0 0 0 1px var(--line-hi)}
.dr-bar{height:6px;border-radius:99px;background:var(--bg);overflow:hidden;border:1px solid var(--line)}
.dr-bar > i{display:block;height:100%;border-radius:99px;background:var(--sig)}
.dr-bar > i.is-done{background:var(--ok)}.dr-bar > i.is-waiting{background:var(--warn)}
.dr-card{padding:14px 16px;border-radius:10px;background:var(--surf2);border:1px solid var(--line);display:flex;flex-direction:column;gap:10px;font-size:13.5px}
.dr-card-hd{display:flex;align-items:center;justify-content:space-between;gap:8px}
.dr-lbl{font-size:11px;font-weight:700;text-transform:uppercase;letter-spacing:.05em;color:var(--mute)}
.dr-row{display:flex;gap:8px;align-items:center;flex-wrap:wrap}
.dr-grid{display:grid;grid-template-columns:1fr 1fr;gap:8px}
.fld{display:flex;flex-direction:column;gap:4px}
.fld label{font-size:11px;font-weight:700;text-transform:uppercase;letter-spacing:.04em;color:var(--mute)}
.inp,.sel,.ta{width:100%;padding:8px 11px;border-radius:7px;border:1px solid var(--line-hi);background:var(--bg);color:var(--ink);font:13.5px/1.45 var(--font)}
.ta{min-height:170px;resize:vertical}
.inp:focus,.sel:focus,.ta:focus{outline:none;border-color:var(--sig)}
.chk-row{display:flex;align-items:center;gap:8px;font-size:13px;color:var(--ink2);cursor:pointer}
.edge-item{display:flex;align-items:center;justify-content:space-between;gap:8px;padding:6px 9px;border-radius:7px;background:var(--bg);border:1px solid var(--line);font-size:12px}
.pulse-row{padding:8px 10px;border-radius:8px;background:var(--bg);border-left:3px solid var(--sig);font-size:12.5px}
.pulse-row.is-done{border-left-color:var(--ok)}.pulse-row.is-blocked{border-left-color:var(--bad)}.pulse-row.is-waiting{border-left-color:var(--warn)}
.toast{font-size:12px;color:var(--ok);font-weight:600}
.toast.is-err{color:var(--bad)}
.note-preview{display:flex;flex-direction:column;gap:12px;font-size:13.5px;line-height:1.58;color:var(--ink2);word-break:break-word}
.note-preview:empty{display:none}
.note-sec{display:flex;flex-direction:column;gap:4px;padding:10px 12px;border-radius:8px;background:rgba(9,12,18,.55);border-left:3px solid var(--line-hi)}
.note-sec.is-ok{border-left-color:var(--ok)}
.note-sec.is-sig{border-left-color:var(--sig)}
.note-sec.is-warn{border-left-color:var(--warn)}
.note-kicker{font-size:10.5px;font-weight:800;letter-spacing:.07em;text-transform:uppercase;color:var(--mute)}
.note-sec.is-ok .note-kicker{color:var(--ok)}
.note-sec.is-sig .note-kicker{color:var(--sig)}
.note-sec.is-warn .note-kicker{color:var(--warn)}
.note-p{margin:0;color:var(--ink)}
.note-ul{margin:2px 0 0;padding-left:18px;display:flex;flex-direction:column;gap:4px;color:var(--ink)}
.file-chip{display:inline-flex;align-items:center;padding:0 5px;border-radius:4px;background:rgba(96,165,250,.14);border:1px solid rgba(96,165,250,.32);color:var(--sig);font:600 11.5px/1.4 var(--mono);cursor:pointer}
.file-chip:hover{background:rgba(96,165,250,.24)}
.pr-chip{display:inline-flex;align-items:center;padding:0 5px;border-radius:4px;background:rgba(74,222,128,.12);border:1px solid rgba(74,222,128,.32);color:var(--ok);font:600 11.5px/1.4 var(--mono)}
.arch-badge{font-size:10.5px;font-weight:700;text-transform:uppercase;padding:2px 7px;border-radius:999px;border:1px solid rgba(148,163,184,.4);color:var(--mute);background:rgba(148,163,184,.12)}
.arch-badge[hidden]{display:none}
</style>
</head>
<body>
<div class="app" id="appRoot" data-board="__INIT_BOARD__" data-share="__SHARE_TOKEN__">
  <header class="topbar">
    <div class="brand-wrap">
      <span class="live-dot" aria-hidden="true"></span>
      <h1 class="brand">Progress Flow</h1>
      <span id="rolePill" class="owner-pill">Owner Only</span>
      <select id="boardSelect" class="board-sel" aria-label="Select graph"></select>
      <span id="archBadge" class="arch-badge" hidden>Archived</span>
      <button id="shareBtn" class="btn" type="button">Share</button>
      <button id="newGraphBtn" class="btn" type="button">+ Graph</button>
      <button id="archGraphBtn" class="btn" type="button" hidden>Archive</button>
      <button id="showArchBtn" class="btn" type="button" hidden>Archived (0)</button>
      <button id="delGraphBtn" class="btn danger" type="button" hidden>Delete</button>
    </div>
    <div class="controls">
      <button id="addNodeBtn" class="btn primary" type="button">+ Node</button>
      <button id="addEdgeBtn" class="btn" type="button">+ Edge</button>
      <button id="organizeBtn" class="btn" type="button" title="Auto-arrange nodes to minimize line crossings and align flow paths">Organize</button>
      <button id="resetLayoutBtn" class="btn" type="button" hidden>Reset Layout</button>
      <div class="seg" role="group" aria-label="Board mode">
        <button id="modeFlow" type="button" aria-pressed="true">Flowchart</button>
        <button id="modeHive" type="button" aria-pressed="false">Dev Hive</button>
      </div>
      <button id="zoomOutBtn" class="btn" type="button" title="Zoom out">−</button>
      <button id="zoomFitBtn" class="btn" type="button" title="Fit board to screen">Fit</button>
      <button id="zoomInBtn" class="btn" type="button" title="Zoom in">+</button>
      <button id="pauseBtn" class="btn" type="button">Live: ON</button>
      <button id="refreshBtn" class="btn" type="button">Refresh</button>
      <a class="btn" href="/review/#goals">← Dashboard</a>
    </div>
  </header>

  <div class="hud">
    <div class="kpis" id="kpis"></div>
    <div class="dev-pills" id="devPills"></div>
  </div>

  <main class="stage-wrap" id="stageWrap">
    <svg class="flow-svg" id="flowSvg" role="img" aria-label="Animated Progress Flow Chart"></svg>
  </main>

  <footer class="legend">
    <div class="leg-items">
      <span class="leg-item"><i class="leg-line is-ok"></i>Completed / Unlocked</span>
      <span class="leg-item"><i class="leg-line is-sig"></i>Active Flow / Live Pulse</span>
      <span class="leg-item"><i class="leg-line is-warn"></i>Waiting on Prerequisite</span>
      <span class="leg-item">Drag nodes to rearrange · Drag background to pan · Scroll to zoom · Click node for description &amp; links</span>
    </div>
    <span id="updatedTxt">Loading live board…</span>
  </footer>
</div>

<aside class="drawer" id="drawer" hidden aria-label="Graph controls and inspector"></aside>

<script>
(() => {
  const NS = "http://www.w3.org/2000/svg";
  const appRoot = document.getElementById("appRoot");
  const initShare = (appRoot && appRoot.dataset.share) || "";
  const urlBoard = (() => {
    const q = new URLSearchParams(location.search).get("board");
    if (q) return q;
    const m = location.pathname.match(/^\/review\/flow\/([A-Za-z0-9_.-]+)$/);
    return (m && m[1] !== "s") ? decodeURIComponent(m[1]) : ((appRoot && appRoot.dataset.board) || "main");
  })();
  const ST = {
    data: null, board: urlBoard || "main", shareToken: initShare, readOnly: Boolean(initShare),
    showArchived: false, mode: "flow", dev: "all", live: true, selectedId: null, timer: null,
    zoom: 1, panX: 0, panY: 0, needsFit: true,
    bounds: { minX: 0, minY: 0, maxX: 1000, maxY: 600 },
    drag: null, nodeDrag: null, dragged: false
  };
  const wrap = document.getElementById("stageWrap");
  const svg = document.getElementById("flowSvg");
  const kpisEl = document.getElementById("kpis");
  const pillsEl = document.getElementById("devPills");
  const boardSel = document.getElementById("boardSelect");
  const rolePill = document.getElementById("rolePill");
  const shareBtn = document.getElementById("shareBtn");
  const archBadge = document.getElementById("archBadge");
  const archGraphBtn = document.getElementById("archGraphBtn");
  const showArchBtn = document.getElementById("showArchBtn");
  const delGraphBtn = document.getElementById("delGraphBtn");
  const resetLayoutBtn = document.getElementById("resetLayoutBtn");
  const drawerEl = document.getElementById("drawer");
  const updEl = document.getElementById("updatedTxt");
  let viewportG = null;

  function syncUrl() {
    if (ST.readOnly) return;
    const target = ST.board === "main" ? "/review/flow" : "/review/flow/" + encodeURIComponent(ST.board);
    if (location.pathname !== target || location.search) {
      history.replaceState(null, "", target);
    }
  }

  function openShareDrawer() {
    if (ST.readOnly || !ST.data) return;
    ST.selectedId = null;
    clear(drawerEl);
    drawerEl.hidden = false;
    const cur = ST.data.board || { id: ST.board, name: ST.board, share_token: "" };
    const directUrl = location.origin + (cur.id === "main" ? "/review/flow" : "/review/flow/" + encodeURIComponent(cur.id));
    const shareTok = cur.share_token || "";
    const shareUrl = shareTok ? (location.origin + "/review/flow/s/" + encodeURIComponent(shareTok)) : "";
    const copy = (txt, btn) => {
      if (navigator.clipboard) navigator.clipboard.writeText(txt).catch(() => {});
      const prev = btn.textContent;
      btn.textContent = "Copied!";
      setTimeout(() => { btn.textContent = prev; }, 1100);
    };
    const directInp = he("input", { class: "inp", value: directUrl, readonly: true, on: { focus: e => e.target.select() } });
    const directCopy = he("button", { class: "btn primary", type: "button", text: "Copy URL", on: { click: () => copy(directUrl, directCopy) } });

    const shareCardKids = [
      he("div", { class: "dr-lbl", text: "Read-Only Teammate Share Link" }),
      he("div", { style: "font-size:12.5px;color:var(--mute)", text: "Anyone signed into the dashboard with this link can view this graph read-only (no edits, no other graphs visible). Revoke anytime." })
    ];
    if (shareUrl) {
      const shInp = he("input", { class: "inp", value: shareUrl, readonly: true, on: { focus: e => e.target.select() } });
      const shCopy = he("button", { class: "btn primary", type: "button", text: "Copy Share Link", on: { click: () => copy(shareUrl, shCopy) } });
      const shRev = he("button", { class: "btn danger", type: "button", text: "Revoke Link", on: { click: async () => { await apiPost({ action: "unshare_board", id: cur.id }); await load(); openShareDrawer(); } } });
      shareCardKids.push(shInp, he("div", { class: "dr-row" }, shCopy, shRev));
    } else {
      shareCardKids.push(he("button", { class: "btn primary", type: "button", text: "Enable Read-Only Share Link", on: { click: async () => { await apiPost({ action: "share_board", id: cur.id }); await load(); openShareDrawer(); } } }));
    }

    drawerEl.append(
      he("div", { class: "dr-head" },
        he("div", null, he("div", { class: "dr-lbl", text: "SHARE GRAPH" }), he("h3", { text: cur.name || cur.id })),
        he("button", { class: "btn", type: "button", text: "Close", on: { click: closeDrawer } })),
      he("div", { class: "dr-card" },
        he("div", { class: "dr-lbl", text: "Direct Unique URL (Owner)" }),
        directInp,
        he("div", { class: "dr-row" }, directCopy)),
      he("div", { class: "dr-card" }, ...shareCardKids)
    );
  }

  function se(tag, attrs, text) {
    const n = document.createElementNS(NS, tag);
    if (attrs) for (const [k, v] of Object.entries(attrs)) if (v !== null && v !== undefined) n.setAttribute(k, String(v));
    if (text !== undefined && text !== null) n.textContent = String(text);
    return n;
  }
  function he(tag, attrs, ...kids) {
    const n = document.createElement(tag);
    if (attrs) for (const [k, v] of Object.entries(attrs)) {
      if (k === "on") for (const [ev, fn] of Object.entries(v)) n.addEventListener(ev, fn);
      else if (k === "text") n.textContent = String(v);
      else if (k === "value") n.value = String(v);
      else if (k === "checked") n.checked = Boolean(v);
      else if (v !== null && v !== undefined) n.setAttribute(k, String(v));
    }
    for (const k of kids) if (k !== null && k !== undefined) n.append(k);
    return n;
  }
  function clear(el) { while (el.firstChild) el.removeChild(el.firstChild); }
  function trim(s, max) { const t = String(s || ""); return t.length > max ? t.slice(0, max - 1) + "…" : t; }
  function wrapLines(text, maxChars = 31, maxLines = 4) {
    const words = String(text || "").trim().split(/\s+/).filter(Boolean);
    if (!words.length) return ["(untitled)"];
    const lines = [];
    let cur = "";
    for (const w of words) {
      if (!cur) { cur = w; continue; }
      if ((cur + " " + w).length <= maxChars) { cur += " " + w; }
      else {
        lines.push(cur);
        cur = w;
        if (lines.length === maxLines - 1) break;
      }
    }
    if (cur) lines.push(cur);
    const used = lines.join(" ").split(/\s+/).length;
    if (used < words.length) lines[lines.length - 1] = trim(lines[lines.length - 1] + " " + words.slice(used).join(" "), maxChars);
    return lines;
  }

  function appendInlineRich(target, text, prByNum) {
    const raw = String(text || "");
    const rx = /\*\*([^*]+)\*\*|\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)|(https?:\/\/[^\s<>]+)|(?:PR\s*#?|#)(\d{1,6})\b|`([A-Za-z0-9_./-]+\.[A-Za-z0-9]{1,8}(?::\d+)?)`|\b([A-Za-z0-9_.-]+(?:\/[A-Za-z0-9_.-]+)+\.[A-Za-z0-9]{1,8}(?::\d+)?)\b/g;
    let last = 0, m;
    while ((m = rx.exec(raw)) !== null) {
      if (m.index > last) target.append(document.createTextNode(raw.slice(last, m.index)));
      if (m[1]) {
        target.append(he("strong", { text: m[1] }));
      } else if (m[2] && m[3]) {
        target.append(he("a", { href: m[3], target: "_blank", rel: "noopener noreferrer", text: m[2] }));
      } else if (m[4]) {
        target.append(he("a", { href: m[4], target: "_blank", rel: "noopener noreferrer", text: trim(m[4].replace(/^https?:\/\//, ""), 44) }));
      } else if (m[5]) {
        const pr = prByNum.get(m[5]);
        if (pr && pr.url) {
          target.append(he("a", { class: "pr-chip", href: pr.url, target: "_blank", rel: "noopener noreferrer", title: pr.title, text: `PR #${m[5]}` }));
        } else {
          target.append(he("span", { class: "pr-chip", text: m[0].replace(/\s+/g, " ") }));
        }
      } else if (m[6] || m[7]) {
        const fp = m[6] || m[7];
        const chip = he("span", { class: "file-chip", title: "Click to copy path: " + fp, text: fp });
        chip.addEventListener("click", () => {
          if (navigator.clipboard) navigator.clipboard.writeText(fp).catch(() => {});
          const prev = chip.textContent;
          chip.textContent = "Copied!";
          setTimeout(() => { chip.textContent = prev; }, 900);
        });
        target.append(chip);
      }
      last = rx.lastIndex;
    }
    if (last < raw.length) target.append(document.createTextNode(raw.slice(last)));
  }

  function renderRichNote(container, text, prs) {
    clear(container);
    const normalized = String(text || "").replace(/\\r\\n|\\n/g, "\n").replace(/\r\n/g, "\n").trim();
    if (!normalized) return;
    const prByNum = new Map((prs || []).map(p => [String(p.number), p]));
    const blocks = normalized.split(/\n{2,}/).map(b => b.trim()).filter(Boolean);
    for (const block of blocks) {
      const hm = block.match(/^([A-Z][A-Z0-9 /&-]{2,28}):\s*([\s\S]*)$/);
      if (hm) {
        const kicker = hm[1].trim();
        const rest = hm[2].trim();
        const tone = /DONE|MERGED|SHIPPED|COMPLETE/i.test(kicker) ? "is-ok"
          : (/NEXT|BLOCK|WAIT|RISK|TODO/i.test(kicker) ? "is-warn" : "is-sig");
        const sec = he("div", { class: "note-sec " + tone }, he("div", { class: "note-kicker", text: kicker }));
        const lines = rest.split("\n").map(l => l.trim()).filter(Boolean);
        const isBullets = lines.length > 1 && lines.every(l => /^[-*•]\s+/.test(l));
        if (isBullets) {
          const ul = he("ul", { class: "note-ul" });
          for (const l of lines) { const li = he("li"); appendInlineRich(li, l.replace(/^[-*•]\s+/, ""), prByNum); ul.append(li); }
          sec.append(ul);
        } else {
          const p = he("p", { class: "note-p" });
          lines.forEach((l, i) => { if (i > 0) p.append(he("br")); appendInlineRich(p, l, prByNum); });
          sec.append(p);
        }
        container.append(sec);
      } else {
        const lines = block.split("\n").map(l => l.trim()).filter(Boolean);
        const isBullets = lines.every(l => /^[-*•]\s+/.test(l));
        if (isBullets) {
          const ul = he("ul", { class: "note-ul" });
          for (const l of lines) { const li = he("li"); appendInlineRich(li, l.replace(/^[-*•]\s+/, ""), prByNum); ul.append(li); }
          container.append(ul);
        } else {
          const p = he("p", { class: "note-p" });
          lines.forEach((l, i) => { if (i > 0) p.append(he("br")); appendInlineRich(p, l, prByNum); });
          container.append(p);
        }
      }
    }
  }

  function closeDrawer() {
    drawerEl.hidden = true;
    ST.selectedId = null;
    if (ST.clearSatellites) ST.clearSatellites();
  }

  async function apiPost(payload) {
    const body = Object.assign({ board: ST.board }, payload);
    const r = await fetch("/review/api/flow", {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json", "X-Requested-With": "pr-review" },
      body: JSON.stringify(body),
    });
    const out = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(out.error || ("HTTP " + r.status));
    return out;
  }

  function syncSvgSize() {
    const w = Math.max(320, wrap.clientWidth);
    const h = Math.max(320, wrap.clientHeight);
    svg.setAttribute("width", String(w));
    svg.setAttribute("height", String(h));
    svg.removeAttribute("viewBox");
    return { w, h };
  }

  function updateTransform() {
    syncSvgSize();
    if (viewportG) {
      viewportG.setAttribute("transform", `translate(${ST.panX.toFixed(1)},${ST.panY.toFixed(1)}) scale(${ST.zoom.toFixed(4)})`);
    }
    const minor = Math.max(10, 24 * ST.zoom);
    const major = minor * 5;
    wrap.style.backgroundSize = `100% 100%, ${major.toFixed(1)}px ${major.toFixed(1)}px, ${major.toFixed(1)}px ${major.toFixed(1)}px, ${minor.toFixed(1)}px ${minor.toFixed(1)}px, ${minor.toFixed(1)}px ${minor.toFixed(1)}px`;
    const px = ST.panX.toFixed(1) + "px";
    const py = ST.panY.toFixed(1) + "px";
    wrap.style.backgroundPosition = `0 0, ${px} ${py}, ${px} ${py}, ${px} ${py}, ${px} ${py}`;
    document.getElementById("zoomFitBtn").textContent = Math.round(ST.zoom * 100) + "%";
  }

  function zoomAt(nextZoom, clientX, clientY) {
    const rect = wrap.getBoundingClientRect();
    const sx = (clientX ?? (rect.left + rect.width / 2)) - rect.left;
    const sy = (clientY ?? (rect.top + rect.height / 2)) - rect.top;
    const clamped = Math.max(0.25, Math.min(2.4, nextZoom));
    const ratio = clamped / ST.zoom;
    ST.panX = sx - (sx - ST.panX) * ratio;
    ST.panY = sy - (sy - ST.panY) * ratio;
    ST.zoom = clamped;
    updateTransform();
  }

  function fitToScreen() {
    const { w: availW, h: availH } = syncSvgSize();
    const b = ST.bounds;
    const bw = Math.max(120, b.maxX - b.minX);
    const bh = Math.max(120, b.maxY - b.minY);
    const pad = 44;
    const z = Math.max(0.25, Math.min(1.15, (availW - pad * 2) / bw, (availH - pad * 2) / bh));
    ST.zoom = z;
    ST.panX = (availW - bw * z) / 2 - b.minX * z;
    ST.panY = (availH - bh * z) / 2 - b.minY * z;
    if (ST.data) ST.needsFit = false;
    updateTransform();
  }

  function resetCanvas() {
    clear(svg);
    viewportG = se("g", { id: "viewportG" });
    svg.append(viewportG);
    return viewportG;
  }

  function addAnimatedEdge(parent, id, d, kind) {
    const cls = kind === "done" ? "edge-done" : (kind === "active" ? "edge-active" : "edge-wait");
    parent.append(se("path", { id, class: cls, d }));
    const orbCls = kind === "done" ? "orb-done" : (kind === "active" ? "orb-active" : "orb-wait");
    const dur = kind === "active" ? "2.1s" : (kind === "done" ? "3.4s" : "4.2s");
    const orb = se("circle", { r: kind === "active" ? 4.2 : 3.2, class: orbCls });
    const anim = se("animateMotion", { dur, repeatCount: "indefinite", path: d });
    orb.append(anim);
    parent.append(orb);
  }

  function openNewGraphForm() {
    ST.selectedId = null;
    clear(drawerEl);
    drawerEl.hidden = false;
    const nameInp = he("input", { class: "inp", placeholder: "e.g. Release Pipeline, Audio Architecture, Sprint 5" });
    const incChk = he("input", { type: "checkbox" });
    const msgEl = he("div", { class: "toast" });
    const createBtn = he("button", {
      class: "btn primary", type: "button", text: "Create Graph",
      on: {
        click: async () => {
          const name = nameInp.value.trim();
          if (!name) { msgEl.className = "toast is-err"; msgEl.textContent = "Please enter a graph name."; return; }
          try {
            const res = await apiPost({ action: "create_board", name, include_goals: incChk.checked });
            ST.board = res.board.id;
            ST.dev = "all";
            ST.needsFit = true;
            closeDrawer();
            await load();
          } catch (e) {
            msgEl.className = "toast is-err";
            msgEl.textContent = e.message;
          }
        }
      }
    });
    drawerEl.append(
      he("div", { class: "dr-head" },
        he("div", null, he("div", { class: "dr-lbl", text: "NEW FLOW GRAPH" }), he("h3", { text: "Create a New Graph" })),
        he("button", { class: "btn", type: "button", text: "Close", on: { click: closeDrawer } })),
      he("div", { class: "dr-card" },
        he("div", { class: "fld" }, he("label", { text: "Graph Name" }), nameInp),
        he("label", { class: "chk-row" }, incChk, he("span", { text: "Include live Goals & PRs (leave unchecked for a clean blank graph)" })),
        he("div", { class: "dr-row" }, createBtn, msgEl))
    );
    nameInp.focus();
  }

  function openNewNodeForm() {
    ST.selectedId = null;
    clear(drawerEl);
    drawerEl.hidden = false;
    const nodes = ST.data?.nodes || [];
    const titleInp = he("input", { class: "inp", placeholder: "e.g. Audio DSP Pipeline" });
    const devInp = he("input", { class: "inp", placeholder: "example-user" });
    const stageInp = he("input", { class: "inp", type: "number", min: 1, max: 9, value: 1 });
    const progInp = he("input", { class: "inp", type: "number", min: 0, max: 100, value: 0 });
    const statusSel = he("select", { class: "sel" },
      ...["working", "done", "waiting", "blocked", "idle"].map(s => he("option", { value: s, text: s.toUpperCase() })));
    const depSel = he("select", { class: "sel" },
      he("option", { value: "", text: "(None — Stage 1 start)" }),
      ...nodes.map(n => he("option", { value: n.id, text: `${trim(n.title, 42)} (${n.id})` })));
    const noteInp = he("textarea", { class: "ta", placeholder: "Add description, acceptance criteria, or notes for this node..." });
    const msgEl = he("div", { class: "toast" });
    const saveBtn = he("button", {
      class: "btn primary", type: "button", text: "Create Node",
      on: {
        click: async () => {
          const title = titleInp.value.trim();
          if (!title) { msgEl.className = "toast is-err"; msgEl.textContent = "Title is required."; return; }
          try {
            const deps = depSel.value ? [depSel.value] : [];
            const res = await apiPost({
              action: "create_node",
              title,
              dev: devInp.value.trim(),
              stage: Math.max(0, Number(stageInp.value || 1) - 1),
              progress: Math.max(0, Math.min(100, Number(progInp.value || 0))),
              status: statusSel.value,
              note: noteInp.value.trim(),
              depends_on: deps,
            });
            ST.needsFit = true;
            closeDrawer();
            await load();
            const created = (ST.data?.nodes || []).find(n => n.id === res.node?.id);
            if (created) openInspector(created);
          } catch (e) {
            msgEl.className = "toast is-err";
            msgEl.textContent = e.message;
          }
        }
      }
    });
    drawerEl.append(
      he("div", { class: "dr-head" },
        he("div", null, he("div", { class: "dr-lbl", text: "ADD NODE" }), he("h3", { text: "Create Node" })),
        he("button", { class: "btn", type: "button", text: "Close", on: { click: closeDrawer } })),
      he("div", { class: "dr-card" },
        he("div", { class: "fld" }, he("label", { text: "Title" }), titleInp),
        he("div", { class: "dr-grid" },
          he("div", { class: "fld" }, he("label", { text: "Owner / Dev" }), devInp),
          he("div", { class: "fld" }, he("label", { text: "Status" }), statusSel)),
        he("div", { class: "dr-grid" },
          he("div", { class: "fld" }, he("label", { text: "Stage Column (1-9)" }), stageInp),
          he("div", { class: "fld" }, he("label", { text: "Progress %" }), progInp)),
        he("div", { class: "fld" }, he("label", { text: "Connect From Prerequisite (Optional)" }), depSel),
        he("div", { class: "fld" }, he("label", { text: "Description / Notes" }), noteInp),
        he("div", { class: "dr-row" }, saveBtn, msgEl))
    );
    titleInp.focus();
  }

  function openNewEdgeForm(presetFrom) {
    ST.selectedId = null;
    clear(drawerEl);
    drawerEl.hidden = false;
    const nodes = ST.data?.nodes || [];
    const fromSel = he("select", { class: "sel" },
      ...nodes.map(n => he("option", { value: n.id, text: `${trim(n.title, 42)}` })));
    if (presetFrom) fromSel.value = presetFrom;
    const toSel = he("select", { class: "sel" },
      ...nodes.map(n => he("option", { value: n.id, text: `${trim(n.title, 42)}` })));
    if (nodes.length > 1 && toSel.value === fromSel.value) toSel.value = nodes[1].id;
    const kindSel = he("select", { class: "sel" },
      he("option", { value: "active", text: "Active Flow (Blue Pulse)" }),
      he("option", { value: "done", text: "Completed / Unlocked (Green)" }),
      he("option", { value: "waiting", text: "Waiting / Blocked (Amber Dashed)" }));
    const msgEl = he("div", { class: "toast" });
    const connectBtn = he("button", {
      class: "btn primary", type: "button", text: "Connect Nodes",
      on: {
        click: async () => {
          if (!fromSel.value || !toSel.value || fromSel.value === toSel.value) {
            msgEl.className = "toast is-err"; msgEl.textContent = "Pick two different nodes."; return;
          }
          try {
            await apiPost({ action: "connect", from: fromSel.value, to: toSel.value, kind: kindSel.value });
            closeDrawer();
            await load();
          } catch (e) {
            msgEl.className = "toast is-err"; msgEl.textContent = e.message;
          }
        }
      }
    });
    drawerEl.append(
      he("div", { class: "dr-head" },
        he("div", null, he("div", { class: "dr-lbl", text: "ANIMATED EDGE" }), he("h3", { text: "Connect Two Nodes" })),
        he("button", { class: "btn", type: "button", text: "Close", on: { click: closeDrawer } })),
      he("div", { class: "dr-card" },
        he("div", { class: "fld" }, he("label", { text: "From Node" }), fromSel),
        he("div", { class: "fld" }, he("label", { text: "To Node" }), toSel),
        he("div", { class: "fld" }, he("label", { text: "Line Style" }), kindSel),
        he("div", { class: "dr-row" }, connectBtn, msgEl))
    );
  }

  function openInspector(node, opts) {
    const tab = (opts && opts.tab) || "overview";
    const editNote = Boolean(opts && opts.editNote);
    ST.selectedId = node.id;
    clear(drawerEl);
    drawerEl.hidden = false;

    const isCustom = node.kind === "custom";
    const allNodes = ST.data?.nodes || [];
    const byId = new Map(allNodes.map(n => [n.id, n]));
    const allPrs = ST.data?.prs || [];
    const vaultDocs = ST.data?.vault_docs || [];
    const nodeDocs = node.docs || [];
    const pulses = (ST.data?.pulses || []).filter(p => p.goal_id === node.id || (p.dev && p.dev.toLowerCase() === String(node.dev || "").toLowerCase()));
    const prs = allPrs.filter(p => p.author.toLowerCase() === String(node.dev || "").toLowerCase());
    const myEdges = (ST.data?.edges || []).filter(e => e.from === node.id || e.to === node.id);

    const reopen = (nextOpts) => {
      const fresh = (ST.data?.nodes || []).find(n => n.id === node.id) || node;
      openInspector(fresh, nextOpts);
    };

    // Clean Header + Meta
    const head = he("div", { class: "dr-head" },
      he("div", null,
        he("h3", { text: node.title }),
        he("div", { class: "dr-meta" },
          he("span", { class: "dr-badge is-" + (node.status || "idle"), text: `${node.progress || 0}% · ${String(node.status || "idle").toUpperCase()}` }),
          he("span", { text: "@" + (node.dev || "Unassigned") }),
          node.total ? he("span", { text: `${node.done || 0}/${node.total} milestones` }) : null)),
      he("button", { class: "btn", type: "button", text: "Close", on: { click: closeDrawer } }));

    // 3 Clean Tabs (hide Edit tab in read-only shared view)
    const tabs = he("div", { class: "dr-tabs", role: "tablist" },
      he("button", { class: "dr-tab", type: "button", role: "tab", "aria-selected": String(tab === "overview"), text: "Overview", on: { click: () => reopen({ tab: "overview" }) } }),
      he("button", { class: "dr-tab", type: "button", role: "tab", "aria-selected": String(tab === "links"), text: `Connections (${myEdges.length})`, on: { click: () => reopen({ tab: "links" }) } }),
      !ST.readOnly ? he("button", { class: "dr-tab", type: "button", role: "tab", "aria-selected": String(tab === "edit"), text: isCustom ? "Edit Node" : "Actions", on: { click: () => reopen({ tab: "edit" }) } }) : null);

    const bodyCards = [];

    if (tab === "overview") {
      // Compact progress strip
      const barFill = he("i", { class: "is-" + (node.status || "working") });
      barFill.style.width = `${Math.max(0, Math.min(100, node.progress || 0))}%`;
      bodyCards.push(he("div", { class: "dr-card" },
        he("div", { class: "dr-bar" }, barFill),
        node.next_step ? he("div", { style: "font-size:12.5px;color:var(--ink2)", text: "Next: " + node.next_step }) : null));

      // Description card: clean read view by default, spacious editor on click
      const hasNote = Boolean(String(node.note || "").trim());
      if (!editNote && hasNote) {
        const notePrev = he("div", { class: "note-preview" });
        renderRichNote(notePrev, node.note, allPrs);
        bodyCards.push(he("div", { class: "dr-card" },
          he("div", { class: "dr-card-hd" },
            he("span", { class: "dr-lbl", text: "Description" }),
            !ST.readOnly ? he("button", { class: "btn", type: "button", text: "Edit", on: { click: () => reopen({ tab: "overview", editNote: true }) } }) : null),
          notePrev));
      } else if (!editNote && !hasNote) {
        bodyCards.push(he("div", { class: "dr-card" },
          he("div", { class: "dr-card-hd" },
            he("span", { class: "dr-lbl", text: "Description" }),
            !ST.readOnly ? he("button", { class: "btn primary", type: "button", text: "+ Add Description", on: { click: () => reopen({ tab: "overview", editNote: true }) } }) : null),
          he("div", { style: "color:var(--mute);font-size:12.5px", text: "No description yet." })));
      } else {
        const noteInp = he("textarea", { class: "ta", placeholder: "Write notes, paste https:// links, PR #123, or file paths like app/flow_board.py..." });
        noteInp.value = String(node.note || "").replace(/\\r\\n|\\n/g, "\n");
        const autoFitTa = () => {
          noteInp.style.height = "auto";
          noteInp.style.height = Math.max(170, Math.min(460, noteInp.scrollHeight + 8)) + "px";
        };
        setTimeout(autoFitTa, 0);

        const prPick = he("select", { class: "sel" },
          he("option", { value: "", text: "+ Insert open PR..." }),
          ...allPrs.slice(0, 25).map(p => he("option", { value: `[${p.repo.split("/").pop()} #${p.number}](${p.url})`, text: `#${p.number} ${trim(p.title, 34)}` })));
        prPick.addEventListener("change", () => {
          if (!prPick.value) return;
          noteInp.value = (noteInp.value ? noteInp.value + "\n" : "") + prPick.value;
          prPick.value = "";
        });
        const linkInp = he("input", { class: "inp", placeholder: "File path or URL..." });
        const insertLinkBtn = he("button", {
          class: "btn", type: "button", text: "+ Insert",
          on: {
            click: () => {
              const v = linkInp.value.trim();
              if (!v) return;
              const token = /^https?:\/\//i.test(v) ? v : ("`" + v + "`");
              noteInp.value = (noteInp.value ? noteInp.value + "\n" : "") + token;
              linkInp.value = "";
            }
          }
        });
        const descMsg = he("span", { class: "toast" });
        const saveDescBtn = he("button", {
          class: "btn primary", type: "button", text: "Save Description",
          on: {
            click: async () => {
              try {
                await apiPost({ action: "set_note", id: node.id, note: noteInp.value.trim() });
                await load();
                reopen({ tab: "overview", editNote: false });
              } catch (e) { descMsg.className = "toast is-err"; descMsg.textContent = e.message; }
            }
          }
        });
        bodyCards.push(he("div", { class: "dr-card" },
          he("div", { class: "dr-card-hd" },
            he("span", { class: "dr-lbl", text: "Edit Description" }),
            he("button", { class: "btn", type: "button", text: "Cancel", on: { click: () => reopen({ tab: "overview", editNote: false }) } })),
          noteInp,
          allPrs.length ? prPick : null,
          he("div", { class: "dr-row" }, he("div", { style: "flex:1" }, linkInp), insertLinkBtn),
          he("div", { class: "dr-row" }, saveDescBtn, descMsg)));
      }

      // Repo Folders card (spawns DIR satellites on the Flowchart)
      const nodeFolders = node.folders || [];
      const fldInp = he("input", { class: "inp", placeholder: "e.g. opencw/Services or Radicle/src/nif" });
      const doAddFolder = async () => {
        const v = fldInp.value.trim();
        if (!v) return;
        await apiPost({ action: "add_folder", id: node.id, folder: v });
        fldInp.value = "";
        await load();
        if (ST.spawnSatellites) ST.spawnSatellites(node.id);
        reopen({ tab: "overview" });
      };
      fldInp.addEventListener("keydown", e => { if (e.key === "Enter") doAddFolder(); });
      bodyCards.push(he("div", { class: "dr-card" },
        he("div", { class: "dr-card-hd" },
          he("span", { class: "dr-lbl", text: `Repo Folders (${nodeFolders.length})` }),
          nodeFolders.length ? he("button", { class: "btn", type: "button", text: "Show on Graph", on: { click: () => { if (ST.spawnSatellites) ST.spawnSatellites(node.id); } } }) : null),
        ...(nodeFolders.length ? nodeFolders.map(fp => he("div", { class: "edge-item" },
          he("span", { class: "file-chip", text: fp, title: "Click to copy", on: { click: () => { if (navigator.clipboard) navigator.clipboard.writeText(fp).catch(() => {}); } } }),
          !ST.readOnly ? he("button", {
            class: "btn danger", type: "button", text: "×",
            on: { click: async () => { await apiPost({ action: "remove_folder", id: node.id, folder: fp }); await load(); if (ST.spawnSatellites) ST.spawnSatellites(node.id); reopen({ tab: "overview" }); } }
          }) : null)) : [he("div", { style: "color:var(--mute);font-size:12.5px", text: "Add a repo folder below to spawn a live DIR node on the flowchart." })]),
        !ST.readOnly ? he("div", { class: "dr-row" }, he("div", { style: "flex:1" }, fldInp), he("button", { class: "btn primary", type: "button", text: "+ Folder", on: { click: doAddFolder } })) : null));

      // Attached Docs Vault documents card
      const docPick = he("select", { class: "sel" },
        he("option", { value: "", text: "+ Attach Doc from Docs Vault..." }),
        ...vaultDocs.filter(vd => !nodeDocs.some(nd => nd.id === vd.id)).map(vd => he("option", { value: vd.id, text: `${trim(vd.name, 42)}` + (vd.channel ? ` (#${vd.channel})` : "") })));
      docPick.addEventListener("change", async () => {
        if (!docPick.value) return;
        await apiPost({ action: "attach_doc", id: node.id, doc_id: docPick.value });
        await load();
        reopen({ tab: "overview" });
      });
      if (nodeDocs.length || (!ST.readOnly && vaultDocs.length)) {
        bodyCards.push(he("div", { class: "dr-card" },
          he("div", { class: "dr-card-hd" },
            he("span", { class: "dr-lbl", text: `Docs (${nodeDocs.length})` }),
            he("a", { class: "btn", href: "/review/#chat", text: "Docs Vault →" })),
          ...(nodeDocs.length ? nodeDocs.map(d => he("div", { class: "edge-item" },
            he("a", { href: d.url, target: "_blank", rel: "noopener noreferrer", text: trim(d.name, 40) }),
            !ST.readOnly ? he("button", {
              class: "btn danger", type: "button", text: "×",
              on: { click: async () => { await apiPost({ action: "detach_doc", id: node.id, doc_id: d.id }); await load(); reopen({ tab: "overview" }); } }
            }) : null)) : [he("div", { style: "color:var(--mute);font-size:12.5px", text: "No docs attached yet." })]),
          (!ST.readOnly && vaultDocs.length) ? docPick : null));
      }

      if (pulses.length) {
        bodyCards.push(he("div", { class: "dr-card" },
          he("div", { class: "dr-lbl", text: "Live Agent Pulses" }),
          ...pulses.slice(0, 4).map(p => he("div", { class: "pulse-row is-" + p.status },
            he("strong", { text: `${p.agent} (${p.status})` }),
            he("div", { text: p.note || "Active heartbeat" })))));
      }
    } else if (tab === "links") {
      const connTarget = he("select", { class: "sel" },
        ...allNodes.filter(x => x.id !== node.id).map(x => he("option", { value: x.id, text: trim(x.title, 42) })));
      const connKind = he("select", { class: "sel" },
        he("option", { value: "active", text: "Active (Blue)" }),
        he("option", { value: "done", text: "Done (Green)" }),
        he("option", { value: "waiting", text: "Waiting (Amber)" }));
      bodyCards.push(he("div", { class: "dr-card" },
        he("div", { class: "dr-lbl", text: `Connected Nodes (${myEdges.length})` }),
        ...(myEdges.length ? myEdges.map(e => {
          const otherId = e.from === node.id ? e.to : e.from;
          const other = byId.get(otherId);
          const dir = e.from === node.id ? "→" : "←";
          return he("div", { class: "edge-item" },
            he("span", { text: `${dir} ${trim(other ? other.title : otherId, 36)}` }),
            (!ST.readOnly && e.custom) ? he("button", {
              class: "btn danger", type: "button", text: "×",
              on: { click: async () => { await apiPost({ action: "disconnect", from: e.from, to: e.to }); await load(); reopen({ tab: "links" }); } }
            }) : null);
        }) : [he("div", { style: "color:var(--mute);font-size:12.5px", text: "No connections yet." })]),
        (!ST.readOnly && allNodes.length > 1) ? he("div", { class: "dr-grid" }, connTarget, connKind) : null,
        (!ST.readOnly && allNodes.length > 1) ? he("button", {
          class: "btn primary", type: "button", text: "Connect → Selected Node",
          on: {
            click: async () => {
              if (!connTarget.value) return;
              await apiPost({ action: "connect", from: node.id, to: connTarget.value, kind: connKind.value });
              await load();
              reopen({ tab: "links" });
            }
          }
        }) : null));

      if (prs.length) {
        bodyCards.push(he("div", { class: "dr-card" },
          he("div", { class: "dr-lbl", text: `Open PRs by @${node.dev}` }),
          ...prs.slice(0, 6).map(p => he("a", { href: p.url, target: "_blank", rel: "noopener noreferrer", text: `${p.repo.split("/").pop()} #${p.number} — ${p.title}` }))));
      }
    } else if (tab === "edit") {
      if (isCustom) {
        const tInp = he("input", { class: "inp", value: node.title || "" });
        const dInp = he("input", { class: "inp", value: node.dev || "" });
        const sInp = he("input", { class: "inp", type: "number", min: 1, max: 9, value: (Number(node.stage) || 0) + 1 });
        const pInp = he("input", { class: "inp", type: "number", min: 0, max: 100, value: Number(node.progress) || 0 });
        const stSel = he("select", { class: "sel" },
          ...["working", "done", "waiting", "blocked", "idle"].map(s => he("option", { value: s, text: s.toUpperCase() })));
        stSel.value = node.status || "working";
        const edMsg = he("span", { class: "toast" });
        bodyCards.push(he("div", { class: "dr-card" },
          he("div", { class: "dr-lbl", text: "Edit Custom Node" }),
          he("div", { class: "fld" }, he("label", { text: "Title" }), tInp),
          he("div", { class: "dr-grid" },
            he("div", { class: "fld" }, he("label", { text: "Dev" }), dInp),
            he("div", { class: "fld" }, he("label", { text: "Status" }), stSel)),
          he("div", { class: "dr-grid" },
            he("div", { class: "fld" }, he("label", { text: "Stage (1-9)" }), sInp),
            he("div", { class: "fld" }, he("label", { text: "Progress %" }), pInp)),
          he("div", { class: "dr-row" },
            he("button", {
              class: "btn primary", type: "button", text: "Save Changes",
              on: {
                click: async () => {
                  try {
                    await apiPost({
                      action: "update_node", id: node.id,
                      title: tInp.value.trim(), dev: dInp.value.trim(),
                      stage: Math.max(0, Number(sInp.value || 1) - 1),
                      progress: Math.max(0, Math.min(100, Number(pInp.value || 0))),
                      status: stSel.value,
                    });
                    await load();
                    reopen({ tab: "overview" });
                  } catch (e) { edMsg.className = "toast is-err"; edMsg.textContent = e.message; }
                }
              }
            }),
            he("button", {
              class: "btn danger", type: "button", text: "Delete Node",
              on: {
                click: async () => {
                  try {
                    await apiPost({ action: "delete_node", id: node.id });
                    closeDrawer();
                    await load();
                  } catch (e) { edMsg.className = "toast is-err"; edMsg.textContent = e.message; }
                }
              }
            }),
            edMsg)));
      } else {
        bodyCards.push(he("div", { class: "dr-card" },
          he("div", { class: "dr-lbl", text: "Goal Actions" }),
          he("div", { style: "color:var(--mute);font-size:12.5px", text: `Goal ID: ${node.id}` }),
          he("div", { class: "dr-row" },
            he("a", { class: "btn primary", href: "/review/#goals", text: "Open in Goals Workspace →" }),
            he("button", {
              class: "btn danger", type: "button", text: "Hide from Graph",
              on: { click: async () => { await apiPost({ action: "hide_node", id: node.id }); closeDrawer(); await load(); } }
            }))));
      }
    }

    drawerEl.append(...[head, tabs, ...bodyCards].filter(Boolean));
  }

  function edgeBezier(a, b) {
    const dx = Math.max(46, Math.abs(b.x - (a.x + a.w)) * 0.48);
    return `M ${a.x + a.w} ${a.y + a.h / 2} C ${a.x + a.w + dx} ${a.y + a.h / 2}, ${b.x - dx} ${b.y + b.h / 2}, ${b.x} ${b.y + b.h / 2}`;
  }

  function renderFlowchart(nodes, edges) {
    const root = resetCanvas();
    if (!nodes.length) {
      ST.bounds = { minX: 0, minY: 0, maxX: 600, maxY: 220 };
      root.append(se("text", { x: 300, y: 110, "text-anchor": "middle", class: "node-sub" }, "Empty graph — click '+ Node' above to add your first node."));
      if (ST.needsFit) fitToScreen(); else updateTransform();
      return;
    }
    const maxStage = Math.max(0, ...nodes.map(n => Number(n.stage) || 0));
    const cols = Array.from({ length: maxStage + 1 }, () => []);
    for (const n of nodes) cols[Number(n.stage) || 0].push(n);

    const cardW = 280, colGap = 115, rowGap = 14, padX = 28, padY = 40;
    const savedPos = ST.data?.positions || {};
    const pos = new Map();
    let minX = 0, minY = 0, maxX = 400, maxY = 260;

    cols.forEach((col, ci) => {
      const colX = padX + ci * (cardW + colGap);
      root.append(se("text", { x: colX + cardW / 2, y: 20, "text-anchor": "middle", class: "col-lbl" },
        ci === 0 ? `STAGE 1 · START (${col.length})` : `STAGE ${ci + 1} (${col.length})`));
      let curY = padY;
      col.forEach((n) => {
        const lines = wrapLines(n.title, 31, 4);
        const cardH = 38 + lines.length * 16;
        const custom = savedPos[n.id];
        const x = custom && Number.isFinite(Number(custom.x)) ? Number(custom.x) : colX;
        const y = custom && Number.isFinite(Number(custom.y)) ? Number(custom.y) : curY;
        pos.set(n.id, { x, y, w: cardW, h: cardH, lines, node: n });
        minX = Math.min(minX, x - 20);
        minY = Math.min(minY, y - 34);
        maxX = Math.max(maxX, x + cardW + 28);
        maxY = Math.max(maxY, y + cardH + 24);
        curY += cardH + rowGap;
      });
    });
    ST.bounds = { minX, minY, maxX, maxY };

    const edgeG = se("g");
    root.append(edgeG);
    const edgeRefs = [];
    edges.forEach((e, idx) => {
      const a = pos.get(e.from), b = pos.get(e.to);
      if (!a || !b) return;
      const d = edgeBezier(a, b);
      const cls = e.kind === "done" ? "edge-done" : (e.kind === "active" ? "edge-active" : "edge-wait");
      const pathEl = se("path", { id: "fe-" + idx, class: cls, d });
      edgeG.append(pathEl);
      const orbCls = e.kind === "done" ? "orb-done" : (e.kind === "active" ? "orb-active" : "orb-wait");
      const dur = e.kind === "active" ? "2.1s" : (e.kind === "done" ? "3.4s" : "4.2s");
      const orb = se("circle", { r: e.kind === "active" ? 4.2 : 3.2, class: orbCls });
      const anim = se("animateMotion", { dur, repeatCount: "indefinite", path: d });
      orb.append(anim);
      edgeG.append(orb);
      edgeRefs.push({ from: e.from, to: e.to, pathEl, anim });
    });

    function refreshNodeEdges(nid) {
      for (const er of edgeRefs) {
        if (er.from !== nid && er.to !== nid) continue;
        const a = pos.get(er.from), b = pos.get(er.to);
        if (!a || !b) continue;
        const d = edgeBezier(a, b);
        er.pathEl.setAttribute("d", d);
        er.anim.setAttribute("path", d);
      }
    }

    const nodeG = se("g");
    root.append(nodeG);
    const satG = se("g", { id: "folderSatG" });
    root.append(satG);

    function clearSatellites() { clear(satG); }
    ST.clearSatellites = clearSatellites;

    function spawnFolderSatellites(nid) {
      clear(satG);
      const p = pos.get(nid);
      if (!p) return;
      const folders = p.node.folders || [];
      if (!folders.length) return;
      const satH = 30, satGap = 8, pad = 12;
      const items = folders.map(fp => {
        const label = trim(fp, 38);
        return { fp, label, w: Math.max(150, Math.min(310, 48 + label.length * 6.8)) };
      });
      const maxW = Math.max(...items.map(it => it.w));
      const totalH = items.length * satH + (items.length - 1) * satGap;

      // Exact AABB collision check against every node card on the canvas
      const allRects = [...pos.values()];
      const hitsAny = (x, y, w, h) => allRects.some(r =>
        x < r.x + r.w + pad && x + w + pad > r.x &&
        y < r.y + r.h + pad && y + h + pad > r.y
      );

      // Compute column top/bottom bounds for fallback clear sky
      const colRects = allRects.filter(r => Math.abs(r.x - p.x) < p.w * 0.9);
      const colTop = Math.min(...colRects.map(r => r.y));
      const colBot = Math.max(...colRects.map(r => r.y + r.h));

      // Candidate placements in priority order: above, below, right, left, clear sky above column, clear sky below column
      const cx = p.x + p.w / 2 - maxW / 2;
      const cy = p.y + p.h / 2 - totalH / 2;
      const candidates = [
        { side: "top", x: cx, y: p.y - totalH - 34 },
        { side: "bottom", x: cx, y: p.y + p.h + 34 },
        { side: "right", x: p.x + p.w + 46, y: cy },
        { side: "left", x: p.x - maxW - 46, y: cy },
        { side: "top", x: cx, y: colTop - totalH - 44 },
        { side: "bottom", x: cx, y: colBot + 44 },
      ];
      let chosen = candidates.find(c => !hitsAny(c.x, c.y, maxW, totalH));
      if (!chosen) {
        // Pick whichever clear sky (top or bottom of column) is closer to p
        const topDist = Math.abs(p.y - (colTop - totalH - 44));
        const botDist = Math.abs((colBot + 44) - (p.y + p.h));
        chosen = topDist <= botDist ? candidates[4] : candidates[5];
      }

      items.forEach((it, idx) => {
        const sx = chosen.side === "left" ? chosen.x + (maxW - it.w) : (chosen.side === "right" ? chosen.x : p.x + p.w / 2 - it.w / 2);
        const sy = chosen.y + idx * (satH + satGap);
        let d;
        if (chosen.side === "top") {
          const ax = p.x + p.w / 2, ay = p.y;
          const bx = sx + it.w / 2, by = sy + satH;
          const midY = (ay + by) / 2;
          d = `M ${ax} ${ay} C ${ax} ${midY}, ${bx} ${midY}, ${bx} ${by}`;
        } else if (chosen.side === "bottom") {
          const ax = p.x + p.w / 2, ay = p.y + p.h;
          const bx = sx + it.w / 2, by = sy;
          const midY = (ay + by) / 2;
          d = `M ${ax} ${ay} C ${ax} ${midY}, ${bx} ${midY}, ${bx} ${by}`;
        } else if (chosen.side === "left") {
          const ax = p.x, ay = p.y + p.h / 2;
          const bx = sx + it.w, by = sy + satH / 2;
          d = `M ${ax} ${ay} C ${ax - 28} ${ay}, ${bx + 28} ${by}, ${bx} ${by}`;
        } else {
          const ax = p.x + p.w, ay = p.y + p.h / 2;
          const bx = sx, by = sy + satH / 2;
          d = `M ${ax} ${ay} C ${ax + 28} ${ay}, ${bx - 28} ${by}, ${bx} ${by}`;
        }
        satG.append(se("path", { class: "sat-edge", d }));
        const orb = se("circle", { r: 2.8, class: "sat-orb" });
        orb.append(se("animateMotion", { dur: "1.8s", repeatCount: "indefinite", path: d }));
        satG.append(orb);
        const sg = se("g", { class: "sat-node", transform: `translate(${sx.toFixed(1)},${sy.toFixed(1)})` });
        sg.append(se("rect", { class: "sat-bg", width: it.w, height: satH, rx: 7, ry: 7 }));
        sg.append(se("text", { x: 9, y: 19, class: "sat-tag" }, "DIR"));
        const pTxt = se("text", { x: 36, y: 19, class: "sat-path" }, it.label);
        sg.append(pTxt);
        sg.append(se("title", null, it.fp + " (click to copy folder path)"));
        sg.addEventListener("click", ev => {
          ev.stopPropagation();
          if (navigator.clipboard) navigator.clipboard.writeText(it.fp).catch(() => {});
          pTxt.textContent = "Copied: " + trim(it.fp, 30);
          setTimeout(() => { pTxt.textContent = it.label; }, 1000);
        });
        satG.append(sg);
      });
    }
    ST.spawnSatellites = spawnFolderSatellites;

    for (const [, p] of pos) {
      const n = p.node;
      const g = se("g", { class: "node-g", transform: `translate(${p.x},${p.y})` });
      g.append(se("rect", { class: "node-bg is-" + n.status, width: p.w, height: p.h, rx: 9, ry: 9 }));
      g.append(se("rect", { x: 11, y: p.h - 10, width: p.w - 22, height: 4, rx: 2, fill: "#253046" }));
      const fillW = Math.round(((p.w - 22) * (n.progress || 0)) / 100);
      if (fillW > 0) {
        g.append(se("rect", { x: 11, y: p.h - 10, width: fillW, height: 4, rx: 2, fill: n.status === "done" ? "#4ade80" : (n.status === "waiting" ? "#fbbf24" : "#60a5fa") }));
      }
      const titleEl = se("text", { x: 12, y: 19, class: "node-title" });
      p.lines.forEach((ln, li) => {
        titleEl.append(se("tspan", { x: 12, dy: li === 0 ? 0 : 16 }, ln));
      });
      g.append(titleEl);
      if (n.note) {
        const dot = se("circle", { cx: p.w - 14, cy: 15, r: 3.8, class: "note-dot" });
        dot.append(se("title", null, n.note));
        g.append(dot);
      }
      const nDirs = (n.folders || []).length;
      if (nDirs > 0) {
        const pw = 42, px = p.w - (n.note ? 66 : 52);
        g.append(se("rect", { x: px, y: 7, width: pw, height: 15, rx: 7, class: "dir-pill" }));
        g.append(se("text", { x: px + pw / 2, y: 18, "text-anchor": "middle", class: "dir-pill-txt" }, `${nDirs} dir${nDirs === 1 ? "" : "s"}`));
      }
      const subY = p.h - 19;
      const subTxt = n.kind === "custom"
        ? `@${n.dev} · Custom` + (n.priority ? ` · ${n.priority.toUpperCase()}` : "")
        : `@${n.dev} · ${n.done || 0}/${n.total || 0} ms` + (n.priority ? ` · ${n.priority.toUpperCase()}` : "");
      g.append(se("text", { x: 12, y: subY, class: "node-sub" }, subTxt));
      g.append(se("text", { x: p.w - 12, y: subY, "text-anchor": "end", class: "node-pct" }, `${n.progress || 0}%`));

      // Drag node to move around (owner only); normal click opens inspector + spawns folder satellites
      if (!ST.readOnly) {
        g.addEventListener("pointerdown", e => {
          if (e.button !== 0) return;
          e.stopPropagation();
          ST.nodeDrag = { id: e.pointerId, nodeId: n.id, p, g, startX: e.clientX, startY: e.clientY, origX: p.x, origY: p.y, moved: false, refresh: () => { refreshNodeEdges(n.id); if (ST.selectedId === n.id) spawnFolderSatellites(n.id); } };
        });
      }
      g.addEventListener("click", e => {
        e.stopPropagation();
        if (!ST.dragged) {
          spawnFolderSatellites(n.id);
          openInspector(n);
        }
      });
      nodeG.append(g);
    }
    if (ST.selectedId && pos.has(ST.selectedId)) spawnFolderSatellites(ST.selectedId);
    if (ST.needsFit) fitToScreen(); else updateTransform();
  }

  function hexPoints(cx, cy, r) {
    const pts = [];
    for (let i = 0; i < 6; i++) {
      const ang = (Math.PI / 3) * i - Math.PI / 6;
      pts.push(`${(cx + r * Math.cos(ang)).toFixed(1)},${(cy + r * Math.sin(ang)).toFixed(1)}`);
    }
    return pts.join(" ");
  }

  function renderHive(devs, nodes, pulses) {
    const root = resetCanvas();
    const shownDevs = ST.dev === "all" ? devs : devs.filter(d => d.dev.toLowerCase() === ST.dev);
    const hubR = 112, podR = 128;
    const orbitR = shownDevs.length > 4
      ? Math.max(290, Math.ceil((podR * 2.2 * shownDevs.length) / (2 * Math.PI)))
      : 280;
    const cx = 0, cy = 0;

    let minX = -hubR, maxX = hubR, minY = -hubR, maxY = hubR;
    const podPositions = shownDevs.map((d, i) => {
      const ang = -Math.PI / 2 + (2 * Math.PI * i) / Math.max(1, shownDevs.length);
      const x = cx + orbitR * Math.cos(ang);
      const y = cy + orbitR * Math.sin(ang);
      minX = Math.min(minX, x - podR);
      maxX = Math.max(maxX, x + podR);
      minY = Math.min(minY, y - podR);
      maxY = Math.max(maxY, y + podR);
      return { dev: d, x, y };
    });
    ST.bounds = { minX: minX - 24, minY: minY - 24, maxX: maxX + 24, maxY: maxY + 24 };

    const edgeG = se("g");
    root.append(edgeG);
    podPositions.forEach((pp, i) => {
      const mx = (cx + pp.x) / 2 + (pp.y - cy) * 0.14;
      const my = (cy + pp.y) / 2 - (pp.x - cx) * 0.14;
      const dPath = `M ${pp.x} ${pp.y} Q ${mx} ${my} ${cx} ${cy}`;
      const kind = pp.dev.pct === 100 ? "done" : (pp.dev.active_agents.length || pp.dev.open_prs ? "active" : "waiting");
      addAnimatedEdge(edgeG, "he-" + i, dPath, kind);
    });

    const sum = ST.data?.summary || {};
    const hubG = se("g");
    hubG.append(se("polygon", { class: "hex-bg", points: hexPoints(cx, cy, hubR) }));
    const perim = 6 * hubR;
    const progLen = (perim * (sum.overall_pct || 0)) / 100;
    hubG.append(se("polygon", { class: "hex-prog", points: hexPoints(cx, cy, hubR), "stroke-dasharray": `${progLen.toFixed(1)} ${perim.toFixed(1)}` }));
    hubG.append(se("text", { x: cx, y: cy - 16, "text-anchor": "middle", class: "hex-title" }, trim(ST.data?.board?.name || "Director Hub", 18)));
    hubG.append(se("text", { x: cx, y: cy + 8, "text-anchor": "middle", class: "node-pct" }, `${sum.overall_pct || 0}% overall`));
    hubG.append(se("text", { x: cx, y: cy + 28, "text-anchor": "middle", class: "hex-sub" }, `${sum.total_nodes || 0} nodes`));
    hubG.append(se("text", { x: cx, y: cy + 46, "text-anchor": "middle", class: "hex-sub" }, `${sum.open_prs || 0} open PRs · ${pulses.length} pulses`));
    root.append(hubG);

    for (const pp of podPositions) {
      const d = pp.dev;
      const g = se("g", { class: "node-g" });
      g.append(se("polygon", { class: "hex-bg", points: hexPoints(pp.x, pp.y, podR) }));
      const pPerim = 6 * podR;
      const pLen = (pPerim * (d.pct || 0)) / 100;
      g.append(se("polygon", { class: "hex-prog", points: hexPoints(pp.x, pp.y, podR), "stroke-dasharray": `${pLen.toFixed(1)} ${pPerim.toFixed(1)}` }));
      g.append(se("text", { x: pp.x, y: pp.y - 34, "text-anchor": "middle", class: "hex-title" }, d.dev === "Unassigned" ? "Unassigned" : "@" + d.dev));
      g.append(se("text", { x: pp.x, y: pp.y - 12, "text-anchor": "middle", class: "node-pct" }, `${d.pct}%` + (d.total_ms ? ` (${d.done_ms}/${d.total_ms})` : "")));
      g.append(se("text", { x: pp.x, y: pp.y + 8, "text-anchor": "middle", class: "hex-sub" }, `${d.goals} nodes · ${d.open_prs} PRs`));
      const devGoals = nodes.filter(n => n.dev.toLowerCase() === d.dev.toLowerCase()).slice(0, 8);
      devGoals.forEach((dg, idx) => {
        const col = idx % 4, row = Math.floor(idx / 4);
        const gx = pp.x - 42 + col * 28, gy = pp.y + 32 + row * 24;
        const fill = dg.status === "done" ? "#4ade80" : (dg.status === "working" ? "#60a5fa" : "#fbbf24");
        const dot = se("circle", { cx: gx, cy: gy, r: 7, fill, stroke: "#090c12", "stroke-width": 2 });
        dot.append(se("title", null, `${dg.title} (${dg.progress}%)`));
        dot.addEventListener("click", ev => { ev.stopPropagation(); if (!ST.dragged) openInspector(dg); });
        g.append(dot);
      });
      g.addEventListener("click", () => {
        if (ST.dragged) return;
        ST.dev = ST.dev === d.dev.toLowerCase() ? "all" : d.dev.toLowerCase();
        ST.needsFit = true;
        paint();
      });
      root.append(g);
    }
    if (ST.needsFit) fitToScreen(); else updateTransform();
  }

  function paint() {
    if (!ST.data) return;
    const allBoards = ST.data.boards || [];
    const archivedBoards = allBoards.filter(b => b.archived);
    const curBoard = ST.data.board || { id: "main", archived: false };
    ST.board = curBoard.id || "main";
    syncUrl();
    if (ST.readOnly) {
      rolePill.textContent = "Shared · Read Only";
      boardSel.hidden = true;
      shareBtn.hidden = true;
      document.getElementById("newGraphBtn").hidden = true;
      archGraphBtn.hidden = true;
      showArchBtn.hidden = true;
      delGraphBtn.hidden = true;
      document.getElementById("addNodeBtn").hidden = true;
      document.getElementById("addEdgeBtn").hidden = true;
      document.getElementById("organizeBtn").hidden = true;
      resetLayoutBtn.hidden = true;
      document.title = (curBoard.name || "Progress Flow") + " — Shared Flow";
    } else {
      const visibleBoards = allBoards.filter(b => !b.archived || ST.showArchived || b.id === ST.board);
      clear(boardSel);
      for (const b of visibleBoards) {
        boardSel.append(he("option", { value: b.id, text: b.archived ? `[Archived] ${b.name}` : b.name }));
      }
      boardSel.value = ST.board;
      shareBtn.textContent = curBoard.share_token ? "Share · ON" : "Share";
      archBadge.hidden = !curBoard.archived;
      archGraphBtn.hidden = ST.board === "main";
      archGraphBtn.textContent = curBoard.archived ? "Restore Graph" : "Archive";
      showArchBtn.hidden = archivedBoards.length === 0;
      showArchBtn.textContent = ST.showArchived ? `Hide Archived (${archivedBoards.length})` : `Archived (${archivedBoards.length})`;
      delGraphBtn.hidden = ST.board === "main";
      resetLayoutBtn.hidden = Object.keys(ST.data.positions || {}).length === 0;
      document.title = (curBoard.name || "Progress Flow") + " — Progress Flow";
    }

    const sum = ST.data.summary || {};
    clear(kpisEl);
    kpisEl.append(
      he("div", { class: "kpi is-ok" }, he("span", { text: "Progress" }), he("strong", { text: `${sum.overall_pct || 0}%` })),
      he("div", { class: "kpi is-sig" }, he("span", { text: "Active" }), he("strong", { text: String(sum.working_nodes || 0) })),
      he("div", { class: "kpi is-warn" }, he("span", { text: "Waiting" }), he("strong", { text: String(sum.waiting_nodes || 0) })),
      he("div", { class: "kpi is-ok" }, he("span", { text: "Done" }), he("strong", { text: String(sum.done_nodes || 0) })),
      he("div", { class: "kpi" }, he("span", { text: "Open PRs" }), he("strong", { text: String(sum.open_prs || 0) })),
      he("div", { class: "kpi is-sig" }, he("span", { text: "Pulses" }), he("strong", { text: String(sum.live_pulses || 0) }))
    );

    const devs = ST.data.devs || [];
    const hiddenIds = ST.data.hidden_ids || [];
    clear(pillsEl);
    pillsEl.append(he("button", { class: "pill", type: "button", "aria-pressed": String(ST.dev === "all"), text: `All (${(ST.data.nodes || []).length})`, on: { click: () => { ST.dev = "all"; ST.needsFit = true; paint(); } } }));
    for (const d of devs) {
      const k = d.dev.toLowerCase();
      pillsEl.append(he("button", { class: "pill", type: "button", "aria-pressed": String(ST.dev === k), text: `${d.dev === "Unassigned" ? "Unassigned" : "@" + d.dev} · ${d.pct}%`, on: { click: () => { ST.dev = ST.dev === k ? "all" : k; ST.needsFit = true; paint(); } } }));
    }
    if (hiddenIds.length) {
      pillsEl.append(he("button", {
        class: "pill", type: "button", text: `Restore Hidden (${hiddenIds.length})`,
        on: { click: async () => { await apiPost({ action: "unhide_node", id: "*" }); ST.needsFit = true; await load(); } }
      }));
    }

    const allNodes = ST.data.nodes || [];
    const nodes = ST.dev === "all" ? allNodes : allNodes.filter(n => n.dev.toLowerCase() === ST.dev);
    const nodeIds = new Set(nodes.map(n => n.id));
    const edges = (ST.data.edges || []).filter(e => nodeIds.has(e.from) && nodeIds.has(e.to));

    if (ST.mode === "hive") renderHive(devs, allNodes, ST.data.pulses || []);
    else renderFlowchart(nodes, edges);

    updEl.textContent = "Updated " + new Date().toLocaleTimeString();
  }

  async function load() {
    try {
      const url = ST.readOnly
        ? "/review/api/flow/s/" + encodeURIComponent(ST.shareToken)
        : "/review/api/flow?board=" + encodeURIComponent(ST.board);
      const r = await fetch(url, { credentials: "same-origin" });
      if (!r.ok) { updEl.textContent = "Access denied or graph not found (HTTP " + r.status + ")"; return; }
      ST.data = await r.json();
      paint();
    } catch (e) {
      updEl.textContent = "Could not load live flow: " + e.message;
    }
  }

  // Interactive node dragging + background pan & wheel zoom
  window.addEventListener("pointermove", e => {
    if (ST.nodeDrag && ST.nodeDrag.id === e.pointerId) {
      const nd = ST.nodeDrag;
      const dx = e.clientX - nd.startX;
      const dy = e.clientY - nd.startY;
      if (!nd.moved && (Math.abs(dx) > 4 || Math.abs(dy) > 4)) {
        nd.moved = true;
        ST.dragged = true;
        nd.g.classList.add("is-dragging");
      }
      if (!nd.moved) return;
      nd.p.x = Math.round((nd.origX + dx / ST.zoom) * 10) / 10;
      nd.p.y = Math.round((nd.origY + dy / ST.zoom) * 10) / 10;
      nd.g.setAttribute("transform", `translate(${nd.p.x},${nd.p.y})`);
      nd.refresh();
    }
  });
  window.addEventListener("pointerup", async e => {
    if (ST.nodeDrag && ST.nodeDrag.id === e.pointerId) {
      const nd = ST.nodeDrag;
      ST.nodeDrag = null;
      nd.g.classList.remove("is-dragging");
      if (nd.moved) {
        setTimeout(() => { ST.dragged = false; }, 0);
        if (ST.data) {
          ST.data.positions = ST.data.positions || {};
          ST.data.positions[nd.nodeId] = { x: nd.p.x, y: nd.p.y };
          resetLayoutBtn.hidden = false;
        }
        try { await apiPost({ action: "move_node", id: nd.nodeId, x: nd.p.x, y: nd.p.y }); } catch (_) {}
      }
    }
  });

  wrap.addEventListener("pointerdown", e => {
    if (e.button !== 0 && e.button !== 1) return;
    ST.drag = { id: e.pointerId, startX: e.clientX, startY: e.clientY, panX: ST.panX, panY: ST.panY, captured: false };
    ST.dragged = false;
  });
  wrap.addEventListener("pointermove", e => {
    if (!ST.drag || ST.drag.id !== e.pointerId) return;
    const dx = e.clientX - ST.drag.startX;
    const dy = e.clientY - ST.drag.startY;
    if (!ST.dragged && (Math.abs(dx) > 4 || Math.abs(dy) > 4)) {
      ST.dragged = true;
      wrap.classList.add("is-panning");
      if (!ST.drag.captured) {
        ST.drag.captured = true;
        try { wrap.setPointerCapture(e.pointerId); } catch (_) {}
      }
    }
    if (!ST.dragged) return;
    ST.panX = ST.drag.panX + dx;
    ST.panY = ST.drag.panY + dy;
    updateTransform();
  });
  function endPan(e) {
    if (!ST.drag || (e && ST.drag.id !== e.pointerId)) return;
    if (ST.drag.captured) {
      try { wrap.releasePointerCapture(ST.drag.id); } catch (_) {}
    }
    ST.drag = null;
    wrap.classList.remove("is-panning");
    setTimeout(() => { ST.dragged = false; }, 0);
  }
  wrap.addEventListener("pointerup", endPan);
  wrap.addEventListener("pointercancel", endPan);
  wrap.addEventListener("wheel", e => {
    e.preventDefault();
    const factor = e.deltaY < 0 ? 1.12 : 0.89;
    zoomAt(ST.zoom * factor, e.clientX, e.clientY);
  }, { passive: false });
  wrap.addEventListener("dblclick", e => {
    if (e.target === wrap || e.target === svg) fitToScreen();
  });

  boardSel.addEventListener("change", () => {
    ST.board = boardSel.value || "main";
    ST.dev = "all";
    ST.needsFit = true;
    closeDrawer();
    load();
  });
  shareBtn.addEventListener("click", openShareDrawer);
  document.getElementById("newGraphBtn").addEventListener("click", openNewGraphForm);
  archGraphBtn.addEventListener("click", async () => {
    if (ST.board === "main") return;
    const isArch = Boolean(ST.data?.board?.archived);
    await apiPost({ action: isArch ? "unarchive_board" : "archive_board", id: ST.board });
    if (!isArch) { ST.board = "main"; ST.needsFit = true; closeDrawer(); }
    await load();
  });
  showArchBtn.addEventListener("click", () => {
    ST.showArchived = !ST.showArchived;
    paint();
  });
  resetLayoutBtn.addEventListener("click", async () => {
    await apiPost({ action: "reset_layout" });
    ST.needsFit = true;
    await load();
  });
  delGraphBtn.addEventListener("click", async () => {
    if (ST.board === "main") return;
    if (!confirm("Delete this custom graph and all its nodes?")) return;
    await apiPost({ action: "delete_board", id: ST.board });
    ST.board = "main";
    ST.dev = "all";
    ST.needsFit = true;
    closeDrawer();
    await load();
  });
  async function organizeGraph() {
    if (!ST.data) return;
    const allNodes = ST.data.nodes || [];
    const nodes = ST.dev === "all" ? allNodes : allNodes.filter(n => n.dev.toLowerCase() === ST.dev);
    if (!nodes.length) return;
    const idSet = new Set(nodes.map(n => n.id));
    const edges = (ST.data.edges || []).filter(e => idSet.has(e.from) && idSet.has(e.to));

    // Build adjacency maps
    const parents = new Map(nodes.map(n => [n.id, []]));
    const children = new Map(nodes.map(n => [n.id, []]));
    const adj = new Map(nodes.map(n => [n.id, new Set()]));
    for (const e of edges) {
      parents.get(e.to).push(e.from);
      children.get(e.from).push(e.to);
      adj.get(e.from).add(e.to);
      adj.get(e.to).add(e.from);
    }

    // Group connected components (chains with edges first, standalone nodes last)
    const compId = new Map();
    const compSize = new Map();
    let cid = 0;
    for (const n of nodes) {
      if (compId.has(n.id)) continue;
      const q = [n.id], members = [];
      compId.set(n.id, cid);
      while (q.length) {
        const cur = q.shift();
        members.push(cur);
        for (const nxt of adj.get(cur)) {
          if (!compId.has(nxt)) { compId.set(nxt, cid); q.push(nxt); }
        }
      }
      compSize.set(cid, members.length);
      cid++;
    }

    // Group by stage column
    const maxStage = Math.max(0, ...nodes.map(n => Number(n.stage) || 0));
    const cols = Array.from({ length: maxStage + 1 }, () => []);
    for (const n of nodes) cols[Number(n.stage) || 0].push(n);

    // Initial order: larger connected chains first, then by component id, then title
    for (const col of cols) {
      col.sort((a, b) => {
        const sa = compSize.get(compId.get(a.id)) || 1;
        const sb = compSize.get(compId.get(b.id)) || 1;
        if ((sb > 1) !== (sa > 1)) return sb > 1 ? 1 : -1;
        if (sb !== sa) return sb - sa;
        const ca = compId.get(a.id), cb = compId.get(b.id);
        if (ca !== cb) return ca - cb;
        return String(a.title || "").localeCompare(String(b.title || ""));
      });
    }

    // 4-pass forward + backward barycenter crossing minimization
    const rankOf = new Map();
    const refreshRanks = () => {
      for (const col of cols) col.forEach((n, idx) => rankOf.set(n.id, idx));
    };
    refreshRanks();
    for (let pass = 0; pass < 4; pass++) {
      for (let c = 1; c < cols.length; c++) {
        cols[c].sort((a, b) => {
          const pa = parents.get(a.id), pb = parents.get(b.id);
          const ba = pa.length ? pa.reduce((s, id) => s + (rankOf.get(id) ?? 0), 0) / pa.length : 9999 + (rankOf.get(a.id) ?? 0);
          const bb = pb.length ? pb.reduce((s, id) => s + (rankOf.get(id) ?? 0), 0) / pb.length : 9999 + (rankOf.get(b.id) ?? 0);
          return ba - bb;
        });
        refreshRanks();
      }
      for (let c = cols.length - 2; c >= 0; c--) {
        cols[c].sort((a, b) => {
          const ca = children.get(a.id), cb = children.get(b.id);
          const ba = ca.length ? ca.reduce((s, id) => s + (rankOf.get(id) ?? 0), 0) / ca.length : 9999 + (rankOf.get(a.id) ?? 0);
          const bb = cb.length ? cb.reduce((s, id) => s + (rankOf.get(id) ?? 0), 0) / cb.length : 9999 + (rankOf.get(b.id) ?? 0);
          return ba - bb;
        });
        refreshRanks();
      }
    }

    // Compute clean aligned (x, y) coordinates with extra gap between connected chains and standalone nodes
    const cardW = 280, colGap = 145, rowGap = 16, padX = 28, padY = 40;
    const heightOf = n => 38 + wrapLines(n.title, 31, 4).length * 16;
    const positions = {};
    const yCenter = new Map();

    cols.forEach((col, ci) => {
      const x = padX + ci * (cardW + colGap);
      let curY = padY;
      let prevConnected = null;
      for (const n of col) {
        const h = heightOf(n);
        const isConn = (compSize.get(compId.get(n.id)) || 1) > 1;
        if (prevConnected === true && !isConn) curY += 28;
        let targetY = curY;
        const ps = (parents.get(n.id) || []).filter(pid => yCenter.has(pid));
        if (ps.length) {
          const avgCy = ps.reduce((s, pid) => s + yCenter.get(pid), 0) / ps.length;
          targetY = Math.max(curY, Math.round(avgCy - h / 2));
        }
        positions[n.id] = { x, y: targetY };
        yCenter.set(n.id, targetY + h / 2);
        curY = targetY + h + rowGap;
        prevConnected = isConn;
      }
    });

    ST.data.positions = Object.assign({}, ST.data.positions || {}, positions);
    ST.mode = "flow";
    document.getElementById("modeFlow").setAttribute("aria-pressed", "true");
    document.getElementById("modeHive").setAttribute("aria-pressed", "false");
    ST.needsFit = true;
    paint();
    try { await apiPost({ action: "set_positions", positions: ST.data.positions }); } catch (_) {}
  }

  document.getElementById("addNodeBtn").addEventListener("click", openNewNodeForm);
  document.getElementById("addEdgeBtn").addEventListener("click", () => openNewEdgeForm());
  document.getElementById("organizeBtn").addEventListener("click", organizeGraph);

  document.getElementById("modeFlow").addEventListener("click", () => {
    ST.mode = "flow";
    ST.needsFit = true;
    document.getElementById("modeFlow").setAttribute("aria-pressed", "true");
    document.getElementById("modeHive").setAttribute("aria-pressed", "false");
    paint();
  });
  document.getElementById("modeHive").addEventListener("click", () => {
    ST.mode = "hive";
    ST.needsFit = true;
    document.getElementById("modeFlow").setAttribute("aria-pressed", "false");
    document.getElementById("modeHive").setAttribute("aria-pressed", "true");
    paint();
  });
  document.getElementById("zoomInBtn").addEventListener("click", () => zoomAt(ST.zoom * 1.18));
  document.getElementById("zoomOutBtn").addEventListener("click", () => zoomAt(ST.zoom / 1.18));
  document.getElementById("zoomFitBtn").addEventListener("click", fitToScreen);
  window.addEventListener("resize", () => { if (ST.data && ST.needsFit) fitToScreen(); else syncSvgSize(); });
  if (typeof ResizeObserver === "function") {
    new ResizeObserver(() => { if (ST.data && ST.needsFit) fitToScreen(); else syncSvgSize(); }).observe(wrap);
  }
  document.getElementById("refreshBtn").addEventListener("click", load);
  document.getElementById("pauseBtn").addEventListener("click", e => {
    ST.live = !ST.live;
    e.currentTarget.textContent = ST.live ? "Live: ON" : "Live: PAUSED";
  });

  load();
  ST.timer = setInterval(() => { if (ST.live && !document.hidden) load(); }, 10000);
})();
</script>
</body>
</html>
"""
    return doc.replace("__INIT_BOARD__", init_b).replace("__SHARE_TOKEN__", tok)
