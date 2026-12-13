import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import blocking
import board
import findings as fd
import fixcheck
import grading
import pr_review as pr
import ready as rd
import reviewer
from test_board import SHA, SHA2, SHA3, T0, BoardBase, Hub

OC = {"oc_kimi": "kimi-k3"}
DIFF_A = "diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n@@ -1 +1 @@\n-x\n+y\n"
DIFF_B = "diff --git a/b.py b/b.py\n--- a/b.py\n+++ b/b.py\n@@ -1 +1 @@\n-x\n+y\n"
ALL = {"github": True, "claude": True, "opencode": True}


def verdicts(*rows):
    return json.dumps({"verdicts": [dict(n=n, **row) for n, row in enumerate(rows, 1)]})


FIXED = {"verdict": "fixed", "reason": "the guard is there", "proof": "a.py:5"}
CONFIRM = {"verdict": "confirm", "reason": "the code shows the guard"}


class Pulls(Hub):
    head = SHA

    def gh(self, path, accept=None):
        if path == "/repos/o/a/pulls/1":
            return json.dumps({"state": "open", "head": {"sha": self.head}}).encode()
        return super().gh(path, accept)


class FixBase(BoardBase):
    def setUp(self):
        super().setUp()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        for p in (mock.patch.object(pr, "OPENCODE_MODELS", OC), mock.patch.object(pr, "MODELS", pr.CLAUDE_MODELS + tuple(OC)),
                  mock.patch.object(pr, "configured", lambda: ALL), mock.patch.object(pr, "checkout", self.checkout),
                  mock.patch.object(pr, "run_claude", self.run_claude), mock.patch.object(reviewer, "compare_diff", lambda repo, base, head: self.diff)):
            p.start()
            self.addCleanup(p.stop)
        pr.update_settings({"default_reviewer": "opencode", "opencode_model": "oc_kimi"})
        self.calls, self.diff, self.checkouts = [], DIFF_A, 0
        self.first, self.confirm, self.down = verdicts(FIXED), verdicts(CONFIRM), None
        self.hub = self.use(Pulls())

    def checkout(self, repo, number, sha=None):
        self.checkouts += 1
        work = Path(tempfile.mkdtemp(dir=self.tmp.name))
        (work / "src").mkdir()
        for name in ("a.py", "src/My File.cs", "src/a,b.cs"):
            (work / name).write_text("\n".join(f"line {n}" for n in range(1, 60)))
        return work

    def run_claude(self, prompt, system, model, effort, cwd, max_turns=None, deadline=None):
        self.calls.append({"model": model, "prompt": prompt, "tools": cwd is not None})
        pr.usage_add(model, {"input_tokens": 100, "output_tokens": 50})
        if self.down == model:
            raise RuntimeError("down")
        if model == "oc_kimi":
            return self.first
        return self.confirm(prompt) if callable(self.confirm) else self.confirm

    def seed(self, items=({},), at=SHA2, **kw):
        self.store("sonnet", [dict({"raised": at, "history": [{"sha": at, "status": "open", "note": "", "at": T0}]}, **i) for i in items])

    def finding(self, n=0):
        return fd.load("o/a", 1, "sonnet")["findings"][n]

    def run_pass(self, sha=SHA):
        self.hub.head = sha
        return fixcheck.run("o/a", 1, sha, now=T0 + 500)

    def models(self):
        return [c["model"] for c in self.calls]


class Ticking(FixBase):
    def test_a_finding_fixed_by_the_first_pass_and_confirmed_by_claude_is_ticked(self):
        self.seed()
        self.review(SHA2)
        self.post(SHA2)
        self.assertIn("- [ ] **A-F1**", self.body())
        saved = self.run_pass()
        f = self.finding()
        self.assertEqual((f["status"], f["fixed"]["sha"], f["fixed"]["proof"], f["fixed"]["confirmed"], f["fixed"]["by"]), ("resolved", SHA, "a.py:5", "sonnet", "oc_kimi"))
        self.assertNotIn("proposed", f)
        self.assertEqual(self.models(), ["oc_kimi", "sonnet"])
        self.assertEqual([c["tools"] for c in self.calls], [True, False])
        self.assertTrue(saved["done"])
        body = self.body()
        self.assertIn("- [x] **A-F1**", body)
        self.assertIn("**Findings** 0 open, 1 resolved", body)
        self.assertIn("**Fix check** `abcdef1`: 1 fixed and ticked", body)
        self.assertEqual(saved["passes"][-1]["claude_tokens"], 150)
        self.assertEqual(saved["passes"][-1]["opencode_tokens"], 150)

    def test_still_open_ticks_nothing_and_needs_no_claude_call(self):
        self.seed()
        self.first = verdicts({"verdict": "still_open", "reason": "still crashes", "proof": ""})
        self.run_pass()
        self.assertEqual(self.models(), ["oc_kimi"])
        f = self.finding()
        self.assertEqual((f["status"], f.get("fixed"), f.get("checked")), ("open", None, SHA))

    def test_cannot_tell_ticks_nothing_and_is_flagged(self):
        self.seed()
        self.review(SHA2)
        self.post(SHA2)
        self.first = verdicts({"verdict": "cannot_tell", "reason": "needs the database", "proof": ""})
        self.run_pass()
        self.assertEqual(self.models(), ["oc_kimi"])
        self.assertEqual(self.finding()["unsure"]["reason"], "needs the database")
        self.assertIn("_Could not be verified: needs the database._", self.body())
        self.assertIn("1 could not be verified", self.body())

    def test_a_fixed_proposal_without_a_proof_in_the_code_is_not_proposed(self):
        self.seed()
        for proof in ("", "a.py:999", "missing.py:3", "../a.py:3", "not a proof"):
            self.first = verdicts({"verdict": "fixed", "reason": "gone", "proof": proof})
            self.calls.clear()
            self.run_pass()
            self.assertEqual(self.models(), ["oc_kimi"], proof)
            f = self.finding()
            self.assertEqual((f["status"], f.get("proposed"), f.get("fixed")), ("open", None, None), proof)

    def test_claude_rejecting_a_proposal_leaves_the_finding_open(self):
        self.seed()
        self.confirm = verdicts({"verdict": "reject", "reason": "the guard is on another branch"})
        self.run_pass()
        f = self.finding()
        self.assertEqual((f["status"], f.get("fixed"), f.get("proposed")), ("open", None, None))
        self.assertIn("Claude did not confirm the fix. the guard is on another branch", f["history"][-1]["note"])

    def test_a_reviewer_marking_it_resolved_is_not_enough_and_claude_still_has_to_confirm(self):
        self.seed([{"status": "resolved", "history": [{"sha": SHA, "status": "resolved", "note": "guard added at line 5", "at": T0}]}], at=SHA)
        self.assertFalse(board.ticked(self.finding()))
        self.run_pass()
        self.assertEqual(self.models(), ["oc_kimi", "sonnet"])
        self.assertTrue(board.ticked(self.finding()))
        self.assertEqual(self.finding()["fixed"]["by"], "oc_kimi")


