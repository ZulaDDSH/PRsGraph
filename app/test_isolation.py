import contextlib
import io
import json
import os
import signal
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from test_opencode_direct import Wire
from test_pr_review import Base
import codegraph_context
import isolation
import opencode_direct as direct
import pr_review as pr
import usage
import worker

ALL_CAPS = sum(1 << bit for bit in isolation.CAPS.values())


def layout(tmp):
    return {"data": Path(tmp, "work"), "checkouts": Path(tmp, "checkouts"), "private": [Path(tmp, "home")], "secrets": Path(tmp, "secrets"), "binary": Path(tmp, "claude")}


class Fs:
    """Records the ownership and permission calls instead of making them, whatever the OS."""

    def __init__(self, test):
        self.calls = []
        test.enterContext(mock.patch.object(os, "chown", lambda p, u, g: self.calls.append(("chown", str(p), u, g)), create=True))
        test.enterContext(mock.patch.object(os, "chmod", lambda p, m: self.calls.append(("chmod", str(p), m))))
        test.enterContext(mock.patch.object(os, "geteuid", lambda: 10001, create=True))
        test.enterContext(mock.patch.object(os, "getegid", lambda: 10001, create=True))
        test.enterContext(mock.patch.object(isolation, "kill_uid", lambda uid: self.killed.append(uid) or self.stray))
        test.enterContext(mock.patch.object(isolation, "reclaim", lambda path: None))
        test.enterContext(mock.patch.object(isolation, "sweep", lambda uid: [], create=True))
        test.enterContext(mock.patch.object(isolation.shutil, "which", lambda name: "/usr/bin/" + name))
        test.enterContext(mock.patch.object(isolation, "problems", lambda lay: self.found))
        test.enterContext(mock.patch.dict(os.environ, {"REVIEW_ISOLATION": "auto"}))
        self.killed, self.stray, self.found = [], [], []
        isolation.LEASES.clear()
        isolation.USED.clear()
        isolation.WARNED.clear()
        test.addCleanup(isolation.LEASES.clear)
        test.addCleanup(isolation.USED.clear)

    def where(self, kind):
        return [c for c in self.calls if c[0] == kind]


