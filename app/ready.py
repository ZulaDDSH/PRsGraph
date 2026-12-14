"""Ready to merge: when the reviews of a pull request's latest commit found nothing wrong, mark the pull request ready to merge.

A pull request is ready to merge when, at its head commit:
- it is not a draft,
- at least one review of that commit finished and none is queued or running,
- every finished review of that commit covered the whole diff and listed its findings in a block the server could read (findings.listed),
  so an empty list really means the reviewer found nothing, and
- no reviewer, on this commit or an earlier one, has a finding that is still open or partly fixed. Dismissed and fixed findings do not count,
  and neither does one the team explained (blocking.py), unless it is a security finding. The setting ready_allows can let low (or low and
  medium) findings stay open; security findings always count.

The mark is the commit status pr-review/ready-to-merge, success on the head commit, and the pull request is listed on the dashboard's Ready to
merge tab. Non-ready commits receive a failing status and reviews in progress receive a pending status. The setting
ready_status switches posting off; switched off, every status this module posted at a current head turns to success, so a required check never
stays stuck.

This module never merges, approves or comments. Merging stays with people.

pr_review sets PR to itself when it is loaded (it runs as __main__, so this module cannot import it).
"""
import threading
import time
import urllib.error

import errorlog
import blocking as explanations
import findings
import freshness
import grading
from comment_format import REVIEWER

PR = None
STATUS = "pr-review/ready-to-merge"
INTERVAL = 120
ALLOWS = ("none", "low", "medium")
RANK = {s: n + 1 for n, s in enumerate(findings.SEVERITIES)}
READY_TEXT = "Ready to merge: the review of this commit found nothing wrong"
ALLOWED_TEXT = "Ready to merge under the configured policy: {} open finding{} allowed or explained by the team"
OFF_TEXT = "Ready-to-merge marking is switched off on the server"
WAITING_TEXT = "waiting for review of the latest commit: {} finding{} from the previous review will be re-checked"
CI_TEXT = "waiting for CI to finish and for review of the latest commit: {} finding{} from the previous review will be re-checked"
CI_BARE = "waiting for CI to finish"
LOCK = threading.Lock()
SYNC_LOCK = threading.Lock()


def unfixed(finding):
    """Whether the finding's box is not ticked. With the board comment a finding only counts as fixed when the server recorded a confirmed check
    (fixcheck), so a reviewer's own "resolved" does not."""
    if finding.get("status") in ("open", "partial"):
        return True
    return finding.get("status") == "resolved" and not finding.get("fixed") and PR.load_settings()["comment_style"] == "board"


def counts(finding, allows):
    """Whether a tracked finding stops the pull request being ready."""
    if not unfixed(finding):
        return False
    security = finding.get("kind") == "security"
    if findings.cleared(finding) or findings.advisory(finding):
        return False
    return security or RANK.get(finding.get("severity"), 2) > ALLOWS.index(allows)


def ready_text(left_open):
    return ALLOWED_TEXT.format(left_open, "" if left_open == 1 else "s") if left_open else READY_TEXT


def tag(model, finding):
    return f"{REVIEWER.get(model) or model}-{finding['id']}"


def tracked(repo, number):
    """[(model, finding)] for every finding any reviewer still has open or partly fixed on the pull request (or fixed only by its own word, see unfixed),
    without the repeats of another reviewer's earlier finding (findings.repeats)."""
    stores = findings.load_all(repo, number)
    repeated = findings.repeats(stores)
    return [(m, f) for m, store in stores.items() for f in store["findings"] if unfixed(f) and (m, f["id"]) not in repeated]


def waiting(row):
    """[(model, finding)] still unfixed from reviews of an older commit while the head commit waits for its own review, else []."""
    if freshness.lookup(row)[0] != "stale":
        return []
    try:
        return tracked(row["repo"], row["number"])
    except findings.Unreadable:
        return []


def running(repo, number, sha):
    with PR.RUN_LOCK:
        return any(key[:3] == (repo, number, sha) for key in PR.RUNNING)


