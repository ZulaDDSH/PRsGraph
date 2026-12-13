import json
import shutil
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from test_pr_review import Base  # sets REPOS before pr_review is imported
from test_pipeline import JobCase, SHA, item, draft_text
import commands
import findings as fd
import pr_review as pr
import progress
import reviewer

KEY = ("o/a", 1, SHA, "sonnet")
PRS = [{"repo": "o/a", "number": 1, "sha": SHA}]


class Crash(BaseException):
    pass


class Attempts(Base):
    def setUp(self):
        super().setUp()
        pr.RUNNING.clear()
        pr.QUEUE.clear()
        pr.CANCELLED.clear()
        self.addCleanup(pr.CANCELLED.clear)
        self.addCleanup(pr.RUNNING.clear)
        self.addCleanup(pr.QUEUE.clear)
        self.addCleanup(lambda: [pr.JOBS.get_nowait() for _ in range(pr.JOBS.qsize())])

    def test_a_cancel_names_one_attempt_so_a_retry_with_the_same_key_is_not_skipped(self):
        pr.queue_pr("o/a", 1, "sonnet", "low", PRS)
        old = pr.JOBS.get_nowait()
        self.assertEqual(pr.cancel_review("o/a", 1), 1)
        pr.queue_pr("o/a", 1, "sonnet", "low", PRS)
        new = pr.JOBS.get_nowait()
        self.assertNotEqual(old.attempt, new.attempt)
        with mock.patch.object(pr, "run_job") as run:
            pr.process_job(new)
            self.assertEqual(run.call_count, 1)
            pr.process_job(old)
            self.assertEqual(run.call_count, 1)
        self.assertEqual(pr.CANCELLED, set())

    def test_the_cancelled_attempt_leaves_the_retrys_queue_entry_alone(self):
        pr.queue_pr("o/a", 1, "sonnet", "low", PRS)
        old = pr.JOBS.get_nowait()
        pr.cancel_review("o/a", 1)
        pr.queue_pr("o/a", 1, "sonnet", "low", PRS)
        with mock.patch.object(pr, "run_job") as run:
            pr.process_job(old)
        run.assert_not_called()
        self.assertEqual(pr.RUNNING[KEY]["state"], "queued")
        self.assertEqual((pr.JOBS.qsize(), len(pr.QUEUE)), (1, 1))

    def test_a_job_without_an_attempt_id_is_still_cancelled_by_its_key(self):
        pr.RUNNING[KEY] = {"state": "queued"}
        pr.QUEUE.append(KEY)
        self.assertEqual(pr.cancel_review("o/a", 1), 1)
        with mock.patch.object(pr, "run_job") as run:
            pr.process_job(KEY + ("low",))
        run.assert_not_called()
        self.assertEqual(pr.CANCELLED, set())


class QueuePositions(Base):
    def setUp(self):
        super().setUp()
        commands.install(pr)
        for table in (pr.RUNNING, commands.RUN):
            table.clear()
            self.addCleanup(table.clear)
        pr.QUEUE.clear()
        self.addCleanup(pr.QUEUE.clear)
        self.addCleanup(lambda: [pr.JOBS.get_nowait() for _ in range(pr.JOBS.qsize())])

    def command(self, number):
        commands.RUN[("o/a", number, "c" * 40, "describe", "sonnet")] = {"state": "queued", "effort": "low", "seq": next(pr.SEQ)}

    def where(self):
        row = pr.entries({"repo": "o/a", "number": 1, "sha": SHA})[0]
        code, live = progress.route(f"repo=o/a&n=1&sha={SHA}&model=sonnet")
        return row["position"], row["queue_total"], live["position"], live["total"], [a["number"] for a in live["ahead"]]

    def test_a_command_queued_first_counts_ahead_of_the_review(self):
        self.command(7)
        pr.queue_pr("o/a", 1, "sonnet", "low", PRS)
        self.assertEqual(self.where(), (2, 2, 2, 2, [7]))

    def test_a_command_queued_after_the_review_does_not(self):
        pr.queue_pr("o/a", 1, "sonnet", "low", PRS)
        self.command(7)
        self.assertEqual(self.where(), (1, 2, 1, 2, []))

    def test_queued_reviews_fill_the_limit_the_commands_check(self):
        pr.QUEUE.extend(("o/a", n, "s", "sonnet") for n in range(100, 100 + pr.MAX_QUEUE))
        with mock.patch.object(pr, "open_prs", lambda force=False: [commands_pull()]), mock.patch.object(pr, "require_configured", lambda model=None: None):
            with self.assertRaises(pr.Busy):
                commands.handle_run(dict(repo="o/a", number=5, kind="describe", model="sonnet"))


