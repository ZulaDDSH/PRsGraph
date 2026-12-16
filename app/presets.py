"""Settings presets: named sets of values for the settings on the Settings tabs and the Learning page, applied in one step (Settings > Presets).

Each preset gives a value for every setting, in the server's own setting names, apart from KEEP. Two parts depend on the server:

- The reviewer. A preset says "opencode" (OpenCode reviews when the server lists OpenCode models, otherwise Claude with the preset's Claude model) or
  "claude". `resolve` turns that into the settings this server has: `default_reviewer` and `claude_model` where the server splits the reviewer picks,
  or one `default_model` (keeping the current OpenCode model when it already is one) where it does not.
- KEEP: which OpenCode model runs, committing the learning data to the repositories, and the local model in the second check. Each depends on how
  this server is set up, so every preset leaves them as they are.

`view` lists each preset resolved for this server with the settings it would change, so the page can show them before anything is saved.
`apply` checks every value first, then saves the main settings (`update_settings`) and the learning settings (`learning.save_settings`) together. Before it
writes, it journals the settings files and the automatic-review cutoff (auto_since, which `update_settings` moves as a side effect), and puts all of them back if
a write fails or the server stops half way.
Presets never hold, take or return a key or token: keys live in the server's secrets folder and are not settings. Reviewer notes are not touched.

pr_review sets PR to itself when it is loaded (it runs as __main__, so this module cannot import it).
"""
import learning

PR = None
PENDING = "preset-pending.json"

PRESETS = (
    {"id": "balanced", "title": "Balanced",
     "summary": "The recommended starting point, close to the settings a new server starts with. OpenCode reviews when the server lists OpenCode models (Claude Sonnet "
                "otherwise) at Standard depth, a second check looks at medium and high findings, and reviews are posted with code suggestions. "
                "Nothing runs on its own and nothing blocks merging.",
     "reviewer": "opencode", "claude_model": "sonnet",
     "settings": {"default_effort": "medium", "verify": True, "opencode_checker": "sonnet", "check_min_severity": "medium", "check_strictness": "strict", "audit_every": 0,
                  "claude_cap": 50_000, "auto_post": True, "inline_suggestions": True, "edit_comment_in_place": False, "comment_style": "board", "followup_min_severity": "medium",
                  "auto_review": False, "auto_review_merged": False, "enforce_draft": False, "ready_status": True, "ready_allows": "none", "skip_draft_auto_review": False, "high_risk_claude": False},
     "learning": {"approval": False, "votes": 3, "block": False, "block_severity": "high"}},
    {"id": "strict", "title": "Strict",
     "summary": "For code that must not ship with bugs. Claude Opus reviews at Thorough depth, Opus re-checks every finding (the 1 in 5 full audit is set "
                "too, but only OpenCode reviews run it), every new pull request is reviewed and ones marked ready too early go back to draft. Learned lessons wait for a person, "
                "and open medium and high findings block merging. Uses the most of the server's Claude plan.",
     "reviewer": "claude", "claude_model": "opus",
     "settings": {"default_effort": "high", "verify": True, "opencode_checker": "opus", "check_min_severity": "low", "check_strictness": "strict", "audit_every": 5,
                  "claude_cap": 250_000, "auto_post": True, "inline_suggestions": True, "edit_comment_in_place": False, "comment_style": "board", "followup_min_severity": "low",
                  "auto_review": True, "auto_review_merged": False, "enforce_draft": True, "ready_status": True, "ready_allows": "none", "skip_draft_auto_review": False, "high_risk_claude": True},
     "learning": {"approval": True, "votes": 5, "block": True, "block_severity": "medium"}},
    {"id": "fast", "title": "Fast and light",
     "summary": "Quick reviews that use the least of the server's Claude plan. OpenCode reviews when the server lists OpenCode models (Claude Haiku "
                "otherwise) at Quick depth with no second check, and follow-up reviews only report new high findings. Nothing runs on its own, "
                "nothing blocks merging, and open low findings do not stop a pull request being marked ready to merge.",
     "reviewer": "opencode", "claude_model": "haiku",
     "settings": {"default_effort": "low", "verify": False, "opencode_checker": "sonnet", "check_min_severity": "high", "check_strictness": "strict", "audit_every": 0,
                  "claude_cap": 25_000, "auto_post": True, "inline_suggestions": True, "edit_comment_in_place": False, "comment_style": "board", "followup_min_severity": "high",
                  "auto_review": False, "auto_review_merged": False, "enforce_draft": False, "ready_status": True, "ready_allows": "low", "skip_draft_auto_review": True, "high_risk_claude": False},
     "learning": {"approval": False, "votes": 3, "block": False, "block_severity": "high"}},
    {"id": "handsoff", "title": "Hands-off",
     "summary": "The server does the routine work. Every new pull request is reviewed and posted on its own, ones marked ready too early go back to "
                "draft, lessons switch on by themselves, and only open high findings block merging. OpenCode reviews when the server lists OpenCode "
                "models (Claude Sonnet otherwise), with a second check and, on OpenCode reviews, a full audit on 1 in 20 commits. Open low findings do not stop a pull "
                "request being marked ready to merge.",
     "reviewer": "opencode", "claude_model": "sonnet",
     "settings": {"default_effort": "medium", "verify": True, "opencode_checker": "sonnet", "check_min_severity": "medium", "check_strictness": "strict", "audit_every": 20,
                  "claude_cap": 50_000, "auto_post": True, "inline_suggestions": True, "edit_comment_in_place": False, "comment_style": "board", "followup_min_severity": "medium",
                  "auto_review": True, "auto_review_merged": False, "enforce_draft": True, "ready_status": True, "ready_allows": "low", "skip_draft_auto_review": False, "high_risk_claude": True},
     "learning": {"approval": False, "votes": 3, "block": True, "block_severity": "high"}},
)
BY_ID = {p["id"]: p for p in PRESETS}
REVIEWERS = ("opencode", "claude")
# Left as they are by every preset, and why (shown under each preview).
KEEP = {"opencode_model": "which OpenCode model runs depends on the models this server lists",
        "helper_model": "which OpenCode helper model runs depends on the models this server lists",
        "meta_model": "which Meta model runs stays a separate choice",
        "publish": "it commits files to the team's repositories, so it stays a separate choice",
        "local_filter": "it needs the local model set up on the server first",
        "share_learning": "who may see what one repository's pull requests taught is a separate choice",
        "auto_commit_suggestions": "it commits code fixes to pull request branches, so it stays a separate choice"}
