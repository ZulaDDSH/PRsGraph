"""Reverse-Engineering (RE) Library: SQLite FTS5 index, symbol/function/record catalog,
document reader, PR context lookup, and DeepSeek study-batch provider for /re-docs."""
import os
import re
import sqlite3
import threading
import time
from pathlib import Path

PR = None

TEXT_EXTS = {
    ".md", ".txt", ".h", ".hpp", ".cpp", ".c", ".cc", ".cxx",
    ".py", ".psc", ".json", ".csv", ".tsv", ".yaml", ".yml",
    ".ini", ".cfg", ".xml", ".cmake", ".ps1",
}
SKIP_DIRS = {".git", "__pycache__", "node_modules", ".venv", "venv"}
MAX_READ_BYTES = 128 * 1024
MAX_FTS_CHARS = 48 * 1024
MAX_SYMBOLS_PER_FILE = 40
BATCH_COMMIT = 400

RE_FUN = re.compile(r"\bFUN_[0-9a-fA-F]{6,12}\b")
RE_RVA = re.compile(r"\b0x14[0-9a-fA-F]{5,8}\b")
RE_CPP_METHOD = re.compile(r"\b((?:RE::)?[A-Za-z_][A-Za-z0-9_]{2,40}::[A-Za-z0-9_~]{2,48})\b")
RE_CLASS_DECL = re.compile(r"\b(?:class|struct)\s+(?:alignas\([^)]*\)\s+)?((?:RE::)?[A-Za-z_][A-Za-z0-9_]{2,55})\b")
RE_ENGINE_TYPE = re.compile(r"\b((?:RE::)?(?:TES|BGS|BS|Ni|hkp|bhk)[A-Z][A-Za-z0-9_]{2,45})\b")
RE_HEADING = re.compile(r"^#{1,4}\s+(.+)$", re.M)

RECORD_TAGS = frozenset({
    "LAND", "NAVM", "CELL", "WRLD", "NPC_", "WEAP", "ARMO", "STAT", "SCOL",
    "MSTT", "TACT", "ACTI", "CONT", "DOOR", "LIGH", "FURN", "REFR", "ACHR",
    "QUST", "DIAL", "INFO", "PACK", "PERK", "SPEL", "MGEF", "ENCH", "ALCH",
    "INGR", "MISC", "KYWD", "AVIF", "GMST", "GLOB", "FACT", "RACE", "CLAS",
    "HAIR", "HDPT", "EYES", "TXST", "BGSM", "BGEM", "MATO", "VISI", "PCMB",
    "VNML", "VHGT", "VCLR", "ATXT", "VTXT", "NVNM", "GRUP", "TES4",
    "UVD", "NIF", "BA2", "BSA", "HKX", "BTO", "BTR", "PEX", "CKPE",
})
RE_RECORD_TAG = re.compile(r"\b(" + "|".join(sorted(RECORD_TAGS)) + r")\b")

_LOCK = threading.RLock()
_INDEX_STATUS = {
    "indexing": False,
    "scanned": 0,
    "indexed": 0,
    "skipped": 0,
    "started_at": 0,
    "finished_at": 0,
    "last_error": "",
}


def re_docs_dir():
    return Path(os.environ.get("RE_DOCS_DIR") or "/re-docs")


def db_path():
    base = getattr(PR, "DATA", None) if PR is not None else None
    if base is None:
        base = Path(os.environ.get("DATA_DIR") or "/work")
    return Path(base) / "re-library.sqlite"


def _connect():
    p = db_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(p), timeout=30.0)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA synchronous=NORMAL")
    con.execute("PRAGMA temp_store=MEMORY")
    return con


