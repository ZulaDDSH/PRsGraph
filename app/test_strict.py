import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import pr_review as pr
import blocking
import checklist
import findings as fd
import grading as gr
import export
import learning
import outcomes
import prose
import ready as rd
import review_threads
from comment_format import sanitize_comment
from test_grading import DIFF, SHA, item
from test_pr_review import Base
import test_learning
from test_ready import done, row

SOURCE = "def load(user):\n    row = db.get(user)\n    return row.name\n" + "\n".join(f"x{n} = {n}" for n in range(4, 40)) + "\n"
NULL = "Null deref when row is missing"
OFF = "Off by one in loop"
NIT = "Rename variable"
REVIEW = """**Fix first**

Several serious problems in this change, the second one is certain to crash production.

1. **Null deref when row is missing** — `src/a.py:3` [verified]
   `db.get(user)` can return None and `row.name` then raises AttributeError.
   Fix: return None when row is None.

2. **Off by one in loop** (`src/a.py:21`) [inferred]
   The loop range stops one element early, so the last element is never handled.

3. **Rename variable** `src/a.py:22`
   The name `x` is unclear.

### Summary
Everything above must be fixed before merging.
"""
LISTED = [item(title=NULL), item(line=21, severity="medium", title=OFF), item(line=22, severity="low", title=NIT)]


def block(items):
    return "```" + fd.TAG + "\n" + json.dumps({"previous": [], "new": items}) + "\n```\n"


def verdicts(*pairs):
    return json.dumps({"verdicts": [{"n": n, "verdict": v, "reason": f"reason {n}"} for n, v in pairs]})


class Pieces(unittest.TestCase):
    def test_numbered_entries_are_read_in_the_common_shapes(self):
        shapes = {
            "list": "1. **A thing**\n   body\n2. **B thing**\n   body",
            "heading": "### 1. A thing\nbody\n### 2. B thing\nbody",
            "bold": "**1. A thing**\nbody\n\n**2. B thing**\nbody",
            "paren": "1) A thing\n   body\n2) B thing\n   body",
            "word": "**Finding 1:** A thing\nbody\n\n**Finding 2:** B thing\nbody",
            "dash": "F1 — A thing\nbody\nF2 — B thing\nbody",
        }
        for name, text in shapes.items():
            with self.subTest(name):
                got = prose.entries("**Fix first**\n\n" + text + "\n\n### Summary\nAll bad.")
                self.assertEqual([e["n"] for e in got], [1, 2])
                self.assertNotIn("All bad.", "\n".join(got[1]["lines"]))

    def test_nested_numbering_and_fenced_code_stay_inside_their_entry(self):
        text = "1. **A thing** in `a.py`\n   steps:\n    1. first\n    2. second\n   ```diff\n   # not a heading\n   - x\n   ```\n2. **B thing**\n   body"
        got = prose.entries(text)
        self.assertEqual(len(got), 2)
        self.assertIn("# not a heading", "\n".join(got[0]["lines"]))

    def test_numbered_text_in_a_code_fence_is_not_a_finding(self):
        self.assertEqual(prose.entries("Ship.\n```text\n1. example\n```\n"), [])

    def test_numbering_restarted_between_parts_and_skipped_numbers_are_still_checked(self):
        text = "## Part 1 of 2\n1. First issue\n## Part 2 of 2\n1. Second issue\n3. Third issue"
        self.assertEqual([e["lines"][0] for e in prose.entries(text)], ["1. First issue", "1. Second issue", "3. Third issue"])

    def test_only_confirmed_entries_survive_and_are_renumbered(self):
        body = prose.rebuild([REVIEW], [0, 0, 0], LISTED, [False, True, True], sanitize_comment)
        self.assertTrue(body.startswith("**Fix first**: 2 confirmed findings."))
        self.assertNotIn("Null deref", body)
        self.assertNotIn("production", body)
        self.assertNotIn("Everything above", body)
        self.assertIn("1. **Off by one in loop** (`src/a.py:21`) [confirmed]", body)
        self.assertIn("2. **Rename variable** `src/a.py:22`", body)
        self.assertNotIn("[inferred]", body)
        self.assertNotIn("[verified]", body)

    def test_verdict_line_follows_only_the_confirmed_findings(self):
        self.assertEqual(prose.rebuild([REVIEW], [0, 0, 0], LISTED, [False, False, False]), "**No confirmed issues.**")
        low = prose.rebuild([REVIEW], [0, 0, 0], LISTED, [False, False, True])
        self.assertTrue(low.startswith("**Ship**, with 1 confirmed minor note."))
        self.assertNotIn("Fix first", low)
        self.assertEqual(prose.rebuild([REVIEW], [0, 0, 0], LISTED, [False] * 3, failed=True), prose.HELD_LINE + "\n\n" + prose.HELD_RETRY)

    def test_prose_the_reviewer_wrote_outside_the_entries_is_not_posted(self):
        body = prose.rebuild(["Ship it.\n\nI checked everything and it is all [verified].\n\n1. **Phantom claim about auth** `x.py:1`\n   Made up."],
                             [0], [], [])
        self.assertEqual(body, "**No confirmed issues.**")

    def test_a_confirmed_finding_without_a_readable_entry_gets_a_generated_line(self):
        body = prose.rebuild(["Fix first.\nThe loader is broken somewhere."], [0], LISTED[:1], [True], sanitize_comment)
        self.assertIn("1. **Null deref when row is missing** (`src/a.py:3`, high, other). Confirmed by the second check.", body)
        self.assertNotIn("somewhere", body)

    def test_an_entry_two_findings_match_nearly_equally_is_dropped_unless_both_are_confirmed(self):
        twin = [item(title="Null deref when row is missing", line=3), item(title="Null deref if row is missing", line=4)]
        text = "1. **Null deref when row is missing** `src/a.py:3`\n   boom"
        self.assertNotIn("boom", prose.rebuild([text], [0, 0], twin, [True, False]))
        self.assertIn("boom", prose.rebuild([text], [0, 0], twin, [True, True]))

    def test_each_finding_keeps_the_entry_of_its_own_part(self):
        one = "1. **Null deref when row is missing** `src/a.py:3`\n   first part"
        two = "1. **Null deref when row is missing** `src/b.py:9`\n   second part"
        items = [item(title=NULL), item(path="src/b.py", line=9, title=NULL)]
        body = prose.rebuild([one, two], [0, 1], items, [False, True])
        self.assertIn("second part", body)
        self.assertNotIn("first part", body)
        self.assertEqual(prose.evidence([one, two], [0, 1], items), [one, two])

    def test_suggestions_stay_only_on_confirmed_findings(self):
        near = {"path": "src/a.py", "start_line": 2, "end_line": 3, "note": "", "replacement": "x", "finding": 1}
        far = dict(near, start_line=100, end_line=101)
        other = dict(near, path="src/b.py")
        self.assertEqual(prose.keep_suggestions([near, far, other], [item(line=3)]), [near])
        self.assertEqual(prose.keep_suggestions([near, far, other], []), [])