# Learning settings a preset may set, checked the way learning.save_settings checks them.
LEARNING_VALID = {"approval": lambda v: isinstance(v, bool), "block": lambda v: isinstance(v, bool),
                  "votes": lambda v: isinstance(v, int) and not isinstance(v, bool) and 2 <= v <= 10,
                  "block_severity": lambda v: v in learning.BLOCK_LEVELS}


def same(a, b):
    """Equal and of the same type, so True is not taken for 1."""
    return type(a) is type(b) and a == b


def has_picks(current):
    """True when this server splits the reviewer into default_reviewer, opencode_model and claude_model."""
    return "default_reviewer" in current


def valid(key, value):
    check = PR.SETTING_VALID.get(key) or getattr(PR, "PICK_VALID", {}).get(key)
    return bool(check) and check(value)


def resolve(preset, current):
    """The main settings and the learning settings this preset sets on this server, as two dicts. Keys the server does not have and values it
    would refuse are left out, so applying never fails half way."""
    main = dict(preset["settings"])
    use_oc = preset["reviewer"] == "opencode" and bool(PR.OPENCODE_MODELS)
    if has_picks(current):
        main.update(default_reviewer="opencode" if use_oc else "claude", claude_model=preset["claude_model"])
    elif use_oc:
        saved = current.get("default_model")
        main["default_model"] = saved if saved in PR.OPENCODE_MODELS else next(iter(PR.OPENCODE_MODELS))
    else:
        main["default_model"] = preset["claude_model"]
    main = {k: v for k, v in main.items() if k in current and valid(k, v)}
    learn = {k: v for k, v in preset["learning"].items() if k in LEARNING_VALID and LEARNING_VALID[k](v)}
    return main, learn


def kept(current, learn_now):
    """The settings every preset leaves alone, with their current values. One with no value here (no OpenCode model on a server without any) is left out."""
    both = dict(learn_now, **current)
    return [{"key": k, "why": why, "value": both[k]} for k, why in KEEP.items() if both.get(k) not in (None, "")]