def evaluate(row, allows, explanations_verified=None, verified_sources=None):
    """Whether one open pull request is ready to merge at its head commit: {"state": "ready" | "waiting" | "not_ready", "why", "reviewers",
    "reviewed_at", "left_open", "waiting_findings"}. "waiting" means a review of the head commit is queued or running, or its findings wait for one."""
    repo, number, sha = row["repo"], row["number"], row["sha"]
    out = {"state": "not_ready", "why": "", "reviewers": [], "reviewed_at": None, "left_open": 0, "legacy": False, "legacy_models": [], "legacy_retired": [], "waiting_findings": 0}
    try:
        if explanations_verified is None:
            verified_sources = {}
            explanations_verified = explanations.reconcile(repo, number, verified_sources, sha)
        if not explanations_verified:
            return dict(out, why="finding explanation sources could not be verified")
    except findings.Unreadable as exc:
        errorlog.report("automation", "Reading stored findings failed", exc, repo=repo, number=number)
        return dict(out, why="stored findings cannot be read, see the server's error log")
    except Exception as exc:
        errorlog.report("automation", "Verifying finding explanations failed", exc, repo=repo, number=number)
        return dict(out, why="finding explanation sources could not be verified")
    items = waiting(row)
    out["waiting_findings"] = len(items)
    if row.get("draft"):
        return dict(out, why="it is a draft")
    if row.get("checks") == "unknown":
        reason = row.get("checks_reason")
        if reason == "base_conflict":
            return dict(out, why="it has merge conflicts with the base branch")
        if reason == "cancelled":
            return dict(out, why="CI runs on the latest commit were cancelled (superseded or aborted); re-run CI or push a new commit")
        if reason == "unreadable":
            return dict(out, why="CI results could not be read from GitHub; retrying shortly")
        return dict(out, why="CI is incomplete: it could not be read, or public CI waits for a merge commit of the base branch, so merge the base into the branch")
    if row.get("conflicts"):
        return dict(out, why="it has merge conflicts with the base branch")
    if row.get("checks") == "failure":
        return dict(out, why="CI is failing on the latest commit")
    if row.get("checks") == "none":
        base = str(row.get("base") or "").strip()
        if base and base.lower() not in ("main", "master", "nomad/dev"):
            return dict(out, why=f"stacked PR targeting {base}: public CI runs once retargeted to main")
        return dict(out, why="no CI has reported on the latest commit (the public CI export may not have run)")

    def stale(why):
        n = len(items)
        return dict(out, state="waiting", waits=True, why=WAITING_TEXT.format(n, "" if n == 1 else "s")) if n else dict(out, why=why)
    if PR.ci_running(row):
        return dict(out, state="waiting", waits=True, why=CI_TEXT.format(len(items), "" if len(items) == 1 else "s") if items else CI_BARE)
    if running(repo, number, sha):
        return dict(out, state="waiting", why="a review of the latest commit is running")
    done = {m: d for m, (_, d) in sorted(PR.stored_files(repo, number, sha).items()) if freshness.usable(d)}
    if not done:
        return stale("the latest commit has not been reviewed yet")
    done = {m: d for m, d in done.items() if freshness.matches_base(row, d)}
    if not done:
        return stale("the base branch changed since the review")
    out.update(reviewers=list(done), reviewed_at=max(d.get("finished") or 0 for d in done.values()) or None)
    legacy = {m: d for m, d in done.items() if d.get("findings_listed") is None}
    retired = {m for m, d in legacy.items() if m not in PR.MODELS or d.get("legacy_dismissed")}
    out.update(legacy_models=list(legacy), legacy_retired=sorted(retired), legacy=bool(set(legacy) - retired))
    if all(m in retired and not done[m].get("legacy_dismissed") for m in done):
        names = ", ".join(REVIEWER.get(m) or m for m in done)
        return dict(out, why=f"the only review of the latest commit is a legacy review by {names}, which is no longer configured: review it again or dismiss the legacy review")
    kept = freshness.replaced(list(done.values()), lambda d: not d.get("truncated") and d.get("findings_listed") is True and not grading.held_count(d.get("grade")))
    for model, data in done.items():
        if model in retired or not any(data is k for k in kept):
            continue
        name = REVIEWER.get(model) or model
        if data.get("truncated"):
            return dict(out, why=f"reviewer {name} could only review part of the diff")
        held = grading.held_count(data.get("grade"))
        if held:
            return dict(out, why=f"the second check of reviewer {name} did not answer ({grading.held_why(data['grade'])}), so {held} finding{'s' if held != 1 else ''} "
                                 "held back, review it again")
        if data.get("findings_listed") is not True:
            return dict(out, why=f"reviewer {name} did not list its findings in a form the server can read, review it again")
    try:
        with PR.FILE_LOCK:
            if explanations.explanation_state(repo, number) != verified_sources:
                return dict(out, why="finding explanations changed during verification, retrying")
            items = tracked(repo, number)
    except findings.Unreadable as exc:
        errorlog.report("automation", "Reading stored findings failed", exc, repo=repo, number=number)
        return dict(out, why="stored findings cannot be read, see the server's error log")
    blocking = [(m, f) for m, f in items if counts(f, allows)]
    if blocking:
        parts = []
        for label, group in (("open finding{}", [b for b in blocking if b[1].get("status") != "resolved"]),
                             ("finding{} not yet confirmed fixed", [b for b in blocking if b[1].get("status") == "resolved"])):
            if group:
                tags = ", ".join(tag(m, f) for m, f in group[:3]) + (", ..." if len(group) > 3 else "")
                parts.append(f"{len(group)} {label.format('s' if len(group) != 1 else '')} ({tags})")
        return dict(out, why="; ".join(parts))
    return dict(out, state="ready", left_open=len(items))