def commands_pull():
    return {"repo": "o/a", "number": 5, "title": "t", "author": "u", "draft": False, "url": "http://x", "sha": SHA, "branch": "b", "base": "main",
            "updated": "2999-01-01T00:00:00Z", "labels": []}


class InterruptedFindingsWrite(JobCase):
    def store(self):
        return fd.load("o/a", 1, "oc_kimi")

    def crash_after_the_findings_write(self):
        with mock.patch.object(pr, "save_review", side_effect=Crash()), self.assertRaises(Crash):
            self.run_job(draft=draft_text([item()]))

    def test_a_crash_before_the_review_is_saved_leaves_the_findings_to_be_put_back(self):
        self.crash_after_the_findings_write()
        self.assertEqual(len(self.store()["findings"]), 1)
        self.assertTrue(reviewer.pending_path("o/a", 1, "oc_kimi").exists())
        reviewer.recover_all()
        self.assertEqual((self.store()["findings"], self.store()["rounds"]), ([], []))
        self.assertFalse(reviewer.pending_path("o/a", 1, "oc_kimi").exists())

    def test_a_crash_after_the_review_is_saved_keeps_the_findings(self):
        with mock.patch.object(reviewer, "settle_pending"):
            review = self.run_job(draft=draft_text([item()]))
        self.assertEqual(review["state"], "done")
        self.assertTrue(reviewer.pending_path("o/a", 1, "oc_kimi").exists())
        reviewer.recover_all()
        self.assertEqual(len(self.store()["findings"]), 1)
        self.assertFalse(reviewer.pending_path("o/a", 1, "oc_kimi").exists())

    def test_the_next_review_settles_an_interrupted_write_before_it_reads_the_findings(self):
        self.crash_after_the_findings_write()
        review = self.run_job(draft=draft_text([item()]))
        self.assertEqual(review["followup"], None)
        self.assertEqual(len(self.store()["findings"]), 1)
        self.assertFalse(reviewer.pending_path("o/a", 1, "oc_kimi").exists())

    def test_a_dismissal_made_while_the_review_is_being_saved_survives_the_rollback(self):
        self.run_job(draft=draft_text([item()]))
        fid = self.store()["findings"][0]["id"]
        dismissing = threading.Thread(target=fd.set_status, args=("o/a", 1, "oc_kimi", fid, "dismissed", "u"))

        def failing_save(*args, **kwargs):
            dismissing.start()
            dismissing.join(0.3)
            raise RuntimeError("disk full")
        with mock.patch.object(pr, "save_review", failing_save), self.assertRaises(RuntimeError):
            self.run_job(draft=draft_text([item()]))
        dismissing.join(5)
        self.assertEqual([f["status"] for f in self.store()["findings"]], ["dismissed"])

    def test_a_failed_findings_write_closes_its_journal_so_a_later_dismissal_is_not_rolled_back(self):
        self.run_job(draft=draft_text([item()]))
        fid = self.store()["findings"][0]["id"]
        real, calls = fd.save, []

        def failing_once(*args, **kwargs):
            calls.append(args)
            if len(calls) == 1:
                raise OSError("disk full")
            return real(*args, **kwargs)
        with mock.patch.object(fd, "save", failing_once), self.assertRaises(OSError):
            self.run_job(draft=draft_text([item()]))
        self.assertFalse(reviewer.pending_path("o/a", 1, "oc_kimi").exists())
        fd.set_status("o/a", 1, "oc_kimi", fid, "dismissed", "u")
        reviewer.recover_all()
        self.assertEqual([f["status"] for f in self.store()["findings"]], ["dismissed"])

    def test_a_finished_review_leaves_no_journal(self):
        self.run_job(draft=draft_text([item()]))
        self.assertFalse(reviewer.pending_path("o/a", 1, "oc_kimi").exists())


