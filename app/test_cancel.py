import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

from test_pr_review import Base  # sets REPOS before pr_review is imported
import pr_review as pr
import progress

REPO = sorted(pr.REPOS)[0]


class CancelReview(Base):
    def setUp(self):
        super().setUp()
        pr.RUNNING.clear()
        pr.QUEUE.clear()
        pr.CANCELLED.clear()

    def test_queued_review_is_dropped_and_skipped(self):
        key = (REPO, 5, "a" * 40, "opus")
        pr.RUNNING[key] = {"state": "queued"}
        pr.QUEUE.append(key)
        self.assertEqual(pr.cancel_review(REPO, 5), 1)
        self.assertNotIn(key, pr.RUNNING)
        self.assertNotIn(key, pr.QUEUE)
        with mock.patch.object(pr, "run_job") as run:
            pr.process_job((REPO, 5, "a" * 40, "opus", "high"))
        run.assert_not_called()
        self.assertNotIn(key, pr.CANCELLED)

    def test_other_pull_requests_and_models_are_untouched(self):
        pr.RUNNING[(REPO, 5, "a" * 40, "opus")] = {"state": "queued"}
        pr.RUNNING[(REPO, 6, "b" * 40, "opus")] = {"state": "queued"}
        self.assertEqual(pr.cancel_review(REPO, 5, "sonnet"), 0)
        self.assertEqual(pr.cancel_review(REPO, 5, "opus"), 1)
        self.assertIn((REPO, 6, "b" * 40, "opus"), pr.RUNNING)

    def test_running_review_is_killed_discarded_and_not_saved(self):
        started = threading.Event()

        def slow(*a, **k):
            trace = progress.current()
            proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
            with trace.lock:
                trace.procs.add(proc)
            started.set()
            proc.wait()
            raise RuntimeError("claude exited with -9")
        job = (REPO, 5, "a" * 40, "opus", "high")
        pr.RUNNING[job[:4]] = {"state": "queued"}
        with mock.patch.object(pr, "run_job", slow), mock.patch.object(pr, "save_review") as save, mock.patch.object(pr, "post_review") as post:
            t = threading.Thread(target=pr.process_job, args=(job,))
            t.start()
            self.assertTrue(started.wait(10))
            self.assertEqual(pr.cancel_review(REPO, 5), 1)
            t.join(20)
            self.assertFalse(t.is_alive())
        save.assert_not_called()
        post.assert_not_called()
        self.assertEqual(pr.RUNNING, {})

    def test_nothing_to_cancel(self):
        self.assertEqual(pr.cancel_review(REPO, 5), 0)

    def test_rate_limited_review_stays_visible_and_cancel_stops_its_timer(self):
        timers = []

        class FakeTimer:
            def __init__(self, delay, fn):
                self.delay, self.fn, self.daemon, self.started, self.cancelled = delay, fn, False, False, False
                timers.append(self)

            def start(self):
                self.started = True

            def cancel(self):
                self.cancelled = True

        job = pr.Job((REPO, 5, "a" * 40, "opus", "high"))
        job.attempt = object()
        key = tuple(job[:4])
        pr.RUNNING[key] = {"state": "queued", "effort": "high", "attempt": job.attempt}
        with mock.patch.object(pr.threading, "Timer", FakeTimer), \
                mock.patch.object(pr, "run_job", side_effect=pr.RateLimited("limited", time.time() + 3600)):
            pr.process_job(job)
        self.assertEqual(len(timers), 1)
        self.assertTrue(timers[0].started)
        self.assertIn(key, pr.RUNNING)
        self.assertEqual(pr.RUNNING[key]["state"], "queued")
        self.assertIs(pr.RUNNING[key]["timer"], timers[0])
        self.assertIs(pr.RUNNING[key]["attempt"], job.attempt)
        self.assertEqual(pr.status_of({"repo": REPO, "number": 5, "sha": "a" * 40})["state"], "queued")
        self.assertEqual(pr.cancel_review(REPO, 5), 1)
        self.assertTrue(timers[0].cancelled)
        self.assertNotIn(key, pr.RUNNING)
        timers[0].fn()
        self.assertNotIn(key, pr.RUNNING)
        self.assertNotIn(key, pr.QUEUE)
        self.assertTrue(pr.JOBS.empty())

    def test_rate_limited_review_requeues_when_timer_fires(self):
        timers = []

        class FakeTimer:
            def __init__(self, delay, fn):
                self.delay, self.fn, self.daemon = delay, fn, False
                timers.append(self)

            def start(self):
                pass

            def cancel(self):
                pass

        job = pr.Job((REPO, 5, "a" * 40, "opus", "high"))
        job.attempt = object()
        key = tuple(job[:4])
        pr.RUNNING[key] = {"state": "queued", "effort": "high", "attempt": job.attempt}
        with mock.patch.object(pr.threading, "Timer", FakeTimer), \
                mock.patch.object(pr, "run_job", side_effect=pr.RateLimited("limited", time.time() + 60)):
            pr.process_job(job)
        timers[0].fn()
        self.assertIn(key, pr.RUNNING)
        self.assertNotIn("timer", pr.RUNNING[key])
        self.assertIn(key, pr.QUEUE)
        self.assertIs(pr.JOBS.get_nowait(), job)


