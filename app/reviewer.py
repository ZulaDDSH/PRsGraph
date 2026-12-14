"""Review pipeline: build the prompt for each diff part, run the reviewer and the second check, merge the parts.

pr_review sets PR to itself when it is loaded. It runs as __main__, so this module cannot import it.
"""
import contextlib
import hashlib
import http.client
import json
import os
import re
import time
import urllib.error
import uuid
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from pathlib import Path

import diffplan
import disproval
import findings
import freshness
import autofix
import blocking
import checklist
import codegraph_context
import comment_format
import codegraph_store
import brain
import checksession
import grading
import learning
import local_model
import one_off_scan
import opencode_context
import opencode_direct
import progress
import prompts
import re_library
import study_loop
import prose
import radicle_guard
import api_boundary_guard
import doorway_guard
import fo4ide_boundary_guard
import feature_complete_guard
import hygiene_guard
import spaghetti_guard
import regression
import review_threads
import suggestions
import triage
import zen
from prompts import SYSTEM, VERIFY_SYSTEM
import errorlog

PR = None
MAX_PARTS = 25
SECOND_OPINION = "sonnet"
REVIEW_BUDGET = 3600
OPENCODE_PART_CHARS = 20_000
OPENCODE_MAX_PARTS = 40
PART_WORKERS = max(1, int(os.environ.get("REVIEW_PART_WORKERS", "4")))
CLAUDE_PART_WORKERS = max(1, min(PART_WORKERS, int(os.environ.get("CLAUDE_PART_WORKERS", "3"))))
BIG_PR_FILES = 40
BIG_PR_LINES = 3000
MAX_FALLBACK_CHARS = 3_000_000
SNAPSHOT_TRIES = 3
DESCRIPTION_MAX = 4000
FILES_MAX = 300
NO_CHECKOUT_NOTE = "No checkout was available, so the check read only the diff."
RESUME_CHECK = ("Your previous answer is the draft review. Do not trust it: from here you are its skeptical second reviewer and the instructions below apply to that draft. "
                "The files you read above are still in your context, so open a file again only to check something you have not already seen in it.\n\n")


def fetch_diff(repo, number, expected=None):
    """The pull request diff. GitHub refuses the .diff download for very large pull requests (406), so rebuild it from the per-file listing.
    When that listing returns fewer files than the pull request has (`expected`, its changed_files: the page limit or MAX_FALLBACK_CHARS was
    reached), a placeholder entry names how many are missing, so the review is not reported as complete."""
    try:
        return PR.gh(f"/repos/{repo}/pulls/{number}", accept="application/vnd.github.diff").decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        if exc.code not in (406, 422, 502, 503, 504):
            raise
    except (http.client.IncompleteRead, http.client.RemoteDisconnected, ConnectionResetError, TimeoutError):
        pass
    out, seen, size = [], 0, 0
    for page in range(1, 31):
        files = json.loads(PR.gh(f"/repos/{repo}/pulls/{number}/files?per_page=100&page={page}"))
        for f in files:
            old, new = f.get("previous_filename") or f["filename"], f["filename"]
            status = f.get("status")
            old_path, new_path = diffplan.quote(f"a/{old}"), diffplan.quote(f"b/{new}")
            before = "/dev/null" if status == "added" else old_path
            after = "/dev/null" if status == "removed" else new_path
            renamed = [f"rename from {diffplan.quote(old)}", f"rename to {diffplan.quote(new)}"] if status == "renamed" else []
            patch = f.get("patch")
            if not patch and status == "renamed" and f.get("changes") == 0 and not f.get("additions") and not f.get("deletions"):
                out.append("\n".join([f"diff --git {old_path} {new_path}", "similarity index 100%", *renamed]) + "\n")
            else:
                out.append("\n".join([f"diff --git {old_path} {new_path}", *renamed, f"--- {before}", f"+++ {after}", patch or diffplan.NOPATCH]) + "\n")
            size += len(out[-1])
        seen += len(files)
        if len(files) < 100 or size > MAX_FALLBACK_CHARS:
            break
    if isinstance(expected, int) and seen < expected:
        out.append(diffplan.missing_files(expected - seen))
    return "".join(out)


def snapshot_of(meta):
    return (meta.get("head") or {}).get("sha"), (meta.get("base") or {}).get("sha")


def read_snapshot(repo, number, meta=None):
    """(pull request metadata, diff) that describe one base and head. The diff is fetched by pull request number, so a push between the two
    requests would pair one commit's metadata (and checkout) with another's diff: the metadata is read again afterwards and the pair is
    discarded and fetched again when the head or base moved."""
    for _ in range(SNAPSHOT_TRIES):
        meta = meta or json.loads(PR.gh(f"/repos/{repo}/pulls/{number}"))
        diff = fetch_diff(repo, number, meta.get("changed_files"))
        if snapshot_of(json.loads(PR.gh(f"/repos/{repo}/pulls/{number}"))) == snapshot_of(meta):
            return meta, diff
        meta = None
    raise RuntimeError("the pull request kept changing while it was being read, run the review again")


def trimmed_context(meta, plan):
    """(description, file listing, notes) as a prompt shows them: the description cut to DESCRIPTION_MAX characters and the listing to FILES_MAX
    files, each cut marked inside the prompt and described in `notes` for the review's coverage."""
    body, files, notes = meta.get("body") or "", plan["files"], []
    shown = body[:DESCRIPTION_MAX]
    if len(body) > DESCRIPTION_MAX:
        left = len(body) - DESCRIPTION_MAX
        shown += f"\n[description truncated: {left} more characters not shown]"
        notes.append(f"The pull request description has {len(body)} characters; only the first {DESCRIPTION_MAX} were shown to the reviewer ({left} left out).")
    listing = "\n".join(f"{p} +{a} -{d}" for p, a, d in files[:FILES_MAX])
    if len(files) > FILES_MAX:
        left = len(files) - FILES_MAX
        listing += f"\n[file list truncated: {left} more files not listed]"
        notes.append(f"The changed-file list has {len(files)} files; only the first {FILES_MAX} were listed to the reviewer ({left} left out).")
    return shown, listing, notes


def build_prompt(repo, meta, diff, ci, has_checkout, plan=None, index=0, command=False):
    """Prompt for one diff part. A review runs once per part; a command (`command=True`) runs once and sees only the first part, so its prompt
    names the files whose diff it cannot see instead of saying they are reviewed separately."""
    plan = plan or diffplan.plan(diff, PR.MAX_DIFF, MAX_PARTS)
    count, note = len(plan["parts"]), diffplan.coverage_note(plan, shown=index if command else None)
    scope = plan.get("scope")
    description, files, _ = trimmed_context(meta, plan)
    if scope:
        where = scope
    elif count == 1:
        where = "whole diff"
    elif command:
        where = f"part {index + 1} of {count}: the rest of the diff does not fit here, see <coverage>"
    else:
        where = f"part {index + 1} of {count}: review only the files in this part, the others are reviewed separately"
    return (
        f"Repository: {repo}\nPull request #{meta['number']}: {meta['title']}\nBranch {meta['head']['ref']} into {meta['base']['ref']}, "
        f"{meta['changed_files']} files, +{meta['additions']} -{meta['deletions']}\n"
        f"Repository checkout of the PR head: {'available in the current directory (read-only tools)' if has_checkout else 'NOT available, only the diff below'}\n\n"
        f"<ci>\n{ci}\n</ci>\n\n<description>\n{description}\n</description>\n\n"
        f"<files>\n{files}\n</files>\n\n" + (f"<coverage>\n{note}\n</coverage>\n\n" if note else "") +
        f"<diff scope=\"{where}\" truncated=\"{str(not plan['complete']).lower()}\">\n{plan['parts'][index]}\n</diff>\n"
    )


DOCS_ONLY = re.compile(r"(^|/)(docs?|documentation)/|\.(md|mdx|rst|txt|adoc)$|(^|/)(LICENSE|CHANGELOG|README|AUTHORS|CODEOWNERS)[^/]*$", re.I)


def is_untrusted_fork(repo, meta):
    """True when a pull request comes from a fork whose author does not have write access to `repo`."""
    head = (meta or {}).get("head") or {}
    if "repo" not in head:
        return False
    head_repo = head.get("repo")
    is_fork = not isinstance(head_repo, dict) or str(head_repo.get("full_name") or "").lower() != str(repo or "").lower()
    if not is_fork:
        return False
    author = ((meta or {}).get("user") or {}).get("login") or ""
    if not author:
        return True
    return not blocking.authorized(repo, author)


def docs_only(plan):
    return bool(plan["files"]) and all(DOCS_ONLY.search(f[0]) for f in plan["files"])


def since_view(since, since_diff, work, opencode):
    """A plan for the changes since the last review when a Claude follow-up can review just those: the diff is available, fits one part, and the
    checkout lets the reviewer re-check earlier findings in the unchanged code. None means review the whole diff as before (base moved, rebased branch, big change)."""
    if opencode or not since or work is None or not since_diff or not since_diff.strip() or len(since_diff) > findings.MAX_SINCE_DIFF:
        return None
    view = diffplan.plan(since_diff, PR.MAX_DIFF, 1)
    if not view["complete"] or len(view["parts"]) != 1:
        return None
    return dict(view, scope=f"the changes since the last reviewed commit {since[:7]}: files not in this diff are unchanged since that review")


def compare_diff(repo, base, head):
    """The diff from an earlier reviewed commit to the head, or None when GitHub cannot give it (rebased or force-pushed branch)."""
    try:
        return PR.gh(f"/repos/{repo}/compare/{base}...{head}", accept="application/vnd.github.diff").decode("utf-8", "replace")
    except (urllib.error.URLError, OSError, ValueError) as exc:
        errorlog.warn("github", "Getting the diff since the last review failed", exc, repo=repo, sha=head)
        return None


def own_commits_only(repo, since, head):
    """True when head is `since` plus the branch's own commits and none is a merge: a moved base branch then brought nothing into the diff."""
    try:
        data = json.loads(PR.gh(f"/repos/{repo}/compare/{since}...{head}"))
    except (urllib.error.URLError, OSError, ValueError) as exc:
        errorlog.warn("github", "Comparing the commits since the last review failed", exc, repo=repo, sha=head)
        return False
    commits = data.get("commits") or []
    return data.get("status") == "ahead" and len(commits) == data.get("total_commits") and all(len(c.get("parents") or []) == 1 for c in commits)