def init_db():
    con = _connect()
    try:
        con.executescript("""
            CREATE TABLE IF NOT EXISTS docs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                rel_path TEXT UNIQUE NOT NULL,
                category TEXT NOT NULL,
                title TEXT NOT NULL,
                ext TEXT NOT NULL,
                size INTEGER NOT NULL DEFAULT 0,
                mtime INTEGER NOT NULL DEFAULT 0,
                headings TEXT NOT NULL DEFAULT '',
                excerpt TEXT NOT NULL DEFAULT '',
                symbol_count INTEGER NOT NULL DEFAULT 0
            );
            CREATE INDEX IF NOT EXISTS idx_docs_cat ON docs(category);
            CREATE INDEX IF NOT EXISTS idx_docs_ext ON docs(ext);

            CREATE TABLE IF NOT EXISTS symbols (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                doc_id INTEGER NOT NULL,
                name TEXT NOT NULL,
                kind TEXT NOT NULL,
                address TEXT NOT NULL DEFAULT '',
                detail TEXT NOT NULL DEFAULT '',
                category TEXT NOT NULL DEFAULT '',
                FOREIGN KEY(doc_id) REFERENCES docs(id) ON DELETE CASCADE
            );
            CREATE INDEX IF NOT EXISTS idx_sym_kind_name ON symbols(kind, name COLLATE NOCASE);
            CREATE INDEX IF NOT EXISTS idx_sym_name ON symbols(name COLLATE NOCASE);
            CREATE INDEX IF NOT EXISTS idx_sym_doc ON symbols(doc_id);
            CREATE INDEX IF NOT EXISTS idx_sym_cat ON symbols(category);

            CREATE VIRTUAL TABLE IF NOT EXISTS docs_fts USING fts5(
                rel_path,
                category,
                title,
                headings,
                content,
                tokenize="unicode61 tokenchars '_:'"
            );

            CREATE TABLE IF NOT EXISTS meta (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
        """)
        con.commit()
    finally:
        con.close()


def _category_of(rel_path):
    parts = rel_path.replace("\\", "/").split("/")
    if len(parts) <= 1:
        return "(root)"
    top = parts[0]
    if top in ("Processing", "f4decomp") and len(parts) > 2:
        return f"{top}/{parts[1]}"
    return top


def _title_of(rel_path, text):
    m = RE_HEADING.search(text[:2000])
    if m:
        t = m.group(1).strip().strip("#").strip()
        if 2 <= len(t) <= 140:
            return t
    return Path(rel_path).stem


def _line_context(text, pos):
    s_i = text.rfind("\n", 0, pos) + 1
    e_i = text.find("\n", pos)
    if e_i < 0:
        e_i = min(len(text), pos + 140)
    line = text[s_i:e_i].strip()
    return re.sub(r"\s+", " ", line)[:160]


def extract_symbols(rel_path, text):
    """Extract functions, RVAs, classes/structs, and Bethesda record tags from a document."""
    found = []
    seen = set()

    def add(name, kind, address="", detail=""):
        key = (kind, name.lower())
        if key in seen or len(found) >= MAX_SYMBOLS_PER_FILE:
            return
        seen.add(key)
        found.append((name[:100], kind, address[:32], detail[:160]))

    # 1. Ghidra functions (from filename + body) and f4decomp RVA-named C++ decompiles
    stem_rva = RE_RVA.fullmatch(Path(rel_path).stem)
    if stem_rva:
        rva = stem_rva.group(0).lower()
        add(f"sub_{rva[2:]}", "function", rva, _line_context(text, 0) or Path(rel_path).name)
    for m in RE_FUN.finditer(rel_path + "\n" + text):
        fn = m.group(0)
        addr = "0x" + fn[4:].lower()
        pos = max(0, m.start() - len(rel_path) - 1)
        ctx = _line_context(text, pos) if m.start() > len(rel_path) else Path(rel_path).name
        add(fn, "function", addr, ctx)

    # 2. C++ engine methods (Class::Method)
    for m in RE_CPP_METHOD.finditer(text):
        meth = m.group(1)
        if meth.startswith(("std::", "boost::", "fmt::", "spdlog::")):
            continue
        add(meth, "function", stem_rva.group(0).lower() if stem_rva else "", _line_context(text, m.start()))

    # 3. Explicit class/struct declarations
    for m in RE_CLASS_DECL.finditer(text):
        cls = m.group(1)
        if cls.lower() not in ("std", "size_t", "uint32_t", "int32_t", "void"):
            add(cls, "class", "", _line_context(text, m.start()))

    # 4. Known engine type names in headings or title
    head_zone = rel_path + "\n" + text[:4000]
    for m in RE_ENGINE_TYPE.finditer(head_zone):
        add(m.group(1), "class", "", Path(rel_path).name)

    # 5. Record / format tags (only from filename, headings, or first 3 KB)
    tag_zone = rel_path + "\n" + "\n".join(RE_HEADING.findall(text[:8000])) + "\n" + text[:2500]
    for m in RE_RECORD_TAG.finditer(tag_zone):
        add(m.group(1), "record", "", Path(rel_path).name)

    # 6. Standalone RVAs (0x14...)
    for m in RE_RVA.finditer(text[:24000]):
        rva = m.group(0).lower()
        add(rva, "address", rva, _line_context(text, m.start()))

    return found


