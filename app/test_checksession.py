import tempfile
import unittest
from pathlib import Path
from unittest import mock

from test_pr_review import Base, NO_FINDINGS
import checksession
import pr_review as pr
import reviewer

FINDING = NO_FINDINGS.strip().replace('"new": []', '"new": [{"path": "f", "line": 1, "severity": "low", "kind": "other", "title": "t"}]')


class Command(Base):
    def test_both_calls_share_one_session_and_only_the_first_creates_it(self):
        seen = []

        def fake_run(cmd, **kw):
            seen.append((cmd, kw["env"]["HOME"]))
            return mock.Mock(returncode=0, stdout='{"type": "result", "result": "ok"}', stderr="")
        session = {"id": "11111111-1111-4111-8111-111111111111", "used": False, "box": None}
        with mock.patch.object(pr, "cli_run", fake_run), mock.patch.object(pr, "secret_values", lambda: []):
            pr.run_claude("p", "SYS", "sonnet", "low", "/tmp", session=session)
            self.assertTrue(session["used"])
            pr.run_claude("q", "SYS", "sonnet", "low", "/tmp", session=session)
            pr.run_claude("r", "SYS", "sonnet", "low", "/tmp")
        (first, home1), (second, home2), (plain, _) = seen
        self.assertEqual((first[first.index("--session-id") + 1], "--no-session-persistence" in first), (session["id"], False))
        self.assertEqual((second[second.index("--resume") + 1], "--session-id" in second, "--no-session-persistence" in second), (session["id"], False, False))
        self.assertEqual((first[first.index("--append-system-prompt") + 1] == second[second.index("--append-system-prompt") + 1], home1 == home2), (True, True))
        self.assertIn("--no-session-persistence", plain)


class Flow(Base):
    def setUp(self):
        super().setUp()
        pr.update_settings({"verify": True})
        self.calls = []

    def fake(self, answers):
        def run(prompt, system, model, effort, cwd, **kw):
            self.calls.append({"prompt": prompt, "system": system, "session": kw.get("session")})
            if kw.get("session"):
                kw["session"]["used"] = True
            answer = answers[len(self.calls) - 1]
            if isinstance(answer, Exception):
                raise answer
            return answer
        return run

    def part(self, answers, **kw):
        with mock.patch.object(pr, "run_claude", self.fake(answers)):
            return reviewer.review_part("PROMPT", "o/a", "sonnet", "high", Path(tempfile.mkdtemp()), **kw)

    def test_the_second_check_continues_the_reviewers_session(self):
        text, draft, verified, _, access = self.part(["draft" + FINDING, "checked" + FINDING])
        self.assertEqual((text, draft, verified), ("checked" + FINDING, "draft" + FINDING, True))
        self.assertTrue(access)
        first, second = self.calls
        self.assertIs(first["session"], second["session"])
        self.assertEqual(first["system"], second["system"])
        self.assertTrue(second["prompt"].startswith(reviewer.RESUME_CHECK))
        self.assertNotIn("<draft_review>", second["prompt"])

    def test_a_failed_resume_checks_again_from_scratch(self):
        text, _, verified, _, access = self.part(["draft" + FINDING, RuntimeError("no such session"), "fresh" + FINDING])
        self.assertEqual((text, verified), ("fresh" + FINDING, True))
        self.assertTrue(access)
        self.assertIsNone(self.calls[2]["session"])
        self.assertIn("<draft_review>", self.calls[2]["prompt"])

    def test_no_session_for_the_switch_off_opencode_or_an_audit(self):
        with mock.patch.object(checksession, "ENABLED", False):
            self.part(["d" + FINDING, "c" + FINDING])
        self.assertEqual([c["session"] for c in self.calls], [None, None])
        self.calls.clear()
        with mock.patch.object(pr, "run_claude", self.fake(["d" + FINDING, "c" + FINDING])):
            reviewer.review_part("P", "o/a", "sonnet", "high", Path(tempfile.mkdtemp()), audit="opus")
        self.assertEqual({c["session"] for c in self.calls}, {None})


class Scope(Base):
    def test_without_isolation_the_session_file_is_removed_afterwards(self):
        home = Path(tempfile.mkdtemp())
        with mock.patch.object(pr, "claude_env", lambda model=None: {"HOME": str(home)}):
            with checksession.scope(pr, Path(tempfile.mkdtemp())) as session:
                folder = home / ".claude" / "projects" / "-x"
                folder.mkdir(parents=True)
                (folder / f"{session['id']}.jsonl").write_text("{}")
                (folder / "other.jsonl").write_text("{}")
            self.assertEqual([p.name for p in folder.iterdir()], ["other.jsonl"])


if __name__ == "__main__":
    unittest.main()
