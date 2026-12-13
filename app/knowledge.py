"""The map on the Learning page: everything the reviewer knows, across every repository it reviews, as one picture.

One dot in the middle stands for everything reviewed. Around it sit coloured hubs, one per group, each ringed by its own dots:
- one hub per organisation, ringed by its repositories,
- what it looks for: the nine finding kinds, with how often each was raised and fixed,
- lessons: in use, still gathering evidence ("1 of 3 pull requests") or turned off. Lessons are one set shared by every repository; a scope
  keeps those learned in its repositories and those written for every repository,
- what the team did with the findings: fixed, left unfixed at merge, dismissed, explained, still open,
- the reviewers: each model that reviewed, and the second check,
- the rules files the teams wrote by hand, one dot per section,
- the most recently reviewed pull requests, and the files with the most findings.

Thin lines join a lesson to its kind of finding and to the pull requests it was learned from, and a pull request, file or rules section to its
repository. Every hub is drawn even before anything has been reviewed, so the page is never blank: a group with nothing in it yet shows one dim
dot that says so.

Built only from what the server already keeps (lessons, finding stores, stored reviews, settings and the rules files); nothing new is stored.
GET /review/api/learning/graph?scope= returns {scope, scopes, nodes, edges, summary, counts}. scope is "" for everything, "org:NAME" or
"repo:owner/name". Lesson, finding and pull request text came from models reading untrusted pull request text, so the page shows it as text only.

pr_review sets PR to itself when it is loaded (learning.PR is the same module).
"""
import re
import urllib.parse

import findings
import grading
import history
import learning

PR = None
LABEL_MAX = 60
MAX_LESSONS = 14
MAX_PRS = 10
MAX_FILES = 8
MAX_RULES = 10
MAX_REPOS = 14
QUOTED = re.compile(r'^(?:Do not report findings like|Findings like) "(.+?)"')
HEADING = re.compile(r"^#{1,3}\s+(.+?)\s*#*$")
KIND_NAMES = {"security": "Security", "correctness": "Correctness", "performance": "Performance", "reliability": "Reliability", "tests": "Tests",
              "maintainability": "Maintainability", "style": "Style", "docs": "Docs", "other": "Other"}
OUTCOMES = (("fixed", "Fixed"), ("ignored", "Left unfixed at merge"), ("dismissed", "Dismissed"), ("explained", "Merged with a reason"),
            ("open", "Still open"))
HUBS = {"kinds": ("What it looks for", "search"), "lessons": ("Lessons", "bulb"), "outcomes": ("What the team did", "check"),
        "reviewers": ("Reviewers", "bot"), "rules": ("Rules files", "book"), "prs": ("Pull requests", "pr"), "files": ("Files", "file")}


def short(text, limit=LABEL_MAX):
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def lesson_label(item):
    """A short name for a lesson's dot: the finding title it is about, or the start of what a person wrote."""
    m = QUOTED.match(item.get("text") or "")
    return short(m.group(1) if m else item.get("text"))


def effect(view):
    """What a lesson tells the reviewer now: hidden (a learned lesson asks it to skip its kind of finding), lowered (a protected one asks it to
    list it after the others, at its own severity), guides (a person wrote it), or None when it is not in use. These are instructions in the review prompt, not
    measured results."""
    if view["status"] != "active":
        return None
    if view["source"] != "learned":
        return "guides"
    return "lowered" if view.get("protected") else "hidden"


def lesson_sub(view, cfg):
    """The line under a lesson's dot."""
    if view["status"] == "candidate":
        return f"{min(view['votes'], cfg['votes'])} of {cfg['votes']} PRs" if view["source"] == "learned" else "waiting for a person"
    return {"hidden": "in use · asks to skip", "lowered": "in use · asks to list last", "guides": "in use · taught", None: "turned off"}[effect(view)]


def plural(n, word, many=None):
    return f"{n} {word if n == 1 else many or word + 's'}"


def pct(rate):
    return f"{round(rate * 100)}%"


