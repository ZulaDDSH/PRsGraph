"""Readiness gate: spot pull requests that were marked ready for review too early, and optionally move them back to draft.

pr_review sets PR to itself when it is loaded (it runs as __main__, so this module cannot import it).
"""
import json
import os
import re
import threading
import time
import urllib.error

import freshness
import errorlog
import radicle_guard
import api_boundary_guard
import doorway_guard
import fo4ide_boundary_guard
import feature_complete_guard
import hygiene_guard
import spaghetti_guard
import regression

PR = None
INTERVAL = 180
STATUS = "pr-review/ready"
PUBLISHED = {}
PER_CYCLE = 5
MARKER = "<!-- pr-review:gate -->"  # the separate back-to-draft comment of earlier versions: board.tidy removes it
WIP = re.compile(r"^\s*(?:[\[(]\s*(?:wip|draft|do not merge|dnm)\s*[\])]|(?:wip|draft)\s*(?::|-|$)|(?:do not merge|dnm)\b)", re.I)
WIP_BRANCH = re.compile(r"(^|[/_-])wip([/_-]|$)", re.I)
LIST_ITEM = re.compile(r"^( *)(?:[-*+]|\d+[.)])([ ]+)(.*)$")
FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
INLINE_TOKEN = re.compile(r"\\.|`+|<!--")
BACKTICKS = re.compile(r"`+")
CONVERT = "mutation($id: ID!) { convertPullRequestToDraft(input: {pullRequestId: $id}) { pullRequest { isDraft } } }"
UNDRAFT = "mutation($id: ID!) { markPullRequestReadyForReview(input: {pullRequestId: $id}) { pullRequest { isDraft } } }"


def code_span_ends(lines):
    ends, following = {}, {}
    for number in range(len(lines) - 1, -1, -1):
        line = lines[number]
        item = LIST_ITEM.match(line)
        candidate = item[3] if item else line.lstrip(" ")
        block = FENCE.match(candidate)
        if not line.strip() or (block and (block[1][0] != "`" or "`" not in block[2])):
            following.clear()
            continue
        for run in reversed(list(BACKTICKS.finditer(lines[number]))):
            before = run.start() - 1
            while before >= 0 and line[before] == "\\":
                before -= 1
            escaped = (run.start() - before - 1) % 2
            size = len(run[0]) - escaped
            if not size:
                continue
            if size in following:
                ends[number, run.start() + escaped] = following[size]
            following[size] = (number, run.end())
    return ends


def open_tasks(body):
    count, hidden, fence, levels, inline = 0, False, None, [], None
    lines = [line.expandtabs(4) for line in body.splitlines()]
    ends = code_span_ends(lines)
    for number, line in enumerate(lines):
        indent = len(line) - len(line.lstrip(" "))
        if fence:
            marker, base = fence
            candidate = line[base:] if line.startswith(" " * base) else line
            close = FENCE.match(candidate)
            if close and close[1][0] == marker[0] and len(close[1]) >= len(marker) and not close[2].strip():
                fence = None
            continue
        if line.strip() and not hidden and not inline:
            while levels and indent < levels[-1]:
                levels.pop()
        base = levels[-1] if levels else 0
        if not hidden and not inline and indent >= base + 4:
            continue
        if not hidden and not inline:
            item = LIST_ITEM.match(line)
            candidate = item[3] if item else line[base:]
            opening = FENCE.match(candidate)
            if opening and (opening[1][0] != "`" or "`" not in opening[2]):
                if item:
                    base = len(line) - len(item[3])
                    levels.append(base)
                fence = (opening[1], base)
                continue
        visible, position = (["x"] if inline else []), 0
        while position < len(line):
            if inline:
                end_line, end_position = inline
                if number < end_line:
                    break
                position, inline = end_position, None
            elif hidden:
                end = line.find("-->", position)
                if end < 0:
                    break
                position, hidden = end + 3, False
            else:
                token = INLINE_TOKEN.search(line, position)
                if not token:
                    visible.append(line[position:])
                    break
                visible.append(line[position:token.start()])
                position = token.end()
                if token[0] == "<!--":
                    hidden = True
                elif token[0].startswith("`"):
                    inline = ends.get((number, token.start()))
                    visible.append("x")
                else:
                    visible.append(token[0])
        visible = "".join(visible)
        if not visible.strip():
            continue
        item = LIST_ITEM.match(visible)
        candidate = visible[base:]
        if item:
            content_start = len(visible) - len(item[3])
            levels.append(content_start)
            candidate, base = item[3], content_start
            if re.match(r"\[ \](?:\s|$)", candidate):
                count += 1
        opening = FENCE.match(candidate)
        if opening and (opening[1][0] != "`" or "`" not in opening[2]):
            fence = (opening[1], base)
    return count


