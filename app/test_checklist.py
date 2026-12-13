import json
import threading
import unittest
import urllib.error
from unittest import mock

from test_pr_review import Base, pull  # sets REPOS before pr_review is imported
import pr_review as pr
import checklist
import suggestions
import review_threads
import ready as rd
from test_ready import row, done

SAN = lambda t: t


def store(*items):
    return {"findings": [{"id": i, "title": t, "path": "a.py", "line": 3, "severity": "medium", "status": s} for i, t, s in items]}


class Boxes(unittest.TestCase):
    def test_only_resolved_findings_are_ticked_and_dismissed_ones_left_out(self):
        text = checklist.section(store(("F1", "Bug", "open"), ("F2", "Gone", "resolved"), ("F3", "Skip", "dismissed"), ("F4", "Half", "partial")), "opus", SAN)
        self.assertIn("- [ ] **B-F1** (medium) Bug", text)
        self.assertIn("- [x] **B-F2**", text)
        self.assertIn("- [ ] **B-F4**", text)
        self.assertNotIn("F3", text)

    def test_retick_follows_the_store_and_leaves_other_lines_alone(self):
        old = checklist.section(store(("F1", "Bug", "open"), ("F2", "Other", "open")), "opus", SAN) + "\n- [ ] **A-F1** another reviewer"
        new = checklist.retick(old, "opus", store(("F1", "Bug", "resolved"), ("F2", "Other", "open")))
        self.assertIn("- [x] **B-F1**", new)
        self.assertIn("- [ ] **B-F2**", new)
        self.assertIn("- [ ] **A-F1** another reviewer", new)
        self.assertEqual(checklist.retick(new, "opus", store(("F1", "Bug", "open"))), new.replace("- [x] **B-F1**", "- [ ] **B-F1**"))

    def test_inline_suggestions_carry_a_fixed_box(self):
        item = {"path": "a.py", "end_line": 3, "start_line": 3, "replacement": "x", "note": "n"}
        self.assertIn(suggestions.FIXED_OPEN, suggestions.review_comment(item, SAN)["body"])

    def test_every_prompt_tells_the_reviewer_to_read_all_comments(self):
        self.assertIn("Read every comment", checklist.READ_ALL)
        self.assertIn("see the fix in the code", checklist.READ_ALL)
        self.assertIn("include it as a numbered finding and in the findings JSON", checklist.READ_ALL)


