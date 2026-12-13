import base64
import hashlib
import importlib.util
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.request
from unittest import mock

import check_header_browser
import checks


BASH = os.environ.get("TEST_BASH") or shutil.which("bash")
WORKFLOW = pathlib.Path(__file__).resolve().parents[2] / ".github" / "workflows" / "test.yml"
FAKE_GIT = 'git() { case "$1 ${2:-}" in "remote add"|"remote set-url") echo "$4" > url;; "remote remove") rm -f url;; fetch*) return "$FETCH_RC";; esac; }\n'


@unittest.skipUnless(BASH and subprocess.run([BASH, "-c", "true"], capture_output=True).returncode == 0, "needs a working bash")
class PlainGitCheckout(unittest.TestCase):
    def steps(self):
        found = re.findall(r"- name: Check out the commit with plain git\n[\s\S]*?run: \|\n((?: {10}.*\n)+)", WORKFLOW.read_text(encoding="utf-8"))
        self.assertEqual(len(found), 2)
        return [re.sub(r"(?m)^ {10}", "", step) for step in found]

    def test_the_token_does_not_stay_in_the_remote_url_whether_or_not_the_fetch_works(self):
        for step in self.steps():
            for fetch_rc in ("0", "1"):
                with self.subTest(fetch_rc=fetch_rc), tempfile.TemporaryDirectory() as tmp:
                    pathlib.Path(tmp, "step.sh").write_text(FAKE_GIT + step, newline="\n")
                    env = dict(os.environ, GH_TOKEN="made-up-token", GITHUB_REPOSITORY="o/r", GITHUB_SHA="a" * 40, GITHUB_REF="refs/heads/x", FETCH_RC=fetch_rc)
                    run = subprocess.run([BASH, "--noprofile", "--norc", "-eo", "pipefail", "step.sh"], cwd=tmp, env=env, capture_output=True, timeout=60)
                    self.assertEqual(run.returncode == 0, fetch_rc == "0", run.stderr)
                    self.assertEqual(pathlib.Path(tmp, "url").read_text().strip(), "https://github.com/o/r.git")


