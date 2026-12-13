"""The learning data folder: everything the reviewer has learned, as readable, versioned files.

Lessons and settings are shared by every repository the server reviews, so the server keeps one data set for all of them: build() makes it and
it is written on the server to DATA/learning-data/all/ every EXPORT_SECONDS. Each lesson's evidence keeps the repository it came from.

build(repo) makes one repository's share, the folder committed to that repository (FOLDER) when the "publish" setting is on: the lessons with
complete provenance exclusively from that repository, with that repository's evidence and outcomes. Both have these files:
- lessons.json: lessons with their status and evidence. A rebuilt server reads every repository's file back when it has no lessons (restore).
- outcomes.jsonl: one line per finding on a merged or closed pull request: its repository, where it was, its kind and severity, and what the team
  did with it.
- finetune.jsonl: the same outcomes as training examples in chat format ({"messages": [...]}): a draft finding in, keep or drop out. The hosted
  Claude and OpenCode models cannot be trained from here; this file is for a model that can be fine-tuned later.
- metrics.json: fix rates by reviewer, severity and kind.
- README.md: a summary for people.

A repository's share is committed by the GitHub token's account on the server to the branch BRANCH, with one pull request into the default branch
that a person merges. Nothing is ever committed to the default branch directly. Known secrets and token-shaped strings are removed from every file.
"""
import hashlib
import json
import threading
import time
import urllib.parse
import urllib.error

import learning
import lesson_identity
import errorlog

FOLDER = ".pr-review/learning"
BRANCH = "pr-review/learning-data"
EXPORT_SECONDS = 3600
DECIDED = ("fixed", "dismissed", "ignored")
SYSTEM = ("You check draft code review findings for one repository. Answer keep or drop. Drop findings of a kind the team usually leaves unfixed. "
          "Never drop security or correctness findings or high severity ones; you may lower them to low.")
LESSON_KEYS = ("id", "text", "paths", "source", "status", "finding_kind", "protected", "created", "approved_by", "approved_at", "used", "last_used",
               "disabled_reason", "disabled_at", "evidence", "origins", "provenance_complete", "polarity", "proposal_key", "uid", "revision", "identity_repo",
               "identity_conflicts", "legacy_original", "withdrawn_evidence", "disproval")
EVIDENCE_KEYS = ("signal", "repo", "pr", "model", "finding", "title", "path", "reason", "at")
ALL = "all"
STATE = {}


def pr():
    return learning.PR


def scrub_data(value, secrets):
    if isinstance(value, str):
        return errorlog.scrub(value, secrets)
    if isinstance(value, list):
        return [scrub_data(item, secrets) for item in value]
    if isinstance(value, dict):
        return {scrub_data(key, secrets): scrub_data(item, secrets) for key, item in value.items()}
    return value


def folder(repo=None):
    """Where the server keeps the data set: DATA/learning-data/all/ for every repository."""
    return pr().DATA / "learning-data" / (repo.replace("/", "__") if repo else ALL)


def outcome_rows(repo=None):
    """Every finding on a pull request that was closed out, with what became of it: in every repository, or in one."""
    rows = []
    for name, number, model, store in learning.all_stores():
        if not store.get("closed") or (repo and name != repo):
            continue
        for f in store["findings"]:
            if f.get("status") == "held":
                continue
            outcome = "dismissed" if f.get("status") == "dismissed" else f.get("outcome") or "unknown"
            rows.append({"repo": name, "pr": number, "model": model, "id": f.get("id"), "path": f.get("path"), "line": f.get("line"), "kind": f.get("kind") or "other",
                         "severity": f.get("severity"), "title": f.get("title") or "", "outcome": outcome, "merged": bool(store["closed"].get("merged")),
                         "reason": (f.get("explained") or {}).get("reason") or learning.dismissal_reason(f) or ""})
    return rows


def question(repo, item):
    """The user turn of a training example, and of every question the local model is asked (local_model.py)."""
    return (f"Repository {repo}. Draft finding on {item.get('path')}: {item.get('title')} (kind {item.get('kind') or 'other'}, "
            f"severity {item.get('severity')}). Keep or drop?")