class Held(Base):
    def store(self, held=("Held one",)):
        base = {"findings": [], "rounds": [], "next": 1, "closed": None}
        new = [dict(item(title="Confirmed one", severity="high"))] + [dict(item(line=10 + n, title=t, severity="high"), hold="Unverified by the second check: ?") for n, t in enumerate(held)]
        store, added = fd.apply(base, {"previous": [], "new": new}, "a" * 40, "medium", now=1)
        return store, added

    def test_held_findings_are_stored_apart_and_never_counted_as_posted(self):
        store, added = self.store()
        self.assertEqual([(f["id"], f["status"]) for f in store["findings"]], [("F1", "open"), ("F2", "held")])
        self.assertEqual(added, ["F1"])
        self.assertEqual(store["rounds"][-1]["new"], 1)
        self.assertEqual(store["rounds"][-1]["held"], 1)
        self.assertTrue(fd.is_held(store["findings"][1]))
        self.assertFalse(fd.is_held(store["findings"][0]))
        held = fd.snapshot(store)[1]
        self.assertEqual((held["status"], held["hold"], held["history"][0]["status"]), ("held", "Unverified by the second check: ?", "held"))
        self.assertIsNone(fd.snapshot(store)[0]["hold"])

    def test_held_findings_are_left_out_of_every_listing(self):
        store, _ = self.store()
        self.assertNotIn("Held one", checklist.section(store, "sonnet", sanitize_comment))
        self.assertIn("Confirmed one", checklist.section(store, "sonnet", sanitize_comment))
        self.assertNotIn("Held one", fd.status_markdown(store, "b" * 40, sanitize_comment))
        self.assertNotIn("Held one", fd.prompt_section(store, "a" * 40, ""))
        self.assertNotIn("Held one", blocking.comment_section(store, "sonnet", "medium"))
        pr.update_settings({})
        fd.save("o/a", 1, "sonnet", store)
        self.assertEqual([f["id"] for _, f in rd.tracked("o/a", 1)], ["F1"])
        self.assertEqual([f["id"] for f in fd.load("o/a", 1, "sonnet")["findings"] if not fd.is_held(f)], ["F1"])
        buckets = learning.empty_counts()
        for f in store["findings"]:
            learning.count(buckets, f, False)
        self.assertEqual((buckets["raised"], buckets["open"]), (1, 1))
        self.assertNotIn("Held one", review_threads.section({"sonnet": store, "haiku": store}, [], [], "haiku").replace("Confirmed one", ""))

    def test_a_held_finding_is_not_a_same_issue_match_and_cannot_be_reopened_by_a_status_block(self):
        store, _ = self.store()
        fd.save("o/a", 1, "sonnet", store)
        fd.save("o/a", 2, "sonnet", store)
        fd.save("o/a", 1, "opus", store)
        with mock.patch.object(pr, "open_prs", lambda *a, **k: [{"repo": "o/a", "number": 1}, {"repo": "o/a", "number": 2}]):
            self.assertEqual([(c["number"], c["model"], c["id"]) for c in fd.same_issue("o/a", 1, "sonnet", "F1")], [(1, "opus", "F1")])
        out, _ = fd.apply(fd.load("o/a", 1, "sonnet"), {"previous": [{"id": "F2", "status": "open", "note": "x"}], "new": []}, "b" * 40, "low")
        self.assertEqual(out["findings"][1]["status"], "held")

    def test_a_later_review_that_confirms_a_held_finding_opens_it_and_one_that_does_not_keeps_it_held(self):
        store, _ = self.store()
        again = [dict(item(line=10, title="Held one", severity="high"), hold="Not checked: the check failed")]
        store, added = fd.apply(store, {"previous": [], "new": again}, "b" * 40, "low", now=2)
        self.assertEqual((store["findings"][1]["status"], store["findings"][1]["hold"], added), ("held", "Not checked: the check failed", []))
        store, added = fd.apply(store, {"previous": [], "new": [dict(item(line=10, title="Held one", severity="high"))]}, "c" * 40, "low", now=3)
        self.assertEqual((store["findings"][1]["status"], store["findings"][1]["raised"], added), ("open", "c" * 40, ["F2"]))
        self.assertNotIn("hold", store["findings"][1])
        self.assertIn("Held one", checklist.section(store, "sonnet", sanitize_comment))
        self.assertEqual(len(store["findings"]), 2)

    def test_a_held_finding_does_not_reopen_a_fixed_or_dismissed_one(self):
        store, _ = self.store()
        store["findings"][0]["status"] = "resolved"
        store["findings"][1]["status"] = "dismissed"
        out, added = fd.apply(store, {"previous": [], "new": [dict(item(line=3, title="Confirmed one", severity="high"), hold="x"),
                                                                dict(item(line=10, title="Held one", severity="high"), hold="x")]}, "b" * 40, "low")
        self.assertEqual(([f["status"] for f in out["findings"]], added), (["resolved", "dismissed"], []))

    def test_a_held_finding_can_be_dismissed_by_a_person(self):
        store, _ = self.store()
        fd.save("o/a", 1, "sonnet", store)
        fd.set_status("o/a", 1, "sonnet", "F2", "dismissed", "sam")
        self.assertEqual(fd.status_of("o/a", 1, "sonnet", "F2"), "dismissed")


