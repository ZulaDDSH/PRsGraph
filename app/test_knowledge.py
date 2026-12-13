from unittest import mock

from test_pr_review import Base  # sets REPOS before pr_review is imported
import pr_review as pr
import findings as fd
import history
import knowledge as kg
import learning as lr


def finding(fid, title, kind="style", severity="medium", path="src/a.py", **extra):
    return dict({"id": fid, "title": title, "kind": kind, "severity": severity, "path": path, "status": "open"}, **extra)


class Map(Base):
    def setUp(self):
        super().setUp()
        patches = [mock.patch.object(pr, "REPOS", ["o/a", "o/b", "x/c"]), mock.patch.object(lr, "fetch_rules", side_effect=self.fake_rules),
                   mock.patch.object(pr, "load_settings", return_value={"default_model": "glm", "opencode_model": "glm", "claude_model": "sonnet",
                                                                          "verify": True, "opencode_checker": "sonnet"}),
                   mock.patch.object(pr, "model_names", return_value={"glm": "glm-4.6 (OpenCode)"})]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.rules = {}
        lr.RULES.clear()
        lr.RULE_RETRY.clear()
        self.addCleanup(lr.RULES.clear)

    def fake_rules(self, repo):
        lr.RULES[repo] = (0, self.rules.get(repo, ""))
        return self.rules.get(repo, "")

    def review(self, repo, number, model="glm", title="Add uploader", finished=100):
        pr.write_json(pr.DATA / "reviews" / repo.replace("/", "__") / f"{number}-{'a' * 12}-{model}.json",
                      {"state": "done", "text": "review", "title": title, "finished": finished, "model": model})

    def findings(self, repo, number, items, model="glm", closed=False):
        fd.save(repo, number, model, {"findings": items, "rounds": [], "next": len(items) + 1, "closed": {"at": 1} if closed else None})

    def learn(self, title, prs, repo="o/a", kind="style", severity="medium", path="src/a.py"):
        for n in prs:
            lr.record_signal(repo, n, "glm", finding("F1", title, kind, severity, path), "ignored")

    def graph(self, scope=""):
        return kg.build(scope)

    def ids(self, g):
        return {n["id"]: n for n in g["nodes"]}

    def linked(self, g, a, b):
        return any({e["source"], e["target"]} == {a, b} for e in g["edges"])

    def leaves(self, g, hub):
        return [n for n in g["nodes"] if n.get("hub") == hub]

    def test_nothing_reviewed_still_draws_every_group(self):
        g = self.graph()
        nodes = self.ids(g)
        hubs = [n["id"] for n in g["nodes"] if n["type"] == "hub"]
        self.assertEqual(hubs, ["hub:org:o", "hub:org:x", "hub:kinds", "hub:lessons", "hub:outcomes", "hub:reviewers", "hub:rules", "hub:prs", "hub:files"])
        for h in hubs:
            self.assertTrue(self.linked(g, "center", h), h)
            self.assertTrue(self.leaves(g, h), "empty hub " + h)
        self.assertEqual(nodes["center"]["label"], "Everything reviewed")
        self.assertEqual(len(self.leaves(g, "hub:kinds")), len(fd.KINDS))
        self.assertTrue(all(n["dim"] for n in self.leaves(g, "hub:kinds")))
        self.assertEqual(nodes["none:lessons"]["sub"], "forms after 3 PRs")
        self.assertEqual(nodes["none:prs"]["label"], "None yet")
        self.assertEqual(nodes["repo:o/a"]["sub"], "not reviewed yet")
        self.assertIn("reviewer:glm", nodes)
        self.assertEqual(nodes["reviewer:check"]["sub"], "Sonnet · 0 checks")
        text = [s["text"] for s in g["summary"]]
        self.assertEqual(text[0], "Nothing reviewed yet across 3 repositories. Each review adds its pull request, findings and files to this map.")
        self.assertIn("No lessons yet.", " ".join(text))
        self.assertIn("No repository has a rules file yet.", " ".join(text))
        for e in g["edges"]:
            self.assertIn(e["source"], nodes)
            self.assertIn(e["target"], nodes)
        self.assertTrue(all(s["node"] in nodes for s in g["summary"]))

    def test_repository_count_includes_repositories_hidden_by_the_display_limit(self):
        repos = [f"o/repo{i}" for i in range(15)]
        with mock.patch.object(pr, "REPOS", repos):
            graph = self.graph("org:o")
        self.assertEqual(graph["counts"]["repos"], 15)
        self.assertEqual(self.ids(graph)["center"]["repos"], 15)
        self.assertEqual(sum(n["type"] == "repo" for n in graph["nodes"]), kg.MAX_REPOS)

    def test_reviews_findings_and_outcomes_fill_the_map(self):
        self.review("o/a", 11, title="Retry the uploader when the network drops", finished=200)
        self.review("o/b", 4, model="sonnet", finished=300)
        self.findings("o/a", 11, [finding("F1", "Token compared without constant time", "security", "high", "src/auth.py", status="resolved"),
                                  finding("F2", "Missing docstring", "docs", path="src/auth.py", outcome="ignored"),
                                  finding("F3", "Magic number", "style", path="src/up.py", status="dismissed")], closed=True)
        g = self.graph()
        nodes = self.ids(g)
        self.assertEqual(nodes["center"]["sub"], "2 pull requests · 3 findings")
        self.assertEqual(nodes["kind:security"]["sub"], "1 raised · 100% fixed")
        self.assertFalse(nodes["kind:security"]["dim"])
        self.assertTrue(nodes["kind:tests"]["dim"])
        self.assertEqual(nodes["outcome:fixed"]["count"], 1)
        self.assertEqual(nodes["outcome:ignored"]["count"], 1)
        self.assertEqual(nodes["outcome:dismissed"]["count"], 1)
        prs = [n["id"] for n in self.leaves(g, "hub:prs")]
        self.assertEqual(prs, ["pr:o/b#4", "pr:o/a#11"])
        # The whole title: the page wraps it rather than the server cutting it short.
        self.assertEqual(nodes["pr:o/a#11"]["label"], "#11 Retry the uploader when the network drops")
        self.assertTrue(self.linked(g, "pr:o/a#11", "repo:o/a"))
        self.assertEqual(nodes["file:o/a:src/auth.py"]["count"], 2)
        self.assertEqual([n["id"] for n in self.leaves(g, "hub:files")][0], "file:o/a:src/auth.py")
        self.assertEqual(nodes["repo:o/a"]["sub"], "1 PR · 0 lessons")
        self.assertEqual(nodes["reviewer:glm"]["sub"], "first pass · 1 review")
        self.assertEqual(nodes["reviewer:sonnet"]["label"], "Sonnet (Claude)")
        text = [s["text"] for s in g["summary"]]
        self.assertEqual(text[0], "It has reviewed 2 pull requests across 3 repositories and raised 3 findings.")
        self.assertIn("The team fixed 33% of the findings it acted on: 1 fixed, 1 left unfixed at merge and 1 dismissed.", text)

    def test_lessons_show_their_status_and_join_kinds_and_pull_requests(self):
        self.review("o/a", 11)
        self.review("o/b", 21)
        self.learn("Missing docstring on public function", [11, 12, 13], kind="docs")
        self.learn("Unused import", [11])
        self.learn("Token compared without constant time", [21, 22, 23], repo="o/b", kind="security", severity="high")
        lr.add_lesson("x/c", "Retries in the uploader are deliberate.", "nomad", "teach", ["src/upload/**"], number=7)
        g = self.graph()
        nodes = self.ids(g)
        hidden, waiting, lowered, taught = (nodes[f"lesson:L{i}"] for i in (1, 2, 3, 4))
        self.assertEqual((hidden["effect"], hidden["sub"], hidden["dim"]), ("hidden", "in use · asks to skip", False))
        self.assertEqual((waiting["sub"], waiting["dim"]), ("1 of 3 PRs", True))
        self.assertEqual(lowered["effect"], "lowered")
        self.assertEqual(taught["sub"], "in use · taught")
        order = [n["id"] for n in self.leaves(g, "hub:lessons")]
        self.assertEqual(order[-1], "lesson:L2")
        self.assertTrue(self.linked(g, "lesson:L1", "kind:docs"))
        self.assertTrue(self.linked(g, "lesson:L1", "pr:o/a#11"))
        self.assertTrue(self.linked(g, "lesson:L3", "pr:o/b#21"))
        self.assertFalse(self.linked(g, "lesson:L1", "pr:o/b#21"))
        self.assertEqual(hidden["lesson"]["repos"], ["o/a"])
        self.assertEqual(hidden["lesson"]["evidence"][0]["repo"], "o/a")
        self.assertEqual(nodes["repo:o/a"]["lessons"], 2)
        text = [s["text"] for s in g["summary"]]
        self.assertIn("It has 4 lessons: 3 in use, 1 still gathering evidence or waiting for a person.", text)
        self.assertIn('Closest to becoming a lesson: "Unused import" in o/a, 1 of 3 pull requests so far.', text)
        self.assertIn("keeping their severity and never leaving them out", " ".join(text))
        self.assertNotIn("stopped reporting", " ".join(text))
        self.assertIn("guidance given to the reviewer, not a measured drop in findings", " ".join(text))
        self.assertTrue(all(s["node"] in nodes for s in g["summary"]))
        lr.update_lesson("L1", "disable", "nomad")
        g = self.graph()
        self.assertEqual(self.ids(g)["lesson:L1"]["sub"], "turned off")
        self.assertEqual(g["counts"]["off"], 1)

    def test_one_lesson_learned_in_two_repositories_is_one_dot(self):
        self.learn("Missing docstring", [1, 2], kind="docs")
        self.learn("Missing docstring", [5], repo="x/c", kind="docs")
        g = self.graph()
        lessons = [n for n in self.leaves(g, "hub:lessons") if n["type"] == "lesson"]
        self.assertEqual([n["id"] for n in lessons], ["lesson:L1"])
        self.assertEqual(lessons[0]["lesson"]["repos"], ["o/a", "x/c"])
        self.assertEqual(lessons[0]["sub"], "in use · asks to skip")

    def test_a_scope_keeps_lessons_learned_there_and_those_for_every_repository(self):
        self.learn("Missing docstring", [1, 2, 3], kind="docs")
        self.learn("Unused import", [4], repo="x/c")
        lr.add_lesson(None, "Prefer small functions.", "nomad")
        one = self.ids(self.graph("repo:x/c"))
        self.assertNotIn("lesson:L1", one)
        self.assertIn("lesson:L2", one)
        self.assertIn("lesson:L3", one)
        self.assertEqual(one["lesson:L2"]["repo"], "x/c")
        self.assertIsNone(one["lesson:L3"]["repo"])
        every = self.ids(self.graph())
        self.assertTrue({"lesson:L1", "lesson:L2", "lesson:L3"} <= set(every))

    def test_a_repository_reviewed_before_but_no_longer_configured_still_shows(self):
        self.findings("old/gone", 3, [finding("F1", "Magic number")])
        g = self.graph()
        self.assertIn("repo:old/gone", self.ids(g))
        self.assertIn("repo:old/gone", [s["id"] for s in g["scopes"]])
        self.assertEqual(kg.get_route("scope=repo%3Aold%2Fgone")[0], 200)

    def test_rules_file_sections_become_dots(self):
        self.rules = {"o/a": "# Team rules\n\nBe kind.\n\n## paths: src/**, *.sql\nNo raw SQL.\n"}
        g = self.graph()
        nodes = self.ids(g)
        self.assertIn("rule:o/a:Team rules", nodes)
        self.assertEqual(nodes["rule:o/a:Only src/**, *.sql"]["paths"], "src/**, *.sql")
        self.assertTrue(self.linked(g, "rule:o/a:Team rules", "repo:o/a"))
        self.assertNotIn("none:rules", nodes)
        self.assertIn("1 repository has a rules file the team wrote by hand.", [s["text"] for s in g["summary"]])
        self.assertEqual(kg.rule_sections("just text"), [("Rules", "")])

    def test_rules_file_github_did_not_answer(self):
        with mock.patch.object(lr, "fetch_rules", side_effect=RuntimeError("down")):
            g = self.graph()
        self.assertEqual(self.ids(g)["none:rules"]["label"], "Not read")
        lr.RULES.clear()
        lr.RULE_RETRY.clear()
        with mock.patch.object(lr, "fetch_rules", return_value=""):  # what fetch_rules answers after a GitHub error
            g = self.graph()
        self.assertEqual(self.ids(g)["none:rules"]["label"], "Not read")
        self.assertNotIn("No repository has a rules file yet.", " ".join(s["text"] for s in g["summary"]))

    def test_scope_narrows_to_an_organisation_or_a_repository(self):
        self.review("o/a", 1)
        self.review("x/c", 2)
        org = self.graph("org:o")
        self.assertEqual(self.ids(org)["center"]["label"], "o")
        self.assertNotIn("hub:org:x", self.ids(org))
        self.assertEqual([n["id"] for n in self.leaves(org, "hub:prs")], ["pr:o/a#1"])
        one = self.graph("repo:x/c")
        self.assertEqual(self.ids(one)["center"]["label"], "x/c")
        self.assertIn("across the repository", one["summary"][0]["text"])
        self.assertEqual([s["id"] for s in one["scopes"]], ["", "org:o", "repo:o/a", "repo:o/b", "repo:x/c"])

    def test_busy_groups_end_with_a_more_dot(self):
        for n in range(1, 14):
            self.review("o/a", n, finished=n)
        with mock.patch.object(kg, "MAX_PRS", 4):
            g = self.graph()
        prs = self.leaves(g, "hub:prs")
        self.assertEqual([n["id"] for n in prs][:4], ["pr:o/a#13", "pr:o/a#12", "pr:o/a#11", "pr:o/a#10"])
        self.assertEqual(prs[-1]["label"], "+9 more")

    def test_no_repositories_configured(self):
        with mock.patch.object(pr, "REPOS", []):
            g = self.graph()
        self.assertEqual(self.ids(g)["none:repos"]["label"], "None set up")

    def test_second_checks_are_counted_only_for_the_scope(self):
        import grading
        grading.record("o/a", 1, "a" * 40, "glm", {"mode": "check", "checker": "sonnet", "score": 80, "confirmed": 1, "dropped": 0, "unverified": 0, "missed": []})
        grading.record("o/a", 2, "b" * 40, "glm", {"mode": "check", "checker": "sonnet", "score": 80, "confirmed": 1, "dropped": 0, "unverified": 0, "missed": []})
        checks = lambda g: self.ids(g)["reviewer:check"]["runs"]
        self.assertEqual(checks(self.graph()), 2)
        self.assertEqual(checks(self.graph("repo:o/a")), 2)
        self.assertEqual(checks(self.graph("repo:o/b")), 0)
        self.assertEqual(checks(self.graph("org:x")), 0)

    def test_the_summary_counts_every_lesson_not_just_the_dots_shown(self):
        titles = ("Missing docstring", "Unused import", "Magic number", "Long function", "Shadowed variable", "Mutable default", "Bare except", "Print statement")
        for n, title in enumerate(titles, 1):
            self.learn(title, [n * 10 + 1, n * 10 + 2, n * 10 + 3], kind="docs")
        with mock.patch.object(kg, "MAX_LESSONS", 3):
            g = self.graph()
        self.assertEqual((g["counts"]["lessons"], g["counts"]["shown_lessons"]), (8, 3))
        text = " ".join(s["text"] for s in g["summary"])
        self.assertIn("It has 8 lessons: 8 in use.", text)
        self.assertIn("8 learned lessons ask the reviewer to skip a kind of finding", text)

    def test_kind_names_cover_every_finding_kind(self):
        self.assertEqual(set(kg.KIND_NAMES), set(fd.KINDS))

    def test_long_text_is_shortened_for_the_dot_but_kept_for_the_panel(self):
        text = "Explain " + "why " * 40
        lr.add_lesson("o/a", text, "nomad")
        lesson = self.ids(self.graph())["lesson:L1"]
        self.assertLessEqual(len(lesson["label"]), kg.LABEL_MAX)
        self.assertTrue(lesson["label"].endswith("…"))
        self.assertEqual(lesson["lesson"]["text"], " ".join(text.split()))

    def test_route_checks_the_scope(self):
        self.assertEqual(kg.get_route("scope=repo%3Ay%2Fz")[0], 400)
        self.assertEqual(kg.get_route("scope=org%3Anobody")[0], 400)
        code, body = kg.get_route("")
        self.assertEqual(code, 200)
        self.assertIn("center", {n["id"] for n in body["nodes"]})
        code, body = kg.get_route("scope=org%3Ao")
        self.assertEqual((code, body["scope"]), (200, "org:o"))
        self.assertIn("/review/api/learning/graph", pr.GET_ROUTES)


