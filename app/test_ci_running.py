import json
import shutil
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from test_pr_review import Base  # sets REPOS before pr_review is imported
import board
import commands
import freshness
import pr_review as pr
import ready as rd
from test_board import BoardBase, Hub, SHA
from test_learning import finding, tracked
from test_ready import ReadyBase, done, row, A

CI = "waiting for CI to finish"
PENDING = dict(row(), checks="pending")


class ReadinessWhileCIRuns(ReadyBase):
    def setUp(self):
        super().setUp()
        rd.BOARDED.clear()
        self.addCleanup(rd.BOARDED.clear)
        patcher = mock.patch.object(pr.board, "refresh")
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_a_reviewed_head_waits_only_for_ci(self):
        done()
        tracked("o/a", 5, [finding("Null deref", severity="high"), finding("Off by one", path="b.py")])
        self.assertEqual(self.state()["why"], "2 open findings (A-F1, A-F2)")
        out = self.state(PENDING)
        self.assertEqual((out["state"], out["why"], out["waiting_findings"]), ("waiting", CI, 0))

    def test_a_clean_review_is_not_ready_while_ci_runs_and_the_mark_is_withdrawn(self):
        done()
        self.cycle()
        self.assertIn("o/a#5", rd.load_state()["marks"])
        self.rows = [PENDING]
        posted = self.cycle()
        self.assertEqual(posted[0][3:], ("pending", "Not ready to merge: " + CI))
        self.assertEqual(rd.load_state()["marks"], {})
        self.rows = [row()]
        self.assertEqual(self.cycle()[0][3], "success")

    def test_a_review_started_during_ci_counts_once_ci_is_done(self):
        done(ci_pending=True)
        self.assertEqual(self.state()["state"], "ready")
        tracked("o/a", 5, [finding("Null deref", severity="high")])
        self.assertEqual(self.state()["why"], "1 open finding (A-F1)")

    def test_the_board_is_rewritten_when_ci_starts_and_when_it_ends(self):
        done()
        tracked("o/a", 5, [finding("Null deref")])
        with mock.patch.object(pr.board, "refresh") as refresh:
            self.cycle()
            self.assertEqual(refresh.call_count, 0)
            self.rows = [PENDING]
            self.cycle()
            self.cycle()
            self.assertEqual(refresh.call_count, 1)
            self.rows = [row()]
            self.cycle()
            self.assertEqual(refresh.call_count, 2)
            self.cycle()
            self.assertEqual(refresh.call_count, 2)


class FreshnessWhileCIRuns(Base):
    def test_a_review_counts_while_ci_runs_and_when_it_started_during_ci(self):
        self.assertEqual(freshness.lookup(PENDING)[0], "never")
        done()
        self.assertEqual((freshness.lookup(row())[0], freshness.lookup(PENDING)[0]), ("current", "current"))
        pr.CHECKS[("o/a", A)] = (time.time(), "pending")
        self.assertEqual(freshness.lookup(row())[0], "current")
        pr.CHECKS.clear()

    def test_a_review_flagged_as_started_during_ci_is_current(self):
        done(ci_pending=True)
        self.assertEqual(freshness.info(row()), {"state": "current"})
        self.assertEqual(freshness.status_for({"fresh": freshness.info(PENDING)}), ("success", "Reviewed at this commit"))

    def test_the_dashboard_row_shows_the_current_review_while_ci_runs(self):
        done()
        tracked("o/a", 5, [finding("Null deref", severity="high")])
        pending = pr.with_freshness(PENDING)
        self.assertEqual((pending["fresh"], pending["waiting_findings"]), ({"state": "current"}, 0))


