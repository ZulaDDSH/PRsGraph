import time
import unittest
from unittest import mock

import board
import checklist
import findings as fd
import fixcheck
import pr_review as pr
import ready as rd
import review_threads
import test_board
import test_strict as ts
from comment_format import sanitize_comment
from test_board import BoardBase, Hub, SHA, T0
from test_fixcheck import FixBase
from test_pr_review import stored
from test_ready import ReadyBase, done, row

HELD = "Never confirmed problem"
DISMISSED = "Dismissed unconfirmed problem"
WHY = "Unverified by the second check: the code does not settle it"
HELD_ITEM = {"title": HELD, "status": "held", "hold": WHY, "line": 10}
DISMISSED_ITEM = {"title": DISMISSED, "status": "dismissed", "hold": WHY, "line": 20,
                  "history": [{"sha": None, "status": "dismissed", "note": "by sam", "reason": "noise", "at": T0}]}


class HeldOnTheBoard(BoardBase):
    def store_with_held(self):
        self.store("sonnet", [{"title": "Visible problem"}, HELD_ITEM, DISMISSED_ITEM])

    def test_a_held_finding_is_not_on_the_board_and_is_not_counted(self):
        self.use(Hub())
        self.store_with_held()
        self.review(SHA)
        self.post(SHA)
        body = self.body()
        self.assertIn("- [ ] **A-F1** (high) Visible problem", body)
        self.assertIn("**Findings** 1 open, 0 resolved, 0 dismissed", body)
        for gone in (HELD, DISMISSED, "A-F2", "A-F3", WHY, "Held back"):
            self.assertNotIn(gone, body)

    def test_a_held_finding_a_person_dismissed_stays_off_the_board(self):
        self.use(Hub())
        self.store("sonnet", [{"title": "Visible problem"}, HELD_ITEM])
        self.review(SHA)
        self.post(SHA)
        fd.set_status("o/a", 1, "sonnet", "F2", "dismissed", "sam")
        board.publish("o/a", 1)
        body = self.body()
        self.assertEqual(fd.status_of("o/a", 1, "sonnet", "F2"), "dismissed")
        self.assertIn("**Findings** 1 open, 0 resolved, 0 dismissed", body)
        self.assertNotIn(HELD, body)
        self.assertNotIn("<summary>Resolved (", body)

    def test_a_pull_request_with_only_held_findings_gets_no_board(self):
        hub = self.use(Hub())
        self.store("sonnet", [HELD_ITEM])
        self.assertIsNone(board.publish("o/a", 1))
        self.assertEqual((hub.writes, hub.comments), ([], []))

    def test_the_checklist_and_the_board_agree_on_what_is_listed(self):
        self.store_with_held()
        store = fd.load("o/a", 1, "sonnet")
        listed = checklist.section(store, "sonnet", sanitize_comment)
        self.assertIn("Visible problem", listed)
        self.assertNotIn(HELD, listed)
        self.assertEqual([f["id"] for _, s in board.tracked("o/a", 1) for f in s["findings"]], ["F1"])


class RepeatsOnTheBoard(BoardBase):
    def raised(self, sonnet=None):
        self.use(Hub())
        self.store("sonnet", [dict({"title": "Missing null check in user lookup"}, **(sonnet or {}))])
        self.store("opus", [{"title": "Null check missing on lookup", "history": [{"sha": SHA, "status": "open", "note": "", "at": T0 + 5}]}])
        return board.gather("o/a", 1)["open"]

    def test_a_repeat_of_another_reviewers_open_finding_joins_its_line_and_is_not_counted(self):
        (group,) = self.raised()
        self.assertEqual([(m, f["id"]) for m, f in group], [("sonnet", "F1"), ("opus", "F1")])

    def test_a_repeat_of_a_closed_finding_is_not_an_open_finding_unless_raised_after_the_close(self):
        self.assertEqual(self.raised({"status": "dismissed"}), [])
        fixed = {"status": "resolved", "fixed": {"sha": SHA, "reason": "ok", "at": T0}}
        opened = {"sha": SHA, "status": "open", "note": "", "at": T0}
        later = {"sha": "d" * 40, "status": "resolved", "note": ""}
        self.assertEqual(self.raised(dict(fixed, history=[opened, dict(later, at=T0 + 9)])), [])
        (group,) = self.raised(dict(fixed, history=[opened, dict(later, at=T0 + 1)]))
        self.assertEqual([(m, f["id"]) for m, f in group], [("opus", "F1")])