def facts(meta):
    """What the gate needs from GET /pulls/N."""
    body = meta.get("body") or ""
    return {"open_tasks": open_tasks(body), "empty_body": len(body.strip()) < 20, "conflicts": meta.get("mergeable_state") == "dirty"}


def limits(repo):
    """(max files, max changed lines) for a repository from SIZE_LIMITS ("owner/name:files:lines,..."), or None when it has no limit."""
    for entry in os.environ.get("SIZE_LIMITS", "").split(","):
        name, _, rest = entry.strip().partition(":")
        files, _, lines = rest.partition(":")
        if name.lower() == repo.lower() and files.isdigit() and lines.isdigit():
            return int(files), int(lines)
    return None


def too_large(pr):
    """Why a pull request is over its repository's size limit, or None. Unknown sizes are not over."""
    cap = limits(pr.get("repo") or "")
    files, lines = pr.get("changed_files"), (pr.get("additions") or 0) + (pr.get("deletions") or 0)
    if not cap or files is None or (files <= cap[0] and lines <= cap[1]):
        return None
    return f"it is too large to review ({files} files, {lines} changed lines; the limit is {cap[0]} files and {cap[1]} lines): split it into smaller pull requests"


def reasons(pr):
    """Why a non-draft pull request is not ready, as short phrases. Empty for drafts and for ready ones."""
    if pr.get("draft"):
        return []
    out = []
    if pr.get("checks") == "failure":
        out.append("CI is failing")
    if pr.get("open_tasks"):
        out.append(f"{pr['open_tasks']} task item{'s' if pr['open_tasks'] != 1 else ''} in the description {'are' if pr['open_tasks'] != 1 else 'is'} not ticked")
    if WIP.search(pr.get("title") or "") or WIP_BRANCH.search(pr.get("branch") or ""):
        out.append("the title or branch says it is work in progress")
    if pr.get("conflicts"):
        out.append("it has merge conflicts")
    if pr.get("empty_body"):
        out.append("the description is empty")
    if too_large(pr):
        out.append(too_large(pr))
    return out


def ci_sources(repo, sha):
    """Where CI results can be read, best first. Commit statuses come first because CI that runs on a public mirror reports back as statuses."""
    return [(f"/repos/{repo}/commits/{sha}/status?per_page=100", "statuses"), (f"/repos/{repo}/commits/{sha}/check-runs?per_page=100", "check_runs"),
            (f"/repos/{repo}/actions/runs?head_sha={sha}&per_page=100", "workflow_runs")]


BASE_WAIT = "waiting for a merge commit"
BASE_CONFLICT = "conflicts with the base"


def runs_from(key, items):
    """Commit statuses as check-run-like dicts, without our own gate and ready-to-merge statuses (a failing one would look like failing CI)."""
    if key != "statuses":
        return items
    done = {"success": "success", "failure": "failure", "error": "failure"}
    return [{"name": i["context"], "status": "completed" if i["state"] in done or waits_for_base(i) else "in_progress",
             "conclusion": "waiting_base" if waits_for_base(i) else ("base_conflict" if conflicts_with_base(i) else done.get(i["state"]))}
            for i in items if not i["context"].startswith("pr-review/")]


