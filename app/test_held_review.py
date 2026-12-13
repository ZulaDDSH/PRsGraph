import json
import unittest
from unittest import mock

import grading as gr
import pr_review as pr
import prose
import ready as rd
import test_board as tb
import test_strict as ts
from comment_format import slot_marker
from test_grading import DIFF, item
from test_ready import done, row

WHY = "Skipped: the Claude token cap for this review was reached."
GRADE = {"mode": "audit", "checker": "sonnet", "score": 7.0, "confirmed": 6, "dropped": 1, "unverified": 2, "failed": True, "held": 3, "check_note": WHY}
HELD_ITEM = {"title": "Never confirmed problem", "status": "held", "hold": "Not checked: " + WHY, "line": 10}


def held_text(n):
    return "\n\n".join([prose.HELD_LINE, prose.HELD_RETRY, f"### Second check\n{WHY}\n0 confirmed, {n} not confirmed and held back."])


class HeldOutcome(ts.Harness):
    def outcome(self):
        return pr.review_fields({"repo": "o/a", "number": 1, "sha": ts.SHA})["review_outcome"]

    def test_a_review_whose_second_check_failed_is_held_not_clean(self):
        review, _ = self.run_job(RuntimeError("claude is down"))
        self.assertTrue(review["grade"]["failed"])
        self.assertEqual(self.outcome(), {"open": 0, "by_model": {}, "held": 3, "complete": False})

    def test_an_audited_review_whose_check_found_no_room_is_held_not_clean(self):
        with mock.patch.object(gr, "RESERVED_TOKENS", 30000):
            review, calls = self.run_job("{}", settings={"claude_cap": 25000})
        self.assertEqual(self.claude_calls(calls), [])
        self.assertEqual(self.outcome(), {"open": 0, "by_model": {}, "held": 3, "complete": False})

    def test_a_check_that_answered_is_not_held(self):
        valid = ts.REVIEW.replace("Several serious problems in this change, the second one is certain to crash production.\n", "").split("### Summary")[0] + ts.block(ts.LISTED)
        review, _ = self.run_job(ts.verdicts((1, "confirmed"), (2, "wrong"), (3, "cannot_tell")), draft=valid)
        self.assertTrue(review["findings_listed"])
        self.assertEqual(self.outcome(), {"open": 1, "by_model": {"oc_kimi": 1}, "held": 0, "complete": True})

    def test_an_audit_grade_that_failed_keeps_the_reason_of_the_check(self):
        audit = "Fix first.\n```" + gr.TAG + "\n" + json.dumps({"score": 4, "confirmed": 1, "dropped": 1, "unverified": 1, "reasoning": "weak", "missed": [],
                                                              "summary": "audit words"}) + "\n```\n" + ts.block(ts.LISTED)
        review, _ = self.run_job(RuntimeError("claude is down"), settings={"audit_every": 5, "claude_cap": 250_000}, sha="0000000a" + "0" * 32, audit_answer=audit)
        grade = review["grade"]
        self.assertEqual((grade["mode"], grade["failed"], grade["summary"]), ("audit", True, "audit words"))
        self.assertEqual(gr.held_why(grade), "The check failed, so no finding was checked")
        self.assertEqual(gr.held_count(grade), 3)

    def test_readiness_names_the_count_and_the_reason_of_a_held_review(self):
        done(5, "a" * 40, "sonnet", grade=GRADE)
        with mock.patch.object(pr, "MODELS", ("sonnet",)):
            out = rd.evaluate(row(5, "a" * 40), "none")
        self.assertEqual(out["state"], "not_ready")
        self.assertIn("3 findings held back", out["why"])
        self.assertIn("token cap", out["why"])