def state_path():
    return PR.DATA / "ready.json"


def load_state():
    """{"marks": {"owner/repo#N": {"sha", "at"}}, "posted": {"owner/repo@sha": [state, description]}}"""
    path = state_path()
    data = PR.read_config(path, lambda d: all(isinstance(d.get(k), dict) for k in ("marks", "posted")))
    if data is None or path in PR.UNREADABLE:
        raise RuntimeError("The saved readiness state cannot be read; it has not been replaced")
    return {k: data.get(k, {}) for k in ("marks", "posted")}


def wanted(result, posted, on):
    if not on:
        return (("success", OFF_TEXT) if posted and tuple(posted) != ("success", OFF_TEXT) else None)
    if result.get("rechecking") or (result["state"] == "waiting" and not result.get("waits")):
        return "pending", "A review of this commit is running"
    if result["state"] == "ready":
        return "success", ready_text(result.get("left_open") or 0)
    return "pending", ("Not ready to merge: " + result["why"])[:140]


def settle(state, row, result, on):
    """Keep the mark for one pull request in state and return the status to post on its head, as (row, head, (state, description)), or None.
    A review running on a commit that is already marked keeps the dashboard mark until it finishes."""
    key, head = f"{row['repo']}#{row['number']}", f"{row['repo']}@{row['sha']}"
    mark = state["marks"].get(key)
    same = isinstance(mark, dict) and mark.get("sha") == row["sha"] and freshness.matches_base(row, mark)
    if result["state"] == "ready" or (result["state"] == "waiting" and same and not result.get("waits")):
        if not same:
            mark = state["marks"][key] = {"sha": row["sha"], "base": row.get("base"), "base_sha": row.get("base_sha"), "at": int(time.time())}
        if result["state"] == "ready":
            mark.pop("left_open", None)
            if result["left_open"]:
                mark["left_open"] = result["left_open"]
        result.update(left_open=mark.get("left_open") or 0, rechecking=result["state"] == "waiting", state="ready", marked_at=mark.get("at"))
    else:
        state["marks"].pop(key, None)
    change = wanted(result, state["posted"].get(head), on)
    return (row, head, change) if change and tuple(state["posted"].get(head) or ()) != change else None


