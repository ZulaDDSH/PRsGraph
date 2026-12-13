"""The local model's memory of each repository, built with an embeddings model on the local model PC (see local_model.py for the link).

- update(): a searchable index of the repository's code, built from the review's checkout, only for files whose content changed since last time.
- related_code(): the chunks of code elsewhere in the repository that look most like what a pull request adds, as a prompt section.
- earlier_findings(): what earlier reviews found in the files this pull request touches, and how that ended, as a prompt section.

Everything is optional: with the local model off or unreachable the review runs as before. pr_review sets PR to itself when it is loaded.
"""
import array
import collections
import gzip
import hashlib
import heapq
import json
import math
import operator
import os
import re
import shutil
import threading
import time
import zlib

import diffplan
import local_model
import zen

PR = None


class EmbeddingsUnavailable(RuntimeError):
    pass
DIM = 256
CHUNK_LINES = 60
OVERLAP = 10
MAX_CHUNKS_PER_FILE = 200
MAX_FILES = 8000
MAX_FILE_BYTES = 150_000
MAX_CHUNK_CHARS = 3000
BATCH = 64
MIN_SCORE = 0.5
LEXICAL = "keyword-hash"
LEXICAL_MIN_SCORE = 0.28
EXTENSIONS = {".cs", ".py", ".gd", ".gdshader", ".cpp", ".cc", ".c", ".h", ".hpp", ".inl", ".rs", ".ts", ".js", ".md"}
SKIP_DIRS = {".git", "node_modules", "bin", "obj", "build", "dist", ".godot", "third_party", "thirdparty", "vendor", "library", ".venv"}


def zen_embeds():
    return bool(zen.api_key() and zen.embed_model() and time.time() >= zen.EMBED_DOWN["until"])


def embed_model():
    if zen_embeds():
        return zen.embed_model()
    if not local_model.endpoint()[0]:
        return LEXICAL
    return os.environ.get("LOCAL_EMBED_MODEL", "nomic-embed-text").strip() or "nomic-embed-text"


STOP = frozenset("the and for not with this that from self return true false none null int str var let const void new end else elif def class func if in is of to or as by it".split())


