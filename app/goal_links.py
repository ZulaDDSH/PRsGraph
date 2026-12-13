"""Goal <-> PR Auto-Linker and Dev Velocity calculator (Feature #3, stdlib-only).

Matches pull requests to goals via explicit `goal:<id>` / `goal#<id>` / `#goal/<id>`
references or goal link entries, produces milestone-completion suggestions for merged
PRs, and computes per-owner delivery velocity.
"""
import re

_GOAL_REF_RE = re.compile(
    r"(?:^|(?<![A-Za-z0-9_/-]))(?:goal[:#]|#goal/)([A-Za-z0-9][A-Za-z0-9_-]{0,63})",
    re.IGNORECASE,
)
_OWNER_TAG_RE = re.compile(r"\[owner:\s*@?([^\]]+)\]", re.IGNORECASE)
_PR_URL_RE = re.compile(r"/([^/\s]+/[^/\s]+)/(?:pull|pulls)/(\d+)(?:[/?#]|$)", re.IGNORECASE)
_REPO_NUM_RE = re.compile(r"^([A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)?)#(\d+)$")


def extract_goal_refs(text):
    """Extract deduplicated goal IDs referenced via goal:<id>, goal#<id>, or #goal/<id>."""
    if not text or not isinstance(text, str):
        return []
    out = []
    seen = set()
    for match in _GOAL_REF_RE.finditer(text):
        gid = match.group(1)
        key = gid.lower()
        if key not in seen:
            seen.add(key)
            out.append(gid)
    return out


def _norm_url(url):
    return str(url or "").strip().rstrip("/").lower()


def _goal_owner(goal):
    """Resolve owner name matching app/goals.py and frontend/scripts/goals.js."""
    explicit = str(goal.get("owner") or "").strip().lstrip("@").strip()
    if explicit:
        return explicit
    m = _OWNER_TAG_RE.search(str(goal.get("title") or ""))
    if m:
        found = m.group(1).strip().lstrip("@").strip()
        if found:
            return found
    return "unassigned"


def _is_pr_merged(pr):
    if bool(pr.get("merged")):
        return True
    state = str(pr.get("state") or "").strip().lower()
    return state == "merged"


def _pr_state(pr):
    if _is_pr_merged(pr):
        return "merged"
    state = str(pr.get("state") or "open").strip().lower()
    return state or "open"


def _pr_key(pr):
    repo = str(pr.get("repo") or "").strip().lower()
    number = pr.get("number")
    if repo and number is not None:
        return f"{repo}#{number}"
    url = _norm_url(pr.get("url") or pr.get("html_url"))
    if url:
        return url
    return f"#{number}:{str(pr.get('title') or '').strip().lower()}"


def _pr_match_tokens(pr):
    """Return normalized match tokens for a PR (URLs, org/repo#N, repo#N)."""
    tokens = set()
    for field in ("url", "html_url"):
        u = _norm_url(pr.get(field))
        if u:
            tokens.add(u)
            m = _PR_URL_RE.search(u)
            if m:
                full_repo, num = m.group(1).lower(), m.group(2)
                tokens.add(f"{full_repo}#{num}")
                tokens.add(f"{full_repo.rsplit('/', 1)[-1]}#{num}")
    repo = str(pr.get("repo") or "").strip().lower()
    number = pr.get("number")
    if repo and number is not None:
        tokens.add(f"{repo}#{number}")
        if "/" in repo:
            tokens.add(f"{repo.rsplit('/', 1)[-1]}#{number}")
    return tokens


def _goal_link_tokens(goal):
    """Return normalized match tokens extracted from goal['links']."""
    tokens = set()
    for entry in (goal.get("links") or ()):
        if isinstance(entry, str):
            raw = entry.strip()
        elif isinstance(entry, dict):
            raw = str(entry.get("id") or "").strip()
        else:
            continue
        if not raw:
            continue
        norm = _norm_url(raw)
        tokens.add(norm)
        m_url = _PR_URL_RE.search(norm)
        if m_url:
            full_repo, num = m_url.group(1).lower(), m_url.group(2)
            tokens.add(f"{full_repo}#{num}")
            tokens.add(f"{full_repo.rsplit('/', 1)[-1]}#{num}")
        m_rn = _REPO_NUM_RE.match(raw)
        if m_rn:
            tokens.add(f"{m_rn.group(1).lower()}#{m_rn.group(2)}")
    return tokens


def _first_unchecked_milestone(goal):
    """Return (segment_id, milestone_id, milestone_title) for the first incomplete milestone."""
    for seg in (goal.get("segments") or ()):
        if not isinstance(seg, dict):
            continue
        seg_id = str(seg.get("id") or "")
        for ms in (seg.get("milestones") or ()):
            if not isinstance(ms, dict):
                continue
            if not ms.get("done"):
                return seg_id, str(ms.get("id") or ""), str(ms.get("title") or "")
    return None


def _count_milestones(goal):
    total = 0
    done = 0
    for seg in (goal.get("segments") or ()):
        if not isinstance(seg, dict):
            continue
        for ms in (seg.get("milestones") or ()):
            if not isinstance(ms, dict):
                continue
            total += 1
            if ms.get("done"):
                done += 1
    return total, done