def waits_for_base(item):
    """A pending public-CI status that is not running anything: the export waits until the branch holds a merge commit of the current base."""
    return item.get("state") == "pending" and str(item.get("description") or "").lower().startswith(BASE_WAIT)


def conflicts_with_base(item):
    """A failing public-CI export status caused only by a merge conflict with the base branch, not a code or test failure."""
    return item.get("state") in ("failure", "error") and str(item.get("description") or "").lower().startswith(BASE_CONFLICT)


def shown(state):
    """What GitHub is told: our statuses are never red, so they cannot be mistaken for failing code CI. A blocked state is pending (still blocks merging)."""
    return "pending" if state in ("failure", "error") else state


def status_for(pr):
    """(state, description) of the pr-review/ready commit status for an enriched pull request."""
    if pr.get("draft"):
        return "pending", "Draft: not marked ready for review yet"
    if pr.get("detail_unknown") or pr.get("checks") == "unknown":
        return "pending", "Waiting for pull request details or CI"
    why = pr.get("not_ready") or []
    if why:
        return "failure", ("Not ready: " + "; ".join(why))[:140]
    return "success", "Ready for review"


def statuses_for(row):
    """[(context, state, description)] to show on the head commit. Drafts only get the ready status."""
    out = [(STATUS,) + status_for(row)]
    if row.get("draft"):
        return out
    out.append((freshness.STATUS,) + freshness.status_for(row))
    reg = regression.load(row["repo"], row["number"], sha=row.get("sha")) if row.get("repo") and row.get("number") else None
    if reg:
        out.append((regression.STATUS,) + regression.status_for(reg))
    guard = radicle_guard.load(row["repo"], row["number"], sha=row.get("sha")) if row.get("repo") and row.get("number") else None
    if guard:
        out.append((radicle_guard.STATUS,) + radicle_guard.status_for(guard))
    ab_guard = api_boundary_guard.load(row["repo"], row["number"], sha=row.get("sha")) if row.get("repo") and row.get("number") else None
    if ab_guard:
        out.append((api_boundary_guard.STATUS,) + api_boundary_guard.status_for(ab_guard))
    sp_guard = spaghetti_guard.load(row["repo"], row["number"], sha=row.get("sha")) if row.get("repo") and row.get("number") else None
    if sp_guard:
        out.append((spaghetti_guard.STATUS,) + spaghetti_guard.status_for(sp_guard))
    dw_guard = doorway_guard.load(row["repo"], row["number"], sha=row.get("sha")) if row.get("repo") and row.get("number") else None
    if dw_guard:
        out.append((doorway_guard.STATUS,) + doorway_guard.status_for(dw_guard))
    fb_guard = fo4ide_boundary_guard.load(row["repo"], row["number"], sha=row.get("sha")) if row.get("repo") and row.get("number") else None
    if fb_guard:
        fb_status = fo4ide_boundary_guard.status_for(fb_guard)
        if fb_status:
            out.append((fo4ide_boundary_guard.STATUS,) + fb_status)
    hy_guard = hygiene_guard.load(row["repo"], row["number"], sha=row.get("sha")) if row.get("repo") and row.get("number") else None
    if hy_guard:
        out.append((hygiene_guard.STATUS,) + hygiene_guard.status_for(hy_guard, repo=row["repo"], number=row["number"]))
    fc_guard = feature_complete_guard.load(row["repo"], row["number"], sha=row.get("sha")) if row.get("repo") and row.get("number") else None
    if fc_guard:
        out.append((feature_complete_guard.STATUS,) + feature_complete_guard.status_for(fc_guard))
    return out


PUBLISH_LOCK = threading.Lock()
_PUBLISHED_LOADED = None
PUBLISHED_FILE = "published-statuses.json"