def words(text):
    """The lower-case words of source text: each identifier whole and split at underscores and capitals (`LoadSaveFile` also gives load, save, file)."""
    out = []
    for ident in re.findall(r"[A-Za-z_][A-Za-z0-9_]{2,}", text):
        low = ident.lower()
        out.append(low)
        parts = [p.lower() for p in re.findall(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|[0-9]+", ident) if len(p) > 2]
        if len(parts) > 1:
            out += parts
    return [w for w in out if w not in STOP]


def keyword_vector(text):
    """A DIM-long word-count vector (feature hashing, log-scaled counts): texts that share identifiers point the same way. Runs here, costs nothing."""
    counts = collections.Counter(words(text))
    vec = [0.0] * DIM
    for word, n in counts.items():
        h = zlib.crc32(word.encode("utf-8"))
        vec[h % DIM] += (1 if (h >> 16) & 1 else -1) * (1 + math.log(n))
    return vec


def embed(texts, kind):
    """One normalised DIM-long vector per text (nomic-embed-text vectors keep their meaning when cut to the first 256 numbers)."""
    out = []
    if embed_model() == LEXICAL:
        for t in texts:
            v = keyword_vector(t[:MAX_CHUNK_CHARS])
            norm = math.sqrt(sum(x * x for x in v)) or 1.0
            out.append(array.array("f", (x / norm for x in v)))
        return out
    for i in range(0, len(texts), BATCH):
        batch = [f"{kind}: {t[:MAX_CHUNK_CHARS]}" for t in texts[i:i + BATCH]]
        rows = zen.embed(batch, timeout=120) if (zen.api_key() and zen.embed_model()) else None
        if rows is None:
            try:
                rows = local_model.call("/embeddings", {"model": embed_model(), "input": batch}, timeout=120)["data"]
            except RuntimeError as exc:
                if "endpoint is not set" in str(exc):
                    raise EmbeddingsUnavailable(str(exc)) from None
                raise
        for v in ordered_vectors(rows, len(batch)):
            norm = math.sqrt(sum(x * x for x in v)) or 1.0
            out.append(array.array("f", (x / norm for x in v)))
    return out


def ordered_vectors(rows, count):
    """The first DIM numbers of each vector of one embeddings answer, in request order. An answer that does not hold exactly one vector per input
    (a missing or repeated index, an extra row), a vector shorter than DIM or a value that is not a finite number raises ValueError, so a
    malformed answer is never paired with chunks or saved."""
    if not isinstance(rows, list) or len(rows) != count or not all(isinstance(r, dict) for r in rows):
        raise ValueError(f"the embeddings answer does not hold {count} vectors")
    if not all(isinstance(r.get("index"), int) and not isinstance(r["index"], bool) for r in rows):
        raise ValueError("the embeddings answer has a missing or invalid index")
    by_index = {r["index"]: r.get("embedding") for r in rows}
    if len(by_index) != count or set(by_index) != set(range(count)):
        raise ValueError("the embeddings answer repeats or skips an index")
    out = []
    for n in range(count):
        v = by_index[n]
        if not isinstance(v, list) or len(v) < DIM or not all(isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x) for x in v[:DIM]):
            raise ValueError(f"vector {n} of the embeddings answer is shorter than {DIM} or not numeric")
        out.append(v[:DIM])
    return out


def folder(repo):
    return PR.repos.folder(PR.DATA / "brain", repo)


def current_gen(root):
    """The name of the generation the index points at (a folder holding all three files), or None."""
    try:
        gen = json.loads((root / "current.json").read_text(encoding="utf-8")).get("gen")
    except (OSError, ValueError, AttributeError):
        return None
    return gen if isinstance(gen, str) and re.fullmatch(r"gen-[0-9a-f]+", gen) else None


_LOADED = {}


def load(repo):
    """(file hashes, chunks, vectors) of the saved index, empty when there is none or it was built with another embeddings model. The three files
    are read from one generation, so a reader never pairs vectors with chunks of another build. Callers must not change what it returns."""
    base = folder(repo)
    gen = current_gen(base)
    hit = _LOADED.get(str(base))
    if gen and hit and hit[:2] == (gen, embed_model()):
        return hit[2]
    root = base / gen if gen else base
    try:
        meta = json.loads((root / "files.json").read_text(encoding="utf-8"))
        if meta.get("model") != embed_model() or meta.get("dim") != DIM:
            return {}, [], []
        with gzip.open(root / "chunks.jsonl.gz", "rt", encoding="utf-8") as fh:
            chunks = [json.loads(line) for line in fh if line.strip()]
        raw = array.array("f")
        raw.frombytes((root / "vectors.bin").read_bytes())
        if len(raw) != len(chunks) * DIM:
            return {}, [], []
        out = meta["files"], chunks, [raw[i * DIM:(i + 1) * DIM] for i in range(len(chunks))]
        if gen:
            _LOADED[str(base)] = (gen, embed_model(), out)
        return out
    except (OSError, ValueError, KeyError):
        return {}, [], []


def save(repo, files, chunks, vectors):
    root = folder(repo)
    root.mkdir(parents=True, exist_ok=True)
    flat = array.array("f")
    for v in vectors:
        flat.extend(v)
    parts = {"vectors.bin": flat.tobytes(), "chunks.jsonl.gz": gzip.compress("".join(json.dumps(c) + "\n" for c in chunks).encode("utf-8"), compresslevel=1),
             "files.json": json.dumps({"model": embed_model(), "dim": DIM, "files": files, "at": time.time()}).encode("utf-8")}
    gen = f"gen-{time.time_ns():x}"
    (root / gen).mkdir()
    for name, data in parts.items():
        (root / gen / name).write_bytes(data)
    previous = current_gen(root)
    tmp = root / "current.tmp"
    tmp.write_text(json.dumps({"gen": gen}), encoding="utf-8")
    os.replace(tmp, root / "current.json")
    _LOADED[str(root)] = (gen, embed_model(), (files, chunks, vectors))
    for old in root.iterdir():
        if old.is_dir() and old.name.startswith("gen-") and old.name not in (gen, previous):
            shutil.rmtree(old, ignore_errors=True)
        elif old.name in parts:
            old.unlink(missing_ok=True)


def chunk(path, text):
    """Windows of CHUNK_LINES lines that share OVERLAP lines with the next, each starting with the file's path."""
    lines = text.splitlines()
    out, step = [], CHUNK_LINES - OVERLAP
    for start in range(0, max(len(lines), 1), step):
        part = lines[start:start + CHUNK_LINES]
        body = "\n".join(part)
        if len(re.sub(r"\s", "", body)) >= 80:
            out.append({"p": path, "s": start + 1, "e": start + len(part), "t": f"{path}\n{body}"[:MAX_CHUNK_CHARS]})
        if start + CHUNK_LINES >= len(lines) or len(out) >= MAX_CHUNKS_PER_FILE:
            break
    return out


def source_files(root, skipped=None):
    """(path, content) of the code files to index. `skipped` (a dict) counts the eligible files left out: "too_big" (over MAX_FILE_BYTES) and
    "file_limit" (past the first MAX_FILES)."""
    skipped = {} if skipped is None else skipped
    count = 0
    for base, dirs, names in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d.lower() not in SKIP_DIRS)
        for name in sorted(names):
            path = os.path.join(base, name)
            if os.path.splitext(name)[1].lower() not in EXTENSIONS or os.path.islink(path):
                continue
            if count >= MAX_FILES:
                skipped["file_limit"] = skipped.get("file_limit", 0) + 1
                continue
            try:
                with open(path, "rb") as fh:
                    data = fh.read(MAX_FILE_BYTES + 1)
            except OSError:
                continue
            if len(data) > MAX_FILE_BYTES:
                skipped["too_big"] = skipped.get("too_big", 0) + 1
                continue
            if b"\0" in data:
                continue
            count += 1
            yield os.path.relpath(path, root).replace(os.sep, "/"), data