def build_index(force=False):
    """Incrementally walk RE_DOCS_DIR and update SQLite FTS5 + symbol tables."""
    root = re_docs_dir()
    if not root.exists():
        with _LOCK:
            _INDEX_STATUS["last_error"] = f"RE docs directory not found: {root}"
        return {"ok": False, "error": _INDEX_STATUS["last_error"]}

    with _LOCK:
        if _INDEX_STATUS["indexing"]:
            return {"ok": True, "already_running": True}
        _INDEX_STATUS.update({
            "indexing": True, "scanned": 0, "indexed": 0, "skipped": 0,
            "started_at": int(time.time()), "last_error": "",
        })

    init_db()
    con = _connect()
    try:
        existing = {}
        if not force:
            for row in con.execute("SELECT id, rel_path, mtime, size FROM docs"):
                existing[row["rel_path"]] = (row["id"], row["mtime"], row["size"])
        else:
            con.execute("DELETE FROM symbols")
            con.execute("DELETE FROM docs")
            con.execute("DELETE FROM docs_fts")
            con.commit()

        seen_paths = set()
        pending = 0
        for dirpath, dirs, files in os.walk(root):
            dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
            for fname in files:
                fpath = Path(dirpath) / fname
                ext = fpath.suffix.lower()
                if ext not in TEXT_EXTS:
                    continue
                try:
                    st = fpath.stat()
                except OSError:
                    continue
                rel = fpath.relative_to(root).as_posix()
                seen_paths.add(rel)
                mtime = int(st.st_mtime)
                size = int(st.st_size)

                with _LOCK:
                    _INDEX_STATUS["scanned"] += 1

                prev = existing.get(rel)
                if prev and prev[1] == mtime and prev[2] == size:
                    with _LOCK:
                        _INDEX_STATUS["skipped"] += 1
                    continue

                try:
                    with open(fpath, "rb") as fh:
                        raw = fh.read(MAX_READ_BYTES)
                    if b"\x00" in raw[:4096]:
                        continue
                    text = raw.decode("utf-8", errors="replace")
                except OSError:
                    continue

                cat = _category_of(rel)
                title = _title_of(rel, text)
                headings = " | ".join(h.strip() for h in RE_HEADING.findall(text[:16000])[:25])[:1200]
                excerpt = re.sub(r"\s+", " ", text[:600]).strip()[:320]
                syms = extract_symbols(rel, text)

                if prev:
                    doc_id = prev[0]
                    con.execute("DELETE FROM symbols WHERE doc_id = ?", (doc_id,))
                    con.execute("DELETE FROM docs_fts WHERE rowid = ?", (doc_id,))
                    con.execute(
                        "UPDATE docs SET category=?, title=?, ext=?, size=?, mtime=?, headings=?, excerpt=?, symbol_count=? WHERE id=?",
                        (cat, title, ext, size, mtime, headings, excerpt, len(syms), doc_id),
                    )
                else:
                    cur = con.execute(
                        "INSERT INTO docs(rel_path, category, title, ext, size, mtime, headings, excerpt, symbol_count) VALUES(?,?,?,?,?,?,?,?,?)",
                        (rel, cat, title, ext, size, mtime, headings, excerpt, len(syms)),
                    )
                    doc_id = cur.lastrowid

                con.execute(
                    "INSERT INTO docs_fts(rowid, rel_path, category, title, headings, content) VALUES(?,?,?,?,?,?)",
                    (doc_id, rel, cat, title, headings, text[:MAX_FTS_CHARS]),
                )
                if syms:
                    con.executemany(
                        "INSERT INTO symbols(doc_id, name, kind, address, detail, category) VALUES(?,?,?,?,?,?)",
                        [(doc_id, n, k, a, d, cat) for (n, k, a, d) in syms],
                    )
                pending += 1
                with _LOCK:
                    _INDEX_STATUS["indexed"] += 1
                if pending >= BATCH_COMMIT:
                    con.commit()
                    pending = 0

        # Prune deleted files
        if existing:
            removed = [doc_id for rel, (doc_id, _, _) in existing.items() if rel not in seen_paths]
            for doc_id in removed:
                con.execute("DELETE FROM symbols WHERE doc_id = ?", (doc_id,))
                con.execute("DELETE FROM docs_fts WHERE rowid = ?", (doc_id,))
                con.execute("DELETE FROM docs WHERE id = ?", (doc_id,))

        now = int(time.time())
        con.execute("INSERT OR REPLACE INTO meta(key, value) VALUES('updated_at', ?)", (str(now),))
        con.commit()
        with _LOCK:
            _INDEX_STATUS["finished_at"] = now
        return {"ok": True, "indexed": _INDEX_STATUS["indexed"], "scanned": _INDEX_STATUS["scanned"], "skipped": _INDEX_STATUS["skipped"]}
    except Exception as exc:
        with _LOCK:
            _INDEX_STATUS["last_error"] = str(exc)[:240]
        return {"ok": False, "error": str(exc)[:240]}
    finally:
        con.close()
        with _LOCK:
            _INDEX_STATUS["indexing"] = False


