"""Live CI inspector: polls commit statuses, check runs, workflow jobs, running steps,
and failed job error logs through the server's GitHub App identity.

Supports both direct GitHub Actions workflows on the PR's repository and public-CI
mirror workflows referenced by `public-ci/*` commit status `target_url`s (restricted
to configured GitHub owners).
"""
import collections
import datetime
import json
import re
import threading
import time
import urllib.parse

import errorlog

PR = None
CACHE = {}  # (repo, number, sha, include_logs) -> (at, payload)
CACHE_LOCK = threading.Lock()
CACHE_TTL = 10
REFRESH_FLOOR = 5
FOLLOWER_WAIT_SEC = 120
INFLIGHT = {}  # cache_key -> _Flight, so concurrent viewers share one GitHub fetch
LOG_CACHE = collections.OrderedDict()  # (repo, job_id) -> excerpt of a completed job
LOG_CACHE_MAX = 64
MAX_JOBS_WITH_LOGS = 3
ERROR_EXCERPT_CHARS = 4000
FULL_LOG_CHARS = 24000

RUN_URL_RE = re.compile(r"^https://github\.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)/actions/runs/(\d+)")
ERROR_LINE_RE = re.compile(
    r"(?:^|\b)(?:error\b|fail(?:ed|ure)?\b|fatal:|exception|traceback|assertion|##\[error\]|segmentation fault|undefined reference|exit code [1-9])",
    re.I,
)
FAILED_TEST_RE = re.compile(
    r"(?:##\[error\]\s*(.+)|^\s*(?:FAIL|FAILED|×|✗|ERROR)\s+(.+)|\b(error\s+(?:C|CS|LNK|MSB)\d+:\s*.+)|\b(AssertionError:\s*.+)|stderr\s*\|\s*(.+\.(?:test|spec)\.[^:\n]+.*))",
    re.I,
)
ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
TS_PREFIX_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z\s+")


def _iso_epoch(ts):
    if not ts or not isinstance(ts, str):
        return None
    try:
        return datetime.datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _duration_sec(started_at, completed_at, now=None):
    s = _iso_epoch(started_at)
    if s is None:
        return None
    e = _iso_epoch(completed_at) if completed_at else (now or time.time())
    return max(0, int(round(e - s)))


def _extract_failed_tests(raw_text, limit=12):
    """Extract concise failing test names and compiler/assertion error lines from a failed job log."""
    clean = ANSI_RE.sub("", str(raw_text or ""))
    found = []
    seen = set()
    for ln in clean.splitlines():
        stripped = TS_PREFIX_RE.sub("", ln).strip()
        if not stripped or len(stripped) < 4:
            continue
        m = FAILED_TEST_RE.search(stripped)
        if not m:
            continue
        hit = next((g.strip() for g in m.groups() if g and g.strip()), stripped)[:200]
        key = hit.lower()
        if key not in seen:
            seen.add(key)
            found.append(hit)
            if len(found) >= limit:
                break
    return found


def _allowed_owners():
    if not PR:
        return set()
    return {r.partition("/")[0].lower() for r in (PR.REPOS or ())}


def _owner_allowed(repo_slug):
    if not isinstance(repo_slug, str) or "/" not in repo_slug:
        return False
    return repo_slug.partition("/")[0].lower() in _allowed_owners()


def _extract_error_excerpt(raw_text, limit=ERROR_EXCERPT_CHARS):
    """Extract the most informative error lines plus the tail of a failed job log."""
    clean = ANSI_RE.sub("", str(raw_text or ""))
    lines = clean.splitlines()
    if not lines:
        return ""
    error_indices = [i for i, ln in enumerate(lines) if ERROR_LINE_RE.search(ln)]
    if error_indices:
        picked = []
        seen = set()
        # Take context around the last 25 error hits so root cause & summary are visible
        for idx in error_indices[-25:]:
            for j in range(max(0, idx - 1), min(len(lines), idx + 3)):
                if j not in seen:
                    seen.add(j)
                    picked.append(lines[j])
        excerpt = "\n".join(picked)
        if len(excerpt) > limit:
            excerpt = excerpt[-limit:]
        return excerpt
    tail = "\n".join(lines[-80:])
    return tail[-limit:] if len(tail) > limit else tail


