import io
import json
import subprocess
import sys
import tempfile
import shutil
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

from test_pr_review import Base, pull
import pr_review as pr
import progress

SHA = "a" * 40


def paged(path, key_items):
    page = int(path.rsplit("page=", 1)[1])
    return key_items[(page - 1) * 100:page * 100]


class Serving(Base):
    def serve(self, runs=(), statuses=(), fail=(), suites=0):
        def gh(path, accept=None):
            for name in fail:
                if name in path:
                    raise urllib.error.URLError("down")
            if "/check-suites" in path:
                return json.dumps({"total_count": suites}).encode()
            if "/check-runs" in path:
                return json.dumps({"check_runs": paged(path, list(runs))}).encode()
            if "/status?" in path:
                return json.dumps({"statuses": paged(path, list(statuses))}).encode()
            return json.dumps({"workflow_runs": []}).encode()
        return gh

    def runs(self, total, failing=None):
        return [{"name": "job%03d" % n, "status": "completed", "conclusion": "failure" if n == failing else "success"} for n in range(total)]


class CiPagination(Serving):
    def test_check_suite_limit_fails_safely_even_with_a_short_check_run_page(self):
        with mock.patch.object(pr, "gh", self.serve(runs=self.runs(1), suites=1001)):
            pr.fetch_checks({"repo": "o/a", "sha": SHA})
            self.assertEqual(pr.CHECKS[("o/a", SHA)][1], "unknown")
            self.assertIn("could not read check suite coverage", pr.ci_summary("o/a", SHA))

    def test_known_failed_run_still_fails_when_suite_coverage_is_unknown(self):
        with mock.patch.object(pr, "gh", self.serve(runs=self.runs(1, failing=0), suites=1001)):
            pr.fetch_checks({"repo": "o/a", "sha": SHA})
        self.assertEqual(pr.CHECKS[("o/a", SHA)][1], "failure")

    def test_unreadable_suite_count_is_unknown_but_1000_suites_are_allowed(self):
        with mock.patch.object(pr, "gh", self.serve(runs=self.runs(1), fail=("/check-suites",))):
            pr.fetch_checks({"repo": "o/a", "sha": SHA})
        self.assertEqual(pr.CHECKS[("o/a", SHA)][1], "unknown")
        with mock.patch.object(pr, "gh", self.serve(runs=self.runs(1), suites=1000)):
            pr.fetch_checks({"repo": "o/a", "sha": SHA})
        self.assertEqual(pr.CHECKS[("o/a", SHA)][1], "success")

    def test_a_failing_check_beyond_the_first_page_makes_ci_fail(self):
        with mock.patch.object(pr, "gh", self.serve(runs=self.runs(230, failing=229))):
            pr.fetch_checks({"repo": "o/a", "sha": SHA})
        self.assertEqual(pr.CHECKS[("o/a", SHA)][1], "failure")

    def test_commit_statuses_are_read_past_the_first_page_too(self):
        statuses = [{"context": "ci/%03d" % n, "state": "error" if n == 120 else "success"} for n in range(150)]
        with mock.patch.object(pr, "gh", self.serve(statuses=statuses)):
            pr.fetch_checks({"repo": "o/a", "sha": SHA})
        self.assertEqual(pr.CHECKS[("o/a", SHA)][1], "failure")

    def test_a_list_that_never_ends_is_unknown_not_success(self):
        with mock.patch.object(pr, "MAX_LIST_PAGES", 2), mock.patch.object(pr, "gh", self.serve(runs=self.runs(500))):
            pr.fetch_checks({"repo": "o/a", "sha": SHA})
        self.assertEqual(pr.CHECKS[("o/a", SHA)][1], "unknown")

    def test_a_failed_refresh_does_not_keep_an_old_success(self):
        pr.CHECKS[("o/a", SHA)] = (0, "success")
        with mock.patch.object(pr, "gh", side_effect=urllib.error.URLError("down")):
            pr.fetch_checks({"repo": "o/a", "sha": SHA})
        self.assertEqual(pr.CHECKS[("o/a", SHA)][1], "unknown")

    def test_a_failed_refresh_still_keeps_a_known_failure(self):
        pr.CHECKS[("o/a", SHA)] = (0, "failure")
        with mock.patch.object(pr, "gh", side_effect=urllib.error.URLError("down")):
            pr.fetch_checks({"repo": "o/a", "sha": SHA})
        self.assertEqual(pr.CHECKS[("o/a", SHA)][1], "failure")


