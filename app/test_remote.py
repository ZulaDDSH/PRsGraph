import contextlib
import io
import json
import queue
import shutil
import tempfile
import subprocess
import urllib.error
from pathlib import Path
from unittest import mock

from test_pr_review import Base  # sets REPOS before pr_review is imported
import pr_review as pr
import remote
import worker

SHA = "a" * 40
RESULT = json.dumps({"type": "result", "result": "A remote review", "usage": {"input_tokens": 10, "output_tokens": 5}})


class Client(Base):
    def setUp(self):
        super().setUp()
        self.sent = []
        for p in (mock.patch.object(remote, "URL", "http://worker"), mock.patch.object(remote, "SLOTS", 2), mock.patch.object(remote, "secret", lambda: "s3cret"),
                  mock.patch.object(pr, "secret_values", lambda: []), mock.patch.object(pr, "claude_env", lambda m: {}),
                  mock.patch.object(pr.appauth, "read_token", lambda repo: "ro-token-" + repo)):
            p.start()
            self.addCleanup(p.stop)

    def fake_call(self, answer):
        def call(path, payload=None, timeout=20):
            self.sent.append((path, payload, timeout))
            if isinstance(answer, Exception):
                raise answer
            return answer
        return mock.patch.object(remote, "call", call)

    def test_a_remote_job_sends_the_cli_call_to_the_worker_and_reads_its_output_locally(self):
        self.addCleanup(pr.CHECKOUT_SHAS.clear)
        pr.CHECKOUT_SHAS[Path("/tmp/checkout")] = SHA
        with self.fake_call({"returncode": 0, "stdout": RESULT, "stderr": ""}), mock.patch.object(pr, "cli_run", side_effect=AssertionError("ran locally")):
            with remote.running(("o/a", 5, "b" * 40)):
                text = pr.run_claude("the prompt", "SYS", "sonnet", "medium", "/tmp/checkout")
        self.assertEqual(text, "A remote review")
        path, payload, _ = self.sent[0]
        self.assertEqual(path, "/run")
        self.assertEqual((payload["repo"], payload["number"], payload["sha"], payload["checkout"], payload["token"], payload["model"], payload["effort"]),
                         ("o/a", 5, SHA, True, "ro-token-o/a", "sonnet", "medium"))
        self.assertIn("Turn budget", payload["system"], "the worker gets the finished system prompt and adds nothing")

    def test_a_checkout_the_server_did_not_make_is_never_guessed(self):
        with self.fake_call({"returncode": 0, "stdout": RESULT, "stderr": ""}), remote.running(("o/a", 5, SHA)):
            with self.assertRaises(remote.WorkerError):
                pr.run_claude("p", "SYS", "sonnet", "low", "/tmp/unknown")
        self.assertEqual(self.sent, [])

    def test_a_call_without_a_checkout_sends_no_token(self):
        with self.fake_call({"returncode": 0, "stdout": RESULT, "stderr": ""}), remote.running(("o/a", 5, SHA)):
            pr.run_claude("p", "SYS", "haiku", "low", None)
        self.assertEqual((self.sent[0][1]["checkout"], self.sent[0][1]["token"]), (False, ""))

    def test_outside_a_remote_job_nothing_goes_to_the_worker(self):
        out = subprocess.CompletedProcess([], 0, stdout=RESULT, stderr="")
        with self.fake_call(AssertionError("sent")), mock.patch.object(pr, "cli_run", lambda *a, **k: out):
            self.assertEqual(pr.run_claude("p", "SYS", "sonnet", "low", None), "A remote review")
        self.assertEqual(self.sent, [])

    def test_the_reason_the_worker_takes_no_jobs_is_logged_once_per_change(self):
        logged = []
        self.enterContext(mock.patch.dict(remote.HEALTH, {"at": 0.0, "ok": False}, clear=True))
        refused = {"ok": False, "why": "setpriv (util-linux) is not installed"}
        with mock.patch.object(remote.errorlog, "warn", lambda *a, **kw: logged.append(kw["message"])), contextlib.redirect_stdout(io.StringIO()) as out:
            seen = []
            for answer in (refused, refused, urllib.error.URLError("down"), {"ok": True}, {"ok": True}, refused):
                remote.HEALTH["at"] = 0.0
                with self.fake_call(answer):
                    seen.append(remote.healthy())
        self.assertEqual(seen, [False, False, False, True, True, False])
        self.assertEqual(logged, [refused["why"], "it could not be reached: URLError", refused["why"]])
        self.assertEqual(out.getvalue().count("healthy again"), 1)

    def test_an_unreachable_worker_fails_the_call_and_marks_it_unhealthy(self):
        with self.fake_call(urllib.error.URLError("down")), remote.running(("o/a", 5, SHA)):
            with self.assertRaises(remote.WorkerError):
                pr.run_claude("p", "SYS", "sonnet", "low", None)
        self.assertFalse(remote.HEALTH["ok"])