def pending_for_unreadable_state(rows):
    seen = set()
    for row in rows:
        head = (row["repo"], row["sha"])
        if head in seen:
            continue
        seen.add(head)
        try:
            PR.gh_write("POST", f"/repos/{row['repo']}/statuses/{row['sha']}",
                        {"state": "pending", "context": STATUS, "description": "Readiness state unavailable; check the server logs"})
        except PR.RateLimited:
            break
        except Exception as exc:
            errorlog.report("github", "Posting unavailable readiness status failed", exc, repo=row["repo"], number=row["number"], sha=row["sha"])


LATEST_SYNC = {"at": 0.0, "rows": None, "results": None}
LATEST_LOCK = threading.Lock()
READY_REFRESHING = threading.Lock()
READY_TTL = 30


def _cached_enrich(rows):
    """Apply cached GitHub enrichment by (repo, number, sha) without blocking, triggering a background refresh when stale."""
    with PR.ENRICH_DATA_LOCK:
        cached_rows = PR.ENRICHED.get("rows")
    if cached_rows is None:
        return PR.enrich(rows)
    PR.enrich_snapshot(rows)
    by_key = {(r["repo"], r["number"], r["sha"]): r for r in cached_rows}
    merged = [dict(by_key[(r["repo"], r["number"], r["sha"])], **{"listed_at": r.get("listed_at")})
              if (r["repo"], r["number"], r["sha"]) in by_key else dict(r) for r in rows]
    return PR.overlay_local(merged)


def sync(rows, post=False, prune=True, cached=False, store=True):
    if cached:
        rows = _cached_enrich(rows)
    elif store:
        rows = PR.enrich(rows)
    else:
        with PR.ENRICH_DATA_LOCK:
            warm = PR.ENRICHED.get("rows") is not None
        rows = PR.enrich_now(rows) if warm else PR.enrich(rows)
    verified = {}
    def _reconcile_one(row):
        key = (row["repo"], row["number"])
        sources = {}
        try:
            return key, (explanations.reconcile(*key, sources, row["sha"]), sources)
        except Exception as exc:
            errorlog.report("automation", "Verifying finding explanations failed", exc, repo=key[0], number=key[1])
            return key, (False, sources)
    if len(rows) > 1:
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=min(8, len(rows))) as pool:
            for key, val in pool.map(_reconcile_one, rows):
                verified[key] = val
    else:
        for row in rows:
            key, val = _reconcile_one(row)
            verified[key] = val
    with SYNC_LOCK:
        try:
            return sync_locked(rows, post, prune, verified, store=store)
        except RuntimeError:
            if state_path() in PR.UNREADABLE and post and PR.load_settings()["ready_status"]:
                pending_for_unreadable_state(rows)
            raise


def sync_locked(rows, post=False, prune=True, verified=None, store=True):
    """Evaluate open pull requests, keep the marks (and when each was first marked) in DATA/ready.json and, with post, set the commit status.
    With prune, marks and statuses of pull requests that are no longer open are forgotten, except in a repository that could not be listed.
    Returns [(row, result)]."""
    cfg = PR.load_settings()
    results = [(row, evaluate(row, cfg["ready_allows"], *(verified or {}).get((row["repo"], row["number"]), (False, {})))) for row in rows]
    with LOCK:
        state = load_state()
        groups, head_rows = {}, {}
        for row, result in results:
            settle(state, row, result, cfg["ready_status"])
            head = f"{row['repo']}@{row['sha']}"
            groups.setdefault(head, []).append((row, result))
            head_rows.setdefault(head, []).append(row)
        todo = []
        for head, group in groups.items():
            row, result = next(((r, x) for r, x in group if x["state"] == "not_ready"),
                               next(((r, x) for r, x in group if x["state"] == "waiting" or x.get("rechecking")), group[0]))
            change = wanted(result, state["posted"].get(head), cfg["ready_status"])
            if change and tuple(state["posted"].get(head) or ()) != change:
                todo.append((row, head, change))
        if prune:
            failed = set(PR.PRS.get("errors") or {})
            live, heads = {f"{r['repo']}#{r['number']}" for r in rows}, {f"{r['repo']}@{r['sha']}" for r in rows}
            state["marks"] = {k: v for k, v in state["marks"].items() if k in live or k.rsplit("#", 1)[0] in failed}
            state["posted"] = {k: v for k, v in state["posted"].items() if k in heads or k.rsplit("@", 1)[0] in failed}
        PR.write_json(state_path(), state)
    if store:
        with LATEST_LOCK:
            LATEST_SYNC.update(at=time.time(), rows=rows, results=results)
    if post and todo:
        send(todo, head_rows=head_rows, cfg=cfg, verified=verified)
    return results