def quote(label):
    """A lesson's name inside a sentence, without a full stop of its own."""
    return '"' + label.rstrip(".") + '"'


def scopes():
    """The choices for the page's scope picker: everything, each organisation that has more than one repository, and each repository."""
    orgs, known = {}, learning.known_repos()
    for repo in known:
        orgs.setdefault(repo.split("/", 1)[0], []).append(repo)
    out = [{"id": "", "label": "All repositories"}]
    out += [{"id": f"org:{o}", "label": f"{o} (all {len(r)})"} for o, r in sorted(orgs.items()) if len(r) > 1]
    return out + [{"id": f"repo:{r}", "label": r} for r in known]


def repos_in(scope):
    """The repositories a scope covers: every repository this server reviews or has reviewed, configured now or before."""
    known = learning.known_repos()
    if scope.startswith("org:"):
        return [r for r in known if r.split("/", 1)[0] == scope[4:]]
    if scope.startswith("repo:"):
        return [r for r in known if r == scope[5:]]
    return known if not scope else []


def rule_sections(text):
    """The headings of a rules file, as (title, paths) pairs. A "## paths: src/**" heading becomes ("Only src/**", "src/**")."""
    out = []
    lines = (text or "").splitlines()
    for line, code in zip(lines, learning.fenced(lines)):
        m = None if code else HEADING.match(line.strip())
        if not m:
            continue
        paths = learning.PATHS_RE.match(line.strip())
        out.append(("Only " + paths.group(1).strip(), paths.group(1).strip()) if paths else (m.group(1).strip(), ""))
    if text and text.strip() and not out:
        out.append(("Rules", ""))
    return out


def gather(repos, rules=True, everything=True):
    """What the server keeps about these repositories, read once. Lessons are one set shared by every repository: everything keeps them all, a
    narrower scope keeps those learned in its repositories and those written for every repository. Each comes with the first of its repositories
    in scope ("" when it names none)."""
    data = {"lessons": [], "findings": [], "reviews": [], "rules": {}, "totals": learning.empty_counts(), "kinds": {k: learning.empty_counts() for k in findings.KINDS}}
    for item in learning.load()["items"]:
        where = [r for r in learning.lesson_repos(item) if r in repos]
        if everything or where or not learning.lesson_repos(item):
            data["lessons"].append((where[0] if where else "", item))
    for repo in repos:
        for number, model, store in learning.stores(repo):
            closed = bool(store.get("closed"))
            for f in store["findings"]:
                if findings.is_held(f):
                    continue
                kind = f.get("kind") if f.get("kind") in findings.KINDS else "other"
                learning.count(data["totals"], f, closed)
                learning.count(data["kinds"][kind], f, closed)
                data["findings"].append((repo, number, model, f))
        if rules:
            try:
                text = learning.fetch_rules(repo)
            except Exception:
                text = None
            # fetch_rules answers '' after a GitHub error without caching it, so an uncached '' means the file was not read.
            data["rules"][repo] = text if text or repo in learning.RULES else None
    data["reviews"] = [i for i in history.listing(repos, unlimited=True)[0] if i["type"] == "review" and i["state"] == "done"]
    learning.rate(data["totals"])
    for bucket in data["kinds"].values():
        learning.rate(bucket)
    return data