class FailClosed(FixBase):
    def test_claude_unavailable_ticks_nothing_and_the_proposal_waits_for_confirmation(self):
        self.seed()
        self.review(SHA2)
        self.post(SHA2)
        self.down = "sonnet"
        saved = self.run_pass()
        f = self.finding()
        self.assertEqual((f["status"], f.get("fixed")), ("open", None))
        self.assertEqual(f["proposed"]["sha"], SHA)
        self.assertFalse(saved["done"])
        self.assertEqual(saved["counts"]["awaiting"], 1)
        self.assertIn("1 awaiting Claude confirmation", saved["note"])
        self.assertIn("- [ ] **A-F1** (high) Null check missing (`a.py:3`) _Awaiting confirmation._", self.body())
        self.assertIn("**Findings** 1 open, 0 resolved", self.body())

    def test_when_claude_is_back_only_the_confirmation_is_asked_again(self):
        self.seed()
        self.down = "sonnet"
        self.run_pass()
        self.down = None
        self.calls.clear()
        self.run_pass()
        self.assertEqual(self.models(), ["sonnet"])
        self.assertTrue(board.ticked(self.finding()))

    def test_the_first_pass_failing_ticks_nothing_and_never_calls_claude(self):
        self.seed()
        self.down = "oc_kimi"
        saved = self.run_pass()
        self.assertEqual(self.models(), ["oc_kimi"])
        self.assertEqual(self.finding()["status"], "open")
        self.assertIn("the first pass failed", saved["note"])
        self.assertFalse(saved["done"])

    def test_an_unreadable_claude_answer_ticks_nothing(self):
        self.seed()
        for answer in ("no json at all", verdicts({"verdict": "yes", "reason": ""}), json.dumps({"verdicts": [{"n": 9, "verdict": "confirm"}]}), "{}"):
            self.confirm = answer
            self.run_pass()
            self.assertFalse(board.ticked(self.finding()), answer)

    def test_a_checkout_that_fails_ticks_nothing(self):
        self.seed()
        with mock.patch.object(pr, "checkout", side_effect=RuntimeError("no network")):
            saved = self.run_pass()
        self.assertEqual(self.calls, [])
        self.assertFalse(board.ticked(self.finding()))
        self.assertIn("failed, so no box was ticked", saved["note"])

    def test_a_rate_limit_ticks_nothing_and_does_not_use_up_a_try(self):
        self.seed()
        for _ in range(fixcheck.TRIES + 1):
            with mock.patch.object(pr, "checkout", side_effect=pr.RateLimited("later")):
                saved = self.run_pass()
            self.assertFalse(board.ticked(self.finding()))
            self.assertEqual(saved["tries"][SHA], 0)
            self.assertTrue(fixcheck.due({"repo": "o/a", "number": 1, "sha": SHA, "draft": False}))
        with mock.patch.object(pr, "checkout", side_effect=RuntimeError("no network")):
            self.assertEqual(self.run_pass()["tries"][SHA], 1)

    def test_over_the_claude_token_cap_nothing_is_ticked_and_the_proposal_waits(self):
        self.seed()
        with mock.patch.object(grading, "remaining_tokens", lambda cap: 10):
            saved = self.run_pass()
        self.assertEqual(self.models(), ["oc_kimi"])
        f = self.finding()
        self.assertEqual((f["status"], f["proposed"]["sha"]), ("open", SHA))
        self.assertEqual(saved["counts"]["awaiting"], 1)
        self.assertIn("token cap", saved["note"])

    def test_claude_never_confirms_something_that_was_never_proposed(self):
        self.seed([{}, {"title": "Second problem", "line": 4}])
        self.first = verdicts(FIXED, {"verdict": "still_open", "reason": "still there", "proof": ""})
        self.confirm = json.dumps({"verdicts": [{"n": 1, "verdict": "confirm", "reason": "ok"}, {"n": 2, "verdict": "confirm", "reason": "ok"}]})
        self.run_pass()
        self.assertEqual([board.ticked(f) for f in fd.load("o/a", 1, "sonnet")["findings"]], [True, False])

    def test_a_finding_dismissed_while_the_pass_ran_is_left_alone(self):
        self.seed()
        real = self.run_claude

        def dismiss_then_answer(prompt, system, model, effort, cwd, max_turns=None, deadline=None):
            if model == "sonnet":
                fd.set_status("o/a", 1, "sonnet", "F1", "dismissed", "nomad", "not real")
            return real(prompt, system, model, effort, cwd)
        with mock.patch.object(pr, "run_claude", dismiss_then_answer):
            self.run_pass()
        self.assertEqual(self.finding()["status"], "dismissed")
        self.assertFalse(board.ticked(self.finding()))


