import contextlib
import json
import subprocess
import unittest
from unittest import mock

from test_pr_review import Base  # sets REPOS before pr_review is imported
import opencode_direct as direct
import pr_review as pr
import readcap
import reviewer
from test_opencode_direct import Wire

DONE = subprocess.CompletedProcess([], 0, stdout='{"result": "ok", "usage": {}}', stderr="")


class OpenCodeBudget(Base):
    def call(self, model, cwd, result=DONE, **kw):
        with mock.patch.object(pr, "OPENCODE_MODELS", {"oc_x": "x"}), mock.patch.object(pr, "claude_env", lambda m: {}),                 mock.patch.object(pr, "cli_run", mock.Mock(side_effect=result if isinstance(result, Exception) else None, return_value=result)) as run:
            try:
                pr.run_claude("p", "SYS", model, "medium", cwd, **kw)
            finally:
                cmd = run.call_args[0][0] if run.call_args else []
        return cmd

    def test_opencode_with_a_checkout_gets_a_small_budget_and_is_told_about_it(self):
        cmd = self.call("oc_x", "/work/x")
        self.assertEqual(cmd[cmd.index("--max-turns") + 1], str(pr.OPENCODE_TURNS))
        self.assertIn("Tool budget", cmd[cmd.index("--append-system-prompt") + 1])

    def test_claude_calls_keep_their_turns_and_get_the_turn_note(self):
        cmd = self.call("sonnet", "/work/x")
        self.assertEqual(cmd[cmd.index("--max-turns") + 1], str(pr.MAX_TURNS))
        system = cmd[cmd.index("--append-system-prompt") + 1]
        self.assertTrue(system.startswith("SYS\n\nTurn budget") and system.endswith(readcap.NOTE))
        self.assertNotIn("Tool budget", system)

    def test_checkoutless_opencode_calls_skip_the_cli_and_keep_the_no_tools_note(self):
        wire = Wire()
        with mock.patch.object(pr, "OPENCODE_MODELS", {"oc_x": "x"}), mock.patch.object(pr, "opencode_key", lambda: "k"), mock.patch.object(direct, "open_stream", wire), \
                mock.patch.object(pr, "cli_run", side_effect=AssertionError("cli")):
            pr.run_claude("p", "SYS", "oc_x", "medium", None)
        self.assertEqual(wire.body()["system"], "SYS" + pr.NO_TOOLS_SYSTEM)

    def test_an_explicit_turn_count_is_kept(self):
        cmd = self.call("oc_x", "/work/x", max_turns=7)
        self.assertEqual(cmd[cmd.index("--max-turns") + 1], "7")

    def test_the_turn_limit_is_named_in_the_error(self):
        failed = subprocess.CompletedProcess([], 1, stdout=json.dumps({"is_error": True, "errors": ["Reached maximum number of turns (16)"]}), stderr="a connectors warning")
        with self.assertRaisesRegex(RuntimeError, "maximum number of turns"):
            self.call("oc_x", "/work/x", result=failed)

    def test_a_timeout_does_not_dump_the_whole_prompt(self):
        with self.assertRaises(RuntimeError) as ctx:
            self.call("oc_x", "/work/x", result=subprocess.TimeoutExpired(["claude", "SECRET-PROMPT"], 300))
        self.assertNotIn("SECRET-PROMPT", str(ctx.exception))
        self.assertIn("300", str(ctx.exception))

    def timeout_used(self, model, cwd, **kw):
        wire = Wire()
        with mock.patch.object(pr, "OPENCODE_MODELS", {"oc_x": "x"}), mock.patch.object(pr, "claude_env", lambda m: {}), mock.patch.object(pr, "opencode_key", lambda: "k"), \
                mock.patch.object(direct, "open_stream", wire), mock.patch.object(pr, "cli_run", mock.Mock(return_value=DONE)) as run:
            pr.run_claude("p", "SYS", model, "medium", cwd, **kw)
        return run.call_args.kwargs["timeout"] if run.called else wire.timeouts[-1]

    def test_opencode_calls_get_a_short_timeout_and_other_models_keep_the_long_one(self):
        self.assertEqual(self.timeout_used("oc_x", "/work/x"), pr.OPENCODE_EXPLORE_TIMEOUT)
        self.assertEqual(self.timeout_used("oc_x", None), pr.OPENCODE_CALL_TIMEOUT)
        self.assertEqual(self.timeout_used("sonnet", "/work/x"), pr.CLAUDE_TIMEOUT)

    def test_a_deadline_shortens_the_timeout_and_an_expired_one_refuses_the_call(self):
        import time
        self.assertLessEqual(self.timeout_used("oc_x", None, deadline=time.time() + 200), 200)
        self.assertLessEqual(self.timeout_used("oc_x", None, deadline=time.time() + 30), 30)
        with self.assertRaises(pr.ReviewerStalled):
            self.timeout_used("oc_x", None, deadline=time.time() - 50)