class Sandbox(Base):
    def setUp(self):
        super().setUp()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.layout = layout(self.tmp.name)
        self.fs = Fs(self)
        self.checkout = Path(self.tmp.name, "checkouts", "o__a-1-abc")

    def test_off_runs_as_the_service_user_without_a_word(self):
        with mock.patch.dict(os.environ, {"REVIEW_ISOLATION": "off"}), contextlib.redirect_stdout(io.StringIO()) as out, \
                isolation.sandbox(self.checkout, True, self.layout) as box:
            self.assertIsNone(box)
        self.assertEqual(out.getvalue(), "")
        self.assertEqual(self.fs.calls, [])

    def test_auto_without_the_means_never_opens_a_checkout(self):
        for portable, found, why in ((True, ["CAP_SETUID is not held by the server process"], "CAP_SETUID"), (False, [], "claude-oauth-token")):
            self.fs.found = found
            with self.subTest(why), self.assertRaisesRegex(isolation.Unavailable, why):
                with isolation.sandbox(self.checkout, portable, self.layout):
                    self.fail("the reviewer must not run")
        self.assertEqual((self.fs.calls, isolation.LEASES, isolation.USED), ([], {}, set()))

    def test_auto_without_the_means_runs_a_review_without_a_checkout_and_says_so_loudly_once(self):
        self.fs.found = ["CAP_SETUID is not held by the server process"]
        with contextlib.redirect_stdout(io.StringIO()) as out:
            for _ in range(3):
                with isolation.sandbox(None, True, self.layout) as box:
                    self.assertIsNone(box)
        self.assertEqual(out.getvalue().count("WITHOUT OS isolation"), 1)
        self.assertIn("CAP_SETUID", out.getvalue())
        self.assertEqual(self.fs.calls, [])

    def test_the_selfcheck_leases_the_top_of_the_range_so_it_cannot_kill_a_live_review(self):
        dead = mock.Mock(stdout="", stderr="", returncode=1)
        with mock.patch.object(isolation.subprocess, "run", return_value=dead), contextlib.redirect_stdout(io.StringIO()):
            isolation.selfcheck(self.layout)
        self.assertEqual(sorted(self.fs.killed), [20254, 20255])

    def test_required_without_the_means_refuses(self):
        self.fs.found = ["setpriv (util-linux) is not installed"]
        with mock.patch.dict(os.environ, {"REVIEW_ISOLATION": "required"}), self.assertRaises(isolation.Unavailable) as caught:
            with isolation.sandbox(self.checkout, True, self.layout):
                self.fail("the reviewer must not run")
        self.assertIn("setpriv", str(caught.exception))

    def test_a_mistyped_mode_is_required_not_auto(self):
        with mock.patch.dict(os.environ, {"REVIEW_ISOLATION": "requird"}):
            self.assertEqual(isolation.mode(), "required")

    def test_a_claude_login_review_cannot_be_isolated(self):
        with contextlib.redirect_stdout(io.StringIO()), isolation.sandbox(None, False, self.layout) as box:
            self.assertIsNone(box)
        with mock.patch.dict(os.environ, {"REVIEW_ISOLATION": "required"}), self.assertRaises(isolation.Unavailable) as caught:
            with isolation.sandbox(self.checkout, False, self.layout):
                self.fail("the reviewer must not run")
        self.assertIn("claude-oauth-token", str(caught.exception))
        self.assertEqual(self.fs.calls, [])

    def test_the_checkout_is_closed_then_handed_over_and_taken_back(self):
        with isolation.sandbox(self.checkout, True, self.layout) as box:
            uid = box.uid
            self.assertIn(uid, isolation.uid_range())
            self.assertNotEqual(uid, 10001)
            give = [c for c in self.fs.calls if c[1] == str(self.checkout)]
            self.assertEqual(give, [("chmod", str(self.checkout), 0o550), ("chown", str(self.checkout), 10001, uid)])
            self.assertEqual(self.fs.calls[0], ("chmod", str(self.checkout.parent), 0o711))
            self.assertEqual(self.fs.where("chown")[-1][2:], (uid, 10001))
            self.assertEqual(self.fs.killed, [])
        back = [c for c in self.fs.calls if c[1] == str(self.checkout)][2:]
        self.assertEqual(back, [("chown", str(self.checkout), 10001, 10001), ("chmod", str(self.checkout), 0o700)])
        self.assertEqual(self.fs.killed, [uid])
        self.assertEqual(isolation.USED, set())
        self.assertEqual(isolation.LEASES, {})

    def test_the_cli_is_started_through_setpriv_with_no_capabilities_left(self):
        with isolation.sandbox(self.checkout, True, self.layout) as box:
            cmd = box.wrap(["claude", "-p"])
        self.assertEqual(cmd[0], "/usr/bin/setpriv")
        self.assertEqual(cmd[-2:], ["claude", "-p"])
        for flag in (f"--reuid={box.uid}", f"--regid={box.uid}", "--clear-groups", "--inh-caps=-all", "--ambient-caps=-all", "--no-new-privs"):
            self.assertIn(flag, cmd[:cmd.index("--")])

    def test_each_review_gets_its_own_uid_and_parts_of_one_review_share_it(self):
        other = Path(self.tmp.name, "checkouts", "o__b-2-abc")
        with isolation.sandbox(self.checkout, True, self.layout) as one, isolation.sandbox(self.checkout, True, self.layout) as part, \
                isolation.sandbox(other, True, self.layout) as two:
            self.assertEqual(one.uid, part.uid)
            self.assertNotEqual(one.uid, two.uid)
            self.assertNotEqual(one.home, part.home)
        self.assertEqual(self.fs.killed.count(one.uid), 1)
        self.assertEqual(sorted(self.fs.killed), sorted({one.uid, two.uid}))

    def test_a_part_that_ends_does_not_take_the_checkout_from_the_ones_still_running(self):
        with isolation.sandbox(self.checkout, True, self.layout) as one:
            with isolation.sandbox(self.checkout, True, self.layout):
                pass
            self.assertEqual(self.fs.killed, [])
            self.assertEqual(len([c for c in self.fs.calls if c == ("chmod", str(self.checkout), 0o700)]), 0)
            self.assertIn(one.uid, isolation.USED)

    def test_a_review_without_a_checkout_is_isolated_too_and_leaves_nothing_behind(self):
        with isolation.sandbox(None, True, self.layout) as box:
            self.assertTrue(os.path.isdir(box.home))
            self.assertEqual([c for c in self.fs.calls if c[0] == "chown"], [("chown", box.home, box.uid, 10001)])
        self.assertFalse(os.path.exists(box.home))
        self.assertEqual(isolation.USED, set())

    def test_the_home_is_private_to_the_reviewer_and_the_service(self):
        with isolation.sandbox(None, True, self.layout) as box:
            self.assertIn(("chmod", box.home, 0o710), self.fs.calls)

    def test_a_process_that_survives_the_kill_retires_its_uid(self):
        self.fs.stray = [4242]
        with contextlib.redirect_stdout(io.StringIO()) as out, isolation.sandbox(self.checkout, True, self.layout) as box:
            pass
        self.assertIn(box.uid, isolation.USED)
        self.assertIn("survived SIGKILL", out.getvalue())
        self.fs.stray = []
        with isolation.sandbox(Path(self.tmp.name, "checkouts", "o__b-2-abc"), True, self.layout) as later:
            self.assertNotEqual(later.uid, box.uid)

    def test_every_uid_in_use_is_refused_not_shared(self):
        with mock.patch.dict(os.environ, {"REVIEWER_UID_BASE": "30000", "REVIEWER_UID_COUNT": "1"}):
            with isolation.sandbox(self.checkout, True, self.layout):
                with self.assertRaises(isolation.Unavailable), isolation.sandbox(Path(self.tmp.name, "checkouts", "o__b-2-abc"), True, self.layout):
                    self.fail("a second review must not share the uid")
            with isolation.sandbox(Path(self.tmp.name, "checkouts", "o__b-2-abc"), True, self.layout) as box:
                self.assertEqual(box.uid, 30000)

    def test_a_failed_handover_leaves_no_lease(self):
        with mock.patch.object(os, "chown", side_effect=PermissionError), self.assertRaises(PermissionError), \
                isolation.sandbox(self.checkout, True, self.layout):
            self.fail("the reviewer must not run")
        self.assertEqual((isolation.USED, isolation.LEASES), (set(), {}))


