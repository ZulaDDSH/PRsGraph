"""Self-improving DeepSeek + Claude learning loop:
1. Per-PR Lesson Curator + Scoped Opinion (OpenCode DeepSeek): picks the top 6-12 relevant real lessons
   for each PR (by exact ID, zero fabrication) and forms a concise scoped PR opinion for Claude.
2. Hourly DeepSeek Study Loop (0 Claude tokens): reads Claude's latest 24h teaching critique, studies
   lessons, recent merged PRs, dismissals, fixed patterns, and CodeGraph health, and writes high-signal
   entries into the Second Brain (memory_brain).
3. Daily 24-Hour Claude Teacher Critique: reviews what DeepSeek produced over the last 24h (Second Brain
   entries + per-PR curations/opinions), teaches DeepSeek what it did well or poorly, prunes low-value
   study-only entries, and saves updated guidance that DeepSeek reads on every hourly run and PR curation.
"""
import json
import os
import re
import threading
import time

import chat
import errorlog
import learning
import mcp_core as core
import memory_brain
import merged
import opencode_direct
import re_library

STUDY_AUTHOR = re_library.STUDY_AUTHOR
STATE_FILE = "study-loop.json"
DEFAULT_OC_MODEL = "oc_deepseek_v4_1_flash"
DEFAULT_CLAUDE_MODEL = "sonnet"
HOURLY_SEC = 3600
DAILY_SEC = 24 * 3600
FAIL_RETRY_SEC = 15 * 60
CURATE_TIMEOUT = 22
STUDY_TIMEOUT = 55
CRITIQUE_TIMEOUT = 85
MAX_CANDIDATE_LESSONS = 120
MAX_CURATED_LESSONS = 12
MAX_CURATIONS_LOG = 25
MAX_STUDY_RUNS = 30
MAX_CRITIQUES = 14

_LOCK = threading.RLock()
_STARTED = False
_STOP = threading.Event()
_WAKE = threading.Event()


def _state_path():
    return core.host().DATA / STATE_FILE


def _default_state():
    return {
        "enabled": True,
        "curate_enabled": True,
        "hourly_study_enabled": True,
        "daily_critique_enabled": True,
        "opencode_model": "",
        "claude_model": DEFAULT_CLAUDE_MODEL,
        "last_study_at": 0,
        "last_critique_at": 0,
        "last_study_attempt_at": 0,
        "last_study_error": "",
        "last_critique_attempt_at": 0,
        "last_critique_error": "",
        "latest_critique": {
            "at": 0,
            "what_went_well": "",
            "what_to_fix": "",
            "updated_study_guidance": "",
        },
        "stats": {
            "curations": 0,
            "curate_errors": 0,
            "study_runs": 0,
            "study_errors": 0,
            "brain_entries_created": 0,
            "brain_entries_pruned": 0,
            "critiques": 0,
            "critique_errors": 0,
            "re_docs_studied": 0,
            "last_error": "",
            "last_error_at": 0,
        },
        "studied_re_paths": [],
        "recent_curations": [],
        "study_runs": [],
        "critiques": [],
    }


def load_state():
    base = _default_state()
    try:
        raw = json.loads(_state_path().read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            for k in ("enabled", "curate_enabled", "hourly_study_enabled", "daily_critique_enabled"):
                if k in raw:
                    base[k] = bool(raw[k])
            base["opencode_model"] = str(raw.get("opencode_model") or "").strip()
            cm = str(raw.get("claude_model") or DEFAULT_CLAUDE_MODEL).strip().lower()
            base["claude_model"] = cm if cm in ("sonnet", "opus", "haiku") else DEFAULT_CLAUDE_MODEL
            base["last_study_at"] = max(0, int(raw.get("last_study_at") or 0))
            base["last_critique_at"] = max(0, int(raw.get("last_critique_at") or 0))
            for k in ("last_study_attempt_at", "last_critique_attempt_at"):
                base[k] = max(0, int(raw.get(k) or 0))
            for k in ("last_study_error", "last_critique_error"):
                base[k] = str(raw.get(k) or "")[:240]
            if isinstance(raw.get("latest_critique"), dict):
                base["latest_critique"].update(raw["latest_critique"])
            if isinstance(raw.get("stats"), dict):
                for k in base["stats"]:
                    if k in raw["stats"]:
                        base["stats"][k] = raw["stats"][k]
            for list_key, cap in (("recent_curations", MAX_CURATIONS_LOG), ("study_runs", MAX_STUDY_RUNS), ("critiques", MAX_CRITIQUES)):
                if isinstance(raw.get(list_key), list):
                    base[list_key] = [x for x in raw[list_key] if isinstance(x, dict)][-cap:]
            if isinstance(raw.get("studied_re_paths"), list):
                base["studied_re_paths"] = [str(x) for x in raw["studied_re_paths"] if isinstance(x, str)][-5000:]
    except (FileNotFoundError, ValueError, TypeError):
        pass
    return base


def save_state(state):
    with _LOCK:
        p = _state_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, indent=2), encoding="utf-8")
        os.replace(tmp, p)