class Sync(Base):
    def test_checklist_read_waits_for_newer_comment_body_under_post_lock(self):
        for edit in ("\nNew review content\n", "\n" + pr.freshness.OUTDATED_NOTE + "\n"):
            with self.subTest(edit=edit):
                body = [checklist.section(store(("F1", "Bug", "open")), "opus", SAN)]
                started, read = threading.Event(), threading.Event()
                results = []
                def comments(*args):
                    read.set()
                    return [{"id": 7, "body": body[0]}]
                def write(method, path, data):
                    body[0] = data["body"]
                    return b"{}"
                def run():
                    started.set()
                    results.append(checklist.sync("o/a", 5, "opus"))
                with mock.patch.object(checklist.review_comments, "own_comments", comments), \
                        mock.patch.object(checklist.findings, "load", return_value=store(("F1", "Bug", "resolved"))), \
                        mock.patch.object(pr, "gh_write", write):
                    with pr.POST_LOCK:
                        worker = threading.Thread(target=run)
                        worker.start()
                        self.assertTrue(started.wait(5))
                        self.assertFalse(read.wait(0.1))
                        body[0] += edit
                    worker.join(5)
                self.assertFalse(worker.is_alive())
                self.assertEqual(results, [True])
                self.assertIn(edit, body[0])
                self.assertIn("- [x] **B-F1**", body[0])

    def test_retry_and_finding_edit_acquire_post_lock_before_sync_lock(self):
        class Ordered:
            def __enter__(self):
                self_owned = pr.POST_LOCK._is_owned()
                if not self_owned:
                    raise AssertionError("sync lock acquired before post lock")
            def __exit__(self, *args):
                pass
        with mock.patch.object(checklist, "sync_lock", return_value=Ordered()):
            self.assertTrue(checklist.retry_one("o/a", 5, "opus"))
            with mock.patch.object(pr.learning, "set_finding_status", return_value=([], [], [])), \
                    mock.patch.object(pr, "load_settings", return_value={"comment_style": "legacy"}):
                self.assertEqual(pr.handle_finding({"repo": "o/a", "number": 5, "model": "opus", "status": "dismissed"})[0], 200)

    def test_sync_can_reenter_post_lock_used_by_post_review(self):
        with pr.POST_LOCK, mock.patch.object(checklist.review_comments, "own_comments", return_value=[]), \
                mock.patch.object(checklist.findings, "load", return_value=store()), \
                mock.patch.object(pr, "load_settings", return_value={"comment_style": "legacy"}):
            self.assertTrue(checklist.sync("o/a", 5, "opus"))

    def test_pending_reopen_retries_both_github_updates_after_failure(self):
        checklist.mark_pending("o/a", 5, "opus")
        path = checklist.pending_path("o/a", 5, "opus")
        with mock.patch.object(pr, "REPOS", ["o/a"]), mock.patch.object(checklist, "sync", side_effect=[False, True, True]) as sync, \
                mock.patch.object(review_threads, "reconcile", side_effect=[False, True]) as threads:
            checklist.retry_pending()
            self.assertTrue(path.exists())
            checklist.retry_pending()
            self.assertTrue(path.exists())
            checklist.retry_pending()
            self.assertFalse(path.exists())
        self.assertEqual(sync.call_count, 3)
        self.assertEqual(threads.call_count, 2)

    def test_pending_reopen_is_written_before_finding_changes(self):
        with mock.patch.object(pr, "REPOS", ["o/a"]), mock.patch.object(pr.learning, "set_finding_status", side_effect=RuntimeError("interrupted")):
            with self.assertRaises(RuntimeError):
                pr.handle_finding({"repo": "o/a", "number": 5, "model": "opus", "id": "F1", "status": "open"})
        self.assertTrue(checklist.pending_path("o/a", 5, "opus").exists())

    def test_removed_repository_keeps_pending_work_until_readded(self):
        checklist.mark_pending("o/a", 5, "opus")
        path = checklist.pending_path("o/a", 5, "opus")
        with mock.patch.object(pr, "REPOS", []), mock.patch.object(checklist, "sync") as sync:
            self.assertFalse(checklist.retry_one("o/a", 5, "opus"))
            sync.assert_not_called()
            self.assertTrue(path.exists())

    def test_sync_ticks_old_comments_once_a_finding_is_resolved(self):
        patched = []
        body = "<!-- pr-review:B -->\n### Automated review\n_Commit `aaaaaaa`_\n\n" + checklist.section(store(("F1", "Bug", "open")), "opus", SAN)
        with mock.patch.object(checklist.review_comments, "own_comments", lambda *a: [{"id": 7, "body": body, "sha": "aaaaaaa", "url": ""}]), \
                mock.patch.object(checklist.findings, "load", lambda *a: store(("F1", "Bug", "resolved"))), \
                mock.patch.object(pr, "gh_write", lambda m, p, d: patched.append((m, p, d["body"])) or b"{}"):
            self.assertTrue(checklist.sync("o/a", 5, "opus"))
            self.assertEqual(len(patched), 1)
            self.assertIn("- [x] **B-F1**", patched[0][2])

    def test_closing_a_thread_ticks_its_fixed_box(self):
        writes = []
        thread = {"id": 9, "closed": False, "kind": "review", "body": "note\n" + suggestions.FIXED_OPEN, "letter": "B", "sha": "a" * 12, "path": "a.py", "line": 3, "replies": []}
        fnd = {"id": "F1", "status": "resolved", "path": "a.py", "line": 3, "raised": "a" * 40, "history": [{"sha": "b" * 40, "note": ""}]}
        with mock.patch.object(review_threads.findings, "load", lambda *a: {"findings": [fnd]}), \
                mock.patch.object(review_threads, "threads", lambda *a: [thread]), mock.patch.object(review_threads, "node_ids", lambda *a: {}), \
                mock.patch.object(pr, "gh_write", lambda m, p, d: writes.append((m, p, d)) or b"{}"):
            review_threads.reconcile("o/a", 5, "opus")
        patch = [w for w in writes if w[0] == "PATCH"]
        self.assertEqual(len(patch), 1)
        self.assertIn(suggestions.FIXED_DONE, patch[0][2]["body"])