class Launch(Base):
    def setUp(self):
        super().setUp()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.fs = Fs(self)
        self.checkout = Path(self.tmp.name, "o__a-1-abc")
        self.checkout.mkdir()
        self.seen = []
        self.wire = Wire()

    def run_review(self, model, cwd, **env):
        def fake_run(cmd, **kw):
            self.seen.append((cmd, kw))
            return mock.Mock(returncode=0, stdout=json.dumps({"type": "result", "result": "ok", "usage": {}}), stderr="")
        with mock.patch.object(pr, "cli_run", fake_run), mock.patch.object(pr, "secret_values", lambda: []), mock.patch.object(pr, "CLAUDE", "/opt/claude/bin/claude"), \
                mock.patch.object(direct, "open_stream", self.wire), \
                mock.patch.dict(os.environ, env), mock.patch.object(pr, "OPENCODE_MODELS", {"oc_x": "x"}), mock.patch.object(pr, "opencode_key", lambda: "oc-key"), \
                mock.patch.object(pr, "read_secret", lambda name: "claude-token" if name == "claude-oauth-token" else ""), \
                mock.patch.object(pr, "isolation_layout", lambda: layout(self.tmp.name)):
            return pr.run_claude("p", "s", model, "low", cwd)

    def test_the_cli_runs_as_the_review_uid_with_a_private_home_and_only_its_own_credentials(self):
        with mock.patch.dict(os.environ, {"GITHUB_TOKEN": "gh-secret", "HOME": "/home/claude"}):
            self.run_review("oc_x", self.checkout)
        cmd, kw = self.seen[0]
        self.assertEqual(cmd[0], "/usr/bin/setpriv")
        self.assertEqual(cmd[cmd.index("--") + 1], "/opt/claude/bin/claude")
        self.assertIn("--ambient-caps=-all", cmd)
        self.assertEqual(kw["cwd"], str(self.checkout))
        env = kw["env"]
        self.assertNotEqual(env["HOME"], "/home/claude")
        self.assertEqual(env["TMPDIR"], env["HOME"])
        self.assertEqual(env["ANTHROPIC_AUTH_TOKEN"], "oc-key")
        self.assertNotIn("gh-secret", json.dumps(env))
        self.assertNotIn("CLAUDE_CODE_OAUTH_TOKEN", env)
        self.assertFalse(os.path.exists(env["HOME"]))
        self.assertEqual(self.fs.killed, [int(cmd[1].split("=")[1])])

    def test_a_claude_review_with_a_token_secret_is_isolated_and_gets_only_that_token(self):
        self.run_review("sonnet", self.checkout)
        cmd, kw = self.seen[0]
        self.assertEqual(cmd[0], "/usr/bin/setpriv")
        self.assertEqual(kw["env"]["CLAUDE_CODE_OAUTH_TOKEN"], "claude-token")
        self.assertNotIn("ANTHROPIC_AUTH_TOKEN", kw["env"])

    def test_a_review_without_tools_runs_in_its_own_home_not_in_tmp(self):
        self.run_review("sonnet", None)
        cmd, kw = self.seen[0]
        self.assertEqual(cmd[0], "/usr/bin/setpriv")
        self.assertEqual(kw["cwd"], kw["env"]["HOME"])
        self.assertIn("--tools", cmd)

    def test_an_opencode_review_without_tools_never_reaches_the_reviewer_uid_or_its_environment(self):
        for value in ("required", "off"):
            self.assertEqual(self.run_review("oc_x", None, REVIEW_ISOLATION=value), "A review")
        self.assertEqual((self.seen, self.fs.killed, self.fs.calls), ([], [], []))
        self.assertEqual(len(self.wire.requests), 2)
        self.assertEqual(self.wire.header("authorization"), "Bearer oc-key")
        self.assertNotIn("oc-key", self.wire.requests[0].full_url + json.dumps(self.wire.body()))

    def test_required_refuses_before_the_cli_starts(self):
        self.fs.found = ["CAP_CHOWN is not held by the server process"]
        with self.assertRaises(isolation.Unavailable):
            self.run_review("oc_x", self.checkout, REVIEW_ISOLATION="required")
        self.assertEqual(self.seen, [])

    def test_off_and_auto_without_the_means_keep_the_old_launch(self):
        self.fs.found = ["CAP_CHOWN is not held by the server process"]
        for value, cwd in (("off", self.checkout), ("auto", None)):
            with contextlib.redirect_stdout(io.StringIO()):
                self.run_review("oc_x", cwd, REVIEW_ISOLATION=value, HOME="/home/claude")
            cmd, kw = self.seen[-1]
            self.assertEqual(cmd[0], "/opt/claude/bin/claude")
            self.assertEqual(kw["env"]["HOME"], "/home/claude")
            self.assertNotIn("TMPDIR", kw["env"])
        self.assertEqual(self.run_review("sonnet", None, REVIEW_ISOLATION="off"), "ok")
        self.assertEqual(self.seen[-1][1]["cwd"], "/tmp")
        started = len(self.seen)
        with self.assertRaises(isolation.Unavailable):
            self.run_review("oc_x", self.checkout, REVIEW_ISOLATION="auto")
        self.assertEqual(len(self.seen), started)


