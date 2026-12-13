"""Single-shot PR feedback offload: agents dump all fixes, disprovals, dismissals, and teaching lessons for a PR in one call.

An OpenCode free model parses the dump against the PR's real open findings and dispatches each validated action through disproval.route(),
replacing 5-15 serial MCP calls with 1 call and spending 0 Claude tokens.
"""
import json
import re
import threading
import time
import uuid

import disproval
import errorlog
import findings
import opencode_direct

PR = None
VALID_ACTIONS = ("resolve", "teach", "dismiss")
VALID_SCOPES = ("pr", "repo", "org")
MAX_DUMP_CHARS = 12000
MAX_ACTIONS = 40
MAX_JOBS = 60
MAX_CONCURRENT = 2
LLM_TIMEOUT = 45

_JOBS_LOCK = threading.Lock()
_JOBS = {}  # {job_id: dict}
_SLOTS = threading.BoundedSemaphore(MAX_CONCURRENT)
_ACTIVE = {}  # {(repo, number): job_id} guarded by _JOBS_LOCK

SYSTEM_PROMPT = """You are a strict JSON dispatcher for a PR Review System.
An agent has dumped all their fixes, disprovals, dismissals, and teaching notes for one pull request in a single block of text.
Your job is to map each note ONLY to the real open findings listed below.

RULES:
1. ONLY emit an action for a (model, finding_id) that EXACTLY matches one of the listed open findings. NEVER invent finding IDs or models.
2. Choose action:
   - "resolve": the agent says they fixed the finding in code/tests.
   - "teach": the agent disproves the finding AND explains why it is intentional or a false positive (especially when they mention a lesson/rule/convention). Set scope ("pr", "repo", or "org"; default "repo") and optional glob (e.g. "Radicle/**", or "" for default folder).
   - "dismiss": the agent says the finding is a duplicate, out-of-scope, or no longer relevant without needing a reusable lesson.
3. Keep "reason" concise, factual, and under 500 chars (preserve commit SHAs, file:line references, and concrete evidence from the dump).
4. If the dump mentions something that does not match any listed open finding, skip it.

Return ONLY valid JSON (no markdown fences, no extra prose):
{"actions": [{"model": "sonnet", "finding_id": "F1", "action": "resolve", "reason": "...", "scope": "repo", "glob": ""}]}"""


def pick_model(pr_mod, requested=""):
    models = getattr(pr_mod, "OPENCODE_MODELS", {}) or {}
    req = str(requested or "").strip()
    if req and req in opencode_direct.live(models):
        return req
    choices = opencode_direct.auto(models)
    for m in choices:
        if m.endswith("_free"):
            return m
    saved = pr_mod.load_settings().get("opencode_model") if hasattr(pr_mod, "load_settings") else ""
    if saved and saved in choices:
        return saved
    return next(iter(choices), "")


def _open_findings_for_pr(repo, number):
    rows = []
    valid = {}
    for model in findings.stored_models(repo, number):
        try:
            store = findings.load(repo, number, model)
        except Exception:
            continue
        for f in store.get("findings") or []:
            if not isinstance(f, dict):
                continue
            if f.get("status") not in ("open", "partial"):
                continue
            fid = str(f.get("id") or "").strip()
            if not fid:
                continue
            key = (model, fid)
            valid[key] = f
            rows.append({
                "model": model,
                "id": fid,
                "severity": f.get("severity") or "medium",
                "path": f.get("path") or "",
                "line": f.get("line") or 0,
                "title": str(f.get("title") or "")[:180],
            })
    return rows, valid


def _parse_actions(raw):
    text = str(raw or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text).strip()
    start, end = text.find("{"), text.rfind("}")
    if start >= 0 and end > start:
        text = text[start : end + 1]
    obj = json.loads(text)
    if not isinstance(obj, dict) or not isinstance(obj.get("actions"), list):
        raise ValueError("model did not return an actions list")
    return obj["actions"][:MAX_ACTIONS]