class StaleList(Base):
    def test_a_failing_listing_serves_the_last_good_rows_and_waits(self):
        calls = []

        def ok(path, accept=None):
            return json.dumps([pull(1)]).encode()

        def down(path, accept=None):
            calls.append(path)
            raise urllib.error.HTTPError(path, 403, "rate limit", {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "9999999999"}, None)
        with mock.patch.object(pr, "gh", ok):
            first = pr.open_prs(force=True)
        with mock.patch.object(pr, "gh", down):
            again = pr.open_prs(force=True)
            n = len(calls)
            pr.open_prs(force=True)
        self.assertEqual([dict(r, stale=None) for r in again], [dict(r, stale=None) for r in first])
        self.assertTrue(all(r.get("stale") for r in again))
        self.assertEqual(len(calls), n)  # backing off until the limit resets
        self.assertTrue(pr.repo_errors())
        with mock.patch.object(pr, "gh", down):
            self.assertEqual(pr.live_prs(), [])  # automation never acts on a stale listing

    def test_one_failing_repository_does_not_hold_back_the_others(self):
        def gh(path, accept=None):
            if path.startswith("/repos/o/b/"):
                raise urllib.error.HTTPError(path, 403, "rate limit", {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "9999999999"}, None)
            return json.dumps([pull(1)]).encode()
        with mock.patch.object(pr, "gh", gh):
            pr.open_prs(force=True)
            rows = pr.open_prs(force=True)
        self.assertEqual({r["repo"] for r in rows if not r.get("stale")}, {"o/a"})


class Legacy(Base):
    def test_reviews_without_the_listed_flag_are_queued_again_when_auto_review_is_on(self):
        pr.save_review("o/a", 5, "a" * 40, "sonnet", {"state": "done", "model": "sonnet", "finished": 1, "truncated": False})
        queued = []
        rd.TRIES.clear()
        result = rd.evaluate(row(), "none")
        self.assertTrue(result["legacy"])
        with mock.patch.object(pr, "load_settings", lambda: dict(pr.DEFAULTS, auto_review=True)), mock.patch.object(pr, "configured", lambda: {"github": True, "claude": True, "opencode": False}), \
                mock.patch.object(pr, "queue_pr", lambda *a: queued.append(a[:2]) or ("x", True)):
            self.assertEqual(rd.rereview([(row(), result)]), 1)
        self.assertEqual(queued, [("o/a", 5)])
        with mock.patch.object(pr, "load_settings", lambda: dict(pr.DEFAULTS, auto_review=False)):
            self.assertEqual(rd.rereview([(row(), result)]), 0)

    def test_a_fork_without_write_access_is_not_queued_again(self):
        pr.save_review("o/a", 5, "a" * 40, "sonnet", {"state": "done", "model": "sonnet", "finished": 1, "truncated": False})
        queued = []
        rd.TRIES.clear()
        fork = dict(row(), fork=True, author="stranger")
        with mock.patch.object(pr, "load_settings", lambda: dict(pr.DEFAULTS, auto_review=True)), mock.patch.object(pr, "configured", lambda: {"github": True, "claude": True, "opencode": False}), \
                mock.patch.object(pr, "queue_pr", lambda *a: queued.append(a[:2]) or ("x", True)), mock.patch("blocking.authorized", return_value=False):
            self.assertEqual(rd.rereview([(fork, rd.evaluate(fork, "none"))]), 0)
        self.assertEqual(queued, [])

    def test_a_review_that_tried_to_list_and_failed_is_not_queued_again(self):
        done(findings_listed=False)
        self.assertFalse(rd.evaluate(row(), "none").get("legacy"))


if __name__ == "__main__":
    unittest.main()


