"""History of every stored review and command result, including reviews that a re-run replaced.

pr_review sets PR to itself when it is loaded (it runs as __main__, so this module cannot import it).
"""
import re
import urllib.parse

import merged

PR = None
MAX_ITEMS = 1500
CACHE = {}
ID_RE = re.compile(r"^(reviews|history|commands)/[\w.-]+/[\w.-]+\.json$")
NAME_RE = {
    "reviews": re.compile(r"^(\d+)-([0-9a-f]{12})(?:-(\w+))?\.json$"),
    "history": re.compile(r"^(\d+)-([0-9a-f]{12})-(\w+)-(\d+)\.json$"),
    "commands": re.compile(r"^(\d+)-([0-9a-f]{12})-(describe|improve|ask)-(\w+?)(?:-(\d+))?\.json$"),
}


def archive(repo, number, sha, model, old):
    """Keep a finished or failed review that is about to be overwritten by a new run of the same model on the same commit."""
    if not old or old.get("state") not in ("done", "failed"):
        return
    folder, stamp = PR.repos.folder(PR.DATA / "history", repo), old.get("finished") or old.get("started") or 0
    millis = int(float(stamp) * 1000) if isinstance(stamp, (int, float)) else 0
    entry = dict(old, model=old.get("model") or model)
    while (path := folder / f"{number}-{sha[:12]}-{model}-{millis}.json").exists():
        if PR.read_json(path) == entry:
            return
        millis += 1
    PR.write_json(path, entry)


def describe(folder, path, data, repos):
    """Item summary for one stored file, or None when its name or repository is not one we know."""
    match, repo = NAME_RE[folder].match(path.name), repos.get(path.parent.name.lower())
    if not match or not repo:
        return None
    number, sha = int(match.group(1)), match.group(2)
    kind = data.get("kind") if folder == "commands" else "review"
    model = (match.group(4) if folder == "commands" else match.group(3)) or data.get("model") or "sonnet"
    posted = data.get("posted") if isinstance(data.get("posted"), dict) else {}
    open_findings = sum(1 for f in (data.get("findings") or ()) if isinstance(f, dict) and f.get("status") in (None, "open", "partial") and not f.get("hold"))
    return {"id": f"{folder}/{path.parent.name}/{path.name}", "type": kind, "repo": repo, "number": number, "sha": sha, "title": data.get("title") or "",
            "model": model, "effort": data.get("effort"), "state": data.get("state") or "done", "finished": data.get("finished"), "started": data.get("started"),
            "posted_url": posted.get("url") or "", "verified": data.get("verified"), "replaced": folder == "history" or (folder == "commands" and bool(match.group(5))),
            "complete": (data.get("coverage") or {}).get("complete", not data.get("truncated")),
            "post_merge": bool(data.get("post_merge")), "open_findings": open_findings}


def when(item):
    return item["finished"] if isinstance(item["finished"], (int, float)) else 0


def index_reviewers(heads, path, item, usable):
    named = heads.setdefault((item["repo"], item["number"], item["sha"]), {})
    if isinstance(item["model"], str) and (NAME_RE["reviews"].match(path.name).group(3) or item["model"] not in named):
        named[item["model"]] = usable


def listing(names=None, unlimited=False):
    """(items, more): the stored items of `names` (the configured repositories by default), newest finished first, cut to MAX_ITEMS after sorting."""
    repos = {r.replace("/", "__").lower(): r for r in (PR.REPOS if names is None else names)}
    cache, items, heads, pr_models, latest_rev = {}, [], {}, {}, {}
    for folder in NAME_RE:
        root = PR.DATA / folder
        for r in repos.values():
            PR.repos.folder(root, r)
        candidates = []
        for path in root.glob("*/*.json") if root.is_dir() else []:
            repo = repos.get(path.parent.name.lower())
            if not repo or not NAME_RE[folder].match(path.name):
                continue
            try:
                stat = path.stat()
            except OSError:
                continue
            candidates.append((stat.st_mtime_ns, stat, path, repo))
        if not unlimited and len(candidates) > MAX_ITEMS * 3:
            candidates.sort(key=lambda x: x[0], reverse=True)
            candidates = candidates[:MAX_ITEMS * 2]
        for _, stat, path, repo in candidates:
            stamp, hit = (stat.st_mtime_ns, stat.st_size, stat.st_ino), CACHE.get(path)
            if hit and hit[0] == stamp and (hit[1] is None or hit[1]["repo"] == repo):
                item, usable = hit[1], hit[2]
            else:
                data = PR.read_json(path)
                item = data and describe(folder, path, data, repos)
                usable = bool(item) and folder == "reviews" and PR.freshness.usable(data)
            cache[path] = (stamp, item or None, usable)
            if item:
                items.append(item)
                if folder == "reviews":
                    index_reviewers(heads, path, item, usable)
                    pr_key = (item["repo"], item["number"])
                    fin = when(item)
                    prev_m = pr_models.setdefault(pr_key, {}).get(item["model"])
                    if prev_m is None or fin >= prev_m[0]:
                        pr_models[pr_key][item["model"]] = (fin, int(item.get("open_findings") or 0))
                    prev_r = latest_rev.get(pr_key)
                    if prev_r is None or fin >= prev_r[0]:
                        latest_rev[pr_key] = (fin, item["id"])
    open_counts = {pr_key: sum(v[1] for v in by_m.values()) for pr_key, by_m in pr_models.items()}
    review_ids = {pr_key: v[1] for pr_key, v in latest_rev.items()}
    items += merged.items(
        set(repos.values()),
        {head: sorted(m for m, ok in named.items() if ok) for head, named in heads.items()},
        open_counts=open_counts,
        latest_reviews=review_ids,
    )
    if names is None:
        CACHE.clear()
    CACHE.update(cache)
    items.sort(key=lambda i: (-when(i), i["id"]))
    titles = {}
    for i in items:
        if i["title"]:
            titles.setdefault((i["repo"], i["number"]), i["title"])
    more = not unlimited and len(items) > MAX_ITEMS
    return [dict(i, title=i["title"] or titles.get((i["repo"], i["number"]), "")) for i in (items[:MAX_ITEMS] if more else items)], more