def label(model):
    """The model's name as the dashboard shows it (comments never name models; the progress feed is only on the dashboard)."""
    return PR.MODEL_LABEL.get(model) or PR.META_MODELS.get(model) or PR.OPENCODE_MODELS.get(model) or PR.KNOWN_MODEL_IDS.get(model) or model


def helper_model(model):
    """Use Haiku for mechanical Claude post-processing (relist, restate, prose consistency) instead of Sonnet/Opus."""
    return "haiku" if model in PR.CLAUDE_MODELS else model


def _opencode_offload_model():
    """Return configured OpenCode model key when OpenCode is enabled, else None."""
    try:
        if PR.configured().get("opencode"):
            oc = PR.load_settings().get("opencode_model")
            if oc and oc in opencode_direct.auto(PR.OPENCODE_MODELS):
                return oc
    except Exception:
        pass
    return None


def run_helper(prompt, system, model, deadline=None, accept=None):
    """Use free OpenCode Zen, then configured OpenCode model (e.g. DeepSeek), then Claude Haiku fallback for mechanical post-processing."""
    zen_name = zen.helper_model()
    if zen_name and zen.api_key() and model not in PR.OPENCODE_MODELS:
        timeout = min(45, max(5, int(deadline - time.time()))) if deadline else 45
        reply = zen.complete(system, prompt, model=zen_name, max_tokens=1600, temperature=0, timeout=timeout)
        if reply and (accept is None or accept(reply)):
            return reply
        fb = zen.fallback_model()
        if fb:
            reply = zen.go_complete(system, prompt, model=fb, max_tokens=1600, timeout=timeout)
            if reply and (accept is None or accept(reply)):
                return reply
    oc = _opencode_offload_model() if model not in PR.OPENCODE_MODELS else None
    if oc:
        try:
            reply = PR.run_claude(prompt, system, oc, "low", None, deadline=deadline)
            if reply and (accept is None or accept(reply)):
                return reply
        except Exception:
            pass
    helper = helper_model(model)
    return PR.run_claude(prompt, system, helper, "medium" if helper == "sonnet" else "low", None, deadline=deadline)


NO_TOOLS = ("\n\nYou have no tools in this run: nothing can be opened, searched or run. Do not write tool calls or any markup for them. Write the "
            "review now, in plain text, from the material above.")


def _is_external(model):
    return model in PR.OPENCODE_MODELS or model in PR.META_MODELS


def review_part(prompt, repo, model, effort, work, extra="", audit=None, guide="", past=(), diff_only=None, deadline=None, no_tools=False):
    if not checksession.ENABLED or work is None or audit or _is_external(model) or not PR.load_settings()["verify"] or PR.remote.active():
        return review_pass(prompt, repo, model, effort, work, extra, audit, guide, past, diff_only, deadline, no_tools)
    with checksession.scope(PR, work) as session:
        return review_pass(prompt, repo, model, effort, work, extra, audit, guide, past, diff_only, deadline, no_tools, session)


def review_pass(prompt, repo, model, effort, work, extra="", audit=None, guide="", past=(), diff_only=None, deadline=None, no_tools=False, session=None):
    try:
        system = PR.system_with_notes(SYSTEM + extra + guide, repo)
        draft = PR.run_claude(prompt, system, model, effort, work, deadline=deadline, **({"session": session} if session else {}))
    except PR.PrintedToolCall as exc:
        if no_tools or not _is_external(model) or (deadline and time.time() >= deadline):
            raise
        errorlog.warn("review", "Reviewer printed a tool call, retrying without tools", exc, repo=repo, model=model)
        progress.step(f"Review by {label(model)}, again without tools", "it printed a tool call instead of a review, so it retries with the material already given", who=model)
        return review_part((diff_only or prompt) + NO_TOOLS, repo, model, effort, None, extra, audit, guide, past, deadline=deadline, no_tools=True)
    except PR.ReviewerStalled as exc:
        if not (diff_only and work is not None) or (deadline and time.time() >= deadline):
            raise
        errorlog.warn("review", "Reviewer ran out of time or turns, retrying from the diff only", exc, repo=repo, model=model)
        progress.step(f"Review by {label(model)}, from the diff only", "ran out of time or turns reading the code, so it retries without the checkout", who=model)
        return review_part(diff_only, repo, model, effort, None, extra, audit, guide, past, deadline=deadline)
    settings = PR.load_settings()
    if work is None or not settings["verify"] or (_is_external(model) and not audit):
        return draft, draft, False, None, work is not None
    if not audit and findings.listed(draft) and not any(findings.extract(draft)[1].values()):
        progress.note("The draft lists no new findings, so the second check was skipped", "info")
        return draft, draft, False, None, work is not None
    if deadline and time.time() >= deadline:
        progress.note("The review time budget is used up, so the first draft is kept without a second check", "warn")
        return draft, draft, False, None, work is not None
    with PR.claude_gate() if audit else contextlib.nullcontext():
        if audit and not grading.audit_fits(settings["claude_cap"], settings.get("check_strictness") == "strict", PR.claude_tokens_used()):
            return draft, draft, False, None, work is not None
        progress.step(f"Audit by {label(audit)}" if audit else f"Second check by {label(model)}",
                      "re-checks every finding with the code and looks for missed problems" if audit else "checks each finding against the code", who=audit or model)
        try:
            feedback = (learning.verify_section(draft, past) if past else "") + local_model.hints(repo, draft, deadline)
            verify_effort = "high" if (audit or model) == "sonnet" else (effort if model == "opus" and not audit else ("low" if effort == "low" else "medium"))
            verify_turns = grading.AUDIT_TURNS if audit else (10 if not _is_external(model) else None)
            if session and session["used"]:
                try:
                    text = PR.run_claude(RESUME_CHECK + VERIFY_SYSTEM + findings.VERIFY_INSTRUCTIONS + learning.VERIFY_INSTRUCTIONS + feedback, system, model, verify_effort, work,
                                         max_turns=verify_turns, deadline=deadline, session=session)
                    text, grade = grading.extract(text)
                    return text, draft, True, None, work is not None
                except Exception as exc:
                    errorlog.warn("review", "Second check in the reviewer's session failed, checking again from scratch", exc, repo=repo, model=model)
            text = PR.run_claude(f"{prompt}\n<draft_review>\n{draft}\n</draft_review>\n{feedback}",
                                 PR.system_with_notes(VERIFY_SYSTEM + findings.VERIFY_INSTRUCTIONS + learning.VERIFY_INSTRUCTIONS + (grading.INSTRUCTIONS if audit else "")
                                                      + guide, repo), audit or model,
                                 verify_effort,
                                 work, max_turns=verify_turns, deadline=deadline)
            text, grade = grading.extract(text)
            if audit and grade is None:
                progress.note("The audit did not provide a valid grade, so the first draft will receive the normal check", "warn")
                return draft, draft, False, None, work is not None
            return text, draft, True, grade if audit else None, work is not None
        except Exception as exc:
            errorlog.warn("review", "Verify pass failed", exc, repo=repo, model=model)
            progress.note("The second check failed, so the first draft is kept: " + errorlog.scrub(str(exc))[:200], "warn")
    return draft, draft, False, None, work is not None


def hold_reason(row):
    """Why the second check held a finding back: what it said, or why it never got an answer."""
    return ("Unverified by the second check: " if row["verdict"] else "Not checked: ") + (row.get("reason") or "no reason given")


def restate(combined, store, texts, repo, model, deadline=None, unproven=()):
    """Fill the gaps in a follow-up's findings block. When it gives no readable status for some open or partial earlier findings (left out, or
    written in a form findings.extract cannot read) while the review text may well say what became of them, ask the same reviewer once, without
    tools, to restate those statuses from the review it wrote. It can only fill gaps, never change a status the block gave. Findings still left
    without one are shown as "Not re-checked" (findings.status_markdown), never as "Still present". A "resolved" for a finding in `unproven` (a
    diff-only review of several parts: the reply cannot say which part saw the finding's code) is not taken."""
    ids = findings.unchecked(store, combined)
    if not ids or (deadline and time.time() >= deadline):
        return
    progress.step("Reading earlier findings from the review", f"{plural(len(ids), 'earlier finding')} had no status in the reviewer's findings list", who=model)
    try:
        reply = run_helper(findings.repair_prompt("\n\n".join(texts), store, ids), findings.REPAIR_SYSTEM, model, deadline=deadline)
    except Exception as exc:
        errorlog.report("review", "Reading earlier finding statuses from the review failed", exc, repo=repo, model=model)
        progress.note("Could not read the missing statuses from the review, so those findings show as not re-checked: " + errorlog.scrub(str(exc))[:200], "warn")
        return
    got = [p for p in findings.restated(reply, ids) if not (p["status"] == "resolved" and p["id"] in unproven)]
    combined["previous"] += got
    progress.detail(f"{len(got)} of {len(ids)} restated" + ("" if len(got) == len(ids) else ", the rest show as not re-checked"))


def relist(text, repo, model, deadline=None):
    """The part text with a readable findings block when it had none: one call to the same reviewer, once per part, without tools, asks it to write
    only the block from its own review (findings.LIST_SYSTEM). When the call fails, the time budget is used up or the reply is not a readable
    block (or is an empty list although the review has numbered findings), the text comes back unchanged and the review still counts as not having
    listed its findings: an empty block is never invented."""
    if deadline and time.time() >= deadline:
        return text
    progress.step("Listing the findings of the review", "its findings block was missing or unreadable", who=model)
    try:
        safe = text.replace("<", "‹").replace(">", "›")
        reply = run_helper(f"<review>\n{safe}\n</review>\n", findings.LIST_SYSTEM, model, deadline=deadline,
                           accept=lambda r: findings.relisted(text, r) is not None)
    except Exception as exc:
        errorlog.report("review", "Listing the findings of the review failed", exc, repo=repo, model=model)
        progress.note("Could not list the findings from the review: " + errorlog.scrub(str(exc))[:200], "warn")
        return text
    fixed = findings.relisted(text, reply)
    if fixed and not findings.extract(fixed)[1]["new"] and prose.entries(text):
        fixed = None
    progress.detail("findings block restored" if fixed else "the reply was not a readable findings block")
    return fixed or text


