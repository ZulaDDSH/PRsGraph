import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest

BASH = os.environ.get("TEST_BASH") or shutil.which("bash")
SCRIPT = pathlib.Path(__file__).resolve().parents[1] / "ops" / "setup.sh"
CLAUDE_TOKEN, GITHUB_TOKEN = "claude-token-value-1234", "github-token-value-5678"
PROXY_SECRET = "proxy-value-9012"
STUBS = {
    "sudo": 'if [ "$1" = "-v" ]; then exit 0; fi\nexec "$@"\n',
    "install": 'if [ -n "$FAIL_FILE" ] && [ -f "$FAIL_FILE" ]; then n="$(cat "$FAIL_FILE")"; if [ "$n" -gt 0 ]; then echo $((n - 1)) > "$FAIL_FILE"; '
               'echo "install: cannot create regular file: Read-only file system" >&2; exit 1; fi; fi\nfor last; do :; done\ncat > "$last"\n',
    "claude": 'echo "$PWD|$*" >> "${CLAUDE_LOG:-/dev/null}"\ncase "$1" in setup-token) echo "stub sign-in";; -p) echo "${CLAUDE_REPLY:-ok}"; exit "${CLAUDE_RC:-0}";; esac\n',
    "curl": 'echo "curl $*" >> "$ARGV_LOG"\ncase "$*" in *@-*) cat >> "$HEADER_LOG";; esac\nfor last; do :; done\necho "$last" >> "$CURL_LOG"\ncode=200\nfor p in $DENY; do case "$last" in *$p*) code=403;; esac; done\nprintf $code\n',
    "docker": 'echo "docker $*" >> "$ARGV_LOG"\necho \'{"configured": {}, "prs": []}\'\n',
    "python3": f'exec "{sys.executable}" "$@"\n',
}