class BoardWhileCIRuns(BoardBase):
    def setUp(self):
        super().setUp()
        self.use(Hub())
        self.store("sonnet", [{}, {"title": "Second problem", "path": "b.py"}])
        self.review(SHA)
        self.post(SHA)

    def publish(self, checks=None):
        pr.PRS["data"] = [{"repo": "o/a", "number": 1, "sha": SHA, "checks": checks}]
        board.publish("o/a", 1)
        return self.body()

    def test_findings_of_the_reviewed_head_stay_open_while_ci_runs(self):
        body = self.publish("pending")
        self.assertIn("### Latest review (`abcdef1`): 2 open findings to fix", body)
        self.assertNotIn("Waiting for re-review", body)

    def test_a_clean_board_does_not_say_ready_while_ci_runs(self):
        self.store("sonnet", [])
        body = self.publish("pending")
        self.assertIn("### Latest review (`abcdef1`): Waiting for CI to finish\n", body)
        self.assertNotIn("Ready to merge", body)


class ReviewJobFlag(Base):
    def setUp(self):
        super().setUp()
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(self.tmp, ignore_errors=True))

    def review(self, ci):
        def fake_gh(path, accept=None):
            if accept and "diff" in accept:
                return b"diff --git a/a.py b/a.py\n+x"
            return json.dumps({"number": 1, "title": "T", "body": "B", "head": {"ref": "h"}, "base": {"ref": "main"}, "changed_files": 1, "additions": 1, "deletions": 0}).encode()
        pr.update_settings({"verify": False})
        with mock.patch.object(pr, "gh", fake_gh), mock.patch.object(pr, "ci_summary", lambda *a: ci), mock.patch.object(pr, "run_claude", lambda *a, **k: "Fine."), \
                mock.patch.object(pr, "checkout", lambda *a: self.tmp):
            pr.run_job("o/a", 1, A, "sonnet", "medium")
        return pr.load_review("o/a", 1, A, "sonnet")

    def test_a_review_started_while_ci_was_running_is_flagged(self):
        self.assertIs(self.review("build: in_progress\nlint: success")["ci_pending"], True)
        self.assertIs(self.review("build: queued")["ci_pending"], True)

    def test_a_review_started_after_ci_finished_is_not(self):
        for ci in ("build: success\nlint: failure", "(no CI results visible to this dashboard)", ""):
            self.assertIs(self.review(ci)["ci_pending"], False, ci)


class AutoReviewDuringCI(Base):
    def setUp(self):
        super().setUp()
        commands.install(pr)
        commands.RETRY.clear()
        self.addCleanup(commands.RETRY.clear)
        self.pulls = [{"repo": "o/a", "number": n, "title": "t", "author": "u", "draft": False, "url": "http://x", "sha": A, "branch": "b", "base": "main",
                       "updated": "2999-01-01T00:00:00Z", "labels": []} for n in (10, 11, 12)]
        for p in (mock.patch.object(pr, "live_prs", lambda force=True: self.pulls), mock.patch.object(pr, "configured", lambda: {"github": True, "claude": True}),
                  mock.patch.object(pr, "require_configured", lambda model=None: None)):
            p.start()
            self.addCleanup(p.stop)
        pr.update_settings({"auto_review": True})

    def queued(self):
        return [pr.JOBS.get_nowait()[1] for _ in range(pr.JOBS.qsize())]

    def review(self, number, **extra):
        pr.save_review("o/a", number, A, "sonnet", dict({"state": "done", "model": "sonnet", "finished": 1, "findings_listed": True}, **extra))

    def test_reviews_start_while_ci_runs(self):
        self.pulls = [dict(p, checks="pending") for p in self.pulls]
        self.assertEqual(commands.auto_cycle(), 3)
        self.assertEqual(sorted(self.queued()), [10, 11, 12])

    def test_a_review_done_while_ci_ran_is_not_repeated_when_ci_ends(self):
        self.review(10, ci_pending=True)
        self.review(11, ci_pending=False)
        self.review(12)
        self.assertEqual(commands.auto_cycle(), 0)
        self.pulls = [dict(p, checks="pending") for p in self.pulls]
        self.assertEqual(commands.auto_cycle(), 0)


if __name__ == "__main__":
    unittest.main()
