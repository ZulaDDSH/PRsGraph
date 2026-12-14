import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse

import diffplan
import findings

PR = None
STATUS = "pr-review/repo-hygiene"
REPOS = ()
NOTES_REPO = os.environ.get("HYGIENE_NOTES_REPO", "example-org/notes")
PROBES_REPO = os.environ.get("HYGIENE_PROBES_REPO", "example-org/probes")
def _target_by_category():
    return {"notes-outside-example-notes": os.environ.get("HYGIENE_NOTES_REPO", NOTES_REPO), "probes-outside-example-probes": os.environ.get("HYGIENE_PROBES_REPO", PROBES_REPO)}


TARGET_BY_CATEGORY = {"notes-outside-example-notes": "example-org/notes", "probes-outside-example-probes": "example-org/probes"}
CATEGORIES = ("notes-outside-example-notes", "probes-outside-example-probes", "loose-root-file")
MAX_VIOLATIONS = 40
PUBLISHED = {}
_MOVE_LOCK = threading.Lock()

UNSAFE_PATH = re.compile(r"[\r\n\t\x00-\x1f]")
CTRL = re.compile(r"[\r\n\t\x00-\x1f]+")

STANDARD_ROOT_DOCS = {
    "readme.md", "changelog.md", "contributing.md", "license", "license.md", "license.txt", "legal.md",
    "security.md", "code_of_conduct.md", "claude.md", "agents.md", "director.md", "architecture.md",
    "authors.md", "notice", "notice.txt",
}
STANDARD_ROOT_CONFIGS = {
    "directory.build.props", "directory.build.targets", "directory.packages.props", "global.json",
    "nuget.config", "bannedsymbols.txt", "cargo.toml", "cargo.lock", "rust-toolchain", "rust-toolchain.toml",
    "rustfmt.toml", "clippy.toml", "package.json", "package-lock.json", "pnpm-lock.yaml", "yarn.lock",
    "tsconfig.json", "cmakelists.txt", "cmakepresets.json", "makefile", "meson.build", "sconstruct",
    "dockerfile", "docker-compose.yml", "docker-compose.yaml", "compose.yml", "compose.yaml",
    "pyproject.toml", "setup.py", "setup.cfg", "requirements.txt", "go.mod", "go.sum", "project.godot",
}
STANDARD_ROOT_EXTS = (".sln", ".slnx")
ALLOW_NOTE_PREFIXES = (".github/", ".pr-review/", "thirdparty/", "vendor/")
NOTE_EXT_RE = re.compile(r"\.(?:md|markdown|txt)$", re.I)
NOTE_DIR_RE = re.compile(
    r"(^|/)(?:notes|scratch|handoff|handoffs|sessions|plans|reports|audits?|reviews"
    r"|docs/(?:notes|scratch|handoff|handoffs|plans|reports|sessions|audits?))/",
    re.I,
)
NOTE_NAME_RE = re.compile(
    r"(?:^|[_.\-/])(?:notes?|handoff|scratch|session|audit|report|plan|todo|findings"
    r"|investigation|analysis|summary|postmortem|retro|wip|draft)(?:[_.\-]|$)",
    re.I,
)

PROBE_DIR_RE = re.compile(r"(^|/)(?:probes|tools/probes|scripts/probes|tests/probes)/", re.I)
ENGINE_PROBE_RE = re.compile(
    r"(?:Reflection|Light|GI|Voxel[_-]?GI|Audio|Collision|Physics|Nav|Ray|Camera|Environment|Shadow|Occlusion|Decal|Abi[_-]?Layout|Layout|Interop|Ffi)[_-]?Probes?",
    re.I,
)
ABI_PROBE_PATH_RE = re.compile(r"(?:^|/)bindings/[^/]+/tests/[^/]*abi[_-]?layout[_-]?probe[^/]*\.(?:c|cc|cpp|h|hpp|cs|rs)$", re.I)
PROBE_NAME_RE = re.compile(
    r"(?:^|[_.\-])probes?(?:[_.\-]|$)|[a-z0-9]Probe(?:s|Runner|Host|Tool|Harness|Main|Cli|Script)?\.[a-z0-9]+$",
    re.I,
)
HYGIENE_FINDING_RE = re.compile(r"repo hygiene|notes-outside-example-notes|probes-outside-example-probes|loose-root-file|loose root|notes|probes", re.I)


def _clean(path):
    return re.sub(r"^(?:\./)+", "", str(path or "").replace("\\", "/")).lstrip("/")