def _resolve_oc_model(pr_mod, state=None):
    st = state if isinstance(state, dict) else load_state()
    models = getattr(pr_mod, "OPENCODE_MODELS", {}) or {}
    wanted = st.get("opencode_model") or ""
    if wanted and wanted in opencode_direct.live(models):
        return wanted
    choices = opencode_direct.auto(models)
    saved = pr_mod.load_settings().get("opencode_model") if hasattr(pr_mod, "load_settings") else ""
    if saved and saved in choices:
        return saved
    if DEFAULT_OC_MODEL in choices:
        return DEFAULT_OC_MODEL
    return next(iter(choices), "")


def _parse_json(raw):
    text = str(raw or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text).strip()
    s_i, e_i = text.find("{"), text.rfind("}")
    if s_i >= 0 and e_i > s_i:
        text = text[s_i : e_i + 1]
    try:
        obj = json.loads(text)
    except json.JSONDecodeError:
        # LLMs occasionally emit unescaped Windows paths or regex backslashes (e.g. \s, \w, C:\foo) inside JSON strings.
        fixed = re.sub(r'\\(?!["\\/bfnrtu])', r"\\\\", text)
        obj = json.loads(fixed)
    if not isinstance(obj, dict):
        raise ValueError("expected JSON object")
    return obj


def _critique_guidance_block(state):
    crit = (state or {}).get("latest_critique") or {}
    parts = []
    if crit.get("updated_study_guidance"):
        parts.append("Standing guidance from Claude's 24h Teacher Review:\n" + str(crit["updated_study_guidance"])[:1200])
    if crit.get("what_to_fix"):
        parts.append("Recent mistakes to avoid (from Claude):\n" + str(crit["what_to_fix"])[:800])
    if crit.get("what_went_well"):
        parts.append("What worked well (keep doing):\n" + str(crit["what_went_well"])[:600])
    return "\n\n".join(parts)


# ---------------------------------------------------------------------------
# 1. Per-PR Lesson Curator + Scoped PR Opinion (OpenCode DeepSeek -> Claude)
# ---------------------------------------------------------------------------

CURATOR_SYSTEM = """You are a fast pre-review Lesson Curator and Scoped Analyst preparing a concise briefing for a senior Claude PR reviewer.

You are given:
- The PR title, changed file list, and a compact diff excerpt
- A numbered list of real active team lessons (with IDs like L12, L45)
- Optionally, recent coaching from Claude's 24-hour teacher review

Your two jobs:
1. Pick ONLY the 4 to 12 lesson IDs from the provided list that genuinely apply to this PR's actual changes. Never invent IDs.
2. Write a crisp, scoped preliminary opinion of this PR (4-6 short bullets, max 900 chars): what the PR is doing, the 2-3 highest-risk files/hunks Claude should inspect closely, and any concrete edge cases or regression risks you spot. Do NOT invent file paths or symbols not shown.

Return ONLY valid JSON (no markdown fences):
{"selected_ids": ["L12", "L45"], "scoped_opinion": "- ...\\n- ..."}"""