def match_prs_to_goals(goals, prs):
    """Link PRs to goals, generate merged-PR completion suggestions, and compute per-owner velocity.

    Args:
        goals: List of goal dicts matching app/goals.py shape.
        prs: List of PR dicts (repo, number, title, body, url/html_url, state, merged, author).

    Returns:
        dict: {
            "by_goal": {goal_id: [pr_summary, ...]},
            "suggestions": [{goal_id, pr_repo, pr_number, pr_title, pr_url, next_milestone_id, next_milestone_text, ...}],
            "velocity": {owner: {active_goals, done_goals, total_milestones, done_milestones, linked_open_prs, linked_merged_prs, pct}},
        }
    """
    goal_list = [g for g in (goals or ()) if isinstance(g, dict) and g.get("id")]
    pr_list = [p for p in (prs or ()) if isinstance(p, dict)]

    goal_id_by_lower = {str(g["id"]).lower(): str(g["id"]) for g in goal_list}
    link_tokens_by_goal = {str(g["id"]): _goal_link_tokens(g) for g in goal_list}

    by_goal = {str(g["id"]): [] for g in goal_list}
    seen_per_goal = {str(g["id"]): set() for g in goal_list}

    for pr in pr_list:
        pkey = _pr_key(pr)
        title = str(pr.get("title") or "")
        body = str(pr.get("body") or "")
        refs_in_pr = {r.lower() for r in extract_goal_refs(f"{title}\n{body}")}
        pr_tokens = _pr_match_tokens(pr)

        matched_goals = {}  # {goal_id: "ref" | "link" | "both"}
        for ref_lower in refs_in_pr:
            gid = goal_id_by_lower.get(ref_lower)
            if gid:
                matched_goals[gid] = "ref"

        for gid, g_tokens in link_tokens_by_goal.items():
            if g_tokens and (pr_tokens & g_tokens):
                matched_goals[gid] = "both" if gid in matched_goals else "link"

        if not matched_goals:
            continue

        merged = _is_pr_merged(pr)
        state = _pr_state(pr)
        summary = {
            "repo": str(pr.get("repo") or ""),
            "number": pr.get("number"),
            "title": title,
            "url": str(pr.get("url") or pr.get("html_url") or ""),
            "state": state,
            "merged": merged,
            "author": str(pr.get("author") or ""),
        }

        for gid, via in matched_goals.items():
            if pkey in seen_per_goal[gid]:
                continue
            seen_per_goal[gid].add(pkey)
            entry = dict(summary)
            entry["via"] = via
            by_goal[gid].append(entry)

    suggestions = []
    for g in goal_list:
        gid = str(g["id"])
        if g.get("archived"):
            continue
        nxt = _first_unchecked_milestone(g)
        if not nxt:
            continue
        seg_id, ms_id, ms_text = nxt
        for pr_sum in by_goal[gid]:
            if pr_sum["merged"]:
                suggestions.append({
                    "goal_id": gid,
                    "goal_title": str(g.get("title") or ""),
                    "pr_repo": pr_sum["repo"],
                    "pr_number": pr_sum["number"],
                    "pr_title": pr_sum["title"],
                    "pr_url": pr_sum["url"],
                    "segment_id": seg_id,
                    "next_milestone_id": ms_id,
                    "next_milestone_text": ms_text,
                })

    # Per-owner velocity aggregation
    vel_acc = {}
    owner_open_prs = {}
    owner_merged_prs = {}

    for g in goal_list:
        if g.get("archived"):
            continue
        gid = str(g["id"])
        owner = _goal_owner(g)
        rec = vel_acc.setdefault(owner, {
            "active_goals": 0,
            "done_goals": 0,
            "total_milestones": 0,
            "done_milestones": 0,
            "linked_open_prs": 0,
            "linked_merged_prs": 0,
            "pct": 0,
        })
        open_set = owner_open_prs.setdefault(owner, set())
        merged_set = owner_merged_prs.setdefault(owner, set())

        total_m, done_m = _count_milestones(g)
        rec["total_milestones"] += total_m
        rec["done_milestones"] += done_m
        if total_m > 0 and done_m == total_m:
            rec["done_goals"] += 1
        else:
            rec["active_goals"] += 1

        for pr_sum in by_goal[gid]:
            pk = _pr_key(pr_sum)
            if pr_sum["merged"]:
                merged_set.add(pk)
            elif pr_sum["state"] == "open":
                open_set.add(pk)

    velocity = {}
    for owner, rec in vel_acc.items():
        rec["linked_open_prs"] = len(owner_open_prs.get(owner, ()))
        rec["linked_merged_prs"] = len(owner_merged_prs.get(owner, ()))
        tot = rec["total_milestones"]
        rec["pct"] = round(100 * rec["done_milestones"] / tot) if tot > 0 else 0
        velocity[owner] = rec

    return {
        "by_goal": by_goal,
        "suggestions": suggestions,
        "velocity": velocity,
    }
