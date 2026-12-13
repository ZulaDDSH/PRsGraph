"""Closing out pull requests: what became of each finding once its pull request merged or closed. This is the automatic signal that lessons are
learned from, so nobody has to dismiss anything.

Every SWEEP_SECONDS, for each findings store whose pull request is no longer open and has not been closed out yet:
- merged: a finding a later review saw fixed is "fixed"; a dismissed one stays "dismissed"; an open or partly fixed one is "ignored" when the code
  at its line did not change between the commit it was raised on and the merged head (GitHub's compare diff, CONTEXT lines either side), and
  "changed" when it did (the code moved, but no review re-checked it, so it counts neither way). Unknown (compare failed) counts as "changed".
- closed without merging: every finding but a dismissed one is "abandoned" (code that never shipped) and teaches nothing; the dismissals stay as the
  team made them while the pull request was open.
A pull request reopened after its close-out gets a new lifecycle: the next sweep takes back the signals of the old close-out and clears it.
Thumbs up and down on the reviewer's summary comment are kept with the store for the metrics. Ignored and dismissed findings vote for lessons and
fixed ones count against them (learning.record_signal). A finding someone gave a reason for (blocking.py) and that merged unfixed is "explained":
it counts double, and its reason is kept.

An advisory finding (findings.advisory: low or docs, not security) still open when its pull request merged ("ignored" or "changed", not
dismissed) is listed in ONE tracker issue (TRACKER_TITLE in ADVISORY_REPO), a checklist grouped by pull request that sits on the "Low advisory
findings" project (ADVISORY_PROJECT; it or ADVISORY_REPO empty turns this off), only from repositories of ADVISORY_REPO's owner. DATA/advisory.json keeps the listed findings and the tracker; the issue body is
rewritten only when the list changed, and boxes people ticked stay ticked. A failure here never touches the close-out.

Not read: whether a GitHub review thread was resolved (the REST API does not expose it) and replies to inline comments.
"""
import hashlib
import json
import datetime
import os
import re
import threading
import time
import urllib.error

import learning
import blocking
from comment_format import sanitize_comment, slot_marker
import errorlog

SWEEP_SECONDS = 600
EXPLANATION_CHECK_LIMIT = 20
COMPARE_FILES_MAX = 300
CONTEXT = 3
DEFAULT_ADVISORY_REPO = "example-org/example-repo"
ADVISORY_PROJECT = os.environ.get("ADVISORY_PROJECT", "").strip()
ADVISORY_REPO = os.environ.get("ADVISORY_REPO", "").strip() or DEFAULT_ADVISORY_REPO
TRACKER_TITLE = "Low advisory findings tracker"
ADVISORY_LABEL = "advisory"
TRACKER_MAX = 60000
TICKED_RE = re.compile(r"^- \[[xX]\] .*<!-- k:(\S+) -->\s*$", re.M)
ADVISORY_ADD = "mutation($project: ID!, $content: ID!) { addProjectV2ItemById(input: {projectId: $project, contentId: $content}) { item { id } } }"
HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+\d+(?:,\d+)? @@", re.M)


def pr():
    return learning.PR


def anchor_changed(repo, finding, head, cache):
    """True when the merged head changed the code near the finding, False when it did not, None when GitHub could not say (no commit to compare
    from, a failed compare, or a compare that may have left the finding's file out)."""
    raised, path, line = finding.get("raised"), finding.get("path"), finding.get("line")
    if not raised or not head:
        return None
    if raised == head:
        return False
    if raised not in cache:
        try:
            comparison = json.loads(pr().gh(f"/repos/{repo}/compare/{raised}...{head}"))
            if comparison.get("status") in ("behind", "diverged"):
                cache[raised] = None
                return None
            listed = comparison.get("files") or []
            files = {}
            for f in listed:
                files[f.get("filename")] = f.get("patch")
                if f.get("previous_filename"):
                    files[f["previous_filename"]] = f.get("patch")
            cache[raised] = files
            cache[("partial", raised)] = len(listed) >= COMPARE_FILES_MAX
        except Exception as exc:
            errorlog.report("github", "Comparing commits for outcomes failed", exc, repo=repo)
            cache[raised] = None
    files = cache[raised]
    if files is None:
        return None
    if path not in files:
        return None if cache.get(("partial", raised)) else False
    patch = files[path]
    if not line or not patch:
        return True
    for match in HUNK_RE.finditer(patch):
        start, length = int(match.group(1)), int(match.group(2) or 1)
        if start - CONTEXT <= line <= start + max(length, 1) + CONTEXT:
            return True
    return False


