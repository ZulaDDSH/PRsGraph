import json
import subprocess
import unittest
from unittest import mock

from test_pr_review import Base  # sets REPOS before pr_review is imported
import pr_review as pr
import reviewer

DONE = subprocess.CompletedProcess([], 0, stdout='{"result": "ok", "usage": {}}', stderr="")
OUT_OF_TURNS = subprocess.CompletedProcess([], 1, stdout=json.dumps({"is_error": True, "errors": ["Reached maximum number of turns (15)"]}), stderr="")


class ClaudeTurns(Base):
    def system_of(self, model, cwd, **kw):
        with mock.patch.object(pr, "claude_env", lambda m: {}), mock.patch.object(pr, "cli_run", mock.Mock(return_value=DONE)) as run:
            pr.run_claude("p", "SYS", model, "medium", cwd, **kw)
        cmd = run.call_args[0][0]
        flag = "--append-system-prompt" if cwd else "--system-prompt"
        return cmd[cmd.index(flag) + 1], cmd[cmd.index("--max-turns") + 1]

    def test_a_claude_reviewer_with_a_checkout_is_told_its_turn_budget(self):
        system, turns = self.system_of("opus", "/work/x")
        self.assertIn(f"{pr.MAX_TURNS} turns", system)
        self.assertEqual(turns, str(pr.MAX_TURNS))
        system, turns = self.system_of("sonnet", "/work/x", max_turns=10)
        self.assertIn("10 turns", system)

    def test_a_call_without_a_checkout_gets_no_budget_note(self):
        system, _ = self.system_of("opus", None)
        self.assertNotIn("Turn budget", system)

    def test_running_out_of_turns_is_a_stall(self):
        with mock.patch.object(pr, "claude_env", lambda m: {}), mock.patch.object(pr, "cli_run", mock.Mock(return_value=OUT_OF_TURNS)):
            with self.assertRaises(pr.ReviewerStalled):
                pr.run_claude("p", "SYS", "opus", "medium", "/work/x")


class ClaudeFallback(Base):
    def test_a_claude_review_that_runs_out_of_turns_is_retried_from_the_diff(self):
        run = mock.Mock(side_effect=[pr.ReviewerStalled("Reached maximum number of turns (15)"), "the review"])
        with mock.patch.object(pr, "run_claude", run), mock.patch.object(pr, "load_settings", lambda: {"verify": True, "claude_cap": 0}):
            out = reviewer.review_part("WITH CHECKOUT", "o/a", "opus", "medium", "/work/x", diff_only="DIFF ONLY")
        self.assertEqual(out[0], "the review")
        self.assertFalse(out[4])
        self.assertEqual([c[0][0] for c in run.call_args_list], ["WITH CHECKOUT", "DIFF ONLY"])
        self.assertIsNone(run.call_args_list[1][0][4])

    def test_the_job_gives_claude_a_diff_only_prompt_when_it_has_a_checkout(self):
        seen = []

        def part(prompt, repo, model, effort, work, *a, **k):
            seen.append(a[4] if len(a) > 4 else k.get("diff_only"))
            raise RuntimeError("stop here")
        diff = "diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n@@ -1 +1 @@\n-a\n+b\n"
        meta = {"number": 1, "title": "T", "body": "B", "head": {"ref": "h"}, "base": {"ref": "main"}, "changed_files": 1, "additions": 1, "deletions": 0}
        with mock.patch.object(pr, "gh", lambda *a, **k: json.dumps(meta).encode()), mock.patch.object(reviewer, "current_head", lambda m, s, mv: s), \
                mock.patch.object(reviewer, "fetch_diff", lambda *a: diff), mock.patch.object(pr, "ci_summary", lambda *a: ""), \
                mock.patch.object(pr, "checkout", lambda *a: "/work/x"), mock.patch.object(reviewer, "review_part", part):
            try:
                reviewer.job("o/a", 1, "abc", "opus", "medium")
            except Exception:
                pass
        self.assertTrue(seen and seen[0], "the Claude review got no diff-only prompt to fall back to")


if __name__ == "__main__":
    unittest.main()