class HeldOutcomes(Base):
    def test_a_closed_pull_request_gives_held_findings_no_outcome_lesson_or_export_row(self):
        store, _ = Held.store(self, ("Held one",))
        fd.save("o/a", 5, "sonnet", store)
        gh, _ = test_learning.CloseOut.fake_gh(None)
        with mock.patch.object(pr, "gh", gh), mock.patch.object(pr, "REPOS", ["o/a"]), mock.patch.object(pr, "bot_login", lambda: "bot"):
            outcomes.close_out("o/a", 5, ["sonnet"])
            got = fd.load("o/a", 5, "sonnet")
            self.assertEqual([(f["status"], f["outcome"]) for f in got["findings"]], [("open", "ignored"), ("held", "held")])
            self.assertEqual([i["evidence"][0]["title"] for i in learning.load()["items"]], ["Confirmed one"])
            total = learning.metrics(set(), repo="o/a")["total"]
            self.assertEqual((total["raised"], total["ignored"], total["open_at_close"]), (1, 1, 0))
            rows = [json.loads(line) for line in export.build("o/a")["outcomes.jsonl"].splitlines()]
        self.assertEqual([r["title"] for r in rows], ["Confirmed one"])


class ReadyHeld(Base):
    def setUp(self):
        super().setUp()
        pr.update_settings({"comment_style": "separate"})

    def test_held_findings_do_not_block_readiness_but_a_failed_check_does(self):
        done(5, "a" * 40, "sonnet", grade={"mode": "check", "failed": False, "held": 2})
        store, _ = Held.store(self, ("Held one", "Held two"))
        store["findings"][0]["status"] = "resolved"
        fd.save("o/a", 5, "sonnet", store)
        with mock.patch.object(pr, "MODELS", ("sonnet",)):
            self.assertEqual(rd.evaluate(row(5, "a" * 40), "none")["state"], "ready")
            done(5, "a" * 40, "sonnet", grade={"mode": "check", "failed": True, "held": 3})
            out = rd.evaluate(row(5, "a" * 40), "none")
        self.assertEqual(out["state"], "not_ready")
        self.assertIn("second check", out["why"])