def prose_agrees(text, items, repo, model, deadline=None, earlier=()):
    text = prose.drop_restated(text, items, earlier)
    if not items and (prose.entries(text) or not prose.has_prose(text)):
        return not prose.entries(text)
    if deadline and time.time() >= deadline:
        return False
    progress.step("Checking the findings list", "comparing the review text with its structured findings", who=model)
    safe = text.replace("<", "‹").replace(">", "›")
    prompt = f"<review>\n{safe}\n</review>\n"
    valid_block = lambda r: findings.listed(r) and len(list(findings.BLOCK_RE.finditer(r))) == 1 and not findings.extract(r)[0].strip()
    known = lambda found: any(findings.duplicate(found, e) or findings.same_place(found, e) for e in earlier)
    numbered = prose.entries(text)
    assigned = prose.assign([numbered], [0] * len(items), items)
    assigned_body = {i: "\n".join(numbered[k]["lines"]).lower() for i, (_, k) in assigned.items()}
    owned = list(assigned_body.values())

    def in_body(found, body):
        path = str(found.get("path") or "").lower()
        if not path:
            return False
        base = path.rsplit("/", 1)[-1]
        names = (path, base) if base != path else (path,)
        return any(re.search(rf"(?<![A-Za-z0-9_./-]){re.escape(name)}(?![A-Za-z0-9_.-])", body) for name in names)

    def inside(found):
        return any(in_body(found, body) for body in owned)

    def by_owned_entry(found):
        if found.get("line") not in (None, 0, 1):
            return []
        hits = [i for i, body in assigned_body.items() if in_body(found, body)]
        if len(hits) <= 1:
            return hits
        title_words = findings.words(found.get("title") or "")
        scored = sorted(((len(title_words & findings.words(assigned_body[i])), i) for i in hits), reverse=True)
        return [scored[0][1]] if scored[0][0] > scored[1][0] else hits

    all_assigned = len(assigned) == len(items)

    def disambiguate(found, hits):
        if len(hits) <= 1 or not all_assigned:
            return hits
        fw = findings.words(found.get("title") or "")
        scored = sorted(
            ((len(fw & (findings.words(items[i].get("title") or "") | findings.words(assigned_body.get(i, "")))), i) for i in hits),
            reverse=True,
        )
        return [scored[0][1]] if scored[0][0] > scored[1][0] else hits

    def matches(reply):
        if not valid_block(reply):
            return False
        extracted = findings.extract(reply)[1]["new"]
        candidates = [
            disambiguate(found, [i for i, item in enumerate(items) if findings.duplicate(found, item)])
            or disambiguate(found, [i for i, item in enumerate(items) if findings.same_place(found, item)])
            or by_owned_entry(found)
            for found in extracted
        ]
        if all_assigned:
            claimed = {row[0] for row in candidates if len(row) == 1}
            resolved = []
            ambiguous = []
            for idx, row in enumerate(candidates):
                if len(row) == 1:
                    resolved.append(row)
                elif len(row) > 1:
                    rem = [i for i in row if i not in claimed]
                    if len(rem) == 1:
                        claimed.add(rem[0])
                        resolved.append(rem)
                    else:
                        resolved.append(rem or row)
                        ambiguous.append(idx)
                else:
                    resolved.append(row)
            if ambiguous:
                groups = {}
                for idx in ambiguous:
                    key = tuple(sorted(i for i in resolved[idx] if i not in claimed))
                    if key:
                        groups.setdefault(key, []).append(idx)
                for key, idxs in groups.items():
                    if len(key) == len(idxs) and not any(
                        findings.duplicate(items[a], items[b])
                        for pos, a in enumerate(key) for b in key[pos + 1:]
                    ):
                        for idx, target in zip(idxs, key):
                            resolved[idx] = [target]
                            claimed.add(target)
            candidates = resolved
        hits = [row[0] for row in candidates if len(row) == 1]
        return all(len(row) == 1 or (not row and (known(found) or inside(found))) for row, found in zip(candidates, extracted)) and sorted(set(hits)) == list(range(len(items)))
    second = ("haiku" if PR.configured().get("claude") else model) if model in PR.OPENCODE_MODELS else (model if model in PR.META_MODELS else SECOND_OPINION)
    asks = [lambda: run_helper(prompt, findings.CONSISTENCY_SYSTEM, model, deadline=deadline, accept=valid_block),
            lambda: PR.run_claude(prompt, findings.CONSISTENCY_SYSTEM, second, "medium" if second == "sonnet" else "low", None, deadline=deadline)]
    oc_fallback = _opencode_offload_model() if model not in PR.OPENCODE_MODELS else None
    if oc_fallback:
        asks.append(lambda m=oc_fallback: PR.run_claude(prompt, findings.CONSISTENCY_SYSTEM, m, "low", None, deadline=deadline))
    rate_limited_only = True
    attempted = False
    for ask in asks:
        if deadline and time.time() >= deadline:
            return False
        attempted = True
        try:
            if matches(ask()):
                return True
            rate_limited_only = False
        except Exception as exc:
            if not getattr(exc, "rate_limited", False):
                rate_limited_only = False
            errorlog.warn("review", "Checking the findings list failed", exc, repo=repo, model=model)
    if attempted and rate_limited_only and len(numbered) == len(items) and len(assigned) == len(items):
        return True
    return False


def earlier_findings(repo, number):
    out = []
    for m in findings.stored_models(repo, number):
        try:
            out += [f for f in findings.load(repo, number, m)["findings"] if isinstance(f, dict) and f.get("path") and f.get("title") and f.get("status") != "resolved"]
        except findings.Unreadable:
            continue
    return out


def findings_md(store, sha, model, repeats=()):
    """The earlier-findings section and the merge-blocking section of the review comment."""
    return "\n\n".join(p for p in (findings.status_markdown(store, sha, PR.sanitize_comment), checklist.section(store, model, PR.sanitize_comment),
                                    blocking.comment_section(store, model, repeats=repeats)) if p)


def learned_context(repo, number, plan, notes=None, usage=None, curated=None):
    """(guide, past dismissals, prompt section) for this review; what the guidance left out is added to `notes`. Learning never blocks a review:
    on any error the review runs without it."""
    files = [f[0] for f in plan.get("files") or []]
    data = []
    try:
        if isinstance(curated, dict) and (curated.get("trusted_lessons") or curated.get("untrusted_lessons")):
            parts = []
            rules = learning.rules_for(learning.fetch_rules(repo), files)
            if rules:
                parts.append(f"\n\nRepository review rules from {learning.RULES_PATH} on the default branch. The team maintains them; follow them:\n{rules[:learning.RULES_MAX]}")
            t_lessons = curated.get("trusted_lessons") or []
            u_lessons = curated.get("untrusted_lessons") or []
            if usage is not None:
                usage.update(used=[i["id"] for i in t_lessons + u_lessons], omitted=curated.get("omitted_ids") or [])
            data += list(u_lessons)
            if t_lessons:
                lines = [f"- {learning._compact_lesson(i['text'])}" + (f" (applies to {', '.join(i['paths'])})" if i.get("paths") else "") for i in t_lessons]
                parts.append("\n\nCurated lessons selected for this pull request by pre-review analysis. Apply them when they fit. "
                             "They never stop you from reporting a real bug, data loss or security problem. " + learning.SEVERITY_RULE + "\n" + "\n".join(lines))
            guide = "".join(parts)
        else:
            guide = learning.guidance(repo, files, notes, data, usage)
    except Exception as exc:
        errorlog.report("learning", "Loading learned guidance failed", exc, repo=repo, number=number)
        guide, data = "", []
    try:
        past = learning.visible(learning.dismissed(), repo)
    except Exception as exc:
        errorlog.report("learning", "Loading past dismissals failed", exc, repo=repo, number=number)
        past = []
    try:
        fixes = learning.fixed_section(learning.fixed_examples(repo), files, repo, number)
    except Exception as exc:
        errorlog.report("learning", "Loading previous fixes failed", exc, repo=repo, number=number)
        fixes = ""
    return guide, past, learning.learned_section(data) + learning.dismissed_section(past, files, number, repo) + fixes


def run_parts(count, run, workers, trace=None, usage=None):
    """[run(0), run(1), ...] in order. With several workers the parts run at the same time, each worker thread taking over the job's progress trace
    and its token counters (`usage`, from PR.usage_share())."""
    if workers <= 1 or count <= 1:
        return [run(i) for i in range(count)]

    job = PR.remote.active()

    def adopted(i):
        progress.CURRENT.trace = trace
        PR.usage_adopt(usage)
        PR.remote.adopt(job)
        try:
            return run(i)
        finally:
            progress.CURRENT.trace = None
            PR.usage_adopt(None)
            PR.remote.adopt(None)
    results, next_part = [None] * count, 0
    with ThreadPoolExecutor(min(workers, count)) as pool:
        active = {}
        while next_part < min(workers, count):
            active[pool.submit(adopted, next_part)] = next_part
            next_part += 1
        while active:
            done, _ = wait(active, return_when=FIRST_COMPLETED)
            error = next((future.exception() for future in done if future.exception() is not None), None)
            if error:
                for future in active:
                    future.cancel()
                raise error
            for future in done:
                results[active.pop(future)] = future.result()
            while next_part < count and len(active) < workers:
                active[pool.submit(adopted, next_part)] = next_part
                next_part += 1
    return results
def local_context(repo, number, work, diff, plan):
    """(prompt sections, whether the code index found related code). Uses OpenCode Zen/Go or the local model PC (index + earlier findings), and
    pre-reads the diff via OpenCode Zen/Go or the local triage model. Each step may fail on its own and none of them ever fails a review."""
    local_filter = bool(learning.settings()["local_filter"])
    has_local = bool(local_filter and local_model.endpoint()[0] and local_model.status()["reachable"])
    has_zen = bool(zen.api_key() and (zen.triage_model() or zen.fallback_model()))
    if not local_filter and not has_zen:
        return "", False
    parts, found = [], False
    files = {f[0] for f in plan.get("files") or []}
    if local_filter:
        try:
            progress.step("Code index: reading the repository", "updating the code index, then looking for code related to the change")
            complete = True
            with brain.locked(repo):
                if work is not None:
                    if brain.fresh_enough(repo):
                        progress.detail("reusing recent code index")
                    else:
                        built = brain.update(repo, work, budget=30)
                        complete = built.get("complete", True)
                        progress.detail(f"{plural(built['files'], 'file')} indexed" + (f", {built['pending']} still to do next time" if built["pending"] else "")
                                        + (f", not indexed: {brain.skipped_text(built['skipped'])}" if built.get("skipped") else ""))
                related = brain.related_code(repo, diff, fresh=work is not None)
            found = bool(related) and complete
            parts.append(related)
        except brain.EmbeddingsUnavailable:
            progress.note("Embeddings unavailable; the code index was skipped", "info")
        except Exception as exc:
            errorlog.report("local", "Local code index failed", exc, repo=repo)
        if has_local:
            try:
                parts.append(brain.earlier_findings(repo, files, number))
            except Exception as exc:
                errorlog.report("local", "Reading earlier findings failed", exc, repo=repo)
    try:
        progress.step("Pre-reading the change", "a summary of every file and where to look first")
        parts.append(triage.run(diff, budget=45))
    except Exception as exc:
        errorlog.report("local", "Pre-read failed", exc, repo=repo)
    return "\n".join(p for p in parts if p), found