class Problems(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.layout = layout(self.tmp.name)
        self.open = set()
        self.caps = ALL_CAPS
        self.enterContext(mock.patch.object(isolation, "on_linux", lambda: True))
        self.enterContext(mock.patch.object(isolation, "effective_caps", lambda: self.caps))
        self.enterContext(mock.patch.object(isolation.shutil, "which", lambda name: "/usr/bin/" + name))
        self.enterContext(mock.patch.object(isolation, "open_to_others", lambda path: str(path) in self.open))
        self.enterContext(mock.patch.object(os, "geteuid", lambda: 10001, create=True))
        self.enterContext(mock.patch.dict(os.environ, {"REVIEWER_UID_BASE": "20000", "REVIEWER_UID_COUNT": "256"}))

    def test_a_correctly_set_up_service_has_no_problem(self):
        self.assertEqual(isolation.problems(self.layout), [])

    def test_every_missing_capability_is_named(self):
        self.caps = 0
        self.assertEqual(len(isolation.problems(self.layout)), 4)
        self.caps = ALL_CAPS & ~(1 << isolation.CAPS["CAP_KILL"])
        self.assertEqual(isolation.problems(self.layout), ["CAP_KILL is not held by the server process"])

    def test_no_setpriv_is_a_problem(self):
        with mock.patch.object(isolation.shutil, "which", lambda name: None):
            self.assertEqual(isolation.problems(self.layout), ["setpriv (util-linux) is not installed"])

    def test_not_linux_is_a_problem(self):
        with mock.patch.object(isolation, "on_linux", lambda: False):
            self.assertEqual(isolation.problems(self.layout), ["the server does not run on Linux"])

    def test_checkouts_inside_the_data_folder_are_a_problem(self):
        self.layout["checkouts"] = self.layout["data"] / "checkouts"
        self.assertIn("inside the service data folder", isolation.problems(self.layout)[0])

    def test_service_data_and_home_that_others_can_enter_are_problems(self):
        self.open = {str(self.layout["data"]), str(self.layout["private"][0])}
        found = isolation.problems(self.layout)
        self.assertEqual(len(found), 2)
        self.assertTrue(all("chmod 700" in f for f in found))

    def test_secrets_are_a_problem_only_when_a_file_is_readable_through_an_open_folder(self):
        secrets = self.layout["secrets"]
        secrets.mkdir()
        (secrets / "github-token").write_text("x")
        (secrets / "proxy-secret").write_text("x")
        self.open = {str(secrets / "proxy-secret")}
        self.assertEqual(isolation.problems(self.layout), [])
        self.open.add(str(secrets))
        self.assertEqual(isolation.problems(self.layout), [f"{secrets / 'proxy-secret'} is readable by other users (chmod 600)"])

    def test_the_cli_binary_must_be_usable_by_the_reviewer_uid(self):
        self.layout["binary"].write_text("x")
        self.layout["binary"].chmod(0o700)
        with mock.patch.object(Path, "stat", return_value=mock.Mock(st_mode=0o100700)):
            self.assertIn("not readable and executable by other users", isolation.problems(self.layout)[0])
        with mock.patch.object(Path, "stat", return_value=mock.Mock(st_mode=0o100755)):
            self.assertEqual(isolation.problems(self.layout), [])

    def test_the_service_uid_must_be_outside_the_reviewer_range_and_the_range_valid(self):
        with mock.patch.dict(os.environ, {"REVIEWER_UID_BASE": "10000", "REVIEWER_UID_COUNT": "10"}):
            self.assertEqual(isolation.problems(self.layout), ["the service runs as a uid inside the reviewer uid range"])
        for base, count in (("0", "10"), ("x", "10"), ("20000", "0"), ("20000", "")):
            with mock.patch.dict(os.environ, {"REVIEWER_UID_BASE": base, "REVIEWER_UID_COUNT": count}):
                self.assertIn("not a valid uid range", isolation.problems(self.layout)[0])


class NoCheckout(Base):
    def setUp(self):
        super().setUp()
        self.home = tempfile.TemporaryDirectory()
        self.addCleanup(self.home.cleanup)
        self.found, self.secrets, self.logged = [], {"github-token": "t"}, []
        for patch in (mock.patch.object(isolation, "problems", lambda lay: self.found), mock.patch.object(pr, "verify_checkout_storage"),
                      mock.patch.object(pr, "read_secret", lambda name: self.secrets.get(name, "")), mock.patch.object(pr.appauth, "token", return_value=""),
                      mock.patch.object(pr.errorlog, "warn", lambda *a, **kw: self.logged.append((a, kw))), mock.patch.object(pr.errorlog, "report"),
                      mock.patch.dict(os.environ, {"REVIEW_ISOLATION": "auto", "HOME": self.home.name})):
            self.enterContext(patch)

    def checkout_runs_git(self):
        with mock.patch.object(pr, "run_limited", mock.Mock(side_effect=RuntimeError("stop"))) as git, contextlib.redirect_stdout(io.StringIO()):
            self.assertIsNone(pr.checkout("o/a", 3))
        return git.called

    def sign_in_with_a_login(self):
        Path(self.home.name, ".claude").mkdir()
        Path(self.home.name, ".claude", ".credentials.json").write_text("{}")

    def test_auto_without_the_means_makes_no_checkout_and_says_why(self):
        self.found = ["CAP_SETUID is not held by the server process"]
        self.assertFalse(self.checkout_runs_git())
        self.assertEqual(list(pr.checkout_root().glob("*")), [])
        (args, kw), = self.logged
        self.assertIn("diff only", args[1])
        self.assertIn("CAP_SETUID", kw["message"])
        self.assertEqual((kw["repo"], kw["number"]), ("o/a", 3))

    def test_auto_with_only_the_claude_login_makes_no_checkout(self):
        self.sign_in_with_a_login()
        self.assertFalse(self.checkout_runs_git())
        self.assertIn("claude-oauth-token", self.logged[0][1]["message"])

    def test_auto_with_isolation_checks_out_with_a_token_or_without_any_claude_sign_in(self):
        self.assertTrue(self.checkout_runs_git())
        self.sign_in_with_a_login()
        self.secrets["claude-oauth-token"] = "claude-token"
        self.assertTrue(self.checkout_runs_git())
        self.assertEqual(self.logged, [])

    def test_off_and_required_keep_the_checkout(self):
        self.found = ["CAP_SETUID is not held by the server process"]
        for value in ("off", "required"):
            with self.subTest(value), mock.patch.dict(os.environ, {"REVIEW_ISOLATION": value}):
                self.assertTrue(self.checkout_runs_git())
        self.assertEqual(self.logged, [])

    def startup(self):
        with mock.patch.object(worker, "ThreadingHTTPServer"), mock.patch.object(pr, "clear_checkouts"), mock.patch.object(worker.errorlog, "install"), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            worker.main()
        return out.getvalue()

    def test_startup_says_why_no_checkout_will_be_made_with_only_the_claude_login(self):
        self.sign_in_with_a_login()
        out = self.startup()
        self.assertNotIn("isolation: ON", out)
        self.assertIn("no PR code is checked out", out)
        self.assertIn("claude-oauth-token", out)
        self.assertIn(".credentials.json", out)
        with mock.patch.dict(os.environ, {"REVIEW_ISOLATION": "required"}):
            self.assertIn("Claude reviews are REFUSED", self.startup())
        self.secrets["claude-oauth-token"] = "claude-token"
        self.assertIn("isolation: ON", self.startup())

    def deploy_check(self):
        with mock.patch.object(isolation, "STATUS", "unset"), contextlib.redirect_stdout(io.StringIO()) as out:
            code = isolation.deploy_check(pr)
            self.assertEqual(isolation.STATUS, "/proc/1/status")
        return code, out.getvalue()

    def test_the_deploy_check_fails_when_the_new_code_would_stop_making_checkouts(self):
        self.assertEqual(self.deploy_check()[0], 0)
        self.found = ["CAP_SETUID is not held by the server process"]
        code, out = self.deploy_check()
        self.assertEqual(code, 3)
        self.assertIn("CAP_SETUID", out)
        with mock.patch.dict(os.environ, {"REVIEW_ISOLATION": "off"}):
            self.assertEqual(self.deploy_check()[0], 0)
        self.found = []
        self.sign_in_with_a_login()
        self.assertEqual(self.deploy_check()[0], 3)
        self.secrets["claude-oauth-token"] = "claude-token"
        self.assertEqual(self.deploy_check()[0], 0)

    def test_the_deploy_check_leaves_a_server_without_checkout_storage_alone_unless_isolation_is_required(self):
        self.found = ["CAP_SETUID is not held by the server process"]
        pr.verify_checkout_storage.side_effect = ValueError("checkout storage must be a dedicated exact mount")
        code, out = self.deploy_check()
        self.assertEqual(code, 0)
        self.assertIn("makes no checkouts", out)
        with mock.patch.dict(os.environ, {"REVIEW_ISOLATION": "required"}):
            self.assertEqual(self.deploy_check()[0], 3)

    def test_capabilities_are_read_from_the_status_file_asked_for(self):
        status = Path(self.home.name, "status")
        status.write_text("Name:\tpython\nCapEff:\t00000000000000e1\n")
        with mock.patch.object(isolation, "STATUS", str(status)):
            self.assertEqual(isolation.effective_caps(), ALL_CAPS)

    def test_the_worker_reports_unhealthy_when_it_would_refuse_every_checkout(self):
        seen = []
        handler = mock.Mock(path="/health", trusted=lambda: True, reply=lambda code, body: seen.append((code, body)))
        worker.Handler.do_GET(handler)
        self.found = ["setpriv (util-linux) is not installed"]
        worker.Handler.do_GET(handler)
        self.assertEqual(seen[0], (200, {"ok": True}))
        self.assertFalse(seen[1][1]["ok"])
        self.assertIn("setpriv", seen[1][1]["why"])


class ServiceChildren(Base):
    DROP = ["/usr/bin/setpriv", "--inh-caps=-all", "--ambient-caps=-all", "--no-new-privs", "--"]

    def setUp(self):
        super().setUp()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.fs = Fs(self)
        self.seen = []
        self.enterContext(mock.patch.object(isolation, "on_linux", lambda: True))
        self.enterContext(mock.patch.object(isolation, "effective_caps", lambda: ALL_CAPS))

    def popen(self, cmd, **kw):
        self.seen.append(cmd)
        proc = mock.Mock(returncode=0)
        proc.poll.return_value = 0
        proc.communicate.return_value = ("", "")
        return proc

    def test_git_does_not_inherit_the_service_capabilities(self):
        with mock.patch.object(pr.subprocess, "Popen", self.popen):
            done = pr.run_limited(["git", "status"], self.tmp.name, {}, lambda: "")
        self.assertEqual(self.seen, [[*self.DROP, "git", "status"]])
        self.assertEqual(done.args, ["git", "status"])

    def test_codegraph_does_not_inherit_the_service_capabilities(self):
        with mock.patch.dict(os.environ, {"REVIEW_ISOLATION": "off"}), mock.patch.object(codegraph_context.subprocess, "Popen", self.popen), mock.patch.object(codegraph_context.shutil, "which", lambda name: "/usr/bin/" + name), \
                mock.patch.object(pr, "checkout_root", lambda: Path(self.tmp.name)), mock.patch.object(pr, "tree_bytes", lambda path: 0), mock.patch.object(pr, "CHECKOUT_MIN_FREE", 0):
            codegraph_context.context(pr, self.tmp.name, ["a.py"])
        self.assertEqual([cmd[:7] for cmd in self.seen], [[*self.DROP, "/usr/bin/codegraph", "init"], [*self.DROP, "/usr/bin/codegraph", "explore"]])

    def test_a_cli_run_without_a_box_does_not_inherit_the_service_capabilities(self):
        def fake_run(cmd, **kw):
            self.seen.append(cmd)
            return mock.Mock(returncode=0, stdout="", stderr="")
        with mock.patch.dict(os.environ, {"REVIEW_ISOLATION": "off"}), mock.patch.object(pr, "cli_run", fake_run), mock.patch.object(pr, "CLAUDE", "/opt/claude"), \
                mock.patch.object(pr, "read_secret", lambda name: ""):
            pr.cli_execute("p", "s", "sonnet", "low", None, 1, 5)
        self.assertEqual(self.seen[0][:6], [*self.DROP, "/opt/claude"])

    def test_the_login_renewal_does_not_inherit_the_service_capabilities(self):
        with mock.patch.object(usage.subprocess, "run", lambda cmd, **kw: self.seen.append(cmd)), mock.patch.dict(usage.RENEWED, {"at": 0}), \
                mock.patch.object(pr, "CLAUDE", "/opt/claude"), mock.patch.object(pr, "read_secret", lambda name: ""):
            usage.renew_login()
        self.assertEqual(self.seen[0][:6], [*self.DROP, "/opt/claude"])


class Teardown(Base):
    def setUp(self):
        super().setUp()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.fs = Fs(self)

    def test_the_uid_is_killed_before_its_files_are_removed_and_freed_after(self):
        events = []
        remove = isolation.remove_tree

        def removed(path):
            events.append(("home", list(self.fs.killed), sorted(isolation.USED)))
            remove(path)
        with mock.patch.object(isolation, "remove_tree", removed), mock.patch.object(isolation, "sweep", lambda uid: events.append(("sweep", uid, sorted(isolation.USED))) or [], create=True), \
                isolation.sandbox(None, True, layout(self.tmp.name)) as box:
            uid, home = box.uid, box.home
        self.assertEqual(events, [("home", [uid], [uid]), ("sweep", uid, [uid])])
        self.assertFalse(os.path.exists(home))
        self.assertEqual(isolation.USED, set())

    def test_a_uid_that_left_files_behind_is_retired(self):
        with mock.patch.object(isolation, "sweep", lambda uid: ["/dev/shm/left"], create=True), contextlib.redirect_stdout(io.StringIO()) as out, \
                isolation.sandbox(None, True, layout(self.tmp.name)) as box:
            uid = box.uid
        self.assertEqual(isolation.USED, {uid})
        self.assertIn("/dev/shm/left", out.getvalue())


class SharedFolders(unittest.TestCase):
    def test_only_what_the_uid_owns_is_taken_back_and_removed(self):
        taken = []
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(isolation.tempfile, "gettempdir", lambda: tmp), mock.patch.object(isolation, "SHARED", (str(Path(tmp, "absent")),), create=True), \
                mock.patch.object(isolation, "reclaim", taken.append):
            Path(tmp, "file").write_text("x")
            Path(tmp, "folder", "inner").mkdir(parents=True)
            uid = os.lstat(Path(tmp, "file")).st_uid
            self.assertEqual(isolation.sweep(uid + 1), [])
            self.assertEqual(sorted(os.listdir(tmp)), ["file", "folder"])
            self.assertEqual(isolation.sweep(uid), [])
            self.assertEqual(os.listdir(tmp), [])
        self.assertEqual(sorted(Path(p).name for p in taken), ["file", "folder"])

    def test_what_cannot_be_removed_is_returned(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(isolation.tempfile, "gettempdir", lambda: tmp), mock.patch.object(isolation, "SHARED", (), create=True), \
                mock.patch.object(isolation, "reclaim", lambda path: None):
            Path(tmp, "file").write_text("x")
            with mock.patch.object(os, "unlink", side_effect=PermissionError):
                left = isolation.sweep(os.lstat(Path(tmp, "file")).st_uid)
        self.assertEqual([Path(p).name for p in left], ["file"])


class CodeGraphBox(Base):
    def setUp(self):
        super().setUp()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.fs = Fs(self)
        self.work = Path(self.tmp.name, "checkouts", "o__a-1-abc")
        self.work.mkdir(parents=True)
        (self.work / "a.py").write_text("x")
        self.runs, self.reclaimed, self.stripped = [], [], []
        self.modes = []
        self.enterContext(mock.patch.object(isolation, "reclaim", lambda path, *mode: (self.reclaimed.append(str(path)), self.modes.append((str(path), mode)))))
        self.enterContext(mock.patch.object(codegraph_context.shutil, "which", lambda name: "/usr/bin/" + name))
        self.enterContext(mock.patch.object(pr, "isolation_layout", lambda: layout(self.tmp.name)))
        self.enterContext(mock.patch.object(pr, "strip_links", lambda path: self.stripped.append((str(path), set(isolation.USED)))))

    def fake_run(self, pr_module, command, work, env, timeout, capture=True):
        self.runs.append((command, dict(env), set(isolation.USED)))
        (Path(work) / ".codegraph").mkdir(exist_ok=True)
        return "related code"

    def test_codegraph_runs_as_its_own_uid_and_only_its_own_entries_are_taken_back(self):
        with mock.patch.object(codegraph_context, "run", self.fake_run):
            text, ready = codegraph_context.context(pr, self.work, ["a.py"])
        self.assertTrue(ready)
        self.assertIn("related code", text)
        self.assertEqual(len(self.runs), 2)
        for command, env, used in self.runs:
            self.assertEqual(command[0], "/usr/bin/setpriv")
            uid = int(command[1].split("=")[1])
            self.assertEqual(used, {uid})
            self.assertNotEqual(env["HOME"], str(self.work.parent))
            self.assertEqual(env["TMPDIR"], env["HOME"])
            self.assertEqual((env["GIT_CONFIG_KEY_0"], env["GIT_CONFIG_VALUE_0"]), ("safe.directory", str(self.work)))
        self.assertIn(("chmod", str(self.work), 0o1770), self.fs.calls)
        self.assertIn(("chown", str(self.work), 10001, uid), self.fs.calls)
        self.assertEqual([p for p in self.reclaimed if p.startswith(str(self.work))], [str(self.work / ".codegraph")])
        self.assertIn((str(self.work / ".codegraph"), (0o755,)), self.modes)
        self.assertEqual(self.stripped, [(str(self.work), set())])
        self.assertEqual(isolation.USED, set())

    def test_a_graph_build_runs_as_its_own_uid_too(self):
        with mock.patch.object(codegraph_context, "run", self.fake_run):
            codegraph_context.build(pr, self.work, 60)
        command, env, used = self.runs[0]
        self.assertEqual((len(self.runs), command[0]), (1, "/usr/bin/setpriv"))
        self.assertEqual(used, {int(command[1].split("=")[1])})
        self.assertNotEqual(env["HOME"], str(self.work.parent))
        self.assertIn(str(self.work / ".codegraph"), self.reclaimed)
        self.assertEqual(isolation.USED, set())

    def test_a_failed_index_is_still_taken_back(self):
        def failing(*args, **kw):
            self.fake_run(*args, **kw)
            raise RuntimeError("CodeGraph failed")
        with mock.patch.object(codegraph_context, "run", failing), mock.patch.object(pr.errorlog, "warn") as warn:
            self.assertEqual(codegraph_context.context(pr, self.work, ["a.py"]), ("", False))
        self.assertIn("CodeGraph could not index", warn.call_args.args[1])
        self.assertIn(str(self.work / ".codegraph"), self.reclaimed)
        self.assertEqual(len(self.stripped), 1)
        self.assertEqual(isolation.USED, set())

    def test_required_without_the_means_does_not_run_codegraph(self):
        self.fs.found = ["CAP_CHOWN is not held by the server process"]
        with mock.patch.dict(os.environ, {"REVIEW_ISOLATION": "required"}), mock.patch.object(codegraph_context, "run", self.fake_run):
            self.assertEqual(codegraph_context.context(pr, self.work, ["a.py"]), ("", False))
        self.assertEqual(self.runs, [])


class Sweep(Base):
    def test_the_old_checkouts_are_removed_through_remove_tree(self):
        child = pr.checkout_root() / "left"
        child.mkdir(parents=True)
        with mock.patch.object(pr, "verify_checkout_storage"), mock.patch.object(isolation, "remove_tree") as remove:
            pr.clear_checkouts()
        remove.assert_called_once_with(child)

    def test_an_abandoned_checkout_is_swept_through_remove_tree_and_a_fresh_one_is_not(self):
        root = pr.DATA / "checkouts"
        old, fresh = root / "o__a-1-old", root / "o__a-2-fresh"
        for folder in (old, fresh):
            folder.mkdir(parents=True)
        os.utime(old, (1, 1))
        removed = []
        with mock.patch.object(pr, "verify_checkout_storage"), mock.patch.object(isolation, "remove_tree", removed.append), mock.patch.object(pr, "run_limited", mock.Mock(side_effect=RuntimeError("stop"))), \
                mock.patch.object(pr, "read_secret", lambda name: "tok" if name == "github-token" else ""):
            self.assertIsNone(pr.checkout("o/a", 3))
        self.assertEqual(removed[0], old)
        self.assertEqual(len(removed), 2, "the failed new checkout goes the same way")
        self.assertNotIn(fresh, removed)


class DeepTrees(Base):
    DEPTH = 5000

    def test_reclaim_takes_back_a_tree_nested_past_the_recursion_limit(self):
        owned = []
        below = lambda path: str(path).count("deep")
        with mock.patch.object(isolation, "on_linux", lambda: True), mock.patch.object(os, "lchown", lambda p, u, g: owned.append(p), create=True), \
                mock.patch.object(os, "geteuid", lambda: 10001, create=True), mock.patch.object(os, "getegid", lambda: 10001, create=True), \
                mock.patch.object(os, "chmod", lambda p, m: None), mock.patch.object(os, "lstat", lambda p: mock.Mock(st_mode=0o040755)), \
                mock.patch.object(os, "listdir", lambda p: ["deep"] if below(p) < self.DEPTH else []):
            isolation.reclaim("tree")
        self.assertEqual(len(owned), self.DEPTH + 1)

    def test_a_removal_that_recurses_too_deep_is_reported_not_raised(self):
        with mock.patch.object(isolation, "reclaim"), mock.patch.object(isolation.shutil, "rmtree", side_effect=RecursionError),                 contextlib.redirect_stdout(io.StringIO()) as out:
            isolation.remove_tree(Path("deep-tree"))
        self.assertIn("deep-tree", out.getvalue())

    def test_a_failed_checkout_with_a_tree_too_deep_to_remove_still_falls_back_to_the_diff(self):
        with mock.patch.object(pr, "verify_checkout_storage"), mock.patch.object(pr, "run_limited", mock.Mock(side_effect=RecursionError)), \
                mock.patch.object(pr, "read_secret", lambda name: "t" if name == "github-token" else ""), mock.patch.object(pr.errorlog, "report"), \
                mock.patch.object(isolation.shutil, "rmtree", side_effect=RecursionError), contextlib.redirect_stdout(io.StringIO()):
            self.assertIsNone(pr.checkout("o/a", 3))
        self.assertFalse(any(path.parent == pr.checkout_root() for path in pr.ACTIVE_CHECKOUTS))


    def test_no_module_removes_a_checkout_with_rmtree_itself(self):
        direct = [path.name for path in sorted(Path(isolation.__file__).parent.glob("*.py")) if not path.name.startswith("test_") and "rmtree(work" in path.read_text(encoding="utf-8")]
        self.assertEqual(direct, [])

    def test_the_worker_still_answers_when_its_checkout_is_too_deep_to_remove(self):
        done = mock.Mock(returncode=0, stdout="answer", stderr="")
        body = dict.fromkeys(("repo", "number", "sha", "prompt", "system", "model", "effort", "turns", "timeout"), "x")
        with mock.patch.object(worker, "check", lambda b: b), mock.patch.object(pr, "checkout", return_value=Path("deep-tree")), mock.patch.object(pr, "cli_execute", return_value=done), \
                mock.patch.object(isolation, "reclaim"), mock.patch.object(isolation.shutil, "rmtree", side_effect=RecursionError), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(worker.run(dict(body, checkout=True))["stdout"], "answer")


class Housekeeping(unittest.TestCase):
    def test_reclaim_can_leave_folders_readable(self):
        modes = []
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "a").mkdir()
            with mock.patch.object(isolation, "on_linux", lambda: True), mock.patch.object(os, "lchown", lambda p, u, g: None, create=True),                     mock.patch.object(os, "geteuid", lambda: 10001, create=True), mock.patch.object(os, "getegid", lambda: 10001, create=True),                     mock.patch.object(os, "chmod", lambda p, m: modes.append(m)):
                isolation.reclaim(tmp, 0o755)
        self.assertEqual(modes, [0o755, 0o755])

    def test_kill_uid_kills_what_it_finds_until_nothing_is_left(self):
        found, killed = [[5, 6], [6], []], []
        with mock.patch.object(isolation, "pids_of", lambda uid: found.pop(0)), mock.patch.object(os, "kill", lambda pid, sig: killed.append((pid, sig))), \
                mock.patch.object(isolation.time, "sleep", lambda s: None):
            self.assertEqual(isolation.kill_uid(20000), [])
        self.assertEqual(killed, [(5, getattr(signal, "SIGKILL", 9)), (6, getattr(signal, "SIGKILL", 9)), (6, getattr(signal, "SIGKILL", 9))])

    def test_kill_uid_reports_what_will_not_die(self):
        with mock.patch.object(isolation, "pids_of", lambda uid: [7]), mock.patch.object(os, "kill", side_effect=PermissionError), \
                mock.patch.object(isolation.time, "sleep", lambda s: None):
            self.assertEqual(isolation.kill_uid(20000), [7])

    def test_reclaim_takes_back_every_entry_and_opens_the_folders(self):
        owned, modes = [], []
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "a", "b").mkdir(parents=True)
            Path(tmp, "a", "b", "f").write_text("x")
            Path(tmp, "g").write_text("x")
            with mock.patch.object(isolation, "on_linux", lambda: True), mock.patch.object(os, "lchown", lambda p, u, g: owned.append((Path(p).relative_to(tmp).as_posix(), u, g)), create=True), \
                    mock.patch.object(os, "geteuid", lambda: 10001, create=True), mock.patch.object(os, "getegid", lambda: 10001, create=True), \
                    mock.patch.object(os, "chmod", lambda p, m: modes.append((Path(p).relative_to(tmp).as_posix(), m))):
                isolation.reclaim(tmp)
        self.assertEqual(sorted(o[0] for o in owned), [".", "a", "a/b", "a/b/f", "g"])
        self.assertEqual({o[1:] for o in owned}, {(10001, 10001)})
        self.assertEqual(sorted(m[0] for m in modes), [".", "a", "a/b"])
        self.assertEqual({m[1] for m in modes}, {0o700})

    def test_remove_tree_removes_the_tree_after_taking_it_back(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(isolation, "reclaim", mock.Mock()) as reclaim:
            tree = Path(tmp, "x")
            Path(tree, "d").mkdir(parents=True)
            Path(tree, "d", "f").write_text("x")
            isolation.remove_tree(tree)
            self.assertFalse(tree.exists())
            reclaim.assert_called_once_with(tree)

    def test_startup_report_names_what_is_missing_and_what_a_refusal_means(self):
        lay = layout(tempfile.gettempdir())
        with mock.patch.object(isolation, "problems", lambda l: ["CAP_KILL is not held by the server process"]), mock.patch.object(isolation, "missing", lambda: ["x"]):
            for value, effect in (("auto", "diff only"), ("required", "REFUSED"), ("off", "OFF")):
                with mock.patch.dict(os.environ, {"REVIEW_ISOLATION": value}), contextlib.redirect_stdout(io.StringIO()) as out:
                    isolation.prepare(lay)
                self.assertIn(effect, out.getvalue())
                self.assertEqual("CAP_KILL" in out.getvalue(), value != "off")

    def test_startup_closes_the_service_folders_only_when_isolation_can_work(self):
        lay = layout(tempfile.gettempdir())
        with mock.patch.dict(os.environ, {"REVIEW_ISOLATION": "auto"}), mock.patch.object(isolation, "problems", lambda l: []), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            for absent, closed in (([], True), (["CAP_KILL"], False)):
                chmods = []
                with mock.patch.object(isolation, "missing", lambda: absent), mock.patch.object(os, "chmod", lambda p, m: chmods.append((str(p), m))):
                    isolation.prepare(lay)
                self.assertEqual(chmods == [(str(lay["data"]), 0o700), (str(lay["private"][0]), 0o700)], closed)
                self.assertEqual(chmods == [], not closed)
        self.assertIn("ON", out.getvalue())


class Selfcheck(unittest.TestCase):
    GOOD = {"uid": 20000, "gids": [], "caps_empty": True, "own file": True, "other checkout file": False, "other checkout list": False, "other checkout write": False,
            "own checkout write": False, "own checkout chmod": False, "brain file": False, "secret file": False, "service home list": False, "regain service uid": False, "checkouts list": False, "cli binary usable": True}

    def run_check(self, probe, returncode=0, child="True"):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        lay = layout(tmp.name)
        lay["data"].mkdir()
        lay["secrets"].mkdir()
        (lay["secrets"] / "proxy-secret").write_text("x")
        seen = []
        box = mock.Mock(uid=20000, home=tmp.name, wrap=lambda cmd: seen.append(cmd) or cmd)

        @contextlib.contextmanager
        def sandbox(cwd, portable, layout, top):
            yield box
        with mock.patch.object(isolation, "problems", lambda l: []), mock.patch.object(isolation, "sandbox", sandbox), mock.patch.object(os, "geteuid", lambda: 10001, create=True), \
                mock.patch.object(isolation.subprocess, "run", lambda cmd, **kw: mock.Mock(stdout=child + chr(10), stderr="", returncode=0) if cmd[-1] == getattr(isolation, "CAPS_PROBE", None)
                                  else mock.Mock(stdout=json.dumps(probe), stderr="", returncode=returncode)), \
                mock.patch.dict(os.environ, {"REVIEW_ISOLATION": "auto"}), contextlib.redirect_stdout(io.StringIO()) as out:
            code = isolation.selfcheck(lay)
        self.assertEqual(os.listdir(lay["checkouts"]), [])
        self.assertEqual(os.listdir(lay["data"]), [])
        self.assertEqual(os.listdir(lay["secrets"]), ["proxy-secret"])
        return code, out.getvalue(), seen

    def test_a_probe_that_is_refused_everywhere_passes_and_cleans_up(self):
        code, out, seen = self.run_check(self.GOOD)
        self.assertEqual(code, 0)
        self.assertIn("PASSED", out)
        self.assertNotIn("FAIL", out)
        self.assertEqual(len(seen), 1)

    def test_each_possible_leak_fails_the_check_by_name(self):
        for name in isolation.EXPECTED:
            leaked = dict(self.GOOD, **{name: [1] if name == "gids" else not isolation.EXPECTED[name]})
            code, out, _ = self.run_check(leaked)
            self.assertEqual(code, 1, name)
            self.assertIn("FAIL " + name, out)

    def test_a_probe_that_did_not_run_as_the_reviewer_uid_or_died_fails(self):
        self.assertEqual(self.run_check(dict(self.GOOD, uid=10001))[0], 1)
        self.assertEqual(self.run_check({"error": "boom"})[0], 1)

    def test_correct_probe_json_cannot_hide_a_nonzero_exit(self):
        for returncode in (1, -9):
            with self.subTest(returncode=returncode):
                code, out, _ = self.run_check(self.GOOD, returncode=returncode)
                self.assertEqual(code, 1)
                self.assertIn(f"probe exit code {returncode}", out)
                self.assertNotIn("PASSED", out)

    def test_a_reviewer_that_can_chmod_its_checkout_fails_the_check(self):
        code, out, _ = self.run_check(dict(self.GOOD, **{"own checkout chmod": True}))
        self.assertEqual(code, 1)
        self.assertIn("FAIL own checkout chmod", out)
        self.assertIn('"own checkout chmod": ok(lambda: os.chmod(own, 0o550))', isolation.PROBE)

    def test_a_service_child_that_keeps_capabilities_fails_the_check(self):
        code, out, _ = self.run_check(self.GOOD, child="False")
        self.assertEqual(code, 1)
        self.assertIn("FAIL service child without capabilities", out)

    def test_it_refuses_to_pass_when_isolation_is_unavailable(self):
        with mock.patch.object(isolation, "problems", lambda l: ["CAP_KILL is not held by the server process"]), mock.patch.dict(os.environ, {"REVIEW_ISOLATION": "auto"}),                 contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(isolation.selfcheck({}), 1)
        self.assertIn("CAP_KILL", out.getvalue())
        with mock.patch.dict(os.environ, {"REVIEW_ISOLATION": "off"}), contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(isolation.selfcheck({}), 1)
        self.assertIn("REVIEW_ISOLATION=off", out.getvalue())
