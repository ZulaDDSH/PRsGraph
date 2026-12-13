"""Tests for post-merge PR review queuing, unreviewed merged PR auto-review, and History metadata."""
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import merged
import pr_review as pr


class PostMergeReviewQueue(unittest.TestCase):
    def setUp(self):
        pr.RUNNING.clear()
        pr.QUEUE.clear()
        while not pr.JOBS.empty():
            pr.JOBS.get_nowait()

    def tearDown(self):
        pr.RUNNING.clear()
        pr.QUEUE.clear()
        while not pr.JOBS.empty():
            pr.JOBS.get_nowait()

    def test_queue_pr_allows_merged_only_when_requested_and_rejects_unmerged_closed(self):
        merged_meta = json.dumps({"state": "closed", "merged_at": "2026-12-11T10:00:00Z", "title": "Fix crash", "base": {"ref": "main"}, "head": {"sha": "a" * 40}})
        closed_meta = json.dumps({"state": "closed", "merged_at": None, "title": "Abandoned", "base": {"ref": "main"}, "head": {"sha": "b" * 40}})
        with mock.patch.object(pr, "REPOS", ["o/a"]), mock.patch.object(pr, "gh", return_value=merged_meta):
            with self.assertRaisesRegex(ValueError, "not open"):
                pr.queue_pr("o/a", 42, "sonnet", "medium", [], allow_merged=False)
            sha, fresh = pr.queue_pr("o/a", 42, "sonnet", "medium", [], allow_merged=True)
            self.assertEqual(sha, "a" * 40)
            self.assertTrue(fresh)
            self.assertTrue(pr.RUNNING[("o/a", 42, "a" * 40, "sonnet")]["post_merge"])
        with mock.patch.object(pr, "REPOS", ["o/a"]), mock.patch.object(pr, "gh", return_value=closed_meta):
            with self.assertRaisesRegex(ValueError, "not open or merged"):
                pr.queue_pr("o/a", 43, "sonnet", "medium", [], allow_merged=True)

    def test_auto_queue_merged_only_queues_unreviewed_prs_merged_after_enable(self):
        now = int(time.time())
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with mock.patch.object(pr, "DATA", root), mock.patch.object(pr, "REPOS", ["o/a"]), \
                    mock.patch.object(pr, "load_settings", return_value=dict(pr.DEFAULTS, auto_review_merged=True)), \
                    mock.patch.object(pr, "enqueue", return_value=("a" * 40, True, "medium")) as enqueue:
                merged.mark_auto(root, True)
                (root / merged.AUTO_SINCE_FILE).write_text(str(now - 60), encoding="utf-8")
                pr.write_json(root / merged.FILE, {"repos": {"o/a": [
                    {"number": 10, "sha": "1" * 40, "merged_at": now - 300},
                    {"number": 11, "sha": "2" * 40, "merged_at": now - 10},
                    {"number": 12, "sha": "3" * 40, "merged_at": now - 5},
                    {"number": 13, "sha": "4" * 40, "merged_at": now - 4},
                ]}})
                rev_dir = pr.repos.folder(root / "reviews", "o/a")
                pr.write_json(rev_dir / f"11-{'2' * 12}-sonnet.json", {"state": "done", "model": "sonnet", "finished": now - 8, "findings": []})
                pr.write_json(rev_dir / f"13-{'4' * 12}-sonnet.json", {"state": "done", "model": "sonnet", "finished": now - 6, "findings": [{"id": "F1", "status": "open", "severity": "high"}]})
                count = merged.auto_queue_merged()
                self.assertEqual(count, 2)
                self.assertEqual(enqueue.call_args_list, [mock.call("o/a", 12, allow_merged=True), mock.call("o/a", 13, allow_merged=True)])

    def test_mcp_review_run_forwards_allow_merged(self):
        import mcp_review
        with mock.patch.object(mcp_review, "api", return_value={"queued": True}) as api:
            mcp_review.run({"repo": "o/a", "number": 77, "allow_merged": True})
            api.assert_called_once_with("POST", "/review/api/run", {"repo": "o/a", "number": 77, "allow_merged": True})

    def test_probe_ci_flags_failing_checks_and_ignores_pr_review_statuses(self):
        with mock.patch.object(pr.gate, "ci_sources", return_value=[("/checks", "check_runs")]), \
                mock.patch.object(pr, "gh_keyed_pages", return_value=[]), \
                mock.patch.object(pr.gate, "runs_from", return_value=[
                    {"name": "pr-review/ready", "conclusion": "failure", "status": "completed"},
                    {"name": "test", "conclusion": "failure", "status": "completed"},
                    {"name": "lint", "conclusion": "success", "status": "completed"},
                ]):
            state, failed = merged.probe_ci("o/a", "a" * 40)
            self.assertEqual(state, "failing")
            self.assertEqual(failed, ["test"])

    def test_merged_items_flag_failing_ci_as_needs_attention(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with mock.patch.object(pr, "DATA", root):
                pr.write_json(root / merged.FILE, {"repos": {"o/a": [
                    {"number": 21, "title": "Broken CI merge", "author": "dev", "url": "https://github.com/o/a/pull/21",
                     "merged_at": 1700000000, "base": "main", "sha": "a" * 40, "ci": "failing", "ci_failed": ["test"]},
                ]}})
                rows = merged.items({"o/a"}, {("o/a", 21, "a" * 12): ["sonnet"]})
                self.assertEqual(len(rows), 1)
                self.assertEqual(rows[0]["ci"], "failing")
                self.assertEqual(rows[0]["ci_failed"], ["test"])
                self.assertTrue(rows[0]["needs_attention"])


if __name__ == "__main__":
    unittest.main()
