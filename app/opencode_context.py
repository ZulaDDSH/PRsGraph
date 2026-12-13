"""Deterministic context pre-packing and false-positive gating for OpenCode reviewers.

OpenCode models (e.g. DeepSeek) often run diff-only for speed or fall back to diff-only
when tool browsing times out. Without surrounding file context, referenced scripts, or
directory listings, they frequently hallucinate missing files, unset env vars, or unwired
callers and mark those `[inferred]` guesses as high/medium severity.

This module provides:
  1. `build_context(work, diff, plan, max_chars=18000)`: pure-Python (<50ms, 0 LLM calls)
     pre-packer that injects `<folder_listings>`, `<referenced_files>`, and line-numbered
     `<changed_file_context>` from the read-only checkout `work`.
  2. `filter_inferred_findings(items, part_texts, owners, work=None, has_checkout=False)`:
     drops findings that claim an existing checkout file is missing, and caps unverified
     `[inferred]` guesses from diff-only runs to `low` severity so they cannot block merging.
"""
import os
import posixpath
import re
from pathlib import Path

import diffplan
import prose
from goals import clean_path
from prompts import is_one_off

MAX_CHARS = 18_000
FOLDER_BUDGET = 2_500
REF_BUDGET = 9_500
MAX_REF_FILE_CHARS = 3_200
SKIP_DIRS = frozenset({".git", "node_modules", "bin", "obj", ".codegraph", "__pycache__", "dist", "build", ".venv"})
CODE_EXTS = (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".cs", ".py", ".cpp", ".cc", ".c", ".h", ".hpp", ".sh", ".ps1", ".cmake", ".yml", ".yaml")
TEXT_LIKE_EXTS = CODE_EXTS + (".md", ".json", ".toml", ".csproj", ".sln", ".txt", ".xml", ".cfg", ".ini")

# Patterns to discover referenced local files in unified diff text
IMPORT_REL_RE = re.compile(r"""(?:from|import|require)\s*\(?\s*['"](\.\.?/[^'"\s]+)['"]""")
INCLUDE_RE = re.compile(r"""#include\s+"([^"\s]+)" """)
SCRIPT_PATH_RE = re.compile(r"""(?:^|[\s"'=(])((?:\.github|scripts|tools|packaging|docs|src|app|opencw)/[A-Za-z0-9_./-]+\.[A-Za-z0-9]{1,8})\b""")
BUILD_FILE_RE = re.compile(r"""\b(CMakeLists\.txt|package\.json|[A-Za-z0-9_.-]+\.(?:csproj|sh|ps1|cmake))\b""")

MISSING_CLAIM_RE = re.compile(
    r"\b(?:does not exist|doesn't exist|not found|is missing|missing file|no such file|absent from|not present in)\b",
    re.I,
)
BACKTICK_PATH_RE = re.compile(r"`([A-Za-z0-9_./-]+\.[A-Za-z0-9]{1,8})`")
INFERRED_PROSE_RE = re.compile(
    r"\[(?:inferred|unverified)\]|"
    r"\b(?:i could not open|could not verify|not shown in the diff|not visible|do not treat this as confirmed|"
    r"without seeing|cannot confirm whether|unverified)\b",
    re.I,
)


def _strip_dot_slash(path):
    return re.sub(r"^(?:\./)+", "", str(path or "").replace("\\", "/"))


def _safe_resolve(root, rel_path):
    """Resolve `rel_path` strictly inside `root` without following escaping symlinks."""
    if not root or not rel_path:
        return None
    norm = _strip_dot_slash(rel_path)
    if not norm or norm.startswith("/") or ".." in norm.split("/"):
        return None
    try:
        root_res = Path(root).resolve()
        cand = (root_res / norm).resolve()
        cand.relative_to(root_res)
        return cand
    except (OSError, ValueError):
        return None


def _read_text_limited(path, max_chars):
    try:
        if not path.is_file() or path.stat().st_size > 200_000:
            return None
        raw = path.read_bytes()
        if b"\x00" in raw[:4096]:
            return None
        text = raw.decode("utf-8", errors="replace")
        if len(text) > max_chars:
            text = text[:max_chars].rsplit("\n", 1)[0] + "\n... (truncated)"
        return text
    except OSError:
        return None