def comment_reactions(repo, number, models):
    """{model: {"up": n, "down": n}}: the thumbs on every review comment the bot account posted for each reviewer (all pages, all reviews of the
    pull request added up). Raises when GitHub cannot be read, so a close-out is retried instead of recording zero."""
    out = {model: {"up": 0, "down": 0} for model in models}
    for c in pr().gh_pages(f"/repos/{repo}/issues/{number}/comments"):
        if not isinstance(c, dict) or not pr().is_mine((c.get("user") or {}).get("login")):
            continue
        reactions = c.get("reactions") or {}
        for model in models:
            if str(c.get("body") or "").startswith(slot_marker(model)):
                out[model]["up"] += int(reactions.get("+1") or 0)
                out[model]["down"] += int(reactions.get("-1") or 0)
    return out


def outcome_of(repo, finding, merged, head, cache):
    status = finding.get("status")
    if learning.findings.is_held(finding):
        return "held"
    if status == "dismissed":
        return "dismissed"
    if not merged:
        return "abandoned"
    if status == "resolved":
        return "fixed"
    return "ignored" if anchor_changed(repo, finding, head, cache) is False else "changed"


def teaches(finding):
    return finding.get("outcome") in ("fixed", "ignored") or (finding.get("outcome") == "changed" and bool(finding.get("explained")))


def record_outcomes(repo, number, model, found):
    for f in found:
        if f["outcome"] == "fixed":
            learning.record_signal(repo, number, model, f, "fixed")
        elif f.get("explained"):
            learning.record_signal(repo, number, model, f, "explained", f["explained"].get("by", ""), f["explained"].get("reason", ""))
        else:
            learning.record_signal(repo, number, model, f, "ignored")


def close_out(repo, number, models, at=None):
    """Record the outcome of every finding on one closed pull request, for each reviewer, then feed the signals to the lessons. The store is saved
    with its signals marked pending and the mark is cleared only after they were recorded, so a failure between the two is finished by the next call
    (recording a signal twice changes nothing)."""
    PR = pr()
    with PR.FILE_LOCK:
        snapshots = {model: learning.findings.load(repo, number, model) for model in models}
    meta = json.loads(PR.gh(f"/repos/{repo}/pulls/{number}"))
    if meta.get("state") == "open":
        for model, snapshot in snapshots.items():
            reopen(repo, number, model, snapshot)
        return
    merged, head, closed_at = meta.get("merged_at"), (meta.get("head") or {}).get("sha"), meta.get("closed_at")
    if (meta.get("state") != "closed" or "merged_at" not in meta or not isinstance(head, str) or not head
            or not isinstance(closed_at, str) or not closed_at or (merged is not None and not isinstance(merged, str))):
        raise RuntimeError("Pull request closure identity could not be read; close-out will retry")
    for stamp in (closed_at, merged):
        if stamp is None:
            continue
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", stamp):
            raise RuntimeError("Pull request closure timestamp is malformed; close-out will retry")
        try:
            datetime.datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ")
        except ValueError as exc:
            raise RuntimeError("Pull request closure timestamp is malformed; close-out will retry") from exc
    merged = bool(merged)
    for model, snapshot in snapshots.items():
        with PR.FILE_LOCK:
            if learning.findings.load(repo, number, model) != snapshot:
                raise RuntimeError("Findings changed while reading closure identity; close-out will retry")
            closed = snapshot.get("closed")
            if closed and (closed.get("closed_at"), closed.get("merged"), closed.get("head")) != (closed_at, merged, head):
                reopen(repo, number, model, snapshot)
    sources = {}
    if not blocking.reconcile(repo, number, sources):
        raise RuntimeError("Finding explanation sources could not be verified; close-out will retry")
    with PR.FILE_LOCK:
        fresh = [m for m in models if not learning.findings.load(repo, number, m).get("closed")]
    reactions, cache = comment_reactions(repo, number, fresh) if fresh else {}, {}
    for model in fresh:
        before = learning.findings.load(repo, number, model)
        outcomes = {f["id"]: outcome_of(repo, f, merged, head, cache) for f in before["findings"]}
        with PR.FILE_LOCK:
            store = learning.findings.load(repo, number, model)
            if store.get("closed"):
                continue
            if store != before or blocking.explanation_state(repo, number) != sources:
                raise RuntimeError("Findings changed during close-out; retry with the current decisions")
            for f in store["findings"]:
                f["outcome"] = outcomes[f["id"]]
            store["closed"] = {"merged": merged, "head": head, "closed_at": closed_at, "at": int(at or time.time()), "reactions": reactions.get(model, {"up": 0, "down": 0}),
                               "signals": "pending"}
            learning.findings.save(repo, number, model, store)
    for model in models:
        with PR.FILE_LOCK:
            store = learning.findings.load(repo, number, model)
            if not store.get("closed"):
                continue
            if blocking.explanation_state(repo, number) != sources:
                raise RuntimeError("Finding explanations changed before learning; close-out will retry")
            if store["closed"].get("signals") == "pending":
                for fid in store["closed"].get("explanations_withdrawn") or []:
                    learning.undo_signals(repo, number, model, ("explained",), fid)
                record_outcomes(repo, number, model, [dict(f) for f in store["findings"] if teaches(f)])
            store = learning.findings.load(repo, number, model)
            store["closed"] = dict(store["closed"], signals="done", explanations_checked=int(time.time()))
            store["closed"].pop("explanations_withdrawn", None)
            learning.findings.save(repo, number, model, store)


