import json
import unittest
import urllib.error
from unittest import mock

from test_pr_review import Base, NO_FINDINGS  # sets REPOS before pr_review is imported
import diffplan
import pr_review as pr
import findings as fd
import reviewer

SHA = "a" * 40


def diff_of(count):
    return "".join(f"diff --git a/f{n}.py b/f{n}.py\n--- a/f{n}.py\n+++ b/f{n}.py\n@@ -1 +1 @@\n-a\n+b\n" for n in range(count))


def meta(body="B", state="open"):
    return {"number": 1, "title": "T", "body": body, "state": state, "head": {"ref": "h", "sha": SHA}, "base": {"ref": "main", "sha": "b" * 40},
            "changed_files": 1, "additions": 1, "deletions": 0}


class PromptContext(Base):
    def test_a_long_description_is_cut_visibly_and_counted(self):
        plan = diffplan.plan(diff_of(1), 120_000, 4)
        prompt = reviewer.build_prompt("o/a", meta("x" * (reviewer.DESCRIPTION_MAX + 25)), "d", "ci", False, plan)
        self.assertIn("[description truncated: 25 more characters not shown]", prompt)
        self.assertEqual(reviewer.trimmed_context(meta("x" * (reviewer.DESCRIPTION_MAX + 25)), plan)[2][0][:40], "The pull request description has 4025 ch")
        short = reviewer.build_prompt("o/a", meta("x" * reviewer.DESCRIPTION_MAX), "d", "ci", False, plan)
        self.assertNotIn("[description truncated", short)

    def test_a_file_list_over_the_limit_says_how_many_files_are_missing(self):
        plan = diffplan.plan(diff_of(reviewer.FILES_MAX + 7), 120_000, 4)
        prompt = reviewer.build_prompt("o/a", meta(), "d", "ci", False, plan)
        self.assertIn("[file list truncated: 7 more files not listed]", prompt)
        self.assertIn(f"f{reviewer.FILES_MAX - 1}.py +1 -1", prompt)
        self.assertNotIn(f"f{reviewer.FILES_MAX}.py +1", prompt)
        exact = reviewer.build_prompt("o/a", meta(), "d", "ci", False, diffplan.plan(diff_of(reviewer.FILES_MAX), 120_000, 4))
        self.assertNotIn("[file list truncated", exact)


class Lifecycle(Base):
    def review(self, states, body="B", files=1):
        calls, asked = [], iter(states)

        def gh(path, accept=None):
            if path == "/repos/o/a":
                return b'{"default_branch": "main"}'
            if "/contents/" in path:
                raise urllib.error.HTTPError(path, 404, "nf", {}, None)
            if accept and "diff" in accept:
                return diff_of(files).encode()
            return json.dumps(meta(body, next(asked, states[-1]))).encode()
        pr.update_settings({"verify": False})

        def claude(*a, **k):
            calls.append(a[0])
            return "Ship." + NO_FINDINGS
        with mock.patch.object(pr, "gh", gh), mock.patch.object(pr, "ci_summary", lambda *a: "ci"), mock.patch.object(pr, "checkout", lambda *a: None), \
                mock.patch.object(pr, "run_claude", claude):
            try:
                pr.run_job("o/a", 1, SHA, "sonnet", "high")
                error = None
            except pr.Superseded as exc:
                error = str(exc)
        return calls, error

    def test_a_review_queued_before_the_pull_request_closed_never_runs(self):
        calls, error = self.review(["closed"])
        self.assertEqual((calls, error), ([], "the pull request is closed"))
        self.assertIsNone(pr.load_review("o/a", 1, SHA, "sonnet"))

    def test_a_pull_request_that_closes_during_the_review_discards_its_result(self):
        calls, error = self.review(["open", "closed"])
        self.assertEqual(len(calls), 1)
        self.assertIn("closed while it was reviewed", error)
        self.assertIsNone(pr.load_review("o/a", 1, SHA, "sonnet"))
        self.assertEqual(fd.load("o/a", 1, "sonnet")["findings"], [])
        self.assertEqual(fd.load("o/a", 1, "sonnet")["rounds"], [])

    def test_truncated_context_reaches_the_saved_review_and_its_coverage_section(self):
        calls, error = self.review(["open"], body="x" * (reviewer.DESCRIPTION_MAX + 10), files=reviewer.FILES_MAX + 3)
        self.assertIsNone(error)
        review = pr.load_review("o/a", 1, SHA, "sonnet")
        self.assertEqual(len(review["context_notes"]), 2)
        self.assertIn("### Coverage", review["text"])
        self.assertIn("only the first 4000 were shown", review["text"])
        self.assertIn(f"only the first {reviewer.FILES_MAX} were listed", review["text"])
        self.assertIn("description truncated", calls[0])


if __name__ == "__main__":
    unittest.main()