def _plain(text, limit=300):
    return CTRL.sub(" ", str(text or "")).strip()[:limit]


def applies(repo):
    wanted = {r.lower() for r in REPOS}
    wanted |= {r.strip().lower() for r in os.environ.get("HYGIENE_GUARD_REPOS", "").split(",") if r.strip()}
    return str(repo or "").strip().lower() in wanted


def _is_deleted_file(diff_text):
    head = (diff_text or "").split("\n@@ ", 1)[0]
    return bool(re.search(r"(?m)^(?:\+\+\+ /dev/null|deleted file mode )", head))


def _is_new_file(diff_text):
    head = (diff_text or "").split("\n@@ ", 1)[0]
    return bool(re.search(r"(?m)^(?:--- /dev/null|new file mode )", head))


def _is_note_file(path, is_new=False):
    cleaned = _clean(path)
    low = cleaned.lower()
    if any(low.startswith(p) for p in ALLOW_NOTE_PREFIXES):
        return False
    if not NOTE_EXT_RE.search(low):
        return False
    base = low.rsplit("/", 1)[-1]
    if "/" not in low and base in STANDARD_ROOT_DOCS:
        return False
    if NOTE_DIR_RE.search(low):
        return True
    stem = base.rsplit(".", 1)[0]
    if NOTE_NAME_RE.search(stem):
        return True
    if is_new and "/" not in low and low.endswith((".md", ".markdown")) and base not in STANDARD_ROOT_DOCS:
        return True
    return False


def _is_probe_file(path):
    cleaned = _clean(path)
    low = cleaned.lower()
    if low.startswith(ALLOW_NOTE_PREFIXES) or ABI_PROBE_PATH_RE.search(low):
        return False
    if PROBE_DIR_RE.search(low):
        return True
    base = cleaned.rsplit("/", 1)[-1]
    if ENGINE_PROBE_RE.search(base):
        return False
    return bool(PROBE_NAME_RE.search(base))


def _is_loose_root_file(path, is_new=False):
    if not is_new:
        return False
    cleaned = _clean(path)
    if not cleaned or "/" in cleaned:
        return False
    low = cleaned.lower()
    if low.startswith(".") or low in STANDARD_ROOT_DOCS or low in STANDARD_ROOT_CONFIGS:
        return False
    if low.endswith(STANDARD_ROOT_EXTS):
        return False
    return True


def analyze_pr(repo, diff):
    if not applies(repo):
        return {"repo": repo, "applies": False, "violations": [], "blocking_reasons": [], "summary": "Repo Hygiene Guard does not apply.", "at": time.time()}
    violations = []
    seen = set()
    for path, text in diffplan.split_files(diff or ""):
        git_path = _clean(path)
        cleaned = _clean(UNSAFE_PATH.sub("_", git_path)[:400])
        if not git_path or _is_deleted_file(text):
            continue
        added = diffplan.added_lines(text)
        first_line = added[0][0] if added else 1
        if _is_probe_file(git_path):
            key = (git_path, "probes-outside-example-probes")
            if key not in seen:
                seen.add(key)
                violations.append({
                    "path": cleaned,
                    "git_path": git_path,
                    "line": int(first_line),
                    "category": "probes-outside-example-probes",
                    "explanation": f"Probe file `{cleaned}` does not belong in {repo}",
                    "replacement": "Move probes to https://github.com/example-org/probes, or mark this finding dismissed with a reason if it must stay in this repo",
                })
        elif _is_note_file(git_path, is_new=_is_new_file(text)):
            key = (git_path, "notes-outside-example-notes")
            if key not in seen:
                seen.add(key)
                violations.append({
                    "path": cleaned,
                    "git_path": git_path,
                    "line": int(first_line),
                    "category": "notes-outside-example-notes",
                    "explanation": f"Note/report file `{cleaned}` does not belong in {repo}",
                    "replacement": "Move all notes across example-repo, example-tools, and godot to https://github.com/example-org/notes",
                })
        elif _is_loose_root_file(git_path, is_new=_is_new_file(text)):
            key = (git_path, "loose-root-file")
            if key not in seen:
                seen.add(key)
                violations.append({
                    "path": cleaned,
                    "git_path": git_path,
                    "line": int(first_line),
                    "category": "loose-root-file",
                    "explanation": f"Loose root-level file `{cleaned}` should live inside an organized folder in {repo}",
                    "replacement": "Move this file into an appropriate project folder (such as src/, scripts/, tools/, or docs/), or dismiss with a reason if it must stay at the repository root",
                })
    violations.sort(key=lambda v: (v["path"], v["category"]))
    counts = ", ".join(f"{c}: {sum(1 for v in violations if v['category'] == c)}" for c in CATEGORIES if any(v["category"] == c for v in violations))
    summary = (f"{len(violations)} blocking Repo Hygiene violation(s) ({counts}): keep notes, probes, and loose root files organized."
               if violations else
               "No Repo Hygiene violations: no stray notes, probes, or loose root files added.")
    return {
        "repo": repo,
        "applies": True,
        "violations": violations,
        "blocking_reasons": [f"{v['path']}:{v['line']} [{v['category']}] {v['explanation']}" for v in violations],
        "summary": summary,
        "at": time.time(),
    }


