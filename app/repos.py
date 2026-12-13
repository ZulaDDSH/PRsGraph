"""Repositories the dashboard lists and reviews (Settings > Repositories).

Two sources, merged in this order:
- REPOS in the server's .env (ENV_REPOS). Fixed: changed only on the server, then a restart.
- Repositories added on the Settings page, kept in DATA/repos.json. Only SETTINGS_OWNERS may add or remove them (the route is in
  pr_review.OWNER_ROUTES), and the change applies at once for everyone, without a restart.

PR.REPOS is the one list every module reads. refresh() rebuilds it in place, so code that holds PR.REPOS sees the change. Before a repository is
added, the server checks that its GitHub token can see it and list its pull requests, and stores the name as GitHub spells it. Removing a
repository only stops listing and reviewing it: its reviews, findings and lessons stay where they are.

pr_review sets PR to itself when it is loaded (it runs as __main__, so this module cannot import it).
"""
import contextlib
import fnmatch
import json
import os
import re
import threading
import urllib.error

import commands
import errorlog

PR = None
NAME_RE = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})/[A-Za-z0-9._-]{1,100}")
URL_RE = re.compile(r"(?:https?://)?(?:www\.)?github\.com/", re.I)
MAX_ADDED = 50
LOCK = threading.RLock()
FOLDERS = threading.RLock()
PASS = threading.local()


def path():
    return PR.DATA / "repos.json"


def valid(name):
    return isinstance(name, str) and bool(NAME_RE.fullmatch(name)) and name.split("/")[1] not in (".", "..")


def parse(text):
    """owner/name from what someone typed: owner/name itself, or a github.com link to the repository or to a page in it. None if it is neither."""
    if not isinstance(text, str):
        return None
    t = text.strip()
    t = t[URL_RE.match(t).end():] if URL_RE.match(t) else t
    parts = re.split(r"[/?#]", t)
    if len(parts) < 2:
        return None
    name = parts[0] + "/" + re.sub(r"\.git$", "", parts[1])
    return name if valid(name) else None


def same(a, b):
    return a.lower() == b.lower()  # GitHub names ignore case


def canonical(name):
    """The spelling of the repository in PR.REPOS (the one every module compares and keeps data under), or `name` when it is not listed."""
    return next((x for x in PR.REPOS if same(x, name)), name)


def names(folder):
    try:
        return os.listdir(folder)
    except (FileNotFoundError, NotADirectoryError, PermissionError):
        return []


@contextlib.contextmanager
def one_pass(repo_names):
    previous = getattr(PASS, "folders", None)
    PASS.folders = {}
    try:
        for repo in repo_names:
            for kind in ("reviews", "findings"):  # ordering: reviews before findings
                by_number(folder(PR.DATA / kind, repo))
        yield
    finally:
        PASS.folders = previous


def by_number(where):
    try:
        changed = os.stat(where).st_mtime_ns
    except OSError:
        changed = None
    held = PASS.folders.get(where)
    if held is None or held[0] != changed:
        groups = {}
        for name in names(where):
            groups.setdefault(name.split("-", 1)[0], []).append(name)
        held = PASS.folders[where] = (changed, groups)
    return held[1]


def listed(where, pattern):
    """Names in `where` matching `pattern` ("<number>-..."), or None outside one_pass."""
    if getattr(PASS, "folders", None) is None:
        return None
    return fnmatch.filter(by_number(where).get(pattern.split("-", 1)[0], ()), pattern)


def glob(where, pattern):
    found = listed(where, pattern)
    return where.glob(pattern) if found is None else [where / name for name in found]


def merge_folder(src, dst):
    """Move what is in folder `src` into `dst` and remove `src`. When both hold a file, the newer stays and the older is kept next to it as
    <name>.case-conflict[N]. Returns the names that clashed."""
    clashes = []
    for item in sorted(src.iterdir()):
        target = dst / item.name
        if not target.exists():
            os.replace(item, target)
        elif item.is_dir() and target.is_dir():
            clashes += merge_folder(item, target)
        else:
            clashes.append(item.name)
            aside, n = dst / f"{item.name}.case-conflict", 1
            while aside.exists():
                n += 1
                aside = dst / f"{item.name}.case-conflict{n}"
            if item.stat().st_mtime > target.stat().st_mtime:
                os.replace(target, aside)
                os.replace(item, target)
            else:
                os.replace(item, aside)
    try:
        src.rmdir()
    except OSError:
        pass
    return clashes


def folder(base, repo):
    """base/<owner>__<name> in the repository's canonical spelling. A folder an earlier spelling of the name made (a case-only change in REPOS,
    or the repository moved to Settings under GitHub's spelling) is moved there first, so its reviews, findings, history, commands and code index
    stay with the repository."""
    want = base / canonical(repo).replace("/", "__")
    try:
        others = [n for n in os.listdir(base) if n != want.name and n.lower() == want.name.lower()]
    except OSError:
        return want
    with FOLDERS:
        for name in others:
            src = base / name
            if not src.is_dir():
                continue
            if want.exists() and not os.path.samefile(src, want):
                clashes = merge_folder(src, want)
                errorlog.warn("data", f"Merged the data kept under {name} into {want.name} (the same repository spelled differently)"
                              + (f"; {len(clashes)} file(s) existed in both, the older copies are kept as .case-conflict" if clashes else ""), repo=repo)
            else:
                os.rename(src, want)
    return want


def stored():
    raw = PR.read_config(path(), lambda d: isinstance(d.get("added", []), list) and all(valid(name) for name in d.get("added", [])))
    if raw is None:
        return None
    out = []
    for name in raw.get("added") or []:
        if valid(name) and not any(same(name, x) for x in out):
            out.append(name)
    return out