def process_bundle(pr_mod, repo, number, dump, user, agent=None, requested_model=""):
    model = pick_model(pr_mod, requested_model)
    if not model:
        raise RuntimeError("No OpenCode model is available on the server (retired and contributor models are not picked)")
    if not (hasattr(pr_mod, "configured") and pr_mod.configured().get("opencode")):
        raise RuntimeError("OpenCode API key is not configured on the server")

    open_rows, valid_map = _open_findings_for_pr(repo, number)
    if not open_rows:
        return {"ok": True, "repo": repo, "number": number, "parser_model": model, "applied": [], "skipped": [{"reason": "no open findings on this PR"}], "errors": []}

    findings_lines = [
        f"- model={r['model']} id={r['id']} [{r['severity']}] {r['path']}:{r['line']} - {r['title']}"
        for r in open_rows
    ]
    prompt = (
        f"Pull Request: {repo}#{number}\n\n"
        f"Real Open Findings ({len(open_rows)}):\n" + "\n".join(findings_lines) + "\n\n"
        f"Agent Feedback Dump:\n{str(dump or '')[:MAX_DUMP_CHARS]}\n"
    )
    while True:
        try:
            raw = opencode_direct.complete(prompt, SYSTEM_PROMPT, model, timeout=LLM_TIMEOUT, max_tokens=2000)
            break
        except opencode_direct.ModelGone:
            retired, model = model, pick_model(pr_mod, requested_model)
            if model in ("", retired):
                raise
    proposed = _parse_actions(raw)

    applied, skipped, errors = [], [], []
    seen = set()
    for item in proposed:
        if not isinstance(item, dict):
            continue
        f_model = str(item.get("model") or "").strip()
        fid = str(item.get("finding_id") or item.get("id") or "").strip().upper()
        action = str(item.get("action") or "").strip().lower()
        reason = str(item.get("reason") or "").strip()[:600]
        scope = str(item.get("scope") or "repo").strip().lower()
        glob_val = str(item.get("glob") or "").strip()[:200]

        if action not in VALID_ACTIONS:
            skipped.append({"model": f_model, "finding_id": fid, "reason": f"invalid action: {action}"})
            continue
        if (f_model, fid) not in valid_map:
            # Allow case-insensitive model match or unique fid match when unambiguous
            ci_match = [k for k in valid_map if k[0].lower() == f_model.lower() and k[1] == fid]
            if len(ci_match) == 1:
                f_model, fid = ci_match[0]
            else:
                uid_match = [k for k in valid_map if k[1] == fid]
                if len(uid_match) == 1:
                    f_model, fid = uid_match[0]
                else:
                    skipped.append({"model": f_model, "finding_id": fid, "reason": "not an open finding on this PR"})
                    continue
        if (f_model, fid) in seen:
            continue
        seen.add((f_model, fid))
        if scope not in VALID_SCOPES:
            scope = "repo"
        body = {
            "repo": repo,
            "number": number,
            "model": f_model,
            "id": fid,
            "action": action,
            "reason": reason,
            "via": "mcp",
            "_user": user,
        }
        if action == "teach":
            body["scope"] = scope
            if glob_val:
                body["glob"] = glob_val
        if agent:
            body["agent"] = agent
        try:
            code, resp = disproval.route(body)
            if code == 200:
                applied.append({"model": f_model, "finding_id": fid, "action": action, "reason": reason[:140]})
            else:
                errors.append({"model": f_model, "finding_id": fid, "action": action, "status": code, "error": (resp or {}).get("error", "failed")})
        except Exception as exc:
            errors.append({"model": f_model, "finding_id": fid, "action": action, "error": str(exc)[:200]})

    return {
        "ok": True,
        "repo": repo,
        "number": number,
        "parser_model": model,
        "applied": applied,
        "skipped": skipped,
        "errors": errors,
    }


