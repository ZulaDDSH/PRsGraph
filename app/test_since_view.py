import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from test_pr_review import Base, NO_FINDINGS
import diffplan
import findings as fd
import pr_review as pr
import reviewer

ONE_FINDING = NO_FINDINGS.replace('"new": []', '"new": [{"path": "old.py", "line": 1, "severity": "low", "kind": "other", "title": "t"}]')
SHA1, SHA2 = "a" * 40, "b" * 40
FULL = "diff --git a/old.py b/old.py\n--- a/old.py\n+++ b/old.py\n@@ -1 +1 @@\n-x\n+untouched_old_change\ndiff --git a/new.py b/new.py\n--- a/new.py\n+++ b/new.py\n@@ -1 +1 @@\n-y\n+changed_now\n"
SINCE = "diff --git a/new.py b/new.py\n--- a/new.py\n+++ b/new.py\n@@ -1 +1 @@\n-y\n+changed_now\n"
DOCS = "diff --git a/docs/a.md b/docs/a.md\n--- a/docs/a.md\n+++ b/docs/a.md\n@@ -1 +1 @@\n-a\n+b\n"


class Pure(unittest.TestCase):
    def test_since_view_applies_only_to_a_small_complete_claude_follow_up_with_a_checkout(self):
        work = Path("w")
        view = reviewer.since_view(SHA1, SINCE, work, False)
        self.assertEqual(view["parts"], [SINCE])
        self.assertIn(SHA1[:7], view["scope"])
        for args in ((None, SINCE, work, False), (SHA1, None, work, False), (SHA1, "  ", work, False), (SHA1, SINCE, None, False), (SHA1, SINCE, work, True),
                     (SHA1, SINCE + "x" * fd.MAX_SINCE_DIFF, work, False)):
            self.assertIsNone(reviewer.since_view(*args), args)

    def test_docs_only(self):
        self.assertTrue(reviewer.docs_only(diffplan.plan(DOCS, 1000, 1)))
        self.assertFalse(reviewer.docs_only(diffplan.plan(DOCS + SINCE, 1000, 1)))
        self.assertFalse(reviewer.docs_only(diffplan.plan("", 1000, 1)))

    def test_inline_section_does_not_repeat_the_diff(self):
        store = {"findings": []}
        self.assertIn("is this change", fd.prompt_section(store, SHA1, SINCE, inline=True))
        self.assertNotIn("changed_now", fd.prompt_section(store, SHA1, SINCE, inline=True))


class Followup(Base):
    def review(self, sha, diff, compare, findings_block):
        prompts = []
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(tmp, ignore_errors=True))

        def fake_gh(path, accept=None):
            if path == "/repos/o/a":
                return b'{"default_branch": "main"}'
            if "/contents/" in path:
                import urllib.error
                raise urllib.error.HTTPError(path, 404, "nf", {}, None)
            if accept and "diff" in accept:
                return diff.encode()
            return json.dumps({"number": 1, "title": "T", "body": "B", "head": {"ref": "h", "sha": sha}, "base": {"ref": "main", "sha": "c" * 40}, "changed_files": 2,
                               "additions": 2, "deletions": 2, "state": "open"}).encode()

        def fake_claude(prompt, system, model, effort, cwd, **kw):
            prompts.append((prompt, effort))
            return "Fix first" + findings_block
        with mock.patch.object(pr, "gh", fake_gh), mock.patch.object(pr, "ci_summary", lambda *a: "ci"), mock.patch.object(pr, "run_claude", fake_claude), \
                mock.patch.object(pr, "checkout", lambda *a: tmp), mock.patch.object(reviewer, "compare_diff", lambda *a: compare):
            pr.run_job("o/a", 1, sha, "sonnet", "high")
        return prompts

    def test_a_follow_up_sees_only_the_changes_since_the_last_review(self):
        self.review(SHA1, FULL, None, ONE_FINDING)
        prompts = self.review(SHA2, FULL, SINCE, NO_FINDINGS)
        first = prompts[0][0]
        self.assertIn("changed_now", first)
        self.assertNotIn("untouched_old_change", first)
        self.assertIn(f"scope=\"the changes since the last reviewed commit {SHA1[:7]}", first)
        self.assertEqual(first.count("changed_now"), 1)
        self.assertIn("Follow-up review of the changes since", pr.load_review("o/a", 1, SHA2, "sonnet")["text"])

    def test_a_follow_up_without_the_since_diff_reviews_the_whole_diff(self):
        self.review(SHA1, FULL, None, ONE_FINDING)
        prompts = self.review(SHA2, FULL, None, NO_FINDINGS)
        self.assertIn("untouched_old_change", prompts[0][0])

    def test_a_docs_only_follow_up_runs_at_low_effort(self):
        self.review(SHA1, FULL, None, ONE_FINDING)
        prompts = self.review(SHA2, FULL, DOCS, NO_FINDINGS)
        self.assertEqual(prompts[0][1], "low")

    def test_a_docs_only_first_review_runs_at_low_effort(self):
        prompts = self.review(SHA1, DOCS, None, NO_FINDINGS)
        self.assertEqual(prompts[0][1], "low")


if __name__ == "__main__":
    unittest.main()
