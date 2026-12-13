import json
import time
import unittest
from unittest import mock

from test_pr_review import Base  # sets REPOS before pr_review is imported
import commands
import history
import pr_review as pr

SHA = "a" * 40
NEW = "b" * 40
PULL = {"repo": "o/a", "number": 5, "title": "t", "author": "u", "draft": False, "url": "http://x", "sha": SHA, "branch": "b", "base": "main",
        "updated": "2999-01-01T00:00:00Z", "labels": []}
KEY = "repo=o/a&n=5&sha=" + SHA + "&kind={}&model=sonnet"


class Setup(Base):
    def setUp(self):
        super().setUp()
        commands.install(pr)
        commands.RUN.clear()
        commands.RETRY.clear()
        self.addCleanup(commands.RUN.clear)
        self.addCleanup(commands.RETRY.clear)
        for name, value in (("open_prs", lambda force=False: [PULL]), ("require_configured", lambda model=None: None),
                            ("configured", lambda: {"github": True, "claude": True}), ("live_prs", lambda force=True: [PULL])):
            patcher = mock.patch.object(pr, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def run_cmd(self, kind="ask", **kw):
        code, out = commands.handle_run(dict(repo="o/a", number=5, kind=kind, model="sonnet", **kw))
        return code, out, pr.JOBS.get_nowait()

    def finish(self, job, text="Answer.", fail=None, state="open", head=None):
        meta = {"number": 5, "title": "t", "state": state, "head": dict({"ref": "b"}, **({"sha": head} if head else {})), "base": {"ref": "main"}, "changed_files": 1,
                "additions": 1, "deletions": 0, "body": ""}
        gh = lambda path, accept=None: b"diff" if accept else json.dumps(meta).encode()
        claude = mock.Mock(side_effect=fail) if fail else mock.Mock(return_value=text)
        with mock.patch.object(pr, "gh", gh), mock.patch.object(pr, "checkout", lambda r, n, s=None: None), mock.patch.object(pr, "ci_summary", lambda r, s: "ci"), \
                mock.patch.object(pr, "run_claude", claude):
            pr.process_job(job)

    def saved(self):
        out = {}
        for item in history.scan():
            if item["type"] != "review":
                data = history.item_route("id=" + item["id"])[1]
                out[(data.get("question"), data["state"], item["replaced"])] = data.get("text")
        return out


class Kept(Setup):
    def test_two_questions_on_one_commit_with_one_model_are_both_kept(self):
        _, _, job = self.run_cmd(question="What does it change?")
        self.finish(job, "It adds x.")
        _, _, job = self.run_cmd(question="Is it safe?")
        self.finish(job, "Yes.")
        latest = commands.get_command(KEY.format("ask"))[1]
        self.assertEqual((latest["question"], latest["text"]), ("Is it safe?", "Yes."))
        self.assertEqual(self.saved(), {("What does it change?", "done", True): "It adds x.", ("Is it safe?", "done", False): "Yes."})

    def test_a_failed_rerun_keeps_the_last_unposted_answer_in_history(self):
        _, _, job = self.run_cmd("describe")
        self.finish(job, "Title: T\n\n### Summary\nGood answer.")
        _, _, job = self.run_cmd("describe")
        self.finish(job, fail=RuntimeError("provider timed out"))
        self.assertEqual(commands.get_command(KEY.format("describe"))[1]["state"], "failed")
        kept = {k: v for k, v in self.saved().items() if k[2]}
        self.assertEqual(list(kept.values()), ["Title: T\n\n### Summary\nGood answer."])

    def test_a_failure_followed_by_another_run_keeps_the_failure_outcome(self):
        _, _, job = self.run_cmd("describe")
        self.finish(job, fail=RuntimeError("first failure"))
        _, _, job = self.run_cmd("describe")
        self.finish(job, "Title: T\n\nOk.")
        self.assertEqual(sorted((k[1], k[2]) for k in self.saved()), [("done", False), ("failed", True)])

    def test_a_different_question_while_one_is_running_is_refused_not_dropped(self):
        _, out, job = self.run_cmd(question="First?")
        self.assertTrue(out["queued"])
        self.assertEqual(commands.handle_run(dict(repo="o/a", number=5, kind="ask", model="sonnet", question="First?"))[1]["queued"], False)
        with self.assertRaises(pr.Busy):
            commands.handle_run(dict(repo="o/a", number=5, kind="ask", model="sonnet", question="Second?"))
        self.assertEqual(pr.JOBS.qsize(), 0)
        self.finish(job, "One.")
        self.assertTrue(commands.handle_run(dict(repo="o/a", number=5, kind="ask", model="sonnet", question="Second?"))[1]["queued"])


class Closed(Setup):
    def test_a_command_queued_before_its_pull_request_closed_does_not_run_the_model(self):
        _, _, job = self.run_cmd("describe")
        claude = mock.Mock(return_value="never")
        with mock.patch.object(pr, "run_claude", claude):
            self.finish(job, state="closed")
        claude.assert_not_called()
        code, result = commands.get_command(KEY.format("describe"))
        self.assertEqual((code, result["state"], commands.RUN), (200, "skipped", {}))
        self.assertIn("closed", result["error"])


class Polling(Setup):
    def test_polling_the_commit_it_was_queued_for_follows_the_command_to_the_new_head(self):
        _, queued, job = self.run_cmd("describe")
        self.assertEqual(queued["sha"], SHA)
        seen = []

        def model(*a, **k):
            seen.append(commands.get_command(KEY.format("describe")))
            return "Title: T\n\nDone."
        self.finish(job, fail=model, head=NEW)
        self.assertEqual([(code, body["state"], body["sha"]) for code, body in seen], [(200, "running", NEW)])
        code, body = commands.get_command(KEY.format("describe"))
        self.assertEqual((code, body["state"], body["sha"], body["text"]), (200, "done", NEW, "Title: T\n\nDone."))
        self.assertEqual(commands.get_command(KEY.format("describe").replace(SHA, NEW))[1]["sha"], NEW)
        _, again, job = self.run_cmd("describe")
        self.assertEqual(commands.get_command(KEY.format("describe"))[1]["state"], "queued")
        self.assertEqual(commands.get_command(KEY.format("describe"))[1]["sha"], SHA)


class Description(Setup):
    def post(self, pulls):
        _, _, job = self.run_cmd("describe")
        self.finish(job, "Title: T\n\n### Summary\nNew.")
        writes, asked = [], iter(pulls)
        gh = lambda path, accept=None: json.dumps(next(asked)).encode()
        with mock.patch.object(pr, "gh", gh), mock.patch.object(pr, "gh_write", lambda m, p, b: writes.append((m, p, b)) or b'{"html_url":"http://c/1"}'):
            try:
                commands.handle_post(dict(repo="o/a", number=5, sha=SHA, kind="describe", model="sonnet", mode="description"))
                error = None
            except ValueError as exc:
                error = str(exc)
        return writes, error

    def test_a_description_for_an_older_commit_is_not_published(self):
        writes, error = self.post([{"state": "open", "body": "mine", "head": {"sha": NEW}}])
        self.assertEqual(writes, [])
        self.assertIn("new commits were pushed", error)

    def test_a_body_edited_between_the_read_and_the_write_is_not_overwritten(self):
        writes, error = self.post([{"state": "open", "body": "mine", "head": {"sha": SHA}}, {"state": "open", "body": "mine, edited", "head": {"sha": SHA}}])
        self.assertEqual(writes, [])
        self.assertIn("changed while the description was being posted", error)

    def test_an_unchanged_pull_request_is_updated(self):
        same = {"state": "open", "body": "mine", "head": {"sha": SHA}}
        writes, error = self.post([same, same])
        self.assertEqual((error, [w[0] for w in writes]), (None, ["PATCH"]))


class AutoReviews(Setup):
    def setUp(self):
        super().setUp()
        pr.update_settings({"auto_review": True})
        self.pull = dict(PULL, base_sha="c" * 40)
        patcher = mock.patch.object(pr, "live_prs", lambda force=True: [self.pull])
        patcher.start()
        self.addCleanup(patcher.stop)

    def failed(self, ago=3600, error="provider timed out"):
        pr.save_review("o/a", 5, SHA, "sonnet", {"state": "failed", "model": "sonnet", "error": error, "finished": time.time() - ago, "progress": None})

    def done(self):
        pr.save_review("o/a", 5, SHA, "sonnet", {"state": "done", "model": "sonnet", "text": "ok", "finished": time.time(), "posted": None, "post_error": None,
                                                "base": "main", "base_sha": "c" * 40})

    def test_failed_review_backoff_applies_even_without_base_metadata(self):
        self.failed(ago=10 ** 6)
        commands.RETRY[("review", "o/a", 5, SHA)] = (2, time.time())
        with mock.patch.object(pr.freshness, "stands") as stands:
            self.assertEqual(commands.auto_cycle(), 0)
        stands.assert_not_called()
        self.assertEqual(commands.RETRY[("review", "o/a", 5, SHA)][0], 2)

    def test_base_changes_do_not_reset_failed_head_retry_caps(self):
        self.failed(ago=10 ** 6)
        commands.RETRY[("review", "o/a", 5, SHA)] = (commands.RETRY_MAX, 0)
        for base, base_sha in (("main", "d" * 40), ("release", "e" * 40)):
            self.pull.update(base=base, base_sha=base_sha)
            self.assertEqual(commands.auto_cycle(), 0)
        self.assertEqual(pr.JOBS.qsize(), 0)

    def test_new_head_is_reviewed_after_old_head_exhausted_its_retries(self):
        self.failed(ago=10 ** 6)
        commands.RETRY[("review", "o/a", 5, SHA)] = (commands.RETRY_MAX, 0)
        self.pull["sha"] = NEW
        with mock.patch.object(commands, "settled", return_value=True):
            self.assertEqual(commands.auto_cycle(), 1)
            self.assertEqual(commands.auto_cycle(), 0)
        self.assertEqual(pr.JOBS.get_nowait()[:3], ("o/a", 5, NEW))
        self.assertNotIn(("review", "o/a", 5, NEW), commands.RETRY)

    def test_completed_review_still_needs_review_when_base_changes(self):
        self.done()
        self.pull["base_sha"] = "d" * 40
        self.assertEqual(commands.auto_cycle(), 1)
        self.assertEqual(commands.auto_cycle(), 0)

    def test_a_failed_review_is_retried_after_the_wait_and_then_left_alone_once_it_succeeds(self):
        self.failed(ago=30)
        self.assertEqual(commands.auto_cycle(), 0)
        self.failed(ago=3600)
        self.assertEqual(commands.auto_cycle(), 1)
        self.assertEqual(commands.auto_cycle(), 0)
        job = pr.JOBS.get_nowait()
        self.assertEqual(job[:3], ("o/a", 5, SHA))
        pr.RUNNING.clear()
        pr.QUEUE.clear()
        self.done()
        self.assertEqual(commands.auto_cycle(), 0)

    def superseded(self, model="sonnet", ago=3600, **extra):
        pr.save_review("o/a", 5, SHA, model, dict({"state": "done", "model": model, "text": "ok", "finished": time.time() - ago, "posted": None, "post_error": None,
                                                  "base": "main", "base_sha": "c" * 40, "findings_listed": True, "superseded": True}, **extra))

    def test_a_commit_with_only_a_superseded_review_is_reviewed_again(self):
        self.superseded()
        with mock.patch.object(commands, "settled", return_value=True):
            self.assertEqual(commands.auto_cycle(), 1)
            self.assertEqual(commands.auto_cycle(), 0)
        self.assertEqual(pr.JOBS.get_nowait()[:3], ("o/a", 5, SHA))

    def test_reviewing_a_superseded_commit_again_is_bounded(self):
        queued = 0
        with mock.patch.object(commands, "settled", return_value=True):
            for _ in range(commands.RETRY_MAX + 3):
                self.superseded(ago=10 ** 6)
                queued += commands.auto_cycle()
                pr.RUNNING.clear()
                pr.QUEUE.clear()
                key = ("review", "o/a", 5, SHA)
                if key in commands.RETRY:
                    commands.RETRY[key] = (commands.RETRY[key][0], 0)
        self.assertEqual(queued, commands.RETRY_MAX)

    def test_a_superseded_review_next_to_one_that_counts_is_left_alone(self):
        self.superseded(ago=10)
        pr.save_review("o/a", 5, SHA, "opus", {"state": "done", "model": "opus", "text": "ok", "finished": time.time() - 3600, "posted": None, "post_error": None,
                                               "base": "main", "base_sha": "c" * 40, "findings_listed": True})
        with mock.patch.object(commands, "settled", return_value=True):
            self.assertEqual(commands.auto_cycle(), 0)

    def test_a_draft_is_not_promoted_on_a_superseded_review(self):
        self.superseded(ago=0)
        self.pull["draft"] = True
        with mock.patch.object(commands, "promote_reviewed_draft") as promote:
            self.assertEqual(commands.auto_cycle(), 0)
        promote.assert_not_called()

    def test_retries_are_bounded_and_back_off(self):
        for attempt in range(commands.RETRY_MAX):
            self.failed(ago=10 ** 6)
            self.assertEqual(commands.auto_cycle(), 1, attempt)
            pr.JOBS.get_nowait()
            pr.RUNNING.clear()
            pr.QUEUE.clear()
            commands.RETRY[("review", "o/a", 5, SHA)] = (attempt + 1, time.time() - 10 ** 6)
        self.failed(ago=10 ** 6)
        self.assertEqual(commands.auto_cycle(), 0)

    def test_a_failure_that_would_repeat_is_not_retried(self):
        self.failed(error="This pull request is too big to review in 30 minutes: 2 of 9 parts done.")
        self.assertEqual(commands.auto_cycle(), 0)

    def test_a_failed_review_already_queued_is_not_queued_twice(self):
        self.failed()
        self.assertEqual(commands.auto_cycle(), 1)
        self.failed()
        self.assertEqual(commands.auto_cycle(), 0)
        self.assertEqual(pr.JOBS.qsize(), 1)

    def test_enabling_records_the_cutoff_so_a_pull_request_opened_before_the_first_cycle_is_seen(self):
        pr.update_settings({"auto_review": False})
        self.assertFalse((pr.DATA / "auto_since").exists())
        before = time.time()
        pr.update_settings({"auto_review": True})
        self.assertGreaterEqual(float((pr.DATA / "auto_since").read_text()), before)
        opened = dict(PULL, updated=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(before + 2)))
        with mock.patch.object(pr, "live_prs", lambda force=True: [opened]):
            self.assertEqual(commands.auto_cycle(), 1)

    def test_disable_and_enable_between_cycles_starts_a_new_interval(self):
        (pr.DATA / "auto_since").write_text("1.0")
        pr.update_settings({"auto_review": False})
        pr.update_settings({"auto_review": True})
        self.assertGreater(float((pr.DATA / "auto_since").read_text()), 1000.0)