def is_advisory(finding):
    return learning.findings.advisory(finding) and finding.get("outcome") in ("ignored", "changed") and finding.get("status") != "dismissed"


def advisory_record():
    """DATA/advisory.json: {"items": {"repo#number:model:id": finding details}, "tracker": {"number", "node_id", "project" (the project id it was added to), "digest"}}. A record that
    exists but cannot be read raises instead of looking empty, so a damaged file never wipes the tracker."""
    path = pr().DATA / "advisory.json"
    if not path.exists():
        return {"items": {}}
    data = pr().read_json(path)
    if data is None or not isinstance(data.get("items"), dict):
        raise RuntimeError("The advisory record cannot be read; the advisory tracker is paused")
    return data


def collect_advisories(repo, stores, items):
    """Add or refresh in `items` the advisory findings of merged pull requests (stores: [(number, model, store)]), not the repeats of another
    reviewer's finding. Only reads local stores."""
    repeated = {n: learning.findings.repeats({m: s for k, m, s in stores if k == n}) for n in {n for n, _, _ in stores}}
    for number, model, store in stores:
        if not (store.get("closed") or {}).get("merged"):
            continue
        for f in store["findings"]:
            if is_advisory(f) and (model, f["id"]) not in repeated[number]:
                items[f"{repo}#{number}:{model}:{f['id']}"] = {
                    "repo": repo, "number": number, "model": model, "id": f["id"], "path": f.get("path"), "line": f.get("line"),
                    "severity": str(f.get("severity")).lower(), "kind": f.get("kind") or "other",
                    "title": sanitize_comment(str(f.get("title") or "")).replace("\n", " ")[:150]}


def finding_order(row):
    digits = row[1]["id"].lstrip("F")
    return int(digits) if digits.isdigit() else 0


def tracker_text(items, ticked):
    """The tracker issue body: a checklist grouped by pull request, newest first, each line keyed by a hidden marker so ticks survive a rewrite."""
    groups = {}
    for key, it in items.items():
        if it.get("title") is not None:
            groups.setdefault((it["repo"], it["number"]), []).append((key, it))
    out = ["Low and documentation findings that were still open when their pull request merged. They never block merging. The review server",
           "keeps this list up to date: tick an item when it is fixed.", ""]
    hidden = 0
    for (repo, number), rows in sorted(groups.items(), key=lambda g: (g[0][1], g[0][0]), reverse=True):
        part = [f"### {repo}#{number}"]
        for key, it in sorted(rows, key=finding_order):
            where = f"{it['path']}:{it['line']}" if it.get("line") else str(it.get("path"))
            part.append(f"- [{'x' if key in ticked else ' '}] {it['id']} ({it['severity']}, {it['kind']}) {it['title']} \u2014 `{where}` <!-- k:{key} -->")
        if sum(len(x) + 1 for x in out + part) > TRACKER_MAX:
            hidden += len(rows)
            continue
        out += part + [""]
    if hidden:
        out.append(f"{hidden} older items are not shown: the issue is full.")
    return "\n".join(out)


