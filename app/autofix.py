import base64
import json
import urllib.error
import urllib.parse

import blocking
import errorlog
import pacing
import suggestions

PR = None
MAX_ITEMS = 30
MAX_FILE_BYTES = 2_000_000


def _gh_json(path):
    return json.loads(PR.gh(path))


def _write_json(method, path, payload):
    raw = PR.gh_write(method, path, payload)
    if isinstance(raw, (bytes, bytearray)):
        raw = raw.decode("utf-8", errors="replace")
    if isinstance(raw, str):
        return json.loads(raw) if raw.strip() else {}
    return raw if isinstance(raw, dict) else {}


def normalize_items(raw_items):
    if not isinstance(raw_items, list) or not raw_items:
        raise ValueError("choose at least one suggestion to apply")
    if len(raw_items) > MAX_ITEMS:
        raise ValueError(f"at most {MAX_ITEMS} suggestions can be applied in one commit")
    out = []
    for item in raw_items:
        clean = suggestions.validate(item)
        if not clean:
            raise ValueError("one of the suggestions has an invalid path, line range, or replacement")
        out.append(clean)
    return out


def _split_git_lines(text):
    if not text:
        return [], "\n"
    raw_parts = text.split("\n")
    has_trailing = text.endswith("\n")
    if has_trailing:
        raw_parts.pop()
    entries = []
    crlf_count = 0
    for idx, part in enumerate(raw_parts):
        is_last = idx == len(raw_parts) - 1
        if part.endswith("\r") and (not is_last or has_trailing):
            entries.append((part[:-1], "\r\n"))
            crlf_count += 1
        else:
            entries.append((part, "" if (is_last and not has_trailing) else "\n"))
    default_eol = "\r\n" if crlf_count > len(entries) // 2 else "\n"
    return entries, default_eol


def apply_edits_to_text(text, edits):
    entries, default_eol = _split_git_lines(text)
    ordered = sorted(edits, key=lambda e: (e["start_line"], e["end_line"]))
    prev_end = 0
    for e in ordered:
        if e["start_line"] <= prev_end:
            raise ValueError(f"overlapping suggestions in {e['path']} around line {e['start_line']}")
        if e["end_line"] > len(entries):
            raise ValueError(f"{e['path']} only has {len(entries)} lines (suggestion asks for line {e['end_line']})")
        prev_end = e["end_line"]
    for e in reversed(ordered):
        rep = e["replacement"]
        end_sep = entries[e["end_line"] - 1][1]
        if rep == "":
            entries[e["start_line"] - 1:e["end_line"]] = []
        else:
            rep_parts = suggestions.replacement_lines(rep)
            rep_entries = [(line, end_sep if idx == len(rep_parts) - 1 else default_eol) for idx, line in enumerate(rep_parts)]
            entries[e["start_line"] - 1:e["end_line"]] = rep_entries
    return "".join(line + sep for line, sep in entries)