def fetch_job_log(source_repo, job_id, full=False):
    """Fetch and scrub a GitHub Actions job log through the server's GitHub App."""
    if not PR or not _owner_allowed(source_repo):
        raise ValueError("repository not allowed for CI log inspection")
    if not isinstance(job_id, int) or isinstance(job_id, bool) or job_id < 1:
        raise ValueError("invalid job_id")
    raw = PR.gh(f"/repos/{source_repo}/actions/jobs/{job_id}/logs")
    text = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else str(raw)
    limit = FULL_LOG_CHARS if full else ERROR_EXCERPT_CHARS
    excerpt = ANSI_RE.sub("", text)[-limit:] if full else _extract_error_excerpt(text, limit=limit)
    scrubbed = errorlog.scrub(excerpt)
    if hasattr(PR, "leaks_secret") and PR.leaks_secret(scrubbed):
        return "(job log withheld because it appears to contain a secret)"
    return scrubbed


class _Flight:
    def __init__(self):
        self.done = threading.Event()
        self.payload = None
        self.error = None


def _job_excerpt(job):
    key = (job["repo"], int(job["id"]))
    completed = job.get("status") == "completed"
    if completed:
        with CACHE_LOCK:
            hit = LOG_CACHE.get(key)
            if hit is not None:
                LOG_CACHE.move_to_end(key)
                return hit
    excerpt = fetch_job_log(job["repo"], int(job["id"]), full=False)
    if completed:
        with CACHE_LOCK:
            LOG_CACHE[key] = excerpt
            while len(LOG_CACHE) > LOG_CACHE_MAX:
                LOG_CACHE.popitem(last=False)
    return excerpt


def _resolve_sha(repo, number, sha=None):
    if sha and re.fullmatch(r"[0-9a-fA-F]{7,40}", str(sha)):
        return str(sha)
    if PR:
        with PR.PRS_CONFIG_LOCK:
            for p in PR.PRS.get("data") or ():
                if p.get("repo") == repo and p.get("number") == number and p.get("sha"):
                    return p["sha"]
        meta = json.loads(PR.gh(f"/repos/{repo}/pulls/{number}"))
        head = (meta.get("head") or {}).get("sha")
        if head:
            return head
    raise ValueError(f"could not resolve head commit for {repo}#{number}")


def _parse_jobs_for_run(source_repo, run_id, workflow_name=""):
    """Fetch jobs and their steps for one workflow run via the GitHub App."""
    try:
        data = json.loads(PR.gh(f"/repos/{source_repo}/actions/runs/{run_id}/jobs?per_page=100"))
    except Exception as exc:
        errorlog.warn("github", "Reading CI workflow jobs failed", exc, repo=source_repo)
        return []
    now = time.time()
    jobs = []
    for j in (data.get("jobs") if isinstance(data, dict) else None) or []:
        if not isinstance(j, dict):
            continue
        steps_out = []
        current_step = None
        failed_steps = []
        done_steps = 0
        for s in j.get("steps") or []:
            if not isinstance(s, dict):
                continue
            st = str(s.get("status") or "").lower()
            conc = str(s.get("conclusion") or "").lower() or None
            sname = str(s.get("name") or "")[:160]
            if st == "completed":
                done_steps += 1
            steps_out.append({
                "number": s.get("number"),
                "name": sname,
                "status": st,
                "conclusion": conc,
                "started_at": s.get("started_at"),
                "completed_at": s.get("completed_at"),
                "duration_sec": _duration_sec(s.get("started_at"), s.get("completed_at"), now) if st in ("completed", "in_progress") else None,
            })
            if st == "in_progress":
                current_step = sname
            if conc in ("failure", "timed_out", "action_required"):
                failed_steps.append(sname)
        labels = [str(x) for x in (j.get("labels") or []) if isinstance(x, str)]
        runner = str(j.get("runner_name") or "") or (", ".join(labels[:2]) if labels else "")
        jobs.append({
            "id": j.get("id"),
            "run_id": run_id,
            "repo": source_repo,
            "workflow": workflow_name or "",
            "name": str(j.get("name") or "")[:160],
            "runner": runner[:80],
            "labels": labels[:4],
            "status": str(j.get("status") or "").lower(),
            "conclusion": str(j.get("conclusion") or "").lower() or None,
            "started_at": j.get("started_at"),
            "completed_at": j.get("completed_at"),
            "duration_sec": _duration_sec(j.get("started_at"), j.get("completed_at"), now) if j.get("started_at") else None,
            "html_url": j.get("html_url") or "",
            "current_step": current_step,
            "failed_steps": failed_steps,
            "step_progress": {"done": done_steps, "total": len(steps_out)},
            "steps": steps_out,
            "failed_tests": [],
            "error_tail": "",
        })
    return jobs