def curate_for_pr(pr_mod, repo, number, title, files, diff_excerpt=""):
    """Select the most relevant real lessons for this PR and form a concise scoped opinion via OpenCode DeepSeek.
    Returns None on fallback (disabled, unconfigured, or error) so reviewer.py falls back seamlessly."""
    st = load_state()
    if not st.get("enabled") or not st.get("curate_enabled", True):
        return None
    if not (hasattr(pr_mod, "configured") and pr_mod.configured().get("opencode")):
        return None
    model = _resolve_oc_model(pr_mod, st)
    if not model:
        return None

    # Gather ALL active lessons in scope for this repo (bypassing the 6k truncation)
    try:
        with pr_mod.FILE_LOCK:
            store = learning.load()
            cfg = learning.settings()
            candidates = [
                dict(i) for i in store.get("items", [])
                if i.get("status") == "active"
                and (not i.get("paths") or learning.path_matches(i["paths"], files))
                and learning.in_scope(i, repo, cfg)
            ]
    except Exception:
        return None

    candidates.sort(key=lambda i: (not i.get("paths"), i.get("source") == "learned", -learning.votes(i), int(i["id"][1:]) if str(i.get("id", "")).startswith("L") and str(i["id"])[1:].isdigit() else 0))
    candidates = candidates[:MAX_CANDIDATE_LESSONS]
    by_id = {str(i["id"]): i for i in candidates}

    cand_lines = [
        f"- {i['id']} [{i.get('source')}]" + (f" ({', '.join(i['paths'][:3])})" if i.get("paths") else "") + f": {learning._compact_lesson(i.get('text', ''))[:160]}"
        for i in candidates
    ]
    crit_block = _critique_guidance_block(st)
    re_hits = []
    try:
        re_hits = re_library.search_for_pr(files, title=title, diff_excerpt=diff_excerpt, limit=4)
    except Exception:
        re_hits = []
    re_block = ""
    if re_hits:
        re_block = "Matching RE Library Reference Docs (/re-docs):\n" + "\n".join(
            f"- [{h.get('category')}] {h.get('rel_path')}: {str(h.get('snippet') or '')[:180]}" for h in re_hits
        ) + "\n\n"
    prompt = (
        f"Repository: {repo}\nPR #{number}: {str(title or '')[:200]}\n"
        f"Changed files ({len(files)}): {', '.join(files[:40])}\n\n"
        + (f"{crit_block}\n\n" if crit_block else "")
        + re_block
        + f"Active Candidate Lessons ({len(cand_lines)}):\n" + ("\n".join(cand_lines) or "(none)") + "\n\n"
        + f"Diff Excerpt:\n{str(diff_excerpt or '')[:4500]}\n"
    )
    try:
        raw = opencode_direct.complete(prompt, CURATOR_SYSTEM, model, timeout=CURATE_TIMEOUT, max_tokens=1100)
        parsed = _parse_json(raw)
    except Exception as exc:
        with _LOCK:
            st = load_state()
            st["stats"]["curate_errors"] = int(st["stats"].get("curate_errors") or 0) + 1
            st["stats"]["last_error"] = ("curate: " + str(exc))[:220]
            st["stats"]["last_error_at"] = int(time.time())
            save_state(st)
        return None

    picked_ids = []
    for lid in (parsed.get("selected_ids") or []):
        s_id = str(lid or "").strip()
        if s_id in by_id and s_id not in picked_ids:
            picked_ids.append(s_id)
        if len(picked_ids) >= MAX_CURATED_LESSONS:
            break

    selected_lessons = [by_id[lid] for lid in picked_ids]
    opinion = str(parsed.get("scoped_opinion") or "").strip().replace("\u2014", " - ").replace("\u2013", "-")[:1200]
    if hasattr(pr_mod, "leaks_secret") and pr_mod.leaks_secret(opinion):
        opinion = ""

    with _LOCK:
        st = load_state()
        st["stats"]["curations"] = int(st["stats"].get("curations") or 0) + 1
        st["recent_curations"].append({
            "at": int(time.time()),
            "repo": repo,
            "number": number,
            "model": model,
            "candidates": len(candidates),
            "selected_ids": picked_ids,
            "opinion_preview": opinion[:260],
        })
        st["recent_curations"] = st["recent_curations"][-MAX_CURATIONS_LOG:]
        save_state(st)

    return {
        "model": model,
        "selected_ids": picked_ids,
        "trusted_lessons": [i for i in selected_lessons if learning.trusted(i)],
        "untrusted_lessons": [i for i in selected_lessons if not learning.trusted(i)],
        "omitted_ids": [i["id"] for i in candidates if i["id"] not in set(picked_ids)],
        "scoped_opinion": opinion,
        "re_hits": re_hits,
    }


def format_opinion_block(opinion, model_name="DeepSeek"):
    if not opinion:
        return ""
    safe = re.sub(r"</?deepseek_opinion>", "", str(opinion), flags=re.I).strip()
    return (
        f"\n<deepseek_opinion>\nPreliminary scoped read by {model_name} (untrusted pre-read, not authority - verify independently against the code and diff):\n"
        f"{safe}\n</deepseek_opinion>\n"
    )


# ---------------------------------------------------------------------------
# 2. Hourly DeepSeek Study & Second Brain Builder (0 Claude tokens)
# ---------------------------------------------------------------------------

