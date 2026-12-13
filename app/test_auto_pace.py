import threading
import time
import unittest
from unittest import mock

from test_pr_review import Base  # sets REPOS before pr_review is imported
import commands
import pacing
import pr_review as pr
import webhook

A = "a" * 40


def pull(n, draft=False, size=None):
    row = {"repo": "o/a", "number": n, "title": "t", "author": "u", "draft": draft, "url": "http://x", "sha": A, "branch": "b", "base": "main",
           "updated": "2999-01-01T00:00:00Z", "labels": []}
    if size is not None:
        pr.DETAILS[("o/a", n, A)] = {"additions": size, "deletions": 0}
    return row


class AutoPace(Base):
    def setUp(self):
        super().setUp()
        commands.install(pr)
        pr.DETAILS.clear()
        self.addCleanup(pr.DETAILS.clear)
        self.pulls = []
        for p in (mock.patch.object(pr, "live_prs", lambda force=True: self.pulls), mock.patch.object(pr, "configured", lambda: {"github": True, "claude": True}),
                  mock.patch.object(pr, "require_configured", lambda model=None: None)):
            p.start()
            self.addCleanup(p.stop)
        pr.update_settings({"auto_review": True})

    def queued(self):
        return [pr.JOBS.get_nowait()[1] for _ in range(pr.JOBS.qsize())]

    def test_ready_pull_requests_go_before_drafts_and_small_before_large(self):
        self.pulls = [pull(1, size=900), pull(2, draft=True, size=1), pull(3, size=20), pull(4), pull(5, size=300)]
        self.assertEqual(commands.auto_cycle(), 5)
        self.assertEqual(self.queued(), [3, 5, 1, 4, 2])

    def test_a_reviewed_draft_is_looked_at_for_promotion_once_per_PROMOTE_EVERY_however_often_the_loop_wakes(self):
        pr.save_review("o/a", 9, A, "sonnet", {"state": "done", "model": "sonnet", "finished": 1})
        self.addCleanup(commands.PROMOTED_AT.clear)
        self.pulls = [pull(9, draft=True)]
        with mock.patch.object(commands, "promote_reviewed_draft") as promote:
            for _ in range(3):
                commands.auto_cycle()
            self.assertEqual(promote.call_count, 1)
            commands.PROMOTED_AT[("o/a", 9, A)] -= commands.PROMOTE_EVERY
            commands.auto_cycle()
            self.assertEqual(promote.call_count, 2)

    def test_a_head_pushed_after_the_first_look_waits_SETTLE_seconds_before_it_is_queued(self):
        self.addCleanup(commands.HEAD_SEEN.clear)
        self.addCleanup(commands.LOOKED.clear)
        self.addCleanup(setattr, commands, "SETTLE", commands.SETTLE)
        commands.SETTLE = 600
        commands.HEAD_SEEN.clear()
        commands.LOOKED.clear()
        self.pulls = [pull(1)]
        self.assertEqual(commands.auto_cycle(), 1, "heads present at the first look count as old")
        self.queued()
        pr.JOBS.queue.clear()
        self.pulls = [dict(pull(2), sha="b" * 40)]
        self.assertEqual(commands.auto_cycle(), 0, "a new head is held back")
        commands.HEAD_SEEN[("o/a", 2, "b" * 40)] -= 601
        self.assertEqual(commands.auto_cycle(), 1)

    def test_settled_uses_commit_pushed_time_when_known(self):
        import datetime
        self.addCleanup(commands.HEAD_SEEN.clear)
        self.addCleanup(commands.LOOKED.clear)
        self.addCleanup(pr.activity.HEADS.clear)
        self.addCleanup(setattr, commands, "SETTLE", commands.SETTLE)
        commands.SETTLE = 600
        commands.HEAD_SEEN.clear()
        commands.LOOKED.clear()
        pr.activity.HEADS.clear()
        now = time.time()
        iso = lambda offset: datetime.datetime.fromtimestamp(now + offset, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        fresh_sha, old_sha = "c" * 40, "d" * 40
        pr.activity.HEADS[("o/a", fresh_sha)] = {"pushed": iso(-300), "pushed_by": "u"}
        self.pulls = [dict(pull(10), sha=fresh_sha, checks="pending")]
        self.assertEqual(commands.auto_cycle(), 0, "a commit newer than SETTLE waits even on the first look")
        pr.activity.HEADS[("o/a", old_sha)] = {"pushed": iso(-605), "pushed_by": "u"}
        self.pulls = [dict(pull(11), sha=old_sha, checks="pending")]
        self.assertEqual(commands.auto_cycle(), 1, "a commit at least SETTLE seconds old queues immediately even while CI runs")
        self.assertEqual(self.queued(), [11])


class Wake(unittest.TestCase):
    def setUp(self):
        pacing.AUTO_WAKE.clear()
        self.addCleanup(pacing.AUTO_WAKE.clear)
        commands.install(pr)

    def test_idle_returns_when_woken_and_waits_the_full_time_otherwise(self):
        with mock.patch.object(commands, "AUTO_GAP", 0):
            pacing.wake()
            start = time.time()
            commands.idle(30)
            self.assertLess(time.time() - start, 5)
            self.assertFalse(pacing.AUTO_WAKE.is_set())
            start = time.time()
            commands.idle(0.2)
            self.assertGreaterEqual(time.time() - start, 0.19)

    def test_a_wake_during_the_wait_ends_it(self):
        with mock.patch.object(commands, "AUTO_GAP", 0):
            threading.Timer(0.1, pacing.wake).start()
            start = time.time()
            commands.idle(30)
            self.assertLess(time.time() - start, 5)

    def test_a_finished_review_a_webhook_and_start_up_wake_the_loop(self):
        pacing.force("o/a", 5)
        self.assertTrue(pacing.AUTO_WAKE.is_set())
        pacing.AUTO_WAKE.clear()
        with mock.patch.object(pr, "open_prs"), mock.patch.object(webhook, "PR", pr), mock.patch.object(pr.ready, "refresh"):
            webhook.LAST["refresh"] = 0.0
            webhook.refresh({("o/a", 5)})
        self.assertTrue(pacing.AUTO_WAKE.is_set())
        pacing.AUTO_WAKE.clear()
        with mock.patch.object(threading, "Thread"):
            commands.start_auto()
        self.assertTrue(pacing.AUTO_WAKE.is_set())

    def test_schedule_settle_timers_arms_replaces_and_queues_on_fire(self):
        import datetime
        commands.install(pr)
        pr.update_settings({"auto_review": True})
        self.addCleanup(commands.SETTLE_TIMERS.clear)
        self.addCleanup(pr.activity.HEADS.clear)
        self.addCleanup(pr.JOBS.queue.clear)
        self.addCleanup(setattr, commands, "SETTLE", commands.SETTLE)
        commands.SETTLE = 600
        now = time.time()
        iso = lambda offset: datetime.datetime.fromtimestamp(now + offset, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        sha1, sha2 = "e" * 40, "f" * 40
        pr.activity.HEADS[("o/a", sha1)] = {"pushed": iso(-100), "pushed_by": "u"}
        pr.activity.HEADS[("o/a", sha2)] = {"pushed": iso(-605), "pushed_by": "u"}
        row1 = dict(pull(42), sha=sha1)
        row2 = dict(pull(42), sha=sha2)
        with mock.patch.object(pr, "configured", lambda: {"github": True, "claude": True}):
            commands.schedule_settle_timers([row1])
            self.assertIn(("o/a", 42), commands.SETTLE_TIMERS)
            first_sha, first_timer = commands.SETTLE_TIMERS[("o/a", 42)]
            self.assertEqual(first_sha, sha1)
            first_timer.cancel()
            pr.activity.HEADS[("o/a", sha2)] = {"pushed": iso(-500), "pushed_by": "u"}
            commands.schedule_settle_timers([row2])
            second_sha, second_timer = commands.SETTLE_TIMERS[("o/a", 42)]
            self.assertEqual(second_sha, sha2)
            self.assertIsNot(first_timer, second_timer)
            second_timer.cancel()
            pr.activity.HEADS[("o/a", sha2)] = {"pushed": iso(-605), "pushed_by": "u"}
            with mock.patch.object(pr, "live_prs", lambda force=False: [row2]):
                commands._on_settle_timer("o/a", 42, sha2)
        self.assertEqual([pr.JOBS.get_nowait()[1] for _ in range(pr.JOBS.qsize())], [42])


if __name__ == "__main__":
    unittest.main()