def _current_change(rows_for_head, cfg, verified):
    results = [evaluate(r, cfg["ready_allows"], *(verified or {}).get((r["repo"], r["number"]), (False, {}))) for r in rows_for_head]
    picked = next((x for x in results if x["state"] == "not_ready"),
                  next((x for x in results if x["state"] == "waiting" or x.get("rechecking")), results[0]))
    return wanted(picked, None, True)


def send(todo, head_rows=None, cfg=None, verified=None):
    """Post the statuses outside the lock, then remember each one that GitHub took. A 403 means the token cannot write statuses in that repository:
    its other pull requests wait for the next cycle and the other repositories go on. A rate limit ends the batch; what is pending stays pending."""
    done, denied, stale_marks = {}, set(), set()
    revalidate = bool(cfg and cfg.get("ready_status") and head_rows)
    for row, head, (state, text) in todo:
        if row["repo"] in denied:
            continue
        post_state, post_text = state, text
        if revalidate and post_state == "success" and head in head_rows:
            live = _current_change(head_rows[head], cfg, verified)
            if live and live[0] != "success":
                post_state, post_text = live
                for r in head_rows[head]:
                    stale_marks.add(f"{r['repo']}#{r['number']}")
        try:
            PR.gh_write("POST", f"/repos/{row['repo']}/statuses/{row['sha']}", {"state": PR.gate.shown(post_state), "context": STATUS, "description": post_text})
            if revalidate and post_state == "success" and head in head_rows:
                live = _current_change(head_rows[head], cfg, verified)
                if live and live[0] != "success":
                    for r in head_rows[head]:
                        stale_marks.add(f"{r['repo']}#{r['number']}")
                    PR.gh_write("POST", f"/repos/{row['repo']}/statuses/{row['sha']}", {"state": PR.gate.shown(live[0]), "context": STATUS, "description": live[1]})
                    done[head] = list(live)
                    continue
            done[head] = [post_state, post_text]
        except PR.RateLimited:
            break
        except urllib.error.HTTPError as exc:
            errorlog.report("github", "Posting the ready-to-merge status failed", exc, repo=row["repo"], number=row["number"], sha=row["sha"])
            if exc.code == 403:
                denied.add(row["repo"])
        except Exception as exc:
            errorlog.report("github", "Posting the ready-to-merge status failed", exc, repo=row["repo"], number=row["number"], sha=row["sha"])
    if done or stale_marks:
        with LOCK:
            state = load_state()
            state["posted"].update(done)
            for key in stale_marks:
                state["marks"].pop(key, None)
            PR.write_json(state_path(), state)
    return len(done)


REREVIEW_PER_CYCLE = 3


REREVIEW_TRIES = 2
TRIES = {}  # (repo, number, sha, model) -> how many times a legacy review was queued again


def rereview(results):
    """Queue a review again, with the same model, for every result at an open pull request's head that came from before findings were listed
    (findings_listed missing): the stored text cannot show whether the reviewer listed everything, so only a new review can replace it. A few per
    cycle, REREVIEW_TRIES times per commit and model (a model that keeps failing or is no longer configured does not loop), and only when
    auto_review is on."""
    settings = PR.load_settings()
    if not settings["auto_review"]:
        return 0
    state, queued = PR.configured(), 0
    for row, result in results:
        if row.get("draft"):
            result = evaluate(dict(row, draft=False), settings["ready_allows"])
        for model in result.get("legacy_models") or []:
            key = (row["repo"], row["number"], row["sha"], model)
            usable = state.get("github") and state.get("opencode" if model in PR.OPENCODE_MODELS else "claude")
            if queued >= REREVIEW_PER_CYCLE or not usable or model not in PR.MODELS or model in result.get("legacy_retired", ()) or TRIES.get(key, 0) >= REREVIEW_TRIES:
                continue
            import commands
            if not commands.may_spend(row):
                continue
            try:
                started = PR.queue_pr(row["repo"], row["number"], model, PR.with_defaults(model, None)[1], [row])[1]
            except (ValueError, PR.Busy, PR.Missing):
                continue
            if started:
                TRIES[key] = TRIES.get(key, 0) + 1
                queued += 1
    return queued