def scan():
    return listing()[0]


LIST_CACHE = {"key": None, "at": 0.0, "payload": None}
LIST_TTL = 10.0


def list_route(query):
    import time as _time
    rev_dir = PR.DATA / "reviews"
    try:
        dir_sig = tuple((p.name, p.stat().st_mtime_ns) for p in sorted(rev_dir.iterdir())) if rev_dir.is_dir() else ()
    except OSError:
        dir_sig = ()
    key = (tuple(PR.REPOS), str(PR.DATA), MAX_ITEMS, dir_sig)
    now = _time.time()
    if LIST_CACHE["key"] == key and LIST_CACHE["payload"] is not None and now - LIST_CACHE["at"] < LIST_TTL:
        return 200, LIST_CACHE["payload"]
    items, more = listing()
    payload = {"items": items, "repos": list(PR.REPOS), "truncated": more}
    LIST_CACHE.update(key=key, at=_time.time(), payload=payload)
    return 200, payload


def item_route(query):
    ident = urllib.parse.parse_qs(query).get("id", [""])[0]
    if not ID_RE.match(ident) or ".." in ident:
        return 400, {"error": "bad request"}
    path = PR.DATA / ident
    data = PR.read_json(path)
    item = data and describe(ident.split("/", 1)[0], path, data, {r.replace("/", "__").lower(): r for r in PR.REPOS})
    if not item:
        return 404, {"error": "not found"}
    return 200, dict(item, text=data.get("text") or "", error=PR.scrub_error_fields(data).get("error"), question=data.get("question"), coverage=data.get("coverage"),
                     repo_access=data.get("repo_access"), draft=data.get("draft"), truncated=data.get("truncated"),
                     suggestions=data.get("suggestions") or [])


def low_findings(names=None, include_closed=False):
    """Aggregate low-severity findings across all stored finding files for the Master Tracker Low Issue Board."""
    repos = {r.replace("/", "__").lower(): r for r in (PR.REPOS if names is None else names)}
    root = PR.DATA / "findings"
    open_prs = {(p["repo"], p["number"]): p for p in (getattr(PR, "PRS", None) or ()) if isinstance(p, dict)}
    merged_by_repo = merged.load() if hasattr(merged, "load") else {}
    merged_prs = {(repo, r["number"]): r for repo, rows in merged_by_repo.items() for r in rows if isinstance(r, dict)}
    items = []
    counts = {"open": 0, "resolved": 0, "dismissed": 0}
    if root.is_dir():
        for repo_dir in sorted(root.iterdir()):
            repo = repos.get(repo_dir.name.lower())
            if not repo or not repo_dir.is_dir():
                continue
            for path in sorted(repo_dir.glob("*.json")):
                m = re.fullmatch(r"(\d+)-(\w+)\.json", path.name)
                if not m:
                    continue
                number, model = int(m.group(1)), m.group(2)
                data = PR.read_json(path)
                if not data or not isinstance(data.get("findings"), list):
                    continue
                op = open_prs.get((repo, number))
                mp = merged_prs.get((repo, number))
                pr_state = "open" if op else ("merged" if mp else "closed")
                pr_title = (op or mp or {}).get("title") or ""
                pr_url = (op or mp or {}).get("url") or f"https://github.com/{repo}/pull/{number}"
                for f in data["findings"]:
                    if not isinstance(f, dict) or f.get("severity") != "low" or f.get("hold"):
                        continue
                    status = str(f.get("status") or "open")
                    if status in ("open", "partial"):
                        counts["open"] += 1
                    elif status == "resolved":
                        counts["resolved"] += 1
                    elif status == "dismissed":
                        counts["dismissed"] += 1
                    if not include_closed and status not in ("open", "partial"):
                        continue
                    hist = f.get("history") or []
                    at = hist[-1].get("at") if hist and isinstance(hist[-1], dict) else 0
                    items.append({
                        "repo": repo, "number": number, "model": model, "id": f.get("id") or "",
                        "status": status, "kind": f.get("kind") or "other",
                        "path": f.get("path") or "", "line": f.get("line"),
                        "title": f.get("title") or "", "raised": f.get("raised") or "",
                        "at": at or 0, "pr_state": pr_state, "pr_title": pr_title, "pr_url": pr_url,
                    })
    items.sort(key=lambda x: (-int(x.get("at") or 0), x["repo"], -x["number"], x["id"]))
    return {"items": items[:MAX_ITEMS], "counts": counts, "repos": list(PR.REPOS)}


def low_findings_route(query):
    params = urllib.parse.parse_qs(query)
    include_closed = params.get("all", ["0"])[0] in ("1", "true", "yes")
    return 200, low_findings(include_closed=include_closed)


ROUTES = {"/review/api/history": list_route, "/review/api/history/item": item_route, "/review/api/low-findings": low_findings_route}