def _load_published_once():
    global _PUBLISHED_LOADED
    if not PR or not getattr(PR, "DATA", None):
        return
    data_dir = str(PR.DATA)
    if _PUBLISHED_LOADED == data_dir:
        return
    _PUBLISHED_LOADED = data_dir
    if PUBLISHED:
        return
    raw = PR.read_json(PR.DATA / PUBLISHED_FILE)
    if isinstance(raw, dict):
        for k, v in list(raw.items())[-1000:]:
            parts = str(k).split("|", 2)
            if len(parts) == 3 and isinstance(v, list) and len(v) == 2:
                key = (parts[0], parts[1], parts[2])
                val = (str(v[0]), str(v[1]))
                PUBLISHED[key] = val
                if parts[2] == regression.STATUS:
                    regression.PUBLISHED[key] = val
                if parts[2] == radicle_guard.STATUS:
                    radicle_guard.PUBLISHED[key] = val
                if parts[2] == api_boundary_guard.STATUS:
                    api_boundary_guard.PUBLISHED[key] = val
                if parts[2] == spaghetti_guard.STATUS:
                    spaghetti_guard.PUBLISHED[key] = val
                if parts[2] == doorway_guard.STATUS:
                    doorway_guard.PUBLISHED[key] = val
                if parts[2] == fo4ide_boundary_guard.STATUS:
                    fo4ide_boundary_guard.PUBLISHED[key] = val
                if parts[2] == hygiene_guard.STATUS:
                    hygiene_guard.PUBLISHED[key] = val
                if parts[2] == feature_complete_guard.STATUS:
                    feature_complete_guard.PUBLISHED[key] = val


def _save_published():
    if not PR or not getattr(PR, "DATA", None):
        return
    try:
        items = list(PUBLISHED.items())[-1000:]
        out = {f"{k[0]}|{k[1]}|{k[2]}": [v[0], v[1]] for k, v in items if isinstance(k, tuple) and len(k) == 3 and isinstance(v, tuple) and len(v) == 2}
        PR.write_json(PR.DATA / PUBLISHED_FILE, out)
    except Exception:
        pass