def tracker_body(number):
    return json.loads(pr().gh(f"/repos/{ADVISORY_REPO}/issues/{number}")).get("body") or ""


_PROJECT_SCOPE_WARNED = False


def advisory_project(node_id):
    global _PROJECT_SCOPE_WARNED
    out = json.loads(pr().gh_write("POST", "/graphql", {"query": ADVISORY_ADD, "variables": {"project": ADVISORY_PROJECT, "content": node_id}},
                                   repo=ADVISORY_REPO))
    errors = out.get("errors") or []
    if any(isinstance(e, dict) and e.get("type") in ("INSUFFICIENT_SCOPES", "FORBIDDEN") for e in errors):
        if not _PROJECT_SCOPE_WARNED:
            _PROJECT_SCOPE_WARNED = True
            errorlog.warn("github", "GitHub token lacks project scope for the advisory tracker; skipping project add",
                          message=str(errors)[:200], repo=ADVISORY_REPO)
        return False
    if errors or not (((out.get("data") or {}).get("addProjectV2ItemById") or {}).get("item") or {}).get("id"):
        raise RuntimeError("GitHub did not add the issue to the project: " + str(errors)[:200])
    return True


def sync_tracker(record):
    """Create the tracker issue once, rewrite its body when the listed findings changed (keeping ticked boxes), and put it on the project once."""
    def save():
        pr().write_json(pr().DATA / "advisory.json", record)
    owner = ADVISORY_REPO.partition("/")[0].lower() + "/"
    items = {k: it for k, it in record["items"].items() if str(it.get("repo")).lower().startswith(owner)}
    tracker = record.get("tracker") or {}
    if str(tracker.get("repo") or DEFAULT_ADVISORY_REPO).lower() != ADVISORY_REPO.lower():
        tracker = {}
    if not tracker.get("number") and not any(it.get("title") is not None for it in items.values()):
        return
    digest = hashlib.sha256(json.dumps(items, sort_keys=True).encode()).hexdigest()
    if not tracker.get("number"):
        payload = {"title": TRACKER_TITLE, "body": tracker_text(items, set()), "labels": [ADVISORY_LABEL]}
        try:
            out = json.loads(pr().gh_write("POST", f"/repos/{ADVISORY_REPO}/issues", payload, repo=ADVISORY_REPO))
        except urllib.error.HTTPError as exc:
            if exc.code != 422:
                raise
            out = json.loads(pr().gh_write("POST", f"/repos/{ADVISORY_REPO}/issues", {k: v for k, v in payload.items() if k != "labels"},
                                           repo=ADVISORY_REPO))
        if not isinstance(out.get("number"), int) or not isinstance(out.get("node_id"), str):
            raise RuntimeError("GitHub did not return the tracker issue")
        tracker = record["tracker"] = {"number": out["number"], "node_id": out["node_id"], "url": out.get("html_url"), "project": False,
                                       "digest": digest, "repo": ADVISORY_REPO}
        save()
    elif tracker.get("digest") != digest:
        ticked = set(TICKED_RE.findall(tracker_body(tracker["number"])))
        pr().gh_write("PATCH", f"/repos/{ADVISORY_REPO}/issues/{tracker['number']}", {"body": tracker_text(items, ticked)},
                      repo=ADVISORY_REPO)
        tracker["digest"] = digest
        save()
    if tracker.get("project") != ADVISORY_PROJECT and not _PROJECT_SCOPE_WARNED:
        if advisory_project(tracker["node_id"]):
            tracker["project"] = ADVISORY_PROJECT
            save()