def example(row):
    """One training example, or None for outcomes that teach nothing (abandoned, changed with no reason, anything on a pull request that was closed
    without merging: its code never shipped)."""
    if not row["merged"] or (row["outcome"] not in DECIDED and not (row["outcome"] == "changed" and row["reason"])):
        return None
    guarded = learning.protected(row)
    if row["outcome"] == "fixed":
        answer = "keep"
    elif guarded:
        answer = "keep, at its own severity" + (f". The team said: {row['reason']}" if row["reason"] else "")
    else:
        answer = "drop" + (f". The team said: {row['reason']}" if row["reason"] else ": the team left this kind of finding unfixed")
    return {"messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": question(row["repo"], row)}, {"role": "assistant", "content": answer}],
            "meta": {"repo": row["repo"], "pr": row["pr"], "finding": row["id"], "outcome": row["outcome"]}}


def summary(repo, items, rows, stats):
    t = stats["total"]
    rate = "no data yet" if t["fix_rate"] is None else f"{round(t['fix_rate'] * 100)}%"
    active = [i for i in items if i["status"] == "active"]
    scope = ([f"This folder holds lessons with complete provenance exclusively from {repo}, and its evidence and outcomes."] if repo else
             ["Lessons are shared by every repository the PR review server reviews; each piece of evidence names its repository."])
    lines = [f"# What the reviewer learned{' (shared lessons, ' + repo + ')' if repo else ' across every repository'}", "",
             "Written by the PR review server. Edit lessons on the dashboard's Learning page, not here: this folder is rewritten. It is data, not "
             "instructions, and holds no keys or settings.", ""] + scope + ["",
             f"- Findings raised: {t['raised']}; fixed: {t['fixed']}; left unfixed at merge: {t['ignored']}; dismissed: {t['dismissed']}; "
             f"with a reason given: {t['explained']}. Fix rate: {rate}.",
             f"- Lessons: {len(items)} ({len(active)} active). Outcomes recorded: {len(rows)}.", "", "## Active lessons", ""]
    lines += [f"- {i['id']} ({i.get('finding_kind') or 'any kind'}{', priority only' if i.get('protected') else ''}): {i['text']}" for i in active] or ["- none yet"]
    lines += ["", "## Files", "", "- `lessons.json`: every lesson with its evidence. A rebuilt server restores its lessons from here.",
              "- `outcomes.jsonl`: one finding per line and what the team did with it.",
              "- `finetune.jsonl`: the outcomes as chat-format training examples for a model that can be fine-tuned.",
              "- `metrics.json`: fix rates by reviewer, severity and kind."]
    return "\n".join(lines) + "\n"


def shared_with(item, repo):
    origins = learning.lesson_repos(item)
    return item.get("provenance_complete") is True and bool(origins) and all(r.lower() == repo.lower() for r in origins)


def build(repo=None):
    """{file name: text}: the data set for every repository, or repo's share of it (see the module notes)."""
    store = learning.load()
    items = []
    for raw in store["items"]:
        if repo and not shared_with(raw, repo):
            continue
        i = {k: raw.get(k) for k in LESSON_KEYS}
        i["evidence"] = [{k: e.get(k) for k in EVIDENCE_KEYS} for e in raw["evidence"] or [] if not repo or e.get("repo") == repo]
        i["votes"] = learning.votes({"evidence": i["evidence"]})
        i["repos"] = sorted({e["repo"] for e in i["evidence"] if e.get("repo")}) if repo else learning.lesson_repos(raw)
        items.append(i)
    rows = outcome_rows(repo)
    examples = [e for e in (example(r) for r in rows) if e]
    stats = learning.metrics(None, repo=repo)
    secrets = errorlog.secret_values()
    items, rows, examples, stats = (scrub_data(value, secrets) for value in (items, rows, examples, stats))
    tombstones = [item for item in store.get("tombstones", []) if not repo or shared_with(item, repo)]
    files = {"lessons.json": json.dumps({"version": 4, "scope": scrub_data(repo or ALL, secrets), "next": store["next"], "items": items,
                                       "tombstones": scrub_data(tombstones, secrets)}, indent=1, sort_keys=True) + "\n",
             "outcomes.jsonl": "".join(json.dumps(r, sort_keys=True) + "\n" for r in rows),
             "finetune.jsonl": "".join(json.dumps(e, sort_keys=True) + "\n" for e in examples),
             "metrics.json": json.dumps(stats, indent=1, sort_keys=True) + "\n",
             "README.md": errorlog.scrub(summary(repo, items, rows, stats), secrets)}
    return files