class SkipRules(FixBase):
    def test_no_open_findings_costs_nothing(self):
        self.seed([{"status": "dismissed"}, {"status": "resolved", "fixed": {"sha": SHA2, "reason": "ok", "at": T0}}])
        saved = self.run_pass()
        self.assertEqual((self.calls, self.checkouts), ([], 0))
        self.assertTrue(saved["done"])
        self.assertEqual(saved["note"], "nothing to check")
        self.assertEqual(self.hub.writes, [])

    def test_a_commit_that_touches_none_of_the_findings_files_costs_nothing_and_leaves_the_boxes(self):
        self.seed()
        self.diff = DIFF_B
        saved = self.run_pass()
        self.assertEqual((self.calls, self.checkouts), ([], 0))
        self.assertEqual(self.finding()["status"], "open")
        self.assertTrue(saved["done"])

    def test_a_commit_that_touches_the_file_is_checked(self):
        self.seed()
        self.diff = DIFF_A
        self.run_pass()
        self.assertEqual(len(self.calls), 2)

    def test_an_unknown_diff_counts_as_touched(self):
        self.seed()
        self.diff = None
        self.run_pass()
        self.assertEqual(len(self.calls), 2)

    def test_a_finding_the_reviewer_just_rechecked_at_this_commit_is_not_checked_again(self):
        self.seed(at=SHA)
        saved = self.run_pass()
        self.assertEqual(self.calls, [])
        self.assertTrue(saved["done"])

    def test_a_proposal_for_unchanged_code_is_confirmed_on_a_later_commit_without_the_first_pass(self):
        self.seed([{"proposed": {"sha": SHA2, "by": "oc_kimi", "reason": "guard", "proof": "a.py:5", "at": T0}, "checked": SHA2}])
        self.diff = DIFF_B
        self.run_pass(SHA3)
        self.assertEqual(self.models(), ["sonnet"])
        self.assertTrue(board.ticked(self.finding()))

    def test_every_pass_makes_at_most_one_claude_call_however_many_findings(self):
        self.seed([{"title": f"Problem {n}", "line": n, "kind": "style"} for n in range(1, 6)])
        self.first = verdicts(*[dict(FIXED, proof=f"a.py:{n + 3}") for n in range(1, 6)])
        self.confirm = verdicts(*[CONFIRM] * 5)
        saved = self.run_pass()
        self.assertEqual(self.models(), ["oc_kimi", "sonnet"])
        for n in range(1, 6):
            self.assertIn(f"Problem {n}", self.calls[1]["prompt"])
        self.assertEqual(saved["counts"]["fixed"], 5)
        self.assertTrue(all(board.ticked(f) for f in fd.load("o/a", 1, "sonnet")["findings"]))

    def test_claude_gets_titles_evidence_and_small_windows_not_whole_files(self):
        self.seed()
        self.run_pass()
        prompt = self.calls[1]["prompt"]
        self.assertIn("Null check missing", prompt)
        self.assertIn("the guard is there (proof a.py:5)", prompt)
        self.assertIn("    5 line 5", prompt)
        self.assertNotIn("line 59", prompt)
        self.assertLess(len(prompt), 4000)
        self.assertFalse(self.calls[1]["tools"])

    def test_confirmation_gets_bounded_valid_related_code_windows(self):
        self.seed()
        self.first = verdicts(dict(FIXED, proofs=["a.py:45", "../outside:1", "missing.py:1"]))
        self.run_pass()
        prompt = self.calls[1]["prompt"]
        self.assertIn("Code, a.py:45", prompt)
        self.assertIn("   45 line 45", prompt)
        self.assertNotIn("../outside", prompt)
        self.assertNotIn("missing.py", prompt)
        self.assertTrue(board.ticked(self.finding()))

    def test_the_supervisor_is_the_configured_checker_at_low_effort(self):
        self.seed()
        pr.update_settings({"opencode_checker": "opus"})
        self.run_pass()
        self.assertEqual(self.models(), ["oc_kimi", "opus"])

    def test_claude_only_servers_use_the_claude_model_for_the_first_pass(self):
        self.seed()
        with mock.patch.object(pr, "OPENCODE_MODELS", {}):
            pr.update_settings({"default_reviewer": "claude", "claude_model": "haiku"})
            self.run_pass()
        self.assertEqual(self.models()[0], "haiku")


class Readiness(FixBase):
    def evaluate(self):
        pr.save_review("o/a", 1, SHA, "sonnet", {"state": "done", "model": "sonnet", "finished": 1000, "truncated": False, "findings_listed": True})
        row = {"repo": "o/a", "number": 1, "sha": SHA, "draft": False}
        return rd.evaluate(row, pr.load_settings()["ready_allows"])

    def test_ready_follows_the_boxes(self):
        self.seed()
        out = self.evaluate()
        self.assertEqual((out["state"], out["why"]), ("not_ready", "1 open finding (A-F1)"))
        self.run_pass()
        self.assertEqual(self.evaluate()["state"], "ready")

    def test_a_reviewers_own_fixed_does_not_make_it_ready_until_claude_confirms(self):
        self.seed([{"status": "resolved", "history": [{"sha": SHA, "status": "resolved", "note": "fixed", "at": T0}]}], at=SHA)
        self.assertEqual(self.evaluate()["state"], "not_ready")
        self.down = "sonnet"
        self.run_pass()
        self.assertEqual(self.evaluate()["state"], "not_ready")
        self.down = None
        self.run_pass()
        self.assertEqual(self.evaluate()["state"], "ready")

    def test_dismissed_findings_never_stop_it_and_an_untouched_unticked_one_does(self):
        self.seed([{"status": "dismissed"}, {"title": "Other", "path": "b.py"}])
        self.diff = DIFF_A
        self.assertEqual(self.evaluate()["state"], "not_ready")
        self.run_pass()
        self.assertEqual(self.evaluate()["why"], "1 open finding (A-F2)")

    def test_with_separate_comments_resolved_counts_as_before(self):
        pr.update_settings({"comment_style": "separate"})
        self.seed([{"status": "resolved"}])
        self.assertEqual(self.evaluate()["state"], "ready")

    def test_a_pass_that_ticks_everything_updates_the_board_and_readiness_in_one_step(self):
        self.seed()
        self.review(SHA2)
        self.post(SHA2)
        with mock.patch.object(rd, "refresh") as refresh:
            self.run_pass()
        refresh.assert_called_once_with("o/a", 1)
        self.assertIn("- [x] **A-F1**", self.body())