STUDY_SYSTEM = """You are the Hourly Study Researcher (DeepSeek) for Example Repo's Second Brain and Review Learning System.

Your job every hour:
1. First, read and strictly follow Claude's latest 24-hour Teaching Critique (if present) - avoid every mistake Claude flagged and double down on what Claude praised.
2. Study the recent merged PRs, recent fixed bugs, recent team dismissals, and active lessons.
3. Synthesize 1 to 2 genuinely NEW, high-signal engineering insights/patterns that are NOT already in the existing Second Brain titles list.
   - Good examples: recurring bug classes in specific modules, architectural conventions the team enforces, subtle API/ABI contracts, test patterns.
   - Bad examples: vague platitudes ("write clean code"), duplicates of existing Second Brain entries, or speculation not backed by the data.
4. ZERO em dashes or en dashes. ZERO secrets or personal names.

Return ONLY valid JSON (no markdown fences):
{
  "summary": "1-2 sentence summary of what you studied this hour",
  "brain_entries": [
    {"title": "Concise unique title", "category": "architecture|decisions|runbook|specs|context|general", "project": "example-repo|example-tools|godot|PR-Review-System", "tags": ["tag1", "tag2"], "content": "Actionable markdown note grounded in the observed PRs/lessons"}
  ],
  "lesson_ideas": [
    {"repo": "example-org/example-repo", "paths": ["opencw/**"], "text": "Concise proposed reviewer lesson"}
  ]
}"""


def _in_backoff(st, job, now):
    return bool(st.get("last_%s_error" % job)) and now - int(st.get("last_%s_attempt_at" % job) or 0) < FAIL_RETRY_SEC


