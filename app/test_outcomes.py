import json
import unittest
import urllib.error
from unittest import mock

from test_pr_review import Base  # sets REPOS before pr_review is imported
import pr_review as pr
from comment_format import slot_marker
import export as ex
import findings as fd
import learning as lr
import outcomes as oc
from test_learning import A, B, PATCH, finding, tracked

BOT = {"login": "bot"}


def fake_gh(merged=True, patch=PATCH, comments=(), compare=None, number=5, calls=None, closed_at="2026-11-20T00:00:00Z", head=B):
    def gh(path, accept=None):
        if calls is not None:
            calls.append(path)
        if path.endswith(f"/pulls/{number}"):
            return json.dumps({"state": "closed", "closed_at": closed_at, "merged_at": closed_at if merged else None, "head": {"sha": head}}).encode()
        if "/compare/" in path:
            if compare is not None:
                return json.dumps(compare).encode()
            return json.dumps({"files": [{"filename": "a.py", "patch": patch}]}).encode()
        if f"/issues/{number}/comments" in path:
            page = int(path.rsplit("page=", 1)[-1]) if "page=" in path else 1
            return json.dumps(list(comments)[(page - 1) * 100:page * 100]).encode()
        raise AssertionError(path)
    return gh


class Outcomes(Base):
    def due_closed(self, number=5, legacy=False):
        store = fd.load("o/a", number, "sonnet")
        store["closed"].update(explanations_checked=0, explanations_attempted=0)
        if legacy:
            store["closed"].pop("closed_at", None)
        fd.save("o/a", number, "sonnet", store)
        return store

    def test_missed_reopen_then_merge_replaces_abandoned_outcome(self):
        tracked("o/a", 5, [finding("Unchanged code", line=80)])
        self.close(merged=False)
        self.due_closed()
        self.assertEqual(self.sweep(merged=True, closed_at="2026-11-21T00:00:00Z"), 1)
        store = fd.load("o/a", 5, "sonnet")
        self.assertEqual((store["closed"]["merged"], store["findings"][0]["outcome"]), (True, "ignored"))
        self.assertEqual(lr.votes(lr.load()["items"][0]), 1)

    def test_same_head_reclose_and_legacy_close_are_recomputed_once(self):
        for legacy in (False, True):
            with self.subTest(legacy=legacy):
                tracked("o/a", 5, [finding("Abandoned", line=80)])
                self.close(merged=False)
                self.due_closed(legacy=legacy)
                stamp = "2026-11-20T00:00:00Z" if legacy else "2026-11-21T00:00:00Z"
                with mock.patch.object(lr, "undo_signals", wraps=lr.undo_signals) as undo:
                    self.assertEqual(self.sweep(merged=False, closed_at=stamp), 1)
                    undo.assert_called_once()
                    self.due_closed()
                    self.assertEqual(self.sweep(merged=False, closed_at=stamp), 1)
                    self.assertEqual(undo.call_count, 1)
                self.assertEqual(fd.load("o/a", 5, "sonnet")["closed"]["closed_at"], stamp)

    def test_failed_lifecycle_undo_keeps_old_marker_for_durable_retry(self):
        tracked("o/a", 5, [finding("Old signal", line=80)])
        self.close()
        before = fd.load("o/a", 5, "sonnet")
        with mock.patch.object(lr, "undo_signals", side_effect=OSError("disk full")), self.assertRaises(OSError):
            self.close(closed_at="2026-11-21T00:00:00Z", merged=False)
        self.assertEqual(fd.load("o/a", 5, "sonnet"), before)
        self.assertEqual(lr.votes(lr.load()["items"][0]), 1)
        self.close(closed_at="2026-11-21T00:00:00Z", merged=False)
        self.assertEqual(lr.load()["items"], [])
        self.assertEqual(fd.load("o/a", 5, "sonnet")["findings"][0]["outcome"], "abandoned")

    def test_failed_or_incomplete_metadata_preserves_closeout(self):
        tracked("o/a", 5, [finding("Old close", line=80)])
        self.close(merged=False)
        before = fd.load("o/a", 5, "sonnet")
        with self.assertRaises(RuntimeError):
            self.close(merged=False, closed_at=None)
        with mock.patch.object(pr, "gh", side_effect=OSError("offline")), self.assertRaises(OSError):
            oc.close_out("o/a", 5, ["sonnet"])
        self.assertEqual(fd.load("o/a", 5, "sonnet"), before)

    def test_malformed_merge_timestamps_preserve_previous_lifecycle(self):
        tracked("o/a", 5, [finding("Old close", line=80)])
        self.close(merged=False)
        before = fd.load("o/a", 5, "sonnet")
        for stamp in ("", "now", "2026-11-20", "2026-02-30T00:00:00Z", "2026-11-20T00:00:00+00:00", False, 123):
            meta = {"state": "closed", "closed_at": "2026-11-21T00:00:00Z", "merged_at": stamp, "head": {"sha": B}}
            with self.subTest(stamp=stamp), mock.patch.object(pr, "gh", return_value=json.dumps(meta).encode()), \
                    mock.patch.object(lr, "undo_signals") as undo, self.assertRaises(RuntimeError):
                oc.close_out("o/a", 5, ["sonnet"])
            undo.assert_not_called()
            self.assertEqual(fd.load("o/a", 5, "sonnet"), before)

    def test_reset_write_failure_retains_marker_and_retries_withdrawal_idempotently(self):
        tracked("o/a", 5, [finding("Old signal", line=80)])
        self.close()
        before = fd.load("o/a", 5, "sonnet")
        with mock.patch.object(fd, "save", side_effect=OSError("reset write failed")), self.assertRaises(OSError):
            self.close(closed_at="2026-11-21T00:00:00Z", merged=False)
        self.assertEqual(fd.load("o/a", 5, "sonnet"), before)
        self.assertEqual(lr.load()["items"], [])
        self.close(closed_at="2026-11-21T00:00:00Z", merged=False)
        self.assertEqual(lr.load()["items"], [])
        self.assertEqual(fd.load("o/a", 5, "sonnet")["closed"]["closed_at"], "2026-11-21T00:00:00Z")

    def test_concurrent_decision_during_metadata_read_is_not_reset(self):
        tracked("o/a", 5, [finding("Old close", line=80)])
        self.close(merged=False)
        fetch = fake_gh(closed_at="2026-11-21T00:00:00Z")
        def changed(path, accept=None):
            self.assertFalse(pr.FILE_LOCK._is_owned())
            store = fd.load("o/a", 5, "sonnet")
            store["findings"][0]["title"] = "Concurrent decision"
            fd.save("o/a", 5, "sonnet", store)
            return fetch(path, accept)
        with mock.patch.object(pr, "gh", changed), mock.patch.object(lr, "undo_signals") as undo, self.assertRaises(RuntimeError):
            oc.close_out("o/a", 5, ["sonnet"])
        undo.assert_not_called()
        self.assertEqual(fd.load("o/a", 5, "sonnet")["findings"][0]["title"], "Concurrent decision")

    def test_failed_unmerged_maintenance_rotates_at_existing_cap(self):
        tracked("o/a", 5, [finding("Old close")])
        self.close(merged=False)
        original = self.due_closed()
        for number in (6, 7):
            fd.save("o/a", number, "sonnet", original)
        with mock.patch.object(oc, "EXPLANATION_CHECK_LIMIT", 1), mock.patch.object(oc, "close_out", side_effect=OSError("offline")) as close:
            self.assertEqual(self.sweep(), 0)
            self.assertEqual(close.call_args.args[1], 5)
            self.assertEqual(self.sweep(), 0)
            self.assertEqual(close.call_args.args[1], 6)

    def setUp(self):
        super().setUp()
        patcher = mock.patch.object(pr, "bot_login", lambda: "bot")
        patcher.start()
        self.addCleanup(patcher.stop)
        self.writes, self.broken, self.live = [], {}, ""
        patcher = mock.patch.object(pr, "gh_write", self.write)
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher = mock.patch.object(oc, "ADVISORY_REPO", "o/tracker")
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher = mock.patch.object(oc, "ADVISORY_PROJECT", "PVT_test_board")
        patcher.start()
        self.addCleanup(patcher.stop)

    def write(self, method, path, payload, as_legacy=False, repo=None):
        self.writes.append((method, path, payload, repo))
        if path == "/graphql":
            if self.broken.get("project"):
                raise urllib.error.URLError("project down")
            return json.dumps({"data": {"addProjectV2ItemById": {"item": {"id": "PVTI_1"}}}}).encode()
        if self.broken.get("issue"):
            raise urllib.error.URLError("issues down")
        if method == "PATCH":
            self.live = payload["body"]
            return json.dumps({"number": 900}).encode()
        self.live = payload["body"]
        return json.dumps({"number": 900, "node_id": "I_900", "html_url": "https://github.com/t/r/issues/900"}).encode()

    def creates(self):
        return [w for w in self.writes if w[0] == "POST" and w[1] != "/graphql"]

    def updates(self):
        return [w for w in self.writes if w[0] == "PATCH"]

    def projects(self):
        return [w for w in self.writes if w[1] == "/graphql"]

    def low(self, *titles, number=5, **kw):
        return tracked("o/a", number, [finding(t, line=80, severity="low", **kw) for t in titles])

    def close(self, **kw):
        with mock.patch.object(pr, "gh", fake_gh(**kw)):
            oc.close_out("o/a", 5, ["sonnet"])

    def sweep(self, listed=(), repos=("o/a",), **kw):
        with mock.patch.object(pr, "gh", fake_gh(**kw)), mock.patch.object(pr, "open_prs", lambda force=False: list(listed)),                 mock.patch.object(pr, "REPOS", list(repos)), mock.patch.object(oc, "tracker_body", lambda number: self.live):
            return oc.sweep()

    def test_advisory_findings_go_into_one_tracker_issue_on_the_board(self):
        self.low("Rename the helper")
        self.assertEqual(self.sweep(), 1)
        (method, path, payload, repo), = self.creates()
        self.assertEqual((path, repo, payload["title"]), (f"/repos/{oc.ADVISORY_REPO}/issues", oc.ADVISORY_REPO, oc.TRACKER_TITLE))
        for part in ("o/a#5", "F1", "a.py:80", "Rename the helper", "- [ ]"):
            self.assertIn(part, payload["body"])
        (_, _, query, _), = self.projects()
        self.assertEqual(query["variables"], {"project": oc.ADVISORY_PROJECT, "content": "I_900"})
        self.sweep()
        self.assertEqual((len(self.creates()), len(self.updates()), len(self.projects())), (1, 0, 1), "nothing changed, nothing written")

    def test_a_later_merge_updates_the_same_issue_and_keeps_ticked_items(self):
        self.low("First note")
        self.sweep()
        self.live = self.live.replace("- [ ]", "- [x]", 1)
        self.low("Second note", number=6)
        self.sweep(number=6)
        (_, path, payload, _), = self.updates()
        self.assertEqual((len(self.creates()), path), (1, f"/repos/{oc.ADVISORY_REPO}/issues/900"))
        self.assertIn("- [x] F1 ", payload["body"].split("### o/a#5")[1], "the ticked item of #5 stays ticked")
        self.assertIn("Second note", payload["body"])
        self.assertEqual(payload["body"].count("- [x]"), 1)

    def test_docs_findings_and_lows_are_listed_but_not_blocking_ones(self):
        store = tracked("o/a", 5, [finding("Medium", line=80, severity="medium"), finding("High", line=80, severity="high"), finding("Dismissed", line=80, severity="low"),
                                   finding("Fixed", line=80, severity="low"), dict(finding("Security", line=80, severity="low"), kind="security"),
                                   finding("Held", line=80, severity="low"), finding("Kept", line=80, severity="low"),
                                   dict(finding("Doc drift", line=80, severity="medium"), kind="docs")])
        store["findings"][3]["status"] = "resolved"
        store["findings"][5]["status"] = "held"
        fd.save("o/a", 5, "sonnet", store)
        fd.set_status("o/a", 5, "sonnet", "F3", "dismissed", "sam")
        self.sweep()
        body = self.creates()[0][2]["body"]
        self.assertEqual([t for t in ("Medium", "High", "Dismissed", "Fixed", "Security", "Held", "Kept", "Doc drift") if f") {t} — " in body],
                         ["Kept", "Doc drift"])

    def test_a_low_finding_another_reviewer_raised_first_is_listed_once(self):
        self.low("Missing null check in user lookup")
        store, _ = fd.apply({"findings": [], "rounds": [], "next": 1}, {"previous": [], "new": [finding("Null check missing on lookup", line=80, severity="low")]}, A, "low", now=5)
        fd.save("o/a", 5, "opus", store)
        self.sweep()
        self.assertEqual(self.creates()[0][2]["body"].count("- [ ]"), 1)

    def test_a_pull_request_closed_without_merging_lists_nothing(self):
        self.low("Never shipped")
        self.sweep(merged=False)
        self.assertEqual(self.writes, [])

    def test_a_github_failure_never_stops_the_close_out_and_is_retried(self):
        self.low("Flaky GitHub")
        self.broken["issue"] = True
        self.assertEqual(self.sweep(), 1)
        self.assertEqual(fd.load("o/a", 5, "sonnet")["closed"]["signals"], "done")
        self.broken["issue"] = False
        self.sweep()
        self.assertEqual((len(self.creates()), len(self.projects())), (2, 1))
        self.broken["project"] = True
        self.low("Later", number=6)
        self.sweep(number=6)
        self.assertEqual(len(self.creates()), 2, "the tracker is never created twice")

    def test_an_empty_project_switches_the_feature_off(self):
        self.low("Off")
        with mock.patch.object(oc, "ADVISORY_PROJECT", ""):
            self.sweep()
        self.assertEqual(self.writes, [])

    def test_an_empty_repository_switches_the_feature_off(self):
        self.low("Off")
        with mock.patch.object(oc, "ADVISORY_REPO", ""):
            self.sweep()
        self.assertEqual(self.writes, [])

    def test_findings_of_another_owners_repository_are_never_copied_into_the_tracker(self):
        self.low("Private to another audience")
        with mock.patch.object(oc, "ADVISORY_REPO", "other-org/tracker"):
            self.sweep()
        self.assertEqual(self.writes, [])
        with mock.patch.object(oc, "ADVISORY_REPO", "O/tracker"):
            self.sweep()
        self.assertIn("Private to another audience", self.creates()[0][2]["body"], "the owner is compared without case")

    def test_a_tracker_left_with_only_another_owners_findings_is_rewritten_without_them(self):
        record = {"items": {"x/a#1:sonnet:F1": {"repo": "x/a", "number": 1, "model": "sonnet", "id": "F1", "title": "Foreign note"}},
                  "tracker": {"number": 900, "node_id": "I_900", "digest": "old", "project": oc.ADVISORY_PROJECT, "repo": "o/tracker"}}
        with mock.patch.object(oc, "tracker_body", lambda number: "- [ ] Foreign note"):
            oc.sync_tracker(record)
            oc.sync_tracker(record)
        (update,) = self.updates()
        self.assertNotIn("Foreign note", update[2]["body"])
        self.assertEqual(self.creates() + self.projects(), [])

    def test_a_changed_project_gets_the_tracker_issue_once(self):
        self.low("First note")
        self.sweep()
        with mock.patch.object(oc, "ADVISORY_PROJECT", "PVT_new"):
            self.sweep()
            self.sweep()
        self.assertEqual([w[2]["variables"]["project"] for w in self.projects()], [oc.ADVISORY_PROJECT, "PVT_new"])
        self.assertEqual(len(self.creates()), 1)

    def test_a_changed_tracker_repository_gets_its_own_issue(self):
        self.low("First note")
        self.sweep()
        self.low("Second note", number=6)
        with mock.patch.object(oc, "ADVISORY_REPO", "o/elsewhere"):
            self.sweep(number=6)
        self.assertEqual([w[1] for w in self.creates()], ["/repos/o/tracker/issues", "/repos/o/elsewhere/issues"])
        self.assertEqual(self.updates(), [], "an issue number of the old repository is never patched in the new one")

    def test_a_failed_signal_write_is_finished_by_the_next_sweep_without_double_votes(self):
        tracked("o/a", 5, [finding("Left alone", line=80)])
        with mock.patch.object(lr, "record_signal", side_effect=RuntimeError("disk full")):
            with self.assertRaises(RuntimeError):
                self.close()
        stored = fd.load("o/a", 5, "sonnet")
        self.assertEqual((stored["closed"]["signals"], stored["findings"][0]["outcome"]), ("pending", "ignored"))
        self.assertEqual(lr.load()["items"], [])
        self.assertEqual(self.sweep(), 1)
        self.assertEqual(fd.load("o/a", 5, "sonnet")["closed"]["signals"], "done")
        item = lr.load()["items"][0]
        self.assertEqual((len(item["evidence"]), lr.votes(item)), (1, 1))
        self.assertEqual(self.sweep(), 0)
        self.assertEqual(lr.votes(lr.load()["items"][0]), 1)

    def test_a_repeated_signal_write_never_adds_a_vote(self):
        tracked("o/a", 5, [finding("Left alone", line=80)])
        self.close()
        store = fd.load("o/a", 5, "sonnet")
        store["closed"]["signals"] = "pending"
        fd.save("o/a", 5, "sonnet", store)
        self.close()
        self.assertEqual(lr.votes(lr.load()["items"][0]), 1)

    def test_a_renamed_file_with_an_edit_is_changed_not_ignored(self):
        raised = {"raised": A, "path": "old.py", "line": 12}
        compare = {"files": [{"filename": "new.py", "previous_filename": "old.py", "status": "renamed", "patch": PATCH}]}
        with mock.patch.object(pr, "gh", fake_gh(compare=compare)):
            self.assertTrue(oc.anchor_changed("o/a", raised, B, {}))
            self.assertTrue(oc.anchor_changed("o/a", dict(raised, line=None), B, {}))
        compare["files"][0]["patch"] = None
        with mock.patch.object(pr, "gh", fake_gh(compare=compare)):
            self.assertTrue(oc.anchor_changed("o/a", raised, B, {}))

    def test_a_compare_that_may_be_truncated_or_a_missing_commit_is_unknown(self):
        many = {"files": [{"filename": f"f{n}.py", "patch": PATCH} for n in range(oc.COMPARE_FILES_MAX)]}
        with mock.patch.object(pr, "gh", fake_gh(compare=many)):
            self.assertIsNone(oc.anchor_changed("o/a", {"raised": A, "path": "a.py", "line": 1}, B, {}))
        few = {"files": [{"filename": "f.py", "patch": PATCH}]}
        with mock.patch.object(pr, "gh", fake_gh(compare=few)):
            self.assertFalse(oc.anchor_changed("o/a", {"raised": A, "path": "a.py", "line": 1}, B, {}))
        self.assertIsNone(oc.anchor_changed("o/a", {"raised": None, "path": "a.py", "line": 1}, B, {}))
        self.assertIsNone(oc.anchor_changed("o/a", {"path": "a.py", "line": 1}, B, {}))

    def test_rewritten_history_never_teaches_that_a_finding_was_ignored(self):
        finding = {"raised": A, "path": "a.py", "line": 1, "status": "open"}
        for status in ("behind", "diverged"):
            with self.subTest(status=status), mock.patch.object(pr, "gh", fake_gh(compare={"status": status, "files": []})):
                self.assertIsNone(oc.anchor_changed("o/a", finding, B, {}))
                self.assertEqual(oc.outcome_of("o/a", finding, True, B, {}), "changed")

    def test_unknown_evidence_is_learned_as_changed_not_ignored(self):
        tracked("o/a", 5, [finding("File outside the compare", line=80)])
        self.close(compare={"files": [{"filename": f"f{n}.py", "patch": PATCH} for n in range(oc.COMPARE_FILES_MAX)]})
        self.assertEqual(fd.load("o/a", 5, "sonnet")["findings"][0]["outcome"], "changed")
        self.assertEqual(lr.load()["items"], [])

    def test_an_abandoned_pull_request_teaches_nothing_and_exports_no_examples(self):
        store = tracked("o/a", 5, [finding("Fixed in review", line=1), finding("Left open", line=40), finding("Dismissed early", line=80)])
        store["findings"][0]["status"] = "resolved"
        fd.save("o/a", 5, "sonnet", store)
        fd.set_status("o/a", 5, "sonnet", "F3", "dismissed", "sam")
        self.close(merged=False)
        got = fd.load("o/a", 5, "sonnet")
        self.assertEqual([f["outcome"] for f in got["findings"]], ["abandoned", "abandoned", "dismissed"])
        self.assertEqual(lr.load()["items"], [])
        total = lr.metrics(set(), repo="o/a")["total"]
        self.assertEqual({k: total[k] for k in ("fixed", "abandoned", "dismissed")}, {"fixed": 0, "abandoned": 2, "dismissed": 1})
        self.assertEqual(ex.build()["finetune.jsonl"], "")
        self.assertEqual(len(ex.build()["outcomes.jsonl"].splitlines()), 3)

    def test_a_pull_request_reopened_after_a_close_gets_a_new_lifecycle(self):
        tracked("o/a", 5, [finding("Reintroduced later", line=80)])
        self.close(merged=False)
        self.assertEqual(fd.load("o/a", 5, "sonnet")["closed"]["merged"], False)
        self.assertEqual(self.sweep(listed=[{"repo": "o/a", "number": 5}]), 0)
        reopened = fd.load("o/a", 5, "sonnet")
        self.assertIsNone(reopened["closed"])
        self.assertNotIn("outcome", reopened["findings"][0])
        reopened["findings"][0]["status"] = "resolved"
        fd.save("o/a", 5, "sonnet", reopened)
        self.assertEqual(self.sweep(), 1)
        final = fd.load("o/a", 5, "sonnet")
        self.assertEqual((final["findings"][0]["outcome"], final["closed"]["merged"]), ("fixed", True))

    def test_reopening_takes_back_what_the_close_out_taught(self):
        tracked("o/a", 5, [finding("Taught by the old close", line=80)])
        self.close()
        self.assertEqual(lr.votes(lr.load()["items"][0]), 1)
        self.assertEqual(self.sweep(listed=[{"repo": "o/a", "number": 5}]), 0)
        self.assertEqual(lr.load()["items"], [])
        self.assertIsNone(fd.load("o/a", 5, "sonnet")["closed"])

    def test_a_repository_whose_listing_failed_is_skipped_and_the_others_still_close(self):
        tracked("o/a", 5, [finding("In the failed repository")])
        tracked("o/b", 6, [finding("In the healthy repository")])
        calls = []
        pr.PRS["errors"] = {"o/a": "HTTP Error 403: rate limit"}
        self.addCleanup(lambda: pr.PRS.update(errors={}))
        gh = fake_gh(number=6, calls=calls)
        with mock.patch.object(pr, "gh", gh), mock.patch.object(pr, "open_prs", lambda force=False: []), mock.patch.object(pr, "REPOS", ["o/a", "o/b"]):
            self.assertEqual(oc.sweep(), 1)
        self.assertFalse([c for c in calls if "/repos/o/a/" in c])
        self.assertIsNone(fd.load("o/a", 5, "sonnet")["closed"])
        self.assertIsNotNone(fd.load("o/b", 6, "sonnet")["closed"])

    def test_metrics_do_not_count_findings_of_an_unlisted_repository_as_open_at_close(self):
        tracked("o/a", 5, [finding("A")])
        tracked("o/b", 6, [finding("B")])
        total = lambda **kw: {k: v for k, v in lr.metrics(set(), **kw)["total"].items() if k in ("open", "open_at_close")}
        self.assertEqual(total(), {"open": 0, "open_at_close": 2})
        self.assertEqual(total(listed={"o/b"}), {"open": 1, "open_at_close": 1})
        pr.PRS.update(at=9e12, data=[], errors={"o/a": "down"})
        self.addCleanup(lambda: pr.PRS.update(at=0.0, data=[], errors={}))
        with mock.patch.object(pr, "REPOS", ["o/a", "o/b"]), mock.patch.object(lr, "fetch_rules", lambda repo: ""):
            _, out = pr.GET_ROUTES["/review/api/learning"]("")
        self.assertEqual({k: out["metrics"]["total"][k] for k in ("open", "open_at_close")}, {"open": 1, "open_at_close": 1})

    def test_reactions_cover_every_page_every_review_and_only_the_bot(self):
        tracked("o/a", 5, [finding("A")])
        marker = slot_marker("sonnet")
        filler = [{"body": "chat", "user": {"login": "bot"}} for _ in range(100)]
        comments = filler + [{"body": marker + "\nfirst", "user": {"login": "bot"}, "reactions": {"+1": 2, "-1": 1}},
                             {"body": marker + "\nfollow-up", "user": {"login": "bot"}, "reactions": {"+1": 1}},
                             {"body": marker + "\nfake", "user": {"login": "mallory"}, "reactions": {"+1": 50}}]
        self.close(comments=comments)
        self.assertEqual(fd.load("o/a", 5, "sonnet")["closed"]["reactions"], {"up": 3, "down": 1})

    def test_reactions_past_the_old_twenty_page_limit_count_and_a_cut_off_list_is_retried(self):
        tracked("o/a", 5, [finding("A")])
        filler = [{"body": "chat", "user": {"login": "bot"}} for _ in range(2100)]
        late = {"body": slot_marker("sonnet") + "\nlate", "user": {"login": "bot"}, "reactions": {"+1": 5}}
        self.close(comments=filler + [late])
        self.assertEqual(fd.load("o/a", 5, "sonnet")["closed"]["reactions"], {"up": 5, "down": 0})
        tracked("o/a", 6, [finding("B")])
        with mock.patch.object(pr, "MAX_LIST_PAGES", 2), mock.patch.object(pr, "gh", fake_gh(comments=filler, number=6)):
            with self.assertRaises(pr.Incomplete):
                oc.close_out("o/a", 6, ["sonnet"])
        self.assertIsNone(fd.load("o/a", 6, "sonnet")["closed"])

    def test_a_failed_comment_read_is_retried_instead_of_recording_zero(self):
        tracked("o/a", 5, [finding("A")])

        def broken(path, accept=None):
            if "/comments" in path:
                raise urllib.error.URLError("down")
            return fake_gh()(path)
        with mock.patch.object(pr, "gh", broken):
            with self.assertRaises(urllib.error.URLError):
                oc.close_out("o/a", 5, ["sonnet"])
        self.assertIsNone(fd.load("o/a", 5, "sonnet")["closed"])
        self.close(comments=[{"body": slot_marker("sonnet"), "user": {"login": "bot"}, "reactions": {"+1": 4}}])
        self.assertEqual(fd.load("o/a", 5, "sonnet")["closed"]["reactions"], {"up": 4, "down": 0})


