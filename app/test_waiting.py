import unittest
from unittest import mock

from test_pr_review import Base  # sets REPOS before pr_review is imported
import board
import commands
import freshness
import pr_review as pr
import ready as rd
from test_board import BoardBase, Hub, SHA, SHA2, SHA3
from test_learning import finding, tracked
from test_ready import ReadyBase, done, row, A, B

C = "c" * 40
WAITING = "waiting for review of the latest commit: {} from the previous review will be re-checked"


class ReadinessWaits(ReadyBase):
    def setUp(self):
        super().setUp()
        rd.BOARDED.clear()
        self.addCleanup(rd.BOARDED.clear)
        patcher = mock.patch.object(pr.board, "refresh")
        patcher.start()
        self.addCleanup(patcher.stop)
        done(sha=B)
        tracked("o/a", 5, [finding("Null deref", severity="high"), finding("Off by one", path="b.py")], sha=B)

    def test_findings_of_an_older_review_wait_for_the_review_of_the_head(self):
        out = self.state()
        self.assertEqual((out["state"], out["why"], out["waiting_findings"]), ("waiting", WAITING.format("2 findings"), 2))
        self.assertNotIn("open finding", out["why"])

    def test_the_same_findings_stay_open_once_the_head_is_reviewed(self):
        done(sha=A)
        out = self.state()
        self.assertEqual((out["state"], out["why"], out["waiting_findings"]), ("not_ready", "2 open findings (A-F1, A-F2)", 0))

    def test_one_finding_reads_in_the_singular_and_fixed_ones_do_not_wait(self):
        store = pr.findings.load("o/a", 5, "sonnet")
        store["findings"][0]["status"] = "dismissed"
        pr.findings.save("o/a", 5, "sonnet", store)
        self.assertEqual(self.state()["why"], WAITING.format("1 finding"))
        store["findings"][1]["status"] = "dismissed"
        pr.findings.save("o/a", 5, "sonnet", store)
        out = self.state()
        self.assertEqual((out["state"], out["why"], out["waiting_findings"]), ("not_ready", "the latest commit has not been reviewed yet", 0))

    def test_a_queued_review_keeps_its_own_text_and_still_counts_the_waiting_findings(self):
        pr.RUNNING[("o/a", 5, A, "opus")] = {"state": "queued", "effort": "medium"}
        out = self.state()
        self.assertEqual((out["state"], out["why"], out["waiting_findings"]), ("waiting", "a review of the latest commit is running", 2))

    def test_a_changed_base_waits_for_a_new_review_too(self):
        done(sha=A, base="main", base_sha="d" * 40)
        out = self.state(dict(row(), base="main", base_sha="e" * 40))
        self.assertEqual((out["state"], out["why"]), ("waiting", WAITING.format("2 findings")))

    def test_the_commit_status_and_the_ready_list_say_waiting(self):
        posted = self.cycle()
        self.assertEqual(posted[0][3:], ("pending", "Not ready to merge: " + WAITING.format("2 findings")))
        with mock.patch.object(pr, "open_prs", lambda force=False: self.rows):
            code, out = pr.GET_ROUTES["/review/api/ready"]("")
        self.assertEqual([(i["why"], i["waiting_findings"]) for i in out["others"]], [(WAITING.format("2 findings"), 2)])

    def test_the_board_is_rewritten_once_per_head_commit(self):
        with mock.patch.object(pr.board, "refresh") as refresh:
            self.cycle()
            self.cycle()
            refresh.assert_called_once_with("o/a", 5)
            self.rows = [row(sha=C)]
            self.cycle()
            self.assertEqual(refresh.call_count, 2)
            done(sha=C)
            self.cycle()
            self.assertEqual(refresh.call_count, 3, "the board is rewritten once more when nothing waits any longer")
            self.cycle()
            self.assertEqual(refresh.call_count, 3)


class FreshnessLookup(Base):
    def test_lookup_needs_no_github_call_and_names_the_three_states(self):
        self.assertEqual(freshness.lookup(row())[0], "never")
        done(sha=B)
        self.assertEqual(freshness.lookup(row())[0], "stale")
        done(sha=A)
        self.assertEqual(freshness.lookup(row())[0], "current")