class CancelRoute(Base):
    def test_bad_requests_are_refused(self):
        for body in ({"repo": "x/y", "number": 1}, {"repo": REPO, "number": "1"}, {"repo": REPO, "number": True}, {"repo": REPO, "number": 1, "model": "nope"}):
            with self.assertRaises(ValueError):
                pr.handle_cancel(body)

    def test_route_is_registered_and_reports_count(self):
        self.assertIs(pr.POST_ROUTES["/review/api/cancel"], pr.handle_cancel)
        self.assertEqual(pr.handle_cancel({"repo": REPO, "number": 9}), (200, {"cancelled": 0}))


class CliKill(unittest.TestCase):
    def test_cancel_kills_a_running_cli(self):
        trace = progress.begin("opus", "high")
        try:
            threading.Timer(0.5, trace.cancel).start()
            t0 = time.time()
            progress.run_cli([sys.executable, "-c", "import time; time.sleep(60)"], "", 60, None, None)
            self.assertLess(time.time() - t0, 20)
            self.assertEqual(trace.procs, set())
        finally:
            progress.end()

    def spawn_with_child(self):
        tmp = tempfile.mkdtemp()
        pidfile = os.path.join(tmp, "child.pid")
        script = "; ".join(["import subprocess, sys, time", "c = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])",
                            "open(sys.argv[1], 'w').write(str(c.pid))", "time.sleep(60)"])
        self.addCleanup(lambda: shutil.rmtree(tmp, ignore_errors=True))
        self.addCleanup(lambda: self.reap(pidfile))
        return [sys.executable, "-c", script, pidfile], pidfile

    def child_pid(self, pidfile):
        for _ in range(100):
            if os.path.exists(pidfile) and os.path.getsize(pidfile):
                return int(open(pidfile).read())
            time.sleep(0.1)
        self.fail("the child did not start")

    def alive(self, pid):
        if os.name == "posix":
            try:
                os.kill(pid, 0)
            except OSError:
                return False
            return True
        return str(pid) in subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True).stdout

    def reap(self, pidfile):
        if os.path.exists(pidfile) and os.path.getsize(pidfile) and self.alive(int(open(pidfile).read())):
            pid = int(open(pidfile).read())
            subprocess.run(["kill", "-9", str(pid)] if os.name == "posix" else ["taskkill", "/F", "/PID", str(pid)], capture_output=True)

    def test_a_timeout_kills_the_children_that_hold_the_output_pipe(self):
        cmd, pidfile = self.spawn_with_child()
        t0 = time.time()
        with self.assertRaises(subprocess.TimeoutExpired):
            progress.run_cli(cmd, "", 2, None, None)
        self.assertLess(time.time() - t0, 20)
        pid = self.child_pid(pidfile)
        for _ in range(50):
            if not self.alive(pid):
                break
            time.sleep(0.1)
        self.assertFalse(self.alive(pid))

    def test_cancel_kills_the_children_too(self):
        cmd, pidfile = self.spawn_with_child()
        trace = progress.begin("opus", "high")
        try:
            threading.Thread(target=lambda: (self.child_pid(pidfile), trace.cancel()), daemon=True).start()
            t0 = time.time()
            progress.run_cli(cmd, "", 60, None, None)
            self.assertLess(time.time() - t0, 20)
        finally:
            progress.end()
        pid = self.child_pid(pidfile)
        for _ in range(50):
            if not self.alive(pid):
                break
            time.sleep(0.1)
        self.assertFalse(self.alive(pid))

    def test_reading_stops_after_a_grace_period_when_a_child_escaped_the_group(self):
        cmd, pidfile = self.spawn_with_child()
        with mock.patch.object(progress, "kill_tree", lambda proc: proc.kill()), mock.patch.object(progress, "STREAM_GRACE", 1):
            t0 = time.time()
            with self.assertRaises(subprocess.TimeoutExpired):
                progress.run_cli(cmd, "", 1, None, None)
            self.assertLess(time.time() - t0, 15)
        self.assertTrue(self.alive(self.child_pid(pidfile)))


if __name__ == "__main__":
    unittest.main()