class Harness(Base):
    MODELS = {"oc_kimi": "kimi-k3"}

    def run_job(self, check=None, selfcheck=None, settings=None, draft=None, sha=SHA, audit_answer=None, diff=DIFF, plan_chars=None, drafts=None, audit_tokens=0):
        calls = []
        text = draft if draft is not None else REVIEW + block(LISTED)

        def fake_gh(path, accept=None):
            if accept and "diff" in accept:
                return diff.encode()
            return json.dumps({"number": 1, "title": "T", "body": "B", "head": {"ref": "h"}, "base": {"ref": "main"}, "changed_files": 1, "additions": 3, "deletions": 2}).encode()

        def fake_claude(prompt, system, model, effort, cwd, **kw):
            calls.append({"model": model, "cwd": cwd, "system": system, "prompt": prompt, **kw})
            pr.usage_add(model, {"input_tokens": 1000 if model in self.MODELS else 300, "output_tokens": 100})
            if model in self.MODELS and "You wrote findings" in system:
                if selfcheck is None:
                    return "{}"
                if isinstance(selfcheck, Exception):
                    raise selfcheck
                return selfcheck
            if model in self.MODELS:
                return drafts(prompt) if drafts else text
            if audit_answer and "This is an audit" in system:
                pr.usage_add(model, {"input_tokens": audit_tokens})
                return audit_answer(prompt) if callable(audit_answer) else audit_answer
            if isinstance(check, Exception):
                raise check
            return check if check is not None else "{}"
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(tmp, ignore_errors=True))
        (tmp / "src").mkdir()
        (tmp / "src" / "a.py").write_text(SOURCE)
        pr.update_settings(dict({"verify": True, "check_strictness": "strict"}, **(settings or {})))
        patches = [mock.patch.object(pr, "OPENCODE_MODELS", self.MODELS), mock.patch.object(pr, "gh", fake_gh), mock.patch.object(pr, "ci_summary", lambda *a: "ci"),
                   mock.patch.object(pr, "run_claude", fake_claude), mock.patch.object(pr, "checkout", lambda *a: tmp), mock.patch.object(pr, "MODELS", pr.MODELS + ("oc_kimi",)),
                   mock.patch.object(pr.reviewer, "prose_agrees", return_value=True)]
        if plan_chars:
            patches.append(mock.patch.object(pr.reviewer, "OPENCODE_PART_CHARS", plan_chars))
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        pr.run_job("o/a", 1, sha, "oc_kimi", "medium")
        return pr.load_review("o/a", 1, sha, "oc_kimi"), calls

    def claude_calls(self, calls):
        return [c for c in calls if c["model"] not in self.MODELS]