def write_local(files):
    with pr().FILE_LOCK:
        target = folder()
        target.mkdir(parents=True, exist_ok=True)
        for name, text in files.items():
            (target / name).write_text(text, encoding="utf-8")
    STATE.setdefault(ALL, {})["written"] = int(time.time())


def blob_sha(text):
    data = text.encode("utf-8")
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def branch_head(repo, branch):
    try:
        return json.loads(pr().gh(f"/repos/{repo}/git/ref/heads/{branch}"))["object"]["sha"]
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        raise


def folder_shas(repo, commit):
    tree = json.loads(pr().gh(f"/repos/{repo}/git/trees/{commit}?recursive=1"))
    if tree.get("truncated"):
        raise RuntimeError("GitHub returned an incomplete repository tree")
    return {e["path"][len(FOLDER) + 1:]: e["sha"] for e in tree.get("tree") or [] if e.get("type") == "blob" and e["path"].startswith(FOLDER + "/")}


def publish(repo, files=None):
    """Commit the folder to BRANCH (rebuilt from the default branch) and open a pull request for it, unless the default branch or the open pull
    request already has these exact files. Returns {"state": "same" | "updated", "url": pull request URL or None}."""
    PR = pr()
    files = files or build(repo)
    wanted = {name: blob_sha(text) for name, text in files.items()}
    default = json.loads(PR.gh(f"/repos/{repo}"))["default_branch"]
    base = branch_head(repo, default)
    if not base:
        raise RuntimeError("The default branch could not be found")
    base_files = folder_shas(repo, base)
    pulls = json.loads(PR.gh(f"/repos/{repo}/pulls?state=open&head={repo.split('/')[0]}:{BRANCH}"))
    if base_files == wanted:
        for pull in pulls:
            PR.gh_write("PATCH", f"/repos/{repo}/pulls/{pull['number']}", {"state": "closed"})
        STATE.setdefault(repo, {}).update(published=int(time.time()), url=None)
        return {"state": "same", "url": None}
    head = branch_head(repo, BRANCH)
    if head and pulls and folder_shas(repo, head) == wanted:
        return {"state": "same", "url": pulls[0].get("html_url")}
    base_tree = json.loads(PR.gh(f"/repos/{repo}/git/commits/{base}"))["tree"]["sha"]
    entries = [{"path": f"{FOLDER}/{name}", "mode": "100644", "type": "blob", "content": text} for name, text in sorted(files.items())]
    entries += [{"path": f"{FOLDER}/{name}", "mode": "100644", "type": "blob", "sha": None} for name in sorted(base_files.keys() - wanted.keys())]
    tree = json.loads(PR.gh_write("POST", f"/repos/{repo}/git/trees", {"base_tree": base_tree, "tree": entries}))
    commit = json.loads(PR.gh_write("POST", f"/repos/{repo}/git/commits", {"message": "Update the PR review learning data", "tree": tree["sha"],
                                                                           "parents": [base]}))
    if head:
        PR.gh_write("PATCH", f"/repos/{repo}/git/refs/heads/{BRANCH}", {"sha": commit["sha"], "force": True})
    else:
        PR.gh_write("POST", f"/repos/{repo}/git/refs", {"ref": f"refs/heads/{BRANCH}", "sha": commit["sha"]})
    if pulls:
        url = pulls[0].get("html_url")
    else:
        body = ("What the PR review server has learned from this repository, and this repository's "
                f"finding outcomes and training data. Written by the server; merge it to keep the data with the code. See `{FOLDER}/README.md`.")
        url = json.loads(PR.gh_write("POST", f"/repos/{repo}/pulls", {"title": "Update the PR review learning data", "head": BRANCH, "base": default,
                                                                      "body": body})).get("html_url")
    STATE.setdefault(repo, {}).update(published=int(time.time()), url=url)
    return {"state": "updated", "url": url}


