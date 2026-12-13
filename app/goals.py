"""The Goals page (#goals): goals made of segments, each segment a list of milestones that are ticked off. Kept in DATA/goals.json."""
import json
import re
import time
import uuid

PR = None  # set by pr_review
KEYS = ("goal", "segment", "milestone")
CHILDREN = ("segments", "milestones")
LIMITS = (50, 12, 40)  # goals, segments per goal, milestones per segment
MAX_TITLE = 200
MAX_DESCRIPTION = 10_000
MAX_OWNER = 64
PRIORITIES = ("", "p0", "p1", "p2")
LINK_KINDS = ("doc", "pr", "url")
MAX_LINKS = 12
UNREADABLE = "The saved goals cannot be read, so nothing was changed. The server owner has to repair goals.json."
GONE = "That goal, segment or milestone no longer exists."
UNSAVED = "The server could not save the goals, so nothing was changed."


def path():
    return PR.DATA / "goals.json"


def check_shape(items, level=0):
    """Raises ValueError unless items is a list of well formed goals (level 0), segments (1) or milestones (2)."""
    if not isinstance(items, list):
        raise ValueError("a list is missing")
    for item in items:
        if not (isinstance(item, dict) and isinstance(item.get("id"), str) and isinstance(item.get("title"), str)):
            raise ValueError("an entry lacks an id or a title")
        if level == 0:
            if "archived" in item and not isinstance(item["archived"], bool):
                raise ValueError("a goal has a non-boolean archived flag")
            if "archived_at" in item and (isinstance(item["archived_at"], bool) or not isinstance(item["archived_at"], (int, float))):
                raise ValueError("a goal has a bad archived_at timestamp")
            if "description" in item and not isinstance(item["description"], str):
                raise ValueError("a goal has a non-string description")
            if "owner" in item and not isinstance(item["owner"], str):
                raise ValueError("a goal has a non-string owner")
            if "depends_on" in item and not (isinstance(item["depends_on"], list) and all(isinstance(x, str) for x in item["depends_on"])):
                raise ValueError("a goal has a bad depends_on list")
            if "priority" in item and item["priority"] not in PRIORITIES:
                raise ValueError("a goal has a bad priority")
            if "updated_at" in item and (isinstance(item["updated_at"], bool) or not isinstance(item["updated_at"], (int, float))):
                raise ValueError("a goal has a bad updated_at timestamp")
            if "links" in item and not (isinstance(item["links"], list) and all(isinstance(x, dict) and isinstance(x.get("kind"), str) and isinstance(x.get("id"), str) for x in item["links"])):
                raise ValueError("a goal has a bad links list")
        if level < len(CHILDREN):
            check_shape(item.get(CHILDREN[level]), level + 1)
        elif not isinstance(item.get("done"), bool):
            raise ValueError("a milestone lacks done")


def load():
    """The saved goals. Raises PR.Missing for a file that exists but cannot be read: a write must never replace it with an empty list."""
    try:
        goals = json.loads(path().read_text(encoding="utf-8"))["goals"]
        check_shape(goals)
    except FileNotFoundError:
        return []
    except (OSError, ValueError, KeyError, TypeError) as exc:
        PR.errorlog.report("server", "Saved goals.json cannot be read", exc)
        raise PR.Missing(UNREADABLE)
    return goals


def title(body):
    value = body.get("title")
    value = value.strip() if isinstance(value, str) else ""
    if not 0 < len(value) <= MAX_TITLE:
        raise ValueError(f"Enter a name of at most {MAX_TITLE} characters.")
    return value


def description(body):
    value = body.get("description")
    if not isinstance(value, str):
        raise ValueError("bad request")
    value = value.strip()
    if len(value) > MAX_DESCRIPTION:
        raise ValueError(f"Enter a description of at most {MAX_DESCRIPTION} characters.")
    return value


def owner_name(body):
    value = body.get("owner")
    if not isinstance(value, str):
        raise ValueError("bad request")
    value = value.strip().lstrip("@").strip()
    if len(value) > MAX_OWNER:
        raise ValueError(f"Enter an owner of at most {MAX_OWNER} characters.")
    return value


def priority_val(body):
    value = body.get("priority")
    if not isinstance(value, str):
        raise ValueError("bad request")
    value = value.strip().lower()
    if value not in PRIORITIES:
        raise ValueError("Priority must be p0, p1, p2, or empty.")
    return value


