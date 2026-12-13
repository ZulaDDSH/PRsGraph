import json
import unittest
import urllib.error
from unittest import mock

from test_pr_review import Base, pull  # sets REPOS before pr_review is imported
import activity
import pr_review as pr

COMMIT = {"sha": "s5", "author": {"login": "mira-k"}, "committer": {"login": "web-flow"},
          "commit": {"author": {"name": "Mira K", "date": "2026-11-25T10:00:00Z"}, "committer": {"name": "GitHub", "date": "2026-11-25T11:30:00Z"}}}


class HeadCommit(Base):
    def setUp(self):
        super().setUp()
        for d in (activity.HEADS, activity.FAILED):
            d.clear()
            self.addCleanup(d.clear)
        self.calls = []

    def rows(self, commit=COMMIT, fail=False, updated="2026-11-25T12:00:00Z"):
        def gh(path, accept=None):
            self.calls.append(path)
            if "/pulls?" in path:
                return json.dumps([dict(pull(5), updated_at=updated)]).encode()
            if "/check-suites" in path:
                return json.dumps({"total_count": 0}).encode()
            if "/check-runs" in path:
                return json.dumps({"check_runs": []}).encode()
            if "/commits/" in path:
                if fail:
                    raise urllib.error.URLError("down")
                return json.dumps(commit).encode()
            return json.dumps({"additions": 1, "deletions": 1, "changed_files": 1, "commits": 1}).encode()
        with mock.patch.object(pr, "REPOS", ["o/a"]), mock.patch.object(pr, "gh", gh):
            return pr.enrich(pr.open_prs(force=True))

    def commit_calls(self):
        return [c for c in self.calls if c == "/repos/o/a/commits/s5"]

    def test_row_carries_the_newest_commit_time_and_its_author(self):
        row = self.rows()[0]
        # The committer date is the one that moves on an amend or a rebase; GitHub's web-flow committer is not the developer.
        self.assertEqual((row["pushed"], row["pushed_by"]), ("2026-11-25T11:30:00Z", "mira-k"))
        # GitHub's updated time is still sent, but it is a different field, so a reviewer comment cannot pass for a push.
        self.assertEqual(row["updated"], "2026-11-25T12:00:00Z")

    def test_a_review_posted_later_does_not_change_the_commit_time(self):
        self.rows()
        row = self.rows(updated="2026-11-25T13:00:00Z")[0]
        self.assertEqual(row["pushed"], "2026-11-25T11:30:00Z")
        self.assertEqual(len(self.commit_calls()), 1, "a commit is asked for once; its answer never changes")

    def test_author_without_a_github_account_falls_back_to_the_git_name(self):
        row = self.rows(dict(COMMIT, author=None))[0]
        self.assertEqual(row["pushed_by"], "Mira K")

    def test_failure_leaves_the_row_without_the_fields_and_waits_before_asking_again(self):
        row = self.rows(fail=True)[0]
        self.assertNotIn("pushed", row)
        self.assertEqual(row["checks"], "unknown")  # a failed read is not "no checks"
        self.rows(fail=True)
        self.assertEqual(len(self.commit_calls()), 1)
        activity.FAILED[("o/a", "s5")] -= activity.RETRY_SECONDS
        self.assertEqual(self.rows()[0]["pushed"], "2026-11-25T11:30:00Z")

    def test_commit_without_a_date_is_not_kept(self):
        row = self.rows({"commit": {}})[0]
        self.assertNotIn("pushed", row)
        self.assertIn(("o/a", "s5"), activity.FAILED)

    def test_failed_memory_is_trimmed_like_the_cache(self):
        with mock.patch.object(pr, "gh", side_effect=OSError("down")), mock.patch("errorlog.report"):
            for n in range(pr.CACHE_LIMIT + 10):
                activity.head_commit("o/a", f"{n:040x}")
        self.assertEqual(len(activity.FAILED), pr.CACHE_LIMIT)


if __name__ == "__main__":
    unittest.main()