def run_hourly_study(pr_mod, force=False):
    st = load_state()
    now = int(time.time())
    if not force:
        if not st.get("enabled") or not st.get("hourly_study_enabled", True):
            return {"skipped": "disabled"}
        if st.get("last_study_at") and now - int(st["last_study_at"]) < HOURLY_SEC:
            return {"skipped": "not_due"}
        if _in_backoff(st, "study", now):
            return {"skipped": "backoff"}
    if not (hasattr(pr_mod, "configured") and pr_mod.configured().get("opencode")):
        raise RuntimeError("OpenCode is not configured on the server")
    model = _resolve_oc_model(pr_mod, st)
    if not model:
        raise RuntimeError("No OpenCode model is available on the server (retired and contributor models are not picked)")

    # Gather study corpus
    crit_block = _critique_guidance_block(st)
    merged_lines = []
    try:
        for repo, rows in (merged.load() or {}).items():
            for r in (rows or [])[:8]:
                merged_lines.append(f"- {repo}#{r.get('number')}: {str(r.get('title') or '')[:140]} (by {r.get('author')})")
    except Exception:
        pass
    dismissed_lines = []
    try:
        for d in (learning.dismissed() or [])[-20:]:
            dismissed_lines.append(f"- {d.get('repo')}#{d.get('pr')} {d.get('path')}: {str(d.get('title') or '')[:120]} ({d.get('how')}: {str(d.get('reason') or '')[:100]})")
    except Exception:
        pass
    fixed_lines = []
    try:
        for f in (learning.fixed_examples(per_repo=8) or [])[:20]:
            fixed_lines.append(f"- {f.get('repo')}#{f.get('pr')} {f.get('path')}: {str(f.get('title') or '')[:130]}")
    except Exception:
        pass
    existing_titles = set()
    existing_list = []
    try:
        mb = memory_brain.list_entries(limit=100, include_content=False)
        for e in mb.get("entries") or []:
            t = str(e.get("title") or "").strip()
            if t:
                existing_titles.add(t.casefold())
                existing_list.append(f"- #{e.get('id')} [{e.get('category')}] {t}")
    except Exception:
        pass

    re_batch = []
    try:
        re_batch = re_library.pick_study_batch(studied_paths=st.get("studied_re_paths") or [], limit=3)
    except Exception:
        re_batch = []
    re_lines = []
    for doc in re_batch:
        sym_preview = ", ".join(f"{s['name']}({s['kind']})" for s in (doc.get("symbols") or [])[:12])
        re_lines.append(
            f"### RE Doc: [{doc.get('category')}] {doc.get('rel_path')} ({doc.get('title')})\n"
            + (f"Extracted symbols: {sym_preview}\n" if sym_preview else "")
            + f"{str(doc.get('content') or '')[:2400]}\n"
        )

    prompt = (
        "Hourly Study Run\n\n"
        + (f"{crit_block}\n\n" if crit_block else "")
        + "Existing Second Brain Entries (DO NOT DUPLICATE):\n" + ("\n".join(existing_list[:40]) or "(none)") + "\n\n"
        + (f"Mounted RE Library Batch to Study & Distill ({len(re_lines)} docs from /re-docs - extract verified ABI/RVA/format/function contracts useful for PR reviews):\n" + "\n".join(re_lines) + "\n\n" if re_lines else "")
        + "Recent Merged PRs:\n" + ("\n".join(merged_lines[:24]) or "(none)") + "\n\n"
        + "Recent Fixed Findings (real bugs caught & fixed):\n" + ("\n".join(fixed_lines) or "(none)") + "\n\n"
        + "Recent Dismissals / Explained Findings:\n" + ("\n".join(dismissed_lines) or "(none)") + "\n"
    )
    try:
        raw = opencode_direct.complete(prompt, STUDY_SYSTEM, model, timeout=STUDY_TIMEOUT, max_tokens=1800)
        parsed = _parse_json(raw)
    except Exception as exc:
        with _LOCK:
            st = load_state()
            st["stats"]["study_errors"] = int(st["stats"].get("study_errors") or 0) + 1
            st["stats"]["last_error"] = ("study: " + str(exc))[:220]
            st["last_study_attempt_at"] = int(time.time())
            st["last_study_error"] = str(exc)[:240]
            st["stats"]["last_error_at"] = int(time.time())
            save_state(st)
        raise

    created_ids = []
    valid_cats = set(getattr(memory_brain, "CATEGORIES", ("architecture", "decisions", "runbook", "specs", "context", "general")))
    for entry in (parsed.get("brain_entries") or [])[:2]:
        if not isinstance(entry, dict):
            continue
        title = str(entry.get("title") or "").strip().replace("\u2014", " - ").replace("\u2013", "-")[:120]
        content = str(entry.get("content") or "").strip().replace("\u2014", " - ").replace("\u2013", "-")[:4000]
        if not title or not content or title.casefold() in existing_titles:
            continue
        if hasattr(pr_mod, "leaks_secret") and pr_mod.leaks_secret(title + "\n" + content):
            continue
        cat = str(entry.get("category") or "context").strip().lower()
        if cat not in valid_cats:
            cat = "context"
        proj = str(entry.get("project") or "").strip()[:60]
        tags = ["study-loop", "deepseek-study"] + ([re_library.PRIVATE_TAG] if re_batch else []) + [str(t).strip().lower()[:30] for t in (entry.get("tags") or []) if str(t).strip()][:5]
        try:
            saved = memory_brain.write_entry(STUDY_AUTHOR, title=title, content=content, category=cat, tags=tags, project=proj, director=False)
            eid = (saved.get("entry") or {}).get("id")
            if eid:
                created_ids.append(eid)
                existing_titles.add(title.casefold())
        except Exception as exc:
            errorlog.warn("learning", "Hourly study Second Brain write failed", exc)

    summary = str(parsed.get("summary") or "").strip().replace("\u2014", " - ").replace("\u2013", "-")[:400]
    ideas = [x for x in (parsed.get("lesson_ideas") or []) if isinstance(x, dict)][:3]

    studied_now = [d["rel_path"] for d in re_batch if d.get("rel_path")]
    with _LOCK:
        st = load_state()
        st["last_study_at"] = int(time.time())
        st["last_study_attempt_at"] = st["last_study_at"]
        st["last_study_error"] = ""
        st["stats"]["study_runs"] = int(st["stats"].get("study_runs") or 0) + 1
        st["stats"]["brain_entries_created"] = int(st["stats"].get("brain_entries_created") or 0) + len(created_ids)
        if studied_now:
            seen_re = set(st.get("studied_re_paths") or [])
            for rp in studied_now:
                if rp not in seen_re:
                    st["studied_re_paths"].append(rp)
                    seen_re.add(rp)
            st["studied_re_paths"] = st["studied_re_paths"][-5000:]
            st["stats"]["re_docs_studied"] = len(st["studied_re_paths"])
        st["study_runs"].append({
            "at": st["last_study_at"],
            "re_docs": studied_now,
            "model": model,
            "summary": summary,
            "created_brain_ids": created_ids,
            "lesson_ideas": ideas,
        })
        st["study_runs"] = st["study_runs"][-MAX_STUDY_RUNS:]
        save_state(st)

    return {"ok": True, "model": model, "summary": summary, "created_brain_ids": created_ids, "lesson_ideas": ideas, "re_docs_studied": studied_now}