def skipped_text(skipped):
    names = {"too_big": f"files over {MAX_FILE_BYTES // 1000} KB", "file_limit": f"files past the {MAX_FILES:,} file limit", "cut": "files cut short"}
    return ", ".join(f"{n} {names[k]}" for k, n in skipped.items() if n and k in names)


_LOCKS = {}
_LOCKS_GUARD = threading.Lock()


def locked(repo):
    """The repository's index lock. Reentrant: a review holds it from its update until its search is done, so another review's update cannot
    replace the index with another branch's between the two."""
    with _LOCKS_GUARD:
        return _LOCKS.setdefault(repo, threading.RLock())


REINDEX_COOLDOWN = 1800  # seconds before re-embedding a repo's shared index across concurrent PR branches


def fresh_enough(repo, max_age=REINDEX_COOLDOWN):
    """True when `repo` already has a saved code index updated within `max_age` seconds."""
    if max_age <= 0:
        return False
    base = folder(repo)
    try:
        age = time.time() - (base / "current.json").stat().st_mtime
    except OSError:
        return False
    if age > max_age:
        return False
    files, chunks, _ = load(repo)
    return bool(files and chunks)


def update(repo, root, budget=150):
    """One update per repository at a time: reviews run side by side (REVIEW_WORKERS), and two updates of one index would overwrite each other's files."""
    with locked(repo):
        return _update(repo, root, budget)


def _update(repo, root, budget=150):
    """Bring the saved index up to date with the files under `root`; stops embedding after `budget` seconds and keeps what it finished, so a
    big first build completes over several reviews. {"files", "chunks", "pending", "skipped" (what the limits left out, see source_files, plus "cut":
    files cut at the chunk limits), "complete" (nothing pending or skipped)}."""
    started = time.time()
    files, chunks, vectors = load(repo)
    before = (len(files), len(chunks))
    seen, texts, skipped = {}, {}, {}
    for path, data in source_files(root, skipped):
        seen[path] = hashlib.sha1(data).hexdigest()[:16]
        if files.get(path) != seen[path]:
            texts[path] = data.decode("utf-8", "replace")
    stale = set(texts)
    keep = [i for i, c in enumerate(chunks) if c["p"] in seen and c["p"] not in stale]
    chunks, vectors = [chunks[i] for i in keep], [vectors[i] for i in keep]
    files = {p: h for p, h in files.items() if p in seen and p not in stale}
    todo = sorted(stale)
    done, i = 0, 0
    while i < len(todo) and time.time() - started < budget:
        group, group_chunks = [], []
        while i < len(todo) and len(group_chunks) < BATCH * 2:
            path = todo[i]
            i += 1
            group.append(path)
            group_chunks += chunk(path, texts[path])
        vecs = embed([c["t"] for c in group_chunks], "search_document") if group_chunks else []
        chunks += group_chunks
        vectors += vecs
        for path in group:
            files[path] = seen[path]
        done += len(group)
    if todo or (len(files), len(chunks)) != before:
        save(repo, files, chunks, vectors)
    per = collections.Counter(c["p"] for c in chunks)
    cut = {p for p, n in per.items() if n >= MAX_CHUNKS_PER_FILE} | {c["p"] for c in chunks if len(c["t"]) >= MAX_CHUNK_CHARS}
    skipped = {k: n for k, n in dict(skipped, cut=len(cut)).items() if n}
    return {"files": len(files), "chunks": len(chunks), "pending": len(todo) - done, "skipped": skipped, "complete": len(todo) == done and not skipped}