def apply_suggestions(repo, number, sha, raw_items, commit_message="", author=""):
    if not PR or repo not in PR.REPOS:
        raise ValueError("unknown repository")
    if not isinstance(number, int) or isinstance(number, bool) or not isinstance(sha, str) or not sha.isalnum():
        raise ValueError("bad request")
    if not PR.configured().get("github"):
        raise ValueError("GitHub token is not set on the server")
    items = normalize_items(raw_items)
    pr_data = _gh_json(f"/repos/{repo}/pulls/{number}")
    if pr_data.get("state") != "open":
        raise ValueError("pull request is not open")
    head = pr_data.get("head") or {}
    head_sha = str(head.get("sha") or "")
    head_ref = str(head.get("ref") or "")
    head_repo = str(((head.get("repo") or {}).get("full_name")) or "")
    if not head_sha or not head_ref:
        raise ValueError("pull request head branch could not be read")
    if head_repo.lower() != repo.lower():
        raise ValueError("cannot push automatic commits to an external fork pull request")
    if head_sha != sha:
        raise ValueError(f"pull request moved to {head_sha[:7]}; refresh before applying suggestions")

    by_path = {}
    for item in items:
        by_path.setdefault(item["path"], []).append(item)

    base_commit = _gh_json(f"/repos/{repo}/git/commits/{head_sha}")
    base_tree = ((base_commit.get("tree") or {}).get("sha")) or ""
    if not base_tree:
        raise RuntimeError("could not read base commit tree")
    modes = {}
    try:
        tree_data = _gh_json(f"/repos/{repo}/git/trees/{base_tree}?recursive=1")
        for node in (tree_data.get("tree") or ()):
            if isinstance(node, dict) and node.get("path") and node.get("mode"):
                modes[node["path"]] = str(node["mode"])
    except Exception:
        pass

    tree_entries = []
    changed_files = []
    for path, edits in sorted(by_path.items()):
        quoted = urllib.parse.quote(path, safe="/")
        file_obj = _gh_json(f"/repos/{repo}/contents/{quoted}?ref={urllib.parse.quote(head_sha, safe='')}")
        if not isinstance(file_obj, dict) or file_obj.get("type") != "file":
            raise ValueError(f"{path} is not a regular file on the branch")
        raw_b64 = str(file_obj.get("content") or "")
        raw_bytes = base64.b64decode(raw_b64)
        if len(raw_bytes) > MAX_FILE_BYTES:
            raise ValueError(f"{path} is too large to patch automatically")
        original = raw_bytes.decode("utf-8")
        updated = apply_edits_to_text(original, edits)
        if updated == original:
            continue
        blob = _write_json("POST", f"/repos/{repo}/git/blobs", {
            "content": base64.b64encode(updated.encode("utf-8")).decode("ascii"),
            "encoding": "base64",
        })
        blob_sha = blob.get("sha")
        if not blob_sha:
            raise RuntimeError(f"GitHub did not return a blob sha for {path}")
        mode = modes.get(path, "100644")
        if mode not in ("100644", "100755"):
            raise ValueError(f"{path} has unsupported git mode {mode} (only regular files can be patched)")
        tree_entries.append({"path": path, "mode": mode, "type": "blob", "sha": blob_sha})
        changed_files.append(path)

    if not tree_entries:
        return {"committed": False, "reason": "no file changes after applying suggestions", "sha": head_sha, "files": [], "count": 0}

    new_tree = _write_json("POST", f"/repos/{repo}/git/trees", {"base_tree": base_tree, "tree": tree_entries})
    tree_sha = new_tree.get("sha")
    if not tree_sha:
        raise RuntimeError("GitHub did not return a new tree sha")

    msg = str(commit_message or "").strip()[:300]
    if not msg:
        who = f" (requested by {author})" if author else ""
        msg = f"fix: apply {len(items)} review suggestion{'s' if len(items) != 1 else ''}{who}"
    new_commit = _write_json("POST", f"/repos/{repo}/git/commits", {
        "message": msg,
        "tree": tree_sha,
        "parents": [head_sha],
    })
    new_sha = new_commit.get("sha")
    if not new_sha:
        raise RuntimeError("GitHub did not return a new commit sha")

    ref_quoted = urllib.parse.quote(head_ref, safe="/")
    _write_json("PATCH", f"/repos/{repo}/git/refs/heads/{ref_quoted}", {"sha": new_sha, "force": False})
    with PR.ENRICH_DATA_LOCK:
        PR.ENRICHED["key"] = None
    pacing.force(repo, number)
    return {
        "committed": True,
        "sha": new_sha,
        "branch": head_ref,
        "files": changed_files,
        "count": len(items),
        "url": f"https://github.com/{repo}/commit/{new_sha}",
    }


def auto_apply_for_review(repo, number, sha, anchored_suggestions, model):
    if not PR or not anchored_suggestions:
        return None
    if not PR.load_settings().get("auto_commit_suggestions"):
        return None
    try:
        return apply_suggestions(
            repo, number, sha, anchored_suggestions,
            commit_message=f"fix: auto-apply {len(anchored_suggestions)} {model} review suggestion{'s' if len(anchored_suggestions) != 1 else ''}",
        )
    except (ValueError, urllib.error.HTTPError) as exc:
        errorlog.warn("autofix", "Skipping automatic suggestion commit", exc, repo=repo, number=number)
        return None
    except Exception as exc:
        errorlog.report("autofix", "Automatic suggestion commit failed", exc, repo=repo, number=number)
        return None


def _can_push_repo(repo, author):
    login = str(author or "").strip().lower()
    if not login:
        return False
    if PR.can_change_settings(login):
        return True
    try:
        data = _gh_json(f"/repos/{repo}/collaborators/{urllib.parse.quote(login, safe='')}/permission")
        return isinstance(data, dict) and (data.get("permission") in ("admin", "write") or data.get("role_name") in blocking.WRITE_ROLES)
    except Exception:
        return False


def handle_apply(body):
    repo = body.get("repo")
    number = body.get("number")
    sha = body.get("sha")
    items = body.get("items")
    commit_message = body.get("commit_message") or ""
    author = str(body.get("_user") or "")[:80]
    if repo not in PR.REPOS:
        raise ValueError("unknown repository")
    if not _can_push_repo(repo, author):
        return 403, {"error": "repository write access is required to push suggestion commits"}
    res = apply_suggestions(repo, number, sha, items, commit_message=commit_message, author=author)
    return 200, res


POST_ROUTES = {"/review/api/autofix/apply": handle_apply}