class StrictJob(Harness):
    def test_only_confirmed_findings_reach_the_posted_text_and_the_rest_are_held(self):
        review, calls = self.run_job(verdicts((1, "confirmed"), (2, "wrong"), (3, "cannot_tell")))
        text = review["text"]
        self.assertTrue(text.startswith("**Fix first**: 1 confirmed finding."))
        self.assertIn("1. **Null deref when row is missing**", text)
        self.assertIn("[confirmed]", text)
        for gone in (OFF, NIT, "production", "Everything above", "[verified]", "[inferred]"):
            self.assertNotIn(gone, text)
        self.assertIn("### Second check", text)
        self.assertIn("1 confirmed, 1 not confirmed and held back, 1 wrong and removed.", text)
        self.assertEqual([(f["title"], f["status"]) for f in review["findings"]], [(NULL, "open"), (NIT, "held")])
        self.assertIn("Unverified by the second check: reason 3", review["findings"][1]["hold"])
        self.assertNotIn(NIT, review["findings_md"])
        self.assertIn(NIT, review["draft"])
        self.assertIn("Everything above", review["draft"])
        grade = review["grade"]
        self.assertEqual((grade["strict"], grade["confirmed"], grade["dropped"], grade["held"], grade["failed"]), (True, 1, 1, 1, False))
        self.assertEqual(gr.summary()["oc_kimi"]["held_per_review"], 1.0)

    def test_the_check_is_one_cheap_claude_call_with_the_reviewers_own_evidence(self):
        review, calls = self.run_job(verdicts((1, "confirmed"), (2, "confirmed"), (3, "confirmed")))
        self.assertEqual([c["model"] for c in calls], ["oc_kimi", "oc_kimi", "sonnet"])
        check = calls[2]
        self.assertIsNotNone(check["cwd"])
        self.assertIn("proves the problem", check["system"])
        self.assertEqual(check["prompt"].count("<finding n="), 3)
        self.assertEqual(check["prompt"].count("<claimed_evidence>"), 3)
        self.assertIn("can return None and `row.name` then raises", check["prompt"])
        self.assertNotIn("Everything above", check["prompt"])
        self.assertEqual((review["grade"]["confirmed"], review["grade"]["held"]), (3, 0))
        self.assertEqual(review["usage"]["claude"]["calls"], 1)

    def test_findings_below_the_old_threshold_are_checked_in_the_same_call(self):
        review, calls = self.run_job(verdicts((1, "confirmed"), (2, "confirmed"), (3, "confirmed")), settings={"check_min_severity": "high", "claude_cap": 0})
        self.assertEqual(len(self.claude_calls(calls)), 1)
        self.assertIn(NIT, calls[-1]["prompt"])
        self.assertEqual(review["grade"]["unchecked"], 0)

    def test_the_reviewer_re_reads_its_own_code_first_and_retracts_what_does_not_match(self):
        review, calls = self.run_job(verdicts((1, "confirmed"), (2, "confirmed")), selfcheck=verdicts((3, "drop")))
        again = self.claude_calls(calls)
        self.assertEqual(len(again), 1)
        self.assertNotIn(NIT, again[0]["prompt"])
        self.assertEqual(calls[1]["model"], "oc_kimi")
        self.assertIn("answer keep when the cited code is there", calls[1]["system"])
        self.assertEqual((review["grade"]["dropped"], review["grade"]["confirmed"], review["grade"]["held"]), (1, 2, 0))
        retracted = next(r for r in review["grade"]["items"] if r["title"] == NIT)
        self.assertEqual(retracted["verdict"], "wrong")
        self.assertIn("retracted by the reviewer's own re-read", retracted["reason"])
        self.assertNotIn(NIT, review["text"].split("### Second check")[0])
        self.assertEqual([f["title"] for f in review["findings"]], [NULL, OFF])

    def test_findings_citing_missing_code_never_reach_claude(self):
        listed = [item(title=NULL), item(path="src/missing.py", line=1, title="Ghost file"), item(line=500, title="Ghost line")]
        review, calls = self.run_job(verdicts((1, "confirmed")), draft="1. **Null deref when row is missing** `src/a.py:3`\n   x\n" + block(listed))
        self.assertEqual(self.claude_calls(calls)[0]["prompt"].count("<finding n="), 1)
        reasons = {r["title"]: r["reason"] for r in review["grade"]["items"]}
        self.assertIn("not in the pull request", reasons["Ghost file"])
        self.assertIn("past the end of the file", reasons["Ghost line"])
        self.assertEqual([f["title"] for f in review["findings"]], [NULL])

    def test_a_failed_self_check_retracts_nothing(self):
        review, calls = self.run_job(verdicts((1, "confirmed"), (2, "confirmed"), (3, "confirmed")), selfcheck=RuntimeError("down"))
        self.assertEqual(review["grade"]["confirmed"], 3)

    def test_a_failed_check_holds_everything(self):
        review, calls = self.run_job(RuntimeError("claude is down"))
        self.assertTrue(review["grade"]["failed"])
        self.assertEqual((review["grade"]["held"], review["grade"]["confirmed"]), (3, 0))
        self.assertIn("The check failed, so no finding was checked.", review["text"])
        self.assertTrue(review["text"].startswith(prose.HELD_LINE))
        for gone in (NULL, OFF, NIT, "Fix first"):
            self.assertNotIn(gone, review["text"])
        self.assertEqual({f["status"] for f in review["findings"]}, {"held"})
        self.assertTrue(all(f["hold"].startswith("Not checked: the check failed") for f in review["findings"]))
        self.assertEqual(review["findings_md"], "")

    def test_a_check_with_no_answer_holds_everything_too(self):
        review, calls = self.run_job("not json at all")
        self.assertTrue(review["grade"]["failed"])
        self.assertEqual(review["grade"]["held"], 3)
        self.assertIn("no answer from the check", review["findings"][0]["hold"])
        self.assertEqual(review["text"].split("\n\n")[0], prose.HELD_LINE)

    def test_the_token_cap_holds_instead_of_posting(self):
        with mock.patch.object(gr, "RESERVED_TOKENS", 30000):
            review, calls = self.run_job("{}", settings={"claude_cap": 25000})
        self.assertEqual(self.claude_calls(calls), [])
        self.assertTrue(review["grade"]["failed"])
        self.assertIn("token cap", review["grade"]["summary"])
        self.assertEqual({f["status"] for f in review["findings"]}, {"held"})
        self.assertIn("left out to stay under the Claude token cap", review["findings"][0]["hold"])
        self.assertNotIn(NULL, review["text"])

    def test_code_suggestions_stay_only_for_confirmed_findings(self):
        sugg = "```" + __import__("suggestions").TAG + "\n" + json.dumps([
            {"finding": 1, "path": "src/a.py", "start_line": 3, "end_line": 3, "replacement": "    return row and row.name", "note": "guard"},
            {"finding": 2, "path": "src/a.py", "start_line": 21, "end_line": 21, "replacement": "    return 2", "note": "off by one"}]) + "\n```\n"
        review, calls = self.run_job(verdicts((1, "confirmed"), (2, "wrong"), (3, "wrong")), draft=REVIEW + sugg + block(LISTED))
        self.assertEqual([s["note"] for s in review["suggestions"]], ["guard"])

    def test_a_sampled_audit_keeps_its_grade_and_is_still_held_to_the_strict_check(self):
        audit_sha = "0000000a" + "0" * 32
        audit = "Fix first (checked).\n```" + gr.TAG + "\n" + json.dumps({"score": 4, "confirmed": 1, "dropped": 1, "unverified": 1, "reasoning": "weak", "missed": [],
                                                                         "summary": "ok"}) + "\n```\n" + block(LISTED)
        review, calls = self.run_job(verdicts((1, "confirmed"), (2, "unverified"), (3, "confirmed")), settings={"audit_every": 5, "claude_cap": 250_000}, sha=audit_sha, audit_answer=audit)
        self.assertEqual((review["grade"]["mode"], review["grade"]["score"], review["grade"]["held"], review["grade"]["failed"]), ("audit", 4.0, 1, False))
        self.assertEqual({f["title"]: f["status"] for f in review["findings"]}, {NULL: "open", OFF: "held", NIT: "open"})
        self.assertNotIn(OFF, review["text"])

    def test_lenient_mode_keeps_todays_behaviour(self):
        review, calls = self.run_job(verdicts((1, "confirmed"), (2, "unverified")), settings={"check_strictness": "lenient", "check_min_severity": "medium"})
        self.assertEqual([c["model"] for c in calls], ["oc_kimi", "sonnet"])
        self.assertIn("Everything above must be fixed", review["text"])
        self.assertIn("**Not settled**", review["text"])
        self.assertEqual({f["title"]: f["status"] for f in review["findings"]}, {NULL: "open", OFF: "open", NIT: "open"})
        self.assertFalse(review["grade"]["strict"])
        self.assertEqual(review["grade"]["held"], 0)

    def test_a_review_with_nothing_listed_says_so_and_drops_unlisted_numbered_claims(self):
        review, calls = self.run_job(draft="Fix first\n\n1. **Phantom claim about auth** `src/a.py:1`\n   Invented.\n" + block([]))
        self.assertEqual(self.claude_calls(calls), [])
        self.assertTrue(review["text"].startswith("**No confirmed issues.**"))
        self.assertNotIn("Phantom", review["text"])
        self.assertIsNone(review["grade"])
        self.assertIs(review["findings_listed"], False)