def publish_cycle():
    """Post the pr-review/ready and pr-review/reviewed statuses on every open pull request head commit, once per change, and mark outdated review comments."""
    if not PR.configured()["github"]:
        return 0
    with PUBLISH_LOCK:
        _load_published_once()
        sent, groups, denied = 0, {}, set()
        rows = PR.enrich(PR.open_prs())
        for row in rows:
            for context, state, text in statuses_for(row):
                groups.setdefault((row["repo"], row["sha"], context), []).append((row, state, text))
        rank = {"success": 0, "pending": 1, "failure": 2, "error": 2}
        for key, values in groups.items():
            row, state, text = max(values, key=lambda value: rank[value[1]])
            if PUBLISHED.get(key) == (state, text) or row["repo"] in denied:
                continue
            if key[2] == regression.STATUS and regression.PUBLISHED.get(key) == (state, text):
                PUBLISHED[key] = (state, text)
                continue
            if key[2] == radicle_guard.STATUS and radicle_guard.PUBLISHED.get(key) == (state, text):
                PUBLISHED[key] = (state, text)
                continue
            if key[2] == api_boundary_guard.STATUS and api_boundary_guard.PUBLISHED.get(key) == (state, text):
                PUBLISHED[key] = (state, text)
                continue
            if key[2] == spaghetti_guard.STATUS and spaghetti_guard.PUBLISHED.get(key) == (state, text):
                PUBLISHED[key] = (state, text)
                continue
            if key[2] == doorway_guard.STATUS and doorway_guard.PUBLISHED.get(key) == (state, text):
                PUBLISHED[key] = (state, text)
                continue
            if key[2] == fo4ide_boundary_guard.STATUS and fo4ide_boundary_guard.PUBLISHED.get(key) == (state, text):
                PUBLISHED[key] = (state, text)
                continue
            if key[2] == hygiene_guard.STATUS and hygiene_guard.PUBLISHED.get(key) == (state, text):
                PUBLISHED[key] = (state, text)
                continue
            if key[2] == feature_complete_guard.STATUS and feature_complete_guard.PUBLISHED.get(key) == (state, text):
                PUBLISHED[key] = (state, text)
                continue
            try:
                posted_state = state if key[2] in (regression.STATUS, radicle_guard.STATUS, api_boundary_guard.STATUS, spaghetti_guard.STATUS, doorway_guard.STATUS, fo4ide_boundary_guard.STATUS, hygiene_guard.STATUS, feature_complete_guard.STATUS) else shown(state)
                PR.gh_write("POST", f"/repos/{row['repo']}/statuses/{row['sha']}", {"state": posted_state, "context": key[2], "description": text})
            except PR.RateLimited:
                if sent:
                    _save_published()
                return sent
            except urllib.error.HTTPError as exc:
                errorlog.report("github", "Posting a commit status failed", exc, repo=row["repo"], number=row["number"], sha=row.get("sha"))
                if exc.code == 403:
                    denied.add(row["repo"])
                continue
            except Exception as exc:
                errorlog.report("github", "Posting a commit status failed", exc, repo=row["repo"], number=row["number"], sha=row.get("sha"))
                continue
            PUBLISHED[key] = (state, text)
            if key[2] == regression.STATUS:
                regression.PUBLISHED[key] = (state, text)
            if key[2] == radicle_guard.STATUS:
                radicle_guard.PUBLISHED[key] = (state, text)
            if key[2] == api_boundary_guard.STATUS:
                api_boundary_guard.PUBLISHED[key] = (state, text)
            if key[2] == spaghetti_guard.STATUS:
                spaghetti_guard.PUBLISHED[key] = (state, text)
            if key[2] == doorway_guard.STATUS:
                doorway_guard.PUBLISHED[key] = (state, text)
            if key[2] == fo4ide_boundary_guard.STATUS:
                fo4ide_boundary_guard.PUBLISHED[key] = (state, text)
            if key[2] == hygiene_guard.STATUS:
                hygiene_guard.PUBLISHED[key] = (state, text)
            PR.trim(PUBLISHED)
            sent += 1
        if sent:
            _save_published()
        for row in rows:
            try:
                freshness.mark_outdated(row)
            except PR.RateLimited:
                return sent
            except Exception as exc:
                errorlog.report("github", "Marking an outdated review failed", exc, repo=row["repo"], number=row["number"])
        return sent



def state_file():
    return PR.DATA / "gate.json"


def draft_note(repo, number):
    """{"reasons", "at"} when the gate moved the pull request back to draft and it is still a draft (gate.json), else None: the board shows it."""
    record = ((PR.read_json(state_file()) or {}).get("draft_moves") or {}).get(f"{repo}#{number}")
    return record if record and record.get("reasons") else None


def draft_details(rows):
    moves = (PR.read_json(state_file()) or {}).get("draft_moves") or {}
    out = []
    for row in rows:
        if not row.get("draft"):
            continue
        key = f"{row['repo']}#{row['number']}"
        record = moves.get(key) or {}
        recorded = record.get("reasons")
        wip = bool(WIP.search(row.get("title") or "") or WIP_BRANCH.search(row.get("branch") or ""))
        out.append({"repo": row["repo"], "number": row["number"], "sha": row["sha"],
                    "draft_reasons": recorded or [], "draft_wip": wip})
    return out


class Refused(RuntimeError):
    """GitHub refused the conversion for good (the token may not do it), so trying again for the same commit cannot work."""


class Changed(RuntimeError):
    """The pull request no longer matches the state used to decide conversion."""