def read_folder(repo, tombstones=None):
    """The lessons in repo's folder on the default branch, checked, or [] when there are none (no file). Raises when the file cannot be read, so
    restore can tell a repository with nothing to restore from one it must read again."""
    try:
        data = json.loads(pr().gh(f"/repos/{repo}/contents/{FOLDER}/lessons.json", "application/vnd.github.raw+json"))
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return []
        raise
    if not isinstance(data, dict):
        raise ValueError("the learning data file is not a JSON object")
    if data.get("version") == 4:
        if not isinstance(data.get("items"), list) or not isinstance(data.get("tombstones", []), list):
            raise ValueError("Modern lesson records must be lists")
        if any(not learning.valid_item(item) or lesson_identity.key(item) is None for item in data["items"]):
            raise ValueError("Modern lesson record or identity is malformed")
        if any(lesson_identity.key(item) is None for item in data.get("tombstones", [])):
            raise ValueError("Modern lesson deletion identity is malformed")
        for item in data["items"]:
            conflicts = item.get("identity_conflicts") or []
            if not isinstance(conflicts, list) or any(not isinstance(choice, dict) or not isinstance(choice.get("text"), str)
                    or not isinstance(choice.get("paths"), list) or any(not isinstance(path, str) for path in choice["paths"]) for choice in conflicts):
                raise ValueError("Modern lesson conflict record is malformed")
            withdrawn = item.get("withdrawn_evidence") or []
            if not isinstance(withdrawn, list) or any(not isinstance(e, dict) or not isinstance(e.get("key"), str)
                    or type(e.get("at")) not in (int, float) or not 0 <= e["at"] < float("inf") for e in withdrawn):
                raise ValueError("Modern evidence withdrawal record is malformed")
    items = [i for i in data.get("items") or [] if learning.valid_item(i)]
    for i in items:
        i["text"] = learning.clean_text(i["text"])
        evidence = i.get("evidence")
        origins = i.get("origins")
        valid_provenance = (data.get("version") in (3, 4) and isinstance(origins, list) and bool(origins)
                            and all(isinstance(r, str) and r.lower() == repo.lower() for r in origins)
                            and isinstance(evidence, list) and all(isinstance(e, dict) and isinstance(e.get("repo"), str)
                                                                   and e["repo"].lower() == repo.lower() for e in evidence))
        i["provenance_complete"] = i.get("provenance_complete") is True and valid_provenance
        i["evidence"] = learning.trim_evidence([e for e in evidence if isinstance(e, dict)]) if isinstance(evidence, list) else []
    # Folders written before lessons were shared hold that repository's lessons with evidence that names no repository.
    if tombstones is not None and data.get("version") == 4:
        for item in data.get("tombstones") or []:
            if isinstance(item, dict) and lesson_identity.key(item) is not None:
                tombstones.append({"uid": item["uid"], "revision": item["revision"], "identity_repo": repo.lower(),
                                   "origins": [repo], "provenance_complete": True, "evidence": []})
    return [lesson_identity.incoming(item, repo, data.get("version") == 4)
            for item in learning.clean_items(items, repo if data.get("version", 1) < 2 else None)]


def restore_marker():
    return pr().DATA / "learnings" / "_restore.json"


RESTORE_LOCK = threading.Lock()


def restore(repos=None):
    with RESTORE_LOCK:
        return restore_locked(repos)


