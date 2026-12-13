"""Merged pull requests: a record of every pull request of the configured repositories that was merged, shown in History."""
import json
import threading
import time
from datetime import datetime, timezone

import errorlog

PR = None
FILE = "merged-prs.json"
AUTO_SINCE_FILE = "auto_merged_since"
AUTO_BATCH = 3
CI_CHECK_LIMIT = 25
KEEP = 600
FIRST_PAGES = 3
SECONDS = 600
LOCK = threading.Lock()


def parse_time(text):
    try:
        return int(datetime.strptime(str(text), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp())
    except ValueError:
        return 0


def record(p):
    """The fields kept of one closed pull request from GitHub's list, or None when it was closed without a merge."""
    merged = parse_time(p.get("merged_at")) if p.get("merged_at") else 0
    if not merged or not isinstance(p.get("number"), int):
        return None
    return {"number": p["number"], "title": str(p.get("title") or "")[:300], "author": str((p.get("user") or {}).get("login") or "")[:80],
            "url": str(p.get("html_url") or ""), "merged_at": merged, "base": str((p.get("base") or {}).get("ref") or "")[:100],
            "sha": str((p.get("head") or {}).get("sha") or ""), "merge_sha": str(p.get("merge_commit_sha") or "")}


def load():
    data = PR.read_json(PR.DATA / FILE)
    return data.get("repos") if isinstance(data, dict) and isinstance(data.get("repos"), dict) else {}


def probe_ci(repo, sha):
    """Returns `(state, failed_names)` for a merged PR commit, ignoring pr-review/* statuses."""
    if not sha:
        return "", []
    runs = []
    for path, key in PR.gate.ci_sources(repo, sha):
        try:
            runs += PR.gate.runs_from(key, PR.gh_keyed_pages(path, key))
        except PR.RateLimited:
            raise
        except Exception:
            continue
    runs = [r for r in runs if not str(r.get("name") or "").lower().startswith("pr-review/")]
    active_names = {str(r.get("name") or "").lower() for r in runs if r.get("conclusion") != "cancelled"}
    visible = [r for r in runs if r.get("conclusion") != "cancelled" or str(r.get("name") or "").lower() not in active_names]
    if not visible:
        return "", []
    failed = sorted({str(r.get("name") or "check") for r in visible if PR.checks_state([r]) == "failure"})
    if failed:
        return "failing", failed[:10]
    if any(PR.checks_state([r]) == "pending" for r in visible):
        return "pending", []
    return "passing", []


def refresh_ci(repo, limit=CI_CHECK_LIMIT):
    """Fetches and caches CI pass/fail status for up to `limit` newest merged PRs of `repo` that lack a final CI state."""
    repos = load()
    rows = list(repos.get(repo, []))
    changed, checked = False, 0
    for r in rows:
        if checked >= limit:
            break
        if r.get("ci") in ("passing", "failing") or not r.get("sha"):
            continue
        checked += 1
        try:
            state, failed = probe_ci(repo, r["sha"])
        except PR.RateLimited:
            break
        except Exception as exc:
            errorlog.warn("github", "Reading merged pull request CI status failed", exc, repo=repo, number=r.get("number"))
            continue
        if state != (r.get("ci") or "") or failed != (r.get("ci_failed") or []):
            r["ci"] = state
            r["ci_failed"] = failed
            changed = True
    if changed:
        with LOCK, PR.FILE_LOCK:
            latest = load()
            by_num = {r["number"]: r for r in latest.get(repo, [])}
            for r in rows:
                if r["number"] in by_num and "ci" in r:
                    by_num[r["number"]]["ci"] = r.get("ci") or ""
                    by_num[r["number"]]["ci_failed"] = r.get("ci_failed") or []
            latest[repo] = sorted(by_num.values(), key=lambda x: -x["merged_at"])[:KEEP]
            PR.write_json(PR.DATA / FILE, {"repos": latest})
    return checked


def refresh(repo, pages):
    """Read the newest closed pull requests of the repository and add the merged ones to the record (newest KEEP are kept)."""
    found = []
    for page in range(1, pages + 1):
        raw = PR.gh(f"/repos/{repo}/pulls?state=closed&sort=updated&direction=desc&per_page=30&page={page}")
        rows = json.loads(raw)
        found += [r for r in (record(p) for p in rows if isinstance(p, dict)) if r]
        if len(rows) < 30:
            break
    with LOCK, PR.FILE_LOCK:
        repos = load()
        known = {r["number"]: r for r in repos.get(repo, [])}
        for r in found:
            prev = known.get(r["number"])
            if prev and prev.get("sha") == r.get("sha"):
                if "ci" in prev:
                    r["ci"] = prev["ci"]
                if "ci_failed" in prev:
                    r["ci_failed"] = prev["ci_failed"]
            known[r["number"]] = r
        repos[repo] = sorted(known.values(), key=lambda r: -r["merged_at"])[:KEEP]
        PR.write_json(PR.DATA / FILE, {"repos": repos})
    refresh_ci(repo)
    return len(found)


def mark_auto(data_dir, on):
    """Records when automatic post-merge review was enabled so historical merged PRs are not flooded into the queue."""
    path = data_dir / AUTO_SINCE_FILE
    if on:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(str(int(time.time())), encoding="utf-8")
    else:
        path.unlink(missing_ok=True)


def auto_since():
    try:
        return int((PR.DATA / AUTO_SINCE_FILE).read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return 0


def _review_status(repo, number, sha):
    prefix = f"{number}-{sha[:12]}"
    folder = PR.repos.folder(PR.DATA / "reviews", repo)
    if not folder.is_dir():
        return False, 0, False
    usable, open_count, post_merge_done = False, 0, False
    for path in folder.glob(f"{prefix}*.json"):
        data = PR.read_json(path)
        if not data:
            continue
        if PR.freshness.usable(data):
            usable = True
            if data.get("post_merge"):
                post_merge_done = True
        open_count += sum(1 for f in (data.get("findings") or ()) if isinstance(f, dict) and f.get("status") in (None, "open", "partial") and not f.get("hold"))
    return usable, open_count, post_merge_done


def auto_queue_merged():
    """Queues up to AUTO_BATCH PRs merged after auto_review_merged was enabled that are unreviewed or still have unfixed open issues."""
    if not PR.load_settings().get("auto_review_merged"):
        return 0
    since = auto_since()
    if not since:
        mark_auto(PR.DATA, True)
        return 0
    queued = 0
    for repo, rows in load().items():
        if repo not in PR.REPOS:
            continue
        for r in rows:
            if queued >= AUTO_BATCH:
                return queued
            if (r.get("merged_at") or 0) < since or not r.get("sha"):
                continue
            usable, open_count, post_merge_done = _review_status(repo, r["number"], r["sha"])
            if post_merge_done or (usable and open_count == 0):
                continue
            try:
                _, fresh, _ = PR.enqueue(repo, r["number"], allow_merged=True)
                if fresh:
                    queued += 1
            except Exception as exc:
                errorlog.warn("review", "Auto-queuing post-merge review failed", exc, repo=repo, number=r["number"])
    return queued


def sweep():
    for repo in list(PR.REPOS):
        try:
            refresh(repo, 1 if load().get(repo) else FIRST_PAGES)
        except Exception as exc:
            errorlog.report("github", "Reading merged pull requests failed", exc, repo=repo)
    try:
        auto_queue_merged()
    except Exception as exc:
        errorlog.report("review", "Auto-reviewing merged pull requests failed", exc)


def items(repos, reviewers, open_counts=None, latest_reviews=None):
    """History rows for the merged pull requests of `repos` (shaped like the review rows, type merged)."""
    out = []
    open_map = open_counts or {}
    rev_map = latest_reviews or {}
    for repo, rows in load().items():
        if repo not in repos:
            continue
        for r in rows:
            revs = reviewers.get((repo, r["number"], r["sha"][:12]), [])
            open_n = int(open_map.get((repo, r["number"]), 0))
            ci = str(r.get("ci") or "")
            ci_failed = list(r.get("ci_failed") or ())
            out.append({"id": f"merged/{repo.replace('/', '__')}/{r['number']}", "type": "merged", "repo": repo, "number": r["number"], "sha": r["sha"][:12],
                        "title": r["title"], "model": "", "effort": None, "state": "done", "finished": r["merged_at"], "started": None, "posted_url": r["url"],
                        "verified": None, "replaced": False, "complete": True, "author": r["author"], "base": r["base"],
                        "reviewers": revs, "open_findings": open_n, "review_id": rev_map.get((repo, r["number"]), ""),
                        "ci": ci, "ci_failed": ci_failed,
                        "needs_attention": (not revs) or open_n > 0 or ci == "failing"})
    return out


def loop():
    time.sleep(90)
    while True:
        try:
            with PR.pacing.automated():
                sweep()
        except Exception as exc:
            errorlog.report("github", "Merged pull request sweep failed", exc)
        time.sleep(PR.pacing.paced(SECONDS))


def start():
    threading.Thread(target=loop, daemon=True, name="merged").start()