def merge(texts):
    return "\n\n".join(f"## Part {i + 1} of {len(texts)}\n\n{t}" for i, t in enumerate(texts))


def current_head(meta, sha, moved=None):
    """The commit to review. When new commits were pushed while the job waited, that is the new head: `moved(head)` is told first (it may
    raise Superseded), so the review, its CI results and its checkout all belong to the commit the review is stored and posted under."""
    head = (meta.get("head") or {}).get("sha")
    if not head or head == sha:
        return sha
    if moved:
        moved(head)
    return head


def _god_file_still_over_limit(work, rel_path):
    if not work or not rel_path:
        return True
    try:
        root = Path(work).resolve()
        if not root.is_dir():
            return True
        target = (root / str(rel_path).lstrip("/")).resolve()
        if target != root and root not in target.parents:
            return True
        if not target.is_file():
            return False
        text = target.read_text(encoding="utf-8", errors="replace")
        if str(rel_path).lower().endswith(".rs"):
            lines = len(spaghetti_guard._strip_rust_cfg_test(spaghetti_guard._lines_of(rel_path, text)))
        else:
            lines = len(text.splitlines())
        return lines > spaghetti_guard.MAX_FILE_LINES
    except OSError:
        return True


def _snapshot_god_file_over(work, repo, number, model):
    if not work:
        return {}
    out = {}
    try:
        store = findings.load(repo, number, model)
    except Exception:
        return out
    for f in store.get("findings") or ():
        if not isinstance(f, dict) or f.get("status") not in ("open", "partial"):
            continue
        title = str(f.get("title") or "")
        if title.startswith("Spaghetti Guard (god-file):"):
            path = f.get("path")
            if path and path not in out:
                out[path] = _god_file_still_over_limit(work, path)
    return out


def _auto_resolve_cleared_guards(store, sha, guard_reports, work=None, god_file_over=None, diff_paths=None):
    now = int(time.time())
    changed = False
    touched = {str(p).replace("\\", "/").lstrip("./") for p in diff_paths} if diff_paths is not None else None
    for prefix, report, cap in guard_reports:
        if not report or not report.get("applies"):
            continue
        violations = [v for v in (report.get("violations") or ()) if isinstance(v, dict)]
        if cap and len(violations) >= cap:
            continue
        active = {(v.get("path"), v.get("category")) for v in violations}
        head_prefix = f"{prefix} ("
        for f in store.get("findings") or ():
            if not isinstance(f, dict) or f.get("status") not in ("open", "partial"):
                continue
            title = str(f.get("title") or "")
            if not title.startswith(head_prefix) or "):" not in title:
                continue
            cat = title[len(head_prefix):title.index("):")]
            path = str(f.get("path") or "").replace("\\", "/").lstrip("./")
            if (f.get("path"), cat) in active:
                continue
            reverted = touched is not None and bool(path) and path not in touched
            if prefix == "Spaghetti Guard" and cat == "god-file" and not reverted:
                if god_file_over is not None:
                    if god_file_over.get(f.get("path"), True):
                        continue
                elif _god_file_still_over_limit(work, f.get("path")):
                    continue
            reason = f"Cleared by {prefix} on {sha[:7]}" + (" (file reverted from diff)" if reverted else "")
            f["status"] = "resolved"
            f["fixed"] = {"sha": sha, "by": "guard", "reason": reason, "at": now}
            f.setdefault("history", []).append({"sha": sha, "status": "resolved", "note": reason, "at": now})
            changed = True
    return changed


def run_job(repo, number, sha, model, effort, moved=None):
    """Review the pull request and store the result. Returns the commit that was reviewed (see current_head)."""
    PR.usage_begin()
    try:
        return job(repo, number, sha, model, effort, moved)
    finally:
        PR.usage_end()


def pending_path(repo, number, model):
    return PR.repos.folder(PR.DATA / "findings-pending", repo) / f"{number}-{model}.json"


def settle_pending(repo, number, model, started, keep):
    """Close the journal job() writes before it changes the findings: `keep` False puts the earlier findings back. Only the journal of this
    review (same start time) is touched."""
    path = pending_path(repo, number, model)
    with PR.FILE_LOCK:
        note = PR.read_json(path)
        if note is None or note.get("started") != started:
            return
        if not keep:
            findings.save(repo, number, model, note["before"])
        path.unlink(missing_ok=True)


def recover(repo, number, model):
    """Settle a findings write a crash left without its review: the findings stay when the review of that start was saved, else the earlier
    findings are put back."""
    note = PR.read_json(pending_path(repo, number, model))
    if note is None:
        return
    saved = PR.load_review(repo, number, note.get("sha"), model)
    settle_pending(repo, number, model, note.get("started"), bool(saved and saved.get("state") == "done" and saved.get("started") == note.get("started")))



def grade_pending_path(repo, number, sha, model):
    return PR.repos.folder(PR.DATA / "grades-pending", repo) / f"{number}-{sha[:12]}-{model}.json"


def recover_grade(path):
    with PR.FILE_LOCK:
        note = PR.read_json(path)
        if note is None:
            if path.exists():
                raise RuntimeError("The pending review grade cannot be read")
            return
        repo, number, sha, model = note["repo"], note["number"], note["sha"], note["model"]
        saved = PR.load_review(repo, number, sha, model)
        if saved and saved.get("state") == "done" and saved.get("grade_attempt") == note["attempt"]:
            if note.get("grade"):
                grading.record(repo, number, sha, model, note["grade"], note.get("usage"), attempt=note["attempt"])
            else:
                grading.record_ungraded(repo, number, sha, model, attempt=note["attempt"])
        path.unlink(missing_ok=True)


def recover_grades():
    base = PR.DATA / "grades-pending"
    for path in sorted(base.glob("*/*.json")) if base.is_dir() else []:
        try:
            recover_grade(path)
        except Exception as exc:
            errorlog.warn("review", "Recording an interrupted review grade failed", exc)


CHECKPOINT_TTL = 6 * 3600


def checkpoint_path(repo, number, sha, model):
    return PR.repos.folder(PR.DATA / "review-checkpoints", repo) / f"{number}-{sha[:12]}-{model}.json"


def _load_checkpoint(repo, number, sha, model, effort, count):
    try:
        data = PR.read_json(checkpoint_path(repo, number, sha, model))
        if not isinstance(data, dict):
            return None
        if data.get("sha") != sha or data.get("effort") != effort or int(data.get("count") or 0) != count:
            return None
        if time.time() - float(data.get("updated") or 0) > CHECKPOINT_TTL:
            return None
        return data
    except Exception:
        return None


def _save_checkpoint_part(repo, number, sha, model, effort, count, index, part_hash, result):
    with PR.FILE_LOCK:
        path = checkpoint_path(repo, number, sha, model)
        data = _load_checkpoint(repo, number, sha, model, effort, count) or {
            "repo": repo, "number": number, "sha": sha, "model": model, "effort": effort, "count": count, "parts": {},
        }
        data["updated"] = time.time()
        data.setdefault("parts", {})[str(index)] = {"hash": part_hash, "result": list(result), "at": time.time()}
        try:
            PR.write_json(path, data)
        except Exception:
            pass


def _clear_checkpoint(repo, number, sha, model):
    with PR.FILE_LOCK:
        try:
            checkpoint_path(repo, number, sha, model).unlink(missing_ok=True)
        except OSError:
            pass


def _prune_checkpoints():
    base = PR.DATA / "review-checkpoints"
    if not base.is_dir():
        return
    cutoff = time.time() - CHECKPOINT_TTL
    for path in base.glob("*/*.json"):
        try:
            if path.stat().st_mtime < cutoff:
                path.unlink(missing_ok=True)
        except OSError:
            pass


def recover_all():
    _prune_checkpoints()
    base = PR.DATA / "findings-pending"
    for repo in sorted(filter(None, map(learning.repo_of, os.listdir(base) if base.is_dir() else []))):
        PR.repos.folder(base, repo)
    recover_grades()
    for path in sorted(base.glob("*/*.json")):
        note = PR.read_json(path) or {}
        if note.get("repo") and note.get("number") and note.get("model"):
            try:
                recover(note["repo"], note["number"], note["model"])
            except Exception as exc:
                errorlog.warn("review", "Settling an interrupted findings write failed", exc, repo=note["repo"], model=note["model"])


def keep_suggestions(found, rows):
    """The suggestions without those that sit on a line of a finding the second check dropped (wrong or passed over): path and line are the only
    link between a suggestion and a tracked finding."""
    out = [row for row in rows if row.get("verdict") in ("wrong", grading.PASSED) and row.get("line")]
    return [s for s in found if not any(row["path"] == s["path"] and s["start_line"] <= row["line"] <= s["end_line"] for row in out)]


def plural(n, word):
    return f"{n} {word}{'' if n == 1 else 's'}"