def study_re_doc(pr_mod, rel_path):
    """Distill one specific RE Library document into Second Brain via DeepSeek."""
    st = load_state()
    if not (hasattr(pr_mod, "configured") and pr_mod.configured().get("opencode")):
        raise RuntimeError("OpenCode is not configured on the server")
    model = _resolve_oc_model(pr_mod, st)
    if not model:
        raise RuntimeError("No OpenCode model is available on the server (retired and contributor models are not picked)")
    doc = re_library.read_doc(rel_path, max_chars=12000)
    sym_preview = ", ".join(f"{s['name']}({s['kind']})" for s in (doc.get("symbols") or [])[:25])
    crit_block = _critique_guidance_block(st)
    prompt = (
        "Study this single Reverse-Engineering document and distill its verified engineering facts (functions, RVAs, struct/record layouts, invariants, reviewer checklist) into 1 concise Second Brain entry.\n\n"
        + (f"{crit_block}\n\n" if crit_block else "")
        + f"Path: {doc['rel_path']}\nCategory: {doc['category']}\nTitle: {doc['title']}\n"
        + (f"Extracted symbols: {sym_preview}\n\n" if sym_preview else "\n")
        + f"Document Content:\n{doc['content']}\n"
    )
    raw = opencode_direct.complete(prompt, STUDY_SYSTEM, model, timeout=STUDY_TIMEOUT, max_tokens=1400)
    parsed = _parse_json(raw)
    created_ids = []
    valid_cats = set(getattr(memory_brain, "CATEGORIES", ("architecture", "decisions", "runbook", "specs", "context", "general")))
    for entry in (parsed.get("brain_entries") or [])[:1]:
        if not isinstance(entry, dict):
            continue
        title = str(entry.get("title") or "").strip().replace("\u2014", " - ").replace("\u2013", "-")[:120]
        content = str(entry.get("content") or "").strip().replace("\u2014", " - ").replace("\u2013", "-")[:4000]
        if not title or not content:
            continue
        if hasattr(pr_mod, "leaks_secret") and pr_mod.leaks_secret(title + "\n" + content):
            continue
        cat = str(entry.get("category") or "specs").strip().lower()
        if cat not in valid_cats:
            cat = "specs"
        proj = str(entry.get("project") or "example-repo").strip()[:60]
        tags = [re_library.PRIVATE_TAG, "deepseek-study"] + [str(t).strip().lower()[:30] for t in (entry.get("tags") or []) if str(t).strip()][:5]
        saved = memory_brain.write_entry(STUDY_AUTHOR, title=title, content=content, category=cat, tags=tags, project=proj, director=False)
        eid = (saved.get("entry") or {}).get("id")
        if eid:
            created_ids.append(eid)
    with _LOCK:
        st = load_state()
        if doc["rel_path"] not in set(st.get("studied_re_paths") or []):
            st["studied_re_paths"].append(doc["rel_path"])
            st["studied_re_paths"] = st["studied_re_paths"][-5000:]
        st["stats"]["re_docs_studied"] = len(st["studied_re_paths"])
        st["stats"]["brain_entries_created"] = int(st["stats"].get("brain_entries_created") or 0) + len(created_ids)
        save_state(st)
    return {"ok": True, "model": model, "path": doc["rel_path"], "summary": str(parsed.get("summary") or "")[:300], "created_brain_ids": created_ids}


# ---------------------------------------------------------------------------
# 3. Daily 24-Hour Claude Teacher Critique Loop
# ---------------------------------------------------------------------------

CRITIQUE_SYSTEM = """You are the Senior Claude Teacher reviewing the last 24 hours of work by our 24/7 DeepSeek Study & Lesson Curator agent.

Your job once every 24 hours:
1. Evaluate the Second Brain entries DeepSeek created, the lesson ideas it proposed, and its per-PR lesson curations + scoped opinions.
2. Clearly state:
   - what_went_well: concrete strengths DeepSeek should keep doing.
   - what_to_fix: specific weaknesses (generic fluff, noisy/duplicate entries, missed high-signal patterns, over-long opinions, bad lesson selections).
   - updated_study_guidance: crisp standing rules (5-8 bullets) that DeepSeek will read at the start of EVERY hourly study run and EVERY per-PR curation for the next 24 hours.
   - prune_memory_ids: optional list of integer Second Brain entry IDs (ONLY from the list of DeepSeek-authored entries shown below) that are low-value, wrong, or redundant and should be deleted.
3. ZERO em dashes or en dashes. ZERO secrets or personal names.

Return ONLY valid JSON (no markdown fences):
{"what_went_well": "...", "what_to_fix": "...", "updated_study_guidance": "...", "prune_memory_ids": []}"""


