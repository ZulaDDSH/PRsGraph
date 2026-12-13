import json
import unittest
from unittest import mock

from test_pr_review import Base
import blocking as bl
import findings as fd
import learning as lr
import outcomes as oc
import ready as rd
import review_threads as rt
import pr_review as pr
import test_blocking
from test_blocking import FakeGitHub, comment
from test_learning import A, finding, tracked
from test_ready import done, row


class ExplanationSources(Base):
    run_cycle = test_blocking.Blocking.run_cycle

    def setUp(self):
        super().setUp()
        bl.PUBLISHED.clear()
        saved = dict(pr.BOT)
        pr.BOT.clear()
        self.addCleanup(lambda: (pr.BOT.clear(), pr.BOT.update(saved)))
        for patch in (mock.patch.object(pr, "REPOS", ["o/a"]),
                      mock.patch.object(pr, "configured", lambda: {"github": True, "claude": True, "opencode": False}),
                      mock.patch.object(pr, "enrich", lambda rows: rows), mock.patch.object(pr.findings, "settled", lambda f: isinstance(f.get("explained"), dict)),
                      mock.patch.object(pr.explaincheck, "soon", lambda *a: False)):
            patch.start()
            self.addCleanup(patch.stop)
        self.source = comment("kim", "A-F1: the caller already checks this")
        self.fake = FakeGitHub(issue=[self.source])
        tracked("o/a", 5, [finding("Unchecked input", severity="high")])
        bl.apply_replies("o/a", 5, ["sonnet"], [{"user": "kim", "body": self.source["body"], "url": self.source["html_url"]}])
        done()
        pr.update_settings({"comment_style": "separate"})

    def current(self):
        return fd.load("o/a", 5, "sonnet")["findings"][0]

    def reconcile(self):
        with mock.patch.object(pr, "gh", self.fake.gh):
            return bl.reconcile("o/a", 5)

    def test_unchanged_source_preserves_reason_and_history(self):
        before = self.current()
        self.assertTrue(self.reconcile())
        self.assertEqual(self.current(), before)

    def test_deleted_source_revokes_even_with_blocking_off(self):
        self.fake.issue.clear()
        self.run_cycle(self.fake)
        current = self.current()
        self.assertNotIn("explained", current)
        self.assertIn(self.source["html_url"], current["revoked"])
        self.assertEqual(current["history"][-1]["withdrawn_explanation"]["by"], "kim")
        self.assertEqual(rd.evaluate(row(), "none")["state"], "not_ready")

    def test_edit_revokes_without_automatically_accepting_new_text(self):
        self.source["body"] = "A-F1: actually this is unsafe after all"
        self.assertTrue(self.reconcile())
        bl.apply_replies("o/a", 5, ["sonnet"], [{"user": "kim", "body": self.source["body"], "url": self.source["html_url"]}])
        self.assertNotIn("explained", self.current())

    def test_failed_or_partial_read_preserves_reason_and_prevents_ready(self):
        before = self.current()
        for failure in (OSError("offline"), pr.Incomplete("partial")):
            with self.subTest(failure=failure), mock.patch.object(pr, "gh_pages", side_effect=failure):
                self.assertFalse(bl.reconcile("o/a", 5))
                result = rd.sync([row()])[0][1]
                self.assertEqual(result["state"], "not_ready")
                self.assertEqual(self.current(), before)

    def test_permission_failure_preserves_reason_and_prevents_ready(self):
        before = self.current()
        self.fake.perms["kim"] = OSError("permission unavailable")
        with mock.patch.object(pr, "gh", self.fake.gh):
            self.assertEqual(rd.evaluate(row(), "none")["state"], "not_ready")
        self.assertEqual(self.current(), before)

    def test_concurrent_replacement_is_not_revoked_by_old_read(self):
        replacement = {"by": "sam", "reason": "new local decision", "url": "https://github.com/o/a/pull/5#new", "at": 4}

        def replace(*args):
            store = fd.load("o/a", 5, "sonnet")
            store["findings"][0]["explained"] = replacement
            fd.save("o/a", 5, "sonnet", store)
            return []

        with mock.patch.object(bl, "comments", side_effect=replace):
            self.assertFalse(bl.reconcile("o/a", 5))
        self.assertEqual(self.current()["explained"], replacement)

    def test_reviewer_accepted_untagged_source_is_checked(self):
        self.source["body"] = "The caller already checks this without a tag"
        store = fd.load("o/a", 5, "sonnet")
        f = store["findings"][0]
        f.pop("explained")
        fd.accept(f, {"note": "accepted"}, {"user": "kim", "body": self.source["body"], "url": self.source["html_url"]}, A, 1)
        fd.save("o/a", 5, "sonnet", store)
        self.assertTrue(self.reconcile())
        self.assertIn("explained", self.current())
        self.source["body"] = "I withdraw my explanation"
        self.assertTrue(self.reconcile())
        self.assertNotIn("explained", self.current())

    def test_reviewer_accepted_tag_keeps_full_comment_provenance(self):
        store = fd.load("o/a", 5, "sonnet")
        f = store["findings"][0]
        f.pop("explained")
        reply = rt.tagged("sonnet", [{"user": "kim", "body": self.source["body"], "url": self.source["html_url"]}], {"F1": ["sonnet"]})["F1"][0]
        fd.accept(f, {"note": "accepted"}, reply, A, 1)
        fd.save("o/a", 5, "sonnet", store)
        self.assertTrue(self.reconcile())
        self.assertIn("explained", self.current())
        store = fd.load("o/a", 5, "sonnet")
        store["findings"][0]["explained"].pop("source")
        fd.save("o/a", 5, "sonnet", store)
        self.assertTrue(self.reconcile())
        self.assertIn("explained", self.current())

    def test_reviewer_cannot_reaccept_a_revoked_source(self):
        store = fd.load("o/a", 5, "sonnet")
        f = store["findings"][0]
        f["kind"], f["severity"] = "style", "low"
        fd.revoke(f)
        result = {"previous": [{"id": "F1", "status": "accepted", "note": "accepted"}], "new": []}
        reply = {"user": "kim", "body": self.source["body"], "url": self.source["html_url"]}
        fd.apply(store, result, A, "low", replies={"F1": [reply]})
        self.assertNotIn("explained", f)

    def test_readiness_rechecks_sources_after_waiting_for_sync_lock(self):
        original = rd.sync_locked

        def changed(*args, **kwargs):
            store = fd.load("o/a", 5, "sonnet")
            store["findings"][0]["explained"] = {"by": "sam", "reason": "new reason", "url": "new-url"}
            fd.save("o/a", 5, "sonnet", store)
            return original(*args, **kwargs)

        with mock.patch.object(pr, "gh", self.fake.gh), mock.patch.object(rd, "sync_locked", side_effect=changed):
            result = rd.sync([row()])[0][1]
        self.assertEqual(result["state"], "not_ready")
        self.assertIn("changed during verification", result["why"])

    def test_disabled_blocking_stays_off_on_source_read_failure(self):
        with mock.patch.object(bl, "comments", side_effect=OSError("offline")):
            self.assertEqual(bl.check(row(), None), ("success", "Merge block is switched off"))
            self.assertEqual(rd.evaluate(row(), "none")["state"], "not_ready")

    def test_blocking_rejects_replacement_after_reconciliation(self):
        original = bl.reconcile

        def changed(*args):
            verified = original(*args)
            store = fd.load("o/a", 5, "sonnet")
            store["findings"][0]["explained"] = {"by": "sam", "reason": "unchecked replacement", "url": "new-url"}
            fd.save("o/a", 5, "sonnet", store)
            return verified

        with mock.patch.object(pr, "gh", self.fake.gh), mock.patch.object(bl, "reconcile", side_effect=changed):
            self.assertEqual(bl.check(row(), "high")[0], "pending")
        self.assertEqual(self.current()["explained"]["url"], "new-url")

    def test_failed_revocation_save_replaces_previous_ready_success(self):
        with mock.patch.object(pr, "gh", self.fake.gh), mock.patch.object(pr, "gh_write", self.fake.gh_write):
            self.assertEqual(rd.sync([row()], post=True)[0][1]["state"], "ready")
            self.assertEqual(self.fake.posted[-1][1], "success")
            self.fake.issue.clear()
            with mock.patch.object(fd, "save", side_effect=OSError("disk full")):
                self.assertEqual(rd.sync([row()], post=True)[0][1]["state"], "not_ready")
                self.assertEqual(rd.evaluate(row(), "none")["state"], "not_ready")
                self.assertEqual(bl.check(row(), None), ("success", "Merge block is switched off"))
        self.assertEqual(self.fake.posted[-1][1], "pending")
        self.assertNotIn("o/a#5", rd.load_state()["marks"])
        self.assertIn("explained", self.current())

    def test_url_less_explanation_never_requires_a_remote_read(self):
        store = fd.load("o/a", 5, "sonnet")
        store["findings"][0]["explained"].pop("url")
        fd.save("o/a", 5, "sonnet", store)
        with mock.patch.object(bl, "comments", side_effect=AssertionError("unexpected remote read")):
            self.assertTrue(bl.reconcile("o/a", 5))
            self.assertEqual(rd.evaluate(row(), "none")["state"], "ready")

    def test_source_reads_are_outside_file_and_readiness_locks(self):
        def read(*args):
            self.assertFalse(pr.FILE_LOCK._is_owned())
            self.assertFalse(rd.LOCK.locked())
            self.assertFalse(rd.SYNC_LOCK.locked())
            return [{"user": "kim", "body": self.source["body"], "url": self.source["html_url"]}]

        with mock.patch.object(bl, "comments", side_effect=read):
            self.assertEqual(rd.sync([row()])[0][1]["state"], "ready")

    def test_close_out_does_not_learn_deleted_explanation(self):
        self.fake.issue.clear()
        original = self.fake.gh

        def gh(path, accept=None):
            self.assertFalse(pr.FILE_LOCK._is_owned())
            if path.endswith("/pulls/5"):
                return json.dumps({"state": "closed", "closed_at": "2026-11-20T00:00:00Z", "merged_at": "2026-11-20T00:00:00Z", "head": {"sha": A}}).encode()
            return original(path, accept)

        with mock.patch.object(pr, "gh", gh), mock.patch.object(lr, "record_signal") as record:
            oc.close_out("o/a", 5, ["sonnet"])
        self.assertEqual(record.call_args.args[4], "ignored")
        self.assertNotIn("explained", self.current())

    def test_close_out_retries_instead_of_learning_unverified_reason(self):
        def gh(path, accept=None):
            if path.endswith("/pulls/5"):
                return json.dumps({"state": "closed", "closed_at": "2026-11-20T00:00:00Z", "merged_at": "2026-11-20T00:00:00Z", "head": {"sha": A}}).encode()
            raise OSError("comments unavailable")

        with mock.patch.object(pr, "gh", gh), mock.patch.object(lr, "record_signal") as record:
            with self.assertRaises(RuntimeError):
                oc.close_out("o/a", 5, ["sonnet"])
        record.assert_not_called()
        self.assertFalse(fd.load("o/a", 5, "sonnet").get("closed"))
        self.assertIn("explained", self.current())

    def closed_gh(self, path, accept=None):
        self.assertFalse(pr.FILE_LOCK._is_owned())
        if path.endswith("/pulls/5"):
            return json.dumps({"state": "closed", "closed_at": "2026-11-20T00:00:00Z", "merged_at": "2026-11-20T00:00:00Z", "head": {"sha": A}}).encode()
        return self.fake.gh(path, accept)

    def completed(self):
        with mock.patch.object(pr, "gh", self.closed_gh):
            oc.close_out("o/a", 5, ["sonnet"])
        store = fd.load("o/a", 5, "sonnet")
        store["closed"]["explanations_checked"] = 0
        fd.save("o/a", 5, "sonnet", store)
        return store

    def sweep_closed(self):
        with mock.patch.object(pr, "gh", self.closed_gh), mock.patch.object(pr, "open_prs", return_value=[]):
            return oc.sweep()

    def signals(self):
        return [e["signal"] for item in lr.load()["items"] for e in item["evidence"]]

    def test_completed_close_out_retracts_deleted_source_evidence(self):
        before = self.completed()
        self.assertEqual(self.signals(), ["explained"])
        self.fake.issue.clear()
        self.assertEqual(self.sweep_closed(), 1)
        after = fd.load("o/a", 5, "sonnet")
        self.assertEqual(self.signals(), ["ignored"])
        self.assertEqual(after["findings"][0]["outcome"], before["findings"][0]["outcome"])
        for key in ("at", "head", "merged", "reactions"):
            self.assertEqual(after["closed"][key], before["closed"][key])
        self.assertNotIn("explanations_withdrawn", after["closed"])
        self.assertEqual(after["closed"]["signals"], "done")
        self.assertEqual(self.sweep_closed(), 0)

    def test_completed_source_retraction_retries_after_learning_write_failure(self):
        self.completed()
        self.fake.issue.clear()
        with mock.patch.object(lr, "undo_signals", side_effect=OSError("learning unavailable")):
            self.assertEqual(self.sweep_closed(), 0)
        store = fd.load("o/a", 5, "sonnet")
        self.assertEqual(store["closed"]["signals"], "pending")
        self.assertEqual(store["closed"]["explanations_withdrawn"], ["F1"])
        self.assertNotIn("explained", store["findings"][0])
        self.assertEqual(self.signals(), ["explained"])
        with mock.patch.object(bl, "comments", side_effect=AssertionError("withdrawal retry should use its journal")):
            self.assertEqual(self.sweep_closed(), 1)
        self.assertEqual(self.signals(), ["ignored"])

    def test_completed_unchanged_source_is_paced_without_relearning(self):
        self.completed()
        before = lr.load()
        self.assertEqual(self.sweep_closed(), 1)
        self.assertEqual(lr.load(), before)
        with mock.patch.object(bl, "comments", side_effect=AssertionError("already checked this interval")):
            self.assertEqual(self.sweep_closed(), 0)

    def test_retracted_changed_outcome_removes_explained_signal_without_ignored_vote(self):
        store = self.completed()
        store["findings"][0]["outcome"] = "changed"
        fd.save("o/a", 5, "sonnet", store)
        self.source["body"] = "I retract my explanation"
        self.assertEqual(self.sweep_closed(), 1)
        self.assertEqual(self.signals(), [])
        self.assertEqual(self.current()["outcome"], "changed")

    def test_failed_completed_checks_rotate_without_delaying_pending_learning(self):
        original = self.completed()
        for number in (6, 7):
            store = tracked("o/a", number, [finding("Other explained finding", severity="high")])
            store["findings"][0]["explained"] = dict(original["findings"][0]["explained"])
            store["closed"] = dict(original["closed"])
            if number == 7:
                store["closed"]["signals"] = "pending"
            fd.save("o/a", number, "sonnet", store)
        with mock.patch.object(oc, "EXPLANATION_CHECK_LIMIT", 1), mock.patch.object(oc, "close_out", side_effect=OSError("offline")) as close:
            self.assertEqual(self.sweep_closed(), 0)
            self.assertEqual([call.args[1] for call in close.call_args_list], [5, 7])
            close.reset_mock()
            self.assertEqual(self.sweep_closed(), 0)
            self.assertEqual([call.args[1] for call in close.call_args_list], [6, 7])


if __name__ == "__main__":
    unittest.main()