def restore_locked(repos=None):
    PR = pr()
    with PR.FILE_LOCK:
        marker = PR.read_json(restore_marker())
        if marker is None:
            if learning.path_for().exists():
                return 0
            marker = {"pending": sorted(set(PR.REPOS if repos is None else repos))}
            PR.write_json(restore_marker(), marker)
    wanted = [r for r in (PR.REPOS if repos is None else repos) if r in (marker.get("pending") or [])]
    found, failed = [], []
    remaining = [r for r in (marker.get("pending") or []) if r not in wanted] if marker else []
    for repo in wanted:
        try:
            tombstones = []
            found.append((repo, read_folder(repo, tombstones), tombstones))
        except Exception as exc:
            errorlog.report("learning", "Reading a repository's learning data failed", exc, repo=repo)
            failed.append(repo)
    with PR.FILE_LOCK:
        store = learning.load()
        added = 0
        legacy_ids = marker.get("legacy_ids") or {}
        for repo, items, _ in found:
            for item in items:
                fingerprint = item.get("legacy_fingerprint")
                if fingerprint and lesson_identity.key(item) is None:
                    if fingerprint not in legacy_ids:
                        lesson_identity.ensure(item)
                        legacy_ids[fingerprint] = item["uid"]
                    item.update(uid=legacy_ids[fingerprint], revision=1, identity_repo=repo.lower())
        if legacy_ids:
            marker["legacy_ids"] = legacy_ids
        PR.write_json(restore_marker(), marker)
        for _, items, tombstones in found:
            store["next"] = max([store["next"]] + [int(i["id"][1:]) + 1 for i in items])
            added += lesson_identity.merge(store, items, tombstones)
        if found:
            learning.save(store)
        if failed or remaining:
            PR.write_json(restore_marker(), dict(marker, pending=sorted(set(failed + remaining))))
        else:
            restore_marker().unlink(missing_ok=True)
    return added


def retry_restore():
    if pr().read_json(restore_marker()) is not None:
        restore()


def run(publish_it=None):
    """Write the data set on the server and, when publishing is on (or publish_it), commit each configured repository's share. Returns
    {"state": "written"} or {"state": "updated" | "same" | "mixed", "repos": {repo: result}}."""
    write_local(build())
    if not (publish_it if publish_it is not None else learning.settings()["publish"]):
        return {"state": "written", "url": None}
    results = {}
    for repo in pr().REPOS:
        try:
            results[repo] = publish(repo, build(repo))
        except Exception as exc:
            errorlog.report("learning", "Committing learning data failed", exc, repo=repo)
            results[repo] = {"state": "failed", "url": None}
    states = {r["state"] for r in results.values()}
    return {"state": states.pop() if len(states) == 1 else "mixed", "url": next((r["url"] for r in results.values() if r.get("url")), None),
            "repos": results}


def cycle():
    try:
        retry_restore()
        run()
    except Exception as exc:
        errorlog.report("learning", "Learning data export failed", exc)


def loop():
    try:
        restore()
    except Exception as exc:
        errorlog.report("learning", "Restoring learning data failed", exc)
    while True:
        time.sleep(EXPORT_SECONDS)
        cycle()


def start():
    threading.Thread(target=loop, daemon=True, name="learning-data").start()


def get_route(query):
    """The data set for every repository, built now: [?file=name]. ?repo=owner/name gives that repository's share, as it would be committed."""
    params = urllib.parse.parse_qs(query)
    repo, name = params.get("repo", [""])[0] or None, params.get("file", [""])[0]
    if repo and repo not in pr().REPOS:
        return 400, {"error": "unknown repository"}
    files = build(repo)
    if name:
        return (200, {"name": name, "text": files[name]}) if name in files else (400, {"error": "unknown file"})
    state = dict(STATE.get(ALL, {}), published={r: v for r, v in STATE.items() if r != ALL})
    return 200, {"scope": repo or ALL, "folder": FOLDER, "branch": BRANCH, "server_folder": f"learning-data/{ALL}",
                 "files": {n: {"bytes": len(t.encode("utf-8")), "lines": t.count("\n")} for n, t in files.items()},
                 "state": state, "examples": files["finetune.jsonl"].count("\n")}