def finding(hit):
    return {
        "severity": "high",
        "kind": "maintainability",
        "path": hit["path"],
        "line": hit["line"],
        "title": f"Repo Hygiene ({hit['category']}): {hit['explanation']}"[:120],
        "detail": f"`{hit['path']}:{hit['line']}` — `{hit['category']}`: {hit['explanation']}. {hit['replacement']}",
    }


def _covers(f, violation):
    if _clean(f.get("path")) != _clean(violation.get("path")):
        return False
    title = str(f.get("title") or "")
    return violation["category"] in title or bool(HYGIENE_FINDING_RE.search(title))


def _is_dismissed_or_cleared(f):
    return f.get("status") == "dismissed" or findings.cleared(f)


def uncovered(violations, new_items, previous_items=(), stored=()):
    active = [f for f in (new_items or ())] + [f for f in (stored or ()) if f.get("status") in ("open", "partial", "dismissed") or findings.cleared(f)]
    return [v for v in (violations or ()) if not any(_covers(f, v) for f in active)]


def section(hits, sanitize=None):
    clean = sanitize or _plain
    lines = ["### Repo Hygiene Guard (blocking)"]
    for h in hits:
        lines.append(f"- `{clean(h['path'])}:{h['line']}` (`{h['category']}`): {clean(h['explanation'])}. {clean(h['replacement'])}")
    return "\n".join(lines)


def _all_findings(repo, number, open_findings=None):
    if open_findings is not None:
        return list(open_findings)
    if not PR or not repo or not number:
        return []
    try:
        stores = findings.load_all(repo, number)
        repeated = findings.repeats(stores)
        return [f for m, s in stores.items() for f in (s.get("findings") or ()) if (m, f.get("id")) not in repeated]
    except Exception:
        return []


def unresolved_violations(report, repo=None, number=None, open_findings=None):
    violations = (report or {}).get("violations") or []
    if not violations:
        return []
    tracked = _all_findings(repo or (report or {}).get("repo"), number, open_findings=open_findings)
    out = []
    for v in violations:
        matched = [f for f in tracked if _covers(f, v) and f.get("status") != "resolved"]
        if matched and all(_is_dismissed_or_cleared(f) for f in matched):
            continue
        out.append(v)
    return out


def status_for(report, repo=None, number=None, open_findings=None):
    if not report or not report.get("applies"):
        return "success", "Repo Hygiene Guard does not apply"
    violations = report.get("violations") or []
    if not violations:
        return "success", "No stray notes or probes detected"
    remaining = unresolved_violations(report, repo=repo, number=number, open_findings=open_findings)
    if not remaining:
        return "success", "Repo hygiene: all findings dismissed with reason"
    notes = sum(1 for v in remaining if v["category"] == "notes-outside-example-notes")
    probes = sum(1 for v in remaining if v["category"] == "probes-outside-example-probes")
    loose = sum(1 for v in remaining if v["category"] == "loose-root-file")
    parts = []
    if notes:
        parts.append(f"{notes} note(s) -> notes")
    if probes:
        parts.append(f"{probes} probe(s) -> probes")
    if loose:
        parts.append(f"{loose} loose root file(s)")
    return "failure", f"Repo hygiene: {', '.join(parts)}"[:140]


def path_for(repo, number, sha):
    return PR.repos.folder(PR.DATA / "hygiene-guard", repo) / f"{number}-{sha[:12]}.json"


def save(repo, number, sha, report):
    if not PR or not getattr(PR, "DATA", None):
        return
    PR.write_json(path_for(repo, number, sha), report)