class StrictParts(Harness):
    def test_parts_are_rebuilt_without_the_llm_merge_and_numbered_once(self):
        two = DIFF + "diff --git a/src/b.py b/src/b.py\n--- a/src/b.py\n+++ b/src/b.py\n@@ -1,2 +1,2 @@\n-a = 1\n+a = 2\n b = 3\n"
        part_a = "1. **Null deref when row is missing** `src/a.py:3`\n   first part body\n" + block([item(title=NULL)])
        part_b = "1. **Config flag ignored on startup** `src/b.py:1`\n   second part body\n" + block([item(path="src/b.py", line=1, severity="medium", title="Config flag ignored on startup")])

        def drafts(prompt):
            return part_b if "src/b.py" in prompt.split("<diff")[1] and "src/a.py" not in prompt.split("<diff")[1] else part_a
        one = len(DIFF) + 20
        review, calls = self.run_job(verdicts((1, "confirmed"), (2, "wrong")), diff=two, plan_chars=one, drafts=drafts, selfcheck="{}")
        claude = self.claude_calls(calls)
        self.assertEqual(len(claude), 1)
        self.assertFalse(any("part_review" in c["prompt"] for c in calls))
        self.assertIn("1. **Null deref when row is missing**", review["text"])
        self.assertIn("first part body", review["text"])
        self.assertNotIn("second part body", review["text"])
        self.assertNotIn("Config flag", review["text"])
        self.assertEqual({f["title"]: f["status"] for f in review["findings"]}, {NULL: "open"})


