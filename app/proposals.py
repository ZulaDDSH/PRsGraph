"""Lessons proposed from stored outcomes: negative (a kind of finding the team keeps passing over) and positive (one it keeps fixing). Proposals are stored as
candidate lessons of source "proposed", so approve, edit, turn off and delete are the existing lesson actions; nothing here switches a lesson on."""
import hashlib
import time

import findings
import learning as lr

NEG_MIN_PRS = 2
POS_MIN_PRS = 3
POS_MIN_RATE = 0.8
AREA_POS_MIN_PRS = 4
AREA_NEG_MIN_PRS = 3
AREA_DEPTH = 2
MAX_PER_RUN = 20
POLARITIES = ("negative", "positive")


def signal_of(f):
    """"fixed", "passed" (dismissed, left unfixed at merge, or left unfixed with a reason) or None."""
    if findings.is_held(f):
        return None
    if f.get("status") == "resolved":
        return "fixed"
    if f.get("status") == "dismissed" or f.get("outcome") == "ignored" or (f.get("explained") or {}).get("reason") and f.get("outcome") == "changed":
        return "passed"
    return None


def clusters():
    """Findings of one kind with similar titles, across every repository: {kind, title, fixed, passed, repos, protected, evidence}."""
    found = []
    for repo, number, _, store in lr.all_stores():
        for f in store["findings"]:
            signal, title = signal_of(f), lr.clean_text(f.get("title"))
            if not signal or not title:
                continue
            kind = f.get("kind") or "other"
            c = next((c for c in found if c["kind"] == kind and lr.similar(c["title"], title)), None)
            if c is None:
                c = {"kind": kind, "title": title, "fixed": set(), "passed": set(), "protected": False, "evidence": []}
                found.append(c)
            key = lr.pr_key({"repo": repo, "pr": number})
            c[signal].add(key)
            c["protected"] = c["protected"] or lr.protected(f)
            c["evidence"].append({"signal": "fixed" if signal == "fixed" else "ignored" if f.get("status") != "dismissed" else "dismissal", "repo": repo, "pr": number,
                                  "title": title, "path": f.get("path"), "at": lr.now()})
    return found


def area_of(path):
    """The first AREA_DEPTH folders of a path ("" for a file at the top)."""
    return "/".join(str(path or "").split("/")[:-1][:AREA_DEPTH])


def area_clusters():
    """Findings of one kind in one folder of one repository: the same shape as clusters, with title "<kind> in <folder>" and the folder glob in paths.
    Titles of fixed findings are almost never alike, so this is where a team's habits show."""
    found = {}
    for repo, number, _, store in lr.all_stores():
        for f in store["findings"]:
            signal, area = signal_of(f), area_of(f.get("path"))
            if not signal or not area:
                continue
            kind = f.get("kind") or "other"
            c = found.setdefault((repo.lower(), kind, area), {"kind": kind, "title": f"{kind} in {area}", "paths": [area + "/**"], "fixed": set(), "passed": set(),
                                                             "protected": False, "evidence": [], "area": True})
            c[signal].add(lr.pr_key({"repo": repo, "pr": number}))
            c["protected"] = c["protected"] or lr.protected(f)
            c["evidence"].append({"signal": "fixed" if signal == "fixed" else "ignored" if f.get("status") != "dismissed" else "dismissal", "repo": repo, "pr": number,
                                  "title": lr.clean_text(f.get("title")), "path": f.get("path"), "at": lr.now()})
    return list(found.values())


def key_of(polarity, kind, title):
    return hashlib.sha1(f"{polarity}|{kind}|{' '.join(sorted(findings.words(title)))}".encode()).hexdigest()[:12]


def text_for(polarity, c):
    if c.get("area"):
        where = c["title"].split(" in ", 1)[1]
        if polarity == "negative":
            return f"{c['kind'].capitalize()} findings in {where}/ were often left unfixed: {lr.GUARDED_TAIL}"
        return f"The team consistently fixes {c['kind']} findings in {where}/ (fixed on {len(c['fixed'])} pull requests): keep checking for them there and report them when the code shows them."
    if polarity == "negative":
        return lr.auto_text(c["title"], c["protected"])
    title = c["title"][:120].replace('"', "'")
    return f'The team consistently fixes findings like "{title}" (fixed on {len(c["fixed"])} pull requests): keep checking for this kind of problem and report it when the code shows it.'


def propose():
    """Candidates the data supports and the store does not hold yet, strongest evidence first: a list of (polarity, cluster)."""
    store = lr.load()
    known = {i.get("proposal_key") for i in store["items"]}
    out, seen = [], set()
    for c in clusters() + area_clusters():
        fixed, passed = len(c["fixed"]), len(c["passed"])
        rate = fixed / (fixed + passed)
        neg, pos = (AREA_NEG_MIN_PRS, AREA_POS_MIN_PRS) if c.get("area") else (NEG_MIN_PRS, POS_MIN_PRS)
        polarity = "negative" if passed >= neg and rate <= lr.MAX_FIX_RATE else "positive" if fixed >= pos and rate >= POS_MIN_RATE else None
        key = key_of(polarity, c["kind"], c["title"]) if polarity else None
        if not polarity or key in known or key in seen:
            continue
        seen.add(key)
        text = text_for(polarity, c)
        if any(i["status"] != "disabled" and (lr.similar(i["text"], text) or (polarity == "negative" and lr.matches(i, {"kind": c["kind"], "title": c["title"]})))
               for i in store["items"]):
            continue
        out.append((polarity, c))
    out.sort(key=lambda p: -(len(p[1]["passed"]) if p[0] == "negative" else len(p[1]["fixed"])))
    return out


def run(user=""):
    """Store the new proposals as candidate lessons (at most MAX_PER_RUN, and only while the store has room). Returns the new items."""
    with lr.PR.FILE_LOCK:
        store = lr.load()
        room = max(0, min(MAX_PER_RUN, lr.MAX_LESSONS - len(store["items"])))
        added = []
        for polarity, c in propose()[:room]:
            item = lr.new_item(store, text_for(polarity, c), "proposed", "candidate", user or "auto", c.get("paths", []), repo=None)
            item.update(finding_kind=c["kind"], protected=c["protected"], polarity=polarity, proposal_key=key_of(polarity, c["kind"], c["title"]),
                        origins=sorted({e["repo"] for e in c["evidence"]}), provenance_complete=True, proposed_at=int(time.time()))
            item["evidence"] = lr.trim_evidence(c["evidence"])
            added.append(item)
        if added:
            lr.save(store)
        return added