class HeldNotice(tb.BoardBase):
    def held(self, sha, n=3, **kw):
        self.review(sha, text=held_text(n), grade=dict(GRADE, held=n), **kw)

    def notice_comments(self):
        return [c for c in self.hub.comments if prose.HELD_LINE in c["body"] or "Review held for reviewer" in c["body"]]

    def test_the_board_says_the_review_was_held_and_never_no_open_findings(self):
        self.use(tb.Hub())
        self.store("sonnet", [HELD_ITEM])
        self.held(tb.SHA)
        url = self.post(tb.SHA)
        body = self.hub.boards()[0]["body"]
        self.assertEqual(len(self.hub.comments), 1)
        self.assertIn("_Review held for reviewer A: the second check did not answer. Findings held back and not listed: 3. Run the review again to retry._", body)
        self.assertNotIn("_No open findings._", body)
        self.assertNotIn("Never confirmed problem", body)
        self.assertEqual(pr.load_review("o/a", 1, tb.SHA, "sonnet")["posted"]["url"], url)

    def test_a_rerun_of_the_same_commit_edits_the_board_instead_of_adding_a_comment(self):
        self.use(tb.Hub())
        self.held(tb.SHA)
        self.post(tb.SHA)
        self.held(tb.SHA, 5, at=tb.T0 + 10)
        self.post(tb.SHA)
        self.assertEqual((len(self.hub.boards()), len(self.hub.comments)), (1, 2))
        self.assertIn("Findings held back and not listed: 5.", self.hub.boards()[0]["body"])
        self.assertEqual(len(self.hub.patches()), 1)

    def test_a_confirmed_rerun_removes_the_held_notice_from_the_open_findings(self):
        self.use(tb.Hub())
        self.held(tb.SHA)
        self.post(tb.SHA)
        self.review(tb.SHA, text="**Ship**, nothing to fix.", at=tb.T0 + 10)
        self.post(tb.SHA)
        self.assertEqual((len(self.hub.boards()), len(self.hub.comments)), (1, 2))
        self.assertNotIn("Review held for reviewer", self.hub.boards()[0]["body"])
        self.assertIn("_No open findings._", self.hub.boards()[0]["body"])

    def test_the_separate_comment_is_posted_once_per_commit_and_edited_on_reruns(self):
        pr.update_settings({"comment_style": "separate"})
        self.use(tb.Hub())
        self.held(tb.SHA, suggestions=[{"anchored": True, "path": "a.py", "start_line": 3, "end_line": 3, "replacement": "x", "note": "", "finding": 1}])
        self.post(tb.SHA)
        self.assertEqual([w[0] for w in self.hub.writes], ["POST"])
        body = self.hub.comments[0]["body"]
        self.assertTrue(body.startswith(slot_marker("sonnet")))
        for line in (prose.HELD_LINE, prose.HELD_RETRY, WHY, "3 not confirmed and held back"):
            self.assertIn(line, body)
        self.held(tb.SHA, 5, at=tb.T0 + 10)
        self.post(tb.SHA)
        self.assertEqual(len(self.hub.comments), 1)
        self.assertIn("5 not confirmed and held back", self.hub.comments[0]["body"])
        self.assertEqual([w[0] for w in self.hub.writes], ["POST", "PATCH"])
        self.review(tb.SHA, text="**Ship**, nothing to fix.", at=tb.T0 + 20)
        self.post(tb.SHA)
        self.assertEqual(len(self.hub.comments), 1)
        self.assertNotIn(prose.HELD_LINE, self.hub.comments[0]["body"])
        self.assertIn("Ship", self.hub.comments[0]["body"])
        self.held(tb.SHA2, at=tb.T0 + 30)
        self.post(tb.SHA2)
        self.assertEqual(len(self.hub.comments), 2)

    def test_the_automatic_post_leaves_a_notice_for_a_held_review(self):
        pr.update_settings({"auto_post": True})
        self.use(tb.Hub())
        with mock.patch.object(pr, "run_job", lambda *a: self.held(tb.SHA)):
            pr.process_job(("o/a", 1, tb.SHA, "sonnet", "low"))
        self.assertEqual(len(self.hub.comments), 1)
        self.assertIn("Review held for reviewer A", self.hub.boards()[0]["body"])
        self.assertIsNotNone(pr.load_review("o/a", 1, tb.SHA, "sonnet")["posted"])
        self.assertEqual(pr.RUNNING, {})


