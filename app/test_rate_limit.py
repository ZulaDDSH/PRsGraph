import io
import json
import os
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="pr-review-test-"))
import errorlog
import pacing
import pr_review as pr

REAL_REPORT = errorlog.report


def http_error(code, headers, body=b"{}"):
    return urllib.error.HTTPError("https://api.github.com/x", code, "err", headers, io.BytesIO(body))


def secondary(code=403, headers=None):
    body = json.dumps({"message": "You have exceeded a secondary rate limit. Please wait a few minutes before you try again."}).encode()
    return http_error(code, headers or {"X-RateLimit-Remaining": "4000", "X-RateLimit-Reset": "2000000000"}, body)


class Resp(io.BytesIO):
    def __init__(self, body, headers=None):
        super().__init__(body)
        self.headers = headers or {}

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def graphql_body(*errors, data=None):
    return json.dumps({"errors": list(errors), "data": data}).encode()


class Breaker(unittest.TestCase):
    def setUp(self):
        pr.BLOCK.update(until=0.0, graphql=0.0)
        pr.BLOCKS.clear()
        pr.QUOTAS.clear()

    def tearDown(self):
        pr.BLOCK.update(until=0.0, graphql=0.0)
        pr.BLOCKS.clear()
        pr.QUOTAS.clear()

    def test_limit_exhausted_stops_every_later_call_until_reset(self):
        err = http_error(403, {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "2000000000"})
        with mock.patch.object(pr, "read_secret", lambda n: "t" if n == "github-token" else ""), mock.patch("urllib.request.urlopen", side_effect=err) as opened, \
                mock.patch("time.time", lambda: 1999999000.0):
            with self.assertRaises(pr.RateLimited):
                pr.gh("/repos/o/a/pulls/1")
            with self.assertRaises(pr.RateLimited):
                pr.gh("/repos/o/a/pulls/2")
            self.assertEqual(opened.call_count, 1)

    def test_calls_resume_after_the_reset(self):
        pr.BLOCK["until"] = 100.0
        ok = mock.MagicMock()
        ok.__enter__.return_value.read.return_value = b"{}"
        ok.__enter__.return_value.headers = {}
        with mock.patch.object(pr, "read_secret", lambda n: "t" if n == "github-token" else ""), mock.patch("urllib.request.urlopen", return_value=ok), mock.patch("time.time", lambda: 200.0):
            self.assertEqual(pr.gh("/repos/o/a/pulls/1"), b"{}")

    def test_other_forbidden_answers_are_not_a_rate_limit(self):
        self.assertIsNone(pr.limited_until(http_error(403, {"X-RateLimit-Remaining": "40"}), 1.0))
        self.assertIsNone(pr.limited_until(http_error(404, {"X-RateLimit-Remaining": "0"}), 1.0))
        self.assertEqual(pr.limited_until(http_error(429, {"Retry-After": "30"}), 100.0), 130.0)
        self.assertEqual(pr.limited_until(http_error(403, {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "7300"}), 100.0), 7300.0)

    def test_rate_limited_errors_are_not_logged_again(self):
        with mock.patch.object(errorlog, "record") as rec:
            errorlog.report("github", "x", pr.RateLimited("later"))
            errorlog.report("github", "x", RuntimeError("real"))
        self.assertEqual(rec.call_count, 1)