def notes(preset, main):
    out = []
    claude = not (preset["reviewer"] == "opencode" and PR.OPENCODE_MODELS)
    if claude and preset["reviewer"] == "opencode":
        out.append(f"This server lists no OpenCode models, so reviews run on Claude {PR.MODEL_LABEL.get(preset['claude_model'], preset['claude_model'])}.")
    if claude and main.get("audit_every"):
        out.append(f"Full audits (1 in {main['audit_every']} commits) only run on OpenCode reviews, so with Claude reviewing none will run. The setting still applies "
                   "to a review run with an OpenCode model.")
    cap, need = main.get("claude_cap"), PR.grading.audit_min_cap(main.get("check_strictness") == "strict")
    if not claude and main.get("audit_every") and cap and cap < need:
        out.append(f"Full audits (1 in {main['audit_every']} commits) need a Claude token cap of at least {need:,} so the second check keeps its share: with the cap of "
                   f"{cap:,} no audit runs.")
    return out


def view():
    """Every preset for this server, the settings it would change, and the current values of every setting a preset touches or keeps."""
    current, learn_now = PR.load_settings(), learning.settings()
    out, keys = [], set()
    for p in PRESETS:
        main, learn = resolve(p, current)
        keys.update(main)
        changes = [k for k, v in main.items() if not same(current.get(k), v)] + [k for k, v in learn.items() if not same(learn_now.get(k), v)]
        out.append({"id": p["id"], "title": p["title"], "summary": p["summary"], "settings": main, "learning": learn, "changes": changes,
                    "matches": not changes, "notes": notes(p, main)})
    keep = kept(current, learn_now)
    keys.update(x["key"] for x in keep if x["key"] in current)
    return {"presets": out, "current": {"settings": {k: current[k] for k in sorted(keys)}, "learning": dict(learn_now)}, "keep": keep}


def settings_files():
    return {"settings.json": PR.DATA / "settings.json", "learnings/" + learning.SETTINGS_NAME: PR.DATA / "learnings" / learning.SETTINGS_NAME,
            "auto_since": PR.DATA / "auto_since"}


def snapshot():
    return {name: file.read_text(encoding="utf-8") if file.exists() else None for name, file in settings_files().items()}


def restore(saved):
    for name, file in settings_files().items():
        if name not in saved:
            continue
        text = saved[name]
        if text is None:
            file.unlink(missing_ok=True)
        else:
            tmp = file.with_suffix(".tmp")
            tmp.write_text(text, encoding="utf-8")
            tmp.replace(file)


def recover():
    pending = PR.read_json(PR.DATA / PENDING)
    if pending is None:
        return False
    with PR.FILE_LOCK:
        restore(pending.get("files") if isinstance(pending.get("files"), dict) else {})
        try:
            learning.save_settings({})
        except Exception as exc:
            PR.errorlog.report("server", "Refreshing lessons after undoing an unfinished preset failed", exc)
            return False
        (PR.DATA / PENDING).unlink(missing_ok=True)
    print("undid a preset that did not finish applying", flush=True)
    return True


def apply(preset_id):
    """Save every setting the preset changes, main and learning, and return the new settings and presets view."""
    preset = BY_ID.get(preset_id) if isinstance(preset_id, str) else None
    if preset is None:
        raise ValueError("unknown preset")
    with PR.FILE_LOCK:
        current, learn_now = PR.load_settings(), learning.settings()
        main, learn = resolve(preset, current)
        main = {k: v for k, v in main.items() if not same(current.get(k), v)}
        learn = {k: v for k, v in learn.items() if not same(learn_now.get(k), v)}
        if main or learn:
            before = snapshot()
            PR.write_json(PR.DATA / PENDING, {"files": before})
            try:
                if main:
                    PR.update_settings(main)
                if learn:
                    learning.save_settings(learn)
            except Exception:
                restore(before)
                (PR.DATA / PENDING).unlink(missing_ok=True)
                raise
            (PR.DATA / PENDING).unlink(missing_ok=True)
    return dict(view(), applied=preset_id, settings_view=PR.settings_view())


def get_route(query):
    return 200, view()


def post_route(body):
    if set(body) - {"id", "_user"}:
        raise ValueError("a preset is applied by its id only")
    return 200, apply(body.get("id"))


ROUTES = {"/review/api/presets": get_route}
POST_ROUTES = {"/review/api/presets": post_route}
