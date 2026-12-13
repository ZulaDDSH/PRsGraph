"""One set of lessons for every repository: merging lessons that older servers kept per repository (`learnings/<owner>__<name>.json`), and
lessons read back from a repository's learning data folder, into the one store in `learnings/lessons.json`. Two lessons are the same when both were
learned from the same finding kind and share the text or a passed-over title, or both were taught or added with the same text and paths. Merging
keeps every piece of evidence (each with its repository), keeps what a person decided (turned on or off, the later decision winning), and adds use
counts only for lessons kept per repository: copies of one lesson in several exports hold the same count, so the larger one is kept.
"""
import json

import errorlog
import learning


def read_strict(path):
    """The JSON object in a file, None when the file is not there. Raises when it cannot be read or is not an object."""
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    data = json.loads(text)
    if not isinstance(data, dict):
        raise ValueError(f"{path.name} is not a JSON object")
    return data


def legacy_files():
    folder = learning.PR.DATA / "learnings"
    if not folder.is_dir():
        return []
    return [p for p in sorted(folder.glob("*.json")) if p.name not in (learning.STORE_NAME, learning.SETTINGS_NAME) and learning.repo_of(p.stem)]


def person_state(item):
    """2 when a person turned the lesson on, 1 when a person turned it off, else 0. What a person decided wins when two lessons merge."""
    if item["status"] == "active" and item.get("approved_by") not in (None, "auto"):
        return 2
    if item["status"] == "disabled" and (str(item.get("disabled_reason") or "").startswith("by ") or item.get("disabled_reason") == "disabled"):
        return 1
    return 0


def decided_at(item):
    """When a person last decided this lesson. A lesson turned off before turn-off times were kept has none: it counts as the latest, so it stays off."""
    stamp = lambda v: v if isinstance(v, (int, float)) and not isinstance(v, bool) else 0
    if item["status"] == "disabled":
        return stamp(item.get("disabled_at")) or float("inf")
    return stamp(item.get("approved_at")) or stamp(item.get("created"))


def decision_rank(item):
    state = person_state(item)
    return (state > 0, decided_at(item) if state else 0, state == 1, {"active": 2, "candidate": 1, "disabled": 0}[item["status"]])


def same_lesson(a, b):
    if a["source"] == "learned" and b["source"] == "learned":
        if a.get("finding_kind", "other") != b.get("finding_kind", "other"):
            return False
        titles = lambda i: [e.get("title") or "" for e in i["evidence"] if e.get("signal") in learning.PASS_SIGNALS]
        return a["text"].lower() == b["text"].lower() or any(learning.similar(x, y) for x in titles(a) for y in titles(b))
    return a["source"] == b["source"] and a["text"].lower() == b["text"].lower() and sorted(a["paths"]) == sorted(b["paths"])


def evidence_key(e):
    return (e.get("repo"), e.get("pr"), e.get("model"), e.get("finding"), e.get("signal"), e.get("at") if e.get("signal") in ("teach", "manual") else None)


def merge_into(keep, other, add_used=False):
    """Fold one lesson into an equal one: evidence from both (each with its repository), a person's latest decision kept, use counts added when
    add_used (lessons kept per repository) and otherwise the larger count (the same lesson in two exports). Wording follows the protected flag: a
    protected lesson never keeps the wording of an unprotected one."""
    seen, evidence = set(), []
    for e in sorted(keep["evidence"] + other["evidence"], key=lambda e: e.get("at") or 0):
        if evidence_key(e) not in seen:
            seen.add(evidence_key(e))
            evidence.append(e)
    if decision_rank(other) > decision_rank(keep):
        for k in ("status", "approved_by", "approved_at", "disabled_reason", "disabled_at"):
            keep[k] = other.get(k)
    keep["evidence"] = learning.trim_evidence(evidence)
    keep["used"] = (int(keep.get("used") or 0) + int(other.get("used") or 0)) if add_used else max(int(keep.get("used") or 0), int(other.get("used") or 0))
    keep["last_used"] = max([t for t in (keep.get("last_used"), other.get("last_used")) if t] or [None])
    keep["created"] = min([t for t in (keep.get("created"), other.get("created")) if t] or [None])
    keep["protected"] = bool(keep.get("protected") or other.get("protected"))
    keep["text"] = learning.guarded_text(keep["text"], keep["protected"])
    keep["origins"] = sorted(set(keep.get("origins", [])) | set(other.get("origins", [])))
    keep["provenance_complete"] = keep.get("provenance_complete") is True and other.get("provenance_complete") is True
    if person_state(keep) == 0:
        learning.refresh_status(keep)


def merge_items(store, items, add_used=False):
    """Add lessons to the store, folding each into an equal lesson already there. A lesson keeps its id unless the store already uses it.
    Returns how many were added as new lessons."""
    used = {i["id"] for i in store["items"]}
    added = 0
    for item in items:
        match = next((i for i in store["items"] if same_lesson(i, item)), None)
        if match:
            merge_into(match, item, add_used)
            continue
        item = dict(item)
        if item["id"] in used:
            item["id"] = f"L{store['next']}"
        used.add(item["id"])
        store["next"] = max(store["next"], int(item["id"][1:]) + 1)
        store["items"].append(item)
        added += 1
    return added


def migrate():
    """Merge lessons kept per repository into the one set. Runs once per old file: the file is renamed to .json.migrated afterwards and kept, so
    nothing is lost. A file that cannot be read stays where it is and is tried again, and nothing is merged when the one set cannot be read. The
    files merged are listed in the saved set until they are renamed, so a stop between the two never adds their use counts twice. Returns the
    repositories merged."""
    files = legacy_files()
    if not files:
        return []
    with learning.PR.FILE_LOCK:
        files = legacy_files()
        if not files:
            return []
        try:
            data = read_strict(learning.path_for()) or {}
            if "items" in data and (not isinstance(data["items"], list) or any(not learning.valid_item(item) for item in data["items"])):
                raise ValueError("Stored lessons contain malformed records")
        except (OSError, ValueError) as exc:
            errorlog.report("learning", "Merging per-repository lessons stopped: the lesson file cannot be read", exc)
            return []
        done = [n for n in data.get("migrated") or [] if isinstance(n, str)]
        store = {"items": learning.clean_items(data.get("items")), "next": int(data.get("next") or 1), "migrated": list(done),
                 "tombstones": data.get("tombstones") or []}
        merged, ready = [], []
        for path in files:
            if path.name in done:
                ready.append(path)
                continue
            try:
                raw = read_strict(path) or {}
                if "items" in raw and (not isinstance(raw["items"], list) or any(not learning.valid_item(item) for item in raw["items"])):
                    raise ValueError("Legacy lessons contain malformed records")
            except (OSError, ValueError) as exc:
                errorlog.report("learning", "Merging per-repository lessons skipped a file that cannot be read", exc, repo=learning.repo_of(path.stem))
                continue
            store["next"] = max(store["next"], int(raw.get("next") or 1))
            merge_items(store, learning.clean_items(raw.get("items"), learning.repo_of(path.stem)), add_used=True)
            store["migrated"].append(path.name)
            ready.append(path)
            merged.append(learning.repo_of(path.stem))
        if not ready:
            return []
        learning.save(store)
        for path in ready:
            path.replace(path.with_name(path.name + ".migrated"))
        store.pop("migrated")
        learning.save(store)
        return merged