class SecondCheckPriority(ts.Harness):
    def test_the_audit_leaves_the_cap_the_second_check_needs(self):
        two = DIFF + "diff --git a/src/b.py b/src/b.py\n--- a/src/b.py\n+++ b/src/b.py\n@@ -1,2 +1,2 @@\n-a = 1\n+a = 2\n b = 3\n"
        part_a = "1. **Null deref when row is missing** `src/a.py:3`\n   a body\n" + ts.block([item(title=ts.NULL)])
        part_b = "1. **Config flag ignored on startup** `src/b.py:1`\n   b body\n" + ts.block([item(path="src/b.py", line=1, severity="medium", title="Config flag ignored on startup")])
        grade = "\n```" + gr.TAG + "\n" + json.dumps({"score": 8, "confirmed": 1, "dropped": 0, "unverified": 0, "reasoning": "strong", "missed": [], "summary": "ok"}) + "\n```\n"

        def drafts(prompt):
            scope = prompt.split("<diff")[1].split("</diff>")[0]
            return part_b if "src/b.py" in scope and "src/a.py" not in scope else part_a

        def audit(prompt):
            return drafts(prompt) + grade
        review, calls = self.run_job(ts.verdicts((1, "confirmed"), (2, "confirmed")), settings={"audit_every": 5, "claude_cap": 250_000}, sha="0000000a" + "0" * 32,
                                     diff=two, plan_chars=len(DIFF) + 20, drafts=drafts, audit_answer=audit, audit_tokens=137_000, selfcheck="{}")
        audits = [c for c in calls if "This is an audit" in c["system"]]
        checks = [c for c in calls if "You check findings" in c["system"]]
        self.assertEqual((len(audits), len(checks)), (1, 1))
        self.assertEqual((review["grade"]["failed"], review["grade"]["held"], review["grade"]["confirmed"]), (False, 0, 1))
        self.assertEqual(review["grade"]["unaudited_parts"], 1)
        self.assertEqual({f["status"] for f in review["findings"]}, {"open"})
        self.assertEqual(len(review["findings"]), 2)
        self.assertLess(review["usage"]["claude"]["total"], 250_000)

    def test_the_audit_only_starts_when_the_cap_still_holds_the_check_and_the_call(self):
        room = 250_000 - gr.audit_min_cap(True)
        self.assertGreaterEqual(room, 0)
        self.assertTrue(gr.audit_fits(250_000, True, room))
        self.assertFalse(gr.audit_fits(250_000, True, room + 1))
        self.assertFalse(gr.audit_fits(50_000, True, 0))
        self.assertTrue(gr.audit_fits(0, True, 10_000_000))
        self.assertLess(gr.check_reserve(False), gr.check_reserve(True))

    def test_a_preset_whose_cap_is_too_small_for_its_audits_says_so(self):
        import presets
        with mock.patch.multiple(pr, OPENCODE_MODELS={"oc_kimi_k3": "kimi-k3"}, MODELS=pr.CLAUDE_MODELS + ("oc_kimi_k3",)):
            notes = {p["id"]: p["notes"] for p in presets.view()["presets"]}
        self.assertFalse(any("token cap" in n for n in notes["strict"]))
        self.assertEqual(len(notes["handsoff"]), 1)
        self.assertIn("1 in 20", notes["handsoff"][0])
        self.assertIn(f"{gr.audit_min_cap(True):,}", notes["handsoff"][0])

    def test_a_cap_too_small_for_every_finding_still_checks_the_most_severe(self):
        items = [item(severity="low", title="Low one"), item(severity="medium", title="Medium one"), item(severity="high", title="High one")]
        one = len(gr.check_prompt(items[:1], None, DIFF, None)[0])
        calls = []

        def fake(prompt, system, model, effort, cwd, **kw):
            calls.append(prompt)
            return ts.verdicts((1, "confirmed"), (2, "confirmed"))
        with mock.patch.object(pr, "run_claude", fake), mock.patch.object(gr, "RESERVED_TOKENS", 0), mock.patch.object(pr, "claude_tokens_used", lambda: 0):
            grade = gr.run_check(items, None, DIFF, "sonnet", {"check_min_severity": "low", "claude_cap": int(2.5 * one / gr.CHARS_PER_TOKEN) + 1}, "o/a", strict=True,
                                 evidence=[""] * 3)
        self.assertEqual([r["verdict"] for r in grade["items"]], [None, "confirmed", "confirmed"])
        self.assertIn("left out to stay under the Claude token cap", grade["items"][0]["reason"])
        self.assertEqual((grade["failed"], grade["held"], grade["confirmed"]), (False, 1, 2))
        self.assertTrue(calls[0].index("High one") < calls[0].index("Medium one"))
        self.assertNotIn("Low one", calls[0])


if __name__ == "__main__":
    unittest.main()