class StrictCheck(Base):
    def go(self, items, answer, settings=None, evidence=None, own=None, work=None, **kw):
        calls = []

        def fake(prompt, system, model, effort, cwd, **k):
            calls.append((model, prompt, system))
            if isinstance(answer, Exception):
                raise answer
            return answer if model == "sonnet" else kw.get("selfcheck", "{}")
        with mock.patch.object(pr, "run_claude", fake):
            grade = gr.run_check(items, work, DIFF, "sonnet", dict({"check_min_severity": "high", "claude_cap": 0}, **(settings or {})), "o/a", strict=True,
                                 evidence=evidence, own=own)
        return grade, calls

    def test_many_findings_are_one_call_not_batches_of_fifteen(self):
        items = [item(line=3, title=f"Problem number {n}") for n in range(30)]
        grade, calls = self.go(items, verdicts(*[(n, "confirmed") for n in range(1, 31)]))
        self.assertEqual(len(calls), 1)
        self.assertEqual((grade["confirmed"], grade["held"], grade["unchecked"]), (30, 0, 0))

    def test_findings_past_the_call_limit_are_checked_in_further_calls_highest_severity_first(self):
        items = [item(severity="low", title="low one")] * 2 + [item(severity="high", title="high one")] * 2
        with mock.patch.object(gr, "MAX_STRICT", 2):
            grade, calls = self.go(items, verdicts((1, "confirmed"), (2, "confirmed")))
        self.assertEqual([r["verdict"] for r in grade["items"]], ["confirmed"] * 4)
        self.assertEqual((grade["held"], len(calls)), (0, 2))

    def test_a_tight_token_budget_shrinks_the_windows_instead_of_leaving_findings_out(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(tmp, ignore_errors=True))
        (tmp / "src").mkdir()
        (tmp / "src" / "a.py").write_text("\n".join(f"line {n}" for n in range(1, 201)))
        items = [item(line=100, title="Problem one")]
        big = len(gr.check_prompt(items, tmp, DIFF, None, [""], gr.STRICT_RADIUS)[0]) / gr.CHARS_PER_TOKEN
        small = len(gr.check_prompt(items, tmp, DIFF, None, [""], gr.SMALL_RADIUS)[0]) / gr.CHARS_PER_TOKEN
        cap = int((big + small) / 2) + gr.RESERVED_TOKENS
        with mock.patch.object(pr, "claude_tokens_used", lambda: 0):
            grade, calls = self.go(items, verdicts((1, "confirmed")), work=tmp, settings={"claude_cap": cap})
        self.assertEqual((grade["confirmed"], grade["held"], len(calls)), (1, 0, 1))

    def test_findings_past_every_batch_are_held(self):
        items = [item(severity="low", title=f"low {n}") for n in range(3)]
        with mock.patch.object(gr, "MAX_STRICT", 1), mock.patch.object(gr, "MAX_BATCHES", 2):
            grade, calls = self.go(items, verdicts((1, "confirmed")))
        self.assertEqual([r["verdict"] for r in grade["items"]], ["confirmed", "confirmed", None])
        self.assertIn("too many findings for the checks of one review", grade["items"][2]["reason"])
        self.assertEqual((grade["held"], len(calls)), (1, 2))

    def test_confirm_and_cannot_tell_are_read_as_confirmed_and_unverified(self):
        grade, _ = self.go([item(), item(title="Second problem")], json.dumps({"verdicts": [{"n": 1, "verdict": "confirm"}, {"n": 2, "verdict": "cannot_tell", "reason": "r"}]}))
        self.assertEqual([r["verdict"] for r in grade["items"]], ["confirmed", "unverified"])
        self.assertEqual(gr.parse_verdicts('{"verdicts": [{"n": 1, "verdict": "confirm"}]}', 1, ("keep", "drop")), {})

    def test_only_small_windows_are_sent(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(tmp, ignore_errors=True))
        (tmp / "src").mkdir()
        (tmp / "src" / "a.py").write_text("\n".join(f"line {n}" for n in range(1, 101)))
        _, calls = self.go([item(line=50)], verdicts((1, "confirmed")), work=tmp)
        code = calls[0][1].split("<code")[1].split("</code>")[0]
        self.assertTrue("   38 line 38" in code and "   62 line 62" in code and "   37 line" not in code and "   63 line" not in code)

    def test_a_failed_or_empty_call_marks_the_whole_check_failed(self):
        grade, _ = self.go([item(), item(title="Second problem")], RuntimeError("down"))
        self.assertEqual((grade["failed"], grade["held"], grade["confirmed"]), (True, 2, 0))
        grade, _ = self.go([item()], "nothing useful")
        self.assertEqual((grade["failed"], grade["held"]), (True, 1))
        self.assertEqual(grade["items"][0]["reason"], "no answer from the check")

    def test_a_partial_answer_holds_only_the_unanswered_findings(self):
        grade, _ = self.go([item(), item(title="Second problem")], verdicts((1, "confirmed")))
        self.assertEqual((grade["failed"], grade["confirmed"], grade["held"]), (False, 1, 1))

    def test_nothing_to_send_is_not_a_failure(self):
        grade, calls = self.go([item(path="src/gone.py")], "{}", own="oc_kimi")
        self.assertEqual((calls, grade["failed"], grade["dropped"], grade["held"]), ([], False, 1, 0))

    def test_the_prompt_asks_for_proof_and_carries_the_evidence(self):
        _, calls = self.go([item()], verdicts((1, "confirmed")), evidence=["Row can be None, I read db.get."])
        self.assertIn("<claimed_evidence>\nRow can be None, I read db.get.\n</claimed_evidence>", calls[0][1])
        self.assertIn("is a claim, not proof", calls[0][2])
        self.assertIn("never confirmed", calls[0][2])

    def test_the_self_check_costs_no_claude_tokens_and_a_keep_changes_nothing(self):
        grade, calls = self.go([item()], verdicts((1, "confirmed")), own="oc_kimi", selfcheck=verdicts((1, "keep")))
        self.assertEqual([c[0] for c in calls], ["oc_kimi", "sonnet"])
        self.assertEqual(grade["confirmed"], 1)


class Settings(Base):
    def test_strict_is_the_default_and_only_the_two_values_are_accepted(self):
        self.assertEqual(pr.load_settings()["check_strictness"], "strict")
        self.assertEqual(pr.update_settings({"check_strictness": "lenient"})["check_strictness"], "lenient")
        for bad in ("off", "", None, True):
            with self.assertRaises(ValueError):
                pr.update_settings({"check_strictness": bad})
        self.assertEqual(pr.load_settings()["check_strictness"], "lenient")

    def test_every_preset_sets_it(self):
        import presets
        self.assertTrue(all(p["settings"].get("check_strictness") == "strict" for p in presets.PRESETS))


if __name__ == "__main__":
    unittest.main()