def clean_links(raw):
    if not isinstance(raw, list) or len(raw) > MAX_LINKS:
        raise ValueError(f"A goal can have at most {MAX_LINKS} links.")
    out = []
    seen = set()
    for item in raw:
        if not isinstance(item, dict):
            raise ValueError("bad request")
        kind = str(item.get("kind") or "").strip().lower()
        ref = str(item.get("id") or "").strip()
        label = str(item.get("label") or ref).strip()[:120]
        if kind not in LINK_KINDS or not ref or len(ref) > 300:
            raise ValueError("Invalid link entry.")
        if kind == "url" and not (ref.startswith("https://") or ref.startswith("http://")):
            raise ValueError("URL links must start with http:// or https://.")
        key = (kind, ref)
        if key in seen:
            continue
        seen.add(key)
        out.append({"kind": kind, "id": ref, "label": label or ref})
    return out


def clean_path(raw):
    s = re.sub(r"^(?:\./|/)+", "", str(raw or "").strip().replace("\\", "/")).rstrip("/")
    return "" if s == "." else s


def clean_code_scope(raw):
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ValueError("code_scope must be an object")
    graph = str(raw.get("graph") or "").strip()[:120]
    raw_paths = raw.get("paths")
    if raw_paths is None:
        raw_paths = []
    if isinstance(raw_paths, str):
        raw_paths = [p.strip() for p in re.split(r"[\n,]+", raw_paths) if p.strip()]
    if not isinstance(raw_paths, list) or len(raw_paths) > 20:
        raise ValueError("code_scope.paths can have at most 20 paths.")
    paths = []
    seen = set()
    for p in raw_paths:
        s = clean_path(p)
        if not s or len(s) > 240 or ".." in s.split("/"):
            continue
        k = s.lower()
        if k not in seen:
            seen.add(k)
            paths.append(s)
    if not graph and not paths:
        return None
    out = {"paths": paths}
    if graph:
        out["graph"] = graph
    return out


def depends_on_ids(goals, goal_id, raw):
    if not isinstance(raw, list) or not all(isinstance(x, str) for x in raw):
        raise ValueError("bad request")
    valid = {g["id"] for g in goals}
    out = []
    for x in raw:
        gid = x.strip()
        if not gid:
            continue
        if gid == goal_id:
            raise ValueError("A goal cannot depend on itself.")
        if gid not in valid:
            raise PR.Missing(GONE)
        if gid not in out:
            out.append(gid)
    if len(out) > 20:
        raise ValueError("A goal can depend on at most 20 other goals.")
    # Cycle detection: verify `goal_id` is not reachable from any of its prerequisites
    dep_map = {g["id"]: list(g.get("depends_on") or []) for g in goals}
    if goal_id is not None:
        dep_map[goal_id] = out
        seen = set()
        stack = list(out)
        while stack:
            cur = stack.pop()
            if cur == goal_id:
                raise ValueError("That link would create a circular goal chain.")
            if cur in seen:
                continue
            seen.add(cur)
            stack.extend(dep_map.get(cur, ()))
    return out


