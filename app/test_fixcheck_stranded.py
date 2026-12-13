import unittest
from unittest import mock

from test_fixcheck import FixBase, DIFF_B  # sets REPOS before pr_review is imported
from test_board import SHA, SHA2, SHA3, T0
import board
import pr_review as pr


class Stranded(FixBase):
    def review_by(self, model, sha, **extra):
        pr.save_review("o/a", 1, sha, model, dict({"state": "done", "model": model, "finished": T0, "findings_listed": True}, **extra))

    def test_a_head_waits_for_its_review_after_the_fix_check_dropped_the_only_earlier_one(self):
        self.seed()
        self.review(SHA2, text="Ship.")
        self.post(SHA2)
        self.run_pass()
        self.assertEqual((self.finding()["status"], pr.load_review("o/a", 1, SHA2, "sonnet")["superseded"]), ("resolved", True))
        for sha in (SHA, SHA2):
            with self.subTest(sha=sha[:7]):
                row = {"repo": "o/a", "number": 1, "sha": sha, "draft": False}
                with mock.patch.dict(pr.PRS, data=[row]):
                    self.assertEqual(board.headline(board.gather("o/a", 1)), "Waiting for review of the latest commit")
                self.assertEqual(pr.freshness.lookup(row)[0], "stale")

    def test_a_reviewer_whose_review_of_the_head_was_dropped_has_not_reviewed_it(self):
        self.seed()
        self.diff = DIFF_B
        self.review_by("sonnet", SHA, superseded=True)
        self.review_by("opus", SHA)
        self.run_pass()
        self.assertEqual(self.finding()["status"], "resolved")

    def test_a_finding_whose_reviewer_did_not_review_the_head_is_checked_once_when_another_reviewer_did(self):
        self.seed()
        self.diff = DIFF_B
        self.review_by("opus", SHA)
        self.run_pass()
        self.assertEqual(self.models(), ["oc_kimi", "sonnet"])
        self.assertEqual(self.finding()["status"], "resolved")

    def test_a_confirmed_fix_ends_the_older_reviews_standing_for_their_commit(self):
        self.seed()
        self.review_by("sonnet", SHA2)
        self.run_pass()
        self.assertEqual(self.finding()["status"], "resolved")
        self.assertTrue(pr.load_review("o/a", 1, SHA2, "sonnet")["superseded"])

    def test_once_checked_unchanged_code_is_not_checked_again(self):
        self.seed()
        self.diff = DIFF_B
        self.first = '{"verdicts": [{"n": 1, "verdict": "still_open", "reason": "still there", "proof": ""}]}'
        self.review_by("opus", SHA)
        self.run_pass()
        self.calls.clear()
        self.review_by("opus", SHA3)
        self.run_pass(SHA3)
        self.assertEqual(self.calls, [])

    def test_before_any_review_of_the_head_nothing_changes(self):
        self.seed()
        self.diff = DIFF_B
        self.run_pass()
        self.assertEqual(self.calls, [])


if __name__ == "__main__":
    unittest.main()
