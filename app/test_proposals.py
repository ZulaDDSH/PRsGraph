import unittest
from unittest import mock

from test_pr_review import Base  # sets REPOS before pr_review is imported
import findings as fd
import learning as lr
import pr_review as pr
import proposals as pp


def put(repo, number, items, merged=True):
    store = {"findings": [], "rounds": [], "next": 1, "closed": {"merged": merged, "at": 1}}
    for n, (title, kind, severity, extra) in enumerate(items, 1):
        store["findings"].append(dict({"id": f"F{n}", "path": "a.py", "line": 1, "severity": severity, "kind": kind, "title": title, "status": "open", "history": []}, **extra))
    fd.save(repo, number, "sonnet", store)


class Proposals(Base):
    def setUp(self):
        super().setUp()
        patcher = mock.patch.object(pr, "REPOS", ["o/a", "o/b"])
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_for(self):
        return pp.run("nomad")

    def test_passed_over_kind_becomes_a_negative_candidate_with_evidence(self):
        put("o/a", 1, [("Missing docstring on helper", "docs", "low", dict(outcome="ignored"))])
        put("o/b", 2, [("Missing docstring on helper function", "docs", "low", dict(status="dismissed"))])
        [item] = self.run_for()
        self.assertEqual((item["polarity"], item["status"], item["source"]), ("negative", "candidate", "proposed"))
        self.assertIn("Do not report findings like", item["text"])
        view = lr.lesson_view(item)
        self.assertEqual((view["votes"], view["fixed"], sorted(view["repos"])), (2, 0, ["o/a", "o/b"]))

    def test_fixed_kind_becomes_a_positive_candidate(self):
        for n in (1, 2, 3):
            put("o/a", n, [("SQL built from user input", "security", "high", dict(status="resolved", outcome="fixed"))])
        [item] = self.run_for()
        self.assertEqual(item["polarity"], "positive")
        self.assertIn("keep checking", item["text"])
        self.assertEqual(lr.lesson_view(item)["fixed"], 3)

    def test_high_severity_negative_is_only_listed_lower_never_hidden(self):
        put("o/a", 1, [("Token compared without constant time", "security", "high", dict(outcome="ignored"))])
        put("o/a", 2, [("Token compared without constant time", "security", "high", dict(outcome="ignored"))])
        [item] = self.run_for()
        self.assertTrue(item["protected"])
        self.assertIn(lr.GUARDED_TAIL, item["text"])
        self.assertNotIn("Do not report", item["text"])

    def test_mixed_evidence_and_thin_evidence_propose_nothing(self):
        put("o/a", 1, [("Rename variable", "style", "low", dict(outcome="ignored")), ("Add test", "tests", "medium", dict(status="resolved", outcome="fixed"))])
        put("o/a", 2, [("Rename variable", "style", "low", dict(status="resolved", outcome="fixed"))])
        put("o/a", 3, [("Rename variable", "style", "low", dict(outcome="ignored")), ("Add test", "tests", "medium", dict(status="resolved", outcome="fixed"))])
        put("o/a", 4, [("Rename variable", "style", "low", dict(status="resolved", outcome="fixed"))])
        self.assertEqual(self.run_for(), [])

    def test_held_findings_do_not_count(self):
        put("o/a", 1, [("Odd naming", "style", "low", dict(status="held"))])
        put("o/a", 2, [("Odd naming", "style", "low", dict(status="held"))])
        self.assertEqual(self.run_for(), [])

    def test_a_second_run_adds_nothing_and_a_rejected_proposal_stays_rejected(self):
        put("o/a", 1, [("Missing docstring", "docs", "low", dict(outcome="ignored"))])
        put("o/a", 2, [("Missing docstring", "docs", "low", dict(outcome="ignored"))])
        [item] = self.run_for()
        self.assertEqual(self.run_for(), [])
        lr.update_lesson(item["id"], "disable", "nomad")
        self.assertEqual(self.run_for(), [])

    def test_existing_learned_lesson_is_not_proposed_again(self):
        put("o/a", 1, [("Missing docstring", "docs", "low", dict(outcome="ignored"))])
        put("o/a", 2, [("Missing docstring", "docs", "low", dict(outcome="ignored"))])
        lr.record_signal("o/a", 1, "sonnet", {"id": "F1", "title": "Missing docstring", "kind": "docs", "severity": "low"}, "ignored")
        self.assertEqual(self.run_for(), [])

    def test_an_accepted_proposal_stays_with_its_repositories_unless_sharing_is_on(self):
        put("o/a", 1, [("Missing docstring", "docs", "low", dict(outcome="ignored"))])
        put("o/a", 2, [("Missing docstring", "docs", "low", dict(outcome="ignored"))])
        [item] = self.run_for()
        lr.update_lesson(item["id"], "approve", "nomad")
        self.assertEqual(len(lr.lessons_for(["a.py"], repo="O/A")), 1)
        self.assertEqual(lr.lessons_for(["a.py"], repo="o/b"), [])
        lr.save_settings({"share_learning": True})
        self.assertEqual(len(lr.lessons_for(["a.py"], repo="o/b")), 1)

    def test_a_proposal_never_applies_until_a_person_approves_it_even_without_approval_setting(self):
        put("o/a", 1, [("Missing docstring", "docs", "low", dict(outcome="ignored"))])
        put("o/a", 2, [("Missing docstring", "docs", "low", dict(outcome="ignored"))])
        self.assertFalse(lr.settings()["approval"])
        [item] = self.run_for()
        self.assertEqual(lr.lessons_for(["a.py"]), [])
        lr.update_lesson(item["id"], "edit", "nomad", text="Docstrings on private helpers are optional.")
        lr.update_lesson(item["id"], "approve", "nomad")
        [active] = lr.lessons_for(["a.py"])
        self.assertEqual(active["text"], "Docstrings on private helpers are optional.")
        self.assertTrue(lr.trusted(active))

    def test_a_kind_fixed_in_one_folder_with_unlike_titles_becomes_a_path_scoped_positive(self):
        for n, title in enumerate(("Unlocked write", "Cache never refreshes", "Cast loses precision", "Null reply"), 1):
            put("o/a", n, [(title, "correctness", "medium", dict(status="resolved", path="opencw/scripts/x.cs"))])
        [item] = self.run_for()
        self.assertEqual((item["polarity"], item["paths"], item["finding_kind"]), ("positive", ["opencw/scripts/**"], "correctness"))
        self.assertEqual([i["text"] for i in lr.lessons_for(["opencw/scripts/y.cs"])], [])
        lr.update_lesson(item["id"], "approve", "nomad")
        self.assertEqual(len(lr.lessons_for(["opencw/scripts/y.cs"])), 1)
        self.assertEqual(lr.lessons_for(["docs/a.md"]), [])

    def test_a_folder_passed_over_is_only_listed_lower(self):
        for n, title in enumerate(("Odd name", "Long line", "Spacing"), 1):
            put("o/a", n, [(title, "style", "low", dict(outcome="ignored", path="src/ui/a.cs"))])
        [item] = self.run_for()
        self.assertEqual((item["polarity"], item["paths"]), ("negative", ["src/ui/**"]))
        self.assertIn(lr.GUARDED_TAIL, item["text"])

    def test_route_returns_added_and_lessons(self):
        put("o/a", 1, [("Missing docstring", "docs", "low", dict(outcome="ignored"))])
        put("o/a", 2, [("Missing docstring", "docs", "low", dict(outcome="ignored"))])
        code, body = lr.post_route({"action": "propose", "_user": "nomad"})
        self.assertEqual((code, len(body["added"]), body["added"][0]["polarity"]), (200, 1, "negative"))
        self.assertEqual(len(body["lessons"]), 1)


if __name__ == "__main__":
    unittest.main()