def inspect(repo, number, sha=None, include_logs=True, refresh=False):
    """Inspect live CI state for a pull request via the GitHub App."""
    if not PR or repo not in PR.REPOS:
        raise ValueError("unknown repository")
    if not isinstance(number, int) or isinstance(number, bool) or number < 1:
        raise ValueError("invalid pull request number")
    head = _resolve_sha(repo, number, sha=sha)
    cache_key = (repo, number, head, bool(include_logs))
    with CACHE_LOCK:
        hit = CACHE.get(cache_key)
        if hit and time.time() - hit[0] < (REFRESH_FLOOR if refresh else CACHE_TTL):
            return hit[1]
        flight = INFLIGHT.get(cache_key)
        leader = flight is None
        if leader:
            flight = INFLIGHT[cache_key] = _Flight()
    if not leader:
        if not flight.done.wait(FOLLOWER_WAIT_SEC):
            raise RuntimeError("timed out waiting for the CI read already in progress")
        if flight.error is not None:
            raise flight.error
        if flight.payload is None:
            raise RuntimeError("the CI read already in progress ended without a result")
        return flight.payload
    try:
        flight.payload = _inspect_fetch(repo, number, head, include_logs)
        return flight.payload
    except Exception as exc:
        flight.error = exc
        raise
    finally:
        with CACHE_LOCK:
            INFLIGHT.pop(cache_key, None)
        flight.done.set()