def backfill_diff(repo, meta, diff, plan, opencode):
    """When GitHub omitted patches for non-binary files (or hit its file cap), fetch those diffs via local `git diff -M` and rebuild the plan."""
    missing_nonbinary = [p for p in plan.get("nopatch") or [] if not diffplan.BINARY_ASSET.search(p)]
    if not missing_nonbinary or not callable(getattr(PR, "git_diff", None)):
        return diff, plan
    head_sha, base_sha = snapshot_of(meta)
    if not head_sha or not base_sha:
        return diff, plan
    has_unlisted = any("GitHub did not list" in p for p in missing_nonbinary)
    paths = None
    if not has_unlisted:
        want = set(missing_nonbinary)
        paths_list = list(missing_nonbinary)
        for p, chunk in diffplan.split_files(diff):
            if p in want:
                m = re.search(r"(?m)^rename from (?:\"((?:[^\"\\]|\\.)*)\"|(.+))$", chunk)
                if m:
                    old = diffplan.unquote(m.group(1)) if m.group(1) is not None else m.group(2).strip()
                    if old and old not in want:
                        paths_list.append(old)
        paths = paths_list
    got = PR.git_diff(repo, base_sha, head_sha, paths=paths)
    if not got:
        return diff, plan
    updated = got if has_unlisted else diffplan.replace_files(diff, got)
    return updated, diffplan.plan(updated, OPENCODE_PART_CHARS if opencode else PR.MAX_DIFF, OPENCODE_MAX_PARTS if opencode else MAX_PARTS, split_big=True)