def load(repo, number, sha=None):
    if not PR or not getattr(PR, "DATA", None) or not sha:
        return None
    data = PR.read_json(path_for(repo, number, sha))
    return data if isinstance(data, dict) else None


def _gh_json(path):
    return json.loads(PR.gh(path))


def _write_json(method, path, payload):
    raw = PR.gh_write(method, path, payload)
    if isinstance(raw, (bytes, bytearray)):
        raw = raw.decode("utf-8", errors="replace")
    if isinstance(raw, str):
        return json.loads(raw) if raw.strip() else {}
    return raw if isinstance(raw, dict) else {}


def _ensure_branch(target_repo, branch):
    ref = _gh_json(f"/repos/{target_repo}/git/ref/heads/main")
    base_sha = (ref.get("object") or {}).get("sha") or ""
    if not base_sha:
        return False
    try:
        PR.gh_write("POST", f"/repos/{target_repo}/git/refs", {"ref": f"refs/heads/{branch}", "sha": base_sha})
    except urllib.error.HTTPError as exc:
        if exc.code != 422:
            raise
    return True


def _sync_file_to_target(src_repo, sha, src_path, target_repo, branch, dest_path, number):
    src_quoted = urllib.parse.quote(src_path, safe="/")
    src_obj = _gh_json(f"/repos/{src_repo}/contents/{src_quoted}?ref={urllib.parse.quote(sha, safe='')}")
    content_b64 = re.sub(r"\s+", "", str(src_obj.get("content") or ""))
    if not content_b64:
        return False
    dest_quoted = urllib.parse.quote(dest_path, safe="/")
    existing_sha = None
    try:
        cur = _gh_json(f"/repos/{target_repo}/contents/{dest_quoted}?ref={urllib.parse.quote(branch, safe='')}")
        if isinstance(cur, dict):
            if re.sub(r"\s+", "", str(cur.get("content") or "")) == content_b64:
                return True
            existing_sha = cur.get("sha")
    except urllib.error.HTTPError as exc:
        if exc.code != 404:
            raise
    payload = {
        "message": f"chore: move {src_path} from {src_repo}#{number}",
        "content": content_b64,
        "branch": branch,
    }
    if existing_sha:
        payload["sha"] = existing_sha
    PR.gh_write("PUT", f"/repos/{target_repo}/contents/{dest_quoted}", payload)
    return True


def _delete_moved_from_source(repo, number, sha, moved_paths, move_urls):
    if not moved_paths or not PR:
        return ""
    try:
        pr_data = _gh_json(f"/repos/{repo}/pulls/{number}")
        if pr_data.get("state") != "open" or pr_data.get("draft"):
            return ""
        head = pr_data.get("head") or {}
        head_sha = str(head.get("sha") or "")
        head_ref = str(head.get("ref") or "")
        head_repo = str(((head.get("repo") or {}).get("full_name")) or "")
        if not head_sha or not head_ref or head_sha != sha or head_repo.lower() != repo.lower():
            return ""
        base_commit = _gh_json(f"/repos/{repo}/git/commits/{head_sha}")
        base_tree = ((base_commit.get("tree") or {}).get("sha")) or ""
        if not base_tree:
            return ""
        tree_entries = [{"path": p, "mode": "100644", "type": "blob", "sha": None} for p in sorted(set(moved_paths))]
        new_tree = _write_json("POST", f"/repos/{repo}/git/trees", {"base_tree": base_tree, "tree": tree_entries})
        tree_sha = new_tree.get("sha")
        if not tree_sha:
            return ""
        links = ", ".join(move_urls)
        msg = f"chore: remove stray notes/probes moved to {links}"[:300]
        new_commit = _write_json("POST", f"/repos/{repo}/git/commits", {"message": msg, "tree": tree_sha, "parents": [head_sha]})
        new_sha = new_commit.get("sha")
        if not new_sha:
            return ""
        ref_quoted = urllib.parse.quote(head_ref, safe="/")
        PR.gh_write("PATCH", f"/repos/{repo}/git/refs/heads/{ref_quoted}", {"sha": new_sha, "force": False})
        return new_sha
    except Exception:
        return ""