def _inspect_fetch(repo, number, head, include_logs):
    cache_key = (repo, number, head, bool(include_logs))
    statuses_out = []
    check_runs_out = []
    workflow_runs_out = []
    runs_to_fetch = {}  # (source_repo, run_id) -> workflow_name
    read_errors = []
    pr_meta = {}
    with PR.PRS_CONFIG_LOCK:
        for p in PR.PRS.get("data") or ():
            if p.get("repo") == repo and p.get("number") == number:
                pr_meta = {"title": str(p.get("title") or "")[:200], "branch": p.get("branch") or "", "base": p.get("base") or "", "url": p.get("url") or ""}
                break

    # 1. Commit statuses (includes public-ci/* mirror links)
    try:
        raw_statuses = PR.gh_keyed_pages(f"/repos/{repo}/commits/{head}/status?per_page=100", "statuses")
        for st in raw_statuses:
            ctx = str(st.get("context") or "")
            if not ctx or ctx.startswith("pr-review/"):
                continue
            state = str(st.get("state") or "").lower()
            desc = str(st.get("description") or "")[:240]
            url = str(st.get("target_url") or "")
            statuses_out.append({
                "context": ctx,
                "state": state,
                "description": desc,
                "target_url": url,
                "updated_at": st.get("updated_at"),
            })
            m = RUN_URL_RE.match(url)
            if m and _owner_allowed(m.group(1)):
                runs_to_fetch.setdefault((m.group(1), int(m.group(2))), ctx)
    except Exception as exc:
        read_errors.append("commit statuses: " + errorlog.scrub(str(exc))[:140])

    # 2. Check runs on the PR repo
    try:
        raw_checks = PR.gh_keyed_pages(f"/repos/{repo}/commits/{head}/check-runs?per_page=100", "check_runs")
        for cr in raw_checks:
            name = str(cr.get("name") or "")[:160]
            out_obj = cr.get("output") if isinstance(cr.get("output"), dict) else {}
            check_runs_out.append({
                "id": cr.get("id"),
                "name": name,
                "status": str(cr.get("status") or "").lower(),
                "conclusion": str(cr.get("conclusion") or "").lower() or None,
                "title": str(out_obj.get("title") or "")[:200],
                "summary": str(out_obj.get("summary") or "")[:600],
                "details_url": str(cr.get("details_url") or cr.get("html_url") or ""),
                "started_at": cr.get("started_at"),
                "completed_at": cr.get("completed_at"),
            })
    except Exception as exc:
        read_errors.append("check runs: " + errorlog.scrub(str(exc))[:140])

    # 3. Direct workflow runs on the PR repo
    try:
        wf_data = json.loads(PR.gh(f"/repos/{repo}/actions/runs?head_sha={head}&per_page=30"))
        wf_runs = (wf_data.get("workflow_runs") if isinstance(wf_data, dict) else None) or []
        # Skip superseded cancelled runs when a newer run exists for the same workflow name
        active_wf_names = {str(w.get("name") or "").lower() for w in wf_runs if str(w.get("conclusion") or "").lower() != "cancelled"}
        for w in wf_runs:
            if not isinstance(w, dict) or not w.get("id"):
                continue
            wname = str(w.get("name") or "")[:120]
            if str(w.get("conclusion") or "").lower() == "cancelled" and wname.lower() in active_wf_names:
                continue
            runs_to_fetch.setdefault((repo, int(w["id"])), wname)
            workflow_runs_out.append({
                "id": int(w["id"]),
                "repo": repo,
                "name": wname,
                "status": str(w.get("status") or "").lower(),
                "conclusion": str(w.get("conclusion") or "").lower() or None,
                "event": str(w.get("event") or ""),
                "run_attempt": w.get("run_attempt") or 1,
                "created_at": w.get("created_at"),
                "updated_at": w.get("updated_at"),
                "html_url": w.get("html_url") or "",
            })
    except Exception as exc:
        read_errors.append("workflow runs: " + errorlog.scrub(str(exc))[:140])

    # 4. Fetch jobs & steps for all discovered workflow runs (direct + public-CI mirror)
    all_jobs = []
    for (src_repo, run_id), wf_name in list(runs_to_fetch.items())[:12]:
        all_jobs.extend(_parse_jobs_for_run(src_repo, run_id, wf_name))

    # Deduplicate superseded cancelled jobs when a non-cancelled job with the same name exists
    active_job_names = {j["name"].lower() for j in all_jobs if j.get("conclusion") != "cancelled"}
    jobs = [j for j in all_jobs if j.get("conclusion") != "cancelled" or j["name"].lower() not in active_job_names]

    # 5. Fetch error log excerpts for failed jobs
    errors = []
    failed_jobs = [j for j in jobs if j.get("conclusion") in ("failure", "timed_out", "action_required")]
    if include_logs:
        for j in failed_jobs[:MAX_JOBS_WITH_LOGS]:
            if j.get("id") and j.get("repo"):
                try:
                    excerpt = _job_excerpt(j)
                except Exception as exc:
                    excerpt = "(could not fetch job log: " + errorlog.scrub(str(exc))[:140] + ")"
                j["error_tail"] = excerpt
                j["failed_tests"] = _extract_failed_tests(excerpt)
                errors.append({
                    "job": j["name"],
                    "workflow": j["workflow"],
                    "step": ", ".join(j["failed_steps"]) or "unknown step",
                    "repo": j["repo"],
                    "job_id": j["id"],
                    "html_url": j["html_url"],
                    "failed_tests": j["failed_tests"],
                    "excerpt": excerpt,
                })
    else:
        for j in failed_jobs:
            errors.append({
                "job": j["name"],
                "workflow": j["workflow"],
                "step": ", ".join(j["failed_steps"]) or "unknown step",
                "repo": j["repo"],
                "job_id": j["id"],
                "html_url": j["html_url"],
                "excerpt": "",
            })

    # Include failed check runs that aren't already represented as failed jobs
    failed_job_names = {j["name"].lower() for j in failed_jobs}
    for cr in check_runs_out:
        if cr["conclusion"] in ("failure", "timed_out", "action_required") and cr["name"].lower() not in failed_job_names:
            errors.append({
                "job": cr["name"],
                "workflow": "check-run",
                "step": cr["title"] or "check failed",
                "repo": repo,
                "job_id": None,
                "html_url": cr["details_url"],
                "excerpt": cr["summary"] or cr["title"] or "",
            })

    failed_wfs = {j["workflow"].lower() for j in failed_jobs}
    base_conflict = False
    for st in statuses_out:
        if PR.gate.conflicts_with_base(st):
            base_conflict = True
            continue
        if st["state"] in ("failure", "error") and st["context"].lower() not in failed_wfs:
            errors.append({
                "job": st["context"],
                "workflow": "status",
                "step": st["state"],
                "repo": repo,
                "job_id": None,
                "html_url": st["target_url"],
                "excerpt": st["description"],
            })

    items = jobs if jobs else (check_runs_out or [{"status": "completed" if s["state"] != "pending" else "in_progress",
                                                   "conclusion": "base_conflict" if PR.gate.conflicts_with_base(s) else ("failure" if s["state"] in ("failure", "error") else s["state"])}
                                                  for s in statuses_out])
    passed = sum(1 for x in items if x.get("conclusion") in ("success", "neutral", "skipped"))
    failed = sum(1 for x in items if x.get("conclusion") in ("failure", "timed_out", "action_required", "error"))
    running_n = sum(1 for x in items if x.get("status") == "in_progress")
    queued_n = sum(1 for x in items if x.get("status") in ("queued", "waiting", "requested", "pending"))
    is_running = running_n > 0 or queued_n > 0 or any(s["state"] == "pending" for s in statuses_out)

    if failed > 0 or errors:
        overall = "failure"
    elif is_running:
        overall = "pending"
    elif base_conflict:
        overall = "unknown"
    elif passed > 0:
        overall = "success"
    elif not items and not statuses_out:
        overall = "none"
    else:
        overall = "unknown"

    payload = {
        "repo": repo,
        "number": number,
        "sha": head,
        "pr": pr_meta,
        "overall": overall,
        "running": is_running,
        "summary": {"total": len(items), "passed": passed, "running": running_n, "queued": queued_n, "failed": failed},
        "workflow_runs": workflow_runs_out,
        "statuses": statuses_out,
        "check_runs": check_runs_out,
        "jobs": jobs,
        "errors": errors,
        "read_errors": read_errors,
        "checked_at": int(time.time()),
    }
    with CACHE_LOCK:
        CACHE[cache_key] = (time.time(), payload)
        if len(CACHE) > 200:
            oldest = sorted(CACHE, key=lambda k: CACHE[k][0])[:50]
            for k in oldest:
                CACHE.pop(k, None)
    return payload