class Lanes(Base):
    def setUp(self):
        super().setUp()
        self.jobs = queue.Queue()
        for p in (mock.patch.object(pr, "CLAUDE_JOBS", self.jobs), mock.patch.object(remote, "healthy", lambda: True)):
            p.start()
            self.addCleanup(p.stop)
        saved = dict(remote.LOCAL)
        self.addCleanup(lambda: remote.LOCAL.update(saved))

    def test_the_worker_takes_a_review_only_when_no_local_lane_is_idle(self):
        job = pr.Job(("o/a", 5, SHA, "sonnet", "medium"))
        self.jobs.put(job)
        remote.LOCAL["idle"] = 1
        self.assertIsNone(remote.take())
        remote.LOCAL["idle"] = 0
        self.assertIs(remote.take(), job)
        self.assertIsNone(remote.take(), "nothing left")

    def test_a_command_is_left_for_the_local_lanes_and_an_unhealthy_worker_takes_nothing(self):
        remote.LOCAL.update(idle=0, lanes=1)
        self.jobs.put(("command", "o/a", 5))
        self.assertIsNone(remote.take())
        self.jobs.get_nowait()
        self.jobs.put(pr.Job(("o/a", 5, SHA, "sonnet", "medium")))
        with mock.patch.object(remote, "healthy", lambda: False):
            self.assertIsNone(remote.take())

    def test_without_local_lanes_the_worker_lanes_take_commands_too(self):
        remote.LOCAL.update(idle=0, lanes=0)
        self.jobs.put(("command", "o/a", 5))
        self.assertEqual(remote.take(), ("command", "o/a", 5))

    def test_remote_take_skips_command_and_local_only_head_items(self):
        remote.LOCAL.update(idle=0, lanes=1)
        local_job = pr.Job(("o/a", 4, SHA, "opus", "low"))
        local_job.local_only = True
        remote_job = pr.Job(("o/a", 5, SHA, "sonnet", "medium"))
        self.jobs.put(("command", "o/a", 3))
        self.jobs.put(local_job)
        self.jobs.put(remote_job)
        self.assertIs(remote.take(), remote_job)
        self.assertIsNone(remote.take())

    def test_a_busy_local_lane_is_not_idle(self):
        remote.LOCAL["idle"] = 1
        with remote.local_busy():
            self.assertEqual(remote.LOCAL["idle"], 0)
        self.assertEqual(remote.LOCAL["idle"], 1)

    def test_parts_run_on_other_threads_keep_the_remote_job(self):
        seen = []
        with remote.running(("o/a", 5, SHA)):
            pr.reviewer.run_parts(2, lambda i: seen.append((i, remote.active())) or i, 2)
        self.assertEqual(sorted(seen), [(0, ("o/a", 5, SHA)), (1, ("o/a", 5, SHA))])


