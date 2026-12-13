import threading
import unittest
from unittest import mock

from test_pr_review import Base  # sets REPOS before pr_review is imported
import pacing
import pr_review as pr
import webhook


class WebhookRefresh(Base):
    def setUp(self):
        super().setUp()
        self.reset_webhook()
        self.addCleanup(self.reset_webhook)

    def reset_webhook(self):
        with webhook.LOCK:
            timer = webhook.TIMER["pending"]
            if timer is not None:
                timer.cancel()
                webhook.TIMER["pending"] = None
            webhook.PENDING.clear()
            webhook.LAST["refresh"] = 0.0

    def test_burst_webhooks_accumulate_pending_pairs_and_flush_once_after_gap(self):
        opened = []
        refreshed = []
        flushed = threading.Event()
        original_wake = pacing.wake

        def record_refresh(repo, number):
            refreshed.append((repo, number))

        def record_wake():
            original_wake()
            if len(opened) >= 2:
                flushed.set()

        with mock.patch.object(webhook, "PR", pr), \
                mock.patch.object(webhook, "REFRESH_GAP", 0.15), \
                mock.patch.object(pr, "open_prs", side_effect=lambda force=False: opened.append(force)), \
                mock.patch.object(pr.ready, "refresh", side_effect=record_refresh), \
                mock.patch.object(pacing, "wake", side_effect=record_wake):
            pacing.AUTO_WAKE.clear()
            webhook.refresh({("o/a", 5)})
            self.assertEqual(opened, [True])
            self.assertEqual(refreshed, [("o/a", 5)])
            self.assertTrue(pacing.AUTO_WAKE.is_set())

            pacing.AUTO_WAKE.clear()
            webhook.refresh({("o/a", 6)})
            with webhook.LOCK:
                first_timer = webhook.TIMER["pending"]
            self.assertIsNotNone(first_timer)
            self.assertTrue(first_timer.daemon)

            webhook.refresh({("o/a", 7), ("o/a", 6)})
            with webhook.LOCK:
                second_timer = webhook.TIMER["pending"]
                pending_now = set(webhook.PENDING)
            self.assertIs(second_timer, first_timer)
            self.assertEqual(pending_now, {("o/a", 6), ("o/a", 7)})
            self.assertEqual(opened, [True])

            self.assertTrue(flushed.wait(2.0))
            self.assertEqual(opened, [True, True])
            self.assertEqual(refreshed, [("o/a", 5), ("o/a", 6), ("o/a", 7)])
            self.assertTrue(pacing.AUTO_WAKE.is_set())
            with webhook.LOCK:
                self.assertEqual(webhook.PENDING, set())

    def test_status_webhook_ignores_own_pr_review_contexts_and_invalidates_stale_checks(self):
        rows = [{"repo": "o/a", "number": 42, "sha": "abc123"}]
        with mock.patch.object(webhook, "PR", pr):
            own_payload = {"repository": {"full_name": "o/a"}, "context": "pr-review/ready-to-merge", "sha": "abc123", "state": "pending"}
            self.assertEqual(webhook.targets("status", own_payload, rows), set())

            ci_payload = {"repository": {"full_name": "o/a"}, "context": "public-ci/native-ci", "sha": "abc123", "state": "success"}
            self.assertEqual(webhook.targets("status", ci_payload, rows), {("o/a", 42)})

            pr.PRS["data"] = rows
            pr.CHECKS[("o/a", "abc123")] = (1.0, "pending")
            seen_checks_at_refresh = []

            def fake_refresh(repo, number):
                seen_checks_at_refresh.append(pr.CHECKS.get((repo, "abc123")))

            with mock.patch.object(pr, "open_prs", return_value=rows), \
                    mock.patch.object(pr.ready, "refresh", side_effect=fake_refresh):
                webhook.refresh({("o/a", 42)})
            self.assertEqual(seen_checks_at_refresh, [None])

    def test_github_checkbox_tick_clears_awaiting_confirmation_and_unblocks_ready(self):
        import board
        import checklist
        import findings
        import ready
        store = {"findings": [
            {"id": "F4", "path": "a.py", "line": 10, "severity": "medium", "kind": "bug", "title": "Stuck finding", "status": "resolved", "raised": "abc123", "history": []},
            {"id": "F5", "path": "b.py", "line": 20, "severity": "high", "kind": "bug", "title": "Still open", "status": "open", "raised": "abc123", "history": []},
        ]}
        findings.save("o/a", 42, "sonnet", store)
        before = findings.load("o/a", 42, "sonnet")["findings"]
        self.assertTrue(ready.unfixed(before[0]))
        self.assertTrue(board.awaiting(before[0]))

        t4 = checklist.tag("sonnet", before[0])
        t5 = checklist.tag("sonnet", before[1])
        comment_body = (
            "<!-- pr-review:board -->\n"
            f"- [x] **{t4}** (medium) Stuck finding (`a.py:10`) _Awaiting confirmation._\n"
            f"- [ ] **{t5}** (high) Still open (`b.py:20`)\n"
        )
        with mock.patch.object(pr.ready, "soon") as mock_soon:
            confirmed = board.sync_github_ticks("o/a", 42, comment_body, "example-user", now=1000)
        self.assertEqual(confirmed, [t4])
        mock_soon.assert_called_once_with("o/a", 42)

        after = findings.load("o/a", 42, "sonnet")["findings"]
        self.assertTrue(board.ticked(after[0]))
        self.assertFalse(ready.unfixed(after[0]))
        self.assertFalse(board.awaiting(after[0]))
        self.assertEqual(after[0]["fixed"]["confirmed"], "example-user")
        self.assertTrue(ready.unfixed(after[1]))

    def test_edited_comment_ticks_only_count_on_the_board_from_a_writer(self):
        import hashlib
        import hmac
        import json
        import blocking

        def deliver(comment, sender="alice"):
            payload = {"action": "edited", "repository": {"full_name": "o/a"}, "issue": {"number": 42, "pull_request": {}},
                       "comment": comment, "sender": {"login": sender, "type": "User"}}
            raw = json.dumps(payload).encode()
            sig = "sha256=" + hmac.new(b"secret-12345", raw, hashlib.sha256).hexdigest()
            webhook.receive({"X-Hub-Signature-256": sig, "X-GitHub-Event": "issue_comment"}, raw, len(raw))

        board_body = "<!-- pr-review:board -->\n- [x] **S-F1** (high) x\n"
        with mock.patch.object(webhook, "PR", pr), mock.patch.object(webhook, "secret", return_value="secret-12345"), \
                mock.patch.object(webhook, "refresh"), mock.patch.object(pacing, "force"), \
                mock.patch.object(pr, "is_mine", side_effect=lambda login: login == "bot"), \
                mock.patch.object(blocking, "authorized", side_effect=lambda repo, login: login == "alice"), \
                mock.patch.object(pr.board, "sync_github_ticks") as sync:
            pr.PRS["data"] = [{"repo": "o/a", "number": 42, "sha": "abc"}]
            deliver({"body": "- [x] **S-F1** done", "user": {"login": "mallory"}}, sender="mallory")
            deliver({"body": "- [x] **S-F1** done", "user": {"login": "mallory"}}, sender="alice")
            deliver({"body": board_body, "user": {"login": "bot"}}, sender="mallory")
            sync.assert_not_called()
            deliver({"body": board_body, "user": {"login": "bot"}}, sender="alice")
            sync.assert_called_once_with("o/a", 42, board_body, "alice")

    def test_ci_webhooks_ignore_non_completed_and_skip_pr_list_reload(self):
        rows = [{"repo": "o/a", "number": 42, "sha": "abc123"}]
        with mock.patch.object(webhook, "PR", pr):
            for action in ("created", "queued", "in_progress", "requested"):
                cr = {"action": action, "repository": {"full_name": "o/a"}, "check_run": {"head_sha": "abc123", "pull_requests": [{"number": 42}]}}
                self.assertEqual(webhook.targets("check_run", cr, rows), set())
                cs = {"action": action, "repository": {"full_name": "o/a"}, "check_suite": {"head_sha": "abc123", "pull_requests": [{"number": 42}]}}
                self.assertEqual(webhook.targets("check_suite", cs, rows), set())

            done_cr = {"action": "completed", "repository": {"full_name": "o/a"}, "check_run": {"head_sha": "abc123", "pull_requests": [{"number": 42}]}}
            self.assertEqual(webhook.targets("check_run", done_cr, rows), {("o/a", 42)})

            pending_status = {"repository": {"full_name": "o/a"}, "context": "public-ci/native-ci", "sha": "abc123", "state": "pending"}
            self.assertEqual(webhook.targets("status", pending_status, rows), set())

            pr.PRS["data"] = rows
            opened = []
            refreshed = []
            with mock.patch.object(pr, "open_prs", side_effect=lambda force=False: opened.append(force)), \
                    mock.patch.object(pr.ready, "refresh", side_effect=lambda r, n: refreshed.append((r, n))):
                webhook.refresh({("o/a", 42)}, reload_prs=False)
            self.assertEqual(opened, [])
            self.assertEqual(refreshed, [("o/a", 42)])


if __name__ == "__main__":
    unittest.main()
