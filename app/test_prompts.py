import unittest

import findings
import grading
import learning
import opencode_context
import prompts

ONE_OFF = {"path": "app/menu.py", "line": 3, "severity": "medium", "kind": "maintainability", "title": "One-off fix: one record is named in the menu"}


class OneOffFixes(unittest.TestCase):
    def test_every_review_pass_knows_about_one_off_fixes(self):
        self.assertIn(prompts.ONE_OFF, prompts.SYSTEM)
        self.assertIn(prompts.ONE_OFF_CHECK, prompts.VERIFY_SYSTEM)
        self.assertIn("A one-off fix is proven", prompts.OPENCODE_PRECISION_RULES)

    def test_the_finding_check_hears_the_one_off_rule_after_the_strict_one(self):
        system = grading.check_system(strict=True, hinted=False)
        self.assertGreater(system.index(prompts.ONE_OFF_CHECK), system.index(grading.STRICT_SYSTEM))
        self.assertIn(prompts.ONE_OFF_CHECK, grading.check_system(strict=False, hinted=True))

    def test_a_one_off_finding_holds_the_pull_request(self):
        self.assertFalse(findings.advisory(ONE_OFF))

    def test_past_feedback_cannot_remove_a_one_off_finding(self):
        self.assertTrue(learning.protected(ONE_OFF))
        self.assertFalse(learning.protected({**ONE_OFF, "title": "Long function"}))

    def test_a_decorated_title_is_still_a_one_off_finding(self):
        for title in ("**One-off fix:** x", "**One-off fix**: x", "[verified] One-off fix: x", "`One-off fix:` x", "One off fix: x", "2. one-off fix: x"):
            self.assertTrue(prompts.is_one_off({"title": title}), title)
        for title in ("Long function", "Remove the one-off fix: x", ""):
            self.assertFalse(prompts.is_one_off({"title": title}), title)

    def test_two_different_one_off_findings_are_not_the_same_finding(self):
        first = {"path": "a.py", "line": 10, "title": "One-off fix: Alice named"}
        second = {"path": "a.py", "line": 14, "title": "One-off fix: Bob named"}
        self.assertFalse(findings.duplicate(first, second))
        self.assertTrue(findings.duplicate(first, {**first, "line": 11}))
        self.assertFalse(learning.similar(first["title"], second["title"]))

    def test_a_diff_only_review_does_not_downgrade_a_one_off_finding(self):
        part = "1. [inferred] `app/menu.py:3`: only one record is handled."
        kept, _, _, downgraded = opencode_context.filter_inferred_findings([ONE_OFF], [part], [0], has_checkout=False)
        self.assertEqual((kept[0]["severity"], downgraded), ("medium", 0))
        plain = {**ONE_OFF, "title": "Wiring unverified"}
        kept, _, _, downgraded = opencode_context.filter_inferred_findings([plain], [part], [0], has_checkout=False)
        self.assertEqual((kept[0]["severity"], downgraded), ("low", 1))


if __name__ == "__main__":
    unittest.main()