class CiSummary(Serving):
    def test_failures_come_first_and_the_cut_off_is_stated(self):
        with mock.patch.object(pr, "gh", self.serve(runs=self.runs(150, failing=149))):
            lines = pr.ci_summary("o/a", SHA).splitlines()
        self.assertEqual(lines[0], "job149: failure")
        self.assertEqual(len(lines), pr.CI_LINES + 1)
        self.assertEqual(lines[-1], "(110 more results are not listed, 0 of them failing)")

    def test_failures_past_the_cut_off_are_counted(self):
        runs = [dict(r, conclusion="failure") for r in self.runs(pr.CI_LINES + 3)]
        with mock.patch.object(pr, "gh", self.serve(runs=runs)):
            self.assertEqual(pr.ci_summary("o/a", SHA).splitlines()[-1], "(3 more results are not listed, 3 of them failing)")

    def test_a_source_that_cannot_be_read_is_named(self):
        with mock.patch.object(pr, "gh", self.serve(runs=self.runs(2), fail=("/status?",))):
            text = pr.ci_summary("o/a", SHA)
        self.assertEqual(text.splitlines(), ["job000: success", "job001: success", "(could not read statuses, so results from there are missing)"])

    def test_nothing_visible_keeps_the_old_note(self):
        with mock.patch.object(pr, "gh", self.serve()):
            self.assertIn("no CI results visible", pr.ci_summary("o/a", SHA))


class Listing(Base):
    def test_a_pull_request_that_closes_in_a_page_already_read_is_not_lost_without_a_duplicate(self):
        order = [pull(n) for n in range(1, 251)]
        closed = []

        def gh(path, accept=None):
            page = int(path.rsplit("page=", 1)[1])
            out = order[(page - 1) * 100:page * 100]
            if page == 1 and not closed:
                closed.append(order.pop(0))
            return json.dumps(out).encode()
        with mock.patch.object(pr, "gh", gh):
            found = pr.repo_pulls("o/a")
        self.assertEqual(sorted(p["number"] for p in found), list(range(2, 251)))

    def test_a_null_author_is_a_ghost_and_does_not_stop_the_listing(self):
        item = dict(pull(1), user=None)
        with mock.patch.object(pr, "gh", lambda path, accept=None: json.dumps([item]).encode()):
            self.assertEqual([r["author"] for r in pr.list_repo("o/a", 0)], ["ghost"])

    def test_a_malformed_pull_request_fails_only_its_repository(self):
        broken = {k: v for k, v in pull(1).items() if k != "head"}

        def gh(path, accept=None):
            return json.dumps([broken] if "/o/a/" in path else [pull(2)]).encode()
        with mock.patch.object(pr, "REPOS", ["o/a", "o/b"]), mock.patch.object(pr, "gh", gh):
            rows = pr.open_prs(force=True)
        self.assertEqual([r["repo"] for r in rows], ["o/b"])
        self.assertEqual(list(pr.PRS["errors"]), ["o/a"])

    def test_rows_kept_for_a_failed_repository_keep_their_own_time(self):
        clock = [1000.0]
        broken = {"o/b": False}

        def gh(path, accept=None):
            if broken["o/b"] and "/o/b/" in path:
                raise urllib.error.URLError("down")
            return json.dumps([pull(1) if "/o/a/" in path else pull(2)]).encode()
        with mock.patch.object(pr, "REPOS", ["o/a", "o/b"]), mock.patch.object(pr, "gh", gh), mock.patch.object(pr.time, "time", lambda: clock[0]):
            pr.open_prs(force=True)
            self.assertEqual(pr.fetched_at(), 1000)
            clock[0], broken["o/b"] = 2000.0, True
            rows = pr.open_prs(force=True)
            self.assertEqual(sorted((r["repo"], bool(r.get("stale"))) for r in rows), [("o/a", False), ("o/b", True)])
            self.assertEqual((pr.PRS["at"], pr.fetched_at()), (2000.0, 1000))


class Limits(unittest.TestCase):
    def test_a_server_deadline_longer_than_a_day_is_kept(self):
        def err(headers):
            return urllib.error.HTTPError("https://api.github.com/x", 403, "err", headers, io.BytesIO(b"{}"))
        two_days = 2 * 86400
        self.assertEqual(pr.limited_until(err({"Retry-After": str(two_days)}), 100.0), 100.0 + two_days)
        self.assertEqual(pr.limited_until(err({"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": str(100 + two_days)}), 100.0), 100.0 + two_days)
        graphql = json.dumps({"errors": [{"type": "RATE_LIMITED", "message": "secondary rate limit"}]}).encode()
        self.assertEqual(pr.graphql_limit(graphql, {"Retry-After": str(two_days)}, 100.0), (100.0 + two_days, True))


