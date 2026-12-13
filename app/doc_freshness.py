"""Docs Vault freshness and stale spec detector (Feature #6, stdlib-only).

Extracts repository file path references from markdown documents and compares
them against known files from saved CodeGraphs plus recently touched PR files.
"""
import re

MAX_REFS = 80

# Recognized source/config/script file extensions (excludes images, docs, archives, TLDs).
CODE_EXTENSIONS = frozenset({
    "py", "pyi", "cs", "csproj", "sln", "props", "targets",
    "cpp", "cc", "cxx", "c", "h", "hpp", "hh", "hxx", "inl",
    "rs", "go", "java", "kt", "kts", "swift", "m", "mm",
    "js", "mjs", "cjs", "jsx", "ts", "tsx", "mts", "cts",
    "vue", "svelte", "html", "htm", "css", "scss", "sass", "less",
    "json", "yaml", "yml", "toml", "xml", "sql",
    "sh", "bash", "zsh", "ps1", "psm1", "bat", "cmd",
    "rb", "php", "lua", "gd", "gdshader", "glsl", "hlsl", "wgsl",
    "vert", "frag", "comp", "proto", "graphql", "gql",
    "cmake", "mk", "tf", "hcl", "zig", "nim", "r", "dart",
    "scala", "groovy", "ex", "exs", "erl", "clj", "hs", "ml",
    "fs", "fsx", "v", "sv", "asm", "s", "cfg", "ini", "conf",
    "properties", "gradle", "bzl",
})

_URL_RE = re.compile(r"(?:https?|ftp|file|mailto)://[^\s<>)\"']+|mailto:[^\s<>)\"']+", re.IGNORECASE)
_MD_IMG_RE = re.compile(r"!\[[^\]]*\]\([^)]+\)")
_LINE_SUFFIX_RE = re.compile(r"(?:#L\d+(?:-L?\d+)?|:\d+(?:-\d+)?(?::\d+)?)$")

# Matches either a path with directory separators (e.g. src/Foo/Bar.cs, app\pr_review.py)
# or a standalone code filename (e.g. PlayHost.cs, pr_review.py).
_PATH_TOKEN_RE = re.compile(
    r"(?<![A-Za-z0-9_@:/\\.-])"
    r"((?:\.{0,2}[/\\])?(?:[A-Za-z0-9_.-]+[/\\])*[A-Za-z_][A-Za-z0-9_.-]*\.([A-Za-z0-9]{1,10}))"
    r"(?:#L\d+(?:-L?\d+)?|:\d+(?:-\d+)?(?::\d+)?)?"
    r"(?![A-Za-z0-9_/-])"
)


def _norm_path(raw):
    """Normalize a repository path to forward-slash POSIX form without leading ./ or /."""
    p = str(raw or "").strip().strip("`'\"()[]<>,;")
    p = _LINE_SUFFIX_RE.sub("", p)
    p = p.replace("\\", "/")
    while p.startswith("./"):
        p = p[2:]
    p = p.lstrip("/")
    # Collapse duplicate slashes
    while "//" in p:
        p = p.replace("//", "/")
    return p


def extract_code_refs(markdown_text):
    """Extract deduplicated candidate repository file paths from markdown text (max 80)."""
    if not markdown_text or not isinstance(markdown_text, str):
        return []
    cleaned = _MD_IMG_RE.sub(" ", markdown_text)
    cleaned = _URL_RE.sub(" ", cleaned)

    refs = []
    seen = set()
    for match in _PATH_TOKEN_RE.finditer(cleaned):
        raw_path, ext = match.group(1), match.group(2).lower()
        if ext not in CODE_EXTENSIONS:
            continue
        norm = _norm_path(raw_path)
        if not norm or norm.startswith(".."):
            continue
        # Reject tokens that look like bare version numbers (e.g., 1.2.py) or hidden dots only
        base = norm.rsplit("/", 1)[-1]
        stem = base.rsplit(".", 1)[0]
        if not stem or not any(ch.isalpha() for ch in stem):
            continue
        if norm not in seen:
            seen.add(norm)
            refs.append(norm)
            if len(refs) >= MAX_REFS:
                break
    return refs


def _build_known_index(known_files):
    """Build exact-path and basename lookup indices from known CodeGraph file paths."""
    exact = set()
    by_base = {}
    for raw in (known_files or ()):
        norm = _norm_path(raw)
        if not norm:
            continue
        exact.add(norm)
        base = norm.rsplit("/", 1)[-1]
        by_base.setdefault(base, []).append(norm)
    return exact, by_base


