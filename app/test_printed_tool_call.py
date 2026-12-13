import unittest
from unittest import mock

import opencode_direct as direct
import pr_review as pr
import reviewer
from test_opencode_direct import Wire


class PrintedToolCallRetry(unittest.TestCase):
    def run_part(self, answers, work=None, diff_only=None):
        calls = []

        def fake(prompt, system, model, effort, work_dir, **kw):
            calls.append((prompt, work_dir))
            answer = answers[len(calls) - 1]
            if isinstance(answer, Exception):
                raise answer
            return answer
        with mock.patch.object(pr, "run_claude", fake), mock.patch.object(pr, "OPENCODE_MODELS", {"oc_ds": "ds"}), \
                mock.patch.object(pr, "load_settings", lambda: dict(pr.DEFAULTS, verify=False)):
            try:
                out = reviewer.review_part("PROMPT", "o/a", "oc_ds", "medium", work, diff_only=diff_only)
            except pr.ReviewerStalled as exc:
                return calls, exc
        return calls, out

    def test_a_printed_tool_call_is_retried_once_without_tools(self):
        calls, out = self.run_part([pr.PrintedToolCall("x"), "A real review"])
        self.assertEqual(out[0], "A real review")
        self.assertEqual(len(calls), 2)
        self.assertTrue(calls[1][0].startswith("PROMPT") and calls[1][0].endswith(reviewer.NO_TOOLS))
        self.assertIsNone(calls[1][1])

    def test_checkout_fallback_reports_diff_only_access(self):
        calls, out = self.run_part([pr.PrintedToolCall("x"), "A real review"], work="/work/x", diff_only="DIFF")
        self.assertEqual(len(calls), 2)
        self.assertFalse(out[4])
        self.assertIsNone(calls[1][1])

    def test_it_is_retried_only_once(self):
        calls, out = self.run_part([pr.PrintedToolCall("x"), pr.PrintedToolCall("y")])
        self.assertIsInstance(out, pr.PrintedToolCall)
        self.assertEqual(len(calls), 2)

    def test_a_claude_reviewer_is_not_retried(self):
        with mock.patch.object(pr, "run_claude", mock.Mock(side_effect=pr.PrintedToolCall("x"))) as run, \
                self.assertRaises(pr.PrintedToolCall):
            reviewer.review_part("PROMPT", "o/a", "sonnet", "medium", None)
        self.assertEqual(run.call_count, 1)


if __name__ == "__main__":
    unittest.main()


class NoToolsSystemNote(unittest.TestCase):
    def captured(self, model, cwd):
        seen = {}

        def fake(cmd, **kw):
            seen["cmd"] = cmd
            return mock.Mock(returncode=0, stdout='{"type":"result","result":"A review","is_error":false,"usage":{}}', stderr="")
        wire = Wire()
        with mock.patch.object(pr, "cli_run", fake), mock.patch.object(pr, "OPENCODE_MODELS", {"oc_ds": "ds"}), mock.patch.object(pr, "opencode_key", lambda: "k"), \
                mock.patch.object(pr, "secret_values", lambda: []), mock.patch.object(pr, "usage_add", lambda *a: None), mock.patch.object(direct, "open_stream", wire):
            pr.run_claude("p", "SYS", model, "medium", cwd)
        if not cwd:
            self.assertNotIn("cmd", seen)
            return wire.body()["system"]
        cmd = seen["cmd"]
        return cmd[cmd.index("--append-system-prompt") + 1]

    def test_an_opencode_run_without_tools_is_told_so_in_the_system_prompt(self):
        self.assertTrue(self.captured("oc_ds", None).endswith(pr.NO_TOOLS_SYSTEM))

    def test_a_run_with_tools_is_not(self):
        self.assertNotIn("no tools", self.captured("oc_ds", "/tmp/x"))