def build(scope="", rules=True):
    """The map for a scope ("" for everything, "org:NAME" or "repo:owner/name")."""
    repos = repos_in(scope)
    data = gather(repos, rules, everything=not scope)
    cfg = learning.settings()
    nodes, edges = {}, {}

    def node(node_id, **fields):
        if node_id not in nodes:
            nodes[node_id] = dict({"id": node_id, "label": "", "sub": "", "dim": False, "weight": 0}, **fields)
        return nodes[node_id]

    def link(a, b, kind):
        key = (a, b) if a < b else (b, a)
        if a in nodes and b in nodes and key not in edges:
            edges[key] = {"source": a, "target": b, "kind": kind}

    def hub(key, label=None, icon=None, **fields):
        name, sym = HUBS.get(key, (key, "folder"))
        h = node(f"hub:{key}", type="hub", key=key, label=label or name, icon=icon or sym, **fields)
        link("center", h["id"], "spoke")
        return h

    def leaf(hub_key, node_id, **fields):
        n = node(node_id, hub=f"hub:{hub_key}", **fields)
        link(f"hub:{hub_key}", node_id, "leaf")
        return n

    def placeholder(hub_key, label, sub):
        leaf(hub_key, f"none:{hub_key}", type="none", label=label, sub=sub, dim=True)

    def more(hub_key, left, noun):
        if left > 0:
            leaf(hub_key, f"more:{hub_key}", type="more", label=f"+{left} more", sub=noun, dim=True, count=left)

    pr_ids = {(i["repo"], i["number"]) for i in data["reviews"]} | {(r, n) for r, n, _, _ in data["findings"]}
    totals = data["totals"]
    center_label = "Everything reviewed" if not scope else scope.split(":", 1)[1]
    node("center", type="center", label=center_label, sub=f"{plural(len(pr_ids), 'pull request')} · {plural(totals['raised'], 'finding')}",
         repos=len(repos), prs=len(pr_ids), findings=totals["raised"], scope=scope)

    # Organisations and their repositories.
    orgs = {}
    for repo in repos:
        orgs.setdefault(repo.split("/", 1)[0], []).append(repo)
    per_repo = {r: {"prs": set(), "findings": 0, "lessons": 0} for r in repos}
    for repo, number in pr_ids:
        per_repo[repo]["prs"].add(number)
    for repo, _, _, _ in data["findings"]:
        per_repo[repo]["findings"] += 1
    for _, item in data["lessons"]:
        for repo in learning.lesson_repos(item):
            if repo in per_repo:
                per_repo[repo]["lessons"] += 1
    if not orgs:
        hub("repos", "Repositories", "folder")
        placeholder("repos", "None set up", "add one in Settings")
    for org, members in sorted(orgs.items()):
        key = f"org:{org}"
        hub(key, short(org, 24), "org", org=org)
        for repo in members[:MAX_REPOS]:
            r = per_repo[repo]
            leaf(key, f"repo:{repo}", type="repo", label=repo.split("/", 1)[1], repo=repo, weight=len(r["prs"]), dim=not r["prs"],
                 sub=f"{plural(len(r['prs']), 'PR')} · {plural(r['lessons'], 'lesson')}" if r["prs"] or r["lessons"] else "not reviewed yet",
                 prs=len(r["prs"]), findings=r["findings"], lessons=r["lessons"])
        more(key, len(members) - MAX_REPOS, "repositories")

    # What it looks for.
    hub("kinds")
    for kind in findings.KINDS:
        b = data["kinds"][kind]
        sub = f"{b['raised']} raised" + (f" · {pct(b['fix_rate'])} fixed" if b["fix_rate"] is not None else "") if b["raised"] else "none yet"
        leaf("kinds", f"kind:{kind}", type="kind", label=KIND_NAMES[kind], kind=kind, sub=sub, dim=not b["raised"], weight=b["raised"],
             **{k: b[k] for k in ("raised", "fixed", "ignored", "dismissed", "explained", "fix_rate")})

    # Lessons: in use first, then the ones closest to switching on, then the ones turned off.
    hub("lessons")
    order = {"active": 0, "candidate": 1, "disabled": 2}
    lessons = []
    for repo, item in data["lessons"]:
        view = learning.lesson_view(item)
        view["evidence"] = [{k: e.get(k) for k in ("signal", "repo", "pr", "path", "reason", "title", "at")} for e in item.get("evidence", [])][-8:]
        view["repo"] = repo
        lessons.append((order.get(view["status"], 3), -view["votes"], repo, item["id"], view, item))
    lessons.sort(key=lambda x: x[:4])
    for _, _, repo, lid, view, item in lessons[:MAX_LESSONS]:
        eff = effect(view)
        n = leaf("lessons", f"lesson:{lid}", type="lesson", label=lesson_label(item), sub=lesson_sub(view, cfg), dim=view["status"] != "active", effect=eff,
                 weight=max(1, view["votes"]), repo=repo or None, lesson=view)
        if item.get("finding_kind") in findings.KINDS:
            link(n["id"], f"kind:{item['finding_kind']}", "link")
    more("lessons", len(lessons) - MAX_LESSONS, "lessons")
    if not lessons:
        placeholder("lessons", "None yet", f"forms after {cfg['votes']} PRs")

    # What the team did with the findings.
    hub("outcomes")
    counts_ = {"fixed": totals["fixed"], "ignored": totals["ignored"], "dismissed": totals["dismissed"], "explained": totals["explained"],
               "open": totals["open"] + totals["partial"]}
    for key, label in OUTCOMES:
        leaf("outcomes", f"outcome:{key}", type="outcome", label=label, outcome=key, count=counts_[key], weight=counts_[key], dim=not counts_[key],
             sub=plural(counts_[key], "finding") if counts_[key] else "none yet")

    # Reviewers: every model that reviewed, the default ones even before they have, and the second check.
    hub("reviewers")
    picks = PR.load_settings()
    names = PR.model_names()
    runs = {}
    for i in data["reviews"]:
        runs[i["model"]] = runs.get(i["model"], 0) + 1
    shown = list(runs)
    for model in (picks.get("opencode_model"), picks.get("claude_model")):
        if model and model not in shown:
            shown.append(model)
    default = picks.get("default_model")
    for model in sorted(shown, key=lambda m: (m != default, -runs.get(m, 0), m)):
        label = names.get(model) or f"{str(model).title()} (Claude)"
        role = "first pass" if model == default else "reviewer"
        leaf("reviewers", f"reviewer:{model}", type="reviewer", label=label, model=model, runs=runs.get(model, 0), default=model == default,
             sub=f"{role} · {plural(runs.get(model, 0), 'review')}", dim=not runs.get(model), weight=runs.get(model, 0))
    checks = sum(m["count"] for m in grading.summary(set(repos) if scope else None).values())
    checker = picks.get("opencode_checker") or "sonnet"
    leaf("reviewers", "reviewer:check", type="reviewer", label="Second check", model=checker, check=True, on=bool(picks.get("verify")), runs=checks,
         sub=(f"{str(checker).title()} · {plural(checks, 'check')}" if picks.get("verify") else "off"), dim=not picks.get("verify"))

    # Rules files.
    hub("rules")
    sections = [(repo, title, paths) for repo in repos for title, paths in rule_sections(data["rules"].get(repo))]
    for repo, title, paths in sections[:MAX_RULES]:
        n = leaf("rules", f"rule:{repo}:{title}", type="rule", label=short(title, 40), repo=repo, paths=paths, sub=repo.split("/", 1)[1])
        link(n["id"], f"repo:{repo}", "link")
    more("rules", len(sections) - MAX_RULES, "sections")
    if not sections:
        unread = [r for r in repos if data["rules"].get(r) is None] if rules else []
        placeholder("rules", "None yet" if not unread else "Not read", learning.RULES_PATH if not unread else "GitHub did not answer")

    # Pull requests, most recently reviewed first.
    hub("prs")
    latest, titles, found = {}, {}, {}
    for i in data["reviews"]:
        key = (i["repo"], i["number"])
        latest[key] = max(latest.get(key, 0), i["finished"] or 0)
        titles[key] = titles.get(key) or i["title"]
    for repo, number, _, _ in data["findings"]:
        found[(repo, number)] = found.get((repo, number), 0) + 1
        latest.setdefault((repo, number), 0)
    recent = sorted(latest, key=lambda k: (-latest[k], k[0], -k[1]))
    for repo, number in recent[:MAX_PRS]:
        title = titles.get((repo, number)) or ""
        n = leaf("prs", f"pr:{repo}#{number}", type="pr", label=f"#{number} " + short(title, 56) if title else f"#{number}", repo=repo, number=number,
                 title=short(title, 200), findings=found.get((repo, number), 0), sub=f"{repo.split('/', 1)[1]} · {plural(found.get((repo, number), 0), 'finding')}",
                 weight=found.get((repo, number), 0))
        link(n["id"], f"repo:{repo}", "link")
    more("prs", len(recent) - MAX_PRS, "pull requests")
    if not recent:
        placeholder("prs", "None yet", "reviews show up here")

    # Files with the most findings.
    hub("files")
    per_file = {}
    for repo, _, _, f in data["findings"]:
        path = f.get("path")
        if isinstance(path, str) and path.strip() and len(path) <= 300:
            per_file[(repo, path)] = per_file.get((repo, path), 0) + 1
    ranked = sorted(per_file, key=lambda k: (-per_file[k], k))
    for repo, path in ranked[:MAX_FILES]:
        n = leaf("files", f"file:{repo}:{path}", type="file", label=short(path.rsplit("/", 1)[-1], 44), repo=repo, path=path, count=per_file[(repo, path)],
                 sub=plural(per_file[(repo, path)], "finding"), weight=per_file[(repo, path)])
        link(n["id"], f"repo:{repo}", "link")
    more("files", len(ranked) - MAX_FILES, "files")
    if not ranked:
        placeholder("files", "None yet", "files with findings")

    # A lesson joins the pull requests it was learned from, where those are on the map.
    for _, _, _, lid, view, _ in lessons[:MAX_LESSONS]:
        for e in view["evidence"]:
            link(f"lesson:{lid}", f"pr:{e.get('repo')}#{e.get('pr')}", "link")

    node_list = list(nodes.values())
    return {"scope": scope, "scopes": scopes(), "nodes": node_list, "edges": list(edges.values()), "votes": cfg["votes"],
            "summary": summary(node_list, data, repos, cfg, pr_ids), "counts": counts(node_list, data, pr_ids, repos)}