def job(repo, number, sha, model, effort, moved=None, post_merge=False):
    started = time.time()
    progress.step("Reading the pull request", f"#{number} in {repo}")
    meta = json.loads(PR.gh(f"/repos/{repo}/pulls/{number}"))
    is_merged = bool(meta.get("merged_at"))
    if meta.get("state", "open") != "open" and not (post_merge and is_merged):
        raise PR.Superseded("the pull request is closed")
    post_merge = bool(post_merge and is_merged)
    sha = current_head(meta, sha, moved)
    progress.detail(f"#{number} {str(meta.get('title') or '')[:120]} at commit {sha[:7]}")
    progress.step("Fetching the diff")
    meta, diff = read_snapshot(repo, number, meta)
    sha = current_head(meta, sha, moved)
    opencode = _is_external(model)
    plan = diffplan.plan(diff, OPENCODE_PART_CHARS if opencode else PR.MAX_DIFF, OPENCODE_MAX_PARTS if opencode else MAX_PARTS, split_big=True)
    diff, plan = backfill_diff(repo, meta, diff, plan, opencode)
    one_off_config, config_note = one_off_scan.load_config(repo, (meta.get("base") or {}).get("sha"))
    one_offs = [] if one_off_config is None else one_off_scan.scan(diff, one_off_config)
    one_off_words = one_off_scan.term_index((one_off_config or {}).get("terms") or ())
    long_count = 0 if one_off_config is None else one_off_scan.long_lines(diff, one_off_config)
    progress.detail(plural(len(plan["files"]), "file") + (f", split into {len(plan['parts'])} parts" if len(plan["parts"]) > 1 else "")
                    + ("" if plan["complete"] else ", some files not fully covered"))
    progress.step("Reading CI results")
    ci = PR.ci_summary(repo, sha)
    runs = [] if not ci or ci.startswith("(") else ci.splitlines()
    bad = sum(1 for r in runs if r.rsplit(": ", 1)[-1] in PR.CHECK_FAILED)
    ci_pending = any(r.rsplit(": ", 1)[-1] in PR.CHECK_RUNNING for r in runs)
    progress.detail(f"{plural(len(runs), 'check')}" + (f", {bad} failing" if bad else "") if runs else "no CI results visible to the server")
    progress.step("Reading earlier findings and comments")
    recover(repo, number, model)
    store = findings.load(repo, number, model)
    last_sha = store["rounds"][-1]["sha"] if store["rounds"] else None
    prior = PR.load_review(repo, number, last_sha, model) if last_sha else None
    base_row = {"base": (meta.get("base") or {}).get("ref"), "base_sha": (meta.get("base") or {}).get("sha")}
    base_changed = prior and not freshness.matches_base(base_row, prior)
    since = last_sha if base_changed else findings.previous_sha(store, sha)
    settings = PR.load_settings()
    min_severity = settings["followup_min_severity"]
    extra = (findings.followup_instructions(min_severity) if since else findings.FIRST_INSTRUCTIONS) + checklist.READ_ALL
    if post_merge:
        base_ref = (meta.get("base") or {}).get("ref") or "main"
        extra += (
            f"\n\n<post_merge_review>\nThis pull request was ALREADY MERGED into `{base_ref}`. "
            "Focus ONLY on real bugs, crashes, regressions, security issues, data-loss risks, or broken invariants that need a follow-up fix PR. "
            "Ignore minor style nits, naming preferences, or non-bug polish.\n</post_merge_review>"
        )
    if opencode:
        extra += prompts.OPENCODE_PRECISION_RULES
    unrelated = bool(since) and freshness.compare(repo, since, sha)["rewritten"]
    since_diff = None if not since or unrelated or (base_changed and not own_commits_only(repo, since, sha)) else compare_diff(repo, since, sha)
    tail = since_text = findings.prompt_section(store, since, since_diff) if since else ""
    sizes = {"since": len(tail)}
    talk, replies = review_threads.discussion(repo, number, model)
    if talk:
        tail += talk
        sizes["threads"] = len(talk)
        extra += review_threads.INSTRUCTIONS
    tracked = sum(1 for f in store["findings"] if f.get("status") in ("open", "partial"))
    progress.detail((f"follow-up on commit {since[:7]}: {plural(tracked, 'earlier finding')} still open" if since else "first review of this pull request")
                    + (", with the replies on earlier comments" if talk else ""))
    progress.step("Loading learned lessons")
    context_notes = [config_note] if config_note else []
    if long_count:
        context_notes.append(f"The one-off scan only looked for record IDs in {plural(long_count, 'added line')} over {one_off_scan.MAX_LINE} characters.")
    lesson_usage = {}
    curated = None
    if not opencode:
        try:
            curated = study_loop.curate_for_pr(PR, repo, number, meta.get("title"), [f[0] for f in plan.get("files") or []], diff[:4500])
        except Exception as exc:
            errorlog.warn("learning", "DeepSeek lesson curation failed; falling back to default lessons", exc, repo=repo, number=number)
            curated = None
    guide, past, dismissed_before = learned_context(repo, number, plan, context_notes, lesson_usage, curated=curated)
    tail += dismissed_before
    if curated and curated.get("scoped_opinion"):
        op_block = study_loop.format_opinion_block(curated["scoped_opinion"], curated.get("model") or "DeepSeek")
        tail += op_block
        sizes["deepseek_opinion"] = len(op_block)
    re_hits = (curated or {}).get("re_hits")
    if re_hits is None:
        try:
            re_hits = re_library.search_for_pr([f[0] for f in plan.get("files") or []], title=meta.get("title"), diff_excerpt=diff[:2500], limit=4)
        except Exception:
            re_hits = []
    if re_hits:
        re_block = re_library.format_pr_context_block(re_hits)
        comment_format.remember_re("\n".join(re_library.context_lines(re_hits)), diff)
        tail += re_block
        sizes["re_library"] = len(re_block)
    sizes.update(lessons=len(dismissed_before), guide=len(guide))
    if one_offs:
        tail += one_off_scan.hints(one_off_scan.uncovered(one_offs, [], [], store["findings"], one_off_words))
        progress.note(f"The code scan found {plural(len(one_offs), 'hard-coded value')}", "info")
    curated_note = f" ({len(curated['selected_ids'])} curated by {curated['model']})" if curated and curated.get("selected_ids") else ""
    progress.detail(("team rules and lessons loaded" + curated_note if guide else "no lessons apply") + f", {plural(len(past), 'past dismissal')} known")
    reg_report = None
    reg_block = ""
    try:
        reg_report = regression.analyze_pr(repo, diff, plan)
        reg_block = regression.format_prompt_block(reg_report)
        if reg_block:
            tail += reg_block
            sizes["regression"] = len(reg_block)
    except Exception as exc:
        errorlog.warn("regression", "PR regression analysis failed", exc, repo=repo, number=number)
    checker = settings["opencode_checker"] if opencode and settings["verify"] else None
    strict = bool(checker) and settings["check_strictness"] == "strict"
    progress.step("Checking out the code")
    untrusted_fork = is_untrusted_fork(repo, meta)
    big = opencode and (meta.get("changed_files", 0) >= BIG_PR_FILES or meta.get("additions", 0) + meta.get("deletions", 0) >= BIG_PR_LINES)
    work = None if (untrusted_fork or big) else PR.checkout(repo, number, sha)
    rg_report = None
    try:
        if radicle_guard.applies(repo):
            rg_report = radicle_guard.analyze_pr(repo, diff, work=work)
            rg_block = radicle_guard.prompt_block(repo, rg_report)
            if rg_block:
                tail += rg_block
                sizes["radicle_guard"] = len(rg_block)
    except Exception as exc:
        errorlog.warn("review", "Radicle data guard analysis failed", exc, repo=repo, number=number)
    ab_report = None
    try:
        ab_cfg, _ = api_boundary_guard.load_config(repo, (meta.get("base") or {}).get("sha"))
        if api_boundary_guard.applies(repo, ab_cfg):
            ab_report = api_boundary_guard.analyze_pr(repo, diff, config=ab_cfg, work=work)
            ab_block = api_boundary_guard.prompt_block(repo, ab_report)
            if ab_block:
                tail += ab_block
                sizes["api_boundary_guard"] = len(ab_block)
    except Exception as exc:
        errorlog.warn("review", "API boundary guard analysis failed", exc, repo=repo, number=number)
    sp_report = None
    try:
        if spaghetti_guard.applies(repo):
            sp_report = spaghetti_guard.analyze_pr(repo, diff, work=work)
            sp_block = spaghetti_guard.prompt_block(repo, sp_report)
            if sp_block:
                tail += sp_block
                sizes["spaghetti_guard"] = len(sp_block)
    except Exception as exc:
        errorlog.warn("review", "Spaghetti guard analysis failed", exc, repo=repo, number=number)
    dw_report = None
    try:
        dw_cfg, _ = doorway_guard.load_config(repo, (meta.get("base") or {}).get("sha"))
        if doorway_guard.applies(repo, dw_cfg):
            dw_report = doorway_guard.analyze_pr(repo, diff, config=dw_cfg, work=work)
            dw_block = doorway_guard.prompt_block(repo, dw_report, config=dw_cfg)
            if dw_block:
                tail += dw_block
                sizes["doorway_guard"] = len(dw_block)
    except Exception as exc:
        errorlog.warn("review", "Doorway guard analysis failed", exc, repo=repo, number=number)
    fb_report = None
    try:
        fb_cfg, _ = fo4ide_boundary_guard.load_config(repo, (meta.get("base") or {}).get("sha"))
        if fo4ide_boundary_guard.applies(repo, fb_cfg):
            fb_report = fo4ide_boundary_guard.analyze_pr(repo, diff, config=fb_cfg)
            fb_block = fo4ide_boundary_guard.prompt_block(repo, fb_report, config=fb_cfg)
            if fb_block:
                tail += fb_block
                sizes["fo4ide_boundary_guard"] = len(fb_block)
    except Exception as exc:
        errorlog.warn("review", "FO4IDE boundary guard analysis failed", exc, repo=repo, number=number)
    hy_report = None
    try:
        if hygiene_guard.applies(repo):
            hy_report = hygiene_guard.analyze_pr(repo, diff)
    except Exception as exc:
        errorlog.warn("review", "Repo hygiene guard analysis failed", exc, repo=repo, number=number)
    fc_report = None
    try:
        if feature_complete_guard.applies(repo):
            fc_report = feature_complete_guard.analyze_pr(repo, diff, work=work)
            fc_block = feature_complete_guard.prompt_block(repo, fc_report)
            if fc_block:
                tail += fc_block
                sizes["feature_complete_guard"] = len(fc_block)
    except Exception as exc:
        errorlog.warn("review", "Feature-complete guard analysis failed", exc, repo=repo, number=number)
    progress.detail("read-only copy of the PR head ready" if work is not None else "skipped, external fork pull request is reviewed from the diff only" if untrusted_fork else "skipped, this pull request is large so the review works from the diff alone" if big else "not available, the review works from the diff alone")
    if untrusted_fork:
        context_notes.append("External fork pull request: reviewed from the diff only without checking out untrusted code on the server.")
    context_notes += trimmed_context(meta, plan)[2]
    deadline = started + REVIEW_BUDGET
    view = since_view(since, since_diff, work, opencode)
    if view:
        tail = tail.replace(since_text, findings.prompt_section(store, since, since_diff, inline=True), 1)
        context_notes.append(f"Follow-up review of the changes since {since[:7]}: the rest of the pull request was reviewed before and is unchanged.")
    shown = view or plan
    if docs_only(shown):
        effort = "low"
    audit = checker if checker and work is not None and grading.is_audit(sha, settings["audit_every"]) else None
    local_text, indexed = "", False
    if opencode or work is None or os.environ.get("CLAUDE_LOCAL_CONTEXT") == "1":
        with PR.slot_released():
            local_text, indexed = local_context(repo, number, work, diff, plan)
    tail += local_text
    if opencode and work is not None:
        try:
            oc_ctx = opencode_context.build_context(work, diff, shown)
            if oc_ctx:
                tail += oc_ctx
                sizes["opencode_context"] = len(oc_ctx)
        except Exception as exc:
            errorlog.warn("review", "Building OpenCode checkout context failed", exc, repo=repo, number=number)
    elif not opencode and work is not None and len(plan.get("files", [])) >= 10:
        oc_pre = _opencode_offload_model()
        if oc_pre and time.time() + 180 < deadline:
            try:
                pre_ctx = opencode_context.build_context(work, diff, shown, max_chars=10000)
                if pre_ctx:
                    pre_sys = ("You are a fast pre-reader preparing a concise code-review roadmap for a senior reviewer. "
                               "List the 5-8 highest-risk files, key changed functions/callers, and concrete edge cases to inspect. "
                               "Max 250 words, plain bullet points. Do not invent paths not shown.")
                    digest = PR.opencode_direct.complete(pre_ctx, pre_sys, oc_pre, timeout=30, max_tokens=700)
                    if digest and digest.strip():
                        pre_block = f"\n<pre_read>\n{digest.strip()[:2500]}\n</pre_read>\n"
                        tail += pre_block
                        sizes["pre_read"] = len(pre_block)
            except Exception as exc:
                errorlog.warn("review", "OpenCode pre-read digest failed", exc, repo=repo, number=number)
    if work is not None and time.time() + 240 < deadline and (opencode or os.environ.get("CLAUDE_PER_PR_CODEGRAPH") == "1"):
        progress.step("Building code graph", "indexing changed source files for context")
        graph_text, graph_ready = codegraph_context.context(PR, work, [f[0] for f in plan.get("files", [])])
        progress.detail("code graph ready" if graph_ready else "skipped or unavailable")
        tail += graph_text
        if graph_ready and not codegraph_store.publish(PR, repo, number, sha, started, work):
            progress.note("Could not save the visual code graph; the review continues", "warn")
    sizes.update(local=len(local_text), instructions=len(extra), base=len(build_prompt(repo, meta, diff, ci, work is not None, plan, 0)))
    review_work = None if work is not None and opencode and indexed and not audit else work
    part_ranges = [diffplan.hunk_ranges(t) for t in plan["parts"]]

    def hints(items):
        text, named = learning.past_hints(items, past)
        more, named_more = local_model.hinted_for(repo, items, deadline=deadline)
        return text + more, named | named_more

    def part(i):
        count = len(shown["parts"])
        if getattr(progress.current(), "cancelled", False):
            raise PR.Superseded("cancelled")
        if time.time() >= deadline:
            raise RuntimeError(f"This pull request is too big to review in {REVIEW_BUDGET // 60} minutes: {i} of {count} parts done. Split it into smaller pull requests.")
        prompt_text = build_prompt(repo, meta, diff, ci, review_work is not None, shown, i) + tail
        part_hash = hashlib.sha256(prompt_text.encode("utf-8", "replace")).hexdigest()[:24]
        ckpt = _load_checkpoint(repo, number, sha, model, effort, count)
        saved_part = ((ckpt or {}).get("parts") or {}).get(str(i))
        if isinstance(saved_part, dict) and saved_part.get("hash") == part_hash and isinstance(saved_part.get("result"), list) and len(saved_part["result"]) == 5:
            progress.step(f"Review by {label(model)}" + (f", part {i + 1} of {count}" if count > 1 else ""),
                          "resumed from saved checkpoint (0 tokens)", who=model)
            return tuple(saved_part["result"])
        progress.step(f"Review by {label(model)}" + (f", part {i + 1} of {count}" if count > 1 else ""),
                      f"{PR.OPENCODE_EFFORT.get(effort, effort) if opencode else effort} effort" + (", reading the code" if review_work is not None else ", diff and related code" if indexed and work is not None else ", diff only"), who=model)
        res = review_part(prompt_text, repo, model, effort, review_work, extra, audit, guide, past,
                          build_prompt(repo, meta, diff, ci, False, shown, i) + tail if review_work is not None else None, deadline)
        _save_checkpoint_part(repo, number, sha, model, effort, count, i, part_hash, res)
        return res
    try:
        results = run_parts(len(shown["parts"]), part, PART_WORKERS if opencode else CLAUDE_PART_WORKERS, progress.current(), PR.usage_share())
        grade = grading.combine([r[3] for r in results], checker) if audit else None
        access = [r[4] for r in results]
        found, blocks, listed, lost = [], [], True, []
        earlier = earlier_findings(repo, number)
        results = [r[:3] for r in results]
        for i, (part_text, part_draft, part_verified) in enumerate(results):
            part_text, items, notes = suggestions.read(part_text)
            lost += [(f"Part {i + 1} of {len(results)}: " if len(results) > 1 else "") + note for note in notes]
            if not findings.listed(part_text):
                part_text = relist(part_text, repo, model, deadline)
            readable = findings.listed(part_text)
            part_text, block = findings.extract(part_text)
            missing = prose.unlisted(part_text, block["new"], earlier)
            if not readable or missing:
                repair_candidates = []
                oc_rep = _opencode_offload_model()
                if oc_rep and oc_rep != model:
                    repair_candidates.append(oc_rep)
                if PR.configured().get("claude"):
                    repair_candidates.append("haiku")
                for rep_model in repair_candidates:
                    repaired = relist(part_text, repo, rep_model, deadline)
                    if findings.listed(repaired):
                        r_text, r_block = findings.extract(repaired)
                        r_missing = prose.unlisted(r_text, r_block["new"], earlier)
                        if not readable or r_missing < missing:
                            part_text, block, readable, missing = r_text, r_block, True, r_missing
                    if readable and not missing:
                        break
            if readable and missing and _is_external(model):
                if not block["new"] and re.search(r"(?im)^\s*\*{0,2}ship\.?\*{0,2}\b", part_text):
                    missing = 0
                elif block["new"]:
                    p_entries = prose.entries(part_text)
                    matched = len(prose.assign([p_entries], [0] * len(block["new"]), block["new"])) if p_entries else 0
                    unmatched_entries = max(0, len(p_entries) - matched)
                    if matched >= len(block["new"]) and unmatched_entries <= 2 and (not p_entries or matched * 2 >= len(p_entries)):
                        missing = 0
            if readable and not missing and not _is_external(model) and not prose_agrees(part_text, block["new"], repo, model, deadline, earlier):
                missing += 1
            if missing:
                context_notes.append(f"Part {i + 1}: review text could not be matched to the findings list; review it again.")
            listed = listed and readable and not missing
            results[i] = (part_text, findings.extract(suggestions.extract(part_draft)[0])[0] if part_draft else part_draft, part_verified)
            entries = prose.entries(part_text)
            assigned = prose.assign([entries], [0] * len(block["new"]), block["new"]) if entries else {}
            by_number = {}
            for item, (_, entry) in assigned.items():
                scores = sorted((prose.score(entries[entry], finding) for finding in block["new"]), reverse=True)
                if prose.score(entries[entry], block["new"][item]) == scores[0] and (len(scores) == 1 or scores[0] - scores[1] > prose.MARGIN):
                    by_number[entries[entry]["n"]] = item
            for suggestion in items:
                finding_number = suggestion.get("finding")
                index = by_number.get(finding_number)
                if isinstance(finding_number, int):
                    suggestion["_finding_id"] = id(block["new"][index]) if isinstance(index, int) and 0 <= index < len(block["new"]) else -1
            found += items
            blocks.append(block)
        held = {}
        previous = {f["id"]: f for f in store["findings"]}
        for i, block in enumerate(blocks):
            if not access[i]:
                block["previous"] = [p for p in block["previous"] if p["status"] != "resolved" or (p["id"] in previous and
                                     findings.shows(part_ranges[i].get(previous[p["id"]].get("path"), ()), previous[p["id"]].get("line")))]
        if len(blocks) > 1:
            held = findings.part_owners(store, part_ranges)
            blocks = findings.owned(blocks, held)
        combined = findings.combine(blocks)
        if since:
            restate(combined, store, [r[0] for r in results], repo, model, deadline, previous if not all(access) else ())
        evidence_by_id = {}
        for i, block in enumerate(blocks):
            for p in block["previous"]:
                if p["status"] == "resolved" and (p["id"] not in evidence_by_id or access[i]):
                    evidence_by_id[p["id"]] = "code" if access[i] else "diff"
        evidence = None if all(access) else lambda f: evidence_by_id.get(f["id"])
        unaudited = [n for block, r in zip(blocks, results) if not r[2] for n in block["new"]] if audit else None
        check, confirmed, owners = None, [], [i for i, b in enumerate(blocks) for _ in b["new"]]
        if opencode and combined["new"]:
            kept_oc, oc_flags, oc_dropped, oc_downgraded = opencode_context.filter_inferred_findings(
                combined["new"], [r[0] for r in results], owners, work=work, has_checkout=all(access),
            )
            if oc_dropped or oc_downgraded:
                combined["new"] = kept_oc
                owners = [o for o, keep in zip(owners, oc_flags) if keep]
                if unaudited is not None:
                    kept_set = {id(x) for x in kept_oc}
                    unaudited = [u for u in unaudited if id(u) in kept_set]
                if oc_dropped:
                    context_notes.append(f"Dropped {plural(oc_dropped, 'false missing-file finding')} contradicted by the checkout.")
        unchanged_dropped = 0
        if since and since_diff and combined["new"]:
            since_ranges = diffplan.hunk_ranges(since_diff)
            dropped_fu = findings.unchanged_followup_drops(combined["new"], since_ranges, store, terms=one_off_words)
            if dropped_fu:
                drop_ids = {id(x) for x in dropped_fu}
                unchanged_dropped = len(drop_ids)
                keep_flags = [id(x) not in drop_ids for x in combined["new"]]
                combined["new"] = [x for x, keep in zip(combined["new"], keep_flags) if keep]
                owners = [o for o, keep in zip(owners, keep_flags) if keep]
                if unaudited is not None:
                    unaudited = [u for u in unaudited if id(u) not in drop_ids]
                found = [s for s in found if "_finding_id" not in s or s["_finding_id"] not in drop_ids]
                context_notes.append(f"Skipped {plural(unchanged_dropped, 'new medium/low finding')} on code unchanged since {since[:7]}.")
        listed_items = list(combined["new"])
        if checker and (strict or not audit or unaudited):
            to_check = listed_items if strict or not audit else unaudited
            if to_check:
                progress.step(f"Second check by {label(checker)}", f"{plural(len(to_check), 'new finding')}, " + (
                    "the reviewer re-reads its own code first, then one call checks every survivor" if strict else f"checked at {settings['check_min_severity']} severity and up"),
                    who=checker)
            check = grading.run_check(to_check, work, diff, checker, settings, repo, talk, hints=hints, protected=learning.protected, deadline=deadline,
                                      strict=strict, evidence=prose.evidence([r[0] for r in results], owners, to_check) if strict else None, own=model)
            if check:
                check["checkout"] = work is not None
                progress.detail(f"{check.get('confirmed', 0)} confirmed, {check.get('dropped', 0)} dropped, {check.get('unverified', 0)} not verified"
                                + (f", {check['held']} held back" if strict else ""))
                check["summary"] = " ".join(p for p in (check.get("summary"), None if work is not None else NO_CHECKOUT_NOTE) if p)
                if strict:
                    confirmed = [row["verdict"] == "confirmed" for row in check["items"]]
                    combined["new"] = [n for n, row in zip(listed_items, check["items"]) if row["verdict"] == "confirmed"] + [
                        dict(n, hold=hold_reason(row)) for n, row in zip(listed_items, check["items"]) if row["verdict"] not in ("confirmed", "wrong", grading.PASSED)]
                else:
                    out = {id(n) for n, row in zip(to_check, check["items"]) if row["verdict"] in ("wrong", grading.PASSED)}
                    combined["new"] = [n for n in combined["new"] if id(n) not in out]
                    confirmed = [id(n) not in out for n in listed_items]
        learned_holds = disproval.screen(combined["new"], repo, number)
        if learned_holds:
            confirmed = [ok and id(n) not in learned_holds for n, ok in zip(listed_items, confirmed or [True] * len(listed_items))]
            combined["new"] = [dict(n, hold=disproval.hold_note(learned_holds[id(n)])) if id(n) in learned_holds else n for n in combined["new"]]
            ids = sorted({lesson["id"] for lesson in learned_holds.values()}, key=lambda x: int(x[1:]))
            context_notes.append(f"Held back {plural(len(learned_holds), 'new finding')} that a developer already disproved (learning {', '.join(ids)}).")
            lesson_usage["used"] = list(lesson_usage.get("used") or []) + [i for i in ids if i not in (lesson_usage.get("used") or [])]
        if confirmed or strict:
            kept_ids = {id(n) for n, ok in zip(listed_items, confirmed) if ok}
            found = [s for s in found if "_finding_id" not in s or s["_finding_id"] in kept_ids]
        if strict:
            allowed = prose.keep_suggestions([s for s in found if "_finding_id" not in s], [n for n, ok in zip(listed_items, confirmed) if ok])
            found = [s for s in found if "_finding_id" in s or s in allowed]
        if audit and grade:
            grade["unaudited_parts"] = sum(1 for r in results if not r[2])
            if strict and check:
                grade = dict(grade, held=check["held"], failed=check["failed"], check_note=check["summary"])
        grade = grade or check
        god_file_over = _snapshot_god_file_over(work, repo, number, model) if sp_report and sp_report.get("applies") else {}
    finally:
        if work is not None:
            PR.isolation.remove_tree(work)
    note = diffplan.coverage_note(plan)
    rebuilt = strict or bool(unchanged_dropped) or not all(confirmed)
    text, draft, verified = results[0] if len(results) == 1 else (merge([r[0] for r in results]) if not rebuilt else "", None,
                                                                   all(r[2] for r in results))
    if rebuilt:
        draft = "\n\n".join(r[0] for r in results)
        kept_mask = confirmed if confirmed else [True] * len(listed_items)
        text = prose.rebuild([r[0] for r in results], owners, listed_items, kept_mask, PR.sanitize_comment, strict and bool(grade and grade.get("failed")), strict)
    checks = [g for g in (grade, check) if g and g["mode"] == "check"][:1]
    for g in checks:
        checked = g["confirmed"] + g["dropped"] + g["unverified"]
        draft, verified = (draft if rebuilt else text) if checked else None, checked > 0 and not g["unverified"] and not g["unchecked"] and bool(g.get("checkout", True))
        text += "\n\n" + grading.section_markdown(g, PR.sanitize_comment)
    unassociated = keep_suggestions([s for s in found if "_finding_id" not in s], [row for g in checks for row in g["items"]])
    found = [s for s in found if "_finding_id" in s or s in unassociated]
    if len(found) > suggestions.MAX_ITEMS:
        lost.append(f"Not used: {plural(len(found) - suggestions.MAX_ITEMS, 'code suggestion')} beyond the limit of {suggestions.MAX_ITEMS} for the whole review.")
    context_notes += lost
    if note or context_notes:
        text += "\n\n### Coverage\n" + "\n".join(p for p in [note] + context_notes if p)
    latest_meta = json.loads(PR.gh(f"/repos/{repo}/pulls/{number}"))
    if latest_meta.get("state", "open") != "open" and not (post_merge and latest_meta.get("merged_at")):
        raise PR.Superseded("the pull request closed while it was reviewed, so the result is discarded")
    trace = progress.current()
    if trace is not None and not trace.commit():
        raise PR.Superseded("cancelled")
    progress.step("Saving findings")
    with PR.FILE_LOCK:  # held until the review is saved so a rollback cannot overwrite a later decision
        recover_grade(grade_pending_path(repo, number, sha, model))
        before, store = findings.load(repo, number, model), findings.load(repo, number, model)
        stale = findings.is_stale(store, started)
        assignments = {}
        if stale:
            added = []
            progress.note("A newer review of this pull request already updated its findings, so this older review leaves them as they are", "warn")
        else:
            scanned = one_off_scan.uncovered(one_offs, combined["new"], combined["previous"], store["findings"], one_off_words)
            kept = one_off_scan.capped(scanned, store["findings"], combined["previous"], one_off_words)
            if len(scanned) > len(kept):
                left_out = (f"Not listed yet: {plural(len(scanned) - len(kept), 'more hard-coded value')}. "
                            f"The one-off scan keeps at most {one_off_scan.MAX_HITS} of its findings open.")
                text += ("\n" if note or context_notes else "\n\n### Coverage\n") + left_out
                context_notes.append(left_out)
            scanned = kept
            if scanned:
                combined["new"] = combined["new"] + [one_off_scan.finding(h) for h in scanned]
                text += "\n\n" + one_off_scan.section(scanned, PR.sanitize_comment)
            if rg_report and rg_report.get("violations"):
                rg_hits = radicle_guard.uncovered(rg_report["violations"], combined["new"], combined["previous"], store["findings"])
                if rg_hits:
                    combined["new"] = combined["new"] + [radicle_guard.finding(h) for h in rg_hits]
                    text += "\n\n" + radicle_guard.section(rg_hits, PR.sanitize_comment)
            if ab_report and ab_report.get("violations"):
                ab_hits = api_boundary_guard.uncovered(ab_report["violations"], combined["new"], combined["previous"], store["findings"])
                if ab_hits:
                    combined["new"] = combined["new"] + [api_boundary_guard.finding(h) for h in ab_hits]
                    text += "\n\n" + api_boundary_guard.section(ab_hits, PR.sanitize_comment)
            if sp_report and sp_report.get("violations"):
                sp_hits = spaghetti_guard.uncovered(sp_report["violations"], combined["new"], combined["previous"], store["findings"])
                if sp_hits:
                    combined["new"] = combined["new"] + [spaghetti_guard.finding(h) for h in sp_hits]
                    text += "\n\n" + spaghetti_guard.section(sp_hits, PR.sanitize_comment)
            if dw_report and dw_report.get("violations"):
                dw_hits = doorway_guard.uncovered(dw_report["violations"], combined["new"], combined["previous"], store["findings"])
                if dw_hits:
                    combined["new"] = combined["new"] + [doorway_guard.finding(h) for h in dw_hits]
                    text += "\n\n" + doorway_guard.section(dw_hits, PR.sanitize_comment)
            if fb_report and fb_report.get("violations"):
                fb_hits = fo4ide_boundary_guard.uncovered(fb_report["violations"], combined["new"], combined["previous"], store["findings"])
                if fb_hits:
                    combined["new"] = combined["new"] + [fo4ide_boundary_guard.finding(h) for h in fb_hits]
                    text += "\n\n" + fo4ide_boundary_guard.section(fb_hits, PR.sanitize_comment)
            if hy_report and hy_report.get("violations"):
                hy_hits = hygiene_guard.uncovered(hy_report["violations"], combined["new"], combined["previous"], store["findings"])
                if hy_hits:
                    combined["new"] = combined["new"] + [hygiene_guard.finding(h) for h in hy_hits]
                    text += "\n\n" + hygiene_guard.section(hy_hits, PR.sanitize_comment)
            if fc_report and fc_report.get("violations"):
                fc_hits = feature_complete_guard.uncovered(fc_report["violations"], combined["new"], combined["previous"], store["findings"])
                if fc_hits:
                    combined["new"] = combined["new"] + [feature_complete_guard.finding(h) for h in fc_hits]
                    text += "\n\n" + feature_complete_guard.section(fc_hits, PR.sanitize_comment)
            store, added = findings.apply(store, combined, sha, min_severity, replies=replies, began=started, evidence=evidence, assignments=assignments,
                                          terms=one_off_words)
            guard_bundle = (
                ("Radicle Data Guard", rg_report, radicle_guard.MAX_VIOLATIONS),
                ("API Boundary Guard", ab_report, api_boundary_guard.MAX_VIOLATIONS),
                ("Spaghetti Guard", sp_report, spaghetti_guard.MAX_VIOLATIONS),
                ("Doorway Guard", dw_report, doorway_guard.MAX_VIOLATIONS),
                ("FO4IDE Boundary", fb_report, fo4ide_boundary_guard.MAX_VIOLATIONS),
                ("Repo Hygiene", hy_report, hygiene_guard.MAX_VIOLATIONS),
                ("Feature Complete", fc_report, feature_complete_guard.MAX_VIOLATIONS),
            )
            diff_paths = {p for p, _ in diffplan.split_files(diff or "")}
            _auto_resolve_cleared_guards(store, sha, guard_bundle, god_file_over=god_file_over, diff_paths=diff_paths)
            for other_model in findings.stored_models(repo, number):
                if other_model == model:
                    continue
                try:
                    other_store = findings.load(repo, number, other_model)
                    if _auto_resolve_cleared_guards(other_store, sha, guard_bundle, god_file_over=god_file_over, diff_paths=diff_paths):
                        findings.save(repo, number, other_model, other_store)
                except Exception:
                    continue
            PR.write_json(pending_path(repo, number, model), {"repo": repo, "number": number, "model": model, "sha": sha, "started": started, "before": before})
            try:
                findings.save(repo, number, model, store)
            except Exception:
                settle_pending(repo, number, model, started, False)
                raise
        if not stale and any(f.get("status") in ("open", "partial") and not findings.advisory(f) and not findings.cleared(f) for f in store["findings"]):
            text = re.sub(r"^\s*\*{0,2}(?:Ship|No (?:confirmed )?issues)\b[^\n]*", "Fix first.", text, count=1, flags=re.I)
        progress.detail(f"{plural(len(added or []), 'new finding')} tracked" if isinstance(added, (list, tuple)) else "findings updated")
        for suggestion in found:
            assigned = assignments.get(suggestion.pop("_finding_id", None))
            if assigned:
                suggestion["finding_id"] = assigned
        usage = PR.usage_end()
        had_grade = bool((PR.load_review(repo, number, sha, model) or {}).get("grade"))
        grade_attempt = uuid.uuid4().hex if grade or had_grade else None
        try:
            if grade or had_grade:
                PR.write_json(grade_pending_path(repo, number, sha, model), {"repo": repo, "number": number, "sha": sha, "model": model,
                                                                                "started": started, "attempt": grade_attempt, "grade": grade, "usage": usage})
            PR.save_review(repo, number, sha, model, {"state": "done", "model": model, "effort": effort, "text": text, "draft": draft if verified or checks else None,
                                                      "post_merge": post_merge, "merged_at": meta.get("merged_at") if post_merge else None,
                                                      "verified": verified, "repo_access": all(access), "repo_access_parts": access, "related_code": indexed, "started": started, "finished": time.time(), "ci_pending": ci_pending,
                                                      "truncated": not plan["complete"] and not diffplan.only_ignorable(plan), "coverage": diffplan.summary(plan), "context_notes": context_notes, "prompt_chars": sizes, "title": meta["title"], "base": base_row["base"], "base_sha": base_row["base_sha"], "error": None,
                                                      "suggestions": suggestions.anchor(found[:suggestions.MAX_ITEMS], diff),
                                                      "findings": findings.snapshot_in(repo, number, model, store), "findings_listed": listed,
                                                      "findings_md": findings_md(store, sha, model, findings.repeats_in(repo, number, model, store)),
                                                      "followup": {"since": since, "new": added} if since else None, "grade": grade, "grade_attempt": grade_attempt, "usage": usage,
                                                      "regression": {
                                                          "risk": reg_report["risk"],
                                                          "score": reg_report["score"],
                                                          "flags": reg_report["flags"],
                                                          "blocking": reg_report["blocking_reasons"],
                                                          "blocking_files": sorted({x["file"] for k in ("removed_tests", "skipped_tests", "removed_with_callers") for x in (reg_report.get(k) or ()) if x.get("file")}),
                                                          "flagged_files": sorted({x["file"] for k in ("removed_tests", "skipped_tests", "weakened_tests", "removed_with_callers", "sig_changed_with_callers") for x in (reg_report.get(k) or ()) if x.get("file")} | set((reg_report.get("blast_radius") or {}).get("in_cycles") or ())),
                                                      } if reg_report else None,
                                                      "superseded": stale or freshness.overtaken(repo, number, sha, started), "posted": None, "post_error": None, "progress": progress.stored()})
        except Exception:
            if not stale:
                settle_pending(repo, number, model, started, False)
            raise
        if not stale:
            freshness.overtake(repo, number, sha, started)
        settle_pending(repo, number, model, started, True)
        _clear_checkpoint(repo, number, sha, model)
    if lesson_usage:
        try:
            learning.record_lesson_use(lesson_usage.get("used", ()), lesson_usage.get("omitted", ()))
        except Exception as exc:
            errorlog.warn("learning", "Recording lesson use failed", exc, repo=repo, model=model)
    if grade or had_grade:
        try:
            recover_grade(grade_pending_path(repo, number, sha, model))
        except Exception as exc:
            errorlog.warn("review", "Recording the review grade failed", exc, repo=repo, model=model)
    if reg_report and not stale:
        try:
            regression.save(repo, number, sha, reg_report)
            if not post_merge:
                regression.publish(repo, number, sha, reg_report, open_findings=store.get("findings") or ())
        except Exception as exc:
            errorlog.warn("regression", "Saving or publishing regression check failed", exc, repo=repo, number=number)
    if rg_report and rg_report.get("applies") and not stale:
        try:
            radicle_guard.save(repo, number, sha, rg_report)
            if not post_merge:
                radicle_guard.publish(repo, number, sha, rg_report, open_findings=store.get("findings") or ())
        except Exception as exc:
            errorlog.warn("review", "Saving or publishing Radicle data guard check failed", exc, repo=repo, number=number)
    if ab_report and ab_report.get("applies") and not stale:
        try:
            api_boundary_guard.save(repo, number, sha, ab_report)
            if not post_merge:
                api_boundary_guard.publish(repo, number, sha, ab_report, open_findings=store.get("findings") or ())
        except Exception as exc:
            errorlog.warn("review", "Saving or publishing API boundary guard check failed", exc, repo=repo, number=number)
    if sp_report and sp_report.get("applies") and not stale:
        try:
            spaghetti_guard.save(repo, number, sha, sp_report)
            if not post_merge:
                spaghetti_guard.publish(repo, number, sha, sp_report, open_findings=store.get("findings") or ())
        except Exception as exc:
            errorlog.warn("review", "Saving or publishing Spaghetti guard check failed", exc, repo=repo, number=number)
    if dw_report and dw_report.get("applies") and not stale:
        try:
            doorway_guard.save(repo, number, sha, dw_report)
            if not post_merge:
                doorway_guard.publish(repo, number, sha, dw_report, open_findings=store.get("findings") or ())
        except Exception as exc:
            errorlog.warn("review", "Saving or publishing Doorway guard check failed", exc, repo=repo, number=number)
    if fb_report and fb_report.get("applies") and not stale:
        try:
            fo4ide_boundary_guard.save(repo, number, sha, fb_report)
            if not post_merge:
                fo4ide_boundary_guard.publish(repo, number, sha, fb_report, open_findings=store.get("findings") or ())
        except Exception as exc:
            errorlog.warn("review", "Saving or publishing FO4IDE boundary guard check failed", exc, repo=repo, number=number)
    if hy_report and hy_report.get("applies") and not stale:
        try:
            hygiene_guard.save(repo, number, sha, hy_report)
            if not post_merge and not (latest_meta or meta).get("draft"):
                hygiene_guard.publish(repo, number, sha, hy_report)
        except Exception as exc:
            errorlog.warn("review", "Saving or publishing Repo Hygiene guard check failed", exc, repo=repo, number=number)
    if fc_report and fc_report.get("applies") and not stale:
        try:
            feature_complete_guard.save(repo, number, sha, fc_report)
            if not post_merge and not (latest_meta or meta).get("draft"):
                feature_complete_guard.publish(repo, number, sha, fc_report, open_findings=store.get("findings") or ())
        except Exception as exc:
            errorlog.warn("review", "Saving or publishing Feature-Complete guard check failed", exc, repo=repo, number=number)
    if not stale and not post_merge:
        anchored_sugg = [s for s in suggestions.anchor(found[:suggestions.MAX_ITEMS], diff) if s.get("anchored") is True]
        if anchored_sugg:
            autofix.auto_apply_for_review(repo, number, sha, anchored_sugg, model)
    return sha