class Worker(Base):
    BODY = {"repo": None, "number": 5, "sha": SHA, "checkout": True, "token": "ro", "prompt": "p", "system": "SYS", "model": "sonnet", "effort": "low",
            "turns": 15, "timeout": 900}

    def body(self, **kw):
        return dict(self.BODY, **dict({"repo": pr.REPOS[0]}, **kw))

    def test_a_call_checks_out_with_the_given_token_runs_the_cli_and_removes_the_checkout(self):
        seen = {}
        work = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, work, True)

        def fake_checkout(repo, number, sha=None, token=None):
            seen["checkout"] = (repo, number, sha, token)
            return work

        def fake_exec(prompt, system, model, effort, cwd, turns, timeout, *a, **k):
            seen["exec"] = (prompt, system, model, effort, cwd, turns, timeout)
            return subprocess.CompletedProcess([], 0, stdout=RESULT, stderr="")
        with mock.patch.object(pr, "checkout", fake_checkout), mock.patch.object(pr, "cli_execute", fake_exec):
            out = worker.run(self.body())
        self.assertEqual(out["returncode"], 0)
        self.assertEqual(seen["checkout"], (pr.REPOS[0], 5, SHA, "ro"))
        self.assertEqual(seen["exec"], ("p", "SYS", "sonnet", "low", work, 15, 900))
        self.assertFalse(work.exists())

    def test_anything_the_server_would_never_send_is_refused(self):
        for bad in ({"repo": "x/other"}, {"sha": "zz"}, {"model": "gpt"}, {"effort": "max"}, {"turns": 0}, {"turns": 999}, {"timeout": 99999},
                    {"checkout": "yes"}, {"number": True}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                worker.check(self.body(**bad))

    def test_the_handler_needs_the_shared_secret(self):
        handler = worker.Handler.__new__(worker.Handler)
        handler.headers = {"X-Worker-Secret": "wrong"}
        sent = []
        handler.reply = lambda code, payload: sent.append(code)
        with mock.patch.object(pr, "read_secret", lambda name: "right" if name == "worker-secret" else ""):
            self.assertFalse(handler.trusted())
            handler.headers = {"X-Worker-Secret": "right"}
            self.assertTrue(handler.trusted())
        with mock.patch.object(pr, "read_secret", lambda name: ""):
            self.assertFalse(handler.trusted(), "no secret configured means nobody is trusted")
        self.assertEqual(sent, [403, 403])


class ReadToken(Base):
    def test_the_worker_token_can_only_read_one_repository(self):
        asked = []
        with mock.patch.object(pr.appauth, "enabled", lambda: True), mock.patch.object(pr.appauth, "installation_id", lambda repo: "77"), \
                mock.patch.object(pr.appauth, "as_app", lambda path, method="GET", payload=None: asked.append((path, method, payload)) or {"token": "ghs_ro"}):
            self.assertEqual(pr.appauth.read_token("o/a"), "ghs_ro")
        self.assertEqual(asked, [("/app/installations/77/access_tokens", "POST", {"repositories": ["a"], "permissions": {"contents": "read"}})])
        with mock.patch.object(pr.appauth, "enabled", lambda: False):
            self.assertEqual(pr.appauth.read_token("o/a"), "")


class BackgroundChecks(Base):
    def test_a_background_check_runs_on_the_worker_without_a_local_slot_when_it_answers(self):
        seen = []
        slots = mock.MagicMock()
        with mock.patch.object(remote, "healthy", lambda: True), mock.patch.object(pr, "CLAUDE_SLOT", slots):
            with remote.slot("o/a", 5, SHA):
                seen.append(remote.active())
        self.assertEqual(seen, [("o/a", 5, SHA)])
        slots.__enter__.assert_not_called()
        self.assertIsNone(remote.active())

    def test_without_the_worker_it_waits_for_a_local_slot(self):
        seen = []
        slots = mock.MagicMock()
        with mock.patch.object(remote, "healthy", lambda: False), mock.patch.object(pr, "CLAUDE_SLOT", slots):
            with remote.slot("o/a", 5, SHA):
                seen.append(remote.active())
        self.assertEqual(seen, [None])
        slots.__enter__.assert_called_once()

    def test_both_checks_use_it(self):
        import explaincheck
        import fixcheck
        used = []

        class Spy:
            def __init__(self, *key):
                used.append(key)

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False
        for module in (explaincheck, fixcheck):
            with mock.patch.object(remote, "slot", Spy), mock.patch.object(module, "run", lambda *a, **k: None), \
                    mock.patch.object(pr, "configured", lambda: {"github": True, "claude": True}):
                self.assertTrue(module.soon("o/a", 5, SHA))
                for _ in range(50):
                    if len(used) and not module.RUNNING:
                        break
                    import time
                    time.sleep(0.02)
        self.assertEqual(used, [("o/a", 5, SHA), ("o/a", 5, SHA)])