class Limits(unittest.TestCase):
    token = "ghp_exampletoken0000000001"

    def setUp(self):
        self.now = 1000.0
        self.reported = []
        self.reset_state()
        self.addCleanup(self.reset_state)
        self.secret = {"github-token": self.token}
        for p in (mock.patch.object(pr, "read_secret", lambda name: self.secret.get(name, "")), mock.patch("time.time", lambda: self.now),
                  mock.patch.object(errorlog, "report", lambda *a, **kw: self.reported.append((a, kw)))):
            p.start()
            self.addCleanup(p.stop)

    def reset_state(self):
        pr.BLOCK.update(until=0.0, graphql=0.0)
        pr.BLOCK_ID.clear()
        pr.BLOCKS.clear()
        pr.STRIKES.update(n=0, at=0.0)
        pr.QUOTA.clear()
        pr.QUOTAS.clear()
        pr.ETAGS.clear()

    def blocked(self):
        return (pr.BLOCK["until"], pr.BLOCK["graphql"])

    def test_secondary_limit_without_retry_after_blocks_both_pools_and_backs_off(self):
        for code in (403, 429):
            self.reset_state()
            self.now = 1000.0
            with mock.patch("urllib.request.urlopen", side_effect=lambda req, timeout=0: (_ for _ in ()).throw(secondary(code))) as opened:
                with self.assertRaises(pr.RateLimited):
                    pr.gh("/repos/o/a/pulls/1")
                self.assertEqual(self.blocked(), (1060.0, 1060.0))
                with self.assertRaises(pr.RateLimited):
                    pr.gh_graphql("query { viewer { login } }", {})
                self.assertEqual(opened.call_count, 1)
                waits = []
                for _ in range(3):
                    self.now = max(self.blocked()) + 1
                    with self.assertRaises(pr.RateLimited):
                        pr.gh("/repos/o/a/pulls/1")
                    waits.append(pr.BLOCK["until"] - self.now)
                self.assertEqual(waits, [120.0, 240.0, 480.0])
                self.now = max(self.blocked()) + 20000
                with self.assertRaises(pr.RateLimited):
                    pr.gh("/repos/o/a/pulls/1")
                self.assertEqual(pr.BLOCK["until"] - self.now, 60.0)

    def test_a_429_without_any_hint_is_a_rate_limit(self):
        with mock.patch("urllib.request.urlopen", side_effect=http_error(429, {})):
            with self.assertRaises(pr.RateLimited):
                pr.gh("/repos/o/a/pulls/1")
        self.assertEqual(self.blocked(), (1060.0, 1060.0))

    def test_a_permission_403_stays_an_ordinary_error_with_its_body(self):
        body = json.dumps({"message": "Resource not accessible by integration"}).encode()
        err = http_error(403, {"X-RateLimit-Remaining": "4000"}, body)
        with mock.patch("urllib.request.urlopen", side_effect=err):
            with self.assertRaises(urllib.error.HTTPError) as caught:
                pr.gh_write("POST", "/repos/o/a/statuses/abc", {"state": "success"})
        self.assertEqual(errorlog.http_detail(caught.exception), "Resource not accessible by integration")
        self.assertEqual(self.blocked(), (0.0, 0.0))
        self.assertEqual(self.reported, [])

    def test_a_secondary_limit_error_still_carries_its_body(self):
        err = secondary()
        with mock.patch("urllib.request.urlopen", side_effect=err):
            with self.assertRaises(pr.RateLimited) as caught:
                pr.gh("/repos/o/a/pulls/1")
        self.assertIs(caught.exception.__cause__, err)
        self.assertIn("secondary rate limit", errorlog.http_detail(err))

    def test_server_requested_delays_are_kept_and_bad_values_are_bounded(self):
        def wait(headers, code=403):
            return pr.limited_until(http_error(code, headers), 100.0)
        self.assertEqual(wait({"Retry-After": "7200"}), 7300.0)
        self.assertEqual(wait({"Retry-After": "30"}), 130.0)
        self.assertEqual(wait({"Retry-After": "0"}), 101.0)
        self.assertEqual(wait({"Retry-After": "1e30"}), 1e30)
        self.assertIsNone(wait({"Retry-After": "soon", "X-RateLimit-Remaining": "5"}))
        self.assertIsNone(wait({"Retry-After": "nan", "X-RateLimit-Remaining": "5"}))
        self.assertEqual(wait({"Retry-After": "inf", "X-RateLimit-Remaining": "0"}), 220.0)
        self.assertEqual(wait({"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "10800"}), 10800.0)
        self.assertEqual(wait({"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "99999999999"}), 99999999999.0)
        self.assertEqual(wait({"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "later"}), 220.0)
        self.assertEqual(wait({"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "50"}), 101.0)
        self.assertEqual(wait({"Retry-After": "90"}, 429), 190.0)

    def test_long_rest_and_graphql_deadlines_are_kept_and_block_calls(self):
        delay = 40 * 86400
        primary = graphql_body({"type": "RATE_LIMITED", "message": "rate limit exceeded"})
        secondary_body = graphql_body({"message": "secondary rate limit"})
        self.assertEqual(pr.graphql_limit(primary, {"X-RateLimit-Reset": str(self.now + delay)}, self.now), (self.now + delay, False))
        self.assertEqual(pr.graphql_limit(secondary_body, {"Retry-After": str(delay)}, self.now), (self.now + delay, True))
        with mock.patch("urllib.request.urlopen", side_effect=http_error(429, {"Retry-After": str(delay)})) as opened:
            with self.assertRaises(pr.RateLimited):
                pr.gh("/repos/o/a/pulls/1")
            self.now += 31 * 86400
            with self.assertRaises(pr.RateLimited):
                pr.gh("/repos/o/a/pulls/1")
            self.assertEqual(opened.call_count, 1)

    def test_unrepresentable_deadline_does_not_break_the_breaker(self):
        with mock.patch("urllib.request.urlopen", side_effect=http_error(429, {"Retry-After": "1e300"})) as opened:
            with self.assertRaises(pr.RateLimited):
                pr.gh("/repos/o/a/pulls/1")
            with self.assertRaises(pr.RateLimited):
                pr.gh("/repos/o/a/pulls/1")
        self.assertEqual(opened.call_count, 1)
        self.assertEqual(self.blocked(), (1e300, 1e300))
        self.assertIn("the time requested by GitHub", self.reported[0][1]["message"])

    def test_graphql_primary_limit_with_http_200_blocks_graphql_only(self):
        headers = {"X-RateLimit-Limit": "5000", "X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "1900", "X-RateLimit-Resource": "graphql"}
        body = graphql_body({"type": "RATE_LIMITED", "message": "API rate limit exceeded for user ID 1."})
        with mock.patch("urllib.request.urlopen", side_effect=lambda req, timeout=0: Resp(body, headers)) as opened:
            with self.assertRaises(pr.RateLimited) as caught:
                pr.gh_graphql("q", {})
            with self.assertRaises(pr.RateLimited):
                pr.gh_graphql("q", {})
            self.assertEqual(opened.call_count, 1)
        self.assertEqual((caught.exception.until, self.blocked()), (1900.0, (0.0, 1900.0)))

    def test_graphql_limit_found_by_message_alone_and_on_the_draft_conversion_path(self):
        body = graphql_body({"message": "API rate limit already exceeded for user ID 1."})
        with mock.patch("urllib.request.urlopen", side_effect=lambda req, timeout=0: Resp(body, {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "1500"})):
            with self.assertRaises(pr.RateLimited):
                pr.gh_write("POST", "/graphql", {"query": "mutation { x }"})
        self.assertEqual(self.blocked(), (0.0, 1500.0))

    def test_graphql_secondary_limit_with_http_200_blocks_both_pools_for_at_least_the_retry_after(self):
        body = graphql_body({"message": "You have exceeded a secondary rate limit. Please wait a few minutes."})
        with mock.patch("urllib.request.urlopen", side_effect=lambda req, timeout=0: Resp(body, {"Retry-After": "300", "X-RateLimit-Remaining": "4000"})):
            with self.assertRaises(pr.RateLimited):
                pr.gh_graphql("q", {})
        self.assertEqual(self.blocked(), (1300.0, 1300.0))
        with mock.patch("urllib.request.urlopen", side_effect=lambda req, timeout=0: Resp(body, {})):
            self.now = 1301.0
            with self.assertRaises(pr.RateLimited):
                pr.gh_graphql("q", {})
        self.assertEqual(self.blocked(), (1421.0, 1421.0))

    def test_ordinary_graphql_errors_are_not_a_rate_limit(self):
        body = graphql_body({"type": "NOT_FOUND", "message": "Could not resolve to a Repository."})
        with mock.patch("urllib.request.urlopen", side_effect=lambda req, timeout=0: Resp(body, {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "1900"})):
            with self.assertRaises(ValueError):
                pr.gh_graphql("q", {})
        self.assertEqual(self.blocked(), (0.0, 0.0))
        text = json.dumps({"data": {"repository": {"description": "handles errors and rate limit pages"}}}).encode()
        with mock.patch("urllib.request.urlopen", side_effect=lambda req, timeout=0: Resp(text, {})):
            self.assertEqual(pr.gh_graphql("q", {})["repository"]["description"], "handles errors and rate limit pages")
        self.assertEqual(self.blocked(), (0.0, 0.0))

    def test_a_cooldown_belongs_to_the_token_that_hit_it(self):
        err = http_error(403, {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "5000"})
        with mock.patch("urllib.request.urlopen", side_effect=err):
            with self.assertRaises(pr.RateLimited):
                pr.gh("/repos/o/a/pulls/1")
        with mock.patch("urllib.request.urlopen", side_effect=AssertionError("must stay blocked")):
            with self.assertRaises(pr.RateLimited):
                pr.gh("/repos/o/a/pulls/1")
        self.secret["github-token"] = "ghp_anotheraccounttoken0002"
        with mock.patch("urllib.request.urlopen", side_effect=lambda req, timeout=0: Resp(b"[]", {})) as opened:
            self.assertEqual(pr.gh("/repos/o/a/pulls/1"), b"[]")
            self.assertEqual(opened.call_count, 1)
        self.assertEqual(self.blocked(), (0.0, 0.0))
        self.assertNotIn(self.token, json.dumps(pr.BLOCK_ID) + json.dumps(pr.QUOTA))
        self.assertNotIn("ghp_anotheraccounttoken0002", json.dumps(pr.BLOCK_ID))
        self.secret["github-token"] = self.token
        with mock.patch("urllib.request.urlopen", side_effect=AssertionError("old token must remain blocked")):
            with self.assertRaises(pr.RateLimited):
                pr.gh("/repos/o/a/pulls/1")

    def test_a_replaced_token_that_shares_the_quota_is_limited_again_by_its_own_first_call(self):
        err = http_error(403, {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "5000"})
        with mock.patch("urllib.request.urlopen", side_effect=err) as opened:
            with self.assertRaises(pr.RateLimited):
                pr.gh("/repos/o/a/pulls/1")
            self.secret["github-token"] = "ghp_samequotatoken000003"
            with self.assertRaises(pr.RateLimited):
                pr.gh("/repos/o/a/pulls/1")
            with self.assertRaises(pr.RateLimited):
                pr.gh("/repos/o/a/pulls/1")
        self.assertEqual((opened.call_count, pr.BLOCK["until"]), (2, 5000.0))

    def test_the_kept_share_of_one_token_does_not_hold_back_another(self):
        headers = {"X-RateLimit-Limit": "5000", "X-RateLimit-Remaining": "100", "X-RateLimit-Reset": "4600", "X-RateLimit-Resource": "core"}
        with mock.patch("urllib.request.urlopen", side_effect=lambda req, timeout=0: Resp(b"[]", headers)) as opened:
            pr.gh("/repos/o/a/pulls/1")
            with pacing.automated():
                with self.assertRaises(pr.RateLimited):
                    pr.gh("/repos/o/a/pulls/2")
                self.assertEqual(opened.call_count, 1)
                self.secret["github-token"] = "ghp_anotheraccounttoken0002"
                self.assertEqual(pr.gh("/repos/o/a/pulls/2"), b"[]")
                self.assertEqual(opened.call_count, 2)

    def test_reserve_uses_each_identity_even_after_another_reports_quota(self):
        def note(ident, remaining):
            pr.note_rate({"X-RateLimit-Limit": "5000", "X-RateLimit-Remaining": str(remaining), "X-RateLimit-Reset": "4600"}, "core", ident)
        note("app:1:2", 50)
        note("token:other", 4900)
        with pacing.automated():
            self.assertTrue(pacing.reserved("core", self.now, "app:1:2"))
            self.assertFalse(pacing.reserved("core", self.now, "token:other"))
            self.assertFalse(pacing.reserved("core", self.now, "app:1:3"))
        note("app:1:2", 4900)
        note("token:other", 50)
        with pacing.automated():
            self.assertFalse(pacing.reserved("core", self.now, "app:1:2"))
            self.assertTrue(pacing.reserved("core", self.now, "token:other"))

    def test_one_incident_is_recorded_when_the_breaker_opens(self):
        err = http_error(403, {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "2000"})
        with mock.patch("urllib.request.urlopen", side_effect=err):
            for _ in range(4):
                with self.assertRaises(pr.RateLimited):
                    pr.gh_write("POST", "/repos/o/a/statuses/abc", {"state": "success"})
            self.assertEqual(len(self.reported), 1)
            args, kw = self.reported[0]
            self.assertEqual((args[:2], kw["level"]), (("github", "GitHub rate limit reached"), "error"))
            self.assertIn("paused until 1970-01-01 00:33:20 UTC", kw["message"])
            self.now = 2001.0
            with self.assertRaises(pr.RateLimited):
                pr.gh("/repos/o/a/pulls/1")
        self.assertEqual(len(self.reported), 2)

    def test_the_incident_reaches_the_logs_page_scrubbed(self):
        err = http_error(403, {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "2000"})
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(pr, "DATA", Path(tmp)), mock.patch.object(errorlog, "report", REAL_REPORT),                 mock.patch("urllib.request.urlopen", side_effect=err):
            for _ in range(3):
                with self.assertRaises(pr.RateLimited):
                    pr.gh("/repos/o/a/pulls/1")
            logged = [json.loads(line) for line in errorlog.path().read_text(encoding="utf-8").splitlines()]
        self.assertEqual([(e["source"], e["what"], e["level"]) for e in logged], [("github", "GitHub rate limit reached", "error")])
        self.assertIn("paused until", logged[0]["message"])
        self.assertNotIn(self.token, json.dumps(logged))


if __name__ == "__main__":
    unittest.main()