class PeopleAndBoard(FixBase):
    def test_a_person_unticking_a_box_is_respected_until_claude_confirms_again(self):
        self.seed()
        self.review(SHA2)
        self.post(SHA2)
        self.run_pass()
        self.assertIn("- [x] **A-F1**", self.body())
        self.hub.boards()[0]["body"] = self.body().replace("- [x] **A-F1**", "- [ ] **A-F1**")
        board.publish("o/a", 1)
        self.assertEqual(self.finding()["status"], "open")
        self.assertIn("- [ ] **A-F1**", self.body())
        self.calls.clear()
        self.run_pass()
        self.assertEqual(self.calls, [])
        self.assertIn("- [ ] **A-F1**", self.body())
        self.diff = DIFF_A
        self.run_pass(SHA3)
        self.assertEqual(self.models(), ["oc_kimi", "sonnet"])
        self.assertIn("- [x] **A-F1**", self.body())

    def test_a_person_ticking_an_open_box_does_not_resolve_it(self):
        self.seed()
        self.review(SHA2)
        self.post(SHA2)
        self.hub.boards()[0]["body"] = self.body().replace("- [ ] **A-F1**", "- [x] **A-F1**")
        board.publish("o/a", 1)
        self.assertEqual(self.finding()["status"], "open")
        self.assertIn("- [ ] **A-F1**", self.body())


class Triggers(FixBase):
    def row(self, sha=SHA, draft=False):
        return {"repo": "o/a", "number": 1, "sha": sha, "draft": draft}

    def test_it_runs_after_a_review_only_with_the_board_and_github(self):
        self.seed()
        self.assertIsNotNone(fixcheck.after_review("o/a", 1, SHA, "sonnet"))
        pr.update_settings({"comment_style": "separate"})
        self.calls.clear()
        self.seed()
        self.assertIsNone(fixcheck.after_review("o/a", 1, SHA, "sonnet"))
        self.assertEqual(self.calls, [])
        pr.update_settings({"comment_style": "board"})
        with mock.patch.object(pr, "configured", lambda: {"github": False}):
            self.assertIsNone(fixcheck.after_review("o/a", 1, SHA, "sonnet"))

    def test_an_opencode_review_takes_the_claude_slot_and_a_claude_review_does_not(self):
        self.seed()
        seen = []
        with mock.patch.object(fixcheck, "run", lambda *a: seen.append(pr.CLAUDE_SLOT._value) or {}):
            fixcheck.after_review("o/a", 1, SHA, "oc_kimi")
            fixcheck.after_review("o/a", 1, SHA, "sonnet")
        self.assertEqual(seen, [pr.CLAUDE_SLOTS - 1, pr.CLAUDE_SLOTS])

    def test_after_review_and_soon_do_not_run_together_for_the_same_pull_request(self):
        self.seed()
        with fixcheck.RUNNING_LOCK:
            fixcheck.RUNNING.add(("o/a", 1))
        self.addCleanup(fixcheck.RUNNING.discard, ("o/a", 1))
        self.assertIsNone(fixcheck.after_review("o/a", 1, SHA, "sonnet"))
        self.assertEqual(self.calls, [])
        fixcheck.RUNNING.discard(("o/a", 1))
        seen = []

        def check_locked(repo, number, sha):
            seen.append(fixcheck.soon(repo, number, sha))
            return {}
        with mock.patch.object(fixcheck, "run", side_effect=check_locked):
            self.assertEqual(fixcheck.after_review("o/a", 1, SHA, "sonnet"), {})
        self.assertEqual(seen, [False])
        self.assertNotIn(("o/a", 1), fixcheck.RUNNING)

    def test_a_new_head_commit_starts_one_pass_per_cycle(self):
        self.seed()
        with mock.patch.object(fixcheck, "soon", return_value=True) as soon:
            self.assertEqual(fixcheck.cycle([(self.row(), {}), (dict(self.row(), number=2), {})]), 1)
        soon.assert_called_once_with("o/a", 1, SHA)

    def test_a_push_to_a_fork_starts_a_pass_only_for_an_author_with_write_access(self):
        self.seed()
        fork = dict(self.row(), fork=True, author="stranger")

        def unreadable(repo, login):
            blocking.LOOKUP.failed = True
            return False
        with mock.patch.object(fixcheck, "soon", return_value=True) as soon:
            with mock.patch.object(blocking, "authorized", unreadable):
                self.assertEqual(fixcheck.cycle([(fork, {})]), 0)
            with mock.patch.object(blocking, "authorized", return_value=False) as asked:
                self.assertEqual((fixcheck.cycle([(fork, {})]), fixcheck.cycle([(fork, {})])), (0, 0))
            self.assertEqual(asked.call_count, 1, "a failed lookup is tried again, an answer is kept until the pull request changes")
            soon.assert_not_called()
            pr.pacing.force("o/a", 1)
            with mock.patch.object(blocking, "authorized", return_value=True):
                self.assertEqual(fixcheck.cycle([(fork, {})]), 1)

    def test_an_unchanged_pull_request_is_not_looked_at_again_until_it_changes_or_is_forced(self):
        self.seed()
        with mock.patch.object(fixcheck, "soon", return_value=True), mock.patch.object(fixcheck, "due", wraps=fixcheck.due) as due:
            self.assertEqual(fixcheck.cycle([(self.row(), {})]), 1)
            self.assertEqual((fixcheck.cycle([(self.row(), {})]), due.call_count), (0, 1))
            self.assertEqual((fixcheck.cycle([(self.row(SHA3), {})]), due.call_count), (1, 2))
            self.assertEqual((fixcheck.cycle([(self.row(SHA3), {})]), due.call_count), (0, 2))
            pr.pacing.force("o/a", 1)
            fixcheck.cycle([(self.row(SHA3), {})])
            self.assertEqual(due.call_count, 3)

    def test_nothing_starts_for_drafts_settled_heads_or_without_findings(self):
        self.seed([{}, {"title": "Other", "path": "b.py"}])
        self.assertTrue(fixcheck.due(self.row(draft=True)))
        self.assertTrue(fixcheck.due(self.row()))
        fixcheck.run("o/a", 1, SHA)
        self.assertFalse(fixcheck.due(self.row()))
        self.assertTrue(fixcheck.due(self.row(SHA3)))
        self.seed([{"status": "dismissed"}])
        self.assertFalse(fixcheck.due(self.row(SHA3)))

    def test_a_pass_that_is_waiting_for_claude_is_retried_a_bounded_number_of_times(self):
        self.seed()
        self.down = "sonnet"
        for _ in range(fixcheck.TRIES):
            self.assertTrue(fixcheck.due(self.row()))
            fixcheck.run("o/a", 1, SHA)
        self.assertFalse(fixcheck.due(self.row()))
        self.assertTrue(fixcheck.due(self.row(SHA3)))

    def test_a_review_running_for_the_head_holds_the_pass_back(self):
        self.seed()
        pr.RUNNING[("o/a", 1, SHA, "oc_kimi")] = {"state": "running"}
        self.addCleanup(pr.RUNNING.clear)
        self.assertFalse(fixcheck.due(self.row()))

    def test_process_job_runs_the_pass_after_posting(self):
        with mock.patch.object(pr, "run_job"), mock.patch.object(pr, "post_review"), mock.patch.object(fixcheck, "after_review") as after:
            pr.process_job(("o/a", 1, SHA, "sonnet", "low"))
        after.assert_called_once_with("o/a", 1, SHA, "sonnet")