class HeldAndTheFixCheck(FixBase):
    def test_a_held_finding_is_not_in_the_open_set_and_is_never_sent_to_the_checks(self):
        self.seed([{}, HELD_ITEM])
        self.assertEqual([f["id"] for _, f in fixcheck.candidates("o/a", 1)], ["F1"])
        self.run_pass()
        self.assertEqual(self.models(), ["oc_kimi", "sonnet"])
        for call in self.calls:
            self.assertNotIn(HELD, call["prompt"])
        held = self.finding(1)
        self.assertEqual(held["status"], "held")
        for key in ("fixed", "proposed", "checked", "unsure"):
            self.assertNotIn(key, held)
        self.assertEqual(self.finding(0)["status"], "resolved")

    def test_a_pull_request_with_only_held_findings_starts_no_check(self):
        self.seed([HELD_ITEM])
        self.assertFalse(fixcheck.due(dict(row(1, SHA), repo="o/a")))
        self.run_pass()
        self.assertEqual(self.calls, [])


class HeldAndReadiness(ReadyBase):
    def test_held_findings_never_block_and_an_unconfirmed_fix_still_does_with_the_board(self):
        pr.update_settings({"comment_style": "board"})
        done(5, ts.SHA, "sonnet")
        resolved = {"id": "F1", "path": "a.py", "line": 3, "severity": "high", "kind": "correctness", "title": "Fixed by word", "status": "resolved", "raised": ts.SHA,
                    "history": []}
        held = dict(resolved, id="F2", title=HELD, status="held", hold=WHY)
        fd.save("o/a", 5, "sonnet", {"findings": [resolved, held], "rounds": [{"sha": ts.SHA}], "next": 3})
        with mock.patch.object(pr, "MODELS", ("sonnet",)):
            out = rd.evaluate(row(5, ts.SHA), "none")
            self.assertEqual((out["state"], out["why"]), ("not_ready", "1 finding not yet confirmed fixed (A-F1)"))
            fd.save("o/a", 5, "sonnet", {"findings": [dict(resolved, fixed={"sha": ts.SHA, "reason": "r", "at": T0}), held], "rounds": [{"sha": ts.SHA}], "next": 3})
            self.assertEqual(rd.evaluate(row(5, ts.SHA), "none")["state"], "ready")


class HeldThreads(unittest.TestCase):
    def test_a_held_finding_near_a_thread_does_not_take_it_from_the_confirmed_one(self):
        sha = "a" * 40
        base = {"path": "a.py", "severity": "high", "kind": "correctness", "raised": sha, "history": []}
        store = {"findings": [dict(base, id="F1", line=10, title="Confirmed", status="open"), dict(base, id="F2", line=11, title="Held", status="held")]}
        thread = {"id": 7, "path": "a.py", "line": 10, "kind": "review", "letter": "A", "sha": sha[:7], "note": "", "replies": [], "closed": False, "body": "x"}
        self.assertEqual(review_threads.match(store, "sonnet", [thread]), {"F1": thread})


class Composed(ts.Harness):
    use = test_board.BoardBase.use

    def setUp(self):
        super().setUp()
        patch = mock.patch.dict(pr.REVIEWER, {"oc_kimi": "D"})
        patch.start()
        self.addCleanup(patch.stop)

    def post(self, hub):
        self.use(hub)
        return pr.post_review("o/a", 1, ts.SHA, "oc_kimi")

    def test_the_posted_review_on_the_board_is_the_rebuilt_text_of_the_confirmed_findings(self):
        review, _ = self.run_job(ts.verdicts((1, "confirmed"), (2, "wrong"), (3, "cannot_tell")))
        self.assertIn("Everything above must be fixed", review["draft"])
        hub = Hub()
        self.post(hub)
        body = hub.boards()[0]["body"]
        self.assertEqual(len(hub.comments), 1)
        self.assertIn("**Fix first**: 1 confirmed finding.", body)
        self.assertIn("1. **Null deref when row is missing**", body)
        self.assertIn("[confirmed]", body)
        self.assertIn("- [ ] **D-F1** (high) " + ts.NULL, body)
        for gone in (ts.OFF, ts.NIT, "production", "Everything above", "[verified]", "[inferred]", "D-F2", "D-F3"):
            self.assertNotIn(gone, body)
        self.assertEqual([(f["id"], f["status"]) for f in fd.load("o/a", 1, "oc_kimi")["findings"]], [("F1", "open"), ("F2", "held")])

    def test_an_earlier_review_in_the_board_history_is_the_rebuilt_text_not_the_draft(self):
        self.run_job(ts.verdicts((1, "confirmed"), (2, "wrong"), (3, "wrong")))
        hub = Hub()
        self.post(hub)
        later = "b" * 40
        pr.save_review("o/a", 1, later, "oc_kimi", stored("oc_kimi", time.time() + 100, text="**Ship**, nothing left to fix."))
        self.use(hub)
        pr.post_review("o/a", 1, later, "oc_kimi")
        body = hub.boards()[0]["body"]
        history = next(c["body"] for c in hub.comments if c["body"].startswith(board.ARCHIVE_LOG))
        self.assertIn("**Fix first**: 1 confirmed finding.", history)
        self.assertIn("1. **Null deref when row is missing**", history)
        for gone in (ts.OFF, ts.NIT, "production", "Everything above"):
            self.assertNotIn(gone, body)


if __name__ == "__main__":
    unittest.main()