def _folder_listings(root, changed_files, budget):
    dirs = []
    seen = set()
    for fp in changed_files:
        norm = clean_path(fp)
        parts = norm.split("/")
        # Include the immediate folder AND top-level project folder (e.g. PluginEditTool/)
        cands = []
        if len(parts) > 1:
            cands.append("/".join(parts[:-1]))
            cands.append(parts[0])
        else:
            cands.append("")
        for d in cands:
            if d not in seen:
                seen.add(d)
                dirs.append(d)

    out = []
    used = 0
    root_res = Path(root).resolve()
    for d in dirs[:16]:
        target = root_res if not d else _safe_resolve(root_res, d)
        if not target or not target.is_dir():
            continue
        try:
            entries = sorted(
                (e.name + ("/" if e.is_dir() else "") for e in target.iterdir() if e.name not in SKIP_DIRS),
                key=lambda s: (not s.endswith("/"), s.lower()),
            )
        except OSError:
            continue
        if not entries:
            continue
        shown = entries[:40]
        extra = f" (+{len(entries) - 40} more)" if len(entries) > 40 else ""
        line = f"- `{d or '.'}/`: {', '.join(shown)}{extra}"
        if used + len(line) + 1 > budget:
            break
        out.append(line)
        used += len(line) + 1
    return "\n".join(out)


def _discover_referenced_files(root, diff, changed_files):
    changed_set = {clean_path(f) for f in changed_files}
    root_res = Path(root).resolve()
    found = []
    seen = set()

    def add_candidate(rel):
        norm = _strip_dot_slash(posixpath.normpath(str(rel).replace("\\", "/")))
        if not norm or norm.startswith("..") or norm in changed_set or norm in seen:
            return
        if not norm.lower().endswith(TEXT_LIKE_EXTS):
            return
        p = _safe_resolve(root_res, norm)
        if p and p.is_file():
            seen.add(norm)
            found.append((norm, p))

    # Parse diff block-by-block so relative imports resolve against the importing file's folder
    blocks = re.split(r"(?m)^(?=diff --git )", str(diff or ""))
    for block in blocks:
        if not block.startswith("diff --git "):
            continue
        lines = block.splitlines()
        m = re.match(r"^diff --git a/(.+?) b/(.+)$", lines[0])
        cur_file = clean_path(m.group(2) if m and m.group(2) != "/dev/null" else (m.group(1) if m else ""))
        cur_dir = posixpath.dirname(cur_file)
        top_dir = cur_file.split("/", 1)[0] if "/" in cur_file else ""
        body = "\n".join(l[1:] if l.startswith(("+", "-", " ")) else l for l in lines[1:] if not l.startswith(("+++ ", "--- ", "@@")))

        for m_rel in IMPORT_REL_RE.finditer(body):
            raw = m_rel.group(1)
            base = posixpath.normpath(posixpath.join(cur_dir, raw))
            if "." in posixpath.basename(base):
                add_candidate(base)
            else:
                for ext in (".ts", ".tsx", ".js", ".jsx", "/index.ts", "/index.tsx", "/index.js"):
                    add_candidate(base + ext)

        for m_inc in INCLUDE_RE.finditer(body):
            inc = m_inc.group(1)
            add_candidate(posixpath.join(cur_dir, inc))
            if top_dir:
                add_candidate(posixpath.join(top_dir, "include", inc))

        for m_sc in SCRIPT_PATH_RE.finditer(body):
            add_candidate(m_sc.group(1))
            if top_dir:
                add_candidate(posixpath.join(top_dir, m_sc.group(1)))

        for m_bf in BUILD_FILE_RE.finditer(body):
            name = m_bf.group(1)
            if cur_dir:
                add_candidate(posixpath.join(cur_dir, name))
            if top_dir:
                add_candidate(posixpath.join(top_dir, name))
            add_candidate(name)

    return found[:8]


def _hunk_context(root, diff, budget):
    ranges = diffplan.hunk_ranges(diff or "")
    if not ranges:
        return ""
    root_res = Path(root).resolve()
    chunks = []
    used = 0
    for fp, spans in ranges.items():
        if not fp.lower().endswith(CODE_EXTS):
            continue
        p = _safe_resolve(root_res, fp)
        if not p or not p.is_file():
            continue
        text = _read_text_limited(p, 120_000)
        if not text:
            continue
        lines = text.splitlines()
        total = len(lines)
        if total == 0:
            continue
        # Merge ±25 line windows around changed hunks
        windows = []
        for s, e in spans:
            lo = max(1, int(s) - 25)
            hi = min(total, int(e) + 25)
            if windows and lo <= windows[-1][1] + 5:
                windows[-1] = (windows[-1][0], max(windows[-1][1], hi))
            else:
                windows.append((lo, hi))
        parts = [f"### {fp}"]
        for lo, hi in windows[:3]:
            snippet = "\n".join(f"{ln}: {lines[ln - 1]}" for ln in range(lo, hi + 1))
            parts.append(f"Lines {lo}-{hi}:\n```\n{snippet}\n```")
        block = "\n".join(parts)
        if used + len(block) + 2 > budget:
            if not chunks and budget > 400:
                chunks.append(block[:budget - 30] + "\n... (truncated)")
            break
        chunks.append(block)
        used += len(block) + 2
    return "\n\n".join(chunks)