class DecisionSignals(Base):
    def dismiss(self, status="dismissed", **kw):
        return lr.set_finding_status("o/a", 1, "sonnet", dict({"id": "F1", "status": status, "_user": "sam", "reason": "fine"}, **kw))

    def test_a_late_dismissal_never_outlives_a_reopen(self):
        tracked("o/a", 1, [finding("Interleaved request")])
        fd.set_status("o/a", 1, "sonnet", "F1", "dismissed", "sam")
        self.dismiss("open")
        lr.after_status("o/a", 1, "sonnet", "F1", "dismissed", [], "sam", "fine")
        self.assertEqual(lr.load()["items"], [])
        self.dismiss()
        self.dismiss("open")
        self.assertEqual(lr.load()["items"], [])

    def test_a_failed_dismissal_write_is_retried_from_the_saved_status(self):
        tracked("o/a", 1, [finding("Lost write")])
        with mock.patch.object(lr, "record_dismissal", side_effect=OSError("disk")):
            self.dismiss()
        self.assertEqual(fd.load("o/a", 1, "sonnet")["findings"][0]["status"], "dismissed")
        self.assertEqual(lr.load()["items"], [])
        lr.retry_pending()
        self.assertEqual(lr.votes(lr.load()["items"][0]), 1)
        lr.retry_pending()
        self.assertEqual(lr.votes(lr.load()["items"][0]), 1)
        self.assertEqual(pr.read_json(lr.pending_path())["items"], [])

    def test_a_failed_undo_is_retried_from_the_saved_status(self):
        tracked("o/a", 1, [finding("Stuck vote")])
        self.dismiss()
        with mock.patch.object(lr, "undo_dismissal", side_effect=OSError("disk")):
            self.dismiss("open")
        self.assertEqual(lr.votes(lr.load()["items"][0]), 1)
        lr.retry_pending()
        self.assertEqual(lr.load()["items"], [])

    def test_the_same_reason_on_unrelated_kinds_stays_separate(self):
        a = dict(finding("Magic number in retry loop"), kind="style", id="F1")
        b = dict(finding("Token compared without constant time", path="b.py"), kind="security", id="F1")
        lr.record_signal("o/a", 1, "sonnet", a, "dismissal", "sam", "we accept this")
        lr.record_signal("o/a", 2, "sonnet", b, "dismissal", "sam", "we accept this")
        items = lr.load()["items"]
        self.assertEqual(sorted((i["finding_kind"], lr.votes(i)) for i in items), [("security", 1), ("style", 1)])


if __name__ == "__main__":
    unittest.main()
