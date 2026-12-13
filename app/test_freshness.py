import io
import json
import threading
import time
import unittest
import urllib.error
from unittest import mock

from test_pr_review import Base  # sets REPOS before pr_review is imported
import freshness
import gate
import pr_review as pr

OLD, NEW, NEWER = "a" * 40, "b" * 40, "c" * 40
ROW = {"repo": "o/a", "number": 5, "sha": NEW, "draft": False}


def review(finished, **kw):
    return dict({"state": "done", "model": "sonnet", "effort": "medium", "text": "t", "finished": finished, "title": "T"}, **kw)


class Info(Base):
    def setUp(self):
        super().setUp()
        freshness.COMPARE.clear()
        self.addCleanup(freshness.COMPARE.clear)
        self.calls = []

        def gh(path, accept=None):
            self.calls.append(path)
            return json.dumps({"ahead_by": 3, "status": "ahead", "files": [{}, {}]}).encode()

        patcher = mock.patch.object(pr, "gh", gh)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_never_current_and_stale(self):
        self.assertEqual(freshness.info(ROW), {"state": "never"})
        pr.save_review("o/a", 5, OLD, "sonnet", review(100))
        fresh = freshness.info(ROW)
        self.assertEqual((fresh["state"], fresh["commits"], fresh["files"], fresh["reviewed_sha"], fresh["rewritten"]), ("stale", 3, 2, OLD[:7], False))
        pr.save_review("o/a", 5, NEW, "opus", review(200, model="opus"))
        self.assertEqual(freshness.info(ROW), {"state": "current"})

    def test_a_superseded_review_does_not_count_for_its_commit(self):
        pr.save_review("o/a", 5, NEW, "sonnet", review(100, superseded=True))
        fresh = freshness.info(ROW)
        self.assertEqual((fresh["state"], fresh.get("reviewed_sha"), fresh["rewritten"], fresh.get("superseded")), ("stale", None, False, True))
        self.assertEqual(freshness.status_for({"fresh": fresh}), ("pending", "Needs a new review: the review of this commit was overtaken by newer findings"))
        pr.save_review("o/a", 5, OLD, "sonnet", review(90))
        fresh = freshness.info(ROW)
        self.assertEqual((fresh["state"], fresh["reviewed_sha"]), ("stale", OLD[:7]))
        pr.save_review("o/a", 5, NEWER, "sonnet", review(200, superseded=True))
        self.assertEqual(freshness.info(ROW)["reviewed_sha"], OLD[:7])

    def test_base_change_makes_same_head_stale(self):
        row = dict(ROW, base="main", base_sha=OLD)
        pr.save_review("o/a", 5, NEW, "sonnet", review(100, base="main", base_sha=OLD))
        self.assertEqual(freshness.info(row)["state"], "current")
        self.assertEqual(freshness.info(dict(row, base="release"))["state"], "stale")
        moved = freshness.info(dict(row, base="release"))
        self.assertEqual((moved["rewritten"], moved.get("base_changed"), moved.get("superseded")), (False, True, None))
        self.assertEqual(freshness.status_for({"fresh": moved}), ("pending", "Needs a new review: the base branch changed since the review of this commit"))
        self.assertEqual(freshness.info(dict(row, base_sha=NEWER))["state"], "stale")

    def test_failed_review_at_head_does_not_count_and_numbers_do_not_mix(self):
        pr.save_review("o/a", 5, NEW, "sonnet", {"state": "failed", "error": "x", "finished": 5})
        pr.save_review("o/a", 50, OLD, "sonnet", review(100))
        self.assertEqual(freshness.info(ROW), {"state": "never"})

    def test_compare_is_cached_and_rewritten_history_is_flagged(self):
        pr.save_review("o/a", 5, OLD, "sonnet", review(100))
        freshness.info(ROW)
        freshness.info(ROW)
        self.assertEqual(len(self.calls), 1)
        with mock.patch.object(pr, "gh", mock.Mock(side_effect=OSError("gone"))):
            freshness.COMPARE.clear()
            fresh = freshness.info(ROW)
        self.assertEqual((fresh["state"], fresh["rewritten"], fresh["commits"]), ("stale", False, None))
        with mock.patch.object(pr, "gh", return_value=json.dumps({"status": "diverged", "ahead_by": 2, "files": []}).encode()):
            self.assertTrue(freshness.info(ROW)["rewritten"])

    def test_unavailable_compares_are_not_cached_or_called_rewritten(self):
        pr.save_review("o/a", 5, OLD, "sonnet", review(100))
        for code in (404, 422):
            err = urllib.error.HTTPError("u", code, "unavailable", {}, io.BytesIO(b""))
            with mock.patch.object(pr, "gh", mock.Mock(side_effect=err)):
                self.assertFalse(freshness.info(ROW)["rewritten"])
            self.assertEqual(freshness.info(ROW)["commits"], 3)
            freshness.COMPARE.clear()

    def test_capped_file_comparison_reports_a_lower_bound(self):
        pr.save_review("o/a", 5, OLD, "sonnet", review(100))
        response = {"ahead_by": 2, "status": "ahead", "files": [{}] * 300}
        with mock.patch.object(pr, "gh", return_value=json.dumps(response).encode()):
            fresh = freshness.info(ROW)
        self.assertEqual((fresh["files"], fresh["files_partial"]), (300, True))

    def test_malformed_file_lists_are_unknown_and_retried_but_empty_list_is_cached(self):
        malformed = [{}, {"files": None}, {"files": {}}, {"files": "bad"}, {"files": [None]}, {"files": ["file.py"]}]
        for response in malformed:
            freshness.COMPARE.clear()
            responses = [json.dumps(dict(response, ahead_by=2, status="ahead")).encode(),
                         json.dumps({"ahead_by": 0, "status": "identical", "files": []}).encode()]
            with self.subTest(response=response), mock.patch.object(pr, "gh", side_effect=responses) as fetch:
                self.assertEqual(freshness.compare("o/a", OLD, NEW), freshness.GONE)
                self.assertEqual(freshness.COMPARE, {})
                self.assertEqual(freshness.compare("o/a", OLD, NEW)["files"], 0)
                self.assertEqual(freshness.compare("o/a", OLD, NEW)["files"], 0)
                self.assertEqual(fetch.call_count, 2)

    def test_status_text(self):
        self.assertEqual(freshness.status_for({"fresh": {"state": "current"}}), ("success", "Reviewed at this commit"))
        self.assertEqual(freshness.status_for({"fresh": {"state": "stale", "commits": 1}}), ("pending", "Needs a new review: 1 new commit since the last review"))
        self.assertIn("3 new commits", freshness.status_for({"fresh": {"state": "stale", "commits": 3}})[1])
        self.assertIn("branch changed", freshness.status_for({"fresh": {"state": "stale", "commits": None}})[1])
        self.assertEqual(freshness.status_for({"fresh": {"state": "never"}}), ("pending", "Not reviewed yet"))

    def test_drafts_only_get_the_ready_status(self):
        self.assertEqual([c for c, _, _ in gate.statuses_for(dict(ROW, draft=True, not_ready=[]))], [gate.STATUS])
        self.assertEqual([c for c, _, _ in gate.statuses_for(dict(ROW, not_ready=[], fresh={"state": "never"}))], [gate.STATUS, freshness.STATUS])