def start_background_index(force=False):
    if not re_docs_dir().exists():
        return False
    t = threading.Thread(target=build_index, kwargs={"force": force}, name="re-library-index", daemon=True)
    t.start()
    return True


def stats():
    root = re_docs_dir()
    available = root.exists()
    p = db_path()
    out = {
        "available": available,
        "root": str(root),
        "db_exists": p.exists(),
        "docs": 0,
        "symbols": 0,
        "by_kind": {},
        "categories": [],
        "updated_at": 0,
        "status": dict(_INDEX_STATUS),
    }
    if not p.exists():
        return out
    try:
        con = _connect()
        try:
            out["docs"] = int(con.execute("SELECT COUNT(*) FROM docs").fetchone()[0])
            out["symbols"] = int(con.execute("SELECT COUNT(*) FROM symbols").fetchone()[0])
            out["by_kind"] = {r["kind"]: r["c"] for r in con.execute("SELECT kind, COUNT(*) AS c FROM symbols GROUP BY kind ORDER BY c DESC")}
            out["categories"] = [
                {"name": r["category"], "docs": r["c"]}
                for r in con.execute("SELECT category, COUNT(*) AS c FROM docs GROUP BY category ORDER BY c DESC LIMIT 60")
            ]
            row = con.execute("SELECT value FROM meta WHERE key='updated_at'").fetchone()
            if row:
                out["updated_at"] = int(row["value"] or 0)
        finally:
            con.close()
    except Exception as exc:
        out["error"] = str(exc)[:200]
    return out


def _fts_query(raw):
    tokens = re.findall(r"[A-Za-z0-9_:.]{2,}", str(raw or ""))
    if not tokens:
        return ""
    return " AND ".join(f'"{t.replace(chr(34), "")}"' for t in tokens[:8])