def confirm_each(prompt):
    return verdicts(*[CONFIRM] * prompt.count("\nEvidence from the first reviewer:"))


def proposal(n, proof=None, sha=SHA):
    return {"title": f"Problem {n}", "line": n % 50 + 3, "kind": "style", "checked": sha,
            "proposed": {"sha": sha, "by": "oc_kimi", "reason": "guard", "proof": proof or f"a.py:{n % 50 + 3}", "at": T0}}


class Stale(FixBase):
    def during_first(self, change):
        real = self.run_claude
        def hook(prompt, system, model, effort, cwd, max_turns=None, deadline=None):
            if model == "oc_kimi":
                change()
            return real(prompt, system, model, effort, cwd)
        return mock.patch.object(pr, "run_claude", hook)

    def during_confirm(self, change):
        real = self.run_claude

        def hook(prompt, system, model, effort, cwd, max_turns=None, deadline=None):
            if model == "sonnet":
                change()
            return real(prompt, system, model, effort, cwd)
        return mock.patch.object(pr, "run_claude", hook)

    def edit(self, change):
        with pr.FILE_LOCK:
            store = fd.load("o/a", 1, "sonnet")
            change(store["findings"][0])
            fd.save("o/a", 1, "sonnet", store)

    def assert_left_alone(self, saved, status="open"):
        f = self.finding()
        self.assertEqual((f["status"], f.get("fixed")), (status, None))
        self.assertFalse(board.ticked(f))
        self.assertFalse(saved["done"])
        self.assertEqual(saved["counts"]["fixed"], 0)
        self.assertIn("dropped", saved["note"])
        return f

    def test_first_pass_cannot_propose_after_a_person_reopens_the_finding(self):
        self.seed()
        with self.during_first(lambda: fd.set_status("o/a", 1, "sonnet", "F1", "open", "nomad")):
            saved = self.run_pass()
        self.assertNotIn("proposed", self.finding())
        self.assertEqual(self.finding()["history"][-1]["note"], "by nomad")
        self.assertEqual(self.models(), ["oc_kimi"])
        self.assertFalse(saved["done"])
        self.assertIn("first-pass answer dropped", saved["note"])
        self.assertEqual(saved["tries"][SHA], 0)
        self.assertTrue(fixcheck.due({"repo": "o/a", "number": 1, "sha": SHA, "draft": False}))

    def test_first_pass_cannot_propose_after_the_head_moves(self):
        self.seed()
        with self.during_first(lambda: setattr(self.hub, "head", SHA3)):
            saved = self.run_pass()
        self.assertNotIn("proposed", self.finding())
        self.assertEqual(self.models(), ["oc_kimi"])
        self.assertFalse(saved["done"])
        self.assertIn("first-pass answer dropped", saved["note"])

    def test_first_pass_cannot_overwrite_a_newer_review_or_changed_classification(self):
        self.seed()
        def update():
            with pr.FILE_LOCK:
                store = fd.load("o/a", 1, "sonnet")
                store["findings"][0]["severity"] = "medium"
                store["findings"][0]["history"].append({"sha": SHA3, "status": "open", "note": "new review", "at": T0 + 400})
                fd.save("o/a", 1, "sonnet", store)
        with self.during_first(update):
            saved = self.run_pass()
        f = self.finding()
        self.assertNotIn("proposed", f)
        self.assertEqual((f["severity"], f["history"][-1]["note"]), ("medium", "new review"))
        self.assertEqual(self.models(), ["oc_kimi"])
        self.assertFalse(saved["done"])

    def test_unchanged_first_pass_items_can_still_be_confirmed(self):
        self.seed([{"title": "First issue"}, {"title": "Second issue", "line": 5}])
        self.first = verdicts(FIXED, FIXED)
        with self.during_first(lambda: fd.set_status("o/a", 1, "sonnet", "F1", "open", "nomad")):
            saved = self.run_pass()
        findings = fd.load("o/a", 1, "sonnet")["findings"]
        self.assertEqual([(f["id"], f["status"]) for f in findings], [("F1", "open"), ("F2", "resolved")])
        self.assertEqual(saved["counts"]["fixed"], 1)
        self.assertFalse(saved["done"])

    def test_reopening_an_existing_proposal_stays_open_after_the_batch_retries(self):
        self.seed([proposal(1), {"title": "Another issue", "line": 9}])
        with self.during_first(lambda: fd.set_status("o/a", 1, "sonnet", "F1", "open", "nomad")):
            saved = self.run_pass()
        first = self.finding()
        self.assertEqual(first["status"], "open")
        self.assertNotIn("proposed", first)
        self.assertEqual(saved["counts"]["fixed"], 1)
        self.assertFalse(saved["done"])
        self.assertEqual(saved["tries"][SHA], 0)
        self.assertTrue(fixcheck.due({"repo": "o/a", "number": 1, "sha": SHA, "draft": False}))
        self.calls.clear()
        self.run_pass()
        self.assertEqual(self.models(), [])
        self.assertEqual(self.finding()["status"], "open")
        self.assertNotIn("proposed", self.finding())

    def test_a_confirmation_that_comes_back_after_a_newer_open_decision_does_not_resolve_the_finding(self):
        self.seed([proposal(1)])
        newer = {"sha": SHA3, "status": "open", "note": "still crashes at the new head", "at": T0 + 400}
        with self.during_confirm(lambda: self.edit(lambda f: f["history"].append(newer))):
            saved = self.run_pass()
        f = self.assert_left_alone(saved)
        self.assertEqual(f["history"][-1], newer)
        self.assertEqual(f["proposed"]["sha"], SHA)

    def test_a_finding_a_person_reopened_while_the_check_ran_is_not_resolved(self):
        self.seed([proposal(1)])
        with self.during_confirm(lambda: fd.set_status("o/a", 1, "sonnet", "F1", "open", "nomad")):
            saved = self.run_pass()
        f = self.assert_left_alone(saved)
        self.assertNotIn("proposed", f)
        self.assertEqual(f["history"][-1]["note"], "by nomad")

    def test_a_proposal_removed_while_the_check_ran_is_not_resolved(self):
        self.seed([proposal(1)])
        with self.during_confirm(lambda: self.edit(lambda f: f.pop("proposed"))):
            saved = self.run_pass()
        self.assert_left_alone(saved)

    def test_a_proposal_replaced_while_the_check_ran_is_left_for_its_own_check(self):
        self.seed([proposal(1)])
        newer = dict(proposal(1)["proposed"], sha=SHA3, proof="a.py:9", reason="another fix")
        with self.during_confirm(lambda: self.edit(lambda f: f.update(proposed=newer))):
            saved = self.run_pass()
        f = self.assert_left_alone(saved)
        self.assertEqual(f["proposed"], newer)

    def test_a_rejection_that_comes_back_late_does_not_drop_a_newer_proposal(self):
        self.seed([proposal(1)])
        self.confirm = verdicts({"verdict": "reject", "reason": "no"})
        newer = dict(proposal(1)["proposed"], sha=SHA3, proof="a.py:9")
        with self.during_confirm(lambda: self.edit(lambda f: f.update(proposed=newer))):
            self.run_pass()
        self.assertEqual(self.finding()["proposed"], newer)

    def test_a_head_that_moved_while_the_check_ran_resolves_nothing_and_the_later_head_is_checked_again(self):
        self.seed([proposal(1), proposal(2), proposal(3)])
        self.confirm = confirm_each
        with self.during_confirm(lambda: setattr(self.hub, "head", SHA3)):
            saved = self.run_pass()
        self.assertEqual([board.ticked(f) for f in fd.load("o/a", 1, "sonnet")["findings"]], [False] * 3)
        self.assertEqual((saved["counts"]["awaiting"], saved["done"]), (3, False))
        self.assertIn("3 answers dropped", saved["note"])
        self.assertEqual(self.finding()["proposed"]["sha"], SHA)
        self.calls.clear()
        self.diff = DIFF_B
        self.run_pass(SHA3)
        self.assertEqual(self.models(), ["sonnet"])
        self.assertTrue(all(board.ticked(f) for f in fd.load("o/a", 1, "sonnet")["findings"]))

    def test_a_head_that_cannot_be_read_resolves_nothing(self):
        self.seed([proposal(1)])
        with self.during_confirm(lambda: setattr(self.hub, "head", None)):
            saved = self.run_pass()
        self.assert_left_alone(saved)

    def test_a_later_review_that_still_finds_it_open_or_a_reopening_supersedes_the_proposal(self):
        self.seed([proposal(1), proposal(2)])
        store = fd.load("o/a", 1, "sonnet")
        fd.apply(store, {"previous": [{"id": "F1", "status": "open", "note": "still there"}], "new": []}, SHA3, "low")
        self.assertNotIn("proposed", store["findings"][0])
        self.assertIn("proposed", store["findings"][1])
        fd.set_status("o/a", 1, "sonnet", "F2", "open", "nomad")
        self.assertNotIn("proposed", fd.load("o/a", 1, "sonnet")["findings"][1])


