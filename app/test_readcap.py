import json
import os
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from test_pr_review import Base  # sets REPOS before pr_review is imported
import pr_review as pr
import readcap


def run_hook(payload, cwd=None, env=None):
    command = json.loads(pr.reviewer_settings(None))["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
    out = subprocess.run([sys.executable] + shlex.split(command)[1:], input=json.dumps(payload), capture_output=True, text=True, cwd=cwd, env=env)
    return out.returncode, out.stdout


class ReadCap(Base):
    def test_checkout_and_pythonpath_cannot_shadow_hook_imports(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            canary = root / "import-executed"
            (root / "json.py").write_text("from pathlib import Path\nPath('import-executed').write_text('unsafe')\nraise RuntimeError('checkout import')\n")
            for cwd in (root, root / "nested"):
                cwd.mkdir(exist_ok=True)
                with self.subTest(cwd=cwd):
                    code, out = run_hook({"tool_name": "Read", "tool_input": {"file_path": "a.py"}}, cwd=cwd,
                                         env=dict(os.environ, PYTHONPATH=str(root)))
                    self.assertEqual(code, 0)
                    self.assertEqual(json.loads(out)["hookSpecificOutput"]["updatedInput"]["limit"], readcap.LINES)
                    self.assertFalse(canary.exists())
                    self.assertFalse((cwd / "import-executed").exists())

    def test_a_read_without_a_limit_gets_the_cap_and_keeps_its_other_fields(self):
        code, out = run_hook({"tool_name": "Read", "tool_input": {"file_path": "/w/a.py", "offset": 30}})
        self.assertEqual(code, 0)
        changed = json.loads(out)["hookSpecificOutput"]
        self.assertEqual((changed["permissionDecision"], changed["updatedInput"]), ("allow", {"file_path": "/w/a.py", "offset": 30, "limit": readcap.LINES}))

    def test_a_read_with_its_own_limit_and_other_tools_are_left_alone(self):
        for payload in ({"tool_name": "Read", "tool_input": {"file_path": "a", "limit": 50}}, {"tool_name": "Grep", "tool_input": {"pattern": "x"}}):
            self.assertEqual(run_hook(payload), (0, ""))

    def test_only_a_run_with_a_checkout_is_told_about_the_cap(self):
        seen = []

        def fake_run(cmd, **kw):
            flag = "--append-system-prompt" if "--append-system-prompt" in cmd else "--system-prompt"
            seen.append((flag, cmd[cmd.index(flag) + 1]))
            return mock.Mock(returncode=0, stdout='{"type": "result", "result": "ok"}', stderr="")
        with mock.patch.object(pr, "cli_run", fake_run), mock.patch.object(pr, "secret_values", lambda: []):
            pr.run_claude("p", "SYS", "sonnet", "low", "/tmp")
            pr.run_claude("p", "SYS", "sonnet", "low", None)
        self.assertEqual([(f, readcap.NOTE in s) for f, s in seen], [("--append-system-prompt", True), ("--system-prompt", False)])


if __name__ == "__main__":
    unittest.main()