def route_ci(query):
    """GET /review/api/ci?repo=<repo>&number=<n>[&sha=<sha>][&refresh=1][&logs=0|1]."""
    params = {k: v[0] for k, v in urllib.parse.parse_qs(query, keep_blank_values=True).items()}
    repo = params.get("repo") or ""
    if not PR or repo not in PR.REPOS:
        return 400, {"error": "unknown repository"}
    try:
        number = int(params.get("number") or "0")
    except ValueError:
        return 400, {"error": "invalid pull request number"}
    if number < 1:
        return 400, {"error": "invalid pull request number"}
    sha = params.get("sha") or None
    refresh = params.get("refresh") in ("1", "true", "yes")
    include_logs = params.get("logs", "1") not in ("0", "false", "no")
    try:
        return 200, inspect(repo, number, sha=sha, include_logs=include_logs, refresh=refresh)
    except ValueError as exc:
        return 400, {"error": str(exc)}
    except Exception as exc:
        errorlog.report("github", "Inspecting live CI status failed", exc, repo=repo, number=number)
        return 502, {"error": "Could not read live CI status: " + errorlog.scrub(str(exc))[:200]}


def route_log(query):
    """GET /review/api/ci/log?repo=<source_repo>&job_id=<id>."""
    params = {k: v[0] for k, v in urllib.parse.parse_qs(query, keep_blank_values=True).items()}
    repo = params.get("repo") or ""
    try:
        job_id = int(params.get("job_id") or "0")
    except ValueError:
        return 400, {"error": "invalid job_id"}
    try:
        text = fetch_job_log(repo, job_id, full=True)
        return 200, {"repo": repo, "job_id": job_id, "log": text}
    except ValueError as exc:
        return 400, {"error": str(exc)}
    except Exception as exc:
        errorlog.report("github", "Fetching CI job log failed", exc, repo=repo)
        return 502, {"error": "Could not fetch CI job log: " + errorlog.scrub(str(exc))[:200]}


ROUTES = {
    "/review/api/ci": route_ci,
    "/review/api/ci/log": route_log,
}