def _normalize_recent_prs(recent_pr_files):
    """Normalize recent_pr_files dict into {norm_path: [pr_label, ...]}."""
    out = {}
    if not isinstance(recent_pr_files, dict):
        return out
    for raw_path, labels in recent_pr_files.items():
        norm = _norm_path(raw_path)
        if not norm:
            continue
        if isinstance(labels, str):
            lbls = [labels] if labels else []
        elif isinstance(labels, (list, tuple, set)):
            lbls = [str(x) for x in labels if x]
        else:
            lbls = []
        if lbls:
            existing = out.setdefault(norm, [])
            for lbl in lbls:
                if lbl not in existing:
                    existing.append(lbl)
    return out


def _pr_labels_for_paths(resolved_paths, ref, recent_map):
    """Find any PR labels touching the resolved paths or the raw ref."""
    labels = []
    if not recent_map:
        return labels
    candidates = list(resolved_paths)
    if ref not in candidates:
        candidates.append(ref)
    for cand in candidates:
        direct = recent_map.get(cand)
        if direct:
            for lbl in direct:
                if lbl not in labels:
                    labels.append(lbl)
        elif "/" in cand:
            suffix = "/" + cand
            for rpath, rlbls in recent_map.items():
                if rpath.endswith(suffix):
                    for lbl in rlbls:
                        if lbl not in labels:
                            labels.append(lbl)
    return labels


def check_doc_freshness(doc_id, filename, text, known_files, recent_pr_files=None):
    """Classify a single markdown doc as fresh, drifted, stale, or untracked.

    Args:
        doc_id: Unique document identifier.
        filename: Document filename.
        text: Markdown content of the document.
        known_files: Set/iterable of file paths from saved CodeGraphs.
        recent_pr_files: Optional dict {file_path: [pr_label, ...]} from open/recent PRs.

    Returns:
        dict with keys: doc_id, filename, status, refs_found, missing_refs,
        drifted_refs, touched_by_prs.
    """
    refs = extract_code_refs(text)
    known_exact, by_base = _build_known_index(known_files)
    recent_map = _normalize_recent_prs(recent_pr_files)

    result = {
        "doc_id": str(doc_id or ""),
        "filename": str(filename or ""),
        "status": "untracked",
        "refs_found": refs,
        "missing_refs": [],
        "drifted_refs": [],
        "touched_by_prs": [],
    }

    if not refs or not known_exact:
        return result

    missing_refs = []
    drifted_refs = []
    touched_by_prs = []
    matched_any = False

    for ref in refs:
        is_explicit = "/" in ref
        resolved = []
        if ref in known_exact:
            resolved = [ref]
        elif is_explicit:
            suffix = "/" + ref
            resolved = [k for k in known_exact if k.endswith(suffix)]
        else:
            matches = by_base.get(ref, [])
            if len(matches) == 1:
                resolved = [matches[0]]
            elif len(matches) > 1:
                resolved = list(matches)

        if not resolved:
            if is_explicit:
                missing_refs.append(ref)
            continue

        matched_any = True
        pr_labels = _pr_labels_for_paths(resolved, ref, recent_map)
        if pr_labels:
            drifted_refs.append(ref)
            for lbl in pr_labels:
                if lbl not in touched_by_prs:
                    touched_by_prs.append(lbl)

    if missing_refs:
        status = "stale"
    elif drifted_refs:
        status = "drifted"
    elif matched_any:
        status = "fresh"
    else:
        status = "untracked"

    result["status"] = status
    result["missing_refs"] = missing_refs
    result["drifted_refs"] = drifted_refs
    result["touched_by_prs"] = touched_by_prs
    return result


def scan_all_docs(docs_with_text, known_files, recent_pr_files=None):
    """Scan a collection of docs and return per-doc results plus status summary."""
    known_exact, _ = _build_known_index(known_files)
    recent_map = _normalize_recent_prs(recent_pr_files)
    docs_out = {}
    summary = {"fresh": 0, "drifted": 0, "stale": 0, "untracked": 0}

    for idx, doc in enumerate(docs_with_text or ()):
        if not isinstance(doc, dict):
            continue
        doc_id = str(doc.get("doc_id") or doc.get("id") or f"doc-{idx}")
        filename = str(doc.get("filename") or doc.get("name") or "")
        text = doc.get("text") or ""
        info = check_doc_freshness(doc_id, filename, text, known_exact, recent_map)
        docs_out[doc_id] = info
        status = info["status"]
        if status in summary:
            summary[status] += 1

    return {"docs": docs_out, "summary": summary}