def build_context(work, diff, plan=None, max_chars=MAX_CHARS):
    """Build deterministic checkout context for OpenCode diff-only reviews."""
    if not work or not diff or not os.path.isdir(work):
        return ""
    changed_files = [f[0] for f in (plan or {}).get("files", []) if f]
    if not changed_files:
        changed_files = list(diffplan.hunk_ranges(diff).keys())
    if not changed_files:
        return ""

    sections = []
    remaining = max_chars

    listings = _folder_listings(work, changed_files, min(FOLDER_BUDGET, remaining))
    if listings:
        sec = f"<folder_listings>\n{listings}\n</folder_listings>"
        sections.append(sec)
        remaining -= len(sec) + 2

    if remaining > 500:
        refs = _discover_referenced_files(work, diff, changed_files)
        ref_parts = []
        ref_budget = min(REF_BUDGET, remaining - 200)
        ref_used = 0
        for rel, path in refs:
            content = _read_text_limited(path, min(MAX_REF_FILE_CHARS, max(400, ref_budget - ref_used - 80)))
            if not content:
                continue
            chunk = f"### {rel}\n```\n{content}\n```"
            if ref_used + len(chunk) + 2 > ref_budget:
                break
            ref_parts.append(chunk)
            ref_used += len(chunk) + 2
        if ref_parts:
            sec = "<referenced_files>\n" + "\n\n".join(ref_parts) + "\n</referenced_files>"
            sections.append(sec)
            remaining -= len(sec) + 2

    if remaining > 600:
        ctx = _hunk_context(work, diff, remaining - 100)
        if ctx:
            sections.append(f"<changed_file_context>\n{ctx}\n</changed_file_context>")

    return ("\n\n" + "\n\n".join(sections) + "\n") if sections else ""


def _claims_existing_file_missing(finding, body, work):
    if not work or not os.path.isdir(work):
        return False
    combined = f"{finding.get('title') or ''}\n{body or ''}"
    if not MISSING_CLAIM_RE.search(combined):
        return False
    fpath = clean_path(finding.get("path"))
    fdir = posixpath.dirname(fpath)
    top_dir = fpath.split("/", 1)[0] if "/" in fpath else ""
    candidates = BACKTICK_PATH_RE.findall(combined)
    if not candidates:
        return False
    root_res = Path(work).resolve()
    for raw in candidates[:6]:
        for rel in (raw, posixpath.join(fdir, raw) if fdir else "", posixpath.join(top_dir, raw) if top_dir else ""):
            if not rel:
                continue
            p = _safe_resolve(root_res, rel)
            if p and p.is_file():
                return True
    return False


def filter_inferred_findings(items, part_texts, owners, work=None, has_checkout=False):
    """Gate diff-only OpenCode findings: drop false missing-file claims, cap [inferred] to low.

    Returns `(kept_items, kept_flags, dropped_count, downgraded_count)`.
    """
    if not items:
        return [], [], 0, 0
    parts = [prose.entries(t) for t in part_texts]
    assigned = prose.assign(parts, owners, items)
    kept = []
    kept_flags = []
    dropped = 0
    downgraded = 0

    for idx, item in enumerate(items):
        body = ""
        if idx in assigned:
            pi, ei = assigned[idx]
            body = "\n".join(parts[pi][ei]["lines"])
        # 1. Drop provably false "file does not exist / missing" claims when checkout shows it exists
        if work and _claims_existing_file_missing(item, body, work):
            dropped += 1
            kept_flags.append(False)
            continue
        # 2. For diff-only OpenCode runs, cap [inferred]/unverified guesses to low severity
        updated = dict(item)
        if not has_checkout and updated.get("severity") in ("high", "medium") and not is_one_off(updated):
            if INFERRED_PROSE_RE.search(f"{updated.get('title') or ''}\n{body}"):
                updated["severity"] = "low"
                downgraded += 1
        kept.append(updated)
        kept_flags.append(True)

    return kept, kept_flags, dropped, downgraded