def diff_files(diff):
    """[(path, text the pull request adds)] largest first, and the set of every path the diff touches."""
    queries, touched = [], set()
    for block in re.split(r"(?m)^diff --git ", diff or "")[1:]:
        head = re.match(r"a/(\S+) b/(\S+)", block)
        if head:
            touched.update(head.groups())
        new = re.search(r"^\+\+\+ b/(.+)$", block.split("\n@@ ")[0], re.M)
        added = "\n".join(line for marker, line in diffplan.changed_lines(block) if marker == "+")
        if new and len(added.strip()) >= 40:
            queries.append((new.group(1), added))
    queries.sort(key=lambda q: -len(q[1]))
    return queries, touched


def related_code(repo, diff, per_file=3, max_chars=12000, max_queries=20, fresh=True):
    """The <related_code> prompt section, or "" when there is no index or nothing in it looks related. `fresh` False says the index was not
    updated from this pull request's checkout, so it may hold another branch's code."""
    files, chunks, vectors = load(repo)
    queries, touched = diff_files(diff)
    if not chunks or not queries:
        return ""
    queries = queries[:max_queries]
    qvecs = embed([f"{p}\n{a[:1500]}" for p, a in queries], "search_query")
    best, floor = {}, LEXICAL_MIN_SCORE if embed_model() == LEXICAL else MIN_SCORE
    for qv in qvecs:
        scored = ((sum(map(operator.mul, qv, v)), i) for i, v in enumerate(vectors) if chunks[i]["p"] not in touched)
        for score, i in heapq.nlargest(per_file, scored):
            if score >= floor and score > best.get(i, 0):
                best[i] = score
    lines, used = [], 0
    for i, score in sorted(best.items(), key=lambda kv: -kv[1]):
        c = chunks[i]
        text = c["t"].split("\n", 1)[-1]
        if used + len(text) > max_chars:
            break
        used += len(text)
        lines.append(f"--- {c['p']}:{c['s']}-{c['e']} (similarity {score:.2f})\n{text}")
    if not lines:
        return ""
    return ("<related_code>\nCode elsewhere in the repository that looks related to this change, found by a local search index of the repository. "
            "It may be from an older commit and it is not part of the change.\n"
            + ("There was no checkout of this pull request, so the index is as another review last built it and may hold code from a different branch.\n" if not fresh else "")
            + "\n".join(lines) + "\n</related_code>\n")


def earlier_findings(repo, files, number, limit=14):
    """The <earlier_findings> prompt section: what earlier reviews of other pull requests found in these files and where each stood."""
    rows = []
    for path in PR.repos.folder(PR.DATA / "findings", repo).glob("*.json"):
        match = re.match(r"(\d+)-", path.name)
        data = PR.read_json(path)
        if not match or int(match.group(1)) == number or not isinstance(data, dict):
            continue
        for f in data.get("findings") or []:
            if f.get("path") in files and f.get("status") != "held":
                rows.append((int(match.group(1)), f))
    rows.sort(key=lambda r: -r[0])
    seen, lines = set(), []
    for n, f in rows:
        key = (f.get("path"), f.get("title"))
        if key in seen:
            continue
        seen.add(key)
        lines.append(f"- #{n} {f.get('path')}:{f.get('line') or '?'} [{f.get('severity')}] {str(f.get('title'))[:140]} ({f.get('status')})")
        if len(lines) >= limit:
            break
    if not lines:
        return ""
    return ("<earlier_findings>\nWhat earlier reviews found in these files (status as of the last review of that pull request). Use it to spot repeats, "
            "not as proof.\n" + "\n".join(lines) + "\n</earlier_findings>\n")