def change(goals, body):
    """Applies one add, rename, delete or check to goals. The ids in body name the target; add puts a child under it."""
    ids = [body.get(key) for key in KEYS]
    depth = next((i for i, wanted in enumerate(ids) if wanted is None), len(ids))
    if any(wanted is not None for wanted in ids[depth:]):
        raise ValueError("bad request")
    now = int(time.time())
    top_goal = None
    siblings, node = goals, None
    for level, wanted in enumerate(ids[:depth]):
        if level:
            siblings = node[CHILDREN[level - 1]]
        node = next((item for item in siblings if item["id"] == wanted), None)
        if node is None:
            raise PR.Missing(GONE)
        if level == 0:
            top_goal = node
    action = body.get("action")
    if action == "add" and depth < len(KEYS):
        target = node[CHILDREN[depth - 1]] if depth else goals
        active_count = sum(1 for item in goals if not item.get("archived")) if depth == 0 else len(target)
        if active_count >= LIMITS[depth] or (depth == 0 and len(goals) >= LIMITS[0] * 10):
            raise ValueError(f"At most {LIMITS[depth]} {KEYS[depth]}s fit here.")
        child = {"id": uuid.uuid4().hex[:12], "title": title(body)}
        if depth == 0:
            child["updated_at"] = now
            if body.get("owner") is not None:
                who = owner_name(body)
                if who:
                    child["owner"] = who
            if body.get("priority") is not None:
                prio = priority_val(body)
                if prio:
                    child["priority"] = prio
            if body.get("depends_on") is not None:
                deps = depends_on_ids(goals, child["id"], body.get("depends_on"))
                if deps:
                    child["depends_on"] = deps
            if body.get("links") is not None:
                links = clean_links(body.get("links"))
                if links:
                    child["links"] = links
            if body.get("code_scope") is not None:
                cs = clean_code_scope(body.get("code_scope"))
                if cs:
                    child["code_scope"] = cs
            if body.get("blueprint") is not None:
                import goal_projection
                bp = goal_projection.clean_blueprint(body.get("blueprint"))
                if bp:
                    child["blueprint"] = bp
        child.update({CHILDREN[depth]: []} if depth < len(CHILDREN) else {"done": False})
        target.append(child)
        if top_goal is not None:
            top_goal["updated_at"] = now
    elif action == "rename" and depth:
        node["title"] = title(body)
        if top_goal is not None:
            top_goal["updated_at"] = now
    elif action == "delete" and depth:
        siblings.remove(node)
        if depth == 1:
            removed_id = node["id"]
            try:
                import mission_control
                mission_control.trash_item("goal", removed_id, node.get("title", removed_id), dict(node), deleted_by=str(body.get("_user") or ""))
            except Exception:
                pass
            for g in goals:
                if "depends_on" in g and removed_id in g["depends_on"]:
                    g["depends_on"] = [x for x in g["depends_on"] if x != removed_id]
                    if not g["depends_on"]:
                        g.pop("depends_on", None)
        elif top_goal is not None:
            top_goal["updated_at"] = now
    elif action == "archive" and depth == 1:
        node["archived"] = True
        node["archived_at"] = now
        node["updated_at"] = now
    elif action == "unarchive" and depth == 1:
        if node.get("archived") and sum(1 for item in goals if not item.get("archived")) >= LIMITS[0]:
            raise ValueError(f"At most {LIMITS[0]} active goals fit here.")
        node["archived"] = False
        node.pop("archived_at", None)
        node["updated_at"] = now
    elif action == "describe" and depth == 1:
        text = description(body)
        if text:
            node["description"] = text
        else:
            node.pop("description", None)
        node["updated_at"] = now
    elif action == "assign" and depth == 1:
        who = owner_name(body)
        if who:
            node["owner"] = who
        else:
            node.pop("owner", None)
        node["updated_at"] = now
    elif action == "priority" and depth == 1:
        prio = priority_val(body)
        if prio:
            node["priority"] = prio
        else:
            node.pop("priority", None)
        node["updated_at"] = now
    elif action == "link" and depth == 1:
        links = clean_links(body.get("links"))
        if links:
            node["links"] = links
        else:
            node.pop("links", None)
        node["updated_at"] = now
    elif action == "code_scope" and depth == 1:
        cs = clean_code_scope(body.get("code_scope"))
        if cs:
            node["code_scope"] = cs
        else:
            node.pop("code_scope", None)
        node["updated_at"] = now
    elif action == "blueprint" and depth == 1:
        import goal_projection
        bp = goal_projection.clean_blueprint(body.get("blueprint"))
        if bp:
            node["blueprint"] = bp
        else:
            node.pop("blueprint", None)
        node["updated_at"] = now
    elif action == "move" and depth == 1:
        direction = body.get("direction")
        if direction not in ("up", "down"):
            raise ValueError("direction must be up or down")
        is_arch = bool(node.get("archived"))
        same_group = [i for i, g in enumerate(goals) if bool(g.get("archived")) == is_arch]
        pos = same_group.index(goals.index(node))
        swap_pos = pos - 1 if direction == "up" else pos + 1
        if 0 <= swap_pos < len(same_group):
            i, j = same_group[pos], same_group[swap_pos]
            goals[i], goals[j] = goals[j], goals[i]
    elif action == "depend" and depth == 1:
        deps = depends_on_ids(goals, node["id"], body.get("depends_on"))
        if deps:
            node["depends_on"] = deps
        else:
            node.pop("depends_on", None)
        node["updated_at"] = now
    elif action == "check" and depth == len(KEYS) and isinstance(body.get("done"), bool):
        node["done"] = body["done"]
        if top_goal is not None:
            top_goal["updated_at"] = now
    else:
        raise ValueError("bad request")


def get_route(query):
    try:
        return 200, {"goals": load()}
    except PR.Missing as exc:
        return 409, {"error": str(exc)}


def post_route(body):
    with PR.FILE_LOCK:
        goals = load()
        change(goals, body)
        try:
            PR.write_json(path(), {"goals": goals})
        except OSError as exc:
            PR.errorlog.report("server", "Goals could not be saved", exc)
            raise PR.Missing(UNSAVED)
    return 200, {"goals": goals}


def restore_goal_from_trash(goal_dict):
    if not isinstance(goal_dict, dict) or not goal_dict.get("id"):
        raise ValueError("invalid goal trash payload")
    with PR.FILE_LOCK:
        goals = load()
        if any(g.get("id") == goal_dict["id"] for g in goals):
            raise ValueError("a goal with that id already exists")
        restored = dict(goal_dict)
        restored["archived"] = False
        restored.pop("archived_at", None)
        restored["updated_at"] = int(time.time())
        goals.append(restored)
        PR.write_json(path(), {"goals": goals})
    return restored


ROUTES = {"/review/api/goals": get_route}
POST_ROUTES = {"/review/api/goals": post_route}