def dismiss_legacy(repo, number, sha, model, user):
    """Accept a review from before findings were listed: it is shown as legacy, not re-reviewed, and stops blocking the pull request until a new
    review by that model replaces it."""
    found = PR.stored_files(repo, number, sha).get(model)
    if not found or found[1].get("state") != "done" or found[1].get("findings_listed") is not None:
        raise ValueError("there is no legacy review to dismiss")
    with PR.FILE_LOCK:
        raw = PR.read_json(found[0])
        PR.write_json(found[0], dict(raw, legacy_dismissed={"by": user, "at": int(time.time())}))
    soon(repo, number)


def post_route(body):
    """POST /review/api/legacy-dismiss: {repo, number, sha, model}."""
    repo, number, sha, model = (body.get(k) for k in ("repo", "number", "sha", "model"))
    if (repo not in PR.REPOS or not isinstance(number, int) or isinstance(number, bool) or not isinstance(sha, str) or not (sha.isascii() and sha.isalnum())
            or not isinstance(model, str)):
        raise ValueError("bad request")
    dismiss_legacy(repo, number, sha, model, str(body.get("_user") or "")[:80])
    return 200, {"dismissed": True}


BOARDED = {}  # (repo, number) -> (head commit, waiting) as the board comment was last written
BOARD_PER_CYCLE = 3


def board_waiting(results):
    """Rewrite the board comment of a pull request when its head commit starts or stops waiting for a review (once per head and state)."""
    for key in set(BOARDED) - {(r["repo"], r["number"]) for r, _ in results}:
        del BOARDED[key]
    done = 0
    for row, result in results:
        key, now = (row["repo"], row["number"]), (row["sha"], bool(result.get("waits")))
        if done >= BOARD_PER_CYCLE or BOARDED.get(key) == now or (key not in BOARDED and not now[1]):
            continue
        BOARDED[key] = now
        with PR.POST_LOCK:
            if row["repo"] in PR.REPOS and PR.configured()["github"]:
                PR.board.refresh(row["repo"], row["number"])
        done += 1
    return done


def cycle():
    """One pass over every open pull request. Statuses are only posted when GitHub is set up on the server."""
    results = sync(PR.live_prs(), post=PR.configured()["github"])
    board_waiting(results)
    rereview(results)
    PR.fixcheck.cycle(results)
    PR.explaincheck.cycle([r for r, _ in results])
    return results


def refresh(repo, number, sha=None):
    """Check one pull request again right after a review of it ended (sha: the commit it reviewed) or one of its findings was dismissed or
    reopened. It works from the last list of open pull requests, so it never waits for GitHub to list them; when that list has another head
    commit, the next cycle sorts it out."""
    try:
        rows = PR.PRS.get("data") or []
        target = next((r for r in rows if r["repo"] == repo and r["number"] == number and sha in (None, r["sha"])), None)
        if target:
            if PR.configured()["github"] and getattr(PR, "blocking", None):
                level = PR.blocking.threshold()
                b_state, b_text = PR.blocking.check(target, level)
                if level is not None or (target["repo"], target["sha"]) in PR.blocking.PUBLISHED:
                    PR.blocking.post(target, b_state, b_text)
            peers = [r for r in rows if r["repo"] == repo and r["sha"] == target["sha"]]
            sync(peers, post=PR.configured()["github"], prune=False, store=False)
            PR.explaincheck.cycle(peers)
    except Exception as exc:
        errorlog.report("automation", "Ready-to-merge check failed", exc, repo=repo, number=number)


SOON = {"pending": [], "running": False}
SOON_LOCK = threading.Lock()