def move_to_draft(repo, number, expected, why):
    meta = json.loads(PR.gh(f"/repos/{repo}/pulls/{number}"))
    if (meta.get("state") != "open" or meta.get("head", {}).get("sha") != expected["sha"] or meta.get("draft")
            or meta.get("title") != expected["title"] or meta.get("head", {}).get("ref") != expected["branch"]
            or (meta.get("body") or "") != expected["body"] or facts(meta) != expected["facts"]
            or meta.get("mergeable_state") != expected["mergeable_state"]):
        raise Changed("Pull request changed after readiness was evaluated")
    PR.fetch_checks(expected["pr"])
    if PR.CHECKS[(repo, expected["sha"])][1] != expected["checks"]:
        raise Changed("Pull request checks changed after readiness was evaluated")
    out = json.loads(PR.gh_write("POST", "/graphql", {"query": CONVERT, "variables": {"id": meta["node_id"]}}, repo=repo))
    if not (((out.get("data") or {}).get("convertPullRequestToDraft") or {}).get("pullRequest") or {}).get("isDraft"):
        errors = out.get("errors") or []
        raise (Refused if any(e.get("type") == "FORBIDDEN" for e in errors if isinstance(e, dict)) else RuntimeError)("GitHub did not move it to draft: " + json.dumps(errors)[:200])


def back_to_ready(prs, moves, done):
    """Mark ready for review each draft the gate itself moved to draft once no gate reason is left on its head and CI passed or reports
    nothing. Returns the keys it moved."""
    out = []
    for p in prs:
        key = f"{p['repo']}#{p['number']}"
        if not p["draft"] or key not in moves:
            continue
        token = PR.pacing.claim("undraft", p)
        if not token:
            continue
        try:
            meta = json.loads(PR.gh(f"/repos/{p['repo']}/pulls/{p['number']}"))
            PR.fetch_checks(p)
            checks = PR.CHECKS[(p["repo"], p["sha"])][1]
            if (meta.get("state") != "open" or not meta.get("draft") or meta.get("head", {}).get("sha") != p["sha"] or checks not in ("success", "none")
                    or meta.get("mergeable_state") in (None, "unknown") or reasons(dict(p, **facts(meta), checks=checks, draft=False))):
                PR.pacing.finish("undraft", p, token)
                continue
            result = json.loads(PR.gh_write("POST", "/graphql", {"query": UNDRAFT, "variables": {"id": meta["node_id"]}}, repo=p["repo"]))
            if (((result.get("data") or {}).get("markPullRequestReadyForReview") or {}).get("pullRequest") or {}).get("isDraft") is not False:
                raise RuntimeError("GitHub did not mark it ready for review: " + json.dumps(result.get("errors") or [])[:200])
        except Exception as exc:
            errorlog.report("github", "Marking the pull request ready for review failed", exc, repo=p["repo"], number=p["number"], sha=p.get("sha"))
            continue
        PR.pacing.finish("undraft", p, token)
        moves.pop(key, None)
        done[key] = p["sha"]
        out.append(key)
    return out


def drafted_by_hand(repo, number):
    """Whether someone put this pull request back to draft. GitHub's event list holds every such move; the last one is the gate's own only
    when this server made it and the gate still tracks it."""
    drafted = [e for e in PR.gh_pages(f"/repos/{repo}/issues/{number}/events") if isinstance(e, dict) and e.get("event") == "convert_to_draft"]
    if not drafted:
        return False
    moves = (PR.read_json(state_file()) or {}).get("draft_moves") or {}
    return f"{repo}#{number}" not in moves or not PR.is_mine((drafted[-1].get("actor") or {}).get("login"))