class CliOutput(unittest.TestCase):
    def script(self, body):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(tmp, ignore_errors=True))
        path = tmp / "noisy.py"
        path.write_text(body)
        return [sys.executable, str(path)]

    def test_a_noisy_cli_keeps_a_bounded_result(self):
        cmd = self.script(
            "import sys, json\n"
            "sys.stdin.read()\n"
            "for n in range(30000):\n"
            "    print('plain output line %d ' % n + 'x' * 80)\n"
            "    print(json.dumps({'type': 'rate_limit_event', 'n': n}))\n"
            "    print(json.dumps({'type': 'result', 'result': 'partial %d' % n}))\n"
            "    sys.stderr.write('warning line %d ' % n + 'y' * 80 + '\\n')\n"
            "print(json.dumps({'type': 'result', 'result': 'final review'}), flush=True)\n")
        out = progress.run_cli(cmd, input="", timeout=60, cwd=None, env=None)
        lines = out.stdout.splitlines()
        self.assertEqual(json.loads(lines[-1])["result"], "final review")
        self.assertLessEqual(sum('"rate_limit_event"' in line for line in lines), 50)
        self.assertLess(len(out.stdout), 100_000)
        self.assertLess(len(out.stderr), 100_000)
        self.assertIn("warning line 29999 ", out.stderr)
        self.assertEqual(pr.parse_cli_output(out.stdout)[0], "final review")

    def test_a_line_longer_than_the_limit_fails_even_if_a_later_result_is_valid(self):
        cmd = self.script("import json\nprint(json.dumps({'type': 'result', 'result': 'x' * 5000}))\nprint(json.dumps({'type': 'result', 'result': 'ok'}))\n")
        seen = []
        with mock.patch.object(progress, "CLI_LINE_MAX", 1000, create=True):
            with self.assertRaisesRegex(ValueError, "output exceeded the maximum line length"):
                progress.run_cli(cmd, input="", timeout=30, cwd=None, env=None, on_line=seen.append)
        self.assertEqual(seen, [])

    def test_oversized_output_kills_the_process_group_after_parent_exit(self):
        proc = mock.Mock(stdin=io.StringIO(), stdout=io.StringIO("x" * 20), stderr=io.StringIO())
        proc.poll.return_value = 0
        with mock.patch.object(progress, "CLI_LINE_MAX", 10), mock.patch.object(progress.subprocess, "Popen", return_value=proc), \
                mock.patch.object(progress, "kill_tree") as kill:
            with self.assertRaisesRegex(ValueError, "output exceeded"):
                progress.run_cli(["reviewer"], input="", timeout=30, cwd=None, env=None)
        kill.assert_called_once_with(proc)


class Result(Base):
    def claude(self, stdout, returncode=0):
        out = subprocess.CompletedProcess([], returncode, stdout=stdout, stderr="")
        with mock.patch.object(pr, "cli_run", lambda *a, **k: out), mock.patch.object(pr, "secret_values", lambda: []), mock.patch.object(pr, "claude_env", lambda m: {}):
            return pr.run_claude("p", "s", "sonnet", "low", None)

    def test_output_without_a_result_is_not_a_review(self):
        for stdout in ("Looks fine, merge it.", '{"type": "assistant", "message": {}}', '["a"]', "plain\n" + json.dumps({"type": "system"})):
            with self.assertRaisesRegex(RuntimeError, "without a result"):
                self.claude(stdout)
        with self.assertRaises(RuntimeError):
            pr.parse_cli_output("")

    def test_a_result_is_still_taken(self):
        self.assertEqual(self.claude(json.dumps({"type": "result", "result": "A review", "usage": {}})), "A review")
        self.assertEqual(self.claude('{"result": "A review", "usage": {}}'), "A review")

    def test_an_error_result_with_exit_zero_that_hit_the_turn_limit_is_a_stall(self):
        data = {"type": "result", "subtype": "error_max_turns", "is_error": True, "errors": ["Reached maximum number of turns (3)"]}
        with self.assertRaises(pr.ReviewerStalled):
            self.claude(json.dumps(data))
        with self.assertRaises(pr.ReviewerStalled):
            self.claude(json.dumps(dict(data, result="Reached maximum number of turns (3)", errors=None)))

    def test_an_error_result_without_a_result_field_is_never_taken_as_text(self):
        with self.assertRaises(RuntimeError) as caught:
            self.claude(json.dumps({"type": "result", "subtype": "error_during_execution", "is_error": True}))
        self.assertNotIsInstance(caught.exception, pr.ReviewerStalled)
        self.assertIn("error_during_execution", str(caught.exception))

    def test_other_error_results_stay_plain_failures(self):
        with self.assertRaises(RuntimeError) as caught:
            self.claude(json.dumps({"type": "result", "result": "rate limited", "is_error": True}))
        self.assertNotIsInstance(caught.exception, pr.ReviewerStalled)


if __name__ == "__main__":
    unittest.main()
