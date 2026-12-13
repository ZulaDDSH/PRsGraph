import subprocess
import unittest
from unittest import mock

from test_pr_review import Base  # sets REPOS before pr_review is imported
import opencode_direct as direct
import pr_review as pr
from test_opencode_direct import Wire


class OpenCodeEffort(Base):
    def effort_sent(self, model, depth):
        done = subprocess.CompletedProcess([], 0, stdout='{"result": "ok", "usage": {}}', stderr="")
        with mock.patch.object(pr, "OPENCODE_MODELS", {"oc_x": "x"}), mock.patch.object(pr, "claude_env", lambda m: {}),                 mock.patch.object(pr, "cli_run", mock.Mock(return_value=done)) as run:
            pr.run_claude("p", "s", model, depth, "/work/x")
        cmd = run.call_args[0][0]
        return cmd[cmd.index("--effort") + 1]

    def test_opencode_depths_use_the_levels_the_models_list(self):
        self.assertEqual([self.effort_sent("oc_x", d) for d in ("low", "medium", "high")], ["low", "high", "max"])

    def test_a_call_without_tools_sends_no_effort_and_switches_thinking_off(self):
        wire = Wire()
        for depth in ("low", "medium", "high"):
            with mock.patch.object(pr, "OPENCODE_MODELS", {"oc_x": "x"}), mock.patch.object(pr, "opencode_key", lambda: "k"), mock.patch.object(direct, "open_stream", wire):
                pr.run_claude("p", "s", "oc_x", depth, None)
        self.assertEqual([wire.body(i)["thinking"] for i in range(3)], [{"type": "disabled"}] * 3)
        self.assertTrue(all("effort" not in wire.body(i) for i in range(3)))

    def test_claude_depths_are_unchanged(self):
        self.assertEqual([self.effort_sent("sonnet", d) for d in ("low", "medium", "high")], ["low", "medium", "high"])


if __name__ == "__main__":
    unittest.main()