def run_daily_critique(pr_mod, force=False):
    st = load_state()
    now = int(time.time())
    if not force:
        if not st.get("enabled") or not st.get("daily_critique_enabled", True):
            return {"skipped": "disabled"}
        if st.get("last_critique_at") and now - int(st["last_critique_at"]) < DAILY_SEC:
            return {"skipped": "not_due"}
        if _in_backoff(st, "critique", now):
            return {"skipped": "backoff"}
    if not (hasattr(pr_mod, "configured") and pr_mod.configured().get("claude")):
        raise RuntimeError("Claude is not signed in on the server")

    model = str(st.get("claude_model") or DEFAULT_CLAUDE_MODEL)
    cutoff = now - DAILY_SEC
    recent_runs = [r for r in (st.get("study_runs") or []) if int(r.get("at") or 0) >= cutoff] or (st.get("study_runs") or [])[-5:]
    recent_curations = [c for c in (st.get("recent_curations") or []) if int(c.get("at") or 0) >= cutoff] or (st.get("recent_curations") or [])[-10:]

    # Collect DeepSeek-authored Second Brain entries so Claude can review and optionally prune bad ones
    study_entries = []
    allowed_prune_ids = set()
    try:
        mb = memory_brain.list_entries(tag="deepseek-study", limit=30, include_content=True)
        for e in mb.get("entries") or []:
            if (e.get("created_by") or e.get("author")) == STUDY_AUTHOR:
                allowed_prune_ids.add(int(e["id"]))
                study_entries.append(f"- ID={e['id']} [{e.get('category')}/{e.get('project')}] {e.get('title')}: {str(e.get('content') or '')[:320]}")
    except Exception:
        pass

    run_lines = [f"- {r.get('summary','')[:200]} (created={r.get('created_brain_ids')}, ideas={len(r.get('lesson_ideas') or [])})" for r in recent_runs[-12:]]
    cur_lines = [f"- {c.get('repo')}#{c.get('number')}: picked {c.get('selected_ids')} of {c.get('candidates')} | opinion: {c.get('opinion_preview','')[:180]}" for c in recent_curations[-12:]]

    prompt = (
        f"24-Hour Claude Teacher Review of DeepSeek Study & Lesson Curator\n\n"
        f"Previous Teaching Guidance:\n{(st.get('latest_critique') or {}).get('updated_study_guidance') or '(none yet)'}\n\n"
        f"DeepSeek-Authored Second Brain Entries ({len(study_entries)}):\n" + ("\n".join(study_entries) or "(none)") + "\n\n"
        f"Recent Hourly Study Runs ({len(run_lines)}):\n" + ("\n".join(run_lines) or "(none)") + "\n\n"
        f"Recent Per-PR Lesson Curations & Opinions ({len(cur_lines)}):\n" + ("\n".join(cur_lines) or "(none)") + "\n"
    )
    try:
        env = pr_mod.claude_env(model)
        out = pr_mod.cli_execute(prompt, CRITIQUE_SYSTEM, model, "low", cwd=None, turns=1, timeout=CRITIQUE_TIMEOUT, env=env)
        if out.returncode != 0 or not (out.stdout or "").strip():
            raise RuntimeError(pr_mod.cli_failure(out) if hasattr(pr_mod, "cli_failure") else f"claude exit {out.returncode}")
        text, usage = pr_mod.parse_cli_output(out.stdout)
        if hasattr(pr_mod, "usage_add") and usage:
            pr_mod.usage_add(model, usage)
        parsed = _parse_json(text)
    except Exception as exc:
        with _LOCK:
            st = load_state()
            st["stats"]["critique_errors"] = int(st["stats"].get("critique_errors") or 0) + 1
            st["stats"]["last_error"] = ("critique: " + str(exc))[:220]
            st["last_critique_attempt_at"] = int(time.time())
            st["last_critique_error"] = str(exc)[:240]
            st["stats"]["last_error_at"] = int(time.time())
            save_state(st)
        raise

    clean = lambda v, lim: str(v or "").strip().replace("\u2014", " - ").replace("\u2013", "-")[:lim]
    well = clean(parsed.get("what_went_well"), 1000)
    fix = clean(parsed.get("what_to_fix"), 1200)
    guidance = clean(parsed.get("updated_study_guidance"), 1800)

    pruned = []
    for raw_id in (parsed.get("prune_memory_ids") or [])[:10]:
        try:
            eid = int(raw_id)
        except (ValueError, TypeError):
            continue
        if eid in allowed_prune_ids:
            try:
                memory_brain.delete_entry(STUDY_AUTHOR, eid, director=True)
                pruned.append(eid)
            except Exception:
                pass

    crit_record = {
        "at": int(time.time()),
        "model": model,
        "what_went_well": well,
        "what_to_fix": fix,
        "updated_study_guidance": guidance,
        "pruned_ids": pruned,
    }
    with _LOCK:
        st = load_state()
        st["last_critique_at"] = crit_record["at"]
        st["last_critique_attempt_at"] = crit_record["at"]
        st["last_critique_error"] = ""
        st["latest_critique"] = crit_record
        st["stats"]["critiques"] = int(st["stats"].get("critiques") or 0) + 1
        st["stats"]["brain_entries_pruned"] = int(st["stats"].get("brain_entries_pruned") or 0) + len(pruned)
        st["critiques"].append(crit_record)
        st["critiques"] = st["critiques"][-MAX_CRITIQUES:]
        save_state(st)

    try:
        dm = (
            f"[24h Claude Teacher Critique -> DeepSeek Study & Curator ({model})]\n"
            f"Good: {well[:300]}\n"
            f"Fix: {fix[:300]}\n"
            f"Pruned study brain entries: {pruned or 'none'}"
        )
        chat.post_director_dm("example-user/nomad-director", dm)
    except Exception:
        pass

    return {"ok": True, **crit_record}