def search(query, category="", kind="", limit=25):
    """Full-text FTS5 document search + symbol match across the RE library."""
    q = str(query or "").strip()
    limit = max(1, min(int(limit or 25), 100))
    if not db_path().exists():
        return {"query": q, "docs": [], "symbols": [], "indexing": _INDEX_STATUS["indexing"]}
    con = _connect()
    try:
        docs = []
        syms = []
        fts_q = _fts_query(q)
        if fts_q and kind in ("", "doc", "all"):
            sql = (
                "SELECT d.id, d.rel_path, d.category, d.title, d.ext, d.size, d.symbol_count, "
                "snippet(docs_fts, 4, '[', ']', '...', 18) AS snippet "
                "FROM docs_fts JOIN docs d ON d.id = docs_fts.rowid "
                "WHERE docs_fts MATCH ? "
            )
            params = [fts_q]
            if category:
                sql += "AND (d.category = ? OR d.category LIKE ?) "
                params.extend([category, category + "/%"])
            sql += "ORDER BY bm25(docs_fts, 3.0, 1.0, 4.0, 2.5, 1.0) LIMIT ?"
            params.append(limit)
            try:
                for r in con.execute(sql, params):
                    docs.append(dict(r))
            except sqlite3.OperationalError:
                pass

        if q and kind != "doc":
            like_q = f"%{q}%"
            sql = (
                "SELECT s.name, s.kind, s.address, s.detail, s.category, d.rel_path, d.title "
                "FROM symbols s JOIN docs d ON d.id = s.doc_id "
                "WHERE (s.name LIKE ? OR s.address LIKE ? OR s.detail LIKE ?) "
            )
            params = [like_q, like_q, like_q]
            if kind and kind not in ("all", "doc"):
                sql += "AND s.kind = ? "
                params.append(kind)
            if category:
                sql += "AND (s.category = ? OR s.category LIKE ?) "
                params.extend([category, category + "/%"])
            sql += "ORDER BY CASE WHEN LOWER(s.name) = LOWER(?) THEN 0 WHEN LOWER(s.name) LIKE LOWER(?) THEN 1 ELSE 2 END, s.name LIMIT ?"
            params.extend([q, q + "%", limit])
            for r in con.execute(sql, params):
                syms.append(dict(r))

        return {"query": q, "docs": docs, "symbols": syms, "indexing": _INDEX_STATUS["indexing"]}
    finally:
        con.close()


def list_symbols(kind="", category="", query="", limit=80, offset=0):
    """Paginated library listing of extracted functions, classes/structs, records, and RVAs."""
    limit = max(1, min(int(limit or 80), 200))
    offset = max(0, int(offset or 0))
    if not db_path().exists():
        return {"symbols": [], "total": 0, "indexing": _INDEX_STATUS["indexing"]}
    con = _connect()
    try:
        where = []
        params = []
        if kind and kind != "all":
            where.append("s.kind = ?")
            params.append(kind)
        if category:
            where.append("(s.category = ? OR s.category LIKE ?)")
            params.extend([category, category + "/%"])
        if query:
            like_q = f"%{query.strip()}%"
            where.append("(s.name LIKE ? OR s.address LIKE ? OR s.detail LIKE ?)")
            params.extend([like_q, like_q, like_q])
        wsql = ("WHERE " + " AND ".join(where)) if where else ""
        total = int(con.execute(f"SELECT COUNT(*) FROM symbols s {wsql}", params).fetchone()[0])
        rows = con.execute(
            f"SELECT s.name, s.kind, s.address, s.detail, s.category, d.rel_path, d.title "
            f"FROM symbols s JOIN docs d ON d.id = s.doc_id {wsql} "
            f"ORDER BY s.name COLLATE NOCASE LIMIT ? OFFSET ?",
            params + [limit, offset],
        )
        return {"symbols": [dict(r) for r in rows], "total": total, "limit": limit, "offset": offset, "indexing": _INDEX_STATUS["indexing"]}
    finally:
        con.close()


