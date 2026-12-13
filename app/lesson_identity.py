import hashlib
import json
import re
import uuid


UID = re.compile(r"^[0-9a-f]{32}$")
CONTENT = ("text", "paths", "source", "status", "finding_kind", "protected", "approved_by", "disabled_reason", "polarity", "proposal_key",
           "origins", "provenance_complete")


def content(item):
    return {name: item.get(name) for name in CONTENT}


def evidence_key(entry):
    return json.dumps([entry.get(name) for name in ("repo", "pr", "model", "finding", "signal")]
                      + [entry.get("at") if entry.get("signal") in ("teach", "manual") else None])


def metadata(item, other):
    import learning
    withdrawn = {}
    for entry in (item.get("withdrawn_evidence") or []) + (other.get("withdrawn_evidence") or []):
        withdrawn[entry["key"]] = max(withdrawn.get(entry["key"], 0), entry["at"])
    evidence = {}
    for entry in other.get("evidence", []) + item.get("evidence", []):
        key_, at = evidence_key(entry), entry.get("at") or 0
        if key_ not in withdrawn or at > withdrawn[key_]:
            if key_ not in evidence or at >= (evidence[key_].get("at") or 0):
                evidence[key_] = entry
    item["evidence"] = learning.trim_evidence(sorted(evidence.values(), key=lambda entry: entry.get("at") or 0))
    item["withdrawn_evidence"] = [{"key": key_, "at": at} for key_, at in sorted(withdrawn.items())]
    item["used"] = max(item.get("used") or 0, other.get("used") or 0)
    for name in ("last_used", "last_applicable"):
        item[name] = max(item.get(name) or 0, other.get(name) or 0) or None


def evidence_time(item, entry, now):
    withdrawn = [e["at"] for e in item.get("withdrawn_evidence") or [] if e["key"] == evidence_key(entry)]
    return max([now] + [at + 1 for at in withdrawn])


def key(item):
    if not isinstance(item, dict):
        return None
    uid, revision = item.get("uid"), item.get("revision")
    if not isinstance(uid, str) or not UID.fullmatch(uid) or type(revision) is not int or revision < 1:
        return None
    scope = item.get("identity_repo")
    return (scope.lower() if isinstance(scope, str) else None, uid)


def ensure(item):
    if key(item) is not None:
        return False
    origins = item.get("origins") or []
    scope = origins[0].lower() if item.get("provenance_complete") is True and len(origins) == 1 and isinstance(origins[0], str) else None
    item.update(uid=uuid.uuid4().hex, revision=1, identity_repo=scope)
    return True


def deleted(store, item):
    ensure(item)
    tombstone = {k: item.get(k) for k in ("uid", "identity_repo", "origins", "provenance_complete")}
    tombstone["evidence"] = []
    tombstone["revision"] = item["revision"] + 1
    store.setdefault("tombstones", []).append(tombstone)


def prepare(store, previous):
    import learning
    old = {key(item): item for item in previous.get("items", []) if key(item) is not None}
    for item in store["items"]:
        ensure(item)
        prior = old.get(key(item))
        if prior:
            current_keys = {evidence_key(entry) for entry in item.get("evidence", [])}
            removed = [{"key": evidence_key(entry), "at": max(learning.now(), entry.get("at") or 0)} for entry in prior.get("evidence", [])
                       if evidence_key(entry) not in current_keys]
            item["withdrawn_evidence"] = (item.get("withdrawn_evidence") or []) + removed
            metadata(item, prior)
        if prior and item["revision"] <= prior["revision"] and not item.get("identity_conflicts"):
            item["revision"] = prior["revision"] + (content(item) != content(prior))
    tombstones = {}
    for item in previous.get("tombstones", []) + store.get("tombstones", []):
        identity = key(item)
        if identity is not None and item["revision"] > tombstones.get(identity, {}).get("revision", 0):
            tombstones[identity] = item
    store["tombstones"] = list(tombstones.values())
    store["items"] = [item for item in store["items"] if key(item) not in tombstones or item["revision"] > tombstones[key(item)]["revision"]]


def incoming(item, repo, modern):
    item = dict(item)
    item.pop("legacy_fingerprint", None)
    if modern:
        if key(item) is None:
            raise ValueError("Modern lesson identity is malformed")
        item.update(identity_repo=repo.lower(), restored_from=repo.lower())
        if item.get("identity_conflicts"):
            item.update(status="disabled", disabled_reason="Conflicting lesson revisions require a decision")
        return item
    for name in ("uid", "revision", "identity_repo"):
        item.pop(name, None)
    item.pop("withdrawn_evidence", None)
    item["legacy_fingerprint"] = hashlib.sha256((repo.lower() + "\n" + json.dumps(item, sort_keys=True)).encode()).hexdigest()
    item["legacy_original"] = content(item)
    item.update(status="disabled", disabled_reason="Legacy lesson identity requires a decision", restored_from=repo.lower())
    return item


def merge(store, items, tombstones):
    imported = {}
    for item in tombstones + store.get("tombstones", []):
        identity = key(item)
        if identity is not None and item["revision"] > imported.get(identity, {}).get("revision", 0):
            imported[identity] = item
    store["tombstones"] = list(imported.values())
    store["items"] = [item for item in store["items"] if key(item) not in imported or item["revision"] > imported[key(item)]["revision"]]
    added = 0
    used = {item["id"] for item in store["items"]}
    for item in items:
        identity = key(item)
        if identity in imported and item["revision"] <= imported[identity]["revision"]:
            continue
        if identity is None:
            match = next((old for old in store["items"] if item.get("legacy_fingerprint") and old.get("legacy_fingerprint") == item["legacy_fingerprint"]), None)
        else:
            match = next((old for old in store["items"] if key(old) == identity), None)
        if match is not None:
            if identity is not None and item["revision"] > match["revision"]:
                local_id = match["id"]
                previous = dict(match)
                match.clear()
                match.update(item, id=local_id)
                metadata(match, previous)
            elif identity is not None and item["revision"] == match["revision"] and content(item) != content(match):
                choices = match.get("identity_conflicts") or [content(match)]
                choices += item.get("identity_conflicts") or [content(item)]
                match["identity_conflicts"] = list({json.dumps(choice, sort_keys=True): choice for choice in choices}.values())
                match.update(status="disabled", disabled_reason="Conflicting lesson revisions require a decision")
                metadata(match, item)
            elif identity is not None:
                metadata(match, item)
            continue
        item = dict(item)
        if item["id"] in used:
            item["id"] = f"L{store['next']}"
        store["next"] = max(store["next"], int(item["id"][1:]) + 1)
        used.add(item["id"])
        store["items"].append(item)
        added += 1
    return added