def _store_job(job_id, info):
    with _JOBS_LOCK:
        _JOBS[job_id] = info
        if len(_JOBS) > MAX_JOBS:
            oldest = sorted(_JOBS.items(), key=lambda kv: kv[1].get("created_at", 0))[: len(_JOBS) - MAX_JOBS]
            for k, _ in oldest:
                _JOBS.pop(k, None)


def get_job(job_id):
    with _JOBS_LOCK:
        j = _JOBS.get(str(job_id or "").strip())
        return dict(j) if j else None


def _claim(repo, number, job_id):
    with _JOBS_LOCK:
        running = _ACTIVE.get((repo, number))
        if running:
            return 409, {"error": f"a feedback bundle for {repo}#{number} is already running", "already_running": True, "job_id": running}
        if not _SLOTS.acquire(blocking=False):
            return 429, {"error": f"{MAX_CONCURRENT} feedback bundles are already running, retry shortly"}
        _ACTIVE[(repo, number)] = job_id
    return None


def _release(repo, number):
    with _JOBS_LOCK:
        _ACTIVE.pop((repo, number), None)
    _SLOTS.release()


def handle_post(pr_mod, body):
    if not isinstance(body, dict):
        return 400, {"error": "expected a JSON object"}
    repo = str(body.get("repo") or "").strip()
    if repo not in getattr(pr_mod, "REPOS", ()):
        return 400, {"error": f"unknown repository: {repo}"}
    try:
        number = int(body.get("number") or 0)
    except (ValueError, TypeError):
        return 400, {"error": "number must be an integer"}
    if number <= 0:
        return 400, {"error": "number must be positive"}
    dump = str(body.get("dump") or body.get("notes") or "").strip()
    if not dump:
        return 400, {"error": "dump text is required"}
    if len(dump) > MAX_DUMP_CHARS:
        return 400, {"error": f"dump exceeds {MAX_DUMP_CHARS} characters"}
    user = str(body.get("_user") or "").strip()
    agent = str(body.get("agent") or "").strip()[:60] or None
    req_model = str(body.get("model") or "").strip()
    sync = bool(body.get("sync", False))

    job_id = "bnd_" + uuid.uuid4().hex[:12]
    refused = _claim(repo, number, job_id)
    if refused:
        return refused

    if sync:
        try:
            return 200, process_bundle(pr_mod, repo, number, dump, user=user, agent=agent, requested_model=req_model)
        except (ValueError, RuntimeError) as exc:
            return 502, {"error": str(exc)}
        finally:
            _release(repo, number)

    try:
        chosen = pick_model(pr_mod, req_model)
        _store_job(job_id, {"job_id": job_id, "state": "queued", "repo": repo, "number": number, "parser_model": chosen, "created_at": int(time.time())})

        def _run():
            try:
                _store_job(job_id, {"job_id": job_id, "state": "running", "repo": repo, "number": number, "parser_model": chosen, "created_at": int(time.time())})
                res = process_bundle(pr_mod, repo, number, dump, user=user, agent=agent, requested_model=req_model)
                _store_job(job_id, dict(res, job_id=job_id, state="done", finished_at=int(time.time())))
            except Exception as exc:
                errorlog.warn("review", "PR feedback bundle offload failed", exc, repo=repo, number=number)
                _store_job(job_id, {"job_id": job_id, "state": "error", "repo": repo, "number": number, "error": str(exc)[:240], "finished_at": int(time.time())})
            finally:
                _release(repo, number)

        threading.Thread(target=_run, name=f"bundle-{job_id}", daemon=True).start()
    except BaseException:
        _release(repo, number)
        raise
    return 202, {"ok": True, "queued": True, "job_id": job_id, "repo": repo, "number": number, "parser_model": chosen,
                 "note": "OpenCode free model is parsing your dump and dispatching resolutions/disprovals/lessons in the background."}