def counts(nodes, data, pr_ids, repos):
    lessons = [n["lesson"] for n in nodes if n.get("type") == "lesson"]
    all_lessons = [learning.lesson_view(i)["status"] for _, i in data["lessons"]]
    return {"repos": len(repos), "prs": len(pr_ids), "findings": data["totals"]["raised"], "lessons": len(all_lessons),
            "active": all_lessons.count("active"), "waiting": all_lessons.count("candidate"), "off": all_lessons.count("disabled"),
            "shown_lessons": len(lessons), "dots": len(nodes)}


def summary(nodes, data, repos, cfg, pr_ids):
    """What it has learned so far, in a few plain sentences. Each points at the dot it is about, so the page can show that dot when clicked."""
    by_id = {n["id"]: n for n in nodes}
    out = []
    t, c = data["totals"], counts(nodes, data, pr_ids, repos)
    where = "the repository" if len(repos) == 1 else plural(len(repos), "repository", "repositories")
    if c["prs"]:
        out.append({"text": f"It has reviewed {plural(c['prs'], 'pull request')} across {where} and raised {plural(t['raised'], 'finding')}.", "node": "center"})
    else:
        out.append({"text": f"Nothing reviewed yet across {where}. Each review adds its pull request, findings and files to this map.", "node": "center"})
    decided = t["fixed"] + t["ignored"] + t["dismissed"]
    if decided:
        out.append({"text": f"The team fixed {pct(t['fixed'] / decided)} of the findings it acted on: {t['fixed']} fixed, {t['ignored']} left unfixed at merge "
                            f"and {t['dismissed']} dismissed.", "node": "outcome:fixed"})
    lessons = []
    for repo, item in data["lessons"]:
        view = learning.lesson_view(item)
        lessons.append({"id": f"lesson:{item['id']}", "label": lesson_label(item), "lesson": view, "effect": effect(view), "repo": repo or None,
                        "sub": lesson_sub(view, cfg)})

    def at(n):
        return n["id"] if n["id"] in by_id else "hub:lessons"
    if c["lessons"]:
        parts = [f"{c['active']} in use"] + ([f"{c['waiting']} still gathering evidence or waiting for a person"] if c["waiting"] else []) + \
                ([f"{c['off']} turned off"] if c["off"] else [])
        out.append({"text": f"It has {plural(c['lessons'], 'lesson')}: " + ", ".join(parts) + ".", "node": "hub:lessons"})
    else:
        out.append({"text": f"No lessons yet. One forms when the team leaves the same kind of finding unfixed on {cfg['votes']} pull requests, "
                            "or when someone teaches it.", "node": "hub:lessons"})
    by_votes = lambda group: sorted(group, key=lambda n: (-n["lesson"]["votes"], n["id"]))
    gone = by_votes([n for n in lessons if n["effect"] == "hidden"])
    if gone:
        top = gone[0]
        out.append({"text": f"{plural(len(gone), 'learned lesson')} {'asks' if len(gone) == 1 else 'ask'} the reviewer to skip a kind of finding the team keeps leaving "
                            f"unfixed, most often {quote(top['label'])} ({plural(top['lesson']['votes'], 'pull request')}). This is guidance given to the "
                            "reviewer, not a measured drop in findings.", "node": at(top)})
    low = by_votes([n for n in lessons if n["effect"] == "lowered"])
    if low:
        out.append({"text": f"{plural(len(low), 'learned lesson')} {'asks' if len(low) == 1 else 'ask'} the reviewer to list security, correctness, "
                            f"high-severity or one-off fix findings like {quote(low[0]['label'])} after the others, keeping their severity and never leaving them out. This is guidance, not a measured effect.",
                    "node": at(low[0])})
    taught = [n for n in lessons if n["effect"] == "guides"]
    if taught:
        out.append({"text": f"People taught it {plural(len(taught), 'thing')} by hand, such as {quote(taught[0]['label'])}.", "node": at(taught[0])})
    waiting = by_votes([n for n in lessons if n["lesson"]["status"] == "candidate" and n["lesson"]["source"] == "learned"])
    if waiting:
        w = waiting[0]
        out.append({"text": f"Closest to becoming a lesson: {quote(w['label'])}{' in ' + w['repo'] if w.get('repo') else ''}, {w['sub'].replace('PRs', 'pull requests')} so far.",
                    "node": at(w)})
    rated = [n for n in nodes if n.get("type") == "kind" and n.get("fix_rate") is not None and n["raised"] >= 3]
    if len(rated) >= 2:
        best, worst = max(rated, key=lambda n: (n["fix_rate"], n["raised"])), min(rated, key=lambda n: (n["fix_rate"], -n["raised"]))
        if best["fix_rate"] > worst["fix_rate"]:
            out.append({"text": f"The team fixes {pct(best['fix_rate'])} of {best['label'].lower()} findings and {pct(worst['fix_rate'])} of "
                                f"{worst['label'].lower()} findings.", "node": worst["id"]})
    rules = [n for n in nodes if n.get("type") == "rule"]
    with_rules = len({n["repo"] for n in rules})
    if with_rules:
        out.append({"text": f"{plural(with_rules, 'repository', 'repositories')} {'has' if with_rules == 1 else 'have'} a rules file the team wrote by hand.",
                    "node": rules[0]["id"]})
    elif "none:rules" in by_id and by_id["none:rules"]["label"] == "None yet":
        out.append({"text": f"No repository has a rules file yet. Add {learning.RULES_PATH} to give the reviewer standing rules.", "node": "hub:rules"})
    return out


def get_route(query):
    scope = urllib.parse.parse_qs(query).get("scope", [""])[0]
    if scope and not repos_in(scope):
        return 400, {"error": "unknown repository or organisation"}
    return 200, build(scope)


ROUTES = {"/review/api/learning/graph": get_route}