def ready_reviewed_drafts(prs, moves):
    """Mark ready each other draft whose review is complete with nothing open, so reviews run by hand count too (auto_cycle only covers
    automatic ones)."""
    import commands
    for p in prs:
        key = f"{p['repo']}#{p['number']}"
        if not p["draft"] or key in moves:
            continue
        try:
            outcome = PR.review_fields(p).get("review_outcome") or {}
            if outcome.get("complete") is not True or outcome.get("open") != 0:
                continue
            token = PR.pacing.claim("undraft", p)
            if not token:
                continue
            commands.promote_reviewed_draft(p)
        except Exception as exc:
            errorlog.report("github", "Marking the pull request ready for review failed", exc, repo=p["repo"], number=p["number"], sha=p.get("sha"))
            continue
        PR.pacing.finish("undraft", p, token)


def readied_since(p, since):
    """Whether the pull request was marked ready for review after `since`, the update time seen at the last cycle: a pull request that went
    to draft and back between two cycles is non-draft at both, but GitHub's event list still holds the transition."""
    if not since or p.get("updated") == since:
        return False
    events = PR.gh_pages(f"/repos/{p['repo']}/issues/{p['number']}/events")
    return any(isinstance(e, dict) and e.get("event") == "ready_for_review" and (e.get("created_at") or "") > since for e in events)


def enforce_cycle():
    """Move newly-ready pull requests that fail the gate back to draft, once per commit. The first cycle after switching on only records what is
    already ready, so nothing that was ready before is touched. A pull request that was marked ready again between two cycles counts as newly
    ready (readied_since). A pull request that was already ready is also checked once its head commit's CI is failing: it passed the gate once, CI
    fails later or on a new push."""
    if not PR.load_settings()["enforce_draft"]:
        state = PR.read_json(state_file()) or {}
        moves = state.get("draft_moves") or {}
        if moves:
            if not state.get("disabled"):
                PR.write_json(state_file(), {"disabled": True, "draft_moves": moves})
        else:
            state_file().unlink(missing_ok=True)
        return 0
    if not PR.configured()["github"]:
        return 0
    prs = PR.live_prs()
    failed = set(PR.PRS.get("errors") or {}) | set(PR.PRS.get("limited") or ())
    ready = {f"{p['repo']}#{p['number']}": p for p in prs if not p["draft"]}
    state = PR.read_json(state_file())
    if state is None or state.get("disabled"):
        if not failed:
            drafts = {f"{p['repo']}#{p['number']}" for p in prs if p["draft"]}
            moves = {k: v for k, v in (state or {}).get("draft_moves", {}).items() if k in drafts}
            PR.write_json(state_file(), {"ready": sorted(ready), "done": {}, "seen": {k: p.get("updated") for k, p in ready.items()}, "draft_moves": moves})
        return 0
    done, known, moved, old_seen = dict(state.get("done") or {}), set(state.get("ready") or []), 0, dict(state.get("seen") or {})
    old_moves, live_ready, moved_keys = dict(state.get("draft_moves") or {}), set(ready), []
    seen = {k: v for k, v in old_seen.items() if k.rsplit("#", 1)[0] in failed}
    drafts = {f"{p['repo']}#{p['number']}" for p in prs if p["draft"]}
    moves = {k: v for k, v in (state.get("draft_moves") or {}).items()
             if k in drafts or k.rsplit("#", 1)[0] in failed}
    # A repository that could not be listed this cycle keeps what was known about it, so its pull requests do not look newly ready next time.
    kept = {k for k in known if k.rsplit("#", 1)[0] in failed}
    for key, p in list(ready.items()):
        if p["author"].lower().endswith("[bot]") or done.get(key) == p["sha"]:
            seen[key] = p.get("updated")
            continue
        if key in known and PR.CHECKS.get((p["repo"], p["sha"]), (0, None))[1] != "failure":
            try:
                again = readied_since(p, old_seen.get(key))
            except Exception as exc:
                errorlog.report("github", "Reading pull request events failed", exc, repo=p["repo"], number=p["number"], sha=p.get("sha"))
                seen[key] = old_seen.get(key)
                continue
            if not again:
                seen[key] = p.get("updated")
                continue
        if moved >= PER_CYCLE:
            ready.pop(key)  # not looked at this cycle: keep it out of "ready" so the next cycle checks it
            continue
        try:
            meta = json.loads(PR.gh(f"/repos/{p['repo']}/pulls/{p['number']}"))
            PR.fetch_checks(p)
            checks = PR.CHECKS[(p["repo"], p["sha"])][1]
            pr_facts = facts(meta)
            why = reasons(dict(p, **pr_facts, checks=checks))
        except Exception as exc:
            errorlog.report("github", "Evaluating pull request readiness failed", exc, repo=p["repo"], number=p["number"], sha=p.get("sha"))
            ready.pop(key)
            continue
        if not why:
            if checks in ("pending", "unknown") or meta.get("mergeable_state") in (None, "unknown"):
                ready.pop(key)  # CI or GitHub's merge check has not finished: check it again next cycle
            continue
        try:
            move_to_draft(p["repo"], p["number"], {"sha": p["sha"], "title": p["title"], "branch": p["branch"], "facts": pr_facts,
                                                         "body": meta.get("body") or "", "mergeable_state": meta.get("mergeable_state"),
                                                         "checks": checks, "pr": p}, why)
        except Changed:
            ready.pop(key)  # PR or checks changed mid-evaluation; re-evaluate next cycle without logging an error
            continue
        except Exception as exc:
            errorlog.report("github", "Moving the pull request back to draft failed", exc, repo=p["repo"], number=p["number"], sha=p.get("sha"))
            ready.pop(key)
            if isinstance(exc, Refused):
                done[key] = p["sha"]
            continue
        done[key] = p["sha"]
        moves[key] = {"sha": p["sha"], "reasons": why, "at": int(time.time())}
        ready.pop(key)
        moved += 1
        moved_keys.append(key)
    seen.update({k: p.get("updated") for k, p in ready.items() if k not in seen})
    ready_reviewed_drafts(prs, moves)
    undrafted = back_to_ready(prs, moves, done)
    PR.write_json(state_file(), {"ready": sorted(set(ready) | kept), "done": done, "seen": seen, "draft_moves": moves})
    refresh_boards(moved_keys, [k for k in old_moves if k not in moves and (k in live_ready or k in undrafted)])
    return moved