class CheckEvidence(JobCase):
    def test_a_check_without_a_checkout_says_it_read_only_the_diff(self):
        answer = json.dumps({"verdicts": [{"n": 1, "verdict": "confirmed"}]})
        review = self.run_job(draft=draft_text([item()]), answer=answer, work=False, settings={"check_min_severity": "low"})
        self.assertIn(reviewer.NO_CHECKOUT_NOTE, review["grade"]["summary"])
        self.assertIn(reviewer.NO_CHECKOUT_NOTE, review["text"])
        self.assertFalse(review["verified"])
        self.assertFalse(review["grade"]["checkout"])

    def test_a_check_with_a_checkout_does_not(self):
        answer = json.dumps({"verdicts": [{"n": 1, "verdict": "confirmed"}]})
        review = self.run_job(draft=draft_text([item()]), answer=answer, settings={"check_min_severity": "low"})
        self.assertNotIn(reviewer.NO_CHECKOUT_NOTE, review["text"])
        self.assertTrue(review["verified"])

    def two_entries(self):
        return ("**Fix first**: 2 issues.\n\n1. **Null deref when row is missing** in `src/a.py:3` [verified]\nThe row can be None.\n\n"
                "2. **Off by one in loop** in `src/a.py:2` [verified]\nThe loop skips the last item.\n" + draft_text([item(), item(line=2, title="Off by one in loop")])[len("Review.\n"):])

    def posted(self, review):
        return review["text"].split("### Second check")[0]

    def test_a_lenient_check_that_drops_a_finding_posts_a_review_that_no_longer_describes_it(self):
        answer = json.dumps({"verdicts": [{"n": 1, "verdict": "wrong", "reason": "row is checked"}, {"n": 2, "verdict": "confirmed"}]})
        review = self.run_job(draft=self.two_entries(), answer=answer, settings={"check_min_severity": "low", "check_strictness": "lenient"})
        body = self.posted(review)
        self.assertNotIn("Null deref", body)
        self.assertNotIn("The row can be None", body)
        self.assertIn("1. **Off by one in loop**", body)
        self.assertIn("[verified]", body)
        self.assertTrue(body.startswith("**Fix first**: 1 finding."))
        self.assertEqual([f["title"] for f in review["findings"]], ["Off by one in loop"])
        self.assertIn("**Wrong**: Null deref when row is missing", review["text"])
        self.assertNotIn("may still describe", review["text"])

    def test_a_lenient_check_that_drops_everything_says_no_issues(self):
        answer = json.dumps({"verdicts": [{"n": 1, "verdict": "wrong"}, {"n": 2, "verdict": "wrong"}]})
        review = self.run_job(draft=self.two_entries(), answer=answer, settings={"check_min_severity": "low", "check_strictness": "lenient"})
        self.assertTrue(self.posted(review).startswith("**No issues.**"))
        self.assertEqual(review["findings"], [])

    def test_a_lenient_check_that_keeps_everything_leaves_the_review_as_written(self):
        answer = json.dumps({"verdicts": [{"n": 1, "verdict": "confirmed"}, {"n": 2, "verdict": "unverified"}]})
        review = self.run_job(draft=self.two_entries(), answer=answer, settings={"check_min_severity": "low", "check_strictness": "lenient"})
        self.assertIn("1. **Null deref when row is missing** in `src/a.py:3` [verified]", review["text"])
        self.assertIn("**Fix first**: 2 issues.", review["text"])