class DiffOnlyFallback(Base):
    def part(self, model, calls, diff_only="DIFF ONLY", work="/work/x"):
        run = mock.Mock(side_effect=calls)
        with mock.patch.object(pr, "OPENCODE_MODELS", {"oc_x": "x"}), mock.patch.object(pr, "run_claude", run),                 mock.patch.object(pr, "load_settings", lambda: {"verify": True, "claude_cap": 0}):
            try:
                return reviewer.review_part("WITH CHECKOUT", "o/a", model, "medium", work, diff_only=diff_only), run
            except pr.ReviewerStalled as exc:
                return exc, run

    def test_stalled_opencode_review_is_retried_from_the_diff_without_a_checkout(self):
        out, run = self.part("oc_x", [pr.ReviewerStalled("slow"), "the review"])
        self.assertEqual(out[0], "the review")
        self.assertFalse(out[4])
        self.assertEqual(run.call_count, 2)
        self.assertEqual(run.call_args_list[1][0][0], "DIFF ONLY")
        self.assertIsNone(run.call_args_list[1][0][4])

    def test_no_retry_without_a_diff_only_prompt(self):
        for model, diff_only in (("sonnet", None), ("oc_x", None)):
            out, run = self.part(model, [pr.ReviewerStalled("slow"), "the review"], diff_only=diff_only)
            self.assertIsInstance(out, pr.ReviewerStalled)
            self.assertEqual(run.call_count, 1)

    def test_other_failures_are_not_retried(self):
        with self.assertRaises(RuntimeError):
            with mock.patch.object(pr, "OPENCODE_MODELS", {"oc_x": "x"}), mock.patch.object(pr, "run_claude", mock.Mock(side_effect=RuntimeError("bad key"))):
                reviewer.review_part("P", "o/a", "oc_x", "medium", "/work/x", diff_only="D")

    def test_the_turn_limit_and_the_timeout_are_stalls(self):
        failed = subprocess.CompletedProcess([], 1, stdout=json.dumps({"is_error": True, "errors": ["Reached maximum number of turns (16)"]}), stderr="")
        for result in (failed, subprocess.TimeoutExpired(["claude"], 900)):
            with self.assertRaises(pr.ReviewerStalled):
                OpenCodeBudget("test_the_turn_limit_is_named_in_the_error").call("oc_x", "/work/x", result=result)


    def test_no_fallback_once_the_deadline_has_passed(self):
        import time
        with mock.patch.object(pr, "OPENCODE_MODELS", {"oc_x": "x"}), mock.patch.object(pr, "run_claude", mock.Mock(side_effect=pr.ReviewerStalled("slow"))) as run:
            with self.assertRaises(pr.ReviewerStalled):
                reviewer.review_part("P", "o/a", "oc_x", "medium", "/work/x", diff_only="D", deadline=time.time() - 1)
        self.assertEqual(run.call_count, 1)


class BigPullRequests(Base):
    def run_job(self, model, meta, parts=1):
        diff = """diff --git a/a.py b/a.py
--- a/a.py
+++ b/a.py
@@ -1 +1 @@
-a
+b
"""
        checkout = mock.Mock(return_value="/work/x")
        part = mock.Mock(return_value=("text", "text", False, None))
        patches = [mock.patch.object(pr, "OPENCODE_MODELS", {"oc_x": "x"}), mock.patch.object(pr, "gh", lambda *a, **k: json.dumps(meta)),
                   mock.patch.object(reviewer, "current_head", lambda m, s, mv: s), mock.patch.object(reviewer, "fetch_diff", lambda *a: diff),
                   mock.patch.object(pr, "ci_summary", lambda *a: ""), mock.patch.object(pr, "checkout", checkout), mock.patch.object(reviewer, "review_part", part),
                   mock.patch.object(reviewer.diffplan, "plan", lambda *a, **k: {"files": ["a.py"], "parts": ["d"] * parts, "complete": True})]
        return checkout, part, patches

    def test_a_large_pull_request_is_not_checked_out_for_opencode(self):
        for meta, big in (({"changed_files": 71}, True), ({"additions": 2900, "deletions": 200}, True), ({"changed_files": 5, "additions": 100}, False)):
            checkout, part, patches = self.run_job("oc_x", meta)
            with contextlib.ExitStack() as stack:
                for p in patches:
                    stack.enter_context(p)
                try:
                    reviewer.job("o/a", 1, "abc", "oc_x", "medium")
                except Exception:
                    pass
            self.assertEqual(checkout.called, not big, meta)


class ParallelWorkers(Base):
    def run_threads(self, jobs, process):
        import threading
        threads = [threading.Thread(target=pr.run_one, args=(job,)) for job in jobs]
        with mock.patch.object(pr, "OPENCODE_MODELS", {"oc_x": "x"}), mock.patch.object(pr, "process_job", process):
            for t in threads:
                t.start()
            for t in threads:
                t.join(10)

    def test_opencode_reviews_run_at_the_same_time(self):
        import threading
        gate, met = threading.Barrier(3, timeout=5), []
        self.run_threads([("o/a", n, "s", "oc_x", "medium") for n in (1, 2, 3)], lambda job: met.append(gate.wait() is not None))
        self.assertEqual(len(met), 3)

    def test_claude_reviews_run_at_most_claude_slots_at_a_time(self):
        import threading, time
        now, peak, lock = [0], [0], threading.Lock()

        def process(job):
            with lock:
                now[0] += 1
                peak[0] = max(peak[0], now[0])
            time.sleep(0.05)
            with lock:
                now[0] -= 1
        self.run_threads([("o/a", n, "s", "sonnet", "medium") for n in (1, 2, 3)] + [("cmd", ("o/a", 4, "s", "sonnet"), "high", None)], process)
        self.assertEqual(peak[0], min(pr.CLAUDE_SLOTS, 4))

    def test_a_claude_review_gives_its_slot_back_while_it_does_local_work(self):
        seen = []

        def process(job):
            with pr.slot_released():
                seen.append(pr.CLAUDE_SLOT._value)
            seen.append(pr.CLAUDE_SLOT._value)
        self.run_threads([("o/a", 1, "s", "sonnet", "medium")], process)
        self.assertEqual(seen, [pr.CLAUDE_SLOTS, pr.CLAUDE_SLOTS - 1])
        with pr.slot_released():
            self.assertEqual(pr.CLAUDE_SLOT._value, pr.CLAUDE_SLOTS)


if __name__ == "__main__":
    unittest.main()