class Backlog(FixBase):
    def setUp(self):
        super().setUp()
        self.confirm = confirm_each

    def confirms(self):
        return [c for c in self.calls if c["model"] == "sonnet"]

    def test_more_than_two_batches_of_proposals_are_all_confirmed_in_one_pass(self):
        self.seed([proposal(n) for n in range(1, 36)], at=SHA)
        saved = self.run_pass()
        self.assertEqual([c["prompt"].count("\nEvidence from") for c in self.confirms()], [15, 15, 5])
        self.assertTrue(all(board.ticked(f) for f in fd.load("o/a", 1, "sonnet")["findings"]))
        self.assertEqual((saved["counts"]["fixed"], saved["counts"]["awaiting"], saved["done"]), (35, 0, True))
        self.assertEqual(saved["tries"][SHA], 1)

    def test_proposals_without_code_at_the_front_cannot_hold_back_the_valid_ones(self):
        gone = [proposal(n, proof="gone.py:3") for n in range(1, 16)]
        self.seed(gone + [proposal(n) for n in range(16, 21)], at=SHA)
        saved = self.run_pass()
        found = fd.load("o/a", 1, "sonnet")["findings"]
        self.assertEqual([board.ticked(f) for f in found], [False] * 15 + [True] * 5)
        self.assertEqual(len(self.confirms()), 1)
        self.assertEqual(self.confirms()[0]["prompt"].count("\nEvidence from"), 5)
        self.assertEqual((saved["counts"]["fixed"], saved["counts"]["awaiting"], saved["done"]), (5, 15, False))
        self.assertIn("15 proposed fixes could not be verified", saved["note"])

    def test_the_token_cap_cuts_every_call_and_the_backlog_still_gets_through(self):
        self.seed([proposal(n) for n in range(1, 31)], at=SHA)
        room = grading.RESERVED_TOKENS + 1500
        with mock.patch.object(grading, "remaining_tokens", lambda cap: room):
            saved = self.run_pass()
        sizes = [c["prompt"].count("\nEvidence from") for c in self.confirms()]
        self.assertTrue(all(0 < n < grading.MAX_CHECK for n in sizes), sizes)
        self.assertTrue(all(len(c["prompt"]) // grading.CHARS_PER_TOKEN + grading.RESERVED_TOKENS <= room for c in self.confirms()))
        self.assertEqual((saved["counts"]["fixed"], saved["done"]), (30, True))

    def test_a_call_that_fails_keeps_what_earlier_calls_did_and_the_rest_waits(self):
        self.seed([proposal(n) for n in range(1, 21)], at=SHA)

        def answer(prompt):
            if len(self.confirms()) > 1:
                raise RuntimeError("down")
            return confirm_each(prompt)
        self.confirm = answer
        saved = self.run_pass()
        self.assertEqual((saved["counts"]["fixed"], saved["counts"]["awaiting"], saved["done"]), (15, 5, False))
        self.confirm = confirm_each
        self.run_pass()
        self.assertTrue(all(board.ticked(f) for f in fd.load("o/a", 1, "sonnet")["findings"]))

    def test_progress_continues_beyond_two_token_limited_passes(self):
        self.seed([proposal(n) for n in range(1, 36)], at=SHA)
        row = {"repo": "o/a", "number": 1, "sha": SHA, "draft": False}
        def budget(cap):
            return None if not self.confirms() else 0
        with mock.patch.object(grading, "remaining_tokens", side_effect=budget):
            for attempt in range(1, 4):
                self.assertTrue(fixcheck.due(row))
                self.calls.clear()
                saved = self.run_pass()
                self.assertEqual(saved["tries"][SHA], attempt)
                self.assertEqual(saved["failures"][SHA], 0)
                self.assertEqual(saved["done"], attempt == 3)
        self.assertTrue(all(board.ticked(f) for f in fd.load("o/a", 1, "sonnet")["findings"]))
        self.assertFalse(fixcheck.due(row))

    def test_no_progress_still_exhausts_the_retry_limit(self):
        self.seed([proposal(1)], at=SHA)
        self.down = "sonnet"
        row = {"repo": "o/a", "number": 1, "sha": SHA, "draft": False}
        for attempt in range(1, fixcheck.TRIES + 1):
            self.assertTrue(fixcheck.due(row))
            saved = self.run_pass()
            self.assertEqual(saved["failures"][SHA], attempt)
        self.assertFalse(fixcheck.due(row))

    def test_partial_confirmations_and_rejections_reset_failures_even_when_later_rate_limited(self):
        self.seed([proposal(n) for n in range(1, 21)], at=SHA)
        self.down = "sonnet"
        self.assertEqual(self.run_pass()["failures"][SHA], 1)
        self.down = None
        self.calls.clear()
        def answer(prompt):
            if len(self.confirms()) > 1:
                raise pr.RateLimited("later")
            return verdicts(*([CONFIRM] * 14 + [{"verdict": "reject", "reason": "not fixed"}]))
        self.confirm = answer
        saved = self.run_pass()
        self.assertEqual((saved["counts"]["fixed"], saved["counts"]["still_open"], saved["counts"]["awaiting"]), (14, 1, 5))
        self.assertEqual((saved["failures"][SHA], saved["tries"][SHA]), (0, 1))
        self.assertTrue(fixcheck.due({"repo": "o/a", "number": 1, "sha": SHA, "draft": False}))


class GitPaths(FixBase):
    def proposed(self, proof, **extra):
        self.first = verdicts(dict(FIXED, proof=proof, **extra))
        self.calls.clear()
        self.run_pass()
        return self.finding()

    def test_proofs_with_spaces_and_commas_reach_confirmation(self):
        self.seed()
        f = self.proposed("src/My File.cs:42", proofs=["src/a,b.cs:7", "a.py:45"])
        self.assertEqual((f["fixed"]["proof"], f["status"]), ("src/My File.cs:42", "resolved"))
        prompt = self.calls[1]["prompt"]
        self.assertIn("(proof src/My File.cs:42)", prompt)
        self.assertIn("   42 line 42", prompt)
        self.assertIn("Code, src/a,b.cs:7:", prompt)
        self.assertIn("Code, a.py:45:", prompt)

    def test_a_comma_name_is_a_valid_primary_proof(self):
        self.seed()
        self.assertEqual(self.proposed("src/a,b.cs:7")["fixed"]["proof"], "src/a,b.cs:7")

    def test_proofs_the_checkout_does_not_show_are_dropped_from_primary_and_extra_places_alike(self):
        for proof in ("../a.py:3", "src/../../a.py:3", "/etc/passwd:1", "missing.py:3", "src/My File.cs:0", "src/My File.cs:999", "src/My File.cs:x",
                      "src/My File.cs", "src/My File.cs:1234567", "src:3"):
            self.seed()
            f = self.proposed(proof)
            self.assertEqual((f["status"], f.get("proposed"), f.get("fixed")), ("open", None, None), proof)
            self.assertEqual(self.models(), ["oc_kimi"], proof)
        bad = ["../a.py:3", "missing.py:3", "src/My File.cs:0", "src/My File.cs:999", "src/My File.cs:x", "src/a,b.cs", 5, None]
        for n in range(0, len(bad), 4):
            self.seed()
            self.proposed("a.py:5", proofs=["src/a,b.cs:9"] + bad[n:n + 4])
            prompt = self.calls[1]["prompt"]
            self.assertEqual(prompt.count("Code, "), 2, bad[n:n + 4])
            self.assertIn("Code, src/a,b.cs:9:", prompt)

    def test_the_line_is_what_follows_the_last_colon(self):
        for text, want in (("src/My File.cs:42", ("src/My File.cs", 42)), ("a:b,c d.py:7", ("a:b,c d.py", 7)), ("a.py:12:3", ("a.py:12", 3)),
                           ("a.py", None), ("a.py:", None), (":3", None), ("a.py:x", None), ("a.py:1234567", None), ("a.py:3\n", None), ("a\x00.py:3", None), (None, None)):
            self.assertEqual(fixcheck.parse_proof(text), want, text)


class Spelling(FixBase):
    def test_the_saved_state_follows_a_case_only_change_of_the_repository_name(self):
        self.seed()
        saved = self.run_pass()
        self.assertEqual(os.listdir(pr.DATA / "fixcheck"), ["o__a"])
        with mock.patch.object(pr, "REPOS", ["O/A"]):
            self.assertEqual(fixcheck.state("O/A", 1), saved)
            self.assertEqual(os.listdir(pr.DATA / "fixcheck"), ["O__A"])


class Unavailable(FixBase):
    def no_checkout(self):
        return mock.patch.object(pr, "checkout", return_value=None)

    def test_a_checkout_that_is_not_there_is_a_deferred_pass_with_no_model_call(self):
        self.seed()
        with self.no_checkout():
            saved = self.run_pass()
        self.assertEqual(self.calls, [])
        f = self.finding()
        self.assertEqual((f["status"], f.get("unsure"), f.get("proposed"), f.get("checked")), ("open", None, None, None))
        self.assertEqual(saved["counts"]["deferred"], 1)
        self.assertFalse(saved["done"])
        self.assertIn("the checkout was unavailable", saved["note"])
        self.assertIn("1 not checked", saved["note"])
        self.assertTrue(fixcheck.due({"repo": "o/a", "number": 1, "sha": SHA, "draft": False}))

    def test_the_same_head_is_checked_and_confirmed_once_the_checkout_is_back(self):
        self.seed()
        with self.no_checkout():
            self.run_pass()
        saved = self.run_pass()
        self.assertEqual(self.models(), ["oc_kimi", "sonnet"])
        self.assertTrue(board.ticked(self.finding()))
        self.assertEqual((saved["done"], saved["tries"][SHA]), (True, 2))

    def test_draft_retries_the_same_head_when_checkout_recovers(self):
        self.seed()
        draft = {"repo": "o/a", "number": 1, "sha": SHA, "draft": True}
        with self.no_checkout():
            self.run_pass()
        self.assertTrue(fixcheck.due(draft))
        def run_now(repo, number, sha):
            fixcheck.run(repo, number, sha)
            return True
        with mock.patch.object(pr.pacing, "claim", return_value=("changed", 1)), mock.patch.object(pr.pacing, "finish"), \
                mock.patch.object(fixcheck, "soon", side_effect=run_now):
            self.assertEqual(fixcheck.cycle([(draft, {})]), 1)
        self.assertTrue(draft["draft"])
        self.assertTrue(board.ticked(self.finding()))
        self.assertEqual(self.models(), ["oc_kimi", "sonnet"])

    def test_draft_checkout_failures_remain_bounded(self):
        self.seed()
        draft = {"repo": "o/a", "number": 1, "sha": SHA, "draft": True}
        with self.no_checkout():
            for _ in range(fixcheck.TRIES):
                self.assertTrue(fixcheck.due(draft))
                self.run_pass()
        self.assertFalse(fixcheck.due(draft))

    def test_proposals_wait_without_a_checkout_and_the_retries_stay_bounded(self):
        self.seed([proposal(1, sha=SHA)], at=SHA)
        row = {"repo": "o/a", "number": 1, "sha": SHA, "draft": False}
        with self.no_checkout():
            for _ in range(fixcheck.TRIES):
                self.assertTrue(fixcheck.due(row))
                saved = self.run_pass()
            self.assertFalse(fixcheck.due(row))
        self.assertEqual((self.calls, saved["counts"]["awaiting"], saved["done"]), ([], 1, False))
        self.assertTrue(fixcheck.due(dict(row, sha=SHA3)))

    def test_an_evidence_based_cannot_tell_is_settled_but_an_empty_answer_is_not(self):
        self.seed()
        self.first = verdicts({"verdict": "cannot_tell", "reason": "needs the database", "proof": ""})
        saved = self.run_pass()
        self.assertEqual((saved["done"], saved["counts"]["unsure"]), (True, 1))
        self.assertFalse(fixcheck.due({"repo": "o/a", "number": 1, "sha": SHA, "draft": False}))
        self.first = "{}"
        saved = self.run_pass(SHA3)
        self.assertEqual((saved["done"], saved["counts"]["unsure"]), (False, 1))
        self.assertIn("gave no answer for 1 of 1 findings", saved["note"])
        self.assertTrue(fixcheck.due({"repo": "o/a", "number": 1, "sha": SHA3, "draft": False}))


if __name__ == "__main__":
    unittest.main()