class CheckoutDisk(Base):
    def setUp(self):
        super().setUp()
        self.root = pr.DATA / "checkouts"
        patcher = mock.patch.object(pr, "verify_checkout_storage")
        patcher.start()
        self.addCleanup(patcher.stop)

    def fake_git(self, size):
        def run(cmd, cwd, env, guard):
            if cmd[1] == "fetch":
                (Path(cwd) / "big.bin").write_bytes(b"x" * size)
                why = guard()
                if why:
                    raise RuntimeError(why)
            return mock.Mock(returncode=0, stdout=SHA + "\n", stderr="")
        return run

    def checkout(self, run):
        with mock.patch.object(pr, "run_limited", run), mock.patch.object(pr, "read_secret", lambda name: "tok" if name == "github-token" else ""):
            return pr.checkout("o/a", 3)

    def test_a_checkout_over_the_disk_limit_is_stopped_and_removed(self):
        with mock.patch.object(pr, "MAX_CHECKOUT_DISK", 100):
            self.assertIsNone(self.checkout(self.fake_git(500)))
        self.assertEqual(list(self.root.iterdir()), [])
        self.assertEqual(pr.ACTIVE_CHECKOUTS & set(self.root.iterdir()), set())

    def test_a_checkout_within_the_limits_is_kept(self):
        with mock.patch.object(pr, "MAX_CHECKOUT_DISK", 1000):
            dest = self.checkout(self.fake_git(500))
        self.assertIsNotNone(dest)
        shutil.rmtree(dest)

    def test_a_full_volume_stops_the_checkout(self):
        with mock.patch.object(pr.shutil, "disk_usage", lambda p: mock.Mock(free=10)):
            self.assertIsNone(self.checkout(self.fake_git(5)))
        self.assertEqual(list(self.root.iterdir()), [])

    def test_the_quota_over_all_checkouts_refuses_a_new_one_before_any_git_runs(self):
        other = self.root / "o__b-9-busy"
        other.mkdir(parents=True)
        (other / "f.bin").write_bytes(b"x" * 50)
        self.addCleanup(shutil.rmtree, other, True)
        run = mock.Mock()
        with mock.patch.object(pr, "CHECKOUT_QUOTA", 10):
            self.assertIsNone(self.checkout(run))
        run.assert_not_called()
        self.assertEqual(list(self.root.iterdir()), [other])

    def test_the_quota_stops_a_checkout_when_the_others_grow_past_it(self):
        other = self.root / "o__b-9-busy"
        other.mkdir(parents=True)
        self.addCleanup(shutil.rmtree, other, True)
        with mock.patch.object(pr, "CHECKOUT_QUOTA", 200):
            def run(cmd, cwd, env, guard):
                if cmd[1] == "fetch":
                    (other / "f.bin").write_bytes(b"x" * 300)
                    why = guard()
                    if why:
                        raise RuntimeError(why)
                return mock.Mock(returncode=0, stdout="", stderr="")
            self.assertIsNone(self.checkout(run))
        self.assertEqual(list(self.root.iterdir()), [other])

    def test_run_limited_kills_a_git_that_outgrows_its_folder(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        script = "open('big.bin', 'wb').write(b'x' * 300000); import time; time.sleep(60)"
        with mock.patch.object(pr, "CHECKOUT_POLL", 0.2):
            with self.assertRaises(RuntimeError) as caught:
                pr.run_limited([sys.executable, "-c", script], cwd=tmp, env=None, guard=lambda: "too big" if pr.tree_bytes(tmp) > 1000 else None)
        self.assertEqual(str(caught.exception), "too big")

    def test_run_limited_rejects_growth_from_a_process_that_exits_before_the_first_poll(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        script = "open('big.bin', 'wb').write(b'x' * 300000)"
        with mock.patch.object(pr, "CHECKOUT_POLL", 10):
            with self.assertRaisesRegex(RuntimeError, "too big"):
                pr.run_limited([sys.executable, "-c", script], cwd=tmp, env=None, guard=lambda: "too big" if pr.tree_bytes(tmp) > 1000 else None)

    def test_run_limited_checks_before_starting_a_process(self):
        with mock.patch.object(pr.subprocess, "Popen") as popen, self.assertRaisesRegex(RuntimeError, "full"):
            pr.run_limited(["git", "fetch"], cwd=None, env=None, guard=lambda: "full")
        popen.assert_not_called()

    def test_a_guard_error_terminates_the_running_process(self):
        process = mock.Mock()
        process.poll.return_value = None
        process.communicate.side_effect = [pr.subprocess.TimeoutExpired("git", 1), ("", "")]
        with mock.patch.object(pr.subprocess, "Popen", return_value=process), mock.patch.object(pr.progress, "kill_tree") as kill:
            with self.assertRaisesRegex(OSError, "disk read failed"):
                pr.run_limited(["git", "fetch"], cwd=None, env=None, guard=mock.Mock(side_effect=[None, OSError("disk read failed")]))
        kill.assert_called_once_with(process)

    def test_a_guard_error_kills_the_group_even_if_the_parent_has_exited(self):
        process = mock.Mock()
        process.poll.return_value = 0
        process.communicate.side_effect = [pr.subprocess.TimeoutExpired("git", 1), ("", "")]
        with mock.patch.object(pr.subprocess, "Popen", return_value=process), mock.patch.object(pr.progress, "kill_tree") as kill:
            with self.assertRaisesRegex(OSError, "disk read failed"):
                pr.run_limited(["git", "fetch"], cwd=None, env=None, guard=mock.Mock(side_effect=[None, OSError("disk read failed")]))
        kill.assert_called_once_with(process)

    def test_run_limited_reports_a_failing_git_like_subprocess_run(self):
        with self.assertRaises(pr.subprocess.CalledProcessError):
            pr.run_limited([sys.executable, "-c", "raise SystemExit(3)"], cwd=None, env=None, guard=lambda: None)
        out = pr.run_limited([sys.executable, "-c", "print('hi')"], cwd=None, env=None, guard=lambda: None)
        self.assertEqual(out.stdout.strip(), "hi")

    def test_parallel_checkouts_each_stay_under_their_own_limit(self):
        outs = []
        with mock.patch.object(pr, "run_limited", self.fake_git(500)), mock.patch.object(pr, "read_secret", lambda name: "tok" if name == "github-token" else ""), mock.patch.object(pr, "MAX_CHECKOUT_DISK", 1000):
            workers = [threading.Thread(target=lambda: outs.append(pr.checkout("o/a", 3))) for _ in range(3)]
            for t in workers:
                t.start()
            for t in workers:
                t.join()
        self.assertEqual(len([o for o in outs if o]), 3)
        for dest in outs:
            shutil.rmtree(dest, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