class LegacyModels(Base):
    def test_draft_legacy_review_is_requeued_with_its_original_model_after_ci(self):
        pr.save_review("o/a", 5, "a" * 40, "opus", {"state": "done", "model": "opus", "finished": 1, "truncated": False})
        draft = row(draft=True)
        queued = []
        rd.TRIES.clear()
        with mock.patch.object(pr, "load_settings", lambda: dict(pr.DEFAULTS, auto_review=True)), mock.patch.object(pr, "configured", lambda: {"github": True, "claude": True, "opencode": False}), \
                mock.patch.object(pr, "queue_pr", lambda r, n, m, e, rows: queued.append(m) or ("x", True)):
            self.assertEqual(rd.rereview([(draft, rd.evaluate(draft, "none"))]), 1)
            self.assertEqual(rd.rereview([(dict(draft, checks="unknown"), {})]), 0)
            with mock.patch.object(pr, "ci_running", return_value=True):
                self.assertEqual(rd.rereview([(draft, {})]), 0)
        self.assertEqual(queued, ["opus"])

    def test_each_legacy_model_is_queued_again_but_only_a_bounded_number_of_times(self):
        for m in ("sonnet", "opus"):
            pr.save_review("o/a", 5, "a" * 40, m, {"state": "done", "model": m, "finished": 1, "truncated": False})
        result = rd.evaluate(row(), "none")
        self.assertEqual(sorted(result["legacy_models"]), ["opus", "sonnet"])
        queued = []
        rd.TRIES.clear()
        with mock.patch.object(pr, "load_settings", lambda: dict(pr.DEFAULTS, auto_review=True)), mock.patch.object(pr, "configured", lambda: {"github": True, "claude": True, "opencode": False}), \
                mock.patch.object(pr, "queue_pr", lambda r, n, m, e, rows: queued.append(m) or ("x", True)):
            for _ in range(4):
                rd.rereview([(row(), result)])
        self.assertEqual(sorted(queued), ["opus", "opus", "sonnet", "sonnet"])  # two tries each, then it stops

    def test_a_model_that_is_not_configured_is_never_queued(self):
        pr.save_review("o/a", 5, "a" * 40, "opus", {"state": "done", "model": "opus", "finished": 1, "truncated": False})
        result = rd.evaluate(row(), "none")
        rd.TRIES.clear()
        with mock.patch.object(pr, "load_settings", lambda: dict(pr.DEFAULTS, auto_review=True)), mock.patch.object(pr, "configured", lambda: {"github": True, "claude": False, "opencode": True}), \
                mock.patch.object(pr, "queue_pr", lambda *a: self.fail("queued")):
            self.assertEqual(rd.rereview([(row(), result)]), 0)

    def test_a_model_that_was_removed_from_the_list_is_never_queued_and_the_default_model_is_not_used_for_it(self):
        pr.save_review("o/a", 5, "a" * 40, "oc_gone", {"state": "done", "model": "oc_gone", "finished": 1, "truncated": False})
        result = rd.evaluate(row(), "none")
        self.assertEqual(result["legacy_models"], ["oc_gone"])
        rd.TRIES.clear()
        with mock.patch.object(pr, "load_settings", lambda: dict(pr.DEFAULTS, auto_review=True)), mock.patch.object(pr, "configured", lambda: {"github": True, "claude": True, "opencode": True}), \
                mock.patch.object(pr, "queue_pr", lambda *a: self.fail("queued")):
            for _ in range(3):
                self.assertEqual(rd.rereview([(row(), result)]), 0)