class Outdated(Base):
    def setUp(self):
        super().setUp()
        self.writes = []
        self.body = f"<!-- pr-review:A -->\n### Automated review (reviewer A)\n_Commit `{OLD[:7]}`_\n\nFix first"
        self.author = "bot"

        def gh(path, accept=None):
            if path.endswith("/user"):
                return b'{"login":"Bot"}'
            return json.dumps({"user": {"login": self.author}, "body": self.body}).encode()

        for name, value in (("gh", gh), ("gh_write", lambda m, path, payload: self.writes.append((m, path, payload)) or b"{}")):
            patcher = mock.patch.object(pr, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        pr.BOT.clear()
        self.addCleanup(pr.BOT.clear)
        freshness.MISSING.clear()
        self.addCleanup(freshness.MISSING.clear)
        pr.save_review("o/a", 5, OLD, "sonnet", review(100, posted={"url": "https://github.com/o/a/pull/5#issuecomment-77", "at": 1}))

    def test_old_comment_gets_a_note_once(self):
        freshness.mark_outdated(ROW)
        self.assertEqual((self.writes[0][0], self.writes[0][1]), ("PATCH", "/repos/o/a/issues/comments/77"))
        new = self.writes[0][2]["body"]
        self.assertIn(freshness.OUTDATED_NOTE, new)
        self.assertTrue(new.startswith("<!-- pr-review:A -->\n"))
        self.assertTrue(new.endswith("Fix first"))
        freshness.mark_outdated(ROW)
        self.assertEqual(len(self.writes), 1)
        self.assertTrue(pr.load_review("o/a", 5, OLD, "sonnet")["outdated"])

    def test_comment_already_replaced_by_a_newer_review_or_not_ours_is_left_alone(self):
        self.body = self.body.replace(OLD[:7], NEWER[:7])
        freshness.mark_outdated(ROW)
        self.assertEqual(self.writes, [])
        self.assertTrue(pr.load_review("o/a", 5, OLD, "sonnet")["outdated"])

    def test_deleted_comment_is_flagged_and_does_not_block_older_reviews(self):
        pr.save_review("o/a", 5, NEWER, "sonnet", review(150, posted={"url": "https://github.com/o/a/pull/5#issuecomment-99", "at": 1}))
        real = pr.gh
        err = urllib.error.HTTPError("u", 404, "Not Found", {}, io.BytesIO(b""))

        def gh(path, accept=None):
            if path.endswith("/99"):
                raise err
            return real(path, accept)

        with mock.patch.object(pr, "gh", gh):
            freshness.mark_outdated(ROW)
        self.assertFalse(pr.load_review("o/a", 5, NEWER, "sonnet").get("outdated"))
        self.assertEqual(self.writes[0][1], "/repos/o/a/issues/comments/77")
        self.body = self.body.replace(OLD[:7], NEWER[:7])
        with mock.patch("time.time", return_value=time.time() + freshness.MISSING_SECONDS):
            freshness.mark_outdated(ROW)
        self.assertTrue(pr.load_review("o/a", 5, NEWER, "sonnet")["outdated"])

    def test_a_missing_comment_is_asked_for_again_only_after_an_hour(self):
        gone = urllib.error.HTTPError("u", 404, "Not Found", {}, io.BytesIO(b""))
        with mock.patch.object(pr, "gh", side_effect=gone) as gh:
            for now, calls in ((100000, 1), (100001, 1), (103599, 1), (103600, 2), (103601, 2)):
                with mock.patch("time.time", return_value=now):
                    freshness.mark_outdated(ROW)
                self.assertEqual(gh.call_count, calls, now)
        self.assertFalse(pr.load_review("o/a", 5, OLD, "sonnet").get("outdated"))

    def test_the_remembered_missing_comments_stay_bounded(self):
        freshness.MISSING.update({f"old{n}": 0 for n in range(pr.CACHE_LIMIT)})
        gone = urllib.error.HTTPError("u", 404, "Not Found", {}, io.BytesIO(b""))
        with mock.patch.object(pr, "gh", side_effect=gone):
            freshness.mark_outdated(ROW)
        self.assertEqual(len(freshness.MISSING), pr.CACHE_LIMIT)
        self.assertNotIn("old0", freshness.MISSING)
        self.assertIn("/repos/o/a/issues/comments/77", freshness.MISSING)

    def test_another_error_is_not_remembered(self):
        failed = urllib.error.HTTPError("u", 502, "Bad Gateway", {}, io.BytesIO(b""))
        with mock.patch.object(pr, "gh", side_effect=failed) as gh:
            for _ in range(2):
                with self.assertRaises(urllib.error.HTTPError):
                    freshness.mark_outdated(ROW)
        self.assertEqual(gh.call_count, 2)

    def test_nothing_is_edited_while_a_review_of_the_pull_request_is_running(self):
        with pr.RUN_LOCK:
            pr.RUNNING[("o/a", 5, NEW, "opus")] = {"state": "running", "effort": "low"}
        self.addCleanup(pr.RUNNING.clear)
        freshness.mark_outdated(ROW)
        self.assertEqual(self.writes, [])
        self.assertFalse(pr.load_review("o/a", 5, OLD, "sonnet").get("outdated"))
        pr.RUNNING.clear()
        freshness.mark_outdated(ROW)
        self.assertEqual(len(self.writes), 1)

    def test_every_posted_heading_gets_the_note(self):
        import comment_format
        link = "https://github.com/o/a/pull/5#issuecomment-70"
        headings = {"first": None, "follow-up": {"followup": True, "since": "abcdef1", "url": link},
                    "linked review": {"followup": False, "since": "abcdef1", "url": link}, "edited in place": {"followup": True, "since": "abcdef1", "url": "", "replaced": True}}
        for name, context in headings.items():
            with self.subTest(name):
                self.writes.clear()
                pr.update_review("o/a", 5, OLD, "sonnet", outdated=False)
                self.body = comment_format.heading(OLD, "sonnet", context) + "Fix first"
                freshness.mark_outdated(ROW)
                self.assertEqual(len(self.writes), 1)
                new = self.writes[0][2]["body"]
                heading, _, rest = new.partition(freshness.OUTDATED_NOTE)
                self.assertTrue(heading.rstrip().endswith("_"), heading)
                self.assertTrue(rest.endswith("Fix first"))
                self.assertTrue(pr.load_review("o/a", 5, OLD, "sonnet")["outdated"])

    def test_a_comment_whose_heading_cannot_be_found_is_tried_again_not_marked_done(self):
        self.body = "<!-- pr-review:A -->\nEdited by hand, no heading"
        freshness.mark_outdated(ROW)
        self.assertEqual(self.writes, [])
        self.assertFalse(pr.load_review("o/a", 5, OLD, "sonnet").get("outdated"))
        self.body = f"<!-- pr-review:A -->\n### Automated review (reviewer A)\n_Commit `{OLD[:7]}`_\n\nFix first"
        freshness.mark_outdated(ROW)
        self.assertEqual(len(self.writes), 1)
        self.assertTrue(pr.load_review("o/a", 5, OLD, "sonnet")["outdated"])

    def test_replaced_same_head_posts_are_both_marked_outdated_once(self):
        archived_url = "https://github.com/o/a/pull/5#issuecomment-77"
        pr.save_review("o/a", 5, OLD, "sonnet", review(200, posted={"url": "https://github.com/o/a/pull/5#issuecomment-88", "at": 2}))
        freshness.mark_outdated(ROW)
        self.assertEqual({w[1] for w in self.writes}, {"/repos/o/a/issues/comments/77", "/repos/o/a/issues/comments/88"})
        archived = freshness.archived_before("o/a", 5, NEW)
        self.assertEqual((len(archived), archived[0][2]["posted"]["url"], archived[0][2].get("outdated")), (1, archived_url, True))
        freshness.mark_outdated(ROW)
        self.assertEqual(len(self.writes), 2)

    def test_replaced_attempts_sharing_a_comment_are_deduplicated(self):
        url = "https://github.com/o/a/pull/5#issuecomment-77"
        pr.save_review("o/a", 5, OLD, "sonnet", review(200, posted={"url": url, "at": 2}))
        freshness.mark_outdated(ROW)
        self.assertEqual(len(self.writes), 1)
        self.assertTrue(freshness.archived_before("o/a", 5, NEW)[0][2]["outdated"])

    def test_outdated_comment_update_serializes_with_posting(self):
        entered, release, posted = threading.Event(), threading.Event(), threading.Event()
        original = pr.gh
        def gh(path, accept=None):
            if path.endswith("/77"):
                entered.set()
                release.wait(10)
            return original(path, accept)
        def post():
            with pr.POST_LOCK:
                posted.set()
        with mock.patch.object(pr, "gh", gh):
            update = threading.Thread(target=lambda: freshness.mark_outdated(ROW))
            update.start()
            self.assertTrue(entered.wait(10))
            posting = threading.Thread(target=post)
            posting.start()
            self.assertFalse(posted.wait(0.1))
            release.set()
            update.join(10)
            posting.join(10)
        self.assertTrue(posted.is_set())
        self.assertEqual(len(self.writes), 1)

    def test_someone_elses_comment_is_never_edited(self):
        self.author = "eve"
        freshness.mark_outdated(ROW)
        self.assertEqual(self.writes, [])

    def test_unposted_reviews_and_the_current_commit_are_skipped(self):
        pr.save_review("o/a", 5, NEW, "sonnet", review(300, posted={"url": "https://github.com/o/a/pull/5#issuecomment-88", "at": 1}))
        pr.save_review("o/a", 6, OLD, "sonnet", review(100))
        freshness.mark_outdated(dict(ROW, number=6))
        freshness.mark_outdated(dict(ROW, sha=OLD, number=5))
        self.assertEqual(self.writes, [])


if __name__ == "__main__":
    unittest.main()