def soon(repo, number):
    """refresh() in the background, so a dismiss or reopen on the dashboard does not wait for GitHub. One worker takes the pull requests in turn
    and asking twice for the same one waits for the first, so a bulk dismissal does not start a thread per finding."""
    with SOON_LOCK:
        if (repo, number) not in SOON["pending"]:
            SOON["pending"].append((repo, number))
        if SOON["running"]:
            return
        SOON["running"] = True
    threading.Thread(target=drain, daemon=True, name="ready-refresh").start()


def drain():
    while True:
        with SOON_LOCK:
            if not SOON["pending"]:
                SOON["running"] = False
                return
            repo, number = SOON["pending"].pop(0)
        refresh(repo, number)


def item(row, result):
    out = {k: row.get(k) for k in ("repo", "number", "title", "url", "author", "sha", "updated")}
    out.update({k: result.get(k) for k in ("reviewers", "reviewed_at", "marked_at", "left_open", "waiting_findings", "rechecking", "why", "legacy_models", "legacy_retired")})
    return out


def _build_route_payload(rows, results):
    import gate
    drafts = gate.draft_details(rows)
    cfg = PR.load_settings()
    ready = sorted((item(r, x) for r, x in results if x["state"] == "ready"), key=lambda i: -(i.get("marked_at") or 0))
    others = [item(r, x) for r, x in results if x["state"] != "ready" and not r.get("draft")]
    return {"ready": ready, "others": others, "drafts": len(drafts), "draft_items": drafts, "status_on": cfg["ready_status"],
            "allows": cfg["ready_allows"], "github": PR.configured()["github"], "errors": PR.repo_errors(), "checked_at": int(time.time())}


def route(query):
    """GET /review/api/ready: the pull requests marked ready to merge, newest mark first, and why each other open pull request is not."""
    force = "refresh=1" in query
    sync_now = "sync=1" in query
    cached = "cached=1" in query
    if force and sync_now:
        try:
            rows = PR.open_prs(force=True)
        except Exception as exc:
            return 502, {"error": "Could not load pull requests from GitHub: " + errorlog.scrub(str(exc))[:200]}
        results = sync(rows, cached=False)
        return 200, _build_route_payload(rows, results)
    with PR.PRS_CONFIG_LOCK:
        warm_prs = bool(PR.PRS["at"])
        live_shas = {(p["repo"], p["number"]): p.get("sha") for p in (PR.PRS.get("data") or [])}
    if warm_prs:
        with LATEST_LOCK:
            snap_at, snap_rows, snap_results = LATEST_SYNC["at"], LATEST_SYNC["rows"], LATEST_SYNC["results"]
        shas_match = snap_rows is not None and {(r["repo"], r["number"]): r.get("sha") for r in snap_rows} == live_shas
        if snap_results is not None and shas_match:
            if not cached and (force or time.time() - snap_at >= READY_TTL) and READY_REFRESHING.acquire(blocking=False):
                def refresh_ready():
                    try:
                        sync(PR.page_prs(force=force), cached=not force)
                    except Exception as exc:
                        errorlog.report("automation", "Refreshing readiness summary failed", exc)
                    finally:
                        READY_REFRESHING.release()
                threading.Thread(target=refresh_ready, name="ready-route-refresh", daemon=True).start()
            return 200, _build_route_payload(snap_rows, snap_results)
    try:
        rows = PR.page_prs(force=force, cached=cached)
    except Exception as exc:
        return 502, {"error": "Could not load pull requests from GitHub: " + errorlog.scrub(str(exc))[:200]}
    results = sync(rows, cached=not force)
    return 200, _build_route_payload(rows, results)


def loop():
    while True:
        time.sleep(PR.pacing.paced(INTERVAL))
        try:
            with PR.pacing.automated():
                cycle()
        except Exception as exc:
            errorlog.report("automation", "Ready-to-merge check failed", exc)


def start():
    threading.Thread(target=loop, daemon=True, name="ready").start()


ROUTES = {"/review/api/ready": route}
POST_ROUTES = {"/review/api/legacy-dismiss": post_route}