class AutoBacklog(Setup):
    def test_a_damaged_legacy_cutoff_does_not_prevent_reviewing_existing_prs(self):
        old = dict(PULL, updated="2000-01-01T00:00:00Z")
        pr.update_settings({"auto_review": True})
        for junk in ("", "garbage", "nan", "inf", "-5", "0", str(time.time() + 10 ** 6)):
            (pr.DATA / "auto_since").write_text(junk)
            with mock.patch.object(pr, "live_prs", lambda force=True: [old]), mock.patch.object(pr, "queue_pr", return_value=(SHA, True)) as queue:
                self.assertEqual(commands.auto_cycle(), 1, junk)
                self.assertEqual(queue.call_count, 1)


class AutoPosts(Setup):
    def put(self, **fields):
        pr.save_review("o/a", 5, SHA, "sonnet", dict({"state": "done", "model": "sonnet", "text": "ok", "finished": time.time(), "posted": None,
                                                       "post_error": "GitHub is down"}, **fields))

    def test_a_failed_post_is_retried_without_running_the_model(self):
        self.put()
        post = mock.Mock(side_effect=[RuntimeError("still down"), "http://c/1"])
        with mock.patch.object(pr, "post_review", post), mock.patch.object(pr, "run_claude") as claude:
            self.assertEqual(commands.retry_posts(), 0)
            self.assertEqual(commands.retry_posts(), 0)
            self.assertEqual(post.call_count, 1)
            commands.RETRY[("post", "o/a", 5, SHA, "sonnet")] = (1, 0)
            self.assertEqual(commands.retry_posts(), 1)
        self.assertEqual(post.call_args[0], ("o/a", 5, SHA, "sonnet"))
        claude.assert_not_called()

    def test_posted_reviews_and_reviews_without_a_post_error_are_left_alone(self):
        self.put(posted={"url": "http://c/1"})
        with mock.patch.object(pr, "post_review") as post:
            self.assertEqual(commands.retry_posts(), 0)
            self.put(post_error=None)
            self.assertEqual(commands.retry_posts(), 0)
        post.assert_not_called()

    def test_retries_stop_after_the_limit_and_when_auto_post_is_off(self):
        self.put()
        with mock.patch.object(pr, "post_review", side_effect=RuntimeError("down")) as post:
            for attempt in range(commands.RETRY_MAX + 2):
                commands.retry_posts()
                commands.RETRY[("post", "o/a", 5, SHA, "sonnet")] = (min(attempt + 1, commands.RETRY_MAX), 0)
            self.assertEqual(post.call_count, commands.RETRY_MAX)
            commands.RETRY.clear()
            pr.update_settings({"auto_post": False})
            commands.retry_posts()
        self.assertEqual(post.call_count, commands.RETRY_MAX)


if __name__ == "__main__":
    unittest.main()
