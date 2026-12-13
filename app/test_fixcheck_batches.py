import re
import unittest

from test_fixcheck import FixBase, verdicts, DIFF_A  # sets REPOS before pr_review is imported
import fixcheck
import pr_review as pr

OPEN = {"verdict": "still_open", "reason": "still there", "proof": ""}


class Batches(FixBase):
    def test_many_findings_are_checked_in_small_batches_and_every_one_gets_its_answer(self):
        self.seed([{"title": f"Problem number {i}", "line": i + 1} for i in range(fixcheck.FIRST_BATCH * 2 + 3)])
        self.diff = DIFF_A
        self.first = verdicts(*[OPEN] * fixcheck.FIRST_BATCH)
        saved = self.run_pass()
        first = [c for c in self.calls if c["model"] == "oc_kimi"]
        self.assertEqual(len(first), 3)
        for call in first:
            self.assertLessEqual(len(re.findall(r"(?m)^\d+\. ", call["prompt"])), fixcheck.FIRST_BATCH)
        self.assertEqual(saved["counts"]["still_open"], fixcheck.FIRST_BATCH * 2 + 3)

    def test_one_failed_batch_keeps_the_answers_of_the_others(self):
        self.seed([{"title": f"Problem number {i}", "line": i + 1} for i in range(fixcheck.FIRST_BATCH + 2)])
        self.diff = DIFF_A
        answers = [verdicts(*[OPEN] * fixcheck.FIRST_BATCH), RuntimeError("the reviewer did not finish within 120 seconds")]

        def run_claude(prompt, system, model, effort, cwd, max_turns=None, deadline=None):
            self.calls.append({"model": model})
            answer = answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer
        pr.run_claude = run_claude
        saved = self.run_pass()
        self.assertEqual((saved["counts"]["still_open"], saved["counts"]["unsure"]), (fixcheck.FIRST_BATCH, 2))


if __name__ == "__main__":
    unittest.main()