class Checks(unittest.TestCase):
    def test_size_cap_flags_long_sources_but_not_tests(self):
        with tempfile.TemporaryDirectory() as tmp:
            app = pathlib.Path(tmp, "app")
            app.mkdir()
            (app / "big.py").write_text("x = 1\n" * 11)
            (app / "test_big.py").write_text("x = 1\n" * 11)
            (app / "small.py").write_text("x = 1\n" * 10)
            self.assertEqual(len(checks.size_cap(tmp, 10)), 1)
            self.assertIn("app/big.py has 11 lines", checks.size_cap(tmp, 10)[0])

    def test_secret_scan(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            good, bad = root / "a.txt", root / "b.txt"
            good.write_text("GITHUB_TOKEN=ghp_xxx\nANTHROPIC=sk-ant-REPLACE\n")
            bad.write_text("t = 'ghp_" + "a" * 36 + "'\n")
            self.assertEqual(checks.secrets(root, [good]), [])
            self.assertEqual(len(checks.secrets(root, [bad])), 1)
            key = root / "k.pem"
            key.write_text("-----BEGIN " + "RSA PRIVATE KEY-----\n")
            self.assertEqual(len(checks.secrets(root, [key])), 1)

    def test_every_github_token_format_is_found_and_the_message_hides_the_token(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            body = "A1b2C3d4" * 5
            for token in [f"{prefix}_{body[:36]}" for prefix in ("ghp", "gho", "ghu", "ghs", "ghr")] + ["github_pat_" + "11AB_" + body * 2]:
                bad = root / "token.txt"
                bad.write_text("first line\nTOKEN=" + token + "\n")
                found = checks.secrets(root, [bad])
                self.assertEqual(len(found), 1, token[:4])
                self.assertEqual(found[0], "token.txt:2: looks like a secret (GitHub token)")
                self.assertNotIn(token[5:], found[0])
            good = root / "ok.txt"
            good.write_text("\n".join(["gho_xxx", "ghs_REPLACE_ME", "ghu_" + "a" * 20, "ghx_" + "a" * 40, "ghr-" + "a" * 40, "github_pat_short"]))
            self.assertEqual(checks.secrets(root, [good]), [])

    def context(self, dockerfile, rules, extra=()):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        folder = pathlib.Path(tmp.name)
        (folder / "Dockerfile").write_text(dockerfile)
        if rules is not None:
            (folder / ".dockerignore").write_text(rules)
        return checks.docker_context(folder, (".",))

    def test_a_build_context_may_only_send_the_dockerfile_and_what_it_copies(self):
        copy = "FROM x\nCOPY --chown=a:a claude-code.version /v\nCOPY app/ /app/\nCOPY --from=build /x /y\n"
        self.assertEqual(self.context(copy, "# only what is built\n*\n!Dockerfile\n!claude-code.version\n!app\n**/__pycache__\n"), [])
        self.assertIn(".dockerignore", self.context(copy, None)[0])
        self.assertIn("must start with *", self.context(copy, "secrets\n!Dockerfile\n!claude-code.version\n!app\n")[0])
        self.assertIn("re-includes secrets", self.context(copy, "*\n!Dockerfile\n!claude-code.version\n!app\n!secrets/\n")[0])
        self.assertIn("re-includes .env", self.context(copy, "*\n!Dockerfile\n!claude-code.version\n!app\n!.env\n")[0])
        self.assertIn("does not re-include app", self.context(copy, "*\n!Dockerfile\n!claude-code.version\n")[0])

    def test_coverage_must_name_a_source_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            (root / ".github" / "workflows").mkdir(parents=True)
            run = "        working-directory: app\n        run: python3 -m coverage run --rcfile=../.coveragerc -m unittest\n"
            (root / ".github" / "workflows" / "test.yml").write_text(run)
            (root / ".coveragerc").write_text("[run]\nomit = test_*.py\n")
            self.assertIn("must set source", checks.coverage_scope(root)[0])
            (root / ".coveragerc").write_text("[run]\nsource = .\nomit = test_*.py\n")
            self.assertEqual(checks.coverage_scope(root), [])
            (root / ".github" / "workflows" / "test.yml").write_text(run.replace("working-directory: app", "working-directory: ."))
            self.assertEqual(len(checks.coverage_scope(root)), 1)
            self.assertIn("test.yml must run coverage from app/", checks.coverage_scope(root)[0])

    @unittest.skipUnless(importlib.util.find_spec("coverage"), "needs coverage.py")
    def test_a_module_no_test_imports_is_reported_as_uncovered(self):
        with tempfile.TemporaryDirectory() as tmp:
            app = pathlib.Path(tmp)
            (app / "used.py").write_text("def f():\n    return 1\n")
            (app / "never_imported.py").write_text("def g():\n    return 2\n")
            (app / "test_used.py").write_text("import unittest\nimport used\n\n\nclass T(unittest.TestCase):\n    def test_f(self):\n        self.assertEqual(used.f(), 1)\n")
            rc = "--rcfile=" + str(checks.ROOT / ".coveragerc")
            subprocess.run([sys.executable, "-m", "coverage", "run", rc, "-m", "unittest", "test_used"], cwd=app, capture_output=True, check=True)
            report = subprocess.run([sys.executable, "-m", "coverage", "report", rc], cwd=app, capture_output=True, text=True).stdout
            self.assertRegex(report, r"never_imported\.py\s+2\s+2\s+0%")
            self.assertNotIn("test_used", report)

    def workflow(self, text):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        folder = pathlib.Path(tmp.name, ".github", "workflows")
        folder.mkdir(parents=True)
        (folder / "ci.yml").write_text(text)
        return checks.workflows(tmp.name)

    def test_a_self_hosted_job_must_skip_fork_pull_requests(self):
        unguarded = "on:\n  pull_request:\njobs:\n  test:\n    runs-on: [self-hosted, x]\n    steps:\n      - run: echo\n"
        self.assertEqual(len(self.workflow(unguarded)), 1)
        self.assertIn("job test runs on a self-hosted runner without the fork guard", self.workflow(unguarded)[0])
        guarded = unguarded.replace("    runs-on", "    if: github.event.pull_request.head.repo.full_name == github.repository\n    runs-on")
        self.assertEqual(self.workflow(guarded), [])
        self.assertEqual(self.workflow(guarded.replace("\n", "\r\n")), [])
        both = guarded + "  other:\n    runs-on: self-hosted\n    steps:\n      - run: echo\n"
        self.assertEqual(len(self.workflow(both)), 1)
        self.assertIn("job other", self.workflow(both)[0])
        listed = unguarded.replace("runs-on: [self-hosted, x]", "runs-on:\n      - x\n      - self-hosted")
        self.assertEqual(len(self.workflow(listed)), 1)
        self.assertEqual(self.workflow(unguarded.replace("runs-on: [self-hosted, x]", "runs-on: ubuntu-latest\n    name: self-hosted notes")), [])

    def test_hosted_jobs_and_push_only_workflows_need_no_guard(self):
        self.assertEqual(self.workflow("on:\n  pull_request:\njobs:\n  test:\n    runs-on: ubuntu-latest\n    steps:\n      - run: echo\n"), [])
        self.assertEqual(self.workflow("on:\n  push:\njobs:\n  test:\n    runs-on: [self-hosted]\n    steps:\n      - run: echo\n"), [])

    def test_pull_request_target_is_refused_on_a_self_hosted_runner(self):
        text = "on:\n  pull_request_target:\njobs:\n  test:\n    if: github.event.pull_request.head.repo.full_name == github.repository\n    runs-on: self-hosted\n"
        self.assertIn("pull_request_target", self.workflow(text)[0])

    def pin(self, version, dockerfile):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = pathlib.Path(tmp.name)
        if version is not None:
            (root / "claude-code.version").write_text(version)
        (root / "Dockerfile").write_text(dockerfile)
        return checks.claude_pin(root)

    def test_actions_from_other_repositories_must_name_a_commit(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = pathlib.Path(tmp, ".github", "workflows")
            folder.mkdir(parents=True)
            (folder / "t.yml").write_text("steps:\n  - uses: actions/checkout@v4\n  - uses: a/b@" + "0" * 40 + "\n  - name: x\n    uses: 'c/d@main'\n  - uses: ./local\n")
            found = checks.pinned_actions(tmp)
        self.assertEqual(found, [".github/workflows/t.yml: actions/checkout@v4 is not pinned to a commit", ".github/workflows/t.yml: c/d@main is not pinned to a commit"])
        self.assertEqual(checks.pinned_actions(), [])

    def test_every_yaml_spelling_of_uses_is_read_also_in_local_actions(self):
        with tempfile.TemporaryDirectory() as tmp:
            workflows, action = pathlib.Path(tmp, ".github", "workflows"), pathlib.Path(tmp, ".github", "actions", "x")
            workflows.mkdir(parents=True)
            action.mkdir(parents=True)
            (workflows / "t.yml").write_text("steps:\n  -   uses: a/one@v1\n  - {uses: a/two@v1}\n  - {name: y, uses: a/three@v1}\n  - \"uses\": a/four@v1\n"
                                             "  - uses : a/five@v1\n  - 'uses':\n      a/six@v1\n    # uses: commented/out@v1\n  - {uses: a/pinned@" + "0" * 40 + "}\n")
            (action / "action.yml").write_text("runs:\n  using: composite\n  steps:\n    - uses: a/local@v1\n")
            found = checks.pinned_actions(tmp)
        self.assertEqual([line.split(": ")[1].split(" ")[0] for line in found], ["a/local@v1", "a/one@v1", "a/two@v1", "a/three@v1", "a/four@v1", "a/five@v1", "a/six@v1"])
        self.assertTrue(found[0].startswith(".github/actions/x/action.yml: "))

    def test_the_image_must_install_the_pinned_claude_code_and_check_it(self):
        good = 'RUN curl -fsSL https://claude.ai/install.sh | bash -s "$version" \\\n && /opt/claude/.local/bin/claude --version\n'
        self.assertEqual(self.pin("2.1.326\n", good), [])
        self.assertEqual(len(self.pin("2.1.326\n", "RUN curl -fsSL https://claude.ai/install.sh | bash\n")), 1)
        self.assertEqual(len(self.pin("2.1.326\n", good.replace("claude --version", "true"))), 1)
        for version in ("latest", "2.1", "2.1.326 and more", ""):
            self.assertIn("must hold one x.y.z version", self.pin(version, good)[0])
        self.assertIn("claude-code.version", self.pin(None, good)[0])

    def compose(self, compose, source):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = pathlib.Path(tmp.name)
        (root / "app").mkdir()
        (root / "docker-compose.yml").write_text(compose)
        (root / "app" / "server.py").write_text(source)
        return checks.compose_env(root, ("REVIEW_WORKERS",))

    def test_the_compose_file_must_pass_tuning_variables_through_with_the_server_default(self):
        source = 'N = int(os.environ.get("REVIEW_WORKERS", "3"))\n'
        self.assertEqual(self.compose("    environment:\n      REVIEW_WORKERS: ${REVIEW_WORKERS:-3}\n", source), [])
        self.assertIn("does not pass REVIEW_WORKERS through as ${REVIEW_WORKERS:-3}", self.compose("    environment:\n      PORT: 1\n", source)[0])
        self.assertIn("defaults REVIEW_WORKERS to 5, the server to 3", self.compose("      REVIEW_WORKERS: ${REVIEW_WORKERS:-5}\n", source)[0])
        self.assertIn("is not read by the server", self.compose("      REVIEW_WORKERS: ${REVIEW_WORKERS:-3}\n", "x = 1\n")[0])

    def test_the_image_job_runs_the_cli_contract_check(self):
        workflow = (checks.ROOT / ".github" / "workflows" / "test.yml").read_text(encoding="utf-8")
        self.assertIn("tools/ci/cli_contract.py", workflow)
        self.assertIn("test_cli_contract", workflow)
        self.assertTrue((checks.ROOT / "tools" / "ci" / "cli_contract.py").is_file())

    def test_this_repository_passes(self):
        self.assertEqual(checks.claude_pin(), [])
        self.assertEqual(checks.workflows(), [])
        self.assertEqual(checks.secrets(), [])
        self.assertEqual(checks.docker_context(), [])
        self.assertEqual(checks.compose_env(), [])
        self.assertEqual(checks.coverage_scope(), [])
        self.assertEqual(checks.js_syntax(), [])

    def test_a_long_file_only_warns_but_other_problems_fail(self):
        long_file = mock.patch.object(checks, "size_cap", return_value=["app/big.py has 800 lines, the limit is 750"])
        clean = (mock.patch.object(checks, "workflows", return_value=[]), mock.patch.object(checks, "js_syntax", return_value=[]))
        with long_file, mock.patch.object(checks, "secrets", return_value=[]), mock.patch.object(checks, "claude_pin", return_value=[]), clean[0], clean[1]:
            self.assertEqual(checks.main(), 0)
        with long_file, mock.patch.object(checks, "secrets", return_value=["x.txt: looks like a secret"]), clean[0], clean[1]:
            self.assertEqual(checks.main(), 1)
        with long_file, mock.patch.object(checks, "secrets", return_value=[]), mock.patch.object(checks, "workflows", return_value=["ci.yml: job test"]), clean[1]:
            self.assertEqual(checks.main(), 1)


class HeaderBrowserCheck(unittest.TestCase):
    def test_the_served_policy_covers_every_served_script(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp, mock.patch.dict(os.environ):
            fresh = "pr_review" not in sys.modules
            server = check_header_browser.server_for(tmp)
            pr = sys.modules["pr_review"]
            if fresh:
                self.addCleanup(sys.modules.pop, "pr_review", None)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                with opener.open(f"http://127.0.0.1:{server.server_port}/review/", timeout=10) as response:
                    policy, page = response.headers["Content-Security-Policy"], response.read().decode("utf-8")
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=10)
                pr.PAGE = pr.render_dashboard()
                pr.CSP = pr.security_policy(pr.PAGE)
        scripts = re.findall(r"<script>(.*?)</script>", page, re.S)
        self.assertEqual(len(scripts), len(re.findall(r"<script\b", page)))
        self.assertIn("data-ci-icon-rendered", scripts[-1])
        for script in scripts:
            self.assertIn("'sha256-" + base64.b64encode(hashlib.sha256(script.encode("utf-8")).digest()).decode() + "'", policy)


if __name__ == "__main__":
    unittest.main()