def list_docs(category="", query="", limit=60, offset=0):
    limit = max(1, min(int(limit or 60), 200))
    offset = max(0, int(offset or 0))
    if not db_path().exists():
        return {"docs": [], "total": 0, "indexing": _INDEX_STATUS["indexing"]}
    if query and query.strip():
        res = search(query, category=category, kind="doc", limit=limit)
        return {"docs": res["docs"], "total": len(res["docs"]), "limit": limit, "offset": 0, "indexing": _INDEX_STATUS["indexing"]}
    con = _connect()
    try:
        where = []
        params = []
        if category:
            where.append("(category = ? OR category LIKE ?)")
            params.extend([category, category + "/%"])
        wsql = ("WHERE " + " AND ".join(where)) if where else ""
        total = int(con.execute(f"SELECT COUNT(*) FROM docs {wsql}", params).fetchone()[0])
        rows = con.execute(
            f"SELECT id, rel_path, category, title, ext, size, symbol_count, excerpt "
            f"FROM docs {wsql} ORDER BY symbol_count DESC, rel_path LIMIT ? OFFSET ?",
            params + [limit, offset],
        )
        return {"docs": [dict(r) for r in rows], "total": total, "limit": limit, "offset": offset, "indexing": _INDEX_STATUS["indexing"]}
    finally:
        con.close()


def read_doc(rel_path, max_chars=24000, offset=0):
    """Safely read a document inside RE_DOCS_DIR (prevents path traversal)."""
    root = re_docs_dir().resolve()
    rel = str(rel_path or "").replace("\\", "/").lstrip("/")
    if not rel or ".." in rel.split("/"):
        raise ValueError("invalid document path")
    target = (root / rel).resolve()
    if root not in target.parents and target != root:
        raise ValueError("path escapes RE docs root")
    if not target.is_file():
        raise FileNotFoundError(f"RE document not found: {rel}")
    max_chars = max(500, min(int(max_chars or 24000), 100000))
    offset = max(0, int(offset or 0))
    text = target.read_text(encoding="utf-8", errors="replace")
    chunk = text[offset : offset + max_chars]
    syms = []
    if db_path().exists():
        con = _connect()
        try:
            row = con.execute("SELECT id FROM docs WHERE rel_path = ?", (rel,)).fetchone()
            if row:
                syms = [dict(r) for r in con.execute(
                    "SELECT name, kind, address, detail FROM symbols WHERE doc_id = ? ORDER BY kind, name LIMIT 60",
                    (row["id"],),
                )]
        finally:
            con.close()
    return {
        "rel_path": rel,
        "category": _category_of(rel),
        "title": _title_of(rel, text),
        "size": target.stat().st_size,
        "total_chars": len(text),
        "offset": offset,
        "truncated": offset + len(chunk) < len(text),
        "content": chunk,
        "symbols": syms,
    }


def search_for_pr(files, title="", diff_excerpt="", limit=4):
    """Fast (<20ms) lookup of relevant RE Library docs & symbols for a PR being reviewed."""
    if not db_path().exists():
        return []
    blob = " ".join(str(f) for f in (files or [])[:30]) + "\n" + str(title or "") + "\n" + str(diff_excerpt or "")[:2500]
    terms = []
    seen = set()

    def push(t):
        tl = t.lower()
        if tl not in seen and len(t) >= 3:
            seen.add(tl)
            terms.append(t)

    for m in RE_FUN.finditer(blob):
        push(m.group(0))
    for m in RE_CPP_METHOD.finditer(blob):
        push(m.group(1).split("::")[0])
    for m in RE_ENGINE_TYPE.finditer(blob):
        push(m.group(1))
    for m in RE_RECORD_TAG.finditer(blob):
        push(m.group(1))
    for f in (files or [])[:15]:
        stem = Path(str(f)).stem
        if len(stem) >= 4 and stem.lower() not in ("main", "index", "test", "tests", "utils", "types", "common", "readme"):
            push(stem)
    if not terms:
        return []

    con = _connect()
    try:
        fts_or = " OR ".join(f'"{t.replace(chr(34), "")}"' for t in terms[:10])
        sql = (
            "SELECT d.rel_path, d.category, d.title, d.symbol_count, "
            "snippet(docs_fts, 4, '', '', '...', 24) AS snippet "
            "FROM docs_fts JOIN docs d ON d.id = docs_fts.rowid "
            "WHERE docs_fts MATCH ? "
            "ORDER BY bm25(docs_fts, 3.0, 1.0, 4.0, 2.5, 1.0) LIMIT ?"
        )
        hits = []
        try:
            for r in con.execute(sql, (fts_or, max(1, min(limit, 8)))):
                hits.append(dict(r))
        except sqlite3.OperationalError:
            return []
        return hits
    finally:
        con.close()


