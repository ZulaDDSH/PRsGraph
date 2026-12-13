import importlib.util
import json
import subprocess
import unittest
from pathlib import Path

SPEC = importlib.util.spec_from_file_location("auth_header", Path(__file__).resolve().parent.parent / "tools" / "mcp" / "auth_header.py")
auth_header = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(auth_header)


def done(code, out):
    return subprocess.CompletedProcess([], code, stdout=out, stderr="")


class AuthHeader(unittest.TestCase):
    def test_the_header_carries_the_gh_token(self):
        out = auth_header.header(run=lambda *a, **k: done(0, "ghp_example\n"), which=lambda name: "gh")
        self.assertEqual(out, {"Authorization": "Bearer ghp_example"})
        json.dumps(out)

    def test_a_missing_gh_or_token_stops_with_a_message(self):
        with self.assertRaises(SystemExit) as no_gh:
            auth_header.header(which=lambda name: None)
        self.assertIn("gh auth login", str(no_gh.exception))
        with self.assertRaises(SystemExit) as no_token:
            auth_header.header(run=lambda *a, **k: done(1, ""), which=lambda name: "gh")
        self.assertIn("gh auth login", str(no_token.exception))

    def test_the_token_is_only_given_for_the_review_server(self):
        asked = []

        def run(*a, **k):
            asked.append(a)
            return done(0, "ghp_example")
        for url in ("https://evil.example/review/mcp", "http://review.example.com/review/mcp",
                    "https://review.example.com.evil.example/review/mcp", "https://review.example.com@evil.example/mcp"):
            with self.assertRaises(SystemExit) as refused:
                auth_header.header(run=run, which=lambda name: "gh", env={"CLAUDE_CODE_MCP_SERVER_URL": url})
            self.assertIn("refusing", str(refused.exception))
        self.assertEqual(asked, [])
        for env in ({}, {"CLAUDE_CODE_MCP_SERVER_URL": "https://review.example.com/review/mcp"}):
            self.assertEqual(auth_header.header(run=run, which=lambda name: "gh", env=env), {"Authorization": "Bearer ghp_example"})

    def test_the_windows_setup_stores_no_token(self):
        script = (Path(__file__).resolve().parent.parent / "tools" / "mcp" / "setup.ps1").read_text(encoding="utf-8")
        self.assertNotIn("Authorization", script)
        self.assertIn("headersHelper", script)

    def test_the_project_config_points_at_the_helper(self):
        config = json.loads((Path(__file__).resolve().parent.parent / ".mcp.json").read_text(encoding="utf-8"))["mcpServers"]["pr-review"]
        self.assertEqual(config["type"], "http")
        self.assertTrue(config["url"].endswith("/review/mcp"))
        self.assertTrue((Path(__file__).resolve().parent.parent / config["headersHelper"].split()[-1]).is_file())


if __name__ == "__main__":
    unittest.main()