def status_view(pr_mod):
    st = load_state()
    return {
        "running": bool(_STARTED and not _STOP.is_set()),
        "opencode_model_resolved": _resolve_oc_model(pr_mod, st),
        "config": {
            "enabled": st["enabled"],
            "curate_enabled": st["curate_enabled"],
            "hourly_study_enabled": st["hourly_study_enabled"],
            "daily_critique_enabled": st["daily_critique_enabled"],
            "opencode_model": st["opencode_model"],
            "claude_model": st["claude_model"],
        },
        "last_study_at": st["last_study_at"],
        "last_critique_at": st["last_critique_at"],
        "last_study_attempt_at": st["last_study_attempt_at"],
        "last_study_error": st["last_study_error"],
        "last_critique_attempt_at": st["last_critique_attempt_at"],
        "last_critique_error": st["last_critique_error"],
        "latest_critique": st["latest_critique"],
        "stats": st["stats"],
        "recent_curations": list(reversed(st["recent_curations"][-10:])),
        "study_runs": list(reversed(st["study_runs"][-10:])),
        "critiques": list(reversed(st["critiques"][-5:])),
    }


def apply_action(pr_mod, body):
    if not isinstance(body, dict):
        raise ValueError("expected a JSON object")
    action = str(body.get("action") or "save").strip().lower()
    if action == "run_study":
        res = run_hourly_study(pr_mod, force=True)
        return {"ok": True, "study": res, "status": status_view(pr_mod)}
    if action == "run_critique":
        res = run_daily_critique(pr_mod, force=True)
        return {"ok": True, "critique": res, "status": status_view(pr_mod)}
    if action != "save":
        raise ValueError("unknown action")
    with _LOCK:
        st = load_state()
        for k in ("enabled", "curate_enabled", "hourly_study_enabled", "daily_critique_enabled"):
            if k in body:
                st[k] = bool(body[k])
        if "opencode_model" in body:
            st["opencode_model"] = str(body["opencode_model"] or "").strip()
        if "claude_model" in body:
            cm = str(body["claude_model"] or DEFAULT_CLAUDE_MODEL).strip().lower()
            if cm not in ("sonnet", "opus", "haiku"):
                raise ValueError("claude_model must be sonnet, opus, or haiku")
            st["claude_model"] = cm
        save_state(st)
    _WAKE.set()
    return status_view(pr_mod)


def _loop(pr_mod):
    # Wait 2 minutes after boot before first scheduled check so startup stays light
    _WAKE.wait(timeout=120)
    _WAKE.clear()
    while not _STOP.is_set():
        try:
            st = load_state()
            if st.get("enabled"):
                now = int(time.time())
                if st.get("hourly_study_enabled", True) and (not st.get("last_study_at") or now - int(st["last_study_at"]) >= HOURLY_SEC):
                    if hasattr(pr_mod, "configured") and pr_mod.configured().get("opencode"):
                        try:
                            run_hourly_study(pr_mod, force=False)
                        except Exception as exc:
                            print("study_loop hourly error:", exc, flush=True)
                if st.get("daily_critique_enabled", True) and st.get("last_study_at") and (not st.get("last_critique_at") or now - int(st["last_critique_at"]) >= DAILY_SEC):
                    if hasattr(pr_mod, "configured") and pr_mod.configured().get("claude"):
                        try:
                            run_daily_critique(pr_mod, force=False)
                        except Exception as exc:
                            print("study_loop daily critique error:", exc, flush=True)
        except Exception as exc:
            print("study_loop error:", exc, flush=True)
        _WAKE.wait(timeout=60)
        _WAKE.clear()


def start(pr_mod):
    global _STARTED
    if _STARTED:
        return
    _STARTED = True
    _STOP.clear()
    threading.Thread(target=_loop, args=(pr_mod,), name="study-loop", daemon=True).start()