def added():
    return (stored() or [])[:MAX_ADDED]


def readable():
    names = stored()
    if names is None or path() in PR.UNREADABLE:
        raise ValueError("The saved repository list (repos.json on the server) cannot be read, so nothing can be added or removed until it is fixed or deleted. It is left as it is")
    return names


def refresh():
    """Rebuild PR.REPOS from REPOS in .env and the added list, and make the next pull request listing go to GitHub again."""
    with LOCK:
        merged = []
        for name in list(PR.ENV_REPOS) + added():
            if not any(same(name, x) for x in merged):
                merged.append(name)
        with PR.PRS_CONFIG_LOCK:
            PR.REPOS[:] = merged
            PR.PRS.update(at=0.0, gen=PR.PRS.get("gen", 0) + 1, data=[r for r in PR.PRS.get("data") or [] if r.get("repo") in merged],
                          errors={r: e for r, e in (PR.PRS.get("errors") or {}).items() if r in merged},
                          retry={r: at for r, at in (PR.PRS.get("retry") or {}).items() if r in merged},
                          limited=set(PR.PRS.get("limited") or ()) & set(merged))
        return merged


def view():
    """What the Settings page shows. errors and open come from the last pull request listing (empty before the first one)."""
    errors, listed = PR.PRS.get("errors") or {}, PR.PRS.get("at", 0) > 0
    open_count = {r: sum(1 for p in PR.PRS.get("data") or [] if p.get("repo") == r) for r in PR.REPOS} if listed else {}
    names = stored()
    unread = "The saved repository list cannot be read, so none can be added or removed until it is fixed. See the Logs page." if names is None or path() in PR.UNREADABLE else ""
    return {"server": list(PR.ENV_REPOS), "added": (names or [])[:MAX_ADDED], "max": MAX_ADDED, "error": unread,
            "errors": {r: e for r, e in errors.items() if r in PR.REPOS}, "open": {r: n for r, n in open_count.items() if r not in errors}}


def check(name):
    """GitHub's spelling of the repository, after checking that the server's token can see it and list its pull requests.
    Raises ValueError with a reason the page can show; PR.Missing when no token is set."""
    try:
        meta = json.loads(PR.gh(f"/repos/{name}"))
    except urllib.error.HTTPError as exc:
        if exc.code == 401:
            raise ValueError("GitHub refused the server's token (401). Renew it in secrets/github-token on the server") from None
        if exc.code in (403, 404):
            raise ValueError(f"the server's GitHub token cannot see {name}. Check the name, and on GitHub add the repository to the token's "
                             "repository access") from None
        raise
    full = meta.get("full_name") if isinstance(meta, dict) else None
    if not valid(full):
        raise ValueError("GitHub did not say which repository that is")
    try:
        PR.gh(f"/repos/{full}/pulls?state=open&per_page=1")
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403, 404):
            raise ValueError(f"the server's GitHub token can see {full} but cannot list its pull requests. Give the token Pull requests "
                             "access to it on GitHub") from None
        raise
    return full


def add(text):
    name = parse(text)
    if name is None:
        raise ValueError("expected owner/name, or a github.com link to the repository")
    if any(same(name, x) for x in PR.REPOS):
        raise ValueError(f"{name} is already reviewed")
    if len(readable()) >= MAX_ADDED:
        raise ValueError(f"at most {MAX_ADDED} repositories can be added here. Remove one first, or list more in REPOS in the server's .env")
    full = check(name)  # outside the lock: it waits on GitHub
    with LOCK, PR.FILE_LOCK:
        now = readable()
        if any(same(full, x) for x in list(PR.ENV_REPOS) + now):
            raise ValueError(f"{full} is already reviewed")
        if len(now) >= MAX_ADDED:
            raise ValueError(f"at most {MAX_ADDED} repositories can be added here. Remove one first, or list more in REPOS in the server's .env")
        PR.write_json(path(), {"added": now + [full]})
        refresh()
    return full


def remove(text, activity=None):
    name = parse(text)
    if name is None:
        raise ValueError("expected owner/name")
    with PR.POST_LOCK, LOCK, PR.FILE_LOCK:  # POST_LOCK first (post_review takes it before FILE_LOCK): a post in flight ends before the removal
        now = readable()
        found = next((x for x in now if same(name, x)), None)
        if found is None:
            if any(same(name, x) for x in PR.ENV_REPOS):
                raise ValueError(f"{name} is set in REPOS in the server's .env. Remove it there and restart the server")
            raise ValueError(f"{name} is not in the list")
        PR.write_json(path(), {"added": [x for x in now if x != found]})
        refresh()
    cancelled, refused = PR.cancel_status(found)
    if activity is not None:
        with PR.RUN_LOCK:
            states = [entry.get("state") for key, entry in commands.RUN.items() if key[0] == found]
        activity.update(cancelled_reviews=cancelled, finishing_reviews=refused, running_commands=states.count("running"), queued_commands=states.count("queued"))
    return found


def post_route(body):
    if set(body) - {"action", "repo", "_user"}:
        raise ValueError("expected an action and a repository")
    action, activity = body.get("action"), {}
    if action == "add":
        changed = add(body.get("repo"))
    elif action == "remove":
        changed = remove(body.get("repo"), activity)
    else:
        raise ValueError("action must be add or remove")
    print("audit repos", body.get("_user"), action, changed, flush=True)
    return 200, dict(view(), changed=changed, **({"activity": activity} if action == "remove" else {}))


POST_ROUTES = {"/review/api/repos": post_route}