class Reviews(Map):
    def put(self, repo, number, state="done", folder="reviews", model="glm", finished=100, title="T"):
        name = f"{number}-{'a' * 12}-{model}" + (f"-{finished}" if folder == "history" else "")
        pr.write_json(pr.DATA / folder / repo.replace("/", "__") / f"{name}.json", {"state": state, "text": "t", "title": title, "finished": finished, "model": model})

    def prs(self, scope=""):
        return [n["id"] for n in self.leaves(self.graph(scope), "hub:prs") if n["type"] == "pr"]

    def test_failed_reviews_do_not_count_as_reviewed_pull_requests(self):
        self.put("o/a", 1, state="failed")
        self.put("o/a", 2)
        self.assertEqual(self.prs(), ["pr:o/a#2"])

    def test_a_pull_request_whose_last_run_failed_still_counts_through_its_replaced_review(self):
        self.put("o/a", 3, state="failed", finished=200, title="Failed run")
        self.put("o/a", 3, folder="history", finished=50, title="Good run")
        self.assertEqual(self.prs(), ["pr:o/a#3"])
        self.assertEqual(self.ids(self.graph())["pr:o/a#3"]["label"], "#3 Good run")
        self.assertEqual(self.ids(self.graph())["reviewer:glm"]["runs"], 1)

    def test_a_removed_repository_keeps_its_review_history_in_the_map(self):
        self.findings("x/gone", 4, [finding("F1", "Missing docstring", "docs")], closed=True)
        self.put("x/gone", 4)
        self.put("o/a", 1)
        self.assertEqual(self.ids(self.graph("repo:x/gone"))["pr:x/gone#4"]["label"], "#4 T")
        self.assertEqual(self.prs("repo:x/gone"), ["pr:x/gone#4"])
        self.assertEqual(sorted(self.prs()), ["pr:o/a#1", "pr:x/gone#4"])

    def test_other_repositories_activity_does_not_crowd_out_a_scoped_review_or_cut_the_count(self):
        self.put("o/a", 1, finished=1)
        for n in range(1, 6):
            self.put("o/b", n, finished=100 + n)
        with mock.patch.object(history, "MAX_ITEMS", 2):
            self.assertEqual(self.prs("repo:o/a"), ["pr:o/a#1"])
            self.assertEqual(len(self.prs()), 6)