class StateSnapshot(Base):
    def test_the_dashboard_row_counts_waiting_findings_apart_from_open_ones(self):
        done(sha=B)
        tracked("o/a", 5, [finding("Null deref", severity="high")], sha=B)
        with mock.patch.object(freshness, "compare", lambda *a: {"commits": 2, "files": 1, "rewritten": False}):
            stale = pr.with_freshness(row())
            self.assertEqual((stale["fresh"]["state"], stale["waiting_findings"]), ("stale", 1))
            done(sha=A)
            current = pr.with_freshness(row())
        self.assertEqual((current["fresh"]["state"], current["waiting_findings"]), ("current", 0))
        self.assertEqual(pr.review_fields(row())["review_outcome"]["open"], 1)


class BoardWaits(BoardBase):
    def setUp(self):
        super().setUp()
        self.use(Hub())
        self.store("sonnet", [{}, {"title": "Second problem", "path": "b.py"}])
        self.review(SHA)
        self.post(SHA)

    def publish(self, sha=None):
        pr.PRS["data"] = [{"repo": "o/a", "number": 1, "sha": sha}] if sha else []
        board.publish("o/a", 1)
        return self.body()

    def test_findings_of_an_older_review_are_listed_as_waiting_not_open(self):
        body = self.publish(SHA2)
        self.assertIn("### Latest review (`abcdef1`): Waiting for review of the latest commit: 2 findings from the previous review will be re-checked", body)
        self.assertIn("**Findings** 2 waiting for re-review, 0 resolved, 0 dismissed", body)
        self.assertIn("<details><summary>Waiting for re-review (2)</summary>", body)
        self.assertIn("- [ ] **A-F1**", body.split("<!-- board:waiting -->")[1])
        for text in ("### Open findings", "open finding", "2 open"):
            self.assertNotIn(text, body)

    def test_the_same_findings_stay_open_while_the_head_is_the_reviewed_commit(self):
        body = self.publish(SHA)
        self.assertIn("### Latest review (`abcdef1`): 2 open findings to fix", body)
        self.assertIn("### Open findings", body)
        self.assertNotIn("Waiting for re-review", body)
        self.assertIn("2 open findings to fix", self.publish(None))

    def test_a_review_posted_now_is_never_called_waiting(self):
        pr.PRS["data"] = [{"repo": "o/a", "number": 1, "sha": SHA3}]
        self.review(SHA2, text="Fix first.", at=1_800_000_100)
        self.post(SHA2)
        self.assertIn("2 open findings to fix", self.body())

    def test_a_row_served_from_old_data_is_not_trusted(self):
        pr.PRS["data"] = [{"repo": "o/a", "number": 1, "sha": SHA2, "stale": True}]
        board.publish("o/a", 1)
        self.assertIn("2 open findings to fix", self.body())


class AutoReviewOrder(Base):
    def setUp(self):
        super().setUp()
        commands.install(pr)
        self.pulls = [{"repo": "o/a", "number": n, "title": "t", "author": "u", "draft": False, "url": "http://x", "sha": A, "branch": "b", "base": "main",
                       "updated": "2999-01-01T00:00:00Z", "labels": []} for n in (10, 11, 12, 13, 14)]
        for p in (mock.patch.object(pr, "live_prs", lambda force=True: self.pulls), mock.patch.object(pr, "configured", lambda: {"github": True, "claude": True}),
                  mock.patch.object(pr, "require_configured", lambda model=None: None)):
            p.start()
            self.addCleanup(p.stop)
        pr.update_settings({"auto_review": True})

    def queued(self):
        return [pr.JOBS.get_nowait()[1] for _ in range(pr.JOBS.qsize())]

    def test_pull_requests_with_findings_against_an_older_head_go_first(self):
        for n in (14, 13):
            pr.save_review("o/a", n, B, "sonnet", {"state": "done", "model": "sonnet", "finished": 1})
        tracked("o/a", 13, [finding("Null deref")], sha=B)
        tracked("o/a", 14, [finding("Off by one")], sha=B)
        count = commands.auto_cycle()
        order = self.queued()
        self.assertEqual((count, order[:3]), (len(order), [13, 14, 10]))

    def test_an_older_review_without_tracked_findings_keeps_the_listed_order(self):
        pr.save_review("o/a", 14, B, "sonnet", {"state": "done", "model": "sonnet", "finished": 1})
        count = commands.auto_cycle()
        order = self.queued()
        self.assertEqual((count, order[:3]), (len(order), [10, 11, 12]))


if __name__ == "__main__":
    unittest.main()