def reopen(repo, number, model, expected=None):
    """The pull request is open again: take back what its close-out taught and clear the close-out, so the next close starts afresh."""
    PR = pr()
    with PR.FILE_LOCK:
        store = learning.findings.load(repo, number, model)
        if expected is not None and store != expected:
            raise RuntimeError("Findings changed before lifecycle reset; close-out will retry")
        if not store.get("closed"):
            return
        learning.undo_signals(repo, number, model, ("fixed", "ignored", "explained"))
        store = learning.findings.load(repo, number, model)
        for f in store["findings"]:
            f.pop("outcome", None)
        store["closed"] = None
        learning.findings.save(repo, number, model, store)


def sweep():
    """Close out every stored pull request that is no longer open, finish close-outs whose signals were not recorded, and reopen the close-outs of
    pull requests that are open again. A repository whose open pull requests could not be listed is skipped: nothing is known about its pull
    requests. Returns how many were closed out."""
    PR = pr()
    open_numbers = {}
    for p in PR.open_prs(force=True):
        open_numbers.setdefault(p["repo"], set()).add(p["number"])
    failed = (getattr(PR, "PRS", None) or {}).get("errors") or {}
    done, record = 0, None
    failed = set(PR.PRS.get("errors") or {})
    for repo in PR.REPOS:
        if repo in failed:
            continue
        pending, recheck, seen = {}, {}, {}
        for number, model, store in learning.stores(repo):
            closed = store.get("closed")
            if number not in open_numbers.get(repo, set()):
                seen[(number, model)] = store
            if number in open_numbers.get(repo, set()):
                if closed:
                    try:
                        reopen(repo, number, model, store)
                    except Exception as exc:
                        errorlog.report("learning", "Reopening the outcomes of a pull request failed", exc, repo=repo, number=number)
            elif not closed or closed.get("signals") == "pending":
                pending.setdefault(number, []).append(model)
            elif not closed.get("merged") or any((f.get("explained") or {}).get("url") for f in store["findings"]):
                checked = max(closed.get("explanations_checked") or 0, closed.get("explanations_attempted") or 0)
                if checked <= time.time() - SWEEP_SECONDS:
                    candidate = recheck.setdefault(number, {"checked": checked, "models": []})
                    candidate["checked"] = min(candidate["checked"], checked)
                    candidate["models"].append(model)
        maintenance = sorted(recheck.items(), key=lambda item: (item[1]["checked"], item[0]))[:EXPLANATION_CHECK_LIMIT]
        for number, candidate in maintenance:
            pending.setdefault(number, []).extend(candidate["models"])
        for number, models in sorted(pending.items()):
            try:
                with PR.FILE_LOCK:
                    for model in models:
                        store = learning.findings.load(repo, number, model)
                        if store.get("closed") and store["closed"].get("signals") != "pending":
                            store["closed"]["explanations_attempted"] = int(time.time())
                            learning.findings.save(repo, number, model, store)
                close_out(repo, number, models)
                done += 1
                seen.update({(number, model): None for model in models})
            except Exception as exc:
                errorlog.report("learning", "Recording outcomes of a closed pull request failed", exc, repo=repo, number=number)
        if ADVISORY_PROJECT and ADVISORY_REPO:
            try:
                record = record or advisory_record()
                collect_advisories(repo, [(n, m, store or learning.findings.load(repo, n, m)) for (n, m), store in sorted(seen.items())],
                                   record["items"])
            except Exception as exc:
                errorlog.report("automation", "Listing low advisory findings failed", exc, repo=repo)
    if record is not None:
        try:
            pr().write_json(pr().DATA / "advisory.json", record)
            sync_tracker(record)
        except Exception as exc:
            if not getattr(exc, "rate_limited", False):
                errorlog.report("automation", "Updating the advisory tracker issue failed", exc)
    try:
        learning.retry_bulk()
        learning.retry_pending()
    except Exception as exc:
        errorlog.report("learning", "Retrying unfinished learning updates failed", exc)
    return done


def loop():
    time.sleep(60)
    while True:
        try:
            with pr().pacing.automated():
                pr().reviewer.recover_grades()
                pr().checklist.retry_pending()
                sweep()
        except Exception as exc:
            errorlog.report("learning", "Outcome sweep failed", exc)
        time.sleep(pr().pacing.paced(SWEEP_SECONDS))


def start():
    threading.Thread(target=loop, daemon=True, name="outcomes").start()