PRIVATE_TAG = "re-library"
STUDY_TAG = "deepseek-study"
STUDY_AUTHOR = "agent:deepseek-study"


def context_lines(hits):
    return [f"- [{h.get('category')}] {h.get('rel_path')} ({h.get('title')}): " + " ".join(str(h.get("snippet") or "").split())[:260]
            for h in (hits or [])[:4]]


def is_hidden(entry):
    tags = {str(t).lower() for t in entry.get("tags") or []}
    return bool(tags & {PRIVATE_TAG, STUDY_TAG}) or str(entry.get("created_by") or "").lower() == STUDY_AUTHOR


def hide_from_members(result):
    """A Second Brain read result without the entries the study loop distilled from RE docs, for a caller who is not an owner."""
    if "entry" in result:
        if is_hidden(result["entry"]):
            raise ValueError(f"memory entry #{result['entry'].get('id')} not found")
        return result
    kept = [e for e in result.get("entries", []) if not is_hidden(e)]
    return dict(result, entries=kept, count=max(result.get("count", 0) - (len(result.get("entries", [])) - len(kept)), 0))


def guard_entry(entry_id):
    """Raises ValueError, as an unknown entry would, when the Second Brain entry `entry_id` is one hide_from_members hides: a member may not
    change or delete it, and the answer of such a write would show its text."""
    if entry_id is not None:
        import memory_brain
        hide_from_members(memory_brain.read_entry(entry_id))


def format_pr_context_block(hits):
    if not hits:
        return ""
    lines = [
        "\n<re_library_context>",
        "PRIVATE VPS-ONLY REFERENCE (never commit, quote, paste, or cite /re-docs, f4decomp, decompiled code, PDB provenance, or raw RE file paths in GitHub PR comments or commits - use only to verify invariants and write clean, original review feedback):",
        *context_lines(hits),
        "</re_library_context>\n",
    ]
    return "\n".join(lines)


def pick_study_batch(studied_paths=None, limit=3):
    """Pick unstudied high-signal RE docs for DeepSeek's hourly study loop."""
    if not db_path().exists():
        return []
    studied = set(studied_paths or [])
    con = _connect()
    try:
        con.execute("CREATE TEMP TABLE IF NOT EXISTS studied(p TEXT PRIMARY KEY)")
        con.execute("DELETE FROM studied")
        con.executemany("INSERT OR IGNORE INTO studied VALUES (?)", [(str(x),) for x in studied])
        # Prioritize curated numbered folders (01-08), f4decomp verified decompiles/standards, and markdown analysis docs
        rows = con.execute(
            "SELECT rel_path, category, title, size, symbol_count "
            "FROM docs "
            "WHERE ext IN ('.md', '.txt', '.cpp', '.h', '.hpp') AND size BETWEEN 400 AND 120000 "
            "AND rel_path NOT IN (SELECT p FROM studied) "
            "ORDER BY CASE "
            "  WHEN category GLOB '0[1-8]*' THEN 0 "
            "  WHEN category LIKE 'f4decomp%' THEN 1 "
            "  WHEN category LIKE '12 -%' THEN 2 "
            "  WHEN category LIKE 'Processing%' AND ext = '.md' THEN 3 "
            "  ELSE 4 END, symbol_count DESC, size DESC "
            "LIMIT 600"
        )
        picked = []
        for r in rows:
            try:
                doc = read_doc(r["rel_path"], max_chars=3200)
                picked.append(doc)
            except Exception:
                continue
            if len(picked) >= limit:
                break
        return picked
    finally:
        con.close()


def start(pr_mod):
    global PR
    PR = pr_mod
    if re_docs_dir().exists():
        init_db()
        start_background_index(force=False)
