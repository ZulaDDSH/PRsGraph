import json
import unittest
from unittest import mock

from test_pr_review import Base  # sets REPOS before pr_review is imported
import history
import merged
import pr_review as pr

GH = [{"number": 7, "title": "Fix it", "user": {"login": "dev"}, "html_url": "https://github.com/o/a/pull/7", "merged_at": "2026-11-27T20:00:00Z",
       "base": {"ref": "main"}, "head": {"sha": "a" * 40}, "merge_commit_sha": "b" * 40},
      {"number": 8, "title": "Closed unmerged", "user": {"login": "dev"}, "merged_at": None, "head": {"sha": "c" * 40}}]


class Merged(Base):
    def setUp(self):
        super().setUp()
        patcher = mock.patch.object(pr, "REPOS", ["o/a"])
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_only_merged_pull_requests_are_recorded_and_shown_in_history(self):
        with mock.patch.object(pr, "gh", lambda path, accept=None: json.dumps(GH).encode()):
            self.assertEqual(merged.refresh("o/a", 1), 1)
        rows = [i for i in history.listing()[0] if i["type"] == "merged"]
        self.assertEqual([(r["number"], r["title"], r["author"], r["state"], r["posted_url"]) for r in rows], [(7, "Fix it", "dev", "done", "https://github.com/o/a/pull/7")])
        self.assertEqual(rows[0]["finished"], 1795809600)

    def test_a_refresh_keeps_earlier_records_and_a_bad_answer_changes_nothing(self):
        with mock.patch.object(pr, "gh", lambda path, accept=None: json.dumps(GH).encode()):
            merged.refresh("o/a", 1)
        with mock.patch.object(pr, "gh", lambda path, accept=None: b"[]"):
            merged.refresh("o/a", 1)
        self.assertEqual([r["number"] for r in merged.load()["o/a"]], [7])
        with mock.patch.object(pr, "gh", side_effect=OSError("down")):
            merged.sweep()
        self.assertEqual([r["number"] for r in merged.load()["o/a"]], [7])


if __name__ == "__main__":
    unittest.main()