@unittest.skipUnless(BASH and subprocess.run([BASH, "-c", "true"], capture_output=True).returncode == 0, "needs a working bash")
class Setup(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = pathlib.Path(tmp.name)
        self.bin, self.secrets = self.root / "bin", self.root / "secrets"
        self.bin.mkdir()
        self.secrets.mkdir()
        (self.secrets / "proxy-secret").write_text(PROXY_SECRET)
        for name, body in STUBS.items():
            with open(self.bin / name, "w", newline="\n") as f:
                f.write("#!/bin/sh\n" + body)
            (self.bin / name).chmod(0o755)
        script = self.root / "setup.sh"
        with open(script, "w", newline="\n") as f:
            f.write(SCRIPT.read_bytes().decode("utf-8").replace("\r\n", "\n"))
        self.script = script

    def run_setup(self, answers, failures=None, cwd=None, **extra):
        env = dict(os.environ, PATH=f"{self.bin}{os.pathsep}{os.environ['PATH']}", SECRETS=str(self.secrets), CLAUDE=str(self.bin / "claude"), HOME=str(self.root),
                   REPOS="acme/one,acme/two", CURL_LOG=str(self.root / "curl.log"),
                   CLAUDE_LOG=str(self.root / "claude.log"), ARGV_LOG=str(self.root / "argv.log"), HEADER_LOG=str(self.root / "header.log"))
        env.update(extra)
        if failures is not None:
            (self.root / "fail").write_text(str(failures))
            env["FAIL_FILE"] = str(self.root / "fail")
        run = subprocess.run([BASH, str(self.script)], input=("\n".join(answers) + "\n").encode(), capture_output=True, env=env, cwd=cwd, timeout=120)
        out = (run.stdout + run.stderr).decode(errors="replace").replace("\r\n", "\n")
        return run, out

    def read(self, name):
        path = self.secrets / name
        return path.read_text() if path.exists() else None

    def test_both_tokens_are_saved_and_never_printed(self):
        run, out = self.run_setup(["", CLAUDE_TOKEN, GITHUB_TOKEN])
        self.assertEqual(run.returncode, 0, out)
        self.assertEqual((self.read("claude-oauth-token"), self.read("github-token")), (CLAUDE_TOKEN, GITHUB_TOKEN))
        self.assertIn("Claude token works and is saved.", out)
        self.assertIn("GitHub token passed the read checks and is saved.", out)
        self.assertNotIn(CLAUDE_TOKEN, out)
        self.assertNotIn(GITHUB_TOKEN, out)

    def test_no_secret_is_ever_a_command_argument(self):
        run, out = self.run_setup(["", CLAUDE_TOKEN, GITHUB_TOKEN])
        self.assertEqual(run.returncode, 0, out)
        argv = (self.root / "argv.log").read_text()
        self.assertIn("https://api.github.com/repos/acme/one/contents", argv)
        self.assertIn("pr-review", argv)
        for secret in (CLAUDE_TOKEN, GITHUB_TOKEN, PROXY_SECRET):
            self.assertNotIn(secret, argv)
        self.assertIn(f"Authorization: Bearer {GITHUB_TOKEN}", (self.root / "header.log").read_text())
        self.assertIn("open pull requests: 0", out)

    def test_failed_writes_are_reported_for_both_tokens_and_never_called_saved(self):
        run, out = self.run_setup(["", CLAUDE_TOKEN, "n", GITHUB_TOKEN, "n"], failures=99)
        self.assertEqual(run.returncode, 1, out)
        self.assertIn("Claude token works but was NOT saved.", out)
        self.assertIn("GitHub token passed the read checks but was NOT saved.", out)
        self.assertNotIn("is saved", out)
        self.assertIn("Could not write", out)
        self.assertEqual((self.read("claude-oauth-token"), self.read("github-token")), (None, None))
        self.assertEqual(sorted(p.name for p in self.secrets.iterdir()), ["proxy-secret"])
        self.assertNotIn(CLAUDE_TOKEN, out)
        self.assertNotIn(GITHUB_TOKEN, out)

    def test_a_failed_write_keeps_the_previous_token(self):
        (self.secrets / "claude-oauth-token").write_text("OLD-CLAUDE")
        (self.secrets / "github-token").write_text("OLD-GITHUB")
        run, out = self.run_setup(["y", "", CLAUDE_TOKEN, "n", "y", GITHUB_TOKEN, "n"], failures=99)
        self.assertEqual(run.returncode, 1, out)
        self.assertEqual((self.read("claude-oauth-token"), self.read("github-token")), ("OLD-CLAUDE", "OLD-GITHUB"))

    def test_a_write_that_fails_once_can_be_retried_without_pasting_again(self):
        run, out = self.run_setup(["", CLAUDE_TOKEN, "", GITHUB_TOKEN], failures=1)
        self.assertEqual(run.returncode, 0, out)
        self.assertEqual(self.read("claude-oauth-token"), CLAUDE_TOKEN)
        self.assertIn("Could not write", out)
        self.assertIn("Claude token works and is saved.", out)

    def requested(self):
        return (self.root / "curl.log").read_text().split()

    def test_the_repositories_come_from_repos_or_a_prompt_never_a_fixed_list(self):
        run, out = self.run_setup(["", CLAUDE_TOKEN, GITHUB_TOKEN])
        self.assertEqual(run.returncode, 0, out)
        self.assertTrue(all("/repos/acme/one/" in u or "/repos/acme/two/" in u for u in self.requested()))
        self.assertNotIn("example-tools", "".join(self.requested()))
        (self.root / "curl.log").unlink()
        run, out = self.run_setup(["y", "", CLAUDE_TOKEN, "y", "acme/other other/two", GITHUB_TOKEN], REPOS="")
        self.assertEqual(run.returncode, 0, out)
        self.assertEqual({u.split("/")[4] + "/" + u.split("/")[5] for u in self.requested()}, {"acme/other", "other/two"})
        run, out = self.run_setup(["y", "", CLAUDE_TOKEN, "y", "not a repo", GITHUB_TOKEN], REPOS="")
        self.assertEqual(run.returncode, 1, out)
        self.assertIn("Not a repository name", out)

    def test_a_token_that_only_reads_pull_requests_is_not_saved(self):
        run, out = self.run_setup(["", CLAUDE_TOKEN, GITHUB_TOKEN, "n"], DENY="/contents /issues /actions")
        self.assertEqual(run.returncode, 0, out)
        self.assertIsNone(self.read("github-token"))
        self.assertIn("Contents: Read (diff download): HTTP 403", out)
        self.assertIn("missing a required permission", out)
        self.assertNotIn("GitHub token passed", out)
        self.assertNotIn(GITHUB_TOKEN, out)

    def test_a_missing_optional_permission_warns_but_the_token_is_saved_with_the_write_reminder(self):
        run, out = self.run_setup(["", CLAUDE_TOKEN, GITHUB_TOKEN], DENY="/actions /issues")
        self.assertEqual(run.returncode, 0, out)
        self.assertEqual(self.read("github-token"), GITHUB_TOKEN)
        self.assertIn("Warning: that permission is missing", out)
        self.assertIn("Writing cannot be checked", out)

    def test_an_error_that_mentions_a_token_is_not_a_working_claude_sign_in(self):
        for reply, rc in (("Error: invalid token, run setup-token again", 1), ("Invalid token", 0), ("ok", 1), ("ok then", 0)):
            with self.subTest(reply=reply, rc=rc):
                run, out = self.run_setup(["", CLAUDE_TOKEN, "n", GITHUB_TOKEN], CLAUDE_REPLY=reply, CLAUDE_RC=str(rc))
                self.assertEqual(run.returncode, 0, out)
                self.assertIsNone(self.read("claude-oauth-token"))
                self.assertIn("That token did not work", out)
                self.assertNotIn("Claude token works", out)
        for reply in ("ok", "Ok.", "  OK!\n"):
            with self.subTest(reply=reply):
                (self.secrets / "claude-oauth-token").unlink(missing_ok=True)
                (self.secrets / "github-token").unlink(missing_ok=True)
                run, out = self.run_setup(["", CLAUDE_TOKEN, GITHUB_TOKEN], CLAUDE_REPLY=reply)
                self.assertEqual(self.read("claude-oauth-token"), CLAUDE_TOKEN)
                self.assertIn("Claude token works and is saved.", out)

    def test_claude_never_runs_in_the_callers_folder_and_a_relative_override_still_works(self):
        run, out = self.run_setup(["", CLAUDE_TOKEN, GITHUB_TOKEN], cwd=str(self.root), CLAUDE="./bin/claude")
        self.assertEqual(self.read("claude-oauth-token"), CLAUDE_TOKEN, out)
        sign_in, probe = (line.split("|", 1) for line in (self.root / "claude.log").read_text().splitlines())
        self.assertEqual(sign_in, ["/", "setup-token"])
        self.assertFalse(probe[0].endswith(self.root.name), probe)
        self.assertIn("--setting-sources user --strict-mcp-config", probe[1])


if __name__ == "__main__":
    unittest.main()