def refresh_boards(moved, cleared):
    """Update the board of every pull request the gate just moved to draft (made when there is none, in the board comment style) and of every one
    that left draft, so the board's draft line follows gate.json. Errors are logged by board.refresh."""
    make = PR.load_settings()["comment_style"] == "board"
    for key, create in [(k, make) for k in moved] + [(k, False) for k in cleared]:
        repo, _, number = key.rpartition("#")
        PR.board.refresh(repo, int(number), create=create)


_SOON_LOCK = threading.Lock()
_SOON_TIMER = None


def publish_soon(delay=15.0):
    """Debounce a quick publish_cycle() after a webhook so pr-review/ready clears within seconds instead of waiting for the 3-minute loop."""
    global _SOON_TIMER
    def run():
        global _SOON_TIMER
        with _SOON_LOCK:
            _SOON_TIMER = None
        try:
            with PR.pacing.automated():
                publish_cycle()
        except Exception as exc:
            errorlog.report("automation", "Ready-for-review check failed (publish_cycle)", exc)
    with _SOON_LOCK:
        if _SOON_TIMER is not None:
            return
        t = threading.Timer(delay, run)
        t.daemon = True
        _SOON_TIMER = t
        t.start()


def loop():
    while True:
        time.sleep(PR.pacing.paced(INTERVAL))
        for cycle in (publish_cycle, enforce_cycle):
            try:
                with PR.pacing.automated():
                    cycle()
            except Exception as exc:
                errorlog.report("automation", f"Ready-for-review check failed ({cycle.__name__})", exc)


def start():
    threading.Thread(target=loop, daemon=True).start()