class LegacyRetired(Base):
    def legacy(self, model, **extra):
        pr.save_review("o/a", 5, "a" * 40, model, dict({"state": "done", "model": model, "finished": 1, "truncated": False}, **extra))

    def test_a_legacy_review_by_a_removed_model_does_not_block_another_valid_review(self):
        self.legacy("oc_gone")
        done()
        result = rd.evaluate(row(), "none")
        self.assertEqual((result["state"], result["legacy"], result["legacy_retired"]), ("ready", False, ["oc_gone"]))

    def test_a_removed_model_is_not_a_review_on_its_own_and_is_never_queued(self):
        self.legacy("oc_gone")
        result = rd.evaluate(row(), "none")
        self.assertEqual(result["state"], "not_ready")
        self.assertIn("no longer configured", result["why"])
        rd.TRIES.clear()
        with mock.patch.object(pr, "load_settings", lambda: dict(pr.DEFAULTS, auto_review=True)), mock.patch.object(pr, "queue_pr", lambda *a: self.fail("queued")):
            self.assertEqual(rd.rereview([(row(), result)]), 0)

    def test_one_dismissal_stops_a_configured_models_legacy_review_blocking_or_being_queued(self):
        self.legacy("sonnet")
        result = rd.evaluate(row(), "none")
        self.assertEqual((result["state"], result["legacy"]), ("not_ready", True))
        with mock.patch.object(rd, "soon") as soon:
            code, out = rd.post_route({"repo": "o/a", "number": 5, "sha": "a" * 40, "model": "sonnet", "_user": "sam"})
        soon.assert_called_once_with("o/a", 5)
        self.assertEqual((code, out), (200, {"dismissed": True}))
        result = rd.evaluate(row(), "none")
        self.assertEqual((result["state"], result["legacy"], result["legacy_retired"]), ("ready", False, ["sonnet"]))
        rd.TRIES.clear()
        with mock.patch.object(pr, "load_settings", lambda: dict(pr.DEFAULTS, auto_review=True)), mock.patch.object(pr, "queue_pr", lambda *a: self.fail("queued")):
            self.assertEqual(rd.rereview([(row(), result)]), 0)

    def test_a_dismissal_leaves_other_legacy_reviews_and_open_findings_alone(self):
        self.legacy("sonnet")
        self.legacy("opus")
        with mock.patch.object(rd, "soon"):
            rd.dismiss_legacy("o/a", 5, "a" * 40, "sonnet", "sam")
        result = rd.evaluate(row(), "none")
        self.assertEqual((result["state"], result["legacy_retired"], result["legacy"]), ("not_ready", ["sonnet"], True))
        from test_learning import tracked, finding
        tracked("o/a", 5, [finding("Open bug")])
        with mock.patch.object(rd, "soon"):
            rd.dismiss_legacy("o/a", 5, "a" * 40, "opus", "sam")
        result = rd.evaluate(row(), "none")
        self.assertEqual(result["state"], "not_ready")
        self.assertIn("open finding", result["why"])

    def test_only_a_finished_legacy_review_can_be_dismissed(self):
        done()
        for model in ("sonnet", "opus"):
            with self.assertRaises(ValueError):
                rd.dismiss_legacy("o/a", 5, "a" * 40, model, "sam")
        for body in ({"repo": "x/y", "number": 5, "sha": "a" * 40, "model": "sonnet"}, {"repo": "o/a", "number": True, "sha": "a" * 40, "model": "sonnet"},
                     {"repo": "o/a", "number": 5, "sha": "../x", "model": "sonnet"}, {"repo": "o/a", "number": 5, "sha": "a" * 40, "model": 3}):
            with self.assertRaises(ValueError):
                rd.post_route(body)

    def test_a_new_review_by_the_model_replaces_the_dismissed_one(self):
        self.legacy("sonnet")
        with mock.patch.object(rd, "soon"):
            rd.dismiss_legacy("o/a", 5, "a" * 40, "sonnet", "sam")
        done()
        result = rd.evaluate(row(), "none")
        self.assertEqual((result["legacy_models"], result["legacy_retired"], result["state"]), ([], [], "ready"))

    def test_the_route_is_registered_and_the_row_carries_the_legacy_models(self):
        self.assertIn("/review/api/legacy-dismiss", pr.POST_ROUTES)
        self.legacy("sonnet")
        item = rd.item(row(), rd.evaluate(row(), "none"))
        self.assertEqual((item["legacy_models"], item["legacy_retired"]), (["sonnet"], []))


class BulkDismissal(Base):
    def setUp(self):
        super().setUp()
        patcher = mock.patch.object(pr, "open_prs", lambda force=False: [{"repo": "o/a", "number": n} for n in (1, 2, 3)])
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_other_and_closed_pull_requests_are_left_alone_and_the_returned_snapshot_is_current(self):
        from test_learning import tracked, finding
        import findings as fd
        tracked("o/a", 1, [finding("Missing null check", path="a.py"), finding("Missing null check", path="b.py")])
        tracked("o/a", 2, [finding("Missing null check")])
        merged = tracked("o/a", 3, [finding("Missing null check")])
        merged["closed"] = {"merged": True}
        fd.save("o/a", 3, "sonnet", merged)
        body = {"repo": "o/a", "number": 1, "model": "sonnet", "id": "F1"}
        with mock.patch.object(pr.ready, "soon", lambda *a: None):
            candidates = pr.handle_finding(dict(body, preview=True))[1]["candidates"]
            code, out = pr.handle_finding(dict(body, status="dismissed", similar=[{"model": c["model"], "id": c["id"]} for c in candidates], _user="sam"))
        self.assertEqual([(c["number"], c["id"]) for c in candidates], [(1, "F2")])
        self.assertEqual((out["also"], out["failed"]), (1, 0))
        self.assertEqual([f["status"] for f in out["findings"]], ["dismissed", "dismissed"])
        self.assertEqual([fd.load("o/a", n, "sonnet")["findings"][0]["status"] for n in (2, 3)], ["open", "open"])