def open_move_prs(repo, number, sha, report, open_findings=None):
    if not PR or not sha or not report or not report.get("applies"):
        return {}
    if not PR.configured().get("github"):
        return {}
    with _MOVE_LOCK:
        remaining = unresolved_violations(report, repo=repo, number=number, open_findings=None)
        if not remaining:
            return {}
        try:
            pr_data = _gh_json(f"/repos/{repo}/pulls/{number}")
            if pr_data.get("state") != "open" or pr_data.get("draft") or str((pr_data.get("head") or {}).get("sha") or "") != sha:
                return dict(report.get("move_prs") or {})
        except Exception:
            return dict(report.get("move_prs") or {})
        grouped = {}
        for v in remaining:
            target = _target_by_category().get(v.get("category"))
            if target:
                grouped.setdefault(target, []).append(v)
        repo_short = repo.rsplit("/", 1)[-1]
        slug = re.sub(r"[^a-z0-9-]+", "-", repo_short.lower()).strip("-") or "repo"
        moved = dict(report.get("move_prs") or {})
        moved_src_paths = []
        for target, items in grouped.items():
            branch = f"auto-move/{slug}-pr-{number}"
            owner = target.split("/", 1)[0]
            try:
                if not _ensure_branch(target, branch):
                    continue
                dest_paths = []
                target_src_paths = []
                for item in items:
                    src_git_path = item.get("git_path") or item["path"]
                    dest_path = f"{repo_short}/{src_git_path}"
                    if _sync_file_to_target(repo, sha, src_git_path, target, branch, dest_path, number):
                        dest_paths.append(dest_path)
                        target_src_paths.append(src_git_path)
                if not dest_paths:
                    continue
                existing = _gh_json(f"/repos/{target}/pulls?state=open&head={urllib.parse.quote(owner + ':' + branch, safe='')}")
                if isinstance(existing, list) and existing:
                    url = existing[0].get("html_url") or ""
                else:
                    kind = "notes" if target.endswith("/notes") else "probes"
                    file_lines = "\n".join(f"- `{p}`" for p in dest_paths)
                    body = f"Automatically moved {kind} from https://github.com/{repo}/pull/{number} (commit `{sha[:12]}`):\n\n{file_lines}\n"
                    created = _write_json("POST", f"/repos/{target}/pulls", {
                        "title": f"chore: move {kind} from {repo_short}#{number}",
                        "head": branch,
                        "base": "main",
                        "body": body,
                    })
                    url = created.get("html_url") or ""
                if url:
                    moved[target] = url
                    moved_src_paths.extend(target_src_paths)
            except Exception:
                continue
        changed = False
        if moved and moved != report.get("move_prs"):
            report["move_prs"] = moved
            changed = True
        if moved_src_paths and not report.get("cleanup_commit"):
            cleanup_sha = _delete_moved_from_source(repo, number, sha, moved_src_paths, list(moved.values()))
            if cleanup_sha:
                report["cleanup_commit"] = cleanup_sha
                changed = True
        if changed:
            save(repo, number, sha, report)
        return moved


def publish(repo, number, sha, report, open_findings=None):
    if not PR or not sha or not report or not report.get("applies"):
        return None
    if not PR.configured().get("github"):
        return None
    state, desc = status_for(report, repo=repo, number=number, open_findings=open_findings)
    moved = open_move_prs(repo, number, sha, report, open_findings=open_findings) if state == "failure" else {}
    target_url = next(iter(moved.values()), "") if moved else ""
    key = (repo, sha, STATUS)
    if PUBLISHED.get(key) == (state, desc):
        return state, desc
    try:
        payload = {"state": state, "context": STATUS, "description": desc}
        if target_url:
            payload["target_url"] = target_url
        PR.gh_write("POST", f"/repos/{repo}/statuses/{sha}", payload)
        PUBLISHED[key] = (state, desc)
        PR.trim(PUBLISHED)
        if hasattr(PR, "gate") and hasattr(PR.gate, "PUBLISHED"):
            PR.gate.PUBLISHED[key] = (state, desc)
    except urllib.error.HTTPError:
        return None
    except Exception:
        return None
    return state, desc


def handle_move(body):
    repo, number = body.get("repo"), body.get("number")
    if repo not in PR.REPOS or not isinstance(number, int) or isinstance(number, bool):
        raise ValueError("bad request")
    rows = [r for r in (PR.PRS.get("data") or []) if r.get("repo") == repo and r.get("number") == number]
    sha = (rows[0].get("sha") if rows else "") or str(body.get("sha") or "")
    report = load(repo, number, sha=sha) if sha else None
    if not report:
        raise ValueError("no repo hygiene report for that pull request yet")
    moved = open_move_prs(repo, number, sha, report)
    return 200, {"move_prs": moved}


POST_ROUTES = {"/review/api/hygiene/move": handle_move}
